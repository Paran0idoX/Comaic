"""参考图正向 Prompt 生成的本地模型替身；只用于测试，禁止调用真实配置模型。"""

from __future__ import annotations

from typing import Any

from backend.models.enums import ImagePromptType, ResolvedOutputLanguage, VisualEntityType


class FakeReferencePromptAgent:
    """按实体类型直接生成各视角正向参考图 Prompt，并记录调用轨迹。"""

    def __init__(
        self,
        calls: list[dict[str, Any]] | None = None,
        session=None,
        output_language: ResolvedOutputLanguage = ResolvedOutputLanguage.ENGLISH,
        **_kwargs,
    ):
        self.calls = calls if calls is not None else []
        self.session = session
        self.output_language = output_language

    async def generate(
        self,
        *,
        entity_type: VisualEntityType,
        source_fields: dict[str, Any],
        prompt_type: ImagePromptType,
        output_language: ResolvedOutputLanguage | None = None,
    ) -> dict[str, str]:
        resolved_language = output_language or self.output_language
        if self.session is not None:
            assert not self.session.in_transaction(), "Model calls must release the DB transaction"
        self.calls.append(
            {
                "entity_type": entity_type,
                "source_fields": source_fields,
                "prompt_type": prompt_type,
                "output_language": resolved_language,
            }
        )
        name = str(source_fields.get("name") or "Subject").strip()
        if entity_type == VisualEntityType.CHARACTER:
            appearance = str(source_fields.get("appearance") or "").strip()
            hairstyle = str(
                source_fields.get("default_hairstyle") or source_fields.get("hairstyle") or ""
            ).strip()
            outfit_variant = source_fields.get("outfit_variant") or {}
            if isinstance(outfit_variant, dict) and outfit_variant:
                garments = ", ".join(str(x) for x in (outfit_variant.get("garment_components") or []) if x)
                clothing = garments or str(outfit_variant.get("name") or "").strip()
                accessories = ", ".join(str(x) for x in (outfit_variant.get("accessories") or []) if x)
                color_palette = ", ".join(str(x) for x in (outfit_variant.get("colors") or []) if x)
            else:
                clothing = str(
                    source_fields.get("default_clothing") or source_fields.get("clothing") or ""
                ).strip()
                accessories = str(
                    source_fields.get("default_accessories") or source_fields.get("accessories") or ""
                ).strip()
                color_palette = str(
                    source_fields.get("default_color_palette") or source_fields.get("color_palette") or ""
                ).strip()
            face_parts = [p for p in (f"Portrait of {name}", appearance, hairstyle) if p]
            body_parts = [p for p in (f"Full body of {name}", appearance, hairstyle, clothing, accessories, color_palette) if p]
            side_parts = [p for p in (f"Side profile of {name}", hairstyle, clothing, accessories) if p]
            back_parts = [p for p in (f"Rear view of {name}", hairstyle, clothing, accessories) if p]
            return {
                "identity_face": ", ".join(face_parts),
                "identity_full_body": ", ".join(body_parts),
                "identity_side": ", ".join(side_parts),
                "identity_back": ", ".join(back_parts),
            }
        if entity_type == VisualEntityType.SCENE:
            parts = [
                f"Empty architectural scene of {name}",
                str(source_fields.get("environment_details") or "").strip(),
                ", ".join(str(x) for x in (source_fields.get("landmarks") or []) if x),
                str(source_fields.get("color_palette") or "").strip(),
            ]
            return {"scene_master": ", ".join(p for p in parts if p)}
        parts = [
            f"Isolated prop study of {name}",
            str(source_fields.get("description") or "").strip(),
        ]
        return {"prop_reference": ", ".join(p for p in parts if p)}
