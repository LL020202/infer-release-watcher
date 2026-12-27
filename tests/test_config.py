"""Tests for YAML and environment configuration loading."""

from __future__ import annotations

from pathlib import Path

import pytest

from infer_release_watcher.config import ConfigError, load_config


def test_load_default_project_config() -> None:
    root_config = Path(__file__).resolve().parents[1] / "config.yaml"
    cfg = load_config(
        root_config,
        env={
            "FEISHU_WEBHOOK_URL": "https://open.feishu.cn/open-apis/bot/v2/hook/test-token",
            "FEISHU_WEBHOOK_SECRET": "test-secret",
            "GITHUB_TOKEN": "ghp_test",
        },
        load_dotenv_file=False,
    )

    assert cfg.poll_interval_seconds == 60
    assert cfg.timezone == "Asia/Shanghai"
    assert cfg.feishu_webhook_url == "https://open.feishu.cn/open-apis/bot/v2/hook/test-token"
    assert cfg.feishu_webhook_secret == "test-secret"
    assert cfg.github_token == "ghp_test"

    by_repo = {r.repo: r for r in cfg.repos}
    assert set(by_repo.keys()) == {
        "vllm-project/vllm",
        "sgl-project/sglang",
        "ai-dynamo/dynamo",
    }
    assert by_repo["vllm-project/vllm"].include_prerelease is True
    assert by_repo["sgl-project/sglang"].include_prerelease is True
    assert by_repo["ai-dynamo/dynamo"].include_prerelease is False
    assert "V1" in by_repo["vllm-project/vllm"].domain_context
    assert cfg.llm.enabled is False
    assert cfg.llm.model == "gemini-helium"
    assert cfg.llm.thinking_level == "high"
    assert cfg.report.enabled is True
    assert by_repo["vllm-project/vllm"].effective_slug == "vllm"
    assert by_repo["ai-dynamo/dynamo"].effective_slug == "dynamo"


def test_report_env_overrides(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("repos:\n  - repo: 'org/a'\n", encoding="utf-8")
    cfg = load_config(
        cfg_file,
        env={
            "REPORT_ENABLED": "true",
            "REPORT_BASE_URL": "https://user.github.io/repo/#/reports/",
            "GITHUB_REPOSITORY": "user/repo",
        },
        load_dotenv_file=False,
    )
    assert cfg.report.enabled is True
    assert cfg.report.base_url == "https://user.github.io/repo/#/reports"
    assert cfg.report.fallback_repo == "user/repo"


def test_llm_env_overrides(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("repos:\n  - repo: 'org/a'\n", encoding="utf-8")
    cfg = load_config(
        cfg_file,
        env={
            "LLM_SUMMARY_ENABLED": "true",
            "LLM_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/",
            "LLM_MODEL": "gemini-helium",
            "LLM_THINKING_LEVEL": "high",
            "LLM_API_KEY": "AIza-secret",
        },
        load_dotenv_file=False,
    )
    assert cfg.llm.enabled is True
    assert cfg.llm.is_ready is True
    assert cfg.llm.base_url == "https://generativelanguage.googleapis.com/v1beta"
    assert cfg.llm.model == "gemini-helium"
    assert cfg.llm.thinking_level == "high"
    assert cfg.llm.api_key == "AIza-secret"


def test_invalid_llm_env_raises(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("repos:\n  - repo: 'org/a'\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="LLM_SUMMARY_ENABLED"):
        load_config(
            cfg_file,
            env={"LLM_SUMMARY_ENABLED": "maybe"},
            load_dotenv_file=False,
        )
    with pytest.raises(ConfigError, match="thinking_level"):
        load_config(
            cfg_file,
            env={"LLM_THINKING_LEVEL": "ultra"},
            load_dotenv_file=False,
        )


def test_defaults_inherited_and_overridden(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        """
defaults:
  include_prerelease: false
repos:
  - repo: "org/a"
  - repo: "org/b"
    include_prerelease: true
    header_color: "purple"
""",
        encoding="utf-8",
    )
    cfg = load_config(cfg_file, env={}, load_dotenv_file=False)
    assert cfg.repos[0].include_prerelease is False
    assert cfg.repos[0].display_name == "org/a"
    assert cfg.repos[1].include_prerelease is True
    assert cfg.repos[1].header_color == "purple"


def test_invalid_repo_format_raises(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("repos:\n  - repo: 'not-a-valid-repo'\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="expected format 'owner/repo'"):
        load_config(cfg_file, env={}, load_dotenv_file=False)


def test_duplicate_repo_raises(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "repos:\n  - repo: 'vllm-project/vllm'\n  - repo: 'VLLM-PROJECT/vllm'\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="Duplicate repository"):
        load_config(cfg_file, env={}, load_dotenv_file=False)


def test_invalid_timezone_raises(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        "timezone: 'Mars/Olympus'\nrepos:\n  - repo: 'org/a'\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="Invalid timezone"):
        load_config(cfg_file, env={}, load_dotenv_file=False)


def test_invalid_webhook_url_raises(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("repos:\n  - repo: 'org/a'\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="FEISHU_WEBHOOK_URL"):
        load_config(
            cfg_file,
            env={"FEISHU_WEBHOOK_URL": "ftp://bad.example.com"},
            load_dotenv_file=False,
        )
