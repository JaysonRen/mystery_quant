"""Send explicit DingTalk robot messages without exposing webhook credentials."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


@dataclass(frozen=True)
class NotificationResult:
    """Report the outcome of one robot message without storing response secrets."""

    sent: bool
    reason: str | None = None


def signed_webhook(webhook: str, secret: str, timestamp_ms: int) -> str:
    """Apply the DingTalk HMAC-SHA256 timestamp signature to a webhook URL.

    Args:
        webhook: Robot URL from the local environment.
        secret: Optional robot signing secret from the local environment.
        timestamp_ms: Unix timestamp in milliseconds.

    Returns:
        The URL with a timestamp and signature when a secret is configured.
    """
    if not secret:
        return webhook
    signature = hmac.new(
        secret.encode("utf-8"),
        f"{timestamp_ms}\n{secret}".encode(),
        hashlib.sha256,
    ).digest()
    separator = "&" if "?" in webhook else "?"
    return f"{webhook}{separator}timestamp={timestamp_ms}&sign={quote(base64.b64encode(signature))}"


def send_markdown(
    webhook: str | None,
    secret: str | None,
    title: str,
    content: str,
    *,
    timeout_seconds: float = 15.0,
) -> NotificationResult:
    """Send a Markdown message on explicit request, returning a redacted outcome.

    Args:
        webhook: Robot webhook; an empty value skips delivery.
        secret: Optional signing secret.
        title: Message title.
        content: Markdown body.
        timeout_seconds: HTTP timeout.

    Returns:
        Delivery result, without a webhook, response body, or exception text.
    """
    if not webhook:
        return NotificationResult(False, "not_configured")
    if not title.strip() or not content.strip():
        return NotificationResult(False, "empty_message")
    payload = {"msgtype": "markdown", "markdown": {"title": title, "text": content}}
    request = Request(
        signed_webhook(webhook, secret or "", int(time.time() * 1000)),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            data: Any = json.load(response)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        return NotificationResult(False, "delivery_failed")
    if not isinstance(data, dict) or data.get("errcode") != 0:
        return NotificationResult(False, "api_rejected")
    return NotificationResult(True)
