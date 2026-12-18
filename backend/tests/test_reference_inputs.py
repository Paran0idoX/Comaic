"""使用本地原图和模拟HTTP校验发送数组，不调用真实生图服务。"""
from copy import deepcopy
import asyncio
import base64
import hashlib
import json
from pathlib import Path

import pytest
from backend.i18n.errors import AppError

from backend.models.comic import ImageGenerationToolPreset
from backend.models.enums import ImageGenerationProvider, ImagePromptType
from backend.services.reference_inputs import prepare_renderer_spec, validate_renderer_spec
from backend.services.references.selection import ReferenceSelectionService
from backend.services.renderer_backends import ComfyUIBackend, OpenAIImagesBackend
from backend.storage import get_object_store


def _spec(tmp_path, count=3):
    del tmp_path
    store = get_object_store()
    items = []
    for index in range(count):
        key = f"images/test/original-{index}.png"
        store.put(key, f"original image {index}".encode(), content_type="image/png")
        items.append({"asset_id": index + 1, "id": index + 1, "role": "identity_full_body" if index < 2 else "scene_master",
                      "version": 1, "storage_kind": "local_file", "object_id": index + 1, "object_key": key,
                      "object_url": f"/api/objects/{index + 1}/content", "mime_type": "image/png",
                      "owner": {"category": "character" if index < 2 else "scene", "key": "alice" if index < 2 else "room", "name": "Alice" if index < 2 else "Room"},
                      "purpose": "identity" if index == 1 else "appearance", "is_primary": index != 1, "priority": index, "reason": "Same owner"})
    return {"prompt": {"positive": "page camera back", "negative": ""}, "subjects": [], "scene": {},
            "required_capabilities": ["txt2img", "reference_image"], "reference_plan": {"items": items}}


def _preset(transport="json_data_url", capacity=3, comfy=False):
    return ImageGenerationToolPreset(name="mock", provider=ImageGenerationProvider.COMFYUI if comfy else ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
                                    prompt_type=ImagePromptType.NATURAL_LANGUAGE, api_base_url="https://mock.invalid/v1", model="mock-model",
                                    endpoint_path="/images/generations", seed_field_name="seed", negative_prompt_field_name="negative",
                                    capabilities={"features": ["txt2img", "reference_image"], "reference_images": {"max_images": capacity, "transport": "none" if comfy else transport, "label_format": "image_N", "edit_endpoint_path": "/images/edits", "image_field_name": "images"}},
                                    bindings={"bindings": [{"source": "prompt.positive", "node_id": "1", "input_name": "text"}, {"source": "render.seed", "node_id": "2", "input_name": "seed"}], "reference_slots": [{"node_id": str(index + 3), "input_name": "image", "disconnect": [{"node_id": "10", "input_name": f"image{index + 1}"}]} for index in range(3)]},
                                    workflow={"1": {"inputs": {"text": "old"}}, "2": {"inputs": {"seed": 0}}, **{str(index + 3): {"inputs": {"image": "example.png"}} for index in range(3)}, "10": {"inputs": {f"image{index + 1}": [str(index + 3), 0] for index in range(3)}}})


@pytest.mark.parametrize("broken", ["missing", "changed"])
def test_optional_references_still_reject_invalid_transmitted_files(tmp_path, broken):
    store = get_object_store()
    spec = _spec(tmp_path)
    item = spec["reference_plan"]["items"][0]
    key = item["object_key"]
    item["sha256"] = hashlib.sha256(store.read_bytes(key)).hexdigest()
    if broken == "missing":
        store.delete(key)
    else:
        store.put(key, b"changed original", content_type="image/png")
    with pytest.raises(AppError) as caught:
        prepare_renderer_spec(spec, _preset())
    assert caught.value.code == ("reference.input.file_unavailable" if broken == "missing" else "reference.input.file_changed")


