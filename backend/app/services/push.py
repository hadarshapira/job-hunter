"""Push notifications (Web Push) to the user's phones and browsers.

Code that changes something queues a notification on the database session with `queue()`, and the
caller sends the queue with `send_queued()` right after committing, so nothing is announced that was
then rolled back. Sending never fails the caller: a push service that is down is logged and skipped,
and a subscription the browser dropped (404/410) is deleted. Without VAPID keys in .env nothing is sent.
"""

import asyncio
import json
import logging
from dataclasses import dataclass

from pywebpush import WebPushException, webpush
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.models import PushSubscription

log = logging.getLogger("jobhunter.push")
_KEY = "push"


@dataclass
class Note:
    user_id: int
    title: str
    body: str
    url: str = "/"
    tag: str = ""  # a newer notification with the same tag replaces the older one


def enabled(settings: Settings | None = None) -> bool:
    s = settings or get_settings()
    return bool(s.vapid_public_key and s.vapid_private_key)


def queue(session: AsyncSession, note: Note) -> None:
    session.info.setdefault(_KEY, []).append(note)


def _subject(s: Settings) -> str:
    return s.vapid_subject or s.public_url or "mailto:admin@example.com"


def _send(sub: PushSubscription, payload: str, s: Settings) -> None:
    webpush(
        subscription_info={"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}},
        data=payload,
        vapid_private_key=s.vapid_private_key,
        vapid_claims={"sub": _subject(s)},
        ttl=24 * 3600,
        timeout=10,
    )


async def send(session: AsyncSession, notes: list[Note]) -> int:
    """Send now to every device of each note's user. Returns how many pushes went out."""
    s = get_settings()
    if not notes or not enabled(s):
        return 0
    sent = 0
    dead: set[PushSubscription] = set()
    for user_id in dict.fromkeys(n.user_id for n in notes):
        subs = (await session.scalars(select(PushSubscription).where(PushSubscription.user_id == user_id))).all()
        for note in (n for n in notes if n.user_id == user_id):
            payload = json.dumps({"title": note.title, "body": note.body, "url": note.url, "tag": note.tag})
            for sub in subs:
                if sub in dead:
                    continue
                try:
                    await asyncio.to_thread(_send, sub, payload, s)
                    sent += 1
                except WebPushException as e:
                    code = e.response.status_code if e.response is not None else None
                    if code in (404, 410):  # unsubscribed or expired: forget this device
                        dead.add(sub)
                        await session.delete(sub)
                    else:
                        log.warning("push to user=%s failed: %s", user_id, e)
                except Exception as e:  # noqa: BLE001 - a notification must never break the caller
                    log.warning("push to user=%s failed: %r", user_id, e)
    await session.commit()
    return sent


def discard_queued(session: AsyncSession) -> None:
    """Drop what was queued (a catch-up over past mail shouldn't buzz the phone for every email)."""
    session.info.pop(_KEY, None)


async def send_queued(session: AsyncSession) -> int:
    """Send what was queued on this session (call after commit)."""
    notes = session.info.pop(_KEY, [])
    return await send(session, notes)
