"""按来源缓存视觉提炼；外部模型调用前释放数据库事务。"""

import hashlib

from backend.i18n.errors import AppError
from backend.models.comic import OutlineCharacter, OutfitVariant, ReferenceSubject, SceneVisualVersion
from backend.models.enums import (
    ApprovalStatus,
    ReferenceFactKind as F,
    ReferenceFactPolarity,
    ReferenceProfileKind as K,
    ResolvedOutputLanguage,
    VisualAssetRole as R,
    VisualEntityType,
)
from backend.models.reference_visual import PROFILE_FORMAT_VERSION, ReferenceVisualExtraction
from backend.repositories.reference_visual_profile_repository import (
    ReferenceVisualProfileRepository,
    profile_response,
)
from backend.utils.json_utils import canonical_json
from backend.utils.output_language import coerce_resolved_output_language

CHARACTER_VIEWS = {R.IDENTITY_FACE, R.IDENTITY_FULL_BODY, R.IDENTITY_SIDE, R.IDENTITY_BACK}
OUTFIT_KINDS = {F.CLOTHING, F.WEARABLE, F.COLOR}
FIXED_SCENE_KINDS = {F.ENVIRONMENT, F.LAYOUT, F.MATERIAL, F.COLOR}
# 肤色与颈部结构跨脸图/身体图可见，不能与身高、腰臀等完整身形一概拒绝。
FACE_VISIBLE_BODY_ATTRIBUTES = {"skin_tone", "skin_color", "skin_texture", "neck_shape", "neck_length"}
PLACEHOLDER_NATURAL_VALUES = {
    "not specified",
    "none",
    "n/a",
    "unspecified",
    "未指定",
    "无",
    "不适用",
    "未知",
}


def source_hash(
    source,
    *,
    system_prompt_hash: str | None = None,
    output_language: ResolvedOutputLanguage | str = ResolvedOutputLanguage.ENGLISH,
):
    resolved_language = coerce_resolved_output_language(
        output_language,
        default=ResolvedOutputLanguage.ENGLISH,
    )
    payload = {
        "version": PROFILE_FORMAT_VERSION,
        "output_language": resolved_language.value,
        "source": source,
    }
    if system_prompt_hash is not None:
        payload["system_prompt_hash"] = system_prompt_hash
    return hashlib.sha256(canonical_json(payload).encode()).hexdigest()


def validate_data(data, source, *, extracted=False):
    """验证来源及可见范围，不靠删词规则猜测自由文本语义。"""
    kind = K(source["kind"])
    if kind == K.SCENE_SUBJECT:
        invalid = [fact for fact in data.facts if fact.kind not in FIXED_SCENE_KINDS]
        if invalid:
            locations = "; ".join(
                f"{fact.kind.value}.{fact.attribute} ({fact.polarity.value}, source_field={fact.source_field}, "
                f"source_excerpt={fact.source_excerpt!r})"
                for fact in invalid
            )
            raise ValueError(
                f"scene_subject/{source.get('owner_id', '?')}: invalid fixed-scene facts: {locations}. "
                "Use only environment, layout, material, color for both required and forbidden facts. "
                "Describe permanent fixtures and worn surfaces with those kinds. "
                "Omit time, weather, lighting, atmosphere, occupancy and temporary states, including "
                "definition-scope instructions in negative_constraints; do not turn them into exclusions. "
                "For actual excluded scene elements, use environment/layout/material/color, not identity/object_state."
            )
    seen = set()
    allowed_views = (
        CHARACTER_VIEWS
        if kind in {K.CHARACTER, K.OUTFIT}
        else {R.PROP_REFERENCE if kind == K.PROP_SUBJECT else R.SCENE_MASTER}
    )
    for fact in data.facts:
        key = (fact.kind, fact.attribute, fact.polarity)
        location = f"{kind.value}/{source.get('owner_id', '?')} {fact.kind.value}.{fact.attribute} ({fact.polarity.value})"
        for view in fact.views:
            if (key, view) in seen:
                raise ValueError(
                    f"{location}: duplicate {view.value}; merge complementary details into one fact, "
                    "or use separate attributes for distinct details"
                )
            seen.add((key, view))
        original = str(source["fields"].get(fact.source_field, ""))
        if not original or fact.source_excerpt not in original:
            raise ValueError("Visual fact must cite an exact source field and excerpt")
        if not set(fact.views) <= allowed_views:
            raise ValueError(
                f"{location}: invalid views; use only {', '.join(sorted(view.value for view in allowed_views))}"
            )
        if kind == K.OUTFIT and fact.kind not in OUTFIT_KINDS:
            raise ValueError("Outfit cannot change identity")
        if fact.kind == F.FACE and R.IDENTITY_BACK in fact.views:
            raise ValueError(f"{location}: remove identity_back; facial details are not visible from the back")
        if fact.polarity == ReferenceFactPolarity.REQUIRED and R.IDENTITY_FACE in fact.views:
            if fact.kind == F.CLOTHING or (
                fact.kind == F.BODY and fact.attribute not in FACE_VISIBLE_BODY_ATTRIBUTES
            ):
                raise ValueError(
                    f"{location}: remove identity_face; full body/clothing is outside the face crop. "
                    "Only body attributes skin_tone, skin_color, skin_texture, neck_shape, neck_length may apply to the face crop"
                )
        if extracted and fact.selected != fact.default_index:
            raise ValueError("Initial selection must use the explicit default or first option")
        for option in fact.options:
            if any(not tag.strip() for tag in option.tags):
                raise ValueError("Generated visual tags must be nonempty")
            if option.natural.strip().lower() in PLACEHOLDER_NATURAL_VALUES:
                raise ValueError("Omit unknown visual facts rather than placeholders")


