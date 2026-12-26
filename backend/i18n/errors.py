import gettext
import logging
from backend.config import get_settings
import re
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import HTTPException


LOCALE_DIR = Path(__file__).resolve().parents[1] / "locales"
DEFAULT_ERROR_CODE = "common.internal_error"
MAX_LOG_MESSAGE_LENGTH = 2000
logger = logging.getLogger(__name__)


SENSITIVE_LOG_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?i)\b(api[ _-]?key|authorization|access[ _-]?token|token|secret|password)"
            r"(['\"]?\s*[:=]\s*['\"]?)(?:Bearer\s+)?([^'\"\s,}\]]+)"
        ),
        r"\1\2***",
    ),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer ***"),
    (re.compile(r"(?i)\bsk-[A-Za-z0-9_-]{8,}\b"), "***"),
)


ERROR_MESSAGES: dict[str, dict[str, str]] = {
    "zh": {
        "settings.prompt_empty": "任务系统提示词不能为空。",
        "settings.prompt_model_invalid": "请选择当前 API 配置中的有效模型。",
        "visual.configuration_apply_target_invalid": "当前应用目标与设定不匹配，请重新打开编辑器。",
        "visual.configuration_binding_changed": "该角色或场景的当前版本已变化，请重新打开编辑器后再应用。",
        "script.review_pages_changed": "复审页或规划已改变，请刷新后重新选择。",
        "script.plan_history_protected": "这些页面已有提示词、出图任务或候选图。请保留原页，或新建剧本后再调整。",
        "drawing.scope": "绘制版本与当前资源不匹配，请重新选择。",
        "drawing.conflict": "绘制版本、名称或批注已变化，请刷新后重试。",
        "image_generation.scope_changed": "页面顺序、提示词或选图已经变化。请刷新并重新核对出图范围。",
        "image_generation.page_scope_invalid": "请选择当前脚本任务中的有效页面。",
        "visual.configuration_delete_requires_draft": "只能删除待确认草稿，已确认或已归档的版本请保留归档。",
        "visual.configuration_deleted": "该设定草稿已删除，不能再次确认或修改状态。",
        "common.internal_error": "服务暂时不可用，请稍后再试。",
        "common.validation_error": "请求参数不合法。",
        "common.not_found": "资源不存在。",
        "common.required_text": "{field}不能为空。",
        "project.not_found": "项目不存在。",
        "project.title_empty": "项目标题不能为空。",
        "session.not_found": "会话不存在。",
        "outline.session_invalid": "当前会话不是大纲会话。",
        "outline.version_not_found": "大纲版本不存在。",
        "outline.version_project_mismatch": "大纲版本不属于当前项目。",
        "outline.version_not_confirmed": "请先确认大纲和角色基准设定。",
        "outline.required": "当前项目还没有可用的大纲版本。",
        "outline.characters_invalid": "角色提取未通过分类与设定校验，本轮大纲未保存，请重试。",
        "script.task_not_found": "脚本生成任务不存在。",
        "script.section_not_found": "脚本分段不存在。",
        "script.page_not_found": "页面脚本不存在。",
        "script.total_pages_invalid": "总页数必须大于 0。",
        "script.page_range_invalid": "页码必须在总页数范围内。",
        "script.generated_page_missing": "模型没有返回有效页码。",
        "script.page_field_empty": "页面脚本字段不能为空。",
        "script.scene_required": "请选择本页关联的场景。",
        "script.scene_binding_invalid": "请选择当前项目、脚本批次中的有效场景。",
        "script.character_binding_invalid": "请选择当前分段中的有效人物，不能重复选择。",
        "script.edit_running": "脚本生成或复审任务进行中，请在任务结束或暂停后编辑。",
        "script.manual_page_protected": "人工编辑的页面脚本不能被自动写作覆盖。",
        "script.section_plan_invalid": "分段计划不合法或不完整。",
        "script.section_pages_invalid": "分段页面脚本不合法。",
        "script.task_state_invalid": "当前脚本任务状态不允许执行此操作。",
        "script.task_not_succeeded": "脚本任务完成后才能继续操作。",
        "script.pages_not_found": "脚本任务下没有可用页面。",
        "script.pages_not_reviewed": "第 {pages} 页脚本尚未通过监督审查，请先完成复审。",
        "script.pages_review_not_needed": "当前没有需要复审的页面。",
        "image_spec.preset_not_found": "视觉规格 Prompt 配置不存在。",
        "image_spec.preset_kind_invalid": "视觉规格 Prompt 配置类型不正确。",
        "image_generation.workflow_not_found": "ComfyUI Workflow 配置不存在。",
        "image_generation.tool_in_use": "该生图工具已被历史或运行中的生成任务引用，无法删除。",
        "storage.object_not_found": "图片对象不存在。",
        "storage.invalid_image": "图片格式不受支持或文件已损坏，仅支持 PNG、JPEG、WebP。",
        "storage.image_too_large": "图片超过大小或分辨率上限（最大 25 MB，单边不超过 16384 px）。",
        "image_generation.page_not_found": "图片生成页面不存在。",
        "image_generation.comfyui_no_images": "ComfyUI 没有返回图片。",
        "image_generation.comfyui_execution_failed": "ComfyUI 执行失败，请检查对应 Prompt 的 history。",
        "image_generation.comfyui_timeout": "ComfyUI 执行超时，已停止等待并保留任务现场。",
        "image_generation.file_not_found": "图片文件不存在。",
        "image_generation.workflow_json_invalid": "Workflow JSON 解析失败。",
        "image_generation.workflow_json_object_required": "Workflow JSON 必须是对象。",
        "image_generation.workflow_node_not_found": "Workflow 节点不存在。",
        "image_generation.workflow_node_inputs_missing": "Workflow 节点没有 inputs。",
        "image_generation.workflow_input_name_empty": "Workflow 输入名不能为空。",
        "image_generation.workflow_input_not_found": "Workflow 节点输入不存在。",
        "image_generation.workflow_seed_required": "Workflow 需要配置 Seed 节点 ID 和 Seed 输入名。",
        "image_generation.run_not_found": "生成溯源记录不存在。",
        "image_generation.batch_not_found": "图片生成批次不存在。",
        "image_generation.batch_busy": "当前批次仍在处理页面，请等待当前页面完成后再继续。",
        "image_generation.batch_recovery_unavailable": "无法确认原生图请求的状态，已保留原请求。请检查生图服务与历史记录后再继续。",
        "image_generation.batch_recovery_unsupported": "当前生图服务不支持查询已提交请求，无法安全自动续跑。请先核对原请求的结果。",
        "image_generation.batch_configuration_mismatch": "继续生成时不能修改原批次的工具、Seed 策略或候选数。",
        "image_generation.partial_failure": "部分页面生成失败，已保存成功图片，可继续补齐缺失页面。",
        "image_generation.runtime_interrupted": "服务重启或租约超时导致图片生成中断，可继续补齐缺失页面。",
        "image_generation.no_batch_to_continue": "当前脚本任务还没有可续跑的图片生成批次，请先发起新的生成。",
        "image_spec.compilation_not_found": "视觉规格编译记录不存在。",
        "visual_settings.config_not_found": "视觉配置不存在。",
        "visual_settings.asset_not_found": "视觉资产不存在。",
        "visual_settings.image_not_found": "候选图片文件不存在。",
        "visual_settings.asset_invalid": "视觉资产文件或归属不合法。",
        "reference_generation.character_not_found": "角色基准设定不存在。",
        "reference_generation.task_not_found": "参考图生成任务不存在。",
        "reference_generation.tool_not_found": "生图工具不存在。",
        "reference_generation.txt2img_required": "所选工具不支持文生图能力。",
        "reference_generation.tool_invalid": "所选生图工具配置不完整。",
        "reference_generation.candidate_count_invalid": "每类候选参考图数量必须在 1 到 4 之间。",
        "reference_generation.prompts_invalid": "参考图提示词必须完整且有效。",
        "reference_generation.task_state_invalid": "当前任务状态不允许执行此操作。",
        "reference_generation.no_image": "生图工具没有返回参考图片。",
        "reference_generation.partial_failure": "部分参考图生成失败，可继续补全缺失图片。",
        "reference_generation.candidate_incomplete": "所选候选参考图尚未生成完整。",
        "reference_generation.already_approved": "该任务已经确认了另一组参考图。",
        "reference_generation.image_not_found": "候选参考图不存在。",
        "reference_generation.image_missing": "候选参考图文件不存在。",
        "reference_generation.invalid_image": "生图工具返回了无效的图片文件。",
        "reference_generation.runtime_interrupted": "服务重启导致参考图生成中断，可继续补全缺失图片。",
        "image_spec.not_found": "当前页面没有可用的提示词，请先到生图准备完成准备。",
        "image_spec.stale": "页面提示词已过期，请先到生图准备重新准备。",
        "image_spec.shot_plan_invalid": "有 {count} 页镜头计划生成失败；成功页面已保存，可再次编译续跑。",
        "image_spec.compilation_failed": "视觉规格编译失败，已保存当前进度。",
        "image_spec.compilation_interrupted": "视觉规格编译已中断，已保存当前进度。",
        "workflow.binding_invalid": "Workflow 绑定配置不合法。",
        "workflow.capability_missing": "Workflow 无法覆盖 ImageSpec 所需能力。",
        "llm.config_not_found": "模型配置不存在。",
        "llm.config_missing": "请先配置模型 API Key。",
        "llm.provider_unsupported": "当前模型服务商暂不支持。",
        "llm.model_names_empty": "模型名称列表不能为空。",
        "llm.default_model_invalid": "默认模型必须包含在模型名称列表中。",
        "llm.last_config_delete_forbidden": "至少需要保留一组模型 API 配置。",
        "llm.test_failed": "模型连接测试失败，请检查 API、模型名和 Key。",
        "consistency.runtime_not_ready": "ViStoryBench 依赖、权重或 CUDA 尚未就绪。",
        "consistency.threshold_invalid": "一致性评测参考值不合法。",
        "consistency.batch_not_found": "图片生成批次不存在。",
        "consistency.batch_not_complete": "图片生成批次尚未完成。",
        "consistency.script_pages_incomplete": "脚本任务页面不完整。",
        "consistency.no_complete_track": "当前批次没有覆盖全部页面的完整候选轨道。",
        "consistency.character_binding_missing": "页面角色无法回溯到大纲角色。",
        "consistency.characters_missing": "脚本任务没有结构化角色绑定。",
        "consistency.reference_missing": "出场角色缺少已批准的本地身份参考图。",
        "consistency.generated_file_missing": "候选轨道中的本地图片不存在。",
        "consistency.reference_file_missing": "角色参考图片不存在。",
        "consistency.generated_hash_mismatch": "候选图片内容已发生变化。",
        "consistency.reference_hash_mismatch": "角色参考图片内容已发生变化。",
        "consistency.task_not_found": "一致性评估任务不存在。",
        "consistency.track_not_found": "一致性候选轨道不存在。",
        "consistency.track_not_ready": "该候选套组尚未完成评测。",
        "consistency.track_not_passed": "只有已通过的一致性候选轨道可以采用。",
        "consistency.result_stale": "一致性结果已过期，请重新评估。",
        "consistency.comfyui_busy_timeout": "等待 ComfyUI 队列空闲超时。",
        "consistency.evaluation_failed": "ViStoryBench 一致性评估失败。",
        "consistency.worker_result_missing": "评测进程没有返回该候选轨道的结果。",
        "consistency.script_task_not_found": "脚本任务不存在。",
        "consistency.runtime_interrupted": "服务重启导致一致性评估中断，请重新提交。",
        "job.not_found": "后台任务不存在。",
        "job.already_active": "该目标已有正在排队或运行中的任务，请等待完成或暂停后再提交。",
        "job.state_invalid": "当前后台任务状态不允许执行此操作。",
        "job.interrupted": "服务重启或租约超时导致后台任务中断，请重新提交或继续。",
        "job.handler_not_found": "未找到对应的后台任务处理器。",
    },
    "en": {
        "settings.prompt_empty": "Task system prompts cannot be empty.",
        "settings.prompt_model_invalid": "Select a model in the current API configuration.",
        "visual.configuration_apply_target_invalid": "The application target does not match these settings. Reopen the editor.",
        "visual.configuration_binding_changed": "The current version for this character or scene has changed. Reopen the editor before applying.",
        "script.review_pages_changed": "Pages or planning have changed. Refresh and select pages again.",
        "script.plan_history_protected": "Pages with prompts, generation tasks or images cannot be removed or replaced. Keep these pages or create a separate script.",
        "drawing.scope": "The resource does not belong to this drawing version. Select the version again.",
        "drawing.conflict": "The drawing version, name or note changed. Refresh before trying again.",
        "image_generation.scope_changed": "Page order, prompts or images changed. Refresh and review the selected pages.",
        "image_generation.page_scope_invalid": "Select valid pages from the current script task.",
        "visual.configuration_delete_requires_draft": "Only drafts can be deleted. Keep approved or archived versions in the archive.",
        "visual.configuration_deleted": "This setting draft was deleted and its status cannot be changed.",
        "common.internal_error": "The service is temporarily unavailable. Please try again later.",
        "common.validation_error": "The request parameters are invalid.",
        "common.not_found": "The resource does not exist.",
        "common.required_text": "{field} cannot be empty.",
        "project.not_found": "Project not found.",
        "project.title_empty": "Project title cannot be empty.",
        "session.not_found": "Session not found.",
        "outline.session_invalid": "This session is not an outline session.",
        "outline.version_not_found": "Outline version not found.",
        "outline.version_project_mismatch": "The outline version does not belong to this project.",
        "outline.version_not_confirmed": "Confirm the outline and character baseline first.",
        "outline.required": "This project has no available outline version.",
        "outline.characters_invalid": "Character extraction did not pass entity classification and settings validation. This outline update was not saved. Please try again.",
        "script.task_not_found": "Script generation task not found.",
        "script.section_not_found": "Script section not found.",
        "script.page_not_found": "Page script not found.",
        "script.total_pages_invalid": "Total pages must be greater than 0.",
        "script.page_range_invalid": "Page number must be within the total page count.",
        "script.generated_page_missing": "The model did not return a valid page number.",
        "script.page_field_empty": "Page script fields cannot be empty.",
        "script.scene_required": "Choose a scene linked to this page.",
        "script.scene_binding_invalid": "Choose a valid scene in this project and script batch.",
        "script.character_binding_invalid": "Choose distinct characters in this section.",
        "script.edit_running": "Wait until the script generation or review job finishes or is suspended before editing.",
        "script.manual_page_protected": "Manually edited page scripts cannot be overwritten by automatic writing.",
        "script.section_plan_invalid": "The section plan is invalid or incomplete.",
        "script.section_pages_invalid": "The section page scripts are invalid.",
        "script.task_state_invalid": "The script task is not in a state that allows this operation.",
        "script.task_not_succeeded": "The script task must be completed before this operation.",
        "script.pages_not_found": "No available pages were found under this script task.",
        "script.pages_not_reviewed": "Script pages {pages} have not passed supervisor review yet.",
        "script.pages_review_not_needed": "There are no pages that need supervisor review.",
        "image_spec.preset_not_found": "Visual-spec prompt preset not found.",
        "image_spec.preset_kind_invalid": "The visual-spec prompt preset kind is invalid.",
        "image_generation.workflow_not_found": "ComfyUI workflow preset not found.",
        "image_generation.tool_in_use": "This image-generation tool is referenced by existing generation tasks and cannot be deleted.",
        "storage.object_not_found": "Stored object not found.",
        "storage.invalid_image": "Unsupported or corrupted image file. Only PNG, JPEG, and WebP are supported.",
        "storage.image_too_large": "Image exceeds the file size or resolution limit (max 25 MB, 16384 px per side).",
        "image_generation.page_not_found": "Image generation page not found.",
        "image_generation.comfyui_no_images": "ComfyUI returned no images.",
        "image_generation.comfyui_execution_failed": "ComfyUI execution failed. Inspect the corresponding prompt history.",
        "image_generation.comfyui_timeout": "ComfyUI execution timed out. Waiting stopped and task state was retained.",
        "image_generation.file_not_found": "Image file not found.",
        "image_generation.workflow_json_invalid": "Failed to parse workflow JSON.",
        "image_generation.workflow_json_object_required": "Workflow JSON must be an object.",
        "image_generation.workflow_node_not_found": "Workflow node not found.",
        "image_generation.workflow_node_inputs_missing": "Workflow node has no inputs.",
        "image_generation.workflow_input_name_empty": "Workflow input name cannot be empty.",
        "image_generation.workflow_input_not_found": "Workflow node input not found.",
        "image_generation.workflow_seed_required": "Workflow seed node ID and seed input name are required.",
        "image_generation.run_not_found": "Generation provenance record not found.",
        "image_generation.batch_not_found": "The image generation batch was not found.",
        "image_generation.batch_busy": "This batch is still processing a page. Wait for the current page to finish before continuing.",
        "image_generation.batch_recovery_unavailable": "The original image request status could not be confirmed. It was preserved. Check the image service and its history before continuing.",
        "image_generation.batch_recovery_unsupported": "This image service cannot query submitted requests, so automatic continuation is unavailable. Check the original request result first.",
        "image_generation.batch_configuration_mismatch": "The tool, seed strategy, and candidate count cannot change while continuing a batch.",
        "image_generation.partial_failure": "Some pages failed to generate. Successful images were saved; continue to generate the missing pages.",
        "image_generation.runtime_interrupted": "Image generation was interrupted by a service restart or lease timeout and can be continued.",
        "image_generation.no_batch_to_continue": "No trackable generation batch exists for this script task; start a new batch first.",
        "image_spec.compilation_not_found": "ImageSpec compilation record not found.",
        "visual_settings.config_not_found": "Visual configuration not found.",
        "visual_settings.asset_not_found": "Visual asset not found.",
        "visual_settings.image_not_found": "Candidate image file not found.",
        "visual_settings.asset_invalid": "The visual asset file or owner is invalid.",
        "reference_generation.character_not_found": "The character baseline was not found.",
        "reference_generation.task_not_found": "The reference image generation task was not found.",
        "reference_generation.tool_not_found": "The image-generation tool was not found.",
        "reference_generation.txt2img_required": "The selected tool does not support text-to-image generation.",
        "reference_generation.tool_invalid": "The selected image-generation tool is incomplete.",
        "reference_generation.candidate_count_invalid": "The number of candidate reference images per role must be between 1 and 4.",
        "reference_generation.prompts_invalid": "Reference prompts must all be valid.",
        "reference_generation.task_state_invalid": "The task is not in a state that allows this operation.",
        "reference_generation.no_image": "The image-generation tool returned no reference image.",
        "reference_generation.partial_failure": "Some reference images failed; continue to fill the missing images.",
        "reference_generation.candidate_incomplete": "The selected candidate reference images are not complete yet.",
        "reference_generation.already_approved": "Another reference image set from this task has already been confirmed.",
        "reference_generation.image_not_found": "The candidate reference image was not found.",
        "reference_generation.image_missing": "The candidate reference image file is missing.",
        "reference_generation.invalid_image": "The image-generation tool returned an invalid image file.",
        "reference_generation.runtime_interrupted": "Reference image generation was interrupted by a service restart and can be continued.",
        "image_spec.not_found": "No prompts are available for this page. Complete Image Preparation first.",
        "image_spec.stale": "Page prompts are outdated. Prepare them again in Image Preparation.",
        "image_spec.shot_plan_invalid": "Shot planning failed for {count} pages. Successful pages were saved and can be resumed.",
        "image_spec.compilation_failed": "ImageSpec compilation failed; current progress was saved.",
        "image_spec.compilation_interrupted": "ImageSpec compilation was interrupted; current progress was saved.",
        "workflow.binding_invalid": "The workflow binding configuration is invalid.",
        "workflow.capability_missing": "The workflow cannot satisfy required ImageSpec capabilities.",
        "llm.config_not_found": "LLM configuration not found.",
        "llm.config_missing": "Please configure the model API key first.",
        "llm.provider_unsupported": "This model provider is not supported yet.",
        "llm.model_names_empty": "The model name list cannot be empty.",
        "llm.default_model_invalid": "The default model must be included in the model name list.",
        "llm.last_config_delete_forbidden": "At least one model API configuration must remain.",
        "llm.test_failed": "Model connection test failed. Please check the API, model, and key.",
        "consistency.runtime_not_ready": "ViStoryBench dependencies, weights, or CUDA are not ready.",
        "consistency.threshold_invalid": "The consistency evaluation benchmarks are invalid.",
        "consistency.batch_not_found": "The image generation batch was not found.",
        "consistency.batch_not_complete": "The image generation batch is not complete.",
        "consistency.script_pages_incomplete": "The script task page range is incomplete.",
        "consistency.no_complete_track": "No candidate track covers every page.",
        "consistency.character_binding_missing": "A page character cannot be traced to an outline character.",
        "consistency.characters_missing": "The script task has no structured character bindings.",
        "consistency.reference_missing": "An on-stage character is missing an approved local identity reference.",
        "consistency.generated_file_missing": "A local candidate-track image is missing.",
        "consistency.reference_file_missing": "A reference image is missing.",
        "consistency.generated_hash_mismatch": "A generated candidate image has changed.",
        "consistency.reference_hash_mismatch": "A reference image has changed.",
        "consistency.task_not_found": "The consistency evaluation task was not found.",
        "consistency.track_not_found": "The consistency candidate track was not found.",
        "consistency.track_not_ready": "This candidate set has not finished evaluation.",
        "consistency.track_not_passed": "Only a passed consistency track can be adopted.",
        "consistency.result_stale": "The consistency result is stale. Evaluate again.",
        "consistency.comfyui_busy_timeout": "Timed out waiting for the ComfyUI queue to become idle.",
        "consistency.evaluation_failed": "The ViStoryBench consistency evaluation failed.",
        "consistency.worker_result_missing": "The evaluator did not return a result for this candidate track.",
        "consistency.script_task_not_found": "The script task was not found.",
        "consistency.runtime_interrupted": "The consistency evaluation was interrupted by a service restart. Submit it again.",
        "job.not_found": "Background job not found.",
        "job.already_active": "An active job is already queued or running for this target. Wait for it to finish or suspend it first.",
        "job.state_invalid": "The background job is not in a state that allows this operation.",
        "job.interrupted": "The background job was interrupted due to a service restart or lease timeout. Retry or continue it.",
        "job.handler_not_found": "No handler is registered for this background job kind.",
    },
}


