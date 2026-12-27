"""Command-line interface for infer-release-watcher."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

from .config import REPO_PATTERN, ConfigError, load_config
from .feishu_client import FeishuClient
from .github_client import GitHubClient
from .models import AppConfig, RepoConfig
from .report_generator import ReportGenerator
from .state import StateStore
from .summarizer import ReleaseSummarizer
from .watcher import ReleaseWatcher, send_deferred_summaries

logger = logging.getLogger(__name__)


def _configure_logging(level_override: str | None = None) -> None:
    level_name = (level_override or os.environ.get("LOG_LEVEL") or "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    # Keep httpx transport logs quiet unless DEBUG is explicitly requested.
    if level > logging.DEBUG:
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="infer-watcher",
        description="Monitor GitHub repository releases and send Feishu interactive cards.",
    )
    parser.add_argument(
        "-c",
        "--config",
        default="config.yaml",
        help="Path to YAML configuration file (default: config.yaml).",
    )
    parser.add_argument(
        "--state-file",
        default=None,
        help="Override state.json file path from config.",
    )
    parser.add_argument(
        "--log-level",
        default=None,
        help="Override log level (DEBUG, INFO, WARNING, ERROR).",
    )

    subparsers = parser.add_subparsers(dest="command")

    # run
    run_parser = subparsers.add_parser(
        "run",
        help="Run the release watcher (daemon loop by default, or single pass with --once).",
    )
    run_parser.add_argument(
        "--once",
        action="store_true",
        help="Check all repositories once and exit.",
    )
    run_parser.add_argument(
        "--interval",
        type=int,
        default=None,
        help="Override polling interval in seconds for daemon mode.",
    )
    run_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch releases and print Feishu card JSON without sending or mutating state.",
    )
    run_parser.add_argument(
        "--no-llm",
        action="store_true",
        help="Disable AI summary card for this run regardless of LLM_SUMMARY_ENABLED.",
    )
    run_parser.add_argument(
        "--defer-summary-file",
        default=None,
        help="Write AI summary card(s) to this JSON file instead of sending immediately.",
    )

    # init
    init_parser = subparsers.add_parser(
        "init",
        help="Initialize state baseline for all configured repositories without notifying.",
    )
    init_parser.add_argument(
        "--force",
        action="store_true",
        help="Re-initialize repositories that already exist in state.json.",
    )

    # test-notify
    test_parser = subparsers.add_parser(
        "test-notify",
        help="Send (or preview with --dry-run) Feishu card(s) for the latest release.",
    )
    test_group = test_parser.add_mutually_exclusive_group(required=True)
    test_group.add_argument(
        "--repo",
        help="Repository to test (owner/repo or configured display_name).",
    )
    test_group.add_argument(
        "--all",
        action="store_true",
        help="Test all configured repositories.",
    )
    test_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print generated Feishu webhook JSON payload(s) without sending.",
    )
    test_parser.add_argument(
        "--no-llm",
        action="store_true",
        help="Skip AI summary card for this test run.",
    )
    test_parser.add_argument(
        "--defer-summary-file",
        default=None,
        help="Write AI summary card(s) to this JSON file instead of sending immediately.",
    )

    # send-deferred
    deferred_parser = subparsers.add_parser(
        "send-deferred",
        help="Deliver deferred AI summary cards after docs/ is pushed and Pages is ready.",
    )
    deferred_parser.add_argument(
        "--file",
        required=True,
        help="Path to the pending summaries JSON file produced by --defer-summary-file.",
    )
    deferred_parser.add_argument(
        "--wait-pages-seconds",
        type=float,
        default=60.0,
        help="Max seconds to wait for each GitHub Pages .md probe URL (default: 60, 0 to skip).",
    )

    return parser


def _resolve_repo_config(config: AppConfig, target: str) -> RepoConfig:
    lowered = target.strip().lower()
    for repo_cfg in config.repos:
        if (
            repo_cfg.repo.lower() == lowered
            or repo_cfg.display_name.lower() == lowered
            or repo_cfg.effective_slug == lowered
        ):
            return repo_cfg

    if REPO_PATTERN.match(target.strip()):
        return RepoConfig(repo=target.strip(), display_name=target.strip())

    raise ConfigError(
        f"Repository '{target}' not found in config and is not a valid 'owner/repo' identifier."
    )


def _create_watcher(
    config: AppConfig,
    *,
    require_feishu: bool,
    enable_llm: bool = True,
    defer_summary_file: Path | None = None,
) -> tuple[ReleaseWatcher, GitHubClient, FeishuClient | None, ReleaseSummarizer | None]:
    if require_feishu and not config.feishu_webhook_url:
        raise ConfigError(
            "FEISHU_WEBHOOK_URL environment variable is required. "
            "Set it in .env or export it in your shell (or pass --dry-run to preview locally)."
        )

    github_client = GitHubClient(
        token=config.github_token,
        timeout=config.request_timeout_seconds,
    )
    feishu_client: FeishuClient | None = None
    if config.feishu_webhook_url:
        feishu_client = FeishuClient(
            webhook_url=config.feishu_webhook_url,
            secret=config.feishu_webhook_secret,
            timeout=config.request_timeout_seconds,
        )

    summarizer: ReleaseSummarizer | None = None
    if enable_llm and config.llm.enabled:
        if not config.llm.api_key:
            logger.warning(
                "LLM_SUMMARY_ENABLED is true, but LLM_API_KEY is empty; "
                "only original release cards will be sent until LLM_API_KEY is configured."
            )
        else:
            summarizer = ReleaseSummarizer(config.llm)

    report_generator: ReportGenerator | None = None
    if config.report.enabled:
        report_generator = ReportGenerator(
            config.report,
            config.repos,
            timezone_name=config.timezone,
        )

    state_store = StateStore(config.state_file)
    watcher = ReleaseWatcher(
        config,
        github_client,
        feishu_client,
        state_store,
        summarizer=summarizer,
        report_generator=report_generator,
        defer_summary_file=defer_summary_file,
    )
    return watcher, github_client, feishu_client, summarizer


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    command = args.command or "run"

    _configure_logging(args.log_level)

    try:
        config = load_config(
            Path(args.config),
            state_file_override=args.state_file,
            poll_interval_override=getattr(args, "interval", None),
        )
    except ConfigError as exc:
        logger.error("Configuration error: %s", exc)
        return 2

    if command == "send-deferred":
        if not config.feishu_webhook_url:
            logger.error("FEISHU_WEBHOOK_URL environment variable is required.")
            return 2
        feishu = FeishuClient(
            webhook_url=config.feishu_webhook_url,
            secret=config.feishu_webhook_secret,
            timeout=config.request_timeout_seconds,
        )
        try:
            pending_path = Path(args.file)
            sent = send_deferred_summaries(
                pending_path,
                feishu,
                wait_pages_seconds=args.wait_pages_seconds,
            )
            print(f"[SENT] {sent} deferred AI summary card(s).")
            return 0
        finally:
            feishu.close()

    if command == "init":
        watcher, gh, fs, llm = _create_watcher(
            config, require_feishu=False, enable_llm=False
        )
        try:
            reports = watcher.init_baseline(force=args.force)
            for report in reports:
                if report.status == "error":
                    print(f"[ERROR] {report.repo}: {report.error}")
                else:
                    print(
                        f"[{report.status.upper()}] {report.repo} -> "
                        f"latest eligible: {report.latest_eligible_tag or 'none'}"
                    )
            return 1 if any(r.status == "error" for r in reports) else 0
        finally:
            gh.close()
            if fs:
                fs.close()
            if llm:
                llm.close()

    defer_path = (
        Path(args.defer_summary_file)
        if getattr(args, "defer_summary_file", None)
        else None
    )

    if command == "test-notify":
        try:
            targets = (
                list(config.repos)
                if args.all
                else [_resolve_repo_config(config, args.repo)]
            )
            watcher, gh, fs, llm = _create_watcher(
                config,
                require_feishu=not args.dry_run,
                enable_llm=not args.no_llm,
                defer_summary_file=defer_path,
            )
        except ConfigError as exc:
            logger.error("%s", exc)
            return 2

        exit_code = 0
        try:
            for repo_cfg in targets:
                try:
                    release, cards = watcher.test_notify(repo_cfg, dry_run=args.dry_run)
                except Exception as exc:
                    logger.error("test-notify failed for %s: %s", repo_cfg.repo, exc)
                    exit_code = 1
                    continue

                if args.dry_run:
                    for idx, card in enumerate(cards, start=1):
                        label = "original" if idx == 1 else "ai-summary"
                        payload = {"msg_type": "interactive", "card": card}
                        print(f"=== {repo_cfg.repo} ({release.tag_name}) [{label}] ===")
                        print(json.dumps(payload, indent=2, ensure_ascii=False))
                else:
                    if defer_path is not None and len(cards) > 1:
                        card_desc = "original sent; AI summary deferred"
                    elif len(cards) > 1:
                        card_desc = "2 cards: original + AI summary"
                    else:
                        card_desc = "1 card: original"
                    print(
                        f"[SENT] {repo_cfg.repo} {release.tag_name} "
                        f"(prerelease={release.prerelease}, {card_desc})"
                    )
            return exit_code
        finally:
            gh.close()
            if fs:
                fs.close()
            if llm:
                llm.close()

    # Default: run
    dry_run = bool(getattr(args, "dry_run", False))
    once = bool(getattr(args, "once", False))
    no_llm = bool(getattr(args, "no_llm", False))
    try:
        watcher, gh, fs, llm = _create_watcher(
            config,
            require_feishu=not dry_run,
            enable_llm=not no_llm,
            defer_summary_file=defer_path,
        )
    except ConfigError as exc:
        logger.error("%s", exc)
        return 2

    try:
        if once:
            reports = watcher.check_once(dry_run=dry_run)
            for report in reports:
                if dry_run and report.dry_run_cards:
                    for card in report.dry_run_cards:
                        print(
                            json.dumps(
                                {"msg_type": "interactive", "card": card},
                                indent=2,
                                ensure_ascii=False,
                            )
                        )
                logger.info(
                    "Repo %s: status=%s notified=%s",
                    report.repo,
                    report.status,
                    report.notified_tags or "[]",
                )
            return 1 if any(r.status == "error" for r in reports) else 0

        stop_event = threading.Event()

        def _handle_signal(signum: int, _frame: object) -> None:
            logger.info("Received signal %s; shutting down...", signum)
            stop_event.set()

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)

        watcher.run_forever(stop_event=stop_event, dry_run=dry_run)
        return 0
    finally:
        gh.close()
        if fs:
            fs.close()
        if llm:
            llm.close()


if __name__ == "__main__":
    sys.exit(main())
