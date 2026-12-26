# Comaic 工作台改造交接

这份文档记录本轮已经落地的改动，供接手代码和做回归的 Agent 使用。用户已经选定在原有六个页面内改造，保留完整创作信息，按需展开低频操作。同一份分页剧本可以画多个版本，每版的画风由作者自由填写，也可以留空。

## 1. 接手前先看

- **正式数据已经就位。** 迁移后的主库已移到 `data/comaic.sqlite3`，大纲会话检查点在 `data/outline_agent_memory.sqlite3`，图片在 `data/objects/`。日常使用 `python start.py`。这三处共同组成当前唯一在用的数据集。
- **不要再迁移或重建这套数据。** 原始主库和原始会话库已删除。两个在用的数据库文件均已从临时验证目录移入默认目录，临时启动脚本也已移除。一次性导入已经结束，应用启动没有旧库探测、补列、旧接口回退或双写。开发库的建库基线只有 [0001_initial.py](../backend/migrations/versions/0001_initial.py)。
- **工作区尚未提交。** 交接基准为 `feature/image-gen-improve` 分支的 `7dcfb34`。写入本文前有 132 个已跟踪文件发生变化，另有 11 个新增文件未跟踪。只看 `git diff` 或只检出该提交会漏掉新增实现。第 5 节列出这 11 个文件。
- **先读 [AGENTS.md](../AGENTS.md) 和[对应专题](README.md)。** 数据库、会话、图片、真实配置、日志和测试产物均留在本机。测试使用 `.codex-artifacts/` 下的独立目录，不对正式库执行建库回滚、清空或导入测试。

### 用一分钟理解数据流

```text
作者项目
  ├─ 完整大纲对话 → 作者决定 → 大纲版本与角色基准
  └─ 共享分页剧本 → 分段、页序、画面、对白、复审
       ├─ 绘制版 A → 本版外观、参考图、提示词、批次、选图、返工记录
       └─ 绘制版 B → 本版外观、参考图、提示词、批次、选图、返工记录
```

**先确定改动属于哪一层。** 改对白会同步到所有绘制版，复审走共享剧本。改 B 版画风、参考绑定或选图只作用于 B。共享改稿后，A、B 原来选定的图分别等待作者核对。作者可在 A 版沿用旧图，在 B 版单独重画。

## 2. 用户能看到的变化

继续使用原有路由。侧栏保留五个创作入口和底部设置。顶栏负责项目、绘制版本、任务和语言。绘制版本入口只在画面设定、生图准备和漫画出图出现。当前状态和阻塞原因保留在页面上，细节和批量操作按需展开。

| 页面 | 主要变化 | 代码入口 |
| --- | --- | --- |
| 故事大纲 | 左侧保留连续对话和全文搜索。右侧可读大纲全文、按目录跳章、查看完整角色设定和历史差异。创作记录能引用原话，区分待定、采用、放弃。个人笔记留在浏览器 | [OutlineWorkspaceView.vue](../frontend/src/views/OutlineWorkspaceView.vue)、[ConversationPanel.vue](../frontend/src/components/outline/ConversationPanel.vue)、[OutlinePanel.vue](../frontend/src/components/outline/OutlinePanel.vue) |
| 分页脚本 | 从确认大纲带入目标页数，允许手改。规划可看相邻情节，脚本区分别显示已写和已通过。编辑前看影响版，保存后可复审本页，复审通过再处理过期提示词 | [ScriptWorkspaceView.vue](../frontend/src/views/ScriptWorkspaceView.vue)、[ScriptPageEditorDrawer.vue](../frontend/src/components/scripts/ScriptPageEditorDrawer.vue) |
| 画面设定 | 按版管理外观、造型、场景、道具、分段绑定和参考图。支持从同一剧本的其他版勾选素材，进入本版待确认区 | [VisualSettingsWorkspaceView.vue](../frontend/src/views/VisualSettingsWorkspaceView.vue)、[ReferenceLibrary.vue](../frontend/src/components/referenceLibrary/ReferenceLibrary.vue) |
| 生图准备 | 按页码和状态筛选，查看提示词、格式及参考顺序。手改页默认受保护，可请求生成建议，对照自动稿、当前手稿和建议后再保存 | [ImageSpecWorkspaceView.vue](../frontend/src/views/ImageSpecWorkspaceView.vue)、[ImageSpecConfigDrawer.vue](../frontend/src/components/imageSpecs/ImageSpecConfigDrawer.vue) |
| 漫画出图 | 分开本页、勾选、当前筛选、全书补缺和全书操作。核对页码、每页张数与总数后提交。支持对照重画结果、撤销最近选图、返工备注、整本连看和跨批次评测 | [ImageGenerationWorkspaceView.vue](../frontend/src/views/ImageGenerationWorkspaceView.vue)、[ComicStripPreviewModal.vue](../frontend/src/components/workspace/ComicStripPreviewModal.vue) |
| 系统设置 | 保留模型与 API、生图工具、系统提示词、脚本与监督、一致性评测五组入口，以及原有测试、保存、还原和模板对比。新增八类创作任务的提示词调整说明 | [SettingsView.vue](../frontend/src/views/SettingsView.vue) |

