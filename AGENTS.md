# AGENTS.md

本文件是给自动化开发代理（Codex、Claude、Antigravity 等）和开发者看的项目总纲。**修改代码前请先阅读本文件，再按改动涉及的模块按需阅读 [`docs/`](docs/README.md) 下的对应专题文档。**

## 开源仓库与个人内容红线

本项目是开源项目。开发、测试、文档、提交和发布始终按公开仓库标准处理文件与配置：

- 密钥、Token、凭据、真实 `.env`、本机 Agent 配置和其他个人配置不得进入 Git，也不得出现在文档、测试快照、日志或回复中。
- 本机数据库（`data/`）、Agent 会话记忆、用户故事与脚本、上传素材、生成图片（`outputs/`）、模型权重、浏览器 Profile、临时日志和测试产物（`.codex-artifacts/`）不得提交。新增本地文件或目录时同步维护 `.gitignore`。
- 需要说明本地配置时，提供 `.example` 或 `*.example.*` 模板；仅包含公开默认值、可移植路径和占位符，不得依赖开发者用户名、个人目录或私有服务地址。
- 可复用测试资源必须使用合成或脱敏、许可明确的小型 fixture 并放入正式测试目录；禁止把真实个人数据改名后提交。
- 每次提交或推送前检查 `git status --short`（如遇 submodule 权限问题可用 `--ignore-submodules`）、待提交清单和 `git diff --cached`；不得用 `git add -f` 绕过保护。
- `.gitignore` 不会移除已跟踪文件或历史内容。发现已跟踪的个人文件或疑似密钥泄露时，先阻止提交并明确告知用户，不擅自重写历史或强制推送。

## 项目定位

`comaic` 是一个基于 LangChain + FastAPI + Vue 3 的本地优先 AI 漫画生成工作台，核心链路为：

`故事大纲与项目角色基准 -> 分段规划确认 -> 页面脚本写作与监督审查 -> 画面设定与独立参考原图 -> 按页编译与人工微调 ImageSpec -> 调用所选生图 Provider -> 人工选定最终图片（附可选旁路一致性评测）`

当前定位仍坚持**关键产物可审阅、可编辑、可人工确认**，不做复杂自动分镜、自动选最终图或过度抽象的重型多 Agent 框架；项目数据与具体图片模型解耦。

## 文档体系与按需阅读索引

为避免单文件膨胀稀释上下文，本项目采用 **“精简 `AGENTS.md`（全局红线与骨架）+ `docs/`（专题按需读取）”** 模式：

| 你要修改的内容 | 必读专题文档 |
| --- | --- |
| 定位模块文件、新增目录、后台 Runtime | [`docs/architecture-map.md`](docs/architecture-map.md) |
| 修改 ORM 模型、新增字段/枚举、编写 Alembic 迁移 | [`docs/database-and-migrations.md`](docs/database-and-migrations.md) |
| 修改图片存储、上传校验、对象访问接口或 GC | [`docs/storage.md`](docs/storage.md) |
| 修改 API、SSE、错误码、i18n、Vue 页面或 Pinia 状态 | [`docs/frontend-and-api.md`](docs/frontend-and-api.md) |
| 跑测试、写回归、查看离线 E2E 与付费实测边界 | [`docs/testing-and-verification.md`](docs/testing-and-verification.md) |
| 大纲对话、角色基准、分页规划/Writer/Supervisor/Jev/审查规则 | [`docs/domains/outline-and-scripts.md`](docs/domains/outline-and-scripts.md) |
| 画面设定草稿派生、参考原图、参考图正向提示词、选图与 ImageSpec | [`docs/domains/references-and-specs.md`](docs/domains/references-and-specs.md) |
| 生图工具 Provider、ComfyUI binding/slot、冻结快照、ViStoryBench 评测 | [`docs/domains/generation-and-eval.md`](docs/domains/generation-and-eval.md) |

## 文档维护约定（Docs as Code）

**文档不是一次性产物，必须随项目开发持续同步更新。** 任何代码变更在结束前都应核对以下触发条件：

