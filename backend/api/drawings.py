"""绘制版路由。请求必须携带明确版本，任务继续时独立校验批次归属。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.orm import Session

from backend.db.session import get_session
from backend.repositories.drawing_repository import DrawingRepository
from backend.services.drawing_service import DrawingService

router = APIRouter(prefix="/api", tags=["drawing-versions"])


def require_drawing(
    request: Request,
    drawing_version_id: Annotated[int, Query(gt=0)],
    session: Session = Depends(get_session),
):
    return DrawingService(DrawingRepository(session)).require_scope(
        drawing_version_id,
        request.url.path,
        request.path_params,
    )


def authoring_only(request: Request, session: Session = Depends(get_session)):
    repo = DrawingRepository(session)
    if request.method == "GET" and request.url.path.endswith(
        ("/pages", "/characters", "/scenes")
    ):
        raw = request.query_params.get("drawing_version_id")
        if raw and raw.isdecimal():
            DrawingService(repo).require_scope(
                int(raw), request.url.path, request.path_params
            )
            return
    repo.authoring_only(request.path_params)


class DrawingFields(BaseModel, extra="forbid"):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ]
    style_text: str | None = Field(max_length=4000)


class NewDrawing(DrawingFields):
    source_id: int | None = Field(gt=0)


class EditDrawing(DrawingFields):
    revision: int = Field(gt=0)


class DrawingInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    script_id: int
    render_project_id: int
    render_script_id: int
    name: str
    style_text: str | None
    style_revision: int
    revision: int


class PageInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    page_id: int
    render_page_id: int
    source_revision: int
    needs_review: bool


@router.get("/scripts/{script_id}/drawing-versions", response_model=list[DrawingInfo])
def versions(script_id: int, session: Session = Depends(get_session)):
    repo = DrawingRepository(session)
    repo.authoring_only({"script_id": script_id})
    return repo.list(script_id)


@router.post(
    "/scripts/{script_id}/drawing-versions", response_model=DrawingInfo, status_code=201
)
def create_version(
    script_id: int, request: NewDrawing, session: Session = Depends(get_session)
):
    return DrawingService(DrawingRepository(session)).create(
        script_id, **request.model_dump()
    )


@router.patch("/drawing-versions/{version_id}", response_model=DrawingInfo)
def change_version(
    version_id: int, request: EditDrawing, session: Session = Depends(get_session)
):
    return DrawingService(DrawingRepository(session)).change(
        version_id, **request.model_dump()
    )


@router.get("/drawing-versions/{version_id}/pages", response_model=list[PageInfo])
def pages(version_id: int, session: Session = Depends(get_session)):
    repo = DrawingRepository(session)
    repo.get(version_id)
    return repo.pages(version_id)


@router.get("/scripts/{script_id}/drawing-impact")
def drawing_impact(script_id: int, session: Session = Depends(get_session)):
    """给共享剧本返回按源页定位的影响清单，不把某个版本的提示词当成共享内容。"""
    from backend.repositories.image_spec_repository import ImageSpecRepository
    from backend.services.image_spec_service import ImageSpecService

    repo = DrawingRepository(session)
    repo.authoring_only({"script_id": script_id})
    service = ImageSpecService(ImageSpecRepository(session))
    result = []
    for version in repo.list(script_id):
        pages = {page.render_page_id: page for page in repo.pages(version.id)}
        for spec in service.list_script_specs(script_id=version.render_script_id):
            link = pages[spec["page_id"]]
            result.append(
                {
                    "drawing_version_id": version.id,
                    "name": version.name,
                    "page_id": link.page_id,
                    "page_no": spec["page_no"],
                    "spec_stale": spec["spec_stale"],
                    "needs_review": link.needs_review,
                }
            )
    return result


class ReuseRequest(BaseModel, extra="forbid"):
    source_id: int = Field(gt=0)
    asset_ids: list[Annotated[int, Field(gt=0)]] = Field(min_length=1)


@router.get("/drawing-versions/{version_id}/references")
def available_references(
    version_id: int, source_id: int, session: Session = Depends(get_session)
):
    from backend.storage import object_url

    return [
        {
            "id": item.id,
            "object_id": item.object_id,
            "object_url": object_url(item.object_id),
            "role": item.role,
            "name": name,
        }
        for item, _, name, _ in DrawingRepository(session).reuse_candidates(
            version_id, source_id
        )
    ]


@router.post("/drawing-versions/{version_id}/references", status_code=204)
def reuse_references(
    version_id: int, payload: ReuseRequest, session: Session = Depends(get_session)
):
    DrawingRepository(session).reuse_assets(
        version_id, payload.source_id, payload.asset_ids
    )
