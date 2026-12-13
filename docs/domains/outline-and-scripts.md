# 业务域规范：故事大纲与分页脚本

本文档汇集大纲阶段与分页脚本阶段的业务不变量、Agent 边界、并发/监督/规则协议及兼容约定。

## 1. 大纲阶段（OutlineAgent & OutlineCharacterAgent & `outline_snapshot`）

核心文件：`backend/agents/outline_agent.py`、`outline_update_agent.py`、`outline_character_agent.py`、`backend/services/outline_service.py`、`backend/jobs/handlers/outline_snapshot.py`、`backend/api/serializers/outline.py`。

- **主子 Agent 分工与记忆抽象**：
  - `OutlineAgent` 负责自然对话、引导用户与判断是否需要更新大纲，**不负责落库**；使用 `langchain.agents.create_agent`，短期记忆由 `backend/db/checkpointer.py` 工厂按 `CHECKPOINT_DATABASE_URL` 注入（SQLite 用 `AsyncSqliteSaver`，PostgreSQL 可切换 `AsyncPostgresSaver`），调用必传 `thread_id`。
  - `POST /api/outline/chat/stream` 保持请求内逐 token 交互流式输出；会话校验、活跃快照冲突拦截（`409 job.already_active`）与流式对话编排统一收口在 `OutlineService`（流式期间不持有数据库会话），路由层只做参数适配与 SSE 输出。
  - 当前大纲作为本轮临时 system context 传给主 Agent，**不作为用户消息写入 checkpoint**。
  - 主 Agent 通过本地 tool 调用子 Agent `OutlineUpdateAgent`（`backend/agents/outline_update_agent.py`）；子 Agent 仅负责产出新大纲文本，不使用普通对话 checkpoint，也不操作数据库。
  - 主/子 Agent 默认使用当前 active 模型配置。
- **大纲版本快照后台化（`outline_snapshot` Job）**：
  - 只有主 Agent 调用子 Agent 并产出新大纲时才保存新 `outline_version`（每会话最多保留最近 5 个版本）。
  - 对话产出新大纲后，`OutlineService` 立即在独立短事务内提交 `outline_snapshot` 后台 Job（`llm` 通道，`target_type="conversation_session"`，`params` 只冻结 `llm_config_id` 与大纲文本、不含 API Key），并在对话 SSE 流上推送 `snapshot_job` 事件；即使客户端在流结束前或刚结束时断开连接，清理钩子仍确保快照 Job 入队并在后台完成角色提取与落库。
  - `OutlineSnapshotHandler` 在无数据库事务状态下运行 `OutlineCharacterAgent`（支持 `POST /api/jobs/{id}/suspend` 协作取消），落库前经 `ctx.db_if_lease_active()` 校验租约有效，完成后通过 `job_event` 推送 `outline_saved` 事件（共用 `backend/api/serializers/outline.py`）。
- **角色基准提取与分类（`OutlineCharacterAgent`）**：
  - 在同一次结构化调用中区分角色、道具、场景和抽象设定（`OutlineEntityKind`）；只有具有独立身份与形象的故事参与者进入 `outline_character` 基准表（动物、机器人、拟人角色允许）。
  - 历史角色必须重新判断，不能仅凭已有 key 保留；若最近版本合法地不含角色，不得回退更旧版本复活已删除角色。
  - 新大纲必须在角色分类和设定校验通过后才与合法角色一起落库；提取重试耗尽返回 `outline.characters_invalid`，不得切换活动版本或修改历史角色。分类信息只供 Agent 内部使用，不入库、不进入公开 API。
- **输出语言控制与冻结**：
  - `POST /api/outline/chat/stream` 接收可选 `output_language`；本轮解析为 `zh` 或 `en` 后，通过 [`backend/prompts/output_language_protocol.json`](../backend/prompts/output_language_protocol.json) 在请求边界为 `OutlineAgent` 与 `OutlineUpdateAgent` 尾部追加输出语言协议（不写入 LangGraph checkpoint），并在触发大纲快照时冻结到 `outline_snapshot` 的 `job.params["output_language"]` 供 `OutlineCharacterAgent` 消费（同时严禁翻译 `character_key` 与枚举值）。
- **Prompt 文件**：`outline_conversation_prompt.md`、`outline_update_prompt.md`、`outline_finalize_prompt.md`、`outline_snapshot_prompt.md`、`outline_character_prompt.md`、`output_language_protocol.json`（不得硬编码在 Python 中）。

## 2. 分页脚本编排（Planning / Writer / Supervisor）

核心文件：`backend/agents/script_planning_agent.py`、`page_script_writer_agent.py`、`script_supervisor_agent.py`、`backend/services/script_service.py`、`backend/jobs/handlers/script_generation.py`、`backend/jobs/handlers/script_review.py`、`backend/api/serializers/scripts.py`。

