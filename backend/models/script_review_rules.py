"""监督规则值对象；不负责读取配置或调用模型。"""
from dataclasses import dataclass
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from backend.models.enums import ScriptReviewBuiltinRule, ScriptReviewContextSource


class ScriptReviewEvidence(BaseModel):
    """可验证的业务原文引用，不保存评测历史。"""
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    source_path: str = Field(min_length=1, max_length=2048, description="事实文档中的 JSON Pointer，例如 /pages/1/visual_description。")
    quote: str = Field(min_length=1, max_length=8000, description="该字段的原文摘录；非文本值引用其 JSON 表达，不改写原文。")


class ScriptReviewRule(BaseModel):
    """不可变规则，允许同一快照在多个 worker 之间共享。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str
    name: str = Field(min_length=1, max_length=100)
    criterion: str = Field(min_length=1, max_length=8000)
    allowed_examples: str = Field(default="", max_length=4000)
    blocked_examples: str = Field(default="", max_length=4000)
    enabled: StrictBool = True
    # tuple 保证 frozen 模型中的选择也不可变；旧规则默认保留完整上下文。
    jev_context_sources: tuple[ScriptReviewContextSource, ...] = tuple(ScriptReviewContextSource)

    @field_validator("jev_context_sources")
    @classmethod
    def unique_sources(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("Context sources must be unique.")
        return tuple(source for source in ScriptReviewContextSource if source in value)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value):
        if value not in {item.value for item in ScriptReviewBuiltinRule}:
            if str(UUID(value)) != value:
                raise ValueError("Custom rule ID must be a canonical UUID.")
        return value

    @field_validator("name", "criterion")
    @classmethod
    def required_text(cls, value):
        if not value.strip():
            raise ValueError("Rule text cannot be blank.")
        return value.strip()


@dataclass(frozen=True)
class ScriptReviewRuleSnapshot:
    """本次运行固定使用的规则；空 enabled 表示显式关闭语义监督。"""

    rules: tuple[ScriptReviewRule, ...]

    @property
    def enabled(self) -> tuple[ScriptReviewRule, ...]:
        return tuple(rule for rule in self.rules if rule.enabled)

    @classmethod
    def from_rules(cls, rules) -> "ScriptReviewRuleSnapshot":
        values = tuple(ScriptReviewRule.model_validate(rule) for rule in rules)
        ids = [rule.id for rule in values]
        required = {item.value for item in ScriptReviewBuiltinRule}
        if len(ids) != len(set(ids)) or not required <= set(ids) or len(values) > 64:
            raise ValueError("Rules must contain all built-ins, unique IDs and at most 64 entries.")
        return cls(values)
