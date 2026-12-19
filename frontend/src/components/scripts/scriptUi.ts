import type { RouteLocationRaw } from 'vue-router'

import { type ActiveJobConflict, extractActiveJobConflict } from '@/api/errors'
import type { ImageSpec } from '@/api/imageSpecs'
import type { SceneConditions, ScriptPage, ScriptPageReviewAnnotation } from '@/api/scripts'
import { formatPageFolio } from '@/components/workspace/pageFolio'
import type { StageStatusItem } from '@/components/workspace/stageStatus'
import type { ScriptRunEventEntry } from '@/runs/scriptWriting'

export type ScriptWorkspaceStep = 'plan' | 'write'
export type ScriptPageStatusFilter =
  | 'all'
  | 'unwritten'
  | 'passed'
  | 'pending'
  | 'failed'
  | 'manual'
  | 'outdated'

export type ScriptTimelineItem = {
  id: number
  title: string
  content: string
  timestamp: string
  type: 'primary' | 'success' | 'warning' | 'danger' | 'info'
  rawJson?: string
  rawPayload?: Record<string, unknown>
}

export type ActiveJobConflictInfo = ActiveJobConflict

export type ScriptEditorFormState = {
  scene_id: number | null
  section_character_ids: number[]
  scene_conditions: SceneConditions
  visual_description: string
  composition: string
  temporary_state: string
  dialogue: string
}

export type ScriptEditorFieldKey =
  | 'scene_id'
  | 'section_character_ids'
  | 'scene_conditions'
  | 'scene_conditions.time_of_day'
  | 'scene_conditions.weather'
  | 'scene_conditions.lighting'
  | 'scene_conditions.atmosphere'
  | 'visual_description'
  | 'composition'
  | 'temporary_state'
  | 'dialogue'

const VALID_STATUS_FILTERS = new Set<ScriptPageStatusFilter>([
  'all',
  'unwritten',
  'passed',
  'pending',
  'failed',
  'manual',
  'outdated',
])
const DOWNSTREAM_PAGE_STATUSES = new Set(['spec_ready', 'image_ready', 'image_selected'])
const PAGE_POINTER_RE = /^\/pages\/\d+\/(.+)$/
const CONDITION_SUBFIELDS = new Set(['time_of_day', 'weather', 'lighting', 'atmosphere'])
const DIRECT_TEXT_FIELDS = new Set<ScriptEditorFieldKey>([
  'visual_description',
  'composition',
  'temporary_state',
  'dialogue',
])

const firstQueryString = (raw: unknown): string => {
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' ? value.trim() : ''
}

/** 解析 /scripts?tab= 参数，收敛为 plan（Step 1）或 write（Step 2）。 */
export const parseScriptStep = (raw: unknown): ScriptWorkspaceStep => {
  const value = firstQueryString(raw)
  if (value === 'write' || value === 'pages') return 'write'
  return 'plan'
}

/** 解析 /scripts?status= 页面筛选参数，兼容 unreviewed，非法值回退 all。 */
export const parseScriptStatusFilter = (raw: unknown): ScriptPageStatusFilter => {
  const value = firstQueryString(raw)
  if (value === 'unreviewed') return 'pending'
  return VALID_STATUS_FILTERS.has(value as ScriptPageStatusFilter)
    ? (value as ScriptPageStatusFilter)
    : 'all'
}

/** 判断单页是否已有页面正文（未传 visual_description 字段的精简对象默认视为已写）。 */
export const isScriptPageWritten = (
  page: { visual_description?: string | null },
): boolean => (page.visual_description === undefined ? true : Boolean(page.visual_description?.trim()))

