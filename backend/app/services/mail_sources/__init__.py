"""Job alerts in email: read the jobs listed in an email and turn them into Postings.

A mail rule with "collect jobs" on (services/gmail/rules.py) hands each email it matches to the source
here that recognises it. The postings then go through the same filters as found jobs
(ingest._add_for_user: title, location, agency, duplicates) and are added to the user whose Gmail it is.

To add a sender: a module with `matches(mail)` and `postings(...)`, a synthetic fixture and tests, then
list it in SOURCES. See docs/parsers.md.
"""

from dataclasses import dataclass, field
from typing import Protocol

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.collectors import Posting
from app.models import UserSettings
from app.services.gmail.client import Mail


@dataclass
class Read:
    """What one job-alert email gave: the postings, and notes for the screen."""

    postings: list[Posting]
    blocked: bool = False  # a job page refused us (JobNet outside Israel): shown in Settings
    notes: list[str] = field(default_factory=list)


class MailSource(Protocol):
    name: str  # "jobnet" | "linkedin_alert"
    label: str  # "JobNet" | "LinkedIn"

    def matches(self, mail: Mail) -> bool: ...

    async def read(
        self, session: AsyncSession, client: httpx.AsyncClient, mail: Mail, settings: UserSettings
    ) -> Read: ...


def sources() -> list[MailSource]:
    from app.services.mail_sources import jobnet, linkedin_alert

    return [jobnet.SOURCE, linkedin_alert.SOURCE]


def source_for(mail: Mail) -> MailSource | None:
    return next((s for s in sources() if s.matches(mail)), None)
