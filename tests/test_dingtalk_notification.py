"""Offline coverage for signed, redacted DingTalk delivery."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any
from unittest.mock import patch
from urllib.error import URLError
from urllib.parse import quote

from mystery_quant.notify.dingtalk import send_markdown, signed_webhook


def test_signed_webhook_uses_source_robot_signature() -> None:
    digest = hmac.new(b"secret", b"123\nsecret", hashlib.sha256).digest()
    expected = quote(base64.b64encode(digest))
    assert signed_webhook("https://example.test/robot?access_token=key", "secret", 123).endswith(
        f"&timestamp=123&sign={expected}"
    )


def test_delivery_and_rejection_never_return_credentials() -> None:
    class FakeResponse:
        def __init__(self, body: dict[str, Any]) -> None:
            self.body = body

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self, *_args: object) -> bytes:
            return json.dumps(self.body).encode("utf-8")

    with patch(
        "mystery_quant.notify.dingtalk.urlopen", return_value=FakeResponse({"errcode": 0})
    ) as post:
        result = send_markdown(
            "https://example.test/robot?access_token=private", "secret", "标题", "正文"
        )
    assert result.sent
    assert json.loads(post.call_args.args[0].data)["markdown"]["text"] == "正文"

    with patch("mystery_quant.notify.dingtalk.urlopen", side_effect=URLError("private")):
        result = send_markdown(
            "https://example.test/robot?access_token=private", "secret", "T", "M"
        )
    assert not result.sent
    assert "private" not in repr(result)
    assert send_markdown(None, None, "T", "M").reason == "not_configured"
