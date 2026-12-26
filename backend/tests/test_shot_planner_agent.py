"""ShotPlanner 单次调用契约、目录道具校验与不可用控制项降级回归。"""

from __future__ import annotations

from copy import deepcopy

import pytest

from backend.agents.shot_planner_agent import ShotPlannerAgent
from backend.agents.structured_output import StructuredOutputError
from backend.agents.visual_agent_models import ShotPlanResponse
from backend.models.enums import ImagePromptType, ResolvedOutputLanguage


def _prop_plan(*, subject_keys=(), scene_keys=(), positive_prompt="Medium shot of Alice at the workbench.") -> dict:
    return {
        "subjects": [
            {
                "character_key": "alice",
                "reference_view": "front",
                "reference_framing": "half_body",
                "region": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0},
                "depth_order": 0,
                "visible_prop_keys": list(subject_keys),
            }
        ],
        "scene": {
            "background_visible": True,
            "visible_prop_keys": list(scene_keys),
        },
        "positive_prompt": positive_prompt,
        "control_requirements": [],
    }


@pytest.mark.asyncio
async def test_english_hybrid_request_repeats_language_after_chinese_script(monkeypatch) -> None:
    """自定义预设和中文脚本下，单页请求仍明确两段的目标语言。"""
    class FakeAgent:
        async def ainvoke(self, state, config=None):
            request = state["messages"][0].content
            assert "目标 prompt_type：`hybrid`" in request
            assert "本次输出语言：`en`" in request
            assert "第一段自然语言描述和第二段标签都必须用英文" in request
            return {"structured_response": _prop_plan()}

    monkeypatch.setattr("backend.agents.shot_planner_agent.create_structured_agent", lambda **_: FakeAgent())
    planner = ShotPlannerAgent(llm=object(), system_prompt="test", output_language="en")
    await planner.plan(
        page={"page_no": 1, "visual_description": "人物站在工作台旁。"},
        snapshot={"characters": [{"character_key": "alice"}]},
        available_controls=[],
        prompt_type=ImagePromptType.HYBRID,
    )


@pytest.mark.asyncio
async def test_unavailable_controls_are_dropped_with_warning(monkeypatch) -> None:
    response = ShotPlanResponse.model_validate(
        {
            **_prop_plan(),
            "control_requirements": ["pose", "canny", "depth"],
        }
    )

    async def fake_invoke(*_args, **kwargs):
        kwargs["validator"](response)
        return response

    monkeypatch.setattr(
        "backend.agents.shot_planner_agent.create_structured_agent",
        lambda **_kwargs: object(),
    )
    monkeypatch.setattr(
        "backend.agents.shot_planner_agent.ainvoke_structured_with_retries",
        fake_invoke,
    )
    planner = ShotPlannerAgent(llm=object(), system_prompt="test")

    plan = await planner.plan(
        page={"page_no": 1},
        snapshot={"characters": [{"character_key": "alice"}]},
        available_controls=["pose"],
    )

    assert plan["control_requirements"] == ["pose"]
    assert plan["warnings"][0]["code"] == "shot_plan.control_unavailable"
    assert "canny" in plan["warnings"][0]["message"]
    assert "depth" in plan["warnings"][0]["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("key,valid", [("catalog_key", True), ("invented_key", False)])
async def test_shot_planner_accepts_only_catalog_visible_prop_keys(monkeypatch, key, valid) -> None:
    response = ShotPlanResponse.model_validate(
        {
            "subjects": [
                {
                    "character_key": "alice",
                    "reference_view": "side",
                    "reference_framing": "face",
                    "region": {"x": 0, "y": 0, "width": 1, "height": 1},
                    "depth_order": 0,
                    "visible_prop_keys": [key],
                }
            ],
            "scene": {"background_visible": False, "visible_prop_keys": []},
            "positive_prompt": "Close-up side profile of Alice holding the catalog prop.",
            "control_requirements": [],
        }
    )

    async def fake_invoke(*_args, **kwargs):
        kwargs["validator"](response)
        return response

    monkeypatch.setattr("backend.agents.shot_planner_agent.create_structured_agent", lambda **_kwargs: object())
    monkeypatch.setattr("backend.agents.shot_planner_agent.ainvoke_structured_with_retries", fake_invoke)
    planner = ShotPlannerAgent(llm=object(), system_prompt="test")
    args = dict(
        page={"page_no": 1},
        snapshot={"characters": [{"character_key": "alice"}], "prop_catalog": [{"key": "catalog_key"}]},
        available_controls=[],
    )
    if valid:
        plan = await planner.plan(**args)
        assert plan["subjects"][0]["reference_view"] == "side"
        assert plan["subjects"][0]["reference_framing"] == "face"
        assert plan["scene"]["background_visible"] is False
    else:
        with pytest.raises(ValueError, match="unknown prop keys"):
            await planner.plan(**args)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "catalog,invalid,corrected",
    [
        (
            [{"key": "brass_compass"}],
            _prop_plan(subject_keys=["brass_compass", "clock_repair_tools"]),
            _prop_plan(subject_keys=["brass_compass"]),
        ),
        ([], _prop_plan(scene_keys=["old_mechanical_diagram"]), _prop_plan()),
    ],
)
async def test_catalog_protocol_and_retry_keep_ordinary_props_in_positive_prompt(
    monkeypatch, catalog, invalid, corrected,
) -> None:
    """未知道具 key 必须进入结构化重试，同时将目标 prompt_type 指引传入本次调用。"""

    calls = []
    factory_args = {}

    class FakeAgent:
        async def ainvoke(self, state, config=None):
            del config
            calls.append(state["messages"])
            return {"structured_response": deepcopy(invalid if len(calls) == 1 else corrected)}

    def fake_factory(**kwargs):
        factory_args.update(kwargs)
        return FakeAgent()

    monkeypatch.setattr("backend.agents.shot_planner_agent.create_structured_agent", fake_factory)
    planner = ShotPlannerAgent(
        llm=object(),
        system_prompt="custom saved preset",
        prompt_type=ImagePromptType.TAG,
        output_language=ResolvedOutputLanguage.CHINESE,
    )
    plan = await planner.plan(
        page={"page_no": 29},
        snapshot={"characters": [{"character_key": "alice"}], "prop_catalog": catalog},
        available_controls=[],
    )

    assert factory_args["system_prompt"].startswith("custom saved preset")
    assert "## 输出语言协议" in factory_args["system_prompt"]
    assert len(calls) == 2
    guard = calls[0][-1].content
    assert "tag" in guard
    assert ('["brass_compass"]' if catalog else "[]") in guard
    feedback = calls[1][-1].content
    assert "unknown prop keys" in feedback
    assert plan["subjects"][0]["visible_prop_keys"] == corrected["subjects"][0]["visible_prop_keys"]
    assert plan["scene"]["visible_prop_keys"] == corrected["scene"]["visible_prop_keys"]