def test_tool_without_references_uses_text_and_reports_omissions(tmp_path):
    prepared = prepare_renderer_spec(_spec(tmp_path), _preset(capacity=0))
    assert prepared["reference_inputs"]["items"] == []
    assert len(prepared["reference_inputs"]["omitted"]) == 3
    assert prepared["reference_inputs"]["degradations"]
    assert "reference_image" not in prepared["required_capabilities"]


def test_optional_reference_precheck_blocks_invalid_api_configuration(tmp_path):
    preset = _preset()
    prepared = prepare_renderer_spec(_spec(tmp_path), preset)
    preset.api_base_url = None
    prepared.pop("renderer_config")
    with pytest.raises(AppError, match="reference.input.configuration_invalid"):
        validate_renderer_spec(prepared, preset)


def test_primary_capacity_before_auxiliary_and_freeze(tmp_path):
    preset = _preset(capacity=2)
    spec = _spec(tmp_path)
    prepared = prepare_renderer_spec(spec, preset)
    assert [item["asset_id"] for item in prepared["reference_inputs"]["items"]] == [1, 3]
    assert prepared["reference_inputs"]["omitted"][0]["asset_id"] == 2
    assert "<image1>: Alice" in prepared["prompt"]["positive"]
    assert "<image2>: Room" in prepared["prompt"]["positive"]
    preset.capabilities = _preset(capacity=0).capabilities
    assert prepare_renderer_spec(prepared, preset) == prepared
    assert "reference_inputs" not in spec


@pytest.mark.parametrize("capacity", [5, 6])
def test_three_characters_keep_all_primaries_before_auxiliary_and_renumber(tmp_path, capacity):
    """三人同框先保人物、场景和物品主图，剩余容量才给同角色的辅助图。"""
    store = get_object_store()

    def asset(asset_id, role):
        key = f"images/test/reference-{asset_id}.png"
        content = f"original independent reference {asset_id}".encode()
        store.put(key, content, content_type="image/png")
        return {"id": asset_id, "role": role, "version": 1, "storage_kind": "local_file",
                "object_id": asset_id, "object_key": key, "object_url": f"/api/objects/{asset_id}/content",
                "mime_type": "image/png", "sha256": hashlib.sha256(content).hexdigest()}

    snapshot = {"characters": [
        {"character_key": key, "outline_character_id": index, "name": key.title(),
         "identity_assets": [asset(index * 10 + 1, "identity_full_body"), asset(index * 10 + 2, "identity_face")],
         "outfit": {"variant_id": None, "assets": []}}
        for index, key in enumerate(["alice", "bob", "carol"], 1)
    ], "scene": {"scene_key": "room", "assets": [asset(90, "scene_master")]},
       "prop_catalog": [{"key": "compass", "name": "Compass", "assets": [asset(91, "prop_reference")]}]}
    plan = {"camera": {"shot_type": "wide"}, "subjects": [
        {"character_key": key, "reference_view": "front", "reference_framing": "full_body", "depth_order": depth}
        for depth, key in enumerate(["bob", "alice", "carol"], 1)
    ], "scene": {"background_visible": True, "visible_prop_keys": ["compass"]}}
    references = ReferenceSelectionService.select(snapshot=snapshot, shot_plan=plan)
    preset = _preset(comfy=True, capacity=capacity)
    workflows = Path(__file__).resolve().parents[2] / "workflows"
    preset.workflow = json.loads((workflows / "qwen21_reference_api.json").read_text(encoding="utf-8"))
    preset.bindings = json.loads((workflows / "qwen21_reference_bindings.json").read_text(encoding="utf-8"))
    spec = {"prompt": {"positive": "Three distinct characters in the room.", "negative": ""},
            "reference_plan": references, "subjects": [], "scene": {},
            "required_capabilities": ["txt2img", "reference_image"]}

    from backend.tests.test_reference_batch_snapshot import FakeComfyClient
    client = FakeComfyClient()
    result = asyncio.run(ComfyUIBackend(preset, client).submit(spec=spec, seed=42))
    expected = [21, 11, 31, 22, 90, 91] if capacity == 6 else [21, 11, 31, 90, 91]
    selected = result.applied_spec["reference_inputs"]["items"]
    assert [item["asset_id"] for item in selected] == expected
    assert [item["label"] for item in selected] == [f"<image{index}>" for index in range(1, capacity + 1)]
    assert [upload["content"] for upload in client.uploads] == [f"original independent reference {asset_id}".encode() for asset_id in expected]
    prompt = result.workflow["4"]["inputs"]["prompt"]
    assert prompt.endswith("\nThree distinct characters in the room.")
    assert all(f"<image{index}>:" in prompt for index in range(1, capacity + 1))
    assert f"<image{capacity + 1}>" not in prompt
    if capacity == 6:
        assert "References sharing the same name depict the same subject." in prompt
        assert prompt.count(": Bob (") == 2
    else:
        assert "References sharing the same name depict the same subject." not in prompt
        assert prompt.count(": Bob (") == 1
    assert prompt.count(": Alice (") == prompt.count(": Carol (") == 1
    assert "Use prop references" in prompt
    omitted = result.applied_spec["reference_inputs"]["omitted"]
    assert {item["asset_id"] for item in omitted if item["reason_code"] == "reference.capacity_exceeded"} == ({12, 32} if capacity == 6 else {12, 22, 32})
    assert all(item["is_primary"] for item in selected if item["asset_id"] != 22)
    prepared_again = prepare_renderer_spec(result.applied_spec, preset)
    assert prepared_again["prompt"]["positive"] == prompt
    assert all(str(index + 10) not in result.workflow for index in range(capacity + 1, 7))


