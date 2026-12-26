# 架构地图与代码导航

本文档帮助开发者和 AI Agent 快速定位模块归属，并理解统一后台 Job 框架的生命周期。

## 1. 仓库顶层结构

```text
Comaic/
├── backend/                  # FastAPI + LangChain + SQLAlchemy + Alembic
│   ├── main.py               # 应用入口：lifespan（初始化库 + 启停 JobRuntime）、异常中间件、路由挂载、/health
│   ├── config.py             # pydantic-settings 集中配置（不依赖 CWD）
│   ├── db/                   # ORM Base、方言隔离 Engine、JSONType、get_session/session_scope 与 Checkpointer 工厂
│   ├── storage/              # ObjectStore 协议、Local/InMemory 实现、ImageIngestService 与孤儿 GC
│   ├── jobs/                 # 统一后台 Job 框架：BackgroundJob/JobEvent、LaneRunner、EventNotifier、租约对账与 handlers/
│   ├── api/                  # FastAPI 路由（12 个模块，含 jobs.py、objects.py）、schemas/ 与 serializers/
│   ├── agents/               # 单一智能任务 Agent 与 structured_output 重试封装
│   ├── services/             # 业务编排、状态流转、编译器与参考图子包（services/references/）
│   ├── repositories/         # 数据库 CRUD（不调 LLM / ComfyUI）
│   ├── models/               # SQLAlchemy ORM、枚举、时间工具与结构化 Schema
│   ├── migrations/           # Alembic 环境、启动自动升级 bootstrap 与单一干净建库基线 versions/0001_initial.py
│   ├── llm_clients/          # LangChain Chat 模型工厂、全局提示词与 Anthropic 缓存断点注入、用量/预热、错误分级退避与自适应并发
│   ├── decision_clients/     # 决策模型客户端（Jev / TypeSafe）
│   ├── tools/                # 外部系统封装（如 ComfyUI HTTP API）
│   ├── evaluation/           # ViStoryBench 旁路一致性评测运行时、子进程探测与指标
│   ├── prompts/              # Markdown/JSON Prompt 与协议模板
│   ├── i18n/ & locales/      # 后端稳定错误码与 Babel/gettext 多语言文案
│   ├── utils/                # PromptLoader、SystemPrompt 白名单等公共工具
│   └── tests/                # pytest 自动化测试、fixtures 与显式实测脚本
├── frontend/                 # Vue 3 + Vite + Element Plus + Pinia + vue-i18n
│   ├── src/                  # api / assets / components / composables / i18n / router / runs / stores / utils / views
│   └── tests/                # Node 原生单测、mock_workspace_api.py 与 e2e/ 回归脚本
├── docs/                     # 面向开发与 AI Agent 的专题工程文档
├── workflows/                # 可选 ComfyUI workflow_api.json 示例与说明
├── third_party/vistorybench/ # 固定 commit 的 ViStoryBench submodule
├── data/                     # 本地 SQLite、对象存储（data/objects/）、工作目录（data/work/）与模型权重（已忽略，不提交）
├── .codex-artifacts/         # 本地测试/E2E 临时产物（已忽略，不提交）
├── start.ps1 / start.py / start.sh
├── alembic.ini
├── AGENTS.md
└── README.md / README.zh-CN.md
```

## 2. 业务域代码地图

新增或修改功能时按此表定位落点：

