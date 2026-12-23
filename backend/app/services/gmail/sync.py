"""Read new mail, update job statuses and file job emails under the user's labels.

Runs every 5 minutes in the worker and from the "Check now" button. Every check reads all mail of the
last RECHECK hours, in the Inbox or not (an email you archived or filed yourself still counts), so an
email the rules missed once is looked at again after the rules are fixed. If checks failed or didn't run
for longer (laptop off, no network), the next check that works goes back to the last check that worked.
The first check after connecting looks back LOOKBACK days, so replies that came just before connecting
count too. Only job emails are stored, and only their sender, subject, date and what was done.
"""

import logging
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.config import Settings, get_settings
from app.models import (
    DEFAULT_LABEL_APPLIED,
    DEFAULT_LABEL_INTERVIEW,
    DEFAULT_LABEL_REJECTED,
    Event,
    GmailAccount,
    GmailMessage,
    Job,
    MailRule,
    Status,
    UserSettings,
)
from app.services import ingest, mail_sources, matching, push
from app.services.dedup import dedup_key
from app.services.gmail import oauth
from app.services.gmail import rules as mail_rules
from app.services.gmail.classify import CONFIRMATION, INTERVIEW, LABELS, REJECTION, classify
from app.services.gmail.client import Gmail, Mail
from app.services.gmail.match import best_job, guess, score
from app.services.mail_sources import jobnet as jobnet_mail

log = logging.getLogger("jobhunter.gmail")
JOB_ALERT, FILED = "job_alert", "filed"  # kinds of mail a user's mail rule handled
JOBNET_BLOCKED = (
    "JobNet job pages couldn't be read: jobnet.co.il only answers Israeli addresses (turn on the VPN). "
    "The jobs were added with the email's summary and are completed on a later check."
)
MOVE_KINDS = {CONFIRMATION, REJECTION, INTERVIEW}  # each kind is moved out of the Inbox to its own label
LOOKBACK = timedelta(days=14)  # how far back the first check after connecting reads
RECHECK = timedelta(hours=24)  # every check reads all mail this far back (always covers all of today)
SEARCH = (
    "-in:sent -in:drafts -in:chats"  # any folder or label except what you wrote (spam and trash are left out by Gmail)
)

# Never move a job backwards: which statuses each kind of email may change
_FROM = {
    CONFIRMATION: {Status.new, Status.saved},
    # ghosted too: a late invitation after the app gave up waiting still counts
    INTERVIEW: {Status.new, Status.saved, Status.applied, Status.screening, Status.ghosted},
    REJECTION: {s for s in Status if s not in (Status.offer, Status.rejected)},
}
_TO = {CONFIRMATION: Status.applied, INTERVIEW: Status.interview, REJECTION: Status.rejected}


def labels_of(us: UserSettings | None) -> dict[str, str]:
    """Which Gmail label each kind of email is moved to: the user's own names from Settings."""
    return {
        CONFIRMATION: (us.gmail_label_applied if us else "") or DEFAULT_LABEL_APPLIED,
        REJECTION: (us.gmail_label_rejected if us else "") or DEFAULT_LABEL_REJECTED,
        INTERVIEW: (us.gmail_label_interview if us else "") or DEFAULT_LABEL_INTERVIEW,
    }


async def kind_labels(session: AsyncSession, user_id: int) -> dict[str, str]:
    return labels_of(await session.get(UserSettings, user_id))


def with_parents(names) -> list[str]:
    """The labels and every parent above them: "A/B/C" gives "A/B/C", "A/B" and "A"."""
    out: list[str] = []
    for name in names:
        parts = name.split("/")
        out += ["/".join(parts[:i]) for i in range(len(parts), 0, -1)]
    return list(dict.fromkeys(out))


def gmail_link(account: GmailAccount, gmail_id: str) -> str:
    return f"https://mail.google.com/mail/?authuser={account.email}#all/{gmail_id}"


async def open_gmail(client: httpx.AsyncClient, settings: Settings, account: GmailAccount) -> Gmail:
    token = await oauth.access_token(client, settings, oauth.decrypt(settings, account.refresh_token))
    return Gmail(client, token)