_REFERENCE_ERROR_MESSAGES = {
    "reference.profile_model_missing": ("请先在设置中配置可用的语言模型及 API Key，再生成参考图提示词。", "Configure a valid language model and API key in Settings before generating reference prompts."),
    "reference.profile_extraction_failed": ("参考图提示词生成失败，已保留原预览，请重试。", "Reference prompt generation failed. Your previous preview is preserved; retry preparation."),
    "reference.profile_stale": ("参考图来源设定已变化，请重新生成提示词后再提交。", "The reference source settings changed. Regenerate the prompt preview before submitting."),
    "reference.profile_rebuilt": ("来源设定或格式已变化，参考图提示词已重新生成。", "The source settings or format changed; reference prompts were regenerated."),
    "reference.batch_invalid": ("请选择 1–100 个参考图任务，人物的不同造型分别计数。", "Select between 1 and 100 reference tasks. Each character outfit counts separately."),
    "reference.batch_duplicate": ("同一对象、造型和用途不能在批量任务中重复选择；脸部参考由人物共用。", "A subject, outfit and purpose can only be selected once per batch; face references are shared by the character."),
    "reference.project_not_found": ("当前项目不存在。", "The project was not found."),
    "reference.subject_not_found": ("参考素材条目不存在。", "The reference subject was not found."),
    "reference.subject_type_invalid": ("请选择人物、场景或物品参考类型。", "Choose a character, scene, or object reference category."),
    "reference.subject_invalid": ("请填写有效的素材名称和标识。", "Enter a valid reference name and key."),
    "reference.subject_key_exists": ("该素材标识已存在，请使用另一个标识。", "This reference key already exists."),
    "reference.scene_not_found": ("脚本场景不存在。", "The script scene was not found."),
    "reference.owner_invalid": ("素材归属不存在或与当前项目、类型不一致。", "The reference owner does not match the project and category."),
    "reference.outfit_invalid": ("请选择当前人物未归档的造型。", "Choose an active outfit belonging to this character."),
    "reference.roles_invalid": ("请选择当前类型下有效且不重复的参考图类别。", "Choose distinct reference roles belonging to this category."),
    "reference.sources_invalid": ("输入参考图必须为当前项目已确认的素材。", "Input references must be approved assets from this project."),
    "reference.prompts_invalid": ("请为每个所选类别填写有效提示词。", "Provide a valid prompt for every selected reference role."),
    "reference.size_invalid": ("参考图宽高须为 256–6144 像素内的 32 的倍数（总像素不超过 2500 万），且用途必须属于本次选择。", "Reference dimensions must be multiples of 32 between 256 and 6144 pixels (max 25 MP), for selected roles only."),
    "reference.size_unsupported": ("当前工具没有同时绑定宽度和高度，请选择支持自定义尺寸的工具。", "This tool does not bind both width and height. Choose a tool that supports custom dimensions."),
    "reference.size_mismatch": ("生成结果尺寸与本次设置不符，请检查工具的尺寸配置。", "The generated dimensions differ from the requested size. Check the tool's size configuration."),
    "reference.tool_capability_missing": ("所选工具不能应用当前输入条件，请更换工具或调整输入。", "The selected tool cannot apply these inputs; choose another tool or adjust the input."),
    "reference.input.capacity_exceeded": ("参考图数量超过工具可接收的上限，请减少输入或更换工具。", "The reference image count exceeds the tool capacity. Reduce the inputs or choose another tool."),
    "reference.input.canvas_required": ("该工具需要明确的编辑原图，请先选择原图。", "This tool requires an explicit editing canvas. Choose an original image first."),
    "reference.input.file_unavailable": ("参考图原文件不可用，请重新上传或选择其它图片。", "The original reference file is unavailable. Upload it again or choose another image."),
    "reference.input.file_changed": ("图片原文件已改变，请重新确认图片后创建新任务。", "The original image file changed. Confirm the image again and create a new task."),
    "reference.input.configuration_invalid": ("工具的参考图输入配置不完整，请检查工具设置。", "The tool reference image configuration is incomplete. Check the tool settings."),
    "reference.auto.text_only_tool": ("该工具未配置可用的图片输入，本轮仅使用文字生成。", "This tool has no available image input. This request uses text only."),
    "reference.auto.text_only_no_face": ("还没有已确认的脸部参考图，本轮仅使用文字生成。", "No approved face reference is available. This request uses text only."),
}
for _code, (_zh_message, _en_message) in _REFERENCE_ERROR_MESSAGES.items():
    ERROR_MESSAGES["zh"][_code] = _zh_message
    ERROR_MESSAGES["en"][_code] = _en_message