@pytest.mark.asyncio
async def test_persistent_non_catalog_key_fails_instead_of_being_filtered(monkeypatch) -> None:
    calls = []

    class FakeAgent:
        async def ainvoke(self, state, config=None):
            del config
            calls.append(state)
            return {"structured_response": _prop_plan(subject_keys=["brown_messenger_bag"])}

    monkeypatch.setattr("backend.agents.shot_planner_agent.create_structured_agent", lambda **_: FakeAgent())
    planner = ShotPlannerAgent(llm=object(), system_prompt="saved preset", max_structured_retries=2)
    with pytest.raises(StructuredOutputError, match="unknown prop keys.*brown_messenger_bag"):
        await planner.plan(
            page={"page_no": 4},
            snapshot={"characters": [{"character_key": "alice"}], "prop_catalog": [{"key": "brass_compass"}]},
            available_controls=[],
        )
    assert len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "duplicate_at,expected_paths",
    [
        ("scene", ["subjects[0](character_key=alice).visible_prop_keys[0]", "scene.visible_prop_keys[0]"]),
        ("other_subject", ["subjects[0](character_key=alice).visible_prop_keys[0]", "subjects[1](character_key=bob).visible_prop_keys[0]"]),
        ("same_list", ["subjects[0](character_key=alice).visible_prop_keys[0]", "subjects[0](character_key=alice).visible_prop_keys[1]"]),
    ],
)
async def test_catalog_prop_has_one_location_with_precise_retry_feedback(
    monkeypatch, duplicate_at, expected_paths,
) -> None:
    """跨人物、人物与场景、单个列表内的重复都不能被集合去重掩盖。"""

    invalid = _prop_plan(subject_keys=["brass_compass"])
    corrected = deepcopy(invalid)
    if duplicate_at == "scene":
        invalid["scene"]["visible_prop_keys"] = ["brass_compass"]
        corrected["subjects"][0]["visible_prop_keys"] = []
        corrected["scene"]["visible_prop_keys"] = ["brass_compass"]
    elif duplicate_at == "other_subject":
        bob = deepcopy(invalid["subjects"][0])
        bob["character_key"] = "bob"
        invalid["subjects"].append(bob)
        corrected["subjects"].append({**bob, "visible_prop_keys": []})
    else:
        invalid["subjects"][0]["visible_prop_keys"].append("brass_compass")
    calls = []

    class FakeAgent:
        async def ainvoke(self, state, config=None):
            del config
            calls.append(state["messages"])
            return {"structured_response": deepcopy(invalid if len(calls) == 1 else corrected)}

    monkeypatch.setattr("backend.agents.shot_planner_agent.create_structured_agent", lambda **_: FakeAgent())
    planner = ShotPlannerAgent(llm=object(), system_prompt="saved preset")
    result = await planner.plan(
        page={"page_no": 11},
        snapshot={
            "characters": [{"character_key": item["character_key"], "held_props": []} for item in invalid["subjects"]],
            "prop_catalog": [{"key": "brass_compass"}],
        },
        available_controls=[],
    )

    assert len(calls) == 2
    feedback = calls[1][-1].content
    assert "multiple locations" in feedback
    assert "brass_compass" in feedback
    assert all(path in feedback for path in expected_paths)
    assert result["subjects"] == ShotPlanResponse.model_validate(corrected).model_dump()["subjects"]
    assert result["scene"]["visible_prop_keys"] == corrected["scene"]["visible_prop_keys"]


@pytest.mark.asyncio
async def test_duplicate_character_and_empty_positive_prompt_retry(monkeypatch) -> None:
    valid = _prop_plan()
    invalid_dup = deepcopy(valid)
    invalid_dup["subjects"].append(deepcopy(invalid_dup["subjects"][0]))
    calls = []

    class FakeAgent:
        async def ainvoke(self, state, config=None):
            del config
            calls.append(state["messages"])
            return {"structured_response": invalid_dup if len(calls) == 1 else valid}

    monkeypatch.setattr("backend.agents.shot_planner_agent.create_structured_agent", lambda **_: FakeAgent())
    planner = ShotPlannerAgent(llm=object(), system_prompt="saved preset")
    result = await planner.plan(
        page={"page_no": 1}, snapshot={"characters": [{"character_key": "alice"}]}, available_controls=[],
    )
    assert len(calls) == 2
    assert "duplicate character_key" in calls[1][-1].content
    assert [subject["character_key"] for subject in result["subjects"]] == ["alice"]

    with pytest.raises(ValueError, match="positive_prompt"):
        ShotPlanResponse.model_validate(_prop_plan(positive_prompt="   "))
