# 业务域规范：故事大纲与分页脚本

本文档汇集大纲阶段与分页脚本阶段的业务不变量、Agent 边界、并发和监督规则协议。

## 1. 大纲阶段（OutlineAgent、人工编辑与显式角色提取 Diff）

核心文件：`backend/agents/outline_agent.py`、`outline_update_agent.py`、`outline_character_agent.py`、`backend/services/outline_service.py`、`backend/jobs/handlers/character_extraction.py`、`backend/api/serializers/outline.py`。

- **主子 Agent 分工与人工编辑**：
  - `OutlineAgent` 负责自然对话、引导用户与判断是否需要更新大纲，**不负责落库**；短期记忆由 `backend/db/checkpointer.py` 工厂注入，调用必传 `thread_id`。当前大纲作为本轮临时 system context 传给主 Agent，**不作为用户消息写入 checkpoint**。
  - 主 Agent 通过本地 tool 调用子 Agent `OutlineUpdateAgent` 产出新大纲文本；`POST /api/outline/chat/stream` 保持请求内逐 token 交互流式输出，产出新大纲时直接保存为新 `outline_version`（`source=ai`）并推送 `outline_saved` 事件，**默认不动 `project_character` 角色表**。
  - 信息不足需要确认 1–3 个关键创作方向时，主 Agent 可调用回合终结式 `ask_user` 工具（`backend/agents/ask_user.py`）生成结构化问答卡片（支持 2–6 个选项、单/多选、推荐项、自定义填写与跳过），通过 `ask_user` SSE 事件与 `done.ask_user` 透出，并编码在 checkpoint `ToolMessage` 中；`POST /api/outline/sessions/resolve` 刷新时自动恢复尚未回答的 `pending_ask`。用户提交 `ask_answers` 时，非跳过选项自动幂等沉淀为 `author_decision`（`state=accepted`）并立即注入本轮上下文，发送任意后续消息或跳过后 `pending_ask` 自动清空。
  - 支持完全人工编写/编辑/恢复/确认大纲版本（`POST/PUT /api/outline/projects/{id}/versions`、`POST /api/outline/versions/{id}/restore`、`POST /api/outline/versions/{id}/confirm`），人工保存记录 `source=manual`。
- **项目级角色基准与显式提取 Diff（`character_extraction` Job）**：
  - `project_character` 提升为项目级实体，与大纲版本解耦，支持完整人工 CRUD、归档与恢复启用；已被剧本分段引用的角色不允许硬删除（返回 `409 outline.character_in_use`），引导改为归档。
  - 用户点击“从大纲提取角色”按钮时，提交 `character_extraction` 后台 Job（`llm` 通道，`target_type="comic_project"`，`active_key="character_extraction:project:{project_id}"`），由 `OutlineCharacterAgent` 在无事务状态下提取并与现有角色对比，生成 `CharacterExtractionProposal(status=pending)`。
  - Diff 项按 `added` / `updated` / `unchanged` / `missing` 分类：新增/更新允许人工内联编辑与勾选应用，**大纲未提及的既有角色（`missing`）默认保留启用，仅在用户显式勾选后才归档**；人工点击“确认应用”或“丢弃”结束草案。
  - `OutlineCharacterAgent` 仍在结构化调用中区分角色、道具、场景与抽象设定（`OutlineEntityKind`），仅故事参与者进入提取草案。
- **输出语言控制与冻结**：
  - `POST /api/outline/chat/stream` 与 `POST /api/outline/projects/{id}/characters/extract` 均接收可选 `output_language`，解析为 `zh` 或 `en` 后通过 [`backend/prompts/output_language_protocol.json`](../../backend/prompts/output_language_protocol.json) 注入输出语言协议（严禁翻译 `character_key` 与枚举值）。
- **Prompt 文件**：`outline_conversation_prompt.md`、`outline_update_prompt.md`、`outline_character_prompt.md`、`output_language_protocol.json`（不得硬编码在 Python 中）。

讨论与假设本身不成稿。大纲对话和更新模板提醒模型区分被放弃与被采纳的方案，不以确定画风为成稿前提。人物提取区分有独立意志的主体和普通道具。用户已有的自定义系统提示词优先。

