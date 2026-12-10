"""Mail rules and jobs from job-alert emails (JobNet, LinkedIn job alerts), with a fake Gmail (no network)."""

from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from app import api_gmail
from app.models import GmailMessage, Job, MailRule
from app.services import ingest
from app.services.agencies import is_agency
from app.services.gmail import rules as mail_rules
from app.services.gmail.client import Mail
from app.services.mail_sources import jobnet as jobnet_mail
from app.services.mail_sources import linkedin_alert
from app.services.sites.jobnet import (
    PARTIAL,
    job_url,
    jobnet_position_id,
    parse_jobnet_html,
    split_cities,
)
from tests.conftest import new_client, signup
from tests.test_gmail import FakeGoogle, connect, gmail_secret  # noqa: F401  (fixture used by every test)

FIXTURES = Path(__file__).parent / "fixtures"
JOB_PAGE = (FIXTURES / "jobnet_job.html").read_text(encoding="utf-8")
JOB_EMAIL = (FIXTURES / "jobnet_email.html").read_text(encoding="utf-8")
LINKEDIN_PAGE = (FIXTURES / "linkedin_guest_job.html").read_text(encoding="utf-8")
JOBNET_SENDER = "הסוכן החכם של ג'ובנט <info@jobnet.co.il>"
ALERT_SENDER = "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>"

ALERT_TEXT = """Your job alert for data engineer in Israel
3 new jobs match your preferences.

Senior Data Engineer
ExampleCo
Tel Aviv-Yafo, Tel Aviv District, Israel
Fast growing
View job: https://www.linkedin.com/comm/jobs/view/4100000001/?trackingId=abc%3D&refId=x

---------------------------------------------------------

Marketing Manager
Contoso
Haifa, Israel
View job: https://www.linkedin.com/comm/jobs/view/4100000002/?trackingId=def

---------------------------------------------------------

Senior Data Engineer
ExampleCo
Tel Aviv-Yafo, Tel Aviv District, Israel
View job: https://www.linkedin.com/comm/jobs/view/4100000001/?trackingId=again

---------------------------------------------------------

See all jobs: https://www.linkedin.com/comm/jobs/search?keywords=data
"""


class FakeWeb(FakeGoogle):
    """Gmail plus the job pages: JobNet (or a 403, as from outside Israel) and LinkedIn's public job page."""

    def __init__(self):
        super().__init__()
        self.jobnet_status = 200
        self.pages: list[str] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        host = req.url.host
        if host.endswith("jobnet.co.il"):
            self.pages.append(str(req.url))
            assert "autosendcv" not in str(req.url).lower()  # never the "send my CV" link
            if self.jobnet_status != 200:
                return httpx.Response(self.jobnet_status, text="Forbidden")
            return httpx.Response(200, text=JOB_PAGE.replace("1000001", req.url.params.get("positionid", "")))
        if host.endswith("linkedin.com"):
            self.pages.append(str(req.url))
            return httpx.Response(200, text=LINKEDIN_PAGE)
        if "nominatim" in host:
            return httpx.Response(200, json=[])
        return super().handler(req)


