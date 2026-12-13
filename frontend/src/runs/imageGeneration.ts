import type { GeneratedImage, GenerationTask } from '@/api/imageGeneration'
import type { JobStatus, JobStreamEvent } from '@/api/jobs'

export const GENERATION_RECOVERY_GUARD_CODES = new Set([
  'image_generation.batch_busy',
  'image_generation.batch_recovery_unavailable',
  'image_generation.batch_recovery_unsupported',
])

export type ImageGenerationTimelineEntry = {
  seq: number
  kind:
    | 'start'
    | 'page_task'
    | 'queued'
    | 'image'
    | 'page_done'
    | 'page_error'
    | 'done'
    | 'suspended'
    | 'busy'
    | 'recovery_blocked'
    | 'error'
  payload: Record<string, unknown>
}

export type ImageGenerationRunState = {
  batchTaskId: number | null
  scriptTaskId: number | null
  status: JobStatus | 'idle'
  totalPages: number
  succeededPages: number
  failedPages: number
  totalCandidates: number
  completedCandidates: number
  batchSize: number
  percentage: number | null
  images: GeneratedImage[]
  timeline: ImageGenerationTimelineEntry[]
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

const computePercentage = (
  succeededPages: number,
  failedPages: number,
  totalPages: number,
  completedCandidates: number,
  totalCandidates: number,
  fallback: number | null,
): number | null => {
  if (totalCandidates > 0) {
    return Math.max(0, Math.min(100, Math.round((completedCandidates / totalCandidates) * 100)))
  }
  if (totalPages > 0) {
    return Math.max(
      0,
      Math.min(100, Math.round(((succeededPages + failedPages) / totalPages) * 100)),
    )
  }
  return fallback
}

export const mapJobStatusToGenerationTaskStatus = (status: JobStatus): GenerationTask['status'] =>
  status === 'queued' ? 'pending' : status

const mapGenerationTaskStatusToJobStatus = (
  status: GenerationTask['status'] | string | undefined,
): JobStatus | 'idle' => {
  if (status === 'pending' || status === 'queued') return 'queued'
  if (status === 'running' || status === 'succeeded' || status === 'failed' || status === 'suspended') {
    return status
  }
  return 'idle'
}

export const createImageGenerationRunState = (
  batch?: Pick<
    GenerationTask,
    'id' | 'script_task_id' | 'status' | 'batch_size' | 'progress' | 'error_code'
  > | null,
): ImageGenerationRunState => {
  const totalCandidates = toNonNegativeInt(batch?.batch_size, 0)
  const completedCandidates = toNonNegativeInt(batch?.progress?.completed_candidates, 0)
  const status = mapGenerationTaskStatusToJobStatus(batch?.status)
  return {
    batchTaskId: batch?.id ?? null,
    scriptTaskId: batch?.script_task_id ?? null,
    status,
    totalPages: 0,
    succeededPages: 0,
    failedPages: 0,
    totalCandidates,
    completedCandidates,
    batchSize: totalCandidates,
    percentage:
      status === 'succeeded'
        ? 100
        : totalCandidates > 0 && completedCandidates > 0
          ? Math.max(0, Math.min(100, Math.round((completedCandidates / totalCandidates) * 100)))
          : null,
    images: [],
    timeline: [],
    errorCode: batch?.error_code ?? null,
    errorParams: {},
    // 仅在归约到本轮事件流的 done 帧后置为 true，避免历史终态基线跳过新订阅 done。
    done: false,
    lastSeq: 0,
  }
}

const appendTimeline = (
  timeline: ImageGenerationTimelineEntry[],
  entry: ImageGenerationTimelineEntry,
): ImageGenerationTimelineEntry[] => {
  if (entry.seq > 0 && timeline.some((item) => item.seq === entry.seq && item.kind === entry.kind)) {
    return timeline
  }
  return [...timeline, entry]
}

const upsertImageList = (
  images: GeneratedImage[],
  candidate: Record<string, unknown> | null,
): GeneratedImage[] => {
  if (!candidate || typeof candidate.id !== 'number' || typeof candidate.page_id !== 'number') {
    return images
  }
  const image = candidate as unknown as GeneratedImage
  const index = images.findIndex((item) => item.id === image.id)
  if (index >= 0) {
    const next = [...images]
    next.splice(index, 1, image)
    return next
  }
  return [...images, image]
}

/** 漫画出图 Job 事件纯函数归约器：保留完整可重放时间线与候选图增量，不修改入参对象。 */
export const reduceImageGenerationEvent = (
  state: ImageGenerationRunState,
  event: JobStreamEvent,
): ImageGenerationRunState => {
  if (event.type !== 'done' && event.seq > 0 && event.seq <= state.lastSeq) {
    return state
  }

  if (event.type === 'status') {
    const result = toRecord(event.data.result)
    const resultProgress = toRecord(result?.progress)
    const nextStatus = event.data.status
    const batchTaskId =
      typeof result?.task_id === 'number' ? result.task_id : state.batchTaskId
    const scriptTaskId =
      typeof result?.script_task_id === 'number' ? result.script_task_id : state.scriptTaskId
    const totalPages = toNonNegativeInt(
      resultProgress?.total ?? result?.total,
      state.totalPages,
    )
    const succeededPages = toNonNegativeInt(
      resultProgress?.succeeded ?? resultProgress?.completed ?? result?.succeeded,
      state.succeededPages,
    )
    const failedPages = toNonNegativeInt(
      resultProgress?.failed ?? result?.failed,
      state.failedPages,
    )
    const completedCandidates = toNonNegativeInt(
      resultProgress?.completed_candidates,
      state.completedCandidates,
    )
    const totalCandidates = toNonNegativeInt(
      resultProgress?.total_candidates,
      state.totalCandidates,
    )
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
      batchTaskId,
      scriptTaskId,
      status: nextStatus,
      totalPages,
      succeededPages,
      failedPages,
      completedCandidates,
      totalCandidates,
      percentage:
        nextStatus === 'succeeded' && failedPages === 0
          ? 100
          : computePercentage(
              succeededPages,
              failedPages,
              totalPages,
              completedCandidates,
              totalCandidates,
              state.percentage,
            ),
      errorCode: nextErrorCode,
      errorParams: nextErrorParams,
      lastSeq: Math.max(state.lastSeq, event.seq),
    }
  }

  if (event.type === 'progress') {
    const data = event.data
    const stage = typeof data.stage === 'string' ? data.stage : ''
    const batchTaskId = typeof data.task_id === 'number' ? data.task_id : state.batchTaskId
    const scriptTaskId =
      typeof data.script_task_id === 'number' ? data.script_task_id : state.scriptTaskId
    const totalPages = toNonNegativeInt(data.total, state.totalPages)
    const succeededPages = toNonNegativeInt(data.succeeded ?? data.completed, state.succeededPages)
    const failedPages = toNonNegativeInt(data.failed, state.failedPages)
    const completedCandidates = toNonNegativeInt(data.completed_candidates, state.completedCandidates)
    const totalCandidates = toNonNegativeInt(data.total_candidates, state.totalCandidates)
    const batchSize =
      typeof data.batch_size === 'number' && Number.isFinite(data.batch_size)
        ? Math.max(0, Math.trunc(data.batch_size))
        : state.batchSize

    const imageRecord = stage === 'image' ? toRecord(data.image) : null
    const images = imageRecord ? upsertImageList(state.images, imageRecord) : state.images

    let timeline = state.timeline
    if (
      stage === 'start' ||
      stage === 'page_task' ||
      stage === 'queued' ||
      stage === 'image' ||
      stage === 'page_done' ||
      stage === 'page_error'
    ) {
      const timelinePayload: Record<string, unknown> =
        stage === 'image' && imageRecord
          ? { ...data, ...imageRecord }
          : stage === 'page_error'
            ? { ...data, code: data.error_code }
            : { ...data }
      timeline = appendTimeline(timeline, {
        seq: event.seq,
        kind: stage === 'page_error' ? 'error' : stage,
        payload: timelinePayload,
      })
    }

    return {
      ...state,
      batchTaskId,
      scriptTaskId,
      status: state.status === 'idle' || state.status === 'queued' ? 'running' : state.status,
      totalPages,
      succeededPages,
      failedPages,
      completedCandidates,
      totalCandidates,
      batchSize,
      percentage: computePercentage(
        succeededPages,
        failedPages,
        totalPages,
        completedCandidates,
        totalCandidates,
        state.percentage,
      ),
      images,
      timeline,
      lastSeq: Math.max(state.lastSeq, event.seq),
    }
  }

  if (event.type === 'error') {
    const code = event.data.error_code
    const kind: ImageGenerationTimelineEntry['kind'] =
      code === 'image_generation.batch_busy'
        ? 'busy'
        : GENERATION_RECOVERY_GUARD_CODES.has(code)
          ? 'recovery_blocked'
          : 'error'
    return {
      ...state,
      errorCode: code,
      errorParams: { ...event.data.error_params },
      timeline: appendTimeline(state.timeline, {
        seq: event.seq,
        kind,
        payload: {
          code,
          error_params: { ...event.data.error_params },
        },
      }),
      lastSeq: Math.max(state.lastSeq, event.seq),
    }
  }

  if (state.done) {
    return state
  }

  const finalStatus = event.data.status
  const finalErrorCode = event.data.error_code ?? (finalStatus === 'failed' ? state.errorCode : null)
  const finalErrorParams =
    event.data.error_params && Object.keys(event.data.error_params).length > 0
      ? { ...event.data.error_params }
      : finalStatus === 'failed'
        ? state.errorParams
        : {}

  let timeline = state.timeline
  const doneSeq = Math.max(state.lastSeq, event.seq) + 1
  if (finalStatus === 'suspended') {
    timeline = appendTimeline(timeline, {
      seq: doneSeq,
      kind: 'suspended',
      payload: { task_id: state.batchTaskId ?? event.data.target_id },
    })
  } else if (!(finalStatus === 'failed' && finalErrorCode && GENERATION_RECOVERY_GUARD_CODES.has(finalErrorCode))) {
    timeline = appendTimeline(timeline, {
      seq: doneSeq,
      kind: 'done',
      payload: {
        task_id: state.batchTaskId ?? event.data.target_id,
        status: finalStatus,
        total: state.totalPages,
        succeeded: state.succeededPages,
        failed: state.failedPages,
        ...(finalErrorCode ? { code: finalErrorCode } : {}),
      },
    })
  }

  return {
    ...state,
    batchTaskId: state.batchTaskId ?? event.data.target_id,
    status: finalStatus,
    percentage:
      finalStatus === 'succeeded' && state.failedPages === 0 ? 100 : state.percentage,
    timeline,
    errorCode: finalErrorCode,
    errorParams: finalErrorParams,
    done: true,
    lastSeq: Math.max(state.lastSeq, event.seq),
  }
}

