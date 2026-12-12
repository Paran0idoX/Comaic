import json

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session, sessionmaker
from sse_starlette.sse import EventSourceResponse

from backend.api.schemas.image_spec import (
    CompileImageSpecsRequest,
    ContinuityCompilationResponse,
    ContinuityEventResponse,
    ImageSpecCompilationResponse,
    ImageSpecPresetRequest,
    ImageSpecPresetResponse,
    ImageSpecResponse,
    VisualSnapshotResponse,
)
from backend.api.scripts import SSE_HEADERS, sse_event
from backend.db.session import get_session, get_session_factory
from backend.i18n.errors import AppError, http_exception, sse_error_payload
from backend.i18n.locale import request_locale
from backend.models.comic import ContinuityCompilation, ImagePromptPreset
from backend.models.enums import ImagePromptPresetKind, ImagePromptType
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.services.image_spec_service import ImageSpecService


router = APIRouter(prefix="/api/image-specs", tags=["image-specs"])


def preset_response(item: ImagePromptPreset) -> ImageSpecPresetResponse:
    return ImageSpecPresetResponse(
        id=item.id,
        name=item.name,
        kind=item.kind,
        content=item.content,
        tag_content=item.tag_content,
        natural_language_content=item.natural_language_content,
        description=item.description,
        is_default=item.is_default,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


@router.get("/presets", response_model=list[ImageSpecPresetResponse])
def list_presets(
    request: Request,
    kind: ImagePromptPresetKind | None = None,
    session: Session = Depends(get_session),
) -> list[ImageSpecPresetResponse]:
    service = ImageSpecService(ImageSpecRepository(session))
    try:
        return [preset_response(item) for item in service.list_presets(kind)]
    except ValueError as exc:
        raise http_exception(exc, request_locale(request)) from exc


@router.post(
    "/presets",
    response_model=ImageSpecPresetResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_preset(
    payload: ImageSpecPresetRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> ImageSpecPresetResponse:
    service = ImageSpecService(ImageSpecRepository(session))
    try:
        return preset_response(service.create_preset(**payload.model_dump()))
    except ValueError as exc:
        raise http_exception(exc, request_locale(request)) from exc


@router.put("/presets/{preset_id}", response_model=ImageSpecPresetResponse)
def update_preset(
    preset_id: int,
    payload: ImageSpecPresetRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> ImageSpecPresetResponse:
    service = ImageSpecService(ImageSpecRepository(session))
    try:
        return preset_response(
            service.update_preset(preset_id=preset_id, **payload.model_dump())
        )
    except ValueError as exc:
        raise http_exception(exc, request_locale(request)) from exc


@router.delete("/presets/{preset_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_preset(
    preset_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    service = ImageSpecService(ImageSpecRepository(session))
    try:
        service.delete_preset(preset_id)
    except ValueError as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def compilation_response(item: ContinuityCompilation) -> ContinuityCompilationResponse:
    events = []
    for event in sorted(item.events, key=lambda value: (value.page.page_no, value.sequence_no)):
        events.append(
            ContinuityEventResponse(
                id=event.id,
                page_id=event.page_id,
                page_no=event.page.page_no,
                sequence_no=event.sequence_no,
                event_type=event.event_type.value,
                target_type=event.target_type.value,
                target_key=event.target_key,
                timing=event.timing.value,
                payload=json.loads(event.payload_json),
                source=event.source.value,
            )
        )
    snapshots = [
        VisualSnapshotResponse(
            id=snapshot.id,
            page_id=snapshot.page_id,
            page_no=snapshot.page.page_no,
            state=json.loads(snapshot.state_json),
            state_hash=snapshot.state_hash,
            warnings=json.loads(snapshot.warnings_json),
            created_at=snapshot.created_at,
        )
        for snapshot in sorted(item.snapshots, key=lambda value: value.page.page_no)
    ]
    return ContinuityCompilationResponse(
        id=item.id,
        task_id=item.script_task_id,
        source_hash=item.source_hash,
        status=item.status.value,
        events=events,
        snapshots=snapshots,
        created_at=item.created_at,
    )


@router.get(
    "/script-tasks/{task_id}",
    response_model=list[ImageSpecResponse],
)
def list_task_specs(
    task_id: int,
    request: Request,
    prompt_type: ImagePromptType | None = None,
    session: Session = Depends(get_session),
) -> list[ImageSpecResponse]:
    service = ImageSpecService(ImageSpecRepository(session))
    try:
        items = service.list_task_specs(
            task_id=task_id,
            prompt_type=prompt_type,
        )
    except ValueError as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return [ImageSpecResponse.model_validate(item) for item in items]


@router.get(
    "/script-tasks/{task_id}/continuity",
    response_model=list[ContinuityCompilationResponse],
)
def list_continuity_compilations(
    task_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> list[ContinuityCompilationResponse]:
    repository = ImageSpecRepository(session)
    if repository.get_script_task(task_id) is None:
        raise http_exception(
            ValueError(f"ScriptGenerationTask not found: {task_id}"),
            request_locale(request),
        )
    return [
        compilation_response(item)
        for item in repository.list_compilations(task_id)
    ]


@router.get(
    "/script-tasks/{task_id}/compilations",
    response_model=list[ImageSpecCompilationResponse],
)
def list_image_spec_compilations(
    task_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> list[ImageSpecCompilationResponse]:
    service = ImageSpecService(ImageSpecRepository(session))
    try:
        items = service.list_image_spec_compilations(task_id)
    except ValueError as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return [ImageSpecCompilationResponse.model_validate(item) for item in items]


@router.post("/script-tasks/{task_id}/compile/stream")
def compile_task_stream(
    task_id: int,
    payload: CompileImageSpecsRequest,
    request: Request,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
) -> EventSourceResponse:
    locale = request_locale(request)

    async def event_generator():
        with session_factory() as session:
            service = ImageSpecService(ImageSpecRepository(session))
            try:
                async for event, data in service.stream_compile_task(
                    task_id=task_id,
                    **payload.model_dump(exclude={"regenerate_continuity"}),
                ):
                    yield sse_event(event, data)
            except Exception as exc:
                yield sse_event("error", sse_error_payload(exc, locale))

    return EventSourceResponse(event_generator(), headers=SSE_HEADERS, ping=5)


@router.put(
    "/compilations/{compilation_id}/events",
    deprecated=True,
)
async def replace_continuity_events(
    compilation_id: int,
    request: Request,
) -> None:
    """旧事件编辑入口只返回退役提示，历史记录仍可通过 GET 查询。"""

    raise http_exception(
        AppError("image_spec.continuity_retired", status_code=status.HTTP_410_GONE),
        request_locale(request),
    )
