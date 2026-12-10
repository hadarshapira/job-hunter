# Design: mail rules and jobs from email

**Status:** implemented on branch `email-sources` (2026-12-09). How it works now: docs/workflows.md, section 6.

Status: **draft for review** (2026-12-09). Nothing here is built yet.

## 1. What we want

1. **Mail rules.** Per user, in Settings → Gmail: "mail from X goes to label Y, is marked read, and leaves the Inbox". First rules:
   - `info@jobnet.co.il` (sender name "הסוכן החכם של ג'ובנט") → `עבודה/שונות`, read.
   - any `@linkedin.com` sender → `LinkedIn`, read.
2. **Email as a job source.** A rule can also say "this email lists jobs". The app reads the jobs out of it, runs them through the normal filters, and adds the ones that pass to **the user whose Gmail it is**.

## 2. What the emails look like (checked on real mail)

### JobNet "smart agent" (`info@jobnet.co.il`)
- About 49 emails so far. Subject is either `דרוש/ה <title>` (one job) or `נמצאו עבורך N משרות` (several).
- Each job card holds: **title**, a **teaser of about 150 characters** cut off with "...", **company** (`חברה:`), **date** (`תאריך עדכון:`), **broad region** (`אזור: מרכז, שרון, ירושלים, השפלה`) and a link `https://www.jobnet.co.il/jobs?positionid=13605344&...&AutoSendCV=true`.
- Cards are grouped under a JobNet category ("תוכנה - Big Data", "תוכנה - מהנדס תוכנה"), with up to 6 cards per category.
- **Company is often hidden** ("שם חברה חסוי") and the teaser reads "לחברת טכנולוגיה גלובלית". That is how agencies post.
- Many cards don't fit the user: AS400, DB2 Mainframe, Embedded, Test Automation.
- ⚠️ **The link ends in `AutoSendCV=true`.** Opening it probably sends the user's CV to the employer. The app must **never open these links** and must store the link **without** that parameter.
- ⚠️ **jobnet.co.il answers automated requests with 403.** We won't try to get around that, so a JobNet job only ever has what the email says: the teaser, with no full description.

### LinkedIn job alerts (`jobalerts-noreply@linkedin.com`)
- Subject `<title> at <company>`. The body is a list of cards (title / company / city / "View job: https://www.linkedin.com/comm/jobs/view/<id>/…"), separated by `-----`.
- The LinkedIn job id is in the link, so the app already knows how to read the full posting: the guest job page, cached in `posting_cache`, with the existing rate limits.
- Other LinkedIn mail (`jobs-noreply`, `messages-noreply`, `notifications-noreply`, `billing-noreply`) has no job list. Some of it is application updates ("Your application to Senior Data Engineer at Aidoc"), which the Gmail check already handles.

