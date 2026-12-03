import copy

import pytest
from sqlalchemy import select

from app.models import CollectionRun, Job
from app.services import ingest
from app.services.agencies import is_agency
from tests import test_discovery as td
from tests.conftest import new_client, signup
from tests.test_discovery import fast_geo, jsearch_key  # noqa: F401 (fixtures)


@pytest.mark.parametrize(
    "company,description,agency",
    [
        (
            "קבוצת יעל תוכנה",
            "תיאור התפקיד: עיצוב, פיתוח ויישום של דרישות עבור עבודות אנליטיקה.",
            True,
        ),  # known, name doesn't say
        ("Yael Korentec Technologies", "Develop and implement data pipelines.", True),
        ("Gotfriends", "Build pipelines.", True),
        ("Experis Israel", "Build pipelines.", True),
        ("אלון גיוס והשמה", "Build pipelines.", True),  # name says so
        ("Northwind Recruitment", "Build pipelines.", True),
        ("Contoso Staffing", "Build pipelines.", True),
        ("Fabrikam", "A global high-tech company in Ness Ziona is looking for a Data Engineer to join.", True),
        (
            "Fabrikam",
            "Fabrikam is hiring a Senior Data Engineer for a large, well-established organization in the Center!",
            True,
        ),
        ("Fabrikam", "לארגון ממשלתי גדול ומוביל טכנולוגית בירושלים דרוש/ה Data Engineer", True),
        ("Fabrikam", "לחברת הייטק מובילה במרכז דרוש/ה מהנדס/ת נתונים", True),
        ("Fabrikam", "We are hiring on behalf of our client, a fintech in Tel Aviv.", True),
        # Real employers
        ("Similarweb", "Similarweb is the leading digital data company. Build pipelines.", False),
        (
            "Bigabid",
            "Bigabid is an innovative technology company. We deliver results for a fast-growing clientele of apps.",
            False,
        ),
        ("Wix", "Join Wix. You'll build data products used by our customers worldwide.", False),
        (
            "Acme",
            "Acme builds trading systems. " + "Spark. " * 60 + "We work for a large international company client.",
            False,
        ),
        ("Yaelix", "Build pipelines.", False),  # starts like a known agency's name only partly
    ],
)
def test_is_agency(company, description, agency):
    assert is_agency(company, description) is agency


async def test_collect_skips_agencies_unless_turned_off(maker, fast_geo, jsearch_key, monkeypatch):  # noqa: F811 (fixtures)
    data = copy.deepcopy(td.JSEARCH)
    data["data"]["jobs"].append(
        {
            **data["data"]["jobs"][0],
            "job_id": "js3",
            "employer_name": "קבוצת יעל תוכנה",
            "job_title": "Senior Data Engineer, DataOps",
            "job_apply_link": "https://li/3",
        }
    )
    monkeypatch.setattr(td, "JSEARCH", data)
    skip = await td.seed(maker, n=1)
    keep = await td.seed(maker, n=2, skip_agencies=False)
    async with td.FakeWeb().client() as c:
        await ingest.collect(maker, client=c)
    assert ("קבוצת יעל תוכנה", "Senior Data Engineer, DataOps") not in await td.titles_for(maker, skip)
    assert ("קבוצת יעל תוכנה", "Senior Data Engineer, DataOps") in await td.titles_for(maker, keep)
    async with maker() as s:
        run = await s.scalar(select(CollectionRun).where(CollectionRun.user_id == skip))
    assert run.stats["sources"]["jsearch"]["agency"] == 1  # shown in the search report


async def test_turning_it_on_removes_new_agency_jobs_only(maker):
    async with new_client() as a, new_client() as b:
        await signup(a, "a@example.com")
        await signup(b, "b@example.com")
        for c in (a, b):
            for title, company, status in (
                ("Data Engineer", "קבוצת יעל תוכנה", "new"),
                ("Data Engineer", "Northwind Recruitment", "applied"),
                ("Data Engineer", "Similarweb", "new"),
            ):
                r = await c.post(
                    "/api/jobs", json={"title": title, "company": company, "location": "Tel Aviv", "status": status}
                )
                assert r.status_code == 201
        s = (await a.get("/api/settings")).json()
        assert s["skip_agencies"] is True  # on by default
        await a.put("/api/settings", json={**s, "skip_agencies": False})
        await a.put("/api/settings", json={**s, "skip_agencies": True})

    async with maker() as s:
        rows = (await s.execute(select(Job.user_id, Job.company, Job.status))).all()
    by_user: dict = {}
    for r in rows:
        by_user.setdefault(r.user_id, set()).add((r.company, r.status))
    a_jobs, b_jobs = sorted(by_user.items())[0][1], sorted(by_user.items())[1][1]
    assert a_jobs == {
        ("Northwind Recruitment", "applied"),
        ("Similarweb", "new"),
    }  # the agency job you applied to stays
    assert ("קבוצת יעל תוכנה", "new") in b_jobs  # other users' jobs untouched