_JEV_MESSAGES = {
    "jev.key_missing": ("请先在 API 设置中配置 Jev API Key。", "Configure a Jev API key in API settings first."),
    "jev.config_invalid": ("Jev 配置无效，请检查 Base URL、模型、Key 和阈值。", "Invalid Jev configuration. Check the base URL, model, key and threshold."),
    "jev.authentication_failed": ("Jev 认证失败，请检查 API Key。", "Jev authentication failed. Check the API key."),
    "jev.rate_limited": ("Jev 请求受限，请稍后重试。", "Jev rate limit reached. Try again later."),
    "jev.timeout": ("Jev 请求超时，请稍后重试。", "Jev request timed out. Try again later."),
    "jev.connection_failed": ("无法连接 Jev，请检查 Base URL 和网络。", "Cannot connect to Jev. Check the base URL and network."),
    "jev.request_invalid": ("Jev 请求无效，请检查模型和输入配置。", "Invalid Jev request. Check the model and input configuration."),
    "jev.response_invalid": ("Jev 返回的决策不完整或格式无效。", "Jev returned incomplete or invalid decisions."),
    "jev.service_unavailable": ("Jev 服务暂不可用，请稍后重试。", "Jev is temporarily unavailable. Try again later."),
    "jev.sdk_unavailable": ("Jev LangChain 集成不可用，请安装后端依赖。", "Jev LangChain integration is unavailable. Install the backend dependencies."),
    "script.review.jev_passed": ("全部启用规则均达到自动通过阈值。", "All enabled rules met the automatic pass threshold."),
    "script.review.llm_passed": ("启用规则审查通过。", "Enabled rules passed review."),
    "script.review.llm_blocked": ("发现明确违反启用规则的内容。", "A clear violation of an enabled rule was found."),
    "script.review.llm_uncertain": ("未发现明确违规，部分规则依据不足。", "No clear violation found; some rules have insufficient evidence."),
    "script.review.response_invalid": ("监督结果未通过规则覆盖或原文证据校验，请重试。", "The review failed rule coverage or source evidence validation. Please retry."),
    "script.rules_invalid": ("监督规则无效，请检查标准、规则 ID 和内置规则完整性。", "Invalid review rules. Check criteria, IDs and built-in rule coverage."),
    "script.trial.page_not_found": ("试审页面不存在，请重新选择。", "The trial page no longer exists. Select another page."),
    "script.trial.context_missing": ("此页缺少原任务大纲或锁定分段设定，无法试审。", "This page lacks its original outline or locked section context."),
    "script.trial.structure_invalid": ("页面结构或绑定校验未通过，请先修正脚本与绑定。", "Page structure or bindings are invalid. Correct them before reviewing."),
    "script.review.semantic_disabled": ("语义监督已关闭，结构校验通过。", "Semantic review is disabled; structural validation passed."),
}
for _code, (_zh_message, _en_message) in _JEV_MESSAGES.items():
    ERROR_MESSAGES["zh"][_code] = _zh_message
    ERROR_MESSAGES["en"][_code] = _en_message

