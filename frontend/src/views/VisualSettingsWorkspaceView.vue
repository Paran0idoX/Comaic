<script setup lang="ts">
import { Check, Delete, EditPen, Picture, Plus, RefreshLeft, Switch } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox, type SelectInstance } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter, type LocationQueryRaw, type RouteLocationRaw } from 'vue-router'

import { ApiError, apiErrorMessage } from '@/api/errors'
import { isAbortError, isOutsideDrawingScope } from '@/api/http'
import { listImageGenerationTools, type ImageGenerationTool } from '@/api/imageGeneration'
import { listProjectCharacters, type ProjectCharacter } from '@/api/outline'
import type { ReferenceTask } from '@/api/references'
import {
  listProjectScripts,
  listScriptCharacters,
  listScriptSections,
  type ComicScript,
  type ScriptSection,
  type ScriptSectionCharacter,
} from '@/api/scripts'
import {
  assignOutfitVariant,
  createOutfit,
  createProjectProp,
  createProjectScene,
  deleteOutfitDraft,
  deleteProjectProp,
  deleteProjectScene,
  getOutfitUsage,
  getPropUsage,
  getSceneUsage,
  listOutfits,
  listProjectProps,
  listProjectScenes,
  listVisualAssets,
  setOutfitStatus,
  setProjectPropStatus,
  setProjectSceneStatus,
  updateCharacterVisualType,
  saveDrawingAppearance,
  updateProjectProp,
  updateProjectScene,
  type CharacterVisualType,
  type OutfitUsageBinding,
  type OutfitVariant,
  type ProjectProp,
  type ProjectScene,
  type SceneUsageScript,
  type VisualAsset,
} from '@/api/visualSettings'
import ProjectManagerDialog from '@/components/layout/ProjectManagerDialog.vue'
import ReferenceLibrary from '@/components/referenceLibrary/ReferenceLibrary.vue'
import { outfitLabel } from '@/components/referenceLibrary/referenceLibrary'

/** 角色卡片内部已标明角色名，自动剥离造型名前缀中重复的角色名，避免冗长换行。 */
const compactOutfitName = (characterName: string, outfitName: string): string => {
  const trimmedName = outfitName.trim()
  const trimmedChar = characterName.trim()
  if (!trimmedChar) return trimmedName
  const prefixes = [`${trimmedChar} · `, `${trimmedChar}·`, `${trimmedChar} - `, `${trimmedChar}-`]
  for (const prefix of prefixes) {
    if (trimmedName.startsWith(prefix) && trimmedName.length > prefix.length) {
      return trimmedName.slice(prefix.length).trim()
    }
  }
  return trimmedName
}
import ProjectSceneDialog, {
  type ProjectSceneFormPayload,
} from '@/components/visualSettings/ProjectSceneDialog.vue'
import {
  buildOutfitBindingLookups,
  formatArrayText,
  parseVisualSettingsTab,
  resolveAutoApplyCharacterForDraftOutfit,
  splitCommaValues,
  type VisualSettingsTab,
} from '@/components/visualSettings/visualSettingsUi'
import DrawingVersionSelector from '@/components/workspace/DrawingVersionSelector.vue'
import EmptyGuidance from '@/components/workspace/EmptyGuidance.vue'
import StageStatusStrip from '@/components/workspace/StageStatusStrip.vue'
import type { StageStatusItem } from '@/components/workspace/stageStatus'
import VisualSettingDetails from '@/components/workspace/VisualSettingDetails.vue'
import WorkspaceContextBar from '@/components/workspace/WorkspaceContextBar.vue'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'
import { useActivityCenterStore } from '@/stores/activityCenter'
import { useProjectContextStore } from '@/stores/projectContext'
import { thumbnailUrl } from '@/utils/imageUrl'
import { normalizeActivityStatus, positiveId, taskProgressPercent } from '@/utils/workspaceActivity'

type ScrollTargetSection = 'characters' | 'scenes' | 'props'

const { locale, t } = useI18n()
const route = useRoute()
const router = useRouter()
const projectContext = useProjectContextStore()
const activityCenter = useActivityCenterStore()
const { selectedProjectId, loadingProjects } = storeToRefs(projectContext)

const isZhLocale = computed(() =>
  String(locale?.value ?? 'zh')
    .toLowerCase()
    .startsWith('zh'),
)
const listSeparator = computed(() => (isZhLocale.value ? '、' : ', '))

const loading = ref(false)
const projectManagerVisible = ref(false)
const activeTab = ref<VisualSettingsTab>(parseVisualSettingsTab(route.query.tab))

const characters = ref<ProjectCharacter[]>([])
const scenes = ref<ProjectScene[]>([])
const propsList = ref<ProjectProp[]>([])
const outfits = ref<OutfitVariant[]>([])
const assets = ref<VisualAsset[]>([])
const tools = ref<ImageGenerationTool[]>([])
const scripts = ref<ComicScript[]>([])
const selectedScriptId = ref<number | null>(null)
const scriptSections = ref<ScriptSection[]>([])
const sectionCharacters = ref<ScriptSectionCharacter[]>([])

// 分段换装独立弹窗与分组检索
const bindingsDialogVisible = ref(false)
const sectionBindingFilter = ref('')
const bindingSelectRefs = new Map<number, SelectInstance>()
const setBindingSelectRef = (id: number, el: unknown) => {
  if (el && typeof el === 'object' && 'blur' in el) {
    bindingSelectRefs.set(id, el as SelectInstance)
  } else {
    bindingSelectRefs.delete(id)
  }
}

const sectionByNo = computed(() => new Map(scriptSections.value.map((s) => [s.section_no, s])))
const formatSectionLabel = (sectionNo: number, includePages = false): string => {
  const base = t('workbench.section', { n: sectionNo })
  const sec = sectionByNo.value.get(sectionNo)
  const title = sec?.title?.trim()
  const titled = title ? `${base} · ${title}` : base
  if (!includePages || !sec) return titled
  const start = `P${String(sec.page_start).padStart(2, '0')}`
  const end = `P${String(sec.page_end).padStart(2, '0')}`
  return `${titled} (${start}-${end})`
}

const boundSectionCount = computed(
  () => sectionCharacters.value.filter((item) => item.outfit_variant_id !== null).length,
)
const unboundSectionCount = computed(() =>
  selectedScriptId.value === null
    ? 0
    : sectionCharacters.value.filter((sc) => {
        if (sc.outfit_variant_id === null) return true
        const variant = outfitLookups.value.outfitById.get(sc.outfit_variant_id)
        return !variant || variant.status !== 'approved'
      }).length,
)

const filteredSectionGroups = computed(() => {
  const kw = sectionBindingFilter.value.trim().toLowerCase()
  const grouped = new Map<number, ScriptSectionCharacter[]>()
  for (const sc of sectionCharacters.value) {
    const sectionNo = sc.section_no ?? 0
    if (kw) {
      const sec = sectionByNo.value.get(sectionNo)
      const haystack = `${formatSectionLabel(sectionNo, true)} ${sec?.title || ''} ${sc.name} ${sc.current_clothing || ''}`.toLowerCase()
      if (!haystack.includes(kw)) continue
    }
    const list = grouped.get(sectionNo)
    if (list) list.push(sc)
    else grouped.set(sectionNo, [sc])
  }
  return [...grouped.entries()]
    .sort(([a], [b]) => a - b)
    .map(([sectionNo, items]) => ({
      sectionNo,
      header: formatSectionLabel(sectionNo, true),
      items,
    }))
})

const openBindingsDialog = () => {
  if (activeTab.value !== 'settings') {
    setTab('settings')
  }
  bindingsDialogVisible.value = true
}

const triggerCreateOutfitForBinding = (sc: ScriptSectionCharacter) => {
  bindingSelectRefs.get(sc.id)?.blur()
  openCreateOutfit(sc.character_id, {
    section_character_id: sc.id,
    script_id: selectedScriptId.value!,
    expected_outfit_variant_id: sc.outfit_variant_id,
  })
}

// 角色本版外观编辑弹窗
const appearanceDialogVisible = ref(false)
const editingAppearanceChar = ref<ProjectCharacter | null>(null)
const appearanceFormText = ref('')
const savingAppearance = ref(false)

const approvingOutfitId = ref<number | null>(null)
const approvingAllDrafts = ref(false)
const approvingAllDraftScenes = ref(false)
const approvingAllDraftProps = ref(false)
const savingModal = ref(false)

// 归档项显隐开关（服装、场景、道具保持生命周期对称）
const showArchivedOutfits = ref(false)
const showArchivedScenes = ref(false)
const showArchivedProps = ref(false)

// 服装创建/编辑弹窗
const outfitDialogVisible = ref(false)
const outfitApplyTarget = ref<{
  section_character_id: number
  script_id: number
  expected_outfit_variant_id: number | null
} | null>(null)
const outfitApplyConflict = ref<string | null>(null)
const outfitAdvancedPanels = ref<string[]>([])
const outfitInitialSnapshot = ref('')
const outfitForm = reactive({
  character_id: null as number | null,
  key: '',
  name: '',
  garment_components: '',
  layer_order: '',
  colors: '',
  materials: '',
  patterns: '',
  accessories: '',
  trigger_tokens: '',
})

// 固定场景创建/编辑弹窗（与 ReferenceLibrary 共享 ProjectSceneDialog）
const sceneDialogVisible = ref(false)
const editingScene = ref<ProjectScene | null>(null)

// 固定物品创建/编辑弹窗
const propDialogVisible = ref(false)
const editingPropId = ref<number | null>(null)
const propInitialSnapshot = ref('')
const propForm = reactive({
  name: '',
  description: '',
})

// 详情查看抽屉
const detailDrawerVisible = ref(false)
const detailTarget = ref<{
  kind: 'outfit' | 'scene' | 'prop'
  title: string
  value: OutfitVariant | ProjectScene | ProjectProp
} | null>(null)

let loadToken = 0

const activeCharacters = computed(() => characters.value.filter((c) => c.status !== 'archived'))
const referenceCharacters = computed(() =>
  activeCharacters.value.map((c) => ({ id: c.id, label: c.name })),
)

