import asyncio
import hashlib
import json
import logging
import time
from dataclasses import replace
from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.messages import HumanMessage
from langsmith import traceable, tracing_context

from backend.agents.agent_factory import create_structured_agent
from backend.agents.script_agent_models import ScriptSupervisorResponse, ScriptSupervisorAssessmentResponse
from backend.agents.script_review_context import build_rule_state, build_review_facts, validate_evidence, ReviewContextUnavailable
from backend.decision_clients.factory import get_jev_config_snapshot
from backend.decision_clients.jev import JevClient
from backend.decision_clients.models import ChoiceQuestion, ChoiceAnswer, JevConfigInput
from backend.i18n.errors import AppError, translate
from backend.models.enums import (
    ResolvedOutputLanguage,
    ScriptReviewDecision,
    ScriptReviewSource,
    ScriptReviewStageStatus,
)
from backend.models.script_review_rules import ScriptReviewRuleSnapshot
from backend.utils.output_language import (
    build_output_language_protocol,
    coerce_resolved_output_language,
)
from backend.utils.script_review_rule_loader import get_script_review_rule_snapshot, render_script_review_rules
from backend.agents.structured_output import ainvoke_structured_with_retries, StructuredOutputError
from backend.llm_clients.prompt_cache import PrefixCacheWarmupGate
from backend.llm_clients.resilience import current_cancel_token
from backend.llm_clients.usage import LLMUsageTracker, active_usage_tracker, llm_usage_scope
from backend.utils.prompt_loader import PromptLoader


logger = logging.getLogger(__name__)
JEV_REVIEW_CONCURRENCY = 50
LLM_REVIEW_CONCURRENCY = 150


def _trace_review_inputs(inputs: dict) -> dict:
    """追踪只保存业务输入，不序列化 Agent 配置和落库回调。"""
    fields = {"outline", "current_section", "section_scenes", "section_characters",
              "outline_characters", "pages", "page", "context"}
    return {key: value for key, value in inputs.items() if key in fields}


