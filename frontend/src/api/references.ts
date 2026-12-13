import { request } from './http'
import type { BackgroundJob } from './jobs'
import type { AIOutputLanguage, ResolvedOutputLanguage } from './settings'
import type { VisualAsset, VisualAssetRole } from './visualSettings'

export type ReferenceCategory = 'character' | 'scene' | 'prop'
export type ReferenceCategoryDefinition = {
  entity_type: ReferenceCategory
  roles: Array<{ role: ReferenceRole; label_key: string }>
}
export type ReferenceRole = Extract<
  VisualAssetRole,
  'identity_face' | 'identity_full_body' | 'identity_side' | 'identity_back' | 'scene_master' | 'prop_reference'
>
export type ReferenceSize = { width: number; height: number }

export type ReferenceCharacter = {
  id: number
  outline_version_id: number
  character_key: string
  name: string
  visual_type: 'realistic_human' | 'stylized_human' | 'non_human'
}

export type ReferencePromptPair = {
  positive: string
  negative: string
}

export type ReferenceImage = {
  id: number
  artifact_index: number
  object_id: number
  object_url: string
  sha256: string
  width: number | null
  height: number | null
  promoted_asset_id: number | null
  promoted_asset_status?: 'draft' | 'approved' | 'archived' | null
}

export type ReferenceRun = {
  id: number
  candidate_index: number
  role: ReferenceRole
  seed: number
  provider: 'comfyui' | 'openai_images_compatible' | 'gemini_generate_content'
  prompt_type: 'tag' | 'natural_language' | 'hybrid'
  positive_prompt: string
  negative_prompt: string
  status: 'pending' | 'running' | 'queued' | 'succeeded' | 'failed'
  review_status: 'draft' | 'approved' | 'archived'
  seed_applied: boolean
  external_request_id: string | null
  degradations: Array<Record<string, unknown>>
  error_code: string | null
  images: ReferenceImage[]
  primary_image: ReferenceImage | null
  created_at: string
  updated_at: string
  finished_at: string | null
}

export type ReferenceCandidateSet = {
  candidate_index: number
  seed: number
  status: 'pending' | 'running' | 'succeeded' | 'failed'
  review_status?: 'draft' | 'approved' | 'archived'
  complete?: boolean
  roles: Partial<Record<ReferenceRole, ReferenceRun>>
}

export type VisualFact = {
  kind: string
  attribute: string
  must_keep?: boolean
  default_is_explicit?: boolean
  polarity: 'required' | 'forbidden'
  source_field: string
  source_excerpt: string
  views: ReferenceRole[]
  options: Array<{ natural: string; tags: string[] }>
  selected: number
  default_index: number
  selection_reason: string
}
export type VisualProfileRef = { id: number; revision: number; source_hash: string }
export type VisualProfile = VisualProfileRef & {
  project_id: number
  kind: 'character' | 'outfit' | 'scene_subject' | 'scene_version' | 'prop_subject'
  owner_id: number
  output_language?: ResolvedOutputLanguage
  format_version: number
  data: { human: boolean; facts: VisualFact[] }
}
export const visualProfileRefs = (profiles: VisualProfile[]): VisualProfileRef[] =>
  profiles.map(({ id, revision, source_hash }) => ({ id, revision, source_hash }))

export type ReferenceSubject = {
  id: number
  project_id: number
  entity_type: 'scene' | 'prop'
  key: string
  name: string
  description: string
  negative_constraints: string
  created_at: string
  updated_at: string
}
export type ReferenceSubjectPayload = Pick<
  ReferenceSubject,
  'entity_type' | 'name' | 'description' | 'negative_constraints'
> & { key?: string }

export type ReferenceRequest = {
  // 人物 entity_id 为大纲人物；场景为画面设定版本，命名条目始终由 reference_subject_id 标识。
  entity_type: ReferenceCategory
  entity_id?: number | null
  reference_subject_id?: number | null
  outfit_variant_id?: number | null
  tool_preset_id: number
  roles: ReferenceRole[]
  source_mode?: 'auto' | 'none' | 'manual'
  source_asset_ids?: number[]
  canvas_asset_id?: number | null
  sizes?: Partial<Record<ReferenceRole, ReferenceSize>>
  refresh_visual_profiles?: boolean
  output_language?: AIOutputLanguage | null
}

export type ReferencePromptPreview = {
  visual_profiles?: VisualProfile[]
  prompt_type: 'tag' | 'natural_language' | 'hybrid'
  output_language?: ResolvedOutputLanguage
  prompts: Partial<Record<ReferenceRole, ReferencePromptPair>>
  source_asset_ids?: number[]
  canvas_asset_id?: number | null
  warnings?: string[]
  sizes?: Partial<Record<ReferenceRole, ReferenceSize>>
}

export type ReferenceTask = {
  id: number
  project_id: number
  entity_type: ReferenceCategory
  entity_id: number | null
  entity_key: string | null
  reference_subject_id: number | null
  outfit_variant_id: number | null
  outline_character_id: number | null
  character_name?: string
  subject_name: string
  tool_preset_id: number
  tool_name: string
  status: 'pending' | 'running' | 'succeeded' | 'failed' | 'suspended'
  candidate_count: number
  selected_roles: ReferenceRole[]
  source_asset_ids: number[]
  sizes?: Partial<Record<ReferenceRole, ReferenceSize>>
  prompt_type: 'tag' | 'natural_language' | 'hybrid'
  prompts: Partial<Record<ReferenceRole, ReferencePromptPair>>
  progress: { completed?: number; failed?: number; total?: number }
  approved_candidate_index?: number | null
  error_code: string | null
  finished_at?: string | null
  created_at: string
  updated_at: string
  candidates: ReferenceCandidateSet[]
}

