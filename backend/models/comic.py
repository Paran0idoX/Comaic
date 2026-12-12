from datetime import datetime
from enum import Enum
from typing import Any, Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Enum as SqlEnum,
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
from backend.db.types import JSONType
from backend.models.enums import (
    ApprovalStatus,
    CharacterVisualType,
    ComicPageStatus,
    CompilationStatus,
    ConsistencyEvaluationStatus,
    ConsistencyTrackStatus,
    GenerationRunStatus,
    GenerationTaskKind,
    GenerationTaskStatus,
    ImageGenerationProvider,
    ImagePromptPresetKind,
    ImagePromptType,
    LLMProvider,
    OutlineVersionStatus,
    PageScriptReviewStatus,
    ReferenceProfileKind,
    ScriptGenerationMode,
    ScriptGenerationTaskStatus,
    ScriptSectionStatus,
    SeedStrategy,
    SessionPurpose,
    VisualAssetRole,
    VisualAssetSource,
    VisualAssetStorageKind,
    VisualEntityType,
)
from backend.models.time import AwareUTCDateTime, utc_now


def enum_column(enum_type: type[Enum], **kwargs):
    """创建枚举字段，并把枚举的 value 存到数据库中。"""

    return mapped_column(
        SqlEnum(
            enum_type,
            # 默认会存枚举名；这里显式存 value，数据库内容更直观。
            values_callable=lambda enum_cls: [item.value for item in enum_cls],
            native_enum=False,
        ),
        **kwargs,
    )


class TimestampMixin:
    """给需要时间戳的表复用 created_at / updated_at 字段。"""

    created_at: Mapped[datetime] = mapped_column(AwareUTCDateTime(), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        AwareUTCDateTime(),
        default=utc_now,
        onupdate=utc_now,
    )


class StoredObject(Base):
    """对象存储元数据表：所有图片与二进制资产通过 object_id 间接地引用内容寻址键。"""

    __tablename__ = "stored_object"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    size: Mapped[int] = mapped_column(Integer)
    content_type: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(AwareUTCDateTime(), default=utc_now, index=True)


