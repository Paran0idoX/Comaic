"""可配置规则与只读试审回归；所有模型响应使用合成数据。"""
import asyncio
from copy import deepcopy
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.agents.page_script_writer_agent import PageScriptWriterAgent
from backend.agents.script_supervisor_agent import ScriptSupervisorAgent
from backend.api import settings as settings_api
from backend.db.base import Base
from backend.db.engine import reset_engine
from backend.db.session import configure_database, get_session_factory
from backend.decision_clients.models import JevConfigInput
from backend.i18n.errors import AppError
from backend.models.comic import (
    AppSettings,
    ComicPage,
    ComicProject,
    ComicScript,
    ConversationSession,
    JevConfig,
    LLMConfig,
    OutlineVersion,
    ProjectCharacter,
    ProjectScene,
    ScriptSection,
    ScriptSectionCharacter,
)
from backend.models.enums import (
    ComicPageStatus,
    ScriptPlanStatus,
    ScriptSectionWritingStatus,
)
from backend.models.script_review_rules import ScriptReviewRule, ScriptReviewRuleSnapshot
from backend.models.time import utc_now
from backend.tests.jev_semantic_cases import review_context
from backend.tests.script_review_mock import assessment_page
from backend.tests.test_jev_supervisor import Decision, ENABLED, pages_context
from backend.utils.script_review_rule_loader import (
    default_script_review_rules,
    get_script_review_rule_snapshot,
)


def snapshot(disabled=(), custom=None):
    rules = [rule.model_copy(update={"enabled": rule.id not in disabled}) for rule in default_script_review_rules().rules]
    if custom:
        rules.append(custom)
    return ScriptReviewRuleSnapshot.from_rules(rules)


def extra_rule(**changes):
    return ScriptReviewRule(id=str(uuid4()), name="对白规则", criterion="对白必须简短且不能直接揭示谜底。", **changes)


