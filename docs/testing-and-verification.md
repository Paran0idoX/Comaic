# 测试与验证手册

本手册定义不同改动范围对应的最小验证命令，以及离线自动化测试与显式收费实测的边界。

## 1. 临时产物目录铁律

- 所有自动化测试、pytest `--basetemp`、临时 SQLite、浏览器 Profile、E2E 前端构建、截图、trace 与评测报告**必须写入仓库根目录 `.codex-artifacts/`**。
- `.codex-artifacts/` 仅供本机使用，严禁提交到 Git；可复用的测试代码与脱敏/合成 fixture 必须放入 `backend/tests/` 或 `frontend/tests/`。

## 2. 变更类型 → 必跑验证矩阵

| 改动范围 | 建议最少运行的验证命令 |
| --- | --- |
| 后端业务逻辑 / Service / Repository / Agent | 针对性 `pytest backend/tests/test_<module>.py --basetemp=.codex-artifacts/pytest`；改动公共基础设施时跑全量 `pytest --basetemp=.codex-artifacts/pytest` |
| ORM 模型 / Alembic 迁移 | `pytest backend/tests/test_migrations.py --basetemp=.codex-artifacts/pytest` + `alembic upgrade head / downgrade base / upgrade head / check` |
| 对象存储 / 上传接口 / GC | `pytest backend/tests/test_object_storage.py --basetemp=.codex-artifacts/pytest`（`conftest.py` 自动隔离 `LocalObjectStore` 到临时目录） + `python -m backend.storage.gc --dry-run` |
| 后台 Job 框架 / 租约对账 / SSE 重放 / 评测子进程探测 | `pytest backend/tests/test_jobs_framework.py backend/tests/test_evaluation_runtime.py backend/tests/test_reference_prompt_runtime.py backend/tests/test_outline_service.py --basetemp=.codex-artifacts/pytest` |
| 后端用户可见文案 / 错误码 | `pybabel extract` / `update` / `compile` + 对应 API 单测 |
| 前端代码 / 样式 / i18n / 类型 | `cd frontend` 后依次运行 `npm run type-check`、`npm run test:workspace`、`npm run lint`（改动构建配置或发版前另跑 `npm run build`） |
| 关键工作台交互 / 弹窗 / 窄屏布局 / 跨端链路 | 对应运行下方离线 E2E 脚本，或搭配 `mock_workspace_api.py` 手工/无头检查 |
| 仅文档更新 | 核对引用路径、命令和链接有效性，检查 `git status --short --ignore-submodules` |

## 3. 后端测试

安装开发测试依赖（位于 [`backend/requirements-dev.txt`](../backend/requirements-dev.txt)）：

```bash
conda activate comaic
pip install -r backend/requirements-dev.txt
```

运行 pytest（默认全部离线，使用 mock/合成响应，不调用真实收费 API）：

```bash
# 运行指定测试文件
pytest backend/tests/test_outline_service.py --basetemp=.codex-artifacts/pytest

# 运行后端全量自动化测试
pytest backend/tests --basetemp=.codex-artifacts/pytest
```

快速导入与建表检查：

```bash
python -c "from backend.db.session import init_db; init_db(); print('db ready')"
```

### PostgreSQL 可选方言验证

默认离线测试使用 `.codex-artifacts/` 下的 SQLite；需要验证 PostgreSQL 方言兼容性时，安装 [`backend/requirements-optional.txt`](../backend/requirements-optional.txt) 并通过 `TEST_DATABASE_URL` 指定目标库：

```bash
pip install -r backend/requirements-optional.txt
TEST_DATABASE_URL=postgresql+psycopg://user:password@127.0.0.1:5432/comaic_test pytest backend/tests --basetemp=.codex-artifacts/pytest
```

Alembic 零差异与回滚验证同样兼容 `DATABASE_URL` 切换（`alembic upgrade head && alembic check && alembic downgrade base && alembic upgrade head`）。

## 4. 前端单测、静态检查与 Mock 调试

在 `frontend/` 目录运行：

```bash
npm run type-check      # vue-tsc 类型检查
npm run test:workspace  # Node 原生单测 (node --test tests/*.test.cjs)
npm run lint            # oxlint + eslint
npm run build           # 类型检查 + Vite 生产构建
```

离线工作台 UX 联调（不读真实 SQLite、不调真实模型或 ComfyUI；内置 `/api/jobs/*`、`/api/objects/*`、全部 9 类后台 Job 与可重放 SSE 及大纲交互流模拟，可附加 `--job-delay 0.5` 观察流式进度）：

```bash
# 从仓库根目录启动纯内存 Mock API
python -B frontend/tests/mock_workspace_api.py --port 8000
# 另起终端在 frontend/ 启动 npm run dev
```

## 5. 离线 E2E 回归脚本

简化流程及布局脚本可通过 `COMAIC_TEST_FRONTEND_BUILD` 指向本轮构建目录，防止误用旧构建。完整参数、环境变量（`COMAIC_TEST_PYTHON`、`PLAYWRIGHT_MODULE_PATH`、`COMAIC_BROWSER_EXECUTABLE`、`COMAIC_TEST_FRONTEND_BUILD`）与端口占用说明见 [`frontend/tests/e2e/README.md`](../frontend/tests/e2e/README.md)。各脚本均离线运行，不消费真实付费服务：

| 脚本 (`frontend/tests/e2e/`) | 覆盖范围 |
| --- | --- |
| `simplicity.cjs` | 明确选页与提交前核对、单页试画和全书补缺、生图准备、禁止未准备/过期出图、按需单轨 Prompt 编译、保存并应用/仅存草稿、冻结快照续跑、工具校验、旁路评测与人工采用 |
| `jev.cjs` | Jev 设置、可配置脚本审查规则、只读试审（概率/用量/证据路径/依据不足）、批量混合复审、角色卡片与提示词语言切换 |
| `workspace-layout.cjs` | 全工作台及主要弹窗在 1440/1280/390 宽度的溢出、滚动与英文界面布局 |
| `reference-quick-picker.cjs` | 参考图快速选图、多造型批量生成、同用途互斥退回草稿、键盘操作与手机短视口 |
| `comic-quick-picker.cjs` | 漫画快速选图、键盘高亮、终稿同步、页面搜索与窄屏布局（纯浏览器拦截，无需 Python 后端） |
| `system-prompts.cjs` | 设置页系统提示词树（全局/任务覆盖编辑、默认对照与恢复）离线回归 |

## 6. 显式实测脚本（默认禁止运行）

以下位于 `backend/tests/` 的模块会读取本机 SQLite 已保存密钥并**发起真实收费 API 调用**，仅在用户明确要求做实测/对照评测时手动执行，**严禁在常规自动化测试或开发验证中默认运行**：

- `python -m backend.tests.run_jev_live_evaluation`
- `python -m backend.tests.run_jev_context_comparison`
- `python -m backend.tests.run_script_supervision_timing`
- `python -m backend.tests.run_script_supervision_agreement`
- `python -m backend.tests.run_script_supervision_optimization`

执行上述实测时，所有输出报告必须写入 `.codex-artifacts/`，且报告中不得写入真实用户故事或密钥。

### 绘制版本专项

`pytest backend/tests/test_drawing_versions.py --basetemp=.codex-artifacts/drawing-tests` 使用全新测试库、合成场景、两版独立候选和完整 API 依赖，验证版本隔离、跨版复用、改写、清空、重排、选图冲突、任务定位、旧请求拒绝及大纲决定冻结。编译建议与过期稿冲突另见 `test_image_spec_service.py`。
