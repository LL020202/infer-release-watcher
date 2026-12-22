"""Markdown sanitization and Feishu Interactive Card builder."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .models import CardConfig, Release, ReleaseSummary, RepoConfig

HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
AUTOLINK_RE = re.compile(r"<(https?://[^>]+)>")
SUMMARY_TAG_RE = re.compile(r"<summary[^>]*>(.*?)</summary>", re.IGNORECASE | re.DOTALL)
BR_TAG_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
HTML_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>")
LINKED_BADGE_RE = re.compile(r"\[!\[[^\]]*\]\([^)]+\)\]\([^)]+\)")
IMAGE_MD_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
MULTI_BLANK_RE = re.compile(r"\n{3,}")


def markdown_to_lark_md(
    body: str,
    *,
    max_chars: int = 1500,
    max_lines: int = 25,
) -> str:
    """Clean GitHub Release Markdown into compact Feishu `lark_md`."""
    if not body or not body.strip():
        return "暂无 Release Notes 说明"

    text = body.replace("\r\n", "\n").replace("\r", "\n")
    text = HTML_COMMENT_RE.sub("", text)
    # Preserve <https://...> autolinks before stripping HTML tags.
    text = AUTOLINK_RE.sub(r"\1", text)
    text = SUMMARY_TAG_RE.sub(lambda m: f"\n**{m.group(1).strip()}**\n", text)
    text = BR_TAG_RE.sub("\n", text)
    text = HTML_TAG_RE.sub("", text)
    # Remove linked status badges and convert inline images to clean links.
    text = LINKED_BADGE_RE.sub("", text)
    text = IMAGE_MD_RE.sub(
        lambda m: f"[{m.group(1).strip() or '查看图片'}]({m.group(2).strip()})",
        text,
    )

    converted_lines: list[str] = []
    for raw_line in text.split("\n"):
        line = raw_line.rstrip()
        heading_match = HEADING_RE.match(line)
        if heading_match:
            heading_text = heading_match.group(1).strip()
            if heading_text.startswith(("**", "__")) and heading_text.endswith(("**", "__")):
                heading_text = heading_text[2:-2].strip()
            if heading_text:
                converted_lines.append(f"**{heading_text}**")
            continue
        converted_lines.append(line)

    cleaned = "\n".join(converted_lines)
    cleaned = MULTI_BLANK_RE.sub("\n\n", cleaned).strip()
    if not cleaned:
        return "暂无 Release Notes 说明"

    lines = cleaned.split("\n")
    truncated = False
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        truncated = True

    result = "\n".join(lines).strip()
    if len(result) > max_chars:
        cutoff = result[:max_chars]
        last_newline = cutoff.rfind("\n")
        if last_newline >= max_chars // 2:
            cutoff = cutoff[:last_newline]
        result = cutoff.rstrip()
        truncated = True

    if truncated:
        result = f"{result}\n\n*...（内容较长已截断，请点击下方按钮查看完整 Release Notes）*"

    return result


def format_release_time(release: Release, timezone_name: str) -> str:
    """Format a release timestamp in the configured display timezone."""
    dt = release.published_at or release.created_at
    if dt is None:
        return "未知"
    localized = dt.astimezone(ZoneInfo(timezone_name))
    return localized.strftime("%Y-%m-%d %H:%M:%S %Z")


def build_compare_url(repo: str, prev_tag: str, current_tag: str) -> str:
    """Build a GitHub compare URL between two tags."""
    return (
        f"https://github.com/{repo}/compare/"
        f"{quote(prev_tag, safe='')}...{quote(current_tag, safe='')}"
    )


def build_release_card(
    repo_config: RepoConfig,
    release: Release,
    *,
    card_config: CardConfig,
    timezone_name: str = "Asia/Shanghai",
    prev_tag: str | None = None,
) -> dict[str, Any]:
    """Build a Feishu Interactive Card payload for a GitHub Release."""
    is_prerelease = release.prerelease
    header_color = "orange" if is_prerelease else repo_config.header_color
    badge = "🧪 预发布" if is_prerelease else "🚀 新版本发布"
    release_type = "预发布 (Pre-release)" if is_prerelease else "正式版 (Release)"

    prefix = f"{card_config.keyword_prefix} " if card_config.keyword_prefix else ""
    header_title = f"{prefix}{badge} | {repo_config.display_name} {release.tag_name}"

    formatted_time = format_release_time(release, timezone_name)
    notes_md = markdown_to_lark_md(
        release.body,
        max_chars=card_config.max_body_chars,
        max_lines=card_config.max_body_lines,
    )

    meta_fields: list[dict[str, Any]] = [
        {
            "is_short": True,
            "text": {
                "tag": "lark_md",
                "content": f"**项目仓库**\n[{repo_config.repo}](https://github.com/{repo_config.repo})",
            },
        },
        {
            "is_short": True,
            "text": {
                "tag": "lark_md",
                "content": f"**版本号**\n`{release.tag_name}`",
            },
        },
        {
            "is_short": True,
            "text": {
                "tag": "lark_md",
                "content": f"**发布时间**\n{formatted_time}",
            },
        },
        {
            "is_short": True,
            "text": {
                "tag": "lark_md",
                "content": f"**发布者 / 类型**\n@{release.author} · {release_type}",
            },
        },
    ]

    elements: list[dict[str, Any]] = [
        {"tag": "div", "fields": meta_fields},
    ]

    if release.display_title != release.tag_name:
        elements.append(
            {
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": f"**版本标题**：{release.display_title}",
                },
            }
        )

    elements.extend(
        [
            {"tag": "hr"},
            {
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": f"**更新摘要**\n{notes_md}",
                },
            },
            {"tag": "hr"},
        ]
    )

    actions: list[dict[str, Any]] = [
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": "查看 Release 详情"},
            "type": "primary",
            "url": release.html_url,
        }
    ]
    if prev_tag and prev_tag != release.tag_name:
        diff_label = f"查看代码对比 ({prev_tag} → {release.tag_name})"
        actions.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": diff_label},
                "type": "default",
                "url": build_compare_url(repo_config.repo, prev_tag, release.tag_name),
            }
        )

    elements.append({"tag": "action", "actions": actions})
    elements.append(
        {
            "tag": "note",
            "elements": [
                {
                    "tag": "plain_text",
                    "content": f"infer-release-watcher · {repo_config.repo}",
                }
            ],
        }
    )

    return {
        "config": {
            "wide_screen_mode": True,
            "enable_forward": True,
        },
        "header": {
            "title": {
                "tag": "plain_text",
                "content": header_title,
            },
            "template": header_color,
        },
        "elements": elements,
    }


def _format_upgrade_advice(advice: str, reason: str) -> str:
    color_map = {
        "建议重点关注": "red",
        "按需升级": "blue",
        "例行修复": "green",
    }
    color = color_map.get(advice, "blue")
    badge = f"<font color='{color}'>**{advice}**</font>"
    return f"**📌 升级建议**：{badge} — {reason}" if reason else f"**📌 升级建议**：{badge}"


def build_summary_card(
    repo_config: RepoConfig,
    release: Release,
    summary: ReleaseSummary,
    *,
    card_config: CardConfig,
    prev_tag: str | None = None,
) -> dict[str, Any]:
    """Build the second Feishu Interactive Card displaying structured AI analysis."""
    header_color = "orange" if summary.breaking_changes else "indigo"
    prefix = f"{card_config.keyword_prefix} " if card_config.keyword_prefix else ""
    header_title = f"{prefix}🤖 AI 深度解读 | {repo_config.display_name} {release.tag_name}"

    elements: list[dict[str, Any]] = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"**💡 核心速览**\n{summary.tldr}",
            },
        },
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": _format_upgrade_advice(summary.upgrade_advice, summary.upgrade_reason),
            },
        },
    ]

    if summary.optimizations:
        lines = [f"- **[{item.area}]** {item.detail}" for item in summary.optimizations]
        elements.extend(
            [
                {"tag": "hr"},
                {
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": "**⚡ 性能与核心引擎优化**\n" + "\n".join(lines),
                    },
                },
            ]
        )

    if summary.new_features:
        lines = [f"- **[{item.area}]** {item.detail}" for item in summary.new_features]
        elements.extend(
            [
                {"tag": "hr"},
                {
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": "**✨ 新模型与核心特性**\n" + "\n".join(lines),
                    },
                },
            ]
        )

    if summary.breaking_changes:
        lines = [f"- <font color='red'>{item}</font>" for item in summary.breaking_changes]
        elements.extend(
            [
                {"tag": "hr"},
                {
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": "**⚠️ 破坏性变更与升级注意**\n" + "\n".join(lines),
                    },
                },
            ]
        )

    if summary.notable_fixes:
        lines = [f"- {item}" for item in summary.notable_fixes]
        elements.extend(
            [
                {"tag": "hr"},
                {
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": "**🛠️ 关键修复与稳定性**\n" + "\n".join(lines),
                    },
                },
            ]
        )

    elements.append({"tag": "hr"})

    actions: list[dict[str, Any]] = [
        {
            "tag": "button",
            "text": {"tag": "plain_text", "content": "查看 Release 原文"},
            "type": "primary",
            "url": release.html_url,
        }
    ]
    if prev_tag and prev_tag != release.tag_name:
        diff_label = f"查看代码对比 ({prev_tag} → {release.tag_name})"
        actions.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": diff_label},
                "type": "default",
                "url": build_compare_url(repo_config.repo, prev_tag, release.tag_name),
            }
        )

    elements.append({"tag": "action", "actions": actions})
    model_label = summary.model_used or "LLM"
    elements.append(
        {
            "tag": "note",
            "elements": [
                {
                    "tag": "plain_text",
                    "content": (
                        f"AI 深度总结由 {model_label} 生成 · "
                        f"infer-release-watcher · {repo_config.repo}"
                    ),
                }
            ],
        }
    )

    return {
        "config": {
            "wide_screen_mode": True,
            "enable_forward": True,
        },
        "header": {
            "title": {
                "tag": "plain_text",
                "content": header_title,
            },
            "template": header_color,
        },
        "elements": elements,
    }
