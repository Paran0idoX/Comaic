# 业务域规范：画面设定、参考原图与 ImageSpec

本文档覆盖脚本视觉设定派生、独立参考原图库、参考图提示词流水线、确定性按页选图及三类 ImageSpec 编译约定。

## 1. 项目级画面设定与服装草稿派生

核心文件：`backend/services/visual_settings_service.py`、`backend/services/script_plan_service.py`。

- **无脚本也可提前维护**：项目角色造型（`OutfitVariant`）、项目固定场景（`ProjectScene`）、项目固定物品（`ProjectProp`）及参考素材库均归属项目，可在创建剧本之前直接维护；选择具体剧本后可同步管理该剧本的分段角色造型绑定。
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

## 3. 参考图提示词流水线（Cached Visual Summary）

核心文件：`backend/agents/reference_visual_agent.py`、`backend/services/references/profiles.py`、`reference_prompt_service.py`、`backend/services/references/prompt_compiler.py`、`backend/jobs/handlers/reference_prompt_batch.py`。

- **流水线**：`source settings → cached visual summary → per-view compilation → manual review → frozen generation`。
- 首次准备按本次冻结的 `output_language`（`zh` / `en`）调用当前 active 语言模型提取视觉摘要并缓存（`reference_visual_profile.output_language` 纳入 `source_hash`，切换语言独立缓存重建，同语言切换视角、工具或尺寸复用缓存摘要）。提炼任务提示词（`SystemPromptKey.REFERENCE_VISUAL_EXTRACTION`，默认模板 `reference_visual_extraction_prompt.md`）已纳入设置页可配置白名单，在短会话规划阶段冻结传给提炼 Agent，并在尾部追加语言协议（保留英文 snake_case `attribute` 与原文 `source_excerpt` 不翻译）。
- `ReferencePromptCompiler` 与 `_apply_reference_generation_prompt` 配套双语构图与参考输入协议（`reference_visual_framing_zh.json`、`reference_generation_input_protocol_zh.json`）；单项预览、批量准备与单次/批量参考图生成接口均接受可选 `output_language` 并在提交时冻结。
- 源设定、格式版本或自定义提炼系统提示词变更会使缓存失效；修订冲突需重新准备；准备失败须保留人工编辑并阻止提交。
- **异步两阶段预览与后台批处理（`reference_prompt_batch`）**：
  - `ReferenceVisualProfileService` 全链路异步化（无 `asyncio.run(`）：将短会话规划（`prepare_plan`）、无会话异步模型提炼（`extract_profiles`）与短事务落库（`commit_prepared`）解耦。单项预览 `POST /api/references/projects/{id}/prompt-preview` 保持短请求同步返回 `200`。
  - 批量提示词准备 `POST /api/references/projects/{id}/prompt-preview/batch` 同步校验项目存在、数量上限（1–100）与槽位去重，单事务创建 `reference_prompt_batch` 后台 Job（`llm` 通道，`target_type="comic_project"`）并返回 `202 { job }`（同项目活跃期重复提交返回 `409 job.already_active`）。
  - `ReferencePromptBatchHandler` 按主体串行加锁防止同人物多造型并发重复提炼，同时对不同主体保持上限为 5 的有界并发（先拿主体锁再拿并发槽，避免同人物队列饿死其它主体）；单项错误隔离为稳定 `error_code`（不写本地化原文），支持 `POST /api/jobs/{id}/suspend` 协作取消与 `ctx.db_if_lease_active()` 失租写库围栏。
- 单次与批量参考图任务的创建、执行和续跑都消费冻结的摘要与编辑后提示词，**运行期间不再调用语言模型**。
- 参考图生成任务通过 `backend/jobs`（`render` 通道，`ReferenceGenerationHandler`）后台串行执行：创建与续跑单事务提交返回 `202 { job, task }`（批量返回 `{ items: [{ job, task }, ...] }`），进度订阅与暂停统一走 `/api/jobs/{id}/events` 与 `/api/jobs/{id}/suspend`；暂停等待当前外部请求完成保存后停止提交后续视角，续跑为同一任务新建审计 Job（活跃期重复提交返回 `409 job.already_active`）。

## 4. 按页选图规则（ShotPlanner & ReferenceSelectionService）

核心文件：`backend/agents/shot_planner_agent.py`、`backend/services/references/selection.py`。

- **职责分离**：`ShotPlanner` 只输出人物 `reference_view` / `reference_framing` / `visible_prop_keys` 和场景 `background_visible` / `visible_prop_keys`，**不挑选 `asset_id`，不增加逐图视觉 AI**。可见物品 key 必须属于输入目录，不入镜的持有物不自动选图。
- **用途回退顺序**（先匹配类别，再取最新确认版本）：
  - 脸部：`[脸, 全身]`
  - 半身镜头 & 全身/未知：`[全身, 脸]`（半身仅作镜头景别，不对应独立参考图用途）
  - 侧面：`[侧面, 全身, 脸]`
  - 背面：`[背面, 全身, 侧面, 脸]`
- **造型与场景隔离**：
  - 明确属于不同造型的身体图必须排除；未标造型的身体图仅作身份/视角参考，不能覆盖本页确认服装。
  - 每个人物最多选 **1 张主图 + 1 张辅助图**；**背面镜头不加脸部辅助图**。
  - 场景只选用当前绑定 `project_scene.id` 下的已确认 `scene_master` 参考图。
