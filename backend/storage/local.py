"""基于本地文件系统的对象存储实现（MVP 默认后端）。"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
import hashlib
import mimetypes
import os
from pathlib import Path
import tempfile
import time
from typing import BinaryIO

from backend.storage.base import (
    InvalidObjectKeyError,
    ObjectMeta,
    ObjectNotFoundError,
    validate_object_key,
    validate_object_prefix,
)

_EXT_CONTENT_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def _normalize_resolved_path(path: Path) -> Path:
    """规范化已解析路径，消除 Windows 下并发 Path.resolve() 偶发残留的 \\\\?\\ 前缀差异。"""

    text = str(path)
    if text.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + text[8:])
    if text.startswith("\\\\?\\"):
        return Path(text[4:])
    return path


class LocalObjectStore:
    """将对象原子写入本地目录，强制校验键路径不得逃逸根目录。"""

    def __init__(self, root: str | Path) -> None:
        self.root = _normalize_resolved_path(Path(root).resolve())
        self.root.mkdir(parents=True, exist_ok=True)

    def _resolve_path(self, key: str) -> Path:
        normalized = validate_object_key(key)
        candidate = _normalize_resolved_path((self.root / normalized).resolve())
        if candidate == self.root or not candidate.is_relative_to(self.root):
            raise InvalidObjectKeyError(f"Object key escapes storage root: {key!r}")
        # 逐级检查根目录内路径，防止软链接把目标导向根目录之外。
        current = self.root
        for segment in normalized.split("/"):
            current = current / segment
            if current.is_symlink():
                target = _normalize_resolved_path(current.resolve())
                if not target.is_relative_to(self.root):
                    raise InvalidObjectKeyError(f"Symlink escapes storage root: {key!r}")
        return candidate

    @staticmethod
    def _matches_existing(target: Path, payload: bytes) -> bool:
        try:
            if not target.is_file() or target.stat().st_size != len(payload):
                return False
            return target.read_bytes() == payload
        except OSError:
            return False

    @classmethod
    def _atomic_replace(cls, tmp_path: Path, target: Path, payload: bytes) -> None:
        """原子替换目标文件；兼容 Windows 上并发同内容写入或短暂句柄占用引起的 PermissionError。"""

        for attempt in range(8):
            try:
                os.replace(tmp_path, target)
                return
            except PermissionError:
                if cls._matches_existing(target, payload):
                    tmp_path.unlink(missing_ok=True)
                    return
                if attempt == 7:
                    raise
                time.sleep(0.02 * (attempt + 1))

    def put(self, key: str, data: bytes | BinaryIO, *, content_type: str) -> ObjectMeta:
        normalized = validate_object_key(key)
        target = self._resolve_path(normalized)
        raw = data if isinstance(data, (bytes, bytearray)) else data.read()
        if not isinstance(raw, (bytes, bytearray)):
            raise TypeError("Object data must be bytes or a binary stream.")
        payload = bytes(raw)
        digest = hashlib.sha256(payload).hexdigest()

        # 内容完全一致时直接幂等返回，避免 Windows 上因并发读句柄占用触发 os.replace PermissionError。
        if self._matches_existing(target, payload):
            return ObjectMeta(
                key=normalized,
                size=len(payload),
                content_type=content_type,
                sha256=digest,
            )

        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=target.parent,
                prefix=".tmp-",
                delete=False,
            ) as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
                tmp_path = Path(handle.name)
            self._atomic_replace(tmp_path, target, payload)
            tmp_path = None
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

        return ObjectMeta(
            key=normalized,
            size=len(payload),
            content_type=content_type,
            sha256=digest,
        )

    def open(self, key: str) -> BinaryIO:
        target = self._resolve_path(key)
        if not target.is_file():
            raise ObjectNotFoundError(f"Object not found: {key}")
        return target.open("rb")

    def read_bytes(self, key: str) -> bytes:
        target = self._resolve_path(key)
        if not target.is_file():
            raise ObjectNotFoundError(f"Object not found: {key}")
        return target.read_bytes()

    def exists(self, key: str) -> bool:
        target = self._resolve_path(key)
        return target.is_file()

    def stat(self, key: str) -> ObjectMeta:
        normalized = validate_object_key(key)
        raw = self.read_bytes(normalized)
        suffix = Path(normalized).suffix.lower()
        content_type = (
            _EXT_CONTENT_TYPES.get(suffix)
            or mimetypes.guess_type(normalized)[0]
            or "application/octet-stream"
        )
        return ObjectMeta(
            key=normalized,
            size=len(raw),
            content_type=content_type,
            sha256=hashlib.sha256(raw).hexdigest(),
        )

    def delete(self, key: str) -> None:
        target = self._resolve_path(key)
        target.unlink(missing_ok=True)

    def iter_keys(self, prefix: str = "") -> Iterator[str]:
        normalized_prefix = validate_object_prefix(prefix)
        if not self.root.exists():
            return
        keys: list[str] = []
        for path in self.root.rglob("*"):
            if not path.is_file() or path.name.startswith(".tmp-"):
                continue
            resolved = _normalize_resolved_path(path.resolve())
            if not resolved.is_relative_to(self.root):
                continue
            rel = resolved.relative_to(self.root).as_posix()
            if not normalized_prefix or rel.startswith(normalized_prefix):
                keys.append(rel)
        for item in sorted(keys):
            yield item

    def url_for(
        self,
        key: str,
        *,
        expires_in: int = 3600,
        width: int | None = None,
    ) -> str | None:
        del expires_in, width
        validate_object_key(key)
        return None

    @contextmanager
    def materialize(self, keys: Iterable[str]) -> Iterator[dict[str, Path]]:
        """本地实现直接校验存在性并返回只读路径，避免无谓拷贝。"""

        mapping: dict[str, Path] = {}
        for key in keys:
            normalized = validate_object_key(key)
            target = self._resolve_path(normalized)
            if not target.is_file():
                raise ObjectNotFoundError(f"Object not found: {normalized}")
            mapping[normalized] = target
        yield mapping
