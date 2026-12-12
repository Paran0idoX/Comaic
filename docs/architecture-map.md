# 架构地图与代码导航

本文档帮助开发者和 AI Agent 快速定位模块归属、理解后台 Runtime，并区分“当前主流程”与“只读历史兼容边界”。

## 1. 仓库顶层结构

```text
Comaic/
├── backend/                  # FastAPI + LangChain + SQLAlchemy + Alembic
│   ├── main.py               # 应用入口：lifespan、异常中间件、路由挂载、/health
│   ├── config.py             # pydantic-settings 集中配置（不依赖 CWD）
│   ├── db/                   # ORM Base、方言隔离 Engine、get_session/session_scope 与 Checkpointer 工厂
│   ├── api/                  # FastAPI 路由（10 个模块）及 schemas/ Pydantic 模型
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
│   ├── src/                  # api / assets / components / composables / i18n / router / stores / utils / views
│   └── tests/                # Node 原生单测、mock_workspace_api.py 与 e2e/ 回归脚本
├── docs/                     # 面向开发与 AI Agent 的专题工程文档
├── workflows/                # 可选 ComfyUI workflow_api.json 示例与说明
├── third_party/vistorybench/ # 固定 commit 的 ViStoryBench submodule
├── data/                     # 本地 SQLite 与模型权重（已忽略，不提交）
├── outputs/                  # 本地生成图片（已忽略，不提交）
├── .codex-artifacts/         # 本地测试/E2E 临时产物（已忽略，不提交）
├── start.ps1 / start.py / start.sh
├── alembic.ini
├── AGENTS.md
└── README.md / README.zh-CN.md
```

## 2. 六大业务域代码地图

同一领域可能因演进存在历史命名（如 `visual_bible` 与 `reference_*`），新增或修改功能时按此表定位落点：

| 业务域 | 后端 API (`backend/api/`) | 核心 Service (`backend/services/`) | Repository (`backend/repositories/`) | Agent / Client | 前端 View & API |
| --- | --- | --- | --- | --- | --- |
| **项目管理** | `projects.py` | `project_service.py` | `comic_repository.py` | — | `ProjectListView.vue` / `api/projects.ts`、`stores/projectContext.ts` |
| **故事大纲与角色基准** | `outline.py` (`/api/outline`) | `outline_service.py` | `comic_repository.py` | `outline_agent.py`、`outline_update_agent.py`、`outline_character_agent.py` | `OutlineWorkspaceView.vue` / `api/outline.ts` |
| **分页脚本与监督审查** | `scripts.py` (`/api/scripts`, `/api/projects`) | `script_service.py`、`script_review_rule_service.py`、`task_runtime.py` | `comic_repository.py`、`script_review_rule_repository.py` | `script_planning_agent.py`、`page_script_writer_agent.py`、`script_supervisor_agent.py`、`script_review_context.py`、`decision_clients/jev.py` | `ScriptWorkspaceView.vue` / `api/scripts.ts` |
| **画面设定与参考原图** | `visual_bible.py` (`/api/visual-bible`)、`reference_images.py` (`/api/reference-images`)、`character_reference.py` (`/api/character-references`) | `visual_bible_service.py`、`reference_subject_service.py`、`reference_image_service.py`、`reference_catalog.py`、`reference_visual_profile_service.py`、`reference_visual_prompt_compiler.py`、`reference_prompt_service.py`、`reference_prompt_runtime.py`、`character_reference_service.py`、`character_reference_prompt_service.py`、`character_reference_runtime.py`、`reference_render_size.py` | `visual_bible_repository.py`、`reference_subject_repository.py`、`reference_visual_profile_repository.py`、`character_reference_repository.py` | `reference_visual_agent.py` | `VisualBibleWorkspaceView.vue` / `api/visualBible.ts`、`api/referenceImages.ts`、`api/characterReference.ts` |
| **生图准备 (ImageSpec & 选图)** | `image_specs.py` (`/api/image-specs`) | `image_spec_service.py`、`image_spec_compilers.py`、`reference_selection_service.py`、`reference_inputs.py` | `image_spec_repository.py` | `shot_planner_agent.py` | `ImageSpecWorkspaceView.vue` / `api/imageSpecs.ts` |
| **漫画出图与旁路评测** | `image_generation.py` (`/api/image-generation`)、`consistency_evaluation.py` (`/api/consistency-evaluations`) | `image_generation_service.py`、`renderer_backends.py`、`workflow_compiler.py`、`consistency_evaluation_service.py`、`consistency_evaluation_runtime.py` | `generation_repository.py`、`consistency_evaluation_repository.py` | `tools/comfyui_client.py`、`evaluation/` | `ImageGenerationWorkspaceView.vue` / `api/imageGeneration.ts`、`api/consistencyEvaluation.ts` |
| **系统设置（LLM / Jev / 提示词 / 规则）** | `settings.py` (`/api/settings`) | `settings_service.py`、`jev_settings_service.py`、`script_review_rule_service.py` | `comic_repository.py`、`jev_config_repository.py`、`script_review_rule_repository.py` | `llm_clients/factory.py`、`decision_clients/factory.py`、`utils/system_prompt_catalog.py` | `SettingsView.vue` / `api/settings.ts` |

