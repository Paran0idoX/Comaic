"""大纲共创结构化问答卡片（ask_user）协议校验、Checkpoint 恢复与回答格式化工具。"""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage
from pydantic import BaseModel, Field

from backend.models.enums import ResolvedOutputLanguage


ASK_USER_TOOL_NAME = "ask_user"
ASK_USER_MARKER = "__COMAIC_ASK_USER__:"
MAX_ASK_QUESTIONS = 4
MIN_ASK_OPTIONS = 2
MAX_ASK_OPTIONS = 6
MAX_QUESTION_CHARS = 300
MAX_OPTION_CHARS = 120


class AskUserQuestionInput(BaseModel):
    """单道结构化澄清问题：2–6 个选项，可选单/多选与推荐项。"""

    question: str = Field(
        description="简明具体的澄清问题（如题材基调、主角动机、预期篇幅或结局方向）。"
    )
    options: list[str] = Field(
        description="2 到 5 个具体、有区分度的候选选项，避免笼统套话。"
    )
    multi_select: bool = Field(
        default=False,
        description="是否允许多选；默认 false 表示单选。",
    )
    recommended: str | None = Field(
        default=None,
        description="可选：最贴合当前语境的推荐选项，必须与 options 中某一项一致。",
    )


class AskUserToolInput(BaseModel):
    """ask_user 工具入参：一次提出 1 到 3 个核心问题。"""

    questions: list[AskUserQuestionInput] = Field(
        description="本次需要向作者确认的 1 到 3 个关键问题。"
    )


def _clean_text(value: Any, *, max_chars: int) -> str:
    text = " ".join(str(value or "").split()).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rstrip()
    return text


def normalize_ask_user_questions(
    raw_questions: list[AskUserQuestionInput | dict[str, Any]],
) -> list[dict[str, Any]]:
    """校验并归一化模型传入的问答列表；不合法时抛出面向模型的可操作错误。"""

    if not isinstance(raw_questions, list) or not raw_questions:
        raise ValueError("ask_user requires 1 to 3 questions; got an empty list.")
    if len(raw_questions) > MAX_ASK_QUESTIONS:
        raise ValueError(
            f"ask_user accepts at most {MAX_ASK_QUESTIONS} questions at once; "
            f"please combine or prioritize into 1-3 key questions."
        )

    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_questions, start=1):
        item = raw.model_dump() if isinstance(raw, BaseModel) else dict(raw or {})
        question = _clean_text(item.get("question"), max_chars=MAX_QUESTION_CHARS)
        if not question:
            raise ValueError(f"Question #{index} text cannot be empty.")

        raw_options = item.get("options")
        if not isinstance(raw_options, list):
            raise ValueError(
                f"Question #{index} must provide a list of {MIN_ASK_OPTIONS}-{MAX_ASK_OPTIONS} options."
            )

        deduped_options: list[str] = []
        seen_fold: set[str] = set()
        for opt in raw_options:
            cleaned = _clean_text(opt, max_chars=MAX_OPTION_CHARS)
            if not cleaned:
                continue
            folded = cleaned.casefold()
            if folded in seen_fold:
                continue
            seen_fold.add(folded)
            deduped_options.append(cleaned)

        if len(deduped_options) < MIN_ASK_OPTIONS:
            raise ValueError(
                f"Question #{index} ('{question}') needs at least {MIN_ASK_OPTIONS} distinct non-empty options."
            )
        if len(deduped_options) > MAX_ASK_OPTIONS:
            deduped_options = deduped_options[:MAX_ASK_OPTIONS]

        multi_select = bool(item.get("multi_select", False))
        raw_recommended = _clean_text(item.get("recommended"), max_chars=MAX_OPTION_CHARS)
        matched_recommended: str | None = None
        if raw_recommended:
            rec_fold = raw_recommended.casefold()
            for opt in deduped_options:
                if opt.casefold() == rec_fold:
                    matched_recommended = opt
                    break

        normalized.append(
            {
                "id": f"q{index}",
                "question": question,
                "options": deduped_options,
                "multi_select": multi_select,
                "recommended": matched_recommended,
            }
        )
    return normalized


def build_ask_user_payload(
    raw_questions: list[AskUserQuestionInput | dict[str, Any]],
    *,
    ask_id: str | None = None,
) -> dict[str, Any]:
    """构建带稳定 ask_id 的问答卡片载荷。"""

    questions = normalize_ask_user_questions(raw_questions)
    resolved_id = (ask_id or "").strip() or f"ask_{uuid4().hex[:12]}"
    return {
        "ask_id": resolved_id,
        "questions": questions,
    }


