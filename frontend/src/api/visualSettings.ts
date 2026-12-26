import { currentDrawing, request } from './http'

export type ApprovalStatus = 'draft' | 'approved' | 'archived'
export type CharacterVisualType = 'realistic_human' | 'stylized_human' | 'non_human'
export type VisualEntityType = 'character' | 'scene' | 'prop'
export type VisualAssetRole =
  | 'identity_face'
  | 'identity_full_body'
  | 'identity_side'
  | 'identity_back'
  | 'scene_master'
  | 'prop_reference'

export type ProjectScene = {
  id: number
  project_id: number
  scene_key: string
  name: string
  location_type: string
  environment_details: string
  color_palette: string
  landmarks: unknown[]
  spatial_relations: Record<string, unknown>
  camera_presets: unknown[]
  source: 'ai' | 'manual' | string
  status: ApprovalStatus
  approved_at: string | null
  created_at: string
  updated_at: string
}

export type ProjectSceneCreatePayload = {
  scene_key?: string | null
  name: string
  location_type?: string
  environment_details?: string
  color_palette?: string
  landmarks?: unknown[]
  spatial_relations?: Record<string, unknown>
  camera_presets?: unknown[]
  status?: ApprovalStatus
}

export type ProjectSceneUpdatePayload = {
  name?: string
  location_type?: string
  environment_details?: string
  color_palette?: string
  landmarks?: unknown[]
  spatial_relations?: Record<string, unknown>
  camera_presets?: unknown[]
}

export type ProjectProp = {
  id: number
  project_id: number
  prop_key: string
  name: string
  description: string
  status: ApprovalStatus
  approved_at: string | null
  created_at: string
  updated_at: string
}

export type ProjectPropCreatePayload = {
  prop_key?: string | null
  name: string
  description?: string
  status?: ApprovalStatus
}

export type ProjectPropUpdatePayload = {
  name?: string
  description?: string
}

export type OutfitVariant = {
  id: number
  project_id: number
  character_id: number
  key: string
  version: number
  name: string
  garment_components: unknown[]
  layer_order: unknown[]
  colors: unknown[]
  materials: unknown[]
  patterns: unknown[]
  accessories: unknown[]
  trigger_tokens: unknown[]
  status: ApprovalStatus
  approved_at: string | null
  created_at: string
  updated_at: string
}

export type VisualAsset = {
  id: number
  project_id: number
  entity_type: VisualEntityType
  character_id: number | null
  scene_id: number | null
  prop_id: number | null
  outfit_variant_id: number | null
  role: VisualAssetRole
  object_id: number
  object_url: string
  mime_type: string | null
  sha256: string
  width: number | null
  height: number | null
  version: number
  status: ApprovalStatus
  source: string
  source_image_id: number | null
  derived_from_asset_id: number | null
  approved_at: string | null
  created_at: string
  updated_at: string
}

export const updateCharacterVisualType = (
  characterId: number,
  visualType: CharacterVisualType,
): Promise<{ id: number; visual_type: CharacterVisualType }> =>
  request(`/api/visual-settings/characters/${characterId}/visual-type`, {
    method: 'PUT',
    body: JSON.stringify({ visual_type: visualType }),
  })

export const listStoryScenes = (
  projectId: number,
  options: { includeArchived?: boolean } = {},
): Promise<ProjectScene[]> =>
  request(`/api/story-settings/projects/${projectId}/scenes`, {
    query: {
      include_archived: options.includeArchived ? true : undefined,
    },
  })

