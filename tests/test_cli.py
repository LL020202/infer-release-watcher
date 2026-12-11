"""Tests for CLI commands (init, run --once, test-notify)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from infer_release_watcher import cli
from infer_release_watcher.github_client import FetchResult
from infer_release_watcher.models import Release


def _sample_releases() -> list[Release]:
    return [
        Release(
            id=200,
            tag_name="v0.9.0",
            name="v0.9.0",
            html_url="https://github.com/vllm-project/vllm/releases/tag/v0.9.0",
            body="## Highlights\n- Faster prefill",
            draft=False,
            prerelease=False,
            published_at=datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc),
            created_at=datetime(2026, 12, 10, 11, 50, 0, tzinfo=timezone.utc),
            author="vllm-bot",
        ),
        Release(
            id=199,
            tag_name="v0.8.9",
            name="v0.8.9",
            html_url="https://github.com/vllm-project/vllm/releases/tag/v0.8.9",
            body="Prev release",
            draft=False,
            prerelease=False,
            published_at=datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc),
            created_at=datetime(2026, 12, 9, 11, 50, 0, tzinfo=timezone.utc),
            author="vllm-bot",
        ),
    ]


def _write_test_config(tmp_path: Path) -> Path:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        f"""
state_file: "{tmp_path / 'state.json'}"
repos:
  - repo: "vllm-project/vllm"
    display_name: "vLLM"
    header_color: "blue"
    include_prerelease: true
""",
        encoding="utf-8",
    )
    return cfg


def test_cli_test_notify_dry_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = _write_test_config(tmp_path)
    monkeypatch.delenv("FEISHU_WEBHOOK_URL", raising=False)
    monkeypatch.setattr(
        cli.GitHubClient,
        "fetch_releases",
        lambda self, repo, etag=None: FetchResult(
            not_modified=False,
            releases=_sample_releases(),
            etag='W/"e1"',
        ),
    )

    code = cli.main(["-c", str(cfg), "test-notify", "--repo", "vLLM", "--dry-run"])
    assert code == 0
    out = capsys.readouterr().out
    json_part = out.split("\n", 1)[1]
    payload = json.loads(json_part)
    assert payload["msg_type"] == "interactive"
    assert "vLLM v0.9.0" in payload["card"]["header"]["title"]["content"]
    # Verify compare button links v0.8.9 -> v0.9.0
    action = next(el for el in payload["card"]["elements"] if el["tag"] == "action")
    assert "v0.8.9...v0.9.0" in action["actions"][1]["url"]


def test_cli_init_and_run_once_requires_webhook(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _write_test_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FEISHU_WEBHOOK_URL", raising=False)
    monkeypatch.setattr(
        cli.GitHubClient,
        "fetch_releases",
        lambda self, repo, etag=None: FetchResult(
            not_modified=False,
            releases=_sample_releases(),
            etag='W/"e1"',
        ),
    )

    assert cli.main(["-c", str(cfg), "init"]) == 0
    assert (tmp_path / "state.json").is_file()

    # Running without FEISHU_WEBHOOK_URL and without --dry-run returns exit code 2
    assert cli.main(["-c", str(cfg), "run", "--once"]) == 2