### What is already in the mailbox
JobNet emails and LinkedIn job alerts **already have** the label `עבודה/שונות`, are **not in the Inbox** and are **read**. A Gmail filter seems to exist already (the app can't read Gmail filters with its current permission). See question Q1.

## 3. How it fits into today's Gmail check

The Gmail check already runs every 5 minutes and reads every email of the last 24 hours (`services/gmail/sync.py`). Rules run **in the same pass**, so they cost no extra Gmail requests:

```
for each email in the window:
    1. job status email? (classify.py: confirmation / rejection / interview)
         → as today: update the job, move it to the status label. STOP.
    2. first enabled mail rule whose sender matches:
         a. collect jobs (if the rule says so) → parser → filters → add jobs
         b. add the label, remove from Inbox, mark read (whichever the rule says)
    3. otherwise: nothing (as today)
```

**Order matters:** a LinkedIn rejection ("Your application to … at Aidoc") is a status email first, so it still moves the job to *rejected* and goes to `עבודה/מועמדות נדחתה`, not to `LinkedIn`. See Q2.

**Idempotent:** an email that already has the label and isn't unread or in the Inbox is left alone. Jobs are read from an email only once: the email is recorded in `gmail_messages` with `kind="job_alert"`, as status emails are today, with only its sender, subject, date and counts, never the body.

**First rule on old mail:** saving a rule offers **"Apply to the last 30 days"**, which runs the rule (labels, plus jobs if collection is on) on older mail once. It's a separate Gmail search, `from:<address> after:<date>`, so it doesn't have to read the whole mailbox.

## 4. Mail rules

### Data: new table `mail_rules`
| Column | Meaning |
|---|---|
| `id`, `user_id` | owner (every query filters by the signed-in user) |
| `name` | "JobNet", "LinkedIn" |
| `from_match` | `info@jobnet.co.il` (exact address) or `@linkedin.com` (whole domain) |
| `from_name` | optional: must also match the sender name. Compared after normalising quotes, so `'` `׳` `’` are equal |
| `label` | Gmail label to add ("/" nests, created if missing, as today) |
| `mark_read`, `archive` | remove `UNREAD` / `INBOX` |
| `collect_jobs` | read jobs out of the email (only where a parser exists for that sender) |
| `enabled`, `position` | rules are tried top to bottom; the first match wins |
| `matched_count`, `last_matched_at` | shown in Settings so you can see the rule works |

Plus an Alembic migration. `gmail_messages.kind` gains `job_alert`, and a new column `jobs_added int`.

### API (all scoped to `current_user`, with cross-user tests)
- `GET /api/gmail/rules`, `POST /api/gmail/rules`, `PUT /api/gmail/rules/{id}`, `DELETE /api/gmail/rules/{id}`
- `POST /api/gmail/rules/{id}/apply?days=30`: runs the rule on past mail, in the background.
- `GET /api/gmail/rules/presets`: ready-made rules for JobNet and LinkedIn.

### Settings → Gmail → "Mail rules"
A list of rules, each showing its name, sender, label, how many emails it matched, and buttons to edit, switch off or delete it. Two buttons fill in the presets: **+ JobNet** and **+ LinkedIn**.

### What changes in behaviour
Today the docs say "the app never marks mail as read". After this change, it marks mail read **only through a rule the user created**. The docs will say so.

## 5. Jobs from email

### Parsers: `backend/app/services/mail_sources/`
Same idea as `services/sites/`: one file per sender, a synthetic fixture and tests.

```python
class MailSource(Protocol):
    name: str                       # "jobnet" | "linkedin_alert"
    def matches(mail: Mail) -> bool
    def parse(mail: Mail) -> list[Posting]   # a Posting per job card
```

`Mail` gains `html` (the raw HTML part). Today it keeps only text, and the JobNet cards need the HTML structure.

| | JobNet | LinkedIn alert |
|---|---|---|
| `source` / `external_id` | `jobnet` / `positionid` | `linkedin` / job id (the same key as the LinkedIn search, so no duplicates) |
| URL stored | `https://www.jobnet.co.il/jobs?positionid=<id>`, **no `AutoSendCV`**, no utm | `https://www.linkedin.com/jobs/view/<id>/` (no tracking) |
| Description | the teaser from the email only. `quality.assess` will flag it as short | full posting from the LinkedIn job page, through the existing fetch and cache |
| Location | the broad region ("מרכז, שרון") → **distance unknown**, so the job is kept (as today). Plus a city when the teaser names one ("ירושלים - היברידי") | the city on the card → geocoded as today |
| Work mode | from the text ("היברידי", "מהבית") or unknown | from the job page |
| Company | "שם חברה חסוי" → stored as "Confidential (JobNet)" | the card |

### Filters: the same as found jobs
The postings go through the existing `_add_for_user` checks: source on, already have it, **title phrases and skip words**, location, recruitment agency, company filter, duplicate. Then they are saved as **new** with a "Found in a JobNet email" timeline entry linking to the email, and graded (rules, then AI).
- The settings page gets a new source in *Where to search*: **Email (JobNet, LinkedIn alerts)**, on by default once a rule with `collect_jobs` exists.
- The search report gets an *Email* row with the same per-check counts, so you can see that "12 jobs, 9 failed the title check".

### Which user gets the jobs
The Gmail account belongs to one user (`gmail_accounts.user_id`), so jobs from that mailbox go to that user only. There's no cross-user sharing: JobNet links are personal (the email carries the user's own profile tokens).

### When
In the 5-minute Gmail check, so a job appears within minutes of the email. A push notification says "JobNet: 2 new jobs (Senior Data Engineer, …)" only when at least one job was **added** (not for emails whose jobs were all filtered out).

## 6. Build order (each step is its own PR)
1. **Mail rules:** table, API, Settings UI, label + read + archive in the Gmail check, "Apply to the last 30 days". (This gives the labelling part right away.)
2. **JobNet parser** → jobs (source `jobnet`, its own report row).
3. **LinkedIn alert parser** → jobs through the existing LinkedIn page fetch.
4. Docs: `docs/workflows.md` sections 2 and 6, `backend/README.md`, `docs/parsers.md`.

## 7. Decisions (2026-12-09)

