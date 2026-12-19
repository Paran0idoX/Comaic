"""参考图生成任务的数据访问层；不调用 Renderer 或业务 Service。"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.models.comic import (
    ComicProject,
    ImageGenerationToolPreset,
    OutfitVariant,
    ProjectCharacter,
    ProjectProp,
    ProjectScene,
    ReferenceGenerationRun,
    ReferenceGenerationTask,
    ReferenceImage,
    VisualAsset,
)
from backend.models.enums import (
    ApprovalStatus,
    EntityLifecycleStatus,
    GenerationRunStatus,
    GenerationTaskStatus,
    VisualAssetRole,
    VisualEntityType,
)
from backend.services.references.catalog import DEFAULT_CHARACTER_ROLES


REFERENCE_ROLES = DEFAULT_CHARACTER_ROLES


class ReferenceGenerationRepository:
    """保存参考图任务、逐视角运行记录及本地产物。"""

    def __init__(self, session: Session):
        self.session = session

    def get_project(self, project_id: int) -> ComicProject | None:
        return self.session.get(ComicProject, project_id)

    def get_character(self, character_id: int) -> ProjectCharacter | None:
        return self.session.get(ProjectCharacter, character_id)

    def list_project_characters(self, project_id: int) -> list[ProjectCharacter]:
        return list(
            self.session.scalars(
                select(ProjectCharacter)
                .where(
                    ProjectCharacter.project_id == project_id,
                    ProjectCharacter.status == EntityLifecycleStatus.ACTIVE,
                )
                .order_by(ProjectCharacter.character_key, ProjectCharacter.id)
            )
        )

    def get_scene(self, scene_id: int) -> ProjectScene | None:
        return self.session.get(ProjectScene, scene_id)

    def get_prop(self, prop_id: int) -> ProjectProp | None:
        return self.session.get(ProjectProp, prop_id)

    def get_outfit_variant(self, outfit_variant_id: int) -> OutfitVariant | None:
        return self.session.get(OutfitVariant, outfit_variant_id)

    def get_tool(self, tool_id: int) -> ImageGenerationToolPreset | None:
        return self.session.get(ImageGenerationToolPreset, tool_id)

    def create_task(
        self,
        *,
        project_id: int,
        tool: ImageGenerationToolPreset,
        candidate_count: int,
        prompts: dict[str, str],
        negative_prompt: str = "",
        seeds: list[int],
        entity_type: VisualEntityType = VisualEntityType.CHARACTER,
        character_id: int | None = None,
        scene_id: int | None = None,
        prop_id: int | None = None,
        outfit_variant_id: int | None = None,
        roles: tuple[VisualAssetRole, ...] | None = None,
        source_asset_ids: list[int] | None = None,
        subject_snapshot: dict | None = None,
        specs: dict[str, dict] | None = None,
        commit: bool = True,
    ) -> ReferenceGenerationTask:
        selected = roles or REFERENCE_ROLES
        task = ReferenceGenerationTask(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
            selected_roles=[role.value for role in selected],
            source_asset_ids=list(source_asset_ids or []),
            subject_snapshot=deepcopy(subject_snapshot or {}),
            tool_preset_id=tool.id,
            status=GenerationTaskStatus.PENDING,
            candidate_count=candidate_count,
            prompt_type=tool.prompt_type,
            prompt_snapshot=deepcopy(prompts),
            progress={
                "completed": 0,
                "failed": 0,
                "total": candidate_count * len(selected),
            },
        )
        self.session.add(task)
        self.session.flush()
        for candidate_index, seed in enumerate(seeds, start=1):
            for role in selected:
                positive_text = str(prompts[role.value])
                spec = {
                    "prompt": {
                        "positive": positive_text,
                        "negative": negative_prompt,
                    },
                    "render": {},
                    "subjects": [],
                    "scene": {},
                    "style": {},
                    "required_capabilities": ["txt2img"],
                }
                if specs is not None:
                    spec = deepcopy(specs[role.value])
                spec["render"]["seed"] = seed
                self.session.add(
                    ReferenceGenerationRun(
                        task_id=task.id,
                        candidate_index=candidate_index,
                        role=role,
                        seed=seed,
                        provider=tool.provider,
                        prompt_type=tool.prompt_type,
                        positive_prompt=spec["prompt"]["positive"],
                        negative_prompt=spec["prompt"]["negative"],
                        status=GenerationRunStatus.PENDING,
                        review_status=ApprovalStatus.DRAFT,
                        bindings=deepcopy(tool.bindings or {}),
                        degradations=[],
                        applied_spec=deepcopy(spec),
                    )
                )
        if commit:
            self.session.commit()
        else:
            self.session.flush()
        return self.get_task(task.id)  # type: ignore[return-value]

    def get_task(self, task_id: int) -> ReferenceGenerationTask | None:
        return self.session.scalar(
            select(ReferenceGenerationTask)
            .where(ReferenceGenerationTask.id == task_id)
            .options(
                selectinload(ReferenceGenerationTask.character),
                selectinload(ReferenceGenerationTask.scene),
                selectinload(ReferenceGenerationTask.prop),
                selectinload(ReferenceGenerationTask.outfit_variant),
                selectinload(ReferenceGenerationTask.tool_preset),
                selectinload(ReferenceGenerationTask.runs)
                .selectinload(ReferenceGenerationRun.images)
                .selectinload(ReferenceImage.stored_object),
            )
        )

    def list_character_tasks(self, character_id: int) -> list[ReferenceGenerationTask]:
        statement = (
            select(ReferenceGenerationTask)
            .where(ReferenceGenerationTask.character_id == character_id)
            .options(
                selectinload(ReferenceGenerationTask.character),
                selectinload(ReferenceGenerationTask.tool_preset),
                selectinload(ReferenceGenerationTask.runs)
                .selectinload(ReferenceGenerationRun.images)
                .selectinload(ReferenceImage.stored_object),
            )
            .order_by(
                ReferenceGenerationTask.created_at.desc(),
                ReferenceGenerationTask.id.desc(),
            )
        )
        return list(self.session.scalars(statement).unique())

    def update_task(
        self,
        task_id: int,
        *,
        commit: bool = True,
        **values: Any,
    ) -> ReferenceGenerationTask:
        task = self.session.get(ReferenceGenerationTask, task_id)
        if task is None:
            raise ValueError(f"ReferenceGenerationTask not found: {task_id}")
        for key, value in values.items():
            setattr(task, key, value)
        if commit:
            self.session.commit()
        else:
            self.session.flush()
        return self.get_task(task_id)  # type: ignore[return-value]

    def update_run(self, run_id: int, **values: Any) -> ReferenceGenerationRun:
        run = self.session.get(ReferenceGenerationRun, run_id)
        if run is None:
            raise ValueError(f"ReferenceGenerationRun not found: {run_id}")
        for key, value in values.items():
            setattr(run, key, value)
        self.session.commit()
        self.session.refresh(run)
        return run

    def get_run(self, run_id: int) -> ReferenceGenerationRun | None:
        return self.session.scalar(
            select(ReferenceGenerationRun)
            .where(ReferenceGenerationRun.id == run_id)
            .options(selectinload(ReferenceGenerationRun.images))
        )

    def add_image(
        self,
        *,
        run_id: int,
        artifact_index: int,
        object_id: int,
        mime_type: str | None,
        sha256: str,
        width: int | None,
        height: int | None,
    ) -> ReferenceImage:
        image = ReferenceImage(
            run_id=run_id,
            artifact_index=artifact_index,
            object_id=object_id,
            mime_type=mime_type,
            sha256=sha256,
            width=width,
            height=height,
        )
        self.session.add(image)
        self.session.commit()
        self.session.refresh(image)
        return image

    def get_image(self, image_id: int) -> ReferenceImage | None:
        return self.session.scalar(
            select(ReferenceImage)
            .where(ReferenceImage.id == image_id)
            .options(
                selectinload(ReferenceImage.stored_object),
                selectinload(ReferenceImage.run).selectinload(
                    ReferenceGenerationRun.task
                ),
            )
        )

    def get_visual_asset(self, asset_id: int) -> VisualAsset | None:
        return self.session.scalar(
            select(VisualAsset)
            .where(VisualAsset.id == asset_id)
            .options(selectinload(VisualAsset.stored_object))
        )

    def get_latest_approved_character_asset_by_role(
        self,
        *,
        project_id: int,
        character_id: int,
        role: VisualAssetRole,
    ) -> VisualAsset | None:
        return self.session.scalar(
            select(VisualAsset)
            .where(
                VisualAsset.project_id == project_id,
                VisualAsset.entity_type == VisualEntityType.CHARACTER,
                VisualAsset.character_id == character_id,
                VisualAsset.role == role,
                VisualAsset.status == ApprovalStatus.APPROVED,
            )
            .options(selectinload(VisualAsset.stored_object))
            .order_by(VisualAsset.version.desc(), VisualAsset.id.desc())
            .limit(1)
        )

    def get_latest_approved_character_face_asset(
        self, *, project_id: int, character_id: int
    ) -> VisualAsset | None:
        return self.get_latest_approved_character_asset_by_role(
            project_id=project_id,
            character_id=character_id,
            role=VisualAssetRole.IDENTITY_FACE,
        )

    def list_project_task_ids(
        self,
        project_id: int,
        *,
        entity_type: VisualEntityType | None = None,
        character_id: int | None = None,
        scene_id: int | None = None,
        prop_id: int | None = None,
        limit: int = 200,
    ) -> list[int]:
        query = select(ReferenceGenerationTask.id).where(
            ReferenceGenerationTask.project_id == project_id
        )
        if entity_type is not None:
            query = query.where(ReferenceGenerationTask.entity_type == entity_type)
        if character_id is not None:
            query = query.where(ReferenceGenerationTask.character_id == character_id)
        if scene_id is not None:
            query = query.where(ReferenceGenerationTask.scene_id == scene_id)
        if prop_id is not None:
            query = query.where(ReferenceGenerationTask.prop_id == prop_id)
        return list(
            self.session.scalars(
                query.order_by(ReferenceGenerationTask.id.desc()).limit(limit)
            )
        )

    def commit(self) -> None:
        self.session.commit()

    def flush(self) -> None:
        self.session.flush()

    def rollback(self) -> None:
        self.session.rollback()
