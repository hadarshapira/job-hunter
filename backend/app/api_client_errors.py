"""Crashes in the browser app, written to the API log so phone-only problems can be diagnosed.

`docker compose logs api | grep "client error"`. Nothing is stored in the database.
"""

import logging

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.auth import COOKIE, _serializer
from app.config import get_settings

router = APIRouter(prefix="/api", tags=["client-errors"])
log = logging.getLogger("jobhunter.client")


class ClientError(BaseModel):
    message: str = Field(default="", max_length=2000)
    stack: str = Field(default="", max_length=8000)
    url: str = Field(default="", max_length=500)


def _uid(request: Request) -> int | None:
    try:
        return _serializer(get_settings()).loads(request.cookies.get(COOKIE, "")).get("uid")
    except Exception:  # noqa: BLE001 - signed out or a bad cookie: still log the error
        return None


@router.post("/client-errors", status_code=204)
async def client_error(body: ClientError, request: Request) -> None:
    ua = request.headers.get("user-agent", "")[:300]
    log.warning("client error user=%s page=%s ua=%s: %s\n%s", _uid(request), body.url, ua, body.message, body.stack)
