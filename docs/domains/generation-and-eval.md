# 业务域规范：漫画出图 Provider 与旁路一致性评测

本文档覆盖生图工具配置、ComfyUI/外部 API 传输约束、冻结批次续跑及 ViStoryBench 旁路评测约定。

## 1. 生图工具与 Provider 抽象

核心文件：`backend/services/image_generation_service.py`、`backend/services/negative_prompt_resolver.py`、`backend/jobs/handlers/image_generation.py`、`renderer_backends.py`、`workflow_compiler.py`、`reference_inputs.py`、`backend/tools/comfyui_client.py`。

- **Provider 分类**：仅按 `ImageGenerationProvider` 分为 `comfyui`、`openai_images_compatible` 与 `gemini_generate_content`，**不得用具体图片模型定义项目级能力**。
- **统一配置入口**：生图工具（`image_generation_tool_preset`）与全局统一负向词预设（`image_prompt_preset`）仅在“设置 → 生图工具”新增、编辑和删除；参考图生成（含批量）与漫画出图只选择已有工具与预设。
- **Prompt 类型对齐与统一负向词注入**：每个工具必须绑定自己消费的 `ImagePromptType`（`tag` / `natural_language` / `hybrid`），漫画出图时只读取页面下同类型且未过期的最新正向 `ImageSpec`；提交生图时统一调用 `resolve_unified_negative_prompt(..., tool=preset)` 按工具 `prompt_type` 从全局负向词预设解析负向词（未绑定 `prompt.negative` 或 `negative_prompt_field_name` 的工具如 CFG=1 工作流在未显式传值时自动跳过默认负向词注入，避免误报 `workflow.condition_unbound`），并允许请求级 `negative_prompt` 临时覆盖或清空（仅对本次任务生效并冻结进 `input_snapshot`，不修改全局预设）。
- **ComfyUI 约束**：
  - 通过受限 binding 注入 `prompt.positive`（必填）、可选 `prompt.negative`、`render.seed` 与参考图条件；**禁止猜测节点，禁止任意表达式求值**。
  - 底模、LoRA、采样器、调度器保留在 workflow JSON 内，不进入 ImageSpec、项目配置或运行 manifest。
  - ComfyUI 调用只允许出现在 Tool/Service 层，Agent 不得直接调用 ComfyUI；`ComfyUIClient` 对本机回环地址（`127.0.0.1` / `localhost` / `::1`）自动关闭环境代理继承，并提供 `POST /api/image-generation/tools/check-comfyui` 连通性与工作流节点存在性预检接口。
- **OpenAI Images 兼容 Provider 约束**：
  - 允许在工具配置内保存具体 `model`，但该值不得反向影响 ImageSpec 编译或项目数据模型。
  - 仅按配置的 multipart 原图数组或 JSON data URL 数组及编辑接口传输，**不按模型名称写条件分支**。
- **Gemini 原生 Provider（`gemini_generate_content`）约束**：
  - 默认请求 `{api_base_url}/models/{model}:generateContent`（`endpoint_path` 支持 `{model}` 占位符），通过 `x-goog-api-key` 鉴权。
  - 参考图直接以 `contents[0].parts[].inlineData`（base64）传输，解析响应时忽略 `thought: true` 中间图，从 `candidates[].content.parts[].inlineData`（或 `inline_data`）提取结果图片。
  - 尺寸（`render.width`/`height` 或 `preset.size`）映射为最接近的标准 `generationConfig.imageConfig.aspectRatio`；`extra_body` 以递归合并方式传入（如 `generationConfig.imageConfig.imageSize`），禁止覆盖冻结的 `contents`。

## 2. 参考图传输能力与冻结快照（`input_snapshot`）

- **能力声明（`capabilities.reference_images`）**：
  - 声明最大参考图容量、Prompt 编号格式（`image_N` -> `<imageN>`/单张自然指代、`picture_N` -> `<Picture N>`、`bracket_N` -> `[N]`，由 `reference_prompt_service.format_reference_label()` 严格投影）、传输方式与画布需求。
  - 参考图 Prompt 协议（`reference_prompt` v5 / `reference_generation` v2）按角色参考用途拆分脸部与全身职责（防止串脸和照搬参考图站姿/棚拍布光），并要求场景参考图严格服从正文时段与布光。
  - ComfyUI 仅通过有序 `reference_slots` 绑定参考图，每槽独立 loader，并显式声明空槽时需断开的消费输入。
