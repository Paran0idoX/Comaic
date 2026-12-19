"""把个人笔记和作者明确采用的决定分开，引用只指向会话中的可见消息。"""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.orm import Session

from backend.api.schemas.outline import OutlineVersionResponse
from backend.api.serializers.outline import outline_version_to_response
from backend.db.session import get_session
from backend.i18n.errors import AppError
from backend.models.enums import DecisionState, SessionPurpose
from backend.repositories.comic_repository import ComicRepository
from backend.services.outline_service import OutlineService

router = APIRouter(prefix="/api/outline", tags=["outline"])


class DecisionRequest(BaseModel, extra="forbid"):
    session_id: int = Field(gt=0)
    content: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
    ]
    state: DecisionState
    message_id: str | None
    decision_id: int | None = Field(gt=0)
    revision: int | None = Field(gt=0)


class DecisionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    revision: int
    state: DecisionState
    content: str
    message_id: str | None


class TargetRequest(BaseModel, extra="forbid"):
    target_pages: int | None = Field(ge=1, le=500)


def _thread(repo: ComicRepository, project_id: int):
    thread = repo.get_latest_session(
        project_id=project_id, purpose=SessionPurpose.OUTLINE
    )
    if not thread:
        raise AppError("session.not_found", status_code=404)
    return thread


@router.get("/projects/{project_id}/decisions")
async def list_decisions(project_id: int, db: Session = Depends(get_session)):
    repo = ComicRepository(db)
    thread = _thread(repo, project_id)
    session_id, thread_id = thread.id, thread.thread_id
    rows = [
        DecisionResponse.model_validate(item) for item in repo.decisions(session_id)
    ]
    repo.rollback()
    sources = await OutlineService.load_conversation_messages(thread_id=thread_id)
    return {"session_id": session_id, "decisions": rows, "sources": sources}


@router.post("/projects/{project_id}/decisions", response_model=DecisionResponse)
async def write_decision(
    project_id: int, body: DecisionRequest, db: Session = Depends(get_session)
):
    repo = ComicRepository(db)
    thread = _thread(repo, project_id)
    if thread.id != body.session_id:
        raise AppError("outline.session_invalid", status_code=409)
    if body.message_id is not None and body.decision_id is None:
        thread_id = thread.thread_id
        repo.rollback()
        sources = await OutlineService.load_conversation_messages(thread_id=thread_id)
        if not any(row.get("message_id") == body.message_id for row in sources):
            raise AppError("outline.session_invalid", status_code=409)
    return repo.edit_decision(**body.model_dump())


@router.patch("/versions/{version_id}/target", response_model=OutlineVersionResponse)
def save_target(
    version_id: int, body: TargetRequest, db: Session = Depends(get_session)
):
    return outline_version_to_response(
        ComicRepository(db).save_outline_target(version_id, body.target_pages)
    )
