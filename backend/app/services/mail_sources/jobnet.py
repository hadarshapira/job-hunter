"""JobNet's "smart agent" emails (info@jobnet.co.il, "הסוכן החכם של ג'ובנט").

Each email lists job cards (up to 6 per category): title, a teaser of about 150 characters, company
("חברה:"), date ("תאריך עדכון:"), broad region ("אזור:") and a link with the position id. The full job
comes from the job page (sites/jobnet.py), read once and cached in posting_cache; the email's link
(which ends in AutoSendCV=true) is never opened.

If the page can't be read (outside Israel without a VPN JobNet answers 403), the job is kept with the
email's teaser and flagged sites.jobnet.PARTIAL; refresh_partial() tries the page again on later checks.
"""

import asyncio
import logging
import random
import re
from datetime import UTC, datetime, timedelta

import httpx
from selectolax.lexbor import LexborHTMLParser
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.collectors import Posting
from app.models import Event, Job, PostingCache, UserSettings, WorkMode
from app.services import matching
from app.services.agencies import is_agency
from app.services.dedup import dedup_key
from app.services.filters import title_matches
from app.services.geo import geocode, haversine_km
from app.services.gmail.client import Mail
from app.services.importer import ParsedJob, guess_work_mode
from app.services.mail_sources import Read
from app.services.quality import assess
from app.services.sites.jobnet import PARTIAL, _date, fetch_jobnet, job_url, jobnet_position_id, split_cities

log = logging.getLogger("jobhunter.jobnet")
SENDER = "info@jobnet.co.il"
DELAY = (2.0, 4.0)  # seconds between job pages
MAX_PAGES = 30  # job pages read per Gmail check (all users); the rest are read on later checks
MAX_CITIES = 15  # places looked up per job to find the nearest one
RETRY_DAYS = 3  # how long a job with only the email's summary keeps being retried
_LABELS = {"חברה:": "company", "תאריך עדכון:": "date", "אזור:": "region"}

# Pages read in this process's current check: shared by all users, reset by start_check()
_budget = {"left": MAX_PAGES}


def start_check() -> None:
    _budget["left"] = MAX_PAGES


async def _pause() -> None:
    await asyncio.sleep(random.uniform(*DELAY))


def parse_cards(html: str) -> list[dict]:
    """The job cards of one email, in order: {id, title, teaser, company, date, region}."""
    tree = LexborHTMLParser(html or "")
    root = tree.body or tree.root
    if root is None:
        return []
    cards: list[dict] = []
    seg: list[tuple[str, str]] = []
    for node in root.traverse(include_text=False):
        if node.tag == "a":
            pid = jobnet_position_id(node.attributes.get("href") or "")
            if pid:
                if card := _card(seg, pid):
                    cards.append(card)
                seg = []
        elif node.tag == "h3" or (node.tag in ("p", "div") and _leaf(node)):
            text = " ".join(node.text(separator=" ").split())
            if text:
                seg.append(("h3" if node.tag == "h3" else "p", text))
    return list({c["id"]: c for c in cards}.values())


def _leaf(node) -> bool:
    """A block with text only (the teaser is a <p>, or a <div> inside one), not a layout block around others."""
    return all(n.mem_id == node.mem_id for n in node.css("h3, p, div, table, a"))  # css() includes the node itself


def _card(seg: list[tuple[str, str]], pid: str) -> dict | None:
    fields: dict = {"id": pid}
    first_label = None
    for i, (tag, text) in enumerate(seg):
        for label, key in _LABELS.items():
            if tag == "h3" and text.startswith(label):
                fields[key] = text[len(label) :].strip()
                first_label = i if first_label is None else first_label
    if first_label is None:
        return None
    title_at = next((i for i in range(first_label - 1, -1, -1) if seg[i][0] == "h3"), None)
    if title_at is None:
        return None
    fields["title"] = seg[title_at][1]
    fields["teaser"] = " ".join(t for tag, t in seg[title_at + 1 : first_label] if tag == "p")
    return fields


async def _page(session: AsyncSession, client: httpx.AsyncClient, pid: str) -> tuple[ParsedJob | None, bool]:
    """The job page, from the cache or read now. Returns (job or None, refused-by-the-site)."""
    key = f"jobnet:{pid}"
    cached = await session.get(PostingCache, key)
    if cached is not None:
        d = cached.data
        return (
            ParsedJob(
                title=d.get("title", ""),
                company=d.get("company", ""),
                location=d.get("location", ""),
                work_mode=d.get("work_mode") or WorkMode.unknown,
                description=d.get("description", ""),
                posted_at=datetime.fromisoformat(d["posted_at"]).date() if d.get("posted_at") else None,
                extra={"cities": d.get("cities", []), "vague_location": True},
            ),
            False,
        )
    if _budget["left"] <= 0:
        return None, False
    _budget["left"] -= 1
    await _pause()
    try:
        parsed = await fetch_jobnet(client, pid)
    except httpx.HTTPStatusError as e:
        return None, e.response.status_code == 403
    except httpx.HTTPError:
        return None, False
    if parsed is not None:
        session.add(
            PostingCache(
                key=key,
                fetched_at=datetime.now(UTC),
                data={
                    "title": parsed.title,
                    "company": parsed.company,
                    "location": parsed.location,
                    "work_mode": str(parsed.work_mode),
                    "description": parsed.description,
                    "posted_at": parsed.posted_at.isoformat() if parsed.posted_at else None,
                    "cities": parsed.extra.get("cities", []),
                },
            )
        )
        await session.flush()
    return parsed, False


