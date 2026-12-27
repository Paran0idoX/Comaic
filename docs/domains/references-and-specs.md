# 业务域规范：画面设定、参考原图与 ImageSpec

本文档覆盖脚本视觉设定派生、独立参考原图库、参考图正向提示词直出流水线、确定性按页选图及按需单轨 ImageSpec 编译约定。

## 1. 项目级画面设定与服装草稿派生

核心文件：`backend/services/visual_settings_service.py`、`backend/services/script_plan_service.py`。

- **无脚本也可提前维护与删除保护**：项目角色造型（`OutfitVariant`）、项目固定场景（`ProjectScene`）、项目固定物品（`ProjectProp`）及参考素材库均归属项目，可在创建剧本之前直接维护；选择具体剧本后可同步管理该剧本的分段角色造型绑定。场景与物品均提供 `/usage` 引用查询接口，已有参考素材或参考图生成任务引用的物品不允许硬删除（返回 `409 visual.prop_in_use`），引导改为归档。
- **分段规划确认时自动派生造型草稿**：
  - 确认剧本分段规划（`POST /api/scripts/{id}/plan/confirm`）时，根据分段角色的当前服装、配件与项目角色默认色彩自动派生 `OutfitVariant(DRAFT)`；相同角色（`character_id`）的相同造型按内容 key 复用；已有人工绑定不得被自动派生覆盖。
  - **只有 `APPROVED` 状态的服装版本、固定场景和参考图才进入最终 ImageSpec**。
- **“保存并应用” vs “仅存草稿”**：
  - 从具体分段角色编辑服装时，“保存并应用”在同一事务内新增已确认版本并绑定到明确目标；须校验编辑时的原绑定，冲突则整体回滚。
  - 从造型库新增或选择“仅存草稿”不修改绑定，也不自动应用到其它分段。

## 2. 独立参考原图与强类型归属模型

核心文件：`backend/services/references/generation_service.py`、`backend/services/references/catalog.py`。

- **存储原则**：只保存独立原图，**不生成拼板（collage）**；所有上传与生成的原图经 `ImageIngestService` 校验解码后按内容寻址写入 `ObjectStore`，并通过 `object_id` / `object_url` 访问。
- **内置三类与强类型外键（`VisualEntityType = character | scene | prop`）**：
  - **人物**：`visual_asset.character_id -> project_character.id`；用途为 `identity_face`、`identity_full_body`、`identity_side`、`identity_back`；身体图可用 `outfit_variant_id` 标注当前造型。
  - **场景**：`visual_asset.scene_id -> project_scene.id`；用途为 `scene_master`；固定场景不再拆成三套表，场景设定与参考图统一归属 `ProjectScene`。
  - **物品**：`visual_asset.prop_id -> project_prop.id`；用途为 `prop_reference`。
  - 数据库通过 `CheckConstraint` 保证 `visual_asset` 与 `reference_generation_task` 仅有一个外键非空且与 `entity_type` 严格一致。
- **互斥确认规则**：
  - 同一项目、对象、用途及适用范围下，最多允许 **1 张** 已确认参考图。
  - 确认新图时，同槽旧图在同一事务中退回 `DRAFT` 候选（不删除、不归档）；再次确认旧生成图时复用已有素材，不重复转存。
  - 互斥维度：人物脸部按“人物 + 用途”互斥，人物身体图额外按造型互斥；场景与物品按所属 `scene_id` / `prop_id` 互斥。
  - `promoted_asset_id` 仅表达转存关联，候选是否已确认必须读取关联素材的当前状态。

## 3. 参考图正向提示词流水线（Direct Prompt Cache）

人物参考图各视角和单页 ShotPlanner 共用英文名要求。脚本或设定明确指向已有动漫角色时，每个入镜角色的官方或通用英文名必须作为独立标签写入 `tag` 列表或 `hybrid` 第二段标签行，中文输出也保留英文名。原创、身份不明或未入镜的人物不补名，纯自然语言模式不受影响。两种含标签格式的参考词缓存和镜头计划来源 Hash 纳入各自的输出语言协议。

