"""Tests for Feishu Custom Bot Webhook client, signature, and retries."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import httpx
import pytest

from infer_release_watcher.feishu_client import (
    FeishuClient,
    FeishuWebhookError,
    generate_feishu_sign,
)


def test_generate_feishu_sign_matches_official_spec() -> None:
    timestamp = "1700000000"
    secret = "my-feishu-secret"
    expected = base64.b64encode(
        hmac.new(f"{timestamp}\n{secret}".encode(), msg=b"", digestmod=hashlib.sha256).digest()
    ).decode()
    assert generate_feishu_sign(timestamp, secret) == expected


def test_send_card_with_signature_success() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"code": 0, "msg": "success", "data": {}})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    feishu = FeishuClient(
        "https://open.feishu.cn/open-apis/bot/v2/hook/abc",
        secret="secret123",
        client=http_client,
        time_fn=lambda: 1700000000.0,
    )
    resp = feishu.send_card({"header": {"title": {"tag": "plain_text", "content": "hi"}}})
    assert resp["code"] == 0

    body = captured["body"]
    assert isinstance(body, dict)
    assert body["msg_type"] == "interactive"
    assert body["timestamp"] == "1700000000"
    assert body["sign"] == generate_feishu_sign("1700000000", "secret123")


def test_send_card_retries_on_500_then_succeeds() -> None:
    attempts = {"count": 0}
    sleeps: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(200, json={"StatusCode": 0, "StatusMessage": "success"})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    feishu = FeishuClient(
        "https://open.feishu.cn/open-apis/bot/v2/hook/abc",
        client=http_client,
        sleep_fn=sleeps.append,
    )
    resp = feishu.send_card({"elements": []})
    assert resp["StatusCode"] == 0
    assert attempts["count"] == 2
    assert sleeps == [2.0]


def test_send_card_raises_on_feishu_signature_error() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 19021, "msg": "sign match fail"})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    feishu = FeishuClient(
        "https://open.feishu.cn/open-apis/bot/v2/hook/abc",
        secret="wrong",
        client=http_client,
    )
    with pytest.raises(FeishuWebhookError, match="19021"):
        feishu.send_card({"elements": []})
