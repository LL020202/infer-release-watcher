"""Feishu Custom Bot Webhook client with optional HMAC-SHA256 signing and retries."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time
from typing import Any, Callable

import httpx

logger = logging.getLogger(__name__)

RETRYABLE_HTTP_STATUS = frozenset({429, 500, 502, 503, 504})
RETRYABLE_FEISHU_CODES = frozenset({11232, 9499})


class FeishuWebhookError(RuntimeError):
    """Raised when sending a message to Feishu Webhook fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        api_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.api_code = api_code


def generate_feishu_sign(timestamp: str, secret: str) -> str:
    """Compute Feishu custom bot webhook signature.

    Per Feishu documentation, HMAC-SHA256 uses `f"{timestamp}\\n{secret}"`
    as the key and signs an empty message `b""`, then Base64-encodes the digest.
    """
    string_to_sign = f"{timestamp}\n{secret}"
    hmac_code = hmac.new(
        string_to_sign.encode("utf-8"),
        msg=b"",
        digestmod=hashlib.sha256,
    ).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


def _is_feishu_success(data: dict[str, Any]) -> bool:
    if "code" in data:
        return data.get("code") == 0
    if "StatusCode" in data:
        return data.get("StatusCode") == 0
    return False


def _extract_feishu_error(data: dict[str, Any]) -> tuple[int | None, str]:
    if "code" in data:
        code = data.get("code")
        msg = str(data.get("msg") or "unknown error")
        return (int(code) if isinstance(code, int) else None, msg)
    if "StatusCode" in data:
        code = data.get("StatusCode")
        msg = str(data.get("StatusMessage") or "unknown error")
        return (int(code) if isinstance(code, int) else None, msg)
    return (None, str(data))


class FeishuClient:
    """Client for delivering Interactive Cards to a Feishu Custom Bot Webhook."""

    def __init__(
        self,
        webhook_url: str,
        *,
        secret: str | None = None,
        timeout: float = 15.0,
        max_retries: int = 3,
        client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        time_fn: Callable[[], float] = time.time,
    ) -> None:
        self._webhook_url = webhook_url
        self._secret = secret
        self._max_retries = max_retries
        self._sleep = sleep_fn
        self._time = time_fn
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> FeishuClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def build_payload(self, card: dict[str, Any]) -> dict[str, Any]:
        """Wrap a card object with optional Feishu signature fields."""
        payload: dict[str, Any] = {
            "msg_type": "interactive",
            "card": card,
        }
        if self._secret:
            timestamp = str(int(self._time()))
            payload["timestamp"] = timestamp
            payload["sign"] = generate_feishu_sign(timestamp, self._secret)
        return payload

    def send_card(self, card: dict[str, Any]) -> dict[str, Any]:
        """Send an interactive card to the configured Feishu webhook with retries."""
        last_error: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            payload = self.build_payload(card)
            try:
                response = self._client.post(
                    self._webhook_url,
                    json=payload,
                    headers={"Content-Type": "application/json; charset=utf-8"},
                )
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < self._max_retries:
                    delay = float(2**attempt)
                    logger.warning(
                        "Feishu network error (attempt %d/%d): %s; retrying in %.1fs",
                        attempt,
                        self._max_retries,
                        exc,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                raise FeishuWebhookError(f"Feishu webhook request failed: {exc}") from exc

            if response.status_code in RETRYABLE_HTTP_STATUS and attempt < self._max_retries:
                delay = float(2**attempt)
                logger.warning(
                    "Feishu returned HTTP %d (attempt %d/%d); retrying in %.1fs",
                    response.status_code,
                    attempt,
                    self._max_retries,
                    delay,
                )
                self._sleep(delay)
                continue

            if response.status_code != 200:
                raise FeishuWebhookError(
                    f"Feishu webhook HTTP {response.status_code}: {response.text[:300].strip()}",
                    status_code=response.status_code,
                )

            try:
                data = response.json()
            except ValueError as exc:
                raise FeishuWebhookError(
                    f"Invalid JSON response from Feishu webhook: {exc}",
                    status_code=response.status_code,
                ) from exc

            if not isinstance(data, dict):
                raise FeishuWebhookError(
                    f"Unexpected Feishu response payload: {data!r}",
                    status_code=response.status_code,
                )

            if _is_feishu_success(data):
                return data

            api_code, api_msg = _extract_feishu_error(data)
            if api_code in RETRYABLE_FEISHU_CODES and attempt < self._max_retries:
                delay = float(2**attempt)
                logger.warning(
                    "Feishu transient error code=%s msg=%s (attempt %d/%d); retrying in %.1fs",
                    api_code,
                    api_msg,
                    attempt,
                    self._max_retries,
                    delay,
                )
                self._sleep(delay)
                continue

            raise FeishuWebhookError(
                f"Feishu API error (code={api_code}): {api_msg}",
                status_code=response.status_code,
                api_code=api_code,
            )

        raise FeishuWebhookError(f"Feishu webhook failed after retries: {last_error}")
