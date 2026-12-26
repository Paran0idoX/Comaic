from copy import deepcopy
from typing import Any

from langchain_core.messages import HumanMessage

from backend.agents.agent_factory import create_structured_agent
from backend.agents.structured_output import ainvoke_structured_with_retries
from backend.agents.visual_agent_models import ShotPlanResponse
from backend.llm_clients.prompt_cache import active_warmup_gate
from backend.llm_clients.resilience import current_cancel_token
from backend.models.enums import ImagePromptType, ResolvedOutputLanguage
from backend.utils.json_utils import canonical_json
from backend.utils.output_language import (
    append_output_language_protocol,
    coerce_resolved_output_language,
)
from backend.utils.prompt_loader import PromptLoader


_PROMPT_TYPE_GUIDANCE: dict[ImagePromptType, str] = {
    ImagePromptType.TAG: (
        "输出逗号分隔的原子视觉标签/短语串（剔除“正在”“显得”“可以看到”等叙事长句虚词），依次涵盖画幅与镜头构图、"
        "出场人物方位/身份/核心造型/动作/表情/本页临时状态、可见道具与场景环境/光照/天气氛围；禁止写成整段长散文或带标题列表。"
    ),
    ImagePromptType.NATURAL_LANGUAGE: (
        "输出精炼连贯的自然语言画面描述（中文约 150–280 字，英文约 80–160 词），按“竖版镜头构图 → "
        "核心动作与明确视线 → 本页临时状态覆写 → 画面内可见的外貌与造型锚点 → 道具与场景光影氛围”顺序展开；"
        "只写当前景别内实际可见的部位，多人标明画面方位，不要输出标签堆砌、质量套话或冗长散文。"
    ),
    ImagePromptType.HYBRID: (
        "第一段输出精炼自然语言画面描述（突出竖版镜头层次、核心动作交互、视线落点与临时状态覆写，只写景别内可见部位），"
        "换行后第二段输出精炼的逗号分隔原子视觉标签短语，两段内容一致且互补，不包含标题前缀。"
    ),
}


