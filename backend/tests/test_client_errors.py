"""Browser crashes are written to the API log, signed in or not."""

import logging


async def test_client_error_is_logged(authed, client, caplog):
    me = (await authed.get("/api/auth/me")).json()
    with caplog.at_level(logging.WARNING, logger="jobhunter.client"):
        r = await authed.post(
            "/api/client-errors",
            json={"message": "x is undefined", "stack": "at Settings", "url": "/settings"},
            headers={"user-agent": "Mozilla/5.0 (Linux; Android 14)"},
        )
    assert r.status_code == 204
    line = caplog.records[-1].getMessage()
    assert "x is undefined" in line and "/settings" in line and "Android" in line and f"user={me['id']}" in line


async def test_client_error_signed_out_and_size_capped(client, caplog):
    with caplog.at_level(logging.WARNING, logger="jobhunter.client"):
        assert (await client.post("/api/client-errors", json={"message": "boom"})).status_code == 204
    assert "user=None" in caplog.records[-1].getMessage()
    assert (await client.post("/api/client-errors", json={"message": "x" * 5000})).status_code == 422
