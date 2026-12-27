# 前端架构与前后端契约

## 1. 前端目录与状态架构

前端位于 `frontend/`，技术栈为 **Vue 3 + TypeScript + Vite + Element Plus + Pinia + vue-i18n**。

```text
frontend/src/
├── api/          # http.ts 统一 HTTP 请求、sse.ts 统一 POST-SSE（仅大纲交互流）、jobs.ts 后台任务契约、按业务域拆分的客户端与 errors.ts
├── assets/styles/# tokens.css（唯一变量源）、element-overrides.css（Element Plus 映射与无障碍焦点）、surfaces.css（纸面/页码签/计数胶囊/动效降级）
├── components/   # 外壳 AppShell/SidebarNav/TopBar/ProjectManagerDialog/ReturnToWorkspaceBar、后台任务组件 jobs/*、共享工作台组件 workspace/* 与各域抽屉/子组件
├── composables/  # 复用组合式函数（useJob.ts 后台 Job 订阅、usePromptLanguage.ts、useUnsavedGuard.ts 未保存拦截）
├── i18n/         # messages.ts 中英文 UI 文案、vue-i18n 复数管道与进度时间线文案
├── router/       # index.ts 路由定义（/outline /scripts /visual-settings /image-specs /image-generation /settings）
├── runs/         # 后台 Job 事件流的纯函数 reducer（types.ts、characterExtraction.ts、scriptPlanning.ts、scriptWriting.ts、referenceGeneration.ts、referencePromptBatch.ts、consistencyEvaluation.ts、imageSpecCompile.ts、imageGeneration.ts）
├── stores/       # Pinia 全局状态（projectContext.ts 当前项目与按项目记忆的 script_id、appSettings.ts 全局运行设置缓存、jobs.ts 后台 Job 注册表、activityCenter.ts 派生任务中心）
├── utils/        # datetime.ts 时区格式化、workspaceActivity.ts 活动路由与状态归一化、comfyWorkflowParser.ts 通用 ComfyUI 图解析与工具能力辅助
└── views/        # 6 大工作台视图（Outline / Script / VisualSettings / ImageSpec / ImageGeneration / Settings）
```

### 前端核心约定

- **统一 HTTP 客户端与唯一 POST-SSE 客户端**：
  - [`frontend/src/api/http.ts`](../frontend/src/api/http.ts) 提供统一的 `request<T>`（支持查询参数拼接、204/空响应、`FormData` 自动跳过 `Content-Type`、`AbortSignal` 透传、语言头注入与稳定错误码解析），禁止在各业务 `api/*.ts` 中重复编写 `request` 封装。
  - [`frontend/src/api/sse.ts`](../frontend/src/api/sse.ts) 是前端唯一的 POST-SSE 解析器（支持 `AbortSignal`、CRLF/多字节分片边界、跳过心跳注释帧与 JSON 错误解析），**仅用于交互式逐 token 的 `/api/outline/chat/stream`**；其余所有长任务全部走原生 `EventSource` 订阅 `/api/jobs/{id}/events`。
- **后台 Job 注册表与引用计数订阅（[`frontend/src/stores/jobs.ts`](../frontend/src/stores/jobs.ts)、[`frontend/src/composables/useJob.ts`](../frontend/src/composables/useJob.ts)）**：
  - 以 `jobId` 为键缓存 `BackgroundJob` 快照与按 `seq` 排序的已收事件，通过引用计数共享原生 `EventSource`；引用归零关闭连接但保留 `lastSeq` 缓冲，再次进入页面自动携带 `?last_event_id=<lastSeq>` 续传，断网重连不丢事件。限制同时打开的 `EventSource` 并发上限为 `MAX_CONCURRENT_STREAMS = 3`（`running` 任务优先建立连接，`queued` 排队补位），防止 HTTP/1.1 同源 6 连接上限被长连接占满而阻塞普通 `fetch()` 请求。
  - 应用启动、窗口获焦及切换项目时（[`frontend/src/components/layout/TopBar.vue`](../frontend/src/components/layout/TopBar.vue)）自动调用 `GET /api/jobs?active=true` 找回运行中任务，并对离页期间结束的任务拉取终态。
  - [`frontend/src/stores/activityCenter.ts`](../frontend/src/stores/activityCenter.ts) 由 `stores/jobs` 实时派生并与本地元数据快照合并（覆盖全部 9 类后台 `JobKind`）；所有工作台统一使用 [`frontend/src/utils/workspaceActivity.ts`](../frontend/src/utils/workspaceActivity.ts) 的 `normalizeActivityStatus()`，禁止在视图中重复定义状态归一化函数。
  - 视图侧通过 `useJob(targetType, targetId, { kind })` / `useTargetJobWatchers()` 搭配 `frontend/src/runs/*.ts` 纯函数 reducer 消费事件（支持按 `kind` 隔离共享同一 `target_type` 的多类 Job，如 `comic_project` 下的 `character_extraction` 与 `reference_prompt_batch`、`comic_script` 下的 `script_planning` 与 `script_writing`/`script_review`；刷新或切页后自动恢复进度与终态）。
