import type { JobStatus, JobStreamEvent } from '@/api/jobs'
import type { ComicScript, ScriptPage, ScriptSection } from '@/api/scripts'

export type ScriptWritingJobKind = 'script_writing' | 'script_review'

export type ScriptRunEventEntry = {
  seq: number
  kind: string
  payload: Record<string, unknown>
}

export type ScriptRunReviewSummary = {
  total: number
  passed: number
  failed: number
  failedPageNos: number[]
}

export type ScriptWritingRunState = {
  jobKind: ScriptWritingJobKind | null
  scriptId: number | null
  projectId: number | null
  status: JobStatus | 'idle'
  total: number
  completed: number
  failed: number
  percentage: number
  sectionsById: Record<number, ScriptSection>
  pagesById: Record<number, ScriptPage>
  timeline: ScriptRunEventEntry[]
  structureRevision: number
  reviewSummary: ScriptRunReviewSummary | null
  errorCode: string | null
  errorParams: Record<string, unknown>
  done: boolean
  lastSeq: number
}

const MAX_TIMELINE_ENTRIES = 200

const toNonNegativeInt = (value: unknown, fallback: number): number => {
  if (typeof value !== 'number' || !Number.isFinite(value)) return fallback
  return Math.max(0, Math.trunc(value))
}

const toPositiveInt = (value: unknown, fallback: number | null): number | null => {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value <= 0) return fallback
  return value
}

const toRecord = (value: unknown): Record<string, unknown> | null =>
  value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null

const toIntArray = (value: unknown): number[] => {
  if (!Array.isArray(value)) return []
  return value
    .map((item) => (typeof item === 'number' && Number.isSafeInteger(item) ? item : null))
    .filter((item): item is number => item !== null)
}

const isScriptSection = (value: unknown): value is ScriptSection => {
  const rec = toRecord(value)
  return Boolean(
    rec &&
      typeof rec.id === 'number' &&
      typeof rec.script_id === 'number' &&
      typeof rec.section_no === 'number',
  )
}

const isScriptPage = (value: unknown): value is ScriptPage => {
  const rec = toRecord(value)
  return Boolean(
    rec &&
      typeof rec.id === 'number' &&
      typeof rec.project_id === 'number' &&
      typeof rec.page_no === 'number',
  )
}

const computePercentage = (
  completed: number,
  failed: number,
  total: number,
  fallback: number,
): number => {
  if (total <= 0) return fallback
  const processed = completed + failed
  return Math.max(0, Math.min(100, Math.round((processed / total) * 100)))
}

const prependTimeline = (
  timeline: ScriptRunEventEntry[],
  entry: ScriptRunEventEntry,
): ScriptRunEventEntry[] => [entry, ...timeline].slice(0, MAX_TIMELINE_ENTRIES)

export const createScriptWritingRunState = (
  script?: Pick<ComicScript, 'id' | 'project_id' | 'total_pages'> | null,
  jobKind: ScriptWritingJobKind | null = null,
): ScriptWritingRunState => ({
  jobKind,
  scriptId: script?.id ?? null,
  projectId: script?.project_id ?? null,
  status: 'idle',
  total: jobKind === 'script_review' ? 0 : toNonNegativeInt(script?.total_pages, 0),
  completed: 0,
  failed: 0,
  percentage: 0,
  sectionsById: {},
  pagesById: {},
  timeline: [],
  structureRevision: 0,
  reviewSummary: null,
  errorCode: null,
  errorParams: {},
  done: false,
  lastSeq: 0,
})

