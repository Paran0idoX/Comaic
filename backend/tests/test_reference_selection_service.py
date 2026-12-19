from copy import deepcopy

import pytest

from backend.services.references.selection import ReferenceSelectionService


def _asset(
    asset_id: int,
    role: str,
    *,
    version: int = 1,
    outfit_variant_id=None,
    scene_id=None,
) -> dict:
    return {
        "id": asset_id,
        "role": role,
        "version": version,
        "outfit_variant_id": outfit_variant_id,
        "scene_id": scene_id,
        "object_id": asset_id,
        "object_key": f"images/sel/original-{asset_id}.webp",
        "object_url": f"/api/objects/{asset_id}/content",
        "mime_type": "image/webp",
        "width": 400,
        "height": 600,
        "sha256": str(asset_id).zfill(64),
    }


def _character(key="alice", asset_base=0) -> dict:
    return {
        "character_key": key,
        "character_id": asset_base + 1,
        "name": key.title(),
        "identity_assets": [
            _asset(asset_base + index, role)
            for index, role in enumerate(
                ("identity_face", "identity_full_body", "identity_side", "identity_back"),
                1,
            )
        ],
        "outfit": {"variant_id": 7},
        "held_props": [],
    }


def _snapshot() -> dict:
    return {
        "characters": [_character()],
        "scene": {
            "scene_id": 90,
            "scene_key": "room",
            "name": "Room",
            "assets": [_asset(20, "scene_master", scene_id=90)],
        },
        "prop_catalog": [],
    }


def _plan(view="front", framing="full_body") -> dict:
    return {
        "camera": {"shot_type": "wide"},
        "subjects": [
            {
                "character_key": "alice",
                "reference_view": view,
                "reference_framing": framing,
                "depth_order": 1,
                "visible_prop_keys": [],
            }
        ],
        "scene": {"visible_prop_keys": [], "background_visible": True},
    }


@pytest.mark.parametrize(
    "view,framing,roles",
    [
        ("front", "face", ["identity_face", "identity_full_body"]),
        ("front", "half_body", ["identity_face", "identity_full_body"]),
        ("front", "full_body", ["identity_full_body", "identity_face"]),
        ("side", "full_body", ["identity_side", "identity_full_body", "identity_face"]),
        (
            "back",
            "full_body",
            ["identity_back", "identity_full_body", "identity_side"],
        ),
    ],
)
def test_reference_roles_follow_fixed_fallback_order_before_latest_version(
    view, framing, roles
) -> None:
    snapshot = _snapshot()
    for offset, expected in enumerate(roles):
        remaining = roles[offset:]
        snapshot["characters"][0]["identity_assets"] = [
            _asset(index + 1, role, version=index + 1)
            for index, role in enumerate(remaining)
        ]
        selected = ReferenceSelectionService.select(
            snapshot=snapshot, shot_plan=_plan(view, framing)
        )
        assert selected["items"][0]["role"] == expected
        assert selected["items"][0]["is_required"] is True
        if offset:
            assert (
                selected["fallbacks"][0]["reason_code"]
                == "reference.selection.identity_fallback"
            )


def test_unknown_framing_uses_full_body_and_explicit_back_view_skips_face() -> None:
    plan = _plan("unknown", "unknown")
    selected = ReferenceSelectionService.select(snapshot=_snapshot(), shot_plan=plan)
    assert selected["items"][0]["role"] == "identity_full_body"
    back_plan = _plan("back", "full_body")
    selected_back = ReferenceSelectionService.select(snapshot=_snapshot(), shot_plan=back_plan)
    assert selected_back["items"][0]["role"] == "identity_back"
    assert not any(item["role"] == "identity_face" for item in selected_back["items"])


def test_half_body_prioritizes_face_primary_and_attaches_matching_body_auxiliary() -> None:
    """半身镜头优先将清晰脸部作为主参考，同时附带对应造型的全身图作辅助穿搭锚点；纯脸部特写不附带全身图。"""
    snapshot = _snapshot()
    half_selected = ReferenceSelectionService.select(
        snapshot=snapshot, shot_plan=_plan("three_quarter", "half_body")
    )
    char_items = [
        item for item in half_selected["items"] if item["owner"]["category"] == "character"
    ]
    assert [item["role"] for item in char_items] == ["identity_face", "identity_full_body"]
    assert char_items[0]["is_primary"] is True
    assert char_items[1]["is_primary"] is False
    assert char_items[1]["reason_code"] == "reference.selection.body_outfit_detail"

    face_selected = ReferenceSelectionService.select(
        snapshot=snapshot, shot_plan=_plan("front", "face")
    )
    face_char_items = [
        item for item in face_selected["items"] if item["owner"]["category"] == "character"
    ]
    assert [item["role"] for item in face_char_items] == ["identity_face"]


