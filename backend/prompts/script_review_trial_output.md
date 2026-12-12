本次是只读试审。每页还必须返回 rule_results，完整且唯一地覆盖本次启用的每个规则 id。
每项包含 rule_id、passed 和 reason；reason 用中文简短解释本页为何满足或明确违反该项标准。没有概率就不要生成概率。
页面 passed 必须与各项 passed 的合取一致，violated_rule_ids 必须准确对应 passed=false 的规则。其它页面和结构化输出要求保持一致。
