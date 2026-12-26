# 数据库模型与 Alembic 迁移规范

数据库入口位于 [`backend/db/`](../backend/db/)（由 [`backend/config.py`](../backend/config.py) 的 `Settings` 统一提供配置），默认连接锚定到仓库根目录的 `sqlite:///<repo>/data/comaic.sqlite3`（不依赖当前工作目录，可通过 `.env` 的 `DATABASE_URL` 覆盖）。SQLite 连接自动开启 `WAL`、`busy_timeout=5000` 与 `foreign_keys=ON`，并在触发 `SAVEPOINT`（`session.begin_nested()`）且尚未进入外层事务时显式开启 `BEGIN IMMEDIATE`，避免 `RELEASE SAVEPOINT` 提前落盘导致外层 `rollback()` 失效；API 层通过 `Depends(get_session)` / `Depends(get_session_factory)` 注入会话，后台代码通过 `session_scope()` 打开短会话。

## 1. 核心数据表分组总览

所有 ORM 模型定义在 [`backend/models/comic.py`](../backend/models/comic.py)，按业务域分组如下：

### 项目、会话、大纲与项目角色
- `comic_project`：项目标题与时间戳。**不保存**状态、总页数、prompt、大纲文本或 `thread_id`。
- `conversation_session`：通用业务会话，通过 `purpose` 区分场景，以 `thread_id` 关联 LangGraph Checkpointer 记忆。
- `outline_version`：大纲版本快照，支持 AI 对话生成或人工直接创建/编辑/恢复（含 `source: EntitySource`、`status: active/archived`、`confirmed_at`）。
- `project_character`：项目级角色基准设定（`project_id`、`character_key` 唯一、名称、身份、背景、固定样貌、默认造型、`visual_type`、`source`、`status: EntityLifecycleStatus`），与大纲版本解耦。
- `character_extraction_proposal`：显式从大纲提取角色后产生的待审 Diff 草案（`status: pending/applied/discarded`、`items: JSONType`），人工审阅编辑后一次性应用或丢弃。

### 两步分页脚本与分段设定
- `comic_script`：漫画剧本主实体（一个项目可建多份剧本，含 `outline_version_id`、`title`、`total_pages`、`user_requirement`、`plan_status: empty/draft/confirmed`、`plan_confirmed_at`）。
- `script_section`：故事节奏分段（`script_id`、`section_no`、`page_start`..`page_end`、`title`、`description`、`writing_status`、`error_code`）。
- `script_section_scene`：分段与项目固定场景 `project_scene` 的多对多关联表。
- `script_section_character`：分段级角色细化设定（归属 `script_section`，通过 `character_id -> project_character.id` 回溯项目基准，关联可选 `outfit_variant_id`，以 `temporary_changes` 记录分段临时变化与主要情绪）。
- `comic_page`：页面规划与结构化脚本（含规划层 `planned_scene_id`、`plan_beat`、`plan_version`，脚本层 `scene_id -> project_scene.id`、`scene_conditions` 与 4 个核心正文列 `visual_description`、`composition`、`temporary_state`、`dialogue`，以及 `script_source: generated/manual`、`script_plan_version`、页面状态、逐页审查状态与 `selected_image_id`）。
- `comic_page_character`：页面与 `script_character` 的多对多绑定表。

### 画面设定、对象存储与参考原图
- `stored_object`：统一对象存储元数据表（`key` 唯一键、`sha256`、`size`、`content_type`、`created_at`）。`comic_image`、`visual_asset`、`reference_image` 均通过 `object_id -> stored_object.id`（`ondelete="RESTRICT"`）引用对象，不再保存 `local_path`。
- `project_scene`：项目级固定场景统一实体（整合原脚本场景、场景视觉版本与场景目录：名称、`scene_key`、地点类型、固定环境细节、固有色彩、地标/空间关系/常用视角、`source` 与 `status: ApprovalStatus`）。
- `project_prop`：项目级固定物品实体（`prop_key`、名称、描述与 `status: ApprovalStatus`）。
- `outfit_variant`：角色服装造型版本（归属 `character_id -> project_character.id`，`DRAFT` / `APPROVED` / `ARCHIVED`；结构化数组字段均为 `JSONType`）。
- `visual_asset`：独立参考原图资产与元数据，采用强类型可空外键 `character_id` / `scene_id` / `prop_id` 搭配数据库 `CheckConstraint` 保证与 `entity_type`（`character` / `scene` / `prop`）严格对应（含 `outfit_variant_id`、`role`、`object_id`、SHA256、审批状态等）。
- `reference_prompt_cache`：参考图正向提示词缓存（强类型外键 `character_id` / `scene_id` / `prop_id` + `CheckConstraint` 与可选 `outfit_variant_id` 级联清理，按 `prompt_type`、`output_language` 与 `source_hash` 缓存 `prompts: JSONType` 各视角正向提示词）。
- `reference_generation_task` / `reference_generation_run` / `reference_image`：参考图生成任务（同样使用强类型 `character_id` / `scene_id` / `prop_id` + `CheckConstraint`）、逐次执行记录（含本次实际注入的 `negative_prompt` 审计记录）与候选原图。