公共布局从 [AppShell.vue](../frontend/src/components/layout/AppShell.vue)、[TopBar.vue](../frontend/src/components/layout/TopBar.vue) 和 [StageStatusStrip.vue](../frontend/src/components/workspace/StageStatusStrip.vue) 追踪。任务抽屉通过 [activityCenter.ts](../frontend/src/stores/activityCenter.ts) 和 [workspaceActivity.ts](../frontend/src/utils/workspaceActivity.ts) 定位原项目、剧本及绘制版。中英文文案同步调整了前端消息、后端稳定错误码和翻译目录。

### 系统提示词和创作记录

- [大纲对话](../backend/prompts/outline_conversation_prompt.md)与[大纲更新](../backend/prompts/outline_update_prompt.md)区分讨论和成稿，允许作者晚些决定画风。成稿请求按会话和 `request_id` 去重。只有 `accepted` 决定作为作者约束注入，确认时冻结采用记录和目标页数。待定与放弃的原话仍能通过对话历史找到。
- [角色提取](../backend/prompts/outline_character_prompt.md)区分人物和普通道具。[规划](../backend/prompts/script_planning_prompt.md)、[写作](../backend/prompts/script_writer_prompt.md)和[监督](../backend/prompts/script_supervisor_prompt.md)补充前后段衔接、占手动作、物件去向和转场检查。定向复审读取相邻页作为上下文，只处理目标页。
- [镜头规划](../backend/prompts/shot_planner_prompt.md)和[参考图提示词](../backend/prompts/reference_prompt_generation_prompt.md)强调画面可见信息、稳定身份与当页动作。数据库已有的自定义系统提示词仍优先于内置默认模板。排查提示词未生效时，先核对设置中的实际覆盖。

## 3. 存储和数据保护

ORM 见 [comic.py](../backend/models/comic.py)。[ComicRepository](../backend/repositories/comic_repository.py) 创建共享剧本时同时建立画风为空的 A 版。每个绘制版在同一主库内拥有独立的内部项目和内部剧本，用于隔离视觉资源与任务外键。内部项目不出现在作者的项目列表中。

