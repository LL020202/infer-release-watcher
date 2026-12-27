"""Deterministic GitHub Flavored Markdown report and Docsify index generator."""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .formatter import build_compare_url, format_release_time
from .models import Release, ReleaseSummary, RepoConfig, ReportConfig

_UNSAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_ADVICE_BADGE = {
    "建议重点关注": "🔴 建议重点关注",
    "按需升级": "🔵 按需升级",
    "例行修复": "🟢 例行修复",
}


@dataclass(frozen=True)
class SavedReport:
    """Result returned after writing a Markdown report and updating docs indexes."""

    file_path: Path
    relative_path: str
    report_url: str | None
    probe_url: str | None


def sanitize_tag_filename(tag: str) -> str:
    """Convert a Git tag into a safe single-segment filename stem."""
    cleaned = _UNSAFE_FILENAME_RE.sub("-", tag.strip())
    cleaned = cleaned.strip(".-")
    return cleaned or "release"


def build_report_url(
    report_config: ReportConfig,
    repo_slug: str,
    safe_tag: str,
) -> str | None:
    """Build the user-facing report URL for the Feishu AI summary card button."""
    encoded_tag = quote(safe_tag, safe="._-")
    if report_config.base_url:
        base = report_config.base_url.rstrip("/")
        if "#/" in base:
            return f"{base}/{repo_slug}/{encoded_tag}"
        return f"{base}/{repo_slug}/{encoded_tag}.md"

    if report_config.fallback_repo:
        return (
            f"https://github.com/{report_config.fallback_repo}/blob/"
            f"{report_config.branch}/docs/reports/{repo_slug}/{encoded_tag}.md"
        )
    return None


def build_pages_probe_url(
    report_config: ReportConfig,
    repo_slug: str,
    safe_tag: str,
) -> str | None:
    """Build the raw `.md` URL on GitHub Pages for anti-404 readiness probing."""
    if not report_config.base_url or "#/" not in report_config.base_url:
        return None
    prefix, hash_part = report_config.base_url.split("#/", 1)
    prefix = prefix.rstrip("/")
    hash_path = hash_part.strip("/")
    encoded_tag = quote(safe_tag, safe="._-")
    if hash_path:
        return f"{prefix}/{hash_path}/{repo_slug}/{encoded_tag}.md"
    return f"{prefix}/{repo_slug}/{encoded_tag}.md"


