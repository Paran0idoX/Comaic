import json
import re
from typing import Any

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from backend.api.drawings import require_drawing
from backend.api.schemas.image_generation import (
    ComfyUICheckRequest,
    ComfyUICheckResponse,
    ComicImageResponse,
    RestoreSelectionRequest,
    ContinueBatchRequest,
    GeneratePageRequest,
    GenerateImagesRequest,
    GenerationBatchListResponse,
    GenerationRunResponse,
    GenerationTaskJobResponse,
    GenerationTaskResponse,
    ImageGenerationPageListResponse,
    ImageGenerationPageResponse,
    ImageGenerationReferenceItem,
    ImageGenerationToolPresetListResponse,
    ImageGenerationToolPresetRequest,
    ImageGenerationToolPresetResponse,
)
from backend.api.schemas.jobs import job_to_response
from backend.config import get_settings
from backend.db.session import get_session
from backend.i18n.errors import AppError, http_exception
from backend.i18n.locale import request_locale
from backend.jobs.runner import JobRuntime, get_job_runtime
from backend.models.comic import (
    ComicImage,
    ComicPage,
    GenerationRun,
    GenerationTask,
    ImageGenerationToolPreset,
    ImageSpec,
)
from backend.models.enums import ComicPageStatus, ImagePromptType, ImageSpecSource, JobLane
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.generation_repository import GenerationRepository
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.services.image_generation_service import ImageGenerationService
from backend.services.image_spec_service import ImageSpecService
from backend.storage import object_url
from backend.tools.comfyui_client import ComfyUIClient


router = APIRouter(prefix="/api/image-generation", tags=["image-generation"])


def tool_to_response(preset: ImageGenerationToolPreset) -> ImageGenerationToolPresetResponse:
    """把生图工具配置 ORM 对象转换为 API 响应。"""

    return ImageGenerationToolPresetResponse(
        id=preset.id,
        name=preset.name,
        provider=preset.provider,
        prompt_type=preset.prompt_type,
        description=preset.description,
        is_default=preset.is_default,
        capabilities=preset.capabilities or {"features": ["txt2img"], "limits": {}},
        bindings=preset.bindings or {"schema_version": 1, "bindings": []},
        comfy_base_url=preset.comfy_base_url,
        workflow_json=(
            json.dumps(preset.workflow, ensure_ascii=False)
            if preset.workflow is not None
            else None
        ),
        api_base_url=preset.api_base_url,
        endpoint_path=preset.endpoint_path,
        api_key=preset.api_key,
        model=preset.model,
        size=preset.size,
        response_format=preset.response_format,
        seed_field_name=preset.seed_field_name,
        negative_prompt_field_name=preset.negative_prompt_field_name,
        extra_body_json=(
            json.dumps(preset.extra_body, ensure_ascii=False)
            if preset.extra_body is not None
            else None
        ),
        created_at=preset.created_at,
        updated_at=preset.updated_at,
    )


def image_to_response(image: ComicImage) -> ComicImageResponse:
    """把图片 ORM 对象转换为前端可展示的响应。"""

    return ComicImageResponse(
        id=image.id,
        page_id=image.page_id,
        generation_run_id=image.generation_run_id,
        artifact_index=image.artifact_index,
        object_id=image.object_id,
        object_url=object_url(image.object_id) or "",
        seed=image.seed,
        workflow_name=image.workflow_name,
        prompt=image.prompt,
        negative_prompt=image.negative_prompt,
        score=image.score,
        sha256=image.sha256,
        width=image.width,
        height=image.height,
        is_selected=image.is_selected,
        created_at=image.created_at,
    )


_SAFE_OBJECT_CONTENT_RE = re.compile(r"^/api/objects/[1-9]\d*/content$")
_SAFE_HTTP_PREFIXES = ("http://", "https://")