async def _move(gmail: Gmail, msg: GmailMessage, name: str) -> None:
    try:
        await gmail.modify(msg.gmail_id, add=[await gmail.label_id(name)], remove=["INBOX"])
    except httpx.HTTPStatusError as e:
        if e.response.status_code != 400:
            raise
        gmail.forget_labels()  # label was deleted in Gmail meanwhile: make it again
        await gmail.modify(msg.gmail_id, add=[await gmail.label_id(name)], remove=["INBOX"])
    msg.moved = True


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _sender(mail: Mail) -> str:
    return f"{mail.sender_name} <{mail.sender_email}>" if mail.sender_name else mail.sender_email


async def act(session: AsyncSession, gmail: Gmail, account: GmailAccount, msg: GmailMessage, job: Job) -> None:
    """Apply the email to the job: timeline entry, status change if it moves forward, label."""
    msg.job_id = job.id
    msg.previous_status = job.status
    who = msg.sender.split("<")[0].strip() or msg.sender
    job.events.append(
        Event(
            kind="email",
            text=f"{LABELS[msg.kind]} email from {who}: “{msg.subject}”",
            url=gmail_link(account, msg.gmail_id),
        )
    )
    target = _TO[msg.kind]
    if job.status in _FROM[msg.kind]:
        from app.api import _apply_status  # shared with manual status changes

        _apply_status(job, target)
        msg.action = "status_changed" if msg.action != "created_job" else msg.action
    elif msg.action != "created_job":
        msg.action = "no_change"
    job.updated_at = datetime.now(UTC)
    if msg.kind in MOVE_KINDS:
        await _move(gmail, msg, (await kind_labels(session, account.user_id))[msg.kind])


async def _jobs(session: AsyncSession, user_id: int) -> list[Job]:
    return list(
        (await session.scalars(select(Job).where(Job.user_id == user_id).options(selectinload(Job.events)))).all()
    )


async def handle(
    session: AsyncSession,
    gmail: Gmail,
    account: GmailAccount,
    mail: Mail,
    rules: list[MailRule] | None = None,
    client: httpx.AsyncClient | None = None,
    summary: dict | None = None,
) -> GmailMessage | None:
    """One email: a job alert a rule collects jobs from, a job status email, mail a rule files, or nothing."""
    rule = mail_rules.first_match(rules or [], mail)
    if rule is not None and rule.collect_jobs and client is not None and (src := mail_sources.source_for(mail)):
        return await _job_alert(
            session, gmail, account, mail, rule, src, client, summary if summary is not None else {}
        )
    msg = await _status_email(session, gmail, account, mail)
    if msg is None and rule is not None:
        msg = await _filed(session, gmail, account, mail, rule)
    return msg


