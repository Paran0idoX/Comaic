import { request } from './http'
import type { BackgroundJob } from './jobs'
import type { AIOutputLanguage } from './settings'

export type SceneConditions = { time_of_day: string; weather: string; lighting: string; atmosphere: string }
export type PageCharacterBinding = { id: number; name: string; outline_character_id: number | null; outfit_variant_id: number | null }

export type PageScriptSource = 'generated' | 'manual'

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

export type ScriptPage = {
  id: number
  project_id: number
  section_id: number | null
  section_no: number | null
  task_id: number | null
  scene_id: number | null
  scene_key: string | null
  character_keys: string[]
  scene_name?: string | null
  reference_subject_id?: number | null
  reference_subject_name?: string | null
  character_bindings?: PageCharacterBinding[]
  scene_conditions?: SceneConditions
  page_no: number
  summary: string | null
  characters: string | null
  clothing: string | null
  scene: string | null
  composition: string | null
  character_action: string | null
  dialogue: string | null
  status: string
  script_source?: PageScriptSource | string
  script_review_status: string
  script_review_error: string | null
  script_review_annotations?: ScriptPageReviewAnnotation[]
  created_at: string
  updated_at: string
}

export type ScriptPageListResponse = {
  items: ScriptPage[]
}

export type ScriptSection = {
  id: number
  task_id: number
  section_no: number
  page_start: number
  page_end: number
  title: string
  description: string
  status: string
  error_message: string | null
  created_at: string
  updated_at: string
  pages: ScriptPage[]
}

export type ScriptSectionListResponse = {
  items: ScriptSection[]
}

export type ScriptScene = {
  id: number
  task_id: number
  reference_subject_id?: number | null
  scene_key: string
  name: string
  location_type: string
  time_of_day: string
  lighting: string
  weather: string
  environment_details: string
  color_palette: string
  negative_constraints: string
  selected_visual_version_id: number | null
  created_at: string
  updated_at: string
}

export type ScriptCharacter = {
  id: number
  task_id: number | null
  section_id: number
  section_no: number | null
  outline_character_id: number | null
  outfit_variant_id: number | null
  character_key: string
  name: string
  section_role: string
  current_hairstyle: string
  current_clothing: string
  current_accessories: string
  current_state: string
  emotion: string
  temporary_changes: string
  negative_constraints: string
  outline_character: Record<string, unknown> | null
  created_at: string
  updated_at: string
}

export type GenerateSinglePageScriptPayload = {
  project_id: number
  page_no: number
  total_pages: number
  outline_version_id?: number
  user_requirement?: string
  output_language?: AIOutputLanguage | null
}

export type GenerateBatchScriptPayload = {
  project_id: number
  total_pages: number
  outline_version_id?: number
  user_requirement?: string
  output_language?: AIOutputLanguage | null
}

export type ContinueBatchScriptPayload = {
  user_requirement?: string
  output_language?: AIOutputLanguage | null
}

export type ReviewScriptPagesPayload = {
  page_nos?: number[]
  output_language?: AIOutputLanguage | null
}

export type ListProjectScriptTasksOptions = {
  outlineVersionId?: number
  mode?: string
  status?: string
}

export type CreatePageScriptPayload = {
  page_no: number
  task_id?: number
  scene_id?: number
  character_ids?: number[]
  scene_conditions?: SceneConditions
  summary: string
  characters: string
  clothing: string
  scene: string
  composition: string
  character_action: string
  dialogue: string
}

export type UpdatePageScriptPayload = {
  task_id?: number
  scene_id?: number
  character_ids?: number[]
  scene_conditions?: SceneConditions
  summary: string
  characters: string
  clothing: string
  scene: string
  composition: string
  character_action: string
  dialogue: string
}

export type ScriptTask = {
  id: number
  project_id: number
  outline_version_id: number | null
  status: string
  mode: string
  total_pages: number
  target_page_no: number | null
  user_requirement: string | null
  section_plan: string | null
  error_code?: string | null
  error_message: string | null
  created_at: string
  updated_at: string
}

