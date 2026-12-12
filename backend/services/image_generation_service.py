import asyncio
from contextlib import aclosing
from datetime import timedelta
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import random
from typing import Any, AsyncIterator

from PIL import Image

from backend.config import get_settings
from backend.i18n.errors import AppError, app_error_from_exception
from backend.models.comic import (
    ComicImage,
    ComicPage,
    GenerationRun,
    GenerationTask,
    ImageGenerationToolPreset,
    ImageSpec,
    ScriptGenerationTask,
)
from backend.models.enums import (
    GenerationMode,
    GenerationRunStatus,
    GenerationTaskKind,
    GenerationTaskStatus,
    ImageGenerationProvider,
    ImagePromptType,
    PageScriptReviewStatus,
    ScriptGenerationTaskStatus,
    SeedStrategy,
    WorkflowCapability,
)
from backend.models.time import utc_now
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.generation_repository import GenerationRepository
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.services.image_spec_service import ImageSpecService
from backend.services.renderer_backends import ComfyUIBackend, RendererSubmission, backend_for_preset
from backend.services.reference_inputs import prepare_renderer_spec, validate_renderer_spec, frozen_preset
from backend.services.reference_render_size import supports_reference_size
from backend.services.task_runtime import (
    RuntimeTaskType, ZOMBIE_TIMEOUT_SECONDS, running_task_registry,
)
from backend.services.workflow_compiler import (
    WorkflowBindings,
    WorkflowCapabilities,
    WorkflowCompiler,
)
from backend.tools.comfyui_client import ComfyUIClient
from backend.utils.json_utils import canonical_json


CandidateSeedPair = tuple[int, int]