- **设计体系与三层样式（[`DESIGN.md`](../DESIGN.md)）**：
  - `frontend/src/main.ts` 按序加载 `tokens.css` → `element-overrides.css` → `surfaces.css`（已移除 `global.css` 与历史 `--color-*` 别名），采用浅色冷蓝灰侧栏（`#EEF2F8`）、纯纸面边框、最多 3 处渐变预算、`clip-path` 整轨定锚渐变进度条（`JobProgressBar.vue`）、`tabular-nums` 等宽数字、4 档响应式断点（`wide >=1440`、`desktop 1024-1439`、`tablet 768-1023`、`mobile <768`），并禁用系统 Emoji 与普通计数场景的红色 `el-badge`。
- **外壳与共享业务组件**：
  - `TopBar.vue` 展示页面唯一 `<h1>`、纯净项目切换（新建/重命名/删除收拢至独立 `ProjectManagerDialog.vue`；在 `/settings` 隐藏项目下拉并显示全局作用域胶囊）、后台任务聚合胶囊（点击打开 `JobActivityDrawer.vue`，无 5 秒定时轮询）和语言切换；`SettingsView.vue` 采用吸顶水平 5 项分段导航（`api` / `image-tools` / `prompts` / `review-rules` / `evaluation`，非阻塞 CSS 入场动效避免 `Transition mode="out-in"` 切页卡死；`提示词编写建议` 置于 `prompts` 面板内，`脚本与监督` 拆分为两个独立 `.sheet` 卡片；其中 `image-tools` 页同时挂载 `NegativePromptPresetManager.vue` 管理全局负向词预设，支持 `#negative-presets` / `section=negative-presets` 自动切换滚动与高亮；`ImageToolManager.vue` 通过 `comfyWorkflowParser.ts` 自动从 ComfyUI 工作流图结构推导正向/负向/ZeroOut、种子、宽高及 `LoadImage` 参考图槽位并支持调用 `POST /api/image-generation/tools/check-comfyui` 预检节点；`SystemPromptManager.vue` / `SystemPromptEditor.vue` 支持已自定义计数筛选与行级默认模板 Diff 对比）、卡片独立保存配合 `useUnsavedGuard` 切页拦截；`AppShell.vue` 同步 `<html lang>` 并移除 `<KeepAlive>`；`projectContext.ts` 按 `projectId` 记住最近操作的 `script_id`，切页自动继承并在深链目标失效时清理残留缓存。
  - 漫画出图工作台（`ImageGenerationWorkspaceView.vue`）与参考图生成弹窗（`ReferenceLibrary.vue`、`ReferenceBatchGenerator.vue`）通过 `toolSupportsNegativePrompt()` 按所选工具能力动态决定是否展示与提交负向词；出图参数栏与参考图尺寸均接入 `resolutionPresets.ts`，放开单边 `256–6144` 像素（32 倍数，总像素 ≤ `2500 万`），将画幅比例（`2:3 / 3:4 / 1:1 / 4:3 / 3:2 / 9:16 / 16:9`）与分辨率档位（`1K / 2K / 3K / 4K`）拆为两个正交下拉框，配宽高互换按钮与超限像素提示，并在切换 ComfyUI 工具时自动继承工作流默认宽高与对应参考图档位；`ImageSpecEditorDrawer.vue` 按默认工具 `label_format` 预览每张参考图编号标签并将后端告警码本地化展示，脚本参考区限高滚动不挤占正向词编辑区。
  - **长篇心智负担与多视口布局约定**：外壳与顶栏统一对齐 `--workspace-max-width: 2160px`（兼顾 `1440×900` 与 4K 逻辑视口 `2560×1440`）；`StageStatusStrip.vue` 常驻显示摘要或待完成项，点击直接弹出逐项状态和动作（支持 `Esc` 关闭）；画风版本选择（`DrawingVersionSelector.vue` + `stores/drawingScope.ts`）统一嵌入 03/04/05 的 `WorkspaceContextBar` 紧邻剧本下拉；大纲页移除对话搜索、创作记录、个人笔记及全文区重复的“对比版本”与“字数/目录”控件（`ConversationPanel.vue` 使用安全 `markdown-it` 渲染回复，`OutlinePanel.vue` 保留单行 Tab + 主操作，版本对比仅在“历史版本”页签提供）；分页脚本页（`ScriptWorkspaceView.vue`）默认进入“分段规划”且所有分段默认收起，剧本的新建/编辑/删除统一收进剧本下拉 `#footer`，移除跳页、对照相邻情节、对照前一页、运行日志与独立详情抽屉；“继续写作”改为范围弹窗（“按分段选择写作”支持多选下拉），每页行右侧固定 2–3 个状态驱动竖排按钮，正文编辑抽屉底部提供「保存并提交 AI 审查」与「保存并直接通过」；画面设定页（`VisualSettingsWorkspaceView.vue`）严格按「角色与造型 → 固定场景 → 固定道具」排布，待确认造型改为单行行内条与草稿芯片行内操作，“分段换装”收进独立弹窗并按“第 N 段 · 标题 (P起-P止)”分组且把“新建造型并选用”放进造型下拉 `#footer`；参考素材库（`ReferenceLibrary.vue`）改为 Master-Detail 左侧 232px 对象目录 + 右侧当前已启用槽位与候选/历史素材池，支持归档误传参考图并在多画风版本时提供“从其他版本复制”弹窗；生图准备页（`ImageSpecWorkspaceView.vue`）默认不自动弹开设置抽屉，采用 4 列等宽卡片与独立参考图行，点击 2 行截断提示词直接进入编辑；漫画出图页（`ImageGenerationWorkspaceView.vue`）取消“记返工/返工清单”，批次切换不再覆盖当前工具与参数，采用等宽 1–4 列 3:4 画廊卡 + 卡内微型候选切换条 + 轻量撤销条；挑图弹窗（`UnifiedQuickPicker` / `ComicQuickPicker` / `ReferenceQuickPicker`）与整本预览（`ComicStripPreviewModal`）统一浅色纸面配色；全部弹窗与浮层统一 `append-to-body` 与不透明 `--c-surface` 背景。
  - 各工作台统一复用 `WorkspaceContextBar.vue`（单行上下文、画风版本下拉与下一工序交接）、`StageStatusStrip.vue`（状态按钮和详情浮层）、`JobInlineBanner.vue`、`OutputLanguageSelect.vue`（全站统一的运行前 AI 输出语言选择器，接入 `stores/appSettings.ts` 实时显示全局默认与界面语言，支持 `inheritedLanguage` 显式展示剧本上次冻结语言）、`PageFolioBadge.vue`、`UnifiedQuickPicker.vue`（统一浅色选图弹窗，承接 `ComicQuickPicker.vue` 与 `ReferenceQuickPicker.vue`）、`ComicStripPreviewModal.vue`（整本终稿浅色预览）、`EmptyGuidance.vue`（缺项目/大纲/LLM/生图工具前置引导，跳转 `/settings` 时带 `return_to` 供 `ReturnToWorkspaceBar.vue` 返回）及 `useUnsavedGuard.ts`（统一路由离开与关闭拦截）。
