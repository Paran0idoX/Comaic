import type { JobStatus, JobStreamEvent } from '@/api/jobs'
import type { OutlineVersion } from '@/api/outline'

export type OutlineSnapshotPhase = 'idle' | 'extracting_characters' | 'saved'

export type OutlineSnapshotRunState = {
  sessionId: number | null
  projectId: number | null
  threadId: string | null
  status: JobStatus | 'idle'
  phase: OutlineSnapshotPhase
  savedOutline: OutlineVersion | null
  errorCode: string | null
  errorParams: Record<string, unknown>
  done: boolean
  lastSeq: number
}

const toRecord = (value: unknown): Record<string, unknown> | null =>
  value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null

const toOutlineVersion = (value: unknown): OutlineVersion | null => {
  const rec = toRecord(value)
  if (!rec) return null
  if (typeof rec.version_id !== 'number' || typeof rec.outline !== 'string') return null
  return rec as unknown as OutlineVersion
}

export const createOutlineSnapshotRunState = (
  sessionId: number | null = null,
  projectId: number | null = null,
): OutlineSnapshotRunState => ({
  sessionId,
  projectId,
  threadId: null,
  status: 'idle',
  phase: 'idle',
  savedOutline: null,
  errorCode: null,
  errorParams: {},
  done: false,
  lastSeq: 0,
})

/** 大纲版本快照 Job 的纯函数事件归约器：捕获角色提取进度、落库版本与终态错误码。 */
export const reduceOutlineSnapshotEvent = (
  state: OutlineSnapshotRunState,
  event: JobStreamEvent,
): OutlineSnapshotRunState => {
  if (event.type !== 'done' && event.seq > 0 && event.seq <= state.lastSeq) {
    return state
  }

  if (event.type === 'status') {
    const nextStatus = event.data.status
    const result = toRecord(event.data.result)
    const savedOutline = toOutlineVersion(result?.outline) ?? state.savedOutline
    const sessionId = typeof result?.session_id === 'number' ? result.session_id : state.sessionId
    const projectId = typeof result?.project_id === 'number' ? result.project_id : state.projectId
    const threadId = typeof result?.thread_id === 'string' ? result.thread_id : state.threadId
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
      sessionId,
      projectId,
      threadId,
      status: nextStatus,
      phase: savedOutline ? 'saved' : state.phase,
      savedOutline,
      errorCode: nextErrorCode,
      errorParams: nextErrorParams,
      lastSeq: Math.max(state.lastSeq, event.seq),
    }
  }

  if (event.type === 'progress') {
    const data = event.data
    const kind = typeof data.kind === 'string' ? data.kind : ''
    const sessionId = typeof data.session_id === 'number' ? data.session_id : state.sessionId
    const projectId = typeof data.project_id === 'number' ? data.project_id : state.projectId
    const threadId = typeof data.thread_id === 'string' ? data.thread_id : state.threadId
    const savedOutline = toOutlineVersion(data.outline) ?? state.savedOutline
    const phase: OutlineSnapshotPhase =
      kind === 'outline_saved' || savedOutline
        ? 'saved'
        : kind === 'extracting_characters'
          ? 'extracting_characters'
          : state.phase

    return {
      ...state,
      sessionId,
      projectId,
      threadId,
      status: state.status === 'idle' || state.status === 'queued' ? 'running' : state.status,
      phase,
      savedOutline,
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
      sessionId: job.target_type === 'conversation_session' ? job.target_id : state.sessionId,
      projectId: job.project_id ?? state.projectId,
      status: job.status,
      phase: job.status === 'succeeded' ? 'saved' : state.phase,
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
