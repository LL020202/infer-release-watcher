"""Core domain models for infer-release-watcher."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

VALID_HEADER_COLORS = frozenset(
    {
        "blue",
        "wathet",
        "turquoise",
        "green",
        "yellow",
        "orange",
        "red",
        "carmine",
        "violet",
        "purple",
        "indigo",
        "grey",
        "default",
    }
)

VALID_LLM_API_FORMATS = frozenset({"auto", "gemini", "openai"})
VALID_THINKING_LEVELS = frozenset({"minimal", "low", "medium", "high", "xhigh"})
_SLUG_SAFE_RE = re.compile(r"[^a-z0-9_-]+")


@dataclass(frozen=True)
class Release:
    """Normalized representation of a GitHub Release."""

    id: int
    tag_name: str
    name: str
    html_url: str
    body: str
    draft: bool
    prerelease: bool
    published_at: datetime | None
    created_at: datetime | None
    author: str

    @property
    def effective_time(self) -> datetime:
        """Return published_at if present, else created_at, else UTC epoch."""
        if self.published_at is not None:
            return self.published_at
        if self.created_at is not None:
            return self.created_at
        return datetime(1970, 1, 1, tzinfo=timezone.utc)

    @property
    def display_title(self) -> str:
        """Return release title falling back to tag name."""
        stripped = self.name.strip()
        return stripped if stripped else self.tag_name


@dataclass(frozen=True)
class RepoConfig:
    """Per-repository monitoring settings."""

    repo: str
    display_name: str
    header_color: str = "blue"
    include_prerelease: bool = True
    domain_context: str = ""
    slug: str = ""

    @property
    def owner(self) -> str:
        return self.repo.split("/", 1)[0]

    @property
    def name(self) -> str:
        return self.repo.split("/", 1)[1]

    @property
    def effective_slug(self) -> str:
        raw = (self.slug or self.name).strip().lower()
        cleaned = _SLUG_SAFE_RE.sub("-", raw).strip("-")
        return cleaned or "repo"


@dataclass(frozen=True)
class CardConfig:
    """Feishu interactive card rendering settings."""

    max_body_chars: int = 1500
    max_body_lines: int = 25
    keyword_prefix: str = ""


@dataclass(frozen=True)
class LLMConfig:
    """Configuration for optional AI release summarization."""

    enabled: bool = False
    base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    model: str = "gemini-helium"
    api_key: str | None = None
    api_format: str = "auto"
    thinking_level: str = "high"
    timeout_seconds: float = 120.0
    max_input_chars: int = 180000
    compare_enrich_threshold_chars: int = 400

    @property
    def is_ready(self) -> bool:
        """Return True when AI summarization is enabled and has an API key."""
        return self.enabled and bool(self.api_key)


@dataclass(frozen=True)
class ReportConfig:
    """Configuration for Markdown report archiving and GitHub Pages linking."""

    enabled: bool = True
    output_dir: Path = Path("docs")
    base_url: str | None = None
    fallback_repo: str | None = None
    branch: str = "main"


@dataclass(frozen=True)
class SummaryItem:
    """Single categorized bullet item inside an AI release summary."""

    area: str
    detail: str


@dataclass(frozen=True)
class PerfRow:
    """Single row in the hardware/kernel performance optimization table."""

    platform: str
    optimization: str
    impact: str


@dataclass(frozen=True)
class FeatureRow:
    """Single row in the new models and capabilities table."""

    category: str
    item: str
    highlight: str


@dataclass(frozen=True)
class ReleaseSummary:
    """Structured AI summary of a GitHub Release for both Feishu card and Markdown report."""

    tldr: str
    upgrade_advice: str
    upgrade_reason: str
    card_highlights: tuple[str, ...] = ()
    perf_table: tuple[PerfRow, ...] = ()
    feature_table: tuple[FeatureRow, ...] = ()
    engine_details: tuple[SummaryItem, ...] = ()
    breaking_changes: tuple[str, ...] = ()
    upgrade_checklist: tuple[str, ...] = ()
    notable_fixes: tuple[str, ...] = ()
    model_used: str = ""


@dataclass(frozen=True)
class AppConfig:
    """Top-level application configuration."""

    poll_interval_seconds: int
    request_timeout_seconds: float
    timezone: str
    state_file: Path
    card: CardConfig
    repos: tuple[RepoConfig, ...]
    llm: LLMConfig = field(default_factory=LLMConfig)
    report: ReportConfig = field(default_factory=ReportConfig)
    feishu_webhook_url: str | None = None
    feishu_webhook_secret: str | None = None
    github_token: str | None = None


@dataclass
class RepoState:
    """Persisted monitoring state for a single repository."""

    etag: str | None = None
    last_checked_at: str | None = None
    last_tag: str | None = None
    seen_release_ids: list[int] = field(default_factory=list)


@dataclass
class WatcherState:
    """Root state object serialized to state.json."""

    version: int = 1
    repos: dict[str, RepoState] = field(default_factory=dict)
