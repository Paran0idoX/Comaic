"""确认互斥与候选重选的离线回归：使用临时数据库、图片和模拟 Provider。"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import backend.services.references.generation_service as runtime_module
from backend.api.references import reference_task_response
from backend.db.base import Base
from backend.models.comic import ComicProject, OutfitVariant, ProjectProp, VisualAsset
from backend.models.enums import (
    ApprovalStatus,
    ReferenceSourceMode,
    VisualAssetRole,
    VisualAssetSource,
    VisualEntityType,
)
from backend.repositories.visual_settings_repository import VisualSettingsRepository
from backend.services.references.selection import ReferenceSelectionService
from backend.storage import get_object_store
from backend.storage.ingest import ImageIngestService
from backend.tests.test_reference_generation_service import (
    FakeRenderer,
    _png_bytes,
    reference_fixture,
)
from backend.tests.test_reference_image_service import _selection, _task, catalog_fixture


def upload(
    fixture,
    role,
    *,
    category=VisualEntityType.CHARACTER,
    character_id=None,
    scene_id=None,
    prop_id=None,
    outfit_id=None,
    approve=False,
):
    """所有来源共用现有素材入口，默认创建人物原图。"""
    resolved_char = (
        character_id or fixture["character"].id
        if category == VisualEntityType.CHARACTER
        else None
    )
    return fixture["assets"].upload_asset(
        project_id=fixture["project"].id,
        entity_type=category,
        character_id=resolved_char,
        scene_id=scene_id,
        prop_id=prop_id,
        outfit_variant_id=outfit_id,
        role=role,
        content=_png_bytes(),
        approve=approve,
    )


@pytest.mark.parametrize(
    "role",
    [
        VisualAssetRole.IDENTITY_FACE,
        VisualAssetRole.IDENTITY_FULL_BODY,
        VisualAssetRole.IDENTITY_SIDE,
        VisualAssetRole.IDENTITY_BACK,
    ],
)
def test_character_each_view_replaces_only_its_own_confirmed_image(
    catalog_fixture, role
):
    fixture = catalog_fixture
    images = [
        upload(fixture, view, approve=True)
        for view in (
            VisualAssetRole.IDENTITY_FACE,
            VisualAssetRole.IDENTITY_FULL_BODY,
            VisualAssetRole.IDENTITY_SIDE,
            VisualAssetRole.IDENTITY_BACK,
        )
    ]
    old = next(image for image in images if image.role == role)
    candidate = upload(fixture, role)
    assert old.status == ApprovalStatus.APPROVED
    fixture["assets"].set_asset_status(
        asset_id=candidate.id, status=ApprovalStatus.APPROVED
    )
    assert candidate.status == ApprovalStatus.APPROVED
    assert old.status == ApprovalStatus.DRAFT and old.approved_at is None
    assert all(
        image.status == ApprovalStatus.APPROVED for image in images if image is not old
    )
    fixture["assets"].set_asset_status(asset_id=old.id, status=ApprovalStatus.APPROVED)
    assert candidate.status == ApprovalStatus.DRAFT and old.status == ApprovalStatus.APPROVED
    assert old.object_id and old.version < candidate.version


@pytest.mark.parametrize(
    "role",
    [
        VisualAssetRole.IDENTITY_FULL_BODY,
        VisualAssetRole.IDENTITY_SIDE,
        VisualAssetRole.IDENTITY_BACK,
    ],
)
def test_body_views_keep_general_and_different_outfits_independent(
    catalog_fixture, role
):
    fixture = catalog_fixture
    outfits = [
        OutfitVariant(
            project_id=fixture["project"].id,
            character_id=fixture["character"].id,
            key=f"look-{i}",
            name=f"Look {i}",
            version=1,
        )
        for i in range(2)
    ]
    fixture["session"].add_all(outfits)
    fixture["session"].commit()
    general = upload(fixture, role, approve=True)
    first = upload(fixture, role, outfit_id=outfits[0].id, approve=True)
    second = upload(fixture, role, outfit_id=outfits[1].id, approve=True)
    replacement = upload(fixture, role, outfit_id=outfits[0].id, approve=True)
    assert first.status == ApprovalStatus.DRAFT
    assert all(
        image.status == ApprovalStatus.APPROVED
        for image in (general, second, replacement)
    )
    faces = [
        upload(fixture, VisualAssetRole.IDENTITY_FACE, outfit_id=outfit.id, approve=True)
        for outfit in outfits
    ]
    assert faces[0].status == ApprovalStatus.DRAFT and faces[1].status == ApprovalStatus.APPROVED


@pytest.mark.parametrize(
    "category,role",
    [
        (VisualEntityType.SCENE, VisualAssetRole.SCENE_MASTER),
        (VisualEntityType.PROP, VisualAssetRole.PROP_REFERENCE),
    ],
)
def test_scene_and_prop_replacement_is_project_and_owner_scoped(
    catalog_fixture, category, role
):
    fixture = catalog_fixture
    if category == VisualEntityType.SCENE:
        owners = [
            fixture["assets"].create_scene(
                project_id=fixture["project"].id,
                name=f"Owner {i}",
                environment_details=f"Hall {i}",
            )
            for i in range(2)
        ]
        fk = lambda item: {"scene_id": item.id}
    else:
        owners = [
            fixture["assets"].create_prop(
                project_id=fixture["project"].id,
                name=f"Owner {i}",
                description=f"Prop {i}",
            )
            for i in range(2)
        ]
        fk = lambda item: {"prop_id": item.id}

    old = upload(fixture, role, category=category, **fk(owners[0]), approve=True)
    other = upload(fixture, role, category=category, **fk(owners[1]), approve=True)
    replacement = upload(fixture, role, category=category, **fk(owners[0]))
    foreign_project = ComicProject(title="Foreign")
    fixture["session"].add(foreign_project)
    fixture["session"].commit()
    foreign_owner = (
        fixture["assets"].create_scene(
            project_id=foreign_project.id, name="Foreign owner"
        )
        if category == VisualEntityType.SCENE
        else fixture["assets"].create_prop(
            project_id=foreign_project.id, name="Foreign owner"
        )
    )
    foreign = fixture["assets"].upload_asset(
        project_id=foreign_project.id,
        entity_type=category,
        **fk(foreign_owner),
        role=role,
        content=_png_bytes(),
        approve=True,
    )
    fixture["assets"].set_asset_status(
        asset_id=replacement.id, status=ApprovalStatus.APPROVED
    )
    assert old.status == ApprovalStatus.DRAFT
    assert all(
        image.status == ApprovalStatus.APPROVED
        for image in (other, foreign, replacement)
    )


@pytest.mark.parametrize(
    "category,role",
    [
        (VisualEntityType.CHARACTER, VisualAssetRole.IDENTITY_FACE),
        (VisualEntityType.SCENE, VisualAssetRole.SCENE_MASTER),
        (VisualEntityType.PROP, VisualAssetRole.PROP_REFERENCE),
    ],
)
def test_generated_candidates_can_be_reselected_without_duplicate_assets(
    catalog_fixture, monkeypatch, category, role
):
    fixture = catalog_fixture
    if category == VisualEntityType.CHARACTER:
        owner = None
        sel_kwargs = {"character_id": fixture["character"].id}
    elif category == VisualEntityType.SCENE:
        owner = fixture["assets"].create_scene(
            project_id=fixture["project"].id,
            name="Generated scene",
            environment_details="brick wall",
        )
        sel_kwargs = {"scene_id": owner.id}
    else:
        owner = fixture["assets"].create_prop(
            project_id=fixture["project"].id,
            name="Generated prop",
            description="brass watch",
        )
        sel_kwargs = {"prop_id": owner.id}

    task = _task(
        fixture,
        **_selection(
            fixture,
            (role,),
            entity_type=category,
            source_mode=ReferenceSourceMode.NONE,
            **sel_kwargs,
        ),
    )
    monkeypatch.setattr(
        runtime_module, "backend_for_preset", lambda *args, **kwargs: FakeRenderer()
    )
    task = asyncio.run(fixture["service"].run_task(task.id))
    first, second = [run.images[0] for run in task.runs]
    original = fixture["service"].approve_image(first.id)
    replacement = fixture["service"].approve_image(second.id)
    assert original.status == ApprovalStatus.DRAFT and replacement.status == ApprovalStatus.APPROVED
    responses = reference_task_response(task).candidates
    assert responses[0].roles[role.value].images[0].promoted_asset_status == ApprovalStatus.DRAFT
    assert task.runs[0].review_status == ApprovalStatus.DRAFT
    assert fixture["service"].approve_image(first.id).id == original.id
    assert replacement.status == ApprovalStatus.DRAFT and original.status == ApprovalStatus.APPROVED
    approved_at = original.approved_at
    assert fixture["service"].approve_image(first.id).approved_at == approved_at
    assert len(fixture["assets"].list_assets(project_id=fixture["project"].id)) == 2
    if owner is not None:
        key = owner.scene_key if category == VisualEntityType.SCENE else owner.prop_key
        selected_dict = {
            "id": original.id,
            "role": role.value,
            "version": original.version,
            "scene_id": owner.id if category == VisualEntityType.SCENE else None,
            "prop_id": owner.id if category == VisualEntityType.PROP else None,
        }
        snapshot = {
            "scene": {
                "scene_id": owner.id,
                "scene_key": key,
                "assets": [selected_dict] if category == VisualEntityType.SCENE else [],
            },
            "prop_catalog": [
                {
                    "key": key,
                    "id": owner.id,
                    "assets": [selected_dict] if category == VisualEntityType.PROP else [],
                }
            ],
        }
        plan = ReferenceSelectionService.select(
            snapshot=snapshot,
            shot_plan={
                "scene": {
                    "background_visible": True,
                    "visible_prop_keys": [key] if category == VisualEntityType.PROP else [],
                }
            },
        )
        assert original.id in [item["asset_id"] for item in plan["items"]]


def test_failed_confirmation_rolls_back_old_and_new_states(
    catalog_fixture, monkeypatch
):
    fixture = catalog_fixture
    old = upload(fixture, VisualAssetRole.IDENTITY_FACE, approve=True)
    task = _task(
        fixture,
        **_selection(
            fixture,
            (VisualAssetRole.IDENTITY_FACE,),
            source_mode=ReferenceSourceMode.NONE,
        ),
    )
    monkeypatch.setattr(
        runtime_module, "backend_for_preset", lambda *args, **kwargs: FakeRenderer()
    )
    task = asyncio.run(fixture["service"].run_task(task.id))
    image = task.runs[0].images[0]
    monkeypatch.setattr(
        fixture["session"],
        "commit",
        lambda: (_ for _ in ()).throw(RuntimeError("commit failed")),
    )
    with pytest.raises(RuntimeError, match="commit failed"):
        fixture["service"].approve_image(image.id)
    assert old.status == ApprovalStatus.APPROVED and image.promoted_asset_id is None
    assert len(fixture["assets"].list_assets(project_id=fixture["project"].id)) == 1


def test_concurrent_confirmation_keeps_exactly_one_approved_slot(tmp_path):
    """SQLite 写事务串行替换同槽图，两个同时成功的请求也不能留下多张确认图。"""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'approval.sqlite3'}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    with sessions() as session:
        project = ComicProject(title="Concurrent approval")
        session.add(project)
        session.flush()
        prop = ProjectProp(project_id=project.id, prop_key="clock", name="Clock")
        session.add(prop)
        session.flush()
        ingested = ImageIngestService(session, get_object_store()).ingest(_png_bytes())
        assets = [
            VisualAsset(
                project_id=project.id,
                entity_type=VisualEntityType.PROP,
                prop_id=prop.id,
                role=VisualAssetRole.PROP_REFERENCE,
                object_id=ingested.stored_object.id,
                sha256=ingested.sha256,
                version=i + 1,
                status=ApprovalStatus.DRAFT,
                source=VisualAssetSource.UPLOAD,
            )
            for i in range(2)
        ]
        session.add_all(assets)
        session.commit()
        ids = [asset.id for asset in assets]
    barrier = Barrier(2)

    def approve(asset_id):
        with sessions() as session:
            repo = VisualSettingsRepository(session)
            asset = repo.get_asset(asset_id)
            barrier.wait(timeout=10)
            repo.set_asset_approval_status(asset, ApprovalStatus.APPROVED)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(approve, ids))
        with sessions() as session:
            assert (
                len(
                    list(
                        session.scalars(
                            select(VisualAsset).where(
                                VisualAsset.status == ApprovalStatus.APPROVED
                            )
                        )
                    )
                )
                == 1
            )
    finally:
        engine.dispose()
