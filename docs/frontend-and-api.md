# 前端架构与前后端契约

## 1. 前端目录与状态架构

前端位于 `frontend/`，技术栈为 **Vue 3 + TypeScript + Vite + Element Plus + Pinia + vue-i18n**。

```text
frontend/src/
├── api/          # 按业务域拆分的 HTTP/SSE 客户端与 errors.ts 统一错误解析
├── components/   # 布局壳 AppShell/SidebarNav/TopBar 与可复用业务组件/弹窗
├── composables/  # 复用组合式函数（如 usePromptLanguage.ts）
├── i18n/         # messages.ts 中英文 UI 文案与进度时间线文案
├── router/       # index.ts 路由定义（/outline /scripts /visual-settings /image-specs /image-generation /settings）
├── stores/       # Pinia 全局状态（projectContext.ts 当前项目上下文、activityCenter.ts 后台任务中心）
├── utils/        # datetime.ts 时区格式化、workspaceActivity.ts 活动流工具
└── views/        # 6 大工作台视图 + ProjectListView.vue
```

### 前端核心约定

- **`KeepAlive` 保护**：[`frontend/src/components/layout/AppShell.vue`](../frontend/src/components/layout/AppShell.vue) 对 `ScriptWorkspaceView` 使用了 `<KeepAlive include="ScriptWorkspaceView">`，用于在路由切换时保持长 SSE 连接与内存进度；**不要随意移除或改名该组件缓存**。
- **富文本安全渲染**：大纲、脚本等 LLM 输出按 Markdown 展示时使用 `markdown-it` 等成熟库，默认关闭原始 HTML 解析（`html: false`），禁止将模型输出当可执行 HTML 渲染。
- **后台任务导航与流隔离**：切项目/切任务时避免旧 SSE 流串写到新视图状态；任务变更需同步 `activityCenter` 状态，具体单测位于 `frontend/tests/*.test.cjs`。
- **依赖与工具链**：新增 npm 包必须同步更新 `frontend/package.json` 与 `frontend/package-lock.json`；改动后运行 `npm run type-check` 与 `npm run lint`（oxlint + eslint）验证。

## 2. API 与错误响应契约

- 所有后端业务路由挂载在 `/api/*` 前缀下，开发环境由 Vite 代理（`5173 -> 8000`）转发；健康检查为 `/health`。
- **统一二进制对象访问**：所有图片资源（漫画候选图、视觉资产、参考生成图）统一返回 `object_id` 与 `object_url`（`/api/objects/{object_id}/content`），由 [`backend/api/objects.py`](../backend/api/objects.py) 统一流式返回（含 `X-Content-Type-Options: nosniff` 与长缓存头）或 `307` 跳转到预签名地址；旧的按业务域拆分的 `/file` 接口与响应里的 `local_path` / `image_url` 字段均已移除。详见 [`docs/storage.md`](./storage.md)。
- **HTTP 错误结构**：后端 API 层通过 `backend/i18n/errors.py` 的 `http_exception()` 及 [`backend/main.py`](../backend/main.py) 的全局中间件/校验处理器，统一返回：
  ```json
  {
    "detail": {
      "code": "domain.error_code",
      "message": "面向用户的本地化文案"
    }
  }
  ```
- **SSE 错误事件**：通过 `sse_error_payload()` 输出稳定 `code` 与本地化 `message`。
- **前端错误处理**：统一通过 [`frontend/src/api/errors.ts`](../frontend/src/api/errors.ts) 的 `parseApiErrorResponse()`、`normalizeBackendError()` 与 `apiErrorMessage()` 消费，优先用稳定 `code` 映射 `backendErrors.<code>`，**不得解析后端英文异常字符串**。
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
- **不纳入 UI 国际化的内容**：Agent 输出、用户输入、Prompt 文件、后端日志与代码注释。

## 4. 后台 Job 与 SSE 长任务流约定

- **统一后台 Job 接口（[`backend/api/jobs.py`](../backend/api/jobs.py)）**：
  - `GET /api/jobs?project_id=&target_type=&target_id=&active=true&kind=`：查询后台任务列表与活跃任务。
  - `GET /api/jobs/{id}`：查询单个后台 Job 状态快照。
  - `GET /api/jobs/{id}/events`：基于数据库 `job_event` 的可重放 SSE 流，支持原生 `EventSource` 自动携带 `Last-Event-ID` 断点续传；服务端先补发增量事件，再等待 `EventNotifier` 唤醒（每 2s 兜底轮询），终态推送 `done` 并关闭连接；事件内容仅包含结构化数据与错误码，不依赖 locale。
  - `POST /api/jobs/{id}/suspend`：`queued` 任务直接转 `suspended` 并同步业务表；`running` 任务置位 `cancel_requested` 并即时唤醒进程内取消令牌；终态返回 `409 job.state_invalid`。
- **统一 202 启动契约（已迁移任务）**：
  - 参考图生成（`POST /api/references/projects/{id}/generation-tasks`、`/batch`、`/generation-tasks/{id}/continue`）与一致性评测（`POST /api/consistency-evaluations/batches/{id}`）均在单事务内完成校验、冻结快照、建业务任务与建 `background_job`，失败同步返回 4xx（同一活跃目标重复提交返回 `409 job.already_active`），成功返回 `202 { job, task }`（批量为 `{ items: [{ job, task }, ...] }`）。旧的 `/api/references/generation-tasks/{id}/events`、`/suspend` 与 `/api/consistency-evaluations/tasks/{id}/events` 已移除。
- **尚未迁移的流式接口**：
  - 大纲流式对话（交互式逐 token）、分页脚本批量生成/复审、ImageSpec 编译、漫画出图及参考图提示词批量准备仍按既有 SSE 契约运行（将在后续阶段按计划迁移至 `backend/jobs`）。
  - 批量脚本生成中，逐页初稿通过结构校验后即落库为待审并推送 `page` 事件；Supervisor 退回时推送 `review` 事件；整段通过后推送 `section_pages` 做兜底同步。
  - HTTP 详情接口与 SSE 事件共用一致的页面关联字段（场景条目 ID/名称、`character_bindings`、`scene_conditions` 等），避免刷新前后的前端状态不一致。
