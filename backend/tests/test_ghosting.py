"""Applications with no reply become ghosted after the user's number of days."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.models import Job, Status, User, UserSettings
from app.services import ghosting
from tests.conftest import new_client, signup


async def _user(maker, n: int, days: int | None) -> int:
    async with maker() as s:
        u = User(email=f"g{n}@example.com", name="")
        s.add(u)
        await s.flush()
        s.add(UserSettings(user_id=u.id, **({} if days is None else {"ghost_after_days": days})))
        await s.commit()
        return u.id


async def _job(maker, uid: int, title: str, status: Status, applied_days_ago: int | None) -> int:
    applied = datetime.now(UTC) - timedelta(days=applied_days_ago) if applied_days_ago is not None else None
    async with maker() as s:
        j = Job(user_id=uid, title=title, company="Acme", dedup_key=title, status=status, applied_at=applied)
        s.add(j)
        await s.commit()
        return j.id


async def _statuses(maker, uid: int) -> dict[str, str]:
    async with maker() as s:
        return {j.title: j.status for j in (await s.scalars(select(Job).where(Job.user_id == uid))).all()}


async def test_old_applications_become_ghosted(maker):
    uid = await _user(maker, 1, None)  # default: 30 days
    await _job(maker, uid, "old", Status.applied, 40)
    await _job(maker, uid, "recent", Status.applied, 10)
    await _job(maker, uid, "old interview", Status.interview, 40)
    await _job(maker, uid, "saved", Status.saved, None)
    off = await _user(maker, 2, 0)  # 0 = never
    await _job(maker, off, "old", Status.applied, 90)

    assert await ghosting.mark_all(maker) == {"ghosted": 1}
    assert await _statuses(maker, uid) == {
        "old": "ghosted",
        "recent": "applied",
        "old interview": "interview",
        "saved": "saved",
    }
    assert (await _statuses(maker, off))["old"] == "applied"
    async with maker() as s:
        job = await s.scalar(
            select(Job).where(Job.user_id == uid, Job.title == "old").options(selectinload(Job.events))
        )
        assert job.follow_up_on is None
        assert any("No reply 30 days" in e.text for e in job.events)

    assert await ghosting.mark_all(maker) == {"ghosted": 0}  # nothing twice


async def test_setting_is_saved_and_applies_right_away(maker):
    async with new_client() as a, new_client() as b:
        await signup(a, "a@example.com")
        await signup(b, "b@example.com")
        s = (await a.get("/api/settings")).json()
        assert s["ghost_after_days"] == 30
        mine = (await a.post("/api/jobs", json={"title": "Data Engineer", "company": "Acme"})).json()["id"]
        theirs = (await b.post("/api/jobs", json={"title": "Data Engineer", "company": "Acme"})).json()["id"]
        async with maker() as ses:
            for jid in (mine, theirs):
                j = await ses.get(Job, jid)
                j.status, j.applied_at = Status.applied, datetime.now(UTC) - timedelta(days=10)
            await ses.commit()

        out = (await a.put("/api/settings", json={**s, "ghost_after_days": 7})).json()
        assert out["ghost_after_days"] == 7
        assert (await a.get(f"/api/jobs/{mine}")).json()["status"] == "ghosted"
        assert (await b.get(f"/api/jobs/{theirs}")).json()["status"] == "applied"  # other users untouched
        assert (await a.put("/api/settings", json={**s, "ghost_after_days": -1})).status_code == 422
