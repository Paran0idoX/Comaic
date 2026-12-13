import type { RouteLocationRaw } from 'vue-router'

import type { ImageSpec } from '@/api/imageSpecs'
import type { SceneConditions, ScriptPage, ScriptPageReviewAnnotation } from '@/api/scripts'
import { formatPageFolio } from '@/components/workspace/pageFolio'
import type { StageStatusItem } from '@/components/workspace/stageStatus'

export type ScriptWorkspaceStep = 'plan' | 'write'
export type ScriptPageStatusFilter = 'all' | 'passed' | 'pending' | 'failed' | 'manual' | 'outdated'

export type ScriptEditorFormState = {
  scene_id: number | null
  section_character_ids: number[]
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
  | 'section_character_ids'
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

const VALID_STATUS_FILTERS = new Set<ScriptPageStatusFilter>([
  'all',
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

/** 解析 /scripts?tab= 参数，收敛为 plan（Step 1）或 write（Step 2）。 */
export const parseScriptStep = (raw: unknown): ScriptWorkspaceStep => {
  const value = firstQueryString(raw)
  if (value === 'write' || value === 'pages') return 'write'
  return 'plan'
}

/** 解析 /scripts?status= 页面筛选参数，非法值回退 all。 */
export const parseScriptStatusFilter = (raw: unknown): ScriptPageStatusFilter => {
  const value = firstQueryString(raw)
  return VALID_STATUS_FILTERS.has(value as ScriptPageStatusFilter)
    ? (value as ScriptPageStatusFilter)
    : 'all'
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
  summary: form.summary,
  characters: form.characters,
  clothing: form.clothing,
  scene: form.scene,
  composition: form.composition,
  character_action: form.character_action,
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
    current.summary !== baseline.summary ||
    current.characters !== baseline.characters ||
    current.clothing !== baseline.clothing ||
    current.scene !== baseline.scene ||
    current.composition !== baseline.composition ||
    current.character_action !== baseline.character_action ||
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
      actionLabel: t('scripts.plan.goConfirm'),
      onAction: input.onGoPlan,
    })
  } else {
    items.push({
      key: 'plan',
      label: t('scripts.steps.planTitle'),
      status: 'notStarted',
      detail: t('scripts.plan.status.empty'),
      actionLabel: t('scripts.plan.goPlan'),
      onAction: input.onGoPlan,
    })
  }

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
      actionLabel: t('scripts.write.goWrite'),
      onAction: input.onGoWrite,
    })
  } else if (input.outdatedPages > 0) {
    items.push({
      key: 'write',
      label: t('scripts.steps.writeTitle'),
      status: 'stale',
      detail: t('scripts.write.outdatedCount', { count: input.outdatedPages }),
      actionLabel: t('scripts.write.goWrite'),
      onAction: input.onGoWrite,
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
      actionLabel: t('scripts.write.goWrite'),
      onAction: input.onGoWrite,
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
