"""SQLAlchemy ORM models."""
from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, deferred, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Site(Base):
    __tablename__ = "sites"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(String(2048))
    domain: Mapped[str] = mapped_column(String(255), index=True)
    gsc_property: Mapped[str | None] = mapped_column(String(512), nullable=True)
    crawl_config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    crawls: Mapped[list[Crawl]] = relationship(back_populates="site", cascade="all, delete-orphan", passive_deletes=True)


class Competitor(Base):
    __tablename__ = "competitors"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(String(2048))
    domain: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Filled when AI Keyword Research verified the competitor from its own website (migration 0004); empty for manual entries.
    source: Mapped[str] = mapped_column(String(30), default="manual", server_default="manual")  # manual | keyword_research
    kind: Mapped[str | None] = mapped_column(String(10), nullable=True)  # Direct | Indirect
    location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    services: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)  # services in common with the site
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # why, ranking pages, overlapping keywords, visibility
    verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Crawl(Base):
    __tablename__ = "crawls"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    competitor_id: Mapped[int | None] = mapped_column(ForeignKey("competitors.id", ondelete="CASCADE"), nullable=True, index=True)
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued|running|completed|failed|cancelled
    start_url: Mapped[str] = mapped_column(String(2048))
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    stats: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    pages_crawled: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    site: Mapped[Site] = relationship(back_populates="crawls")


class Page(Base):
    """One crawled URL (HTML page, redirect, asset or failed request)."""

    __tablename__ = "pages"
    id: Mapped[int] = mapped_column(primary_key=True)
    crawl_id: Mapped[int] = mapped_column(ForeignKey("crawls.id", ondelete="CASCADE"))
    url: Mapped[str] = mapped_column(String(2048))
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    content_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    is_html: Mapped[bool] = mapped_column(Boolean, default=False)
    redirect_to: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    depth: Mapped[int | None] = mapped_column(Integer, nullable=True)
    found_via: Mapped[str] = mapped_column(String(20), default="link")  # start|link|sitemap|redirect
    blocked_by_robots: Mapped[bool] = mapped_column(Boolean, default=False)
    in_sitemap: Mapped[bool] = mapped_column(Boolean, default=False)
    indexable: Mapped[bool] = mapped_column(Boolean, default=False)
    indexability_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    h1: Mapped[str | None] = mapped_column(Text, nullable=True)
    canonical: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    meta_robots: Mapped[str | None] = mapped_column(String(255), nullable=True)
    lang: Mapped[str | None] = mapped_column(String(35), nullable=True)
    word_count: Mapped[int] = mapped_column(Integer, default=0)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    response_ms: Mapped[int] = mapped_column(Integer, default=0)
    content_hash: Mapped[str | None] = mapped_column(String(40), nullable=True)
    simhash: Mapped[str | None] = mapped_column(String(16), nullable=True)
    inlinks: Mapped[int] = mapped_column(Integer, default=0)
    outlinks: Mapped[int] = mapped_column(Integer, default=0)
    external_outlinks: Mapped[int] = mapped_column(Integer, default=0)
    pagerank: Mapped[float] = mapped_column(Float, default=0.0)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    issue_count: Mapped[int] = mapped_column(Integer, default=0)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # headings, images, og, schema, hreflang ...
    text: Mapped[str | None] = deferred(mapped_column(Text, nullable=True))  # extracted body text (truncated)

    __table_args__ = (
        Index("ix_pages_crawl_url", "crawl_id", "url"),
        Index("ix_pages_crawl_status", "crawl_id", "status_code"),
    )


class Link(Base):
    __tablename__ = "links"
    id: Mapped[int] = mapped_column(primary_key=True)
    crawl_id: Mapped[int] = mapped_column(ForeignKey("crawls.id", ondelete="CASCADE"))
    source_page_id: Mapped[int] = mapped_column(Integer, index=True)
    source_url: Mapped[str] = mapped_column(String(2048))
    target_url: Mapped[str] = mapped_column(String(2048))
    anchor: Mapped[str | None] = mapped_column(String(500), nullable=True)
    kind: Mapped[str] = mapped_column(String(12), default="a")  # a|img
    nofollow: Mapped[bool] = mapped_column(Boolean, default=False)
    is_internal: Mapped[bool] = mapped_column(Boolean, default=True)
    target_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    target_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # link verification (see crawler/linkstatus.py); empty for crawls made before it existed
    category: Mapped[str | None] = mapped_column(String(24), nullable=True)
    final_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    redirect_chain: Mapped[list | None] = mapped_column(JSON, nullable=True)
    checked_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    check_method: Mapped[str | None] = mapped_column(String(8), nullable=True)

    __table_args__ = (
        Index("ix_links_crawl_target", "crawl_id", "target_url"),
        Index("ix_links_crawl_internal", "crawl_id", "is_internal"),
    )


