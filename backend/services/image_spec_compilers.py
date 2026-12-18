"""模型无关 ImageSpec 确定性组装器：组合参考选图、能力声明与 ShotPlanner 正向 Prompt。"""

from dataclasses import dataclass
from typing import Any

from backend.models.enums import (
    ImagePromptType,
    ReferencePurpose,
    ResolvedOutputLanguage,
    SubjectReferenceView,
    VisualAssetRole,
    VisualEntityType,
    WorkflowCapability,
)
from backend.services.references.selection import IDENTITY_ROLES, ReferenceSelectionService
from backend.utils.json_utils import canonical_hash
from backend.utils.output_language import coerce_resolved_output_language


IDENTITY_REFERENCE_ROLES = IDENTITY_ROLES
SCENE_REFERENCE_ROLES = {
    VisualAssetRole.SCENE_MASTER.value,
    VisualAssetRole.PROP_REFERENCE.value,
}
CONTROL_CAPABILITY_BY_ROLE = {
    "pose": WorkflowCapability.POSE.value,
    "depth": WorkflowCapability.DEPTH.value,
    "canny": WorkflowCapability.CANNY.value,
    "lineart": WorkflowCapability.LINEART.value,
}


@dataclass(frozen=True)
class CompiledImageSpec:
    spec: dict[str, Any]
    positive_prompt: str
    required_capabilities: list[str]
    warnings: list[dict[str, Any]]
    spec_hash: str


