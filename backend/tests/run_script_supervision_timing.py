"""显式运行合成页面的监督耗时对照；不写业务数据库，不进入自动化测试。"""
import argparse
import asyncio
import hashlib
import json
import logging
import time
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from langchain_core.callbacks import AsyncCallbackHandler

from backend.agents.agent_factory import create_structured_agent
from backend.agents.script_supervisor_agent import ScriptSupervisorAgent, JEV_REVIEW_CONCURRENCY
from backend.decision_clients.factory import get_jev_config_snapshot
from backend.decision_clients.jev import JevClient
from backend.db.session import session_scope
from backend.llm_clients.factory import create_chat_model, get_active_chat_config_snapshot
from backend.repositories.comic_repository import ComicRepository
from backend.models.enums import ScriptReviewSource
from backend.tests.jev_rule_cases import samples
from backend.tests.run_jev_context_comparison import percentile
from backend.utils.script_review_rule_loader import default_script_review_rules


class UsageRecorder(AsyncCallbackHandler):
    """只记录调用次数和用量，不保存消息、Key 或模型原始输出。"""

    def __init__(self):
        self.calls = 0
        self.usage = {"input_tokens": 0, "output_tokens": 0}
        self.models = set()

    async def on_chat_model_start(self, serialized, messages, **kwargs):
        self.calls += 1

    async def on_llm_end(self, response, **kwargs):
        for generation in response.generations:
            message = generation[0].message if generation else None
            usage = getattr(message, "usage_metadata", None) or {}
            metadata = getattr(message, "response_metadata", None) or {}
            self.usage["input_tokens"] += usage.get("input_tokens", 0)
            self.usage["output_tokens"] += usage.get("output_tokens", 0)
            if metadata.get("model_name"):
                self.models.add(metadata["model_name"])


class RecordingAgent:
    """给原有结构化 Agent 加统计回调，输入和监督输出协议保持原样。"""

    def __init__(self, agent, recorder):
        self.agent, self.recorder = agent, recorder

    async def ainvoke(self, value, config=None):
        config = dict(config or {})
        config["callbacks"] = [self.recorder]
        return await self.agent.ainvoke(value, config=config)


class TimingSupervisor(ScriptSupervisorAgent):
    """在真正需要 LLM 时才初始化和记录模型，保持 Jev 自动通过路径。"""

    def __init__(self, *, recorder, **kwargs):
        self.recorder = recorder
        super().__init__(**kwargs)

    async def _review_with_llm(self, **kwargs):
        if self._agent is None:
            self._agent = RecordingAgent(create_structured_agent(
                model=self.llm, system_prompt=self.prompt, response_model=self._response_model,
                name="script_supervisor_agent",
            ), self.recorder)
        return await super()._review_with_llm(**kwargs)


async def measure(context, *, model, config, client, snapshot, timeout, include_rule_results=False,
                  capture_review_text=False):
    """计时覆盖正常 Supervisor 调用和内部重试，不运行 Writer 或页面落库。"""
    recorder = UsageRecorder()
    supervisor = TimingSupervisor(llm=model, jev_config=config, decision_client=client,
                                  rules_snapshot=snapshot, recorder=recorder, read_only=True,
                                  include_rule_results=include_rule_results)
    started = time.monotonic()
    try:
        async with asyncio.timeout(timeout):
            result = await supervisor.review_section_pages(**deepcopy(context))
        keys = ["page_no", "passed", "review_source", "violated_rule_ids"]
        if include_rule_results or capture_review_text:
            keys.extend(["summary", "revision_suggestions"])
        if include_rule_results:
            keys.append("rule_results")
        outcome = {"status": "completed", "reviews": [{key: review.get(key) for key in keys}
                                                         for review in result["reviews"]]}
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        outcome = {"status": "failed", "reason_code": getattr(exc, "code", None) or
                   ("benchmark.timeout" if isinstance(exc, TimeoutError) else "benchmark.llm_failed"),
                   "error_type": type(exc).__name__}
    outcome.update(elapsed_ms=round((time.monotonic() - started) * 1000),
                   llm_calls=recorder.calls, llm_usage=recorder.usage,
                   llm_models=sorted(recorder.models))
    diagnostics = list(supervisor.diagnostics.values())
    outcome["jev_elapsed_ms"] = max((item["jev"].get("elapsed_ms", 0) for item in diagnostics), default=0)
    outcome["jev_usage"] = {key: sum((item["jev"].get("usage") or {}).get(key, 0) for item in diagnostics)
                            for key in ("input_tokens", "output_tokens")}
    return outcome


