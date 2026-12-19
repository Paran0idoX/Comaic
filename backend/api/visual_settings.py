"""画面设定 API：统一管理项目级固定场景、物品、服装造型版本与强类型参考原图。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile, status
from sqlalchemy.orm import Session

from pydantic import AwareDatetime, BaseModel, Field
from backend.api.drawings import authoring_only, require_drawing
from backend.api.schemas.visual_settings import (
    ApprovalRequest,
    AssignOutfitRequest,
    CharacterVisualTypeResponse,
    OutfitVariantCreateRequest,
    OutfitVariantResponse,
    ProjectPropCreateRequest,
    ProjectPropResponse,
    ProjectPropUpdateRequest,
    ProjectPropUsageResponse,
    ProjectSceneCreateRequest,
    ProjectSceneResponse,
    ProjectSceneUpdateRequest,
    ProjectSceneUsageResponse,
    PromoteImageRequest,
    UpdateCharacterVisualTypeRequest,
    VisualAssetResponse,
)
from backend.db.session import get_session
from backend.i18n.errors import http_exception
from backend.i18n.locale import request_locale
from backend.models.comic import (
    OutfitVariant,
    ProjectProp,
    ProjectScene,
    VisualAsset,
)
from backend.models.enums import (
    ApprovalStatus,
    VisualAssetRole,
    VisualEntityType,
)
from backend.repositories.visual_settings_repository import VisualSettingsRepository
from backend.services.visual_settings_service import (
    MAX_ASSET_BYTES,
    VisualSettingsService,
)
from backend.storage import object_url


story_router = APIRouter(prefix="/api/story-settings", tags=["scripts"], dependencies=[Depends(authoring_only)])
router = APIRouter(prefix="/api/visual-settings", tags=["visual-settings"])


def scene_response(item: ProjectScene) -> ProjectSceneResponse:
    return ProjectSceneResponse(
        id=item.id,
        project_id=item.project_id,
        scene_key=item.scene_key,
        name=item.name,
        location_type=item.location_type,
        environment_details=item.environment_details,
        color_palette=item.color_palette,
        landmarks=list(item.landmarks or []),
        spatial_relations=dict(item.spatial_relations or {}),
        camera_presets=list(item.camera_presets or []),
        source=item.source,
        status=item.status,
        approved_at=item.approved_at,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def prop_response(item: ProjectProp) -> ProjectPropResponse:
    return ProjectPropResponse(
        id=item.id,
        project_id=item.project_id,
        prop_key=item.prop_key,
        name=item.name,
        description=item.description,
        status=item.status,
        approved_at=item.approved_at,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def outfit_response(item: OutfitVariant) -> OutfitVariantResponse:
    return OutfitVariantResponse(
        id=item.id,
        project_id=item.project_id,
        character_id=item.character_id,
        key=item.key,
        version=item.version,
        name=item.name,
        garment_components=list(item.garment_components or []),
        layer_order=list(item.layer_order or []),
        colors=list(item.colors or []),
        materials=list(item.materials or []),
        patterns=list(item.patterns or []),
        accessories=list(item.accessories or []),
        trigger_tokens=list(item.trigger_tokens or []),
        status=item.status,
        approved_at=item.approved_at,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def asset_response(item: VisualAsset) -> VisualAssetResponse:
    return VisualAssetResponse(
        id=item.id,
        project_id=item.project_id,
        entity_type=item.entity_type,
        character_id=item.character_id,
        scene_id=item.scene_id,
        prop_id=item.prop_id,
        outfit_variant_id=item.outfit_variant_id,
        role=item.role,
        object_id=item.object_id,
        object_url=object_url(item.object_id) or "",
        mime_type=item.mime_type,
        sha256=item.sha256,
        width=item.width,
        height=item.height,
        version=item.version,
        status=item.status,
        source=item.source.value,
        source_image_id=item.source_image_id,
        derived_from_asset_id=item.derived_from_asset_id,
        approved_at=item.approved_at,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


# ------------------------------------------------------------------
# 角色视觉类型
# ------------------------------------------------------------------


@router.put(
    "/characters/{character_id}/visual-type",
    response_model=CharacterVisualTypeResponse, dependencies=[Depends(require_drawing)])
def update_character_visual_type(
    character_id: int,
    payload: UpdateCharacterVisualTypeRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> CharacterVisualTypeResponse:
    service = VisualSettingsService(VisualSettingsRepository(db_session))
    try:
        character = service.update_character_visual_type(
            character_id=character_id,
            visual_type=payload.visual_type,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return CharacterVisualTypeResponse(
        id=character.id,
        visual_type=character.visual_type,
    )


# ------------------------------------------------------------------
# ProjectScene
# ------------------------------------------------------------------


@story_router.get("/projects/{project_id}/scenes", response_model=list[ProjectSceneResponse])
@router.get("/projects/{project_id}/scenes", response_model=list[ProjectSceneResponse], dependencies=[Depends(require_drawing)])
def list_scenes(
    project_id: int,
    request: Request,
    include_archived: bool = False,
    session: Session = Depends(get_session),
) -> list[ProjectSceneResponse]:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        items = service.list_scenes(
            project_id=project_id,
            include_archived=include_archived,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return [scene_response(item) for item in items]


@story_router.post(
    "/projects/{project_id}/scenes",
    response_model=ProjectSceneResponse,
    status_code=status.HTTP_201_CREATED,
)
@router.post(
    "/projects/{project_id}/scenes",
    response_model=ProjectSceneResponse,
    status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_drawing)])
def create_scene(
    project_id: int,
    payload: ProjectSceneCreateRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> ProjectSceneResponse:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        item = service.create_scene(project_id=project_id, **payload.model_dump())
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return scene_response(item)


@router.put("/scenes/{scene_id}", response_model=ProjectSceneResponse, dependencies=[Depends(require_drawing)])
def update_scene(
    scene_id: int,
    payload: ProjectSceneUpdateRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> ProjectSceneResponse:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        item = service.update_scene(
            scene_id=scene_id, **payload.model_dump(exclude_unset=True)
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return scene_response(item)


@router.post("/scenes/{scene_id}/status", response_model=ProjectSceneResponse, dependencies=[Depends(require_drawing)])
def set_scene_status(
    scene_id: int,
    payload: ApprovalRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> ProjectSceneResponse:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        item = service.set_scene_status(scene_id=scene_id, status=payload.status)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return scene_response(item)


@router.get("/scenes/{scene_id}/usage", response_model=ProjectSceneUsageResponse, dependencies=[Depends(require_drawing)])
def scene_usage(
    scene_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> ProjectSceneUsageResponse:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        return ProjectSceneUsageResponse.model_validate(
            service.scene_usage(scene_id=scene_id)
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc


@router.delete("/scenes/{scene_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_drawing)])
def delete_scene(
    scene_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        service.delete_scene(scene_id=scene_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------
# ProjectProp
# ------------------------------------------------------------------


@router.get("/projects/{project_id}/props", response_model=list[ProjectPropResponse], dependencies=[Depends(require_drawing)])
def list_props(
    project_id: int,
    request: Request,
    include_archived: bool = False,
    session: Session = Depends(get_session),
) -> list[ProjectPropResponse]:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        items = service.list_props(
            project_id=project_id,
            include_archived=include_archived,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return [prop_response(item) for item in items]


@router.post(
    "/projects/{project_id}/props",
    response_model=ProjectPropResponse,
    status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_drawing)])
def create_prop(
    project_id: int,
    payload: ProjectPropCreateRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> ProjectPropResponse:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        item = service.create_prop(project_id=project_id, **payload.model_dump())
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return prop_response(item)


@router.put("/props/{prop_id}", response_model=ProjectPropResponse, dependencies=[Depends(require_drawing)])
def update_prop(
    prop_id: int,
    payload: ProjectPropUpdateRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> ProjectPropResponse:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        item = service.update_prop(
            prop_id=prop_id, **payload.model_dump(exclude_unset=True)
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return prop_response(item)


@router.post("/props/{prop_id}/status", response_model=ProjectPropResponse, dependencies=[Depends(require_drawing)])
def set_prop_status(
    prop_id: int,
    payload: ApprovalRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> ProjectPropResponse:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        item = service.set_prop_status(prop_id=prop_id, status=payload.status)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return prop_response(item)


@router.get("/props/{prop_id}/usage", response_model=ProjectPropUsageResponse, dependencies=[Depends(require_drawing)])
def prop_usage(
    prop_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> ProjectPropUsageResponse:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        return ProjectPropUsageResponse.model_validate(
            service.prop_usage(prop_id=prop_id)
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc


@router.delete("/props/{prop_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_drawing)])
def delete_prop(
    prop_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> Response:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        service.delete_prop(prop_id=prop_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------
# OutfitVariant
# ------------------------------------------------------------------


@router.get("/projects/{project_id}/outfits", response_model=list[OutfitVariantResponse], dependencies=[Depends(require_drawing)])
def list_outfits(
    project_id: int,
    request: Request,
    character_id: int | None = None,
    session: Session = Depends(get_session),
) -> list[OutfitVariantResponse]:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        items = service.list_outfits(
            project_id=project_id,
            character_id=character_id,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return [outfit_response(item) for item in items]


@router.post(
    "/projects/{project_id}/outfits",
    response_model=OutfitVariantResponse,
    status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_drawing)])
def create_outfit(
    project_id: int,
    payload: OutfitVariantCreateRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> OutfitVariantResponse:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        item = service.create_outfit(project_id=project_id, **payload.model_dump())
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return outfit_response(item)


@router.post("/outfits/{outfit_id}/status", dependencies=[Depends(require_drawing)])
def set_outfit_status(
    outfit_id: int,
    payload: ApprovalRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> dict:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        item = service.set_outfit_status(outfit_id=outfit_id, status=payload.status)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return {"id": item.id, "status": item.status.value}


@router.get("/outfits/{outfit_id}/usage", dependencies=[Depends(require_drawing)])
def outfit_usage(
    outfit_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> dict:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        return service.outfit_usage(outfit_id=outfit_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc


@router.delete("/outfits/{outfit_id}", dependencies=[Depends(require_drawing)])
def delete_outfit_draft(
    outfit_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> dict:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        return service.delete_outfit_draft(outfit_id=outfit_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc


@router.put("/section-characters/{section_character_id}/outfit", dependencies=[Depends(require_drawing)])
def assign_outfit(
    section_character_id: int,
    payload: AssignOutfitRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> dict:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        item = service.assign_outfit(
            section_character_id=section_character_id,
            outfit_variant_id=payload.outfit_variant_id,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return {"id": item.id, "outfit_variant_id": item.outfit_variant_id}


# ------------------------------------------------------------------
# VisualAsset
# ------------------------------------------------------------------


@router.get("/projects/{project_id}/assets", response_model=list[VisualAssetResponse], dependencies=[Depends(require_drawing)])
def list_assets(
    project_id: int,
    request: Request,
    entity_type: VisualEntityType | None = None,
    character_id: int | None = None,
    scene_id: int | None = None,
    prop_id: int | None = None,
    approval_status: ApprovalStatus | None = None,
    session: Session = Depends(get_session),
) -> list[VisualAssetResponse]:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        items = service.list_assets(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            status=approval_status,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return [asset_response(item) for item in items]


@router.post(
    "/projects/{project_id}/assets/upload",
    response_model=VisualAssetResponse,
    status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_drawing)])
def upload_asset(
    project_id: int,
    request: Request,
    file: UploadFile = File(...),
    entity_type: VisualEntityType = Form(...),
    role: VisualAssetRole = Form(...),
    character_id: int | None = Form(None),
    scene_id: int | None = Form(None),
    prop_id: int | None = Form(None),
    outfit_variant_id: int | None = Form(None),
    approve: bool = Form(False),
    session: Session = Depends(get_session),
) -> VisualAssetResponse:
    """上传视觉资产原图；保持同步定义使 FastAPI 在线程池中执行 PIL 解码与对象写入。"""

    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        content = file.file.read(MAX_ASSET_BYTES + 1)
        item = service.upload_asset(
            project_id=project_id,
            entity_type=entity_type,
            character_id=character_id,
            scene_id=scene_id,
            prop_id=prop_id,
            outfit_variant_id=outfit_variant_id,
            role=role,
            content=content,
            approve=approve,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    finally:
        file.file.close()
    return asset_response(item)


@router.post("/assets/{asset_id}/status", response_model=VisualAssetResponse, dependencies=[Depends(require_drawing)])
def set_asset_status(
    asset_id: int,
    payload: ApprovalRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> VisualAssetResponse:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        item = service.set_asset_status(asset_id=asset_id, status=payload.status)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return asset_response(item)


@router.post("/images/{image_id}/promote", response_model=VisualAssetResponse, dependencies=[Depends(require_drawing)])
def promote_image(
    image_id: int,
    payload: PromoteImageRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> VisualAssetResponse:
    service = VisualSettingsService(VisualSettingsRepository(session))
    try:
        item = service.promote_image(image_id=image_id, **payload.model_dump())
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return asset_response(item)


class AppearanceRequest(BaseModel, extra="forbid"):
    appearance: str = Field(min_length=1, max_length=4000)
    expected_updated_at: AwareDatetime


@router.patch("/characters/{character_id}/appearance", dependencies=[Depends(require_drawing)])
def save_appearance(character_id: int, body: AppearanceRequest, session: Session = Depends(get_session)):
    from backend.api.serializers.outline import project_character_to_response
    from backend.repositories.drawing_repository import DrawingRepository
    character = DrawingRepository(session).update_appearance(character_id, body.expected_updated_at, body.appearance)
    return project_character_to_response(character)
