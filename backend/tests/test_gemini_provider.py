"""离线校验 Gemini 原生 generateContent 生图 Provider 的请求构造、参考图内联与响应解析。"""

import asyncio
import base64
from types import SimpleNamespace

import pytest

from backend.i18n.errors import AppError
from backend.models.comic import ImageGenerationToolPreset
from backend.models.enums import ImageGenerationProvider, ImagePromptType
from backend.services.reference_inputs import prepare_renderer_spec, validate_renderer_spec
from backend.services.reference_render_size import supports_reference_size
from backend.services.renderer_backends import (
    GeminiGenerateContentBackend,
    _gemini_aspect_ratio,
    backend_for_preset,
)
from backend.storage import get_object_store


def _gemini_preset(max_images: int = 4, extra_body: dict | None = None) -> ImageGenerationToolPreset:
    return ImageGenerationToolPreset(
        name="Gemini Nano Banana 3",
        provider=ImageGenerationProvider.GEMINI_GENERATE_CONTENT,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        api_base_url="https://generativelanguage.googleapis.com/v1beta",
        endpoint_path="/models/{model}:generateContent",
        api_key="test-key-placeholder",
        model="gemini-3-pro-image-preview",
        size="1024x1536",
        extra_body=extra_body,
        capabilities={
            "features": ["txt2img", "reference_image"],
            "reference_images": {
                "max_images": max_images,
                "transport": "none",
                "label_format": "image_N",
            },
        },
        bindings={"schema_version": 1, "bindings": []},
    )


def test_gemini_aspect_ratio_mapping():
    assert _gemini_aspect_ratio("1024x1024") == "1:1"
    assert _gemini_aspect_ratio("1024x1536") == "2:3"
    assert _gemini_aspect_ratio("1536x1024") == "3:2"
    assert _gemini_aspect_ratio("768x1024") == "3:4"
    assert _gemini_aspect_ratio("1920x1080") == "16:9"
    assert _gemini_aspect_ratio("invalid") is None


def test_gemini_backend_dispatches_and_supports_reference_size():
    preset = _gemini_preset()
    assert isinstance(
        backend_for_preset(preset, default_comfy_client=SimpleNamespace()),
        GeminiGenerateContentBackend,
    )
    assert supports_reference_size(preset) is True