@pytest.fixture
def rules_app(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    configure_database(engine=engine)
    from backend.main import validation_exception_handler
    app = FastAPI()
    app.include_router(settings_api.router)
    app.dependency_overrides[get_session_factory] = lambda: sessions
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    yield app, sessions
    reset_engine()
    engine.dispose()


def seed_page(sessions):
    """创建原剧本、锁定设定和实际绑定，试审不得改写这些数据。"""
    ctx = review_context()
    with sessions() as db:
        project = ComicProject(title="合成试审")
        db.add(project)
        db.flush()
        conversation = ConversationSession(project_id=project.id, thread_id="rule-trial")
        db.add(conversation)
        db.flush()
        outline = OutlineVersion(
            project_id=project.id,
            session_id=conversation.id,
            version_no=1,
            content=ctx["outline"],
            confirmed_at=utc_now(),
        )
        db.add(outline)
        db.flush()
        baseline = ProjectCharacter(
            project_id=project.id,
            **{
                k: v
                for k, v in ctx["outline_characters"][0].items()
                if k in ProjectCharacter.__table__.columns
            },
        )
        scene = ProjectScene(
            project_id=project.id,
            **{
                k: v
                for k, v in ctx["section_scenes"][0].items()
                if k in ProjectScene.__table__.columns
            },
        )
        script = ComicScript(
            project_id=project.id,
            outline_version_id=outline.id,
            title="合成试审剧本",
            total_pages=1,
            plan_status=ScriptPlanStatus.CONFIRMED,
            plan_confirmed_at=utc_now(),
        )
        db.add_all([baseline, scene, script])
        db.flush()
        section = ScriptSection(
            script_id=script.id,
            section_no=1,
            page_start=1,
            page_end=1,
            title=ctx["current_section"]["title"],
            description=ctx["current_section"]["description"],
            writing_status=ScriptSectionWritingStatus.COMPLETED,
        )
        section.scenes.append(scene)
        db.add(section)
        db.flush()
        char = ScriptSectionCharacter(
            section_id=section.id,
            character_id=baseline.id,
            **{
                k: v
                for k, v in ctx["section_characters"][0].items()
                if k in ScriptSectionCharacter.__table__.columns
            },
        )
        db.add(char)
        db.flush()
        page = ComicPage(
            project_id=project.id,
            script_id=script.id,
            section_id=section.id,
            planned_scene_id=scene.id,
            scene_id=scene.id,
            page_no=1,
            plan_beat=ctx["current_section"]["page_plan"][0]["beat"],
            plan_version=1,
            script_plan_version=1,
            status=ComicPageStatus.SCRIPT_READY,
            scene_conditions=ctx["pages"][0]["scene_conditions"],
            **{
                k: ctx["pages"][0][k]
                for k in ["visual_description", "composition", "temporary_state", "dialogue"]
            },
        )
        page.visual_characters = [char]
        db.add(page)
        db.commit()
        return page.id


def db_snapshot(sessions):
    with sessions() as db:
        return list(db.connection().connection.iterdump())


@pytest.mark.asyncio
async def test_settings_default_save_all_off_and_model_isolation(rules_app):
    app, sessions = rules_app
    with sessions() as db:
        db.add(AppSettings(id=1, system_prompts={"script_writer": "CUSTOM"}))
        db.add(JevConfig(id=1, api_key="test-only", script_supervisor_enabled=False))
        db.commit()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        result = (await client.get("/api/settings/script-review-rules")).json()
        assert len(result["rules"]) == 8 and all(rule["enabled"] for rule in result["rules"])
        rules = result["rules"] + [extra_rule().model_dump()]
        for rule in rules:
            rule["enabled"] = False
        rules[0]["criterion"] = "调整判定边界"
        response = await client.put("/api/settings/script-review-rules", json={"rules": rules})
        assert response.status_code == 200
        reloaded = (await client.get("/api/settings/script-review-rules")).json()
        assert reloaded == response.json() and not any(r["enabled"] for r in reloaded["rules"])
        assert reloaded["defaults"][0]["criterion"] != "调整判定边界"
    with sessions() as db:
        assert db.get(AppSettings, 1).system_prompts == {"script_writer": "CUSTOM"}
        assert db.get(JevConfig, 1).api_key == "test-only" and not db.get(JevConfig, 1).script_supervisor_enabled
        assert db.scalar(select(LLMConfig)) is None
    assert not get_script_review_rule_snapshot().enabled


@pytest.mark.parametrize("problem", ["duplicate", "missing", "blank", "id", "extra", "boolean"])
@pytest.mark.asyncio
async def test_invalid_rule_update_is_atomic(rules_app, problem):
    app, sessions = rules_app
    rules = [rule.model_dump() for rule in default_script_review_rules().rules]
    if problem == "duplicate":
        rules.append(deepcopy(rules[0]))
    if problem == "missing":
        rules.pop()
    if problem == "blank":
        rules[0]["criterion"] = "  "
    if problem == "id":
        rules[0]["id"] = "unknown-rule"
    if problem == "extra":
        rules[0]["source"] = "arbitrary"
    if problem == "boolean":
        rules[0]["enabled"] = "true"
    before = db_snapshot(sessions)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.put("/api/settings/script-review-rules", json={"rules": rules})
    assert response.status_code == 422 and db_snapshot(sessions) == before


@pytest.mark.asyncio
async def test_disabled_rules_omitted_custom_is_independent_and_snapshots_frozen(monkeypatch):
    rule = extra_rule()
    shared = snapshot(disabled=("single_moment",), custom=rule)
    decision = Decision()
    supervisor = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED, decision_client=decision, rules_snapshot=shared)
    monkeypatch.setattr("backend.agents.page_script_writer_agent.create_structured_agent", lambda **kw: object())
    writer = PageScriptWriterAgent(llm=object(), rules_snapshot=shared)
    assert writer.rules_snapshot is supervisor.rules_snapshot
    assert rule.criterion in writer.prompt and rule.criterion in supervisor.prompt
    await supervisor.review_section_pages(**pages_context(1))
    assert len(decision.calls) == 8
    assert all("single_moment" not in questions and len(questions) == 1 for _, questions in decision.calls)
    state, questions = next(call for call in decision.calls if rule.id in call[1])
    assert "review_rules" not in state and len(state["selected_contexts"]) == 10
    assert questions[rule.id].criteria["pass"]["criterion"] == rule.criterion
    with pytest.raises(Exception):
        shared.rules[0].enabled = False


@pytest.mark.asyncio
async def test_all_disabled_does_not_even_read_chat_config(monkeypatch):
    shared = ScriptReviewRuleSnapshot.from_rules([r.model_copy(update={"enabled": False}) for r in default_script_review_rules().rules])
    monkeypatch.setattr("backend.llm_clients.factory.get_active_chat_config_snapshot", lambda **kw: pytest.fail("chat snapshot created"))
    decision = Decision(failure=AssertionError("Jev called"))
    agent = ScriptSupervisorAgent(jev_config=ENABLED, decision_client=decision, rules_snapshot=shared)
    result = await agent.review_section_pages(**pages_context())
    assert all(r["review_source"] == "structural" and r["summary_code"] == "script.review.semantic_disabled" for r in result["reviews"])
    assert agent.llm is None and agent._agent is None and not decision.calls


@pytest.mark.parametrize("ids", [[], ["single_moment"], ["not-enabled"], ["single_space", "single_space"]])
@pytest.mark.asyncio
async def test_llm_cannot_reject_disabled_or_unidentified_rules(ids):
    agent = ScriptSupervisorAgent(llm=object(), jev_config=JevConfigInput(), rules_snapshot=snapshot(disabled=("single_moment",)), max_structured_retries=1)

    class LLM:
        async def ainvoke(self, *a, **kw):
            return {
                "structured_response": {
                    "reviews": [
                        {
                            "page_no": 1,
                            "rule_results": [
                                {"rule_id": item_id, "decision": "blocked", "reason": "违规", "revision_suggestions": ["修正"], "evidence": []}
                                for item_id in ids
                            ],
                        }
                    ]
                }
            }

    agent._agent = LLM()
    with pytest.raises(AppError, match="script.review.response_invalid"):
        await agent.review_section_pages(**pages_context(1))