_WORKFLOW_REFACTOR_MESSAGES = {
    "outline.empty": ("大纲内容不能为空。", "Outline content cannot be empty."),
    "outline.not_confirmed": ("请先确认大纲版本。", "Confirm the outline version first."),
    "outline.character_not_found": ("角色基准设定不存在。", "Project character baseline not found."),
    "outline.character_invalid": ("角色标识与名称不能为空且长度需合法。", "Character key and name must be non-empty and valid."),
    "outline.character_key_exists": ("角色标识已存在，请更换其他标识。", "Character key already exists."),
    "outline.character_key_duplicate": ("提交的角色列表中存在重复标识。", "Duplicate character keys found in request."),
    "outline.character_in_use": ("该角色已被剧本分段引用，无法删除；可改为归档。", "This character is referenced by script sections and cannot be deleted; archive it instead."),
    "outline.extraction_not_found": ("未找到对应的角色提取草案。", "Character extraction proposal not found."),
    "outline.extraction_state_invalid": ("该角色提取草案已处理，不能重复确认或丢弃。", "This character extraction proposal has already been resolved."),
    "script.not_found": ("剧本不存在。", "Comic script not found."),
    "script.plan_empty": ("请先生成或填写分段规划。", "Generate or create a section plan first."),
    "script.plan_invalid": ("分段规划内容不合法或不完整。", "The section plan is invalid or incomplete."),
    "script.plan_not_confirmed": ("请先确认分段规划，再继续后续步骤。", "Confirm the section plan before proceeding."),
    "script.plan_page_range_invalid": ("分段页码必须从 1 到总页数连续覆盖且不能重叠。", "Section page ranges must continuously cover pages 1 to total_pages without overlap."),
    "script.plan_beat_required": ("每一页的分段规划都需要填写核心情节点。", "Every planned page requires a core beat."),
    "script.total_pages_change_via_plan": ("已有分段规划时，请在分段规划编辑器中调整总页数。", "Adjust total pages in the section plan editor once a plan exists."),
    "script.pages_not_ready": ("当前剧本还没有已写完的页面脚本。", "This script has no written page scripts yet."),
    "visual.owner_invalid": ("目标归属无效或不属于当前项目。", "Target owner is invalid or does not belong to this project."),
    "visual.scene_not_found": ("固定场景不存在。", "Project scene not found."),
    "visual.scene_invalid": ("场景名称和标识不能为空且长度需合法。", "Scene name and key must be non-empty and valid."),
    "visual.scene_key_exists": ("该场景标识已存在，请更换其他标识。", "Scene key already exists."),
    "visual.scene_in_use": ("该场景已被剧本分段或页面引用，无法删除；可改为归档。", "This scene is referenced by script sections or pages and cannot be deleted; archive it instead."),
    "visual.prop_not_found": ("物品条目不存在。", "Project prop not found."),
    "visual.prop_invalid": ("物品名称和标识不能为空且长度需合法。", "Prop name and key must be non-empty and valid."),
    "visual.prop_key_exists": ("该物品标识已存在，请更换其他标识。", "Prop key already exists."),
    "visual.prop_in_use": ("该物品已有参考素材或生成任务引用，无法删除；可改为归档。", "This prop is referenced by reference assets or generation tasks and cannot be deleted; archive it instead."),
    "image_spec.prompt_invalid": ("正向提示词不能为空。", "Positive prompt cannot be empty."),
    "image_spec.asset_invalid": ("所选参考图必须属于当前项目且已确认。", "Selected reference assets must belong to this project and be approved."),
    "image_spec.no_compiled_version": ("当前页面没有可恢复的自动编译规格。", "No compiled ImageSpec version is available to restore."),
}
for _code, (_zh_message, _en_message) in _WORKFLOW_REFACTOR_MESSAGES.items():
    ERROR_MESSAGES["zh"][_code] = _zh_message
    ERROR_MESSAGES["en"][_code] = _en_message