1. **改架构/新模块/新 Runtime/废弃旧功能** → 同步更新 [`docs/architecture-map.md`](docs/architecture-map.md)。
2. **改 ORM 表/列/关系/Alembic 迁移约定** → 同步更新 [`docs/database-and-migrations.md`](docs/database-and-migrations.md)。
3. **改路由契约/SSE 事件/错误格式/前端状态与 `KeepAlive`/i18n 流程** → 同步更新 [`docs/frontend-and-api.md`](docs/frontend-and-api.md)。
4. **改业务规则/状态流转/Prompt 协议/并发配额/选图或出图不变量** → 同步更新对应 `docs/domains/*.md`，**不要把细碎业务补丁直接堆回 `AGENTS.md`**。
5. **新增或变更测试命令、E2E 入口、显式实测脚本** → 同步更新 [`docs/testing-and-verification.md`](docs/testing-and-verification.md)（E2E 细节仍维护在 [`frontend/tests/e2e/README.md`](frontend/tests/e2e/README.md)）。
6. **面向最终用户的新功能或启动方式变化** → 同步更新 [`README.md`](README.md) 与 [`README.zh-CN.md`](README.zh-CN.md)。
7. **清理过时描述**：修改某项机制时，顺手删除或修正受影响文档里的旧表述，保持文档与源码一致；只有全局性、跨所有任务的硬规则变更才更新 `AGENTS.md`。

## 核心分层与跨模块硬约定

### 分层边界
- **Config & DB**（`backend/config.py`、`backend/db/`）：集中读取环境变量（不依赖进程 CWD），管理方言隔离 Engine、可移植 `JSONType` / `AwareUTCDateTime`、FastAPI `get_session()`、后台短会话 `session_scope()` 与 LangGraph `checkpointer` 工厂。
- **Storage**（`backend/storage/`）：抽象二进制对象存储（`ObjectStore`、`LocalObjectStore`、`InMemoryObjectStore`）、统一图片校验与内容寻址入库（`ImageIngestService`）及孤儿 GC。
- **Jobs**（`backend/jobs/`）：统一后台长任务执行框架（`BackgroundJob` / `JobEvent`、`LaneRunner`、`JobContext`、`EventNotifier` 与 `handlers/`）；handler 只做生命周期同步与短会话编排，不承载核心业务规则。
- **Agent**（`backend/agents/`）：面向单一智能任务，优先使用 `langchain.agents.create_agent`（仅明确需要自定义图结构时才用 `StateGraph`），**不直接操作数据库，不直接调用 ComfyUI**。
- **Service**（`backend/services/`）：编排业务流程、事务与状态流转、调用 Agent/Tool/Repository；**不直接操作 SQLAlchemy `Session`（数据库读写下沉到 Repository）**。
- **Repository**（`backend/repositories/`）：仅负责 SQLAlchemy CRUD，不调用 LLM 或外部生图服务。
- **Tool / Client**（`backend/tools/`、`backend/llm_clients/`、`backend/decision_clients/`）：封装外部系统调用，不写业务状态流转。
- **API**（`backend/api/`）：参数校验（`schemas/`）、复用 `serializers/` 统一 DTO、通过 `Depends(get_session)` / `Depends(get_job_runtime)` 调用 Service、经 `backend/i18n/errors.py` 统一转换错误响应与 SSE 错误事件。

