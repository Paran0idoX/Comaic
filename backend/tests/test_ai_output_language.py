"""AI 文本输出语言全链路回归测试：迁移、全局配置、解析优先级、8 个 Agent 协议与双语编译。"""

from __future__ import annotations

import asyncio
from copy import deepcopy
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient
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
    AppSettings,
    ComicProject,
    ConversationSession,
    OutlineVersion,
)
from backend.models.enums import (
    AIOutputLanguage,
    ImagePromptType,
    OutlineVersionStatus,
    ReferenceProfileKind,
    ResolvedOutputLanguage,
    SessionPurpose,
    VisualAssetRole,
)
from backend.models.script_review_rules import ScriptReviewRuleSnapshot
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.services.image_spec_compilers import compiler_for_prompt_type
from backend.services.image_spec_service import ImageSpecService
from backend.services.outline_service import OutlineService
from backend.services.reference_prompt_service import apply_reference_prompt
from backend.services.references.profiles import ReferenceVisualProfileService
from backend.services.references.prompt_compiler import ReferencePromptCompiler
from backend.services.script_service import ScriptService
from backend.tests.test_image_spec_service import FakeShotPlannerAgent, _seed_project, _session
from backend.tests.test_reference_generation_service import reference_fixture  # noqa: F401
from backend.tests.test_reference_image_service import catalog_fixture, _selection, _face, _image_tool
from backend.utils.output_language import (
    build_output_language_protocol,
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


def test_migration_0003_upgrades_existing_rows_downgrades_cleanly_and_checks_zero_diff(
    tmp_path: Path,
) -> None:
    """0003_ai_output_language 迁移应为既有记录回填安全默认值，并支持回滚、重升与零差异校验。"""

    database = tmp_path / "migration-0003.sqlite3"
    _run_python_with_db(
        "from alembic import command; from alembic.config import Config; "
        "command.upgrade(Config('alembic.ini'), '0002_gemini_provider_enum')",
        database,
    )

    timestamp = "2026-12-13T00:00:00+00:00"
    with sqlite3.connect(database) as conn:
        conn.execute(
            "INSERT INTO app_settings (id, script_section_max_concurrency, system_prompts, script_review_rules, created_at, updated_at) "
            "VALUES (1, 7, '{}', NULL, ?, ?)",
            (timestamp, timestamp),
        )
        conn.execute(
            "INSERT INTO comic_project (id, title, created_at, updated_at) VALUES (1, 'Legacy', ?, ?)",
            (timestamp, timestamp),
        )
        conn.execute(
            "INSERT INTO reference_visual_profile "
            "(project_id, kind, owner_id, source_hash, format_version, revision, data, created_at, updated_at) "
            "VALUES (1, 'character', 11, ?, 1, 1, '{}', ?, ?)",
            ("b" * 64, timestamp, timestamp),
        )
        conn.commit()

    _run_python_with_db(
        "from alembic import command; from alembic.config import Config; "
        "cfg = Config('alembic.ini'); command.upgrade(cfg, 'head'); command.check(cfg)",
        database,
    )

    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0003_ai_output_language"
        app_row = conn.execute(
            "SELECT script_section_max_concurrency, ai_output_language FROM app_settings WHERE id = 1"
        ).fetchone()
        assert app_row == (7, "follow_ui")
        profile_lang = conn.execute(
            "SELECT output_language FROM reference_visual_profile WHERE owner_id = 11"
        ).fetchone()[0]
        assert profile_lang == "en"

    _run_python_with_db(
        "from alembic import command; from alembic.config import Config; "
        "cfg = Config('alembic.ini'); command.downgrade(cfg, '0002_gemini_provider_enum')",
        database,
    )
    with sqlite3.connect(database) as conn:
        app_cols = {row[1] for row in conn.execute("PRAGMA table_info(app_settings)").fetchall()}
        profile_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(reference_visual_profile)").fetchall()
        }
        assert "ai_output_language" not in app_cols
        assert "output_language" not in profile_cols
        assert conn.execute("SELECT script_section_max_concurrency FROM app_settings WHERE id = 1").fetchone()[0] == 7

    _run_python_with_db(
        "from alembic import command; from alembic.config import Config; "
        "cfg = Config('alembic.ini'); command.upgrade(cfg, 'head'); command.check(cfg)",
        database,
    )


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


