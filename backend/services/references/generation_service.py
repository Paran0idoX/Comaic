"""统一参考图生成服务：合并人物、场景、物品的提示词预览、任务冻结、Renderer 执行与审批。"""

from __future__ import annotations

from copy import deepcopy
import asyncio
import hashlib
import secrets
import time
from typing import Any

from sqlalchemy.exc import IntegrityError, OperationalError

from backend.repositories.drawing_repository import DrawingRepository
from backend.services.drawing_service import apply_style, style_snapshot
from backend.config import get_settings
from backend.i18n.errors import AppError, app_error_from_exception
from backend.jobs.models import BackgroundJob
from backend.jobs.repository import JobRepository, active_job_error_params
from backend.models.comic import (
    ImageGenerationToolPreset,
    ProjectCharacter,
    ReferenceGenerationRun,
    ReferenceGenerationTask,
    ReferenceImage,
)
from backend.models.enums import (
    AIOutputLanguage,
    ApprovalStatus,
    EntityLifecycleStatus,
    GenerationRunStatus,
    GenerationTaskStatus,
    ImageGenerationProvider,
    JobKind,
    JobLane,
    JobTargetType,
    ReferenceImageTransport,
    ReferencePurpose,
    ReferenceSourceMode,
    ResolvedOutputLanguage,
    VisualAssetRole,
    VisualAssetSource,
    VisualEntityType,
    WorkflowCapability,
)
from backend.models.reference_selection import reference_selection_slots
from backend.models.time import utc_now
from backend.repositories.reference_generation_repository import (
    ReferenceGenerationRepository,
)
from backend.repositories.visual_settings_repository import VisualSettingsRepository
from backend.services.negative_prompt_resolver import resolve_unified_negative_prompt
from backend.services.reference_inputs import (
    _PRESET_FIELDS,
    frozen_preset,
    prepare_renderer_spec,
    validate_renderer_spec,
)
from backend.services.reference_render_size import reference_sizes
from backend.services.references.catalog import (
    DEFAULT_CHARACTER_ROLES,
    REFERENCE_CATALOG,
    selected_task_roles,
)
from backend.services.references.profiles import ReferencePromptCacheService
from backend.utils.output_language import (
    coerce_resolved_output_language,
    resolve_app_output_language,
)
from backend.services.renderer_backends import backend_for_preset
from backend.services.visual_settings_service import VisualSettingsService
from backend.services.workflow_compiler import parse_bindings, parse_capabilities
from backend.storage.base import ObjectStorageError, ObjectStore, object_url
from backend.storage.factory import get_object_store
from backend.storage.ingest import ImageIngestService, validate_image_bytes
from backend.tools.comfyui_client import ComfyUIClient


MAX_PROMPT_LENGTH = 30_000
REFERENCE_PROMPT_BATCH_CONCURRENCY = 5


