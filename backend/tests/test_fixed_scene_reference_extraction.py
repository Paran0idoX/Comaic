"""固定场景参考图提示词生成：仅消费固定场景结构化字段，不混入负向约束或角色。"""

from __future__ import annotations

import pytest

from backend.agents.reference_prompt_agent import ReferencePromptAgent
from backend.models.enums import ImagePromptType, ResolvedOutputLanguage, VisualEntityType
from backend.models.reference_prompt import SceneReferencePromptOutput


@pytest.mark.asyncio
async def test_scene_reference_prompt_agent_validates_nonempty_output(monkeypatch):
    import backend.agents.reference_prompt_agent as module

    captured_messages: list[str] = []

    class StubAgent:
        async def ainvoke(self, state, config=None):
            del config
            captured_messages.append(state["messages"][0].content)
            return {
                "structured_response": SceneReferencePromptOutput(
                    scene_master="Empty stone corridor with heavy oak doors and warm gray masonry walls."
                )
            }

    monkeypatch.setattr(module, "create_structured_agent", lambda **kwargs: StubAgent())
    agent = ReferencePromptAgent(llm=object(), output_language=ResolvedOutputLanguage.ENGLISH)
    prompts = await agent.generate(
        entity_type=VisualEntityType.SCENE,
        source_fields={
            "name": "Stone Corridor",
            "location_type": "indoor",
            "environment_details": "heavy oak doors and gray masonry walls",
            "landmarks": ["arched oak door"],
            "color_palette": "warm gray and dark oak",
        },
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
    )
    assert set(prompts) == {"scene_master"}
    assert "oak doors" in prompts["scene_master"]
    assert captured_messages and "Stone Corridor" in captured_messages[0]
    assert "negative_constraints" not in captured_messages[0]


@pytest.mark.asyncio
async def test_scene_reference_prompt_agent_rejects_empty_scene_master(monkeypatch):
    import backend.agents.reference_prompt_agent as module

    class EmptyStubAgent:
        async def ainvoke(self, state, config=None):
            del state, config
            return {"structured_response": SceneReferencePromptOutput(scene_master="   ")}

    monkeypatch.setattr(module, "create_structured_agent", lambda **kwargs: EmptyStubAgent())
    agent = ReferencePromptAgent(
        llm=object(),
        output_language=ResolvedOutputLanguage.ENGLISH,
        max_structured_retries=1,
    )
    with pytest.raises(Exception):
        await agent.generate(
            entity_type=VisualEntityType.SCENE,
            source_fields={"name": "Hall", "environment_details": "brick walls"},
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        )
