"""统一对象内容读取路由：屏蔽底层存储实现并强制安全响应头。"""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from sqlalchemy.orm import Session

from backend.db.session import get_session
from backend.i18n.errors import AppError, http_exception
from backend.i18n.locale import request_locale
from backend.models.comic import StoredObject
from backend.storage.base import ObjectNotFoundError, ObjectStore
from backend.storage.factory import get_object_store
from backend.storage.variants import normalize_thumbnail_width, resolve_image_variant

router = APIRouter(prefix="/api/objects", tags=["objects"])

_STREAM_CHUNK_SIZE = 64 * 1024
_IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"


@router.get("/{object_id}/content")
def get_object_content(
    object_id: int,
    request: Request,
    w: int | None = Query(default=None),
    session: Session = Depends(get_session),
    store: ObjectStore = Depends(get_object_store),
) -> Response:
    """按 stored_object.id 返回对象字节流（可选白名单缩略图宽度 w），或 307 跳转至后端直链/CDN。"""

    locale = request_locale(request)
    try:
        width = normalize_thumbnail_width(w)
    except AppError as exc:
        raise http_exception(exc, locale) from exc

    stored = session.get(StoredObject, object_id)
    if stored is None:
        raise http_exception(
            AppError("storage.object_not_found", status_code=404),
            locale,
        )

    redirect_url = store.url_for(stored.key, width=width)
    if redirect_url:
        return RedirectResponse(url=redirect_url, status_code=307)

    try:
        if width is not None:
            stream, media_type = resolve_image_variant(
                store,
                source_key=stored.key,
                sha256=stored.sha256,
                content_type=stored.content_type,
                width=width,
            )
        else:
            stream = store.open(stored.key)
            media_type = stored.content_type
    except ObjectNotFoundError as exc:
        raise http_exception(
            AppError("storage.object_not_found", status_code=404),
            locale,
        ) from exc

    def _body() -> Iterator[bytes]:
        try:
            while chunk := stream.read(_STREAM_CHUNK_SIZE):
                yield chunk
        finally:
            stream.close()

    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": _IMMUTABLE_CACHE_CONTROL,
    }
    return StreamingResponse(
        _body(),
        media_type=media_type,
        headers=headers,
    )
