"""LLM-powered release summarizer supporting Gemini native and OpenAI-compatible APIs."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from .models import LLMConfig, Release, ReleaseSummary, RepoConfig, SummaryItem

logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL | re.IGNORECASE)

SYSTEM_PROMPT = """你是一位资深的 LLM 推理基础设施架构师（专精 vLLM、SGLang、NVIDIA Dynamo、
GPU Kernel、KV Cache、分布式推理与在线 Serving 运维）。
你的任务是阅读开源推理框架的 GitHub Release Notes（以及可能附带的 Compare Commit 摘要），
为工程团队提炼高信噪比的**中文技术变更解读**。

核心要求：
1. **重工程价值，拒绝流水账翻译**：不要逐条翻译 PR 标题，也不要堆砌琐碎的文档/CI/测试改动或
   无意义的 PR 编号；将同类改动归并提炼为清晰的架构/性能/运维结论。
2. **保留硬核技术细节**：务必保留具体的性能提升指标、新支持的模型名称、量化格式（FP8/FP4/INT4）、
   算子/引擎组件（FlashInfer/DeepEP/RadixAttention/NIXL/V1 Engine）、硬件架构
   （Blackwell/Hopper/ROCm）以及依赖版本跃迁（Python/CUDA/PyTorch/Transformers 等）。
3. **显式预警破坏性变更**：任何 API/CLI 参数废弃或移除、默认行为变化、CUDA/Python/镜像升级、
   迁移步骤，必须单独放入 `breaking_changes`，便于研发评估上线风险。
4. **严格忠于原文**：不得编造原文或 Commit 中未提及的功能或性能数据；若某个分类没有实质内容，
   对应数组返回空数组 `[]`。
5. **输出精炼紧凑**：必须返回严格符合 Schema 的 JSON 对象（中文表述，专业术语保留英文原文）。
   - `tldr`：不超过 85 字，一句话定性本版本最核心的变化。
   - `upgrade_advice`：只能是以下三者之一：`建议重点关注`、`按需升级`、`例行修复`。
   - `upgrade_reason`：不超过 65 字，说明给出该建议的核心依据。
   - `optimizations`：最多 5 条（性能、算子、调度、内存/KV Cache、分布式/P-D 分离、硬件后端优化）。
   - `new_features`：最多 5 条（新模型、多模态、量化、API/协议、生态与运维新能力）。
   - `breaking_changes`：最多 5 条（破坏性变更、废弃项、关键基础镜像/依赖升级）。
   - `notable_fixes`：最多 4 条（影响稳定性、精度、OOM、死锁或分布式通信的高价值修复）。
