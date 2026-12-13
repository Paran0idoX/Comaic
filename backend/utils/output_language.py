"""统一解析全局默认与运行前 AI 文本输出语言，并加载对应任务的语言协议段。"""

from __future__ import annotations

from functools import lru_cache
import json
from typing import Any

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from backend.i18n.locale import DEFAULT_LOCALE, normalize_locale
from backend.models.enums import AIOutputLanguage, ResolvedOutputLanguage
from backend.utils.prompt_loader import PromptLoader


def coerce_ai_output_language(
    value: AIOutputLanguage | ResolvedOutputLanguage | str | None,
) -> AIOutputLanguage | None:
    """把可选请求值规整为 AIOutputLanguage；None 表示未指定运行前覆盖。"""

    if value is None:
        return None
    if isinstance(value, AIOutputLanguage):
        return value
    if isinstance(value, ResolvedOutputLanguage):
        return AIOutputLanguage(value.value)
    return AIOutputLanguage(str(value).strip())


def coerce_resolved_output_language(
    value: ResolvedOutputLanguage | AIOutputLanguage | str | None,
    *,
    default: ResolvedOutputLanguage = ResolvedOutputLanguage.CHINESE,
) -> ResolvedOutputLanguage:
    """将已冻结语言值规整为确定性的 zh / en；历史 'original' 按英文容错回退。"""

    if value is None:
        return default
    if isinstance(value, ResolvedOutputLanguage):
        return value
    raw = value.value if isinstance(value, AIOutputLanguage) else str(value).strip().lower()
    if raw == ResolvedOutputLanguage.CHINESE.value:
        return ResolvedOutputLanguage.CHINESE
    if raw in {ResolvedOutputLanguage.ENGLISH.value, "original"}:
        return ResolvedOutputLanguage.ENGLISH
    return default


def resolve_output_language(
    requested: AIOutputLanguage | ResolvedOutputLanguage | str | None = None,
    *,
    default_language: AIOutputLanguage = AIOutputLanguage.FOLLOW_UI,
    ui_locale: str | None = None,
) -> ResolvedOutputLanguage:
    """按 运行前覆盖 > 全局默认 > 界面语言 > 默认中文 解析为确定的 zh / en。"""

    effective = coerce_ai_output_language(requested) or default_language
    if effective == AIOutputLanguage.CHINESE:
        return ResolvedOutputLanguage.CHINESE
    if effective == AIOutputLanguage.ENGLISH:
        return ResolvedOutputLanguage.ENGLISH
    normalized_ui = normalize_locale(ui_locale) or DEFAULT_LOCALE
    return (
        ResolvedOutputLanguage.ENGLISH
        if normalized_ui == ResolvedOutputLanguage.ENGLISH.value
        else ResolvedOutputLanguage.CHINESE
    )


def load_default_ai_output_language(
    repository_or_session: Any | None = None,
) -> AIOutputLanguage:
    """只读读取全局默认 AI 输出语言；离线单测无表或桩仓库时安全回退 follow_ui。"""

    if repository_or_session is None:
        return AIOutputLanguage.FOLLOW_UI
    try:
        if hasattr(repository_or_session, "get_ai_output_language"):
            return repository_or_session.get_ai_output_language()
        session = (
            repository_or_session
            if isinstance(repository_or_session, Session)
            else getattr(repository_or_session, "session", None)
        )
        if session is None:
            return AIOutputLanguage.FOLLOW_UI
        from backend.repositories.comic_repository import ComicRepository

        return ComicRepository(session).get_ai_output_language()
    except OperationalError as exc:
        if any(token in str(exc.orig) for token in ("no such table", "no such column")):
            return AIOutputLanguage.FOLLOW_UI
        raise


def resolve_app_output_language(
    repository_or_session: Any | None,
    *,
    requested: AIOutputLanguage | ResolvedOutputLanguage | str | None = None,
    ui_locale: str | None = None,
) -> ResolvedOutputLanguage:
    """结合库内全局默认与请求头界面语言，一次性解析并冻结有效输出语言。"""

    default_language = load_default_ai_output_language(repository_or_session)
    return resolve_output_language(
        requested,
        default_language=default_language,
        ui_locale=ui_locale,
    )


@lru_cache(maxsize=1)
def _load_protocol_catalog() -> dict[str, dict[str, str]]:
    return json.loads(PromptLoader.load("output_language_protocol.json"))


def build_output_language_protocol(
    language: ResolvedOutputLanguage | str,
    *,
    scope: str,
) -> str:
    """读取指定任务作用域与目标语言的输出语言协议段。"""

    resolved = coerce_resolved_output_language(language)
    catalog = _load_protocol_catalog()
    scope_entry = catalog.get(scope)
    if not isinstance(scope_entry, dict) or resolved.value not in scope_entry:
        raise ValueError(f"Unsupported output language protocol scope: {scope} ({resolved.value})")
    return scope_entry[resolved.value].strip()


def append_output_language_protocol(
    system_prompt: str,
    *,
    language: ResolvedOutputLanguage | str,
    scope: str,
) -> str:
    """把语言协议段作为尾部强制约束拼接到系统提示词之后。"""

    protocol = build_output_language_protocol(language, scope=scope)
    base = (system_prompt or "").strip()
    return f"{base}\n\n{protocol}" if base else protocol
