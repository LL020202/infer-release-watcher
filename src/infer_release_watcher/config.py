"""Configuration loading and validation."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from dotenv import find_dotenv, load_dotenv

from .models import (
    VALID_HEADER_COLORS,
    VALID_LLM_API_FORMATS,
    VALID_THINKING_LEVELS,
    AppConfig,
    CardConfig,
    LLMConfig,
    RepoConfig,
    ReportConfig,
)

REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
FALSY_VALUES = frozenset({"0", "false", "no", "off"})


class ConfigError(ValueError):
    """Raised when configuration is missing or invalid."""


def _require_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"Field '{field_name}' must be a boolean, got {type(value).__name__}.")
    return value


def _parse_env_bool(value: str, field_name: str) -> bool:
    normalized = value.strip().lower()
    if normalized in TRUTHY_VALUES:
        return True
    if normalized in FALSY_VALUES:
        return False
    raise ConfigError(
        f"Environment variable '{field_name}' must be a boolean (true/false), got '{value}'."
    )


def _require_int(value: Any, field_name: str, minimum: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"Field '{field_name}' must be an integer.")
    if value < minimum:
        raise ConfigError(f"Field '{field_name}' must be >= {minimum}, got {value}.")
    return value


def _require_positive_number(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ConfigError(f"Field '{field_name}' must be a positive number.")
    return float(value)


def _clean_env(env: Mapping[str, str], key: str) -> str | None:
    val = env.get(key)
    if val is None:
        return None
    stripped = val.strip()
    return stripped if stripped else None


def _load_llm_config(raw: dict[str, Any], env_map: Mapping[str, str]) -> LLMConfig:
    llm_raw = raw.get("llm") or {}
    if not isinstance(llm_raw, dict):
        raise ConfigError("Field 'llm' must be a YAML mapping.")

    enabled_env = _clean_env(env_map, "LLM_SUMMARY_ENABLED")
    if enabled_env is not None:
        enabled = _parse_env_bool(enabled_env, "LLM_SUMMARY_ENABLED")
    else:
        enabled = _require_bool(llm_raw.get("enabled", False), "llm.enabled")

    base_url = (
        _clean_env(env_map, "LLM_BASE_URL")
        or str(
            llm_raw.get("base_url") or "https://generativelanguage.googleapis.com/v1beta"
        ).strip()
    )
    if not base_url.startswith(("https://", "http://")):
        raise ConfigError("LLM base_url (LLM_BASE_URL) must start with 'https://' or 'http://'.")

    model = (
        _clean_env(env_map, "LLM_MODEL")
        or str(llm_raw.get("model") or "gemini-helium").strip()
    )
    if not model:
        raise ConfigError("LLM model (LLM_MODEL) must be non-empty.")

    api_format = (
        _clean_env(env_map, "LLM_API_FORMAT")
        or str(llm_raw.get("api_format") or "auto").strip()
    ).lower()
    if api_format not in VALID_LLM_API_FORMATS:
        raise ConfigError(
            f"LLM api_format '{api_format}' is invalid; "
            f"supported values: {', '.join(sorted(VALID_LLM_API_FORMATS))}."
        )

    thinking_level = (
        _clean_env(env_map, "LLM_THINKING_LEVEL")
        or str(llm_raw.get("thinking_level") or "high").strip()
    ).lower()
    if thinking_level not in VALID_THINKING_LEVELS:
        raise ConfigError(
            f"LLM thinking_level '{thinking_level}' is invalid; "
            f"supported values: {', '.join(sorted(VALID_THINKING_LEVELS))}."
        )

    timeout_seconds = _require_positive_number(
        llm_raw.get("timeout_seconds", 120), "llm.timeout_seconds"
    )
    max_input_chars = _require_int(
        llm_raw.get("max_input_chars", 180000), "llm.max_input_chars", minimum=1000
    )
    compare_enrich_threshold_chars = _require_int(
        llm_raw.get("compare_enrich_threshold_chars", 400),
        "llm.compare_enrich_threshold_chars",
        minimum=0,
    )

    return LLMConfig(
        enabled=enabled,
        base_url=base_url.rstrip("/"),
        model=model,
        api_key=_clean_env(env_map, "LLM_API_KEY"),
        api_format=api_format,
        thinking_level=thinking_level,
        timeout_seconds=timeout_seconds,
        max_input_chars=max_input_chars,
        compare_enrich_threshold_chars=compare_enrich_threshold_chars,
    )


def _load_report_config(raw: dict[str, Any], env_map: Mapping[str, str]) -> ReportConfig:
    report_raw = raw.get("report") or {}
    if not isinstance(report_raw, dict):
        raise ConfigError("Field 'report' must be a YAML mapping.")

    enabled_env = _clean_env(env_map, "REPORT_ENABLED")
    if enabled_env is not None:
        enabled = _parse_env_bool(enabled_env, "REPORT_ENABLED")
    else:
        enabled = _require_bool(report_raw.get("enabled", True), "report.enabled")

    output_dir_raw = (
        _clean_env(env_map, "REPORT_OUTPUT_DIR")
        or str(report_raw.get("output_dir") or "docs").strip()
    )
    if not output_dir_raw:
        raise ConfigError("Field 'report.output_dir' must be non-empty.")

    base_url = _clean_env(env_map, "REPORT_BASE_URL")
    if base_url is None:
        raw_base = report_raw.get("base_url")
        if isinstance(raw_base, str) and raw_base.strip():
            base_url = raw_base.strip()
    if base_url is not None:
        if not base_url.startswith(("https://", "http://")):
            raise ConfigError(
                "REPORT_BASE_URL (report.base_url) must start with 'https://' or 'http://'."
            )
        base_url = base_url.rstrip("/")

    fallback_repo = (
        _clean_env(env_map, "REPORT_FALLBACK_REPO")
        or _clean_env(env_map, "GITHUB_REPOSITORY")
        or (
            str(report_raw.get("fallback_repo")).strip()
            if report_raw.get("fallback_repo")
            else None
        )
    )
    if fallback_repo is not None and not REPO_PATTERN.match(fallback_repo):
        raise ConfigError(
            f"report.fallback_repo '{fallback_repo}' is invalid; expected 'owner/repo'."
        )

    branch = (
        _clean_env(env_map, "REPORT_BRANCH")
        or str(report_raw.get("branch") or "main").strip()
    )
    if not branch:
        raise ConfigError("Field 'report.branch' must be non-empty.")

    return ReportConfig(
        enabled=enabled,
        output_dir=Path(output_dir_raw),
        base_url=base_url,
        fallback_repo=fallback_repo,
        branch=branch,
    )


def load_config(
    config_path: Path | str,
    *,
    env: Mapping[str, str] | None = None,
    load_dotenv_file: bool = True,
    state_file_override: Path | str | None = None,
    poll_interval_override: int | None = None,
) -> AppConfig:
    """Load and validate application configuration from YAML and environment variables."""
    if load_dotenv_file and env is None:
        dotenv_path = find_dotenv(usecwd=True)
        if dotenv_path:
            load_dotenv(dotenv_path=dotenv_path, override=False)

    env_map: Mapping[str, str] = os.environ if env is None else env
    path = Path(config_path)
    if not path.is_file():
        raise ConfigError(f"Configuration file not found: {path}")

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError(f"Configuration root in {path} must be a YAML mapping.")

    poll_interval_raw = (
        poll_interval_override
        if poll_interval_override is not None
        else raw.get("poll_interval_seconds", 60)
    )
    poll_interval_seconds = _require_int(poll_interval_raw, "poll_interval_seconds", minimum=5)
    request_timeout_seconds = _require_positive_number(
        raw.get("request_timeout_seconds", 15), "request_timeout_seconds"
    )

    tz_name = str(raw.get("timezone", "Asia/Shanghai")).strip()
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        raise ConfigError(f"Invalid timezone '{tz_name}': {exc}") from exc

    state_file_raw = (
        state_file_override
        if state_file_override is not None
        else raw.get("state_file", "data/state.json")
    )
    if not isinstance(state_file_raw, (str, Path)) or not str(state_file_raw).strip():
        raise ConfigError("Field 'state_file' must be a non-empty path.")
    state_file = Path(str(state_file_raw).strip())

    # Card configuration
    card_raw = raw.get("card") or {}
    if not isinstance(card_raw, dict):
        raise ConfigError("Field 'card' must be a YAML mapping.")
    card = CardConfig(
        max_body_chars=_require_int(
            card_raw.get("max_body_chars", 1500), "card.max_body_chars", minimum=100
        ),
        max_body_lines=_require_int(
            card_raw.get("max_body_lines", 25), "card.max_body_lines", minimum=1
        ),
        keyword_prefix=str(card_raw.get("keyword_prefix", "") or "").strip(),
    )

    # Defaults
    defaults_raw = raw.get("defaults") or {}
    if not isinstance(defaults_raw, dict):
        raise ConfigError("Field 'defaults' must be a YAML mapping.")
    default_include_prerelease = _require_bool(
        defaults_raw.get("include_prerelease", True),
        "defaults.include_prerelease",
    )

    # Repositories
    repos_raw = raw.get("repos")
    if not isinstance(repos_raw, list) or not repos_raw:
        raise ConfigError("Field 'repos' must be a non-empty list.")

    seen_repos: set[str] = set()
    repo_configs: list[RepoConfig] = []
    for idx, entry in enumerate(repos_raw):
        if isinstance(entry, str):
            entry = {"repo": entry}
        if not isinstance(entry, dict):
            raise ConfigError(f"repos[{idx}] must be a mapping or 'owner/repo' string.")

        repo_name = str(entry.get("repo", "")).strip()
        if not REPO_PATTERN.match(repo_name):
            raise ConfigError(
                f"repos[{idx}].repo '{repo_name}' is invalid; expected format 'owner/repo'."
            )
        normalized_key = repo_name.lower()
        if normalized_key in seen_repos:
            raise ConfigError(f"Duplicate repository configured: '{repo_name}'.")
        seen_repos.add(normalized_key)

        display_name = str(entry.get("display_name") or repo_name).strip()
        header_color = str(entry.get("header_color", "blue")).strip().lower()
        if header_color not in VALID_HEADER_COLORS:
            raise ConfigError(
                f"repos[{idx}].header_color '{header_color}' is invalid; "
                f"supported values: {', '.join(sorted(VALID_HEADER_COLORS))}."
            )

        include_prerelease = _require_bool(
            entry.get("include_prerelease", default_include_prerelease),
            f"repos[{idx}].include_prerelease",
        )
        domain_context = str(entry.get("domain_context") or "").strip()
        slug = str(entry.get("slug") or "").strip()
        repo_configs.append(
            RepoConfig(
                repo=repo_name,
                display_name=display_name,
                header_color=header_color,
                include_prerelease=include_prerelease,
                domain_context=domain_context,
                slug=slug,
            )
        )

    llm_config = _load_llm_config(raw, env_map)
    report_config = _load_report_config(raw, env_map)

    webhook_url = _clean_env(env_map, "FEISHU_WEBHOOK_URL")
    if webhook_url is not None and not webhook_url.startswith(("https://", "http://")):
        raise ConfigError("FEISHU_WEBHOOK_URL must start with 'https://' or 'http://'.")

    return AppConfig(
        poll_interval_seconds=poll_interval_seconds,
        request_timeout_seconds=request_timeout_seconds,
        timezone=tz_name,
        state_file=state_file,
        card=card,
        repos=tuple(repo_configs),
        llm=llm_config,
        report=report_config,
        feishu_webhook_url=webhook_url,
        feishu_webhook_secret=_clean_env(env_map, "FEISHU_WEBHOOK_SECRET"),
        github_token=_clean_env(env_map, "GITHUB_TOKEN"),
    )
