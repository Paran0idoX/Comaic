"""旧内置业务段的精确兼容处理；不保存或改写用户提示词。"""
import json

from backend.utils.prompt_loader import PromptLoader


def load_writer_prompt(name: str) -> str:
    """冻结有效 Writer 提示；仅排除公开旧模板的完整匹配行。"""
    content = PromptLoader.load_system(name)
    if name != "script_writer_prompt.md":
        return content
    legacy = set(json.loads(PromptLoader.load("script_writer_legacy_rules.json")))
    # 不能按关键词删除：用户自行编写的标准、方法或创作偏好必须保留。
    return "".join(line for line in content.splitlines(keepends=True) if line.rstrip("\r\n") not in legacy)