const activeScenes = computed(() => scenes.value.filter((s) => s.status !== 'archived'))
const draftScenes = computed(() => scenes.value.filter((s) => s.status === 'draft'))
const archivedScenesCount = computed(() => scenes.value.length - activeScenes.value.length)
const visibleScenes = computed(() => (showArchivedScenes.value ? scenes.value : activeScenes.value))

const activeProps = computed(() => propsList.value.filter((p) => p.status !== 'archived'))
const draftProps = computed(() => propsList.value.filter((p) => p.status === 'draft'))
const archivedPropsCount = computed(() => propsList.value.length - activeProps.value.length)
const visibleProps = computed(() => (showArchivedProps.value ? propsList.value : activeProps.value))

const outfitLookups = computed(() =>
  buildOutfitBindingLookups(sectionCharacters.value, outfits.value),
)

const draftOutfits = computed(() => outfits.value.filter((o) => o.status === 'draft'))
const approvedOutfitsCount = computed(
  () => outfits.value.filter((o) => o.status === 'approved').length,
)
const archivedOutfitsCount = computed(
  () => outfits.value.filter((o) => o.status === 'archived').length,
)

// 预计算每个角色的可见服装列表，避免模板 v-for 内重复过滤。
const outfitsByCharacterId = computed(() => {
  const map = new Map<number, OutfitVariant[]>()
  for (const outfit of outfits.value) {
    if (!showArchivedOutfits.value && outfit.status === 'archived') continue
    const list = map.get(outfit.character_id)
    if (list) list.push(outfit)
    else map.set(outfit.character_id, [outfit])
  }
  return map
})

const characterNameById = computed(() => new Map(characters.value.map((c) => [c.id, c.name])))
const scriptTitleById = computed(() => new Map(scripts.value.map((s) => [s.id, s.title])))

const outfitApplyContextLabel = computed(() => {
  const target = outfitApplyTarget.value
  if (!target) return ''
  const sectionChar = sectionCharacters.value.find((sc) => sc.id === target.section_character_id)
  if (sectionChar) {
    return sectionChar.section_no !== null
      ? `${formatSectionLabel(sectionChar.section_no)} · ${sectionChar.name}`
      : sectionChar.name
  }
  const fallbackName =
    outfitForm.character_id !== null
      ? characterNameById.value.get(outfitForm.character_id) || `#${outfitForm.character_id}`
      : `#${target.section_character_id}`
  return fallbackName
})

const snapshotOutfitForm = () =>
  JSON.stringify({
    character_id: outfitForm.character_id,
    key: outfitForm.key,
    name: outfitForm.name,
    garment_components: outfitForm.garment_components,
    layer_order: outfitForm.layer_order,
    colors: outfitForm.colors,
    materials: outfitForm.materials,
    patterns: outfitForm.patterns,
    accessories: outfitForm.accessories,
    trigger_tokens: outfitForm.trigger_tokens,
  })

const outfitDialogDirty = computed(
  () => outfitDialogVisible.value && snapshotOutfitForm() !== outfitInitialSnapshot.value,
)

const snapshotPropForm = () =>
  JSON.stringify({
    name: propForm.name,
    description: propForm.description,
  })

const propDialogDirty = computed(
  () => propDialogVisible.value && snapshotPropForm() !== propInitialSnapshot.value,
)

const modalUnsavedGuard = useUnsavedGuard({
  isDirty: () => outfitDialogDirty.value || propDialogDirty.value,
})

const nextWorkspaceTo = computed<RouteLocationRaw | null>(() => {
  if (selectedProjectId.value === null || selectedScriptId.value === null) return null
  return {
    path: '/image-specs',
    query: {
      project_id: String(selectedProjectId.value),
      script_id: String(selectedScriptId.value),
    },
  }
})

const scrollToSection = (section: ScrollTargetSection) => {
  if (activeTab.value !== 'settings') {
    setTab('settings')
  }
  if (typeof document === 'undefined') return
  const target = document.getElementById(`visual-section-${section}`)
  if (!target) return
  const reduced =
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  target.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'start' })
}

// 顶部阶段状态条：汇总服装/场景/道具确认状态与参考素材库就绪情况。
const stageStatusItems = computed<StageStatusItem[]>(() => {
  const unboundSectionBindings = unboundSectionCount.value

  const draftScenes = activeScenes.value.filter((s) => s.status === 'draft').length
  const approvedScenes = activeScenes.value.filter((s) => s.status === 'approved').length
  const draftProps = activeProps.value.filter((p) => p.status === 'draft').length
  const approvedProps = activeProps.value.filter((p) => p.status === 'approved').length

  const approvedAssets = assets.value.filter((a) => a.status === 'approved')
  const draftAssetsCount = assets.value.filter((a) => a.status === 'draft').length
  const coveredCharIds = new Set(
    approvedAssets
      .filter((a) => a.entity_type === 'character' && a.character_id !== null)
      .map((a) => a.character_id!),
  )
  const coveredCharsCount = activeCharacters.value.filter((c) => coveredCharIds.has(c.id)).length

  let outfitsStatus: StageStatusItem['status'] = 'ready'
  let outfitsDetail = t('visualSettings.readiness.outfitsReady', {
    approved: approvedOutfitsCount.value,
  })
  let outfitsAction: () => void = () => scrollToSection('characters')
  if (activeCharacters.value.length === 0) {
    outfitsStatus = 'blocked'
    outfitsDetail = t('visualSettings.noCharacters')
  } else if (draftOutfits.value.length > 0 && unboundSectionBindings > 0) {
    outfitsStatus = 'pending'
    outfitsDetail = t('visualSettings.readiness.outfitsPending', {
      drafts: draftOutfits.value.length,
      unbound: unboundSectionBindings,
    })
    outfitsAction = () => scrollToSection('characters')
  } else if (draftOutfits.value.length > 0) {
    outfitsStatus = 'pending'
    outfitsDetail = t(
      'visualSettings.readiness.outfitsDraftOnly',
      { count: draftOutfits.value.length },
      draftOutfits.value.length,
    )
    outfitsAction = () => scrollToSection('characters')
  } else if (unboundSectionBindings > 0) {
    outfitsStatus = 'pending'
    outfitsDetail = t(
      'visualSettings.readiness.outfitsUnboundOnly',
      { count: unboundSectionBindings },
      unboundSectionBindings,
    )
    outfitsAction = () => openBindingsDialog()
  }

  const scenesStatus: StageStatusItem['status'] =
    draftScenes > 0 ? 'pending' : approvedScenes > 0 ? 'ready' : 'notRequired'
  const scenesDetail =
    draftScenes > 0
      ? t('visualSettings.readiness.scenesPending', {
          drafts: draftScenes,
          approved: approvedScenes,
        })
      : approvedScenes > 0
        ? t('visualSettings.readiness.scenesReady', { approved: approvedScenes })
        : t('visualSettings.readiness.scenesOptional')

  const propsStatus: StageStatusItem['status'] =
    draftProps > 0 ? 'pending' : approvedProps > 0 ? 'ready' : 'notRequired'
  const propsDetail =
    draftProps > 0
      ? t('visualSettings.readiness.propsPending', {
          drafts: draftProps,
          approved: approvedProps,
        })
      : approvedProps > 0
        ? t('visualSettings.readiness.propsReady', { approved: approvedProps })
        : t('visualSettings.readiness.propsOptional')

  const allCharsHaveRefs =
    activeCharacters.value.length === 0 || coveredCharsCount >= activeCharacters.value.length
  const referencesStatus: StageStatusItem['status'] =
    draftAssetsCount > 0
      ? 'pending'
      : approvedAssets.length > 0 && allCharsHaveRefs
        ? 'ready'
        : 'notRequired'
  const referencesDetail =
    draftAssetsCount > 0
      ? t('visualSettings.readiness.referencesPending', {
          approved: approvedAssets.length,
          drafts: draftAssetsCount,
        })
      : approvedAssets.length > 0
        ? t('visualSettings.readiness.referencesReady', {
            approved: approvedAssets.length,
            completed: coveredCharsCount,
            total: activeCharacters.value.length,
          })
        : t('visualSettings.readiness.referencesOptional')

  return [
    {
      key: 'outfits',
      label: t('visualSettings.readiness.outfitsLabel'),
      detail: outfitsDetail,
      status: outfitsStatus,
      actionLabel:
        outfitsStatus === 'pending'
          ? t('visualSettings.readiness.review')
          : t('visualSettings.readiness.open'),
      onAction: outfitsAction,
    },
    {
      key: 'scenes',
      label: t('visualSettings.readiness.scenesLabel'),
      detail: scenesDetail,
      status: scenesStatus,
      actionLabel:
        scenesStatus === 'pending'
          ? t('visualSettings.readiness.review')
          : t('visualSettings.readiness.open'),
      onAction: () => scrollToSection('scenes'),
    },
    {
      key: 'props',
      label: t('visualSettings.readiness.propsLabel'),
      detail: propsDetail,
      status: propsStatus,
      actionLabel:
        propsStatus === 'pending'
          ? t('visualSettings.readiness.review')
          : t('visualSettings.readiness.open'),
      onAction: () => scrollToSection('props'),
    },
    {
      key: 'references',
      label: t('visualSettings.readiness.references'),
      detail: referencesDetail,
      status: referencesStatus,
      actionLabel: t('visualSettings.readiness.open'),
      onAction: () => setTab('references'),
    },
  ]
})

const setTab = (tab: VisualSettingsTab) => {
  activeTab.value = tab
  const nextQuery: LocationQueryRaw = { ...route.query, tab }
  if (route.query.tab !== tab) {
    void router.replace({ query: nextQuery })
  }
}

const openOwnerInReferences = (kind: 'character' | 'scene' | 'prop', id: number) => {
  const nextQuery: LocationQueryRaw = {
    project_id: selectedProjectId.value ? String(selectedProjectId.value) : undefined,
    script_id: selectedScriptId.value ? String(selectedScriptId.value) : undefined,
    tab: 'references',
    reference_category: kind,
    ...(kind === 'character' ? { character_id: String(id) } : {}),
    ...(kind === 'scene' ? { scene_id: String(id) } : {}),
    ...(kind === 'prop' ? { prop_id: String(id) } : {}),
  }
  activeTab.value = 'references'
  void router.replace({ query: nextQuery })
}

