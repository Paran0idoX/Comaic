# 工作台简化 E2E

`simplicity.cjs` 启动无头浏览器、真实前端和 FastAPI，使用独立 SQLite。
测试只替换 ShotPlanner、ComfyUI 和一致性指标运行时，不调用真实收费服务；所有 HTTP 请求、SSE、编译、审批、绑定、评测入库、人工采用和冻结校验仍走业务代码。套组采用后再手动换图，检查旧评测无法覆盖新选择，整本清单可以跨批次读取逐页定稿。
测试服务器禁止外部 HTTP 调用，会话记忆、原图、候选、数据库、截图及 trace 都写入新的 `.codex-artifacts/simplicity-e2e-*` 目录。

先构建页面（额外的 `--` 用于现有 npm-run-all 参数转发）：

```powershell
cd frontend
npm run build -- -- --outDir ../.codex-artifacts/simplicity-frontend-build --emptyOutDir
cd ..
node frontend/tests/e2e/simplicity.cjs
```

运行环境需要 Python 后端依赖和 Playwright。仓库不为此新增 npm 依赖；可以通过环境变量指定已有运行时：

- `COMAIC_TEST_FRONTEND_BUILD` 可指定已构建前端的绝对目录，简化流程和工作区布局测试默认使用 `.codex-artifacts/simplicity-frontend-build`。
- `COMAIC_TEST_PYTHON`：Python 可执行文件，默认 `python`。
- `PLAYWRIGHT_MODULE_PATH`：已有 `playwright` 模块目录，默认使用 Node 模块查找。
- `COMAIC_BROWSER_EXECUTABLE`：可选浏览器可执行文件，例如已安装的 Edge；默认使用 Playwright Chromium。

使用端口 `18124` 和 `15274`，退出时关闭本次启动的服务。请确保这两个端口空闲。

覆盖脚本完成后的生图准备入口、未准备禁止出图、按所选格式单轨准备 Prompt、仅生成缺图页、选择页面重画、过期提示词零提交、造型和场景保存并应用、仅存草稿、取消模式选择、冻结原图变动拒绝以及工具变更后的旧冻结批次续跑。
另验证设置统一编辑工具并保留 binding/能力声明，漫画出图和批量参考图只选择已有工具；缺少参考图有提示但可生成，错误配置零上传零提交；低于评测参考值仍可人工采用整套候选，逐页选图不依赖评测。
报告位于测试目录 `report.json`，浏览器 trace 位于 `trace.zip`。图片输出为普通测试色块，评分返回固定的低分，不评估真实生成质量或指标准确性；FastAPI lifespan 后台 Job 框架与租约对账的启动及付费 Provider 的真实连通性不在这项测试范围内。

Jev 设置与脚本监督专项验收：

```powershell
cd frontend
npm run build -- -- --outDir ../.codex-artifacts/jev-frontend-build --emptyOutDir
cd ..
node frontend/tests/e2e/jev.cjs
```

沿用 Python、Playwright 和浏览器运行时变量。后端使用端口 `18125`，前端使用随机端口，启动 FastAPI lifespan 和独立 SQLite；不读取业务数据库。覆盖保存、重载、保留/清空 Key、临时测试与错误文案、默认聊天配置隔离、批量混合复审与局部修订、单页、人工复审不改写、暂停取消和继续生成、中英文窄屏布局。截图、Profile、日志和报告只写 `.codex-artifacts/jev-e2e-*`；不采集可能包含凭据的浏览器 trace。规划、Writer、Jev 和备用 LLM 都使用合成响应，真实 TypeSafe 协议另由后端客户端测试及显式实测入口验证。

另覆盖角色长短卡片的顶部对齐、字段间距、窄屏滚动，以及最终提示词语言仅在生图准备中选择、出图复用已准备结果和重新准备其他语言后的冻结续跑。提示词规划使用预先编写的模拟响应，不验证真实模型生成质量。

`workspace-layout.cjs` 使用纯内存 API 检查全部工作区及主要弹窗：项目、脚本编辑、服装与场景、参考图上传与生成、批量参考图三个步骤、提示词规则、候选图、生成记录及生图工具配置。它验证 1440、1280 和 390 像素宽度下的页面溢出、弹窗滚动与底部操作，并检查信息图标的悬停、键盘聚焦和点击，以及英文界面。

完成上述构建后运行：

```powershell
node frontend/tests/e2e/workspace-layout.cjs
```

测试使用相同的运行时环境变量和端口，需与 `simplicity.cjs` 顺序执行。截图、报告与 trace 保存到 `.codex-artifacts/workspace-layout-*`，不读取本机业务数据库。

快速选图的专项离线验收：

```powershell
node frontend/tests/e2e/reference-quick-picker.cjs
```

它复用上述构建、运行时变量和端口，运行前检查端口空闲，并创建 40 个内存场景。覆盖最新与历史候选、上传草稿、场景版本隔离、大图预览、键盘选图、失败重试、确认后自动前进、人物停留、同用途旧图退回候选并可无重复转存地重新确认、末尾不循环、刷新定位及中英文布局。
另覆盖同一人物多选造型的批量生成：脸部只生成一组，身体任务分别冻结造型；快速选图按造型筛选、切换和确认，确认一种造型不会撤回另一种造型的图片。批量任务展开后的请求数及中英文手机布局也一并检查。
另检查 1440、1280、390 和 360 像素宽度，包括手机短视口及英文界面，确保图片上的“确认可用”按钮完整显示、图片独立滚动、切换后回到首排及底部操作可见。截图、报告和 trace 保存到 `.codex-artifacts/reference-quick-picker-*`；与其它 E2E 顺序运行，不调用真实 Provider。

