"""验证退役字段不再进入创作契约，同时兼容旧输入。"""

import pytest

from backend.agents.outline_character_agent import OutlineCharacterItem
from backend.agents.script_agent_models import ScriptCharacterItem, ScriptSceneItem
from backend.api.schemas.outline import ProjectCharacterResponse
from backend.api.schemas.script import (
    ScriptSectionCharacterResponse,
    ScriptSectionSceneItem,
)
from backend.api.schemas.visual_settings import ProjectSceneResponse
from backend.models.comic import (
    ProjectCharacter,
    ProjectScene,
    ScriptSectionCharacter,
)
from backend.services.outline_service import OutlineService
from backend.services.script_plan_service import ScriptPlanService


@pytest.mark.parametrize(
    "schema",
    [
        OutlineCharacterItem,
        ScriptCharacterItem,
        ScriptSceneItem,
        ProjectCharacterResponse,
        ScriptSectionCharacterResponse,
        ScriptSectionSceneItem,
        ProjectSceneResponse,
    ],
)
def test_creation_and_api_schemas_exclude_retired_field(schema):
    """新 Agent 和 API 不再生成、要求或返回该字段。"""
    assert "visual_anchors" not in schema.model_fields


@pytest.mark.parametrize("model", [ProjectCharacter, ScriptSectionCharacter, ProjectScene])
def test_current_tables_exclude_retired_field(model):
    assert "visual_anchors" not in model.__table__.columns


@pytest.mark.parametrize(
    "normalize,payload",
    [
        (
            OutlineService._normalize_character_payload,
            {"character_key": "hero", "name": "Hero", "appearance": "short hair"},
        ),
        (
            ScriptPlanService._normalize_scene_payload,
            {"scene_key": "room", "name": "Room", "environment_details": "wooden table"},
        ),
        (
            ScriptPlanService._normalize_character_payload,
            {"character_key": "hero", "name": "Hero", "section_role": "protagonist"},
        ),
    ],
)
def test_normalizers_accept_settings_without_anchors_and_ignore_legacy_values(normalize, payload):
    expected = normalize(payload)
    assert "visual_anchors" not in expected
    assert normalize({**payload, "visual_anchors": "obsolete marker"}) == expected
