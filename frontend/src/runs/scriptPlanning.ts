import type { JobStatus, JobStreamEvent } from '@/api/jobs'
import type { ComicScript, ScriptSection } from '@/api/scripts'

export type ScriptPlanningPhase = 'idle' | 'planning' | 'retrying' | 'ready'

export type ScriptPlanningRunState = {
  scriptId: number | null
  projectId: number | null
  status: JobStatus | 'idle'
  phase: ScriptPlanningPhase
  attempt: number
  script: ComicScript | null
  sections: ScriptSection[] | null
  errorCode: string | null
  errorParams: Record<string, unknown>
  done: boolean
  lastSeq: number
}

const toRecord = (value: unknown): Record<string, unknown> | null =>
  value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null

export const createScriptPlanningRunState = (
  scriptId: number | null = null,
  projectId: number | null = null,
): ScriptPlanningRunState => ({
  scriptId,
  projectId,
  status: 'idle',
  phase: 'idle',
  attempt: 1,
  script: null,
  sections: null,
  errorCode: null,
  errorParams: {},
  done: false,
  lastSeq: 0,
})

/** Step 1 分段规划 Job 的纯函数事件归约器：追踪规划重试、草案落库与终态。 */
export const reduceScriptPlanningEvent = (
  state: ScriptPlanningRunState,
  event: JobStreamEvent,
): ScriptPlanningRunState => {
  if (event.type !== 'done' && event.seq > 0 && event.seq <= state.lastSeq) {
    return state
  }

  if (event.type === 'status') {
    const nextStatus = event.data.status
    const result = toRecord(event.data.result)
    const scriptId = typeof result?.script_id === 'number' ? result.script_id : state.scriptId
    const projectId = typeof result?.project_id === 'number' ? result.project_id : state.projectId
    const clearsOldError =
      nextStatus === 'queued' || nextStatus === 'running' || nextStatus === 'succeeded'
    return {
      ...state,
      scriptId,
      projectId,
      status: nextStatus,
      phase: nextStatus === 'succeeded' ? 'ready' : state.phase,
      errorCode: clearsOldError
        ? null
        : event.data.error_code !== undefined
          ? event.data.error_code
          : nextStatus === 'suspended'
            ? null
            : state.errorCode,
      errorParams: clearsOldError
        ? {}
        : event.data.error_params !== undefined
          ? { ...event.data.error_params }
          : nextStatus === 'suspended'
            ? {}
            : state.errorParams,
      lastSeq: Math.max(state.lastSeq, event.seq),
    }
  }

  if (event.type === 'progress') {
    const data = event.data
    const kind = typeof data.kind === 'string' ? data.kind : ''
    const code = typeof data.code === 'string' ? data.code : ''
    const scriptId = typeof data.script_id === 'number' ? data.script_id : state.scriptId
    const projectId = typeof data.project_id === 'number' ? data.project_id : state.projectId
    let phase = state.phase
    let attempt = state.attempt
    let script = state.script
    let sections = state.sections

    if (kind === 'phase' && code === 'script.planning.started') {
      phase = 'planning'
    } else if (kind === 'phase' && code === 'script.planning.retry') {
      phase = 'retrying'
      if (typeof data.attempt === 'number') attempt = data.attempt
    } else if (kind === 'plan_ready') {
      phase = 'ready'
      if (toRecord(data.script)) script = data.script as unknown as ComicScript
      if (Array.isArray(data.sections)) sections = data.sections as unknown as ScriptSection[]
    }

    return {
      ...state,
      scriptId,
      projectId,
      status: state.status === 'idle' || state.status === 'queued' ? 'running' : state.status,
      phase,
      attempt,
      script,
      sections,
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
      scriptId: state.scriptId ?? job.target_id,
      projectId: job.project_id ?? state.projectId,
      status: job.status,
      phase: job.status === 'succeeded' ? 'ready' : state.phase,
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