class ReferenceGenerationService:
    """统一管理人物/场景/物品参考图生成，保持候选与视觉真值分离，审批后才写入 VisualAsset。"""

    def __init__(
        self,
        repository: ReferenceGenerationRepository,
        *,
        comfy_client: ComfyUIClient | None = None,
        store: ObjectStore | None = None,
        agent_factory=None,
    ) -> None:
        self.repository = repository
        self.comfy_client = comfy_client or ComfyUIClient(
            get_settings().comfyui_base_url
        )
        self.store = store or get_object_store()
        self.agent_factory = agent_factory

    # ------------------------------------------------------------------
    # Subject & prompt preview
    # ------------------------------------------------------------------

    async def preview_prompts(
        self,
        *,
        character_id: int,
        tool_preset_id: int,
        refresh_prompts: bool = False,
        output_language: AIOutputLanguage | ResolvedOutputLanguage | str | None = None,
        ui_locale: str | None = None,
    ) -> tuple[ImageGenerationToolPreset, dict[str, str]]:
        """人物默认双视图（脸部+全身）快捷预览入口。"""
        character = self._get_character(character_id)
        tool = self._get_tool(tool_preset_id)
        self._ensure_txt2img_tool(tool)
        resolved_language = resolve_app_output_language(
            self.repository.session,
            requested=output_language,
            ui_locale=ui_locale,
        )
        all_prompts, _ = await ReferencePromptCacheService(
            self.repository.session,
            agent_factory=self.agent_factory,
        ).prepare(
            project_id=character.project_id,
            entity_type=VisualEntityType.CHARACTER,
            character_id=character.id,
            prompt_type=tool.prompt_type,
            output_language=resolved_language,
            force=refresh_prompts,
        )
        return tool, {role.value: all_prompts[role.value] for role in DEFAULT_CHARACTER_ROLES}

    def resolve_reference_context(
        self,
        *,
        project_id,
        entity_type,
        character_id=None,
        scene_id=None,
        prop_id=None,
        outfit_variant_id=None,
        tool_preset_id,
        roles,
        source_mode=ReferenceSourceMode.AUTO,
        source_asset_ids=None,
        canvas_asset_id=None,
        sizes=None,
    ) -> dict[str, Any]:
        """同步校验对象、工具、用途、尺寸与输入素材并组装预览/建任务上下文。"""
        owner, _outfit, snapshot, key = self._owner(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
        )
        roles = self._roles(entity_type, roles)
        tool = self._get_tool(tool_preset_id)
        self._ensure_tool_configured(tool)
        sizes = reference_sizes(tool, roles, sizes)
        sources = self._source_assets(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            roles=roles,
            source_mode=source_mode,
            source_asset_ids=source_asset_ids or [],
        )
        capabilities = parse_capabilities(tool.capabilities)
        capacity = capabilities.reference_images.max_images
        if tool.provider == ImageGenerationProvider.COMFYUI:
            capacity = min(capacity, len(parse_bindings(tool.bindings).reference_slots))
        elif (
            tool.provider != ImageGenerationProvider.GEMINI_GENERATE_CONTENT
            and capabilities.reference_images.transport == ReferenceImageTransport.NONE
        ):
            capacity = 0
        warnings: list[str] = []
        supports_images = bool(
            {WorkflowCapability.REFERENCE_IMAGE, WorkflowCapability.IMG2IMG}.intersection(
                capabilities.features
            )
        )
        if source_mode == ReferenceSourceMode.AUTO and sources and (not supports_images or capacity == 0):
            # 默认身份图只是便捷输入；工具未配置有效图片入口时保留文字生成路径。
            sources = []
            warnings.append("reference.auto.text_only_tool")
        elif source_mode == ReferenceSourceMode.AUTO and sources and capacity > 0 and len(sources) > capacity:
            # 自动模式超出工具容量时保留优先序靠前的脸部主参考图，不因多角度辅助图触发超容报错。
            sources = sources[:capacity]
        elif source_mode == ReferenceSourceMode.AUTO and entity_type == VisualEntityType.CHARACTER and not sources:
            warnings.append("reference.auto.text_only_no_face")
        canvas = None
        if canvas_asset_id is not None:
            canvas = self.repository.get_visual_asset(canvas_asset_id)
            if (
                canvas is None
                or canvas.project_id != project_id
                or canvas.status != ApprovalStatus.APPROVED
            ):
                raise AppError("reference.sources_invalid", status_code=422)
        if entity_type == VisualEntityType.CHARACTER:
            identity_sources = [
                asset
                for asset in [*sources, *([canvas] if canvas else [])]
                if asset.entity_type == VisualEntityType.CHARACTER
                and asset.character_id == character_id
                and asset.role
                in {
                    VisualAssetRole.IDENTITY_FACE,
                    VisualAssetRole.IDENTITY_FULL_BODY,
                    VisualAssetRole.IDENTITY_SIDE,
                    VisualAssetRole.IDENTITY_BACK,
                }
            ]
            # 自动模式的脸图始终从文字生成；同一请求中的身体图才使用自动脸图。
            reference_roles = {
                role
                for role in roles
                if identity_sources
                and not (
                    source_mode == ReferenceSourceMode.AUTO
                    and role == VisualAssetRole.IDENTITY_FACE
                    and canvas is None
                )
            }
        else:
            reference_roles = set()
        return {
            "tool": tool,
            "owner": owner,
            "snapshot": snapshot,
            "key": key,
            "roles": roles,
            "sources": sources,
            "prompts": {},
            "canvas": canvas,
            "warnings": warnings,
            "sizes": sizes,
            "reference_roles": reference_roles,
        }

    @staticmethod
    def _serialize_preview_context(
        context: dict[str, Any],
        *,
        entity_type: VisualEntityType,
        character_id: int | None,
        scene_id: int | None,
        prop_id: int | None,
        outfit_variant_id: int | None,
        canvas_asset_id: int | None,
        all_prompts: dict[str, str],
        cache_warnings: list[str],
        output_language: ResolvedOutputLanguage,
    ) -> dict[str, Any]:
        """把上下文与缓存正向提示词组装为纯字典预览响应，避免 ORM 对象跨线程传递。"""
        selected_prompts = {
            role.value: all_prompts[role.value] for role in context["roles"]
        }
        return {
            "entity_type": entity_type.value,
            "character_id": character_id,
            "scene_id": scene_id,
            "prop_id": prop_id,
            "outfit_variant_id": outfit_variant_id,
            "subject_name": context["snapshot"]["name"],
            "tool_preset_id": context["tool"].id,
            "prompt_type": context["tool"].prompt_type.value,
            "output_language": output_language.value,
            "selected_roles": [role.value for role in context["roles"]],
            "source_asset_ids": [asset.id for asset in context["sources"]],
            "prompts": selected_prompts,
            "canvas_asset_id": canvas_asset_id,
            "warnings": [*context["warnings"], *cache_warnings],
            "sizes": deepcopy(context["sizes"]),
        }

    def plan_reference_prompt_preview(
        self,
        *,
        project_id,
        entity_type,
        character_id=None,
        scene_id=None,
        prop_id=None,
        outfit_variant_id=None,
        tool_preset_id,
        roles,
        source_mode=ReferenceSourceMode.AUTO,
        source_asset_ids=None,
        canvas_asset_id=None,
        sizes=None,
        refresh_prompts=False,
        output_language: AIOutputLanguage | ResolvedOutputLanguage | str | None = None,
        ui_locale: str | None = None,
    ) -> dict[str, Any]:
        """短会话阶段一：校验输入并检查正向提示词缓存；命中时直接返回，未命中返回不可变生成计划。"""
        resolved_language = resolve_app_output_language(
            self.repository.session,
            requested=output_language,
            ui_locale=ui_locale,
        )
        context = self.resolve_reference_context(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
            tool_preset_id=tool_preset_id,
            roles=roles,
            source_mode=source_mode,
            source_asset_ids=source_asset_ids,
            canvas_asset_id=canvas_asset_id,
            sizes=sizes,
        )
        cache_service = ReferencePromptCacheService(
            self.repository.session,
            agent_factory=self.agent_factory,
        )
        plan = cache_service.prepare_plan(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
            prompt_type=context["tool"].prompt_type,
            output_language=resolved_language,
            force=refresh_prompts,
        )
        if plan["hit"]:
            return {
                "done": True,
                "preview": self._serialize_preview_context(
                    context,
                    entity_type=entity_type,
                    character_id=character_id,
                    scene_id=scene_id,
                    prop_id=prop_id,
                    outfit_variant_id=outfit_variant_id,
                    canvas_asset_id=canvas_asset_id,
                    all_prompts=plan["prompts"],
                    cache_warnings=plan["warnings"],
                    output_language=resolved_language,
                ),
            }
        return {
            "done": False,
            "plan": plan,
        }

    def finalize_reference_prompt_preview(
        self,
        *,
        project_id,
        entity_type,
        character_id=None,
        scene_id=None,
        prop_id=None,
        outfit_variant_id=None,
        tool_preset_id,
        roles,
        source_mode=ReferenceSourceMode.AUTO,
        source_asset_ids=None,
        canvas_asset_id=None,
        sizes=None,
        plan,
        generated_prompts: dict[str, str],
        output_language=None,
        ui_locale=None,
    ) -> dict[str, Any]:
        """短会话阶段三：校验并落库新生成的各视角正向提示词，重新读取最新工具绑定后返回预览。"""
        del output_language, ui_locale
        resolved_language = coerce_resolved_output_language(plan.get("output_language"))
        cache_service = ReferencePromptCacheService(self.repository.session)
        all_prompts, cache_warnings = cache_service.commit_prepared(
            project_id=project_id,
            plan=plan,
            generated_prompts=generated_prompts,
        )
        context = self.resolve_reference_context(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
            tool_preset_id=tool_preset_id,
            roles=roles,
            source_mode=source_mode,
            source_asset_ids=source_asset_ids,
            canvas_asset_id=canvas_asset_id,
            sizes=sizes,
        )
        return self._serialize_preview_context(
            context,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
            canvas_asset_id=canvas_asset_id,
            all_prompts=all_prompts,
            cache_warnings=cache_warnings,
            output_language=resolved_language,
        )

    async def preview_reference_prompts(
        self,
        *,
        project_id,
        entity_type,
        character_id=None,
        scene_id=None,
        prop_id=None,
        outfit_variant_id=None,
        tool_preset_id,
        roles,
        source_mode=ReferenceSourceMode.AUTO,
        source_asset_ids=None,
        canvas_asset_id=None,
        sizes=None,
        refresh_prompts=False,
        output_language: AIOutputLanguage | ResolvedOutputLanguage | str | None = None,
        ui_locale: str | None = None,
        _compile=True,
    ):
        """通用参考图提示词预览：按主体/造型/格式/语言直出并缓存各视角正向 Prompt。"""
        resolved_language = resolve_app_output_language(
            self.repository.session,
            requested=output_language,
            ui_locale=ui_locale,
        )
        context = self.resolve_reference_context(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
            tool_preset_id=tool_preset_id,
            roles=roles,
            source_mode=source_mode,
            source_asset_ids=source_asset_ids,
            canvas_asset_id=canvas_asset_id,
            sizes=sizes,
        )
        if not _compile:
            return context
        cache_service = ReferencePromptCacheService(
            self.repository.session,
            agent_factory=self.agent_factory,
        )
        all_prompts, cache_warnings = await cache_service.prepare(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
            prompt_type=context["tool"].prompt_type,
            output_language=resolved_language,
            force=refresh_prompts,
        )
        # 模型调用释放事务后重新读取工具和绑定，避免使用生成期间改变的配置。
        refreshed = self.resolve_reference_context(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
            tool_preset_id=tool_preset_id,
            roles=roles,
            source_mode=source_mode,
            source_asset_ids=source_asset_ids,
            canvas_asset_id=canvas_asset_id,
            sizes=sizes,
        )
        refreshed["prompts"] = {
            role.value: all_prompts[role.value] for role in refreshed["roles"]
        }
        refreshed["output_language"] = resolved_language.value
        refreshed["warnings"].extend(cache_warnings)
        return refreshed

    def submit_reference_prompt_batch(
        self,
        *,
        project_id: int,
        items: list[dict[str, Any]],
        concurrency: int = REFERENCE_PROMPT_BATCH_CONCURRENCY,
        output_language: AIOutputLanguage | str | None = None,
        ui_locale: str | None = None,
    ) -> BackgroundJob:
        """同步校验项目与批次去重约束，在单事务内冻结每项输出语言并创建 llm 通道批量提示词准备 Job。"""
        if self.repository.get_project(project_id) is None:
            raise AppError(
                code="project.not_found",
                status_code=404,
                debug_message=f"ComicProject not found: {project_id}",
            )
        if not items or len(items) > 100:
            raise AppError("reference.batch_invalid", status_code=422)
        slots: set = set()
        frozen_items: list[dict[str, Any]] = []
        for item in items:
            selected = reference_selection_slots(**item)
            if slots.intersection(selected):
                raise AppError("reference.batch_duplicate", status_code=422)
            slots.update(selected)
            frozen_item = deepcopy(item)
            resolved_item_language = resolve_app_output_language(
                self.repository.session,
                requested=frozen_item.get("output_language") or output_language,
                ui_locale=ui_locale,
            )
            frozen_item["output_language"] = resolved_item_language.value
            frozen_items.append(frozen_item)
        bounded_concurrency = max(1, min(int(concurrency), REFERENCE_PROMPT_BATCH_CONCURRENCY))
        job_repo = JobRepository(self.repository.session)
        return job_repo.create_job(
            kind=JobKind.REFERENCE_PROMPT_BATCH,
            lane=JobLane.LLM,
            project_id=project_id,
            target_type=JobTargetType.COMIC_PROJECT.value,
            target_id=project_id,
            params={
                "project_id": project_id,
                "items": frozen_items,
                "concurrency": bounded_concurrency,
            },
            commit=True,
        )

    # ------------------------------------------------------------------
    # Task creation & query
    # ------------------------------------------------------------------

    def create_task(
        self,
        *,
        character_id: int,
        tool_preset_id: int,
        candidate_count: int,
        prompts: dict[str, str],
        negative_prompt: str | None = None,
        negative_prompt_preset_id: int | None = None,
    ) -> ReferenceGenerationTask:
        """人物双视图参考图快捷建任务入口。"""
        character = self._get_character(character_id)
        tool = self._get_tool(tool_preset_id)
        self._ensure_txt2img_tool(tool)
        if candidate_count < 1 or candidate_count > 4:
            raise AppError(
                "reference_generation.candidate_count_invalid",
                status_code=422,
                debug_message=f"candidate_count out of range: {candidate_count}",
            )
        normalized_prompts = self._validate_default_character_prompts(prompts)
        resolved_neg_preset_id, resolved_negative = resolve_unified_negative_prompt(
            self.repository.session,
            prompt_type=tool.prompt_type,
            negative_prompt=negative_prompt,
            negative_prompt_preset_id=negative_prompt_preset_id,
            tool=tool,
        )
        seeds = self._generate_unique_seeds(candidate_count)
        return self.repository.create_task(
            project_id=character.project_id,
            entity_type=VisualEntityType.CHARACTER,
            character_id=character.id,
            tool=tool,
            candidate_count=candidate_count,
            prompts=normalized_prompts,
            negative_prompt=resolved_negative,
            seeds=seeds,
            subject_snapshot={
                "name": character.name or character.character_key,
                "negative_prompt": resolved_negative,
                "negative_prompt_preset_id": resolved_neg_preset_id,
            },
        )

    def create_reference_tasks(
        self,
        *,
        project_id: int,
        items: list[dict],
    ) -> list[ReferenceGenerationTask]:
        """整批验证并冻结任务；失败全部回滚，提交后由后台队列串行执行。"""
        if not items or len(items) > 100:
            raise AppError("reference.batch_invalid", status_code=422)
        slots: set = set()
        for item in items:
            selected = reference_selection_slots(**item)
            if slots.intersection(selected):
                raise AppError("reference.batch_duplicate", status_code=422)
            slots.update(selected)
        try:
            tasks = [
                self.create_reference_task(project_id=project_id, commit=False, **item)
                for item in items
            ]
            self.repository.commit()
            return tasks
        except Exception:
            self.repository.rollback()
            raise

    def submit_reference_task(
        self,
        *,
        project_id: int,
        **payload,
    ) -> tuple[ReferenceGenerationTask, BackgroundJob]:
        """单事务完成校验、冻结快照、建参考图任务与建后台 Job。"""

        job_repo = JobRepository(self.repository.session)
        try:
            task = self.create_reference_task(
                project_id=project_id,
                commit=False,
                **payload,
            )
            job = job_repo.create_job(
                kind=JobKind.REFERENCE_GENERATION,
                lane=JobLane.RENDER,
                project_id=task.project_id,
                target_type=JobTargetType.REFERENCE_GENERATION_TASK.value,
                target_id=task.id,
                params={"task_id": task.id},
                commit=False,
            )
            task_id = task.id
            job_id = job.id
            self.repository.commit()
            return self.get_task(task_id), job_repo.get_job(job_id)  # type: ignore[return-value]
        except Exception:
            self.repository.rollback()
            raise

    def submit_reference_tasks(
        self,
        *,
        project_id: int,
        items: list[dict],
        output_language: AIOutputLanguage | str | None = None,
        negative_prompt: str | None = None,
        negative_prompt_preset_id: int | None = None,
        ui_locale: str | None = None,
    ) -> list[tuple[ReferenceGenerationTask, BackgroundJob]]:
        """单事务批量冻结参考图任务并逐一创建后台 Job，任一校验失败全部回滚。"""

        if not items or len(items) > 100:
            raise AppError("reference.batch_invalid", status_code=422)
        slots: set = set()
        for item in items:
            selected = reference_selection_slots(**item)
            if slots.intersection(selected):
                raise AppError("reference.batch_duplicate", status_code=422)
            slots.update(selected)
        job_repo = JobRepository(self.repository.session)
        try:
            pairs: list[tuple[int, int]] = []
            for item in items:
                item_payload = dict(item)
                if item_payload.get("output_language") is None and output_language is not None:
                    item_payload["output_language"] = output_language
                if item_payload.get("negative_prompt") is None and negative_prompt is not None:
                    item_payload["negative_prompt"] = negative_prompt
                if (
                    item_payload.get("negative_prompt_preset_id") is None
                    and negative_prompt_preset_id is not None
                ):
                    item_payload["negative_prompt_preset_id"] = negative_prompt_preset_id
                if ui_locale is not None:
                    item_payload.setdefault("ui_locale", ui_locale)
                task = self.create_reference_task(
                    project_id=project_id,
                    commit=False,
                    **item_payload,
                )
                job = job_repo.create_job(
                    kind=JobKind.REFERENCE_GENERATION,
                    lane=JobLane.RENDER,
                    project_id=task.project_id,
                    target_type=JobTargetType.REFERENCE_GENERATION_TASK.value,
                    target_id=task.id,
                    params={"task_id": task.id},
                    commit=False,
                )
                pairs.append((task.id, job.id))
            self.repository.commit()
            return [
                (self.get_task(task_id), job_repo.get_job(job_id))  # type: ignore[misc]
                for task_id, job_id in pairs
            ]
        except Exception:
            self.repository.rollback()
            raise

    def create_reference_task(
        self,
        *,
        project_id,
        candidate_count,
        prompts: dict[str, str],
        commit=True,
        refresh_prompts=False,
        output_language: AIOutputLanguage | ResolvedOutputLanguage | str | None = None,
        negative_prompt: str | None = None,
        negative_prompt_preset_id: int | None = None,
        ui_locale: str | None = None,
        **selection,
    ) -> ReferenceGenerationTask:
        """冻结已审阅的正向提示词、统一负向词、输出语言、参考输入与尺寸快照并创建参考图生成任务。"""
        del refresh_prompts
        resolved_language = resolve_app_output_language(
            self.repository.session,
            requested=output_language,
            ui_locale=ui_locale,
        )
        context = self.resolve_reference_context(
            project_id=project_id,
            **selection,
        )
        tool = context["tool"]
        resolved_neg_preset_id, resolved_negative = resolve_unified_negative_prompt(
            self.repository.session,
            prompt_type=tool.prompt_type,
            negative_prompt=negative_prompt,
            negative_prompt_preset_id=negative_prompt_preset_id,
            tool=tool,
        )
        version = DrawingRepository(self.repository.session).for_render(project_id=project_id)
        if version:
            context["snapshot"]["drawing"] = style_snapshot(version)
        context["snapshot"]["prompt_language"] = resolved_language.value
        context["snapshot"]["negative_prompt"] = resolved_negative
        context["snapshot"]["negative_prompt_preset_id"] = resolved_neg_preset_id
        roles = context["roles"]
        if not 1 <= candidate_count <= 4:
            raise AppError("reference_generation.candidate_count_invalid", status_code=422)
        if set(prompts) != {role.value for role in roles}:
            raise AppError("reference.prompts_invalid", status_code=422)
        normalized: dict[str, str] = {}
        for role in roles:
            positive = str(prompts[role.value] or "")
            if not positive.strip() or len(positive) > MAX_PROMPT_LENGTH:
                raise AppError("reference.prompts_invalid", status_code=422)
            normalized[role.value] = apply_style(
                positive.strip(), version.style_text if version else None,
            )
            if len(normalized[role.value]) > MAX_PROMPT_LENGTH:
                raise AppError("reference.prompts_invalid", status_code=422)
        capabilities = parse_capabilities(tool.capabilities)
        specs = {}
        actual_ids: list[int] = []
        for role in roles:
            sources = context["sources"]
            if selection.get("source_mode", ReferenceSourceMode.AUTO) == ReferenceSourceMode.AUTO:
                if role == VisualAssetRole.IDENTITY_FACE:
                    sources = []
                else:
                    # 自动模式不为目标视角自喂同视角旧图（如重生成侧面图只用正脸图，生成全身/背面时可共用正脸+侧脸）。
                    sources = [asset for asset in sources if asset.role != role]
            required_feature = (
                WorkflowCapability.REFERENCE_IMAGE
                if sources or context["canvas"]
                else WorkflowCapability.TXT2IMG
            )
            if required_feature not in capabilities.features and not (
                required_feature == WorkflowCapability.REFERENCE_IMAGE
                and WorkflowCapability.IMG2IMG in capabilities.features
            ):
                raise AppError(
                    "reference.tool_capability_missing",
                    status_code=409,
                    params={"tool_preset_id": tool.id},
                )
            items = [self._reference_item(asset, index) for index, asset in enumerate(sources, start=1)]
            spec = {
                "prompt_language": resolved_language.value,
                "prompt": {
                    "positive": normalized[role.value],
                    "negative": resolved_negative,
                },
                "render": dict(context["sizes"].get(role.value, {})),
                "subjects": [],
                "scene": {},
                "style": {},
                "reference_target": {
                    "category": selection["entity_type"].value,
                    "key": context["snapshot"].get("character_key") or context["key"],
                    "name": context["snapshot"]["name"],
                    "role": role.value,
                },
                "required_capabilities": [required_feature.value],
                "reference_plan": {
                    "schema_version": 1,
                    "items": items,
                    "omitted": [],
                    "warnings": context["warnings"],
                },
            }
            if context["canvas"] is not None:
                if not capabilities.reference_images.requires_canvas:
                    raise AppError(
                        "reference.input.configuration_invalid",
                        status_code=422,
                        params={"tool_preset_id": tool.id},
                    )
                spec["reference_canvas"] = self._reference_item(context["canvas"], 1)
            # 参考图任务显式选择的输入仍须完整冻结，不能悄悄省略人工选择的原图。
            spec = prepare_renderer_spec(spec, tool, strict_capacity=True, store=self.store)
            if role.value in context["sizes"] and tool.provider in {
                ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
                ImageGenerationProvider.GEMINI_GENERATE_CONTENT,
            }:
                size = context["sizes"][role.value]
                spec["renderer_config"]["size"] = f"{size['width']}x{size['height']}"
            validate_renderer_spec(spec, tool, 0, store=self.store)
            specs[role.value] = spec
            actual_ids.extend(
                item["asset_id"]
                for item in spec.get("reference_inputs", {}).get("items", [])
                if item.get("asset_id")
            )
        seeds = self._generate_unique_seeds(candidate_count)
        entity_type = selection["entity_type"]
        task = self.repository.create_task(
            project_id=project_id,
            entity_type=entity_type,
            character_id=selection.get("character_id"),
            scene_id=selection.get("scene_id"),
            prop_id=selection.get("prop_id"),
            outfit_variant_id=selection.get("outfit_variant_id"),
            tool=tool,
            candidate_count=candidate_count,
            prompts=normalized,
            negative_prompt=resolved_negative,
            seeds=seeds,
            roles=roles,
            source_asset_ids=list(dict.fromkeys(actual_ids)),
            subject_snapshot=context["snapshot"],
            specs=specs,
            commit=commit,
        )
        return self.get_task(task.id)

    def get_task(self, task_id: int) -> ReferenceGenerationTask:
        task = self.repository.get_task(task_id)
        if task is None:
            raise AppError(
                "reference_generation.task_not_found",
                status_code=404,
                debug_message=f"ReferenceGenerationTask not found: {task_id}",
            )
        return task

    def list_character_tasks(self, character_id: int) -> list[ReferenceGenerationTask]:
        self._get_character(character_id)
        return self.repository.list_character_tasks(character_id)

    def list_project_tasks(
        self,
        project_id: int,
        *,
        entity_type=None,
        character_id=None,
        scene_id=None,
        prop_id=None,
    ) -> list[ReferenceGenerationTask]:
        if self.repository.get_project(project_id) is None:
            raise AppError("reference.project_not_found", status_code=404)
        ids = self.repository.list_project_task_ids(
            project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
        )
        return [self.get_task(task_id) for task_id in ids]

    def list_project_characters(self, project_id: int) -> list[ProjectCharacter]:
        if self.repository.get_project(project_id) is None:
            raise AppError(
                "project.not_found",
                status_code=404,
                debug_message=f"ComicProject not found: {project_id}",
            )
        return self.repository.list_project_characters(project_id)

    # ------------------------------------------------------------------
    # Lifecycle & execution
    # ------------------------------------------------------------------

    def suspend_task(self, task_id: int) -> ReferenceGenerationTask:
        task = self.get_task(task_id)
        if task.status not in {
            GenerationTaskStatus.PENDING,
            GenerationTaskStatus.RUNNING,
        }:
            raise AppError(
                "reference_generation.task_state_invalid",
                status_code=409,
                debug_message=f"Cannot suspend task {task_id} from {task.status.value}",
            )
        return self.repository.update_task(
            task_id,
            status=GenerationTaskStatus.SUSPENDED,
            error_code=None,
            error_message=None,
            finished_at=utc_now(),
        )

    def prepare_continue(
        self,
        task_id: int,
        *,
        commit: bool = True,
    ) -> ReferenceGenerationTask:
        task = self.get_task(task_id)
        if task.status not in {
            GenerationTaskStatus.FAILED,
            GenerationTaskStatus.SUSPENDED,
        }:
            raise AppError(
                "reference_generation.task_state_invalid",
                status_code=409,
                debug_message=f"Cannot continue task {task_id} from {task.status.value}",
            )
        for run in task.runs:
            if self._primary_image(run) is not None:
                run.status = GenerationRunStatus.SUCCEEDED
                run.finished_at = utc_now()
            else:
                run.status = GenerationRunStatus.PENDING
                run.external_request_id = None
                run.error_code = None
                run.error_message = None
                run.finished_at = None
        task.status = GenerationTaskStatus.PENDING
        task.error_code = None
        task.error_message = None
        task.finished_at = None
        self._set_progress(task)
        if commit:
            self.repository.commit()
        else:
            self.repository.flush()
        return self.get_task(task_id)

    def submit_continue_task(
        self,
        task_id: int,
    ) -> tuple[ReferenceGenerationTask, BackgroundJob]:
        """单事务重置缺失运行并为同一参考图任务创建新的后台 Job；已有活跃 Job 时返回 409。"""

        job_repo = JobRepository(self.repository.session)
        for attempt in range(5):
            try:
                active_job = job_repo.get_active_job(
                    JobTargetType.REFERENCE_GENERATION_TASK.value,
                    task_id,
                )
                if active_job is not None:
                    raise AppError(
                        code="job.already_active",
                        status_code=409,
                        params=active_job_error_params(active_job),
                        debug_message=f"Active job already exists for reference_generation_task:{task_id}",
                    )
                existing = self.get_task(task_id)
                if existing.status not in {
                    GenerationTaskStatus.FAILED,
                    GenerationTaskStatus.SUSPENDED,
                }:
                    raise AppError(
                        "reference_generation.task_state_invalid",
                        status_code=409,
                        debug_message=f"Cannot continue task {task_id} from {existing.status.value}",
                    )
                project_id = existing.project_id
                # 释放只读快照后先以 INSERT background_job 抢占 active_key，
                # 避免并发 continue 触发 SQLite WAL 读转写锁冲突或误报 task_state_invalid。
                self.repository.rollback()
                job = job_repo.create_job(
                    kind=JobKind.REFERENCE_GENERATION,
                    lane=JobLane.RENDER,
                    project_id=project_id,
                    target_type=JobTargetType.REFERENCE_GENERATION_TASK.value,
                    target_id=task_id,
                    params={"task_id": task_id},
                    commit=False,
                )
                self.prepare_continue(task_id, commit=False)
                job_id = job.id
                self.repository.commit()
                return self.get_task(task_id), job_repo.get_job(job_id)  # type: ignore[return-value]
            except AppError:
                self.repository.rollback()
                raise
            except IntegrityError:
                self.repository.rollback()
                if attempt == 4:
                    raise
            except OperationalError:
                self.repository.rollback()
                if attempt == 4:
                    raise
                time.sleep(0.01 * (attempt + 1))
            except Exception:
                self.repository.rollback()
                raise
        raise RuntimeError(f"Failed to submit continue job for reference task {task_id}")

    @staticmethod
    def _detach_preset(preset: ImageGenerationToolPreset) -> ImageGenerationToolPreset:
        """构造脱离 SQLAlchemy 会话的工具快照，避免把 ORM 实例带出短会话。"""

        values = {key: deepcopy(getattr(preset, key, None)) for key in _PRESET_FIELDS}
        values["provider"] = ImageGenerationProvider(values["provider"])
        values["prompt_type"] = preset.prompt_type
        values["api_key"] = preset.api_key
        values["id"] = preset.id
        return ImageGenerationToolPreset(**values)

    def load_execution_plan(self, task_id: int) -> dict[str, Any]:
        """在短会话中读取冻结工具配置与待执行 run 列表，返回纯快照供后台 Job 编排。"""

        task = self.get_task(task_id)
        if task.status in {
            GenerationTaskStatus.SUCCEEDED,
            GenerationTaskStatus.SUSPENDED,
        }:
            return {
                "skip_status": task.status,
                "task_id": task.id,
                "detached_tool": None,
                "runs": [],
            }
        tool = self._get_tool(task.tool_preset_id)
        if task.runs:
            tool = frozen_preset(tool, task.runs[0].applied_spec or {})
        self._ensure_tool_configured(tool)
        detached_tool = self._detach_preset(tool)
        runs = [
            {
                "id": run.id,
                "candidate_index": run.candidate_index,
                "role": run.role.value,
                "seed": run.seed,
                "has_primary_image": self._primary_image(run) is not None,
            }
            for run in task.runs
        ]
        return {
            "skip_status": None,
            "task_id": task.id,
            "detached_tool": detached_tool,
            "comfy_client": self.comfy_client,
            "runs": runs,
        }

    def prepare_run_for_submission(
        self,
        task_id: int,
        run_id: int,
        detached_tool: ImageGenerationToolPreset,
    ) -> dict[str, Any] | None:
        """在提交外部生图请求前检查暂停与已有主图，冻结并保存 applied_spec。"""

        current_task = self.get_task(task_id)
        if current_task.status == GenerationTaskStatus.SUSPENDED:
            return None
        run = next(item for item in current_task.runs if item.id == run_id)
        if self._primary_image(run) is not None:
            return {"skip": True}
        run = self.repository.update_run(
            run.id,
            status=GenerationRunStatus.RUNNING,
            error_code=None,
            error_message=None,
            finished_at=None,
        )
        spec = deepcopy(run.applied_spec or {})
        # 先保存真实输入和工具参数，再进行外部提交；暂停继续复用此快照。
        spec = prepare_renderer_spec(spec, detached_tool, store=self.store)
        spec.setdefault("render", {})["seed"] = run.seed
        self.repository.update_run(run.id, applied_spec=deepcopy(spec))
        return {"skip": False, "seed": run.seed, "spec": spec}

    def record_run_submitted(self, run_id: int, submission: Any) -> None:
        """持久化外部提交结果并切回 RUNNING 等待产物。"""

        self.repository.update_run(
            run_id,
            status=GenerationRunStatus.QUEUED,
            external_request_id=submission.external_id,
            seed_applied=submission.seed_applied,
            workflow=(
                deepcopy(submission.workflow)
                if submission.workflow is not None
                else None
            ),
            workflow_hash=submission.workflow_hash,
            degradations=deepcopy(submission.degradations),
            applied_spec=deepcopy(submission.applied_spec),
        )
        self.repository.update_run(
            run_id,
            status=GenerationRunStatus.RUNNING,
        )

    def complete_run_artifacts(
        self,
        run_id: int,
        spec: dict[str, Any],
        artifacts: list[Any],
    ) -> None:
        """校验生成产物尺寸与格式、写入对象存储并标记单次 run 成功。"""

        if not artifacts:
            raise AppError(
                "reference_generation.no_image",
                status_code=502,
                debug_message=f"Renderer returned no reference image for run {run_id}",
            )
        run = self.repository.get_run(run_id)
        if run is None:
            raise ValueError(f"ReferenceGenerationRun not found: {run_id}")
        ingest_service = ImageIngestService(self.repository.session, self.store)
        for artifact_index, artifact in enumerate(artifacts, start=1):
            if any(image.artifact_index == artifact_index for image in run.images):
                continue
            try:
                _content_type, _ext, width, height, _sha = validate_image_bytes(
                    artifact.content
                )
            except AppError as exc:
                raise AppError(
                    "reference_generation.invalid_image",
                    status_code=502,
                    debug_message=(
                        exc.debug_message or "Renderer returned an invalid image."
                    ),
                ) from exc
            requested = spec.get("render", {})
            # Gemini 原生接口仅按 aspectRatio 控制比例，不保证返回精确像素宽高；其余后端仍严格校验。
            if (
                run.provider != ImageGenerationProvider.GEMINI_GENERATE_CONTENT
                and requested.get("width")
                and requested.get("height")
                and (width, height) != (requested["width"], requested["height"])
            ):
                raise AppError("reference.size_mismatch", status_code=502)
            ingested = ingest_service.ingest(artifact.content)
            self.repository.add_image(
                run_id=run.id,
                artifact_index=artifact_index,
                object_id=ingested.stored_object.id,
                mime_type=ingested.content_type,
                sha256=ingested.sha256,
                width=ingested.width,
                height=ingested.height,
            )
        self.repository.update_run(
            run.id,
            status=GenerationRunStatus.SUCCEEDED,
            finished_at=utc_now(),
        )

    def fail_run(self, run_id: int, exc: Exception) -> str:
        """记录单次候选图失败错误码并返回错误码。"""

        error = app_error_from_exception(exc)
        self.repository.update_run(
            run_id,
            status=GenerationRunStatus.FAILED,
            error_code=error.code,
            error_message=None,
            finished_at=utc_now(),
        )
        return error.code

    def sync_task_progress(self, task_id: int) -> dict[str, Any]:
        """重算并持久化任务进度快照，供 JobContext.progress() 推送事件。"""

        task = self.get_task(task_id)
        self._set_progress(task)
        self.repository.commit()
        failed = any(
            run.status != GenerationRunStatus.SUCCEEDED or self._primary_image(run) is None
            for run in task.runs
        )
        return {
            "task_id": task.id,
            "status": task.status.value,
            "progress": dict(task.progress or {}),
            "has_failures": failed,
        }

    def sync_task_status_from_job(
        self,
        task_id: int,
        *,
        status: GenerationTaskStatus,
        error_code: str | None = None,
        commit: bool = True,
    ) -> ReferenceGenerationTask | None:
        """由 JobHandler 生命周期钩子同步业务任务状态，仅落库错误码不落库文案。"""

        task = self.repository.get_task(task_id)
        if task is None:
            return None
        task.status = status
        if status == GenerationTaskStatus.RUNNING:
            task.error_code = None
            task.error_message = None
            task.finished_at = None
        else:
            task.error_code = error_code
            task.error_message = None
            task.finished_at = utc_now()
        self._set_progress(task)
        if commit:
            self.repository.commit()
        else:
            self.repository.flush()
        return task

    async def run_task(
        self,
        task_id: int,
        *,
        poll_interval_seconds: float = 2.0,
        wait_timeout_seconds: float = 600.0,
        cancel_token: asyncio.Event | None = None,
    ) -> ReferenceGenerationTask:
        """单会话直接执行入口（供同步单测复用）；生产流量经 ReferenceGenerationHandler 短会话编排。"""

        try:
            plan = self.load_execution_plan(task_id)
        except Exception as exc:
            error = app_error_from_exception(exc)
            return self.repository.update_task(
                task_id,
                status=GenerationTaskStatus.FAILED,
                error_code=error.code,
                error_message=None,
                finished_at=utc_now(),
            )
        if plan["skip_status"] is not None:
            return self.get_task(task_id)
        detached_tool = plan["detached_tool"]
        try:
            renderer = backend_for_preset(
                detached_tool,
                default_comfy_client=self.comfy_client,
                store=self.store,
            )
        except Exception as exc:
            error = app_error_from_exception(exc)
            return self.repository.update_task(
                task_id,
                status=GenerationTaskStatus.FAILED,
                error_code=error.code,
                error_message=None,
                finished_at=utc_now(),
            )
        self.repository.update_task(
            task_id,
            status=GenerationTaskStatus.RUNNING,
            error_code=None,
            error_message=None,
            finished_at=None,
        )
        try:
            for item in plan["runs"]:
                if cancel_token is not None and cancel_token.is_set():
                    return self.repository.update_task(
                        task_id,
                        status=GenerationTaskStatus.SUSPENDED,
                        error_code=None,
                        error_message=None,
                        finished_at=utc_now(),
                    )
                try:
                    prepared = self.prepare_run_for_submission(
                        task_id, item["id"], detached_tool
                    )
                    if prepared is None:
                        return self.get_task(task_id)
                    if prepared["skip"]:
                        continue
                    submission = await renderer.submit(
                        spec=prepared["spec"],
                        seed=prepared["seed"],
                    )
                    self.record_run_submitted(item["id"], submission)
                    artifacts = await renderer.wait(
                        submission,
                        poll_interval_seconds=poll_interval_seconds,
                        timeout_seconds=wait_timeout_seconds,
                    )
                    self.complete_run_artifacts(item["id"], prepared["spec"], artifacts)
                except Exception as exc:  # noqa: BLE001 - 单张失败后继续生成其余候选
                    self.fail_run(item["id"], exc)
                self.sync_task_progress(task_id)

            summary = self.sync_task_progress(task_id)
            failed = summary["has_failures"]
            return self.repository.update_task(
                task_id,
                status=(
                    GenerationTaskStatus.FAILED
                    if failed
                    else GenerationTaskStatus.SUCCEEDED
                ),
                error_code=("reference_generation.partial_failure" if failed else None),
                error_message=None,
                finished_at=utc_now(),
            )
        except Exception as exc:
            error = app_error_from_exception(exc)
            return self.repository.update_task(
                task_id,
                status=GenerationTaskStatus.FAILED,
                error_code=error.code,
                error_message=None,
                finished_at=utc_now(),
            )

    # ------------------------------------------------------------------
    # Approval & artifacts
    # ------------------------------------------------------------------

    def approve_candidate_set(
        self,
        *,
        task_id: int,
        candidate_index: int,
    ) -> ReferenceGenerationTask:
        task = self.get_task(task_id)
        selected = [run for run in task.runs if run.candidate_index == candidate_index]
        selected_by_role = {run.role: run for run in selected}
        expected_roles = selected_task_roles(task)
        if set(selected_by_role) != set(expected_roles):
            raise AppError(
                "reference_generation.candidate_incomplete",
                status_code=409,
                debug_message=f"Candidate set {candidate_index} is missing roles.",
            )
        primaries: dict[VisualAssetRole, ReferenceImage] = {}
        for role in expected_roles:
            run = selected_by_role[role]
            primary = self._primary_image(run)
            if run.status != GenerationRunStatus.SUCCEEDED or primary is None:
                raise AppError(
                    "reference_generation.candidate_incomplete",
                    status_code=409,
                    debug_message=(
                        f"Candidate set {candidate_index} role {role.value} is incomplete."
                    ),
                )
            if primary.stored_object is None or not self.store.exists(primary.stored_object.key):
                raise AppError(
                    "reference_generation.image_missing",
                    status_code=404,
                    debug_message=f"Reference image missing: {primary.id}",
                )
            primaries[role] = primary

        visual_service = VisualSettingsService(
            VisualSettingsRepository(self.repository.session),
            store=self.store,
        )
        try:
            for role, primary in primaries.items():
                if primary.promoted_asset_id is not None:
                    visual_service.set_asset_status(
                        asset_id=primary.promoted_asset_id,
                        status=ApprovalStatus.APPROVED,
                        commit=False,
                    )
                    continue
                asset = visual_service.create_asset_from_object(
                    project_id=task.project_id,
                    entity_type=task.entity_type,
                    character_id=task.character_id,
                    scene_id=task.scene_id,
                    prop_id=task.prop_id,
                    outfit_variant_id=task.outfit_variant_id,
                    role=role,
                    object_id=primary.object_id,
                    mime_type=primary.mime_type or primary.stored_object.content_type,
                    sha256=primary.sha256,
                    width=primary.width,
                    height=primary.height,
                    source=VisualAssetSource.GENERATED_IMAGE,
                    approve=True,
                    commit=False,
                )
                primary.promoted_asset_id = asset.id
            for run in task.runs:
                run.review_status = (
                    ApprovalStatus.APPROVED
                    if run.candidate_index == candidate_index
                    else ApprovalStatus.DRAFT
                )
            task.approved_candidate_index = candidate_index
            self.repository.commit()
        except Exception:
            self.repository.rollback()
            raise
        return self.get_task(task_id)

    def approve_image(self, image_id: int):
        image = self.repository.get_image(image_id)
        if image is None:
            raise AppError("reference_generation.image_not_found", status_code=404)
        run = image.run
        if run.status != GenerationRunStatus.SUCCEEDED:
            raise AppError("reference_generation.candidate_incomplete", status_code=409)
        task = run.task
        if image.stored_object is None:
            raise AppError("reference_generation.image_missing", status_code=404)
        try:
            content = self.store.read_bytes(image.stored_object.key)
        except (ObjectStorageError, OSError) as exc:
            raise AppError("reference_generation.image_missing", status_code=404) from exc
        if image.sha256 and hashlib.sha256(content).hexdigest() != image.sha256:
            params = (
                {"asset_id": image.promoted_asset_id}
                if image.promoted_asset_id is not None
                else {}
            )
            raise AppError("reference.input.file_changed", status_code=409, params=params)
        service = VisualSettingsService(
            VisualSettingsRepository(self.repository.session),
            store=self.store,
        )
        try:
            if image.promoted_asset_id is not None:
                # 旧图被新确认撤回后，再选它只恢复原素材，不重复转存原图或增加版本。
                return service.set_asset_status(
                    asset_id=image.promoted_asset_id,
                    status=ApprovalStatus.APPROVED,
                )
            asset = service.create_asset_from_object(
                project_id=task.project_id,
                entity_type=task.entity_type,
                character_id=task.character_id,
                scene_id=task.scene_id,
                prop_id=task.prop_id,
                outfit_variant_id=task.outfit_variant_id,
                role=run.role,
                object_id=image.object_id,
                mime_type=image.mime_type or image.stored_object.content_type,
                sha256=image.sha256,
                width=image.width,
                height=image.height,
                source=VisualAssetSource.GENERATED_IMAGE,
                approve=True,
                commit=False,
            )
            image.promoted_asset_id = asset.id
            run.review_status = ApprovalStatus.APPROVED
            self.repository.commit()
            return asset
        except Exception:
            self.repository.rollback()
            raise

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _owner(
        self,
        *,
        project_id,
        entity_type,
        character_id=None,
        scene_id=None,
        prop_id=None,
        outfit_variant_id=None,
    ):
        if self.repository.get_project(project_id) is None:
            raise AppError("reference.project_not_found", status_code=404)
        if entity_type not in REFERENCE_CATALOG:
            raise AppError("reference.subject_type_invalid", status_code=422)
        outfit = None
        if entity_type == VisualEntityType.CHARACTER:
            if character_id is None or scene_id is not None or prop_id is not None:
                raise AppError("reference.owner_invalid", status_code=422)
            character = self._get_character(character_id)
            if character.project_id != project_id:
                raise AppError("reference.owner_invalid", status_code=422)
            if outfit_variant_id is not None:
                outfit = self.repository.get_outfit_variant(outfit_variant_id)
                if (
                    outfit is None
                    or outfit.project_id != project_id
                    or outfit.character_id != character.id
                    or outfit.status in {ApprovalStatus.ARCHIVED, ApprovalStatus.DELETED}
                ):
                    raise AppError("reference.outfit_invalid", status_code=422)
            snapshot = {
                "name": character.name or character.character_key,
                "description": character.appearance,
                "character_key": character.character_key,
                "appearance": character.appearance,
                "hairstyle": character.default_hairstyle,
                "clothing": character.default_clothing,
                "accessories": character.default_accessories,
                "color_palette": character.default_color_palette,
            }
            return character, outfit, snapshot, character.character_key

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
            snapshot = {
                "name": scene.name or scene.scene_key,
                "description": "\n".join(
                    value
                    for value in (
                        scene.location_type,
                        scene.environment_details,
                        scene.color_palette,
                    )
                    if value
                ),
                "key": scene.scene_key,
            }
            return scene, None, snapshot, scene.scene_key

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
            snapshot = {
                "name": prop.name or prop.prop_key,
                "description": prop.description,
                "key": prop.prop_key,
            }
            return prop, None, snapshot, prop.prop_key

        raise AppError("reference.owner_invalid", status_code=422)

    @staticmethod
    def _roles(entity_type, roles):
        roles = tuple(roles)
        if not roles or len(set(roles)) != len(roles) or any(role not in REFERENCE_CATALOG[entity_type] for role in roles):
            raise AppError("reference.roles_invalid", status_code=422)
        return roles

    def _source_assets(
        self,
        *,
        project_id,
        entity_type,
        character_id,
        roles,
        source_mode,
        source_asset_ids,
    ):
        if source_mode == ReferenceSourceMode.NONE:
            return []
        if source_mode == ReferenceSourceMode.AUTO:
            if (
                entity_type != VisualEntityType.CHARACTER
                or character_id is None
                or not any(role != VisualAssetRole.IDENTITY_FACE for role in roles)
            ):
                return []
            face = self.repository.get_latest_approved_character_face_asset(
                project_id=project_id,
                character_id=character_id,
            )
            sources = [face] if face is not None else []
            # 若存在已确认的侧面身份图，生成全身或背面参考图时一并作为多角度辅助输入（不替代脸部主参考）。
            if any(
                role in {VisualAssetRole.IDENTITY_FULL_BODY, VisualAssetRole.IDENTITY_BACK}
                for role in roles
            ):
                side = self.repository.get_latest_approved_character_asset_by_role(
                    project_id=project_id,
                    character_id=character_id,
                    role=VisualAssetRole.IDENTITY_SIDE,
                )
                if side is not None and side.id not in {item.id for item in sources}:
                    sources.append(side)
            return sources
        if not source_asset_ids or len(set(source_asset_ids)) != len(source_asset_ids):
            raise AppError("reference.sources_invalid", status_code=422)
        result = []
        for asset_id in source_asset_ids:
            asset = self.repository.get_visual_asset(asset_id)
            if (
                asset is None
                or asset.project_id != project_id
                or asset.status != ApprovalStatus.APPROVED
            ):
                raise AppError("reference.sources_invalid", status_code=422)
            result.append(asset)
        return result

    def _reference_item(self, asset, order):
        category = asset.entity_type.value
        owner_id = asset.character_id or asset.scene_id or asset.prop_id
        name = ""
        key = str(owner_id or "")
        if asset.entity_type == VisualEntityType.CHARACTER and asset.character_id:
            owner = self.repository.get_character(asset.character_id)
            if owner is not None:
                name, key = owner.name, owner.character_key
        elif asset.entity_type == VisualEntityType.SCENE and asset.scene_id:
            owner = self.repository.get_scene(asset.scene_id)
            if owner is not None:
                name, key = owner.name, owner.scene_key
        elif asset.entity_type == VisualEntityType.PROP and asset.prop_id:
            owner = self.repository.get_prop(asset.prop_id)
            if owner is not None:
                name, key = owner.name, owner.prop_key
        purpose = {
            VisualEntityType.CHARACTER: (
                ReferencePurpose.IDENTITY
                if asset.role == VisualAssetRole.IDENTITY_FACE
                else ReferencePurpose.APPEARANCE
            ),
            VisualEntityType.SCENE: ReferencePurpose.SCENE,
            VisualEntityType.PROP: ReferencePurpose.PROP,
        }.get(asset.entity_type, ReferencePurpose.APPEARANCE)
        return {
            "id": asset.id,
            "asset_id": asset.id,
            "version": asset.version,
            "role": asset.role.value,
            "order": order,
            "object_id": asset.object_id,
            "object_key": asset.stored_object.key if asset.stored_object else None,
            "object_url": object_url(asset.object_id),
            "sha256": asset.sha256,
            "width": asset.width,
            "height": asset.height,
            "mime_type": asset.mime_type,
            "character_id": asset.character_id,
            "scene_id": asset.scene_id,
            "prop_id": asset.prop_id,
            "outfit_variant_id": asset.outfit_variant_id,
            "owner": {
                "category": category,
                "id": owner_id,
                "key": key,
                "name": name or key,
            },
            "purpose": purpose.value,
            "reason": "Preserve the approved reference subject",
            "priority": order,
            "is_primary": True,
            "is_required": True,
        }

    def _get_character(self, character_id: int) -> ProjectCharacter:
        character = self.repository.get_character(character_id)
        if character is None or character.status != EntityLifecycleStatus.ACTIVE:
            raise AppError(
                "reference_generation.character_not_found",
                status_code=404,
                debug_message=f"ProjectCharacter not found or archived: {character_id}",
            )
        return character

    def _get_tool(self, tool_id: int) -> ImageGenerationToolPreset:
        tool = self.repository.get_tool(tool_id)
        if tool is None:
            raise AppError(
                "reference_generation.tool_not_found",
                status_code=404,
                params={"tool_preset_id": tool_id},
                debug_message=f"ImageGenerationToolPreset not found: {tool_id}",
            )
        return tool

    @staticmethod
    def _ensure_tool_configured(tool: ImageGenerationToolPreset) -> None:
        """运行兼容图生图工具；新任务创建时另按实际输入检查能力。"""
        if tool.provider == ImageGenerationProvider.COMFYUI and not isinstance(tool.workflow, dict):
            raise AppError(
                "reference_generation.tool_invalid",
                status_code=409,
                params={"tool_preset_id": tool.id},
                debug_message=f"ComfyUI tool {tool.id} has no workflow JSON.",
            )
        if tool.provider in {
            ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
            ImageGenerationProvider.GEMINI_GENERATE_CONTENT,
        } and (
            not tool.api_base_url or not tool.model
        ):
            raise AppError(
                "reference_generation.tool_invalid",
                status_code=409,
                params={"tool_preset_id": tool.id},
                debug_message=f"External image API tool {tool.id} is incomplete.",
            )

    @classmethod
    def _ensure_txt2img_tool(cls, tool: ImageGenerationToolPreset) -> None:
        capabilities = parse_capabilities(tool.capabilities)
        if WorkflowCapability.TXT2IMG not in capabilities.features:
            raise AppError(
                "reference_generation.txt2img_required",
                status_code=409,
                params={"tool_preset_id": tool.id},
                debug_message=f"Tool {tool.id} does not declare txt2img.",
            )
        cls._ensure_tool_configured(tool)

    @staticmethod
    def _validate_default_character_prompts(
        prompts: dict[str, str],
    ) -> dict[str, str]:
        expected = {role.value for role in DEFAULT_CHARACTER_ROLES}
        if set(prompts) != expected:
            raise AppError(
                "reference_generation.prompts_invalid",
                status_code=422,
                debug_message=f"Prompt roles must be {sorted(expected)}.",
            )
        result: dict[str, str] = {}
        for role in expected:
            positive = str(prompts.get(role) or "")
            if not positive.strip() or len(positive) > MAX_PROMPT_LENGTH:
                raise AppError(
                    "reference_generation.prompts_invalid",
                    status_code=422,
                    debug_message=f"Invalid positive prompt for {role}.",
                )
            result[role] = positive.strip()
        return result

    @staticmethod
    def _generate_unique_seeds(count: int) -> list[int]:
        seeds: list[int] = []
        while len(seeds) < count:
            seed = secrets.randbelow(2_147_483_647)
            if seed not in seeds:
                seeds.append(seed)
        return seeds

    @staticmethod
    def _primary_image(run: ReferenceGenerationRun) -> ReferenceImage | None:
        return next((image for image in run.images if image.artifact_index == 1), None)

    @staticmethod
    def _set_progress(task: ReferenceGenerationTask) -> None:
        task.progress = {
            "completed": sum(
                run.status == GenerationRunStatus.SUCCEEDED and bool(run.images)
                for run in task.runs
            ),
            "failed": sum(run.status == GenerationRunStatus.FAILED for run in task.runs),
            "total": len(task.runs),
        }