async def _status_email(session: AsyncSession, gmail: Gmail, account: GmailAccount, mail: Mail) -> GmailMessage | None:
    kind = classify(mail.subject, mail.text, _sender(mail))
    if (
        kind is None
        and mail.thread_id
        and await session.scalar(
            select(GmailMessage.id)
            .where(
                GmailMessage.user_id == account.user_id,
                GmailMessage.thread_id == mail.thread_id,
                GmailMessage.kind == INTERVIEW,
                GmailMessage.job_id.is_not(None),
            )
            .limit(1)
        )
    ):
        kind = INTERVIEW  # a reply in an interview thread ("see you Wednesday") goes with it
    if kind is None:
        return None  # not a job email: nothing is stored
    jobs = await _jobs(session, account.user_id)
    thread_jobs = (
        set(
            (
                await session.scalars(
                    select(GmailMessage.job_id).where(
                        GmailMessage.user_id == account.user_id,
                        GmailMessage.thread_id == mail.thread_id,
                        GmailMessage.job_id.is_not(None),
                    )
                )
            ).all()
        )
        if mail.thread_id
        else set()
    )
    g = guess(mail)
    msg = GmailMessage(
        user_id=account.user_id,
        gmail_id=mail.id,
        thread_id=mail.thread_id,
        sender=_sender(mail)[:320],
        subject=mail.subject[:500],
        received_at=mail.received_at,
        kind=kind,
        action="unmatched",
        company_guess=g.company[:200],
        title_guess=g.title[:300],
    )
    session.add(msg)
    job = best_job(mail, kind, jobs, thread_jobs)
    if job is None and kind == CONFIRMATION and g.company and not any(score(mail, j, thread_jobs) >= 2 for j in jobs):
        # Applied somewhere the app didn't know about: add the job. A company the email names anywhere
        # (2 = only in the body) is one you have jobs at: leave it to the user rather than add a duplicate.
        title = g.title or "Position from email"
        job = Job(
            user_id=account.user_id,
            source="email",
            title=title[:300],
            company=g.company[:200],
            location="",
            dedup_key=dedup_key(title, g.company, ""),
            status=Status.saved,
            events=[Event(kind="created", text="Added from an email", url=gmail_link(account, mail.id))],
        )
        session.add(job)
        await matching.apply_one(session, job)
        await session.flush()
        msg.action = "created_job"
    if job is not None:
        before = job.status if msg.action != "created_job" else None
        await act(session, gmail, account, msg, job)
        _notify(session, account, msg, job, before, (await kind_labels(session, account.user_id))[kind])
    else:
        push.queue(
            session,
            push.Note(
                account.user_id,
                f"{LABELS[kind]}: which job?",
                f"“{msg.subject}” from {_who(msg)}. Pick the job in Settings → Gmail.",
                "/settings#gmail",
                tag=f"mail-{msg.gmail_id}",
            ),
        )
    return msg


def _stored(account: GmailAccount, mail: Mail, kind: str, action: str, rule: MailRule) -> GmailMessage:
    return GmailMessage(
        user_id=account.user_id,
        gmail_id=mail.id,
        thread_id=mail.thread_id,
        sender=_sender(mail)[:320],
        subject=mail.subject[:500],
        received_at=mail.received_at,
        kind=kind,
        action=action,
        rule_id=rule.id,
    )


async def _apply_rule(gmail: Gmail, mail: Mail, rule: MailRule, msg: GmailMessage) -> None:
    try:
        msg.moved = await mail_rules.file(gmail, mail, rule)
    except httpx.HTTPStatusError as e:
        if e.response.status_code != 400:
            raise
        gmail.forget_labels()  # label was deleted in Gmail meanwhile: make it again
        msg.moved = await mail_rules.file(gmail, mail, rule)
    rule.matched_count += 1
    rule.last_matched_at = datetime.now(UTC)


async def _filed(
    session: AsyncSession, gmail: Gmail, account: GmailAccount, mail: Mail, rule: MailRule
) -> GmailMessage:
    """Mail a rule covers that isn't a job email: label / read / archive it as the rule says."""
    msg = _stored(account, mail, FILED, "filed", rule)
    session.add(msg)
    await _apply_rule(gmail, mail, rule, msg)
    return msg


async def _job_alert(
    session: AsyncSession,
    gmail: Gmail,
    account: GmailAccount,
    mail: Mail,
    rule: MailRule,
    src,
    client: httpx.AsyncClient,
    summary: dict,
) -> GmailMessage:
    """A job alert: read its jobs, add the ones that pass the user's filters, then file the email."""
    s = await ingest.settings_for(session, account.user_id)
    read = await src.read(session, client, mail, s)
    funnel: dict = {}
    added: list[Job] = []
    n = await ingest._add_for_user(
        session,
        account.user_id,
        s,
        read.postings,
        funnel,
        check_source=False,
        origin=f"Found in a {src.label} email",
        origin_url=gmail_link(account, mail.id),
        added_jobs=added,
    )
    skipped: dict[str, int] = {}
    for counts in funnel.values():
        for reason, k in counts.items():
            if reason not in ("found", "added"):
                skipped[reason] = skipped.get(reason, 0) + k
    msg = _stored(account, mail, JOB_ALERT, "jobs", rule)
    msg.jobs_found, msg.jobs_added = len(read.postings), n
    msg.details = {"source": src.name, "skipped": skipped, "added": [f"{j.title} · {j.company}" for j in added][:20]}
    session.add(msg)
    await session.flush()
    await _apply_rule(gmail, mail, rule, msg)
    rule.jobs_added += n
    summary["jobs_added"] = summary.get("jobs_added", 0) + n
    if read.blocked:
        summary["jobnet_blocked"] = True
    if added:
        names = ", ".join(j.title for j in added[:3]) + ("…" if len(added) > 3 else "")
        push.queue(
            session,
            push.Note(
                account.user_id,
                f"{src.label}: {n} new job{'s' if n > 1 else ''}",
                names,
                f"/jobs/{added[0].id}" if n == 1 else "/jobs",
                tag=f"mail-{mail.id}",
            ),
        )
    return msg


