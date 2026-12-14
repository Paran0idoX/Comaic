"""画面设定业务层：统一管理项目级固定场景、物品、服装造型版本与强类型参考原图。"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from typing import Any
from uuid import uuid4

from backend.i18n.errors import AppError
from backend.models.comic import (
    OutfitVariant,
    ProjectProp,
    ProjectScene,
    ScriptSectionCharacter,
    VisualAsset,
)
from backend.models.enums import (
    ApprovalStatus,
    CharacterVisualType,
    EntitySource,
    VisualAssetRole,
    VisualAssetSource,
    VisualEntityType,
)
from backend.models.time import utc_now
from backend.repositories.visual_settings_repository import VisualSettingsRepository
from backend.storage.base import ObjectStore
from backend.storage.factory import get_object_store
from backend.storage.ingest import ImageIngestService, MAX_IMAGE_BYTES
from backend.utils.json_utils import canonical_json


MAX_ASSET_BYTES = MAX_IMAGE_BYTES
ALLOWED_ASSET_ROLES: dict[VisualEntityType, set[VisualAssetRole]] = {
    VisualEntityType.CHARACTER: {
        VisualAssetRole.IDENTITY_FACE,
        VisualAssetRole.IDENTITY_FULL_BODY,
        VisualAssetRole.IDENTITY_SIDE,
        VisualAssetRole.IDENTITY_BACK,
    },
    VisualEntityType.SCENE: {
        VisualAssetRole.SCENE_MASTER,
    },
    VisualEntityType.PROP: {
        VisualAssetRole.PROP_REFERENCE,
    },
}


@dataclass
class VisualSettingsDraftSummary:
    """确认分段规划后自动派生服装造型草稿的统计摘要。"""

    created_outfits: int = 0
    reused_outfits: int = 0
    preserved_outfits: int = 0
    skipped_characters: int = 0

    @property
    def outfit_count(self) -> int:
        return self.created_outfits + self.reused_outfits + self.preserved_outfits

    def event_payload(self) -> dict[str, int]:
        return {
            "outfit_count": self.outfit_count,
            "created_outfits": self.created_outfits,
            "reused_outfits": self.reused_outfits,
            "preserved_outfits": self.preserved_outfits,
            "skipped_characters": self.skipped_characters,
        }


class VisualSettingsService:
    """项目级视觉设定与参考原图业务层：验证实体归属、文件完整性与人工确认边界。"""

    def __init__(
        self,
        repository: VisualSettingsRepository,
        *,
        store: ObjectStore | None = None,
    ):
        self.repository = repository
        self.store = store or get_object_store()

    # ------------------------------------------------------------------
    # 自动派生分段服装造型草稿
    # ------------------------------------------------------------------

    def derive_script_outfit_drafts(
        self,
        *,
        project_id: int,
        section_characters: list[ScriptSectionCharacter],
        commit: bool = True,
    ) -> VisualSettingsDraftSummary:
        """从已确认分段规划派生服装造型草稿并幂等绑定；人工已有绑定保持不动。"""

        self._require_project(project_id)
        summary = VisualSettingsDraftSummary()
        for section_char in section_characters:
            if section_char.outfit_variant_id is not None:
                summary.preserved_outfits += 1
                continue
            character = section_char.character or self.repository.get_character(
                section_char.character_id
            )
            if character is None or character.project_id != project_id:
                summary.skipped_characters += 1
                continue

            clothing = self._stable_outfit_text(
                section_char.current_clothing,
                character.default_clothing,
            )
            accessories = self._stable_outfit_text(
                section_char.current_accessories,
                character.default_accessories,
            )
            color_palette = self._first_text(character.default_color_palette)
            if not any((clothing, accessories, color_palette)):
                summary.skipped_characters += 1
                continue

            outfit_content = {
                "garment_components": self._text_list(clothing),
                "layer_order": [],
                "colors": self._text_list(color_palette),
                "materials": [],
                "patterns": [],
                "accessories": self._text_list(accessories),
                "trigger_tokens": [],
            }
            digest = hashlib.sha256(
                canonical_json(outfit_content).encode("utf-8")
            ).hexdigest()[:20]
            outfit_key = f"script_{digest}"
            outfit = self.repository.get_latest_outfit_variant_by_key(
                character_id=character.id,
                key=outfit_key,
            )
            if outfit is not None and outfit.status in (
                ApprovalStatus.DELETED,
                ApprovalStatus.ARCHIVED,
            ):
                summary.skipped_characters += 1
                continue
            if outfit is None:
                outfit = self.repository.create_outfit_variant(
                    project_id=project_id,
                    character_id=character.id,
                    key=outfit_key,
                    version=self.repository.next_outfit_version(
                        character_id=character.id,
                        key=outfit_key,
                    ),
                    name=self._automatic_outfit_name(
                        character.name or character.character_key,
                        clothing or accessories or color_palette,
                    ),
                    garment_components=outfit_content["garment_components"],
                    layer_order=outfit_content["layer_order"],
                    colors=outfit_content["colors"],
                    materials=outfit_content["materials"],
                    patterns=outfit_content["patterns"],
                    accessories=outfit_content["accessories"],
                    trigger_tokens=outfit_content["trigger_tokens"],
                    status=ApprovalStatus.DRAFT,
                    commit=False,
                )
                summary.created_outfits += 1
            else:
                summary.reused_outfits += 1
            self.repository.assign_outfit_variant(
                section_character_id=section_char.id,
                outfit_variant_id=outfit.id,
                commit=False,
            )

        if commit:
            self.repository.commit()
        return summary

    # ------------------------------------------------------------------
    # 角色视觉类型（ViStoryBench CIDS 路由）
    # ------------------------------------------------------------------

    def update_character_visual_type(
        self,
        *,
        character_id: int,
        visual_type: CharacterVisualType,
    ):
        character = self.repository.get_character(character_id)
        if character is None:
            raise AppError(
                code="outline.character_not_found",
                status_code=404,
                debug_message=f"ProjectCharacter not found: {character_id}",
            )
        return self.repository.update_character_visual_type(
            character_id=character_id,
            visual_type=visual_type,
        )

    # ------------------------------------------------------------------
    # ProjectScene（项目级固定场景唯一真值）
    # ------------------------------------------------------------------

    def list_scenes(
        self, *, project_id: int, include_archived: bool = False
    ) -> list[ProjectScene]:
        self._require_project(project_id)
        return self.repository.list_scenes(
            project_id=project_id,
            include_archived=include_archived,
        )

    def create_scene(
        self,
        *,
        project_id: int,
        name: str,
        scene_key: str | None = None,
        location_type: str = "",
        environment_details: str = "",
        color_palette: str = "",
        landmarks: list[Any] | None = None,
        spatial_relations: dict[str, Any] | None = None,
        camera_presets: list[Any] | None = None,
        status: ApprovalStatus = ApprovalStatus.DRAFT,
    ) -> ProjectScene:
        self._require_project(project_id)
        if status == ApprovalStatus.DELETED:
            raise AppError("visual.configuration_deleted", status_code=409)
        normalized_name = self._required(name, "Scene name")
        normalized_key = (scene_key or f"scene_{uuid4().hex[:12]}").strip()
        if not normalized_key or len(normalized_key) > 120:
            raise AppError("visual.scene_invalid", status_code=422)
        if self.repository.get_scene_by_key(
            project_id=project_id, scene_key=normalized_key
        ):
            raise AppError("visual.scene_key_exists", status_code=409)
        return self.repository.create_scene(
            project_id=project_id,
            scene_key=normalized_key,
            name=normalized_name,
            location_type=location_type.strip(),
            environment_details=environment_details.strip(),
            color_palette=color_palette.strip(),
            landmarks=list(landmarks or []),
            spatial_relations=dict(spatial_relations or {}),
            camera_presets=list(camera_presets or []),
            source=EntitySource.MANUAL,
            status=status,
        )

    def update_scene(
        self,
        *,
        scene_id: int,
        name: str | None = None,
        location_type: str | None = None,
        environment_details: str | None = None,
        color_palette: str | None = None,
        landmarks: list[Any] | None = None,
        spatial_relations: dict[str, Any] | None = None,
        camera_presets: list[Any] | None = None,
    ) -> ProjectScene:
        scene = self.repository.get_scene(scene_id)
        if scene is None or scene.status == ApprovalStatus.DELETED:
            raise AppError("visual.scene_not_found", status_code=404)
        values: dict[str, Any] = {}
        if name is not None:
            values["name"] = self._required(name, "Scene name")
        if location_type is not None:
            values["location_type"] = location_type.strip()
        if environment_details is not None:
            values["environment_details"] = environment_details.strip()
        if color_palette is not None:
            values["color_palette"] = color_palette.strip()
        if landmarks is not None:
            values["landmarks"] = list(landmarks)
        if spatial_relations is not None:
            values["spatial_relations"] = dict(spatial_relations)
        if camera_presets is not None:
            values["camera_presets"] = list(camera_presets)
        if not values:
            return scene
        return self.repository.update_scene(scene_id, values=values)

    def set_scene_status(
        self, *, scene_id: int, status: ApprovalStatus
    ) -> ProjectScene:
        scene = self.repository.get_scene(scene_id)
        if scene is None or scene.status == ApprovalStatus.DELETED:
            raise AppError("visual.scene_not_found", status_code=404)
        if status == ApprovalStatus.DELETED:
            raise AppError("visual.configuration_deleted", status_code=409)
        return self.repository.set_approval_status(scene, status)

    def scene_usage(self, *, scene_id: int) -> dict[str, Any]:
        scene = self.repository.get_scene(scene_id)
        if scene is None:
            raise AppError("visual.scene_not_found", status_code=404)
        return self.repository.scene_usage(scene_id)

    def delete_scene(self, *, scene_id: int) -> None:
        scene = self.repository.get_scene(scene_id)
        if scene is None:
            raise AppError("visual.scene_not_found", status_code=404)
        usage = self.repository.scene_usage(scene_id)
        if usage["binding_count"] > 0:
            raise AppError(
                "visual.scene_in_use",
                status_code=409,
                params={
                    "binding_count": usage["binding_count"],
                    "asset_count": usage["asset_count"],
                },
            )
        self.repository.delete_scene(scene_id)

    # ------------------------------------------------------------------
    # ProjectProp（项目级物品目录）
    # ------------------------------------------------------------------

    def list_props(
        self, *, project_id: int, include_archived: bool = False
    ) -> list[ProjectProp]:
        self._require_project(project_id)
        return self.repository.list_props(
            project_id=project_id,
            include_archived=include_archived,
        )

    def create_prop(
        self,
        *,
        project_id: int,
        name: str,
        prop_key: str | None = None,
        description: str = "",
        status: ApprovalStatus = ApprovalStatus.DRAFT,
    ) -> ProjectProp:
        self._require_project(project_id)
        if status == ApprovalStatus.DELETED:
            raise AppError("visual.configuration_deleted", status_code=409)
        normalized_name = self._required(name, "Prop name")
        normalized_key = (prop_key or f"prop_{uuid4().hex[:12]}").strip()
        if not normalized_key or len(normalized_key) > 120:
            raise AppError("visual.prop_invalid", status_code=422)
        if self.repository.get_prop_by_key(
            project_id=project_id, prop_key=normalized_key
        ):
            raise AppError("visual.prop_key_exists", status_code=409)
        return self.repository.create_prop(
            project_id=project_id,
            prop_key=normalized_key,
            name=normalized_name,
            description=description.strip(),
            status=status,
        )

    def update_prop(
        self,
        *,
        prop_id: int,
        name: str | None = None,
        description: str | None = None,
    ) -> ProjectProp:
        prop = self.repository.get_prop(prop_id)
        if prop is None or prop.status == ApprovalStatus.DELETED:
            raise AppError("visual.prop_not_found", status_code=404)
        values: dict[str, Any] = {}
        if name is not None:
            values["name"] = self._required(name, "Prop name")
        if description is not None:
            values["description"] = description.strip()
        if not values:
            return prop
        return self.repository.update_prop(prop_id, values=values)

    def set_prop_status(
        self, *, prop_id: int, status: ApprovalStatus
    ) -> ProjectProp:
        prop = self.repository.get_prop(prop_id)
        if prop is None or prop.status == ApprovalStatus.DELETED:
            raise AppError("visual.prop_not_found", status_code=404)
        if status == ApprovalStatus.DELETED:
            raise AppError("visual.configuration_deleted", status_code=409)
        return self.repository.set_approval_status(prop, status)

    def prop_usage(self, *, prop_id: int) -> dict[str, Any]:
        prop = self.repository.get_prop(prop_id)
        if prop is None:
            raise AppError("visual.prop_not_found", status_code=404)
        return self.repository.prop_usage(prop_id)

    def delete_prop(self, *, prop_id: int) -> None:
        prop = self.repository.get_prop(prop_id)
        if prop is None:
            raise AppError("visual.prop_not_found", status_code=404)
        usage = self.repository.prop_usage(prop_id)
        if self.repository.is_prop_referenced(prop_id):
            raise AppError(
                "visual.prop_in_use",
                status_code=409,
                params={
                    "asset_count": usage["asset_count"],
                    "task_count": usage["task_count"],
                },
            )
        self.repository.delete_prop(prop_id)

    # ------------------------------------------------------------------
    # OutfitVariant（角色服装造型版本）
    # ------------------------------------------------------------------

    def list_outfits(
        self, *, project_id: int, character_id: int | None = None
    ) -> list[OutfitVariant]:
        self._require_project(project_id)
        return self.repository.list_outfit_variants(
            project_id=project_id,
            character_id=character_id,
        )

    def create_outfit(
        self,
        *,
        project_id: int,
        character_id: int,
        key: str,
        name: str,
        garment_components: list[Any] | None = None,
        layer_order: list[Any] | None = None,
        colors: list[Any] | None = None,
        materials: list[Any] | None = None,
        patterns: list[Any] | None = None,
        accessories: list[Any] | None = None,
        trigger_tokens: list[Any] | None = None,
        apply_to: dict[str, Any] | None = None,
    ) -> OutfitVariant:
        """追加造型版本；传入 apply_to 时原子确认并绑定到目标分段角色。"""

        self._validate_character_owner(project_id, character_id)
        section_char = None
        if apply_to is not None:
            section_char = self.repository.get_section_character(
                int(apply_to["section_character_id"])
            )
            if (
                section_char is None
                or section_char.section.script_id != int(apply_to["script_id"])
                or section_char.character_id != character_id
                or section_char.character.project_id != project_id
            ):
                raise AppError(
                    code="visual.configuration_apply_target_invalid",
                    status_code=422,
                )
        normalized_key = self._required(key, "Outfit key")
        return self.repository.create_outfit_variant(
            apply_to_section_character_id=(
                section_char.id if section_char is not None else None
            ),
            expected_outfit_variant_id=(
                apply_to.get("expected_outfit_variant_id") if apply_to else None
            ),
            project_id=project_id,
            character_id=character_id,
            key=normalized_key,
            version=self.repository.next_outfit_version(
                character_id=character_id,
                key=normalized_key,
            ),
            name=self._required(name, "Outfit name"),
            garment_components=list(garment_components or []),
            layer_order=list(layer_order or []),
            colors=list(colors or []),
            materials=list(materials or []),
            patterns=list(patterns or []),
            accessories=list(accessories or []),
            trigger_tokens=list(trigger_tokens or []),
            status=ApprovalStatus.DRAFT,
        )

    def set_outfit_status(
        self, *, outfit_id: int, status: ApprovalStatus
    ) -> OutfitVariant:
        outfit = self.repository.get_outfit_variant(outfit_id)
        if outfit is None:
            raise AppError("common.not_found", status_code=404)
        if outfit.status == ApprovalStatus.DELETED or status == ApprovalStatus.DELETED:
            raise AppError("visual.configuration_deleted", status_code=409)
        if status == ApprovalStatus.ARCHIVED:
            self.repository.retire_outfit(outfit, status)
            return outfit
        return self.repository.set_approval_status(outfit, status)

    def outfit_usage(self, *, outfit_id: int) -> dict[str, Any]:
        outfit = self.repository.get_outfit_variant(outfit_id)
        if outfit is None:
            raise AppError("common.not_found", status_code=404)
        bindings = self.repository.outfit_bindings(outfit.id)
        return {
            "id": outfit.id,
            "status": outfit.status.value,
            "binding_count": len(bindings),
            "bindings": [
                {
                    "id": binding.id,
                    "script_id": binding.section.script_id,
                    "section_no": binding.section.section_no,
                    "character_id": binding.character_id,
                }
                for binding in bindings
            ],
        }

    def delete_outfit_draft(self, *, outfit_id: int) -> dict[str, int]:
        outfit = self.repository.get_outfit_variant(outfit_id)
        if outfit is None:
            raise AppError("common.not_found", status_code=404)
        if outfit.status == ApprovalStatus.DELETED:
            return {"id": outfit_id}
        if outfit.status != ApprovalStatus.DRAFT:
            raise AppError(
                code="visual.configuration_delete_requires_draft",
                status_code=409,
            )
        self.repository.retire_outfit(outfit, ApprovalStatus.DELETED)
        return {"id": outfit_id}

    def assign_outfit(
        self, *, section_character_id: int, outfit_variant_id: int | None
    ) -> ScriptSectionCharacter:
        section_char = self.repository.get_section_character(section_character_id)
        if section_char is None:
            raise AppError("common.not_found", status_code=404)
        if outfit_variant_id is not None:
            variant = self.repository.get_outfit_variant(outfit_variant_id)
            if (
                variant is None
                or variant.character_id != section_char.character_id
                or variant.status != ApprovalStatus.APPROVED
            ):
                raise AppError("visual.owner_invalid", status_code=422)
        return self.repository.assign_outfit_variant(
            section_character_id=section_character_id,
            outfit_variant_id=outfit_variant_id,
        )

    # ------------------------------------------------------------------
    # VisualAsset（强类型独立参考原图）
    # ------------------------------------------------------------------

    def list_assets(
        self,
        *,
        project_id: int,
        entity_type: VisualEntityType | None = None,
        character_id: int | None = None,
        scene_id: int | None = None,
        prop_id: int | None = None,
        status: ApprovalStatus | None = None,
    ) -> list[VisualAsset]:
        self._require_project(project_id)
        return self.repository.list_assets(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            status=status,
        )

    def upload_asset(
        self,
        *,
        project_id: int,
        entity_type: VisualEntityType,
        role: VisualAssetRole,
        content: bytes,
        character_id: int | None = None,
        scene_id: int | None = None,
        prop_id: int | None = None,
        outfit_variant_id: int | None = None,
        source: VisualAssetSource = VisualAssetSource.UPLOAD,
        source_image_id: int | None = None,
        approve: bool = False,
        commit: bool = True,
    ) -> VisualAsset:
        self._validate_asset_owner(
            project_id=project_id,
            entity_type=entity_type,
            role=role,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
        )
        ingested = ImageIngestService(self.repository.session, self.store).ingest(
            content
        )
        version = self.repository.next_asset_version(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            role=role,
        )
        status = ApprovalStatus.APPROVED if approve else ApprovalStatus.DRAFT
        return self.repository.create_asset(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
            role=role,
            source=source,
            version=version,
            object_id=ingested.stored_object.id,
            mime_type=ingested.content_type,
            sha256=ingested.sha256,
            width=ingested.width,
            height=ingested.height,
            source_image_id=source_image_id,
            status=status,
            approved_at=utc_now() if approve else None,
            commit=commit,
        )

    def create_asset_from_object(
        self,
        *,
        project_id: int,
        entity_type: VisualEntityType,
        role: VisualAssetRole,
        object_id: int,
        mime_type: str | None,
        sha256: str,
        width: int | None,
        height: int | None,
        source: VisualAssetSource,
        character_id: int | None = None,
        scene_id: int | None = None,
        prop_id: int | None = None,
        outfit_variant_id: int | None = None,
        source_image_id: int | None = None,
        approve: bool = False,
        commit: bool = True,
    ) -> VisualAsset:
        """复用已入库的内容寻址对象创建视觉资产，不重复复制二进制内容。"""

        self._validate_asset_owner(
            project_id=project_id,
            entity_type=entity_type,
            role=role,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
        )
        version = self.repository.next_asset_version(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            role=role,
        )
        status = ApprovalStatus.APPROVED if approve else ApprovalStatus.DRAFT
        return self.repository.create_asset(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
            role=role,
            source=source,
            version=version,
            object_id=object_id,
            mime_type=mime_type,
            sha256=sha256,
            width=width,
            height=height,
            source_image_id=source_image_id,
            status=status,
            approved_at=utc_now() if approve else None,
            commit=commit,
        )

    def promote_image(
        self,
        *,
        image_id: int,
        entity_type: VisualEntityType,
        role: VisualAssetRole,
        character_id: int | None = None,
        scene_id: int | None = None,
        prop_id: int | None = None,
        outfit_variant_id: int | None = None,
        approve: bool = False,
    ) -> VisualAsset:
        image = self.repository.get_comic_image(image_id)
        if (
            image is None
            or image.stored_object is None
            or not self.store.exists(image.stored_object.key)
        ):
            raise AppError(
                code="common.not_found",
                status_code=404,
                debug_message=f"ComicImage file not found: {image_id}",
            )
        return self.create_asset_from_object(
            project_id=image.page.project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
            role=role,
            object_id=image.object_id,
            mime_type=image.stored_object.content_type,
            sha256=image.sha256 or image.stored_object.sha256,
            width=image.width,
            height=image.height,
            source=VisualAssetSource.GENERATED_IMAGE,
            source_image_id=image.id,
            approve=approve,
        )

    def set_asset_status(
        self, *, asset_id: int, status: ApprovalStatus, commit: bool = True
    ) -> VisualAsset:
        asset = self.repository.get_asset(asset_id)
        if asset is None:
            raise AppError(
                code="common.not_found",
                status_code=404,
                debug_message=f"VisualAsset not found: {asset_id}",
            )
        if status == ApprovalStatus.DELETED:
            raise AppError("visual.configuration_deleted", status_code=409)
        return self.repository.set_asset_approval_status(asset, status, commit=commit)

    # ------------------------------------------------------------------
    # 校验与文本辅助
    # ------------------------------------------------------------------

    def _require_project(self, project_id: int) -> None:
        if self.repository.get_project(project_id) is None:
            raise AppError(
                code="project.not_found",
                status_code=404,
                debug_message=f"ComicProject not found: {project_id}",
            )

    def _validate_character_owner(self, project_id: int, character_id: int) -> None:
        character = self.repository.get_character(character_id)
        if character is None or character.project_id != project_id:
            raise AppError(
                code="reference.owner_invalid",
                status_code=422,
                debug_message=f"ProjectCharacter not found for project {project_id}: {character_id}",
            )

    def _validate_asset_owner(
        self,
        *,
        project_id: int,
        entity_type: VisualEntityType,
        role: VisualAssetRole,
        character_id: int | None,
        scene_id: int | None,
        prop_id: int | None,
        outfit_variant_id: int | None,
    ) -> None:
        self._require_project(project_id)
        if role not in ALLOWED_ASSET_ROLES.get(entity_type, set()):
            raise AppError(
                code="reference.roles_invalid",
                status_code=422,
                debug_message=f"Visual asset role {role.value} is not valid for {entity_type.value}.",
            )
        if entity_type == VisualEntityType.CHARACTER:
            if character_id is None or scene_id is not None or prop_id is not None:
                raise AppError("reference.owner_invalid", status_code=422)
            self._validate_character_owner(project_id, character_id)
            if outfit_variant_id is not None:
                outfit = self.repository.get_outfit_variant(outfit_variant_id)
                if (
                    outfit is None
                    or outfit.project_id != project_id
                    or outfit.character_id != character_id
                    or outfit.status in {ApprovalStatus.ARCHIVED, ApprovalStatus.DELETED}
                ):
                    raise AppError("reference.outfit_invalid", status_code=422)
            return

        if outfit_variant_id is not None:
            raise AppError("reference.outfit_invalid", status_code=422)

        if entity_type == VisualEntityType.SCENE:
            if scene_id is None or character_id is not None or prop_id is not None:
                raise AppError("reference.owner_invalid", status_code=422)
            scene = self.repository.get_scene(scene_id)
            if (
                scene is None
                or scene.project_id != project_id
                or scene.status == ApprovalStatus.DELETED
            ):
                raise AppError("reference.owner_invalid", status_code=422)
            return

        if entity_type == VisualEntityType.PROP:
            if prop_id is None or character_id is not None or scene_id is not None:
                raise AppError("reference.owner_invalid", status_code=422)
            prop = self.repository.get_prop(prop_id)
            if (
                prop is None
                or prop.project_id != project_id
                or prop.status == ApprovalStatus.DELETED
            ):
                raise AppError("reference.owner_invalid", status_code=422)
            return

        raise AppError("reference.owner_invalid", status_code=422)

    @staticmethod
    def _first_text(*values: Any) -> str:
        for value in values:
            normalized = str(value or "").strip()
            if normalized:
                return normalized
        return ""

    @classmethod
    def _stable_outfit_text(cls, current: Any, default: Any) -> str:
        """相同基础服饰只因湿污、卷袖或持有位置变化时复用默认真值。"""

        current_text = cls._first_text(current)
        default_text = cls._first_text(default)
        if not current_text:
            return default_text
        if not default_text:
            return current_text

        def head(value: str) -> str:
            first = re.split(r"[，,。；;（(]", value, maxsplit=1)[0]
            return "".join(first.casefold().split())

        current_head = head(current_text)
        default_head = head(default_text)
        shorter = min(len(current_head), len(default_head))
        longer = max(len(current_head), len(default_head), 1)
        same_base = current_head == default_head or (
            shorter / longer >= 0.8
            and (current_head in default_head or default_head in current_head)
        )
        return default_text if same_base else current_text

    @classmethod
    def _text_list(cls, value: Any) -> list[str]:
        normalized = cls._first_text(value)
        return [normalized] if normalized else []

    @classmethod
    def _automatic_outfit_name(cls, character_name: Any, description: Any) -> str:
        name = cls._first_text(character_name) or "角色"
        detail = cls._first_text(description) or "脚本造型"
        return f"{name} · {detail}"[:255]

    @staticmethod
    def _required(value: str, field_name: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError(f"{field_name} cannot be empty.")
        return normalized
