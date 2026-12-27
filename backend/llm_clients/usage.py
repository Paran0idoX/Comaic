"""LLM Token 用量与前缀缓存命中率归一化观测模块。"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import threading
from typing import Any, Iterator

from langchain_core.callbacks import AsyncCallbackHandler


def _non_negative_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, parsed)


@dataclass(frozen=True, slots=True)
class TokenUsageSnapshot:
    """单次 LLM 调用归一化后的 Token 用量与前缀缓存明细。"""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    uncached_input_tokens: int = 0

    @property
    def cache_hit_rate(self) -> float:
        if self.input_tokens <= 0:
            return 0.0
        return round(min(1.0, self.cached_input_tokens / self.input_tokens), 4)

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "uncached_input_tokens": self.uncached_input_tokens,
            "cache_hit_rate": self.cache_hit_rate,
        }


def extract_token_usage(message: Any) -> TokenUsageSnapshot | None:
    """兼容 DeepSeek、OpenAI、Anthropic 及 LangChain usage_metadata 抽取归一化用量。"""

    if message is None:
        return None

    usage_meta = getattr(message, "usage_metadata", None)
    if not isinstance(usage_meta, dict):
        usage_meta = {}
    resp_meta = getattr(message, "response_metadata", None)
    if not isinstance(resp_meta, dict):
        resp_meta = {}

    token_usage = resp_meta.get("token_usage")
    if not isinstance(token_usage, dict):
        token_usage = resp_meta.get("usage")
    if not isinstance(token_usage, dict):
        token_usage = {}

    if not usage_meta and not token_usage:
        return None

    input_details = usage_meta.get("input_token_details")
    if not isinstance(input_details, dict):
        input_details = {}
    prompt_details = token_usage.get("prompt_tokens_details")
    if not isinstance(prompt_details, dict):
        prompt_details = {}

    # DeepSeek 原生字段：prompt_cache_hit_tokens / prompt_cache_miss_tokens
    ds_hit = _non_negative_int(token_usage.get("prompt_cache_hit_tokens"))
    ds_miss = _non_negative_int(token_usage.get("prompt_cache_miss_tokens"))

    # Anthropic 原生字段：cache_read_input_tokens / cache_creation_input_tokens
    anth_read = _non_negative_int(token_usage.get("cache_read_input_tokens"))
    anth_write = _non_negative_int(token_usage.get("cache_creation_input_tokens"))

    # LangChain / OpenAI 通用字段
    lc_read = _non_negative_int(input_details.get("cache_read"))
    lc_write = _non_negative_int(input_details.get("cache_creation"))
    oai_read = _non_negative_int(prompt_details.get("cached_tokens"))

    cached_read = max(lc_read, ds_hit, oai_read, anth_read)
    cache_creation = max(lc_write, anth_write)

    raw_input = _non_negative_int(usage_meta.get("input_tokens"))
    if raw_input <= 0:
        raw_input = _non_negative_int(
            token_usage.get("prompt_tokens") or token_usage.get("input_tokens")
        )

    # Anthropic 的原始 response_metadata.usage.input_tokens 不包含 cache_read/cache_creation，
    # 而 LangChain usage_metadata.input_tokens 通常已合并；按较大值对齐，避免少算或重复累加。
    if anth_read or anth_write:
        anth_base = _non_negative_int(token_usage.get("input_tokens"))
        total_input = max(raw_input, anth_base + anth_read + anth_write)
    elif ds_hit or ds_miss:
        total_input = max(raw_input, ds_hit + ds_miss)
    else:
        total_input = max(raw_input, cached_read + cache_creation)

    output_tokens = _non_negative_int(usage_meta.get("output_tokens"))
    if output_tokens <= 0:
        output_tokens = _non_negative_int(
            token_usage.get("completion_tokens") or token_usage.get("output_tokens")
        )

    if total_input <= 0 and output_tokens <= 0 and cached_read <= 0:
        return None

    uncached = max(0, total_input - cached_read)
    return TokenUsageSnapshot(
        input_tokens=total_input,
        output_tokens=output_tokens,
        cached_input_tokens=min(cached_read, total_input),
        cache_creation_input_tokens=cache_creation,
        uncached_input_tokens=uncached,
    )


class LLMUsageTracker:
    """线程安全的批次级 Token 与前缀缓存命中率累计器，不保存正文与密钥。"""

    def __init__(
        self,
        *,
        record_calls: bool = False,
        parent: "LLMUsageTracker | None" = None,
    ) -> None:
        self._lock = threading.Lock()
        self._record_calls = record_calls
        self._parent = parent
        self._calls = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._cached_input_tokens = 0
        self._cache_creation_input_tokens = 0
        self._uncached_input_tokens = 0
        self._last_hit_rate = 0.0
        self._models: set[str] = set()
        self._call_snapshots: list[dict[str, Any]] = []

    def record(
        self,
        snapshot: TokenUsageSnapshot,
        *,
        model_name: str | None = None,
    ) -> None:
        with self._lock:
            self._calls += 1
            self._input_tokens += snapshot.input_tokens
            self._output_tokens += snapshot.output_tokens
            self._cached_input_tokens += snapshot.cached_input_tokens
            self._cache_creation_input_tokens += snapshot.cache_creation_input_tokens
            self._uncached_input_tokens += snapshot.uncached_input_tokens
            self._last_hit_rate = snapshot.cache_hit_rate
            if model_name:
                self._models.add(model_name)
            if self._record_calls:
                self._call_snapshots.append(snapshot.to_dict())
        if self._parent is not None:
            self._parent.record(snapshot, model_name=model_name)

    def record_empty_call(self, *, model_name: str | None = None) -> None:
        with self._lock:
            self._calls += 1
            if model_name:
                self._models.add(model_name)
        if self._parent is not None:
            self._parent.record_empty_call(model_name=model_name)

    def to_summary(self) -> dict[str, Any]:
        with self._lock:
            hit_rate = (
                round(min(1.0, self._cached_input_tokens / self._input_tokens), 4)
                if self._input_tokens > 0
                else 0.0
            )
            summary: dict[str, Any] = {
                "calls": self._calls,
                "input_tokens": self._input_tokens,
                "output_tokens": self._output_tokens,
                "cached_input_tokens": self._cached_input_tokens,
                "cache_creation_input_tokens": self._cache_creation_input_tokens,
                "uncached_input_tokens": self._uncached_input_tokens,
                "cache_hit_rate": hit_rate,
                "last_call_hit_rate": self._last_hit_rate,
                "models": sorted(self._models),
            }
            if self._record_calls:
                summary["per_call"] = list(self._call_snapshots)
            return summary


class LLMUsageCallbackHandler(AsyncCallbackHandler):
    """LangChain 异步回调：仅提取 Token 用量与模型名写入 LLMUsageTracker。"""

    def __init__(self, tracker: LLMUsageTracker) -> None:
        self.tracker = tracker

    async def on_llm_end(self, response: Any, **kwargs: Any) -> None:
        del kwargs
        recorded = False
        generations = getattr(response, "generations", None) or []
        for group in generations:
            if not group:
                continue
            message = getattr(group[0], "message", None)
            if message is None:
                continue
            resp_meta = getattr(message, "response_metadata", None)
            model_name = (
                str(resp_meta.get("model_name") or resp_meta.get("model") or "").strip()
                if isinstance(resp_meta, dict)
                else ""
            ) or None
            snapshot = extract_token_usage(message)
            if snapshot is not None:
                self.tracker.record(snapshot, model_name=model_name)
                recorded = True
        if not recorded:
            llm_output = getattr(response, "llm_output", None)
            if isinstance(llm_output, dict):
                token_usage = llm_output.get("token_usage")
                if isinstance(token_usage, dict):
                    dummy = type("_Msg", (), {"response_metadata": {"token_usage": token_usage}})()
                    snapshot = extract_token_usage(dummy)
                    if snapshot is not None:
                        model_name = str(llm_output.get("model_name") or "").strip() or None
                        self.tracker.record(snapshot, model_name=model_name)


_ACTIVE_USAGE_TRACKER: ContextVar[LLMUsageTracker | None] = ContextVar(
    "comaic_llm_usage_tracker", default=None
)


def active_usage_tracker() -> LLMUsageTracker | None:
    """获取当前协程上下文挂载的 LLM 用量累计器。"""

    return _ACTIVE_USAGE_TRACKER.get()


@contextmanager
def llm_usage_scope(tracker: LLMUsageTracker | None) -> Iterator[LLMUsageTracker | None]:
    """在当前异步任务作用域内挂载 LLM 用量累计器，退出自动恢复。"""

    token = _ACTIVE_USAGE_TRACKER.set(tracker)
    try:
        yield tracker
    finally:
        _ACTIVE_USAGE_TRACKER.reset(token)
