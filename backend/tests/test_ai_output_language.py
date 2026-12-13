"""AI 文本输出语言全链路回归测试：迁移、全局配置、解析优先级、8 个 Agent 协议与双语编译。"""

from __future__ import annotations

import asyncio
from copy import deepcopy
import io
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.agents.outline_agent import OutlineAgent
from backend.agents.outline_character_agent import OutlineCharacterAgent
from backend.agents.outline_update_agent import OutlineUpdateAgent
from backend.agents.page_script_writer_agent import PageScriptWriterAgent
from backend.agents.reference_visual_agent import ReferenceVisualAgent
from backend.agents.script_planning_agent import ScriptPlanningAgent
from backend.agents.script_supervisor_agent import ScriptSupervisorAgent
from backend.agents.shot_planner_agent import ShotPlannerAgent
from backend.api.settings import router as settings_router
from backend.db.base import Base
from backend.db.session import get_session
from backend.decision_clients.models import JevConfigInput
from backend.models.comic import (
    ComicPage,
    ComicProject,
    ComicScript,
    ImageGenerationToolPreset,
    LLMConfig,
    OutlineVersion,
    ProjectCharacter,
    ProjectScene,
    ScriptSection,
    ScriptSectionCharacter,
    VisualAsset,
)
from backend.models.enums import (
    AIOutputLanguage,
    ApprovalStatus,
    ComicPageStatus,
    ImageGenerationProvider,
    ImagePromptType,
    JobStatus,
    LLMProvider,
    OutlineVersionStatus,
    PageScriptReviewStatus,
    ReferenceProfileKind,
    ResolvedOutputLanguage,
    ScriptPlanStatus,
    VisualAssetRole,
    VisualAssetSource,
    VisualEntityType,
)
from backend.models.script_review_rules import ScriptReviewRuleSnapshot
from backend.models.time import utc_now
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.repositories.reference_generation_repository import ReferenceGenerationRepository
from backend.services.image_spec_compilers import compiler_for_prompt_type
from backend.services.image_spec_service import ImageSpecService
from backend.services.outline_service import OutlineService
from backend.services.reference_prompt_service import apply_reference_prompt
from backend.services.references.generation_service import ReferenceGenerationService
from backend.services.script_plan_service import ScriptPlanService
from backend.services.script_writing_service import ScriptWritingService
from backend.storage import get_object_store
from backend.storage.ingest import ImageIngestService
from backend.utils.output_language import (
    resolve_app_output_language,
    resolve_output_language,
)
from backend.utils.prompt_loader import PromptLoader


ROOT = Path(__file__).resolve().parents[2]


def _run_python_with_db(code: str, database: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{database}"
    env["PYTHONPATH"] = os.pathsep.join(
        value for value in (str(ROOT), env.get("PYTHONPATH")) if value
    )
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        check=True,
        text=True,
        capture_output=True,
    )


def _memory_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, future=True)()


def test_baseline_migration_includes_ai_output_language_columns_and_checks_zero_diff(
    tmp_path: Path,
) -> None:
    """单基线 0001_initial 迁移应包含 app_settings.ai_output_language 与 reference_visual_profile.output_language。"""

    database = tmp_path / "migration-output-lang.sqlite3"
    _run_python_with_db(
        "from alembic import command; from alembic.config import Config; "
        "cfg = Config('alembic.ini'); command.upgrade(cfg, 'head'); command.check(cfg)",
        database,
    )

    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0001_initial"
        app_cols = {row[1] for row in conn.execute("PRAGMA table_info(app_settings)").fetchall()}
        profile_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(reference_visual_profile)").fetchall()
        }
        assert "ai_output_language" in app_cols
        assert "output_language" in profile_cols


