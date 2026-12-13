import type { JobStatus, JobStreamEvent } from '@/api/jobs'
import type { ScriptPage, ScriptSection, ScriptTask } from '@/api/scripts'

export type ScriptJobKind = 'script_generation' | 'script_review'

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

export type ScriptRunState = {
  jobKind: ScriptJobKind | null
  taskId: number | null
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
      typeof rec.task_id === 'number' &&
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

export const mapJobStatusToScriptTaskStatus = (status: JobStatus): ScriptTask['status'] =>
  status === 'queued' ? 'pending' : status

const mapTaskStatusToJobStatus = (status: string | undefined): JobStatus | 'idle' => {
  if (status === 'pending' || status === 'queued') return 'queued'
  if (status === 'running' || status === 'succeeded' || status === 'failed' || status === 'suspended') {
    return status
  }
  return 'idle'
}

export const createScriptRunState = (
  task?: Pick<
    ScriptTask,
    'id' | 'project_id' | 'status' | 'mode' | 'total_pages' | 'error_code'
  > | null,
  jobKind: ScriptJobKind | null = null,
): ScriptRunState => {
  const expectedTotal =
    task?.mode === 'single' ? 1 : toNonNegativeInt(task?.total_pages, 0)
  const status =
    jobKind === 'script_review' ? 'idle' : mapTaskStatusToJobStatus(task?.status)
  return {
    jobKind,
    taskId: task?.id ?? null,
    projectId: task?.project_id ?? null,
    status,
    total: jobKind === 'script_review' ? 0 : expectedTotal,
    completed: 0,
    failed: 0,
    percentage: status === 'succeeded' ? 100 : 0,
    sectionsById: {},
    pagesById: {},
    timeline: [],
    structureRevision: 0,
    reviewSummary: null,
    errorCode: jobKind === 'script_review' ? null : (task?.error_code ?? null),
    errorParams: {},
    // 仅在归约到本轮事件流的 done 帧后置为 true，避免历史终态基线短路新订阅。
    done: false,
    lastSeq: 0,
  }
}

/** 分页脚本生成与复审 Job 事件纯函数归约器：幂等消费重放与实时事件，不修改入参对象。 */
export const reduceScriptRunEvent = (
  state: ScriptRunState,
  event: JobStreamEvent,
): ScriptRunState => {
  if (event.type !== 'done' && event.seq > 0 && event.seq <= state.lastSeq) {
    return state
  }

  if (event.type === 'status') {
    const result = toRecord(event.data.result)
    const resultProgress = toRecord(result?.progress)
    const nextStatus = event.data.status
    const taskId = toPositiveInt(result?.task_id, state.taskId)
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
    const nextErrorCode = clearsOldError
      ? null
      : event.data.error_code !== undefined
        ? event.data.error_code
        : nextStatus === 'suspended'
          ? null
          : state.errorCode
    const nextErrorParams = clearsOldError
      ? {}
      : event.data.error_params !== undefined
        ? { ...event.data.error_params }
        : nextStatus === 'suspended'
          ? {}
          : state.errorParams

    return {
      ...state,
      taskId,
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
      errorCode: nextErrorCode,
      errorParams: nextErrorParams,
      lastSeq: Math.max(state.lastSeq, event.seq),
    }
  }

  if (event.type === 'progress') {
    const data = event.data
    const kind = typeof data.kind === 'string' && data.kind ? data.kind : 'phase'
    const taskId = toPositiveInt(data.task_id, state.taskId)
    const projectId = toPositiveInt(data.project_id, state.projectId)
    const total = toNonNegativeInt(data.total, state.total)
    const completed = toNonNegativeInt(data.completed, state.completed)
    const failed = toNonNegativeInt(data.failed, state.failed)
    const inferredKind: ScriptJobKind | null =
      state.jobKind ??
      (kind === 'phase' && data.code === 'script.review_existing.started'
        ? 'script_review'
        : kind === 'section_plan' || kind === 'section' || kind === 'section_pages'
          ? 'script_generation'
          : null)

    let sectionsById = state.sectionsById
    let pagesById = state.pagesById
    let structureRevision = state.structureRevision

    if (kind === 'section_plan') {
      if (Array.isArray(data.sections)) {
        const nextSections = { ...sectionsById }
        for (const item of data.sections) {
          if (isScriptSection(item)) {
            nextSections[item.id] = item
          }
        }
        sectionsById = nextSections
      }
      structureRevision += 1
    } else if (kind === 'section') {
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
    } else if (kind === 'phase' && data.code === 'script.visual_settings.drafts_ready') {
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
      taskId,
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
  const nextKind: ScriptJobKind | null =
    event.data.kind === 'script_review'
      ? 'script_review'
      : event.data.kind === 'script_generation'
        ? 'script_generation'
        : state.jobKind
  const nextTaskId = state.taskId ?? event.data.target_id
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
        task_id: nextTaskId,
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
        task_id: nextTaskId,
        status: finalStatus,
        ...(nextErrorCode ? { code: nextErrorCode } : {}),
      },
    })
  } else if (finalStatus === 'failed' && timeline[0]?.kind !== 'error') {
    timeline = prependTimeline(timeline, {
      seq: event.seq,
      kind: 'error',
      payload: {
        task_id: nextTaskId,
        status: finalStatus,
        ...(nextErrorCode ? { code: nextErrorCode } : {}),
      },
    })
  }

  return {
    ...state,
    jobKind: nextKind,
    taskId: nextTaskId,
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

/** 将脚本生成 Job 的实时状态合入当前展示的 ScriptTask；复审任务不改变任务主状态。 */
export const applyScriptRunToTask = (task: ScriptTask, state: ScriptRunState): ScriptTask => {
  if (state.taskId !== null && state.taskId !== task.id) return task
  if (state.jobKind === 'script_review' || state.status === 'idle') return task
  const nextStatus = mapJobStatusToScriptTaskStatus(state.status)
  return {
    ...task,
    status: nextStatus,
    error_code:
      nextStatus === 'pending' || nextStatus === 'running' || nextStatus === 'succeeded'
        ? null
        : state.done
          ? state.errorCode
          : state.errorCode ?? task.error_code ?? null,
  }
}

/** 按主键把增量分段事件合入基线分段列表并按 section_no 排序。 */
export const mergeScriptSections = (
  base: ScriptSection[],
  updates: Record<number, ScriptSection>,
  taskId: number | null,
): ScriptSection[] => {
  const entries = Object.values(updates).filter(
    (section) => taskId === null || section.task_id === taskId,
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
  taskId: number | null,
): ScriptPage[] => {
  const entries = Object.values(updates).filter(
    (page) =>
      (projectId === null || page.project_id === projectId) &&
      (taskId === null || page.task_id === taskId),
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