/** 按审查/来源/规划过期状态判断单页是否命中当前筛选胶囊。 */
export const matchesScriptPageStatusFilter = (
  page: Pick<ScriptPage, 'script_review_status' | 'script_source' | 'plan_outdated'> & {
    visual_description?: string | null
  },
  statusFilter: ScriptPageStatusFilter,
): boolean => {
  const written = isScriptPageWritten(page)
  if (statusFilter === 'all') return true
  if (statusFilter === 'unwritten') return !written
  if (statusFilter === 'passed') return page.script_review_status === 'passed'
  if (statusFilter === 'failed') return page.script_review_status === 'failed'
  if (statusFilter === 'pending') {
    return (
      written &&
      (page.script_review_status === 'unreviewed' || page.script_review_status === 'reviewing')
    )
  }
  if (statusFilter === 'manual') return page.script_source === 'manual'
  if (statusFilter === 'outdated') return Boolean(page.plan_outdated)
  return true
}

/** 一次遍历计算各状态筛选胶囊的页数，使“待审查”仅计已写作页，与顶部审查待处理按钮口径完全一致。 */
export const countScriptPagesByFilter = (
  pages: readonly (Pick<ScriptPage, 'script_review_status' | 'script_source' | 'plan_outdated'> & {
    visual_description?: string | null
  })[],
): Record<ScriptPageStatusFilter, number> => {
  const counts: Record<ScriptPageStatusFilter, number> = {
    all: pages.length,
    unwritten: 0,
    passed: 0,
    pending: 0,
    failed: 0,
    manual: 0,
    outdated: 0,
  }
  for (const page of pages) {
    const written = isScriptPageWritten(page)
    if (!written) counts.unwritten += 1
    if (page.script_review_status === 'passed') counts.passed += 1
    if (
      written &&
      (page.script_review_status === 'unreviewed' || page.script_review_status === 'reviewing')
    ) {
      counts.pending += 1
    }
    if (page.script_review_status === 'failed') counts.failed += 1
    if (page.script_source === 'manual') counts.manual += 1
    if (page.plan_outdated) counts.outdated += 1
  }
  return counts
}

const asRecord = (value: unknown): Record<string, unknown> | null =>
  value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null

const asPositiveInt = (value: unknown): number | null =>
  typeof value === 'number' && Number.isSafeInteger(value) && value > 0 ? value : null

const asNumberList = (value: unknown): number[] =>
  Array.isArray(value)
    ? value.filter((item): item is number => typeof item === 'number' && Number.isInteger(item))
    : []

const safeTranslate = (
  t: (key: string, params?: Record<string, unknown>, plural?: number) => string,
  key: string,
  params?: Record<string, unknown>,
  plural?: number,
): string | null => {
  const result = plural !== undefined ? t(key, params, plural) : params ? t(key, params) : t(key)
  return result && result !== key ? result : null
}

/** 将后端 job.already_active / script.edit_running 409 错误中的占用任务元数据提取为结构化对象。 */
export const extractScriptActiveJobConflict = (error: unknown): ActiveJobConflictInfo | null =>
  extractActiveJobConflict(error)

