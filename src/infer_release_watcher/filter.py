"""Release filtering and chronological ordering."""

from __future__ import annotations

from collections.abc import Collection, Iterable

from .models import Release, RepoConfig


def should_notify_release(release: Release, repo_config: RepoConfig) -> bool:
    """Return True if the release matches the repository's notification policy.

    Drafts are always excluded. Pre-release filtering strictly follows GitHub's
    official `prerelease` boolean field.
    """
    if release.draft:
        return False
    return not (release.prerelease and not repo_config.include_prerelease)


def select_new_releases(
    releases: Iterable[Release],
    repo_config: RepoConfig,
    seen_ids: Collection[int],
) -> list[Release]:
    """Select unseen eligible releases ordered oldest-first for notification."""
    seen_set = set(seen_ids)
    eligible = [
        release
        for release in releases
        if release.id not in seen_set and should_notify_release(release, repo_config)
    ]
    eligible.sort(key=lambda rel: (rel.effective_time, rel.id))
    return eligible


def select_latest_eligible_release(
    releases: Iterable[Release],
    repo_config: RepoConfig,
) -> list[Release]:
    """Return eligible releases ordered newest-first."""
    eligible = [release for release in releases if should_notify_release(release, repo_config)]
    eligible.sort(key=lambda rel: (rel.effective_time, rel.id), reverse=True)
    return eligible
