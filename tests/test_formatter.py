"""Tests for Markdown cleaning and Feishu Interactive Card formatting."""

from __future__ import annotations

from datetime import datetime, timezone

from infer_release_watcher.formatter import build_release_card, markdown_to_lark_md
from infer_release_watcher.models import CardConfig, Release, RepoConfig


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
