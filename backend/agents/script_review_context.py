"""按规则投影 Jev 事实输入；不读取配置，不补造或截断故事。"""
from copy import deepcopy
import json
import re

from backend.models.enums import ScriptReviewContextSource as Source


PAGE_FIELDS = ("page_no", "section_no", "scene_key", "character_keys", "summary", "characters",
               "clothing", "scene", "composition", "character_action", "dialogue")
SCENE_FIELDS = ("id", "scene_key", "name", "scene_definition_version", "location_type",
                "environment_details", "color_palette", "negative_constraints")
CHARACTER_FIELDS = ("id", "character_key", "outline_character_id", "name", "section_role", "current_hairstyle",
                    "current_clothing", "current_accessories", "current_state", "emotion", "temporary_changes",
                    "negative_constraints")
BASELINE_FIELDS = ("id", "character_key", "name", "role", "background", "appearance", "negative_constraints",
                   "default_hairstyle", "default_clothing", "default_accessories", "default_color_palette")
SECTION_FIELDS = ("section_no", "page_start", "page_end", "title", "description", "page_plan")
PLAN_FIELDS = ("page_no", "scene_key", "beat")
CONDITION_FIELDS = ("time_of_day", "weather", "lighting", "atmosphere")
REQUIRED_SCENE = {"scene_key", "environment_details", "negative_constraints"}
REQUIRED_CHARACTER = {"character_key", "name", "current_hairstyle", "current_clothing", "current_accessories", "negative_constraints"}
REQUIRED_BASELINE = {"character_key", "appearance", "negative_constraints"}


def _complete(value, fields):
    return isinstance(value, dict) and fields <= value.keys()


class ReviewContextUnavailable(ValueError):
    """仅携带缺失类别，避免异常泄漏故事正文。"""

    def __init__(self, sources):
        self.sources = tuple(sources)
        super().__init__("Selected review context is unavailable.")


def _facts(value, fields):
    return {key: deepcopy(value[key]) for key in fields if key in value}


def _unique(values, key):
    """重叠目录按稳定 key 去重，实际绑定内容排在最后以优先使用。"""
    by_key = {}
    for value in values:
        identity = value.get(key) or value.get("id")
        by_key[identity] = value
    return list(by_key.values())


def build_rule_state(*, sources, page, outline, current_section, section_scenes,
                     section_characters, outline_characters):
    """只加入所选材料；无人页的空集合有效，未选择的缺失材料不影响判定。"""
    selected = set(sources)
    scenes = section_scenes or []
    characters = section_characters or []
    baselines = outline_characters or []
    scene = next((item for item in scenes if item.get("scene_key") == page.get("scene_key")), None)
    keys = set(page.get("character_keys") or [])
    bound = [item for item in characters if item.get("character_key") in keys]
    baseline_by_key = {item.get("character_key"): item for item in baselines}
    baseline_by_key.update({item["character_key"]: item["outline_character"] for item in bound
                            if isinstance(item.get("outline_character"), dict) and item["outline_character"]})
    bound_baselines = [baseline_by_key[key] for key in sorted(keys) if key in baseline_by_key]
    plan = [_facts(item, PLAN_FIELDS) for item in ((current_section or {}).get("page_plan") or [])]
    page_plan = [item for item in plan if item.get("page_no") == page.get("page_no")]
    conditions = page.get("scene_conditions")
    if conditions is None and scene and (scene.get("scene_definition_version") or 1) < 2:
        # 历史页面未单独保存条件，仍以实际绑定的旧场景条件为事实。
        conditions = {key: scene.get(key, "") for key in CONDITION_FIELDS}
    available = {
        Source.OUTLINE: bool(outline and outline.strip()),
        Source.SECTION_PLAN: _complete(current_section, {"section_no", "page_start", "page_end", "description"}),
        Source.PAGE_PLAN: len(page_plan) == 1 and bool(page_plan[0].get("beat")),
        Source.BOUND_SCENE: _complete(scene, REQUIRED_SCENE),
        Source.BOUND_CHARACTERS: {item.get("character_key") for item in bound} == keys and all(
            _complete(item, REQUIRED_CHARACTER) for item in bound),
        Source.BOUND_CHARACTER_BASELINES: keys <= baseline_by_key.keys() and all(
            _complete(baseline_by_key[key], REQUIRED_BASELINE) for key in keys),
        Source.PAGE_CONDITIONS: isinstance(conditions, dict),
        Source.SECTION_SCENES: section_scenes is not None and all(_complete(item, REQUIRED_SCENE) for item in scenes),
        Source.SECTION_CHARACTERS: section_characters is not None and all(_complete(item, REQUIRED_CHARACTER) for item in characters),
        Source.OUTLINE_CHARACTERS: outline_characters is not None and all(_complete(item, REQUIRED_BASELINE) for item in baselines),
    }
    missing = [source for source in Source if source in selected and not available[source]]
    if missing:
        raise ReviewContextUnavailable(missing)
    context = {}
    if Source.OUTLINE in selected:
        context["outline"] = outline
    if Source.SECTION_PLAN in selected:
        context["section_plan"] = _facts(current_section, SECTION_FIELDS)
        if "page_plan" in current_section:
            context["section_plan"]["page_plan"] = plan
    elif Source.PAGE_PLAN in selected:
        # 分段规划包含逐页落点时只保留一份；page_no 指明本次审查目标。
        context["page_plan"] = page_plan
    if Source.BOUND_SCENE in selected or Source.SECTION_SCENES in selected:
        values = (scenes if Source.SECTION_SCENES in selected else []) + ([scene] if Source.BOUND_SCENE in selected else [])
        context["scenes"] = [_facts(item, SCENE_FIELDS) for item in _unique(values, "scene_key")]
    if Source.BOUND_CHARACTERS in selected or Source.SECTION_CHARACTERS in selected:
        values = (characters if Source.SECTION_CHARACTERS in selected else []) + (bound if Source.BOUND_CHARACTERS in selected else [])
        # 基准必须单独选择，不能通过 outline_character 嵌套隐式传入。
        context["characters"] = [_facts(item, CHARACTER_FIELDS) for item in _unique(values, "character_key")]
    if Source.BOUND_CHARACTER_BASELINES in selected or Source.OUTLINE_CHARACTERS in selected:
        values = (baselines if Source.OUTLINE_CHARACTERS in selected else []) + (bound_baselines if Source.BOUND_CHARACTER_BASELINES in selected else [])
        context["character_baselines"] = [_facts(item, BASELINE_FIELDS) for item in _unique(values, "character_key")]
    if Source.PAGE_CONDITIONS in selected:
        context["scene_conditions"] = {key: conditions.get(key, "") for key in CONDITION_FIELDS}
    return {"page": _facts(page, PAGE_FIELDS),
            "selected_contexts": [source.value for source in Source if source in selected], "context": context}