@pytest.fixture
def web(monkeypatch):
    g = FakeWeb()
    monkeypatch.setattr(api_gmail, "http_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(g.handler)))
    monkeypatch.setattr(jobnet_mail, "DELAY", (0, 0))
    return g


@pytest.fixture
def places(monkeypatch):
    """Geocoding without Nominatim: a few known places."""
    known = {"פתח תקווה": (32.087, 34.887), "תל אביב": (32.08, 34.78), "נתניה": (32.32, 34.85)}

    async def geocode(session, client, place):
        name = place.split(",")[0].strip()
        hit = known.get(name)
        return (hit[0], hit[1], name) if hit else None

    monkeypatch.setattr(jobnet_mail, "geocode", geocode)
    monkeypatch.setattr(ingest, "geocode", geocode)
    return known


def mail(sender_email, sender_name="", labels=("INBOX", "UNREAD"), html="", plain="") -> Mail:
    from datetime import UTC, datetime

    return Mail(
        id="m1",
        thread_id="t1",
        sender_name=sender_name,
        sender_email=sender_email,
        subject="s",
        text=plain,
        received_at=datetime.now(UTC),
        labels=list(labels),
        plain=plain,
        html=html,
    )


async def add_preset(c, name: str) -> dict:
    preset = next(p for p in (await c.get("/api/gmail/rules/presets")).json() if p["name"] == name)
    r = await c.post("/api/gmail/rules", json=preset)
    assert r.status_code == 201, r.text
    return r.json()


async def jobs(c) -> list[dict]:
    """Every job of this user, in full."""
    return [(await c.get(f"/api/jobs/{j['id']}")).json() for j in (await c.get("/api/jobs")).json()]


# ---------- parsing ----------


def test_jobnet_page_microdata():
    job = parse_jobnet_html(JOB_PAGE)
    assert job.title == "Senior Data Engineer"
    assert job.company == "נורת'ווינד דאטה"
    assert job.posted_at.isoformat() == "2026-12-03"
    assert "Data Pipelines" in job.description and "Airflow" in job.description  # role and requirements
    assert "היקף משרה: משרה מלאה" in job.description
    assert job.location == "מרכז, שרון"
    assert job.extra["cities"][:4] == ["תל אביב", "רמת גן", "גבעתיים", "פתח תקווה"]
    assert "עמק חפר" in job.extra["cities"]
    assert parse_jobnet_html("<html><body>no job</body></html>") is None


def test_jobnet_links_are_rebuilt_without_autosend():
    url = "https://www.jobnet.co.il/jobs?positionid=13605344&utm_source=agent&AutoSendCV=true"
    assert jobnet_position_id(url) == "13605344"
    assert job_url("13605344") == "https://www.jobnet.co.il/jobs?positionid=13605344"
    assert jobnet_position_id("https://example.com/jobs?positionid=1") is None
    assert split_cities("ראשון לציון ונס- ציונה, רמלה לוד, וואדי ערה") == [
        "ראשון לציון",
        "נס-ציונה",
        "רמלה לוד",
        "וואדי ערה",
    ]


def test_jobnet_email_cards():
    cards = jobnet_mail.parse_cards(JOB_EMAIL)
    assert [c["id"] for c in cards] == ["1000001", "1000002", "1000003"]
    first = cards[0]
    assert first["title"] == "Senior Data Engineer"  # not the category heading above it
    assert first["company"] == "נורת'ווינד דאטה" and first["region"] == "מרכז, שרון"
    assert first["teaser"].startswith("דרוש/ה Senior Data Engineer")
    assert cards[2]["title"] == "מנהל/ת מכירות שטח"


def test_linkedin_alert_cards():
    cards = linkedin_alert.parse_cards(ALERT_TEXT)
    assert [(c.id, c.title, c.company) for c in cards] == [
        ("4100000001", "Senior Data Engineer", "ExampleCo"),
        ("4100000002", "Marketing Manager", "Contoso"),
    ]
    assert cards[0].url == "https://www.linkedin.com/jobs/view/4100000001/"  # no tracking
    assert cards[0].location.startswith("Tel Aviv")


def test_hidden_employers_count_as_agencies():
    assert is_agency("חברה דיסקרטית", "")
    assert is_agency("שם חברה חסוי", "")
    assert is_agency("X", "לחברת טכנולוגיה גלובלית ומובילה דרוש/ה Data Engineer")
    assert is_agency('אר.ויי.בי. פלסמנט אגנסי בע"מ', "")
    assert is_agency("ג'ון ברייס", "", "דרוש/ה Data Engineer עבור חברה ביטחונית מובילה")
    assert not is_agency("נורת'ווינד דאטה", "דרוש/ה Data Engineer לצוות הדאטה")


# ---------- rule matching ----------


def rule(**kw) -> MailRule:
    base = {"from_match": "info@jobnet.co.il", "from_name": "", "enabled": True, "label": "x", "mark_read": True}
    base["archive"] = True
    return MailRule(**{**base, **kw})


def test_rule_matching():
    assert mail_rules.matches(rule(), mail("info@jobnet.co.il"))
    assert not mail_rules.matches(rule(), mail("news@jobnet.co.il"))
    li = rule(from_match="@linkedin.com")
    assert mail_rules.matches(li, mail("jobs-noreply@linkedin.com"))
    assert mail_rules.matches(li, mail("x@e.linkedin.com"))  # subdomain
    assert not mail_rules.matches(li, mail("x@notlinkedin.com"))
    # The sender name may be written with any kind of quote
    named = rule(from_name="הסוכן החכם של ג'ובנט")
    assert mail_rules.matches(named, mail("info@jobnet.co.il", "הסוכן החכם של ג׳ובנט"))
    assert not mail_rules.matches(named, mail("info@jobnet.co.il", "ג'ובנט חדשות"))
    # The first enabled rule that matches wins
    a, b = rule(from_match="@linkedin.com", enabled=False), rule(from_match="@linkedin.com", label="LinkedIn")
    assert mail_rules.first_match([a, b], mail("x@linkedin.com")) is b


async def test_filing_is_idempotent():
    class G:
        def __init__(self):
            self.calls = []

        async def label_id(self, name):
            return "L1"

        async def modify(self, mid, add, remove):
            self.calls.append((add, remove))

    g = G()
    r = rule()
    assert await mail_rules.file(g, mail("info@jobnet.co.il"), r)
    assert g.calls == [(["L1"], ["UNREAD", "INBOX"])]
    # Already labelled, read and archived (as the user's JobNet mail is today): nothing to do
    assert not await mail_rules.file(g, mail("info@jobnet.co.il", labels=("L1",)), r)
    assert len(g.calls) == 1


# ---------- API ----------


async def test_rules_crud_order_and_validation(authed):
    c = authed
    assert (await c.get("/api/gmail/rules")).json() == []
    li = await add_preset(c, "LinkedIn")
    alerts = await add_preset(c, "LinkedIn job alerts")
    # A specific address goes before a whole domain
    assert [r["id"] for r in (await c.get("/api/gmail/rules")).json()] == [alerts["id"], li["id"]]

    r = await c.put(f"/api/gmail/rules/{li['id']}", json={**li, "label": " Mail / LinkedIn ", "enabled": False})
    assert r.status_code == 200 and r.json()["label"] == "Mail/LinkedIn" and not r.json()["enabled"]

    r = await c.put("/api/gmail/rules-order", json={"ids": [li["id"], alerts["id"]]})
    assert [x["id"] for x in r.json()] == [li["id"], alerts["id"]]
    assert (await c.put("/api/gmail/rules-order", json={"ids": [li["id"]]})).status_code == 400

    for bad in ({"from_match": "not an address"}, {"from_match": "a@b.com", "label": "INBOX"}):
        assert (await c.post("/api/gmail/rules", json=bad)).status_code == 422
    r = await c.post("/api/gmail/rules", json={"from_match": "LinkedIn.com"})
    assert r.json()["from_match"] == "@linkedin.com"

    assert (await c.delete(f"/api/gmail/rules/{li['id']}")).status_code == 204
    assert li["id"] not in [x["id"] for x in (await c.get("/api/gmail/rules")).json()]


async def test_rules_are_per_user(authed, maker):
    mine = await add_preset(authed, "LinkedIn")
    async with new_client() as other:
        await signup(other, "other@example.com")
        assert (await other.get("/api/gmail/rules")).json() == []
        assert (await other.put(f"/api/gmail/rules/{mine['id']}", json=mine)).status_code == 404
        assert (await other.delete(f"/api/gmail/rules/{mine['id']}")).status_code == 404
        assert (await other.post(f"/api/gmail/rules/{mine['id']}/apply")).status_code == 404
        assert (await other.put("/api/gmail/rules-order", json={"ids": [mine["id"]]})).status_code == 400
    assert len((await authed.get("/api/gmail/rules")).json()) == 1


# ---------- the Gmail check ----------


async def test_rules_file_mail_and_status_emails_come_first(authed, maker, web):
    c = authed
    await connect(c, web)
    await add_preset(c, "LinkedIn")
    web.add("news", "Your weekly network update", "People you may know", sender="LinkedIn <updates@linkedin.com>")
    web.add(
        "rej",
        "Your application to Contoso",
        "Unfortunately, we decided to move forward with other candidates.",
        sender="LinkedIn <jobs-noreply@linkedin.com>",
    )
    web.add("other", "Lunch?", "See you at 1", sender="Friend <friend@example.com>")
    r = (await c.post("/api/gmail/sync")).json()
    assert r["filed"] == 1 and r["job_emails"] == 1

    names = {lb["id"]: lb["name"] for lb in web.labels}
    news = web.inbox["news"]["labelIds"]
    assert "INBOX" not in news and "LinkedIn" in [names.get(x) for x in news]
    # The rejection went to the rejection label, not to LinkedIn
    assert "LinkedIn" not in [names.get(x) for x in web.inbox["rej"]["labelIds"]]
    assert web.inbox["other"]["labelIds"] == ["INBOX"]

    rules = (await c.get("/api/gmail/rules")).json()
    assert rules[0]["matched_count"] == 1
    # Filed mail isn't listed among the job emails
    assert [m["kind"] for m in (await c.get("/api/gmail/messages")).json()] == ["rejection"]
    # A second check doesn't touch it again
    before = len(web.modified)
    await c.post("/api/gmail/sync")
    assert len(web.modified) == before


async def test_jobnet_email_adds_jobs_that_pass_the_filters(authed, maker, web, places):
    c = authed
    await connect(c, web)
    async with maker() as session:
        s = await ingest.settings_for(session, 1)
        s.home_lat, s.home_lon, s.home_label = 32.09, 34.88, "Petah Tikva"
        await session.commit()
    await add_preset(c, "JobNet smart agent")
    web.add("jn", "משרות חדשות בשבילך", "", sender=JOBNET_SENDER, html=JOB_EMAIL, labels=("INBOX", "UNREAD"))
    r = (await c.post("/api/gmail/sync")).json()
    assert r["jobs_added"] == 1 and r["filed"] == 1 and r["error"] == ""

    found = await jobs(c)
    assert len(found) == 1
    j = found[0]
    assert j["title"] == "Senior Data Engineer" and j["company"] == "נורת'ווינד דאטה"
    assert j["url"] == "https://www.jobnet.co.il/jobs?positionid=1000001"
    assert j["source"] == "jobnet"
    assert "Airflow" in j["description"]  # the full page, not the email's teaser
    assert j["location"] == "פתח תקווה"  # the listed place nearest home
    assert not j.get("parse_issues")
    # The sales job was dropped by the title filter before its page was read; the hidden employer by the agency rule
    assert not any("1000003" in p for p in web.pages)

    msg = (await c.get("/api/gmail/messages")).json()[0]
    assert msg["kind"] == "job_alert" and msg["jobs_added"] == 1 and msg["jobs_found"] == 3
    assert "INBOX" not in web.inbox["jn"]["labelIds"] and "UNREAD" not in web.inbox["jn"]["labelIds"]

    assert "Found in a JobNet email" in [e["text"] for e in j["events"]]

    # The same email again (e.g. "apply to past mail") adds nothing twice
    rid = (await c.get("/api/gmail/rules")).json()[0]["id"]
    again = (await c.post(f"/api/gmail/rules/{rid}/apply")).json()
    assert again["jobs_added"] == 0
    assert len(await jobs(c)) == 1


async def test_jobnet_page_blocked_keeps_the_summary_and_completes_later(authed, maker, web, places):
    c = authed
    await connect(c, web)
    await add_preset(c, "JobNet smart agent")
    web.jobnet_status = 403  # outside Israel
    web.add("jn", "משרות חדשות בשבילך", "", sender=JOBNET_SENDER, html=JOB_EMAIL)
    r = (await c.post("/api/gmail/sync")).json()
    assert r["jobs_added"] == 1
    assert "VPN" in (await c.get("/api/gmail/status")).json()["last_error"]
    j = (await jobs(c))[0]
    assert j["description"].startswith("דרוש/ה Senior Data Engineer")  # the email's teaser
    assert PARTIAL in j["parse_issues"]

    web.jobnet_status = 200  # VPN on
    await c.post("/api/gmail/sync")
    full = (await c.get(f"/api/jobs/{j['id']}")).json()
    assert "Airflow" in full["description"] and PARTIAL not in (full["parse_issues"] or "")
    assert any(e["text"] == "Full description read from JobNet" for e in full["events"])
    assert (await c.get("/api/gmail/status")).json()["last_error"] == ""


async def test_linkedin_alert_reads_only_fitting_jobs(authed, maker, web, places):
    c = authed
    await connect(c, web)
    await add_preset(c, "LinkedIn job alerts")
    await add_preset(c, "LinkedIn")
    web.add("al", "Senior Data Engineer: ExampleCo", ALERT_TEXT, sender=ALERT_SENDER)
    r = (await c.post("/api/gmail/sync")).json()
    assert r["jobs_added"] == 1
    # One job page read: the marketing job's title doesn't fit, and the repeated card is read once
    assert len([p for p in web.pages if "linkedin" in p]) == 1
    found = await jobs(c)
    assert [(j["title"], j["source"]) for j in found] == [("Senior Data Engineer", "linkedin")]
    # Filed by the alerts rule (it comes first), not moved to the LinkedIn label
    names = {lb["id"]: lb["name"] for lb in web.labels}
    assert [names.get(x) for x in web.inbox["al"]["labelIds"] if x in names] == ["עבודה/שונות"]


async def test_collecting_needs_the_rule(authed, maker, web):
    """Without a rule (or with collect_jobs off), a job alert is left alone."""
    c = authed
    await connect(c, web)
    web.add("jn", "משרות חדשות בשבילך", "", sender=JOBNET_SENDER, html=JOB_EMAIL)
    r = (await c.post("/api/gmail/sync")).json()
    assert r["jobs_added"] == 0 and r["filed"] == 0
    assert web.pages == [] and web.inbox["jn"]["labelIds"] == ["INBOX"]


async def test_jobs_go_to_the_mailbox_owner(authed, maker, web, places):
    await connect(authed, web)
    await add_preset(authed, "JobNet smart agent")
    web.add("jn", "משרות חדשות בשבילך", "", sender=JOBNET_SENDER, html=JOB_EMAIL)
    await authed.post("/api/gmail/sync")
    async with new_client() as other:
        await signup(other, "other@example.com")
        assert await jobs(other) == []
    async with maker() as session:
        owners = set((await session.scalars(select(Job.user_id))).all())
        assert len(owners) == 1
        assert (await session.scalars(select(GmailMessage.kind))).all() == ["job_alert"]
