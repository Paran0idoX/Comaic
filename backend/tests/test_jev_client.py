"""LangChain TypeSafe 协议的离线测试，传输层模拟响应，不调用真实模型。"""
import asyncio
import json
import logging

import httpx2
import pytest

from backend.decision_clients.jev import JevClient
from backend.decision_clients.models import ChoiceQuestion, NoulQuestion, ScoreQuestion, JevConfigInput
from backend.i18n.errors import AppError


QUESTIONS = {
    "choice": ChoiceQuestion(instructions="Choose", criteria={"pass": "ok", "blocked": "bad"}),
    "noul": NoulQuestion(instructions="True?"),
    "score": ScoreQuestion(instructions="Rate", criteria=["low", "high"]),
}


def valid_response():
    return {"model": "jev-1.13.0", "usage": {"input_tokens": 12, "output_tokens": 3}, "answers": {
        "choice": {"type": "choice", "choice": "pass", "probabilities": {"pass": 0.99, "blocked": 0.01}, "confidence": 0.99},
        "noul": {"type": "noul", "noul": 0.9},
        "score": {"type": "score", "score": 0.8, "probabilities": {"0": 0.2, "1": 0.8},
                  "legend": {"0": "low", "1": "high"}, "confidence": 0.8},
    }}


def client(handler):
    return JevClient(JevConfigInput(api_key="test-only", base_url="https://proxy.invalid/prefix"),
        transport_factory=lambda: httpx2.MockTransport(handler))


@pytest.mark.asyncio
async def test_three_protocols_and_proxy_path(caplog):
    calls = []
    def handler(request):
        calls.append(request)
        assert request.headers.get("authorization")
        body = json.loads(request.content)
        assert body["model"] == "jev-1.13.0"
        assert body["questions"]["score"]["criteria"] == ["low", "high"]
        return httpx2.Response(200, json=valid_response())
    with caplog.at_level(logging.DEBUG, logger="langchain_typesafe"):
        response = await client(handler).evaluate({"story": "private-story-marker"}, QUESTIONS)
    assert response.answers["noul"].noul == 0.9
    assert response.usage.input_tokens == 12
    assert str(calls[0].url).startswith("https://proxy.invalid/prefix/")
    assert "private-story-marker" not in caplog.text and "test-only" not in caplog.text


@pytest.mark.parametrize("mutation", [
    lambda body: body["answers"].pop("noul"),
    lambda body: body["answers"].update(extra=body["answers"]["noul"]),
    lambda body: body["answers"].update(choice={"type": "noul", "noul": 0.5}),
    lambda body: body["answers"]["choice"].update(choice="unknown"),
    lambda body: body["answers"]["choice"].update(choice="blocked"),
    lambda body: body["answers"]["choice"]["probabilities"].update(pass_=0.2),
    lambda body: body["answers"]["choice"]["probabilities"].update(blocked=-0.01),
    lambda body: body["answers"]["choice"]["probabilities"].update(blocked=0.5),
    lambda body: body["answers"]["choice"]["probabilities"].update(blocked="0.01"),
    lambda body: body["answers"]["noul"].update(noul=True),
    lambda body: body["answers"]["score"].update(score=3.0),
    lambda body: body["answers"]["score"]["legend"].update({"1": "wrong"}),
    lambda body: body["usage"].update(input_tokens=-1),
])
@pytest.mark.asyncio
async def test_invalid_responses_are_stable_errors(mutation):
    body = valid_response()
    mutation(body)
    with pytest.raises(AppError) as error:
        await client(lambda request: httpx2.Response(200, json=body)).evaluate({}, QUESTIONS)
    assert error.value.code == "jev.response_invalid"


@pytest.mark.parametrize("status,code,attempts", [
    (401, "jev.authentication_failed", 1), (403, "jev.authentication_failed", 1),
    (429, "jev.rate_limited", 2), (500, "jev.service_unavailable", 2),
    (422, "jev.request_invalid", 1), (400, "jev.request_invalid", 1),
])
@pytest.mark.asyncio
async def test_error_mapping_and_one_retry(status, code, attempts):
    calls = []
    def handler(request):
        calls.append(request)
        return httpx2.Response(status, headers={"retry-after": "0"}, json={"private": "private-story-marker"})
    with pytest.raises(AppError) as error:
        await client(handler).evaluate({}, QUESTIONS)
    assert error.value.code == code and len(calls) == attempts
    assert "private-story-marker" not in str(error.value)


@pytest.mark.asyncio
async def test_transport_timeout_retries_once():
    calls = []
    def handler(request):
        calls.append(request)
        raise httpx2.ReadTimeout("private-story-marker")
    with pytest.raises(AppError) as error:
        await client(handler).evaluate({}, QUESTIONS)
    assert error.value.code == "jev.timeout" and len(calls) == 2


@pytest.mark.asyncio
async def test_retry_after_cannot_exceed_total_budget(monkeypatch):
    monkeypatch.setattr("backend.decision_clients.jev.EVALUATION_TIMEOUT", 0.05)
    async def handler(request):
        return httpx2.Response(429, headers={"retry-after": "30"}, json={})
    with pytest.raises(AppError) as error:
        await asyncio.wait_for(client(handler).evaluate({}, QUESTIONS), timeout=0.5)
    assert error.value.code == "jev.rate_limited"


@pytest.mark.asyncio
async def test_total_deadline_cancels_slow_request(monkeypatch):
    monkeypatch.setattr("backend.decision_clients.jev.EVALUATION_TIMEOUT", 0.05)
    async def handler(request):
        await asyncio.Future()
    with pytest.raises(AppError) as error:
        await asyncio.wait_for(client(handler).evaluate({}, QUESTIONS), timeout=0.5)
    assert error.value.code == "jev.timeout"


@pytest.mark.asyncio
async def test_cancellation_propagates_and_closes_transport():
    entered, closed = asyncio.Event(), asyncio.Event()
    class Transport(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request):
            entered.set()
            await asyncio.Future()
        async def aclose(self):
            closed.set()
    decision = JevClient(JevConfigInput(api_key="test-only"),
        transport_factory=Transport)
    pending = asyncio.create_task(decision.evaluate({}, QUESTIONS))
    await entered.wait()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert closed.is_set()


@pytest.mark.asyncio
async def test_no_environment_key_fallback(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "environment-must-not-be-used")
    with pytest.raises(AppError) as error:
        await JevClient(JevConfigInput()).evaluate({}, QUESTIONS)
    assert error.value.code == "jev.key_missing"


@pytest.mark.asyncio
async def test_invalid_request_never_calls_provider():
    for state, questions in [(float("nan"), QUESTIONS), ({}, {}), ({}, {"x": {"type": "unknown"}})]:
        with pytest.raises(AppError) as error:
            await client(lambda request: pytest.fail("invalid request reached provider")).evaluate(state, questions)
        assert error.value.code == "jev.request_invalid"
