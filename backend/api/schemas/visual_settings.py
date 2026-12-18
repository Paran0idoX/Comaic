"""画面设定（项目级场景、物品、服装造型版本与强类型参考原图）API Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from backend.models.enums import (
    ApprovalStatus,
    CharacterVisualType,
    EntitySource,
    VisualAssetRole,
    VisualEntityType,
)


class UpdateCharacterVisualTypeRequest(BaseModel):
    visual_type: CharacterVisualType


class CharacterVisualTypeResponse(UpdateCharacterVisualTypeRequest):
    id: int


class ApprovalRequest(BaseModel):
    status: Literal[
        ApprovalStatus.DRAFT, ApprovalStatus.APPROVED, ApprovalStatus.ARCHIVED
    ]


# ------------------------------------------------------------------
# ProjectScene
# ------------------------------------------------------------------


class ProjectSceneCreateRequest(BaseModel):
    scene_key: str | None = Field(default=None, max_length=120)
    name: str = Field(min_length=1, max_length=255)
    location_type: str = Field(default="", max_length=120)
    environment_details: str = ""
    color_palette: str = Field(default="", max_length=255)
    landmarks: list[Any] = Field(default_factory=list)
    spatial_relations: dict[str, Any] = Field(default_factory=dict)
    camera_presets: list[Any] = Field(default_factory=list)
    status: Literal[
        ApprovalStatus.DRAFT, ApprovalStatus.APPROVED, ApprovalStatus.ARCHIVED
    ] = ApprovalStatus.DRAFT


class ProjectSceneUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    location_type: str | None = Field(default=None, max_length=120)
    environment_details: str | None = None
    color_palette: str | None = Field(default=None, max_length=255)
    landmarks: list[Any] | None = None
    spatial_relations: dict[str, Any] | None = None
    camera_presets: list[Any] | None = None


class SceneUsageScriptItem(BaseModel):
    id: int
    title: str
    section_nos: list[int] = Field(default_factory=list)


class ProjectSceneUsageResponse(BaseModel):
    id: int
    binding_count: int
    asset_count: int
    scripts: list[SceneUsageScriptItem] = Field(default_factory=list)


class ProjectPropUsageResponse(BaseModel):
    id: int
    asset_count: int
    task_count: int


class ProjectSceneResponse(BaseModel):
    id: int
    project_id: int
    scene_key: str
    name: str
    location_type: str
    environment_details: str
    color_palette: str
    landmarks: list[Any]
    spatial_relations: dict[str, Any]
    camera_presets: list[Any]
    source: EntitySource
    status: ApprovalStatus
    approved_at: datetime | None
    created_at: datetime
    updated_at: datetime


# ------------------------------------------------------------------
# ProjectProp
# ------------------------------------------------------------------


class ProjectPropCreateRequest(BaseModel):
    prop_key: str | None = Field(default=None, max_length=120)
    name: str = Field(min_length=1, max_length=255)
    description: str = ""
    status: Literal[
        ApprovalStatus.DRAFT, ApprovalStatus.APPROVED, ApprovalStatus.ARCHIVED
    ] = ApprovalStatus.DRAFT


class ProjectPropUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None


class ProjectPropResponse(BaseModel):
    id: int
    project_id: int
    prop_key: str
    name: str
    description: str
    status: ApprovalStatus
    approved_at: datetime | None
    created_at: datetime
    updated_at: datetime


# ------------------------------------------------------------------
# OutfitVariant
# ------------------------------------------------------------------


class OutfitVariantRequest(BaseModel):
    character_id: int = Field(gt=0)
    key: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=255)
    garment_components: list[Any] = Field(default_factory=list)
    layer_order: list[Any] = Field(default_factory=list)
    colors: list[Any] = Field(default_factory=list)
    materials: list[Any] = Field(default_factory=list)
    patterns: list[Any] = Field(default_factory=list)
    accessories: list[Any] = Field(default_factory=list)
    trigger_tokens: list[Any] = Field(default_factory=list)


class OutfitApplicationTarget(BaseModel):
    """显式保留编辑入口与原绑定，避免编辑期间覆盖另一分段或新选择。"""

    section_character_id: int = Field(gt=0)
    script_id: int = Field(gt=0)
    expected_outfit_variant_id: int | None = Field(default=None, gt=0)


class OutfitVariantCreateRequest(OutfitVariantRequest):
    apply_to: OutfitApplicationTarget | None = None


class OutfitVariantResponse(OutfitVariantRequest):
    id: int
    project_id: int
    version: int
    status: ApprovalStatus
    approved_at: datetime | None
    created_at: datetime
    updated_at: datetime


class AssignOutfitRequest(BaseModel):
    outfit_variant_id: int | None = Field(default=None, gt=0)


# ------------------------------------------------------------------
# VisualAsset
# ------------------------------------------------------------------


class PromoteImageRequest(BaseModel):
    entity_type: VisualEntityType
    character_id: int | None = Field(default=None, gt=0)
    scene_id: int | None = Field(default=None, gt=0)
    prop_id: int | None = Field(default=None, gt=0)
    outfit_variant_id: int | None = Field(default=None, gt=0)
    role: VisualAssetRole
    approve: bool = False

    @model_validator(mode="after")
    def validate_owner(self):
        owners = [self.character_id, self.scene_id, self.prop_id]
        if sum(item is not None for item in owners) != 1:
            raise ValueError(
                "Exactly one of character_id, scene_id, or prop_id is required."
            )
        return self


class VisualAssetResponse(BaseModel):
    id: int
    project_id: int
    entity_type: VisualEntityType
    character_id: int | None = None
    scene_id: int | None = None
    prop_id: int | None = None
    outfit_variant_id: int | None = None
    role: VisualAssetRole
    object_id: int
    object_url: str
    mime_type: str | None
    sha256: str
    width: int | None
    height: int | None
    version: int
    status: ApprovalStatus
    source: str
    source_image_id: int | None
    derived_from_asset_id: int | None = None
    approved_at: datetime | None
    created_at: datetime
    updated_at: datetime