"""

SUMMARY_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "tldr": {
            "type": "string",
            "description": "一句话定性本次发布最核心的变化（中文，<=85字）",
        },
        "upgrade_advice": {
            "type": "string",
            "enum": ["建议重点关注", "按需升级", "例行修复"],
            "description": "升级优先级建议",
        },
        "upgrade_reason": {
            "type": "string",
            "description": "给出该升级建议的简明工程依据（中文，<=65字）",
        },
        "optimizations": {
            "type": "array",
            "description": "性能、引擎、算子、调度、并行、硬件等核心优化（最多5条）",
            "items": {
                "type": "object",
                "properties": {
                    "area": {
                        "type": "string",
                        "description": "所属子系统或维度，如 算子与性能 / 调度与KV缓存 / 硬件适配",
                    },
                    "detail": {"type": "string", "description": "具体优化内容与技术收益"},
                },
                "required": ["area", "detail"],
            },
        },
        "new_features": {
            "type": "array",
            "description": "新模型、多模态、量化、API、编排与生态新特性（最多5条）",
            "items": {
                "type": "object",
                "properties": {
                    "area": {
                        "type": "string",
                        "description": "特性维度，如 新模型支持 / 量化与多模态 / API与生态",
                    },
                    "detail": {"type": "string", "description": "具体新增能力"},
                },
                "required": ["area", "detail"],
            },
        },
        "breaking_changes": {
            "type": "array",
            "description": "破坏性变更、废弃参数、CUDA/Python/依赖或镜像大版本变动（无则空数组）",
            "items": {"type": "string"},
        },
        "notable_fixes": {
            "type": "array",
            "description": "影响线上稳定性、精度、OOM 或分布式通信的高价值修复（最多4条）",
            "items": {"type": "string"},
        },
    },
    "required": [
        "tldr",
        "upgrade_advice",
        "upgrade_reason",
        "optimizations",
        "new_features",
        "breaking_changes",
        "notable_fixes",
    ],
}


def resolve_api_format(config: LLMConfig) -> str:
    """Resolve effective API protocol ('gemini' or 'openai')."""
    if config.api_format in ("gemini", "openai"):
        return config.api_format
    lowered = config.base_url.lower()
    if "generativelanguage.googleapis.com" in lowered and "/openai" not in lowered:
        return "gemini"
    return "openai"


def build_user_prompt(
    repo_config: RepoConfig,
    release: Release,
    *,
    prev_tag: str | None = None,
    compare_context: str | None = None,
    max_input_chars: int = 180000,
) -> str:
    """Build the user message containing repo context, full release notes, and compare data."""
    rel_kind = "Pre-release (预发布)" if release.prerelease else "Official Release (正式版)"
    sections: list[str] = [
        f"项目仓库: {repo_config.repo} ({repo_config.display_name})",
        f"版本号: {release.tag_name}",
        f"版本标题: {release.display_title}",
        f"版本类型: {rel_kind}",
    ]
    if prev_tag:
        sections.append(f"上一版本: {prev_tag}")
    if repo_config.domain_context:
        sections.append(f"\n[框架架构关注重点]\n{repo_config.domain_context}")

    body = (release.body or "").strip()
    if len(body) > max_input_chars:
        body = (
            body[:max_input_chars].rstrip()
            + "\n\n[Note: Release notes truncated due to safety length limit.]"
        )
    sections.append(f"\n[GitHub Release Notes 原文]\n{body or '(正文为空)'}")

    if compare_context:
        sections.append(f"\n[补充上下文: GitHub Compare Commit 与模块变更统计]\n{compare_context}")

    sections.append(
        "\n请基于以上信息，严格按 JSON Schema 输出结构化的中文技术总结，不要输出额外说明文字。"
    )
    return "\n".join(sections)


def _strip_code_fence(text: str) -> str:
    stripped = text.strip()
    match = CODE_FENCE_RE.match(stripped)
    if match:
        return match.group(1).strip()
    return stripped


def _normalize_items(raw_items: Any, limit: int = 5) -> tuple[SummaryItem, ...]:
    if not isinstance(raw_items, list):
        return ()
    result: list[SummaryItem] = []
    for item in raw_items:
        if isinstance(item, dict):
            area = str(item.get("area") or "核心变更").strip()
            detail = str(item.get("detail") or "").strip()
            if detail:
                result.append(SummaryItem(area=area, detail=detail))
        elif isinstance(item, str) and item.strip():
            result.append(SummaryItem(area="核心变更", detail=item.strip()))
        if len(result) >= limit:
            break
    return tuple(result)


def _normalize_str_list(raw_items: Any, limit: int = 5) -> tuple[str, ...]:
    if not isinstance(raw_items, list):
        return ()
    result: list[str] = []
    for item in raw_items:
        if isinstance(item, str):
            cleaned = item.strip()
            if cleaned:
                result.append(cleaned)
        elif isinstance(item, dict):
            detail = str(item.get("detail") or item.get("text") or "").strip()
            if detail:
                result.append(detail)
        if len(result) >= limit:
            break
    return tuple(result)


def parse_summary_json(raw_text: str, *, model_used: str) -> ReleaseSummary | None:
    """Parse and validate structured JSON returned by the LLM."""
    cleaned = _strip_code_fence(raw_text)
    if not cleaned:
        return None
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        # Attempt to salvage the outermost JSON object if extra text surrounded it.
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            return None
        try:
            data = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError:
            return None

    if not isinstance(data, dict):
        return None

    tldr = str(data.get("tldr") or "").strip()
    if not tldr:
        return None

    advice = str(data.get("upgrade_advice") or "按需升级").strip()
    if advice not in {"建议重点关注", "按需升级", "例行修复"}:
        advice = "按需升级"

    return ReleaseSummary(
        tldr=tldr,
        upgrade_advice=advice,
        upgrade_reason=str(data.get("upgrade_reason") or "").strip(),
        optimizations=_normalize_items(data.get("optimizations"), limit=5),
        new_features=_normalize_items(data.get("new_features"), limit=5),
        breaking_changes=_normalize_str_list(data.get("breaking_changes"), limit=5),
        notable_fixes=_normalize_str_list(data.get("notable_fixes"), limit=4),
        model_used=model_used,
    )


class ReleaseSummarizer:
    """Client that generates structured Chinese engineering summaries for GitHub Releases."""

    def __init__(
        self,
        config: LLMConfig,
        *,
        max_retries: int = 2,
        client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self._max_retries = max_retries
        self._sleep = sleep_fn
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=config.timeout_seconds)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> ReleaseSummarizer:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def summarize(
        self,
        repo_config: RepoConfig,
        release: Release,
        *,
        prev_tag: str | None = None,
        compare_context: str | None = None,
    ) -> ReleaseSummary | None:
        """Generate an AI summary for a release. Always returns None on failure (fail-open)."""
        if not self.config.enabled:
            return None
        if not self.config.api_key:
            logger.warning(
                "LLM_SUMMARY_ENABLED is true, but LLM_API_KEY is not set; "
                "skipping AI summary for %s %s.",
                repo_config.repo,
                release.tag_name,
            )
            return None

        if not (release.body or "").strip() and not compare_context:
            logger.info(
                "Release %s %s has empty body and no compare context; skipping AI summary.",
                repo_config.repo,
                release.tag_name,
            )
            return None

        user_prompt = build_user_prompt(
            repo_config,
            release,
            prev_tag=prev_tag,
            compare_context=compare_context,
            max_input_chars=self.config.max_input_chars,
        )
        protocol = resolve_api_format(self.config)

        for attempt in range(1, self._max_retries + 1):
            try:
                if protocol == "gemini":
                    raw_text = self._call_gemini(user_prompt)
                else:
                    raw_text = self._call_openai(user_prompt)
            except _RetryableLLMError as exc:
                if attempt < self._max_retries:
                    delay = float(2**attempt)
                    logger.warning(
                        "Transient LLM error for %s %s (attempt %d/%d): %s; retrying in %.1fs",
                        repo_config.repo,
                        release.tag_name,
                        attempt,
                        self._max_retries,
                        exc,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                logger.error(
                    "LLM summary failed after retries for %s %s: %s",
                    repo_config.repo,
                    release.tag_name,
                    exc,
                )
                return None
            except Exception as exc:
                logger.error(
                    "LLM summary failed for %s %s: %s",
                    repo_config.repo,
                    release.tag_name,
                    exc,
                )
                return None

            summary = parse_summary_json(raw_text, model_used=self.config.model)
            if summary is not None:
                return summary

            logger.error(
                "LLM returned unparseable summary JSON for %s %s (snippet=%r).",
                repo_config.repo,
                release.tag_name,
                raw_text[:300],
            )
            return None

        return None

    def _build_gemini_url(self) -> str:
        base = self.config.base_url.rstrip("/")
        if not base.endswith(("/v1beta", "/v1")):
            base = f"{base}/v1beta"
        model_path = (
            self.config.model
            if self.config.model.startswith("models/")
            else f"models/{self.config.model}"
        )
        return f"{base}/{model_path}:generateContent"

    def _call_gemini(self, user_prompt: str) -> str:
        assert self.config.api_key is not None
        url = self._build_gemini_url()
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "thinkingConfig": {
                    "thinkingLevel": self.config.thinking_level,
                },
                "responseMimeType": "application/json",
                "responseJsonSchema": SUMMARY_JSON_SCHEMA,
            },
        }
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.config.api_key,
        }
        data = self._post_json(url, headers=headers, payload=payload)

        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise RuntimeError(f"Gemini returned no candidates: {data!r}")

        content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list):
            raise RuntimeError(f"Gemini candidate missing content.parts: {candidates[0]!r}")

        text_chunks = [
            str(part["text"])
            for part in parts
            if isinstance(part, dict)
            and isinstance(part.get("text"), str)
            and not part.get("thought", False)
        ]
        if not text_chunks:
            raise RuntimeError("Gemini response contained no non-thought text parts.")
        return "\n".join(text_chunks)

    def _build_openai_url(self) -> str:
        base = self.config.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def _call_openai(self, user_prompt: str) -> str:
        assert self.config.api_key is not None
        url = self._build_openai_url()
        payload: dict[str, Any] = {
            "model": self.config.model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.config.api_key}",
        }
        data = self._post_json(url, headers=headers, payload=payload)

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise RuntimeError(f"OpenAI-compatible API returned no choices: {data!r}")

        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            chunks = [
                str(part.get("text"))
                for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            ]
            if chunks:
                return "\n".join(chunks)
        raise RuntimeError(f"OpenAI-compatible response missing text content: {choices[0]!r}")

    def _post_json(
        self,
        url: str,
        *,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            response = self._client.post(url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise _RetryableLLMError(f"Network error: {exc}") from exc

        if response.status_code in RETRYABLE_STATUS_CODES:
            raise _RetryableLLMError(
                f"HTTP {response.status_code}: {response.text[:300].strip()}"
            )
        if response.status_code != 200:
            raise RuntimeError(
                f"LLM API HTTP {response.status_code}: {response.text[:300].strip()}"
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise RuntimeError(f"Invalid JSON from LLM API: {exc}") from exc
        if not isinstance(data, dict):
            raise RuntimeError(f"Unexpected LLM API JSON root: {type(data).__name__}")
        return data


class _RetryableLLMError(RuntimeError):
    """Internal marker for transient LLM API errors eligible for retry."""