| 业务域 | 后端 API (`backend/api/`) | 核心 Service / Handler | Repository (`backend/repositories/`) | Agent / Client | 前端 View / Store / API |
| --- | --- | --- | --- | --- | --- |
| **项目管理** | `projects.py` | `project_service.py` | `comic_repository.py` | — | `TopBar.vue` / `api/projects.ts`、`stores/projectContext.ts` |
| **故事大纲与项目角色基准** | `outline.py` (`/api/outline`)、`serializers/outline.py` | `outline_service.py`、`jobs/handlers/character_extraction.py` | `comic_repository.py` | `outline_agent.py`、`outline_update_agent.py`、`outline_character_agent.py` | `OutlineWorkspaceView.vue`、`OutlinePanel.vue`、`ProjectCharacterDialog.vue`、`CharacterExtractionDiffDrawer.vue` / `api/outline.ts`、`api/sse.ts`、`runs/characterExtraction.ts` |
| **两步分页脚本与监督审查** | `scripts.py` (`/api/scripts`, `/api/projects`)、`serializers/scripts.py` | `script_plan_service.py`、`script_writing_service.py`、`script_review_rule_service.py`、`jobs/handlers/script_planning.py`、`jobs/handlers/script_writing.py`、`jobs/handlers/script_review.py` | `comic_repository.py`、`script_review_rule_repository.py` | `script_planning_agent.py`、`page_script_writer_agent.py`、`script_supervisor_agent.py`、`script_review_context.py`、`decision_clients/jev.py` | `ScriptWorkspaceView.vue`、`ScriptPlanStep.vue`、`ScriptWritingStep.vue`、`ScriptCreateDialog.vue` / `api/scripts.ts`、`runs/scriptPlanning.ts`、`runs/scriptWriting.ts` |
| **画面设定与参考原图** | `visual_settings.py` (`/api/visual-settings`)、`references.py` (`/api/references`) | `visual_settings_service.py`、`services/references/`（`catalog.py`、`profiles.py`、`selection.py`、`generation_service.py`）、`reference_prompt_service.py`、`reference_render_size.py`、`negative_prompt_resolver.py`、`jobs/handlers/reference_generation.py`、`jobs/handlers/reference_prompt_batch.py` | `visual_settings_repository.py`、`reference_prompt_cache_repository.py`、`reference_generation_repository.py` | `reference_prompt_agent.py` | `VisualSettingsWorkspaceView.vue`、`ReferenceBatchGenerator.vue` / `api/visualSettings.ts`、`api/references.ts`、`runs/referenceGeneration.ts`、`runs/referencePromptBatch.ts` |
| **生图准备 (ImageSpec & 选图)** | `image_specs.py` (`/api/image-specs`) | `image_spec_service.py`、`image_spec_compilers.py`、`services/references/selection.py`、`reference_inputs.py`、`jobs/handlers/image_spec_compile.py` | `image_spec_repository.py` | `shot_planner_agent.py` | `ImageSpecWorkspaceView.vue`、`ImageSpecEditorDrawer.vue` / `api/imageSpecs.ts`、`runs/imageSpecCompile.ts` |
| **漫画出图与旁路评测** | `image_generation.py` (`/api/image-generation`)、`consistency_evaluation.py` (`/api/consistency-evaluations`) | `image_generation_service.py`、`negative_prompt_resolver.py`、`renderer_backends.py`、`workflow_compiler.py`、`consistency_evaluation_service.py`、`jobs/handlers/image_generation.py`、`jobs/handlers/consistency_evaluation.py` | `generation_repository.py`、`consistency_evaluation_repository.py` | `tools/comfyui_client.py`、`evaluation/` | `ImageGenerationWorkspaceView.vue` / `api/imageGeneration.ts`、`api/consistencyEvaluation.ts`、`runs/imageGeneration.ts`、`runs/consistencyEvaluation.ts` |
| **后台 Job 框架** | `jobs.py` (`/api/jobs`) | `jobs/runner.py`、`jobs/context.py`、`jobs/notifier.py`、`jobs/registry.py`、`jobs/handlers/` | `jobs/repository.py` | — | `api/jobs.ts`、`stores/jobs.ts`、`stores/activityCenter.ts`、`composables/useJob.ts`、`runs/*` |
| **对象存储与二进制访问** | `objects.py` (`/api/objects`) | `storage/ingest.py`、`storage/gc.py` | — | `storage/` (`LocalObjectStore` / `InMemoryObjectStore`) | `object_url` (`/api/objects/{id}/content`) |
| **系统设置（LLM / Jev / 提示词 / 规则）** | `settings.py` (`/api/settings`) | `settings_service.py`、`jev_settings_service.py`、`script_review_rule_service.py` | `comic_repository.py`、`jev_config_repository.py`、`script_review_rule_repository.py` | `llm_clients/factory.py`、`decision_clients/factory.py`、`utils/system_prompt_catalog.py` | `SettingsView.vue` / `api/settings.ts` |