@dataclass(slots=True)
class AppError(Exception):
    """带稳定错误码的业务异常，API 层负责把它翻译成本地化响应。"""

    code: str
    message_key: str | None = None
    status_code: int = 400
    params: dict[str, Any] = field(default_factory=dict)
    debug_message: str | None = None

    def __str__(self) -> str:
        return self.debug_message or self.code


def translate(message_key: str, locale: str, params: dict[str, Any] | None = None) -> str:
    """优先使用 Babel 编译出的 gettext catalog，缺失时回退到内置字典。"""

    fallback_template = ERROR_MESSAGES.get(locale, ERROR_MESSAGES["zh"]).get(
        message_key,
        ERROR_MESSAGES["zh"].get(message_key, message_key),
    )
    try:
        translation = gettext.translation("messages", localedir=LOCALE_DIR, languages=[locale])
        template = translation.gettext(message_key)
        if template == message_key:
            template = fallback_template
    except FileNotFoundError:
        template = fallback_template

    try:
        return template.format(**(params or {}))
    except (KeyError, ValueError):
        return template


def error_payload(error: AppError, locale: str) -> dict[str, Any]:
    """生成统一错误响应；附带结构化参数，开发模式可附带 debug_message 方便定位。"""

    message_key = error.message_key or error.code
    payload: dict[str, Any] = {
        "code": error.code,
        "message": translate(message_key, locale, error.params),
    }
    if error.params:
        payload["params"] = dict(error.params)
    if get_settings().comaic_debug_errors and error.debug_message:
        payload["debug_message"] = _redact_sensitive_text(error.debug_message)
    return payload


