"""JobNet (jobnet.co.il) job pages.

The page carries schema.org JobPosting as *microdata* (itemprop attributes), not JSON-LD, so the
generic parser can't read it. Fields: title, hiringOrganization, datePosted (dd/mm/yyyy),
description (the role), skills (requirements and "advantages"), employmentType, and one
jobLocation per region ("מרכז - תל אביב, פתח תקווה, ...").

Links in JobNet's emails end in AutoSendCV=true (the button opens the "send your CV" form). The app
never opens those links: it always rebuilds the plain page address from the position id.

jobnet.co.il answers addresses outside Israel with 403, so reading a page needs the server to go
out through an Israeli address (a VPN on the machine that runs the app). See docs/workflows.md.
"""

import re
from datetime import date
from urllib.parse import parse_qs, urlparse

import httpx
from selectolax.lexbor import LexborHTMLParser

from app.services.importer import USER_AGENT, ParsedJob, guess_work_mode, html_to_text

JOB_URL = "https://www.jobnet.co.il/jobs?positionid={id}"
# Shown on a job whose page couldn't be read; the next Gmail check tries again (mail_sources.jobnet)
PARTIAL = "Only the email's summary: the JobNet page couldn't be read (it needs an Israeli address, e.g. a VPN)"


def jobnet_position_id(url: str) -> str | None:
    u = urlparse(url or "")
    if not u.netloc.lower().endswith("jobnet.co.il"):
        return None
    for key, values in parse_qs(u.query).items():
        if key.lower() == "positionid" and values and values[0].isdigit():
            return values[0]
    return None


def job_url(position_id: str) -> str:
    """The page address without tracking or AutoSendCV."""
    return JOB_URL.format(id=position_id)


def split_cities(text: str) -> list[str]:
    """ "תל אביב, רמת גן וגבעתיים, ראשון לציון ונס- ציונה" -> each place on its own."""
    out: list[str] = []
    for part in (text or "").split(","):
        part = part.strip()
        for place in re.split(r"\s+ו(?=[^\s\d])", part):
            place = re.sub(r"\s*-\s*", "-", place).strip(" -")
            if place and place not in out:
                out.append(place)
    return out


def _date(text: str) -> date | None:
    m = re.search(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", text or "")
    if not m:
        return None
    try:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


def parse_jobnet_html(html: str) -> ParsedJob | None:
    tree = LexborHTMLParser(html)
    root = tree.css_first('[itemtype$="schema.org/JobPosting"]')
    if root is None:
        return None

    def text(prop: str) -> str:
        node = root.css_first(f'[itemprop="{prop}"]')
        return " ".join(node.text(separator=" ").split()) if node else ""

    title = text("title")
    if not title:
        return None
    parts = [html_to_text(n.html or "") for n in root.css('[itemprop="description"], [itemprop="skills"]')]
    description = "\n\n".join(p for p in parts if p)
    regions: list[str] = []
    cities: list[str] = []
    for loc in root.css('[itemprop="jobLocation"]'):
        region = " ".join((loc.css_first('[itemprop="addressRegion"]') or loc).text(separator=" ").split())
        if region:
            regions.append(region.split(" - ")[0].strip())
        reg = loc.css_first(".reg")
        cities += split_cities((reg.text() if reg else "").strip(" -"))
    scope = text("employmentType")
    if scope:
        description += f"\n\nהיקף משרה: {scope}"
    return ParsedJob(
        title=title,
        company=text("hiringOrganization"),
        location=", ".join(dict.fromkeys(regions)),
        work_mode=guess_work_mode(title, description),
        description=description.strip(),
        posted_at=_date(text("datePosted")),
        extra={"cities": list(dict.fromkeys(cities)), "vague_location": True},
    )


async def fetch_jobnet(client: httpx.AsyncClient, position_id: str) -> ParsedJob | None:
    """Read one job page. None when the page has no job on it. Raises httpx errors (403 outside Israel)."""
    r = await client.get(job_url(position_id), headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=20)
    r.raise_for_status()
    return parse_jobnet_html(r.text)


async def extract_jobnet(url: str, client: httpx.AsyncClient) -> ParsedJob | None:
    """Pasted links and Retry import. Always reads the clean page, never the email's AutoSendCV link."""
    pid = jobnet_position_id(url)
    return await fetch_jobnet(client, pid) if pid else None