- **无组件级 `KeepAlive`**：[`frontend/src/components/layout/AppShell.vue`](../frontend/src/components/layout/AppShell.vue) 不再缓存 `ScriptWorkspaceView` 实例；长任务状态与重放全部由后端 `background_job` / `job_event` 与前端 `stores/jobs` 接管。
- **富文本安全渲染**：大纲、脚本等 LLM 输出按 Markdown 展示时使用 `markdown-it` 等成熟库，默认关闭原始 HTML 解析（`html: false`），禁止将模型输出当可执行 HTML 渲染。
- **后台任务导航与流隔离**：切项目/切任务时避免旧流串写到新视图状态；任务变更需同步 `activityCenter` 状态，具体单测位于 `frontend/tests/*.test.cjs`。
- **依赖与工具链**：新增 npm 包必须同步更新 `frontend/package.json` 与 `frontend/package-lock.json`；改动后运行 `npm run type-check` 与 `npm run lint`（oxlint + eslint）验证。

### 阅读、筛选与确认

- 保留六个原路由和按路径重建的页面。侧栏保留设置（宽 `208px`，`768px–1279.98px` 自动折叠）。项目管理在项目选择器底部。画风版本选择嵌入 03/04/05 的 `WorkspaceContextBar`。共享排版与渐进式披露类并入 `assets/styles/surfaces.css`（全部使用 `tokens.css` 变量，不再维护独立 `workspace.css` 覆盖表）。
- 大纲对比按段落对齐，超长文稿回退到两栏全文，入口位于“历史版本”页签。
- 出图搜索和整本阅读位置按画风版本保存在浏览器中。出图筛选与已勾选集合独立，确认框提示筛选外的目标。纯数字按页码精确匹配。预览未定稿页只参与展示，退出整本预览后重置。
- `POST /api/scripts/{id}/review` 必须用 `expected_pages` 对照页码、页 ID 与规划修订，不匹配返回 `409 script.review_pages_changed`。保存规划若删除或用同号新页替代已有提示词、图片或绘制任务的旧页，返回 `409 script.plan_history_protected`。
- 出图列表提供 `scope_revision` 和 `review_image_id`。单页和批量生成必须携带按页 ID 映射的 `expected_scope`。核对失败返回 `409 image_generation.scope_changed`。批量请求必须显式发送非空 `page_ids`。撤销通过 `POST /api/image-generation/pages/{page_id}/selection/restore` 核对当前图并恢复前一候选或空选。

