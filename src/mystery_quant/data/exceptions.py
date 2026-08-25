"""数据层异常。"""

from __future__ import annotations

from typing import Literal, TypeAlias

ProviderErrorCategory: TypeAlias = Literal[
    "permission",
    "rate_limit",
    "invalid_request",
    "transport",
    "provider",
    "unknown",
]


class DataError(Exception):
    """数据层异常基类。"""


class DataConfigurationError(DataError):
    """数据层配置无效或不完整。"""


class SyncError(DataError):
    """数据同步失败。"""

    def __init__(
        self,
        message: str,
        *,
        provider_error_category: ProviderErrorCategory | None = None,
    ) -> None:
        super().__init__(message)
        self.provider_error_category = provider_error_category


class PaginationError(SyncError):
    """分页协议失败。"""


def classify_provider_exception(exc: BaseException) -> ProviderErrorCategory:
    """Classify provider failures while keeping the original text in memory only."""
    if isinstance(exc, SyncError) and exc.provider_error_category is not None:
        return exc.provider_error_category
    if isinstance(exc, PermissionError):
        return "permission"
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return "transport"

    message = str(exc).casefold()
    text = f"{type(exc).__name__} {message}".casefold()
    if any(
        marker in text
        for marker in (
            "permission",
            "forbidden",
            "unauthor",
            "access denied",
            "token",
            "权限",
            "无权限",
            "未授权",
            "授权",
        )
    ):
        return "permission"
    if any(
        marker in text
        for marker in (
            "rate limit",
            "ratelimit",
            "too many requests",
            "quota",
            "频率",
            "限流",
            "请求过于频繁",
            "积分不足",
        )
    ):
        return "rate_limit"
    if any(
        marker in text
        for marker in (
            "invalid",
            "bad request",
            "invalid argument",
            "parameter",
            "field",
            "参数错误",
            "字段错误",
            "请求参数",
            "请求格式",
        )
    ):
        return "invalid_request"
    if any(
        marker in text
        for marker in (
            "timeout",
            "timed out",
            "connection",
            "network",
            "transport",
            "socket",
            "ssl",
            "gateway",
            "dns",
            "网络",
            "连接",
            "超时",
        )
    ):
        return "transport"
    if message.strip():
        return "provider"
    return "unknown"
