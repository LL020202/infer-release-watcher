"""Tests for GitHub Releases client with ETag and rate-limit handling."""

from __future__ import annotations

import httpx
import pytest

from infer_release_watcher.github_client import GitHubClient, GitHubRateLimitError


def test_fetch_releases_sends_etag_and_handles_304() -> None:
    seen_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(request.headers))
        return httpx.Response(
            304,
            headers={
                "ETag": 'W/"etag-123"',
                "X-RateLimit-Remaining": "4999",
            },
        )

    client = GitHubClient(
        token="ghp_demo",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    result = client.fetch_releases("vllm-project/vllm", etag='W/"etag-123"')

    assert result.not_modified is True
    assert result.releases == []
    assert result.etag == 'W/"etag-123"'
    assert result.rate_limit_remaining == 4999
    assert seen_headers.get("if-none-match") == 'W/"etag-123"'
    assert seen_headers.get("authorization") == "Bearer ghp_demo"


def test_fetch_releases_parses_200_response() -> None:
    payload = [
        {
            "id": 101,
            "tag_name": "v0.8.5",
            "name": "v0.8.5",
            "html_url": "https://github.com/vllm-project/vllm/releases/tag/v0.8.5",
            "body": "Release notes",
            "draft": False,
            "prerelease": False,
            "published_at": "2026-12-10T10:00:00Z",
            "created_at": "2026-12-10T09:50:00Z",
            "author": {"login": "release-bot"},
        }
    ]

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload, headers={"ETag": 'W/"etag-new"'})

    client = GitHubClient(client=httpx.Client(transport=httpx.MockTransport(handler)))
    result = client.fetch_releases("vllm-project/vllm")

    assert result.not_modified is False
    assert result.etag == 'W/"etag-new"'
    assert len(result.releases) == 1
    rel = result.releases[0]
    assert rel.id == 101
    assert rel.tag_name == "v0.8.5"
    assert rel.author == "release-bot"
    assert rel.published_at is not None


def test_fetch_releases_raises_rate_limit_error() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={"message": "API rate limit exceeded"},
            headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1765400000"},
        )

    client = GitHubClient(client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(GitHubRateLimitError) as exc_info:
        client.fetch_releases("vllm-project/vllm")
    assert exc_info.value.reset_at == 1765400000


def test_fetch_compare_context_summarizes_modules_and_commits() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "total_commits": 2,
                "files": [
                    {"filename": "vllm/v1/engine/core.py"},
                    {"filename": "vllm/v1/worker/gpu_runner.py"},
                    {"filename": "csrc/quantization/fp8.cu"},
                ],
                "commits": [
                    {"commit": {"message": "perf: fuse FP8 quantization kernel\n\nDetails"}},
                    {"commit": {"message": "fix: avoid KV cache leak on preemption"}},
                ],
            },
        )

    client = GitHubClient(client=httpx.Client(transport=httpx.MockTransport(handler)))
    ctx = client.fetch_compare_context("vllm-project/vllm", "v0.34.0", "v0.35.0")
    assert ctx is not None
    assert "total_commits=2" in ctx
    assert "vllm/v1 (2)" in ctx
    assert "perf: fuse FP8 quantization kernel" in ctx

    # Non-200 fails open cleanly
    err_client = GitHubClient(
        client=httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(404)))
    )
    assert err_client.fetch_compare_context("vllm-project/vllm", "v0.34.0", "v0.35.0") is None
