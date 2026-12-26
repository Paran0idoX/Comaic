"""剧本容器与 Step 1 分段规划服务：负责剧本 CRUD、AI 分段规划、人工编辑与确认。"""

from __future__ import annotations

from copy import deepcopy
import re
from typing import Any
from uuid import uuid4

from backend.agents.script_planning_agent import ScriptPlanningAgent
from backend.i18n.errors import AppError
from backend.jobs.models import BackgroundJob
from backend.jobs.repository import JobRepository, active_job_error_params
from backend.llm_clients.factory import (
    LLMConfigInput,
    build_llm_config_input,
    get_active_chat_config_snapshot,
)
from backend.models.comic import (
    ComicPage,
    ComicScript,
    OutlineVersion,
    ProjectScene,
    ScriptSection,
    ScriptSectionCharacter,
)
from backend.models.enums import (
    AIOutputLanguage,
    ApprovalStatus,
    ComicPageStatus,
    EntitySource,
    JobKind,
    JobLane,
    JobTargetType,
    ResolvedOutputLanguage,
    ScriptPlanStatus,
    ScriptSectionWritingStatus,
)
from backend.models.time import utc_now
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.repositories.visual_settings_repository import VisualSettingsRepository
from backend.utils.output_language import (
    coerce_resolved_output_language,
    resolve_app_output_language,
)


_KEY_CLEAN_RE = re.compile(r"[^a-z0-9_]+")

SECTION_CHARACTER_FIELDS = (
    "section_role",
    "current_hairstyle",
    "current_clothing",
    "current_accessories",
    "temporary_changes",
)


