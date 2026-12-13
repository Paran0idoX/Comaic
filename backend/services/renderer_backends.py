import asyncio
import base64
from dataclasses import dataclass, field
import json
from pathlib import Path
from time import monotonic
from typing import Any, Protocol
from uuid import uuid4

import requests

from backend.i18n.errors import AppError
from backend.models.comic import ImageGenerationToolPreset
from backend.models.enums import ImageGenerationProvider
from backend.services.reference_inputs import (
    frozen_preset,
    prepare_renderer_spec,
    read_verified_object_bytes,
    validate_renderer_spec,
)
from backend.services.workflow_compiler import (
    WorkflowCompiler,
    parse_bindings,
    parse_capabilities,
)
from backend.storage.base import ObjectStore
from backend.storage.factory import get_object_store
from backend.tools.comfyui_client import ComfyUIClient
from backend.utils.json_utils import canonical_hash


@dataclass(frozen=True)
class RendererSubmission:
    external_id: str
    applied_spec: dict[str, Any]
    workflow: dict[str, Any] | None
    workflow_hash: str | None
    degradations: list[dict[str, str]]
    seed_applied: bool
    context: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RenderedArtifact:
    content: bytes
    filename: str


class RendererBackend(Protocol):
    async def submit(
        self,
        *,
        spec: dict[str, Any],
        seed: int,
    ) -> RendererSubmission: ...

    async def wait(
        self,
        submission: RendererSubmission,
        *,
        poll_interval_seconds: float,
        timeout_seconds: float,
    ) -> list[RenderedArtifact]: ...


def _filename_for_object(item: dict[str, Any], digest: str) -> str:
    object_key = str(item.get("object_key") or "")
    suffix = Path(object_key).suffix if object_key else ""
    if not suffix:
        mime = str(item.get("mime_type") or "").lower()
        suffix = {"image/jpeg": ".jpg", "image/webp": ".webp"}.get(mime, ".png")
    return f"{digest}{suffix}"


