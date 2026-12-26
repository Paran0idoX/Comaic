import { request } from './http'
import type { BackgroundJob } from './jobs'

export type ConsistencyMetricKey =
  | 'cids_cross'
  | 'cids_self'
  | 'csd_cross'
  | 'csd_self'
  | 'occm'
  | 'copy_paste'

export type ConsistencyRuntimeReadiness = {
  ready: boolean
  python_executable: string
  source_root: string
  pretrain_root: string
  missing_modules: string[]
  missing_source_files: string[]
  missing_weights: string[]
  invalid_source_files: string[]
  invalid_weights: string[]
  onnx_cuda_available: boolean
  arcface_provider: 'cuda' | 'cpu'
  torch_version: string | null
  cuda_available: boolean
  cuda_device: string | null
  detail: string | null
  metric_version: string
}

export type ConsistencyThresholds = {
  cids_cross_min: number
  cids_self_min: number
  csd_cross_min: number
  csd_self_min: number
  occm_min: number
  copy_paste_max: number
}

export type ConsistencySettings = ConsistencyThresholds & {
  runtime: ConsistencyRuntimeReadiness
  metric_version: string
}

export type ConsistencyIssue = {
  code: string
  message: string
  details?: Record<string, unknown>
  [key: string]: unknown
}

export type ConsistencyReferenceBaseline = {
  mode: 'approved_identity_assets'
  reference_count: number
  characters: Array<{
    character_id: number
    character_key: string
    character_name: string
    reference_count: number
    references: Array<{
      asset_id: number
      role: string
      version: number
      sha256: string
    }>
  }>
}

export type ConsistencyReadiness = {
  book_pages?: Array<{
    page_id: number
    page_no: number
    image_id: number
    batch_task_id: number | null
    temporary: boolean
  }>
  ready: boolean
  batch_task_id: number
  metric_version: string
  errors: ConsistencyIssue[]
  warnings: ConsistencyIssue[]
  runtime: ConsistencyRuntimeReadiness | null
  track_count: number
  incomplete_tracks: Array<{ candidate_index: number; missing_pages: number[] }>
  source_hash: string | null
  reference_baseline: ConsistencyReferenceBaseline | null
}

export type ConsistencyTrack = {
  id: number
  evaluation_task_id: number
  candidate_index: number
  status: 'pending' | 'passed' | 'failed' | 'error'
  passed: boolean
  image_ids: Record<string, number>
  metrics: Partial<Record<ConsistencyMetricKey, number | null>>
  details: {
    applicability?: Partial<Record<ConsistencyMetricKey, boolean>>
    checks?: Record<string, { applicable?: boolean; passed?: boolean; value?: number | null }>
    [key: string]: unknown
  }
  error_code: string | null
  error_message: string | null
  adopted_at: string | null
  created_at: string
  updated_at: string
}

export type ConsistencyEvaluationTask = {
  whole_book?: boolean
  include_previews?: boolean
  id: number
  batch_task_id: number
  script_id: number
  status: 'pending' | 'waiting_resource' | 'running' | 'suspended' | 'succeeded' | 'failed'
  source_hash: string
  thresholds: ConsistencyThresholds
  metric_version: string
  progress: Record<string, unknown>
  error_code: string | null
  error_message: string | null
  finished_at: string | null
  created_at: string
  updated_at: string
  tracks: ConsistencyTrack[]
}

export type ConsistencyEvaluationSubmission = {
  job: BackgroundJob | null
  task: ConsistencyEvaluationTask
}

export const getConsistencySettings = (): Promise<ConsistencySettings> =>
  request<ConsistencySettings>('/api/settings/consistency-evaluation')

export const updateConsistencySettings = (
  payload: ConsistencyThresholds,
): Promise<ConsistencySettings> =>
  request<ConsistencySettings>('/api/settings/consistency-evaluation', {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

const bookQuery = (wholeBook: boolean, previews: boolean, sourceHash?: string | null) => {
  if (!wholeBook) return ''
  const params = new URLSearchParams({ whole_book: 'true', include_previews: String(previews) })
  if (sourceHash) params.set('expected_source_hash', sourceHash)
  return `?${params.toString()}`
}

export const getConsistencyReadiness = (
  batchTaskId: number,
  wholeBook = false,
  previews = false,
): Promise<ConsistencyReadiness> =>
  request<ConsistencyReadiness>(
    `/api/consistency-evaluations/batches/${batchTaskId}/readiness${bookQuery(wholeBook, previews)}`,
  )

export const createConsistencyEvaluation = (
  batchTaskId: number,
  wholeBook = false,
  previews = false,
  sourceHash?: string | null,
): Promise<ConsistencyEvaluationSubmission> =>
  request<ConsistencyEvaluationSubmission>(
    `/api/consistency-evaluations/batches/${batchTaskId}${bookQuery(wholeBook, previews, sourceHash)}`,
    {
      method: 'POST',
    },
  )

export const listConsistencyEvaluations = async (
  batchTaskId: number,
): Promise<ConsistencyEvaluationTask[]> => {
  const result = await request<{ items: ConsistencyEvaluationTask[] }>(
    `/api/consistency-evaluations/batches/${batchTaskId}/tasks`,
  )
  return result.items
}

export const getConsistencyEvaluation = (taskId: number): Promise<ConsistencyEvaluationTask> =>
  request<ConsistencyEvaluationTask>(`/api/consistency-evaluations/tasks/${taskId}`)

export const adoptConsistencyTrack = (trackId: number): Promise<ConsistencyTrack> =>
  request<ConsistencyTrack>(`/api/consistency-evaluations/tracks/${trackId}/adopt`, {
    method: 'POST',
  })