/** 将实时 Job 归约状态合入当前展示的 GenerationTask 批次摘要。 */
export const applyImageGenerationRunToBatch = (
  batch: GenerationTask,
  state: ImageGenerationRunState,
  options: { fallbackStatus?: GenerationTask['status'] } = {},
): GenerationTask => {
  if (state.batchTaskId !== null && state.batchTaskId !== batch.id) return batch
  const nextStatus =
    state.status === 'idle' ? batch.status : mapJobStatusToGenerationTaskStatus(state.status)
  const isRecoveryGuard =
    state.status === 'failed' &&
    state.errorCode !== null &&
    GENERATION_RECOVERY_GUARD_CODES.has(state.errorCode)
  const fallbackStatus =
    options.fallbackStatus && !['pending', 'running'].includes(options.fallbackStatus)
      ? options.fallbackStatus
      : 'suspended'
  const resolvedStatus = isRecoveryGuard
    ? ['pending', 'running'].includes(batch.status)
      ? fallbackStatus
      : batch.status
    : nextStatus
  const completedCandidates = Math.max(
    batch.progress?.completed_candidates ?? 0,
    state.completedCandidates,
  )
  return {
    ...batch,
    status: resolvedStatus,
    progress:
      batch.progress || state.totalCandidates > 0 || completedCandidates > 0
        ? {
            completed_candidates: completedCandidates,
            images_count: Math.max(batch.progress?.images_count ?? 0, state.images.length),
            latest_image_id: state.images.at(-1)?.id ?? batch.progress?.latest_image_id ?? null,
            active_runs:
              resolvedStatus === 'pending' || resolvedStatus === 'running'
                ? Math.max(1, batch.progress?.active_runs ?? 0)
                : 0,
          }
        : batch.progress,
    error_code:
      resolvedStatus === 'pending' || resolvedStatus === 'running' || resolvedStatus === 'succeeded'
        ? null
        : state.done
          ? state.errorCode
          : state.errorCode ?? batch.error_code ?? null,
  }
}
