"""规划地点覆盖、关系表持久化快照和审查修订的离线回归，不调用真实模型。"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone

import pytest

from backend.agents.page_script_writer_agent import PageScriptWriterAgent
from backend.agents.script_review_context import build_review_facts
from backend.agents.script_supervisor_agent import ScriptSupervisorAgent
from backend.models.comic import ComicProject, LLMConfig, OutlineVersion
from backend.models.enums import (
    JobStatus,
    LLMProvider,
    OutlineVersionStatus,
    ScriptPlanStatus,
)
from backend.repositories.comic_repository import ComicRepository
from backend.services.script_plan_service import ScriptPlanService
from backend.services.script_writing_service import ScriptWritingService
from backend.tests.job_test_helpers import (
    run_script_planning_job,
    run_script_writing_job,
)


def _seed_project_and_outline(session):
    session.add(
        LLMConfig(
            name="Plan Contract LLM",
            provider=LLMProvider.OPENAI_COMPATIBLE,
            base_url="http://localhost/v1",
            model_names=["test-model"],
            default_model="test-model",
            api_key="test-key",
            is_active=True,
        )
    )
    project = ComicProject(title="Planning Contract")
    session.add(project)
    session.flush()
    outline = OutlineVersion(
        project_id=project.id,
        version_no=1,
        content="Campus story outline.",
        status=OutlineVersionStatus.ACTIVE,
        confirmed_at=datetime.now(timezone.utc),
    )
    session.add(outline)
    session.commit()
    return project, outline


def _section_plan():
    return {
        "section_no": 1,
        "page_start": 1,
        "page_end": 2,
        "title": "Campus",
        "description": "Establish the campus, then show a student in the classroom.",
        "scenes": [
            {
                "scene_key": "campus",
                "name": "Campus",
                "environment_details": "open lawn and campus buildings",
                "reference_subject_key": None,
            },
            {
                "scene_key": "classroom",
                "name": "Classroom",
                "environment_details": "fixed desks and blackboard",
                "reference_subject_key": None,
            },
        ],
        "characters": [],
        "page_plan": [
            {
                "page_no": 2,
                "scene_key": "classroom",
                "beat": "A student sits beside a notebook.",
            },
            {
                "page_no": 1,
                "scene_key": "campus",
                "beat": "The rain-soaked campus is empty.",
            },
        ],
    }


def test_page_plan_survives_normalization_and_new_locations_are_allowed():
    sections = ScriptPlanService.normalize_and_validate_ai_plan(
        raw_sections=[_section_plan()],
        total_pages=2,
        project_characters=[],
        scene_catalog=[],
    )
    assert [item["page_no"] for item in sections[0]["page_plan"]] == [1, 2]
    assert [item["scene_key"] for item in sections[0]["page_plan"]] == [
        "campus",
        "classroom",
    ]
    assert all(scene["reference_subject_key"] is None for scene in sections[0]["scenes"])


@pytest.mark.parametrize(
    "invalid_plan,error",
    [
        (None, "must define page_plan"),
        ([], "must define page_plan"),
        ({"page_no": 1}, "must define page_plan"),
        (["campus"], "must be an object"),
        ([{"page_no": 1, "scene_key": "campus", "beat": "rain"}], "missing pages"),
        (
            [{"page_no": 1, "scene_key": "campus", "beat": "rain"}] * 2,
            "invalid or duplicate",
        ),
        (
            [{"page_no": 3, "scene_key": "campus", "beat": "rain"}],
            "invalid or duplicate",
        ),
        (
            [{"page_no": 1, "scene_key": "missing_campus", "beat": "rain"}],
            "not defined in section",
        ),
        (
            [{"page_no": 1, "scene_key": "campus", "beat": "  "}],
            "missing core beat",
        ),
    ],
)
def test_invalid_page_plan_is_rejected_before_locking(invalid_plan, error):
    section = {**_section_plan(), "page_plan": invalid_plan}
    with pytest.raises(ValueError, match=error):
        ScriptPlanService.normalize_and_validate_ai_plan(
            raw_sections=[section],
            total_pages=2,
            project_characters=[],
            scene_catalog=[],
        )


def test_unknown_project_character_key_is_rejected_in_ai_plan():
    section = {
        **_section_plan(),
        "characters": [
            {
                "character_key": "ghost",
                "name": "Ghost",
                "section_role": "intruder",
            }
        ],
    }
    with pytest.raises(ValueError, match="unknown character_key 'ghost'"):
        ScriptPlanService.normalize_and_validate_ai_plan(
            raw_sections=[section],
            total_pages=2,
            project_characters=[{"character_key": "alice", "name": "Alice"}],
            scene_catalog=[],
        )


def test_persisted_page_plan_reaches_writer_and_supervisor_after_reload(db_session):
    project, outline = _seed_project_and_outline(db_session)
    repository = ComicRepository(db_session)
    plan_service = ScriptPlanService(repository)
    writing_service = ScriptWritingService(repository)

    script = plan_service.create_script(
        project_id=project.id,
        outline_version_id=outline.id,
        total_pages=2,
    )
    normalized = ScriptPlanService.normalize_and_validate_ai_plan(
        raw_sections=[_section_plan()],
        total_pages=2,
        project_characters=[],
        scene_catalog=[],
    )
    plan_service.persist_ai_section_plan(
        script_id=script.id,
        normalized_sections=normalized,
    )
    db_session.expire_all()

    section = repository.list_script_sections(script.id, include_pages=True)[0]
    locked = writing_service._section_visual_context(section)
    assert locked["page_plan"] == normalized[0]["page_plan"]

    current_section = writing_service._section_snapshot(section).to_agent_payload(
        locked["page_plan"]
    )
    writer_input = PageScriptWriterAgent._build_section_input(
        outline="Campus story",
        total_pages=2,
        current_section=current_section,
        target_page_no=1,
        section_scenes=locked["scenes"],
        section_characters=[],
        outline_characters=[],
        previous_context={},
        user_requirement="",
        feedback="",
        is_revision=False,
        current_pages=[],
    )
    from backend.decision_clients.models import JevConfigInput
    supervisor = ScriptSupervisorAgent(llm=object(), jev_config=JevConfigInput())
    facts = build_review_facts(
        outline="Campus story",
        current_section=current_section,
        section_scenes=locked["scenes"],
        section_characters=[],
        outline_characters=[],
        pages=[{"page_no": 1}],
        readonly_pages=[],
    )
    supervisor_input = supervisor._build_review_input(facts=facts)
    assert "第 1 页，场景 key：campus" in writer_input
    assert "第 2 页，场景 key：classroom" in writer_input
    assert "The rain-soaked campus is empty." in writer_input
    assert "The rain-soaked campus is empty." in supervisor_input
    assert facts["section_plan"]["page_plan"] == locked["page_plan"]
    assert set(facts["pages"]) == {"1"} and facts["readonly_pages"] == {}


def test_revision_feedback_only_targets_failed_pages_and_preserves_passed_reviews():
    reviews = [
        {
            "page_no": 1,
            "passed": True,
            "summary": "Single moment; optional prose shortening.",
            "revision_suggestions": ["Shorten the description if desired."],
        },
        {
            "page_no": 2,
            "passed": False,
            "summary": "The glasses are both worn and being put on.",
            "revision_suggestions": ["Keep the glasses already worn."],
        },
    ]
    original = deepcopy(reviews)
    feedback = ScriptWritingService._review_feedback_by_page_no(reviews)
    assert set(feedback) == {2}
    assert "Keep the glasses already worn." in feedback[2]
    assert "Shorten the description" not in feedback[2]
    assert ScriptWritingService._revision_page_nos_from_reviews(reviews) == [2]
    assert ScriptWritingService._section_review_passed({"reviews": reviews[:1]})
    assert reviews == original


@pytest.mark.asyncio
@pytest.mark.parametrize("always_invalid", [False, True])
async def test_planning_job_retries_missing_location_before_persisting_or_writing(
    db_session, monkeypatch, always_invalid
):
    """复现目录缺少校园却规划校园的死循环：规划阶段校验失败会带反馈重试，失败绝不写入规划。"""

    project, outline = _seed_project_and_outline(db_session)
    repository = ComicRepository(db_session)
    plan_service = ScriptPlanService(repository)
    writing_service = ScriptWritingService(repository)
    calls = []
    writer_calls = []

    class Planner:
        async def generate_section_plan(self, **kwargs):
            calls.append(kwargs)
            plan = _section_plan()
            if always_invalid or len(calls) == 1:
                plan["scenes"] = [
                    scene for scene in plan["scenes"] if scene["scene_key"] != "campus"
                ]
            return [plan]

    class Writer:
        async def generate_page(
            self, *, target_page_no, section_scenes, current_section, **kwargs
        ):
            writer_calls.append(target_page_no)
            assert {scene["scene_key"] for scene in section_scenes} == {
                "campus",
                "classroom",
            }
            assert current_section["page_plan"][0]["scene_key"] == "campus"
            scene_key = "campus" if target_page_no == 1 else "classroom"
            return [
                {
                    "section_no": 1,
                    "page_no": target_page_no,
                    "scene_key": scene_key,
                    "scene_conditions": {
                        "time_of_day": "day",
                        "weather": "rain",
                        "lighting": "soft",
                        "atmosphere": "quiet",
                    },
                    "character_keys": [],
                    "visual_description": f"Page {target_page_no} visual description in {scene_key}",
                    "composition": "wide shot",
                    "temporary_state": "",
                    "dialogue": "无",
                }
            ]

    class Supervisor:
        @staticmethod
        def review_input_fingerprint(**kwargs):
            return f"fp-{kwargs['page']['page_no']}"

        async def review_section_pages(self, *, pages, **kwargs):
            return {
                "passed": True,
                "reviews": [
                    {"page_no": page["page_no"], "passed": True, "summary": "ok"}
                    for page in pages
                ],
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
        total_pages=2,
    )
    _, plan_job = plan_service.submit_planning_job(script_id=script.id)
    final_plan_job, events = await run_script_planning_job(db_session, plan_job.id)
    refreshed = repository.get_script(script.id)
    assert refreshed is not None
    assert "campus" in calls[1]["feedback"]

    if always_invalid:
        assert len(calls) == 3 and not writer_calls
        assert final_plan_job.status == JobStatus.FAILED
        assert refreshed.plan_status == ScriptPlanStatus.EMPTY
        assert repository.list_script_sections(script.id) == []
        assert repository.list_script_pages(script.id) == []
        assert any(event.type == "error" for event in events)
    else:
        assert len(calls) == 2
        assert final_plan_job.status == JobStatus.SUCCEEDED
        assert refreshed.plan_status == ScriptPlanStatus.DRAFT
        assert any(
            event.type == "progress" and event.data.get("kind") == "plan_ready"
            for event in events
        )
        plan_service.confirm_plan(script_id=script.id)
        _, write_job = writing_service.submit_writing_job(script_id=script.id)
        final_write_job, _ = await run_script_writing_job(db_session, write_job.id)
        assert final_write_job.status == JobStatus.SUCCEEDED
        assert sorted(writer_calls) == [1, 2]
