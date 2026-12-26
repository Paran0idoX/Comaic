"""绘制版与共享剧本之间的关系。绘制端只能读投影，写作端只维护源页。"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from sqlalchemy import event, inspect, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from backend.i18n.errors import AppError
from backend.models.comic import (
    ComicPage,
    ComicProject,
    ComicScript,
    DrawingVersion,
    OutfitVariant,
    ProjectCharacter,
    ProjectProp,
    ProjectScene,
    ScriptSection,
    ScriptSectionCharacter,
    VersionPage,
    VersionSection,
    VisualAsset,
    ImageSpec,
    ImageSpecCompilation,
    ComicImage,
    ReferenceImage,
    ReferenceGenerationTask,
    GenerationRun,
    GenerationTask,
    ConsistencyEvaluationTask,
    ConsistencyEvaluationTrack,
)
from backend.models.enums import ApprovalStatus, ComicPageStatus
from backend.utils.json_utils import canonical_hash


def _copy_columns(source: Any, dest: Any, *, skip: tuple[str, ...] = ()) -> None:
    """关系由调用方按稳定身份重建，绝不把源版的外键或对象引用写到新版本。"""
    for col in source.__table__.columns:
        if (
            col.primary_key
            or col.foreign_keys
            or col.name in ("created_at", "updated_at", *skip)
        ):
            continue
        setattr(dest, col.name, deepcopy(getattr(source, col.name)))


def _conflict() -> AppError:
    return AppError("drawing.conflict", status_code=409)


class DrawingRepository:
    def __init__(self, session: Session):
        self.session = session

    def get(self, version_id: int) -> DrawingVersion:
        version = self.session.get(DrawingVersion, version_id)
        if version is None:
            raise AppError("drawing.scope", status_code=404)
        return version

    def for_render(
        self, *, project_id: int | None = None, script_id: int | None = None
    ):
        key = (
            DrawingVersion.render_script_id == script_id
            if script_id is not None
            else DrawingVersion.render_project_id == project_id
        )
        return self.session.scalar(select(DrawingVersion).where(key))

    def owns(self, version: DrawingVersion, route: str, keys: dict[str, int]) -> bool:
        """以数据库中的真实父对象校验每一个路径主键，不能用当前页面的版本替代资源的归属。"""
        project, script = version.render_project_id, version.render_script_id
        models = {
            "scene_id": ProjectScene,
            "prop_id": ProjectProp,
            "asset_id": VisualAsset,
            "outfit_id": OutfitVariant,
            "character_id": ProjectCharacter,
            "page_id": ComicPage,
            "section_character_id": ScriptSectionCharacter,
            "batch_task_id": GenerationTask,
            "run_id": GenerationRun,
            "spec_id": ImageSpec,
            "compilation_id": ImageSpecCompilation,
            "track_id": ConsistencyEvaluationTrack,
            "task_id": ReferenceGenerationTask
            if "/references/" in route
            else ConsistencyEvaluationTask,
            "image_id": ReferenceImage if "/references/" in route else ComicImage,
        }
        for key, value in keys.items():
            if key in ("project_id", "script_id"):
                if int(value) != (project if key == "project_id" else script):
                    return False
                continue
            model = models.get(key)
            if not model:
                return False
            item = self.session.get(model, value)
            if not item:
                return False
            if isinstance(item, ReferenceImage):
                item = item.run.task
            elif isinstance(item, (ImageSpec, ComicImage, GenerationRun)):
                item = self.session.get(ComicPage, item.page_id)
            elif isinstance(item, ScriptSectionCharacter):
                item = item.section
            elif isinstance(item, ConsistencyEvaluationTrack):
                item = item.task
            if (
                getattr(item, "script_id", script) != script
                or getattr(item, "project_id", project) != project
            ):
                return False
        return bool(keys)

    def authoring_only(self, keys: dict) -> None:
        """内部绘制输入不得通过项目管理或写作接口修改。"""
        project = keys.get("project_id")
        if "character_id" in keys:
            character = self.session.get(ProjectCharacter, keys["character_id"])
            project = character.project_id if character else project
        script = keys.get("script_id")
        if "page_id" in keys:
            page = self.session.get(ComicPage, keys["page_id"])
            script = page.script_id if page else None
        if (script and self.for_render(script_id=script)) or (
            project and self.for_render(project_id=project)
        ):
            raise AppError("drawing.scope", status_code=409)

    def list(self, script_id: int) -> list[DrawingVersion]:
        return list(
            self.session.scalars(
                select(DrawingVersion)
                .where(
                    DrawingVersion.script_id == script_id,
                )
                .order_by(DrawingVersion.id)
            )
        )

    def create(
        self,
        script_id: int,
        *,
        name: str,
        style_text: str | None,
        source_id: int | None,
        commit: bool = True,
    ) -> DrawingVersion:
        script = self.session.get(ComicScript, script_id)
        if not script or self.for_render(script_id=script_id):
            raise AppError("drawing.scope", status_code=404)
        source = self.get(source_id) if source_id is not None else None
        if (source and source.script_id != script_id) or (
            not source and self.list(script_id)
        ):
            raise _conflict()
        # 视觉实体、缓存、任务、素材沿用同一套外键约束。内部项目不含会话或大纲。
        project = ComicProject(title=name)
        target = ComicScript(
            project=project, title=script.title, total_pages=script.total_pages
        )
        self.session.add_all([project, target])
        self.session.flush()
        version = DrawingVersion(
            script_id=script.id,
            render_project_id=project.id,
            render_script_id=target.id,
            name=name,
            style_text=style_text,
        )
        self.session.add(version)
        try:
            self.session.flush()
            self.sync(version, source=source)
            if commit:
                self.session.commit()
            return version
        except IntegrityError as exc:
            self.session.rollback()
            raise _conflict() from exc

    def change(
        self, version_id: int, revision: int, name: str, style: str | None
    ) -> DrawingVersion:
        current = self.get(version_id)
        changed_style = current.style_text != style
        if current.revision != revision:
            raise _conflict()
        if not changed_style and current.name == name:
            return current
        try:
            result = self.session.execute(
                update(DrawingVersion)
                .where(
                    DrawingVersion.id == version_id,
                    DrawingVersion.revision == revision,
                )
                .values(
                    name=name,
                    style_text=style,
                    revision=revision + 1,
                    style_revision=DrawingVersion.style_revision + int(changed_style),
                )
            )
            if result.rowcount != 1:
                raise _conflict()
            self.session.commit()
            self.session.refresh(current)
            return current
        except IntegrityError as exc:
            self.session.rollback()
            raise _conflict() from exc

    def pages(self, version_id: int) -> list[VersionPage]:
        return list(
            self.session.scalars(
                select(VersionPage).where(VersionPage.version_id == version_id)
            )
        )

    def delete_projections(self, script_ids: list[int]) -> None:
        for project in self.session.scalars(
            select(ComicProject)
            .join(
                DrawingVersion,
                DrawingVersion.render_project_id == ComicProject.id,
            )
            .where(DrawingVersion.script_id.in_(script_ids))
        ):
            self.session.delete(project)
        self.session.flush()

    def update_appearance(self, character_id, expected_updated_at, appearance):
        result = self.session.execute(
            update(ProjectCharacter)
            .where(
                ProjectCharacter.id == character_id,
                ProjectCharacter.updated_at == expected_updated_at,
            )
            .values(appearance=appearance)
        )
        if result.rowcount != 1:
            self.session.rollback()
            raise _conflict()
        self.session.commit()
        return self.session.get(ProjectCharacter, character_id)

    def reuse_candidates(self, version_id: int, source_id: int):
        """只列出同一剧本且能按稳定标识匹配目标的已确认素材。"""
        from backend.repositories.visual_settings_repository import (
            VisualSettingsRepository,
        )

        target = self.get(version_id)
        source = self.get(source_id)
        if source.script_id != target.script_id or target.id == source.id:
            raise _conflict()
        visual = VisualSettingsRepository(self.session)
        used = {
            row.derived_from_asset_id
            for row in visual.list_assets(project_id=target.render_project_id)
            if row.status != ApprovalStatus.ARCHIVED
        }
        for asset in visual.list_assets(
            project_id=source.render_project_id, status=ApprovalStatus.APPROVED
        ):
            if asset.id in used:
                continue
            for model, field, key in (
                (ProjectCharacter, "character_id", "character_key"),
                (ProjectScene, "scene_id", "scene_key"),
                (ProjectProp, "prop_id", "prop_key"),
            ):
                identity = getattr(asset, field)
                if identity is None:
                    continue
                original = self.session.get(model, identity)
                owner = self.session.scalar(
                    select(model).where(
                        model.project_id == target.render_project_id,
                        getattr(model, key) == getattr(original, key),
                    )
                )
                if not owner:
                    continue
                outfit_id = None
                if asset.outfit_variant_id:
                    old = self.session.get(OutfitVariant, asset.outfit_variant_id)
                    outfit_id = self.session.scalar(
                        select(OutfitVariant.id).where(
                            OutfitVariant.character_id == owner.id,
                            OutfitVariant.project_id == target.render_project_id,
                            OutfitVariant.key == old.key,
                            OutfitVariant.version == old.version,
                        )
                    )
                    if outfit_id is None:
                        continue
                slot = dict(
                    project_id=target.render_project_id,
                    entity_type=asset.entity_type,
                    role=asset.role,
                    **{field: owner.id},
                )
                yield asset, slot, owner.name, outfit_id
                break

    def reuse_assets(self, version_id, source_id, asset_ids):
        from backend.repositories.visual_settings_repository import (
            VisualSettingsRepository,
        )

        visual = VisualSettingsRepository(self.session)
        matches = {
            row[0].id: row for row in self.reuse_candidates(version_id, source_id)
        }
        if not set(asset_ids).issubset(matches) or len(set(asset_ids)) != len(
            asset_ids
        ):
            raise _conflict()
        try:
            for asset_id in asset_ids:
                item, slot, _, outfit_id = matches[asset_id]
                visual.create_asset(
                    **slot,
                    version=visual.next_asset_version(**slot),
                    object_id=item.object_id,
                    mime_type=item.mime_type,
                    width=item.width,
                    height=item.height,
                    sha256=item.sha256,
                    source=item.source,
                    derived_from_asset_id=item.id,
                    outfit_variant_id=outfit_id,
                    status=ApprovalStatus.DRAFT,
                    commit=False,
                )
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise _conflict() from exc

    def _visuals(
        self, version: DrawingVersion, original: int, source: DrawingVersion | None
    ):
        """复制视觉起点。后续同步只补充新增实体，保持作者在版本内改过的造型。"""

        def rows(model, pid):
            return self.session.scalars(
                select(model).where(model.project_id == pid)
            ).all()

        template_id = source.render_project_id if source else original
        target_id = version.render_project_id
        maps: dict[Any, dict[int, Any]] = {}
        for model, key in (
            (ProjectCharacter, "character_key"),
            (ProjectScene, "scene_key"),
            (ProjectProp, "prop_key"),
        ):
            targets = {getattr(obj, key): obj for obj in rows(model, target_id)}
            links = {}
            for pid in dict.fromkeys([template_id, original]):
                for item in rows(model, pid):
                    code = getattr(item, key)
                    if code not in targets:
                        target = model(project_id=target_id)
                        _copy_columns(item, target)
                        self.session.add(target)
                        targets[code] = target
                    target = targets[code]
                    if model is ProjectCharacter and pid == original:
                        target.name, target.role, target.background = (
                            item.name,
                            item.role,
                            item.background,
                        )
                    links[item.id] = target
            maps[model] = links
        self.session.flush()
        outfits = {}
        existing = {
            (item.character_id, item.key, item.version): item
            for item in rows(OutfitVariant, target_id)
        }
        for pid in dict.fromkeys([template_id, original]):
            for item in rows(OutfitVariant, pid):
                owner = maps[ProjectCharacter][item.character_id].id
                slot = owner, item.key, item.version
                if slot not in existing:
                    target = OutfitVariant(project_id=target_id, character_id=owner)
                    _copy_columns(item, target)
                    self.session.add(target)
                    existing[slot] = target
                outfits[item.id] = existing[slot]
        self.session.flush()
        return maps[ProjectCharacter], maps[ProjectScene], outfits

    def _sections(self, script_id: int):
        return list(
            self.session.scalars(
                select(ScriptSection)
                .where(ScriptSection.script_id == script_id)
                .options(
                    selectinload(ScriptSection.scenes),
                    selectinload(ScriptSection.characters),
                )
                .execution_options(populate_existing=True)
            )
        )

    def _pages(self, script_id: int):
        return list(
            self.session.scalars(
                select(ComicPage)
                .where(ComicPage.script_id == script_id)
                .options(selectinload(ComicPage.visual_characters))
                .execution_options(populate_existing=True)
            )
        )

    def sync(
        self,
        version: DrawingVersion,
        *,
        source: DrawingVersion | None = None,
        derived_outfit_members: set[tuple[int, int]] | None = None,
    ) -> None:
        """同一事务更新绘制输入。保留版本页主键、素材、手稿、选图和冻结批次。"""
        db = self.session
        original = db.get(ComicScript, version.script_id)
        target = db.get(ComicScript, version.render_script_id)
        if original is None or target is None:
            raise _conflict()
        _copy_columns(original, target)
        characters, scenes, outfits = self._visuals(
            version, original.project_id, source
        )
        sections = self._sections(original.id)
        pages = self._pages(original.id)
        render_sections = {item.id: item for item in self._sections(target.id)}
        render_pages = {item.id: item for item in self._pages(target.id)}
        section_links = {
            item.section_id: item
            for item in db.scalars(
                select(VersionSection).where(VersionSection.version_id == version.id)
            )
        }
        page_links = {item.page_id: item for item in self.pages(version.id)}
        # 仅在重排时让出旧序号，避免无变化时更新其他页的修订。
        for key, old, links, incoming, field, link in (
            (
                "section_no",
                render_sections,
                section_links,
                sections,
                "section_no",
                "render_section_id",
            ),
            ("page_no", render_pages, page_links, pages, "page_no", "render_page_id"),
        ):
            keep = {
                getattr(links[x.id], link): getattr(x, field)
                for x in incoming
                if x.id in links
            }
            for rid, row in old.items():
                if keep.get(rid) != getattr(row, key):
                    setattr(row, key, 10000000 + rid)
        db.flush()
        # 起始绑定来自指定版本，复制后两版不再相互查找。
        template_outfits = {}
        if source:
            for section in self._sections(source.render_script_id):
                for member in section.characters:
                    template_outfits[
                        (section.section_no, characters[member.character_id].id)
                    ] = member.outfit_variant_id
        derived_members = derived_outfit_members or set()
        section_by_source = {}
        members = {}
        for item in sections:
            relation = section_links.get(item.id)
            dst = (
                render_sections.pop(relation.render_section_id)
                if relation
                else ScriptSection(script_id=target.id)
            )
            _copy_columns(item, dst)
            dst.scenes = [scenes[row.id] for row in item.scenes]
            if not relation:
                db.add(dst)
                db.flush()
                db.add(
                    VersionSection(
                        version_id=version.id,
                        section_id=item.id,
                        render_section_id=dst.id,
                    )
                )
            section_by_source[item.id] = dst
            old = {m.character_id: m for m in dst.characters}
            active = []
            for member in item.characters:
                char_id = characters[member.character_id].id
                binding = old.get(char_id)
                if binding is None:
                    binding = ScriptSectionCharacter(character_id=char_id)
                    outfit_id = template_outfits.get(
                        (item.section_no, char_id), member.outfit_variant_id
                    )
                    binding.outfit_variant = outfits.get(outfit_id)
                elif (
                    binding.outfit_variant_id is None
                    and member.outfit_variant_id is not None
                    and (item.id, member.character_id) in derived_members
                ):
                    # 确认分段规划派生造型后，承接源剧本的新绑定，但不覆盖绘制版已有人工选择。
                    binding.outfit_variant = outfits.get(member.outfit_variant_id)
                _copy_columns(member, binding)
                active.append(binding)
                members[member.id] = binding
            dst.characters = active
        db.flush()
        for page in pages:
            relation = page_links.get(page.id)
            dst = (
                render_pages.pop(relation.render_page_id)
                if relation
                else ComicPage(
                    project_id=target.project_id,
                    script_id=target.id,
                )
            )
            fingerprint = canonical_hash(
                {
                    "content": [
                        page.plan_beat,
                        page.scene_id,
                        page.planned_scene_id,
                        page.scene_conditions,
                        page.visual_description,
                        page.composition,
                        page.temporary_state,
                        page.dialogue,
                    ],
                    "characters": sorted(
                        x.character_id for x in page.visual_characters
                    ),
                }
            )
            changed = relation is not None and relation.source_hash != fingerprint
            _copy_columns(page, dst, skip=("status", "selection_revision"))
            dst.section_id = section_by_source[page.section_id].id
            dst.scene_id = scenes[page.scene_id].id if page.scene_id else None
            dst.planned_scene_id = (
                scenes[page.planned_scene_id].id if page.planned_scene_id else None
            )
            dst.visual_characters = [members[m.id] for m in page.visual_characters]
            if changed or not relation:
                dst.status = (
                    ComicPageStatus.SCRIPT_READY
                    if dst.visual_description
                    else ComicPageStatus.PLANNED
                )
            if changed:
                relation.source_hash = fingerprint
                relation.source_revision += 1
                dst.selection_revision += 1
                relation.needs_review = dst.selected_image_id is not None
            if not relation:
                db.add(dst)
                db.flush()
                db.add(
                    VersionPage(
                        version_id=version.id,
                        page_id=page.id,
                        render_page_id=dst.id,
                        source_hash=fingerprint,
                    )
                )
        db.flush()
        for page in render_pages.values():
            if page.images or page.tasks or page.selected_image_id:
                raise AppError("script.plan_history_protected", status_code=409)
            db.delete(page)
        db.flush()
        for section in render_sections.values():
            db.delete(section)
        db.flush()


@event.listens_for(Session, "before_flush")
def _collect_script_edits(session, _context, _instances):
    """记录事务内所有短会话写入，包含写作任务中途的多次 flush。"""
    if session.info.get("projecting"):
        return
    dirty = session.info.setdefault("drawing_sources", set())
    derived = session.info.setdefault("derived_outfit_members", set())
    for obj in session.new | session.dirty | session.deleted:
        if isinstance(obj, (ComicPage, ScriptSection)):
            if obj.script_id:
                dirty.add(obj.script_id)
        elif isinstance(obj, ComicScript) and obj.id:
            dirty.add(obj.id)
        elif isinstance(obj, ScriptSectionCharacter) and obj not in session.deleted:
            history = inspect(obj).attrs.outfit_variant_id.history
            if history.has_changes() and obj.outfit_variant_id is not None:
                if obj.section_id and obj.character_id:
                    derived.add((obj.section_id, obj.character_id))
                    section = session.get(ScriptSection, obj.section_id)
                    if section is not None and section.script_id:
                        dirty.add(section.script_id)


@event.listens_for(Session, "before_commit")
def _sync_before_commit(session):
    if session.in_nested_transaction() or session.info.get("projecting"):
        return
    session.flush()
    ids = session.info.pop("drawing_sources", set())
    derived_members = session.info.pop("derived_outfit_members", set())
    if not ids:
        return
    session.info["projecting"] = True
    try:
        repo = DrawingRepository(session)
        versions = session.scalars(
            select(DrawingVersion)
            .where(
                DrawingVersion.script_id.in_(ids),
            )
            .order_by(DrawingVersion.id)
        ).all()
        for version in versions:
            repo.sync(version, derived_outfit_members=derived_members)
    finally:
        session.info.pop("projecting", None)


@event.listens_for(Session, "after_soft_rollback")
def _clear_sources(session, transaction):
    if transaction.parent is None:
        session.info.pop("drawing_sources", None)
        session.info.pop("derived_outfit_members", None)