/** 将脚本后台 Job 原始事件格式化为可读时间线条目，原始 JSON 支持按需延后序列化以减轻高频 SSE 主线程压力。 */
export const formatScriptTimelineEvent = (
  entry: ScriptRunEventEntry,
  idx: number,
  t: (key: string, params?: Record<string, unknown>, plural?: number) => string,
  options: { includeRawJson?: boolean } = {},
): ScriptTimelineItem => {
  const payload = asRecord(entry.payload) ?? {}
  const includeRawJson = options.includeRawJson !== false
  const rawFields: Pick<ScriptTimelineItem, 'rawJson' | 'rawPayload'> = includeRawJson
    ? { rawJson: JSON.stringify(payload, null, 2) }
    : { rawPayload: payload }
  const id = entry.seq || idx + 1
  const timestamp = `#${entry.seq}`

  if (entry.kind === 'review') {
    const pageNo = asPositiveInt(payload.page_no)
    const sectionNo = asPositiveInt(payload.section_no)
    const passed = Boolean(payload.passed)
    const sourceRaw = typeof payload.review_source === 'string' ? payload.review_source : ''
    const sourceLabel =
      sourceRaw === 'jev'
        ? t('scripts.events.reviewJev')
        : sourceRaw === 'llm'
          ? t('scripts.events.reviewLlm')
          : sourceRaw === 'structural'
            ? t('scripts.events.reviewStructural')
            : ''
    const summaryCode = typeof payload.summary_code === 'string' ? payload.summary_code : ''
    const translatedSummary = summaryCode
      ? safeTranslate(t, `backendErrors.${summaryCode}`)
      : null
    const detailText =
      translatedSummary ||
      (typeof payload.summary === 'string' && payload.summary.trim()
        ? payload.summary.trim()
        : typeof payload.reason === 'string' && payload.reason.trim()
          ? payload.reason.trim()
          : '')
    const parts: string[] = []
    if (sectionNo !== null) parts.push(t('scripts.sections.sectionNo', { sectionNo }))
    if (pageNo !== null) parts.push(formatPageFolio(pageNo))
    parts.push(passed ? t('scripts.events.reviewPassedTag') : t('scripts.events.reviewFailedTag'))
    if (sourceLabel) parts.push(sourceLabel)
    if (detailText) parts.push(detailText)
    return {
      id,
      title: t('scripts.events.review'),
      content: parts.join(' · '),
      timestamp,
      type: passed ? 'success' : 'danger',
      ...rawFields,
    }
  }

  if (entry.kind === 'page') {
    const pageObj = asRecord(payload.page)
    const pageNo = asPositiveInt(payload.page_no) ?? asPositiveInt(pageObj?.page_no)
    const action = typeof payload.action === 'string' ? payload.action : 'updated'
    const revisionNote =
      typeof payload.revision_note === 'string' ? payload.revision_note.trim() : ''
    let content = t('scripts.events.page')
    if (pageNo !== null) {
      if (action === 'created') {
        content = t('scripts.events.pageCreated', { pageNo })
      } else if (revisionNote) {
        content = t('scripts.events.pageUpdatedWithNote', { pageNo, revisionNote })
      } else {
        content = t('scripts.events.pageUpdated', { pageNo })
      }
    }
    return {
      id,
      title: t('scripts.events.page'),
      content,
      timestamp,
      type: 'primary',
      ...rawFields,
    }
  }

  if (entry.kind === 'section_pages') {
    const sec = asRecord(payload.section)
    const sectionNo = asPositiveInt(sec?.section_no) ?? asPositiveInt(payload.section_no)
    const pageStart = asPositiveInt(sec?.page_start)
    const pageEnd = asPositiveInt(sec?.page_end)
    const pagesList = Array.isArray(payload.pages) ? payload.pages : []
    const count = pagesList.length
    const content =
      sectionNo !== null && pageStart !== null && pageEnd !== null
        ? t('scripts.events.sectionPagesSaved', { sectionNo, pageStart, pageEnd, count }, count)
        : t('scripts.events.section_pages')
    return {
      id,
      title: t('scripts.events.section_pages'),
      content,
      timestamp,
      type: 'success',
      ...rawFields,
    }
  }

  if (entry.kind === 'section') {
    const sec = asRecord(payload.section) ?? payload
    const sectionNo = asPositiveInt(sec.section_no)
    const pageStart = asPositiveInt(sec.page_start)
    const pageEnd = asPositiveInt(sec.page_end)
    const title = typeof sec.title === 'string' ? sec.title.trim() : ''
    const description = typeof sec.description === 'string' ? sec.description.trim() : ''
    const writingStatus = typeof sec.writing_status === 'string' ? sec.writing_status : ''
    const statusLabel = writingStatus
      ? safeTranslate(t, `scripts.writingStatus.${writingStatus}`)
      : null
    let content = t('scripts.events.section')
    if (sectionNo !== null && pageStart !== null && pageEnd !== null) {
      const baseParts = [
        t('scripts.sections.sectionNo', { sectionNo }),
        `${formatPageFolio(pageStart)}–${formatPageFolio(pageEnd)}`,
      ]
      if (title) baseParts.push(title)
      if (statusLabel) baseParts.push(statusLabel)
      if (description) baseParts.push(description)
      content = baseParts.join(' · ')
    }
    return {
      id,
      title: t('scripts.events.section'),
      content,
      timestamp,
      type: writingStatus === 'failed' ? 'danger' : writingStatus === 'succeeded' ? 'success' : 'primary',
      ...rawFields,
    }
  }

  if (entry.kind === 'phase') {
    const code = typeof payload.code === 'string' ? payload.code : ''
    const sectionNo = asPositiveInt(payload.section_no)
    const pageNo = asPositiveInt(payload.page_no)
    const attempt = asPositiveInt(payload.attempt)
    const count =
      asPositiveInt(payload.section_count) ?? asPositiveInt(payload.count) ?? 0
    const workers = asPositiveInt(payload.worker_count) ?? 1
    const pageNos = asNumberList(payload.page_nos)
    const revisionPageNos = asNumberList(payload.revision_page_nos)

    let content = ''
    let type: ScriptTimelineItem['type'] = 'primary'
    switch (code) {
      case 'script.sections.concurrent_started':
        content = t('scripts.events.phaseConcurrentStarted', { count, workers })
        break
      case 'script.section.skipped':
        content = t('scripts.events.phaseSectionSkipped', { sectionNo: sectionNo ?? 1 })
        type = 'info'
        break
      case 'script.section.worker_started':
      case 'script.section.generating':
        content = t('scripts.events.phaseSectionGenerating', { sectionNo: sectionNo ?? 1 })
        break
      case 'script.section.saved':
        content = t('scripts.events.phaseSectionSaved', { sectionNo: sectionNo ?? 1 })
        type = 'success'
        break
      case 'script.section.review_started':
        content = t('scripts.events.phaseSectionReviewStarted', {
          sectionNo: sectionNo ?? 1,
          pages: formatFolioList(pageNos) || '-',
        })
        break
      case 'script.section.review_passed':
        content = t('scripts.events.phaseSectionReviewPassed', { sectionNo: sectionNo ?? 1 })
        type = 'success'
        break
      case 'script.section.worker_completed':
        content = t('scripts.events.phaseSectionCompleted', { sectionNo: sectionNo ?? 1 })
        type = 'success'
        break
      case 'script.section.review_revision_started':
        content = t('scripts.events.phaseSectionRevisionStarted', {
          sectionNo: sectionNo ?? 1,
          pages: formatFolioList(revisionPageNos) || '-',
        })
        type = 'warning'
        break
      case 'script.page.generating':
        content = t('scripts.events.phasePageGenerating', {
          sectionNo: sectionNo ?? 1,
          pageNo: pageNo ?? 1,
          attempt: attempt ?? 1,
        })
        break
      case 'script.page.validation_failed':
        content = t('scripts.events.phasePageValidationFailed', {
          sectionNo: sectionNo ?? 1,
          pageNo: pageNo ?? 1,
          attempt: attempt ?? 1,
        })
        type = 'warning'
        break
      case 'script.page.saved':
        content = t('scripts.events.phasePageSaved', {
          sectionNo: sectionNo ?? 1,
          pageNo: pageNo ?? 1,
        })
        type = 'success'
        break
      case 'script.review_existing.started':
        content = t('scripts.events.phaseReviewExistingStarted', {
          count,
          pages: formatFolioList(pageNos) || '-',
        })
        break
      default: {
        const parts: string[] = []
        if (sectionNo !== null) parts.push(t('scripts.sections.sectionNo', { sectionNo }))
        if (pageNo !== null) parts.push(formatPageFolio(pageNo))
        if (code) parts.push(code)
        content = parts.join(' · ') || t('scripts.events.phase')
      }
    }
    return {
      id,
      title: t('scripts.events.phase'),
      content,
      timestamp,
      type,
      ...rawFields,
    }
  }

  if (entry.kind === 'done') {
    const total = typeof payload.total === 'number' ? payload.total : null
    const passed = typeof payload.passed === 'number' ? payload.passed : null
    const failed = typeof payload.failed === 'number' ? payload.failed : null
    const content =
      total !== null && passed !== null && failed !== null
        ? failed > 0
          ? t('scripts.messages.reviewPartial', { passed, failed }, failed)
          : t('scripts.messages.reviewSuccess', { count: passed }, passed)
        : t('scripts.write.writeDone')
    return {
      id,
      title: t('scripts.events.done'),
      content,
      timestamp,
      type: 'success',
      ...rawFields,
    }
  }

  if (entry.kind === 'suspended') {
    const code = typeof payload.code === 'string' ? payload.code : ''
    const content =
      (code ? safeTranslate(t, `backendErrors.${code}`) : null) ||
      t('scripts.messages.batchSuspended')
    return {
      id,
      title: t('scripts.events.suspended'),
      content,
      timestamp,
      type: 'warning',
      ...rawFields,
    }
  }

  if (entry.kind === 'error') {
    const code = typeof payload.code === 'string' ? payload.code : ''
    const content =
      (code ? safeTranslate(t, `backendErrors.${code}`) : null) ||
      t('scripts.messages.generationFailed')
    return {
      id,
      title: t('scripts.events.error'),
      content,
      timestamp,
      type: 'danger',
      ...rawFields,
    }
  }

  const fallbackTitle = safeTranslate(t, `scripts.events.${entry.kind}`) ?? entry.kind
  return {
    id,
    title: fallbackTitle,
    content: fallbackTitle,
    timestamp,
    type: 'info',
    ...rawFields,
  }
}

