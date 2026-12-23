"""Mark applications that never got an answer as ghosted.

An application still on *applied* (no confirmation of interest, interview or rejection moved it on)
whose apply date is older than the user's `ghost_after_days` becomes *ghosted*, with a timeline line.
0 days = off. A reply that arrives later still moves the job on (see gmail/sync.py `_FROM`).
"""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.models import Event, Job, Status, UserSettings

log = logging.getLogger(__name__)
DEFAULT_DAYS = 30


async def mark_for_user(session: AsyncSession, user_id: int, days: int, now: datetime | None = None) -> int:
    """Ghost this user's applications older than `days`; returns how many changed. Doesn't commit."""
    if days <= 0:
        return 0
    from app.api import _apply_status  # shared with manual status changes

    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    jobs = (
        await session.scalars(
            select(Job)
            .where(Job.user_id == user_id, Job.status == Status.applied, Job.applied_at < cutoff)
            .options(selectinload(Job.events))
        )
    ).all()
    for job in jobs:
        _apply_status(job, Status.ghosted)
        job.events.append(Event(kind="note", text=f"No reply {days} days after applying: marked ghosted"))
        job.updated_at = datetime.now(UTC)
    return len(jobs)


async def mark_all(maker: async_sessionmaker) -> dict:
    """Worker task: every user who has it on."""
    summary: dict[int, int] = {}
    async with maker() as session:
        for s in (await session.scalars(select(UserSettings).where(UserSettings.ghost_after_days > 0))).all():
            if n := await mark_for_user(session, s.user_id, s.ghost_after_days):
                summary[s.user_id] = n
        await session.commit()
    if summary:
        log.info("marked ghosted: %s", summary)
    return {"ghosted": sum(summary.values())}
