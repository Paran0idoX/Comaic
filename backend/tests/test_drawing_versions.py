"""绘制版归属、手改保留、真实路由和跨版共享剧本的不变量。"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.db.session import get_session
from backend.i18n.errors import AppError
from backend.jobs.repository import JobRepository
from backend.main import app
from backend.models.comic import (
    ComicImage,
    ComicPage,
    OutfitVariant,
    ProjectScene,
    VisualAsset,
)
from backend.models.enums import DecisionState, JobKind, JobLane
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.drawing_repository import DrawingRepository
from backend.services.drawing_service import DrawingService, apply_style
from backend.tests.test_image_spec_service import _seed_project, _session


@pytest.fixture
def studio():
    session = _session()
    script, pages = _seed_project(session)
    repo = DrawingRepository(session)
    first = repo.create(script.id, name="A", source_id=None, style_text=None)
    second = repo.create(
        script.id, name="B", source_id=first.id, style_text="  ink and wash  "
    )
    try:
        yield session, script, pages, repo, first, second
    finally:
        session.close()
        session.get_bind().dispose()


def test_drawing_copy_keeps_only_clothing_and_scene_and_scopes_changes(studio):
    db, script, _, repo, a, b = studio
    assert [item.id for item in ComicRepository(db).list_projects()] == [
        script.project_id
    ]
    service = DrawingService(repo)
    assert a.style_text is None
    for model in (OutfitVariant, ProjectScene):
        row_a = db.scalar(select(model).where(model.project_id == a.render_project_id))
        row_b = db.scalar(select(model).where(model.project_id == b.render_project_id))
        assert row_a.name == row_b.name and row_a.id != row_b.id
        row_b.name = "alternate"
        db.commit()
        assert row_a.name != row_b.name
    assert not db.scalar(
        select(VisualAsset).where(VisualAsset.project_id == b.render_project_id)
    )
    assert (
        apply_style(apply_style("test", b.style_text), b.style_text).count(
            "ink and wash"
        )
        == 1
    )
    previous, style = b.revision, b.style_revision
    service.change(b.id, revision=previous, name="B", style_text="   ")
    assert b.style_revision == style + 1 and b.style_text is None
    assert a.style_text is None and a.style_revision == style
    with pytest.raises(AppError) as stale:
        service.change(b.id, revision=previous, name="obsolete", style_text="pencil")
    assert stale.value.status_code == 409


def test_shared_rewrite_review_reorder_and_selection_conflicts(studio):
    db, script, source, repo, a, b = studio
    comic = ComicRepository(db)
    obj = db.scalar(select(VisualAsset)).object_id
    pages = []
    for version in (a, b):
        page = comic.list_script_pages(version.render_script_id)[0]
        candidate = ComicImage(page=page, object_id=obj, seed=31)
        db.add(candidate)
        db.commit()
        comic.select_image(
            page.id, candidate.id, expected_revision=page.selection_revision
        )
        pages.append(page)
    old = [p.selected_image_id for p in pages]
    old_revision = pages[0].selection_revision
    source[0].visual_description = "Tighten the last screw"
    db.commit()
    assert [p.selected_image_id for p in pages] == old
    assert all(p.visual_description == source[0].visual_description for p in pages)
    links = [
        next(row for row in repo.pages(v.id) if row.page_id == source[0].id)
        for v in (a, b)
    ]
    assert all(link.needs_review for link in links)
    with pytest.raises(AppError):
        comic.select_image(pages[0].id, old[0], expected_revision=old_revision)
    comic.select_image(
        pages[0].id, old[0], expected_revision=pages[0].selection_revision
    )
    assert not links[0].needs_review and links[1].needs_review
    assert source[0].id in comic.pages_with_generation_history(script.id)
    counts = comic.get_script_summary_stats([script.id])[script.id]
    assert counts["generated_image_count"] == 2 and counts["selected_image_count"] == 1
    source[0].page_no = 50
    db.flush()
    source[1].page_no = 1
    db.flush()
    source[0].page_no = 2
    db.commit()
    assert [p.page_no for p in pages] == [2, 2]
    assert [p.selected_image_id for p in pages] == old
    assert not links[0].needs_review and links[1].needs_review
    comic.clear_page_script_by_id(source[0].id)
    assert [p.selected_image_id for p in pages] == old
    assert all(link.needs_review for link in links)
    assert all(db.get(ComicPage, link.render_page_id).images for link in links)


def test_app_rejects_unscoped_cross_version_and_obsolete_requests(studio):
    db, script, _, repo, a, b = studio
    app.dependency_overrides[get_session] = lambda: db
    try:
        client = TestClient(app)
        base = f"/api/image-generation/scripts/{a.render_script_id}"
        scope = {"drawing_version_id": a.id}
        assert client.get(base + "/pages").status_code == 422
        assert (
            client.get(base + "/pages", params={"drawing_version_id": b.id}).status_code
            == 409
        )
        pages = client.get(base + "/pages", params=scope).json()["items"]
        assert len(pages) == 2
        assert client.post(base + "/continue", params=scope, json={}).status_code == 404
        assert (
            client.post(
                base + "/generate", params=scope, json={"tool_preset_id": 1}
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/image-specs/scripts/{a.render_script_id}/compile",
                params=scope,
                json={"overwrite_manual": True, "page_ids": [pages[0]["page_id"]]},
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/scripts/{script.id}/review", json={"page_nos": [1]}
            ).status_code
            == 422
        )
        assert client.delete(f"/api/scripts/{a.render_script_id}").status_code == 409
        assert client.get(f"/api/scripts/{script.id}/drawing-impact").json() == []
        job = JobRepository(db).create_job(
            kind=JobKind.IMAGE_GENERATION,
            lane=JobLane.RENDER,
            project_id=b.render_project_id,
            target_type="generation_task",
            target_id=2,
        )
        result = client.get(
            "/api/jobs", params={"project_id": script.project_id}
        ).json()["items"][0]
        assert result["id"] == job.id and result["drawing_version_id"] == b.id
        assert (
            result["project_id"] == script.project_id
            and result["script_id"] == script.id
        )
    finally:
        app.dependency_overrides.pop(get_session)
        client.close()


def test_author_decisions_freeze_on_outline_confirmation(studio):
    db, script, *_ = studio
    repo = ComicRepository(db)
    thread = script.outline_version.session_id
    for state in DecisionState:
        repo.edit_decision(
            session_id=thread,
            state=state,
            revision=None,
            content=state.value,
            message_id=None,
            decision_id=None,
        )
    draft = repo.create_outline_version(
        project_id=script.project_id, content="draft", session_id=thread
    )
    repo.save_outline_target(draft.id, 10)
    final = repo.confirm_outline_version(draft.id)
    assert final.target_pages == 10
    assert [item["content"] for item in final.author_decisions] == ["accepted"]
    selected = final.author_decisions[0]
    repo.edit_decision(
        session_id=thread,
        state=DecisionState.DISCARDED,
        revision=selected["revision"],
        content="accepted",
        message_id=None,
        decision_id=selected["id"],
    )
    assert not repo.accepted_decisions(thread)
    assert final.author_decisions[0]["content"] == "accepted"
    with pytest.raises(AppError):
        repo.save_outline_target(final.id, 12)


def test_explicit_reference_reuse_is_unapproved_and_version_local(studio):
    from backend.models.comic import ProjectCharacter
    from backend.models.enums import ApprovalStatus

    db, script, _, repo, a, b = studio
    source = db.scalar(select(VisualAsset).where(VisualAsset.scene_id.is_not(None)))
    scene = db.scalar(
        select(ProjectScene).where(ProjectScene.project_id == a.render_project_id)
    )
    source.project_id, source.scene_id = a.render_project_id, scene.id
    db.commit()
    client = TestClient(app)
    app.dependency_overrides[get_session] = lambda: db
    try:
        route = f"/api/drawing-versions/{b.id}/references"
        options = client.get(route, params={"source_id": a.id}).json()
        assert [row["id"] for row in options] == [source.id]
        data = {"source_id": a.id, "asset_ids": [source.id]}
        assert client.post(route, json=data).status_code == 204
        assert client.post(route, json=data).status_code == 409
        target = db.scalar(
            select(VisualAsset).where(VisualAsset.project_id == b.render_project_id)
        )
        assert target.object_id == source.object_id and target.id != source.id
        assert (
            target.scene_id != source.scene_id and target.status == ApprovalStatus.DRAFT
        )
        assert source.status == ApprovalStatus.APPROVED
        char = db.scalar(
            select(ProjectCharacter).where(
                ProjectCharacter.project_id == b.render_project_id
            )
        )
        path = f"/api/visual-settings/characters/{char.id}/appearance"
        payload = {
            "expected_updated_at": char.updated_at.isoformat(),
            "appearance": "Blue sleeves",
        }
        assert (
            client.patch(
                path, params={"drawing_version_id": a.id}, json=payload
            ).status_code
            == 409
        )
        response = client.patch(path, params={"drawing_version_id": b.id}, json=payload)
        assert response.status_code == 200
        assert response.json()["appearance"] == "Blue sleeves"
        assert (
            client.patch(
                path, params={"drawing_version_id": b.id}, json=payload
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/api/outline/sessions", json={"project_id": b.render_project_id}
            ).status_code
            == 409
        )
    finally:
        client.close()
        app.dependency_overrides.pop(get_session)


def test_confirm_plan_syncs_derived_outfits_without_overwriting_manual_clears(studio):
    from backend.models.comic import ScriptSection, ScriptSectionCharacter
    from backend.services.script_plan_service import ScriptPlanService

    db, script, source_pages, _repo, a, _b = studio
    # 模拟规划落库时源剧本与绘制版 A 均尚未绑定造型。
    source_section = db.scalar(
        select(ScriptSection).where(ScriptSection.script_id == script.id)
    )
    render_section = db.scalar(
        select(ScriptSection).where(ScriptSection.script_id == a.render_script_id)
    )
    for sec in (source_section, render_section):
        for sc in sec.characters:
            sc.outfit_variant_id = None
    db.commit()

    # 确认分段规划派生造型并绑定到源剧本，绘制版 A 应自动同步承接对应造型绑定。
    ScriptPlanService(ComicRepository(db)).confirm_plan(script_id=script.id)
    render_bindings = list(
        db.scalars(
            select(ScriptSectionCharacter).where(
                ScriptSectionCharacter.section_id == render_section.id
            )
        )
    )
    assert render_bindings and all(
        row.outfit_variant_id is not None for row in render_bindings
    )
    render_outfit = db.get(OutfitVariant, render_bindings[0].outfit_variant_id)
    assert render_outfit is not None and render_outfit.project_id == a.render_project_id

    # 若用户在绘制版 A 手动清空造型绑定，后续共享改稿不得把源剧本绑定重新写回。
    render_bindings[0].outfit_variant_id = None
    db.commit()
    source_pages[0].dialogue = "Edited shared dialogue"
    db.commit()
    db.refresh(render_bindings[0])
    assert render_bindings[0].outfit_variant_id is None