export const createStoryScene = (
  projectId: number,
  payload: ProjectSceneCreatePayload,
): Promise<ProjectScene> =>
  request(`/api/story-settings/projects/${projectId}/scenes`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const listProjectScenes = (
  projectId: number,
  options: { includeArchived?: boolean } = {},
): Promise<ProjectScene[]> =>
  request(`/api/visual-settings/projects/${projectId}/scenes`, {
    query: {
      include_archived: options.includeArchived ? true : undefined,
    },
  })

export const createProjectScene = (
  projectId: number,
  payload: ProjectSceneCreatePayload,
): Promise<ProjectScene> =>
  request(`/api/visual-settings/projects/${projectId}/scenes`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const updateProjectScene = (
  sceneId: number,
  payload: ProjectSceneUpdatePayload,
): Promise<ProjectScene> =>
  request(`/api/visual-settings/scenes/${sceneId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const setProjectSceneStatus = (
  sceneId: number,
  status: ApprovalStatus,
): Promise<ProjectScene> =>
  request(`/api/visual-settings/scenes/${sceneId}/status`, {
    method: 'POST',
    body: JSON.stringify({ status }),
  })

export type OutfitUsageBinding = {
  id: number
  script_id?: number
  section_no?: number
  character_id?: number
  name?: string
}

export type OutfitUsage = {
  id: number
  status: ApprovalStatus
  binding_count: number
  bindings: OutfitUsageBinding[]
}

export type SceneUsageScript = {
  id: number
  title: string
  section_nos: number[]
}

export type SceneUsage = {
  id: number
  binding_count: number
  asset_count: number
  scripts: SceneUsageScript[]
}

export type PropUsage = {
  id: number
  asset_count: number
  task_count: number
}

export const getSceneUsage = (sceneId: number): Promise<SceneUsage> =>
  request(`/api/visual-settings/scenes/${sceneId}/usage`)

export const deleteProjectScene = (sceneId: number): Promise<void> =>
  request(`/api/visual-settings/scenes/${sceneId}`, { method: 'DELETE' })

export const listProjectProps = (
  projectId: number,
  options: { includeArchived?: boolean } = {},
): Promise<ProjectProp[]> =>
  request(`/api/visual-settings/projects/${projectId}/props`, {
    query: {
      include_archived: options.includeArchived ? true : undefined,
    },
  })

export const createProjectProp = (
  projectId: number,
  payload: ProjectPropCreatePayload,
): Promise<ProjectProp> =>
  request(`/api/visual-settings/projects/${projectId}/props`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const updateProjectProp = (
  propId: number,
  payload: ProjectPropUpdatePayload,
): Promise<ProjectProp> =>
  request(`/api/visual-settings/props/${propId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const setProjectPropStatus = (
  propId: number,
  status: ApprovalStatus,
): Promise<ProjectProp> =>
  request(`/api/visual-settings/props/${propId}/status`, {
    method: 'POST',
    body: JSON.stringify({ status }),
  })

export const getPropUsage = (propId: number): Promise<PropUsage> =>
  request(`/api/visual-settings/props/${propId}/usage`)

export const deleteProjectProp = (propId: number): Promise<void> =>
  request(`/api/visual-settings/props/${propId}`, { method: 'DELETE' })

export const listOutfits = (
  projectId: number,
  options: { characterId?: number } = {},
): Promise<OutfitVariant[]> =>
  request(`/api/visual-settings/projects/${projectId}/outfits`, {
    query: {
      character_id: options.characterId,
    },
  })

export const createOutfit = (
  projectId: number,
  payload: Omit<
    OutfitVariant,
    'id' | 'project_id' | 'version' | 'status' | 'approved_at' | 'created_at' | 'updated_at'
  > & {
    apply_to?: {
      section_character_id: number
      script_id: number
      expected_outfit_variant_id: number | null
    }
  },
): Promise<OutfitVariant> => {
  const scope = currentDrawing()
  if(payload.apply_to && scope?.script_id !== payload.apply_to.script_id) throw new Error('drawing.scope')
  return request(`/api/visual-settings/projects/${projectId}/outfits`, {
    method: 'POST',
    body: JSON.stringify(payload.apply_to ? {
      ...payload, apply_to: {...payload.apply_to, script_id: scope!.render_script_id},
    }:payload),
  })
}

export const setOutfitStatus = (
  outfitId: number,
  status: ApprovalStatus,
): Promise<{ id: number; status: ApprovalStatus }> =>
  request(`/api/visual-settings/outfits/${outfitId}/status`, {
    method: 'POST',
    body: JSON.stringify({ status }),
  })

export const getOutfitUsage = (outfitId: number): Promise<OutfitUsage> =>
  request(`/api/visual-settings/outfits/${outfitId}/usage`)

export const deleteOutfitDraft = (outfitId: number): Promise<{ id: number }> =>
  request(`/api/visual-settings/outfits/${outfitId}`, { method: 'DELETE' })

export const assignOutfitVariant = (
  sectionCharacterId: number,
  outfitVariantId: number | null,
): Promise<{ id: number; outfit_variant_id: number | null }> =>
  request(`/api/visual-settings/section-characters/${sectionCharacterId}/outfit`, {
    method: 'PUT',
    body: JSON.stringify({ outfit_variant_id: outfitVariantId }),
  })

export const listVisualAssets = (
  projectId: number,
  filters: {
    entityType?: VisualEntityType
    characterId?: number
    sceneId?: number
    propId?: number
    approvalStatus?: ApprovalStatus
  } = {},
): Promise<VisualAsset[]> =>
  request(`/api/visual-settings/projects/${projectId}/assets`, {
    query: {
      entity_type: filters.entityType,
      character_id: filters.characterId,
      scene_id: filters.sceneId,
      prop_id: filters.propId,
      approval_status: filters.approvalStatus,
    },
  })

export const uploadVisualAsset = (projectId: number, form: FormData): Promise<VisualAsset> =>
  request<VisualAsset>(`/api/visual-settings/projects/${projectId}/assets/upload`, {
    method: 'POST',
    body: form,
  })

export const setVisualAssetStatus = (
  id: number,
  status: ApprovalStatus,
): Promise<VisualAsset> =>
  request(`/api/visual-settings/assets/${id}/status`, {
    method: 'POST',
    body: JSON.stringify({ status }),
  })

export const promoteGeneratedImage = (
  imageId: number,
  payload: {
    entity_type: VisualEntityType
    character_id?: number | null
    scene_id?: number | null
    prop_id?: number | null
    outfit_variant_id?: number | null
    role: VisualAssetRole
    approve: boolean
  },
): Promise<VisualAsset> =>
  request(`/api/visual-settings/images/${imageId}/promote`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const saveDrawingAppearance = (id:number, appearance:string, expected_updated_at:string) =>
  request<import('./outline').ProjectCharacter>('/api/visual-settings/characters/'+id+'/appearance',{
    method:'PATCH',body:JSON.stringify({appearance,expected_updated_at}),
  })
