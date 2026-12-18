from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from backend.api.schemas.project import (
    CreateProjectRequest,
    ProjectListResponse,
    ProjectResponse,
    UpdateProjectRequest,
)
from backend.db.session import get_session
from backend.i18n.errors import http_exception
from backend.i18n.locale import request_locale
from backend.models.comic import ComicProject
from backend.repositories.comic_repository import ComicRepository
from backend.services.project_service import ProjectService


router = APIRouter(prefix="/api/projects", tags=["projects"])


def project_to_response(
    project: ComicProject,
    *,
    has_pending_character_extraction: bool = False,
) -> ProjectResponse:
    """把 ORM 对象转换为 API 响应，避免路由直接暴露数据库模型。"""

    return ProjectResponse(
        id=project.id,
        title=project.title,
        has_pending_character_extraction=has_pending_character_extraction,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


def _service(db_session: Session) -> ProjectService:
    return ProjectService(ComicRepository(db_session))


@router.get("", response_model=ProjectListResponse)
def list_projects(db_session: Session = Depends(get_session)) -> ProjectListResponse:
    """读取全部项目，当前 MVP 暂不做分页。"""

    service = _service(db_session)
    projects = service.list_projects()
    pending_ids = service.pending_extraction_project_ids([p.id for p in projects])
    return ProjectListResponse(
        items=[
            project_to_response(
                project,
                has_pending_character_extraction=project.id in pending_ids,
            )
            for project in projects
        ]
    )


@router.post("", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
def create_project(
    request: CreateProjectRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ProjectResponse:
    """创建项目；标题空白校验放在 Service 层统一处理。"""

    try:
        project = _service(db_session).create_project(title=request.title)
        return project_to_response(project)
    except ValueError as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.get("/{project_id}", response_model=ProjectResponse)
def get_project(
    project_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ProjectResponse:
    """读取单个项目；不存在时返回 404。"""

    try:
        service = _service(db_session)
        project = service.get_project(project_id)
        pending = project.id in service.pending_extraction_project_ids([project.id])
        return project_to_response(project, has_pending_character_extraction=pending)
    except ValueError as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.put("/{project_id}", response_model=ProjectResponse)
def update_project(
    project_id: int,
    request: UpdateProjectRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ProjectResponse:
    """更新项目标题；空标题返回 400，项目不存在返回 404。"""

    try:
        service = _service(db_session)
        project = service.update_project(project_id=project_id, title=request.title)
        pending = project.id in service.pending_extraction_project_ids([project.id])
        return project_to_response(project, has_pending_character_extraction=pending)
    except ValueError as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(
    project_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> Response:
    """硬删除项目；前端负责二次确认，后端执行实际删除。"""

    try:
        _service(db_session).delete_project(project_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except ValueError as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
