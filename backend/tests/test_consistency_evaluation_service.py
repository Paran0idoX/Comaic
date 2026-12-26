from io import BytesIO
from pathlib import Path

from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.evaluation.runtime import METRIC_VERSION, RuntimeReadiness
from backend.i18n.errors import AppError
from backend.storage import get_object_store
from backend.storage.ingest import ImageIngestService
from backend.models.comic import (
    Base,
    ComicImage,
    ComicPage,
    ComicProject,
    ComicScript,
    ConversationSession,
    GenerationRun,
    GenerationTask,
    ImageGenerationToolPreset,
    OutlineVersion,
    ProjectCharacter,
    ScriptSection,
    ScriptSectionCharacter,
    VisualAsset,
)
from backend.models.enums import (
    ApprovalStatus,
    CharacterVisualType,
    ComicPageStatus,
    ConsistencyEvaluationStatus,
    ConsistencyTrackStatus,
    GenerationRunStatus,
    GenerationTaskKind,
    GenerationTaskStatus,
    ImageGenerationProvider,
    ImagePromptType,
    OutlineVersionStatus,
    PageScriptReviewStatus,
    ScriptPlanStatus,
    ScriptSectionWritingStatus,
    SeedStrategy,
    SessionPurpose,
    VisualAssetRole,
    VisualAssetSource,
    VisualEntityType,
)
from backend.repositories.consistency_evaluation_repository import (
    ConsistencyEvaluationRepository,
)
from backend.services.consistency_evaluation_service import ConsistencyEvaluationService


def _image_bytes(color: tuple[int, int, int]) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (32, 32), color).save(buffer, format="PNG")
    return buffer.getvalue()


def _ready_runtime() -> RuntimeReadiness:
    return RuntimeReadiness(
        ready=True,
        python_executable="python",
        source_root="third_party/vistorybench",
        pretrain_root="data/models/vistorybench",
        missing_modules=[],
        missing_source_files=[],
        missing_weights=[],
        torch_version="test",
        cuda_available=True,
        cuda_device="test-gpu",
    )


class FakeComfyClient:
    def __init__(self) -> None:
        self.freed = False

    def get_queue(self):
        return {"queue_running": [], "queue_pending": []}

    @staticmethod
    def queue_is_idle(payload):
        return not payload["queue_running"] and not payload["queue_pending"]

    def free_memory(self, *, unload_models=True):
        assert unload_models is True
        self.freed = True
        return {}


class PassingRunner:
    def run(self, *, manifest, work_dir):
        del work_dir
        return {
            "metric_version": METRIC_VERSION,
            "tracks": [
                {
                    "candidate_index": track["candidate_index"],
                    "metrics": {
                        "cids_cross": 0.70,
                        "cids_self": 0.75,
                        "csd_cross": 0.65,
                        "csd_self": 0.72,
                        "occm": 95.0,
                        "copy_paste": 0.10,
                    },
                    "applicability": {
                        "cids_cross": True,
                        "cids_self": True,
                        "csd_cross": True,
                        "csd_self": True,
                        "occm": True,
                        "copy_paste": True,
                    },
                    "details": {},
                }
                for track in manifest["tracks"]
            ],
        }


class BelowBenchmarkRunner(PassingRunner):
    def run(self, **kwargs):
        result = super().run(**kwargs)
        for track in result["tracks"]:
            track["metrics"]["cids_cross"] = 0.01
        return result


class FailingRunner:
    def run(self, *, manifest, work_dir):
        del manifest, work_dir
        raise RuntimeError("intentional worker failure")