def build_review_facts(*, pages, readonly_pages, outline, current_section,
                       section_scenes, section_characters, outline_characters):
    """备用 LLM 的完整业务事实，不受 Jev 勾选影响，也不暴露运行元数据。"""
    scenes = [_facts(item, (*SCENE_FIELDS, *CONDITION_FIELDS)) for item in section_scenes or []]
    scene_by_key = {item.get("scene_key"): item for item in scenes}

    def page_facts(page):
        value = _facts(page, (*PAGE_FIELDS, "scene_conditions"))
        scene = scene_by_key.get(page.get("scene_key"))
        if value.get("scene_conditions") is None and scene and (scene.get("scene_definition_version") or 1) < 2:
            value["scene_conditions"] = {key: scene.get(key, "") for key in CONDITION_FIELDS}
        return value

    characters = []
    for item in section_characters or []:
        value = _facts(item, CHARACTER_FIELDS)
        if isinstance(item.get("outline_character"), dict):
            value["outline_character"] = _facts(item["outline_character"], BASELINE_FIELDS)
        characters.append(value)
    # 未提供目录与明确的空目录不同，不能把 None 变成“没有人物/场景”的事实。
    return {"outline": outline, "section_plan": _facts(current_section, SECTION_FIELDS) if current_section is not None else None,
            "section_scenes": scenes if section_scenes is not None else None,
            "section_characters": characters if section_characters is not None else None,
            "outline_characters": [_facts(item, BASELINE_FIELDS) for item in outline_characters] if outline_characters is not None else None,
            "pages": {str(page["page_no"]): page_facts(page) for page in pages},
            "readonly_pages": {str(page["page_no"]): page_facts(page) for page in readonly_pages}}


def resolve_json_pointer(document, pointer):
    """只遍历输入文档，不执行表达式；拒绝非法转义、负索引和缺失路径。"""
    if not pointer.startswith("/") or re.search(r"~(?![01])", pointer):
        raise ValueError("script.review.evidence_path_invalid")
    value = document
    try:
        for token in pointer[1:].split("/"):
            token = token.replace("~1", "/").replace("~0", "~")
            if isinstance(value, list):
                if not re.fullmatch(r"0|[1-9][0-9]*", token):
                    raise ValueError("script.review.evidence_path_invalid")
                value = value[int(token)]
            elif isinstance(value, dict):
                value = value[token]
            else:
                raise ValueError("script.review.evidence_path_invalid")
        return value
    except (KeyError, IndexError, OverflowError):
        raise ValueError("script.review.evidence_path_invalid") from None


def validate_evidence(document, evidence):
    """错误仅返回稳定标识；引用正文和输入故事不进入日志或重试错误。"""
    value = resolve_json_pointer(document, evidence.source_path)
    quote = evidence.quote
    if not quote.strip():
        raise ValueError("script.review.evidence_quote_invalid")
    if isinstance(value, str):
        valid = quote in value
    else:
        valid = quote == json.dumps(value, ensure_ascii=False, sort_keys=True)
    if not valid:
        raise ValueError("script.review.evidence_quote_invalid")
