"""统一参考图生成服务：合并人物、场景、物品的提示词预览、任务冻结、Renderer 执行与审批。"""

from __future__ import annotations

import hashlib
import json
import secrets
from io import BytesIO
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from backend.config import get_settings
from backend.i18n.errors import AppError, app_error_from_exception
from backend.models.comic import (
    ImageGenerationToolPreset,
    OutlineCharacter,
    ReferenceGenerationRun,
    ReferenceGenerationTask,
    ReferenceImage,
    StyleProfile,
)
from backend.models.enums import (
    ApprovalStatus,
    GenerationMode,
    GenerationRunStatus,
    GenerationTaskStatus,
    ImageGenerationProvider,
    ReferenceImageTransport,
    ReferenceProfileKind,
    ReferencePurpose,
    ReferenceSourceMode,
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
from backend.services.references.prompt_compiler import ReferencePromptCompiler
from backend.services.renderer_backends import backend_for_preset
from backend.services.task_runtime import RuntimeTaskType, running_task_registry
from backend.services.visual_settings_service import VisualSettingsService
from backend.services.workflow_compiler import parse_bindings, parse_capabilities
from backend.tools.comfyui_client import ComfyUIClient
from backend.utils.json_utils import canonical_json
from backend.utils.prompt_loader import PromptLoader


IMAGE_FORMATS = {
    "PNG": ("image/png", ".png"),
    "JPEG": ("image/jpeg", ".jpg"),
    "WEBP": ("image/webp", ".webp"),
}
MAX_PROMPT_LENGTH = 30_000


class ReferenceGenerationService:
    """统一管理人物/场景/物品参考图生成，保持候选与视觉真值分离，审批后才写入 VisualAsset。"""

    def __init__(
        self,
        repository: ReferenceGenerationRepository,
        *,
        comfy_client: ComfyUIClient | None = None,
        output_dir: str | Path = "outputs",
        asset_root: str | Path = "data/visual-assets",
        prompt_compiler: ReferencePromptCompiler | None = None,
    ) -> None:
        self.repository = repository
        self.comfy_client = comfy_client or ComfyUIClient(
            get_settings().comfyui_base_url
        )
        self.output_dir = Path(output_dir)
        self.asset_root = Path(asset_root)
        self.prompt_compiler = prompt_compiler or ReferencePromptCompiler()
        self.preview_visual_profiles: list[dict] = []

    # ------------------------------------------------------------------
    # Subject & prompt preview
    # ------------------------------------------------------------------

    def preview_prompts(
        self,
        *,
        character_id: int,
        tool_preset_id: int,
        style_profile_id: int | None = None,
        refresh_visual_profiles: bool = False,
    ) -> tuple[ImageGenerationToolPreset, dict[str, dict[str, str]]]:
        """人物默认双视图（脸部+全身）快捷预览入口。"""
        character = self._get_character(character_id)
        tool = self._get_tool(tool_preset_id)
        self._ensure_txt2img_tool(tool)
        self._get_approved_style(
            style_profile_id,
            project_id=character.outline_version.project_id,
        )
        self.preview_visual_profiles, _ = ReferenceVisualProfileService(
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

    def preview_reference_prompts(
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
        _compile=True,
    ):
        """通用参考图提示词预览：支持人物、服装、场景与物品，并缓存英文视觉摘要。"""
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
        capabilities = parse_capabilities(tool.capabilities_json)
        capacity = capabilities.reference_images.max_images
        if tool.provider == ImageGenerationProvider.COMFYUI:
            capacity = min(capacity, len(parse_bindings(tool.bindings_json).reference_slots))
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
                or canvas.role == VisualAssetRole.IDENTITY_HALF_BODY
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
        profiles, prompts = [], {}
        if _compile:
            profile_service = ReferenceVisualProfileService(self.repository.session)
            identities = profile_service.identities(
                entity_type=entity_type,
                entity_id=entity_id,
                reference_subject_id=reference_subject_id,
                outfit_variant_id=outfit_variant_id,
            )
            profiles, profile_warnings = profile_service.prepare(
                project_id,
                identities,
                force=refresh_visual_profiles,
            )
            # 模型调用释放事务后重新读取工具和绑定，避免使用提炼期间改变的配置。
            context = self.preview_reference_prompts(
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
                _compile=False,
            )
            context["prompts"] = self.prompt_compiler.compile(
                profiles=profiles,
                prompt_type=context["tool"].prompt_type,
                roles=roles,
                identity_from_reference_roles=context["reference_roles"],
            )
            context["visual_profiles"] = profiles
            context["warnings"].extend(profile_warnings)
            return context
        return {
            "tool": tool,
            "owner": owner,
            "snapshot": snapshot,
            "key": key,
            "roles": roles,
            "sources": sources,
            "prompts": prompts,
            "canvas": canvas,
            "warnings": warnings,
            "sizes": sizes,
            "visual_profiles": profiles,
            "reference_roles": reference_roles,
        }

    # ------------------------------------------------------------------
    # Task creation & query
    # ------------------------------------------------------------------

    def create_task(
        self,
        *,
        character_id: int,
        tool_preset_id: int,
        style_profile_id: int | None,
        candidate_count: int,
        prompts: dict[str, dict[str, str]],
        visual_profile_refs=None,
    ) -> ReferenceGenerationTask:
        """人物双视图参考图快捷建任务入口。"""
        character = self._get_character(character_id)
        tool = self._get_tool(tool_preset_id)
        self._ensure_txt2img_tool(tool)
        self._get_approved_style(
            style_profile_id,
            project_id=character.outline_version.project_id,
        )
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
            style_profile_id=style_profile_id,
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

    def create_reference_task(
        self,
        *,
        project_id,
        candidate_count,
        prompts,
        commit=True,
        visual_profile_refs=None,
        refresh_visual_profiles=False,
        **selection,
    ) -> ReferenceGenerationTask:
        """冻结已审阅的提示词、参考输入与尺寸快照并创建参考图生成任务。"""
        del refresh_visual_profiles
        context = self.preview_reference_prompts(
            project_id=project_id,
            _compile=False,
            **selection,
        )
        profile_service = ReferenceVisualProfileService(self.repository.session)
        context["snapshot"]["visual_profiles"] = profile_service.check_refs(
            project_id,
            profile_service.identities(**selection),
            visual_profile_refs,
        )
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
        capabilities = parse_capabilities(tool.capabilities_json)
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
            spec = prepare_renderer_spec(spec, tool, GenerationMode.FINAL)
            if role.value in context["sizes"] and tool.provider == ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE:
                size = context["sizes"][role.value]
                spec["renderer_config"]["size"] = f"{size['width']}x{size['height']}"
            validate_renderer_spec(spec, tool, GenerationMode.PREVIEW, 0)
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
            style_profile_id=None,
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

    def prepare_continue(self, task_id: int) -> ReferenceGenerationTask:
        task = self.get_task(task_id)
        if VisualAssetRole.IDENTITY_HALF_BODY in selected_task_roles(task):
            raise AppError("reference.roles_invalid", status_code=422)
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
        task.heartbeat_at = None
        task.finished_at = None
        self._set_progress(task)
        self.repository.commit()
        return self.get_task(task_id)

    async def run_task(
        self,
        task_id: int,
        *,
        poll_interval_seconds: float = 2.0,
        wait_timeout_seconds: float = 600.0,
    ) -> ReferenceGenerationTask:
        task = self.get_task(task_id)
        if task.status in {
            GenerationTaskStatus.SUCCEEDED,
            GenerationTaskStatus.SUSPENDED,
        }:
            return task
        try:
            if VisualAssetRole.IDENTITY_HALF_BODY in selected_task_roles(task):
                raise AppError("reference.roles_invalid", status_code=422)
            tool = self._get_tool(task.tool_preset_id)
            if task.runs:
                tool = frozen_preset(tool, json.loads(task.runs[0].applied_spec_json))
            self._ensure_tool_configured(tool)
            renderer = backend_for_preset(
                tool,
                default_comfy_client=self.comfy_client,
            )
        except Exception as exc:
            error = app_error_from_exception(exc)
            return self.repository.update_task(
                task.id,
                status=GenerationTaskStatus.FAILED,
                error_code=error.code,
                error_message=str(exc),
                heartbeat_at=None,
                finished_at=utc_now(),
            )
        task = self.repository.update_task(
            task.id,
            status=GenerationTaskStatus.RUNNING,
            error_code=None,
            error_message=None,
            heartbeat_at=utc_now(),
            finished_at=None,
        )
        running_task_registry.register(
            RuntimeTaskType.REFERENCE_GENERATION_TASK,
            task.id,
        )
        try:
            for original_run in task.runs:
                current_task = self.get_task(task.id)
                if current_task.status == GenerationTaskStatus.SUSPENDED:
                    return current_task
                run = next(item for item in current_task.runs if item.id == original_run.id)
                if self._primary_image(run) is not None:
                    continue
                try:
                    run = self.repository.update_run(
                        run.id,
                        status=GenerationRunStatus.RUNNING,
                        error_code=None,
                        error_message=None,
                        finished_at=None,
                    )
                    spec = json.loads(run.applied_spec_json)
                    # 先保存真实输入和工具参数，再进行外部提交；暂停继续复用此快照。
                    spec = prepare_renderer_spec(spec, tool, GenerationMode.PREVIEW)
                    spec.setdefault("render", {})["seed"] = run.seed
                    run = self.repository.update_run(run.id, applied_spec_json=canonical_json(spec))
                    submission = await renderer.submit(
                        spec=spec,
                        seed=run.seed,
                        mode=GenerationMode.PREVIEW,
                    )
                    run = self.repository.update_run(
                        run.id,
                        status=GenerationRunStatus.QUEUED,
                        external_request_id=submission.external_id,
                        seed_applied=submission.seed_applied,
                        workflow_json=(
                            canonical_json(submission.workflow)
                            if submission.workflow is not None
                            else None
                        ),
                        workflow_hash=submission.workflow_hash,
                        degradation_json=canonical_json(submission.degradations),
                        applied_spec_json=canonical_json(submission.applied_spec),
                    )
                    self.repository.update_run(
                        run.id,
                        status=GenerationRunStatus.RUNNING,
                    )
                    artifacts = await renderer.wait(
                        submission,
                        poll_interval_seconds=poll_interval_seconds,
                        timeout_seconds=wait_timeout_seconds,
                    )
                    if not artifacts:
                        raise AppError(
                            "reference_generation.no_image",
                            status_code=502,
                            debug_message=f"Renderer returned no reference image for run {run.id}",
                        )
                    for artifact_index, artifact in enumerate(artifacts, start=1):
                        if any(image.artifact_index == artifact_index for image in run.images):
                            continue
                        metadata = self._image_metadata(artifact.content)
                        requested = spec.get("render", {})
                        if (
                            requested.get("width")
                            and requested.get("height")
                            and (metadata[3], metadata[4]) != (requested["width"], requested["height"])
                        ):
                            raise AppError("reference.size_mismatch", status_code=502)
                        local_path = self._save_image_file(
                            task=current_task,
                            run=run,
                            request_id=submission.external_id,
                            artifact_index=artifact_index,
                            filename=artifact.filename,
                            content=artifact.content,
                            suffix=metadata[1],
                        )
                        self.repository.add_image(
                            run_id=run.id,
                            artifact_index=artifact_index,
                            local_path=str(local_path),
                            mime_type=metadata[0],
                            sha256=metadata[2],
                            width=metadata[3],
                            height=metadata[4],
                        )
                    self.repository.update_run(
                        run.id,
                        status=GenerationRunStatus.SUCCEEDED,
                        finished_at=utc_now(),
                    )
                except Exception as exc:  # noqa: BLE001 - 单张失败后继续生成其余候选
                    error = app_error_from_exception(exc)
                    self.repository.update_run(
                        run.id,
                        status=GenerationRunStatus.FAILED,
                        error_code=error.code,
                        error_message=str(exc),
                        finished_at=utc_now(),
                    )
                refreshed = self.get_task(task.id)
                self._set_progress(refreshed)
                self.repository.commit()

            task = self.get_task(task.id)
            failed = any(
                run.status != GenerationRunStatus.SUCCEEDED or self._primary_image(run) is None
                for run in task.runs
            )
            return self.repository.update_task(
                task.id,
                status=(
                    GenerationTaskStatus.FAILED
                    if failed
                    else GenerationTaskStatus.SUCCEEDED
                ),
                error_code=("reference_generation.partial_failure" if failed else None),
                error_message=(
                    "One or more reference generation runs failed." if failed else None
                ),
                heartbeat_at=None,
                finished_at=utc_now(),
            )
        except Exception as exc:
            error = app_error_from_exception(exc)
            return self.repository.update_task(
                task.id,
                status=GenerationTaskStatus.FAILED,
                error_code=error.code,
                error_message=str(exc),
                heartbeat_at=None,
                finished_at=utc_now(),
            )
        finally:
            running_task_registry.unregister(
                RuntimeTaskType.REFERENCE_GENERATION_TASK,
                task.id,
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
            path = Path(primary.local_path)
            if not path.is_file():
                raise AppError(
                    "reference_generation.image_missing",
                    status_code=404,
                    debug_message=f"Reference image missing: {primary.id}",
                )
            primaries[role] = primary

        visual_service = VisualSettingsService(
            VisualSettingsRepository(self.repository.session),
            asset_root=self.asset_root,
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
                asset = visual_service.upload_asset(
                    project_id=task.project_id,
                    entity_type=task.entity_type,
                    entity_id=task.entity_id if task.entity_id is not None else task.outline_character_id,
                    entity_key=task.entity_key,
                    reference_subject_id=task.reference_subject_id,
                    outfit_variant_id=task.outfit_variant_id,
                    role=role,
                    content=Path(primary.local_path).read_bytes(),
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
        path, _ = self.artifact_file(image_id)
        content = path.read_bytes()
        if image.sha256 and hashlib.sha256(content).hexdigest() != image.sha256:
            raise AppError("reference.input.file_changed", status_code=409)
        service = VisualSettingsService(
            VisualSettingsRepository(self.repository.session),
            asset_root=self.asset_root,
        )
        try:
            if image.promoted_asset_id is not None:
                # 旧图被新确认撤回后，再选它只恢复原素材，不重复转存原图或增加版本。
                return service.set_asset_status(
                    asset_id=image.promoted_asset_id,
                    status=ApprovalStatus.APPROVED,
                )
            asset = service.upload_asset(
                project_id=task.project_id,
                entity_type=task.entity_type,
                entity_id=task.entity_id if task.entity_id is not None else task.outline_character_id,
                entity_key=task.entity_key,
                reference_subject_id=task.reference_subject_id,
                outfit_variant_id=task.outfit_variant_id,
                role=run.role,
                content=content,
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

    def artifact_file(self, image_id: int) -> tuple[Path, str | None]:
        image = self.repository.get_image(image_id)
        if image is None:
            raise AppError(
                "reference_generation.image_not_found",
                status_code=404,
                debug_message=f"ReferenceImage not found: {image_id}",
            )
        path = Path(image.local_path).resolve()
        root = self.output_dir.resolve()
        if root not in path.parents or not path.is_file():
            raise AppError(
                "reference_generation.image_missing",
                status_code=404,
                debug_message=f"Reference image file missing: {image_id}",
            )
        return path, image.mime_type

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
                if entity_type == VisualEntityType.SCENE and subject.scene_definition_version >= 2:
                    raise AppError("reference.owner_invalid", status_code=422)
                version = (
                    self.repository.get_scene_visual_version(entity_id)
                    if entity_type == VisualEntityType.SCENE
                    else None
                )
                if (
                    version is None
                    or version.project_id != project_id
                    or version.script_scene.task.project_id != project_id
                    or version.script_scene.reference_subject_id != reference_subject_id
                ):
                    raise AppError("reference.owner_invalid", status_code=422)
                version_values = {
                    field.removesuffix("_json"): json.loads(getattr(version, field))
                    for field in (
                        "landmarks_json",
                        "spatial_relations_json",
                        "camera_presets_json",
                        "object_states_json",
                        "color_palette_json",
                        "lighting_state_json",
                    )
                }
                snapshot["scene_version"] = {
                    "id": version.id,
                    "version": version.version,
                    "script_scene_id": version.script_scene_id,
                    **version_values,
                }
                version_description = PromptLoader.load("reference_scene_version_description.md").format(
                    **{
                        key: json.dumps(value, ensure_ascii=False, sort_keys=True)
                        for key, value in version_values.items()
                    }
                )
                snapshot["description"] = "\n".join(
                    value for value in (subject.description, version_description) if value
                )
                snapshot["negative_constraints"] = "\n".join(
                    dict.fromkeys(
                        value
                        for value in (
                            subject.negative_constraints,
                            version.script_scene.negative_constraints,
                        )
                        if value
                    )
                )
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
                or asset.role == VisualAssetRole.IDENTITY_HALF_BODY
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
            "local_path": asset.local_path,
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

    def _get_approved_style(
        self,
        style_id: int | None,
        *,
        project_id: int,
    ) -> StyleProfile | None:
        if style_id is None:
            return None
        style = self.repository.get_style(style_id)
        if (
            style is None
            or style.project_id != project_id
            or style.status != ApprovalStatus.APPROVED
        ):
            raise AppError(
                "reference_generation.style_not_approved",
                status_code=409,
                debug_message=f"Approved StyleProfile not found for project {project_id}: {style_id}",
            )
        return style

    @staticmethod
    def _ensure_tool_configured(tool: ImageGenerationToolPreset) -> None:
        """运行兼容图生图工具；新任务创建时另按实际输入检查能力。"""
        if tool.provider == ImageGenerationProvider.COMFYUI and not tool.workflow_json:
            raise AppError(
                "reference_generation.tool_invalid",
                status_code=409,
                debug_message=f"ComfyUI tool {tool.id} has no workflow JSON.",
            )
        if tool.provider == ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE and (
            not tool.api_base_url or not tool.model
        ):
            raise AppError(
                "reference_generation.tool_invalid",
                status_code=409,
                debug_message=f"OpenAI Images compatible tool {tool.id} is incomplete.",
            )

    @classmethod
    def _ensure_txt2img_tool(cls, tool: ImageGenerationToolPreset) -> None:
        capabilities = parse_capabilities(tool.capabilities_json)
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
        task.progress_json = canonical_json(
            {
                "completed": sum(
                    run.status == GenerationRunStatus.SUCCEEDED and bool(run.images)
                    for run in task.runs
                ),
                "failed": sum(run.status == GenerationRunStatus.FAILED for run in task.runs),
                "total": len(task.runs),
            }
        )

    @staticmethod
    def _image_metadata(content: bytes) -> tuple[str, str, str, int | None, int | None]:
        try:
            with Image.open(BytesIO(content)) as image:
                image.verify()
            with Image.open(BytesIO(content)) as image:
                image_format = str(image.format or "").upper()
                width, height = image.size
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise AppError(
                "reference_generation.invalid_image",
                status_code=502,
                debug_message="Renderer returned an invalid image.",
            ) from exc
        if image_format not in IMAGE_FORMATS:
            raise AppError(
                "reference_generation.invalid_image",
                status_code=502,
                debug_message=f"Unsupported renderer image format: {image_format}",
            )
        mime_type, suffix = IMAGE_FORMATS[image_format]
        return (
            mime_type,
            suffix,
            hashlib.sha256(content).hexdigest(),
            width,
            height,
        )

    def _save_image_file(
        self,
        *,
        task: ReferenceGenerationTask,
        run: ReferenceGenerationRun,
        request_id: str,
        artifact_index: int,
        filename: str,
        content: bytes,
        suffix: str,
    ) -> Path:
        owner_id = task.reference_subject_id or task.entity_id or task.outline_character_id or 0
        directory = (
            self.output_dir
            / f"project_{task.project_id}"
            / "references"
            / f"{task.entity_type.value}_{owner_id}"
            / f"task_{task.id}"
            / f"candidate_{run.candidate_index}"
        )
        directory.mkdir(parents=True, exist_ok=True)
        safe_request = "".join(
            character if character.isalnum() or character in "-_." else "_"
            for character in request_id
        )
        original_suffix = Path(filename).suffix.lower()
        chosen_suffix = (
            original_suffix
            if original_suffix in {".png", ".jpg", ".jpeg", ".webp"}
            else suffix
        )
        path = directory / f"{run.role.value}_{safe_request}_{artifact_index}{chosen_suffix}"
        path.write_bytes(content)
        return path
