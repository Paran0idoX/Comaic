"""阶段 3 对象存储契约、图片入库校验、统一访问接口、GC 与外键约束回归测试。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import hashlib
import io
from pathlib import Path
import threading

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.api.image_generation import router as image_generation_router
from backend.api.objects import router as objects_router
from backend.api.references import router as references_router
from backend.api.visual_settings import router as visual_settings_router
from backend.config import Settings
from backend.db.session import get_session
from backend.i18n.errors import AppError
from backend.models.comic import (
    ComicImage,
    ComicPage,
    ComicProject,
    ComicScript,
    ConsistencyEvaluationTask,
    ConsistencyEvaluationTrack,
    ConversationSession,
    GenerationRun,
    GenerationTask,
    ImageGenerationToolPreset,
    ImageSpec,
    ImageSpecCompilation,
    OutfitVariant,
    OutlineVersion,
    PageShotPlan,
    ProjectCharacter,
    ProjectProp,
    ProjectScene,
    ReferenceGenerationRun,
    ReferenceGenerationTask,
    ReferenceImage,
    ReferencePromptCache,
    ScriptSection,
    ScriptSectionCharacter,
    StoredObject,
    VisualAsset,
)
from backend.models.enums import (
    ApprovalStatus,
    GenerationRunStatus,
    GenerationTaskKind,
    GenerationTaskStatus,
    ImageGenerationProvider,
    ImagePromptType,
    OutlineVersionStatus,
    ScriptPlanStatus,
    SeedStrategy,
    SessionPurpose,
    VisualAssetRole,
    VisualAssetSource,
    VisualEntityType,
)
from backend.models.time import utc_now
from backend.storage import (
    InMemoryObjectStore,
    InvalidObjectKeyError,
    LocalObjectStore,
    ObjectNotFoundError,
    configure_object_store,
    create_object_store,
)
from backend.storage.gc import collect_unreferenced_objects
from backend.storage.ingest import ImageIngestService, MAX_IMAGE_BYTES


def _encode_image(fmt: str = "PNG", color: tuple[int, int, int] = (42, 98, 180), size=(24, 16)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format=fmt)
    return buffer.getvalue()


@pytest.fixture(params=["memory", "local"])
def contract_store(request: pytest.FixtureRequest, tmp_path: Path):
    if request.param == "memory":
        return InMemoryObjectStore()
    return LocalObjectStore(tmp_path / "contract-objects")


# ----------------------------------------------------------------------
# 1. ObjectStore 契约测试（InMemoryObjectStore & LocalObjectStore 共享）
# ----------------------------------------------------------------------


def test_object_store_put_read_open_stat_iter_delete_contract(contract_store) -> None:
    payload = b"hello-object-store"
    meta = contract_store.put("images/ab/sample.png", payload, content_type="image/png")
    assert meta.key == "images/ab/sample.png"
    assert meta.size == len(payload)
    assert meta.sha256 == hashlib.sha256(payload).hexdigest()
    assert meta.content_type == "image/png"
    assert contract_store.exists("images/ab/sample.png") is True
    assert contract_store.read_bytes("images/ab/sample.png") == payload
    with contract_store.open("images/ab/sample.png") as stream:
        assert stream.read() == payload

    # 支持文件流写入并覆盖同 key
    updated = b"updated-stream-bytes"
    meta2 = contract_store.put("images/ab/sample.png", io.BytesIO(updated), content_type="image/webp")
    assert meta2.size == len(updated)
    assert contract_store.read_bytes("images/ab/sample.png") == updated
    assert contract_store.stat("images/ab/sample.png").size == len(updated)

    contract_store.put("images/cd/other.png", b"other", content_type="image/png")
    contract_store.put("exports/report.json", b"{}", content_type="application/json")
    assert list(contract_store.iter_keys()) == [
        "exports/report.json",
        "images/ab/sample.png",
        "images/cd/other.png",
    ]
    assert list(contract_store.iter_keys(prefix="images/")) == [
        "images/ab/sample.png",
        "images/cd/other.png",
    ]

    # delete 幂等；删除后读取报错
    contract_store.delete("images/ab/sample.png")
    contract_store.delete("images/ab/sample.png")
    assert contract_store.exists("images/ab/sample.png") is False
    with pytest.raises(ObjectNotFoundError):
        contract_store.read_bytes("images/ab/sample.png")
    with pytest.raises(ObjectNotFoundError):
        contract_store.stat("images/ab/sample.png")
    with pytest.raises(ObjectNotFoundError):
        with contract_store.open("images/ab/sample.png"):
            pass


def test_object_store_materialize_contract(contract_store) -> None:
    contract_store.put("images/01/a.png", b"alpha", content_type="image/png")
    contract_store.put("images/02/b.png", b"beta", content_type="image/png")

    with contract_store.materialize(["images/01/a.png", "images/02/b.png"]) as paths:
        assert paths["images/01/a.png"].read_bytes() == b"alpha"
        assert paths["images/02/b.png"].read_bytes() == b"beta"
        materialized_a = paths["images/01/a.png"]

    if isinstance(contract_store, InMemoryObjectStore):
        assert not materialized_a.exists()
    else:
        assert materialized_a.exists()

    with pytest.raises(ObjectNotFoundError):
        with contract_store.materialize(["images/99/missing.png"]):
            pass


@pytest.mark.parametrize(
    "bad_key",
    [
        "",
        "   ",
        "/abs/path.png",
        "images/trailing/",
        "../escape.png",
        "images/../escape.png",
        "images/./a.png",
        "images\\backslash.png",
        "C:drive.png",
        "images/null\x00byte.png",
        "images//double.png",
    ],
)
def test_object_store_rejects_invalid_keys(contract_store, bad_key: str) -> None:
    with pytest.raises(InvalidObjectKeyError):
        contract_store.put(bad_key, b"x", content_type="image/png")
    with pytest.raises(InvalidObjectKeyError):
        contract_store.exists(bad_key)


@pytest.mark.parametrize("bad_prefix", ["/abs", "../escape", "a\\b", "images//x", "images//"])
def test_object_store_rejects_invalid_prefixes(contract_store, bad_prefix: str) -> None:
    with pytest.raises(InvalidObjectKeyError):
        list(contract_store.iter_keys(prefix=bad_prefix))


def test_local_store_atomic_write_leaves_no_temp_files_and_rejects_escape(tmp_path: Path, monkeypatch) -> None:
    store = LocalObjectStore(tmp_path / "objects")
    store.put("images/aa/clean.png", b"clean-bytes", content_type="image/png")
    all_files = [p.name for p in (tmp_path / "objects").rglob("*") if p.is_file()]
    assert all_files == ["clean.png"]

    # 即使绕过 key 校验模拟路径解析逃逸，_resolve 也必须拦截。
    outside = (tmp_path / "outside.png").resolve()
    outside.write_bytes(b"secret")
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: outside if self.name == "clean.png" else store.root)
    with pytest.raises(InvalidObjectKeyError):
        store._resolve_path("images/aa/clean.png")


def test_object_store_factory(tmp_path: Path) -> None:
    local = create_object_store(Settings(storage_backend="local", storage_local_root=str(tmp_path / "obj")))
    assert isinstance(local, LocalObjectStore)
    memory = create_object_store(Settings(storage_backend="memory"))
    assert isinstance(memory, InMemoryObjectStore)
    with pytest.raises(ValueError, match="Unsupported storage backend"):
        create_object_store(Settings(storage_backend="unknown"))


# ----------------------------------------------------------------------
# 2. ImageIngestService 白名单校验与内容寻址去重
# ----------------------------------------------------------------------


@pytest.mark.parametrize("fmt,expected_mime,expected_ext", [
    ("PNG", "image/png", "png"),
    ("JPEG", "image/jpeg", "jpg"),
    ("WEBP", "image/webp", "webp"),
])
def test_image_ingest_accepts_allowed_formats_and_deduplicates(
    db_session: Session,
    isolated_object_store: LocalObjectStore,
    fmt: str,
    expected_mime: str,
    expected_ext: str,
) -> None:
    content = _encode_image(fmt, color=(80, 120, 160), size=(32, 20))
    service = ImageIngestService(db_session, isolated_object_store)

    first = service.ingest(content)
    db_session.commit()
    assert first.content_type == expected_mime
    assert (first.width, first.height) == (32, 20)
    assert first.stored_object.key == f"images/{first.sha256[:2]}/{first.sha256}.{expected_ext}"
    assert isolated_object_store.read_bytes(first.stored_object.key) == content

    second = service.ingest(content)
    db_session.commit()
    assert second.stored_object.id == first.stored_object.id
    assert len(db_session.scalars(select(StoredObject)).all()) == 1


@pytest.mark.parametrize(
    "bad_bytes",
    [
        b"",
        b"not-an-image",
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        b"<html><body><script>alert(1)</script></body></html>",
        _encode_image("GIF"),
    ],
)
def test_image_ingest_rejects_disallowed_or_corrupt_files(
    db_session: Session,
    isolated_object_store: LocalObjectStore,
    bad_bytes: bytes,
) -> None:
    with pytest.raises(AppError) as exc:
        ImageIngestService(db_session, isolated_object_store).ingest(bad_bytes)
    assert exc.value.code == "storage.invalid_image"
    assert exc.value.status_code == 422
    assert list(isolated_object_store.iter_keys()) == []
    assert db_session.scalars(select(StoredObject)).all() == []


def test_image_ingest_rejects_oversized_payload(
    db_session: Session,
    isolated_object_store: LocalObjectStore,
) -> None:
    oversized = b"\x89PNG" + b"0" * MAX_IMAGE_BYTES
    with pytest.raises(AppError) as exc:
        ImageIngestService(db_session, isolated_object_store).ingest(oversized)
    assert exc.value.code == "storage.image_too_large"
    assert exc.value.status_code == 413
    assert list(isolated_object_store.iter_keys()) == []


def test_image_ingest_rejects_decompression_bomb_and_excessive_dimensions(
    db_session: Session,
    isolated_object_store: LocalObjectStore,
    monkeypatch,
) -> None:
    import backend.storage.ingest as ingest_module

    sample = _encode_image("PNG", color=(12, 34, 56), size=(40, 30))

    # 显式边长/像素上限在解码分配内存前拦截，返回 413。
    monkeypatch.setattr(ingest_module, "MAX_IMAGE_DIMENSION", 32)
    with pytest.raises(AppError) as dim_exc:
        ImageIngestService(db_session, isolated_object_store).ingest(sample)
    assert dim_exc.value.code == "storage.image_too_large"
    assert dim_exc.value.status_code == 413
    monkeypatch.undo()

    # Pillow DecompressionBombError 必须被转为 413 AppError，不能泄露为 500。
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 200)
    with pytest.raises(AppError) as bomb_exc:
        ImageIngestService(db_session, isolated_object_store).ingest(sample)
    assert bomb_exc.value.code == "storage.image_too_large"
    assert bomb_exc.value.status_code == 413
    assert list(isolated_object_store.iter_keys()) == []
    assert db_session.scalars(select(StoredObject)).all() == []


def test_local_store_put_while_open_and_concurrent_identical_ingests(tmp_path: Path) -> None:
    """并发读取时同内容幂等写入与多线程并发入库同图，在 Windows/SQLite WAL 下均不得报错或残留临时文件。"""

    from backend.config import sqlite_url_for_path
    from backend.db.base import Base
    from backend.db.engine import create_db_engine
    from backend.db.session import create_session_factory

    store = LocalObjectStore(tmp_path / "concurrent-objects")
    payload = _encode_image("PNG", color=(77, 88, 99), size=(24, 24))
    meta = store.put("images/aa/open-read.png", payload, content_type="image/png")

    # 读句柄未关闭期间再次写入完全一致的字节应幂等成功。
    with store.open(meta.key) as stream:
        repeated = store.put(meta.key, payload, content_type="image/png")
        assert repeated.sha256 == meta.sha256
        assert stream.read() == payload

    engine = create_db_engine(sqlite_url_for_path(tmp_path / "concurrent.sqlite3"))
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    barrier = threading.Barrier(8)

    def _worker() -> int:
        with factory() as session:
            session.scalar(select(ComicProject).limit(1))
            barrier.wait()
            ingested = ImageIngestService(session, store).ingest(payload)
            session.commit()
            return ingested.stored_object.id

    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            futures = [executor.submit(_worker) for _ in range(8)]
            ids = [future.result() for future in futures]
        assert len(set(ids)) == 1
        with factory() as session:
            rows = session.scalars(select(StoredObject)).all()
            assert len(rows) == 1
        tmp_files = [p for p in (tmp_path / "concurrent-objects").rglob(".tmp-*")]
        assert tmp_files == []
    finally:
        engine.dispose()


# ----------------------------------------------------------------------
# 3. 统一对象内容接口 /api/objects/{id}/content 与上传接口
# ----------------------------------------------------------------------


def _build_api_client(db_session: Session) -> TestClient:
    app = FastAPI()
    from backend.tests.job_test_helpers import isolated_resource_router
    isolated_resource_router(app)
    app.include_router(objects_router)
    app.include_router(visual_settings_router)
    app.include_router(image_generation_router)
    app.include_router(references_router)
    app.dependency_overrides[get_session] = lambda: db_session
    return TestClient(app)


def test_upload_and_unified_object_content_endpoint_headers_and_404s(
    db_session: Session,
    isolated_object_store: LocalObjectStore,
) -> None:
    project = ComicProject(title="Storage API Test")
    db_session.add(project)
    db_session.flush()
    prop = ProjectProp(project_id=project.id, prop_key="watch", name="Pocket Watch")
    db_session.add(prop)
    db_session.commit()

    png = _encode_image("PNG", color=(15, 190, 95), size=(20, 20))
    with _build_api_client(db_session) as client:
        upload = client.post(
            f"/api/visual-settings/projects/{project.id}/assets/upload",
            files={"file": ("hero.png", png, "image/png")},
            data={
                "entity_type": "prop",
                "prop_id": str(prop.id),
                "role": "prop_reference",
            },
        )
        assert upload.status_code == 201, upload.text
        body = upload.json()
        assert "local_path" not in body
        assert body["object_id"] is not None
        assert body["object_url"] == f"/api/objects/{body['object_id']}/content"

        content_res = client.get(body["object_url"])
        assert content_res.status_code == 200
        assert content_res.content == png
        assert content_res.headers["content-type"] == "image/png"
        assert content_res.headers["x-content-type-options"] == "nosniff"
        assert content_res.headers["cache-control"] == "public, max-age=31536000, immutable"

        # 拒绝 SVG 上传（返回 422 且不留对象）
        svg_res = client.post(
            f"/api/visual-settings/projects/{project.id}/assets/upload",
            files={"file": ("evil.svg", b"<svg></svg>", "image/svg+xml")},
            data={
                "entity_type": "prop",
                "prop_id": str(prop.id),
                "role": "prop_reference",
            },
        )
        assert svg_res.status_code == 422
        assert svg_res.json()["detail"]["code"] == "storage.invalid_image"

        # 不存在的 object_id 返回 404
        missing_row = client.get("/api/objects/999999/content")
        assert missing_row.status_code == 404
        assert missing_row.json()["detail"]["code"] == "storage.object_not_found"

        # 旧 /file 路由全部已移除
        assert client.get("/api/image-generation/images/1/file").status_code == 404
        assert client.get("/api/visual-settings/assets/1/file").status_code == 404
        assert client.get("/api/references/images/1/file").status_code == 404

        # 底层对象缺失时返回 404
        stored = db_session.get(StoredObject, body["object_id"])
        isolated_object_store.delete(stored.key)
        missing_blob = client.get(body["object_url"])
        assert missing_blob.status_code == 404
        assert missing_blob.json()["detail"]["code"] == "storage.object_not_found"


def test_object_content_endpoint_redirects_when_store_supports_signed_url(
    db_session: Session,
) -> None:
    store = InMemoryObjectStore(url_builder=lambda key, expires: f"https://cdn.example.invalid/{key}?exp={expires}")
    configure_object_store(store)
    ingested = ImageIngestService(db_session, store).ingest(_encode_image("PNG"))
    db_session.commit()

    with _build_api_client(db_session) as client:
        response = client.get(f"/api/objects/{ingested.stored_object.id}/content", follow_redirects=False)
        assert response.status_code == 307
        assert response.headers["location"].startswith("https://cdn.example.invalid/images/")


# ----------------------------------------------------------------------
# 4. 孤儿对象 GC 测试
# ----------------------------------------------------------------------


def test_gc_protects_referenced_and_recent_objects_and_collects_expired_orphans(
    db_session: Session,
    isolated_object_store: LocalObjectStore,
) -> None:
    project = ComicProject(title="GC Test")
    script = ComicScript(project=project, title="GC Script", total_pages=1, plan_status=ScriptPlanStatus.CONFIRMED)
    section = ScriptSection(script=script, section_no=1, page_start=1, page_end=1)
    page = ComicPage(project=project, script=script, section=section, page_no=1)
    prop = ProjectProp(project=project, prop_key="k", name="Prop K")
    tool = ImageGenerationToolPreset(
        name="GC Tool",
        provider=ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        api_base_url="https://api.invalid",
        model="m",
    )
    db_session.add_all([project, script, section, page, prop, tool])
    db_session.flush()

    ingest = ImageIngestService(db_session, isolated_object_store)
    img_comic = ingest.ingest(_encode_image("PNG", color=(1, 1, 1)))
    img_asset = ingest.ingest(_encode_image("PNG", color=(2, 2, 2)))
    img_ref = ingest.ingest(_encode_image("PNG", color=(3, 3, 3)))
    img_recent_orphan = ingest.ingest(_encode_image("PNG", color=(4, 4, 4)))
    img_expired_orphan = ingest.ingest(_encode_image("PNG", color=(5, 5, 5)))

    db_session.add(ComicImage(page_id=page.id, object_id=img_comic.stored_object.id))
    db_session.add(
        VisualAsset(
            project_id=project.id,
            entity_type=VisualEntityType.PROP,
            prop_id=prop.id,
            role=VisualAssetRole.PROP_REFERENCE,
            object_id=img_asset.stored_object.id,
            sha256=img_asset.sha256,
            status=ApprovalStatus.DRAFT,
            source=VisualAssetSource.UPLOAD,
        )
    )
    ref_task = ReferenceGenerationTask(
        project_id=project.id,
        entity_type=VisualEntityType.PROP,
        prop_id=prop.id,
        tool_preset_id=tool.id,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
    )
    db_session.add(ref_task)
    db_session.flush()
    ref_run = ReferenceGenerationRun(
        task_id=ref_task.id,
        candidate_index=1,
        role=VisualAssetRole.PROP_REFERENCE,
        seed=1,
        provider=ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        positive_prompt="brass pocket watch",
    )
    db_session.add(ref_run)
    db_session.flush()
    db_session.add(
        ReferenceImage(
            run_id=ref_run.id,
            artifact_index=1,
            object_id=img_ref.stored_object.id,
            mime_type=img_ref.content_type,
            sha256=img_ref.sha256,
            width=img_ref.width,
            height=img_ref.height,
        )
    )

    old_ts = utc_now() - timedelta(hours=48)
    for item in (img_comic, img_asset, img_ref, img_expired_orphan):
        item.stored_object.created_at = old_ts
    db_session.commit()

    # 底层未登记孤儿文件
    isolated_object_store.put("images/ff/untracked.png", b"orphan-blob", content_type="image/png")

    # dry_run 只报告不删除
    dry = collect_unreferenced_objects(db_session, isolated_object_store, min_age_hours=24.0, dry_run=True)
    assert dry.scanned == 5
    assert dry.candidates == [img_expired_orphan.stored_object.key]
    assert dry.deleted_objects == []
    assert dry.deleted_rows == 0
    assert "images/ff/untracked.png" in dry.orphan_blobs
    assert db_session.get(StoredObject, img_expired_orphan.stored_object.id) is not None
    assert isolated_object_store.exists(img_expired_orphan.stored_object.key) is True
    assert isolated_object_store.exists("images/ff/untracked.png") is True

    # 正式执行删除过期孤儿（保留已引用和未满 24h 的对象，仅报告未登记孤儿键避免误删并发上传）
    result = collect_unreferenced_objects(db_session, isolated_object_store, min_age_hours=24.0, dry_run=False)
    assert result.candidates == [img_expired_orphan.stored_object.key]
    assert result.deleted_objects == [img_expired_orphan.stored_object.key]
    assert result.deleted_rows == 1
    assert "images/ff/untracked.png" in result.orphan_blobs
    assert db_session.get(StoredObject, img_expired_orphan.stored_object.id) is None
    assert isolated_object_store.exists(img_expired_orphan.stored_object.key) is False
    for protected in (img_comic, img_asset, img_ref, img_recent_orphan):
        assert db_session.get(StoredObject, protected.stored_object.id) is not None
        assert isolated_object_store.exists(protected.stored_object.key) is True


def test_gc_protects_concurrently_referenced_object_without_deleting_blob(tmp_path: Path) -> None:
    """GC 过程中若某个候选对象刚被并发事务挂接外键引用，绝不能先删底层文件，且其他过期孤儿仍正常回收。"""

    from backend.config import sqlite_url_for_path
    from backend.db.base import Base
    from backend.db.engine import create_db_engine
    from backend.db.session import create_session_factory

    engine = create_db_engine(sqlite_url_for_path(tmp_path / "gc-race.sqlite3"))
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    store = LocalObjectStore(tmp_path / "gc-race-objects")

    try:
        with factory() as setup_session:
            project = ComicProject(title="GC Race Project")
            setup_session.add(project)
            setup_session.flush()
            prop = ProjectProp(project_id=project.id, prop_key="concurrent-prop", name="Concurrent Prop")
            setup_session.add(prop)
            setup_session.flush()
            ingest = ImageIngestService(setup_session, store)
            orphan_1 = ingest.ingest(_encode_image("PNG", color=(11, 11, 11)))
            orphan_2 = ingest.ingest(_encode_image("PNG", color=(22, 22, 22)))
            old_ts = utc_now() - timedelta(hours=48)
            orphan_1.stored_object.created_at = old_ts
            orphan_2.stored_object.created_at = old_ts
            setup_session.commit()
            project_id = project.id
            prop_id = prop.id
            id1, key1 = orphan_1.stored_object.id, orphan_1.stored_object.key
            id2, key2, sha2 = orphan_2.stored_object.id, orphan_2.stored_object.key, orphan_2.sha256

        # 模拟 GC 扫描完引用后、删除 id2 前，另一个并发会话重新复用 id2 挂接 VisualAsset。
        import backend.storage.gc as gc_module

        real_referenced = gc_module.referenced_object_ids

        def _racy_referenced(session: Session) -> set[int]:
            refs = real_referenced(session)
            with factory() as concurrent_session:
                concurrent_session.add(
                    VisualAsset(
                        project_id=project_id,
                        entity_type=VisualEntityType.PROP,
                        prop_id=prop_id,
                        role=VisualAssetRole.PROP_REFERENCE,
                        object_id=id2,
                        sha256=sha2,
                        status=ApprovalStatus.APPROVED,
                        source=VisualAssetSource.UPLOAD,
                    )
                )
                concurrent_session.commit()
            return refs

        old_ref_fn = gc_module.referenced_object_ids
        gc_module.referenced_object_ids = _racy_referenced
        try:
            with factory() as gc_session:
                summary = collect_unreferenced_objects(gc_session, store, min_age_hours=24.0, dry_run=False)
        finally:
            gc_module.referenced_object_ids = old_ref_fn

        assert summary.deleted_objects == [key1]
        assert summary.deleted_rows == 1
        with factory() as verify_session:
            assert verify_session.get(StoredObject, id1) is None
            assert store.exists(key1) is False
            # id2 被并发挂接外键保护：元数据与底层对象均完整留存！
            assert verify_session.get(StoredObject, id2) is not None
            assert store.exists(key2) is True
    finally:
        engine.dispose()


# ----------------------------------------------------------------------
# 5. 外键 ondelete 级联与工具使用中 409 拦截测试
# ----------------------------------------------------------------------


def test_project_delete_cascades_cleanly_under_foreign_keys_on(
    db_session: Session,
    isolated_object_store: LocalObjectStore,
) -> None:
    project = ComicProject(title="Cascade Test")
    conv = ConversationSession(project=project, thread_id="cascade-thread", purpose=SessionPurpose.OUTLINE)
    outline = OutlineVersion(project=project, session=conv, version_no=1, content="story", status=OutlineVersionStatus.ACTIVE)
    char = ProjectCharacter(project=project, character_key="c1", name="Hero", appearance="dark hair")
    script = ComicScript(
        project=project,
        outline_version=outline,
        title="Cascade Script",
        total_pages=1,
        plan_status=ScriptPlanStatus.CONFIRMED,
    )
    section = ScriptSection(script=script, section_no=1, page_start=1, page_end=1)
    page = ComicPage(project=project, script=script, section=section, page_no=1)
    db_session.add_all([project, conv, outline, char, script, section, page])
    db_session.flush()

    ingested = ImageIngestService(db_session, isolated_object_store).ingest(_encode_image("PNG", color=(99, 88, 77)))
    image = ComicImage(page_id=page.id, object_id=ingested.stored_object.id, is_selected=True)
    asset = VisualAsset(
        project_id=project.id,
        entity_type=VisualEntityType.CHARACTER,
        character_id=char.id,
        role=VisualAssetRole.IDENTITY_FACE,
        object_id=ingested.stored_object.id,
        sha256=ingested.sha256,
        status=ApprovalStatus.APPROVED,
        source=VisualAssetSource.UPLOAD,
    )
    db_session.add_all([image, asset])
    db_session.flush()
    page.selected_image_id = image.id
    db_session.commit()

    stored_id = ingested.stored_object.id
    db_session.delete(project)
    db_session.commit()

    assert db_session.scalars(select(ComicPage)).all() == []
    assert db_session.scalars(select(ComicImage)).all() == []
    assert db_session.scalars(select(VisualAsset)).all() == []
    assert db_session.scalars(select(ProjectCharacter)).all() == []
    # StoredObject 保持 RESTRICT/留给 GC，不随项目级联误删共享内容寻址对象
    assert db_session.get(StoredObject, stored_id) is not None


def test_project_delete_cascades_full_graph_with_runs_evals_scenes_and_references(
    db_session: Session,
    isolated_object_store: LocalObjectStore,
) -> None:
    """覆盖全表共存（含循环外键、批次/子任务、评测轨道与参考图转存）时的项目级联删除。"""

    project = ComicProject(title="Full Cascade Graph")
    conv = ConversationSession(project=project, thread_id="full-cascade-thread", purpose=SessionPurpose.OUTLINE)
    outline = OutlineVersion(project=project, session=conv, version_no=1, content="story", status=OutlineVersionStatus.ACTIVE)
    char = ProjectCharacter(project=project, character_key="c1", name="Hero", appearance="dark hair")
    scene = ProjectScene(project=project, scene_key="sc1", name="Workshop")
    prop = ProjectProp(project=project, prop_key="p1", name="Lantern")
    tool = ImageGenerationToolPreset(
        name="Cascade Tool",
        provider=ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        api_base_url="https://api.invalid",
        model="m",
    )
    db_session.add_all([project, conv, outline, char, scene, prop, tool])
    db_session.flush()

    outfit = OutfitVariant(project_id=project.id, character_id=char.id, key="o1", name="Outfit 1")
    profile = ReferencePromptCache(
        project_id=project.id,
        cache_key=f"character:{char.id}:natural_language:zh",
        entity_type=VisualEntityType.CHARACTER,
        character_id=char.id,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        output_language="zh",
        source_hash="a" * 64,
        prompts={"identity_face": "Hero portrait"},
    )
    script = ComicScript(
        project=project,
        outline_version=outline,
        title="Full Cascade Script",
        total_pages=1,
        plan_status=ScriptPlanStatus.CONFIRMED,
    )
    db_session.add_all([outfit, profile, script])
    db_session.flush()

    section = ScriptSection(script=script, section_no=1, page_start=1, page_end=1)
    section.scenes.append(scene)
    comp = ImageSpecCompilation(script=script, source_hash="a" * 64)
    db_session.add_all([section, comp])
    db_session.flush()

    schar = ScriptSectionCharacter(
        section=section,
        character_id=char.id,
        outfit_variant_id=outfit.id,
    )
    page = ComicPage(
        project=project,
        script=script,
        section=section,
        planned_scene_id=scene.id,
        scene_id=scene.id,
        page_no=1,
    )
    page.visual_characters.append(schar)
    db_session.add_all([schar, page])
    db_session.flush()

    plan = PageShotPlan(page_id=page.id, context_hash="a" * 64, plan_hash="b" * 64)
    db_session.add(plan)
    db_session.flush()
    spec = ImageSpec(
        page_id=page.id,
        shot_plan_id=plan.id,
        context_hash="a" * 64,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        positive_prompt="prompt",
        source_hash="b" * 64,
        spec_hash="c" * 64,
        compiler_key="natural",
        compiler_version="1",
    )
    batch = GenerationTask(
        project_id=project.id,
        script_id=script.id,
        tool_preset_id=tool.id,
        task_kind=GenerationTaskKind.BATCH,
        status=GenerationTaskStatus.SUCCEEDED,
    )
    db_session.add_all([spec, batch])
    db_session.flush()

    page_task = GenerationTask(
        project_id=project.id,
        page_id=page.id,
        script_id=script.id,
        tool_preset_id=tool.id,
        parent_task_id=batch.id,
        task_kind=GenerationTaskKind.PAGE,
        status=GenerationTaskStatus.SUCCEEDED,
    )
    db_session.add(page_task)
    db_session.flush()

    run = GenerationRun(
        generation_task_id=page_task.id,
        batch_task_id=batch.id,
        page_id=page.id,
        image_spec_id=spec.id,
        tool_preset_id=tool.id,
        provider=ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        candidate_index=1,
        seed_strategy=SeedStrategy.PER_PAGE,
        status=GenerationRunStatus.SUCCEEDED,
    )
    db_session.add(run)
    db_session.flush()

    ingested = ImageIngestService(db_session, isolated_object_store).ingest(_encode_image("PNG", color=(12, 34, 56)))
    cimg = ComicImage(page_id=page.id, generation_run_id=run.id, object_id=ingested.stored_object.id, is_selected=True)
    db_session.add(cimg)
    db_session.flush()
    page.selected_image_id = cimg.id

    ev_task = ConsistencyEvaluationTask(
        batch_task_id=batch.id,
        script_id=script.id,
        source_hash="a" * 64,
        metric_version="1",
    )
    db_session.add(ev_task)
    db_session.flush()
    ev_track = ConsistencyEvaluationTrack(evaluation_task_id=ev_task.id, candidate_index=1)
    asset = VisualAsset(
        project_id=project.id,
        entity_type=VisualEntityType.CHARACTER,
        character_id=char.id,
        role=VisualAssetRole.IDENTITY_FACE,
        object_id=ingested.stored_object.id,
        sha256=ingested.sha256,
        status=ApprovalStatus.APPROVED,
        source=VisualAssetSource.GENERATED_IMAGE,
        source_image_id=cimg.id,
    )
    ref_task = ReferenceGenerationTask(
        project_id=project.id,
        entity_type=VisualEntityType.CHARACTER,
        character_id=char.id,
        tool_preset_id=tool.id,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
    )
    db_session.add_all([ev_track, asset, ref_task])
    db_session.flush()

    ref_run = ReferenceGenerationRun(
        task_id=ref_task.id,
        candidate_index=1,
        role=VisualAssetRole.IDENTITY_FACE,
        seed=1,
        provider=ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        positive_prompt="portrait",
    )
    db_session.add(ref_run)
    db_session.flush()
    ref_img = ReferenceImage(
        run_id=ref_run.id,
        artifact_index=1,
        object_id=ingested.stored_object.id,
        sha256=ingested.sha256,
        promoted_asset_id=asset.id,
    )
    db_session.add(ref_img)
    db_session.commit()

    stored_id = ingested.stored_object.id
    tool_id = tool.id
    # 预加载全部关联关系以验证 ORM 级联与数据库 ON DELETE CASCADE 不发生冲突
    _ = (list(project.tasks), [list(t.runs) for t in project.tasks], list(project.pages), list(project.scripts))
    db_session.delete(project)
    db_session.commit()

    assert db_session.scalars(select(GenerationRun)).all() == []
    assert db_session.scalars(select(ConsistencyEvaluationTask)).all() == []
    assert db_session.scalars(select(ConsistencyEvaluationTrack)).all() == []
    assert db_session.scalars(select(ReferenceGenerationTask)).all() == []
    assert db_session.scalars(select(ReferenceImage)).all() == []
    assert db_session.scalars(select(ProjectScene)).all() == []
    assert db_session.scalars(select(ProjectProp)).all() == []
    assert db_session.scalars(select(ProjectCharacter)).all() == []
    assert db_session.scalars(select(ComicScript)).all() == []
    assert db_session.scalars(select(VisualAsset)).all() == []
    # 全局工具配置与 StoredObject 不被项目级联误删
    assert db_session.get(ImageGenerationToolPreset, tool_id) is not None
    assert db_session.get(StoredObject, stored_id) is not None


@pytest.mark.parametrize("reference_kind", ["generation_task", "generation_run", "reference_task"])
def test_delete_tool_in_use_returns_409_and_unused_returns_204(
    db_session: Session,
    reference_kind: str,
) -> None:
    project = ComicProject(title="Tool FK Test")
    script = ComicScript(project=project, title="Tool Script", total_pages=1, plan_status=ScriptPlanStatus.CONFIRMED)
    section = ScriptSection(script=script, section_no=1, page_start=1, page_end=1)
    page = ComicPage(project=project, script=script, section=section, page_no=1)
    used_tool = ImageGenerationToolPreset(
        name="Used Tool",
        provider=ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        api_base_url="https://api.invalid",
        model="m",
    )
    unused_tool = ImageGenerationToolPreset(
        name="Unused Tool",
        provider=ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        api_base_url="https://api.invalid",
        model="m2",
    )
    other_tool = ImageGenerationToolPreset(
        name="Parent Tool",
        provider=ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        api_base_url="https://api.invalid",
        model="m3",
    )
    db_session.add_all([project, script, section, page, used_tool, unused_tool, other_tool])
    db_session.flush()

    if reference_kind == "generation_task":
        db_session.add(
            GenerationTask(
                project_id=project.id,
                script_id=script.id,
                tool_preset_id=used_tool.id,
                task_kind=GenerationTaskKind.BATCH,
                status=GenerationTaskStatus.SUCCEEDED,
            )
        )
    elif reference_kind == "generation_run":
        task = GenerationTask(
            project_id=project.id,
            script_id=script.id,
            tool_preset_id=other_tool.id,
            task_kind=GenerationTaskKind.PAGE,
            status=GenerationTaskStatus.SUCCEEDED,
        )
        shot_plan = PageShotPlan(
            page_id=page.id,
            context_hash="a" * 64,
            plan_hash="b" * 64,
        )
        db_session.add_all([task, shot_plan])
        db_session.flush()
        spec = ImageSpec(
            page_id=page.id,
            shot_plan_id=shot_plan.id,
            context_hash="a" * 64,
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
            positive_prompt="scene",
            source_hash="b" * 64,
            spec_hash="c" * 64,
            compiler_key="natural",
            compiler_version="1",
        )
        db_session.add(spec)
        db_session.flush()
        db_session.add(
            GenerationRun(
                generation_task_id=task.id,
                page_id=page.id,
                image_spec_id=spec.id,
                tool_preset_id=used_tool.id,
                provider=ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
                prompt_type=ImagePromptType.NATURAL_LANGUAGE,
                candidate_index=1,
                seed_strategy=SeedStrategy.PER_PAGE,
                status=GenerationRunStatus.SUCCEEDED,
            )
        )
    else:
        db_session.add(
            ReferenceGenerationTask(
                project_id=project.id,
                entity_type=VisualEntityType.PROP,
                tool_preset_id=used_tool.id,
                prompt_type=ImagePromptType.NATURAL_LANGUAGE,
            )
        )
    db_session.commit()

    with _build_api_client(db_session) as client:
        blocked = client.delete(f"/api/image-generation/tools/{used_tool.id}")
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["code"] == "image_generation.tool_in_use"
        assert db_session.get(ImageGenerationToolPreset, used_tool.id) is not None

        removed = client.delete(f"/api/image-generation/tools/{unused_tool.id}")
        assert removed.status_code == 204
        assert db_session.get(ImageGenerationToolPreset, unused_tool.id) is None


# ----------------------------------------------------------------------
# 6. 缩略图按需衍生缓存、云端 307 宽度透传与 GC 联动测试
# ----------------------------------------------------------------------


def test_object_content_thumbnail_variants_cache_validation_and_singleflight(
    db_session: Session,
    isolated_object_store: LocalObjectStore,
    monkeypatch,
) -> None:
    import backend.storage.variants as variants_module

    large_png = _encode_image("PNG", color=(30, 120, 210), size=(1200, 1800))
    small_png = _encode_image("PNG", color=(200, 80, 60), size=(120, 90))
    ingest = ImageIngestService(db_session, isolated_object_store)
    large_item = ingest.ingest(large_png)
    small_item = ingest.ingest(small_png)
    db_session.commit()

    with _build_api_client(db_session) as client:
        # 1. 非白名单宽度统一返回 422
        for bad_w in (0, -1, 333, 2000):
            invalid_res = client.get(f"/api/objects/{large_item.stored_object.id}/content?w={bad_w}")
            assert invalid_res.status_code == 422
            assert invalid_res.json()["detail"]["code"] == "common.validation_error"

        # 2. 并发首次请求同一缩略图：单飞锁保证仅解码缩放一次并全部返回有效 WebP
        render_calls = 0
        render_lock = threading.Lock()
        real_render = variants_module.render_thumbnail_webp

        def _counting_render(raw: bytes, *, width: int) -> bytes:
            nonlocal render_calls
            with render_lock:
                render_calls += 1
            return real_render(raw, width=width)

        monkeypatch.setattr(variants_module, "render_thumbnail_webp", _counting_render)
        barrier = threading.Barrier(6)

        def _fetch_thumb() -> tuple[int, str, bytes]:
            barrier.wait()
            res = client.get(f"/api/objects/{large_item.stored_object.id}/content?w=480")
            return res.status_code, res.headers["content-type"], res.content

        with ThreadPoolExecutor(max_workers=6) as executor:
            outcomes = [future.result() for future in [executor.submit(_fetch_thumb) for _ in range(6)]]

        assert render_calls == 1
        for status_code, content_type, body in outcomes:
            assert status_code == 200
            assert content_type == "image/webp"
            with Image.open(io.BytesIO(body)) as decoded:
                assert decoded.format == "WEBP"
                assert decoded.size == (480, 720)

        # 3. 已落盘缓存后，二次请求零解码直接命中
        def _fail_if_rerendered(raw: bytes, *, width: int) -> bytes:
            raise AssertionError("cached thumbnail should not trigger re-rendering")

        monkeypatch.setattr(variants_module, "render_thumbnail_webp", _fail_if_rerendered)
        cached_res = client.get(f"/api/objects/{large_item.stored_object.id}/content?w=480")
        assert cached_res.status_code == 200
        assert cached_res.headers["content-type"] == "image/webp"
        assert cached_res.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert cached_res.headers["x-content-type-options"] == "nosniff"
        monkeypatch.undo()

        # 4. 原图小于请求宽度时不得放大，仅转码 WebP
        small_res = client.get(f"/api/objects/{small_item.stored_object.id}/content?w=480")
        assert small_res.status_code == 200
        assert small_res.headers["content-type"] == "image/webp"
        with Image.open(io.BytesIO(small_res.content)) as decoded_small:
            assert decoded_small.size == (120, 90)


def test_object_content_thumbnail_redirects_width_for_cloud_url_builder(
    db_session: Session,
) -> None:
    store = InMemoryObjectStore(
        url_builder=lambda key, expires, width=None: (
            f"https://cdn.example.invalid/{key}?exp={expires}"
            + (f"&x-oss-process=image/resize,w_{width}/format,webp" if width is not None else "")
        )
    )
    configure_object_store(store)
    ingested = ImageIngestService(db_session, store).ingest(_encode_image("PNG", size=(800, 600)))
    db_session.commit()

    with _build_api_client(db_session) as client:
        thumb_res = client.get(
            f"/api/objects/{ingested.stored_object.id}/content?w=480",
            follow_redirects=False,
        )
        assert thumb_res.status_code == 307
        assert "x-oss-process=image/resize,w_480/format,webp" in thumb_res.headers["location"]

        orig_res = client.get(
            f"/api/objects/{ingested.stored_object.id}/content",
            follow_redirects=False,
        )
        assert orig_res.status_code == 307
        assert "x-oss-process" not in orig_res.headers["location"]


def test_gc_ignores_live_thumbnail_variants_and_cleans_orphan_variants(
    db_session: Session,
    isolated_object_store: LocalObjectStore,
) -> None:
    from backend.storage.variants import image_variant_key

    project = ComicProject(title="Variant GC Test")
    prop = ProjectProp(project=project, prop_key="watch-gc", name="Watch")
    db_session.add_all([project, prop])
    db_session.flush()

    ingest = ImageIngestService(db_session, isolated_object_store)
    live_img = ingest.ingest(_encode_image("PNG", color=(10, 20, 30), size=(640, 640)))
    orphan_img = ingest.ingest(_encode_image("PNG", color=(40, 50, 60), size=(640, 640)))
    db_session.add(
        VisualAsset(
            project_id=project.id,
            entity_type=VisualEntityType.PROP,
            prop_id=prop.id,
            role=VisualAssetRole.PROP_REFERENCE,
            object_id=live_img.stored_object.id,
            sha256=live_img.sha256,
            status=ApprovalStatus.APPROVED,
            source=VisualAssetSource.UPLOAD,
        )
    )
    old_ts = utc_now() - timedelta(hours=48)
    live_img.stored_object.created_at = old_ts
    orphan_img.stored_object.created_at = old_ts
    db_session.commit()

    # 为存活对象和待回收对象各生成一份缩略图，再放入一份已无原图的残留缩略图
    with _build_api_client(db_session) as client:
        assert client.get(f"/api/objects/{live_img.stored_object.id}/content?w=160").status_code == 200
        assert client.get(f"/api/objects/{orphan_img.stored_object.id}/content?w=480").status_code == 200

    live_variant = image_variant_key(live_img.sha256, 160)
    orphan_variant = image_variant_key(orphan_img.sha256, 480)
    dangling_variant = image_variant_key("a" * 64, 160)
    isolated_object_store.put(dangling_variant, b"stale-webp", content_type="image/webp")

    # dry_run：存活对象的缩略图不误报孤儿，无主衍生图报告在 orphan_blobs 中
    dry = collect_unreferenced_objects(db_session, isolated_object_store, min_age_hours=24.0, dry_run=True)
    assert live_variant not in dry.orphan_blobs
    assert orphan_variant not in dry.orphan_blobs
    assert dangling_variant in dry.orphan_blobs

    # 正式回收：删过期原图时连带清理 orphan_variant，同时清理 dangling_variant，保留 live_variant
    result = collect_unreferenced_objects(db_session, isolated_object_store, min_age_hours=24.0, dry_run=False)
    assert result.deleted_objects == [orphan_img.stored_object.key]
    assert live_variant not in result.orphan_blobs
    assert dangling_variant not in result.orphan_blobs
    assert isolated_object_store.exists(live_variant) is True
    assert isolated_object_store.exists(orphan_variant) is False
    assert isolated_object_store.exists(dangling_variant) is False