@pytest.mark.parametrize("transport", ["multipart", "json_data_url"])
def test_external_api_sends_each_original_in_prompt_order(tmp_path, monkeypatch, transport):
    received = []
    def post(url, **kwargs):
        received.append((url, kwargs))
        class Response:
            def raise_for_status(self): pass
            def json(self): return {"id": "mock-request", "data": [{"b64_json": base64.b64encode(b"output").decode()}]}
        return Response()
    monkeypatch.setattr("backend.services.renderer_backends.requests.post", post)
    submission = asyncio.run(OpenAIImagesBackend(_preset(transport)).submit(spec=_spec(tmp_path), seed=42))
    url, kwargs = received[0]
    assert url.endswith("/images/edits")
    assert [item["order"] for item in submission.applied_spec["reference_inputs"]["items"]] == [1, 2, 3]
    if transport == "multipart":
        assert [file[1][1] for file in kwargs["files"]] == [f"original image {index}".encode() for index in range(3)]
        assert kwargs["data"]["seed"] == "42"
        assert "Content-Type" not in kwargs["headers"]
        prompt = kwargs["data"]["prompt"]
    else:
        assert [base64.b64decode(value.split(",")[1]) for value in kwargs["json"]["images"]] == [f"original image {index}".encode() for index in range(3)]
        prompt = kwargs["json"]["prompt"]
    assert "<image3>: Room" in prompt


@pytest.mark.parametrize("failure", ["missing_file", "locator", "canvas"])
def test_strict_failure_makes_zero_external_requests(tmp_path, monkeypatch, failure):
    calls = []
    monkeypatch.setattr("backend.services.renderer_backends.requests.post", lambda *args, **kwargs: calls.append(args))
    preset, spec = _preset(capacity=3), _spec(tmp_path)
    if failure == "missing_file":
        spec["reference_plan"]["items"][0]["object_key"] = "images/test/missing.png"
    elif failure == "locator":
        spec["reference_plan"]["items"][0].update(object_key=None, object_id=None, object_url=None, renderer_locator="legacy.png")
    elif failure == "canvas":
        config = deepcopy(preset.capabilities)
        config["reference_images"]["requires_canvas"] = True
        preset.capabilities = config
    with pytest.raises(AppError):
        asyncio.run(OpenAIImagesBackend(preset).submit(spec=spec, seed=42))
    assert not calls


