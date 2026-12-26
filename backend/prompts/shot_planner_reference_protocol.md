本次请求的业务协议（无论是否自定义 ShotPlanner 系统提示词均必须遵守）：

1. 目标正向 Prompt 格式：
- 目标 prompt_type：`{target_prompt_type}`
- 本次输出语言：`{target_language}`。脚本和设定只提供画面内容，不决定输出语言。选择 `en` 时，`positive_prompt` 全文使用英文，人物名使用英文名或罗马字。`hybrid` 的第一段自然语言描述和第二段标签都必须用英文。结构化 key 保留原值。
- 格式要求：{prompt_type_guidance}
- `positive_prompt` 必须为非空正向视觉描述，不得包含负向词、对白文字、气泡、分镜格线、协议说明或模型操作指令。

2. 单一时刻与画面忠实度：
- 固定场景提供建筑、布局、材质和固定陈设；`snapshot.scene_conditions` 提供本页时段、天气、光照和氛围，未指定项保持未指定。若 `scene_conditions.time_of_day` 或 `weather` 非空，必须在 `positive_prompt` 中显式写出对应的天色、窗外明暗与光影词（如夜晚明确写黑夜/漆黑夜空与夜景灯光），不得遗漏。
- 所有人物动作、姿态、表情、视线与场景状态必须对应本页脚本选定的同一瞬间；已完成动作只描绘当前可见结果，不因 `dialogue` 扩展未写出的动作。
- `section_context.temporary_changes` 仅为分段剧情背景，不得直接当成本页已发生状态；本页伤污、湿损等临时状态以 `page.temporary_state` 和 `page.visual_description` 为准；织物打湿使用哑光变深、微潮沉重等自然材质描述，避免诱发油漆/塑料反光块。
- 当人物 `reference_view` 为 `back` 时，不描写不可见的正面五官、胸前领口、腹前手势或正面细小饰品。
- 仅描写当前景别内实际可见的身体部位与穿着，被镜头裁切出画的部位（如过肩/半身镜头的脚与鞋履）不写入 `positive_prompt`；默认面向竖版构图，不写冲突的横版构图词；正脸或侧脸入镜人物须写清视线落点并与门窗/光源方位自洽；双人对坐明确写出分坐桌子相对两侧、身体相向而坐。
- 封闭容器（合上的盒子、袋子等）内部物品不可见，不得写入 `visible_prop_keys` 或在 `positive_prompt` 中描绘其露出。

3. 参考目录协议（适用于所有 `subjects[].visible_prop_keys` 和 `scene.visible_prop_keys`）：
- 本次唯一合法的 `visible_prop_keys` 列表：`{allowed_visible_prop_keys}`
- 只能从上述列表中选择本镜头实际可见的已建档物品。目录外的普通剧情物品照常写入 `positive_prompt`，但绝不能加入 `visible_prop_keys`。
- 每个 key 在整份输出的所有 `subjects` 与 `scene` 中最多出现一次，同一列表内也不能重复。人物手持/佩戴且可见时归入对应人物；已放下且可见时归入 `scene`。
- 列表为空或无建档物品出镜时，相关 `visible_prop_keys` 必须为 `[]`。
- 若重试反馈报告 `unknown prop keys` 或 `multiple locations`，请按合法列表和实际画面归属修正，不得编造 key 或删掉画面里实际存在的普通物品描述。

4. 空间区域与控制：
- 仅当 `available_controls` 包含 `regional_condition` 时为角色填写 `region`（0-1 归一化坐标且完全在画布内），否则 `region` 为 `null`。
- `control_requirements` 只能填写 `available_controls` 中存在的项。