def _safe_reference_object_url(
    raw_object_id: Any,
    raw_object_url: Any,
) -> tuple[int | None, str | None]:
    """仅解析对象存储 URL 或安全 API URL，绝不读取或透出 local_path。"""

    valid_id = (
        raw_object_id
        if isinstance(raw_object_id, int) and not isinstance(raw_object_id, bool) and raw_object_id > 0
        else None
    )
    if valid_id is not None:
        resolved = object_url(valid_id)
        if resolved:
            return valid_id, resolved
    if isinstance(raw_object_url, str):
        candidate = raw_object_url.strip()
        if candidate and not any(ch.isspace() for ch in candidate):
            if _SAFE_OBJECT_CONTENT_RE.fullmatch(candidate):
                return valid_id, candidate
            if candidate.startswith(_SAFE_HTTP_PREFIXES):
                return valid_id, candidate
    return None, None


def _reference_items_from_raw(raw_items: Any) -> list[ImageGenerationReferenceItem]:
    """把 GenerationRun.resolved_assets 或 ImageSpec.spec 参考条目转换为只读展示 DTO。"""

    if not isinstance(raw_items, list):
        return []
    items: list[ImageGenerationReferenceItem] = []
    seen: set[tuple[int | None, str, str | None]] = set()
    for index, raw in enumerate(raw_items, start=1):
        if not isinstance(raw, dict):
            continue
        valid_id, resolved_url = _safe_reference_object_url(raw.get("object_id"), raw.get("object_url"))
        if not resolved_url:
            continue
        owner = raw.get("owner") if isinstance(raw.get("owner"), dict) else {}
        owner_name = str(owner.get("name") or owner.get("key") or "").strip()
        raw_label = raw.get("label").strip() if isinstance(raw.get("label"), str) else ""
        raw_slot = raw.get("slot_label").strip() if isinstance(raw.get("slot_label"), str) else ""
        role = raw.get("role").strip() if isinstance(raw.get("role"), str) and raw.get("role").strip() else None
        purpose = raw.get("purpose").strip() if isinstance(raw.get("purpose"), str) else ""

        label = owner_name or raw_label or role or purpose or f"Ref #{index}"
        slot_label: str | None = None
        if raw_slot:
            slot_label = raw_slot
        elif raw_label and raw_label != label:
            slot_label = raw_label
        else:
            raw_order = raw.get("order")
            if isinstance(raw_order, int) and not isinstance(raw_order, bool) and raw_order > 0:
                slot_label = f"#{raw_order}"

        dedupe_key = (valid_id, resolved_url, slot_label)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        items.append(
            ImageGenerationReferenceItem(
                object_id=valid_id,
                object_url=resolved_url,
                label=label,
                role=role,
                slot_label=slot_label,
            )
        )
    return items


def _resolve_page_reference_images(
    *,
    latest_run: GenerationRun | None,
    spec: ImageSpec | None,
) -> list[ImageGenerationReferenceItem]:
    """优先取最近一次出图运行的实际传图，尚无运行记录时回退到编译规格中的参考计划。"""

    if latest_run is not None:
        if isinstance(latest_run.resolved_assets, list) and latest_run.resolved_assets:
            return _reference_items_from_raw(latest_run.resolved_assets)
        applied_inputs = (
            latest_run.applied_spec.get("reference_inputs")
            if isinstance(latest_run.applied_spec, dict)
            else None
        )
        if isinstance(applied_inputs, dict):
            return _reference_items_from_raw(applied_inputs.get("items"))
        return []
    if spec is None or not isinstance(spec.spec, dict):
        return []
    for container_key in ("reference_inputs", "reference_plan"):
        container = spec.spec.get(container_key)
        if isinstance(container, dict) and isinstance(container.get("items"), list):
            resolved = _reference_items_from_raw(container["items"])
            if resolved:
                return resolved
    if isinstance(spec.spec.get("references"), list):
        return _reference_items_from_raw(spec.spec["references"])
    return []