- `GET /api/consistency-evaluations/batches/{id}/readiness` 可传 `whole_book=true` 和 `include_previews=true`。响应 `book_pages` 仅含页 ID、页码、图 ID、来源批次 ID 与临时标记。整本提交 `POST /api/consistency-evaluations/batches/{id}` 沿用相同参数并用 `expected_source_hash` 核对清单。批次评测默认行为不变。任务返回清单类型以恢复深链。选图发生变化时整套采用返回 `409 consistency.result_stale`。

## 2. API 与错误响应契约

- 所有后端业务路由挂载在 `/api/*` 前缀下，开发环境由 Vite 代理（`5173 -> 8000`）转发；健康检查为 `/health`。
- **统一二进制对象访问**：所有图片资源（漫画候选图、视觉资产、参考生成图）统一返回 `object_id` 与 `object_url`（`/api/objects/{object_id}/content`），由 [`backend/api/objects.py`](../backend/api/objects.py) 统一流式返回（含 `X-Content-Type-Options: nosniff` 与长缓存头）或 `307` 跳转到预签名地址；旧的按业务域拆分的 `/file` 接口与响应里的 `local_path` / `image_url` 字段均已移除。详见 [`docs/storage.md`](./storage.md)。
- **HTTP 错误结构**：后端 API 层通过 `backend/i18n/errors.py` 的 `http_exception()` 及 [`backend/main.py`](../backend/main.py) 的全局中间件/校验处理器，统一返回：
  ```json
  {
    "detail": {
      "code": "domain.error_code",
      "message": "面向用户的本地化文案",
      "params": { "...": "存在结构化定位参数时返回，如 active_job_id / section_no / page_no / binding_count / asset_id / tool_preset_id" }
    }
  }
  ```
- **SSE 错误事件**：通过 `sse_error_payload()` 输出稳定 `code` 与本地化 `message`。
- **前端错误处理**：统一通过 [`frontend/src/api/errors.ts`](../frontend/src/api/errors.ts) 的 `parseApiErrorResponse()`、`normalizeBackendError()`、`extractApiErrorParams()`、`extractActiveJobConflict()` 与 `apiErrorMessage()` 消费，优先用稳定 `code` 映射 `backendErrors.<code>`（透传结构化 `params`，并在 409 锁冲突时定位占用任务），**不得解析后端英文异常字符串**。
- **只读增量透出字段（不改表结构）**：
  - 项目列表/详情 `ProjectResponse` 附带 `has_pending_character_extraction`；大纲版本 `OutlineVersionResponse` 附带 `referenced_scripts`；角色/场景/物品分别提供 `GET /api/outline/characters/{id}/usage`、`GET /api/visual-settings/scenes/{id}/usage` 与 `GET /api/visual-settings/props/{id}/usage` 供删除/归档前展示引用明细。
  - 剧本响应 `ComicScriptResponse` 附带 `last_output_language`、`generated_image_count` 与 `selected_image_count`；分页脚本响应 `ScriptPageResponse` 附带 `script_review_annotations`（只读聚合自最近一次未通过审查的 `job_event` 逐规则 `blocked` 证据与修订建议，供双栏编辑抽屉按字段内联展示；人工编辑或后续通过/结构校验失败时返回空列表）。
  - 生图规格响应 `ImageSpecResponse` 附带只读脚本参考字段（`plan_beat`、`script_scene_name`、`script_visual_description`、`script_composition`、`script_dialogue`）。
  - 漫画出图页面响应 `ImageGenerationPageResponse` 附带 `available_prompt_types`（该页跨格式未过期的可用规格类型）、`script_visual_description`、`script_composition`、`script_dialogue` 与 `reference_images`（优先提取最近成功 `GenerationRun.resolved_assets` 实际传入参考图，回退至编译规格中的参考图，仅返回合法 `/api/objects/{id}/content` 地址，不暴露 `local_path`）；`POST /api/image-generation/pages/{page_id}/images/{image_id}/select` 支持可选 `prompt_type` 查询参数并重算 `spec_stale`，确保选图后与页面列表上下文一致。