export const parsePositiveQueryInt = (raw: unknown): number | null => {
  const value = firstQueryString(raw)
  if (!value || !/^\d+$/.test(value)) return null
  const parsed = Number(value)
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null
}

export const parseSearchQuery = (raw: unknown): string => firstQueryString(raw)

export const normalizeDialogueForEditor = (dialogue: string | null | undefined): string => {
  if (!dialogue) return ''
  return dialogue.trim() === '无' ? '' : dialogue
}

export const cloneScriptEditorForm = (form: ScriptEditorFormState): ScriptEditorFormState => ({
  scene_id: form.scene_id,
  section_character_ids: [...form.section_character_ids],
  scene_conditions: {
    time_of_day: form.scene_conditions.time_of_day,
    weather: form.scene_conditions.weather,
    lighting: form.scene_conditions.lighting,
    atmosphere: form.scene_conditions.atmosphere,
  },
  visual_description: form.visual_description,
  composition: form.composition,
  temporary_state: form.temporary_state,
  dialogue: form.dialogue,
})

export const isScriptFormDirty = (
  current: ScriptEditorFormState,
  baseline: ScriptEditorFormState,
): boolean => {
  if (current.scene_id !== baseline.scene_id) return true
  if (current.section_character_ids.length !== baseline.section_character_ids.length) return true
  const sortedCurrent = [...current.section_character_ids].sort((a, b) => a - b)
  const sortedBaseline = [...baseline.section_character_ids].sort((a, b) => a - b)
  for (let idx = 0; idx < sortedCurrent.length; idx += 1) {
    if (sortedCurrent[idx] !== sortedBaseline[idx]) return true
  }
  if (
    current.scene_conditions.time_of_day !== baseline.scene_conditions.time_of_day ||
    current.scene_conditions.weather !== baseline.scene_conditions.weather ||
    current.scene_conditions.lighting !== baseline.scene_conditions.lighting ||
    current.scene_conditions.atmosphere !== baseline.scene_conditions.atmosphere
  ) {
    return true
  }
  return (
    current.visual_description !== baseline.visual_description ||
    current.composition !== baseline.composition ||
    current.temporary_state !== baseline.temporary_state ||
    current.dialogue !== baseline.dialogue
  )
}

