# 设定字段与引用协议

本协议说明输入事实的来源和字段含义。是否违反语义标准，由本次启用的规则列表决定。

- 大纲人物的 role、appearance 表达身份与固定外貌；default_* 是默认造型。
- 分段人物的 current_hairstyle、current_clothing、current_accessories 是分段基础造型；temporary_changes 是剧情参考，不能自动补成每页已经发生的事实。
- 页面文字（visual_description、composition、temporary_state、dialogue）描述本页实际状态；不要将本页描述和参考默认值机械叠加。优先级与允许变化按当前规则解释。
- 场景字段只描述固定地点（建筑、布局、材质、固定陈设和固有颜色）。scene_conditions 保存本页实际环境条件；其空字符串表示未指定。
- 缺失字段或 null 表示未提供；显式“无”、空人物列表与空条件有各自含义，不将缺失数据补造成确定事实。
- 自动 Writer 只使用当前分段已锁定 key；Planning 新增地点必须提供合法场景记录，不能让 Writer 补造 key。
- page_plan 提供逐页规划参考；复审读取页面实际绑定，人工重绑后的页面仍使用当前绑定事实。判断规划与本页的关系时应用当前规则。
