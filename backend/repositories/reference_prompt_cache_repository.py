"""参考图正向提示词缓存的数据访问层（强外键表 reference_prompt_cache）。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.comic import ReferencePromptCache
from backend.models.enums import (
    ImagePromptType,
    ResolvedOutputLanguage,
    VisualEntityType,
)


def build_reference_prompt_cache_key(
    *,
    entity_type: VisualEntityType,
    character_id: int | None = None,
    scene_id: int | None = None,
    prop_id: int | None = None,
    outfit_variant_id: int | None = None,
    prompt_type: ImagePromptType,
    output_language: ResolvedOutputLanguage,
) -> str:
    """构造唯一且可读的缓存键：entity_type:owner_id:outfit_id:prompt_type:lang。"""

    owner_id = (
        character_id
        if entity_type == VisualEntityType.CHARACTER
        else (scene_id if entity_type == VisualEntityType.SCENE else prop_id)
    )
    outfit_part = outfit_variant_id if (entity_type == VisualEntityType.CHARACTER and outfit_variant_id) else 0
    return f"{entity_type.value}:{owner_id}:{outfit_part}:{prompt_type.value}:{output_language.value}"


class ReferencePromptCacheRepository:
    """读写 reference_prompt_cache 表，实体删除时由数据库外键级联清理。"""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_owner(self, model, owner_id: int):
        return self.session.get(model, owner_id)

    def find(self, *, project_id: int, cache_key: str) -> ReferencePromptCache | None:
        return self.session.scalar(
            select(ReferencePromptCache).where(
                ReferencePromptCache.project_id == project_id,
                ReferencePromptCache.cache_key == cache_key,
            )
        )

    def save(
        self,
        *,
        project_id: int,
        cache_key: str,
        entity_type: VisualEntityType,
        character_id: int | None,
        scene_id: int | None,
        prop_id: int | None,
        outfit_variant_id: int | None,
        prompt_type: ImagePromptType,
        output_language: ResolvedOutputLanguage,
        source_hash: str,
        prompts: dict[str, str],
        commit: bool = False,
    ) -> ReferencePromptCache:
        record = self.find(project_id=project_id, cache_key=cache_key)
        if record is None:
            record = ReferencePromptCache(
                project_id=project_id,
                cache_key=cache_key,
                entity_type=entity_type,
                character_id=character_id,
                scene_id=scene_id,
                prop_id=prop_id,
                outfit_variant_id=outfit_variant_id,
                prompt_type=prompt_type,
                output_language=output_language,
                source_hash=source_hash,
                prompts=dict(prompts),
            )
            self.session.add(record)
        else:
            record.source_hash = source_hash
            record.prompts = dict(prompts)
        if commit:
            self.session.commit()
            self.session.refresh(record)
        else:
            self.session.flush()
        return record

    def expire_all(self) -> None:
        self.session.expire_all()

    def commit(self) -> None:
        self.session.commit()

    def rollback(self) -> None:
        self.session.rollback()