def summarize(rows):
    """失败样本单独报告；只用两条路径均完成的配对样本比较耗时。"""
    complete = [row for row in rows if all(row.get(path, {}).get("status") == "completed"
                                         for path in ("llm", "hybrid"))]
    result = {"paired_samples": len(complete), "attempted_samples": len(rows)}
    for path in ("llm", "hybrid"):
        values = [row[path]["elapsed_ms"] for row in complete]
        stages = [row[path] for row in rows if path in row]
        result[path] = {"average_ms": round(sum(values) / len(values), 2) if values else None,
                        "p50_ms": percentile(values, .5) if values else None,
                        "p95_ms": percentile(values, .95) if values else None,
                        "total_wall_ms": sum(values),
                        "failed_samples": sum(stage["status"] != "completed" for stage in stages),
                        "llm_calls": sum(stage["llm_calls"] for stage in stages),
                        "llm_usage": {key: sum(stage["llm_usage"][key] for stage in stages)
                                      for key in ("input_tokens", "output_tokens")},
                        "jev_usage": {key: sum(stage["jev_usage"][key] for stage in stages)
                                      for key in ("input_tokens", "output_tokens")}}
    result["hybrid_llm_fallback_ratio"] = (sum(row["hybrid"]["llm_calls"] > 0 for row in complete) / len(complete)) if complete else None
    reviews = [review for row in complete for review in row["hybrid"]["reviews"]]
    result["pages"] = len(reviews)
    result["jev_auto_pass_pages"] = sum(review["review_source"] == ScriptReviewSource.JEV.value for review in reviews)
    result["hybrid_fallback_page_ratio"] = (sum(review["review_source"] != ScriptReviewSource.JEV.value for review in reviews) / len(reviews)) if reviews else None
    for name, fallback in (("jev_auto_pass", False), ("llm_fallback", True)):
        selected = [row for row in complete if (row["hybrid"]["llm_calls"] > 0) == fallback]
        result[name] = {"samples": len(selected), **{
            path + "_average_ms": round(sum(row[path]["elapsed_ms"] for row in selected) / len(selected), 2)
            if selected else None for path in ("llm", "hybrid")}}
    return result