class ReferenceVisualProfile(Base):
    """参考图专用摘要缓存；任务另存完整快照，修改摘要不改变历史生成。"""

    __tablename__ = "reference_visual_profile"
    __table_args__ = (UniqueConstraint("project_id", "kind", "owner_id", name="uq_reference_profile_owner"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    kind: Mapped[ReferenceProfileKind] = enum_column(ReferenceProfileKind)
    owner_id: Mapped[int] = mapped_column(Integer)
    source_hash: Mapped[str] = mapped_column(String(64))
    format_version: Mapped[int] = mapped_column(Integer, default=1)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    data: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(AwareUTCDateTime(), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(AwareUTCDateTime(), default=utc_now, onupdate=utc_now)


comic_page_character_table = Table(
    "comic_page_character",
    Base.metadata,
    Column("page_id", ForeignKey("comic_page.id", ondelete="CASCADE"), primary_key=True),
    Column("character_id", ForeignKey("script_character.id", ondelete="CASCADE"), primary_key=True),
)


class ComicProject(TimestampMixin, Base):
    """漫画项目表：保存项目基础信息，大纲内容由版本表管理。"""

    __tablename__ = "comic_project"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(255))

    # 删除项目时级联删除页面，避免孤立页面数据。
    pages: Mapped[list["ComicPage"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )
    # 大纲版本直接归属于项目；ConversationSession 只负责承载 Agent 对话上下文。
    outline_versions: Mapped[list["OutlineVersion"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )
    # 项目被硬删除时，关联任务也应删除，避免任务指向不存在的项目。
    tasks: Mapped[list["GenerationTask"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )
    # 分页脚本生成任务独立于出图任务，便于跟踪长任务状态。
    script_tasks: Mapped[list["ScriptGenerationTask"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )
    # 通用会话用于承载大纲对话、后续脚本生成等不同业务上下文。
    sessions: Mapped[list["ConversationSession"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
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
    """通用生图工具配置：支持 ComfyUI workflow 和 OpenAI Images 兼容 API。"""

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

    # ComfyUI 配置。comfy_base_url 为空时回退到 COMFYUI_BASE_URL；所有节点注入统一走 bindings。
    comfy_base_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    workflow: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONType, nullable=True)

    # OpenAI Images 兼容 API 配置。
    api_base_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    endpoint_path: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    api_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    model: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    size: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    response_format: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    seed_field_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    negative_prompt_field_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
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
    # 按本 API 组中的模型名保存全局提示词覆盖；缺省时使用 Provider 默认模板。
    model_system_prompts: Mapped[Optional[dict[str, str]]] = mapped_column(JSONType, nullable=True)
    # 默认模板关联仅在配置初始化时确定；请求注入不根据 Provider 或模型名分支。
    model_system_prompt_defaults: Mapped[Optional[dict[str, str]]] = mapped_column(JSONType, nullable=True)
    default_model: Mapped[str] = mapped_column(String(255))
    # 本地 MVP 直接保存在数据库；设置页允许回显明文，data/ 不能提交。
    api_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)


class JevConfig(TimestampMixin, Base):
    """本地决策 API 单例配置；不会改变默认聊天模型或进入任务快照。"""

    __tablename__ = "jev_config"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_jev_config_singleton"),
        CheckConstraint("pass_threshold >= 0 AND pass_threshold <= 1", name="ck_jev_pass_threshold"),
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
    # 生成和审查分别使用此上限，各自独立领取名额。
    script_section_max_concurrency: Mapped[int] = mapped_column(Integer, default=10)
    # 仅保存任务提示词覆盖，恢复默认时删除对应 key，继续读取仓库 Markdown。
    system_prompts: Mapped[Optional[dict[str, str]]] = mapped_column(JSONType, nullable=True)
    # 空值读取文件默认规则；显式全关闭与未配置分开表达。
    script_review_rules: Mapped[Optional[list[dict[str, Any]]]] = mapped_column(JSONType, nullable=True)


class ConversationSession(TimestampMixin, Base):
    """通用会话表：用 purpose 区分大纲、脚本等不同业务场景。"""

    __tablename__ = "conversation_session"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    # thread_id 是暴露给前端和 LangGraph checkpoint 使用的会话标识。
    thread_id: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    purpose: Mapped[SessionPurpose] = enum_column(
        SessionPurpose,
        default=SessionPurpose.OUTLINE,
    )

    project: Mapped["ComicProject"] = relationship(back_populates="sessions")
    outline_versions: Mapped[list["OutlineVersion"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
    )


class OutlineVersion(Base):
    """大纲版本表：保存每轮对话结束后的大纲快照。"""

    __tablename__ = "outline_version"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    session_id: Mapped[int] = mapped_column(
        ForeignKey("conversation_session.id", ondelete="CASCADE"),
        index=True,
    )
    version_no: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    status: Mapped[OutlineVersionStatus] = enum_column(
        OutlineVersionStatus,
        default=OutlineVersionStatus.ACTIVE,
    )
    created_at: Mapped[datetime] = mapped_column(AwareUTCDateTime(), default=utc_now)
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(),
        nullable=True,
    )

    project: Mapped["ComicProject"] = relationship(back_populates="outline_versions")
    session: Mapped["ConversationSession"] = relationship(back_populates="outline_versions")
    characters: Mapped[list["OutlineCharacter"]] = relationship(
        back_populates="outline_version",
        cascade="all, delete-orphan",
    )
    script_tasks: Mapped[list["ScriptGenerationTask"]] = relationship(
        back_populates="outline_version",
    )


class OutlineCharacter(TimestampMixin, Base):
    """大纲版本级角色基准设定，保存跨分段不应轻易改变的角色识别信息。"""

    __tablename__ = "outline_character"
    __table_args__ = (
        UniqueConstraint("outline_version_id", "character_key", name="uq_outline_character_version_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    outline_version_id: Mapped[int] = mapped_column(
        ForeignKey("outline_version.id", ondelete="CASCADE"),
        index=True,
    )
    character_key: Mapped[str] = mapped_column(String(120), index=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    role: Mapped[str] = mapped_column(Text, default="")
    background: Mapped[str] = mapped_column(Text, default="")
    appearance: Mapped[str] = mapped_column(Text, default="")
    negative_constraints: Mapped[str] = mapped_column(Text, default="")
    # 这些字段是脚本阶段可覆盖的默认造型，不作为永久锁死项。
    default_hairstyle: Mapped[str] = mapped_column(Text, default="")
    default_clothing: Mapped[str] = mapped_column(Text, default="")
    default_accessories: Mapped[str] = mapped_column(Text, default="")
    default_color_palette: Mapped[str] = mapped_column(Text, default="")
    visual_type: Mapped[CharacterVisualType] = enum_column(
        CharacterVisualType,
        default=CharacterVisualType.STYLIZED_HUMAN,
        index=True,
    )

    outline_version: Mapped["OutlineVersion"] = relationship(back_populates="characters")
    section_characters: Mapped[list["ScriptCharacter"]] = relationship(
        back_populates="outline_character",
    )
    outfit_variants: Mapped[list["OutfitVariant"]] = relationship(
        back_populates="outline_character",
        cascade="all, delete-orphan",
    )


class OutfitVariant(TimestampMixin, Base):
    """版本化服装设定：把服装真值从自由描述中独立出来。"""

    __tablename__ = "outfit_variant"
    __table_args__ = (
        UniqueConstraint(
            "outline_character_id",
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
    outline_character_id: Mapped[int] = mapped_column(
        ForeignKey("outline_character.id", ondelete="CASCADE"),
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
    negative_constraints: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[ApprovalStatus] = enum_column(
        ApprovalStatus,
        default=ApprovalStatus.DRAFT,
        index=True,
    )
    approved_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(), nullable=True
    )

    outline_character: Mapped["OutlineCharacter"] = relationship(
        back_populates="outfit_variants"
    )
    section_characters: Mapped[list["ScriptCharacter"]] = relationship(
        back_populates="outfit_variant"
    )


class SceneVisualVersion(TimestampMixin, Base):
    """场景的版本化视觉母版与空间状态。"""

    __tablename__ = "scene_visual_version"
    __table_args__ = (
        UniqueConstraint("script_scene_id", "version", name="uq_scene_visual_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    script_scene_id: Mapped[int] = mapped_column(
        ForeignKey("script_scene.id", ondelete="CASCADE"),
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer, default=1)
    landmarks: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    spatial_relations: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    camera_presets: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    object_states: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    color_palette: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    lighting_state: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    status: Mapped[ApprovalStatus] = enum_column(
        ApprovalStatus,
        default=ApprovalStatus.DRAFT,
        index=True,
    )
    approved_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(), nullable=True
    )

    script_scene: Mapped["ScriptScene"] = relationship(
        back_populates="visual_versions",
        foreign_keys=[script_scene_id],
    )


class ReferenceSubject(TimestampMixin, Base):
    """项目内稳定命名的场景和物品；分类固定，条目不依赖脚本批次。"""

    __tablename__ = "reference_subject"
    __table_args__ = (
        UniqueConstraint("project_id", "entity_type", "key", name="uq_reference_subject_project_type_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    entity_type: Mapped[VisualEntityType] = enum_column(VisualEntityType, index=True)
    key: Mapped[str] = mapped_column(String(120), index=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text, default="")
    negative_constraints: Mapped[str] = mapped_column(Text, default="")


class VisualAsset(TimestampMixin, Base):
    """视觉资产库：保存人工批准的图片条件或 ComfyUI 侧模型定位。"""

    __tablename__ = "visual_asset"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "entity_type",
            "entity_id",
            "entity_key",
            "role",
            "version",
            name="uq_visual_asset_owner_role_version",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    entity_type: Mapped[VisualEntityType] = enum_column(VisualEntityType, index=True)
    # 多态归属由 Service 校验：character 对应 outline_character.id；场景和物品使用 reference_subject_id。
    entity_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    entity_key: Mapped[Optional[str]] = mapped_column(String(120), nullable=True, index=True)
    reference_subject_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("reference_subject.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    outfit_variant_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("outfit_variant.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    role: Mapped[VisualAssetRole] = enum_column(VisualAssetRole, index=True)
    storage_kind: Mapped[VisualAssetStorageKind] = enum_column(VisualAssetStorageKind)
    object_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("stored_object.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    renderer_locator: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    mime_type: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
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
        ForeignKey("comic_image.id", ondelete="SET NULL"),
        nullable=True,
    )
    derived_from_asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("visual_asset.id", ondelete="SET NULL"),
        nullable=True,
    )
    crop_metadata: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    mask_asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("visual_asset.id", ondelete="SET NULL"),
        nullable=True,
    )
    approved_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(), nullable=True
    )

    stored_object: Mapped[Optional["StoredObject"]] = relationship()


class ReferenceGenerationTask(TimestampMixin, Base):
    """人物/场景/物品参考图后台生成任务，与分页图片任务分离。"""

    __tablename__ = "reference_generation_task"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    outline_character_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("outline_character.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    entity_type: Mapped[VisualEntityType] = enum_column(
        VisualEntityType, default=VisualEntityType.CHARACTER, index=True
    )
    entity_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    entity_key: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    reference_subject_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("reference_subject.id", ondelete="SET NULL"),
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
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(), nullable=True
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(), nullable=True
    )

    project: Mapped["ComicProject"] = relationship()
    outline_character: Mapped[Optional["OutlineCharacter"]] = relationship()
    reference_subject: Mapped[Optional["ReferenceSubject"]] = relationship()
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

    task: Mapped["ReferenceGenerationTask"] = relationship(
        back_populates="runs"
    )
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

    run: Mapped["ReferenceGenerationRun"] = relationship(
        back_populates="images"
    )
    stored_object: Mapped["StoredObject"] = relationship()
    promoted_asset: Mapped[Optional["VisualAsset"]] = relationship()


class ComicPage(TimestampMixin, Base):
    """漫画页面表：保存单页脚本和最终选择的生成图片。"""

    __tablename__ = "comic_page"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    section_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("script_section.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    scene_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("script_scene.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    page_no: Mapped[int] = mapped_column(Integer)
    summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    characters: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    clothing: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    scene: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    scene_conditions: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONType, nullable=True)
    composition: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    character_action: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    dialogue: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[ComicPageStatus] = enum_column(
        ComicPageStatus,
        default=ComicPageStatus.DRAFT,
    )
    script_review_status: Mapped[PageScriptReviewStatus] = enum_column(
        PageScriptReviewStatus,
        default=PageScriptReviewStatus.UNREVIEWED,
    )
    script_review_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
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
    section: Mapped[Optional["ScriptSection"]] = relationship(back_populates="pages")
    script_scene: Mapped[Optional["ScriptScene"]] = relationship(back_populates="pages")
    # visual_characters 是角色视觉设定绑定；characters 字段仍保存本页局部人物描述文本。
    visual_characters: Mapped[list["ScriptCharacter"]] = relationship(
        secondary=comic_page_character_table,
        back_populates="pages",
    )
    images: Mapped[list["ComicImage"]] = relationship(
        back_populates="page",
        cascade="all, delete-orphan",
        foreign_keys="ComicImage.page_id",
    )
    # selected_image 与 images 都关联 comic_image，需要显式指定外键避免歧义。
    selected_image: Mapped[Optional["ComicImage"]] = relationship(
        foreign_keys=[selected_image_id],
        post_update=True,
    )
    tasks: Mapped[list["GenerationTask"]] = relationship(back_populates="page")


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
    # 一个外部请求可能返回多张图；一致性轨道只消费 artifact_index=1 的主产物。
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
    """生成任务表：记录提交到生图 Provider 的任务状态和冻结快照。"""

    __tablename__ = "generation_task"

    # 首个外部请求前冻结整批输入；暂停继续不重新选择素材或种子。
    input_snapshot: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONType, nullable=True)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    page_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("comic_page.id", ondelete="SET NULL"),
        nullable=True,
    )
    script_task_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("script_generation_task.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    tool_preset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("image_generation_tool_preset.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    parent_task_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("generation_task.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    task_kind: Mapped[GenerationTaskKind] = enum_column(
        GenerationTaskKind,
        default=GenerationTaskKind.LEGACY,
        index=True,
    )
    seed_strategy: Mapped[Optional[SeedStrategy]] = enum_column(
        SeedStrategy,
        nullable=True,
    )
    candidate_count: Mapped[int] = mapped_column(Integer, default=1)
    comfy_prompt_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status: Mapped[GenerationTaskStatus] = enum_column(
        GenerationTaskStatus,
        default=GenerationTaskStatus.PENDING,
    )
    batch_size: Mapped[int] = mapped_column(Integer, default=1)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # 由当前应用进程的后台线程定期刷新，用来识别异常退出后遗留的 running 任务。
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(),
        nullable=True,
    )

    project: Mapped["ComicProject"] = relationship(back_populates="tasks")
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
    tool_preset: Mapped[Optional["ImageGenerationToolPreset"]] = relationship()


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
    script_task_id: Mapped[int] = mapped_column(
        ForeignKey("script_generation_task.id", ondelete="CASCADE"),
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
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(), nullable=True
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(), nullable=True
    )

    batch_task: Mapped["GenerationTask"] = relationship(
        foreign_keys=[batch_task_id]
    )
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


class ScriptGenerationTask(TimestampMixin, Base):
    """分页脚本生成任务表：记录单页/批量脚本生成的状态。"""

    __tablename__ = "script_generation_task"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("comic_project.id", ondelete="CASCADE"),
        index=True,
    )
    outline_version_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("outline_version.id", ondelete="SET NULL"),
        nullable=True,
    )
    status: Mapped[ScriptGenerationTaskStatus] = enum_column(
        ScriptGenerationTaskStatus,
        default=ScriptGenerationTaskStatus.PENDING,
    )
    mode: Mapped[ScriptGenerationMode] = enum_column(ScriptGenerationMode)
    total_pages: Mapped[int] = mapped_column(Integer)
    target_page_no: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    user_requirement: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    section_plan: Mapped[Optional[list[dict[str, Any]]]] = mapped_column(JSONType, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # 只由当前进程真实执行中的任务刷新，重启后未刷新即会被识别为僵尸任务。
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(
        AwareUTCDateTime(),
        nullable=True,
    )

    project: Mapped["ComicProject"] = relationship(back_populates="script_tasks")
    outline_version: Mapped[Optional["OutlineVersion"]] = relationship(
        back_populates="script_tasks",
    )
    sections: Mapped[list["ScriptSection"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
    )
    scenes: Mapped[list["ScriptScene"]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
    )
    image_spec_compilations: Mapped[list["ImageSpecCompilation"]] = relationship(
        back_populates="script_task",
        cascade="all, delete-orphan",
    )


class ScriptSection(TimestampMixin, Base):
    """分页脚本分段表：保存一次脚本任务里的故事节奏划分。"""

    __tablename__ = "script_section"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[int] = mapped_column(
        ForeignKey("script_generation_task.id", ondelete="CASCADE"),
        index=True,
    )
    section_no: Mapped[int] = mapped_column(Integer)
    page_start: Mapped[int] = mapped_column(Integer)
    page_end: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(255), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[ScriptSectionStatus] = enum_column(
        ScriptSectionStatus,
        default=ScriptSectionStatus.GENERATING,
    )
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    task: Mapped["ScriptGenerationTask"] = relationship(back_populates="sections")
    pages: Mapped[list["ComicPage"]] = relationship(back_populates="section")
    characters: Mapped[list["ScriptCharacter"]] = relationship(
        back_populates="section",
        cascade="all, delete-orphan",
    )


class ScriptScene(TimestampMixin, Base):
    """脚本任务内的中心化场景设定，用于保持同一场景跨页视觉一致。"""

    __tablename__ = "script_scene"
    __table_args__ = (
        UniqueConstraint("task_id", "scene_key", name="uq_script_scene_task_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[int] = mapped_column(
        ForeignKey("script_generation_task.id", ondelete="CASCADE"),
        index=True,
    )
    reference_subject_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("reference_subject.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # use_alter 打破与 scene_visual_version 的循环外键依赖。
    selected_visual_version_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey(
            "scene_visual_version.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_script_scene_selected_visual_version_id",
        ),
        nullable=True,
    )
    scene_key: Mapped[str] = mapped_column(String(120), index=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    location_type: Mapped[str] = mapped_column(Text, default="")
    time_of_day: Mapped[str] = mapped_column(Text, default="")
    lighting: Mapped[str] = mapped_column(Text, default="")
    weather: Mapped[str] = mapped_column(Text, default="")
    environment_details: Mapped[str] = mapped_column(Text, default="")
    color_palette: Mapped[str] = mapped_column(Text, default="")
    negative_constraints: Mapped[str] = mapped_column(Text, default="")

    task: Mapped["ScriptGenerationTask"] = relationship(back_populates="scenes")
    reference_subject: Mapped[Optional["ReferenceSubject"]] = relationship()
    pages: Mapped[list["ComicPage"]] = relationship(back_populates="script_scene")
    visual_versions: Mapped[list["SceneVisualVersion"]] = relationship(
        back_populates="script_scene",
        foreign_keys="SceneVisualVersion.script_scene_id",
        cascade="all, delete-orphan",
    )
    selected_visual_version: Mapped[Optional["SceneVisualVersion"]] = relationship(
        foreign_keys=[selected_visual_version_id],
        post_update=True,
    )


class ScriptCharacter(TimestampMixin, Base):
    """脚本分段内的角色细化设定，用于表达该分段中的造型和状态变化。"""

    __tablename__ = "script_character"
    __table_args__ = (
        UniqueConstraint("section_id", "character_key", name="uq_script_character_section_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    section_id: Mapped[int] = mapped_column(
        ForeignKey("script_section.id", ondelete="CASCADE"),
        index=True,
    )
    outline_character_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("outline_character.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    outfit_variant_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("outfit_variant.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    character_key: Mapped[str] = mapped_column(String(120), index=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    section_role: Mapped[str] = mapped_column(Text, default="")
    current_hairstyle: Mapped[str] = mapped_column(Text, default="")
    current_clothing: Mapped[str] = mapped_column(Text, default="")
    current_accessories: Mapped[str] = mapped_column(Text, default="")
    current_state: Mapped[str] = mapped_column(Text, default="")
    emotion: Mapped[str] = mapped_column(Text, default="")
    temporary_changes: Mapped[str] = mapped_column(Text, default="")
    negative_constraints: Mapped[str] = mapped_column(Text, default="")

    section: Mapped["ScriptSection"] = relationship(back_populates="characters")
    outline_character: Mapped[Optional["OutlineCharacter"]] = relationship(
        back_populates="section_characters",
    )
    outfit_variant: Mapped[Optional["OutfitVariant"]] = relationship(
        back_populates="section_characters"
    )
    pages: Mapped[list["ComicPage"]] = relationship(
        secondary=comic_page_character_table,
        back_populates="visual_characters",
    )


class ImageSpecCompilation(TimestampMixin, Base):
    """一次全任务 ImageSpec 编译尝试，持久保存部分进度和失败页。"""

    __tablename__ = "image_spec_compilation"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    script_task_id: Mapped[int] = mapped_column(
        ForeignKey("script_generation_task.id", ondelete="CASCADE"),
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
    error_code: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    script_task: Mapped["ScriptGenerationTask"] = relationship(
        back_populates="image_spec_compilations"
    )


class PageShotPlan(Base):
    """模型无关镜头计划；同时固化当页输入上下文与 Hash 以支持过期判定。"""

    __tablename__ = "page_shot_plan"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    page_id: Mapped[int] = mapped_column(
        ForeignKey("comic_page.id", ondelete="CASCADE"),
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
    """按 Prompt 表达类型保存的结构化生成规格。"""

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
    prompt_type: Mapped[ImagePromptType] = enum_column(
        ImagePromptType,
        index=True,
    )
    negative_prompt_preset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("image_prompt_preset.id", ondelete="SET NULL"),
        nullable=True,
    )
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    positive_prompt: Mapped[str] = mapped_column(Text)
    negative_prompt: Mapped[str] = mapped_column(Text, default="")
    required_capabilities: Mapped[list[str]] = mapped_column(JSONType, default=list)
    warnings: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    source_hash: Mapped[str] = mapped_column(String(64), index=True)
    spec_hash: Mapped[str] = mapped_column(String(64), index=True)
    compiler_key: Mapped[str] = mapped_column(String(120))
    compiler_version: Mapped[str] = mapped_column(String(64), default="1")
    created_at: Mapped[datetime] = mapped_column(AwareUTCDateTime(), default=utc_now)

    page: Mapped["ComicPage"] = relationship()
    shot_plan: Mapped["PageShotPlan"] = relationship(back_populates="image_specs")
    generation_runs: Mapped[list["GenerationRun"]] = relationship(
        back_populates="image_spec",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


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
        ImageGenerationProvider,
        index=True,
    )
    prompt_type: Mapped[ImagePromptType] = enum_column(
        ImagePromptType,
        index=True,
    )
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