def _escape_table_cell(value: str) -> str:
    single_line = " ".join(value.replace("\r", " ").replace("\n", " ").split())
    return single_line.replace("|", "\\|")


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def render_report_markdown(
    repo_config: RepoConfig,
    release: Release,
    summary: ReleaseSummary,
    *,
    timezone_name: str = "Asia/Shanghai",
    prev_tag: str | None = None,
) -> str:
    """Render a richly structured GitHub Flavored Markdown deep-dive report."""
    formatted_time = format_release_time(release, timezone_name)
    release_type = "预发布 (Pre-release)" if release.prerelease else "正式版 (Release)"
    advice_badge = _ADVICE_BADGE.get(summary.upgrade_advice, summary.upgrade_advice)

    links = [f"[GitHub Release]({release.html_url})"]
    if prev_tag and prev_tag != release.tag_name:
        compare_url = build_compare_url(repo_config.repo, prev_tag, release.tag_name)
        links.append(f"[代码对比 `{prev_tag} → {release.tag_name}`]({compare_url})")

    lines: list[str] = [
        f"# {repo_config.display_name} `{release.tag_name}` 深度变更解读",
        "",
        "| 属性 | 说明 |",
        "| --- | --- |",
        f"| **项目仓库** | [{repo_config.repo}](https://github.com/{repo_config.repo}) |",
        f"| **版本号** | `{release.tag_name}`（{release_type}） |",
        f"| **发布时间** | {formatted_time} |",
        f"| **发布者** | `@{release.author}` |",
        f"| **解读模型** | `{summary.model_used or 'LLM'}` |",
        f"| **快速链接** | {' · '.join(links)} |",
        "",
        "> [!IMPORTANT]",
        f"> **核心速览**：{summary.tldr}",
        ">",
        (
            f"> **升级建议**：{advice_badge} — {summary.upgrade_reason}"
            if summary.upgrade_reason
            else f"> **升级建议**：{advice_badge}"
        ),
        "",
    ]

    if summary.breaking_changes or summary.upgrade_checklist:
        lines.append("> [!WARNING]")
        lines.append("> **破坏性变更与升级注意**")
        lines.append(">")
        for item in summary.breaking_changes:
            lines.append(f"> - {item}")
        if summary.upgrade_checklist:
            if summary.breaking_changes:
                lines.append(">")
            lines.append("> **升级前检查清单：**")
            for check in summary.upgrade_checklist:
                lines.append(f"> - [ ] {check}")
        lines.append("")

    if summary.card_highlights:
        lines.append("## ✨ 核心看点速览")
        lines.append("")
        for bullet in summary.card_highlights:
            lines.append(f"- {bullet}")
        lines.append("")

    if summary.perf_table:
        lines.extend(
            [
                "## ⚡ 硬件与算子性能优化",
                "",
                "| 平台 / 组件 | 优化项 | 实测收益与说明 |",
                "| --- | --- | --- |",
            ]
        )
        for row in summary.perf_table:
            lines.append(
                f"| **{_escape_table_cell(row.platform)}** "
                f"| {_escape_table_cell(row.optimization)} "
                f"| {_escape_table_cell(row.impact)} |"
            )
        lines.append("")

    if summary.feature_table:
        lines.extend(
            [
                "## 🤖 新模型与核心特性",
                "",
                "| 类别 | 模型 / 特性 | 核心亮点 |",
                "| --- | --- | --- |",
            ]
        )
        for row in summary.feature_table:
            lines.append(
                f"| {_escape_table_cell(row.category)} "
                f"| **{_escape_table_cell(row.item)}** "
                f"| {_escape_table_cell(row.highlight)} |"
            )
        lines.append("")

    if summary.engine_details:
        lines.extend(["## 🏗️ 引擎调度、分布式与架构细节", ""])
        for detail in summary.engine_details:
            lines.append(f"- **[{detail.area}]** {detail.detail}")
        lines.append("")

    if summary.notable_fixes:
        lines.extend(["## 🛠️ 关键修复与稳定性", ""])
        for fix in summary.notable_fixes:
            lines.append(f"- {fix}")
        lines.append("")

    raw_body = (release.body or "").strip()
    if raw_body:
        lines.extend(
            [
                "---",
                "",
                "<details>",
                "<summary>📄 展开查看 GitHub Release 原始说明</summary>",
                "",
                raw_body,
                "",
                "</details>",
                "",
            ]
        )

    return "\n".join(lines).rstrip() + "\n"


