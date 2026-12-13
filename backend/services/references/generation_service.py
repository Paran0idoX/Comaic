"""统一参考图生成服务：合并人物、场景、物品的提示词预览、任务冻结、Renderer 执行与审批。"""

from __future__ import annotations

from copy import deepcopy
import asyncio
import hashlib
import secrets
import time
from typing import Any

from sqlalchemy.exc import IntegrityError, OperationalError

from backend.config import get_settings
from backend.i18n.errors import AppError, app_error_from_exception
from backend.jobs.models import BackgroundJob
from backend.jobs.repository import JobRepository
from backend.models.comic import (
    ImageGenerationToolPreset,
    OutlineCharacter,
    ReferenceGenerationRun,
    ReferenceGenerationTask,
    ReferenceImage,
)
from backend.models.enums import (
    AIOutputLanguage,
    ApprovalStatus,
    GenerationRunStatus,
    GenerationTaskStatus,
    ImageGenerationProvider,
    JobKind,
    JobLane,
    JobTargetType,
    ReferenceImageTransport,
    ReferenceProfileKind,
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
from backend.services.references.profiles import ReferenceVisualProfileService
from backend.utils.output_language import (
    coerce_resolved_output_language,
    resolve_app_output_language,
)
from backend.services.references.prompt_compiler import ReferencePromptCompiler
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
        prompt_compiler: ReferencePromptCompiler | None = None,
    ) -> None:
        self.repository = repository
        self.comfy_client = comfy_client or ComfyUIClient(
            get_settings().comfyui_base_url
        )
        self.store = store or get_object_store()
        self.prompt_compiler = prompt_compiler or ReferencePromptCompiler()
        self.preview_visual_profiles: list[dict] = []

    # ------------------------------------------------------------------
    # Subject & prompt preview
    # ------------------------------------------------------------------

    async def preview_prompts(
        self,
        *,
        character_id: int,
        tool_preset_id: int,
        refresh_visual_profiles: bool = False,
    ) -> tuple[ImageGenerationToolPreset, dict[str, dict[str, str]]]:
        """人物默认双视图（脸部+全身）快捷预览入口。"""
        character = self._get_character(character_id)
        tool = self._get_tool(tool_preset_id)
        self._ensure_txt2img_tool(tool)
        self.preview_visual_profiles, _ = await ReferenceVisualProfileService(
            self.repository.session
        ).prepare(
            character.outline_version.project_id,
            [(ReferenceProfileKind.CHARACTER, character.id)],
            force=refresh_visual_profiles,
        )
        return tool, self.prompt_compiler.compile(
            profiles=self.preview_visual_profiles,
            prompt_type=tool.prompt_type,
        )

    def resolve_reference_context(
        self,
        *,
        project_id,
        entity_type,
        entity_id=None,
        reference_subject_id=None,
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
            entity_id=entity_id,
            reference_subject_id=reference_subject_id,
            outfit_variant_id=outfit_variant_id,
        )
        roles = self._roles(entity_type, roles)
        tool = self._get_tool(tool_preset_id)
        self._ensure_tool_configured(tool)
        sizes = reference_sizes(tool, roles, sizes)
        sources = self._source_assets(
            project_id=project_id,
            entity_type=entity_type,
            entity_id=entity_id,
            roles=roles,
            source_mode=source_mode,
            source_asset_ids=source_asset_ids or [],
        )
        capabilities = parse_capabilities(tool.capabilities)
        capacity = capabilities.reference_images.max_images
        if tool.provider == ImageGenerationProvider.COMFYUI:
            capacity = min(capacity, len(parse_bindings(tool.bindings).reference_slots))
        elif capabilities.reference_images.transport == ReferenceImageTransport.NONE:
            capacity = 0
        warnings: list[str] = []
        supports_images = bool(
            {WorkflowCapability.REFERENCE_IMAGE, WorkflowCapability.IMG2IMG}.intersection(
                capabilities.features
            )
        )
        if source_mode == ReferenceSourceMode.AUTO and sources and (not supports_images or capacity == 0):
            # 默认脸图只是便捷输入；工具未配置有效图片入口时保留文字生成路径。
            sources = []
            warnings.append("reference.auto.text_only_tool")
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
                and asset.entity_id == entity_id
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
            "visual_profiles": [],
            "reference_roles": reference_roles,
        }

    def _serialize_preview_context(
        self,
        context: dict[str, Any],
        *,
        entity_type: VisualEntityType,
        entity_id: int | None,
        reference_subject_id: int | None,
        outfit_variant_id: int | None,
        canvas_asset_id: int | None,
        profiles: list[dict[str, Any]],
        profile_warnings: list[str],
        output_language: ResolvedOutputLanguage,
    ) -> dict[str, Any]:
        """把上下文与视觉摘要编译为纯字典预览响应，避免 ORM 对象跨线程传递。"""
        compiled_prompts = self.prompt_compiler.compile(
            profiles=profiles,
            prompt_type=context["tool"].prompt_type,
            roles=context["roles"],
            identity_from_reference_roles=context["reference_roles"],
            output_language=output_language,
        )
        return {
            "entity_type": entity_type.value,
            "entity_id": entity_id,
            "reference_subject_id": reference_subject_id,
            "outfit_variant_id": outfit_variant_id,
            "subject_name": context["snapshot"]["name"],
            "tool_preset_id": context["tool"].id,
            "prompt_type": context["tool"].prompt_type.value,
            "output_language": output_language.value,
            "selected_roles": [role.value for role in context["roles"]],
            "source_asset_ids": [asset.id for asset in context["sources"]],
            "prompts": compiled_prompts,
            "canvas_asset_id": canvas_asset_id,
            "warnings": [*context["warnings"], *profile_warnings],
            "sizes": deepcopy(context["sizes"]),
            "visual_profiles": deepcopy(profiles),
        }

    def plan_reference_prompt_preview(
        self,
        *,
        project_id,
        entity_type,
        entity_id=None,
        reference_subject_id=None,
        outfit_variant_id=None,
        tool_preset_id,
        roles,
        source_mode=ReferenceSourceMode.AUTO,
        source_asset_ids=None,
        canvas_asset_id=None,
        sizes=None,
        refresh_visual_profiles=False,
        output_language: AIOutputLanguage | ResolvedOutputLanguage | str | None = None,
        ui_locale: str | None = None,
    ) -> dict[str, Any]:
        """短会话阶段一：校验输入并检查视觉摘要缓存；全部命中时直接编译返回，否则返回不可变提炼计划。"""
        resolved_language = resolve_app_output_language(
            self.repository.session,
            requested=output_language,
            ui_locale=ui_locale,
        )
        context = self.resolve_reference_context(
            project_id=project_id,
            entity_type=entity_type,
            entity_id=entity_id,
            reference_subject_id=reference_subject_id,
            outfit_variant_id=outfit_variant_id,
            tool_preset_id=tool_preset_id,
            roles=roles,
            source_mode=source_mode,
            source_asset_ids=source_asset_ids,
            canvas_asset_id=canvas_asset_id,
            sizes=sizes,
        )
        profile_service = ReferenceVisualProfileService(self.repository.session)
        identities = profile_service.identities(
            entity_type=entity_type,
            entity_id=entity_id,
            reference_subject_id=reference_subject_id,
            outfit_variant_id=outfit_variant_id,
        )
        plan = profile_service.prepare_plan(
            project_id,
            identities,
            force=refresh_visual_profiles,
            output_language=resolved_language,
        )
        if not plan["missing"]:
            return {
                "done": True,
                "preview": self._serialize_preview_context(
                    context,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    reference_subject_id=reference_subject_id,
                    outfit_variant_id=outfit_variant_id,
                    canvas_asset_id=canvas_asset_id,
                    profiles=plan["cached"],
                    profile_warnings=plan["warnings"],
                    output_language=resolved_language,
                ),
            }
        return {
            "done": False,
            "identities": identities,
            "plan": plan,
        }

    def finalize_reference_prompt_preview(
        self,
        *,
        project_id,
        entity_type,
        entity_id=None,
        reference_subject_id=None,
        outfit_variant_id=None,
        tool_preset_id,
        roles,
        source_mode=ReferenceSourceMode.AUTO,
        source_asset_ids=None,
        canvas_asset_id=None,
        sizes=None,
        identities,
        plan,
        extraction,
        output_language=None,
        ui_locale=None,
    ) -> dict[str, Any]:
        """短会话阶段三：校验并落库新提炼的视觉摘要，重新读取最新工具绑定后编译返回纯字典预览。"""
        del output_language, ui_locale
        resolved_language = coerce_resolved_output_language(
            plan.get("output_language"),
            default=ResolvedOutputLanguage.ENGLISH,
        )
        profile_service = ReferenceVisualProfileService(self.repository.session)
        profiles, profile_warnings = profile_service.commit_prepared(
            project_id,
            identities,
            plan,
            extraction,
        )
        context = self.resolve_reference_context(
            project_id=project_id,
            entity_type=entity_type,
            entity_id=entity_id,
            reference_subject_id=reference_subject_id,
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
            entity_id=entity_id,
            reference_subject_id=reference_subject_id,
            outfit_variant_id=outfit_variant_id,
            canvas_asset_id=canvas_asset_id,
            profiles=profiles,
            profile_warnings=profile_warnings,
            output_language=resolved_language,
        )

    async def preview_reference_prompts(
        self,
        *,
        project_id,
        entity_type,
        entity_id=None,
        reference_subject_id=None,
        outfit_variant_id=None,
        tool_preset_id,
        roles,
        source_mode=ReferenceSourceMode.AUTO,
        source_asset_ids=None,
        canvas_asset_id=None,
        sizes=None,
        refresh_visual_profiles=False,
        output_language: AIOutputLanguage | ResolvedOutputLanguage | str | None = None,
        ui_locale: str | None = None,
        _compile=True,
    ):
        """通用参考图提示词预览：支持人物、服装、场景与物品，并缓存目标语言视觉摘要。"""
        resolved_language = resolve_app_output_language(
            self.repository.session,
            requested=output_language,
            ui_locale=ui_locale,
        )
        context = self.resolve_reference_context(
            project_id=project_id,
            entity_type=entity_type,
            entity_id=entity_id,
            reference_subject_id=reference_subject_id,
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
        profile_service = ReferenceVisualProfileService(self.repository.session)
        identities = profile_service.identities(
            entity_type=entity_type,
            entity_id=entity_id,
            reference_subject_id=reference_subject_id,
            outfit_variant_id=outfit_variant_id,
        )
        profiles, profile_warnings = await profile_service.prepare(
            project_id,
            identities,
            force=refresh_visual_profiles,
            output_language=resolved_language,
        )
        # 模型调用释放事务后重新读取工具和绑定，避免使用提炼期间改变的配置。
        refreshed = self.resolve_reference_context(
            project_id=project_id,
            entity_type=entity_type,
            entity_id=entity_id,
            reference_subject_id=reference_subject_id,
            outfit_variant_id=outfit_variant_id,
            tool_preset_id=tool_preset_id,
            roles=roles,
            source_mode=source_mode,
            source_asset_ids=source_asset_ids,
            canvas_asset_id=canvas_asset_id,
            sizes=sizes,
        )
        refreshed["prompts"] = self.prompt_compiler.compile(
            profiles=profiles,
            prompt_type=refreshed["tool"].prompt_type,
            roles=refreshed["roles"],
            identity_from_reference_roles=refreshed["reference_roles"],
            output_language=resolved_language,
        )
        refreshed["output_language"] = resolved_language.value
        refreshed["visual_profiles"] = profiles
        refreshed["warnings"].extend(profile_warnings)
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
        prompts: dict[str, dict[str, str]],
        visual_profile_refs=None,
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
        profiles = ReferenceVisualProfileService(self.repository.session).check_refs(
            character.outline_version.project_id,
            [(ReferenceProfileKind.CHARACTER, character.id)],
            visual_profile_refs,
        )
        seeds = self._generate_unique_seeds(candidate_count)
        return self.repository.create_task(
            project_id=character.outline_version.project_id,
            character_id=character.id,
            tool=tool,
            candidate_count=candidate_count,
            prompts=normalized_prompts,
            seeds=seeds,
            subject_snapshot={"visual_profiles": profiles},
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
        prompts,
        commit=True,
        visual_profile_refs=None,
        refresh_visual_profiles=False,
        output_language: AIOutputLanguage | ResolvedOutputLanguage | str | None = None,
        ui_locale: str | None = None,
        **selection,
    ) -> ReferenceGenerationTask:
        """冻结已审阅的提示词、输出语言、参考输入与尺寸快照并创建参考图生成任务。"""
        del refresh_visual_profiles
        explicit_language = (
            resolve_app_output_language(
                self.repository.session,
                requested=output_language,
                ui_locale=ui_locale,
            )
            if (output_language is not None or ui_locale is not None)
            else None
        )
        context = self.resolve_reference_context(
            project_id=project_id,
            **selection,
        )
        profile_service = ReferenceVisualProfileService(self.repository.session)
        checked_profiles = profile_service.check_refs(
            project_id,
            profile_service.identities(**selection),
            visual_profile_refs,
            output_language=explicit_language,
        )
        resolved_language = explicit_language or (
            coerce_resolved_output_language(
                checked_profiles[0].get("output_language"),
                default=ResolvedOutputLanguage.ENGLISH,
            )
            if checked_profiles
            else resolve_app_output_language(self.repository.session)
        )
        context["snapshot"]["visual_profiles"] = checked_profiles
        context["snapshot"]["prompt_language"] = resolved_language.value
        roles = context["roles"]
        if not 1 <= candidate_count <= 4:
            raise AppError("reference_generation.candidate_count_invalid", status_code=422)
        if set(prompts) != {role.value for role in roles}:
            raise AppError("reference.prompts_invalid", status_code=422)
        normalized = {}
        for role in roles:
            pair = prompts[role.value]
            positive, negative = str(pair.get("positive") or ""), str(pair.get("negative") or "")
            if not positive.strip() or len(positive) > MAX_PROMPT_LENGTH or len(negative) > MAX_PROMPT_LENGTH:
                raise AppError("reference.prompts_invalid", status_code=422)
            normalized[role.value] = {"positive": positive, "negative": negative}
        tool = context["tool"]
        capabilities = parse_capabilities(tool.capabilities)
        specs = {}
        actual_ids: list[int] = []
        for role in roles:
            sources = context["sources"]
            if selection.get("source_mode", ReferenceSourceMode.AUTO) == ReferenceSourceMode.AUTO and role == VisualAssetRole.IDENTITY_FACE:
                sources = []
            required_feature = (
                WorkflowCapability.REFERENCE_IMAGE
                if sources or context["canvas"]
                else WorkflowCapability.TXT2IMG
            )
            if required_feature not in capabilities.features and not (
                required_feature == WorkflowCapability.REFERENCE_IMAGE
                and WorkflowCapability.IMG2IMG in capabilities.features
            ):
                raise AppError("reference.tool_capability_missing", status_code=409)
            items = [self._reference_item(asset, index) for index, asset in enumerate(sources, start=1)]
            spec = {
                "prompt_language": resolved_language.value,
                "prompt": normalized[role.value],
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
                    raise AppError("reference.input.configuration_invalid", status_code=422)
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
            character_id=selection.get("entity_id") if entity_type == VisualEntityType.CHARACTER else None,
            entity_type=entity_type,
            entity_id=selection.get("entity_id"),
            entity_key=context["key"],
            reference_subject_id=selection.get("reference_subject_id"),
            outfit_variant_id=selection.get("outfit_variant_id"),
            tool=tool,
            candidate_count=candidate_count,
            prompts=normalized,
            seeds=seeds,
            roles=roles,
            source_asset_ids=list(dict.fromkeys(actual_ids)),
            subject_snapshot=context["snapshot"],
            specs=specs,
            commit=False,
        )
        # flush 已取得写事务；再次核对修订，防止冻结输入期间的来源更新混入任务。
        try:
            profile_service.check_refs(
                project_id,
                profile_service.identities(**selection),
                visual_profile_refs,
                output_language=explicit_language,
            )
            if commit:
                self.repository.commit()
        except Exception:
            self.repository.rollback()
            raise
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
        entity_id=None,
        reference_subject_id=None,
    ) -> list[ReferenceGenerationTask]:
        if self.repository.get_project(project_id) is None:
            raise AppError("reference.project_not_found", status_code=404)
        ids = self.repository.list_project_task_ids(
            project_id,
            entity_type=entity_type,
            entity_id=entity_id,
            reference_subject_id=reference_subject_id,
        )
        return [self.get_task(task_id) for task_id in ids]

    def list_outline_characters(self, outline_version_id: int) -> list[OutlineCharacter]:
        if self.repository.get_outline_version(outline_version_id) is None:
            raise AppError(
                "outline.version_not_found",
                status_code=404,
                debug_message=f"OutlineVersion not found: {outline_version_id}",
            )
        return self.repository.list_outline_characters(outline_version_id)

    def list_project_outline_characters(self, project_id: int) -> list[OutlineCharacter]:
        if self.repository.get_project(project_id) is None:
            raise AppError(
                "project.not_found",
                status_code=404,
                debug_message=f"ComicProject not found: {project_id}",
            )
        outline_version = self.repository.get_active_confirmed_outline_version(project_id)
        if outline_version is None:
            return []
        return self.repository.list_outline_characters(outline_version.id)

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
                if (
                    job_repo.get_active_job(
                        JobTargetType.REFERENCE_GENERATION_TASK.value,
                        task_id,
                    )
                    is not None
                ):
                    raise AppError(
                        code="job.already_active",
                        status_code=409,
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
            if (
                requested.get("width")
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
                    entity_id=task.entity_id if task.entity_id is not None else task.outline_character_id,
                    entity_key=task.entity_key,
                    reference_subject_id=task.reference_subject_id,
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
            raise AppError("reference.input.file_changed", status_code=409)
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
                entity_id=task.entity_id if task.entity_id is not None else task.outline_character_id,
                entity_key=task.entity_key,
                reference_subject_id=task.reference_subject_id,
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
        entity_id=None,
        reference_subject_id=None,
        outfit_variant_id=None,
    ):
        if self.repository.get_project(project_id) is None:
            raise AppError("reference.project_not_found", status_code=404)
        if entity_type not in REFERENCE_CATALOG:
            raise AppError("reference.subject_type_invalid", status_code=422)
        outfit = None
        if entity_type == VisualEntityType.CHARACTER:
            if reference_subject_id is not None:
                raise AppError("reference.owner_invalid", status_code=422)
            character = self._get_character(entity_id or 0)
            if character.outline_version.project_id != project_id:
                raise AppError("reference.owner_invalid", status_code=422)
            if outfit_variant_id is not None:
                outfit = self.repository.get_outfit_variant(outfit_variant_id)
                if (
                    outfit is None
                    or outfit.project_id != project_id
                    or outfit.outline_character_id != character.id
                    or outfit.status in {ApprovalStatus.ARCHIVED, ApprovalStatus.DELETED}
                ):
                    raise AppError("reference.outfit_invalid", status_code=422)
            snapshot = {
                "name": character.name or character.character_key,
                "description": character.appearance,
                "negative_constraints": character.negative_constraints,
                "character_key": character.character_key,
                "appearance": character.appearance,
                "hairstyle": character.default_hairstyle,
                "clothing": character.default_clothing,
                "accessories": character.default_accessories,
                "color_palette": character.default_color_palette,
            }
            return character, outfit, snapshot, None
        if outfit_variant_id is not None:
            raise AppError("reference.outfit_invalid", status_code=422)
        if reference_subject_id is not None:
            subject = self.repository.get_reference_subject(reference_subject_id)
            if subject is None or subject.project_id != project_id or subject.entity_type != entity_type:
                raise AppError("reference.owner_invalid", status_code=422)
            snapshot = {
                "name": subject.name,
                "description": subject.description,
                "negative_constraints": subject.negative_constraints,
                "key": subject.key,
            }
            if entity_id is not None:
                raise AppError("reference.owner_invalid", status_code=422)
            return subject, None, snapshot, subject.key
        if entity_type == VisualEntityType.SCENE:
            version = self.repository.get_scene_visual_version(entity_id or 0)
            if version is not None and version.project_id == project_id:
                scene = version.script_scene
                return (
                    version,
                    None,
                    {
                        "name": scene.name or scene.scene_key,
                        "description": "\n".join(
                            value
                            for value in (
                                scene.environment_details,
                                scene.lighting,
                                scene.color_palette,
                            )
                            if value
                        ),
                        "negative_constraints": scene.negative_constraints,
                    },
                    None,
                )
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
        entity_id,
        roles,
        source_mode,
        source_asset_ids,
    ):
        if source_mode == ReferenceSourceMode.NONE:
            return []
        if source_mode == ReferenceSourceMode.AUTO:
            if entity_type != VisualEntityType.CHARACTER or not any(
                role != VisualAssetRole.IDENTITY_FACE for role in roles
            ):
                return []
            face = self.repository.get_latest_approved_character_face_asset(
                project_id=project_id,
                entity_type=entity_type,
                entity_id=entity_id,
            )
            return [face] if face is not None else []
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
        name = asset.entity_key or ""
        key = asset.entity_key or str(asset.entity_id or "")
        if asset.entity_type == VisualEntityType.CHARACTER:
            owner = self.repository.get_character(asset.entity_id or 0)
            name = owner.name if owner else name
            key = owner.character_key if owner else key
        elif asset.reference_subject_id:
            owner = self.repository.get_reference_subject(asset.reference_subject_id)
            name = owner.name if owner else name
            key = owner.key if owner else key
        elif asset.entity_type == VisualEntityType.SCENE:
            version = self.repository.get_scene_visual_version(asset.entity_id or 0)
            if version is not None:
                name, key = version.script_scene.name, version.script_scene.scene_key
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
            "renderer_locator": asset.renderer_locator,
            "storage_kind": asset.storage_kind.value,
            "sha256": asset.sha256,
            "width": asset.width,
            "height": asset.height,
            "mime_type": asset.mime_type,
            "entity_id": asset.entity_id,
            "reference_subject_id": asset.reference_subject_id,
            "outfit_variant_id": asset.outfit_variant_id,
            "owner": {
                "category": category,
                "id": asset.reference_subject_id or asset.entity_id,
                "key": key,
                "name": name,
            },
            "purpose": purpose.value,
            "reason": "Preserve the approved reference subject",
            "priority": order,
            "is_primary": True,
            "is_required": True,
        }

    def _get_character(self, character_id: int) -> OutlineCharacter:
        character = self.repository.get_character(character_id)
        if character is None:
            raise AppError(
                "reference_generation.character_not_found",
                status_code=404,
                debug_message=f"OutlineCharacter not found: {character_id}",
            )
        if character.outline_version.confirmed_at is None:
            raise AppError(
                "outline.version_not_confirmed",
                status_code=409,
                debug_message=f"OutlineVersion is not confirmed: {character.outline_version_id}",
            )
        return character

    def _get_tool(self, tool_id: int) -> ImageGenerationToolPreset:
        tool = self.repository.get_tool(tool_id)
        if tool is None:
            raise AppError(
                "reference_generation.tool_not_found",
                status_code=404,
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
                debug_message=f"External image API tool {tool.id} is incomplete.",
            )

    @classmethod
    def _ensure_txt2img_tool(cls, tool: ImageGenerationToolPreset) -> None:
        capabilities = parse_capabilities(tool.capabilities)
        if WorkflowCapability.TXT2IMG not in capabilities.features:
            raise AppError(
                "reference_generation.txt2img_required",
                status_code=409,
                debug_message=f"Tool {tool.id} does not declare txt2img.",
            )
        cls._ensure_tool_configured(tool)

    @staticmethod
    def _validate_default_character_prompts(
        prompts: dict[str, dict[str, str]],
    ) -> dict[str, dict[str, str]]:
        expected = {role.value for role in DEFAULT_CHARACTER_ROLES}
        if set(prompts) != expected:
            raise AppError(
                "reference_generation.prompts_invalid",
                status_code=422,
                debug_message=f"Prompt roles must be {sorted(expected)}.",
            )
        result: dict[str, dict[str, str]] = {}
        for role in expected:
            item = prompts.get(role) or {}
            positive = str(item.get("positive") or "")
            negative = str(item.get("negative") or "")
            if not positive.strip() or len(positive) > MAX_PROMPT_LENGTH:
                raise AppError(
                    "reference_generation.prompts_invalid",
                    status_code=422,
                    debug_message=f"Invalid positive prompt for {role}.",
                )
            if len(negative) > MAX_PROMPT_LENGTH:
                raise AppError(
                    "reference_generation.prompts_invalid",
                    status_code=422,
                    debug_message=f"Invalid negative prompt for {role}.",
                )
            result[role] = {"positive": positive, "negative": negative}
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