## 3. 应用生命周期与统一后台 Job 框架

[`backend/main.py`](../backend/main.py) 的 FastAPI `lifespan` 启动时依次调用 `apply_tracing_env()`、`init_db()` 并启停唯一的后台执行框架 **`JobRuntime` (`backend/jobs/runner.py`)**：

- **数据库即队列与事件源**：`background_job` 与 `job_event` 保存任务队列、目标互斥键（`active_key` 普通 `UNIQUE` 约束，终态置 `NULL`）、租约与可重放事件流，无内存队列，重启不丢失 `queued` 任务。
- **三条资源隔离通道（`LaneRunner`）**：每条 lane 运行 1 个独立后台线程 + 1 个长驻 asyncio 事件循环，通过条件 `UPDATE` + `run_token` 原子认领本 lane 最早的 `queued` 任务；提交后即时进程内唤醒，另每 2s 兜底轮询：
  - `llm`（默认并发 2，可由 `JOB_LANE_LLM_CONCURRENCY` 配置）：`character_extraction`、`script_planning`、`script_writing`、`script_review`、`image_spec_compile`、`reference_prompt_batch`
  - `render`（默认并发 1，可由 `JOB_LANE_RENDER_CONCURRENCY` 配置）：`image_generation`、`reference_generation`
  - `eval`（默认并发 1，可由 `JOB_LANE_EVAL_CONCURRENCY` 配置）：`consistency_evaluation`（子进程执行，支持暂停立即终止）
- **租约、围栏与对账**：运行中每 10s 续租一次（租约 30s）并检查跨实例 `cancel_requested`；独立对账线程每 15s 将租约过期的 `running` 任务转为 `suspended`（`error_code=job.interrupted`）并调用 `handler.reconcile_interrupted()`，**不自动续跑**；写库与追加事件均经 `run_token` 租约校验（`ctx.db_if_lease_active()`），阻止失租 worker 覆写数据。终态超过 7 天的 `job_event` 定期清理。
- **协作取消与可重放订阅**：`POST /api/jobs/{id}/suspend` 立即置位进程内 `ctx.cancel_token`（`queued` 直接转 `suspended`）；`GET /api/jobs/{id}/events` 通过 `EventNotifier` 跨线程唤醒并支持 `Last-Event-ID` 断线续传。

### 并发与短会话事务边界

- **禁止跨线程或跨并发协程共享 SQLAlchemy `Session`**：API 层使用 `Depends(get_session)` / `Depends(get_session_factory)`，后台 handler 与并发 worker 一律经 `ctx.db()` / `ctx.db_if_lease_active()` 或 `session_scope()` 在工作线程中打开短会话，并在外部 LLM / 生图调用前释放连接。
- 长任务在提交事务中冻结所需的配置、规则或输入快照（严禁写入 API Key），避免运行期间受设置页变更影响。

## 共享剧本与绘制版本

- `api/author_decisions.py` 处理会话决定、原话定位和大纲目标页数。`OutlineService` 在模型调用前读取采用记录。
- `api/drawings.py` 校验作者资源和绘制版资源，`services/drawing_service.py` 处理版本、画风和最终提示词组合。`repositories/drawing_repository.py` 负责创建与同步。作者项目的剧本是剧情、对白、页序和复审的唯一编辑入口。
- `DrawingPicker.vue` 作为无头协调器同步 `stores/drawingScope.ts`，并由 03/04/05 工作台上下文栏中的 `DrawingVersionSelector.vue` 提供一致的画风版本下拉菜单。`api/http.ts` 根据选定版本绑定资源，切换时取消旧请求。`AppShell` 等版本可用再挂载绘制页。
- 项目列表只展示作者项目。绘制版使用独立的内部项目和剧本承载原有外键，数据库内保留稳定页映射。任务 DTO 提供作者项目、剧本及绘制版定位，后台执行仍使用冻结资源。
