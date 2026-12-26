"""核心业务 ORM 模型：覆盖项目大纲、项目级资产库、剧本规划与页面脚本、ImageSpec 与出图评测。"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Float,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.db.base import Base
from backend.db.types import JSONType, enum_column as db_enum_column
from backend.models.enums import (
    AIOutputLanguage,
    ApprovalStatus,
    CharacterExtractionProposalStatus,
    CharacterVisualType,
    ComicPageStatus,
    CompilationStatus,
    DecisionState,
    ConsistencyEvaluationStatus,
    ConsistencyTrackStatus,
    EntityLifecycleStatus,
    EntitySource,
    GenerationRunStatus,
    GenerationTaskKind,
    GenerationTaskStatus,
    ImageGenerationProvider,
    ImagePromptPresetKind,
    ImagePromptType,
    ImageSpecSource,
    LLMProvider,
    OutlineVersionStatus,
    PageScriptReviewStatus,
    PageScriptSource,
    ResolvedOutputLanguage,
    ScriptPlanStatus,
    ScriptSectionWritingStatus,
    SeedStrategy,
    SessionPurpose,
    VisualAssetRole,
    VisualAssetSource,
    VisualEntityType,
)
from backend.models.time import AwareUTCDateTime, utc_now


def enum_column(enum_type: type[Enum], **kwargs):
    """创建枚举字段，并把枚举的 value 存到数据库中。"""

    return mapped_column(db_enum_column(enum_type), **kwargs)


class TimestampMixin:
    """给需要时间戳的表复用 created_at / updated_at 字段。"""

    created_at: Mapped[datetime] = mapped_column(AwareUTCDateTime(), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        AwareUTCDateTime(),
        default=utc_now,
        onupdate=utc_now,
    )


# ---------------------------------------------------------------------------
# 对象存储与全局系统设置（跨项目共享）
# ---------------------------------------------------------------------------


class StoredObject(Base):
    """对象存储元数据表：所有图片与二进制资产通过 object_id 间接地引用内容寻址键。"""

    __tablename__ = "stored_object"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    size: Mapped[int] = mapped_column(Integer)
    content_type: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(
        AwareUTCDateTime(),
        default=utc_now,
        index=True,
    )


class ImagePromptPreset(TimestampMixin, Base):
    """视觉规格 Prompt 配置：维护 ShotPlanner 与不同表达类型的负向 Prompt。"""

    __tablename__ = "image_prompt_preset"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    kind: Mapped[ImagePromptPresetKind] = enum_column(ImagePromptPresetKind, index=True)
    content: Mapped[str] = mapped_column(Text)
    tag_content: Mapped[str] = mapped_column(Text, default="")
    natural_language_content: Mapped[str] = mapped_column(Text, default="")
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)


class ImageGenerationToolPreset(TimestampMixin, Base):
    """通用生图工具配置：支持 ComfyUI、OpenAI Images 兼容与 Gemini 原生协议。"""

    __tablename__ = "image_generation_tool_preset"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    provider: Mapped[ImageGenerationProvider] = enum_column(
        ImageGenerationProvider,
        index=True,
        default=ImageGenerationProvider.COMFYUI,
    )
    prompt_type: Mapped[ImagePromptType] = enum_column(
        ImagePromptType,
        index=True,
        default=ImagePromptType.NATURAL_LANGUAGE,
    )
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    capabilities: Mapped[dict[str, Any]] = mapped_column(
        JSONType,
        default=lambda: {"features": ["txt2img"], "limits": {}},
    )
    bindings: Mapped[dict[str, Any]] = mapped_column(
        JSONType,
        default=lambda: {"schema_version": 1, "bindings": []},
    )

    comfy_base_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    workflow: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONType, nullable=True)

    api_base_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    endpoint_path: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    api_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    model: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    size: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    response_format: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    seed_field_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    negative_prompt_field_name: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True
    )
    extra_body: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONType, nullable=True)


class LLMConfig(TimestampMixin, Base):
    """全局 LLM 配置表：一组 LangChain Provider/API Key 下维护多个模型名。"""

    __tablename__ = "llm_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    provider: Mapped[LLMProvider] = enum_column(
        LLMProvider,
        default=LLMProvider.OPENAI_COMPATIBLE,
    )
    base_url: Mapped[str] = mapped_column(Text)
    model_names: Mapped[list[str]] = mapped_column(JSONType, default=list)
    model_system_prompts: Mapped[Optional[dict[str, str]]] = mapped_column(
        JSONType, nullable=True
    )
    model_system_prompt_defaults: Mapped[Optional[dict[str, str]]] = mapped_column(
        JSONType, nullable=True
    )
    default_model: Mapped[str] = mapped_column(String(255))
    api_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)


class JevConfig(TimestampMixin, Base):
    """本地决策 API 单例配置；不会改变默认聊天模型或进入任务快照。"""

    __tablename__ = "jev_config"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("pass_threshold >= 0 AND pass_threshold <= 1", name="pass_threshold"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    base_url: Mapped[str] = mapped_column(Text, default="https://api.typesafe.ai")
    model: Mapped[str] = mapped_column(String(255), default="jev-1.13.0")
    api_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    script_supervisor_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    pass_threshold: Mapped[float] = mapped_column(Float, default=0.98)


class AppSettings(TimestampMixin, Base):
    """应用级配置表：保存不属于单个模型 API 组的全局运行参数。"""

    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    script_section_max_concurrency: Mapped[int] = mapped_column(Integer, default=10)
    ai_output_language: Mapped[AIOutputLanguage] = enum_column(
        AIOutputLanguage,
        default=AIOutputLanguage.FOLLOW_UI,
    )
    system_prompts: Mapped[Optional[dict[str, str]]] = mapped_column(
        JSONType, nullable=True
    )
    script_review_rules: Mapped[Optional[list[dict[str, Any]]]] = mapped_column(
        JSONType, nullable=True
    )


class ConsistencyEvaluationConfig(TimestampMixin, Base):
    """全局一致性准出阈值；每次评估还会保存不可变快照。"""

    __tablename__ = "consistency_evaluation_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    cids_cross_min: Mapped[float] = mapped_column(Float, default=0.45)
    cids_self_min: Mapped[float] = mapped_column(Float, default=0.60)
    csd_cross_min: Mapped[float] = mapped_column(Float, default=0.35)
    csd_self_min: Mapped[float] = mapped_column(Float, default=0.60)
    occm_min: Mapped[float] = mapped_column(Float, default=70.0)
    copy_paste_max: Mapped[float] = mapped_column(Float, default=0.30)


# ---------------------------------------------------------------------------
# 多对多关联表
# ---------------------------------------------------------------------------


script_section_scene_table = Table(
    "script_section_scene",
    Base.metadata,
    Column(
        "section_id",
        ForeignKey("script_section.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "scene_id",
        ForeignKey("project_scene.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)

comic_page_character_table = Table(
    "comic_page_character",
    Base.metadata,
    Column(
        "page_id",
        ForeignKey("comic_page.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "section_character_id",
        ForeignKey("script_section_character.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


# ---------------------------------------------------------------------------
# 第一层：项目、对话会话与大纲版本
# ---------------------------------------------------------------------------


class ComicProject(TimestampMixin, Base):
    """漫画项目根表：承载项目标题，大纲、角色/场景/物品资产与剧本各自独立建模。"""

    __tablename__ = "comic_project"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(255))

    sessions: Mapped[list["ConversationSession"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )
    outline_versions: Mapped[list["OutlineVersion"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )
    characters: Mapped[list["ProjectCharacter"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )
    character_extraction_proposals: Mapped[list["CharacterExtractionProposal"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )
    scenes: Mapped[list["ProjectScene"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )
    props: Mapped[list["ProjectProp"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )
    scripts: Mapped[list["ComicScript"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )
    pages: Mapped[list["ComicPage"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )
    tasks: Mapped[list["GenerationTask"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )


class ConversationSession(TimestampMixin, Base):
    """通用会话表：仅承载 LangGraph Checkpointer 记忆，不作为大纲版本的必选父级。"""

    __tablename__ = "conversation_session"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    thread_id: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    purpose: Mapped[SessionPurpose] = enum_column(
        SessionPurpose,
        default=SessionPurpose.OUTLINE,
    )

    project: Mapped["ComicProject"] = relationship(back_populates="sessions")
    outline_versions: Mapped[list["OutlineVersion"]] = relationship(
        back_populates="session",
    )


class OutlineVersion(TimestampMixin, Base):
    """项目级大纲版本表：支持对话产出与人工编辑，已确认或被剧本引用的版本受保护。"""

    __tablename__ = "outline_version"
    __table_args__ = (
        UniqueConstraint("project_id", "version_no", name="uq_outline_version_project_no"),
        UniqueConstraint("session_id", "request_id", name="uq_outline_session_request"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    session_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("conversation_session.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    request_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    target_pages: Mapped[Optional[int]] = mapped_column(Integer)
    author_decisions: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, default=list, server_default="[]")
    version_no: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    source: Mapped[EntitySource] = enum_column(
        EntitySource,
        default=EntitySource.AI,
    )
    status: Mapped[OutlineVersionStatus] = enum_column(
        OutlineVersionStatus,
        default=OutlineVersionStatus.ACTIVE,
        index=True,
    )
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(),
        nullable=True,
    )

    project: Mapped["ComicProject"] = relationship(back_populates="outline_versions")
    session: Mapped[Optional["ConversationSession"]] = relationship(
        back_populates="outline_versions"
    )
    scripts: Mapped[list["ComicScript"]] = relationship(
        back_populates="outline_version",
    )


# ---------------------------------------------------------------------------
# 第二层：项目级资产真值层（角色、提取草案、服装造型、固定场景、物品、独立参考原图）
# ---------------------------------------------------------------------------


class ProjectCharacter(TimestampMixin, Base):
    """项目级角色基准设定：拥有稳定主键，不随大纲版本更迭断链。"""

    __tablename__ = "project_character"
    __table_args__ = (
        UniqueConstraint("project_id", "character_key", name="uq_project_character_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    character_key: Mapped[str] = mapped_column(String(120), index=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    role: Mapped[str] = mapped_column(Text, default="")
    background: Mapped[str] = mapped_column(Text, default="")
    appearance: Mapped[str] = mapped_column(Text, default="")
    default_hairstyle: Mapped[str] = mapped_column(Text, default="")
    default_clothing: Mapped[str] = mapped_column(Text, default="")
    default_accessories: Mapped[str] = mapped_column(Text, default="")
    default_color_palette: Mapped[str] = mapped_column(Text, default="")
    visual_type: Mapped[CharacterVisualType] = enum_column(
        CharacterVisualType,
        default=CharacterVisualType.STYLIZED_HUMAN,
        index=True,
    )
    source: Mapped[EntitySource] = enum_column(
        EntitySource,
        default=EntitySource.AI,
    )
    status: Mapped[EntityLifecycleStatus] = enum_column(
        EntityLifecycleStatus,
        default=EntityLifecycleStatus.ACTIVE,
        index=True,
    )

    project: Mapped["ComicProject"] = relationship(back_populates="characters")
    outfit_variants: Mapped[list["OutfitVariant"]] = relationship(
        back_populates="character",
        cascade="all, delete-orphan",
    )
    section_characters: Mapped[list["ScriptSectionCharacter"]] = relationship(
        back_populates="character",
    )
    visual_assets: Mapped[list["VisualAsset"]] = relationship(
        back_populates="character",
        cascade="all, delete-orphan",
    )


class CharacterExtractionProposal(TimestampMixin, Base):
    """大纲角色提取待审草案：显式提取后持久化，供前端实时比对 Diff 并由人工确认合并。"""

    __tablename__ = "character_extraction_proposal"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    outline_version_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("outline_version.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    job_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("background_job.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    status: Mapped[CharacterExtractionProposalStatus] = enum_column(
        CharacterExtractionProposalStatus,
        default=CharacterExtractionProposalStatus.PENDING,
        index=True,
    )
    extracted_characters: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType,
        default=list,
    )

    project: Mapped["ComicProject"] = relationship(
        back_populates="character_extraction_proposals"
    )
    outline_version: Mapped[Optional["OutlineVersion"]] = relationship()


class OutfitVariant(TimestampMixin, Base):
    """项目级角色服装造型版本：跨剧本复用，审核通过后进入最终 ImageSpec。"""

    __tablename__ = "outfit_variant"
    __table_args__ = (
        UniqueConstraint(
            "character_id",
            "key",
            "version",
            name="uq_outfit_variant_character_key_version",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    character_id: Mapped[int] = mapped_column(
        ForeignKey("project_character.id", ondelete="CASCADE"),
        index=True,
    )
    key: Mapped[str] = mapped_column(String(120), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(255), default="")
    garment_components: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    layer_order: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    colors: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    materials: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    patterns: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    accessories: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    trigger_tokens: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    status: Mapped[ApprovalStatus] = enum_column(
        ApprovalStatus,
        default=ApprovalStatus.DRAFT,
        index=True,
    )
    approved_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(),
        nullable=True,
    )

    character: Mapped["ProjectCharacter"] = relationship(back_populates="outfit_variants")
    section_characters: Mapped[list["ScriptSectionCharacter"]] = relationship(
        back_populates="outfit_variant",
    )


class ProjectScene(TimestampMixin, Base):
    """项目级固定地点唯一真值：统一承接地点设定、视觉审核与场景参考原图。"""

    __tablename__ = "project_scene"
    __table_args__ = (
        UniqueConstraint("project_id", "scene_key", name="uq_project_scene_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    scene_key: Mapped[str] = mapped_column(String(120), index=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    location_type: Mapped[str] = mapped_column(Text, default="")
    environment_details: Mapped[str] = mapped_column(Text, default="")
    color_palette: Mapped[str] = mapped_column(Text, default="")
    landmarks: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    spatial_relations: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    camera_presets: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    source: Mapped[EntitySource] = enum_column(
        EntitySource,
        default=EntitySource.AI,
    )
    status: Mapped[ApprovalStatus] = enum_column(
        ApprovalStatus,
        default=ApprovalStatus.DRAFT,
        index=True,
    )
    approved_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(),
        nullable=True,
    )

    project: Mapped["ComicProject"] = relationship(back_populates="scenes")
    sections: Mapped[list["ScriptSection"]] = relationship(
        secondary=script_section_scene_table,
        back_populates="scenes",
    )
    visual_assets: Mapped[list["VisualAsset"]] = relationship(
        back_populates="scene",
        cascade="all, delete-orphan",
    )


class ProjectProp(TimestampMixin, Base):
    """项目级物品目录：用于挂载物品参考原图并在 ShotPlanner 中声明可见物品。"""

    __tablename__ = "project_prop"
    __table_args__ = (
        UniqueConstraint("project_id", "prop_key", name="uq_project_prop_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    prop_key: Mapped[str] = mapped_column(String(120), index=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[ApprovalStatus] = enum_column(
        ApprovalStatus,
        default=ApprovalStatus.APPROVED,
        index=True,
    )
    approved_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(),
        nullable=True,
    )

    project: Mapped["ComicProject"] = relationship(back_populates="props")
    visual_assets: Mapped[list["VisualAsset"]] = relationship(
        back_populates="prop",
        cascade="all, delete-orphan",
    )


class VisualAsset(TimestampMixin, Base):
    """独立参考原图资产库：强类型外键绑定角色、场景或物品，统一走对象存储。"""

    __tablename__ = "visual_asset"
    __table_args__ = (
        CheckConstraint(
            "(entity_type = 'character' AND character_id IS NOT NULL AND scene_id IS NULL AND prop_id IS NULL) "
            "OR (entity_type = 'scene' AND scene_id IS NOT NULL AND character_id IS NULL AND prop_id IS NULL) "
            "OR (entity_type = 'prop' AND prop_id IS NOT NULL AND character_id IS NULL AND scene_id IS NULL)",
            name="owner_matches_entity_type",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    entity_type: Mapped[VisualEntityType] = enum_column(VisualEntityType, index=True)
    character_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("project_character.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    scene_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("project_scene.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    prop_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("project_prop.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    outfit_variant_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("outfit_variant.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    role: Mapped[VisualAssetRole] = enum_column(VisualAssetRole, index=True)
    object_id: Mapped[int] = mapped_column(
        ForeignKey("stored_object.id", ondelete="RESTRICT"),
        index=True,
    )
    mime_type: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    width: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    height: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[ApprovalStatus] = enum_column(
        ApprovalStatus,
        default=ApprovalStatus.DRAFT,
        index=True,
    )
    source: Mapped[VisualAssetSource] = enum_column(VisualAssetSource)
    source_image_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey(
            "comic_image.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_visual_asset_source_image_id",
        ),
        nullable=True,
    )
    derived_from_asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("visual_asset.id", ondelete="SET NULL"),
        nullable=True,
    )
    approved_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(),
        nullable=True,
    )

    character: Mapped[Optional["ProjectCharacter"]] = relationship(
        back_populates="visual_assets"
    )
    scene: Mapped[Optional["ProjectScene"]] = relationship(
        back_populates="visual_assets"
    )
    prop: Mapped[Optional["ProjectProp"]] = relationship(
        back_populates="visual_assets"
    )
    outfit_variant: Mapped[Optional["OutfitVariant"]] = relationship()
    stored_object: Mapped["StoredObject"] = relationship()


class ReferencePromptCache(TimestampMixin, Base):
    """参考图正向提示词缓存：按主体/造型/格式/语言缓存各视角正向 Prompt，强外键级联清理。"""

    __tablename__ = "reference_prompt_cache"
    __table_args__ = (
        UniqueConstraint("project_id", "cache_key", name="uq_reference_prompt_cache_key"),
        CheckConstraint(
            "(entity_type = 'character' AND character_id IS NOT NULL AND scene_id IS NULL AND prop_id IS NULL) "
            "OR (entity_type = 'scene' AND scene_id IS NOT NULL AND character_id IS NULL AND prop_id IS NULL) "
            "OR (entity_type = 'prop' AND prop_id IS NOT NULL AND character_id IS NULL AND scene_id IS NULL)",
            name="owner_matches_entity_type",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    cache_key: Mapped[str] = mapped_column(String(255), index=True)
    entity_type: Mapped[VisualEntityType] = enum_column(VisualEntityType, index=True)
    character_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("project_character.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    scene_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("project_scene.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    prop_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("project_prop.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    outfit_variant_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("outfit_variant.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    prompt_type: Mapped[ImagePromptType] = enum_column(ImagePromptType, index=True)
    output_language: Mapped[ResolvedOutputLanguage] = enum_column(
        ResolvedOutputLanguage,
        default=ResolvedOutputLanguage.CHINESE,
    )
    source_hash: Mapped[str] = mapped_column(String(64))
    prompts: Mapped[dict[str, str]] = mapped_column(JSONType, default=dict)


class ReferenceGenerationTask(TimestampMixin, Base):
    """人物/场景/物品参考图后台生成任务，与分页漫画出图任务分离。"""

    __tablename__ = "reference_generation_task"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    entity_type: Mapped[VisualEntityType] = enum_column(
        VisualEntityType,
        default=VisualEntityType.CHARACTER,
        index=True,
    )
    character_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("project_character.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    scene_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("project_scene.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    prop_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("project_prop.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    outfit_variant_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("outfit_variant.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    selected_roles: Mapped[list[str]] = mapped_column(JSONType, default=list)
    source_asset_ids: Mapped[list[int]] = mapped_column(JSONType, default=list)
    subject_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    tool_preset_id: Mapped[int] = mapped_column(
        ForeignKey("image_generation_tool_preset.id", ondelete="RESTRICT"),
        index=True,
    )
    status: Mapped[GenerationTaskStatus] = enum_column(
        GenerationTaskStatus,
        default=GenerationTaskStatus.PENDING,
        index=True,
    )
    candidate_count: Mapped[int] = mapped_column(Integer, default=2)
    prompt_type: Mapped[ImagePromptType] = enum_column(ImagePromptType)
    prompt_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    progress: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    approved_candidate_index: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True
    )
    error_code: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(), nullable=True
    )

    project: Mapped["ComicProject"] = relationship()
    character: Mapped[Optional["ProjectCharacter"]] = relationship()
    scene: Mapped[Optional["ProjectScene"]] = relationship()
    prop: Mapped[Optional["ProjectProp"]] = relationship()
    outfit_variant: Mapped[Optional["OutfitVariant"]] = relationship()
    tool_preset: Mapped["ImageGenerationToolPreset"] = relationship()
    runs: Mapped[list["ReferenceGenerationRun"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by=(
            "ReferenceGenerationRun.candidate_index, "
            "ReferenceGenerationRun.role"
        ),
    )


class ReferenceGenerationRun(TimestampMixin, Base):
    """参考图任务中的单个视角构图请求，保存完整 Provider 与 Prompt 溯源。"""

    __tablename__ = "reference_generation_run"
    __table_args__ = (
        UniqueConstraint(
            "task_id",
            "candidate_index",
            "role",
            name="uq_reference_generation_run_candidate_role",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[int] = mapped_column(
        ForeignKey("reference_generation_task.id", ondelete="CASCADE"),
        index=True,
    )
    candidate_index: Mapped[int] = mapped_column(Integer)
    role: Mapped[VisualAssetRole] = enum_column(VisualAssetRole, index=True)
    seed: Mapped[int] = mapped_column(Integer)
    provider: Mapped[ImageGenerationProvider] = enum_column(
        ImageGenerationProvider, index=True
    )
    prompt_type: Mapped[ImagePromptType] = enum_column(ImagePromptType)
    positive_prompt: Mapped[str] = mapped_column(Text)
    negative_prompt: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[GenerationRunStatus] = enum_column(
        GenerationRunStatus,
        default=GenerationRunStatus.PENDING,
        index=True,
    )
    review_status: Mapped[ApprovalStatus] = enum_column(
        ApprovalStatus,
        default=ApprovalStatus.DRAFT,
        index=True,
    )
    seed_applied: Mapped[bool] = mapped_column(Boolean, default=True)
    external_request_id: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True, index=True
    )
    workflow: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONType, nullable=True)
    workflow_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    bindings: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    degradations: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    applied_spec: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    error_code: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(), nullable=True
    )

    task: Mapped["ReferenceGenerationTask"] = relationship(back_populates="runs")
    images: Mapped[list["ReferenceImage"]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        order_by="ReferenceImage.artifact_index",
    )


class ReferenceImage(TimestampMixin, Base):
    """参考图候选原图；人工单图确认或整套批准后提升为 VisualAsset。"""

    __tablename__ = "reference_image"
    __table_args__ = (
        UniqueConstraint(
            "run_id",
            "artifact_index",
            name="uq_reference_image_artifact",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("reference_generation_run.id", ondelete="CASCADE"),
        index=True,
    )
    artifact_index: Mapped[int] = mapped_column(Integer, default=1)
    object_id: Mapped[int] = mapped_column(
        ForeignKey("stored_object.id", ondelete="RESTRICT"),
        index=True,
    )
    mime_type: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    width: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    height: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    promoted_asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("visual_asset.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
    )

    run: Mapped["ReferenceGenerationRun"] = relationship(back_populates="images")
    stored_object: Mapped["StoredObject"] = relationship()
    promoted_asset: Mapped[Optional["VisualAsset"]] = relationship()


# ---------------------------------------------------------------------------
# 第三层：剧本容器、分段规划与页面脚本
# ---------------------------------------------------------------------------


class ComicScript(TimestampMixin, Base):
    """漫画剧本业务容器：归属项目并绑定大纲版本，运行状态交由 BackgroundJob 表达。"""

    __tablename__ = "comic_script"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    outline_version_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("outline_version.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(255), default="")
    total_pages: Mapped[int] = mapped_column(Integer)
    user_requirement: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    plan_status: Mapped[ScriptPlanStatus] = enum_column(
        ScriptPlanStatus,
        default=ScriptPlanStatus.EMPTY,
        index=True,
    )
    plan_confirmed_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(),
        nullable=True,
    )

    project: Mapped["ComicProject"] = relationship(back_populates="scripts")
    outline_version: Mapped[Optional["OutlineVersion"]] = relationship(
        back_populates="scripts"
    )
    sections: Mapped[list["ScriptSection"]] = relationship(
        back_populates="script",
        cascade="all, delete-orphan",
        order_by="ScriptSection.section_no",
    )
    pages: Mapped[list["ComicPage"]] = relationship(
        back_populates="script",
        cascade="all, delete-orphan",
        order_by="ComicPage.page_no",
    )
    image_spec_compilations: Mapped[list["ImageSpecCompilation"]] = relationship(
        back_populates="script",
        cascade="all, delete-orphan",
    )
    generation_tasks: Mapped[list["GenerationTask"]] = relationship(
        back_populates="script",
        cascade="all, delete-orphan",
    )


class ScriptSection(TimestampMixin, Base):
    """剧本分段规划表：唯一真值源，支持 AI 规划与人工编辑。"""

    __tablename__ = "script_section"
    __table_args__ = (
        UniqueConstraint("script_id", "section_no", name="uq_script_section_no"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    script_id: Mapped[int] = mapped_column(
        ForeignKey("comic_script.id", ondelete="CASCADE"),
        index=True,
    )
    section_no: Mapped[int] = mapped_column(Integer)
    page_start: Mapped[int] = mapped_column(Integer)
    page_end: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(255), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    writing_status: Mapped[ScriptSectionWritingStatus] = enum_column(
        ScriptSectionWritingStatus,
        default=ScriptSectionWritingStatus.PENDING,
        index=True,
    )
    error_code: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    script: Mapped["ComicScript"] = relationship(back_populates="sections")
    scenes: Mapped[list["ProjectScene"]] = relationship(
        secondary=script_section_scene_table,
        back_populates="sections",
    )
    characters: Mapped[list["ScriptSectionCharacter"]] = relationship(
        back_populates="section",
        cascade="all, delete-orphan",
    )
    pages: Mapped[list["ComicPage"]] = relationship(
        back_populates="section",
        order_by="ComicPage.page_no",
    )


class ScriptSectionCharacter(TimestampMixin, Base):
    """分段级角色造型与状态规划：绑定项目角色基准，记录当前分段造型与临时变化。"""

    __tablename__ = "script_section_character"
    __table_args__ = (
        UniqueConstraint(
            "section_id",
            "character_id",
            name="uq_script_section_character",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    section_id: Mapped[int] = mapped_column(
        ForeignKey("script_section.id", ondelete="CASCADE"),
        index=True,
    )
    character_id: Mapped[int] = mapped_column(
        ForeignKey("project_character.id", ondelete="CASCADE"),
        index=True,
    )
    outfit_variant_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("outfit_variant.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    section_role: Mapped[str] = mapped_column(Text, default="")
    current_hairstyle: Mapped[str] = mapped_column(Text, default="")
    current_clothing: Mapped[str] = mapped_column(Text, default="")
    current_accessories: Mapped[str] = mapped_column(Text, default="")
    temporary_changes: Mapped[str] = mapped_column(Text, default="")

    section: Mapped["ScriptSection"] = relationship(back_populates="characters")
    character: Mapped["ProjectCharacter"] = relationship(
        back_populates="section_characters"
    )
    outfit_variant: Mapped[Optional["OutfitVariant"]] = relationship(
        back_populates="section_characters"
    )
    pages: Mapped[list["ComicPage"]] = relationship(
        secondary=comic_page_character_table,
        back_populates="visual_characters",
    )


class ComicPage(TimestampMixin, Base):
    """漫画页面表：同时保存 Step 1 逐页规划与 Step 2 页面脚本及最终选图。"""

    __tablename__ = "comic_page"
    __table_args__ = (
        UniqueConstraint("script_id", "page_no", name="uq_comic_page_script_page_no"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    script_id: Mapped[int] = mapped_column(
        ForeignKey("comic_script.id", ondelete="CASCADE"),
        index=True,
    )
    section_id: Mapped[int] = mapped_column(
        ForeignKey("script_section.id", ondelete="CASCADE"),
        index=True,
    )
    page_no: Mapped[int] = mapped_column(Integer)

    # Step 1：逐页规划真值字段（供 Writer 写作、Supervisor 审查与变更感知）
    planned_scene_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("project_scene.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    plan_beat: Mapped[str] = mapped_column(Text, default="")
    plan_version: Mapped[int] = mapped_column(Integer, default=1)

    # Step 2：页面结构化脚本字段
    scene_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("project_scene.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    scene_conditions: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSONType, nullable=True
    )
    visual_description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    composition: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    temporary_state: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    dialogue: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    status: Mapped[ComicPageStatus] = enum_column(
        ComicPageStatus,
        default=ComicPageStatus.PLANNED,
        index=True,
    )
    script_source: Mapped[PageScriptSource] = enum_column(
        PageScriptSource,
        default=PageScriptSource.GENERATED,
    )
    script_plan_version: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    script_review_status: Mapped[PageScriptReviewStatus] = enum_column(
        PageScriptReviewStatus,
        default=PageScriptReviewStatus.UNREVIEWED,
        index=True,
    )
    script_review_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    selection_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # selected_image_id 指向用户最终选择的候选图；use_alter 打破与 comic_image 的循环外键依赖。
    selected_image_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey(
            "comic_image.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_comic_page_selected_image_id",
        ),
        nullable=True,
    )

    project: Mapped["ComicProject"] = relationship(back_populates="pages")
    script: Mapped["ComicScript"] = relationship(back_populates="pages")
    section: Mapped["ScriptSection"] = relationship(back_populates="pages")
    planned_scene: Mapped[Optional["ProjectScene"]] = relationship(
        foreign_keys=[planned_scene_id]
    )
    bound_scene: Mapped[Optional["ProjectScene"]] = relationship(
        foreign_keys=[scene_id]
    )
    visual_characters: Mapped[list["ScriptSectionCharacter"]] = relationship(
        secondary=comic_page_character_table,
        back_populates="pages",
    )
    images: Mapped[list["ComicImage"]] = relationship(
        back_populates="page",
        cascade="all, delete-orphan",
        foreign_keys="ComicImage.page_id",
    )
    selected_image: Mapped[Optional["ComicImage"]] = relationship(
        foreign_keys=[selected_image_id],
        post_update=True,
    )
    tasks: Mapped[list["GenerationTask"]] = relationship(back_populates="page")


# ---------------------------------------------------------------------------
# 第四层：生图准备（ImageSpec）、漫画出图与旁路一致性评测
# ---------------------------------------------------------------------------


class ImageSpecCompilation(TimestampMixin, Base):
    """一次全剧本 ImageSpec 编译尝试，持久保存进度和失败页。"""

    __tablename__ = "image_spec_compilation"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    script_id: Mapped[int] = mapped_column(
        ForeignKey("comic_script.id", ondelete="CASCADE"),
        index=True,
    )
    prompt_type: Mapped[ImagePromptType] = enum_column(
        ImagePromptType,
        default=ImagePromptType.NATURAL_LANGUAGE,
        index=True,
    )
    source_hash: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[CompilationStatus] = enum_column(
        CompilationStatus,
        default=CompilationStatus.PENDING,
        index=True,
    )
    total_pages: Mapped[int] = mapped_column(Integer, default=0)
    completed_pages: Mapped[int] = mapped_column(Integer, default=0)
    total_specs: Mapped[int] = mapped_column(Integer, default=0)
    completed_specs: Mapped[int] = mapped_column(Integer, default=0)
    failed_pages: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    page_results: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, server_default="{}")
    error_code: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    script: Mapped["ComicScript"] = relationship(back_populates="image_spec_compilations")


class PageShotPlan(Base):
    """模型无关镜头计划；同时固化当页输入上下文与 Hash 以支持过期判定。"""

    __tablename__ = "page_shot_plan"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    page_id: Mapped[int] = mapped_column(
        ForeignKey("comic_page.id", ondelete="CASCADE"),
        index=True,
    )
    prompt_type: Mapped[ImagePromptType] = enum_column(
        ImagePromptType,
        default=ImagePromptType.NATURAL_LANGUAGE,
        index=True,
    )
    context: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    context_hash: Mapped[str] = mapped_column(String(64), index=True)
    planner_preset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("image_prompt_preset.id", ondelete="SET NULL"),
        nullable=True,
    )
    plan: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    plan_hash: Mapped[str] = mapped_column(String(64), index=True)
    planner_model: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    prompt_version: Mapped[str] = mapped_column(String(64), default="1")
    created_at: Mapped[datetime] = mapped_column(AwareUTCDateTime(), default=utc_now)

    page: Mapped["ComicPage"] = relationship()
    image_specs: Mapped[list["ImageSpec"]] = relationship(
        back_populates="shot_plan",
        cascade="all, delete-orphan",
    )


class ImageSpec(Base):
    """按 Prompt 表达类型保存的结构化生成规格，支持自动编译与单页人工微调。"""

    __tablename__ = "image_spec"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    page_id: Mapped[int] = mapped_column(
        ForeignKey("comic_page.id", ondelete="CASCADE"),
        index=True,
    )
    shot_plan_id: Mapped[int] = mapped_column(
        ForeignKey("page_shot_plan.id", ondelete="CASCADE"),
        index=True,
    )
    context_hash: Mapped[str] = mapped_column(String(64), index=True)
    prompt_type: Mapped[ImagePromptType] = enum_column(ImagePromptType, index=True)
    source: Mapped[ImageSpecSource] = enum_column(
        ImageSpecSource,
        default=ImageSpecSource.COMPILED,
        index=True,
    )
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    positive_prompt: Mapped[str] = mapped_column(Text)
    required_capabilities: Mapped[list[str]] = mapped_column(JSONType, default=list)
    warnings: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    source_hash: Mapped[str] = mapped_column(String(64), index=True)
    spec_hash: Mapped[str] = mapped_column(String(64), index=True)
    compiler_key: Mapped[str] = mapped_column(String(120))
    compiler_version: Mapped[str] = mapped_column(String(64), default="1")
    created_at: Mapped[datetime] = mapped_column(AwareUTCDateTime(), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        AwareUTCDateTime(),
        default=utc_now,
        onupdate=utc_now,
    )

    page: Mapped["ComicPage"] = relationship()
    shot_plan: Mapped["PageShotPlan"] = relationship(back_populates="image_specs")
    generation_runs: Mapped[list["GenerationRun"]] = relationship(
        back_populates="image_spec",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class ComicImage(Base):
    """图片生成结果表：记录每页由生图 Provider 生成的候选图片与对象引用。"""

    __tablename__ = "comic_image"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    page_id: Mapped[int] = mapped_column(
        ForeignKey("comic_page.id", ondelete="CASCADE"),
        index=True,
    )
    generation_run_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("generation_run.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    artifact_index: Mapped[int] = mapped_column(Integer, default=1)
    object_id: Mapped[int] = mapped_column(
        ForeignKey("stored_object.id", ondelete="RESTRICT"),
        index=True,
    )
    seed: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    workflow_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    prompt: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    negative_prompt: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    width: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    height: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    is_selected: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(AwareUTCDateTime(), default=utc_now)

    page: Mapped["ComicPage"] = relationship(
        back_populates="images",
        foreign_keys=[page_id],
    )
    generation_run: Mapped[Optional["GenerationRun"]] = relationship(
        back_populates="images"
    )
    stored_object: Mapped["StoredObject"] = relationship()


class GenerationTask(TimestampMixin, Base):
    """漫画出图任务表：记录批次或单页提交状态与不可变冻结快照。"""

    __tablename__ = "generation_task"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    script_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("comic_script.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    page_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("comic_page.id", ondelete="SET NULL"),
        nullable=True,
    )
    tool_preset_id: Mapped[int] = mapped_column(
        ForeignKey("image_generation_tool_preset.id", ondelete="RESTRICT"),
        index=True,
    )
    parent_task_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("generation_task.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    task_kind: Mapped[GenerationTaskKind] = enum_column(
        GenerationTaskKind,
        default=GenerationTaskKind.BATCH,
        index=True,
    )
    seed_strategy: Mapped[Optional[SeedStrategy]] = enum_column(
        SeedStrategy,
        nullable=True,
    )
    candidate_count: Mapped[int] = mapped_column(Integer, default=1)
    input_snapshot: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSONType, nullable=True
    )
    comfy_prompt_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status: Mapped[GenerationTaskStatus] = enum_column(
        GenerationTaskStatus,
        default=GenerationTaskStatus.PENDING,
        index=True,
    )
    batch_size: Mapped[int] = mapped_column(Integer, default=1)
    error_code: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    project: Mapped["ComicProject"] = relationship(back_populates="tasks")
    script: Mapped[Optional["ComicScript"]] = relationship(
        back_populates="generation_tasks"
    )
    page: Mapped[Optional["ComicPage"]] = relationship(back_populates="tasks")
    runs: Mapped[list["GenerationRun"]] = relationship(
        back_populates="generation_task",
        cascade="all, delete-orphan",
        foreign_keys="GenerationRun.generation_task_id",
    )
    parent_task: Mapped[Optional["GenerationTask"]] = relationship(
        remote_side=[id],
        back_populates="child_tasks",
        foreign_keys=[parent_task_id],
    )
    child_tasks: Mapped[list["GenerationTask"]] = relationship(
        back_populates="parent_task",
        foreign_keys=[parent_task_id],
    )
    batch_runs: Mapped[list["GenerationRun"]] = relationship(
        back_populates="batch_task",
        foreign_keys="GenerationRun.batch_task_id",
    )
    tool_preset: Mapped["ImageGenerationToolPreset"] = relationship()


class GenerationRun(TimestampMixin, Base):
    """单个候选请求的完整生成溯源；GenerationTask 继续负责批量状态。"""

    __tablename__ = "generation_run"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    generation_task_id: Mapped[int] = mapped_column(
        ForeignKey("generation_task.id", ondelete="CASCADE"),
        index=True,
    )
    batch_task_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("generation_task.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    page_id: Mapped[int] = mapped_column(
        ForeignKey("comic_page.id", ondelete="CASCADE"),
        index=True,
    )
    image_spec_id: Mapped[int] = mapped_column(
        ForeignKey("image_spec.id", ondelete="CASCADE"),
        index=True,
    )
    tool_preset_id: Mapped[int] = mapped_column(
        ForeignKey("image_generation_tool_preset.id", ondelete="RESTRICT"),
        index=True,
    )
    provider: Mapped[ImageGenerationProvider] = enum_column(
        ImageGenerationProvider, index=True
    )
    prompt_type: Mapped[ImagePromptType] = enum_column(ImagePromptType, index=True)
    candidate_index: Mapped[int] = mapped_column(Integer)
    seed: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    seed_applied: Mapped[bool] = mapped_column(Boolean, default=True)
    seed_strategy: Mapped[SeedStrategy] = enum_column(
        SeedStrategy,
        default=SeedStrategy.PER_PAGE,
    )
    status: Mapped[GenerationRunStatus] = enum_column(
        GenerationRunStatus,
        default=GenerationRunStatus.PENDING,
        index=True,
    )
    external_request_id: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True, index=True
    )
    workflow: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONType, nullable=True)
    workflow_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    bindings: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    resolved_assets: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    degradations: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    applied_spec: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    error_code: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(), nullable=True
    )

    generation_task: Mapped["GenerationTask"] = relationship(
        back_populates="runs",
        foreign_keys=[generation_task_id],
    )
    batch_task: Mapped[Optional["GenerationTask"]] = relationship(
        back_populates="batch_runs",
        foreign_keys=[batch_task_id],
    )
    page: Mapped["ComicPage"] = relationship()
    image_spec: Mapped["ImageSpec"] = relationship(back_populates="generation_runs")
    tool_preset: Mapped["ImageGenerationToolPreset"] = relationship()
    images: Mapped[list["ComicImage"]] = relationship(back_populates="generation_run")


class ConsistencyEvaluationTask(TimestampMixin, Base):
    """一次完整图片生成批次的 ViStoryBench 评估任务。"""

    __tablename__ = "consistency_evaluation_task"
    __table_args__ = (
        UniqueConstraint(
            "batch_task_id",
            "source_hash",
            "metric_version",
            name="uq_consistency_evaluation_task_snapshot",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_task_id: Mapped[int] = mapped_column(
        ForeignKey("generation_task.id", ondelete="CASCADE"),
        index=True,
    )
    script_id: Mapped[int] = mapped_column(
        ForeignKey("comic_script.id", ondelete="CASCADE"),
        index=True,
    )
    status: Mapped[ConsistencyEvaluationStatus] = enum_column(
        ConsistencyEvaluationStatus,
        default=ConsistencyEvaluationStatus.PENDING,
        index=True,
    )
    source_hash: Mapped[str] = mapped_column(String(64), index=True)
    thresholds: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    metric_version: Mapped[str] = mapped_column(String(64))
    progress: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    error_code: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(), nullable=True
    )

    batch_task: Mapped["GenerationTask"] = relationship(foreign_keys=[batch_task_id])
    script: Mapped["ComicScript"] = relationship(foreign_keys=[script_id])
    tracks: Mapped[list["ConsistencyEvaluationTrack"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="ConsistencyEvaluationTrack.candidate_index",
    )


class ConsistencyEvaluationTrack(TimestampMixin, Base):
    """候选序号跨全部页面形成的完整轨道及其准出结果。"""

    __tablename__ = "consistency_evaluation_track"
    __table_args__ = (
        UniqueConstraint(
            "evaluation_task_id",
            "candidate_index",
            name="uq_consistency_evaluation_track_candidate",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    evaluation_task_id: Mapped[int] = mapped_column(
        ForeignKey("consistency_evaluation_task.id", ondelete="CASCADE"),
        index=True,
    )
    candidate_index: Mapped[int] = mapped_column(Integer)
    status: Mapped[ConsistencyTrackStatus] = enum_column(
        ConsistencyTrackStatus,
        default=ConsistencyTrackStatus.PENDING,
        index=True,
    )
    passed: Mapped[bool] = mapped_column(Boolean, default=False)
    image_ids: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    details: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    error_code: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    adopted_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(), nullable=True
    )

    task: Mapped["ConsistencyEvaluationTask"] = relationship(back_populates="tracks")


class DrawingVersion(TimestampMixin, Base):
    """一份共享剧本的绘制版本。每版有独立的视觉实体和只读的逐页绘制输入。"""

    __tablename__ = "drawing_version"
    __table_args__ = (
        UniqueConstraint("script_id", "name", name="uq_drawing_version_name"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("comic_script.id", ondelete="CASCADE"), index=True)
    render_project_id: Mapped[int] = mapped_column(ForeignKey("comic_project.id", ondelete="CASCADE"), unique=True)
    render_script_id: Mapped[int] = mapped_column(ForeignKey("comic_script.id", ondelete="CASCADE"), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    style_text: Mapped[Optional[str]] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    style_revision: Mapped[int] = mapped_column(Integer, default=1)


class VersionPage(TimestampMixin, Base):
    """不依赖页码的版本页。选图与脚本变更复核状态独立于后台任务。"""

    __tablename__ = "version_page"
    __table_args__ = (
        UniqueConstraint("version_id", "page_id", name="uq_version_page_source"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("drawing_version.id", ondelete="CASCADE"), index=True)
    page_id: Mapped[int] = mapped_column(ForeignKey("comic_page.id", ondelete="CASCADE"), index=True)
    render_page_id: Mapped[int] = mapped_column(ForeignKey("comic_page.id", ondelete="CASCADE"), unique=True)
    source_hash: Mapped[str] = mapped_column(String(64))
    source_revision: Mapped[int] = mapped_column(Integer, default=1)
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False)


class VersionSection(Base):
    """分段交接按段身份跟随重排，保留版本内衣着绑定。"""

    __tablename__ = "version_section"
    __table_args__ = (
        UniqueConstraint("version_id", "section_id", name="uq_version_section_source"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("drawing_version.id", ondelete="CASCADE"), index=True)
    section_id: Mapped[int] = mapped_column(ForeignKey("script_section.id", ondelete="CASCADE"))
    render_section_id: Mapped[int] = mapped_column(ForeignKey("script_section.id", ondelete="CASCADE"), unique=True)


class AuthorDecision(TimestampMixin, Base):
    """作者在会话中确认的创作约束。私人笔记不进入本表。"""

    __tablename__ = "author_decision"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("conversation_session.id", ondelete="CASCADE"), index=True)
    message_id: Mapped[Optional[str]] = mapped_column(String(255))
    content: Mapped[str] = mapped_column(Text)
    state: Mapped[DecisionState] = enum_column(DecisionState, default=DecisionState.PENDING)
    revision: Mapped[int] = mapped_column(Integer, default=1)