核心文件：`backend/agents/reference_prompt_agent.py`、`backend/models/reference_prompt.py`、`backend/services/references/profiles.py`、`backend/repositories/reference_prompt_cache_repository.py`、`backend/services/negative_prompt_resolver.py`、`backend/services/reference_prompt_service.py`、`backend/jobs/handlers/reference_prompt_batch.py`。

- **流水线**：`source settings → direct per-view positive prompt cache → manual review → frozen generation (+ unified global negative prompt)`。
- 首次准备按本次冻结的 `prompt_type`（`tag` / `natural_language` / `hybrid`）与 `output_language`（`zh` / `en`）调用当前 active 语言模型直接生成各视角正向提示词（人物 4 视角 `identity_face` / `identity_full_body` / `identity_side` / `identity_back`，场景 `scene_master`，物品 `prop_reference`），写入强外键缓存表 `reference_prompt_cache`（不再维护视觉事实树或逐视角负向词）；当请求指定了服装造型（`outfit_variant_id`）且包含服装条目时，`build_source_fields()` 自动剥离角色默认服装与默认色彩摘要，防止居家/默认服装词污染换装参考图提示词。任务系统提示词（`SystemPromptKey.REFERENCE_PROMPT`，默认模板 `reference_prompt_generation_prompt.md`）已纳入设置页可配置白名单，在短会话规划阶段冻结传给 `ReferencePromptAgent`；模板要求只描述静态外观特征，保持风格中立（不附加画风、渲染媒介或质感约束，以适配写实、二次元等不同生图模型），并禁止描写任何神态、表情、情绪、眼神/目光、动作或手持互动；其中 `identity_face` 保留简洁常规衣领与自然肤质（不裸肩、不过度磨皮），`scene_master` 保持建筑构件符合常识、地面桌面整洁无临时杂物。
- 预览结果直接填充到各视角正向提示词框供人工编辑；源设定、格式、语言或自定义系统提示词变更会使缓存失效；准备失败须保留人工编辑并阻止提交。批量弹窗阶段 1 支持单个视角「重新准备」、多视角单个对象「重试/重新生成此对象」与顶部「全部重新生成」（均传 `refresh_prompts: true` 跳过缓存强制重算）。
- **统一全局负向词注入与本次可编辑**：参考图不让 AI 生成负向词；单次与批量参考图提交接口接收可选 `negative_prompt` 与 `negative_prompt_preset_id`，创建冻结 `applied_spec` 时统一调用 `resolve_unified_negative_prompt(..., tool=tool)` 按所选工具 `prompt_type` 从全局负向词预设带出（若工具未绑定 `prompt.negative` 或 `negative_prompt_field_name` 且未显式覆盖，自动跳过全局负向词，避免 CFG=1 工作流产生无意义降级警告），支持本次临时修改或清空（仅作用于本次任务，不改写全局预设）并记入 `ReferenceGenerationRun.negative_prompt`。
- **默认参考图分辨率、高分辨率边界与多角度自动参考源**：默认参考图尺寸为 `identity_face` `1024×1024`、`identity_full_body` / `identity_side` / `identity_back` `896×1344`、`scene_master` `1024×1536`、`prop_reference` `1024×1024`（前后端一致），单边自定义尺寸统一支持 `256–6144` 像素内的 32 倍数且总像素不超过 `2500 万`（覆盖 1K / 2K 4MP / 3K 8MP / 4K 16MP 各类生图模型）。人物参考图 `AUTO` 模式生成全身/背面等非脸部视角时，在工具容量允许范围内自动按序附带已确认的 `identity_face` 与 `identity_side`（自动排除当前生成视角本身）。
- **异步两阶段预览与后台批处理（`reference_prompt_batch`）**：
  - `ReferencePromptCacheService` 全链路异步化（无 `asyncio.run(`）：将短会话规划（`prepare_plan`）、无会话异步模型生成（`generate_prompts`）与短事务落库（`commit_prepared`）解耦。单项预览 `POST /api/references/projects/{id}/prompt-preview` 保持短请求同步返回 `200`。
  - 批量提示词准备 `POST /api/references/projects/{id}/prompt-preview/batch` 同步校验项目存在、数量上限（1–100）与槽位去重，单事务创建 `reference_prompt_batch` 后台 Job（`llm` 通道，`target_type="comic_project"`）并返回 `202 { job }`（同项目活跃期重复提交返回 `409 job.already_active`）。
  - `ReferencePromptBatchHandler` 按主体串行加锁防止同人物多造型并发重复生成，同时对不同主体保持上限为 5 的有界并发（先拿主体锁再拿并发槽，避免同人物队列饿死其它主体）；单项错误隔离为稳定 `error_code`（不写本地化原文），支持 `POST /api/jobs/{id}/suspend` 协作取消与 `ctx.db_if_lease_active()` 失租写库控制。
