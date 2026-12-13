"""逐规则 blocked 监督批注只读透出测试：覆盖事件流、HTTP 接口、自定义规则名与防陈旧回流。"""

from __future__ import annotations

from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.api.scripts import project_pages_router, router as scripts_router
from backend.api.serializers.scripts import (
    extract_blocked_review_annotations,
    parse_page_pointer_target_field,
)
from backend.db.session import get_session
from backend.models.comic import AppSettings
from backend.models.enums import JobStatus, PageScriptReviewStatus, ScriptReviewDecision
from backend.repositories.comic_repository import ComicRepository
from backend.services.script_service import ScriptService
from backend.tests.job_test_helpers import run_script_review_job
from backend.tests.test_script_review_service import _seed_review_task
from backend.utils.script_review_rule_loader import default_script_review_rules


def _build_scripts_client(db_session_factory) -> TestClient:
    app = FastAPI()
    app.include_router(scripts_router)
    app.include_router(project_pages_router)

    def _override_session():
        with db_session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_session
    return TestClient(app)


def test_parse_page_pointer_target_field_maps_all_supported_pointers() -> None:
    assert parse_page_pointer_target_field("/pages/1/character_action") == "character_action"
    assert parse_page_pointer_target_field("/pages/12/summary") == "summary"
    assert parse_page_pointer_target_field("/pages/2/scene_key") == "scene_key"
    assert parse_page_pointer_target_field("/pages/2/character_keys") == "character_keys"
    assert parse_page_pointer_target_field("/pages/2/character_keys/0") == "character_keys"
    assert parse_page_pointer_target_field("/pages/3/scene_conditions") == "scene_conditions"
    assert (
        parse_page_pointer_target_field("/pages/3/scene_conditions/weather")
        == "scene_conditions.weather"
    )
    assert parse_page_pointer_target_field("/pages/3/scene_conditions/unknown") == "scene_conditions"
    assert parse_page_pointer_target_field("/section_scenes/0/name") is None
    assert parse_page_pointer_target_field("/pages/1/page_no") is None
    assert parse_page_pointer_target_field(None) is None


def test_extract_blocked_review_annotations_filters_non_blocked_and_picks_page_pointer() -> None:
    review = {
        "page_no": 2,
        "passed": False,
        "rule_results": [
            {
                "rule_id": "single_space",
                "decision": ScriptReviewDecision.PASS.value,
                "reason": "同一空间",
                "evidence": [],
                "revision_suggestions": [],
            },
            {
                "rule_id": "core_story",
                "decision": ScriptReviewDecision.UNCERTAIN.value,
                "reason": "信息略少",
                "evidence": [],
                "revision_suggestions": [],
            },
            {
                "rule_id": "consistent_state",
                "decision": ScriptReviewDecision.BLOCKED.value,
                "reason": "银表位置矛盾",
                "evidence": [
                    {"source_path": "/section_characters/0/current_accessories", "quote": "银表"},
                    {"source_path": "/pages/2/clothing", "quote": "左腕戴着银表"},
                ],
                "revision_suggestions": ["删除左腕戴表描述，保持仅桌面出现"],
            },
        ],
    }

    annotations = extract_blocked_review_annotations(
        review,
        rule_names={"consistent_state": "动作与状态一致"},
    )
    assert len(annotations) == 1
    item = annotations[0]
    assert item.rule_id == "consistent_state"
    assert item.rule_name == "动作与状态一致"
    assert item.source_path == "/pages/2/clothing"
    assert item.target_field == "clothing"
    assert item.quote == "左腕戴着银表"
    assert item.revision_suggestions == ["删除左腕戴表描述，保持仅桌面出现"]
    assert len(item.evidence) == 2

    # passed=True 时绝不返回 blocked 批注
    assert extract_blocked_review_annotations({**review, "passed": True}) == []