| 存储位置 | 保存内容和写入规则 |
| --- | --- |
| `author_decision`、`outline_version` | 决定关联会话和可选消息 ID，编辑带修订号。大纲版本保存 `request_id`、`target_pages` 和确认时的 `author_decisions` |
| `drawing_version` | `script_id` 指向共享剧本，`render_project_id` 和 `render_script_id` 指向该版内部资源。名称与画风修改校验 `revision`，仅画风变动增加 `style_revision` |
| `version_section`、`version_page` | 通过稳定 ID 连接原分段、原页与绘制资源。源页内容变化增加 `source_revision`。原选图进入 `needs_review`。返工备注使用独立的 `review_note` 和 `review_revision` |
| `image_spec_compilation.page_results` | 保留逐页编译结果、原稿 ID、建议与参考清单。保存建议前重新验证当前稿和页面输入 |
| `comic_page` 与评测清单 | 绘制页保存 `selected_image_id` 和 `selection_revision`。评测快照记录逐页图片、批次、状态和修订，采用时再次比较，发生冲突整套回滚 |

### 四个容易误改的地方

1. **重排按页 ID 走。** [规划服务](../backend/services/script_plan_service.py)保护带提示词、任务或图片的页。重排要显式带原页 ID。删除受保护页会返回 `409 script.plan_history_protected`，确需删减时可另建剧本。绘制页同步在共享剧本的同一事务内完成。
2. **新建版只复制视觉设定。** 从 A 建 B 时可复制角色外观、造型、场景、道具和分段绑定。参考绑定、提示词、批次、候选与定稿从空白开始。主动复用时，新资产引用同一 `object_id`，有自己的资产 ID 和审批状态。清空画风使本版准备过期，旧手稿与图片继续保留。生成时将本版画风追加到正向词，已包含相同文本时跳过。
3. **待核对图和定稿分开。** 改稿后数据库保留旧选图指针，出图响应通过 `review_image_id` 返还待核对图。只有 `IMAGE_SELECTED` 状态计入定稿。重画追加候选。整本连看可临时补位、显示脚本对白，阅读位置按绘制版保存在浏览器。返工备注写入主库。
4. **提交与续跑使用不同依据。** 新出图要核对当前页的修订。续跑使用已有批次的冻结顺序、工具、提示词、参考和种子。整本评测可以跨批次取同一版本的选图，临时补位需显式开启。只有作者确认才会采用结果。评测后任何页的选择或修订发生冲突，返回 `409 consistency.result_stale`。

## 4. 接口变更速查

表内路径均相对 `/api`。浏览器地址栏保留作者的项目和剧本 ID。进入绘制页时，[http.ts](../frontend/src/api/http.ts) 根据当前版本转换资源路径，追加 `drawing_version_id`，切换版时取消旧请求。直接调用 HTTP 时需先取版本列表，再使用其 `render_project_id`、`render_script_id` 和该版的资源 ID。

绘制资源路由由 `require_drawing` 校验归属。缺版本返回 422，串版返回 409。全局工具、预设、目录不走该转换。写作与项目管理入口由 `authoring_only` 防止误改内部绘制资源。**作者页 ID、绘制页 ID 和可变的页码不能混用。**