export type ReferenceTaskRequest = ReferenceRequest & {
  candidate_count: number
  prompts: ReferencePromptPreview['prompts']
  visual_profile_refs?: VisualProfileRef[]
}

export type ReferencePromptBatchItem = {
  project_id: number
  index: number
  status: 'running' | 'succeeded' | 'failed'
  preview?: ReferencePromptPreview
  error_code?: string | null
  error_params?: Record<string, unknown>
}

export type ReferencePromptBatchSubmission = {
  job: BackgroundJob
}

export type ReferenceTaskSubmission = {
  job: BackgroundJob
  task: ReferenceTask
}

export const listReferenceCategories = async (): Promise<ReferenceCategoryDefinition[]> =>
  (await request<{ categories: ReferenceCategoryDefinition[] }>('/api/references/catalog')).categories

export const listReferenceSubjects = async (projectId: number): Promise<ReferenceSubject[]> =>
  (await request<{ items: ReferenceSubject[] }>(`/api/references/projects/${projectId}/subjects`)).items

export const createReferenceSubject = (projectId: number, payload: ReferenceSubjectPayload) =>
  request<ReferenceSubject>(`/api/references/projects/${projectId}/subjects`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const updateReferenceSubject = (
  id: number,
  payload: Omit<ReferenceSubjectPayload, 'entity_type' | 'key'>,
) =>
  request<ReferenceSubject>(`/api/references/subjects/${id}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const bindSceneReferenceSubject = (sceneId: number, subjectId: number | null) =>
  request<{ id: number; reference_subject_id: number | null }>(
    `/api/references/script-scenes/${sceneId}/subject`,
    {
      method: 'PUT',
      body: JSON.stringify({ reference_subject_id: subjectId }),
    },
  )

export const listProjectReferenceCharacters = async (
  projectId: number,
): Promise<ReferenceCharacter[]> =>
  (await request<{ items: ReferenceCharacter[] }>(`/api/references/projects/${projectId}/characters`)).items

export const listOutlineReferenceCharacters = async (
  outlineVersionId: number,
): Promise<ReferenceCharacter[]> =>
  (
    await request<{ items: ReferenceCharacter[] }>(
      `/api/references/outline-versions/${outlineVersionId}/characters`,
    )
  ).items

export const previewReferencePrompts = (projectId: number, payload: ReferenceRequest) =>
  request<ReferencePromptPreview>(`/api/references/projects/${projectId}/prompt-preview`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

/** 一次提交整批对象，后端创建 llm 通道后台 Job 并返回 202；进度通过 /api/jobs/{id}/events 订阅。 */
export const submitReferencePromptBatch = (
  projectId: number,
  items: ReferenceRequest[],
  outputLanguage?: AIOutputLanguage | null,
): Promise<ReferencePromptBatchSubmission> => {
  const payload: Record<string, unknown> = { items }
  if (outputLanguage) {
    payload.output_language = outputLanguage
  }
  return request<ReferencePromptBatchSubmission>(
    `/api/references/projects/${projectId}/prompt-preview/batch`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  )
}

export const updateVisualProfile = (profile: VisualProfile) =>
  request<VisualProfile>(`/api/references/visual-profiles/${profile.id}`, {
    method: 'PUT',
    body: JSON.stringify({ expected_revision: profile.revision, data: profile.data }),
  })

export const createReferenceTask = (
  projectId: number,
  payload: ReferenceTaskRequest,
): Promise<ReferenceTaskSubmission> =>
  request<ReferenceTaskSubmission>(`/api/references/projects/${projectId}/generation-tasks`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const createReferenceBatch = async (
  projectId: number,
  items: ReferenceTaskRequest[],
  outputLanguage?: AIOutputLanguage | null,
): Promise<ReferenceTaskSubmission[]> => {
  const payload: Record<string, unknown> = { items }
  if (outputLanguage) {
    payload.output_language = outputLanguage
  }
  const result = await request<{ items: ReferenceTaskSubmission[] }>(
    `/api/references/projects/${projectId}/generation-tasks/batch`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  )
  return result.items
}

export const listReferenceTasks = async (
  projectId: number,
  filters?: {
    entityType?: ReferenceCategory
    entityId?: number
    referenceSubjectId?: number
  },
): Promise<ReferenceTask[]> =>
  (
    await request<{ items: ReferenceTask[] }>(`/api/references/projects/${projectId}/generation-tasks`, {
      query: {
        entity_type: filters?.entityType,
        entity_id: filters?.entityId,
        reference_subject_id: filters?.referenceSubjectId,
      },
    })
  ).items

export const getReferenceTask = (taskId: number): Promise<ReferenceTask> =>
  request<ReferenceTask>(`/api/references/generation-tasks/${taskId}`)

export const continueReferenceTask = (taskId: number): Promise<ReferenceTaskSubmission> =>
  request<ReferenceTaskSubmission>(`/api/references/generation-tasks/${taskId}/continue`, {
    method: 'POST',
  })

export const approveReferenceCandidateSet = (taskId: number, candidateIndex: number) =>
  request<ReferenceTask>(
    `/api/references/generation-tasks/${taskId}/candidate-sets/${candidateIndex}/approve`,
    { method: 'POST' },
  )

export const approveReferenceImage = (imageId: number) =>
  request<VisualAsset>(`/api/references/images/${imageId}/approve`, { method: 'POST' })