def test_app_settings_api_supports_partial_updates_without_clobbering() -> None:
    """GET/PUT /api/settings/app 分字段更新 ai_output_language 与并发数时互不覆盖。"""

    session = _memory_session()
    app = FastAPI()
    app.include_router(settings_router)
    app.dependency_overrides[get_session] = lambda: session
    client = TestClient(app)

    try:
        initial = client.get("/api/settings/app")
        assert initial.status_code == 200
        assert initial.json() == {
            "script_section_max_concurrency": 10,
            "ai_output_language": "follow_ui",
        }

        updated_lang = client.put("/api/settings/app", json={"ai_output_language": "en"})
        assert updated_lang.status_code == 200
        assert updated_lang.json() == {
            "script_section_max_concurrency": 10,
            "ai_output_language": "en",
        }

        updated_conc = client.put("/api/settings/app", json={"script_section_max_concurrency": 6})
        assert updated_conc.status_code == 200
        assert updated_conc.json() == {
            "script_section_max_concurrency": 6,
            "ai_output_language": "en",
        }

        invalid = client.put("/api/settings/app", json={"ai_output_language": "jp"})
        assert invalid.status_code == 422
    finally:
        session.close()


@pytest.mark.parametrize(
    ("requested", "global_default", "ui_locale", "expected"),
    [
        (None, AIOutputLanguage.ENGLISH, "zh", ResolvedOutputLanguage.ENGLISH),
        (AIOutputLanguage.CHINESE, AIOutputLanguage.ENGLISH, "en", ResolvedOutputLanguage.CHINESE),
        (AIOutputLanguage.FOLLOW_UI, AIOutputLanguage.ENGLISH, "zh", ResolvedOutputLanguage.CHINESE),
        (AIOutputLanguage.FOLLOW_UI, AIOutputLanguage.CHINESE, "en-US", ResolvedOutputLanguage.ENGLISH),
        (None, AIOutputLanguage.FOLLOW_UI, "en", ResolvedOutputLanguage.ENGLISH),
        (None, AIOutputLanguage.FOLLOW_UI, None, ResolvedOutputLanguage.CHINESE),
    ],
)
def test_output_language_resolution_priority(requested, global_default, ui_locale, expected) -> None:
    assert (
        resolve_output_language(
            requested,
            default_language=global_default,
            ui_locale=ui_locale,
        )
        == expected
    )


def test_resolve_app_output_language_reads_global_setting_from_db() -> None:
    session = _memory_session()
    try:
        repo = ComicRepository(session)
        repo.update_app_settings(ai_output_language=AIOutputLanguage.ENGLISH)
        assert resolve_app_output_language(repo, requested=None, ui_locale="zh") == ResolvedOutputLanguage.ENGLISH
        assert (
            resolve_app_output_language(repo, requested=AIOutputLanguage.FOLLOW_UI, ui_locale="zh")
            == ResolvedOutputLanguage.CHINESE
        )
        assert (
            resolve_app_output_language(session, requested="zh", ui_locale="en")
            == ResolvedOutputLanguage.CHINESE
        )
    finally:
        session.close()


