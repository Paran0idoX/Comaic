"""在外部请求前冻结图片数组、编号和裁减说明，Provider 只通过 ObjectStore 读取该快照。"""

from copy import deepcopy
import hashlib
from typing import Any

from backend.i18n.errors import AppError
from backend.models.comic import ImageGenerationToolPreset
from backend.models.enums import ImageGenerationProvider, ImagePromptType
from backend.services.reference_prompt_service import apply_reference_prompt
from backend.services.workflow_compiler import parse_bindings, parse_capabilities
from backend.storage.base import ObjectStorageError, ObjectStore
from backend.storage.factory import get_object_store


def frozen_preset(preset: ImageGenerationToolPreset, spec: dict[str, Any]) -> ImageGenerationToolPreset:
    """恢复运行的工具参数；凭据仍读取本地工具配置，不写入运行快照。"""

    snapshot = spec.get("renderer_config")
    if not isinstance(snapshot, dict):
        return preset
    values = {key: deepcopy(getattr(preset, key, None)) for key in _PRESET_FIELDS}
    values.update({key: deepcopy(value) for key, value in snapshot.items() if key in _PRESET_FIELDS})
    values["provider"] = ImageGenerationProvider(values["provider"])
    values["prompt_type"] = ImagePromptType(values["prompt_type"])
    values["api_key"] = preset.api_key
    values["id"] = preset.id
    return ImageGenerationToolPreset(**values)


_PRESET_FIELDS = (
    "name",
    "provider",
    "prompt_type",
    "workflow",
    "bindings",
    "capabilities",
    "comfy_base_url",
    "api_base_url",
    "endpoint_path",
    "model",
    "size",
    "response_format",
    "seed_field_name",
    "negative_prompt_field_name",
    "extra_body",
)


def _snapshot_preset(preset: ImageGenerationToolPreset) -> dict[str, Any]:
    return {
        key: (
            getattr(preset, key).value
            if hasattr(getattr(preset, key, None), "value")
            else deepcopy(getattr(preset, key, None))
        )
        for key in _PRESET_FIELDS
    }


def _tool_params(preset: ImageGenerationToolPreset) -> dict[str, Any]:
    return {"tool_preset_id": int(preset.id)} if preset.id is not None else {}


def _asset_params(item: dict[str, Any]) -> dict[str, Any]:
    raw_asset_id = item.get("asset_id") or item.get("id")
    if isinstance(raw_asset_id, int) and not isinstance(raw_asset_id, bool) and raw_asset_id > 0:
        return {"asset_id": raw_asset_id}
    return {}


def _freeze_render_dimensions(spec: dict[str, Any], preset: ImageGenerationToolPreset) -> None:
    """页面未指定尺寸时，从显式宽高绑定读取工作流默认值并冻结，避免删掉必需输入。"""

    if preset.provider != ImageGenerationProvider.COMFYUI:
        return
    workflow = preset.workflow if isinstance(preset.workflow, dict) else {}
    for binding in parse_bindings(preset.bindings).bindings:
        if binding.source not in {"render.width", "render.height"}:
            continue
        field = binding.source.split(".")[1]
        render = spec.setdefault("render", {})
        if field in render:
            continue
        value = workflow.get(binding.node_id, {}).get("inputs", {}).get(binding.input_name)
        # 连线和示例字符串不能当作尺寸，配置问题仍须在任何外部请求前拦截。
        if type(value) is not int or value <= 0:
            raise AppError(
                "reference.input.configuration_invalid",
                params=_tool_params(preset),
            )
        render[field] = value


