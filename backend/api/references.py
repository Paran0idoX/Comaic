"""统一参考图 API：合并人物、场景、物品目录、视觉摘要、提示词预览与参考图生成任务。"""

from __future__ import annotations

import asyncio
from functools import partial
import json
from threading import Lock

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session, sessionmaker
from sse_starlette.sse import EventSourceResponse

from backend.api.schemas.references import (
    AssignReferenceSubjectRequest,
    CreateReferenceBatchRequest,
    CreateReferenceTaskRequest,
    ReferenceCandidateSetResponse,
    ReferenceCharacterListResponse,
    ReferenceCharacterResponse,
    ReferenceImageResponse,
    ReferencePromptBatchPreviewRequest,
    ReferencePromptPair,
    ReferencePromptPreviewRequest,
    ReferencePromptPreviewResponse,
    ReferenceRunResponse,
    ReferenceSubjectCreate,
    ReferenceSubjectListResponse,
    ReferenceSubjectResponse,
    ReferenceSubjectUpdate,
    ReferenceTaskListResponse,
    ReferenceTaskResponse,
)
from backend.api.schemas.visual_settings import VisualAssetResponse
from backend.api.scripts import SSE_HEADERS, sse_event
from backend.api.visual_settings import asset_response
from backend.db.session import get_session, get_session_factory
from backend.i18n.errors import http_exception, sse_error_payload
from backend.i18n.locale import request_locale
from backend.models.comic import (
    ReferenceGenerationRun,
    ReferenceGenerationTask,
    ReferenceImage,
)
from backend.models.enums import (
    ApprovalStatus,
    CompilationStatus,
    GenerationRunStatus,
    VisualEntityType,
)
from backend.models.reference_visual import ReferenceProfileResponse, ReferenceProfileUpdate
from backend.repositories.reference_generation_repository import (
    ReferenceGenerationRepository,
)
from backend.repositories.reference_subject_repository import ReferenceSubjectRepository
from backend.services.reference_generation_runtime import reference_generation_runtime
from backend.services.reference_prompt_runtime import (
    REFERENCE_PROMPT_WORKERS,
    reference_prompt_runtime,
)
from backend.services.references.catalog import (
    REFERENCE_CATALOG,
    ReferenceSubjectService,
    selected_task_roles,
)
from backend.services.references.generation_service import ReferenceGenerationService
from backend.services.references.profiles import ReferenceVisualProfileService


router = APIRouter(prefix="/api/references", tags=["references"])


def subject_response(subject) -> ReferenceSubjectResponse:
    return ReferenceSubjectResponse(
        **{field: getattr(subject, field) for field in ReferenceSubjectResponse.model_fields}
    )


def image_response(image: ReferenceImage) -> ReferenceImageResponse:
    return ReferenceImageResponse(
        id=image.id,
        artifact_index=image.artifact_index,
        image_url=f"/api/references/images/{image.id}/file",
        sha256=image.sha256,
        width=image.width,
        height=image.height,
        promoted_asset_id=image.promoted_asset_id,
        promoted_asset_status=image.promoted_asset.status if image.promoted_asset else None,
    )


def run_response(run: ReferenceGenerationRun) -> ReferenceRunResponse:
    images = [image_response(image) for image in run.images]
    primary = next((image for image in images if image.artifact_index == 1), None)
    try:
        degradations = json.loads(run.degradation_json or "[]")
    except json.JSONDecodeError:
        degradations = []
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
        degradations=degradations if isinstance(degradations, list) else [],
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
    try:
        prompts = json.loads(task.prompt_snapshot_json or "{}")
    except json.JSONDecodeError:
        prompts = {}
    try:
        progress = json.loads(task.progress_json or "{}")
    except json.JSONDecodeError:
        progress = {}
    snapshot = json.loads(task.subject_snapshot_json or "{}")
    character_name = (
        (task.outline_character.name or task.outline_character.character_key)
        if task.outline_character is not None
        else snapshot.get("name", "")
    )
    sizes = {}
    for run in task.runs:
        render = json.loads(run.applied_spec_json or "{}").get("render", {})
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
        style_profile_id=task.style_profile_id,
        status=task.status,
        candidate_count=task.candidate_count,
        prompt_type=task.prompt_type,
        selected_roles=list(roles),
        source_asset_ids=json.loads(task.source_asset_ids_json or "[]"),
        sizes=sizes,
        prompts={
            key: ReferencePromptPair(**value)
            for key, value in prompts.items()
            if isinstance(value, dict)
        },
        progress=progress if isinstance(progress, dict) else {},
        approved_candidate_index=task.approved_candidate_index,
        error_code=task.error_code,
        heartbeat_at=task.heartbeat_at,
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