/** Step 2 页面脚本写作与复审 Job 事件纯函数归约器：幂等消费重放与实时事件。 */
export const reduceScriptWritingEvent = (
  state: ScriptWritingRunState,
  event: JobStreamEvent,
): ScriptWritingRunState => {
  if (event.type !== 'done' && event.seq > 0 && event.seq <= state.lastSeq) {
    return state
  }

  if (event.type === 'status') {
    const result = toRecord(event.data.result)
    const resultProgress = toRecord(result?.progress)
    const nextStatus = event.data.status
    const scriptId = toPositiveInt(result?.script_id, state.scriptId)
    const projectId = toPositiveInt(result?.project_id, state.projectId)
    const total = resultProgress
      ? toNonNegativeInt(resultProgress.total, state.total)
      : toNonNegativeInt(result?.total, state.total)
    const completed = resultProgress
      ? toNonNegativeInt(resultProgress.completed, state.completed)
      : toNonNegativeInt(result?.passed, state.completed)
    const failed = resultProgress
      ? toNonNegativeInt(resultProgress.failed, state.failed)
      : toNonNegativeInt(result?.failed, state.failed)
    const hasReviewSummary =
      result !== null &&
      (typeof result.passed === 'number' ||
        typeof result.failed === 'number' ||
        Array.isArray(result.failed_page_nos))
    const reviewSummary: ScriptRunReviewSummary | null = hasReviewSummary
      ? {
          total: toNonNegativeInt(result?.total, total),
          passed: toNonNegativeInt(result?.passed, completed),
          failed: toNonNegativeInt(result?.failed, failed),
          failedPageNos: toIntArray(result?.failed_page_nos),
        }
      : state.reviewSummary
    const clearsOldError =
      nextStatus === 'queued' || nextStatus === 'running' || nextStatus === 'succeeded'

    return {
      ...state,
      scriptId,
      projectId,
      status: nextStatus,
      total,
      completed,
      failed,
      percentage:
        nextStatus === 'succeeded'
          ? 100
          : computePercentage(completed, failed, total, state.percentage),
      reviewSummary,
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
    const kind = typeof data.kind === 'string' && data.kind ? data.kind : 'phase'
    const scriptId = toPositiveInt(data.script_id, state.scriptId)
    const projectId = toPositiveInt(data.project_id, state.projectId)
    const total = toNonNegativeInt(data.total, state.total)
    const completed = toNonNegativeInt(data.completed, state.completed)
    const failed = toNonNegativeInt(data.failed, state.failed)
    const inferredKind: ScriptWritingJobKind | null =
      state.jobKind ??
      (kind === 'phase' && data.code === 'script.review_existing.started'
        ? 'script_review'
        : kind === 'section' || kind === 'section_pages'
          ? 'script_writing'
          : null)

    let sectionsById = state.sectionsById
    let pagesById = state.pagesById
    let structureRevision = state.structureRevision

    if (kind === 'section') {
      const candidate = data.section ?? data
      if (isScriptSection(candidate)) {
        sectionsById = { ...sectionsById, [candidate.id]: candidate }
      }
    } else if (kind === 'page') {
      if (isScriptPage(data.page)) {
        pagesById = { ...pagesById, [data.page.id]: data.page }
      }
    } else if (kind === 'section_pages') {
      if (isScriptSection(data.section)) {
        sectionsById = { ...sectionsById, [data.section.id]: data.section }
      }
      if (Array.isArray(data.pages)) {
        const nextPages = { ...pagesById }
        for (const item of data.pages) {
          if (isScriptPage(item)) {
            nextPages[item.id] = item
          }
        }
        pagesById = nextPages
      }
      structureRevision += 1
    }

    const timeline = prependTimeline(state.timeline, {
      seq: event.seq,
      kind,
      payload: data,
    })

    return {
      ...state,
      jobKind: inferredKind,
      scriptId,
      projectId,
      status: state.status === 'idle' || state.status === 'queued' ? 'running' : state.status,
      total,
      completed,
      failed,
      percentage: computePercentage(completed, failed, total, state.percentage),
      sectionsById,
      pagesById,
      timeline,
      structureRevision,
      lastSeq: Math.max(state.lastSeq, event.seq),
    }
  }

  if (event.type === 'error') {
    const timeline = prependTimeline(state.timeline, {
      seq: event.seq,
      kind: 'error',
      payload: {
        code: event.data.error_code,
        error_params: { ...event.data.error_params },
      },
    })
    return {
      ...state,
      errorCode: event.data.error_code,
      errorParams: { ...event.data.error_params },
      timeline,
      lastSeq: Math.max(state.lastSeq, event.seq),
    }
  }

  if (state.done) {
    return state
  }

  const finalStatus = event.data.status
  const nextKind: ScriptWritingJobKind | null =
    event.data.kind === 'script_review'
      ? 'script_review'
      : event.data.kind === 'script_writing'
        ? 'script_writing'
        : state.jobKind
  const nextScriptId = state.scriptId ?? event.data.target_id
  const nextProjectId = state.projectId ?? event.data.project_id
  const nextErrorCode =
    event.data.error_code ?? (finalStatus === 'failed' ? state.errorCode : null)
  const nextErrorParams =
    event.data.error_params && Object.keys(event.data.error_params).length > 0
      ? { ...event.data.error_params }
      : finalStatus === 'failed'
        ? state.errorParams
        : {}

  let timeline = state.timeline
  if (finalStatus === 'succeeded') {
    timeline = prependTimeline(timeline, {
      seq: event.seq,
      kind: 'done',
      payload: {
        script_id: nextScriptId,
        status: finalStatus,
        ...(state.reviewSummary
          ? {
              total: state.reviewSummary.total,
              passed: state.reviewSummary.passed,
              failed: state.reviewSummary.failed,
              failed_page_nos: state.reviewSummary.failedPageNos,
            }
          : {}),
      },
    })
  } else if (finalStatus === 'suspended') {
    timeline = prependTimeline(timeline, {
      seq: event.seq,
      kind: 'suspended',
      payload: {
        script_id: nextScriptId,
        status: finalStatus,
        ...(nextErrorCode ? { code: nextErrorCode } : {}),
      },
    })
  } else if (finalStatus === 'failed' && timeline[0]?.kind !== 'error') {
    timeline = prependTimeline(timeline, {
      seq: event.seq,
      kind: 'error',
      payload: {
        script_id: nextScriptId,
        status: finalStatus,
        ...(nextErrorCode ? { code: nextErrorCode } : {}),
      },
    })
  }

  return {
    ...state,
    jobKind: nextKind,
    scriptId: nextScriptId,
    projectId: nextProjectId,
    status: finalStatus,
    percentage: finalStatus === 'succeeded' ? 100 : state.percentage,
    errorCode: nextErrorCode,
    errorParams: nextErrorParams,
    timeline,
    done: true,
    lastSeq: Math.max(state.lastSeq, event.seq),
  }
}

/** 按主键把增量分段事件合入基线分段列表并按 section_no 排序。 */
export const mergeScriptSections = (
  base: ScriptSection[],
  updates: Record<number, ScriptSection>,
  scriptId: number | null,
): ScriptSection[] => {
  const entries = Object.values(updates).filter(
    (section) => scriptId === null || section.script_id === scriptId,
  )
  if (entries.length === 0) return base
  const byId = new Map<number, ScriptSection>()
  for (const section of base) {
    byId.set(section.id, section)
  }
  for (const section of entries) {
    const existing = byId.get(section.id)
    byId.set(section.id, {
      ...existing,
      ...section,
      scenes: section.scenes && section.scenes.length > 0 ? section.scenes : (existing?.scenes ?? []),
      characters:
        section.characters && section.characters.length > 0
          ? section.characters
          : (existing?.characters ?? []),
      pages: section.pages && section.pages.length > 0 ? section.pages : (existing?.pages ?? []),
    })
  }
  return Array.from(byId.values()).sort((left, right) => left.section_no - right.section_no)
}

/** 按主键把增量页面事件合入基线页面列表并按 page_no 排序。 */
export const mergeScriptPages = (
  base: ScriptPage[],
  updates: Record<number, ScriptPage>,
  projectId: number | null,
  scriptId: number | null,
): ScriptPage[] => {
  const entries = Object.values(updates).filter(
    (page) =>
      (projectId === null || page.project_id === projectId) &&
      (scriptId === null || page.script_id === scriptId),
  )
  if (entries.length === 0) return base
  const byId = new Map<number, ScriptPage>()
  for (const page of base) {
    byId.set(page.id, page)
  }
  for (const page of entries) {
    byId.set(page.id, page)
  }
  return Array.from(byId.values()).sort((left, right) => left.page_no - right.page_no)
}
