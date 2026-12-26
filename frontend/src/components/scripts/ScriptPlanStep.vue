<script setup lang="ts">
import {
  ArrowDown,
  ArrowRight,
  Check,
  Delete,
  Lock,
  MagicStick,
  Plus,
  Setting,
  Unlock,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, h, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { RouteLocationRaw } from 'vue-router'

import { apiErrorMessage } from '@/api/errors'
import type { ProjectCharacter } from '@/api/outline'
import {
  previewScriptPlanImpact,
  type ComicScript,
  type PlanImpactPreviewResponse,
  type SaveScriptPlanPayload,
  type ScriptSection,
  type SectionCharacterPlanInput,
  type SectionPlanInput,
} from '@/api/scripts'
import type { AIOutputLanguageOverride } from '@/api/settings'
import type { ProjectScene, ProjectSceneCreatePayload } from '@/api/visualSettings'
import { formatFolioList } from '@/components/scripts/scriptUi'
import OutputLanguageSelect from '@/components/workspace/OutputLanguageSelect.vue'
import PageFolioBadge from '@/components/workspace/PageFolioBadge.vue'
import { formatPageFolio } from '@/components/workspace/pageFolio'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'

type EditablePagePlan = {
  page_id: number | null
  page_no: number
  planned_scene_id: number | null
  plan_beat: string
}

type EditableSection = {
  _key: string
  id: number | null
  section_no: number
  page_start: number
  page_end: number
  title: string
  description: string
  scene_ids: number[]
  characters: Array<
    Required<
      Pick<
        SectionCharacterPlanInput,
        | 'character_id'
        | 'section_role'
        | 'current_hairstyle'
        | 'current_clothing'
        | 'current_accessories'
        | 'temporary_changes'
      >
    > & {
      id: number | null
      outfit_variant_id: number | null
    }
  >
  page_plans: EditablePagePlan[]
}

const props = withDefaults(
  defineProps<{
    script: ComicScript
    sections: ScriptSection[]
    projectScenes: ProjectScene[]
    projectCharacters: ProjectCharacter[]
    planningActive: boolean
    savingPlan: boolean
    confirmingPlan: boolean
    unlockingPlan: boolean
    creatingScene: boolean
    llmConfigMissing: boolean
    outputLanguage: AIOutputLanguageOverride
    inheritedLanguage?: 'zh' | 'en' | null
    visualSettingsTo?: RouteLocationRaw
  }>(),
  {
    inheritedLanguage: null,
    visualSettingsTo: undefined,
  },
)

const emit = defineEmits<{
  'update:outputLanguage': [value: AIOutputLanguageOverride]
  'generate-plan': [requirement: string]
  'save-plan': [payload: SaveScriptPlanPayload, options?: { onDone?: (ok: boolean) => void }]
  'confirm-plan': []
  'unlock-plan': []
  'create-scene': [
    payload: ProjectSceneCreatePayload,
    onDone?: (created: ProjectScene | null) => void,
  ]
  'go-write': []
}>()

const { locale, t } = useI18n()

const localOutputLanguage = computed<AIOutputLanguageOverride>({
  get: () => props.outputLanguage,
  set: (value) => emit('update:outputLanguage', value),
})

const isConfirmed = computed(() => props.script.plan_status === 'confirmed')
const isLocked = computed(() => isConfirmed.value || props.planningActive)

let draftKeySeq = 0
const nextDraftKey = (id: number | null) => (id !== null ? `sec-${id}` : `draft-${++draftKeySeq}`)

const draftTotalPages = ref(props.script.total_pages)
const draftSections = ref<EditableSection[]>([])

const planDirty = ref(false)
const planRequirement = ref(props.script.user_requirement ?? '')
const configExpanded = ref(props.sections.length === 0)
const previewingImpact = ref(false)
const collapsedByKey = reactive<Record<string, boolean>>({})

const unsavedGuard = useUnsavedGuard({
  isDirty: computed(() => planDirty.value && !isConfirmed.value),
  title: () => t('scripts.plan.discardTitle'),
  message: () => t('scripts.plan.discardMessage'),
  confirmLabel: () => t('scripts.editor.discardConfirm'),
  cancelLabel: () => t('scripts.editor.discardCancel'),
})

// 快速新建项目场景弹窗
const quickSceneVisible = ref(false)
const quickSceneAttempted = ref(false)
const quickSceneTargetKey = ref<string | null>(null)
const quickSceneForm = reactive({
  name: '',
  location_type: '',
  environment_details: '',
  color_palette: '',
})

// 预计算索引，避免在 v-for 模板中重复 filter / find
const activeProjectScenes = computed(() =>
  props.projectScenes.filter((scene) => scene.status !== 'archived'),
)

const activeProjectCharacters = computed(() =>
  props.projectCharacters.filter((char) => char.status !== 'archived'),
)

const sceneNameById = computed(() => {
  const map = new Map<number, string>()
  for (const scene of props.projectScenes) {
    map.set(scene.id, scene.name)
  }
  return map
})

const characterById = computed(() => {
  const map = new Map<number, ProjectCharacter>()
  for (const char of props.projectCharacters) {
    map.set(char.id, char)
  }
  return map
})

const serverPageIds = computed(() => {
  const ids = new Set<number>()
  for (const sec of props.sections) {
    for (const page of sec.pages) {
      ids.add(page.id)
    }
  }
  return ids
})

const mapSectionToDraft = (sec: ScriptSection): EditableSection => {
  const sceneIds = sec.scenes.map((s) => s.id)
  const fallbackSceneId = sceneIds[0] ?? activeProjectScenes.value[0]?.id ?? null
  const pageByNo = new Map(sec.pages.map((p) => [p.page_no, p]))
  const pagePlans: EditablePagePlan[] = []
  for (let pno = sec.page_start; pno <= sec.page_end; pno += 1) {
    const existing = pageByNo.get(pno)
    pagePlans.push({
      page_id: existing?.id ?? null,
      page_no: pno,
      planned_scene_id: existing?.planned_scene_id ?? existing?.scene_id ?? fallbackSceneId,
      plan_beat: existing?.plan_beat ?? '',
    })
  }
  return {
    _key: nextDraftKey(sec.id),
    id: sec.id,
    section_no: sec.section_no,
    page_start: sec.page_start,
    page_end: sec.page_end,
    title: sec.title,
    description: sec.description,
    scene_ids: sceneIds,
    characters: sec.characters.map((c) => ({
      id: c.id,
      character_id: c.character_id,
      outfit_variant_id: c.outfit_variant_id,
      section_role: c.section_role,
      current_hairstyle: c.current_hairstyle,
      current_clothing: c.current_clothing,
      current_accessories: c.current_accessories,
      temporary_changes: c.temporary_changes,
    })),
    page_plans: pagePlans,
  }
}

const syncFromProps = () => {
  draftTotalPages.value = props.script.total_pages
  planRequirement.value = props.script.user_requirement ?? ''
  const nextSections = props.sections.map(mapSectionToDraft)
  draftSections.value = nextSections
  // 所有分段默认全部收起，避免进入规划页即被大量情节点与角色表单淹没；用户按需点击任意段或“展开全部”。
  nextSections.forEach((sec) => {
    if (collapsedByKey[sec._key] === undefined) {
      collapsedByKey[sec._key] = true
    }
  })
  planDirty.value = false
  if (props.sections.length === 0) {
    configExpanded.value = true
  }
}

watch(
  () => [props.script.id, props.script.updated_at, props.sections] as const,
  ([nextId], prev) => {
    const scriptChanged = prev && prev[0] !== nextId
    if (scriptChanged || !planDirty.value || isConfirmed.value) {
      syncFromProps()
    }
  },
  { immediate: true },
)

const markDirty = () => {
  planDirty.value = true
}

const toggleSectionCollapsed = (key: string) => {
  collapsedByKey[key] = !collapsedByKey[key]
}

const allCollapsed = computed(
  () =>
    draftSections.value.length > 0 &&
    draftSections.value.every((sec) => Boolean(collapsedByKey[sec._key])),
)

const toggleAllSections = () => {
  const next = !allCollapsed.value
  for (const sec of draftSections.value) {
    collapsedByKey[sec._key] = next
  }
}

type SectionComputedMeta = {
  availableCharacters: ProjectCharacter[]
  missingBeatCount: number
  missingSceneCount: number
  sceneOptions: Array<{ id: number; name: string }>
}

const sectionMetaByKey = computed(() => {
  const result = new Map<string, SectionComputedMeta>()
  const names = sceneNameById.value
  const activeChars = activeProjectCharacters.value
  for (const sec of draftSections.value) {
    const boundCharIds = new Set(sec.characters.map((c) => c.character_id))
    const boundSceneIds = new Set(sec.scene_ids)
    let missingBeatCount = 0
    let missingSceneCount = 0
    for (const page of sec.page_plans) {
      if (!page.plan_beat.trim()) missingBeatCount += 1
      if (!page.planned_scene_id || !boundSceneIds.has(page.planned_scene_id)) {
        missingSceneCount += 1
      }
    }
    result.set(sec._key, {
      availableCharacters: activeChars.filter((c) => !boundCharIds.has(c.id)),
      missingBeatCount,
      missingSceneCount,
      sceneOptions: sec.scene_ids.map((id) => ({
        id,
        name: names.get(id) ?? `#${id}`,
      })),
    })
  }
  return result
})

const characterName = (characterId: number): string =>
  characterById.value.get(characterId)?.name ?? `#${characterId}`

const sceneName = (sceneId: number | null): string =>
  sceneId !== null ? (sceneNameById.value.get(sceneId) ?? '-') : '-'

const syncSectionPages = (section: EditableSection) => {
  const start = Math.max(1, Math.trunc(section.page_start || 1))
  const end = Math.max(start, Math.trunc(section.page_end || start))
  section.page_start = start
  section.page_end = end
  const existingByNo = new Map(section.page_plans.map((p) => [p.page_no, p]))
  const fallbackSceneId = section.scene_ids[0] ?? null
  const nextPlans: EditablePagePlan[] = []
  for (let pno = start; pno <= end; pno += 1) {
    const existing = existingByNo.get(pno)
    const sceneId =
      existing?.planned_scene_id && section.scene_ids.includes(existing.planned_scene_id)
        ? existing.planned_scene_id
        : fallbackSceneId
    nextPlans.push({
      page_id: existing?.page_id ?? null,
      page_no: pno,
      planned_scene_id: sceneId,
      plan_beat: existing?.plan_beat ?? '',
    })
  }
  section.page_plans = nextPlans
  markDirty()
}

const handleScenesChanged = (section: EditableSection) => {
  const fallbackSceneId = section.scene_ids[0] ?? null
  for (const page of section.page_plans) {
    if (!page.planned_scene_id || !section.scene_ids.includes(page.planned_scene_id)) {
      page.planned_scene_id = fallbackSceneId
    }
  }
  markDirty()
}

const addSection = () => {
  const last = draftSections.value.at(-1)
  const nextStart = last ? last.page_end + 1 : 1
  const nextEnd = Math.max(nextStart, Math.min(draftTotalPages.value, nextStart + 3))
  const defaultSceneId = activeProjectScenes.value[0]?.id ?? null
  const section: EditableSection = {
    _key: nextDraftKey(null),
    id: null,
    section_no: draftSections.value.length + 1,
    page_start: nextStart,
    page_end: nextEnd,
    title: `${t('scripts.sections.sectionLabel', { no: draftSections.value.length + 1 })}`,
    description: '',
    scene_ids: defaultSceneId ? [defaultSceneId] : [],
    characters: [],
    page_plans: [],
  }
  draftSections.value.push(section)
  collapsedByKey[section._key] = false
  syncSectionPages(section)
  draftTotalPages.value = Math.max(draftTotalPages.value, nextEnd)
}

/** 顺延重排剩余分段的页码与总页数，同时保留每页的 page_id，避免脚本与图片错位。 */
const renumberSections = () => {
  let cursor = 1
  for (let idx = 0; idx < draftSections.value.length; idx += 1) {
    const sec = draftSections.value[idx]!
    sec.section_no = idx + 1
    const count = Math.max(1, sec.page_plans.length || sec.page_end - sec.page_start + 1)
    sec.page_start = cursor
    sec.page_end = cursor + count - 1
    sec.page_plans = sec.page_plans.map((p, pIdx) => ({
      ...p,
      page_no: cursor + pIdx,
    }))
    cursor += count
  }
  if (draftSections.value.length > 0) {
    draftTotalPages.value = cursor - 1
  }
  markDirty()
}

const removeSection = async (index: number) => {
  const target = draftSections.value[index]
  if (!target || isLocked.value) return
  const pageCount = Math.max(1, target.page_end - target.page_start + 1)
  const hasRemaining = draftSections.value.length > 1
  const message = hasRemaining
    ? `${t('scripts.plan.removeSectionConfirmMessage', {
        sectionNo: target.section_no,
        pageStart: target.page_start,
        pageEnd: target.page_end,
        count: pageCount,
      })}\n${t('scripts.plan.removeSectionRenumberNote')}`
    : t('scripts.plan.removeSectionConfirmMessage', {
        sectionNo: target.section_no,
        pageStart: target.page_start,
        pageEnd: target.page_end,
        count: pageCount,
      })

  try {
    await ElMessageBox.confirm(
      h('div', { style: 'white-space: pre-line; line-height: 1.6;' }, message),
      t('scripts.plan.removeSectionConfirmTitle', { sectionNo: target.section_no }),
      {
        type: 'warning',
        confirmButtonText: hasRemaining
          ? t('scripts.plan.removeSectionConfirmBtn')
          : t('scripts.plan.removeSection'),
        cancelButtonText: t('projects.cancel'),
      },
    )
  } catch {
    return
  }

  draftSections.value.splice(index, 1)
  if (draftSections.value.length > 0) {
    renumberSections()
  } else {
    markDirty()
  }
}

const addCharacterToSection = (section: EditableSection, characterId: number) => {
  if (section.characters.some((c) => c.character_id === characterId)) return
  const base = characterById.value.get(characterId)
  section.characters.push({
    id: null,
    character_id: characterId,
    outfit_variant_id: null,
    section_role: base?.role ?? '',
    current_hairstyle: base?.default_hairstyle ?? '',
    current_clothing: base?.default_clothing ?? '',
    current_accessories: base?.default_accessories ?? '',
    temporary_changes: '',
  })
  markDirty()
}

const removeCharacterFromSection = (section: EditableSection, idx: number) => {
  section.characters.splice(idx, 1)
  markDirty()
}

/** 草稿保存基础校验：允许空 plan_beat、可空 planned_scene_id 与未写完覆盖，但阻止非法/重复/越界页码。 */
const draftValidationError = computed<string | null>(() => {
  if (
    !Number.isInteger(draftTotalPages.value) ||
    draftTotalPages.value < 1 ||
    draftTotalPages.value > 500
  ) {
    return t('scripts.plan.validation.totalPagesInvalid')
  }
  if (draftSections.value.length === 0) {
    return t('scripts.plan.validation.emptySections')
  }
  const seenPages = new Set<number>()
  for (const sec of draftSections.value) {
    if (sec.page_start < 1 || sec.page_end < sec.page_start) {
      return t('scripts.plan.validation.invalidSectionRange', { sectionNo: sec.section_no })
    }
    for (const page of sec.page_plans) {
      if (page.page_no < 1 || page.page_no > draftTotalPages.value) {
        return t('scripts.plan.validation.pageOutOfRange', {
          pageNo: page.page_no,
          total: draftTotalPages.value,
        })
      }
      if (seenPages.has(page.page_no)) {
        return t('scripts.plan.validation.duplicatePageNo', { pageNo: page.page_no })
      }
      seenPages.add(page.page_no)
    }
  }
  return null
})

/** 确认规划严格校验：连续覆盖 1..total_pages、每段有场景、每页有场景与情节点。 */
const confirmValidationError = computed<string | null>(() => {
  if (draftValidationError.value) return draftValidationError.value
  let expectedPage = 1
  for (const sec of draftSections.value) {
    if (sec.page_start !== expectedPage || sec.page_end < sec.page_start) {
      return t('scripts.plan.validation.nonContiguousPages', { expected: expectedPage })
    }
    if (sec.scene_ids.length === 0) {
      return t('scripts.plan.validation.missingScene', { sectionNo: sec.section_no })
    }
    for (const page of sec.page_plans) {
      if (!page.planned_scene_id || !sec.scene_ids.includes(page.planned_scene_id)) {
        return t('scripts.plan.validation.missingPageScene', { pageNo: page.page_no })
      }
      if (!page.plan_beat.trim()) {
        return t('scripts.plan.validation.missingPageBeat', { pageNo: page.page_no })
      }
    }
    expectedPage = sec.page_end + 1
  }
  const coveredPages = expectedPage - 1
  if (coveredPages !== draftTotalPages.value) {
    return t('scripts.plan.validation.pageTotalMismatch', {
      covered: coveredPages,
      total: draftTotalPages.value,
    })
  }
  return null
})

const canAutoRenumber = computed(() => {
  if (isLocked.value || draftSections.value.length === 0) return false
  let expected = 1
  for (const sec of draftSections.value) {
    if (sec.page_start !== expected || sec.page_end < sec.page_start) return true
    expected = sec.page_end + 1
  }
  return expected - 1 !== draftTotalPages.value
})

const buildPlanPayload = (): SaveScriptPlanPayload => {
  const sectionsPayload: SectionPlanInput[] = draftSections.value.map((sec, idx) => ({
    id: sec.id,
    section_no: idx + 1,
    page_start: sec.page_start,
    page_end: sec.page_end,
    title: sec.title.trim(),
    description: sec.description.trim(),
    scene_ids: [...sec.scene_ids],
    characters: sec.characters.map((c) => ({
      id: c.id,
      character_id: c.character_id,
      outfit_variant_id: c.outfit_variant_id,
      section_role: c.section_role.trim(),
      current_hairstyle: c.current_hairstyle.trim(),
      current_clothing: c.current_clothing.trim(),
      current_accessories: c.current_accessories.trim(),
      temporary_changes: c.temporary_changes.trim(),
    })),
    page_plans: sec.page_plans.map((p) => ({
      page_id: p.page_id,
      page_no: p.page_no,
      planned_scene_id: p.planned_scene_id ?? null,
      plan_beat: p.plan_beat.trim(),
    })),
  }))
  return {
    total_pages: draftTotalPages.value,
    sections: sectionsPayload,
  }
}

const shouldPreviewImpact = (payload: SaveScriptPlanPayload): boolean => {
  if (props.sections.length === 0) return false
  if ((payload.total_pages ?? props.script.total_pages) < props.script.total_pages) return true
  if (payload.sections.length < props.sections.length) return true
  const keptPageIds = new Set<number>()
  for (const sec of payload.sections) {
    for (const p of sec.page_plans) {
      if (p.page_id != null) keptPageIds.add(p.page_id)
    }
  }
  for (const existingId of serverPageIds.value) {
    if (!keptPageIds.has(existingId)) return true
  }
  return props.script.ready_page_count > 0
}

const formatImpactMessage = (preview: PlanImpactPreviewResponse): string => {
  const sep = locale.value.toLowerCase().startsWith('zh') ? '、' : ', '
  const lines: string[] = []
  if (preview.deleted_pages.length > 0) {
    lines.push(t('scripts.plan.impactDeletedHeader'))
    for (const item of preview.deleted_pages) {
      const details: string[] = []
      if (item.has_script) details.push(t('scripts.plan.impactHasScript'))
      if (item.image_count > 0) {
        details.push(
          t('scripts.plan.impactImageCount', { count: item.image_count }, item.image_count),
        )
      }
      if (item.has_selected_image) details.push(t('scripts.plan.impactHasSelectedImage'))
      if (details.length === 0) details.push(t('scripts.plan.impactEmptyPage'))
      lines.push(
        `- ${t('scripts.plan.impactDeletedItem', {
          folio: formatPageFolio(item.page_no),
          details: details.join(sep),
        })}`,
      )
    }
  }
  if (preview.outdated_page_nos.length > 0) {
    lines.push(
      t('scripts.plan.impactOutdatedLine', {
        pages: formatFolioList(preview.outdated_page_nos),
      }),
    )
  }
  if (preview.stale_spec_page_nos.length > 0) {
    lines.push(
      t('scripts.plan.impactStaleSpecsLine', {
        pages: formatFolioList(preview.stale_spec_page_nos),
      }),
    )
  }
  if (preview.dropped_character_bindings.length > 0) {
    const droppedText = preview.dropped_character_bindings
      .map((item) => `${formatPageFolio(item.page_no)} ${item.character_name}`)
      .join(sep)
    lines.push(t('scripts.plan.impactDroppedCharsLine', { items: droppedText }))
  }
  return lines.join('\n')
}

const runImpactPreviewConfirm = async (payload: SaveScriptPlanPayload): Promise<boolean> => {
  if (!shouldPreviewImpact(payload)) return true
  previewingImpact.value = true
  try {
    const preview = await previewScriptPlanImpact(props.script.id, payload)
    const hasImpact =
      preview.deleted_pages.length > 0 ||
      preview.outdated_page_nos.length > 0 ||
      preview.stale_spec_page_nos.length > 0 ||
      preview.dropped_character_bindings.length > 0
    if (!hasImpact) return true
    await ElMessageBox.confirm(
      h('div', { style: 'white-space: pre-line; line-height: 1.6;' }, formatImpactMessage(preview)),
      t('scripts.plan.impactConfirmTitle'),
      {
        type: 'warning',
        confirmButtonText: t('scripts.plan.impactConfirmBtn'),
        cancelButtonText: t('projects.cancel'),
      },
    )
    return true
  } catch (error) {
    if (error === 'cancel' || error === 'close') return false
    ElMessage.error(apiErrorMessage(error, t, t('scripts.plan.saveError')))
    return false
  } finally {
    previewingImpact.value = false
  }
}

const dispatchSavePlan = (payload: SaveScriptPlanPayload): Promise<boolean> =>
  new Promise((resolve) => {
    emit('save-plan', payload, {
      onDone: (ok) => {
        if (ok) {
          planDirty.value = false
        }
        resolve(ok)
      },
    })
  })

const handleSavePlan = async (): Promise<boolean> => {
  if (draftValidationError.value || props.savingPlan || previewingImpact.value || isLocked.value) {
    return false
  }
  const payload = buildPlanPayload()
  const okToProceed = await runImpactPreviewConfirm(payload)
  if (!okToProceed) return false
  return dispatchSavePlan(payload)
}

const handleGeneratePlanClick = async () => {
  if (isLocked.value || props.llmConfigMissing) return
  if (draftSections.value.length > 0) {
    const writtenCount = props.script.ready_page_count ?? 0
    const msg =
      writtenCount > 0
        ? t('scripts.plan.regenerateConfirmWithPages', {
            sections: draftSections.value.length,
            written: writtenCount,
          })
        : t('scripts.plan.regenerateConfirmMessage', {
            sections: draftSections.value.length,
          })
    try {
      await ElMessageBox.confirm(msg, t('scripts.plan.regenerateConfirmTitle'), {
        type: 'warning',
        confirmButtonText: t('scripts.plan.regenerateAi'),
        cancelButtonText: t('projects.cancel'),
      })
    } catch {
      return
    }
  }
  emit('generate-plan', planRequirement.value)
}

const uniqueCharacterCount = computed(() => {
  const ids = new Set<number>()
  for (const sec of draftSections.value) {
    for (const c of sec.characters) {
      ids.add(c.character_id)
    }
  }
  return ids.size
})

const handleConfirmPlanClick = async () => {
  if (
    isLocked.value ||
    props.confirmingPlan ||
    props.savingPlan ||
    previewingImpact.value ||
    draftSections.value.length === 0 ||
    Boolean(confirmValidationError.value)
  ) {
    return
  }

  try {
    await ElMessageBox.confirm(
      t('scripts.plan.confirmPlanMessage', {
        sections: draftSections.value.length,
        pages: draftTotalPages.value,
        characters: uniqueCharacterCount.value,
      }),
      t('scripts.plan.confirmPlanTitle'),
      {
        type: 'info',
        confirmButtonText: planDirty.value
          ? t('scripts.plan.saveAndConfirmPlan')
          : t('scripts.plan.confirmPlan'),
        cancelButtonText: t('projects.cancel'),
      },
    )
  } catch {
    return
  }

  if (planDirty.value) {
    const saved = await handleSavePlan()
    if (!saved) return
  }
  emit('confirm-plan')
}

const handleUnlockPlanClick = async () => {
  if (props.unlockingPlan || props.planningActive) return
  try {
    await ElMessageBox.confirm(
      t('scripts.plan.unlockConfirmMessage'),
      t('scripts.plan.unlockConfirmTitle'),
      {
        type: 'warning',
        confirmButtonText: t('scripts.plan.unlockPlan'),
        cancelButtonText: t('projects.cancel'),
      },
    )
  } catch {
    return
  }
  emit('unlock-plan')
}

const openQuickSceneDialog = (section?: EditableSection) => {
  quickSceneForm.name = ''
  quickSceneForm.location_type = ''
  quickSceneForm.environment_details = ''
  quickSceneForm.color_palette = ''
  quickSceneAttempted.value = false
  quickSceneTargetKey.value = section?._key ?? null
  quickSceneVisible.value = true
}

const quickSceneNameError = computed(() =>
  quickSceneAttempted.value && !quickSceneForm.name.trim()
    ? t('scripts.plan.quickSceneNameRequired')
    : '',
)

const submitQuickScene = () => {
  quickSceneAttempted.value = true
  if (!quickSceneForm.name.trim() || props.creatingScene) return
  const targetKey = quickSceneTargetKey.value
  emit(
    'create-scene',
    {
      name: quickSceneForm.name.trim(),
      location_type: quickSceneForm.location_type.trim(),
      environment_details: quickSceneForm.environment_details.trim(),
      color_palette: quickSceneForm.color_palette.trim(),
    },
    (created) => {
      if (!created) return
      quickSceneVisible.value = false
      if (targetKey) {
        const target = draftSections.value.find((sec) => sec._key === targetKey)
        if (target && !target.scene_ids.includes(created.id)) {
          target.scene_ids = [...target.scene_ids, created.id]
          handleScenesChanged(target)
        }
      }
    },
  )
}

defineExpose({
  isDirty: planDirty,
  confirmDiscard: unsavedGuard.confirmDiscard,
  draftSections,
  draftTotalPages,
  draftValidationError,
  confirmValidationError,
  buildPlanPayload,
  handleSavePlan,
  handleConfirmPlanClick,
  renumberSections,
})
</script>

<template>
  <div class="plan-step" :class="{ 'workspace-confirmed': isConfirmed }">
    <!-- 顶部规划主操作栏：收敛至 <=4 个核心按钮，避免顶部过度拥挤 -->
    <div class="plan-step__toolbar sheet">
      <div class="plan-step__toolbar-left">
        <el-tag
          v-if="!isConfirmed"
          :type="script.plan_status === 'draft' ? 'warning' : 'info'"
          effect="plain"
        >
          {{ t(`scripts.plan.status.${script.plan_status}`) }}
        </el-tag>
        <span class="plan-step__summary tabular">
          {{
            t('scripts.plan.summaryMeta', {
              pages: draftTotalPages,
              sections: draftSections.length,
            })
          }}
        </span>
        <span v-if="planDirty && !isConfirmed" class="plan-step__dirty-pill">
          {{ t('scripts.plan.unsavedHint') }}
        </span>
        <el-button
          v-if="!isConfirmed"
          size="small"
          text
          :icon="Setting"
          :aria-expanded="configExpanded"
          @click="configExpanded = !configExpanded"
        >
          {{ t('scripts.plan.configToggle') }}
        </el-button>
        <el-button v-if="draftSections.length > 1" size="small" text @click="toggleAllSections">
          {{ allCollapsed ? t('scripts.plan.expandAll') : t('scripts.plan.collapseAll') }}
        </el-button>
      </div>

      <div class="plan-step__toolbar-right">
        <template v-if="!isConfirmed">
          <!-- 空态时渐变主 CTA 仅在空态卡片渲染，避免同时出现两个 .ai-gradient-button -->
          <el-button
            v-if="draftSections.length > 0"
            size="small"
            class="ai-gradient-button"
            type="primary"
            :icon="MagicStick"
            :loading="planningActive"
            :disabled="isLocked || llmConfigMissing"
            @click="handleGeneratePlanClick"
          >
            {{ t('scripts.plan.regenerateAi') }}
          </el-button>
          <el-button size="small" plain :icon="Plus" :disabled="isLocked" @click="addSection">
            {{ t('scripts.plan.addSection') }}
          </el-button>
          <el-button
            size="small"
            type="primary"
            plain
            :loading="savingPlan || previewingImpact"
            :disabled="isLocked || !planDirty || Boolean(draftValidationError)"
            @click="handleSavePlan"
          >
            {{ t('scripts.plan.savePlan') }}
          </el-button>
          <el-button
            size="small"
            type="success"
            :icon="Check"
            :loading="confirmingPlan || (planDirty && (savingPlan || previewingImpact))"
            :disabled="isLocked || draftSections.length === 0 || Boolean(confirmValidationError)"
            @click="handleConfirmPlanClick"
          >
            {{ planDirty ? t('scripts.plan.saveAndConfirmPlan') : t('scripts.plan.confirmPlan') }}
          </el-button>
        </template>
        <template v-else>
          <el-button
            size="small"
            plain
            :icon="Unlock"
            :loading="unlockingPlan"
            @click="handleUnlockPlanClick"
          >
            {{ t('scripts.plan.unlockPlan') }}
          </el-button>
          <el-button size="small" type="primary" @click="emit('go-write')">
            {{ t('scripts.plan.goStep2') }}
          </el-button>
        </template>
      </div>
    </div>

    <!-- 折叠式规划参数与 AI 要求条 -->
    <div v-if="!isConfirmed && configExpanded" class="plan-step__config-strip sheet">
      <div class="plan-step__config-field plan-step__config-field--pages">
        <label class="plan-step__field-label" for="plan-total-pages">
          {{ t('scripts.config.totalPages') }}
        </label>
        <el-input-number
          id="plan-total-pages"
          v-model="draftTotalPages"
          size="small"
          class="tabular"
          :min="1"
          :max="500"
          :disabled="isLocked"
          :aria-label="t('scripts.config.totalPages')"
          @change="markDirty"
        />
      </div>

      <div class="plan-step__config-field plan-step__config-field--lang">
        <label class="plan-step__field-label" for="plan-output-lang">
          {{ t('aiOutputLanguage.label') }}
        </label>
        <OutputLanguageSelect
          id="plan-output-lang"
          v-model="localOutputLanguage"
          :inherited-language="inheritedLanguage"
          variant="compact"
          hide-prefix
          :disabled="isLocked || llmConfigMissing"
        />
      </div>

      <div class="plan-step__config-field plan-step__config-field--req">
        <label class="plan-step__field-label" for="plan-requirement-input">
          {{ t('scripts.config.requirement') }}
        </label>
        <el-input
          id="plan-requirement-input"
          v-model="planRequirement"
          size="small"
          :disabled="isLocked"
          :aria-label="t('scripts.config.requirement')"
          :placeholder="t('scripts.config.requirementPlaceholder')"
        />
      </div>
    </div>

    <el-alert
      v-if="!isConfirmed && confirmValidationError && draftSections.length > 0"
      type="warning"
      role="alert"
      :closable="false"
      show-icon
      :title="confirmValidationError"
    >
      <template v-if="canAutoRenumber" #default>
        <el-button size="small" link type="primary" @click="renumberSections">
          {{ t('scripts.plan.autoRenumber') }}
        </el-button>
      </template>
    </el-alert>

    <!-- 分段卡片列表 -->
    <div v-if="draftSections.length === 0" class="plan-step__empty sheet">
      <el-empty :description="t('scripts.plan.emptyDesc')">
        <div class="plan-step__empty-actions">
          <el-button
            type="primary"
            class="ai-gradient-button"
            :icon="MagicStick"
            :loading="planningActive"
            :disabled="planningActive || llmConfigMissing"
            @click="handleGeneratePlanClick"
          >
            {{ t('scripts.plan.generateAi') }}
          </el-button>
          <el-button plain :icon="Plus" :disabled="planningActive" @click="addSection">
            {{ t('scripts.plan.addSectionManual') }}
          </el-button>
        </div>
      </el-empty>
    </div>

    <div v-else class="plan-step__sections">
      <article
        v-for="(section, sIdx) in draftSections"
        :key="section._key"
        class="plan-section sheet"
      >
        <header class="plan-section__header">
          <div class="plan-section__head-left">
            <button
              type="button"
              class="plan-section__collapse-btn"
              :aria-expanded="!collapsedByKey[section._key]"
              :aria-label="t('scripts.plan.toggleSectionAria', { sectionNo: section.section_no })"
              @click="toggleSectionCollapsed(section._key)"
            >
              <el-icon aria-hidden="true">
                <ArrowRight v-if="collapsedByKey[section._key]" />
                <ArrowDown v-else />
              </el-icon>
            </button>
            <span class="plan-section__no tabular">{{
              t('workbench.section', { n: section.section_no })
            }}</span>
            <el-input
              v-if="!isConfirmed && !collapsedByKey[section._key]"
              v-model="section.title"
              size="small"
              class="plan-section__title-input"
              :disabled="isLocked"
              :aria-label="t('scripts.plan.sectionTitleAria', { sectionNo: section.section_no })"
              :placeholder="t('scripts.plan.sectionTitlePlaceholder')"
              @input="markDirty"
            />
            <h3 v-else class="plan-section__collapsed-title">
              <button
                type="button"
                class="workspace-title-jump"
                @click="toggleSectionCollapsed(section._key)"
              >
                {{
                  section.title ||
                  t('scripts.sections.sectionNo', { sectionNo: section.section_no })
                }}
              </button>
            </h3>
            <div
              v-if="!isConfirmed && !collapsedByKey[section._key]"
              class="plan-section__range tabular"
            >
              <span>P</span>
              <el-input-number
                v-model="section.page_start"
                size="small"
                :min="1"
                :max="500"
                :controls="false"
                :disabled="isLocked"
                :aria-label="t('scripts.plan.pageStartAria', { sectionNo: section.section_no })"
                class="plan-section__num tabular"
                @change="syncSectionPages(section)"
              />
              <span>–</span>
              <el-input-number
                v-model="section.page_end"
                size="small"
                :min="section.page_start"
                :max="500"
                :controls="false"
                :disabled="isLocked"
                :aria-label="t('scripts.plan.pageEndAria', { sectionNo: section.section_no })"
                class="plan-section__num tabular"
                @change="syncSectionPages(section)"
              />
            </div>
            <span v-else class="plan-section__range-pill tabular">
              {{ formatPageFolio(section.page_start) }}–{{ formatPageFolio(section.page_end) }}
            </span>

            <div class="plan-section__summary-pills">
              <span class="count-pill tabular">
                {{
                  t(
                    'scripts.plan.sectionScenesCount',
                    { count: section.scene_ids.length },
                    section.scene_ids.length,
                  )
                }}
              </span>
              <span class="count-pill tabular">
                {{
                  t(
                    'scripts.plan.sectionCharsCount',
                    { count: section.characters.length },
                    section.characters.length,
                  )
                }}
              </span>
              <span
                v-if="(sectionMetaByKey.get(section._key)?.missingBeatCount ?? 0) > 0"
                class="plan-section__warn-pill tabular"
              >
                {{
                  t(
                    'scripts.plan.sectionMissingBeats',
                    { count: sectionMetaByKey.get(section._key)?.missingBeatCount ?? 0 },
                    sectionMetaByKey.get(section._key)?.missingBeatCount ?? 0,
                  )
                }}
              </span>
              <span
                v-if="(sectionMetaByKey.get(section._key)?.missingSceneCount ?? 0) > 0"
                class="plan-section__warn-pill tabular"
              >
                {{
                  t(
                    'scripts.plan.sectionMissingScenes',
                    { count: sectionMetaByKey.get(section._key)?.missingSceneCount ?? 0 },
                    sectionMetaByKey.get(section._key)?.missingSceneCount ?? 0,
                  )
                }}
              </span>
            </div>
          </div>

          <div class="plan-section__head-right">
            <el-button
              v-if="!isLocked"
              size="small"
              text
              type="danger"
              :icon="Delete"
              @click="removeSection(sIdx)"
            >
              {{ t('scripts.plan.removeSection') }}
            </el-button>
            <el-tag v-else size="small" effect="plain" type="info">
              <el-icon aria-hidden="true"><Lock /></el-icon>
              {{ t('scripts.plan.lockedTag') }}
            </el-tag>
          </div>
        </header>

        <p class="workspace-brief" v-if="collapsedByKey[section._key] && section.description">
          {{ section.description }}
        </p>
        <div v-if="!collapsedByKey[section._key]" class="plan-section__body">
          <span v-if="isConfirmed" class="workspace-print">{{ section.description || '—' }}</span
          ><el-input
            v-else
            v-model="section.description"
            type="textarea"
            :rows="2"
            size="small"
            :disabled="isLocked"
            :aria-label="t('scripts.plan.sectionDescAria', { sectionNo: section.section_no })"
            :placeholder="t('scripts.plan.sectionDescPlaceholder')"
            @input="markDirty"
          />

          <!-- 绑定固定场景（底部附 "+ 新建场景"） -->
          <div class="plan-section__block">
            <div class="plan-section__block-head">
              <label class="plan-section__block-label" :for="`section-scenes-${section._key}`">
                {{ t('scripts.plan.boundScenes') }}
              </label>
            </div>
            <span v-if="isConfirmed" class="workspace-print">{{
              section.scene_ids.map(sceneName).join('、') || '—'
            }}</span
            ><el-select
              v-else
              :id="`section-scenes-${section._key}`"
              v-model="section.scene_ids"
              multiple
              filterable
              size="small"
              :disabled="isLocked"
              :aria-label="t('scripts.plan.boundScenes')"
              :placeholder="t('scripts.plan.selectScenesPlaceholder')"
              style="width: 100%"
              @change="handleScenesChanged(section)"
            >
              <el-option
                v-for="scene in activeProjectScenes"
                :key="scene.id"
                :value="scene.id"
                :label="scene.name"
              />
              <template v-if="!isLocked" #footer>
                <el-button
                  text
                  type="primary"
                  size="small"
                  :icon="Plus"
                  class="plan-section__scene-footer-btn"
                  @click="openQuickSceneDialog(section)"
                >
                  {{ t('scripts.plan.quickCreateScene') }}
                </el-button>
              </template>
            </el-select>
          </div>

          <!-- 分段出场人物与造型状态（草稿态直接展开方便添加角色，已确认态默认收起保持轻盈） -->
          <component
            :is="isConfirmed ? 'details' : 'div'"
            class="workspace-facts workspace-bindings"
          >
            <component :is="isConfirmed ? 'summary' : 'div'" class="plan-section__cast-head">
              {{ t('workbench.cast') }} ·
              {{
                section.characters.map((x) => characterName(x.character_id)).join(', ') ||
                t('workbench.unbound')
              }}
            </component>
            <div class="plan-section__block">
              <div class="plan-section__block-head">
                <el-select
                  v-if="
                    !isLocked &&
                    (sectionMetaByKey.get(section._key)?.availableCharacters.length ?? 0) > 0
                  "
                  :model-value="null"
                  size="small"
                  :aria-label="t('scripts.plan.addCharacterPlaceholder')"
                  :placeholder="t('scripts.plan.addCharacterPlaceholder')"
                  class="plan-section__add-char-select"
                  @change="(id: number) => addCharacterToSection(section, id)"
                >
                  <el-option
                    v-for="char in sectionMetaByKey.get(section._key)?.availableCharacters ?? []"
                    :key="char.id"
                    :value="char.id"
                    :label="char.name"
                  />
                </el-select>
              </div>

              <div v-if="section.characters.length === 0" class="plan-section__muted">
                {{ t('scripts.plan.noSectionCharacters') }}
              </div>
              <div v-else class="plan-char-list">
                <div
                  v-for="(char, cIdx) in section.characters"
                  :key="`${section._key}-${char.character_id}`"
                  class="plan-char-card"
                >
                  <div class="plan-char-card__top">
                    <strong>{{ characterName(char.character_id) }}</strong>
                    <el-tooltip
                      v-if="!isLocked"
                      :content="t('scripts.plan.removeCharacter')"
                      placement="top"
                    >
                      <el-button
                        size="small"
                        text
                        type="danger"
                        :icon="Delete"
                        :aria-label="
                          t('scripts.plan.removeCharacterAria', {
                            name: characterName(char.character_id),
                          })
                        "
                        @click="removeCharacterFromSection(section, cIdx)"
                      />
                    </el-tooltip>
                  </div>
                  <div class="plan-char-card__grid">
                    <div class="plan-char-field">
                      <label
                        class="plan-char-field__label"
                        :for="`char-${section._key}-${char.character_id}-role`"
                      >
                        {{ t('scripts.bindings.attributes.section_role') }}
                      </label>
                      <span v-if="isConfirmed" class="workspace-print">{{
                        char.section_role || '—'
                      }}</span
                      ><el-input
                        v-else
                        :id="`char-${section._key}-${char.character_id}-role`"
                        v-model="char.section_role"
                        size="small"
                        :disabled="isLocked"
                        :placeholder="t('scripts.bindings.attributes.section_role')"
                        @input="markDirty"
                      />
                    </div>
                    <div class="plan-char-field">
                      <label
                        class="plan-char-field__label"
                        :for="`char-${section._key}-${char.character_id}-hair`"
                      >
                        {{ t('scripts.bindings.attributes.current_hairstyle') }}
                      </label>
                      <span v-if="isConfirmed" class="workspace-print">{{
                        char.current_hairstyle || '—'
                      }}</span
                      ><el-input
                        v-else
                        :id="`char-${section._key}-${char.character_id}-hair`"
                        v-model="char.current_hairstyle"
                        size="small"
                        :disabled="isLocked"
                        :placeholder="t('scripts.bindings.attributes.current_hairstyle')"
                        @input="markDirty"
                      />
                    </div>
                    <div class="plan-char-field">
                      <label
                        class="plan-char-field__label"
                        :for="`char-${section._key}-${char.character_id}-cloth`"
                      >
                        {{ t('scripts.bindings.attributes.current_clothing') }}
                      </label>
                      <span v-if="isConfirmed" class="workspace-print">{{
                        char.current_clothing || '—'
                      }}</span
                      ><el-input
                        v-else
                        :id="`char-${section._key}-${char.character_id}-cloth`"
                        v-model="char.current_clothing"
                        size="small"
                        :disabled="isLocked"
                        :placeholder="t('scripts.bindings.attributes.current_clothing')"
                        @input="markDirty"
                      />
                    </div>
                    <div class="plan-char-field">
                      <label
                        class="plan-char-field__label"
                        :for="`char-${section._key}-${char.character_id}-acc`"
                      >
                        {{ t('scripts.bindings.attributes.current_accessories') }}
                      </label>
                      <span v-if="isConfirmed" class="workspace-print">{{
                        char.current_accessories || '—'
                      }}</span
                      ><el-input
                        v-else
                        :id="`char-${section._key}-${char.character_id}-acc`"
                        v-model="char.current_accessories"
                        size="small"
                        :disabled="isLocked"
                        :placeholder="t('scripts.bindings.attributes.current_accessories')"
                        @input="markDirty"
                      />
                    </div>
                    <div class="plan-char-field plan-char-field--full">
                      <label
                        class="plan-char-field__label"
                        :for="`char-${section._key}-${char.character_id}-temp`"
                      >
                        {{ t('scripts.bindings.attributes.temporary_changes') }}
                      </label>
                      <span v-if="isConfirmed" class="workspace-print">{{
                        char.temporary_changes || '—'
                      }}</span
                      ><el-input
                        v-else
                        :id="`char-${section._key}-${char.character_id}-temp`"
                        v-model="char.temporary_changes"
                        size="small"
                        :disabled="isLocked"
                        :placeholder="t('scripts.bindings.attributes.temporary_changes')"
                        @input="markDirty"
                      />
                    </div>
                  </div>
                </div>
              </div>
            </div>

          </component>
          <div class="plan-section__block">
            <div class="plan-section__block-head">
              <strong class="plan-section__block-label">{{
                t('scripts.plan.pagePlansTitle')
              }}</strong>
            </div>
            <div class="plan-pages-table">
              <div
                v-for="page in section.page_plans"
                :key="page.page_id ?? `new-${section._key}-${page.page_no}`"
                class="plan-page-row"
              >
                <PageFolioBadge :page-no="page.page_no" />
                <el-select
                  v-if="!isLocked"
                  v-model="page.planned_scene_id"
                  size="small"
                  :aria-label="t('scripts.plan.pageSceneAria', { pageNo: page.page_no })"
                  :placeholder="t('scripts.bindings.selectScene')"
                  class="plan-page-row__scene"
                  @change="markDirty"
                >
                  <el-option
                    v-for="opt in sectionMetaByKey.get(section._key)?.sceneOptions ?? []"
                    :key="opt.id"
                    :value="opt.id"
                    :label="opt.name"
                  />
                </el-select>
                <span v-else class="plan-page-row__scene-readonly">
                  {{ sceneName(page.planned_scene_id) }}
                </span>
                <span v-if="isConfirmed" class="workspace-print">{{ page.plan_beat || '—' }}</span
                ><el-input
                  v-else
                  v-model="page.plan_beat"
                  size="small"
                  class="plan-page-row__beat"
                  :disabled="isLocked"
                  :aria-label="t('scripts.plan.pageBeatAria', { pageNo: page.page_no })"
                  :placeholder="t('scripts.plan.pageBeatPlaceholder')"
                  @input="markDirty"
                />
              </div>
            </div>
          </div>
        </div>
      </article>
    </div>

    <!-- 快速新建项目场景弹窗（提交失败时保持打开） -->
    <el-dialog
      v-model="quickSceneVisible"
      :title="t('scripts.plan.quickCreateScene')"
      width="min(520px, 94vw)"
      append-to-body
    >
      <el-form label-position="top" @submit.prevent="submitQuickScene">
        <el-form-item
          :label="t('visualSettings.scenes.name')"
          required
          :error="quickSceneNameError"
        >
          <el-input v-model="quickSceneForm.name" />
        </el-form-item>
        <el-form-item :label="t('scripts.bindings.attributes.location_type')">
          <el-input v-model="quickSceneForm.location_type" />
        </el-form-item>
        <el-form-item :label="t('scripts.bindings.attributes.environment_details')">
          <el-input v-model="quickSceneForm.environment_details" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item :label="t('scripts.bindings.attributes.color_palette')">
          <el-input v-model="quickSceneForm.color_palette" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="creatingScene" @click="quickSceneVisible = false">
          {{ t('projects.cancel') }}
        </el-button>
        <el-button type="primary" :loading="creatingScene" @click="submitQuickScene">
          {{ t('visualSettings.scenes.addButton') }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.plan-step {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.plan-step__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 12px 16px;
}

.plan-step__toolbar-left,
.plan-step__toolbar-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.plan-step__toolbar-right :deep(.el-button + .el-button) {
  margin-left: 0;
}

.plan-step__summary {
  font-size: 12px;
  color: var(--c-ink-secondary);
}

.plan-step__dirty-pill {
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 8px;
  border: 1px solid var(--c-job-suspended-border);
  border-radius: var(--radius-pill);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
  font-size: 11px;
  font-weight: 600;
}

.plan-step__config-strip {
  display: flex;
  align-items: flex-end;
  flex-wrap: wrap;
  gap: 12px;
  padding: 12px 16px;
}

.plan-step__config-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.plan-step__config-field--req {
  flex: 1 1 260px;
}

.plan-step__field-label {
  font-size: 12px;
  font-weight: 500;
  color: var(--c-ink-secondary);
}

.plan-step__empty {
  padding: 28px 16px;
}

.plan-step__empty-actions {
  display: flex;
  justify-content: center;
  flex-wrap: wrap;
  gap: 10px;
}

.plan-step__sections {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.plan-section {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px 16px;
  min-width: 0;
}

.plan-section__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.plan-section__head-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  flex: 1;
  min-width: 0;
}

.plan-section__head-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.plan-section__collapse-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  padding: 0;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
  color: var(--c-ink-secondary);
  cursor: pointer;
  flex-shrink: 0;
}

.plan-section__collapse-btn:hover {
  border-color: var(--c-border-strong);
  color: var(--c-ink-primary);
}

.plan-section__no {
  padding: 2px 8px;
  border-radius: var(--radius-sm);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 700;
  flex-shrink: 0;
}

.plan-section__title-input {
  width: min(260px, 100%);
}

.plan-section__collapsed-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--c-ink-primary);
  overflow-wrap: anywhere;
}