@pytest.mark.parametrize(
    ("language", "expected_marker"),
    [
        (ResolvedOutputLanguage.CHINESE, "## 输出语言协议"),
        (ResolvedOutputLanguage.ENGLISH, "## Output Language Protocol"),
    ],
)
def test_all_eight_agents_append_output_language_protocol_even_with_custom_prompts(
    monkeypatch, language: ResolvedOutputLanguage, expected_marker: str
) -> None:
    """全部 8 个 AI 文本输出 Agent 在自定义 SystemPrompt 覆盖下仍必须在尾部注入输出语言协议。"""

    captured_prompts: dict[str, str] = {}

    def fake_load_system(name: str, **_kwargs):
        return f"CUSTOM_OVERRIDE::{name}"

    monkeypatch.setattr(PromptLoader, "load_system", staticmethod(fake_load_system))

    # 1. OutlineAgent（本轮临时 system context，不写 checkpoint）
    def fake_create_agent_outline(**kwargs):
        captured_prompts["outline"] = kwargs["system_prompt"]
        return object()

    monkeypatch.setattr("backend.agents.outline_agent.create_agent", fake_create_agent_outline)
    outline_agent = OutlineAgent(llm=object(), checkpointer=object(), output_language=language)
    outline_agent._checkpointer = object()
    outline_agent._create_agent(current_outline="Draft outline", output_language=language)
    assert captured_prompts["outline"].startswith("CUSTOM_OVERRIDE::outline_conversation_prompt.md")
    assert expected_marker in captured_prompts["outline"]

    # 2. OutlineUpdateAgent
    def fake_create_agent_update(**kwargs):
        captured_prompts["outline_update"] = kwargs["system_prompt"]
        return object()

    monkeypatch.setattr("backend.agents.outline_update_agent.create_agent", fake_create_agent_update)
    OutlineUpdateAgent(llm=object(), output_language=language)
    assert captured_prompts["outline_update"].startswith("CUSTOM_OVERRIDE::outline_update_prompt.md")
    assert expected_marker in captured_prompts["outline_update"]

    # 3. OutlineCharacterAgent
    def fake_create_structured_char(**kwargs):
        captured_prompts["outline_character"] = kwargs["system_prompt"]
        return object()

    monkeypatch.setattr(
        "backend.agents.outline_character_agent.create_structured_agent",
        fake_create_structured_char,
    )
    OutlineCharacterAgent(llm=object(), output_language=language)
    assert captured_prompts["outline_character"].startswith("CUSTOM_OVERRIDE::outline_character_prompt.md")
    assert expected_marker in captured_prompts["outline_character"]

    # 4. ScriptPlanningAgent
    def fake_create_structured_plan(**kwargs):
        captured_prompts["script_planning"] = kwargs["system_prompt"]
        return object()

    monkeypatch.setattr(
        "backend.agents.script_planning_agent.create_structured_agent",
        fake_create_structured_plan,
    )
    ScriptPlanningAgent(llm=object(), output_language=language)
    assert captured_prompts["script_planning"].startswith("CUSTOM_OVERRIDE::script_planning_prompt.md")
    assert expected_marker in captured_prompts["script_planning"]

    # 5. PageScriptWriterAgent
    def fake_create_structured_writer(**kwargs):
        captured_prompts["script_writer"] = kwargs["system_prompt"]
        return object()

    monkeypatch.setattr(
        "backend.agents.page_script_writer_agent.create_structured_agent",
        fake_create_structured_writer,
    )
    PageScriptWriterAgent(llm=object(), output_language=language)
    assert captured_prompts["script_writer"].startswith("CUSTOM_OVERRIDE::script_writer_prompt.md")
    assert expected_marker in captured_prompts["script_writer"]

    # 6. ScriptSupervisorAgent（同时保留全局创作提示词隔离）
    supervisor = ScriptSupervisorAgent(
        llm=object(),
        jev_config=JevConfigInput(),
        rules_snapshot=ScriptReviewRuleSnapshot(rules=[]),
        output_language=language,
    )
    assert supervisor.prompt.startswith("CUSTOM_OVERRIDE::script_supervisor_prompt.md")
    assert expected_marker in supervisor.prompt

    # 7. ReferenceVisualAgent
    def fake_create_structured_ref(**kwargs):
        captured_prompts["reference_visual"] = kwargs["system_prompt"]
        return object()

    monkeypatch.setattr(
        "backend.agents.reference_visual_agent.create_structured_agent",
        fake_create_structured_ref,
    )
    ref_agent = ReferenceVisualAgent(
        llm=object(),
        system_prompt="CUSTOM_OVERRIDE::reference_visual",
        output_language=language,
    )
    assert ref_agent.prompt.startswith("CUSTOM_OVERRIDE::reference_visual")
    assert expected_marker in ref_agent.prompt

    # 8. ShotPlannerAgent
    planner = ShotPlannerAgent(
        llm=object(),
        system_prompt="CUSTOM_OVERRIDE::shot_planner",
        output_language=language,
    )
    assert planner.prompt.startswith("CUSTOM_OVERRIDE::shot_planner")
    assert expected_marker in planner.prompt