def page_to_response(
    page: ComicPage,
    repo: ComicRepository,
    *,
    prompt_type: ImagePromptType = ImagePromptType.NATURAL_LANGUAGE,
    current_context_hash: str | None = None,
    latest_specs_by_type: dict[ImagePromptType, ImageSpec] | None = None,
) -> ImageGenerationPageResponse:
    """把页面和其生成图片列表转换为图片生成页面响应。"""

    gen_repo = GenerationRepository(repo.session)
    specs_by_type = (
        latest_specs_by_type
        if latest_specs_by_type is not None
        else gen_repo.latest_specs_for_page(page_id=page.id)
    )
    spec = specs_by_type.get(prompt_type)
    spec_service = ImageSpecService(ImageSpecRepository(repo.session))

    def _is_spec_stale(candidate: ImageSpec) -> bool:
        if current_context_hash is None:
            return False
        if candidate.context_hash != current_context_hash:
            return True
        if (
            candidate.source != ImageSpecSource.MANUAL
            and candidate.source_hash
            != spec_service.current_image_spec_source_hash(candidate)
        ):
            return True
        return False

    available_prompt_types = [
        pt
        for pt in (
            ImagePromptType.TAG,
            ImagePromptType.NATURAL_LANGUAGE,
            ImagePromptType.HYBRID,
        )
        if pt in specs_by_type and not _is_spec_stale(specs_by_type[pt])
    ]
    images = repo.list_page_images(page.id)
    completed_candidates = (
        len(
            {
                run.candidate_index
                for run in gen_repo.list_successful_runs(
                    page_id=page.id,
                    prompt_type=prompt_type,
                    image_spec_id=spec.id,
                )
            }
        )
        if spec is not None
        else 0
    )
    latest_run = gen_repo.latest_run_for_page(
        page_id=page.id,
        image_spec_id=spec.id if spec is not None else None,
        prompt_type=prompt_type,
    )
    reference_images = _resolve_page_reference_images(latest_run=latest_run, spec=spec)
    # 保存的原选图和可交付的终稿分开展示，避免逐张挑图和整本连看把待核对页算入定稿。
    review_id = page.selected_image_id if page.status != ComicPageStatus.IMAGE_SELECTED else None
    candidates = [image_to_response(image) for image in images]
    if review_id is not None:
        for candidate in candidates:
            candidate.is_selected = False
    return ImageGenerationPageResponse(
        page_id=page.id,
        page_no=page.page_no,
        prompt_type=spec.prompt_type if spec else None,
        positive_prompt=spec.positive_prompt if spec else None,
        status=page.status.value,
        selected_image_id=None if review_id is not None else page.selected_image_id,
        review_image_id=review_id,
        selection_revision=page.selection_revision,
        scope_revision=ImageGenerationService.scope_revision(page, spec, images),
        latest_spec_id=spec.id if spec else None,
        spec_source=spec.source if spec else None,
        spec_stale=bool(spec is not None and _is_spec_stale(spec)),
        spec_warnings=list(spec.warnings or []) if spec else [],
        available_prompt_types=available_prompt_types,
        completed_candidates=completed_candidates,
        images=candidates,
        script_visual_description=page.visual_description,
        script_composition=page.composition,
        script_dialogue=page.dialogue,
        reference_images=reference_images,
    )


def task_to_response(
    task: GenerationTask, *, progress: dict[str, int | None] | None = None,
) -> GenerationTaskResponse:
    """把 ComfyUI 生成任务转换为 API 响应。"""

    return GenerationTaskResponse(
        id=task.id,
        project_id=task.project_id,
        page_id=task.page_id,
        script_id=task.script_id,
        tool_preset_id=task.tool_preset_id,
        parent_task_id=task.parent_task_id,
        task_kind=task.task_kind.value,
        seed_strategy=task.seed_strategy.value if task.seed_strategy else None,
        candidate_count=task.candidate_count,
        external_request_id=task.comfy_prompt_id,
        status=task.status.value,
        batch_size=task.batch_size,
        error_code=task.error_code,
        error_message=task.error_message,
        created_at=task.created_at,
        updated_at=task.updated_at,
        progress=progress,
    )


def run_to_response(run: GenerationRun) -> GenerationRunResponse:
    """把单候选 GenerationRun 转换为完整溯源响应。"""

    return GenerationRunResponse(
        id=run.id,
        generation_task_id=run.generation_task_id,
        batch_task_id=run.batch_task_id,
        page_id=run.page_id,
        image_spec_id=run.image_spec_id,
        tool_preset_id=run.tool_preset_id,
        provider=run.provider,
        prompt_type=run.prompt_type,
        candidate_index=run.candidate_index,
        seed=run.seed,
        seed_applied=run.seed_applied,
        seed_strategy=run.seed_strategy.value,
        status=run.status.value,
        external_request_id=run.external_request_id,
        workflow=run.workflow,
        workflow_hash=run.workflow_hash,
        bindings=run.bindings or {"schema_version": 1, "bindings": []},
        resolved_assets=list(run.resolved_assets or []),
        degradations=list(run.degradations or []),
        applied_spec=run.applied_spec or {},
        error_code=run.error_code,
        error_message=run.error_message,
        created_at=run.created_at,
        updated_at=run.updated_at,
        finished_at=run.finished_at,
    )