def test_job_params_freeze_output_language_and_continue_inherits_previous_language() -> None:
    """脚本批量、续跑、复审、大纲快照与生图准备均在提交事务内冻结解析后的 output_language。"""

    session = _session()
    try:
        task, _pages = _seed_project(session)
        task.outline_version.confirmed_at = task.created_at
        session.commit()

        repo = ComicRepository(session)
        repo.update_app_settings(ai_output_language=AIOutputLanguage.ENGLISH)

        script_service = ScriptService(repo)
        # 1) 批量提交按全局默认冻结为 en
        batch_task, batch_job = script_service.submit_batch_script_task(
            project_id=task.project_id,
            total_pages=2,
            outline_version_id=task.outline_version_id,
            ui_locale="zh",
        )
        assert batch_job.params["output_language"] == "en"

        # 结束该 Job 以便测试续跑继承
        batch_job.status = batch_job.status.__class__.SUSPENDED
        batch_job.active_key = None
        batch_task.status = batch_task.status.__class__.SUSPENDED
        # 即使此后全局默认改为中文，续跑未覆盖时仍沿用原批次冻结语言 en
        repo.update_app_settings(ai_output_language=AIOutputLanguage.CHINESE)
        session.commit()

        _continued_task, cont_job = script_service.submit_continue_script_task(
            task_id=batch_task.id,
            ui_locale="zh",
        )
        assert cont_job.params["output_language"] == "en"

        # 2) 大纲快照 Job 冻结请求解析后的语言
        outline_service = OutlineService(repo)
        snap_job = outline_service.submit_outline_snapshot(
            thread_id=task.outline_version.session.thread_id,
            outline="Updated English outline",
            user_message="Update",
            output_language=ResolvedOutputLanguage.ENGLISH,
        )
        assert snap_job.params["output_language"] == "en"

        # 3) 生图准备 Job 冻结运行前覆盖语言（覆盖全局中文为英文）
        spec_service = ImageSpecService(ImageSpecRepository(session))
        _comp, spec_job = spec_service.submit_compile_task(
            task_id=task.id,
            shot_planner_preset_id=None,
            negative_prompt_preset_id=None,
            output_language=AIOutputLanguage.ENGLISH,
            ui_locale="zh",
        )
        assert spec_job.params["output_language"] == "en"
    finally:
        session.close()


def test_reference_visual_profile_cache_isolates_zh_and_en_and_compiles_bilingual_prompts(
    catalog_fixture,
) -> None:
    """参考图视觉摘要按输出语言隔离缓存，且编译与输入协议同步输出中/英文模板。"""

    f = catalog_fixture
    face = _face(f)
    tool = _image_tool(f)
    sel_zh = {**_selection(f, (VisualAssetRole.IDENTITY_BACK,), tool_preset_id=tool.id), "output_language": ResolvedOutputLanguage.CHINESE}
    sel_en = {**_selection(f, (VisualAssetRole.IDENTITY_BACK,), tool_preset_id=tool.id), "output_language": ResolvedOutputLanguage.ENGLISH}

    preview_zh = asyncio.run(f["service"].preview_reference_prompts(**sel_zh))
    assert preview_zh["output_language"] == "zh"
    assert preview_zh["visual_profiles"][0]["output_language"] == "zh"
    assert "绘制单一角色正背面的完整全身参考图" in preview_zh["prompts"]["identity_back"]["positive"]
    assert len(f["agent_calls"]) == 1

    # 同语言再次预览命中缓存
    preview_zh_cached = asyncio.run(f["service"].preview_reference_prompts(**sel_zh))
    assert preview_zh_cached["prompts"] == preview_zh["prompts"]
    assert len(f["agent_calls"]) == 1

    # 切换英文应重建摘要并输出英文构图提示词
    preview_en = asyncio.run(f["service"].preview_reference_prompts(**sel_en))
    assert preview_en["output_language"] == "en"
    assert preview_en["visual_profiles"][0]["output_language"] == "en"
    assert preview_en["visual_profiles"][0]["source_hash"] != preview_zh["visual_profiles"][0]["source_hash"]
    assert "Create one complete full-body reference of one character viewed directly from behind" in preview_en["prompts"]["identity_back"]["positive"]
    assert len(f["agent_calls"]) == 2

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
