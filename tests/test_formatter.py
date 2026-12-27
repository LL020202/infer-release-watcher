"""Tests for Markdown cleaning and Feishu Interactive Card formatting."""

from __future__ import annotations

from datetime import datetime, timezone

from infer_release_watcher.formatter import (
    build_release_card,
    markdown_to_lark_md,
)
from infer_release_watcher.models import (
    CardConfig,
    Release,
    ReleaseSummary,
    RepoConfig,
)


def _sample_release(*, prerelease: bool = False, body: str = "", name: str = "v0.8.5") -> Release:
    return Release(
        id=999,
        tag_name="v0.8.5",
        name=name,
        html_url="https://github.com/vllm-project/vllm/releases/tag/v0.8.5",
        body=body,
        draft=False,
        prerelease=prerelease,
        published_at=datetime(2026, 12, 10, 12, 30, 0, tzinfo=timezone.utc),
        created_at=datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc),
        author="vllm-bot",
    )


def test_markdown_to_lark_md_cleans_html_headings_and_truncates() -> None:
    raw = (
        "<!-- internal comment -->\n"
        "## **Highlights**\n"
        "- Fast decoding\n"
        "<details><summary>More changes</summary>\n"
        "See <https://example.com/pr/1><br/>Next line\n"
        "</details>\n"
        + "\n".join(f"- Change item {i}" for i in range(40))
    )
    cleaned = markdown_to_lark_md(raw, max_chars=500, max_lines=10)
    assert "internal comment" not in cleaned
    assert "<details>" not in cleaned
    assert "**Highlights**" in cleaned
    assert "****Highlights****" not in cleaned
    assert "**More changes**" in cleaned
    assert "https://example.com/pr/1" in cleaned
    assert "内容较长已截断" in cleaned


def test_markdown_to_lark_md_handles_empty_body() -> None:
    assert markdown_to_lark_md("") == "暂无 Release Notes 说明"
    assert markdown_to_lark_md("   \n<!-- only comment -->\n ") == "暂无 Release Notes 说明"


def test_build_release_card_official_with_diff_button() -> None:
    repo_cfg = RepoConfig(
        repo="vllm-project/vllm",
        display_name="vLLM",
        header_color="blue",
        include_prerelease=True,
    )
    release = _sample_release(body="### What's Changed\n- Better KV cache", name="vLLM v0.8.5")
    card = build_release_card(
        repo_cfg,
        release,
        card_config=CardConfig(keyword_prefix="[Release]"),
        timezone_name="Asia/Shanghai",
        prev_tag="v0.8.4",
    )

    assert card["header"]["template"] == "blue"
    assert card["header"]["title"]["content"] == "[Release] 🚀 新版本发布 | vLLM v0.8.5"

    # Verify timezone conversion (UTC 12:30 -> CST 20:30)
    meta_text = "\n".join(f["text"]["content"] for f in card["elements"][0]["fields"])
    assert "2026-12-10 20:30:00 CST" in meta_text
    assert "@vllm-bot" in meta_text

    # Verify Release and Diff buttons
    action_block = next(el for el in card["elements"] if el["tag"] == "action")
    buttons = action_block["actions"]
    assert len(buttons) == 2
    assert buttons[0]["url"] == "https://github.com/vllm-project/vllm/releases/tag/v0.8.5"
    assert (
        buttons[1]["url"]
        == "https://github.com/vllm-project/vllm/compare/v0.8.4...v0.8.5"
    )


def test_build_release_card_prerelease_uses_orange_header() -> None:
    repo_cfg = RepoConfig(
        repo="sgl-project/sglang",
        display_name="SGLang",
        header_color="purple",
        include_prerelease=True,
    )
    release = _sample_release(prerelease=True, body="Experimental build")
    card = build_release_card(
        repo_cfg,
        release,
        card_config=CardConfig(),
        timezone_name="Asia/Shanghai",
    )

    assert card["header"]["template"] == "orange"
    assert "🧪 预发布" in card["header"]["title"]["content"]
    action_block = next(el for el in card["elements"] if el["tag"] == "action")
    # Without prev_tag, only the Release details button is included
    assert len(action_block["actions"]) == 1


def test_build_release_card_merged_with_ai_summary_and_report_button() -> None:
    repo_cfg = RepoConfig(
        repo="ai-dynamo/dynamo",
        display_name="NVIDIA Dynamo",
        header_color="green",
    )
    release = _sample_release(body="raw english body that should be replaced")
    summary = ReleaseSummary(
        tldr="升级 NIM 基础镜像并修复大音频流帧边界问题。",
        upgrade_advice="建议重点关注",
        upgrade_reason="包含基础镜像升级与 Transformers 上限调整。",
        card_highlights=(
            "升级 NIM vLLM 基础镜像至 20261201 认证版",
            "正式集成 AISim 0.14.0 仿真引擎",
            "修复超大音频流上传异常返回 413 响应",
        ),
        breaking_changes=(
            "Transformers 版本上限锁定在 < 5.25.0。",
            "废弃旧版路由配置键。",
            "镜像默认 UID 锁定 1000。",
            "额外破坏性变更 4。",
        ),
        model_used="gemini-helium",
    )

    report_url = "https://LL020202.github.io/infer-release-watcher/#/reports/dynamo/v0.8.5"
    card = build_release_card(
        repo_cfg,
        release,
        card_config=CardConfig(),
        timezone_name="Asia/Shanghai",
        prev_tag="v0.8.4",
        summary=summary,
        report_url=report_url,
    )
    assert card["header"]["template"] == "green"
    assert "🚀 新版本发布 | NVIDIA Dynamo v0.8.5" in card["header"]["title"]["content"]

    # Top metadata preserved verbatim (without ugly literal backticks around tag)
    meta_text = "\n".join(f["text"]["content"] for f in card["elements"][0]["fields"])
    assert "ai-dynamo/dynamo" in meta_text
    assert "**版本号**\nv0.8.5" in meta_text
    assert "2026-12-10 20:30:00 CST" in meta_text
    assert "@vllm-bot" in meta_text

    # Raw release notes replaced by concise AI summary sections
    body_text = "\n".join(
        el["text"]["content"] for el in card["elements"] if el.get("tag") == "div" and "text" in el
    )
    assert "raw english body" not in body_text
    assert "更新摘要" not in body_text
    assert "升级 NIM 基础镜像" in body_text
    assert "<font color='red'>Transformers 版本上限锁定在 < 5.25.0。</font>" in body_text
    assert "其余 1 项破坏性变更请点击下方完整报告查看" in body_text
    assert "正式集成 AISim 0.14.0 仿真引擎" in body_text

    action_block = next(el for el in card["elements"] if el["tag"] == "action")
    buttons = action_block["actions"]
    assert len(buttons) == 3
    assert buttons[0]["type"] == "primary"
    assert buttons[0]["text"]["content"] == "📖 查看完整深度解读报告"
    assert buttons[0]["url"] == report_url
    assert buttons[1]["type"] == "default"
    assert buttons[1]["text"]["content"] == "查看 Release 详情"

    # Without report_url, Release details stays primary button
    no_report_card = build_release_card(
        repo_cfg,
        release,
        card_config=CardConfig(),
        summary=summary,
        report_url=None,
    )
    no_report_actions = next(
        el for el in no_report_card["elements"] if el["tag"] == "action"
    )["actions"]
    assert len(no_report_actions) == 1
    assert no_report_actions[0]["type"] == "primary"