class BaseImageSpecCompiler:
    """确定性组装单页 ImageSpec：不拼接负向词、不做硬编码英文模板补丁。"""

    compiler_key = "base"
    compiler_version = "20"
    prompt_type = ImagePromptType.NATURAL_LANGUAGE

    def compile(
        self,
        *,
        snapshot: dict[str, Any],
        shot_plan: dict[str, Any],
        source_hash: str,
        reference_plan: dict[str, Any] | None = None,
        output_language: ResolvedOutputLanguage | str = ResolvedOutputLanguage.ENGLISH,
    ) -> CompiledImageSpec:
        resolved_language = coerce_resolved_output_language(
            output_language,
            default=ResolvedOutputLanguage.ENGLISH,
        )
        reference_plan = reference_plan or ReferenceSelectionService.select(
            snapshot=snapshot,
            shot_plan=shot_plan,
        )
        warnings = [dict(item) for item in reference_plan.get("warnings", [])]
        warnings.extend(
            dict(item)
            for item in shot_plan.get("warnings", [])
            if isinstance(item, dict)
        )

        subjects = self._subjects(snapshot, shot_plan, reference_plan)
        scene = self._scene(snapshot, shot_plan, reference_plan)
        capabilities = self._required_capabilities(
            subjects=subjects,
            scene=scene,
            shot_plan=shot_plan,
        )

        positive_prompt = str(shot_plan.get("positive_prompt") or "").strip()
        if not positive_prompt:
            raise ValueError("Compiled positive prompt cannot be empty.")

        prompt = {"positive": positive_prompt}
        spec = {
            "schema_version": 4,
            "source_hash": source_hash,
            "prompt_type": self.prompt_type.value,
            "prompt_language": resolved_language.value,
            "prompt": prompt,
            "subjects": subjects,
            "scene": scene,
            "shot_plan": shot_plan,
            "reference_plan": reference_plan,
            "required_capabilities": capabilities,
            "warnings": warnings,
            "compiler": {
                "key": self.compiler_key,
                "version": self.compiler_version,
            },
        }
        return CompiledImageSpec(
            spec=spec,
            positive_prompt=positive_prompt,
            required_capabilities=capabilities,
            warnings=warnings,
            spec_hash=canonical_hash(spec),
        )

    @staticmethod
    def _is_back_facing(shot: dict[str, Any]) -> bool:
        return shot.get("reference_view") == SubjectReferenceView.BACK.value

    @classmethod
    def _subjects(
        cls,
        snapshot: dict[str, Any],
        shot_plan: dict[str, Any],
        reference_plan: dict[str, Any],
    ) -> list[dict[str, Any]]:
        plans = {item["character_key"]: item for item in shot_plan.get("subjects", [])}
        subjects: list[dict[str, Any]] = []
        for character in snapshot.get("characters", []):
            subject = dict(character)
            subject_plan = plans.get(character["character_key"], {})
            if "visible_prop_keys" in subject_plan:
                subject["held_props"] = [
                    key
                    for key in character.get("held_props", [])
                    if key in subject_plan["visible_prop_keys"]
                ]
            identity_assets = list(character.get("identity_assets", []))
            identity = dict(character.get("identity") or {})
            selected = [
                item
                for item in reference_plan["items"]
                if item["owner"]["category"] == VisualEntityType.CHARACTER.value
                and item["owner"]["key"] == character["character_key"]
            ]
            identity["references"] = [
                item
                for item in selected
                if item["purpose"] == ReferencePurpose.IDENTITY.value
            ]
            subject["identity_assets"] = identity_assets
            subject["identity"] = identity

            outfit = dict(character.get("outfit") or {})
            outfit_assets = list(outfit.get("assets", []))
            outfit["assets"] = outfit_assets
            outfit["references"] = [
                item
                for item in selected
                if item["purpose"] == ReferencePurpose.APPEARANCE.value
            ]
            subject["outfit"] = outfit

            controls: dict[str, dict[str, Any]] = {}
            for asset in identity_assets + outfit_assets:
                role = str(asset.get("role", ""))
                if role in CONTROL_CAPABILITY_BY_ROLE and role not in controls:
                    controls[role] = asset
            subject["controls"] = controls
            subject["props"] = [
                {
                    "prop_key": prop.get("prop_key"),
                    "assets": list(prop.get("assets", [])),
                    "references": [
                        item
                        for item in reference_plan["items"]
                        if item["owner"]["category"] == VisualEntityType.PROP.value
                        and item["owner"]["key"] == prop.get("prop_key")
                    ],
                }
                for prop in character.get("held_prop_assets", [])
                if any(
                    item["owner"]["category"] == VisualEntityType.PROP.value
                    and item["owner"]["key"] == prop.get("prop_key")
                    for item in reference_plan["items"]
                )
            ]
            subject["shot"] = subject_plan
            subjects.append(subject)
        return subjects

    @classmethod
    def _scene(
        cls,
        snapshot: dict[str, Any],
        shot_plan: dict[str, Any],
        reference_plan: dict[str, Any],
    ) -> dict[str, Any]:
        scene = dict(snapshot.get("scene") or {})
        if snapshot.get("scene_conditions") is not None:
            scene["scene_conditions"] = snapshot["scene_conditions"]
        assets = list(scene.get("assets", []))
        scene["assets"] = assets
        scene["references"] = [
            item
            for item in reference_plan["items"]
            if item["owner"]["category"] == VisualEntityType.SCENE.value
        ]
        visible = set((shot_plan.get("scene") or {}).get("visible_prop_keys", []))
        for subject in shot_plan.get("subjects", []):
            visible.update(subject.get("visible_prop_keys", []))
        selected_prop_refs = [
            item
            for item in reference_plan["items"]
            if item["owner"]["category"] == VisualEntityType.PROP.value
        ]
        scene["props"] = [
            {
                "prop_key": prop["key"],
                "name": prop.get("name") or prop["key"],
                "description": prop.get("description", ""),
                "references": [
                    item
                    for item in selected_prop_refs
                    if item["owner"]["key"] == prop["key"]
                ],
            }
            for prop in snapshot.get("prop_catalog", [])
            if prop["key"] in visible
        ]
        scene["controls"] = {
            str(asset["role"]): asset
            for asset in assets
            if str(asset.get("role", "")) in CONTROL_CAPABILITY_BY_ROLE
        }
        scene["shot"] = shot_plan.get("scene") or {}
        return scene

    @staticmethod
    def _required_capabilities(
        *,
        subjects: list[dict[str, Any]],
        scene: dict[str, Any],
        shot_plan: dict[str, Any],
    ) -> list[str]:
        capabilities = {WorkflowCapability.TXT2IMG.value}
        references: list[dict[str, Any]] = []
        controls: dict[str, dict[str, Any]] = {}
        for subject in subjects:
            references.extend((subject.get("identity") or {}).get("references", []))
            references.extend((subject.get("outfit") or {}).get("references", []))
            for prop in subject.get("props", []):
                references.extend(prop.get("references", []))
            controls.update(subject.get("controls", {}))
        references.extend(scene.get("references", []))
        for prop in scene.get("props", []):
            references.extend(prop.get("references", []))
        controls.update(scene.get("controls", {}))
        if references:
            capabilities.add(WorkflowCapability.REFERENCE_IMAGE.value)
        for role in controls:
            capabilities.add(CONTROL_CAPABILITY_BY_ROLE[role])
        capabilities.update(shot_plan.get("control_requirements", []))
        return sorted(capabilities)


class TagImageSpecCompiler(BaseImageSpecCompiler):
    compiler_key = "tag_v1"
    prompt_type = ImagePromptType.TAG


class NaturalLanguageImageSpecCompiler(BaseImageSpecCompiler):
    compiler_key = "natural_language_v1"
    prompt_type = ImagePromptType.NATURAL_LANGUAGE


class HybridImageSpecCompiler(BaseImageSpecCompiler):
    compiler_key = "hybrid_v1"
    prompt_type = ImagePromptType.HYBRID


def compiler_for_prompt_type(prompt_type: ImagePromptType) -> BaseImageSpecCompiler:
    """显式注册三类通用 Prompt 编译器。"""

    if prompt_type == ImagePromptType.TAG:
        return TagImageSpecCompiler()
    if prompt_type == ImagePromptType.NATURAL_LANGUAGE:
        return NaturalLanguageImageSpecCompiler()
    if prompt_type == ImagePromptType.HYBRID:
        return HybridImageSpecCompiler()
    raise ValueError(f"No ImageSpec compiler registered for prompt type: {prompt_type.value}")