@pytest.mark.parametrize(
    "view,framing",
    [
        ("front", "face"),
        ("front", "half_body"),
        ("side", "full_body"),
        ("back", "full_body"),
    ],
)
def test_unknown_character_role_is_never_selected_even_when_latest_or_only_reference(
    view, framing
):
    snapshot = _snapshot()
    unknown_role = _asset(99, "unknown_role", version=999)
    snapshot["characters"][0]["identity_assets"].append(unknown_role)
    original = deepcopy(snapshot)
    selected = ReferenceSelectionService.select(
        snapshot=snapshot, shot_plan=_plan(view, framing)
    )
    assert all(
        item["asset_id"] != 99 and item["role"] != "unknown_role"
        for item in selected["items"]
    )
    assert snapshot == original
    snapshot["characters"][0]["identity_assets"] = [unknown_role]
    selected = ReferenceSelectionService.select(
        snapshot=snapshot, shot_plan=_plan(view, framing)
    )
    assert not any(
        item["owner"]["category"] == "character" for item in selected["items"]
    )
    assert any(
        item["code"] == "image_spec.identity_asset_missing"
        for item in selected["warnings"]
    )


def test_changed_outfit_excludes_marked_old_body_but_unscoped_body_keeps_identity_only_use() -> None:
    snapshot = _snapshot()
    snapshot["characters"][0]["identity_assets"] = [
        _asset(1, "identity_full_body", version=99, outfit_variant_id=8),
        _asset(2, "identity_full_body", version=2),
        _asset(4, "identity_face"),
    ]
    selected = ReferenceSelectionService.select(snapshot=snapshot, shot_plan=_plan())
    assert selected["items"][0]["asset_id"] == 2
    assert selected["items"][0]["purpose"] == "identity"
    assert "confirmed clothing" in selected["items"][0]["reason"]
    assert {
        item["asset_id"]
        for item in selected["omitted"]
        if item["reason_code"] == "reference.selection.outfit_mismatch"
    } == {1}
    assert (
        selected["fallbacks"][0]["reason_code"]
        == "reference.selection.outfit_unspecified"
    )


def test_order_is_depth_then_key_for_all_primary_images_then_auxiliary_scene_and_props() -> None:
    snapshot = _snapshot()
    snapshot["characters"] = [_character("alice"), _character("bob", 10)]
    snapshot["prop_catalog"] = [
        {
            "id": 55,
            "key": "key",
            "name": "Brass key",
            "assets": [_asset(31, "prop_reference")],
        }
    ]
    plan = _plan()
    plan["subjects"].append({**plan["subjects"][0], "character_key": "bob", "depth_order": 0})
    plan["scene"]["visible_prop_keys"] = ["key"]
    selected = ReferenceSelectionService.select(snapshot=snapshot, shot_plan=plan)
    assert [
        (item["owner"]["key"], item["is_primary"]) for item in selected["items"]
    ] == [
        ("bob", True),
        ("alice", True),
        ("bob", False),
        ("alice", False),
        ("room", True),
        ("key", True),
    ]
    assert [item["order"] for item in selected["items"]] == list(range(1, 7))
    reordered = deepcopy(snapshot)
    reordered["characters"].reverse()
    for character in reordered["characters"]:
        character["identity_assets"].reverse()
    assert (
        selected["items"]
        == ReferenceSelectionService.select(snapshot=reordered, shot_plan=plan)["items"]
    )
    assert selected["items"][0]["object_key"] == "images/sel/original-12.webp"
    assert selected["items"][0]["width"] == 400


