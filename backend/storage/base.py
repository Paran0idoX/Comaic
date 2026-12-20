"""对象存储抽象协议、元数据结构与键名安全校验。"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol


class ObjectStorageError(Exception):
    """对象存储操作失败的基类异常。"""


class ObjectNotFoundError(ObjectStorageError):
    """请求的对象键在存储后端中不存在。"""


class InvalidObjectKeyError(ObjectStorageError):
    """对象键不合法（如空键、绝对路径、路径穿越或非法分隔符）。"""


@dataclass(frozen=True)
class ObjectMeta:
    """对象存储中单个对象的不可变元数据。"""

    key: str
    size: int
    content_type: str
    sha256: str


def validate_object_key(key: str) -> str:
    """校验对象键为安全的相对 POSIX 路径，禁止路径穿越与平台相关前缀。"""

    if not isinstance(key, str) or not key or key != key.strip():
        raise InvalidObjectKeyError("Object key must be a non-empty trimmed string.")
    if "\x00" in key or "\\" in key:
        raise InvalidObjectKeyError(f"Object key contains forbidden characters: {key!r}")
    if key.startswith("/") or key.endswith("/"):
        raise InvalidObjectKeyError(f"Object key must be a relative path without leading/trailing slash: {key!r}")
    segments = key.split("/")
    for segment in segments:
        if not segment or segment in {".", ".."} or ":" in segment:
            raise InvalidObjectKeyError(f"Object key contains invalid path segment: {key!r}")
        if any(ord(ch) < 32 for ch in segment):
            raise InvalidObjectKeyError(f"Object key contains control characters: {key!r}")
    return key


def validate_object_prefix(prefix: str) -> str:
    """校验列举前缀；空前缀表示列举全部对象，末尾最多允许一个斜杠。"""

    if not prefix:
        return ""
    stripped = prefix[:-1] if prefix.endswith("/") else prefix
    if not stripped:
        raise InvalidObjectKeyError(f"Object prefix is invalid: {prefix!r}")
    validate_object_key(stripped)
    return prefix


def object_url(object_id: int | None, *, width: int | None = None) -> str | None:
    """把存储对象 ID 映射为统一的内容访问路径，可选附带缩略图宽度参数。"""

    if object_id is None:
        return None
    base = f"/api/objects/{object_id}/content"
    return f"{base}?w={width}" if width is not None else base


class ObjectStore(Protocol):
    """与具体存储介质解耦的二进制对象存储协议。"""

    def put(self, key: str, data: bytes | BinaryIO, *, content_type: str) -> ObjectMeta:
        """幂等写入对象并返回其元数据。"""

    def open(self, key: str) -> BinaryIO:
        """以只读二进制流打开对象；不存在时抛出 ObjectNotFoundError。"""

    def read_bytes(self, key: str) -> bytes:
        """一次性读取对象完整字节；不存在时抛出 ObjectNotFoundError。"""

    def exists(self, key: str) -> bool:
        """检查对象是否存在。"""

    def stat(self, key: str) -> ObjectMeta:
        """读取对象元数据；不存在时抛出 ObjectNotFoundError。"""

    def delete(self, key: str) -> None:
        """幂等删除对象（不存在时静默返回）。"""

    def iter_keys(self, prefix: str = "") -> Iterator[str]:
        """按字典序遍历匹配前缀的对象键。"""

    def url_for(
        self,
        key: str,
        *,
        expires_in: int = 3600,
        width: int | None = None,
    ) -> str | None:
        """若后端支持预签名或直链/CDN 缩放 URL 则返回地址，否则返回 None。"""

    def materialize(self, keys: Iterable[str]) -> AbstractContextManager[dict[str, Path]]:
        """把所需对象物化为本地可读路径映射，供评测子进程等外部工具消费。"""