- **传输清单冻结（`reference_inputs`）**：
  - 由按页 `reference_plan` 结合工具容量、对象可读性与绑定校验生成；容量不足时先保各可见对象主图再保辅助图，省略项记录提示。
  - Prompt 中编号与实际传输清单顺序严格一致，不得递归上传所有身份资产，也不得把已省略图片描述为已传入。
  - 独立参考图任务中人工显式选择的输入必须完整放入并全部传入。
- **零提前上传与批次冻结**：
  - 任何对象缺失/SHA256 变化、缺少/过期 ImageSpec、无效 workflow binding 或传输配置，必须在**任何图片上传和生成请求提交前拦截**；提交上传时使用 `read_verified_object_bytes()` 单次读取并核对 SHA256，避免 TOCTOU。
  - 新批次通过 `input_snapshot`（`JSONType`）冻结本次请求范围的页 ID、ImageSpec（含本次注入的负向词）、实际参考顺序、编号 Prompt、工具参数与 seed。
  - 暂停续跑直接读取冻结快照，不受后续参考库、负向词预设、工具参数或编译器改动影响；续跑仍校验对象可读且 SHA256 未变，且统一要求批次具备冻结 `input_snapshot`。API Key 只从当前本地工具读取，**严禁写入快照**。

## 3. 后台执行、出图提交、候选保留与暂停约定

- **后台 Job 编排（`render` 通道）**：
  - `POST /api/image-generation/scripts/{id}/generate`、`/batches/{id}/continue` 与 `/pages/{id}/generate` 在单事务内同步完成校验、冻结 `input_snapshot` 与提交 `background_job`，返回 `202 { job, task }`；同一批次活跃期重复续跑由 `active_key = "generation_task:{batch_id}"` 原子拦截返回 `409 job.already_active`。
  - 所有外部请求提交与等待在无数据库会话状态下执行，全部落库动作经 `ctx.db_if_lease_active` + `run_token` 租约检查在短会话内提交；数据库仅落稳定错误码（`generation_task.error_code` / `generation_run.error_code`），不落原文或本地化报错。
  - 租约过期对账将批次及运行中页子任务置为 `suspended`（`image_generation.runtime_interrupted`）并保留遗留 `generation_run`；下次续跑先向 Provider 探测队列与历史记录，若原请求仍在执行或无法确认状态则返回对应保护错误码（`batch_busy` / `batch_recovery_unavailable` / `batch_recovery_unsupported`）并保持原批次可续跑状态，绝不重复提交。
- **逐页提交**：批量出图按“每页一次请求（如 ComfyUI `/prompt`）”提交，不一次性打包全部页面；结果统一经 `ImageIngestService` 写入 `ObjectStore` 并以 `object_id` 追加保存到 `comic_image`，**绝不自动删除旧候选图**。
- 出图按核对清单提交。未勾选且筛选唯一命中时可试画或重画本页。未筛选或多项命中时不会自动补缺。全书补缺只选择没有候选图的页。界面与提交均按稳定页 ID 排序去重。
- 列表与冻结快照校验使用相同的页修订计算，涵盖页序、规划版本、提示词、候选与当前选择。缺少修订或目标页时拒绝请求。
- `selected_image_id` 在数据库中保留上次选择。状态为 `IMAGE_SELECTED` 时才计入终稿。脚本改写、清空使页面回到此前阶段，出图 DTO 通过 `review_image_id` 提供上次选择，`selected_image_id` 此时为空。作者明确沿用或改选后重新计为定稿。撤销用当前图片 ID、选择修订与状态做条件更新并验证候选归属，保留所有候选。
- **暂停语义**：统一通过 `POST /api/jobs/{id}/suspend` 暂停：`queued` 批次立即转为 `suspended`；`running` 批次仅阻止后续页面或候选提交，**不调用 ComfyUI interrupt**，不中断已提交的当前请求，当前页完成后正常保存并转入 `suspended`。

## 4. 旁路一致性评测（ViStoryBench）

核心文件：`backend/services/consistency_evaluation_service.py`、`backend/jobs/handlers/consistency_evaluation.py`、`backend/evaluation/`。