class Issue(Base):
    __tablename__ = "issues"
    id: Mapped[int] = mapped_column(primary_key=True)
    crawl_id: Mapped[int] = mapped_column(ForeignKey("crawls.id", ondelete="CASCADE"))
    page_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    url: Mapped[str] = mapped_column(String(2048))
    rule_id: Mapped[str] = mapped_column(String(60))
    severity: Mapped[str] = mapped_column(String(10))
    category: Mapped[str] = mapped_column(String(30))
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    __table_args__ = (Index("ix_issues_crawl_rule", "crawl_id", "rule_id"),)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    site_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), default="queued")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Keyword(Base):
    __tablename__ = "keywords"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    keyword: Mapped[str] = mapped_column(String(500))
    source: Mapped[str] = mapped_column(String(40), default="manual")
    intent: Mapped[str | None] = mapped_column(String(20), nullable=True)
    cluster: Mapped[str | None] = mapped_column(String(255), nullable=True)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (Index("ix_keywords_site_kw", "site_id", "keyword", unique=True),)


class GscRow(Base):
    """Search Console performance data. ``dataset`` tells which dimensions are populated."""

    __tablename__ = "gsc_rows"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"))
    dataset: Mapped[str] = mapped_column(String(20))  # query_page|country|device|appearance
    day: Mapped[date | None] = mapped_column(Date, nullable=True)
    query: Mapped[str | None] = mapped_column(String(700), nullable=True)
    page: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    country: Mapped[str | None] = mapped_column(String(8), nullable=True)
    device: Mapped[str | None] = mapped_column(String(12), nullable=True)
    appearance: Mapped[str | None] = mapped_column(String(60), nullable=True)
    clicks: Mapped[float] = mapped_column(Float, default=0)
    impressions: Mapped[float] = mapped_column(Float, default=0)
    position: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(10), default="api")  # api|csv

    __table_args__ = (Index("ix_gsc_site_ds_day", "site_id", "dataset", "day"),)


class SerpReport(Base):
    """One saved SERP analysis: the keyword, the search settings, the target page the user chose and the full result.

    ``target_url`` is exactly what the user selected (never replaced by another page); ``collected_at`` is when the search provider answered."""

    __tablename__ = "serp_reports"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), nullable=True, index=True)
    keyword: Mapped[str] = mapped_column(String(200))
    country: Mapped[str] = mapped_column(String(2), default="us")
    lang: Mapped[str] = mapped_column(String(2), default="en")
    target_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    provider: Mapped[str] = mapped_column(String(20), default="none")
    collected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Ga4Link(Base):
    """The Google Analytics 4 property chosen for a site, with sync state. Tokens are not here: they belong to the
    account that connected Google (encrypted private settings); the client secret is never stored in the database."""

    __tablename__ = "ga4_links"
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), primary_key=True)
    property_id: Mapped[str] = mapped_column(String(32))  # digits only, e.g. "123456789"
    property_name: Mapped[str] = mapped_column(String(300), default="")
    account_name: Mapped[str] = mapped_column(String(300), default="")
    selected_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    selected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_sync_status: Mapped[str] = mapped_column(String(20), default="never")  # never|ok|error
    last_error: Mapped[str] = mapped_column(Text, default="")
    synced_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    synced_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # time zone, key events configured, dropped metrics, period totals


class Ga4Row(Base):
    """Daily Google Analytics 4 data. ``report`` says what ``dim`` holds: overview ("" - one row per day), landing (landing-page
    path, with ``channel``), channel, device, country. Metrics GA4 did not return are NULL, never 0."""

    __tablename__ = "ga4_rows"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"))
    report: Mapped[str] = mapped_column(String(16))
    day: Mapped[date] = mapped_column(Date)
    dim: Mapped[str] = mapped_column(String(1024), default="")
    channel: Mapped[str] = mapped_column(String(64), default="")
    total_users: Mapped[float | None] = mapped_column(Float, nullable=True)
    active_users: Mapped[float | None] = mapped_column(Float, nullable=True)
    new_users: Mapped[float | None] = mapped_column(Float, nullable=True)
    sessions: Mapped[float | None] = mapped_column(Float, nullable=True)
    engaged_sessions: Mapped[float | None] = mapped_column(Float, nullable=True)
    engagement_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    views: Mapped[float | None] = mapped_column(Float, nullable=True)
    key_events: Mapped[float | None] = mapped_column(Float, nullable=True)

    __table_args__ = (Index("ux_ga4_rows_key", "site_id", "report", "day", "dim", "channel", unique=True),
                      Index("ix_ga4_rows_site_report_day", "site_id", "report", "day"))