def log_api_exception(exc: Exception, error: AppError, *, source: str) -> None:
    """统一记录 API/SSE 异常，并避免把请求体或敏感凭据写入日志。"""

    message = _redact_sensitive_text(str(exc) or error.code)
    exception_name = type(exc).__name__
    if error.status_code < 500:
        logger.warning(
            "API error source=%s status=%s code=%s exception=%s message=%s",
            source,
            error.status_code,
            error.code,
            exception_name,
            message,
        )
        return

    # format_tb 只输出调用位置和代码行，不附带局部变量；异常消息单独脱敏后记录。
    # traceback.format_tb() 会带上抛异常的源码行；源码行本身也可能包含
    # 用户输入或凭据，因此不能只脱敏异常消息。
    traceback_text = "".join(traceback.format_tb(exc.__traceback__)).rstrip()
    for pattern, replacement in SENSITIVE_LOG_PATTERNS:
        traceback_text = pattern.sub(replacement, traceback_text)
    if len(traceback_text) > MAX_LOG_MESSAGE_LENGTH:
        traceback_text = f"{traceback_text[:MAX_LOG_MESSAGE_LENGTH]}..."
    logger.error(
        "API error source=%s status=%s code=%s exception=%s message=%s%s",
        source,
        error.status_code,
        error.code,
        exception_name,
        message,
        f"\nTraceback frames:\n{traceback_text}" if traceback_text else "",
    )


