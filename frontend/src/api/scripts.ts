import { request } from './http'
import type { BackgroundJob } from './jobs'
import type { AIOutputLanguage } from './settings'

export type SceneConditions = {
  time_of_day: string
  weather: string
  lighting: string
  atmosphere: string
}

export type ScriptPlanStatus = 'empty' | 'draft' | 'confirmed'
export type PageScriptSource = 'generated' | 'manual'

export type PageCharacterBinding = {
  id: number
  character_id: number
  character_key: string
  name: string
  outfit_variant_id: number | null
}

export type ScriptReviewEvidence = {
  source_path: string
  quote: string
}

export type ScriptPageReviewAnnotation = {
  rule_id: string
  rule_name: string
  reason: string
  source_path: string | null
  target_field: string | null
  quote: string | null
  revision_suggestions: string[]
  evidence?: ScriptReviewEvidence[]
}

export type ComicScript = {
  id: number
  project_id: number
  outline_version_id: number | null
  outline_version_no: number | null
  title: string
  total_pages: number
  user_requirement: string | null
  plan_status: ScriptPlanStatus | string
  plan_confirmed_at: string | null
  section_count: number
  ready_page_count: number
  passed_page_count: number
  last_output_language?: 'zh' | 'en' | null
  generated_image_count?: number
  selected_image_count?: number
  created_at: string
  updated_at: string
}

export type ComicScriptJobResponse = {
  job: BackgroundJob
  script: ComicScript
  skipped_manual_page_nos?: number[]
}

export type CreateComicScriptPayload = {
  outline_version_id?: number | null
  title?: string
  total_pages: number
  user_requirement?: string | null
}

export type UpdateComicScriptPayload = {
  title?: string
  total_pages?: number
  user_requirement?: string | null
}

export type GenerateScriptPlanPayload = {
  user_requirement?: string | null
  output_language?: AIOutputLanguage | null
}

export type SectionCharacterPlanInput = {
  id?: number | null
  character_id: number
  outfit_variant_id?: number | null
  section_role?: string
  current_hairstyle?: string
  current_clothing?: string
  current_accessories?: string
  temporary_changes?: string
}

export type PagePlanInput = {
  page_id?: number | null
  page_no: number
  planned_scene_id: number | null
  plan_beat: string
}

export type SectionPlanInput = {
  id?: number | null
  section_no: number
  page_start: number
  page_end: number
  title: string
  description: string
  scene_ids: number[]
  characters: SectionCharacterPlanInput[]
  page_plans: PagePlanInput[]
}

export type SaveScriptPlanPayload = {
  total_pages?: number | null
  sections: SectionPlanInput[]
}

export type ConfirmScriptPlanResponse = {
  script: ComicScript
  created_outfits: number
  reused_outfits: number
  preserved_outfits: number
  skipped_characters: number
}

export type WriteScriptPagesPayload = {
  section_ids?: number[] | null
  page_nos?: number[] | null
  overwrite_passed?: boolean
  outdated_only?: boolean
  user_requirement?: string | null
  output_language?: AIOutputLanguage | null
}

export type ReviewScriptPagesPayload = {
  expected_pages: Record<number, { page_id: number; plan_version: number }>
  output_language?: AIOutputLanguage | null
}

export type UpdatePageScriptPayload = {
  expected_updated_at: string
  scene_id?: number
  section_character_ids?: number[]
  scene_conditions?: SceneConditions
  visual_description: string
  composition: string
  temporary_state: string
  dialogue: string
}

export type ScriptPage = {
  id: number
  project_id: number
  script_id: number
  section_id: number
  section_no: number | null
  page_no: number
  planned_scene_id: number | null
  planned_scene_key: string | null
  planned_scene_name: string | null
  plan_beat: string
  plan_version: number
  plan_outdated: boolean
  scene_id: number | null
  scene_key: string | null
  scene_name: string | null
  character_keys: string[]
  character_bindings: PageCharacterBinding[]
  scene_conditions: SceneConditions
  visual_description: string | null
  composition: string | null
  temporary_state: string | null
  dialogue: string | null
  status: string
  script_source: PageScriptSource | string
  script_plan_version: number | null
  script_review_status: string
  script_review_error: string | null
  script_review_annotations: ScriptPageReviewAnnotation[]
  created_at: string
  updated_at: string
}

export type ScriptSectionSceneItem = {
  id: number
  project_id: number
  scene_key: string
  name: string
  location_type: string
  environment_details: string
  color_palette: string
  status: string
}

export type ScriptSectionCharacter = {
  id: number
  script_id: number | null
  section_id: number
  section_no: number | null
  character_id: number
  outfit_variant_id: number | null
  character_key: string
  name: string
  section_role: string
  current_hairstyle: string
  current_clothing: string
  current_accessories: string
  temporary_changes: string
  baseline_character: Record<string, unknown> | null
  created_at: string
  updated_at: string
}

export type ScriptSection = {
  id: number
  script_id: number
  section_no: number
  page_start: number
  page_end: number
  title: string
  description: string
  writing_status: string
  error_code: string | null
  scenes: ScriptSectionSceneItem[]
  characters: ScriptSectionCharacter[]
  pages: ScriptPage[]
  created_at: string
  updated_at: string
}