- **统一排序与 `reference_plan`**：
  - 排序顺序：先按 ShotPlan `depth_order`、`character_key` 排全部人物主图 → 人物辅助图 → 入镜场景 → 按 key 排列的可见物品。
  - 每页三类 Prompt 共用一份 `reference_plan`，记录 `asset_id/version`、原图 metadata、owner、purpose、`reason/reason_code`、priority、`is_primary/is_required` 以及 omitted/fallbacks/warnings；中文界面通过稳定 `reason_code` 翻译，Provider 侧使用自然语言 `reason`。
- **可选增强原则**：不提供普通/严格模式选择；缺少参考图时发出警告并保留文字生成，不要求四类人物图齐备或独立服装图。但实际入选发送的原图在提交前必须校验文件可读且 SHA256 未变。

## 5. ImageSpec 编译与失效机制

核心文件：`backend/services/image_spec_service.py`、`backend/services/image_spec_compilers.py`、`backend/jobs/handlers/image_spec_compile.py`。

- **三类模型无关 Prompt**：统一使用 `ImagePromptType`（`tag`、`natural_language`、`hybrid`），**不得以具体图片模型、checkpoint 或模型家族做业务分支**。
  - 每页共享同一个 `ShotPlan`，分别生成 3 条 `ImageSpec`；同页同类型只保留 1 条当前有效规格。
  - `hybrid` 同时保存 tag 与自然语言组件，正/负向 Prompt 组合顺序均为 **“自然语言 + 换行 + tag”**。
  - Negative Prompt preset 分别维护 tag 与自然语言内容；ShotPlanner 与 Negative preset 均在生图准备页管理。
- **确定性逐页上下文**：
  - 组合项目级 `project_character`、分段级 `script_character`、项目级 `project_scene`、已批准视觉资产、单页结构化脚本与本页 `scene_conditions`（固定场景与本页条件分别组织）。
  - **按页直接构建确定性上下文**，上下文与 Hash 直接保存在 `page_shot_plan.context` / `context_hash` 与 `image_spec.context_hash` 中；动作、表情、湿衣/破损等本页变化由页面脚本直接表达。
- **单页人工微调与覆盖保护（`ImageSpecSource.MANUAL`）**：
  - 支持对单页指定格式的 `ImageSpec` 进行人工微调（`PUT /api/image-specs/{spec_id}`）：修改 `positive_prompt`、`negative_prompt` 并从本项目已确认的 `visual_asset` 中增删重排 `reference_asset_ids`，追加保存为 `source=manual` 版本并对齐当前页面 `context_hash`。
  - 重新编译（`POST /api/image-specs/scripts/{script_id}/compile`）默认 `overwrite_manual=False`，保护已手动微调的规格不被覆盖；显式传入 `overwrite_manual=True` 时允许 AI 重新编译覆盖。
  - 调用 `POST /api/image-specs/{spec_id}/reset` 可放弃人工微调，基于同页同类型最近一次 `compiled` 版本恢复为自动编译规格。
- **输出语言与显式准备边界**：
  - 生图准备通过 `output_language`（`follow_ui` / `zh` / `en`，省略时跟随全局默认）在提交编译时解析并冻结为 `zh` 或 `en`。`ShotPlannerAgent` 直接按冻结语言规划镜头（`output_language` 纳入 `ShotPlan` 缓存 Hash 实现跨语言隔离），`BaseImageSpecCompiler` 使用对应双语模板，随后每页统一转换一次 4 个正/负向组件并由三类格式共用，不修改源脚本和设定。
  - 三类 `ImageSpec` 全部成功后，页面状态更新为 `ComicPageStatus.SPEC_READY`。
  - **漫画出图只消费已有且未过期的 ImageSpec**，绝不自动调 LLM 补齐、翻译或重新准备。
- **逐页来源 Hash 与局部失效**：
  - 脚本文本、绑定角色/场景、本页 `scene_conditions`、素材确认/撤回/版本/归属/造型关联变化均进入逐页来源 Hash。
  - 变更仅使受影响页的准备过期并取消其旧最终选图，保留既有候选图，且不影响已冻结出图批次；再次准备时，来源 Hash 相同的页面复用已有 ShotPlan 与规格。
- **后台执行与并发安全**：
  - ImageSpec 编译通过 `backend/jobs` 的 `llm` 通道执行（`ImageSpecCompileHandler`）：`POST /api/image-specs/scripts/{script_id}/compile` 在单事务内校验脚本审查状态与预设、冻结页面快照与预设快照（严禁写入 API Key）、按 `active_key = "image_spec_compile:script:{script_id}"` 互斥建 Job 并返回 `202 { job, task }`（重复提交返回 `409 job.already_active` 且不残留孤儿编译记录）。
  - 并发镜头规划（`plan_page_from_snapshot`）只操作不可变快照字典，绝不共享 SQLAlchemy `Session`；每页编译落库经 `ctx.db_if_lease_active` 打开独立短会话并检查 `run_token` 租约。
  - 调用 `POST /api/jobs/{id}/suspend` 可在 `<1s` 内取消在途 LLM 规划任务并将编译状态置为 `suspended`，已完成页面保留供后续续跑；租约过期对账转为 `suspended`（`image_spec.compilation_interrupted`），不写入本地化原文。
- **底模与采样器边界**：底模、LoRA、采样器完全交由 ComfyUI workflow 管理，不进入项目数据模型或资产角色枚举。