### 生图准备（ImageSpec）
- `image_spec_compilation`：一次生图准备编译记录与来源 Hash（归属 `script_id`，含目标 `prompt_type`，`failed_pages` 为 `JSONType`，状态含 `pending` / `running` / `succeeded` / `failed` / `suspended`）。
- `page_shot_plan`：按 `(page_id, context_hash, prompt_type)` 缓存的镜头规划（`plan`，含选图元数据与该格式正向提示词）、按页视觉上下文（`context` / `context_hash`）与参考选图计划。
- `image_spec`：页面在某次编译或人工微调下的模型无关正向生图规格（`source: compiled/manual`、`prompt_type`、`spec`、`required_capabilities`、`warnings` 为 `JSONType`，含 `context_hash`，不保存负向词；同页不同 `prompt_type` 按需编译、独立共存，同页同类型保留 1 条当前有效规格）。
- `image_prompt_preset`：ShotPlanner 规则预设与全局统一 Negative Prompt 预设（生图提交时按工具 `prompt_type` 解析注入）。

### 漫画出图与旁路评测
- `image_generation_tool_preset`：生图工具配置（`capabilities`、`bindings`、`workflow`、`extra_body` 均为 `JSONType`；被任务/运行记录引用时 `DELETE` 返回 `409 image_generation.tool_in_use`）。
- `generation_task` / `generation_run`：出图批次状态（归属 `script_id`，`task_kind: batch/page`，含 `input_snapshot` 冻结快照与 `error_code` 稳定错误码）与逐候选溯源记录。
- `comic_image`：页面生成的候选图记录（`object_id`、seed、workflow、prompt、是否选中），追加保存不覆盖旧候选。
- `consistency_evaluation_config` / `consistency_evaluation_task` / `consistency_evaluation_track`：ViStoryBench 旁路评测参考值配置、任务（归属 `script_id`）与逐套组结果快照。

### 后台 Job 框架
- `background_job`（定义于 [`backend/jobs/models.py`](../backend/jobs/models.py)）：统一后台任务队列与租约状态表（含 `kind`、`lane`、`project_id`、`target_type`/`target_id`、`active_key`、`status`、`run_token`、`owner_id`、`lease_expires_at`、`cancel_requested`、`params`、`error_code`/`error_params`、`attempt`、`started_at`/`finished_at`）。处于 `queued`/`running` 时 `active_key` 默认为 `"{target_type}:{target_id}"`（同一目标承载多类任务时按作用域区分，如 `character_extraction:project:{id}`、`reference_prompt_batch:project:{id}`、`script_plan:script:{id}`、`script_write:script:{id}`、`image_spec_compile:script:{id}`），终态置 `NULL`；`params` 严禁写入 API Key。
- `job_event`（定义于 [`backend/jobs/models.py`](../backend/jobs/models.py)）：联合主键 `(job_id, seq)` 的可重放结构化事件表（`type`、`data`、`created_at`），仅存稳定错误码与结构化进度，与 locale 解耦；终态超过 7 天的 Job 事件会被定期清理。

### 全局配置
- `llm_config`：多组 LLM API 配置（含 `model_names`、`default_model`、`api_key` 及 `model_system_prompts` / `model_system_prompt_defaults`）。
- `jev_config`：独立的 Jev 决策服务连接、Key、开关与自动放行阈值配置。
- `app_settings`：全局并发数、`ai_output_language`（默认 `follow_ui`，支持 `follow_ui` / `zh` / `en`）、`system_prompts`（任务提示词覆盖）、`script_review_rules`（可配置脚本审查规则覆盖）。

## 2. 方言隔离、可移植类型、命名约定与外键策略

- **方言隔离规则**：
  - 业务代码（`api/`、`services/`、`repositories/`、`agents/`、`jobs/`）禁止直接 `import sqlite3`、使用 SQLite 专属 `text()` SQL、`json_extract` 或方言私有 upsert 语法；需要方言差异逻辑时集中在 `backend/db/` 或 Repository 内部隔离。
  - SQLite 专属设置（`journal_mode=WAL`、`busy_timeout=5000`、`foreign_keys=ON`、`check_same_thread=False` 及 `SAVEPOINT` 外层事务保护）仅在 `dialect == "sqlite"` 时挂载；PostgreSQL 等服务端关系库自动开启 `pool_pre_ping=True` 与连接池配置。
  - LangGraph Checkpointer 由 [`backend/db/checkpointer.py`](../backend/db/checkpointer.py) 工厂根据 `CHECKPOINT_DATABASE_URL`（默认与主库同目录的 `outline_agent_memory.sqlite3`）选择 `AsyncSqliteSaver` 或 PostgreSQL 实现，Agent 不硬编码路径。
