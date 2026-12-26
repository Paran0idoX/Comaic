"""参考图正向提示词缓存服务：按主体/造型/格式/语言直出并缓存各视角正向 Prompt。"""

from __future__ import annotations

import hashlib
from typing import Any

from backend.repositories.drawing_repository import DrawingRepository
from backend.i18n.errors import AppError
from backend.models.comic import (
    OutfitVariant,
    ProjectCharacter,
    ProjectProp,
    ProjectScene,
)
from backend.models.enums import (
    ApprovalStatus,
    ImagePromptType,
    ResolvedOutputLanguage,
    VisualAssetRole,
    VisualEntityType,
)
from backend.repositories.reference_prompt_cache_repository import (
    ReferencePromptCacheRepository,
    build_reference_prompt_cache_key,
)
from backend.utils.json_utils import canonical_json
from backend.utils.output_language import build_output_language_protocol, coerce_resolved_output_language


PROMPT_CACHE_FORMAT_VERSION = 1
MAX_PROMPT_LENGTH = 30_000

ENTITY_REQUIRED_ROLES: dict[VisualEntityType, tuple[VisualAssetRole, ...]] = {
    VisualEntityType.CHARACTER: (
        VisualAssetRole.IDENTITY_FACE,
        VisualAssetRole.IDENTITY_FULL_BODY,
        VisualAssetRole.IDENTITY_SIDE,
        VisualAssetRole.IDENTITY_BACK,
    ),
    VisualEntityType.SCENE: (VisualAssetRole.SCENE_MASTER,),
    VisualEntityType.PROP: (VisualAssetRole.PROP_REFERENCE,),
}


def compute_source_hash(
    source_fields: dict[str, Any],
    *,
    prompt_type: ImagePromptType,
    output_language: ResolvedOutputLanguage | str,
    system_prompt_hash: str | None = None,
) -> str:
    resolved_language = coerce_resolved_output_language(output_language)
    payload: dict[str, Any] = {
        "version": PROMPT_CACHE_FORMAT_VERSION,
        "prompt_type": prompt_type.value,
        "output_language": resolved_language.value,
        "source": source_fields,
    }
    if prompt_type in (ImagePromptType.TAG, ImagePromptType.HYBRID):
        payload["tag_protocol"] = build_output_language_protocol(resolved_language, scope="reference_prompt")
    if system_prompt_hash is not None:
        payload["system_prompt_hash"] = system_prompt_hash
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def validate_generated_prompts(
    entity_type: VisualEntityType,
    prompts: dict[str, Any],
) -> dict[str, str]:
    """校验生成的各视角正向提示词非空且长度合法。"""

    expected_roles = {role.value for role in ENTITY_REQUIRED_ROLES[entity_type]}
    if not isinstance(prompts, dict) or set(prompts.keys()) != expected_roles:
        raise ValueError(
            f"Generated prompts for {entity_type.value} must match roles {sorted(expected_roles)}"
        )
    normalized: dict[str, str] = {}
    for role in expected_roles:
        text = str(prompts.get(role) or "").strip()
        if not text or len(text) > MAX_PROMPT_LENGTH:
            raise ValueError(f"Generated prompt for {role} is empty or too long")
        normalized[role] = text
    return normalized


