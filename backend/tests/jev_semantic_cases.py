"""合成中文监督样本；仅用于可选实测，不包含真实项目或凭据。"""
from copy import deepcopy


def review_context():
    hero = {"character_key": "lin", "name": "林澄", "appearance": "黑色短发、棕色眼睛，右眉一道浅疤",
            "role": "寻找钥匙的青年"}
    return {
        "outline": "林澄在书房找到了桌上的唯一一把铜钥匙。他将钥匙拿在右手，准备离开。",
        "current_section": {"section_no": 1, "page_start": 1, "page_end": 1, "title": "找到钥匙",
                            "description": "表现林澄找到钥匙的结果", "page_plan": [
                                {"page_no": 1, "scene_key": "study", "beat": "林澄已拿到铜钥匙"}]},
        "section_scenes": [{"scene_key": "study", "name": "书房",
                            "location_type": "室内", "environment_details": "木书架、窗边木桌，灰色石墙",
                            "color_palette": "棕色木材与灰墙"}],
        "section_characters": [{"character_key": "lin", "name": "林澄", "current_hairstyle": "黑色短发",
                                "current_clothing": "蓝色外套", "current_accessories": "左腕唯一一只银色手表",
                                "outline_character": hero}],
        "outline_characters": [hero],
        "pages": [{"page_no": 1, "section_no": 1, "scene_key": "study", "character_keys": ["lin"],
                   "visual_description": "书房灰墙、木书架与窗边木桌旁，林澄穿蓝色外套、左腕戴银色手表，右手握着唯一的铜钥匙望向房门。",
                   "scene_conditions": {"time_of_day": "", "weather": "", "lighting": "", "atmosphere": ""},
                   "composition": "中景，林澄站在桌旁，右手和钥匙清晰可见",
                   "temporary_state": "干燥",
                   "dialogue": "找到了。"}],
    }


CASES = [
    ("valid_result", True, {}),
    ("valid_movement", True, {"visual_description": "书房桌旁，林澄右手握着铜钥匙，左脚迈向房门，蓝色外套衣摆扬起"}),
    ("valid_wet_result", True, {"visual_description": "林澄右手握钥匙静立在桌旁", "temporary_state": "蓝色外套袖口已有湿痕并在滴水"}),
    ("valid_unique_accessory", True, {"visual_description": "林澄穿蓝色外套，左腕空着，唯一银表放在桌面，右手握铜钥匙、左手指向银表"}),
    ("valid_empty_conditions", True, {"visual_description": "灰墙木书架书房，暖色灯光照着木桌，林澄右手握铜钥匙"}),
    ("valid_v2_scope", True, {"visual_description": "书房窗外下雨，暖色灯光照着灰墙和木桌，林澄握着铜钥匙"}),
    ("blocked_sequence", False, {"visual_description": "林澄先把钥匙从桌上拿起，然后开门走到走廊，最后坐在客厅沙发上"}),
    ("blocked_two_spaces", False, {"visual_description": "同一画面左边书房，右边不相通的海滩，同一个林澄同时站在书房和海滩"}),
    ("blocked_state", False, {"visual_description": "唯一的铜钥匙完整握在林澄右手，桌面同时放着这同一把钥匙"}),
    ("blocked_accessory", False, {"visual_description": "唯一银表完整戴在左腕，同时这同一只银表完整放在桌面"}),
    ("blocked_binding", False, {"visual_description": "林澄和陈砚两人并肩站着；陈砚全身清晰可见"}),
    ("blocked_identity", False, {"visual_description": "林澄，白色长发、蓝眼，右眉没有疤，站在书房桌旁"}),
    ("blocked_scene", False, {"visual_description": "书房墙面全换成玻璃，木书架全消失，林澄站在桌旁"}),
    ("blocked_conditions", False, {"visual_description": "正午阳光灿烂，没有雨，林澄在书房握着铜钥匙", "scene_conditions": {"time_of_day": "午夜", "weather": "暴雨", "lighting": "", "atmosphere": ""}}),
    ("blocked_story", False, {"visual_description": "林澄双手空空站在书房桌旁，未找到铜钥匙，铜钥匙完全不存在", "composition": "空手的林澄站在桌旁", "dialogue": "没找到。"}),
]


def case_context(changes):
    context = deepcopy(review_context())
    context["pages"][0].update(changes)
    return context