@pytest.fixture()
def evaluation_fixture(tmp_path: Path):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    with Session() as session:
        project = ComicProject(title="Consistency")
        outline_session = ConversationSession(
            project=project,
            thread_id="consistency-test",
            purpose=SessionPurpose.OUTLINE,
        )
        outline = OutlineVersion(
            project=project,
            session=outline_session,
            version_no=1,
            content="test",
            status=OutlineVersionStatus.ACTIVE,
        )
        character = ProjectCharacter(
            project=project,
            character_key="hero",
            name="Hero",
            appearance="red-haired comic hero",
            visual_type=CharacterVisualType.STYLIZED_HUMAN,
        )
        script = ComicScript(
            project=project,
            outline_version=outline,
            title="Episode 1",
            plan_status=ScriptPlanStatus.CONFIRMED,
            total_pages=2,
        )
        section = ScriptSection(
            script=script,
            section_no=1,
            page_start=1,
            page_end=2,
            writing_status=ScriptSectionWritingStatus.COMPLETED,
        )
        section_character = ScriptSectionCharacter(
            section=section,
            character=character,
        )
        pages = []
        for page_no in (1, 2):
            page = ComicPage(
                project=project,
                script=script,
                section=section,
                page_no=page_no,
                visual_description=f"page {page_no}: Hero standing in the room",
                composition="medium shot",
                status=ComicPageStatus.IMAGE_READY,
                script_review_status=PageScriptReviewStatus.PASSED,
            )
            page.visual_characters.append(section_character)
            pages.append(page)
        preset = ImageGenerationToolPreset(
            name="Comfy",
            provider=ImageGenerationProvider.COMFYUI,
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        )
        session.add_all([project, character, script, section, section_character, *pages, preset])
        session.flush()
        batch = GenerationTask(
            project_id=project.id,
            script_id=script.id,
            tool_preset_id=preset.id,
            task_kind=GenerationTaskKind.BATCH,
            seed_strategy=SeedStrategy.SHARED_CANDIDATE,
            candidate_count=1,
            status=GenerationTaskStatus.SUCCEEDED,
            batch_size=2,
        )
        session.add(batch)
        session.flush()
        ingest = ImageIngestService(session, get_object_store())
        for page in pages:
            page_task = GenerationTask(
                project_id=project.id,
                page_id=page.id,
                script_id=script.id,
                tool_preset_id=preset.id,
                parent_task_id=batch.id,
                task_kind=GenerationTaskKind.PAGE,
                seed_strategy=SeedStrategy.SHARED_CANDIDATE,
                candidate_count=1,
                status=GenerationTaskStatus.SUCCEEDED,
            )
            session.add(page_task)
            session.flush()
            run = GenerationRun(
                generation_task_id=page_task.id,
                batch_task_id=batch.id,
                page_id=page.id,
                image_spec_id=10_000 + page.id,
                tool_preset_id=preset.id,
                provider=ImageGenerationProvider.COMFYUI,
                prompt_type=ImagePromptType.NATURAL_LANGUAGE,
                candidate_index=1,
                seed=123,
                seed_strategy=SeedStrategy.SHARED_CANDIDATE,
                status=GenerationRunStatus.SUCCEEDED,
            )
            session.add(run)
            session.flush()
            ingested = ingest.ingest(_image_bytes((page.page_no * 30, 50, 70)))
            session.add(
                ComicImage(
                    page_id=page.id,
                    generation_run_id=run.id,
                    artifact_index=1,
                    object_id=ingested.stored_object.id,
                    sha256=ingested.sha256,
                )
            )
        ref_ingested = ingest.ingest(_image_bytes((100, 20, 20)))
        reference = VisualAsset(
            project_id=project.id,
            entity_type=VisualEntityType.CHARACTER,
            character_id=character.id,
            role=VisualAssetRole.IDENTITY_FULL_BODY,
            object_id=ref_ingested.stored_object.id,
            mime_type="image/png",
            sha256=ref_ingested.sha256,
            version=1,
            status=ApprovalStatus.APPROVED,
            source=VisualAssetSource.UPLOAD,
        )
        session.add(reference)
        session.commit()
        yield {
            "session": session,
            "tmp_path": tmp_path,
            "script_id": script.id,
            "batch_id": batch.id,
            "reference": reference,
        }


def _service(fixture, *, runner=None, comfy=None):
    return ConsistencyEvaluationService(
        ConsistencyEvaluationRepository(fixture["session"]),
        work_dir=fixture["tmp_path"] / "work",
        runtime_probe=_ready_runtime,
        process_runner=runner or PassingRunner(),
        comfy_client=comfy or FakeComfyClient(),
    )