def save(path, report):
    report["summary"] = summarize(report["results"])
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = report["summary"]
    lines = ["纯 LLM 与 Jev + LLM 监督耗时实测", f"模型：{report['llm_model']}；思考关闭；Jev 并发：{report['jev_concurrency']}",
             f"固定开发集中文合成页面，八条默认规则全部启用，完整上下文；{report.get('unit', '单页')}配对真实请求，交替执行顺序。",
             "计时包含请求构造、模型调用、结构化重试和结果校验；不包含 Writer、Agent 构造或页面落库。",
             f"已配对：{summary['paired_samples']}；已尝试：{summary['attempted_samples']}",
             "路径\t平均 ms\tP50 ms\tP95 ms\t累计墙钟 ms\tLLM 调用\t失败样本"]
    for name, label in (("llm", "纯 LLM"), ("hybrid", "Jev + LLM")):
        item = summary[name]
        lines.append("\t".join(str(value) for value in (label, item["average_ms"], item["p50_ms"], item["p95_ms"],
                                                     item["total_wall_ms"], item["llm_calls"], item["failed_samples"])))
    lines.extend([f"Jev 路径 LLM 回退比例：{summary['hybrid_llm_fallback_ratio']}",
                  f"页面数：{summary['pages']}；自动通过页面：{summary['jev_auto_pass_pages']}；页面回退比例：{summary['hybrid_fallback_page_ratio']}",
                  f"Jev 自动通过样本：{summary['jev_auto_pass']}", f"LLM 复审样本：{summary['llm_fallback']}",
                  "服务端缓存、模型随机性和网络波动仍会影响配对差异；合成样本的回退比例不能代表真实作品。",
                  "本次只比较耗时；未用 LLM 结果重新标注或优化验收样本。"])
    path.with_name(path.stem + "-summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def timing_dataset(batch=False):
    """分段样本复用一致设定的固定开发页面，覆盖合法、混合和违规分段。"""
    dataset = [sample for sample in samples() if sample["split"] == "development"]
    if not batch:
        return dataset
    by_id = {sample["id"]: sample for sample in dataset}
    batches = []
    for name, ids in (("legal", ["single_space_01", "single_space_02", "single_moment_01", "single_moment_02"]),
                      ("mixed", ["single_space_01", "single_space_03", "single_space_02", "single_space_04"]),
                      ("blocked", ["single_space_03", "single_space_04", "single_moment_03", "single_moment_04"])):
        context = deepcopy(by_id[ids[0]]["context"])
        context["pages"] = []
        context["current_section"].update(page_end=len(ids), page_plan=[])
        for number, sample_id in enumerate(ids, 1):
            page = deepcopy(by_id[sample_id]["context"]["pages"][0])
            page["page_no"] = number
            context["pages"].append(page)
            context["current_section"]["page_plan"].append({"page_no": number, "scene_key": page["scene_key"], "beat": "林澄已拿到铜钥匙"})
        batches.append({"id": "batch_" + name, "target_rule": "mixed", "expected": name,
                        "label": name + " four-page section", "context": context})
    return batches


async def run(path, limit, timeout, batch=False):
    # 外部异常可能包含请求正文；实测只记录稳定错误码和类型。
    logging.disable(logging.CRITICAL)
    with session_scope() as session:
        llm_config = get_active_chat_config_snapshot(ComicRepository(session), thinking_enabled=False, read_only=True)
    config = replace(get_jev_config_snapshot(), script_supervisor_enabled=True)
    if not llm_config.api_key or not config.api_key:
        raise SystemExit("benchmark.key_missing")
    model = create_chat_model(llm_config)
    client = JevClient(config)
    snapshot = default_script_review_rules()
    dataset = timing_dataset(batch)[:limit]
    rules_hash = hashlib.sha256(json.dumps([rule.model_dump(mode="json") for rule in snapshot.rules],
                                          ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    report = {"created_at": datetime.now(timezone.utc).isoformat(), "llm_provider": llm_config.provider.value,
              "llm_model": llm_config.model, "thinking_enabled": False, "jev_model": config.model,
              "jev_concurrency": JEV_REVIEW_CONCURRENCY, "threshold": config.pass_threshold,
              "rules_sha256": rules_hash, "timeout_seconds": timeout,
              "unit": "四页分段" if batch else "单页", "results": []}
    if path.exists():
        previous = json.loads(path.read_text(encoding="utf-8"))
        previous.setdefault("unit", "单页")
        if any(previous.get(key) != report[key] for key in ("llm_model", "jev_model", "jev_concurrency", "threshold", "rules_sha256", "unit")):
            raise SystemExit("benchmark.configuration_changed")
        report["results"] = previous["results"]
    by_id = {row["id"]: row for row in report["results"]}
    for index, sample in enumerate(dataset):
        row = by_id.get(sample["id"])
        if row is None:
            row = {key: sample[key] for key in ("id", "target_rule", "expected", "label")}
            report["results"].append(row)
        for strategy in (("llm", "hybrid") if index % 2 == 0 else ("hybrid", "llm")):
            if strategy in row:
                continue
            selected = replace(config, script_supervisor_enabled=(strategy == "hybrid"))
            row[strategy] = await measure(sample["context"], model=model, config=selected, client=client,
                                          snapshot=snapshot, timeout=timeout)
            save(path, report)
            print(json.dumps({"id": sample["id"], "path": strategy,
                              **{key: row[strategy].get(key) for key in ("status", "elapsed_ms", "llm_calls", "reason_code")}},
                             ensure_ascii=False), flush=True)
    save(path, report)
    print(json.dumps(report["summary"], ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=".codex-artifacts/script-supervision-timing.json")
    parser.add_argument("--limit", type=int, default=40)
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--batch", action="store_true", help="对照三个四页分段；请使用独立输出路径")
    args = parser.parse_args()
    output = Path(args.output).resolve()
    artifact_root = Path(".codex-artifacts").resolve()
    if not output.is_relative_to(artifact_root) or not 1 <= args.limit <= 40:
        raise SystemExit("benchmark.invalid_arguments")
    output.parent.mkdir(parents=True, exist_ok=True)
    asyncio.run(run(output, args.limit, args.timeout, args.batch))