- **后台 Job 编排与互斥**：
  - 批量生成（`POST /api/scripts/batch`）、单页生成（`POST /api/scripts/pages/generate`）、继续生成（`POST /api/scripts/tasks/{id}/continue`，批量与单页任务均支持）和已有脚本复审（`POST /api/scripts/tasks/{id}/review`）均在单事务完成参数校验、冻结配置/规则快照与创建 `background_job`（`llm` 通道），立即返回 `202 { job, task }`。
  - `script_generation` 与 `script_review` 共用 `script_generation_task:{task_id}` 的 `active_key` 互斥；暂停统一走 `POST /api/jobs/{id}/suspend`，经 `ctx.cancel_token` 即时取消在途调用（不再按秒轮询数据库）。
  - 并发分段 worker 只接收不可变快照（`SectionSnapshot` / `SectionGenerationWork` / `SectionReviewWork`），不共享 SQLAlchemy `Session`；所有写库集中由主协程经 `ctx.db_if_lease_active()` 执行。租约失效对账（`reconcile_interrupted`）将生成任务转 `suspended(job.interrupted)`、将 `REVIEWING` 页回退 `UNREVIEWED`、将 `GENERATING` 分段标记 `FAILED`；复审对账只回退 `REVIEWING` 页并保持任务主状态为 `SUCCEEDED`。
- **原子分段规划与继续校验（`ScriptPlanningAgent`）**：
  - 输出 `section_plan`，每个 section 必须包含该段涉及的 `scenes`、`characters` 以及逐页 `page_plan`（`page_no`、`scene_key`、`beat`；兼容无此字段的历史规划）。
  - 校验通过后在单事务内原子写入 `task.section_plan`、`script_section`、`script_scene` 与 `script_character`，任一步失败整批回滚，不留半截计划。
  - 继续生成前严格校验已落库分段要么全空（待重新规划），要么严格覆盖目标页码（批量为 `1..total_pages`，单页为 `[target_page_no]`）且与 `section_plan` 一致，否则拒绝返回 `409 script.section_plan_invalid`。
  - 单页生成共用同一后台规划与监督管线，支持暂停与继续。
- **页面脚本撰写（`PageScriptWriterAgent`）**：
  - 只能引用当前 section 已锁定的 `scene_key` 和 `character_key`，不能新增或改写视觉设定。
  - 每页是**同一空间、同一瞬间的完整画面**；允许动作与多人同时动作，不允许先后动作或混用动作前后状态。正常左右站位、景别、迈步动势和已形成的结果状态不属于违规。
  - 逐页输出结构化字段（`summary`、`characters`、`clothing`、`scene`、`composition`、`character_action`、`dialogue`）与 `scene_conditions`（`{time_of_day, weather, lighting, atmosphere}` 自由文本，空字符串表示未指定）。
  - 页面自身的 `scene`、`characters`、`clothing` 只描述本页局部变化，不承担全局一致性职责；页面状态完成后置为 `ComicPageStatus.SCRIPT_READY`。
- **结构校验与逐页事件同步**：
  - 单页初稿结构校验（页码完整性、连续性、字段完整性、视觉设定引用）通过后，经短会话落库为待审并写入 `job_event`（`kind=page`）。
  - 逐页审查完成即时保存结论并写入 `kind=review` 与 `kind=page` 事件；若被退回，仅把 AI 负责页的修改意见反馈给 Writer 重试当前 section；整段通过后发送 `kind=section_pages` 做兜底同步。

## 3. 角色一致性与固定场景约定

- **两层角色一致性**：
  - 大纲级 `outline_character`：保存固定样貌、身份、背景和禁止改写项；其中默认发型/服装/配件/色彩只是脚本阶段的默认值，非永久锁死。
  - 分段级 `script_character`：归属 `script_section`，`character_key` 在分段内唯一，通过 `outline_character_id` 回溯大纲基准，记录当前分段造型、状态、情绪与临时变化。
- **固定场景与逐页条件分离**：
  - `script_scene` 只保存固定地点（名称、地点类型、建筑、布局、材质、固定陈设、固有颜色、固定禁止项），名称与 `scene_key` 不含时段/天气/光照/氛围，同一地点跨分段复用同一个 key。
  - Planning 接收项目中的固定场景目录；复用必须返回准确的 `reference_subject_key` 并由 Service 校验绑定，新地点由 Service 创建，**禁止通过模糊名称合并**。
  - 场景的禁止项仅约束固定地点身份；时段、天气、光照、氛围统一由每页 `scene_conditions` 记录。
- **页面绑定与人工编辑保护**：
  - `comic_page.scene_id` 与 `comic_page_character` 负责页面到场景和角色的绑定；HTTP 与 `job_event` 共用 `backend/api/serializers/scripts.py` 输出一致的 `script_source`、场景条目 ID/名称、`character_bindings` 和 `scene_conditions`。
  - 人工新增或编辑页面时记录 `comic_page.script_source = manual`，清空脚本后恢复为 `generated`；只要脚本任务存在活跃后台 Job（`queued` / `running`，含生成与复审），所有人工新增、编辑、清空页面、删除全部页面与删除任务分段操作均返回 `409 script.edit_running`。
  - 继续生成时，已有正文内容的 `manual` 页只送入结构校验与 Supervisor 复审，**绝不调用 Writer 覆盖或修订**（落库层同时以 `409 script.manual_page_protected` 兜底保护）。
  - 人工编辑仅允许当前分段人物与当前批次场景；关联、条件与文本在同一事务保存，**不自动改写文本**，保存后置为待审查。省略字段保留原值，`character_ids=[]` 表示无人物，场景不能主动清空，新建页面必须选场景；复审读取页面实际绑定场景，自动 Writer 仍限于原分段场景。