class ComfyUIBackend:
    """ComfyUI Renderer：从 ObjectStore 单次读取并校验条件资产、编译 binding、排队并下载结果。"""

    def __init__(
        self,
        preset: ImageGenerationToolPreset,
        default_client: ComfyUIClient,
        *,
        store: ObjectStore | None = None,
    ):
        self.preset = preset
        self.store = store or get_object_store()
        self.client = (
            ComfyUIClient(preset.comfy_base_url)
            if preset.comfy_base_url and preset.comfy_base_url != getattr(default_client, "base_url", None)
            else default_client
        )
        self.compiler = WorkflowCompiler()

    async def submit(
        self,
        *,
        spec: dict[str, Any],
        seed: int,
    ) -> RendererSubmission:
        if not isinstance(self.preset.workflow, dict):
            raise ValueError("Workflow JSON is required for ComfyUI image generation.")
        applied_spec = prepare_renderer_spec(spec, self.preset, store=self.store)
        preset = frozen_preset(self.preset, applied_spec)
        self.client = (
            ComfyUIClient(preset.comfy_base_url)
            if preset.comfy_base_url and preset.comfy_base_url != self.preset.comfy_base_url
            else self.client
        )
        bindings = parse_bindings(preset.bindings)
        workflow = preset.workflow if isinstance(preset.workflow, dict) else {}
        validate_renderer_spec(applied_spec, preset, seed, store=self.store)
        if applied_spec.get("reference_inputs"):
            # 先用临时名字完成纯本地编译校验，严格失败不会先上传产生副作用。
            await self._resolve_assets(applied_spec["reference_inputs"]["items"], {})
            # 独立控制素材仍按显式 binding 传输；非计划的身份/造型图片不自动上传。
            for binding in bindings.bindings:
                if ".controls." in binding.source:
                    try:
                        current = WorkflowCompiler.resolve_value(applied_spec, binding.source)
                        await self._resolve_assets(current, {})
                    except (KeyError, IndexError, TypeError):
                        pass
        else:
            await self._resolve_assets(applied_spec, {})

        compiled = self.compiler.compile(
            workflow=workflow,
            spec=applied_spec,
            seed=seed,
            capabilities=parse_capabilities(preset.capabilities),
            bindings=bindings,
        )
        external_id = await asyncio.to_thread(
            self.client.queue_prompt,
            compiled.workflow,
        )
        # 保存实际使用的地址，默认环境地址日后变化也不能把恢复查询发往另一台服务。
        if getattr(self.client, "base_url", None):
            compiled.applied_spec.setdefault("renderer_config", {})["comfy_base_url"] = self.client.base_url
        return RendererSubmission(
            external_id=external_id,
            applied_spec=compiled.applied_spec,
            workflow=compiled.workflow,
            workflow_hash=canonical_hash(compiled.workflow),
            # 容量裁减与缺图提示也进入运行摘要，避免界面把少传的参考图显示为完整应用。
            degradations=compiled.degradations + (applied_spec.get("reference_inputs") or {}).get("degradations", []),
            seed_applied=any(item.source == "render.seed" for item in bindings.bindings),
        )

    async def wait(
        self,
        submission: RendererSubmission,
        *,
        poll_interval_seconds: float,
        timeout_seconds: float,
    ) -> list[RenderedArtifact]:
        deadline = monotonic() + max(0.01, timeout_seconds)
        while True:
            history = await asyncio.to_thread(
                self.client.get_history,
                submission.external_id,
            )
            # 工作流失败时 history 仍可能带有参考预览或部分产物，不能把它们当作成功结果。
            execution_error = self.client.extract_execution_error(
                history,
                submission.external_id,
            )
            if execution_error:
                raise AppError(
                    "image_generation.comfyui_execution_failed",
                    status_code=502,
                    debug_message=(
                        f"ComfyUI prompt {submission.external_id} failed: "
                        f"{execution_error}"
                    ),
                )
            images = self.client.extract_output_images(history, submission.external_id)
            if images:
                break
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise AppError(
                    "image_generation.comfyui_timeout",
                    status_code=504,
                    debug_message=(
                        f"ComfyUI prompt {submission.external_id} did not finish within "
                        f"{timeout_seconds:g} seconds."
                    ),
                )
            await asyncio.sleep(min(poll_interval_seconds, remaining))
        result: list[RenderedArtifact] = []
        for image in images:
            content = await asyncio.to_thread(
                self.client.download_view_image,
                filename=image["filename"],
                subfolder=image["subfolder"],
                image_type=image["type"],
            )
            result.append(RenderedArtifact(content=content, filename=image["filename"]))
        return result

    async def _resolve_assets(self, value: Any, uploaded: dict[str, str]) -> None:
        """从 ObjectStore 单次读取并校验对象字节，上传至 ComfyUI 后写入 renderer_name。"""

        if isinstance(value, list):
            for item in value:
                await self._resolve_assets(item, uploaded)
            return
        if not isinstance(value, dict):
            return
        if value.get("storage_kind") == "local_file" and value.get("object_key"):
            content = await asyncio.to_thread(
                read_verified_object_bytes,
                value,
                require_local=True,
                store=self.store,
            )
            assert content is not None
            digest = str(value.get("sha256") or canonical_hash({"key": str(value["object_key"])}))
            remote_name = uploaded.get(digest)
            if remote_name is None:
                remote_name = await asyncio.to_thread(
                    self.client.upload_image,
                    content=content,
                    filename=_filename_for_object(value, digest),
                    subfolder=f"comaic/{digest[:2]}",
                    overwrite=False,
                )
                uploaded[digest] = remote_name
            value["renderer_name"] = remote_name
        elif value.get("storage_kind") == "renderer_locator" and value.get("renderer_locator"):
            value["renderer_name"] = value["renderer_locator"]
        for child in value.values():
            await self._resolve_assets(child, uploaded)


