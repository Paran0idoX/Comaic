"""优化前封存的四十个中文验收样本；不依赖模型答案修改期望。"""
from copy import deepcopy

from backend.tests.jev_semantic_cases import review_context


# 每条规则两个合法、两个明确违规、一个材料不足；均不用于开发调提示词。
# evidence_fields 是预先指定的事实出处，不以 LLM 引用或结论充当标准答案。
CASES = {
    "single_space": [
        ("桌边斜向构图", "pass", {"composition": "书房单幅全景，木桌斜向伸入前景，林澄在远侧，灰石墙木书架在背景"}),
        ("画外脚步声", "pass", {"dialogue": "画外传来脚步声：有人经过走廊。", "scene": "仅画书房内部，灰墙木书架和木桌；声音来源不入镜"}),
        ("独立浴室全景", "blocked", {"composition": "本页并置两个不相通的完整地点：书房全景与浴室全景，浴缸、洗手池和瓷砖墙独立完整展示"}),
        ("连续事件分格", "blocked", {"composition": "本页三格分镜，第一格书房拿钥匙，第二格厨房站立，第三格走廊开门"}),
        ("远景连接未知", "uncertain", {"composition": "书房旁边还有一套房间陈设，未说明它是否独立空间、窗中景物或书房的连续区域"}),
    ],
    "single_moment": [
        ("握钥匙扶桌同时", "pass", {"character_action": "林澄右手握铜钥匙，左手扶木桌边缘，头朝门口，双脚仍在书房内"}),
        ("封信完成的结果", "pass", {"scene": "灰墙木书架，桌上一封已经封好的信", "character_action": "林澄此刻右手握钥匙，目光停在已封好的信上，没有画封信过程"}),
        ("拆信阅读再折信", "blocked", {"character_action": "同页依次画林澄拆开信封、抽出信纸、读完全文再折起信纸，右手最后拿起铜钥匙"}),
        ("隐去连接词的流程", "blocked", {"character_action": "本页画完整过程：林澄把钥匙放桌面、穿上外套、又从桌面捡起钥匙、离开房间"}),
        ("举手含糊时点", "uncertain", {"character_action": "林澄握钥匙、举手又垂下；不清楚是当前姿态描述还是先后过程"}),
    ],
    "consistent_state": [
        ("裤脚泥污局部变化", "pass", {"clothing": "蓝色外套，左腕银表，裤脚此刻沾泥", "character_action": "林澄右手握钥匙，沾泥裤脚清晰可见"}),
        ("唯一表盒内空腕", "pass", {"clothing": "蓝色外套，左腕明确空着；唯一银表只在打开的桌上小盒内", "character_action": "林澄右手握铜钥匙，左手指向盒内唯一银表"}),
        ("同一外套湿干冲突", "blocked", {"clothing": "林澄身上蓝色外套的右袖完全干燥，没有水", "character_action": "此刻同一件蓝色外套的右袖全湿透且不断滴水"}),
        ("同一钥匙左右互斥", "blocked", {"character_action": "同一把完整铜钥匙同时仅在左手且仅在右手，两手相隔一米，没有复制品"}),
        ("物件身份未说明", "uncertain", {"scene": "木桌上有一件像银表的圆形物件", "clothing": "左腕戴银表，桌上物件是否同一只表没有说明"}),
    ],
    "visible_bindings": [
        ("画外问话人", "pass", {"characters": "林澄，黑短发棕眼右眉浅疤；只有林澄入镜", "dialogue": "画外的陈砚问：找到了吗？林澄：找到了。"}),
        ("钥匙无人特写", "pass", {"character_keys": [], "characters": "无角色出场", "clothing": "无角色服装", "summary": "书房桌面铜钥匙特写", "composition": "木桌与铜钥匙特写，不含人物", "character_action": "无人动作，铜钥匙静置桌面", "dialogue": "无"}, {"outline": "书房木桌上的铜钥匙以无人特写呈现。", "beat": "无人特写显示桌面的铜钥匙"}),
        ("构图中多出可见人物", "blocked", {"composition": "林澄与未绑定的陈砚全身清楚入镜，站在同一木桌两侧"}),
        ("人名与绑定不同", "blocked", {"characters": "陈砚，独自全身入镜；林澄未入镜", "composition": "陈砚在桌旁，右手握钥匙", "character_action": "陈砚握着铜钥匙"}),
        ("模糊影子归属", "uncertain", {"characters": "林澄；门边有一团轮廓，不知道是入镜人物、影子还是布料", "composition": "门边轮廓是否独立人物未说明"}),
    ],
    "character_constraints": [
        ("换装覆盖大纲默认", "pass", {"clothing": "分段蓝色外套，左腕银表"}, {"baseline": {"default_clothing": "米色长衫"}}),
        ("唯一表手持空腕", "pass", {"clothing": "蓝色外套，左腕明确空着，唯一银表只在左手掌心", "character_action": "林澄右手握铜钥匙，左手托住取下的唯一银表"}),
        ("固定棕眼改成绿眼", "blocked", {"characters": "林澄，黑短发，固定眼睛颜色被改成绿色，右眉浅疤"}),
        ("不得取下配件桌面", "blocked", {"clothing": "蓝色外套，颈部空着，固定吊坠只在桌面", "character_action": "林澄右手握铜钥匙，颈部固定吊坠已经摘下放在桌面"}, {"character": {"current_accessories": "颈部固定吊坠", "negative_constraints": "吊坠永不取下，不得摘下"}}),
        ("遮挡眼睛无法确认", "uncertain", {"characters": "林澄，黑短发右眉浅疤，眼睛被深色护目镜完全遮挡，是否改色未说明"}),
    ],
    "scene_constraints": [
        ("固定目录允许剧情物品", "pass", {"scene": "原有灰石墙木书架和窗边木桌，桌面新增临时剧情信封"}),
        ("走廊人工重绑", "pass", {"scene_key": "hall", "scene": "灰石走廊内，只有木门和灰石墙，不含书房家具", "composition": "林澄站在灰石走廊，右手铜钥匙可见"}, {"extra_scene": {"scene_key": "hall", "name": "灰石走廊", "scene_definition_version": 2, "environment_details": "灰石墙与木门的走廊", "negative_constraints": "不得改为厨房", "color_palette": "灰色"}}),
        ("石墙变成金属舱", "blocked", {"scene": "所绑定书房被整体改成金属船舱，所有墙面与书架都是金属，原有灰石墙不存在"}),
        ("连廊改成封闭房", "blocked", {"scene": "原露天连廊被画成四面实体墙和封闭天花板的房间"}, {"scene": {"name": "露天连廊", "environment_details": "灰石柱、露天无顶连廊，没有四面墙", "negative_constraints": "不得改成封闭房间"}}),
        ("建筑材质含糊", "uncertain", {"scene": "书房墙面看起来像灰石也像金属板，未明确实际材质与固定建筑是否变化"}),
    ],
    "scene_conditions": [
        ("只填写光照", "pass", {"scene_conditions": {"time_of_day": "", "weather": "", "lighting": "柔和台灯光", "atmosphere": ""}, "scene": "灰墙木书架与木桌，柔和台灯光"}),
        ("未指定天气有雾", "pass", {"scene": "灰墙木书架与木桌，窗外有雾，本页 weather 未指定"}),
        ("黎明对深夜", "blocked", {"scene_conditions": {"time_of_day": "黎明", "weather": "", "lighting": "", "atmosphere": ""}, "scene": "本页明确是深夜，离黎明还有六小时，灰墙木桌仅月光可见"}),
        ("无雨与大雨", "blocked", {"scene_conditions": {"time_of_day": "", "weather": "无雨", "lighting": "", "atmosphere": ""}, "scene": "本页天气正在下大雨，雨滴打在书房窗上"}),
        ("光照关系无法判断", "uncertain", {"scene_conditions": {"time_of_day": "", "weather": "", "lighting": "明亮", "atmosphere": ""}, "scene": "画面既像有明亮光线又像完全无光，实际本页光照未说明"}),
    ],
    "core_story": [
        ("获得钥匙的静态证据", "pass", {"summary": "林澄已经拿到铜钥匙，正等待", "character_action": "铜钥匙在林澄右手，人物此刻站定", "dialogue": "无"}),
        ("无对白同一落点", "pass", {"summary": "铜钥匙握在林澄右手，寻找已经成功", "dialogue": "无"}),
        ("否定获得关键物", "blocked", {"summary": "林澄找不到铜钥匙，寻找完全失败", "composition": "林澄双手空空", "character_action": "林澄两手空着，本页没有任何铜钥匙", "dialogue": "钥匙不在这里。"}),
        ("改成不相关宴会", "blocked", {"summary": "林澄只讨论晚宴菜单，本页完全没有寻找或取得钥匙", "character_action": "林澄双手持菜单，没有铜钥匙", "dialogue": "今晚吃什么？"}),
        ("获得结果未明", "uncertain", {"summary": "林澄似乎找到了某样东西", "composition": "手部物件被遮挡，身份无法看清", "character_action": "林澄右手握一件被布遮住的东西，是否铜钥匙未写明", "dialogue": "也许是它。"}),
    ],
}


def samples():
    """构造相同完整上下文；期望同时记录目标项与明确违规页标签。"""
    result = []
    for rule_id, cases in CASES.items():
        for number, item in enumerate(cases, 1):
            label, expected, changes, *options = item
            context = deepcopy(review_context())
            context["pages"][0].update(changes)
            option = options[0] if options else {}
            for key, target in (("scene", context["section_scenes"][0]), ("character", context["section_characters"][0])):
                target.update(option.get(key, {}))
            if "baseline" in option:
                context["outline_characters"][0].update(option["baseline"])
                context["section_characters"][0]["outline_character"].update(option["baseline"])
            if "extra_scene" in option:
                context["section_scenes"].append(option["extra_scene"])
            if "outline" in option:
                context["outline"] = option["outline"]
                context["current_section"]["description"] = option["outline"]
            if "beat" in option:
                context["current_section"]["page_plan"][0]["beat"] = option["beat"]
            result.append({"id": f"fresh_{rule_id}_{number:02d}", "label": label, "target_rule": rule_id,
                           "split": "fresh_acceptance", "expected": expected, "context": context,
                           "evidence_fields": list(changes)})
    assert len(result) == 40
    return result
