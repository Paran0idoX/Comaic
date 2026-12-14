from pydantic import BaseModel, ConfigDict, Field
from backend.models.enums import ScriptReviewDecision
from backend.models.script_review_rules import ScriptReviewEvidence
from backend.models.scene_conditions import SceneConditions


class ScriptSceneItem(BaseModel):
    """当前脚本任务内的中心化场景设定。"""

    model_config = ConfigDict(extra="forbid")
    scene_key: str = Field(description="固定地点 key，同一地点跨分段复用，不包含天气、时段、光照或氛围。")
    name: str = Field(description="固定地点名称，不包含天气、时段、光照或氛围。")
    location_type: str = Field(description="地点类型。")
    reference_subject_key: str | None = Field(default=None, description="复用输入目录的准确 key；新地点返回 null。")
    environment_details: str = Field(description="建筑、空间布局、材质和固定陈设，不包含剧情环境条件或临时物件状态。")
    color_palette: str = Field(description="建筑、材质、固定陈设的固有颜色，不描述光照色调。")


class ScriptCharacterItem(BaseModel):
    """当前分段内的角色细化设定。"""

    character_key: str = Field(description="稳定角色 key，必须优先复用大纲角色基准中的 key。")
    name: str = Field(description="角色名称。")
    section_role: str = Field(description="该角色在当前分段中的叙事功能或状态。")
    current_hairstyle: str = Field(
        description="当前分段的基础发型版本；未改变发型时原样沿用默认值，湿乱等写 temporary_changes。"
    )
    current_clothing: str = Field(
        description="当前分段的基础服装版本；未换装时原样沿用大纲默认值，湿污破损等写 temporary_changes。"
    )
    current_accessories: str = Field(
        description="当前分段的基础配件版本；手持/收起等位置状态写 temporary_changes。"
    )
    temporary_changes: str = Field(
        default="",
        description="只在当前分段出现的临时状态、主要情绪与外观变化；没有则留空或按输出语言写“无”或“None”。",
    )


class SectionPagePlanItem(BaseModel):
    """逐页锁定可用地点和核心剧情，提前发现缺少承载地点的节奏规划。"""

    model_config = ConfigDict(extra="forbid")
    page_no: int = Field(gt=0, description="整部漫画中的全局绝对页码。")
    scene_key: str = Field(description="本段 scenes 中能够承载该页画面的地点 key。")
    beat: str = Field(description="该页一个瞬间能够呈现的核心剧情落点，与 scene_key 的地点一致，不写先后动作链。")


class SectionPlanItem(BaseModel):
    """故事节奏分段；同时锁定该分段的视觉设定。"""

    section_no: int = Field(description="分段编号。", gt=0)
    page_start: int = Field(description="该分段起始全局页码。", gt=0)
    page_end: int = Field(description="该分段结束全局页码。", gt=0)
    title: str = Field(description="分段标题。")
    description: str = Field(description="该分段的剧情功能、主要内容和按页推进的关键落点；每页对应一个可独立成画的瞬间，不把先后动作压在同一页。")
    page_plan: list[SectionPagePlanItem] = Field(description="按页列出 scene_key 和核心剧情落点，完整覆盖本段页码；先补齐实际需要的地点，再锁定规划。")
    scenes: list[ScriptSceneItem] = Field(description="该分段涉及的中心化场景设定。")
    characters: list[ScriptCharacterItem] = Field(description="该分段涉及的角色细化设定。")


class StoryPacingResponse(BaseModel):
    """故事节奏划分 Agent 的结构化输出。"""

    sections: list[SectionPlanItem] = Field(description="覆盖全部目标页数的故事节奏分段。")


class PageScriptItem(BaseModel):
    """单页字段结构；正文收束为 4 个核心字段，语义要求由本次启用的规则列表决定。"""

    section_no: int = Field(description="当前页面所属分段编号。", gt=0)
    page_no: int = Field(description="整部漫画中的全局绝对页码。", gt=0)
    scene_key: str = Field(description="本页绑定的中心化场景 key，必须能在 scenes 中找到。")
    scene_conditions: SceneConditions | None = Field(
        default=None,
        description="本页实际时段、天气、光照、氛围；新脚本必须填写对象，未指定项为空字符串。",
    )
    character_keys: list[str] = Field(
        default_factory=list,
        description="本页出现的中心化角色 key 列表，必须能在 characters 中找到。",
    )
    visual_description: str = Field(
        description="本页这一瞬间的核心画面：可见人物、姿态动作、表情视线及与环境/道具的交互。"
    )
    composition: str = Field(
        description="整页构图、景别、视角机位、前景中景背景层次与视觉焦点。"
    )
    temporary_state: str = Field(
        default="",
        description="仅记录偏离人物或场景固定设定的本页临时可见变化（如湿衣、伤痕、破损、门窗开合、临时物件状态）；无变化时为空字符串。",
    )
    dialogue: str = Field(
        description="本页对白或旁白；无文字时按输出语言写“无”或“None”。"
    )
    is_revision: bool = Field(default=False, description="是否为监督意见后的修订脚本。")
    revision_note: str = Field(default="", description="修订脚本对应的监督校正意见。")


class PageScriptWriterResponse(BaseModel):
    """分页脚本编写子 Agent 的结构化输出。"""

    pages: list[PageScriptItem] = Field(description="本次生成或修订的页面脚本列表。")


class ScriptReviewItem(BaseModel):
    """监督子 Agent 针对单页脚本输出的审查意见。"""

    page_no: int = Field(description="被审查的全局绝对页码。", gt=0)
    violated_rule_ids: list[str] = Field(default_factory=list, description="不通过时关联本次启用的违规规则 id；通过时为空。")
    passed: bool = Field(description="没有明确违反本次启用的监督规则时为 true；不得根据已关闭或未配置规则退回。")
    summary: str = Field(description="简洁的审查结论；不通过时指出具体字段、原文与违反的启用规则，不罗列正确内容或假设问题。")
    revision_suggestions: list[str] = Field(
        default_factory=list,
        description="只列消除启用规则明确违规所需的最小修改；通过时为空，不添加未配置的要求。",
    )


class ScriptSupervisorResponse(BaseModel):
    """监督子 Agent 的结构化输出。"""

    reviews: list[ScriptReviewItem] = Field(description="按单页组织的结构化审查意见列表。")


class ScriptRuleAssessment(BaseModel):
    """生产与试审共用三类语义结果（pass / blocked / uncertain）。"""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    rule_id: str
    decision: ScriptReviewDecision = Field(description="满足且足以判断为 pass；明确违规为 blocked；必要材料不足为 uncertain。")
    reason: str = Field(min_length=1, max_length=300, description="简短最终说明，遵循本次输出语言协议，仅依据当前规则和事实。")
    evidence: list[ScriptReviewEvidence] = Field(default_factory=list, description="blocked 必须引用可验证原文，至少一项来自当前待审页；其它结论可为空。")
    revision_suggestions: list[str] = Field(default_factory=list, description="blocked 时给出最小修订；pass/uncertain 时必须为空。")


class ScriptAssessmentPage(BaseModel):
    """模型只给逐项结论，页面 passed 与违规 ID 由程序计算。"""
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    page_no: int = Field(gt=0)
    rule_results: list[ScriptRuleAssessment]


class ScriptSupervisorAssessmentResponse(BaseModel):
    """所有监督调用使用同一模型输出协议，不随诊断开关变化。"""
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    reviews: list[ScriptAssessmentPage]


class ScriptTrialReviewItem(ScriptReviewItem):
    rule_results: list[ScriptRuleAssessment]