export type ScriptTaskJobResponse = {
  job: BackgroundJob
  task: ScriptTask
}

export const listProjectPages = async (projectId: number): Promise<ScriptPage[]> => {
  const result = await request<ScriptPageListResponse>(`/api/projects/${projectId}/pages`)
  return result.items
}

export const listProjectScriptTasks = async (
  projectId: number,
  options: ListProjectScriptTasksOptions = {},
): Promise<ScriptTask[]> =>
  request<ScriptTask[]>(`/api/projects/${projectId}/script-tasks`, {
    query: {
      outline_version_id: options.outlineVersionId,
      mode: options.mode,
      status: options.status,
    },
  })

export const listScriptTaskPages = async (taskId: number): Promise<ScriptPage[]> => {
  const result = await request<ScriptPageListResponse>(`/api/scripts/tasks/${taskId}/pages`)
  return result.items
}

export const listScriptTaskSections = async (taskId: number): Promise<ScriptSection[]> => {
  const result = await request<ScriptSectionListResponse>(`/api/scripts/tasks/${taskId}/sections`)
  return result.items
}

export const listScriptTaskScenes = async (taskId: number): Promise<ScriptScene[]> => {
  const result = await request<{ items: ScriptScene[] }>(`/api/scripts/tasks/${taskId}/scenes`)
  return result.items
}

export const listScriptTaskCharacters = async (taskId: number): Promise<ScriptCharacter[]> => {
  const result = await request<{ items: ScriptCharacter[] }>(`/api/scripts/tasks/${taskId}/characters`)
  return result.items
}

export const generateSinglePageScript = (
  payload: GenerateSinglePageScriptPayload,
): Promise<ScriptTaskJobResponse> =>
  request<ScriptTaskJobResponse>('/api/scripts/pages/generate', {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const startBatchScriptGeneration = (
  payload: GenerateBatchScriptPayload,
): Promise<ScriptTaskJobResponse> =>
  request<ScriptTaskJobResponse>('/api/scripts/batch', {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const continueScriptGeneration = (
  taskId: number,
  payload: ContinueBatchScriptPayload = {},
): Promise<ScriptTaskJobResponse> =>
  request<ScriptTaskJobResponse>(`/api/scripts/tasks/${taskId}/continue`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const reviewScriptPages = (
  taskId: number,
  payload: ReviewScriptPagesPayload = {},
): Promise<ScriptTaskJobResponse> =>
  request<ScriptTaskJobResponse>(`/api/scripts/tasks/${taskId}/review`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const getScriptTask = (taskId: number): Promise<ScriptTask> =>
  request<ScriptTask>(`/api/scripts/tasks/${taskId}`)

export const createPageScript = (
  projectId: number,
  payload: CreatePageScriptPayload,
): Promise<ScriptPage> =>
  request<ScriptPage>(`/api/projects/${projectId}/pages/scripts`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const updatePageScript = (
  projectId: number,
  pageNo: number,
  payload: UpdatePageScriptPayload,
): Promise<ScriptPage> =>
  request<ScriptPage>(`/api/projects/${projectId}/pages/${pageNo}/script`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const clearPageScript = (
  projectId: number,
  pageNo: number,
  taskId?: number,
): Promise<ScriptPage> =>
  request<ScriptPage>(`/api/projects/${projectId}/pages/${pageNo}/script`, {
    method: 'DELETE',
    query: { task_id: taskId },
  })

export const deleteAllProjectPages = (projectId: number): Promise<ScriptPage[]> =>
  request<ScriptPageListResponse>(`/api/projects/${projectId}/pages`, {
    method: 'DELETE',
  }).then((result) => result.items)

export const deleteScriptTaskSections = (taskId: number): Promise<void> =>
  request<ScriptSectionListResponse>(`/api/scripts/tasks/${taskId}/sections`, {
    method: 'DELETE',
  }).then(() => undefined)