## 2. 两步分页脚本编排（Planning → Confirm → Writing / Supervisor）

核心文件：`backend/agents/script_planning_agent.py`、`page_script_writer_agent.py`、`script_supervisor_agent.py`、`backend/services/script_plan_service.py`、`backend/services/script_writing_service.py`、`backend/jobs/handlers/script_planning.py`、`backend/jobs/handlers/script_writing.py`、`backend/jobs/handlers/script_review.py`、`backend/api/serializers/scripts.py`。

- **剧本实体与两步分离**：
  - 一个项目可创建多份 `comic_script`（关联所选 `outline_version_id`、自定义 `title` 与 `total_pages`），彻底移除原 `SINGLE` 模式与 `section_plan` JSON 冗余真源。
  - **第 1 步（分段规划）**：可提交 AI 规划 Job（`POST /api/scripts/{id}/plan/generate`，`JobKind.SCRIPT_PLANNING`），也可全程人工编辑/新增分段、绑定项目固定场景 `project_scene`、调整分段角色造型与逐页 `planned_scene_id` + `plan_beat`（`PUT /api/scripts/{id}/plan`）。草稿保存支持空 `plan_beat`、可空 `planned_scene_id` 与局部页覆盖，并通过 `page_id` 优先匹配与临时页码偏移避免中段插页错位后续页脚本、规格与候选图；配套 `POST /api/scripts/{id}/plan/preview-impact` 只读预演删除页、过期脚本页、失效规格页与丢失角色绑定，保存响应同步返回 `impact_summary`。
  - **规划确认与解锁**：`POST /api/scripts/{id}/plan/confirm` 严格校验页码连续覆盖 `1..total_pages`、每段至少绑定 1 个场景、每页均填写非空 `planned_scene_id` 与 `plan_beat`（并在错误 `params` 中返回 `section_no` / `page_no`），确认后置 `plan_status=confirmed`、自动派生分段角色造型草稿 `OutfitVariant(DRAFT)`，同时解锁第 2 步写作与并行画面设定准备；如需修改结构可调用 `POST /api/scripts/{id}/plan/unlock` 解锁重编。
  - **第 2 步（页面脚本写作与复审）**：仅允许在 `plan_status=confirmed` 后执行。支持整本写未完成/未通过页、按所选分段写作、单页写作或仅重写 `plan_outdated=True` 页面（`POST /api/scripts/{id}/write`，`JobKind.SCRIPT_WRITING`，`outdated_only=True` 自动跳过已有正文的人工页并返回 `skipped_manual_page_nos`），以及只读复审（`POST /api/scripts/{id}/review`，`JobKind.SCRIPT_REVIEW`，全部语义规则关闭时跳过 LLM 配置依赖并执行本地 `structural` 复审）。另提供不依赖 LLM 的单页人工本地结构校验并直接通过接口（`POST /api/scripts/pages/{page_id}/approve-manual`）。
  - 同一 `comic_script` 下 `script_planning` / `script_writing` / `script_review` 按作用域互斥（且活跃期间禁止人工修改规划或脚本正文，返回 `409 script.edit_running` 并在 `params` 中携带 `active_job_id` / `active_job_kind` / `active_job_status`）；暂停统一走 `POST /api/jobs/{id}/suspend`，经 `ctx.cancel_token` 即时取消在途调用。
- **规划版本与 `plan_outdated` 追踪**：
  - 每次编辑某页规划（`planned_scene_id` 或 `plan_beat`）递增 `comic_page.plan_version`；写作或人工保存正文同步记录 `comic_page.script_plan_version = plan_version`。若解锁修改规划后旧页面尚未重写，`plan_outdated = (script_plan_version < plan_version)` 自动提示人工按需重写。
- **页面脚本撰写（`PageScriptWriterAgent`）**：
  - 只能引用当前 section 已绑定的 `scene_key` 和 `character_key`，不能新增或改写视觉设定；同时消费本页 `plan_beat` 与 `planned_scene_id`。
  - 每页是**同一空间、同一瞬间的完整画面**；允许动作与多人同时动作，不允许先后动作或混用动作前后状态。
  - 逐页输出 4 个核心正文结构化字段（`visual_description`、`composition`、`temporary_state`、`dialogue`，其中 `temporary_state` 允许空字符串）与 `scene_conditions`（`{time_of_day, weather, lighting, atmosphere}`）；完成后置为 `ComicPageStatus.SCRIPT_READY`。
