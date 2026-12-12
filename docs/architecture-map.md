# 架构地图与代码导航

本文档帮助开发者和 AI Agent 快速定位模块归属并理解后台 Runtime。

## 1. 仓库顶层结构

```text
Comaic/
├── backend/                  # FastAPI + LangChain + SQLAlchemy + Alembic
│   ├── main.py               # 应用入口：lifespan、异常中间件、路由挂载、/health
│   ├── config.py             # pydantic-settings 集中配置（不依赖 CWD）
│   ├── db/                   # ORM Base、方言隔离 Engine、JSONType、get_session/session_scope 与 Checkpointer 工厂
│   ├── storage/              # ObjectStore 协议、Local/InMemory 实现、ImageIngestService 与孤儿 GC
│   ├── jobs/                 # 统一后台 Job 框架：BackgroundJob/JobEvent、LaneRunner、EventNotifier、租约对账与 handlers/
│   ├── api/                  # FastAPI 路由（12 个模块，含 jobs.py、objects.py）及 schemas/ Pydantic 模型
│   ├── agents/               # 单一智能任务 Agent 与 structured_output 重试封装
│   ├── services/             # 业务编排、状态流转、编译器与后台 Runtime
│   ├── repositories/         # 数据库 CRUD（不调 LLM / ComfyUI）
│   ├── models/               # SQLAlchemy ORM、枚举、时间工具、数据库初始化
│   ├── migrations/           # Alembic 环境、启动自动升级 bootstrap 与 versions/
│   ├── llm_clients/          # LangChain Chat 模型工厂与全局提示词注入
│   ├── decision_clients/     # 决策模型客户端（Jev / TypeSafe）
│   ├── tools/                # 外部系统封装（如 ComfyUI HTTP API）
│   ├── evaluation/           # ViStoryBench 旁路一致性评测运行时与指标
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

## 2. 六大业务域代码地图

新增或修改功能时按此表定位落点：

| 业务域 | 后端 API (`backend/api/`) | 核心 Service (`backend/services/`) | Repository (`backend/repositories/`) | Agent / Client | 前端 View & API |
| --- | --- | --- | --- | --- | --- |
| **项目管理** | `projects.py` | `project_service.py` | `comic_repository.py` | — | `ProjectListView.vue` / `api/projects.ts`、`stores/projectContext.ts` |
| **故事大纲与角色基准** | `outline.py` (`/api/outline`) | `outline_service.py` | `comic_repository.py` | `outline_agent.py`、`outline_update_agent.py`、`outline_character_agent.py` | `OutlineWorkspaceView.vue` / `api/outline.ts` |
| **分页脚本与监督审查** | `scripts.py` (`/api/scripts`, `/api/projects`)、`serializers/scripts.py` | `script_service.py`、`script_review_rule_service.py`、`jobs/handlers/script_generation.py`、`jobs/handlers/script_review.py` | `comic_repository.py`、`script_review_rule_repository.py` | `script_planning_agent.py`、`page_script_writer_agent.py`、`script_supervisor_agent.py`、`script_review_context.py`、`decision_clients/jev.py` | `ScriptWorkspaceView.vue` / `api/scripts.ts`、`runs/scriptGeneration.ts` |
| **画面设定与参考原图** | `visual_settings.py` (`/api/visual-settings`)、`references.py` (`/api/references`) | `visual_settings_service.py`、`references/`（`catalog.py`、`prompt_compiler.py`、`profiles.py`、`selection.py`、`generation_service.py`）、`reference_prompt_service.py`、`reference_prompt_runtime.py`、`reference_render_size.py`、`jobs/handlers/reference_generation.py` | `visual_settings_repository.py`、`reference_subject_repository.py`、`reference_visual_profile_repository.py`、`reference_generation_repository.py` | `reference_visual_agent.py` | `VisualSettingsWorkspaceView.vue` / `api/visualSettings.ts`、`api/references.ts` |
| **生图准备 (ImageSpec & 选图)** | `image_specs.py` (`/api/image-specs`) | `image_spec_service.py`、`image_spec_compilers.py`、`references/selection.py`、`reference_inputs.py`、`jobs/handlers/image_spec_compile.py` | `image_spec_repository.py` | `shot_planner_agent.py` | `ImageSpecWorkspaceView.vue` / `api/imageSpecs.ts`、`runs/imageSpecCompile.ts` |
| **漫画出图与旁路评测** | `image_generation.py` (`/api/image-generation`)、`consistency_evaluation.py` (`/api/consistency-evaluations`) | `image_generation_service.py`、`renderer_backends.py`、`workflow_compiler.py`、`consistency_evaluation_service.py`、`jobs/handlers/image_generation.py`、`jobs/handlers/consistency_evaluation.py` | `generation_repository.py`、`consistency_evaluation_repository.py` | `tools/comfyui_client.py`、`evaluation/` | `ImageGenerationWorkspaceView.vue` / `api/imageGeneration.ts`、`api/consistencyEvaluation.ts`、`runs/imageGeneration.ts`、`runs/consistencyEvaluation.ts` |
| **后台 Job 框架** | `jobs.py` (`/api/jobs`) | `jobs/runner.py`、`jobs/context.py`、`jobs/notifier.py`、`jobs/registry.py`、`jobs/handlers/` | `jobs/repository.py` | — | `api/jobs.ts`、`stores/jobs.ts`、`composables/useJob.ts`、`runs/*` |
| **对象存储与二进制访问** | `objects.py` (`/api/objects`) | `storage/ingest.py`、`storage/gc.py` | — | `storage/` (`LocalObjectStore` / `InMemoryObjectStore`) | `object_url` (`/api/objects/{id}/content`) |
| **系统设置（LLM / Jev / 提示词 / 规则）** | `settings.py` (`/api/settings`) | `settings_service.py`、`jev_settings_service.py`、`script_review_rule_service.py` | `comic_repository.py`、`jev_config_repository.py`、`script_review_rule_repository.py` | `llm_clients/factory.py`、`decision_clients/factory.py`、`utils/system_prompt_catalog.py` | `SettingsView.vue` / `api/settings.ts` |

### 容易混淆的模块分工说明

- `visual_settings_*`：承接画面设定工作台中的服装版本（`OutfitVariant`）、场景视觉版本（`SceneVisualVersion`）及审批绑定逻辑。
- `services/references/catalog.py` & `reference_subject_repository.py`：负责人物、场景、物品三类参考目录及独立原图素材管理、上传、互斥确认。
- `services/references/profiles.py` & `prompt_compiler.py` & `reference_prompt_runtime.py`：负责参考图视觉摘要提取（cached visual summary）、逐视角编译与人工编辑流式/异步准备。
- `services/references/generation_service.py` & `jobs/handlers/reference_generation.py`：承载参考图单次/批量生成任务及经 `render` 通道调度的后台执行流程（覆盖人物与目录对象）。
- `services/references/selection.py` & `reference_inputs.py`：负责生图准备阶段的确定性按页选图，以及出图阶段按工具容量裁减并冻结实际传输清单。

## 3. 应用生命周期与后台 Runtime

[`backend/main.py`](../backend/main.py) 的 FastAPI `lifespan` 按顺序初始化数据库并启停 2 个后台组件：

1. **`JobRuntime` (`backend/jobs/runner.py`)**：
   - 统一后台任务执行框架，数据库表 `background_job` / `job_event` 为队列、互斥锁（`active_key` 唯一约束）与事件流的唯一事实源。
   - 按资源通道隔离运行 3 个 `LaneRunner`（每条 lane 独立后台线程 + 长驻事件循环）：`llm`（默认并发 2）、`render`（默认并发 1）、`eval`（默认并发 1）；通过条件 `UPDATE` + `run_token` 原子认领任务，提交后进程内即时唤醒并每 2s 兜底轮询。
   - 执行中每 10s 续租（租约 30s）并检查跨实例 `cancel_requested`；独立对账线程每 15s 把租约过期的 `running` 任务转为 `suspended`（`error_code=job.interrupted`）并调用 `handler.reconcile_interrupted()`，不自动续跑；定时清理终态超过 7 天的 `job_event`。
   - 进程内取消通过 `ctx.cancel_token` 即时置位；SSE 订阅通过 `EventNotifier` 跨线程唤醒并支持 `Last-Event-ID` 断线重放。
   - 当前已迁移接入：`reference_generation`（`render` 通道）、`consistency_evaluation`（`eval` 通道，支持 `asyncio.create_subprocess_exec` 终止评测子进程）、`image_spec_compile`（`llm` 通道，并发规划与短会话落库解耦）、`image_generation`（`render` 通道）、`script_generation` 与 `script_review`（`llm` 通道，共用 `script_generation_task` 的 `active_key` 互斥，旧 `task_runtime.py` 已移除）。
2. **`reference_prompt_runtime`**（待阶段 8 迁移完成后删除）：管理参考图提示词准备运行状态，应用退出时停止。

### 并发与 SQLite 事务边界

- SQLite 写操作需保持短事务，**禁止把同一个 SQLAlchemy `Session` 跨线程或跨并发协程共享**，并发 worker 应各自打开独立短会话读写。
- 长任务（脚本生成、参考图生成、漫画出图）在启动/提交前先冻结所需配置、规则或输入快照，避免运行中被设置页改动破坏一致性。
