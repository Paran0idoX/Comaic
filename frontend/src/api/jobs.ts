import { buildRequestUrl, request, type RequestOptions } from './http'

export type JobKind =
  | 'character_extraction'
  | 'script_planning'
  | 'script_writing'
  | 'script_review'
  | 'image_spec_compile'
  | 'image_generation'
  | 'reference_generation'
  | 'reference_prompt_batch'
  | 'consistency_evaluation'

export type JobLane = 'llm' | 'render' | 'eval'

export type JobStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'suspended'

export type JobTargetType =
  | 'comic_project'
  | 'comic_script'
  | 'image_spec_compilation'
  | 'generation_task'
  | 'reference_generation_task'
  | 'consistency_evaluation_task'

export const ACTIVE_JOB_STATUSES: ReadonlySet<JobStatus> = new Set(['queued', 'running'])
export const TERMINAL_JOB_STATUSES: ReadonlySet<JobStatus> = new Set([
  'succeeded',
  'failed',
  'suspended',
])

export const isActiveJobStatus = (status: JobStatus | string | null | undefined): boolean =>
  status === 'queued' || status === 'running'

export const isTerminalJobStatus = (status: JobStatus | string | null | undefined): boolean =>
  status === 'succeeded' || status === 'failed' || status === 'suspended'

export type BackgroundJob = {
  drawing_version_id: number | null
  script_id: number | null
  id: number
  kind: JobKind
  lane: JobLane
  project_id: number | null
  target_type: JobTargetType
  target_id: number
  status: JobStatus
  cancel_requested: boolean
  error_code: string | null
  error_params: Record<string, unknown>
  attempt: number
  started_at: string | null
  finished_at: string | null
  created_at: string
  updated_at: string
}

export type JobStatusEventData = {
  status: JobStatus
  attempt?: number
  error_code?: string | null
  error_params?: Record<string, unknown>
  result?: Record<string, unknown>
}

export type JobProgressEventData = {
  script_id?: number
  task_id?: number
  run_id?: number
  candidate_index?: number
  role?: string
  error_code?: string | null
  phase?: string
  completed?: number
  failed?: number
  total?: number
  completed_tracks?: number
  total_tracks?: number
  comfyui?: Record<string, unknown>
  progress?: Record<string, unknown>
  [key: string]: unknown
}

export type JobErrorEventData = {
  error_code: string
  error_params?: Record<string, unknown>
}

export type JobStatusEvent = {
  type: 'status'
  seq: number
  data: JobStatusEventData
}

export type JobProgressEvent = {
  type: 'progress'
  seq: number
  data: JobProgressEventData
}

export type JobErrorEvent = {
  type: 'error'
  seq: number
  data: JobErrorEventData
}

export type JobDoneEvent = {
  type: 'done'
  seq: number
  data: BackgroundJob
}

/** 通用后台 Job SSE 事件的可辨识联合类型，按事件名精确区分载荷结构。 */
export type JobStreamEvent =
  | JobStatusEvent
  | JobProgressEvent
  | JobErrorEvent
  | JobDoneEvent

export type ListJobsParams = {
  projectId?: number | null
  targetType?: JobTargetType
  targetId?: number
  active?: boolean
  kind?: JobKind
  limit?: number
}

export const listJobs = async (
  params: ListJobsParams = {},
  options: RequestOptions = {},
): Promise<BackgroundJob[]> => {
  const result = await request<{ items: BackgroundJob[] }>('/api/jobs', {
    ...options,
    query: {
      project_id: params.projectId ?? undefined,
      target_type: params.targetType,
      target_id: params.targetId,
      active: params.active,
      kind: params.kind,
      limit: params.limit,
    },
  })
  return result.items
}

export const getJob = (jobId: number, options: RequestOptions = {}): Promise<BackgroundJob> =>
  request<BackgroundJob>(`/api/jobs/${jobId}`, options)

export const suspendJob = (jobId: number, options: RequestOptions = {}): Promise<BackgroundJob> =>
  request<BackgroundJob>(`/api/jobs/${jobId}/suspend`, {
    ...options,
    method: 'POST',
  })

/** 构造基于数据库 job_event 的可重放 SSE 订阅地址，断线手动重建时携带 last_event_id 续传。 */
export const jobEventsUrl = (jobId: number, lastEventId?: number): string =>
  buildRequestUrl(
    `/api/jobs/${jobId}/events`,
    lastEventId !== undefined && lastEventId > 0 ? { last_event_id: lastEventId } : undefined,
  )
