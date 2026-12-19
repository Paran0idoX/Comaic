"""ImageSpec 编译、单页规格人工微调与预设管理数据访问层。"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.models.comic import (
    ComicPage,
    ComicScript,
    ImagePromptPreset,
    ImageSpec,
    ImageSpecCompilation,
    LLMConfig,
    OutfitVariant,
    PageShotPlan,
    ProjectProp,
    ProjectScene,
    ScriptSection,
    ScriptSectionCharacter,
    VisualAsset,
)
from backend.models.enums import (
    ApprovalStatus,
    ComicPageStatus,
    CompilationStatus,
    ImagePromptPresetKind,
    ImagePromptType,
    ImageSpecSource,
)


class ImageSpecRepository:
    """视觉状态与 ImageSpec 数据访问层；支持追加编译历史与单页人工编辑。"""

    def __init__(self, session: Session):
        self.session = session

    def get_script(self, script_id: int) -> ComicScript | None:
        return self.session.scalar(
            select(ComicScript)
            .where(ComicScript.id == script_id)
            .options(
                selectinload(ComicScript.outline_version),
                selectinload(ComicScript.sections).selectinload(ScriptSection.scenes),
            )
        )

    def get_page(self, page_id: int) -> ComicPage | None:
        return self.session.scalar(
            select(ComicPage)
            .where(ComicPage.id == page_id)
            .options(
                selectinload(ComicPage.section),
                selectinload(ComicPage.planned_scene),
                selectinload(ComicPage.bound_scene),
                selectinload(ComicPage.visual_characters).selectinload(
                    ScriptSectionCharacter.character
                ),
                selectinload(ComicPage.visual_characters).selectinload(
                    ScriptSectionCharacter.outfit_variant
                ),
            )
        )

    def list_script_pages(self, script_id: int) -> list[ComicPage]:
        statement = (
            select(ComicPage)
            .where(ComicPage.script_id == script_id)
            .options(
                selectinload(ComicPage.section),
                selectinload(ComicPage.planned_scene),
                selectinload(ComicPage.bound_scene),
                selectinload(ComicPage.visual_characters).selectinload(
                    ScriptSectionCharacter.character
                ),
                selectinload(ComicPage.visual_characters).selectinload(
                    ScriptSectionCharacter.outfit_variant
                ),
            )
            .order_by(ComicPage.page_no)
        )
        return list(self.session.scalars(statement).unique())

    def list_project_scenes(self, project_id: int) -> list[ProjectScene]:
        return list(
            self.session.scalars(
                select(ProjectScene)
                .where(
                    ProjectScene.project_id == project_id,
                    ProjectScene.status != ApprovalStatus.DELETED,
                )
                .order_by(ProjectScene.scene_key, ProjectScene.id)
            )
        )

    def list_project_props(self, project_id: int) -> list[ProjectProp]:
        return list(
            self.session.scalars(
                select(ProjectProp)
                .where(
                    ProjectProp.project_id == project_id,
                    ProjectProp.status != ApprovalStatus.DELETED,
                )
                .order_by(ProjectProp.prop_key, ProjectProp.id)
            )
        )

    def list_project_assets(
        self,
        project_id: int,
        *,
        approved_only: bool = True,
    ) -> list[VisualAsset]:
        statement = (
            select(VisualAsset)
            .where(VisualAsset.project_id == project_id)
            .options(
                selectinload(VisualAsset.stored_object),
                selectinload(VisualAsset.character),
                selectinload(VisualAsset.scene),
                selectinload(VisualAsset.prop),
            )
        )
        if approved_only:
            statement = statement.where(VisualAsset.status == ApprovalStatus.APPROVED)
        return list(self.session.scalars(statement.order_by(VisualAsset.id)))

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
            .where(
                ImagePromptPreset.kind == kind,
                ImagePromptPreset.is_default.is_(True),
            )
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

    # ------------------------------------------------------------------
    # Shot plans & ImageSpecs
    # ------------------------------------------------------------------

    def add_shot_plan(
        self,
        *,
        page_id: int,
        prompt_type: ImagePromptType = ImagePromptType.NATURAL_LANGUAGE,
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
            prompt_type=prompt_type,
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
        spec: dict[str, Any],
        positive_prompt: str,
        required_capabilities: list[str],
        warnings: list[Any],
        source_hash: str,
        spec_hash: str,
        compiler_key: str,
        compiler_version: str,
        source: ImageSpecSource = ImageSpecSource.COMPILED,
        commit: bool = True,
    ) -> ImageSpec:
        item = ImageSpec(
            page_id=page_id,
            shot_plan_id=shot_plan_id,
            context_hash=context_hash,
            prompt_type=prompt_type,
            source=source,
            spec=deepcopy(spec),
            positive_prompt=positive_prompt,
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

    def mark_pages_spec_ready(
        self, page_ids: list[int], *, commit: bool = True
    ) -> None:
        for page_id in page_ids:
            page = self.session.get(ComicPage, page_id)
            if page is None:
                raise ValueError(f"ComicPage not found: {page_id}")
            if page.status in {ComicPageStatus.PLANNED, ComicPageStatus.SCRIPT_READY}:
                page.status = ComicPageStatus.SPEC_READY
        if commit:
            self.session.commit()
        else:
            self.session.flush()

    def list_latest_specs(
        self,
        *,
        script_id: int,
        prompt_type: ImagePromptType | None = None,
    ) -> list[ImageSpec]:
        statement = (
            select(ImageSpec)
            .join(ComicPage, ImageSpec.page_id == ComicPage.id)
            .where(ComicPage.script_id == script_id)
            .options(selectinload(ImageSpec.shot_plan))
            .order_by(ImageSpec.page_id, ImageSpec.prompt_type, ImageSpec.id.desc())
        )
        if prompt_type is not None:
            statement = statement.where(ImageSpec.prompt_type == prompt_type)
        rows = list(self.session.scalars(statement))
        latest: dict[tuple[int, ImagePromptType], ImageSpec] = {}
        for item in rows:
            latest.setdefault((item.page_id, item.prompt_type), item)
        return list(latest.values())

    def current_spec(self, page_id: int, prompt_type: ImagePromptType) -> ImageSpec | None:
        """串行化同页编译、改稿与重置，在持有页锁后确认被编辑的仍是当前稿。"""
        self.session.execute(select(ComicPage.id).where(ComicPage.id == page_id).with_for_update())
        return self.session.scalar(select(ImageSpec).where(
            ImageSpec.page_id == page_id, ImageSpec.prompt_type == prompt_type
        ).order_by(ImageSpec.id.desc()).limit(1))

    def record_page_results(self, compilation: ImageSpecCompilation, rows: dict) -> None:
        compilation.page_results = {**(compilation.page_results or {}), **rows}
        self.session.flush()

    def get_latest_compiled_spec(
        self,
        *,
        page_id: int,
        prompt_type: ImagePromptType,
    ) -> ImageSpec | None:
        """读取同页同类型最近一条自动编译规格，用于手工微调后一键恢复默认。"""

        return self.session.scalar(
            select(ImageSpec)
            .where(
                ImageSpec.page_id == page_id,
                ImageSpec.prompt_type == prompt_type,
                ImageSpec.source == ImageSpecSource.COMPILED,
            )
            .options(selectinload(ImageSpec.shot_plan))
            .order_by(ImageSpec.id.desc())
            .limit(1)
        )

    def get_image_spec(self, spec_id: int) -> ImageSpec | None:
        return self.session.scalar(
            select(ImageSpec)
            .where(ImageSpec.id == spec_id)
            .options(
                selectinload(ImageSpec.shot_plan),
                selectinload(ImageSpec.page).selectinload(ComicPage.bound_scene),
                selectinload(ImageSpec.page).selectinload(ComicPage.planned_scene),
            )
        )

    def get_asset(self, asset_id: int) -> VisualAsset | None:
        return self.session.scalar(
            select(VisualAsset)
            .where(VisualAsset.id == asset_id)
            .options(
                selectinload(VisualAsset.stored_object),
                selectinload(VisualAsset.character),
                selectinload(VisualAsset.scene),
                selectinload(VisualAsset.prop),
            )
        )

    # ------------------------------------------------------------------
    # ImageSpec batch compilation
    # ------------------------------------------------------------------

    def get_image_spec_compilation(
        self, compilation_id: int
    ) -> ImageSpecCompilation | None:
        return self.session.get(ImageSpecCompilation, compilation_id)

    def create_image_spec_compilation(
        self,
        *,
        script_id: int,
        prompt_type: ImagePromptType = ImagePromptType.NATURAL_LANGUAGE,
        source_hash: str,
        total_pages: int,
        total_specs: int,
        completed_pages: int = 0,
        completed_specs: int = 0,
        status: CompilationStatus = CompilationStatus.PENDING,
        commit: bool = True,
    ) -> ImageSpecCompilation:
        item = ImageSpecCompilation(
            script_id=script_id,
            prompt_type=prompt_type,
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
        prompt_type: ImagePromptType | None = None,
    ) -> list[PageShotPlan]:
        statement = select(PageShotPlan).where(
            PageShotPlan.page_id == page_id,
            PageShotPlan.context_hash == context_hash,
        )
        if prompt_type is not None:
            statement = statement.where(PageShotPlan.prompt_type == prompt_type)
        return list(
            self.session.scalars(statement.order_by(PageShotPlan.id.desc()))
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

    def list_image_spec_compilations(
        self, script_id: int
    ) -> list[ImageSpecCompilation]:
        return list(
            self.session.scalars(
                select(ImageSpecCompilation)
                .where(ImageSpecCompilation.script_id == script_id)
                .order_by(ImageSpecCompilation.id.desc())
            )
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
