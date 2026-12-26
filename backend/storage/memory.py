"""内存对象存储实现：供自动化单测和契约测试快速隔离运行。"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
import hashlib
import inspect
import io
from pathlib import Path
import tempfile
import threading
from typing import BinaryIO

from backend.storage.base import (
    ObjectMeta,
    ObjectNotFoundError,
    validate_object_key,
    validate_object_prefix,
)


class InMemoryObjectStore:
    """线程安全的纯内存对象存储；materialize 时将所需键临时物化到磁盘。"""

    def __init__(
        self,
        *,
        url_builder: Callable[..., str | None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._objects: dict[str, tuple[bytes, ObjectMeta]] = {}
        self._url_builder = url_builder

    def put(self, key: str, data: bytes | BinaryIO, *, content_type: str) -> ObjectMeta:
        normalized = validate_object_key(key)
        raw = data if isinstance(data, (bytes, bytearray)) else data.read()
        if not isinstance(raw, (bytes, bytearray)):
            raise TypeError("Object data must be bytes or a binary stream.")
        payload = bytes(raw)
        meta = ObjectMeta(
            key=normalized,
            size=len(payload),
            content_type=content_type,
            sha256=hashlib.sha256(payload).hexdigest(),
        )
        with self._lock:
            self._objects[normalized] = (payload, meta)
        return meta

    def open(self, key: str) -> BinaryIO:
        return io.BytesIO(self.read_bytes(key))

    def read_bytes(self, key: str) -> bytes:
        normalized = validate_object_key(key)
        with self._lock:
            entry = self._objects.get(normalized)
        if entry is None:
            raise ObjectNotFoundError(f"Object not found: {normalized}")
        return entry[0]

    def exists(self, key: str) -> bool:
        normalized = validate_object_key(key)
        with self._lock:
            return normalized in self._objects

    def stat(self, key: str) -> ObjectMeta:
        normalized = validate_object_key(key)
        with self._lock:
            entry = self._objects.get(normalized)
        if entry is None:
            raise ObjectNotFoundError(f"Object not found: {normalized}")
        return entry[1]

    def delete(self, key: str) -> None:
        normalized = validate_object_key(key)
        with self._lock:
            self._objects.pop(normalized, None)

    def iter_keys(self, prefix: str = "") -> Iterator[str]:
        normalized_prefix = validate_object_prefix(prefix)
        with self._lock:
            keys = sorted(
                key
                for key in self._objects
                if not normalized_prefix or key.startswith(normalized_prefix)
            )
        yield from keys

    def url_for(
        self,
        key: str,
        *,
        expires_in: int = 3600,
        width: int | None = None,
    ) -> str | None:
        normalized = validate_object_key(key)
        if self._url_builder is None:
            return None
        params = inspect.signature(self._url_builder).parameters
        if "width" in params:
            return self._url_builder(normalized, expires_in, width=width)
        positional_count = sum(
            1
            for param in params.values()
            if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        )
        has_varargs = any(param.kind == inspect.Parameter.VAR_POSITIONAL for param in params.values())
        if positional_count >= 3 or has_varargs:
            return self._url_builder(normalized, expires_in, width)
        return self._url_builder(normalized, expires_in)

    @contextmanager
    def materialize(self, keys: Iterable[str]) -> Iterator[dict[str, Path]]:
        """将所需对象写入临时目录供外部子进程访问，退出上下文后自动清理。"""

        unique_keys = [validate_object_key(key) for key in dict.fromkeys(keys)]
        payloads: dict[str, bytes] = {}
        with self._lock:
            for key in unique_keys:
                entry = self._objects.get(key)
                if entry is None:
                    raise ObjectNotFoundError(f"Object not found: {key}")
                payloads[key] = entry[0]

        with tempfile.TemporaryDirectory(prefix="comaic-objects-") as tmp_dir:
            root = Path(tmp_dir).resolve()
            mapping: dict[str, Path] = {}
            for key, content in payloads.items():
                target = (root / key).resolve()
                target.relative_to(root)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
                mapping[key] = target
            yield mapping
