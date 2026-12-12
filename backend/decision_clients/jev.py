"""LangChain TypeSafe 的薄封装；保留严格协议、重试时限及安全错误边界。"""

import asyncio
import json
import math
import time
from collections.abc import Mapping
from email.utils import parsedate_to_datetime
from typing import Any

from langchain_core.runnables import RunnableConfig
from langsmith import traceable
from pydantic import TypeAdapter, ValidationError

from backend.decision_clients.models import (
    ChoiceAnswer, ChoiceQuestion, DecisionResponse, JevConfigInput,
    NoulAnswer, NoulQuestion, Question, ScoreAnswer, ScoreQuestion,
)
from backend.i18n.errors import AppError

EVALUATION_TIMEOUT = 10.0
QUESTION_ADAPTER = TypeAdapter(Question)


class JevClient:
    """封装异步决策协议，统一边界校验、总时限和可本地化的外部错误。"""

    def __init__(self, config: JevConfigInput, *, transport_factory=None):
        """只持有已冻结配置，客户端连接在每次评估结束或取消时关闭。"""
        self.config = config
        self._transport_factory = transport_factory

    @traceable(name="jev.evaluate", run_type="chain",
               process_inputs=lambda inputs: {key: inputs[key] for key in ("state", "questions") if key in inputs})
    async def evaluate(self, state: Any, questions: Mapping[str, Question], *,
                       config: RunnableConfig | None = None) -> DecisionResponse:
        """一次请求回答多个独立问题；包含重试的总时限固定为十秒。"""
        if not (self.config.api_key or "").strip():
            raise AppError("jev.key_missing", status_code=422)
        try:
            normalized = {
                key: QUESTION_ADAPTER.validate_python(question)
                for key, question in questions.items()
            }
            if not normalized or any(not isinstance(key, str) or not key.strip() for key in normalized):
                raise ValueError("empty question ids")
            json.dumps(state, ensure_ascii=False, allow_nan=False)
        except (ValueError, TypeError, AttributeError):
            raise AppError("jev.request_invalid", status_code=422) from None

        try:
            import httpx2
            from langchain_typesafe import Choice, Noul, Score, TypeSafeClassifier
            from langchain_typesafe.client import (
                TypeSafeAPIConnectionError, TypeSafeAPIError,
                TypeSafeAPIResponseValidationError, TypeSafeAPITimeoutError, TypeSafeError,
            )
        except ImportError:
            raise AppError("jev.sdk_unavailable", status_code=503) from None

        class SafeAsyncClient(httpx2.AsyncClient):
            """在 LangChain 记录异常前清除传输层可能回显的凭据和正文。"""

            async def send(self, *args, **kwargs):
                try:
                    return await super().send(*args, **kwargs)
                except httpx2.TimeoutException:
                    raise httpx2.TimeoutException("Jev request timed out") from None
                except httpx2.HTTPError:
                    raise httpx2.HTTPError("Jev connection failed") from None

        async def validate_response(raw):
            # 官方模型会转换字符串和布尔数值，先校验原始 JSON，避免初筛误通过。
            if raw.is_success:
                await raw.aread()
                try:
                    response = DecisionResponse.model_validate(raw.json())
                    self._validate_answers(response, normalized)
                except (ValidationError, ValueError, TypeError):
                    raise AppError("jev.response_invalid", status_code=502) from None

        try:
            question_types = {ChoiceQuestion: Choice, NoulQuestion: Noul, ScoreQuestion: Score}
            request = {"state": state, "questions": {
                key: question_types[type(question)](**question.model_dump(mode="json"))
                for key, question in normalized.items()
            }}
            async with asyncio.timeout(EVALUATION_TIMEOUT) as deadline:
                # 两种客户端都由本次请求管理，避免官方自动创建的同步连接未被关闭。
                with httpx2.Client(timeout=EVALUATION_TIMEOUT) as sync_client:
                    async with SafeAsyncClient(
                        timeout=EVALUATION_TIMEOUT,
                        transport=self._transport_factory() if self._transport_factory else None,
                        event_hooks={"response": [validate_response]},
                    ) as async_client:
                        classifier = TypeSafeClassifier(
                            api_key=self.config.api_key, base_url=self.config.base_url,
                            model=self.config.model, timeout=EVALUATION_TIMEOUT,
                            client=sync_client, async_client=async_client,
                        )
                        for attempt in range(2):
                            try:
                                raw = await classifier.ainvoke(
                                    request, config=config,
                                )
                                break
                            except (TypeSafeAPIConnectionError, TypeSafeAPIError) as exc:
                                retryable = (isinstance(exc, TypeSafeAPIConnectionError) or
                                             exc.status in {408, 429, *range(500, 600)})
                                delay = self._retry_delay(exc)
                                if (attempt or not retryable or
                                        asyncio.get_running_loop().time() + delay >= deadline.when()):
                                    raise
                                await asyncio.sleep(delay)
                # request_id 属于集成层追踪元数据，不改变现有业务响应协议。
                response = DecisionResponse.model_validate(raw.model_dump(mode="json", include={"model", "answers", "usage"}))
                self._validate_answers(response, normalized)
                return response
        except AppError:
            raise
        except asyncio.CancelledError:
            raise
        except (TimeoutError, TypeSafeAPITimeoutError):
            raise AppError("jev.timeout", status_code=504) from None
        except (ValidationError, ValueError, TypeSafeAPIResponseValidationError):
            raise AppError("jev.response_invalid", status_code=502) from None
        except TypeSafeAPIConnectionError:
            raise AppError("jev.connection_failed", status_code=503) from None
        except TypeSafeAPIError as exc:
            if exc.status in (401, 403):
                code, status = "jev.authentication_failed", 400
            elif exc.status in (429, 529):
                code, status = "jev.rate_limited", 503
            elif exc.status in (400, 422):
                code, status = "jev.request_invalid", 422
            else:
                code, status = "jev.service_unavailable", 503
            raise AppError(code, status_code=status) from None
        except TypeSafeError:
            raise AppError("jev.config_invalid", status_code=422) from None
        except Exception:
            # 外部异常只返回稳定业务错误，不能把正文或认证信息带进 API 日志。
            raise AppError("jev.service_unavailable", status_code=503) from None

    @staticmethod
    def _retry_delay(error) -> float:
        """尊重服务端重试间隔，无法解析时使用原 SDK 的半秒退避。"""
        headers = getattr(error, "headers", {})
        for name, multiplier in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
            value = headers.get(name)
            if value is None:
                continue
            try:
                delay = float(value) * multiplier
            except (ValueError, TypeError):
                if name != "retry-after":
                    continue
                try:
                    delay = parsedate_to_datetime(value).timestamp() - time.time()
                except (ValueError, TypeError, OverflowError):
                    continue
            if math.isfinite(delay):
                return max(0.0, delay)
        return 0.5

    @staticmethod
    def _validate_answers(response: DecisionResponse, questions: Mapping[str, Question]) -> None:
        """类型正确不代表请求匹配；额外检查题号、选项和概率分布。"""
        if set(response.answers) != set(questions):
            raise ValueError("answer ids must match question ids")
        for key, question in questions.items():
            answer = response.answers[key]
            if isinstance(question, NoulQuestion):
                if not isinstance(answer, NoulAnswer):
                    raise ValueError("wrong answer type")
                continue
            expected = set(question.criteria) if isinstance(question, ChoiceQuestion) else {
                str(index) for index in range(len(question.criteria))
            }
            if isinstance(question, ChoiceQuestion):
                if not isinstance(answer, ChoiceAnswer) or answer.choice not in expected:
                    raise ValueError("invalid choice")
            elif isinstance(question, ScoreQuestion):
                if not isinstance(answer, ScoreAnswer) or answer.legend != {
                    str(index): label for index, label in enumerate(question.criteria)
                } or not 0 <= answer.score <= len(question.criteria) - 1:
                    raise ValueError("invalid score")
            if set(answer.probabilities) != expected or any(
                not math.isfinite(value) or not 0 <= value <= 1
                for value in answer.probabilities.values()
            ) or not math.isclose(sum(answer.probabilities.values()), 1.0, abs_tol=1e-3):
                raise ValueError("invalid probability distribution")
            if isinstance(answer, ChoiceAnswer) and answer.probabilities[answer.choice] < max(answer.probabilities.values()):
                raise ValueError("choice is not the most likely answer")
