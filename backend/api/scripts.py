from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.orm import Session

from backend.api.schemas.jobs import job_to_response
from backend.api.schemas.script import (
    ContinueBatchScriptRequest,
    CreatePageScriptRequest,
    GenerateBatchScriptRequest,
    GenerateSinglePageScriptRequest,
    ReviewScriptPagesRequest,
    ScriptCharacterListResponse,
    ScriptPageListResponse,
    ScriptPageResponse,
    ScriptSceneListResponse,
    ScriptSectionListResponse,
    ScriptTaskJobResponse,
    ScriptTaskResponse,
    UpdatePageScriptRequest,
)
from backend.api.serializers.scripts import (
    character_to_response,
    page_to_response,
    scene_to_response,
    section_to_response,
    task_to_response,
)
from backend.db.session import get_session
from backend.i18n.errors import AppError, http_exception
from backend.i18n.locale import request_locale
from backend.jobs.runner import JobRuntime, get_job_runtime
from backend.models.enums import (
    JobLane,
    ScriptGenerationMode,
    ScriptGenerationTaskStatus,
)
from backend.repositories.comic_repository import ComicRepository
from backend.services.script_service import ScriptService


router = APIRouter(prefix="/api/scripts", tags=["scripts"])
project_pages_router = APIRouter(prefix="/api/projects", tags=["scripts"])


