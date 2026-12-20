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
from backend.storage.variants import (
    ALLOWED_THUMBNAIL_WIDTHS,
    VARIANT_PREFIX,
    delete_image_variants,
    image_variant_key,
    normalize_thumbnail_width,
    resolve_image_variant,
)

__all__ = [
    "ALLOWED_THUMBNAIL_WIDTHS",
    "InMemoryObjectStore",
    "InvalidObjectKeyError",
    "LocalObjectStore",
    "ObjectMeta",
    "ObjectNotFoundError",
    "ObjectStorageError",
    "ObjectStore",
    "VARIANT_PREFIX",
    "configure_object_store",
    "create_object_store",
    "delete_image_variants",
    "get_object_store",
    "image_variant_key",
    "normalize_thumbnail_width",
    "object_url",
    "reset_object_store",
    "resolve_image_variant",
    "validate_object_key",
    "validate_object_prefix",
]