export const mapAnnotationTargetField = (
  annotation: Pick<ScriptPageReviewAnnotation, 'target_field' | 'source_path'>,
): ScriptEditorFieldKey | null => {
  const normalizeDomainField = (field: string | null | undefined): ScriptEditorFieldKey | null => {
    const cleaned = (field ?? '').trim()
    if (!cleaned) return null
    if (cleaned === 'scene_key' || cleaned === 'scene_id') return 'scene_id'
    if (cleaned === 'character_keys' || cleaned === 'character_ids' || cleaned === 'section_character_ids') {
      return 'section_character_ids'
    }
    if (cleaned === 'scene_conditions') return 'scene_conditions'
    if (cleaned.startsWith('scene_conditions.')) {
      const sub = cleaned.slice('scene_conditions.'.length)
      if (CONDITION_SUBFIELDS.has(sub)) {
        return `scene_conditions.${sub}` as ScriptEditorFieldKey
      }
      return 'scene_conditions'
    }
    if (DIRECT_TEXT_FIELDS.has(cleaned as ScriptEditorFieldKey)) {
      return cleaned as ScriptEditorFieldKey
    }
    return null
  }

  const fromTarget = normalizeDomainField(annotation.target_field)
  if (fromTarget) return fromTarget

  const pointer = (annotation.source_path ?? '').trim()
  const match = PAGE_POINTER_RE.exec(pointer)
  if (!match || !match[1]) return null
  const segments = match[1]
    .split('/')
    .map((segment) => segment.replace(/~1/g, '/').replace(/~0/g, '~'))
  const head = segments[0]
  if (!head) return null
  if (head === 'scene_key') return 'scene_id'
  if (head === 'character_keys') return 'section_character_ids'
  if (head === 'scene_conditions') {
    const sub = segments[1]
    if (sub && CONDITION_SUBFIELDS.has(sub)) {
      return `scene_conditions.${sub}` as ScriptEditorFieldKey
    }
    return 'scene_conditions'
  }
  return normalizeDomainField(head)
}

