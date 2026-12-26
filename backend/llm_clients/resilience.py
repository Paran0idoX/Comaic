"""LLM 调用错误分级、Retry-After 解析、可中断指数退避与取消令牌作用域。"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from enum import Enum
import random
from typing import Any, Iterator

from pydantic import ValidationError


class LLMErrorCategory(str, Enum):
    """LLM 调用失败分类：决定立即中止、退避重试还是结构化反馈纠偏。"""

    CANCELLED = "cancelled"
    PERMANENT = "permanent"
    RATE_LIMITED = "rate_limited"
    TRANSIENT = "transient"
    VALIDATION = "validation"


_PERMANENT_STATUS_CODES = frozenset({400, 401, 403, 404, 413, 422})
_TRANSIENT_STATUS_CODES = frozenset({408, 409, 500, 502, 503, 504})
_PERMANENT_CLASS_NAMES = frozenset(
    {
        "AuthenticationError",
        "PermissionDeniedError",
        "NotFoundError",
        "BadRequestError",
        "UnprocessableEntityError",
        "InvalidRequestError",
    }
)
_RATE_LIMIT_CLASS_NAMES = frozenset({"RateLimitError", "TooManyRequestsError"})
_TRANSIENT_CLASS_NAMES = frozenset(
    {
        "APITimeoutError",
        "APIConnectionError",
        "InternalServerError",
        "ServiceUnavailableError",
        "TimeoutException",
        "ReadTimeout",
        "ConnectTimeout",
        "WriteTimeout",
        "PoolTimeout",
        "ConnectError",
        "ReadError",
        "WriteError",
        "RemoteProtocolError",
        "NetworkError",
        "TransportError",
        "OverloadedError",
    }
)


def _iter_exception_chain(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def extract_http_status_code(exc: BaseException) -> int | None:
    """从异常或其原因链中提取 HTTP 状态码（兼容 OpenAI/Anthropic/httpx）。"""

    for item in _iter_exception_chain(exc):
        for attr in ("status_code", "http_status"):
            raw = getattr(item, attr, None)
            if isinstance(raw, int) and not isinstance(raw, bool):
                return raw
        response = getattr(item, "response", None)
        if response is not None:
            raw = getattr(response, "status_code", None)
            if isinstance(raw, int) and not isinstance(raw, bool):
                return raw
    return None


def extract_retry_after_seconds(
    exc: BaseException,
    *,
    min_delay: float = 0.1,
    max_delay: float = 60.0,
) -> float | None:
    """解析服务端返回的 retry-after-ms / retry-after 响应头并做上下界钳位。"""

    for item in _iter_exception_chain(exc):
        response = getattr(item, "response", None)
        headers = getattr(response, "headers", None) if response is not None else None
        if headers is None:
            continue
        get_header = getattr(headers, "get", None)
        if not callable(get_header):
            continue

        raw_ms = get_header("retry-after-ms") or get_header("Retry-After-Ms")
        if raw_ms is not None:
            try:
                seconds = float(str(raw_ms).strip()) / 1000.0
                if seconds > 0:
                    return max(min_delay, min(max_delay, seconds))
            except ValueError:
                pass

        raw_sec = get_header("retry-after") or get_header("Retry-After")
        if raw_sec is not None:
            text = str(raw_sec).strip()
            try:
                seconds = float(text)
                if seconds > 0:
                    return max(min_delay, min(max_delay, seconds))
            except ValueError:
                try:
                    dt = parsedate_to_datetime(text)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    delta = (dt - datetime.now(timezone.utc)).total_seconds()
                    if delta > 0:
                        return max(min_delay, min(max_delay, delta))
                except (TypeError, ValueError, OverflowError):
                    pass
    return None


def classify_llm_error(
    exc: BaseException,
    *,
    validation_error_types: tuple[type[BaseException], ...] = (),
) -> LLMErrorCategory:
    """对 LLM 调用异常做精确分级，供重试、退避与并发降速决策使用。"""

    for item in _iter_exception_chain(exc):
        if isinstance(item, asyncio.CancelledError):
            return LLMErrorCategory.CANCELLED
        if type(item).__name__ == "JobCancelledError":
            return LLMErrorCategory.CANCELLED

    if validation_error_types and isinstance(exc, validation_error_types):
        return LLMErrorCategory.VALIDATION
    if isinstance(exc, (ValidationError, ValueError, TypeError)):
        return LLMErrorCategory.VALIDATION

    status_code = extract_http_status_code(exc)
    if status_code == 429:
        return LLMErrorCategory.RATE_LIMITED
    if status_code in _PERMANENT_STATUS_CODES:
        return LLMErrorCategory.PERMANENT
    if status_code in _TRANSIENT_STATUS_CODES or (
        status_code is not None and status_code >= 500
    ):
        return LLMErrorCategory.TRANSIENT

    for item in _iter_exception_chain(exc):
        name = type(item).__name__
        module = (type(item).__module__ or "").lower()
        if name in _RATE_LIMIT_CLASS_NAMES or "RateLimit" in name:
            return LLMErrorCategory.RATE_LIMITED
        if name in _PERMANENT_CLASS_NAMES:
            return LLMErrorCategory.PERMANENT
        if isinstance(item, (TimeoutError, ConnectionError)) or name in _TRANSIENT_CLASS_NAMES:
            return LLMErrorCategory.TRANSIENT
        if module.startswith(
            ("openai", "anthropic", "httpx", "httpcore", "urllib3", "aiohttp", "google.api_core")
        ):
            return LLMErrorCategory.TRANSIENT

    # 无状态码且不属于网络/模型传输库的本地异常直接 fail-fast，避免代码 bug 空等退避。
    return LLMErrorCategory.PERMANENT


def compute_backoff_seconds(
    attempt: int,
    *,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    min_delay: float = 0.25,
    retry_after: float | None = None,
    jitter: bool = True,
) -> float:
    """Full-Jitter 指数退避，若服务端提供 Retry-After 则以服务端建议为下限。"""

    exp = max(0, int(attempt) - 1)
    cap = min(max_delay, base_delay * (2**exp))
    if jitter:
        delay = random.uniform(min(min_delay, cap), cap)
    else:
        delay = cap
    if retry_after is not None:
        delay = max(delay, min(max_delay, retry_after))
    return max(0.0, min(max_delay, delay))


async def sleep_with_cancel(
    seconds: float,
    cancel_token: asyncio.Event | None = None,
) -> None:
    """可被协作取消令牌秒级打断的异步退避等待。"""

    if seconds <= 0:
        if cancel_token is not None and cancel_token.is_set():
            raise asyncio.CancelledError("Backoff cancelled before sleep")
        return
    if cancel_token is None:
        await asyncio.sleep(seconds)
        return
    if cancel_token.is_set():
        raise asyncio.CancelledError("Backoff cancelled before sleep")
    with suppress(asyncio.TimeoutError):
        await asyncio.wait_for(cancel_token.wait(), timeout=seconds)
    if cancel_token.is_set():
        raise asyncio.CancelledError("Backoff interrupted by cancel_token")


_CURRENT_CANCEL_TOKEN: ContextVar[asyncio.Event | None] = ContextVar(
    "comaic_llm_cancel_token", default=None
)


def current_cancel_token() -> asyncio.Event | None:
    return _CURRENT_CANCEL_TOKEN.get()


@contextmanager
def cancel_token_scope(
    cancel_token: asyncio.Event | None,
) -> Iterator[asyncio.Event | None]:
    token = _CURRENT_CANCEL_TOKEN.set(cancel_token)
    try:
        yield cancel_token
    finally:
        _CURRENT_CANCEL_TOKEN.reset(token)
