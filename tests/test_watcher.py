"""End-to-end orchestration tests for ReleaseWatcher."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from infer_release_watcher.feishu_client import FeishuClient
from infer_release_watcher.github_client import GitHubClient
from infer_release_watcher.models import AppConfig, CardConfig, LLMConfig, RepoConfig
from infer_release_watcher.state import StateStore
from infer_release_watcher.summarizer import ReleaseSummarizer
from infer_release_watcher.watcher import ReleaseWatcher


def _release_json(
    release_id: int,
    tag: str,
    *,
    prerelease: bool = False,
    published_at: str = "2026-12-10T10:00:00Z",
) -> dict[str, Any]:
    return {
        "id": release_id,
        "tag_name": tag,
        "name": tag,
        "html_url": f"https://github.com/org/repo/releases/tag/{tag}",
        "body": f"Notes for {tag}",
        "draft": False,
        "prerelease": prerelease,
        "published_at": published_at,
        "created_at": published_at,
        "author": {"login": "ci"},
    }


def _make_config(tmp_path: Path, repos: tuple[RepoConfig, ...]) -> AppConfig:
    return AppConfig(
        poll_interval_seconds=60,
        request_timeout_seconds=10.0,
        timezone="Asia/Shanghai",
        state_file=tmp_path / "state.json",
        card=CardConfig(),
        repos=repos,
        feishu_webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/test",
    )


def test_cold_start_then_new_release_and_304(tmp_path: Path) -> None:
    gh_state = {
        "etag": 'W/"v1"',
        "releases": [_release_json(1, "v0.8.4")],
    }
    sent_cards: list[dict[str, Any]] = []

    def gh_handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("if-none-match") == gh_state["etag"]:
            return httpx.Response(304, headers={"ETag": gh_state["etag"]})
        return httpx.Response(
            200,
            json=gh_state["releases"],
            headers={"ETag": gh_state["etag"]},
        )

    def feishu_handler(request: httpx.Request) -> httpx.Response:
        import json

        sent_cards.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"code": 0, "msg": "success"})

    cfg = _make_config(
        tmp_path,
        (RepoConfig(repo="vllm-project/vllm", display_name="vLLM", include_prerelease=True),),
    )
    watcher = ReleaseWatcher(
        cfg,
        GitHubClient(client=httpx.Client(transport=httpx.MockTransport(gh_handler))),
        FeishuClient(
            "https://open.feishu.cn/open-apis/bot/v2/hook/test",
            client=httpx.Client(transport=httpx.MockTransport(feishu_handler)),
        ),
        StateStore(cfg.state_file),
        notification_gap_seconds=0.0,
    )

    # 1. Cold start initializes baseline without spamming Feishu
    r1 = watcher.check_once()
    assert r1[0].status == "initialized"
    assert r1[0].latest_eligible_tag == "v0.8.4"
    assert sent_cards == []

    # 2. Second poll hits 304 Not Modified
    r2 = watcher.check_once()
    assert r2[0].status == "not_modified"
    assert sent_cards == []

    # 3. Two new releases published; delivered oldest-first
    gh_state["etag"] = 'W/"v2"'
    gh_state["releases"] = [
        _release_json(3, "v0.8.6", published_at="2026-12-10T12:00:00Z"),
        _release_json(2, "v0.8.5", published_at="2026-12-10T11:00:00Z"),
        _release_json(1, "v0.8.4", published_at="2026-12-10T10:00:00Z"),
    ]
    r3 = watcher.check_once()
    assert r3[0].status == "notified"
    assert r3[0].notified_tags == ["v0.8.5", "v0.8.6"]
    assert len(sent_cards) == 2
    assert "v0.8.5" in sent_cards[0]["card"]["header"]["title"]["content"]
    assert "v0.8.6" in sent_cards[1]["card"]["header"]["title"]["content"]

    # 4. Subsequent poll hits 304 Not Modified with updated ETag
    r4 = watcher.check_once()
    assert r4[0].status == "not_modified"
    assert len(sent_cards) == 2


def test_feishu_failure_does_not_mark_seen_or_advance_etag(tmp_path: Path) -> None:
    gh_state = {
        "etag": 'W/"v1"',
        "releases": [_release_json(1, "v1.7.0")],
    }
    feishu_should_fail = {"value": True}
    sent_count = {"value": 0}

    def gh_handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("if-none-match") == gh_state["etag"]:
            return httpx.Response(304, headers={"ETag": gh_state["etag"]})
        return httpx.Response(
            200,
            json=gh_state["releases"],
            headers={"ETag": gh_state["etag"]},
        )

    def feishu_handler(_request: httpx.Request) -> httpx.Response:
        if feishu_should_fail["value"]:
            return httpx.Response(200, json={"code": 19021, "msg": "temporary error"})
        sent_count["value"] += 1
        return httpx.Response(200, json={"code": 0, "msg": "success"})

    cfg = _make_config(
        tmp_path,
        (
            RepoConfig(
                repo="ai-dynamo/dynamo",
                display_name="NVIDIA Dynamo",
                include_prerelease=False,
            ),
        ),
    )
    store = StateStore(cfg.state_file)
    watcher = ReleaseWatcher(
        cfg,
        GitHubClient(client=httpx.Client(transport=httpx.MockTransport(gh_handler))),
        FeishuClient(
            "https://open.feishu.cn/open-apis/bot/v2/hook/test",
            client=httpx.Client(transport=httpx.MockTransport(feishu_handler)),
            max_retries=1,
        ),
        store,
        notification_gap_seconds=0.0,
    )

    watcher.check_once()  # initialize baseline

    # Publish a prerelease (should be filtered out) AND an official release
    gh_state["etag"] = 'W/"v2"'
    gh_state["releases"] = [
        _release_json(3, "v1.8.0-dev.1", prerelease=True, published_at="2026-12-10T12:00:00Z"),
        _release_json(2, "v1.7.1", prerelease=False, published_at="2026-12-10T11:00:00Z"),
        _release_json(1, "v1.7.0", prerelease=False, published_at="2026-12-10T10:00:00Z"),
    ]

    # First attempt fails at Feishu -> ETag remains W/"v1" and release 2 is NOT marked seen
    res_fail = watcher.check_once()
    assert res_fail[0].status == "error"
    saved = store.load().repos["ai-dynamo/dynamo"]
    assert saved.etag == 'W/"v1"'
    assert 2 not in saved.seen_release_ids

    # Feishu recovers -> next cycle retries and delivers ONLY v1.7.1
    # (skipping prerelease v1.8.0-dev.1).
    feishu_should_fail["value"] = False
    res_ok = watcher.check_once()
    assert res_ok[0].status == "notified"
    assert res_ok[0].notified_tags == ["v1.7.1"]
    assert sent_count["value"] == 1
    saved_after = store.load().repos["ai-dynamo/dynamo"]
    assert saved_after.etag == 'W/"v2"'
    assert 2 in saved_after.seen_release_ids


def test_single_repo_error_does_not_block_other_repos(tmp_path: Path) -> None:
    def gh_handler(request: httpx.Request) -> httpx.Response:
        if "vllm-project/vllm" in str(request.url):
            return httpx.Response(500, text="boom")
        return httpx.Response(
            200,
            json=[_release_json(10, "v0.5.0")],
            headers={"ETag": 'W/"sg1"'},
        )

    cfg = _make_config(
        tmp_path,
        (
            RepoConfig(repo="vllm-project/vllm", display_name="vLLM"),
            RepoConfig(repo="sgl-project/sglang", display_name="SGLang"),
        ),
    )
    watcher = ReleaseWatcher(
        cfg,
        GitHubClient(
            client=httpx.Client(transport=httpx.MockTransport(gh_handler)),
            max_retries=1,
        ),
        None,
        StateStore(cfg.state_file),
    )
    reports = watcher.init_baseline()
    assert reports[0].status == "error"
    assert reports[1].status == "initialized"
    assert reports[1].latest_eligible_tag == "v0.5.0"


def test_two_card_delivery_with_ai_summary_and_compare_enrichment(tmp_path: Path) -> None:
    import json

    gh_state = {
        "etag": 'W/"v1"',
        "releases": [_release_json(1, "v0.34.0")],
    }
    sent_cards: list[dict[str, Any]] = []
    compare_called = {"value": False}

    def gh_handler(request: httpx.Request) -> httpx.Response:
        if "/compare/" in str(request.url):
            compare_called["value"] = True
            return httpx.Response(
                200,
                json={
                    "total_commits": 3,
                    "files": [{"filename": "vllm/v1/engine.py"}],
                    "commits": [{"commit": {"message": "perf: speed up decode"}}],
                },
            )
        if request.headers.get("if-none-match") == gh_state["etag"]:
            return httpx.Response(304, headers={"ETag": gh_state["etag"]})
        return httpx.Response(
            200,
            json=gh_state["releases"],
            headers={"ETag": gh_state["etag"]},
        )

    def feishu_handler(request: httpx.Request) -> httpx.Response:
        sent_cards.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"code": 0, "msg": "success"})

    def llm_handler(_request: httpx.Request) -> httpx.Response:
        summary_json = {
            "tldr": "解码速度优化与 V1 引擎改进。",
            "upgrade_advice": "按需升级",
            "upgrade_reason": "无破坏性变更。",
            "optimizations": [{"area": "引擎", "detail": "加速 decode 路径。"}],
            "new_features": [],
            "breaking_changes": [],
            "notable_fixes": [],
        }
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps(summary_json, ensure_ascii=False)}]}}
                ]
            },
        )

    llm_cfg = LLMConfig(
        enabled=True,
        api_key="test-key",
        model="gemini-helium",
        thinking_level="high",
        compare_enrich_threshold_chars=400,
    )
    cfg = AppConfig(
        poll_interval_seconds=60,
        request_timeout_seconds=10.0,
        timezone="Asia/Shanghai",
        state_file=tmp_path / "state.json",
        card=CardConfig(),
        repos=(RepoConfig(repo="vllm-project/vllm", display_name="vLLM"),),
        llm=llm_cfg,
        feishu_webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/test",
    )
    watcher = ReleaseWatcher(
        cfg,
        GitHubClient(client=httpx.Client(transport=httpx.MockTransport(gh_handler))),
        FeishuClient(
            "https://open.feishu.cn/open-apis/bot/v2/hook/test",
            client=httpx.Client(transport=httpx.MockTransport(feishu_handler)),
        ),
        StateStore(cfg.state_file),
        summarizer=ReleaseSummarizer(
            llm_cfg,
            client=httpx.Client(transport=httpx.MockTransport(llm_handler)),
        ),
        notification_gap_seconds=0.0,
    )

    watcher.check_once()  # cold-start baseline

    # Publish a release with a very short body -> should trigger compare enrichment + 2 cards
    gh_state["etag"] = 'W/"v2"'
    gh_state["releases"] = [
        _release_json(2, "v0.35.0", published_at="2026-12-10T12:00:00Z"),
        _release_json(1, "v0.34.0", published_at="2026-12-10T10:00:00Z"),
    ]
    reports = watcher.check_once()
    assert reports[0].status == "notified"
    assert compare_called["value"] is True
    assert len(sent_cards) == 2
    assert "🚀 新版本发布" in sent_cards[0]["card"]["header"]["title"]["content"]
    assert "🤖 AI 深度解读" in sent_cards[1]["card"]["header"]["title"]["content"]


def test_ai_summary_failure_still_delivers_original_card(tmp_path: Path) -> None:
    import json

    gh_state = {
        "etag": 'W/"v1"',
        "releases": [_release_json(1, "v0.34.0")],
    }
    sent_cards: list[dict[str, Any]] = []

    def gh_handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("if-none-match") == gh_state["etag"]:
            return httpx.Response(304, headers={"ETag": gh_state["etag"]})
        return httpx.Response(
            200,
            json=gh_state["releases"],
            headers={"ETag": gh_state["etag"]},
        )

    def feishu_handler(request: httpx.Request) -> httpx.Response:
        sent_cards.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"code": 0, "msg": "success"})

    llm_cfg = LLMConfig(enabled=True, api_key="bad-key", model="gemini-helium")
    cfg = AppConfig(
        poll_interval_seconds=60,
        request_timeout_seconds=10.0,
        timezone="Asia/Shanghai",
        state_file=tmp_path / "state.json",
        card=CardConfig(),
        repos=(RepoConfig(repo="vllm-project/vllm", display_name="vLLM"),),
        llm=llm_cfg,
        feishu_webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/test",
    )
    store = StateStore(cfg.state_file)
    watcher = ReleaseWatcher(
        cfg,
        GitHubClient(client=httpx.Client(transport=httpx.MockTransport(gh_handler))),
        FeishuClient(
            "https://open.feishu.cn/open-apis/bot/v2/hook/test",
            client=httpx.Client(transport=httpx.MockTransport(feishu_handler)),
        ),
        store,
        summarizer=ReleaseSummarizer(
            llm_cfg,
            max_retries=1,
            client=httpx.Client(
                transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="down"))
            ),
        ),
        notification_gap_seconds=0.0,
    )

    watcher.check_once()
    gh_state["etag"] = 'W/"v2"'
    gh_state["releases"] = [
        _release_json(2, "v0.35.0", published_at="2026-12-10T12:00:00Z"),
        _release_json(1, "v0.34.0", published_at="2026-12-10T10:00:00Z"),
    ]
    reports = watcher.check_once()
    assert reports[0].status == "notified"
    assert len(sent_cards) == 1
    assert "🚀 新版本发布" in sent_cards[0]["card"]["header"]["title"]["content"]
    assert 2 in store.load().repos["vllm-project/vllm"].seen_release_ids
