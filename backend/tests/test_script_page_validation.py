"""页面视觉引用校验、单页重试与 Step 2 单页写稿的离线回归。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from backend.agents.page_script_writer_agent import PageScriptWriterAgent
from backend.models.comic import (
    ComicPage,
    ComicProject,
    ComicScript,
    LLMConfig,
    OutlineVersion,
    ProjectCharacter,
    ProjectScene,
    ScriptSection,
    ScriptSectionCharacter,
)
from backend.models.enums import (
    ComicPageStatus,
    JobStatus,
    LLMProvider,
    OutlineVersionStatus,
    PageScriptReviewStatus,
    ScriptPlanStatus,
)
from backend.repositories.comic_repository import ComicRepository
from backend.services.script_plan_service import ScriptPlanService
from backend.services.script_writing_service import ScriptWritingService, SectionSnapshot
from backend.tests.job_test_helpers import (
    run_script_planning_job,
    run_script_writing_job,
)


def _visible_character_context():
    return {
        "scenes": [{"scene_key": "bookshop"}],
        "characters": [
            {"character_key": "lin_cheng", "name": "林澄"},
            {"character_key": "chen_yan", "name": "陈砚"},
        ],
        "page_plan": [{"page_no": 1, "scene_key": "bookshop", "beat": "进门"}],
    }


def _visible_character_page(**changes):
    """保留文本提及多名角色但仅绑定部分 key 的样例，验证不再使用正则硬拦截。"""

    return {
        "section_no": 1,
        "page_no": 1,
        "scene_key": "bookshop",
        "scene_conditions": {
            "time_of_day": "day",
            "weather": "clear",
            "lighting": "daylight",
            "atmosphere": "quiet",
        },
        "character_keys": ["lin_cheng"],
        "summary": "林澄进入旧书店。",
        "characters": (
            "林澄，26岁东亚女性，送件人，安静克制，进门时神情专注，脸颊与短发带轻微雨气；"
            "陈砚，55岁东亚男性，旧书店主人，高瘦，沉稳，从书架前转身，投来询问的目光。"
        ),
        "clothing": "两人保持当前服装。",
        "scene": "旧书店。",
        "composition": "右侧为敞开的门与进入的林澄，左侧为书架前的陈砚。",
        "character_action": "两人目光相接。",
        "dialogue": "无",
        **changes,
    }


def test_persist_generated_page_checks_character_keys_without_text_regex(db_session) -> None:
    project = ComicProject(title="Page Validation")
    db_session.add(project)
    db_session.flush()
    scene = ProjectScene(project_id=project.id, scene_key="bookshop", name="旧书店")
    c1 = ProjectCharacter(
        project_id=project.id,
        character_key="lin_cheng",
        name="林澄",
        appearance="短黑发",
    )
    c2 = ProjectCharacter(
        project_id=project.id,
        character_key="chen_yan",
        name="陈砚",
        appearance="高瘦戴眼镜",
    )
    script = ComicScript(
        project_id=project.id,
        title="S1",
        total_pages=1,
        plan_status=ScriptPlanStatus.CONFIRMED,
    )
    db_session.add_all([scene, c1, c2, script])
    db_session.flush()
    section = ScriptSection(script_id=script.id, section_no=1, page_start=1, page_end=1)
    section.scenes.append(scene)
    db_session.add(section)
    db_session.flush()
    sc1 = ScriptSectionCharacter(section_id=section.id, character_id=c1.id)
    sc2 = ScriptSectionCharacter(section_id=section.id, character_id=c2.id)
    page = ComicPage(
        project_id=project.id,
        script_id=script.id,
        section_id=section.id,
        page_no=1,
        planned_scene_id=scene.id,
        plan_beat="进门",
    )
    db_session.add_all([sc1, sc2, page])
    db_session.commit()

    service = ScriptWritingService(ComicRepository(db_session))
    saved_both = service.persist_generated_page(
        script_id=script.id,
        section_id=section.id,
        page_payload=_visible_character_page(character_keys=["lin_cheng", "chen_yan"]),
        commit=True,
    )
    assert saved_both["character_keys"] == ["chen_yan", "lin_cheng"]

    # 文本中提及未绑定角色不再触发正则硬拦截；仅校验 key 属于当前分段。
    saved_one = service.persist_generated_page(
        script_id=script.id,
        section_id=section.id,
        page_payload=_visible_character_page(character_keys=["lin_cheng"]),
        commit=True,
    )
    assert saved_one["character_keys"] == ["lin_cheng"]

    with pytest.raises(ValueError, match="ghost"):
        ScriptWritingService._validate_page_visual_references(
            pages=[_visible_character_page(character_keys=["ghost"])],
            visual_context=_visible_character_context(),
        )


def test_characters_mentioning_unlisted_name_does_not_fail_regex_check() -> None:
    ScriptWritingService._validate_page_visual_references(
        pages=[
            _visible_character_page(
                characters="苏晚站在玄关，与陈砚隔着一堵薄墙。",
                character_keys=["lin_cheng"],
            )
        ],
        visual_context=_visible_character_context(),
    )


@pytest.mark.asyncio
async def test_writer_retries_only_invalid_page_with_invalid_character_key_feedback() -> None:
    """非法 character_key 进入单页重试闭环，不生成其它页。"""

    calls = []

    class Writer:
        async def generate_page(self, **kwargs):
            calls.append(kwargs)
            keys = ["unknown_char"] if len(calls) == 1 else ["lin_cheng", "chen_yan"]
            return [_visible_character_page(character_keys=keys)]

    section = SectionSnapshot(
        id=1,
        script_id=2,
        section_no=1,
        page_start=1,
        page_end=10,
        title="书店",
        description="到访",
        writing_status="writing",
    )
    cancelled, page, events = await ScriptWritingService._generate_page_payload(
        writer_agent=Writer(),
        cancel_token=asyncio.Event(),
        outline="测试大纲",
        total_pages=50,
        section=section,
        page_no=1,
        visual_context=_visible_character_context(),
        project_characters=[],
        previous_context={},
        user_requirement="",
        current_pages=[],
        is_revision=False,
        feedback="",
    )
    assert not cancelled
    assert page is not None and page["character_keys"] == ["lin_cheng", "chen_yan"]
    assert len(calls) == 2
    assert all(call["target_page_no"] == 1 for call in calls)
    assert "unknown_char" in calls[1]["feedback"]
    assert any(
        payload.get("code") == "script.page.validation_failed"
        for _name, payload in events
    )


def test_writer_input_lists_exact_allowed_visual_keys() -> None:
    """把允许 key 放在输入前部，降低模型沿用上一分段场景的概率。"""

    prompt = PageScriptWriterAgent._build_section_input(
        outline="测试大纲",
        total_pages=50,
        current_section={"section_no": 8, "page_start": 36, "page_end": 40},
        target_page_no=36,
        section_scenes=[
            {"scene_key": "hidden_staircase", "name": "隐藏楼梯"},
            {"scene_key": "corridor_outside", "name": "走廊"},
        ],
        section_characters=[{"character_key": "lin_lan", "name": "林岚"}],
        previous_context={},
        outline_characters=[],
        user_requirement="",
        feedback="",
        is_revision=False,
        current_pages=[],
    )

    assert (
        "本页 scene_key 允许值（只能逐字复制其中一个）：hidden_staircase、corridor_outside"
        in prompt
    )
    assert (
        "本页 character_keys 允许值（只能逐字复制，或无角色时返回空数组）：lin_lan"
        in prompt
    )


def test_visual_reference_feedback_lists_allowed_scene_keys() -> None:
    """校验失败反馈必须给出可用 key，才能让同页重试形成有效闭环。"""

    with pytest.raises(ValueError) as exc_info:
        ScriptWritingService._validate_page_visual_references(
            pages=[
                {
                    "page_no": 36,
                    "scene_key": "hidden_office",
                    "scene_conditions": {"time_of_day": "day"},
                    "character_keys": ["lin_lan"],
                    "characters": "林岚",
                }
            ],
            visual_context={
                "scenes": [
                    {"scene_key": "hidden_staircase"},
                    {"scene_key": "corridor_outside"},
                ],
                "characters": [{"character_key": "lin_lan"}],
            },
        )

    message = str(exc_info.value)
    assert "hidden_office" in message
    assert "corridor_outside, hidden_staircase" in message


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_first_plan", [False, True])
async def test_single_page_writing_after_plan_saves_supervisor_passed_status(
    db_session, monkeypatch, invalid_first_plan
) -> None:
    """两步流程下规划重试 + 确认后按 page_nos=[3] 单页写作，第 3 页落成 passed 其余页保持 planned。"""

    db_session.add(
        LLMConfig(
            name="Validation LLM",
            provider=LLMProvider.OPENAI_COMPATIBLE,
            base_url="http://localhost/v1",
            model_names=["test-model"],
            default_model="test-model",
            api_key="test-key",
            is_active=True,
        )
    )
    project = ComicProject(title="Single Page Writing")
    db_session.add(project)
    db_session.flush()
    outline = OutlineVersion(
        project_id=project.id,
        version_no=1,
        content="5-page outline.",
        status=OutlineVersionStatus.ACTIVE,
        confirmed_at=datetime.now(timezone.utc),
    )
    hero = ProjectCharacter(
        project_id=project.id,
        character_key="hero",
        name="Hero",
        appearance="dark hair",
    )
    db_session.add_all([outline, hero])
    db_session.commit()

    repository = ComicRepository(db_session)
    plan_service = ScriptPlanService(repository)
    writing_service = ScriptWritingService(repository)
    planning_calls = []
    valid_page_plan = [
        {"page_no": pno, "scene_key": "single_scene", "beat": f"beat {pno}"}
        for pno in range(1, 6)
    ]

    class Planner:
        async def generate_section_plan(self, **kwargs):
            planning_calls.append(kwargs)
            if invalid_first_plan and len(planning_calls) == 1:
                planned_pages = [
                    {**valid_page_plan[0], "scene_key": "missing_campus"},
                    *valid_page_plan[1:],
                ]
            else:
                planned_pages = valid_page_plan
            return [
                {
                    "section_no": 1,
                    "page_start": 1,
                    "page_end": 5,
                    "title": "全段",
                    "description": "剧情",
                    "scenes": [
                        {
                            "scene_key": "single_scene",
                            "name": "Room",
                            "environment_details": "fixed desk",
                        }
                    ],
                    "characters": [
                        {
                            "character_key": "hero",
                            "name": "Hero",
                            "section_role": "protagonist",
                        }
                    ],
                    "page_plan": planned_pages,
                }
            ]

    page_payload = {
        "section_no": 1,
        "page_no": 3,
        "scene_conditions": {
            "time_of_day": "day",
            "weather": "",
            "lighting": "",
            "atmosphere": "",
        },
        "scene_key": "single_scene",
        "character_keys": ["hero"],
        "summary": "summary",
        "characters": "Hero",
        "clothing": "coat",
        "scene": "room",
        "composition": "medium shot",
        "character_action": "stands",
        "dialogue": "none",
    }

    class Writer:
        async def generate_page(self, **kwargs):
            assert kwargs["target_page_no"] == 3
            assert kwargs["current_section"]["page_plan"] == valid_page_plan
            return [dict(page_payload)]

    class Supervisor:
        @staticmethod
        def review_input_fingerprint(**kwargs):
            return f"fp-{kwargs['page']['page_no']}"

        async def review_section_pages(self, **kwargs):
            assert kwargs["current_section"]["page_plan"] == valid_page_plan
            return {
                "passed": True,
                "reviews": [{"page_no": 3, "passed": True, "summary": "ok"}],
            }

    monkeypatch.setattr(
        "backend.services.script_plan_service.ScriptPlanningAgent",
        lambda **_kw: Planner(),
    )
    monkeypatch.setattr(
        "backend.services.script_writing_service.PageScriptWriterAgent",
        lambda **_kw: Writer(),
    )
    monkeypatch.setattr(
        "backend.services.script_writing_service.ScriptSupervisorAgent",
        lambda **_kw: Supervisor(),
    )

    script = plan_service.create_script(
        project_id=project.id,
        outline_version_id=outline.id,
        total_pages=5,
    )
    _, plan_job = plan_service.submit_planning_job(script_id=script.id)
    final_plan, _ = await run_script_planning_job(db_session, plan_job.id)
    assert final_plan.status == JobStatus.SUCCEEDED
    assert len(planning_calls) == (2 if invalid_first_plan else 1)
    if invalid_first_plan:
        assert "missing_campus" in planning_calls[1]["feedback"]

    plan_service.confirm_plan(script_id=script.id)
    _, write_job = writing_service.submit_writing_job(script_id=script.id, page_nos=[3])
    final_write, _ = await run_script_writing_job(db_session, write_job.id)
    assert final_write.status == JobStatus.SUCCEEDED

    pages_by_no = {p.page_no: p for p in repository.list_script_pages(script.id)}
    assert pages_by_no[3].status == ComicPageStatus.SCRIPT_READY
    assert pages_by_no[3].script_review_status == PageScriptReviewStatus.PASSED
    for other_no in (1, 2, 4, 5):
        assert pages_by_no[other_no].status == ComicPageStatus.PLANNED
        assert pages_by_no[other_no].summary is None
