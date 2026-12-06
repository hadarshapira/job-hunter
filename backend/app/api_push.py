"""Push notifications: each browser or installed app the user turns them on in. Scoped to the signed-in user."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_user
from app.config import Settings, get_settings
from app.db import get_session
from app.models import PushSubscription, User
from app.services import push

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


class PushStatus(BaseModel):
    enabled: bool  # the server has keys, so notifications can be sent
    public_key: str = ""
    devices: int = 0  # how many of the user's browsers/apps get them


class Keys(BaseModel):
    p256dh: str = Field(min_length=1, max_length=200)
    auth: str = Field(min_length=1, max_length=100)


class Subscription(BaseModel):
    """What the browser's PushSubscription.toJSON() gives."""

    endpoint: str = Field(min_length=8, max_length=2000)
    keys: Keys


class Endpoint(BaseModel):
    endpoint: str


def _device(request: Request) -> str:
    ua = request.headers.get("user-agent", "")
    browser = next(
        (
            name
            for key, name in (("Edg/", "Edge"), ("Chrome", "Chrome"), ("Firefox", "Firefox"), ("Safari", "Safari"))
            if key in ua
        ),
        "Browser",
    )
    system = next((s for s in ("Android", "iPhone", "iPad", "Windows", "Mac OS", "Linux") if s in ua), "")
    return f"{browser} on {system}" if system else browser


async def _count(session: AsyncSession, user: User) -> int:
    return (
        await session.scalar(
            select(func.count()).select_from(PushSubscription).where(PushSubscription.user_id == user.id)
        )
        or 0
    )


@router.get("", response_model=PushStatus)
async def status(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    return PushStatus(
        enabled=push.enabled(settings), public_key=settings.vapid_public_key, devices=await _count(session, user)
    )


@router.post("/devices", response_model=PushStatus)
async def subscribe(
    body: Subscription,
    request: Request,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    if not push.enabled(settings):
        raise HTTPException(400, "Notifications aren't set up on the server (VAPID keys in .env)")
    if not body.endpoint.startswith("https://"):
        raise HTTPException(422, "Not a push service address")
    # One browser = one subscription. If someone else was signed in on it before, it's yours now.
    sub = await session.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint))
    if sub is None:
        sub = PushSubscription(endpoint=body.endpoint)
        session.add(sub)
    sub.user_id, sub.p256dh, sub.auth, sub.device = user.id, body.keys.p256dh, body.keys.auth, _device(request)[:300]
    await session.commit()
    return PushStatus(enabled=True, public_key=settings.vapid_public_key, devices=await _count(session, user))


@router.post("/devices/remove", response_model=PushStatus)
async def unsubscribe(
    body: Endpoint,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    await session.execute(
        delete(PushSubscription).where(PushSubscription.user_id == user.id, PushSubscription.endpoint == body.endpoint)
    )
    await session.commit()
    return PushStatus(
        enabled=push.enabled(settings), public_key=settings.vapid_public_key, devices=await _count(session, user)
    )


@router.post("/test")
async def test(user: User = Depends(current_user), session: AsyncSession = Depends(get_session)):
    if not await _count(session, user):
        raise HTTPException(400, "Turn on notifications on this device first")
    sent = await push.send(session, [push.Note(user.id, "JobHunter", "Notifications work ✓", "/settings", tag="test")])
    return {"sent": sent}