def test_evaluation_checks_its_own_reference_baseline(
    evaluation_fixture,
) -> None:
    service = _service(evaluation_fixture)
    assert service.batch_readiness(evaluation_fixture["batch_id"])["ready"] is True

    evaluation_fixture["session"].delete(evaluation_fixture["reference"])
    evaluation_fixture["session"].commit()
    readiness = service.batch_readiness(evaluation_fixture["batch_id"])
    assert readiness["ready"] is False
    assert {item["code"] for item in readiness["errors"]} >= {
        "consistency.reference_missing"
    }


def test_readiness_snapshots_approved_reference_assets_as_the_cross_baseline(
    evaluation_fixture,
) -> None:
    readiness = _service(evaluation_fixture).batch_readiness(
        evaluation_fixture["batch_id"]
    )

    baseline = readiness["reference_baseline"]
    assert readiness["ready"] is True
    assert baseline["mode"] == "approved_identity_assets"
    assert baseline["reference_count"] == 1
    assert baseline["characters"] == [
        {
            "character_id": evaluation_fixture["reference"].character_id,
            "character_key": f"char_{evaluation_fixture['reference'].character_id}",
            "character_name": "Hero",
            "reference_count": 1,
            "references": [
                {
                    "asset_id": evaluation_fixture["reference"].id,
                    "role": "identity_full_body",
                    "version": 1,
                    "sha256": evaluation_fixture["reference"].sha256,
                }
            ],
        }
    ]
    manifest = readiness["manifest"]
    assert manifest["schema_version"] == 3
    assert manifest["reference_baseline"] == baseline
    assert manifest["characters"][0]["references"][0]["asset_id"] == (
        evaluation_fixture["reference"].id
    )


def test_new_approved_generated_reference_changes_the_evaluation_baseline(
    evaluation_fixture,
) -> None:
    service = _service(evaluation_fixture)
    before = service.batch_readiness(evaluation_fixture["batch_id"])
    reference = evaluation_fixture["reference"]
    ingested = ImageIngestService(
        evaluation_fixture["session"], get_object_store()
    ).ingest(_image_bytes((120, 40, 30)))
    generated_reference = VisualAsset(
        project_id=reference.project_id,
        entity_type=VisualEntityType.CHARACTER,
        character_id=reference.character_id,
        role=VisualAssetRole.IDENTITY_FACE,
        object_id=ingested.stored_object.id,
        mime_type="image/png",
        sha256=ingested.sha256,
        version=1,
        status=ApprovalStatus.APPROVED,
        source=VisualAssetSource.GENERATED_IMAGE,
    )
    evaluation_fixture["session"].add(generated_reference)
    evaluation_fixture["session"].commit()

    after = service.batch_readiness(evaluation_fixture["batch_id"])

    assert after["source_hash"] != before["source_hash"]
    assert after["reference_baseline"]["reference_count"] == 2
    assert {
        item["asset_id"]
        for item in after["reference_baseline"]["characters"][0]["references"]
    } == {reference.id, generated_reference.id}


def test_back_references_never_enter_face_identity_evaluation_or_satisfy_readiness(evaluation_fixture) -> None:
    session = evaluation_fixture["session"]
    reference = evaluation_fixture["reference"]
    reference.role = VisualAssetRole.IDENTITY_BACK
    session.commit()
    service = _service(evaluation_fixture)
    # 模拟调用方返回过宽资产，服务层仍需防御性过滤背面图。
    service.repository.list_approved_identity_assets = lambda **_kwargs: [reference]
    readiness = service.batch_readiness(evaluation_fixture["batch_id"])
    assert readiness["ready"] is False
    assert readiness["manifest"] is None
    assert readiness["reference_baseline"] is None
    assert "consistency.reference_missing" in {item["code"] for item in readiness["errors"]}


def test_side_references_remain_eligible_face_visible_inputs(evaluation_fixture) -> None:
    session = evaluation_fixture["session"]
    reference = evaluation_fixture["reference"]
    reference.role = VisualAssetRole.IDENTITY_SIDE
    session.commit()
    readiness = _service(evaluation_fixture).batch_readiness(evaluation_fixture["batch_id"])
    assert readiness["ready"] is True