class ImageGenerationService:
    """模型无关图片生成编排：工具按 Prompt 类型消费 ImageSpec。"""

    def __init__(
        self,
        repository: ComicRepository,
        *,
        comfy_client: ComfyUIClient | None = None,
        output_dir: str | Path = "outputs",
    ):
        self.repository = repository
        self.comfy_client = comfy_client or ComfyUIClient(
            get_settings().comfyui_base_url
        )
        self.output_dir = Path(output_dir)

    # Tool presets -----------------------------------------------------
    def list_tool_presets(self) -> list[ImageGenerationToolPreset]:
        return self.repository.list_image_generation_tool_presets()

    def list_workflow_presets(self) -> list[ImageGenerationToolPreset]:
        """兼容旧路由名称；返回 ComfyUI provider 的工具。"""

        return self.repository.list_comfy_workflow_presets()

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
        positive_node_id: str | None = None,
        positive_input_name: str | None = "text",
        negative_node_id: str | None = None,
        negative_input_name: str | None = None,
        seed_node_id: str | None = None,
        seed_input_name: str | None = None,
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
            positive_node_id=positive_node_id,
            positive_input_name=positive_input_name,
            negative_node_id=negative_node_id,
            negative_input_name=negative_input_name,
            seed_node_id=seed_node_id,
            seed_input_name=seed_input_name,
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
        positive_node_id: str | None = None,
        positive_input_name: str | None = "text",
        negative_node_id: str | None = None,
        negative_input_name: str | None = None,
        seed_node_id: str | None = None,
        seed_input_name: str | None = None,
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
            positive_node_id=positive_node_id,
            positive_input_name=positive_input_name,
            negative_node_id=negative_node_id,
            negative_input_name=negative_input_name,
            seed_node_id=seed_node_id,
            seed_input_name=seed_input_name,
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

    def create_workflow_preset(self, **kwargs) -> ImageGenerationToolPreset:
        kwargs.pop("provider", None)
        return self.create_tool_preset(
            provider=ImageGenerationProvider.COMFYUI,
            **kwargs,
        )

    def update_workflow_preset(
        self,
        *,
        preset_id: int,
        **kwargs,
    ) -> ImageGenerationToolPreset:
        kwargs.pop("provider", None)
        return self.update_tool_preset(
            preset_id=preset_id,
            provider=ImageGenerationProvider.COMFYUI,
            **kwargs,
        )

    def delete_workflow_preset(self, preset_id: int) -> None:
        self.repository.delete_comfy_workflow_preset(preset_id)

    # Public generation API -------------------------------------------
    def list_script_task_pages(self, task_id: int) -> list[ComicPage]:
        task = self.repository.get_script_task(task_id)
        if task is None:
            raise ValueError(f"ScriptGenerationTask not found: {task_id}")
        return self.repository.list_script_task_pages(task_id)

    def suspend_generation_task(self, task_id: int) -> GenerationTask:
        return self.repository.suspend_generation_task(task_id)

    async def stream_generate_for_script_task(
        self,
        *,
        task_id: int,
        tool_preset_id: int,
        poll_interval_seconds: float = 2.0,
        wait_timeout_seconds: float = 600.0,
        candidates_per_page: int = 1,
        generation_mode: GenerationMode = GenerationMode.PREVIEW,
        seed_strategy: SeedStrategy = SeedStrategy.PER_PAGE,
        page_ids: list[int] | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        generation_mode = GenerationMode.PREVIEW
        script_task = self._get_script_task(task_id)
        pages = self._requested_pages(task_id, page_ids)
        preset = self._get_tool_preset(tool_preset_id)
        async with aclosing(self._stream_generate_pages(
            script_task=script_task,
            pages=pages,
            preset=preset,
            candidates_per_page=candidates_per_page,
            poll_interval_seconds=poll_interval_seconds,
            wait_timeout_seconds=wait_timeout_seconds,
            generation_mode=generation_mode,
            seed_strategy=seed_strategy,
            existing_batch_task=None,
            render_size={"width": width, "height": height} if width is not None and height is not None else None,
        )) as stream:
            async for event, payload in stream:
                yield event, payload

    def _requested_pages(self, task_id: int, page_ids: list[int] | None) -> list[ComicPage]:
        """仅允许本任务的页面，并保持脚本顺序，避免勾选顺序影响冻结输入。"""

        pages = self.repository.list_script_task_pages(task_id)
        if page_ids is not None:
            requested = set(page_ids)
            if not requested or not requested.issubset({page.id for page in pages}):
                raise AppError("image_generation.page_scope_invalid", status_code=422)
            pages = [page for page in pages if page.id in requested]
        if not pages:
            raise AppError("image_generation.page_scope_invalid", status_code=422)
        return sorted(pages, key=lambda page: (page.page_no, page.id))

    async def stream_continue_for_script_task(
        self,
        *,
        task_id: int,
        tool_preset_id: int,
        poll_interval_seconds: float = 2.0,
        wait_timeout_seconds: float = 600.0,
        candidates_per_page: int = 1,
        generation_mode: GenerationMode = GenerationMode.PREVIEW,
        seed_strategy: SeedStrategy = SeedStrategy.PER_PAGE,
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """兼容旧入口：只继续该脚本任务最近的新式批次，不再跨历史运行拼接。"""

        batches = self.repository.list_generation_batches(task_id)
        if not batches:
            raise ValueError(
                "No trackable generation batch exists for this script task; start a new batch."
            )
        async with aclosing(self.stream_continue_for_batch(
            batch_task_id=batches[0].id,
            tool_preset_id=tool_preset_id,
            poll_interval_seconds=poll_interval_seconds,
            wait_timeout_seconds=wait_timeout_seconds,
            candidates_per_page=candidates_per_page,
            generation_mode=generation_mode,
            seed_strategy=seed_strategy,
        )) as stream:
            async for event, payload in stream:
                yield event, payload

    async def stream_continue_for_batch(
        self,
        *,
        batch_task_id: int,
        tool_preset_id: int,
        poll_interval_seconds: float = 2.0,
        wait_timeout_seconds: float = 600.0,
        candidates_per_page: int = 1,
        generation_mode: GenerationMode = GenerationMode.PREVIEW,
        seed_strategy: SeedStrategy = SeedStrategy.PER_PAGE,
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """在原批次内补齐缺失页面/候选，保持候选轨道身份稳定。"""

        batch_task = self.repository.get_generation_batch(batch_task_id)
        if batch_task is None or batch_task.script_task_id is None:
            raise AppError(
                code="image_generation.batch_not_found",
                status_code=404,
                debug_message=f"Generation batch not found: {batch_task_id}",
            )
        # 续跑始终沿用历史批次模式，不能由已移除的客户端偏好改变冻结输入。
        generation_mode = batch_task.generation_mode or GenerationMode.PREVIEW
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
        self._ensure_batch_idle(batch_task)
        if not running_task_registry.try_register(RuntimeTaskType.GENERATION_TASK, batch_task.id):
            raise AppError("image_generation.batch_busy", status_code=409)
        try:
            script_task = self._get_script_task(batch_task.script_task_id)
            async with aclosing(self._stream_generate_pages(
                script_task=script_task,
                pages=self.repository.list_script_task_pages(script_task.id),
                preset=self._get_tool_preset(tool_preset_id),
                candidates_per_page=candidates_per_page,
                poll_interval_seconds=poll_interval_seconds,
                wait_timeout_seconds=wait_timeout_seconds,
                generation_mode=generation_mode,
                seed_strategy=seed_strategy,
                existing_batch_task=batch_task,
            )) as stream:
                async for event, payload in stream:
                    yield event, payload
        finally:
            # 领取后即使预检查失败、取消或 SSE 提前关闭，也必须由领取者释放。
            running_task_registry.unregister(RuntimeTaskType.GENERATION_TASK, batch_task.id)

    def _ensure_batch_idle(self, batch_task: GenerationTask) -> None:
        """暂停仅停止后续页；仍在执行的页面及新鲜心跳必须阻挡继续请求。"""

        self.repository.expire_all()
        active_ids = running_task_registry.snapshot_ids()[1]
        stale_before = utc_now() - timedelta(seconds=ZOMBIE_TIMEOUT_SECONDS)
        for task in [batch_task, *batch_task.child_tasks]:
            if task.id in active_ids or (
                task.status == GenerationTaskStatus.RUNNING
                and task.heartbeat_at is not None
                and task.heartbeat_at >= stale_before
            ):
                raise AppError("image_generation.batch_busy", status_code=409)
        # 心跳超时只说明本地执行者失联；外部请求是否结束还须查询 Provider。

    async def _prepare_batch_recoveries(
        self, batch_task_id: int, preset: ImageGenerationToolPreset,
    ) -> dict[tuple[int, int], tuple[GenerationRun, ComfyUIBackend, RendererSubmission]]:
        """先确认全部遗留请求状态，再允许提交；成功历史复用原 run 与外部 ID。"""

        repository = GenerationRepository(self.repository.session)
        runs = repository.list_batch_runs(batch_task_id)
        succeeded = {(run.page_id, run.candidate_index) for run in runs if run.status == GenerationRunStatus.SUCCEEDED}
        recoveries = {}
        failed = []
        for run in runs:
            if run.status == GenerationRunStatus.SUCCEEDED:
                continue
            if run.status == GenerationRunStatus.FAILED and (
                not run.external_request_id or run.error_code == "image_generation.comfyui_execution_failed"
            ):
                continue
            if run.provider != ImageGenerationProvider.COMFYUI:
                raise AppError("image_generation.batch_recovery_unsupported", status_code=409)
            applied = json.loads(run.applied_spec_json)
            config = applied.get("renderer_config") or {}
            if not run.external_request_id or not config.get("comfy_base_url"):
                raise AppError("image_generation.batch_recovery_unavailable", status_code=409)
            frozen = frozen_preset(preset, applied)
            renderer = ComfyUIBackend(frozen, self.comfy_client)
            try:
                queue = await asyncio.to_thread(renderer.client.get_queue)
                queued_ids = ComfyUIClient.queued_prompt_ids(queue)
                if run.external_request_id in queued_ids:
                    raise AppError("image_generation.batch_busy", status_code=409)
                history = await asyncio.to_thread(renderer.client.get_history, run.external_request_id)
                entry = history.get(run.external_request_id) if isinstance(history, dict) else None
                execution_error = ComfyUIClient.extract_execution_error(history, run.external_request_id)
            except AppError:
                raise
            except Exception as exc:
                raise AppError("image_generation.batch_recovery_unavailable", status_code=409) from exc
            if execution_error:
                failed.append((run, execution_error))
                continue
            status = entry.get("status") if isinstance(entry, dict) else None
            if (
                not isinstance(status, dict) or status.get("completed") is not True
                or status.get("status_str") != "success"
                or not ComfyUIClient.extract_output_images(history, run.external_request_id)
            ):
                raise AppError("image_generation.batch_recovery_unavailable", status_code=409)
            key = (run.page_id, run.candidate_index)
            if key in succeeded:
                continue
            submission = RendererSubmission(
                external_id=run.external_request_id, applied_spec=applied,
                workflow=json.loads(run.workflow_json) if run.workflow_json else None,
                workflow_hash=run.workflow_hash, degradations=json.loads(run.degradation_json or "[]"),
                seed_applied=bool(run.seed_applied),
            )
            previous = recoveries.get(key)
            # 候选可能有多个历史尝试：成功历史优先于失败记录，已部分落图的 run 优先。
            if previous is None or (bool(run.images), run.id) > (bool(previous[0].images), previous[0].id):
                recoveries[key] = (run, renderer, submission)
        for run, error in failed:
            repository.update_run(
                run_id=run.id, status=GenerationRunStatus.FAILED,
                error_code="image_generation.comfyui_execution_failed", error_message=error,
            )
        return recoveries

    async def stream_generate_for_page(
        self,
        *,
        page_id: int,
        tool_preset_id: int,
        poll_interval_seconds: float = 2.0,
        wait_timeout_seconds: float = 600.0,
        candidates_per_page: int = 1,
        generation_mode: GenerationMode = GenerationMode.PREVIEW,
        seed_strategy: SeedStrategy = SeedStrategy.PER_PAGE,
        width: int | None = None,
        height: int | None = None,
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        generation_mode = GenerationMode.PREVIEW
        page = self._get_page(page_id)
        if page.section is None:
            raise ValueError(f"ComicPage has no script task: {page_id}")
        script_task = self._get_script_task(page.section.task_id)
        preset = self._get_tool_preset(tool_preset_id)
        async with aclosing(self._stream_generate_pages(
            script_task=script_task,
            pages=[page],
            preset=preset,
            candidates_per_page=candidates_per_page,
            poll_interval_seconds=poll_interval_seconds,
            wait_timeout_seconds=wait_timeout_seconds,
            generation_mode=generation_mode,
            seed_strategy=seed_strategy,
            existing_batch_task=None,
            render_size={"width": width, "height": height} if width is not None and height is not None else None,
        )) as stream:
            async for event, payload in stream:
                yield event, payload

    def select_image(self, *, page_id: int, image_id: int) -> ComicPage:
        return self.repository.select_image(page_id=page_id, image_id=image_id)

    # Structured generation ------------------------------------------
    async def _stream_generate_pages(
        self,
        *,
        script_task: ScriptGenerationTask,
        pages: list[ComicPage],
        preset: ImageGenerationToolPreset,
        candidates_per_page: int,
        poll_interval_seconds: float,
        wait_timeout_seconds: float,
        generation_mode: GenerationMode,
        seed_strategy: SeedStrategy,
        existing_batch_task: GenerationTask | None,
        render_size: dict[str, int] | None = None,
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """按工具 Prompt 类型读取最新规格，并为每个候选保存完整运行记录。"""

        frozen_batch = json.loads(existing_batch_task.input_snapshot_json) if existing_batch_task and existing_batch_task.input_snapshot_json else None
        if frozen_batch and frozen_batch.get("pages"):
            preset = frozen_preset(preset, next(iter(frozen_batch["pages"].values()))["spec"])
            pages = [self.repository.get_comic_page(int(page_id)) for page_id in frozen_batch["pages"]]
            if any(page is None for page in pages):
                raise AppError("image_generation.page_not_found", status_code=404)
            # 规范 JSON 会按字符串键排序，不能把 "10" 排在 "2" 前的顺序用作续跑页序。
            # 新批次冻结初始顺序；旧快照只回退到页码排序，不读取新的页面集合。
            page_order = frozen_batch.get("page_order")
            if page_order:
                order_indexes = {int(page_id): index for index, page_id in enumerate(page_order)}
                pages.sort(key=lambda page: (order_indexes.get(page.id, len(order_indexes)), page.page_no, page.id))
            else:
                pages.sort(key=lambda page: (page.page_no, page.id))
        else:
            self._ensure_pages_reviewed(pages)
        self._ensure_generation_tool_ready(preset)
        generation_repository = GenerationRepository(self.repository.session)
        spec_service = ImageSpecService(ImageSpecRepository(self.repository.session))
        current_context_hashes = {} if frozen_batch else spec_service.current_page_context_hashes(
            script_task.id, page_ids=[page.id for page in pages],
        )
        page_specs: dict[int, ImageSpec] = {}
        for page in pages:
            saved_page = (frozen_batch or {}).get("pages", {}).get(str(page.id))
            spec = self.repository.get_image_spec(saved_page["image_spec_id"]) if saved_page else generation_repository.latest_spec_for_page(
                page_id=page.id,
                prompt_type=preset.prompt_type,
                generation_mode=generation_mode,
            )
            if spec is None:
                raise ValueError(
                    f"ImageSpec not found for page {page.page_no}, prompt type "
                    f"{preset.prompt_type.value}, mode {generation_mode.value}."
                )
            if not saved_page and not spec_service.page_context_is_current(spec.snapshot, current_context_hashes[page.id]):
                raise ValueError(f"ImageSpec is stale for page: {page.page_no}")
            if not saved_page and spec.source_hash != spec_service.current_image_spec_source_hash(spec):
                raise ValueError(f"ImageSpec is stale for page: {page.page_no}")
            page_specs[page.id] = spec

        continue_existing = existing_batch_task is not None
        page_seed_pairs = self._structured_seed_pairs(
            pages=pages,
            generation_repository=generation_repository,
            prompt_type=preset.prompt_type,
            generation_mode=generation_mode,
            image_spec_ids_by_page={page_id: spec.id for page_id, spec in page_specs.items()},
            candidates_per_page=candidates_per_page,
            seed_strategy=seed_strategy,
            continue_existing=continue_existing,
            batch_task_id=(existing_batch_task.id if existing_batch_task else None),
        )
        if frozen_batch:
            successful = {(run.page_id, run.candidate_index) for run in generation_repository.list_batch_runs(existing_batch_task.id) if run.status == GenerationRunStatus.SUCCEEDED}
            page_seed_pairs = {int(page_id): [(int(index), int(seed)) for index, seed in saved["seeds"] if (int(page_id), int(index)) not in successful] for page_id, saved in frozen_batch["pages"].items()}
        prepared_pages: dict[int, dict[str, Any]] = {}
        for page in pages:
            saved_page = (frozen_batch or {}).get("pages", {}).get(str(page.id))
            spec = saved_page["spec"] if saved_page else json.loads(page_specs[page.id].spec_json)
            if not saved_page and render_size:
                # 新批次的漫画尺寸独立于参考原图；续跑只能使用原冻结尺寸。
                if not supports_reference_size(preset):
                    raise AppError("reference.size_unsupported", status_code=422)
                spec["render"] = {**(spec.get("render") or {}), **render_size}
            prepared = prepare_renderer_spec(spec, preset, generation_mode)
            if not saved_page and render_size and preset.provider == ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE:
                prepared["renderer_config"]["size"] = f"{render_size['width']}x{render_size['height']}"
            validate_renderer_spec(prepared, preset, generation_mode)
            prepared_pages[page.id] = prepared
        recoveries = (
            await self._prepare_batch_recoveries(existing_batch_task.id, preset)
            if existing_batch_task is not None else {}
        )
        pages_to_generate = [page for page in pages if page_seed_pairs.get(page.id)]
        batch_size = sum(len(page_seed_pairs[page.id]) for page in pages_to_generate)
        batch_task = existing_batch_task or self.repository.create_generation_task(
            project_id=script_task.project_id,
            page_id=pages[0].id if len(pages) == 1 else None,
            batch_size=batch_size,
            script_task_id=script_task.id,
            tool_preset_id=preset.id,
            task_kind=GenerationTaskKind.BATCH,
            generation_mode=generation_mode,
            seed_strategy=seed_strategy,
            candidate_count=candidates_per_page,
        )
        if not frozen_batch:
            self.repository.save_generation_task_snapshot(
                batch_task,
                canonical_json({"schema_version": 1, "page_order": [page.id for page in pages], "pages": {str(page.id): {"image_spec_id": page_specs[page.id].id, "spec": prepared_pages[page.id], "seeds": page_seed_pairs[page.id]} for page in pages}}),
            )
        batch_task = self.repository.update_generation_task(
            task_id=batch_task.id,
            status=GenerationTaskStatus.RUNNING,
        )
        if existing_batch_task is None:
            running_task_registry.register(RuntimeTaskType.GENERATION_TASK, batch_task.id)
        succeeded = 0
        failed = 0
        completed = 0
        try:
            renderer = backend_for_preset(
                preset,
                default_comfy_client=self.comfy_client,
            )
            yield "start", {
                "task_id": batch_task.id,
                "script_task_id": script_task.id,
                "total": len(pages_to_generate),
                "batch_size": batch_size,
                "generation_mode": generation_mode.value,
                "seed_strategy": seed_strategy.value,
                "provider": preset.provider.value,
                "prompt_type": preset.prompt_type.value,
                "status": batch_task.status.value,
            }
            if not pages_to_generate:
                batch_task = self.repository.update_generation_task(
                    task_id=batch_task.id,
                    status=GenerationTaskStatus.SUCCEEDED,
                )
                yield "done", {
                    "task_id": batch_task.id,
                    "status": batch_task.status.value,
                    "total": 0,
                    "succeeded": 0,
                    "failed": 0,
                }
                return

            for page in pages_to_generate:
                if self._is_suspended(batch_task.id):
                    yield "suspended", {
                        "task_id": batch_task.id,
                        "status": GenerationTaskStatus.SUSPENDED.value,
                    }
                    return
                spec = page_specs[page.id]
                page_task = self.repository.create_generation_task(
                    project_id=script_task.project_id,
                    page_id=page.id,
                    batch_size=len(page_seed_pairs[page.id]),
                    script_task_id=script_task.id,
                    tool_preset_id=preset.id,
                    parent_task_id=batch_task.id,
                    task_kind=GenerationTaskKind.PAGE,
                    generation_mode=generation_mode,
                    seed_strategy=seed_strategy,
                    candidate_count=candidates_per_page,
                )
                page_task = self.repository.update_generation_task(
                    task_id=page_task.id,
                    status=GenerationTaskStatus.RUNNING,
                )
                running_task_registry.register(
                    RuntimeTaskType.GENERATION_TASK,
                    page_task.id,
                )
                page_failed = False
                try:
                    yield "page_task", {
                        "task_id": batch_task.id,
                        "page_task_id": page_task.id,
                        "page_id": page.id,
                        "page_no": page.page_no,
                        "image_spec_id": spec.id,
                        "candidate_count": len(page_seed_pairs[page.id]),
                        "status": page_task.status.value,
                    }
                    for candidate_index, seed in page_seed_pairs[page.id]:
                        spec_payload = prepared_pages[page.id]
                        spec_degradations = list(spec_payload.get("warnings") or [])
                        recovery = recoveries.get((page.id, candidate_index))
                        run = recovery[0] if recovery else generation_repository.create_run(
                            generation_task_id=page_task.id,
                            batch_task_id=batch_task.id,
                            page_id=page.id,
                            image_spec_id=spec.id,
                            tool_preset_id=preset.id,
                            provider=preset.provider,
                            prompt_type=preset.prompt_type,
                            candidate_index=candidate_index,
                            seed=seed,
                            seed_strategy=seed_strategy,
                            generation_mode=generation_mode,
                            bindings_json=preset.bindings_json,
                            resolved_assets_json=canonical_json(
                                self._resolved_assets(spec_payload)
                            ),
                            degradation_json=canonical_json(spec_degradations),
                            applied_spec_json=canonical_json(spec_payload),
                        )
                        try:
                            if recovery:
                                _, candidate_renderer, submission = recovery
                                seed = int(run.seed)
                            else:
                                candidate_renderer = renderer
                                submission = await candidate_renderer.submit(
                                    spec=spec_payload, seed=seed, mode=generation_mode,
                                )
                            degradations = submission.degradations if recovery else spec_degradations + submission.degradations
                            generation_repository.update_run(
                                run_id=run.id,
                                status=GenerationRunStatus.QUEUED,
                                external_request_id=submission.external_id,
                                seed_applied=submission.seed_applied,
                                workflow_json=(
                                    canonical_json(submission.workflow)
                                    if submission.workflow is not None
                                    else None
                                ),
                                workflow_hash=submission.workflow_hash,
                                degradation_json=canonical_json(degradations),
                                applied_spec_json=canonical_json(submission.applied_spec),
                                resolved_assets_json=canonical_json(self._resolved_assets(submission.applied_spec)),
                            )
                            self.repository.update_generation_task(
                                task_id=page_task.id,
                                comfy_prompt_id=submission.external_id,
                            )
                            yield "queued", {
                                "task_id": batch_task.id,
                                "page_task_id": page_task.id,
                                "generation_run_id": run.id,
                                "page_id": page.id,
                                "page_no": page.page_no,
                                "external_request_id": submission.external_id,
                                "candidate_index": candidate_index,
                                "seed": seed,
                                "seed_applied": submission.seed_applied,
                                "degradations": degradations,
                            }
                            generation_repository.update_run(
                                run_id=run.id,
                                status=GenerationRunStatus.RUNNING,
                            )
                            artifacts = await candidate_renderer.wait(
                                submission,
                                poll_interval_seconds=poll_interval_seconds,
                                timeout_seconds=wait_timeout_seconds,
                            )
                            if not artifacts:
                                raise ValueError(
                                    f"Renderer generated no images for page: {page.page_no}"
                                )
                            for index, artifact in enumerate(artifacts, start=1):
                                existing_image = next((image for image in run.images if image.artifact_index == index), None)
                                if existing_image is not None:
                                    # SSE 可能在 image 已提交而 run 尚未成功时断开，重入不重复建图。
                                    if existing_image.sha256 != hashlib.sha256(artifact.content).hexdigest():
                                        raise AppError("image_generation.batch_recovery_unavailable", status_code=409)
                                    if not existing_image.local_path or not Path(existing_image.local_path).is_file():
                                        raise AppError("image_generation.batch_recovery_unavailable", status_code=409)
                                    if hashlib.sha256(Path(existing_image.local_path).read_bytes()).hexdigest() != existing_image.sha256:
                                        raise AppError("image_generation.batch_recovery_unavailable", status_code=409)
                                    yield "image", self._image_payload(existing_image, page)
                                    continue
                                local_path = self._save_image_file(
                                    project_id=page.project_id,
                                    page_no=page.page_no,
                                    request_id=submission.external_id,
                                    index=index,
                                    filename=artifact.filename,
                                    content=artifact.content,
                                )
                                sha256, width, height = self._image_metadata(artifact.content)
                                image = generation_repository.add_image(
                                    run_id=run.id,
                                    page_id=page.id,
                                    local_path=str(local_path),
                                    seed=seed,
                                    workflow_name=preset.name,
                                    prompt=submission.applied_spec["prompt"]["positive"],
                                    negative_prompt=submission.applied_spec["prompt"].get("negative", ""),
                                    sha256=sha256,
                                    width=width,
                                    height=height,
                                    artifact_index=index,
                                )
                                yield "image", self._image_payload(image, page)
                            generation_repository.update_run(
                                run_id=run.id,
                                status=GenerationRunStatus.SUCCEEDED,
                            )
                        except Exception as exc:
                            generation_repository.update_run(
                                run_id=run.id,
                                status=GenerationRunStatus.FAILED,
                                error_code=app_error_from_exception(exc).code,
                                error_message=str(exc),
                            )
                            raise
                    self.repository.update_generation_task(
                        task_id=page_task.id,
                        status=GenerationTaskStatus.SUCCEEDED,
                    )
                    self.repository.mark_page_image_ready(page.id)
                    succeeded += 1
                    yield "page_done", {
                        "task_id": batch_task.id,
                        "page_task_id": page_task.id,
                        "page_id": page.id,
                        "page_no": page.page_no,
                        "status": GenerationTaskStatus.SUCCEEDED.value,
                    }
                except Exception as exc:  # noqa: BLE001 - 单页失败后继续其余页面
                    page_failed = True
                    self.repository.update_generation_task(
                        task_id=page_task.id,
                        status=GenerationTaskStatus.FAILED,
                        error_message=str(exc),
                    )
                    failed += 1
                    yield "error", {
                        "task_id": batch_task.id,
                        "page_task_id": page_task.id,
                        "page_id": page.id,
                        "page_no": page.page_no,
                        "code": app_error_from_exception(exc).code,
                    }
                finally:
                    running_task_registry.unregister(
                        RuntimeTaskType.GENERATION_TASK,
                        page_task.id,
                    )
                completed += 1
                yield "progress", {
                    "task_id": batch_task.id,
                    "completed": completed,
                    "succeeded": succeeded,
                    "failed": failed,
                    "total": len(pages_to_generate),
                }
                if page_failed and len(pages_to_generate) == 1:
                    self.repository.update_generation_task(
                        task_id=batch_task.id,
                        status=GenerationTaskStatus.FAILED,
                    )

            final_status = (
                GenerationTaskStatus.FAILED
                # 部分失败也必须保留继续入口；成功候选已落库，续跑会跳过它们。
                if failed > 0
                else GenerationTaskStatus.SUCCEEDED
            )
            batch_task = self.repository.update_generation_task(
                task_id=batch_task.id,
                status=final_status,
            )
            yield "done", {
                "task_id": batch_task.id,
                "status": batch_task.status.value,
                "total": len(pages_to_generate),
                "succeeded": succeeded,
                "failed": failed,
            }
        except (GeneratorExit, asyncio.CancelledError):
            # 不中断已提交的 Provider 请求；仅停止本 generator 后续提交。
            self.repository.suspend_generation_task(batch_task.id)
            raise
        except Exception as exc:
            self.repository.update_generation_task(
                task_id=batch_task.id,
                status=GenerationTaskStatus.FAILED,
                error_message=str(exc),
            )
            raise
        finally:
            if existing_batch_task is None:
                running_task_registry.unregister(
                    RuntimeTaskType.GENERATION_TASK,
                    batch_task.id,
                )

    # Seed and provenance ---------------------------------------------
    def _structured_seed_pairs(
        self,
        *,
        pages: list[ComicPage],
        generation_repository: GenerationRepository,
        prompt_type: ImagePromptType,
        generation_mode: GenerationMode,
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
                "generation_mode": generation_mode,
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
        positive_node_id: str | None,
        positive_input_name: str | None,
        negative_node_id: str | None,
        negative_input_name: str | None,
        seed_node_id: str | None,
        seed_input_name: str | None,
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
        if WorkflowCapability.LORA in capability_model.features:
            raise ValueError(
                "LoRA is configured inside the ComfyUI workflow, not as a tool capability."
            )
        binding_payload = bindings or {"schema_version": 1, "bindings": []}

        if provider == ImageGenerationProvider.COMFYUI:
            workflow = self._normalize_workflow_json(
                self._required_text(workflow_json, "Workflow JSON")
            )
            if not binding_payload.get("bindings"):
                positive_node = self._required_text(
                    positive_node_id,
                    "Positive node id",
                )
                positive_input = self._required_text(
                    positive_input_name,
                    "Positive input name",
                )
                legacy_bindings: list[dict[str, str]] = [
                    {
                        "source": "prompt.positive",
                        "node_id": positive_node,
                        "input_name": positive_input,
                    }
                ]
                for source, node_id, input_name in (
                    ("prompt.negative", negative_node_id, negative_input_name),
                    ("render.seed", seed_node_id, seed_input_name),
                ):
                    if self._optional_text(node_id) and self._optional_text(input_name):
                        legacy_bindings.append(
                            {
                                "source": source,
                                "node_id": self._optional_text(node_id) or "",
                                "input_name": self._optional_text(input_name) or "",
                            }
                        )
                binding_payload = {"schema_version": 1, "bindings": legacy_bindings}
            binding_model = WorkflowBindings.model_validate(binding_payload)
            WorkflowCompiler().validate_configuration(
                workflow=workflow,
                capabilities=capability_model,
                bindings=binding_model,
            )
            by_source = {item.source: item for item in binding_model.bindings}
            positive = by_source["prompt.positive"]
            negative = by_source.get("prompt.negative")
            seed = by_source.get("render.seed")
            return {
                "capabilities_json": canonical_json(capability_model.model_dump(mode="json")),
                "bindings_json": canonical_json(binding_model.model_dump(mode="json")),
                "comfy_base_url": self._optional_text(comfy_base_url),
                "workflow_json": json.dumps(workflow, ensure_ascii=False),
                "positive_node_id": positive.node_id,
                "positive_input_name": positive.input_name,
                "negative_node_id": negative.node_id if negative else None,
                "negative_input_name": negative.input_name if negative else None,
                "seed_node_id": seed.node_id if seed else None,
                "seed_input_name": seed.input_name if seed else None,
                "api_base_url": None,
                "endpoint_path": None,
                "api_key": None,
                "model": None,
                "size": None,
                "response_format": None,
                "seed_field_name": None,
                "negative_prompt_field_name": None,
                "extra_body_json": None,
            }

        if provider == ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE:
            custom_fields = [field.strip() for field in (seed_field_name, negative_prompt_field_name) if field and field.strip()]
            reserved_fields = {"model", "prompt", "n", "size", "response_format", capability_model.reference_images.image_field_name}
            if len(custom_fields) != len(set(custom_fields)) or set(custom_fields).intersection(reserved_fields):
                raise AppError("reference.input.configuration_invalid")
            extra_json = None
            if self._optional_text(extra_body_json):
                extra_json = json.dumps(
                    self._normalize_extra_body_json(extra_body_json or ""),
                    ensure_ascii=False,
                )
            return {
                "capabilities_json": canonical_json(capability_model.model_dump(mode="json")),
                "bindings_json": canonical_json(
                    WorkflowBindings.model_validate(binding_payload).model_dump(mode="json")
                ),
                "comfy_base_url": None,
                "workflow_json": None,
                "positive_node_id": None,
                "positive_input_name": None,
                "negative_node_id": None,
                "negative_input_name": None,
                "seed_node_id": None,
                "seed_input_name": None,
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
                "extra_body_json": extra_json,
            }
        raise ValueError(f"Unsupported image generation provider: {provider.value}")

    def _ensure_generation_tool_ready(self, preset: ImageGenerationToolPreset) -> None:
        if preset.provider == ImageGenerationProvider.COMFYUI:
            if not preset.workflow_json:
                raise ValueError("Workflow JSON is required for ComfyUI image generation.")
            # seed 可不绑定；preview 会记录降级，final 则由 WorkflowCompiler 拒绝。
            return
        if preset.provider == ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE:
            self._required_text(preset.api_base_url, "Image API base URL")
            self._required_text(preset.model, "Image API model")
            return
        raise ValueError(
            f"Unsupported image generation provider: {preset.provider.value}"
        )

    def _get_tool_preset(self, preset_id: int) -> ImageGenerationToolPreset:
        preset = self.repository.get_image_generation_tool_preset(preset_id)
        if preset is None:
            raise ValueError(f"ImageGenerationToolPreset not found: {preset_id}")
        return preset

    def _get_script_task(self, task_id: int) -> ScriptGenerationTask:
        task = self.repository.get_script_task(task_id)
        if task is None:
            raise ValueError(f"ScriptGenerationTask not found: {task_id}")
        if task.status != ScriptGenerationTaskStatus.SUCCEEDED:
            raise AppError(
                "script.task_not_succeeded",
                status_code=409,
                debug_message=(
                    f"ScriptGenerationTask {task_id} has status {task.status.value}."
                ),
            )
        return task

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
    def _image_metadata(content: bytes) -> tuple[str, int | None, int | None]:
        digest = hashlib.sha256(content).hexdigest()
        try:
            with Image.open(BytesIO(content)) as image:
                width, height = image.size
        except Exception:  # noqa: BLE001 - 文件仍可保存，尺寸只是可选溯源
            return digest, None, None
        return digest, width, height

    def _save_image_file(
        self,
        *,
        project_id: int,
        page_no: int,
        request_id: str,
        index: int,
        filename: str,
        content: bytes,
    ) -> Path:
        suffix = Path(filename).suffix or ".png"
        directory = self.output_dir / f"project_{project_id}" / f"page_{page_no}"
        directory.mkdir(parents=True, exist_ok=True)
        safe_id = "".join(
            char if char.isalnum() or char in "-_." else "_" for char in request_id
        )
        local_path = directory / f"{safe_id}_{index}{suffix}"
        local_path.write_bytes(content)
        return local_path

    def _is_suspended(self, task_id: int) -> bool:
        return (
            self.repository.get_generation_task_status(task_id)
            == GenerationTaskStatus.SUSPENDED
        )

    @staticmethod
    def _image_payload(image: ComicImage, page: ComicPage) -> dict[str, Any]:
        return {
            "id": image.id,
            "page_id": image.page_id,
            "generation_run_id": image.generation_run_id,
            "page_no": page.page_no,
            "image_url": f"/api/image-generation/images/{image.id}/file",
            "local_path": image.local_path,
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