@pytest.mark.asyncio
async def test_script_supervisor_respects_output_language_for_fallback_summaries_and_separators() -> None:
    """监督 Agent 的无规则回退文案和错误汇总分隔符应遵循本次输出语言。"""

    empty_rules = ScriptReviewRuleSnapshot(rules=[])
    page = {
        "page_no": 1,
        "scene_key": "room",
        "character_keys": [],
        "summary": "Room",
        "characters": "None",
        "clothing": "None",
        "scene": "Room",
        "composition": "Wide",
        "character_action": "None",
        "dialogue": "None",
    }
    section = {"section_no": 1, "page_start": 1, "page_end": 1, "title": "S1", "description": "D1"}

    sup_zh = ScriptSupervisorAgent(
        llm=object(),
        jev_config=JevConfigInput(),
        rules_snapshot=empty_rules,
        output_language=ResolvedOutputLanguage.CHINESE,
    )
    sup_en = ScriptSupervisorAgent(
        llm=object(),
        jev_config=JevConfigInput(),
        rules_snapshot=empty_rules,
        output_language=ResolvedOutputLanguage.ENGLISH,
    )

    res_zh = await sup_zh.review_section_pages(
        outline="Outline",
        current_section=section,
        section_scenes=[],
        section_characters=[],
        outline_characters=[],
        pages=[page],
    )
    res_en = await sup_en.review_section_pages(
        outline="Outline",
        current_section=section,
        section_scenes=[],
        section_characters=[],
        outline_characters=[],
        pages=[page],
    )
    assert res_zh["reviews"][0]["summary"] != res_en["reviews"][0]["summary"]
    assert "Semantic review" in res_en["reviews"][0]["summary"] or "structural" in res_en["reviews"][0]["summary"].lower()
    assert sup_zh.prompt != sup_en.prompt


def test_job_params_freeze_output_language_and_writing_inherits_previous_language() -> None:
    """分段规划、写稿、复审、角色提取与生图准备均在提交事务内冻结解析后的 output_language。"""

    session = _memory_session()
    try:
        session.add(
            LLMConfig(
                name="Test LLM",
                provider=LLMProvider.OPENAI_COMPATIBLE,
                base_url="http://localhost/v1",
                model_names=["test-model"],
                default_model="test-model",
                api_key="test-key",
                is_active=True,
            )
        )
        project = ComicProject(title="Language Freeze Project")
        session.add(project)
        session.flush()
        outline = OutlineVersion(
            project_id=project.id,
            version_no=1,
            content="Confirmed story outline",
            status=OutlineVersionStatus.ACTIVE,
            confirmed_at=utc_now(),
        )
        char = ProjectCharacter(
            project_id=project.id,
            character_key="alice",
            name="Alice",
            appearance="short dark hair, amber eyes",
        )
        scene = ProjectScene(
            project_id=project.id,
            scene_key="workshop",
            name="Workshop",
            environment_details="brick walls and brass workbench",
            status=ApprovalStatus.APPROVED,
            approved_at=utc_now(),
        )
        session.add_all([outline, char, scene])
        session.flush()

        script = ComicScript(
            project_id=project.id,
            outline_version_id=outline.id,
            title="Script 1",
            total_pages=1,
            plan_status=ScriptPlanStatus.CONFIRMED,
            plan_confirmed_at=utc_now(),
        )
        session.add(script)
        session.flush()
        section = ScriptSection(
            script_id=script.id,
            section_no=1,
            page_start=1,
            page_end=1,
            title="Opening",
            description="Alice inspects the workshop.",
        )
        section.scenes.append(scene)
        session.add(section)
        session.flush()
        sec_char = ScriptSectionCharacter(
            section_id=section.id,
            character_id=char.id,
            current_clothing="blue coat",
        )
        page = ComicPage(
            project_id=project.id,
            script_id=script.id,
            section_id=section.id,
            page_no=1,
            planned_scene_id=scene.id,
            scene_id=scene.id,
            summary="Alice checks the generator.",
            characters="Alice",
            clothing="Blue coat",
            scene="Workshop",
            composition="Medium shot",
            character_action="Checking gauges",
            dialogue="None",
            status=ComicPageStatus.SCRIPT_READY,
            script_review_status=PageScriptReviewStatus.PASSED,
        )
        page.visual_characters.append(sec_char)
        session.add_all([sec_char, page])
        session.commit()

        repo = ComicRepository(session)
        repo.update_app_settings(ai_output_language=AIOutputLanguage.ENGLISH)

        plan_service = ScriptPlanService(repo)
        writing_service = ScriptWritingService(repo)

        # 1) 分段规划 Job 按全局默认冻结为 en
        _, plan_job = plan_service.submit_planning_job(
            script_id=script.id,
            ui_locale="zh",
        )
        assert plan_job.params["output_language"] == "en"

        # 结束该 Job，随后将全局默认改为中文；写稿/复审未覆盖时沿用上次冻结语言 en。
        plan_job.status = JobStatus.SUCCEEDED
        plan_job.active_key = None
        repo.update_app_settings(ai_output_language=AIOutputLanguage.CHINESE)
        session.commit()

        _, write_job = writing_service.submit_writing_job(
            script_id=script.id,
            ui_locale="zh",
        )
        assert write_job.params["output_language"] == "en"

        write_job.status = JobStatus.SUCCEEDED
        write_job.active_key = None
        session.commit()

        _, review_job = writing_service.submit_review_job(
            script_id=script.id,
            page_nos=[1],
            ui_locale="zh",
        )
        assert review_job.params["output_language"] == "en"

        # 2) 显式角色提取 Job 冻结请求解析后的语言
        outline_service = OutlineService(repo)
        extract_job = outline_service.submit_character_extraction(
            project_id=project.id,
            outline_version_id=outline.id,
            output_language=AIOutputLanguage.ENGLISH,
            ui_locale="zh",
        )
        assert extract_job.params["output_language"] == "en"

        # 3) 生图准备 Job 冻结运行前覆盖语言（覆盖全局中文为英文）
        spec_service = ImageSpecService(ImageSpecRepository(session))
        _comp, spec_job = spec_service.submit_compile_task(
            script_id=script.id,
            shot_planner_preset_id=None,
            negative_prompt_preset_id=None,
            output_language=AIOutputLanguage.ENGLISH,
            ui_locale="zh",
        )
        assert spec_job.params["output_language"] == "en"
    finally:
        session.close()