def test_face_reference_is_always_ordered_first_in_evaluation_baseline(evaluation_fixture) -> None:
    """即使侧面图版本更早/ID更小，评测基准首位仍固定为正面 identity_face，防止镜像指标偏置。"""
    session = evaluation_fixture["session"]
    side_ref = evaluation_fixture["reference"]
    side_ref.role = VisualAssetRole.IDENTITY_SIDE
    side_ref.version = 1
    ingested = ImageIngestService(session, get_object_store()).ingest(_image_bytes((200, 120, 40)))
    face_ref = VisualAsset(
        project_id=side_ref.project_id,
        entity_type=VisualEntityType.CHARACTER,
        character_id=side_ref.character_id,
        role=VisualAssetRole.IDENTITY_FACE,
        object_id=ingested.stored_object.id,
        mime_type="image/png",
        sha256=ingested.sha256,
        version=2,
        status=ApprovalStatus.APPROVED,
        source=VisualAssetSource.UPLOAD,
    )
    session.add(face_ref)
    session.commit()

    readiness = _service(evaluation_fixture).batch_readiness(evaluation_fixture["batch_id"])
    refs = readiness["reference_baseline"]["characters"][0]["references"]
    assert [item["role"] for item in refs] == ["identity_face", "identity_side"]
    assert refs[0]["asset_id"] == face_ref.id
    assert readiness["manifest"]["characters"][0]["references"][0]["role"] == "identity_face"


def test_advisory_evaluation_and_threshold_changes_do_not_invalidate_manual_selection(
    evaluation_fixture,
) -> None:
    comfy = FakeComfyClient()
    service = _service(evaluation_fixture, comfy=comfy)
    task = service.create_task(evaluation_fixture["batch_id"])
    assert service.create_task(evaluation_fixture["batch_id"]).id == task.id

    task = service.run_task(task.id)
    assert task.status == ConsistencyEvaluationStatus.SUCCEEDED
    assert comfy.freed is True
    assert len(task.tracks) == 1
    track = task.tracks[0]
    assert track.status == ConsistencyTrackStatus.PASSED
    assert track.passed is True
    assert track.details["reference_baseline"]["reference_count"] == 1

    service.adopt_track(track.id)
    session = evaluation_fixture["session"]
    assert all(page.selected_image_id is not None for page in session.query(ComicPage).all())

    service.update_config(
        cids_cross_min=0.9,
        cids_self_min=0.6,
        csd_cross_min=0.35,
        csd_self_min=0.6,
        occm_min=70,
        copy_paste_max=0.3,
    )
    assert all(page.selected_image_id is not None for page in session.query(ComicPage).all())
    with pytest.raises(AppError) as exc_info:
        service.adopt_track(track.id)
    assert exc_info.value.code == "consistency.result_stale"


def test_optional_reference_batches_can_be_evaluated_and_low_scores_can_be_adopted(evaluation_fixture):
    session = evaluation_fixture["session"]
    batch = session.get(GenerationTask, evaluation_fixture["batch_id"])
    service = _service(evaluation_fixture, runner=BelowBenchmarkRunner())
    assert service.batch_readiness(batch.id)["ready"]
    task = service.run_task(service.create_task(batch.id).id)
    assert task.status == ConsistencyEvaluationStatus.SUCCEEDED
    track = task.tracks[0]
    assert track.status == ConsistencyTrackStatus.FAILED
    assert not track.passed
    assert all(page.selected_image_id is None for page in session.query(ComicPage).all())
    service.adopt_track(track.id)
    assert all(page.selected_image_id is not None for page in session.query(ComicPage).all())


def test_failed_evaluation_does_not_invalidate_existing_manual_selection(evaluation_fixture):
    service = _service(evaluation_fixture)
    task = service.run_task(service.create_task(evaluation_fixture["batch_id"]).id)
    service.adopt_track(task.tracks[0].id)
    service.update_config(cids_cross_min=0.99, cids_self_min=0.6, csd_cross_min=0.35, csd_self_min=0.6, occm_min=70, copy_paste_max=0.3)
    service.process_runner = FailingRunner()
    failed = service.run_task(service.create_task(evaluation_fixture["batch_id"]).id)
    assert failed.status == ConsistencyEvaluationStatus.FAILED
    assert all(page.selected_image_id is not None for page in evaluation_fixture["session"].query(ComicPage).all())


