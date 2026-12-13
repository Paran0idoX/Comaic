import type { JobStatus, JobStreamEvent } from '@/api/jobs'
import type { CharacterExtractionProposal } from '@/api/outline'

export type CharacterExtractionPhase = 'idle' | 'extracting_characters' | 'ready'

export type CharacterExtractionRunState = {
  projectId: number | null
  outlineVersionId: number | null
  status: JobStatus | 'idle'
  phase: CharacterExtractionPhase
  proposal: CharacterExtractionProposal | null
  errorCode: string | null
  errorParams: Record<string, unknown>
  done: boolean
  lastSeq: number
}

const toRecord = (value: unknown): Record<string, unknown> | null =>
  value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null

const toProposal = (value: unknown): CharacterExtractionProposal | null => {
  const rec = toRecord(value)
  if (!rec) return null
  if (typeof rec.id !== 'number' || !Array.isArray(rec.items)) return null
  return rec as unknown as CharacterExtractionProposal
}

export const createCharacterExtractionRunState = (
  projectId: number | null = null,
): CharacterExtractionRunState => ({
  projectId,
  outlineVersionId: null,
  status: 'idle',
  phase: 'idle',
  proposal: null,
  errorCode: null,
  errorParams: {},
  done: false,
  lastSeq: 0,
})

/** 显式大纲角色提取 Job 的纯函数事件归约器：捕获提取进度、Diff 草案与终态错误码。 */
export const reduceCharacterExtractionEvent = (
  state: CharacterExtractionRunState,
  event: JobStreamEvent,
): CharacterExtractionRunState => {
  if (event.type !== 'done' && event.seq > 0 && event.seq <= state.lastSeq) {
    return state
  }

  if (event.type === 'status') {
    const nextStatus = event.data.status
    const result = toRecord(event.data.result)
    const proposal = toProposal(result?.proposal) ?? state.proposal
    const projectId = typeof result?.project_id === 'number' ? result.project_id : state.projectId
    const clearsOldError =
      nextStatus === 'queued' || nextStatus === 'running' || nextStatus === 'succeeded'
    return {
      ...state,
      projectId,
      status: nextStatus,
      phase: proposal ? 'ready' : state.phase,
      proposal,
      errorCode: clearsOldError
        ? null
        : event.data.error_code !== undefined
          ? event.data.error_code
          : state.errorCode,
      errorParams: clearsOldError
        ? {}
        : event.data.error_params !== undefined
          ? { ...event.data.error_params }
          : state.errorParams,
      lastSeq: Math.max(state.lastSeq, event.seq),
    }
  }

  if (event.type === 'progress') {
    const data = event.data
    const kind = typeof data.kind === 'string' ? data.kind : ''
    const projectId = typeof data.project_id === 'number' ? data.project_id : state.projectId
    const outlineVersionId =
      typeof data.outline_version_id === 'number' ? data.outline_version_id : state.outlineVersionId
    const proposal = toProposal(data.proposal) ?? state.proposal
    const phase: CharacterExtractionPhase =
      kind === 'extraction_ready' || proposal
        ? 'ready'
        : kind === 'extracting_characters'
          ? 'extracting_characters'
          : state.phase
    return {
      ...state,
      projectId,
      outlineVersionId,
      status: state.status === 'idle' || state.status === 'queued' ? 'running' : state.status,
      phase,
      proposal,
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