- **禁止泄漏原始外部错误**：Service/Repository 可以抛出业务异常，但 API 层不得把第三方原始异常栈或包含密钥的报文直接作为用户主文案暴露。

## 3. 国际化（i18n）约定

- **语言传递**：前端请求头自动携带 `X-Locale` 和 `Accept-Language`（源自 `localStorage.getItem('comaic-locale') || 'zh'`，见 `apiHeaders()`）。Element Plus 随 `App.vue` 同步切换中英文语言包。
- **前端文案**：UI 文案、弹窗提示、状态标签、进度时间线与 `backendErrors.*` 统一维护在 `frontend/src/i18n/messages.ts`（同时维护中英文键值）。
- **后端文案**：用户可见文案集中管理在 `backend/i18n/` 与 `backend/locales/`（Babel/gettext catalog，运行时可回退内置中英文表）。新增或修改后端可翻译文案后，执行：
  ```bash
  pybabel extract -F backend/babel.cfg -o backend/locales/messages.pot backend
  pybabel update -i backend/locales/messages.pot -d backend/locales
  pybabel compile -d backend/locales
  ```
- **不纳入 UI 国际化的内容**：用户输入、Prompt 模板原文、后端日志与代码注释。
- **AI 文本输出语言控制**：全局默认配置保存在 `app_settings.ai_output_language`（`GET/PUT /api/settings/app` 支持独立保存 `ai_output_language` 或 `script_section_max_concurrency`，互不覆盖；在「设置 → 模型与 API」配置，默认 `follow_ui`）。所有触发 AI 文本输出的接口（大纲对话流、脚本批量/单页/续跑/复审、规则只读试审、参考图预览/批量准备/任务提交、ImageSpec 编译）统一接收可选 `output_language`（`follow_ui` / `zh` / `en`，省略表示跟随全局默认），在入口按 `运行前覆盖 > 全局默认 > X-Locale / Accept-Language > zh` 解析并冻结为 `zh` 或 `en`。

## 4. 后台 Job 与 SSE 长任务流约定

- **统一后台 Job 接口（[`backend/api/jobs.py`](../backend/api/jobs.py)）**：
  - `GET /api/jobs?project_id=&target_type=&target_id=&active=true&kind=`：查询后台任务列表与活跃任务。
  - `GET /api/jobs/{id}`：查询单个后台 Job 状态快照。
  - `GET /api/jobs/{id}/events`：基于数据库 `job_event` 的可重放 SSE 流，支持原生 `EventSource` 自动携带 `Last-Event-ID` 断点续传；服务端先补发增量事件，再等待 `EventNotifier` 唤醒（每 2s 兜底轮询），终态推送 `done` 并关闭连接；事件内容仅包含结构化数据与错误码，不依赖 locale。
  - `POST /api/jobs/{id}/suspend`：`queued` 任务直接转 `suspended` 并同步业务表；`running` 任务置位 `cancel_requested` 并即时唤醒进程内取消令牌；终态返回 `409 job.state_invalid`。
