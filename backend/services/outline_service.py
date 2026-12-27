"""大纲与项目角色服务：负责会话管理、大纲人工编辑与对话流、项目角色 CRUD 及显式提取 Diff 合并。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
import logging
import re
from typing import Any
from uuid import uuid4

import anyio
from sqlalchemy.orm import Session, sessionmaker

from backend.utils.prompt_loader import PromptLoader
from backend.agents.ask_user import (
    extract_accepted_decision_texts,
    format_ask_answers_message,
)
from backend.agents.outline_agent import OutlineAgent
from backend.agents.outline_character_agent import OutlineCharacterAgent
from backend.i18n.errors import AppError
from backend.jobs.models import BackgroundJob
from backend.jobs.repository import JobRepository, active_job_error_params
from backend.llm_clients.factory import (
    LLMConfigInput,
    build_llm_config_input,
    get_active_chat_config_snapshot,
)
from backend.models.comic import (
    CharacterExtractionProposal,
    ComicProject,
    ConversationSession,
    OutlineVersion,
    ProjectCharacter,
)
from backend.models.enums import (
    AIOutputLanguage,
    CharacterExtractionProposalStatus,
    CharacterVisualType,
    DecisionState,
    EntityLifecycleStatus,
    EntitySource,
    JobKind,
    JobLane,
    JobTargetType,
    OutlineVersionStatus,
    ResolvedOutputLanguage,
    SessionPurpose,
)
from backend.repositories.comic_repository import CHARACTER_EDITABLE_FIELDS, ComicRepository
from backend.utils.output_language import (
    coerce_resolved_output_language,
    resolve_app_output_language,
)


logger = logging.getLogger(__name__)
_KEY_CLEAN_RE = re.compile(r"[^a-z0-9_]+")


def make_character_extraction_active_key(project_id: int) -> str:
    return f"character_extraction:project:{project_id}"


class OutlineService:
    """大纲与项目级角色基准服务。"""

    def __init__(self, repository: ComicRepository):
        self.repository = repository

    # ------------------------------------------------------------------
    # 会话与大纲对话
    # ------------------------------------------------------------------

    def create_outline_session(self, *, project_id: int) -> ConversationSession:
        self._get_project(project_id)
        return self.repository.create_session(
            project_id=project_id,
            thread_id=str(uuid4()),
            purpose=SessionPurpose.OUTLINE,
        )

    def get_or_create_outline_session(self, *, project_id: int) -> ConversationSession:
        self._get_project(project_id)
        session = self.repository.get_latest_session(
            project_id=project_id,
            purpose=SessionPurpose.OUTLINE,
        )
        if session is not None:
            return session
        return self.create_outline_session(project_id=project_id)

    @staticmethod
    async def load_conversation_messages(*, thread_id: str) -> list[dict[str, str]]:
        return await OutlineAgent.load_conversation_messages(thread_id=thread_id)

    @staticmethod
    async def load_pending_ask_user(*, thread_id: str) -> dict[str, Any] | None:
        return await OutlineAgent.load_pending_ask_user(thread_id=thread_id)

    def _record_ask_decisions(
        self,
        *,
        session_id: int,
        ask_answers: dict[str, Any],
    ) -> int:
        """将问答卡片中作者明确作答（非跳过）的条目幂等沉淀为已采纳创作决定。"""

        decision_texts = extract_accepted_decision_texts(ask_answers)
        if not decision_texts:
            return 0
        existing_accepted = {
            str(item.get("content", "")).strip()
            for item in self.repository.accepted_decisions(session_id)
        }
        added = 0
        for content in decision_texts:
            if content in existing_accepted:
                continue
            self.repository.edit_decision(
                session_id=session_id,
                content=content,
                state=DecisionState.ACCEPTED,
                message_id=None,
                decision_id=None,
                revision=None,
            )
            existing_accepted.add(content)
            added += 1
        return added

    def prepare_chat_context(
        self,
        *,
        thread_id: str,
        output_language: AIOutputLanguage | str | None = None,
        ui_locale: str | None = None,
        message: str = "",
        ask_answers: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """同步校验会话并冻结本轮对话上下文（大纲 + 项目角色基准 + 模型配置），不长持 Session。"""

        session = self.repository.get_session_by_thread_id(thread_id)
        if session is None:
            raise AppError("session.not_found", status_code=404)
        if session.purpose != SessionPurpose.OUTLINE:
            raise AppError("outline.session_invalid", status_code=400)

        resolved_language = resolve_app_output_language(
            self.repository,
            requested=output_language,
            ui_locale=ui_locale,
        )
        if ask_answers is not None:
            self._record_ask_decisions(session_id=session.id, ask_answers=ask_answers)
        effective_message = message.strip()
        if not effective_message and ask_answers is not None:
            effective_message = format_ask_answers_message(
                ask_answers,
                language=resolved_language,
            )

        current_outline = self.get_current_outline(project_id=session.project_id)
        accepted = self.repository.accepted_decisions(session.id)
        if accepted:
            constraints = PromptLoader.load("author_decisions.md").format(
                decisions=json.dumps([item["content"] for item in accepted], ensure_ascii=False),
            )
            current_outline = (current_outline + "\n\n" + constraints).strip()
        characters = [
            self.character_to_payload(item)
            for item in self.repository.list_project_characters(session.project_id)
        ]
        llm_config = get_active_chat_config_snapshot(self.repository, thinking_enabled=True)
        return {
            "session_id": session.id,
            "project_id": session.project_id,
            "thread_id": session.thread_id,
            "current_outline": current_outline,
            "current_characters": characters,
            "llm_config": llm_config,
            "output_language": resolved_language.value,
            "effective_message": effective_message,
        }

    @staticmethod
    def _save_ai_outline_in_new_session(
        session_factory: sessionmaker[Session],
        *,
        project_id: int,
        session_id: int,
        content: str,
        request_id: str,
    ) -> OutlineVersion:
        with session_factory() as db_session:
            repo = ComicRepository(db_session)
            from sqlalchemy.exc import IntegrityError
            # 响应中断、清理重入及客户端重试共用同一请求标识。
            version = repo.saved_outline(session_id, request_id)
            if version is None:
                try:
                    version = repo.create_outline_version(
                        project_id=project_id, session_id=session_id, request_id=request_id,
                        content=content, source=EntitySource.AI,
                    )
                except IntegrityError:
                    repo.rollback()
                    version = repo.saved_outline(session_id, request_id)
                    if version is None:
                        raise
            db_session.refresh(version)
            db_session.expunge(version)
            return version

    @classmethod
    async def stream_chat(
        cls,
        *,
        session_factory: sessionmaker[Session],
        chat_context: dict[str, Any],
        message: str,
        request_id: str,
    ) -> AsyncIterator[tuple[str, Any]]:
        """逐 token 流式对话；若大纲更新则直接落库新版本，不自动修改角色基准表。"""

        project_id = int(chat_context["project_id"])
        session_id = int(chat_context["session_id"])
        thread_id = str(chat_context["thread_id"])
        current_outline = str(chat_context["current_outline"])
        current_characters = list(chat_context.get("current_characters") or [])
        llm_config: LLMConfigInput = chat_context["llm_config"]
        output_language = coerce_resolved_output_language(chat_context.get("output_language"))

        def _previous_result():
            with session_factory() as db:
                previous = ComicRepository(db).saved_outline(session_id, request_id)
                if previous is not None:
                    db.expunge(previous)
                return previous

        previous = await asyncio.to_thread(_previous_result)
        if previous is not None:
            yield ("outline_saved", previous)
            yield ("done", {"thread_id": thread_id, "outline": previous})
            return

        saved = False
        pending_outline: str | None = None
        pending_ask: dict[str, Any] | None = None
        agent_ref: Any = None
        effective_message = str(chat_context.get("effective_message") or message)

        async def _persist_outline(outline_text: str) -> OutlineVersion:
            nonlocal saved
            with anyio.CancelScope(shield=True):
                version = await asyncio.to_thread(
                    cls._save_ai_outline_in_new_session,
                    session_factory,
                    project_id=project_id,
                    session_id=session_id,
                    content=outline_text,
                    request_id=request_id,
                )
                saved = True
                return version

        try:
            async with OutlineAgent(
                llm_config=llm_config,
                output_language=output_language,
            ) as agent:
                agent_ref = agent
                async for token in agent.chat(
                    thread_id=thread_id,
                    user_message=effective_message,
                    current_outline=current_outline,
                    current_characters=current_characters,
                    output_language=output_language,
                ):
                    yield ("token", {"text": token})
                pending_outline = agent.consume_updated_outline()
                consume_ask = getattr(agent, "consume_ask_user", None)
                pending_ask = consume_ask() if callable(consume_ask) else None

            saved_version: OutlineVersion | None = None
            if pending_outline and pending_outline.strip():
                saved_version = await _persist_outline(pending_outline.strip())
                yield ("outline_saved", saved_version)
            if pending_ask is not None:
                yield ("ask_user", pending_ask)

            yield (
                "done",
                {
                    "thread_id": thread_id,
                    "outline": saved_version,
                    "ask_user": pending_ask,
                },
            )
        finally:
            if not saved:
                if pending_outline is None and agent_ref is not None:
                    pending_outline = agent_ref.consume_updated_outline()
                if pending_outline and pending_outline.strip():
                    try:
                        await _persist_outline(pending_outline.strip())
                    except Exception:  # noqa: BLE001
                        logger.exception(
                            "Failed to persist AI outline during stream cleanup thread_id=%s",
                            thread_id,
                        )

    # ------------------------------------------------------------------
    # 大纲版本 CRUD / 人工编辑 / 激活 / 确认
    # ------------------------------------------------------------------

    def list_outline_versions(self, *, project_id: int) -> list[OutlineVersion]:
        self._get_project(project_id)
        return self.repository.list_outline_versions(project_id)

    def get_current_outline(self, *, project_id: int) -> str:
        active = self.repository.get_active_outline_version_for_project(project_id)
        if active is not None:
            return active.content
        versions = self.repository.list_outline_versions(project_id)
        return versions[0].content if versions else ""

    def create_manual_outline_version(
        self,
        *,
        project_id: int,
        content: str,
        confirm: bool = False,
    ) -> OutlineVersion:
        self._get_project(project_id)
        cleaned = content.strip()
        if not cleaned:
            raise AppError("outline.empty", status_code=422)
        version = self.repository.create_outline_version(
            project_id=project_id,
            content=cleaned,
            source=EntitySource.MANUAL,
        )
        if confirm:
            version = self.repository.confirm_outline_version(version.id)
        return version

    def update_outline_version(
        self,
        *,
        outline_version_id: int,
        content: str,
        save_as_new: bool = False,
    ) -> OutlineVersion:
        """人工编辑大纲：已确认或已被剧本引用的版本自动生成新版本，未确认草稿支持原地保存。"""

        version = self.repository.get_outline_version(outline_version_id)
        if version is None:
            raise AppError("outline.version_not_found", status_code=404)
        cleaned = content.strip()
        if not cleaned:
            raise AppError("outline.empty", status_code=422)

        must_fork = (
            save_as_new
            or version.confirmed_at is not None
            or version.status != OutlineVersionStatus.ACTIVE
            or self.repository.is_outline_version_referenced(version.id)
        )
        if must_fork:
            return self.repository.create_outline_version(
                project_id=version.project_id,
                session_id=version.session_id,
                content=cleaned,
                source=EntitySource.MANUAL,
            )
        return self.repository.update_outline_version_content(
            outline_version_id=version.id,
            content=cleaned,
            source=EntitySource.MANUAL,
        )

    def activate_outline_version(self, *, outline_version_id: int) -> OutlineVersion:
        version = self.repository.get_outline_version(outline_version_id)
        if version is None:
            raise AppError("outline.version_not_found", status_code=404)
        return self.repository.activate_outline_version(outline_version_id)

    def confirm_outline_version(self, *, outline_version_id: int) -> OutlineVersion:
        version = self.repository.get_outline_version(outline_version_id)
        if version is None:
            raise AppError("outline.version_not_found", status_code=404)
        if not version.content.strip():
            raise AppError("outline.empty", status_code=422)
        if version.status != OutlineVersionStatus.ACTIVE:
            self.repository.activate_outline_version(outline_version_id, commit=False)
        return self.repository.confirm_outline_version(outline_version_id)

    # ------------------------------------------------------------------
    # 项目级角色基准 CRUD
    # ------------------------------------------------------------------

    def list_project_characters(
        self, *, project_id: int, include_archived: bool = False
    ) -> list[ProjectCharacter]:
        self._get_project(project_id)
        return self.repository.list_project_characters(
            project_id, include_archived=include_archived
        )

    def create_project_character(
        self,
        *,
        project_id: int,
        name: str,
        appearance: str,
        character_key: str | None = None,
        role: str = "",
        background: str = "",
        default_hairstyle: str = "",
        default_clothing: str = "",
        default_accessories: str = "",
        default_color_palette: str = "",
        visual_type: CharacterVisualType = CharacterVisualType.STYLIZED_HUMAN,
    ) -> ProjectCharacter:
        self._get_project(project_id)
        cleaned_name = name.strip()
        cleaned_appearance = appearance.strip()
        if not cleaned_name or not cleaned_appearance:
            raise AppError("outline.character_invalid", status_code=422)

        resolved_key = self._resolve_new_character_key(
            project_id=project_id,
            requested_key=character_key,
            name=cleaned_name,
        )
        return self.repository.create_project_character(
            project_id=project_id,
            character_key=resolved_key,
            name=cleaned_name,
            role=role.strip(),
            background=background.strip(),
            appearance=cleaned_appearance,
            default_hairstyle=default_hairstyle.strip(),
            default_clothing=default_clothing.strip(),
            default_accessories=default_accessories.strip(),
            default_color_palette=default_color_palette.strip(),
            visual_type=visual_type,
            source=EntitySource.MANUAL,
        )

    def update_project_character(
        self,
        *,
        character_id: int,
        updates: dict[str, Any],
    ) -> ProjectCharacter:
        character = self.repository.get_project_character(character_id)
        if character is None:
            raise AppError("outline.character_not_found", status_code=404)

        values: dict[str, Any] = {}
        for field_name in CHARACTER_EDITABLE_FIELDS:
            if field_name in updates and updates[field_name] is not None:
                cleaned = str(updates[field_name]).strip()
                if field_name in ("name", "appearance") and not cleaned:
                    raise AppError("outline.character_invalid", status_code=422)
                values[field_name] = cleaned
        if "visual_type" in updates and updates["visual_type"] is not None:
            values["visual_type"] = CharacterVisualType(updates["visual_type"])
        if "status" in updates and updates["status"] is not None:
            values["status"] = EntityLifecycleStatus(updates["status"])
        if values:
            values["source"] = EntitySource.MANUAL
        return self.repository.update_project_character(character_id, values=values)

    def get_project_character_usage(self, *, character_id: int) -> dict[str, Any]:
        character = self.repository.get_project_character(character_id)
        if character is None:
            raise AppError("outline.character_not_found", status_code=404)
        return self.repository.get_project_character_usage(character_id)

    def delete_project_character(self, *, character_id: int) -> None:
        character = self.repository.get_project_character(character_id)
        if character is None:
            raise AppError("outline.character_not_found", status_code=404)
        usage = self.repository.get_project_character_usage(character_id)
        if usage["binding_count"] > 0:
            raise AppError(
                "outline.character_in_use",
                status_code=409,
                params={
                    "binding_count": usage["binding_count"],
                    "script_titles": [item["title"] for item in usage["scripts"]],
                },
            )
        self.repository.delete_project_character(character_id)

    # ------------------------------------------------------------------
    # 显式大纲角色提取与 Diff 人工确认合并
    # ------------------------------------------------------------------

    def submit_character_extraction(
        self,
        *,
        project_id: int,
        outline_version_id: int | None = None,
        output_language: AIOutputLanguage | str | None = None,
        ui_locale: str | None = None,
    ) -> BackgroundJob:
        """显式提交大纲角色提取后台 Job；不改动当前角色表，提取结果落入待审草案。"""

        self._get_project(project_id)
        if outline_version_id is not None:
            version = self.repository.get_outline_version(outline_version_id)
            if version is None or version.project_id != project_id:
                raise AppError("outline.version_not_found", status_code=404)
        else:
            version = self.repository.get_active_outline_version_for_project(project_id)
            if version is None:
                raise AppError("outline.empty", status_code=400)
        if not version.content.strip():
            raise AppError("outline.empty", status_code=400)

        active_key = make_character_extraction_active_key(project_id)
        job_repo = JobRepository(self.repository.session)
        active_job = job_repo.get_active_job_by_key(active_key)
        if active_job is not None:
            raise AppError(
                "job.already_active",
                status_code=409,
                params=active_job_error_params(active_job),
            )

        # 校验 LLM 可用性并冻结非敏感配置 ID 与输出语言。
        get_active_chat_config_snapshot(self.repository, thinking_enabled=False)
        active_llm = self.repository.get_active_llm_config()
        resolved_language = resolve_app_output_language(
            self.repository,
            requested=output_language,
            ui_locale=ui_locale,
        )
        return job_repo.create_job(
            kind=JobKind.CHARACTER_EXTRACTION,
            lane=JobLane.LLM,
            project_id=project_id,
            target_type=JobTargetType.COMIC_PROJECT.value,
            target_id=project_id,
            active_key=active_key,
            params={
                "project_id": project_id,
                "outline_version_id": version.id,
                "outline": version.content,
                "llm_config_id": active_llm.id if active_llm is not None else None,
                "output_language": resolved_language.value,
            },
            commit=True,
        )

    def load_extraction_inputs(
        self, *, project_id: int, llm_config_id: int | None = None
    ) -> dict[str, Any]:
        self._get_project(project_id)
        existing_characters = [
            self.character_to_payload(item)
            for item in self.repository.list_project_characters(project_id)
        ]
        llm_config: LLMConfigInput | None = None
        if llm_config_id is not None:
            config = self.repository.get_llm_config(int(llm_config_id))
            if config is not None:
                llm_config = build_llm_config_input(config, thinking_enabled=False)
        if llm_config is None:
            llm_config = get_active_chat_config_snapshot(
                self.repository,
                thinking_enabled=False,
                read_only=True,
            )
        return {
            "project_id": project_id,
            "existing_characters": existing_characters,
            "llm_config": llm_config,
        }

    @classmethod
    async def extract_characters_from_outline(
        cls,
        *,
        outline: str,
        existing_characters: list[dict[str, Any]],
        llm_config: LLMConfigInput,
        output_language: ResolvedOutputLanguage | str = ResolvedOutputLanguage.CHINESE,
    ) -> list[dict[str, Any]]:
        agent = OutlineCharacterAgent(
            llm_config=llm_config,
            output_language=output_language,
        )
        try:
            raw_characters = await agent.generate_characters(
                outline=outline,
                previous_characters=existing_characters,
                user_message="",
            )
            return [
                cls._normalize_character_payload(item) for item in raw_characters
            ]
        except ValueError as exc:
            raise AppError("outline.characters_invalid", status_code=502) from exc

    def save_extraction_proposal(
        self,
        *,
        project_id: int,
        outline_version_id: int | None,
        job_id: int | None,
        extracted_characters: list[dict[str, Any]],
        commit: bool = True,
    ) -> CharacterExtractionProposal:
        return self.repository.create_character_extraction_proposal(
            project_id=project_id,
            outline_version_id=outline_version_id,
            job_id=job_id,
            extracted_characters=extracted_characters,
            commit=commit,
        )

    def get_pending_extraction(
        self, *, project_id: int
    ) -> tuple[CharacterExtractionProposal | None, list[ProjectCharacter]]:
        self._get_project(project_id)
        proposal = self.repository.get_pending_character_extraction_proposal(project_id)
        characters = self.repository.list_project_characters(project_id)
        return proposal, characters

    def get_extraction_proposal(
        self, *, proposal_id: int
    ) -> tuple[CharacterExtractionProposal, list[ProjectCharacter]]:
        proposal = self.repository.get_character_extraction_proposal(proposal_id)
        if proposal is None:
            raise AppError("outline.extraction_not_found", status_code=404)
        characters = self.repository.list_project_characters(proposal.project_id)
        return proposal, characters

    def apply_character_extraction(
        self,
        *,
        proposal_id: int,
        upserts: list[dict[str, Any]],
        archive_character_ids: list[int],
    ) -> tuple[CharacterExtractionProposal, list[ProjectCharacter]]:
        """单事务应用人工审阅并编辑后的角色 Diff 合并决策。"""

        proposal = self.repository.get_character_extraction_proposal(proposal_id)
        if proposal is None:
            raise AppError("outline.extraction_not_found", status_code=404)
        if proposal.status != CharacterExtractionProposalStatus.PENDING:
            raise AppError("outline.extraction_state_invalid", status_code=409)

        project_id = proposal.project_id
        seen_keys: set[str] = set()
        for item in upserts:
            normalized = self._normalize_character_payload(item)
            key = normalized["character_key"]
            if key in seen_keys:
                raise AppError("outline.character_key_duplicate", status_code=422)
            seen_keys.add(key)

            existing_id = item.get("existing_character_id")
            target: ProjectCharacter | None = None
            if existing_id is not None:
                target = self.repository.get_project_character(int(existing_id))
                if target is None or target.project_id != project_id:
                    raise AppError("outline.character_not_found", status_code=404)
            else:
                target = self.repository.get_project_character_by_key(
                    project_id=project_id, character_key=key
                )

            if target is not None:
                update_values: dict[str, Any] = {
                    field: normalized[field] for field in CHARACTER_EDITABLE_FIELDS
                }
                update_values["status"] = EntityLifecycleStatus.ACTIVE
                if item.get("visual_type") is not None:
                    update_values["visual_type"] = CharacterVisualType(
                        item["visual_type"]
                    )
                self.repository.update_project_character(
                    target.id, values=update_values, commit=False
                )
            else:
                visual_type = (
                    CharacterVisualType(item["visual_type"])
                    if item.get("visual_type") is not None
                    else CharacterVisualType.STYLIZED_HUMAN
                )
                self.repository.create_project_character(
                    project_id=project_id,
                    character_key=key,
                    name=normalized["name"],
                    role=normalized["role"],
                    background=normalized["background"],
                    appearance=normalized["appearance"],
                    default_hairstyle=normalized["default_hairstyle"],
                    default_clothing=normalized["default_clothing"],
                    default_accessories=normalized["default_accessories"],
                    default_color_palette=normalized["default_color_palette"],
                    visual_type=visual_type,
                    source=EntitySource.AI,
                    commit=False,
                )

        for char_id in set(archive_character_ids):
            target = self.repository.get_project_character(int(char_id))
            if target is None or target.project_id != project_id:
                raise AppError("outline.character_not_found", status_code=404)
            self.repository.update_project_character(
                target.id,
                values={"status": EntityLifecycleStatus.ARCHIVED},
                commit=False,
            )

        self.repository.update_character_extraction_proposal_status(
            proposal.id,
            CharacterExtractionProposalStatus.APPLIED,
            commit=False,
        )
        self.repository.commit()
        refreshed_proposal = self.repository.get_character_extraction_proposal(proposal.id)
        characters = self.repository.list_project_characters(project_id)
        return refreshed_proposal, characters  # type: ignore[return-value]

    def discard_character_extraction(
        self, *, proposal_id: int
    ) -> tuple[CharacterExtractionProposal, list[ProjectCharacter]]:
        proposal = self.repository.get_character_extraction_proposal(proposal_id)
        if proposal is None:
            raise AppError("outline.extraction_not_found", status_code=404)
        if proposal.status != CharacterExtractionProposalStatus.PENDING:
            raise AppError("outline.extraction_state_invalid", status_code=409)
        updated = self.repository.update_character_extraction_proposal_status(
            proposal.id,
            CharacterExtractionProposalStatus.DISCARDED,
        )
        characters = self.repository.list_project_characters(proposal.project_id)
        return updated, characters

    # ------------------------------------------------------------------
    # 辅助方法
    # ------------------------------------------------------------------

    def _get_project(self, project_id: int) -> ComicProject:
        project = self.repository.get_project(project_id)
        if project is None:
            raise AppError("project.not_found", status_code=404)
        return project

    def _resolve_new_character_key(
        self,
        *,
        project_id: int,
        requested_key: str | None,
        name: str,
    ) -> str:
        if requested_key and requested_key.strip():
            key = requested_key.strip()
            if self.repository.get_project_character_by_key(
                project_id=project_id, character_key=key
            ):
                raise AppError("outline.character_key_exists", status_code=409)
            return key
        base = _KEY_CLEAN_RE.sub("_", name.lower()).strip("_")[:64] or "char"
        candidate = base
        while self.repository.get_project_character_by_key(
            project_id=project_id, character_key=candidate
        ):
            candidate = f"{base}_{uuid4().hex[:6]}"
        return candidate

    @staticmethod
    def character_to_payload(character: ProjectCharacter) -> dict[str, Any]:
        return {
            "id": character.id,
            "project_id": character.project_id,
            "character_key": character.character_key,
            "name": character.name,
            "role": character.role,
            "background": character.background,
            "appearance": character.appearance,
            "default_hairstyle": character.default_hairstyle,
            "default_clothing": character.default_clothing,
            "default_accessories": character.default_accessories,
            "default_color_palette": character.default_color_palette,
            "visual_type": character.visual_type.value,
        }

    @staticmethod
    def _normalize_character_payload(raw_character: dict[str, Any]) -> dict[str, str]:
        payload = {
            "character_key": str(raw_character.get("character_key", "")).strip(),
            **{
                field: str(raw_character.get(field, "") or "").strip()
                for field in CHARACTER_EDITABLE_FIELDS
            },
        }
        for field_name in ("character_key", "name", "appearance"):
            if not payload[field_name]:
                raise ValueError(f"character missing required field: {field_name}")
        return payload