def test_reference_visual_profile_cache_isolates_zh_and_en_and_compiles_bilingual_prompts(
    monkeypatch,
) -> None:
    """参考图视觉摘要按输出语言隔离缓存，且编译与输入协议同步输出中/英文模板。"""

    session = _memory_session()
    store = get_object_store()
    agent_calls: list[str] = []

    class FakeRefVisualAgent:
        def __init__(self, *, output_language=ResolvedOutputLanguage.ENGLISH, **_kwargs):
            self.output_language = output_language

        async def extract(self, missing, cached):
            del cached
            lang = (
                self.output_language.value
                if isinstance(self.output_language, ResolvedOutputLanguage)
                else str(self.output_language)
            )
            agent_calls.append(lang)
            profiles = []
            for source in missing:
                natural = (
                    "深色短发与琥珀色眼睛。" if lang == "zh" else "Short dark hair and amber eyes."
                )
                tags = ["深色短发", "琥珀色眼睛"] if lang == "zh" else ["short dark hair", "amber eyes"]
                profiles.append(
                    {
                        "kind": source["kind"],
                        "owner_id": source["owner_id"],
                        "data": {
                            "human": True,
                            "facts": [
                                {
                                    "kind": "head",
                                    "attribute": "hair",
                                    "polarity": "required",
                                    "views": ["identity_face", "identity_full_body", "identity_side", "identity_back"],
                                    "source_field": "appearance",
                                    "source_excerpt": "short dark hair",
                                    "options": [{"natural": natural, "tags": tags}],
                                    "default_index": 0,
                                    "selected": 0,
                                }
                            ],
                        },
                    }
                )
            return {"profiles": profiles}

    monkeypatch.setattr(
        "backend.agents.reference_visual_agent.ReferenceVisualAgent",
        FakeRefVisualAgent,
    )

    try:
        session.add(
            LLMConfig(
                name="Test LLM",
                provider=LLMProvider.OPENAI_COMPATIBLE,
                base_url="http://localhost/v1",
                model_names=["test-model"],
                default_model="test-model",
                api_key="test-key",
                is_active=True,
            )
        )
        project = ComicProject(title="Ref Lang Test")
        session.add(project)
        session.flush()
        char = ProjectCharacter(
            project_id=project.id,
            character_key="hero",
            name="Lin",
            appearance="short dark hair, amber eyes",
        )
        tool = ImageGenerationToolPreset(
            name="OpenAI Ref Tool",
            provider=ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
            api_base_url="https://api.invalid/v1",
            model="gpt-image-1",
            size="1024x1536",
            capabilities={
                "features": ["txt2img", "reference_image"],
                "reference_images": {
                    "max_images": 4,
                    "transport": "multipart",
                    "edit_endpoint_path": "/images/edits",
                    "image_field_name": "image[]",
                    "label_format": "image_N",
                },
            },
        )
        session.add_all([char, tool])
        session.flush()

        buf = io.BytesIO()
        Image.new("RGB", (32, 32), (80, 100, 140)).save(buf, format="PNG")
        ingested = ImageIngestService(session, store).ingest(buf.getvalue())
        face = VisualAsset(
            project_id=project.id,
            entity_type=VisualEntityType.CHARACTER,
            character_id=char.id,
            role=VisualAssetRole.IDENTITY_FACE,
            object_id=ingested.stored_object.id,
            sha256=ingested.sha256,
            mime_type="image/png",
            width=32,
            height=32,
            status=ApprovalStatus.APPROVED,
            source=VisualAssetSource.UPLOAD,
        )
        session.add(face)
        session.commit()

        service = ReferenceGenerationService(ReferenceGenerationRepository(session), store=store)
        common_kwargs = {
            "project_id": project.id,
            "entity_type": VisualEntityType.CHARACTER,
            "character_id": char.id,
            "tool_preset_id": tool.id,
            "roles": [VisualAssetRole.IDENTITY_BACK],
        }

        preview_zh = asyncio.run(
            service.preview_reference_prompts(
                **common_kwargs, output_language=ResolvedOutputLanguage.CHINESE
            )
        )
        assert preview_zh["output_language"] == "zh"
        assert preview_zh["visual_profiles"][0]["output_language"] == "zh"
        assert "绘制单一角色正背面的完整全身参考图" in preview_zh["prompts"]["identity_back"]["positive"]
        assert len(agent_calls) == 1

        # 同语言再次预览命中缓存
        preview_zh_cached = asyncio.run(
            service.preview_reference_prompts(
                **common_kwargs, output_language=ResolvedOutputLanguage.CHINESE
            )
        )
        assert preview_zh_cached["prompts"] == preview_zh["prompts"]
        assert len(agent_calls) == 1

        # 切换英文应重建摘要并输出英文构图提示词
        preview_en = asyncio.run(
            service.preview_reference_prompts(
                **common_kwargs, output_language=ResolvedOutputLanguage.ENGLISH
            )
        )
        assert preview_en["output_language"] == "en"
        assert preview_en["visual_profiles"][0]["output_language"] == "en"
        assert preview_en["visual_profiles"][0]["source_hash"] != preview_zh["visual_profiles"][0]["source_hash"]
        assert "Create one complete full-body reference of one character viewed directly from behind" in preview_en["prompts"]["identity_back"]["positive"]
        assert len(agent_calls) == 2

        # 中文参考图输入协议不混入英文模板
        spec_zh = {
            "prompt_language": "zh",
            "reference_target": {"category": "character", "key": "hero", "name": "Lin", "role": "identity_back"},
            "reference_inputs": {},
            "prompt": {"positive": "中文参考正文", "negative": ""},
        }
        items = [
            {
                "asset_id": face.id,
                "owner": {"category": "character", "key": "hero", "name": "Lin"},
                "purpose": "identity",
                "role": VisualAssetRole.IDENTITY_FACE.value,
            }
        ]
        apply_reference_prompt(spec_zh, deepcopy(items))
        assert "仅使用以下实际提供的输入图片" in spec_zh["prompt"]["positive"]
        assert "该参考图" in spec_zh["prompt"]["positive"]
        assert "the image" not in spec_zh["prompt"]["positive"]

        spec_en = {
            "prompt_language": "en",
            "reference_target": {"category": "character", "key": "hero", "name": "Lin", "role": "identity_back"},
            "reference_inputs": {},
            "prompt": {"positive": "English reference body", "negative": ""},
        }
        apply_reference_prompt(spec_en, deepcopy(items))
        assert "Use only the actually supplied images listed below to generate the requested single reference image." in spec_en["prompt"]["positive"]
        assert "the image" in spec_en["prompt"]["positive"]
        assert "rear head shape" in spec_en["prompt"]["positive"]
    finally:
        session.close()