def test_gate_uses_and_and_skips_only_explicitly_inapplicable_metrics() -> None:
    thresholds = {
        "cids_cross_min": 0.45,
        "cids_self_min": 0.60,
        "csd_cross_min": 0.35,
        "csd_self_min": 0.60,
        "occm_min": 70.0,
        "copy_paste_max": 0.30,
    }
    raw = {
        "metrics": {
            "cids_cross": 0.45,
            "cids_self": None,
            "csd_cross": 0.35,
            "csd_self": 0.60,
            "occm": 70.0,
            "copy_paste": 0.31,
        },
        "applicability": {"cids_self": False},
    }
    status, checks = ConsistencyEvaluationService._gate_track(raw, thresholds)
    assert status == ConsistencyTrackStatus.FAILED
    assert checks["cids_self"]["passed"] is True
    assert checks["copy_paste"]["passed"] is False


def test_failed_snapshot_retry_reuses_the_idempotent_task(evaluation_fixture) -> None:
    failed_service = _service(evaluation_fixture, runner=FailingRunner())
    first = failed_service.create_task(evaluation_fixture["batch_id"])
    failed = failed_service.run_task(first.id)
    assert failed.status == ConsistencyEvaluationStatus.FAILED

    retry = _service(evaluation_fixture).create_task(evaluation_fixture["batch_id"])
    assert retry.id == first.id
    assert retry.status == ConsistencyEvaluationStatus.PENDING
    assert all(track.status == ConsistencyTrackStatus.PENDING for track in retry.tracks)


def test_whole_track_cannot_overwrite_manual_selection_or_partially_commit(evaluation_fixture):
    service = _service(evaluation_fixture)
    session = evaluation_fixture["session"]
    task = service.run_task(service.create_task(evaluation_fixture["batch_id"]).id)
    track = task.tracks[0]
    first, last = session.query(ComicPage).order_by(ComicPage.id).all()
    # 模拟预览之后、写入之前作者在另一个窗口完成选图。
    image_id = track.image_ids[str(last.id)]
    service.comic_repository.select_image(last.id, image_id, expected_revision=last.selection_revision)
    for adopt in (service.adopt_track, service.repository.adopt_track):
        with pytest.raises(AppError) as error:
            adopt(track.id)
        assert error.value.code == "consistency.result_stale"
        session.expire_all()
        assert first.selected_image_id is None
        assert not any(image.is_selected for image in first.images)
        assert last.selected_image_id == image_id
        assert track.adopted_at is None


def test_book_manifest_collects_individual_redraws_and_never_auto_selects(evaluation_fixture):
    service = _service(evaluation_fixture)
    session = evaluation_fixture["session"]
    batch_id = evaluation_fixture["batch_id"]
    first, last = session.query(ComicPage).order_by(ComicPage.id).all()
    last.images[0].generation_run.batch_task_id = None
    session.commit()
    service.comic_repository.select_image(first.id, first.images[0].id, expected_revision=first.selection_revision)
    assert not service.batch_readiness(batch_id)["ready"]
    assert not service.batch_readiness(batch_id, whole_book=True)["ready"]
    preview = service.batch_readiness(batch_id, whole_book=True, include_previews=True)
    assert preview["ready"]
    assert [row["temporary"] for row in preview["book_pages"]] == [False, True]
    assert [row["batch_task_id"] for row in preview["book_pages"]] == [batch_id, None]
    assert all("object_key" not in row for row in preview["book_pages"])
    assert last.selected_image_id is None
    with pytest.raises(AppError) as stale:
        service.submit_task(
            batch_id, whole_book=True, include_previews=True, expected_source_hash="stale",
        )
    assert stale.value.code == "consistency.result_stale"
    task = service.create_task(batch_id, whole_book=True, include_previews=True)
    evaluated = service.run_task(task.id)
    assert evaluated.status == ConsistencyEvaluationStatus.SUCCEEDED
    assert last.selected_image_id is None
    service.adopt_track(evaluated.tracks[0].id)
    assert last.selected_image_id == last.images[0].id
    assert service.batch_readiness(batch_id, whole_book=True)["ready"]