- **结构校验与逐页事件同步**：
  - 单页初稿结构校验通过后，经短会话落库并写入 `job_event`（`kind=page`）；逐页审查完成即时落库并写入 `kind=review` / `kind=page` 事件；退回时仅把 AI 负责页的修改意见反馈给 Writer 重试当前 section。

### 修改与返工

- 分页规划按稳定页 ID 保存。带提示词、候选或出图任务的页必须显式保留，不能靠同号回填。原地删除这类页前端可以先预览影响，服务端在真正改写前再次校验。需要删减有历史的页时另建剧本。
- 编辑已有画面、对白、临时状态、构图、绑定或场景条件后，保留候选与原选图指针。页面重新进入脚本阶段。已通过且准备过期的页才提示重编。明确提交本页复审时，后端在入队前核对预期页面身份和规划版本。规划、写作、监督模板根据当前已有输入核对人物手部、随身物件和转场。

## 3. 角色一致性与固定场景约定

- **两层角色一致性**：
  - 项目级 `project_character`：保存固定样貌、身份、背景与视觉类型；默认发型/服装/配件/色彩是脚本分段阶段的默认值。
  - 分段级 `script_section_character`：归属 `script_section`，通过 `character_id -> project_character.id` 回溯项目基准，记录当前分段造型与分段临时变化/主要情绪（`temporary_changes`）。
- **项目级固定场景与逐页条件分离**：
  - `project_scene` 统一作为项目级固定地点实体（名称、地点类型、建筑、布局、材质、固定陈设、固有颜色、地标、空间关系、常用视角），名称与 `scene_key` 不含时段/天气/光照/氛围，跨剧本、跨分段共享复用。
  - Planning 接收项目中的 `project_scene` 列表；复用返回已有 `scene_key`，新地点由 Service 写入 `project_scene`；时段、天气、光照、氛围统一由每页 `scene_conditions` 记录。
- **页面绑定与人工编辑保护**：
  - `comic_page.scene_id -> project_scene.id` 与 `comic_page_character` 负责页面到场景和角色的绑定；HTTP 与 `job_event` 共用 `backend/api/serializers/scripts.py` 输出一致字段。
  - 人工编辑页面时记录 `comic_page.script_source = manual`，清空脚本后恢复为 `generated`；AI 写作遇到已有内容的 `manual` 页绝不覆盖（落库层以 `409 script.manual_page_protected` 兜底保护），仅送入结构校验与监督复审。
  - 人工编辑允许选择当前分段角色与本项目/本段场景；关联、条件与文本在同一事务保存，**不自动改写文本**，保存后置为待审查。

## 4. 并发调度、Jev 初筛与可配置监督规则

核心文件：`backend/decision_clients/jev.py`、`backend/services/script_review_rule_service.py`、`backend/agents/script_review_context.py`、`backend/services/jev_settings_service.py`。

- **并发与配额**：
  - 批量脚本生成按已锁定分段并发调度，段内 Writer 按页码串行；Agent 不能自行切换或回退到其他分段。
  - 生成与审查各自使用独立的分段并发名额（默认 10，范围 1–20）；阶段切换释放原名额，修订重新领取生成名额。已有脚本复审同样按分段并发，不调用 Writer。
  - 同次运行全部分段共享 **Jev 50** 与 **LLM 150** 个请求名额（LLM 通道使用滑动窗口 `AdaptiveConcurrencyController`，遇连续限流或高瞬态错误率自动降并发，冷却恢复）；每页 Jev 初筛完成后按需逐页并发调用 LLM。Writer 与 Supervisor 输入按“共享大纲与设定在前、逐页变动字段在后”排布，后台写稿/复审任务对多段或多页并发首请求启用 `PrefixCacheWarmupGate` 预热前缀缓存，并在 Job `result.llm_usage` 汇总缓存命中率。
