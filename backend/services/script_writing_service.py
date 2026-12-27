"""Step 2 页面脚本写作、并发监督复审、人工编辑与只读规则试审服务。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from copy import deepcopy
from datetime import datetime
from dataclasses import dataclass
import logging
import time
from typing import Any

from backend.agents.page_script_writer_agent import PageScriptWriterAgent
from backend.agents.script_supervisor_agent import ScriptSupervisorAgent
from backend.api.schemas.script import ScriptPageReviewAnnotation
from backend.api.serializers.scripts import (
    extract_blocked_review_annotations,
    serialize_script_page,
    serialize_script_section,
)
from backend.decision_clients.factory import JevConfigInput, get_jev_config_snapshot
from backend.i18n.errors import AppError, translate
from backend.jobs.models import BackgroundJob
from backend.jobs.repository import JobRepository, active_job_error_params
from backend.llm_clients.concurrency import AdaptiveConcurrencyController
from backend.llm_clients.factory import (
    LLMConfigInput,
    build_llm_config_input,
    default_llm_config_input,
    get_active_chat_config_snapshot,
)
from backend.models.comic import (
    ComicPage,
    ComicScript,
    ProjectCharacter,
    ProjectScene,
    ScriptSection,
    ScriptSectionCharacter,
)
from backend.models.enums import (
    AIOutputLanguage,
    JobKind,
    JobLane,
    JobTargetType,
    PageScriptReviewStatus,
    PageScriptSource,
    ResolvedOutputLanguage,
    ScriptPlanStatus,
    ScriptReviewSource,
    ScriptReviewStageStatus,
    ScriptSectionWritingStatus,
)
from backend.models.scene_conditions import SceneConditions, page_scene_conditions
from backend.models.script_review_rules import ScriptReviewRuleSnapshot
from backend.repositories.comic_repository import KEEP_EXISTING_VALUE, ComicRepository
from backend.repositories.script_review_rule_repository import ScriptReviewRuleRepository
from backend.repositories.visual_settings_repository import VisualSettingsRepository
from backend.services.script_review_rule_service import ScriptReviewRuleService
from backend.utils.output_language import (
    coerce_resolved_output_language,
    resolve_app_output_language,
)
from backend.utils.prompt_loader import PromptLoader
from backend.utils.script_review_rule_loader import default_script_review_rules


def get_script_review_rule_snapshot(*, session) -> ScriptReviewRuleSnapshot:
    config = ScriptReviewRuleService(ScriptReviewRuleRepository(session)).get_config()
    return ScriptReviewRuleSnapshot(rules=tuple(config["rules"]))


logger = logging.getLogger(__name__)
JEV_MAX_CONCURRENCY = 50
LLM_MAX_CONCURRENCY = 150


async def await_with_cancel(
    cancel_token: asyncio.Event | None,
    coro: Awaitable[Any],
) -> tuple[bool, Any]:
    """等待协程或协作取消令牌；外层取消或令牌置位时均立即 cancel 并回收子任务。"""

    if cancel_token is None:
        return False, await coro
    if cancel_token.is_set():
        close = getattr(coro, "close", None)
        if callable(close):
            close()
        return True, None
    work_task = asyncio.create_task(coro)
    cancel_task = asyncio.create_task(cancel_token.wait())
    try:
        done, _ = await asyncio.wait(
            {work_task, cancel_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if work_task in done:
            return False, work_task.result()
        return True, None
    finally:
        if not work_task.done():
            work_task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await work_task
        if not cancel_task.done():
            cancel_task.cancel()
        with suppress(asyncio.CancelledError):
            await cancel_task


class SectionGenerationError(ValueError):
    """带未通过页码的分段写作异常，避免失败时误伤同段已通过页面。"""

    def __init__(
        self,
        message: str,
        *,
        page_nos: list[int] | None = None,
        code: str = "script.section_generation_failed",
    ):
        super().__init__(message)
        self.page_nos = sorted(set(page_nos or []))
        self.code = code


@dataclass(frozen=True)
class ScriptConcurrency:
    generation: asyncio.Semaphore
    review: asyncio.Semaphore
    decision: asyncio.Semaphore
    llm: AdaptiveConcurrencyController

    @classmethod
    def create(cls, section_limit: int) -> "ScriptConcurrency":
        limit = max(1, section_limit)
        return cls(
            generation=asyncio.Semaphore(limit),
            review=asyncio.Semaphore(limit),
            decision=asyncio.Semaphore(JEV_MAX_CONCURRENCY),
            llm=AdaptiveConcurrencyController(LLM_MAX_CONCURRENCY),
        )


@dataclass(frozen=True)
class SectionSnapshot:
    id: int
    script_id: int
    section_no: int
    page_start: int
    page_end: int
    title: str
    description: str
    writing_status: str

    def to_agent_payload(self, page_plan: list[dict] | None = None) -> dict[str, Any]:
        return {
            "id": self.id,
            "script_id": self.script_id,
            "section_no": self.section_no,
            "page_start": self.page_start,
            "page_end": self.page_end,
            "title": self.title,
            "description": self.description,
            "writing_status": self.writing_status,
            "page_plan": list(page_plan or []),
        }


@dataclass(frozen=True)
class SectionWritingWork:
    section: SectionSnapshot
    writer_visual_context: dict[str, Any]
    review_visual_context: dict[str, Any]
    previous_context: dict[str, Any]
    target_page_nos: tuple[int, ...]
    writable_page_nos: tuple[int, ...]
    manual_page_nos: tuple[int, ...]
    existing_pages_by_no: dict[int, dict[str, Any]]


@dataclass(frozen=True)
class SectionReviewWork:
    section: SectionSnapshot
    visual_context: dict[str, Any]
    pages: tuple[dict[str, Any], ...]


class ScriptWritingService:
    """Step 2 页面脚本写作、并发复审、人工编辑与只读试审服务。"""

    def __init__(self, repository: ComicRepository):
        self.repository = repository

    # ------------------------------------------------------------------
    # 查询与人工页面脚本编辑
    # ------------------------------------------------------------------

    def get_script(self, script_id: int) -> ComicScript:
        script = self.repository.get_script(script_id)
        if script is None:
            raise AppError("script.not_found", status_code=404)
        return script

    def list_script_sections(self, script_id: int) -> list[ScriptSection]:
        self.get_script(script_id)
        return self.repository.list_script_sections(script_id, include_pages=True)

    def list_script_pages(self, script_id: int) -> list[ComicPage]:
        self.get_script(script_id)
        return self.repository.list_script_pages(script_id)

    def list_script_scenes(self, script_id: int) -> list[ProjectScene]:
        self.get_script(script_id)
        return self.repository.list_script_scenes(script_id)

    def list_script_section_characters(
        self, script_id: int
    ) -> list[ScriptSectionCharacter]:
        self.get_script(script_id)
        return self.repository.list_script_section_characters(script_id)

    def update_manual_page_script(
        self,
        *,
        page_id: int,
        expected_updated_at: datetime | None = None,
        visual_description: str,
        composition: str,
        temporary_state: str = "",
        dialogue: str,
        scene_id: int | None | object = KEEP_EXISTING_VALUE,
        section_character_ids: list[int] | None = None,
        scene_conditions: SceneConditions | dict[str, Any] | None = None,
    ) -> ComicPage:
        """人工编辑页面脚本：标记 script_source=manual，保存后置为待审查。"""

        page = self.repository.get_page(page_id)
        if page is None:
            raise AppError("script.page_not_found", status_code=404)
        self._require_no_active_script_job(page.script_id)

        normalized = self._normalize_manual_page_payload(
            visual_description=visual_description,
            composition=composition,
            temporary_state=temporary_state,
            dialogue=dialogue,
        )
        resolved_scene_id: int | None | object = KEEP_EXISTING_VALUE
        if scene_id is not KEEP_EXISTING_VALUE:
            if scene_id is None:
                raise AppError("script.scene_binding_invalid", status_code=422)
            scene_obj = VisualSettingsRepository(self.repository.session).get_scene(
                int(scene_id)
            )
            if scene_obj is None or scene_obj.project_id != page.project_id:
                raise AppError("script.scene_binding_invalid", status_code=422)
            resolved_scene_id = scene_obj.id
        elif page.scene_id is None and page.planned_scene_id is not None:
            resolved_scene_id = page.planned_scene_id

        resolved_char_ids: list[int] | None = None
        if section_character_ids is not None:
            allowed_ids = {
                item.id for item in (page.section.characters if page.section else [])
            }
            unique_ids = list(dict.fromkeys(int(cid) for cid in section_character_ids))
            if any(cid not in allowed_ids for cid in unique_ids):
                raise AppError("script.character_binding_invalid", status_code=422)
            resolved_char_ids = unique_ids

        conditions_payload: dict[str, Any] | None = None
        if scene_conditions is not None:
            conditions_payload = (
                scene_conditions.model_dump()
                if isinstance(scene_conditions, SceneConditions)
                else SceneConditions.model_validate(scene_conditions).model_dump()
            )

        if expected_updated_at is not None:
            self.repository.claim_page_edit(page.id, expected_updated_at)
        return self.repository.save_page_script(
            page_id=page.id,
            scene_id=resolved_scene_id,
            section_character_ids=resolved_char_ids,
            scene_conditions=conditions_payload,
            script_source=PageScriptSource.MANUAL,
            script_review_status=PageScriptReviewStatus.UNREVIEWED,
            script_review_error=None,
            sync_plan_version=True,
            **normalized,
        )

    def clear_page_script(self, *, page_id: int) -> ComicPage:
        page = self.repository.get_page(page_id)
        if page is None:
            raise AppError("script.page_not_found", status_code=404)
        self._require_no_active_script_job(page.script_id)
        return self.repository.clear_page_script_by_id(page.id)

    def approve_manual_page(self, *, page_id: int) -> ComicPage:
        """单页本地结构校验并标记审查通过，不依赖 LLM 配置。"""

        page = self.repository.get_page(page_id)
        if page is None:
            raise AppError("script.page_not_found", status_code=404)
        self._require_no_active_script_job(page.script_id)
        section = self.repository.get_script_section(page.section_id)
        if section is None:
            raise AppError("script.section_not_found", status_code=404)

        scenes_map = {
            scene.scene_key: self._scene_to_payload(scene)
            for scene in sorted(section.scenes, key=lambda item: (item.scene_key, item.id))
        }
        if page.bound_scene is not None:
            scenes_map[page.bound_scene.scene_key] = self._scene_to_payload(
                page.bound_scene
            )
        characters = [
            self._section_character_to_payload(item)
            for item in sorted(
                section.characters,
                key=lambda item: (
                    item.character.character_key if item.character is not None else "",
                    item.id,
                ),
            )
        ]
        visual = {"scenes": list(scenes_map.values()), "characters": characters}
        payload = self._page_to_writer_payload(page)
        try:
            self._normalize_single_page(
                pages=[payload], section=section, page_no=page.page_no
            )
            self._validate_page_visual_references(
                pages=[payload], visual_context=visual
            )
        except ValueError as exc:
            raise AppError(
                "script.trial.structure_invalid",
                status_code=422,
                params={"page_no": page.page_no, "reason": str(exc)},
                debug_message=str(exc),
            ) from exc
        return self.repository.approve_page_script_manual(page_id=page.id)

    # ------------------------------------------------------------------
    # 提交 Step 2 写稿与复审后台 Job
    # ------------------------------------------------------------------

    def submit_writing_job(
        self,
        *,
        script_id: int,
        section_ids: list[int] | None = None,
        page_nos: list[int] | None = None,
        overwrite_passed: bool = False,
        outdated_only: bool = False,
        user_requirement: str | None = None,
        output_language: AIOutputLanguage | str | None = None,
        ui_locale: str | None = None,
    ) -> tuple[ComicScript, BackgroundJob]:
        """单事务校验规划已确认、冻结配置快照并提交 script_writing 后台 Job。"""

        script = self.get_script(script_id)
        self._require_no_active_script_job(script.id)
        if script.plan_status != ScriptPlanStatus.CONFIRMED:
            raise AppError("script.plan_not_confirmed", status_code=409)
        if script.outline_version_id is None or script.outline_version is None:
            raise AppError("outline.version_not_found", status_code=404)

        sections = self.repository.list_script_sections(script.id, include_pages=True)
        if not sections:
            raise AppError("script.plan_empty", status_code=409)

        normalized_section_ids: list[int] | None = None
        if section_ids is not None:
            valid_section_ids = {sec.id for sec in sections}
            normalized_section_ids = list(dict.fromkeys(int(sid) for sid in section_ids))
            if not normalized_section_ids or any(
                sid not in valid_section_ids for sid in normalized_section_ids
            ):
                raise AppError("common.validation_error", status_code=422)

        normalized_page_nos: list[int] | None = None
        if page_nos is not None:
            valid_page_nos = {page.page_no for sec in sections for page in sec.pages}
            normalized_page_nos = list(dict.fromkeys(int(pno) for pno in page_nos))
            if not normalized_page_nos or any(
                pno not in valid_page_nos for pno in normalized_page_nos
            ):
                raise AppError("script.pages_not_found", status_code=404)

        candidate_pages = [
            page
            for sec in sections
            if normalized_section_ids is None or sec.id in normalized_section_ids
            for page in sec.pages
            if normalized_page_nos is None or page.page_no in normalized_page_nos
        ]
        effective_overwrite_passed = bool(overwrite_passed)
        skipped_manual_page_nos: list[int] = []
        if outdated_only:
            outdated_pages = [
                page
                for page in candidate_pages
                if bool((page.visual_description or "").strip())
                and page.script_plan_version is not None
                and page.script_plan_version < page.plan_version
            ]
            if not outdated_pages:
                raise AppError("script.pages_not_found", status_code=404)
            skipped_manual_page_nos = sorted(
                page.page_no
                for page in outdated_pages
                if page.script_source == PageScriptSource.MANUAL
            )
            writable_outdated_nos = sorted(
                page.page_no
                for page in outdated_pages
                if page.script_source != PageScriptSource.MANUAL
            )
            if not writable_outdated_nos:
                raise AppError(
                    "script.manual_page_protected",
                    status_code=409,
                    params={"skipped_manual_page_nos": skipped_manual_page_nos},
                )
            normalized_page_nos = writable_outdated_nos
            effective_overwrite_passed = True
        else:
            skipped_manual_page_nos = sorted(
                page.page_no
                for page in candidate_pages
                if page.script_source == PageScriptSource.MANUAL
                and bool((page.visual_description or "").strip())
                and (
                    effective_overwrite_passed
                    or page.script_review_status != PageScriptReviewStatus.PASSED
                )
            )

        frozen = self._freeze_common_job_params(
            output_language=output_language,
            ui_locale=ui_locale,
            fallback_resolved_language=self._previous_script_output_language(script.id),
            require_llm=True,
        )
        effective_requirement = (
            user_requirement.strip()
            if user_requirement is not None
            else (script.user_requirement or "")
        )
        job = JobRepository(self.repository.session).create_job(
            kind=JobKind.SCRIPT_WRITING,
            lane=JobLane.LLM,
            project_id=script.project_id,
            target_type=JobTargetType.COMIC_SCRIPT.value,
            target_id=script.id,
            params={
                **frozen,
                "script_id": script.id,
                "section_ids": normalized_section_ids,
                "page_nos": normalized_page_nos,
                "overwrite_passed": effective_overwrite_passed,
                "outdated_only": bool(outdated_only),
                "skipped_manual_page_nos": skipped_manual_page_nos,
                "user_requirement": effective_requirement,
            },
            commit=True,
        )
        return self.get_script(script.id), job

    def submit_review_job(
        self,
        *,
        script_id: int,
        expected_pages: dict[int, tuple[int, int]],
        output_language: AIOutputLanguage | str | None = None,
        ui_locale: str | None = None,
    ) -> tuple[ComicScript, BackgroundJob]:
        """单事务校验并提交已有脚本复审 Job，与规划/写稿共享 comic_script 互斥锁。"""

        script = self.get_script(script_id)
        self._require_no_active_script_job(script.id)
        if script.outline_version_id is None or script.outline_version is None:
            raise AppError("outline.version_not_found", status_code=404)

        if not expected_pages:
            raise AppError("common.validation_error", status_code=422)
        target_pages = self._select_pages_for_review(script_id=script.id, page_nos=list(expected_pages))
        if {page.page_no: (page.id, page.plan_version) for page in target_pages} != expected_pages:
            raise AppError("script.review_pages_changed", status_code=409)
        frozen = self._freeze_common_job_params(
            output_language=output_language,
            ui_locale=ui_locale,
            fallback_resolved_language=self._previous_script_output_language(script.id),
            require_llm=False,
        )
        job = JobRepository(self.repository.session).create_job(
            kind=JobKind.SCRIPT_REVIEW,
            lane=JobLane.LLM,
            project_id=script.project_id,
            target_type=JobTargetType.COMIC_SCRIPT.value,
            target_id=script.id,
            params={
                **frozen,
                "script_id": script.id,
                "page_nos": [page.page_no for page in target_pages],
            },
            commit=True,
        )
        return self.get_script(script.id), job

    # ------------------------------------------------------------------
    # 后台 Handler 使用的短会话规划/落库辅助
    # ------------------------------------------------------------------

    def load_writing_context(
        self,
        script_id: int,
        *,
        llm_config_id: int | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        script = self.get_script(script_id)
        if script.outline_version is None:
            raise AppError("outline.version_not_found", status_code=404)
        all_pages = self.repository.list_script_pages(script.id)
        passed_page_ids = {
            page.id
            for page in all_pages
            if page.visual_description
            and page.script_review_status == PageScriptReviewStatus.PASSED
        }
        return {
            "script_id": script.id,
            "project_id": script.project_id,
            "total_pages": script.total_pages,
            "outline_content": script.outline_version.content,
            "project_characters": [
                self._project_character_to_payload(item)
                for item in self.repository.list_project_characters(script.project_id)
            ],
            "passed_page_ids": passed_page_ids,
            "rules_snapshot": self.rules_snapshot_from_params(params or {}),
            "llm_config": self.load_llm_config_for_job(llm_config_id),
            "jev_config": get_jev_config_snapshot(self.repository.session),
            "output_language": coerce_resolved_output_language(
                (params or {}).get("output_language")
            ),
        }

    def prepare_section_writing_works(
        self,
        script_id: int,
        *,
        section_ids: list[int] | None = None,
        page_nos: list[int] | None = None,
        overwrite_passed: bool = False,
        commit: bool = False,
    ) -> tuple[list[SectionWritingWork], list[dict[str, Any]], set[int]]:
        """在短会话内锁定待写分段并构建不可变并发快照；manual 有内容页只复审绝不重写。"""

        script = self.get_script(script_id)
        sections = self.repository.list_script_sections(script.id, include_pages=True)
        all_pages = self.repository.list_script_pages(script.id)
        passed_page_ids = {
            page.id
            for page in all_pages
            if page.visual_description
            and page.script_review_status == PageScriptReviewStatus.PASSED
        }
        selected_section_set = set(section_ids) if section_ids is not None else None
        selected_page_set = set(page_nos) if page_nos is not None else None

        works: list[SectionWritingWork] = []
        prep_events: list[dict[str, Any]] = []

        for section in sections:
            if selected_section_set is not None and section.id not in selected_section_set:
                continue
            section_pages = sorted(section.pages, key=lambda item: item.page_no)
            if selected_page_set is not None:
                candidate_pages = [
                    p for p in section_pages if p.page_no in selected_page_set
                ]
                if not candidate_pages:
                    continue
                target_page_nos = [
                    p.page_no
                    for p in candidate_pages
                    if overwrite_passed
                    or not (p.visual_description or "").strip()
                    or p.script_review_status != PageScriptReviewStatus.PASSED
                ]
            else:
                if overwrite_passed:
                    target_page_nos = [p.page_no for p in section_pages]
                else:
                    target_page_nos = [
                        p.page_no
                        for p in section_pages
                        if not (p.visual_description or "").strip()
                        or p.script_review_status != PageScriptReviewStatus.PASSED
                    ]

            if not target_page_nos:
                if self.repository.is_section_completed(section.id):
                    completed = self.repository.update_script_section_writing_status(
                        section_id=section.id,
                        status=ScriptSectionWritingStatus.COMPLETED,
                        error_code=None,
                        commit=False,
                    )
                    prep_events.append(
                        {
                            "kind": "section",
                            "section": serialize_script_section(
                                completed, include_pages=False
                            ),
                        }
                    )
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

            writing_section = self.repository.update_script_section_writing_status(
                section_id=section.id,
                status=ScriptSectionWritingStatus.WRITING,
                error_code=None,
                commit=False,
            )
            prep_events.append(
                {
                    "kind": "section",
                    "section": serialize_script_section(
                        writing_section, include_pages=False
                    ),
                }
            )

            target_set = set(target_page_nos)
            existing_pages_by_no: dict[int, dict[str, Any]] = {}
            manual_page_nos: list[int] = []
            manual_bound_scenes: dict[str, dict[str, Any]] = {}

            for page in section_pages:
                has_content = bool((page.visual_description or "").strip())
                if not has_content:
                    continue
                if (
                    page.page_no not in target_set
                    and page.script_review_status == PageScriptReviewStatus.PASSED
                ):
                    existing_pages_by_no[page.page_no] = self._page_to_writer_payload(page)
                elif (
                    page.page_no in target_set
                    and page.script_source == PageScriptSource.MANUAL
                ):
                    manual_page_nos.append(page.page_no)
                    existing_pages_by_no[page.page_no] = self._page_to_writer_payload(page)
                    if page.bound_scene is not None:
                        manual_bound_scenes[page.bound_scene.scene_key] = (
                            self._scene_to_payload(page.bound_scene)
                        )

            manual_page_nos.sort()
            manual_set = set(manual_page_nos)
            writable_page_nos = [pno for pno in target_page_nos if pno not in manual_set]

            writer_visual = self._section_visual_context(section)
            review_visual = deepcopy(writer_visual)
            if manual_bound_scenes:
                scene_map = {s["scene_key"]: s for s in review_visual["scenes"]}
                scene_map.update(manual_bound_scenes)
                review_visual["scenes"] = list(scene_map.values())

            works.append(
                SectionWritingWork(
                    section=self._section_snapshot(writing_section),
                    writer_visual_context=writer_visual,
                    review_visual_context=review_visual,
                    previous_context=self._build_previous_sections_context(
                        script_id=script.id,
                        current_section_no=writing_section.section_no,
                    ),
                    target_page_nos=tuple(target_page_nos),
                    writable_page_nos=tuple(writable_page_nos),
                    manual_page_nos=tuple(manual_page_nos),
                    existing_pages_by_no=existing_pages_by_no,
                )
            )

        if commit:
            self.repository.commit()
        else:
            self.repository.session.flush()
        return works, prep_events, passed_page_ids

    def load_review_execution_plan(
        self,
        script_id: int,
        *,
        page_nos: list[int] | None,
        params: dict[str, Any] | None = None,
        llm_config_id: int | None = None,
    ) -> dict[str, Any]:
        script = self.get_script(script_id)
        if script.outline_version is None:
            raise AppError("outline.version_not_found", status_code=404)
        target_pages = self._select_pages_for_review(
            script_id=script.id, page_nos=page_nos
        )
        pages_by_section_id: dict[int, list[ComicPage]] = {}
        for page in target_pages:
            pages_by_section_id.setdefault(page.section_id, []).append(page)

        works: list[SectionReviewWork] = []
        # 以全剧本实际页序寻找相邻页。相邻页只读，不扩大复审目标或写入范围。
        ordered = sorted(self.repository.list_script_pages(script.id), key=lambda page: page.page_no)
        neighbours = {
            page.id: [self._page_to_writer_payload(other) for other in
                      ordered[max(0, index - 1):index + 2] if other.id != page.id and other.visual_description]
            for index, page in enumerate(ordered) if page.section_id in pages_by_section_id
        }
        for section in self.repository.list_script_sections(script.id, include_pages=True):
            sec_pages = pages_by_section_id.get(section.id)
            if not sec_pages:
                continue
            visual = self._section_visual_context(section)
            scene_map = {scene["scene_key"]: scene for scene in visual["scenes"]}
            for page in sec_pages:
                if page.bound_scene is not None:
                    scene_map[page.bound_scene.scene_key] = self._scene_to_payload(
                        page.bound_scene
                    )
            visual["scenes"] = list(scene_map.values())
            visual["adjacent"] = {p.page_no: neighbours[p.id] for p in sec_pages}
            works.append(
                SectionReviewWork(
                    section=self._section_snapshot(section),
                    visual_context=visual,
                    pages=tuple(
                        self._page_to_writer_payload(p)
                        for p in sorted(sec_pages, key=lambda item: item.page_no)
                    ),
                )
            )

        rules_snapshot = self.rules_snapshot_from_params(params or {})
        return {
            "project_id": script.project_id,
            "outline_content": script.outline_version.content,
            "project_characters": [
                self._project_character_to_payload(item)
                for item in self.repository.list_project_characters(script.project_id)
            ],
            "page_id_by_no": {page.page_no: page.id for page in target_pages},
            "target_page_nos": [page.page_no for page in target_pages],
            "works": works,
            "rules_snapshot": rules_snapshot,
            "llm_config": (
                self.load_llm_config_for_job(llm_config_id)
                if rules_snapshot.enabled
                else None
            ),
            "jev_config": get_jev_config_snapshot(self.repository.session),
            "output_language": coerce_resolved_output_language(
                (params or {}).get("output_language")
            ),
        }

    def persist_generated_page(
        self,
        *,
        script_id: int,
        section_id: int,
        page_payload: dict[str, Any],
        script_review_status: PageScriptReviewStatus = PageScriptReviewStatus.REVIEWING,
        commit: bool = False,
    ) -> dict[str, Any]:
        """将 Writer 生成的单页脚本落库，拒绝覆写已有正文的人工 manual 页。"""

        page_no = int(page_payload["page_no"])
        page = self.repository.get_script_page(script_id=script_id, page_no=page_no)
        if page is None or page.section_id != section_id:
            raise AppError("script.page_not_found", status_code=404)
        if page.script_source == PageScriptSource.MANUAL and bool(
            (page.visual_description or "").strip()
        ):
            raise AppError("script.manual_page_protected", status_code=409)

        section = self.repository.get_script_section(section_id)
        if section is None:
            raise AppError("script.section_not_found", status_code=404)

        scene_ids_by_key = {scene.scene_key: scene.id for scene in section.scenes}
        char_ids_by_key = {
            item.character.character_key: item.id
            for item in section.characters
            if item.character is not None
        }
        scene_key = str(page_payload.get("scene_key", "")).strip()
        if scene_key not in scene_ids_by_key:
            raise ValueError(f"page {page_no} scene_key not found: {scene_key}")
        section_char_ids = [
            char_ids_by_key[key] for key in page_payload.get("character_keys", [])
        ]

        saved = self.repository.save_page_script(
            page_id=page.id,
            scene_id=scene_ids_by_key[scene_key],
            section_character_ids=section_char_ids,
            script_source=PageScriptSource.GENERATED,
            script_review_status=script_review_status,
            script_review_error=None,
            sync_plan_version=True,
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
        updated = self.repository.update_section_pages_review_status(
            section_id=section_id,
            page_nos=page_nos,
            status=PageScriptReviewStatus.REVIEWING,
            error_message=None,
            commit=commit,
        )
        return [serialize_script_page(page) for page in updated]

    def persist_page_review_outcome(
        self,
        *,
        script_id: int | None = None,
        page_id: int | None = None,
        review: dict[str, Any],
        rules_snapshot: ScriptReviewRuleSnapshot | None = None,
        commit: bool = False,
    ) -> dict[str, Any]:
        if page_id is not None:
            page = self.repository.get_page(page_id)
        elif script_id is not None:
            page = self.repository.get_script_page(
                script_id=script_id,
                page_no=int(review["page_no"]),
            )
        else:
            page = None
        if page is None:
            raise ValueError("Reviewed script page was not found.")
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
                try:
                    rule_names = self._rule_name_map_from_snapshot(
                        get_script_review_rule_snapshot(session=self.repository.session)
                    )
                except Exception:  # noqa: BLE001
                    rule_names = self._rule_name_map_from_snapshot(
                        default_script_review_rules()
                    )
            annotations = extract_blocked_review_annotations(
                review, rule_names=rule_names
            )
        return serialize_script_page(updated, review_annotations=annotations)

    def complete_section_after_review(
        self,
        *,
        script_id: int,
        section_id: int,
        commit: bool = False,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        new_status = (
            ScriptSectionWritingStatus.COMPLETED
            if self.repository.is_section_completed(section_id)
            else ScriptSectionWritingStatus.PENDING
        )
        section = self.repository.update_script_section_writing_status(
            section_id=section_id,
            status=new_status,
            error_code=None,
            commit=commit,
        )
        section_pages = [
            page
            for page in self.repository.list_script_pages(script_id)
            if page.section_id == section.id
        ]
        return (
            serialize_script_section(section, include_pages=False),
            [serialize_script_page(page) for page in section_pages],
        )

    def mark_section_failed(
        self,
        *,
        section_id: int,
        error_code: str,
        error_message: str,
        failed_page_nos: list[int] | None = None,
        commit: bool = False,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        section = self.repository.update_script_section_writing_status(
            section_id=section_id,
            status=ScriptSectionWritingStatus.FAILED,
            error_code=error_code,
            commit=False,
        )
        failed_pages: list[ComicPage] = []
        if failed_page_nos:
            loaded = self.repository.get_script_section(section_id)
            if loaded is not None:
                passed_nos = {
                    p.page_no
                    for p in loaded.pages
                    if p.script_review_status == PageScriptReviewStatus.PASSED
                }
                target_nos = [pno for pno in failed_page_nos if pno not in passed_nos]
                if target_nos:
                    failed_pages = self.repository.update_section_pages_review_status(
                        section_id=section_id,
                        page_nos=target_nos,
                        status=PageScriptReviewStatus.FAILED,
                        error_message=error_message,
                        commit=False,
                    )
        if commit:
            self.repository.commit()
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

    def reconcile_in_flight(
        self,
        script_id: int,
        *,
        reset_writing_sections: bool = False,
        commit: bool = False,
    ) -> None:
        if self.repository.get_script(script_id) is None:
            return
        self.repository.reset_script_in_flight_states(
            script_id,
            reset_writing_sections=reset_writing_sections,
            commit=commit,
        )

    # ------------------------------------------------------------------
    # 只读逐规则批注聚合与试审
    # ------------------------------------------------------------------

    def get_page_review_annotations(
        self, pages: list[ComicPage]
    ) -> dict[int, list[ScriptPageReviewAnnotation]]:
        pending_by_key: dict[tuple[int, int], list[int]] = {}
        script_ids: set[int] = set()
        for page in pages:
            if page.script_review_status != PageScriptReviewStatus.FAILED:
                continue
            script_ids.add(page.script_id)
            pending_by_key.setdefault((page.script_id, page.page_no), []).append(page.id)
        if not pending_by_key:
            return {}
        try:
            fallback_names = self._rule_name_map_from_snapshot(
                get_script_review_rule_snapshot(session=self.repository.session)
            )
        except Exception:  # noqa: BLE001
            fallback_names = self._rule_name_map_from_snapshot(
                default_script_review_rules()
            )
        rows = JobRepository(self.repository.session).list_review_progress_events_for_targets(
            target_type=JobTargetType.COMIC_SCRIPT.value,
            target_ids=sorted(script_ids),
            kinds=(JobKind.SCRIPT_WRITING, JobKind.SCRIPT_REVIEW),
        )
        result: dict[int, list[ScriptPageReviewAnnotation]] = {}
        for job, event in rows:
            data = event.data
            if not isinstance(data, dict) or data.get("kind") != "review":
                continue
            raw_page_no = data.get("page_no")
            if not isinstance(raw_page_no, int) or isinstance(raw_page_no, bool):
                continue
            page_ids = pending_by_key.pop((int(job.target_id), raw_page_no), None)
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

    async def trial_review_page(
        self,
        *,
        page_id: int,
        rules_snapshot: ScriptReviewRuleSnapshot,
        output_language: AIOutputLanguage | str | None = None,
        ui_locale: str | None = None,
    ) -> dict[str, Any]:
        """只读规则试审：不修改页面、剧本或审查状态。"""

        started = time.monotonic()
        resolved_language = resolve_app_output_language(
            self.repository,
            requested=output_language,
            ui_locale=ui_locale,
        )
        page = self.repository.get_page(page_id)
        if page is None:
            raise AppError("script.trial.page_not_found", status_code=404)
        section = self.repository.get_script_section(page.section_id)
        if section is None or not (page.visual_description or "").strip():
            raise AppError("script.trial.context_missing", status_code=422)
        script = self.get_script(page.script_id)
        if script.outline_version is None or not script.outline_version.content.strip():
            raise AppError("script.trial.context_missing", status_code=422)

        visual = self._section_visual_context(section)
        if page.bound_scene is not None:
            scene_map = {s["scene_key"]: s for s in visual["scenes"]}
            scene_map[page.bound_scene.scene_key] = self._scene_to_payload(
                page.bound_scene
            )
            visual["scenes"] = list(scene_map.values())
        payload = self._page_to_writer_payload(page)
        skipped = {
            "status": ScriptReviewStageStatus.SKIPPED.value,
            "reason_code": "script.trial.structure_invalid",
        }
        try:
            self._normalize_single_page(
                pages=[payload], section=section, page_no=page.page_no
            )
            self._validate_page_visual_references(pages=[payload], visual_context=visual)
        except ValueError as exc:
            message = translate(
                "script.trial.structure_invalid", resolved_language.value
            )
            return {
                "page_id": page.id,
                "review": {
                    "page_no": page.page_no,
                    "passed": False,
                    "summary": message,
                    "summary_code": "script.trial.structure_invalid",
                    "revision_suggestions": [str(exc)],
                    "violated_rule_ids": [],
                    "review_source": ScriptReviewSource.STRUCTURAL.value,
                },
                "structural": {
                    "status": ScriptReviewStageStatus.FAILED.value,
                    "reason_code": "script.trial.structure_invalid",
                },
                "jev": skipped,
                "llm": dict(skipped),
                "elapsed_ms": round((time.monotonic() - started) * 1000),
            }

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
            output_language=resolved_language,
        )
        project_characters = [
            self._project_character_to_payload(item)
            for item in self.repository.list_project_characters(script.project_id)
        ]
        result = await supervisor.review_section_pages(
            outline=script.outline_version.content,
            current_section=self._section_snapshot(section).to_agent_payload(
                visual["page_plan"]
            ),
            section_scenes=visual["scenes"],
            section_characters=visual["characters"],
            outline_characters=project_characters,
            pages=[payload],
        )
        return {
            "page_id": page.id,
            "review": result["reviews"][0],
            "structural": {"status": ScriptReviewStageStatus.COMPLETED.value},
            **supervisor.diagnostics[page.page_no],
            "elapsed_ms": round((time.monotonic() - started) * 1000),
        }

    # ------------------------------------------------------------------
    # 并发 worker（纯内存快照执行，绝不触碰数据库会话）
    # ------------------------------------------------------------------

    @classmethod
    async def run_section_writing_worker(
        cls,
        *,
        worker_no: int,
        work: SectionWritingWork,
        event_queue: asyncio.Queue[dict[str, Any]],
        cancel_token: asyncio.Event | None,
        outline: str,
        total_pages: int,
        project_characters: list[dict[str, Any]],
        user_requirement: str,
        writer_agent: PageScriptWriterAgent,
        supervisor_agent: ScriptSupervisorAgent,
        slots: ScriptConcurrency,
    ) -> None:
        try:
            await cls._run_section_writing_work(
                worker_no=worker_no,
                work=work,
                event_queue=event_queue,
                cancel_token=cancel_token,
                outline=outline,
                total_pages=total_pages,
                project_characters=project_characters,
                user_requirement=user_requirement,
                writer_agent=writer_agent,
                supervisor_agent=supervisor_agent,
                slots=slots,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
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
    async def _run_section_writing_work(
        cls,
        *,
        worker_no: int,
        work: SectionWritingWork,
        event_queue: asyncio.Queue[dict[str, Any]],
        cancel_token: asyncio.Event | None,
        outline: str,
        total_pages: int,
        project_characters: list[dict[str, Any]],
        user_requirement: str,
        writer_agent: PageScriptWriterAgent,
        supervisor_agent: ScriptSupervisorAgent,
        slots: ScriptConcurrency,
    ) -> None:
        section = work.section
        section_pages_by_no: dict[int, dict[str, Any]] = deepcopy(
            work.existing_pages_by_no
        )
        target_page_nos = list(work.target_page_nos)
        writable_page_nos = list(work.writable_page_nos)
        manual_page_nos = set(work.manual_page_nos)
        reviews_by_no: dict[int, dict[str, Any]] = {}
        passed_reviews: dict[str, dict[str, Any]] = {}
        cached_manual_reviews: dict[str, dict[str, Any]] = {}

        async def generate_pages(
            page_nos: list[int], *, is_revision: bool, feedback: dict[int, str]
        ) -> bool:
            async with slots.generation:
                if not is_revision:
                    await cls._put_event(
                        event_queue,
                        "phase",
                        {
                            "code": "script.section.worker_started",
                            "worker_no": worker_no,
                            "section_no": section.section_no,
                        },
                    )
                    await cls._put_event(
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
                    cancelled, page_payload, page_events = (
                        await cls._generate_page_payload(
                            writer_agent=writer_agent,
                            cancel_token=cancel_token,
                            outline=outline,
                            total_pages=total_pages,
                            section=section,
                            page_no=page_no,
                            visual_context=work.writer_visual_context,
                            project_characters=project_characters,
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
                    )
                    for event_name, payload in page_events:
                        await cls._put_event(event_queue, event_name, payload)
                    if cancelled:
                        await event_queue.put({"type": "suspended"})
                        return False
                    if page_payload is None:
                        raise SectionGenerationError(
                            f"Page {page_no} generation failed.", page_nos=[page_no]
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
            await cls._put_event(
                event_queue,
                "phase",
                {"code": "script.section.saved", "section_no": section.section_no},
            )
            await event_queue.put(
                {"type": "section_pages", "section": section, "reviews": []}
            )
        else:
            await cls._put_event(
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
                current_section=section.to_agent_payload(review_visual["page_plan"]),
                section_scenes=review_visual["scenes"],
                section_characters=review_visual["characters"],
                outline_characters=project_characters,
            )
            fingerprints = {
                pno: supervisor_agent.review_input_fingerprint(
                    page=section_pages_by_no[pno], **context
                )
                for pno in target_page_nos
            }
            pending_pages: list[dict[str, Any]] = []
            structural_failures: list[dict[str, Any]] = []
            for pno in target_page_nos:
                fp = fingerprints[pno]
                cached_pass = passed_reviews.get(fp)
                if cached_pass is not None:
                    if reviews_by_no.get(pno) != cached_pass:
                        reviews_by_no[pno] = cached_pass
                        await event_queue.put(
                            {"type": "page_review", "section": section, "review": cached_pass}
                        )
                    continue
                if pno in manual_page_nos and fp in cached_manual_reviews:
                    reviews_by_no[pno] = cached_manual_reviews[fp]
                    continue

                page_payload = section_pages_by_no[pno]
                if pno in manual_page_nos:
                    try:
                        cls._normalize_single_page(
                            pages=[page_payload], section=section, page_no=pno
                        )
                        cls._validate_page_visual_references(
                            pages=[page_payload], visual_context=review_visual
                        )
                    except ValueError as exc:
                        structural_review = {
                            "page_no": pno,
                            "passed": False,
                            "summary": str(exc),
                            "revision_suggestions": [str(exc)],
                            "review_source": ScriptReviewSource.STRUCTURAL.value,
                            "summary_code": "script.trial.structure_invalid",
                        }
                        structural_failures.append(structural_review)
                        reviews_by_no[pno] = structural_review
                        cached_manual_reviews[fp] = structural_review
                        continue
                pending_pages.append(page_payload)

            async def on_page_review(review: dict[str, Any]) -> None:
                pno = int(review["page_no"])
                reviews_by_no[pno] = review
                fp = fingerprints[pno]
                if review["passed"]:
                    passed_reviews[fp] = review
                elif pno in manual_page_nos:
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
                            "page_nos": [p["page_no"] for p in pending_pages],
                        }
                    )
                    await cls._put_event(
                        event_queue,
                        "phase",
                        {
                            "code": "script.section.review_started",
                            "section_no": section.section_no,
                            "attempt": review_round,
                            "page_nos": [p["page_no"] for p in pending_pages],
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

            reviews = [reviews_by_no[pno] for pno in sorted(target_page_nos)]
            if cls._section_review_passed({"reviews": reviews}):
                await event_queue.put(
                    {
                        "type": "section_review_passed",
                        "section": section,
                        "reviews": reviews,
                    }
                )
                await cls._put_event(
                    event_queue,
                    "phase",
                    {"code": "script.section.review_passed", "section_no": section.section_no},
                )
                await cls._put_event(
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
            revision_page_nos = [
                pno for pno in failed_page_nos if pno not in manual_page_nos
            ]
            if not revision_page_nos or review_round >= 3:
                raise SectionGenerationError(
                    f"Section {section.section_no} review failed: {cls._review_feedback(reviews)}",
                    page_nos=failed_page_nos or target_page_nos,
                )
            await cls._put_event(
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

    @classmethod
    async def run_section_review_worker(
        cls,
        *,
        work: SectionReviewWork,
        event_queue: asyncio.Queue[dict[str, Any]],
        cancel_token: asyncio.Event | None,
        outline: str,
        project_characters: list[dict[str, Any]],
        supervisor_agent: ScriptSupervisorAgent,
        slots: ScriptConcurrency,
    ) -> None:
        section = work.section
        visual = work.visual_context
        pages = list(work.pages)

        async def emit(review: dict[str, Any]) -> None:
            await event_queue.put(
                {"type": "page_review", "section": section, "review": review}
            )

        try:
            async with slots.review:
                if cancel_token is not None and cancel_token.is_set():
                    await event_queue.put({"type": "suspended"})
                    return
                await cls._put_event(
                    event_queue,
                    "phase",
                    {
                        "code": "script.section.review_started",
                        "section_no": section.section_no,
                        "page_nos": [p["page_no"] for p in pages],
                        "attempt": 1,
                    },
                )
                valid_pages: list[dict[str, Any]] = []
                for page in pages:
                    try:
                        cls._normalize_single_page(
                            pages=[page], section=section, page_no=int(page["page_no"])
                        )
                        cls._validate_page_visual_references(
                            pages=[page], visual_context=visual
                        )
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
                            current_section={**section.to_agent_payload(visual["page_plan"]),
                                             "adjacent": visual["adjacent"]},
                            section_scenes=visual["scenes"],
                            section_characters=visual["characters"],
                            outline_characters=project_characters,
                        ),
                    )
                    if cancelled:
                        await event_queue.put({"type": "suspended"})
                        return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            await event_queue.put(
                {"type": "worker_error", "section": section, "error": exc}
            )
        finally:
            await event_queue.put({"type": "worker_done"})

    # ------------------------------------------------------------------
    # 内部快照构造与校验辅助
    # ------------------------------------------------------------------

    def _require_no_active_script_job(self, script_id: int) -> None:
        active_job = JobRepository(self.repository.session).get_active_job(
            JobTargetType.COMIC_SCRIPT.value, script_id
        )
        if active_job is not None:
            raise AppError(
                "script.edit_running",
                status_code=409,
                params=active_job_error_params(active_job),
            )

    def _freeze_common_job_params(
        self,
        *,
        output_language: AIOutputLanguage | str | None,
        ui_locale: str | None,
        fallback_resolved_language: ResolvedOutputLanguage | None = None,
        require_llm: bool = True,
    ) -> dict[str, Any]:
        settings = self.repository.get_app_settings()
        rules_snapshot = get_script_review_rule_snapshot(session=self.repository.session)
        needs_llm = require_llm or bool(rules_snapshot.enabled)
        active_llm = self.repository.get_active_llm_config()
        if needs_llm:
            get_active_chat_config_snapshot(self.repository, thinking_enabled=False)
        resolved_language = (
            resolve_app_output_language(
                self.repository,
                requested=output_language,
                ui_locale=ui_locale,
            )
            if output_language is not None or fallback_resolved_language is None
            else fallback_resolved_language
        )
        return {
            "llm_config_id": (
                active_llm.id if (needs_llm and active_llm is not None) else None
            ),
            "section_max_concurrency": max(
                1, min(20, int(settings.script_section_max_concurrency or 10))
            ),
            "rules": [rule.model_dump(mode="json") for rule in rules_snapshot.rules],
            "output_language": resolved_language.value,
        }

    def _previous_script_output_language(
        self, script_id: int
    ) -> ResolvedOutputLanguage | None:
        jobs = JobRepository(self.repository.session).list_jobs(
            target_type=JobTargetType.COMIC_SCRIPT.value,
            target_id=script_id,
            limit=5,
        )
        for job in jobs:
            raw = (job.params or {}).get("output_language")
            if raw:
                return coerce_resolved_output_language(raw)
        return None

    @staticmethod
    def rules_snapshot_from_params(params: dict[str, Any]) -> ScriptReviewRuleSnapshot:
        raw_rules = params.get("rules")
        if isinstance(raw_rules, list):
            return ScriptReviewRuleSnapshot.from_rules(raw_rules)
        return default_script_review_rules()

    def load_llm_config_for_job(self, llm_config_id: int | None) -> LLMConfigInput:
        if llm_config_id is not None:
            config = self.repository.get_llm_config(int(llm_config_id))
            if config is not None:
                return build_llm_config_input(config, thinking_enabled=False)
        return get_active_chat_config_snapshot(
            self.repository, thinking_enabled=False, read_only=True
        )

    def _resolve_llm_config(
        self, *, thinking_enabled: bool | None = None, read_only: bool = True
    ) -> LLMConfigInput:
        if hasattr(self.repository, "get_active_llm_config"):
            return get_active_chat_config_snapshot(
                self.repository, thinking_enabled=thinking_enabled, read_only=read_only
            )
        return default_llm_config_input(thinking_enabled=thinking_enabled)

    def _select_pages_for_review(
        self, *, script_id: int, page_nos: list[int] | None
    ) -> list[ComicPage]:
        all_pages = [
            page
            for page in self.repository.list_script_pages(script_id)
            if (page.visual_description or "").strip()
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
            if {page.page_no for page in target_pages} != requested:
                raise AppError("script.pages_not_found", status_code=404)
        target_pages.sort(key=lambda page: page.page_no)
        if not target_pages:
            raise AppError("script.pages_review_not_needed", status_code=409)
        return target_pages

    def _section_visual_context(self, section: ScriptSection) -> dict[str, Any]:
        scenes = [
            self._scene_to_payload(scene)
            for scene in sorted(section.scenes, key=lambda item: (item.scene_key, item.id))
        ]
        characters = [
            self._section_character_to_payload(item)
            for item in sorted(
                section.characters,
                key=lambda item: (
                    item.character.character_key if item.character is not None else "",
                    item.id,
                ),
            )
        ]
        page_plan = [
            {
                "page_no": page.page_no,
                "scene_key": (
                    page.planned_scene.scene_key if page.planned_scene is not None else ""
                ),
                "beat": page.plan_beat or "",
            }
            for page in sorted(section.pages, key=lambda item: item.page_no)
        ]
        if not scenes:
            raise ValueError(f"section {section.section_no} has no bound scenes")
        return {
            "scenes": scenes,
            "characters": characters,
            "page_plan": page_plan,
        }

    def _build_previous_sections_context(
        self, *, script_id: int, current_section_no: int
    ) -> dict[str, Any]:
        ordered = sorted(self.repository.list_script_sections(script_id, include_pages=True),
                         key=lambda item: item.section_no)
        sections = [sec for sec in ordered if sec.section_no < current_section_no]
        next_section = next((sec for sec in ordered if sec.section_no > current_section_no), None)
        opening = min(next_section.pages, key=lambda item: item.page_no, default=None) if next_section else None
        summaries: list[dict[str, Any]] = []
        for sec in sections:
            sec_pages = sorted(sec.pages, key=lambda item: item.page_no)
            generated_nos = [p.page_no for p in sec_pages if p.visual_description]
            excerpt_raw = " ".join(
                " ".join(
                    val
                    for val in (
                        p.visual_description,
                        p.composition,
                        p.temporary_state,
                        p.dialogue,
                    )
                    if val
                )
                for p in sec_pages
            )
            normalized = " ".join(excerpt_raw.split())
            summaries.append(
                {
                    "section_no": sec.section_no,
                    "page_start": sec.page_start,
                    "page_end": sec.page_end,
                    "title": sec.title,
                    "description": sec.description,
                    "generated_pages": (
                        f"{min(generated_nos)}-{max(generated_nos)}"
                        if generated_nos
                        else "无"
                    ),
                    "script_summary": (
                        normalized[:300].rstrip() + "..."
                        if len(normalized) > 300
                        else normalized
                    ),
                }
            )

        recent_full: list[dict[str, Any]] = []
        for sec in sections[-2:]:
            sec_pages = sorted(sec.pages, key=lambda item: item.page_no)
            recent_full.append(
                {
                    "section_no": sec.section_no,
                    "page_start": sec.page_start,
                    "page_end": sec.page_end,
                    "title": sec.title,
                    "pages": [
                        {
                            "page_no": p.page_no,
                            "visual_description": p.visual_description or "",
                            "composition": p.composition or "",
                            "temporary_state": p.temporary_state or "",
                            "dialogue": p.dialogue or "",
                        }
                        for p in sec_pages
                        if p.visual_description
                    ],
                }
            )

        return {
            "next_section": {
                "section_no": next_section.section_no,
                "title": next_section.title,
                "opening_beat": opening.plan_beat if opening else None,
                "opening_visual": opening.visual_description if opening else None,
            } if next_section else None,
            "completed_section_summaries": summaries,
            "recent_full_sections": recent_full,
            "known_scenes": [
                self._scene_to_payload(scene)
                for scene in self.repository.list_script_scenes(script_id)
            ],
        }

    @staticmethod
    def _section_snapshot(section: ScriptSection) -> SectionSnapshot:
        return SectionSnapshot(
            id=section.id,
            script_id=section.script_id,
            section_no=section.section_no,
            page_start=section.page_start,
            page_end=section.page_end,
            title=section.title,
            description=section.description,
            writing_status=section.writing_status.value,
        )

    @staticmethod
    def _scene_to_payload(scene: ProjectScene) -> dict[str, Any]:
        return {
            "id": scene.id,
            "scene_key": scene.scene_key,
            "name": scene.name,
            "location_type": scene.location_type,
            "environment_details": scene.environment_details,
            "color_palette": scene.color_palette,
        }

    @classmethod
    def _section_character_to_payload(
        cls, item: ScriptSectionCharacter
    ) -> dict[str, Any]:
        baseline = item.character
        return {
            "id": item.id,
            "section_id": item.section_id,
            "character_id": item.character_id,
            "character_key": baseline.character_key if baseline is not None else "",
            "name": baseline.name if baseline is not None else "",
            "section_role": item.section_role,
            "current_hairstyle": item.current_hairstyle,
            "current_clothing": item.current_clothing,
            "current_accessories": item.current_accessories,
            "temporary_changes": item.temporary_changes,
            "outline_character": (
                cls._project_character_to_payload(baseline)
                if baseline is not None
                else None
            ),
        }

    @staticmethod
    def _project_character_to_payload(character: ProjectCharacter) -> dict[str, Any]:
        return {
            "id": character.id,
            "character_key": character.character_key,
            "name": character.name,
            "role": character.role,
            "background": character.background,
            "appearance": character.appearance,
            "default_hairstyle": character.default_hairstyle,
            "default_clothing": character.default_clothing,
            "default_accessories": character.default_accessories,
            "default_color_palette": character.default_color_palette,
        }

    @staticmethod
    def _page_to_writer_payload(page: ComicPage) -> dict[str, Any]:
        return {
            "scene_conditions": page_scene_conditions(page),
            "section_no": page.section.section_no if page.section is not None else None,
            "page_no": page.page_no,
            "scene_key": page.bound_scene.scene_key if page.bound_scene is not None else "",
            "character_keys": [
                item.character.character_key
                for item in sorted(
                    page.visual_characters,
                    key=lambda val: (
                        val.character.character_key if val.character is not None else "",
                        val.id,
                    ),
                )
                if item.character is not None
            ],
            "visual_description": page.visual_description or "",
            "composition": page.composition or "",
            "temporary_state": page.temporary_state or "",
            "dialogue": page.dialogue or "无",
            "is_revision": False,
            "revision_note": "",
        }

    @staticmethod
    async def _put_event(
        event_queue: asyncio.Queue[dict[str, Any]], event_name: str, payload: dict[str, Any]
    ) -> None:
        await event_queue.put({"type": "event", "event": event_name, "payload": payload})

    @staticmethod
    def _recent_section_pages_for_writer(
        *,
        pages_by_no: dict[int, dict[str, Any]],
        target_page_no: int,
        include_target: bool,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        nos = [
            pno
            for pno in sorted(pages_by_no)
            if pno < target_page_no or (include_target and pno == target_page_no)
        ]
        return [pages_by_no[pno] for pno in nos[-limit:]]

    @classmethod
    async def _generate_page_payload(
        cls,
        *,
        writer_agent: PageScriptWriterAgent,
        cancel_token: asyncio.Event | None,
        outline: str,
        total_pages: int,
        section: SectionSnapshot,
        page_no: int,
        visual_context: dict[str, Any],
        project_characters: list[dict[str, Any]],
        previous_context: dict[str, Any],
        user_requirement: str,
        current_pages: list[dict[str, Any]],
        is_revision: bool,
        feedback: str,
    ) -> tuple[bool, dict[str, Any] | None, list[tuple[str, dict[str, Any]]]]:
        events: list[tuple[str, dict[str, Any]]] = []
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
                    current_section=section.to_agent_payload(visual_context["page_plan"]),
                    target_page_no=page_no,
                    section_scenes=visual_context["scenes"],
                    section_characters=visual_context["characters"],
                    previous_context=previous_context,
                    outline_characters=project_characters,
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
                    pages=raw_pages, section=section, page_no=page_no
                )[0]
                cls._validate_page_visual_references(
                    pages=[normalized_page], visual_context=visual_context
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
                    raise ValueError(
                        f"Page {page_no} validation failed after 3 attempts: {page_feedback}"
                    ) from exc
        return False, None, events

    @staticmethod
    async def _review_section_with_callback(
        *,
        supervisor_agent: ScriptSupervisorAgent,
        pages: list[dict[str, Any]],
        on_page_review: Callable[[dict[str, Any]], Awaitable[None]],
        **context: Any,
    ) -> dict[str, Any]:
        expected = {int(page["page_no"]) for page in pages}
        emitted: set[int] = set()

        async def emit(review: dict[str, Any]) -> None:
            page_no = int(review["page_no"])
            if page_no not in expected or page_no in emitted:
                raise AppError("script.review.response_invalid", status_code=502)
            emitted.add(page_no)
            await on_page_review(review)

        result = await supervisor_agent.review_section_pages(
            pages=pages, on_page_review=emit, **context
        )
        reviews = result.get("reviews", [])
        numbers = [int(review["page_no"]) for review in reviews]
        if len(numbers) != len(expected) or set(numbers) != expected:
            raise AppError("script.review.response_invalid", status_code=502)
        for review in reviews:
            if int(review["page_no"]) not in emitted:
                await emit(review)
        return result

    @staticmethod
    def _validate_page_visual_references(
        *, pages: list[dict[str, Any]], visual_context: dict[str, Any]
    ) -> None:
        scene_keys = {
            str(s.get("scene_key", "")).strip()
            for s in visual_context.get("scenes", [])
            if isinstance(s, dict)
        }
        char_keys = {
            str(c.get("character_key", "")).strip()
            for c in visual_context.get("characters", [])
            if isinstance(c, dict)
        }
        for page in pages:
            page_no = page.get("page_no")
            scene_key = str(page.get("scene_key", "")).strip()
            if scene_key not in scene_keys:
                allowed = ", ".join(sorted(scene_keys)) or "none"
                raise ValueError(
                    f"Page {page_no} scene_key={scene_key!r} is not in section scenes ({allowed})."
                )
            if page.get("scene_conditions") is None:
                raise ValueError(f"Page {page_no} must provide scene_conditions.")
            for ckey in page.get("character_keys", []):
                if ckey not in char_keys:
                    allowed = ", ".join(sorted(char_keys)) or "none"
                    raise ValueError(
                        f"Page {page_no} character_key={ckey!r} is not in section characters ({allowed})."
                    )

    @classmethod
    def _normalize_single_page(
        cls,
        *,
        pages: list[Any],
        section: ScriptSection | SectionSnapshot,
        page_no: int,
    ) -> list[dict[str, Any]]:
        if not isinstance(pages, list) or not pages:
            raise ValueError("section pages cannot be empty")
        required = (
            "scene_key",
            "visual_description",
            "composition",
            "dialogue",
        )
        normalized: list[dict[str, Any]] = []
        seen: set[int] = set()
        for raw_page in pages:
            if not isinstance(raw_page, dict):
                raise ValueError("page item must be an object")
            s_no = int(raw_page.get("section_no", 0))
            p_no = int(raw_page.get("page_no", 0))
            if s_no != section.section_no:
                raise ValueError(
                    f"page {p_no} section_no must be {section.section_no}, got {s_no}"
                )
            if p_no != page_no or p_no in seen:
                raise ValueError(f"expected single page {page_no}, got {p_no}")
            char_keys = raw_page.get("character_keys", [])
            if not isinstance(char_keys, list):
                raise ValueError(f"page {p_no} character_keys must be a list")
            for field_name in required:
                if not str(raw_page.get(field_name, "")).strip():
                    raise ValueError(f"page {p_no} missing required field: {field_name}")
            seen.add(p_no)
            normalized.append(
                {
                    "section_no": s_no,
                    "page_no": p_no,
                    "scene_key": str(raw_page["scene_key"]).strip(),
                    "character_keys": [
                        str(k).strip() for k in char_keys if str(k).strip()
                    ],
                    "visual_description": str(raw_page["visual_description"]).strip(),
                    "composition": str(raw_page["composition"]).strip(),
                    "temporary_state": str(raw_page.get("temporary_state", "") or "").strip(),
                    "dialogue": str(raw_page["dialogue"]).strip() or "无",
                    "is_revision": bool(raw_page.get("is_revision", False)),
                    "revision_note": str(raw_page.get("revision_note", "")).strip(),
                    "scene_conditions": (
                        SceneConditions.model_validate(
                            raw_page["scene_conditions"]
                        ).model_dump()
                        if raw_page.get("scene_conditions") is not None
                        else None
                    ),
                }
            )
        if seen != {page_no}:
            raise ValueError(f"expected page {page_no}, got {sorted(seen)}")
        return normalized

    @staticmethod
    def _normalize_manual_page_payload(
        *,
        visual_description: str,
        composition: str,
        temporary_state: str = "",
        dialogue: str,
    ) -> dict[str, str]:
        payload = {
            "visual_description": visual_description.strip(),
            "composition": composition.strip(),
            "temporary_state": (temporary_state or "").strip(),
            "dialogue": dialogue.strip() or "无",
        }
        for field_name in ("visual_description", "composition"):
            if not payload[field_name]:
                raise AppError(
                    "common.validation_error",
                    status_code=422,
                    debug_message=f"Page field cannot be empty: {field_name}",
                )
        return payload

    @staticmethod
    def _page_payload_for_save(page_payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "visual_description": str(page_payload.get("visual_description", "")).strip(),
            "composition": str(page_payload.get("composition", "")).strip(),
            "temporary_state": str(page_payload.get("temporary_state", "") or "").strip(),
            "dialogue": str(page_payload.get("dialogue", "")).strip() or "无",
            "scene_conditions": page_payload.get("scene_conditions"),
        }

    @staticmethod
    def _section_review_passed(review_result: dict[str, Any]) -> bool:
        reviews = [
            item
            for item in review_result.get("reviews", [])
            if isinstance(item, dict)
        ]
        return bool(reviews) and all(bool(item.get("passed")) for item in reviews)

    @staticmethod
    def _review_feedback(reviews: list[dict[str, Any]]) -> str:
        lines: list[str] = []
        for review in reviews:
            if review.get("passed"):
                continue
            suggestions = review.get("revision_suggestions", [])
            if not isinstance(suggestions, list):
                suggestions = [str(suggestions)]
            lines.append(
                f"第 {review.get('page_no', '-')} 页：{review.get('summary', '')}；"
                f"修改意见：{'；'.join(str(x) for x in suggestions if str(x).strip())}"
            )
        return "\n".join(lines) or "监督未通过，请按逐页意见修订。"

    @staticmethod
    def _review_feedback_by_page_no(reviews: list[dict[str, Any]]) -> dict[int, str]:
        result: dict[int, str] = {}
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
            result[page_no] = (
                f"{revision_rule}\n第 {page_no} 页：{review.get('summary', '')}；"
                f"修改意见：{'；'.join(str(x) for x in suggestions if str(x).strip())}"
            )
        return result

    @staticmethod
    def _revision_page_nos_from_reviews(reviews: list[dict[str, Any]]) -> list[int]:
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
    def _rule_name_map_from_snapshot(
        snapshot: ScriptReviewRuleSnapshot | None,
    ) -> dict[str, str]:
        if snapshot is None:
            return {}
        return {rule.id: rule.name for rule in snapshot.rules}

    @staticmethod
    def _rule_name_map_from_job_params(params: Any) -> dict[str, str]:
        if not isinstance(params, dict):
            return {}
        raw_rules = params.get("rules")
        if not isinstance(raw_rules, list):
            return {}
        names: dict[str, str] = {}
        for item in raw_rules:
            if isinstance(item, dict) and item.get("id") and item.get("name"):
                names[str(item["id"])] = str(item["name"])
        return names