class OpenAIImagesBackend:
    """兼容文字生图、multipart 原图数组与 JSON data URL 数组的有限传输方式。"""

    def __init__(self, preset: ImageGenerationToolPreset, *, store: ObjectStore | None = None):
        self.preset = preset
        self.store = store or get_object_store()

    async def submit(
        self,
        *,
        spec: dict[str, Any],
        seed: int,
    ) -> RendererSubmission:
        applied_spec = prepare_renderer_spec(spec, self.preset, store=self.store)
        preset = frozen_preset(self.preset, applied_spec)
        required = set(applied_spec.get("required_capabilities", []))
        available = {"txt2img"}
        if (applied_spec.get("reference_inputs") or {}).get("items"):
            available.add("reference_image")
            if any(item.get("purpose") == "canvas" for item in applied_spec["reference_inputs"]["items"]):
                available.add("img2img")
        missing = sorted(required - available)
        degradations = [
            {
                "code": "workflow.capability_missing",
                "message": f"OpenAI Images compatible backend cannot apply {item}.",
            }
            for item in missing
        ]
        degradations.extend((applied_spec.get("reference_inputs") or {}).get("degradations", []))
        if not preset.seed_field_name:
            degradations.append(
                {
                    "code": "workflow.seed_not_applied",
                    "message": "Image API does not expose a seed field.",
                }
            )
        if (applied_spec.get("prompt") or {}).get("negative") and not preset.negative_prompt_field_name:
            degradations.append(
                {
                    "code": "workflow.condition_unbound",
                    "message": "Image API does not expose a negative prompt field.",
                }
            )
        payload = await asyncio.to_thread(self._request, spec=applied_spec, seed=seed)
        external_id = str(payload.get("id") or f"image-api-{uuid4().hex}")
        return RendererSubmission(
            external_id=external_id,
            applied_spec=applied_spec,
            workflow=None,
            workflow_hash=None,
            degradations=degradations,
            seed_applied=bool(preset.seed_field_name),
            context={"response": payload},
        )

    async def wait(
        self,
        submission: RendererSubmission,
        *,
        poll_interval_seconds: float,
        timeout_seconds: float,
    ) -> list[RenderedArtifact]:
        del poll_interval_seconds, timeout_seconds
        image_items = submission.context.get("response", {}).get("data")
        if not isinstance(image_items, list) or not image_items:
            raise ValueError("Image generation API returned no images.")
        result: list[RenderedArtifact] = []
        for index, item in enumerate(image_items, start=1):
            content = await asyncio.to_thread(self._content, item)
            result.append(
                RenderedArtifact(
                    content=content,
                    filename=f"{submission.external_id}_{index}.png",
                )
            )
        return result

    def _request(self, *, spec: dict[str, Any], seed: int) -> dict[str, Any]:
        preset = frozen_preset(self.preset, spec)
        if not preset.api_base_url or not preset.model:
            raise ValueError("Image API base URL and model are required.")
        body: dict[str, Any] = {
            "model": preset.model,
            "prompt": spec["prompt"]["positive"],
            "n": 1,
        }
        if preset.size:
            body["size"] = preset.size
        if preset.response_format:
            body["response_format"] = preset.response_format
        config = parse_capabilities(preset.capabilities).reference_images
        if preset.extra_body is not None:
            extra = preset.extra_body
            if not isinstance(extra, dict):
                raise ValueError("Extra body JSON must be an object.")
            protected = {
                "model",
                "prompt",
                "n",
                config.image_field_name,
                preset.seed_field_name,
                preset.negative_prompt_field_name,
            }
            if protected.intersection(extra):
                raise ValueError("Extra API body cannot override frozen prompt, images, model or seed")
            body.update(extra)
        if spec.get("render", {}).get("width") and spec.get("render", {}).get("height"):
            # 本次参考图的冻结尺寸优先于工具的扩展 body，避免静默覆盖用户输入。
            body["size"] = f"{spec['render']['width']}x{spec['render']['height']}"
        if preset.seed_field_name:
            body[preset.seed_field_name] = seed
        negative = spec.get("prompt", {}).get("negative")
        if negative and preset.negative_prompt_field_name:
            body[preset.negative_prompt_field_name] = negative
        headers = {"Content-Type": "application/json"}
        if preset.api_key:
            headers["Authorization"] = f"Bearer {preset.api_key}"
        images = (spec.get("reference_inputs") or {}).get("items", [])
        endpoint = (config.edit_endpoint_path if images else preset.endpoint_path or "/images/generations").lstrip("/")
        url = f"{preset.api_base_url.rstrip('/')}/{endpoint}"
        if images and config.transport == "multipart":
            files = []
            for item in images:
                content = read_verified_object_bytes(item, require_local=True, store=self.store)
                assert content is not None
                digest = str(item.get("sha256") or "ref")
                files.append(
                    (
                        config.image_field_name,
                        (_filename_for_object(item, digest), content, item.get("mime_type") or "image/png"),
                    )
                )
            headers.pop("Content-Type")
            data = {
                key: json.dumps(value) if isinstance(value, (dict, list, bool)) else str(value)
                for key, value in body.items()
            }
            response = requests.post(url, data=data, files=files, headers=headers, timeout=180)
        else:
            if images:
                if config.transport != "json_data_url":
                    raise ValueError("Image API has no configured reference image transport")
                encoded_images = []
                for item in images:
                    content = read_verified_object_bytes(item, require_local=True, store=self.store)
                    assert content is not None
                    mime = item.get("mime_type") or "image/png"
                    encoded_images.append(f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}")
                body[config.image_field_name] = encoded_images
            response = requests.post(url, json=body, headers=headers, timeout=180)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("Image generation API response must be a JSON object.")
        return payload

    @staticmethod
    def _content(item: Any) -> bytes:
        if not isinstance(item, dict):
            raise ValueError("Image generation API image item must be an object.")
        if isinstance(item.get("b64_json"), str) and item["b64_json"].strip():
            return base64.b64decode(item["b64_json"])
        if isinstance(item.get("url"), str) and item["url"].strip():
            response = requests.get(item["url"], timeout=180)
            response.raise_for_status()
            return response.content
        raise ValueError("Image generation API item contains neither b64_json nor url.")


