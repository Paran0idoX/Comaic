"""基于滑动窗口请求健康度的自适应并发控制器（兼容 async with Semaphore 接口）。"""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import time
from typing import Any, Callable, Iterator


logger = logging.getLogger(__name__)


class AdaptiveConcurrencyController:
    """在限流或延迟飙升时自动降并发、稳定后平滑恢复的异步并发门控。"""

    def __init__(
        self,
        max_concurrency: int,
        *,
        min_concurrency: int = 1,
        window_seconds: float = 30.0,
        cooldown_seconds: float = 15.0,
        min_samples_for_tune: int = 4,
        rate_limit_ratio_threshold: float = 0.15,
        transient_error_ratio_threshold: float = 0.25,
        high_latency_seconds: float = 20.0,
        recover_latency_seconds: float = 8.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_concurrency = max(1, int(max_concurrency))
        self.min_concurrency = max(1, min(self.max_concurrency, int(min_concurrency)))
        self._current_limit = self.max_concurrency
        self._in_flight = 0
        self._window_seconds = max(1.0, float(window_seconds))
        self._cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._min_samples = max(1, int(min_samples_for_tune))
        self._rate_limit_threshold = float(rate_limit_ratio_threshold)
        self._transient_threshold = float(transient_error_ratio_threshold)
        self._high_latency = float(high_latency_seconds)
        self._recover_latency = float(recover_latency_seconds)
        self._clock = clock

        self._condition: asyncio.Condition | None = None
        self._samples: deque[tuple[float, float, bool, bool]] = deque()
        self._consecutive_rate_limits = 0
        self._last_scale_down_at = -1e9
        self._last_scale_up_at = -1e9
        self._scale_down_count = 0
        self._scale_up_count = 0
        self._rate_limited_total = 0
        self._transient_error_total = 0

    def _get_condition(self) -> asyncio.Condition:
        if self._condition is None:
            self._condition = asyncio.Condition()
        return self._condition

    @property
    def current_limit(self) -> int:
        return self._current_limit

    @property
    def in_flight(self) -> int:
        return self._in_flight

    @property
    def _value(self) -> int:
        """兼容 asyncio.Semaphore._value 只读检查，反映当前剩余可用并发槽位。"""
        return max(0, self._current_limit - self._in_flight)

    async def acquire(self) -> bool:
        cond = self._get_condition()
        async with cond:
            await cond.wait_for(lambda: self._in_flight < self._current_limit)
            self._in_flight += 1
            return True

    def release(self) -> None:
        if self._in_flight > 0:
            self._in_flight -= 1
        cond = self._condition
        if cond is not None:
            # release 可能从同步上下文调用；安全调度唤醒等待协程。
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            loop.create_task(self._notify_waiters(1))

    async def _release_async(self) -> None:
        cond = self._get_condition()
        async with cond:
            if self._in_flight > 0:
                self._in_flight -= 1
            if self._in_flight < self._current_limit:
                cond.notify(1)

    async def _notify_waiters(self, count: int) -> None:
        cond = self._condition
        if cond is None:
            return
        async with cond:
            cond.notify(count)

    async def __aenter__(self) -> "AdaptiveConcurrencyController":
        await self.acquire()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        del exc_type, exc, tb
        await self._release_async()

    def record_outcome(
        self,
        latency_seconds: float,
        *,
        rate_limited: bool = False,
        transient_error: bool = False,
    ) -> int:
        """记录单次请求结果并动态调整有效并发上限，返回调整后的 current_limit。"""

        now = self._clock()
        self._samples.append((now, max(0.0, float(latency_seconds)), rate_limited, transient_error))
        self._prune(now)

        if rate_limited:
            self._rate_limited_total += 1
            self._consecutive_rate_limits += 1
        else:
            self._consecutive_rate_limits = 0
        if transient_error:
            self._transient_error_total += 1

        previous = self._current_limit
        sample_count = len(self._samples)
        rl_ratio = sum(1 for item in self._samples if item[2]) / sample_count
        tr_ratio = sum(1 for item in self._samples if item[3]) / sample_count
        avg_latency = sum(item[1] for item in self._samples) / sample_count

        should_scale_down = False
        sample_unhealthy = (
            rate_limited
            or transient_error
            or latency_seconds >= self._high_latency
        )
        if sample_unhealthy:
            if self._consecutive_rate_limits >= 2:
                should_scale_down = True
            elif (
                sample_count >= self._min_samples
                and (now - self._last_scale_down_at) >= min(5.0, self._cooldown_seconds)
                and (
                    rl_ratio >= self._rate_limit_threshold
                    or tr_ratio >= self._transient_threshold
                    or avg_latency >= self._high_latency
                )
            ):
                should_scale_down = True

        if should_scale_down and self._current_limit > self.min_concurrency:
            step = max(1, self._current_limit // 4) if rate_limited else 1
            self._current_limit = max(self.min_concurrency, self._current_limit - step)
            self._last_scale_down_at = now
            self._scale_down_count += 1
            self._consecutive_rate_limits = 0
            logger.info(
                "Adaptive concurrency scaled down %s -> %s (samples=%s rl_ratio=%.2f tr_ratio=%.2f avg_latency=%.2fs)",
                previous,
                self._current_limit,
                sample_count,
                rl_ratio,
                tr_ratio,
                avg_latency,
            )
            return self._current_limit

        can_scale_up = (
            not rate_limited
            and not transient_error
            and self._current_limit < self.max_concurrency
            and sample_count >= self._min_samples
            and (now - self._last_scale_down_at) >= self._cooldown_seconds
            and (now - self._last_scale_up_at) >= self._cooldown_seconds
            and rl_ratio <= 0.05
            and tr_ratio <= 0.05
            and avg_latency <= self._recover_latency
        )
        if can_scale_up:
            self._current_limit = min(self.max_concurrency, self._current_limit + 1)
            self._last_scale_up_at = now
            self._scale_up_count += 1
            logger.info(
                "Adaptive concurrency scaled up %s -> %s (samples=%s avg_latency=%.2fs)",
                previous,
                self._current_limit,
                sample_count,
                avg_latency,
            )
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                pass
            else:
                loop.create_task(self._notify_waiters(1))

        return self._current_limit

    def _prune(self, now: float) -> None:
        cutoff = now - self._window_seconds
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()

    def snapshot(self) -> dict[str, Any]:
        return {
            "max_concurrency": self.max_concurrency,
            "min_concurrency": self.min_concurrency,
            "current_limit": self._current_limit,
            "in_flight": self._in_flight,
            "rate_limited_total": self._rate_limited_total,
            "transient_error_total": self._transient_error_total,
            "scale_down_count": self._scale_down_count,
            "scale_up_count": self._scale_up_count,
        }


_ACTIVE_CONCURRENCY_CONTROLLER: ContextVar[AdaptiveConcurrencyController | None] = (
    ContextVar("comaic_llm_concurrency_controller", default=None)
)


def active_concurrency_controller() -> AdaptiveConcurrencyController | None:
    return _ACTIVE_CONCURRENCY_CONTROLLER.get()


@contextmanager
def concurrency_controller_scope(
    controller: AdaptiveConcurrencyController | None,
) -> Iterator[AdaptiveConcurrencyController | None]:
    token = _ACTIVE_CONCURRENCY_CONTROLLER.set(controller)
    try:
        yield controller
    finally:
        _ACTIVE_CONCURRENCY_CONTROLLER.reset(token)
