"""统一图片入库服务：白名单校验、PIL 解码验证、内容寻址去重并登记 StoredObject。"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io

from PIL import Image, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.i18n.errors import AppError
from backend.models.comic import StoredObject
from backend.storage.base import ObjectStore
from backend.storage.factory import get_object_store

# 兼容 8MP/16MP 高分辨率无损 PNG 输出，避免 4K 成图触发入库超限。
MAX_IMAGE_BYTES = 50 * 1024 * 1024
MAX_IMAGE_DIMENSION = 16384
MAX_IMAGE_PIXELS = 64_000_000
ALLOWED_IMAGE_FORMATS: dict[str, tuple[str, str]] = {
    "PNG": ("image/png", "png"),
    "JPEG": ("image/jpeg", "jpg"),
    "WEBP": ("image/webp", "webp"),
}


@dataclass(frozen=True)
class IngestedImage:
    """图片校验入库后的元数据与已登记的 StoredObject 记录。"""

    stored_object: StoredObject
    sha256: str
    width: int
    height: int
    content_type: str
    size: int


def validate_image_bytes(content: bytes) -> tuple[str, str, int, int, str]:
    """统一校验上传和生成的图片字节，仅允许 PNG / JPEG / WebP。"""

    if not content:
        raise AppError("storage.invalid_image", status_code=422)
    if len(content) > MAX_IMAGE_BYTES:
        raise AppError("storage.image_too_large", status_code=413)

    try:
        with Image.open(io.BytesIO(content)) as probe:
            fmt = (probe.format or "").upper()
            if fmt not in ALLOWED_IMAGE_FORMATS:
                raise AppError("storage.invalid_image", status_code=422)
            width, height = probe.size
            if width <= 0 or height <= 0:
                raise AppError("storage.invalid_image", status_code=422)
            if (
                width > MAX_IMAGE_DIMENSION
                or height > MAX_IMAGE_DIMENSION
                or width * height > MAX_IMAGE_PIXELS
            ):
                raise AppError("storage.image_too_large", status_code=413)
            probe.verify()
        with Image.open(io.BytesIO(content)) as decoded:
            decoded.load()
            width, height = decoded.size
    except AppError:
        raise
    except Image.DecompressionBombError as exc:
        raise AppError("storage.image_too_large", status_code=413) from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise AppError("storage.invalid_image", status_code=422) from exc

    if width <= 0 or height <= 0:
        raise AppError("storage.invalid_image", status_code=422)

    content_type, ext = ALLOWED_IMAGE_FORMATS[fmt]
    sha256 = hashlib.sha256(content).hexdigest()
    return content_type, ext, width, height, sha256


def content_addressed_image_key(sha256: str, ext: str) -> str:
    """生成内容寻址对象键，天然消除文件名冲突和覆盖风险。"""

    return f"images/{sha256[:2]}/{sha256}.{ext}"


class ImageIngestService:
    """图片统一入库入口：先幂等写入对象存储，再在调用方事务中登记 StoredObject。"""

    def __init__(self, session: Session, store: ObjectStore | None = None) -> None:
        self.session = session
        self.store = store or get_object_store()

    def ingest(self, content: bytes) -> IngestedImage:
        """校验图片字节，写入 ObjectStore 并返回已落库/复用的 StoredObject。"""

        content_type, ext, width, height, sha256 = validate_image_bytes(content)
        key = content_addressed_image_key(sha256, ext)
        # 先写对象存储再登记 DB：DB 回滚时只会留下可由 GC 回收的孤儿对象，绝不会出现悬空引用。
        self.store.put(key, content, content_type=content_type)

        existing = self.session.scalar(select(StoredObject).where(StoredObject.key == key))
        if existing is None:
            record = StoredObject(
                key=key,
                sha256=sha256,
                size=len(content),
                content_type=content_type,
            )
            try:
                with self.session.begin_nested():
                    self.session.add(record)
                    self.session.flush()
                existing = record
            except IntegrityError:
                existing = self.session.scalar(select(StoredObject).where(StoredObject.key == key))
                if existing is None:
                    raise

        return IngestedImage(
            stored_object=existing,
            sha256=sha256,
            width=width,
            height=height,
            content_type=content_type,
            size=len(content),
        )