@pytest.mark.asyncio
async def test_custom_violation_triggers_llm_and_minimal_feedback():
    rule = extra_rule()
    agent = ScriptSupervisorAgent(llm=object(), jev_config=JevConfigInput(), rules_snapshot=snapshot(custom=rule))

    class LLM:
        async def ainvoke(self, *a, **kw):
            return {
                "structured_response": {
                    "reviews": [
                        assessment_page(pages_context(1)["pages"][0], agent.rules_snapshot, blocked=[rule.id], field="dialogue")
                    ]
                }
            }

    agent._agent = LLM()
    result = await agent.review_section_pages(**pages_context(1))
    assert result["reviews"][0]["violated_rule_ids"] == [rule.id] and result["reviews"][0]["review_source"] == "llm"


@pytest.mark.asyncio
async def test_trial_unsaved_all_off_is_readonly_and_checks_structure(rules_app, monkeypatch):
    app, sessions = rules_app
    page_id = seed_page(sessions)
    rules = [{**r.model_dump(), "enabled": False} for r in default_script_review_rules().rules]
    before = db_snapshot(sessions)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/settings/script-review-rules/test", json={"page_id": page_id, "rules": rules})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["review"]["review_source"] == "structural" and body["review"]["passed"]
        assert body["jev"]["status"] == body["llm"]["status"] == "skipped"
        assert body["jev"]["model"] is None and body["jev"]["usage"] is None
    assert db_snapshot(sessions) == before
    with sessions() as db:
        db.get(ComicPage, page_id).scene_id = None
        db.commit()
    before = db_snapshot(sessions)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        body = (await client.post("/api/settings/script-review-rules/test", json={"page_id": page_id, "rules": rules})).json()
        assert not body["review"]["passed"] and body["structural"]["status"] == "failed"
    assert db_snapshot(sessions) == before


@pytest.mark.asyncio
async def test_trial_jev_metadata_and_manual_scene_are_readonly(rules_app, monkeypatch):
    app, sessions = rules_app
    page_id = seed_page(sessions)
    with sessions() as db:
        db.add(JevConfig(id=1, api_key="test-only", script_supervisor_enabled=True))
        page = db.get(ComicPage, page_id)
        scene = ProjectScene(
            project_id=page.project_id,
            scene_key="hall",
            name="走廊",
            environment_details="灰石走廊",
        )
        db.add(scene)
        db.flush()
        page.scene_id = scene.id
        page.visual_description = "林澄站在灰石走廊内，右手握着铜钥匙。"
        db.commit()
    decision = Decision()
    monkeypatch.setattr("backend.decision_clients.jev.JevClient.evaluate", lambda self, state, questions: decision.evaluate(state, questions))
    before = db_snapshot(sessions)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/settings/script-review-rules/test", json={"page_id": page_id})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["review"]["review_source"] == "jev"
    assert body["jev"]["model"] == "jev-1.13.0" and len(body["jev"]["rule_results"]) == 8
    assert body["llm"]["status"] == "skipped" and body["llm"]["rule_results"] == []
    state = next(state for state, questions in decision.calls if "scene_constraints" in questions)
    assert state["context"]["scenes"][0]["scene_key"] == "hall"
    assert db_snapshot(sessions) == before  # 包括缺少聊天配置时不得初始化写库


@pytest.mark.parametrize("problem", ["missing", "duplicate", "inconsistent"])
@pytest.mark.asyncio
async def test_trial_llm_diagnostics_require_complete_consistent_results(problem):
    agent = ScriptSupervisorAgent(llm=object(), jev_config=JevConfigInput(), rules_snapshot=snapshot(), include_rule_results=True, max_structured_retries=1)
    checks = [{"rule_id": r.id, "decision": "pass", "reason": "满足该项"} for r in agent.rules_snapshot.enabled]
    if problem == "missing":
        checks.pop()
    if problem == "duplicate":
        checks[-1] = deepcopy(checks[0])
    if problem == "inconsistent":
        checks[0]["decision"] = "blocked"

    class LLM:
        async def ainvoke(self, *a, **kw):
            return {"structured_response": {"reviews": [{"page_no": 1, "rule_results": checks}]}}

    agent._agent = LLM()
    with pytest.raises(AppError, match="script.review.response_invalid"):
        await agent.review_section_pages(**pages_context(1))


@pytest.mark.asyncio
async def test_trial_disconnect_cancels_pending_work(monkeypatch, rules_app):
    app, sessions = rules_app
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def trial(*a, **kw):
        entered.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    monkeypatch.setattr("backend.services.script_writing_service.ScriptWritingService.trial_review_page", trial)

    class Request:
        async def receive(self):
            await entered.wait()
            return {"type": "http.disconnect"}

    with sessions() as db:
        response = await settings_api.test_script_review_rules(
            settings_api.TestScriptReviewRulesRequest(page_id=1),
            Request(),
            session=db,
        )
    assert response.status_code == 204
    assert cancelled.is_set()
