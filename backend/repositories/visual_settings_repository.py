"""画面设定与项目级资产数据访问层：统一管理服装造型、固定场景、物品与强类型参考原图。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, selectinload

from backend.i18n.errors import AppError
from backend.models.comic import (
    ComicImage,
    ComicPage,
    ComicProject,
    ComicScript,
    OutfitVariant,
    ProjectCharacter,
    ProjectProp,
    ProjectScene,
    ReferenceGenerationRun,
    ReferenceGenerationTask,
    ReferenceImage,
    ScriptSection,
    ScriptSectionCharacter,
    VisualAsset,
    script_section_scene_table,
)
from backend.models.enums import (
    ApprovalStatus,
    CharacterVisualType,
    VisualAssetRole,
    VisualAssetSource,
    VisualEntityType,
)
from backend.models.time import utc_now


class VisualSettingsRepository:
    """项目级视觉资产（服装、场景、物品、参考原图）的数据访问层。"""

    def __init__(self, session: Session):
        self.session = session

    def get_project(self, project_id: int) -> ComicProject | None:
        return self.session.get(ComicProject, project_id)

    def get_character(self, character_id: int) -> ProjectCharacter | None:
        return self.session.get(ProjectCharacter, character_id)

    def update_character_visual_type(
        self,
        *,
        character_id: int,
        visual_type: CharacterVisualType,
    ) -> ProjectCharacter:
        character = self.get_character(character_id)
        if character is None:
            raise ValueError(f"ProjectCharacter not found: {character_id}")
        character.visual_type = visual_type
        self.session.commit()
        self.session.refresh(character)
        return character

    def get_section_character(
        self, section_character_id: int
    ) -> ScriptSectionCharacter | None:
        return self.session.scalar(
            select(ScriptSectionCharacter)
            .where(ScriptSectionCharacter.id == section_character_id)
            .options(
                selectinload(ScriptSectionCharacter.section),
                selectinload(ScriptSectionCharacter.character),
            )
        )

    def get_comic_image(self, image_id: int) -> ComicImage | None:
        return self.session.scalar(
            select(ComicImage)
            .where(ComicImage.id == image_id)
            .options(selectinload(ComicImage.stored_object))
        )

    # ------------------------------------------------------------------
    # Outfit variants（角色服装造型版本）
    # ------------------------------------------------------------------

    def list_outfit_variants(
        self,
        *,
        project_id: int,
        character_id: int | None = None,
    ) -> list[OutfitVariant]:
        statement = select(OutfitVariant).where(
            OutfitVariant.project_id == project_id,
            OutfitVariant.status != ApprovalStatus.DELETED,
        )
        if character_id is not None:
            statement = statement.where(OutfitVariant.character_id == character_id)
        return list(
            self.session.scalars(
                statement.order_by(
                    OutfitVariant.character_id,
                    OutfitVariant.key,
                    OutfitVariant.version.desc(),
                )
            )
        )

    def get_outfit_variant(self, variant_id: int) -> OutfitVariant | None:
        return self.session.get(OutfitVariant, variant_id)

    def get_latest_outfit_variant_by_key(
        self, *, character_id: int, key: str
    ) -> OutfitVariant | None:
        statement = (
            select(OutfitVariant)
            .where(OutfitVariant.character_id == character_id, OutfitVariant.key == key)
            .order_by(OutfitVariant.version.desc())
            .limit(1)
        )
        return self.session.scalar(statement)

    def next_outfit_version(self, *, character_id: int, key: str) -> int:
        current = self.session.scalar(
            select(func.max(OutfitVariant.version)).where(
                OutfitVariant.character_id == character_id,
                OutfitVariant.key == key,
            )
        )
        return int(current or 0) + 1

    def create_outfit_variant(
        self,
        *,
        apply_to_section_character_id: int | None = None,
        expected_outfit_variant_id: int | None = None,
        commit: bool = True,
        **values: Any,
    ) -> OutfitVariant:
        variant = OutfitVariant(**values)
        self.session.add(variant)
        try:
            if apply_to_section_character_id is not None:
                variant.status = ApprovalStatus.APPROVED
                variant.approved_at = utc_now()
                self.session.flush()
                result = self.session.execute(
                    update(ScriptSectionCharacter)
                    .where(
                        ScriptSectionCharacter.id == apply_to_section_character_id,
                        ScriptSectionCharacter.outfit_variant_id
                        == expected_outfit_variant_id,
                    )
                    .values(outfit_variant_id=variant.id)
                    .execution_options(synchronize_session=False)
                )
                if result.rowcount != 1:
                    raise AppError(
                        code="visual.configuration_binding_changed", status_code=409
                    )
            if commit:
                self.session.commit()
                self.session.refresh(variant)
            else:
                self.session.flush()
        except Exception:
            if commit:
                self.session.rollback()
            raise
        return variant

    def assign_outfit_variant(
        self,
        *,
        section_character_id: int,
        outfit_variant_id: int | None,
        commit: bool = True,
    ) -> ScriptSectionCharacter:
        item = self.session.get(ScriptSectionCharacter, section_character_id)
        if item is None:
            raise ValueError(f"ScriptSectionCharacter not found: {section_character_id}")
        item.outfit_variant_id = outfit_variant_id
        if commit:
            self.session.commit()
            self.session.refresh(item)
        else:
            self.session.flush()
        return item

    def outfit_bindings(self, outfit_id: int) -> list[ScriptSectionCharacter]:
        return list(
            self.session.scalars(
                select(ScriptSectionCharacter)
                .where(ScriptSectionCharacter.outfit_variant_id == outfit_id)
                .options(selectinload(ScriptSectionCharacter.section))
            )
        )

    def retire_outfit(self, outfit: OutfitVariant, status: ApprovalStatus) -> None:
        for binding in self.outfit_bindings(outfit.id):
            binding.outfit_variant_id = None
        outfit.status = status
        if status != ApprovalStatus.APPROVED:
            outfit.approved_at = None
        self.session.commit()

    # ------------------------------------------------------------------
    # ProjectScene（项目级固定场景唯一真值）
    # ------------------------------------------------------------------

    def list_scenes(
        self,
        *,
        project_id: int,
        include_archived: bool = False,
    ) -> list[ProjectScene]:
        statement = select(ProjectScene).where(
            ProjectScene.project_id == project_id,
            ProjectScene.status != ApprovalStatus.DELETED,
        )
        if not include_archived:
            statement = statement.where(ProjectScene.status != ApprovalStatus.ARCHIVED)
        return list(
            self.session.scalars(
                statement.order_by(ProjectScene.scene_key, ProjectScene.id)
            )
        )

    def get_scene(self, scene_id: int) -> ProjectScene | None:
        return self.session.get(ProjectScene, scene_id)

    def get_scene_by_key(self, *, project_id: int, scene_key: str) -> ProjectScene | None:
        return self.session.scalar(
            select(ProjectScene).where(
                ProjectScene.project_id == project_id,
                ProjectScene.scene_key == scene_key,
            )
        )

    def create_scene(self, *, commit: bool = True, **values: Any) -> ProjectScene:
        scene = ProjectScene(**values)
        if scene.status == ApprovalStatus.APPROVED and scene.approved_at is None:
            scene.approved_at = utc_now()
        self.session.add(scene)
        if commit:
            self.session.commit()
            self.session.refresh(scene)
        else:
            self.session.flush()
        return scene

    def update_scene(
        self, scene_id: int, *, values: dict[str, Any], commit: bool = True
    ) -> ProjectScene:
        scene = self.session.get(ProjectScene, scene_id)
        if scene is None:
            raise ValueError(f"ProjectScene not found: {scene_id}")
        for key, value in values.items():
            setattr(scene, key, value)
        if commit:
            self.session.commit()
            self.session.refresh(scene)
        else:
            self.session.flush()
        return scene

    def is_scene_referenced(self, scene_id: int) -> bool:
        in_section = (
            self.session.scalar(
                select(script_section_scene_table.c.section_id)
                .where(script_section_scene_table.c.scene_id == scene_id)
                .limit(1)
            )
            is not None
        )
        if in_section:
            return True
        return (
            self.session.scalar(
                select(ComicPage.id)
                .where(
                    (ComicPage.scene_id == scene_id)
                    | (ComicPage.planned_scene_id == scene_id)
                )
                .limit(1)
            )
            is not None
        )

    def scene_usage(self, scene_id: int) -> dict[str, Any]:
        """统计固定场景的剧本分段/页面引用数、关联剧本列表与参考素材数。"""

        section_rows = list(
            self.session.execute(
                select(
                    ScriptSection.id,
                    ComicScript.id,
                    ComicScript.title,
                    ScriptSection.section_no,
                )
                .join(
                    script_section_scene_table,
                    script_section_scene_table.c.section_id == ScriptSection.id,
                )
                .join(ComicScript, ScriptSection.script_id == ComicScript.id)
                .where(script_section_scene_table.c.scene_id == scene_id)
                .order_by(ComicScript.id, ScriptSection.section_no)
            )
        )
        page_rows = list(
            self.session.execute(
                select(
                    ComicPage.id,
                    ComicScript.id,
                    ComicScript.title,
                    ScriptSection.section_no,
                )
                .join(ScriptSection, ComicPage.section_id == ScriptSection.id)
                .join(ComicScript, ComicPage.script_id == ComicScript.id)
                .where(
                    (ComicPage.scene_id == scene_id)
                    | (ComicPage.planned_scene_id == scene_id)
                )
                .order_by(ComicScript.id, ScriptSection.section_no, ComicPage.id)
            )
        )
        scripts_map: dict[int, dict[str, Any]] = {}
        for _row_id, script_id, script_title, section_no in (*section_rows, *page_rows):
            entry = scripts_map.setdefault(
                int(script_id),
                {"id": int(script_id), "title": script_title, "section_nos": []},
            )
            if int(section_no) not in entry["section_nos"]:
                entry["section_nos"].append(int(section_no))
        for entry in scripts_map.values():
            entry["section_nos"].sort()
        asset_count = int(
            self.session.scalar(
                select(func.count(VisualAsset.id)).where(
                    VisualAsset.scene_id == scene_id
                )
            )
            or 0
        )
        return {
            "id": scene_id,
            "binding_count": len(section_rows) + len(page_rows),
            "asset_count": asset_count,
            "scripts": list(scripts_map.values()),
        }

    def delete_scene(self, scene_id: int, *, commit: bool = True) -> None:
        scene = self.session.get(ProjectScene, scene_id)
        if scene is None:
            raise ValueError(f"ProjectScene not found: {scene_id}")
        self.session.delete(scene)
        if commit:
            self.session.commit()
        else:
            self.session.flush()

    # ------------------------------------------------------------------
    # ProjectProp（项目级物品目录）
    # ------------------------------------------------------------------

    def list_props(
        self,
        *,
        project_id: int,
        include_archived: bool = False,
    ) -> list[ProjectProp]:
        statement = select(ProjectProp).where(
            ProjectProp.project_id == project_id,
            ProjectProp.status != ApprovalStatus.DELETED,
        )
        if not include_archived:
            statement = statement.where(ProjectProp.status != ApprovalStatus.ARCHIVED)
        return list(
            self.session.scalars(statement.order_by(ProjectProp.prop_key, ProjectProp.id))
        )

    def get_prop(self, prop_id: int) -> ProjectProp | None:
        return self.session.get(ProjectProp, prop_id)

    def get_prop_by_key(self, *, project_id: int, prop_key: str) -> ProjectProp | None:
        return self.session.scalar(
            select(ProjectProp).where(
                ProjectProp.project_id == project_id,
                ProjectProp.prop_key == prop_key,
            )
        )

    def create_prop(self, *, commit: bool = True, **values: Any) -> ProjectProp:
        prop = ProjectProp(**values)
        if prop.status == ApprovalStatus.APPROVED and prop.approved_at is None:
            prop.approved_at = utc_now()
        self.session.add(prop)
        if commit:
            self.session.commit()
            self.session.refresh(prop)
        else:
            self.session.flush()
        return prop

    def update_prop(
        self, prop_id: int, *, values: dict[str, Any], commit: bool = True
    ) -> ProjectProp:
        prop = self.session.get(ProjectProp, prop_id)
        if prop is None:
            raise ValueError(f"ProjectProp not found: {prop_id}")
        for key, value in values.items():
            setattr(prop, key, value)
        if commit:
            self.session.commit()
            self.session.refresh(prop)
        else:
            self.session.flush()
        return prop

    def prop_usage(self, prop_id: int) -> dict[str, Any]:
        """统计固定物品关联的参考素材数量与参考图生成任务数量。"""

        asset_count = int(
            self.session.scalar(
                select(func.count(VisualAsset.id)).where(
                    VisualAsset.prop_id == prop_id
                )
            )
            or 0
        )
        task_count = int(
            self.session.scalar(
                select(func.count(ReferenceGenerationTask.id)).where(
                    ReferenceGenerationTask.prop_id == prop_id
                )
            )
            or 0
        )
        return {
            "id": prop_id,
            "asset_count": asset_count,
            "task_count": task_count,
        }

    def is_prop_referenced(self, prop_id: int) -> bool:
        usage = self.prop_usage(prop_id)
        return usage["asset_count"] > 0 or usage["task_count"] > 0

    def delete_prop(self, prop_id: int, *, commit: bool = True) -> None:
        prop = self.session.get(ProjectProp, prop_id)
        if prop is None:
            raise ValueError(f"ProjectProp not found: {prop_id}")
        self.session.delete(prop)
        if commit:
            self.session.commit()
        else:
            self.session.flush()

    # ------------------------------------------------------------------
    # VisualAsset（强类型独立参考原图与互斥审批）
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
        statement = (
            select(VisualAsset)
            .where(VisualAsset.project_id == project_id)
            .options(selectinload(VisualAsset.stored_object))
        )
        if entity_type is not None:
            statement = statement.where(VisualAsset.entity_type == entity_type)
        if character_id is not None:
            statement = statement.where(VisualAsset.character_id == character_id)
        if scene_id is not None:
            statement = statement.where(VisualAsset.scene_id == scene_id)
        if prop_id is not None:
            statement = statement.where(VisualAsset.prop_id == prop_id)
        if status is not None:
            statement = statement.where(VisualAsset.status == status)
        return list(
            self.session.scalars(
                statement.order_by(
                    VisualAsset.entity_type,
                    VisualAsset.character_id,
                    VisualAsset.scene_id,
                    VisualAsset.prop_id,
                    VisualAsset.role,
                    VisualAsset.version.desc(),
                )
            )
        )

    def get_asset(self, asset_id: int) -> VisualAsset | None:
        return self.session.scalar(
            select(VisualAsset)
            .where(VisualAsset.id == asset_id)
            .options(selectinload(VisualAsset.stored_object))
        )

    def next_asset_version(
        self,
        *,
        project_id: int,
        entity_type: VisualEntityType,
        character_id: int | None = None,
        scene_id: int | None = None,
        prop_id: int | None = None,
        role: VisualAssetRole,
    ) -> int:
        current = self.session.scalar(
            select(func.max(VisualAsset.version)).where(
                VisualAsset.project_id == project_id,
                VisualAsset.entity_type == entity_type,
                VisualAsset.character_id == character_id,
                VisualAsset.scene_id == scene_id,
                VisualAsset.prop_id == prop_id,
                VisualAsset.role == role,
            )
        )
        return int(current or 0) + 1

    def create_asset(
        self,
        *,
        project_id: int,
        entity_type: VisualEntityType,
        role: VisualAssetRole,
        source: VisualAssetSource,
        version: int,
        object_id: int,
        sha256: str,
        character_id: int | None = None,
        scene_id: int | None = None,
        prop_id: int | None = None,
        outfit_variant_id: int | None = None,
        mime_type: str | None = None,
        width: int | None = None,
        height: int | None = None,
        source_image_id: int | None = None,
        derived_from_asset_id: int | None = None,
        status: ApprovalStatus = ApprovalStatus.DRAFT,
        approved_at: datetime | None = None,
        commit: bool = True,
    ) -> VisualAsset:
        asset = VisualAsset(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
            role=role,
            object_id=object_id,
            mime_type=mime_type,
            sha256=sha256,
            width=width,
            height=height,
            version=version,
            status=status,
            source=source,
            source_image_id=source_image_id,
            derived_from_asset_id=derived_from_asset_id,
            approved_at=approved_at,
        )
        self.session.add(asset)
        if status == ApprovalStatus.APPROVED:
            self.session.flush()
            self.set_asset_approval_status(asset, status, commit=False)
        if commit:
            self.session.commit()
            return self.get_asset(asset.id)  # type: ignore[return-value]
        self.session.flush()
        return asset

    def set_approval_status(
        self,
        entity: OutfitVariant | ProjectScene | ProjectProp | VisualAsset,
        status: ApprovalStatus,
    ):
        if isinstance(entity, VisualAsset):
            return self.set_asset_approval_status(entity, status)
        entity.status = status
        entity.approved_at = utc_now() if status == ApprovalStatus.APPROVED else None
        self.session.commit()
        self.session.refresh(entity)
        return entity

    def set_asset_approval_status(
        self,
        asset: VisualAsset,
        status: ApprovalStatus,
        *,
        commit: bool = True,
    ) -> VisualAsset:
        """确认新图时同槽旧图在同一事务退回 DRAFT，保证每槽最多 1 张已确认原图。"""

        changed_ids = [asset.id]
        if status == ApprovalStatus.APPROVED:
            scope = self._reference_slot_scope(asset)
            changed_ids.extend(
                self.session.scalars(
                    update(VisualAsset)
                    .where(
                        VisualAsset.id != asset.id,
                        VisualAsset.status == ApprovalStatus.APPROVED,
                        *scope,
                    )
                    .values(status=ApprovalStatus.DRAFT, approved_at=None)
                    .returning(VisualAsset.id)
                )
            )
        previously_approved = asset.status == ApprovalStatus.APPROVED
        asset.status = status
        if status != ApprovalStatus.APPROVED:
            asset.approved_at = None
        elif not previously_approved or asset.approved_at is None:
            asset.approved_at = utc_now()
        self.session.flush()

        runs = self.session.scalars(
            select(ReferenceGenerationRun).where(
                ReferenceGenerationRun.id.in_(
                    select(ReferenceImage.run_id).where(
                        ReferenceImage.promoted_asset_id.in_(changed_ids)
                    )
                )
            )
        )
        for run in runs:
            run.review_status = (
                ApprovalStatus.APPROVED
                if any(
                    image.promoted_asset
                    and image.promoted_asset.status == ApprovalStatus.APPROVED
                    for image in run.images
                )
                else ApprovalStatus.DRAFT
            )
        if commit:
            self.session.commit()
            return self.get_asset(asset.id)  # type: ignore[return-value]
        return asset

    @staticmethod
    def _reference_slot_scope(asset: VisualAsset) -> list[Any]:
        scope: list[Any] = [
            VisualAsset.project_id == asset.project_id,
            VisualAsset.entity_type == asset.entity_type,
            VisualAsset.role == asset.role,
        ]
        if asset.entity_type == VisualEntityType.CHARACTER:
            scope.append(VisualAsset.character_id == asset.character_id)
            if asset.role != VisualAssetRole.IDENTITY_FACE:
                scope.append(VisualAsset.outfit_variant_id == asset.outfit_variant_id)
        elif asset.entity_type == VisualEntityType.SCENE:
            scope.append(VisualAsset.scene_id == asset.scene_id)
        else:
            scope.append(VisualAsset.prop_id == asset.prop_id)
        return scope

    def commit(self) -> None:
        self.session.commit()

    def rollback(self) -> None:
        self.session.rollback()
