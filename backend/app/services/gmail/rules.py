"""The user's mail rules: "mail from X gets label Y, is marked read and leaves the Inbox".

Rules are tried in order (position); the first that matches the sender wins. A job email (confirmation,
rejection, interview) is handled by the status rules first, so a LinkedIn rejection still updates the
job and goes to the rejection label even though a rule files LinkedIn mail elsewhere. A rule with
collect_jobs also reads the jobs in the emails a job-alert parser recognises (services/mail_sources/).
"""

import re
import unicodedata

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MailRule
from app.services.gmail.client import Gmail, Mail

# Ready-made rules offered in Settings (the user adds the ones they want)
PRESETS = [
    {
        "name": "LinkedIn job alerts",
        "from_match": "jobalerts-noreply@linkedin.com",
        "from_name": "",
        "label": "עבודה/שונות",
        "mark_read": True,
        "archive": True,
        "collect_jobs": True,
    },
    {
        "name": "LinkedIn",
        "from_match": "@linkedin.com",
        "from_name": "",
        "label": "LinkedIn",
        "mark_read": True,
        "archive": True,
        "collect_jobs": False,
    },
    {
        "name": "JobNet smart agent",
        "from_match": "info@jobnet.co.il",
        "from_name": "הסוכן החכם של ג'ובנט",
        "label": "עבודה/שונות",
        "mark_read": True,
        "archive": True,
        "collect_jobs": True,
    },
]

_QUOTES = re.compile(r"[\"'`׳״‘’“”]")


def normalize_name(name: str) -> str:
    """Sender names compare without case, spacing or kind of quote (ג'ובנט = ג׳ובנט = ג’ובנט)."""
    name = unicodedata.normalize("NFKC", name or "")
    return " ".join(_QUOTES.sub("", name).lower().split())


def clean_match(value: str) -> str:
    """ "Info@JobNet.co.il " -> "info@jobnet.co.il"; "linkedin.com" -> "@linkedin.com"."""
    v = (value or "").strip().lower()
    if v and "@" not in v:
        v = "@" + v
    return v


def matches(rule: MailRule, mail: Mail) -> bool:
    want = clean_match(rule.from_match)
    sender = mail.sender_email.lower()
    if not want or not sender:
        return False
    if want.startswith("@"):
        domain = want[1:]
        ok = mail.sender_domain == domain or mail.sender_domain.endswith("." + domain)
    else:
        ok = sender == want
    if ok and rule.from_name.strip():
        ok = normalize_name(rule.from_name) == normalize_name(mail.sender_name)
    return ok


def first_match(rules: list[MailRule], mail: Mail) -> MailRule | None:
    return next((r for r in rules if r.enabled and matches(r, mail)), None)


async def for_user(session: AsyncSession, user_id: int) -> list[MailRule]:
    return list(
        (
            await session.scalars(
                select(MailRule).where(MailRule.user_id == user_id).order_by(MailRule.position, MailRule.id)
            )
        ).all()
    )


def search_query(rule: MailRule) -> str:
    """Gmail search for the mail this rule covers (used by "Apply to past mail")."""
    want = clean_match(rule.from_match)
    return f"from:{want[1:] if want.startswith('@') else want}"


async def file(gmail: Gmail, mail: Mail, rule: MailRule) -> bool:
    """Label / mark read / archive as the rule says. Mail already filed that way is left alone.
    Returns whether Gmail was changed."""
    add = [await gmail.label_id(rule.label)] if rule.label else []
    remove = [
        x for x in (["UNREAD"] if rule.mark_read else []) + (["INBOX"] if rule.archive else []) if x in mail.labels
    ]
    add = [x for x in add if x not in mail.labels]
    if not add and not remove:
        return False
    await gmail.modify(mail.id, add=add, remove=remove)
    return True