class ReportGenerator:
    """Writes Markdown release reports and deterministically maintains Docsify indexes."""

    def __init__(
        self,
        config: ReportConfig,
        repos: Sequence[RepoConfig],
        *,
        timezone_name: str = "Asia/Shanghai",
    ) -> None:
        self.config = config
        self.repos = tuple(repos)
        self.timezone_name = timezone_name

    @property
    def docs_dir(self) -> Path:
        return self.config.output_dir

    @property
    def reports_dir(self) -> Path:
        return self.docs_dir / "reports"

    @property
    def index_path(self) -> Path:
        return self.reports_dir / "index.json"

    def save_report(
        self,
        repo_config: RepoConfig,
        release: Release,
        summary: ReleaseSummary,
        *,
        prev_tag: str | None = None,
    ) -> SavedReport:
        """Write one release report and rebuild `docs/README.md` and `docs/_sidebar.md`."""
        slug = repo_config.effective_slug
        safe_tag = sanitize_tag_filename(release.tag_name)
        report_file = self.reports_dir / slug / f"{safe_tag}.md"
        relative_path = f"reports/{slug}/{safe_tag}.md"

        markdown = render_report_markdown(
            repo_config,
            release,
            summary,
            timezone_name=self.timezone_name,
            prev_tag=prev_tag,
        )
        _atomic_write_text(report_file, markdown)

        entries = self._load_index()
        entry: dict[str, Any] = {
            "repo": repo_config.repo,
            "slug": slug,
            "display_name": repo_config.display_name,
            "tag": release.tag_name,
            "safe_tag": safe_tag,
            "relative_path": relative_path,
            "published_at": release.effective_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "published_display": format_release_time(release, self.timezone_name),
            "prerelease": release.prerelease,
            "upgrade_advice": summary.upgrade_advice,
            "tldr": summary.tldr,
            "model_used": summary.model_used,
            "html_url": release.html_url,
        }

        updated = [
            existing
            for existing in entries
            if not (existing.get("slug") == slug and existing.get("safe_tag") == safe_tag)
        ]
        updated.append(entry)
        updated.sort(
            key=lambda item: (str(item.get("published_at") or ""), str(item.get("tag") or "")),
            reverse=True,
        )

        self._save_index(updated)
        self._write_readme(updated)
        self._write_sidebar(updated)

        return SavedReport(
            file_path=report_file,
            relative_path=relative_path,
            report_url=build_report_url(self.config, slug, safe_tag),
            probe_url=build_pages_probe_url(self.config, slug, safe_tag),
        )

    def _load_index(self) -> list[dict[str, Any]]:
        if not self.index_path.is_file():
            return []
        try:
            raw = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if isinstance(raw, dict) and isinstance(raw.get("reports"), list):
            return [item for item in raw["reports"] if isinstance(item, dict)]
        return []

    def _save_index(self, entries: list[dict[str, Any]]) -> None:
        payload = {"version": 1, "reports": entries}
        _atomic_write_text(
            self.index_path,
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        )

    def _write_readme(self, entries: list[dict[str, Any]]) -> None:
        lines: list[str] = [
            "# 推理框架发版深度解读中心",
            "",
            "自动追踪主流开源大模型推理框架（**vLLM**、**SGLang**、**NVIDIA Dynamo**）的 "
            "GitHub Release 版本发布，由 **Gemini Helium** 自动生成架构级中文深度解读并归档沉淀。",
            "",
            "> [!TIP]",
            "> 点击左侧导航栏可按框架浏览历史版本深度报告；顶部搜索框支持跨版本关键词全文检索"
            "（如 `Blackwell`、`FP8`、`FlashInfer`、`NIXL`）。",
            "",
            "## 📋 最新发布解读总览",
            "",
        ]

        if not entries:
            lines.append("*暂无归档报告，等待下一次新版本发布或手动触发 `test_repo` 生成。*")
        else:
            lines.extend(
                [
                    "| 发布时间 | 框架 | 版本 | 升级建议 | 核心速览 | 深度报告 |",
                    "| --- | --- | --- | --- | --- | --- |",
                ]
            )
            for item in entries:
                date_str = str(item.get("published_display") or item.get("published_at") or "")
                short_date = date_str[:16] if len(date_str) >= 16 else date_str
                name = _escape_table_cell(str(item.get("display_name") or item.get("repo") or ""))
                tag = str(item.get("tag") or "")
                badge = _ADVICE_BADGE.get(
                    str(item.get("upgrade_advice") or ""),
                    str(item.get("upgrade_advice") or ""),
                )
                tldr = _escape_table_cell(str(item.get("tldr") or ""))
                rel_path = str(item.get("relative_path") or "")
                lines.append(
                    f"| {short_date} | **{name}** | `{tag}` | {badge} | {tldr} "
                    f"| [📖 阅读]({rel_path}) |"
                )

        lines.append("")
        _atomic_write_text(self.docs_dir / "README.md", "\n".join(lines))

    def _write_sidebar(self, entries: list[dict[str, Any]]) -> None:
        lines: list[str] = [
            "- [🏠 发版解读总览](README.md)",
            "",
        ]

        grouped: dict[str, list[dict[str, Any]]] = {}
        display_names: dict[str, str] = {}
        ordered_slugs: list[str] = []

        for repo_cfg in self.repos:
            slug = repo_cfg.effective_slug
            ordered_slugs.append(slug)
            display_names[slug] = repo_cfg.display_name
            grouped[slug] = []

        for item in entries:
            slug = str(item.get("slug") or "")
            if not slug:
                continue
            if slug not in grouped:
                ordered_slugs.append(slug)
                display_names[slug] = str(item.get("display_name") or slug)
                grouped[slug] = []
            grouped[slug].append(item)

        for slug in ordered_slugs:
            label = display_names[slug]
            lines.append(f"- **{label}**")
            repo_entries = grouped[slug]
            if not repo_entries:
                lines.append("  - *暂无归档版本*")
            else:
                for item in repo_entries:
                    tag = str(item.get("tag") or "")
                    rel_path = str(item.get("relative_path") or "")
                    prefix = "🧪 " if item.get("prerelease") else ""
                    lines.append(f"  - [{prefix}{tag}]({rel_path})")

        lines.append("")
        _atomic_write_text(self.docs_dir / "_sidebar.md", "\n".join(lines))
