import { toRaw } from 'vue'
import type { ReferenceRole, VisualFact, VisualProfile } from '@/api/references'

const CHARACTER_VIEWS: readonly ReferenceRole[] = [
  'identity_face',
  'identity_full_body',
  'identity_side',
  'identity_back',
]
const SCENE_VIEWS: readonly ReferenceRole[] = ['scene_master']
const PROP_VIEWS: readonly ReferenceRole[] = ['prop_reference']

/** 按摘要归属类型预计算适用视角，避免模板渲染期在 v-for 内重复过滤。 */
export const VIEWS_BY_PROFILE_KIND: Record<VisualProfile['kind'], readonly ReferenceRole[]> = {
  character: CHARACTER_VIEWS,
  outfit: CHARACTER_VIEWS,
  scene_subject: SCENE_VIEWS,
  scene_version: SCENE_VIEWS,
  prop_subject: PROP_VIEWS,
}

export const viewsForProfileKind = (kind: VisualProfile['kind']): readonly ReferenceRole[] =>
  VIEWS_BY_PROFILE_KIND[kind] ?? SCENE_VIEWS

export const cloneVisualFact = (fact: VisualFact): VisualFact => ({
  ...fact,
  views: [...fact.views],
  options: fact.options.map((option) => ({
    natural: option.natural,
    tags: [...option.tags],
  })),
})

export const cloneVisualProfile = (profile: VisualProfile): VisualProfile => ({
  ...profile,
  data: {
    human: profile.data.human,
    facts: profile.data.facts.map(cloneVisualFact),
  },
})

export const cloneVisualProfiles = (profiles: readonly VisualProfile[]): VisualProfile[] =>
  profiles.map(cloneVisualProfile)

const stringArraysEqual = (left: readonly string[], right: readonly string[]): boolean => {
  if (left.length !== right.length) return false
  for (let i = 0; i < left.length; i += 1) {
    if (left[i] !== right[i]) return false
  }
  return true
}

/** 结构化逐字段比较单条视觉事实，替代逐击键 JSON.stringify。 */
export const isVisualFactEqual = (left: VisualFact, right: VisualFact): boolean => {
  if (
    left.kind !== right.kind ||
    left.attribute !== right.attribute ||
    Boolean(left.must_keep) !== Boolean(right.must_keep) ||
    Boolean(left.default_is_explicit) !== Boolean(right.default_is_explicit) ||
    left.polarity !== right.polarity ||
    left.source_field !== right.source_field ||
    left.source_excerpt !== right.source_excerpt ||
    left.selected !== right.selected ||
    left.default_index !== right.default_index ||
    left.selection_reason !== right.selection_reason
  ) {
    return false
  }
  if (!stringArraysEqual(left.views, right.views)) return false
  if (left.options.length !== right.options.length) return false
  for (let i = 0; i < left.options.length; i += 1) {
    const leftOpt = left.options[i]!
    const rightOpt = right.options[i]!
    if (leftOpt.natural !== rightOpt.natural) return false
    if (!stringArraysEqual(leftOpt.tags, rightOpt.tags)) return false
  }
  return true
}

export const isVisualProfileEqual = (left: VisualProfile, right: VisualProfile): boolean => {
  if (
    left.id !== right.id ||
    left.revision !== right.revision ||
    left.source_hash !== right.source_hash ||
    left.project_id !== right.project_id ||
    left.kind !== right.kind ||
    left.owner_id !== right.owner_id ||
    left.format_version !== right.format_version ||
    left.data.human !== right.data.human
  ) {
    return false
  }
  const leftFacts = left.data.facts
  const rightFacts = right.data.facts
  if (leftFacts.length !== rightFacts.length) return false
  for (let i = 0; i < leftFacts.length; i += 1) {
    if (!isVisualFactEqual(leftFacts[i]!, rightFacts[i]!)) return false
  }
  return true
}

export const areVisualProfilesEqual = (
  left: readonly VisualProfile[],
  right: readonly VisualProfile[],
): boolean => {
  if (left.length !== right.length) return false
  for (let i = 0; i < left.length; i += 1) {
    if (!isVisualProfileEqual(left[i]!, right[i]!)) return false
  }
  return true
}

export type FactKeyRegistry = {
  assignProfiles: (profiles: readonly VisualProfile[]) => void
  keyOf: (fact: VisualFact) => string
}

/** 为每条 VisualFact 分配生命周期内唯一的稳定渲染键（对 Vue 响应式 Proxy 自动解包），不污染提交后端的 JSON 数据。 */
export const createFactKeyRegistry = (): FactKeyRegistry => {
  let sequence = 0
  const keys = new WeakMap<VisualFact, string>()

  const keyOf = (fact: VisualFact): string => {
    const raw = toRaw(fact)
    const existing = keys.get(raw)
    if (existing) return existing
    sequence += 1
    const next = `visual-fact-${sequence}`
    keys.set(raw, next)
    return next
  }

  const assignProfiles = (profiles: readonly VisualProfile[]) => {
    for (const profile of profiles) {
      for (const fact of profile.data.facts) {
        keyOf(fact)
      }
    }
  }

  return { assignProfiles, keyOf }
}
