"""决策问题、答案与只读配置，不依赖生成式 ChatModel。"""

from dataclasses import dataclass, field
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, JsonValue

from backend.models.enums import DecisionQuestionType

DEFAULT_BASE_URL = "https://api.typesafe.ai"
DEFAULT_MODEL = "jev-1.13.0"


@dataclass(frozen=True)
class JevConfigInput:
    """实例创建时冻结配置，Key 仅留在内存且不出现在 repr 中。"""

    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    api_key: str | None = field(default=None, repr=False)
    script_supervisor_enabled: bool = False
    pass_threshold: float = 0.98


class DecisionModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ChoiceQuestion(DecisionModel):
    type: Literal[DecisionQuestionType.CHOICE] = DecisionQuestionType.CHOICE
    instructions: str = Field(min_length=1)
    criteria: dict[str, str | dict[str, JsonValue] | list[JsonValue]] = Field(min_length=2, max_length=255)


class NoulQuestion(DecisionModel):
    type: Literal[DecisionQuestionType.NOUL] = DecisionQuestionType.NOUL
    instructions: str = Field(min_length=1)


class ScoreQuestion(DecisionModel):
    type: Literal[DecisionQuestionType.SCORE] = DecisionQuestionType.SCORE
    instructions: str = Field(min_length=1)
    criteria: list[str] = Field(min_length=2, max_length=255)


Question = Annotated[ChoiceQuestion | NoulQuestion | ScoreQuestion, Field(discriminator="type")]


class ChoiceAnswer(DecisionModel):
    type: Literal[DecisionQuestionType.CHOICE]
    choice: str
    probabilities: dict[str, StrictFloat]
    confidence: StrictFloat = Field(ge=0, le=1)


class NoulAnswer(DecisionModel):
    type: Literal[DecisionQuestionType.NOUL]
    noul: StrictFloat = Field(ge=0, le=1)


class ScoreAnswer(DecisionModel):
    type: Literal[DecisionQuestionType.SCORE]
    score: StrictFloat
    probabilities: dict[str, StrictFloat]
    legend: dict[str, str]
    confidence: StrictFloat = Field(ge=0, le=1)


Answer = Annotated[ChoiceAnswer | NoulAnswer | ScoreAnswer, Field(discriminator="type")]


class DecisionUsage(DecisionModel):
    input_tokens: StrictInt = Field(ge=0)
    output_tokens: StrictInt = Field(ge=0)


class DecisionResponse(DecisionModel):
    model: str = Field(min_length=1)
    answers: dict[str, Answer]
    usage: DecisionUsage