def test_image_spec_compiler_uses_bilingual_templates() -> None:
    """BaseImageSpecCompiler 依据 output_language 使用对应中/英文编译模板，不混入另一语言固定句式。"""

    snapshot = {
        "page": {
            "page_no": 1,
            "summary": "Alice inspects the generator.",
            "characters": "Alice",
            "clothing": "Blue work coat",
            "scene": "Old workshop",
            "composition": "Medium shot",
            "character_action": "Checking gauges",
            "dialogue": "None",
            "scene_conditions": {
                "time_of_day": "night",
                "weather": "rain",
                "lighting": "warm desk lamp",
                "atmosphere": "tense",
            },
        },
        "characters": [
            {
                "character_key": "alice",
                "name": "Alice",
                "identity": {"appearance": "amber eyes", "negative_constraints": ""},
                "hairstyle": "short dark hair",
                "outfit": {
                    "name": "Work Coat",
                    "garment_components": ["blue work coat"],
                    "accessories": ["brass wrench"],
                    "color_palette": "navy and brass",
                },
                "visual_state": {"emotion": "focused"},
            }
        ],
        "scene": {
            "scene_key": "workshop",
            "name": "Workshop",
            "environment_details": "brick walls and iron pipes",
            "fixed_elements": ["iron workbench"],
            "lighting": "",
            "atmosphere": "",
            "negative_constraints": "",
        },
    }
    shot_plan = {
        "camera": {"shot_type": "medium shot", "angle": "eye level", "lens_mm": 50},
        "subjects": [
            {
                "character_key": "alice",
                "action": "checking gauges",
                "pose": "leaning forward",
                "expression": "focused",
                "gaze": "at the generator",
                "orientation": "three-quarter view",
                "control_requirements": [],
            }
        ],
        "scene": {
            "framing_notes": "generator behind Alice",
            "focal_point": "Alice",
            "negative_space": "upper right",
            "control_requirements": [],
        },
        "render_text": False,
    }
    compiler = compiler_for_prompt_type(ImagePromptType.HYBRID)

    compiled_zh = compiler.compile(
        snapshot=snapshot,
        shot_plan=shot_plan,
        negative_prompts={"tag_content": "", "natural_language_content": ""},
        source_hash="h-zh",
        output_language=ResolvedOutputLanguage.CHINESE,
    )
    compiled_en = compiler.compile(
        snapshot=snapshot,
        shot_plan=shot_plan,
        negative_prompts={"tag_content": "", "natural_language_content": ""},
        source_hash="h-en",
        output_language=ResolvedOutputLanguage.ENGLISH,
    )

    assert compiled_zh.spec["prompt_language"] == "zh"
    assert compiled_en.spec["prompt_language"] == "en"
    assert "采用以下镜头设置" in compiled_zh.spec["prompt"]["natural_language_text"]
    assert "Shot framing:" not in compiled_zh.spec["prompt"]["natural_language_text"]
    assert "Camera setup:" not in compiled_zh.spec["prompt"]["natural_language_text"]
    assert "Camera:" in compiled_en.spec["prompt"]["natural_language_text"]
    assert "采用以下镜头设置" not in compiled_en.spec["prompt"]["natural_language_text"]
