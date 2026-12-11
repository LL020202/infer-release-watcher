"""Core domain models for infer-release-watcher."""

from __future__ import annotations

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

    @property
    def owner(self) -> str:
        return self.repo.split("/", 1)[0]

    @property
    def name(self) -> str:
        return self.repo.split("/", 1)[1]


@dataclass(frozen=True)
class CardConfig:
    """Feishu interactive card rendering settings."""

    max_body_chars: int = 1500
    max_body_lines: int = 25
    keyword_prefix: str = ""


@dataclass(frozen=True)
class AppConfig:
    """Top-level application configuration."""

    poll_interval_seconds: int
    request_timeout_seconds: float
    timezone: str
    state_file: Path
    card: CardConfig
    repos: tuple[RepoConfig, ...]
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