- 单次与批量参考图任务的创建、执行和续跑都消费冻结的正/负向提示词与参考图输入，**运行期间不再调用语言模型**。
- 参考图生成任务通过 `backend/jobs`（`render` 通道，`ReferenceGenerationHandler`）后台串行执行：创建与续跑单事务提交返回 `202 { job, task }`（批量返回 `{ items: [{ job, task }, ...] }`），进度订阅与暂停统一走 `/api/jobs/{id}/events` 与 `/api/jobs/{id}/suspend`；暂停等待当前外部请求完成保存后停止提交后续视角，续跑为同一任务新建审计 Job（活跃期重复提交返回 `409 job.already_active`）。`complete_run_artifacts` 对 `comfyui` / `openai_images_compatible` 严格校验返回像素宽高，对仅支持 `imageConfig.aspectRatio` 的 `gemini_generate_content` 跳过精确像素宽高校验（按实际尺寸入库）。
- 批量生成弹窗阶段 2（`ReferenceBatchGenerator.vue`）的进度条百分比仅按 `completed / total` 计算，与「`{completed} / {total}` 已完成」文案一致；子任务卡片在 `failed > 0` 时单独展示失败数，且长标题不挤压右侧状态徽章。

单项和多项参考词编辑器都以实际用途名绑定活动标签。改变用途集合时保留有效的当前项，否则定位第一项。提示词模板区分长期身份和当前动作，按实际输入顺序描述参考图。

## 4. 按页选图规则（ShotPlanner & ReferenceSelectionService）

核心文件：`backend/agents/shot_planner_agent.py`、`backend/services/references/selection.py`。

- **职责分离**：`ShotPlanner` 在单次结构化调用中同时产出参考选图元数据（人物 `reference_view` / `reference_framing` / `depth_order` / `visible_prop_keys` / 可选 `region`、场景 `background_visible` / `visible_prop_keys` 与 `control_requirements`）以及目标 `prompt_type` 的 `positive_prompt`，**不挑选 `asset_id`，不增加逐图视觉 AI，不生成负向词**。可见物品 key 必须属于输入目录，不入镜的持有物不自动选图。
- **用途回退顺序**（先匹配类别，再取最新确认版本）：
  - 脸部特写：`[脸, 全身]`（不附加全身辅助图，专注高清人脸）
  - 半身/中景镜头：`[脸, 全身]` 作为主参考优先占前排槽位保护人脸一致性，同时在存在已确认全身图时将其作为辅助穿搭参考（`reference.selection.body_outfit_detail`，优先匹配本页造型）
  - 全身/未知：`[全身, 脸]`（附带 `identity_face` 辅助细节图）
  - 侧面：`[侧面, 全身, 脸]`
  - 背面：`[背面, 全身, 侧面]`（不回退至正面脸部图，避免正面大头照条件污染背面视角）