## 4. 并发调度、Jev 初筛与可配置监督规则

核心文件：`backend/decision_clients/jev.py`、`backend/services/script_review_rule_service.py`、`backend/agents/script_review_context.py`、`backend/services/jev_settings_service.py`。

- **并发与配额**：
  - 批量脚本生成按已锁定分段并发调度，段内 Writer 按页码串行；Agent 不能自行切换或回退到其他分段。
  - 生成与审查各自使用独立的分段并发名额（默认 10，范围 1–20）；阶段切换释放原名额，修订重新领取生成名额。已有脚本复审同样按分段并发，不调用 Writer。
  - 同次运行全部分段共享 **Jev 50** 与 **LLM 150** 个请求名额；每页 Jev 初筛完成后按需逐页并发调用 LLM。
- **Jev 决策服务与回退**：
  - 使用独立 SQLite 配置（`jev_config`，官方 `langchain-typesafe` `TypeSafeClassifier`），支持 Choice/Noul/Score 协议、严格答案校验、10 秒总超时与最多 1 次重试；清空 Key 同时禁用初筛。
  - 每页按启用的每条规则发起独立 Jev 请求（默认 8 条）；仅当全部返回 `pass` 且各条通过概率均达到阈值（默认 `0.98`，范围 `0–1`）时跳过 LLM。
  - 未通过、服务不可用、上下文缺失、超过 32,000 UTF-8 字节保护阈值（不截断）或响应非法，立即逐页回退 LLM 复审；LLM 保留完整大纲、规划和视觉设定，但**只审当前页、不输入其它页脚本**。
  - 取消操作必须关闭运行中与排队中的调用。
- **运行内缓存与落库**：
  - 通过结论按“规范化业务输入 + 规则 + 提示词指纹”仅在本次运行内存缓存，修订时仅复审未通过页或输入变化的通过页；结果逐页即时落库，暂停/失败保留已通过页，**不把缓存或指纹写入数据库**。
- **可配置审查规则与逐规则协议**：
  - `Settings → Script review rules` 管理 Writer、Jev 与 LLM 监督共用的全局规则（内置 8 条可改文案/启停/恢复默认，可增删自定义规则），并可为每条规则配置 Jev 上下文类别（页面脚本始终必传；上下文选择仅影响 Jev，Writer 与 LLM 保留全量上下文）。
  - 同次运行所有 worker 共享不可变规则快照；全部规则关闭时跳过语义监督，记录审查来源为 `structural`。
  - 生产复审与只读试审共用逐规则协议：`pass`（有充分证据满足）、`blocked`（明确违规，须附 JSON Pointer、原文引用与最小修订建议）、`uncertain`（信息不足或歧义）。**只有 `blocked` 触发 Writer 修订**，纯文字优化或 `uncertain` 不触发重试。页面脚本 HTTP 响应（`/api/scripts/tasks/{id}/pages`、`/sections`、`/api/projects/{id}/pages`）及审查事件在不新增数据库表的前提下，通过 `ScriptPageResponse.script_review_annotations` 只读透出最近未通过审查的逐规则 `blocked` 批注，人工编辑或新审查通过/结构失败后自动清空。
  - **全局提示词隔离与输出语言协议**：Supervisor 使用独立配置快照，**不注入模型的创意全局提示词**（其可配置任务提示词照常生效）；Writer 与其它生成调用保留全局提示词。批量/单页/续跑/复审及只读试审均支持可选 `output_language` 并冻结在 `job.params` 中（续跑省略该字段时优先沿用原批次上次冻结语言）；`ScriptPlanningAgent`、`PageScriptWriterAgent` 与 `ScriptSupervisorAgent` 统一在尾部注入目标语言协议，严格保留 `scene_key`、`character_keys` 与 `evidence.quote` 原文不翻译，监督回退文案与错误分隔符同步按本次输出语言本地化。
  - **只读试审**：读取未保存的规则表单与已保存的模型配置，不保存规则、不改写页面、不调用 Writer、不改变页面审查状态。
- **LangSmith Tracing（可选）**：
  - 仅由本地 `.env` 开启（`LANGSMITH_TRACING=true`），与 SQLite 中的 Jev Key 独立；链路结构为 `script_supervisor.review_section → script_supervisor.review_page → jev.evaluate → TypeSafeClassifier`，严禁把 Agent 对象、DB 回调或凭据写入 trace 输入。
- **Prompt 文件**：`script_planning_prompt.md`、`script_writer_prompt.md`、`script_supervisor_prompt.md` 及 `script_review_*.md / .json`、`jev_*.md / .json`。