class Backlink(Base):
    __tablename__ = "backlinks"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    source_url: Mapped[str] = mapped_column(String(2048))
    source_domain: Mapped[str] = mapped_column(String(255), index=True)
    target_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    anchor: Mapped[str | None] = mapped_column(String(500), nullable=True)
    nofollow: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    origin: Mapped[str] = mapped_column(String(30), default="import")  # which dataset supplied the row
    status: Mapped[str] = mapped_column(String(20), default="unverified")  # unverified|live|lost|source_error
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_checked: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 0014: provenance and attributes. All nullable: rows saved before 0014 keep their values and read as "not recorded".
    import_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # the BacklinkImport that added the row
    discovered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # the dataset's own date (e.g. GSC "Last crawled")
    link_type: Mapped[str | None] = mapped_column(String(30), nullable=True)  # text|image|redirect|... as the dataset says
    rel: Mapped[str | None] = mapped_column(String(60), nullable=True)  # rel tokens: "nofollow", "sponsored ugc", "" (= follow)
    reported_status: Mapped[str | None] = mapped_column(String(40), nullable=True)  # the dataset's own status column, never ours
    confidence: Mapped[str | None] = mapped_column(String(10), nullable=True)  # high|medium|low: how much the source can be trusted
    source_title: Mapped[str | None] = mapped_column(String(500), nullable=True)  # title of the linking page when we fetched it
    verified_live_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # last time QRM itself found the link on the page
    reported_links: Mapped[int | None] = mapped_column(Integer, nullable=True)  # domain-level rows: links the dataset reports for the domain


class Monitor(Base):
    __tablename__ = "monitors"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(30))  # uptime|audit|sitemap|metadata|competitor|gsc
    name: Mapped[str] = mapped_column(String(255))
    interval_hours: Mapped[float] = mapped_column(Float, default=24)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    state: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_run: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    next_run: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    monitor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    severity: Mapped[str] = mapped_column(String(10), default="medium")
    title: Mapped[str] = mapped_column(String(300))
    message: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class PageSpeedResult(Base):
    __tablename__ = "pagespeed_results"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), nullable=True, index=True)
    owner_id: Mapped[int] = mapped_column(Integer, index=True)
    url: Mapped[str] = mapped_column(String(2048))
    strategy: Mapped[str] = mapped_column(String(10))
    source: Mapped[str] = mapped_column(String(20))  # psi_api|local_lighthouse
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Citation(Base):
    """Local-SEO citation (business listing) imported by the user."""

    __tablename__ = "citations"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(255))
    url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(60), nullable=True)


class Setting(Base):
    """Instance-wide key/value settings (integration credentials, provider choices)."""

    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AiCredential(Base):
    """A user's API key for a hosted AI provider (OpenAI, Groq, Gemini). The key is stored encrypted, never returned by the API."""

    __tablename__ = "ai_credentials"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(30))
    encrypted_key: Mapped[str] = mapped_column(Text)
    default_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (Index("ix_ai_credentials_owner_provider", "owner_id", "provider", unique=True),)


class AiTaskRoute(Base):
    """Which provider/model handles an AI task for a user. ``task`` is ``*`` for the user's default."""

    __tablename__ = "ai_task_routes"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    task: Mapped[str] = mapped_column(String(40))
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)

    __table_args__ = (Index("ix_ai_task_routes_owner_task", "owner_id", "task", unique=True),)


class Recommendation(Base):
    """An actionable SEO recommendation derived from one audit issue on one URL (AI SEO Agent / Action Center).

    ``status`` is the user's workflow state. ``detected_fixed`` only says the latest crawl no longer shows the issue; a recommendation
    becomes ``verified`` only when the user marked it applied AND a later crawl re-checked the URL and no longer found the issue.
    """

    __tablename__ = "recommendations"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    rule_id: Mapped[str] = mapped_column(String(60))
    url: Mapped[str] = mapped_column(String(2048))
    title: Mapped[str] = mapped_column(String(200))
    severity: Mapped[str] = mapped_column(String(10))
    category: Mapped[str] = mapped_column(String(30))
    priority: Mapped[int] = mapped_column(Integer, default=0)  # 0-100, higher first
    impact: Mapped[str] = mapped_column(String(10), default="medium")  # estimate, not a ranking prediction
    difficulty: Mapped[str] = mapped_column(String(10), default="moderate")
    status: Mapped[str] = mapped_column(String(15), default="pending")  # pending|in_progress|applied|verified|rejected
    problem: Mapped[str] = mapped_column(Text, default="")
    why: Mapped[str] = mapped_column(Text, default="")
    fix: Mapped[str] = mapped_column(Text, default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    ai_suggestion: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    first_seen_crawl_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_seen_crawl_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detected_fixed: Mapped[bool] = mapped_column(Boolean, default=False)
    verification: Mapped[str] = mapped_column(String(25), default="")  # ""|awaiting_recrawl|confirmed_absent|still_present|not_recrawled|regressed
    applied_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    verified_crawl_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    # Structured fields (migration 0004). Audit recommendations keep source="audit"; keyword and competitor findings add the rest.
    # Everything here is measured or rule-based; AI-written wording goes only into ai_suggestion (labelled AI-written).
    source: Mapped[str] = mapped_column(String(20), default="audit", server_default="audit")  # audit | keywords | competitors
    current_situation: Mapped[str | None] = mapped_column(Text, nullable=True)
    supporting_data: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)  # [{label, value, source, kind: measured|estimate}]
    steps: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    expected_benefit: Mapped[str | None] = mapped_column(Text, nullable=True)
    related_keywords: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    related_pages: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    confidence: Mapped[str | None] = mapped_column(String(10), nullable=True)  # high | medium | low
    evidence_source: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("ix_recommendations_site_rule_url", "site_id", "rule_id", "url", unique=True),
                      Index("ix_recommendations_site_status", "site_id", "status"))