### 通用工程规范
- **配置与数据库方言隔离**：运行时环境变量统一通过 `backend/config.py`（`Settings` / `get_settings()`）读取，禁止在业务代码中分散 `load_dotenv()` / `os.getenv()` 或依赖进程 CWD；业务代码（`api/`、`services/`、`repositories/`、`agents/`、`jobs/`）禁止直接 `import sqlite3`、方言专属 SQL 或绕过 `backend/db/` 自建连接。ORM 结构化 JSON 字段统一使用可移植 `JSONType`（不带 `_json` 后缀），所有外键必须显式声明 `ondelete` 策略。
- **对象存储抽象**：所有持久化图片与二进制产物统一通过 `backend/storage/`（`ObjectStore` + `ImageIngestService`）读写，数据库中仅存 `object_id -> stored_object.id`（`ondelete="RESTRICT"`），对外统一返回 `object_id` 与 `object_url`（`/api/objects/{object_id}/content`），禁止在业务代码或数据库中保存 `local_path` 或直连 `outputs/`。外部子进程需要本地文件路径时，通过 `store.materialize(keys)` 局部物化。
- **后台长任务统一提交至 `backend/jobs`**：所有长任务（角色基准提取、分段规划、页面脚本写作/复审、ImageSpec 编译、漫画出图、参考图生成、参考图提示词批量准备、一致性评测）必须通过 `backend/jobs` 在单事务内建 `background_job` 提交执行（启动接口同步校验并返回 `202`），**禁止在 HTTP 请求内执行长任务，禁止在非测试业务代码中调用 `asyncio.run(`**；仅逐 token 的交互式大纲对话（`/api/outline/chat/stream`）保持请求内流式，产出新大纲时直接保存 `OutlineVersion` 而不自动覆盖角色表。handler 读写库统一使用 `ctx.db()` / `ctx.db_if_lease_active()` 短会话（禁止跨线程或跨协程共享 `Session`），取消走 `ctx.cancel_token`，租约超时对账仅转 `suspended` 不自动续跑。
- **枚举优先**：固定可选值统一定义在 `backend/models/enums.py`，ORM 使用 SQLAlchemy `Enum` 存 `.value`，业务层禁止散落裸字符串（仅自由文本或外部可变名称用字符串）。
- **数据库建库与迁移约定**：项目尚未正式发布前，只保留单一干净的 Alembic 建库基线 `backend/migrations/versions/0001_initial.py`（修改 ORM 后同步更新并验证 `upgrade head -> check -> downgrade base -> upgrade head -> check`，兼顾 SQLite batch 模式与 PostgreSQL）；本机调试期如需保留本地设置数据，使用 `.agent-dev-artifacts/` 下的一次性临时脚本（不提交 Git），详见 [`docs/database-and-migrations.md`](docs/database-and-migrations.md)。
- **模型客户端工厂**：统一通过 `backend/llm_clients/factory.py` 的 `create_chat_model()` 创建模型，调用方传入冻结的配置快照（`LLMConfigInput`），工厂不自行开启 Session 或缓存模块级全局模型；优先读取 active `llm_config` 的 `default_model`（`.env` 仅作首次初始化默认值，API Key 只存本地 SQLite，设置页明文回显但日志/快照/`job.params`/回复严禁输出）。按 Provider 显式创建对应 LangChain Chat 类，仅 `openai_compatible` 使用 `ChatOpenAI(base_url=...)`；`thinking_enabled` 当前仅对 `LLMProvider.DEEPSEEK` 生效；DeepSeek 与其它 Provider 一样走标准 `response_format`。
- **结构化输出重试**：使用 `response_format` 的 Agent 必须复用 `backend/agents/structured_output.py` 的 `ainvoke_structured_with_retries()`，只读 `structured_response`，禁止从自然语言或 Markdown 代码块兜底解析 JSON；业务结构校验通过 `validator` 传入，落库与范围校验留在 Service/Repository。
- **Prompt 管理**：Prompt 文件统一放在 `backend/prompts/`（不得硬编码在 Python 中），经 `backend.utils.prompt_loader.PromptLoader` 读取；白名单内可维护任务 SystemPrompt（`backend/utils/system_prompt_catalog.py`）用 `load_system()` 读取 SQLite 覆盖，协议与普通模板用 `load()`。模型全局提示词由 `GlobalSystemPromptMixin` 在请求边界组合一次且不写入 checkpoint。
- **国际化与稳定错误码**：后端对外错误统一返回稳定 `code` + 本地化 `message`（HTTP 包在 `{"detail": ...}`，SSE 用 `sse_error_payload()`，`job_event` 只写稳定 `error_code` / `error_params` 不依赖 locale），前端通过 `frontend/src/api/errors.ts` 与 `frontend/src/i18n/messages.ts` 展示，禁止解析后端英文报错文本。
- **中文注释约定**：关键类、方法和不直观的业务流程（分层边界、状态流转、外部调用、数据库关系、Agent 记忆）写简洁中文 docstring/注释，解释“为什么”与职责，不逐行复述简单赋值。
- **依赖同步**：新增后端依赖同步更新 `backend/requirements.txt`（测试依赖入 `backend/requirements-dev.txt`）；新增前端依赖同步更新 `frontend/package.json` 与 `frontend/package-lock.json`。

## 常用验证命令速查

所有本地测试临时目录、SQLite、浏览器 Profile、截图与报告必须写入 `.codex-artifacts/`。完整验证矩阵与 E2E 说明见 [`docs/testing-and-verification.md`](docs/testing-and-verification.md)。

```bash
# 后端依赖与离线测试（默认严禁调用真实收费 API）
conda activate comaic
pytest backend/tests --basetemp=.codex-artifacts/pytest
python -c "from backend.db.session import init_db; init_db(); print('db ready')"

# 后端文案 catalog 更新（仅修改后端可翻译文案时）
pybabel extract -F backend/babel.cfg -o backend/locales/messages.pot backend
pybabel update -i backend/locales/messages.pot -d backend/locales
pybabel compile -d backend/locales

# 前端类型检查、单测与 lint
cd frontend
npm run type-check
npm run test:workspace
npm run lint
```

## 给代理的工作流建议

1. 动工前先查 `git status --short --ignore-submodules`，确认工作区已有改动。
2. 先读本文件 + 对应 `docs/` 专题 + 目标源码，不要根据文件名猜测实现。
3. 保持改动聚焦，避免顺手重构无关模块，遵循 [`docs/architecture-map.md`](docs/architecture-map.md) 的模块分层边界。
4. 完成后按 [`docs/testing-and-verification.md`](docs/testing-and-verification.md) 运行对应离线验证；若环境受限无法运行，明确说明原因。
5. 结束前检查本次改动是否触发「文档维护约定」，同步更新受影响文档后再收尾。