async def nearest(
    session: AsyncSession, client: httpx.AsyncClient, places: list[str], s: UserSettings
) -> tuple[str, float, float] | None:
    """Of the places a job may be in, the one nearest the user's home: (name, lat, lon)."""
    if s.home_lat is None or s.home_lon is None:
        return None
    best = None
    for place in places[:MAX_CITIES]:
        hit = await geocode(session, client, f"{place}, Israel")
        if hit is None:
            continue
        d = haversine_km(s.home_lat, s.home_lon, hit[0], hit[1])
        if best is None or d < best[0]:
            best = (d, place, hit[0], hit[1])
    return (best[1], best[2], best[3]) if best else None


class JobNet:
    name = "jobnet"
    label = "JobNet"

    def matches(self, mail: Mail) -> bool:
        return mail.sender_email == SENDER and "positionid=" in mail.html.lower()

    async def read(self, session: AsyncSession, client: httpx.AsyncClient, mail: Mail, s: UserSettings) -> Read:
        out = Read(postings=[])
        for card in parse_cards(mail.html):
            # A job the filters will drop anyway (title, hidden employer) costs no page request
            wanted = title_matches(
                card.get("title", ""), s.title_keywords or [], s.exclude_keywords or [], s.senior_only
            ) and not (
                s.skip_agencies and is_agency(card.get("company", ""), card.get("teaser", ""), card.get("title", ""))
            )
            page, refused = await _page(session, client, card["id"]) if wanted else (None, False)
            out.blocked = out.blocked or refused
            if page is not None:
                job = page
                job.title = job.title or card.get("title", "")
                job.company = job.company or card.get("company", "")
            else:
                region = card.get("region", "")
                job = ParsedJob(
                    title=card.get("title", ""),
                    company=card.get("company", ""),
                    location=region,
                    description=card.get("teaser", ""),
                    work_mode=guess_work_mode(card.get("title", ""), card.get("teaser", "")),
                    posted_at=_date(card.get("date", "")),
                    extra={"cities": split_cities(region), "vague_location": True, "more_issues": [PARTIAL]},
                )
            posting = Posting(job=job, source="jobnet", external_id=card["id"], url=job_url(card["id"]), country="IL")
            # The teaser often names the city ("מיקום - ירושלים"): try that first, then the listed places
            places = [m.strip() for m in re.findall(r"מיקום\s*[-:]\s*([^-\n,]+)", card.get("teaser", ""))]
            if hit := await nearest(session, client, places + job.extra.get("cities", []), s):
                job.location, posting.lat, posting.lon = hit[0], hit[1], hit[2]
                job.extra["vague_location"] = False
            out.postings.append(posting)
        return out


SOURCE = JobNet()


async def refresh_partial(session: AsyncSession, client: httpx.AsyncClient, user_id: int) -> int:
    """Read the page of this user's JobNet jobs that only have the email's summary (recent ones only).
    Updates the description and re-grades them. Returns how many were completed."""
    since = datetime.now(UTC) - timedelta(days=RETRY_DAYS)
    jobs = (
        await session.scalars(
            select(Job)
            .where(Job.user_id == user_id, Job.source == "jobnet", Job.created_at >= since)
            .options(selectinload(Job.events))
        )
    ).all()
    done = 0
    for job in jobs:
        if PARTIAL not in (job.parse_issues or "") or _budget["left"] <= 0:
            continue
        pid = jobnet_position_id(job.url or "")
        page, _ = await _page(session, client, pid) if pid else (None, False)
        if page is None:
            continue
        page.location = job.location or page.location  # keep the nearest place already worked out
        page, problems = assess(page)
        job.title, job.description = page.title or job.title, page.description
        job.company = page.company or job.company
        if page.work_mode != WorkMode.unknown:
            job.work_mode = page.work_mode
        job.posted_at = page.posted_at or job.posted_at
        job.parse_issues = "\n".join(problems)
        job.dedup_key = dedup_key(job.title, job.company, job.location)
        job.events.append(Event(kind="note", text="Full description read from JobNet"))
        await matching.apply_one(session, job)
        done += 1
    if done:
        log.info("jobnet user=%s completed %d jobs", user_id, done)
    return done
