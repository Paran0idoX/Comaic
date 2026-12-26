"""漫画核心数据访问层：负责项目、全局设置、大纲、项目角色、剧本规划、页面与出图任务 CRUD。"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as SqlAlchemySession, defer, selectinload

from backend.i18n.errors import AppError
from backend.repositories.drawing_repository import DrawingRepository
from backend.models.comic import (
    AuthorDecision,
    DrawingVersion,
    VersionPage,
    AppSettings,
    CharacterExtractionProposal,
    ComicImage,
    ComicPage,
    ComicProject,
    ComicScript,
    ConversationSession,
    GenerationRun,
    GenerationTask,
    ImageGenerationToolPreset,
    ImagePromptPreset,
    ImageSpec,
    LLMConfig,
    OutlineVersion,
    ProjectCharacter,
    ProjectScene,
    ReferenceGenerationTask,
    ScriptSection,
    ScriptSectionCharacter,
)
from backend.models.enums import (
    DecisionState,
    AIOutputLanguage,
    CharacterExtractionProposalStatus,
    CharacterVisualType,
    ComicPageStatus,
    EntityLifecycleStatus,
    EntitySource,
    GenerationTaskKind,
    GenerationTaskStatus,
    ImageGenerationProvider,
    ImagePromptPresetKind,
    ImagePromptType,
    LLMProvider,
    OutlineVersionStatus,
    PageScriptReviewStatus,
    PageScriptSource,
    ScriptPlanStatus,
    ScriptSectionWritingStatus,
    SeedStrategy,
    SessionPurpose,
    SystemPromptKey,
)
from backend.models.time import utc_now


KEEP_EXISTING_VALUE = object()

CHARACTER_EDITABLE_FIELDS = (
    "name",
    "role",
    "background",
    "appearance",
    "default_hairstyle",
    "default_clothing",
    "default_accessories",
    "default_color_palette",
)


class ComicRepository:
    """漫画项目与全局设置的数据访问层，只负责数据库读写。"""

    def __init__(self, session: SqlAlchemySession):
        self.session = session

    # ------------------------------------------------------------------
    # 项目
    # ------------------------------------------------------------------

    def create_project(self, *, title: str) -> ComicProject:
        project = ComicProject(title=title)
        self.session.add(project)
        self.session.commit()
        self.session.refresh(project)
        return project

    def get_project(self, project_id: int) -> ComicProject | None:
        return self.session.get(ComicProject, project_id)

    def list_projects(self) -> list[ComicProject]:
        statement = select(ComicProject).where(
            ~ComicProject.id.in_(select(DrawingVersion.render_project_id))
        ).order_by(ComicProject.updated_at.desc())
        return list(self.session.scalars(statement))

    def update_project(self, *, project_id: int, title: str) -> ComicProject:
        project = self.session.get(ComicProject, project_id)
        if project is None:
            raise ValueError(f"ComicProject not found: {project_id}")
        project.title = title
        self.session.commit()
        self.session.refresh(project)
        return project

    def delete_project(self, project_id: int) -> None:
        project = self.session.get(ComicProject, project_id)
        if project is None:
            raise ValueError(f"ComicProject not found: {project_id}")
        DrawingRepository(self.session).delete_projections([
            item.id for item in project.scripts
        ])
        self.session.delete(project)
        self.session.commit()

    # ------------------------------------------------------------------
    # 全局 LLM / AppSettings / SystemPrompt 配置
    # ------------------------------------------------------------------

    def get_active_llm_config(self) -> LLMConfig | None:
        statement = (
            select(LLMConfig)
            .where(LLMConfig.is_active.is_(True))
            .order_by(LLMConfig.updated_at.desc(), LLMConfig.id.desc())
            .limit(1)
        )
        return self.session.scalar(statement)

    def get_llm_config(self, config_id: int) -> LLMConfig | None:
        return self.session.get(LLMConfig, config_id)

    def list_llm_configs(self) -> list[LLMConfig]:
        statement = select(LLMConfig).order_by(
            LLMConfig.is_active.desc(),
            LLMConfig.updated_at.desc(),
            LLMConfig.id.desc(),
        )
        return list(self.session.scalars(statement))

    def create_llm_config(
        self,
        *,
        name: str,
        provider: LLMProvider,
        base_url: str,
        model_names: list[str],
        default_model: str,
        api_key: str | None,
        is_active: bool = True,
        model_system_prompt_defaults: dict[str, str] | None = None,
    ) -> LLMConfig:
        if is_active:
            self._deactivate_llm_configs()
        config = LLMConfig(
            name=name,
            provider=provider,
            base_url=base_url,
            model_names=list(model_names),
            model_system_prompt_defaults=(
                dict(model_system_prompt_defaults)
                if model_system_prompt_defaults is not None
                else None
            ),
            default_model=default_model,
            api_key=api_key,
            is_active=is_active,
        )
        self.session.add(config)
        self.session.commit()
        self.session.refresh(config)
        return config

    def update_llm_config(
        self,
        *,
        config_id: int,
        name: str,
        provider: LLMProvider,
        base_url: str,
        model_names: list[str],
        default_model: str,
        api_key: str | None | object,
        clear_api_key: bool = False,
        model_system_prompt_defaults: dict[str, str] | None = None,
    ) -> LLMConfig:
        config = self.session.get(LLMConfig, config_id)
        if config is None:
            raise ValueError(f"LLMConfig not found: {config_id}")
        config.name = name
        config.provider = provider
        config.base_url = base_url
        config.model_names = list(model_names)
        if model_system_prompt_defaults is not None:
            config.model_system_prompt_defaults = dict(model_system_prompt_defaults)
        config.default_model = default_model
        if clear_api_key:
            config.api_key = None
        elif api_key is not KEEP_EXISTING_VALUE:
            config.api_key = str(api_key) if api_key is not None else None
        self.session.commit()
        self.session.refresh(config)
        return config

    def activate_llm_config(self, config_id: int) -> LLMConfig:
        config = self.session.get(LLMConfig, config_id)
        if config is None:
            raise ValueError(f"LLMConfig not found: {config_id}")
        self._deactivate_llm_configs()
        config.is_active = True
        self.session.commit()
        self.session.refresh(config)
        return config

    def delete_llm_config(self, config_id: int) -> None:
        configs = self.list_llm_configs()
        if len(configs) <= 1:
            raise ValueError("Cannot delete the last LLMConfig.")
        config = self.session.get(LLMConfig, config_id)
        if config is None:
            raise ValueError(f"LLMConfig not found: {config_id}")
        was_active = config.is_active
        self.session.delete(config)
        self.session.flush()
        if was_active:
            fallback = self.session.scalar(
                select(LLMConfig)
                .order_by(LLMConfig.updated_at.desc(), LLMConfig.id.desc())
                .limit(1)
            )
            if fallback is not None:
                fallback.is_active = True
        self.session.commit()

    def _deactivate_llm_configs(self) -> None:
        for config in self.session.scalars(
            select(LLMConfig).where(LLMConfig.is_active.is_(True))
        ):
            config.is_active = False

    def get_app_settings(self) -> AppSettings:
        settings = self.session.get(AppSettings, 1)
        if settings is None:
            settings = AppSettings(
                id=1,
                script_section_max_concurrency=10,
                ai_output_language=AIOutputLanguage.FOLLOW_UI,
            )
            self.session.add(settings)
            self.session.commit()
            self.session.refresh(settings)
        return settings

    def get_ai_output_language(self) -> AIOutputLanguage:
        value = self.session.scalar(
            select(AppSettings.ai_output_language).where(AppSettings.id == 1)
        )
        if isinstance(value, AIOutputLanguage):
            return value
        if isinstance(value, str) and value:
            try:
                return AIOutputLanguage(value)
            except ValueError:
                return AIOutputLanguage.FOLLOW_UI
        return AIOutputLanguage.FOLLOW_UI

    def update_app_settings(
        self,
        *,
        script_section_max_concurrency: int | None = None,
        ai_output_language: AIOutputLanguage | None = None,
    ) -> AppSettings:
        settings = self.get_app_settings()
        if script_section_max_concurrency is not None:
            settings.script_section_max_concurrency = script_section_max_concurrency
        if ai_output_language is not None:
            settings.ai_output_language = ai_output_language
        self.session.commit()
        self.session.refresh(settings)
        return settings

    def get_system_prompt_overrides(self) -> dict[str, str]:
        raw = self.session.scalar(
            select(AppSettings.system_prompts).where(AppSettings.id == 1)
        )
        return dict(raw or {})

    def get_system_prompt_content(
        self, key: SystemPromptKey, *, fallback: str | None = None
    ) -> str | None:
        values = self.get_system_prompt_overrides()
        if key.value in values:
            return values[key.value]
        if key == SystemPromptKey.SHOT_PLANNER and fallback is None:
            preset = self.session.scalar(
                select(ImagePromptPreset)
                .where(
                    ImagePromptPreset.kind
                    == ImagePromptPresetKind.SHOT_PLANNER_SYSTEM_PROMPT,
                    ImagePromptPreset.is_default.is_(True),
                )
                .order_by(ImagePromptPreset.id.desc())
                .limit(1)
            )
            if preset is not None:
                return preset.content
        return fallback

    def update_system_prompt(
        self,
        *,
        key: str,
        content: str | None,
        restore_shot_content: str | None = None,
    ) -> None:
        settings = self.get_app_settings()
        values = dict(settings.system_prompts or {})
        if content is None:
            values.pop(key, None)
        else:
            values[key] = content
        settings.system_prompts = values
        if restore_shot_content is not None:
            presets = self.session.scalars(
                select(ImagePromptPreset).where(
                    ImagePromptPreset.kind
                    == ImagePromptPresetKind.SHOT_PLANNER_SYSTEM_PROMPT,
                    ImagePromptPreset.is_default.is_(True),
                )
            )
            for preset in presets:
                preset.content = restore_shot_content
        self.session.commit()

    def update_model_system_prompt(
        self, *, config_id: int, model: str, content: str | None
    ) -> None:
        config = self.get_llm_config(config_id)
        if config is None:
            raise ValueError(f"LLMConfig not found: {config_id}")
        values = dict(config.model_system_prompts or {})
        if content is None:
            values.pop(model, None)
        else:
            values[model] = content
        config.model_system_prompts = values
        self.session.commit()

    # ------------------------------------------------------------------
    # 对话会话与大纲版本
    # ------------------------------------------------------------------

    def create_session(
        self,
        *,
        project_id: int,
        thread_id: str,
        purpose: SessionPurpose,
    ) -> ConversationSession:
        project = self.session.get(ComicProject, project_id)
        if project is None:
            raise ValueError(f"ComicProject not found: {project_id}")
        session = ConversationSession(
            project_id=project_id,
            thread_id=thread_id,
            purpose=purpose,
        )
        self.session.add(session)
        self.session.commit()
        self.session.refresh(session)
        return session

    def get_session(self, session_id: int) -> ConversationSession | None:
        return self.session.get(ConversationSession, session_id)

    def get_session_by_thread_id(self, thread_id: str) -> ConversationSession | None:
        statement = select(ConversationSession).where(
            ConversationSession.thread_id == thread_id
        )
        return self.session.scalar(statement)

    def get_latest_session(
        self,
        *,
        project_id: int,
        purpose: SessionPurpose,
    ) -> ConversationSession | None:
        statement = (
            select(ConversationSession)
            .where(
                ConversationSession.project_id == project_id,
                ConversationSession.purpose == purpose,
            )
            .order_by(ConversationSession.updated_at.desc(), ConversationSession.id.desc())
            .limit(1)
        )
        return self.session.scalar(statement)

    def decisions(self, session_id: int) -> list[AuthorDecision]:
        return list(self.session.scalars(select(AuthorDecision).where(
            AuthorDecision.session_id == session_id,
        ).order_by(AuthorDecision.id)))

    def edit_decision(self, *, session_id: int, content: str, state: DecisionState,
                      message_id: str | None, decision_id: int | None, revision: int | None):
        if decision_id is None:
            decision = AuthorDecision(session_id=session_id, content=content, state=state, message_id=message_id)
            self.session.add(decision)
        else:
            stmt = update(AuthorDecision).where(
                AuthorDecision.id == decision_id, AuthorDecision.session_id == session_id,
                AuthorDecision.revision == revision,
            ).values(content=content, state=state, revision=AuthorDecision.revision + 1)
            if self.session.execute(stmt).rowcount != 1:
                raise AppError("drawing.conflict", status_code=409)
            decision = self.session.get(AuthorDecision, decision_id)
        self.session.commit()
        self.session.refresh(decision)
        return decision

    def accepted_decisions(self, session_id: int) -> list[dict[str, Any]]:
        return [{"id": row.id, "message_id": row.message_id, "revision": row.revision,
                 "content": row.content} for row in self.decisions(session_id)
                if row.state == DecisionState.ACCEPTED]

    def save_outline_target(self, version_id: int, pages: int | None) -> OutlineVersion:
        version = self.get_outline_version(version_id)
        if not version or version.confirmed_at or version.scripts:
            raise AppError("drawing.conflict", status_code=409)
        version.target_pages = pages
        self.session.commit()
        return version

    def saved_outline(self, session_id: int, request_id: str):
        return self.session.scalar(select(OutlineVersion).where(
            OutlineVersion.session_id == session_id, OutlineVersion.request_id == request_id,
        ))

    def create_outline_version(
        self,
        *,
        project_id: int,
        content: str,
        source: EntitySource = EntitySource.AI,
        session_id: int | None = None,
        request_id: str | None = None,
        keep_unreferenced_archived: int = 10,
        commit: bool = True,
    ) -> OutlineVersion:
        """为项目创建新的活动大纲版本；受保护版本（已确认或被剧本引用）永不自动清理。"""

        project = self.session.get(ComicProject, project_id)
        if project is None:
            raise ValueError(f"ComicProject not found: {project_id}")

        current_max = self.session.scalar(
            select(func.max(OutlineVersion.version_no)).where(
                OutlineVersion.project_id == project_id
            )
        )
        next_version_no = int(current_max or 0) + 1

        for active in self.session.scalars(
            select(OutlineVersion).where(
                OutlineVersion.project_id == project_id,
                OutlineVersion.status == OutlineVersionStatus.ACTIVE,
            )
        ):
            active.status = OutlineVersionStatus.ARCHIVED

        previous = self.session.scalar(select(OutlineVersion).where(
            OutlineVersion.project_id == project_id, OutlineVersion.version_no == current_max,
        ))
        version = OutlineVersion(
            request_id=request_id,
            target_pages=previous.target_pages if previous else None,
            project_id=project_id,
            session_id=session_id,
            version_no=next_version_no,
            content=content,
            source=source,
            status=OutlineVersionStatus.ACTIVE,
        )
        self.session.add(version)
        self.session.flush()

        # 只清理超出保留数且未确认、未被剧本引用的归档草稿版本。
        referenced_ids = set(
            self.session.scalars(
                select(ComicScript.outline_version_id).where(
                    ComicScript.project_id == project_id,
                    ComicScript.outline_version_id.is_not(None),
                )
            )
        )
        prunable = list(
            self.session.scalars(
                select(OutlineVersion)
                .where(
                    OutlineVersion.project_id == project_id,
                    OutlineVersion.status == OutlineVersionStatus.ARCHIVED,
                    OutlineVersion.confirmed_at.is_(None),
                )
                .order_by(OutlineVersion.version_no.desc())
            )
        )
        unreferenced = [item for item in prunable if item.id not in referenced_ids]
        for old_version in unreferenced[keep_unreferenced_archived:]:
            self.session.delete(old_version)

        if commit:
            self.session.commit()
            self.session.refresh(version)
        else:
            self.session.flush()
        return version

    def update_outline_version_content(
        self,
        *,
        outline_version_id: int,
        content: str,
        source: EntitySource = EntitySource.MANUAL,
        commit: bool = True,
    ) -> OutlineVersion:
        """原地更新未确认且未被剧本引用的大纲草稿内容。"""

        version = self.session.get(OutlineVersion, outline_version_id)
        if version is None:
            raise ValueError(f"OutlineVersion not found: {outline_version_id}")
        version.content = content
        version.source = source
        if commit:
            self.session.commit()
            return self.get_outline_version(version.id)  # type: ignore[return-value]
        else:
            self.session.flush()
        return version

    def activate_outline_version(
        self,
        outline_version_id: int,
        *,
        commit: bool = True,
    ) -> OutlineVersion:
        """切换项目当前活动大纲版本（用于从历史版本恢复）。"""

        version = self.session.get(OutlineVersion, outline_version_id)
        if version is None:
            raise ValueError(f"OutlineVersion not found: {outline_version_id}")
        for item in self.session.scalars(
            select(OutlineVersion).where(
                OutlineVersion.project_id == version.project_id,
                OutlineVersion.status == OutlineVersionStatus.ACTIVE,
            )
        ):
            if item.id != version.id:
                item.status = OutlineVersionStatus.ARCHIVED
        version.status = OutlineVersionStatus.ACTIVE
        if commit:
            self.session.commit()
            return self.get_outline_version(version.id)  # type: ignore[return-value]
        else:
            self.session.flush()
        return version

    def is_outline_version_referenced(self, outline_version_id: int) -> bool:
        return (
            self.session.scalar(
                select(ComicScript.id)
                .where(ComicScript.outline_version_id == outline_version_id)
                .limit(1)
            )
            is not None
        )

    def list_outline_versions(self, project_id: int) -> list[OutlineVersion]:
        statement = (
            select(OutlineVersion)
            .where(OutlineVersion.project_id == project_id)
            .options(selectinload(OutlineVersion.scripts))
            .order_by(OutlineVersion.version_no.desc())
        )
        return list(self.session.scalars(statement))

    def get_outline_version(self, outline_version_id: int) -> OutlineVersion | None:
        return self.session.scalar(
            select(OutlineVersion)
            .where(OutlineVersion.id == outline_version_id)
            .options(selectinload(OutlineVersion.scripts))
        )

    def get_active_outline_version_for_project(
        self, project_id: int
    ) -> OutlineVersion | None:
        statement = (
            select(OutlineVersion)
            .where(
                OutlineVersion.project_id == project_id,
                OutlineVersion.status == OutlineVersionStatus.ACTIVE,
            )
            .options(selectinload(OutlineVersion.scripts))
            .order_by(OutlineVersion.version_no.desc(), OutlineVersion.id.desc())
            .limit(1)
        )
        return self.session.scalar(statement)

    def confirm_outline_version(self, outline_version_id: int) -> OutlineVersion:
        version = self.get_outline_version(outline_version_id)
        if version is None:
            raise ValueError(f"OutlineVersion not found: {outline_version_id}")
        if version.confirmed_at is None:
            context = self.get_latest_session(project_id=version.project_id, purpose=SessionPurpose.OUTLINE)
            session_id = version.session_id or (context.id if context else None)
            version.author_decisions = self.accepted_decisions(session_id) if session_id else []
            version.confirmed_at = utc_now()
        self.session.commit()
        return self.get_outline_version(version.id)  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # 项目级角色基准与大纲提取草案
    # ------------------------------------------------------------------

    def list_project_characters(
        self,
        project_id: int,
        *,
        include_archived: bool = False,
    ) -> list[ProjectCharacter]:
        statement = select(ProjectCharacter).where(
            ProjectCharacter.project_id == project_id
        )
        if not include_archived:
            statement = statement.where(
                ProjectCharacter.status == EntityLifecycleStatus.ACTIVE
            )
        return list(
            self.session.scalars(
                statement.order_by(ProjectCharacter.character_key, ProjectCharacter.id)
            )
        )

    def get_project_character(self, character_id: int) -> ProjectCharacter | None:
        return self.session.get(ProjectCharacter, character_id)

    def get_project_character_by_key(
        self, *, project_id: int, character_key: str
    ) -> ProjectCharacter | None:
        statement = select(ProjectCharacter).where(
            ProjectCharacter.project_id == project_id,
            ProjectCharacter.character_key == character_key,
        )
        return self.session.scalar(statement)

    def create_project_character(
        self,
        *,
        project_id: int,
        character_key: str,
        name: str,
        role: str = "",
        background: str = "",
        appearance: str = "",
        default_hairstyle: str = "",
        default_clothing: str = "",
        default_accessories: str = "",
        default_color_palette: str = "",
        visual_type: CharacterVisualType = CharacterVisualType.STYLIZED_HUMAN,
        source: EntitySource = EntitySource.MANUAL,
        commit: bool = True,
    ) -> ProjectCharacter:
        character = ProjectCharacter(
            project_id=project_id,
            character_key=character_key,
            name=name,
            role=role,
            background=background,
            appearance=appearance,
            default_hairstyle=default_hairstyle,
            default_clothing=default_clothing,
            default_accessories=default_accessories,
            default_color_palette=default_color_palette,
            visual_type=visual_type,
            source=source,
            status=EntityLifecycleStatus.ACTIVE,
        )
        self.session.add(character)
        if commit:
            self.session.commit()
            self.session.refresh(character)
        else:
            self.session.flush()
        return character

    def update_project_character(
        self,
        character_id: int,
        *,
        values: dict[str, Any],
        commit: bool = True,
    ) -> ProjectCharacter:
        character = self.session.get(ProjectCharacter, character_id)
        if character is None:
            raise ValueError(f"ProjectCharacter not found: {character_id}")
        for key, value in values.items():
            setattr(character, key, value)
        if commit:
            self.session.commit()
            self.session.refresh(character)
        else:
            self.session.flush()
        return character

    def is_project_character_referenced(self, character_id: int) -> bool:
        return (
            self.session.scalar(
                select(ScriptSectionCharacter.id)
                .where(ScriptSectionCharacter.character_id == character_id)
                .limit(1)
            )
            is not None
        )

    def get_project_character_usage(self, character_id: int) -> dict[str, Any]:
        """统计项目级角色在各剧本分段中的绑定次数及引用剧本列表。"""

        rows = list(
            self.session.execute(
                select(
                    ScriptSectionCharacter.id,
                    ComicScript.id,
                    ComicScript.title,
                    ScriptSection.section_no,
                )
                .join(ScriptSection, ScriptSectionCharacter.section_id == ScriptSection.id)
                .join(ComicScript, ScriptSection.script_id == ComicScript.id)
                .where(ScriptSectionCharacter.character_id == character_id)
                .order_by(ComicScript.id, ScriptSection.section_no, ScriptSectionCharacter.id)
            )
        )
        scripts_map: dict[int, dict[str, Any]] = {}
        for _binding_id, script_id, script_title, section_no in rows:
            entry = scripts_map.setdefault(
                int(script_id),
                {"id": int(script_id), "title": script_title, "section_nos": []},
            )
            if int(section_no) not in entry["section_nos"]:
                entry["section_nos"].append(int(section_no))
        return {
            "id": character_id,
            "binding_count": len(rows),
            "scripts": list(scripts_map.values()),
        }

    def list_project_ids_with_pending_character_extraction(
        self, project_ids: list[int]
    ) -> set[int]:
        """批量查询存在 pending 角色提取草案的项目 ID 集合。"""

        if not project_ids:
            return set()
        return set(
            self.session.scalars(
                select(CharacterExtractionProposal.project_id)
                .where(
                    CharacterExtractionProposal.project_id.in_(project_ids),
                    CharacterExtractionProposal.status
                    == CharacterExtractionProposalStatus.PENDING,
                )
                .distinct()
            )
        )

    def delete_project_character(
        self, character_id: int, *, commit: bool = True
    ) -> None:
        character = self.session.get(ProjectCharacter, character_id)
        if character is None:
            raise ValueError(f"ProjectCharacter not found: {character_id}")
        self.session.delete(character)
        if commit:
            self.session.commit()
        else:
            self.session.flush()

    def create_character_extraction_proposal(
        self,
        *,
        project_id: int,
        outline_version_id: int | None,
        job_id: int | None,
        extracted_characters: list[dict[str, Any]],
        commit: bool = True,
    ) -> CharacterExtractionProposal:
        # 同一项目只保留最新一条 pending 草案，旧 pending 自动标为 discarded。
        for old in self.session.scalars(
            select(CharacterExtractionProposal).where(
                CharacterExtractionProposal.project_id == project_id,
                CharacterExtractionProposal.status
                == CharacterExtractionProposalStatus.PENDING,
            )
        ):
            old.status = CharacterExtractionProposalStatus.DISCARDED

        proposal = CharacterExtractionProposal(
            project_id=project_id,
            outline_version_id=outline_version_id,
            job_id=job_id,
            status=CharacterExtractionProposalStatus.PENDING,
            extracted_characters=deepcopy(extracted_characters),
        )
        self.session.add(proposal)
        if commit:
            self.session.commit()
            self.session.refresh(proposal)
        else:
            self.session.flush()
        return proposal

    def get_character_extraction_proposal(
        self, proposal_id: int
    ) -> CharacterExtractionProposal | None:
        return self.session.get(CharacterExtractionProposal, proposal_id)

    def get_pending_character_extraction_proposal(
        self, project_id: int
    ) -> CharacterExtractionProposal | None:
        statement = (
            select(CharacterExtractionProposal)
            .where(
                CharacterExtractionProposal.project_id == project_id,
                CharacterExtractionProposal.status
                == CharacterExtractionProposalStatus.PENDING,
            )
            .order_by(CharacterExtractionProposal.id.desc())
            .limit(1)
        )
        return self.session.scalar(statement)

    def update_character_extraction_proposal_status(
        self,
        proposal_id: int,
        status: CharacterExtractionProposalStatus,
        *,
        commit: bool = True,
    ) -> CharacterExtractionProposal:
        proposal = self.session.get(CharacterExtractionProposal, proposal_id)
        if proposal is None:
            raise ValueError(f"CharacterExtractionProposal not found: {proposal_id}")
        proposal.status = status
        if commit:
            self.session.commit()
            self.session.refresh(proposal)
        else:
            self.session.flush()
        return proposal

    # ------------------------------------------------------------------
    # 剧本（ComicScript）、分段规划与页面脚本
    # ------------------------------------------------------------------

    def create_script(
        self,
        *,
        project_id: int,
        outline_version_id: int,
        title: str,
        total_pages: int,
        user_requirement: str | None = None,
        commit: bool = True,
    ) -> ComicScript:
        script = ComicScript(
            project_id=project_id,
            outline_version_id=outline_version_id,
            title=title,
            total_pages=total_pages,
            user_requirement=user_requirement,
            plan_status=ScriptPlanStatus.EMPTY,
        )
        self.session.add(script)
        self.session.flush()
        DrawingRepository(self.session).create(
            script.id, name="A", style_text=None, source_id=None, commit=False,
        )
        if commit:
            self.session.commit()
            self.session.refresh(script)
        else:
            self.session.flush()
        return script

    def get_script(self, script_id: int) -> ComicScript | None:
        return self.session.scalar(
            select(ComicScript)
            .where(ComicScript.id == script_id)
            .options(selectinload(ComicScript.outline_version))
        )

    def list_scripts(
        self,
        *,
        project_id: int,
        outline_version_id: int | None = None,
    ) -> list[ComicScript]:
        statement = (
            select(ComicScript)
            .where(ComicScript.project_id == project_id)
            .options(selectinload(ComicScript.outline_version))
        )
        if outline_version_id is not None:
            statement = statement.where(
                ComicScript.outline_version_id == outline_version_id
            )
        statement = statement.order_by(ComicScript.created_at.desc(), ComicScript.id.desc())
        return list(self.session.scalars(statement))

    def get_script_summary_stats(
        self, script_ids: list[int]
    ) -> dict[int, dict[str, Any]]:
        """批量聚合剧本的候选图总数、已选终稿页数以及最近一次 AI 输出语言。"""

        stats: dict[int, dict[str, Any]] = {
            int(sid): {
                "generated_image_count": 0,
                "selected_image_count": 0,
                "last_output_language": None,
            }
            for sid in script_ids
        }
        if not script_ids:
            return stats
        # 删除剧本的确认框需要所有关联版本的影响总数。选图工作台独立读取每版本页清单。
        owners = {sid: sid for sid in script_ids}
        owners.update(self.session.execute(select(DrawingVersion.render_script_id, DrawingVersion.script_id)
                       .where(DrawingVersion.script_id.in_(script_ids))).all())
        for sid, count in self.session.execute(
            select(ComicPage.script_id, func.count(ComicImage.id))
            .join(ComicImage, ComicImage.page_id == ComicPage.id)
            .where(ComicPage.script_id.in_(list(owners)))
            .group_by(ComicPage.script_id)
        ):
            stats[owners[sid]]["generated_image_count"] += int(count or 0)
        for sid, count in self.session.execute(
            select(ComicPage.script_id, func.count(ComicPage.id))
            .where(
                ComicPage.script_id.in_(list(owners)),
                ComicPage.selected_image_id.is_not(None),
                ComicPage.status == ComicPageStatus.IMAGE_SELECTED,
            )
            .group_by(ComicPage.script_id)
        ):
            stats[owners[sid]]["selected_image_count"] += int(count or 0)
        from backend.jobs.models import BackgroundJob
        from backend.models.enums import JobTargetType

        jobs = list(
            self.session.scalars(
                select(BackgroundJob)
                .where(
                    BackgroundJob.target_type == JobTargetType.COMIC_SCRIPT.value,
                    BackgroundJob.target_id.in_(script_ids),
                )
                .order_by(BackgroundJob.created_at.desc(), BackgroundJob.id.desc())
            )
        )
        for job in jobs:
            entry = stats.get(int(job.target_id))
            if entry is None or entry["last_output_language"] is not None:
                continue
            raw_lang = (job.params or {}).get("output_language")
            if isinstance(raw_lang, str) and raw_lang.strip() in {"zh", "en"}:
                entry["last_output_language"] = raw_lang.strip()
        return stats

    def update_script(
        self,
        script_id: int,
        *,
        title: str | None = None,
        total_pages: int | None = None,
        user_requirement: str | None | object = KEEP_EXISTING_VALUE,
        plan_status: ScriptPlanStatus | None = None,
        plan_confirmed_at: Any = KEEP_EXISTING_VALUE,
        commit: bool = True,
    ) -> ComicScript:
        script = self.session.get(ComicScript, script_id)
        if script is None:
            raise ValueError(f"ComicScript not found: {script_id}")
        if title is not None:
            script.title = title
        if total_pages is not None:
            script.total_pages = total_pages
        if user_requirement is not KEEP_EXISTING_VALUE:
            script.user_requirement = (
                str(user_requirement) if user_requirement is not None else None
            )
        if plan_status is not None:
            script.plan_status = plan_status
        if plan_confirmed_at is not KEEP_EXISTING_VALUE:
            script.plan_confirmed_at = plan_confirmed_at
        if commit:
            self.session.commit()
            self.session.refresh(script)
        else:
            self.session.flush()
        return script

    def delete_script(self, script_id: int) -> None:
        script = self.session.get(ComicScript, script_id)
        if script is None:
            raise ValueError(f"ComicScript not found: {script_id}")
        DrawingRepository(self.session).delete_projections([script.id])
        self.session.delete(script)
        self.session.commit()

    def list_script_sections(
        self,
        script_id: int,
        *,
        include_pages: bool = True,
    ) -> list[ScriptSection]:
        options = [
            selectinload(ScriptSection.scenes),
            selectinload(ScriptSection.characters).selectinload(
                ScriptSectionCharacter.character
            ),
            selectinload(ScriptSection.characters).selectinload(
                ScriptSectionCharacter.outfit_variant
            ),
        ]
        if include_pages:
            options.extend(
                [
                    selectinload(ScriptSection.pages).selectinload(
                        ComicPage.planned_scene
                    ),
                    selectinload(ScriptSection.pages).selectinload(
                        ComicPage.bound_scene
                    ),
                    selectinload(ScriptSection.pages)
                    .selectinload(ComicPage.visual_characters)
                    .selectinload(ScriptSectionCharacter.character),
                ]
            )
        statement = (
            select(ScriptSection)
            .where(ScriptSection.script_id == script_id)
            .options(*options)
            .order_by(ScriptSection.section_no)
        )
        return list(self.session.scalars(statement).unique())

    def get_script_section(self, section_id: int) -> ScriptSection | None:
        return self.session.scalar(
            select(ScriptSection)
            .where(ScriptSection.id == section_id)
            .options(
                selectinload(ScriptSection.scenes),
                selectinload(ScriptSection.characters).selectinload(
                    ScriptSectionCharacter.character
                ),
                selectinload(ScriptSection.characters).selectinload(
                    ScriptSectionCharacter.outfit_variant
                ),
                selectinload(ScriptSection.pages).selectinload(ComicPage.planned_scene),
                selectinload(ScriptSection.pages).selectinload(ComicPage.bound_scene),
                selectinload(ScriptSection.pages)
                .selectinload(ComicPage.visual_characters)
                .selectinload(ScriptSectionCharacter.character),
            )
        )

    def update_script_section_writing_status(
        self,
        *,
        section_id: int,
        status: ScriptSectionWritingStatus,
        error_code: str | None = None,
        commit: bool = True,
    ) -> ScriptSection:
        section = self.session.get(ScriptSection, section_id)
        if section is None:
            raise ValueError(f"ScriptSection not found: {section_id}")
        section.writing_status = status
        section.error_code = error_code
        if commit:
            self.session.commit()
            self.session.refresh(section)
        else:
            self.session.flush()
        return section

    def list_script_section_characters(
        self, script_id: int
    ) -> list[ScriptSectionCharacter]:
        statement = (
            select(ScriptSectionCharacter)
            .join(ScriptSection, ScriptSectionCharacter.section_id == ScriptSection.id)
            .where(ScriptSection.script_id == script_id)
            .options(
                selectinload(ScriptSectionCharacter.section),
                selectinload(ScriptSectionCharacter.character),
                selectinload(ScriptSectionCharacter.outfit_variant),
            )
            .order_by(ScriptSection.section_no, ScriptSectionCharacter.id)
        )
        return list(self.session.scalars(statement).unique())

    def list_script_scenes(self, script_id: int) -> list[ProjectScene]:
        """读取剧本所有分段绑定的去重固定场景。"""

        sections = self.list_script_sections(script_id, include_pages=False)
        scenes_by_id: dict[int, ProjectScene] = {}
        for section in sections:
            for scene in section.scenes:
                scenes_by_id[scene.id] = scene
        return sorted(scenes_by_id.values(), key=lambda item: (item.scene_key, item.id))

    def pages_with_generation_history(self, script_id: int) -> set[int]:
        """规划预检只取关联页 ID，不为每一页实例化历史任务及快照。"""
        ids = self.session.scalars(
            select(GenerationTask.page_id).where(
                GenerationTask.script_id == script_id,
                GenerationTask.page_id.is_not(None),
            ).distinct()
        )
        result = {page_id for page_id in ids if page_id is not None}
        # 所有绘制版共享剧本页，删除保护必须覆盖每个版本的提示词与生成历史。
        from backend.models.comic import ImageSpec
        result.update(self.session.scalars(
            select(VersionPage.page_id)
            .join(DrawingVersion, DrawingVersion.id == VersionPage.version_id)
            .where(
                DrawingVersion.script_id == script_id,
                (VersionPage.render_page_id.in_(select(ImageSpec.page_id))
                 | VersionPage.render_page_id.in_(select(ComicImage.page_id))
                 | VersionPage.render_page_id.in_(select(GenerationTask.page_id))),
            )
        ))
        return result

    def list_script_pages(self, script_id: int) -> list[ComicPage]:
        statement = (
            select(ComicPage)
            .where(ComicPage.script_id == script_id)
            .options(
                selectinload(ComicPage.section),
                selectinload(ComicPage.planned_scene),
                selectinload(ComicPage.bound_scene),
                selectinload(ComicPage.visual_characters).selectinload(
                    ScriptSectionCharacter.character
                ),
                selectinload(ComicPage.visual_characters).selectinload(
                    ScriptSectionCharacter.outfit_variant
                ),
                selectinload(ComicPage.images).selectinload(ComicImage.stored_object),
            )
            .order_by(ComicPage.page_no)
        )
        return list(self.session.scalars(statement).unique())

    def get_script_page(self, *, script_id: int, page_no: int) -> ComicPage | None:
        statement = (
            select(ComicPage)
            .where(ComicPage.script_id == script_id, ComicPage.page_no == page_no)
            .options(
                selectinload(ComicPage.section),
                selectinload(ComicPage.planned_scene),
                selectinload(ComicPage.bound_scene),
                selectinload(ComicPage.visual_characters).selectinload(
                    ScriptSectionCharacter.character
                ),
                selectinload(ComicPage.images).selectinload(ComicImage.stored_object),
            )
        )
        return self.session.scalar(statement)

    def claim_page_edit(self, page_id: int, expected_updated_at: datetime) -> None:
        """在同一个编辑事务中占用核对过的页面修订，冲突时整个修改回滚。"""
        result = self.session.execute(update(ComicPage).where(
            ComicPage.id == page_id, ComicPage.updated_at == expected_updated_at,
        ).values(updated_at=utc_now()))
        if result.rowcount != 1:
            self.session.rollback()
            raise AppError("script.review_pages_changed", status_code=409)

    def get_page(self, page_id: int) -> ComicPage | None:
        return self.session.scalar(
            select(ComicPage)
            .where(ComicPage.id == page_id)
            .options(
                selectinload(ComicPage.section),
                selectinload(ComicPage.planned_scene),
                selectinload(ComicPage.bound_scene),
                selectinload(ComicPage.visual_characters).selectinload(
                    ScriptSectionCharacter.character
                ),
                selectinload(ComicPage.images).selectinload(ComicImage.stored_object),
            )
        )

    def get_comic_page(self, page_id: int) -> ComicPage | None:
        return self.get_page(page_id)

    def list_section_unpassed_page_nos(self, section_id: int) -> list[int]:
        pages = list(
            self.session.scalars(
                select(ComicPage)
                .where(ComicPage.section_id == section_id)
                .order_by(ComicPage.page_no)
            )
        )
        return [
            page.page_no
            for page in pages
            if not (page.visual_description or "").strip()
            or page.script_review_status != PageScriptReviewStatus.PASSED
        ]

    def is_section_completed(self, section_id: int) -> bool:
        pages = list(
            self.session.scalars(
                select(ComicPage).where(ComicPage.section_id == section_id)
            )
        )
        return bool(pages) and all(
            bool((page.visual_description or "").strip())
            and page.script_review_status == PageScriptReviewStatus.PASSED
            for page in pages
        )

    def reset_script_in_flight_states(
        self,
        script_id: int,
        *,
        reset_writing_sections: bool = False,
        commit: bool = True,
    ) -> None:
        """任务暂停、失败或失租对账时收敛所有在途 REVIEWING 页与 WRITING 分段。"""

        reviewing_pages = list(
            self.session.scalars(
                select(ComicPage).where(
                    ComicPage.script_id == script_id,
                    ComicPage.script_review_status == PageScriptReviewStatus.REVIEWING,
                )
            )
        )
        for page in reviewing_pages:
            page.script_review_status = PageScriptReviewStatus.UNREVIEWED
        if reset_writing_sections:
            writing_sections = list(
                self.session.scalars(
                    select(ScriptSection).where(
                        ScriptSection.script_id == script_id,
                        ScriptSection.writing_status
                        == ScriptSectionWritingStatus.WRITING,
                    )
                )
            )
            for section in writing_sections:
                section.writing_status = ScriptSectionWritingStatus.FAILED
        if commit:
            self.session.commit()
        else:
            self.session.flush()

    def save_page_script(
        self,
        *,
        page_id: int,
        visual_description: str,
        composition: str,
        temporary_state: str = "",
        dialogue: str,
        scene_id: int | None | object = KEEP_EXISTING_VALUE,
        section_character_ids: list[int] | None = None,
        scene_conditions: dict[str, Any] | None = None,
        script_source: PageScriptSource | None = None,
        script_review_status: PageScriptReviewStatus = PageScriptReviewStatus.UNREVIEWED,
        script_review_error: str | None = None,
        sync_plan_version: bool = True,
        commit: bool = True,
    ) -> ComicPage:
        """保存单页结构化脚本；若内容或绑定变更，自动取消旧最终选图但保留候选图。"""

        page = self.get_page(page_id)
        if page is None:
            raise ValueError(f"ComicPage not found: {page_id}")

        script_changed = any(
            current != next_value
            for current, next_value in (
                (page.visual_description, visual_description),
                (page.composition, composition),
                (page.temporary_state, temporary_state),
                (page.dialogue, dialogue),
            )
        )
        if scene_id is not KEEP_EXISTING_VALUE:
            script_changed = script_changed or page.scene_id != scene_id
            page.scene_id = int(scene_id) if scene_id is not None else None
        if section_character_ids is not None:
            current_ids = sorted(item.id for item in page.visual_characters)
            script_changed = script_changed or current_ids != sorted(section_character_ids)
            page.visual_characters = (
                list(
                    self.session.scalars(
                        select(ScriptSectionCharacter).where(
                            ScriptSectionCharacter.id.in_(section_character_ids)
                        )
                    )
                )
                if section_character_ids
                else []
            )
        if scene_conditions is not None:
            normalized_conditions = dict(scene_conditions)
            script_changed = script_changed or page.scene_conditions != normalized_conditions
            page.scene_conditions = normalized_conditions

        page.visual_description = visual_description
        page.composition = composition
        page.temporary_state = temporary_state
        page.dialogue = dialogue
        if script_source is not None:
            page.script_source = script_source
        if sync_plan_version:
            page.script_plan_version = page.plan_version

        # 内容改变后退回脚本阶段，保留上次选择。只有重新确认才恢复 IMAGE_SELECTED。
        if script_changed or page.selected_image_id is None:
            page.status = ComicPageStatus.SCRIPT_READY
        page.script_review_status = script_review_status
        page.script_review_error = script_review_error
        if commit:
            self.session.commit()
            return self.get_page(page.id)  # type: ignore[return-value]
        self.session.flush()
        return page

    def update_page_script_review_status(
        self,
        *,
        page_id: int,
        status: PageScriptReviewStatus,
        error_message: str | None = None,
        page_status: ComicPageStatus | None = None,
        commit: bool = True,
    ) -> ComicPage:
        page = self.session.get(ComicPage, page_id)
        if page is None:
            raise ValueError(f"ComicPage not found: {page_id}")
        page.script_review_status = status
        page.script_review_error = error_message
        if page_status is not None and page.status != ComicPageStatus.IMAGE_SELECTED:
            page.status = page_status
        if commit:
            self.session.commit()
            return self.get_page(page.id)  # type: ignore[return-value]
        self.session.flush()
        return page

    def approve_page_script_manual(
        self,
        *,
        page_id: int,
        commit: bool = True,
    ) -> ComicPage:
        """单页人工本地校验通过后落库为 PASSED / SCRIPT_READY，并同步分段完成态。"""

        page = self.session.get(ComicPage, page_id)
        if page is None:
            raise ValueError(f"ComicPage not found: {page_id}")
        page.script_review_status = PageScriptReviewStatus.PASSED
        page.script_review_error = None
        if page.status != ComicPageStatus.IMAGE_SELECTED:
            page.status = ComicPageStatus.SCRIPT_READY
        self.session.flush()
        if self.is_section_completed(page.section_id):
            section = self.session.get(ScriptSection, page.section_id)
            if section is not None:
                section.writing_status = ScriptSectionWritingStatus.COMPLETED
                section.error_code = None
        if commit:
            self.session.commit()
            return self.get_page(page.id)  # type: ignore[return-value]
        self.session.flush()
        return page

    def update_section_pages_review_status(
        self,
        *,
        section_id: int,
        page_nos: list[int],
        status: PageScriptReviewStatus,
        error_message: str | None = None,
        commit: bool = True,
    ) -> list[ComicPage]:
        if not page_nos:
            return []
        pages = list(
            self.session.scalars(
                select(ComicPage)
                .where(
                    ComicPage.section_id == section_id,
                    ComicPage.page_no.in_(page_nos),
                )
                .options(
                    selectinload(ComicPage.section),
                    selectinload(ComicPage.planned_scene),
                    selectinload(ComicPage.bound_scene),
                    selectinload(ComicPage.visual_characters).selectinload(
                        ScriptSectionCharacter.character
                    ),
                )
                .order_by(ComicPage.page_no)
            ).unique()
        )
        for page in pages:
            page.script_review_status = status
            page.script_review_error = error_message
        if commit:
            self.session.commit()
            for page in pages:
                self.session.refresh(page)
        else:
            self.session.flush()
        return pages

    def clear_page_script_by_id(self, page_id: int, *, commit: bool = True) -> ComicPage:
        """清空页面脚本正文但保留逐页规划（plan_beat 与 planned_scene_id）。"""

        page = self.get_page(page_id)
        if page is None:
            raise ValueError(f"ComicPage not found: {page_id}")
        page.visual_description = None
        page.scene_conditions = None
        page.composition = None
        page.temporary_state = None
        page.dialogue = None
        page.scene_id = None
        page.visual_characters = []
        # 清空正文不删除作者选图和生成记录，恢复正文后仍可逐图核对。
        page.status = ComicPageStatus.PLANNED
        page.script_source = PageScriptSource.GENERATED
        page.script_plan_version = None
        page.script_review_status = PageScriptReviewStatus.UNREVIEWED
        page.script_review_error = None
        if commit:
            self.session.commit()
            return self.get_page(page.id)  # type: ignore[return-value]
        self.session.flush()
        return page

    # ------------------------------------------------------------------
    # 生图工具预设、候选图与出图任务
    # ------------------------------------------------------------------

    def list_image_generation_tool_presets(
        self,
        *,
        provider: ImageGenerationProvider | None = None,
    ) -> list[ImageGenerationToolPreset]:
        statement = select(ImageGenerationToolPreset)
        if provider is not None:
            statement = statement.where(ImageGenerationToolPreset.provider == provider)
        statement = statement.order_by(
            ImageGenerationToolPreset.is_default.desc(),
            ImageGenerationToolPreset.updated_at.desc(),
            ImageGenerationToolPreset.id.desc(),
        )
        return list(self.session.scalars(statement))

    def get_image_generation_tool_preset(
        self, preset_id: int
    ) -> ImageGenerationToolPreset | None:
        return self.session.get(ImageGenerationToolPreset, preset_id)

    def create_image_generation_tool_preset(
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
        workflow: dict[str, Any] | None = None,
        api_base_url: str | None = None,
        endpoint_path: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        size: str | None = None,
        response_format: str | None = None,
        seed_field_name: str | None = None,
        negative_prompt_field_name: str | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> ImageGenerationToolPreset:
        if is_default:
            self._clear_default_image_generation_tool_presets()
        preset = ImageGenerationToolPreset(
            name=name,
            description=description,
            provider=provider,
            prompt_type=prompt_type,
            is_default=is_default,
            capabilities=(
                deepcopy(capabilities)
                if capabilities is not None
                else {"features": ["txt2img"], "limits": {}}
            ),
            bindings=(
                deepcopy(bindings)
                if bindings is not None
                else {"schema_version": 1, "bindings": []}
            ),
            comfy_base_url=comfy_base_url,
            workflow=deepcopy(workflow) if workflow is not None else None,
            api_base_url=api_base_url,
            endpoint_path=endpoint_path,
            api_key=api_key,
            model=model,
            size=size,
            response_format=response_format,
            seed_field_name=seed_field_name,
            negative_prompt_field_name=negative_prompt_field_name,
            extra_body=deepcopy(extra_body) if extra_body is not None else None,
        )
        self.session.add(preset)
        self.session.commit()
        self.session.refresh(preset)
        return preset

    def update_image_generation_tool_preset(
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
        workflow: dict[str, Any] | None = None,
        api_base_url: str | None = None,
        endpoint_path: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        size: str | None = None,
        response_format: str | None = None,
        seed_field_name: str | None = None,
        negative_prompt_field_name: str | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> ImageGenerationToolPreset:
        preset = self.session.get(ImageGenerationToolPreset, preset_id)
        if preset is None:
            raise ValueError(f"ImageGenerationToolPreset not found: {preset_id}")
        if is_default:
            self._clear_default_image_generation_tool_presets(except_preset_id=preset_id)
        preset.name = name
        preset.description = description
        preset.provider = provider
        preset.prompt_type = prompt_type
        preset.is_default = is_default
        preset.capabilities = (
            deepcopy(capabilities)
            if capabilities is not None
            else {"features": ["txt2img"], "limits": {}}
        )
        preset.bindings = (
            deepcopy(bindings)
            if bindings is not None
            else {"schema_version": 1, "bindings": []}
        )
        preset.comfy_base_url = comfy_base_url
        preset.workflow = deepcopy(workflow) if workflow is not None else None
        preset.api_base_url = api_base_url
        preset.endpoint_path = endpoint_path
        preset.api_key = api_key
        preset.model = model
        preset.size = size
        preset.response_format = response_format
        preset.seed_field_name = seed_field_name
        preset.negative_prompt_field_name = negative_prompt_field_name
        preset.extra_body = deepcopy(extra_body) if extra_body is not None else None
        self.session.commit()
        self.session.refresh(preset)
        return preset

    def delete_image_generation_tool_preset(self, preset_id: int) -> None:
        preset = self.session.get(ImageGenerationToolPreset, preset_id)
        if preset is None:
            raise ValueError(f"ImageGenerationToolPreset not found: {preset_id}")
        in_use = (
            self.session.scalar(
                select(GenerationTask.id)
                .where(GenerationTask.tool_preset_id == preset_id)
                .limit(1)
            )
            is not None
            or self.session.scalar(
                select(GenerationRun.id)
                .where(GenerationRun.tool_preset_id == preset_id)
                .limit(1)
            )
            is not None
            or self.session.scalar(
                select(ReferenceGenerationTask.id)
                .where(ReferenceGenerationTask.tool_preset_id == preset_id)
                .limit(1)
            )
            is not None
        )
        if in_use:
            raise AppError("image_generation.tool_in_use", status_code=409)
        self.session.delete(preset)
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise AppError("image_generation.tool_in_use", status_code=409) from exc

    def _clear_default_image_generation_tool_presets(
        self, except_preset_id: int | None = None
    ) -> None:
        for preset in self.session.scalars(
            select(ImageGenerationToolPreset).where(
                ImageGenerationToolPreset.is_default.is_(True)
            )
        ):
            if except_preset_id is not None and preset.id == except_preset_id:
                continue
            preset.is_default = False

    def list_page_images(self, page_id: int) -> list[ComicImage]:
        statement = (
            select(ComicImage)
            .where(ComicImage.page_id == page_id)
            .options(selectinload(ComicImage.stored_object))
            .order_by(ComicImage.created_at.desc(), ComicImage.id.desc())
        )
        return list(self.session.scalars(statement))

    def mark_page_image_ready(self, page_id: int, *, commit: bool = True) -> ComicPage:
        page = self.session.get(ComicPage, page_id)
        if page is None:
            raise ValueError(f"ComicPage not found: {page_id}")
        if page.status != ComicPageStatus.IMAGE_SELECTED:
            page.status = ComicPageStatus.IMAGE_READY
        if commit:
            self.session.commit()
            self.session.refresh(page)
        else:
            self.session.flush()
        return page

    def restore_selection(
        self, *, page_id: int, expected_image_id: int, expected_revision: int,
        previous_image_id: int | None, previous_under_review: bool,
    ) -> None:
        """有条件地恢复上一次选择，避免另一个窗口刚选好的图被覆盖。"""
        if previous_image_id is not None:
            image = self.session.get(ComicImage, previous_image_id)
            if image is None or image.page_id != page_id:
                raise AppError("image_generation.page_scope_invalid", status_code=422)
        status = (
            ComicPageStatus.IMAGE_SELECTED
            if previous_image_id is not None and not previous_under_review
            else ComicPageStatus.IMAGE_READY
        )
        result = self.session.execute(
            update(ComicPage)
            .where(
                ComicPage.id == page_id,
                ComicPage.status == ComicPageStatus.IMAGE_SELECTED,
                ComicPage.selected_image_id == expected_image_id,
                ComicPage.selection_revision == expected_revision,
            )
            .values(selected_image_id=previous_image_id, status=status, selection_revision=ComicPage.selection_revision + 1)
        )
        if result.rowcount != 1:
            self.session.rollback()
            raise AppError("image_generation.scope_changed", status_code=409)
        self.session.execute(update(VersionPage).where(
            VersionPage.render_page_id == page_id,
        ).values(needs_review=previous_under_review))
        self.session.execute(
            update(ComicImage)
            .where(ComicImage.page_id == page_id)
            .values(is_selected=ComicImage.id == previous_image_id)
        )
        self.session.commit()

    def select_image(self, page_id: int, image_id: int, *, expected_revision: int) -> ComicPage:
        page = self.session.get(ComicPage, page_id)
        image = self.session.get(ComicImage, image_id)
        if page is None:
            raise ValueError(f"ComicPage not found: {page_id}")
        if image is None or image.page_id != page_id:
            raise ValueError(f"ComicImage not found for page {page_id}: {image_id}")
        result = self.session.execute(update(ComicPage).where(
            ComicPage.id == page_id, ComicPage.selection_revision == expected_revision,
        ).values(selected_image_id=image_id, status=ComicPageStatus.IMAGE_SELECTED,
                 selection_revision=ComicPage.selection_revision + 1))
        if result.rowcount != 1:
            self.session.rollback()
            raise AppError("image_generation.scope_changed", status_code=409)
        self.session.execute(update(ComicImage).where(
            ComicImage.page_id == page_id,
        ).values(is_selected=ComicImage.id == image_id))
        self.session.execute(update(VersionPage).where(
            VersionPage.render_page_id == page_id,
        ).values(needs_review=False))
        self.session.commit()
        return self.get_page(page.id)  # type: ignore[return-value]

    def create_generation_task(
        self,
        *,
        project_id: int,
        page_id: int | None,
        tool_preset_id: int,
        batch_size: int = 1,
        comfy_prompt_id: str | None = None,
        status: GenerationTaskStatus = GenerationTaskStatus.PENDING,
        script_id: int | None = None,
        parent_task_id: int | None = None,
        task_kind: GenerationTaskKind = GenerationTaskKind.BATCH,
        seed_strategy: SeedStrategy | None = None,
        candidate_count: int = 1,
        input_snapshot: dict[str, Any] | None = None,
        commit: bool = True,
    ) -> GenerationTask:
        task = GenerationTask(
            project_id=project_id,
            script_id=script_id,
            page_id=page_id,
            tool_preset_id=tool_preset_id,
            batch_size=batch_size,
            comfy_prompt_id=comfy_prompt_id,
            status=status,
            parent_task_id=parent_task_id,
            task_kind=task_kind,
            seed_strategy=seed_strategy,
            candidate_count=candidate_count,
            input_snapshot=(
                deepcopy(input_snapshot) if input_snapshot is not None else None
            ),
        )
        self.session.add(task)
        if commit:
            self.session.commit()
            self.session.refresh(task)
        else:
            self.session.flush()
        return task

    def list_generation_batches(self, script_id: int) -> list[GenerationTask]:
        return list(
            self.session.scalars(
                select(GenerationTask)
                .options(defer(GenerationTask.input_snapshot))
                .where(
                    GenerationTask.script_id == script_id,
                    GenerationTask.task_kind == GenerationTaskKind.BATCH,
                )
                .order_by(GenerationTask.created_at.desc(), GenerationTask.id.desc())
            )
        )

    def get_generation_batch(self, batch_task_id: int) -> GenerationTask | None:
        statement = select(GenerationTask).where(
            GenerationTask.id == batch_task_id,
            GenerationTask.task_kind == GenerationTaskKind.BATCH,
        )
        return self.session.scalar(statement)

    def get_generation_task(self, task_id: int) -> GenerationTask | None:
        return self.session.get(GenerationTask, task_id)

    def list_running_child_generation_tasks(
        self, parent_task_id: int
    ) -> list[GenerationTask]:
        return list(
            self.session.scalars(
                select(GenerationTask).where(
                    GenerationTask.parent_task_id == parent_task_id,
                    GenerationTask.status == GenerationTaskStatus.RUNNING,
                )
            )
        )

    def update_generation_task(
        self,
        *,
        task_id: int,
        status: GenerationTaskStatus | None = None,
        comfy_prompt_id: str | None = None,
        error_code: str | None = None,
        clear_error_code: bool = False,
        error_message: str | None = None,
        clear_error_message: bool = False,
        commit: bool = True,
    ) -> GenerationTask:
        task = self.session.get(GenerationTask, task_id)
        if task is None:
            raise ValueError(f"GenerationTask not found: {task_id}")
        if status is not None:
            task.status = status
            if status in {
                GenerationTaskStatus.PENDING,
                GenerationTaskStatus.RUNNING,
                GenerationTaskStatus.SUCCEEDED,
            }:
                task.error_code = None
                task.error_message = None
        if comfy_prompt_id is not None:
            task.comfy_prompt_id = comfy_prompt_id
        if clear_error_code:
            task.error_code = None
        elif error_code is not None:
            task.error_code = error_code
        if clear_error_message:
            task.error_message = None
        elif error_message is not None:
            task.error_message = error_message
        if commit:
            self.session.commit()
            self.session.refresh(task)
        else:
            self.session.flush()
        return task

    def get_image_spec(self, spec_id: int) -> ImageSpec | None:
        return self.session.get(ImageSpec, spec_id)

    def save_generation_task_snapshot(
        self,
        task: GenerationTask,
        input_snapshot: dict[str, Any],
        *,
        commit: bool = True,
    ) -> GenerationTask:
        task.input_snapshot = deepcopy(input_snapshot)
        if commit:
            self.session.commit()
        else:
            self.session.flush()
        return task

    def commit(self) -> None:
        self.session.commit()

    def rollback(self) -> None:
        self.session.rollback()

    def expire_all(self) -> None:
        self.session.expire_all()
