import asyncio
from datetime import timedelta
from io import BytesIO
import json
from pathlib import Path

from PIL import Image
import pytest
from sqlalchemy import func, select
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import backend.services.references.generation_service as service_module
from backend.api.references import reference_task_response as task_response
from backend.i18n.errors import AppError
from backend.models.comic import (
    Base,
    ComicImage,
    ComicPage,
    ComicProject,
    ImageGenerationToolPreset,
    ImageSpec,
    ProjectCharacter,
    ReferenceImage,
    VisualAsset,
)
from backend.models.enums import (
    ApprovalStatus,
    EntityLifecycleStatus,
    GenerationRunStatus,
    GenerationTaskStatus,
    ImageGenerationProvider,
    ImagePromptType,
    VisualAssetRole,
    VisualAssetSource,
    VisualEntityType,
)
from backend.models.time import utc_now
from backend.repositories.reference_generation_repository import (
    ReferenceGenerationRepository,
)
from backend.services.references.generation_service import ReferenceGenerationService
from backend.services.renderer_backends import RenderedArtifact, RendererSubmission
from backend.storage import get_object_store
from backend.storage.ingest import ImageIngestService


def _png_bytes(color: tuple[int, int, int] = (56, 120, 210), size=(32, 40)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


class FakeRenderer:
    """只在内存中返回图片，用调用序号精确模拟单次失败或暂停。"""

    def __init__(
        self,
        *,
        fail_wait_calls: set[int] | None = None,
        on_wait=None,
        artifact_count: int = 1,
    ):
        self.fail_wait_calls = fail_wait_calls or set()
        self.on_wait = on_wait
        self.artifact_count = artifact_count
        self.submissions: list[tuple[dict, int]] = []
        self.wait_calls = 0

    async def submit(self, *, spec, seed):
        self.submissions.append((spec, seed))
        index = len(self.submissions)
        return RendererSubmission(
            external_id=f"fake-request-{index}",
            applied_spec=spec,
            workflow={"fake": index},
            workflow_hash=f"hash-{index}",
            degradations=[
                {
                    "code": "workflow.seed_not_applied",
                    "message": "Fake renderer intentionally omits seed binding.",
                }
            ],
            seed_applied=False,
        )

    async def wait(self, submission, *, poll_interval_seconds, timeout_seconds):
        del poll_interval_seconds, timeout_seconds
        self.wait_calls += 1
        if self.on_wait is not None:
            self.on_wait(self.wait_calls)
        if self.wait_calls in self.fail_wait_calls:
            raise RuntimeError("intentional fake renderer failure")
        return [
            RenderedArtifact(
                content=_png_bytes((self.wait_calls * 20 % 255, 80, 160),
                    size=(submission.applied_spec.get("render", {}).get("width", 32),
                          submission.applied_spec.get("render", {}).get("height", 40))),
                filename=f"{submission.external_id}-{artifact_index}.png",
            )
            for artifact_index in range(1, self.artifact_count + 1)
        ]


@pytest.fixture()
def reference_fixture(tmp_path: Path, monkeypatch):
    from backend.tests.reference_visual_fakes import FakeReferencePromptAgent
    import backend.agents.reference_prompt_agent as prompt_module
    agent_calls = []
    monkeypatch.setattr(prompt_module, "ReferencePromptAgent", lambda **_kw: FakeReferencePromptAgent(agent_calls))
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    with Session() as session:
        project = ComicProject(title="Character References")
        character = ProjectCharacter(
            project=project,
            character_key="hero",
            name="Lin",
            role="detective",
            background="from a coastal city",
            appearance="young woman with amber eyes and a small cheek scar",
            default_hairstyle="short black bob",
            default_clothing="navy trench coat",
            default_accessories="silver compass pendant",
            default_color_palette="navy, amber, silver",
        )
        unused_character = ProjectCharacter(
            project=project,
            character_key="mentor",
            name="Qiao",
            appearance="older archivist",
        )
        session.add_all([project, character, unused_character])
        session.flush()
        tool = ImageGenerationToolPreset(
            name="Fake Hybrid Renderer",
            provider=ImageGenerationProvider.COMFYUI,
            prompt_type=ImagePromptType.HYBRID,
            is_default=True,
            capabilities={"features": ["txt2img"], "limits": {}},
            bindings={"schema_version": 1, "bindings": [{"source": "prompt.positive", "node_id": "1", "input_name": "text"}]},
            workflow={"1": {"inputs": {"text": "placeholder"}}},
        )
        no_txt2img_tool = ImageGenerationToolPreset(
            name="Img2Img Only",
            provider=ImageGenerationProvider.COMFYUI,
            prompt_type=ImagePromptType.TAG,
            capabilities={"features": ["img2img"], "limits": {}},
            bindings={"schema_version": 1, "bindings": []},
            workflow={},
        )
        openai_tool = ImageGenerationToolPreset(
            name="Fake OpenAI Images",
            provider=ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
            capabilities={"features": ["txt2img"], "limits": {}},
            bindings={"schema_version": 1, "bindings": []},
            api_base_url="https://images.invalid/v1",
            api_key="test-secret-that-must-not-leak",
            model="fake-image-model",
        )
        session.add_all([tool, no_txt2img_tool, openai_tool])
        session.commit()
        service = ReferenceGenerationService(
            ReferenceGenerationRepository(session),
        )
        yield {
            "session": session,
            "agent_calls": agent_calls,
            "project": project,
            "character": character,
            "unused_character": unused_character,
            "tool": tool,
            "no_txt2img_tool": no_txt2img_tool,
            "openai_tool": openai_tool,
            "service": service,
            "tmp_path": tmp_path,
        }


def _prompts(prefix: str = "edited") -> dict[str, str]:
    return {
        role.value: f"  {prefix} positive {role.value}\nkeep whitespace  "
        for role in (
            VisualAssetRole.IDENTITY_FACE,
            VisualAssetRole.IDENTITY_FULL_BODY,
        )
    }


def _create_task(fixture, *, candidate_count: int = 2, prompts=None, negative_prompt: str | None = None):
    return fixture["service"].create_task(
        character_id=fixture["character"].id,
        tool_preset_id=fixture["tool"].id,
        candidate_count=candidate_count,
        prompts=prompts or _prompts(),
        negative_prompt=negative_prompt,
    )


def test_preview_uses_prompt_cache(reference_fixture):
    f = reference_fixture
    tool, prompts = asyncio.run(
        f["service"].preview_prompts(
            character_id=f["character"].id,
            tool_preset_id=f["tool"].id,
        )
    )
    assert len(f["agent_calls"]) == 1
    assert "amber eyes" in prompts["identity_face"]
    assert "navy trench coat" not in prompts["identity_face"]
    assert "navy trench coat" in prompts["identity_full_body"]
    # 二次预览命中缓存，不再调用模型。
    _, cached_prompts = asyncio.run(
        f["service"].preview_prompts(
            character_id=f["character"].id,
            tool_preset_id=f["tool"].id,
        )
    )
    assert cached_prompts == prompts
    assert len(f["agent_calls"]) == 1


def test_project_character_list_includes_active_characters_and_excludes_archived(
    reference_fixture,
) -> None:
    archived = ProjectCharacter(
        project=reference_fixture["project"],
        character_key="retired",
        name="Old NPC",
        appearance="faded coat",
        status=EntityLifecycleStatus.ARCHIVED,
    )
    reference_fixture["session"].add(archived)
    reference_fixture["session"].commit()

    project_characters = reference_fixture["service"].list_project_characters(
        reference_fixture["project"].id
    )
    assert [character.character_key for character in project_characters] == [
        "hero",
        "mentor",
    ]


def test_default_two_sets_create_four_runs_with_exact_prompts_and_shared_seeds(
    reference_fixture,
) -> None:
    prompts = _prompts("verbatim")
    task = _create_task(reference_fixture, prompts=prompts, negative_prompt="custom neg")

    assert task.candidate_count == 2
    assert len(task.runs) == 4
    seeds_by_candidate = {
        index: {run.seed for run in task.runs if run.candidate_index == index}
        for index in (1, 2)
    }
    assert all(len(seeds) == 1 for seeds in seeds_by_candidate.values())
    assert seeds_by_candidate[1] != seeds_by_candidate[2]
    snapshot = task.prompt_snapshot
    expected_prompts = {role: text.strip() for role, text in prompts.items()}
    assert snapshot == expected_prompts
    for run in task.runs:
        assert run.positive_prompt == expected_prompts[run.role.value]
        assert run.negative_prompt == "custom neg"


def test_fake_renderer_runs_preview_without_creating_comic_records(
    reference_fixture, monkeypatch
) -> None:
    task = _create_task(reference_fixture)
    renderer = FakeRenderer()
    monkeypatch.setattr(
        service_module, "backend_for_preset", lambda *args, **kwargs: renderer
    )

    result = asyncio.run(reference_fixture["service"].run_task(task.id))

    assert result.status == GenerationTaskStatus.SUCCEEDED
    assert len(renderer.submissions) == 4
    assert all(run.status == GenerationRunStatus.SUCCEEDED for run in result.runs)
    assert all(run.seed_applied is False for run in result.runs)
    assert all(any("seed_not_applied" in str(item) for item in (run.degradations or [])) for run in result.runs)
    assert all(len(run.images) == 1 for run in result.runs)

    session = reference_fixture["session"]
    assert session.scalar(select(func.count()).select_from(ComicPage)) == 0
    assert session.scalar(select(func.count()).select_from(ComicImage)) == 0
    assert session.scalar(select(func.count()).select_from(ImageSpec)) == 0

    # 兼容整套入口也支持选回旧候选，两个用途分别互斥，不重复转存同一原图。
    reference_fixture["service"].approve_candidate_set(task_id=task.id, candidate_index=2)
    restored = reference_fixture["service"].approve_candidate_set(task_id=task.id, candidate_index=1)
    assert restored.approved_candidate_index == 1
    assets = list(session.scalars(select(VisualAsset).where(VisualAsset.source == VisualAssetSource.GENERATED_IMAGE)))
    assert len(assets) == 4
    assert len([asset for asset in assets if asset.status == ApprovalStatus.APPROVED]) == 2


def test_failed_run_is_preserved_and_continue_only_retries_missing_run(
    reference_fixture, monkeypatch
) -> None:
    task = _create_task(reference_fixture)
    failing_renderer = FakeRenderer(fail_wait_calls={2})
    monkeypatch.setattr(
        service_module,
        "backend_for_preset",
        lambda *args, **kwargs: failing_renderer,
    )
    first_result = asyncio.run(reference_fixture["service"].run_task(task.id))

    assert first_result.status == GenerationTaskStatus.FAILED
    assert len(failing_renderer.submissions) == 4
    failed_run = next(
        run for run in first_result.runs if run.status == GenerationRunStatus.FAILED
    )
    failed_seed = failed_run.seed
    failed_prompt = failed_run.positive_prompt
    assert sum(bool(run.images) for run in first_result.runs) == 3

    reference_fixture["service"].prepare_continue(task.id)
    recovery_renderer = FakeRenderer()
    monkeypatch.setattr(
        service_module,
        "backend_for_preset",
        lambda *args, **kwargs: recovery_renderer,
    )
    final_result = asyncio.run(reference_fixture["service"].run_task(task.id))

    assert final_result.status == GenerationTaskStatus.SUCCEEDED
    assert len(recovery_renderer.submissions) == 1
    _, retried_seed = recovery_renderer.submissions[0]
    assert retried_seed == failed_seed
    retried_run = next(run for run in final_result.runs if run.id == failed_run.id)
    assert retried_run.positive_prompt == failed_prompt
    assert all(run.status == GenerationRunStatus.SUCCEEDED for run in final_result.runs)
    assert sum(len(run.images) for run in final_result.runs) == 4


def test_suspend_waits_for_current_provider_request_and_stops_next_submission(
    reference_fixture, monkeypatch
) -> None:
    task = _create_task(reference_fixture)

    def suspend_after_first_wait(wait_call: int) -> None:
        if wait_call == 1:
            reference_fixture["service"].suspend_task(task.id)

    renderer = FakeRenderer(on_wait=suspend_after_first_wait)
    monkeypatch.setattr(
        service_module, "backend_for_preset", lambda *args, **kwargs: renderer
    )
    result = asyncio.run(reference_fixture["service"].run_task(task.id))

    assert result.status == GenerationTaskStatus.SUSPENDED
    assert len(renderer.submissions) == 1
    assert sum(run.status == GenerationRunStatus.SUCCEEDED for run in result.runs) == 1
    assert sum(run.status == GenerationRunStatus.PENDING for run in result.runs) == 3


def test_stale_running_task_is_suspended(reference_fixture) -> None:
    from backend.jobs.handlers.reference_generation import ReferenceGenerationHandler
    from backend.jobs.repository import JobRepository
    from backend.models.enums import JobKind, JobLane, JobStatus, JobTargetType

    session = reference_fixture["session"]
    task = _create_task(reference_fixture, candidate_count=1)
    reference_fixture["service"].repository.update_task(
        task.id,
        status=GenerationTaskStatus.RUNNING,
    )
    job_repo = JobRepository(session)
    job = job_repo.create_job(
        kind=JobKind.REFERENCE_GENERATION,
        lane=JobLane.RENDER,
        project_id=task.project_id,
        target_type=JobTargetType.REFERENCE_GENERATION_TASK.value,
        target_id=task.id,
        params={"task_id": task.id},
    )
    claimed = job_repo.claim_next(
        JobLane.RENDER,
        owner_id="crashed-worker",
        lease_seconds=30.0,
    )
    assert claimed is not None
    claimed.lease_expires_at = utc_now() - timedelta(minutes=1)
    session.commit()

    handler = ReferenceGenerationHandler()
    reconciled = job_repo.reconcile_expired_job(
        claimed.id,
        expected_run_token=str(claimed.run_token),
        on_interrupted=handler.reconcile_interrupted,
    )
    suspended = reference_fixture["service"].get_task(task.id)

    assert reconciled is not None
    assert reconciled.status == JobStatus.SUSPENDED
    assert reconciled.active_key is None
    assert reconciled.error_code == "job.interrupted"
    assert suspended.status == GenerationTaskStatus.SUSPENDED
    assert suspended.error_code == "reference_generation.runtime_interrupted"
    assert suspended.error_message is None


def test_whole_set_approval_is_atomic_idempotent_and_returns_old_images_to_candidates(
    reference_fixture, monkeypatch
) -> None:
    session = reference_fixture["session"]
    ingested = ImageIngestService(session, get_object_store()).ingest(_png_bytes((10, 20, 30)))
    historical = VisualAsset(
        project_id=reference_fixture["project"].id,
        entity_type=VisualEntityType.CHARACTER,
        character_id=reference_fixture["character"].id,
        role=VisualAssetRole.IDENTITY_FACE,
        object_id=ingested.stored_object.id,
        mime_type=ingested.content_type,
        sha256=ingested.sha256,
        width=ingested.width,
        height=ingested.height,
        version=1,
        status=ApprovalStatus.APPROVED,
        source=VisualAssetSource.UPLOAD,
        approved_at=utc_now(),
    )
    session.add(historical)
    session.commit()
    historical_id = historical.id

    task = _create_task(reference_fixture)
    renderer = FakeRenderer(artifact_count=2)
    monkeypatch.setattr(
        service_module, "backend_for_preset", lambda *args, **kwargs: renderer
    )
    asyncio.run(reference_fixture["service"].run_task(task.id))

    approved = reference_fixture["service"].approve_candidate_set(
        task_id=task.id,
        candidate_index=1,
    )
    generated_assets = list(
        session.scalars(
            select(VisualAsset).where(
                VisualAsset.source == VisualAssetSource.GENERATED_IMAGE,
                VisualAsset.character_id == reference_fixture["character"].id,
            )
        )
    )
    assert approved.approved_candidate_index == 1
    assert len(generated_assets) == 2
    assert {asset.role for asset in generated_assets} == {
        VisualAssetRole.IDENTITY_FACE,
        VisualAssetRole.IDENTITY_FULL_BODY,
    }
    assert all(asset.status == ApprovalStatus.APPROVED for asset in generated_assets)
    assert session.get(VisualAsset, historical_id).status == ApprovalStatus.DRAFT
    assert all(
        run.review_status == ApprovalStatus.APPROVED
        for run in approved.runs
        if run.candidate_index == 1
    )
    assert all(
        run.review_status == ApprovalStatus.DRAFT
        for run in approved.runs
        if run.candidate_index == 2
    )
    assert all(
        image.promoted_asset_id is not None
        for run in approved.runs
        if run.candidate_index == 1
        for image in run.images
        if image.artifact_index == 1
    )
    assert all(
        image.promoted_asset_id is None
        for run in approved.runs
        for image in run.images
        if image.artifact_index > 1
    )

    repeated = reference_fixture["service"].approve_candidate_set(
        task_id=task.id,
        candidate_index=1,
    )
    assert repeated.approved_candidate_index == 1
    assert (
        session.scalar(
            select(func.count())
            .select_from(VisualAsset)
            .where(VisualAsset.source == VisualAssetSource.GENERATED_IMAGE)
        )
        == 2
    )
    assert (
        session.scalar(select(func.count()).select_from(ReferenceImage)) == 8
    )
    assert session.scalar(select(func.count()).select_from(ComicPage)) == 0
    assert session.scalar(select(func.count()).select_from(ComicImage)) == 0
    assert session.scalar(select(func.count()).select_from(ImageSpec)) == 0


def test_rejects_unapproved_cross_project_style_and_non_txt2img_tool(
    reference_fixture,
) -> None:
    service = reference_fixture["service"]
    with pytest.raises(AppError) as tool_error:
        asyncio.run(
            service.preview_prompts(
                character_id=reference_fixture["character"].id,
                tool_preset_id=reference_fixture["no_txt2img_tool"].id,
            )
        )
    assert tool_error.value.code == "reference_generation.txt2img_required"


def test_openai_compatible_tool_uses_renderer_abstraction_without_network(
    reference_fixture, monkeypatch
) -> None:
    service = reference_fixture["service"]
    openai_tool = reference_fixture["openai_tool"]
    _, preview = asyncio.run(
        service.preview_prompts(
            character_id=reference_fixture["character"].id,
            tool_preset_id=openai_tool.id,
        )
    )
    task = service.create_task(
        character_id=reference_fixture["character"].id,
        tool_preset_id=openai_tool.id,
        candidate_count=1,
        prompts=preview,
    )
    renderer = FakeRenderer()
    monkeypatch.setattr(
        service_module, "backend_for_preset", lambda *args, **kwargs: renderer
    )

    result = asyncio.run(service.run_task(task.id))
    payload = task_response(result).model_dump(mode="json")

    assert result.status == GenerationTaskStatus.SUCCEEDED
    assert len(renderer.submissions) == 2
    assert all(
        run.provider == ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE
        for run in result.runs
    )
    assert "test-secret-that-must-not-leak" not in json.dumps(payload)
    assert "error_message" not in payload
    assert all(
        "error_message" not in run
        for candidate in payload["candidates"]
        for run in candidate["roles"].values()
    )


def test_reference_image_persists_stored_object_and_rejects_missing_blob(
    reference_fixture,
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.api.objects import router as objects_router
    from backend.db.session import get_session

    session = reference_fixture["session"]
    service = reference_fixture["service"]
    task = _create_task(reference_fixture, candidate_count=1)
    content = _png_bytes((90, 140, 200))
    ingested = ImageIngestService(session, service.store).ingest(content)
    image = service.repository.add_image(
        run_id=task.runs[0].id,
        artifact_index=1,
        object_id=ingested.stored_object.id,
        mime_type=ingested.content_type,
        sha256=ingested.sha256,
        width=ingested.width,
        height=ingested.height,
    )

    app = FastAPI()
    app.include_router(objects_router)
    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as client:
        ok = client.get(f"/api/objects/{image.object_id}/content")
        assert ok.status_code == 200
        assert ok.content == content
        assert ok.headers["x-content-type-options"] == "nosniff"
        service.store.delete(ingested.stored_object.key)
        missing = client.get(f"/api/objects/{image.object_id}/content")
        assert missing.status_code == 404
        assert missing.json()["detail"]["code"] == "storage.object_not_found"


def test_reference_generation_handler_builds_backend_with_default_comfy_client(
    reference_fixture, monkeypatch
) -> None:
    """回归：ReferenceGenerationHandler.run 必须向 backend_for_preset 传入 default_comfy_client。"""
    import asyncio
    import base64
    from types import SimpleNamespace

    from backend.jobs.handlers.reference_generation import ReferenceGenerationHandler
    from backend.models.enums import JobStatus
    from backend.services.renderer_backends import GeminiGenerateContentBackend

    session = reference_fixture["session"]
    service = reference_fixture["service"]
    tool = reference_fixture["tool"]
    tool.provider = ImageGenerationProvider.GEMINI_GENERATE_CONTENT
    tool.model = "gemini-2.5-flash-image"
    tool.api_base_url = "https://generativelanguage.googleapis.com/v1beta"
    tool.endpoint_path = "/models/{model}:generateContent"
    session.commit()

    task = _create_task(reference_fixture, candidate_count=1)
    png_b64 = base64.b64encode(_png_bytes((20, 80, 140))).decode("ascii")

    def _fake_request(self, *, spec, seed):
        return {
            "responseId": f"gemini-{seed}",
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"inlineData": {"mimeType": "image/png", "data": png_b64}}
                        ]
                    }
                }
            ],
        }

    monkeypatch.setattr(GeminiGenerateContentBackend, "_request", _fake_request)

    async def _db(fn):
        return fn(session)

    async def _progress(_payload):
        return None

    ctx = SimpleNamespace(
        params={"task_id": task.id},
        target_id=task.id,
        store=service.store,
        is_cancelled=False,
        db=_db,
        db_if_lease_active=_db,
        progress=_progress,
    )
    handler = ReferenceGenerationHandler(
        service_factory=lambda s, store=None: service,
        poll_interval_seconds=0.01,
    )
    outcome = asyncio.run(handler.run(ctx))

    assert outcome.status == JobStatus.SUCCEEDED
    assert outcome.error_code is None
    updated = service.get_task(task.id)
    assert updated.progress["completed"] == len(task.runs)
    assert updated.progress["failed"] == 0