def http_exception(exc: Exception, locale: str) -> HTTPException:
    """把 Service/Repository 抛出的异常转换为本地化 HTTPException。"""

    error = app_error_from_exception(exc)
    log_api_exception(exc, error, source="http")
    return HTTPException(status_code=error.status_code, detail=error_payload(error, locale))


def sse_error_payload(exc: Exception, locale: str) -> dict[str, Any]:
    """SSE error 事件也使用同样的 code/message 结构。"""

    error = app_error_from_exception(exc)
    log_api_exception(exc, error, source="sse")
    return error_payload(error, locale)


def _redact_sensitive_text(text: str) -> str:
    """脱敏常见 API Key、Bearer Token 和凭据字段，并限制单条日志长度。"""

    redacted = text.replace("\r", "\\r").replace("\n", "\\n")
    for pattern, replacement in SENSITIVE_LOG_PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    if len(redacted) > MAX_LOG_MESSAGE_LENGTH:
        return f"{redacted[:MAX_LOG_MESSAGE_LENGTH]}..."
    return redacted


def app_error_from_exception(exc: Exception) -> AppError:
    """兼容旧代码里的 ValueError 文案，把它们映射为稳定错误码。"""

    if isinstance(exc, AppError):
        return exc
    if isinstance(exc, ValueError):
        code, status_code = code_from_message(str(exc))
        params: dict[str, Any] = {}
        if code == "common.required_text":
            params["field"] = str(exc).split(" cannot be empty", 1)[0]
        return AppError(code=code, status_code=status_code, params=params, debug_message=str(exc))
    return AppError(code=DEFAULT_ERROR_CODE, status_code=500, debug_message=str(exc))


