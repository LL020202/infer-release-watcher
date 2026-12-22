"""GitHub Releases API client with ETag conditional requests and retries."""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx

from .models import Release

logger = logging.getLogger(__name__)

GITHUB_API_BASE = "https://api.github.com"
RETRYABLE_STATUS_CODES = frozenset({500, 502, 503, 504})


class GitHubAPIError(RuntimeError):
    """Base error raised when GitHub API calls fail."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class GitHubRateLimitError(GitHubAPIError):
    """Raised when GitHub API rate limit is exceeded."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        reset_at: int | None = None,
    ) -> None:
        super().__init__(message, status_code=status_code)
        self.reset_at = reset_at


@dataclass(frozen=True)
class FetchResult:
    """Result of fetching releases for a repository."""

    not_modified: bool
    releases: list[Release]
    etag: str | None
    rate_limit_remaining: int | None = None
    rate_limit_reset: int | None = None


def _parse_github_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        logger.warning("Failed to parse GitHub timestamp: %r", value)
        return None


def _parse_int_header(headers: httpx.Headers, name: str) -> int | None:
    raw = headers.get(name)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def parse_release(payload: dict[str, Any]) -> Release:
    """Convert a GitHub Release JSON object into a Release model."""
    author_obj = payload.get("author")
    author = "unknown"
    if isinstance(author_obj, dict) and isinstance(author_obj.get("login"), str):
        author = author_obj["login"]

    return Release(
        id=int(payload["id"]),
        tag_name=str(payload.get("tag_name") or ""),
        name=str(payload.get("name") or ""),
        html_url=str(payload.get("html_url") or ""),
        body=str(payload.get("body") or ""),
        draft=bool(payload.get("draft", False)),
        prerelease=bool(payload.get("prerelease", False)),
        published_at=_parse_github_datetime(payload.get("published_at")),
        created_at=_parse_github_datetime(payload.get("created_at")),
        author=author,
    )


