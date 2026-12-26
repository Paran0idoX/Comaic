import asyncio
from collections import defaultdict
from copy import deepcopy
import time
from typing import Any

from sqlalchemy.exc import IntegrityError, OperationalError

from backend.repositories.drawing_repository import DrawingRepository
from backend.agents.shot_planner_agent import ShotPlannerAgent
from backend.i18n.errors import AppError, app_error_from_exception
from backend.jobs.models import BackgroundJob
from backend.jobs.repository import JobRepository, active_job_error_params
from backend.llm_clients.factory import (
    LLMConfigInput,
    build_llm_config_input,
    get_active_chat_config_snapshot,
)
from backend.models.comic import (
    ComicPage,
    ImagePromptPreset,
    ImageSpec,
    ImageSpecCompilation,
    OutfitVariant,
    PageShotPlan,
    VisualAsset,
)
from backend.models.enums import (
    AIOutputLanguage,
    ApprovalStatus,
    CompilationStatus,
    ImagePromptPresetKind,
    ImagePromptType,
    ImageSpecSource,
    ImageSpecStaleReason,
    JobKind,
    JobLane,
    JobTargetType,
    PageScriptReviewStatus,
    ReferencePurpose,
    ResolvedOutputLanguage,
    ScriptPlanStatus,
    SystemPromptKey,
    VisualAssetRole,
    VisualEntityType,
)
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.services.image_spec_compilers import compiler_for_prompt_type
from backend.services.references.selection import ReferenceSelectionService
from backend.storage.base import object_url
from backend.utils.json_utils import canonical_hash
from backend.models.scene_conditions import page_scene_conditions
from backend.utils.output_language import (
    build_output_language_protocol,
    coerce_resolved_output_language,
    resolve_app_output_language,
)
from backend.utils.prompt_loader import PromptLoader
from backend.utils.system_prompt_catalog import default_model_system_prompt, model_prompt_overrides


CONTROL_ROLES = {
    "pose": "pose",
    "depth": "depth",
    "canny": "canny",
    "lineart": "lineart",
}


def make_image_spec_compile_active_key(script_id: int) -> str:
    """同一剧本同时只允许一个活跃 ImageSpec 编译后台 Job。"""

    return f"image_spec_compile:script:{script_id}"


