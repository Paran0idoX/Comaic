"""大纲会话、流式交互对话与版本确认 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session, sessionmaker
from sse_starlette.sse import EventSourceResponse

from backend.api.schemas.jobs import job_to_response
from backend.api.schemas.outline import (
    CreateOutlineSessionRequest,
    OutlineChatStreamRequest,
    OutlineMessageResponse,
    OutlineSessionResponse,
    OutlineVersionResponse,
    ResolveOutlineSessionResponse,
)
from backend.api.serializers.outline import (
    outline_character_to_response,
    outline_version_to_response,
)
from backend.api.sse import SSE_HEADERS, sse_event
from backend.db.session import get_session, get_session_factory
from backend.i18n.errors import http_exception, sse_error_payload
from backend.i18n.locale import request_locale
from backend.jobs.runner import JobRuntime, get_job_runtime
from backend.repositories.comic_repository import ComicRepository
from backend.services.outline_service import OutlineService


router = APIRouter(prefix="/api/outline", tags=["outline"])


@router.post("/sessions", response_model=OutlineSessionResponse)
def create_outline_session(
    request: CreateOutlineSessionRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> OutlineSessionResponse:
    """创建一个关联项目的大纲会话，并返回前端后续使用的 thread_id。"""

    service = OutlineService(ComicRepository(db_session))
    try:
        session = service.create_outline_session(project_id=request.project_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc

    return OutlineSessionResponse(
        session_id=session.id,
        project_id=session.project_id,
        thread_id=session.thread_id,
        purpose=session.purpose.value,
    )


@router.post("/sessions/resolve", response_model=ResolveOutlineSessionResponse)
async def resolve_outline_session(
    request: CreateOutlineSessionRequest,
    http_request: Request,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
) -> ResolveOutlineSessionResponse:
    """复用项目最近的大纲会话；没有会话时创建一个新的。"""

    locale = request_locale(http_request)
    try:
        # 先在短会话内读取或创建会话及版本快照并关闭连接，再异步读取 checkpointer 对话记忆。
        with session_factory() as db_session:
            service = OutlineService(ComicRepository(db_session))
            session = service.get_or_create_outline_session(project_id=request.project_id)
            versions = service.list_outline_versions(session_id=session.id)
            session_id = session.id
            project_id = session.project_id
            thread_id = session.thread_id
            purpose = session.purpose.value
            outline_versions = [
                outline_version_to_response(version)
                for version in sorted(
                    versions,
                    key=lambda item: item.version_no,
                    reverse=True,
                )
            ]

        history_messages = await OutlineService.load_conversation_messages(
            thread_id=thread_id,
        )

        return ResolveOutlineSessionResponse(
            session_id=session_id,
            project_id=project_id,
            thread_id=thread_id,
            purpose=purpose,
            outline_versions=outline_versions,
            messages=[
                OutlineMessageResponse(
                    role=message["role"],
                    content=message["content"],
                )
                for message in history_messages
            ],
        )
    except Exception as exc:  # noqa: BLE001 - Agent/记忆初始化错误也必须转成稳定 API 错误
        raise http_exception(exc, locale) from exc


@router.post("/chat/stream")
def stream_outline_chat(
    request: OutlineChatStreamRequest,
    http_request: Request,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> EventSourceResponse:
    """流式返回交互对话 token；若大纲更新则提交 outline_snapshot 后台 Job 并推送 snapshot_job 事件。"""

    locale = request_locale(http_request)
    try:
        # 短会话完成前置校验与配置快照冻结后立即关闭连接，绝不在 SSE 流期间持有数据库会话。
        with session_factory() as db_session:
            chat_context = OutlineService(ComicRepository(db_session)).prepare_chat_context(
                thread_id=request.thread_id,
                output_language=request.output_language,
                ui_locale=locale,
            )
    except Exception as exc:
        raise http_exception(exc, locale) from exc

    async def event_generator():
        try:
            async for event_name, payload in OutlineService.stream_chat(
                session_factory=session_factory,
                chat_context=chat_context,
                message=request.message,
                runtime=runtime,
            ):
                if event_name == "token":
                    yield sse_event("token", payload)
                elif event_name == "snapshot_job":
                    yield sse_event(
                        "snapshot_job",
                        {"job": job_to_response(payload).model_dump(mode="json")},
                    )
                elif event_name == "done":
                    snapshot_job = payload.get("snapshot_job")
                    yield sse_event(
                        "done",
                        {
                            "thread_id": payload["thread_id"],
                            "snapshot_job": (
                                job_to_response(snapshot_job).model_dump(mode="json")
                                if snapshot_job is not None
                                else None
                            ),
                        },
                    )
        except Exception as exc:  # noqa: BLE001 - 流内模型异常转为稳定 SSE error 载荷
            yield sse_event("error", sse_error_payload(exc, locale))

    return EventSourceResponse(event_generator(), headers=SSE_HEADERS, ping=5)


@router.post("/versions/{version_id}/confirm", response_model=OutlineVersionResponse)
def confirm_outline_version(
    version_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> OutlineVersionResponse:
    """确认大纲版本和该版本下的角色基准设定。"""

    service = OutlineService(ComicRepository(db_session))
    try:
        outline_version = service.confirm_outline_version(outline_version_id=version_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return outline_version_to_response(outline_version)


__all__ = [
    "outline_character_to_response",
    "outline_version_to_response",
    "router",
]