def test_strict_capacity_rejects_excess_reference_items(tmp_path):
    with pytest.raises(AppError) as caught:
        prepare_renderer_spec(_spec(tmp_path), _preset(capacity=1), strict_capacity=True)
    assert caught.value.code == "reference.input.capacity_exceeded"


def test_comfy_order_upload_and_disconnect_empty_slots(tmp_path):
    class Client:
        def __init__(self): self.uploads, self.queued = [], []
        def upload_image(self, **kwargs):
            self.uploads.append(kwargs["content"])
            return f"uploaded-{len(self.uploads)}.png"
        def queue_prompt(self, workflow):
            self.queued.append(workflow)
            return "mock-prompt"
    client = Client()
    spec = _spec(tmp_path, count=1)
    submission = asyncio.run(ComfyUIBackend(_preset(comfy=True), client).submit(spec=spec, seed=42))
    assert client.uploads == [b"original image 0"]
    assert submission.workflow["3"]["inputs"]["image"] == "uploaded-1.png"
    assert "4" not in submission.workflow and "5" not in submission.workflow
    assert submission.workflow["10"]["inputs"] == {"image1": ["3", 0]}


def test_historical_spec_has_no_inferred_manifest(tmp_path):
    assert "reference_inputs" not in prepare_renderer_spec({"prompt": {"positive": "old"}}, _preset())


@pytest.mark.parametrize("explicit_size", [False, True])
def test_comic_dimensions_use_bound_workflow_defaults_and_survive_resume(tmp_path, explicit_size):
    """漫画页面缺宽高时使用工具默认值，参考图指定尺寸优先，续跑不读取新工具尺寸。"""
    workflows = Path(__file__).resolve().parents[2] / "workflows"
    preset = _preset(comfy=True)
    preset.workflow = json.loads((workflows / "qwen21_euler_a_beta57_api.json").read_text(encoding="utf-8"))
    preset.bindings = json.loads((workflows / "qwen21_euler_a_beta57_bindings.json").read_text(encoding="utf-8"))
    preset.capabilities = json.loads((workflows / "qwen21_reference_capabilities.json").read_text(encoding="utf-8"))
    spec = _spec(tmp_path, count=0)
    if explicit_size:
        spec["render"] = {"width": 512, "height": 768}
    prepared = prepare_renderer_spec(spec, preset)
    expected = {"width": 512, "height": 768} if explicit_size else {"width": 1024, "height": 1536}
    assert prepared["render"] == expected
    assert prepared["prompt"] == spec["prompt"]
    validate_renderer_spec(prepared, preset)
    workflow = deepcopy(preset.workflow)
    workflow["8"]["inputs"].update(width=256, height=256)
    preset.workflow = workflow
    resumed = prepare_renderer_spec(prepared, preset)
    assert resumed == prepared
    validate_renderer_spec(resumed, preset)
    if not explicit_size:
        assert "render" not in spec


@pytest.mark.parametrize("invalid", [None, "1024", True, ["9", 0], 0])
def test_invalid_bound_dimension_is_rejected_before_submission(tmp_path, invalid):
    preset = _preset(comfy=True)
    workflow = deepcopy(preset.workflow)
    workflow["2"]["inputs"]["width"] = invalid
    preset.workflow = workflow
    bindings = deepcopy(preset.bindings)
    bindings["bindings"].append({"source": "render.width", "node_id": "2", "input_name": "width"})
    preset.bindings = bindings
    with pytest.raises(AppError) as exc:
        prepare_renderer_spec(_spec(tmp_path), preset)
    assert exc.value.code == "reference.input.configuration_invalid"