class PluginConnection(Base):
    """A user's connection to an integration plugin. Credentials are stored encrypted and are never returned by the API."""

    __tablename__ = "plugin_connections"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    plugin: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(15), default="untested")  # untested|connected|error
    encrypted_credentials: Mapped[str] = mapped_column(Text, default="")
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_import: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (Index("ix_plugin_connections_owner_plugin", "owner_id", "plugin", unique=True),)


# ----------------------------------------------------------------------------- AI optimisation (migration 0006)
class OptOpportunity(Base):
    """An optimisation opportunity detected from measured data (crawl, Search Console, PageSpeed).

    ``evidence`` holds the measured facts it rests on ([{label, value, source, kind: measured|estimate}]). Impact is always an
    estimate with its basis written out; nothing here is a ranking or traffic prediction.
    """

    __tablename__ = "opt_opportunities"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    type: Mapped[str] = mapped_column(String(40))
    fingerprint: Mapped[str] = mapped_column(String(64))  # sha1(type|url|query): stable across detection runs
    url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    query: Mapped[str | None] = mapped_column(String(700), nullable=True)
    title: Mapped[str] = mapped_column(String(300))
    summary: Mapped[str] = mapped_column(Text, default="")
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    data_sources: Mapped[list[str]] = mapped_column(JSON, default=list)
    priority: Mapped[int] = mapped_column(Integer, default=0)  # 0-100
    difficulty: Mapped[str] = mapped_column(String(10), default="moderate")  # easy|moderate|hard
    impact: Mapped[str] = mapped_column(String(10), default="medium")  # low|medium|high (estimate)
    impact_basis: Mapped[str] = mapped_column(Text, default="")
    confidence: Mapped[str] = mapped_column(String(10), default="medium")  # low|medium|high
    confidence_reason: Mapped[str] = mapped_column(Text, default="")
    high_impact_change: Mapped[bool] = mapped_column(Boolean, default=False)  # touches indexing/URLs/canonicals: manual only
    status: Mapped[str] = mapped_column(String(12), default="open")  # open|dismissed|resolved
    ai_explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_provider: Mapped[str | None] = mapped_column(String(80), nullable=True)
    crawl_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (Index("ix_opt_opportunities_site_fp", "site_id", "fingerprint", unique=True),
                      Index("ix_opt_opportunities_site_status", "site_id", "status"))


class OptChange(Base):
    """A concrete proposed change to one element of one page (the replacement text, not advice), with its approval state.

    Statuses: suggested -> under_review -> approved -> applied -> monitoring -> successful | not_improved; rejected and
    reverted are reachable as described in ``optimization.workflow``. ``applied`` is only set when a person confirms they
    published it or when an integration with write access reports success: never assumed.
    """

    __tablename__ = "opt_changes"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    opportunity_id: Mapped[int | None] = mapped_column(ForeignKey("opt_opportunities.id", ondelete="SET NULL"), nullable=True, index=True)
    url: Mapped[str] = mapped_column(String(2048))
    element: Mapped[str] = mapped_column(String(30))  # title|meta_description|h1|intro|section|faq|schema|internal_link|alt_text
    original_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    proposed_value: Mapped[str] = mapped_column(Text, default="")
    rationale: Mapped[str] = mapped_column(Text, default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # e.g. internal link: source paragraph, anchor, target
    target_query: Mapped[str | None] = mapped_column(String(700), nullable=True)
    high_impact: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(15), default="suggested")
    source: Mapped[str] = mapped_column(String(10), default="ai")  # ai|rule|manual
    ai_provider: Mapped[str | None] = mapped_column(String(80), nullable=True)
    applied_via: Mapped[str | None] = mapped_column(String(20), nullable=True)  # manual|wordpress|shopify
    applied_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    baseline: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # measured GSC/crawl figures captured when applied
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    # Version-bound approval (migration 0011): every change to the proposed text increments ``version``; an approval records the
    # version and a hash of exactly what was approved, and publishing refuses anything that no longer matches.
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    approved_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    approved_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    wp_page_id: Mapped[int | None] = mapped_column(ForeignKey("wp_pages.id", ondelete="SET NULL"), nullable=True, index=True)
    # Which AI run wrote the suggestion (0012). Empty on rows created before 0012 and on changes not written by AI.
    ai_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(80), nullable=True)
    ai_run_uid: Mapped[str | None] = mapped_column(String(36), nullable=True)

    __table_args__ = (Index("ix_opt_changes_site_status", "site_id", "status"),)