def validate_extraction(response, sources):
    expected = {(K(item["kind"]), item["owner_id"]): item for item in sources}
    actual = [(item.kind, item.owner_id) for item in response.profiles]
    if len(actual) != len(set(actual)) or set(actual) != set(expected):
        raise ValueError("Extraction must return exactly the missing source profiles")
    for profile in response.profiles:
        validate_data(profile.data, expected[(profile.kind, profile.owner_id)], extracted=True)


class ReferenceVisualProfileService:
    def __init__(self, session, *, agent_factory=None):
        self.session = session
        self.repo = ReferenceVisualProfileRepository(session)
        self.agent_factory = agent_factory

    def source(self, project_id, kind, owner_id):
        """读取最小视觉来源；版本内容与绑定关系都进入 Hash。"""
        kind = K(kind)
        model = {
            K.CHARACTER: OutlineCharacter,
            K.OUTFIT: OutfitVariant,
            K.SCENE_SUBJECT: ReferenceSubject,
            K.PROP_SUBJECT: ReferenceSubject,
            K.SCENE_VERSION: SceneVisualVersion,
        }[kind]
        owner = self.repo.get_owner(model, owner_id)
        valid = owner is not None
        if valid:
            owner_project = owner.outline_version.project_id if kind == K.CHARACTER else owner.project_id
            valid = owner_project == project_id
        if valid and kind in {K.SCENE_SUBJECT, K.PROP_SUBJECT}:
            valid = owner.entity_type == (
                VisualEntityType.SCENE if kind == K.SCENE_SUBJECT else VisualEntityType.PROP
            )
        if valid and kind in {K.OUTFIT, K.SCENE_VERSION}:
            valid = owner.status not in {ApprovalStatus.ARCHIVED, ApprovalStatus.DELETED}
        if not valid:
            raise AppError("reference.owner_invalid", status_code=422)
        scene = None
        if kind == K.CHARACTER:
            fields = {
                key: getattr(owner, key) or ""
                for key in (
                    "appearance",
                    "negative_constraints",
                    "default_hairstyle",
                    "default_clothing",
                    "default_accessories",
                    "default_color_palette",
                )
            }
        elif kind == K.OUTFIT:
            fields = {
                key: (
                    canonical_json(value)
                    if isinstance(value := getattr(owner, key), (list, dict)) and value
                    else ("" if isinstance(value, (list, dict)) else (value or ""))
                )
                for key in (
                    "garment_components",
                    "accessories",
                    "colors",
                    "materials",
                    "patterns",
                    "layer_order",
                    "negative_constraints",
                )
            }
        elif kind == K.SCENE_VERSION:
            fields = {
                key: (
                    canonical_json(value)
                    if isinstance(value := getattr(owner, key), (list, dict)) and value
                    else ""
                )
                for key in (
                    "landmarks",
                    "spatial_relations",
                    "camera_presets",
                    "object_states",
                    "color_palette",
                    "lighting_state",
                )
            }
            scene = self.repo.get_script_scene(owner.script_scene_id)
            fields.update(
                environment_details=scene.environment_details or "",
                negative_constraints=scene.negative_constraints or "",
                base_lighting=scene.lighting or "",
                base_color_palette=scene.color_palette or "",
                base_weather=scene.weather or "",
                base_time_of_day=scene.time_of_day or "",
                location_type=scene.location_type or "",
            )
        else:
            fields = {key: getattr(owner, key) or "" for key in ("name", "description", "negative_constraints")}
        bindings = (
            {"character_id": owner.outline_character_id}
            if kind == K.OUTFIT
            else {"reference_subject_id": scene.reference_subject_id}
            if kind == K.SCENE_VERSION and scene is not None
            else {}
        )
        result = {"kind": kind.value, "owner_id": owner_id, "fields": fields, "bindings": bindings}
        return result

    def identities(
        self,
        *,
        entity_type,
        entity_id=None,
        reference_subject_id=None,
        outfit_variant_id=None,
        **_,
    ):
        if entity_type == VisualEntityType.CHARACTER:
            return [(K.CHARACTER, entity_id)] + ([(K.OUTFIT, outfit_variant_id)] if outfit_variant_id else [])
        if entity_type == VisualEntityType.PROP:
            return [(K.PROP_SUBJECT, reference_subject_id)]
        items = [(K.SCENE_SUBJECT, reference_subject_id)] if reference_subject_id else []
        if entity_id:
            items.append((K.SCENE_VERSION, entity_id))
        return items

    def _extraction_system_prompt(self) -> tuple[str, str | None]:
        """在当前短会话内解析任务提示词；仅自定义覆盖参与来源 Hash，避免默认状态误使历史缓存失效。"""
        from backend.utils.prompt_loader import PromptLoader

        default_prompt = PromptLoader.load("reference_visual_extraction_prompt.md")
        active_prompt = PromptLoader.load_system(
            "reference_visual_extraction_prompt.md",
            fallback=default_prompt,
            session=self.repo.session,
        )
        if active_prompt == default_prompt:
            return active_prompt, None
        return active_prompt, hashlib.sha256(active_prompt.encode("utf-8")).hexdigest()

    def _source_hash(
        self,
        source,
        *,
        system_prompt_hash: str | None = None,
        output_language: ResolvedOutputLanguage | str = ResolvedOutputLanguage.ENGLISH,
    ) -> str:
        return source_hash(
            source,
            system_prompt_hash=system_prompt_hash,
            output_language=output_language,
        )

    def prepare_plan(
        self,
        project_id,
        identities,
        *,
        force=False,
        output_language: ResolvedOutputLanguage | str = ResolvedOutputLanguage.ENGLISH,
    ):
        """在短会话内计算来源哈希、缓存命中与缺失摘要，并冻结只读模型配置、语言与系统提示词快照。"""
        resolved_language = coerce_resolved_output_language(
            output_language,
            default=ResolvedOutputLanguage.ENGLISH,
        )
        system_prompt, prompt_hash = self._extraction_system_prompt()
        sources, cached, missing, revisions, warnings = [], [], [], {}, []
        for kind, owner_id in identities:
            source = self.source(project_id, kind, owner_id)
            sources.append(source)
            record = self.repo.find(project_id, kind, owner_id)
            expected_hash = self._source_hash(
                source,
                system_prompt_hash=prompt_hash,
                output_language=resolved_language,
            )
            if (
                record is not None
                and not force
                and record.source_hash == expected_hash
                and record.output_language == resolved_language
                and record.format_version == PROFILE_FORMAT_VERSION
            ):
                cached.append(profile_response(record).model_dump(mode="json"))
            else:
                if record is not None:
                    warnings.append("reference.profile_rebuilt")
                missing.append(source)
                revisions[(kind, owner_id)] = record.revision if record is not None else None
        llm_config = None
        if missing:
            from backend.llm_clients.factory import get_active_chat_config_snapshot
            from backend.repositories.comic_repository import ComicRepository

            llm_config = get_active_chat_config_snapshot(
                ComicRepository(self.repo.session),
                thinking_enabled=False,
                read_only=True,
            )
        return {
            "sources": sources,
            "cached": cached,
            "missing": missing,
            "revisions": revisions,
            "warnings": warnings,
            "llm_config": llm_config,
            "system_prompt": system_prompt,
            "system_prompt_hash": prompt_hash,
            "output_language": resolved_language.value,
        }

    @staticmethod
    async def extract_profiles(
        missing,
        cached,
        *,
        llm_config=None,
        system_prompt: str | None = None,
        output_language: ResolvedOutputLanguage | str = ResolvedOutputLanguage.ENGLISH,
        agent_factory=None,
    ) -> ReferenceVisualExtraction:
        """在当前事件循环异步提炼缺失视觉摘要，执行期间不持有数据库会话。"""
        resolved_language = coerce_resolved_output_language(
            output_language,
            default=ResolvedOutputLanguage.ENGLISH,
        )
        if agent_factory is None:
            from backend.agents.reference_visual_agent import ReferenceVisualAgent

            factory = lambda: ReferenceVisualAgent(
                llm_config=llm_config,
                system_prompt=system_prompt,
                output_language=resolved_language,
            )
        else:
            factory = agent_factory
        try:
            result = await factory().extract(missing, cached)
            if not isinstance(result, ReferenceVisualExtraction):
                result = ReferenceVisualExtraction.model_validate(result)
            validate_extraction(result, missing)
            return result
        except AppError:
            raise
        except Exception as exc:
            raise AppError("reference.profile_extraction_failed", status_code=422) from exc

    def commit_prepared(self, project_id, identities, plan, result):
        """在独立短事务内复核缓存修订与来源哈希，再持久化新提炼摘要。"""
        sources = plan["sources"]
        cached = plan["cached"]
        missing = plan["missing"]
        revisions = plan["revisions"]
        warnings = list(plan["warnings"])
        planned_prompt_hash = plan.get("system_prompt_hash")
        resolved_language = coerce_resolved_output_language(
            plan.get("output_language"),
            default=ResolvedOutputLanguage.ENGLISH,
        )
        try:
            self.repo.expire_all()
            _, current_prompt_hash = self._extraction_system_prompt()
            if current_prompt_hash != planned_prompt_hash:
                raise AppError("reference.profile_stale", status_code=409)
            # 也检查缓存基准修订，防止提炼新造型时依据了旧身份或旧场景。
            for profile in cached:
                current = self.repo.get(profile["id"])
                if (
                    current is None
                    or current.revision != profile["revision"]
                    or current.output_language != resolved_language
                ):
                    raise AppError("reference.profile_conflict", status_code=409)
            for source in sources:
                current = self.source(project_id, K(source["kind"]), source["owner_id"])
                if self._source_hash(
                    current,
                    system_prompt_hash=current_prompt_hash,
                    output_language=resolved_language,
                ) != self._source_hash(
                    source,
                    system_prompt_hash=planned_prompt_hash,
                    output_language=resolved_language,
                ):
                    raise AppError("reference.profile_stale", status_code=409)
            for profile in result.profiles:
                source = next(
                    item
                    for item in missing
                    if item["kind"] == profile.kind.value and item["owner_id"] == profile.owner_id
                )
                self.repo.save(
                    project_id=project_id,
                    kind=profile.kind,
                    owner_id=profile.owner_id,
                    source_hash=self._source_hash(
                        source,
                        system_prompt_hash=current_prompt_hash,
                        output_language=resolved_language,
                    ),
                    data=profile.data.model_dump(mode="json"),
                    expected_revision=revisions[(profile.kind, profile.owner_id)],
                    output_language=resolved_language,
                )
            self.repo.commit()
        except Exception:
            self.repo.rollback()
            raise
        return [
            profile_response(self.repo.find(project_id, kind, owner_id)).model_dump(mode="json")
            for kind, owner_id in identities
        ], warnings

    async def prepare(
        self,
        project_id,
        identities,
        *,
        force=False,
        output_language: ResolvedOutputLanguage | str = ResolvedOutputLanguage.ENGLISH,
    ):
        """异步提炼并缓存视觉摘要；外部模型调用前释放只读事务，不嵌套 asyncio.run。"""
        plan = self.prepare_plan(
            project_id,
            identities,
            force=force,
            output_language=output_language,
        )
        if not plan["missing"]:
            return plan["cached"], plan["warnings"]
        # 此方法只用于准备预览；创建任务不能调用它，以免回滚半批任务。
        self.repo.rollback()
        result = await self.extract_profiles(
            plan["missing"],
            plan["cached"],
            llm_config=plan["llm_config"],
            system_prompt=plan["system_prompt"],
            output_language=plan["output_language"],
            agent_factory=self.agent_factory,
        )
        return self.commit_prepared(project_id, identities, plan, result)

    def check_refs(
        self,
        project_id,
        identities,
        refs,
        *,
        output_language: ResolvedOutputLanguage | str | None = None,
    ):
        """新界面必须使用准确摘要修订，旧手写 Prompt 客户端可不传引用。"""
        if refs is None:
            return []
        _, current_prompt_hash = self._extraction_system_prompt()
        expected = set(identities)
        expected_language = (
            coerce_resolved_output_language(output_language, default=ResolvedOutputLanguage.ENGLISH)
            if output_language is not None
            else None
        )
        profiles = []
        for ref in refs:
            record = self.repo.get(ref["id"])
            if record is None or record.project_id != project_id or (record.kind, record.owner_id) not in expected:
                raise AppError("reference.profile_stale", status_code=409)
            record_language = record.output_language or ResolvedOutputLanguage.ENGLISH
            if expected_language is not None and record_language != expected_language:
                raise AppError("reference.profile_stale", status_code=409)
            source = self.source(project_id, record.kind, record.owner_id)
            if (
                record.format_version != PROFILE_FORMAT_VERSION
                or record.revision != ref["revision"]
                or record.source_hash != ref["source_hash"]
                or record.source_hash
                != self._source_hash(
                    source,
                    system_prompt_hash=current_prompt_hash,
                    output_language=record_language,
                )
            ):
                raise AppError("reference.profile_stale", status_code=409)
            profiles.append(profile_response(record).model_dump(mode="json"))
        if len(profiles) != len(expected) or len({item["id"] for item in profiles}) != len(expected):
            raise AppError("reference.profile_stale", status_code=409)
        return profiles

    def update(self, profile_id, expected_revision, data):
        record = self.repo.get(profile_id)
        if record is None:
            raise AppError("reference.profile_not_found", status_code=404)
        _, current_prompt_hash = self._extraction_system_prompt()
        record_language = record.output_language or ResolvedOutputLanguage.ENGLISH
        source = self.source(record.project_id, record.kind, record.owner_id)
        if record.source_hash != self._source_hash(
            source,
            system_prompt_hash=current_prompt_hash,
            output_language=record_language,
        ):
            raise AppError("reference.profile_stale", status_code=409)
        try:
            validate_data(data, source)
        except ValueError as exc:
            raise AppError("reference.profile_invalid", status_code=422) from exc
        try:
            saved = self.repo.save(
                project_id=record.project_id,
                kind=record.kind,
                owner_id=record.owner_id,
                source_hash=record.source_hash,
                data=data.model_dump(mode="json"),
                expected_revision=expected_revision,
                output_language=record_language,
            )
            self.repo.commit()
            return profile_response(saved)
        except Exception:
            self.repo.rollback()
            raise
