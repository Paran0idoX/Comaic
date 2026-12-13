"""对象存储层：提供 ObjectStore 协议、本地/内存实现、图片入库校验与 GC。"""

from backend.storage.base import (
    InvalidObjectKeyError,
    ObjectMeta,
    ObjectNotFoundError,
    ObjectStorageError,
    ObjectStore,
    object_url,
    validate_object_key,
    validate_object_prefix,
)
from backend.storage.factory import (
    configure_object_store,
    create_object_store,
    get_object_store,
    reset_object_store,
)
from backend.storage.local import LocalObjectStore
from backend.storage.memory import InMemoryObjectStore

__all__ = [
    "InMemoryObjectStore",
    "InvalidObjectKeyError",
    "LocalObjectStore",
    "ObjectMeta",
    "ObjectNotFoundError",
    "ObjectStorageError",
    "ObjectStore",
    "configure_object_store",
    "create_object_store",
    "get_object_store",
    "object_url",
    "reset_object_store",
    "validate_object_key",
    "validate_object_prefix",
]
