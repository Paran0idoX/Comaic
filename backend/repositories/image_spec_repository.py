from copy import deepcopy
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.models.comic import (
    ComicPage,
    ImagePromptPreset,
    ImageSpec,
    ImageSpecCompilation,
    LLMConfig,
    OutfitVariant,
    PageShotPlan,
    ReferenceSubject,
    ScriptCharacter,
    ScriptGenerationTask,
    ScriptScene,
    ScriptSection,
    VisualAsset,
)
from backend.models.enums import (
    ApprovalStatus,
    CompilationStatus,
    ImagePromptPresetKind,
    ImagePromptType,
)


class ImageSpecRepository:
    """视觉状态与 ImageSpec 数据访问层；编译历史采用只追加方式保存。"""

    def __init__(self, session: Session):
        self.session = session

    def get_script_task(self, task_id: int) -> ScriptGenerationTask | None:
        return self.session.scalar(
            select(ScriptGenerationTask)
            .where(ScriptGenerationTask.id == task_id)
            .options(
                selectinload(ScriptGenerationTask.outline_version),
                selectinload(ScriptGenerationTask.sections),
                selectinload(ScriptGenerationTask.scenes).selectinload(
                    ScriptScene.selected_visual_version
                ),
            )
        )

    def list_task_pages(self, task_id: int) -> list[ComicPage]:
        statement = (
            select(ComicPage)
            .join(ScriptSection, ComicPage.section_id == ScriptSection.id)
            .where(ScriptSection.task_id == task_id)
            .options(
                selectinload(ComicPage.section),
                selectinload(ComicPage.script_scene).selectinload(
                    ScriptScene.selected_visual_version
                ),
                selectinload(ComicPage.visual_characters).selectinload(
                    ScriptCharacter.outline_character
                ),
                selectinload(ComicPage.visual_characters).selectinload(
                    ScriptCharacter.outfit_variant
                ),
            )
            .order_by(ComicPage.page_no)
        )
        return list(self.session.scalars(statement).unique())

    def list_task_scenes(self, task_id: int) -> list[ScriptScene]:
        return list(
            self.session.scalars(
                select(ScriptScene)
                .where(ScriptScene.task_id == task_id)
                .options(selectinload(ScriptScene.selected_visual_version))
                .order_by(ScriptScene.scene_key)
            )
        )

    def list_project_assets(
        self,
        project_id: int,
        *,
        approved_only: bool = True,
    ) -> list[VisualAsset]:
        statement = select(VisualAsset).where(VisualAsset.project_id == project_id).options(
            selectinload(VisualAsset.stored_object)
        )
        if approved_only:
            statement = statement.where(VisualAsset.status == ApprovalStatus.APPROVED)
        return list(self.session.scalars(statement.order_by(VisualAsset.id)))

    def list_project_reference_subjects(self, project_id: int) -> list[ReferenceSubject]:
        """只读项目场景/物品目录，供镜头规划限制可见物品 Key。"""
        statement = select(ReferenceSubject).where(ReferenceSubject.project_id == project_id)
        return list(self.session.scalars(statement.order_by(ReferenceSubject.entity_type, ReferenceSubject.key, ReferenceSubject.id)))

    def list_project_outfits(
        self,
        project_id: int,
        *,
        approved_only: bool = False,
    ) -> list[OutfitVariant]:
        statement = select(OutfitVariant).where(OutfitVariant.project_id == project_id)
        if approved_only:
            statement = statement.where(OutfitVariant.status == ApprovalStatus.APPROVED)
        return list(self.session.scalars(statement.order_by(OutfitVariant.id)))

    def get_prompt_preset(
        self,
        preset_id: int | None,
        expected_kind: ImagePromptPresetKind | None = None,
    ) -> ImagePromptPreset | None:
        if preset_id is None:
            return None
        preset = self.session.get(ImagePromptPreset, preset_id)
        if expected_kind is None:
            return preset
        if preset is None:
            raise ValueError(f"ImagePromptPreset not found: {preset_id}")
        if preset.kind != expected_kind:
            raise ValueError(
                f"ImagePromptPreset {preset_id} kind must be {expected_kind.value}."
            )
        return preset

    def list_prompt_presets(
        self,
        kind: ImagePromptPresetKind | None = None,
    ) -> list[ImagePromptPreset]:
        statement = select(ImagePromptPreset)
        if kind is not None:
            statement = statement.where(ImagePromptPreset.kind == kind)
        return list(
            self.session.scalars(
                statement.order_by(
                    ImagePromptPreset.kind,
                    ImagePromptPreset.is_default.desc(),
                    ImagePromptPreset.updated_at.desc(),
                )
            )
        )

    def create_prompt_preset(self, **values: Any) -> ImagePromptPreset:
        item = ImagePromptPreset(**values)
        if item.is_default:
            self._clear_default_prompt_presets(item.kind)
        self.session.add(item)
        self.session.commit()
        self.session.refresh(item)
        return item

    def update_prompt_preset(
        self,
        preset_id: int,
        **values: Any,
    ) -> ImagePromptPreset:
        item = self.session.get(ImagePromptPreset, preset_id)
        if item is None:
            raise ValueError(f"ImagePromptPreset not found: {preset_id}")
        if bool(values.get("is_default")):
            self._clear_default_prompt_presets(
                ImagePromptPresetKind(values.get("kind", item.kind)),
                except_preset_id=item.id,
            )
        for field_name, value in values.items():
            setattr(item, field_name, value)
        self.session.commit()
        self.session.refresh(item)
        return item

    def delete_prompt_preset(self, preset_id: int) -> None:
        item = self.session.get(ImagePromptPreset, preset_id)
        if item is None:
            raise ValueError(f"ImagePromptPreset not found: {preset_id}")
        self.session.delete(item)
        self.session.commit()

    def _clear_default_prompt_presets(
        self,
        kind: ImagePromptPresetKind,
        *,
        except_preset_id: int | None = None,
    ) -> None:
        for item in self.session.scalars(
            select(ImagePromptPreset).where(
                ImagePromptPreset.kind == kind,
                ImagePromptPreset.is_default.is_(True),
            )
        ):
            if item.id != except_preset_id:
                item.is_default = False

    def get_default_prompt_preset(
        self,
        kind: ImagePromptPresetKind,
    ) -> ImagePromptPreset | None:
        return self.session.scalar(
            select(ImagePromptPreset)
            .where(ImagePromptPreset.kind == kind, ImagePromptPreset.is_default.is_(True))
            .order_by(ImagePromptPreset.updated_at.desc())
            .limit(1)
        )

    def get_active_llm_config(self) -> LLMConfig | None:
        return self.session.scalar(
            select(LLMConfig)
            .where(LLMConfig.is_active.is_(True))
            .order_by(LLMConfig.updated_at.desc())
            .limit(1)
        )

    # Shot plans and specs ---------------------------------------------
    def add_shot_plan(
        self,
        *,
        page_id: int,
        context: dict[str, Any],
        context_hash: str,
        planner_preset_id: int | None,
        plan: dict[str, Any],
        plan_hash: str,
        planner_model: str | None,
        prompt_version: str,
        commit: bool = True,
    ) -> PageShotPlan:
        item = PageShotPlan(
            page_id=page_id,
            context=deepcopy(context),
            context_hash=context_hash,
            planner_preset_id=planner_preset_id,
            plan=deepcopy(plan),
            plan_hash=plan_hash,
            planner_model=planner_model,
            prompt_version=prompt_version,
        )
        self.session.add(item)
        if commit:
            self.session.commit()
            self.session.refresh(item)
        else:
            self.session.flush()
        return item

    def add_image_spec(
        self,
        *,
        page_id: int,
        shot_plan_id: int,
        context_hash: str,
        prompt_type: ImagePromptType,
        negative_prompt_preset_id: int | None,
        spec: dict[str, Any],
        positive_prompt: str,
        negative_prompt: str,
        required_capabilities: list[str],
        warnings: list[Any],
        source_hash: str,
        spec_hash: str,
        compiler_key: str,
        compiler_version: str,
        commit: bool = True,
    ) -> ImageSpec:
        item = ImageSpec(
            page_id=page_id,
            shot_plan_id=shot_plan_id,
            context_hash=context_hash,
            prompt_type=prompt_type,
            negative_prompt_preset_id=negative_prompt_preset_id,
            spec=deepcopy(spec),
            positive_prompt=positive_prompt,
            negative_prompt=negative_prompt,
            required_capabilities=deepcopy(required_capabilities),
            warnings=deepcopy(warnings),
            source_hash=source_hash,
            spec_hash=spec_hash,
            compiler_key=compiler_key,
            compiler_version=compiler_version,
        )
        self.session.add(item)
        if commit:
            self.session.commit()
            self.session.refresh(item)
        else:
            self.session.flush()
        return item

    def mark_pages_spec_ready(self, page_ids: list[int], *, commit: bool = True) -> None:
        """三种规格全部落库后再推进页面状态，避免半成品被生成链路读取。"""

        from backend.models.enums import ComicPageStatus

        for page_id in page_ids:
            page = self.session.get(ComicPage, page_id)
            if page is None:
                raise ValueError(f"ComicPage not found: {page_id}")
            page.status = ComicPageStatus.SPEC_READY
        if commit:
            self.session.commit()
        else:
            self.session.flush()

    def list_latest_specs(
        self,
        *,
        task_id: int,
        prompt_type: ImagePromptType | None = None,
    ) -> list[ImageSpec]:
        statement = (
            select(ImageSpec)
            .join(ComicPage, ImageSpec.page_id == ComicPage.id)
            .join(ScriptSection, ComicPage.section_id == ScriptSection.id)
            .where(ScriptSection.task_id == task_id)
            .options(selectinload(ImageSpec.shot_plan))
            .order_by(ImageSpec.page_id, ImageSpec.prompt_type, ImageSpec.id.desc())
        )
        if prompt_type is not None:
            statement = statement.where(ImageSpec.prompt_type == prompt_type)
        rows = list(self.session.scalars(statement))
        latest: dict[tuple[int, ImagePromptType], ImageSpec] = {}
        for item in rows:
            key = (item.page_id, item.prompt_type)
            latest.setdefault(key, item)
        return list(latest.values())

    # ImageSpec batch compilation ------------------------------------
    def get_image_spec_compilation(self, compilation_id: int) -> ImageSpecCompilation | None:
        return self.session.get(ImageSpecCompilation, compilation_id)

    def create_image_spec_compilation(
        self,
        *,
        task_id: int,
        source_hash: str,
        total_pages: int,
        total_specs: int,
        completed_pages: int = 0,
        completed_specs: int = 0,
        status: CompilationStatus = CompilationStatus.PENDING,
        commit: bool = True,
    ) -> ImageSpecCompilation:
        item = ImageSpecCompilation(
            script_task_id=task_id,
            source_hash=source_hash,
            status=status,
            total_pages=total_pages,
            completed_pages=completed_pages,
            total_specs=total_specs,
            completed_specs=completed_specs,
            failed_pages=[],
        )
        self.session.add(item)
        if commit:
            self.session.commit()
            self.session.refresh(item)
        else:
            self.session.flush()
        return item

    def list_shot_plans(
        self,
        *,
        page_id: int,
        context_hash: str,
    ) -> list[PageShotPlan]:
        """跨编译批次按本页输入 Hash 复用仍有效的镜头计划。"""

        return list(
            self.session.scalars(
                select(PageShotPlan)
                .where(
                    PageShotPlan.page_id == page_id,
                    PageShotPlan.context_hash == context_hash,
                )
                .order_by(PageShotPlan.id.desc())
            )
        )

    def update_image_spec_compilation_progress(
        self,
        item: ImageSpecCompilation,
        *,
        completed_pages: int,
        completed_specs: int,
        failed_pages: list[dict[str, Any]] | None = None,
        commit: bool = True,
    ) -> None:
        item.completed_pages = completed_pages
        item.completed_specs = completed_specs
        item.failed_pages = deepcopy(failed_pages) if failed_pages is not None else []
        if commit:
            self.session.commit()
        else:
            self.session.flush()

    def sync_image_spec_compilation_status(
        self,
        compilation_id: int,
        *,
        status: CompilationStatus,
        error_code: str | None = None,
        completed_pages: int | None = None,
        completed_specs: int | None = None,
        failed_pages: list[dict[str, Any]] | None = None,
        commit: bool = True,
    ) -> ImageSpecCompilation | None:
        """由后台 Job 生命周期钩子同步编译状态，仅写错误码不落库文案。"""

        item = self.session.get(ImageSpecCompilation, compilation_id)
        if item is None:
            return None
        item.status = status
        if completed_pages is not None:
            item.completed_pages = completed_pages
        if completed_specs is not None:
            item.completed_specs = completed_specs
        if failed_pages is not None:
            item.failed_pages = deepcopy(failed_pages)
        if status == CompilationStatus.SUCCEEDED:
            item.completed_pages = item.total_pages
            item.completed_specs = item.total_specs
            item.failed_pages = []
            item.error_code = None
            item.error_message = None
        elif status == CompilationStatus.RUNNING:
            item.error_code = None
            item.error_message = None
        else:
            item.error_code = error_code
            item.error_message = None
        if commit:
            self.session.commit()
            self.session.refresh(item)
        else:
            self.session.flush()
        return item

    def complete_image_spec_compilation(
        self,
        item: ImageSpecCompilation,
        *,
        commit: bool = True,
    ) -> None:
        item.status = CompilationStatus.SUCCEEDED
        item.completed_pages = item.total_pages
        item.completed_specs = item.total_specs
        item.failed_pages = []
        item.error_code = None
        item.error_message = None
        if commit:
            self.session.commit()
        else:
            self.session.flush()

    def fail_image_spec_compilation(
        self,
        item: ImageSpecCompilation,
        *,
        completed_pages: int,
        completed_specs: int,
        failed_pages: list[dict[str, Any]],
        error_code: str,
        error_message: str | None = None,
        commit: bool = True,
    ) -> None:
        item.status = CompilationStatus.FAILED
        item.completed_pages = completed_pages
        item.completed_specs = completed_specs
        item.failed_pages = deepcopy(failed_pages)
        item.error_code = error_code
        item.error_message = error_message
        if commit:
            self.session.commit()
        else:
            self.session.flush()

    def list_image_spec_compilations(self, task_id: int) -> list[ImageSpecCompilation]:
        return list(
            self.session.scalars(
                select(ImageSpecCompilation)
                .where(ImageSpecCompilation.script_task_id == task_id)
                .order_by(ImageSpecCompilation.id.desc())
            )
        )

    def get_image_spec(self, spec_id: int) -> ImageSpec | None:
        return self.session.scalar(
            select(ImageSpec)
            .where(ImageSpec.id == spec_id)
            .options(selectinload(ImageSpec.shot_plan))
        )

    def ensure_default_prompt_preset(
        self,
        *,
        kind: ImagePromptPresetKind,
        name: str,
        description: str,
        content: str,
        tag_content: str = "",
        natural_language_content: str = "",
    ) -> ImagePromptPreset:
        existing = self.get_default_prompt_preset(kind)
        if existing is not None:
            return existing
        item = ImagePromptPreset(
            name=name,
            description=description,
            kind=kind,
            content=content,
            tag_content=tag_content,
            natural_language_content=natural_language_content,
            is_default=True,
        )
        self.session.add(item)
        self.session.commit()
        self.session.refresh(item)
        return item

    def commit(self) -> None:
        self.session.commit()

    def rollback(self) -> None:
        self.session.rollback()