.plan-section__range {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: var(--c-ink-secondary);
}

.plan-section__range-pill {
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 600;
  color: var(--c-ink-secondary);
}

.plan-section__num {
  width: 62px;
}

.plan-section__summary-pills {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.plan-section__warn-pill {
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 8px;
  border: 1px solid var(--c-job-suspended-border);
  border-radius: var(--radius-pill);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
  font-size: 11px;
  font-weight: 600;
}

.plan-section__body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--c-border);
  min-width: 0;
}

.plan-section :deep(.workspace-bindings) {
  margin-top: 0;
  padding: 8px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
}

.plan-section :deep(.workspace-bindings[open]) {
  padding-bottom: 12px;
}

.plan-section :deep(.workspace-bindings .plan-section__block) {
  margin-top: 10px;
}

.plan-section__block {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}

.plan-section__block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 13px;
  color: var(--c-ink-primary);
}

.plan-section__block-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--c-ink-primary);
}

.plan-section__scene-footer-btn {
  width: 100%;
  justify-content: flex-start;
}

.plan-section__add-char-select {
  width: min(220px, 100%);
}

.plan-section__muted {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.plan-char-list {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(320px, 100%), 1fr));
  gap: 10px;
}

.plan-char-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface);
  min-width: 0;
}

.plan-char-card__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  color: var(--c-ink-primary);
}