- **非阻塞旁路定位**：保留 ViStoryBench 六项指标（`CIDS cross`、`CIDS self`、`CSD cross`、`CSD self`、`OCCM`、`Copy-paste`）、参考值配置、不可变评测快照与历史结果，仅由用户按需触发，**不作为出图、人工选图或完成漫画的硬性门槛**。
- **后台执行与子进程隔离**：
  - 评测通过 `backend/jobs` 的 `eval` 通道串行执行，`POST /api/consistency-evaluations/batches/{id}` 单事务校验并创建 `background_job` 返回 `202 { job, task }`（活跃期重复提交返回 `409 job.already_active`，已成功同快照幂等返回）；进程重启后未开始的 `queued` 评测自动继续，已开始但失租的 `running` 评测经对账转为 `suspended`（`consistency.runtime_interrupted`）并可重新提交恢复。
  - 评测子进程通过 `asyncio.create_subprocess_exec` 运行，调用 `POST /api/jobs/{id}/suspend` 可立即终止运行中的评测子进程并清理临时工作目录。
  - `probe_runtime()` 通过独立子进程 [`backend/evaluation/probe_worker.py`](../../backend/evaluation/probe_worker.py) 探测 PyTorch/CUDA 与 ONNX Runtime GPU 可用性并缓存结果，**Web 进程不再 `import torch`**。
- **运行范围与输入**：
  - 任意已完成且包含完整候选套组的批次均可评测。整本评测沿用所选批次作为历史入口，跨批次按该剧本的稳定页 ID 读取成功出图记录。默认只用已定稿图片，显式开启补位后按生成时间与 ID 倒序取未定稿页的最新候选。缺页时无法提交。评测快照保存每页来源、图片 ID 和补位标记。
  - 人脸一致性基准排除背面图，保留可检测到脸的脸部、全身和侧面已确认原图，并固定按 `identity_face -> identity_full_body -> identity_side` 排序，确保 ViStoryBench 首张参考图始终为正面正脸，避免侧面图充当镜像基准造成 `Copy-paste` 偏置。
  - 模型权重默认放在已忽略的 `data/models/vistorybench/`，运行时只读本地文件、不隐式下载；通过 `python -m backend.evaluation.setup_runtime` 校验环境。评测执行前通过 `store.materialize(keys)` 将待评图片与参考图局部物化到临时路径，并在 `WORK_DIR` 下创建单次评测工作目录（成功后自动清理，失败保留排障）。
  - 若 ComfyUI 繁忙，评测等待队列空闲再请求释放显存（受 `CONSISTENCY_COMFYUI_WAIT_TIMEOUT` 控制），**绝不中断正在进行的出图**。
- **选图上下文与采用规则**：
  - `GET /api/image-generation/scripts/{script_id}/pages` 与 `POST /api/image-generation/pages/{page_id}/images/{image_id}/select`（支持可选 `prompt_type` 查询参数）在 `ImageGenerationPageResponse` 中只读透出 `available_prompt_types`（该页跨格式未过期的可用规格类型）、`spec_source`（`compiled` / `manual`）、`script_visual_description`、`script_composition`、`script_dialogue` 与 `reference_images`（优先取最近成功 `GenerationRun.resolved_assets` 实际传入图并保留准确 `spec_stale`），供挑图弹窗与格式诊断对照。
  - 参考值仅作达标标记；环境或评测失败不影响逐页选图；用户可人工采用任意完整套组，低分不阻止采用（前端在调用 `adoptTrack` 覆盖多页终稿前执行二次确认；整套采用仍校验输入未过期，逐页选图不查评测）。
  - 评测清单的 `selection_snapshot` 记录每页的选图、状态和更新时间并参与 `source_hash`。整套采用在写入事务再次逐页匹配，任一页发生改稿、选图或撤销时整套回滚并返回 `409 consistency.result_stale`。旧评测仍可查看，缺少快照的结果须重新评测后再采用。

### 版本归属与整本复核

生成时把本版画风在最终正向提示词中追加一次，冻结版本及画风修订。批次只通过 `POST /api/image-generation/batches/{id}/continue` 恢复，严格按快照 `page_order` 执行。整本预览只读当前版本的各页，可以跨生成批次。预览未定稿页不改变选图。采用评测时逐页核对原选图 ID、状态和修订，任何一页冲突都回滚整套操作。恢复阅读时先确定画风版本再定位页。
