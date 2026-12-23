from datetime import UTC, date, datetime
from enum import StrEnum

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class Status(StrEnum):
    new = "new"
    saved = "saved"
    applied = "applied"
    screening = "screening"
    interview = "interview"
    offer = "offer"
    rejected = "rejected"
    ghosted = "ghosted"
    archived = "archived"


class WorkMode(StrEnum):
    onsite = "onsite"
    hybrid = "hybrid"
    remote = "remote"
    unknown = "unknown"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)  # stored lowercased
    name: Mapped[str] = mapped_column(String(200), default="")
    picture: Mapped[str | None] = mapped_column(Text)
    password_hash: Mapped[str | None] = mapped_column(String(255))  # None = Google-only account
    google_sub: Mapped[str | None] = mapped_column(String(64), unique=True)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("user_id", "posting_key", name="uq_jobs_user_posting"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(40), default="manual")
    external_id: Mapped[str | None] = mapped_column(String(255))
    url: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str] = mapped_column(String(300))
    company: Mapped[str] = mapped_column(String(200), default="")
    location: Mapped[str] = mapped_column(String(200), default="")
    work_mode: Mapped[str] = mapped_column(String(20), default=WorkMode.unknown)
    description: Mapped[str] = mapped_column(Text, default="")
    salary: Mapped[str | None] = mapped_column(String(120))
    posted_at: Mapped[date | None] = mapped_column(Date)
    dedup_key: Mapped[str] = mapped_column(String(400), index=True)
    parse_issues: Mapped[str] = mapped_column(Text, default="")  # newline-separated import problems
    # Set for jobs found by collectors: "<source>:<external id>", unique per user
    posting_key: Mapped[str | None] = mapped_column(String(300), index=True)
    lat: Mapped[float | None] = mapped_column(Float)
    lon: Mapped[float | None] = mapped_column(Float)
    distance_km: Mapped[float | None] = mapped_column(Float)
    # Last time the posting was checked to still be up (services/availability.py)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Match against the user's profile (None = no profile yet)
    match_score: Mapped[int | None] = mapped_column(Integer, index=True)
    match: Mapped[dict | None] = mapped_column(JSON)  # breakdown + skills table, see services/matching.py
    match_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Claude's grade, see services/ai_match.py. When current, match_score is this grade.
    ai_match: Mapped[dict | None] = mapped_column(JSON)

    # Tracker fields
    status: Mapped[str] = mapped_column(String(20), default=Status.saved, index=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    follow_up_on: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str] = mapped_column(Text, default="")
    contact: Mapped[str] = mapped_column(String(300), default="")

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    events: Mapped[list["Event"]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="Event.created_at.desc()"
    )


DEFAULT_TITLES = [
    "data engineer",
    "data platform",
    "big data",
    "data infrastructure",
    "analytics engineer",
    "data architect",
    "data lead",
    "data warehouse",
]
DEFAULT_EXCLUDE = ["junior", "intern", "student", "graduate"]
# Gmail labels job emails are moved to. "A/B" is label B nested under A. Each user can rename them in Settings.
DEFAULT_LABEL_APPLIED = "Job search/Applied"
DEFAULT_LABEL_REJECTED = "Job search/Rejected"
DEFAULT_LABEL_INTERVIEW = "Job search/Interview"
# Sources the job search can use; manual adds and pasted links are always allowed
COLLECT_SOURCES = ["linkedin", "jsearch", "greenhouse", "lever", "ashby"]