def test_gemini_submit_and_wait_with_inline_references_and_thought_skip(monkeypatch):
    store = get_object_store()
    ref_key = "images/test/gemini-ref.png"
    ref_bytes = b"reference-image-bytes"
    store.put(ref_key, ref_bytes, content_type="image/png")

    captured: dict = {}

    class _FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "responseId": "resp-123",
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "Planning composition..."},
                                {
                                    "thought": True,
                                    "inlineData": {
                                        "mimeType": "image/png",
                                        "data": base64.b64encode(b"thought-img").decode("ascii"),
                                    },
                                },
                                {
                                    "inlineData": {
                                        "mimeType": "image/jpeg",
                                        "data": base64.b64encode(b"final-img").decode("ascii"),
                                    }
                                },
                            ]
                        }
                    }
                ],
            }

    def _fake_post(url, json=None, headers=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        captured["headers"] = headers
        captured["timeout"] = timeout
        return _FakeResponse()

    monkeypatch.setattr("backend.services.renderer_backends.requests.post", _fake_post)

    preset = _gemini_preset(
        extra_body={"generationConfig": {"imageConfig": {"imageSize": "2K"}}}
    )
    spec = {
        "prompt": {"positive": "A comic panel in the rain.", "negative": ""},
        "render": {"width": 1024, "height": 1536},
        "required_capabilities": ["txt2img", "reference_image"],
        "reference_plan": {
            "items": [
                {
                    "asset_id": 1,
                    "object_id": 1,
                    "object_key": ref_key,
                    "mime_type": "image/png",
                    "owner": {"category": "character", "key": "alice", "name": "Alice"},
                    "is_primary": True,
                    "priority": 0,
                }
            ]
        },
    }

    backend = GeminiGenerateContentBackend(preset, store=store)
    submission = asyncio.run(backend.submit(spec=spec, seed=42))
    artifacts = asyncio.run(
        backend.wait(submission, poll_interval_seconds=0.01, timeout_seconds=1.0)
    )

    assert captured["url"] == (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-3-pro-image-preview:generateContent"
    )
    assert captured["headers"]["x-goog-api-key"] == "test-key-placeholder"
    assert "Authorization" not in captured["headers"]
    parts = captured["json"]["contents"][0]["parts"]
    assert parts[0]["inlineData"]["mimeType"] == "image/png"
    assert base64.b64decode(parts[0]["inlineData"]["data"]) == ref_bytes
    assert "the image: Alice" in parts[1]["text"]
    assert captured["json"]["generationConfig"]["responseModalities"] == ["TEXT", "IMAGE"]
    assert captured["json"]["generationConfig"]["imageConfig"] == {
        "aspectRatio": "2:3",
        "imageSize": "2K",
    }
    assert submission.applied_spec["reference_inputs"]["transport"] == "gemini_inline"
    assert len(artifacts) == 1
    assert artifacts[0].content == b"final-img"
    assert artifacts[0].filename == "resp-123_1.jpg"


def test_gemini_rejects_extra_body_contents_override():
    preset = _gemini_preset(extra_body={"contents": []})
    spec = {
        "prompt": {"positive": "Test", "negative": ""},
        "required_capabilities": ["txt2img"],
    }
    prepared = prepare_renderer_spec(spec, preset)
    with pytest.raises(AppError, match="reference.input.configuration_invalid"):
        validate_renderer_spec(prepared, preset)


def test_gemini_complete_run_artifacts_allows_aspect_ratio_resolution():
    from io import BytesIO
    from PIL import Image
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from backend.db.base import Base
    from backend.models.comic import ComicProject, ProjectCharacter, ReferenceGenerationRun, ReferenceGenerationTask
    from backend.models.enums import GenerationRunStatus, GenerationTaskStatus, VisualAssetRole, VisualEntityType
    from backend.repositories.reference_generation_repository import ReferenceGenerationRepository
    from backend.services.references.generation_service import ReferenceGenerationService
    from backend.services.renderer_backends import RenderedArtifact
    from backend.storage.memory import InMemoryObjectStore

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    store = InMemoryObjectStore()
    buf = BytesIO()
    Image.new("RGB", (832, 1248), (120, 140, 160)).save(buf, format="PNG")
    image_bytes = buf.getvalue()

    with Session(engine) as session:
        project = ComicProject(title="P")
        session.add(project)
        session.flush()
        character = ProjectCharacter(project_id=project.id, character_key="alice", name="Alice")
        session.add(character)
        session.flush()
        preset = _gemini_preset()
        session.add(preset)
        session.flush()
        task = ReferenceGenerationTask(
            project_id=project.id,
            entity_type=VisualEntityType.CHARACTER,
            character_id=character.id,
            selected_roles=[VisualAssetRole.IDENTITY_FULL_BODY.value],
            source_asset_ids=[],
            subject_snapshot={"name": "Alice"},
            tool_preset_id=preset.id,
            status=GenerationTaskStatus.RUNNING,
            candidate_count=1,
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
            prompt_snapshot={VisualAssetRole.IDENTITY_FULL_BODY.value: "Alice"},
            progress={"total": 1, "completed": 0, "failed": 0},
        )
        session.add(task)
        session.flush()
        run = ReferenceGenerationRun(
            task_id=task.id,
            candidate_index=1,
            role=VisualAssetRole.IDENTITY_FULL_BODY,
            seed=7,
            provider=ImageGenerationProvider.GEMINI_GENERATE_CONTENT,
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
            positive_prompt="Alice",
            negative_prompt="",
            status=GenerationRunStatus.RUNNING,
            applied_spec={"render": {"width": 512, "height": 768}},
        )
        session.add(run)
        session.commit()

        service = ReferenceGenerationService(
            ReferenceGenerationRepository(session),
            store=store,
        )
        service.complete_run_artifacts(
            run.id,
            {"render": {"width": 512, "height": 768}},
            [RenderedArtifact(content=image_bytes, filename="gemini.png")],
        )
        updated = service.repository.get_run(run.id)
        assert updated is not None
        assert updated.status == GenerationRunStatus.SUCCEEDED
        assert len(updated.images) == 1
        assert (updated.images[0].width, updated.images[0].height) == (832, 1248)