@router.get("/tools", response_model=ImageGenerationToolPresetListResponse)
def list_tools(db_session: Session = Depends(get_session)) -> ImageGenerationToolPresetListResponse:
    """读取全部生图工具配置列表。"""

    service = ImageGenerationService(ComicRepository(db_session))
    presets = service.list_tool_presets()
    return ImageGenerationToolPresetListResponse(items=[tool_to_response(preset) for preset in presets])


@router.post("/tools", response_model=ImageGenerationToolPresetResponse, status_code=status.HTTP_201_CREATED)
def create_tool(
    request: ImageGenerationToolPresetRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ImageGenerationToolPresetResponse:
    """创建生图工具配置。"""

    service = ImageGenerationService(ComicRepository(db_session))
    try:
        preset = service.create_tool_preset(**request.model_dump())
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return tool_to_response(preset)


@router.put("/tools/{tool_id}", response_model=ImageGenerationToolPresetResponse)
def update_tool(
    tool_id: int,
    request: ImageGenerationToolPresetRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ImageGenerationToolPresetResponse:
    """更新生图工具配置。"""

    service = ImageGenerationService(ComicRepository(db_session))
    try:
        preset = service.update_tool_preset(preset_id=tool_id, **request.model_dump())
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return tool_to_response(preset)


@router.post("/tools/check-comfyui", response_model=ComfyUICheckResponse)
def check_comfyui_tool(
    request: ComfyUICheckRequest,
    http_request: Request,
) -> ComfyUICheckResponse:
    """探测 ComfyUI 服务连通性并校验工作流中所有节点类型是否已安装。"""

    base_url = (request.comfy_base_url or "").strip() or get_settings().comfyui_base_url
    parsed_workflow: dict[str, Any] | None = None
    raw_workflow = (request.workflow_json or "").strip()
    if raw_workflow:
        try:
            loaded = json.loads(raw_workflow)
        except json.JSONDecodeError as exc:
            raise http_exception(
                AppError(
                    "common.validation_error",
                    status_code=400,
                    debug_message=f"Invalid workflow_json: {exc}",
                ),
                request_locale(http_request),
            ) from exc
        if not isinstance(loaded, dict):
            raise http_exception(
                AppError(
                    "common.validation_error",
                    status_code=400,
                    debug_message="workflow_json must be a JSON object.",
                ),
                request_locale(http_request),
            )
        parsed_workflow = loaded
    result = ComfyUIClient(base_url).check_workflow_nodes(parsed_workflow)
    return ComfyUICheckResponse(**result)


@router.delete("/tools/{tool_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_tool(
    tool_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> Response:
    """删除生图工具配置。"""

    service = ImageGenerationService(ComicRepository(db_session))
    try:
        service.delete_tool_preset(tool_id)
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/scripts/{script_id}/pages", response_model=ImageGenerationPageListResponse, dependencies=[Depends(require_drawing)])
def list_generation_pages(
    script_id: int,
    http_request: Request,
    prompt_type: ImagePromptType = ImagePromptType.NATURAL_LANGUAGE,
    db_session: Session = Depends(get_session),
) -> ImageGenerationPageListResponse:
    """读取剧本下的图片生成页面状态和已有图片。"""

    repo = ComicRepository(db_session)
    service = ImageGenerationService(repo)
    try:
        pages = service.list_script_pages(script_id)
        written_ids = [page.id for page in pages if (page.visual_description or "").strip()]
        current_hashes = (
            ImageSpecService(ImageSpecRepository(db_session)).current_page_context_hashes(
                script_id,
                page_ids=written_ids,
            )
            if written_ids
            else {}
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    script = repo.get_script(script_id)
    project_id = script.project_id if script is not None else (pages[0].project_id if pages else 0)
    specs_by_page = GenerationRepository(db_session).latest_specs_for_pages(
        page_ids=[page.id for page in pages]
    )
    return ImageGenerationPageListResponse(
        script_id=script_id,
        project_id=project_id,
        items=[
            page_to_response(
                page,
                repo,
                prompt_type=prompt_type,
                current_context_hash=current_hashes.get(page.id),
                latest_specs_by_type=specs_by_page.get(page.id, {}),
            )
            for page in pages
        ],
    )


@router.get(
    "/scripts/{script_id}/batches",
    response_model=GenerationBatchListResponse, dependencies=[Depends(require_drawing)])
def list_generation_batches(
    script_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> GenerationBatchListResponse:
    """读取剧本下具有明确轨道身份的生成批次。"""

    repo = ComicRepository(db_session)
    if repo.get_script(script_id) is None:
        raise http_exception(
            AppError(code="script.not_found", status_code=404),
            request_locale(http_request),
        )
    batches = repo.list_generation_batches(script_id)
    progress = GenerationRepository(db_session).batch_progress([item.id for item in batches])
    return GenerationBatchListResponse(
        items=[task_to_response(item, progress=progress[item.id]) for item in batches]
    )


@router.get(
    "/batches/{batch_task_id}",
    response_model=GenerationTaskResponse, dependencies=[Depends(require_drawing)])
def get_generation_batch(
    batch_task_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> GenerationTaskResponse:
    """按主键读取单个图片生成批次及其轻量进度，供任务中心和断点续连定位。"""

    service = ImageGenerationService(ComicRepository(db_session))
    try:
        batch = service.get_generation_batch(batch_task_id)
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    progress = GenerationRepository(db_session).batch_progress([batch.id])[batch.id]
    return task_to_response(batch, progress=progress)


@router.post(
    "/scripts/{script_id}/generate",
    response_model=GenerationTaskJobResponse,
    status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_drawing)])
def generate_for_script(
    script_id: int,
    request: GenerateImagesRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> GenerationTaskJobResponse:
    """同步校验并冻结所选页面输入快照，单事务建批次并入队 render 通道后台 Job。"""

    service = ImageGenerationService(ComicRepository(db_session))
    explicit_size = bool({"width", "height"} & request.model_fields_set)
    try:
        batch, job = service.submit_generate_for_script(
            expected_scope=request.expected_scope,
            script_id=script_id,
            page_ids=request.page_ids,
            width=request.width if explicit_size else None,
            height=request.height if explicit_size else None,
            tool_preset_id=request.tool_preset_id,
            poll_interval_seconds=request.poll_interval_seconds,
            wait_timeout_seconds=request.wait_timeout_seconds,
            candidates_per_page=request.candidates_per_page,
            seed_strategy=request.seed_strategy,
            negative_prompt=request.negative_prompt,
            negative_prompt_preset_id=request.negative_prompt_preset_id,
        )
        progress = GenerationRepository(db_session).batch_progress([batch.id])[batch.id]
        result = GenerationTaskJobResponse(
            job=job_to_response(job),
            task=task_to_response(batch, progress=progress),
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    runtime.wake_lane(JobLane.RENDER)
    return result


@router.post(
    "/batches/{batch_task_id}/continue",
    response_model=GenerationTaskJobResponse,
    status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_drawing)])
def continue_for_batch(
    batch_task_id: int,
    request: ContinueBatchRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> GenerationTaskJobResponse:
    """只在指定批次内补齐缺失候选，防止续生成跨批次拼接；已有活跃 Job 返回 409。"""

    service = ImageGenerationService(ComicRepository(db_session))
    try:
        batch, job = service.submit_continue_for_batch(
            batch_task_id=batch_task_id,
            tool_preset_id=request.tool_preset_id,
            poll_interval_seconds=request.poll_interval_seconds,
            wait_timeout_seconds=request.wait_timeout_seconds,
            candidates_per_page=request.candidates_per_page,
            seed_strategy=request.seed_strategy,
        )
        progress = GenerationRepository(db_session).batch_progress([batch.id])[batch.id]
        result = GenerationTaskJobResponse(
            job=job_to_response(job),
            task=task_to_response(batch, progress=progress),
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    runtime.wake_lane(JobLane.RENDER)
    return result


@router.post(
    "/pages/{page_id}/generate",
    response_model=GenerationTaskJobResponse,
    status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_drawing)])
def generate_for_page(
    page_id: int,
    request: GeneratePageRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> GenerationTaskJobResponse:
    """单页追加生成图片候选：单事务冻结快照并入队 render 通道后台 Job。"""

    service = ImageGenerationService(ComicRepository(db_session))
    explicit_size = bool({"width", "height"} & request.model_fields_set)
    try:
        batch, job = service.submit_generate_for_page(
            expected_scope=request.expected_scope,
            page_id=page_id,
            width=request.width if explicit_size else None,
            height=request.height if explicit_size else None,
            tool_preset_id=request.tool_preset_id,
            poll_interval_seconds=request.poll_interval_seconds,
            wait_timeout_seconds=request.wait_timeout_seconds,
            candidates_per_page=request.candidates_per_page,
            seed_strategy=request.seed_strategy,
            negative_prompt=request.negative_prompt,
            negative_prompt_preset_id=request.negative_prompt_preset_id,
        )
        progress = GenerationRepository(db_session).batch_progress([batch.id])[batch.id]
        result = GenerationTaskJobResponse(
            job=job_to_response(job),
            task=task_to_response(batch, progress=progress),
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    runtime.wake_lane(JobLane.RENDER)
    return result


@router.post("/pages/{page_id}/images/{image_id}/select", response_model=ImageGenerationPageResponse, dependencies=[Depends(require_drawing)])
def select_image(
    page_id: int,
    image_id: int,
    expected_revision: int,
    http_request: Request,
    prompt_type: ImagePromptType | None = None,
    db_session: Session = Depends(get_session),
) -> ImageGenerationPageResponse:
    """人工选择某页最终图片，并保持与列表接口一致的提示词类型、过期标记及只读上下文。"""

    repo = ComicRepository(db_session)
    service = ImageGenerationService(repo)
    try:
        page = service.select_image(page_id=page_id, image_id=image_id, expected_revision=expected_revision)
    except ValueError as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    resolved_prompt_type = prompt_type
    if resolved_prompt_type is None:
        resolved_prompt_type = ImagePromptType.NATURAL_LANGUAGE
        selected_image = next((img for img in repo.list_page_images(page.id) if img.id == image_id), None)
        if selected_image is not None and selected_image.generation_run_id is not None:
            selected_run = GenerationRepository(db_session).get_run(selected_image.generation_run_id)
            if selected_run is not None:
                resolved_prompt_type = selected_run.prompt_type
    current_context_hash: str | None = None
    if page.script_id is not None:
        try:
            current_hashes = ImageSpecService(ImageSpecRepository(db_session)).current_page_context_hashes(
                page.script_id,
                page_ids=[page.id],
            )
            current_context_hash = current_hashes.get(page.id)
        except (ValueError, AppError):
            current_context_hash = None
    return page_to_response(
        page,
        repo,
        prompt_type=resolved_prompt_type,
        current_context_hash=current_context_hash,
    )


@router.post("/pages/{page_id}/selection/restore", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_drawing)])
def restore_selection(
    page_id: int,
    request: RestoreSelectionRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> None:
    """撤销当前工作区最近一次人工选图，绝不删除候选。"""

    try:
        ImageGenerationService(ComicRepository(db_session)).restore_selection(
            page_id=page_id,
            expected_revision=request.expected_revision,
            expected_image_id=request.expected_image_id,
            previous_image_id=request.previous_image_id,
            previous_under_review=request.previous_under_review,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.get("/runs/{run_id}", response_model=GenerationRunResponse, dependencies=[Depends(require_drawing)])
def get_generation_run(
    run_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> GenerationRunResponse:
    """读取某张新候选图关联的完整模型、规格、Workflow 和资产溯源。"""

    run = GenerationRepository(db_session).get_run(run_id)
    if run is None:
        raise http_exception(
            ValueError(f"GenerationRun not found: {run_id}"),
            request_locale(http_request),
        )
    return run_to_response(run)