class ScriptSupervisorAgent:
    """分页脚本监督 Agent：只审查当前分段页面并输出逐页修改意见。"""

    def __init__(
        self,
        *,
        llm: Any | None = None,
        llm_config: Any | None = None,
        prompt_name: str = "script_supervisor_prompt.md",
        max_structured_retries: int = 3,
        jev_config: JevConfigInput | None = None,
        decision_client: Any | None = None,
        rules_snapshot: ScriptReviewRuleSnapshot | None = None,
        include_rule_results: bool = False,
        read_only: bool = False,
        decision_slots: asyncio.Semaphore | None = None,
        llm_slots: asyncio.Semaphore | None = None,
        output_language: ResolvedOutputLanguage | str = ResolvedOutputLanguage.CHINESE,
        prefix_cache_warmup: bool = False,
    ):
        """初始化监督 Agent；输出由 response_format 约束为 passed/reviews。"""

        del read_only
        self.output_language = coerce_resolved_output_language(output_language)
        self.prefix_cache_warmup = bool(prefix_cache_warmup)
        self.llm = llm
        if llm is not None and getattr(llm, "global_system_prompt", None):
            # 外部注入的原生模型同样复制隔离，不能修改 Writer 正在共享的实例。
            self.llm = llm.model_copy(update={"global_system_prompt": ""})
        self.rules_snapshot = rules_snapshot if rules_snapshot is not None else get_script_review_rule_snapshot()
        self.include_rule_results = include_rule_results
        self.diagnostics = {}
        self._response_model = ScriptSupervisorAssessmentResponse
        self._llm_config = None
        if llm is None and self.rules_snapshot.enabled and llm_config is not None:
            self._llm_config = replace(llm_config, global_system_prompt="")
        self.jev_config = jev_config if jev_config is not None else get_jev_config_snapshot()
        self._decision_client = decision_client
        # 并发分段由 Service 传入同一个控制器；单页和只读试审自行创建。
        self._decision_slots = decision_slots if decision_slots is not None else asyncio.Semaphore(JEV_REVIEW_CONCURRENCY)
        self._llm_slots = llm_slots if llm_slots is not None else asyncio.Semaphore(LLM_REVIEW_CONCURRENCY)
        self._llm_init_lock = asyncio.Lock()
        self.max_structured_retries = max_structured_retries
        self.prompt = "\n\n".join([
            PromptLoader.load_system(prompt_name),
            render_script_review_rules(self.rules_snapshot),
            PromptLoader.load("script_visual_context_protocol.md"),
            PromptLoader.load("script_review_assessment_protocol.md"),
            build_output_language_protocol(self.output_language, scope="script_supervisor"),
        ])
        self._decision_protocol = PromptLoader.load("jev_script_review_protocol.md")
        self._decision_templates = json.loads(PromptLoader.load("jev_script_review_questions.json"))
        self._question_template = PromptLoader.load("script_review_rule_question.md")
        self._input_template = PromptLoader.load("script_review_fact_input.md")
        self._agent = None
        logger.info("Initializing ScriptSupervisorAgent prompt=%s jev_enabled=%s", prompt_name,
                    self.jev_config.script_supervisor_enabled)

    @traceable(name="script_supervisor.review_section", tags=["script_review"],
               process_inputs=_trace_review_inputs)
    async def review_section_pages(
        self,
        *,
        outline: str,
        current_section: dict,
        section_scenes: list[dict],
        section_characters: list[dict],
        outline_characters: list[dict],
        pages: list[dict],
        on_page_review: Callable[[dict], Awaitable[None]] | None = None,
    ) -> dict:
        """逐页审查。作者指定复审时只有目标页能产生结论。"""

        logger.info(
            "ScriptSupervisorAgent review started section_no=%s page_count=%s",
            current_section.get("section_no"),
            len(pages),
        )
        page_nos = [int(page.get("page_no", 0)) for page in pages]
        if not page_nos or min(page_nos) <= 0 or len(page_nos) != len(set(page_nos)):
            raise ValueError("Supervisor input pages must have unique positive page_no.")
        reason = "jev.disabled" if not self.jev_config.script_supervisor_enabled else "jev.key_missing"
        self.diagnostics = {number: {
            "jev": {"status": ScriptReviewStageStatus.SKIPPED.value, "reason_code": reason,
                    "rule_results": [self._skipped_rule(rule, reason) for rule in self.rules_snapshot.enabled]},
            "llm": {"status": ScriptReviewStageStatus.SKIPPED.value, "reason_code": "script.trial.not_needed"},
        } for number in page_nos}
        if not self.rules_snapshot.enabled:
            # 结构校验仍由 Service 执行；这里不得以空集合 all() 冒充 Jev 通过。
            for diagnostic in self.diagnostics.values():
                for stage in diagnostic.values():
                    stage["reason_code"] = "script.review.semantic_disabled"
            reviews = [{
                "page_no": number, "passed": True, "summary": translate("script.review.semantic_disabled", self.output_language.value),
                "revision_suggestions": [], "violated_rule_ids": [],
                "review_source": ScriptReviewSource.STRUCTURAL.value,
                "summary_code": "script.review.semantic_disabled",
                **({"rule_results": []} if self.include_rule_results else {}),
            } for number in page_nos]
            if on_page_review is not None:
                for review in reviews:
                    await on_page_review(review)
            return {"reviews": reviews}
        context = dict(outline=outline, current_section=current_section,
                       section_scenes=section_scenes, section_characters=section_characters,
                       outline_characters=outline_characters)
        # 多页并发走 LLM 复审且启用预热时，首请求先预热本分段共享前缀缓存再放行其余页。
        section_warmup_gate = (
            PrefixCacheWarmupGate()
            if (self.prefix_cache_warmup and len(pages) > 1)
            else None
        )
        # 一页完成初筛就可以回退，不等待整段 Jev；异常/取消必须收尾所有兄弟请求。
        tasks = [asyncio.create_task(self._review_page(page=page, context=context,
                  on_page_review=on_page_review, warmup_gate=section_warmup_gate)) for page in pages]
        try:
            reviews = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self._validate_response(ScriptSupervisorResponse.model_validate({"reviews": reviews}),
                                expected_page_nos=set(page_nos))
        return {"reviews": reviews}

    def review_input_fingerprint(self, *, page: dict, **context) -> str:
        """本次运行内按实际业务输入复用通过结论，不纳入其它页和运行元数据。"""
        value = {
            "facts": build_review_facts(pages=[page], readonly_pages=[], **context),
            "prompt": self.prompt,
            "input_template": self._input_template,
            "decision_protocol": self._decision_protocol,
            "decision_templates": self._decision_templates,
            "question_template": self._question_template,
            "rules": [rule.model_dump(mode="json") for rule in self.rules_snapshot.enabled],
        }
        return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()

    @traceable(name="script_supervisor.review_page", process_inputs=_trace_review_inputs)
    async def _review_page(self, *, page: dict, context: dict,
                           on_page_review: Callable[[dict], Awaitable[None]] | None,
                           warmup_gate: PrefixCacheWarmupGate | None = None) -> dict:
        """逐页独立路由；所有分段共用请求名额，只返回当前目标页的结论。"""
        page_no = int(page["page_no"])
        passed = (await self._precheck_page(page=page, **context)
                  if self.jev_config.script_supervisor_enabled and self.jev_config.api_key else False)
        if passed:
            review = {
                "page_no": page_no, "passed": True,
                "summary": translate("script.review.jev_passed", self.output_language.value),
                "revision_suggestions": [], "review_source": ScriptReviewSource.JEV.value,
                "summary_code": "script.review.jev_passed",
            }
        else:
            logger.info("Supervisor fallback section_no=%s pages=%s reason=%s",
                        context["current_section"].get("section_no"), [page_no],
                        "jev_not_cleared" if self.jev_config.script_supervisor_enabled else "jev_disabled")
            queued = time.monotonic()
            started = None
            page_usage_tracker = LLMUsageTracker(parent=active_usage_tracker())
            try:
                async def _invoke_llm_review():
                    nonlocal started
                    async with self._llm_slots:
                        started = time.monotonic()
                        with llm_usage_scope(page_usage_tracker):
                            llm_reviews = (await self._review_with_llm(
                                pages=[page],
                                readonly_pages=context["current_section"].get("adjacent", {}).get(page_no, []),
                                **context,
                            ))["reviews"]
                        self._validate_response(ScriptSupervisorResponse.model_validate({"reviews": llm_reviews}),
                                                expected_page_nos={page_no})
                        return llm_reviews

                if warmup_gate is not None:
                    async with warmup_gate.enter(current_cancel_token()):
                        llm_reviews = await _invoke_llm_review()
                else:
                    llm_reviews = await _invoke_llm_review()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # 调用失败不能在诊断中冒充“未调用”；外部错误仍只保留稳定标识。
                self.diagnostics[page_no]["llm"] = {
                    "status": ScriptReviewStageStatus.FAILED.value,
                    "reason_code": exc.code if isinstance(exc, AppError) else "script.review.response_invalid",
                    "elapsed_ms": round((time.monotonic() - (started or queued)) * 1000),
                    "rule_results": [],
                }
                raise
            review = llm_reviews[0]
            review["review_source"] = ScriptReviewSource.LLM.value
            uncertain = any(check.get("decision") == ScriptReviewDecision.UNCERTAIN.value
                            for check in review.get("rule_results", []))
            review["summary_code"] = ("script.review.llm_uncertain" if review["passed"] and uncertain else
                                      "script.review.llm_passed" if review["passed"] else "script.review.llm_blocked")
            page_summary = page_usage_tracker.to_summary()
            self.diagnostics[page_no]["llm"] = {
                "status": ScriptReviewStageStatus.COMPLETED.value,
                "queue_ms": round((started - queued) * 1000),
                "elapsed_ms": round((time.monotonic() - started) * 1000),
                **({"usage": {
                    "input_tokens": page_summary["input_tokens"],
                    "output_tokens": page_summary["output_tokens"],
                    "cached_input_tokens": page_summary["cached_input_tokens"],
                    "cache_hit_rate": page_summary["cache_hit_rate"],
                }} if page_summary["calls"] > 0 else {}),
                "rule_results": review.get("rule_results", []),
            }
        if on_page_review is not None:
            await on_page_review(review)
        return review

    async def _precheck_page(self, *, page: dict, outline: str, current_section: dict,
                             section_scenes: list[dict], section_characters: list[dict],
                             outline_characters: list[dict]) -> bool:
        """收集全部独立规则诊断；页面耗时取墙钟，用量只累加实际响应。"""
        started = time.monotonic()
        tasks = [asyncio.create_task(self._precheck_rule(
            rule=rule, page=page, outline=outline, current_section=current_section,
            section_scenes=section_scenes, section_characters=section_characters,
            outline_characters=outline_characters,
        )) for rule in self.rules_snapshot.enabled]
        try:
            checks = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        passed = bool(checks) and all(check.get("passed") is True for check in checks)
        completed = [check for check in checks if check["status"] == ScriptReviewStageStatus.COMPLETED.value]
        models = {check["model"] for check in completed}
        status = (ScriptReviewStageStatus.FAILED if any(check["status"] == ScriptReviewStageStatus.FAILED.value for check in checks)
                  else ScriptReviewStageStatus.COMPLETED if completed else ScriptReviewStageStatus.SKIPPED)
        self.diagnostics[page["page_no"]]["jev"] = {
            "status": status.value, "model": next(iter(models)) if len(models) == 1 else None,
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            "usage": {key: sum(check["usage"][key] for check in completed)
                      for key in ("input_tokens", "output_tokens")} if completed else None,
            "reason_code": None if passed else next((check["reason_code"] for check in checks if check.get("reason_code")), "jev.not_cleared"),
            "rule_results": checks,
        }
        return passed

    @staticmethod
    def _skipped_rule(rule, reason):
        return {"rule_id": rule.id, "context_sources": [source.value for source in rule.jev_context_sources],
                "status": ScriptReviewStageStatus.SKIPPED.value, "reason_code": reason}

    def _build_rule_question(self, rule):
        """标准和示例原样放入结构化选项，模板只提供通用协议。"""
        values = rule.model_dump()
        def render(value):
            if isinstance(value, dict):
                return {key: render(item) for key, item in value.items()}
            if isinstance(value, list):
                return [render(item) for item in value]
            return value.format(**values) if isinstance(value, str) else value
        return ChoiceQuestion(instructions=self._decision_protocol + "\n\n" + self._question_template.format(**values),
                              criteria=render(self._decision_templates["criteria"]))

    async def _precheck_rule(self, *, rule, page, **context):
        """共享信号量覆盖所有 worker；排队不消耗十秒调用时限。"""
        check = self._skipped_rule(rule, None)
        try:
            state = build_rule_state(sources=rule.jev_context_sources, page=page, **context)
            questions = {rule.id: self._build_rule_question(rule)}
            # 这是 UTF-8 字节保护，不冒充 tokenizer，也不通过截断放宽判断。
            check["request_bytes"] = len(json.dumps({"state": state, "questions": {
                key: question.model_dump(mode="json") for key, question in questions.items()
            }}, ensure_ascii=False, allow_nan=False).encode("utf-8"))
            if check["request_bytes"] > 32000:
                check["reason_code"] = "jev.context_too_large"
                logger.info("Jev rule skipped page_no=%s rule_id=%s request_bytes=%s code=%s",
                            page["page_no"], rule.id, check["request_bytes"], check["reason_code"])
                return check
        except ReviewContextUnavailable as exc:
            check.update(reason_code="jev.context_incomplete", missing_context_sources=[source.value for source in exc.sources])
            logger.info("Jev rule skipped page_no=%s rule_id=%s missing=%s code=%s",
                        page["page_no"], rule.id, check["missing_context_sources"], check["reason_code"])
            return check
        except (ValueError, TypeError, KeyError):
            check.update(status=ScriptReviewStageStatus.FAILED.value, reason_code="jev.request_invalid")
            logger.info("Jev rule skipped page_no=%s rule_id=%s code=%s", page["page_no"], rule.id, check["reason_code"])
            return check
        queued = time.monotonic()
        async with self._decision_slots:
            started = time.monotonic()
            check["queue_ms"] = round((started - queued) * 1000)
            try:
                client = self._decision_client or JevClient(self.jev_config)
                with tracing_context(metadata={"page_no": page["page_no"], "rule_id": rule.id,
                                               "section_no": context["current_section"].get("section_no")}):
                    result = await client.evaluate(state, questions)
                JevClient._validate_answers(result, questions)
                answer = result.answers[rule.id]
                passed = (isinstance(answer, ChoiceAnswer) and answer.choice == ScriptReviewDecision.PASS.value
                          and answer.probabilities[ScriptReviewDecision.PASS.value] >= self.jev_config.pass_threshold)
                check.update(status=ScriptReviewStageStatus.COMPLETED.value, model=result.model,
                             usage=result.usage.model_dump(), choice=answer.choice, decision=answer.choice,
                             probabilities=answer.probabilities,
                             passed=passed, reason_code=None if passed else "jev.not_cleared")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                check.update(status=ScriptReviewStageStatus.FAILED.value,
                             reason_code=exc.code if isinstance(exc, AppError) else "jev.response_invalid")
            check["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        logger.info("Jev rule page_no=%s rule_id=%s model=%s queue_ms=%s elapsed_ms=%s usage=%s probabilities=%s fallback=%s",
                    page["page_no"], rule.id, check.get("model"), check["queue_ms"], check["elapsed_ms"],
                    check.get("usage"), check.get("probabilities"), check["reason_code"])
        return check

    async def _review_with_llm(self, *, pages: list[dict], readonly_pages: list[dict], **context) -> dict:
        """审查单一目标页，保留完整规划和视觉设定；并发时只初始化一次模型。"""
        async with self._llm_init_lock:
            if self._agent is None:
                if self.llm is None:
                    from backend.llm_clients.factory import create_chat_model
                    if self._llm_config is None:
                        raise ValueError("ScriptSupervisorAgent requires either llm or llm_config for LLM fallback.")
                    self.llm = create_chat_model(self._llm_config)
                self._agent = create_structured_agent(
                    model=self.llm, system_prompt=self.prompt, response_model=self._response_model,
                    name="script_supervisor_agent",
                )
        facts = build_review_facts(pages=pages, readonly_pages=readonly_pages, **context)
        content = self._build_review_input(facts=facts)
        try:
            response = await ainvoke_structured_with_retries(
                self._agent,
                messages=[HumanMessage(content=content)],
                response_model=self._response_model,
                operation=f"script_supervisor_section_{context['current_section'].get('section_no')}_page_{pages[0]['page_no']}",
                max_retries=self.max_structured_retries,
                safe_errors=True,
                validator=lambda response: self._validate_rule_response(
                    response, expected_page_nos={int(page["page_no"]) for page in pages}, facts=facts,
                ),
            )
        except StructuredOutputError:
            raise AppError("script.review.response_invalid", status_code=502) from None
        payload = {"reviews": [self._derive_review(review) for review in response.reviews]}
        failed_count = sum(
            1
            for review in payload.get("reviews", [])
            if isinstance(review, dict) and not review.get("passed")
        )
        logger.info(
            "ScriptSupervisorAgent review completed section_no=%s review_count=%s failed_count=%s",
            context["current_section"].get("section_no"),
            len(payload.get("reviews", [])),
            failed_count,
        )
        return payload

    def _validate_rule_response(self, response, *, expected_page_nos, facts):
        """完整性和原文证据是协议校验；错误标识不得携带输入正文。"""
        numbers = [review.page_no for review in response.reviews]
        if len(numbers) != len(set(numbers)) or set(numbers) != expected_page_nos:
            raise ValueError("script.review.page_coverage_invalid")
        enabled = {rule.id for rule in self.rules_snapshot.enabled}
        for review in response.reviews:
            checks = review.rule_results
            if len(checks) != len(enabled) or {item.rule_id for item in checks} != enabled:
                raise ValueError("script.review.rule_coverage_invalid")
            for check in checks:
                if not check.reason.strip() or any(not value.strip() for value in check.revision_suggestions):
                    raise ValueError("script.review.explanation_invalid")
                for evidence in check.evidence:
                    validate_evidence(facts, evidence)
                if check.decision == ScriptReviewDecision.BLOCKED:
                    if (not check.evidence or not check.revision_suggestions or not any(
                            evidence.source_path.startswith(f"/pages/{review.page_no}/") for evidence in check.evidence)):
                        raise ValueError("script.review.blocked_evidence_missing")
                elif check.revision_suggestions:
                    raise ValueError("script.review.nonblocked_revision_invalid")

    def _derive_review(self, review):
        """只由明确阻断生成 Writer 意见；依据不足保留逐项诊断。"""
        by_id = {check.rule_id: check for check in review.rule_results}
        checks = [by_id[rule.id] for rule in self.rules_snapshot.enabled]
        blocked = [check for check in checks if check.decision == ScriptReviewDecision.BLOCKED]
        uncertain = any(check.decision == ScriptReviewDecision.UNCERTAIN for check in checks)
        code = ("script.review.llm_blocked" if blocked else
                "script.review.llm_uncertain" if uncertain else "script.review.llm_passed")
        separator = "；" if self.output_language == ResolvedOutputLanguage.CHINESE else "; "
        return {"page_no": review.page_no, "passed": not blocked,
                "summary": separator.join(check.reason for check in blocked) if blocked else translate(code, self.output_language.value),
                "violated_rule_ids": [check.rule_id for check in blocked],
                "revision_suggestions": list(dict.fromkeys(value for check in blocked for value in check.revision_suggestions)),
                "rule_results": [check.model_dump(mode="json") for check in checks]}

    @staticmethod
    def _validate_response(
        response: ScriptSupervisorResponse,
        *,
        expected_page_nos: set[int],
    ) -> None:
        """监督输出必须包含逐页审查结果，便于 Service 精确修订。"""

        if not response.reviews:
            raise ValueError("ScriptSupervisorAgent structured_response contains no reviews.")
        review_page_nos = [review.page_no for review in response.reviews]
        if len(review_page_nos) != len(set(review_page_nos)):
            raise ValueError("ScriptSupervisorAgent reviews contain duplicate page_no.")
        if expected_page_nos and set(review_page_nos) != expected_page_nos:
            raise ValueError(
                "ScriptSupervisorAgent reviews must cover every input page exactly; "
                f"expected={sorted(expected_page_nos)}, got={sorted(review_page_nos)}."
            )
        failed_reviews = [review for review in response.reviews if not review.passed]
        for review in failed_reviews:
            if not review.revision_suggestions:
                raise ValueError(
                    f"ScriptSupervisorAgent failed page {review.page_no} missing revision_suggestions."
                )

    def _build_review_input(self, *, facts) -> str:
        """提供固定路径的完整事实，生产与试审均不追加另一套判定任务。"""
        return self._input_template.format(
            review_page_nos="、".join(f"第 {number} 页" for number in facts["pages"]),
            readonly_page_nos="、".join(f"第 {number} 页" for number in facts["readonly_pages"]) or "无",
            facts=json.dumps(facts, ensure_ascii=False, allow_nan=False, indent=2),
        )