let scriptBindingsLoadToken = 0

const loadScriptBindings = async (scriptId: number | null) => {
  const token = ++scriptBindingsLoadToken
  const projectId = selectedProjectId.value
  if (scriptId === null) {
    scriptSections.value = []
    sectionCharacters.value = []
    return
  }
  if (isOutsideDrawingScope(projectId, scriptId)) {
    return
  }
  try {
    const [items, secItems] = await Promise.all([
      listScriptCharacters(scriptId),
      listScriptSections(scriptId).catch(() => [] as ScriptSection[]),
    ])
    if (
      token !== scriptBindingsLoadToken ||
      selectedScriptId.value !== scriptId ||
      selectedProjectId.value !== projectId
    ) {
      return
    }
    sectionCharacters.value = items
    scriptSections.value = secItems
  } catch {
    if (
      token !== scriptBindingsLoadToken ||
      selectedScriptId.value !== scriptId ||
      selectedProjectId.value !== projectId
    ) {
      return
    }
    scriptSections.value = []
    sectionCharacters.value = []
  }
}

const loadProjectData = async () => {
  const projectId = selectedProjectId.value
  const token = ++loadToken
  if (projectId === null) {
    characters.value = []
    scenes.value = []
    propsList.value = []
    outfits.value = []
    assets.value = []
    scripts.value = []
    selectedScriptId.value = null
    scriptSections.value = []
    sectionCharacters.value = []
    return
  }
  if (isOutsideDrawingScope(projectId)) {
    return
  }

  loading.value = true
  try {
    const [charItems, sceneItems, propItems, outfitItems, assetItems, toolItems, scriptItems] =
      await Promise.all([
        listProjectCharacters(projectId, { includeArchived: true }),
        listProjectScenes(projectId, { includeArchived: true }),
        listProjectProps(projectId, { includeArchived: true }),
        listOutfits(projectId),
        listVisualAssets(projectId),
        listImageGenerationTools(),
        listProjectScripts(projectId),
      ])
    if (token !== loadToken || projectId !== selectedProjectId.value) return
    characters.value = charItems
    scenes.value = sceneItems
    propsList.value = propItems
    outfits.value = outfitItems
    assets.value = assetItems
    tools.value = toolItems
    scripts.value = scriptItems

    const routeScriptId = positiveId(route.query.script_id)
    const rememberedScriptId = projectContext.getLastScriptId(projectId)
    const targetScriptId =
      scriptItems.find((s) => s.id === routeScriptId)?.id ??
      scriptItems.find((s) => s.id === rememberedScriptId)?.id ??
      scriptItems[0]?.id ??
      null
    selectedScriptId.value = targetScriptId
    if (targetScriptId !== null) {
      projectContext.setLastScriptId(projectId, targetScriptId)
    }
    await loadScriptBindings(targetScriptId)
  } catch (error) {
    if (token === loadToken && !isAbortError(error)) {
      ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.load')))
    }
  } finally {
    if (token === loadToken) loading.value = false
  }
}

const handleSelectScript = async (scriptId: number | null) => {
  const normalized = scriptId ?? null
  selectedScriptId.value = normalized
  if (selectedProjectId.value !== null && normalized !== null) {
    projectContext.setLastScriptId(selectedProjectId.value, normalized)
  }
  const nextScriptParam = normalized !== null ? String(normalized) : undefined
  const currentScriptParam = Array.isArray(route.query.script_id)
    ? route.query.script_id[0]
    : route.query.script_id
  if ((currentScriptParam ?? undefined) !== nextScriptParam) {
    const nextQuery: LocationQueryRaw = {
      ...route.query,
      script_id: nextScriptParam,
    }
    void router.replace({ query: nextQuery })
  }
  await loadScriptBindings(normalized)
}

const formatOutfitBindingSummary = (bindings: OutfitUsageBinding[]): string => {
  return bindings
    .map((binding) => {
      if (binding.name) return binding.name
      const scriptLabel =
        binding.script_id !== undefined
          ? scriptTitleById.value.get(binding.script_id) || `#${binding.script_id}`
          : ''
      const sectionLabel =
        binding.section_no !== undefined
          ? binding.script_id === selectedScriptId.value
            ? formatSectionLabel(binding.section_no)
            : t('workbench.section', { n: binding.section_no })
          : ''
      const charLabel =
        binding.character_id !== undefined
          ? characterNameById.value.get(binding.character_id) || `#${binding.character_id}`
          : ''
      return [scriptLabel, sectionLabel, charLabel].filter(Boolean).join(' · ') || `#${binding.id}`
    })
    .join(listSeparator.value)
}

const formatSceneUsageScripts = (usageScripts: SceneUsageScript[]): string =>
  usageScripts
    .map((entry) => {
      const sections = entry.section_nos
        .map((no) => t('workbench.section', { n: no }))
        .join(listSeparator.value)
      return sections ? `${entry.title} (${sections})` : entry.title
    })
    .join(listSeparator.value)

const confirmDiscardDialog = async (dirty: boolean): Promise<boolean> => {
  if (savingModal.value) return false
  if (!dirty) return true
  return modalUnsavedGuard.confirmDiscard()
}

const editAppearance = (character: ProjectCharacter) => {
  editingAppearanceChar.value = character
  appearanceFormText.value = character.appearance
  appearanceDialogVisible.value = true
}

