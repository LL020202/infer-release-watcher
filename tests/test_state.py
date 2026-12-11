"""Tests for atomic JSON state persistence."""

from __future__ import annotations

from pathlib import Path

from infer_release_watcher.models import RepoState, WatcherState
from infer_release_watcher.state import StateStore


def test_state_roundtrip_and_id_bounding(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "nested" / "state.json", max_seen_ids=3)

    # Loading non-existent file returns empty state
    empty = store.load()
    assert empty.repos == {}

    repo_state = RepoState(etag='W/"abc"', last_checked_at="2026-12-10T00:00:00Z")
    store.record_seen(repo_state, [1, 2, 3, 2, 4], last_tag="v0.4.0")
    assert repo_state.seen_release_ids == [2, 3, 4]
    assert repo_state.last_tag == "v0.4.0"

    store.save(WatcherState(repos={"vllm-project/vllm": repo_state}))
    loaded = store.load()
    assert "vllm-project/vllm" in loaded.repos
    assert loaded.repos["vllm-project/vllm"].etag == 'W/"abc"'
    assert loaded.repos["vllm-project/vllm"].seen_release_ids == [2, 3, 4]
    assert loaded.repos["vllm-project/vllm"].last_tag == "v0.4.0"