- **Jev 决策服务与回退**：
  - 使用独立 SQLite 配置（`jev_config`，官方 `langchain-typesafe` `TypeSafeClassifier`），支持 Choice/Noul/Score 协议、严格答案校验、10 秒总超时与最多 1 次重试；清空 Key 同时禁用初筛。
  - 每页按启用的每条规则发起独立 Jev 请求（默认 8 条）；仅当全部返回 `pass` 且各条通过概率均达到阈值（默认 `0.98`，范围 `0–1`）时跳过 LLM。
  - 未通过、服务不可用、上下文缺失、超过 32,000 UTF-8 字节保护阈值（不截断）或响应非法，立即逐页回退 LLM 复审；LLM 保留完整大纲、规划和视觉设定，但仅对当前目标页返回结论。指定复审时可读取真实相邻页作为只读上下文。
  - 取消操作必须关闭运行中与排队中的调用。
- **运行内缓存与落库**：
  - 通过结论按“规范化业务输入 + 规则 + 提示词指纹”仅在本次运行内存缓存，修订时仅复审未通过页或输入变化的通过页；结果逐页即时落库，暂停/失败保留已通过页，**不把缓存或指纹写入数据库**。
- **可配置审查规则与逐规则协议**：
  - `Settings → Script review rules` 管理 Writer、Jev 与 LLM 监督共用的全局规则（内置 8 条可改文案/启停/恢复默认，可增删自定义规则），并可为每条规则配置 Jev 上下文类别（页面脚本始终必传；上下文选择仅影响 Jev，Writer 与 LLM 保留全量上下文）。
  - 同次运行所有 worker 共享不可变规则快照；全部规则关闭时跳过语义监督，记录审查来源为 `structural`。
  - 生产复审与只读试审共用逐规则协议：`pass`（有充分证据满足）、`blocked`（明确违规，须附 JSON Pointer、原文引用与最小修订建议）、`uncertain`（信息不足或歧义）。**只有 `blocked` 触发 Writer 修订**，纯文字优化或 `uncertain` 不触发重试。页面脚本 HTTP 响应（`/api/scripts/{id}/pages`、`/api/scripts/{id}/sections`）及审查事件在不新增数据库表的前提下，通过 `ScriptPageResponse.script_review_annotations` 只读透出最近未通过审查的逐规则 `blocked` 批注，人工编辑或新审查通过/结构失败后自动清空。
  - **全局提示词隔离与输出语言协议**：Supervisor 使用独立配置快照，**不注入模型的创意全局提示词**（其可配置任务提示词照常生效）；Writer 与其它生成调用保留全局提示词。批量/单页/续跑/复审及只读试审均支持可选 `output_language` 并冻结在 `job.params` 中（续跑省略该字段时优先沿用原批次上次冻结语言）；`ScriptPlanningAgent`、`PageScriptWriterAgent` 与 `ScriptSupervisorAgent` 统一在尾部注入目标语言协议，严格保留 `scene_key`、`character_keys` 与 `evidence.quote` 原文不翻译，监督回退文案与错误分隔符同步按本次输出语言本地化。
  - **只读试审**：读取未保存的规则表单与已保存的模型配置，不保存规则、不改写页面、不调用 Writer、不改变页面审查状态。
- **LangSmith Tracing（可选）**：
  - 仅由本地 `.env` 开启（`LANGSMITH_TRACING=true`），与 SQLite 中的 Jev Key 独立；链路结构为 `script_supervisor.review_section → script_supervisor.review_page → jev.evaluate → TypeSafeClassifier`，严禁把 Agent 对象、DB 回调或凭据写入 trace 输入。
- **Prompt 文件**：`script_planning_prompt.md`、`script_writer_prompt.md`、`script_supervisor_prompt.md` 及 `script_review_*.md / .json`、`jev_*.md / .json`。

## 作者确认与跨页交接

讨论和备选结局保留在完整会话中。作者采用、待定、放弃的记录分别保存，备选不作为约束注入。正文成稿按会话与请求标识去重，确认时冻结当时的决定和目标页数。分段写作读取前段摘要、近期完整页及下一段开场。定向复审以 `expected_pages` 对照页号、稳定页 ID 和规划修订。相邻页可跨段，只用于判断物件去向、手部动作和转场。手稿冲突时重新读取当前修订，保留本地内容。
