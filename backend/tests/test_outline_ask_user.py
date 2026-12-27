"""大纲共创结构化问答卡片（ask_user）协议校验、Checkpoint 恢复、决策沉淀与 SSE 接口回归测试。"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.agents.ask_user import (
    build_ask_user_payload,
    decode_ask_user_tool_message,
    encode_ask_user_tool_message,
    extract_accepted_decision_texts,
    extract_pending_ask_from_messages,
    format_ask_answers_message,
)
from backend.agents.outline_agent import OutlineAgent
from backend.api.outline import router as outline_router
from backend.db.base import Base
from backend.db.checkpointer import open_checkpointer
from backend.db.session import get_session, get_session_factory
from backend.models.comic import LLMConfig
from backend.models.enums import DecisionState, LLMProvider, ResolvedOutputLanguage
from backend.repositories.comic_repository import ComicRepository
from backend.services.outline_service import OutlineService


def _parse_sse_frames(text: str) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
        if data_lines:
            frames.append((event_name, json.loads("\n".join(data_lines))))
    return frames


def test_ask_user_normalization_validation_and_checkpoint_extract() -> None:
    payload = build_ask_user_payload(
        [
            {
                "question": "  主角的核心动机是什么？ ",
                "options": ["寻找失踪亲人", "寻找失踪亲人", "守护旧工坊", "揭开港口秘密"],
                "multi_select": False,
                "recommended": "守护旧工坊",
            },
            {
                "question": "偏好哪些叙事元素？",
                "options": ["悬疑推理", "轻喜剧", "群像日常"],
                "multi_select": True,
                "recommended": "不存在的选项",
            },
        ],
        ask_id="ask_demo_1",
    )
    assert payload["ask_id"] == "ask_demo_1"
    assert len(payload["questions"]) == 2
    assert payload["questions"][0]["options"] == ["寻找失踪亲人", "守护旧工坊", "揭开港口秘密"]
    assert payload["questions"][0]["recommended"] == "守护旧工坊"
    assert payload["questions"][1]["recommended"] is None

    with pytest.raises(ValueError, match="1 to 3 questions"):
        build_ask_user_payload([])
    with pytest.raises(ValueError, match="at least 2 distinct"):
        build_ask_user_payload([{"question": "只有一个选项", "options": ["唯一项", "唯一项"]}])

    encoded = encode_ask_user_tool_message(payload, language=ResolvedOutputLanguage.CHINESE)
    assert decode_ask_user_tool_message(encoded) == payload

    pending_messages = [
        HumanMessage(content="我想画个海港悬疑漫画"),
        AIMessage(
            content="",
            tool_calls=[{"id": "call_ask_1", "name": "ask_user", "args": {"questions": []}}],
        ),
        ToolMessage(content=encoded, tool_call_id="call_ask_1", name="ask_user"),
        AIMessage(content="请在下方卡片中选择你的想法。"),
    ]
    assert extract_pending_ask_from_messages(pending_messages) == payload

    answered_messages = [*pending_messages, HumanMessage(content="我选守护旧工坊")]
    assert extract_pending_ask_from_messages(answered_messages) is None


def test_format_ask_answers_and_accepted_decision_extraction() -> None:
    answers = {
        "ask_id": "ask_1",
        "skipped_all": False,
        "answers": [
            {
                "question_id": "q1",
                "question": "预期篇幅",
                "selected_options": ["16-24页短篇"],
                "custom_text": "",
                "skipped": False,
            },
            {
                "question_id": "q2",
                "question": "核心元素",
                "selected_options": ["悬疑", "日常"],
                "custom_text": "带一点蒸汽朋克",
                "skipped": False,
            },
            {
                "question_id": "q3",
                "question": "结局倾向",
                "selected_options": [],
                "custom_text": "",
                "skipped": True,
            },
        ],
    }
    zh_text = format_ask_answers_message(answers, language=ResolvedOutputLanguage.CHINESE)
    assert "1. 预期篇幅 -> 16-24页短篇" in zh_text
    assert "2. 核心元素 -> 悬疑 / 日常 / 带一点蒸汽朋克" in zh_text
    assert "3. 结局倾向 -> 已跳过" in zh_text

    en_text = format_ask_answers_message(answers, language=ResolvedOutputLanguage.ENGLISH)
    assert "Here are my answers" in en_text
    assert "3. 结局倾向 -> Skipped" in en_text

    decisions = extract_accepted_decision_texts(answers)
    assert decisions == [
        "预期篇幅：16-24页短篇",
        "核心元素：悬疑 / 日常 / 带一点蒸汽朋克",
    ]
    assert extract_accepted_decision_texts({"ask_id": "ask_1", "skipped_all": True, "answers": []}) == []


def test_outline_ask_user_sse_refresh_recovery_and_decision_persistence(
    tmp_path: Path, monkeypatch
) -> None:
    """完整验证 ask_user SSE 推送、resolve 刷新恢复、提交回答沉淀 author_decisions 与清空待答状态。"""

    engine = create_engine(
        "sqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    checkpoint_db = f"sqlite:///{(tmp_path / 'ask-checkpoint.sqlite3').as_posix()}"
    orig_open_cp = open_checkpointer
    monkeypatch.setattr(
        "backend.agents.outline_agent.open_checkpointer",
        lambda database_url=None: orig_open_cp(checkpoint_db),
    )

    with factory() as session:
        session.add(
            LLMConfig(
                name="Test LLM",
                provider=LLMProvider.OPENAI_COMPATIBLE,
                base_url="http://localhost/v1",
                model_names=["test-model"],
                default_model="test-model",
                api_key="test-key",
                is_active=True,
            )
        )
        repo = ComicRepository(session)
        project = repo.create_project(title="问答卡片测试项目")
        outline_session = OutlineService(repo).create_outline_session(project_id=project.id)
        project_id = project.id
        session_id = outline_session.id
        thread_id = outline_session.thread_id
        session.commit()

    ask_card = build_ask_user_payload(
        [
            {
                "question": "故事基调更偏向哪种？",
                "options": ["轻松温馨悬疑", "冷峻硬核推理"],
                "multi_select": False,
                "recommended": "轻松温馨悬疑",
            },
            {
                "question": "预期篇幅范围？",
                "options": ["8-12页", "16-24页"],
                "multi_select": False,
                "recommended": "16-24页",
            },
        ],
        ask_id="ask_e2e_01",
    )
    recorded_prompts: list[dict] = []
    turn_counter = {"n": 0}

    class FakeOutlineAgent:
        load_conversation_messages = staticmethod(OutlineAgent.load_conversation_messages)
        load_pending_ask_user = staticmethod(OutlineAgent.load_pending_ask_user)

        def __init__(self, **_kwargs):
            self._ask: dict | None = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc_val, tb):
            return None

        async def chat(
            self,
            *,
            thread_id: str,
            user_message: str,
            current_outline: str = "",
            current_characters=None,
            output_language=None,
        ):
            del current_characters, output_language
            turn_counter["n"] += 1
            recorded_prompts.append(
                {"turn": turn_counter["n"], "user_message": user_message, "current_outline": current_outline}
            )
            async with orig_open_cp(checkpoint_db) as cp:
                # 模拟写入 checkpoint 消息以验证刷新恢复逻辑
                prev = await cp.aget({"configurable": {"thread_id": thread_id}})
                msgs = list((prev or {}).get("channel_values", {}).get("messages", []))
                msgs.append(HumanMessage(id=f"u{turn_counter['n']}", content=user_message))
                if turn_counter["n"] == 1:
                    self._ask = ask_card
                    encoded = encode_ask_user_tool_message(ask_card)
                    msgs.append(
                        AIMessage(
                            id="a1_call",
                            content="",
                            tool_calls=[{"id": "tc1", "name": "ask_user", "args": {"questions": []}}],
                        )
                    )
                    msgs.append(ToolMessage(id="t1", content=encoded, tool_call_id="tc1", name="ask_user"))
                    reply = "我整理了两个方向问题，请在下方卡片中点选。"
                    msgs.append(AIMessage(id="a1_reply", content=reply))
                else:
                    self._ask = None
                    reply = "收到你的选择，我已经据此明确了故事基调和篇幅。"
                    msgs.append(AIMessage(id=f"a{turn_counter['n']}_reply", content=reply))
                await cp.aput(
                    {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
                    {
                        "v": 1,
                        "id": f"cp_{turn_counter['n']}",
                        "ts": "2026-12-27T00:00:00Z",
                        "channel_values": {"messages": msgs},
                        "channel_versions": {"messages": turn_counter["n"]},
                        "versions_seen": {},
                    },
                    {},
                    {},
                )
            yield reply

        def consume_updated_outline(self):
            return None

        def consume_ask_user(self):
            card = self._ask
            self._ask = None
            return card

    monkeypatch.setattr("backend.services.outline_service.OutlineAgent", FakeOutlineAgent)

    app = FastAPI()
    app.include_router(outline_router)

    def _override_session():
        with factory() as db:
            yield db

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_session_factory] = lambda: factory

    try:
        with TestClient(app) as client:
            # 1. 首轮发消息触发 ask_user SSE
            resp1 = client.post(
                "/api/outline/chat/stream",
                json={
                    "request_id": "req_ask_1",
                    "thread_id": thread_id,
                    "message": "我想画一个旧港钟表塔的短篇漫画",
                },
            )
            assert resp1.status_code == 200
            frames1 = _parse_sse_frames(resp1.text)
            ask_events = [payload for name, payload in frames1 if name == "ask_user"]
            assert len(ask_events) == 1
            assert ask_events[0]["ask"] == ask_card
            done1 = next(payload for name, payload in frames1 if name == "done")
            assert done1["ask_user"] == ask_card

            # 2. 刷新页面（sessions/resolve）必须恢复 pending_ask
            resolved1 = client.post("/api/outline/sessions/resolve", json={"project_id": project_id})
            assert resolved1.status_code == 200
            assert resolved1.json()["pending_ask"] == ask_card

            # 3. 提交问答卡片结果（含 1 题跳过）
            resp2 = client.post(
                "/api/outline/chat/stream",
                json={
                    "request_id": "req_ask_2",
                    "thread_id": thread_id,
                    "message": "",
                    "ask_answers": {
                        "ask_id": ask_card["ask_id"],
                        "skipped_all": False,
                        "answers": [
                            {
                                "question_id": "q1",
                                "question": "故事基调更偏向哪种？",
                                "selected_options": ["轻松温馨悬疑"],
                                "custom_text": "",
                                "skipped": False,
                            },
                            {
                                "question_id": "q2",
                                "question": "预期篇幅范围？",
                                "selected_options": [],
                                "custom_text": "",
                                "skipped": True,
                            },
                        ],
                    },
                },
            )
            assert resp2.status_code == 200
            frames2 = _parse_sse_frames(resp2.text)
            done2 = next(payload for name, payload in frames2 if name == "done")
            assert done2["ask_user"] is None

            # 验证非跳过选择已自动写入 author_decisions 且注入本轮上下文
            with factory() as db:
                decisions = ComicRepository(db).decisions(session_id)
                assert len(decisions) == 1
                assert decisions[0].state == DecisionState.ACCEPTED
                assert decisions[0].content == "故事基调更偏向哪种？：轻松温馨悬疑"
            assert "故事基调更偏向哪种？：轻松温馨悬疑" in recorded_prompts[1]["current_outline"]
            assert "1. 故事基调更偏向哪种？ -> 轻松温馨悬疑" in recorded_prompts[1]["user_message"]
            assert "2. 预期篇幅范围？ -> 已跳过" in recorded_prompts[1]["user_message"]

            # 4. 回答后再次刷新，pending_ask 已清空
            resolved2 = client.post("/api/outline/sessions/resolve", json={"project_id": project_id})
            assert resolved2.status_code == 200
            assert resolved2.json()["pending_ask"] is None
    finally:
        engine.dispose()
