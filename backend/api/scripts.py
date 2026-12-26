"""剧本、Step 1 分段规划与 Step 2 分页脚本 API 路由。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from backend.api.schemas.jobs import job_to_response
from backend.api.schemas.script import (
    ComicScriptJobResponse,
    ComicScriptResponse,
    ConfirmScriptPlanResponse,
    CreateComicScriptRequest,
    GenerateScriptPlanRequest,
    PreviewScriptPlanImpactResponse,
    ReviewScriptPagesRequest,
    SaveScriptPlanRequest,
    SaveScriptPlanResponse,
    ScriptPageListResponse,
    ScriptPageResponse,
    ScriptPlanImpactSummary,
    ScriptSceneListResponse,
    ScriptSectionCharacterListResponse,
    ScriptSectionListResponse,
    UpdateComicScriptRequest,
    UpdatePageScriptRequest,
    WriteScriptPagesRequest,
)
from backend.api.serializers.scripts import (
    page_to_response,
    scene_item_to_response,
    script_to_response,
    section_character_to_response,
    section_to_response,
)
from backend.db.session import get_session
from backend.i18n.errors import http_exception
from backend.i18n.locale import request_locale
from backend.jobs.runner import JobRuntime, get_job_runtime
from backend.models.enums import JobLane
from backend.repositories.comic_repository import ComicRepository
from backend.services.script_plan_service import ScriptPlanService
from backend.services.script_writing_service import ScriptWritingService


router = APIRouter(prefix="/api/scripts", tags=["scripts"])
project_pages_router = APIRouter(prefix="/api/projects", tags=["scripts"])


def _script_responses(db_session: Session, scripts: list) -> list[ComicScriptResponse]:
    stats = ComicRepository(db_session).get_script_summary_stats(
        [item.id for item in scripts]
    )
    return [
        script_to_response(
            item,
            last_output_language=stats[item.id]["last_output_language"],
            generated_image_count=stats[item.id]["generated_image_count"],
            selected_image_count=stats[item.id]["selected_image_count"],
        )
        for item in scripts
    ]


def _script_response(db_session: Session, script) -> ComicScriptResponse:
    return _script_responses(db_session, [script])[0]


# ------------------------------------------------------------------
# 剧本容器（ComicScript）CRUD
# ------------------------------------------------------------------


@project_pages_router.get(
    "/{project_id}/scripts", response_model=list[ComicScriptResponse]
)
def list_project_scripts(
    project_id: int,
    http_request: Request,
    outline_version_id: int | None = None,
    db_session: Session = Depends(get_session),
) -> list[ComicScriptResponse]:
    service = ScriptPlanService(ComicRepository(db_session))
    try:
        scripts = service.list_scripts(
            project_id=project_id,
            outline_version_id=outline_version_id,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return _script_responses(db_session, scripts)


@project_pages_router.post(
    "/{project_id}/scripts",
    response_model=ComicScriptResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_project_script(
    project_id: int,
    request: CreateComicScriptRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ComicScriptResponse:
    service = ScriptPlanService(ComicRepository(db_session))
    try:
        script = service.create_script(
            project_id=project_id,
            outline_version_id=request.outline_version_id,
            title=request.title,
            total_pages=request.total_pages,
            user_requirement=request.user_requirement,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return _script_response(db_session, script)


@router.get("/{script_id}", response_model=ComicScriptResponse)
def get_script(
    script_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ComicScriptResponse:
    service = ScriptPlanService(ComicRepository(db_session))
    try:
        script = service.get_script(script_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return _script_response(db_session, script)


@router.put("/{script_id}", response_model=ComicScriptResponse)
def update_script(
    script_id: int,
    request: UpdateComicScriptRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ComicScriptResponse:
    service = ScriptPlanService(ComicRepository(db_session))
    try:
        script = service.update_script(
            script_id=script_id,
            title=request.title,
            total_pages=request.total_pages,
            user_requirement=request.user_requirement,
            has_user_requirement="user_requirement" in request.model_fields_set,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return _script_response(db_session, script)


@router.delete("/{script_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_script(
    script_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> Response:
    service = ScriptPlanService(ComicRepository(db_session))
    try:
        service.delete_script(script_id=script_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------
# Step 1：分段规划生成、人工编辑、确认与解锁
# ------------------------------------------------------------------


@router.post(
    "/{script_id}/plan/generate",
    response_model=ComicScriptJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def generate_script_plan(
    script_id: int,
    request: GenerateScriptPlanRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> ComicScriptJobResponse:
    service = ScriptPlanService(ComicRepository(db_session))
    locale = request_locale(http_request)
    try:
        script, job = service.submit_planning_job(
            script_id=script_id,
            user_requirement=request.user_requirement,
            output_language=request.output_language,
            ui_locale=locale,
        )
        result = ComicScriptJobResponse(
            job=job_to_response(job),
            script=_script_response(db_session, script),
        )
    except Exception as exc:
        raise http_exception(exc, locale) from exc
    runtime.wake_lane(JobLane.LLM)
    return result


@router.post(
    "/{script_id}/plan/preview-impact",
    response_model=PreviewScriptPlanImpactResponse,
)
def preview_script_plan_impact(
    script_id: int,
    request: SaveScriptPlanRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> PreviewScriptPlanImpactResponse:
    service = ScriptPlanService(ComicRepository(db_session))
    try:
        impact = service.preview_plan_impact(
            script_id=script_id,
            total_pages=request.total_pages,
            sections=[item.model_dump() for item in request.sections],
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return PreviewScriptPlanImpactResponse.model_validate(impact)


@router.put("/{script_id}/plan", response_model=SaveScriptPlanResponse)
def save_script_plan(
    script_id: int,
    request: SaveScriptPlanRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> SaveScriptPlanResponse:
    service = ScriptPlanService(ComicRepository(db_session))
    try:
        script, sections, impact_summary = service.save_manual_plan_with_impact(
            script_id=script_id,
            total_pages=request.total_pages,
            sections=[item.model_dump() for item in request.sections],
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return SaveScriptPlanResponse(
        script=_script_response(db_session, script),
        sections=[section_to_response(sec, include_pages=True) for sec in sections],
        impact_summary=ScriptPlanImpactSummary.model_validate(impact_summary),
    )


@router.post("/{script_id}/plan/confirm", response_model=ConfirmScriptPlanResponse)
def confirm_script_plan(
    script_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ConfirmScriptPlanResponse:
    service = ScriptPlanService(ComicRepository(db_session))
    try:
        script, drafts = service.confirm_plan(script_id=script_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return ConfirmScriptPlanResponse(
        script=_script_response(db_session, script),
        created_outfits=int(drafts.get("created_outfits", 0)),
        reused_outfits=int(drafts.get("reused_outfits", 0)),
        preserved_outfits=int(drafts.get("preserved_outfits", 0)),
        skipped_characters=int(drafts.get("skipped_characters", 0)),
    )


@router.post("/{script_id}/plan/unlock", response_model=ComicScriptResponse)
def unlock_script_plan(
    script_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ComicScriptResponse:
    service = ScriptPlanService(ComicRepository(db_session))
    try:
        script = service.unlock_plan(script_id=script_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return _script_response(db_session, script)


# ------------------------------------------------------------------
# Step 2：分段/页面查询、写稿、复审与人工编辑
# ------------------------------------------------------------------


@router.get("/{script_id}/sections", response_model=ScriptSectionListResponse)
def list_script_sections(
    script_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptSectionListResponse:
    service = ScriptWritingService(ComicRepository(db_session))
    try:
        sections = service.list_script_sections(script_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    all_pages = [page for sec in sections for page in sec.pages]
    annotations_by_page_id = service.get_page_review_annotations(all_pages)
    return ScriptSectionListResponse(
        items=[
            section_to_response(
                sec, include_pages=True, annotations_by_page_id=annotations_by_page_id
            )
            for sec in sections
        ]
    )


@router.get("/{script_id}/pages", response_model=ScriptPageListResponse)
def list_script_pages(
    script_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptPageListResponse:
    service = ScriptWritingService(ComicRepository(db_session))
    try:
        pages = service.list_script_pages(script_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    annotations_by_page_id = service.get_page_review_annotations(pages)
    return ScriptPageListResponse(
        items=[
            page_to_response(page, review_annotations=annotations_by_page_id.get(page.id))
            for page in pages
        ]
    )


@router.get("/{script_id}/scenes", response_model=ScriptSceneListResponse)
def list_script_scenes(
    script_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptSceneListResponse:
    service = ScriptWritingService(ComicRepository(db_session))
    try:
        scenes = service.list_script_scenes(script_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return ScriptSceneListResponse(items=[scene_item_to_response(s) for s in scenes])


@router.get(
    "/{script_id}/characters", response_model=ScriptSectionCharacterListResponse
)
def list_script_characters(
    script_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptSectionCharacterListResponse:
    service = ScriptWritingService(ComicRepository(db_session))
    try:
        characters = service.list_script_section_characters(script_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return ScriptSectionCharacterListResponse(
        items=[section_character_to_response(c) for c in characters]
    )


@router.post(
    "/{script_id}/write",
    response_model=ComicScriptJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def write_script_pages(
    script_id: int,
    request: WriteScriptPagesRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> ComicScriptJobResponse:
    service = ScriptWritingService(ComicRepository(db_session))
    locale = request_locale(http_request)
    try:
        script, job = service.submit_writing_job(
            script_id=script_id,
            section_ids=request.section_ids,
            page_nos=request.page_nos,
            overwrite_passed=request.overwrite_passed,
            outdated_only=request.outdated_only,
            user_requirement=request.user_requirement,
            output_language=request.output_language,
            ui_locale=locale,
        )
        result = ComicScriptJobResponse(
            job=job_to_response(job),
            script=_script_response(db_session, script),
            skipped_manual_page_nos=list(
                (job.params or {}).get("skipped_manual_page_nos") or []
            ),
        )
    except Exception as exc:
        raise http_exception(exc, locale) from exc
    runtime.wake_lane(JobLane.LLM)
    return result


@router.post(
    "/{script_id}/review",
    response_model=ComicScriptJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def review_script_pages(
    script_id: int,
    request: ReviewScriptPagesRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> ComicScriptJobResponse:
    service = ScriptWritingService(ComicRepository(db_session))
    locale = request_locale(http_request)
    try:
        script, job = service.submit_review_job(
            expected_pages={
                n: (target.page_id, target.plan_version) for n, target in request.expected_pages.items()
            },
            script_id=script_id,
            output_language=request.output_language,
            ui_locale=locale,
        )
        result = ComicScriptJobResponse(
            job=job_to_response(job),
            script=_script_response(db_session, script),
        )
    except Exception as exc:
        raise http_exception(exc, locale) from exc
    runtime.wake_lane(JobLane.LLM)
    return result


@router.put("/pages/{page_id}", response_model=ScriptPageResponse)
def update_page_script(
    page_id: int,
    request: UpdatePageScriptRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptPageResponse:
    service = ScriptWritingService(ComicRepository(db_session))
    try:
        page = service.update_manual_page_script(
            page_id=page_id, expected_updated_at=request.expected_updated_at,
            visual_description=request.visual_description,
            composition=request.composition,
            temporary_state=request.temporary_state,
            dialogue=request.dialogue,
            **request.model_dump(
                exclude_unset=True,
                include={"scene_id", "section_character_ids", "scene_conditions"},
            ),
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return page_to_response(page)


@router.delete("/pages/{page_id}/script", response_model=ScriptPageResponse)
def clear_page_script(
    page_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptPageResponse:
    service = ScriptWritingService(ComicRepository(db_session))
    try:
        page = service.clear_page_script(page_id=page_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return page_to_response(page)


@router.post("/pages/{page_id}/approve-manual", response_model=ScriptPageResponse)
def approve_manual_page_script(
    page_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ScriptPageResponse:
    """对单页脚本执行本地结构校验并直接标记审查通过，不依赖 LLM 配置。"""

    service = ScriptWritingService(ComicRepository(db_session))
    try:
        page = service.approve_manual_page(page_id=page_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return page_to_response(page)