class UserSettings(Base):
    """Each user's job-search preferences."""

    __tablename__ = "user_settings"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    home_label: Mapped[str] = mapped_column(String(300), default="")
    home_lat: Mapped[float | None] = mapped_column(Float)
    home_lon: Mapped[float | None] = mapped_column(Float)
    work_modes: Mapped[list] = mapped_column(JSON, default=lambda: ["onsite", "hybrid", "remote"])
    max_km_onsite: Mapped[int] = mapped_column(Integer, default=25)
    max_km_hybrid: Mapped[int] = mapped_column(Integer, default=40)
    title_keywords: Mapped[list] = mapped_column(JSON, default=lambda: list(DEFAULT_TITLES))
    exclude_keywords: Mapped[list] = mapped_column(JSON, default=lambda: list(DEFAULT_EXCLUDE))
    senior_only: Mapped[bool] = mapped_column(Boolean, default=False)
    skip_agencies: Mapped[bool] = mapped_column(Boolean, default=True)  # leave out recruitment agencies' jobs
    sources: Mapped[list] = mapped_column(JSON, default=lambda: list(COLLECT_SOURCES))
    ai_grading: Mapped[bool] = mapped_column(Boolean, default=False)  # grade jobs with Claude (costs per job)
    ghost_after_days: Mapped[int] = mapped_column(Integer, default=30)  # applied with no reply -> ghosted; 0 = never
    gmail_label_applied: Mapped[str] = mapped_column(String(200), default=DEFAULT_LABEL_APPLIED)
    gmail_label_rejected: Mapped[str] = mapped_column(String(200), default=DEFAULT_LABEL_REJECTED)
    gmail_label_interview: Mapped[str] = mapped_column(String(200), default=DEFAULT_LABEL_INTERVIEW)
    # Jobs list company filter: "" = off, "only" = show just these companies, "hide" = leave them out
    company_filter_mode: Mapped[str] = mapped_column(String(10), default="")
    company_filter: Mapped[list] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class UserProfile(Base):
    """What the user brings: CV text plus the skills and experience they confirmed. Used for match grades."""

    __tablename__ = "user_profiles"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    cv_filename: Mapped[str] = mapped_column(String(255), default="")
    cv_text: Mapped[str] = mapped_column(Text, default="")
    cv_uploaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    skills: Mapped[list] = mapped_column(JSON, default=list)
    years_experience: Mapped[int | None] = mapped_column(Integer)
    # The user's own notes for the AI grader (what to count, what they're looking for)
    ai_notes: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Company(Base):
    """Company job boards collected for everyone. Starter list + boards users add."""

    __tablename__ = "companies"
    __table_args__ = (UniqueConstraint("ats", "slug"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ats: Mapped[str] = mapped_column(String(20))  # greenhouse | lever | ashby
    slug: Mapped[str] = mapped_column(String(120))
    name: Mapped[str] = mapped_column(String(200))
    added_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GeoCache(Base):
    __tablename__ = "geo_cache"

    query: Mapped[str] = mapped_column(String(300), primary_key=True)  # normalized place text
    lat: Mapped[float | None] = mapped_column(Float)  # None = looked up, not found
    lon: Mapped[float | None] = mapped_column(Float)
    label: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SearchCache(Base):
    """JSearch results per query, shared by all users to save the monthly quota."""

    __tablename__ = "search_cache"

    query: Mapped[str] = mapped_column(String(300), primary_key=True)
    results: Mapped[list] = mapped_column(JSON, default=list)
    quota_remaining: Mapped[int | None] = mapped_column(Integer)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PostingCache(Base):
    """Job pages already read (LinkedIn), shared by all users, so a job is fetched once even if nobody keeps it."""

    __tablename__ = "posting_cache"

    key: Mapped[str] = mapped_column(String(300), primary_key=True)  # "<source>:<external id>"
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CollectionRun(Base):
    __tablename__ = "collection_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )  # None = scheduled
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    added: Mapped[int] = mapped_column(Integer, default=0)
    seen: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[str] = mapped_column(Text, default="")
    stats: Mapped[dict | None] = mapped_column(JSON)  # what was found per source and why jobs were skipped


class Event(Base):
    """Timeline entry for a job: status change, note, email (later), etc."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(30))  # created | status | note | email
    text: Mapped[str] = mapped_column(Text, default="")
    url: Mapped[str | None] = mapped_column(Text)  # e.g. the email in Gmail
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    job: Mapped[Job] = relationship(back_populates="events")


class GmailAccount(Base):
    """A user's Gmail connection. The refresh token is stored encrypted (services/gmail/oauth.py)."""

    __tablename__ = "gmail_accounts"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), default="")
    refresh_token: Mapped[str] = mapped_column(Text)  # encrypted
    history_id: Mapped[str | None] = mapped_column(String(40))  # where the last check stopped
    label_id: Mapped[str | None] = mapped_column(String(100))  # no longer used (labels are looked up by name)
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str] = mapped_column(Text, default="")


class MailRule(Base):
    """The user's own rule for mail from one sender: which Gmail label it gets, whether it's marked read and
    archived, and whether the jobs it lists are added (services/gmail/rules.py, services/mail_sources/)."""

    __tablename__ = "mail_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100), default="")
    # "info@jobnet.co.il" (that address) or "@linkedin.com" (any address at that domain or its subdomains)
    from_match: Mapped[str] = mapped_column(String(320))
    from_name: Mapped[str] = mapped_column(String(200), default="")  # optional: the sender name must match too
    label: Mapped[str] = mapped_column(String(200), default="")  # "" = no label
    mark_read: Mapped[bool] = mapped_column(Boolean, default=True)
    archive: Mapped[bool] = mapped_column(Boolean, default=True)  # take out of the Inbox
    collect_jobs: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    position: Mapped[int] = mapped_column(Integer, default=0)  # tried in this order; the first match wins
    matched_count: Mapped[int] = mapped_column(Integer, default=0)
    jobs_added: Mapped[int] = mapped_column(Integer, default=0)
    last_matched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GmailMessage(Base):
    """An email the app acted on: a job email (confirmation / rejection / interview), a job alert whose jobs
    were read (job_alert), or mail a rule filed (filed). Only sender, subject, date and what was done: never
    the body. Other mail is never stored."""

    __tablename__ = "gmail_messages"
    __table_args__ = (UniqueConstraint("user_id", "gmail_id", name="uq_gmail_user_message"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    gmail_id: Mapped[str] = mapped_column(String(40))
    thread_id: Mapped[str] = mapped_column(String(40), default="", index=True)
    sender: Mapped[str] = mapped_column(String(320), default="")
    subject: Mapped[str] = mapped_column(String(500), default="")
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(String(20))  # confirmation | rejection | interview | job_alert | filed
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    # status_changed | created_job | no_change | unmatched | undone; filed (by a rule) | jobs (a job alert read)
    action: Mapped[str] = mapped_column(String(20))
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("mail_rules.id", ondelete="SET NULL"))
    jobs_found: Mapped[int] = mapped_column(Integer, default=0)  # job alert: jobs listed in the email
    jobs_added: Mapped[int] = mapped_column(Integer, default=0)  # ... and added to the user's jobs
    details: Mapped[dict | None] = mapped_column(JSON)  # job alert: why the others were skipped, and the titles added
    previous_status: Mapped[str | None] = mapped_column(String(20))
    moved: Mapped[bool] = mapped_column(Boolean, default=False)  # moved out of the Inbox to the label
    company_guess: Mapped[str] = mapped_column(String(200), default="")
    title_guess: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PushSubscription(Base):
    """A browser or installed app that gets push notifications for this user (Web Push, see services/push.py)."""

    __tablename__ = "push_subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(Text, unique=True)  # the browser's push service address
    p256dh: Mapped[str] = mapped_column(String(200))
    auth: Mapped[str] = mapped_column(String(100))
    device: Mapped[str] = mapped_column(String(300), default="")  # browser name, to show in Settings
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