@router.post(
    "/pages/generate",
    response_model=ScriptTaskJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def generate_single_page_script(
    request: GenerateSinglePageScriptRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> ScriptTaskJobResponse:
    """单事务校验、冻结快照并提交单页脚本生成后台 Job，立即返回 202。"""

    service = ScriptService(ComicRepository(db_session))
    locale = request_locale(http_request)
    try:
        task, job = service.submit_single_page_script_task(
            project_id=request.project_id,
            page_no=request.page_no,
            total_pages=request.total_pages,
            outline_version_id=request.outline_version_id,
            user_requirement=request.user_requirement,
            output_language=request.output_language,
            ui_locale=locale,
        )
        result = ScriptTaskJobResponse(
            job=job_to_response(job),
            task=task_to_response(task),
        )
    except Exception as exc:
        raise http_exception(exc, locale) from exc
    runtime.wake_lane(JobLane.LLM)
    return result


@router.post(
    "/batch",
    response_model=ScriptTaskJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def start_batch_script_generation(
    request: GenerateBatchScriptRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> ScriptTaskJobResponse:
    """单事务校验、冻结快照并提交批量分页脚本生成后台 Job，立即返回 202。"""

    service = ScriptService(ComicRepository(db_session))
    locale = request_locale(http_request)
    try:
        task, job = service.submit_batch_script_task(
            project_id=request.project_id,
            total_pages=request.total_pages,
            outline_version_id=request.outline_version_id,
            user_requirement=request.user_requirement,
            output_language=request.output_language,
            ui_locale=locale,
        )
        result = ScriptTaskJobResponse(
            job=job_to_response(job),
            task=task_to_response(task),
        )
    except Exception as exc:
        raise http_exception(exc, locale) from exc
    runtime.wake_lane(JobLane.LLM)
    return result


@router.post(
    "/tasks/{task_id}/continue",
    response_model=ScriptTaskJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def continue_script_generation(
    task_id: int,
    request: ContinueBatchScriptRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> ScriptTaskJobResponse:
    """单事务校验并续跑未完成的批量或单页脚本任务，立即返回 202。"""

    service = ScriptService(ComicRepository(db_session))
    locale = request_locale(http_request)
    try:
        task, job = service.submit_continue_script_task(
            task_id=task_id,
            user_requirement=request.user_requirement,
            output_language=request.output_language,
            ui_locale=locale,
        )
        result = ScriptTaskJobResponse(
            job=job_to_response(job),
            task=task_to_response(task),
        )
    except Exception as exc:
        raise http_exception(exc, locale) from exc
    runtime.wake_lane(JobLane.LLM)
    return result


@router.post(
    "/tasks/{task_id}/review",
    response_model=ScriptTaskJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def review_script_pages(
    task_id: int,
    request: ReviewScriptPagesRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> ScriptTaskJobResponse:
    """单事务校验并提交已有脚本复审后台 Job；与生成任务共享 target active_key 互斥。"""

    service = ScriptService(ComicRepository(db_session))
    locale = request_locale(http_request)
    try:
        task, job = service.submit_review_script_pages(
            task_id=task_id,
            page_nos=request.page_nos,
            output_language=request.output_language,
            ui_locale=locale,
        )
        result = ScriptTaskJobResponse(
            job=job_to_response(job),
            task=task_to_response(task),
        )
    except Exception as exc:
        raise http_exception(exc, locale) from exc
    runtime.wake_lane(JobLane.LLM)
    return result


@router.get("/tasks/{task_id}", response_model=ScriptTaskResponse)
def get_script_task(
    task_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptTaskResponse:
    """查询分页脚本生成任务状态。"""

    service = ScriptService(ComicRepository(db_session))
    try:
        task = service.get_script_task(task_id)
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return task_to_response(task)


@router.get("/tasks/{task_id}/pages", response_model=ScriptPageListResponse)
def list_script_task_pages(
    task_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptPageListResponse:
    """读取指定脚本任务下的页面脚本，避免混入同项目其它任务。"""

    service = ScriptService(ComicRepository(db_session))
    try:
        pages = service.list_script_task_pages(task_id=task_id)
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    annotations_by_page_id = service.get_page_review_annotations(pages)
    return ScriptPageListResponse(
        items=[
            page_to_response(page, review_annotations=annotations_by_page_id.get(page.id))
            for page in pages
        ]
    )


@router.get("/tasks/{task_id}/sections", response_model=ScriptSectionListResponse)
def list_script_task_sections(
    task_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptSectionListResponse:
    """读取脚本任务下的分段及其页面，便于前端按分段展示。"""

    service = ScriptService(ComicRepository(db_session))
    try:
        sections = service.list_script_task_sections(task_id=task_id)
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    all_pages = [page for section in sections for page in section.pages]
    annotations_by_page_id = service.get_page_review_annotations(all_pages)
    return ScriptSectionListResponse(
        items=[
            section_to_response(section, annotations_by_page_id=annotations_by_page_id)
            for section in sections
        ]
    )


@router.get("/tasks/{task_id}/scenes", response_model=ScriptSceneListResponse)
def list_script_task_scenes(
    task_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptSceneListResponse:
    """读取脚本任务下的中心化场景设定。"""

    service = ScriptService(ComicRepository(db_session))
    try:
        scenes = service.list_script_scenes(task_id=task_id)
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return ScriptSceneListResponse(items=[scene_to_response(scene) for scene in scenes])


@router.get("/tasks/{task_id}/characters", response_model=ScriptCharacterListResponse)
def list_script_task_characters(
    task_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptCharacterListResponse:
    """读取脚本任务下的中心化角色设定。"""

    service = ScriptService(ComicRepository(db_session))
    try:
        characters = service.list_script_characters(task_id=task_id)
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return ScriptCharacterListResponse(
        items=[character_to_response(character) for character in characters]
    )


@router.delete("/tasks/{task_id}/sections", response_model=ScriptSectionListResponse)
def delete_script_task_sections(
    task_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptSectionListResponse:
    """删除脚本任务下全部分段，并同步删除这些分段下的页面。"""

    service = ScriptService(ComicRepository(db_session))
    try:
        service.delete_script_task_sections(task_id=task_id)
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return ScriptSectionListResponse(items=[])


@project_pages_router.get("/{project_id}/pages", response_model=ScriptPageListResponse)
def list_project_pages(
    project_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptPageListResponse:
    """按页码读取项目页面脚本。"""

    service = ScriptService(ComicRepository(db_session))
    try:
        pages = service.list_project_pages(project_id=project_id)
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    annotations_by_page_id = service.get_page_review_annotations(pages)
    return ScriptPageListResponse(
        items=[
            page_to_response(page, review_annotations=annotations_by_page_id.get(page.id))
            for page in pages
        ]
    )


@project_pages_router.get("/{project_id}/script-tasks", response_model=list[ScriptTaskResponse])
def list_project_script_tasks(
    project_id: int,
    http_request: Request,
    outline_version_id: int | None = None,
    mode: str | None = None,
    task_status: str | None = Query(default=None, alias="status"),
    db_session: Session = Depends(get_session),
) -> list[ScriptTaskResponse]:
    """按项目和可选大纲版本读取脚本任务，供分页脚本页选择历史任务。"""

    parsed_mode = None
    parsed_status = None
    try:
        if mode is not None:
            parsed_mode = ScriptGenerationMode(mode)
        if task_status is not None:
            parsed_status = ScriptGenerationTaskStatus(task_status)
    except ValueError as exc:
        raise http_exception(ValueError("Invalid script task filter."), request_locale(http_request)) from exc

    service = ScriptService(ComicRepository(db_session))
    try:
        tasks = service.list_script_tasks(
            project_id=project_id,
            outline_version_id=outline_version_id,
            mode=parsed_mode,
            status=parsed_status,
        )
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return [task_to_response(task) for task in tasks]


@project_pages_router.delete("/{project_id}/pages", response_model=ScriptPageListResponse)
def delete_project_pages(
    project_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptPageListResponse:
    """硬删除项目下全部页面行；会同步删除页面候选图并保留出图任务历史。"""

    service = ScriptService(ComicRepository(db_session))
    try:
        service.delete_project_pages(project_id=project_id)
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return ScriptPageListResponse(items=[])


@project_pages_router.post("/{project_id}/pages/scripts", response_model=ScriptPageResponse)
def create_page_script(
    project_id: int,
    request: CreatePageScriptRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptPageResponse:
    """人工新增页面脚本；同页已存在时按 upsert 更新。"""

    service = ScriptService(ComicRepository(db_session))
    try:
        page = service.upsert_manual_page_script(
            project_id=project_id,
            page_no=request.page_no,
            task_id=request.task_id,
            summary=request.summary,
            characters=request.characters,
            clothing=request.clothing,
            scene=request.scene,
            composition=request.composition,
            character_action=request.character_action,
            dialogue=request.dialogue,
            **request.model_dump(exclude_unset=True, include={"scene_id", "character_ids", "scene_conditions"}),
        )
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return page_to_response(page)


@project_pages_router.put("/{project_id}/pages/{page_no}/script", response_model=ScriptPageResponse)
def update_page_script(
    project_id: int,
    page_no: int,
    request: UpdatePageScriptRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptPageResponse:
    """人工更新页面脚本。"""

    service = ScriptService(ComicRepository(db_session))
    try:
        page = service.upsert_manual_page_script(
            project_id=project_id,
            page_no=page_no,
            task_id=request.task_id,
            summary=request.summary,
            characters=request.characters,
            clothing=request.clothing,
            scene=request.scene,
            composition=request.composition,
            character_action=request.character_action,
            dialogue=request.dialogue,
            **request.model_dump(exclude_unset=True, include={"scene_id", "character_ids", "scene_conditions"}),
        )
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return page_to_response(page)


@project_pages_router.delete("/{project_id}/pages/{page_no}/script", response_model=ScriptPageResponse)
def clear_page_script(
    project_id: int,
    page_no: int,
    http_request: Request,
    task_id: int | None = None,
    db_session: Session = Depends(get_session),
) -> ScriptPageResponse:
    """人工清空页面脚本；保留页面记录。"""

    service = ScriptService(ComicRepository(db_session))
    try:
        page = service.clear_page_script(project_id=project_id, page_no=page_no, task_id=task_id)
    except (ValueError, AppError) as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return page_to_response(page)
