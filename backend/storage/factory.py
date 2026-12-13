"""按 Settings.storage_backend 创建并复用进程内对象存储实例。"""

from __future__ import annotations

import threading

from backend.config import Settings, get_settings
from backend.storage.base import ObjectStore
from backend.storage.local import LocalObjectStore
from backend.storage.memory import InMemoryObjectStore

_lock = threading.RLock()
_override_store: ObjectStore | None = None
_cached_key: tuple[str, str] | None = None
_cached_store: ObjectStore | None = None


def create_object_store(settings: Settings | None = None) -> ObjectStore:
    """根据配置构造新的 ObjectStore 实例。"""

    resolved = settings or get_settings()
    backend = (resolved.storage_backend or "local").strip().lower()
    if backend == "local":
        return LocalObjectStore(resolved.resolved_storage_local_root)
    if backend == "memory":
        return InMemoryObjectStore()
    raise ValueError(f"Unsupported storage backend: {backend}")


def get_object_store() -> ObjectStore:
    """获取当前生效的对象存储；测试可通过环境变量或 configure_object_store 覆盖。"""

    global _cached_key, _cached_store
    with _lock:
        if _override_store is not None:
            return _override_store
        settings = get_settings()
        backend = (settings.storage_backend or "local").strip().lower()
        cache_key = (backend, str(settings.resolved_storage_local_root))
        if _cached_store is not None and _cached_key == cache_key:
            return _cached_store
        _cached_store = create_object_store(settings)
        _cached_key = cache_key
        return _cached_store


def configure_object_store(store: ObjectStore | None) -> None:
    """显式覆盖全局对象存储（测试或 FastAPI 依赖注入使用）。"""

    global _override_store
    with _lock:
        _override_store = store


def reset_object_store() -> None:
    """清空缓存和显式覆盖，供测试结束时恢复默认配置。"""

    global _override_store, _cached_key, _cached_store
    with _lock:
        _override_store = None
        _cached_key = None
        _cached_store = None