const submitAppearance = async () => {
  const character = editingAppearanceChar.value
  const trimmed = appearanceFormText.value.trim()
  if (!character || !trimmed || trimmed.length > 4000 || savingAppearance.value) return
  savingAppearance.value = true
  try {
    const next = await saveDrawingAppearance(character.id, trimmed, character.updated_at)
    characters.value = characters.value.map((row) => (row.id === next.id ? next : row))
    appearanceDialogVisible.value = false
    ElMessage.success(t('visualSettings.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  } finally {
    savingAppearance.value = false
  }
}
// 角色视觉类型
const handleVisualTypeChange = async (characterId: number, visualType: CharacterVisualType) => {
  try {
    await updateCharacterVisualType(characterId, visualType)
    characters.value = characters.value.map((c) =>
      c.id === characterId ? { ...c, visual_type: visualType } : c,
    )
    ElMessage.success(t('visualSettings.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

// 服装造型 CRUD & 审批 & 绑定
const openCreateOutfit = (
  characterId: number | null = null,
  applyTo: typeof outfitApplyTarget.value = null,
  copyFrom?: OutfitVariant,
) => {
  outfitApplyTarget.value = applyTo
  outfitApplyConflict.value = null
  outfitForm.character_id =
    copyFrom?.character_id ?? characterId ?? activeCharacters.value[0]?.id ?? null
  outfitForm.key = copyFrom?.key ?? ''
  outfitForm.name = copyFrom?.name ?? ''
  outfitForm.garment_components = copyFrom ? formatArrayText(copyFrom.garment_components) : ''
  outfitForm.layer_order = copyFrom ? formatArrayText(copyFrom.layer_order) : ''
  outfitForm.colors = copyFrom ? formatArrayText(copyFrom.colors) : ''
  outfitForm.materials = copyFrom ? formatArrayText(copyFrom.materials) : ''
  outfitForm.patterns = copyFrom ? formatArrayText(copyFrom.patterns) : ''
  outfitForm.accessories = copyFrom ? formatArrayText(copyFrom.accessories) : ''
  outfitForm.trigger_tokens = copyFrom ? formatArrayText(copyFrom.trigger_tokens) : ''
  const hasAdvancedValues = Boolean(
    outfitForm.layer_order || outfitForm.patterns || outfitForm.trigger_tokens || outfitForm.key,
  )
  outfitAdvancedPanels.value = hasAdvancedValues ? ['advanced'] : []
  outfitInitialSnapshot.value = snapshotOutfitForm()
  outfitDialogVisible.value = true
}

const handleOutfitDialogBeforeClose = async (done: () => void) => {
  if (await confirmDiscardDialog(outfitDialogDirty.value)) {
    outfitApplyConflict.value = null
    done()
  }
}

const requestCloseOutfitDialog = async () => {
  if (await confirmDiscardDialog(outfitDialogDirty.value)) {
    outfitApplyConflict.value = null
    outfitDialogVisible.value = false
  }
}

const submitOutfit = async (mode?: 'apply' | 'draft') => {
  const projectId = selectedProjectId.value
  if (
    projectId === null ||
    outfitForm.character_id === null ||
    !outfitForm.name.trim() ||
    savingModal.value
  ) {
    return
  }
  const shouldApply = mode
    ? mode === 'apply' && outfitApplyTarget.value !== null
    : outfitApplyTarget.value !== null
  savingModal.value = true
  outfitApplyConflict.value = null
  try {
    const key =
      outfitForm.key.trim() ||
      outfitForm.name
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9\u4e00-\u9fa5]+/g, '_')
        .slice(0, 60) ||
      `outfit_${Date.now()}`
    await createOutfit(projectId, {
      character_id: outfitForm.character_id,
      key,
      name: outfitForm.name.trim(),
      garment_components: splitCommaValues(outfitForm.garment_components),
      layer_order: splitCommaValues(outfitForm.layer_order),
      colors: splitCommaValues(outfitForm.colors),
      materials: splitCommaValues(outfitForm.materials),
      patterns: splitCommaValues(outfitForm.patterns),
      accessories: splitCommaValues(outfitForm.accessories),
      trigger_tokens: splitCommaValues(outfitForm.trigger_tokens),
      ...(shouldApply && outfitApplyTarget.value ? { apply_to: outfitApplyTarget.value } : {}),
    })
    outfitDialogVisible.value = false
    await loadProjectData()
    ElMessage.success(shouldApply ? t('visualSettings.details.applied') : t('visualSettings.saved'))
  } catch (error) {
    const isApplyConflict =
      shouldApply &&
      error instanceof ApiError &&
      (error.status === 409 ||
        error.code === 'visual.configuration_binding_changed' ||
        error.code === 'visual.configuration_apply_target_invalid')
    if (isApplyConflict) {
      const conflictMessage = apiErrorMessage(error, t, t('visualSettings.errors.applyConflict'))
      outfitApplyConflict.value = conflictMessage
      ElMessage.warning(conflictMessage)
    } else {
      ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
    }
  } finally {
    savingModal.value = false
  }
}

const handleApproveOutfit = async (outfitId: number) => {
  approvingOutfitId.value = outfitId
  try {
    await setOutfitStatus(outfitId, 'approved')
    const outfit = outfits.value.find((o) => o.id === outfitId)
    if (outfit) {
      const autoTarget = resolveAutoApplyCharacterForDraftOutfit(
        outfit,
        sectionCharacters.value,
        outfitLookups.value.outfitById,
      )
      if (autoTarget) {
        await assignOutfitVariant(autoTarget.id, outfit.id).catch(() => undefined)
      }
    }
    await loadProjectData()
    ElMessage.success(t('visualSettings.approved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  } finally {
    approvingOutfitId.value = null
  }
}

const handleApproveAllDraftOutfits = async () => {
  const targets = [...draftOutfits.value]
  if (targets.length === 0 || approvingAllDrafts.value) return
  try {
    await ElMessageBox.confirm(
      t('visualSettings.review.approveAllConfirm', { count: targets.length }, targets.length),
      t('visualSettings.review.approveAll'),
      { type: 'info' },
    )
  } catch {
    return
  }
  approvingAllDrafts.value = true
  let approvedCount = 0
  let firstError: unknown = null
  // 在本轮批量确认中维护本地快照，确保同角色多条草稿不会互相覆盖自动绑定。
  const localOutfits = new Map(outfits.value.map((item) => [item.id, { ...item }]))
  const localSectionChars = sectionCharacters.value.map((sc) => ({ ...sc }))
  try {
    for (const outfit of targets) {
      try {
        await setOutfitStatus(outfit.id, 'approved')
        approvedCount += 1
        const cached = localOutfits.get(outfit.id)
        if (cached) cached.status = 'approved'
        const autoTarget = resolveAutoApplyCharacterForDraftOutfit(
          outfit,
          localSectionChars,
          localOutfits,
        )
        if (autoTarget) {
          await assignOutfitVariant(autoTarget.id, outfit.id).catch(() => undefined)
          autoTarget.outfit_variant_id = outfit.id
        }
      } catch (error) {
        if (!firstError) firstError = error
      }
    }
    await loadProjectData()
    if (approvedCount > 0) {
      ElMessage.success(
        t('visualSettings.review.approvedCount', { count: approvedCount }, approvedCount),
      )
    }
    if (firstError) {
      ElMessage.error(apiErrorMessage(firstError, t, t('visualSettings.errors.save')))
    }
  } finally {
    approvingAllDrafts.value = false
  }
}

const handleArchiveOutfit = async (target: OutfitVariant | number) => {
  const outfitId = typeof target === 'number' ? target : target.id
  const outfit = typeof target === 'number' ? outfits.value.find((o) => o.id === outfitId) : target
  const outfitName = outfit?.name ?? `#${outfitId}`
  let impact = t('visualSettings.review.noBindings')
  try {
    const usage = await getOutfitUsage(outfitId)
    if (usage.binding_count > 0) {
      impact = t(
        'visualSettings.review.archiveBindings',
        {
          count: usage.binding_count,
          names: formatOutfitBindingSummary(usage.bindings),
        },
        usage.binding_count,
      )
    }
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.load')))
    return
  }

  try {
    await ElMessageBox.confirm(
      t('visualSettings.review.archiveConfirm', { name: outfitName, impact }),
      t('visualSettings.review.archive'),
      { type: 'warning' },
    )
  } catch {
    return
  }

  try {
    await setOutfitStatus(outfitId, 'archived')
    await loadProjectData()
    ElMessage.success(t('visualSettings.review.archiveSuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

const handleRestoreOutfit = async (outfit: OutfitVariant) => {
  try {
    await setOutfitStatus(outfit.id, 'approved')
    await loadProjectData()
    ElMessage.success(t('visualSettings.restored'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

const handleDeleteOutfit = async (outfit: OutfitVariant) => {
  let impact = t('visualSettings.review.noBindings')
  try {
    const usage = await getOutfitUsage(outfit.id)
    if (usage.binding_count > 0) {
      impact = t(
        'visualSettings.review.deleteBindings',
        {
          count: usage.binding_count,
          names: formatOutfitBindingSummary(usage.bindings),
        },
        usage.binding_count,
      )
    }
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.load')))
    return
  }
  try {
    await ElMessageBox.confirm(
      t('visualSettings.review.deleteConfirm', { name: outfit.name, impact }),
      t('visualSettings.deleteTitle'),
      { type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await deleteOutfitDraft(outfit.id)
    await loadProjectData()
    ElMessage.success(t('visualSettings.deleted'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

const handleAssignOutfit = async (sectionCharacterId: number, outfitId: number | null) => {
  try {
    await assignOutfitVariant(sectionCharacterId, outfitId)
    sectionCharacters.value = sectionCharacters.value.map((sc) =>
      sc.id === sectionCharacterId ? { ...sc, outfit_variant_id: outfitId } : sc,
    )
    ElMessage.success(t('visualSettings.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

// 项目固定场景 CRUD
const openSceneDialog = (scene?: ProjectScene) => {
  editingScene.value = scene ?? null
  sceneDialogVisible.value = true
}

const submitScene = async (payload: ProjectSceneFormPayload) => {
  const projectId = selectedProjectId.value
  if (projectId === null || savingModal.value) return
  savingModal.value = true
  try {
    if (editingScene.value === null) {
      await createProjectScene(projectId, payload)
    } else {
      await updateProjectScene(editingScene.value.id, payload)
    }
    sceneDialogVisible.value = false
    await loadProjectData()
    ElMessage.success(t('visualSettings.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  } finally {
    savingModal.value = false
  }
}

const handleSceneStatus = async (
  scene: ProjectScene,
  status: 'draft' | 'approved' | 'archived',
) => {
  if (status === 'archived') {
    let impact = t('visualSettings.scenes.archiveImpactNone')
    try {
      const usage = await getSceneUsage(scene.id)
      if (usage.binding_count > 0) {
        impact = t('visualSettings.scenes.archiveImpactScripts', {
          count: usage.binding_count,
          scripts: formatSceneUsageScripts(usage.scripts),
          assets: usage.asset_count,
        })
      } else if (usage.asset_count > 0) {
        impact = t('visualSettings.scenes.archiveImpactAssets', {
          assets: usage.asset_count,
        })
      }
    } catch (error) {
      ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.load')))
      return
    }
    try {
      await ElMessageBox.confirm(
        t('visualSettings.scenes.archiveConfirm', { name: scene.name, impact }),
        t('visualSettings.scenes.archiveTitle'),
        { type: 'warning' },
      )
    } catch {
      return
    }
  }
  const wasArchived = scene.status === 'archived'
  try {
    await setProjectSceneStatus(scene.id, status)
    await loadProjectData()
    if (status === 'archived') {
      ElMessage.success(t('visualSettings.review.archiveSuccess'))
    } else if (wasArchived && status === 'approved') {
      ElMessage.success(t('visualSettings.restored'))
    } else if (status === 'approved') {
      ElMessage.success(t('visualSettings.approved'))
    }
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

const handleApproveAllDraftScenes = async () => {
  const targets = [...draftScenes.value]
  if (targets.length === 0 || approvingAllDraftScenes.value) return
  try {
    await ElMessageBox.confirm(
      t('visualSettings.review.approveAllConfirm', { count: targets.length }, targets.length),
      t('visualSettings.review.approveAll'),
      { type: 'info' },
    )
  } catch {
    return
  }
  approvingAllDraftScenes.value = true
  let approvedCount = 0
  let firstError: unknown = null
  try {
    for (const scene of targets) {
      try {
        await setProjectSceneStatus(scene.id, 'approved')
        approvedCount += 1
      } catch (error) {
        if (!firstError) firstError = error
      }
    }
    await loadProjectData()
    if (approvedCount > 0) {
      ElMessage.success(
        t('visualSettings.review.approvedCount', { count: approvedCount }, approvedCount),
      )
    }
    if (firstError) {
      ElMessage.error(apiErrorMessage(firstError, t, t('visualSettings.errors.save')))
    }
  } finally {
    approvingAllDraftScenes.value = false
  }
}

const handleDeleteScene = async (scene: ProjectScene) => {
  let usage: { binding_count: number; asset_count: number; scripts: SceneUsageScript[] }
  try {
    usage = await getSceneUsage(scene.id)
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.load')))
    return
  }

  if (usage.binding_count > 0) {
    try {
      await ElMessageBox.confirm(
        t('visualSettings.scenes.deleteBlockedConfirm', {
          name: scene.name,
          count: usage.binding_count,
          scripts: formatSceneUsageScripts(usage.scripts),
        }),
        t('visualSettings.deleteTitle'),
        {
          type: 'warning',
          confirmButtonText: t('visualSettings.scenes.archiveInstead'),
          cancelButtonText: t('projects.cancel'),
        },
      )
    } catch {
      return
    }
    try {
      await setProjectSceneStatus(scene.id, 'archived')
      await loadProjectData()
      ElMessage.success(t('visualSettings.review.archiveSuccess'))
    } catch (error) {
      ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
    }
    return
  }

  const confirmText =
    usage.asset_count > 0
      ? t('visualSettings.scenes.deleteConfirmWithAssets', {
          name: scene.name,
          assets: usage.asset_count,
        })
      : t('visualSettings.deleteConfirm', { name: scene.name })

  try {
    await ElMessageBox.confirm(confirmText, t('visualSettings.deleteTitle'), { type: 'warning' })
  } catch {
    return
  }

  try {
    await deleteProjectScene(scene.id)
    await loadProjectData()
    ElMessage.success(t('visualSettings.deleted'))
  } catch (error) {
    if (
      error instanceof ApiError &&
      (error.status === 409 || error.code === 'visual.scene_in_use')
    ) {
      try {
        await ElMessageBox.confirm(
          apiErrorMessage(error, t, t('visualSettings.errors.save')),
          t('visualSettings.scenes.archiveTitle'),
          {
            type: 'warning',
            confirmButtonText: t('visualSettings.scenes.archiveInstead'),
            cancelButtonText: t('projects.cancel'),
          },
        )
        await setProjectSceneStatus(scene.id, 'archived')
        await loadProjectData()
        ElMessage.success(t('visualSettings.review.archiveSuccess'))
      } catch {
        // 用户取消归档或归档失败不再重复弹出
      }
      return
    }
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

// 项目固定物品 CRUD
const openPropDialog = (prop?: ProjectProp) => {
  editingPropId.value = prop?.id ?? null
  propForm.name = prop?.name ?? ''
  propForm.description = prop?.description ?? ''
  propInitialSnapshot.value = snapshotPropForm()
  propDialogVisible.value = true
}

const handlePropDialogBeforeClose = async (done: () => void) => {
  if (await confirmDiscardDialog(propDialogDirty.value)) {
    done()
  }
}

const requestClosePropDialog = async () => {
  if (await confirmDiscardDialog(propDialogDirty.value)) {
    propDialogVisible.value = false
  }
}

const submitProp = async () => {
  const projectId = selectedProjectId.value
  if (projectId === null || !propForm.name.trim() || savingModal.value) return
  savingModal.value = true
  try {
    const payload = {
      name: propForm.name.trim(),
      description: propForm.description.trim(),
    }
    if (editingPropId.value === null) {
      await createProjectProp(projectId, payload)
    } else {
      await updateProjectProp(editingPropId.value, payload)
    }
    propDialogVisible.value = false
    await loadProjectData()
    ElMessage.success(t('visualSettings.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  } finally {
    savingModal.value = false
  }
}

const handlePropStatus = async (prop: ProjectProp, status: 'draft' | 'approved' | 'archived') => {
  if (status === 'archived') {
    let impact = t('visualSettings.props.archiveImpactNone')
    try {
      const usage = await getPropUsage(prop.id)
      if (usage.asset_count > 0 || usage.task_count > 0) {
        impact = t('visualSettings.props.archiveImpactRefs', {
          assets: usage.asset_count,
          tasks: usage.task_count,
        })
      }
    } catch (error) {
      ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.load')))
      return
    }
    try {
      await ElMessageBox.confirm(
        t('visualSettings.props.archiveConfirm', { name: prop.name, impact }),
        t('visualSettings.props.archiveTitle'),
        { type: 'warning' },
      )
    } catch {
      return
    }
  }
  const wasArchived = prop.status === 'archived'
  try {
    await setProjectPropStatus(prop.id, status)
    await loadProjectData()
    if (status === 'archived') {
      ElMessage.success(t('visualSettings.review.archiveSuccess'))
    } else if (wasArchived && status === 'approved') {
      ElMessage.success(t('visualSettings.restored'))
    } else if (status === 'approved') {
      ElMessage.success(t('visualSettings.approved'))
    }
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

const handleApproveAllDraftProps = async () => {
  const targets = [...draftProps.value]
  if (targets.length === 0 || approvingAllDraftProps.value) return
  try {
    await ElMessageBox.confirm(
      t('visualSettings.review.approveAllConfirm', { count: targets.length }, targets.length),
      t('visualSettings.review.approveAll'),
      { type: 'info' },
    )
  } catch {
    return
  }
  approvingAllDraftProps.value = true
  let approvedCount = 0
  let firstError: unknown = null
  try {
    for (const prop of targets) {
      try {
        await setProjectPropStatus(prop.id, 'approved')
        approvedCount += 1
      } catch (error) {
        if (!firstError) firstError = error
      }
    }
    await loadProjectData()
    if (approvedCount > 0) {
      ElMessage.success(
        t('visualSettings.review.approvedCount', { count: approvedCount }, approvedCount),
      )
    }
    if (firstError) {
      ElMessage.error(apiErrorMessage(firstError, t, t('visualSettings.errors.save')))
    }
  } finally {
    approvingAllDraftProps.value = false
  }
}

const handleDeleteProp = async (prop: ProjectProp) => {
  let usage: { asset_count: number; task_count: number }
  try {
    usage = await getPropUsage(prop.id)
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.load')))
    return
  }

  if (usage.asset_count > 0 || usage.task_count > 0) {
    try {
      await ElMessageBox.confirm(
        t('visualSettings.props.deleteBlockedConfirm', {
          name: prop.name,
          assets: usage.asset_count,
          tasks: usage.task_count,
        }),
        t('visualSettings.deleteTitle'),
        {
          type: 'warning',
          confirmButtonText: t('visualSettings.props.archiveInstead'),
          cancelButtonText: t('projects.cancel'),
        },
      )
    } catch {
      return
    }
    try {
      await setProjectPropStatus(prop.id, 'archived')
      await loadProjectData()
      ElMessage.success(t('visualSettings.review.archiveSuccess'))
    } catch (error) {
      ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
    }
    return
  }

  try {
    await ElMessageBox.confirm(
      t('visualSettings.deleteConfirm', { name: prop.name }),
      t('visualSettings.deleteTitle'),
      { type: 'warning' },
    )
  } catch {
    return
  }

  try {
    await deleteProjectProp(prop.id)
    await loadProjectData()
    ElMessage.success(t('visualSettings.deleted'))
  } catch (error) {
    if (
      error instanceof ApiError &&
      (error.status === 409 || error.code === 'visual.prop_in_use')
    ) {
      try {
        await ElMessageBox.confirm(
          t('visualSettings.props.inUseArchivePrompt'),
          t('visualSettings.props.archiveTitle'),
          {
            type: 'warning',
            confirmButtonText: t('visualSettings.props.archiveInstead'),
            cancelButtonText: t('projects.cancel'),
          },
        )
        await setProjectPropStatus(prop.id, 'archived')
        await loadProjectData()
        ElMessage.success(t('visualSettings.review.archiveSuccess'))
      } catch {
        // 用户取消归档时静默结束
      }
      return
    }
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.errors.save')))
  }
}

const openDetailDrawer = (
  kind: 'outfit' | 'scene' | 'prop',
  title: string,
  value: OutfitVariant | ProjectScene | ProjectProp,
) => {
  detailTarget.value = { kind, title, value }
  detailDrawerVisible.value = true
}

const handleReferenceTask = (task: ReferenceTask, scriptId: number | null) => {
  activityCenter.upsertActivity({
    id: `reference-image-${task.id}`,
    kind: 'referenceImage',
    label: task.subject_name || `#${task.id}`,
    status: normalizeActivityStatus(task.status),
    progress: taskProgressPercent(task.progress),
    route: `/visual-settings?project_id=${task.project_id}${scriptId ? `&script_id=${scriptId}` : ''}&tab=references&reference_task_id=${task.id}`,
    projectId: task.project_id,
    scriptId: scriptId ?? undefined,
    characterId: task.character_id ?? undefined,
    sceneId: task.scene_id ?? undefined,
    propId: task.prop_id ?? undefined,
    referenceTaskId: task.id,
    entityType: task.entity_type,
    updatedAt: task.updated_at,
  })
}

onMounted(async () => {
  await projectContext.refreshProjects().catch(() => undefined)
  await loadProjectData()
})

watch(selectedProjectId, (next, prev) => {
  if (next === prev) return
  void loadProjectData()
})

watch(
  () => route.query.tab,
  (raw) => {
    if (raw !== undefined) {
      activeTab.value = parseVisualSettingsTab(raw)
    }
  },
)

const coverFor = (id: number) =>
  assets.value.find(
    (a) => a.entity_type === 'character' && a.character_id === id && a.status === 'approved',
  )?.object_url
</script>

<template>
  <section class="visual-page" :aria-busy="loadingProjects || loading">
    <EmptyGuidance
      v-if="selectedProjectId === null"
      kind="missing-project"
      @action="projectManagerVisible = true"
    />

    <template v-else>
      <WorkspaceContextBar
        :aria-label="t('nav.visualSettings')"
        :next-label="nextWorkspaceTo ? t('visualSettings.openImageSpecs') : undefined"
        :next-to="nextWorkspaceTo"
      >
        <el-select
          v-if="scripts.length > 0"
          :model-value="selectedScriptId"
          clearable
          size="small"
          class="visual-page__script-select"
          :aria-label="t('visualSettings.scriptTask')"
          :placeholder="t('visualSettings.selectScriptOptional')"
          @change="handleSelectScript"
        >
          <el-option
            v-for="item in scripts"
            :key="item.id"
            :value="item.id"
            :label="`${item.title} (${item.total_pages}P)`"
          />
        </el-select>
        <DrawingVersionSelector />
        <StageStatusStrip :title="t('visualSettings.readiness.title')" :items="stageStatusItems" />
      </WorkspaceContextBar>

      <el-tabs
        :model-value="activeTab"
        class="visual-page__tabs workspace-tabs"
        @tab-change="(tab: string | number) => setTab(String(tab) as VisualSettingsTab)"
      >
        <!-- Tab 1: 造型与场景（位于参考素材库左侧） -->
        <el-tab-pane name="settings" :label="t('visualSettings.tabs.bindings')">
          <div class="visual-sections">
            <!-- 1. 项目角色与造型 -->
            <section id="visual-section-characters" class="visual-card sheet">
              <header class="visual-card__header">
                <div class="visual-card__title-group">
                  <h2>{{ t('visualSettings.charactersTitle') }}</h2>
                  <span v-if="activeCharacters.length > 0" class="count-pill tabular">
                    {{ activeCharacters.length }}
                  </span>
                </div>
                <div class="visual-card__header-actions">
                  <el-checkbox v-model="showArchivedOutfits" size="small">
                    {{
                      archivedOutfitsCount > 0
                        ? t('visualSettings.showArchivedCount', { count: archivedOutfitsCount })
                        : t('visualSettings.showArchived')
                    }}
                  </el-checkbox>
                  <el-button
                    v-if="selectedScriptId !== null && sectionCharacters.length > 0"
                    size="small"
                    plain
                    :icon="Switch"
                    @click="openBindingsDialog"
                  >
                    <span class="binding-btn-content">
                      <span
                        v-if="unboundSectionCount > 0"
                        class="binding-btn-dot"
                        aria-hidden="true"
                      />
                      <span>
                        {{
                          t('visualSettings.sectionBindingsButton', {
                            bound: boundSectionCount,
                            total: sectionCharacters.length,
                          })
                        }}
                      </span>
                    </span>
                  </el-button>
                  <el-button
                    size="small"
                    type="primary"
                    plain
                    :icon="Plus"
                    :disabled="activeCharacters.length === 0"
                    @click="openCreateOutfit()"
                  >
                    {{ t('visualSettings.addOutfit') }}
                  </el-button>
                </div>
              </header>

              <!-- 轻量待确认造型提示条：直接在角色卡内逐个确认或此处一键确认 -->
              <div
                v-if="draftOutfits.length > 0"
                class="draft-inline-bar"
                role="status"
                aria-live="polite"
              >
                <span class="draft-inline-bar__text">
                  {{
                    t(
                      'visualSettings.draftOutfitsInlineNotice',
                      { count: draftOutfits.length },
                      draftOutfits.length,
                    )
                  }}
                </span>
                <el-button
                  size="small"
                  type="success"
                  plain
                  :icon="Check"
                  :loading="approvingAllDrafts"
                  :disabled="approvingOutfitId !== null"
                  @click="handleApproveAllDraftOutfits"
                >
                  {{ t('visualSettings.review.approveAll') }}
                </el-button>
              </div>

              <el-empty
                v-if="activeCharacters.length === 0"
                :description="t('visualSettings.noCharacters')"
              />
              <div v-else class="entity-grid">
                <article v-for="char in activeCharacters" :key="char.id" class="entity-item">
                  <div class="entity-item__head">
                    <button
                      type="button"
                      class="workspace-portrait"
                      :aria-label="char.name + ' ' + t('workbench.references')"
                      @click="openOwnerInReferences('character', char.id)"
                    >
                      <img
                        v-if="coverFor(char.id)"
                        :src="thumbnailUrl(coverFor(char.id), 160)"
                        loading="lazy"
                        decoding="async"
                        :alt="char.name"
                      /><span v-else>{{ char.name.slice(0, 1) }}</span></button
                    ><strong>{{ char.name }}</strong>
                    <el-select
                      :model-value="char.visual_type"
                      size="small"
                      class="visual-type-select"
                      :aria-label="`${char.name} · ${t('visualSettings.visualType.label')}`"
                      @change="(val: CharacterVisualType) => handleVisualTypeChange(char.id, val)"
                    >
                      <el-option
                        value="stylized_human"
                        :label="t('visualSettings.visualType.stylized_human')"
                      />
                      <el-option
                        value="realistic_human"
                        :label="t('visualSettings.visualType.realistic_human')"
                      />
                      <el-option
                        value="non_human"
                        :label="t('visualSettings.visualType.non_human')"
                      />
                    </el-select>
                  </div>
                  <p class="entity-item__meta">
                    <span>{{ char.appearance }}</span>
                    <el-button
                      size="small"
                      link
                      type="primary"
                      class="entity-item__edit-appearance"
                      @click="editAppearance(char)"
                    >
                      {{ t('workbench.editAppearance') }}
                    </el-button>
                  </p>
                  <div class="outfit-chips">
                    <div
                      v-for="outfit in outfitsByCharacterId.get(char.id) ?? []"
                      :key="outfit.id"
                      class="outfit-chip"
                      :class="{
                        'is-archived': outfit.status === 'archived',
                        'is-draft': outfit.status === 'draft',
                      }"
                    >
                      <button
                        type="button"
                        class="outfit-chip__trigger"
                        :title="outfit.name"
                        @click="openDetailDrawer('outfit', outfit.name, outfit)"
                      >
                        <span class="outfit-chip__name">
                          {{ compactOutfitName(char.name, outfit.name) }}
                        </span>
                        <span class="outfit-chip__version tabular">v{{ outfit.version }}</span>
                      </button>
                      <div class="outfit-chip__actions">
                        <el-tag
                          size="small"
                          :type="
                            outfit.status === 'approved'
                              ? 'success'
                              : outfit.status === 'draft'
                                ? 'warning'
                                : 'info'
                          "
                          effect="plain"
                        >
                          {{ t(`visualSettings.status.${outfit.status}`) }}
                        </el-tag>
                        <template v-if="outfit.status === 'draft'">
                          <el-button
                            size="small"
                            type="success"
                            plain
                            :icon="Check"
                            :loading="approvingOutfitId === outfit.id"
                            :disabled="approvingAllDrafts"
                            @click="handleApproveOutfit(outfit.id)"
                          >
                            {{ t('visualSettings.approve') }}
                          </el-button>
                          <el-tooltip :content="t('visualSettings.review.delete')" placement="top">
                            <el-button
                              size="small"
                              text
                              type="danger"
                              :icon="Delete"
                              :aria-label="t('visualSettings.deleteNamed', { name: outfit.name })"
                              @click="handleDeleteOutfit(outfit)"
                            />
                          </el-tooltip>
                        </template>
                        <template v-else>
                          <el-button
                            size="small"
                            text
                            @click="openCreateOutfit(char.id, null, outfit)"
                          >
                            {{ t('visualSettings.copyOutfit') }}
                          </el-button>
                          <el-button
                            v-if="outfit.status === 'approved'"
                            size="small"
                            text
                            type="warning"
                            @click="handleArchiveOutfit(outfit)"
                          >
                            {{ t('visualSettings.archive') }}
                          </el-button>
                          <el-button
                            v-else
                            size="small"
                            text
                            type="primary"
                            :icon="RefreshLeft"
                            @click="handleRestoreOutfit(outfit)"
                          >
                            {{ t('visualSettings.restore') }}
                          </el-button>
                        </template>
                      </div>
                    </div>
                  </div>
                  <div class="entity-item__actions">
                    <el-button size="small" text :icon="Plus" @click="openCreateOutfit(char.id)">
                      {{ t('visualSettings.addOutfit') }}
                    </el-button>
                    <el-button
                      size="small"
                      text
                      type="primary"
                      :icon="Picture"
                      @click="openOwnerInReferences('character', char.id)"
                    >
                      {{ t('visualSettings.openReferences') }}
                    </el-button>
                  </div>
                </article>
              </div>
            </section>

            <!-- 2. 项目固定场景（统一 ProjectScene） -->
            <section id="visual-section-scenes" class="visual-card sheet">
              <header class="visual-card__header">
                <div class="visual-card__title-group">
                  <h2>{{ t('visualSettings.scenes.title') }}</h2>
                  <span v-if="activeScenes.length > 0" class="count-pill tabular">
                    {{ activeScenes.length }}
                  </span>
                </div>
                <div class="visual-card__header-actions">
                  <el-checkbox v-model="showArchivedScenes" size="small">
                    {{
                      archivedScenesCount > 0
                        ? t('visualSettings.showArchivedCount', { count: archivedScenesCount })
                        : t('visualSettings.showArchived')
                    }}
                  </el-checkbox>
                  <el-button
                    size="small"
                    type="primary"
                    plain
                    :icon="Plus"
                    @click="openSceneDialog()"
                  >
                    {{ t('visualSettings.scenes.addButton') }}
                  </el-button>
                </div>
              </header>
              <div
                v-if="draftScenes.length > 0"
                class="draft-inline-bar"
                role="status"
                aria-live="polite"
              >
                <span class="draft-inline-bar__text">
                  {{
                    t(
                      'visualSettings.draftScenesInlineNotice',
                      { count: draftScenes.length },
                      draftScenes.length,
                    )
                  }}
                </span>
                <el-button
                  size="small"
                  type="success"
                  plain
                  :icon="Check"
                  :loading="approvingAllDraftScenes"
                  @click="handleApproveAllDraftScenes"
                >
                  {{ t('visualSettings.review.approveAll') }}
                </el-button>
              </div>
              <el-empty
                v-if="visibleScenes.length === 0"
                :description="t('visualSettings.scenes.empty')"
              />
              <div v-else class="entity-grid">
                <article
                  v-for="scene in visibleScenes"
                  :key="scene.id"
                  class="entity-item"
                  :class="{ 'is-archived': scene.status === 'archived' }"
                >
                  <div class="entity-item__head">
                    <button
                      type="button"
                      class="entity-item__title-btn"
                      @click="openDetailDrawer('scene', scene.name, scene)"
                    >
                      {{ scene.name }}
                    </button>
                    <el-tag
                      size="small"
                      :type="
                        scene.status === 'approved'
                          ? 'success'
                          : scene.status === 'draft'
                            ? 'warning'
                            : 'info'
                      "
                      effect="plain"
                    >
                      {{ t(`visualSettings.status.${scene.status}`) }}
                    </el-tag>
                  </div>
                  <p class="entity-item__meta">
                    {{ scene.location_type ? `[${scene.location_type}] ` : '' }}
                    {{ scene.environment_details || '-' }}
                  </p>
                  <div class="entity-item__actions">
                    <el-button size="small" text :icon="EditPen" @click="openSceneDialog(scene)">
                      {{ t('visualSettings.edit') }}
                    </el-button>
                    <el-button
                      v-if="scene.status === 'draft'"
                      size="small"
                      text
                      type="success"
                      :icon="Check"
                      @click="handleSceneStatus(scene, 'approved')"
                    >
                      {{ t('visualSettings.approve') }}
                    </el-button>
                    <el-button
                      v-else-if="scene.status === 'approved'"
                      size="small"
                      text
                      type="warning"
                      @click="handleSceneStatus(scene, 'archived')"
                    >
                      {{ t('visualSettings.archive') }}
                    </el-button>
                    <el-button
                      v-else
                      size="small"
                      text
                      type="primary"
                      :icon="RefreshLeft"
                      @click="handleSceneStatus(scene, 'approved')"
                    >
                      {{ t('visualSettings.restore') }}
                    </el-button>
                    <el-button
                      size="small"
                      text
                      type="primary"
                      :icon="Picture"
                      @click="openOwnerInReferences('scene', scene.id)"
                    >
                      {{ t('visualSettings.openReferences') }}
                    </el-button>
                    <el-tooltip :content="t('visualSettings.deleteAction')" placement="top">
                      <el-button
                        size="small"
                        text
                        type="danger"
                        :icon="Delete"
                        :aria-label="t('visualSettings.deleteNamed', { name: scene.name })"
                        @click="handleDeleteScene(scene)"
                      />
                    </el-tooltip>
                  </div>
                </article>
              </div>
            </section>

            <!-- 5. 项目固定物品（ProjectProp） -->
            <section id="visual-section-props" class="visual-card sheet">
              <header class="visual-card__header">
                <div class="visual-card__title-group">
                  <h2>{{ t('visualSettings.props.title') }}</h2>
                  <span v-if="activeProps.length > 0" class="count-pill tabular">
                    {{ activeProps.length }}
                  </span>
                </div>
                <div class="visual-card__header-actions">
                  <el-checkbox v-model="showArchivedProps" size="small">
                    {{
                      archivedPropsCount > 0
                        ? t('visualSettings.showArchivedCount', { count: archivedPropsCount })
                        : t('visualSettings.showArchived')
                    }}
                  </el-checkbox>
                  <el-button
                    size="small"
                    type="primary"
                    plain
                    :icon="Plus"
                    @click="openPropDialog()"
                  >
                    {{ t('visualSettings.props.addButton') }}
                  </el-button>
                </div>
              </header>
              <div
                v-if="draftProps.length > 0"
                class="draft-inline-bar"
                role="status"
                aria-live="polite"
              >
                <span class="draft-inline-bar__text">
                  {{
                    t(
                      'visualSettings.draftPropsInlineNotice',
                      { count: draftProps.length },
                      draftProps.length,
                    )
                  }}
                </span>
                <el-button
                  size="small"
                  type="success"
                  plain
                  :icon="Check"
                  :loading="approvingAllDraftProps"
                  @click="handleApproveAllDraftProps"
                >
                  {{ t('visualSettings.review.approveAll') }}
                </el-button>
              </div>
              <el-empty
                v-if="visibleProps.length === 0"
                :description="t('visualSettings.props.empty')"
              />
              <div v-else class="entity-grid">
                <article
                  v-for="prop in visibleProps"
                  :key="prop.id"
                  class="entity-item"
                  :class="{ 'is-archived': prop.status === 'archived' }"
                >
                  <div class="entity-item__head">
                    <button
                      type="button"
                      class="entity-item__title-btn"
                      @click="openDetailDrawer('prop', prop.name, prop)"
                    >
                      {{ prop.name }}
                    </button>
                    <el-tag
                      size="small"
                      :type="
                        prop.status === 'approved'
                          ? 'success'
                          : prop.status === 'draft'
                            ? 'warning'
                            : 'info'
                      "
                      effect="plain"
                    >
                      {{ t(`visualSettings.status.${prop.status}`) }}
                    </el-tag>
                  </div>
                  <p class="entity-item__meta">{{ prop.description || '-' }}</p>
                  <div class="entity-item__actions">
                    <el-button size="small" text :icon="EditPen" @click="openPropDialog(prop)">
                      {{ t('visualSettings.edit') }}
                    </el-button>
                    <el-button
                      v-if="prop.status === 'draft'"
                      size="small"
                      text
                      type="success"
                      :icon="Check"
                      @click="handlePropStatus(prop, 'approved')"
                    >
                      {{ t('visualSettings.approve') }}
                    </el-button>
                    <el-button
                      v-else-if="prop.status === 'approved'"
                      size="small"
                      text
                      type="warning"
                      @click="handlePropStatus(prop, 'archived')"
                    >
                      {{ t('visualSettings.archive') }}
                    </el-button>
                    <el-button
                      v-else
                      size="small"
                      text
                      type="primary"
                      :icon="RefreshLeft"
                      @click="handlePropStatus(prop, 'approved')"
                    >
                      {{ t('visualSettings.restore') }}
                    </el-button>
                    <el-button
                      size="small"
                      text
                      type="primary"
                      :icon="Picture"
                      @click="openOwnerInReferences('prop', prop.id)"
                    >
                      {{ t('visualSettings.openReferences') }}
                    </el-button>
                    <el-tooltip :content="t('visualSettings.deleteAction')" placement="top">
                      <el-button
                        size="small"
                        text
                        type="danger"
                        :icon="Delete"
                        :aria-label="t('visualSettings.deleteNamed', { name: prop.name })"
                        @click="handleDeleteProp(prop)"
                      />
                    </el-tooltip>
                  </div>
                </article>
              </div>
            </section>
          </div>
        </el-tab-pane>

        <!-- Tab 2: 参考素材库 -->
        <el-tab-pane name="references" :label="t('visualSettings.tabs.references')">
          <ReferenceLibrary
            :project-id="selectedProjectId"
            :script-id="selectedScriptId"
            :characters="referenceCharacters"
            :scenes="scenes"
            :props-list="propsList"
            :outfits="outfits"
            :current-characters="sectionCharacters"
            :assets="assets"
            :tools="tools"
            :approving-outfit-id="approvingOutfitId"
            @changed="loadProjectData"
            @task="handleReferenceTask"
            @approve-outfit="handleApproveOutfit"
          />
        </el-tab-pane>
      </el-tabs>
    </template>

    <!-- 分段换装独立弹窗 -->
    <el-dialog
      v-model="bindingsDialogVisible"
      :title="t('visualSettings.sectionBindingsModalTitle')"
      width="min(760px, 94vw)"
      append-to-body
    >
      <div class="bindings-modal__toolbar">
        <p class="bindings-modal__help">{{ t('visualSettings.sectionBindingsModalHelp') }}</p>
        <el-input
          v-model="sectionBindingFilter"
          size="small"
          clearable
          class="binding-filter-input"
          :placeholder="t('visualSettings.filterBindingsPlaceholder')"
        />
      </div>
      <el-empty
        v-if="filteredSectionGroups.length === 0"
        :image-size="56"
        :description="t('visualSettings.sectionBindingsEmptyMatch')"
      />
      <div v-else class="binding-groups">
        <div v-for="group in filteredSectionGroups" :key="group.sectionNo" class="binding-group">
          <div class="binding-group__header">
            <strong class="tabular">{{ group.header }}</strong>
            <span class="count-pill tabular">{{ group.items.length }}</span>
          </div>
          <div class="binding-list">
            <div v-for="sc in group.items" :key="sc.id" class="binding-row">
              <div class="binding-row__info">
                <strong>{{ sc.name }}</strong>
                <span class="binding-row__clothing">{{ sc.current_clothing || '—' }}</span>
              </div>
              <div class="binding-row__controls">
                <el-select
                  :ref="(el: unknown) => setBindingSelectRef(sc.id, el)"
                  :model-value="sc.outfit_variant_id"
                  clearable
                  size="small"
                  class="binding-outfit-select"
                  :aria-label="`${sc.name} · ${group.header} · ${t('visualSettings.assignments.outfitBindings')}`"
                  :placeholder="t('visualSettings.defaultOutfitPlaceholder')"
                  @change="(val: number | null) => handleAssignOutfit(sc.id, val ?? null)"
                >
                  <el-option
                    v-for="opt in outfitLookups.characterOutfitOptions.get(sc.id) ?? []"
                    :key="opt.id"
                    :value="opt.id"
                    :label="outfitLabel(opt)"
                  />
                  <template #footer>
                    <el-button
                      size="small"
                      text
                      type="primary"
                      class="binding-select-footer-btn"
                      :icon="Plus"
                      @click="triggerCreateOutfitForBinding(sc)"
                    >
                      {{ t('visualSettings.newAndSelectOutfit') }}
                    </el-button>
                  </template>
                </el-select>
              </div>
            </div>
          </div>
        </div>
      </div>
    </el-dialog>

    <!-- 角色本版外观编辑弹窗 -->
    <el-dialog
      v-model="appearanceDialogVisible"
      :title="
        editingAppearanceChar
          ? `${t('visualSettings.appearanceDialogTitle')} · ${editingAppearanceChar.name}`
          : t('visualSettings.appearanceDialogTitle')
      "
      width="min(560px, 94vw)"
      :close-on-click-modal="!savingAppearance"
      :close-on-press-escape="!savingAppearance"
      :show-close="!savingAppearance"
      append-to-body
    >
      <el-form label-position="top" @submit.prevent="submitAppearance">
        <el-form-item :label="t('workbench.appearanceHint')">
          <el-input
            v-model="appearanceFormText"
            type="textarea"
            :rows="5"
            maxlength="4000"
            show-word-limit
          />
        </el-form-item>
        <button type="submit" class="dialog-hidden-submit" tabindex="-1" aria-hidden="true" />
      </el-form>
      <template #footer>
        <el-button :disabled="savingAppearance" @click="appearanceDialogVisible = false">
          {{ t('projects.cancel') }}
        </el-button>
        <el-button
          type="primary"
          :loading="savingAppearance"
          :disabled="!appearanceFormText.trim()"
          @click="submitAppearance"
        >
          {{ t('workbench.saveAppearance') }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 服装创建/复制弹窗 -->
    <el-dialog
      v-model="outfitDialogVisible"
      :title="
        outfitApplyTarget ? t('visualSettings.newAndBindOutfit') : t('visualSettings.addOutfit')
      "
      width="min(600px, 94vw)"
      :close-on-click-modal="!savingModal"
      :close-on-press-escape="!savingModal"
      :show-close="!savingModal"
      :before-close="handleOutfitDialogBeforeClose"
      append-to-body
    >
      <el-alert
        v-if="outfitApplyTarget"
        class="dialog-context-alert"
        type="info"
        :closable="false"
        :title="t('visualSettings.details.applyTarget', { target: outfitApplyContextLabel })"
      />
      <el-alert
        v-if="outfitApplyConflict"
        class="dialog-context-alert"
        type="warning"
        :closable="false"
        :title="t('visualSettings.outfits.applyConflictTitle')"
      >
        <p class="dialog-conflict__message">{{ outfitApplyConflict }}</p>
        <el-button
          size="small"
          type="primary"
          plain
          :loading="savingModal"
          @click="submitOutfit('draft')"
        >
          {{ t('visualSettings.outfits.saveAsDraftFallback') }}
        </el-button>
      </el-alert>
      <el-form
        label-position="top"
        @submit.prevent="submitOutfit(outfitApplyTarget ? 'apply' : 'draft')"
      >
        <el-form-item :label="t('outline.characters.title')" required>
          <el-select
            v-model="outfitForm.character_id"
            :disabled="outfitApplyTarget !== null"
            style="width: 100%"
          >
            <el-option
              v-for="char in activeCharacters"
              :key="char.id"
              :value="char.id"
              :label="char.name"
            />
          </el-select>
        </el-form-item>
        <el-form-item :label="t('visualSettings.outfitName')" required>
          <el-input v-model="outfitForm.name" />
        </el-form-item>
        <el-form-item :label="t('visualSettings.details.garments')">
          <el-input
            v-model="outfitForm.garment_components"
            :placeholder="t('visualSettings.outfits.commaHint')"
          />
        </el-form-item>
        <el-form-item :label="t('visualSettings.details.colors')">
          <el-input
            v-model="outfitForm.colors"
            :placeholder="t('visualSettings.outfits.commaHint')"
          />
        </el-form-item>
        <el-form-item :label="t('visualSettings.details.materials')">
          <el-input
            v-model="outfitForm.materials"
            :placeholder="t('visualSettings.outfits.commaHint')"
          />
        </el-form-item>
        <el-form-item :label="t('visualSettings.details.accessories')">
          <el-input
            v-model="outfitForm.accessories"
            :placeholder="t('visualSettings.outfits.commaHint')"
          />
        </el-form-item>

        <el-collapse v-model="outfitAdvancedPanels" class="dialog-advanced-collapse">
          <el-collapse-item name="advanced" :title="t('visualSettings.outfits.advancedTitle')">
            <el-form-item :label="t('visualSettings.details.layerOrder')">
              <el-input
                v-model="outfitForm.layer_order"
                :placeholder="t('visualSettings.outfits.commaHint')"
              />
            </el-form-item>
            <el-form-item :label="t('visualSettings.details.patterns')">
              <el-input
                v-model="outfitForm.patterns"
                :placeholder="t('visualSettings.outfits.commaHint')"
              />
            </el-form-item>
            <el-form-item :label="t('visualSettings.details.triggerTokens')">
              <el-input
                v-model="outfitForm.trigger_tokens"
                :placeholder="t('visualSettings.outfits.commaHint')"
              />
            </el-form-item>
            <el-form-item :label="t('visualSettings.key')">
              <el-input
                v-model="outfitForm.key"
                :spellcheck="false"
                :placeholder="t('visualSettings.outfits.keyPlaceholder')"
              />
            </el-form-item>
          </el-collapse-item>
        </el-collapse>
        <button type="submit" class="dialog-hidden-submit" tabindex="-1" aria-hidden="true" />
      </el-form>
      <template #footer>
        <el-button :disabled="savingModal" @click="requestCloseOutfitDialog">
          {{ t('projects.cancel') }}
        </el-button>
        <el-button
          v-if="outfitApplyTarget"
          :loading="savingModal"
          :disabled="outfitForm.character_id === null || !outfitForm.name.trim()"
          @click="submitOutfit('draft')"
        >
          {{ t('visualSettings.outfits.saveAsDraftFallback') }}
        </el-button>
        <el-button
          type="primary"
          :loading="savingModal"
          :disabled="outfitForm.character_id === null || !outfitForm.name.trim()"
          @click="submitOutfit(outfitApplyTarget ? 'apply' : 'draft')"
        >
          {{ outfitApplyTarget ? t('visualSettings.details.saveAndApply') : t('projects.save') }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 统一固定场景创建/编辑弹窗 -->
    <ProjectSceneDialog
      v-model="sceneDialogVisible"
      :scene="editingScene"
      :saving="savingModal"
      @submit="submitScene"
    />

    <!-- 固定物品编辑弹窗 -->
    <el-dialog
      v-model="propDialogVisible"
      :title="
        editingPropId === null
          ? t('visualSettings.props.addButton')
          : t('visualSettings.props.editTitle')
      "
      width="min(560px, 94vw)"
      :close-on-click-modal="!savingModal"
      :close-on-press-escape="!savingModal"
      :show-close="!savingModal"
      :before-close="handlePropDialogBeforeClose"
      append-to-body
    >
      <el-form label-position="top" @submit.prevent="submitProp">
        <el-form-item :label="t('visualSettings.props.name')" required>
          <el-input v-model="propForm.name" />
        </el-form-item>
        <el-form-item :label="t('visualSettings.props.description')">
          <el-input v-model="propForm.description" type="textarea" :rows="3" />
        </el-form-item>
        <button type="submit" class="dialog-hidden-submit" tabindex="-1" aria-hidden="true" />
      </el-form>
      <template #footer>
        <el-button :disabled="savingModal" @click="requestClosePropDialog">
          {{ t('projects.cancel') }}
        </el-button>
        <el-button
          type="primary"
          :loading="savingModal"
          :disabled="!propForm.name.trim()"
          @click="submitProp"
        >
          {{ t('projects.save') }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 详情抽屉 -->
    <el-drawer
      v-model="detailDrawerVisible"
      :title="detailTarget?.title ?? ''"
      size="min(520px, 94vw)"
      append-to-body
    >
      <VisualSettingDetails
        v-if="detailTarget"
        :kind="detailTarget.kind"
        :value="detailTarget.value"
      />
    </el-drawer>

    <ProjectManagerDialog v-model="projectManagerVisible" />
  </section>
</template>

<style scoped>
.visual-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.visual-page__script-select {
  width: min(240px, 55vw);
  max-width: 100%;
}

.visual-sections {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.visual-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
  padding: 14px 16px;
  scroll-margin-top: calc(var(--topbar-height) + 72px);
}

.draft-inline-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 8px 12px;
  border: 1px solid var(--c-job-suspended-border);
  border-radius: var(--radius-sm);
  background: var(--c-job-suspended-bg);
}

.draft-inline-bar__text {
  color: var(--c-job-suspended-fg);
  font-size: 13px;
  font-weight: 500;
}

.binding-btn-content {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.binding-btn-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--c-job-suspended-fg);
  flex-shrink: 0;
}

.visual-card__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  min-width: 0;
}

.visual-card__title-group {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.visual-card__header h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--c-ink-primary);
}

.visual-card__header-actions {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
}

.visual-card__header-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.entity-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(300px, 100%), 1fr));
  gap: 12px;
  min-width: 0;
}

.entity-item {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  padding: 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

/* 归档项用虚线边和中性纸面底区分，不降低文字 opacity 以保持 >=4.5:1 对比度。 */
.entity-item.is-archived {
  border-style: dashed;
  border-color: var(--c-border-strong);
  background: var(--c-surface);
}

.entity-item__head {
  display: flex;
  align-items: center;
  justify-content: flex-start;
  flex-wrap: wrap;
  gap: 8px 10px;
  min-width: 0;
}

.entity-item__head strong {
  min-width: 0;
  overflow-wrap: anywhere;
}

.entity-item__title-btn {
  min-width: 0;
  padding: 2px 4px;
  margin-left: -4px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
  text-align: left;
  cursor: pointer;
  overflow-wrap: anywhere;
}

.entity-item__title-btn:hover {
  color: var(--c-accent-text);
  background: var(--c-accent-soft);
}

.entity-item__head > .el-tag,
.visual-type-select {
  margin-left: auto;
}

.visual-type-select {
  width: 145px;
  max-width: 100%;
}

.entity-item__meta {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.entity-item__edit-appearance {
  margin-left: 6px;
  padding: 0 2px;
  vertical-align: baseline;
}

.outfit-chips {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

/* 造型行用 2 列网格固定右侧操作区不换行，避免相邻角色卡按钮参差错位。 */
.outfit-chip {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 6px 8px;
  min-width: 0;
  padding: 6px 8px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface);
  font-size: 12px;
}

.outfit-chip.is-archived {
  border-style: dashed;
  border-color: var(--c-border-strong);
  background: var(--c-surface-subtle);
}

.outfit-chip.is-draft {
  border-color: var(--c-job-suspended-border);
  background: var(--c-surface);
}

.outfit-chip__trigger {
  display: inline-flex;
  align-items: center;
  flex: 1 1 auto;
  gap: 5px;
  min-width: 0;
  padding: 2px 4px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--c-ink-primary);
  font-weight: 500;
  text-align: left;
  cursor: pointer;
}

.outfit-chip__trigger:hover {
  color: var(--c-accent-text);
  background: var(--c-accent-soft);
}

.outfit-chip__name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.outfit-chip__version {
  flex-shrink: 0;
  color: var(--c-ink-secondary);
  font-size: 11px;
}

.outfit-chip__actions {
  display: inline-flex;
  align-items: center;
  flex-wrap: nowrap;
  flex-shrink: 0;
  gap: 2px;
}

.outfit-chip__actions :deep(.el-button) {
  min-height: 26px;
  padding: 4px 6px;
  white-space: nowrap;
}

.outfit-chip__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

@media (max-width: 767.98px) {
  .outfit-chip {
    grid-template-columns: minmax(0, 1fr);
  }

  .outfit-chip__actions {
    flex-wrap: wrap;
  }
}

.entity-item__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 4px;
  margin-top: auto;
}

.entity-item__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.bindings-modal__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  margin-bottom: 12px;
}

.bindings-modal__help {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.5;
}

.binding-filter-input {
  width: 240px;
  max-width: 100%;
}

.binding-groups {
  display: flex;
  flex-direction: column;
  gap: 14px;
  max-height: min(62dvh, 520px);
  overflow-y: auto;
  padding-right: 2px;
}

.binding-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.binding-group__header {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--c-ink-primary);
}

.binding-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.binding-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  min-width: 0;
  padding: 8px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
}

.binding-row__info,
.binding-row__controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.binding-outfit-select {
  width: 230px;
  max-width: 100%;
}

.binding-select-footer-btn {
  width: 100%;
  justify-content: flex-start;
}

.binding-row__clothing {
  color: var(--c-ink-muted);
  font-size: 12px;
  overflow-wrap: anywhere;
}

.dialog-context-alert {
  margin-bottom: 12px;
}

.dialog-conflict__message {
  margin: 4px 0 8px;
  font-size: 12px;
  line-height: 1.5;
}

.dialog-advanced-collapse {
  margin-top: 8px;
}

.dialog-hidden-submit {
  display: none;
}
</style>
