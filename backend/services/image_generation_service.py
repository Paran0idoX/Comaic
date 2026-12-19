import asyncio
from copy import deepcopy
import hashlib
import json
import random
import time
from typing import Any

from sqlalchemy.exc import IntegrityError, OperationalError

from backend.repositories.drawing_repository import DrawingRepository
from backend.services.drawing_service import apply_style, style_snapshot
from backend.config import get_settings
from backend.i18n.errors import AppError, app_error_from_exception
from backend.jobs.context import JobCancelledError
from backend.jobs.models import BackgroundJob
from backend.jobs.repository import JobRepository, active_job_error_params
from backend.utils.json_utils import canonical_hash
from backend.models.comic import (
    ComicImage,
    ComicPage,
    ComicScript,
    GenerationRun,
    GenerationTask,
    ImageGenerationToolPreset,
    ImageSpec,
)
from backend.models.enums import (
    GenerationRunStatus,
    GenerationTaskKind,
    GenerationTaskStatus,
    ImageGenerationProvider,
    ImagePromptType,
    ImageSpecSource,
    JobKind,
    JobLane,
    JobTargetType,
    PageScriptReviewStatus,
    ScriptPlanStatus,
    SeedStrategy,
    WorkflowCapability,
)
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.generation_repository import GenerationRepository
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.services.image_spec_service import ImageSpecService
from backend.services.negative_prompt_resolver import resolve_unified_negative_prompt
from backend.services.renderer_backends import ComfyUIBackend, RendererSubmission, backend_for_preset
from backend.services.reference_inputs import prepare_renderer_spec, validate_renderer_spec, frozen_preset
from backend.services.reference_render_size import supports_reference_size
from backend.services.workflow_compiler import (
    WorkflowBindings,
    WorkflowCapabilities,
    WorkflowCompiler,
)
from backend.storage import (
    ObjectStorageError,
    ObjectStore,
    get_object_store,
    object_url,
)
from backend.storage.ingest import ImageIngestService
from backend.tools.comfyui_client import ComfyUIClient


CandidateSeedPair = tuple[int, int]

RECOVERY_GUARD_ERROR_CODES = frozenset(
    {
        "image_generation.batch_busy",
        "image_generation.batch_recovery_unavailable",
        "image_generation.batch_recovery_unsupported",
    }
)

_PRESET_FIELDS = (
    "id",
    "name",
    "description",
    "provider",
    "prompt_type",
    "is_default",
    "capabilities",
    "bindings",
    "comfy_base_url",
    "workflow",
    "api_base_url",
    "endpoint_path",
    "api_key",
    "model",
    "size",
    "response_format",
    "seed_field_name",
    "negative_prompt_field_name",
    "extra_body",
)


