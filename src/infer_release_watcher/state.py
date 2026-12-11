"""Atomic JSON state persistence for seen releases and ETags."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path

from .models import RepoState, WatcherState

DEFAULT_MAX_SEEN_IDS = 200


class StateError(RuntimeError):
    """Raised when the state file cannot be read or parsed."""


class StateStore:
    """Manages loading and atomically saving watcher state to a JSON file."""

    def __init__(self, path: Path | str, *, max_seen_ids: int = DEFAULT_MAX_SEEN_IDS) -> None:
        self.path = Path(path)
        self.max_seen_ids = max_seen_ids

    def load(self) -> WatcherState:
        """Load watcher state from disk, or return an empty state if absent."""
        if not self.path.exists():
            return WatcherState()

        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StateError(f"Failed to load state file {self.path}: {exc}") from exc

        if not isinstance(raw, dict):
            raise StateError(f"State file {self.path} must contain a JSON object.")

        version = raw.get("version", 1)
        repos_raw = raw.get("repos", {})
        if not isinstance(repos_raw, dict):
            raise StateError(f"State file {self.path} has invalid 'repos' field.")

        repos: dict[str, RepoState] = {}
        for repo_name, entry in repos_raw.items():
            if not isinstance(entry, dict):
                continue
            raw_ids = entry.get("seen_release_ids", [])
            seen_ids = [int(item) for item in raw_ids if isinstance(item, int)]
            repos[str(repo_name)] = RepoState(
                etag=entry.get("etag") if isinstance(entry.get("etag"), str) else None,
                last_checked_at=(
                    entry.get("last_checked_at")
                    if isinstance(entry.get("last_checked_at"), str)
                    else None
                ),
                last_tag=entry.get("last_tag") if isinstance(entry.get("last_tag"), str) else None,
                seen_release_ids=seen_ids[-self.max_seen_ids :],
            )

        return WatcherState(version=int(version), repos=repos)

    def save(self, state: WatcherState) -> None:
        """Atomically persist watcher state to disk."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": state.version,
            "repos": {
                repo_name: {
                    "etag": repo_state.etag,
                    "last_checked_at": repo_state.last_checked_at,
                    "last_tag": repo_state.last_tag,
                    "seen_release_ids": repo_state.seen_release_ids[-self.max_seen_ids :],
                }
                for repo_name, repo_state in sorted(state.repos.items())
            },
        }
        serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.",
            suffix=".tmp",
            dir=str(self.path.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.path)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise

    def record_seen(
        self,
        repo_state: RepoState,
        release_ids: Iterable[int],
        *,
        last_tag: str | None = None,
    ) -> None:
        """Append release IDs to repo_state without duplicates, keeping bounded history."""
        existing = set(repo_state.seen_release_ids)
        for release_id in release_ids:
            if release_id not in existing:
                repo_state.seen_release_ids.append(release_id)
                existing.add(release_id)
        if len(repo_state.seen_release_ids) > self.max_seen_ids:
            repo_state.seen_release_ids = repo_state.seen_release_ids[-self.max_seen_ids :]
        if last_tag is not None:
            repo_state.last_tag = last_tag