def _who(msg: GmailMessage) -> str:
    return msg.sender.split("<")[0].strip() or msg.sender


def _notify(
    session: AsyncSession, account: GmailAccount, msg: GmailMessage, job: Job, before: str | None, label: str
) -> None:
    """Tell the user's devices what the email changed: the job's status and where the email went."""
    lines = []
    if msg.action == "created_job":
        lines.append(f"New job added as {job.status}")
    elif before is not None and job.status != before:
        lines.append(f"Status: {before} → {job.status}")
    if msg.moved:
        lines.append(f"Email moved to {label}")
    if not lines:
        return
    push.queue(
        session,
        push.Note(
            account.user_id,
            f"{job.company or job.title}: {LABELS[msg.kind]}",
            "\n".join([*lines, f"“{msg.subject}”"]),
            f"/jobs/{job.id}",
            tag=f"mail-{msg.gmail_id}",
        ),
    )


async def sync_account(
    session: AsyncSession, client: httpx.AsyncClient, settings: Settings, account: GmailAccount
) -> dict:
    """Check one user's new mail. Returns counts for the screen."""
    summary = {"checked": 0, "job_emails": 0, "updated": 0, "unmatched": 0, "filed": 0, "jobs_added": 0}
    try:
        gmail = await open_gmail(client, settings, account)
        rules = await mail_rules.for_user(session, account.user_id)
        jobnet_mail.start_check()
        # Which messages to look at: all mail from the last RECHECK hours (emails already handled are
        # skipped below). The first check after connecting goes back LOOKBACK days, and if checks stopped
        # or failed for a while (laptop off, no network) it goes back to the last check that worked.
        since = datetime.now(UTC) - RECHECK
        if account.last_sync_at is None:
            since = _aware(account.connected_at) - LOOKBACK
        elif _aware(account.last_sync_at) < since:
            since = _aware(account.last_sync_at) - timedelta(minutes=10)
        ids = await gmail.search_ids(f"{SEARCH} after:{int(since.timestamp())}")
        done = (
            set(
                (
                    await session.scalars(
                        select(GmailMessage.gmail_id).where(
                            GmailMessage.user_id == account.user_id, GmailMessage.gmail_id.in_(ids)
                        )
                    )
                ).all()
            )
            if ids
            else set()
        )
        oldest = _aware(account.connected_at) - LOOKBACK
        for mid in ids:
            if mid in done:
                continue
            try:
                mail = await gmail.message(mid)
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    continue  # deleted meanwhile
                raise
            summary["checked"] += 1
            if mail.received_at < oldest or mail.sender_email == account.email.lower():
                continue
            msg = await handle(session, gmail, account, mail, rules, client, summary)
            if msg and msg.kind in (JOB_ALERT, FILED):
                summary["filed"] += 1
            elif msg:
                summary["job_emails"] += 1
                summary["unmatched" if msg.action == "unmatched" else "updated"] += 1
            await session.commit()
            await push.send_queued(session)
        if any(r.enabled and r.collect_jobs for r in rules):
            await jobnet_mail.refresh_partial(session, client, account.user_id)
        account.last_error = JOBNET_BLOCKED if summary.pop("jobnet_blocked", False) else ""
        account.last_sync_at = datetime.now(UTC)  # only a check that worked moves the window on
    except oauth.GmailAuthError as e:
        account.last_error = str(e)
    except httpx.HTTPError as e:
        account.last_error = f"Gmail check failed ({e.__class__.__name__}); it will try again"
        log.warning("gmail sync user=%s failed: %r", account.user_id, e)
    await session.commit()
    return summary