def code_from_message(message: str) -> tuple[str, int]:
    """集中维护旧异常文本到错误码的映射，避免前端继续解析英文字符串。"""

    lowered = message.lower()
    if "project title cannot be empty" in lowered:
        return "project.title_empty", 400
    if "comicproject not found" in lowered:
        return "project.not_found", 404
    if "session is not an outline" in lowered:
        return "outline.session_invalid", 400
    if "session not found" in lowered:
        return "session.not_found", 404
    if "outlineversion does not belong" in lowered:
        return "outline.version_project_mismatch", 400
    if "outlineversion not found" in lowered:
        return "outline.version_not_found", 404
    if "outlineversion is not confirmed" in lowered:
        return "outline.version_not_confirmed", 400
    if "active outline not found" in lowered:
        return "outline.required", 400
    if "scriptgenerationtask must be succeeded" in lowered:
        return "script.task_not_succeeded", 400
    if "scriptgenerationtask not found" in lowered:
        return "script.task_not_found", 404
    if "scriptsection not found" in lowered:
        return "script.section_not_found", 404
    if "comicpage not found" in lowered or "comicpage not found for project" in lowered:
        return "script.page_not_found", 404
    if "total_pages must be greater" in lowered:
        return "script.total_pages_invalid", 400
    if "page_no must be between" in lowered:
        return "script.page_range_invalid", 400
    if "generated script missing page_no" in lowered:
        return "script.generated_page_missing", 400
    if "page field cannot be empty" in lowered:
        return "script.page_field_empty", 400
    if "section plan" in lowered or "分段计划" in message:
        return "script.section_plan_invalid", 400
    if "section pages" in lowered or "page item" in lowered or "duplicate page_no" in lowered:
        return "script.section_pages_invalid", 400
    if "script pages not found" in lowered:
        return "script.pages_not_found", 404
    if "imagespeccompilation not found" in lowered:
        return "image_spec.compilation_not_found", 404
    if "imagepromptpreset" in lowered and "kind must be" in lowered:
        return "image_spec.preset_kind_invalid", 400
    if "imagepromptpreset not found" in lowered:
        return "image_spec.preset_not_found", 404
    if "generationrun not found" in lowered:
        return "image_generation.run_not_found", 404
    if "imagespec is stale" in lowered:
        return "image_spec.stale", 409
    if "imagespec not found" in lowered:
        return "image_spec.not_found", 409
    if "visual configuration not found" in lowered:
        return "visual_settings.config_not_found", 404
    if "visualasset not found" in lowered or "visualasset file not found" in lowered:
        return "visual_settings.asset_not_found", 404
    if "comicimage file not found" in lowered:
        return "visual_settings.image_not_found", 404
    if (
        "visual asset" in lowered
        or "outfitvariant not found" in lowered
    ):
        return "visual_settings.asset_invalid", 400
    if "workflow capabilit" in lowered:
        return "workflow.capability_missing", 400
    if "workflow binding" in lowered or "imagespec source is missing" in lowered:
        return "workflow.binding_invalid", 400
    if "imagegenerationtoolpreset not found" in lowered:
        return "image_generation.workflow_not_found", 404
    if "comfyui generated no images" in lowered or "history contains no images" in lowered:
        return "image_generation.comfyui_no_images", 400
    if "workflow json is invalid" in lowered:
        return "image_generation.workflow_json_invalid", 400
    if "workflow json must be an object" in lowered:
        return "image_generation.workflow_json_object_required", 400
    if "workflow node not found" in lowered:
        return "image_generation.workflow_node_not_found", 400
    if "workflow node has no inputs" in lowered:
        return "image_generation.workflow_node_inputs_missing", 400
    if "workflow input name cannot be empty" in lowered:
        return "image_generation.workflow_input_name_empty", 400
    if "workflow node input not found" in lowered:
        return "image_generation.workflow_input_not_found", 400
    if "workflow seed node id" in lowered:
        return "image_generation.workflow_seed_required", 400
    if "llmconfig not found" in lowered:
        return "llm.config_not_found", 404
    if "llmconfig api key is missing" in lowered:
        return "llm.config_missing", 400
    if "unsupported llm provider" in lowered:
        return "llm.provider_unsupported", 400
    if "llm model names cannot be empty" in lowered:
        return "llm.model_names_empty", 400
    if "llm default model must be included" in lowered:
        return "llm.default_model_invalid", 400
    if "cannot delete the last llmconfig" in lowered:
        return "llm.last_config_delete_forbidden", 400
    if "stored datetime value must include timezone info" in lowered:
        return DEFAULT_ERROR_CODE, 500
    if "cannot be empty" in lowered:
        return "common.required_text", 400
    if "not found" in lowered:
        return "common.not_found", 404
    return "common.validation_error", 400
