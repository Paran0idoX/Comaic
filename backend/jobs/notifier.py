"""Job 事件唤醒抽象：默认提供跨线程/跨事件循环安全的进程内实现，后续可替换为 LISTEN/NOTIFY。"""

from __future__ import annotations

import asyncio
import threading
from typing import Protocol


class EventNotifier(Protocol):
    """通知 SSE 订阅者某个 Job 有新事件或状态变更。"""

    def current_version(self, job_id: int) -> int:
        """读取指定 Job 当前通知版本号，用于在查库前防止丢失唤醒。"""
        ...

    def notify(self, job_id: int) -> None:
        """唤醒所有等待该 Job 更新的订阅协程（线程安全）。"""
        ...

    async def wait(
        self,
        job_id: int,
        *,
        timeout: float = 2.0,
        since_version: int | None = None,
    ) -> bool:
        """等待新通知或超时返回；返回 True 表示被事件唤醒，False 表示超时。"""
        ...


class InMemoryEventNotifier:
    """进程内事件唤醒器：通过 call_soon_threadsafe 桥接后台 Lane 线程与 FastAPI 事件循环。"""

    _MAX_VERSION_ENTRIES = 10_000

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._versions: dict[int, int] = {}
        self._waiters: dict[int, set[tuple[asyncio.AbstractEventLoop, asyncio.Event]]] = {}

    def current_version(self, job_id: int) -> int:
        with self._lock:
            return self._versions.get(job_id, 0)

    def notify(self, job_id: int) -> None:
        with self._lock:
            next_version = self._versions.pop(job_id, 0) + 1
            self._versions[job_id] = next_version
            if len(self._versions) > self._MAX_VERSION_ENTRIES:
                # 仅清理没有活跃等待者的最旧版本号，防止长运行进程无限增长。
                stale_ids = [
                    key
                    for key in self._versions
                    if key != job_id and key not in self._waiters
                ]
                for key in stale_ids[: len(stale_ids) // 2 + 1]:
                    self._versions.pop(key, None)
            waiters = list(self._waiters.get(job_id, ()))

        for loop, event in waiters:
            if not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(event.set)
                except RuntimeError:
                    # 目标事件循环正在关闭，忽略即可。
                    pass

    async def wait(
        self,
        job_id: int,
        *,
        timeout: float = 2.0,
        since_version: int | None = None,
    ) -> bool:
        loop = asyncio.get_running_loop()
        event = asyncio.Event()
        entry = (loop, event)
        with self._lock:
            if since_version is not None and self._versions.get(job_id, 0) != since_version:
                return True
            self._waiters.setdefault(job_id, set()).add(entry)
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False
        finally:
            with self._lock:
                bucket = self._waiters.get(job_id)
                if bucket is not None:
                    bucket.discard(entry)
                    if not bucket:
                        self._waiters.pop(job_id, None)
