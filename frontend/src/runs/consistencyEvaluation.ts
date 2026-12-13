import type { ConsistencyEvaluationTask } from '@/api/consistencyEvaluation'
import type { JobStatus, JobStreamEvent } from '@/api/jobs'

export type ConsistencyEvaluationRunState = {
  taskId: number | null
  jobStatus: JobStatus | 'idle'
  taskStatus: ConsistencyEvaluationTask['status'] | 'idle'
  phase: string | null
  completed: number
  total: number
  percentage: number | null
  comfyui: Record<string, unknown> | null
  progress: Record<string, unknown>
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

export const mapJobStatusToConsistencyStatus = (
  status: JobStatus,
  phase?: string | null,
): ConsistencyEvaluationTask['status'] => {
  if (status === 'queued') return 'pending'
  if (status === 'running') {
    return phase === 'waiting_comfyui' ? 'waiting_resource' : 'running'
  }
  return status
}

const mapConsistencyStatusToJobStatus = (
  status: ConsistencyEvaluationTask['status'] | string | undefined,
): JobStatus | 'idle' => {
  if (status === 'pending' || status === 'queued') return 'queued'
  if (status === 'waiting_resource' || status === 'running') return 'running'
  if (status === 'succeeded' || status === 'failed' || status === 'suspended') return status
  return 'idle'
}

export const createConsistencyEvaluationRunState = (
  task?: Pick<ConsistencyEvaluationTask, 'id' | 'status' | 'progress' | 'error_code'> | null,
): ConsistencyEvaluationRunState => {
  const progress: Record<string, unknown> = { ...task?.progress }
  const phase = typeof progress.phase === 'string' ? progress.phase : null
  const completed = toNonNegativeInt(progress.completed_tracks ?? progress.completed, 0)
  const total = toNonNegativeInt(progress.total_tracks ?? progress.total, 0)
  const jobStatus = mapConsistencyStatusToJobStatus(task?.status)
  const taskStatus = task?.status ?? 'idle'
  return {
    taskId: task?.id ?? null,
    jobStatus,
    taskStatus,
    phase,
    completed,
    total,
    percentage:
      taskStatus === 'succeeded'
        ? 100
        : total > 0
          ? Math.max(0, Math.min(100, Math.round((completed / total) * 100)))
          : null,
    comfyui: toRecord(progress.comfyui),
    progress,
    errorCode: task?.error_code ?? null,
    errorParams: {},
    // 仅在归约到本轮事件流的 done 帧后置为 true，避免重跑初态继承旧终态而跳过新 done。
    done: false,
    lastSeq: 0,
  }
}

/** 一致性评测 Job 事件纯函数归约器：追踪等待 ComfyUI 释放显存、ViStoryBench 推理与终态。 */
export const reduceConsistencyEvaluationEvent = (
  state: ConsistencyEvaluationRunState,
  event: JobStreamEvent,
): ConsistencyEvaluationRunState => {
  if (event.type !== 'done' && event.seq > 0 && event.seq <= state.lastSeq) {
    return state
  }

  if (event.type === 'status') {
    const nextJobStatus = event.data.status
    const resultProgress = toRecord(event.data.result?.progress)
    const nextProgress = resultProgress ? { ...state.progress, ...resultProgress } : state.progress
    const explicitPhase = typeof nextProgress.phase === 'string' ? nextProgress.phase : null
    const nextPhase =
      explicitPhase ??
      (nextJobStatus === 'failed'
        ? 'failed'
        : nextJobStatus === 'suspended'
          ? 'suspended'
          : state.phase)
    const completed = toNonNegativeInt(
      nextProgress.completed_tracks ?? nextProgress.completed,
      state.completed,
    )
    const total = toNonNegativeInt(nextProgress.total_tracks ?? nextProgress.total, state.total)
    const nextTaskId =
      typeof event.data.result?.task_id === 'number' ? event.data.result.task_id : state.taskId
    const nextTaskStatus = mapJobStatusToConsistencyStatus(nextJobStatus, nextPhase)

    return {
      ...state,
      taskId: nextTaskId,
      jobStatus: nextJobStatus,
      taskStatus: nextTaskStatus,
      phase: nextPhase,
      completed,
      total,
      percentage:
        nextJobStatus === 'succeeded'
          ? 100
          : total > 0
            ? Math.max(0, Math.min(100, Math.round((completed / total) * 100)))
            : state.percentage,
      comfyui: toRecord(nextProgress.comfyui) ?? state.comfyui,
      progress: nextPhase ? { ...nextProgress, phase: nextPhase } : nextProgress,
      errorCode:
        nextJobStatus === 'running'
          ? null
          : event.data.error_code !== undefined
            ? event.data.error_code
            : nextJobStatus === 'suspended'
              ? null
              : state.errorCode,
      errorParams:
        nextJobStatus === 'running'
          ? {}
          : event.data.error_params !== undefined
            ? { ...event.data.error_params }
            : nextJobStatus === 'suspended'
              ? {}
              : state.errorParams,
      lastSeq: Math.max(state.lastSeq, event.seq),
    }
  }

  if (event.type === 'progress') {
    const { task_id: eventTaskId, ...progressPatch } = event.data
    const nextProgress = { ...state.progress, ...progressPatch }
    const nextPhase = typeof nextProgress.phase === 'string' ? nextProgress.phase : state.phase
    const completed = toNonNegativeInt(
      nextProgress.completed_tracks ?? nextProgress.completed,
      state.completed,
    )
    const total = toNonNegativeInt(nextProgress.total_tracks ?? nextProgress.total, state.total)
    const nextJobStatus =
      state.jobStatus === 'idle' || state.jobStatus === 'queued' ? 'running' : state.jobStatus
    const nextTaskStatus =
      nextPhase === 'waiting_comfyui'
        ? 'waiting_resource'
        : nextJobStatus === 'running'
          ? 'running'
          : state.taskStatus

    return {
      ...state,
      taskId: typeof eventTaskId === 'number' ? eventTaskId : state.taskId,
      jobStatus: nextJobStatus,
      taskStatus: nextTaskStatus,
      phase: nextPhase,
      completed,
      total,
      percentage:
        total > 0 ? Math.max(0, Math.min(100, Math.round((completed / total) * 100))) : state.percentage,
      comfyui: toRecord(nextProgress.comfyui) ?? state.comfyui,
      progress: nextProgress,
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
  const finalPhase =
    finalStatus === 'failed'
      ? 'failed'
      : finalStatus === 'suspended'
        ? 'suspended'
        : state.phase
  return {
    ...state,
    taskId: state.taskId ?? event.data.target_id,
    jobStatus: finalStatus,
    taskStatus: mapJobStatusToConsistencyStatus(finalStatus, finalPhase),
    phase: finalPhase,
    percentage: finalStatus === 'succeeded' ? 100 : state.percentage,
    progress: finalPhase ? { ...state.progress, phase: finalPhase } : state.progress,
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

/** 将实时 Job 归约状态合入当前页面展示的一致性评测任务对象。 */
export const applyConsistencyRunToTask = (
  task: ConsistencyEvaluationTask,
  state: ConsistencyEvaluationRunState,
): ConsistencyEvaluationTask => {
  if (state.taskId !== null && state.taskId !== task.id) return task
  const nextStatus = state.taskStatus === 'idle' ? task.status : state.taskStatus
  return {
    ...task,
    status: nextStatus,
    progress: { ...task.progress, ...state.progress },
    error_code:
      nextStatus === 'pending' ||
      nextStatus === 'waiting_resource' ||
      nextStatus === 'running' ||
      nextStatus === 'succeeded'
        ? null
        : state.done
          ? state.errorCode
          : state.errorCode ?? task.error_code,
  }
}
