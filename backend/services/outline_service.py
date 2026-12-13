"""大纲业务服务：负责会话管理、流式对话编排、大纲版本快照 Job 提交与角色提取落库。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import logging
from typing import Any
from uuid import uuid4

import anyio
from sqlalchemy.orm import Session, sessionmaker

from backend.agents.outline_agent import OutlineAgent
from backend.agents.outline_character_agent import OutlineCharacterAgent
from backend.i18n.errors import AppError
from backend.jobs.models import BackgroundJob
from backend.jobs.repository import JobRepository
from backend.jobs.runner import JobRuntime
from backend.llm_clients.factory import (
    LLMConfigInput,
    build_llm_config_input,
    get_active_chat_config_snapshot,
)
from backend.models.comic import (
    ComicProject,
    ConversationSession,
    OutlineCharacter,
    OutlineVersion,
)
from backend.models.enums import (
    AIOutputLanguage,
    JobKind,
    JobLane,
    JobTargetType,
    OutlineVersionStatus,
    ResolvedOutputLanguage,
    SessionPurpose,
)
from backend.repositories.comic_repository import ComicRepository
from backend.utils.output_language import (
    coerce_resolved_output_language,
    resolve_app_output_language,
)


logger = logging.getLogger(__name__)


class OutlineService:
    """大纲业务服务，负责会话创建、大纲流式对话编排、版本读取与后台快照提交。"""

    def __init__(self, repository: ComicRepository):
        """注入 Repository，保持大纲业务流程和数据库实现解耦。"""

        self.repository = repository

    def create_outline_session(self, *, project_id: int) -> ConversationSession:
        """为项目创建大纲业务会话，并生成 LangGraph 使用的 thread_id。"""

        self._get_project(project_id)
        return self.repository.create_session(
            project_id=project_id,
            thread_id=str(uuid4()),
            purpose=SessionPurpose.OUTLINE,
        )

    def get_or_create_outline_session(self, *, project_id: int) -> ConversationSession:
        """复用项目最近的大纲会话；没有会话时再创建新的会话。"""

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
        """通过 OutlineAgent 的 checkpointer 工厂恢复大纲会话历史消息。"""

        return await OutlineAgent.load_conversation_messages(thread_id=thread_id)

    def list_outline_versions(self, *, session_id: int) -> list[OutlineVersion]:
        """读取某个会话下保留的大纲版本，供前端刷新后恢复右侧快照。"""

        return self.repository.list_outline_versions(session_id)

    def list_outline_characters(self, *, outline_version_id: int) -> list[OutlineCharacter]:
        """读取某个大纲版本下的角色基准设定。"""

        return self.repository.list_outline_characters(outline_version_id)

    def get_current_outline(self, *, session_id: int) -> str:
        """读取当前 active 大纲文本；没有版本时返回空字符串。"""

        versions = self.repository.list_outline_versions(session_id)
        for version in reversed(versions):
            if version.status == OutlineVersionStatus.ACTIVE:
                return version.content
        return versions[-1].content if versions else ""

    def prepare_chat_context(
        self,
        *,
        thread_id: str,
        output_language: AIOutputLanguage | str | None = None,
        ui_locale: str | None = None,
    ) -> dict[str, Any]:
        """同步校验会话并冻结流式对话所需的上下文、输出语言与模型配置快照，绝不在流式对话期间持有 Session。"""

        session = self.repository.get_session_by_thread_id(thread_id)
        if session is None:
            raise AppError("session.not_found", status_code=404)
        if session.purpose != SessionPurpose.OUTLINE:
            raise AppError("outline.session_invalid", status_code=400)
        if (
            JobRepository(self.repository.session).get_active_job(
                JobTargetType.CONVERSATION_SESSION.value,
                session.id,
            )
            is not None
        ):
            raise AppError(
                code="job.already_active",
                status_code=409,
                debug_message=f"Active outline_snapshot job already exists for session {session.id}",
            )

        current_outline = self.get_current_outline(session_id=session.id)
        llm_config = get_active_chat_config_snapshot(self.repository, thinking_enabled=True)
        active_llm = self.repository.get_active_llm_config()
        resolved_language = resolve_app_output_language(
            self.repository,
            requested=output_language,
            ui_locale=ui_locale,
        )
        return {
            "session_id": session.id,
            "project_id": session.project_id,
            "thread_id": session.thread_id,
            "current_outline": current_outline,
            "llm_config": llm_config,
            "llm_config_id": active_llm.id if active_llm is not None else None,
            "output_language": resolved_language.value,
        }

    def submit_outline_snapshot(
        self,
        *,
        thread_id: str,
        outline: str,
        user_message: str = "",
        llm_config_id: int | None = None,
        output_language: ResolvedOutputLanguage | str | None = None,
    ) -> BackgroundJob:
        """单事务提交 llm 通道的 outline_snapshot 后台 Job；参数快照不含 API Key。"""

        session = self.repository.get_session_by_thread_id(thread_id)
        if session is None:
            raise AppError("session.not_found", status_code=404)
        if session.purpose != SessionPurpose.OUTLINE:
            raise AppError("outline.session_invalid", status_code=400)

        resolved_config_id = llm_config_id
        if resolved_config_id is None:
            active_llm = self.repository.get_active_llm_config()
            resolved_config_id = active_llm.id if active_llm is not None else None
        resolved_language = (
            coerce_resolved_output_language(output_language)
            if output_language is not None
            else resolve_app_output_language(self.repository)
        )

        job_repo = JobRepository(self.repository.session)
        return job_repo.create_job(
            kind=JobKind.OUTLINE_SNAPSHOT,
            lane=JobLane.LLM,
            project_id=session.project_id,
            target_type=JobTargetType.CONVERSATION_SESSION.value,
            target_id=session.id,
            params={
                "session_id": session.id,
                "project_id": session.project_id,
                "thread_id": session.thread_id,
                "outline": outline,
                "user_message": user_message,
                "llm_config_id": resolved_config_id,
                "output_language": resolved_language.value,
            },
            commit=True,
        )

    @staticmethod
    def _submit_snapshot_in_new_session(
        session_factory: sessionmaker[Session],
        *,
        thread_id: str,
        outline: str,
        user_message: str,
        llm_config_id: int | None,
        output_language: str | None = None,
    ) -> BackgroundJob:
        """使用独立短会话提交大纲快照 Job，并分离标量对象供上层序列化。"""

        with session_factory() as db_session:
            service = OutlineService(ComicRepository(db_session))
            job = service.submit_outline_snapshot(
                thread_id=thread_id,
                outline=outline,
                user_message=user_message,
                llm_config_id=llm_config_id,
                output_language=output_language,
            )
            db_session.refresh(job)
            db_session.expunge(job)
            return job

    @classmethod
    async def stream_chat(
        cls,
        *,
        session_factory: sessionmaker[Session],
        chat_context: dict[str, Any],
        message: str,
        runtime: JobRuntime | None = None,
    ) -> AsyncIterator[tuple[str, Any]]:
        """执行逐 token 交互式大纲对话；若本轮更新了大纲则入队 outline_snapshot 后台 Job。"""

        thread_id = str(chat_context["thread_id"])
        current_outline = str(chat_context["current_outline"])
        llm_config: LLMConfigInput = chat_context["llm_config"]
        llm_config_id: int | None = chat_context.get("llm_config_id")
        output_language = coerce_resolved_output_language(chat_context.get("output_language"))

        enqueued = False
        pending_outline: str | None = None
        agent_ref: Any = None

        async def _enqueue_snapshot(outline_text: str) -> BackgroundJob:
            nonlocal enqueued
            # sse_starlette 断连时会取消 anyio.CancelScope；必须用 shield 保护短会话落库与唤醒。
            with anyio.CancelScope(shield=True):
                job = await asyncio.to_thread(
                    cls._submit_snapshot_in_new_session,
                    session_factory,
                    thread_id=thread_id,
                    outline=outline_text,
                    user_message=message,
                    llm_config_id=llm_config_id,
                    output_language=output_language.value,
                )
                enqueued = True
                if runtime is not None:
                    runtime.wake_lane(JobLane.LLM)
                return job

        try:
            async with OutlineAgent(
                llm_config=llm_config,
                output_language=output_language,
            ) as agent:
                agent_ref = agent
                async for token in agent.chat(
                    thread_id=thread_id,
                    user_message=message,
                    current_outline=current_outline,
                    output_language=output_language,
                ):
                    yield ("token", {"text": token})
                pending_outline = agent.consume_updated_outline()

            snapshot_job: BackgroundJob | None = None
            if pending_outline:
                snapshot_job = await _enqueue_snapshot(pending_outline)
                yield ("snapshot_job", snapshot_job)

            yield ("done", {"thread_id": thread_id, "snapshot_job": snapshot_job})
        finally:
            # 若工具已产出新大纲而客户端在流结束前断开，仍要把快照 Job 落库并唤醒 llm 通道完成保存。
            if not enqueued:
                if pending_outline is None and agent_ref is not None:
                    pending_outline = agent_ref.consume_updated_outline()
                if pending_outline:
                    try:
                        await _enqueue_snapshot(pending_outline)
                    except Exception:  # noqa: BLE001 - 断连兜底异常只记日志，不覆盖调用方取消信号
                        logger.exception(
                            "Failed to enqueue outline_snapshot job during stream cleanup thread_id=%s",
                            thread_id,
                        )

    def save_outline_snapshot(self, *, thread_id: str, outline: str) -> OutlineVersion:
        """把本轮对话生成的大纲快照保存为新的 active 版本。"""

        session = self.repository.get_session_by_thread_id(thread_id)
        if session is None:
            raise ValueError(f"Session not found: {thread_id}")
        if session.purpose != SessionPurpose.OUTLINE:
            raise ValueError(f"Session is not an outline session: {thread_id}")

        return self.repository.create_outline_version(
            session_id=session.id,
            content=outline,
        )

    def load_snapshot_extraction_inputs(
        self,
        *,
        session_id: int,
        llm_config_id: int | None = None,
    ) -> dict[str, Any]:
        """在短会话内读取历史最近版本角色与模型配置快照，供后台快照提取使用。"""

        session = self.repository.get_session(session_id)
        if session is None:
            raise AppError("session.not_found", status_code=404)
        if session.purpose != SessionPurpose.OUTLINE:
            raise AppError("outline.session_invalid", status_code=400)

        previous_characters = []
        versions = self.repository.list_outline_versions(session.id)
        if versions:
            # 最近版本没有角色也是合法结果，不能回退到更旧版本复活已移除的角色。
            version = versions[-1]
            previous_characters = [
                self.outline_character_to_payload(character)
                for character in self.repository.list_outline_characters(version.id)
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
            "session_id": session.id,
            "project_id": session.project_id,
            "thread_id": session.thread_id,
            "previous_characters": previous_characters,
            "llm_config": llm_config,
        }

    @classmethod
    async def extract_outline_characters(
        cls,
        *,
        outline: str,
        previous_characters: list[dict[str, Any]],
        user_message: str = "",
        llm_config: LLMConfigInput,
        output_language: ResolvedOutputLanguage | str = ResolvedOutputLanguage.CHINESE,
    ) -> list[dict[str, Any]]:
        """在无数据库事务状态下执行角色分类提取与规范化；模型配置错误保持原错误类型。"""

        # 模型配置错误仍由已有错误映射处理，不能伪装成角色分类失败。
        agent = OutlineCharacterAgent(
            llm_config=llm_config,
            output_language=output_language,
        )
        try:
            characters = await agent.generate_characters(
                outline=outline,
                previous_characters=previous_characters,
                user_message=user_message,
            )
            return [
                cls._normalize_outline_character_payload(character)
                for character in characters
            ]
        except ValueError as exc:
            raise AppError("outline.characters_invalid", status_code=502) from exc

    def persist_outline_snapshot(
        self,
        *,
        session_id: int,
        outline: str,
        characters: list[dict[str, Any]],
    ) -> OutlineVersion:
        """在单事务内保存新的活动大纲版本及其角色基准设定。"""

        session = self.repository.get_session(session_id)
        if session is None:
            raise AppError("session.not_found", status_code=404)
        if session.purpose != SessionPurpose.OUTLINE:
            raise AppError("outline.session_invalid", status_code=400)
        return self.repository.create_outline_version(
            session_id=session.id,
            content=outline,
            characters=characters,
        )

    async def generate_and_save_outline_snapshot(
        self,
        *,
        thread_id: str,
        outline: str,
        user_message: str = "",
        output_language: ResolvedOutputLanguage | str | None = None,
    ) -> OutlineVersion:
        """角色提取通过后才切换活动大纲，失败不留下空角色版本。"""

        session = self.repository.get_session_by_thread_id(thread_id)
        if session is None:
            raise AppError("session.not_found", status_code=404)
        if session.purpose != SessionPurpose.OUTLINE:
            raise AppError("outline.session_invalid")

        previous_characters = []
        versions = self.repository.list_outline_versions(session.id)
        if versions:
            # 最近版本没有角色也是合法结果，不能回退到更旧版本复活已移除的角色。
            version = versions[-1]
            previous_characters = [
                self.outline_character_to_payload(character)
                for character in self.repository.list_outline_characters(version.id)
            ]

        llm_config = get_active_chat_config_snapshot(self.repository, thinking_enabled=False)
        resolved_language = (
            coerce_resolved_output_language(output_language)
            if output_language is not None
            else resolve_app_output_language(self.repository)
        )
        normalized = await self.extract_outline_characters(
            outline=outline,
            previous_characters=previous_characters,
            user_message=user_message,
            llm_config=llm_config,
            output_language=resolved_language,
        )

        return self.repository.create_outline_version(
            session_id=session.id,
            content=outline,
            characters=normalized,
        )

    def confirm_outline_version(self, *, outline_version_id: int) -> OutlineVersion:
        """确认大纲版本及其角色基准设定。"""

        outline_version = self.repository.get_outline_version(outline_version_id)
        if outline_version is None:
            raise ValueError(f"OutlineVersion not found: {outline_version_id}")
        return self.repository.confirm_outline_version(outline_version_id)

    def _get_project(self, project_id: int) -> ComicProject:
        """校验项目存在；大纲会话必须挂在已有项目下。"""

        project = self.repository.get_project(project_id)
        if project is None:
            raise ValueError(f"ComicProject not found: {project_id}")
        return project

    @staticmethod
    def outline_character_to_payload(character: OutlineCharacter) -> dict:
        """把大纲角色基准设定转成 Agent/API 共用字典。"""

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
    def _normalize_outline_character_payload(raw_character: dict) -> dict:
        """规范化大纲角色基准设定，避免空 key 或空名称进入数据库。"""

        payload = {
            "character_key": str(raw_character.get("character_key", "")).strip(),
            "name": str(raw_character.get("name", "")).strip(),
            "role": str(raw_character.get("role", "")).strip(),
            "background": str(raw_character.get("background", "")).strip(),
            "appearance": str(raw_character.get("appearance", "")).strip(),
            "negative_constraints": str(raw_character.get("negative_constraints", "")).strip(),
            "default_hairstyle": str(raw_character.get("default_hairstyle", "")).strip(),
            "default_clothing": str(raw_character.get("default_clothing", "")).strip(),
            "default_accessories": str(raw_character.get("default_accessories", "")).strip(),
            "default_color_palette": str(raw_character.get("default_color_palette", "")).strip(),
        }
        for field_name in ("character_key", "name", "appearance"):
            if not payload[field_name]:
                raise ValueError(f"outline character missing required field: {field_name}")
        return payload