- **Q1 → rules live in the app.** All rules are managed in JobHunter. The user knows of no Gmail filter. Even so, JobNet mail arrives already labelled `עבודה/שונות`, read and archived, so the rule must cope with mail that is already filed (it does: it's idempotent).
- **Q2 → status emails win.** LinkedIn confirmations, rejections and interviews keep going to the status labels; the `LinkedIn` rule gets the rest.
- **Q3 → LinkedIn job alerts stay in `עבודה/שונות`.** So the presets are three rules, tried in this order:
  1. `jobalerts-noreply@linkedin.com` → `עבודה/שונות`, read, archive, collect jobs
  2. `@linkedin.com` → `LinkedIn`, read, archive
  3. `info@jobnet.co.il` → `עבודה/שונות`, read, archive, collect jobs
- **Q4 → hidden-company JobNet jobs are dropped** by the agency filter (it's on), as for every source.
- **Q5 → the title filter applies** to email jobs, as for every source.
- **Q6 → the full description comes from the job page.** The 403 was a **block by country**: from an Israeli address, through the VPN the user runs on this machine (Docker's traffic goes through it too), `https://www.jobnet.co.il/jobs?positionid=<id>` answers 200. `robots.txt` doesn't forbid `/jobs` (only `/management/`, `ClickPosition.aspx` and the like). Checked on 2026-12-09.
- **Q7 → most likely a CV is not sent by just opening the link.** Sending a CV on JobNet is a form in a pop-up (`/Newstyle/InternalPages/SendCv.aspx?pid=…`, opened by `clickPosition()` in `SearchResults.min.js`). The page without `AutoSendCV` has no other send path. So `AutoSendCV=true` most likely only opens that form by itself; the CV goes only after you fill it in and submit it. This is inferred from the code and not tested. The app strips the parameter anyway.

### JobNet job page: what's on it (saved as a fixture)
schema.org **microdata** (not JSON-LD), under `itemtype="https://schema.org/JobPosting"`:
| Field | Where | Example |
|---|---|---|
| title | `itemprop="title"` | Senior Data Engineer |
| company | `itemprop="hiringOrganization"` | חברה דיסקרטית (an agency or a hidden employer) |
| date | `itemprop="datePosted"` | 09/12/2026 |
| description | `itemprop="description"` (role) + `itemprop="skills"` (requirements, "יתרון") | the full text |
| scope | `itemprop="employmentType"` | משרה מלאה |
| region | `itemprop="jobLocation"` → `addressRegion` + the `.reg` span listing cities | מרכז - תל אביב, פתח תקווה…; שרון - נתניה… |
| job code | after "קוד משרה:" | JB-02163 (agency-style code → agency hint) |

`importer.parse_job_html` reads JSON-LD only, so this needs `services/sites/jobnet.py`, which reads the microdata, with a synthetic fixture and tests.

### How a JobNet job is read
1. From the email: positionid, title, teaser, company, date and region.
2. Then the job page, once, through the shared fetch (cached in `posting_cache`, **one request at a time, 2–4 s apart**, at most 30 pages per check). The URL is always rebuilt as `https://www.jobnet.co.il/jobs?positionid=<id>`, never the email's link.
3. The page's fields win over the email's. Then `quality.assess`, the filters, and the rules and AI grades, as for every job.
4. **When the page can't be read** (VPN off → 403, timeout): the job is kept with the email's teaser and marked **"partial description"** (`parse_issues`), without an AI grade. The next check tries the page again (up to 3 days), and **Retry import** on the job does the same. An error in Settings says "JobNet pages need an Israeli address (VPN)" when 403s repeat.
5. Location: the region's city list, for example "מרכז - תל אביב, פתח תקווה…", is checked against your distance limit using the **nearest listed city**. With only a region, the distance is unknown and the job is kept, as today.

## 8. Original questions

- **Q1. A Gmail filter seems to exist already.** JobNet emails already arrive in `עבודה/שונות`, read and out of the Inbox. Do you want the rule **in the app** (see and edit it in JobHunter, and it reads the jobs) or should Gmail's own filter keep doing the labelling, with the app only reading the jobs? Gmail's filter is instant and works without the app. The app's rule runs up to 5 minutes later.
- **Q2. LinkedIn application updates** (confirmation, rejection, interview through LinkedIn): should they still go to the status labels (`עבודה/מועמדות נדחתה` and so on), **or** to `LinkedIn`? Proposal: status labels win, and `LinkedIn` gets the rest.
- **Q3. LinkedIn job alerts** are labelled `עבודה/שונות` today, and you asked for "every LinkedIn email" to go to `LinkedIn`. So alerts go to `LinkedIn` too?
- **Q4. Hidden-company JobNet jobs** ("שם חברה חסוי", "לחברת טכנולוגיה גלובלית"). With *Skip recruitment agencies* on (your setting), they're dropped. Keep that, or let email jobs through anyway?
- **Q5. Title filter for email jobs.** JobNet sends AS400, Mainframe, Embedded and so on. Proposal: the same title phrases and skip words as for every other source. Or should JobNet jobs always come in, because you subscribed to them?
- **Q6. JobNet descriptions are only a teaser** (the site blocks automated access). The match grade and the AI grade will be rough for these jobs. OK, or should JobNet jobs be marked "partial description" and kept out of the AI grade?
- **Q7. `AutoSendCV=true`.** The app will drop it from links. Do you know whether clicking "לצפייה בתיאור ודרישות" in the email sends your CV? If it does, worth knowing before you click those links yourself.