class GitHubClient:
    """HTTP client for querying GitHub repository releases."""

    def __init__(
        self,
        *,
        token: str | None = None,
        timeout: float = 15.0,
        per_page: int = 10,
        max_retries: int = 3,
        api_base: str = GITHUB_API_BASE,
        client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._token = token
        self._per_page = per_page
        self._max_retries = max_retries
        self._api_base = api_base.rstrip("/")
        self._sleep = sleep_fn
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout, follow_redirects=True)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> GitHubClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def fetch_releases(
        self,
        repo: str,
        *,
        etag: str | None = None,
    ) -> FetchResult:
        """Fetch recent releases for `owner/repo` using conditional ETag requests."""
        url = f"{self._api_base}/repos/{repo}/releases"
        headers: dict[str, str] = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "infer-release-watcher/0.1.0",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if etag:
            headers["If-None-Match"] = etag

        last_error: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            try:
                response = self._client.get(
                    url,
                    params={"per_page": self._per_page},
                    headers=headers,
                )
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < self._max_retries:
                    delay = float(2 ** (attempt - 1))
                    logger.warning(
                        "GitHub network error for %s (attempt %d/%d): %s; retrying in %.1fs",
                        repo,
                        attempt,
                        self._max_retries,
                        exc,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                raise GitHubAPIError(f"GitHub request failed for {repo}: {exc}") from exc

            remaining = _parse_int_header(response.headers, "X-RateLimit-Remaining")
            reset_at = _parse_int_header(response.headers, "X-RateLimit-Reset")
            response_etag = response.headers.get("ETag") or etag

            if response.status_code == 304:
                return FetchResult(
                    not_modified=True,
                    releases=[],
                    etag=response_etag,
                    rate_limit_remaining=remaining,
                    rate_limit_reset=reset_at,
                )

            if response.status_code == 200:
                try:
                    data = response.json()
                except ValueError as exc:
                    raise GitHubAPIError(
                        f"Invalid JSON returned by GitHub for {repo}: {exc}",
                        status_code=200,
                    ) from exc

                if not isinstance(data, list):
                    raise GitHubAPIError(
                        f"Unexpected GitHub payload for {repo}: expected list.",
                        status_code=200,
                    )

                releases = [parse_release(item) for item in data if isinstance(item, dict)]
                return FetchResult(
                    not_modified=False,
                    releases=releases,
                    etag=response_etag,
                    rate_limit_remaining=remaining,
                    rate_limit_reset=reset_at,
                )

            if response.status_code == 429 or (
                response.status_code == 403 and remaining == 0
            ):
                raise GitHubRateLimitError(
                    f"GitHub API rate limit exceeded for {repo} "
                    f"(status={response.status_code}, reset={reset_at}).",
                    status_code=response.status_code,
                    reset_at=reset_at,
                )

            if response.status_code in RETRYABLE_STATUS_CODES and attempt < self._max_retries:
                delay = float(2 ** (attempt - 1))
                logger.warning(
                    "GitHub returned HTTP %d for %s (attempt %d/%d); retrying in %.1fs",
                    response.status_code,
                    repo,
                    attempt,
                    self._max_retries,
                    delay,
                )
                self._sleep(delay)
                continue

            snippet = response.text[:300].strip()
            raise GitHubAPIError(
                f"GitHub API error for {repo} (HTTP {response.status_code}): {snippet}",
                status_code=response.status_code,
            )

        raise GitHubAPIError(f"GitHub request failed for {repo}: {last_error}")

    def fetch_compare_context(
        self,
        repo: str,
        base_tag: str,
        head_tag: str,
        *,
        max_commits: int = 40,
    ) -> str | None:
        """Fetch compact commit & changed-module summary between two tags.

        Used to enrich AI summarization when a release's own notes are sparse.
        Always fails open (returns None on any HTTP/API error).
        """
        if not base_tag or not head_tag or base_tag == head_tag:
            return None

        compare_spec = f"{quote(base_tag, safe='')}...{quote(head_tag, safe='')}"
        url = f"{self._api_base}/repos/{repo}/compare/{compare_spec}"
        headers: dict[str, str] = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "infer-release-watcher/0.1.0",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"

        try:
            response = self._client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            logger.warning("GitHub compare request failed for %s (%s): %s", repo, compare_spec, exc)
            return None

        if response.status_code != 200:
            logger.debug(
                "GitHub compare unavailable for %s (%s): HTTP %d",
                repo,
                compare_spec,
                response.status_code,
            )
            return None

        try:
            data = response.json()
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None

        total_commits = data.get("total_commits")
        commits = data.get("commits") or []
        files = data.get("files") or []

        lines: list[str] = [f"Compare {base_tag}...{head_tag} (total_commits={total_commits})"]

        if isinstance(files, list) and files:
            dir_counter: Counter[str] = Counter()
            for f in files:
                if not isinstance(f, dict):
                    continue
                filename = str(f.get("filename") or "")
                parts = filename.split("/")
                module = "/".join(parts[:2]) if len(parts) >= 2 else filename
                if module:
                    dir_counter[module] += 1
            if dir_counter:
                top_modules = ", ".join(
                    f"{mod} ({cnt})" for mod, cnt in dir_counter.most_common(12)
                )
                lines.append(f"Top changed modules: {top_modules}")

        if isinstance(commits, list) and commits:
            lines.append("Recent commit subjects:")
            for item in commits[:max_commits]:
                if not isinstance(item, dict):
                    continue
                commit_obj = item.get("commit")
                if not isinstance(commit_obj, dict):
                    continue
                msg = str(commit_obj.get("message") or "").strip()
                first_line = msg.splitlines()[0].strip() if msg else ""
                if first_line:
                    lines.append(f"- {first_line}")

        return "\n".join(lines) if len(lines) > 1 else None