def prepare_preview(
    project_id: int,
    payload: ReferencePromptPreviewRequest,
    *,
    session_factory: sessionmaker[Session] | None = None,
) -> ReferencePromptPreviewResponse:
    """在线程池内创建会话、提炼摘要并编译响应，绝不跨线程传递 ORM 对象。"""
    active_factory = session_factory or get_session_factory()
    with active_factory() as session:
        context = service(session).preview_reference_prompts(
            project_id=project_id,
            **payload.model_dump(),
        )
        return ReferencePromptPreviewResponse(
            entity_type=payload.entity_type,
            entity_id=payload.entity_id,
            reference_subject_id=payload.reference_subject_id,
            outfit_variant_id=payload.outfit_variant_id,
            subject_name=context["snapshot"]["name"],
            tool_preset_id=context["tool"].id,
            prompt_type=context["tool"].prompt_type.value,
            selected_roles=context["roles"],
            source_asset_ids=[asset.id for asset in context["sources"]],
            prompts=context["prompts"],
            canvas_asset_id=payload.canvas_asset_id,
            warnings=context["warnings"],
            sizes=context["sizes"],
            visual_profiles=context["visual_profiles"],
        )


@router.post("/projects/{project_id}/prompt-preview", response_model=ReferencePromptPreviewResponse)
async def preview(
    project_id: int,
    payload: ReferencePromptPreviewRequest,
    request: Request,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
):
    try:
        return await reference_prompt_runtime.run(
            partial(prepare_preview, project_id, payload, session_factory=session_factory)
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc


@router.post("/projects/{project_id}/prompt-preview/batch")
async def preview_batch(
    project_id: int,
    payload: ReferencePromptBatchPreviewRequest,
    request: Request,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
):
    """后端一次接收所有对象，专用五线程池调度，逐项推送开始和完成状态。"""
    locale = request_locale(request)

    async def generator():
        yield sse_event(
            "accepted",
            {
                "project_id": project_id,
                "total": len(payload.items),
                "concurrency": REFERENCE_PROMPT_WORKERS,
            },
        )
        owner_locks = {}

        def prepare_item(item):
            owner = (
                item.entity_type,
                item.entity_id
                if item.entity_type == VisualEntityType.CHARACTER
                else item.reference_subject_id or item.entity_id,
            )
            with owner_locks[owner]:
                return prepare_preview(project_id, item, session_factory=session_factory)

        for item in payload.items:
            owner = (
                item.entity_type,
                item.entity_id
                if item.entity_type == VisualEntityType.CHARACTER
                else item.reference_subject_id or item.entity_id,
            )
            owner_locks.setdefault(owner, Lock())
        operations = [partial(prepare_item, item) for item in payload.items]
        completed = failed = 0
        async for index, state, value in reference_prompt_runtime.stream(operations):
            event = {"project_id": project_id, "index": index, "status": state.value}
            if state == CompilationStatus.SUCCEEDED:
                completed += 1
                event["preview"] = value.model_dump(mode="json")
            elif state == CompilationStatus.FAILED:
                failed += 1
                event["error"] = sse_error_payload(value, locale)
            yield sse_event("item", event)
        yield sse_event(
            "done",
            {
                "project_id": project_id,
                "total": len(payload.items),
                "completed": completed,
                "failed": failed,
            },
        )

    return EventSourceResponse(generator(), headers=SSE_HEADERS, ping=5)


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
    response_model=ReferenceTaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_task(
    project_id: int,
    payload: CreateReferenceTaskRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    try:
        task = service(session).create_reference_task(
            project_id=project_id,
            **payload.model_dump(),
        )
        result = reference_task_response(task)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    reference_generation_runtime.submit(task.id)
    return result


@router.post(
    "/projects/{project_id}/generation-tasks/batch",
    response_model=ReferenceTaskListResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_batch(
    project_id: int,
    payload: CreateReferenceBatchRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    """整批持久化成功后再入队，关闭页面不会中断后续对象的生成。"""
    try:
        tasks = service(session).create_reference_tasks(
            project_id=project_id,
            items=[item.model_dump() for item in payload.items],
        )
        result = ReferenceTaskListResponse(items=[reference_task_response(task) for task in tasks])
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    for task in result.items:
        reference_generation_runtime.submit(task.id)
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


@router.get("/generation-tasks/{task_id}/events")
def events(
    task_id: int,
    request: Request,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
):
    """只发布持久化快照，离页和连接重建不会改变正在运行的任务。"""

    async def generator():
        previous = None
        while True:
            with session_factory() as session:
                try:
                    payload = reference_task_response(service(session).get_task(task_id)).model_dump(
                        mode="json"
                    )
                except Exception as exc:
                    yield sse_event("error", sse_error_payload(exc, request_locale(request)))
                    return
            serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False)
            if serialized != previous:
                yield sse_event("progress", payload)
                previous = serialized
            if payload["status"] in {"succeeded", "failed", "suspended"}:
                yield sse_event("done", payload)
                return
            await asyncio.sleep(1)

    return EventSourceResponse(generator(), headers=SSE_HEADERS, ping=5)


@router.post("/generation-tasks/{task_id}/suspend", response_model=ReferenceTaskResponse)
def suspend(
    task_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    try:
        return reference_task_response(service(session).suspend_task(task_id))
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc


@router.post(
    "/generation-tasks/{task_id}/continue",
    response_model=ReferenceTaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def continue_task(
    task_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    try:
        task = service(session).prepare_continue(task_id)
        result = reference_task_response(task)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    reference_generation_runtime.submit(task.id)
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


@router.get("/images/{image_id}/file")
def image_file(
    image_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    try:
        path, mime_type = service(session).artifact_file(image_id)
        return FileResponse(path, media_type=mime_type)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
