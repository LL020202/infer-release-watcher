"""Tests for release filtering and ordering."""

from __future__ import annotations

from datetime import datetime, timezone

from infer_release_watcher.filter import (
    select_latest_eligible_release,
    select_new_releases,
    should_notify_release,
)
from infer_release_watcher.models import Release, RepoConfig


def _make_release(
    release_id: int,
    tag: str,
    *,
    draft: bool = False,
    prerelease: bool = False,
    hour: int = 10,
) -> Release:
    return Release(
        id=release_id,
        tag_name=tag,
        name=tag,
        html_url=f"https://github.com/org/repo/releases/tag/{tag}",
        body="notes",
        draft=draft,
        prerelease=prerelease,
        published_at=datetime(2026, 12, 10, hour, 0, 0, tzinfo=timezone.utc),
        created_at=datetime(2026, 12, 10, hour, 0, 0, tzinfo=timezone.utc),
        author="bot",
    )


def test_filter_strictly_uses_github_prerelease_and_draft_flags() -> None:
    dynamo_cfg = RepoConfig(
        repo="ai-dynamo/dynamo",
        display_name="Dynamo",
        include_prerelease=False,
    )
    vllm_cfg = RepoConfig(
        repo="vllm-project/vllm",
        display_name="vLLM",
        include_prerelease=True,
    )

    # RC tag marked as official (prerelease=False) must NOT be filtered even when
    # include_prerelease=False.
    rc_as_official = _make_release(1, "v0.33.0rc3", prerelease=False)
    dev_prerelease = _make_release(2, "v1.8.0-qwen4-35B-dev.1", prerelease=True)
    draft_release = _make_release(3, "v1.8.0", draft=True, prerelease=False)

    assert should_notify_release(rc_as_official, dynamo_cfg) is True
    assert should_notify_release(dev_prerelease, dynamo_cfg) is False
    assert should_notify_release(draft_release, dynamo_cfg) is False

    assert should_notify_release(rc_as_official, vllm_cfg) is True
    assert should_notify_release(dev_prerelease, vllm_cfg) is True
    assert should_notify_release(draft_release, vllm_cfg) is False


def test_select_new_releases_orders_oldest_first_and_skips_seen() -> None:
    cfg = RepoConfig(repo="vllm-project/vllm", display_name="vLLM", include_prerelease=True)
    releases = [
        _make_release(30, "v0.9.2", hour=14),
        _make_release(10, "v0.9.0", hour=10),
        _make_release(20, "v0.9.1", hour=12),
        _make_release(40, "v0.9.3", draft=True, hour=15),
    ]

    selected = select_new_releases(releases, cfg, seen_ids={10})
    assert [r.tag_name for r in selected] == ["v0.9.1", "v0.9.2"]


def test_select_latest_eligible_orders_newest_first() -> None:
    cfg = RepoConfig(
        repo="ai-dynamo/dynamo",
        display_name="Dynamo",
        include_prerelease=False,
    )
    releases = [
        _make_release(1, "v1.7.0", hour=10),
        _make_release(2, "v1.8.0-dev.1", prerelease=True, hour=14),
        _make_release(3, "v1.7.1", hour=12),
    ]

    latest = select_latest_eligible_release(releases, cfg)
    assert [r.tag_name for r in latest] == ["v1.7.1", "v1.7.0"]
