import asyncio
from contextlib import suppress
from copy import deepcopy
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from backend.agents.page_script_writer_agent import PageScriptWriterAgent
from backend.agents.script_planning_agent import ScriptPlanningAgent
from backend.agents.script_supervisor_agent import ScriptSupervisorAgent, JEV_REVIEW_CONCURRENCY, LLM_REVIEW_CONCURRENCY
from backend.api.schemas.script import ScriptPageReviewAnnotation
from backend.api.serializers.scripts import (
    extract_blocked_review_annotations,
    serialize_script_page,
    serialize_script_section,
)
from backend.decision_clients.factory import get_jev_config_snapshot
from backend.decision_clients.models import JevConfigInput
from backend.models.script_review_rules import ScriptReviewRuleSnapshot
from backend.utils.script_review_rule_loader import (
    default_script_review_rules,
    get_script_review_rule_snapshot,
)
from backend.i18n.errors import AppError
from backend.jobs.models import BackgroundJob
from backend.jobs.repository import JobRepository
from backend.llm_clients.factory import (
    LLMConfigInput,
    build_llm_config_input,
    default_llm_config_input,
    get_active_chat_config_snapshot,
)
from backend.models.comic import (
    ComicPage,
    ComicProject,
    OutlineCharacter,
    OutlineVersion,
    ScriptCharacter,
    ScriptGenerationTask,
    ScriptScene,
    ScriptSection,
)
from backend.models.enums import (
    JobKind,
    JobLane,
    JobTargetType,
    PageScriptReviewStatus,
    PageScriptSource,
    ScriptReviewSource,
    ScriptReviewStageStatus,
    ScriptGenerationMode,
    ScriptGenerationTaskStatus,
    ScriptSectionStatus,
    VisualEntityType,
)
from backend.models.scene_conditions import SceneConditions, page_scene_conditions
from backend.repositories.reference_subject_repository import ReferenceSubjectRepository
from backend.repositories.comic_repository import ComicRepository, KEEP_EXISTING_VALUE
from backend.repositories.visual_settings_repository import VisualSettingsRepository
from backend.services.visual_settings_service import (
    VisualSettingsDraftSummary,
    VisualSettingsService,
)
from backend.utils.prompt_loader import PromptLoader


AgentResultT = TypeVar("AgentResultT")
logger = logging.getLogger(__name__)