export const groupAnnotationsByField = (
  annotations: readonly ScriptPageReviewAnnotation[] | null | undefined,
): {
  byField: Partial<Record<ScriptEditorFieldKey, ScriptPageReviewAnnotation[]>>
  unmapped: ScriptPageReviewAnnotation[]
} => {
  const byField: Partial<Record<ScriptEditorFieldKey, ScriptPageReviewAnnotation[]>> = {}
  const unmapped: ScriptPageReviewAnnotation[] = []
  for (const annotation of annotations ?? []) {
    const field = mapAnnotationTargetField(annotation)
    if (!field) {
      unmapped.push(annotation)
      continue
    }
    const bucket = byField[field] ?? []
    bucket.push(annotation)
    byField[field] = bucket
  }
  return { byField, unmapped }
}

export const isPageDownstreamAffected = (
  page: Pick<ScriptPage, 'id' | 'page_no' | 'status'> | null | undefined,
  specs: readonly Pick<ImageSpec, 'page_id' | 'page_no'>[] = [],
): boolean => {
  if (!page) return false
  if (DOWNSTREAM_PAGE_STATUSES.has(page.status)) return true
  return specs.some((spec) => spec.page_id === page.id || spec.page_no === page.page_no)
}

export const formatFolioList = (pageNos: readonly number[]): string =>
  [...new Set(pageNos)]
    .filter((n) => Number.isInteger(n) && n > 0)
    .sort((a, b) => a - b)
    .map((n) => formatPageFolio(n))
    .join(', ')

export type BuildScriptStageItemsInput = {
  projectId: number | null
  activeStep?: ScriptWorkspaceStep
  hasConfirmedOutline: boolean
  outlineVersionNo: number | null
  hasScript: boolean
  planStatus: string | null
  totalPages: number
  passedPages: number
  failedPages: number
  outdatedPages: number
  staleDownstreamPageNos: number[]
  recompileTo: RouteLocationRaw | null
  onCreateScript: () => void
  onGoPlan: () => void
  onGoWrite: () => void
  t: (key: string, params?: Record<string, unknown>, plural?: number) => string
}