class ImageSpecService:
    """按页按需组合只读视觉设定、ShotPlan 与目标 prompt_type 的正向 ImageSpec。"""

    PROMPT_VERSION = "6"
    PAGE_CONTEXT_VERSION = "page-context-v4"

    def __init__(self, repository: ImageSpecRepository):
        self.repository = repository

    def ensure_default_presets(self) -> None:
        """为新结构初始化 ShotPlanner Prompt，同时复用现有 Negative Prompt。"""

        self.repository.ensure_default_prompt_preset(
            kind=ImagePromptPresetKind.SHOT_PLANNER_SYSTEM_PROMPT,
            name="Default shot planner",
            description="Plan camera, subject regions and controls without rewriting visual identity.",
            content=PromptLoader.load("shot_planner_prompt.md"),
        )
        self.repository.ensure_default_prompt_preset(
            kind=ImagePromptPresetKind.NEGATIVE_PROMPT,
            name="默认负向词（中文）",
            description="中文正向生图默认负向词预设，适配标签、自然语言与混合模式。",
            content="低质量，模糊，解剖错误，多余手指，扭曲肢体，人脸崩坏，画面文字，乱码，水印，分镜框，对白气泡",
            tag_content="低质量，模糊，解剖错误，多余手指，扭曲肢体，人脸崩坏，画面文字，乱码，水印，分镜框，对白气泡",
            natural_language_content=(
                "避免画面模糊、低质量、人体比例或肢体扭曲、多余手指、人脸崩坏、违背物理的悬浮物、"
                "多余或畸变文字乱码、水印、分镜边框与对白气泡。"
            ),
        )
        existing_negatives = self.repository.list_prompt_presets(
            ImagePromptPresetKind.NEGATIVE_PROMPT
        )
        if not any(
            item.name in {"Default negative prompt", "Default negative prompt (EN)"}
            for item in existing_negatives
        ):
            self.repository.create_prompt_preset(
                name="Default negative prompt (EN)",
                description="English negative prompt preset for English positive prompts.",
                kind=ImagePromptPresetKind.NEGATIVE_PROMPT,
                content="low quality, blurry, bad anatomy, extra fingers, distorted limbs, garbled text, watermark, comic panel borders, speech bubbles",
                tag_content="low quality, blurry, bad anatomy, extra fingers, distorted limbs, garbled text, watermark, comic panel borders, speech bubbles",
                natural_language_content=(
                    "Avoid low quality, blur, bad anatomy, extra fingers, distorted limbs, "
                    "garbled text, watermarks, panel borders, and speech bubbles."
                ),
                is_default=False,
            )

    def list_presets(
        self,
        kind: ImagePromptPresetKind | None = None,
    ) -> list[ImagePromptPreset]:
        self.ensure_default_presets()
        return self.repository.list_prompt_presets(kind)

    def create_preset(
        self,
        *,
        name: str,
        kind: ImagePromptPresetKind,
        content: str = "",
        tag_content: str = "",
        natural_language_content: str = "",
        description: str | None = None,
        is_default: bool = False,
    ) -> ImagePromptPreset:
        values = self._normalize_preset_values(
            name=name,
            kind=kind,
            content=content,
            tag_content=tag_content,
            natural_language_content=natural_language_content,
            description=description,
            is_default=is_default,
        )
        return self.repository.create_prompt_preset(**values)

    def update_preset(self, *, preset_id: int, **values: Any) -> ImagePromptPreset:
        current = self.repository.get_prompt_preset(preset_id)
        if current is None:
            raise ValueError(f"ImagePromptPreset not found: {preset_id}")
        normalized = self._normalize_preset_values(
            name=str(values.get("name", current.name)),
            kind=ImagePromptPresetKind(values.get("kind", current.kind)),
            content=str(values.get("content", current.content)),
            tag_content=str(values.get("tag_content", current.tag_content)),
            natural_language_content=str(
                values.get("natural_language_content", current.natural_language_content)
            ),
            description=values.get("description", current.description),
            is_default=bool(values.get("is_default", current.is_default)),
        )
        return self.repository.update_prompt_preset(preset_id, **normalized)

    def delete_preset(self, preset_id: int) -> None:
        self.repository.delete_prompt_preset(preset_id)

    @staticmethod
    def _normalize_preset_values(
        *,
        name: str,
        kind: ImagePromptPresetKind,
        content: str,
        tag_content: str,
        natural_language_content: str,
        description: str | None,
        is_default: bool,
    ) -> dict[str, Any]:
        normalized_name = name.strip()
        if not normalized_name:
            raise ValueError("Prompt preset name is required.")
        if kind == ImagePromptPresetKind.SHOT_PLANNER_SYSTEM_PROMPT:
            normalized_content = content.strip()
            if not normalized_content:
                raise ValueError("ShotPlanner prompt content is required.")
            tag_clean = ""
            natural_clean = ""
        else:
            tag_clean = tag_content.strip()
            natural_clean = natural_language_content.strip()
            normalized_content = content.strip() or tag_clean or natural_clean
            if not tag_clean and not natural_clean:
                raise ValueError(
                    "Negative prompt preset requires at least tag or natural language content."
                )
        return {
            "name": normalized_name,
            "kind": kind,
            "content": normalized_content,
            "tag_content": tag_clean,
            "natural_language_content": natural_clean,
            "description": description.strip() if description else None,
            "is_default": is_default,
        }

    def submit_compile_task(
        self,
        *,
        script_id: int,
        shot_planner_preset_id: int | None,
        prompt_type: ImagePromptType = ImagePromptType.NATURAL_LANGUAGE,
        concurrency: int = 8,
        resume_existing: bool = True,
        propose_manual: bool = False,
        page_ids: list[int] | None = None,
        output_language: AIOutputLanguage | ResolvedOutputLanguage | str | None = None,
        ui_locale: str | None = None,
    ) -> tuple[ImageSpecCompilation, BackgroundJob]:
        """单事务完成校验、冻结页面与规则快照、创建编译记录及 llm 通道后台 Job。"""

        resolved_prompt_type = ImagePromptType(prompt_type)
        context = self._prepare_context(
            script_id=script_id,
            shot_planner_preset_id=shot_planner_preset_id,
            page_ids=page_ids,
        )
        resolved_language = resolve_app_output_language(
            self.repository.session,
            requested=output_language,
            ui_locale=ui_locale,
        )
        context["output_language"] = resolved_language
        context["prompt_type"] = resolved_prompt_type
        pages: list[ComicPage] = context["pages"]
        project_id = int(context["script"].project_id)
        page_contexts = self._build_page_contexts(context)
        contexts_by_page = {
            value["page_id"]: (value, canonical_hash(value))
            for value in page_contexts
        }
        page_context_source_hash = canonical_hash(
            self._page_context_source_payload(context, page_contexts)
        )
        compilation_source_hash = self._image_spec_compilation_source_hash(
            context=context,
            page_context_source_hash=page_context_source_hash,
            contexts_by_page=contexts_by_page,
        )
        total_pages = len(pages)
        total_specs = total_pages
        normalized_concurrency = max(1, min(int(concurrency), 20))
        reusable = self._reusable_specs_by_page(
            context=context,
            contexts_by_page=contexts_by_page,
            resume_existing=resume_existing,
            propose_manual=propose_manual,
        )
        completed_pages = len(reusable)
        completed_specs = completed_pages
        reused_page_nos = sorted(
            page.page_no for page in pages if page.id in reusable
        )

        page_results = {
            str(page.id): {
                "page_no": page.page_no,
                "outcome": ("protected" if reusable[page.id][0].source == ImageSpecSource.MANUAL else "reused")
                if page.id in reusable else "pending",
            }
            for page in pages
        }
        planner_preset: ImagePromptPreset = context["planner_preset"]
        planner_preset_snapshot = {
            "id": planner_preset.id,
            "kind": planner_preset.kind.value,
        }

        pending_pages_snapshot: list[dict[str, Any]] = []
        for page in pages:
            if page.id in reusable:
                continue
            page_context, page_context_hash = contexts_by_page[page.id]
            existing_plan = (
                self._reusable_shot_plan(
                    page=page,
                    context_hash=page_context_hash,
                    context=context,
                )
                if resume_existing
                else None
            )
            pending_pages_snapshot.append(
                {
                    "page_id": page.id,
                    "page_no": page.page_no,
                    "page_payload": self._page_payload(page),
                    "page_context": deepcopy(page_context),
                    "page_context_hash": page_context_hash,
                    "available_controls": self._available_controls(page_context),
                    "reusable_shot_plan": (
                        {
                            "id": existing_plan.id,
                            "plan": deepcopy(existing_plan.plan or {}),
                            "plan_hash": existing_plan.plan_hash,
                        }
                        if existing_plan is not None
                        else None
                    ),
                }
            )

        # 冻结参数仅包含不可变快照与配置主键，绝不写入任何模型 API Key。
        base_params: dict[str, Any] = {
            "script_id": script_id,
            "project_id": project_id,
            "prompt_type": resolved_prompt_type.value,
            "shot_planner_preset_id": planner_preset.id,
            "planner_preset_snapshot": planner_preset_snapshot,
            "planner_system_prompt": context["planner_system_prompt"],
            "global_system_prompt_hash": context["global_system_prompt_hash"],
            "llm_config_id": context["llm_config_id"],
            "llm_model": context["llm_model"],
            "output_language": resolved_language.value,
            "concurrency": normalized_concurrency,
            "resume_existing": resume_existing,
            "propose_manual": propose_manual,
            "total_pages": total_pages,
            "total_specs": total_specs,
            "initial_completed_pages": completed_pages,
            "initial_completed_specs": completed_specs,
            "reused_page_nos": reused_page_nos,
            "pending_pages": pending_pages_snapshot,
        }

        active_key = make_image_spec_compile_active_key(script_id)
        job_repo = JobRepository(self.repository.session)
        # 结束校验阶段留下的只读快照，避免 SQLite WAL 读转写升级触发 SQLITE_BUSY_SNAPSHOT。
        self.repository.rollback()

        for attempt in range(5):
            try:
                active_job = job_repo.get_active_job_by_key(active_key)
                if active_job is not None:
                    raise AppError(
                        code="job.already_active",
                        status_code=409,
                        params=active_job_error_params(active_job),
                        debug_message=f"Active image_spec_compile job already exists for script:{script_id}",
                    )
                self.repository.rollback()
                compilation = self.repository.create_image_spec_compilation(
                    script_id=script_id,
                    prompt_type=resolved_prompt_type,
                    source_hash=compilation_source_hash,
                    total_pages=total_pages,
                    total_specs=total_specs,
                    completed_pages=completed_pages,
                    completed_specs=completed_specs,
                    status=CompilationStatus.PENDING,
                    commit=False,
                )
                self.repository.record_page_results(compilation, page_results)
                job_params = {**base_params, "compilation_id": compilation.id}
                job = job_repo.create_job(
                    kind=JobKind.IMAGE_SPEC_COMPILE,
                    lane=JobLane.LLM,
                    project_id=project_id,
                    target_type=JobTargetType.IMAGE_SPEC_COMPILATION.value,
                    target_id=compilation.id,
                    active_key=active_key,
                    params=job_params,
                    commit=False,
                )
                compilation_id = compilation.id
                job_id = job.id
                self.repository.commit()
                created_compilation = self.repository.get_image_spec_compilation(compilation_id)
                created_job = job_repo.get_job(job_id)
                assert created_compilation is not None and created_job is not None
                return created_compilation, created_job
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
        raise RuntimeError(f"Failed to submit image_spec_compile job for script {script_id}")

    def load_llm_config_for_compilation(
        self,
        llm_config_id: int | None,
    ) -> LLMConfigInput:
        """运行时按冻结的 llm_config_id 读取模型凭据快照，绝不从 job.params 读取密钥。"""

        comic_repo = ComicRepository(self.repository.session)
        if llm_config_id is not None:
            config = comic_repo.get_llm_config(int(llm_config_id))
            if config is not None:
                return build_llm_config_input(config, thinking_enabled=False)
        return get_active_chat_config_snapshot(
            comic_repo,
            thinking_enabled=False,
            read_only=True,
        )

    @staticmethod
    async def plan_page_from_snapshot(
        page_snapshot: dict[str, Any],
        *,
        planner: ShotPlannerAgent | None,
        prompt_type: ImagePromptType,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """在纯不可变快照上按目标 prompt_type 规划单页镜头并生成正向 Prompt，绝不接触数据库 Session。"""

        reusable_plan = page_snapshot.get("reusable_shot_plan")
        page_context = page_snapshot["page_context"]
        if reusable_plan is not None:
            plan_data = deepcopy(reusable_plan["plan"])
        else:
            if planner is None:
                raise RuntimeError("ShotPlannerAgent is required when shot plan is not reusable.")
            plan_data = await planner.plan(
                page=deepcopy(page_snapshot["page_payload"]),
                snapshot=deepcopy(page_context),
                available_controls=list(page_snapshot.get("available_controls") or []),
                prompt_type=prompt_type,
            )
        return plan_data, reusable_plan

    def persist_page_result(
        self,
        compilation_id: int,
        page_snapshot: dict[str, Any],
        *,
        prompt_type: ImagePromptType,
        plan_data: dict[str, Any],
        reusable_shot_plan: dict[str, Any] | None,
        planner_preset_snapshot: dict[str, Any] | None,
        planner_system_prompt: str,
        global_system_prompt_hash: str,
        llm_model: str | None,
        output_language: ResolvedOutputLanguage,
        completed_pages: int,
        completed_specs: int,
        failed_pages: list[dict[str, Any]],
        propose_manual: bool = False,
        commit: bool = False,
    ) -> dict[str, Any]:
        """在独立短会话中原子持久化单页 ShotPlan、目标 prompt_type 的 ImageSpec 及编译进度。"""

        page_id = int(page_snapshot["page_id"])
        page_context = page_snapshot["page_context"]
        page_context_hash = str(page_snapshot["page_context_hash"])
        if reusable_shot_plan is not None:
            shot_plan_id = int(reusable_shot_plan["id"])
            shot_plan_hash = str(reusable_shot_plan["plan_hash"])
            shot_plan_reused = True
        else:
            shot_plan_hash = self._shot_plan_source_hash(
                plan=plan_data,
                prompt_type=prompt_type,
                planner_preset=planner_preset_snapshot,
                planner_model=llm_model,
                planner_system_prompt=planner_system_prompt,
                global_system_prompt_hash=global_system_prompt_hash,
                output_language=output_language,
            )
            shot_plan = self.repository.add_shot_plan(
                page_id=page_id,
                prompt_type=prompt_type,
                context=page_context,
                context_hash=page_context_hash,
                planner_preset_id=(
                    int(planner_preset_snapshot["id"])
                    if planner_preset_snapshot is not None
                    else None
                ),
                plan=plan_data,
                plan_hash=shot_plan_hash,
                planner_model=llm_model,
                prompt_version=self.PROMPT_VERSION,
                commit=False,
            )
            shot_plan_id = shot_plan.id
            shot_plan_reused = False

        reference_plan = ReferenceSelectionService.select(
            snapshot=page_context,
            shot_plan=plan_data,
        )
        compilation = self.repository.get_image_spec_compilation(compilation_id)
        existing_latest = self.repository.current_spec(page_id, prompt_type)
        spec_ids: list[int] = []
        result = {"page_no": page_snapshot["page_no"], "outcome": "updated"}
        combined_source_hash = self._image_spec_source_hash(
            context_hash=page_context_hash,
            plan_hash=shot_plan_hash,
            prompt_type=prompt_type,
            output_language=output_language,
        )
        compiler = compiler_for_prompt_type(prompt_type)
        compiled = compiler.compile(
            snapshot=page_context,
            shot_plan=deepcopy(plan_data),
            source_hash=combined_source_hash,
            reference_plan=reference_plan,
            output_language=output_language,
        )
        if existing_latest is not None and existing_latest.source == ImageSpecSource.MANUAL:
            # 单页重新准备只写入建议，真正替换或合并必须由作者在当前修订上执行。
            spec_ids.append(existing_latest.id)
            result["outcome"] = "protected"
            if propose_manual:
                baseline = self.repository.get_latest_compiled_spec(page_id=page_id, prompt_type=prompt_type)
                result.update(
                    outcome="proposal", manual_id=existing_latest.id, context_hash=page_context_hash,
                    baseline=baseline.positive_prompt if baseline is not None else None,
                    positive_prompt=compiled.positive_prompt,
                    references=deepcopy(compiled.spec.get("reference_plan", {}).get("items", [])),
                )
        else:
            spec = self.repository.add_image_spec(
                page_id=page_id,
                shot_plan_id=shot_plan_id,
                context_hash=page_context_hash,
                prompt_type=prompt_type,
                spec=compiled.spec,
                positive_prompt=compiled.positive_prompt,
                required_capabilities=compiled.required_capabilities,
                warnings=compiled.warnings,
                source_hash=combined_source_hash,
                spec_hash=compiled.spec_hash,
                compiler_key=compiler.compiler_key,
                compiler_version=compiler.compiler_version,
                source=ImageSpecSource.COMPILED,
                commit=False,
            )
            spec_ids.append(spec.id)

        if compilation is not None:
            self.repository.record_page_results(compilation, {str(page_id): result})
        self.repository.mark_pages_spec_ready([page_id], commit=False)
        if compilation is not None:
            self.repository.update_image_spec_compilation_progress(
                compilation,
                completed_pages=completed_pages,
                completed_specs=completed_specs,
                failed_pages=failed_pages,
                commit=False,
            )
        if commit:
            self.repository.commit()
        return {
            "shot_plan_id": shot_plan_id,
            "shot_plan_reused": shot_plan_reused,
            "spec_ids": spec_ids,
        }

    def record_page_failure(
        self,
        compilation_id: int,
        *,
        completed_pages: int,
        completed_specs: int,
        failed_pages: list[dict[str, Any]],
        commit: bool = False,
    ) -> None:
        """持久化单页编译失败摘要（仅存错误码与页码，不写本地化文案）。"""

        compilation = self.repository.get_image_spec_compilation(compilation_id)
        if compilation is None:
            return
        self.repository.update_image_spec_compilation_progress(
            compilation,
            completed_pages=completed_pages,
            completed_specs=completed_specs,
            failed_pages=failed_pages,
            commit=commit,
        )

    def sync_compilation_status_from_job(
        self,
        compilation_id: int,
        *,
        status: CompilationStatus,
        error_code: str | None = None,
        commit: bool = False,
    ) -> ImageSpecCompilation | None:
        """由 JobHandler 生命周期钩子同步编译记录状态，仅写错误码。"""

        return self.repository.sync_image_spec_compilation_status(
            compilation_id,
            status=status,
            error_code=error_code,
            commit=commit,
        )

    def get_image_spec_compilation(self, compilation_id: int) -> dict[str, Any]:
        item = self.repository.get_image_spec_compilation(compilation_id)
        if item is None:
            raise AppError(
                code="image_spec.compilation_not_found",
                status_code=404,
                debug_message=f"ImageSpecCompilation not found: {compilation_id}",
            )
        return self._image_spec_compilation_payload(item)

    def _reusable_shot_plan(
        self,
        *,
        page: ComicPage,
        context_hash: str,
        context: dict[str, Any],
    ) -> PageShotPlan | None:
        """复用输入、prompt_type 与规划提示未变化时的镜头计划。"""

        prompt_type: ImagePromptType = context["prompt_type"]
        for shot_plan in self.repository.list_shot_plans(
            page_id=page.id,
            context_hash=context_hash,
            prompt_type=prompt_type,
        ):
            if shot_plan.planner_preset_id != context["planner_preset"].id:
                continue
            plan = deepcopy(shot_plan.plan)
            current_hash = self._shot_plan_source_hash(
                plan=plan,
                prompt_type=prompt_type,
                planner_preset=context["planner_preset"],
                planner_model=context["llm_model"],
                planner_system_prompt=context["planner_system_prompt"],
                global_system_prompt_hash=context["global_system_prompt_hash"],
                output_language=context["output_language"],
            )
            if shot_plan.plan_hash == current_hash:
                return shot_plan
        return None

    def _reusable_specs_by_page(
        self,
        *,
        context: dict[str, Any],
        contexts_by_page: dict[int, tuple[dict[str, Any], str]],
        resume_existing: bool = True,
        propose_manual: bool = False,
    ) -> dict[int, list[ImageSpec]]:
        """复用目标 prompt_type 下未过期页，以及未开启 propose_manual 时已被人工锁定的页。"""

        prompt_type: ImagePromptType = context["prompt_type"]
        latest = self.repository.list_latest_specs(
            script_id=context["script"].id,
            prompt_type=prompt_type,
        )
        by_page = {item.page_id: item for item in latest}
        reusable: dict[int, list[ImageSpec]] = {}
        expected_planner_id = context["planner_preset"].id
        for page in context["pages"]:
            _, page_context_hash = contexts_by_page[page.id]
            spec = by_page.get(page.id)
            if spec is None:
                continue
            if not propose_manual and spec.source == ImageSpecSource.MANUAL:
                reusable[page.id] = [spec]
                continue
            if propose_manual and spec.source == ImageSpecSource.MANUAL:
                continue
            if not resume_existing:
                continue
            shot_plan = spec.shot_plan
            if (
                shot_plan.context_hash != page_context_hash
                or shot_plan.prompt_type != prompt_type
                or shot_plan.planner_preset_id != expected_planner_id
            ):
                continue
            current_plan_hash = self._shot_plan_source_hash(
                plan=shot_plan.plan,
                prompt_type=prompt_type,
                planner_preset=context["planner_preset"],
                planner_model=context["llm_model"],
                planner_system_prompt=context["planner_system_prompt"],
                global_system_prompt_hash=context["global_system_prompt_hash"],
                output_language=context["output_language"],
            )
            if shot_plan.plan_hash != current_plan_hash:
                continue
            if spec.context_hash != page_context_hash:
                continue
            expected_source_hash = self._image_spec_source_hash(
                context_hash=page_context_hash,
                plan_hash=current_plan_hash,
                prompt_type=prompt_type,
                output_language=context["output_language"],
            )
            if spec.source_hash == expected_source_hash:
                reusable[page.id] = [spec]
        return reusable

    def _image_spec_compilation_source_hash(
        self,
        *,
        context: dict[str, Any],
        page_context_source_hash: str,
        contexts_by_page: dict[int, tuple[dict[str, Any], str]],
    ) -> str:
        """批量任务 Hash 用于审计本次页面输入上下文、Prompt 类型与编译器组合。"""

        prompt_type: ImagePromptType = context["prompt_type"]
        compiler = compiler_for_prompt_type(prompt_type)
        return canonical_hash(
            {
                "schema_version": 2,
                "page_context_source_hash": page_context_source_hash,
                "prompt_type": prompt_type.value,
                "pages": [
                    {
                        "page_id": page_id,
                        "context_hash": context_hash,
                    }
                    for page_id, (_, context_hash) in sorted(contexts_by_page.items())
                ],
                "output_language": context["output_language"].value,
                "planner_preset": {
                    "id": context["planner_preset"].id,
                    "content_hash": canonical_hash(context["planner_system_prompt"]),
                },
                "agent": {
                    "version": ShotPlannerAgent.VERSION,
                    "llm_model": context["llm_model"],
                },
                "compiler": {
                    "prompt_type": prompt_type.value,
                    "key": compiler.compiler_key,
                    "version": compiler.compiler_version,
                },
            }
        )

    @staticmethod
    def build_page_failure(
        *,
        page_id: int,
        page_no: int,
        exc: BaseException,
        default_code: str | None = None,
    ) -> dict[str, Any]:
        """生成仅含页码与稳定错误码的失败摘要，避免向数据库写入本地化或原始报错文案。"""

        mapped = app_error_from_exception(
            exc if isinstance(exc, Exception) else RuntimeError(str(exc))
        )
        code = mapped.code
        if default_code and code.startswith("common."):
            code = default_code
        return {
            "page_id": page_id,
            "page_no": page_no,
            "code": code,
        }

    @staticmethod
    def resolve_batch_failure_code(failed_pages: list[dict[str, Any]]) -> str:
        failure_codes = {str(item["code"]) for item in failed_pages if item.get("code")}
        if len(failure_codes) == 1:
            return next(iter(failure_codes))
        if "image_spec.shot_plan_invalid" in failure_codes:
            return "image_spec.shot_plan_invalid"
        return "image_spec.compilation_failed"

    @classmethod
    def compilation_payload(cls, item: ImageSpecCompilation) -> dict[str, Any]:
        """序列化单条编译记录为 API 响应结构。"""

        return cls._image_spec_compilation_payload(item)

    @staticmethod
    def _image_spec_compilation_payload(item: ImageSpecCompilation) -> dict[str, Any]:
        return {
            "id": item.id,
            "script_id": item.script_id,
            "prompt_type": item.prompt_type.value,
            "source_hash": item.source_hash,
            "status": item.status.value,
            "total_pages": item.total_pages,
            "completed_pages": item.completed_pages,
            "total_specs": item.total_specs,
            "completed_specs": item.completed_specs,
            "page_results": {
                **(item.page_results or {}),
                **{str(row["page_id"]): {"page_no": row["page_no"], "outcome": "failed"}
                   for row in (item.failed_pages or []) if "page_id" in row and "page_no" in row},
            },
            "failed_pages": deepcopy(item.failed_pages or []),
            "error_code": item.error_code,
            "error_message": item.error_message,
            "created_at": item.created_at.isoformat(),
            "updated_at": item.updated_at.isoformat(),
        }

    def list_image_spec_compilations(self, script_id: int) -> list[dict[str, Any]]:
        if self.repository.get_script(script_id) is None:
            raise AppError(
                code="script.not_found",
                status_code=404,
                debug_message=f"ComicScript not found: {script_id}",
            )
        return [
            self._image_spec_compilation_payload(item)
            for item in self.repository.list_image_spec_compilations(script_id)
        ]

    def list_script_specs(
        self,
        *,
        script_id: int,
        prompt_type: ImagePromptType | None = None,
    ) -> list[dict[str, Any]]:
        script = self.repository.get_script(script_id)
        if script is None:
            raise AppError(
                code="script.not_found",
                status_code=404,
                debug_message=f"ComicScript not found: {script_id}",
            )
        pages = {page.id: page for page in self.repository.list_script_pages(script_id)}
        specs = self.repository.list_latest_specs(
            script_id=script_id, prompt_type=prompt_type
        )
        if not specs:
            return []
        try:
            context = self._prepare_context(
                script_id=script_id,
                shot_planner_preset_id=None,
                require_review=False,
            )
            current = {item["page_id"]: item for item in self._build_page_contexts(context)}
        except (ValueError, AppError):
            current = {}
        result = []
        for spec in specs:
            page = pages.get(spec.page_id)
            if page is None:
                continue
            payload = self._spec_payload(spec, page)
            page_ctx = current.get(spec.page_id)
            reasons = (
                self.spec_stale_reasons(spec, page_ctx) if page_ctx is not None else []
            )
            payload.update(spec_stale=bool(reasons), stale_reasons=reasons)
            result.append(payload)
        return result

    def create_manual_image_spec(
        self,
        *,
        page_id: int,
        prompt_type: ImagePromptType,
        positive_prompt: str,
        reference_asset_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        """不依赖 LLM 配置或前置 ShotPlan，为单页直接创建 manual ImageSpec 并推进为 SPEC_READY。"""

        page = self.repository.get_page(page_id)
        if page is None:
            raise AppError(
                code="script.page_not_found",
                status_code=404,
                debug_message=f"ComicPage not found: {page_id}",
            )
        resolved_prompt_type = ImagePromptType(prompt_type)
        normalized_positive = positive_prompt.strip()
        if not normalized_positive:
            raise AppError("image_spec.prompt_invalid", status_code=422)

        deduped_ids = list(
            dict.fromkeys(int(item) for item in (reference_asset_ids or []))
        )
        items: list[dict[str, Any]] = []
        for order, asset_id in enumerate(deduped_ids, start=1):
            asset = self.repository.get_asset(asset_id)
            if (
                asset is None
                or asset.project_id != page.project_id
                or asset.status != ApprovalStatus.APPROVED
                or asset.stored_object is None
            ):
                raise AppError(
                    "image_spec.asset_invalid",
                    status_code=422,
                    params={"asset_id": asset_id},
                )
            items.append(self._manual_reference_plan_item(asset, order))

        required_capabilities = ["txt2img"]
        if items:
            required_capabilities.append("reference_image")
        required_capabilities = sorted(set(required_capabilities))

        page_context: dict[str, Any] = {}
        resolved_context_hash: str | None = None
        try:
            context = self._prepare_context(
                script_id=page.script_id,
                shot_planner_preset_id=None,
                page_ids=[page.id],
                require_review=False,
            )
            built = self._build_page_contexts(context)
            if built:
                page_context = built[0]
                resolved_context_hash = canonical_hash(page_context)
        except (ValueError, AppError):
            pass

        if resolved_context_hash is None:
            bound_scene = page.bound_scene or page.planned_scene
            page_context = {
                "schema_version": 3,
                "context_builder_version": self.PAGE_CONTEXT_VERSION,
                "page_id": page.id,
                "page_no": page.page_no,
                "page_script": self._page_payload(page),
                "characters": [],
                "scene": {},
                "scene_conditions": page_scene_conditions(page),
                "prop_catalog": [],
                "source_bindings": {
                    "section_id": page.section_id,
                    "scene_id": bound_scene.id if bound_scene is not None else None,
                    "scene_status": (
                        bound_scene.status.value if bound_scene is not None else None
                    ),
                    "characters": [],
                },
            }
            resolved_context_hash = canonical_hash(page_context)

        compiler = compiler_for_prompt_type(resolved_prompt_type)
        manual_plan_data = {
            "manual": True,
            "positive_prompt": normalized_positive,
        }
        plan_hash = canonical_hash(
            {
                "manual": True,
                "page_id": page.id,
                "prompt_type": resolved_prompt_type.value,
                "context_hash": resolved_context_hash,
                "positive_prompt": normalized_positive,
            }
        )
        source_hash = canonical_hash(
            {
                "manual": True,
                "context_hash": resolved_context_hash,
                "plan_hash": plan_hash,
                "prompt_type": resolved_prompt_type.value,
            }
        )
        spec_data: dict[str, Any] = {
            "schema_version": 4,
            "source_hash": source_hash,
            "prompt_type": resolved_prompt_type.value,
            "prompt": {"positive": normalized_positive},
            "manual_edited": True,
            "subjects": [],
            "scene": deepcopy(page_context.get("scene") or {}),
            "shot_plan": manual_plan_data,
            "reference_plan": {
                "schema_version": 1,
                "selector_version": "manual",
                "items": items,
                "omitted": [],
                "fallbacks": [],
                "warnings": [],
            },
            "required_capabilities": required_capabilities,
            "warnings": [],
            "compiler": {
                "key": compiler.compiler_key,
                "version": compiler.compiler_version,
            },
        }
        shot_plan = self.repository.add_shot_plan(
            page_id=page.id,
            prompt_type=resolved_prompt_type,
            context=page_context,
            context_hash=resolved_context_hash,
            planner_preset_id=None,
            plan=manual_plan_data,
            plan_hash=plan_hash,
            planner_model="manual",
            prompt_version="manual",
            commit=False,
        )
        saved = self.repository.add_image_spec(
            page_id=page.id,
            shot_plan_id=shot_plan.id,
            context_hash=resolved_context_hash,
            prompt_type=resolved_prompt_type,
            spec=spec_data,
            positive_prompt=normalized_positive,
            required_capabilities=required_capabilities,
            warnings=[],
            source_hash=source_hash,
            spec_hash=canonical_hash(spec_data),
            compiler_key=compiler.compiler_key,
            compiler_version=compiler.compiler_version,
            source=ImageSpecSource.MANUAL,
            commit=False,
        )
        self.repository.mark_pages_spec_ready([page.id], commit=False)
        self.repository.commit()
        refreshed_page = self.repository.get_page(page.id) or page
        refreshed_spec = self.repository.get_image_spec(saved.id) or saved
        payload = self._spec_payload(refreshed_spec, refreshed_page)
        payload.update(spec_stale=False, stale_reasons=[])
        return payload

    def update_image_spec(
        self,
        *,
        spec_id: int,
        proposal_id: int | None = None,
        positive_prompt: str,
        reference_asset_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        """人工微调单页 ImageSpec 的正向提示词与参考图选择，并追加保存为 manual 版本。"""

        spec = self.repository.get_image_spec(spec_id)
        if spec is None or spec.page is None:
            raise AppError(
                code="image_spec.not_found",
                status_code=404,
                debug_message=f"ImageSpec not found: {spec_id}",
            )
        self._require_current(spec)
        if proposal_id is not None:
            proposal = self.repository.get_image_spec_compilation(proposal_id)
            row = (proposal.page_results or {}).get(str(spec.page_id)) if proposal else None
            if (not row or row.get("manual_id") != spec.id or proposal.script_id != spec.page.script_id
                    or reference_asset_ids is None or self.current_page_context_hashes(
                        spec.page.script_id, page_ids=[spec.page_id]).get(spec.page_id) != row["context_hash"]):
                raise AppError("drawing.conflict", status_code=409)
        normalized_positive = positive_prompt.strip()
        if not normalized_positive:
            raise AppError("image_spec.prompt_invalid", status_code=422)

        spec_data = deepcopy(spec.spec or {})
        spec_data["prompt"] = {"positive": normalized_positive}
        spec_data["manual_edited"] = True

        required_capabilities = list(spec.required_capabilities or ["txt2img"])
        if reference_asset_ids is not None:
            deduped_ids = list(dict.fromkeys(int(item) for item in reference_asset_ids))
            items: list[dict[str, Any]] = []
            for order, asset_id in enumerate(deduped_ids, start=1):
                asset = self.repository.get_asset(asset_id)
                if (
                    asset is None
                    or asset.project_id != spec.page.project_id
                    or asset.status != ApprovalStatus.APPROVED
                    or asset.stored_object is None
                ):
                    raise AppError(
                        "image_spec.asset_invalid",
                        status_code=422,
                        params={"asset_id": asset_id},
                    )
                items.append(self._manual_reference_plan_item(asset, order))
            spec_data["reference_plan"] = {
                "schema_version": 1,
                "selector_version": "manual",
                "items": items,
                "omitted": [],
                "fallbacks": [],
                "warnings": [],
            }
            required_capabilities = [
                cap for cap in required_capabilities if cap != "reference_image"
            ]
            if items:
                required_capabilities.append("reference_image")
            required_capabilities = sorted(set(required_capabilities))
            spec_data["required_capabilities"] = required_capabilities

        # 人工编辑后对齐当前页面实时 context_hash，避免刚保存就误报过期。
        resolved_context_hash = spec.context_hash
        try:
            current_hashes = self.current_page_context_hashes(
                spec.page.script_id,
                page_ids=[spec.page_id],
            )
            if spec.page_id in current_hashes:
                resolved_context_hash = current_hashes[spec.page_id]
        except (ValueError, AppError):
            pass

        saved = self.repository.add_image_spec(
            page_id=spec.page_id,
            shot_plan_id=spec.shot_plan_id,
            context_hash=resolved_context_hash,
            prompt_type=spec.prompt_type,
            spec=spec_data,
            positive_prompt=normalized_positive,
            required_capabilities=required_capabilities,
            warnings=list(spec.warnings or []),
            source_hash=spec.source_hash,
            spec_hash=canonical_hash(spec_data),
            compiler_key=spec.compiler_key,
            compiler_version=spec.compiler_version,
            source=ImageSpecSource.MANUAL,
            commit=True,
        )
        payload = self._spec_payload(saved, spec.page)
        payload.update(spec_stale=False, stale_reasons=[])
        return payload

    def _require_current(self, spec: ImageSpec) -> None:
        current = self.repository.current_spec(spec.page_id, spec.prompt_type)
        if current is None or current.id != spec.id:
            raise AppError("drawing.conflict", status_code=409)

    def reset_image_spec(self, *, spec_id: int) -> dict[str, Any]:
        """放弃手工微调，基于同页同类型最近一次自动编译规格恢复为 compiled 版本。"""

        spec = self.repository.get_image_spec(spec_id)
        if spec is None or spec.page is None:
            raise AppError(
                code="image_spec.not_found",
                status_code=404,
                debug_message=f"ImageSpec not found: {spec_id}",
            )
        self._require_current(spec)
        target = spec
        if spec.source == ImageSpecSource.MANUAL:
            compiled = self.repository.get_latest_compiled_spec(
                page_id=spec.page_id,
                prompt_type=spec.prompt_type,
            )
            if compiled is None:
                raise AppError("image_spec.no_compiled_version", status_code=409)
            target = self.repository.add_image_spec(
                page_id=compiled.page_id,
                shot_plan_id=compiled.shot_plan_id,
                context_hash=compiled.context_hash,
                prompt_type=compiled.prompt_type,
                spec=deepcopy(compiled.spec or {}),
                positive_prompt=compiled.positive_prompt,
                required_capabilities=list(compiled.required_capabilities or []),
                warnings=deepcopy(compiled.warnings or []),
                source_hash=compiled.source_hash,
                spec_hash=compiled.spec_hash,
                compiler_key=compiled.compiler_key,
                compiler_version=compiled.compiler_version,
                source=ImageSpecSource.COMPILED,
                commit=True,
            )
        payload = self._spec_payload(target, spec.page)
        reasons: list[ImageSpecStaleReason] = []
        try:
            context = self._prepare_context(
                script_id=spec.page.script_id,
                shot_planner_preset_id=None,
                page_ids=[spec.page_id],
                require_review=False,
            )
            current_list = self._build_page_contexts(context)
            if current_list:
                reasons = self.spec_stale_reasons(target, current_list[0])
        except (ValueError, AppError):
            pass
        payload.update(spec_stale=bool(reasons), stale_reasons=reasons)
        return payload

    def spec_stale_reasons(
        self, spec: ImageSpec, current_context: dict[str, Any],
    ) -> list[ImageSpecStaleReason]:
        """只读比较来源，按用户可处理的输入分类解释过期；手工编辑页不受预设规则变更影响。"""

        reasons = []
        if spec.context_hash != canonical_hash(current_context):
            previous = spec.shot_plan.context or {}
            for fields, reason in (
                (("page_script", "scene_conditions"), ImageSpecStaleReason.PAGE_SCRIPT_CHANGED),
                (("characters",), ImageSpecStaleReason.CHARACTER_INPUTS_CHANGED),
                (("scene",), ImageSpecStaleReason.SCENE_INPUTS_CHANGED),
                (("prop_catalog",), ImageSpecStaleReason.PROP_INPUTS_CHANGED),
            ):
                if any(previous.get(field) != current_context.get(field) for field in fields):
                    reasons.append(reason)
            if not reasons:
                reasons.append(ImageSpecStaleReason.INPUTS_CHANGED)
        if (
            spec.source != ImageSpecSource.MANUAL
            and spec.source_hash != self.current_image_spec_source_hash(spec)
        ):
            reasons.append(ImageSpecStaleReason.PROMPT_RULES_CHANGED)
        return reasons

    def current_page_context_source_hash(self, script_id: int) -> str:
        """保留整批输入 Hash 用于审计，生成过期校验使用逐页 Hash。"""

        context = self._prepare_context(
            script_id=script_id,
            shot_planner_preset_id=None,
        )
        return canonical_hash(self._page_context_source_payload(context))

    def current_page_context_hashes(
        self, script_id: int, page_ids: list[int] | None = None,
    ) -> dict[int, str]:
        """从实时绑定重新构建页面来源；其它页修改不使本页规格过期。"""

        context = self._prepare_context(
            script_id=script_id,
            shot_planner_preset_id=None,
            page_ids=page_ids,
            require_review=False,
        )
        return {
            value["page_id"]: canonical_hash(value)
            for value in self._build_page_contexts(context)
        }

    def current_image_spec_source_hash(self, spec: ImageSpec) -> str:
        """按当前 Prompt 类型、预设与输出语言重算来源，用于生成前判定 stale。"""
        resolved_language = coerce_resolved_output_language(
            (spec.spec or {}).get("prompt_language"),
            default=ResolvedOutputLanguage.ENGLISH,
        )
        planner_preset = (
            self.repository.get_prompt_preset(spec.shot_plan.planner_preset_id)
            if spec.shot_plan.planner_preset_id is not None
            else None
        )
        current_plan_hash = self._shot_plan_source_hash(
            plan=spec.shot_plan.plan or {},
            prompt_type=spec.prompt_type,
            planner_preset=planner_preset,
            planner_model=spec.shot_plan.planner_model,
            output_language=resolved_language,
        )
        return self._image_spec_source_hash(
            context_hash=spec.context_hash,
            plan_hash=current_plan_hash,
            prompt_type=spec.prompt_type,
            output_language=resolved_language,
        )

    def _prepare_context(
        self,
        *,
        script_id: int,
        shot_planner_preset_id: int | None,
        page_ids: list[int] | None = None,
        require_review: bool = True,
    ) -> dict[str, Any]:
        """编译要求规划已确认且目标页面已审查通过；只读来源 Hash 查询允许待审查页。"""
        self.ensure_default_presets()
        script = self.repository.get_script(script_id)
        if script is None:
            raise AppError(
                code="script.not_found",
                status_code=404,
                debug_message=f"ComicScript not found: {script_id}",
            )
        if require_review and script.plan_status != ScriptPlanStatus.CONFIRMED:
            raise AppError(
                "script.plan_not_confirmed",
                status_code=409,
                debug_message=f"ComicScript {script_id} plan is not confirmed.",
            )
        pages = [
            page
            for page in self.repository.list_script_pages(script_id)
            if (page.visual_description or "").strip()
        ]
        if page_ids is not None:
            requested = set(page_ids)
            if not requested or requested - {page.id for page in pages}:
                raise AppError("image_generation.page_scope_invalid", status_code=400)
            pages = [page for page in pages if page.id in requested]
        if not pages:
            raise AppError(
                "script.pages_not_ready",
                status_code=409,
                debug_message=f"Script pages not found for script: {script_id}",
            )
        unreviewed_page_nos = [
            page.page_no
            for page in pages
            if page.script_review_status != PageScriptReviewStatus.PASSED
        ]
        if require_review and unreviewed_page_nos:
            page_list = ", ".join(str(page_no) for page_no in unreviewed_page_nos)
            raise AppError(
                "script.pages_not_reviewed",
                status_code=409,
                params={"pages": page_list},
                debug_message=(
                    f"Script {script_id} contains pages without passed supervisor "
                    f"review: {page_list}."
                ),
            )
        planner_preset = (
            self.repository.get_prompt_preset(
                shot_planner_preset_id,
                ImagePromptPresetKind.SHOT_PLANNER_SYSTEM_PROMPT,
            )
            if shot_planner_preset_id is not None
            else self.repository.get_default_prompt_preset(
                ImagePromptPresetKind.SHOT_PLANNER_SYSTEM_PROMPT
            )
        )
        if planner_preset is None:
            raise ValueError("ShotPlanner prompt preset is required.")
        assets = self.repository.list_project_assets(script.project_id, approved_only=True)
        asset_payloads = [self._asset_payload(asset) for asset in assets]
        assets_by_owner: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
        for asset in asset_payloads:
            owner_id = (
                asset["character_id"]
                if asset["entity_type"] == VisualEntityType.CHARACTER.value
                else (
                    asset["scene_id"]
                    if asset["entity_type"] == VisualEntityType.SCENE.value
                    else asset["prop_id"]
                )
            )
            if owner_id is not None:
                assets_by_owner[(asset["entity_type"], int(owner_id))].append(asset)
        props = self.repository.list_project_props(script.project_id)
        prop_catalog = [
            {
                "id": prop.id,
                "key": prop.prop_key,
                "name": prop.name,
                "description": prop.description,
                "assets": assets_by_owner.get((VisualEntityType.PROP.value, prop.id), []),
            }
            for prop in props
            if prop.status != ApprovalStatus.ARCHIVED
        ]
        active_llm = self.repository.get_active_llm_config()
        return {
            "script": script,
            "pages": pages,
            "planner_preset": planner_preset,
            "planner_system_prompt": self._planner_system_prompt(planner_preset),
            "global_system_prompt_hash": self._global_system_prompt_hash(),
            "assets": assets,
            "asset_payloads": asset_payloads,
            "assets_by_owner": assets_by_owner,
            "prop_catalog": prop_catalog,
            "scenes": self.repository.list_project_scenes(script.project_id),
            "llm_config_id": active_llm.id if active_llm else None,
            "llm_model": active_llm.default_model if active_llm else None,
        }

    def _build_page_contexts(self, context: dict[str, Any]) -> list[dict[str, Any]]:
        """逐页读取项目级角色、场景与服装绑定，不继承上一页临时状态。"""

        version = DrawingRepository(self.repository.session).for_render(script_id=context["script"].id)
        scenes_by_id = self._scene_baselines(context)
        page_contexts = []
        for page in context["pages"]:
            bound_scene = page.bound_scene or page.planned_scene
            if bound_scene is None or bound_scene.id not in scenes_by_id:
                raise ValueError(f"Page {page.page_no} has no bound scene.")
            characters = []
            bindings = []
            for section_char in sorted(
                page.visual_characters,
                key=lambda value: value.character.character_key if value.character else str(value.id),
            ):
                project_char = section_char.character
                if project_char is None:
                    raise ValueError(
                        f"ScriptSectionCharacter has no project character: {section_char.id}"
                    )
                selected_outfit = section_char.outfit_variant
                outfit = (
                    selected_outfit
                    if selected_outfit is not None
                    and selected_outfit.status == ApprovalStatus.APPROVED
                    else None
                )
                if outfit is not None:
                    outfit_state = self._outfit_state_payload(outfit, [])
                    accessories = ", ".join(
                        str(value) for value in outfit_state["accessories"]
                    )
                else:
                    outfit_state = {
                        "variant_id": None,
                        "key": "",
                        "name": "",
                        "description": (
                            section_char.current_clothing.strip()
                            or project_char.default_clothing.strip()
                        ),
                        "garment_components": [],
                        "layer_order": [],
                        "colors": [],
                        "materials": [],
                        "patterns": [],
                        "accessories": [],
                        "trigger_tokens": [],
                        "assets": [],
                        "garment_states": {},
                        "conditions": {},
                    }
                    accessories = (
                        section_char.current_accessories.strip()
                        or project_char.default_accessories.strip()
                    )
                characters.append(
                    {
                        "character_key": project_char.character_key,
                        "character_id": project_char.id,
                        "name": project_char.name or project_char.character_key,
                        "identity": {
                            "role": project_char.role,
                            "background": project_char.background,
                            "appearance": project_char.appearance,
                        },
                        "hairstyle": (
                            section_char.current_hairstyle.strip()
                            or project_char.default_hairstyle.strip()
                        ),
                        "outfit": outfit_state,
                        "accessories": {"description": accessories, "states": {}},
                        "identity_assets": context["assets_by_owner"].get(
                            (VisualEntityType.CHARACTER.value, project_char.id), []
                        ),
                        "conditions": {},
                        "held_props": [],
                        "held_prop_assets": [],
                        "section_context": {
                            "temporary_changes": section_char.temporary_changes,
                        },
                    }
                )
                bindings.append(
                    {
                        "section_character_id": section_char.id,
                        "character_id": project_char.id,
                        "outfit_variant_id": selected_outfit.id if selected_outfit else None,
                        "outfit_status": selected_outfit.status.value if selected_outfit else None,
                        "outfit_version": selected_outfit.version if selected_outfit else None,
                    }
                )
            page_scene = deepcopy(scenes_by_id[bound_scene.id])
            page_contexts.append(
                {
                    "schema_version": 3,
                    "context_builder_version": self.PAGE_CONTEXT_VERSION,
                    "page_id": page.id,
                    "page_no": page.page_no,
                    "style_revision": version.style_revision if version else None,
                    "page_script": self._page_payload(page),
                    "characters": characters,
                    "scene": page_scene,
                    "scene_conditions": page_scene_conditions(page),
                    "prop_catalog": deepcopy(context["prop_catalog"]),
                    "source_bindings": {
                        "section_id": page.section_id,
                        "scene_id": bound_scene.id,
                        "scene_status": bound_scene.status.value,
                        "characters": bindings,
                    },
                }
            )
        return page_contexts

    def _scene_baselines(self, context: dict[str, Any]) -> dict[int, dict[str, Any]]:
        result: dict[int, dict[str, Any]] = {}
        for scene in context["scenes"]:
            approved = scene.status == ApprovalStatus.APPROVED
            result[scene.id] = {
                "scene_id": scene.id,
                "scene_key": scene.scene_key,
                "name": scene.name,
                "location_type": scene.location_type,
                "time": "",
                "lighting": "",
                "weather": "",
                "environment_details": scene.environment_details,
                "color_palette": scene.color_palette,
                "landmarks": list(scene.landmarks or []) if approved else [],
                "spatial_relations": deepcopy(scene.spatial_relations or {}) if approved else {},
                "object_states": {},
                "light_states": {},
                "camera_presets": list(scene.camera_presets or []) if approved else [],
                "assets": context["assets_by_owner"].get(
                    (VisualEntityType.SCENE.value, scene.id), []
                ),
            }
        return result

    def _compile_prompt_spec(
        self,
        *,
        page: ComicPage,
        page_context: dict[str, Any],
        page_context_hash: str,
        shot_plan: PageShotPlan,
        prompt_type: ImagePromptType,
        reference_plan: dict[str, Any] | None = None,
        output_language: ResolvedOutputLanguage = ResolvedOutputLanguage.ENGLISH,
    ) -> ImageSpec:
        plan_data = deepcopy(shot_plan.plan or {})
        combined_source_hash = self._image_spec_source_hash(
            context_hash=page_context_hash,
            plan_hash=shot_plan.plan_hash,
            prompt_type=prompt_type,
            output_language=output_language,
        )
        compiler = compiler_for_prompt_type(prompt_type)
        compiled = compiler.compile(
            snapshot=page_context,
            shot_plan=plan_data,
            source_hash=combined_source_hash,
            reference_plan=reference_plan,
            output_language=output_language,
        )
        return self.repository.add_image_spec(
            page_id=page.id,
            shot_plan_id=shot_plan.id,
            context_hash=page_context_hash,
            prompt_type=prompt_type,
            spec=compiled.spec,
            positive_prompt=compiled.positive_prompt,
            required_capabilities=compiled.required_capabilities,
            warnings=compiled.warnings,
            source_hash=combined_source_hash,
            spec_hash=compiled.spec_hash,
            compiler_key=compiler.compiler_key,
            compiler_version=compiler.compiler_version,
        )

    # Payload helpers ---------------------------------------------------
    def _image_spec_source_hash(
        self,
        *,
        context_hash: str,
        plan_hash: str,
        prompt_type: ImagePromptType,
        output_language: ResolvedOutputLanguage = ResolvedOutputLanguage.ENGLISH,
    ) -> str:
        """来源锁定页面上下文、镜头、选图规则与输出语言（不再绑定负向预设）。"""

        compiler = compiler_for_prompt_type(prompt_type)
        resolved_language = coerce_resolved_output_language(
            output_language,
            default=ResolvedOutputLanguage.ENGLISH,
        )
        return canonical_hash(
            {
                "context_hash": context_hash,
                "plan_hash": plan_hash,
                "prompt_type": prompt_type.value,
                "prompt_language": resolved_language.value,
                "reference_language_prompt_hash": canonical_hash(
                    PromptLoader.load(
                        "qwen21_reference_prompt_zh.json"
                        if resolved_language == ResolvedOutputLanguage.CHINESE
                        else "qwen21_reference_prompt.json",
                    )
                ),
                "compiler": {
                    "key": compiler.compiler_key,
                    "version": compiler.compiler_version,
                },
                "reference_selector_version": ReferenceSelectionService.VERSION,
            }
        )

    def _planner_system_prompt(self, preset: ImagePromptPreset) -> str:
        """Shot 设置覆盖同时用于实际调用与来源 Hash，避免准备复用旧镜头计划。"""
        content = ComicRepository(self.repository.session).get_system_prompt_content(
            SystemPromptKey.SHOT_PLANNER, fallback=preset.content,
        )
        return content if content is not None else PromptLoader.load("shot_planner_prompt.md")

    def _global_system_prompt_hash(self) -> str:
        """全局上下文参与生成来源；API Key 从不进入来源或快照。"""
        config = self.repository.get_active_llm_config()
        content = model_prompt_overrides(config).get(config.default_model, default_model_system_prompt(config)) if config else ""
        return canonical_hash(content.strip())

    def _shot_plan_source_hash(
        self,
        *,
        plan: dict[str, Any],
        prompt_type: ImagePromptType = ImagePromptType.NATURAL_LANGUAGE,
        planner_preset: ImagePromptPreset | dict[str, Any] | None,
        planner_model: str | None,
        planner_system_prompt: str | None = None,
        global_system_prompt_hash: str | None = None,
        output_language: ResolvedOutputLanguage = ResolvedOutputLanguage.ENGLISH,
    ) -> str:
        """镜头计划 Hash 同时锁定计划内容、目标 prompt_type、输出语言和产生它的 Agent/Prompt/模型。"""

        resolved_language = coerce_resolved_output_language(
            output_language,
            default=ResolvedOutputLanguage.ENGLISH,
        )
        if isinstance(planner_preset, dict):
            planner_preset_payload: dict[str, Any] | None = {
                "id": planner_preset["id"],
                "kind": planner_preset["kind"],
                "content_hash": canonical_hash(planner_system_prompt or ""),
            }
        elif planner_preset is not None:
            planner_preset_payload = {
                "id": planner_preset.id,
                "kind": planner_preset.kind.value,
                "content_hash": canonical_hash(
                    planner_system_prompt
                    if planner_system_prompt is not None
                    else self._planner_system_prompt(planner_preset)
                ),
            }
        else:
            planner_preset_payload = None
        # 标签协议独立于用户预设，变更时仅更新含标签的镜头计划。
        protocol = {}
        if prompt_type in (ImagePromptType.TAG, ImagePromptType.HYBRID):
            protocol["tag_protocol"] = build_output_language_protocol(resolved_language, scope="shot_planner")
        return canonical_hash(
            {
                **protocol,
                "plan": plan,
                "prompt_type": prompt_type.value,
                "output_language": resolved_language.value,
                "planner_preset": planner_preset_payload,
                "agent": {
                    "key": "shot_planner_agent",
                    "version": ShotPlannerAgent.VERSION,
                    "prompt_version": self.PROMPT_VERSION,
                    "llm_model": planner_model,
                    "global_system_prompt_hash": global_system_prompt_hash if global_system_prompt_hash is not None else self._global_system_prompt_hash(),
                },
            }
        )

    def _page_context_source_payload(
        self, context: dict[str, Any], page_contexts: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """来源包含真实页设定和参考资产。"""

        return {
            "schema_version": 3,
            "context_builder_version": self.PAGE_CONTEXT_VERSION,
            "script_id": context["script"].id,
            "pages": page_contexts if page_contexts is not None else self._build_page_contexts(context),
        }

    @staticmethod
    def _page_payload(page: ComicPage) -> dict[str, Any]:
        bound_scene = page.bound_scene or page.planned_scene
        return {
            "scene_conditions": page_scene_conditions(page),
            "page_id": page.id,
            "page_no": page.page_no,
            "section_no": page.section.section_no if page.section else None,
            "scene_key": bound_scene.scene_key if bound_scene else "",
            "character_keys": sorted(
                section_char.character.character_key
                for section_char in page.visual_characters
                if section_char.character is not None
            ),
            "visual_description": page.visual_description or "",
            "composition": page.composition or "",
            "temporary_state": page.temporary_state or "",
            # dialogue 仅作为 ShotPlanner 理解剧情的上下文，不绘制成画面文字。
            "dialogue": page.dialogue or "无",
        }

    def _outfit_payload(
        self,
        item: OutfitVariant,
        assets: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return {
            "id": item.id,
            "character_id": item.character_id,
            "key": item.key,
            "version": item.version,
            "name": item.name,
            "status": item.status.value,
            "garment_components": list(item.garment_components or []),
            "layer_order": list(item.layer_order or []),
            "colors": list(item.colors or []),
            "materials": list(item.materials or []),
            "patterns": list(item.patterns or []),
            "accessories": list(item.accessories or []),
            "trigger_tokens": list(item.trigger_tokens or []),
            "assets": assets,
        }

    def _outfit_description(self, item: OutfitVariant) -> str:
        values = (
            list(item.garment_components or [])
            + list(item.colors or [])
            + list(item.materials or [])
            + list(item.patterns or [])
        )
        return ", ".join(str(value) for value in values if str(value).strip()) or item.name

    def _outfit_state_payload(
        self,
        item: OutfitVariant,
        assets: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """把获批服装版本展开为本页只读造型，不携带其它页面的临时状态。"""

        payload = self._outfit_payload(item, assets)
        return {
            "variant_id": item.id,
            "version": item.version,
            "key": item.key,
            "garment_states": {},
            "conditions": {},
            "name": item.name,
            "description": self._outfit_description(item),
            "garment_components": payload["garment_components"],
            "layer_order": payload["layer_order"],
            "colors": payload["colors"],
            "materials": payload["materials"],
            "patterns": payload["patterns"],
            "accessories": payload["accessories"],
            "trigger_tokens": payload["trigger_tokens"],
            "assets": assets,
        }

    @staticmethod
    def _asset_payload(asset: VisualAsset) -> dict[str, Any]:
        return {
            "id": asset.id,
            "entity_type": asset.entity_type.value,
            "character_id": asset.character_id,
            "scene_id": asset.scene_id,
            "prop_id": asset.prop_id,
            "outfit_variant_id": asset.outfit_variant_id,
            "role": asset.role.value,
            "object_id": asset.object_id,
            "object_key": asset.stored_object.key if asset.stored_object else None,
            "object_url": object_url(asset.object_id),
            "sha256": asset.sha256,
            "version": asset.version,
            "mime_type": asset.mime_type,
            "width": asset.width,
            "height": asset.height,
            "derived_from_asset_id": asset.derived_from_asset_id,
        }

    @classmethod
    def _manual_reference_plan_item(
        cls, asset: VisualAsset, order: int
    ) -> dict[str, Any]:
        category = asset.entity_type.value
        owner_id = asset.character_id or asset.scene_id or asset.prop_id
        owner_key = str(owner_id or "")
        owner_name = owner_key
        if asset.entity_type == VisualEntityType.CHARACTER and asset.character is not None:
            owner_key = asset.character.character_key
            owner_name = asset.character.name or owner_key
        elif asset.entity_type == VisualEntityType.SCENE and asset.scene is not None:
            owner_key = asset.scene.scene_key
            owner_name = asset.scene.name or owner_key
        elif asset.entity_type == VisualEntityType.PROP and asset.prop is not None:
            owner_key = asset.prop.prop_key
            owner_name = asset.prop.name or owner_key
        purpose = {
            VisualEntityType.CHARACTER: ReferencePurpose.IDENTITY,
            VisualEntityType.SCENE: ReferencePurpose.SCENE,
            VisualEntityType.PROP: ReferencePurpose.PROP,
        }[asset.entity_type]
        payload = cls._asset_payload(asset)
        payload.update(
            {
                "asset_id": asset.id,
                "order": order,
                "owner": {
                    "category": category,
                    "id": owner_id,
                    "key": owner_key,
                    "name": owner_name,
                },
                "purpose": purpose.value,
                "reason": "Use this manually selected reference image.",
                "reason_code": "reference.selection.manual",
                "priority": order,
                "is_primary": True,
                "is_required": True,
            }
        )
        return payload

    @staticmethod
    def _available_controls(snapshot: dict[str, Any]) -> list[str]:
        roles = {
            asset.get("role")
            for asset in (snapshot.get("scene") or {}).get("assets", [])
        }
        for character in snapshot.get("characters", []):
            roles.update(asset.get("role") for asset in character.get("identity_assets", []))
            roles.update(
                asset.get("role") for asset in (character.get("outfit") or {}).get("assets", [])
            )
        controls = {CONTROL_ROLES[role] for role in roles if role in CONTROL_ROLES}
        return sorted(controls)

    @staticmethod
    def _shot_plan_payload(plan: PageShotPlan, page: ComicPage) -> dict[str, Any]:
        return {
            "id": plan.id,
            "page_id": page.id,
            "page_no": page.page_no,
            "plan": deepcopy(plan.plan or {}),
            "plan_hash": plan.plan_hash,
            "created_at": plan.created_at.isoformat(),
        }

    @staticmethod
    def _spec_payload(spec: ImageSpec, page: ComicPage) -> dict[str, Any]:
        bound_scene = page.bound_scene or page.planned_scene
        return {
            "id": spec.id,
            "page_id": page.id,
            "page_no": page.page_no,
            "shot_plan_id": spec.shot_plan_id,
            "context_hash": spec.context_hash,
            "prompt_type": spec.prompt_type.value,
            "source": spec.source.value,
            "spec": deepcopy(spec.spec or {}),
            "positive_prompt": spec.positive_prompt,
            "required_capabilities": list(spec.required_capabilities or []),
            "warnings": deepcopy(spec.warnings or []),
            "source_hash": spec.source_hash,
            "spec_hash": spec.spec_hash,
            "compiler_key": spec.compiler_key,
            "compiler_version": spec.compiler_version,
            "created_at": spec.created_at.isoformat(),
            "updated_at": spec.updated_at.isoformat(),
            "plan_beat": page.plan_beat or "",
            "script_scene_name": bound_scene.name if bound_scene is not None else None,
            "script_visual_description": page.visual_description,
            "script_composition": page.composition,
            "script_dialogue": page.dialogue,
        }
