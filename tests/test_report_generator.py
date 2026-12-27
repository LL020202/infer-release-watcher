"""Tests for Markdown report archiving, Docsify URLs, and index generation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from infer_release_watcher.models import (
    FeatureRow,
    PerfRow,
    Release,
    ReleaseSummary,
    RepoConfig,
    ReportConfig,
    SummaryItem,
)
from infer_release_watcher.report_generator import (
    ReportGenerator,
    build_pages_probe_url,
    build_report_url,
    render_report_markdown,
    sanitize_tag_filename,
)


def _make_release(tag: str, day: int, *, prerelease: bool = False) -> Release:
    return Release(
        id=day,
        tag_name=tag,
        name=tag,
        html_url=f"https://github.com/vllm-project/vllm/releases/tag/{tag}",
        body="## Original Notes\n- Details here",
        draft=False,
        prerelease=prerelease,
        published_at=datetime(2026, 12, day, 12, 0, 0, tzinfo=timezone.utc),
        created_at=datetime(2026, 12, day, 11, 50, 0, tzinfo=timezone.utc),
        author="khluu",
    )


def _sample_summary() -> ReleaseSummary:
    return ReleaseSummary(
        tldr="vLLM v0.35.0 带来 Blackwell FP8 优化与多款旗舰模型，镜像升级至 Python 3.14。",
        upgrade_advice="建议重点关注",
        upgrade_reason="包含 CUDA 13.2 与 Python 3.14 镜像跃迁。",
        card_highlights=(
            "Blackwell / MI355X 新增 Kimi K3.1 Pro 支持",
            "默认 CUDA 升级至 13.2.1 + FlashInfer 0.7.6",
            "官方 Docker 镜像默认切换至 Python 3.14",
        ),
        perf_table=(
            PerfRow(
                platform="Blackwell | Hopper",
                optimization="集成 FlashInfer 0.7.6.post1 与 CUDA 13.2.1",
                impact="提升 FP8 Decode 吞吐与显存利用率",
            ),
        ),
        feature_table=(
            FeatureRow(
                category="新模型",
                item="Kimi K3.1 Pro",
                highlight="支持 P/D 分离与 GQA DSpark 投机解码",
            ),
        ),
        engine_details=(
            SummaryItem(area="基础镜像", detail="全系列官方容器镜像从 Python 3.12 升级至 3.14。"),
        ),
        breaking_changes=("官方镜像默认 Python 版本升级至 3.14。",),
        upgrade_checklist=("检查自定义依赖轮子是否兼容 Python 3.14 与 CUDA 13.2。",),
        notable_fixes=("修复大规模 EP 通信下的 KV Cache 释放竞态。",),
        model_used="gemini-helium",
    )


def test_report_url_and_probe_url_generation() -> None:
    assert sanitize_tag_filename("v0.35.0") == "v0.35.0"
    assert sanitize_tag_filename("release/1.7.1") == "release-1.7.1"

    pages_cfg = ReportConfig(
        enabled=True,
        base_url="https://LL020202.github.io/infer-release-watcher/#/reports",
        fallback_repo="LL020202/infer-release-watcher",
    )
    assert (
        build_report_url(pages_cfg, "vllm", "v0.35.0")
        == "https://LL020202.github.io/infer-release-watcher/#/reports/vllm/v0.35.0"
    )
    assert (
        build_pages_probe_url(pages_cfg, "vllm", "v0.35.0")
        == "https://LL020202.github.io/infer-release-watcher/reports/vllm/v0.35.0.md"
    )

    fallback_cfg = ReportConfig(
        enabled=True,
        base_url=None,
        fallback_repo="LL020202/infer-release-watcher",
        branch="main",
    )
    assert (
        build_report_url(fallback_cfg, "dynamo", "v1.7.1")
        == "https://github.com/LL020202/infer-release-watcher/blob/main/docs/reports/dynamo/v1.7.1.md"
    )
    assert build_pages_probe_url(fallback_cfg, "dynamo", "v1.7.1") is None


def test_render_report_markdown_contains_tables_alerts_and_escaped_pipes() -> None:
    repo = RepoConfig(repo="vllm-project/vllm", display_name="vLLM", slug="vllm")
    md = render_report_markdown(
        repo,
        _make_release("v0.35.0", 8),
        _sample_summary(),
        prev_tag="v0.34.0",
    )
    assert "# vLLM `v0.35.0` 深度变更解读" in md
    assert "> [!IMPORTANT]" in md
    assert "> [!WARNING]" in md
    assert "- [ ] 检查自定义依赖轮子" in md
    assert "| **Blackwell \\| Hopper** |" in md
    assert "| 新模型 | **Kimi K3.1 Pro** |" in md
    assert "v0.34.0...v0.35.0" in md
    assert "<details>" in md


def test_report_generator_saves_files_and_rebuilds_indexes_idempotently(tmp_path: Path) -> None:
    repos = (
        RepoConfig(repo="vllm-project/vllm", display_name="vLLM", slug="vllm"),
        RepoConfig(repo="sgl-project/sglang", display_name="SGLang", slug="sglang"),
        RepoConfig(repo="ai-dynamo/dynamo", display_name="NVIDIA Dynamo", slug="dynamo"),
    )
    report_cfg = ReportConfig(
        enabled=True,
        output_dir=tmp_path / "docs",
        base_url="https://LL020202.github.io/infer-release-watcher/#/reports",
    )
    gen = ReportGenerator(report_cfg, repos)

    # Save vLLM v0.35.0, then SGLang v1.0.0, then re-save vLLM v0.35.0 (idempotent)
    saved1 = gen.save_report(repos[0], _make_release("v0.35.0", 8), _sample_summary())
    gen.save_report(repos[1], _make_release("v1.0.0", 5), _sample_summary())
    gen.save_report(repos[0], _make_release("v0.35.0", 8), _sample_summary())

    assert saved1.file_path.is_file()
    assert saved1.report_url == (
        "https://LL020202.github.io/infer-release-watcher/#/reports/vllm/v0.35.0"
    )

    readme = (tmp_path / "docs" / "README.md").read_text(encoding="utf-8")
    sidebar = (tmp_path / "docs" / "_sidebar.md").read_text(encoding="utf-8")

    # v0.35.0 appears only once despite saving twice, and comes before older v1.0.0
    assert readme.count("`v0.35.0`") == 1
    assert readme.index("`v0.35.0`") < readme.index("`v1.0.0`")

    # Sidebar preserves repo order and includes explicit .md links
    assert "- **vLLM**" in sidebar
    assert "[v0.35.0](reports/vllm/v0.35.0.md)" in sidebar
    assert "[v1.0.0](reports/sglang/v1.0.0.md)" in sidebar
    assert "- **NVIDIA Dynamo**\n  - *暂无归档版本*" in sidebar