def prepare_renderer_spec(
    spec: dict[str, Any],
    preset: ImageGenerationToolPreset,
    *,
    strict_capacity: bool = False,
    store: ObjectStore | None = None,
) -> dict[str, Any]:
    """按工具容量冻结实际传图；被选中对象无效或内容变化时在上传和提交前失败。"""

    resolved_store = store or get_object_store()
    result = deepcopy(spec)
    if result.get("reference_inputs"):
        # 继续任务使用已冻结的输入，不能重新按新素材或新工具容量裁减。
        frozen = frozen_preset(preset, result)
        for item in result["reference_inputs"].get("items", []):
            read_verified_object_bytes(
                item,
                require_local=frozen.provider
                in {
                    ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
                    ImageGenerationProvider.GEMINI_GENERATE_CONTENT,
                },
                store=resolved_store,
            )
        return result
    _freeze_render_dimensions(result, preset)
    plan = result.get("reference_plan")
    if not isinstance(plan, dict):
        result["renderer_config"] = _snapshot_preset(preset)
        return result
    capabilities = parse_capabilities(preset.capabilities)
    config = capabilities.reference_images
    is_comfy = preset.provider == ImageGenerationProvider.COMFYUI
    is_gemini = preset.provider == ImageGenerationProvider.GEMINI_GENERATE_CONTENT
    slots = len(parse_bindings(preset.bindings).reference_slots) if is_comfy else config.max_images
    supported = bool({"reference_image", "img2img"}.intersection(item.value for item in capabilities.features))
    if not is_comfy and not is_gemini and config.transport == "none":
        supported = False
    capacity = min(config.max_images, slots) if supported else 0
    items = deepcopy(plan.get("items") or [])
    omitted = deepcopy(plan.get("omitted") or [])
    degradations: list[dict[str, str]] = []
    if config.requires_canvas:
        canvas = result.get("reference_canvas")
        if not isinstance(canvas, dict):
            raise AppError(
                "reference.input.canvas_required",
                params=_tool_params(preset),
            )
        canvas = deepcopy(canvas)
        canvas.update(purpose="canvas", is_primary=True, is_required=True, priority=-1)
        items.insert(0, canvas)
    valid: list[dict[str, Any]] = []
    seen: set[Any] = set()
    for item in items:
        identity = (
            item.get("asset_id", item.get("id"))
            or item.get("object_id")
            or item.get("object_key")
        )
        if identity in seen:
            continue
        seen.add(identity)
        valid.append(item)
    primaries = [item for item in valid if item.get("is_primary", True)]
    if strict_capacity and len(primaries) > capacity:
        raise AppError(
            "reference.input.capacity_exceeded",
            params={"capacity": capacity, "required": len(primaries), **_tool_params(preset)},
        )
    # 先为各对象主参考保留位置，辅助图片不能挤掉场景或普通可见物品。
    ranked = sorted(
        enumerate(valid),
        key=lambda pair: (
            not pair[1].get("is_primary", True),
            -1
            if pair[1].get("purpose") == "canvas"
            else {"character": 0, "scene": 1, "prop": 2}.get((pair[1].get("owner") or {}).get("category"), 3),
            pair[1].get("priority", 100),
            pair[0],
        ),
    )
    selected_indexes = {index for index, _ in ranked[:capacity]}
    selected: list[dict[str, Any]] = []
    for index, item in enumerate(valid):
        if index not in selected_indexes:
            omitted.append(
                {**item, "reason_code": "reference.capacity_exceeded", "reason": "Tool image capacity exceeded"}
            )
            degradations.append(
                {"code": "reference.capacity_exceeded", "message": "Reference image omitted due to tool capacity"}
            )
            continue
        # 参考图缺少可以只提示，但实际将要传入的对象必须可读且内容未变。
        read_verified_object_bytes(item, require_local=not is_comfy, store=resolved_store)
        item.update(order=len(selected) + 1)
        selected.append(item)
    if config.requires_canvas and (not selected or selected[0].get("purpose") != "canvas"):
        raise AppError(
            "reference.input.capacity_exceeded",
            params={"capacity": capacity, "required": 1, **_tool_params(preset)},
        )
    result["reference_inputs"] = {
        "schema_version": 1,
        "order_known": True,
        "transport": "comfyui" if is_comfy else ("gemini_inline" if is_gemini else config.transport.value),
        "capacity": capacity,
        "items": selected,
        "omitted": omitted,
        "degradations": degradations,
    }
    required = list(result.get("required_capabilities") or [])
    if not selected:
        required = [item for item in required if item != "reference_image"]
    elif "reference_image" not in required:
        required.append("reference_image")
    result["required_capabilities"] = required
    if selected:
        apply_reference_prompt(result, selected, label_format=config.label_format)
    result["renderer_config"] = _snapshot_preset(preset)
    return result