漫画快速选图的专项离线验收：

```powershell
cd frontend
npm run build-only -- --outDir ../.codex-artifacts/comic-quick-frontend-build --emptyOutDir
cd ..
node frontend/tests/e2e/comic-quick-picker.cjs
```

沿用上述 Playwright 和浏览器环境变量，也可通过 `COMAIC_TEST_FRONTEND_BUILD` 指定已有构建目录。测试使用随机端口的静态服务，全部 API 由浏览器拦截为内存数据，不需要 Python 后端。覆盖候选预览、键盘高亮、终稿同步、空页跳过、失败重试、自动前进、末页停留、页面搜索和中英文窄屏布局；浏览器 Profile、截图、报告及 trace 均保存到 `.codex-artifacts/comic-quick-picker-*`。
# 脚本监督规则验收

`jev.cjs` 同时覆盖规则设置与只读试审：内置开关、恢复默认同时重置上下文并保留开关、上下文全选/仅本页/保存重载、编辑文本保留选择、附加规则保存和删除、未保存表单试审、逐条概率与用量和耗时、Jev/LLM 路由、全关闭来源及结构校验、并发快照及共享十个调用名额、暂停继续和取消试审。新增证据路径与原文展示、依据不足的中英文文案及窄屏布局，并验证生产复审与试审同一协议、依据不足不调用 Writer。后端使用真实 API、SQLite 和 SSE，模型使用合成响应；所有测试数据库、浏览器 Profile、截图与报告写入 `.codex-artifacts/jev-e2e-*`。沿用 Jev E2E 的构建与运行时变量。

显式的真实模型耗时对照从仓库根目录运行，仅使用固定中文合成页面：

```powershell
python -m backend.tests.run_script_supervision_timing --limit 40
python -m backend.tests.run_script_supervision_timing --batch --output .codex-artifacts/script-supervision-batch-timing.json
```

该入口读取本地已保存的 Jev 和当前聊天配置，会产生真实模型调用；不在自动化测试中执行，也不保存设置、改写页面或更新审查状态。每个样本分别实际运行纯 LLM 和 Jev 加必要 LLM 复审，交替顺序，包含正常结构化重试。单页使用固定开发集 40 页；分段使用相同设定的合法、混合、违规三组四页分段。报告只含合成样本 ID、耗时、来源和用量，写入 `.codex-artifacts/`；重复运行同一输出路径复用已完成结果，重新测量请指定新路径。

逐规则一致度与阈值的显式分析使用同一固定 80 例：

```powershell
python -m backend.tests.run_script_supervision_agreement
python -m backend.tests.run_script_supervision_agreement --production-reference .codex-artifacts/script-supervision-agreement.json --output .codex-artifacts/script-supervision-production-agreement.json
python -m backend.tests.run_script_supervision_agreement --probes --output .codex-artifacts/script-supervision-context-probes.json
```

第一步对所有页面执行 Jev 和逐项 LLM 只读试审；第二步复用同批 Jev，另运行生产入口审查，比较两次调用的结论。当前生产与试审共用逐规则协议，第二步只反映重复调用波动。第三步固定边界样本、每种上下文重复三次，区分上下文影响与运行波动。均会调用真实模型，仅读取本地配置；不调用 Writer、不修改规则或页面、不自动调整阈值。预置期望只标注每页目标规则，尚未由用户人工复核；不能把 LLM 当作标准答案，也不能把未标注的其它规则一致率当作准确率。

脚本监督一致性优化对照：

```powershell
python -m backend.tests.run_script_supervision_optimization --variant optimized --output .codex-artifacts/supervision-optimization.json
python -m backend.tests.run_script_supervision_optimization --variant optimized --boundaries --output .codex-artifacts/supervision-boundaries.json
```

使用原八十例作为回归集，另有四十例独立验收集（每项规则五例，合法/违规/依据不足为 2/2/1），期望和证据在改动前固定。每例交替执行纯 LLM 与完整 Jev 路由，包含正常结构化重试；九个重点边界各重复三次，其中八个合法、一个违规。报告区分预置期望、模型失败、Jev 自动放行、LLM 最终放行及依据不足，记录返回的用量、逻辑调用数和墙钟 P50/P95。SDK 重试的 HTTP 次数和失败请求未返回的用量不伪造为实测值。

三组对照必须冻结两份不含 `.env`、数据库和个人配置的源码：改动前的副本运行 `--variant baseline` 和 `--variant isolated`；改动后的副本运行 `--variant optimized`。`isolated` 只移除旧模型的全局提示词。将 `PYTHONPATH` 指向对应副本，`DATABASE_URL` 指向本机已保存配置的 SQLite，并从该副本运行模块；输出使用 `.codex-artifacts/` 下的绝对路径，避免当前工作目录误加载另一组源码。报告保存模型名、阈值、规则及提示词哈希，重复同一输出路径仅在配置哈希一致时续跑。当前源码中的 Supervisor 已主动隔离全局提示词，不能将当前源码标成旧基线。

`simplicity.cjs` 使用真实共享剧本和独立绘制版，按版本读取页面修订后核对请求路径、范围和结果。`workspace-layout.cjs` 使用独立模拟服务检查六页布局和窄屏入口。两者共用测试端口，串行运行，测试数据库、浏览器目录和报告均写入 `.codex-artifacts/`。