| 操作 | 路径和关键参数 |
| --- | --- |
| 大纲 | `POST /outline/chat/stream` 必传 `request_id`。决定通过 `GET/POST /outline/projects/{id}/decisions` 管理。未确认且未被引用的大纲可用 `PATCH /outline/versions/{id}/target` 设置目标页数 |
| 编辑和复审 | `PUT /scripts/pages/{page_id}` 和 `PATCH /visual-settings/characters/{id}/appearance` 带 `expected_updated_at`。前者指作者页，后者指绘制版人物。`POST /scripts/{id}/review` 传非空 `expected_pages`，按页码映射到 `page_id` 和 `plan_version` |
| 版本与影响 | `GET/POST /scripts/{id}/drawing-versions` 使用共享剧本 ID。新建版传 `source_id`、`name`、`style_text`。修改用 `PATCH /drawing-versions/{id}`，带 `revision`。`GET /scripts/{id}/drawing-impact` 查看受影响页面 |
| 场景与参考 | 写作阶段的场景目录走 `/story-settings/projects/{id}/scenes`。跨版复用通过 `GET/POST /drawing-versions/{目标版}/references` 指定 `source_id`，提交时明确传 `asset_ids` |
| 返工备注 | `GET /drawing-versions/{id}/pages` 取映射。`PUT /drawing-versions/{id}/pages/{render_page_id}/note` 传 `review_note`，请求的 `revision` 取自 `review_revision` |
| 提示词 | `POST /image-specs/scripts/{id}/compile` 必传非空 `page_ids`。使用 `propose_manual=true` 只为手改页生成建议。核对参考图后通过 `PUT /image-specs/{spec_id}` 保存，采用建议时 `proposal_id` 指向对应编译记录 |
| 出图 | `POST /image-generation/scripts/{id}/generate` 的 `page_ids` 与 `expected_scope` 的键必须完全一致。值取页面列表的 `scope_revision`。单页 `/image-generation/pages/{id}/generate` 同样需要修订。批次续跑单独走 `POST /image-generation/batches/{id}/continue` |
| 选图与撤销 | `POST /image-generation/pages/{id}/images/{image_id}/select` 的查询参数 `expected_revision` 取自 `selection_revision`。`POST /image-generation/pages/{id}/selection/restore` 在请求体中核对当前图片与修订，并恢复之前的状态 |
| 一致性评测 | `GET /consistency-evaluations/batches/{id}/readiness` 预览清单，`POST /consistency-evaluations/batches/{id}` 提交。整本评测使用 `whole_book`，补位使用 `include_previews`，预览校验使用 `expected_source_hash` |

旧参数 `overwrite_manual`、仅提供 `page_nos` 的复审、缺失页范围的批量提交都应被拒绝。生图运行记录使用 `external_request_id`。长任务继续通过后台 Job 执行，逐 token 的大纲对话保留 SSE。详细契约见 [前端与 API](frontend-and-api.md)。

## 5. 新增文件和排查路线

| 新增文件 | 职责 |
| --- | --- |
| [backend/api/author_decisions.py](../backend/api/author_decisions.py) | 会话决定、原话来源和目标页数 |
| [backend/prompts/author_decisions.md](../backend/prompts/author_decisions.md) | 将已采纳决定注入创作上下文 |
| [backend/api/drawings.py](../backend/api/drawings.py) | 绘制版、影响查询、返工备注、参考复用和路由依赖 |
| [backend/services/drawing_service.py](../backend/services/drawing_service.py) | 版本变更、画风快照和正向词组合 |
| [backend/repositories/drawing_repository.py](../backend/repositories/drawing_repository.py) | 内部资源创建、归属校验、同步、复用与并发写入 |
| [backend/tests/test_drawing_versions.py](../backend/tests/test_drawing_versions.py) | 双版隔离、手改与重排、旧请求拒绝、决定冻结、参考复用 |
| [frontend/src/api/drawings.ts](../frontend/src/api/drawings.ts) | 版本列表、创建、修改、页映射与备注请求 |
| [frontend/src/assets/styles/workspace.css](../frontend/src/assets/styles/workspace.css) | 共享布局、信息层级与窄屏样式 |
| [frontend/src/components/layout/DrawingPicker.vue](../frontend/src/components/layout/DrawingPicker.vue) | 版本切换、画风输入、参考复用和最近版本恢复 |
| [frontend/src/components/outline/AuthorRecords.vue](../frontend/src/components/outline/AuthorRecords.vue) | 引用对话和维护创作决定 |
| [frontend/src/components/workspace/ReworkList.vue](../frontend/src/components/workspace/ReworkList.vue) | 按绘制页定位、写入和移除返工备注 |

**优先排查位置**

