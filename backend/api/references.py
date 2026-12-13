"""统一参考图 API：合并人物、场景、物品目录、视觉摘要、提示词预览与参考图生成任务。"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.orm import Session, sessionmaker

from backend.api.schemas.jobs import job_to_response
from backend.api.schemas.references import (
    AssignReferenceSubjectRequest,
    CreateReferenceBatchRequest,
    CreateReferenceTaskRequest,
    ReferenceCandidateSetResponse,
    ReferenceCharacterListResponse,
    ReferenceCharacterResponse,
    ReferenceImageResponse,
    ReferencePromptBatchJobResponse,
    ReferencePromptBatchPreviewRequest,
    ReferencePromptPair,
    ReferencePromptPreviewRequest,
    ReferencePromptPreviewResponse,
    ReferenceRunResponse,
    ReferenceSubjectCreate,
    ReferenceSubjectListResponse,
    ReferenceSubjectResponse,
    ReferenceSubjectUpdate,
    ReferenceTaskBatchJobResponse,
    ReferenceTaskJobResponse,
    ReferenceTaskListResponse,
    ReferenceTaskResponse,
)
from backend.api.schemas.visual_settings import VisualAssetResponse
from backend.api.visual_settings import asset_response
from backend.db.session import get_session, get_session_factory
from backend.i18n.errors import http_exception
from backend.i18n.locale import request_locale
from backend.jobs.runner import JobRuntime, get_job_runtime
from backend.models.comic import (
    ReferenceGenerationRun,
    ReferenceGenerationTask,
    ReferenceImage,
)
from backend.models.enums import (
    ApprovalStatus,
    GenerationRunStatus,
    JobLane,
    VisualEntityType,
)
from backend.models.reference_visual import ReferenceProfileResponse, ReferenceProfileUpdate
from backend.repositories.reference_generation_repository import (
    ReferenceGenerationRepository,
)
from backend.repositories.reference_subject_repository import ReferenceSubjectRepository
from backend.services.references.catalog import (
    REFERENCE_CATALOG,
    ReferenceSubjectService,
    selected_task_roles,
)
from backend.services.references.generation_service import ReferenceGenerationService
from backend.services.references.profiles import ReferenceVisualProfileService
from backend.storage import object_url


router = APIRouter(prefix="/api/references", tags=["references"])


def subject_response(subject) -> ReferenceSubjectResponse:
    return ReferenceSubjectResponse(
        **{field: getattr(subject, field) for field in ReferenceSubjectResponse.model_fields}
    )


def image_response(image: ReferenceImage) -> ReferenceImageResponse:
    return ReferenceImageResponse(
        id=image.id,
        artifact_index=image.artifact_index,
        object_id=image.object_id,
        object_url=object_url(image.object_id) or "",
        sha256=image.sha256,
        width=image.width,
        height=image.height,
        promoted_asset_id=image.promoted_asset_id,
        promoted_asset_status=image.promoted_asset.status if image.promoted_asset else None,
    )


def run_response(run: ReferenceGenerationRun) -> ReferenceRunResponse:
    images = [image_response(image) for image in run.images]
    primary = next((image for image in images if image.artifact_index == 1), None)
    degradations = run.degradations if isinstance(run.degradations, list) else []
    return ReferenceRunResponse(
        id=run.id,
        candidate_index=run.candidate_index,
        role=run.role,
        seed=run.seed,
        provider=run.provider,
        prompt_type=run.prompt_type,
        positive_prompt=run.positive_prompt,
        negative_prompt=run.negative_prompt,
        status=run.status,
        review_status=run.review_status,
        seed_applied=run.seed_applied,
        external_request_id=run.external_request_id,
        degradations=degradations,
        error_code=run.error_code,
        images=images,
        primary_image=primary,
        created_at=run.created_at,
        updated_at=run.updated_at,
        finished_at=run.finished_at,
    )


def candidate_response(
    runs: list[ReferenceGenerationRun],
    expected_roles: tuple | None = None,
) -> ReferenceCandidateSetResponse:
    role_responses = {run.role.value: run_response(run) for run in runs}
    expected = (
        {role.value for role in expected_roles}
        if expected_roles
        else {"identity_face", "identity_full_body"}
    )
    complete = set(role_responses) == expected and all(
        run.status == GenerationRunStatus.SUCCEEDED
        and any(image.artifact_index == 1 for image in run.images)
        for run in runs
    )
    if complete:
        generation_status = "succeeded"
    elif any(run.status == GenerationRunStatus.FAILED for run in runs):
        generation_status = "failed"
    elif any(
        run.status in {GenerationRunStatus.RUNNING, GenerationRunStatus.QUEUED}
        for run in runs
    ):
        generation_status = "running"
    else:
        generation_status = "pending"
    review_status = (
        ApprovalStatus.APPROVED
        if runs and all(run.review_status == ApprovalStatus.APPROVED for run in runs)
        else ApprovalStatus.ARCHIVED
        if runs and all(run.review_status == ApprovalStatus.ARCHIVED for run in runs)
        else ApprovalStatus.DRAFT
    )
    return ReferenceCandidateSetResponse(
        candidate_index=runs[0].candidate_index,
        seed=runs[0].seed,
        status=generation_status,
        review_status=review_status,
        complete=complete,
        roles=role_responses,
    )


def reference_task_response(task: ReferenceGenerationTask) -> ReferenceTaskResponse:
    grouped: dict[int, list[ReferenceGenerationRun]] = {}
    for run in task.runs:
        grouped.setdefault(run.candidate_index, []).append(run)
    prompts = task.prompt_snapshot if isinstance(task.prompt_snapshot, dict) else {}
    progress = task.progress if isinstance(task.progress, dict) else {}
    snapshot = task.subject_snapshot if isinstance(task.subject_snapshot, dict) else {}
    character_name = (
        (task.outline_character.name or task.outline_character.character_key)
        if task.outline_character is not None
        else snapshot.get("name", "")
    )
    sizes = {}
    for run in task.runs:
        render = (run.applied_spec or {}).get("render", {}) if isinstance(run.applied_spec, dict) else {}
        if render.get("width") and render.get("height"):
            sizes[run.role.value] = {"width": render["width"], "height": render["height"]}
    roles = selected_task_roles(task)
    return ReferenceTaskResponse(
        visual_profiles=snapshot.get("visual_profiles", []),
        id=task.id,
        project_id=task.project_id,
        outline_character_id=task.outline_character_id,
        entity_type=task.entity_type,
        entity_id=task.entity_id if task.entity_id is not None else task.outline_character_id,
        entity_key=task.entity_key,
        reference_subject_id=task.reference_subject_id,
        outfit_variant_id=task.outfit_variant_id,
        character_name=character_name,
        subject_name=snapshot.get("name") or character_name,
        tool_preset_id=task.tool_preset_id,
        tool_name=task.tool_preset.name,
        status=task.status,
        candidate_count=task.candidate_count,
        prompt_type=task.prompt_type,
        selected_roles=list(roles),
        source_asset_ids=list(task.source_asset_ids or []),
        sizes=sizes,
        prompts={
            key: ReferencePromptPair(**value)
            for key, value in prompts.items()
            if isinstance(value, dict)
        },
        progress=progress,
        approved_candidate_index=task.approved_candidate_index,
        error_code=task.error_code,
        finished_at=task.finished_at,
        created_at=task.created_at,
        updated_at=task.updated_at,
        candidates=[candidate_response(grouped[index], roles) for index in sorted(grouped)],
    )


task_response = reference_task_response


def service(session: Session) -> ReferenceGenerationService:
    return ReferenceGenerationService(ReferenceGenerationRepository(session))


# ----------------------------------------------------------------------
# Catalog & subjects & characters
# ----------------------------------------------------------------------


@router.get("/catalog")
def catalog():
    return {
        "categories": [
            {
                "entity_type": category.value,
                "roles": [
                    {"role": role.value, "label_key": f"visualSettings.roleLabels.{role.value}"}
                    for role in roles
                ],
            }
            for category, roles in REFERENCE_CATALOG.items()
        ]
    }


@router.get("/projects/{project_id}/subjects", response_model=ReferenceSubjectListResponse)
def list_subjects(
    project_id: int,
    request: Request,
    entity_type: VisualEntityType | None = None,
    session: Session = Depends(get_session),
):
    try:
        subjects = ReferenceSubjectService(ReferenceSubjectRepository(session)).list(
            project_id, entity_type
        )
        return ReferenceSubjectListResponse(items=[subject_response(item) for item in subjects])
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc


@router.post("/projects/{project_id}/subjects", response_model=ReferenceSubjectResponse, status_code=201)
def create_subject(
    project_id: int,
    payload: ReferenceSubjectCreate,
    request: Request,
    session: Session = Depends(get_session),
):
    try:
        subject = ReferenceSubjectService(ReferenceSubjectRepository(session)).create(
            project_id=project_id, **payload.model_dump()
        )
        return subject_response(subject)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc


@router.put("/subjects/{subject_id}", response_model=ReferenceSubjectResponse)
def update_subject(
    subject_id: int,
    payload: ReferenceSubjectUpdate,
    request: Request,
    session: Session = Depends(get_session),
):
    try:
        subject = ReferenceSubjectService(ReferenceSubjectRepository(session)).update(
            subject_id, **payload.model_dump()
        )
        return subject_response(subject)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc


@router.put("/script-scenes/{scene_id}/subject")
def assign_subject(
    scene_id: int,
    payload: AssignReferenceSubjectRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    try:
        scene = ReferenceSubjectService(ReferenceSubjectRepository(session)).assign_scene(
            scene_id, payload.reference_subject_id
        )
        return {"id": scene.id, "reference_subject_id": scene.reference_subject_id}
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc


@router.get("/projects/{project_id}/characters", response_model=ReferenceCharacterListResponse)
def list_project_characters(
    project_id: int,
    http_request: Request,
    session: Session = Depends(get_session),
) -> ReferenceCharacterListResponse:
    """无脚本任务时也可展示项目当前已确认大纲里的全部角色。"""
    try:
        characters = service(session).list_project_outline_characters(project_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return ReferenceCharacterListResponse(
        items=[
            ReferenceCharacterResponse(
                id=character.id,
                outline_version_id=character.outline_version_id,
                character_key=character.character_key,
                name=character.name,
                visual_type=character.visual_type,
            )
            for character in characters
        ]
    )


@router.get(
    "/outline-versions/{outline_version_id}/characters",
    response_model=ReferenceCharacterListResponse,
)
def list_outline_characters(
    outline_version_id: int,
    http_request: Request,
    session: Session = Depends(get_session),
) -> ReferenceCharacterListResponse:
    """返回大纲版本的完整角色集合，避免只显示当前脚本中已出场角色。"""
    try:
        characters = service(session).list_outline_characters(outline_version_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return ReferenceCharacterListResponse(
        items=[
            ReferenceCharacterResponse(
                id=character.id,
                outline_version_id=character.outline_version_id,
                character_key=character.character_key,
                name=character.name,
                visual_type=character.visual_type,
            )
            for character in characters
        ]
    )


# ----------------------------------------------------------------------
# Prompt preview & visual profiles
# ----------------------------------------------------------------------


async def prepare_preview(
    project_id: int,
    payload: ReferencePromptPreviewRequest,
    *,
    ui_locale: str | None = None,
    session_factory: sessionmaker[Session] | None = None,
) -> ReferencePromptPreviewResponse:
    """两阶段短会话准备单项预览：数据库读写在工作线程内独立开闭，模型调用在事件循环异步执行。"""
    active_factory = session_factory or get_session_factory()
    payload_kwargs = payload.model_dump()

    def _plan():
        with active_factory() as session:
            return service(session).plan_reference_prompt_preview(
                project_id=project_id,
                ui_locale=ui_locale,
                **payload_kwargs,
            )

    planned = await asyncio.to_thread(_plan)
    if planned["done"]:
        return ReferencePromptPreviewResponse.model_validate(planned["preview"])

    plan = planned["plan"]
    extraction = await ReferenceVisualProfileService.extract_profiles(
        plan["missing"],
        plan["cached"],
        llm_config=plan["llm_config"],
        system_prompt=plan.get("system_prompt"),
        output_language=plan.get("output_language"),
    )
    finalize_kwargs = {
        key: value
        for key, value in payload_kwargs.items()
        if key != "refresh_visual_profiles"
    }

    def _finalize():
        with active_factory() as session:
            return service(session).finalize_reference_prompt_preview(
                project_id=project_id,
                identities=planned["identities"],
                plan=plan,
                extraction=extraction,
                **finalize_kwargs,
            )

    preview_payload = await asyncio.to_thread(_finalize)
    return ReferencePromptPreviewResponse.model_validate(preview_payload)


@router.post("/projects/{project_id}/prompt-preview", response_model=ReferencePromptPreviewResponse)
async def preview(
    project_id: int,
    payload: ReferencePromptPreviewRequest,
    request: Request,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
):
    locale = request_locale(request)
    try:
        return await prepare_preview(
            project_id,
            payload,
            ui_locale=locale,
            session_factory=session_factory,
        )
    except Exception as exc:
        raise http_exception(exc, locale) from exc


@router.post(
    "/projects/{project_id}/prompt-preview/batch",
    response_model=ReferencePromptBatchJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def preview_batch(
    project_id: int,
    payload: ReferencePromptBatchPreviewRequest,
    request: Request,
    session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> ReferencePromptBatchJobResponse:
    """同步校验批次请求并提交 llm 通道后台 Job，进度通过 /api/jobs/{id}/events 订阅。"""
    locale = request_locale(request)
    try:
        job = service(session).submit_reference_prompt_batch(
            project_id=project_id,
            items=[item.model_dump(mode="json") for item in payload.items],
            output_language=payload.output_language,
            ui_locale=locale,
        )
        result = ReferencePromptBatchJobResponse(job=job_to_response(job))
    except Exception as exc:
        raise http_exception(exc, locale) from exc
    runtime.wake_lane(JobLane.LLM)
    return result


@router.put("/visual-profiles/{profile_id}", response_model=ReferenceProfileResponse)
def update_visual_profile(
    profile_id: int,
    payload: ReferenceProfileUpdate,
    request: Request,
    session: Session = Depends(get_session),
):
    """人工修正只保存摘要；客户端用缓存重新编译，修订冲突要求重新准备。"""
    try:
        return ReferenceVisualProfileService(session).update(
            profile_id, payload.expected_revision, payload.data
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc


# ----------------------------------------------------------------------
# Generation tasks & approval & files
# ----------------------------------------------------------------------


@router.get("/projects/{project_id}/generation-tasks", response_model=ReferenceTaskListResponse)
def list_tasks(
    project_id: int,
    request: Request,
    entity_type: VisualEntityType | None = None,
    entity_id: int | None = None,
    reference_subject_id: int | None = None,
    session: Session = Depends(get_session),
):
    try:
        tasks = service(session).list_project_tasks(
            project_id,
            entity_type=entity_type,
            entity_id=entity_id,
            reference_subject_id=reference_subject_id,
        )
        return ReferenceTaskListResponse(items=[reference_task_response(item) for item in tasks])
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc


@router.post(
    "/projects/{project_id}/generation-tasks",
    response_model=ReferenceTaskJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_task(
    project_id: int,
    payload: CreateReferenceTaskRequest,
    request: Request,
    session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
):
    locale = request_locale(request)
    try:
        task, job = service(session).submit_reference_task(
            project_id=project_id,
            ui_locale=locale,
            **payload.model_dump(),
        )
        result = ReferenceTaskJobResponse(
            job=job_to_response(job),
            task=reference_task_response(task),
        )
    except Exception as exc:
        raise http_exception(exc, locale) from exc
    runtime.wake_lane(JobLane.RENDER)
    return result


@router.post(
    "/projects/{project_id}/generation-tasks/batch",
    response_model=ReferenceTaskBatchJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_batch(
    project_id: int,
    payload: CreateReferenceBatchRequest,
    request: Request,
    session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
):
    """整批单事务冻结任务并提交后台 Job，关闭页面不会中断后续对象的生成。"""
    locale = request_locale(request)
    try:
        pairs = service(session).submit_reference_tasks(
            project_id=project_id,
            items=[item.model_dump() for item in payload.items],
            output_language=payload.output_language,
            ui_locale=locale,
        )
        result = ReferenceTaskBatchJobResponse(
            items=[
                ReferenceTaskJobResponse(
                    job=job_to_response(job),
                    task=reference_task_response(task),
                )
                for task, job in pairs
            ]
        )
    except Exception as exc:
        raise http_exception(exc, locale) from exc
    runtime.wake_lane(JobLane.RENDER)
    return result


@router.get("/generation-tasks/{task_id}", response_model=ReferenceTaskResponse)
def get_task(
    task_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    try:
        return reference_task_response(service(session).get_task(task_id))
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc


@router.post(
    "/generation-tasks/{task_id}/continue",
    response_model=ReferenceTaskJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def continue_task(
    task_id: int,
    request: Request,
    session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
):
    try:
        task, job = service(session).submit_continue_task(task_id)
        result = ReferenceTaskJobResponse(
            job=job_to_response(job),
            task=reference_task_response(task),
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    runtime.wake_lane(JobLane.RENDER)
    return result


@router.post(
    "/generation-tasks/{task_id}/candidate-sets/{candidate_index}/approve",
    response_model=ReferenceTaskResponse,
)
def approve_candidate_set(
    task_id: int,
    candidate_index: int,
    http_request: Request,
    session: Session = Depends(get_session),
) -> ReferenceTaskResponse:
    try:
        task = service(session).approve_candidate_set(
            task_id=task_id,
            candidate_index=candidate_index,
        )
        return reference_task_response(task)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.post("/images/{image_id}/approve", response_model=VisualAssetResponse)
def approve_image(
    image_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    try:
        return asset_response(service(session).approve_image(image_id))
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
