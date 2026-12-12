"""统一对象内容读取路由：屏蔽底层存储实现并强制安全响应头。"""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from sqlalchemy.orm import Session

from backend.db.session import get_session
from backend.i18n.errors import AppError, http_exception
from backend.i18n.locale import request_locale
from backend.models.comic import StoredObject
from backend.storage.base import ObjectNotFoundError, ObjectStore
from backend.storage.factory import get_object_store

router = APIRouter(prefix="/api/objects", tags=["objects"])

_STREAM_CHUNK_SIZE = 64 * 1024
_IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"


@router.get("/{object_id}/content")
def get_object_content(
    object_id: int,
    request: Request,
    session: Session = Depends(get_session),
    store: ObjectStore = Depends(get_object_store),
) -> Response:
    """按 stored_object.id 返回对象字节流，或 307 重定向至后端预签名 URL。"""

    stored = session.get(StoredObject, object_id)
    if stored is None:
        raise http_exception(
            AppError("storage.object_not_found", status_code=404),
            request_locale(request),
        )

    redirect_url = store.url_for(stored.key)
    if redirect_url:
        return RedirectResponse(url=redirect_url, status_code=307)

    if not store.exists(stored.key):
        raise http_exception(
            AppError("storage.object_not_found", status_code=404),
            request_locale(request),
        )

    try:
        stream = store.open(stored.key)
    except ObjectNotFoundError as exc:
        raise http_exception(
            AppError("storage.object_not_found", status_code=404),
            request_locale(request),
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
        media_type=stored.content_type,
        headers=headers,
    )
