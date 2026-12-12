import { ApiError, apiHeaders, normalizeBackendError, parseApiErrorResponse } from './errors'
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
  provider: 'comfyui' | 'openai_images_compatible'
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
}

export type ReferencePromptPreview = {
  visual_profiles?: VisualProfile[]
  prompt_type: 'tag' | 'natural_language' | 'hybrid'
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
  error?: { code?: string; message?: string }
}

const request = async <T>(url: string, options: RequestInit = {}): Promise<T> => {
  const response = await fetch(url, { ...options, headers: apiHeaders(options.headers) })
  if (!response.ok) throw await parseApiErrorResponse(response)
  return (await response.json()) as T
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

/** 一次提交全部对象；并发调度及逐项状态由后端负责，不自动重发收费请求。 */
export const previewReferencePromptBatch = async (
  projectId: number,
  items: ReferenceRequest[],
  onItem: (item: ReferencePromptBatchItem) => void,
  signal?: AbortSignal,
): Promise<void> => {
  const response = await fetch(`/api/references/projects/${projectId}/prompt-preview/batch`, {
    method: 'POST',
    headers: apiHeaders(),
    body: JSON.stringify({ items }),
    signal,
  })
  if (!response.ok) throw await parseApiErrorResponse(response)
  if (!response.body) throw new ApiError('Missing reference prompt stream')
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let completed = false
  const consume = (chunk: string) => {
    const lines = chunk.split(/\r?\n/)
    const event = lines.find((line) => line.startsWith('event:'))?.slice(6).trim()
    const data = lines
      .filter((line) => line.startsWith('data:'))
      .map((line) => line.slice(5).trimStart())
      .join('\n')
    if (!data) return
    const payload = JSON.parse(data)
    if (event === 'item') onItem(payload as ReferencePromptBatchItem)
    if (event === 'done' && payload.project_id === projectId) completed = true
    if (event === 'error') {
      const error = normalizeBackendError(payload)
      throw new ApiError(error.message || 'Reference prompt stream error', {
        code: error.code,
        payload,
      })
    }
  }
  try {
    while (!completed) {
      const { done, value } = await reader.read()
      buffer += done ? decoder.decode() : decoder.decode(value, { stream: true })
      const chunks = buffer.split(/\r?\n\r?\n/)
      buffer = chunks.pop() || ''
      for (const chunk of chunks) consume(chunk)
      if (done) {
        if (buffer.trim()) consume(buffer)
        break
      }
    }
    if (!completed) throw new ApiError('Reference prompt stream ended before completion')
  } finally {
    await reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}

export const updateVisualProfile = (profile: VisualProfile) =>
  request<VisualProfile>(`/api/references/visual-profiles/${profile.id}`, {
    method: 'PUT',
    body: JSON.stringify({ expected_revision: profile.revision, data: profile.data }),
  })

type BackgroundJobSummary = {
  id: number
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'suspended'
  error_code: string | null
}

type ReferenceTaskJobPayload = {
  job: BackgroundJobSummary
  task: ReferenceTask
}

const referenceTaskJobIds = new Map<number, number>()

const resolveReferenceTaskJobId = async (
  taskId: number,
  activeOnly = false,
): Promise<number | null> => {
  if (!activeOnly) {
    const cached = referenceTaskJobIds.get(taskId)
    if (cached != null) return cached
  }
  const params = new URLSearchParams({
    target_type: 'reference_generation_task',
    target_id: String(taskId),
    limit: '1',
  })
  if (activeOnly) params.set('active', 'true')
  const response = await request<{ items: BackgroundJobSummary[] }>(`/api/jobs?${params.toString()}`)
  const jobId = response.items[0]?.id ?? null
  if (jobId != null) referenceTaskJobIds.set(taskId, jobId)
  return jobId
}

export const createReferenceTask = async (
  projectId: number,
  payload: ReferenceTaskRequest,
): Promise<ReferenceTask> => {
  const result = await request<ReferenceTaskJobPayload>(
    `/api/references/projects/${projectId}/generation-tasks`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  )
  referenceTaskJobIds.set(result.task.id, result.job.id)
  return result.task
}

export const createReferenceBatch = async (
  projectId: number,
  items: ReferenceTaskRequest[],
): Promise<ReferenceTask[]> => {
  const result = await request<{ items: ReferenceTaskJobPayload[] }>(
    `/api/references/projects/${projectId}/generation-tasks/batch`,
    {
      method: 'POST',
      body: JSON.stringify({ items }),
    },
  )
  for (const entry of result.items) {
    referenceTaskJobIds.set(entry.task.id, entry.job.id)
  }
  return result.items.map((entry) => entry.task)
}

export const listReferenceTasks = async (
  projectId: number,
  filters?: {
    entityType?: ReferenceCategory
    entityId?: number
    referenceSubjectId?: number
  },
): Promise<ReferenceTask[]> => {
  const params = new URLSearchParams()
  if (filters?.entityType) params.set('entity_type', filters.entityType)
  if (filters?.entityId != null) params.set('entity_id', String(filters.entityId))
  if (filters?.referenceSubjectId != null) {
    params.set('reference_subject_id', String(filters.referenceSubjectId))
  }
  const query = params.toString()
  const url = `/api/references/projects/${projectId}/generation-tasks${query ? `?${query}` : ''}`
  return (await request<{ items: ReferenceTask[] }>(url)).items
}

export const getReferenceTask = (taskId: number) =>
  request<ReferenceTask>(`/api/references/generation-tasks/${taskId}`)

export const suspendReferenceTask = async (taskId: number): Promise<ReferenceTask> => {
  const jobId = await resolveReferenceTaskJobId(taskId, true)
  if (jobId == null) {
    throw new ApiError('No active background job for reference task', {
      code: 'reference_generation.task_state_invalid',
    })
  }
  await request<BackgroundJobSummary>(`/api/jobs/${jobId}/suspend`, { method: 'POST' })
  return getReferenceTask(taskId)
}

export const continueReferenceTask = async (taskId: number): Promise<ReferenceTask> => {
  const result = await request<ReferenceTaskJobPayload>(
    `/api/references/generation-tasks/${taskId}/continue`,
    { method: 'POST' },
  )
  referenceTaskJobIds.set(result.task.id, result.job.id)
  return result.task
}

export const approveReferenceCandidateSet = (taskId: number, candidateIndex: number) =>
  request<ReferenceTask>(
    `/api/references/generation-tasks/${taskId}/candidate-sets/${candidateIndex}/approve`,
    { method: 'POST' },
  )

export const approveReferenceImage = (imageId: number) =>
  request<VisualAsset>(`/api/references/images/${imageId}/approve`, { method: 'POST' })

/** 阶段 5 接入统一 jobs store 前的过渡订阅：通过 /api/jobs/{jobId}/events 监听并回读任务快照。 */
export const watchReferenceTask = (
  id: number,
  callbacks: {
    onTask: (task: ReferenceTask, terminal: boolean) => void
    onError: (error: ApiError) => void
  },
): (() => void) => {
  let closed = false
  let settled = false
  let source: EventSource | null = null
  const refresh = async (terminal: boolean) => {
    try {
      const task = await getReferenceTask(id)
      if (closed || (!terminal && settled)) return
      if (terminal) settled = true
      callbacks.onTask(task, terminal)
    } catch (error) {
      if (!closed && (!settled || terminal)) {
        callbacks.onError(
          error instanceof ApiError ? error : new ApiError('Invalid reference task event'),
        )
      }
    }
  }
  void resolveReferenceTaskJobId(id)
    .then((jobId) => {
      if (closed) return
      if (jobId == null) {
        void refresh(true)
        return
      }
      source = new EventSource(`/api/jobs/${jobId}/events`)
      source.addEventListener('progress', () => {
        if (!settled) void refresh(false)
      })
      source.addEventListener('status', () => {
        if (!settled) void refresh(false)
      })
      source.addEventListener('done', () => {
        settled = true
        referenceTaskJobIds.delete(id)
        source?.close()
        void refresh(true)
      })
      source.onerror = () => {
        if (closed || settled) return
        if (source?.readyState === EventSource.CLOSED) {
          closed = true
          referenceTaskJobIds.delete(id)
          callbacks.onError(new ApiError('Reference task stream closed unexpectedly'))
        }
      }
    })
    .catch((error) => {
      if (!closed) {
        callbacks.onError(
          error instanceof ApiError ? error : new ApiError('Reference task stream error'),
        )
      }
    })
  return () => {
    closed = true
    source?.close()
  }
}
