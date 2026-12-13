# 数据库模型与 Alembic 迁移规范

数据库入口位于 [`backend/db/`](../backend/db/)（由 [`backend/config.py`](../backend/config.py) 的 `Settings` 统一提供配置），默认连接锚定到仓库根目录的 `sqlite:///<repo>/data/comaic.sqlite3`（不依赖当前工作目录，可通过 `.env` 的 `DATABASE_URL` 覆盖）。SQLite 连接自动开启 `WAL`、`busy_timeout=5000` 与 `foreign_keys=ON`，并在触发 `SAVEPOINT`（`session.begin_nested()`）且尚未进入外层事务时显式开启 `BEGIN IMMEDIATE`，避免 `RELEASE SAVEPOINT` 提前落盘导致外层 `rollback()` 失效；API 层通过 `Depends(get_session)` / `Depends(get_session_factory)` 注入会话，后台代码通过 `session_scope()` 打开短会话。

## 1. 核心数据表分组总览

所有 ORM 模型定义在 [`backend/models/comic.py`](../backend/models/comic.py)，按业务域分组如下：

### 项目、会话与大纲
- `comic_project`：项目标题与时间戳。**不保存**状态、总页数、prompt、大纲文本或 `thread_id`。
- `conversation_session`：通用业务会话，通过 `purpose` 区分场景，以 `thread_id` 关联 LangGraph Checkpointer 记忆。
- `outline_version`：大纲版本快照，归属具体会话（每会话仅保留最近 5 个版本）。
- `outline_character`：大纲级角色基准设定（名称、身份、背景、固定样貌、禁止改写项及默认造型）。

### 分页脚本与分段设定
- `script_generation_task`：脚本生成任务（含 `status`、`mode`、`total_pages`、`section_plan`、`error_code`；已迁移至 `background_job` 的 `llm` 通道，不再保存 `heartbeat_at`）。
- `script_section`：故事节奏分段（页码范围、状态、错误信息）。
- `script_scene`：任务/批次级固定场景设定（只描述固定地点，通过 `reference_subject_id` 绑定目录场景）。
- `script_character`：分段级角色细化设定（归属 `script_section`，通过 `outline_character_id` 回溯大纲基准）。
- `comic_page`：页面结构化脚本（`summary`、`characters`、`clothing`、`scene`、`composition`、`character_action`、`dialogue`）、`scene_conditions`（`JSONType`）、`scene_id`、`script_source`（`generated` / `manual`，用于续跑保护人工编辑正文）、页面状态、逐页审查状态与 `selected_image_id`。
- `comic_page_character`：页面与 `script_character` 的多对多绑定表。

### 画面设定、对象存储与参考原图
- `stored_object`：统一对象存储元数据表（`key` 唯一键、`sha256`、`size`、`content_type`、`created_at`）。`comic_image`、`visual_asset`、`reference_image` 均通过 `object_id -> stored_object.id`（`ondelete="RESTRICT"`）引用对象，不再保存 `local_path`。
- `outfit_variant`：角色服装造型版本（`DRAFT` / `APPROVED` 等；结构化数组字段均为 `JSONType`）。
- `scene_visual_version`：场景视觉版本（只保留固定空间与固有色，不保存光照或临时物件状态；结构化字段均为 `JSONType`）。
- `reference_subject`：场景与物品的参考对象目录。
- `visual_asset`：独立参考原图资产与元数据（类别、用途、适用范围、`object_id`、SHA256、审批状态等）。
- `reference_visual_profile`：参考图缓存的视觉摘要（含 `output_language` 与 `data` 列；`data` 为 `JSONType`，历史行迁移默认 `en`）。
- `reference_generation_task` / `reference_generation_run` / `reference_image`：参考图单次/批量生成任务、逐次执行记录与候选原图（`reference_image.object_id` 非空；已迁移至 `background_job`，不再保存 `heartbeat_at`）。

### 生图准备（ImageSpec）
- `image_spec_compilation`：一次生图准备编译记录与来源 Hash（`failed_pages` 为 `JSONType`，状态含 `pending` / `running` / `succeeded` / `failed` / `suspended`；已迁移至 `background_job` 的 `llm` 通道）。
- `page_shot_plan`：每页共享的镜头规划（`plan`）、按页视觉上下文（`context` / `context_hash`）与参考选图计划。
- `image_spec`：页面在某次编译下的模型无关生图规格（`spec`、`required_capabilities`、`warnings` 为 `JSONType`，含 `context_hash`），每页分别存 `tag`、`natural_language`、`hybrid` 三条。
- `image_prompt_preset`：ShotPlanner 与 Negative Prompt 预设。