- **统一约束命名约定**：[`backend/db/base.py`](../backend/db/base.py) 在 `MetaData` 中声明 `naming_convention`（`ix` / `uq` / `ck` / `fk` / `pk`），确保 SQLite、PostgreSQL 等方言生成的约束名一致，便于后续 `ALTER` 与回滚。
- **可移植 `JSONType`**：所有结构化 JSON 列统一使用 [`backend/db/types.py`](../backend/db/types.py) 的 `JSONType`（SQLite 用 `JSON`，PostgreSQL 自动切换为 `JSONB`），列命名不再带 `_json` 后缀。更新 JSON 字段时必须重新赋值（或 `deepcopy`），避免就地修改导致 SQLAlchemy 脏检查漏写。
- **显式外键 `ondelete` 策略**：每条 `ForeignKey` 必须明确声明 `CASCADE`（归属父级）、`SET NULL`（可选关联）或 `RESTRICT`（如 `stored_object.id` 与被引用中的 `image_generation_tool_preset.id`）。存在循环引用的可选外键（如 `comic_page.selected_image_id`）在 ORM 中使用 `use_alter=True` 与显式约束名，并在迁移脚本中于双方建表完成后通过 `batch_alter_table().create_foreign_key(...)` 显式补建、`downgrade()` 时先移除，确保 SQLite 与 PostgreSQL 均可合法执行且约束实际落库。
- **跨方言互斥键（`active_key`）**：`background_job.active_key` 使用普通 `UNIQUE` 列而非部分索引，活跃态填 `"{target_type}:{target_id}"`（或作用域键），终态置 `NULL`，在 SQLite、PostgreSQL 和 MySQL 下均可原生保证同目标单一活跃任务。
- **枚举与时间**：所有固定可选值统一放在 [`backend/models/enums.py`](../backend/models/enums.py)，ORM 使用 `native_enum=False` 持久化 `.value`；时间统一由 [`backend/models/time.py`](../backend/models/time.py) 与 `AwareUTCDateTime` 以 UTC ISO8601 字符串存储。

## 3. Alembic 建库与迁移策略

应用启动调用 `init_db()` 时，会通过 [`backend/migrations/bootstrap.py`](../backend/migrations/bootstrap.py) 自动执行 `alembic upgrade head`。

**当前项目处于正式发布前的打磨期，只维护单一干净的建库基线 `backend/migrations/versions/0001_initial.py`**（避免早期高频重构累积大量废弃增量脚本）；待进入正式发布后冻结 `0001_initial.py` 并切回顺序增量迁移。本机调试库如需保留系统设置，可将一次性导出/回填脚本放在 `.agent-dev-artifacts/`（不提交 Git）。

### 改动表结构时的必做步骤

1. **同步更新 `0001_initial.py`**：凡在 `backend/models/` 或 `backend/jobs/models.py` 新增/调整表、列、索引或约束，必须同步更新 `backend/migrations/versions/0001_initial.py`。
2. **遵循方言隔离与 SQLite Batch 变更**：[`backend/migrations/env.py`](../backend/migrations/env.py) 仅在 SQLite 下开启 `render_as_batch=True`（PostgreSQL 等标准关系库直接走 `ALTER TABLE`），并通过 `compare_type` 将 SQLite 的 `VARCHAR` 与 `sa.Enum` 视为兼容。涉及循环外键或约束变更时使用 `with op.batch_alter_table(...) as batch:`，禁止在迁移脚本中编写 SQLite 专属 SQL。
3. **验证建库、零差异与回滚路径**：
   - **空库建表与零差异**：指向 `.codex-artifacts/` 下全新库运行 `alembic upgrade head` 后执行 `alembic check`，必须零差异。
   - **回滚与重升**：验证 `alembic downgrade base` 再 `alembic upgrade head` 与 `alembic check` 全部通过。
   - **PostgreSQL 可选验证**：设置 `TEST_DATABASE_URL=postgresql+psycopg://...`（安装 `backend/requirements-optional.txt`）即可在 PostgreSQL 上执行完整 `pytest` 与迁移一致性验证。

### 常用检查命令

```powershell
# 查看当前 head 与历史（从仓库根目录）
alembic heads
alembic history

# 独立临时库执行升级、零差异校验、回滚与重升
$env:DATABASE_URL = "sqlite:///$(Resolve-Path .)\.codex-artifacts\alembic-check.sqlite3"
alembic upgrade head
alembic check
alembic downgrade base
alembic upgrade head
alembic check
```

## 绘制版的存储边界

`drawing_version.script_id` 指向共享剧本。`render_project_id` 和 `render_script_id` 各自唯一，用于隔离角色外观、画面设定、参考资产、编译和生成任务。`version_section` 与 `version_page` 按源主键建立稳定映射。一次脚本事务提交前同步所有相关投影。重排临时让出序号，避免互换页码时违反唯一约束。改变正文会增加来源修订并把已有选择标为待核对。实际选图与 `selection_revision` 位于各版本的绘制页，撤销与评测采用使用条件更新。

`author_decision` 关联会话和可选消息标识。`outline_version` 持久化目标页数、确认时采用的决定和生成请求标识。同一会话内的成稿请求标识唯一。`image_spec_compilation.page_results` 保存按页结果、原稿 ID、对照建议及参考清单。所有表和字段均在唯一建库基线中维护。

绘制版本从空库基线建表。运行时不识别旧结构、不补列，也不为历史剧本回填绘制版本。