### 容易混淆的模块分工说明

- `visual_bible_*`：承接画面设定工作台中的服装版本（`OutfitVariant`）、场景视觉版本（`SceneVisualVersion`）、历史画风及审批绑定逻辑。
- `reference_subject_*` / `reference_images` / `reference_catalog`：负责人物、场景、物品三类参考目录及独立原图素材管理、上传、互斥确认。
- `reference_visual_profile_*` / `reference_prompt_*`：负责参考图视觉摘要提取（cached visual summary）、逐视角编译与人工编辑流式/异步准备。
- `character_reference_*`：历史命名延续至今，承载参考图单次/批量生成任务及其后台执行队列（已覆盖人物与目录对象）。
- `reference_selection_service.py` & `reference_inputs.py`：负责生图准备阶段的确定性按页选图，以及出图阶段按工具容量裁减并冻结实际传输清单。

## 3. 应用生命周期与后台 Runtime

[`backend/main.py`](../backend/main.py) 的 FastAPI `lifespan` 按顺序初始化数据库并启停 4 个后台组件：

1. **`task_runtime` (`backend/services/task_runtime.py`)**：
   - 维护进程内 `running_task_registry`，覆盖 4 类任务：`script_generation_task`、`generation_task`、`consistency_evaluation_task`、`character_reference_generation_task`。
   - 启动心跳线程（默认每 5s 刷新注册表内任务 `heartbeat_at`）与僵尸扫描线程（每 5s 扫描，超时 15s 的 `running` 任务自动转为 `suspended`，不自动续跑）。
   - **硬规则**：Service 在任务进入 `running` 后必须注册，退出（完成/失败/暂停/generator 关闭）必须注销；心跳线程绝不能直接刷新数据库里所有 `running` 任务，否则重启后的僵尸任务会被误续命。
2. **`consistency_evaluation_runtime`**：后台执行旁路 ViStoryBench 评测队列。
3. **`character_reference_runtime`**：后台执行参考图单次/批量生成任务队列。
4. **`reference_prompt_runtime`**：管理参考图提示词准备运行状态，应用退出时停止。

### 并发与 SQLite 事务边界

- SQLite 写操作需保持短事务，**禁止把同一个 SQLAlchemy `Session` 跨线程或跨并发协程共享**，并发 worker 应各自打开独立短会话读写。
- 长任务（脚本生成、参考图生成、漫画出图）在启动/提交前先冻结所需配置、规则或输入快照，避免运行中被设置页改动破坏一致性。

## 4. 历史兼容边界清单（只读保留，禁止在新逻辑中继续扩展）

以下字段、模块或接口仅为兼容旧 SQLite 数据库与历史审计保留；新需求不得向其写入新语义或重新依赖它们：

| 历史对象 | 当前状态 | 约束 |
| --- | --- | --- |
| `scene_definition_version == 1` 的旧日夜场景与场景版本专用参考图 | 只读兼容 | 新脚本任务与新场景目录一律使用版本 2（固定地点 + 逐页 `scene_conditions`），不自动合并旧条目 |
| `StyleProfile` / `style_profile_id` / 风格参考图 | 历史审计 | 新生图准备与参考图生成不消费画风，也不让画风变更影响新来源 Hash |
| 历史 LoRA 资产 | 归档审计 | 新业务不创建、不提升、不绑定 LoRA；底模/LoRA/采样器留给 ComfyUI workflow 管理 |
| `ContinuityCompilation` / `ContinuityEvent` / `VisualStateSnapshot` | 表名与外键兼容 | 新准备按页直接构建确定性上下文，不再调用跨页事件提取 Agent 或重放状态机；新记录只存按页快照与空事件列表 |
| `GenerationMode` 及相关 API 模式参数 | 兼容保留 | 新准备与新出图走统一流程，旧模式参数不生效 |
| 人物“半身（half-body）”参考图用途 | 历史读取 | 半身仅作为 ShotPlan 镜头景别存在，不再生成、上传或新选用半身参考图资产 |
| 旧 `/gate` 评测门禁接口 | 兼容返回 | 仅返回是否每页已人工选图，`evaluation_required` 恒为 `false`，不读取评测分数 |
| `comic_page.image_prompt` 单一提示词字段 | 历史遗留 | 不再写入单一 `image_prompt`，统一产出三类 `image_spec` |
| `backend/prompts/ountline_system_prompt.md` | 拼写兼容 | 新代码统一使用 `outline_system_prompt.md` 及拆分后的大纲提示词 |
| `ScriptDeepAgent` / DeepAgents 编排、旧 `ImagePromptAgent` | 已移除 | 脚本由 Service 显式编排 Planning/Writer/Supervisor；生图提示词由 `image_spec_service.py` 确定性编译 |