class OptVariation(Base):
    """One candidate wording (A/B/C...) for a change. Exactly one may be ``selected``; it becomes the change's proposed value."""

    __tablename__ = "opt_variations"
    id: Mapped[int] = mapped_column(primary_key=True)
    change_id: Mapped[int] = mapped_column(ForeignKey("opt_changes.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(10))
    value: Mapped[str] = mapped_column(Text)
    rationale: Mapped[str] = mapped_column(Text, default="")
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # measured on the text itself: length, keyword present...
    selected: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class OptPageVersion(Base):
    """Version history of an element: what the crawl saw, what was proposed, applied or rolled back, in order."""

    __tablename__ = "opt_page_versions"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    change_id: Mapped[int | None] = mapped_column(ForeignKey("opt_changes.id", ondelete="SET NULL"), nullable=True, index=True)
    url: Mapped[str] = mapped_column(String(2048))
    element: Mapped[str] = mapped_column(String(30))
    value: Mapped[str | None] = mapped_column(Text, nullable=True)
    kind: Mapped[str] = mapped_column(String(12))  # original|proposed|applied|reverted|observed
    note: Mapped[str] = mapped_column(String(500), default="")
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class OptAuditLog(Base):
    """Append-only approval and action history for opportunities, changes and experiments."""

    __tablename__ = "opt_audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    entity: Mapped[str] = mapped_column(String(20))  # opportunity|change|experiment
    entity_id: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(30))
    from_status: Mapped[str | None] = mapped_column(String(15), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(15), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (Index("ix_opt_audit_log_entity", "entity", "entity_id"),)


class OptMeasurement(Base):
    """A before/after measurement of an applied change over a window (7, 28 or 90 days), from stored GSC rows only."""

    __tablename__ = "opt_measurements"
    id: Mapped[int] = mapped_column(primary_key=True)
    change_id: Mapped[int] = mapped_column(ForeignKey("opt_changes.id", ondelete="CASCADE"), index=True)
    window_days: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(15))  # waiting|insufficient|measured
    before: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    after: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    site_before: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # whole-site figures for the same windows
    site_after: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    confounders: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    verdict: Mapped[str] = mapped_column(String(20), default="")  # improved|declined|no_clear_change|insufficient_data
    measured_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (Index("ix_opt_measurements_change_window", "change_id", "window_days", unique=True),)


class LinkDecision(Base):
    """A person's recorded decision about one link destination of a site, e.g. "this is a false positive: the page works".

    Kept per site (so one account never affects another) and never deleted: withdrawing a decision sets ``revoked_at``,
    so the history of who decided what, when and on which evidence stays available. Only active decisions
    (``revoked_at`` empty) exclude the URL from the audit's broken/unverified link counts.
    """

    __tablename__ = "link_decisions"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    url: Mapped[str] = mapped_column(String(2048))
    decision: Mapped[str] = mapped_column(String(20), default="false_positive")
    note: Mapped[str] = mapped_column(Text, default="")
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # the stored check result when the decision was made
    crawl_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    decided_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    revoke_note: Mapped[str] = mapped_column(Text, default="")


class DataSource(Base):
    """An instance-wide search / trends data source managed by administrators (Settings > Integrations > Data sources).

    ``key`` is the registry id of a built-in provider (``google_trends``...) or ``custom:<slug>`` for an administrator-defined
    API provider. Credentials are encrypted at rest and never returned by the API."""

    __tablename__ = "data_sources"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True)
    provider: Mapped[str] = mapped_column(String(40))  # registry provider type
    name: Mapped[str] = mapped_column(String(120))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    encrypted_credentials: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="not_tested")  # not_tested|connected|error|disabled
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_sync: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    next_sync_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class DataSourceItem(Base):
    """One normalized data point from a data source. ``raw`` keeps the provider's original fields for provenance."""

    __tablename__ = "data_source_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    source_key: Mapped[str] = mapped_column(String(80))
    provider: Mapped[str] = mapped_column(String(40))
    metric: Mapped[str] = mapped_column(String(40))  # trending_search|suggestion|pageviews|interest|custom
    term: Mapped[str] = mapped_column(String(500))
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    value_label: Mapped[str | None] = mapped_column(String(60), nullable=True)
    unit: Mapped[str | None] = mapped_column(String(40), nullable=True)
    geo: Mapped[str | None] = mapped_column(String(10), nullable=True)
    language: Mapped[str | None] = mapped_column(String(10), nullable=True)
    observed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    raw: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    __table_args__ = (Index("ix_data_source_items_source", "source_key", "fetched_at"), Index("ix_data_source_items_term", "term"))