- **造型与场景隔离**：
  - 明确属于不同造型的身体图必须排除；未标造型的身体图仅作身份/视角参考，不能覆盖本页确认服装。
  - 每个人物最多选 **1 张主图 + 1 张辅助图**；**背面镜头不加脸部辅助图**。
  - 场景只选用当前绑定 `project_scene.id` 下的已确认 `scene_master` 参考图。
- **统一排序与 `reference_plan`**：
  - 排序顺序：先按 ShotPlan `depth_order`、`character_key` 排全部人物主图 → 人物辅助图 → 入镜场景 → 按 key 排列的可见物品。
  - 每次单轨编译生成该格式下的 `reference_plan`，记录 `asset_id/version`、原图 metadata、owner、purpose、`reason/reason_code`、priority、`is_primary/is_required` 以及 omitted/fallbacks/warnings；中文界面通过稳定 `reason_code` 翻译，Provider 侧使用自然语言 `reason`。
- **可选增强原则**：不提供普通/严格模式选择；缺少参考图时发出警告并保留文字生成，不要求四类人物图齐备或独立服装图。但实际入选发送的原图在提交前必须校验文件可读且 SHA256 未变。

## 5. ImageSpec 按需单轨编译与失效机制

核心文件：`backend/services/image_spec_service.py`、`backend/services/image_spec_compilers.py`、`backend/jobs/handlers/image_spec_compile.py`。

- **按需单轨模型无关 Prompt**：统一使用 `ImagePromptType`（`tag`、`natural_language`、`hybrid`），**不得以具体图片模型、checkpoint 或模型家族做业务分支**。
  - 每次编译只生成用户选定的 **1 种 `prompt_type`**（前端默认对齐当前默认生图工具的 `prompt_type`），每页仅发起 **1 次 LLM 调用**并落库 **1 条正向 `ImageSpec`**；切换不同格式工具时再按需编译目标格式即可，同页不同格式独立共存，同页同类型只保留 1 条当前有效规格。
  - `ImageSpec` 只保存正向提示词与参考图方案，不保存 `negative_prompt` 或 `negative_prompt_preset_id`。
  - 全局 Negative Prompt preset 在「设置 → 生图工具」统一管理（允许 `tag_content` 或 `natural_language_content` 单独留空，至少一项非空；初始化默认提供中文默认预设与英文备选预设），出图提交时按工具 `prompt_type` 解析注入（`hybrid` 按“自然语言 + 换行 + tag”拼接非空部分）；ShotPlanner 规则预设仍在生图准备页管理。
- **确定性逐页上下文**：
  - 组合项目级 `project_character`、分段级 `script_section_character`、项目级 `project_scene`、已批准视觉资产、单页 4 字段脚本与本页 `scene_conditions`（固定场景与本页条件分别组织）。
  - **按页直接构建确定性上下文**，上下文与 Hash 直接保存在 `page_shot_plan.context` / `context_hash` 与 `image_spec.context_hash` 中；动作、表情、湿衣/破损等本页变化由 `visual_description` 与 `temporary_state` 直接表达。
- **单页人工创建/微调与覆盖保护（`ImageSpecSource.MANUAL`）**：
  - 支持不依赖 LLM 配置或前置 `ShotPlan`，直接为单页指定 `prompt_type` 从零创建手工规格（`POST /api/image-specs/pages/{page_id}`，返回 `201`，对齐当前页面 `context_hash` 并在页面为 `PLANNED` / `SCRIPT_READY` 时推进至 `SPEC_READY`）。
  - 支持对单页指定格式的 `ImageSpec` 进行人工微调（`PUT /api/image-specs/{spec_id}`）：修改 `positive_prompt` 并从本项目已确认的 `visual_asset` 中增删重排 `reference_asset_ids`，追加保存为 `source=manual` 版本并对齐当前页面 `context_hash`。
  - 编译请求必须提供非空 `page_ids`。默认跳过手改页，`propose_manual=true` 可生成独立建议。
  - 调用 `POST /api/image-specs/{spec_id}/reset` 可放弃人工微调，基于同页同类型最近一次 `compiled` 版本恢复为自动编译规格。