.plan-char-card__grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.plan-char-field {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.plan-char-field--full {
  grid-column: 1 / -1;
}

.plan-char-field__label {
  font-size: 11px;
  font-weight: 500;
  color: var(--c-ink-secondary);
}

.plan-pages-table {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.plan-page-row {
  display: grid;
  grid-template-columns: auto 180px minmax(0, 1fr);
  align-items: center;
  gap: 8px 12px;
  min-width: 0;
  content-visibility: auto;
  contain-intrinsic-size: auto 44px;
}

.plan-step.workspace-confirmed .plan-page-row {
  align-items: baseline;
  padding: 8px 0;
  border-bottom: 1px solid var(--c-border);
}

.plan-step.workspace-confirmed .plan-page-row:last-child {
  border-bottom: 0;
}

.plan-page-row__scene-readonly {
  color: var(--c-ink-secondary);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@media (max-width: 767.98px) {
  .plan-step__toolbar,
  .plan-step__config-strip,
  .plan-section {
    padding: 10px 12px;
  }

  .plan-page-row {
    grid-template-columns: auto minmax(0, 1fr);
  }

  .plan-page-row__beat {
    grid-column: 1 / -1;
  }

  .plan-char-card__grid {
    grid-template-columns: 1fr;
  }
}
</style>
