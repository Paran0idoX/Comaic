import type { JobStatus, JobStreamEvent } from '@/api/jobs'
import type { ReferencePromptPreview } from '@/api/references'

export type ReferencePromptBatchItemStatus = 'pending' | 'running' | 'succeeded' | 'failed'

export type ReferencePromptBatchItemState = {
  index: number
  status: ReferencePromptBatchItemStatus
  preview: ReferencePromptPreview | null
  errorCode: string | null
  errorParams: Record<string, unknown>
}

export type ReferencePromptBatchRunState = {
  projectId: number | null
  status: JobStatus | 'idle'
  total: number
  completed: number
  failed: number
  concurrency: number | null
  percentage: number
  itemsByIndex: Record<number, ReferencePromptBatchItemState>
  errorCode: string | null
  errorParams: Record<string, unknown>
  done: boolean
  lastSeq: number
}

const toNonNegativeInt = (value: unknown, fallback: number): number => {
  if (typeof value !== 'number' || !Number.isFinite(value)) return fallback
  return Math.max(0, Math.trunc(value))
}

const toRecord = (value: unknown): Record<string, unknown> | null =>
  value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null

const computePercentage = (completed: number, failed: number, total: number, fallback: number): number => {
  if (total <= 0) return fallback
  return Math.max(0, Math.min(100, Math.round(((completed + failed) / total) * 100)))
}

export const createReferencePromptBatchRunState = (
  projectId: number | null = null,
  total = 0,
): ReferencePromptBatchRunState => ({
  projectId,
  status: 'idle',
  total: Math.max(0, Math.trunc(total)),
  completed: 0,
  failed: 0,
  concurrency: null,
  percentage: 0,
  itemsByIndex: {},
  errorCode: null,
  errorParams: {},
  done: false,
  lastSeq: 0,
})

/** 参考图批量提示词准备 Job 的纯函数事件归约器：按 seq 幂等消费实时与重放事件。 */
export const reduceReferencePromptBatchEvent = (
  state: ReferencePromptBatchRunState,
  event: JobStreamEvent,
): ReferencePromptBatchRunState => {
  if (event.type !== 'done' && event.seq > 0 && event.seq <= state.lastSeq) {
    return state
  }

  if (event.type === 'status') {
    const result = toRecord(event.data.result)
    const resultProgress = toRecord(result?.progress)
    const nextStatus = event.data.status
    const total = toNonNegativeInt(resultProgress?.total ?? result?.total, state.total)
    const completed = toNonNegativeInt(resultProgress?.completed ?? result?.completed, state.completed)
    const failed = toNonNegativeInt(resultProgress?.failed ?? result?.failed, state.failed)
    const projectId =
      typeof result?.project_id === 'number' ? result.project_id : state.projectId
    const nextErrorCode =
      nextStatus === 'queued' || nextStatus === 'running' || nextStatus === 'succeeded'
        ? null
        : event.data.error_code !== undefined
          ? event.data.error_code
          : state.errorCode
    const nextErrorParams =
      nextStatus === 'queued' || nextStatus === 'running' || nextStatus === 'succeeded'
        ? {}
        : event.data.error_params !== undefined
          ? { ...event.data.error_params }
          : state.errorParams

    return {
      ...state,
      projectId,
      status: nextStatus,
      total,
      completed,
      failed,
      percentage:
        nextStatus === 'succeeded'
          ? 100
          : computePercentage(completed, failed, total, state.percentage),
      errorCode: nextErrorCode,
      errorParams: nextErrorParams,
      lastSeq: Math.max(state.lastSeq, event.seq),
    }
  }

  if (event.type === 'progress') {
    const data = event.data
    const kind = typeof data.kind === 'string' ? data.kind : ''
    const projectId =
      typeof data.project_id === 'number' ? data.project_id : state.projectId
    const total = toNonNegativeInt(data.total, state.total)
    const completed = toNonNegativeInt(data.completed, state.completed)
    const failed = toNonNegativeInt(data.failed, state.failed)
    const concurrency =
      typeof data.concurrency === 'number' && Number.isFinite(data.concurrency)
        ? Math.max(1, Math.trunc(data.concurrency))
        : state.concurrency

    let nextItems = state.itemsByIndex
    if (kind === 'item' && typeof data.index === 'number' && Number.isInteger(data.index) && data.index >= 0) {
      const index = data.index
      const rawStatus = data.status
      const existing = state.itemsByIndex[index]
      if (rawStatus === 'running' || rawStatus === 'succeeded' || rawStatus === 'failed') {
        const preview =
          rawStatus === 'succeeded' && data.preview && typeof data.preview === 'object'
            ? (data.preview as ReferencePromptPreview)
            : existing?.preview ?? null
        const errorCode =
          rawStatus === 'failed' && typeof data.error_code === 'string'
            ? data.error_code
            : rawStatus === 'succeeded' || rawStatus === 'running'
              ? null
              : existing?.errorCode ?? null
        const errorParams =
          rawStatus === 'failed' && toRecord(data.error_params)
            ? { ...(data.error_params as Record<string, unknown>) }
            : rawStatus === 'succeeded' || rawStatus === 'running'
              ? {}
              : existing?.errorParams ?? {}
        nextItems = {
          ...state.itemsByIndex,
          [index]: {
            index,
            status: rawStatus,
            preview,
            errorCode,
            errorParams,
          },
        }
      }
    }

    return {
      ...state,
      projectId,
      status: state.status === 'idle' || state.status === 'queued' ? 'running' : state.status,
      total,
      completed,
      failed,
      concurrency,
      percentage: computePercentage(completed, failed, total, state.percentage),
      itemsByIndex: nextItems,
      lastSeq: Math.max(state.lastSeq, event.seq),
    }
  }

  if (event.type === 'error') {
    return {
      ...state,
      errorCode: event.data.error_code,
      errorParams: { ...event.data.error_params },
      lastSeq: Math.max(state.lastSeq, event.seq),
    }
  }

  if (event.type === 'done') {
    const job = event.data
    return {
      ...state,
      projectId: job.project_id ?? state.projectId,
      status: job.status,
      percentage:
        job.status === 'succeeded'
          ? 100
          : computePercentage(state.completed, state.failed, state.total, state.percentage),
      errorCode: job.status === 'succeeded' ? null : (job.error_code ?? state.errorCode),
      errorParams:
        job.status === 'succeeded'
          ? {}
          : Object.keys(job.error_params ?? {}).length > 0
            ? { ...job.error_params }
            : state.errorParams,
      done: true,
      lastSeq: Math.max(state.lastSeq, event.seq),
    }
  }

  return state
}