_GEMINI_ASPECT_RATIOS: tuple[tuple[str, float], ...] = (
    ("1:1", 1.0),
    ("2:3", 2 / 3),
    ("3:2", 3 / 2),
    ("3:4", 3 / 4),
    ("4:3", 4 / 3),
    ("4:5", 4 / 5),
    ("5:4", 5 / 4),
    ("9:16", 9 / 16),
    ("16:9", 16 / 9),
    ("21:9", 21 / 9),
)


def _gemini_aspect_ratio(size: str | None) -> str | None:
    """将 WIDTHxHEIGHT 映射到 Gemini imageConfig.aspectRatio 最接近的标准比例。"""

    if not size or "x" not in size.lower():
        return None
    parts = size.lower().split("x", 1)
    try:
        width = int(parts[0].strip())
        height = int(parts[1].strip())
    except ValueError:
        return None
    if width <= 0 or height <= 0:
        return None
    ratio = width / height
    return min(_GEMINI_ASPECT_RATIOS, key=lambda item: abs(item[1] - ratio))[0]


def _deep_merge_dict(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """递归合并字典，避免 extra_body 覆盖 generationConfig 里已设置的基础项。"""

    merged = dict(base)
    for key, value in override.items():
        if isinstance(merged.get(key), dict) and isinstance(value, dict):
            merged[key] = _deep_merge_dict(merged[key], value)
        else:
            merged[key] = value
    return merged


class GeminiGenerateContentBackend:
    """Google Gemini 原生 generateContent 多模态生图后端，支持 inlineData 参考图输入与输出。"""

    def __init__(self, preset: ImageGenerationToolPreset, *, store: ObjectStore | None = None):
        self.preset = preset
        self.store = store or get_object_store()

    async def submit(
        self,
        *,
        spec: dict[str, Any],
        seed: int,
    ) -> RendererSubmission:
        applied_spec = prepare_renderer_spec(spec, self.preset, store=self.store)
        preset = frozen_preset(self.preset, applied_spec)
        required = set(applied_spec.get("required_capabilities", []))
        available = {"txt2img"}
        if (applied_spec.get("reference_inputs") or {}).get("items"):
            available.add("reference_image")
            if any(item.get("purpose") == "canvas" for item in applied_spec["reference_inputs"]["items"]):
                available.add("img2img")
        missing = sorted(required - available)
        degradations = [
            {
                "code": "workflow.capability_missing",
                "message": f"Gemini generateContent backend cannot apply {item}.",
            }
            for item in missing
        ]
        degradations.extend((applied_spec.get("reference_inputs") or {}).get("degradations", []))
        if not preset.seed_field_name:
            degradations.append(
                {
                    "code": "workflow.seed_not_applied",
                    "message": "Gemini API does not expose a seed field in this tool config.",
                }
            )
        if (applied_spec.get("prompt") or {}).get("negative") and not preset.negative_prompt_field_name:
            degradations.append(
                {
                    "code": "workflow.condition_unbound",
                    "message": "Gemini generateContent API does not expose a negative prompt field.",
                }
            )
        payload = await asyncio.to_thread(self._request, spec=applied_spec, seed=seed)
        external_id = str(payload.get("responseId") or payload.get("id") or f"gemini-api-{uuid4().hex}")
        return RendererSubmission(
            external_id=external_id,
            applied_spec=applied_spec,
            workflow=None,
            workflow_hash=None,
            degradations=degradations,
            seed_applied=bool(preset.seed_field_name),
            context={"response": payload},
        )

    async def wait(
        self,
        submission: RendererSubmission,
        *,
        poll_interval_seconds: float,
        timeout_seconds: float,
    ) -> list[RenderedArtifact]:
        del poll_interval_seconds, timeout_seconds
        response = submission.context.get("response", {})
        candidates = response.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("Gemini API returned no candidates.")
        result: list[RenderedArtifact] = []
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            content = candidate.get("content")
            parts = content.get("parts") if isinstance(content, dict) else None
            if not isinstance(parts, list):
                continue
            for part in parts:
                if not isinstance(part, dict) or part.get("thought") is True:
                    continue
                inline = part.get("inlineData") or part.get("inline_data")
                if not isinstance(inline, dict):
                    continue
                raw_data = inline.get("data")
                if not isinstance(raw_data, str) or not raw_data.strip():
                    continue
                mime = str(inline.get("mimeType") or inline.get("mime_type") or "image/png").lower()
                suffix = {"image/jpeg": ".jpg", "image/webp": ".webp"}.get(mime, ".png")
                result.append(
                    RenderedArtifact(
                        content=base64.b64decode(raw_data),
                        filename=f"{submission.external_id}_{len(result) + 1}{suffix}",
                    )
                )
        if not result:
            raise ValueError("Gemini API returned no images.")
        return result

    def _request(self, *, spec: dict[str, Any], seed: int) -> dict[str, Any]:
        preset = frozen_preset(self.preset, spec)
        if not preset.api_base_url or not preset.model:
            raise ValueError("Gemini API base URL and model are required.")
        parts: list[dict[str, Any]] = []
        images = (spec.get("reference_inputs") or {}).get("items", [])
        for item in images:
            content = read_verified_object_bytes(item, require_local=True, store=self.store)
            assert content is not None
            mime = item.get("mime_type") or "image/png"
            parts.append(
                {
                    "inlineData": {
                        "mimeType": mime,
                        "data": base64.b64encode(content).decode("ascii"),
                    }
                }
            )
        parts.append({"text": spec["prompt"]["positive"]})
        generation_config: dict[str, Any] = {
            "responseModalities": ["TEXT", "IMAGE"],
        }
        render = spec.get("render") or {}
        size_value = (
            f"{render['width']}x{render['height']}"
            if render.get("width") and render.get("height")
            else preset.size
        )
        aspect_ratio = _gemini_aspect_ratio(size_value)
        if aspect_ratio:
            generation_config["imageConfig"] = {"aspectRatio": aspect_ratio}
        if preset.seed_field_name:
            generation_config[preset.seed_field_name] = seed
        negative = spec.get("prompt", {}).get("negative")
        if negative and preset.negative_prompt_field_name:
            generation_config[preset.negative_prompt_field_name] = negative
        body: dict[str, Any] = {
            "contents": [{"parts": parts}],
            "generationConfig": generation_config,
        }
        if preset.extra_body is not None:
            extra = preset.extra_body
            if not isinstance(extra, dict):
                raise ValueError("Extra body JSON must be an object.")
            if "contents" in extra:
                raise ValueError("Extra API body cannot override frozen contents")
            body = _deep_merge_dict(body, extra)
        headers = {"Content-Type": "application/json"}
        if preset.api_key:
            headers["x-goog-api-key"] = preset.api_key
        raw_endpoint = preset.endpoint_path or "/models/{model}:generateContent"
        endpoint = raw_endpoint.replace("{model}", preset.model).lstrip("/")
        url = f"{preset.api_base_url.rstrip('/')}/{endpoint}"
        response = requests.post(url, json=body, headers=headers, timeout=180)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("Gemini API response must be a JSON object.")
        return payload


def backend_for_preset(
    preset: ImageGenerationToolPreset,
    *,
    default_comfy_client: ComfyUIClient,
    store: ObjectStore | None = None,
) -> RendererBackend:
    if preset.provider == ImageGenerationProvider.COMFYUI:
        return ComfyUIBackend(preset, default_comfy_client, store=store)
    if preset.provider == ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE:
        return OpenAIImagesBackend(preset, store=store)
    if preset.provider == ImageGenerationProvider.GEMINI_GENERATE_CONTENT:
        return GeminiGenerateContentBackend(preset, store=store)
    raise ValueError(f"Unsupported image generation provider: {preset.provider.value}")
