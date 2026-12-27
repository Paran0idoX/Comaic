"""前缀缓存布局、Anthropic 断点、首请求预热、用量归一化、错误分级退避与自适应并发离线测试。"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.prompt_values import ChatPromptValue
from pydantic import BaseModel

from backend.agents.page_script_writer_agent import PageScriptWriterAgent
from backend.agents.script_review_context import build_review_facts
from backend.agents.script_supervisor_agent import ScriptSupervisorAgent
from backend.agents.shot_planner_agent import ShotPlannerAgent
from backend.agents.structured_output import (
    StructuredOutputError,
    ainvoke_structured_with_retries,
)
from backend.decision_clients.models import JevConfigInput
from backend.llm_clients.concurrency import (
    AdaptiveConcurrencyController,
    concurrency_controller_scope,
)
from backend.llm_clients.prompt_cache import (
    PrefixCacheWarmupGate,
    anthropic_prompt_cache_model_class,
    apply_anthropic_prompt_cache,
)
from backend.llm_clients.resilience import (
    LLMErrorCategory,
    cancel_token_scope,
    classify_llm_error,
    compute_backoff_seconds,
    extract_retry_after_seconds,
)
from backend.llm_clients.system_prompt import system_prompt_model_class
from backend.llm_clients.usage import (
    LLMUsageCallbackHandler,
    LLMUsageTracker,
    extract_token_usage,
    llm_usage_scope,
)
from backend.utils.script_review_rule_loader import default_script_review_rules


class _DemoOutput(BaseModel):
    value: str


class _FakeHttpResponse:
    def __init__(self, status_code: int, headers: dict[str, str] | None = None):
        self.status_code = status_code
        self.headers = headers or {}


class _FakeStatusError(Exception):
    def __init__(self, message: str, status_code: int, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.response = _FakeHttpResponse(status_code, headers)


# ----------------------------------------------------------------------
# 1. 前缀稳定排序验证
# ----------------------------------------------------------------------


def test_writer_input_places_shared_context_before_per_page_fields() -> None:
    kwargs = dict(
        outline="共享故事大纲内容" * 20,
        total_pages=12,
        current_section={"section_no": 2, "page_start": 5, "page_end": 8, "title": "旧书店", "description": "调查线索"},
        section_scenes=[{"scene_key": "bookstore", "name": "旧书店", "environment_details": "木书架"}],
        section_characters=[{"character_key": "lin", "name": "林澄", "current_clothing": "风衣"}],
        previous_context={"completed_section_summaries": [{"section_no": 1, "summary": "开场"}]},
        outline_characters=[{"character_key": "lin", "name": "林澄", "appearance": "黑发"}],
        user_requirement="保持悬疑节奏",
        feedback="",
        is_revision=False,
    )
    p5 = PageScriptWriterAgent._build_section_input(target_page_no=5, current_pages=[], **kwargs)
    p6 = PageScriptWriterAgent._build_section_input(
        target_page_no=6,
        current_pages=[{"page_no": 5, "visual_description": "第五页内容"}],
        **kwargs,
    )

    # 共享前缀必须覆盖到大纲、角色基准、分段设定和允许 key 之后才出现差异。
    anchor = "本页 character_keys 允许值（只能逐字复制，或无角色时返回空数组）：lin"
    assert anchor in p5 and anchor in p6
    prefix_end = p5.index(anchor) + len(anchor)
    assert p5[:prefix_end] == p6[:prefix_end]
    assert p5.index("漫画大纲：") < p5.index("本次唯一允许输出页码：5")


def test_supervisor_review_input_keeps_shared_facts_prefix_identical() -> None:
    supervisor = ScriptSupervisorAgent(
        llm=object(),
        jev_config=JevConfigInput(),
        rules_snapshot=default_script_review_rules(),
    )
    shared = dict(
        outline="固定大纲正文" * 20,
        current_section={
            "section_no": 1,
            "page_start": 1,
            "page_end": 3,
            "title": "书房",
            "description": "发现钥匙",
            "page_plan": [
                {"page_no": 1, "scene_key": "study", "beat": "走进书房"},
                {"page_no": 2, "scene_key": "study", "beat": "拿起铜钥匙"},
            ],
        },
        section_scenes=[{"scene_key": "study", "name": "书房", "environment_details": "木桌"}],
        section_characters=[{"character_key": "lin", "name": "林澄"}],
        outline_characters=[{"character_key": "lin", "name": "林澄", "appearance": "黑发"}],
    )
    facts1 = build_review_facts(pages=[{"page_no": 1, "visual_description": "A"}], readonly_pages=[], **shared)
    facts2 = build_review_facts(pages=[{"page_no": 2, "visual_description": "B"}], readonly_pages=[], **shared)
    prompt1 = supervisor._build_review_input(facts=facts1)
    prompt2 = supervisor._build_review_input(facts=facts2)

    marker = '"pages": {'
    assert marker in prompt1 and marker in prompt2
    cut = prompt1.index(marker) + len(marker)
    assert prompt1[:cut] == prompt2[:cut]
    assert prompt1.index('"outline"') < prompt1.index("待审页码：第 1 页")
    assert "待审页码：第 2 页" in prompt2 and "只读页码：无" in prompt2


@pytest.mark.asyncio
async def test_shot_planner_puts_protocol_before_page_script(monkeypatch) -> None:
    captured_messages: list[str] = []

    async def fake_invoke(agent, *, messages, response_model, operation, max_retries, validator):
        del agent, response_model, operation, max_retries, validator
        captured_messages.append(messages[0].content)
        return SimpleNamespace(
            model_dump=lambda mode="json": {
                "positive_prompt": "medium shot of Lin in study",
                "subjects": [],
                "scene": {"background_visible": True, "visible_prop_keys": []},
                "control_requirements": [],
            }
        )

    monkeypatch.setattr(
        "backend.agents.shot_planner_agent.ainvoke_structured_with_retries",
        fake_invoke,
    )
    planner = ShotPlannerAgent(llm=object())
    snapshot = {"characters": [], "scene": {"scene_key": "study"}, "prop_catalog": []}
    await planner.plan(page={"page_no": 1, "visual_description": "页面一"}, snapshot=snapshot, available_controls=[])
    await planner.plan(page={"page_no": 2, "visual_description": "页面二"}, snapshot=snapshot, available_controls=[])

    assert len(captured_messages) == 2
    marker = "本页结构化脚本："
    cut = captured_messages[0].index(marker) + len(marker)
    assert captured_messages[0][:cut] == captured_messages[1][:cut]
    assert captured_messages[0].index("可用结构控制：") < captured_messages[0].index(marker)


# ----------------------------------------------------------------------
# 2. Anthropic Prompt Cache Mixin 测试
# ----------------------------------------------------------------------


def test_anthropic_prompt_cache_mixin_composes_cleanly_with_global_system_prompt() -> None:
    class BaseFakeAnthropicModel:
        def _convert_input(self, model_input):
            return ChatPromptValue(messages=list(model_input))

        def _get_request_payload(self, input_, *, stop=None, **kwargs):
            del stop, kwargs
            msgs = self._convert_input(input_).to_messages()
            system = next((m.content for m in msgs if isinstance(m, SystemMessage)), None)
            formatted = [
                {"role": "user" if isinstance(m, HumanMessage) else "assistant", "content": m.content}
                for m in msgs
                if not isinstance(m, SystemMessage)
            ]
            return {"model": "claude-test", "system": system, "messages": formatted}

    wrapped_cls = anthropic_prompt_cache_model_class(
        system_prompt_model_class(BaseFakeAnthropicModel)
    )
    model = wrapped_cls()
    model.global_system_prompt = "GLOBAL_PREFIX"

    original = [
        SystemMessage(content="TASK_PROMPT"),
        HumanMessage(content="turn 1"),
        AIMessage(content="reply 1"),
        HumanMessage(content="turn 2"),
    ]
    snapshot = deepcopy(original)

    # _convert_input 保持干净字符串，兼容既有全局系统提示词契约
    converted = model._convert_input(original).to_messages()
    assert original == snapshot
    assert converted[0].content == "GLOBAL_PREFIX\n\nTASK_PROMPT"

    # 实际 HTTP 请求 payload 自动附加 system + 倒数两条消息滚动双断点
    payload = model._get_request_payload(original)
    assert payload["system"] == [
        {
            "type": "text",
            "text": "GLOBAL_PREFIX\n\nTASK_PROMPT",
            "cache_control": {"type": "ephemeral"},
        }
    ]
    assert payload["messages"][0]["content"] == "turn 1"
    assert payload["messages"][1]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert payload["messages"][2]["content"][0]["cache_control"] == {"type": "ephemeral"}


def test_apply_anthropic_prompt_cache_skips_empty_messages() -> None:
    messages = [SystemMessage(content="sys"), HumanMessage(content="   ")]
    result = apply_anthropic_prompt_cache(messages)
    assert isinstance(result[0].content, list)
    assert result[1].content == "   "


# ----------------------------------------------------------------------
# 3. Token 用量与缓存命中率归一化
# ----------------------------------------------------------------------


def test_extract_token_usage_normalizes_deepseek_openai_and_anthropic() -> None:
    ds_msg = AIMessage(
        content="ok",
        usage_metadata={"input_tokens": 1000, "output_tokens": 200, "total_tokens": 1200},
        response_metadata={
            "model_name": "deepseek-chat",
            "token_usage": {
                "prompt_tokens": 1000,
                "completion_tokens": 200,
                "prompt_cache_hit_tokens": 768,
                "prompt_cache_miss_tokens": 232,
            },
        },
    )
    ds = extract_token_usage(ds_msg)
    assert ds is not None
    assert ds.input_tokens == 1000
    assert ds.cached_input_tokens == 768
    assert ds.uncached_input_tokens == 232
    assert ds.cache_hit_rate == 0.768

    oai_msg = AIMessage(
        content="ok",
        response_metadata={
            "token_usage": {
                "prompt_tokens": 2000,
                "completion_tokens": 100,
                "prompt_tokens_details": {"cached_tokens": 1500},
            }
        },
    )
    oai = extract_token_usage(oai_msg)
    assert oai is not None
    assert oai.cached_input_tokens == 1500
    assert oai.cache_hit_rate == 0.75

    anth_msg = AIMessage(
        content="ok",
        response_metadata={
            "usage": {
                "input_tokens": 200,
                "output_tokens": 50,
                "cache_read_input_tokens": 800,
                "cache_creation_input_tokens": 0,
            }
        },
    )
    anth = extract_token_usage(anth_msg)
    assert anth is not None
    assert anth.input_tokens == 1000
    assert anth.cached_input_tokens == 800
    assert anth.cache_hit_rate == 0.8


@pytest.mark.asyncio
async def test_usage_tracker_parent_chaining_and_callback() -> None:
    parent = LLMUsageTracker(record_calls=True)
    child = LLMUsageTracker(parent=parent)
    cb = LLMUsageCallbackHandler(child)

    msg = AIMessage(
        content="ok",
        usage_metadata={
            "input_tokens": 1000,
            "output_tokens": 120,
            "total_tokens": 1120,
            "input_token_details": {"cache_read": 600},
        },
        response_metadata={"model_name": "deepseek-v4-flash"},
    )
    fake_resp = SimpleNamespace(generations=[[SimpleNamespace(message=msg)]])
    await cb.on_llm_end(fake_resp)
    await cb.on_llm_end(fake_resp)

    child_summary = child.to_summary()
    parent_summary = parent.to_summary()
    assert child_summary["calls"] == 2
    assert child_summary["cached_input_tokens"] == 1200
    assert child_summary["cache_hit_rate"] == 0.6
    assert parent_summary["calls"] == 2
    assert len(parent_summary["per_call"]) == 2


# ----------------------------------------------------------------------
# 4. 并发首请求预热门闩测试
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_prefix_cache_warmup_gate_serializes_leader_then_releases_followers() -> None:
    gate = PrefixCacheWarmupGate()
    timeline: list[tuple[str, str]] = []
    leader_done = False

    async def worker(name: str):
        nonlocal leader_done
        async with gate.enter() as is_leader:
            if is_leader:
                timeline.append((name, "leader_start"))
                await asyncio.sleep(0.03)
                leader_done = True
                timeline.append((name, "leader_end"))
            else:
                assert leader_done is True
                timeline.append((name, "follower_start"))

    await asyncio.gather(*(worker(f"w{i}") for i in range(4)))
    assert gate.leader_runs == 1
    assert gate.follower_waits == 3
    assert timeline[0] == ("w0", "leader_start")
    assert timeline[1] == ("w0", "leader_end")


@pytest.mark.asyncio
async def test_prefix_cache_warmup_gate_releases_on_leader_error_and_respects_cancel() -> None:
    gate = PrefixCacheWarmupGate()

    async def failing_leader():
        async with gate.enter():
            await asyncio.sleep(0.01)
            raise RuntimeError("boom")

    async def follower():
        async with gate.enter():
            return "ok"

    results = await asyncio.gather(failing_leader(), follower(), return_exceptions=True)
    assert isinstance(results[0], RuntimeError)
    assert results[1] == "ok"

    gate2 = PrefixCacheWarmupGate(max_wait_seconds=5.0)
    cancel_token = asyncio.Event()

    async def slow_leader():
        async with gate2.enter():
            await asyncio.sleep(1.0)

    async def cancelled_follower():
        await asyncio.sleep(0.01)
        async with gate2.enter(cancel_token):
            return "should_not_run"

    leader_task = asyncio.create_task(slow_leader())
    follower_task = asyncio.create_task(cancelled_follower())
    await asyncio.sleep(0.03)
    cancel_token.set()
    with pytest.raises(asyncio.CancelledError):
        await follower_task
    leader_task.cancel()
    await asyncio.gather(leader_task, return_exceptions=True)


# ----------------------------------------------------------------------
# 5. 错误分级、Retry-After、可中断退避与 structured_output 双计数测试
# ----------------------------------------------------------------------


def test_error_classification_and_retry_after_parsing() -> None:
    assert classify_llm_error(_FakeStatusError("unauth", 401)) == LLMErrorCategory.PERMANENT
    assert classify_llm_error(_FakeStatusError("bad req", 400)) == LLMErrorCategory.PERMANENT
    assert classify_llm_error(_FakeStatusError("rate limit", 429)) == LLMErrorCategory.RATE_LIMITED
    assert classify_llm_error(_FakeStatusError("server err", 503)) == LLMErrorCategory.TRANSIENT
    assert classify_llm_error(TimeoutError("read timed out")) == LLMErrorCategory.TRANSIENT
    assert classify_llm_error(ValueError("bad schema")) == LLMErrorCategory.VALIDATION
    assert classify_llm_error(RuntimeError("local bug")) == LLMErrorCategory.PERMANENT

    err_sec = _FakeStatusError("429", 429, headers={"Retry-After": "12"})
    assert extract_retry_after_seconds(err_sec) == 12.0
    err_ms = _FakeStatusError("429", 429, headers={"retry-after-ms": "2500"})
    assert extract_retry_after_seconds(err_ms) == 2.5
    err_cap = _FakeStatusError("429", 429, headers={"Retry-After": "999"})
    assert extract_retry_after_seconds(err_cap, max_delay=60.0) == 60.0

    assert compute_backoff_seconds(1, base_delay=1.0, jitter=False, retry_after=5.0) == 5.0


@pytest.mark.asyncio
async def test_structured_output_fails_fast_on_permanent_error() -> None:
    calls = 0

    class Agent:
        async def ainvoke(self, payload, config=None):
            nonlocal calls
            del payload, config
            calls += 1
            raise _FakeStatusError("Invalid API key", 401)

    with pytest.raises(StructuredOutputError):
        await ainvoke_structured_with_retries(
            Agent(),
            messages=[HumanMessage(content="hi")],
            response_model=_DemoOutput,
            operation="test_perm",
            max_retries=3,
            max_transient_retries=4,
            backoff_base_seconds=0.01,
        )
    assert calls == 1


@pytest.mark.asyncio
async def test_structured_output_separates_transient_and_validation_budgets() -> None:
    events: list[tuple[str, int]] = []
    sequence = [
        _FakeStatusError("429", 429, headers={"retry-after-ms": "10"}),
        _FakeStatusError("503", 503),
        {"structured_response": {"value": "invalid"}},
        {"structured_response": {"value": "valid"}},
    ]

    class Agent:
        async def ainvoke(self, payload, config=None):
            del config
            item = sequence.pop(0)
            events.append(("msg_count", len(payload["messages"])))
            if isinstance(item, Exception):
                raise item
            return item

    def validator(res: _DemoOutput) -> None:
        if res.value != "valid":
            raise ValueError("value must be 'valid'")

    tracker = LLMUsageTracker()
    controller = AdaptiveConcurrencyController(4)
    with llm_usage_scope(tracker), concurrency_controller_scope(controller):
        result = await ainvoke_structured_with_retries(
            Agent(),
            messages=[HumanMessage(content="hi")],
            response_model=_DemoOutput,
            operation="test_split_budget",
            max_retries=2,
            max_transient_retries=3,
            backoff_base_seconds=0.01,
            backoff_max_seconds=0.05,
            validator=validator,
        )

    assert result.value == "valid"
    # 前三次（2次瞬态 + 首次校验）都不应追加校验重试反馈；仅最后一次校验重试追加了 1 条反馈。
    assert [count for _, count in events] == [1, 1, 1, 2]
    snap = controller.snapshot()
    assert snap["rate_limited_total"] == 1
    assert snap["transient_error_total"] == 1


@pytest.mark.asyncio
async def test_structured_output_backoff_is_cancellable_via_cancel_token() -> None:
    cancel_token = asyncio.Event()
    entered = asyncio.Event()

    class Agent:
        async def ainvoke(self, payload, config=None):
            del payload, config
            entered.set()
            raise _FakeStatusError("429", 429, headers={"Retry-After": "30"})

    async def runner():
        with cancel_token_scope(cancel_token):
            return await ainvoke_structured_with_retries(
                Agent(),
                messages=[HumanMessage(content="hi")],
                response_model=_DemoOutput,
                operation="test_cancel_backoff",
                max_transient_retries=2,
                backoff_base_seconds=10.0,
                backoff_max_seconds=30.0,
            )

    task = asyncio.create_task(runner())
    await entered.wait()
    await asyncio.sleep(0.02)
    cancel_token.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=1.0)


# ----------------------------------------------------------------------
# 6. 自适应并发控制器测试
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_adaptive_concurrency_scales_down_on_rate_limit_and_recovers() -> None:
    now = [100.0]
    controller = AdaptiveConcurrencyController(
        max_concurrency=4,
        min_concurrency=1,
        window_seconds=30.0,
        cooldown_seconds=10.0,
        min_samples_for_tune=4,
        clock=lambda: now[0],
    )
    assert controller.current_limit == 4

    # 连续两次 429 立即降并发
    controller.record_outcome(0.5, rate_limited=True)
    assert controller.current_limit == 4
    controller.record_outcome(0.5, rate_limited=True)
    assert controller.current_limit == 3
    assert controller.snapshot()["scale_down_count"] == 1

    # 冷却期内不升并发
    now[0] += 5.0
    for _ in range(5):
        controller.record_outcome(1.0)
    assert controller.current_limit == 3

    # 过窗且超过冷却期后持续健康低延迟请求，平滑 +1 恢复
    now[0] += 35.0
    for _ in range(4):
        controller.record_outcome(1.0)
    assert controller.current_limit == 4
    assert controller.snapshot()["scale_up_count"] == 1


@pytest.mark.asyncio
async def test_adaptive_concurrency_enforces_reduced_limit_in_flight() -> None:
    controller = AdaptiveConcurrencyController(max_concurrency=3, min_concurrency=1)
    # 手动连续两次 429 将有效并发降至 2
    controller.record_outcome(0.2, rate_limited=True)
    controller.record_outcome(0.2, rate_limited=True)
    assert controller.current_limit == 2

    max_seen = 0
    active = 0

    async def work():
        nonlocal active, max_seen
        async with controller:
            active += 1
            max_seen = max(max_seen, active)
            await asyncio.sleep(0.02)
            active -= 1

    await asyncio.gather(*(work() for _ in range(5)))
    assert max_seen == 2
