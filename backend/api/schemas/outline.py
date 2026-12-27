"""大纲版本、项目级角色基准与显式提取 Diff 的 API Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from backend.api.schemas.jobs import JobResponse
from backend.models.enums import (
    AIOutputLanguage,
    CharacterVisualType,
    EntityLifecycleStatus,
)


class CreateOutlineSessionRequest(BaseModel):
    project_id: int = Field(gt=0)


class OutlineSessionResponse(BaseModel):
    session_id: int
    project_id: int
    thread_id: str
    purpose: str


class ProjectCharacterResponse(BaseModel):
    """项目级角色基准设定响应体。"""

    id: int
    project_id: int
    character_key: str
    name: str
    role: str
    background: str
    appearance: str
    default_hairstyle: str
    default_clothing: str
    default_accessories: str
    default_color_palette: str
    visual_type: CharacterVisualType
    source: str
    status: str
    created_at: datetime
    updated_at: datetime


class CreateProjectCharacterRequest(BaseModel):
    character_key: str | None = Field(default=None, max_length=120)
    name: str = Field(min_length=1, max_length=255)
    role: str = ""
    background: str = ""
    appearance: str = Field(min_length=1)
    default_hairstyle: str = ""
    default_clothing: str = ""
    default_accessories: str = ""
    default_color_palette: str = ""
    visual_type: CharacterVisualType = CharacterVisualType.STYLIZED_HUMAN


class UpdateProjectCharacterRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    role: str | None = None
    background: str | None = None
    appearance: str | None = Field(default=None, min_length=1)
    default_hairstyle: str | None = None
    default_clothing: str | None = None
    default_accessories: str | None = None
    default_color_palette: str | None = None
    visual_type: CharacterVisualType | None = None
    status: EntityLifecycleStatus | None = None


class OutlineReferencedScriptItem(BaseModel):
    id: int
    title: str


class CharacterUsageScriptItem(BaseModel):
    id: int
    title: str
    section_nos: list[int] = Field(default_factory=list)


class ProjectCharacterUsageResponse(BaseModel):
    id: int
    binding_count: int
    scripts: list[CharacterUsageScriptItem] = Field(default_factory=list)


class OutlineVersionResponse(BaseModel):
    """项目级大纲版本响应体。"""

    version_id: int
    project_id: int
    target_pages: int | None = None
    author_decisions: list[dict] = Field(default_factory=list)
    version_no: int
    outline: str
    source: str
    status: str
    created_at: datetime
    updated_at: datetime
    confirmed_at: datetime | None = None
    referenced_scripts: list[OutlineReferencedScriptItem] = Field(default_factory=list)


class CreateOutlineVersionRequest(BaseModel):
    content: str = Field(min_length=1)
    confirm: bool = False


class UpdateOutlineVersionRequest(BaseModel):
    content: str = Field(min_length=1)
    save_as_new: bool = False


class OutlineMessageResponse(BaseModel):
    message_id: str | None = None
    role: str
    content: str


class OutlineAskQuestionSchema(BaseModel):
    """结构化澄清问答卡片中的单个问题。"""

    id: str = Field(min_length=1, max_length=32)
    question: str = Field(min_length=1, max_length=300)
    options: list[str] = Field(min_length=2, max_length=6)
    multi_select: bool = False
    recommended: str | None = None


class OutlineAskCardSchema(BaseModel):
    """大纲共创交互式问答卡片载荷。"""

    ask_id: str = Field(min_length=1, max_length=64)
    questions: list[OutlineAskQuestionSchema] = Field(min_length=1, max_length=4)


class OutlineAskAnswerItemRequest(BaseModel, extra="forbid"):
    question_id: str = Field(min_length=1, max_length=32)
    question: str = Field(min_length=1, max_length=300)
    selected_options: list[str] = Field(default_factory=list, max_length=6)
    custom_text: str = Field(default="", max_length=1000)
    skipped: bool = False


class OutlineAskAnswersRequest(BaseModel, extra="forbid"):
    ask_id: str = Field(min_length=1, max_length=64)
    answers: list[OutlineAskAnswerItemRequest] = Field(default_factory=list, max_length=4)
    skipped_all: bool = False


class ExtractedCharacterPayload(BaseModel):
    character_key: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=255)
    role: str = ""
    background: str = ""
    appearance: str = Field(min_length=1)
    default_hairstyle: str = ""
    default_clothing: str = ""
    default_accessories: str = ""
    default_color_palette: str = ""


class CharacterFieldDiff(BaseModel):
    field: str
    current: str
    extracted: str


class CharacterExtractionDiffItem(BaseModel):
    change_type: Literal["added", "updated", "unchanged", "missing"]
    character_key: str
    existing_character_id: int | None = None
    current: ProjectCharacterResponse | None = None
    extracted: ExtractedCharacterPayload | None = None
    changed_fields: list[CharacterFieldDiff] = Field(default_factory=list)


class CharacterExtractionProposalResponse(BaseModel):
    id: int
    project_id: int
    outline_version_id: int | None = None
    job_id: int | None = None
    status: str
    items: list[CharacterExtractionDiffItem] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class ExtractCharactersRequest(BaseModel):
    outline_version_id: int | None = Field(default=None, gt=0)
    output_language: AIOutputLanguage | None = None


class ExtractCharactersJobResponse(BaseModel):
    job: JobResponse


class CharacterMergeDecisionItem(BaseModel):
    existing_character_id: int | None = Field(default=None, gt=0)
    character_key: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=255)
    role: str = ""
    background: str = ""
    appearance: str = Field(min_length=1)
    default_hairstyle: str = ""
    default_clothing: str = ""
    default_accessories: str = ""
    default_color_palette: str = ""
    visual_type: CharacterVisualType | None = None


class ApplyCharacterExtractionRequest(BaseModel):
    upserts: list[CharacterMergeDecisionItem] = Field(default_factory=list)
    archive_character_ids: list[int] = Field(default_factory=list)


class ApplyCharacterExtractionResponse(BaseModel):
    proposal: CharacterExtractionProposalResponse
    characters: list[ProjectCharacterResponse] = Field(default_factory=list)


class ResolveOutlineSessionResponse(OutlineSessionResponse):
    """复用或创建大纲会话后的完整初始工作台载荷。"""

    outline_versions: list[OutlineVersionResponse] = Field(default_factory=list)
    characters: list[ProjectCharacterResponse] = Field(default_factory=list)
    pending_extraction: CharacterExtractionProposalResponse | None = None
    pending_ask: OutlineAskCardSchema | None = None
    messages: list[OutlineMessageResponse] = Field(default_factory=list)


class OutlineChatStreamRequest(BaseModel, extra="forbid"):
    request_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    thread_id: str = Field(min_length=1)
    message: str = Field(default="")
    ask_answers: OutlineAskAnswersRequest | None = None
    output_language: AIOutputLanguage | None = None

    @model_validator(mode="after")
    def _validate_message_or_answers(self) -> "OutlineChatStreamRequest":
        if not self.message.strip() and self.ask_answers is None:
            raise ValueError("Either message or ask_answers must be provided.")
        return self
