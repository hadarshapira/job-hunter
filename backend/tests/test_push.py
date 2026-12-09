"""Push notifications: devices per user, and a notification for every change a job email makes."""

import json

import httpx
import pytest
from pywebpush import WebPushException

from app.config import get_settings
from app.services import push
from tests.conftest import signup
from tests.test_gmail import FakeGoogle, add_job, connect, job

SUB = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": {"p256dh": "BPk", "auth": "xyz"}}


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "BPublicKey")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "private")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-secret-value")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def sent(monkeypatch):
    """Pushes that would go out: (endpoint, payload)."""
    out: list[tuple[str, dict]] = []
    monkeypatch.setattr(push, "_send", lambda sub, payload, s: out.append((sub.endpoint, json.loads(payload))))
    return out


@pytest.fixture
def google(monkeypatch):
    from app import api_gmail

    g = FakeGoogle()
    monkeypatch.setattr(api_gmail, "http_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(g.handler)))
    return g


async def test_devices_and_test_push(authed, client, sent):
    st = (await authed.get("/api/notifications")).json()
    assert st == {"enabled": True, "public_key": "BPublicKey", "devices": 0}
    assert (await authed.post("/api/notifications/test")).status_code == 400
    r = await authed.post(
        "/api/notifications/devices",
        json=SUB,
        headers={"user-agent": "Mozilla/5.0 (Linux; Android 14) Chrome/131.0 Mobile Safari/537.36"},
    )
    assert r.json()["devices"] == 1
    await authed.post("/api/notifications/devices", json=SUB)  # same browser again: still one device
    assert (await authed.get("/api/notifications")).json()["devices"] == 1
    assert (await authed.post("/api/notifications/test")).json() == {"sent": 1}
    assert sent[0][0] == SUB["endpoint"] and sent[0][1]["title"] == "JobHunter"

    bad = dict(SUB, endpoint="http://evil.example/x")
    assert (await authed.post("/api/notifications/devices", json=bad)).status_code == 422

    r = await authed.post("/api/notifications/devices/remove", json={"endpoint": SUB["endpoint"]})
    assert r.json()["devices"] == 0


async def test_devices_are_per_user(authed, client):
    await authed.post("/api/notifications/devices", json=SUB)
    await authed.post("/api/auth/logout")
    await signup(client, "other@example.com")
    assert (await client.get("/api/notifications")).json()["devices"] == 0
    # Another user can't remove someone else's device by its address
    await client.post("/api/notifications/devices/remove", json={"endpoint": SUB["endpoint"]})
    await client.post("/api/auth/logout")
    r = await client.post("/api/auth/login", json={"email": "dana@example.com", "password": "correct-horse-1"})
    assert r.status_code == 200
    assert (await client.get("/api/notifications")).json()["devices"] == 1


async def test_off_without_keys(authed, monkeypatch):
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "")
    get_settings.cache_clear()
    assert (await authed.get("/api/notifications")).json()["enabled"] is False
    assert (await authed.post("/api/notifications/devices", json=SUB)).status_code == 400


async def test_job_emails_notify_status_and_label(authed, google, sent):
    claroty = await add_job(authed, "Data Platform Engineer", "Claroty", status="applied")
    await authed.post("/api/notifications/devices", json=SUB)
    await connect(authed, google)
    google.add(
        "1",
        "Interview with Claroty",
        "We'd like to invite you to an interview for the Data Platform Engineer role.",
        sender="Noa from Claroty <noa@claroty.com>",
    )
    google.add(
        "2",
        "Thank you for applying to Globex",
        "We received your application for the Data Engineer position.",
        sender="Globex <jobs@globex.example>",
    )
    google.add("3", "Lunch on Friday?", "Want to grab lunch?", sender="friend@gmail.com")
    await authed.post("/api/gmail/sync")
    notes = {p["title"]: p for _, p in sent}
    interview = notes["Claroty: Interview invitation"]
    assert "Status: applied → interview" in interview["body"]
    assert "Email moved to Job search/Interview" in interview["body"]
    assert interview["url"] == f"/jobs/{claroty}"
    added = notes["Globex: Application received"]  # applied somewhere the app didn't know: job added
    assert "New job added as applied" in added["body"] and "Job search/Applied" in added["body"]
    assert len(sent) == 2  # nothing for mail that isn't about a job

    # Manual changes in the app don't notify (you made them)
    sent.clear()
    await authed.patch(f"/api/jobs/{claroty}", json={"status": "offer"})
    assert sent == [] and (await job(authed, claroty))["status"] == "offer"


async def test_expired_device_is_forgotten(authed, monkeypatch):
    await authed.post("/api/notifications/devices", json=SUB)

    def gone(sub, payload, s):
        raise WebPushException("gone", response=httpx.Response(410))

    monkeypatch.setattr(push, "_send", gone)
    assert (await authed.post("/api/notifications/test")).json() == {"sent": 0}
    assert (await authed.get("/api/notifications")).json()["devices"] == 0