def encode_ask_user_tool_message(
    ask_payload: dict[str, Any],
    *,
    language: ResolvedOutputLanguage = ResolvedOutputLanguage.CHINESE,
) -> str:
    """将问答卡片编码进 ToolMessage：首行持久化载荷，次行指示模型简短收尾。"""

    encoded = json.dumps(ask_payload, ensure_ascii=False, separators=(",", ":"))
    if language == ResolvedOutputLanguage.ENGLISH:
        instruction = (
            "The interactive question card has been presented to the user. "
            "End your turn now with one brief sentence inviting the user to choose or fill in the card below. "
            "Do not repeat the options list in your reply and do not call any other tool."
        )
    else:
        instruction = (
            "已向用户展示结构化问答卡片，等待用户选择。请立即结束本轮回复，"
            "仅用一句简短自然的话引导用户在下方卡片中选择或填写即可，不要在正文中重复罗列选项列表，也不要再调用其他工具。"
        )
    return f"{ASK_USER_MARKER}{encoded}\n{instruction}"


def decode_ask_user_tool_message(content: str) -> dict[str, Any] | None:
    """从 ToolMessage 文本首行解析持久化的 ask_user 卡片载荷。"""

    if not isinstance(content, str) or not content.startswith(ASK_USER_MARKER):
        return None
    first_line = content.split("\n", 1)[0]
    raw_json = first_line[len(ASK_USER_MARKER) :].strip()
    if not raw_json:
        return None
    try:
        parsed = json.loads(raw_json)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    ask_id = str(parsed.get("ask_id") or "").strip()
    raw_questions = parsed.get("questions")
    if not ask_id or not isinstance(raw_questions, list) or not raw_questions:
        return None
    try:
        questions = normalize_ask_user_questions(raw_questions)
    except ValueError:
        return None
    return {"ask_id": ask_id, "questions": questions}


def extract_pending_ask_from_messages(
    messages: list[BaseMessage],
) -> dict[str, Any] | None:
    """从 checkpoint 消息历史提取尚未回答的最新问答卡片；若之后已有新用户消息则返回 None。"""

    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return None
        if isinstance(message, ToolMessage):
            text = message.content if isinstance(message.content, str) else ""
            decoded = decode_ask_user_tool_message(text)
            if decoded is not None:
                return decoded
    return None


def _item_answer_text(item: dict[str, Any]) -> str:
    selected = [
        " ".join(str(opt or "").split()).strip()
        for opt in (item.get("selected_options") or [])
        if str(opt or "").strip()
    ]
    custom = " ".join(str(item.get("custom_text") or "").split()).strip()
    parts: list[str] = []
    if selected:
        parts.extend(selected)
    if custom and custom not in parts:
        parts.append(custom)
    return " / ".join(parts)


def format_ask_answers_message(
    ask_answers: dict[str, Any],
    *,
    language: ResolvedOutputLanguage = ResolvedOutputLanguage.CHINESE,
) -> str:
    """将结构化问答提交格式化为自然可读的用户消息，写入对话流与聊天记录。"""

    skipped_all = bool(ask_answers.get("skipped_all", False))
    answers = list(ask_answers.get("answers") or [])
    if skipped_all or not answers:
        if language == ResolvedOutputLanguage.ENGLISH:
            return "Skipped these questions. Please continue with your recommended direction or propose the next step."
        return "跳过这些问题，请按你的建议继续推进或换个角度继续讨论。"

    answered_lines: list[str] = []
    any_answered = False
    for index, raw_item in enumerate(answers, start=1):
        item = dict(raw_item or {})
        question = " ".join(str(item.get("question") or "").split()).strip() or f"Q{index}"
        is_skipped = bool(item.get("skipped", False))
        answer_text = "" if is_skipped else _item_answer_text(item)
        if answer_text:
            any_answered = True
            answered_lines.append(f"{index}. {question} -> {answer_text}")
        else:
            skipped_label = "Skipped" if language == ResolvedOutputLanguage.ENGLISH else "已跳过"
            answered_lines.append(f"{index}. {question} -> {skipped_label}")

    if not any_answered:
        if language == ResolvedOutputLanguage.ENGLISH:
            return "Skipped these questions. Please continue with your recommended direction or propose the next step."
        return "跳过这些问题，请按你的建议继续推进或换个角度继续讨论。"

    header = (
        "Here are my answers to the questions:"
        if language == ResolvedOutputLanguage.ENGLISH
        else "针对上述问题，我的选择如下："
    )
    return header + "\n" + "\n".join(answered_lines)


def extract_accepted_decision_texts(ask_answers: dict[str, Any]) -> list[str]:
    """抽取作者在卡片中明确作答（非跳过）的条目，自动沉淀为已采纳创作决定。"""

    if bool(ask_answers.get("skipped_all", False)):
        return []
    decisions: list[str] = []
    for raw_item in ask_answers.get("answers") or []:
        item = dict(raw_item or {})
        if bool(item.get("skipped", False)):
            continue
        answer_text = _item_answer_text(item)
        if not answer_text:
            continue
        question = " ".join(str(item.get("question") or "").split()).strip()
        text = f"{question}：{answer_text}" if question else answer_text
        if len(text) > 4000:
            text = text[:4000]
        decisions.append(text)
    return decisions