async def apply_rule(
    session: AsyncSession,
    client: httpx.AsyncClient,
    settings: Settings,
    account: GmailAccount,
    rule: MailRule,
    days: int = 30,
    limit: int = 300,
) -> dict:
    """Run a rule on past mail from its sender ("Apply to the last 30 days" in Settings). Each email goes
    through the same steps as in a check, so job emails among it are still handled as job emails."""
    summary = {"checked": 0, "job_emails": 0, "updated": 0, "unmatched": 0, "filed": 0, "jobs_added": 0}
    gmail = await open_gmail(client, settings, account)
    rules = await mail_rules.for_user(session, account.user_id)
    jobnet_mail.start_check()
    since = datetime.now(UTC) - timedelta(days=days)
    ids = await gmail.search_ids(f"{mail_rules.search_query(rule)} {SEARCH} after:{int(since.timestamp())}", limit)
    done = (
        set(
            (
                await session.scalars(
                    select(GmailMessage.gmail_id).where(
                        GmailMessage.user_id == account.user_id, GmailMessage.gmail_id.in_(ids)
                    )
                )
            ).all()
        )
        if ids
        else set()
    )
    for mid in ids:
        if mid in done:
            continue
        try:
            mail = await gmail.message(mid)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                continue
            raise
        summary["checked"] += 1
        if not mail_rules.matches(rule, mail):
            continue
        msg = await handle(session, gmail, account, mail, rules, client, summary)
        if msg and msg.kind in (JOB_ALERT, FILED):
            summary["filed"] += 1
        elif msg:
            summary["job_emails"] += 1
        await session.commit()
        push.discard_queued(session)
    summary["jobnet_blocked"] = bool(summary.get("jobnet_blocked"))
    return summary


async def sync_all(maker: async_sessionmaker, client: httpx.AsyncClient | None = None) -> dict:
    settings = get_settings()
    if not settings.google_client_secret:
        return {}
    own = client is None
    client = client or httpx.AsyncClient()
    results = {}
    try:
        async with maker() as session:
            for account in (await session.scalars(select(GmailAccount))).all():
                if account.last_error.startswith("Gmail access was removed"):
                    continue  # waits for the user to connect again
                results[account.user_id] = await sync_account(session, client, settings, account)
    finally:
        if own:
            await client.aclose()
    log.info("gmail sync %s", results)
    return results


async def undo(session: AsyncSession, gmail: Gmail | None, msg: GmailMessage) -> None:
    """Put things back: email to the Inbox, previous status, and remove a job the email created."""
    job = (
        await session.scalar(
            select(Job).where(Job.id == msg.job_id, Job.user_id == msg.user_id).options(selectinload(Job.events))
        )
        if msg.job_id
        else None
    )
    if gmail and msg.moved:
        # Take off the user's labels and their parents (older emails may have been filed under a parent)
        ours = await gmail.existing_label_ids(with_parents((await kind_labels(session, msg.user_id)).values()))
        await gmail.modify(msg.gmail_id, add=["INBOX"], remove=ours)
        msg.moved = False
    if job is not None:
        if msg.action == "created_job":
            await session.delete(job)
        else:
            if msg.previous_status and job.status != msg.previous_status:
                job.status = msg.previous_status
                if msg.kind == CONFIRMATION:
                    job.applied_at = job.follow_up_on = None
                job.events.append(Event(kind="status", text=f"{_TO[msg.kind]} → {msg.previous_status} (email undone)"))
            job.updated_at = datetime.now(UTC)
    msg.action = "undone"
    msg.job_id = None
