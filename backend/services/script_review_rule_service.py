import json

from backend.i18n.errors import AppError
from backend.models.script_review_rules import ScriptReviewRuleSnapshot
from backend.models.enums import ScriptReviewContextSource
from backend.utils.script_review_rule_loader import default_script_review_rules


class ScriptReviewRuleService:
    """规则配置的校验与保存；模型试审由脚本业务服务编排。"""

    def __init__(self, repository):
        self.repository = repository

    @staticmethod
    def snapshot(rules) -> ScriptReviewRuleSnapshot:
        try:
            return ScriptReviewRuleSnapshot.from_rules(rules)
        except (ValueError, TypeError):
            raise AppError("script.rules_invalid", status_code=422) from None

    def get_config(self):
        defaults = default_script_review_rules()
        settings = self.repository.get_settings()
        raw = settings.script_review_rules_json if settings else None
        snapshot = self.snapshot(json.loads(raw)) if raw is not None else defaults
        return {"rules": snapshot.rules, "defaults": defaults.rules, "context_options": list(ScriptReviewContextSource),
                "updated_at": settings.updated_at if settings else None}

    def save_config(self, rules):
        """保留显式全关闭，不能把它当成空配置重新启用默认规则。"""
        current = {rule.id: rule for rule in self.get_config()["rules"]}
        values = []
        for rule in rules:
            supplied = rule.model_fields_set if hasattr(rule, "model_fields_set") else rule.keys()
            value = rule.model_dump(mode="json") if hasattr(rule, "model_dump") else dict(rule)
            if "jev_context_sources" not in supplied and value.get("id") in current:
                value["jev_context_sources"] = current[value["id"]].jev_context_sources
            values.append(value)
        snapshot = self.snapshot(values)
        self.repository.save(json.dumps([rule.model_dump() for rule in snapshot.rules], ensure_ascii=False))
        return self.get_config()
