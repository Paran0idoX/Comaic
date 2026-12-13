import type { RouteLocationRaw } from 'vue-router'

import type { ImageSpec } from '@/api/imageSpecs'
import type { SceneConditions, ScriptPage, ScriptPageReviewAnnotation } from '@/api/scripts'
import { formatPageFolio } from '@/components/workspace/pageFolio'
import type { StageStatusItem } from '@/components/workspace/stageStatus'

export type ScriptWorkspaceTab = 'pages' | 'sections' | 'cast-scenes'
export type ScriptPageStatusFilter = 'all' | 'passed' | 'pending' | 'failed' | 'manual'

export type ScriptEditorFormState = {
  scene_id: number | null
  character_ids: number[]
  scene_conditions: SceneConditions
  summary: string
  characters: string
  clothing: string
  scene: string
  composition: string
  character_action: string
  dialogue: string
}

export type ScriptEditorFieldKey =
  | 'scene_id'
  | 'character_ids'
  | 'scene_conditions'
  | 'scene_conditions.time_of_day'
  | 'scene_conditions.weather'
  | 'scene_conditions.lighting'
  | 'scene_conditions.atmosphere'
  | 'summary'
  | 'characters'
  | 'clothing'
  | 'scene'
  | 'composition'
  | 'character_action'
  | 'dialogue'

const VALID_TABS = new Set<ScriptWorkspaceTab>(['pages', 'sections', 'cast-scenes'])
const VALID_STATUS_FILTERS = new Set<ScriptPageStatusFilter>([
  'all',
  'passed',
  'pending',
  'failed',
  'manual',
])
const DOWNSTREAM_PAGE_STATUSES = new Set(['spec_ready', 'image_ready', 'image_selected'])
const PAGE_POINTER_RE = /^\/pages\/\d+\/(.+)$/
const CONDITION_SUBFIELDS = new Set(['time_of_day', 'weather', 'lighting', 'atmosphere'])
const DIRECT_TEXT_FIELDS = new Set<ScriptEditorFieldKey>([
  'summary',
  'characters',
  'clothing',
  'scene',
  'composition',
  'character_action',
  'dialogue',
])

const firstQueryString = (raw: unknown): string => {
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' ? value.trim() : ''
}

/** 解析 /scripts?tab= 参数，兼容历史 visual 别名并默认回退到 pages。 */
export const parseScriptTab = (raw: unknown): ScriptWorkspaceTab => {
  const value = firstQueryString(raw)
  if (value === 'visual') return 'cast-scenes'
  return VALID_TABS.has(value as ScriptWorkspaceTab) ? (value as ScriptWorkspaceTab) : 'pages'
}

/** 解析 /scripts?status= 页面筛选参数，非法值回退 all。 */
export const parseScriptStatusFilter = (raw: unknown): ScriptPageStatusFilter => {
  const value = firstQueryString(raw)
  return VALID_STATUS_FILTERS.has(value as ScriptPageStatusFilter)
    ? (value as ScriptPageStatusFilter)
    : 'all'
}

/** 解析正整数查询参数（如 section=1），非法值返回 null。 */
export const parsePositiveQueryInt = (raw: unknown): number | null => {
  const value = firstQueryString(raw)
  if (!value || !/^\d+$/.test(value)) return null
  const parsed = Number(value)
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null
}

/** 解析搜索关键字查询参数。 */
export const parseSearchQuery = (raw: unknown): string => firstQueryString(raw)

/** 去除历史硬编码“无”占位值，让编辑抽屉使用空字符串 + placeholder 表达无对白。 */
export const normalizeDialogueForEditor = (dialogue: string | null | undefined): string => {
  if (!dialogue) return ''
  return dialogue.trim() === '无' ? '' : dialogue
}

/** 把页面或空表单规范化为可比对的快照，供未保存拦截使用。 */
export const cloneScriptEditorForm = (form: ScriptEditorFormState): ScriptEditorFormState => ({
  scene_id: form.scene_id,
  character_ids: [...form.character_ids],
  scene_conditions: {
    time_of_day: form.scene_conditions.time_of_day,
    weather: form.scene_conditions.weather,
    lighting: form.scene_conditions.lighting,
    atmosphere: form.scene_conditions.atmosphere,
  },
  summary: form.summary,
  characters: form.characters,
  clothing: form.clothing,
  scene: form.scene,
  composition: form.composition,
  character_action: form.character_action,
  dialogue: form.dialogue,
})