- **输出语言与显式准备边界**：
  - 单页请求在脚本和设定之后明确本次输出语言。选择英文时，描述式正文、标签式标签及混合式的正文和标签均要求使用英文，结构化 key 保留原值。
  - 生图准备通过 `output_language`（`follow_ui` / `zh` / `en`，省略时跟随全局默认）在提交编译时解析并冻结为 `zh` 或 `en`。`ShotPlannerAgent` 直接按冻结语言与目标 `prompt_type` 一次输出选图元数据与 `positive_prompt`（`output_language` 与 `prompt_type` 均纳入 `ShotPlan` 缓存隔离），不再做模板二次拼接或二次翻译调用，也不修改源脚本和设定。
  - 目标 `prompt_type` 的 `ImageSpec` 编译成功后，页面状态更新为 `ComicPageStatus.SPEC_READY`。
  - **漫画出图只消费已有且未过期的 ImageSpec**，绝不自动调 LLM 补齐、翻译或重新准备。
- **逐页来源 Hash 与局部失效**：
  - 脚本文本、绑定角色/场景、本页 `scene_conditions`、素材确认/撤回/版本/归属/造型关联变化均进入逐页来源 Hash（负向词预设变更不会使 `ImageSpec` 失效）。
  - 变更仅使受影响页的准备过期，原选图保留为待核对，既有候选图保留，且不影响已冻结出图批次；再次准备时，来源 Hash 与目标 `prompt_type` 相同的页面复用已有 ShotPlan 与规格。
- **后台执行与并发安全**：
  - ImageSpec 编译通过 `backend/jobs` 的 `llm` 通道执行（`ImageSpecCompileHandler`）：`POST /api/image-specs/scripts/{script_id}/compile` 在单事务内校验脚本审查状态与预设、冻结页面快照与预设快照（严禁写入 API Key）、按 `active_key = "image_spec_compile:script:{script_id}"` 互斥建 Job 并返回 `202 { job, task }`（重复提交返回 `409 job.already_active` 且不残留孤儿编译记录）。
  - 并发镜头规划（`plan_page_from_snapshot`）只操作不可变快照字典，绝不共享 SQLAlchemy `Session`；`ShotPlannerAgent` 输入按“共享协议与控制在前、单页脚本在后”排布，后台批量编译使用 `AdaptiveConcurrencyController` 自适应限流并启用 `PrefixCacheWarmupGate` 预热前缀缓存，在 Job `result.llm_usage` 汇总缓存命中率；每页编译落库经 `ctx.db_if_lease_active` 打开独立短会话并检查 `run_token` 租约。
  - 调用 `POST /api/jobs/{id}/suspend` 可在 `<1s` 内取消在途 LLM 规划任务并将编译状态置为 `suspended`，已完成页面保留供后续续跑；租约过期对账转为 `suspended`（`image_spec.compilation_interrupted`），不写入本地化原文。
- **底模与采样器边界**：底模、LoRA、采样器完全交由 ComfyUI workflow 管理，不进入项目数据模型或资产角色枚举。

## 对照与复用

画风修订只影响本版准备和参考提示词缓存。新建版复制外观、造型、场景及分段绑定，参考图需显式导入或上传。跨版复用按同剧本、对象 key 和造型版本核对归属，新的待确认资产引用原 `object_id`。确认后只替换当前版的同用途绑定。

编译结果按页区分已更新、复用、保护手稿、生成建议、待处理和失败。对照界面显示最近自动稿（若存在）、手稿与建议，文字可合并，参考组需重新确认。`PUT /api/image-specs/{spec_id}` 可带 `proposal_id`。若当前稿或生成建议时的页面输入已变化，拒绝覆盖。重置同样验证原稿 ID。