async def await_with_cancel(
    cancel_token: asyncio.Event | None,
    coro: Awaitable[AgentResultT],
) -> tuple[bool, AgentResultT | None]:
    """等待异步 Agent 调用并监听取消令牌；取消时立即中止在途请求并收尾。"""

    if cancel_token is None:
        return False, await coro
    if cancel_token.is_set():
        close = getattr(coro, "close", None)
        if callable(close):
            close()
        return True, None

    agent_task = asyncio.create_task(coro)
    cancel_task = asyncio.create_task(cancel_token.wait())
    try:
        done, _ = await asyncio.wait(
            {agent_task, cancel_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if cancel_task in done or cancel_token.is_set():
            if not agent_task.done():
                agent_task.cancel()
            with suppress(asyncio.CancelledError):
                await agent_task
            return True, None
        return False, agent_task.result()
    finally:
        if not cancel_task.done():
            cancel_task.cancel()
            with suppress(asyncio.CancelledError):
                await cancel_task
        if not agent_task.done():
            agent_task.cancel()
            await asyncio.gather(agent_task, return_exceptions=True)


class SectionGenerationError(Exception):
    """分段生成失败，并携带本次应标记为异常的页码与稳定业务错误码。"""

    def __init__(
        self,
        message: str,
        *,
        page_nos: list[int],
        code: str = "script.section_pages_invalid",
    ):
        super().__init__(message)
        self.page_nos = page_nos
        self.code = code


@dataclass
class ScriptConcurrency:
    """单次运行共享名额；写作和审查分开，切换阶段时不能同时持有。"""

    generation: asyncio.Semaphore
    review: asyncio.Semaphore
    decision: asyncio.Semaphore
    llm: asyncio.Semaphore

    @classmethod
    def create(cls, section_limit: int) -> "ScriptConcurrency":
        return cls(
            asyncio.Semaphore(section_limit),
            asyncio.Semaphore(section_limit),
            asyncio.Semaphore(JEV_REVIEW_CONCURRENCY),
            asyncio.Semaphore(LLM_REVIEW_CONCURRENCY),
        )


@dataclass(frozen=True)
class SectionSnapshot:
    """并发 worker 使用的不可变分段摘要，绝不持有 ORM 实例或数据库会话。"""

    id: int
    task_id: int
    section_no: int
    page_start: int
    page_end: int
    title: str
    description: str
    status: str

    def to_agent_payload(self, page_plan: list[dict] | None = None) -> dict:
        return {
            "id": self.id,
            "task_id": self.task_id,
            "section_no": self.section_no,
            "page_start": self.page_start,
            "page_end": self.page_end,
            "title": self.title,
            "description": self.description,
            "status": self.status,
            "page_plan": deepcopy(list(page_plan or [])),
        }


@dataclass(frozen=True)
class SectionGenerationWork:
    """单分段并发写作与监督所需的全部不可变输入快照。"""

    section: SectionSnapshot
    writer_visual_context: dict
    review_visual_context: dict
    previous_context: dict
    target_page_nos: tuple[int, ...]
    writable_page_nos: tuple[int, ...]
    manual_page_nos: tuple[int, ...]
    existing_pages_by_no: dict[int, dict]


@dataclass(frozen=True)
class SectionReviewWork:
    """单分段并发复审所需的不可变输入快照。"""

    section: SectionSnapshot
    visual_context: dict
    pages: tuple[dict, ...]


class ScriptService:
    """分页脚本业务服务，负责任务校验提交、原子规划落库、页面脚本读写与编排。"""

    def __init__(self, repository: ComicRepository):
        """注入 Repository，Agent 生成结果统一由 Service 决定如何落库。"""

        self.repository = repository

    def get_script_task(self, task_id: int) -> ScriptGenerationTask:
        """读取脚本生成任务；不存在时抛出明确错误。"""

        task = self.repository.get_script_task(task_id)
        if task is None:
            raise ValueError(f"ScriptGenerationTask not found: {task_id}")
        return task

    def list_project_pages(self, *, project_id: int) -> list[ComicPage]:
        """读取项目页面脚本，供 API 展示生成结果。"""

        self._get_project(project_id)
        return self.repository.list_project_pages(project_id)

    def list_script_tasks(
        self,
        *,
        project_id: int,
        outline_version_id: int | None = None,
        mode: ScriptGenerationMode | None = None,
        status: ScriptGenerationTaskStatus | None = None,
    ) -> list[ScriptGenerationTask]:
        """读取项目下脚本任务；分页脚本页会按大纲版本筛选。"""

        self._get_project(project_id)
        if outline_version_id is not None:
            outline_version = self.repository.get_outline_version(outline_version_id)
            if outline_version is None:
                raise ValueError(f"OutlineVersion not found: {outline_version_id}")
            if outline_version.session.project_id != project_id:
                raise ValueError("OutlineVersion does not belong to project.")
        return self.repository.list_script_tasks(
            project_id=project_id,
            outline_version_id=outline_version_id,
            mode=mode,
            status=status,
        )

    def list_script_task_pages(self, *, task_id: int) -> list[ComicPage]:
        """读取指定脚本任务下的页面脚本，避免项目级页面混入其它任务。"""

        self.get_script_task(task_id)
        return self.repository.list_script_task_pages(task_id)

    def list_script_scenes(self, *, task_id: int) -> list[ScriptScene]:
        """读取指定脚本任务下的中心化场景设定。"""

        self.get_script_task(task_id)
        return self.repository.list_script_scenes(task_id)

    def list_script_characters(self, *, task_id: int) -> list[ScriptCharacter]:
        """读取指定脚本任务下的中心化角色设定。"""

        self.get_script_task(task_id)
        return self.repository.list_script_characters(task_id)

    def upsert_manual_page_script(
        self,
        *,
        project_id: int,
        page_no: int,
        task_id: int | None = None,
        summary: str,
        characters: str,
        clothing: str,
        scene: str,
        composition: str,
        character_action: str,
        dialogue: str,
        scene_id: int | None = None,
        character_ids: list[int] | None = None,
        scene_conditions: dict | None = None,
    ) -> ComicPage:
        """人工新增或更新结构化单页脚本；生成任务结束后由前端编辑使用。"""

        self._get_project(project_id)
        page_payload = self._normalize_manual_page_payload(
            summary=summary,
            characters=characters,
            clothing=clothing,
            scene=scene,
            composition=composition,
            character_action=character_action,
            dialogue=dialogue,
        )
        existing = (self.repository.get_script_task_page(task_id=task_id, page_no=page_no)
                    if task_id is not None else self.repository.get_project_page(project_id=project_id, page_no=page_no))
        task = (self.get_script_task(task_id) if task_id is not None else
                existing.section.task if existing is not None and existing.section is not None else
                self.repository.get_latest_script_task_for_project(project_id))
        if task is not None and task.project_id == project_id and self._task_has_active_job_or_running(task):
            raise AppError("script.edit_running", status_code=409)
        if scene_id is None and (existing is None or existing.scene_id is None):
            raise AppError("script.scene_required", status_code=422)
        selected_scene_id = scene_id if scene_id is not None else existing.scene_id
        selected_scene = self.repository.get_script_scene(selected_scene_id)
        if (task is None or task.project_id != project_id or selected_scene is None
                or selected_scene.task_id != task.id or selected_scene.task.project_id != project_id):
            raise AppError("script.scene_binding_invalid", status_code=422)
        if page_no < 1 or page_no > task.total_pages:
            raise ValueError("page_no must be between 1 and task.total_pages")
        if (
            task.mode == ScriptGenerationMode.SINGLE
            and task.target_page_no is not None
            and page_no != task.target_page_no
        ):
            raise ValueError("page_no must be between 1 and task.total_pages")
        section = self.repository.find_section_for_page(task_id=task.id, page_no=page_no)
        if character_ids is not None:
            if len(set(character_ids)) != len(character_ids) or any(type(value) is not int or value <= 0 for value in character_ids):
                raise AppError("script.character_binding_invalid", status_code=422)
            available = {character.id for character in self.repository.list_script_section_characters(section.id)} if section is not None else set()
            if not set(character_ids) <= available:
                raise AppError("script.character_binding_invalid", status_code=422)
        if scene_conditions is not None:
            scene_conditions = SceneConditions.model_validate(scene_conditions).model_dump()
        elif existing is not None and selected_scene_id != existing.scene_id and existing.scene_conditions is None:
            # 改绑不应让省略的条件隐式变成新场景的旧默认值。
            scene_conditions = page_scene_conditions(existing)
        # 所有归属与输入校验通过后才能创建缺失分段，拒绝请求不留下空分段。
        if section is None:
            section = self._resolve_manual_section(project_id=project_id, page_no=page_no, task_id=task.id)
        return self.repository.upsert_page_script(
            project_id=project_id,
            page_no=page_no,
            section_id=section.id,
            scene_id=selected_scene_id,
            character_ids=character_ids,
            scene_conditions=scene_conditions,
            script_source=PageScriptSource.MANUAL,
            **page_payload,
        )

    def clear_page_script(
        self,
        *,
        project_id: int,
        page_no: int,
        task_id: int | None = None,
    ) -> ComicPage:
        """人工清空单页脚本；不删除页面行，避免破坏后续关联数据。"""

        self._get_project(project_id)
        if task_id is not None:
            task = self.get_script_task(task_id)
            if task.project_id != project_id:
                raise ValueError("ScriptGenerationTask does not belong to project.")
            if self._task_has_active_job_or_running(task):
                raise AppError("script.edit_running", status_code=409)
            page = self.repository.get_script_task_page(task_id=task_id, page_no=page_no)
            if page is None:
                raise ValueError(f"ComicPage not found for task {task_id}: {page_no}")
            return self.repository.clear_page_script_by_id(page.id)
        page = self.repository.get_project_page(project_id=project_id, page_no=page_no)
        if page is None:
            raise ValueError(f"ComicPage not found for project {project_id}: {page_no}")
        if page.section is not None:
            task = self.repository.get_script_task(page.section.task_id)
            if task is not None and self._task_has_active_job_or_running(task):
                raise AppError("script.edit_running", status_code=409)
        return self.repository.clear_page_script_by_id(page.id)

    def delete_project_pages(self, *, project_id: int) -> None:
        """硬删除当前项目的全部页面数据行，供前端“删除全部脚本”使用。"""

        self._get_project(project_id)
        if self._project_has_active_script_job_or_running(project_id):
            raise AppError("script.edit_running", status_code=409)
        self.repository.delete_project_pages(project_id)

    def list_script_task_sections(self, *, task_id: int) -> list[ScriptSection]:
        """读取脚本任务下的分段内容，供前端后续按分段展示页面。"""

        self.get_script_task(task_id)
        return self.repository.list_script_sections(task_id)

    def delete_script_task_sections(self, *, task_id: int) -> None:
        """删除脚本任务下全部分段，并同步删除分段下的页面脚本。"""

        task = self.get_script_task(task_id)
        if self._task_has_active_job_or_running(task):
            raise AppError("script.edit_running", status_code=409)
        self.repository.delete_script_task_sections(task_id)

    def _task_has_active_job_or_running(self, task: ScriptGenerationTask) -> bool:
        """判断脚本任务是否正在排队/执行生成或复审，防止并发期间发生人工编辑写冲突。"""

        if task.status == ScriptGenerationTaskStatus.RUNNING:
            return True
        session = getattr(self.repository, "session", None)
        if session is None:
            return False
        return (
            JobRepository(session).get_active_job(
                JobTargetType.SCRIPT_GENERATION_TASK.value,
                task.id,
            )
            is not None
        )

    def _project_has_active_script_job_or_running(self, project_id: int) -> bool:
        """判断项目下是否存在任何排队/运行中的脚本生成或复审任务。"""

        if (
            hasattr(self.repository, "has_running_script_task_for_project")
            and self.repository.has_running_script_task_for_project(project_id)
        ):
            return True
        session = getattr(self.repository, "session", None)
        if session is None:
            return False
        return bool(
            JobRepository(session).list_jobs(
                project_id=project_id,
                target_type=JobTargetType.SCRIPT_GENERATION_TASK.value,
                active=True,
                limit=1,
            )
        )

    def _freeze_common_job_params(self) -> dict[str, Any]:
        """在提交事务内冻结规则快照、并发上限与模型配置 ID；严禁把 API Key 写入 params。"""

        session = getattr(self.repository, "session", None)
        rules_snapshot = get_script_review_rule_snapshot(session=session)
        section_limit = max(
            1,
            min(20, int(self.repository.get_app_settings().script_section_max_concurrency)),
        )
        llm_config_id: int | None = None
        if hasattr(self.repository, "get_active_llm_config"):
            active_llm = self.repository.get_active_llm_config()
            if active_llm is not None:
                llm_config_id = active_llm.id
        return {
            "rules_snapshot": [rule.model_dump(mode="json") for rule in rules_snapshot.rules],
            "section_max_concurrency": section_limit,
            "llm_config_id": llm_config_id,
        }

    @staticmethod
    def rules_snapshot_from_params(
        params: dict[str, Any],
        *,
        session: Any | None = None,
    ) -> ScriptReviewRuleSnapshot:
        """从 Job 冻结参数重建不可变审查规则快照；仅旧参数缺失时在当前短会话内回退读取。"""

        raw = params.get("rules_snapshot")
        if isinstance(raw, list):
            return ScriptReviewRuleSnapshot.from_rules(raw)
        if isinstance(raw, dict) and isinstance(raw.get("rules"), list):
            return ScriptReviewRuleSnapshot.from_rules(raw["rules"])
        return get_script_review_rule_snapshot(session=session)

    def load_llm_config_for_job(self, llm_config_id: int | None) -> LLMConfigInput:
        """按冻结配置 ID 加载本次运行的不可变模型配置快照，不在 params 中保存凭据。"""

        if llm_config_id is not None and hasattr(self.repository, "get_llm_config"):
            config = self.repository.get_llm_config(int(llm_config_id))
            if config is not None:
                return build_llm_config_input(config, thinking_enabled=False)
        return self._resolve_llm_config(thinking_enabled=False, read_only=True)

    def load_jev_config_for_job(self) -> JevConfigInput:
        """在运行起点通过短会话读取 Jev 决策配置快照，供并发分段共享。"""

        session = getattr(self.repository, "session", None)
        return get_jev_config_snapshot(session=session)

    def submit_single_page_script_task(
        self,
        *,
        project_id: int,
        page_no: int,
        total_pages: int,
        outline_version_id: int | None = None,
        user_requirement: str | None = None,
    ) -> tuple[ScriptGenerationTask, BackgroundJob]:
        """单事务完成参数校验、冻结快照、创建单页脚本任务并提交后台 llm Job。"""

        self._validate_page_args(page_no=page_no, total_pages=total_pages)
        outline_version = self._resolve_outline_version(
            project_id=project_id,
            outline_version_id=outline_version_id,
        )
        frozen = self._freeze_common_job_params()
        task = self.repository.create_script_task(
            project_id=project_id,
            outline_version_id=outline_version.id,
            mode=ScriptGenerationMode.SINGLE,
            status=ScriptGenerationTaskStatus.PENDING,
            total_pages=total_pages,
            target_page_no=page_no,
            user_requirement=user_requirement,
            commit=False,
        )
        params = {
            **frozen,
            "task_id": task.id,
            "mode": ScriptGenerationMode.SINGLE.value,
            "target_page_no": page_no,
            "user_requirement": user_requirement or "",
            "is_continue": False,
        }
        job = JobRepository(self.repository.session).create_job(
            kind=JobKind.SCRIPT_GENERATION,
            lane=JobLane.LLM,
            project_id=project_id,
            target_type=JobTargetType.SCRIPT_GENERATION_TASK.value,
            target_id=task.id,
            params=params,
            commit=False,
        )
        self.repository.session.commit()
        self.repository.session.refresh(task)
        self.repository.session.refresh(job)
        return task, job

    def submit_batch_script_task(
        self,
        *,
        project_id: int,
        total_pages: int,
        outline_version_id: int | None = None,
        user_requirement: str | None = None,
    ) -> tuple[ScriptGenerationTask, BackgroundJob]:
        """单事务完成参数校验、冻结快照、创建批量脚本任务并提交后台 llm Job。"""

        self._validate_total_pages(total_pages)
        outline_version = self._resolve_outline_version(
            project_id=project_id,
            outline_version_id=outline_version_id,
        )
        frozen = self._freeze_common_job_params()
        task = self.repository.create_script_task(
            project_id=project_id,
            outline_version_id=outline_version.id,
            mode=ScriptGenerationMode.BATCH,
            status=ScriptGenerationTaskStatus.PENDING,
            total_pages=total_pages,
            user_requirement=user_requirement,
            commit=False,
        )
        params = {
            **frozen,
            "task_id": task.id,
            "mode": ScriptGenerationMode.BATCH.value,
            "target_page_no": None,
            "user_requirement": user_requirement or "",
            "is_continue": False,
        }
        job = JobRepository(self.repository.session).create_job(
            kind=JobKind.SCRIPT_GENERATION,
            lane=JobLane.LLM,
            project_id=project_id,
            target_type=JobTargetType.SCRIPT_GENERATION_TASK.value,
            target_id=task.id,
            params=params,
            commit=False,
        )
        self.repository.session.commit()
        self.repository.session.refresh(task)
        self.repository.session.refresh(job)
        return task, job

    def submit_continue_script_task(
        self,
        *,
        task_id: int,
        user_requirement: str | None = None,
    ) -> tuple[ScriptGenerationTask, BackgroundJob]:
        """单事务校验并续跑未完成的批量或单页脚本任务，同目标活跃任务互斥。"""

        task = self.get_script_task(task_id)
        job_repo = JobRepository(self.repository.session)
        if (
            job_repo.get_active_job(JobTargetType.SCRIPT_GENERATION_TASK.value, task.id)
            is not None
        ):
            raise AppError(
                "job.already_active",
                status_code=409,
                debug_message=f"Active background job already exists for script_generation_task:{task.id}",
            )
        if task.outline_version_id is None:
            raise ValueError("OutlineVersion not found: None")
        outline_version = self.repository.get_outline_version(task.outline_version_id)
        if outline_version is None:
            raise ValueError(f"OutlineVersion not found: {task.outline_version_id}")

        frozen = self._freeze_common_job_params()
        effective_requirement = (
            user_requirement if user_requirement is not None else (task.user_requirement or "")
        )
        params = {
            **frozen,
            "task_id": task.id,
            "mode": task.mode.value,
            "target_page_no": task.target_page_no,
            "user_requirement": effective_requirement,
            "is_continue": True,
        }
        job = job_repo.create_job(
            kind=JobKind.SCRIPT_GENERATION,
            lane=JobLane.LLM,
            project_id=task.project_id,
            target_type=JobTargetType.SCRIPT_GENERATION_TASK.value,
            target_id=task.id,
            params=params,
            commit=False,
        )
        try:
            self.repository.session.refresh(task)
            if task.status not in {
                ScriptGenerationTaskStatus.SUSPENDED,
                ScriptGenerationTaskStatus.FAILED,
            }:
                raise AppError(
                    "script.task_state_invalid",
                    status_code=409,
                    debug_message=(
                        f"ScriptGenerationTask {task.id} status {task.status.value} cannot be continued."
                    ),
                )
            self.validate_persisted_sections_for_continue(task)
            self.repository.update_script_task(
                task_id=task.id,
                status=ScriptGenerationTaskStatus.PENDING,
                error_code=None,
                error_message=None,
                commit=False,
            )
            self.repository.session.commit()
        except Exception:
            self.repository.session.rollback()
            raise
        self.repository.session.refresh(task)
        self.repository.session.refresh(job)
        return task, job

    def submit_review_script_pages(
        self,
        *,
        task_id: int,
        page_nos: list[int] | None = None,
    ) -> tuple[ScriptGenerationTask, BackgroundJob]:
        """单事务校验并提交已有脚本复审 Job；与生成任务共享 active_key 互斥且不改任务状态。"""

        normalized_requested: list[int] | None = None
        if page_nos is not None:
            normalized_requested = [int(page_no) for page_no in page_nos]
            if (
                not normalized_requested
                or any(page_no <= 0 for page_no in normalized_requested)
                or len(normalized_requested) != len(set(normalized_requested))
            ):
                raise AppError(
                    "common.validation_error",
                    status_code=422,
                    debug_message="Review page_nos must contain unique positive integers.",
                )

        task = self.get_script_task(task_id)
        job_repo = JobRepository(self.repository.session)
        if (
            job_repo.get_active_job(JobTargetType.SCRIPT_GENERATION_TASK.value, task.id)
            is not None
        ):
            raise AppError(
                "job.already_active",
                status_code=409,
                debug_message=f"Active background job already exists for script_generation_task:{task.id}",
            )
        if task.status != ScriptGenerationTaskStatus.SUCCEEDED:
            raise AppError(
                "script.task_not_succeeded",
                status_code=409,
                debug_message=f"ScriptGenerationTask {task_id} has status {task.status.value}.",
            )
        if task.outline_version_id is None:
            raise ValueError("OutlineVersion not found: None")
        outline_version = self.repository.get_outline_version(task.outline_version_id)
        if outline_version is None:
            raise ValueError(f"OutlineVersion not found: {task.outline_version_id}")

        target_pages = self._select_pages_for_review(
            task_id=task.id,
            page_nos=normalized_requested,
        )
        frozen = self._freeze_common_job_params()
        params = {
            **frozen,
            "task_id": task.id,
            "outline_version_id": outline_version.id,
            "page_nos": [page.page_no for page in target_pages],
        }
        job = job_repo.create_job(
            kind=JobKind.SCRIPT_REVIEW,
            lane=JobLane.LLM,
            project_id=task.project_id,
            target_type=JobTargetType.SCRIPT_GENERATION_TASK.value,
            target_id=task.id,
            params=params,
            commit=False,
        )
        try:
            self.repository.session.refresh(task)
            if task.status != ScriptGenerationTaskStatus.SUCCEEDED:
                raise AppError(
                    "script.task_not_succeeded",
                    status_code=409,
                    debug_message=f"ScriptGenerationTask {task_id} has status {task.status.value}.",
                )
            # 在抢占 active_key 的写事务内复核待审页集合，防止并发清空/删除页面留下失效 page_nos。
            refreshed_target_pages = self._select_pages_for_review(
                task_id=task.id,
                page_nos=normalized_requested,
            )
            job.params = {
                **job.params,
                "page_nos": [page.page_no for page in refreshed_target_pages],
            }
            self.repository.session.commit()
        except Exception:
            self.repository.session.rollback()
            raise
        self.repository.session.refresh(task)
        self.repository.session.refresh(job)
        return task, job

    def _select_pages_for_review(
        self,
        *,
        task_id: int,
        page_nos: list[int] | None,
    ) -> list[ComicPage]:
        """筛选需要复审的已落库脚本页，校验显式页码存在性。"""

        all_pages = [
            page
            for page in self.repository.list_script_task_pages(task_id)
            if page.summary and page.section is not None
        ]
        if page_nos is None:
            target_pages = [
                page
                for page in all_pages
                if page.script_review_status != PageScriptReviewStatus.PASSED
            ]
        else:
            requested = set(page_nos)
            target_pages = [page for page in all_pages if page.page_no in requested]
            found = {page.page_no for page in target_pages}
            if found != requested:
                missing = ", ".join(str(page_no) for page_no in sorted(requested - found))
                raise AppError(
                    "script.pages_not_found",
                    status_code=404,
                    debug_message=f"Script pages not found for review: {missing}",
                )
        target_pages.sort(key=lambda page: page.page_no)
        if not target_pages:
            raise AppError("script.pages_review_not_needed", status_code=409)
        return target_pages

    def validate_persisted_sections_for_continue(
        self,
        task: ScriptGenerationTask,
    ) -> list[ScriptSection]:
        """继续前校验已落库分段：要么完全为空待重新规划，要么严格覆盖目标页码且与 section_plan 一致。"""

        persisted_sections = self.repository.list_script_sections(task.id)
        plan_sections = self._parse_section_plan_list(task.section_plan)

        if not persisted_sections:
            if plan_sections:
                raise AppError(
                    "script.section_plan_invalid",
                    status_code=409,
                    debug_message=(
                        f"ScriptGenerationTask {task.id} has section_plan without persisted sections."
                    ),
                )
            return []

        if not plan_sections:
            raise AppError(
                "script.section_plan_invalid",
                status_code=409,
                debug_message=(
                    f"ScriptGenerationTask {task.id} has persisted sections without section_plan."
                ),
            )

        sorted_sections = sorted(persisted_sections, key=lambda section: section.section_no)
        persisted_sig = [
            (section.section_no, section.page_start, section.page_end)
            for section in sorted_sections
        ]
        try:
            plan_sig = sorted(
                (
                    (
                        int(item["section_no"]),
                        int(item["page_start"]),
                        int(item["page_end"]),
                    )
                    for item in plan_sections
                ),
                key=lambda item: item[0],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise AppError(
                "script.section_plan_invalid",
                status_code=409,
                debug_message=f"Malformed section_plan for task {task.id}: {exc}",
            ) from exc

        if persisted_sig != plan_sig:
            raise AppError(
                "script.section_plan_invalid",
                status_code=409,
                debug_message=(
                    f"Persisted sections {persisted_sig} do not match section_plan {plan_sig}."
                ),
            )

        if task.mode == ScriptGenerationMode.SINGLE:
            if (
                task.target_page_no is None
                or task.target_page_no < 1
                or task.target_page_no > task.total_pages
                or persisted_sig != [(1, task.target_page_no, task.target_page_no)]
            ):
                raise AppError(
                    "script.section_plan_invalid",
                    status_code=409,
                    debug_message=(
                        f"Single-page task {task.id} sections {persisted_sig} do not match "
                        f"target page {task.target_page_no}."
                    ),
                )
        else:
            expected_start = 1
            for expected_no, (section_no, page_start, page_end) in enumerate(
                persisted_sig, start=1
            ):
                if (
                    section_no != expected_no
                    or page_start != expected_start
                    or page_start > page_end
                    or page_end > task.total_pages
                ):
                    raise AppError(
                        "script.section_plan_invalid",
                        status_code=409,
                        debug_message=(
                            f"Persisted sections {persisted_sig} do not continuously cover "
                            f"pages 1-{task.total_pages}."
                        ),
                    )
                expected_start = page_end + 1
            if expected_start != task.total_pages + 1:
                raise AppError(
                    "script.section_plan_invalid",
                    status_code=409,
                    debug_message=(
                        f"Persisted sections {persisted_sig} do not cover pages 1-{task.total_pages}."
                    ),
                )

        if not self.repository.list_script_scenes(task.id):
            raise AppError(
                "script.section_plan_invalid",
                status_code=409,
                debug_message=f"ScriptGenerationTask {task.id} has no locked scenes.",
            )
        return sorted_sections

    @staticmethod
    def _parse_section_plan_list(section_plan: list[dict] | str | None) -> list[dict]:
        """解析任务保存的 section_plan 列表，不合法或为空时返回空列表。"""

        if not section_plan:
            return []
        if isinstance(section_plan, str):
            try:
                parsed = json.loads(section_plan)
            except json.JSONDecodeError:
                return []
        else:
            parsed = section_plan
        if not isinstance(parsed, list):
            return []
        return [item for item in parsed if isinstance(item, dict)]

    def sync_task_status_from_job(
        self,
        task_id: int,
        *,
        status: ScriptGenerationTaskStatus,
        error_code: str | None = None,
        reset_reviewing_pages: bool = False,
        reset_generating_sections: bool = False,
        commit: bool = True,
    ) -> ScriptGenerationTask | None:
        """由后台 Job 生命周期钩子同步脚本任务状态与错误码，不写入本地化中文文案。"""

        task = self.repository.get_script_task(task_id)
        if task is None:
            return None
        resolved_error_code = (
            error_code
            if status in {ScriptGenerationTaskStatus.FAILED, ScriptGenerationTaskStatus.SUSPENDED}
            else None
        )
        self.repository.update_script_task(
            task_id=task.id,
            status=status,
            error_code=resolved_error_code,
            error_message=None,
            commit=False,
        )
        if reset_reviewing_pages or reset_generating_sections:
            self.repository.reset_script_task_in_flight_states(
                task.id,
                reset_generating_sections=reset_generating_sections,
                commit=False,
            )
        if commit:
            self.repository.session.commit()
            self.repository.session.refresh(task)
        else:
            self.repository.session.flush()
        return task

    def reconcile_interrupted_generation(
        self,
        task_id: int,
        *,
        commit: bool = True,
    ) -> ScriptGenerationTask | None:
        """租约过期对账：把生成任务转 suspended(job.interrupted)，回退 reviewing 页并标记 generating 分段失败。"""

        task = self.repository.get_script_task(task_id)
        if task is None:
            return None
        if task.status != ScriptGenerationTaskStatus.SUCCEEDED:
            self.repository.update_script_task(
                task_id=task.id,
                status=ScriptGenerationTaskStatus.SUSPENDED,
                error_code="job.interrupted",
                error_message=None,
                commit=False,
            )
        self.repository.reset_script_task_in_flight_states(
            task.id,
            reset_generating_sections=True,
            commit=False,
        )
        if commit:
            self.repository.session.commit()
            self.repository.session.refresh(task)
        else:
            self.repository.session.flush()
        return task

    def reconcile_interrupted_review(
        self,
        task_id: int,
        *,
        commit: bool = True,
    ) -> None:
        """复审租约过期或结束对账：只回退 reviewing 页面，保持脚本任务原状态不变。"""

        if self.repository.get_script_task(task_id) is None:
            return
        self.repository.reset_script_task_in_flight_states(
            task_id,
            reset_generating_sections=False,
            commit=commit,
        )

    def load_generation_context(
        self,
        task_id: int,
        *,
        llm_config_id: int | None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """在短会话内冻结脚本生成 Job 所需的只读上下文，不向协程暴露 ORM 对象。"""

        task = self.get_script_task(task_id)
        if task.outline_version_id is None:
            raise ValueError("OutlineVersion not found: None")
        outline_version = self.repository.get_outline_version(task.outline_version_id)
        if outline_version is None:
            raise ValueError(f"OutlineVersion not found: {task.outline_version_id}")

        persisted_sections = self.validate_persisted_sections_for_continue(task)
        existing_pages = self.repository.list_script_task_pages(task.id)
        passed_page_ids = {
            page.id
            for page in existing_pages
            if page.summary and page.script_review_status == PageScriptReviewStatus.PASSED
        }
        rules_snapshot = self.rules_snapshot_from_params(
            params or {},
            session=getattr(self.repository, "session", None),
        )
        return {
            "task_id": task.id,
            "project_id": task.project_id,
            "outline_version_id": outline_version.id,
            "outline_content": outline_version.content,
            "outline_characters": self._outline_characters_context(outline_version.id),
            "scene_catalog": self._neutral_scene_catalog(task.project_id),
            "mode": task.mode,
            "status": task.status,
            "total_pages": task.total_pages,
            "target_page_no": task.target_page_no,
            "user_requirement": task.user_requirement or "",
            "persisted_sections": [
                serialize_script_section(section, include_pages=False)
                for section in persisted_sections
            ],
            "passed_page_ids": passed_page_ids,
            "rules_snapshot": rules_snapshot,
            "llm_config": self.load_llm_config_for_job(llm_config_id),
            "jev_config": self.load_jev_config_for_job(),
        }

    def prepare_section_generation_works(
        self,
        task_id: int,
        *,
        outline_version_id: int,
        commit: bool = False,
    ) -> tuple[list[SectionGenerationWork], list[dict[str, Any]], set[int]]:
        """在短会话内锁定未完成分段并构造并发 worker 的不可变快照；manual 有内容页只复审不重写。"""

        task = self.get_script_task(task_id)
        persisted_sections = self.validate_persisted_sections_for_continue(task)
        all_pages = self.repository.list_script_task_pages(task.id)
        passed_page_ids = {
            page.id
            for page in all_pages
            if page.summary and page.script_review_status == PageScriptReviewStatus.PASSED
        }
        pages_by_section_id: dict[int, list[ComicPage]] = {}
        for page in all_pages:
            if page.section_id is not None:
                pages_by_section_id.setdefault(page.section_id, []).append(page)

        works: list[SectionGenerationWork] = []
        prep_events: list[dict[str, Any]] = []
        for section in persisted_sections:
            if (
                section.status == ScriptSectionStatus.COMPLETED
                and self.repository.is_script_section_completed(section.id)
            ):
                prep_events.append(
                    {
                        "kind": "phase",
                        "code": "script.section.skipped",
                        "section_no": section.section_no,
                        "page_start": section.page_start,
                        "page_end": section.page_end,
                    }
                )
                continue

            target_page_nos = self.repository.list_script_section_unpassed_page_nos(section.id)
            if not target_page_nos:
                completed_section = self.repository.update_script_section_status(
                    section_id=section.id,
                    status=ScriptSectionStatus.COMPLETED,
                    error_message=None,
                    commit=False,
                )
                prep_events.append(
                    {
                        "kind": "section",
                        "section": serialize_script_section(completed_section, include_pages=False),
                    }
                )
                prep_events.append(
                    {
                        "kind": "phase",
                        "code": "script.section.skipped",
                        "section_no": completed_section.section_no,
                        "page_start": completed_section.page_start,
                        "page_end": completed_section.page_end,
                    }
                )
                continue

            reset_section = self.repository.reset_script_section_for_generation(
                section.id,
                commit=False,
            )
            prep_events.append(
                {
                    "kind": "section",
                    "section": serialize_script_section(reset_section, include_pages=False),
                }
            )
            section_pages = pages_by_section_id.get(section.id, [])
            target_set = set(target_page_nos)
            existing_pages_by_no: dict[int, dict] = {}
            manual_page_nos: list[int] = []
            manual_bound_scenes: dict[str, dict] = {}

            for page in section_pages:
                has_content = bool((page.summary or "").strip())
                if not has_content:
                    continue
                if page.script_review_status == PageScriptReviewStatus.PASSED:
                    existing_pages_by_no[page.page_no] = self._page_to_writer_payload(page)
                elif (
                    page.page_no in target_set
                    and page.script_source == PageScriptSource.MANUAL
                ):
                    manual_page_nos.append(page.page_no)
                    existing_pages_by_no[page.page_no] = self._page_to_writer_payload(page)
                    if page.script_scene is not None:
                        manual_bound_scenes[page.script_scene.scene_key] = self._scene_to_payload(
                            page.script_scene
                        )

            manual_page_nos.sort()
            manual_set = set(manual_page_nos)
            writable_page_nos = [number for number in target_page_nos if number not in manual_set]
            writer_visual = self._section_visual_context(
                task_id=task.id,
                section=reset_section,
                outline_version_id=outline_version_id,
            )
            review_visual = deepcopy(writer_visual)
            if manual_bound_scenes:
                review_scene_map = {
                    scene["scene_key"]: scene for scene in review_visual["scenes"]
                }
                review_scene_map.update(manual_bound_scenes)
                review_visual["scenes"] = list(review_scene_map.values())

            works.append(
                SectionGenerationWork(
                    section=self._section_snapshot(reset_section),
                    writer_visual_context=writer_visual,
                    review_visual_context=review_visual,
                    previous_context=self._build_previous_sections_context(
                        task_id=task.id,
                        current_section_no=reset_section.section_no,
                    ),
                    target_page_nos=tuple(target_page_nos),
                    writable_page_nos=tuple(writable_page_nos),
                    manual_page_nos=tuple(manual_page_nos),
                    existing_pages_by_no=existing_pages_by_no,
                )
            )

        if commit:
            self.repository.session.commit()
        else:
            self.repository.session.flush()
        return works, prep_events, passed_page_ids

    def load_review_execution_plan(
        self,
        task_id: int,
        *,
        page_nos: list[int] | None,
        rules_snapshot: ScriptReviewRuleSnapshot | None = None,
        params: dict[str, Any] | None = None,
        llm_config_id: int | None,
    ) -> dict[str, Any]:
        """在短会话内冻结已有脚本复审的全部不可变分段与页面快照。"""

        task = self.get_script_task(task_id)
        if task.outline_version_id is None:
            raise ValueError("OutlineVersion not found: None")
        outline_version = self.repository.get_outline_version(task.outline_version_id)
        if outline_version is None:
            raise ValueError(f"OutlineVersion not found: {task.outline_version_id}")

        resolved_rules = (
            rules_snapshot
            if rules_snapshot is not None
            else self.rules_snapshot_from_params(
                params or {},
                session=getattr(self.repository, "session", None),
            )
        )
        target_pages = self._select_pages_for_review(task_id=task.id, page_nos=page_nos)
        outline_characters = self._outline_characters_context(outline_version.id)
        pages_by_section: dict[int, list[ComicPage]] = {}
        sections_by_id: dict[int, ScriptSection] = {}
        for page in target_pages:
            section = page.section
            if section is None:
                continue
            sections_by_id[section.id] = section
            pages_by_section.setdefault(section.id, []).append(page)

        works: list[SectionReviewWork] = []
        for section_id in sorted(
            pages_by_section,
            key=lambda value: sections_by_id[value].section_no,
        ):
            section = sections_by_id[section_id]
            section_pages = sorted(pages_by_section[section_id], key=lambda item: item.page_no)
            visual_context = self._section_visual_context(
                task_id=task.id,
                section=section,
                outline_version_id=outline_version.id,
            )
            # 复审使用实际绑定，允许人工选择本批次其它锁定场景。
            scene_map = {scene["scene_key"]: scene for scene in visual_context["scenes"]}
            for page in section_pages:
                if getattr(page, "script_scene", None) is not None:
                    scene_map[page.script_scene.scene_key] = self._scene_to_payload(
                        page.script_scene
                    )
            visual_context["scenes"] = list(scene_map.values())
            works.append(
                SectionReviewWork(
                    section=self._section_snapshot(section),
                    visual_context=visual_context,
                    pages=tuple(self._page_to_writer_payload(page) for page in section_pages),
                )
            )

        return {
            "task_id": task.id,
            "project_id": task.project_id,
            "outline_version_id": outline_version.id,
            "outline_content": outline_version.content,
            "outline_characters": outline_characters,
            "page_id_by_no": {page.page_no: page.id for page in target_pages},
            "target_page_nos": [page.page_no for page in target_pages],
            "works": works,
            "rules_snapshot": resolved_rules,
            "llm_config": (
                self.load_llm_config_for_job(llm_config_id)
                if resolved_rules.enabled
                else None
            ),
            "jev_config": self.load_jev_config_for_job(),
        }

    def persist_generated_page(
        self,
        *,
        project_id: int,
        task_id: int,
        section_id: int,
        outline_version_id: int,
        page_payload: dict[str, Any],
        script_review_status: PageScriptReviewStatus = PageScriptReviewStatus.REVIEWING,
        commit: bool = False,
    ) -> dict[str, Any]:
        """校验锁定设定并持久化 Writer 单页输出；拒绝覆盖含内容的人工编辑页。"""

        page_no = int(page_payload["page_no"])
        existing = self.repository.get_script_section_page(
            section_id=section_id,
            page_no=page_no,
        )
        if (
            existing is not None
            and existing.script_source == PageScriptSource.MANUAL
            and bool((existing.summary or "").strip())
        ):
            raise AppError(
                "script.manual_page_protected",
                status_code=409,
                debug_message=f"Refusing to overwrite manual page {page_no} in section {section_id}.",
            )
        visual_settings = self._visual_settings_for_section(
            task_id=task_id,
            section_id=section_id,
            outline_version_id=outline_version_id,
            pages=[page_payload],
        )
        scene_id = visual_settings["scene_ids_by_key"][page_payload["scene_key"]]
        character_ids = [
            visual_settings["character_ids_by_key"][key]
            for key in page_payload.get("character_keys", [])
        ]
        saved = self.repository.upsert_page_script(
            project_id=project_id,
            page_no=page_no,
            section_id=section_id,
            scene_id=scene_id,
            character_ids=character_ids,
            script_source=PageScriptSource.GENERATED,
            script_review_status=script_review_status,
            script_review_error=None,
            commit=commit,
            **self._page_payload_for_save(page_payload),
        )
        return serialize_script_page(saved)

    def mark_pages_reviewing_in_section(
        self,
        *,
        section_id: int,
        page_nos: list[int],
        commit: bool = False,
    ) -> list[dict[str, Any]]:
        """把即将进入审查的页面置为 reviewing（含人工编辑待审页与输入变更需复核页）。"""

        updated_payloads: list[dict[str, Any]] = []
        for number in page_nos:
            page = self.repository.get_script_section_page(
                section_id=section_id,
                page_no=number,
            )
            if page is None or not (page.summary or "").strip():
                continue
            if page.script_review_status != PageScriptReviewStatus.REVIEWING:
                page = self.repository.update_page_script_review_status(
                    page_id=page.id,
                    status=PageScriptReviewStatus.REVIEWING,
                    error_message=None,
                    commit=False,
                )
                updated_payloads.append(serialize_script_page(page))
        if commit:
            self.repository.session.commit()
        else:
            self.repository.session.flush()
        return updated_payloads

    @staticmethod
    def _rule_name_map_from_snapshot(
        rules_snapshot: ScriptReviewRuleSnapshot | None,
    ) -> dict[str, str]:
        if rules_snapshot is None:
            return {}
        return {rule.id: rule.name for rule in rules_snapshot.rules}

    @staticmethod
    def _rule_name_map_from_job_params(params: Any) -> dict[str, str]:
        if not isinstance(params, dict):
            return {}
        raw = params.get("rules_snapshot")
        if isinstance(raw, dict):
            raw = raw.get("rules")
        if not isinstance(raw, list):
            return {}
        names: dict[str, str] = {}
        for item in raw:
            if not isinstance(item, dict):
                continue
            rule_id = str(item.get("id") or "").strip()
            rule_name = str(item.get("name") or "").strip()
            if rule_id and rule_name:
                names[rule_id] = rule_name
        return names

    def get_page_review_annotations(
        self,
        pages: list[ComicPage],
    ) -> dict[int, list[ScriptPageReviewAnnotation]]:
        """只读读取未通过页面的最新逐规则 blocked 批注；不改表结构，已通过或未审页始终返回空。"""

        pending_by_key: dict[tuple[int, int], list[int]] = {}
        task_ids: set[int] = set()
        for page in pages:
            if page.script_review_status != PageScriptReviewStatus.FAILED:
                continue
            task_id = page.section.task_id if page.section is not None else None
            if task_id is None:
                continue
            task_ids.add(task_id)
            pending_by_key.setdefault((task_id, page.page_no), []).append(page.id)

        if not pending_by_key:
            return {}

        session = getattr(self.repository, "session", None)
        if session is None:
            return {}

        try:
            fallback_names = self._rule_name_map_from_snapshot(
                get_script_review_rule_snapshot(session=session)
            )
        except Exception:
            fallback_names = self._rule_name_map_from_snapshot(default_script_review_rules())

        rows = JobRepository(session).list_review_progress_events_for_targets(
            target_type=JobTargetType.SCRIPT_GENERATION_TASK.value,
            target_ids=sorted(task_ids),
        )
        result: dict[int, list[ScriptPageReviewAnnotation]] = {}
        for job, event in rows:
            data = event.data
            if not isinstance(data, dict) or data.get("kind") != "review":
                continue
            raw_page_no = data.get("page_no")
            if not isinstance(raw_page_no, int) or isinstance(raw_page_no, bool):
                continue
            key = (int(job.target_id), raw_page_no)
            page_ids = pending_by_key.pop(key, None)
            if page_ids is None:
                continue
            rule_names = {
                **fallback_names,
                **self._rule_name_map_from_job_params(job.params),
            }
            annotations = extract_blocked_review_annotations(data, rule_names=rule_names)
            if annotations:
                for page_id in page_ids:
                    result[page_id] = annotations
            if not pending_by_key:
                break
        return result

    def persist_page_review_outcome(
        self,
        *,
        section_id: int | None = None,
        page_id: int | None = None,
        review: dict[str, Any],
        rules_snapshot: ScriptReviewRuleSnapshot | None = None,
        commit: bool = False,
    ) -> dict[str, Any]:
        """落库单页监督审查结论，不改写页面正文与 script_source。"""

        if page_id is not None:
            page = self.repository.get_page(page_id)
        elif section_id is not None:
            page = self.repository.get_script_section_page(
                section_id=section_id,
                page_no=int(review["page_no"]),
            )
        else:
            page = None
        if page is None:
            raise ValueError("Reviewed script page was not saved.")
        passed = bool(review["passed"])
        updated = self.repository.update_page_script_review_status(
            page_id=page.id,
            status=(
                PageScriptReviewStatus.PASSED
                if passed
                else PageScriptReviewStatus.FAILED
            ),
            error_message=None if passed else self._review_feedback([review]),
            commit=commit,
        )
        annotations: list[ScriptPageReviewAnnotation] = []
        if not passed:
            rule_names = self._rule_name_map_from_snapshot(rules_snapshot)
            if not rule_names:
                session = getattr(self.repository, "session", None)
                try:
                    rule_names = self._rule_name_map_from_snapshot(
                        get_script_review_rule_snapshot(session=session)
                    )
                except Exception:
                    rule_names = self._rule_name_map_from_snapshot(default_script_review_rules())
            annotations = extract_blocked_review_annotations(review, rule_names=rule_names)
        return serialize_script_page(updated, review_annotations=annotations)

    def complete_section_after_review(
        self,
        *,
        task_id: int,
        section_id: int,
        commit: bool = False,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """确认分段内全部页面审查通过后标记分段完成，返回统一序列化 DTO。"""

        if not self.repository.is_script_section_completed(section_id):
            raise ValueError("Section review did not pass every expected page.")
        completed = self.repository.update_script_section_status(
            section_id=section_id,
            status=ScriptSectionStatus.COMPLETED,
            error_message=None,
            commit=commit,
        )
        section_pages = [
            page
            for page in self.repository.list_script_task_pages(task_id)
            if page.section_id == completed.id
        ]
        return (
            serialize_script_section(completed, include_pages=False),
            [serialize_script_page(page) for page in section_pages],
        )

    def mark_section_failed(
        self,
        *,
        project_id: int,
        section_id: int,
        error_message: str,
        failed_page_nos: list[int] | None = None,
        commit: bool = False,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """标记分段失败；重试耗尽时仅对未通过页面记录失败，不覆盖人工正文。"""

        section = self.repository.update_script_section_status(
            section_id=section_id,
            status=ScriptSectionStatus.FAILED,
            error_message=error_message,
            commit=False,
        )
        failed_pages: list[ComicPage] = []
        if failed_page_nos:
            passed_page_nos = self.repository.list_script_section_passed_page_nos(section_id)
            target_nos = [number for number in failed_page_nos if number not in passed_page_nos]
            if target_nos:
                failed_pages = self.repository.mark_section_pages_review_failed(
                    project_id=project_id,
                    section_id=section_id,
                    page_nos=target_nos,
                    error_message=error_message,
                    commit=False,
                )
        if commit:
            self.repository.session.commit()
        else:
            self.repository.session.flush()
        annotations_by_page_id = self.get_page_review_annotations(failed_pages)
        return (
            serialize_script_section(section, include_pages=False),
            [
                serialize_script_page(
                    page,
                    review_annotations=annotations_by_page_id.get(page.id),
                )
                for page in failed_pages
            ],
        )

    @staticmethod
    def _section_snapshot(section: ScriptSection) -> SectionSnapshot:
        return SectionSnapshot(
            id=section.id,
            task_id=section.task_id,
            section_no=section.section_no,
            page_start=section.page_start,
            page_end=section.page_end,
            title=section.title,
            description=section.description,
            status=section.status.value,
        )

    async def trial_review_page(self, *, page_id: int, rules_snapshot: ScriptReviewRuleSnapshot) -> dict:
        """读取原任务和实际绑定进行试审，全程不更新任务、页面或审查状态。"""
        from backend.i18n.errors import translate
        import time

        started = time.monotonic()
        page = self.repository.get_page(page_id)
        if page is None:
            raise AppError("script.trial.page_not_found", status_code=404)
        section = page.section
        if section is None or not page.summary:
            raise AppError("script.trial.context_missing", status_code=422)
        task = self.get_script_task(section.task_id)
        outline = self.repository.get_outline_version(task.outline_version_id) if task.outline_version_id else None
        if outline is None or not outline.content.strip():
            raise AppError("script.trial.context_missing", status_code=422)
        try:
            visual = self._section_visual_context(task_id=task.id, section=section, outline_version_id=outline.id)
        except ValueError:
            raise AppError("script.trial.context_missing", status_code=422) from None
        scene_map = {scene["scene_key"]: scene for scene in visual["scenes"]}
        if page.script_scene is not None:
            scene_map[page.script_scene.scene_key] = self._scene_to_payload(page.script_scene)
        visual["scenes"] = list(scene_map.values())
        payload = self._page_to_writer_payload(page)
        skipped = {"status": ScriptReviewStageStatus.SKIPPED.value, "reason_code": "script.trial.structure_invalid"}
        try:
            self._normalize_single_page(pages=[payload], section=section, page_no=page.page_no)
            self._validate_page_visual_references(pages=[payload], visual_context=visual)
        except ValueError as exc:
            message = translate("script.trial.structure_invalid", "zh")
            return {"page_id": page.id, "review": {"page_no": page.page_no, "passed": False,
                "summary": message, "summary_code": "script.trial.structure_invalid", "revision_suggestions": [str(exc)],
                "violated_rule_ids": [], "review_source": ScriptReviewSource.STRUCTURAL.value},
                "structural": {"status": ScriptReviewStageStatus.FAILED.value, "reason_code": "script.trial.structure_invalid"},
                "jev": skipped, "llm": dict(skipped), "elapsed_ms": round((time.monotonic() - started) * 1000)}
        llm_config = (
            self._resolve_llm_config(thinking_enabled=False, read_only=True)
            if rules_snapshot.enabled
            else None
        )
        supervisor = ScriptSupervisorAgent(
            llm_config=llm_config,
            rules_snapshot=rules_snapshot,
            include_rule_results=True,
            read_only=True,
        )
        result = await supervisor.review_section_pages(
            outline=outline.content, current_section=self._section_agent_context(section, visual),
            section_scenes=visual["scenes"], section_characters=visual["characters"],
            outline_characters=self._outline_characters_context(outline.id), pages=[payload],
        )
        return {"page_id": page.id, "review": result["reviews"][0],
                "structural": {"status": ScriptReviewStageStatus.COMPLETED.value},
                **supervisor.diagnostics[page.page_no], "elapsed_ms": round((time.monotonic() - started) * 1000)}

    def _resolve_llm_config(
        self,
        *,
        thinking_enabled: bool | None = None,
        read_only: bool = True,
    ) -> LLMConfigInput:
        """从当前 Repository 冻结模型配置快照；离线单测传入最小桩仓库时回退默认快照。"""

        if hasattr(self.repository, "get_active_llm_config"):
            return get_active_chat_config_snapshot(
                self.repository,
                thinking_enabled=thinking_enabled,
                read_only=read_only,
            )
        return default_llm_config_input(thinking_enabled=thinking_enabled)

    def _get_project(self, project_id: int) -> ComicProject:
        """校验项目存在；脚本任务必须挂在已有项目下。"""

        project = self.repository.get_project(project_id)
        if project is None:
            raise ValueError(f"ComicProject not found: {project_id}")
        return project

    def _resolve_outline_version(
        self,
        *,
        project_id: int,
        outline_version_id: int | None,
    ) -> OutlineVersion:
        """按请求指定或项目 active 版本读取大纲。"""

        self._get_project(project_id)
        if outline_version_id is not None:
            outline_version = self.repository.get_outline_version(outline_version_id)
            if outline_version is None:
                raise ValueError(f"OutlineVersion not found: {outline_version_id}")
            if outline_version.session.project_id != project_id:
                raise ValueError("OutlineVersion does not belong to project.")
            if outline_version.confirmed_at is None:
                raise ValueError("OutlineVersion is not confirmed.")
            return outline_version

        outline_version = self.repository.get_active_outline_version_for_project(project_id)
        if outline_version is None:
            raise ValueError(f"Active outline not found for project: {project_id}")
        if outline_version.confirmed_at is None:
            raise ValueError("OutlineVersion is not confirmed.")
        return outline_version

    def _resolve_manual_section(
        self,
        *,
        project_id: int,
        page_no: int,
        task_id: int | None = None,
    ) -> ScriptSection:
        """人工新增脚本时找到可挂载分段；优先挂到前端当前选中的脚本任务。"""

        if task_id is not None:
            task = self.get_script_task(task_id)
            if task.project_id != project_id:
                raise ValueError("ScriptGenerationTask does not belong to project.")
            if page_no > task.total_pages:
                raise ValueError("page_no must be between 1 and task.total_pages")
        else:
            existing_page = self.repository.get_project_page(project_id=project_id, page_no=page_no)
            if existing_page is not None and existing_page.section is not None:
                return existing_page.section
            task = self.repository.get_latest_script_task_for_project(project_id)

        if task is None:
            task = self.repository.create_script_task(
                project_id=project_id,
                outline_version_id=self.repository.get_active_outline_version_for_project(project_id).id
                if self.repository.get_active_outline_version_for_project(project_id) is not None
                else None,
                mode=ScriptGenerationMode.SINGLE,
                status=ScriptGenerationTaskStatus.SUCCEEDED,
                total_pages=max(page_no, 1),
                target_page_no=page_no,
                user_requirement="manual",
            )

        section = self.repository.find_section_for_page(task_id=task.id, page_no=page_no)
        if section is not None:
            return section

        return self.repository.upsert_script_section(
            task_id=task.id,
            section_no=max((section.section_no for section in self.repository.list_script_sections(task.id)), default=0) + 1,
            page_start=page_no,
            page_end=page_no,
            title="手动新增",
            description="人工新增页面脚本时自动创建的分段。",
        )

    @staticmethod
    def _validate_total_pages(total_pages: int) -> None:
        """校验总页数，避免无意义的脚本生成请求。"""

        if total_pages <= 0:
            raise ValueError("total_pages must be greater than 0")

    def _validate_page_args(self, *, page_no: int, total_pages: int) -> None:
        """校验单页生成页码范围。"""

        self._validate_total_pages(total_pages)
        if page_no <= 0 or page_no > total_pages:
            raise ValueError("page_no must be between 1 and total_pages")

    def _persist_section_plan(
        self,
        *,
        task_id: int,
        outline_version_id: int,
        normalized_sections: list[dict],
        commit: bool = True,
    ) -> list[ScriptSection]:
        """在同一事务内原子写入 section_plan、分段、场景与角色设定；任一步失败全部回滚。"""

        def _write() -> list[ScriptSection]:
            self.repository.update_script_task(
                task_id=task_id,
                section_plan=normalized_sections,
                commit=False,
            )
            persisted: list[ScriptSection] = []
            for section in normalized_sections:
                persisted_section = self.repository.upsert_script_section(
                    task_id=task_id,
                    section_no=section["section_no"],
                    page_start=section["page_start"],
                    page_end=section["page_end"],
                    title=section["title"],
                    description=section["description"],
                    commit=False,
                )
                self._save_section_visual_settings(
                    task_id=task_id,
                    section_id=persisted_section.id,
                    outline_version_id=outline_version_id,
                    scenes=section["scenes"],
                    characters=section["characters"],
                    commit=False,
                    derive_drafts=False,
                )
                persisted.append(persisted_section)
            return persisted

        if commit:
            try:
                persisted_sections = _write()
                self.repository.session.commit()
                for section in persisted_sections:
                    self.repository.session.refresh(section)
                return persisted_sections
            except Exception:
                self.repository.session.rollback()
                raise

        with self.repository.session.begin_nested():
            persisted_sections = _write()
            self.repository.session.flush()
        return persisted_sections

    def persist_section_plan_payloads(
        self,
        *,
        task_id: int,
        outline_version_id: int,
        normalized_sections: list[dict],
        commit: bool = False,
    ) -> list[dict[str, Any]]:
        """原子落库分段计划并返回统一序列化后的分段列表，供后台 Job 写回阶段调用。"""

        persisted = self._persist_section_plan(
            task_id=task_id,
            outline_version_id=outline_version_id,
            normalized_sections=normalized_sections,
            commit=commit,
        )
        return [serialize_script_section(section, include_pages=False) for section in persisted]

    @staticmethod
    def _recent_section_pages_for_writer(
        *,
        pages_by_no: dict[int, dict],
        target_page_no: int,
        include_target: bool,
        limit: int = 5,
    ) -> list[dict]:
        """裁剪 Writer 上下文，只保留当前分段内目标页附近最近页面。"""

        candidate_page_nos = [
            page_no
            for page_no in sorted(pages_by_no)
            if page_no < target_page_no or (include_target and page_no == target_page_no)
        ]
        return [pages_by_no[page_no] for page_no in candidate_page_nos[-limit:]]

    @classmethod
    async def run_section_generation_worker(
        cls,
        *,
        worker_no: int,
        work: SectionGenerationWork,
        event_queue: asyncio.Queue[dict],
        cancel_token: asyncio.Event | None,
        outline: str,
        total_pages: int,
        outline_characters: list[dict],
        user_requirement: str,
        writer_agent: PageScriptWriterAgent,
        supervisor_agent: ScriptSupervisorAgent,
        slots: ScriptConcurrency,
    ) -> None:
        """每段独立执行（仅持不可变快照，绝不触碰数据库会话）；结果与异常交主协程处理。"""

        try:
            await cls.run_section_generation_work(
                worker_no=worker_no,
                work=work,
                event_queue=event_queue,
                cancel_token=cancel_token,
                outline=outline,
                total_pages=total_pages,
                outline_characters=outline_characters,
                user_requirement=user_requirement,
                writer_agent=writer_agent,
                supervisor_agent=supervisor_agent,
                slots=slots,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failed_page_nos = getattr(exc, "page_nos", None)
            await event_queue.put(
                {
                    "type": "worker_error",
                    "section": work.section,
                    "error": exc,
                    "target_page_nos": (
                        list(failed_page_nos)
                        if isinstance(failed_page_nos, list)
                        else list(work.target_page_nos)
                    ),
                }
            )
        finally:
            await event_queue.put({"type": "worker_done", "worker_no": worker_no})

    @classmethod
    async def run_section_review_worker(
        cls,
        *,
        work: SectionReviewWork,
        event_queue: asyncio.Queue[dict],
        cancel_token: asyncio.Event | None,
        outline: str,
        outline_characters: list[dict],
        supervisor_agent: ScriptSupervisorAgent,
        slots: ScriptConcurrency,
    ) -> None:
        """已有脚本复审并发 worker：仅消费不可变快照，通过 cancel_token 即时响应暂停。"""

        section = work.section
        visual = work.visual_context
        pages = list(work.pages)

        async def emit(review: dict) -> None:
            await event_queue.put({"type": "page_review", "section": section, "review": review})

        try:
            async with slots.review:
                if cancel_token is not None and cancel_token.is_set():
                    await event_queue.put({"type": "suspended"})
                    return
                await cls._put_sse_event(
                    event_queue,
                    "phase",
                    {
                        "code": "script.section.review_started",
                        "section_no": section.section_no,
                        "page_nos": [page["page_no"] for page in pages],
                        "attempt": 1,
                    },
                )
                valid_pages: list[dict] = []
                for page in pages:
                    try:
                        cls._validate_page_visual_references(pages=[page], visual_context=visual)
                    except ValueError as exc:
                        await emit(
                            {
                                "page_no": page["page_no"],
                                "passed": False,
                                "summary": str(exc),
                                "revision_suggestions": [str(exc)],
                                "review_source": ScriptReviewSource.STRUCTURAL.value,
                                "summary_code": "script.trial.structure_invalid",
                            }
                        )
                    else:
                        valid_pages.append(page)
                if valid_pages:
                    cancelled, _result = await await_with_cancel(
                        cancel_token,
                        cls._review_section_with_callback(
                            supervisor_agent=supervisor_agent,
                            pages=valid_pages,
                            on_page_review=emit,
                            outline=outline,
                            current_section=cls._snapshot_agent_context(section, visual),
                            section_scenes=visual["scenes"],
                            section_characters=visual["characters"],
                            outline_characters=outline_characters,
                        ),
                    )
                    if cancelled:
                        await event_queue.put({"type": "suspended"})
                        return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await event_queue.put({"type": "worker_error", "section": section, "error": exc})
        finally:
            await event_queue.put({"type": "worker_done"})

    @staticmethod
    async def _review_section_with_callback(
        *, supervisor_agent: ScriptSupervisorAgent, pages: list[dict],
        on_page_review: Callable[[dict], Awaitable[None]], **context,
    ) -> dict:
        """逐页转发并校验覆盖，保持回调与聚合返回两种结果接口兼容。"""

        expected = {int(page["page_no"]) for page in pages}
        emitted: set[int] = set()

        async def emit(review: dict) -> None:
            page_no = int(review["page_no"])
            if page_no not in expected or page_no in emitted:
                raise AppError("script.review.response_invalid", status_code=502)
            emitted.add(page_no)
            await on_page_review(review)

        result = await supervisor_agent.review_section_pages(
            pages=pages, on_page_review=emit, **context,
        )
        reviews = result.get("reviews", [])
        numbers = [int(review["page_no"]) for review in reviews]
        if len(numbers) != len(expected) or set(numbers) != expected:
            raise AppError("script.review.response_invalid", status_code=502)
        for review in reviews:
            if int(review["page_no"]) not in emitted:
                await emit(review)
        return result

    @classmethod
    async def run_section_generation_work(
        cls,
        *,
        worker_no: int,
        work: SectionGenerationWork,
        event_queue: asyncio.Queue[dict],
        cancel_token: asyncio.Event | None,
        outline: str,
        total_pages: int,
        outline_characters: list[dict],
        user_requirement: str,
        writer_agent: PageScriptWriterAgent,
        supervisor_agent: ScriptSupervisorAgent,
        slots: ScriptConcurrency,
    ) -> None:
        """逐页写作、逐页并发审查与局部修订；manual 有内容页只复审绝不重写。"""

        section = work.section
        section_pages_by_no: dict[int, dict] = deepcopy(work.existing_pages_by_no)
        target_page_nos = list(work.target_page_nos)
        writable_page_nos = list(work.writable_page_nos)
        manual_page_nos = set(work.manual_page_nos)
        reviews_by_no: dict[int, dict] = {}
        passed_reviews: dict[str, dict] = {}
        cached_manual_reviews: dict[str, dict] = {}

        async def generate_pages(
            page_nos: list[int], *, is_revision: bool, feedback: dict[int, str]
        ) -> bool:
            # 写作与审查名额互斥持有，审查慢时不会阻塞其它分段写作。
            async with slots.generation:
                if not is_revision:
                    await cls._put_sse_event(
                        event_queue,
                        "phase",
                        {
                            "code": "script.section.worker_started",
                            "worker_no": worker_no,
                            "section_no": section.section_no,
                        },
                    )
                    await cls._put_sse_event(
                        event_queue,
                        "phase",
                        {
                            "code": "script.section.generating",
                            "section_no": section.section_no,
                            "page_start": section.page_start,
                            "page_end": section.page_end,
                        },
                    )
                for page_no in page_nos:
                    if page_no in manual_page_nos:
                        continue
                    current_pages = cls._recent_section_pages_for_writer(
                        pages_by_no=section_pages_by_no,
                        target_page_no=page_no,
                        include_target=is_revision,
                    )
                    cancelled, page_payload, page_events = await cls.generate_page_payload_from_snapshot(
                        writer_agent=writer_agent,
                        cancel_token=cancel_token,
                        outline=outline,
                        total_pages=total_pages,
                        section=section,
                        page_no=page_no,
                        visual_context=work.writer_visual_context,
                        outline_characters=outline_characters,
                        previous_context=(
                            {"completed_section_summaries": [], "recent_full_sections": []}
                            if is_revision
                            else work.previous_context
                        ),
                        user_requirement=user_requirement,
                        current_pages=current_pages,
                        is_revision=is_revision,
                        feedback=feedback.get(page_no, ""),
                    )
                    for event_name, payload in page_events:
                        await cls._put_sse_event(event_queue, event_name, payload)
                    if cancelled:
                        await event_queue.put({"type": "suspended"})
                        return False
                    if page_payload is None:
                        raise SectionGenerationError(
                            f"第 {page_no} 页脚本生成失败。", page_nos=[page_no]
                        )
                    section_pages_by_no[page_no] = page_payload
                    await event_queue.put(
                        {
                            "type": "page_save",
                            "section": section,
                            "page_payload": page_payload,
                            "is_revision": is_revision,
                        }
                    )
            return True

        if writable_page_nos:
            if not await generate_pages(writable_page_nos, is_revision=False, feedback={}):
                return
            await cls._put_sse_event(
                event_queue,
                "phase",
                {
                    "code": "script.section.saved",
                    "section_no": section.section_no,
                },
            )
            await event_queue.put({"type": "section_pages", "section": section, "reviews": []})
        else:
            # 本分段待审页全部是人工修订页，跳过 Writer，直接进入监督复审。
            await cls._put_sse_event(
                event_queue,
                "phase",
                {
                    "code": "script.section.worker_started",
                    "worker_no": worker_no,
                    "section_no": section.section_no,
                },
            )

        for review_round in range(1, 4):
            if cancel_token is not None and cancel_token.is_set():
                await event_queue.put({"type": "suspended"})
                return
            review_visual = work.review_visual_context
            context = dict(
                outline=outline,
                current_section=cls._snapshot_agent_context(section, review_visual),
                section_scenes=review_visual["scenes"],
                section_characters=review_visual["characters"],
                outline_characters=outline_characters,
            )
            fingerprints = {
                number: supervisor_agent.review_input_fingerprint(
                    page=section_pages_by_no[number], **context
                )
                for number in target_page_nos
            }
            pending_pages: list[dict] = []
            structural_failures: list[dict] = []
            for number in target_page_nos:
                fp = fingerprints[number]
                cached_pass = passed_reviews.get(fp)
                if cached_pass is not None:
                    if reviews_by_no.get(number) != cached_pass:
                        reviews_by_no[number] = cached_pass
                        await event_queue.put(
                            {"type": "page_review", "section": section, "review": cached_pass}
                        )
                    continue
                if number in manual_page_nos and fp in cached_manual_reviews:
                    reviews_by_no[number] = cached_manual_reviews[fp]
                    continue

                page_payload = section_pages_by_no[number]
                if number in manual_page_nos:
                    try:
                        cls._normalize_single_page(
                            pages=[page_payload],
                            section=section,
                            page_no=number,
                        )
                        cls._validate_page_visual_references(
                            pages=[page_payload],
                            visual_context=review_visual,
                        )
                    except ValueError as exc:
                        structural_review = {
                            "page_no": number,
                            "passed": False,
                            "summary": str(exc),
                            "revision_suggestions": [str(exc)],
                            "review_source": ScriptReviewSource.STRUCTURAL.value,
                            "summary_code": "script.trial.structure_invalid",
                        }
                        structural_failures.append(structural_review)
                        reviews_by_no[number] = structural_review
                        cached_manual_reviews[fp] = structural_review
                        continue
                pending_pages.append(page_payload)

            async def on_page_review(review: dict) -> None:
                number = int(review["page_no"])
                reviews_by_no[number] = review
                fp = fingerprints[number]
                if review["passed"]:
                    passed_reviews[fp] = review
                elif number in manual_page_nos:
                    cached_manual_reviews[fp] = review
                await event_queue.put(
                    {"type": "page_review", "section": section, "review": review}
                )

            for structural_review in structural_failures:
                await event_queue.put(
                    {
                        "type": "page_review_pending",
                        "section": section,
                        "page_nos": [int(structural_review["page_no"])],
                    }
                )
                await event_queue.put(
                    {
                        "type": "page_review",
                        "section": section,
                        "review": structural_review,
                    }
                )

            if pending_pages:
                async with slots.review:
                    if cancel_token is not None and cancel_token.is_set():
                        await event_queue.put({"type": "suspended"})
                        return
                    await event_queue.put(
                        {
                            "type": "page_review_pending",
                            "section": section,
                            "page_nos": [page["page_no"] for page in pending_pages],
                        }
                    )
                    await cls._put_sse_event(
                        event_queue,
                        "phase",
                        {
                            "code": "script.section.review_started",
                            "section_no": section.section_no,
                            "attempt": review_round,
                            "page_nos": [page["page_no"] for page in pending_pages],
                        },
                    )
                    cancelled, _result = await await_with_cancel(
                        cancel_token,
                        cls._review_section_with_callback(
                            supervisor_agent=supervisor_agent,
                            pages=pending_pages,
                            on_page_review=on_page_review,
                            **context,
                        ),
                    )
                if cancelled:
                    await event_queue.put({"type": "suspended"})
                    return

            reviews = [reviews_by_no[number] for number in sorted(target_page_nos)]
            if cls._section_review_passed({"reviews": reviews}):
                await event_queue.put(
                    {
                        "type": "section_review_passed",
                        "section": section,
                        "reviews": reviews,
                    }
                )
                await cls._put_sse_event(
                    event_queue,
                    "phase",
                    {
                        "code": "script.section.review_passed",
                        "section_no": section.section_no,
                    },
                )
                await cls._put_sse_event(
                    event_queue,
                    "phase",
                    {
                        "code": "script.section.worker_completed",
                        "worker_no": worker_no,
                        "section_no": section.section_no,
                    },
                )
                return

            failed_page_nos = cls._revision_page_nos_from_reviews(reviews)
            # manual 页面绝不交给 Writer 修订；只修订 AI 负责的未通过页面。
            revision_page_nos = [
                number for number in failed_page_nos if number not in manual_page_nos
            ]
            if not revision_page_nos or review_round >= 3:
                raise SectionGenerationError(
                    f"第 {section.section_no} 段脚本监督未通过：{cls._review_feedback(reviews)}",
                    page_nos=failed_page_nos or target_page_nos,
                )
            await cls._put_sse_event(
                event_queue,
                "phase",
                {
                    "code": "script.section.review_revision_started",
                    "section_no": section.section_no,
                    "revision_page_nos": revision_page_nos,
                },
            )
            if not await generate_pages(
                revision_page_nos,
                is_revision=True,
                feedback=cls._review_feedback_by_page_no(reviews),
            ):
                return

    @staticmethod
    async def _put_sse_event(
        event_queue: asyncio.Queue[dict],
        event_name: str,
        payload: dict,
    ) -> None:
        """把进度事件包装进 worker 队列。"""

        await event_queue.put({"type": "event", "event": event_name, "payload": payload})

    @classmethod
    async def generate_page_payload_from_snapshot(
        cls,
        *,
        writer_agent: PageScriptWriterAgent,
        cancel_token: asyncio.Event | None,
        outline: str,
        total_pages: int,
        section: SectionSnapshot | ScriptSection,
        page_no: int,
        visual_context: dict,
        outline_characters: list[dict],
        previous_context: dict,
        user_requirement: str,
        current_pages: list[dict],
        is_revision: bool,
        feedback: str,
    ) -> tuple[bool, dict | None, list[tuple[str, dict]]]:
        """仅基于不可变快照生成并校验单页 payload，不落库；并发 worker 使用。"""

        events: list[tuple[str, dict]] = []
        page_feedback = feedback
        for attempt in range(1, 4):
            if cancel_token is not None and cancel_token.is_set():
                return True, None, events
            events.append(
                (
                    "phase",
                    {
                        "code": "script.page.generating",
                        "section_no": section.section_no,
                        "page_no": page_no,
                        "attempt": attempt,
                    },
                )
            )
            cancelled, raw_pages = await await_with_cancel(
                cancel_token,
                writer_agent.generate_page(
                    outline=outline,
                    total_pages=total_pages,
                    current_section=cls._snapshot_agent_context(section, visual_context),
                    target_page_no=page_no,
                    section_scenes=visual_context["scenes"],
                    section_characters=visual_context["characters"],
                    previous_context=previous_context,
                    outline_characters=outline_characters,
                    user_requirement=user_requirement,
                    feedback=page_feedback,
                    is_revision=is_revision,
                    current_pages=current_pages,
                ),
            )
            if cancelled:
                return True, None, events
            try:
                normalized_page = cls._normalize_single_page(
                    pages=raw_pages,
                    section=section,
                    page_no=page_no,
                )[0]
                cls._validate_page_visual_references(
                    pages=[normalized_page],
                    visual_context=visual_context,
                )
                return False, normalized_page, events
            except ValueError as exc:
                page_feedback = str(exc)
                events.append(
                    (
                        "phase",
                        {
                            "code": "script.page.validation_failed",
                            "section_no": section.section_no,
                            "page_no": page_no,
                            "attempt": attempt,
                        },
                    )
                )
                if attempt >= 3:
                    raise ValueError(f"第 {page_no} 页脚本连续 3 次校验失败：{page_feedback}") from exc
        return False, None, events

    @staticmethod
    def _validate_page_visual_references(*, pages: list[dict], visual_context: dict) -> None:
        """用 worker 内存中的视觉设定先做引用校验，避免无效页面进入落库队列。"""

        scene_keys = {
            str(scene.get("scene_key", "")).strip()
            for scene in visual_context.get("scenes", [])
            if isinstance(scene, dict)
        }
        character_keys = {
            str(character.get("character_key", "")).strip()
            for character in visual_context.get("characters", [])
            if isinstance(character, dict)
        }
        for page in pages:
            page_no = page.get("page_no")
            scene_key = str(page.get("scene_key", "")).strip()
            if scene_key not in scene_keys:
                allowed = "、".join(sorted(scene_keys)) or "无"
                raise ValueError(
                    f"第 {page_no} 页 scene_key={scene_key or '空'} 不属于当前分段；"
                    f"只能逐字选择以下 scene_key：{allowed}。"
                    "请用其中一个场景重写整页，删除未锁定场景的空间、家具和主光源。"
                )
            if page.get("scene_conditions") is None:
                raise ValueError(f"第 {page_no} 页必须提供 scene_conditions，本页条件不能写入固定场景。")
            page_character_keys = page.get("character_keys", [])
            for character_key in page_character_keys:
                if character_key not in character_keys:
                    allowed = "、".join(sorted(character_keys)) or "无"
                    raise ValueError(
                        f"第 {page_no} 页 character_key={character_key} 不属于当前分段；"
                        f"只能逐字选择以下 character_key：{allowed}。"
                    )
            ScriptService._validate_visible_character_bindings(
                page=page, characters=visual_context.get("characters", [])
            )

    @staticmethod
    def _validate_visible_character_bindings(*, page: dict, characters: list[dict]) -> None:
        """校验人物字段的明确列举，避免漏绑身份；剧情和对白提名不代表入镜。"""

        text = str(page.get("characters", "")).strip()
        keys = set(page.get("character_keys", []))
        aliases: dict[str, set[str]] = {}
        for character in characters:
            if not isinstance(character, dict):
                continue
            key = str(character.get("character_key", "")).strip()
            if key:
                for alias in (key, str(character.get("name", "")).strip()):
                    if alias:
                        aliases.setdefault(alias, set()).add(key)
        # 同名角色无法仅凭文字确定归属，留给 Supervisor；较长名字优先避免子串误认。
        names = sorted(aliases, key=lambda name: (-len(name), name))
        occurrences: dict[str, list[bool]] = {}
        if names:
            name_pattern = "|".join(
                (r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])")
                if re.fullmatch(r"[A-Za-z0-9_]+", name)
                else re.escape(name)
                for name in names
            )
            matches = list(re.finditer(name_pattern, text))
            for index, match in enumerate(matches):
                matching_keys = aliases[match.group()]
                if len(matching_keys) != 1:
                    continue
                # 只解释紧邻姓名的声明，不让另一人物的“不入镜”污染当前人物。
                before = re.split(r"[，,；;。\n]", text[:match.start()])[-1]
                end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
                after = re.split(r"[；;。\n]", text[match.end():end])[0]
                offscreen = bool(
                    re.search(r"(?:画外|镜头外|画面外|不入镜|未入镜|未出场)(?:音|声音)?的?\s*$", before)
                    or re.match(
                        r"[\s，,:：（(]*(?:(?:本页|此页|本人|仅|只|作为|以)\s*)*"
                        r"(?:(?:不|未|没有)(?:在画面中?)?(?:入镜|出镜|出场|出现)|"
                        r"不在画面|画面外|镜头外|画外音|只闻其声|"
                        r"(?:仅|只有|只)[^，,；;。\n]{0,8}(?:声音|话音))",
                        after,
                    )
                )
                occurrences.setdefault(next(iter(matching_keys)), []).append(not offscreen)
        visible = {key for key, flags in occurrences.items() if any(flags)}
        offscreen_only = set(occurrences) - visible
        missing = visible - keys
        if missing:
            raise ValueError(
                f"第 {page.get('page_no')} 页 characters 明确列出的入镜人物缺少 character_keys："
                f"{'、'.join(sorted(missing))}。请补齐所有入镜人物的 key；"
                "画外音或仅被提及的人物不要列入 characters。"
            )
        if keys & offscreen_only:
            raise ValueError(
                f"第 {page.get('page_no')} 页 character_keys 包含明确不入镜的人物："
                f"{'、'.join(sorted(keys & offscreen_only))}。仅绑定本页实际可见人物。"
            )
        no_characters = bool(re.fullmatch(r"(?:无|无人|无(?:可见)?(?:角色|人物)(?:出场|入镜|出镜)?)[。.!！]?", text))
        if no_characters and keys:
            raise ValueError(f"第 {page.get('page_no')} 页声明无角色出场，character_keys 必须为空。")
        if text and not no_characters and not keys and not offscreen_only:
            raise ValueError(f"page {page.get('page_no')} has characters text but no character_keys")


    @staticmethod
    def _find_page_payload(pages: list, page_no: int) -> dict:
        """从 Agent 输出中找到指定页；单页输出缺页时给出明确错误。"""

        for page in pages:
            if int(page.get("page_no", 0)) == page_no:
                return page
        if len(pages) == 1:
            return pages[0]
        raise ValueError(f"Generated script missing page_no: {page_no}")

    @staticmethod
    def _normalize_manual_page_payload(
        *,
        summary: str,
        characters: str,
        clothing: str,
        scene: str,
        composition: str,
        character_action: str,
        dialogue: str,
    ) -> dict:
        """校验人工编辑的结构化脚本，确保保存的数据可直接用于后续图片 Prompt。"""

        payload = {
            "summary": summary.strip(),
            "characters": characters.strip(),
            "clothing": clothing.strip(),
            "scene": scene.strip(),
            "composition": composition.strip(),
            "character_action": character_action.strip(),
            "dialogue": dialogue.strip() or "无",
        }
        for field_name in (
            "summary",
            "characters",
            "clothing",
            "scene",
            "composition",
            "character_action",
        ):
            if not payload[field_name]:
                raise ValueError(f"Page field cannot be empty: {field_name}")
        return payload

    @staticmethod
    def _page_payload_for_save(page_payload: dict) -> dict:
        """从 Agent 输出中取出真正落库的页面结构化字段。"""

        return {
            "summary": str(page_payload.get("summary", "")).strip(),
            "characters": str(page_payload.get("characters", "")).strip(),
            "clothing": str(page_payload.get("clothing", "")).strip(),
            "scene": str(page_payload.get("scene", "")).strip(),
            "composition": str(page_payload.get("composition", "")).strip(),
            "character_action": str(page_payload.get("character_action", "")).strip(),
            "dialogue": str(page_payload.get("dialogue", "")).strip() or "无",
            "scene_conditions": page_payload.get("scene_conditions"),
        }

    @staticmethod
    def _page_to_writer_payload(page: ComicPage) -> dict:
        """把已落库页面转成 Writer 上下文需要的结构化页面字段。"""

        return {
            "scene_conditions": page_scene_conditions(page),
            "section_no": page.section.section_no if page.section is not None else None,
            "page_no": page.page_no,
            "scene_key": page.script_scene.scene_key if page.script_scene is not None else "",
            "character_keys": [
                character.character_key
                for character in sorted(page.visual_characters, key=lambda item: item.character_key)
            ],
            "summary": page.summary or "",
            "characters": page.characters or "",
            "clothing": page.clothing or "",
            "scene": page.scene or "",
            "composition": page.composition or "",
            "character_action": page.character_action or "",
            "dialogue": page.dialogue or "无",
            "is_revision": False,
            "revision_note": "",
        }

    @staticmethod
    def _normalize_scene_payload(raw_scene: dict) -> dict:
        """规范化中心化场景设定，确保后续 Prompt 可以稳定复用。"""

        payload = {
            "scene_key": str(raw_scene.get("scene_key", "")).strip(),
            "reference_subject_key": raw_scene.get("reference_subject_key"),
            "name": str(raw_scene.get("name", "")).strip(),
            "location_type": str(raw_scene.get("location_type", "")).strip(),
            "time_of_day": str(raw_scene.get("time_of_day", "")).strip(),
            "lighting": str(raw_scene.get("lighting", "")).strip(),
            "weather": str(raw_scene.get("weather", "")).strip(),
            "environment_details": str(raw_scene.get("environment_details", "")).strip(),
            "color_palette": str(raw_scene.get("color_palette", "")).strip(),
            "negative_constraints": str(raw_scene.get("negative_constraints", "")).strip(),
        }
        for field_name in ("scene_key", "name", "environment_details"):
            if not payload[field_name]:
                raise ValueError(f"scene setting missing required field: {field_name}")
        return payload

    @staticmethod
    def _normalize_character_payload(raw_character: dict) -> dict:
        """规范化分段角色细化设定，允许发型服装在当前分段内覆盖默认值。"""

        payload = {
            "character_key": str(raw_character.get("character_key", "")).strip(),
            "name": str(raw_character.get("name", "")).strip(),
            "section_role": str(raw_character.get("section_role", "")).strip(),
            "current_hairstyle": str(raw_character.get("current_hairstyle", "")).strip(),
            "current_clothing": str(raw_character.get("current_clothing", "")).strip(),
            "current_accessories": str(raw_character.get("current_accessories", "")).strip(),
            "current_state": str(raw_character.get("current_state", "")).strip(),
            "emotion": str(raw_character.get("emotion", "")).strip(),
            "temporary_changes": str(raw_character.get("temporary_changes", "")).strip() or "无",
            "negative_constraints": str(raw_character.get("negative_constraints", "")).strip(),
        }
        for field_name in ("character_key", "name", "section_role"):
            if not payload[field_name]:
                raise ValueError(f"character setting missing required field: {field_name}")
        return payload

    def _save_section_visual_settings(
        self,
        *,
        task_id: int,
        section_id: int,
        outline_version_id: int,
        scenes: list,
        characters: list,
        commit: bool = True,
        derive_drafts: bool = True,
    ) -> VisualSettingsDraftSummary | None:
        """保存锁定视觉设定；可按需在同一事务内跳过草稿派生，由外层事务完成后统一派生。"""

        scene_payloads = [
            self._normalize_scene_payload(scene)
            for scene in scenes
            if isinstance(scene, dict)
        ]
        character_payloads = [
            self._normalize_character_payload(character)
            for character in characters
            if isinstance(character, dict)
        ]
        if not scene_payloads:
            raise ValueError("section visual settings must include at least one scene")
        outline_characters_by_key = {
            character.character_key: character
            for character in self.repository.list_outline_characters(outline_version_id)
        }
        task = self.get_script_task(task_id)
        persisted_scenes = []
        subjects = ReferenceSubjectRepository(self.repository.session)
        for scene in scene_payloads:
            subject_key = scene.pop("reference_subject_key", None)
            subject = None
            for field in ("time_of_day", "weather", "lighting"):
                scene[field] = ""
            if subject_key:
                subject = subjects.get_by_key(task.project_id, VisualEntityType.SCENE, subject_key)
                if subject is None:
                    raise AppError("script.scene_binding_invalid", status_code=422)
                # 复用目录意味着复用原地点身份，不用新措辞改写既有设定。
                scene.update(name=subject.name, location_type="", environment_details=subject.description,
                             color_palette="", negative_constraints=subject.negative_constraints)
            persisted = self.repository.upsert_script_scene(
                task_id=task_id,
                commit=commit,
                **scene,
            )
            if subject is not None:
                self.repository.set_script_scene_reference_subject(
                    persisted,
                    subject.id,
                    commit=commit,
                )
            persisted_scenes.append(persisted)
        persisted_characters = []
        for character in character_payloads:
            persisted_character = self.repository.upsert_script_section_character(
                section_id=section_id,
                outline_character_id=(
                    outline_characters_by_key[character["character_key"]].id
                    if character["character_key"] in outline_characters_by_key
                    else None
                ),
                task_id=task_id,
                commit=commit,
                **character,
            )
            persisted_characters.append(persisted_character)
        if not derive_drafts:
            return None
        task = self.get_script_task(task_id)
        return VisualSettingsService(
            VisualSettingsRepository(self.repository.session)
        ).derive_script_visual_drafts(
            project_id=task.project_id,
            scenes=persisted_scenes,
            characters=persisted_characters,
        )

    def _neutral_scene_catalog(self, project_id: int) -> list[dict]:
        """向规划提供项目固定场景目录，供分段复用地点身份。"""
        return [{"key": item.key, "name": item.name, "description": item.description,
                 "negative_constraints": item.negative_constraints}
                for item in ReferenceSubjectRepository(self.repository.session).list(project_id, VisualEntityType.SCENE)]

    def _validate_neutral_scene_plan(
        self,
        sections: list[dict],
        *,
        project_id: int | None = None,
        scene_catalog: list[dict] | None = None,
        require_page_plan: bool = False,
    ) -> None:
        """锁定前校验目录身份、逐页地点覆盖与重复 key；支持传入已冻结目录避免异步规划阶段触碰 DB。"""
        if scene_catalog is None:
            if project_id is None:
                raise ValueError("either project_id or scene_catalog is required")
            scene_catalog = self._neutral_scene_catalog(project_id)
        self.validate_neutral_scene_plan_with_catalog(
            sections,
            scene_catalog=scene_catalog,
            require_page_plan=require_page_plan,
        )

    @classmethod
    def validate_neutral_scene_plan_with_catalog(
        cls,
        sections: list[dict],
        *,
        scene_catalog: list[dict],
        require_page_plan: bool = False,
    ) -> None:
        """基于已冻结的地点目录纯内存校验分段计划，不在异步阶段接触数据库。"""
        catalog_keys = {item["key"] for item in scene_catalog}
        definitions: dict[str, tuple] = {}
        reused_keys: dict[str, str] = {}
        fixed_fields = ("name", "location_type", "environment_details", "color_palette", "negative_constraints")
        for section in sections:
            section_keys: set[str] = set()
            for raw in section.get("scenes", []):
                scene = cls._normalize_scene_payload(raw)
                key, subject_key = scene["scene_key"], scene["reference_subject_key"]
                if key in section_keys:
                    raise ValueError(f"duplicate scene_key in section: {key}")
                section_keys.add(key)
                if subject_key is not None and subject_key not in catalog_keys:
                    raise ValueError(f"unknown neutral scene catalog key: {subject_key}")
                if subject_key is not None:
                    if subject_key in reused_keys and reused_keys[subject_key] != key:
                        raise ValueError(f"same catalog location must reuse scene_key: {reused_keys[subject_key]}")
                    reused_keys[subject_key] = key
                if any(scene[field] for field in ("time_of_day", "weather", "lighting")):
                    raise ValueError(f"fixed location must not define page conditions: {key}")
                definition = (subject_key,) if subject_key is not None else tuple(scene[field] for field in fixed_fields)
                if key in definitions and definitions[key] != definition:
                    raise ValueError(f"fixed location definition changed across sections: {key}")
                definitions[key] = definition
            section["page_plan"] = cls._normalize_section_page_plan(section, required=require_page_plan)

    def _ensure_task_visual_settings_drafts(
        self,
        task_id: int,
    ) -> VisualSettingsDraftSummary:
        """为旧任务续跑补齐草稿；派生服务会保留所有已有人工绑定。"""

        task = self.get_script_task(task_id)
        return VisualSettingsService(
            VisualSettingsRepository(self.repository.session)
        ).derive_script_visual_drafts(
            project_id=task.project_id,
            scenes=self.repository.list_script_scenes(task_id),
            characters=self.repository.list_script_characters(task_id),
        )

    def _visual_settings_for_section(
        self,
        *,
        task_id: int,
        section_id: int,
        outline_version_id: int,
        pages: list[dict],
    ) -> dict:
        """读取已锁定视觉设定并校验页面引用，防止 Writer 新增或改写设定。"""

        del outline_version_id
        scene_ids_by_key = {
            scene.scene_key: scene.id
            for scene in self.repository.list_script_scenes(task_id)
        }
        section_characters = self.repository.list_script_section_characters(section_id)
        character_ids_by_key = {
            character.character_key: character.id
            for character in section_characters
        }
        for page in pages:
            scene_key = str(page.get("scene_key", "")).strip()
            if not scene_key:
                raise ValueError(f"page {page.get('page_no')} missing required field: scene_key")
            if scene_key not in scene_ids_by_key:
                raise ValueError(f"page {page.get('page_no')} scene_key not found: {scene_key}")
            page_character_keys = page.get("character_keys", [])
            for character_key in page_character_keys:
                if character_key not in character_ids_by_key:
                    raise ValueError(
                        f"page {page.get('page_no')} character_key not found: {character_key}"
                    )
            self._validate_visible_character_bindings(
                page=page,
                characters=[
                    {"character_key": character.character_key, "name": character.name}
                    for character in section_characters
                ],
            )

        return {
            "scene_ids_by_key": scene_ids_by_key,
            "character_ids_by_key": character_ids_by_key,
        }

    def _section_visual_context(
        self,
        *,
        task_id: int,
        section: ScriptSection,
        outline_version_id: int,
    ) -> dict:
        """读取当前分段已锁定的场景和角色设定，作为 Writer/Supervisor 的唯一视觉来源。"""

        del outline_version_id
        task = self.get_script_task(task_id)
        planned_section = self._planned_section_payload(
            section_plan=task.section_plan,
            section_no=section.section_no,
        )
        planned_scene_keys = {
            str(scene.get("scene_key", "")).strip()
            for scene in planned_section.get("scenes", [])
            if isinstance(scene, dict)
        }
        all_scenes = [self._scene_to_payload(scene) for scene in self.repository.list_script_scenes(task_id)]
        section_scenes = (
            [scene for scene in all_scenes if scene["scene_key"] in planned_scene_keys]
            if planned_scene_keys
            else all_scenes
        )
        section_characters = [
            self._character_to_payload(character)
            for character in self.repository.list_script_section_characters(section.id)
        ]
        if not section_scenes:
            raise ValueError(f"section {section.section_no} has no locked scenes")
        return {
            "scenes": section_scenes,
            "characters": section_characters,
            "page_plan": planned_section.get("page_plan") or [],
        }

    @classmethod
    def _snapshot_agent_context(
        cls,
        section: ScriptSection | SectionSnapshot,
        visual_context: dict,
    ) -> dict:
        """为纯快照 worker 构造分段上下文；传入 ORM 时回退统一序列化器。"""

        if isinstance(section, SectionSnapshot):
            return section.to_agent_payload(visual_context.get("page_plan") or [])
        return {**cls._section_to_payload(section), "page_plan": visual_context.get("page_plan") or []}

    def _section_agent_context(
        self,
        section: ScriptSection | SectionSnapshot,
        visual_context: dict,
    ) -> dict:
        """逐页规划随锁定视觉快照传入 Agent，兼容没有 page_plan 的历史任务。"""

        if isinstance(section, SectionSnapshot):
            return section.to_agent_payload(visual_context.get("page_plan") or [])
        return {**self._section_to_payload(section), "page_plan": visual_context.get("page_plan") or []}

    @staticmethod
    def _planned_section_payload(*, section_plan: list[dict] | str | None, section_no: int) -> dict:
        """从任务保存的 section_plan 中取回某个分段的原始规划内容。"""

        if not section_plan:
            return {}
        if isinstance(section_plan, str):
            try:
                sections = json.loads(section_plan)
            except json.JSONDecodeError:
                return {}
        else:
            sections = section_plan
        if not isinstance(sections, list):
            return {}
        for section in sections:
            if isinstance(section, dict) and int(section.get("section_no", 0)) == section_no:
                return section
        return {}

    @staticmethod
    def _section_review_passed(review_result: dict) -> bool:
        """判断监督结果是否整体通过；只要任一页不通过就进入修订重试。"""

        reviews = review_result.get("reviews", [])
        valid_reviews = [review for review in reviews if isinstance(review, dict)]
        return bool(valid_reviews) and all(bool(review.get("passed")) for review in valid_reviews)

    @staticmethod
    def _review_feedback(reviews: list[dict]) -> str:
        """把监督意见压成给 Writer 的修订反馈，保持按页定位。"""

        feedback_lines: list[str] = []
        for review in reviews:
            if review.get("passed"):
                continue
            suggestions = review.get("revision_suggestions", [])
            if not isinstance(suggestions, list):
                suggestions = [str(suggestions)]
            feedback_lines.append(
                "第 {page_no} 页：{summary}；修改意见：{suggestions}".format(
                    page_no=review.get("page_no", "-"),
                    summary=review.get("summary", ""),
                    suggestions="；".join(str(item) for item in suggestions if str(item).strip()),
                )
            )
        return "\n".join(feedback_lines) or "监督未通过，请按逐页意见修订。"

    @staticmethod
    def _review_feedback_by_page_no(reviews: list[dict]) -> dict[int, str]:
        """把监督意见按页码拆分，供单页修订时精确传入。"""

        feedback_by_page_no: dict[int, str] = {}
        revision_rule = PromptLoader.load("script_revision_protocol.md")
        for review in reviews:
            if not isinstance(review, dict) or review.get("passed"):
                continue
            try:
                page_no = int(review.get("page_no", 0))
            except (TypeError, ValueError):
                continue
            if page_no <= 0:
                continue
            suggestions = review.get("revision_suggestions", [])
            if not isinstance(suggestions, list):
                suggestions = [str(suggestions)]
            feedback_by_page_no[page_no] = "{rule}\n第 {page_no} 页：{summary}；修改意见：{suggestions}".format(
                rule=revision_rule,
                page_no=page_no,
                summary=review.get("summary", ""),
                suggestions="；".join(str(item) for item in suggestions if str(item).strip()),
            )
        return feedback_by_page_no

    @staticmethod
    def _revision_page_nos_from_reviews(reviews: list[dict]) -> list[int]:
        """从监督结果中提取需要局部修订的页码。"""

        page_nos: set[int] = set()
        for review in reviews:
            if not isinstance(review, dict) or review.get("passed"):
                continue
            try:
                page_no = int(review.get("page_no", 0))
            except (TypeError, ValueError):
                continue
            if page_no > 0:
                page_nos.add(page_no)
        return sorted(page_nos)

    @staticmethod
    def _default_single_page_scene() -> dict:
        """单页生成兼容入口使用的最小默认场景；前端主流程已不使用单页生成。"""

        return {
            "scene_key": "single_page_scene",
            "name": "单页场景",
            "location_type": "按当前页面脚本决定",
            "time_of_day": "按当前页面脚本决定",
            "lighting": "按当前页面脚本决定",
            "weather": "按当前页面脚本决定",
            "environment_details": "根据大纲和本页内容生成统一场景。",
            "color_palette": "按当前页面情绪决定。",
            "negative_constraints": "不要生成与大纲冲突的地点和时代元素。",
        }

    @staticmethod
    def _default_single_page_characters(outline_characters: list[dict]) -> list[dict]:
        """单页生成兼容入口把大纲角色基准转成当前分段角色设定默认值。"""

        if not outline_characters:
            return [
                {
                    "character_key": "unknown_character",
                    "name": "未指定角色",
                    "section_role": "按当前页面脚本决定",
                    "current_hairstyle": "按当前页面脚本决定",
                    "current_clothing": "按当前页面脚本决定",
                    "current_accessories": "无",
                    "current_state": "按当前页面脚本决定",
                    "emotion": "按当前页面脚本决定",
                    "temporary_changes": "无",
                    "negative_constraints": "不要生成与大纲冲突的角色设定。",
                }
            ]
        return [
            {
                "character_key": str(character.get("character_key", "")).strip(),
                "name": str(character.get("name", "")).strip(),
                "section_role": str(character.get("role", "")).strip() or "单页出场角色",
                "current_hairstyle": str(character.get("default_hairstyle", "")).strip() or "沿用大纲默认发型",
                "current_clothing": str(character.get("default_clothing", "")).strip() or "沿用大纲默认服装",
                "current_accessories": str(character.get("default_accessories", "")).strip() or "沿用大纲默认配件",
                "current_state": "按当前页面脚本决定",
                "emotion": "按当前页面脚本决定",
                "temporary_changes": "无",
                "negative_constraints": str(character.get("negative_constraints", "")).strip() or "不得违背大纲角色基准",
            }
            for character in outline_characters
            if str(character.get("character_key", "")).strip()
        ]

    @staticmethod
    def _normalize_section_page_plan(section: dict, *, required: bool = False) -> list[dict]:
        """逐页落点必须完整覆盖分段并引用本段地点，不能把缺失场景留给 Writer。"""

        raw_plan = section.get("page_plan")
        if raw_plan is None or raw_plan == []:
            if required:
                raise ValueError(f"section {section.get('section_no')} must define page_plan for every page")
            return []
        if not isinstance(raw_plan, list):
            raise ValueError("section page_plan must be a list")
        expected_pages = set(range(int(section["page_start"]), int(section["page_end"]) + 1))
        scene_keys = {str(scene.get("scene_key", "")).strip() for scene in section.get("scenes", [])}
        normalized: dict[int, dict] = {}
        for item in raw_plan:
            if not isinstance(item, dict):
                raise ValueError("page_plan item must be an object")
            try:
                page_no = int(item.get("page_no", 0))
            except (TypeError, ValueError) as exc:
                raise ValueError("page_plan page_no must be an integer") from exc
            if page_no not in expected_pages:
                raise ValueError(f"page_plan page {page_no} outside section range")
            if page_no in normalized:
                raise ValueError(f"duplicate page_plan page_no: {page_no}")
            scene_key = str(item.get("scene_key") or "").strip()
            if not scene_key or scene_key not in scene_keys:
                raise ValueError(f"page_plan page {page_no} scene_key not defined in section: {scene_key}")
            beat = str(item.get("beat") or "").strip()
            if not beat:
                raise ValueError(f"page_plan page {page_no} missing core beat")
            normalized[page_no] = {"page_no": page_no, "scene_key": scene_key, "beat": beat}
        missing = sorted(expected_pages - normalized.keys())
        if missing:
            raise ValueError(f"page_plan missing pages: {missing}")
        return [normalized[page_no] for page_no in sorted(normalized)]

    @staticmethod
    def _normalize_section_plan(*, sections: list, total_pages: int) -> list[dict]:
        """校验并规范化分段计划，作为页面提交页码范围的权威依据。"""

        normalized_sections: list[dict] = []
        seen_section_nos: set[int] = set()
        for raw_section in sections:
            if not isinstance(raw_section, dict):
                raise ValueError("section plan item must be an object")
            section_no = int(raw_section["section_no"])
            page_start = int(raw_section["page_start"])
            page_end = int(raw_section["page_end"])
            if section_no in seen_section_nos:
                raise ValueError(f"duplicate section_no: {section_no}")
            if page_start < 1 or page_end > total_pages or page_start > page_end:
                raise ValueError(
                    f"invalid page range for section {section_no}: {page_start}-{page_end}"
                )
            seen_section_nos.add(section_no)
            normalized_sections.append(
                {
                    "section_no": section_no,
                    "page_start": page_start,
                    "page_end": page_end,
                    "title": str(raw_section.get("title", "")),
                    "description": str(raw_section.get("description", "")),
                    "page_plan": ScriptService._normalize_section_page_plan(raw_section),
                    "scenes": [
                        ScriptService._normalize_scene_payload(scene)
                        for scene in raw_section.get("scenes", [])
                        if isinstance(scene, dict)
                    ],
                    "characters": [
                        ScriptService._normalize_character_payload(character)
                        for character in raw_section.get("characters", [])
                        if isinstance(character, dict)
                    ],
                }
            )

        if not normalized_sections:
            raise ValueError("section plan cannot be empty")
        normalized_sections.sort(key=lambda section: section["page_start"])

        expected_start = 1
        for index, section in enumerate(normalized_sections, start=1):
            if section["section_no"] != index:
                raise ValueError(
                    f"section_no must start at 1 and increase by 1; expected {index}, "
                    f"got {section['section_no']}"
                )
            if section["page_start"] != expected_start:
                raise ValueError(
                    f"section plan must be continuous; expected page_start={expected_start}, "
                    f"got {section['page_start']} for section {section['section_no']}"
                )
            if not section["scenes"]:
                raise ValueError(f"section {section['section_no']} must define at least one scene")
            expected_start = section["page_end"] + 1
        if expected_start != total_pages + 1:
            raise ValueError(
                f"section plan must cover pages 1-{total_pages}; "
                f"last covered page is {expected_start - 1}"
            )
        return normalized_sections

    @staticmethod
    def _normalize_single_page_section_plan(*, sections: list, page_no: int) -> list[dict]:
        """校验并规范化单页模式的分段规划输出，确保仅含 section_no=1 且覆盖目标页。"""

        if not isinstance(sections, list) or len(sections) != 1 or not isinstance(sections[0], dict):
            raise ValueError(
                "single-page planning must use section_no=1 and cover only the target page"
            )
        raw_section = sections[0]
        section_no = int(raw_section.get("section_no", 0))
        page_start = int(raw_section.get("page_start", 0))
        page_end = int(raw_section.get("page_end", 0))
        if section_no != 1 or page_start != page_no or page_end != page_no:
            raise ValueError(
                "single-page planning must use section_no=1 and cover only the target page"
            )
        scenes = [
            ScriptService._normalize_scene_payload(scene)
            for scene in raw_section.get("scenes", [])
            if isinstance(scene, dict)
        ]
        if not scenes:
            raise ValueError("section 1 must define at least one scene")
        characters = [
            ScriptService._normalize_character_payload(character)
            for character in raw_section.get("characters", [])
            if isinstance(character, dict)
        ]
        return [
            {
                "section_no": 1,
                "page_start": page_no,
                "page_end": page_no,
                "title": str(raw_section.get("title", "")).strip() or "单页生成",
                "description": str(raw_section.get("description", "")).strip()
                or f"第 {page_no} 页单页脚本生成。",
                "page_plan": ScriptService._normalize_section_page_plan(raw_section, required=True),
                "scenes": scenes,
                "characters": characters,
            }
        ]

    @classmethod
    def _normalize_section_pages(
        cls, *, pages: list, section: ScriptSection | SectionSnapshot
    ) -> list[dict]:
        """校验当前分段脚本输出，确保 Agent 只能交付当前 section 的完整页码范围。"""

        expected_page_nos = set(range(section.page_start, section.page_end + 1))
        return cls._normalize_pages_for_expected_page_nos(
            pages=pages,
            section=section,
            expected_page_nos=expected_page_nos,
            error_label=(
                f"section {section.section_no} pages must cover "
                f"{section.page_start}-{section.page_end}"
            ),
        )

    @classmethod
    def _normalize_single_page(
        cls,
        *,
        pages: list,
        section: ScriptSection | SectionSnapshot,
        page_no: int,
    ) -> list[dict]:
        """校验单页 Writer 输出，只允许返回当前目标页。"""

        return cls._normalize_pages_for_expected_page_nos(
            pages=pages,
            section=section,
            expected_page_nos={page_no},
            error_label=(
                f"section {section.section_no} page generation must return exactly page {page_no}"
            ),
        )

    @classmethod
    def _normalize_revision_pages(
        cls,
        *,
        pages: list,
        section: ScriptSection | SectionSnapshot,
        expected_page_nos: list[int],
    ) -> list[dict]:
        """校验监督修订输出，只允许返回被监督点名的页面。"""

        expected_page_no_set = set(expected_page_nos)
        return cls._normalize_pages_for_expected_page_nos(
            pages=pages,
            section=section,
            expected_page_nos=expected_page_no_set,
            error_label=(
                f"section {section.section_no} revision pages must be exactly "
                f"{sorted(expected_page_no_set)}"
            ),
        )

    @staticmethod
    def _normalize_pages_for_expected_page_nos(
        *,
        pages: list,
        section: ScriptSection | SectionSnapshot,
        expected_page_nos: set[int],
        error_label: str,
    ) -> list[dict]:
        """统一校验页面脚本字段和页码集合；全量/局部修订共用这一套规则。"""

        if not isinstance(pages, list) or not pages:
            raise ValueError("section pages cannot be empty")
        if not expected_page_nos:
            raise ValueError("expected page numbers cannot be empty")

        required_text_fields = [
            "scene_key",
            "summary",
            "characters",
            "clothing",
            "scene",
            "composition",
            "character_action",
            "dialogue",
        ]
        normalized_pages: list[dict] = []
        seen_page_nos: set[int] = set()
        for raw_page in pages:
            if not isinstance(raw_page, dict):
                raise ValueError("page item must be an object")
            section_no = int(raw_page.get("section_no", 0))
            page_no = int(raw_page.get("page_no", 0))
            if section_no != section.section_no:
                raise ValueError(
                    f"page {page_no} section_no must be {section.section_no}, got {section_no}"
                )
            if page_no < section.page_start or page_no > section.page_end:
                raise ValueError(
                    f"page_no must be in section {section.section_no} range "
                    f"{section.page_start}-{section.page_end}, got {page_no}"
                )
            if page_no in seen_page_nos:
                raise ValueError(f"duplicate page_no in section {section.section_no}: {page_no}")
            character_keys = raw_page.get("character_keys", [])
            if not isinstance(character_keys, list):
                raise ValueError(f"page {page_no} character_keys must be a list")
            for field_name in required_text_fields:
                if not str(raw_page.get(field_name, "")).strip():
                    raise ValueError(f"page {page_no} missing required field: {field_name}")
            seen_page_nos.add(page_no)
            normalized_pages.append(
                {
                    "section_no": section_no,
                    "page_no": page_no,
                    "scene_key": str(raw_page.get("scene_key", "")).strip(),
                    "character_keys": [
                        str(character_key).strip()
                        for character_key in character_keys
                        if str(character_key).strip()
                    ],
                    "summary": str(raw_page.get("summary", "")).strip(),
                    "characters": str(raw_page.get("characters", "")).strip(),
                    "clothing": str(raw_page.get("clothing", "")).strip(),
                    "scene": str(raw_page.get("scene", "")).strip(),
                    "composition": str(raw_page.get("composition", "")).strip(),
                    "character_action": str(raw_page.get("character_action", "")).strip(),
                    "dialogue": str(raw_page.get("dialogue", "")).strip() or "无",
                    "is_revision": bool(raw_page.get("is_revision", False)),
                    "revision_note": str(raw_page.get("revision_note", "")).strip(),
                    "scene_conditions": (SceneConditions.model_validate(raw_page["scene_conditions"]).model_dump()
                                         if raw_page.get("scene_conditions") is not None else None),
                }
            )

        if seen_page_nos != expected_page_nos:
            missing = sorted(expected_page_nos - seen_page_nos)
            extra = sorted(seen_page_nos - expected_page_nos)
            raise ValueError(f"{error_label}; missing={missing}, extra={extra}")
        return sorted(normalized_pages, key=lambda page: page["page_no"])

    @staticmethod
    def _merge_revision_pages(
        *,
        current_pages: list[dict] | None,
        revision_pages: list[dict],
    ) -> list[dict]:
        """把监督修订页按 page_no 覆盖进当前完整 section 页面集。"""

        if not current_pages:
            raise ValueError("revision cannot be merged before full section pages exist")
        pages_by_no = {int(page["page_no"]): page for page in current_pages}
        for page in revision_pages:
            pages_by_no[int(page["page_no"])] = page
        return [pages_by_no[page_no] for page_no in sorted(pages_by_no)]

    def _save_section_pages(
        self,
        *,
        project_id: int,
        section: ScriptSection,
        pages: list[dict],
        visual_settings: dict,
        script_review_status: PageScriptReviewStatus = PageScriptReviewStatus.UNREVIEWED,
    ) -> list[ComicPage]:
        """当前 section 通过校验后再批量落库，避免保存半成品页面。"""

        saved_pages: list[ComicPage] = []
        for page_payload in pages:
            scene_id = visual_settings["scene_ids_by_key"][page_payload["scene_key"]]
            character_ids = [
                visual_settings["character_ids_by_key"][key]
                for key in page_payload.get("character_keys", [])
            ]
            saved_pages.append(
                self.repository.upsert_page_script(
                    project_id=project_id,
                    page_no=int(page_payload["page_no"]),
                    section_id=section.id,
                    scene_id=scene_id,
                    character_ids=character_ids,
                    script_review_status=script_review_status,
                    script_review_error=None,
                    **self._page_payload_for_save(page_payload),
                )
            )
        return saved_pages

    def _build_previous_sections_context(
        self,
        *,
        task_id: int,
        current_section_no: int,
    ) -> dict:
        """为当前分段生成准备历史上下文：全部摘要 + 最近两个完整分段结构化脚本。"""

        sections = [
            section
            for section in self.repository.list_script_sections(task_id)
            if section.section_no < current_section_no
        ]
        pages_by_section_id: dict[int, list[ComicPage]] = {}
        for page in self.repository.list_script_task_pages(task_id):
            if page.section_id is None:
                continue
            pages_by_section_id.setdefault(page.section_id, []).append(page)

        summaries: list[dict] = []
        for section in sections:
            section_pages = sorted(
                pages_by_section_id.get(section.id, []),
                key=lambda page: page.page_no,
            )
            page_nos = [page.page_no for page in section_pages if page.summary]
            summaries.append(
                {
                    "section_no": section.section_no,
                    "page_start": section.page_start,
                    "page_end": section.page_end,
                    "title": section.title,
                    "description": section.description,
                    "generated_pages": (
                        f"{min(page_nos)}-{max(page_nos)}" if page_nos else "无"
                    ),
                    "script_summary": self._script_excerpt(
                        "\n".join(self._page_context_text(page) for page in section_pages),
                        limit=300,
                    ),
                }
            )

        recent_full_sections: list[dict] = []
        for section in sections[-2:]:
            section_pages = sorted(
                pages_by_section_id.get(section.id, []),
                key=lambda page: page.page_no,
            )
            recent_full_sections.append(
                {
                    "section_no": section.section_no,
                    "page_start": section.page_start,
                    "page_end": section.page_end,
                    "title": section.title,
                    "pages": [
                        {
                            "page_no": page.page_no,
                            "summary": page.summary or "",
                            "characters": page.characters or "",
                            "clothing": page.clothing or "",
                            "scene": page.scene or "",
                            "composition": page.composition or "",
                            "character_action": page.character_action or "",
                            "dialogue": page.dialogue or "",
                        }
                        for page in section_pages
                        if page.summary
                    ],
                }
            )

        return {
            "completed_section_summaries": summaries,
            "recent_full_sections": recent_full_sections,
            "known_scenes": [
                self._scene_to_payload(scene)
                for scene in self.repository.list_script_scenes(task_id)
            ],
        }

    def _outline_characters_context(self, outline_version_id: int) -> list[dict]:
        """读取已确认大纲版本下的角色基准，供分段 Agent 细化当前分段状态。"""

        return [
            self._outline_character_to_payload(character)
            for character in self.repository.list_outline_characters(outline_version_id)
        ]

    @staticmethod
    def _script_excerpt(text: str, *, limit: int) -> str:
        """压缩历史脚本，给后续分段提供衔接线索但控制上下文长度。"""

        normalized = " ".join(text.split())
        if len(normalized) <= limit:
            return normalized
        return normalized[:limit].rstrip() + "..."

    @staticmethod
    def _page_context_text(page: ComicPage) -> str:
        """把结构化页面脚本压成历史上下文文本，供后续分段保持衔接。"""

        return " ".join(
            value
            for value in [
                page.summary,
                page.characters,
                page.clothing,
                page.scene,
                page.composition,
                page.character_action,
                page.dialogue,
            ]
            if value
        )

    @staticmethod
    def _page_to_payload(page: ComicPage) -> dict:
        """统一复用序列化器把页面 ORM 转成与 HTTP 完全一致的 JSON 字典。"""

        return serialize_script_page(page)

    @staticmethod
    def _scene_to_payload(scene: ScriptScene) -> dict:
        """把中心化场景设定转成 Agent 上下文和 API 可复用的结构。"""

        return {
            "reference_subject_id": scene.reference_subject_id,
            "id": scene.id,
            "task_id": scene.task_id,
            "scene_key": scene.scene_key,
            "name": scene.name,
            "location_type": scene.location_type,
            "time_of_day": scene.time_of_day,
            "lighting": scene.lighting,
            "weather": scene.weather,
            "environment_details": scene.environment_details,
            "color_palette": scene.color_palette,
            "negative_constraints": scene.negative_constraints,
            "created_at": scene.created_at.isoformat(),
            "updated_at": scene.updated_at.isoformat(),
        }

    @staticmethod
    def _character_to_payload(character: ScriptCharacter) -> dict:
        """把分段角色设定转成 Agent 上下文和 API 可复用的结构。"""

        return {
            "id": character.id,
            "section_id": character.section_id,
            "task_id": character.section.task_id if character.section is not None else None,
            "outline_character_id": character.outline_character_id,
            "character_key": character.character_key,
            "name": character.name,
            "section_role": character.section_role,
            "current_hairstyle": character.current_hairstyle,
            "current_clothing": character.current_clothing,
            "current_accessories": character.current_accessories,
            "current_state": character.current_state,
            "emotion": character.emotion,
            "temporary_changes": character.temporary_changes,
            "negative_constraints": character.negative_constraints,
            "outline_character": (
                ScriptService._outline_character_to_payload(character.outline_character)
                if character.outline_character is not None
                else None
            ),
            "created_at": character.created_at.isoformat(),
            "updated_at": character.updated_at.isoformat(),
        }

    @staticmethod
    def _outline_character_to_payload(character: OutlineCharacter) -> dict:
        """把大纲角色基准设定转成 Agent 上下文字典。"""

        return {
            "id": character.id,
            "outline_version_id": character.outline_version_id,
            "character_key": character.character_key,
            "name": character.name,
            "role": character.role,
            "background": character.background,
            "appearance": character.appearance,
            "negative_constraints": character.negative_constraints,
            "default_hairstyle": character.default_hairstyle,
            "default_clothing": character.default_clothing,
            "default_accessories": character.default_accessories,
            "default_color_palette": character.default_color_palette,
        }

    @staticmethod
    def _section_to_payload(section: ScriptSection) -> dict:
        """统一复用序列化器把分段 ORM 转成与 HTTP 完全一致的 JSON 字典。"""

        return serialize_script_section(section, include_pages=False)

    @staticmethod
    def _json_dumps(value) -> str:
        """用统一格式保存 Agent 结构化中间结果。"""

        import json

        return json.dumps(value, ensure_ascii=False)