/** 逐字段判断编辑抽屉是否偏离初始基线，避免每次击键序列化整对象。 */
export const isScriptFormDirty = (
  current: ScriptEditorFormState,
  baseline: ScriptEditorFormState,
  currentPageNo?: number,
  baselinePageNo?: number,
): boolean => {
  if (currentPageNo !== undefined && baselinePageNo !== undefined && currentPageNo !== baselinePageNo) {
    return true
  }
  if (current.scene_id !== baseline.scene_id) return true
  if (current.character_ids.length !== baseline.character_ids.length) return true
  const sortedCurrent = [...current.character_ids].sort((a, b) => a - b)
  const sortedBaseline = [...baseline.character_ids].sort((a, b) => a - b)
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
    current.summary !== baseline.summary ||
    current.characters !== baseline.characters ||
    current.clothing !== baseline.clothing ||
    current.scene !== baseline.scene ||
    current.composition !== baseline.composition ||
    current.character_action !== baseline.character_action ||
    current.dialogue !== baseline.dialogue
  )
}

/** 将后端逐规则 blocked 批注中的 target_field 或 JSON Pointer 映射到编辑器字段键。 */
export const mapAnnotationTargetField = (
  annotation: Pick<ScriptPageReviewAnnotation, 'target_field' | 'source_path'>,
): ScriptEditorFieldKey | null => {
  const normalizeDomainField = (field: string | null | undefined): ScriptEditorFieldKey | null => {
    const cleaned = (field ?? '').trim()
    if (!cleaned) return null
    if (cleaned === 'scene_key' || cleaned === 'scene_id') return 'scene_id'
    if (cleaned === 'character_keys' || cleaned === 'character_ids') return 'character_ids'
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
  if (head === 'character_keys') return 'character_ids'
  if (head === 'scene_conditions') {
    const sub = segments[1]
    if (sub && CONDITION_SUBFIELDS.has(sub)) {
      return `scene_conditions.${sub}` as ScriptEditorFieldKey
    }
    return 'scene_conditions'
  }
  return normalizeDomainField(head)
}

/** 将单页 blocked 批注按编辑器字段分组，无法映射到具体字段的批注统一放入 unmapped。 */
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

/** 判断某页是否已有下游生图规格，手工改动后需要提示用户前往 /image-specs 重编。 */
export const isPageDownstreamAffected = (
  page: Pick<ScriptPage, 'id' | 'page_no' | 'status'> | null | undefined,
  specs: readonly Pick<ImageSpec, 'page_id' | 'page_no'>[] = [],
): boolean => {
  if (!page) return false
  if (DOWNSTREAM_PAGE_STATUSES.has(page.status)) return true
  return specs.some((spec) => spec.page_id === page.id || spec.page_no === page.page_no)
}

/** 格式化过期页码清单（如 P01、P02）。 */
export const formatFolioList = (pageNos: readonly number[]): string =>
  [...new Set(pageNos)]
    .filter((n) => Number.isInteger(n) && n > 0)
    .sort((a, b) => a - b)
    .map((n) => formatPageFolio(n))
    .join(', ')

export type BuildScriptStageItemsInput = {
  projectId: number | null
  hasOutlineVersion: boolean
  outlineVersionNo: number | null
  isOutlineConfirmed: boolean
  llmConfigMissing: boolean
  settingsApiTo: RouteLocationRaw
  hasTask: boolean
  taskStatus: string | null
  totalPages: number
  completedPages: number
  failedPages: number
  manualPendingPages: number
  pendingReviewPages: number
  canContinue: boolean
  canReview: boolean
  canGenerate: boolean
  isActiveJob: boolean
  staleDownstreamPageNos: number[]
  recompileTo: RouteLocationRaw | null
  onOpenConfig: () => void
  onFilterFailed: () => void
  onReviewManual: () => void
  onReviewPending: () => void
  onContinue: () => void
  t: (key: string, params?: Record<string, unknown>, plural?: number) => string
}

/** 构造 /scripts 顶部 StageStatusStrip 状态项：全部就绪自动收折，存在阻塞/待审/过期自动展开。 */
export const buildScriptStageItems = (input: BuildScriptStageItemsInput): StageStatusItem[] => {
  const { t } = input
  const outlineTo: RouteLocationRaw = {
    path: '/outline',
    query: input.projectId !== null ? { project_id: String(input.projectId) } : undefined,
  }

  const items: StageStatusItem[] = []

  // 1. 大纲确认状态
  if (!input.hasOutlineVersion) {
    items.push({
      key: 'outline',
      label: t('scripts.readiness.outline'),
      status: 'blocked',
      detail: t('scripts.readiness.outlineMissing'),
      actionLabel: t('scripts.needsOutline.action'),
      to: outlineTo,
    })
  } else if (!input.isOutlineConfirmed) {
    items.push({
      key: 'outline',
      label: t('scripts.readiness.outline'),
      status: 'pending',
      detail: t('scripts.readiness.outlinePending', { versionNo: input.outlineVersionNo ?? 1 }),
      actionLabel: t('scripts.needsOutline.action'),
      to: outlineTo,
    })
  } else {
    items.push({
      key: 'outline',
      label: t('scripts.readiness.outline'),
      status: 'ready',
      detail: t('scripts.readiness.outlineReady', { versionNo: input.outlineVersionNo ?? 1 }),
    })
  }

  // 2. LLM 配置状态（仅当缺失或需提示时标红，正常时记为 ready 随整条自动收折）
  items.push(
    input.llmConfigMissing
      ? {
          key: 'llm',
          label: t('scripts.readiness.llm'),
          status: 'blocked',
          detail: t('scripts.readiness.llmMissing'),
          actionLabel: t('emptyGuidance.missingLlm.action'),
          to: input.settingsApiTo,
        }
      : {
          key: 'llm',
          label: t('scripts.readiness.llm'),
          status: 'ready',
          detail: t('scripts.readiness.llmReady'),
        },
  )

  // 3. 分页脚本与审查状态
  if (!input.hasTask) {
    items.push({
      key: 'scripts',
      label: t('scripts.readiness.scriptsStage'),
      status: 'notStarted',
      detail: t('scripts.readiness.scriptsNotStarted'),
      actionLabel: input.canGenerate ? t('scripts.actions.generateBatch') : undefined,
      actionDisabled: !input.canGenerate,
      onAction: input.canGenerate ? input.onOpenConfig : undefined,
    })
  } else if (input.failedPages > 0) {
    items.push({
      key: 'scripts',
      label: t('scripts.readiness.scriptsStage'),
      status: 'blocked',
      detail: t('scripts.readiness.scriptsFailed', { count: input.failedPages }, input.failedPages),
      actionLabel: t('scripts.actions.filterFailed'),
      onAction: input.onFilterFailed,
    })
  } else if (input.manualPendingPages > 0) {
    items.push({
      key: 'scripts',
      label: t('scripts.readiness.scriptsStage'),
      status: 'pending',
      detail: t(
        'scripts.readiness.scriptsManualPending',
        { count: input.manualPendingPages },
        input.manualPendingPages,
      ),
      actionLabel: input.canReview ? t('scripts.actions.reviewEditedShort') : undefined,
      actionDisabled: !input.canReview,
      onAction: input.canReview ? input.onReviewManual : undefined,
    })
  } else if (input.pendingReviewPages > 0) {
    items.push({
      key: 'scripts',
      label: t('scripts.readiness.scriptsStage'),
      status: 'pending',
      detail: t(
        'scripts.readiness.scriptsPending',
        { count: input.pendingReviewPages },
        input.pendingReviewPages,
      ),
      actionLabel: input.canReview
        ? t('scripts.actions.reviewPending', { count: input.pendingReviewPages })
        : undefined,
      actionDisabled: !input.canReview,
      onAction: input.canReview ? input.onReviewPending : undefined,
    })
  } else if (!input.isActiveJob && (input.taskStatus === 'suspended' || input.taskStatus === 'failed')) {
    items.push({
      key: 'scripts',
      label: t('scripts.readiness.scriptsStage'),
      status: input.taskStatus === 'failed' ? 'blocked' : 'pending',
      detail: t(
        'scripts.readiness.scriptsIncomplete',
        { completed: input.completedPages, total: input.totalPages },
        input.totalPages,
      ),
      actionLabel: input.canContinue ? t('scripts.actions.continueBatch') : undefined,
      actionDisabled: !input.canContinue,
      onAction: input.canContinue ? input.onContinue : undefined,
    })
  } else if (input.totalPages > 0 && input.completedPages < input.totalPages) {
    items.push({
      key: 'scripts',
      label: t('scripts.readiness.scriptsStage'),
      status: 'pending',
      detail: t(
        'scripts.readiness.scriptsIncomplete',
        { completed: input.completedPages, total: input.totalPages },
        input.totalPages,
      ),
    })
  } else {
    items.push({
      key: 'scripts',
      label: t('scripts.readiness.scriptsStage'),
      status: 'ready',
      detail: t(
        'scripts.readiness.scriptsReady',
        { count: input.completedPages },
        input.completedPages,
      ),
    })
  }

  // 4. 下游生图准备过期提示（仅存在过期页时加入，避免无谓干扰）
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