### 漫画出图与旁路评测
- `image_generation_tool_preset`：生图工具配置（`capabilities`、`bindings`、`workflow`、`extra_body` 均为 `JSONType`；被任务/运行记录引用时 `DELETE` 返回 `409 image_generation.tool_in_use`）。
- `generation_task` / `generation_run`：出图批次状态（含 `input_snapshot` 冻结快照与 `error_code` 稳定错误码；已迁移至 `background_job` 的 `render` 通道，不再保存 `heartbeat_at`）与逐候选溯源记录（`workflow`、`bindings`、`resolved_assets`、`degradations`、`applied_spec` 均为 `JSONType`）。
- `comic_image`：页面生成的候选图记录（`object_id`、seed、workflow、prompt、是否选中），追加保存不覆盖旧候选。
- `consistency_evaluation_config` / `consistency_evaluation_task` / `consistency_evaluation_track`：ViStoryBench 旁路评测参考值配置、任务与逐套组结果快照（`thresholds`、`manifest`、`progress`、`image_ids`、`metrics`、`details` 均为 `JSONType`；已迁移至 `background_job`，不再保存 `heartbeat_at`）。

### 后台 Job 框架
- `background_job`（定义于 [`backend/jobs/models.py`](../backend/jobs/models.py)）：统一后台任务队列与租约状态表（含 `kind`、`lane`、`project_id`、`target_type`/`target_id`、`active_key`、`status`、`run_token`、`owner_id`、`lease_expires_at`、`cancel_requested`、`params`、`error_code`/`error_params`、`attempt`、`started_at`/`finished_at`）。处于 `queued`/`running` 时 `active_key` 默认为 `"{target_type}:{target_id}"`（可按作用域覆写，如 `image_spec_compile:script_task:{task_id}`），终态置 `NULL`，借助普通 `UNIQUE` 约束在 SQLite/PostgreSQL/MySQL 上统一实现同目标活跃互斥；`params` 严禁写入 API Key。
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
- **显式外键 `ondelete` 策略**：每条 `ForeignKey` 必须明确声明 `CASCADE`（归属父级）、`SET NULL`（可选关联）或 `RESTRICT`（如 `stored_object.id` 与被引用中的 `image_generation_tool_preset.id`）。存在循环引用的可选外键（如 `comic_page.selected_image_id`、`script_scene.selected_visual_version_id`）在 ORM 中使用 `use_alter=True` 与显式约束名，并在迁移脚本中于双方建表完成后通过 `batch_alter_table().create_foreign_key(...)` 显式补建、`downgrade()` 时先移除，确保 SQLite 与 PostgreSQL 均可合法执行且约束实际落库。
- **跨方言互斥键（`active_key`）**：`background_job.active_key` 使用普通 `UNIQUE` 列而非部分索引，活跃态填 `"{target_type}:{target_id}"`（或作用域键），终态置 `NULL`，在 SQLite、PostgreSQL 和 MySQL 下均可原生保证同目标单一活跃任务。
- **枚举与时间**：所有固定可选值统一放在 [`backend/models/enums.py`](../backend/models/enums.py)，ORM 使用 `native_enum=False` 持久化 `.value`；时间统一由 [`backend/models/time.py`](../backend/models/time.py) 与 `AwareUTCDateTime` 以 UTC ISO8601 字符串存储。

## 3. Alembic 迁移规范与冻结基线

应用启动调用 `init_db()` 时，会通过 [`backend/migrations/bootstrap.py`](../backend/migrations/bootstrap.py) 自动执行 `alembic upgrade head`。

**`backend/migrations/versions/0001_initial.py` 已随架构重构收尾冻结为初始基线，禁止再直接修改该文件。** 后续表结构变更统一按顺序新增增量迁移脚本（当前已包含 `0002_gemini_provider_enum`、`0003_ai_output_language`）。

### 改动表结构时的必做步骤

1. **禁止只改 ORM 不写迁移**：凡在 `backend/models/` 或 `backend/jobs/models.py` 新增表、列、索引或修改约束，必须在 `backend/migrations/versions/` 新增顺序编号的增量迁移脚本（如 `0002_<short_topic>.py`），并设置 `down_revision` 指向当前 head。
2. **遵循方言隔离与 SQLite Batch 变更**：[`backend/migrations/env.py`](../backend/migrations/env.py) 仅在 SQLite 下开启 `render_as_batch=True`（PostgreSQL 等标准关系库直接走 `ALTER TABLE`），并通过 `compare_type` 将 SQLite 的 `VARCHAR` 与 `sa.Enum` 视为兼容。在 `upgrade()` / `downgrade()` 中涉及删除列、修改列类型或约束时，必须使用 `with op.batch_alter_table(...) as batch:`，禁止在迁移脚本中编写 SQLite 专属 SQL。
3. **保留历史数据语义**：数据回填或默认字段初始化应幂等，不破坏已有项目、已冻结快照或历史记录（例如新增字段优先 `nullable=True` 或显式给出安全默认值）。
4. **验证升级、零差异与回滚路径**：
   - **空库建表与零差异**：指向 `.codex-artifacts/` 下全新库运行 `alembic upgrade head` 后执行 `alembic check`，必须零差异。
   - **回滚与重升**：验证 `alembic downgrade base` 再 `alembic upgrade head` 与 `alembic check` 全部通过；增量迁移同时验证从上一个 revision 升级并保留既有数据。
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
