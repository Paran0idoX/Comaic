"""受管图片缩略图衍生与缓存：白名单档位缩放、WebP 落盘缓存、并发单飞与清理。"""

from __future__ import annotations

import io
import re
import threading
from typing import BinaryIO
import weakref

from PIL import Image, ImageOps, UnidentifiedImageError

from backend.i18n.errors import AppError
from backend.storage.base import ObjectNotFoundError, ObjectStore

# 白名单宽度档位：覆盖小图条(160)、网格卡片(480)、大图预览(960)，防止任意参数导致缓存击穿与 CPU DoS。
ALLOWED_THUMBNAIL_WIDTHS: tuple[int, ...] = (160, 480, 960)
ALLOWED_THUMBNAIL_WIDTH_SET: frozenset[int] = frozenset(ALLOWED_THUMBNAIL_WIDTHS)
VARIANT_PREFIX = "variants/"
VARIANT_CONTENT_TYPE = "image/webp"
_WEBP_QUALITY = 82
_WEBP_METHOD = 4

_VARIANT_KEY_RE = re.compile(r"^variants/[0-9a-f]{2}/([0-9a-f]{64})_w(\d+)\.webp$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

class _VariantLock:
    """支持弱引用的单键互斥锁包装器，便于 WeakValueDictionary 自动回收空闲锁。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def __enter__(self) -> None:
        self._lock.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self._lock.release()


# 进程内按衍生键做单飞加锁，防止同一张大图首次并发访问时被重复解码缩放。
_LOCKS_GUARD = threading.Lock()
_INFLIGHT_LOCKS: weakref.WeakValueDictionary[str, _VariantLock] = weakref.WeakValueDictionary()


def _lock_for(key: str) -> _VariantLock:
    with _LOCKS_GUARD:
        lock = _INFLIGHT_LOCKS.get(key)
        if lock is None:
            lock = _VariantLock()
            _INFLIGHT_LOCKS[key] = lock
        return lock


def normalize_thumbnail_width(width: int | None) -> int | None:
    """校验缩略图宽度参数是否属于白名单档位；None 表示请求原图。"""

    if width is None:
        return None
    if width not in ALLOWED_THUMBNAIL_WIDTH_SET:
        raise AppError(
            "common.validation_error",
            status_code=422,
            debug_message=(
                f"Unsupported thumbnail width {width!r}; "
                f"allowed widths: {', '.join(str(item) for item in ALLOWED_THUMBNAIL_WIDTHS)}"
            ),
        )
    return width


def image_variant_key(sha256: str, width: int) -> str:
    """按内容哈希与宽度生成稳定的衍生缩略图键，天然内容寻址去重。"""

    normalized_width = normalize_thumbnail_width(width)
    assert normalized_width is not None
    normalized_sha = sha256.strip().lower()
    if not _SHA256_RE.fullmatch(normalized_sha):
        raise ValueError(f"Invalid sha256 for image variant key: {sha256!r}")
    return f"{VARIANT_PREFIX}{normalized_sha[:2]}/{normalized_sha}_w{normalized_width}.webp"


def is_variant_key(key: str) -> bool:
    """判断对象键是否位于衍生缩略图缓存命名空间下。"""

    return key.startswith(VARIANT_PREFIX)


def parse_variant_sha256(key: str) -> str | None:
    """从规范衍生缩略图键中提取所属原图的 sha256；不符合规范时返回 None。"""

    match = _VARIANT_KEY_RE.fullmatch(key)
    return match.group(1) if match else None


def delete_image_variants(store: ObjectStore, sha256: str) -> list[str]:
    """幂等清理某张原图已生成的所有白名单档位缩略图，返回执行清理的衍生键列表。"""

    normalized_sha = sha256.strip().lower()
    if not _SHA256_RE.fullmatch(normalized_sha):
        return []
    removed: list[str] = []
    for width in ALLOWED_THUMBNAIL_WIDTHS:
        key = image_variant_key(normalized_sha, width)
        if store.exists(key):
            store.delete(key)
            removed.append(key)
    return removed


def render_thumbnail_webp(raw: bytes, *, width: int) -> bytes:
    """将原图字节按最大宽度等比缩放（不放大）并编码为 WebP。"""

    normalized_width = normalize_thumbnail_width(width)
    assert normalized_width is not None
    with Image.open(io.BytesIO(raw)) as source:
        transposed = ImageOps.exif_transpose(source)
        img = transposed if transposed is not None else source
        orig_w, orig_h = img.size
        if orig_w > normalized_width and orig_w > 0 and orig_h > 0:
            target_h = max(1, round(orig_h * (normalized_width / orig_w)))
            img = img.resize((normalized_width, target_h), Image.Resampling.LANCZOS)
        has_alpha = (
            img.mode in {"RGBA", "LA"}
            or (img.mode == "P" and "transparency" in img.info)
        )
        target_mode = "RGBA" if has_alpha else "RGB"
        if img.mode != target_mode:
            img = img.convert(target_mode)
        output = io.BytesIO()
        img.save(
            output,
            format="WEBP",
            quality=_WEBP_QUALITY,
            method=_WEBP_METHOD,
        )
        return output.getvalue()


def resolve_image_variant(
    store: ObjectStore,
    *,
    source_key: str,
    sha256: str,
    content_type: str,
    width: int,
) -> tuple[BinaryIO, str]:
    """获取或按需生成并缓存指定宽度的 WebP 缩略图流；非图片或异常损坏时回退原图流。"""

    normalized_width = normalize_thumbnail_width(width)
    assert normalized_width is not None

    if not content_type.lower().startswith("image/") or not _SHA256_RE.fullmatch(sha256.strip().lower()):
        return store.open(source_key), content_type

    variant_key = image_variant_key(sha256, normalized_width)
    try:
        return store.open(variant_key), VARIANT_CONTENT_TYPE
    except ObjectNotFoundError:
        pass

    lock = _lock_for(variant_key)
    with lock:
        try:
            return store.open(variant_key), VARIANT_CONTENT_TYPE
        except ObjectNotFoundError:
            pass

        raw = store.read_bytes(source_key)
        try:
            webp_bytes = render_thumbnail_webp(raw, width=normalized_width)
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
            return io.BytesIO(raw), content_type

        store.put(variant_key, webp_bytes, content_type=VARIANT_CONTENT_TYPE)
        return io.BytesIO(webp_bytes), VARIANT_CONTENT_TYPE