export type SaveScriptPlanImpactSummary = {
  outdated_page_nos: number[]
  stale_spec_page_nos: number[]
}

export type SaveScriptPlanResponse = {
  script: ComicScript
  sections: ScriptSection[]
  impact_summary?: SaveScriptPlanImpactSummary
}

export type DeletedPageImpact = {
  page_id: number
  page_no: number
  has_script: boolean
  image_count: number
  has_selected_image: boolean
}

export type DroppedCharacterBindingImpact = {
  page_no: number
  character_id: number
  character_name: string
}

export type PlanImpactPreviewResponse = {
  deleted_pages: DeletedPageImpact[]
  outdated_page_nos: number[]
  stale_spec_page_nos: number[]
  dropped_character_bindings: DroppedCharacterBindingImpact[]
}

export const listProjectScripts = (
  projectId: number,
  options: { outlineVersionId?: number } = {},
): Promise<ComicScript[]> =>
  request<ComicScript[]>(`/api/projects/${projectId}/scripts`, {
    query: {
      outline_version_id: options.outlineVersionId,
    },
  })

export const createProjectScript = (
  projectId: number,
  payload: CreateComicScriptPayload,
): Promise<ComicScript> =>
  request<ComicScript>(`/api/projects/${projectId}/scripts`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const getScript = (scriptId: number): Promise<ComicScript> =>
  request<ComicScript>(`/api/scripts/${scriptId}`)

export const updateScript = (
  scriptId: number,
  payload: UpdateComicScriptPayload,
): Promise<ComicScript> =>
  request<ComicScript>(`/api/scripts/${scriptId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const deleteScript = (scriptId: number): Promise<void> =>
  request<void>(`/api/scripts/${scriptId}`, {
    method: 'DELETE',
  })

export const generateScriptPlan = (
  scriptId: number,
  payload: GenerateScriptPlanPayload = {},
): Promise<ComicScriptJobResponse> =>
  request<ComicScriptJobResponse>(`/api/scripts/${scriptId}/plan/generate`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const saveScriptPlan = (
  scriptId: number,
  payload: SaveScriptPlanPayload,
): Promise<SaveScriptPlanResponse> =>
  request<SaveScriptPlanResponse>(`/api/scripts/${scriptId}/plan`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const previewScriptPlanImpact = (
  scriptId: number,
  payload: SaveScriptPlanPayload,
): Promise<PlanImpactPreviewResponse> =>
  request<PlanImpactPreviewResponse>(`/api/scripts/${scriptId}/plan/preview-impact`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const confirmScriptPlan = (scriptId: number): Promise<ConfirmScriptPlanResponse> =>
  request<ConfirmScriptPlanResponse>(`/api/scripts/${scriptId}/plan/confirm`, {
    method: 'POST',
  })

export const unlockScriptPlan = (scriptId: number): Promise<ComicScript> =>
  request<ComicScript>(`/api/scripts/${scriptId}/plan/unlock`, {
    method: 'POST',
  })

export const listScriptSections = async (scriptId: number): Promise<ScriptSection[]> => {
  const result = await request<{ items: ScriptSection[] }>(`/api/scripts/${scriptId}/sections`)
  return result.items
}

export const listScriptPages = async (scriptId: number): Promise<ScriptPage[]> => {
  const result = await request<{ items: ScriptPage[] }>(`/api/scripts/${scriptId}/pages`)
  return result.items
}

export const listScriptScenes = async (scriptId: number): Promise<ScriptSectionSceneItem[]> => {
  const result = await request<{ items: ScriptSectionSceneItem[] }>(
    `/api/scripts/${scriptId}/scenes`,
  )
  return result.items
}

export const listScriptCharacters = async (scriptId: number): Promise<ScriptSectionCharacter[]> => {
  const result = await request<{ items: ScriptSectionCharacter[] }>(
    `/api/scripts/${scriptId}/characters`,
  )
  return result.items
}

export const writeScriptPages = (
  scriptId: number,
  payload: WriteScriptPagesPayload = {},
): Promise<ComicScriptJobResponse> =>
  request<ComicScriptJobResponse>(`/api/scripts/${scriptId}/write`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const reviewScriptPages = (
  scriptId: number,
  payload: ReviewScriptPagesPayload,
): Promise<ComicScriptJobResponse> =>
  request<ComicScriptJobResponse>(`/api/scripts/${scriptId}/review`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const updatePageScript = (
  pageId: number,
  payload: UpdatePageScriptPayload,
): Promise<ScriptPage> =>
  request<ScriptPage>(`/api/scripts/pages/${pageId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const clearPageScript = (pageId: number): Promise<ScriptPage> =>
  request<ScriptPage>(`/api/scripts/pages/${pageId}/script`, {
    method: 'DELETE',
  })

export const approvePageScriptManual = (pageId: number): Promise<ScriptPage> =>
  request<ScriptPage>(`/api/scripts/pages/${pageId}/approve-manual`, {
    method: 'POST',
  })
