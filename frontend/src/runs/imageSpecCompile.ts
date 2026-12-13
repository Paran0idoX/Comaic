import type { ImageSpecCompilation } from '@/api/imageSpecs'
import type { JobStatus, JobStreamEvent } from '@/api/jobs'

export type ImageSpecFailedPage = {
  page_id: number
  page_no: number
  code?: string
  error_type?: string
  message?: string
}

export type ImageSpecCompileRunState = {
  compilationId: number | null
  scriptTaskId: number | null
  status: JobStatus | 'idle'
  totalPages: number
  completedPages: number
  totalSpecs: number
  completedSpecs: number
  percentage: number
  failedPages: ImageSpecFailedPage[]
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

const toFailedPages = (
  value: unknown,
  fallback: ImageSpecFailedPage[],
): ImageSpecFailedPage[] => {
  if (!Array.isArray(value)) return fallback
  const result: ImageSpecFailedPage[] = []
  for (const item of value) {
    const rec = toRecord(item)
    if (!rec) continue
    const pageNo = toNonNegativeInt(rec.page_no, 0)
    const pageId = toNonNegativeInt(rec.page_id, 0)
    if (pageNo <= 0 && pageId <= 0) continue
    result.push({
      page_id: pageId,
      page_no: pageNo,
      ...(typeof rec.code === 'string' ? { code: rec.code } : {}),
      ...(typeof rec.error_type === 'string' ? { error_type: rec.error_type } : {}),
      ...(typeof rec.message === 'string' ? { message: rec.message } : {}),
    })
  }
  return result
}

const computePercentage = (completedSpecs: number, totalSpecs: number, fallback: number): number => {
  if (totalSpecs <= 0) return fallback
  return Math.max(0, Math.min(100, Math.round((completedSpecs / totalSpecs) * 100)))
}

export const mapJobStatusToCompilationStatus = (
  status: JobStatus,
): ImageSpecCompilation['status'] => (status === 'queued' ? 'pending' : status)

const mapCompilationStatusToJobStatus = (
  status: ImageSpecCompilation['status'] | string | undefined,
): JobStatus | 'idle' => {
  if (status === 'pending' || status === 'queued') return 'queued'
  if (status === 'running' || status === 'succeeded' || status === 'failed' || status === 'suspended') {
    return status
  }
  return 'idle'
}

export const createImageSpecCompileRunState = (
  compilation?: Pick<
    ImageSpecCompilation,
    | 'id'
    | 'task_id'
    | 'status'
    | 'total_pages'
    | 'completed_pages'
    | 'total_specs'
    | 'completed_specs'
    | 'failed_pages'
    | 'error_code'
  > | null,
): ImageSpecCompileRunState => {
  const totalPages = toNonNegativeInt(compilation?.total_pages, 0)
  const completedPages = toNonNegativeInt(compilation?.completed_pages, 0)
  const totalSpecs = toNonNegativeInt(compilation?.total_specs, 0)
  const completedSpecs = toNonNegativeInt(compilation?.completed_specs, 0)
  const status = mapCompilationStatusToJobStatus(compilation?.status)
  return {
    compilationId: compilation?.id ?? null,
    scriptTaskId: compilation?.task_id ?? null,
    status,
    totalPages,
    completedPages,
    totalSpecs,
    completedSpecs,
    percentage: computePercentage(completedSpecs, totalSpecs, status === 'succeeded' ? 100 : 0),
    failedPages: compilation?.failed_pages ? [...compilation.failed_pages] : [],
    errorCode: compilation?.error_code ?? null,
    errorParams: {},
    // 仅在归约到本轮事件流的 done 帧后置为 true，避免历史终态基线短路新订阅。
    done: false,
    lastSeq: 0,
  }
}

/** ImageSpec 编译 Job 事件纯函数归约器：幂等消费重放与实时事件，不修改入参对象。 */
export const reduceImageSpecCompileEvent = (
  state: ImageSpecCompileRunState,
  event: JobStreamEvent,
): ImageSpecCompileRunState => {
  if (event.type !== 'done' && event.seq > 0 && event.seq <= state.lastSeq) {
    return state
  }

  if (event.type === 'status') {
    const result = toRecord(event.data.result)
    const resultProgress = toRecord(result?.progress)
    const nextStatus = event.data.status
    const totalPages = resultProgress
      ? toNonNegativeInt(resultProgress.total_pages, state.totalPages)
      : state.totalPages
    const completedPages = resultProgress
      ? toNonNegativeInt(resultProgress.completed_pages, state.completedPages)
      : state.completedPages
    const totalSpecs = resultProgress
      ? toNonNegativeInt(resultProgress.total_specs ?? resultProgress.total, state.totalSpecs)
      : state.totalSpecs
    const completedSpecs = resultProgress
      ? toNonNegativeInt(resultProgress.completed_specs ?? resultProgress.completed, state.completedSpecs)
      : state.completedSpecs
    const failedPages = resultProgress
      ? toFailedPages(resultProgress.failed_pages, state.failedPages)
      : state.failedPages
    const compilationId =
      typeof result?.compilation_id === 'number' ? result.compilation_id : state.compilationId
    const scriptTaskId =
      typeof result?.task_id === 'number' ? result.task_id : state.scriptTaskId
    const nextErrorCode =
      nextStatus === 'running'
        ? null
        : event.data.error_code !== undefined
          ? event.data.error_code
          : nextStatus === 'suspended'
            ? null
            : state.errorCode
    const nextErrorParams =
      nextStatus === 'running'
        ? {}
        : event.data.error_params !== undefined
          ? { ...event.data.error_params }
          : nextStatus === 'suspended'
            ? {}
            : state.errorParams

    return {
      ...state,
      compilationId,
      scriptTaskId,
      status: nextStatus,
      totalPages,
      completedPages,
      totalSpecs,
      completedSpecs,
      percentage:
        nextStatus === 'succeeded' && failedPages.length === 0
          ? 100
          : computePercentage(completedSpecs, totalSpecs, state.percentage),
      failedPages,
      errorCode: nextErrorCode,
      errorParams: nextErrorParams,
      lastSeq: Math.max(state.lastSeq, event.seq),
    }
  }

  if (event.type === 'progress') {
    const data = event.data
    const compilationId =
      typeof data.compilation_id === 'number' ? data.compilation_id : state.compilationId
    const scriptTaskId = typeof data.task_id === 'number' ? data.task_id : state.scriptTaskId
    const totalPages = toNonNegativeInt(data.total_pages, state.totalPages)
    const completedPages = toNonNegativeInt(data.completed_pages, state.completedPages)
    const totalSpecs = toNonNegativeInt(data.total_specs ?? data.total, state.totalSpecs)
    const completedSpecs = toNonNegativeInt(data.completed_specs ?? data.completed, state.completedSpecs)
    const failedPages = toFailedPages(data.failed_pages, state.failedPages)
    const nextErrorCode =
      typeof data.error_code === 'string' && data.error_code.length > 0
        ? data.error_code
        : state.errorCode

    return {
      ...state,
      compilationId,
      scriptTaskId,
      status: state.status === 'idle' || state.status === 'queued' ? 'running' : state.status,
      totalPages,
      completedPages,
      totalSpecs,
      completedSpecs,
      percentage: computePercentage(completedSpecs, totalSpecs, state.percentage),
      failedPages,
      errorCode: nextErrorCode,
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

  if (state.done) {
    return state
  }

  const finalStatus = event.data.status
  return {
    ...state,
    compilationId: state.compilationId ?? event.data.target_id,
    status: finalStatus,
    percentage:
      finalStatus === 'succeeded' && state.failedPages.length === 0 ? 100 : state.percentage,
    errorCode: event.data.error_code ?? (finalStatus === 'failed' ? state.errorCode : null),
    errorParams:
      event.data.error_params && Object.keys(event.data.error_params).length > 0
        ? { ...event.data.error_params }
        : finalStatus === 'failed'
          ? state.errorParams
          : {},
    done: true,
    lastSeq: Math.max(state.lastSeq, event.seq),
  }
}

/** 将实时 Job 归约状态合入当前展示的 ImageSpecCompilation 记录。 */
export const applyImageSpecCompileRunToCompilation = (
  compilation: ImageSpecCompilation,
  state: ImageSpecCompileRunState,
): ImageSpecCompilation => {
  if (state.compilationId !== null && state.compilationId !== compilation.id) return compilation
  const nextStatus =
    state.status === 'idle' ? compilation.status : mapJobStatusToCompilationStatus(state.status)
  return {
    ...compilation,
    status: nextStatus,
    total_pages: state.totalPages > 0 ? state.totalPages : compilation.total_pages,
    completed_pages: Math.max(compilation.completed_pages, state.completedPages),
    total_specs: state.totalSpecs > 0 ? state.totalSpecs : compilation.total_specs,
    completed_specs: Math.max(compilation.completed_specs, state.completedSpecs),
    failed_pages: state.failedPages.length > 0 ? state.failedPages : compilation.failed_pages,
    error_code:
      nextStatus === 'pending' || nextStatus === 'running' || nextStatus === 'succeeded'
        ? null
        : state.done
          ? state.errorCode
          : state.errorCode ?? compilation.error_code,
  }
}