class ShotPlannerAgent:
    """单次调用规划当前页参考选图元数据并直接生成目标格式的正向生图 Prompt。"""

    VERSION = "19"

    def __init__(
        self,
        *,
        llm: Any | None = None,
        llm_config: Any | None = None,
        system_prompt: str | None = None,
        max_structured_retries: int = 3,
        output_language: ResolvedOutputLanguage | str = ResolvedOutputLanguage.CHINESE,
        prompt_type: ImagePromptType = ImagePromptType.NATURAL_LANGUAGE,
    ):
        self.llm = llm if llm is not None else self._build_llm(llm_config)
        self.output_language = coerce_resolved_output_language(output_language)
        self.prompt_type = ImagePromptType(prompt_type)
        self.max_structured_retries = max_structured_retries
        base_prompt = system_prompt or PromptLoader.load_system("shot_planner_prompt.md")
        self.prompt = append_output_language_protocol(
            base_prompt,
            language=self.output_language,
            scope="shot_planner",
        )
        self.reference_protocol = PromptLoader.load("shot_planner_reference_protocol.md")
        self._agent = create_structured_agent(
            model=self.llm,
            system_prompt=self.prompt,
            response_model=ShotPlanResponse,
            name="shot_planner_agent",
        )

    async def plan(
        self,
        *,
        page: dict,
        snapshot: dict,
        available_controls: list[str],
        prompt_type: ImagePromptType | str | None = None,
    ) -> dict:
        resolved_prompt_type = (
            ImagePromptType(prompt_type)
            if prompt_type is not None
            else self.prompt_type
        )
        known_character_keys = {
            str(character.get("character_key", ""))
            for character in snapshot.get("characters", [])
        }
        known_prop_keys = {str(item["key"]) for item in snapshot.get("prop_catalog", [])}

        def validate(response: ShotPlanResponse) -> None:
            if not response.positive_prompt.strip():
                raise ValueError("shot plan positive_prompt cannot be empty")
            planned_character_keys = {
                subject.character_key for subject in response.subjects
            }
            unknown = planned_character_keys - known_character_keys
            if unknown:
                raise ValueError(f"shot plan contains unknown character keys: {sorted(unknown)}")
            missing = known_character_keys - planned_character_keys
            if missing:
                raise ValueError(f"shot plan omits page characters: {sorted(missing)}")

            # 唯一目录物品只能占据一个位置；集合去重会掩盖双持有或人物/场景冲突。
            prop_locations: dict[str, list[str]] = {}
            for subject_index, subject in enumerate(response.subjects):
                for prop_index, key in enumerate(subject.visible_prop_keys):
                    location = (
                        f"subjects[{subject_index}](character_key={subject.character_key})"
                        f".visible_prop_keys[{prop_index}]"
                    )
                    prop_locations.setdefault(key, []).append(location)
            for prop_index, key in enumerate(response.scene.visible_prop_keys):
                prop_locations.setdefault(key, []).append(f"scene.visible_prop_keys[{prop_index}]")
            unknown_props = set(prop_locations) - known_prop_keys
            if unknown_props:
                raise ValueError(
                    f"shot plan contains unknown prop keys: {sorted(unknown_props)}; "
                    f"allowed visible_prop_keys (prop_catalog): {sorted(known_prop_keys)}"
                )
            duplicate_locations = {
                key: locations for key, locations in prop_locations.items() if len(locations) > 1
            }
            if duplicate_locations:
                raise ValueError(
                    "shot plan assigns one catalog prop to multiple locations: "
                    + canonical_json(duplicate_locations)
                )

        # 按稳定性排序：全剧本共享协议与可用控制放最前，其次视觉快照，每页变化的脚本文本放末尾。
        async def _invoke_plan():
            return await ainvoke_structured_with_retries(
                self._agent,
                messages=[
                    HumanMessage(
                        content="\n\n".join(
                            [
                                self.reference_protocol.format(
                                    allowed_visible_prop_keys=canonical_json(sorted(known_prop_keys)),
                                    target_prompt_type=resolved_prompt_type.value,
                                    target_language=self.output_language.value,
                                    prompt_type_guidance=_PROMPT_TYPE_GUIDANCE[resolved_prompt_type],
                                ),
                                "可用结构控制：\n" + canonical_json(available_controls),
                                "本页只读角色基准、当前造型和场景设定：\n"
                                + canonical_json(self._visual_snapshot_for_planner(snapshot)),
                                "本页结构化脚本：\n" + canonical_json(page),
                            ]
                        )
                    )
                ],
                response_model=ShotPlanResponse,
                operation=f"shot_plan_page_{page.get('page_no')}",
                max_retries=self.max_structured_retries,
                validator=validate,
            )

        warmup_gate = active_warmup_gate()
        if warmup_gate is not None:
            async with warmup_gate.enter(current_cancel_token()):
                response = await _invoke_plan()
        else:
            response = await _invoke_plan()
        plan = response.model_dump(mode="json")
        plan["positive_prompt"] = plan["positive_prompt"].strip()
        available = {str(value).strip() for value in available_controls if str(value).strip()}
        requested = {
            str(value).strip()
            for value in plan.get("control_requirements", [])
            if str(value).strip()
        }
        dropped = requested - available
        plan["control_requirements"] = sorted(requested & available)
        if dropped:
            controls = ", ".join(sorted(dropped))
            plan["warnings"] = [
                {
                    "code": "shot_plan.control_unavailable",
                    "message": f"Dropped unavailable shot controls: {controls}.",
                }
            ]
        else:
            plan["warnings"] = []
        return plan

    @staticmethod
    def _visual_snapshot_for_planner(snapshot: dict[str, Any]) -> dict[str, Any]:
        """过滤角色身份/故事背景等非视觉叙事字段，让 ShotPlanner 聚焦可画视觉信息。"""
        cleaned = deepcopy(snapshot)
        for character in cleaned.get("characters") or []:
            if not isinstance(character, dict):
                continue
            identity = character.get("identity")
            if isinstance(identity, dict):
                identity.pop("role", None)
                identity.pop("background", None)
        return cleaned

    @staticmethod
    def _build_llm(llm_config: Any | None) -> Any:
        from backend.llm_clients.factory import create_chat_model

        if llm_config is None:
            raise ValueError("ShotPlannerAgent requires either llm or llm_config.")
        return create_chat_model(llm_config)
