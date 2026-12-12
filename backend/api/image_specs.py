from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session, sessionmaker
from sse_starlette.sse import EventSourceResponse

from backend.api.schemas.image_spec import (
    CompileImageSpecsRequest,
    ImageSpecCompilationResponse,
    ImageSpecPresetRequest,
    ImageSpecPresetResponse,
    ImageSpecResponse,
)
from backend.api.scripts import SSE_HEADERS, sse_event
from backend.db.session import get_session, get_session_factory
from backend.i18n.errors import http_exception, sse_error_payload
from backend.i18n.locale import request_locale
from backend.models.comic import ImagePromptPreset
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
                    **payload.model_dump(),
                ):
                    yield sse_event(event, data)
            except Exception as exc:
                yield sse_event("error", sse_error_payload(exc, locale))

    return EventSourceResponse(event_generator(), headers=SSE_HEADERS, ping=5)
