"""Tests for LLM release summarizer (Gemini native & OpenAI-compatible)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx

from infer_release_watcher.models import LLMConfig, Release, RepoConfig
from infer_release_watcher.summarizer import (
    ReleaseSummarizer,
    parse_summary_json,
    resolve_api_format,
)


def _sample_repo() -> RepoConfig:
    return RepoConfig(
        repo="vllm-project/vllm",
        display_name="vLLM",
        domain_context="Focus on V1 engine, FlashInfer, FP8/FP4, and Blackwell support.",
    )


def _sample_release(body: str = "### Highlights\n- Faster FP8 decoding on Blackwell") -> Release:
    return Release(
        id=1001,
        tag_name="v0.35.0",
        name="v0.35.0",
        html_url="https://github.com/vllm-project/vllm/releases/tag/v0.35.0",
        body=body,
        draft=False,
        prerelease=False,
        published_at=datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc),
        created_at=datetime(2026, 12, 10, 11, 50, 0, tzinfo=timezone.utc),
        author="khluu",
    )


def _valid_summary_dict() -> dict[str, object]:
    return {
        "tldr": "vLLM v0.35.0 带来 Blackwell FP8 优化与多款旗舰模型，镜像升级至 Python 3.14。",
        "upgrade_advice": "建议重点关注",
        "upgrade_reason": "包含 CUDA 13.2 与 Python 3.14 镜像升级，建议评估依赖兼容后再升级。",
        "card_highlights": [
            "新增 DeepSeek-V4.1 与 Kimi K3.1 Pro 全链路推理支持",
            "默认 CUDA 升级至 13.2.1 并集成 FlashInfer 0.7.6",
            "官方 Docker 镜像默认切换至 Python 3.14",
        ],
        "perf_table": [
            {
                "platform": "CUDA / Blackwell",
                "optimization": "升级至 CUDA 13.2.1 与 FlashInfer 0.7.6.post1",
                "impact": "显著提升 FP8/FP4 解码吞吐与算子覆盖度",
            }
        ],
        "feature_table": [
            {
                "category": "新模型",
                "item": "Kimi K3.1 Pro",
                "highlight": "Blackwell 与 MI355X 支持 P/D 分离及 GQA DSpark",
            }
        ],
        "engine_details": [
            {
                "area": "镜像与依赖",
                "detail": "官方 CUDA/ROCm/XPU/CPU 镜像统一从 Python 3.12 升级至 3.14。",
            }
        ],
        "breaking_changes": [
            "官方 Docker 镜像默认 Python 版本从 3.12 升级至 3.14。"
        ],
        "upgrade_checklist": [
            "确认自定义依赖包支持 Python 3.14 与 CUDA 13.2。"
        ],
        "notable_fixes": [
            "修复大规模 EP 通信下的 KV Cache 释放竞态问题。"
        ],
    }


def test_resolve_api_format_auto_detection() -> None:
    assert resolve_api_format(
        LLMConfig(base_url="https://generativelanguage.googleapis.com/v1beta")
    ) == "gemini"
    assert resolve_api_format(
        LLMConfig(base_url="https://generativelanguage.googleapis.com/v1beta/openai")
    ) == "openai"
    assert resolve_api_format(
        LLMConfig(base_url="https://api.openai.com/v1")
    ) == "openai"
    assert resolve_api_format(
        LLMConfig(base_url="https://my-proxy.example.com/v1beta", api_format="gemini")
    ) == "gemini"


def test_gemini_native_request_and_thought_filtering() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["api_key"] = request.headers.get("x-goog-api-key")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {"text": "internal chain-of-thought reasoning...", "thought": True},
                                {"text": json.dumps(_valid_summary_dict(), ensure_ascii=False)},
                            ],
                        }
                    }
                ]
            },
        )

    cfg = LLMConfig(
        enabled=True,
        base_url="https://generativelanguage.googleapis.com/v1beta",
        model="gemini-helium",
        api_key="AIza-test-key",
        thinking_level="high",
    )
    summarizer = ReleaseSummarizer(
        cfg,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    summary = summarizer.summarize(
        _sample_repo(),
        _sample_release(),
        prev_tag="v0.34.0",
        compare_context="Compare v0.34.0...v0.35.0\n- optimize fp8 kernel",
    )

    assert summary is not None
    assert summary.model_used == "gemini-helium"
    assert summary.upgrade_advice == "建议重点关注"
    assert len(summary.card_highlights) == 3
    assert len(summary.perf_table) == 1
    assert len(summary.feature_table) == 1
    assert len(summary.engine_details) == 1
    assert len(summary.upgrade_checklist) == 1
    assert captured["url"] == (
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-helium:generateContent"
    )
    assert captured["api_key"] == "AIza-test-key"

    body = captured["body"]
    assert isinstance(body, dict)
    gen_cfg = body["generationConfig"]
    assert gen_cfg["thinkingConfig"] == {"thinkingLevel": "high"}
    assert gen_cfg["responseMimeType"] == "application/json"
    assert "responseJsonSchema" in gen_cfg
    assert "systemInstruction" in body
    user_text = body["contents"][0]["parts"][0]["text"]
    assert "Compare v0.34.0...v0.35.0" in user_text
    assert "Focus on V1 engine" in user_text


def test_openai_compatible_request_and_code_fence_parsing() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        fenced = "```json\n" + json.dumps(_valid_summary_dict(), ensure_ascii=False) + "\n```"
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": fenced}}]},
        )

    cfg = LLMConfig(
        enabled=True,
        base_url="https://proxy.example.com/v1",
        model="gemini-helium",
        api_key="sk-proxy-key",
    )
    summarizer = ReleaseSummarizer(
        cfg,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    summary = summarizer.summarize(_sample_repo(), _sample_release())
    assert summary is not None
    assert captured["url"] == "https://proxy.example.com/v1/chat/completions"
    assert captured["auth"] == "Bearer sk-proxy-key"


def test_summarizer_retries_503_and_fails_open_on_401() -> None:
    attempts = {"count": 0}
    sleeps: list[float] = []

    def flaky_handler(_request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(503, text="overloaded")
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": json.dumps(_valid_summary_dict(), ensure_ascii=False)}
                            ]
                        }
                    }
                ]
            },
        )

    cfg = LLMConfig(enabled=True, api_key="key")
    summarizer = ReleaseSummarizer(
        cfg,
        max_retries=2,
        client=httpx.Client(transport=httpx.MockTransport(flaky_handler)),
        sleep_fn=sleeps.append,
    )
    assert summarizer.summarize(_sample_repo(), _sample_release()) is not None
    assert attempts["count"] == 2
    assert sleeps == [2.0]

    err_summarizer = ReleaseSummarizer(
        cfg,
        client=httpx.Client(
            transport=httpx.MockTransport(lambda _req: httpx.Response(401, text="invalid key"))
        ),
    )
    assert err_summarizer.summarize(_sample_repo(), _sample_release()) is None

    assert ReleaseSummarizer(LLMConfig(enabled=False, api_key="k")).summarize(
        _sample_repo(), _sample_release()
    ) is None
    assert ReleaseSummarizer(LLMConfig(enabled=True, api_key=None)).summarize(
        _sample_repo(), _sample_release()
    ) is None


def test_parse_summary_json_legacy_fallback_and_invalid() -> None:
    assert parse_summary_json("not json at all", model_used="m") is None
    assert parse_summary_json('{"tldr": ""}', model_used="m") is None

    legacy = parse_summary_json(
        json.dumps(
            {
                "tldr": "性能与稳定性优化。",
                "upgrade_advice": "按需升级",
                "upgrade_reason": "无破坏性变更。",
                "optimizations": [{"area": "算子", "detail": "加速 FP8 Decode"}],
                "new_features": [],
                "breaking_changes": [],
                "notable_fixes": [],
            },
            ensure_ascii=False,
        ),
        model_used="legacy-model",
    )
    assert legacy is not None
    assert len(legacy.engine_details) == 1
    assert len(legacy.card_highlights) == 1