@pytest.mark.parametrize("expression", ["tag", "natural_language", "hybrid"])
def test_reference_identity_instructions_preserve_original_positive_prompt(tmp_path, expression):
    """传图只追加参考图编号与身份绑定指令，完整保留原有正向 Prompt，不再按模板重构正文。"""
    spec = _spec(tmp_path)
    original_positive = "Alice opens the door in her CONFIRMED_RED_COAT while Bob reads the map."
    spec["prompt"]["positive"] = original_positive
    spec.update(prompt_type=expression, subjects=[
        {"character_key": "alice", "name": "Alice", "identity": {"appearance": "UNIQUE_IDENTITY_DESCRIPTION"},
         "shot": {"reference_view": "front"}},
        {"character_key": "bob", "name": "Bob", "identity": {"appearance": "BOB_TEXT_ONLY_IDENTITY"},
         "shot": {"reference_view": "front"}},
    ])
    prepared = prepare_renderer_spec(spec, _preset(capacity=2))
    prompt = prepared["prompt"]["positive"]
    assert prompt.endswith("\n" + original_positive)
    assert "Keep Alice's identity consistent with <image1>, following the prompt for pose, gaze, and lighting." in prompt
    assert "Use prop references" not in prompt
    assert "<image1>" in prompt and "<image2>" in prompt and "<image3>" not in prompt
    assert "<image1>: Alice" in prompt and "<image2>: Room" in prompt
    assert "UNIQUE_IDENTITY_DESCRIPTION" in prepared["subjects"][0]["identity"]["appearance"]
    assert prepared["reference_inputs"]["prompt_protocol"] == {
        "name": "reference_prompt",
        "version": 5,
        "label_format": "image_N",
    }
    assert "reference_instruction" not in spec["subjects"][0]["identity"]


@pytest.mark.parametrize("expression", ["tag", "natural_language", "hybrid"])
def test_back_reference_uses_rear_view_identity_instruction_and_preserves_positive_prompt(tmp_path, expression):
    """背面传图使用背面身份指令（不要求正面五官），同时保留原有正向 Prompt。"""
    spec = _spec(tmp_path, count=1)
    original_positive = "Alice walks away in a rain soaked confirmed navy coat, short black bob."
    spec["prompt"]["positive"] = original_positive
    spec.update(prompt_type=expression, subjects=[
        {"character_key": "alice", "name": "Alice", "identity": {"appearance": "amber eyes and a cheek scar"},
         "hairstyle": "short black bob", "outfit": {"garment_components": ["confirmed navy coat"]},
         "shot": {"reference_view": "back"}},
    ])
    prepared = prepare_renderer_spec(spec, _preset())
    prompt = prepared["prompt"]["positive"]
    assert "amber eyes" not in prompt and "cheek scar" not in prompt
    assert "exact facial identity" not in prompt
    assert "requested rear view" in prompt
    assert "face entirely out of frame" not in prompt
    assert "silhouette, hairstyle, and rear appearance" in prompt
    assert prompt.endswith("\n" + original_positive)
    assert prepared["subjects"][0]["identity"]["appearance"] == "amber eyes and a cheek scar"


def test_single_reference_no_tags_and_no_reference_prompt_unchanged(tmp_path):
    spec = _spec(tmp_path, count=1)
    prepared = prepare_renderer_spec(spec, _preset())
    assert prepared["reference_inputs"]["items"][0]["label"] == "the image"
    assert "<image" not in prepared["prompt"]["positive"]
    empty = _spec(tmp_path, count=0)
    assert prepare_renderer_spec(empty, _preset())["prompt"] == empty["prompt"]


def test_canvas_is_explicit_and_frozen_old_labels_are_preserved(tmp_path):
    spec = _spec(tmp_path, count=2)
    spec["reference_canvas"] = spec["reference_plan"]["items"].pop(0)
    preset = _preset()
    config = deepcopy(preset.capabilities)
    config["reference_images"]["requires_canvas"] = True
    preset.capabilities = config
    prepared = prepare_renderer_spec(spec, preset)
    assert "<image1> is the editing canvas" in prepared["prompt"]["positive"]
    assert "Construct a new coherent composition" not in prepared["prompt"]["positive"]
    prepared["reference_inputs"]["items"][0]["label"] = "Picture 1"
    prepared["prompt"]["positive"] = "Frozen old Picture 1 instruction"
    assert prepare_renderer_spec(prepared, preset) == prepared