def test_scene_selects_latest_asset_and_hidden_background_omits_it() -> None:
    snapshot = _snapshot()
    snapshot["scene"]["assets"] = [
        _asset(20, "scene_master", version=1, scene_id=90),
        _asset(21, "scene_master", version=2, scene_id=90),
    ]
    selected = ReferenceSelectionService.select(snapshot=snapshot, shot_plan=_plan())
    assert [
        item["asset_id"] for item in selected["items"] if item["purpose"] == "scene"
    ] == [21]
    assert next(
        item for item in selected["items"] if item["purpose"] == "scene"
    )["owner"] == {"category": "scene", "id": 90, "key": "room", "name": "Room"}
    assert {
        item["asset_id"]
        for item in selected["omitted"]
        if item["reason_code"] == "reference.selection.not_needed"
        and item["owner"]["category"] == "scene"
    } == {20}

    plan = _plan()
    plan["scene"]["background_visible"] = False
    selected = ReferenceSelectionService.select(snapshot=snapshot, shot_plan=plan)
    assert not any(item["purpose"] == "scene" for item in selected["items"])
    assert selected["warnings"] == []
    assert any(
        item["reason_code"] == "reference.selection.background_not_visible"
        for item in selected["omitted"]
    )


def test_visible_catalog_props_only_and_latest_confirmed_variant_are_selected() -> None:
    snapshot = _snapshot()
    snapshot["characters"][0]["held_props"] = ["hidden"]
    snapshot["prop_catalog"] = [
        {
            "key": "key",
            "name": "Key",
            "assets": [
                _asset(30, "prop_reference", version=2),
                _asset(31, "prop_reference", version=2),
            ],
        },
        {"key": "hidden", "name": "Hidden", "assets": [_asset(32, "prop_reference")]},
        {"key": "missing", "name": "Missing", "assets": []},
    ]
    plan = _plan()
    plan["subjects"][0]["visible_prop_keys"] = ["key"]
    plan["scene"]["visible_prop_keys"] = ["missing", "outside_catalog"]
    selected = ReferenceSelectionService.select(snapshot=snapshot, shot_plan=plan)
    assert [
        item["asset_id"] for item in selected["items"] if item["purpose"] == "prop"
    ] == [31]
    assert {item["code"] for item in selected["warnings"]} == {
        "image_spec.prop_asset_missing",
        "reference.selection.prop_unknown",
    }


def test_back_prefers_matching_outfit_identity_back_and_never_adds_face_detail() -> None:
    snapshot = _snapshot()
    snapshot["characters"][0]["identity_assets"].append(
        _asset(41, "identity_back", version=1, outfit_variant_id=7)
    )
    selected = ReferenceSelectionService.select(
        snapshot=snapshot, shot_plan=_plan("back")
    )
    char_items = [
        item for item in selected["items"] if item["owner"]["category"] == "character"
    ]
    assert [item["role"] for item in char_items] == ["identity_back"]
    assert char_items[0]["asset_id"] == 41


def test_back_view_does_not_fallback_to_frontal_identity_face() -> None:
    """背面视角仅剩正面脸图时不再回退传脸图，避免正面大头照污染背面镜头。"""
    snapshot = _snapshot()
    snapshot["characters"][0]["identity_assets"] = [_asset(1, "identity_face")]
    selected = ReferenceSelectionService.select(
        snapshot=snapshot, shot_plan=_plan("back", "full_body")
    )
    assert not any(item["owner"]["category"] == "character" for item in selected["items"])
    assert any(
        item["code"] == "image_spec.identity_asset_missing"
        for item in selected["warnings"]
    )
    assert {
        item["asset_id"]
        for item in selected["omitted"]
        if item["reason_code"] == "reference.selection.not_needed"
    } == {1}


def test_scene_omits_assets_from_other_scene_id_and_warns_when_none_match() -> None:
    snapshot = _snapshot()
    snapshot["scene"]["assets"] = [
        _asset(20, "scene_master", version=1, scene_id=90),
        _asset(24, "scene_master", version=2, scene_id=None),
        _asset(25, "scene_master", version=99, scene_id=91),
    ]
    selected = ReferenceSelectionService.select(snapshot=snapshot, shot_plan=_plan())
    assert [
        item["asset_id"] for item in selected["items"] if item["purpose"] == "scene"
    ] == [24]
    assert {
        item["asset_id"]
        for item in selected["omitted"]
        if item["reason_code"] == "reference.selection.scene_scope_mismatch"
    } == {25}

    snapshot["scene"]["assets"] = [_asset(25, "scene_master", version=99, scene_id=91)]
    selected = ReferenceSelectionService.select(snapshot=snapshot, shot_plan=_plan())
    assert not any(item["purpose"] == "scene" for item in selected["items"])
    assert any(
        item["code"] == "image_spec.scene_asset_missing"
        for item in selected["warnings"]
    )
