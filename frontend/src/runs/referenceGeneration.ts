import type { JobStatus, JobStreamEvent } from '@/api/jobs'
import type { ReferenceTask } from '@/api/references'

export type ReferenceGenerationRunUpdate = {
  seq: number
  runId: number
  candidateIndex: number
  role: string
  errorCode: string | null
}

export type ReferenceGenerationRunState = {
  taskId: number | null
  status: JobStatus | 'idle'
  completed: number
  failed: number
  total: number
  percentage: number
  errorCode: string | null
  errorParams: Record<string, unknown>
  lastRun: ReferenceGenerationRunUpdate | null
  runUpdates: ReferenceGenerationRunUpdate[]
  done: boolean
  lastSeq: number
}

const toNonNegativeInt = (value: unknown, fallback: number): number => {
  if (typeof value !== 'number' || !Number.isFinite(value)) return fallback
  return Math.max(0, Math.trunc(value))
}

const computePercentage = (completed: number, failed: number, total: number, fallback: number): number => {
  if (total <= 0) return fallback
  return Math.max(0, Math.min(100, Math.round(((completed + failed) / total) * 100)))
}

export const mapJobStatusToReferenceTaskStatus = (status: JobStatus): ReferenceTask['status'] =>
  status === 'queued' ? 'pending' : status

export const mapReferenceTaskStatusToJobStatus = (
  status: ReferenceTask['status'] | string | undefined,
): JobStatus | 'idle' => {
  if (status === 'pending' || status === 'queued') return 'queued'
  if (status === 'running' || status === 'succeeded' || status === 'failed' || status === 'suspended') {
    return status
  }
  return 'idle'
}

export const createReferenceGenerationRunState = (
  task?: Pick<ReferenceTask, 'id' | 'status' | 'progress' | 'error_code'> | null,
): ReferenceGenerationRunState => {
  const completed = toNonNegativeInt(task?.progress?.completed, 0)
  const failed = toNonNegativeInt(task?.progress?.failed, 0)
  const total = toNonNegativeInt(task?.progress?.total, 0)
  const status = mapReferenceTaskStatusToJobStatus(task?.status)
  return {
    taskId: task?.id ?? null,
    status,
    completed,
    failed,
    total,
    percentage: computePercentage(completed, failed, total, status === 'succeeded' ? 100 : 0),
    errorCode: task?.error_code ?? null,
    errorParams: {},
    lastRun: null,
    runUpdates: [],
    // 仅在归约到本轮事件流的 done 帧后置为 true，避免续跑初态继承旧终态而跳过新 done。
    done: false,
    lastSeq: 0,
  }
}

const extractProgressRecord = (source: unknown): Record<string, unknown> | null => {
  if (source !== null && typeof source === 'object' && !Array.isArray(source)) {
    return source as Record<string, unknown>
  }
  return null
}

/** 参考图生成 Job 事件纯函数归约器：支持重复/重放事件幂等处理，不修改入参状态。 */
export const reduceReferenceGenerationEvent = (
  state: ReferenceGenerationRunState,
  event: JobStreamEvent,
): ReferenceGenerationRunState => {
  if (event.type !== 'done' && event.seq > 0 && event.seq <= state.lastSeq) {
    return state
  }

  if (event.type === 'status') {
    const resultProgress = extractProgressRecord(event.data.result?.progress)
    const completed = resultProgress
      ? toNonNegativeInt(resultProgress.completed, state.completed)
      : state.completed
    const failed = resultProgress
      ? toNonNegativeInt(resultProgress.failed, state.failed)
      : state.failed
    const total = resultProgress ? toNonNegativeInt(resultProgress.total, state.total) : state.total
    const nextStatus = event.data.status
    const nextTaskId =
      typeof event.data.result?.task_id === 'number' ? event.data.result.task_id : state.taskId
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
      taskId: nextTaskId,
      status: nextStatus,
      completed,
      failed,
      total,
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
    const progressRecord = extractProgressRecord(event.data.progress) ?? event.data
    const completed = toNonNegativeInt(progressRecord.completed, state.completed)
    const failed = toNonNegativeInt(progressRecord.failed, state.failed)
    const total = toNonNegativeInt(progressRecord.total, state.total)
    const taskId = typeof event.data.task_id === 'number' ? event.data.task_id : state.taskId
    const runUpdate: ReferenceGenerationRunUpdate | null =
      typeof event.data.run_id === 'number'
        ? {
            seq: event.seq,
            runId: event.data.run_id,
            candidateIndex: toNonNegativeInt(event.data.candidate_index, 0),
            role: typeof event.data.role === 'string' ? event.data.role : '',
            errorCode: typeof event.data.error_code === 'string' ? event.data.error_code : null,
          }
        : null
    const alreadyRecorded =
      runUpdate !== null && state.runUpdates.some((item) => item.seq === runUpdate.seq && runUpdate.seq > 0)
    const runUpdates =
      runUpdate && !alreadyRecorded ? [...state.runUpdates, runUpdate] : state.runUpdates

    return {
      ...state,
      taskId,
      status: state.status === 'idle' || state.status === 'queued' ? 'running' : state.status,
      completed,
      failed,
      total,
      percentage: computePercentage(completed, failed, total, state.percentage),
      lastRun: runUpdate ?? state.lastRun,
      runUpdates,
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
    taskId: state.taskId ?? event.data.target_id,
    status: finalStatus,
    percentage: finalStatus === 'succeeded' ? 100 : state.percentage,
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

/** 将实时 Job 归约状态合入参考图任务对象，在完整快照回读完成前提供无闪烁进度更新。 */
export const applyReferenceRunToTask = (
  task: ReferenceTask,
  state: ReferenceGenerationRunState,
): ReferenceTask => {
  if (state.taskId !== null && state.taskId !== task.id) return task
  const nextStatus =
    state.status === 'idle' ? task.status : mapJobStatusToReferenceTaskStatus(state.status)
  const hasProgress = state.total > 0 || state.completed > 0 || state.failed > 0
  return {
    ...task,
    status: nextStatus,
    progress: hasProgress
      ? {
          ...task.progress,
          completed: state.completed,
          failed: state.failed,
          total: state.total > 0 ? state.total : task.progress.total,
        }
      : task.progress,
    error_code:
      nextStatus === 'running' || nextStatus === 'pending' || nextStatus === 'succeeded'
        ? null
        : state.done
          ? state.errorCode
          : state.errorCode ?? task.error_code,
  }
}