class ImageGenerationService:
    """模型无关图片生成编排：工具按 Prompt 类型消费 ImageSpec。"""

    def __init__(
        self,
        repository: ComicRepository,
        *,
        comfy_client: ComfyUIClient | None = None,
        store: ObjectStore | None = None,
    ):
        self.repository = repository
        self.comfy_client = comfy_client or ComfyUIClient(
            get_settings().comfyui_base_url
        )
        self.store = store or get_object_store()

    # Tool presets -----------------------------------------------------
    def list_tool_presets(self) -> list[ImageGenerationToolPreset]:
        return self.repository.list_image_generation_tool_presets()

    def create_tool_preset(
        self,
        *,
        name: str,
        provider: ImageGenerationProvider,
        prompt_type: ImagePromptType,
        description: str | None = None,
        is_default: bool = False,
        capabilities: dict[str, Any] | None = None,
        bindings: dict[str, Any] | None = None,
        comfy_base_url: str | None = None,
        workflow_json: str | None = None,
        api_base_url: str | None = None,
        endpoint_path: str | None = "/images/generations",
        api_key: str | None = None,
        model: str | None = None,
        size: str | None = "1024x1024",
        response_format: str | None = "b64_json",
        seed_field_name: str | None = None,
        negative_prompt_field_name: str | None = None,
        extra_body_json: str | None = None,
    ) -> ImageGenerationToolPreset:
        payload = self._normalize_tool_payload(
            provider=provider,
            capabilities=capabilities,
            bindings=bindings,
            comfy_base_url=comfy_base_url,
            workflow_json=workflow_json,
            api_base_url=api_base_url,
            endpoint_path=endpoint_path,
            api_key=api_key,
            model=model,
            size=size,
            response_format=response_format,
            seed_field_name=seed_field_name,
            negative_prompt_field_name=negative_prompt_field_name,
            extra_body_json=extra_body_json,
        )
        return self.repository.create_image_generation_tool_preset(
            name=self._required_text(name, "Tool name"),
            description=self._optional_text(description),
            provider=provider,
            prompt_type=prompt_type,
            is_default=is_default,
            **payload,
        )

    def update_tool_preset(
        self,
        *,
        preset_id: int,
        name: str,
        provider: ImageGenerationProvider,
        prompt_type: ImagePromptType,
        description: str | None = None,
        is_default: bool = False,
        capabilities: dict[str, Any] | None = None,
        bindings: dict[str, Any] | None = None,
        comfy_base_url: str | None = None,
        workflow_json: str | None = None,
        api_base_url: str | None = None,
        endpoint_path: str | None = "/images/generations",
        api_key: str | None = None,
        model: str | None = None,
        size: str | None = "1024x1024",
        response_format: str | None = "b64_json",
        seed_field_name: str | None = None,
        negative_prompt_field_name: str | None = None,
        extra_body_json: str | None = None,
    ) -> ImageGenerationToolPreset:
        payload = self._normalize_tool_payload(
            provider=provider,
            capabilities=capabilities,
            bindings=bindings,
            comfy_base_url=comfy_base_url,
            workflow_json=workflow_json,
            api_base_url=api_base_url,
            endpoint_path=endpoint_path,
            api_key=api_key,
            model=model,
            size=size,
            response_format=response_format,
            seed_field_name=seed_field_name,
            negative_prompt_field_name=negative_prompt_field_name,
            extra_body_json=extra_body_json,
        )
        return self.repository.update_image_generation_tool_preset(
            preset_id=preset_id,
            name=self._required_text(name, "Tool name"),
            description=self._optional_text(description),
            provider=provider,
            prompt_type=prompt_type,
            is_default=is_default,
            **payload,
        )

    def delete_tool_preset(self, preset_id: int) -> None:
        self.repository.delete_image_generation_tool_preset(preset_id)

    # Public generation API -------------------------------------------
    def list_script_pages(self, script_id: int) -> list[ComicPage]:
        script = self.repository.get_script(script_id)
        if script is None:
            raise AppError(
                code="script.not_found",
                status_code=404,
                debug_message=f"ComicScript not found: {script_id}",
            )
        return self.repository.list_script_pages(script_id)

    def get_generation_batch(self, batch_task_id: int) -> GenerationTask:
        batch = self.repository.get_generation_batch(batch_task_id)
        if batch is None:
            raise AppError(
                code="image_generation.batch_not_found",
                status_code=404,
                debug_message=f"Generation batch not found: {batch_task_id}",
            )
        return batch

    def submit_generate_for_script(
        self,
        *,
        script_id: int,
        tool_preset_id: int,
        poll_interval_seconds: float = 2.0,
        wait_timeout_seconds: float = 600.0,
        candidates_per_page: int = 1,
        seed_strategy: SeedStrategy = SeedStrategy.PER_PAGE,
        page_ids: list[int],
        width: int | None = None,
        height: int | None = None,
        expected_scope: dict[int, str],
        negative_prompt: str | None = None,
        negative_prompt_preset_id: int | None = None,
    ) -> tuple[GenerationTask, BackgroundJob]:
        """单事务完成预校验、冻结批次快照、建批次任务并入队 render 通道后台 Job。"""

        script = self._get_script(script_id)
        if (not page_ids or len(set(page_ids)) != len(page_ids)):
            raise AppError("image_generation.page_scope_invalid", status_code=422)
        pages = self._requested_pages(script_id, page_ids)
        preset = self._get_tool_preset(tool_preset_id)
        return self._submit_new_batch(
            script=script,
            pages=pages,
            preset=preset,
            candidates_per_page=candidates_per_page,
            poll_interval_seconds=poll_interval_seconds,
            wait_timeout_seconds=wait_timeout_seconds,
            seed_strategy=seed_strategy,
            render_size=(
                {"width": width, "height": height}
                if width is not None and height is not None
                else None
            ),
            expected_scope=expected_scope,
            negative_prompt=negative_prompt,
            negative_prompt_preset_id=negative_prompt_preset_id,
        )

    def submit_generate_for_page(
        self,
        *,
        page_id: int,
        tool_preset_id: int,
        poll_interval_seconds: float = 2.0,
        wait_timeout_seconds: float = 600.0,
        candidates_per_page: int = 1,
        seed_strategy: SeedStrategy = SeedStrategy.PER_PAGE,
        width: int | None = None,
        height: int | None = None,
        expected_scope: dict[int, str],
        negative_prompt: str | None = None,
        negative_prompt_preset_id: int | None = None,
    ) -> tuple[GenerationTask, BackgroundJob]:
        """单页追加生成候选：单事务冻结快照并入队 render 通道后台 Job。"""

        page = self._get_page(page_id)
        script = self._get_script(page.script_id)
        preset = self._get_tool_preset(tool_preset_id)
        return self._submit_new_batch(
            script=script,
            pages=[page],
            preset=preset,
            candidates_per_page=candidates_per_page,
            poll_interval_seconds=poll_interval_seconds,
            wait_timeout_seconds=wait_timeout_seconds,
            seed_strategy=seed_strategy,
            render_size=(
                {"width": width, "height": height}
                if width is not None and height is not None
                else None
            ),
            expected_scope=expected_scope,
            negative_prompt=negative_prompt,
            negative_prompt_preset_id=negative_prompt_preset_id,
        )

    def submit_continue_for_batch(
        self,
        *,
        batch_task_id: int,
        tool_preset_id: int,
        poll_interval_seconds: float = 2.0,
        wait_timeout_seconds: float = 600.0,
        candidates_per_page: int = 1,
        seed_strategy: SeedStrategy = SeedStrategy.PER_PAGE,
    ) -> tuple[GenerationTask, BackgroundJob]:
        """单事务校验配置与冻结快照并为原批次新建 render 通道续跑 Job；已有活跃 Job 返回 409。"""

        batch_task = self.repository.get_generation_batch(batch_task_id)
        if batch_task is None or batch_task.script_id is None:
            raise AppError(
                code="image_generation.batch_not_found",
                status_code=404,
                debug_message=f"Generation batch not found: {batch_task_id}",
            )
        if batch_task.status == GenerationTaskStatus.SUCCEEDED:
            raise AppError(
                code="image_generation.no_batch_to_continue",
                status_code=409,
                debug_message=f"Generation batch {batch_task_id} has already succeeded.",
            )
        if batch_task.tool_preset_id != tool_preset_id:
            mismatch = "tool_preset_id"
        elif batch_task.seed_strategy != seed_strategy:
            mismatch = "seed_strategy"
        elif batch_task.candidate_count != candidates_per_page:
            mismatch = "candidate_count"
        else:
            mismatch = None
        if mismatch is not None:
            raise AppError(
                code="image_generation.batch_configuration_mismatch",
                status_code=409,
                params={"field": mismatch},
                debug_message=(
                    f"Generation batch {mismatch} cannot change during continuation."
                ),
            )

        job_repo = JobRepository(self.repository.session)
        active_job = job_repo.get_active_job(
            JobTargetType.GENERATION_TASK.value, batch_task.id
        )
        if active_job is not None:
            raise AppError(
                code="job.already_active",
                status_code=409,
                params=active_job_error_params(active_job),
                debug_message=f"Active job already exists for generation_task:{batch_task.id}",
            )

        self._get_script(batch_task.script_id)
        preset = self._get_tool_preset(tool_preset_id)
        frozen_batch = (
            deepcopy(batch_task.input_snapshot)
            if batch_task.input_snapshot
            else None
        )
        if not frozen_batch or not frozen_batch.get("pages"):
            raise AppError(
                code="image_generation.batch_recovery_unavailable",
                status_code=409,
                debug_message=f"Generation batch {batch_task_id} has no frozen input_snapshot.",
            )
        effective_preset = frozen_preset(
            preset,
            next(iter(frozen_batch["pages"].values()))["spec"],
        )
        self._ensure_generation_tool_ready(effective_preset)
        pages = self._ordered_frozen_pages(frozen_batch)
        for page in pages:
            saved_page = frozen_batch["pages"][str(page.id)]
            spec = self.repository.get_image_spec(saved_page["image_spec_id"])
            if spec is None:
                raise ValueError(
                    f"ImageSpec not found for page {page.page_no}, prompt type "
                    f"{effective_preset.prompt_type.value}."
                )
            prepared = prepare_renderer_spec(
                deepcopy(saved_page["spec"]),
                effective_preset,
                store=self.store,
            )
            validate_renderer_spec(prepared, effective_preset, store=self.store)

        project_id = batch_task.project_id
        previous_status = batch_task.status.value
        # 释放校验阶段只读快照后，先以 INSERT background_job 抢占 active_key，
        # 避免 SQLite WAL 读转写冲突并确保并发 continue 严格返回 409。
        self.repository.rollback()

        for attempt in range(5):
            try:
                job = job_repo.create_job(
                    kind=JobKind.IMAGE_GENERATION,
                    lane=JobLane.RENDER,
                    project_id=project_id,
                    target_type=JobTargetType.GENERATION_TASK.value,
                    target_id=batch_task_id,
                    params={
                        "task_id": batch_task_id,
                        "poll_interval_seconds": float(poll_interval_seconds),
                        "wait_timeout_seconds": float(wait_timeout_seconds),
                        "continue_existing": True,
                        "previous_status": previous_status,
                    },
                    commit=False,
                )
                current_batch = self.repository.get_generation_batch(batch_task_id)
                if current_batch is None:
                    self.repository.rollback()
                    raise AppError(
                        code="image_generation.batch_not_found",
                        status_code=404,
                        debug_message=f"Generation batch not found: {batch_task_id}",
                    )
                if current_batch.status == GenerationTaskStatus.SUCCEEDED:
                    self.repository.rollback()
                    raise AppError(
                        code="image_generation.no_batch_to_continue",
                        status_code=409,
                        debug_message=f"Generation batch {batch_task_id} has already succeeded.",
                    )
                if current_batch.status.value != previous_status:
                    # 抢占 active_key 后以锁内最新状态为准，防止并发前序任务刚落终态导致 previous_status 过时。
                    job.params = {**(job.params or {}), "previous_status": current_batch.status.value}
                self.repository.update_generation_task(
                    task_id=batch_task_id,
                    status=GenerationTaskStatus.PENDING,
                    clear_error_code=True,
                    clear_error_message=True,
                    commit=False,
                )
                job_id = job.id
                self.repository.commit()
                refreshed_batch = self.repository.get_generation_batch(batch_task_id)
                refreshed_job = job_repo.get_job(job_id)
                assert refreshed_batch is not None and refreshed_job is not None
                return refreshed_batch, refreshed_job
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
        raise RuntimeError(f"Failed to submit continue job for generation batch {batch_task_id}")

    @staticmethod
    def scope_revision(page: ComicPage, spec: ImageSpec | None, images: list[ComicImage]) -> str:
        """页序、提示词、候选或终稿变化后要求重新核对，不能只比较页数。"""
        return canonical_hash({
            "script": page.script_id,
            "page": [page.id, page.page_no, page.plan_version],
            "spec": [spec.id, spec.spec_hash, spec.positive_prompt] if spec else None,
            "images": sorted(image.id for image in images),
            "selected": [page.selected_image_id, page.status.value, page.selection_revision],
        })

    def _requested_pages(self, script_id: int, page_ids: list[int]) -> list[ComicPage]:
        """仅允许本剧本的页面，并保持页码顺序，避免勾选顺序影响冻结输入。"""

        pages = self.repository.list_script_pages(script_id)
        requested = set(page_ids)
        if not requested or not requested.issubset({page.id for page in pages}):
            raise AppError("image_generation.page_scope_invalid", status_code=422)
        pages = [page for page in pages if page.id in requested]
        if not pages:
            raise AppError("image_generation.page_scope_invalid", status_code=422)
        return sorted(pages, key=lambda page: (page.page_no, page.id))

    def _ordered_frozen_pages(self, frozen_batch: dict[str, Any]) -> list[ComicPage]:
        """续跑只能使用本批冻结的完整清单。"""
        if not isinstance(frozen_batch.get("page_order"), list) or not isinstance(frozen_batch.get("pages"), dict):
            raise AppError("image_generation.page_scope_invalid", status_code=422)
        order = [int(value) for value in frozen_batch["page_order"]]
        if not order or len(order) != len(set(order)) or set(order) != {int(key) for key in frozen_batch["pages"]}:
            raise AppError("image_generation.page_scope_invalid", status_code=422)
        result: list[ComicPage] = []
        for page_id in order:
            page = self.repository.get_comic_page(page_id)
            if page is None:
                raise AppError("image_generation.page_not_found", status_code=404)
            result.append(page)
        return result

    def _validate_and_build_snapshot(
        self,
        *,
        script: ComicScript,
        pages: list[ComicPage],
        preset: ImageGenerationToolPreset,
        candidates_per_page: int,
        seed_strategy: SeedStrategy,
        continue_existing: bool,
        batch_task_id: int | None,
        render_size: dict[str, int] | None,
        expected_scope: dict[int, str],
        negative_prompt: str | None = None,
        negative_prompt_preset_id: int | None = None,
    ) -> tuple[dict[str, Any], int]:
        """在首个外部请求与建任务前完成全部校验并冻结输入快照（含统一负向词，绝不包含 API Key）。"""

        if set(expected_scope) != {page.id for page in pages}:
            raise AppError("image_generation.scope_changed", status_code=409)
        self._ensure_pages_reviewed(pages)
        self._ensure_generation_tool_ready(preset)
        generation_repository = GenerationRepository(self.repository.session)
        spec_service = ImageSpecService(ImageSpecRepository(self.repository.session))
        current_context_hashes = spec_service.current_page_context_hashes(
            script.id,
            page_ids=[page.id for page in pages],
        )
        _resolved_neg_preset_id, resolved_negative_prompt = resolve_unified_negative_prompt(
            self.repository.session,
            prompt_type=preset.prompt_type,
            negative_prompt=negative_prompt,
            negative_prompt_preset_id=negative_prompt_preset_id,
            tool=preset,
        )
        page_specs: dict[int, ImageSpec] = {}
        for page in pages:
            spec = generation_repository.latest_spec_for_page(
                page_id=page.id,
                prompt_type=preset.prompt_type,
            )
            if expected_scope[page.id] != self.scope_revision(
                page, spec, self.repository.list_page_images(page.id)
            ):
                raise AppError("image_generation.scope_changed", status_code=409)
            if spec is None:
                raise ValueError(
                    f"ImageSpec not found for page {page.page_no}, prompt type "
                    f"{preset.prompt_type.value}."
                )
            if spec.context_hash != current_context_hashes[page.id]:
                raise ValueError(f"ImageSpec is stale for page: {page.page_no}")
            if (
                spec.source != ImageSpecSource.MANUAL
                and spec.source_hash != spec_service.current_image_spec_source_hash(spec)
            ):
                raise ValueError(f"ImageSpec is stale for page: {page.page_no}")
            page_specs[page.id] = spec

        page_seed_pairs = self._structured_seed_pairs(
            pages=pages,
            generation_repository=generation_repository,
            prompt_type=preset.prompt_type,
            image_spec_ids_by_page={page_id: spec.id for page_id, spec in page_specs.items()},
            candidates_per_page=candidates_per_page,
            seed_strategy=seed_strategy,
            continue_existing=continue_existing,
            batch_task_id=batch_task_id,
        )
        version = DrawingRepository(self.repository.session).for_render(script_id=script.id)
        prepared_pages: dict[int, dict[str, Any]] = {}
        for page in pages:
            spec_payload = deepcopy(page_specs[page.id].spec)
            spec_payload.setdefault("prompt", {})["negative"] = resolved_negative_prompt
            if version:
                spec_payload["prompt"]["positive"] = apply_style(
                    spec_payload["prompt"]["positive"], version.style_text,
                )
            if render_size:
                if not supports_reference_size(preset):
                    raise AppError(
                        "reference.size_unsupported",
                        status_code=422,
                        params={"tool_preset_id": preset.id},
                    )
                spec_payload["render"] = {**(spec_payload.get("render") or {}), **render_size}
            prepared = prepare_renderer_spec(spec_payload, preset, store=self.store)
            if render_size and preset.provider in {
                ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
                ImageGenerationProvider.GEMINI_GENERATE_CONTENT,
            }:
                prepared["renderer_config"]["size"] = f"{render_size['width']}x{render_size['height']}"
            validate_renderer_spec(prepared, preset, store=self.store)
            prepared_pages[page.id] = prepared

        batch_size = sum(len(page_seed_pairs[page.id]) for page in pages)
        input_snapshot = {
            "schema_version": 2,
            "drawing": style_snapshot(version) if version else None,
            "page_order": [page.id for page in pages],
            "negative_prompt": resolved_negative_prompt,
            "pages": {
                str(page.id): {
                    "image_spec_id": page_specs[page.id].id,
                    "spec": prepared_pages[page.id],
                    "seeds": page_seed_pairs[page.id],
                }
                for page in pages
            },
        }
        return input_snapshot, batch_size

    def _submit_new_batch(
        self,
        *,
        script: ComicScript,
        pages: list[ComicPage],
        preset: ImageGenerationToolPreset,
        candidates_per_page: int,
        poll_interval_seconds: float,
        wait_timeout_seconds: float,
        seed_strategy: SeedStrategy,
        render_size: dict[str, int] | None,
        expected_scope: dict[int, str],
        negative_prompt: str | None = None,
        negative_prompt_preset_id: int | None = None,
    ) -> tuple[GenerationTask, BackgroundJob]:
        input_snapshot, batch_size = self._validate_and_build_snapshot(
            script=script,
            pages=pages,
            preset=preset,
            candidates_per_page=candidates_per_page,
            seed_strategy=seed_strategy,
            continue_existing=False,
            batch_task_id=None,
            render_size=render_size,
            expected_scope=expected_scope,
            negative_prompt=negative_prompt,
            negative_prompt_preset_id=negative_prompt_preset_id,
        )
        project_id = script.project_id
        script_id = script.id
        single_page_id = pages[0].id if len(pages) == 1 else None
        tool_preset_id = preset.id

        job_repo = JobRepository(self.repository.session)
        self.repository.rollback()

        for attempt in range(5):
            try:
                batch_task = self.repository.create_generation_task(
                    project_id=project_id,
                    page_id=single_page_id,
                    batch_size=batch_size,
                    status=GenerationTaskStatus.PENDING,
                    script_id=script_id,
                    tool_preset_id=tool_preset_id,
                    task_kind=GenerationTaskKind.BATCH,
                    seed_strategy=seed_strategy,
                    candidate_count=candidates_per_page,
                    input_snapshot=input_snapshot,
                    commit=False,
                )
                job = job_repo.create_job(
                    kind=JobKind.IMAGE_GENERATION,
                    lane=JobLane.RENDER,
                    project_id=project_id,
                    target_type=JobTargetType.GENERATION_TASK.value,
                    target_id=batch_task.id,
                    params={
                        "task_id": batch_task.id,
                        "poll_interval_seconds": float(poll_interval_seconds),
                        "wait_timeout_seconds": float(wait_timeout_seconds),
                        "continue_existing": False,
                    },
                    commit=False,
                )
                batch_id = batch_task.id
                job_id = job.id
                self.repository.commit()
                created_batch = self.repository.get_generation_batch(batch_id)
                created_job = job_repo.get_job(job_id)
                assert created_batch is not None and created_job is not None
                return created_batch, created_job
            except AppError:
                self.repository.rollback()
                raise
            except OperationalError:
                self.repository.rollback()
                if attempt == 4:
                    raise
                time.sleep(0.01 * (attempt + 1))
            except Exception:
                self.repository.rollback()
                raise
        raise RuntimeError(f"Failed to submit image_generation job for script {script_id}")

    def restore_selection(
        self, *, page_id: int, expected_image_id: int, expected_revision: int,
        previous_image_id: int | None, previous_under_review: bool,
    ) -> None:
        if previous_under_review and previous_image_id is None:
            raise AppError("common.validation_error", status_code=422)
        self.repository.restore_selection(
            page_id=page_id, expected_image_id=expected_image_id, expected_revision=expected_revision,
            previous_image_id=previous_image_id, previous_under_review=previous_under_review,
        )

    def select_image(self, *, page_id: int, image_id: int, expected_revision: int) -> ComicPage:
        return self.repository.select_image(page_id=page_id, image_id=image_id, expected_revision=expected_revision)

    # Background Job execution helpers --------------------------------
    @staticmethod
    def _detach_preset(preset: ImageGenerationToolPreset) -> ImageGenerationToolPreset:
        """构造脱离 SQLAlchemy 会话的工具快照，避免把 ORM 实例带出短会话。"""

        values = {key: deepcopy(getattr(preset, key, None)) for key in _PRESET_FIELDS}
        values["provider"] = ImageGenerationProvider(values["provider"])
        values["prompt_type"] = ImagePromptType(values["prompt_type"])
        return ImageGenerationToolPreset(**values)

    def load_execution_plan(
        self,
        batch_task_id: int,
        *,
        continue_existing: bool = False,
    ) -> dict[str, Any]:
        """在短会话中读取冻结批次快照、工具配置与待恢复历史 run，返回纯不可变执行计划。"""

        del continue_existing
        batch_task = self.get_generation_batch(batch_task_id)
        if batch_task.status == GenerationTaskStatus.SUCCEEDED:
            return {"skip_status": GenerationTaskStatus.SUCCEEDED, "batch_task_id": batch_task.id}

        frozen_batch = deepcopy(batch_task.input_snapshot or {})
        if not frozen_batch.get("pages"):
            raise AppError(
                code="image_generation.batch_recovery_unavailable",
                status_code=409,
                debug_message=f"Generation batch {batch_task_id} has no frozen input_snapshot.",
            )
        if batch_task.tool_preset_id is None:
            raise ValueError("ImageGenerationToolPreset is required for generation batch.")
        preset = self._get_tool_preset(batch_task.tool_preset_id)
        effective_preset = frozen_preset(
            preset,
            next(iter(frozen_batch["pages"].values()))["spec"],
        )
        self._ensure_generation_tool_ready(effective_preset)
        detached_preset = self._detach_preset(effective_preset)

        pages = self._ordered_frozen_pages(frozen_batch)
        generation_repository = GenerationRepository(self.repository.session)
        existing_runs = generation_repository.list_batch_runs(batch_task_id)
        succeeded_keys = {
            (run.page_id, run.candidate_index)
            for run in existing_runs
            if run.status == GenerationRunStatus.SUCCEEDED
        }

        page_plans: list[dict[str, Any]] = []
        total_candidates_in_snapshot = 0
        for page in pages:
            saved_page = frozen_batch["pages"][str(page.id)]
            spec_id = int(saved_page["image_spec_id"])
            if self.repository.get_image_spec(spec_id) is None:
                raise ValueError(
                    f"ImageSpec not found for page {page.page_no}, prompt type "
                    f"{detached_preset.prompt_type.value}."
                )
            prepared = prepare_renderer_spec(
                deepcopy(saved_page["spec"]),
                detached_preset,
                store=self.store,
            )
            validate_renderer_spec(prepared, detached_preset, store=self.store)
            all_seeds = [(int(index), int(seed)) for index, seed in saved_page["seeds"]]
            total_candidates_in_snapshot += len(all_seeds)
            remaining_seeds = [
                (index, seed)
                for index, seed in all_seeds
                if (page.id, index) not in succeeded_keys
            ]
            if remaining_seeds:
                page_plans.append(
                    {
                        "page_id": page.id,
                        "page_no": page.page_no,
                        "image_spec_id": spec_id,
                        "spec": prepared,
                        "seeds": remaining_seeds,
                    }
                )

        unresolved_runs: list[dict[str, Any]] = []
        for run in existing_runs:
            if run.status == GenerationRunStatus.SUCCEEDED:
                continue
            if run.status == GenerationRunStatus.FAILED and (
                not run.external_request_id
                or run.error_code == "image_generation.comfyui_execution_failed"
            ):
                continue
            unresolved_runs.append(
                {
                    "id": run.id,
                    "page_id": run.page_id,
                    "candidate_index": run.candidate_index,
                    "seed": int(run.seed) if run.seed is not None else 0,
                    "provider": run.provider,
                    "status": run.status,
                    "external_request_id": run.external_request_id,
                    "error_code": run.error_code,
                    "applied_spec": deepcopy(run.applied_spec or {}),
                    "workflow": deepcopy(run.workflow) if run.workflow is not None else None,
                    "workflow_hash": run.workflow_hash,
                    "degradations": list(run.degradations or []),
                    "seed_applied": bool(run.seed_applied),
                    "has_images": bool(run.images),
                }
            )

        return {
            "skip_status": None,
            "batch_task_id": batch_task.id,
            "project_id": batch_task.project_id,
            "script_id": batch_task.script_id,
            "batch_size": batch_task.batch_size,
            "seed_strategy": batch_task.seed_strategy or SeedStrategy.PER_PAGE,
            "candidate_count": batch_task.candidate_count,
            "detached_preset": detached_preset,
            "comfy_client": self.comfy_client,
            "pages": page_plans,
            "already_completed_candidates": len(succeeded_keys),
            "total_candidates": total_candidates_in_snapshot,
            "succeeded_keys": succeeded_keys,
            "unresolved_runs": unresolved_runs,
        }

    @staticmethod
    async def inspect_batch_recoveries_async(
        *,
        unresolved_runs: list[dict[str, Any]],
        succeeded_keys: set[tuple[int, int]],
        detached_preset: ImageGenerationToolPreset,
        default_comfy_client: ComfyUIClient,
        store: ObjectStore,
        cancel_token: asyncio.Event | None = None,
    ) -> tuple[
        dict[tuple[int, int], tuple[dict[str, Any], ComfyUIBackend, RendererSubmission]],
        list[int],
    ]:
        """在无数据库会话状态下确认全部遗留外部请求状态；成功历史复用原 run 与外部 ID。"""

        recoveries: dict[tuple[int, int], tuple[dict[str, Any], ComfyUIBackend, RendererSubmission]] = {}
        confirmed_failed_run_ids: list[int] = []

        for run in unresolved_runs:
            if cancel_token is not None and cancel_token.is_set():
                raise JobCancelledError("Image generation recovery inspection was cancelled")
            if run["provider"] != ImageGenerationProvider.COMFYUI:
                raise AppError("image_generation.batch_recovery_unsupported", status_code=409)
            applied = deepcopy(run["applied_spec"] or {})
            config = applied.get("renderer_config") or {}
            external_request_id = run["external_request_id"]
            if not external_request_id or not config.get("comfy_base_url"):
                raise AppError("image_generation.batch_recovery_unavailable", status_code=409)
            frozen = frozen_preset(detached_preset, applied)
            renderer = ComfyUIBackend(frozen, default_comfy_client, store=store)
            try:
                queue = await asyncio.to_thread(renderer.client.get_queue)
                queued_ids = ComfyUIClient.queued_prompt_ids(queue)
                if external_request_id in queued_ids:
                    raise AppError("image_generation.batch_busy", status_code=409)
                history = await asyncio.to_thread(renderer.client.get_history, external_request_id)
                entry = history.get(external_request_id) if isinstance(history, dict) else None
                execution_error = ComfyUIClient.extract_execution_error(history, external_request_id)
            except AppError:
                raise
            except Exception as exc:
                raise AppError("image_generation.batch_recovery_unavailable", status_code=409) from exc
            if execution_error:
                confirmed_failed_run_ids.append(int(run["id"]))
                continue
            status_obj = entry.get("status") if isinstance(entry, dict) else None
            if (
                not isinstance(status_obj, dict)
                or status_obj.get("completed") is not True
                or status_obj.get("status_str") != "success"
                or not ComfyUIClient.extract_output_images(history, external_request_id)
            ):
                raise AppError("image_generation.batch_recovery_unavailable", status_code=409)
            key = (int(run["page_id"]), int(run["candidate_index"]))
            if key in succeeded_keys:
                continue
            submission = RendererSubmission(
                external_id=external_request_id,
                applied_spec=applied,
                workflow=deepcopy(run["workflow"]) if run["workflow"] is not None else None,
                workflow_hash=run["workflow_hash"],
                degradations=list(run["degradations"] or []),
                seed_applied=bool(run["seed_applied"]),
            )
            previous = recoveries.get(key)
            # 候选可能有多个历史尝试：成功历史优先于失败记录，已部分落图的 run 优先。
            if previous is None or (bool(run["has_images"]), int(run["id"])) > (
                bool(previous[0]["has_images"]),
                int(previous[0]["id"]),
            ):
                recoveries[key] = (run, renderer, submission)

        return recoveries, confirmed_failed_run_ids

    def mark_confirmed_failed_runs(
        self,
        run_ids: list[int],
        *,
        commit: bool = False,
    ) -> None:
        """把经 Provider 历史确认失败的遗留 run 标记为 FAILED（仅落错误码）。"""

        generation_repository = GenerationRepository(self.repository.session)
        for run_id in run_ids:
            generation_repository.update_run(
                run_id=run_id,
                status=GenerationRunStatus.FAILED,
                error_code="image_generation.comfyui_execution_failed",
                clear_error_message=True,
                commit=False,
            )
        if commit:
            self.repository.commit()

    def create_page_task(
        self,
        *,
        project_id: int,
        script_id: int | None,
        batch_task_id: int,
        page_id: int,
        tool_preset_id: int,
        seed_strategy: SeedStrategy,
        candidate_count: int,
        batch_size: int,
        commit: bool = False,
    ) -> int:
        page_task = self.repository.create_generation_task(
            project_id=project_id,
            page_id=page_id,
            batch_size=batch_size,
            status=GenerationTaskStatus.RUNNING,
            script_id=script_id,
            tool_preset_id=tool_preset_id,
            parent_task_id=batch_task_id,
            task_kind=GenerationTaskKind.PAGE,
            seed_strategy=seed_strategy,
            candidate_count=candidate_count,
            commit=commit,
        )
        return page_task.id

    def create_candidate_run(
        self,
        *,
        page_task_id: int,
        batch_task_id: int,
        page_id: int,
        image_spec_id: int,
        detached_preset: ImageGenerationToolPreset,
        candidate_index: int,
        seed: int,
        seed_strategy: SeedStrategy,
        spec_payload: dict[str, Any],
        commit: bool = False,
    ) -> int:
        generation_repository = GenerationRepository(self.repository.session)
        spec_degradations = list(spec_payload.get("warnings") or [])
        run = generation_repository.create_run(
            generation_task_id=page_task_id,
            batch_task_id=batch_task_id,
            page_id=page_id,
            image_spec_id=image_spec_id,
            tool_preset_id=detached_preset.id,
            provider=detached_preset.provider,
            prompt_type=detached_preset.prompt_type,
            candidate_index=candidate_index,
            seed=seed,
            seed_strategy=seed_strategy,
            bindings=detached_preset.bindings or {"schema_version": 1, "bindings": []},
            resolved_assets=self._resolved_assets(spec_payload),
            degradations=spec_degradations,
            applied_spec=spec_payload,
            commit=commit,
        )
        return run.id

    def record_candidate_submitted(
        self,
        *,
        page_task_id: int,
        run_id: int,
        submission: RendererSubmission,
        degradations: list[Any],
        commit: bool = False,
    ) -> None:
        generation_repository = GenerationRepository(self.repository.session)
        generation_repository.update_run(
            run_id=run_id,
            status=GenerationRunStatus.QUEUED,
            external_request_id=submission.external_id,
            seed_applied=submission.seed_applied,
            workflow=submission.workflow,
            workflow_hash=submission.workflow_hash,
            degradations=degradations,
            applied_spec=submission.applied_spec,
            resolved_assets=self._resolved_assets(submission.applied_spec),
            commit=False,
        )
        self.repository.update_generation_task(
            task_id=page_task_id,
            comfy_prompt_id=submission.external_id,
            commit=False,
        )
        generation_repository.update_run(
            run_id=run_id,
            status=GenerationRunStatus.RUNNING,
            commit=False,
        )
        if commit:
            self.repository.commit()

    def complete_candidate_artifacts(
        self,
        *,
        run_id: int,
        page_id: int,
        page_no: int,
        seed: int,
        workflow_name: str,
        submission: RendererSubmission,
        artifacts: list[Any],
        commit: bool = False,
    ) -> list[dict[str, Any]]:
        """校验并写入生成产物到对象存储，去重已落库产物，并把 run 推进到 SUCCEEDED。"""

        if not artifacts:
            raise ValueError(f"Renderer generated no images for page: {page_no}")
        generation_repository = GenerationRepository(self.repository.session)
        run = generation_repository.get_run(run_id)
        if run is None:
            raise ValueError(f"GenerationRun not found: {run_id}")
        page = self.repository.get_comic_page(page_id)
        if page is None:
            raise ValueError(f"ComicPage not found: {page_id}")

        ingest_service = ImageIngestService(self.repository.session, self.store)
        payloads: list[dict[str, Any]] = []
        for index, artifact in enumerate(artifacts, start=1):
            existing_image = next(
                (image for image in run.images if image.artifact_index == index),
                None,
            )
            if existing_image is not None:
                # 任务可能在 image 已提交而 run 尚未成功时中断，重入不重复建图。
                if existing_image.sha256 != hashlib.sha256(artifact.content).hexdigest():
                    raise AppError("image_generation.batch_recovery_unavailable", status_code=409)
                if existing_image.stored_object is None:
                    raise AppError("image_generation.batch_recovery_unavailable", status_code=409)
                try:
                    stored_bytes = self.store.read_bytes(existing_image.stored_object.key)
                except ObjectStorageError as exc:
                    raise AppError(
                        "image_generation.batch_recovery_unavailable",
                        status_code=409,
                    ) from exc
                if hashlib.sha256(stored_bytes).hexdigest() != existing_image.sha256:
                    raise AppError("image_generation.batch_recovery_unavailable", status_code=409)
                payloads.append(self._image_payload(existing_image, page))
                continue

            ingested = ingest_service.ingest(artifact.content)
            image = generation_repository.add_image(
                run_id=run.id,
                page_id=page.id,
                object_id=ingested.stored_object.id,
                seed=seed,
                workflow_name=workflow_name,
                prompt=submission.applied_spec["prompt"]["positive"],
                negative_prompt=submission.applied_spec["prompt"].get("negative", ""),
                sha256=ingested.sha256,
                width=ingested.width,
                height=ingested.height,
                artifact_index=index,
                commit=False,
            )
            payloads.append(self._image_payload(image, page))

        generation_repository.update_run(
            run_id=run.id,
            status=GenerationRunStatus.SUCCEEDED,
            commit=False,
        )
        if commit:
            self.repository.commit()
        return payloads

    def fail_candidate_run(
        self,
        run_id: int,
        exc: Exception,
        *,
        commit: bool = False,
    ) -> str:
        """记录单次候选失败错误码（不落库原文/本地化文案）并返回稳定错误码。"""

        error = app_error_from_exception(exc)
        GenerationRepository(self.repository.session).update_run(
            run_id=run_id,
            status=GenerationRunStatus.FAILED,
            error_code=error.code,
            clear_error_message=True,
            commit=commit,
        )
        return error.code

    def complete_page_task(
        self,
        *,
        page_task_id: int,
        page_id: int,
        commit: bool = False,
    ) -> None:
        self.repository.update_generation_task(
            task_id=page_task_id,
            status=GenerationTaskStatus.SUCCEEDED,
            commit=False,
        )
        self.repository.mark_page_image_ready(page_id, commit=False)
        if commit:
            self.repository.commit()

    def fail_page_task(
        self,
        *,
        page_task_id: int,
        error_code: str,
        commit: bool = False,
    ) -> None:
        self.repository.update_generation_task(
            task_id=page_task_id,
            status=GenerationTaskStatus.FAILED,
            error_code=error_code,
            clear_error_message=True,
            commit=commit,
        )

    def suspend_page_task(
        self,
        *,
        page_task_id: int,
        commit: bool = False,
    ) -> None:
        self.repository.update_generation_task(
            task_id=page_task_id,
            status=GenerationTaskStatus.SUSPENDED,
            clear_error_code=True,
            clear_error_message=True,
            commit=commit,
        )

    def sync_task_status_from_job(
        self,
        batch_task_id: int,
        *,
        status: GenerationTaskStatus,
        error_code: str | None = None,
        previous_status: str | None = None,
        commit: bool = False,
    ) -> GenerationTask | None:
        """由 JobHandler 生命周期钩子同步批次与遗留子任务状态，仅落库错误码。"""

        batch = self.repository.get_generation_task(batch_task_id)
        if batch is None:
            return None
        resolved_status = status
        if status == GenerationTaskStatus.FAILED and error_code in RECOVERY_GUARD_ERROR_CODES:
            # 恢复保护拒绝本次续跑时，保留批次原有的可续跑状态，不误判为新失败。
            resolved_status = (
                GenerationTaskStatus.FAILED
                if previous_status == GenerationTaskStatus.FAILED.value
                else GenerationTaskStatus.SUSPENDED
            )
        self.repository.update_generation_task(
            task_id=batch_task_id,
            status=resolved_status,
            error_code=error_code if resolved_status != GenerationTaskStatus.SUCCEEDED else None,
            clear_error_code=(
                resolved_status in {GenerationTaskStatus.RUNNING, GenerationTaskStatus.SUCCEEDED}
                or error_code is None
            ),
            clear_error_message=True,
            commit=False,
        )
        if resolved_status in {GenerationTaskStatus.SUSPENDED, GenerationTaskStatus.FAILED}:
            child_status = (
                GenerationTaskStatus.SUSPENDED
                if resolved_status == GenerationTaskStatus.SUSPENDED
                else GenerationTaskStatus.FAILED
            )
            for child in self.repository.list_running_child_generation_tasks(batch_task_id):
                self.repository.update_generation_task(
                    task_id=child.id,
                    status=child_status,
                    error_code=error_code,
                    clear_error_code=error_code is None,
                    clear_error_message=True,
                    commit=False,
                )
        if commit:
            self.repository.commit()
        return batch

    def reconcile_interrupted_batch(
        self,
        batch_task_id: int,
        *,
        commit: bool = False,
    ) -> GenerationTask | None:
        """租约超时对账：把批次和运行中页子任务转为 SUSPENDED，保留未完成 run 供续跑恢复。"""

        return self.sync_task_status_from_job(
            batch_task_id,
            status=GenerationTaskStatus.SUSPENDED,
            error_code="image_generation.runtime_interrupted",
            commit=commit,
        )

    # Seed and provenance ---------------------------------------------
    def _structured_seed_pairs(
        self,
        *,
        pages: list[ComicPage],
        generation_repository: GenerationRepository,
        prompt_type: ImagePromptType,
        image_spec_ids_by_page: dict[int, int],
        candidates_per_page: int,
        seed_strategy: SeedStrategy,
        continue_existing: bool,
        batch_task_id: int | None = None,
    ) -> dict[int, list[CandidateSeedPair]]:
        existing_by_page: dict[int, dict[int, int]] = {}
        used_seeds: set[int] = set()
        shared_seeds: dict[int, int] = {}
        for page in pages:
            query = {
                "page_id": page.id,
                "prompt_type": prompt_type,
                "image_spec_id": image_spec_ids_by_page[page.id],
            }
            if batch_task_id is not None:
                query["batch_task_id"] = batch_task_id
            runs = generation_repository.list_successful_runs(
                **query,
            )
            existing_by_page[page.id] = (
                {
                    run.candidate_index: int(run.seed)
                    for run in runs
                    if run.seed is not None
                }
                if continue_existing
                else {}
            )
            for run in runs:
                if run.seed is not None:
                    used_seeds.add(int(run.seed))
                    if continue_existing:
                        shared_seeds.setdefault(run.candidate_index, int(run.seed))
        if seed_strategy == SeedStrategy.SHARED_CANDIDATE:
            for index in range(1, candidates_per_page + 1):
                if index not in shared_seeds:
                    shared_seeds[index] = self._unique_random_seed(used_seeds)
                    used_seeds.add(shared_seeds[index])

        result: dict[int, list[CandidateSeedPair]] = {}
        for page in pages:
            pairs: list[CandidateSeedPair] = []
            existing = existing_by_page[page.id]
            for index in range(1, candidates_per_page + 1):
                if continue_existing and index in existing:
                    continue
                seed = (
                    shared_seeds[index]
                    if seed_strategy == SeedStrategy.SHARED_CANDIDATE
                    else self._unique_random_seed(used_seeds)
                )
                used_seeds.add(seed)
                pairs.append((index, seed))
            result[page.id] = pairs
        return result

    @staticmethod
    def _resolved_assets(value: Any) -> list[dict[str, Any]]:
        """真实顺序只能来自冻结输入清单，历史递归资产列表不能冒充发送记录。"""
        if isinstance(value, dict):
            return list((value.get("reference_inputs") or {}).get("items", []))
        return []

    @staticmethod
    def _unique_random_seed(used_seeds: set[int]) -> int:
        while True:
            seed = random.randint(1, 2_147_483_647)
            if seed not in used_seeds:
                return seed

    # Validation and persistence helpers -----------------------------
    def _normalize_tool_payload(
        self,
        *,
        provider: ImageGenerationProvider,
        capabilities: dict[str, Any] | None,
        bindings: dict[str, Any] | None,
        comfy_base_url: str | None,
        workflow_json: str | None,
        api_base_url: str | None,
        endpoint_path: str | None,
        api_key: str | None,
        model: str | None,
        size: str | None,
        response_format: str | None,
        seed_field_name: str | None,
        negative_prompt_field_name: str | None,
        extra_body_json: str | None,
    ) -> dict[str, Any]:
        capability_model = WorkflowCapabilities.model_validate(
            capabilities or {"features": ["txt2img"], "limits": {}}
        )
        if WorkflowCapability.TXT2IMG not in capability_model.features:
            raise ValueError("Workflow capabilities must include txt2img.")
        binding_payload = bindings or {"schema_version": 1, "bindings": []}

        if provider == ImageGenerationProvider.COMFYUI:
            workflow = self._normalize_workflow_json(
                self._required_text(workflow_json, "Workflow JSON")
            )
            binding_model = WorkflowBindings.model_validate(binding_payload)
            WorkflowCompiler().validate_configuration(
                workflow=workflow,
                capabilities=capability_model,
                bindings=binding_model,
            )
            return {
                "capabilities": capability_model.model_dump(mode="json"),
                "bindings": binding_model.model_dump(mode="json"),
                "comfy_base_url": self._optional_text(comfy_base_url),
                "workflow": workflow,
                "api_base_url": None,
                "endpoint_path": None,
                "api_key": None,
                "model": None,
                "size": None,
                "response_format": None,
                "seed_field_name": None,
                "negative_prompt_field_name": None,
                "extra_body": None,
            }

        if provider == ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE:
            custom_fields = [field.strip() for field in (seed_field_name, negative_prompt_field_name) if field and field.strip()]
            reserved_fields = {"model", "prompt", "n", "size", "response_format", capability_model.reference_images.image_field_name}
            if len(custom_fields) != len(set(custom_fields)) or set(custom_fields).intersection(reserved_fields):
                raise AppError("reference.input.configuration_invalid")
            extra_body = None
            if self._optional_text(extra_body_json):
                extra_body = self._normalize_extra_body_json(extra_body_json or "")
            return {
                "capabilities": capability_model.model_dump(mode="json"),
                "bindings": WorkflowBindings.model_validate(binding_payload).model_dump(mode="json"),
                "comfy_base_url": None,
                "workflow": None,
                "api_base_url": self._required_text(api_base_url, "Image API base URL"),
                "endpoint_path": self._optional_text(endpoint_path) or "/images/generations",
                "api_key": self._optional_text(api_key),
                # 具体模型只属于 provider 工具，不进入项目、ImageSpec 或视觉资产。
                "model": self._required_text(model, "Image API model"),
                "size": self._optional_text(size) or "1024x1024",
                "response_format": self._optional_text(response_format) or "b64_json",
                "seed_field_name": self._optional_text(seed_field_name),
                "negative_prompt_field_name": self._optional_text(
                    negative_prompt_field_name
                ),
                "extra_body": extra_body,
            }
        if provider == ImageGenerationProvider.GEMINI_GENERATE_CONTENT:
            extra_body = None
            if self._optional_text(extra_body_json):
                extra_body = self._normalize_extra_body_json(extra_body_json or "")
                if "contents" in extra_body:
                    raise AppError("reference.input.configuration_invalid")
            return {
                "capabilities": capability_model.model_dump(mode="json"),
                "bindings": WorkflowBindings.model_validate(binding_payload).model_dump(mode="json"),
                "comfy_base_url": None,
                "workflow": None,
                "api_base_url": self._required_text(api_base_url, "Image API base URL"),
                "endpoint_path": self._optional_text(endpoint_path) or "/models/{model}:generateContent",
                "api_key": self._optional_text(api_key),
                # 具体模型只属于 provider 工具，不进入项目、ImageSpec 或视觉资产。
                "model": self._required_text(model, "Image API model"),
                "size": self._optional_text(size) or "1024x1024",
                "response_format": self._optional_text(response_format) or "b64_json",
                "seed_field_name": self._optional_text(seed_field_name),
                "negative_prompt_field_name": self._optional_text(
                    negative_prompt_field_name
                ),
                "extra_body": extra_body,
            }
        raise ValueError(f"Unsupported image generation provider: {provider.value}")

    def _ensure_generation_tool_ready(self, preset: ImageGenerationToolPreset) -> None:
        tool_params = {"tool_preset_id": preset.id} if preset.id is not None else {}
        if preset.provider == ImageGenerationProvider.COMFYUI:
            if not isinstance(preset.workflow, dict) or not preset.workflow:
                raise AppError(
                    code="image_generation.workflow_json_object_required",
                    status_code=400,
                    params=tool_params,
                    debug_message="Workflow JSON is required for ComfyUI image generation.",
                )
            # seed 可不绑定；未绑定时编译器会记录降级。
            return
        if preset.provider in {
            ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
            ImageGenerationProvider.GEMINI_GENERATE_CONTENT,
        }:
            if not (preset.api_base_url or "").strip():
                raise AppError(
                    code="common.required_text",
                    status_code=400,
                    params={"field": "Image API base URL", **tool_params},
                    debug_message="Image API base URL cannot be empty.",
                )
            if not (preset.model or "").strip():
                raise AppError(
                    code="common.required_text",
                    status_code=400,
                    params={"field": "Image API model", **tool_params},
                    debug_message="Image API model cannot be empty.",
                )
            return
        raise ValueError(
            f"Unsupported image generation provider: {preset.provider.value}"
        )

    def _get_tool_preset(self, preset_id: int) -> ImageGenerationToolPreset:
        preset = self.repository.get_image_generation_tool_preset(preset_id)
        if preset is None:
            raise AppError(
                code="image_generation.workflow_not_found",
                status_code=404,
                params={"tool_preset_id": preset_id},
                debug_message=f"ImageGenerationToolPreset not found: {preset_id}",
            )
        return preset

    def _get_script(self, script_id: int) -> ComicScript:
        script = self.repository.get_script(script_id)
        if script is None:
            raise AppError(
                code="script.not_found",
                status_code=404,
                debug_message=f"ComicScript not found: {script_id}",
            )
        if script.plan_status != ScriptPlanStatus.CONFIRMED:
            raise AppError(
                "script.plan_not_confirmed",
                status_code=409,
                debug_message=f"ComicScript {script_id} plan is not confirmed.",
            )
        return script

    @staticmethod
    def _ensure_pages_reviewed(pages: list[ComicPage]) -> None:
        """出图只校验本次请求页，避免一处人工修订阻塞其它已审查页面。"""

        unreviewed_page_nos = [
            page.page_no
            for page in pages
            if page.script_review_status != PageScriptReviewStatus.PASSED
        ]
        if not unreviewed_page_nos:
            return
        page_list = ", ".join(str(page_no) for page_no in unreviewed_page_nos)
        raise AppError(
            "script.pages_not_reviewed",
            status_code=409,
            params={"pages": page_list},
            debug_message=f"Image generation requested unreviewed pages: {page_list}.",
        )

    def _get_page(self, page_id: int) -> ComicPage:
        page = self.repository.get_comic_page(page_id)
        if page is None:
            raise ValueError(f"ComicPage not found: {page_id}")
        return page

    @staticmethod
    def _normalize_workflow_json(value: str) -> dict[str, Any]:
        try:
            workflow = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Workflow JSON is invalid: {exc}") from exc
        if not isinstance(workflow, dict):
            raise ValueError("Workflow JSON must be an object.")
        return workflow

    @staticmethod
    def _normalize_extra_body_json(value: str) -> dict[str, Any]:
        try:
            payload = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Extra body JSON is invalid: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError("Extra body JSON must be an object.")
        return payload

    @staticmethod
    def _image_payload(image: ComicImage, page: ComicPage) -> dict[str, Any]:
        return {
            "id": image.id,
            "page_id": image.page_id,
            "generation_run_id": image.generation_run_id,
            "artifact_index": image.artifact_index,
            "page_no": page.page_no,
            "object_id": image.object_id,
            "object_url": object_url(image.object_id) or "",
            "seed": image.seed,
            "workflow_name": image.workflow_name,
            "prompt": image.prompt,
            "negative_prompt": image.negative_prompt,
            "score": image.score,
            "sha256": image.sha256,
            "width": image.width,
            "height": image.height,
            "is_selected": image.is_selected,
            "created_at": image.created_at.isoformat(),
        }

    @staticmethod
    def _required_text(value: str | None, field_name: str) -> str:
        normalized = (value or "").strip()
        if not normalized:
            raise ValueError(f"{field_name} cannot be empty.")
        return normalized

    @staticmethod
    def _optional_text(value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None
