"""ImageSpec 编译、单页规格人工编辑与预设管理 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from backend.api.drawings import require_drawing
from backend.api.schemas.image_spec import (
    CompileImageSpecsRequest,
    CreateManualImageSpecRequest,
    ImageSpecCompilationJobResponse,
    ImageSpecCompilationResponse,
    ImageSpecPresetRequest,
    ImageSpecPresetResponse,
    ImageSpecResponse,
    UpdateImageSpecRequest,
)
from backend.api.schemas.jobs import job_to_response
from backend.db.session import get_session
from backend.i18n.errors import http_exception
from backend.i18n.locale import request_locale
from backend.jobs.runner import JobRuntime, get_job_runtime
from backend.models.comic import ImagePromptPreset
from backend.models.enums import ImagePromptPresetKind, ImagePromptType, JobLane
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
    except Exception as exc:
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
    except Exception as exc:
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
    except Exception as exc:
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
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/scripts/{script_id}",
    response_model=list[ImageSpecResponse], dependencies=[Depends(require_drawing)])
def list_script_specs(
    script_id: int,
    request: Request,
    prompt_type: ImagePromptType | None = None,
    session: Session = Depends(get_session),
) -> list[ImageSpecResponse]:
    service = ImageSpecService(ImageSpecRepository(session))
    try:
        items = service.list_script_specs(
            script_id=script_id,
            prompt_type=prompt_type,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return [ImageSpecResponse.model_validate(item) for item in items]


@router.get(
    "/scripts/{script_id}/compilations",
    response_model=list[ImageSpecCompilationResponse], dependencies=[Depends(require_drawing)])
def list_image_spec_compilations(
    script_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> list[ImageSpecCompilationResponse]:
    service = ImageSpecService(ImageSpecRepository(session))
    try:
        items = service.list_image_spec_compilations(script_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return [ImageSpecCompilationResponse.model_validate(item) for item in items]


@router.get(
    "/compilations/{compilation_id}",
    response_model=ImageSpecCompilationResponse, dependencies=[Depends(require_drawing)])
def get_image_spec_compilation(
    compilation_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> ImageSpecCompilationResponse:
    service = ImageSpecService(ImageSpecRepository(session))
    try:
        item = service.get_image_spec_compilation(compilation_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return ImageSpecCompilationResponse.model_validate(item)


@router.post(
    "/scripts/{script_id}/compile",
    response_model=ImageSpecCompilationJobResponse,
    status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_drawing)])
def compile_script(
    script_id: int,
    payload: CompileImageSpecsRequest,
    request: Request,
    session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> ImageSpecCompilationJobResponse:
    """单事务同步校验、冻结页面快照并提交后台 llm 通道编译 Job，立即返回 202。"""

    service = ImageSpecService(ImageSpecRepository(session))
    locale = request_locale(request)
    try:
        compilation, job = service.submit_compile_task(
            script_id=script_id,
            ui_locale=locale,
            **payload.model_dump(),
        )
        result = ImageSpecCompilationJobResponse(
            job=job_to_response(job),
            task=ImageSpecCompilationResponse.model_validate(
                service.compilation_payload(compilation)
            ),
        )
    except Exception as exc:
        raise http_exception(exc, locale) from exc
    runtime.wake_lane(JobLane.LLM)
    return result


@router.post(
    "/pages/{page_id}",
    response_model=ImageSpecResponse,
    status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_drawing)])
def create_manual_image_spec(
    page_id: int,
    payload: CreateManualImageSpecRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> ImageSpecResponse:
    """不依赖 LLM 或前置编译，为单页直接创建 manual ImageSpec。"""

    service = ImageSpecService(ImageSpecRepository(session))
    try:
        item = service.create_manual_image_spec(page_id=page_id, **payload.model_dump())
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return ImageSpecResponse.model_validate(item)


@router.put("/{spec_id}", response_model=ImageSpecResponse, dependencies=[Depends(require_drawing)])
def update_image_spec(
    spec_id: int,
    payload: UpdateImageSpecRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> ImageSpecResponse:
    """人工编辑单页 ImageSpec 的正向提示词与参考图顺序，保存为 manual 版本。"""

    service = ImageSpecService(ImageSpecRepository(session))
    try:
        item = service.update_image_spec(spec_id=spec_id, **payload.model_dump())
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return ImageSpecResponse.model_validate(item)


@router.post("/{spec_id}/reset", response_model=ImageSpecResponse, dependencies=[Depends(require_drawing)])
def reset_image_spec(
    spec_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> ImageSpecResponse:
    """恢复单页最近一次自动编译规格，取消人工锁定。"""

    service = ImageSpecService(ImageSpecRepository(session))
    try:
        item = service.reset_image_spec(spec_id=spec_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return ImageSpecResponse.model_validate(item)