class ReferencePromptCacheService:
    """两阶段异步参考图正向提示词缓存服务：短会话规划 → 释放事务调 LLM → 短事务落库。"""

    def __init__(self, session, *, agent_factory=None) -> None:
        self.session = session
        self.repo = ReferencePromptCacheRepository(session)
        self.agent_factory = agent_factory

    def build_source_fields(
        self,
        *,
        project_id: int,
        entity_type: VisualEntityType,
        character_id: int | None = None,
        scene_id: int | None = None,
        prop_id: int | None = None,
        outfit_variant_id: int | None = None,
    ) -> dict[str, Any]:
        """读取目标实体的最小正向视觉设定（不含 negative_constraints），供哈希与 Prompt 生成。"""

        if entity_type == VisualEntityType.CHARACTER:
            if character_id is None or scene_id is not None or prop_id is not None:
                raise AppError("reference.owner_invalid", status_code=422)
            character = self.repo.get_owner(ProjectCharacter, character_id)
            if character is None or character.project_id != project_id:
                raise AppError("reference.owner_invalid", status_code=422)
            fields: dict[str, Any] = {
                "name": character.name or character.character_key,
                "role": character.role or "",
                "appearance": character.appearance or "",
                "default_hairstyle": character.default_hairstyle or "",
                "default_clothing": character.default_clothing or "",
                "default_accessories": character.default_accessories or "",
                "default_color_palette": character.default_color_palette or "",
            }
            if outfit_variant_id is not None:
                outfit = self.repo.get_owner(OutfitVariant, outfit_variant_id)
                if (
                    outfit is None
                    or outfit.project_id != project_id
                    or outfit.character_id != character.id
                    or outfit.status in {ApprovalStatus.ARCHIVED, ApprovalStatus.DELETED}
                ):
                    raise AppError("reference.outfit_invalid", status_code=422)
                outfit_garments = list(outfit.garment_components or [])
                outfit_layers = list(outfit.layer_order or [])
                outfit_colors = list(outfit.colors or [])
                outfit_accessories = list(outfit.accessories or [])
                # 指定服装造型时剥离角色默认服装与默认色彩摘要，防止居家/默认衣着污染换装提示词。
                if outfit_garments or outfit_layers:
                    fields["default_clothing"] = ""
                    if not outfit_colors:
                        fields["default_color_palette"] = ""
                if outfit_accessories:
                    fields["default_accessories"] = ""
                fields["outfit_variant"] = {
                    "name": outfit.name or "",
                    "garment_components": outfit_garments,
                    "layer_order": outfit_layers,
                    "colors": outfit_colors,
                    "materials": list(outfit.materials or []),
                    "patterns": list(outfit.patterns or []),
                    "accessories": outfit_accessories,
                    "trigger_tokens": list(outfit.trigger_tokens or []),
                }
            return fields

        if outfit_variant_id is not None:
            raise AppError("reference.outfit_invalid", status_code=422)

        if entity_type == VisualEntityType.SCENE:
            if scene_id is None or character_id is not None or prop_id is not None:
                raise AppError("reference.owner_invalid", status_code=422)
            scene = self.repo.get_owner(ProjectScene, scene_id)
            if (
                scene is None
                or scene.project_id != project_id
                or scene.status == ApprovalStatus.DELETED
            ):
                raise AppError("reference.owner_invalid", status_code=422)
            return {
                "name": scene.name or scene.scene_key,
                "location_type": scene.location_type or "",
                "environment_details": scene.environment_details or "",
                "color_palette": scene.color_palette or "",
                "landmarks": list(scene.landmarks or []),
                "spatial_relations": dict(scene.spatial_relations or {}),
                "camera_presets": list(scene.camera_presets or []),
            }

        if entity_type == VisualEntityType.PROP:
            if prop_id is None or character_id is not None or scene_id is not None:
                raise AppError("reference.owner_invalid", status_code=422)
            prop = self.repo.get_owner(ProjectProp, prop_id)
            if (
                prop is None
                or prop.project_id != project_id
                or prop.status == ApprovalStatus.DELETED
            ):
                raise AppError("reference.owner_invalid", status_code=422)
            return {
                "name": prop.name or prop.prop_key,
                "description": prop.description or "",
            }

        raise AppError("reference.owner_invalid", status_code=422)

    def _active_system_prompt(self) -> tuple[str, str | None]:
        from backend.utils.prompt_loader import PromptLoader

        default_prompt = PromptLoader.load("reference_prompt_generation_prompt.md")
        active_prompt = PromptLoader.load_system(
            "reference_prompt_generation_prompt.md",
            fallback=default_prompt,
            session=self.repo.session,
        )
        if active_prompt == default_prompt:
            return active_prompt, None
        return active_prompt, hashlib.sha256(active_prompt.encode("utf-8")).hexdigest()

    def prepare_plan(
        self,
        *,
        project_id: int,
        entity_type: VisualEntityType,
        prompt_type: ImagePromptType,
        output_language: ResolvedOutputLanguage | str = ResolvedOutputLanguage.CHINESE,
        character_id: int | None = None,
        scene_id: int | None = None,
        prop_id: int | None = None,
        outfit_variant_id: int | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """阶段一：短会话内检查缓存；命中直接返回，未命中冻结不可变生成计划。"""

        resolved_language = coerce_resolved_output_language(output_language)
        system_prompt, system_prompt_hash = self._active_system_prompt()
        source_fields = self.build_source_fields(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
        )
        version = DrawingRepository(self.session).for_render(project_id=project_id)
        expected_hash = compute_source_hash(
            {**source_fields, "style_revision": version.style_revision} if version else source_fields,
            prompt_type=prompt_type,
            output_language=resolved_language,
            system_prompt_hash=system_prompt_hash,
        )
        cache_key = build_reference_prompt_cache_key(
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
            prompt_type=prompt_type,
            output_language=resolved_language,
        )
        record = self.repo.find(project_id=project_id, cache_key=cache_key)
        if (
            record is not None
            and not force
            and record.source_hash == expected_hash
            and isinstance(record.prompts, dict)
        ):
            try:
                cached_prompts = validate_generated_prompts(entity_type, record.prompts)
                return {
                    "hit": True,
                    "cache_key": cache_key,
                    "prompts": cached_prompts,
                    "warnings": [],
                }
            except ValueError:
                pass

        from backend.llm_clients.factory import get_active_chat_config_snapshot
        from backend.repositories.comic_repository import ComicRepository

        llm_config = get_active_chat_config_snapshot(
            ComicRepository(self.repo.session),
            thinking_enabled=False,
            read_only=True,
        )
        warnings = ["reference.profile_rebuilt"] if record is not None else []
        return {
            "hit": False,
            "cache_key": cache_key,
            "entity_type": entity_type.value,
            "character_id": character_id,
            "scene_id": scene_id,
            "prop_id": prop_id,
            "outfit_variant_id": outfit_variant_id,
            "prompt_type": prompt_type.value,
            "output_language": resolved_language.value,
            "source_fields": source_fields,
            "source_hash": expected_hash,
            "system_prompt": system_prompt,
            "system_prompt_hash": system_prompt_hash,
            "llm_config": llm_config,
            "warnings": warnings,
        }

    @staticmethod
    async def generate_prompts(
        plan: dict[str, Any],
        *,
        agent_factory=None,
    ) -> dict[str, str]:
        """阶段二：无数据库会话状态下调用 ReferencePromptAgent 直出各视角正向提示词。"""

        entity_type = VisualEntityType(plan["entity_type"])
        prompt_type = ImagePromptType(plan["prompt_type"])
        resolved_language = coerce_resolved_output_language(plan["output_language"])
        if agent_factory is None:
            from backend.agents.reference_prompt_agent import ReferencePromptAgent

            agent = ReferencePromptAgent(
                llm_config=plan["llm_config"],
                system_prompt=plan.get("system_prompt"),
                output_language=resolved_language,
            )
        else:
            agent = agent_factory()
        try:
            raw = await agent.generate(
                entity_type=entity_type,
                source_fields=plan["source_fields"],
                prompt_type=prompt_type,
            )
            return validate_generated_prompts(entity_type, raw)
        except AppError:
            raise
        except Exception as exc:
            raise AppError(
                "reference.profile_extraction_failed", status_code=422
            ) from exc

    def commit_prepared(
        self,
        *,
        project_id: int,
        plan: dict[str, Any],
        generated_prompts: dict[str, str],
    ) -> tuple[dict[str, str], list[str]]:
        """阶段三：短事务复核来源未变更后写入 reference_prompt_cache。"""

        entity_type = VisualEntityType(plan["entity_type"])
        prompt_type = ImagePromptType(plan["prompt_type"])
        resolved_language = coerce_resolved_output_language(plan["output_language"])
        validated = validate_generated_prompts(entity_type, generated_prompts)
        try:
            self.repo.expire_all()
            _, current_prompt_hash = self._active_system_prompt()
            if current_prompt_hash != plan.get("system_prompt_hash"):
                raise AppError("reference.profile_stale", status_code=409)
            current_source = self.build_source_fields(
                project_id=project_id,
                entity_type=entity_type,
                character_id=plan.get("character_id"),
                scene_id=plan.get("scene_id"),
                prop_id=plan.get("prop_id"),
                outfit_variant_id=plan.get("outfit_variant_id"),
            )
            version = DrawingRepository(self.session).for_render(project_id=project_id)
            current_hash = compute_source_hash(
                {**current_source, "style_revision": version.style_revision} if version else current_source,
                prompt_type=prompt_type,
                output_language=resolved_language,
                system_prompt_hash=current_prompt_hash,
            )
            if current_hash != plan["source_hash"]:
                raise AppError("reference.profile_stale", status_code=409)
            self.repo.save(
                project_id=project_id,
                cache_key=plan["cache_key"],
                entity_type=entity_type,
                character_id=plan.get("character_id"),
                scene_id=plan.get("scene_id"),
                prop_id=plan.get("prop_id"),
                outfit_variant_id=plan.get("outfit_variant_id"),
                prompt_type=prompt_type,
                output_language=resolved_language,
                source_hash=current_hash,
                prompts=validated,
                commit=True,
            )
            return validated, list(plan.get("warnings") or [])
        except Exception:
            self.repo.rollback()
            raise

    async def prepare(
        self,
        *,
        project_id: int,
        entity_type: VisualEntityType,
        prompt_type: ImagePromptType,
        output_language: ResolvedOutputLanguage | str = ResolvedOutputLanguage.CHINESE,
        character_id: int | None = None,
        scene_id: int | None = None,
        prop_id: int | None = None,
        outfit_variant_id: int | None = None,
        force: bool = False,
    ) -> tuple[dict[str, str], list[str]]:
        plan = self.prepare_plan(
            project_id=project_id,
            entity_type=entity_type,
            prompt_type=prompt_type,
            output_language=output_language,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
            force=force,
        )
        if plan["hit"]:
            return plan["prompts"], plan["warnings"]
        self.repo.rollback()
        generated = await self.generate_prompts(plan, agent_factory=self.agent_factory)
        return self.commit_prepared(
            project_id=project_id,
            plan=plan,
            generated_prompts=generated,
        )