def validate_renderer_spec(
    spec: dict[str, Any],
    preset: ImageGenerationToolPreset,
    seed: int = 0,
    *,
    store: ObjectStore | None = None,
) -> None:
    """整批生成先检查对象与工具配置，无法提交的输入保持零上传、零提交。"""

    from backend.services.workflow_compiler import WorkflowCompiler

    resolved_store = store or get_object_store()
    preset = frozen_preset(preset, spec)
    if preset.provider == ImageGenerationProvider.COMFYUI:
        bindings = parse_bindings(preset.bindings)

        def check_objects(value: Any) -> None:
            if isinstance(value, dict):
                if value.get("object_key"):
                    read_verified_object_bytes(value, require_local=True, store=resolved_store)
                for child in value.values():
                    check_objects(child)
            elif isinstance(value, list):
                for child in value:
                    check_objects(child)

        if spec.get("reference_inputs"):
            check_objects(spec["reference_inputs"].get("items", []))
            for binding in bindings.bindings:
                if ".controls." in binding.source:
                    try:
                        check_objects(WorkflowCompiler.resolve_value(spec, binding.source))
                    except (KeyError, IndexError, TypeError):
                        pass
        else:
            check_objects(spec)
        checked = deepcopy(spec)

        def mark_upload_names(value: Any) -> None:
            # 真实上传前用占位值验证同一条 binding 路径。
            if isinstance(value, dict):
                if value.get("object_key"):
                    value["renderer_name"] = "pending-upload.png"
                for child in value.values():
                    mark_upload_names(child)
            elif isinstance(value, list):
                for child in value:
                    mark_upload_names(child)

        mark_upload_names(checked)
        compiled = WorkflowCompiler().compile(
            workflow=preset.workflow if isinstance(preset.workflow, dict) else {},
            spec=checked,
            seed=seed,
            capabilities=parse_capabilities(preset.capabilities),
            bindings=bindings,
        )
        if any(item["code"] == "workflow.binding_source_missing" for item in compiled.degradations):
            raise AppError("reference.input.configuration_invalid", params=_tool_params(preset))
    elif preset.provider == ImageGenerationProvider.GEMINI_GENERATE_CONTENT:
        if not preset.api_base_url or not preset.model:
            raise AppError("reference.input.configuration_invalid", params=_tool_params(preset))
        if preset.extra_body is not None:
            extra = preset.extra_body
            if not isinstance(extra, dict) or "contents" in extra:
                raise AppError("reference.input.configuration_invalid", params=_tool_params(preset))
    else:
        if not preset.api_base_url or not preset.model:
            raise AppError("reference.input.configuration_invalid", params=_tool_params(preset))
        config = parse_capabilities(preset.capabilities).reference_images
        if (spec.get("reference_inputs") or {}).get("items") and config.transport not in {"multipart", "json_data_url"}:
            raise AppError("reference.input.configuration_invalid", params=_tool_params(preset))
        if preset.extra_body is not None:
            extra = preset.extra_body
            protected = {
                "model",
                "prompt",
                "n",
                config.image_field_name,
                preset.seed_field_name,
                preset.negative_prompt_field_name,
            }
            if not isinstance(extra, dict) or protected.intersection(extra):
                raise AppError("reference.input.configuration_invalid", params=_tool_params(preset))


def read_verified_object_bytes(
    item: dict[str, Any],
    *,
    require_local: bool,
    store: ObjectStore | None = None,
) -> bytes | None:
    """一次性从 ObjectStore 读取并校验 sha256，供校验和上传复用同一份字节以消除 TOCTOU。"""

    asset_params = _asset_params(item)
    object_key = item.get("object_key")
    if not object_key:
        raise AppError("reference.input.file_unavailable", params=asset_params)
    resolved_store = store or get_object_store()
    try:
        content = resolved_store.read_bytes(str(object_key))
    except (ObjectStorageError, OSError) as exc:
        raise AppError("reference.input.file_unavailable", params=asset_params) from exc
    if item.get("sha256") and hashlib.sha256(content).hexdigest() != item["sha256"]:
        raise AppError("reference.input.file_changed", params=asset_params)
    return content
