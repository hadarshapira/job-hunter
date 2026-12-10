"""LinkedIn job-alert emails (jobalerts-noreply@linkedin.com, "Your job alert for ...").

The plain-text part lists cards separated by dashed lines: title / company / place / a few badges
("Fast growing", "Top applicant") / "View job: https://www.linkedin.com/comm/jobs/view/<id>/?...".
The job id is all we need: the full posting comes from the public job page, through the same reader
and cache as the LinkedIn search (collectors/linkedin.read_cards). Only cards whose title fits the
user's search are read, so an alert full of unrelated jobs costs no requests.
"""

import re

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.collectors import Posting
from app.collectors import linkedin as li
from app.models import UserSettings, WorkMode
from app.services.filters import title_matches
from app.services.gmail.client import Mail
from app.services.importer import ParsedJob
from app.services.ingest import _locate
from app.services.mail_sources import Read

MAX_PAGES = 15  # job pages read per email
_SEPARATOR = re.compile(r"\n\s*-{5,}\s*\n")
# The email's opening lines, before the first card ("Your job alert for ...", "3 new jobs match your preferences.")
_HEADER = re.compile(r"^(your job alert|\d+\+? new jobs?\b|.*match(es)? your preferences)", re.I)
_VIEW = re.compile(r"View job:\s*(https?://\S*?/jobs/view/(\d{6,})\S*)", re.I)


def parse_cards(plain: str) -> list[li.Card]:
    cards: dict[str, li.Card] = {}
    for chunk in _SEPARATOR.split(plain or ""):
        m = _VIEW.search(chunk)
        if not m:
            continue
        lines = [ln.strip() for ln in chunk[: m.start()].splitlines() if ln.strip()]
        lines = [ln for ln in lines if not _HEADER.match(ln)]
        if len(lines) < 2:
            continue
        jid = m.group(2)
        cards.setdefault(
            jid,
            li.Card(
                id=jid,
                title=lines[0],
                company=lines[1],
                location=lines[2] if len(lines) > 2 else "",
                url=f"https://www.linkedin.com/jobs/view/{jid}/",
                posted=None,
            ),
        )
    return list(cards.values())


class LinkedInAlert:
    name = "linkedin_alert"
    label = "LinkedIn"

    def matches(self, mail: Mail) -> bool:
        return mail.sender_email.startswith("jobalerts-noreply@") and mail.sender_domain.endswith("linkedin.com")

    async def read(self, session: AsyncSession, client: httpx.AsyncClient, mail: Mail, s: UserSettings) -> Read:
        cards = parse_cards(mail.plain)
        wanted = [
            c for c in cards if title_matches(c.title, s.title_keywords or [], s.exclude_keywords or [], s.senior_only)
        ]
        errors: list[str] = []
        postings = await li.read_cards(session, client, wanted, errors, {}, max_details=MAX_PAGES)
        have = {p.external_id for p in postings}
        # Not read (title doesn't fit, or LinkedIn limited us): the card alone. The filters decide; a kept
        # one has no description yet and shows "Retry import".
        for c in cards:
            if c.id not in have:
                place = f"{c.location}, Israel" if c.location else "Israel"
                job = ParsedJob(title=c.title, company=c.company, location=place, work_mode=WorkMode.unknown)
                postings.append(Posting(job=job, source="linkedin", external_id=c.id, url=c.url, country="IL"))
        await _locate(session, client, postings)
        return Read(postings=postings, notes=errors)


SOURCE = LinkedInAlert()