def test_chinese_reference_prompt_is_concise_and_conditional(tmp_path):
    """中文参考前缀按实际传入类别条件拼接，不含内部标识噪音和无关物品条款。"""
    spec = _spec(tmp_path, count=3)
    spec["prompt_language"] = "zh"
    spec["prompt"]["positive"] = "中景，苏晚站在客厅窗边看向桌面。"
    spec["subjects"] = [
        {"character_key": "alice", "name": "苏晚", "shot": {"reference_view": "three_quarter"}}
    ]
    spec["reference_plan"]["items"][0]["owner"]["name"] = "苏晚"
    spec["reference_plan"]["items"][0]["role"] = "identity_face"
    spec["reference_plan"]["items"][2]["owner"]["name"] = "客厅"
    prepared = prepare_renderer_spec(spec, _preset(capacity=2))
    prompt = prepared["prompt"]["positive"]
    assert "<image1>：苏晚（人物脸部参考）" in prompt
    assert "<image2>：客厅（场景环境参考）" in prompt
    assert "归属标识" not in prompt
    assert "同名参考图属于同一主体" not in prompt
    assert "物品参考图" not in prompt
    assert "苏晚的五官与外貌身份严格以<image1>为准" in prompt
    assert "忽略参考图原有衣着与棚拍背景" in prompt
    assert prompt.endswith("\n中景，苏晚站在客厅窗边看向桌面。")


@pytest.mark.parametrize(
    "label_format,expected_single,expected_multi",
    [
        ("picture_N", "<Picture 1>", ["<Picture 1>", "<Picture 2>"]),
        ("bracket_N", "[1]", ["[1]", "[2]"]),
        ("image_N", "该参考图", ["<image1>", "<image2>"]),
    ],
)
def test_label_format_and_face_body_split_instructions(
    tmp_path, label_format, expected_single, expected_multi
):
    """按工具声明的 label_format 投影编号，且同角色同时有脸部与全身参考图时拆分职责。"""
    preset = _preset(capacity=4)
    preset.capabilities = deepcopy(preset.capabilities)
    preset.capabilities["reference_images"]["label_format"] = label_format

    # 单张图测试
    single_spec = _spec(tmp_path, count=1)
    single_spec["prompt_language"] = "zh"
    single_spec["prompt"]["positive"] = "近景，苏晚微微侧头看向窗外。"
    single_spec["subjects"] = [{"character_key": "alice", "name": "苏晚", "shot": {"reference_view": "front"}}]
    single_spec["reference_plan"]["items"][0]["owner"]["name"] = "苏晚"
    single_spec["reference_plan"]["items"][0]["role"] = "identity_face"
    prepared_single = prepare_renderer_spec(single_spec, preset)
    assert prepared_single["reference_inputs"]["items"][0]["label"] == expected_single
    assert expected_single in prepared_single["prompt"]["positive"]
    assert prepared_single["reference_inputs"]["prompt_protocol"]["label_format"] == label_format

    # 同角色脸部 + 全身参考图拆分职责测试
    multi_spec = _spec(tmp_path, count=2)
    multi_spec["prompt_language"] = "zh"
    multi_spec["prompt"]["positive"] = "中景，苏晚站在雨夜画廊中。"
    multi_spec["subjects"] = [{"character_key": "alice", "name": "苏晚", "shot": {"reference_view": "front"}}]
    multi_spec["reference_plan"]["items"][0]["owner"]["name"] = "苏晚"
    multi_spec["reference_plan"]["items"][0]["role"] = "identity_full_body"
    multi_spec["reference_plan"]["items"][1]["owner"]["name"] = "苏晚"
    multi_spec["reference_plan"]["items"][1]["role"] = "identity_face"
    prepared_multi = prepare_renderer_spec(multi_spec, preset)
    labels = [item["label"] for item in prepared_multi["reference_inputs"]["items"]]
    assert labels == expected_multi
    positive = prepared_multi["prompt"]["positive"]
    assert f"五官、年龄感与发际线严格以{expected_multi[1]}为准" in positive
    assert f"体型比例与穿着结构参考{expected_multi[0]}" in positive
