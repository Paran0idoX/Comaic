任务模式：review_section_pages

下面是完整业务事实文档。pages 仅含待审页；readonly_pages 仅作上下文，不输出审查意见。场景和人物通过页面实际 scene_key、character_keys 对应。

JSON Pointer 从此文档根节点开始，例如 /pages/1/visual_description、/section_characters/0/current_accessories。数组使用零起始索引；key 中的 ~ 转义为 ~0，/ 转义为 ~1。
evidence.quote 必须摘录 source_path 对应的原文，不能概述或改写；引用非文本字段时使用其 JSON 值，例如空列表引用 []。每项 blocked 至少引用当前待审页的一处原文，也可补充规则所需设定出处。

{facts}

待审页码：{review_page_nos}
只读页码：{readonly_page_nos}