- 版本串写或定位异常，先查 `DrawingPicker.vue`、`http.ts` 和 `DrawingRepository.owns()`，再查 [任务定位字段](../backend/jobs/models.py)。任务返回作者可见的定位信息，后台执行使用实际绘制资源。
- 过期判定或手稿被覆盖，查 [ImageSpecService](../backend/services/image_spec_service.py) 的 `spec_stale_reasons`、`proposal_id` 校验和 [编译任务](../backend/jobs/handlers/image_spec_compile.py)。当前输入快照包含版本的道具目录，修改未使用道具也可能使更多页面出现待更新提示。
- 出图范围或续跑异常，查 [ImageGenerationService](../backend/services/image_generation_service.py) 的 `scope_revision` 和冻结的 `page_order`。选图被旧评测覆盖时，查 [评测写入事务](../backend/repositories/consistency_evaluation_repository.py) 中的条件更新。
- 验证版本隔离时用完整 FastAPI 应用。部分单路由单测用 [isolated_resource_router](../backend/tests/job_test_helpers.py) 覆盖了绘制版依赖，不能单独证明生产入口拒绝串版。

## 6. 验收记录

以下是交接前已完成的验证。真实创作使用 10 页样本、付费模型和 ComfyUI。自动化浏览器测试单独使用隔离数据。

| 验证 | 实际观察 |
| --- | --- |
| 多轮大纲 | 两轮讨论保留四条可见消息，未新增大纲。第三轮成稿后共六条消息。重放同一成稿请求仍只有一个版本。确认时仅冻结已采用决定，目标为 10 页 |
| 同剧本双版 | A、B 各 10 页均有候选。A 有 11 张候选，人工选定 2 页。B 有 10 张候选，人工选定 1 页。B 先试画第 10 页，再补其余 9 页，实测暂停、切换版本和续跑 |
| 返工与连看 | B 版记录返工并刷新后仍存在，A 版没有该备注。冷启动跳到第 6 页，刷新可恢复位置。开启临时补位、显示对白不增加定稿数 |
| 隔离副本验证 | 手改第 6 页后重编，旧稿保留，生成建议带两张参考图。确认参考图后才能保存。清空 B 的画风使 B 的 10 页准备过期，A 保持有效。两版的候选与已选图数量均未减少 |
| 正式库切换 | 停服后将两个数据库文件移入默认目录，移动前后各自的文件哈希一致。379 个存储对象按大小和内容哈希核对。标准启动后，两版共 21 张候选图均能经前端代理访问 |
| 自动回归 | 后端 749 项通过，另有 1 条 LangChain Beta 警告。前端 286 项通过。类型检查、Lint、生产构建通过。浏览器流程 13 项通过，布局检查 9 项通过 |
| 数据库 | SQLite 独立空库升级、差异检查、回滚、再升级和复查通过。PostgreSQL 尚未实机验证 |

验证边界见 [测试手册](testing-and-verification.md) 和 [浏览器测试说明](../frontend/tests/e2e/README.md)。本轮未重新跑 100 页。连看的文字核对展示脚本对白，没有对成图做 OCR。上述结果覆盖流程和数据保护，不代表每页画质或文字准确性都通过了人工验收。

### 离线复查命令

从仓库根目录执行。浏览器两套测试共用端口，需串行运行。下面的构建命令将输出限制在专用测试目录。仓库的 `npm run lint` 自带自动修复，复查后应检查工作区差异。

```powershell
conda activate comaic
git status --short --ignore-submodules
python -m pytest backend/tests --basetemp=.codex-artifacts/pytest-handoff

Push-Location frontend
npm run type-check
npm run test:workspace
npm run lint
npm run build -- -- --outDir ../.codex-artifacts/simplicity-frontend-build --emptyOutDir
Pop-Location

node frontend/tests/e2e/simplicity.cjs
node frontend/tests/e2e/workspace-layout.cjs
git diff --check
```

如果只排查绘制版本，优先执行 `python -m pytest backend/tests/test_drawing_versions.py backend/tests/test_image_spec_service.py --basetemp=.codex-artifacts/pytest-drawing-handoff`。浏览器流程使用真实 FastAPI 和隔离 SQLite，替换外部模型、生图与指标运行时。布局测试使用模拟服务。两者都无需连接正式库或付费服务。