@pytest.mark.asyncio
async def test_blocked_annotations_exposed_in_events_and_http_and_cleared_on_edit_or_new_review(
    db_session_factory,
    monkeypatch,
) -> None:
    custom_rule_id = str(uuid4())
    base_rules = [rule.model_dump(mode="json") for rule in default_script_review_rules().rules]
    base_rules.append(
        {
            "id": custom_rule_id,
            "name": "天气描述一致",
            "criterion": "本页天气必须与环境条件一致。",
            "allowed_examples": "",
            "blocked_examples": "",
            "enabled": True,
            "jev_context_sources": ["page_conditions"],
        }
    )

    with db_session_factory() as session:
        session.add(AppSettings(id=1, script_section_max_concurrency=3, script_review_rules=base_rules))
        session.commit()
        task, pages = _seed_review_task(
            session,
            page_specs=[
                (1, PageScriptReviewStatus.UNREVIEWED, "主角", ["hero"]),
                (2, PageScriptReviewStatus.PASSED, "主角", ["hero"]),
            ],
        )
        project_id = task.project_id
        task_id = task.id
        scene_id = pages[0].scene_id
        hero_id = pages[0].visual_characters[0].id

    # 第一轮复审：第 1 页命中内置 + 自定义两条 blocked 规则，同时包含 pass / uncertain。
    class BlockingSupervisor:
        async def review_section_pages(self, **kwargs):
            review = {
                "page_no": 1,
                "passed": False,
                "summary": "存在先后动作链；天气字段矛盾",
                "violated_rule_ids": ["single_moment", custom_rule_id],
                "revision_suggestions": [
                    "保留伸手推门的定格动作",
                    "把天气条件与画面雨势统一为晴朗",
                ],
                "review_source": "llm",
                "summary_code": "script.review.llm_blocked",
                "rule_results": [
                    {
                        "rule_id": "single_moment",
                        "decision": "blocked",
                        "reason": "同一页连续描写了起身、走过房间并推开门三个先后动作",
                        "evidence": [
                            {"source_path": "/pages/1/character_action", "quote": "站立"}
                        ],
                        "revision_suggestions": ["保留伸手推门的定格动作"],
                    },
                    {
                        "rule_id": custom_rule_id,
                        "decision": "blocked",
                        "reason": "环境条件写晴天但画面写了暴雨",
                        "evidence": [
                            {"source_path": "/pages/1/scene_conditions/weather", "quote": "clear"}
                        ],
                        "revision_suggestions": ["把天气条件与画面雨势统一为晴朗"],
                    },
                    {
                        "rule_id": "core_story",
                        "decision": "uncertain",
                        "reason": "剧情承接略简略",
                        "evidence": [],
                        "revision_suggestions": [],
                    },
                    {
                        "rule_id": "single_space",
                        "decision": "pass",
                        "reason": "单一空间",
                        "evidence": [],
                        "revision_suggestions": [],
                    },
                ],
            }
            if kwargs.get("on_page_review") is not None:
                await kwargs["on_page_review"](review)
            return {"reviews": [review]}

    monkeypatch.setattr(
        "backend.services.script_service.ScriptSupervisorAgent",
        lambda **kwargs: BlockingSupervisor(),
    )

    with db_session_factory() as session:
        service = ScriptService(ComicRepository(session))
        _task, job = service.submit_review_script_pages(task_id=task_id)
        final_job, events = await run_script_review_job(session, job.id)
        assert final_job.status == JobStatus.SUCCEEDED

    page_events = [
        event.data["page"]
        for event in events
        if event.type == "progress"
        and event.data.get("kind") == "page"
        and event.data["page"]["script_review_status"] == "failed"
    ]
    assert len(page_events) == 1
    live_annotations = page_events[0]["script_review_annotations"]
    assert [item["rule_id"] for item in live_annotations] == ["single_moment", custom_rule_id]
    assert [item["rule_name"] for item in live_annotations] == ["单一瞬间", "天气描述一致"]
    assert [item["target_field"] for item in live_annotations] == [
        "character_action",
        "scene_conditions.weather",
    ]

    with _build_scripts_client(db_session_factory) as client:
        # 三个脚本只读 HTTP 接口返回一致的逐规则 blocked 批注
        task_pages_resp = client.get(f"/api/scripts/tasks/{task_id}/pages")
        assert task_pages_resp.status_code == 200
        task_pages = {item["page_no"]: item for item in task_pages_resp.json()["items"]}
        assert task_pages[1]["script_review_annotations"] == live_annotations
        assert task_pages[2]["script_review_annotations"] == []

        sections_resp = client.get(f"/api/scripts/tasks/{task_id}/sections")
        assert sections_resp.status_code == 200
        section_pages = {
            item["page_no"]: item
            for item in sections_resp.json()["items"][0]["pages"]
        }
        assert section_pages[1]["script_review_annotations"] == live_annotations
        assert section_pages[2]["script_review_annotations"] == []

        project_pages_resp = client.get(f"/api/projects/{project_id}/pages")
        assert project_pages_resp.status_code == 200
        project_pages = {item["page_no"]: item for item in project_pages_resp.json()["items"]}
        assert project_pages[1]["script_review_annotations"] == live_annotations

        # 人工编辑保存后状态重置为 unreviewed，批注立即清空
        edit_resp = client.put(
            f"/api/projects/{project_id}/pages/1/script",
            json={
                "task_id": task_id,
                "scene_id": scene_id,
                "character_ids": [hero_id],
                "scene_conditions": {
                    "time_of_day": "day",
                    "weather": "clear",
                    "lighting": "daylight",
                    "atmosphere": "quiet",
                },
                "summary": "主角定格在推门的瞬间",
                "characters": "主角",
                "clothing": "日常装",
                "scene": "房间",
                "composition": "中景",
                "character_action": "右手搭在门把手上准备推门",
                "dialogue": "",
            },
        )
        assert edit_resp.status_code == 200
        assert edit_resp.json()["script_review_status"] == "unreviewed"
        assert edit_resp.json()["script_review_annotations"] == []

        after_edit_resp = client.get(f"/api/scripts/tasks/{task_id}/pages")
        after_edit_pages = {item["page_no"]: item for item in after_edit_resp.json()["items"]}
        assert after_edit_pages[1]["script_review_annotations"] == []

        # 第二轮复审：若改为结构校验失败（无 LLM rule_results），不得把第一轮旧批注重新带回来
        with db_session_factory() as session:
            service = ScriptService(ComicRepository(session))
            service.upsert_manual_page_script(
                project_id=project_id,
                page_no=1,
                task_id=task_id,
                scene_id=scene_id,
                character_ids=[],
                scene_conditions={"time_of_day": "day", "weather": "clear", "lighting": "", "atmosphere": ""},
                summary="主角独自站在房间",
                characters="主角",
                clothing="日常装",
                scene="房间",
                composition="中景",
                character_action="站立",
                dialogue="",
            )
            _task, structural_job = service.submit_review_script_pages(task_id=task_id, page_nos=[1])
            final_structural_job, _ = await run_script_review_job(session, structural_job.id)
            assert final_structural_job.status == JobStatus.SUCCEEDED

        after_structural = {
            item["page_no"]: item
            for item in client.get(f"/api/scripts/tasks/{task_id}/pages").json()["items"]
        }
        assert after_structural[1]["script_review_status"] == "failed"
        assert after_structural[1]["script_review_error"]
        assert after_structural[1]["script_review_annotations"] == []