- **统一 202 启动契约与前端订阅（全部 9 类长任务均已接入）**：
  - 角色基准提取（`POST /api/outline/projects/{id}/characters/extract`）、分段规划（`POST /api/scripts/{id}/plan/generate`）、页面脚本写作与复审（`POST /api/scripts/{id}/write`、`POST /api/scripts/{id}/review`）、参考图生成（`POST /api/references/projects/{id}/generation-tasks`、`/batch`、`/generation-tasks/{id}/continue`）、参考图提示词批量准备（`POST /api/references/projects/{id}/prompt-preview/batch`）、一致性评测（`POST /api/consistency-evaluations/batches/{id}`）、ImageSpec 编译（`POST /api/image-specs/scripts/{id}/compile`）以及漫画出图（`POST /api/image-generation/scripts/{id}/generate`、`/batches/{id}/continue`、`/pages/{id}/generate`）均在单事务内完成校验、冻结快照与建 `background_job`，失败同步返回 4xx（同一作用域活跃重复提交返回 `409 job.already_active`），成功返回 `202`（`{ job, script }`、`{ job, task }`、`{ job }` 或 `{ items: [...] }`）。并配套单条详情读取接口 `GET /api/scripts/{id}`、`GET /api/image-specs/compilations/{id}` 与 `GET /api/image-generation/batches/{id}` 供断线回读和任务中心冷恢复。
  - 前端 `api/jobs.ts` 将事件流建模为 `status` / `progress` / `error` / `done` 可辨识联合类型；所有工作台及 `ReferenceBatchGenerator.vue` 均通过 `stores/jobs.ts`、`composables/useJob.ts` 及 `runs/*.ts` 纯函数 reducer 订阅进度并统一通过 `POST /api/jobs/{id}/suspend` 暂停。
  - 分页脚本与大纲版本 HTTP 响应及 `job_event` 进度载荷分别共用 [`backend/api/serializers/scripts.py`](../backend/api/serializers/scripts.py) 与 [`backend/api/serializers/outline.py`](../backend/api/serializers/outline.py) 的统一序列化器，确保实时事件与刷新回读字段一致。
- **交互式流式对话与显式角色提取解耦**：
  - `POST /api/outline/chat/stream` 保持请求内流式逐 token 推送（前端经 `api/sse.ts` 消费）；对话产出新大纲时直接落库新 `OutlineVersion` 并返回 `outline_saved` 事件，**绝不自动改写 `project_character`**。对话调用 `ask_user` 时推送 `ask_user` 事件并在 `done.ask_user` 返回问答卡片载荷（刷新由 `/api/outline/sessions/resolve` 的 `pending_ask` 恢复），前端通过 `OutlineAskCard.vue` + `askCard.ts` 展示并支持以 `ask_answers` 提交回答（非跳过项自动沉淀为已采纳创作决定）。角色提取由用户点击显式按钮提交 `character_extraction` Job（`llm` 通道，`target_type="comic_project"`），生成待审 Diff 草案供人工核对后应用或丢弃。
  - 单项参考图提示词预览（`POST /api/references/projects/{id}/prompt-preview`）为短请求，保持同步返回 `200`（内部两阶段短会话 + 异步模型调用，不占用长会话也不嵌套 `asyncio.run`）。

## 版本、改稿与任务定位

- `GET/POST /api/scripts/{script_id}/drawing-versions` 读取或创建绘制版。新建显式提供 `source_id`、`name` 和可空的 `style_text`。`PATCH /api/drawing-versions/{id}` 要求当前 `revision`。画风是自由文本。路由先读显式版本，再读本机上次选择，只有唯一版本时才自动进入。错误的显式版本必须重选。
- 绘制资源使用 `render_project_id` 或 `render_script_id`，并携带查询参数 `drawing_version_id`。资源主键必须归属同一版，缺少版本返回 422，串版返回 409。工具、预设与目录是全局资源。写作时的场景走 `/api/story-settings/projects/{id}/scenes`。`GET /api/scripts/{id}/drawing-impact` 返回按共享页定位的影响范围。
- `GET /api/drawing-versions/{id}/pages` 读取映射。`GET/POST /api/drawing-versions/{id}/references` 指定同一剧本的来源版，提交时显式传入 `asset_ids`。单独修改人物外观走 `PATCH /api/visual-settings/characters/{id}/appearance`。
- 修改脚本正文和人物外观必须携带 `expected_updated_at`。选图查询参数及撤销请求体必须携带 `expected_revision`，取自页面 `selection_revision`。暂停与恢复定位到具体后台任务和批次。任务接口使用 `external_request_id` 表示外部请求。
- 大纲对话流须传 `request_id`。`GET/POST /api/outline/projects/{id}/decisions` 读取或保存决定，`PATCH /api/outline/versions/{id}/target` 修改未确认且未引用的目标页数。