class ScriptPlanService:
    """管理 ComicScript 与 Step 1 分段规划生命周期（关系表为唯一真值源）。"""

    def __init__(self, repository: ComicRepository):
        self.repository = repository

    # ------------------------------------------------------------------
    # 剧本容器（ComicScript）CRUD
    # ------------------------------------------------------------------

    def create_script(
        self,
        *,
        project_id: int,
        total_pages: int,
        outline_version_id: int | None = None,
        title: str = "",
        user_requirement: str | None = None,
    ) -> ComicScript:
        if total_pages <= 0:
            raise AppError("common.validation_error", status_code=422)
        outline_version = self._resolve_confirmed_outline_version(
            project_id=project_id,
            outline_version_id=outline_version_id,
        )
        resolved_title = title.strip() or f"Script v{outline_version.version_no} ({total_pages}p)"
        return self.repository.create_script(
            project_id=project_id,
            outline_version_id=outline_version.id,
            title=resolved_title,
            total_pages=total_pages,
            user_requirement=(user_requirement or "").strip() or None,
        )

    def get_script(self, script_id: int) -> ComicScript:
        script = self.repository.get_script(script_id)
        if script is None:
            raise AppError("script.not_found", status_code=404)
        return script

    def list_scripts(
        self,
        *,
        project_id: int,
        outline_version_id: int | None = None,
    ) -> list[ComicScript]:
        if self.repository.get_project(project_id) is None:
            raise AppError("project.not_found", status_code=404)
        return self.repository.list_scripts(
            project_id=project_id,
            outline_version_id=outline_version_id,
        )

    def update_script(
        self,
        *,
        script_id: int,
        title: str | None = None,
        total_pages: int | None = None,
        user_requirement: str | None = None,
        has_user_requirement: bool = False,
    ) -> ComicScript:
        script = self.get_script(script_id)
        self._require_no_active_script_job(script.id)
        if total_pages is not None and total_pages != script.total_pages:
            # 已有规划时改总页数需通过保存规划同步调整页码覆盖，避免留下断裂规划。
            if self.repository.list_script_sections(script.id, include_pages=False):
                raise AppError("script.total_pages_change_via_plan", status_code=409)
        return self.repository.update_script(
            script.id,
            title=title.strip() if title is not None else None,
            total_pages=total_pages,
            user_requirement=(
                (user_requirement or "").strip() or None
                if has_user_requirement
                else None
            )
            if has_user_requirement
            else self.repository.get_script(script.id).user_requirement,  # type: ignore[union-attr]
        )

    def delete_script(self, *, script_id: int) -> None:
        script = self.get_script(script_id)
        self._require_no_active_script_job(script.id)
        self.repository.delete_script(script.id)

    # ------------------------------------------------------------------
    # Step 1：AI 生成分段规划（后台 Job）
    # ------------------------------------------------------------------

    def submit_planning_job(
        self,
        *,
        script_id: int,
        user_requirement: str | None = None,
        output_language: AIOutputLanguage | str | None = None,
        ui_locale: str | None = None,
    ) -> tuple[ComicScript, BackgroundJob]:
        """单事务校验并提交 script_planning 后台 Job，与写稿/复审共享 comic_script 互斥锁。"""

        script = self.get_script(script_id)
        self._require_no_active_script_job(script.id)
        outline_version = self._require_script_outline(script)
        if outline_version.confirmed_at is None:
            raise AppError("outline.not_confirmed", status_code=409)

        get_active_chat_config_snapshot(self.repository, thinking_enabled=False)
        active_llm = self.repository.get_active_llm_config()
        resolved_language = resolve_app_output_language(
            self.repository,
            requested=output_language,
            ui_locale=ui_locale,
        )
        effective_requirement = (
            user_requirement.strip()
            if user_requirement is not None
            else (script.user_requirement or "")
        )
        if user_requirement is not None:
            self.repository.update_script(
                script.id,
                user_requirement=effective_requirement or None,
                commit=False,
            )

        job = JobRepository(self.repository.session).create_job(
            kind=JobKind.SCRIPT_PLANNING,
            lane=JobLane.LLM,
            project_id=script.project_id,
            target_type=JobTargetType.COMIC_SCRIPT.value,
            target_id=script.id,
            params={
                "script_id": script.id,
                "outline_version_id": outline_version.id,
                "user_requirement": effective_requirement,
                "llm_config_id": active_llm.id if active_llm is not None else None,
                "output_language": resolved_language.value,
            },
            commit=False,
        )
        self.repository.commit()
        refreshed = self.get_script(script.id)
        self.repository.session.refresh(job)
        return refreshed, job

    def load_planning_context(
        self,
        script_id: int,
        *,
        llm_config_id: int | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """在短会话内冻结规划所需的大纲、项目角色基准、已有固定场景目录与模型配置。"""

        script = self.get_script(script_id)
        outline = self._require_script_outline(script)
        characters = [
            self._project_character_to_agent_payload(item)
            for item in self.repository.list_project_characters(script.project_id)
        ]
        visual_repo = VisualSettingsRepository(self.repository.session)
        scene_catalog = [
            {
                "key": scene.scene_key,
                "name": scene.name,
                "location_type": scene.location_type,
                "description": "\n".join(
                    part
                    for part in (
                        scene.location_type,
                        scene.environment_details,
                        scene.color_palette,
                    )
                    if part
                ),
            }
            for scene in visual_repo.list_scenes(project_id=script.project_id)
        ]
        llm_config = self._load_llm_config(llm_config_id)
        resolved_language = coerce_resolved_output_language(
            (params or {}).get("output_language")
        )
        return {
            "script_id": script.id,
            "project_id": script.project_id,
            "total_pages": script.total_pages,
            "outline_content": outline.content,
            "project_characters": characters,
            "scene_catalog": scene_catalog,
            "llm_config": llm_config,
            "output_language": resolved_language,
        }

    @classmethod
    def normalize_and_validate_ai_plan(
        cls,
        *,
        raw_sections: list[dict[str, Any]],
        total_pages: int,
        project_characters: list[dict[str, Any]],
        scene_catalog: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """纯内存校验 AI 规划：页码连续覆盖、场景目录身份一致、角色必须来自项目角色基准。"""

        normalized = cls._normalize_section_plan(
            sections=raw_sections,
            total_pages=total_pages,
        )
        cls._validate_neutral_scenes_and_page_plan(
            normalized,
            scene_catalog=scene_catalog,
        )
        valid_character_keys = {
            str(item["character_key"]).strip() for item in project_characters
        }
        for section in normalized:
            seen_char_keys: set[str] = set()
            for character in section["characters"]:
                key = character["character_key"]
                if key in seen_char_keys:
                    raise ValueError(
                        f"duplicate character_key in section {section['section_no']}: {key}"
                    )
                seen_char_keys.add(key)
                if valid_character_keys and key not in valid_character_keys:
                    allowed = ", ".join(sorted(valid_character_keys))
                    raise ValueError(
                        f"section {section['section_no']} references unknown character_key {key!r}; "
                        f"must use existing project character_key: {allowed}"
                    )
        return normalized

    def persist_ai_section_plan(
        self,
        *,
        script_id: int,
        normalized_sections: list[dict[str, Any]],
        commit: bool = True,
    ) -> tuple[ComicScript, list[ScriptSection]]:
        """将校验通过的 AI 规划原子写入关系表：新地点建为 ProjectScene(DRAFT)，不直接确认规划。"""

        script = self.get_script(script_id)
        visual_repo = VisualSettingsRepository(self.repository.session)
        characters_by_key = {
            item.character_key: item
            for item in self.repository.list_project_characters(script.project_id)
        }
        scenes_by_key = {
            item.scene_key: item
            for item in visual_repo.list_scenes(
                project_id=script.project_id, include_archived=True
            )
        }

        # 先确保规划引用的每个场景都落库为项目级 ProjectScene。
        resolved_scene_ids_by_plan_key: dict[str, int] = {}
        for section in normalized_sections:
            for raw_scene in section["scenes"]:
                plan_key = raw_scene["scene_key"]
                if plan_key in resolved_scene_ids_by_plan_key:
                    continue
                reused_key = raw_scene.get("reference_subject_key")
                if reused_key:
                    existing = scenes_by_key.get(reused_key)
                    if existing is None:
                        raise AppError("script.scene_binding_invalid", status_code=422)
                    resolved_scene_ids_by_plan_key[plan_key] = existing.id
                    continue
                existing = scenes_by_key.get(plan_key)
                if existing is not None:
                    resolved_scene_ids_by_plan_key[plan_key] = existing.id
                    continue
                created_scene = visual_repo.create_scene(
                    project_id=script.project_id,
                    scene_key=plan_key,
                    name=raw_scene["name"],
                    location_type=raw_scene["location_type"],
                    environment_details=raw_scene["environment_details"],
                    color_palette=raw_scene["color_palette"],
                    landmarks=self._split_text_items(raw_scene["environment_details"]),
                    spatial_relations={},
                    camera_presets=[],
                    source=EntitySource.AI,
                    status=ApprovalStatus.DRAFT,
                    commit=False,
                )
                scenes_by_key[created_scene.scene_key] = created_scene
                resolved_scene_ids_by_plan_key[plan_key] = created_scene.id

        # 将 AI 结构转换为统一关系表写入请求，复用人工编辑同一套保页/重映射逻辑。
        section_inputs: list[dict[str, Any]] = []
        for section in normalized_sections:
            scene_ids = list(
                dict.fromkeys(
                    resolved_scene_ids_by_plan_key[item["scene_key"]]
                    for item in section["scenes"]
                )
            )
            char_inputs: list[dict[str, Any]] = []
            for char in section["characters"]:
                project_char = characters_by_key.get(char["character_key"])
                if project_char is None:
                    raise AppError("script.character_binding_invalid", status_code=422)
                char_inputs.append(
                    {
                        "character_id": project_char.id,
                        "outfit_variant_id": None,
                        "section_role": char["section_role"],
                        "current_hairstyle": char["current_hairstyle"],
                        "current_clothing": char["current_clothing"],
                        "current_accessories": char["current_accessories"],
                        "temporary_changes": char["temporary_changes"],
                    }
                )
            page_plans = [
                {
                    "page_no": int(item["page_no"]),
                    "planned_scene_id": resolved_scene_ids_by_plan_key[item["scene_key"]],
                    "plan_beat": item["beat"],
                }
                for item in section["page_plan"]
            ]
            section_inputs.append(
                {
                    "section_no": int(section["section_no"]),
                    "page_start": int(section["page_start"]),
                    "page_end": int(section["page_end"]),
                    "title": section["title"],
                    "description": section["description"],
                    "scene_ids": scene_ids,
                    "characters": char_inputs,
                    "page_plans": page_plans,
                }
            )

        script_obj, sections, _impact = self._apply_plan_sections(
            script=script,
            total_pages=script.total_pages,
            section_inputs=section_inputs,
            allow_draft=False,
            commit=commit,
        )
        return script_obj, sections

    # ------------------------------------------------------------------
    # Step 1：人工编辑、影响预览、确认与解锁分段规划
    # ------------------------------------------------------------------

    def save_manual_plan_with_impact(
        self,
        *,
        script_id: int,
        sections: list[dict[str, Any]],
        total_pages: int | None = None,
    ) -> tuple[ComicScript, list[ScriptSection], dict[str, list[int]]]:
        """人工保存分段规划草稿：允许未填完 beat/scene/局部页覆盖，按 page_id 保页并返回影响摘要。"""

        script = self.get_script(script_id)
        self._require_no_active_script_job(script.id)
        target_total_pages = (
            int(total_pages) if total_pages is not None else script.total_pages
        )
        if target_total_pages <= 0:
            raise AppError("script.total_pages_invalid", status_code=422)
        return self._apply_plan_sections(
            script=script,
            total_pages=target_total_pages,
            section_inputs=sections,
            allow_draft=True,
            commit=True,
        )

    def preview_plan_impact(
        self,
        *,
        script_id: int,
        sections: list[dict[str, Any]],
        total_pages: int | None = None,
    ) -> dict[str, Any]:
        """只读预演本次规划保存将删除的页面、过期脚本页、失效规格页与丢失的角色绑定。"""

        script = self.get_script(script_id)
        target_total_pages = (
            int(total_pages) if total_pages is not None else script.total_pages
        )
        if target_total_pages <= 0:
            raise AppError("script.total_pages_invalid", status_code=422)
        existing_sections = self.repository.list_script_sections(
            script.id, include_pages=True
        )
        existing_pages = self.repository.list_script_pages(script.id)
        self._validate_manual_plan_inputs(
            project_id=script.project_id,
            total_pages=target_total_pages,
            section_inputs=sections,
            allow_draft=True,
            existing_page_ids={page.id for page in existing_pages},
        )
        analysis = self._analyze_plan_changes(
            script=script,
            section_inputs=sections,
            existing_sections=existing_sections,
            existing_pages=existing_pages,
        )
        return {
            "deleted_pages": analysis["deleted_pages"],
            "outdated_page_nos": analysis["outdated_page_nos"],
            "stale_spec_page_nos": analysis["stale_spec_page_nos"],
            "dropped_character_bindings": analysis["dropped_character_bindings"],
        }

    def confirm_plan(self, *, script_id: int) -> tuple[ComicScript, dict[str, int]]:
        """确认分段规划：校验完整覆盖，置为 CONFIRMED，并即时派生服装造型草稿。"""

        script = self.get_script(script_id)
        self._require_no_active_script_job(script.id)
        sections = self.repository.list_script_sections(script.id, include_pages=True)
        self._validate_persisted_plan_complete(script=script, sections=sections)

        self.repository.update_script(
            script.id,
            plan_status=ScriptPlanStatus.CONFIRMED,
            plan_confirmed_at=utc_now(),
            commit=False,
        )
        from backend.services.visual_settings_service import VisualSettingsService

        draft_summary = VisualSettingsService(
            VisualSettingsRepository(self.repository.session)
        ).derive_script_outfit_drafts(
            project_id=script.project_id,
            section_characters=self.repository.list_script_section_characters(script.id),
            commit=False,
        )
        self.repository.commit()
        return self.get_script(script.id), draft_summary.event_payload()

    def unlock_plan(self, *, script_id: int) -> ComicScript:
        """将已确认规划解锁回 DRAFT 以便继续编辑，不删除已有页面脚本。"""

        script = self.get_script(script_id)
        self._require_no_active_script_job(script.id)
        if script.plan_status == ScriptPlanStatus.EMPTY:
            raise AppError("script.plan_empty", status_code=409)
        return self.repository.update_script(
            script.id,
            plan_status=ScriptPlanStatus.DRAFT,
            plan_confirmed_at=None,
            commit=True,
        )

    # ------------------------------------------------------------------
    # 关系表规划写入核心实现（保页、重映射、变更感知）
    # ------------------------------------------------------------------

    def _analyze_plan_changes(
        self,
        *,
        script: ComicScript,
        section_inputs: list[dict[str, Any]],
        existing_sections: list[ScriptSection],
        existing_pages: list[ComicPage],
    ) -> dict[str, Any]:
        """共享的分段匹配、两阶段 page_id 优先保页匹配与变更影响分析（只读纯计算）。"""

        sorted_inputs = sorted(section_inputs, key=lambda item: int(item["section_no"]))
        existing_sections_by_id = {sec.id: sec for sec in existing_sections}
        existing_sections_by_no = {sec.section_no: sec for sec in existing_sections}

        # 两阶段匹配分段：优先按显式 id，再按 section_no 回退，避免被前项抢占。
        matched_sections: list[ScriptSection | None] = [None] * len(sorted_inputs)
        claimed_section_ids: set[int] = set()
        for idx, raw_sec in enumerate(sorted_inputs):
            req_id = raw_sec.get("id")
            if req_id is not None and int(req_id) in existing_sections_by_id:
                candidate = existing_sections_by_id[int(req_id)]
                if candidate.id not in claimed_section_ids:
                    matched_sections[idx] = candidate
                    claimed_section_ids.add(candidate.id)
        for idx, raw_sec in enumerate(sorted_inputs):
            if matched_sections[idx] is not None:
                continue
            sec_no = int(raw_sec["section_no"])
            candidate = existing_sections_by_no.get(sec_no)
            if candidate is not None and candidate.id not in claimed_section_ids:
                matched_sections[idx] = candidate
                claimed_section_ids.add(candidate.id)

        old_section_signatures: dict[int, Any] = {}
        old_section_char_visuals: dict[int, dict[int, tuple[Any, ...]]] = {}
        for sec in existing_sections:
            old_section_signatures[sec.id] = (
                sorted(scene.id for scene in sec.scenes),
                sorted(
                    (
                        item.character_id,
                        item.section_role,
                        item.current_hairstyle,
                        item.current_clothing,
                        item.current_accessories,
                        item.temporary_changes,
                    )
                    for item in sec.characters
                ),
            )
            old_section_char_visuals[sec.id] = {
                item.character_id: (
                    item.current_hairstyle,
                    item.current_clothing,
                    item.current_accessories,
                    item.temporary_changes,
                    item.outfit_variant_id,
                )
                for item in sec.characters
            }

        section_changed_flags: list[bool] = []
        section_new_char_visuals: list[dict[int, tuple[Any, ...]]] = []
        for raw_sec, matched_sec in zip(sorted_inputs, matched_sections):
            target_scene_ids = sorted(
                dict.fromkeys(int(sid) for sid in (raw_sec.get("scene_ids") or []))
            )
            existing_chars_by_cid = (
                {item.character_id: item for item in matched_sec.characters}
                if matched_sec is not None
                else {}
            )
            new_char_sig: list[tuple[Any, ...]] = []
            char_visuals: dict[int, tuple[Any, ...]] = {}
            for raw_char in raw_sec.get("characters") or []:
                cid = int(raw_char["character_id"])
                vals = {
                    field_name: str(raw_char.get(field_name, "") or "").strip()
                    for field_name in SECTION_CHARACTER_FIELDS
                }
                existing_sc = existing_chars_by_cid.get(cid)
                raw_outfit_id = raw_char.get("outfit_variant_id")
                effective_outfit_id = (
                    int(raw_outfit_id)
                    if raw_outfit_id is not None
                    else (existing_sc.outfit_variant_id if existing_sc is not None else None)
                )
                new_char_sig.append(
                    (
                        cid,
                        vals["section_role"],
                        vals["current_hairstyle"],
                        vals["current_clothing"],
                        vals["current_accessories"],
                        vals["temporary_changes"],
                    )
                )
                char_visuals[cid] = (
                    vals["current_hairstyle"],
                    vals["current_clothing"],
                    vals["current_accessories"],
                    vals["temporary_changes"],
                    effective_outfit_id,
                )
            new_char_sig.sort()
            new_sig = (target_scene_ids, new_char_sig)
            changed = (
                matched_sec is None
                or old_section_signatures.get(matched_sec.id) != new_sig
            )
            section_changed_flags.append(changed)
            section_new_char_visuals.append(char_visuals)

        # 两阶段匹配页面：优先按 page_id 锁定，再按 page_no 回退，确保中段插页不抢占后续页身份。
        existing_pages_by_id = {page.id: page for page in existing_pages}
        existing_pages_by_no = {page.page_no: page for page in existing_pages}
        flat_page_entries: list[tuple[int, int, dict[str, Any]]] = []
        for sec_idx, raw_sec in enumerate(sorted_inputs):
            sorted_plans = sorted(
                raw_sec.get("page_plans") or [], key=lambda item: int(item["page_no"])
            )
            for plan_idx, raw_pp in enumerate(sorted_plans):
                flat_page_entries.append((sec_idx, plan_idx, raw_pp))

        matched_page_by_key: dict[tuple[int, int], ComicPage | None] = {}
        claimed_page_ids: set[int] = set()
        for sec_idx, plan_idx, raw_pp in flat_page_entries:
            req_pid = raw_pp.get("page_id")
            if req_pid is not None and int(req_pid) in existing_pages_by_id:
                candidate = existing_pages_by_id[int(req_pid)]
                if candidate.id not in claimed_page_ids:
                    matched_page_by_key[(sec_idx, plan_idx)] = candidate
                    claimed_page_ids.add(candidate.id)
        for sec_idx, plan_idx, raw_pp in flat_page_entries:
            if (sec_idx, plan_idx) in matched_page_by_key:
                continue
            req_pid = raw_pp.get("page_id")
            if req_pid is not None:
                matched_page_by_key[(sec_idx, plan_idx)] = None
                continue
            candidate = existing_pages_by_no.get(int(raw_pp["page_no"]))
            if candidate is not None and candidate.id not in claimed_page_ids:
                matched_page_by_key[(sec_idx, plan_idx)] = candidate
                claimed_page_ids.add(candidate.id)
            else:
                matched_page_by_key[(sec_idx, plan_idx)] = None

        latest_specs = ImageSpecRepository(self.repository.session).list_latest_specs(
            script_id=script.id
        )
        spec_page_ids = {spec.page_id for spec in latest_specs}

        deleted_pages: list[dict[str, Any]] = [
            {
                "page_id": page.id,
                "page_no": page.page_no,
                "has_script": bool((page.visual_description or "").strip()),
                "image_count": len(page.images),
                "has_selected_image": page.selected_image_id is not None,
            }
            for page in sorted(existing_pages, key=lambda item: item.page_no)
            if page.id not in claimed_page_ids
        ]

        outdated_page_nos: set[int] = set()
        stale_spec_page_nos: set[int] = set()
        dropped_character_bindings: list[dict[str, Any]] = []
        page_plan_modified_by_key: dict[tuple[int, int], bool] = {}

        for sec_idx, plan_idx, raw_pp in flat_page_entries:
            matched_page = matched_page_by_key.get((sec_idx, plan_idx))
            if matched_page is None:
                page_plan_modified_by_key[(sec_idx, plan_idx)] = False
                continue
            matched_sec = matched_sections[sec_idx]
            sec_changed = section_changed_flags[sec_idx]
            target_page_no = int(raw_pp["page_no"])
            raw_psid = raw_pp.get("planned_scene_id")
            planned_scene_id = int(raw_psid) if raw_psid is not None else None
            plan_beat = str(raw_pp.get("plan_beat") or "").strip()
            moved_section = (
                matched_sec is None or matched_page.section_id != matched_sec.id
            )
            plan_modified = (
                moved_section
                or sec_changed
                or matched_page.planned_scene_id != planned_scene_id
                or (matched_page.plan_beat or "") != plan_beat
            )
            page_plan_modified_by_key[(sec_idx, plan_idx)] = plan_modified
            if plan_modified and bool((matched_page.visual_description or "").strip()):
                outdated_page_nos.add(target_page_no)

            target_char_visuals = section_new_char_visuals[sec_idx]
            old_char_visuals = old_section_char_visuals.get(matched_page.section_id, {})
            dropped_on_page = False
            visual_char_changed = False
            for sc in sorted(
                matched_page.visual_characters,
                key=lambda item: (item.character_id, item.id),
            ):
                if sc.character_id not in target_char_visuals:
                    dropped_on_page = True
                    dropped_character_bindings.append(
                        {
                            "page_no": target_page_no,
                            "character_id": sc.character_id,
                            "character_name": (
                                sc.character.name if sc.character is not None else ""
                            ),
                        }
                    )
                elif old_char_visuals.get(sc.character_id) != target_char_visuals.get(
                    sc.character_id
                ):
                    visual_char_changed = True

            if matched_page.id in spec_page_ids:
                spec_affected = (
                    matched_page.page_no != target_page_no
                    or moved_section
                    or (
                        matched_page.scene_id is None
                        and matched_page.planned_scene_id != planned_scene_id
                    )
                    or dropped_on_page
                    or visual_char_changed
                )
                if spec_affected:
                    stale_spec_page_nos.add(target_page_no)

        dropped_character_bindings.sort(
            key=lambda item: (int(item["page_no"]), int(item["character_id"]))
        )
        return {
            "sorted_inputs": sorted_inputs,
            "matched_sections": matched_sections,
            "section_changed_flags": section_changed_flags,
            "matched_page_by_key": matched_page_by_key,
            "claimed_page_ids": claimed_page_ids,
            "protected_page_ids": (
                spec_page_ids | {page.id for page in existing_pages if page.images}
                | self.repository.pages_with_generation_history(script.id)
            ),
            "page_plan_modified_by_key": page_plan_modified_by_key,
            "deleted_pages": deleted_pages,
            "outdated_page_nos": sorted(outdated_page_nos),
            "stale_spec_page_nos": sorted(stale_spec_page_nos),
            "dropped_character_bindings": dropped_character_bindings,
        }

    def _apply_plan_sections(
        self,
        *,
        script: ComicScript,
        total_pages: int,
        section_inputs: list[dict[str, Any]],
        allow_draft: bool = True,
        commit: bool = True,
    ) -> tuple[ComicScript, list[ScriptSection], dict[str, list[int]]]:
        existing_sections = self.repository.list_script_sections(
            script.id, include_pages=True
        )
        existing_pages = self.repository.list_script_pages(script.id)
        self._validate_manual_plan_inputs(
            project_id=script.project_id,
            total_pages=total_pages,
            section_inputs=section_inputs,
            allow_draft=allow_draft,
            existing_page_ids={page.id for page in existing_pages},
        )
        visual_repo = VisualSettingsRepository(self.repository.session)
        scenes_by_id = {
            scene.id: scene
            for scene in visual_repo.list_scenes(
                project_id=script.project_id, include_archived=True
            )
        }
        outfits_by_id = {
            outfit.id: outfit
            for outfit in visual_repo.list_outfit_variants(project_id=script.project_id)
        }

        analysis = self._analyze_plan_changes(
            script=script,
            section_inputs=section_inputs,
            existing_sections=existing_sections,
            existing_pages=existing_pages,
        )
        sorted_inputs: list[dict[str, Any]] = analysis["sorted_inputs"]
        # 一旦有提示词、在途任务或历史图，禁止靠同号页接管旧数据或级联删除。
        protected_ids = analysis["protected_page_ids"]
        if protected_ids - analysis["claimed_page_ids"]:
            raise AppError("script.plan_history_protected", status_code=409)
        explicit_ids = {
            int(plan["page_id"]) for section in section_inputs
            for plan in section.get("page_plans", []) if plan.get("page_id") is not None
        }
        if protected_ids - explicit_ids:
            raise AppError("script.plan_history_protected", status_code=409)
        matched_sections: list[ScriptSection | None] = analysis["matched_sections"]
        matched_page_by_key: dict[tuple[int, int], ComicPage | None] = analysis[
            "matched_page_by_key"
        ]
        page_plan_modified_by_key: dict[tuple[int, int], bool] = analysis[
            "page_plan_modified_by_key"
        ]

        old_page_char_ids_by_id: dict[int, list[int]] = {
            page.id: [item.character_id for item in page.visual_characters]
            for page in existing_pages
        }
        old_page_section_id_by_id: dict[int, int] = {
            page.id: page.section_id for page in existing_pages
        }

        # 1. 临时偏移所有旧分段序号与旧页码，避免重排或中段插页时撞唯一约束。
        section_offset = max((sec.section_no for sec in existing_sections), default=0) + 10000
        for idx, sec in enumerate(existing_sections, start=1):
            sec.section_no = section_offset + idx
        page_offset = max((page.page_no for page in existing_pages), default=0) + 10000
        for idx, page in enumerate(existing_pages, start=1):
            page.page_no = page_offset + idx
        self.repository.session.flush()

        # 2. 创建或复用目标分段、同步场景与分段角色。
        kept_section_ids: set[int] = set()
        new_sections: list[ScriptSection] = []
        section_char_map_by_section_id: dict[int, dict[int, ScriptSectionCharacter]] = {}

        for raw_sec, matched_sec in zip(sorted_inputs, matched_sections):
            sec_no = int(raw_sec["section_no"])
            section = matched_sec
            if section is None:
                section = ScriptSection(
                    script_id=script.id,
                    section_no=sec_no,
                    page_start=int(raw_sec["page_start"]),
                    page_end=int(raw_sec["page_end"]),
                    title=str(raw_sec.get("title", "")).strip(),
                    description=str(raw_sec.get("description", "")).strip(),
                    writing_status=ScriptSectionWritingStatus.PENDING,
                )
                self.repository.session.add(section)
                self.repository.session.flush()
            else:
                section.section_no = sec_no
                section.page_start = int(raw_sec["page_start"])
                section.page_end = int(raw_sec["page_end"])
                section.title = str(raw_sec.get("title", "")).strip()
                section.description = str(raw_sec.get("description", "")).strip()

            kept_section_ids.add(section.id)

            target_scene_ids = list(
                dict.fromkeys(int(sid) for sid in (raw_sec.get("scene_ids") or []))
            )
            section.scenes = [scenes_by_id[sid] for sid in target_scene_ids]

            existing_chars_by_char_id = {
                item.character_id: item for item in section.characters
            }
            target_char_ids: set[int] = set()
            section_char_map: dict[int, ScriptSectionCharacter] = {}
            for raw_char in raw_sec.get("characters", []):
                char_id = int(raw_char["character_id"])
                target_char_ids.add(char_id)
                outfit_id = raw_char.get("outfit_variant_id")
                if outfit_id is not None:
                    outfit = outfits_by_id.get(int(outfit_id))
                    if outfit is None or outfit.character_id != char_id:
                        raise AppError(
                            "visual.owner_invalid",
                            status_code=422,
                            params={"section_no": sec_no},
                        )
                existing_sc = existing_chars_by_char_id.get(char_id)
                if existing_sc is None:
                    existing_sc = ScriptSectionCharacter(
                        section_id=section.id,
                        character_id=char_id,
                        outfit_variant_id=int(outfit_id) if outfit_id is not None else None,
                    )
                    self.repository.session.add(existing_sc)
                elif outfit_id is not None:
                    existing_sc.outfit_variant_id = int(outfit_id)
                for field_name in SECTION_CHARACTER_FIELDS:
                    val = str(raw_char.get(field_name, "") or "").strip()
                    setattr(existing_sc, field_name, val)
                self.repository.session.flush()
                section_char_map[char_id] = existing_sc

            # 删除从本分段移除的角色绑定（保留仍在本段的角色主键和 outfit_variant_id）。
            for old_char_id, old_sc in list(existing_chars_by_char_id.items()):
                if old_char_id not in target_char_ids:
                    self.repository.session.delete(old_sc)
            self.repository.session.flush()

            section_char_map_by_section_id[section.id] = section_char_map
            new_sections.append(section)

        # 3. 逐页更新/创建 ComicPage，按 page_id 优先保页，并在删除废弃分段前挂好新归属。
        kept_page_ids: set[int] = set()
        for sec_idx, (raw_sec, section) in enumerate(zip(sorted_inputs, new_sections)):
            char_map = section_char_map_by_section_id[section.id]
            sorted_plans = sorted(
                raw_sec.get("page_plans") or [], key=lambda item: int(item["page_no"])
            )
            for plan_idx, raw_page_plan in enumerate(sorted_plans):
                page_no = int(raw_page_plan["page_no"])
                raw_psid = raw_page_plan.get("planned_scene_id")
                planned_scene_id = int(raw_psid) if raw_psid is not None else None
                plan_beat = str(raw_page_plan.get("plan_beat") or "").strip()

                page = matched_page_by_key.get((sec_idx, plan_idx))
                if page is None:
                    page = ComicPage(
                        project_id=script.project_id,
                        script_id=script.id,
                        section_id=section.id,
                        page_no=page_no,
                        planned_scene_id=planned_scene_id,
                        plan_beat=plan_beat,
                        plan_version=1,
                        status=ComicPageStatus.PLANNED,
                    )
                    self.repository.session.add(page)
                    self.repository.session.flush()
                else:
                    moved_section = old_page_section_id_by_id.get(page.id) != section.id
                    plan_modified = page_plan_modified_by_key.get(
                        (sec_idx, plan_idx), False
                    )
                    page.section_id = section.id
                    page.page_no = page_no
                    page.planned_scene_id = planned_scene_id
                    page.plan_beat = plan_beat
                    if moved_section:
                        # 跨段移动时按相同 project_character.id 重映射本页角色绑定。
                        old_char_ids = old_page_char_ids_by_id.get(page.id, [])
                        page.visual_characters = [
                            char_map[cid] for cid in old_char_ids if cid in char_map
                        ]
                    if plan_modified and bool((page.visual_description or "").strip()):
                        page.plan_version = int(page.plan_version or 1) + 1
                kept_page_ids.add(page.id)

        self.repository.session.flush()

        # 4. 清理被移除的旧页以及不再存在的旧分段。
        for page in existing_pages:
            if page.id not in kept_page_ids:
                page.selected_image_id = None
                page.visual_characters = []
                self.repository.session.delete(page)
        self.repository.session.flush()

        for old_sec in existing_sections:
            if old_sec.id not in kept_section_ids:
                self.repository.session.delete(old_sec)

        # 5. 更新剧本总页数与规划状态为 DRAFT（空规划回退 EMPTY）。
        next_plan_status = (
            ScriptPlanStatus.DRAFT if new_sections else ScriptPlanStatus.EMPTY
        )
        self.repository.update_script(
            script.id,
            total_pages=total_pages,
            plan_status=next_plan_status,
            plan_confirmed_at=None,
            commit=False,
        )

        # 更新各分段 writing_status（若段内所有页仍全部 passed 保持 completed，否则回 pending）。
        self.repository.session.flush()
        for section in new_sections:
            if self.repository.is_section_completed(section.id):
                section.writing_status = ScriptSectionWritingStatus.COMPLETED
            else:
                section.writing_status = ScriptSectionWritingStatus.PENDING
                section.error_code = None

        if commit:
            self.repository.commit()
        else:
            self.repository.session.flush()
        impact_summary = {
            "outdated_page_nos": analysis["outdated_page_nos"],
            "stale_spec_page_nos": analysis["stale_spec_page_nos"],
        }
        return (
            self.get_script(script.id),
            self.repository.list_script_sections(script.id, include_pages=True),
            impact_summary,
        )

    # ------------------------------------------------------------------
    # 校验与工具方法
    # ------------------------------------------------------------------

    def _validate_manual_plan_inputs(
        self,
        *,
        project_id: int,
        total_pages: int,
        section_inputs: list[dict[str, Any]],
        allow_draft: bool = True,
        existing_page_ids: set[int] | None = None,
    ) -> None:
        if total_pages <= 0:
            raise AppError("script.total_pages_invalid", status_code=422)
        if not section_inputs:
            if allow_draft:
                return
            raise AppError("script.plan_invalid", status_code=422)
        visual_repo = VisualSettingsRepository(self.repository.session)
        valid_scene_ids = {
            scene.id
            for scene in visual_repo.list_scenes(
                project_id=project_id, include_archived=True
            )
        }
        valid_char_ids = {
            char.id
            for char in self.repository.list_project_characters(
                project_id, include_archived=True
            )
        }
        outfits_by_id = {
            outfit.id: outfit
            for outfit in visual_repo.list_outfit_variants(project_id=project_id)
        }

        sorted_inputs = sorted(
            section_inputs,
            key=lambda item: (int(item["section_no"]), int(item["page_start"])),
        )
        expected_start = 1
        seen_section_nos: set[int] = set()
        seen_all_pages: set[int] = set()
        seen_page_ids: set[int] = set()
        for expected_no, sec in enumerate(sorted_inputs, start=1):
            sec_no = int(sec["section_no"])
            p_start = int(sec["page_start"])
            p_end = int(sec["page_end"])
            if sec_no <= 0 or sec_no in seen_section_nos:
                raise AppError(
                    "script.plan_page_range_invalid",
                    status_code=422,
                    params={"section_no": sec_no},
                )
            seen_section_nos.add(sec_no)
            if p_start < 1 or p_start > p_end or p_end > total_pages:
                raise AppError(
                    "script.plan_page_range_invalid",
                    status_code=422,
                    params={"section_no": sec_no},
                    debug_message=(
                        f"Section {sec_no} range {p_start}-{p_end} exceeds 1-{total_pages}."
                    ),
                )
            if not allow_draft and (sec_no != expected_no or p_start != expected_start):
                raise AppError(
                    "script.plan_page_range_invalid",
                    status_code=422,
                    params={"section_no": sec_no},
                    debug_message=(
                        f"Section {sec_no} range {p_start}-{p_end} does not continuously cover 1-{total_pages}."
                    ),
                )
            scene_ids = [int(sid) for sid in (sec.get("scene_ids") or [])]
            if (not allow_draft and not scene_ids) or any(
                sid not in valid_scene_ids for sid in scene_ids
            ):
                raise AppError(
                    "script.scene_binding_invalid",
                    status_code=422,
                    params={"section_no": sec_no},
                )
            scene_id_set = set(scene_ids)

            seen_char_ids: set[int] = set()
            for char in sec.get("characters") or []:
                cid = int(char["character_id"])
                if cid not in valid_char_ids or cid in seen_char_ids:
                    raise AppError(
                        "script.character_binding_invalid",
                        status_code=422,
                        params={"section_no": sec_no},
                    )
                outfit_id = char.get("outfit_variant_id")
                if outfit_id is not None:
                    outfit = outfits_by_id.get(int(outfit_id))
                    if outfit is None or outfit.character_id != cid:
                        raise AppError(
                            "visual.owner_invalid",
                            status_code=422,
                            params={"section_no": sec_no},
                        )
                seen_char_ids.add(cid)

            page_plans = sec.get("page_plans") or []
            expected_pages = set(range(p_start, p_end + 1))
            seen_pages: set[int] = set()
            for pp in page_plans:
                pno = int(pp["page_no"])
                if pno < 1 or pno > total_pages or pno not in expected_pages or pno in seen_all_pages:
                    raise AppError(
                        "script.plan_page_range_invalid",
                        status_code=422,
                        params={"section_no": sec_no, "page_no": pno},
                    )
                raw_pid = pp.get("page_id")
                if raw_pid is not None:
                    pid = int(raw_pid)
                    if pid in seen_page_ids or (
                        existing_page_ids is not None and pid not in existing_page_ids
                    ):
                        raise AppError(
                            "script.plan_invalid",
                            status_code=422,
                            params={"section_no": sec_no, "page_no": pno},
                        )
                    seen_page_ids.add(pid)
                raw_psid = pp.get("planned_scene_id")
                if raw_psid is None:
                    if not allow_draft:
                        raise AppError(
                            "script.scene_binding_invalid",
                            status_code=422,
                            params={"section_no": sec_no, "page_no": pno},
                        )
                else:
                    psid = int(raw_psid)
                    if psid not in valid_scene_ids or (
                        (scene_id_set or not allow_draft) and psid not in scene_id_set
                    ):
                        raise AppError(
                            "script.scene_binding_invalid",
                            status_code=422,
                            params={"section_no": sec_no, "page_no": pno},
                        )
                beat = str(pp.get("plan_beat") or "").strip()
                if not allow_draft and not beat:
                    raise AppError(
                        "script.plan_beat_required",
                        status_code=422,
                        params={"section_no": sec_no, "page_no": pno},
                    )
                seen_pages.add(pno)
                seen_all_pages.add(pno)
            if not allow_draft and seen_pages != expected_pages:
                missing_page = min(expected_pages - seen_pages)
                raise AppError(
                    "script.plan_page_range_invalid",
                    status_code=422,
                    params={"section_no": sec_no, "page_no": missing_page},
                )
            expected_start = p_end + 1

        if not allow_draft and expected_start != total_pages + 1:
            raise AppError(
                "script.plan_page_range_invalid",
                status_code=422,
                params={"page_no": expected_start},
            )

    @staticmethod
    def _validate_persisted_plan_complete(
        *, script: ComicScript, sections: list[ScriptSection]
    ) -> None:
        if not sections:
            raise AppError("script.plan_empty", status_code=409)
        sorted_sections = sorted(sections, key=lambda item: item.section_no)
        expected_start = 1
        for expected_no, sec in enumerate(sorted_sections, start=1):
            if (
                sec.section_no != expected_no
                or sec.page_start != expected_start
                or sec.page_start > sec.page_end
                or sec.page_end > script.total_pages
            ):
                raise AppError(
                    "script.plan_page_range_invalid",
                    status_code=409,
                    params={"section_no": sec.section_no},
                )
            if not sec.scenes:
                raise AppError(
                    "script.scene_binding_invalid",
                    status_code=409,
                    params={"section_no": sec.section_no},
                )
            scene_ids = {scene.id for scene in sec.scenes}
            pages_by_no = {page.page_no: page for page in sec.pages}
            for page_no in range(sec.page_start, sec.page_end + 1):
                page = pages_by_no.get(page_no)
                if page is None:
                    raise AppError(
                        "script.plan_page_range_invalid",
                        status_code=409,
                        params={"section_no": sec.section_no, "page_no": page_no},
                    )
                if page.planned_scene_id is None or page.planned_scene_id not in scene_ids:
                    raise AppError(
                        "script.scene_binding_invalid",
                        status_code=409,
                        params={"section_no": sec.section_no, "page_no": page_no},
                    )
                if not (page.plan_beat or "").strip():
                    raise AppError(
                        "script.plan_beat_required",
                        status_code=409,
                        params={"section_no": sec.section_no, "page_no": page_no},
                    )
            expected_start = sec.page_end + 1
        if expected_start != script.total_pages + 1:
            raise AppError(
                "script.plan_page_range_invalid",
                status_code=409,
                params={"page_no": expected_start},
            )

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

    def _resolve_confirmed_outline_version(
        self, *, project_id: int, outline_version_id: int | None
    ) -> OutlineVersion:
        if self.repository.get_project(project_id) is None:
            raise AppError("project.not_found", status_code=404)
        if outline_version_id is not None:
            version = self.repository.get_outline_version(outline_version_id)
            if version is None or version.project_id != project_id:
                raise AppError("outline.version_not_found", status_code=404)
        else:
            version = self.repository.get_active_outline_version_for_project(project_id)
            if version is None:
                raise AppError("outline.empty", status_code=409)
        if version.confirmed_at is None:
            raise AppError("outline.not_confirmed", status_code=409)
        return version

    def _require_script_outline(self, script: ComicScript) -> OutlineVersion:
        if script.outline_version_id is None:
            raise AppError("outline.version_not_found", status_code=404)
        version = self.repository.get_outline_version(script.outline_version_id)
        if version is None:
            raise AppError("outline.version_not_found", status_code=404)
        return version

    def _load_llm_config(self, llm_config_id: int | None) -> LLMConfigInput:
        if llm_config_id is not None:
            config = self.repository.get_llm_config(int(llm_config_id))
            if config is not None:
                return build_llm_config_input(config, thinking_enabled=False)
        return get_active_chat_config_snapshot(
            self.repository,
            thinking_enabled=False,
            read_only=True,
        )

    @staticmethod
    def _project_character_to_agent_payload(character) -> dict[str, Any]:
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
    def _normalize_scene_payload(raw_scene: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "scene_key": str(raw_scene.get("scene_key", "")).strip(),
            "reference_subject_key": raw_scene.get("reference_subject_key"),
            "name": str(raw_scene.get("name", "")).strip(),
            "location_type": str(raw_scene.get("location_type", "")).strip(),
            "environment_details": str(raw_scene.get("environment_details", "")).strip(),
            "color_palette": str(raw_scene.get("color_palette", "")).strip(),
        }
        for field_name in ("scene_key", "name", "environment_details"):
            if not payload[field_name]:
                raise ValueError(f"scene setting missing required field: {field_name}")
        return payload

    @staticmethod
    def _normalize_character_payload(raw_character: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "character_key": str(raw_character.get("character_key", "")).strip(),
            "name": str(raw_character.get("name", "")).strip(),
            "section_role": str(raw_character.get("section_role", "")).strip(),
            "current_hairstyle": str(raw_character.get("current_hairstyle", "")).strip(),
            "current_clothing": str(raw_character.get("current_clothing", "")).strip(),
            "current_accessories": str(raw_character.get("current_accessories", "")).strip(),
            "temporary_changes": str(raw_character.get("temporary_changes", "")).strip() or "无",
        }
        for field_name in ("character_key", "name", "section_role"):
            if not payload[field_name]:
                raise ValueError(f"character setting missing required field: {field_name}")
        return payload

    @staticmethod
    def _normalize_section_page_plan(section: dict[str, Any]) -> list[dict[str, Any]]:
        raw_plan = section.get("page_plan")
        if not isinstance(raw_plan, list) or not raw_plan:
            raise ValueError(
                f"section {section.get('section_no')} must define page_plan for every page"
            )
        expected_pages = set(
            range(int(section["page_start"]), int(section["page_end"]) + 1)
        )
        scene_keys = {
            str(scene.get("scene_key", "")).strip()
            for scene in section.get("scenes", [])
            if isinstance(scene, dict)
        }
        normalized: dict[int, dict[str, Any]] = {}
        for item in raw_plan:
            if not isinstance(item, dict):
                raise ValueError("page_plan item must be an object")
            page_no = int(item.get("page_no", 0))
            if page_no not in expected_pages or page_no in normalized:
                raise ValueError(f"page_plan page {page_no} invalid or duplicate")
            scene_key = str(item.get("scene_key") or "").strip()
            if not scene_key or scene_key not in scene_keys:
                raise ValueError(
                    f"page_plan page {page_no} scene_key not defined in section: {scene_key}"
                )
            beat = str(item.get("beat") or "").strip()
            if not beat:
                raise ValueError(f"page_plan page {page_no} missing core beat")
            normalized[page_no] = {
                "page_no": page_no,
                "scene_key": scene_key,
                "beat": beat,
            }
        missing = sorted(expected_pages - normalized.keys())
        if missing:
            raise ValueError(f"page_plan missing pages: {missing}")
        return [normalized[pno] for pno in sorted(normalized)]

    @classmethod
    def _normalize_section_plan(
        cls, *, sections: list[Any], total_pages: int
    ) -> list[dict[str, Any]]:
        normalized_sections: list[dict[str, Any]] = []
        seen_nos: set[int] = set()
        for raw_section in sections:
            if not isinstance(raw_section, dict):
                raise ValueError("section plan item must be an object")
            section_no = int(raw_section["section_no"])
            page_start = int(raw_section["page_start"])
            page_end = int(raw_section["page_end"])
            if section_no in seen_nos:
                raise ValueError(f"duplicate section_no: {section_no}")
            if page_start < 1 or page_end > total_pages or page_start > page_end:
                raise ValueError(
                    f"invalid page range for section {section_no}: {page_start}-{page_end}"
                )
            seen_nos.add(section_no)
            normalized_sections.append(
                {
                    "section_no": section_no,
                    "page_start": page_start,
                    "page_end": page_end,
                    "title": str(raw_section.get("title", "")).strip(),
                    "description": str(raw_section.get("description", "")).strip(),
                    "scenes": [
                        cls._normalize_scene_payload(scene)
                        for scene in raw_section.get("scenes", [])
                        if isinstance(scene, dict)
                    ],
                    "characters": [
                        cls._normalize_character_payload(char)
                        for char in raw_section.get("characters", [])
                        if isinstance(char, dict)
                    ],
                    "page_plan": raw_section.get("page_plan") or [],
                }
            )
        if not normalized_sections:
            raise ValueError("section plan cannot be empty")
        normalized_sections.sort(key=lambda item: item["page_start"])
        expected_start = 1
        for index, sec in enumerate(normalized_sections, start=1):
            if sec["section_no"] != index:
                raise ValueError(
                    f"section_no must start at 1 and increase by 1; expected {index}, got {sec['section_no']}"
                )
            if sec["page_start"] != expected_start:
                raise ValueError(
                    f"section plan must be continuous; expected page_start={expected_start}, got {sec['page_start']}"
                )
            if not sec["scenes"]:
                raise ValueError(f"section {sec['section_no']} must define at least one scene")
            expected_start = sec["page_end"] + 1
        if expected_start != total_pages + 1:
            raise ValueError(
                f"section plan must cover pages 1-{total_pages}; last covered page is {expected_start - 1}"
            )
        return normalized_sections

    @classmethod
    def _validate_neutral_scenes_and_page_plan(
        cls,
        sections: list[dict[str, Any]],
        *,
        scene_catalog: list[dict[str, Any]],
    ) -> None:
        catalog_keys = {item["key"] for item in scene_catalog}
        definitions: dict[str, tuple] = {}
        reused_keys: dict[str, str] = {}
        fixed_fields = (
            "name",
            "location_type",
            "environment_details",
            "color_palette",
        )
        for section in sections:
            section_keys: set[str] = set()
            for scene in section["scenes"]:
                key = scene["scene_key"]
                subject_key = scene["reference_subject_key"]
                if key in section_keys:
                    raise ValueError(f"duplicate scene_key in section: {key}")
                section_keys.add(key)
                if subject_key is not None and subject_key not in catalog_keys:
                    raise ValueError(f"unknown neutral scene catalog key: {subject_key}")
                if subject_key is not None:
                    if subject_key in reused_keys and reused_keys[subject_key] != key:
                        raise ValueError(
                            f"same catalog location must reuse scene_key: {reused_keys[subject_key]}"
                        )
                    reused_keys[subject_key] = key
                definition = (
                    (subject_key,)
                    if subject_key is not None
                    else tuple(scene[field] for field in fixed_fields)
                )
                if key in definitions and definitions[key] != definition:
                    raise ValueError(f"fixed location definition changed across sections: {key}")
                definitions[key] = definition
            section["page_plan"] = cls._normalize_section_page_plan(section)

    @staticmethod
    def _split_text_items(text: str) -> list[str]:
        parts = [
            chunk.strip()
            for chunk in re.split(r"[\n;；。]+", text or "")
            if chunk.strip()
        ]
        return list(dict.fromkeys(parts))

    @staticmethod
    def build_planning_agent(
        *, llm_config: LLMConfigInput, output_language: ResolvedOutputLanguage
    ) -> ScriptPlanningAgent:
        return ScriptPlanningAgent(
            llm_config=llm_config,
            output_language=output_language,
        )