# ----------------------------------------------------------------------------- WordPress automation (migration 0011)
class WpConnection(Base):
    """A WordPress site connected to one project (site) through the REST API with an Application Password.

    The application password is stored encrypted (``ai_providers.crypto``) and is never returned to a client. ``capabilities``
    records what was detected at the last test: WordPress user and roles, SEO plugins, the companion plugin and which fields
    can be read and written. Disconnecting clears the credentials but keeps the synced pages and the full history.
    """

    __tablename__ = "wp_connections"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), unique=True)
    base_url: Mapped[str] = mapped_column(String(2048))
    username: Mapped[str] = mapped_column(String(255))
    encrypted_credentials: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="untested")  # untested|connected|error|disconnected
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_sync_cursor: Mapped[str | None] = mapped_column(String(40), nullable=True)  # newest modified_gmt seen (incremental sync)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class WpPage(Base):
    """One WordPress page or post as last read from the REST API (edit context), with the SEO metadata the site exposes.

    ``seo`` = {title, description, canonical, robots, source, writable: [...], unsupported: {field: reason}}: values that could not
    be read are absent and listed in ``unsupported``, never reported as synced. ``audit`` is the latest single-page audit of the
    public URL (``wordpress.audit``).
    """

    __tablename__ = "wp_pages"
    id: Mapped[int] = mapped_column(primary_key=True)
    connection_id: Mapped[int] = mapped_column(ForeignKey("wp_connections.id", ondelete="CASCADE"), index=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    wp_id: Mapped[int] = mapped_column(Integer)
    wp_type: Mapped[str] = mapped_column(String(20))  # page|post
    status: Mapped[str] = mapped_column(String(20))  # publish|draft|pending|private|future
    title: Mapped[str] = mapped_column(Text, default="")
    slug: Mapped[str] = mapped_column(String(400), default="")
    link: Mapped[str] = mapped_column(String(2048), default="")
    modified_gmt: Mapped[str | None] = mapped_column(String(40), nullable=True)
    content_raw: Mapped[str] = mapped_column(Text, default="", nullable=False, deferred=True)
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    excerpt: Mapped[str] = mapped_column(Text, default="")
    seo: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    headings: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    images: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    internal_links: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    featured_media: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    categories: Mapped[list[str]] = mapped_column(JSON, default=list)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    word_count: Mapped[int] = mapped_column(Integer, default=0)
    audit: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # no longer returned by WordPress (kept for history)

    __table_args__ = (Index("ix_wp_pages_conn_item", "connection_id", "wp_type", "wp_id", unique=True),)


class WpSyncRun(Base):
    """History of synchronisations: what was read, what failed and which SEO fields could not be read."""

    __tablename__ = "wp_sync_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    connection_id: Mapped[int] = mapped_column(ForeignKey("wp_connections.id", ondelete="CASCADE"), index=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    mode: Mapped[str] = mapped_column(String(12), default="full")  # full|incremental
    status: Mapped[str] = mapped_column(String(12), default="running")  # running|completed|partial|failed
    counts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    errors: Mapped[list[str]] = mapped_column(JSON, default=list)
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class WpOperation(Base):
    """One publishing or rollback operation against WordPress (also the publishing job record).

    ``op_uid`` is the operation ID shown to people; ``idempotency_key`` (change, approved version, kind) makes a second request for
    the same approved version return the existing operation instead of writing again. ``status`` only reaches ``verified`` after
    the saved value was read back from WordPress and matched; a sent request alone is never success.
    Statuses: queued|running|verified|failed|conflict|verification_failed.
    """

    __tablename__ = "wp_operations"
    id: Mapped[int] = mapped_column(primary_key=True)
    op_uid: Mapped[str] = mapped_column(String(36), unique=True)
    idempotency_key: Mapped[str] = mapped_column(String(120), unique=True)
    kind: Mapped[str] = mapped_column(String(12))  # publish|rollback
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    connection_id: Mapped[int] = mapped_column(ForeignKey("wp_connections.id", ondelete="CASCADE"), index=True)
    wp_page_id: Mapped[int] = mapped_column(ForeignKey("wp_pages.id", ondelete="CASCADE"), index=True)
    change_id: Mapped[int | None] = mapped_column(ForeignKey("opt_changes.id", ondelete="SET NULL"), nullable=True, index=True)
    target_operation_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # for a rollback: the publish operation undone
    approved_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    error_kind: Mapped[str | None] = mapped_column(String(20), nullable=True)  # auth|permission|timeout|rate_limited|conflict|validation|api|network
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    fields: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # what was sent, per field: {from, to} (never credentials)
    verification: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    before_modified: Mapped[str | None] = mapped_column(String(40), nullable=True)
    after_modified: Mapped[str | None] = mapped_column(String(40), nullable=True)
    backup_snapshot_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    after_snapshot_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (Index("ix_wp_operations_page_status", "wp_page_id", "status"),)


class WpSnapshot(Base):
    """An insert-only snapshot of a page: the WordPress data (edit context), the public page as crawled and its audit.

    Kinds: baseline (before a publish: also the backup used by rollback), after (after a publish), rollback_before, rollback_after.
    Rows are never updated or deleted by the application, so an earlier backup is never overwritten.
    """

    __tablename__ = "wp_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    wp_page_id: Mapped[int] = mapped_column(ForeignKey("wp_pages.id", ondelete="CASCADE"), index=True)
    operation_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(20))
    url: Mapped[str] = mapped_column(String(2048))
    wp: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    public: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    audit: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    keywords: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SeoComparison(Base):
    """Before/after comparison of one publish operation, from two snapshots audited with the same method."""

    __tablename__ = "seo_comparisons"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    wp_page_id: Mapped[int] = mapped_column(ForeignKey("wp_pages.id", ondelete="CASCADE"), index=True)
    operation_id: Mapped[int] = mapped_column(ForeignKey("wp_operations.id", ondelete="CASCADE"), unique=True)
    before_snapshot_id: Mapped[int] = mapped_column(Integer)
    after_snapshot_id: Mapped[int] = mapped_column(Integer)
    before_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    after_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    score_delta: Mapped[float | None] = mapped_column(Float, nullable=True)
    resolved: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    introduced: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    remaining: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    changes: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AiRun(Base):
    """One call to an AI provider (0012): who asked for which task, which provider/model/prompt version answered, how long it
    took, whether it failed and whether the answer passed validation. Insert-only apart from ``validation``, which callers may
    extend after parsing. API keys and prompts are never stored (only a hash of the prompt)."""

    __tablename__ = "ai_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_uid: Mapped[str] = mapped_column(String(36), unique=True)
    owner_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    site_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    task: Mapped[str] = mapped_column(String(60), default="unrouted")
    provider: Mapped[str] = mapped_column(String(40))
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    prompt_version: Mapped[str] = mapped_column(String(80))
    system_sha: Mapped[str] = mapped_column(String(16), default="")
    prompt_sha: Mapped[str] = mapped_column(String(16), default="")
    prompt_chars: Mapped[int] = mapped_column(Integer, default=0)
    output_chars: Mapped[int] = mapped_column(Integer, default=0)
    output: Mapped[str | None] = deferred(mapped_column(Text, nullable=True))
    status: Mapped[str] = mapped_column(String(20))  # ok | error
    error_kind: Mapped[str | None] = mapped_column(String(40), nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    fallback_of: Mapped[str | None] = mapped_column(String(36), nullable=True)  # run_uid of the failed primary run
    validation: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class AiTaskFallback(Base):
    """Optional fallback provider for one AI task of one user (0012). Off unless ``enabled``; used only when the routed provider
    fails at call time, and only after the same privacy check as any other provider."""

    __tablename__ = "ai_task_fallbacks"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    task: Mapped[str] = mapped_column(String(40))
    provider: Mapped[str] = mapped_column(String(30))
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (Index("ix_ai_task_fallbacks_owner_task", "owner_id", "task", unique=True),)


class SiteProfile(Base):
    """Website business knowledge profile (0012). Each build or edit inserts a new version; the newest version of a site is
    the current one and older versions are kept unchanged. ``profile`` holds sections of items, each marked ``fact`` (with the
    source URLs and the exact quote it was verified against) or ``assumption``."""

    __tablename__ = "site_profiles"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    origin: Mapped[str] = mapped_column(String(20))  # build | edit
    crawl_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    profile: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    stats: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    ai_run_uid: Mapped[str | None] = mapped_column(String(36), nullable=True)
    ai_provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    ai_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(80), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (Index("ix_site_profiles_site_version", "site_id", "version", unique=True),)


class SeoStrategy(Base):
    """An AI-written SEO strategy (0013): the configured AI model's interpretation of one or more evidence-backed opportunities.

    ``evidence`` is a snapshot of the measured facts the strategy cites (so it stays reviewable after the data changes); the
    priority is QRM's transparent score of the cited opportunities (``priority_detail``), the model's own view is kept next to it
    (``ai_priority``). ``status`` is the user's workflow state; nothing here publishes or executes anything."""

    __tablename__ = "seo_strategies"
    id: Mapped[int] = mapped_column(primary_key=True)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # 0014: category-specific fields (link building)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    title: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(30), index=True)
    objective: Mapped[str] = mapped_column(Text, default="")
    problem: Mapped[str] = mapped_column(Text, default="")
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)  # [{ref, text, source, opportunity_id}]
    urls: Mapped[list[str]] = mapped_column(JSON, default=list)
    keywords: Mapped[list[str]] = mapped_column(JSON, default=list)
    actions: Mapped[list[str]] = mapped_column(JSON, default=list)
    dependencies: Mapped[list[str]] = mapped_column(JSON, default=list)
    success_criteria: Mapped[list[str]] = mapped_column(JSON, default=list)
    impact_direction: Mapped[str] = mapped_column(Text, default="")
    difficulty: Mapped[str] = mapped_column(String(10), default="medium")  # low | medium | high
    priority: Mapped[str] = mapped_column(String(10), default="medium", index=True)  # high | medium | low (QRM score, or the user's override)
    priority_score: Mapped[int] = mapped_column(Integer, default=0)
    priority_detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # {components, why, override?}
    ai_priority: Mapped[str | None] = mapped_column(String(10), nullable=True)
    ai_priority_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    opportunity_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="new", index=True)
    outcome: Mapped[str | None] = mapped_column(String(20), nullable=True)  # successful | unsuccessful | needs_reassessment
    notes: Mapped[str] = mapped_column(Text, default="")
    edited: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    ai_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    ai_run_uid: Mapped[str | None] = mapped_column(String(36), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(80), nullable=True)
    baseline: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # measured when implementation starts
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class SeoStrategyEvent(Base):
    """One entry of a strategy's history (0013): creation, status changes, edits (field, before, after), notes, outcomes.
    Append-only: entries are never changed or deleted by the application."""

    __tablename__ = "seo_strategy_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    strategy_id: Mapped[int] = mapped_column(ForeignKey("seo_strategies.id", ondelete="CASCADE"), index=True)
    site_id: Mapped[int] = mapped_column(Integer, index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kind: Mapped[str] = mapped_column(String(20))  # created | status | edit | note | outcome | baseline
    from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    changes: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class BacklinkImport(Base):
    """One committed backlink dataset import (0014): who imported which file, how it was read and what happened to every row.
    Rows are never overwritten: a duplicate of an existing backlink is skipped and counted here."""

    __tablename__ = "backlink_imports"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provider: Mapped[str] = mapped_column(String(30))  # gsc_export|csv
    file_format: Mapped[str] = mapped_column(String(40))  # gsc_latest_links|gsc_top_linking_sites|gsc_top_linked_pages|gsc_top_linking_text|generic
    filename: Mapped[str] = mapped_column(String(255), default="")
    mapping: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # field -> column header
    rows_total: Mapped[int] = mapped_column(Integer, default=0)
    added: Mapped[int] = mapped_column(Integer, default=0)
    duplicates: Mapped[int] = mapped_column(Integer, default=0)
    invalid: Mapped[int] = mapped_column(Integer, default=0)
    problems: Mapped[list[Any]] = mapped_column(JSON, default=list)  # first invalid / duplicate rows with their reason
    aggregates: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # report-level data (GSC top linked pages, linking text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class LinkProspect(Base):
    """A link-building prospect (0014): a website found as discovery evidence (SearXNG results, pages QRM fetched), never a confirmed
    backlink. ``verification`` says what QRM actually checked; ``status`` is the user's outreach workflow state. Contact details are
    only ever what a person typed in; nothing here sends a message."""

    __tablename__ = "link_prospects"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), index=True)
    domain: Mapped[str] = mapped_column(String(255), index=True)
    source_url: Mapped[str] = mapped_column(String(2048))
    title: Mapped[str] = mapped_column(String(500), default="")
    category: Mapped[str] = mapped_column(String(30), index=True)
    origin: Mapped[str] = mapped_column(String(20), default="searxng")  # searxng|manual
    evidence: Mapped[list[Any]] = mapped_column(JSON, default=list)  # [{kind, text, url, query, provider, at}]
    relevance: Mapped[str] = mapped_column(Text, default="")
    matched_terms: Mapped[list[Any]] = mapped_column(JSON, default=list)
    target_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    target_reason: Mapped[str] = mapped_column(Text, default="")
    approach: Mapped[str] = mapped_column(Text, default="")
    competitor_domains: Mapped[list[Any]] = mapped_column(JSON, default=list)  # verified competitors this site appears to link to
    links_to_site: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # None = not checked
    verification: Mapped[str] = mapped_column(String(30), default="search_result")  # search_result|page_checked|link_seen|unreachable
    priority: Mapped[str] = mapped_column(String(10), default="low", index=True)
    priority_score: Mapped[int] = mapped_column(Integer, default=0)
    priority_detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    confidence: Mapped[str] = mapped_column(String(10), default="low")
    effort: Mapped[str] = mapped_column(String(10), default="medium")
    status: Mapped[str] = mapped_column(String(20), default="discovered", index=True)
    contact_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    contact_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    contact_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    contacted_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    follow_up_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    response_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    response_summary: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    backlink_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # the Backlink recorded when the link was acquired
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    discovered_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    __table_args__ = (Index("ux_link_prospects_site_domain_category", "site_id", "domain", "category", unique=True),)


class LinkProspectEvent(Base):
    """Append-only history of a link prospect: discovery, status changes, edits, notes, acquired links."""

    __tablename__ = "link_prospect_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    prospect_id: Mapped[int] = mapped_column(ForeignKey("link_prospects.id", ondelete="CASCADE"), index=True)
    site_id: Mapped[int] = mapped_column(Integer, index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kind: Mapped[str] = mapped_column(String(20))  # discovered|rediscovered|status|edit|note|acquired
    from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    changes: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
