"""测试专用的完整逐规则响应；不绕过生产协议校验。"""


def assessment_page(page, snapshot, *, blocked=(), uncertain=(), field="visual_description"):
    """生成固定输入的可验证原文引用，便于测试路由和业务状态流转。"""
    return {"page_no": page["page_no"], "rule_results": [
        {"rule_id": rule.id, "decision": "blocked" if rule.id in blocked else "uncertain" if rule.id in uncertain else "pass",
         "reason": "本页明确违反本项标准" if rule.id in blocked else "必要依据不足" if rule.id in uncertain else "本页满足本项标准",
         "evidence": [{"source_path": f"/pages/{page['page_no']}/{field}", "quote": page[field]}] if rule.id in blocked else [],
         "revision_suggestions": ["按启用规则修正本页"] if rule.id in blocked else []}
        for rule in snapshot.enabled]}
