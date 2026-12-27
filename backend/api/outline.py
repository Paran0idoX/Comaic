"""大纲会话、流式对话、版本人工编辑、项目角色 CRUD 与显式角色提取 Diff API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session, sessionmaker
from sse_starlette.sse import EventSourceResponse

from backend.api.schemas.jobs import job_to_response
from backend.api.schemas.outline import (
    ApplyCharacterExtractionRequest,
    ApplyCharacterExtractionResponse,
    CharacterExtractionProposalResponse,
    CreateOutlineSessionRequest,
    CreateOutlineVersionRequest,
    CreateProjectCharacterRequest,
    ExtractCharactersJobResponse,
    ExtractCharactersRequest,
    OutlineAskCardSchema,
    OutlineChatStreamRequest,
    OutlineMessageResponse,
    OutlineSessionResponse,
    OutlineVersionResponse,
    ProjectCharacterResponse,
    ProjectCharacterUsageResponse,
    ResolveOutlineSessionResponse,
    UpdateOutlineVersionRequest,
    UpdateProjectCharacterRequest,
)
from backend.api.serializers.outline import (
    build_character_extraction_proposal_response,
    outline_version_to_response,
    project_character_to_response,
    serialize_outline_version,
)
from backend.api.sse import SSE_HEADERS, sse_event
from backend.repositories.drawing_repository import DrawingRepository
from backend.db.session import get_session, get_session_factory
from backend.i18n.errors import http_exception, sse_error_payload
from backend.i18n.locale import request_locale
from backend.jobs.runner import JobRuntime, get_job_runtime
from backend.models.enums import JobLane
from backend.repositories.comic_repository import ComicRepository
from backend.services.outline_service import OutlineService


router = APIRouter(prefix="/api/outline", tags=["outline"])


@router.post("/sessions", response_model=OutlineSessionResponse)
def create_outline_session(
    request: CreateOutlineSessionRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> OutlineSessionResponse:
    service = OutlineService(ComicRepository(db_session))
    try:
        DrawingRepository(db_session).authoring_only({"project_id": request.project_id})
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
    """复用项目大纲会话并返回版本列表、项目角色库、待确认提取 Diff 与聊天历史。"""

    locale = request_locale(http_request)
    try:
        with session_factory() as db_session:
            service = OutlineService(ComicRepository(db_session))
            DrawingRepository(db_session).authoring_only({"project_id": request.project_id})
            session = service.get_or_create_outline_session(project_id=request.project_id)
            versions = service.list_outline_versions(project_id=request.project_id)
            characters = service.list_project_characters(project_id=request.project_id)
            pending_proposal, _ = service.get_pending_extraction(
                project_id=request.project_id
            )
            session_id = session.id
            project_id = session.project_id
            thread_id = session.thread_id
            purpose = session.purpose.value
            outline_versions = [outline_version_to_response(item) for item in versions]
            character_items = [project_character_to_response(item) for item in characters]
            pending_response = (
                build_character_extraction_proposal_response(pending_proposal, characters)
                if pending_proposal is not None
                else None
            )

        history_messages = await OutlineService.load_conversation_messages(
            thread_id=thread_id,
        )
        pending_ask_payload = await OutlineService.load_pending_ask_user(
            thread_id=thread_id,
        )

        return ResolveOutlineSessionResponse(
            session_id=session_id,
            project_id=project_id,
            thread_id=thread_id,
            purpose=purpose,
            outline_versions=outline_versions,
            characters=character_items,
            pending_extraction=pending_response,
            pending_ask=(
                OutlineAskCardSchema.model_validate(pending_ask_payload)
                if pending_ask_payload is not None
                else None
            ),
            messages=[
                OutlineMessageResponse(
                    role=message["role"],
                    message_id=message.get("message_id"),
                    content=message["content"],
                )
                for message in history_messages
            ],
        )
    except Exception as exc:  # noqa: BLE001
        raise http_exception(exc, locale) from exc


@router.post("/chat/stream")
def stream_outline_chat(
    request: OutlineChatStreamRequest,
    http_request: Request,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
) -> EventSourceResponse:
    """流式返回交互对话 token；若更新大纲则直接保存新版本，不自动修改角色基准表。"""

    locale = request_locale(http_request)
    try:
        with session_factory() as db_session:
            chat_context = OutlineService(ComicRepository(db_session)).prepare_chat_context(
                thread_id=request.thread_id,
                output_language=request.output_language,
                ui_locale=locale,
                message=request.message,
                ask_answers=(
                    request.ask_answers.model_dump(mode="json")
                    if request.ask_answers is not None
                    else None
                ),
            )
    except Exception as exc:
        raise http_exception(exc, locale) from exc

    async def event_generator():
        try:
            async for event_name, payload in OutlineService.stream_chat(
                session_factory=session_factory,
                chat_context=chat_context,
                message=chat_context.get("effective_message", request.message),
                request_id=request.request_id,
            ):
                if event_name == "token":
                    yield sse_event("token", payload)
                elif event_name == "outline_saved":
                    yield sse_event("outline_saved", {"outline": serialize_outline_version(payload)})
                elif event_name == "ask_user":
                    yield sse_event("ask_user", {"ask": payload})
                elif event_name == "done":
                    saved_version = payload.get("outline")
                    yield sse_event(
                        "done",
                        {
                            "thread_id": payload["thread_id"],
                            "outline": (
                                serialize_outline_version(saved_version)
                                if saved_version is not None
                                else None
                            ),
                            "ask_user": payload.get("ask_user"),
                        },
                    )
        except Exception as exc:  # noqa: BLE001
            yield sse_event("error", sse_error_payload(exc, locale))

    return EventSourceResponse(event_generator(), headers=SSE_HEADERS, ping=5)


@router.get("/projects/{project_id}/versions", response_model=list[OutlineVersionResponse])
def list_outline_versions(
    project_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> list[OutlineVersionResponse]:
    service = OutlineService(ComicRepository(db_session))
    try:
        versions = service.list_outline_versions(project_id=project_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return [outline_version_to_response(item) for item in versions]


@router.post(
    "/projects/{project_id}/versions",
    response_model=OutlineVersionResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_outline_version(
    project_id: int,
    request: CreateOutlineVersionRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> OutlineVersionResponse:
    service = OutlineService(ComicRepository(db_session))
    try:
        version = service.create_manual_outline_version(
            project_id=project_id,
            content=request.content,
            confirm=request.confirm,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return outline_version_to_response(version)


@router.put("/versions/{version_id}", response_model=OutlineVersionResponse)
def update_outline_version(
    version_id: int,
    request: UpdateOutlineVersionRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> OutlineVersionResponse:
    service = OutlineService(ComicRepository(db_session))
    try:
        version = service.update_outline_version(
            outline_version_id=version_id,
            content=request.content,
            save_as_new=request.save_as_new,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return outline_version_to_response(version)


@router.post("/versions/{version_id}/activate", response_model=OutlineVersionResponse)
def activate_outline_version(
    version_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> OutlineVersionResponse:
    service = OutlineService(ComicRepository(db_session))
    try:
        version = service.activate_outline_version(outline_version_id=version_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return outline_version_to_response(version)


@router.post("/versions/{version_id}/confirm", response_model=OutlineVersionResponse)
def confirm_outline_version(
    version_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> OutlineVersionResponse:
    service = OutlineService(ComicRepository(db_session))
    try:
        version = service.confirm_outline_version(outline_version_id=version_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return outline_version_to_response(version)


# ------------------------------------------------------------------
# 项目级角色基准 CRUD
# ------------------------------------------------------------------


@router.get(
    "/projects/{project_id}/characters",
    response_model=list[ProjectCharacterResponse],
)
def list_project_characters(
    project_id: int,
    http_request: Request,
    include_archived: bool = False,
    db_session: Session = Depends(get_session),
) -> list[ProjectCharacterResponse]:
    service = OutlineService(ComicRepository(db_session))
    try:
        items = service.list_project_characters(
            project_id=project_id, include_archived=include_archived
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return [project_character_to_response(item) for item in items]


@router.post(
    "/projects/{project_id}/characters",
    response_model=ProjectCharacterResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_project_character(
    project_id: int,
    request: CreateProjectCharacterRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ProjectCharacterResponse:
    service = OutlineService(ComicRepository(db_session))
    try:
        character = service.create_project_character(
            project_id=project_id,
            **request.model_dump(),
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return project_character_to_response(character)


@router.put("/characters/{character_id}", response_model=ProjectCharacterResponse)
def update_project_character(
    character_id: int,
    request: UpdateProjectCharacterRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ProjectCharacterResponse:
    service = OutlineService(ComicRepository(db_session))
    try:
        character = service.update_project_character(
            character_id=character_id,
            updates=request.model_dump(exclude_unset=True),
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return project_character_to_response(character)


@router.get(
    "/characters/{character_id}/usage",
    response_model=ProjectCharacterUsageResponse,
)
def get_project_character_usage(
    character_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ProjectCharacterUsageResponse:
    service = OutlineService(ComicRepository(db_session))
    try:
        usage = service.get_project_character_usage(character_id=character_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return ProjectCharacterUsageResponse.model_validate(usage)


@router.delete("/characters/{character_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project_character(
    character_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> Response:
    service = OutlineService(ComicRepository(db_session))
    try:
        service.delete_project_character(character_id=character_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------
# 显式大纲角色提取与 Diff 合并
# ------------------------------------------------------------------


@router.post(
    "/projects/{project_id}/characters/extract",
    response_model=ExtractCharactersJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def extract_characters_from_outline(
    project_id: int,
    request: ExtractCharactersRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> ExtractCharactersJobResponse:
    service = OutlineService(ComicRepository(db_session))
    locale = request_locale(http_request)
    try:
        job = service.submit_character_extraction(
            project_id=project_id,
            outline_version_id=request.outline_version_id,
            output_language=request.output_language,
            ui_locale=locale,
        )
        result = ExtractCharactersJobResponse(job=job_to_response(job))
    except Exception as exc:
        raise http_exception(exc, locale) from exc
    runtime.wake_lane(JobLane.LLM)
    return result


@router.get(
    "/projects/{project_id}/character-extractions/pending",
    response_model=CharacterExtractionProposalResponse | None,
)
def get_pending_character_extraction(
    project_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> CharacterExtractionProposalResponse | None:
    service = OutlineService(ComicRepository(db_session))
    try:
        proposal, characters = service.get_pending_extraction(project_id=project_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    if proposal is None:
        return None
    return build_character_extraction_proposal_response(proposal, characters)


@router.get(
    "/character-extractions/{proposal_id}",
    response_model=CharacterExtractionProposalResponse,
)
def get_character_extraction_proposal(
    proposal_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> CharacterExtractionProposalResponse:
    service = OutlineService(ComicRepository(db_session))
    try:
        proposal, characters = service.get_extraction_proposal(proposal_id=proposal_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return build_character_extraction_proposal_response(proposal, characters)


@router.post(
    "/character-extractions/{proposal_id}/apply",
    response_model=ApplyCharacterExtractionResponse,
)
def apply_character_extraction(
    proposal_id: int,
    request: ApplyCharacterExtractionRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ApplyCharacterExtractionResponse:
    service = OutlineService(ComicRepository(db_session))
    try:
        proposal, characters = service.apply_character_extraction(
            proposal_id=proposal_id,
            upserts=[item.model_dump() for item in request.upserts],
            archive_character_ids=request.archive_character_ids,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return ApplyCharacterExtractionResponse(
        proposal=build_character_extraction_proposal_response(proposal, characters),
        characters=[project_character_to_response(item) for item in characters],
    )


@router.post(
    "/character-extractions/{proposal_id}/discard",
    response_model=CharacterExtractionProposalResponse,
)
def discard_character_extraction(
    proposal_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> CharacterExtractionProposalResponse:
    service = OutlineService(ComicRepository(db_session))
    try:
        proposal, characters = service.discard_character_extraction(
            proposal_id=proposal_id
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return build_character_extraction_proposal_response(proposal, characters)
