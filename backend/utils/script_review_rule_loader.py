"""集中读取配置和文件，Agent 本身不访问数据库。"""

import json

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from backend.db.session import session_scope
from backend.models.script_review_rules import ScriptReviewRuleSnapshot
from backend.utils.prompt_loader import PromptLoader


def default_script_review_rules() -> ScriptReviewRuleSnapshot:
    return ScriptReviewRuleSnapshot.from_rules(json.loads(PromptLoader.load("script_review_rules.json")))


def get_script_review_rule_snapshot(session: Session | None = None) -> ScriptReviewRuleSnapshot:
    """每次运行读取一次；离线测试未建配置表时使用文件默认值。"""
    from backend.repositories.script_review_rule_repository import ScriptReviewRuleRepository

    def _read(active_session: Session) -> str | None:
        settings = ScriptReviewRuleRepository(active_session).get_settings()
        return settings.script_review_rules_json if settings else None

    try:
        if session is not None:
            raw = _read(session)
        else:
            with session_scope() as scoped_session:
                raw = _read(scoped_session)
    except OperationalError as exc:
        if not any(message in str(exc.orig) for message in ("no such table", "no such column")):
            raise
        raw = None
    return ScriptReviewRuleSnapshot.from_rules(json.loads(raw)) if raw is not None else default_script_review_rules()


def render_script_review_rules(snapshot: ScriptReviewRuleSnapshot) -> str:
    """只向模型发送启用项，关闭项不会成为隐含审查标准。"""
    return PromptLoader.load("script_review_rules_context.md").format(
        rules=json.dumps([rule.model_dump(exclude={"jev_context_sources"}) for rule in snapshot.enabled], ensure_ascii=False),
    )