/** 构造两步式 /scripts 顶部 StageStatusStrip 状态项。 */
export const buildScriptStageItems = (input: BuildScriptStageItemsInput): StageStatusItem[] => {
  const { t } = input
  const outlineTo: RouteLocationRaw = {
    path: '/outline',
    query: input.projectId !== null ? { project_id: String(input.projectId) } : undefined,
  }

  const items: StageStatusItem[] = [
    input.hasConfirmedOutline
      ? {
          key: 'outline',
          label: t('scripts.readiness.outline'),
          status: 'ready',
          detail: t('scripts.readiness.outlineReady', { versionNo: input.outlineVersionNo ?? 1 }),
        }
      : {
          key: 'outline',
          label: t('scripts.readiness.outline'),
          status: 'blocked',
          detail: t('scripts.readiness.outlineMissing'),
          actionLabel: t('scripts.needsOutline.action'),
          to: outlineTo,
        },
  ]

  if (!input.hasScript) {
    items.push({
      key: 'plan',
      label: t('scripts.steps.planTitle'),
      status: 'notStarted',
      detail: t('scripts.plan.noScriptYet'),
      actionLabel: input.hasConfirmedOutline ? t('scripts.actions.createScript') : undefined,
      onAction: input.hasConfirmedOutline ? input.onCreateScript : undefined,
    })
  } else if (input.planStatus === 'confirmed') {
    items.push({
      key: 'plan',
      label: t('scripts.steps.planTitle'),
      status: 'ready',
      detail: t('scripts.plan.status.confirmed'),
    })
  } else if (input.planStatus === 'draft') {
    items.push({
      key: 'plan',
      label: t('scripts.steps.planTitle'),
      status: 'pending',
      detail: t('scripts.plan.status.draft'),
      actionLabel: input.activeStep === 'plan' ? undefined : t('scripts.plan.goConfirm'),
      onAction: input.activeStep === 'plan' ? undefined : input.onGoPlan,
    })
  } else {
    items.push({
      key: 'plan',
      label: t('scripts.steps.planTitle'),
      status: 'notStarted',
      detail: t('scripts.plan.status.empty'),
      actionLabel: input.activeStep === 'plan' ? undefined : t('scripts.plan.goPlan'),
      onAction: input.activeStep === 'plan' ? undefined : input.onGoPlan,
    })
  }

  const showWriteNav = input.activeStep !== 'write'

  if (!input.hasScript || input.planStatus !== 'confirmed') {
    items.push({
      key: 'write',
      label: t('scripts.steps.writeTitle'),
      status: 'notStarted',
      detail: t('scripts.write.lockedHint'),
    })
  } else if (input.failedPages > 0) {
    items.push({
      key: 'write',
      label: t('scripts.steps.writeTitle'),
      status: 'blocked',
      detail: t('scripts.readiness.scriptsFailed', { count: input.failedPages }, input.failedPages),
      actionLabel: showWriteNav ? t('scripts.write.goWrite') : undefined,
      onAction: showWriteNav ? input.onGoWrite : undefined,
    })
  } else if (input.outdatedPages > 0) {
    items.push({
      key: 'write',
      label: t('scripts.steps.writeTitle'),
      status: 'stale',
      detail: t('scripts.write.outdatedCount', { count: input.outdatedPages }),
      actionLabel: showWriteNav ? t('scripts.write.goWrite') : undefined,
      onAction: showWriteNav ? input.onGoWrite : undefined,
    })
  } else if (input.totalPages > 0 && input.passedPages >= input.totalPages) {
    items.push({
      key: 'write',
      label: t('scripts.steps.writeTitle'),
      status: 'ready',
      detail: t('scripts.readiness.scriptsReady', { count: input.passedPages }, input.passedPages),
    })
  } else {
    items.push({
      key: 'write',
      label: t('scripts.steps.writeTitle'),
      status: 'pending',
      detail: t(
        'scripts.readiness.scriptsIncomplete',
        { completed: input.passedPages, total: input.totalPages },
        input.totalPages,
      ),
      actionLabel: showWriteNav ? t('scripts.write.goWrite') : undefined,
      onAction: showWriteNav ? input.onGoWrite : undefined,
    })
  }

  if (input.staleDownstreamPageNos.length > 0 && input.recompileTo) {
    items.push({
      key: 'downstream',
      label: t('scripts.readiness.downstream'),
      status: 'stale',
      detail: t('scripts.readiness.downstreamStale', {
        pages: formatFolioList(input.staleDownstreamPageNos),
      }),
      actionLabel: t('scripts.actions.goRecompile'),
      to: input.recompileTo,
    })
  }

  return items
}
