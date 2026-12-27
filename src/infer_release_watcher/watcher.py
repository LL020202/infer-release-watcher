"""Core polling orchestration for monitoring GitHub releases and notifying Feishu."""

from __future__ import annotations

import json
import logging
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from .feishu_client import FeishuClient, FeishuWebhookError
from .filter import select_latest_eligible_release, select_new_releases
from .formatter import build_release_card, build_summary_card
from .github_client import GitHubAPIError, GitHubClient, GitHubRateLimitError
from .models import AppConfig, Release, RepoConfig, RepoState
from .report_generator import (
    ReportGenerator,
    build_pages_probe_url,
    build_report_url,
    sanitize_tag_filename,
)
from .state import StateStore
from .summarizer import ReleaseSummarizer

logger = logging.getLogger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class DeferredSummary:
    """AI summary card queued to be sent after docs/ is committed & Pages is ready."""

    repo: str
    tag: str
    card: dict[str, Any]
    report_url: str | None = None
    probe_url: str | None = None


def write_deferred_summaries(path: Path, items: list[DeferredSummary]) -> None:
    """Persist pending AI summary cards to JSON for stage-2 delivery."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "items": [
            {
                "repo": item.repo,
                "tag": item.tag,
                "card": item.card,
                "report_url": item.report_url,
                "probe_url": item.probe_url,
            }
            for item in items
        ],
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_deferred_summaries(path: Path) -> list[DeferredSummary]:
    """Load deferred AI summary cards from disk."""
    if not path.is_file():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw_items = raw.get("items", []) if isinstance(raw, dict) else []
    result: list[DeferredSummary] = []
    for entry in raw_items:
        if not isinstance(entry, dict) or not isinstance(entry.get("card"), dict):
            continue
        result.append(
            DeferredSummary(
                repo=str(entry.get("repo") or ""),
                tag=str(entry.get("tag") or ""),
                card=entry["card"],
                report_url=entry.get("report_url"),
                probe_url=entry.get("probe_url"),
            )
        )
    return result


def wait_for_probe_url(
    probe_url: str,
    *,
    max_wait_seconds: float = 60.0,
    poll_interval_seconds: float = 5.0,
    timeout_seconds: float = 10.0,
    client: httpx.Client | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> bool:
    """Poll a GitHub Pages raw `.md` URL until HTTP 200 or timeout (anti-404 guard)."""
    if max_wait_seconds <= 0:
        return False

    owns_client = client is None
    http_client = client or httpx.Client(timeout=timeout_seconds, follow_redirects=True)
    deadline = monotonic_fn() + max_wait_seconds
    attempt = 0

    try:
        while True:
            attempt += 1
            sep = "&" if "?" in probe_url else "?"
            url = f"{probe_url}{sep}_cb={attempt}"
            try:
                resp = http_client.get(
                    url,
                    headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
                )
                if resp.status_code == 200:
                    logger.info(
                        "Report probe ready (HTTP 200 on attempt %d): %s",
                        attempt,
                        probe_url,
                    )
                    return True
                logger.debug(
                    "Report probe attempt %d returned HTTP %d: %s",
                    attempt,
                    resp.status_code,
                    probe_url,
                )
            except httpx.HTTPError as exc:
                logger.debug("Report probe attempt %d error for %s: %s", attempt, probe_url, exc)

            remaining = deadline - monotonic_fn()
            if remaining <= 0:
                logger.warning(
                    "Report probe timed out after %.0fs (proceeding to send card anyway): %s",
                    max_wait_seconds,
                    probe_url,
                )
                return False
            sleep_fn(min(poll_interval_seconds, remaining))
    finally:
        if owns_client:
            http_client.close()


def send_deferred_summaries(
    path: Path,
    feishu_client: FeishuClient,
    *,
    wait_pages_seconds: float = 60.0,
    poll_interval_seconds: float = 5.0,
    notification_gap_seconds: float = 1.0,
    probe_client: httpx.Client | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    """Deliver deferred AI summary cards after optional GitHub Pages readiness probing."""
    items = load_deferred_summaries(path)
    if not items:
        logger.info("No deferred AI summary cards found in %s.", path)
        return 0

    sent = 0
    for idx, item in enumerate(items):
        if item.probe_url and wait_pages_seconds > 0:
            wait_for_probe_url(
                item.probe_url,
                max_wait_seconds=wait_pages_seconds,
                poll_interval_seconds=poll_interval_seconds,
                client=probe_client,
                sleep_fn=sleep_fn,
            )

        try:
            feishu_client.send_card(item.card)
            sent += 1
            logger.info(
                "Delivered deferred AI summary card for %s %s (report_url=%s).",
                item.repo,
                item.tag,
                item.report_url or "none",
            )
        except FeishuWebhookError as exc:
            logger.error(
                "Failed to deliver deferred AI summary card for %s %s: %s",
                item.repo,
                item.tag,
                exc,
            )

        if idx + 1 < len(items) and notification_gap_seconds > 0:
            sleep_fn(notification_gap_seconds)

    return sent


@dataclass
class RepoCheckReport:
    """Outcome summary for checking a single repository."""

    repo: str
    status: str  # "not_modified", "initialized", "up_to_date", "notified", "error"
    notified_tags: list[str] = field(default_factory=list)
    latest_eligible_tag: str | None = None
    dry_run_cards: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None


class ReleaseWatcher:
    """Coordinates GitHub release polling, reports, AI summary, and Feishu delivery."""

    def __init__(
        self,
        config: AppConfig,
        github_client: GitHubClient,
        feishu_client: FeishuClient | None,
        state_store: StateStore,
        *,
        summarizer: ReleaseSummarizer | None = None,
        report_generator: ReportGenerator | None = None,
        defer_summary_file: Path | None = None,
        notification_gap_seconds: float = 1.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.github_client = github_client
        self.feishu_client = feishu_client
        self.state_store = state_store
        self.summarizer = summarizer
        self.report_generator = report_generator
        self.defer_summary_file = defer_summary_file
        self._notification_gap_seconds = notification_gap_seconds
        self._sleep = sleep_fn

    def check_once(self, *, dry_run: bool = False) -> list[RepoCheckReport]:
        """Run a single check cycle across all configured repositories."""
        state = self.state_store.load()
        reports: list[RepoCheckReport] = []
        deferred_queue: list[DeferredSummary] = []

        for repo_config in self.config.repos:
            report = self._check_repo(
                repo_config,
                state,
                dry_run=dry_run,
                deferred_queue=deferred_queue,
            )
            reports.append(report)

        if not dry_run and self.defer_summary_file is not None and deferred_queue:
            write_deferred_summaries(self.defer_summary_file, deferred_queue)

        return reports

    def init_baseline(self, *, force: bool = False) -> list[RepoCheckReport]:
        """Initialize baseline state for all configured repositories without sending alerts."""
        state = self.state_store.load()
        reports: list[RepoCheckReport] = []

        for repo_config in self.config.repos:
            if not force and repo_config.repo in state.repos:
                existing = state.repos[repo_config.repo]
                logger.info(
                    "Repository %s already initialized (last_tag=%s, tracked=%d); skipping.",
                    repo_config.repo,
                    existing.last_tag,
                    len(existing.seen_release_ids),
                )
                reports.append(
                    RepoCheckReport(
                        repo=repo_config.repo,
                        status="up_to_date",
                        latest_eligible_tag=existing.last_tag,
                    )
                )
                continue

            if force and repo_config.repo in state.repos:
                del state.repos[repo_config.repo]

            report = self._initialize_repo(repo_config, state)
            reports.append(report)

        return reports

    def test_notify(
        self,
        repo_config: RepoConfig,
        *,
        dry_run: bool = False,
    ) -> tuple[Release, list[dict[str, Any]]]:
        """Fetch the latest eligible release for a repo and send (or defer/return) test card(s)."""
        result = self.github_client.fetch_releases(repo_config.repo, etag=None)
        eligible = select_latest_eligible_release(result.releases, repo_config)
        if not eligible:
            raise RuntimeError(
                f"No eligible releases found for {repo_config.repo} "
                f"(include_prerelease={repo_config.include_prerelease})."
            )

        latest = eligible[0]
        prev_tag = eligible[1].tag_name if len(eligible) > 1 else None

        original_card = build_release_card(
            repo_config,
            latest,
            card_config=self.config.card,
            timezone_name=self.config.timezone,
            prev_tag=prev_tag,
        )
        cards: list[dict[str, Any]] = [original_card]

        if not dry_run:
            if self.feishu_client is None:
                raise RuntimeError(
                    "FEISHU_WEBHOOK_URL is not configured; cannot send notification."
                )
            self.feishu_client.send_card(original_card)

        deferred = self._build_ai_summary_and_report(
            repo_config,
            latest,
            prev_tag=prev_tag,
            dry_run=dry_run,
        )
        if deferred is not None:
            cards.append(deferred.card)
            if not dry_run:
                if self.defer_summary_file is not None:
                    existing = load_deferred_summaries(self.defer_summary_file)
                    existing.append(deferred)
                    write_deferred_summaries(self.defer_summary_file, existing)
                else:
                    assert self.feishu_client is not None
                    if self._notification_gap_seconds > 0:
                        self._sleep(self._notification_gap_seconds)
                    try:
                        self.feishu_client.send_card(deferred.card)
                    except FeishuWebhookError as exc:
                        logger.error(
                            "Original test card sent, but AI summary card failed for %s %s: %s",
                            repo_config.repo,
                            latest.tag_name,
                            exc,
                        )

        return latest, cards

    def run_forever(
        self,
        stop_event: threading.Event | None = None,
        *,
        dry_run: bool = False,
    ) -> None:
        """Continuously poll repositories until stop_event is set."""
        event = stop_event or threading.Event()
        interval = self.config.poll_interval_seconds
        logger.info(
            "Starting release watcher daemon for %d repos "
            "(interval=%ds, dry_run=%s, llm=%s, report=%s).",
            len(self.config.repos),
            interval,
            dry_run,
            self.config.llm.is_ready,
            self.config.report.enabled,
        )

        while not event.is_set():
            started = time.monotonic()
            reports = self.check_once(dry_run=dry_run)
            notified_count = sum(len(r.notified_tags) for r in reports)
            error_count = sum(1 for r in reports if r.status == "error")
            elapsed = time.monotonic() - started
            logger.info(
                "Poll cycle finished in %.2fs (notified=%d, errors=%d).",
                elapsed,
                notified_count,
                error_count,
            )

            if event.is_set():
                break

            jitter = random.uniform(0.0, min(5.0, interval * 0.1))
            wait_seconds = max(1.0, interval - elapsed + jitter)
            event.wait(timeout=wait_seconds)

        logger.info("Release watcher daemon stopped cleanly.")

    def _build_ai_summary_and_report(
        self,
        repo_config: RepoConfig,
        release: Release,
        *,
        prev_tag: str | None,
        dry_run: bool,
    ) -> DeferredSummary | None:
        if self.summarizer is None or not self.config.llm.enabled:
            return None

        compare_context: str | None = None
        body_len = len((release.body or "").strip())
        threshold = self.config.llm.compare_enrich_threshold_chars
        if prev_tag and threshold > 0 and body_len < threshold:
            compare_context = self.github_client.fetch_compare_context(
                repo_config.repo,
                prev_tag,
                release.tag_name,
            )

        summary = self.summarizer.summarize(
            repo_config,
            release,
            prev_tag=prev_tag,
            compare_context=compare_context,
        )
        if summary is None:
            return None

        report_url: str | None = None
        probe_url: str | None = None
        if self.config.report.enabled:
            slug = repo_config.effective_slug
            safe_tag = sanitize_tag_filename(release.tag_name)
            if dry_run or self.report_generator is None:
                report_url = build_report_url(self.config.report, slug, safe_tag)
                probe_url = build_pages_probe_url(self.config.report, slug, safe_tag)
            else:
                try:
                    saved = self.report_generator.save_report(
                        repo_config,
                        release,
                        summary,
                        prev_tag=prev_tag,
                    )
                    report_url = saved.report_url
                    probe_url = saved.probe_url
                    logger.info(
                        "Generated Markdown report for %s %s -> %s",
                        repo_config.repo,
                        release.tag_name,
                        saved.file_path,
                    )
                except Exception as exc:
                    logger.error(
                        "Failed to write Markdown report for %s %s (continuing without link): %s",
                        repo_config.repo,
                        release.tag_name,
                        exc,
                    )

        card = build_summary_card(
            repo_config,
            release,
            summary,
            card_config=self.config.card,
            prev_tag=prev_tag,
            report_url=report_url,
        )
        return DeferredSummary(
            repo=repo_config.repo,
            tag=release.tag_name,
            card=card,
            report_url=report_url,
            probe_url=probe_url,
        )

    def _initialize_repo(self, repo_config: RepoConfig, state: Any) -> RepoCheckReport:
        try:
            result = self.github_client.fetch_releases(repo_config.repo, etag=None)
        except (GitHubRateLimitError, GitHubAPIError) as exc:
            logger.error("Failed to initialize %s: %s", repo_config.repo, exc)
            return RepoCheckReport(repo=repo_config.repo, status="error", error=str(exc))

        non_drafts = [r for r in result.releases if not r.draft]
        eligible = select_latest_eligible_release(result.releases, repo_config)
        latest_tag = eligible[0].tag_name if eligible else None

        repo_state = RepoState(
            etag=result.etag,
            last_checked_at=_utc_now_iso(),
            last_tag=latest_tag,
        )
        non_drafts_sorted = sorted(non_drafts, key=lambda rel: (rel.effective_time, rel.id))
        self.state_store.record_seen(
            repo_state,
            [rel.id for rel in non_drafts_sorted],
            last_tag=latest_tag,
        )
        state.repos[repo_config.repo] = repo_state
        self.state_store.save(state)

        logger.info(
            "Initialized baseline for %s (latest_eligible=%s, tracked=%d).",
            repo_config.repo,
            latest_tag or "none",
            len(repo_state.seen_release_ids),
        )
        return RepoCheckReport(
            repo=repo_config.repo,
            status="initialized",
            latest_eligible_tag=latest_tag,
        )

    def _check_repo(
        self,
        repo_config: RepoConfig,
        state: Any,
        *,
        dry_run: bool,
        deferred_queue: list[DeferredSummary],
    ) -> RepoCheckReport:
        if repo_config.repo not in state.repos:
            if dry_run:
                logger.info(
                    "[dry-run] Repository %s has no baseline state yet; skipping baseline write.",
                    repo_config.repo,
                )
                return RepoCheckReport(repo=repo_config.repo, status="initialized")
            return self._initialize_repo(repo_config, state)

        repo_state: RepoState = state.repos[repo_config.repo]
        try:
            result = self.github_client.fetch_releases(
                repo_config.repo,
                etag=repo_state.etag,
            )
        except GitHubRateLimitError as exc:
            logger.warning("Rate limited while checking %s: %s", repo_config.repo, exc)
            return RepoCheckReport(repo=repo_config.repo, status="error", error=str(exc))
        except GitHubAPIError as exc:
            logger.error("GitHub error while checking %s: %s", repo_config.repo, exc)
            return RepoCheckReport(repo=repo_config.repo, status="error", error=str(exc))

        if result.not_modified:
            logger.debug(
                "%s: 304 Not Modified (rate_limit_remaining=%s).",
                repo_config.repo,
                result.rate_limit_remaining,
            )
            return RepoCheckReport(
                repo=repo_config.repo,
                status="not_modified",
                latest_eligible_tag=repo_state.last_tag,
            )

        new_releases = select_new_releases(
            result.releases,
            repo_config,
            repo_state.seen_release_ids,
        )

        if not new_releases:
            if not dry_run and result.etag != repo_state.etag:
                repo_state.etag = result.etag
                repo_state.last_checked_at = _utc_now_iso()
                self.state_store.save(state)
            logger.debug("%s: 200 OK but no new eligible releases.", repo_config.repo)
            return RepoCheckReport(
                repo=repo_config.repo,
                status="up_to_date",
                latest_eligible_tag=repo_state.last_tag,
            )

        if not dry_run and self.feishu_client is None:
            msg = "FEISHU_WEBHOOK_URL is not configured; cannot deliver notifications."
            logger.error("%s: %s", repo_config.repo, msg)
            return RepoCheckReport(repo=repo_config.repo, status="error", error=msg)

        notified_tags: list[str] = []
        dry_run_cards: list[dict[str, Any]] = []
        prev_tag = repo_state.last_tag

        for idx, release in enumerate(new_releases):
            original_card = build_release_card(
                repo_config,
                release,
                card_config=self.config.card,
                timezone_name=self.config.timezone,
                prev_tag=prev_tag,
            )

            if dry_run:
                logger.info(
                    "[dry-run] Would notify %s %s (prerelease=%s).",
                    repo_config.repo,
                    release.tag_name,
                    release.prerelease,
                )
                notified_tags.append(release.tag_name)
                dry_run_cards.append(original_card)
                deferred = self._build_ai_summary_and_report(
                    repo_config, release, prev_tag=prev_tag, dry_run=True
                )
                if deferred is not None:
                    dry_run_cards.append(deferred.card)
                prev_tag = release.tag_name
                continue

            # Step 1: Send the original release card immediately so alerts are never delayed.
            try:
                assert self.feishu_client is not None
                self.feishu_client.send_card(original_card)
            except FeishuWebhookError as exc:
                logger.error(
                    "Failed to send Feishu notification for %s %s: %s "
                    "(will retry on next cycle without advancing ETag).",
                    repo_config.repo,
                    release.tag_name,
                    exc,
                )
                return RepoCheckReport(
                    repo=repo_config.repo,
                    status="error",
                    notified_tags=notified_tags,
                    latest_eligible_tag=repo_state.last_tag,
                    error=str(exc),
                )

            # Persist immediately after original card succeeds to avoid duplicate alerts.
            self.state_store.record_seen(
                repo_state,
                [release.id],
                last_tag=release.tag_name,
            )
            repo_state.last_checked_at = _utc_now_iso()
            self.state_store.save(state)

            logger.info(
                "Notified Feishu (original card) for %s %s (id=%d, prerelease=%s).",
                repo_config.repo,
                release.tag_name,
                release.id,
                release.prerelease,
            )

            # Step 2: Generate AI summary + Markdown report; defer or send Card 2 (fail-open).
            deferred = self._build_ai_summary_and_report(
                repo_config, release, prev_tag=prev_tag, dry_run=False
            )
            if deferred is not None:
                if self.defer_summary_file is not None:
                    deferred_queue.append(deferred)
                else:
                    if self._notification_gap_seconds > 0:
                        self._sleep(self._notification_gap_seconds)
                    try:
                        self.feishu_client.send_card(deferred.card)
                        logger.info(
                            "Notified Feishu (AI summary card) for %s %s (model=%s).",
                            repo_config.repo,
                            release.tag_name,
                            self.config.llm.model,
                        )
                    except FeishuWebhookError as exc:
                        logger.error(
                            "Failed to send AI summary card for %s %s "
                            "(original card already sent): %s",
                            repo_config.repo,
                            release.tag_name,
                            exc,
                        )

            notified_tags.append(release.tag_name)
            prev_tag = release.tag_name

            if idx + 1 < len(new_releases) and self._notification_gap_seconds > 0:
                self._sleep(self._notification_gap_seconds)

        # Advance ETag only after every new release in this batch succeeded.
        if not dry_run:
            repo_state.etag = result.etag
            repo_state.last_checked_at = _utc_now_iso()
            self.state_store.save(state)

        return RepoCheckReport(
            repo=repo_config.repo,
            status="notified",
            notified_tags=notified_tags,
            latest_eligible_tag=prev_tag,
            dry_run_cards=dry_run_cards,
        )
