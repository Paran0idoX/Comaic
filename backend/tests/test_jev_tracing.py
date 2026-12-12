"""以本地 LangSmith RunTree 和模拟传输验证追踪，不上传业务数据。"""

import json

import httpx2
import pytest
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.runnables import RunnableLambda
from langsmith import tracing_context
from langsmith.run_trees import RunTree

from backend.agents.script_supervisor_agent import ScriptSupervisorAgent
from backend.decision_clients.models import JevConfigInput
from backend.i18n.errors import AppError
from backend.tests.test_jev_client import QUESTIONS, client, valid_response
from backend.tests.test_jev_supervisor import ENABLED, pages_context
from backend.tests.script_review_mock import assessment_page
from backend.utils.prompt_loader import PromptLoader
from backend.utils.script_review_rule_loader import default_script_review_rules


@pytest.fixture(autouse=True)
def isolated_tracing(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    monkeypatch.setenv("LANGSMITH_API_KEY", "tracing-test-only")
    # LangChain 的 tracer 也会调用 post/patch；测试在传输边界明确禁止上传。
    monkeypatch.setattr(RunTree, "post", lambda self, **kwargs: None)
    monkeypatch.setattr(RunTree, "patch", lambda self, **kwargs: None)
    monkeypatch.setattr(PromptLoader, "load_system", lambda name: PromptLoader.load(name))


@pytest.mark.asyncio
async def test_langchain_callbacks_receive_complete_request_and_config(monkeypatch):
    starts, ends, uploads = [], [], []
    monkeypatch.setattr(RunTree, "post", lambda self, **kwargs: uploads.append(self))
    monkeypatch.setattr(RunTree, "patch", lambda self, **kwargs: uploads.append(self))

    class Recorder(AsyncCallbackHandler):
        async def on_chain_start(self, serialized, inputs, **kwargs):
            starts.append((inputs, kwargs))

        async def on_chain_end(self, outputs, **kwargs):
            ends.append(outputs)

    config = {"callbacks": [Recorder()], "run_name": "synthetic_jev_rule",
              "tags": ["synthetic"], "metadata": {"page_no": 1, "rule_id": "choice"}}
    result = await client(lambda request: httpx2.Response(200, json=valid_response())).evaluate(
        {"page_no": 1}, QUESTIONS, config=config,
    )
    assert len(starts) == len(ends) == 1
    inputs, run = starts[0]
    assert inputs["state"] == {"page_no": 1} and set(inputs["questions"]) == set(QUESTIONS)
    assert run["name"] == "synthetic_jev_rule" and run["run_type"] == "llm"
    assert "synthetic" in run["tags"] and run["metadata"]["rule_id"] == "choice"
    assert run["metadata"]["ls_provider"] == "typesafe"
    assert run["metadata"]["ls_model_name"] == result.model
    assert ends[0].usage.input_tokens == 12
    assert "test-only" not in repr(starts) + repr(ends)
    assert config["metadata"] == {"page_no": 1, "rule_id": "choice"}
    assert uploads == []


def descendants(run):
    for child in run.child_runs:
        yield child
        yield from descendants(child)


@pytest.mark.asyncio
async def test_parallel_rules_keep_parentage_usage_and_exclude_credentials():
    roots = []

    def handler(request):
        questions = json.loads(request.content)["questions"]
        return httpx2.Response(200, json={
            "model": "jev-1.13.0", "usage": {"input_tokens": 12, "output_tokens": 3},
            "answers": {key: {"type": "choice", "choice": "pass", "confidence": 0.99,
                              "probabilities": {"pass": 0.99, "blocked": 0.01, "uncertain": 0.0}}
                        for key in questions},
        })

    agent = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED,
                                  decision_client=client(handler), rules_snapshot=default_script_review_rules())
    # local 建立完整父子 RunTree，LangChain 和 LangSmith 均不上传。
    with tracing_context(enabled="local"):
        result = await agent.review_section_pages(**pages_context(), langsmith_extra={"on_end": roots.append})
    assert all(review["review_source"] == "jev" for review in result["reviews"])
    root = roots[0]
    runs = list(descendants(root))
    pages = [run for run in runs if run.name == "script_supervisor.review_page"]
    calls = [run for run in runs if run.run_type == "llm"]
    assert len(pages) == 2 and len(calls) == 16
    for call in calls:
        metadata = call.extra["metadata"]
        assert metadata["page_no"] in {1, 2} and metadata["rule_id"] in call.inputs["questions"]
        assert metadata["usage_metadata"] == {"input_tokens": 12, "output_tokens": 3, "total_tokens": 15}
        assert call.parent_run_id in {run.id for run in runs if run.name == "jev.evaluate"}
    for run in [root, *runs]:
        assert "test-only" not in repr(run.inputs) + repr(run.outputs) + repr(run.extra)
        assert "self" not in run.inputs and "on_page_review" not in run.inputs


@pytest.mark.asyncio
async def test_llm_fallback_is_in_same_page_trace():
    roots = []
    agent = ScriptSupervisorAgent(llm=object(), jev_config=JevConfigInput(),
                                  rules_snapshot=default_script_review_rules())

    async def llm(payload):
        return {"structured_response": {"reviews": [assessment_page({"page_no": 1}, agent.rules_snapshot)]}}

    agent._agent = RunnableLambda(llm).with_config(run_name="synthetic_llm_review")
    with tracing_context(enabled="local"):
        result = await agent.review_section_pages(**pages_context(1), langsmith_extra={"on_end": roots.append})
    assert result["reviews"][0]["review_source"] == "llm"
    runs = list(descendants(roots[0]))
    page = next(run for run in runs if run.name == "script_supervisor.review_page")
    fallback = next(run for run in runs if run.name == "synthetic_llm_review")
    assert fallback.parent_run_id == page.id


@pytest.mark.asyncio
async def test_retry_attempts_share_parent_and_keep_safe_error_text():
    roots, attempts = [], []

    def handler(request):
        attempts.append(request)
        if len(attempts) == 1:
            return httpx2.Response(429, headers={"retry-after": "0"}, json={"private": "test-only"})
        return httpx2.Response(200, json=valid_response())

    with tracing_context(enabled="local"):
        response = await client(handler).evaluate({}, QUESTIONS, langsmith_extra={"on_end": roots.append})
    root = roots[0]
    calls = [run for run in descendants(root) if run.run_type == "llm"]
    assert len(calls) == len(attempts) == 2 and response.usage.input_tokens == 12
    assert all(run.parent_run_id == root.id for run in calls)
    assert calls[0].error and calls[1].error is None
    assert "test-only" not in calls[0].error


@pytest.mark.asyncio
async def test_transport_errors_are_sanitized_before_classifier_tracing():
    roots = []

    def handler(request):
        raise httpx2.ReadTimeout("test-only private-story-marker")

    with tracing_context(enabled="local"):
        with pytest.raises(AppError) as error:
            await client(handler).evaluate({}, QUESTIONS, langsmith_extra={"on_end": roots.append})
    assert error.value.code == "jev.timeout"
    runs = [roots[0], *descendants(roots[0])]
    assert len([run for run in runs if run.run_type == "llm"]) == 2
    assert all("test-only" not in (run.error or "") and "private-story-marker" not in (run.error or "")
               for run in runs)
