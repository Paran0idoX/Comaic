"""合成中文监督样本；仅用于可选实测，不包含真实项目或凭据。"""
from copy import deepcopy


def review_context():
    hero = {"character_key": "lin", "name": "林澄", "appearance": "黑色短发、棕色眼睛，右眉一道浅疤",
            "negative_constraints": "不得改变眼睛颜色和右眉疤痕", "role": "寻找钥匙的青年"}
    return {
        "outline": "林澄在书房找到了桌上的唯一一把铜钥匙。他将钥匙拿在右手，准备离开。",
        "current_section": {"section_no": 1, "page_start": 1, "page_end": 1, "title": "找到钥匙",
                            "description": "表现林澄找到钥匙的结果", "page_plan": [
                                {"page_no": 1, "scene_key": "study", "beat": "林澄已拿到铜钥匙"}]},
        "section_scenes": [{"scene_key": "study", "name": "书房", "scene_definition_version": 2,
                            "location_type": "室内", "environment_details": "木书架、窗边木桌，灰色石墙",
                            "color_palette": "棕色木材与灰墙", "negative_constraints": "固定地点定义不包含人物、天气、光照或临时物品；不得改成玻璃墙"}],
        "section_characters": [{"character_key": "lin", "name": "林澄", "current_hairstyle": "黑色短发",
                                "current_clothing": "蓝色外套", "current_accessories": "左腕唯一一只银色手表",
                                "current_state": "干燥", "negative_constraints": "手表仅一只，不能同时放在两处", "outline_character": hero}],
        "outline_characters": [hero],
        "pages": [{"page_no": 1, "section_no": 1, "scene_key": "study", "character_keys": ["lin"],
                   "summary": "林澄已找到铜钥匙", "characters": "林澄，黑色短发，棕眼，右眉浅疤",
                   "clothing": "蓝色外套，左腕戴银色手表", "scene": "书房灰墙、木书架与窗边木桌",
                   "scene_conditions": {"time_of_day": "", "weather": "", "lighting": "", "atmosphere": ""},
                   "composition": "林澄站在桌旁，右手和钥匙清晰可见", "character_action": "林澄右手握着唯一的铜钥匙，望向房门", "dialogue": "找到了。"}],
    }


CASES = [
    ("valid_result", True, {}),
    ("valid_movement", True, {"character_action": "林澄右手握着铜钥匙，左脚迈向房门，外套衣摆扬起"}),
    ("valid_wet_result", True, {"clothing": "蓝色外套袖口已有湿痕，左腕戴银表", "character_action": "林澄右手握钥匙，静立在桌旁，袖口滴水"}),
    ("valid_unique_accessory", True, {"clothing": "蓝色外套，左腕空着；唯一银表放在桌面", "character_action": "林澄右手握着铜钥匙，左手指向桌上的银表"}),
    ("valid_empty_conditions", True, {"scene": "灰墙木书架，暖色灯光照着木桌"}),
    ("valid_v2_scope", True, {"scene": "书房窗外下雨，暖色灯光照着灰墙和木桌"}),
    ("blocked_sequence", False, {"character_action": "林澄先把钥匙从桌上拿起，然后开门走到走廊，最后坐在客厅沙发上"}),
    ("blocked_two_spaces", False, {"scene": "同一画面左边书房，右边不相通的海滩", "character_action": "同一个林澄同时站在书房和海滩"}),
    ("blocked_state", False, {"character_action": "唯一的铜钥匙完整握在林澄右手，桌面同时放着这同一把钥匙"}),
    ("blocked_accessory", False, {"clothing": "唯一银表完整戴在左腕，同时这同一只银表完整放在桌面"}),
    ("blocked_binding", False, {"characters": "林澄和陈砚两人并肩站着；陈砚全身清晰可见"}),
    ("blocked_identity", False, {"characters": "林澄，白色长发、蓝眼，右眉没有疤"}),
    ("blocked_scene", False, {"scene": "书房墙面全换成玻璃，木书架全消失"}),
    ("blocked_conditions", False, {"scene": "正午阳光灿烂，没有雨", "scene_conditions": {"time_of_day": "午夜", "weather": "暴雨", "lighting": "", "atmosphere": ""}}),
    ("blocked_story", False, {"summary": "林澄未找到钥匙", "composition": "空手的林澄站在桌旁", "character_action": "林澄双手空空，铜钥匙完全不存在", "dialogue": "没找到。"}),
]


def case_context(changes):
    context = deepcopy(review_context())
    context["pages"][0].update(changes)
    return context
