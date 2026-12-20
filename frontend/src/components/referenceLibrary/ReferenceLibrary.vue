<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  ArrowRight,
  Check,
  CopyDocument,
  Delete,
  MagicStick,
  Picture,
  Refresh,
  Upload,
  WarningFilled,
} from '@element-plus/icons-vue'
import { useI18n } from 'vue-i18n'
import { RouterLink, useRoute, useRouter, type RouteLocationRaw } from 'vue-router'

import {
  listReusableReferences,
  reuseReferences,
  type ReusableReferenceCandidate,
} from '@/api/drawings'
import { apiErrorMessage } from '@/api/errors'
import type { ImageGenerationTool } from '@/api/imageGeneration'
import {
  listImageSpecPresets,
  renderNegativePresetForPromptType,
  type ImageSpecPreset,
} from '@/api/imageSpecs'
import type { BackgroundJob } from '@/api/jobs'
import type { AIOutputLanguageOverride } from '@/api/settings'
import {
  approveReferenceImage,
  continueReferenceTask,
  createReferenceTask,
  getReferenceTask,
  listReferenceCategories,
  listReferenceTasks,
  previewReferencePrompts,
  type ReferenceCategory,
  type ReferenceCategoryDefinition,
  type ReferenceImage,
  type ReferenceRequest,
  type ReferenceRole,
  type ReferenceSize,
  type ReferenceTask,
} from '@/api/references'
import {
  setVisualAssetStatus,
  uploadVisualAsset,
  type OutfitVariant,
  type ProjectProp,
  type ProjectScene,
  type VisualAsset,
} from '@/api/visualSettings'
import JobInlineBanner from '@/components/jobs/JobInlineBanner.vue'
import EmptyGuidance from '@/components/workspace/EmptyGuidance.vue'
import InfoTip from '@/components/workspace/InfoTip.vue'
import OutputLanguageSelect from '@/components/workspace/OutputLanguageSelect.vue'
import {
  createFocusThrottle,
  FOCUS_REFRESH_COOLDOWN_MS,
} from '@/components/visualSettings/visualSettingsUi'
import { useTargetJobWatchers } from '@/composables/useJob'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'
import {
  applyReferenceRunToTask,
  createReferenceGenerationRunState,
  reduceReferenceGenerationEvent,
} from '@/runs/referenceGeneration'
import { useDrawingScopeStore } from '@/stores/drawingScope'
import { useJobsStore } from '@/stores/jobs'
import { toolSupportsNegativePrompt } from '@/utils/comfyWorkflowParser'
import {
  inferReferenceTierForTool,
  isValidRenderSize,
  MAX_RENDER_DIMENSION,
  MIN_RENDER_DIMENSION,
  referenceSizeForTier,
  RENDER_DIMENSION_STEP,
  type ReferenceSizeTierKey,
} from '@/utils/resolutionPresets'
import { formatLocalDateTime } from '@/utils/datetime'
import { thumbnailUrl } from '@/utils/imageUrl'
import {
  assetImageUrl,
  autoFaceAsset,
  autoIdentityAssets,
  buildApprovedSlotMap,
  outfitLabel,
  ownerAssets,
  sameReferenceSlot,
  validReferenceRoles,
  willReplaceApprovedReference,
  type QuickReferenceImage,
  type ReferenceOwner,
} from './referenceLibrary'
import ReferenceBatchGenerator from './ReferenceBatchGenerator.vue'
import ReferenceQuickPicker from './ReferenceQuickPicker.vue'

const props = defineProps<{
  projectId: number | null
  scriptId: number | null
  characters: Array<{ id: number; label: string }>
  scenes: ProjectScene[]
  propsList: ProjectProp[]
  outfits: OutfitVariant[]
  currentCharacters?: Array<{ character_id: number; outfit_variant_id: number | null }>
  assets: VisualAsset[]
  tools: ImageGenerationTool[]
  approvingOutfitId?: number | null
}>()

const emit = defineEmits<{
  changed: []
  task: [task: ReferenceTask, scriptId: number | null]
  approveOutfit: [outfitId: number]
}>()

const { locale, t } = useI18n()
const isZhLocale = computed(() =>
  String(locale?.value ?? 'zh')
    .toLowerCase()
    .startsWith('zh'),
)
const listSeparator = computed(() => (isZhLocale.value ? '、' : ', '))
const colonSeparator = computed(() => (isZhLocale.value ? '：' : ': '))

const route = useRoute()
const router = useRouter()
const jobsStore = useJobsStore()
const drawingScope = useDrawingScopeStore()

const catalog = ref<ReferenceCategoryDefinition[]>([])
const categories = computed(() => catalog.value.map((item) => item.entity_type))
const directoryCategories = computed<ReferenceCategory[]>(() =>
  categories.value.length > 0 ? categories.value : ['character', 'scene', 'prop'],
)
const catalogFailed = ref(false)
const tasks = ref<ReferenceTask[]>([])
const category = ref<ReferenceCategory>('character')
const selectedOwnerKey = ref<string | null>(null)
const statusFilter = ref<'all' | 'draft' | 'approved'>('all')
const loading = ref(false)
const busyIds = ref<string[]>([])
const selectedTaskId = ref<number | null>(null)
const batchTaskFilter = ref<number | null>(null)
const selectedOutfitScope = ref(-1)
const quickDialog = ref(false)
const quickSelectedImageKey = ref<string | null>(null)
const quickConfirming = ref(false)
const quickReachedEnd = ref(false)
const approvedAssets = ref<Record<number, VisualAsset>>({})
const downstreamStaleNotice = ref(false)

// 从其他画风版本复制参考图弹窗
const reuseDialogVisible = ref(false)
const reuseSourceId = ref<number | null>(null)
const reuseCandidates = ref<ReusableReferenceCandidate[]>([])
const reuseSelectedIds = ref<number[]>([])
const reuseLoading = ref(false)
const reuseSubmitting = ref(false)
const otherDrawingVersions = computed(() =>
  drawingScope.versions.filter((item) => item.id !== drawingScope.current?.id),
)

let quickSession = 0
let libraryDisposed = false
const uploadDialog = ref(false)
const generateDialog = ref(false)
const batchContext = ref<{
  projectId: number
  scriptId: number | null
  characters: Array<{ id: number; label: string }>
  scenes: ProjectScene[]
  propsList: ProjectProp[]
  catalog: ReferenceCategoryDefinition[]
  tools: ImageGenerationTool[]
  assets: VisualAsset[]
  outfits: OutfitVariant[]
  currentCharacters: Array<{ character_id: number; outfit_variant_id: number | null }>
  negativePresets: ImageSpecPreset[]
  taskUpdates: ReferenceTask[]
} | null>(null)
const advancedGeneratePanels = ref<string[]>([])
const saving = ref(false)
const promptLoading = ref(false)
const submitting = ref(false)
const editorProjectId = ref<number | null>(null)
const editorOwner = ref<ReferenceOwner | null>(null)
const editorAssets = ref<VisualAsset[]>([])
const editorOutfits = ref<OutfitVariant[]>([])
const editorTools = ref<ImageGenerationTool[]>([])
const editorCurrentOutfitIds = ref<number[]>([])
const fileInputKey = ref(0)
const uploadFileInputId = 'reference-upload-file-input'
const selectedFiles = ref<File[]>([])
const promptBaseline = ref('')
const negativePresets = ref<ImageSpecPreset[]>([])
const negativePromptEdited = ref(false)
const inputContextScriptId = ref<number | null>(null)
let loadSequence = 0
let promptSequence = 0
const taskScriptContexts = new Map<number, number | null>()
const knownTasks = new Map<number, ReferenceTask>()
const taskRefreshSequences = new Map<number, number>()
const focusRefreshThrottle = createFocusThrottle(FOCUS_REFRESH_COOLDOWN_MS)

const uploadForm = reactive({
  role: 'identity_face' as ReferenceRole,
  outfit_variant_id: null as number | null,
})
const generateForm = reactive({
  tool_preset_id: null as number | null,
  roles: ['identity_face'] as ReferenceRole[],
  candidate_count: 2,
  output_language: null as AIOutputLanguageOverride,
  outfit_variant_id: null as number | null,
  canvas_asset_id: null as number | null,
  sizes: {} as Partial<Record<ReferenceRole, ReferenceSize>>,
  source_mode: 'auto' as 'auto' | 'none' | 'manual',
  source_asset_ids: [] as number[],
  prompts: {} as Partial<Record<ReferenceRole, string>>,
  negative_prompt_preset_id: null as number | null,
  negative_prompt: '',
})

// Element Plus 未提供活动名称时会以序号选中；用途标签的名称是字符串，必须显式对齐。
const activePromptRole = ref<ReferenceRole>()
watch(
  () => [...generateForm.roles],
  (roles) => {
    if (!activePromptRole.value || !roles.includes(activePromptRole.value)) {
      activePromptRole.value = roles[0]
    }
  },
  { immediate: true },
)

const owners = computed<ReferenceOwner[]>(() => {
  if (category.value === 'character') {
    return props.characters.map((character) => ({
      key: `character:${character.id}`,
      category: 'character',
      name: character.label,
      characterId: character.id,
      sceneId: null,
      propId: null,
      description: '',
    }))
  }
  if (category.value === 'scene') {
    return props.scenes
      .filter((scene) => scene.status !== 'archived')
      .map((scene) => ({
        key: `scene:${scene.id}`,
        category: 'scene',
        name: scene.name,
        characterId: null,
        sceneId: scene.id,
        propId: null,
        description: scene.environment_details,
      }))
  }
  return props.propsList
    .filter((prop) => prop.status !== 'archived')
    .map((prop) => ({
      key: `prop:${prop.id}`,
      category: 'prop',
      name: prop.name,
      characterId: null,
      sceneId: null,
      propId: prop.id,
      description: prop.description,
    }))
})
const categoryCounts = computed<Record<ReferenceCategory, number>>(() => ({
  character: props.characters.length,
  scene: props.scenes.filter((scene) => scene.status !== 'archived').length,
  prop: props.propsList.filter((prop) => prop.status !== 'archived').length,
}))

const selectedOwner = computed(
  () => owners.value.find((owner) => owner.key === selectedOwnerKey.value) ?? null,
)

// 确认接口返回的素材立即用于展示，父页面刷新完成后再交回其素材列表。
const availableAssets = computed(() => [
  ...new Map(
    [...props.assets, ...Object.values(approvedAssets.value)].map((asset) => [asset.id, asset]),
  ).values(),
])
const currentAssets = computed(() =>
  selectedOwner.value && props.projectId !== null
    ? ownerAssets(availableAssets.value, selectedOwner.value, props.projectId)
    : [],
)

const matchesOutfitScope = (role: string, outfitId: number | null | undefined) =>
  category.value !== 'character' ||
  selectedOutfitScope.value < 0 ||
  role === 'identity_face' ||
  (outfitId ?? 0) === selectedOutfitScope.value

const filteredAssets = computed(() =>
  currentAssets.value.filter(
    (asset) =>
      asset.status !== 'archived' &&
      matchesOutfitScope(asset.role, asset.outfit_variant_id) &&
      (statusFilter.value === 'all' || asset.status === statusFilter.value),
  ),
)

const currentTasks = computed(() =>
  selectedOwner.value
    ? tasks.value
        .filter((task) => {
          if (
            task.project_id !== props.projectId ||
            task.entity_type !== selectedOwner.value!.category
          ) {
            return false
          }
          if (selectedOwner.value!.category === 'character') {
            return task.character_id === selectedOwner.value!.characterId
          }
          if (selectedOwner.value!.category === 'scene') {
            return task.scene_id === selectedOwner.value!.sceneId
          }
          return task.prop_id === selectedOwner.value!.propId
        })
        .sort((a, b) => b.id - a.id)
    : [],
)
const displayedTask = computed(
  () => scopedTasks.value.find((task) => task.id === selectedTaskId.value) ?? null,
)
const categoryRoles = (value: ReferenceCategory): ReferenceRole[] =>
  validReferenceRoles(
    value,
    catalog.value.find((item) => item.entity_type === value)?.roles.map((item) => item.role) ?? [],
  )
const activeCategoryRoles = computed(() => categoryRoles(category.value))
const approvedSlotMap = computed(() =>
  buildApprovedSlotMap(currentAssets.value, activeCategoryRoles.value, matchesOutfitScope),
)
const slotPreviewAsset = (role: ReferenceRole): VisualAsset | null =>
  (approvedSlotMap.value.get(role) ?? []).find((asset) => Boolean(assetImageUrl(asset))) ?? null
const slotPreviewUrls = (role: ReferenceRole): string[] =>
  (approvedSlotMap.value.get(role) ?? [])
    .map((asset) => assetImageUrl(asset))
    .filter((url): url is string => Boolean(url))
const roleOptions = computed(() => categoryRoles(editorOwner.value?.category ?? category.value))
const outfitOptions = computed(() =>
  editorOutfits.value.filter(
    (outfit) =>
      outfit.character_id === editorOwner.value?.characterId && outfit.status !== 'archived',
  ),
)
const ambiguousOutfits = computed(() => editorCurrentOutfitIds.value.length > 1)
const sourceOptions = computed(() =>
  editorAssets.value.filter(
    (asset) =>
      asset.project_id === editorProjectId.value &&
      asset.status === 'approved' &&
      Boolean(asset.object_url) &&
      ['character', 'scene', 'prop'].includes(asset.entity_type),
  ),
)
const selectedTool = computed(() =>
  editorTools.value.find((tool) => tool.id === generateForm.tool_preset_id),
)
const toolSupportsNegative = computed(() => toolSupportsNegativePrompt(selectedTool.value))
const supportsSize = (tool: ImageGenerationTool) =>
  tool.provider === 'openai_images_compatible' ||
  tool.provider === 'gemini_generate_content' ||
  ['render.width', 'render.height'].every((source) =>
    tool.bindings?.bindings?.some((binding) => binding.source === source),
  )
const toolSupportsSize = computed(() =>
  Boolean(selectedTool.value && supportsSize(selectedTool.value)),
)
const sizesValid = computed(() =>
  generateForm.roles.every((role) => {
    const size = generateForm.sizes[role]
    return Boolean(size && isValidRenderSize(size.width, size.height))
  }),
)

const referenceSizeTiers: readonly ReferenceSizeTierKey[] = ['1k', '2k', '3k']
const applyReferenceSizeTier = (tier: ReferenceSizeTierKey) => {
  for (const role of roleOptions.value) {
    generateForm.sizes[role] = referenceSizeForTier(role, tier)
  }
}

watch(
  () => generateForm.tool_preset_id,
  () => {
    if (!generateDialog.value) return
    applyReferenceSizeTier(inferReferenceTierForTool(selectedTool.value))
  },
)
const requiresCanvas = computed(() =>
  Boolean(selectedTool.value?.capabilities.reference_images?.requires_canvas),
)
// 切换为不消费画布的工具后，隐藏字段不能继续参与容量检查或请求。
const effectiveCanvasId = computed(() =>
  requiresCanvas.value ? (generateForm.canvas_asset_id ?? null) : null,
)
const imageCapacity = computed(() => {
  const tool = selectedTool.value
  const config = tool?.capabilities.reference_images
  const max = config?.max_images ?? 0
  return tool?.provider === 'comfyui'
    ? Math.min(max, tool.bindings.reference_slots?.length ?? 0)
    : config?.transport && config.transport !== 'none'
      ? max
      : 0
})
const toolSupportsImages = computed(
  () =>
    imageCapacity.value > 0 &&
    Boolean(
      selectedTool.value?.capabilities.features?.some(
        (feature) => feature === 'reference_image' || feature === 'img2img',
      ),
    ),
)
const autoSource = computed(() =>
  editorOwner.value?.category === 'character' &&
  editorProjectId.value !== null &&
  generateForm.roles.some((role) => role !== 'identity_face')
    ? autoFaceAsset(editorAssets.value, editorOwner.value, editorProjectId.value)
    : null,
)
const autoSources = computed(() =>
  editorOwner.value && editorProjectId.value !== null && toolSupportsImages.value
    ? autoIdentityAssets(
        editorAssets.value,
        editorOwner.value,
        editorProjectId.value,
        generateForm.roles,
        Math.max(0, imageCapacity.value - (effectiveCanvasId.value ? 1 : 0)),
      )
    : [],
)
const effectiveSourceIds = computed(() =>
  generateForm.source_mode === 'none'
    ? []
    : generateForm.source_mode === 'manual'
      ? generateForm.source_asset_ids
      : autoSources.value.map((asset) => asset.id),
)
const selectedSourcesAvailable = computed(() =>
  [
    ...effectiveSourceIds.value,
    ...(effectiveCanvasId.value ? [effectiveCanvasId.value] : []),
  ].every((id) => sourceOptions.value.some((asset) => asset.id === id)),
)
const editorAssetById = computed(
  () => new Map(editorAssets.value.map((asset) => [asset.id, asset])),
)
const sourcePreview = (id: number) => {
  const asset = editorAssetById.value.get(id)
  return asset ? assetImageUrl(asset) : null
}
const sourcePreviewAlt = (id: number) => {
  const asset = editorAssetById.value.get(id)
  return asset ? assetLabel(asset) : `#${id}`
}
const sourceSupported = computed(
  () =>
    generateForm.source_mode !== 'manual' ||
    effectiveSourceIds.value.length === 0 ||
    toolSupportsImages.value,
)
const withinCapacity = computed(
  () =>
    new Set([
      ...effectiveSourceIds.value,
      ...(effectiveCanvasId.value ? [effectiveCanvasId.value] : []),
    ]).size <= imageCapacity.value,
)
const promptsReady = computed(
  () =>
    generateForm.roles.length > 0 &&
    generateForm.roles.every((role) => Boolean((generateForm.prompts[role] || '').trim())),
)
const canSubmit = computed(
  () =>
    editorOwner.value !== null &&
    generateForm.tool_preset_id !== null &&
    promptsReady.value &&
    sourceSupported.value &&
    toolSupportsSize.value &&
    sizesValid.value &&
    (generateForm.source_mode !== 'manual' || generateForm.source_asset_ids.length > 0) &&
    !promptLoading.value,
)
const canCreate = computed(
  () =>
    canSubmit.value &&
    selectedSourcesAvailable.value &&
    (!requiresCanvas.value || generateForm.canvas_asset_id != null) &&
    withinCapacity.value &&
    (!ambiguousOutfits.value ||
      generateForm.roles.every((role) => role === 'identity_face') ||
      generateForm.outfit_variant_id != null),
)
const requestCount = computed(() => generateForm.roles.length * generateForm.candidate_count)
const locationUnavailable = computed(
  () =>
    !loading.value &&
    (((Number(route.query.character_id) > 0 ||
      Number(route.query.scene_id) > 0 ||
      Number(route.query.prop_id) > 0) &&
      !selectedOwner.value) ||
      (Number(route.query.reference_task_id) > 0 && !displayedTask.value) ||
      (category.value === 'character' &&
        selectedOutfitScope.value > 0 &&
        !outfitScopeOptions.value.some((option) => option.id === selectedOutfitScope.value))),
)

const canOpenBatch = computed(
  () =>
    props.projectId !== null &&
    !loading.value &&
    !catalogFailed.value &&
    catalog.value.length > 0 &&
    props.tools.length > 0,
)

const recompileSpecsLocation = computed<RouteLocationRaw>(() => ({
  path: '/image-specs',
  query: {
    project_id: props.projectId !== null ? String(props.projectId) : undefined,
    script_id: props.scriptId !== null ? String(props.scriptId) : undefined,
  },
}))

const settingsNegativePresetsLocation = computed<RouteLocationRaw>(() => ({
  path: '/settings',
  query: { tab: 'image-tools', section: 'negative-presets', return_to: route.fullPath },
  hash: '#negative-presets',
}))

const isRolePromptReady = (role: ReferenceRole) =>
  Boolean((generateForm.prompts[role] || '').trim())

const hasUnsavedGenerateEdits = computed(() => {
  if (!generateDialog.value) return false
  if (negativePromptEdited.value) return true
  if (promptBaseline.value && JSON.stringify(generateForm.prompts) !== promptBaseline.value) {
    return true
  }
  return false
})

const hasAdvancedGenerateIssue = computed(
  () =>
    requiresCanvas.value ||
    !toolSupportsSize.value ||
    !sizesValid.value ||
    !sourceSupported.value ||
    !selectedSourcesAvailable.value ||
    !withinCapacity.value,
)

const editorUnsavedGuard = useUnsavedGuard({
  isDirty: () => hasUnsavedGenerateEdits.value,
})

const confirmDiscardEdit = async (dirty: boolean, busy: boolean): Promise<boolean> => {
  if (busy) return false
  if (!dirty) return true
  return editorUnsavedGuard.confirmDiscard()
}

const handleGenerateDialogBeforeClose = async (done: () => void) => {
  if (await confirmDiscardEdit(hasUnsavedGenerateEdits.value, submitting.value)) {
    done()
  }
}

const requestCloseGenerateDialog = async () => {
  if (await confirmDiscardEdit(hasUnsavedGenerateEdits.value, submitting.value)) {
    generateDialog.value = false
  }
}

const loadNegativePresets = async () => {
  try {
    negativePresets.value = await listImageSpecPresets('negative_prompt')
    if (generateDialog.value && !negativePromptEdited.value) {
      if (
        generateForm.negative_prompt_preset_id === null ||
        !negativePresets.value.some((item) => item.id === generateForm.negative_prompt_preset_id)
      ) {
        const defaultNegative =
          negativePresets.value.find((item) => item.is_default) ?? negativePresets.value[0] ?? null
        generateForm.negative_prompt_preset_id = defaultNegative?.id ?? null
      }
      syncGenerateNegativePromptFromPreset(false)
    }
  } catch {
    negativePresets.value = []
  }
}

const syncGenerateNegativePromptFromPreset = (force = false) => {
  if (!force && negativePromptEdited.value) return
  const preset =
    negativePresets.value.find((item) => item.id === generateForm.negative_prompt_preset_id) ?? null
  generateForm.negative_prompt = renderNegativePresetForPromptType(
    preset,
    selectedTool.value?.prompt_type,
  )
}

const handleNegativePresetChange = () => {
  negativePromptEdited.value = false
  syncGenerateNegativePromptFromPreset(true)
}

const approvedCountByOwnerKey = computed(() => {
  const counts = new Map<string, number>()
  if (props.projectId === null) return counts
  for (const asset of availableAssets.value) {
    if (asset.project_id !== props.projectId || asset.status !== 'approved') continue
    const key =
      asset.entity_type === 'character' && asset.character_id !== null
        ? `character:${asset.character_id}`
        : asset.entity_type === 'scene' && asset.scene_id !== null
          ? `scene:${asset.scene_id}`
          : asset.entity_type === 'prop' && asset.prop_id !== null
            ? `prop:${asset.prop_id}`
            : null
    if (key) counts.set(key, (counts.get(key) ?? 0) + 1)
  }
  return counts
})

const approvedCount = (owner: ReferenceOwner) =>
  props.projectId === null ? 0 : (approvedCountByOwnerKey.value.get(owner.key) ?? 0)

/** 左侧目录展示每个对象的视角槽位覆盖进度（例如人物 2/4、场景 1/1）与缩略封面。 */
const ownerDirectoryMeta = computed(() => {
  const result = new Map<
    string,
    { covered: number; total: number; coverUrl: string | null; ready: boolean }
  >()
  if (props.projectId === null) return result
  const rolesFor = (cat: ReferenceCategory) => {
    const roles = categoryRoles(cat)
    return roles.length > 0 ? roles : cat === 'character' ? ['identity_face', 'identity_front', 'identity_side', 'identity_back'] : ['scene_establishing']
  }
  const assetsByOwner = new Map<string, VisualAsset[]>()
  for (const asset of availableAssets.value) {
    if (asset.project_id !== props.projectId || asset.status !== 'approved') continue
    const key =
      asset.entity_type === 'character' && asset.character_id !== null
        ? `character:${asset.character_id}`
        : asset.entity_type === 'scene' && asset.scene_id !== null
          ? `scene:${asset.scene_id}`
          : asset.entity_type === 'prop' && asset.prop_id !== null
            ? `prop:${asset.prop_id}`
            : null
    if (!key) continue
    const list = assetsByOwner.get(key)
    if (list) list.push(asset)
    else assetsByOwner.set(key, [asset])
  }
  for (const owner of owners.value) {
    const targetRoles = rolesFor(owner.category)
    const list = assetsByOwner.get(owner.key) ?? []
    const coveredSet = new Set(list.map((asset) => asset.role).filter((r) => targetRoles.includes(r as ReferenceRole)))
    const preferredCover =
      (owner.category === 'character'
        ? list.find((asset) => asset.role === 'identity_face' && Boolean(assetImageUrl(asset)))
        : null) ?? list.find((asset) => Boolean(assetImageUrl(asset)))
    result.set(owner.key, {
      covered: coveredSet.size,
      total: targetRoles.length,
      coverUrl: preferredCover ? assetImageUrl(preferredCover) : null,
      ready: coveredSet.size >= targetRoles.length,
    })
  }
  return result
})

const formatTaskOptionLabel = (task: ReferenceTask): string => {
  const time = formatLocalDateTime(task.updated_at, locale?.value ?? 'zh')
  const statusText = t(`visualSettings.references.status.${task.status}`)
  const imageTotal = task.candidates.reduce(
    (sum, candidate) =>
      sum +
      Object.values(candidate.roles).reduce((acc, run) => acc + (run?.images?.length ?? 0), 0),
    0,
  )
  return imageTotal > 0
    ? `${time} · ${task.tool_name} · ${statusText} (${imageTotal})`
    : `${time} · ${task.tool_name} · ${statusText}`
}

const activeOrFailedTask = computed<ReferenceTask | null>(() => {
  const picked = batchTaskFilter.value
    ? scopedTasks.value.find((task) => task.id === batchTaskFilter.value) ?? null
    : null
  if (picked && ['pending', 'running', 'failed', 'suspended'].includes(picked.status)) {
    return picked
  }
  return (
    scopedTasks.value.find((task) =>
      ['pending', 'running', 'failed', 'suspended'].includes(task.status),
    ) ?? null
  )
})

type UnifiedPoolItem =
  | {
      key: string
      kind: 'asset'
      asset: VisualAsset
      imageUrl: string | null
      alt: string
      title: string
      applicability: string | null
      status: 'draft' | 'approved'
    }
  | {
      key: string
      kind: 'candidate'
      image: ReferenceImage
      task: ReferenceTask
      role: ReferenceRole
      imageUrl: string
      alt: string
      title: string
      applicability: string | null
      status: 'draft'
    }

const unifiedPoolItems = computed<UnifiedPoolItem[]>(() => {
  const items: UnifiedPoolItem[] = []
  const ownerName =
    selectedOwner.value?.name || t(`referenceLibrary.categories.${category.value}`)
  const currentAssetIdSet = new Set(currentAssets.value.map((asset) => asset.id))
  const tasksToScan = batchTaskFilter.value
    ? scopedTasks.value.filter((task) => task.id === batchTaskFilter.value)
    : scopedTasks.value
  const promotedAssetIdsInFilter = new Set<number>()

  for (const task of tasksToScan) {
    const roles = taskRoles(task).filter((role) => matchesOutfitScope(role, task.outfit_variant_id))
    for (const candidate of task.candidates) {
      for (const role of roles) {
        const run = candidate.roles[role]
        for (const image of run?.images || []) {
          if (image.promoted_asset_id) {
            promotedAssetIdsInFilter.add(image.promoted_asset_id)
            if (currentAssetIdSet.has(image.promoted_asset_id)) continue
          }
          if (referenceImageStatus(image) !== 'draft') continue
          if (statusFilter.value === 'approved') continue
          items.push({
            key: `candidate-${image.id}`,
            kind: 'candidate',
            image,
            task,
            role,
            imageUrl: image.object_url,
            alt: `${ownerName} · ${roleLabel(role)}`,
            title: t('referenceLibrary.quick.candidate', {
              index: candidate.candidate_index,
              role: roleLabel(role),
            }),
            applicability:
              category.value === 'character' && role !== 'identity_face'
                ? task.outfit_variant_id
                  ? outfitName(task.outfit_variant_id)
                  : t('referenceLibrary.anyOutfit')
                : null,
            status: 'draft',
          })
        }
      }
    }
  }

  for (const asset of filteredAssets.value) {
    if (batchTaskFilter.value !== null && !promotedAssetIdsInFilter.has(asset.id)) {
      continue
    }
    items.push({
      key: `asset-${asset.id}`,
      kind: 'asset',
      asset,
      imageUrl: assetImageUrl(asset),
      alt: assetLabel(asset),
      title: `${roleLabel(asset.role)} · v${asset.version}`,
      applicability:
        category.value === 'character' && asset.role !== 'identity_face'
          ? applicabilityLabel(asset)
          : null,
      status: asset.status === 'approved' ? 'approved' : 'draft',
    })
  }

  return items
})

const handleBatchFilterChange = (taskId: number | null) => {
  const normalized = taskId ?? null
  batchTaskFilter.value = normalized
  selectedTaskId.value = normalized ?? latestScopedTask()?.id ?? null
  void syncLocation(selectedOwner.value, normalized)
}

const loadReuseCandidates = async (sourceId: number | null) => {
  const current = drawingScope.current
  if (!current || !sourceId) {
    reuseCandidates.value = []
    reuseSelectedIds.value = []
    return
  }
  reuseLoading.value = true
  reuseSelectedIds.value = []
  try {
    reuseCandidates.value = await listReusableReferences(current.id, sourceId)
  } catch (error) {
    reuseCandidates.value = []
    ElMessage.error(apiErrorMessage(error, t, t('referenceLibrary.errors.load')))
  } finally {
    reuseLoading.value = false
  }
}

const openReuseDialog = () => {
  const firstSource = otherDrawingVersions.value[0]?.id ?? null
  reuseSourceId.value = firstSource
  reuseSelectedIds.value = []
  reuseDialogVisible.value = true
  void loadReuseCandidates(firstSource)
}

const submitReuse = async () => {
  const current = drawingScope.current
  if (!current || !reuseSourceId.value || reuseSelectedIds.value.length === 0 || reuseSubmitting.value) {
    return
  }
  reuseSubmitting.value = true
  try {
    await reuseReferences(current.id, reuseSourceId.value, reuseSelectedIds.value)
    reuseDialogVisible.value = false
    ElMessage.success(t('workbench.reuseDone'))
    emit('changed')
    await refresh()
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('referenceLibrary.errors.save')))
  } finally {
    reuseSubmitting.value = false
  }
}

const taskRoles = (task: ReferenceTask) =>
  task.selected_roles?.length
    ? task.selected_roles
    : (Object.keys(task.prompts || {}) as ReferenceRole[])

const scopedTasks = computed(() =>
  currentTasks.value.filter(
    (task) =>
      category.value !== 'character' ||
      selectedOutfitScope.value < 0 ||
      taskRoles(task).some((role) => matchesOutfitScope(role, task.outfit_variant_id)),
  ),
)

const outfitById = computed(() => new Map(props.outfits.map((outfit) => [outfit.id, outfit])))

const outfitScopeOptions = computed(() => {
  const knownIds = new Set([
    ...currentAssets.value.map((asset) => asset.outfit_variant_id),
    ...currentTasks.value.map((task) => task.outfit_variant_id),
  ])
  return props.outfits
    .filter(
      (outfit) =>
        outfit.character_id === selectedOwner.value?.characterId &&
        (outfit.status !== 'archived' || knownIds.has(outfit.id)),
    )
    .map((outfit) => ({
      id: outfit.id,
      status: outfit.status,
      label: outfitLabel(outfit),
      approvedCount: currentAssets.value.filter(
        (asset) =>
          asset.status === 'approved' &&
          asset.role !== 'identity_face' &&
          asset.outfit_variant_id === outfit.id,
      ).length,
    }))
})

const selectedOutfitVariant = computed<OutfitVariant | null>(() => {
  if (category.value !== 'character' || selectedOutfitScope.value <= 0) return null
  return outfitById.value.get(selectedOutfitScope.value) ?? null
})

const isSelectedOutfitDraft = computed(() => selectedOutfitVariant.value?.status === 'draft')

const confirmSelectedDraftOutfit = () => {
  const outfit = selectedOutfitVariant.value
  if (!outfit || outfit.status !== 'draft') return
  emit('approveOutfit', outfit.id)
}

const latestScopedTask = () =>
  scopedTasks.value.find(
    (task) =>
      selectedOutfitScope.value >= 0 &&
      (task.outfit_variant_id ?? 0) === selectedOutfitScope.value &&
      taskRoles(task).some((role) => role !== 'identity_face'),
  ) ?? scopedTasks.value[0]

const roleLabelKeyMap = computed(
  () =>
    new Map(
      catalog.value.flatMap((item) =>
        item.roles.map((entry) => [entry.role, entry.label_key] as const),
      ),
    ),
)
const roleLabel = (role: string) =>
  t(roleLabelKeyMap.value.get(role as ReferenceRole) || `visualSettings.roleLabels.${role}`)

const statusType = (status: string) =>
  status === 'succeeded' || status === 'approved'
    ? 'success'
    : status === 'failed'
      ? 'danger'
      : 'info'
const taskProgress = (task: ReferenceTask) =>
  task.progress.total
    ? Math.min(
        100,
        Math.round(
          (((task.progress.completed || 0) + (task.progress.failed || 0)) / task.progress.total) *
            100,
        ),
      )
    : 0

const characterLabelById = computed(
  () => new Map(props.characters.map((item) => [item.id, item.label])),
)
const sceneNameById = computed(() => new Map(props.scenes.map((item) => [item.id, item.name])))
const propNameById = computed(() => new Map(props.propsList.map((item) => [item.id, item.name])))
const assetLabel = (asset: VisualAsset) => {
  const ownerName =
    asset.entity_type === 'character' && asset.character_id !== null
      ? characterLabelById.value.get(asset.character_id)
      : asset.entity_type === 'scene' && asset.scene_id !== null
        ? sceneNameById.value.get(asset.scene_id)
        : asset.entity_type === 'prop' && asset.prop_id !== null
          ? propNameById.value.get(asset.prop_id)
          : undefined
  return `${ownerName || t(`referenceLibrary.categories.${asset.entity_type}`)} · ${roleLabel(asset.role)} · v${asset.version}`
}

const slotThumbnailAlt = (role: ReferenceRole, asset: VisualAsset) =>
  `${selectedOwner.value?.name || t(`referenceLibrary.categories.${category.value}`)} · ${roleLabel(role)} · v${asset.version}`

const outfitName = (id: number) => {
  const outfit = outfitById.value.get(id)
  return outfit ? outfitLabel(outfit) : t('referenceLibrary.selectedOutfit')
}
const applicabilityLabel = (asset: VisualAsset) =>
  asset.outfit_variant_id ? outfitName(asset.outfit_variant_id) : t('referenceLibrary.anyOutfit')

const quickOwners = computed(() =>
  owners.value.map((owner) => ({ ...owner, approvedCount: approvedCount(owner) })),
)
const availableAssetById = computed(
  () => new Map(availableAssets.value.map((asset) => [asset.id, asset])),
)
// 转存关联不会在撤回时删除；主页面和弹窗都以素材当前状态判断是否已确认。
const referenceImageStatus = (image: ReferenceImage) =>
  (image.promoted_asset_id
    ? availableAssetById.value.get(image.promoted_asset_id)?.status
    : undefined) ??
  image.promoted_asset_status ??
  (image.promoted_asset_id ? 'approved' : 'draft')

const quickAssets = computed<QuickReferenceImage[]>(() =>
  currentAssets.value
    .filter(
      (asset) =>
        activeCategoryRoles.value.includes(asset.role as ReferenceRole) &&
        matchesOutfitScope(asset.role, asset.outfit_variant_id),
    )
    .map((asset) => ({
      key: `asset-${asset.id}`,
      imageUrl: assetImageUrl(asset),
      label: `${roleLabel(asset.role)} · v${asset.version}`,
      applicability:
        category.value === 'character' && asset.role !== 'identity_face'
          ? applicabilityLabel(asset)
          : null,
      approved: asset.status === 'approved',
      canApprove: asset.status === 'draft',
      target: { kind: 'asset', id: asset.id },
    })),
)

const quickCandidates = computed<QuickReferenceImage[]>(() => {
  const task = displayedTask.value
  if (!task) return []
  return task.candidates.flatMap((candidate) =>
    activeCategoryRoles.value
      .filter((role) => matchesOutfitScope(role, task.outfit_variant_id))
      .flatMap((role) => {
        const run = candidate.roles[role]
        return (run?.images || []).map((image) => ({
          key: `image-${image.id}`,
          imageUrl: image.object_url,
          label: t('referenceLibrary.quick.candidate', {
            index: candidate.candidate_index,
            role: roleLabel(role),
          }),
          applicability:
            category.value === 'character' && role !== 'identity_face'
              ? task.outfit_variant_id
                ? outfitName(task.outfit_variant_id)
                : t('referenceLibrary.anyOutfit')
              : null,
          approved: referenceImageStatus(image) === 'approved',
          canApprove: referenceImageStatus(image) === 'draft' && run?.status === 'succeeded',
          target: { kind: 'image' as const, id: image.id, taskId: task.id },
        }))
      }),
  )
})

const dismissDownstreamStaleNotice = () => {
  downstreamStaleNotice.value = false
}

const syncLocation = (owner: ReferenceOwner | null, taskId: number | null = null) => {
  if (props.projectId === null || route.path !== '/visual-settings') return
  const query = {
    ...route.query,
    tab: 'references',
    reference_category: category.value,
    script_id: props.scriptId ? String(props.scriptId) : undefined,
    character_id: owner?.characterId ? String(owner.characterId) : undefined,
    scene_id: owner?.sceneId ? String(owner.sceneId) : undefined,
    prop_id: owner?.propId ? String(owner.propId) : undefined,
    reference_outfit_id:
      owner?.category === 'character' && selectedOutfitScope.value >= 0
        ? String(selectedOutfitScope.value)
        : undefined,
    reference_task_id: taskId ? String(taskId) : undefined,
    reference_task_kind: taskId ? 'referenceImage' : undefined,
  }
  return router.replace({ query })
}

const applyLocation = () => {
  const requestedCategory = String(route.query.reference_category || '')
  if (categories.value.includes(requestedCategory as ReferenceCategory)) {
    category.value = requestedCategory as ReferenceCategory
  }
  const characterId = Number(route.query.character_id)
  const sceneId = Number(route.query.scene_id)
  const propId = Number(route.query.prop_id)
  const requestedTaskId = Number(route.query.reference_task_id)
  const requestedOutfitId =
    route.query.reference_outfit_id == null ? -1 : Number(route.query.reference_outfit_id)
  if (sceneId > 0) {
    category.value = 'scene'
    selectedOwnerKey.value = `scene:${sceneId}`
  } else if (propId > 0) {
    category.value = 'prop'
    selectedOwnerKey.value = `prop:${propId}`
  } else if (characterId > 0) {
    category.value = 'character'
    selectedOwnerKey.value = `character:${characterId}`
  } else if (requestedTaskId > 0) {
    const exactTask = tasks.value.find(
      (task) => task.id === requestedTaskId && task.project_id === props.projectId,
    )
    if (exactTask) {
      category.value = exactTask.entity_type
      selectedOwnerKey.value =
        exactTask.entity_type === 'character'
          ? `character:${exactTask.character_id}`
          : exactTask.entity_type === 'scene'
            ? `scene:${exactTask.scene_id}`
            : `prop:${exactTask.prop_id}`
    } else {
      selectedOwnerKey.value = null
    }
  } else if (!owners.value.some((owner) => owner.key === selectedOwnerKey.value)) {
    selectedOwnerKey.value = owners.value[0]?.key ?? null
  }
  selectedOutfitScope.value =
    category.value === 'character' && Number.isInteger(requestedOutfitId) && requestedOutfitId >= 0
      ? requestedOutfitId
      : -1
  batchTaskFilter.value =
    requestedTaskId > 0 && currentTasks.value.some((task) => task.id === requestedTaskId)
      ? requestedTaskId
      : null
  selectedTaskId.value =
    requestedTaskId > 0
      ? currentTasks.value.some((task) => task.id === requestedTaskId)
        ? requestedTaskId
        : null
      : (latestScopedTask()?.id ?? null)
}

const findKnownTask = (taskId: number) =>
  tasks.value.find((item) => item.id === taskId) ??
  batchContext.value?.taskUpdates.find((item) => item.id === taskId) ??
  knownTasks.get(taskId) ??
  null

const receiveTask = (task: ReferenceTask, scriptTaskId: number | null, terminal = false) => {
  knownTasks.set(task.id, task)
  if (
    batchContext.value?.projectId === task.project_id &&
    batchContext.value.taskUpdates.some((item) => item.id === task.id)
  ) {
    batchContext.value.taskUpdates = [
      task,
      ...batchContext.value.taskUpdates.filter((item) => item.id !== task.id),
    ]
  }
  taskScriptContexts.set(task.id, scriptTaskId)
  emit('task', task, scriptTaskId)
  if (task.project_id === props.projectId) {
    tasks.value = [task, ...tasks.value.filter((item) => item.id !== task.id)].sort(
      (a, b) => b.id - a.id,
    )
    if (terminal) emit('changed')
  }
}

const refreshWatchedTask = async (taskId: number, terminal: boolean) => {
  const sequence = (taskRefreshSequences.get(taskId) ?? 0) + 1
  taskRefreshSequences.set(taskId, sequence)
  try {
    const updated = await getReferenceTask(taskId)
    if (libraryDisposed || taskRefreshSequences.get(taskId) !== sequence) return
    receiveTask(updated, taskScriptContexts.get(taskId) ?? null, terminal)
  } catch (error) {
    if (!libraryDisposed && taskRefreshSequences.get(taskId) === sequence && terminal) {
      ElMessage.error(apiErrorMessage(error, t, t('referenceLibrary.errors.stream')))
    }
  }
}

const referenceWatchers = useTargetJobWatchers('reference_generation_task', {
  reducer: reduceReferenceGenerationEvent,
  initialState: (taskId) => createReferenceGenerationRunState(findKnownTask(taskId)),
  onEvent: (taskId, event, runState) => {
    const existing = findKnownTask(taskId)
    if (existing) {
      receiveTask(
        applyReferenceRunToTask(existing, runState),
        taskScriptContexts.get(taskId) ?? null,
        false,
      )
    }
    // 候选图在单次 progress 后即落库，回读任务快照以展示最新候选图；done 交由 onDone 统一终态同步。
    if (event.type === 'progress') {
      void refreshWatchedTask(taskId, false)
    }
  },
  onDone: (taskId, _job, runState) => {
    const existing = findKnownTask(taskId)
    if (existing) {
      receiveTask(
        applyReferenceRunToTask(existing, runState),
        taskScriptContexts.get(taskId) ?? null,
        false,
      )
    }
    void refreshWatchedTask(taskId, true)
  },
  onError: (_taskId, error) => {
    ElMessage.error(apiErrorMessage(error, t, t('referenceLibrary.errors.stream')))
  },
})

const watchTask = (
  task: ReferenceTask,
  scriptId = props.scriptId,
  explicitJob?: BackgroundJob | null,
) => {
  knownTasks.set(task.id, task)
  taskScriptContexts.set(task.id, scriptId)
  referenceWatchers.watch(task.id, explicitJob)
}

const refresh = async () => {
  const projectId = props.projectId
  const scriptId = props.scriptId
  const requestedTaskId = Number(route.query.reference_task_id)
  const requestedScriptId = Number(route.query.script_id)
  const token = ++loadSequence
  if (projectId === null) return
  loading.value = true
  try {
    const [nextCatalog, nextTasks] = await Promise.all([
      listReferenceCategories(),
      listReferenceTasks(projectId),
      jobsStore
        .fetchActiveJobs({ projectId, targetType: 'reference_generation_task' })
        .catch(() => []),
    ])
    nextTasks.forEach((task) => {
      knownTasks.set(task.id, task)
      const requestedContext =
        requestedTaskId === task.id && requestedScriptId > 0 ? requestedScriptId : null
      emit(
        'task',
        task,
        taskScriptContexts.has(task.id) ? taskScriptContexts.get(task.id)! : requestedContext,
      )
    })
    if (token !== loadSequence || projectId !== props.projectId) return
    catalog.value = nextCatalog
    catalogFailed.value = false
    tasks.value = nextTasks
    applyLocation()
    nextTasks
      .filter(
        (task) =>
          ['pending', 'running'].includes(task.status) ||
          jobsStore.getActiveJobForTarget('reference_generation_task', task.id) !== null,
      )
      .sort((a, b) => Number(b.status === 'running') - Number(a.status === 'running'))
      .forEach((task) =>
        watchTask(
          task,
          taskScriptContexts.has(task.id)
            ? taskScriptContexts.get(task.id)!
            : requestedTaskId === task.id
              ? scriptId
              : null,
          jobsStore.getActiveJobForTarget('reference_generation_task', task.id),
        ),
      )
  } catch (error) {
    if (token === loadSequence && projectId === props.projectId) {
      catalogFailed.value = true
      catalog.value = []
      ElMessage.error(apiErrorMessage(error, t, t('referenceLibrary.errors.load')))
    }
  } finally {
    if (token === loadSequence) loading.value = false
  }
}

const selectCategory = (value: ReferenceCategory) => {
  category.value = value
  selectedOutfitScope.value = -1
  batchTaskFilter.value = null
  selectedOwnerKey.value = owners.value[0]?.key ?? null
  selectedTaskId.value = currentTasks.value[0]?.id ?? null
  return syncLocation(selectedOwner.value)
}

const selectOwner = (key: string) => {
  selectedOwnerKey.value = key
  selectedOutfitScope.value = -1
  batchTaskFilter.value = null
  selectedTaskId.value = currentTasks.value[0]?.id ?? null
  return syncLocation(selectedOwner.value)
}

const resetQuickPicker = () => {
  quickSession += 1
  quickDialog.value = false
  quickSelectedImageKey.value = null
  quickConfirming.value = false
  quickReachedEnd.value = false
}

const openQuickPicker = () => {
  if (
    props.projectId === null ||
    loading.value ||
    catalogFailed.value ||
    !selectedOwner.value ||
    locationUnavailable.value
  ) {
    return
  }
  quickSession += 1
  quickSelectedImageKey.value = null
  quickReachedEnd.value = false
  quickDialog.value = true
  selectedTaskId.value = latestScopedTask()?.id ?? null
  void syncLocation(selectedOwner.value, selectedTaskId.value)
}

const closeQuickPicker = () => {
  if (!quickConfirming.value) resetQuickPicker()
}
const quickChangeCategory = (value: ReferenceCategory) => {
  if (!quickConfirming.value && !loading.value && categories.value.includes(value)) {
    return selectCategory(value)
  }
}
const quickChangeOwner = (key: string) => {
  if (!quickConfirming.value && !loading.value && owners.value.some((owner) => owner.key === key)) {
    return selectOwner(key)
  }
}
const quickChangeScope = () => undefined
const quickChangeOutfit = (scope: number) => {
  if (
    quickConfirming.value ||
    loading.value ||
    category.value !== 'character' ||
    (![-1, 0].includes(scope) && !outfitScopeOptions.value.some((option) => option.id === scope))
  ) {
    return
  }
  selectedOutfitScope.value = scope
  batchTaskFilter.value = null
  selectedTaskId.value = latestScopedTask()?.id ?? null
  return syncLocation(selectedOwner.value, selectedTaskId.value)
}
const moveQuickOutfit = (direction: -1 | 1) => {
  const ids = [0, ...outfitScopeOptions.value.map((option) => option.id)]
  const index = ids.indexOf(selectedOutfitScope.value)
  const next = ids[index + direction]
  if (next !== undefined) return quickChangeOutfit(next)
}
const quickChangeTask = (id: number) => {
  if (quickConfirming.value || loading.value || !scopedTasks.value.some((task) => task.id === id)) {
    return
  }
  selectedTaskId.value = id
  return syncLocation(selectedOwner.value, id)
}
const quickSelectImage = (key: string) => {
  if (
    !quickConfirming.value &&
    !loading.value &&
    [...quickCandidates.value, ...quickAssets.value].some((image) => image.key === key)
  ) {
    quickSelectedImageKey.value = key
  }
}
const moveQuickOwner = (direction: -1 | 1) => {
  if (quickConfirming.value || loading.value) return
  const index = owners.value.findIndex((owner) => owner.key === selectedOwnerKey.value)
  const next = index >= 0 ? owners.value[index + direction] : undefined
  if (next) return selectOwner(next.key)
}

const openUpload = (role: ReferenceRole) => {
  if (!selectedOwner.value) return
  editorProjectId.value = props.projectId
  editorOwner.value = { ...selectedOwner.value }
  editorAssets.value = [...props.assets]
  editorOutfits.value = [...props.outfits]
  editorTools.value = [...props.tools]
  const outfitId = defaultOutfitId(editorOwner.value)
  uploadForm.role = role
  uploadForm.outfit_variant_id = role === 'identity_face' ? null : outfitId
  selectedFiles.value = []
  fileInputKey.value += 1
  uploadDialog.value = true
}

/** 只有当前任务能唯一确定造型时才预填；多个分段造型交给用户选择。 */
const defaultOutfitId = (owner: ReferenceOwner) => {
  if (owner.category !== 'character') {
    editorCurrentOutfitIds.value = []
    return null
  }
  editorCurrentOutfitIds.value = [
    ...new Set(
      (props.currentCharacters || [])
        .filter((character) => character.character_id === owner.characterId)
        .map((character) => character.outfit_variant_id)
        .filter(
          (value): value is number =>
            value !== null &&
            editorOutfits.value.some(
              (outfit) =>
                outfit.id === value &&
                outfit.character_id === owner.characterId &&
                outfit.status !== 'archived',
            ),
        ),
    ),
  ]
  const requested =
    selectedOutfitScope.value >= 0 && owner.key === selectedOwnerKey.value
      ? selectedOutfitScope.value
      : Number(route.query.outfit_variant_id)
  if (requested === 0 && selectedOutfitScope.value === 0) return null
  if (
    requested > 0 &&
    editorOutfits.value.some(
      (outfit) =>
        outfit.id === requested &&
        outfit.character_id === owner.characterId &&
        outfit.status !== 'archived',
    )
  ) {
    return requested
  }
  return editorCurrentOutfitIds.value.length === 1 ? editorCurrentOutfitIds.value[0]! : null
}

const saveUpload = async () => {
  const projectId = editorProjectId.value
  const owner = editorOwner.value
  if (projectId === null || !owner || selectedFiles.value.length === 0 || saving.value) {
    return
  }
  const selection = { ...uploadForm }
  const files = [...selectedFiles.value]
  let uploaded = 0
  let replacedApproved = false
  saving.value = true
  try {
    for (const file of files) {
      const form = new FormData()
      form.append('file', file)
      form.append('entity_type', owner.category)
      form.append('role', selection.role)
      form.append('approve', 'false')
      if (owner.characterId) form.append('character_id', String(owner.characterId))
      if (owner.sceneId) form.append('scene_id', String(owner.sceneId))
      if (owner.propId) form.append('prop_id', String(owner.propId))
      if (selection.outfit_variant_id && selection.role !== 'identity_face') {
        form.append('outfit_variant_id', String(selection.outfit_variant_id))
      }
      const created = await uploadVisualAsset(projectId, form)
      if (
        projectId === props.projectId &&
        created?.status === 'approved' &&
        willReplaceApprovedReference(availableAssets.value, created)
      ) {
        replacedApproved = true
      }
      // 每张原图独立保存；保留失败和未处理文件，重试时不重复创建成功素材。
      uploaded += 1
      selectedFiles.value = selectedFiles.value.filter((item) => item !== file)
    }
    uploadDialog.value = false
    if (replacedApproved && projectId === props.projectId) {
      downstreamStaleNotice.value = true
    }
    ElMessage.success(t('referenceLibrary.uploadedDraft'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('referenceLibrary.errors.save')))
  } finally {
    if (uploaded > 0) {
      fileInputKey.value += 1
      if (projectId === props.projectId) {
        emit('changed')
      }
    }
    saving.value = false
  }
}

const requestPayload = (): ReferenceRequest | null => {
  if (!editorOwner.value || generateForm.tool_preset_id === null) return null
  return {
    entity_type: editorOwner.value.category,
    character_id: editorOwner.value.characterId,
    scene_id: editorOwner.value.sceneId,
    prop_id: editorOwner.value.propId,
    outfit_variant_id: generateForm.outfit_variant_id ?? null,
    tool_preset_id: generateForm.tool_preset_id,
    roles: [...generateForm.roles],
    sizes: toolSupportsSize.value
      ? Object.fromEntries(
          generateForm.roles.map((role) => [role, { ...generateForm.sizes[role]! }]),
        )
      : {},
    canvas_asset_id: effectiveCanvasId.value,
    source_mode:
      generateForm.source_mode === 'auto' && !toolSupportsImages.value
        ? 'none'
        : generateForm.source_mode,
    source_asset_ids:
      generateForm.source_mode === 'manual' ? [...generateForm.source_asset_ids] : [],
    ...(generateForm.output_language ? { output_language: generateForm.output_language } : {}),
  }
}

const confirmPromptReplacement = async () => {
  if (promptBaseline.value && JSON.stringify(generateForm.prompts) !== promptBaseline.value) {
    try {
      await ElMessageBox.confirm(
        t('referenceLibrary.replacePrompts'),
        t('referenceLibrary.refreshPrompts'),
        { type: 'warning' },
      )
    } catch {
      return false
    }
  }
  return true
}

const refreshPrompts = async (confirmReplacement = true, force = false) => {
  const payload = requestPayload()
  const projectId = editorProjectId.value
  if (!payload || projectId === null || payload.roles.length === 0) return
  if (confirmReplacement && !(await confirmPromptReplacement())) return
  const token = ++promptSequence
  promptLoading.value = true
  try {
    const result = await previewReferencePrompts(projectId, {
      ...payload,
      refresh_prompts: force,
    })
    if (token !== promptSequence || !generateDialog.value || projectId !== editorProjectId.value) {
      return
    }
    generateForm.prompts = result.prompts
    promptBaseline.value = JSON.stringify(result.prompts)
  } catch (error) {
    if (token === promptSequence) {
      ElMessage.error(apiErrorMessage(error, t, t('referenceLibrary.errors.prompt')))
    }
  } finally {
    if (token === promptSequence) promptLoading.value = false
  }
}

const openGenerator = (role: ReferenceRole) => {
  if (!selectedOwner.value) return
  editorProjectId.value = props.projectId
  editorOwner.value = { ...selectedOwner.value }
  inputContextScriptId.value = props.scriptId
  editorAssets.value = [...props.assets]
  editorOutfits.value = [...props.outfits]
  editorTools.value = [...props.tools]
  const sizedTools = props.tools.filter(supportsSize)
  const defaultNegative =
    negativePresets.value.find((item) => item.is_default) ?? negativePresets.value[0] ?? null
  const initialTool =
    sizedTools.find((tool) => tool.is_default) ?? sizedTools[0] ?? props.tools[0] ?? null
  const initialTier = inferReferenceTierForTool(initialTool)
  Object.assign(generateForm, {
    tool_preset_id: initialTool?.id ?? null,
    roles: [role],
    sizes: Object.fromEntries(
      roleOptions.value.map((item) => [item, referenceSizeForTier(item, initialTier)]),
    ),
    candidate_count: 2,
    output_language: null,
    outfit_variant_id: null,
    source_mode: 'auto',
    source_asset_ids: [],
    prompts: {},
    negative_prompt_preset_id: defaultNegative?.id ?? null,
    negative_prompt: '',
  })
  generateForm.canvas_asset_id = null
  const outfitId = defaultOutfitId(editorOwner.value)
  generateForm.outfit_variant_id = role === 'identity_face' ? null : outfitId
  promptBaseline.value = ''
  negativePromptEdited.value = false
  syncGenerateNegativePromptFromPreset(true)
  advancedGeneratePanels.value = hasAdvancedGenerateIssue.value ? ['advanced'] : []
  generateDialog.value = true
  void refreshPrompts(false)
}

const configurationChanged = () => {
  promptSequence += 1
  promptLoading.value = false
  syncGenerateNegativePromptFromPreset(false)
  if (!promptBaseline.value || JSON.stringify(generateForm.prompts) === promptBaseline.value) {
    void refreshPrompts(false)
  }
}

const rolesChanged = () => {
  generateForm.roles = categoryRoles(editorOwner.value?.category ?? category.value).filter((role) =>
    generateForm.roles.includes(role),
  )
  // 保留用户手改提示词，新用途由用户主动刷新补齐，避免选择用途时静默覆盖。
  configurationChanged()
}

const submitGeneration = async () => {
  const payload = requestPayload()
  const projectId = editorProjectId.value
  if (!payload || projectId === null || !canCreate.value || submitting.value) return
  const submittedOwner = editorOwner.value ? { ...editorOwner.value } : null
  submitting.value = true
  try {
    const { job, task } = await createReferenceTask(projectId, {
      ...payload,
      candidate_count: generateForm.candidate_count,
      prompts: Object.fromEntries(
        generateForm.roles.map((role) => [role, generateForm.prompts[role] || '']),
      ),
      ...(toolSupportsNegative.value
        ? {
            negative_prompt: generateForm.negative_prompt,
            negative_prompt_preset_id: generateForm.negative_prompt_preset_id,
          }
        : {}),
    })
    jobsStore.upsertJob(job)
    receiveTask(task, inputContextScriptId.value)
    if (projectId === props.projectId && selectedOwner.value?.key === submittedOwner?.key) {
      selectedTaskId.value = task.id
      syncLocation(selectedOwner.value, task.id)
    }
    if (['pending', 'running'].includes(task.status)) {
      watchTask(task, inputContextScriptId.value, job)
    }
    generateDialog.value = false
    ElMessage.success(t('referenceLibrary.taskSubmitted'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('referenceLibrary.errors.generate')))
  } finally {
    submitting.value = false
  }
}

const openBatchGenerator = () => {
  if (props.projectId === null || catalogFailed.value || loading.value) return
  batchContext.value = JSON.parse(
    JSON.stringify({
      projectId: props.projectId,
      scriptId: props.scriptId,
      characters: props.characters,
      scenes: props.scenes,
      propsList: props.propsList,
      catalog: catalog.value,
      tools: props.tools,
      assets: props.assets,
      outfits: props.outfits,
      currentCharacters: props.currentCharacters || [],
      negativePresets: negativePresets.value,
      taskUpdates: [],
    }),
  )
}

const batchSubmitted = (createdTasks: ReferenceTask[], createdJobs: BackgroundJob[] = []) => {
  const scriptId = batchContext.value?.scriptId ?? null
  if (createdJobs.length > 0) jobsStore.upsertJobs(createdJobs)
  const jobByTaskId = new Map(createdJobs.map((job) => [job.target_id, job]))
  if (batchContext.value) {
    batchContext.value.taskUpdates = [
      ...batchContext.value.taskUpdates,
      ...createdTasks.filter(
        (task) =>
          task.project_id === batchContext.value!.projectId &&
          !batchContext.value!.taskUpdates.some((existing) => existing.id === task.id),
      ),
    ]
  }
  for (const task of createdTasks) {
    receiveTask(task, scriptId)
    if (['pending', 'running'].includes(task.status)) {
      watchTask(
        task,
        scriptId,
        jobByTaskId.get(task.id) ??
          jobsStore.getActiveJobForTarget('reference_generation_task', task.id),
      )
    }
  }
  const ownerTasks = createdTasks.filter(
    (task) =>
      task.entity_type === selectedOwner.value?.category &&
      (task.entity_type === 'character'
        ? task.character_id === selectedOwner.value?.characterId
        : task.entity_type === 'scene'
          ? task.scene_id === selectedOwner.value?.sceneId
          : task.prop_id === selectedOwner.value?.propId),
  )
  const current =
    ownerTasks.find(
      (task) =>
        task.entity_type === 'character' &&
        selectedOutfitScope.value >= 0 &&
        (task.outfit_variant_id ?? 0) === selectedOutfitScope.value &&
        taskRoles(task).some((role) => role !== 'identity_face'),
    ) ??
    ownerTasks.find(
      (task) =>
        task.entity_type !== 'character' ||
        selectedOutfitScope.value < 0 ||
        taskRoles(task).some((role) => matchesOutfitScope(role, task.outfit_variant_id)),
    )
  if (current?.project_id === props.projectId) {
    selectedTaskId.value = current.id
    syncLocation(selectedOwner.value, current.id)
  }
}

const runAction = async (key: string, action: () => Promise<unknown>, reportError = () => true) => {
  if (busyIds.value.includes(key)) return false
  busyIds.value.push(key)
  try {
    await action()
    return true
  } catch (error) {
    if (reportError()) ElMessage.error(apiErrorMessage(error, t, t('referenceLibrary.errors.save')))
    return false
  } finally {
    busyIds.value = busyIds.value.filter((item) => item !== key)
  }
}

const syncAssetApproval = (approved: VisualAsset) => {
  if (libraryDisposed || approved.project_id !== props.projectId) return
  // 接口已原子撤回同槽旧图，立即同步两边状态，避免等待父页面刷新时仍显示多个确认入口。
  for (const asset of availableAssets.value) {
    if (
      asset.id !== approved.id &&
      asset.status === 'approved' &&
      sameReferenceSlot(asset, approved)
    ) {
      approvedAssets.value[asset.id] = { ...asset, status: 'draft', approved_at: null }
    }
  }
  approvedAssets.value[approved.id] = approved
  for (const task of tasks.value.filter((item) => item.project_id === approved.project_id)) {
    for (const candidate of task.candidates) {
      for (const run of Object.values(candidate.roles)) {
        if (!run) continue
        for (const image of run.images) {
          const asset = image.promoted_asset_id
            ? approvedAssets.value[image.promoted_asset_id]
            : null
          if (asset) image.promoted_asset_status = asset.status
        }
        run.review_status = run.images.some((image) => referenceImageStatus(image) === 'approved')
          ? 'approved'
          : 'draft'
      }
    }
  }
}

const persistAssetApproval = async (asset: VisualAsset) => {
  const replaced = willReplaceApprovedReference(availableAssets.value, asset)
  const approved = await setVisualAssetStatus(asset.id, 'approved')
  const replacedByResult = replaced || willReplaceApprovedReference(availableAssets.value, approved)
  syncAssetApproval(approved)
  if (!libraryDisposed && approved.project_id === props.projectId && replacedByResult) {
    downstreamStaleNotice.value = true
  }
  return approved
}

const persistImageApproval = async (imageId: number, task: ReferenceTask) => {
  const approved = await approveReferenceImage(imageId)
  if (!libraryDisposed && approved.project_id === props.projectId) {
    const replaced = willReplaceApprovedReference(availableAssets.value, approved)
    const current = tasks.value.find(
      (item) => item.id === task.id && item.project_id === props.projectId,
    )
    current?.candidates.forEach((candidate) =>
      Object.values(candidate.roles).forEach((run) => {
        const image = run?.images.find((item) => item.id === imageId)
        if (image && run) {
          image.promoted_asset_id = approved.id
          image.promoted_asset_status = 'approved'
        }
      }),
    )
    syncAssetApproval(approved)
    if (replaced) {
      downstreamStaleNotice.value = true
    }
  }
  return approved
}

const approveAsset = (asset: VisualAsset) =>
  runAction(`asset-${asset.id}`, async () => {
    await persistAssetApproval(asset)
    if (asset.project_id === props.projectId) emit('changed')
  })

const archiveAsset = async (asset: VisualAsset) => {
  if (asset.status === 'approved') {
    try {
      await ElMessageBox.confirm(
        t('referenceLibrary.archiveApprovedConfirm'),
        t('visualSettings.archive'),
        { type: 'warning' },
      )
    } catch {
      return
    }
  }
  await runAction(`archive-asset-${asset.id}`, async () => {
    const archived = await setVisualAssetStatus(asset.id, 'archived')
    approvedAssets.value[asset.id] = archived
    ElMessage.success(t('referenceLibrary.archivedSuccess'))
    if (asset.project_id === props.projectId) emit('changed')
  })
}

const approveImage = (imageId: number, task: ReferenceTask) =>
  runAction(`image-${imageId}`, async () => {
    await persistImageApproval(imageId, task)
    if (task.project_id === props.projectId) {
      emit('changed')
      await refresh()
    }
  })

/** 确认与定位按顺序执行；失败或上下文变化都不能触发下一对象的切换。 */
const confirmQuickImage = async (key: string | null = quickSelectedImageKey.value) => {
  const image = [...quickCandidates.value, ...quickAssets.value].find((item) => item.key === key)
  const task = image?.target.kind === 'image' ? displayedTask.value : null
  const asset =
    image?.target.kind === 'asset'
      ? currentAssets.value.find((item) => item.id === image.target.id)
      : null
  if (
    !quickDialog.value ||
    quickConfirming.value ||
    loading.value ||
    locationUnavailable.value ||
    !image?.canApprove ||
    (!task && !asset)
  ) {
    return
  }
  quickSelectedImageKey.value = image.key
  const context = {
    session: quickSession,
    projectId: props.projectId,
    scriptId: props.scriptId,
    category: category.value,
    ownerKey: selectedOwnerKey.value,
    outfitScope: selectedOutfitScope.value,
    taskId: selectedTaskId.value,
  }
  const sessionActive = () =>
    !libraryDisposed &&
    quickDialog.value &&
    quickSession === context.session &&
    props.projectId === context.projectId &&
    props.scriptId === context.scriptId
  const selectionActive = () =>
    sessionActive() &&
    category.value === context.category &&
    selectedOwnerKey.value === context.ownerKey &&
    selectedOutfitScope.value === context.outfitScope &&
    selectedTaskId.value === context.taskId
  quickConfirming.value = true
  try {
    const succeeded = await runAction(
      image.key,
      () => (asset ? persistAssetApproval(asset) : persistImageApproval(image.target.id, task!)),
      selectionActive,
    )
    if (!succeeded) return
    if (!selectionActive()) {
      if (!libraryDisposed && props.projectId === context.projectId) emit('changed')
      return
    }
    quickSelectedImageKey.value = null
    // 先完成路由定位，再触发父页面刷新，避免旧定位把自动切换退回上一对象。
    await syncLocation(selectedOwner.value, selectedTaskId.value)
    if (!selectionActive()) return
    const index = owners.value.findIndex((owner) => owner.key === context.ownerKey)
    const next = index >= 0 ? owners.value[index + 1] : undefined
    if (context.category !== 'character' && next) await selectOwner(next.key)
    else if (index === owners.value.length - 1) quickReachedEnd.value = true
    if (!sessionActive()) return
    emit('changed')
    ElMessage.success(t('referenceLibrary.quick.confirmed'))
    await refresh()
  } finally {
    if (quickSession === context.session) quickConfirming.value = false
  }
}

const taskAction = (task: ReferenceTask, resume: boolean) =>
  runAction(`task-${task.id}`, async () => {
    const scriptId = taskScriptContexts.get(task.id) ?? props.scriptId
    if (resume) {
      const { job, task: updated } = await continueReferenceTask(task.id)
      jobsStore.upsertJob(job)
      receiveTask(updated, scriptId)
      watchTask(updated, scriptId, job)
      return
    }
    await referenceWatchers.suspend(task.id)
    const updated = await getReferenceTask(task.id)
    receiveTask(updated, scriptId)
  })

watch(
  () => props.projectId,
  () => {
    resetQuickPicker()
    approvedAssets.value = {}
    downstreamStaleNotice.value = false
    focusRefreshThrottle.reset()
    loadSequence += 1
    const batchIds = new Set(batchContext.value?.taskUpdates.map((task) => task.id) || [])
    referenceWatchers.stopAll(batchIds)
    tasks.value = []
    selectedOwnerKey.value = null
    selectedTaskId.value = null
    void refresh()
  },
  { immediate: true },
)
watch(
  () => props.scriptId,
  () => {
    resetQuickPicker()
    downstreamStaleNotice.value = false
  },
)
watch(
  () => props.assets,
  () => {
    approvedAssets.value = {}
  },
)
watch(
  [category, selectedOwnerKey, selectedOutfitScope, selectedTaskId],
  () => {
    quickSelectedImageKey.value = null
    quickReachedEnd.value = false
  },
  { flush: 'sync' },
)
watch(() => props.characters, applyLocation)
watch(() => props.scenes, applyLocation)
watch(() => props.propsList, applyLocation)
watch(
  () => route.query,
  () => {
    if (!loading.value) applyLocation()
  },
)
watch(generateDialog, (value) => {
  if (!value) {
    promptSequence += 1
    promptLoading.value = false
  }
})
watch(hasAdvancedGenerateIssue, (hasIssue) => {
  if (generateDialog.value && hasIssue && !advancedGeneratePanels.value.includes('advanced')) {
    advancedGeneratePanels.value = ['advanced']
  }
})

const refreshLibrary = async () => {
  // 素材归属与确认状态由父页面加载，用户刷新时同步更新图片列表。
  emit('changed')
  await refresh()
}

/** 窗口回焦节流刷新（>=1500ms 冷却），避免高频切窗引发并发请求风暴。 */
const handleWindowFocus = () => {
  if (libraryDisposed || loading.value || props.projectId === null) return
  if (!focusRefreshThrottle.shouldTrigger()) return
  focusRefreshThrottle.markTriggered()
  void refreshLibrary()
}

onMounted(() => {
  void loadNegativePresets()
  if (typeof window !== 'undefined') window.addEventListener('focus', handleWindowFocus)
})
onBeforeUnmount(() => {
  libraryDisposed = true
  resetQuickPicker()
  loadSequence += 1
  promptSequence += 1
  referenceWatchers.stopAll()
  if (typeof window !== 'undefined') window.removeEventListener('focus', handleWindowFocus)
})
</script>

<template>
  <section class="reference-library sheet" v-loading="loading">
    <div class="library-heading">
      <div class="title-with-info">
        <h2>{{ t('referenceLibrary.title') }}</h2>
        <InfoTip
          :content="t('referenceLibrary.description')"
          :label="t('referenceLibrary.title')"
        />
      </div>
      <div class="library-heading__actions">
        <el-button
          type="primary"
          :class="{
            'ai-gradient-button': canOpenBatch && !generateDialog && !batchContext && !quickDialog,
          }"
          :icon="MagicStick"
          :disabled="!canOpenBatch"
          @click="openBatchGenerator"
        >
          {{ t('referenceLibrary.batch.title') }}
        </el-button>
        <el-button
          type="primary"
          plain
          :icon="Check"
          :disabled="
            projectId === null || loading || catalogFailed || !selectedOwner || locationUnavailable
          "
          @click="openQuickPicker"
        >
          {{ t('referenceLibrary.quick.title') }}
        </el-button>
        <el-button
          v-if="drawingScope.hasMultipleVersions"
          :icon="CopyDocument"
          :disabled="projectId === null || loading"
          @click="openReuseDialog"
        >
          {{ t('referenceLibrary.copyFromOtherVersion') }}
        </el-button>
        <el-button :icon="Refresh" @click="refreshLibrary">
          {{ t('referenceLibrary.refresh') }}
        </el-button>
      </div>
    </div>

    <div
      v-if="downstreamStaleNotice"
      class="downstream-stale-banner"
      role="status"
      aria-live="polite"
    >
      <div class="downstream-stale-banner__copy">
        <el-icon class="downstream-stale-banner__icon" aria-hidden="true">
          <WarningFilled />
        </el-icon>
        <div>
          <strong>{{ t('referenceLibrary.replaceStaleTitle') }}</strong>
          <p>{{ t('referenceLibrary.replaceStaleHint') }}</p>
        </div>
      </div>
      <div class="downstream-stale-banner__actions">
        <RouterLink :to="recompileSpecsLocation" class="downstream-stale-banner__link">
          <span>{{ t('referenceLibrary.goRecompile') }}</span>
          <el-icon class="btn-trailing-icon" aria-hidden="true"><ArrowRight /></el-icon>
        </RouterLink>
        <el-button link size="small" @click="dismissDownstreamStaleNotice">
          {{ t('referenceLibrary.dismissNotice') }}
        </el-button>
      </div>
    </div>

    <EmptyGuidance
      v-if="projectId !== null && !loading && tools.length === 0"
      kind="missing-image-tool"
      compact
      class="library-tool-guidance"
    />

    <el-alert
      v-if="catalogFailed"
      type="warning"
      :closable="false"
      :title="t('referenceLibrary.catalogFailed')"
    />
    <el-alert
      v-if="locationUnavailable"
      type="warning"
      :closable="false"
      :title="t('visualSettings.errors.targetUnavailable')"
    />

    <!-- Master-Detail 双栏布局：左对象目录总览 + 右当前槽位与统一候选池 -->
    <div class="library-shell">
      <aside class="library-directory" :aria-label="t('referenceLibrary.categoriesLabel')">
        <div class="category-tabs" role="tablist" :aria-label="t('referenceLibrary.categoriesLabel')">
          <button
            v-for="cat in directoryCategories"
            :key="cat"
            type="button"
            role="tab"
            class="category-tabs__btn"
            :class="{ 'is-active': category === cat }"
            :aria-selected="category === cat"
            @click="selectCategory(cat)"
          >
            <span>{{ t(`referenceLibrary.categories.${cat}`) }}</span>
            <span class="category-tabs__count tabular">{{ categoryCounts[cat] }}</span>
          </button>
        </div>

        <el-empty
          v-if="owners.length === 0"
          :image-size="48"
          :description="
            t(
              category === 'character'
                ? 'referenceLibrary.noCharacters'
                : 'referenceLibrary.noSubjects',
            )
          "
        />
        <div v-else class="directory-list">
          <button
            v-for="owner in owners"
            :key="owner.key"
            type="button"
            class="directory-item"
            :class="{ 'is-active': selectedOwnerKey === owner.key }"
            @click="selectOwner(owner.key)"
          >
            <span class="directory-item__avatar">
              <img
                v-if="ownerDirectoryMeta.get(owner.key)?.coverUrl"
                :src="thumbnailUrl(ownerDirectoryMeta.get(owner.key)!.coverUrl!, 160)"
                loading="lazy"
                decoding="async"
                :alt="owner.name"
              />
              <span v-else>{{ owner.name.slice(0, 1) }}</span>
            </span>
            <span class="directory-item__name">{{ owner.name }}</span>
            <span
              class="directory-item__progress tabular"
              :class="
                ownerDirectoryMeta.get(owner.key)?.ready
                  ? 'is-ready'
                  : (ownerDirectoryMeta.get(owner.key)?.covered ?? 0) > 0
                    ? 'is-partial'
                    : 'is-missing'
              "
            >
              {{ ownerDirectoryMeta.get(owner.key)?.covered ?? 0 }}/{{
                ownerDirectoryMeta.get(owner.key)?.total ?? 1
              }}
            </span>
          </button>
        </div>
      </aside>

      <div class="library-detail">
        <el-empty
          v-if="!selectedOwner"
          :image-size="60"
          :description="
            t(
              category === 'character'
                ? 'referenceLibrary.noCharacters'
                : 'referenceLibrary.noSubjects',
            )
          "
        />

        <template v-else>
          <header class="detail-header">
            <div class="detail-header__identity">
              <h3 class="detail-header__title">{{ selectedOwner.name }}</h3>
              <div
                v-if="category === 'character'"
                class="scope-pills"
                role="group"
                :aria-label="t('referenceLibrary.applicability')"
              >
                <button
                  type="button"
                  class="scope-pill"
                  :class="{ 'is-active': selectedOutfitScope === -1 }"
                  @click="quickChangeOutfit(-1)"
                >
                  {{ t('referenceLibrary.allOutfits') }}
                </button>
                <button
                  type="button"
                  class="scope-pill"
                  :class="{ 'is-active': selectedOutfitScope === 0 }"
                  @click="quickChangeOutfit(0)"
                >
                  {{ t('referenceLibrary.anyOutfit') }}
                </button>
                <button
                  v-for="option in outfitScopeOptions"
                  :key="option.id"
                  type="button"
                  class="scope-pill"
                  :class="{ 'is-active': selectedOutfitScope === option.id }"
                  @click="quickChangeOutfit(option.id)"
                >
                  {{ option.label }}
                </button>
              </div>
              <div v-if="isSelectedOutfitDraft && selectedOutfitVariant" class="draft-outfit-inline">
                <span class="draft-outfit-inline__notice">
                  {{ t('referenceLibrary.draftOutfitNotice') }}
                </span>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :icon="Check"
                  :loading="approvingOutfitId === selectedOutfitVariant.id"
                  @click="confirmSelectedDraftOutfit"
                >
                  {{ t('referenceLibrary.confirmOutfitNow') }}
                </el-button>
              </div>
            </div>
            <div class="detail-header__actions">
              <el-button
                size="small"
                :icon="Upload"
                :disabled="!activeCategoryRoles.length"
                @click="openUpload(activeCategoryRoles[0]!)"
              >
                {{ t('referenceLibrary.upload') }}
              </el-button>
              <el-button
                size="small"
                type="primary"
                plain
                :icon="MagicStick"
                :disabled="tools.length === 0 || !activeCategoryRoles.length"
                @click="openGenerator(activeCategoryRoles[0]!)"
              >
                {{ t('referenceLibrary.generate') }}
              </el-button>
            </div>
          </header>

          <!-- 区域 A：当前已启用参考图槽位 -->
          <div class="section-subhead">
            <h4>{{ t('referenceLibrary.activeSlotsTitle') }}</h4>
          </div>
          <div class="role-grid" :class="{ 'role-grid--single': activeCategoryRoles.length === 1 }">
            <article v-for="role in activeCategoryRoles" :key="role" class="role-card">
              <div class="role-card__header">
                <strong>{{ roleLabel(role) }}</strong>
                <span v-if="(approvedSlotMap.get(role)?.length ?? 0) > 0" class="count-pill tabular">
                  {{ approvedSlotMap.get(role)!.length }}
                </span>
              </div>

              <div class="role-card__thumb">
                <el-image
                  v-if="slotPreviewAsset(role)"
                  :src="thumbnailUrl(assetImageUrl(slotPreviewAsset(role)!)!, 480)"
                  :preview-src-list="slotPreviewUrls(role)"
                  :alt="slotThumbnailAlt(role, slotPreviewAsset(role)!)"
                  fit="contain"
                  lazy
                  preview-teleported
                />
                <div v-else-if="(approvedSlotMap.get(role)?.length ?? 0) > 0" class="role-card__empty">
                  <el-icon aria-hidden="true"><Picture /></el-icon>
                  <span>{{ t('visualSettings.assets.noLocalPreview') }}</span>
                </div>
                <div v-else class="role-card__empty">
                  <el-icon aria-hidden="true"><Picture /></el-icon>
                  <span>{{ t('referenceLibrary.slotEmpty') }}</span>
                </div>
              </div>

              <div class="role-card__footer">
                <div class="role-card__actions">
                  <el-button size="small" :icon="Upload" @click="openUpload(role)">
                    {{
                      slotPreviewAsset(role)
                        ? t('referenceLibrary.replace')
                        : t('referenceLibrary.upload')
                    }}
                  </el-button>
                  <el-button
                    size="small"
                    :disabled="tools.length === 0"
                    @click="openGenerator(role)"
                  >
                    {{ t('referenceLibrary.generate') }}
                  </el-button>
                </div>
              </div>
            </article>
            <aside v-if="activeCategoryRoles.length === 1" class="role-single-context">
              <div class="role-single-context__header">
                <strong>{{ selectedOwner.name }}</strong>
                <span class="role-single-context__kind">
                  {{ t(`referenceLibrary.categories.${category}`) }}
                </span>
              </div>
              <p class="role-single-context__desc">
                {{ selectedOwner.description || t('referenceLibrary.fixedSceneHelp') }}
              </p>
            </aside>
          </div>

          <!-- 区域 B：统一候选与历史图片池 -->
          <div class="assets-heading">
            <h4>{{ t('referenceLibrary.poolTitle') }}</h4>
            <div class="assets-heading__controls">
              <div class="status-pills" role="group" :aria-label="t('referenceLibrary.statusFilterLabel')">
                <button
                  v-for="value in (['all', 'draft', 'approved'] as const)"
                  :key="value"
                  type="button"
                  class="scope-pill"
                  :class="{ 'is-active': statusFilter === value }"
                  @click="statusFilter = value"
                >
                  {{ t(`visualSettings.review.${value}`) }}
                </button>
              </div>
              <el-select
                v-if="scopedTasks.length > 0"
                :model-value="batchTaskFilter"
                size="small"
                clearable
                :value-on-clear="null"
                class="pool-batch-select"
                :aria-label="t('referenceLibrary.history')"
                :placeholder="t('referenceLibrary.allBatches')"
                @change="handleBatchFilterChange"
              >
                <el-option
                  v-for="task in scopedTasks"
                  :key="task.id"
                  :value="task.id"
                  :label="formatTaskOptionLabel(task)"
                />
              </el-select>
            </div>
          </div>

          <JobInlineBanner
            v-if="activeOrFailedTask"
            class="pool-job-banner"
            :status="activeOrFailedTask.status"
            :title="formatTaskOptionLabel(activeOrFailedTask)"
            lane="render"
            :percentage="taskProgress(activeOrFailedTask)"
            :show-progress="['pending', 'running'].includes(activeOrFailedTask.status)"
            :error-code="activeOrFailedTask.error_code ?? null"
            :can-pause="['pending', 'running'].includes(activeOrFailedTask.status)"
            :pausing="busyIds.includes(`task-${activeOrFailedTask.id}`)"
            @pause="taskAction(activeOrFailedTask, false)"
          >
            <template
              v-if="['failed', 'suspended'].includes(activeOrFailedTask.status)"
              #actions
            >
              <el-button
                size="small"
                type="primary"
                plain
                :loading="busyIds.includes(`task-${activeOrFailedTask.id}`)"
                @click="taskAction(activeOrFailedTask, true)"
              >
                {{ t('visualSettings.references.continue') }}
              </el-button>
            </template>
          </JobInlineBanner>

          <div v-if="unifiedPoolItems.length > 0" class="image-grid">
            <article v-for="item in unifiedPoolItems" :key="item.key" class="asset-card">
              <el-image
                v-if="item.imageUrl"
                :src="thumbnailUrl(item.imageUrl, 480)"
                :preview-src-list="[item.imageUrl]"
                :alt="item.alt"
                fit="contain"
                lazy
                preview-teleported
              />
              <div v-else class="image-placeholder">
                {{ t('visualSettings.assets.noLocalPreview') }}
              </div>
              <div class="asset-card__meta">
                <strong class="tabular">{{ item.title }}</strong>
                <span v-if="item.applicability" class="asset-card__scope">
                  {{ item.applicability }}
                </span>
              </div>
              <div class="asset-card__actions">
                <template v-if="item.status === 'draft'">
                  <el-button
                    size="small"
                    type="success"
                    plain
                    :icon="Check"
                    :loading="
                      item.kind === 'asset'
                        ? busyIds.includes(`asset-${item.asset.id}`)
                        : busyIds.includes(`image-${item.image.id}`)
                    "
                    @click="
                      item.kind === 'asset'
                        ? approveAsset(item.asset)
                        : approveImage(item.image.id, item.task)
                    "
                  >
                    {{ t('referenceLibrary.setAsCurrentRef') }}
                  </el-button>
                  <el-tooltip
                    v-if="item.kind === 'asset'"
                    :content="t('visualSettings.archive')"
                    placement="top"
                  >
                    <el-button
                      size="small"
                      text
                      type="danger"
                      :icon="Delete"
                      :loading="busyIds.includes(`archive-asset-${item.asset.id}`)"
                      :aria-label="t('visualSettings.archive')"
                      @click="archiveAsset(item.asset)"
                    />
                  </el-tooltip>
                </template>
                <template v-else>
                  <el-tag size="small" :type="statusType(item.status)" effect="plain">
                    {{ t(`visualSettings.status.${item.status}`) }}
                  </el-tag>
                  <el-tooltip
                    v-if="item.kind === 'asset'"
                    :content="t('visualSettings.archive')"
                    placement="top"
                  >
                    <el-button
                      size="small"
                      text
                      type="danger"
                      :icon="Delete"
                      :loading="busyIds.includes(`archive-asset-${item.asset.id}`)"
                      :aria-label="t('visualSettings.archive')"
                      @click="archiveAsset(item.asset)"
                    />
                  </el-tooltip>
                </template>
              </div>
            </article>
          </div>
          <el-empty
            v-else
            :image-size="60"
            :description="t('referenceLibrary.noImages')"
          />
        </template>
      </div>
    </div>

    <!-- 从其他画风版本复制参考图弹窗 -->
    <el-dialog
      v-model="reuseDialogVisible"
      append-to-body
      :title="t('referenceLibrary.copyFromOtherVersion')"
      width="min(720px, 94vw)"
    >
      <div class="reuse-dialog__top">
        <p class="reuse-dialog__help">
          {{ t('workbench.reuseHelp', { name: drawingScope.current?.name || '' }) }}
        </p>
        <el-select
          v-model="reuseSourceId"
          size="small"
          class="reuse-dialog__select"
          :aria-label="t('workbench.drawingVersion')"
          @change="loadReuseCandidates"
        >
          <el-option
            v-for="ver in otherDrawingVersions"
            :key="ver.id"
            :value="ver.id"
            :label="ver.name"
          />
        </el-select>
      </div>
      <div v-loading="reuseLoading" class="reuse-dialog__body">
        <el-empty
          v-if="!reuseLoading && reuseCandidates.length === 0"
          :image-size="52"
          :description="t('referenceLibrary.noReusableImages')"
        />
        <el-checkbox-group v-else v-model="reuseSelectedIds" class="reuse-grid">
          <label
            v-for="cand in reuseCandidates"
            :key="cand.id"
            class="reuse-card"
            :class="{ 'is-selected': reuseSelectedIds.includes(cand.id) }"
          >
            <el-image
              :src="thumbnailUrl(cand.object_url, 480)"
              :alt="`${cand.name} · ${roleLabel(cand.role)}`"
              fit="contain"
              lazy
              preview-teleported
            />
            <div class="reuse-card__footer">
              <el-checkbox :value="cand.id">
                <span class="reuse-card__label">{{ cand.name }} · {{ roleLabel(cand.role) }}</span>
              </el-checkbox>
            </div>
          </label>
        </el-checkbox-group>
      </div>
      <template #footer>
        <el-button :disabled="reuseSubmitting" @click="reuseDialogVisible = false">
          {{ t('projects.cancel') }}
        </el-button>
        <el-button
          type="primary"
          :loading="reuseSubmitting"
          :disabled="reuseSelectedIds.length === 0"
          @click="submitReuse"
        >
          {{ t('referenceLibrary.confirmCopySelected', { count: reuseSelectedIds.length }) }}
        </el-button>
      </template>
    </el-dialog>

    <ReferenceQuickPicker
      v-if="quickDialog"
      :categories="categories"
      :category="category"
      :owners="quickOwners"
      :owner-key="selectedOwnerKey"
      :scene-scope="0"
      :scene-scope-options="[]"
      :tasks="scopedTasks"
      :task-id="selectedTaskId"
      :outfit-scope="selectedOutfitScope"
      :outfit-scope-options="outfitScopeOptions"
      :show-scene-scope="false"
      :candidates="quickCandidates"
      :assets="quickAssets"
      :selected-image-key="quickSelectedImageKey"
      :busy="quickConfirming"
      :loading="loading"
      :unavailable="locationUnavailable"
      :reached-end="quickReachedEnd"
      @close="closeQuickPicker"
      @category="quickChangeCategory"
      @owner="quickChangeOwner"
      @scene-scope="quickChangeScope"
      @outfit-scope="quickChangeOutfit"
      @move-outfit="moveQuickOutfit"
      @task="quickChangeTask"
      @select="quickSelectImage"
      @move="moveQuickOwner"
      @confirm="confirmQuickImage"
    />

    <el-dialog
      v-model="uploadDialog"
      append-to-body
      :title="t('referenceLibrary.uploadTitle', { name: editorOwner?.name || '' })"
      width="min(620px, 94vw)"
    >
      <el-form label-position="top">
        <el-form-item :label="t('referenceLibrary.purpose')">
          <el-select v-model="uploadForm.role">
            <el-option
              v-for="role in roleOptions"
              :key="role"
              :value="role"
              :label="roleLabel(role)"
            />
          </el-select>
        </el-form-item>
        <el-form-item
          v-if="editorOwner?.category === 'character' && uploadForm.role !== 'identity_face'"
          for=""
          :label="t('referenceLibrary.applicability')"
        >
          <template #label>
            <span class="field-with-info">
              {{ t('referenceLibrary.applicability') }}
              <InfoTip
                :content="t('referenceLibrary.outfitHelp')"
                :label="t('referenceLibrary.applicability')"
              />
            </span>
          </template>
          <el-select
            v-model="uploadForm.outfit_variant_id"
            clearable
            :value-on-clear="null"
            :aria-label="t('referenceLibrary.applicability')"
            :placeholder="t('referenceLibrary.anyOutfit')"
          >
            <el-option
              v-for="outfit in outfitOptions"
              :key="outfit.id"
              :value="outfit.id"
              :label="outfitLabel(outfit)"
            />
          </el-select>
        </el-form-item>
        <el-form-item for="">
          <template #label>
            <span class="field-with-info">
              {{ t('visualSettings.image') }}
              <InfoTip
                :content="t('referenceLibrary.uploadHelp')"
                :label="t('visualSettings.image')"
              />
            </span>
          </template>
          <div class="upload-file-box">
            <input
              :id="uploadFileInputId"
              :key="fileInputKey"
              class="upload-file-input"
              type="file"
              accept="image/png,image/jpeg,image/webp"
              multiple
              :disabled="saving"
              @change="selectedFiles = Array.from(($event.target as HTMLInputElement).files || [])"
            />
            <label :for="uploadFileInputId" class="upload-file-trigger">
              <el-icon aria-hidden="true"><Upload /></el-icon>
              <span>{{ t('referenceLibrary.chooseFiles') }}</span>
            </label>
          </div>
          <p v-if="selectedFiles.length" class="help tabular">
            {{
              t(
                'referenceLibrary.pendingUploads',
                { count: selectedFiles.length },
                selectedFiles.length,
              )
            }}{{ colonSeparator }}{{ selectedFiles.map((file) => file.name).join(listSeparator) }}
          </p>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="uploadDialog = false">{{ t('projects.cancel') }}</el-button>
        <el-button
          type="primary"
          :loading="saving"
          :disabled="selectedFiles.length === 0"
          @click="saveUpload"
        >
          {{ t('projects.save') }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 单对象参考图生成弹窗：960px 双栏（左栏参数 + 可折叠高级选项，右栏提示词 + 就绪指示） -->
    <el-dialog
      v-model="generateDialog"
      append-to-body
      class="reference-generate-dialog"
      :title="t('referenceLibrary.generateTitle', { name: editorOwner?.name || '' })"
      width="min(960px, calc(100vw - 32px))"
      top="24px"
      :close-on-click-modal="!submitting"
      :close-on-press-escape="!submitting"
      :show-close="!submitting"
      :before-close="handleGenerateDialogBeforeClose"
      destroy-on-close
    >
      <el-form label-position="top" class="gen-dialog-split">
        <div class="gen-dialog-params">
          <h3 class="gen-dialog-section-title">{{ t('referenceLibrary.dialogParamsTitle') }}</h3>
          <div class="param-row">
            <el-form-item :label="t('visualSettings.references.tool')">
              <el-select v-model="generateForm.tool_preset_id" @change="configurationChanged">
                <el-option
                  v-for="tool in editorTools"
                  :key="tool.id"
                  :value="tool.id"
                  :label="tool.name"
                />
              </el-select>
            </el-form-item>
            <el-form-item :label="t('referenceLibrary.candidateCount')">
              <el-input-number
                v-model="generateForm.candidate_count"
                class="tabular"
                :min="1"
                :max="4"
                controls-position="right"
              />
            </el-form-item>
          </div>

          <el-form-item for="" :label="t('aiOutputLanguage.label')">
            <template #label>
              <span class="field-with-info">
                {{ t('aiOutputLanguage.label') }}
                <InfoTip
                  :content="t('aiOutputLanguage.runHelp')"
                  :label="t('aiOutputLanguage.label')"
                />
              </span>
            </template>
            <OutputLanguageSelect
              v-model="generateForm.output_language"
              variant="form"
              :aria-label="t('aiOutputLanguage.label')"
              :disabled="submitting"
              test-id="reference-single-output-language"
              @change="configurationChanged"
            />
          </el-form-item>

          <el-form-item :label="t('referenceLibrary.selectedPurposes')">
            <el-checkbox-group v-model="generateForm.roles" @change="rolesChanged">
              <el-checkbox v-for="role in roleOptions" :key="role" :value="role">
                {{ roleLabel(role) }}
              </el-checkbox>
            </el-checkbox-group>
          </el-form-item>

          <el-form-item
            v-if="
              editorOwner?.category === 'character' &&
              generateForm.roles.some((role) => role !== 'identity_face')
            "
            for=""
            :label="t('referenceLibrary.applicability')"
          >
            <template #label>
              <span class="field-with-info">
                {{ t('referenceLibrary.applicability') }}
                <InfoTip
                  :content="t('referenceLibrary.outfitHelp')"
                  :label="t('referenceLibrary.applicability')"
                />
              </span>
            </template>
            <el-select
              v-model="generateForm.outfit_variant_id"
              clearable
              :value-on-clear="null"
              :aria-label="t('referenceLibrary.applicability')"
              :placeholder="
                t(ambiguousOutfits ? 'referenceLibrary.chooseOutfit' : 'referenceLibrary.anyOutfit')
              "
              @change="configurationChanged"
            >
              <el-option
                v-for="outfit in outfitOptions"
                :key="outfit.id"
                :value="outfit.id"
                :label="outfitLabel(outfit)"
              />
            </el-select>
            <p v-if="ambiguousOutfits && generateForm.outfit_variant_id == null" class="help">
              {{ t('referenceLibrary.ambiguousOutfits') }}
            </p>
          </el-form-item>

          <el-collapse v-model="advancedGeneratePanels" class="gen-dialog-advanced">
            <el-collapse-item name="advanced" :title="t('referenceLibrary.advancedOptionsTitle')">
              <el-form-item
                v-if="generateForm.roles.length"
                for=""
                :label="t('referenceLibrary.sizeInlineLabel')"
              >
                <template #label>
                  <span class="field-with-info">
                    {{ t('referenceLibrary.sizeInlineLabel') }}
                    <InfoTip
                      :content="t('referenceLibrary.sizeHelp')"
                      :label="t('referenceLibrary.sizeInlineLabel')"
                    />
                  </span>
                </template>
                <div class="size-inline-list">
                  <div v-if="toolSupportsSize" class="size-tier-row">
                    <span class="size-tier-row__label">{{
                      t('referenceLibrary.sizeTierLabel')
                    }}</span>
                    <div class="size-tier-row__actions">
                      <el-button
                        v-for="tier in referenceSizeTiers"
                        :key="tier"
                        size="small"
                        plain
                        @click="applyReferenceSizeTier(tier)"
                      >
                        {{ t(`referenceLibrary.sizeTiers.${tier}`) }}
                      </el-button>
                    </div>
                  </div>
                  <div v-for="role in generateForm.roles" :key="role" class="size-inline-row">
                    <span class="size-inline-row__role">{{ roleLabel(role) }}</span>
                    <div v-if="generateForm.sizes[role]" class="size-inline-row__inputs">
                      <el-input-number
                        v-model="generateForm.sizes[role]!.width"
                        class="tabular size-inline-input"
                        size="small"
                        controls-position="right"
                        :min="MIN_RENDER_DIMENSION"
                        :max="MAX_RENDER_DIMENSION"
                        :step="RENDER_DIMENSION_STEP"
                        step-strictly
                        :disabled="!toolSupportsSize"
                        :aria-label="`${roleLabel(role)} · ${t('referenceLibrary.width')}`"
                      />
                      <span class="size-inline-row__sep" aria-hidden="true">×</span>
                      <el-input-number
                        v-model="generateForm.sizes[role]!.height"
                        class="tabular size-inline-input"
                        size="small"
                        controls-position="right"
                        :min="MIN_RENDER_DIMENSION"
                        :max="MAX_RENDER_DIMENSION"
                        :step="RENDER_DIMENSION_STEP"
                        step-strictly
                        :disabled="!toolSupportsSize"
                        :aria-label="`${roleLabel(role)} · ${t('referenceLibrary.height')}`"
                      />
                    </div>
                  </div>
                </div>
              </el-form-item>
              <el-alert
                v-if="!toolSupportsSize"
                class="gen-dialog-alert"
                type="warning"
                :closable="false"
                :title="t('referenceLibrary.sizeUnsupported')"
              />

              <el-form-item for="" :label="t('referenceLibrary.inputImages')">
                <template #label>
                  <span class="field-with-info">
                    {{ t('referenceLibrary.inputImages') }}
                    <InfoTip
                      :content="t('referenceLibrary.batch.sourcesHelp')"
                      :label="t('referenceLibrary.inputImages')"
                    />
                  </span>
                </template>
                <el-segmented
                  v-model="generateForm.source_mode"
                  :aria-label="t('referenceLibrary.inputImages')"
                  :options="
                    ['auto', 'none', 'manual'].map((value) => ({
                      value,
                      label: t(`referenceLibrary.sourceModes.${value}`),
                    }))
                  "
                  @change="configurationChanged"
                />
                <p
                  v-if="
                    generateForm.source_mode === 'auto' &&
                    editorOwner?.category === 'character' &&
                    ((!toolSupportsImages && autoSource) || !autoSource)
                  "
                  class="help"
                >
                  {{
                    t(
                      !toolSupportsImages && autoSource
                        ? 'referenceLibrary.autoTextFallback'
                        : 'referenceLibrary.noAutoFace',
                      { name: editorOwner?.name || '' },
                    )
                  }}
                </p>
                <el-select
                  v-if="generateForm.source_mode === 'manual'"
                  v-model="generateForm.source_asset_ids"
                  multiple
                  :aria-label="t('referenceLibrary.selectSources')"
                  :placeholder="t('referenceLibrary.selectSources')"
                  @change="configurationChanged"
                >
                  <el-option
                    v-for="asset in sourceOptions"
                    :key="asset.id"
                    :value="asset.id"
                    :label="assetLabel(asset)"
                  />
                </el-select>
                <div v-if="effectiveSourceIds.length" class="source-images">
                  <template v-for="id in effectiveSourceIds" :key="id">
                    <el-image
                      v-if="sourcePreview(id)"
                      :src="thumbnailUrl(sourcePreview(id)!, 160)"
                      :alt="sourcePreviewAlt(id)"
                      fit="contain"
                      lazy
                    />
                    <span v-else class="help tabular">
                      {{ sourcePreviewAlt(id) }} · {{ t('visualSettings.assets.noLocalPreview') }}
                    </span>
                  </template>
                </div>
              </el-form-item>

              <el-alert
                v-if="!sourceSupported"
                class="gen-dialog-alert"
                type="warning"
                :closable="false"
                :title="t('referenceLibrary.unsupportedSources')"
              />
              <el-alert
                v-if="!selectedSourcesAvailable"
                class="gen-dialog-alert"
                type="warning"
                :closable="false"
                :title="t('referenceLibrary.unavailableSources')"
              />

              <el-form-item
                v-if="requiresCanvas"
                for=""
                :label="t('referenceInputs.canvas')"
                required
              >
                <template #label>
                  <span class="field-with-info">
                    {{ t('referenceInputs.canvas') }}
                    <InfoTip
                      :content="t('referenceLibrary.canvasHelp')"
                      :label="t('referenceInputs.canvas')"
                    />
                  </span>
                </template>
                <el-select
                  v-model="generateForm.canvas_asset_id"
                  clearable
                  :value-on-clear="null"
                  :aria-label="t('referenceInputs.canvas')"
                  :placeholder="t('referenceLibrary.selectCanvas')"
                  @change="configurationChanged"
                >
                  <el-option
                    v-for="asset in sourceOptions"
                    :key="asset.id"
                    :value="asset.id"
                    :label="assetLabel(asset)"
                  />
                </el-select>
              </el-form-item>
              <el-alert
                v-if="requiresCanvas && generateForm.canvas_asset_id == null"
                class="gen-dialog-alert"
                type="warning"
                :closable="false"
                :title="t('referenceLibrary.canvasRequired')"
              />
              <el-alert
                v-if="!withinCapacity"
                class="gen-dialog-alert"
                type="warning"
                :closable="false"
                :title="t('referenceInputs.capacity', { count: imageCapacity })"
              />
            </el-collapse-item>
          </el-collapse>

          <el-alert
            class="request-summary tabular"
            type="info"
            :closable="false"
            :title="t('referenceLibrary.requestCount', { count: requestCount }, requestCount)"
          />
        </div>

        <div class="gen-dialog-prompts">
          <div class="prompt-heading">
            <h3 class="gen-dialog-section-title">{{ t('referenceLibrary.dialogPromptsTitle') }}</h3>
            <div class="prompt-heading__actions">
              <el-button
                size="small"
                :icon="Refresh"
                :loading="promptLoading"
                :disabled="
                  submitting ||
                  generateForm.roles.length === 0 ||
                  generateForm.tool_preset_id === null
                "
                @click="refreshPrompts(true, true)"
              >
                {{ t('referenceLibrary.refreshPrompts') }}
              </el-button>
            </div>
          </div>

          <el-alert
            v-if="!promptsReady && !promptLoading"
            class="gen-dialog-alert"
            type="warning"
            :closable="false"
            :title="t('referenceLibrary.promptsNotReady')"
          />

          <div v-loading="promptLoading" class="gen-dialog-prompt-tabs">
            <el-tabs v-model="activePromptRole">
              <el-tab-pane v-for="role in generateForm.roles" :key="role" :name="role">
                <template #label>
                  <span class="prompt-tab-label">
                    <span>{{ roleLabel(role) }}</span>
                    <span
                      class="prompt-tab-indicator"
                      :class="isRolePromptReady(role) ? 'is-ready' : 'is-missing'"
                    >
                      <span class="prompt-tab-dot" aria-hidden="true" />
                      <span>
                        {{
                          t(
                            isRolePromptReady(role)
                              ? 'referenceLibrary.promptTabReady'
                              : 'referenceLibrary.promptTabMissing',
                          )
                        }}
                      </span>
                    </span>
                  </span>
                </template>
                <el-form-item :label="t('imageSpecs.positivePrompt')">
                  <el-input
                    :model-value="generateForm.prompts[role] || ''"
                    type="textarea"
                    :rows="6"
                    @update:model-value="generateForm.prompts[role] = $event"
                  />
                </el-form-item>
              </el-tab-pane>
            </el-tabs>
          </div>

          <div class="gen-dialog-negative">
            <div class="gen-dialog-negative__header">
              <span>{{ t('negativePresets.runNegativeLabel') }}</span>
              <RouterLink
                v-if="toolSupportsNegative"
                :to="settingsNegativePresetsLocation"
                target="_blank"
                rel="noopener noreferrer"
                class="gen-dialog-negative__link"
              >
                {{ t('negativePresets.manageLink') }}
              </RouterLink>
            </div>
            <p v-if="!toolSupportsNegative" class="help">
              {{ t('imageGeneration.negativePrompt.unsupportedHint') }}
            </p>
            <template v-else>
              <el-select
                v-if="negativePresets.length > 0"
                v-model="generateForm.negative_prompt_preset_id"
                size="small"
                clearable
                :value-on-clear="null"
                :aria-label="t('negativePresets.selectPresetPlaceholder')"
                :placeholder="t('negativePresets.selectPresetPlaceholder')"
                @change="handleNegativePresetChange"
              >
                <el-option
                  v-for="preset in negativePresets"
                  :key="preset.id"
                  :value="preset.id"
                  :label="
                    preset.is_default
                      ? `${preset.name} (${t('negativePresets.defaultBadge')})`
                      : preset.name
                  "
                />
              </el-select>
              <el-input
                v-model="generateForm.negative_prompt"
                type="textarea"
                :rows="3"
                :aria-label="t('negativePresets.runNegativeLabel')"
                :placeholder="t('negativePresets.runNegativePlaceholder')"
                @input="negativePromptEdited = true"
              />
              <p class="help">{{ t('negativePresets.runNegativeHint') }}</p>
            </template>
          </div>
        </div>
      </el-form>
      <template #footer>
        <el-button :disabled="submitting" @click="requestCloseGenerateDialog">
          {{ t('projects.cancel') }}
        </el-button>
        <el-button
          type="primary"
          :class="{ 'ai-gradient-button': canCreate && !submitting }"
          :loading="submitting"
          :disabled="!canCreate"
          @click="submitGeneration"
        >
          {{ t('referenceLibrary.submit') }}
        </el-button>
      </template>
    </el-dialog>

    <ReferenceBatchGenerator
      v-if="batchContext"
      v-bind="batchContext"
      @close="batchContext = null"
      @submitted="batchSubmitted"
    />
  </section>
</template>

<style scoped>
:global(.reference-generate-dialog) {
  display: flex;
  flex-direction: column;
  max-height: calc(100dvh - 48px);
  margin-bottom: 24px;
}

:global(.reference-generate-dialog .el-dialog__body) {
  overflow-y: auto;
  min-height: 0;
}

:global(.reference-generate-dialog .el-dialog__header),
:global(.reference-generate-dialog .el-dialog__footer) {
  flex-shrink: 0;
}

.reference-library {
  padding: 18px 20px;
  min-width: 0;
}

.library-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px 14px;
  margin-bottom: 14px;
}

.library-heading__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.library-heading__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.downstream-stale-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px 14px;
  padding: 10px 14px;
  margin-bottom: 14px;
  border: 1px solid var(--c-job-suspended-border);
  border-radius: var(--radius-md);
  background: var(--c-job-suspended-bg);
}

.downstream-stale-banner__copy {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  min-width: 0;
  flex: 1 1 280px;
}

.downstream-stale-banner__icon {
  flex: 0 0 auto;
  margin-top: 2px;
  font-size: 16px;
  color: var(--c-job-suspended-fg);
}

.downstream-stale-banner__copy strong {
  display: block;
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.4;
}

.downstream-stale-banner__copy p {
  margin: 2px 0 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.45;
}

.downstream-stale-banner__actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.downstream-stale-banner__link {
  display: inline-flex;
  align-items: center;
  padding: 5px 10px;
  border: 1px solid var(--c-accent-border);
  border-radius: var(--radius-sm);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-size: 12px;
  font-weight: 500;
  line-height: 1.2;
}

.downstream-stale-banner__link:hover {
  border-color: var(--c-accent);
  background: var(--c-surface);
}

.btn-trailing-icon {
  margin-left: 4px;
  font-size: 13px;
}

.library-tool-guidance {
  margin-bottom: 14px;
}

/* Master-Detail 双栏布局：左 232px 对象目录 + 右对象工作台 */
.library-shell {
  display: grid;
  grid-template-columns: 232px minmax(0, 1fr);
  gap: 16px;
  align-items: start;
  min-width: 0;
}

.library-directory {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  padding: 10px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.category-tabs {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 4px;
  padding: 3px;
  border-radius: var(--radius-sm);
  background: var(--c-surface);
  border: 1px solid var(--c-border);
}

.category-tabs__btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  min-width: 0;
  padding: 5px 4px;
  border: 0;
  border-radius: calc(var(--radius-sm) - 2px);
  background: transparent;
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 140ms ease, color 140ms ease;
}

.category-tabs__btn:hover {
  color: var(--c-ink-primary);
  background: var(--c-surface-subtle);
}

.category-tabs__btn.is-active {
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-weight: 600;
}

.category-tabs__count {
  font-size: 11px;
  opacity: 0.78;
}

.directory-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: min(64dvh, 620px);
  overflow-y: auto;
  min-width: 0;
}

.directory-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
  padding: 6px 8px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--c-ink-primary);
  font-size: 13px;
  text-align: left;
  cursor: pointer;
  transition: background-color 140ms ease, border-color 140ms ease;
}

.directory-item:hover {
  background: var(--c-surface);
  border-color: var(--c-border);
}

.directory-item.is-active {
  background: var(--c-surface);
  border-color: var(--c-accent-border);
  color: var(--c-accent-text);
  font-weight: 600;
}

.directory-item__avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: var(--radius-sm);
  overflow: hidden;
  flex-shrink: 0;
  border: 1px solid var(--c-border);
  background: var(--c-surface);
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 600;
}

.directory-item__avatar img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.directory-item__name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.directory-item__progress {
  flex-shrink: 0;
  padding: 1px 6px;
  border-radius: var(--radius-pill);
  font-size: 11px;
  font-weight: 600;
}

.directory-item__progress.is-ready {
  background: var(--c-job-succeeded-bg);
  color: var(--c-job-succeeded-fg);
}

.directory-item__progress.is-partial {
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
}

.directory-item__progress.is-missing {
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
}

.library-detail {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.detail-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 14px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--c-border);
}

.detail-header__identity {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  flex: 1 1 260px;
}

.detail-header__title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.35;
}

.detail-header__actions {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  flex-shrink: 0;
}

.detail-header__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.scope-pills,
.status-pills {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.scope-pill {
  padding: 4px 10px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-pill);
  background: var(--c-surface);
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 140ms ease, border-color 140ms ease, color 140ms ease;
}

.scope-pill:hover {
  border-color: var(--c-border-strong);
  color: var(--c-ink-primary);
}

.scope-pill.is-active {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-weight: 600;
}

.section-subhead h4,
.assets-heading h4 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.4;
}

.assets-heading__controls {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 10px;
}

.pool-batch-select {
  width: min(280px, 100%);
}

.pool-job-banner {
  margin-bottom: 4px;
}

.draft-outfit-inline {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 4px 10px;
  border: 1px solid var(--c-job-suspended-border);
  border-radius: var(--radius-sm);
  background: var(--c-job-suspended-bg);
}

.draft-outfit-inline__notice {
  color: var(--c-job-suspended-fg);
  font-size: 12px;
  font-weight: 500;
}

/* 4 视角槽位卡片：内嵌已确认参考图缩略图；单槽位（场景/道具）采用左图右设定描述布局，消除右侧 75% 空置。 */
.role-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.role-grid--single {
  grid-template-columns: minmax(260px, 340px) minmax(0, 1fr);
  align-items: stretch;
}

.role-single-context {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  padding: 16px 18px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.role-single-context__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.role-single-context__header strong {
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
}

.role-single-context__kind {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.role-single-context__desc {
  margin: 0;
  max-width: 72ch;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.role-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  padding: 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.role-card__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.role-card__header strong {
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.role-card__thumb {
  width: 100%;
  aspect-ratio: 4 / 3;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: var(--c-surface-subtle);
}

.role-card__thumb :deep(.el-image) {
  display: block;
  width: 100%;
  height: 100%;
}

.role-card__empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  width: 100%;
  height: 100%;
  padding: 12px;
  color: var(--c-ink-muted);
  font-size: 12px;
  text-align: center;
}

.role-card__empty .el-icon {
  font-size: 20px;
  opacity: 0.7;
}

.role-card__footer {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: auto;
}

.role-card__count {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.role-card__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.role-card__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.assets-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-top: 8px;
  border-top: 1px solid var(--c-border);
}

.gen-dialog-section-title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.image-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 176px), 1fr));
  gap: 12px;
}

.asset-card {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 8px;
  min-width: 0;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  padding: 10px;
  background: var(--c-surface);
  font-size: 13px;
}

.asset-card .el-image,
.image-placeholder {
  width: 100%;
  height: 184px;
  background: var(--c-surface-subtle);
  border-radius: var(--radius-sm);
}

.image-placeholder {
  display: grid;
  place-items: center;
  padding: 12px;
  color: var(--c-ink-muted);
  font-size: 12px;
  text-align: center;
}

.asset-card__meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.asset-card__meta strong {
  color: var(--c-ink-primary);
  font-size: 13px;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.asset-card__scope {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.asset-card__actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-top: auto;
}

.asset-card__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.reuse-dialog__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 14px;
  margin-bottom: 12px;
}

.reuse-dialog__help {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 13px;
}

.reuse-dialog__select {
  width: 220px;
  max-width: 100%;
}

.reuse-dialog__body {
  min-height: 140px;
  max-height: min(56dvh, 460px);
  overflow-y: auto;
}

.reuse-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(156px, 1fr));
  gap: 10px;
}

.reuse-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface);
  cursor: pointer;
}

.reuse-card.is-selected {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.reuse-card .el-image {
  width: 100%;
  height: 132px;
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
}

.reuse-card__footer {
  display: flex;
  align-items: center;
  min-width: 0;
}

.reuse-card__label {
  font-size: 12px;
  color: var(--c-ink-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.gen-dialog-negative {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--c-border);
}

.gen-dialog-negative__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--c-ink-primary);
}

.gen-dialog-negative__link {
  font-size: 12px;
  font-weight: 500;
  color: var(--c-accent-text);
}

.gen-dialog-negative__link:hover {
  text-decoration: underline;
}

.help {
  width: 100%;
  margin: 6px 0 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.upload-file-box {
  position: relative;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  width: 100%;
}

.upload-file-input {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

.upload-file-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border: 1px solid var(--c-border-strong);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}

.upload-file-trigger:hover {
  border-color: var(--c-accent);
  color: var(--c-accent-text);
}

.upload-file-input:focus-visible + .upload-file-trigger {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

.upload-file-input:disabled + .upload-file-trigger {
  border-color: var(--c-border);
  background: var(--c-disabled-bg);
  color: var(--c-disabled-fg);
  cursor: not-allowed;
  pointer-events: none;
}

/* 单对象参考图生成 960px 双栏拆分 */
.gen-dialog-split {
  display: grid;
  grid-template-columns: minmax(0, 380px) minmax(0, 1fr);
  gap: 20px;
  align-items: start;
}

.gen-dialog-params,
.gen-dialog-prompts {
  min-width: 0;
}

.gen-dialog-params {
  padding-right: 16px;
  border-right: 1px solid var(--c-border);
}

.gen-dialog-params .gen-dialog-section-title {
  margin-bottom: 12px;
}

.param-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 116px;
  gap: 12px;
}

.size-inline-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: 100%;
}

.size-tier-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.size-tier-row__label {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.size-tier-row__actions {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
}

.size-tier-row__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.size-inline-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
}

.size-inline-row__role {
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 500;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.size-inline-row__inputs {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.size-inline-input {
  width: 88px;
}

.size-inline-row__sep {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.source-images {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 8px;
}

.source-images .el-image {
  width: 72px;
  height: 82px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
}

.gen-dialog-alert {
  margin-bottom: 12px;
}

.request-summary {
  margin-top: 12px;
}

.prompt-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 12px;
}

.prompt-heading__actions {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.prompt-heading__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.gen-dialog-prompt-tabs {
  margin-top: 12px;
}

.gen-dialog-advanced {
  margin-bottom: 12px;
}

.prompt-tab-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.prompt-tab-indicator {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 6px;
  border-radius: var(--radius-pill);
  font-size: 11px;
  font-weight: 500;
  line-height: 1.3;
}

.prompt-tab-indicator.is-ready {
  background: var(--c-job-succeeded-bg);
  color: var(--c-job-succeeded-fg);
  border: 1px solid var(--c-job-succeeded-border);
}

.prompt-tab-indicator.is-missing {
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
  border: 1px solid var(--c-job-suspended-border);
}

.prompt-tab-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}

.dialog-hidden-submit {
  display: none;
}

@media (max-width: 959.98px) {
  .library-shell {
    grid-template-columns: minmax(0, 1fr);
  }

  .directory-list {
    flex-direction: row;
    flex-wrap: nowrap;
    overflow-x: auto;
    max-height: none;
    padding-bottom: 4px;
  }

  .directory-item {
    width: auto;
    flex: 0 0 auto;
  }
}

@media (max-width: 1023.98px) {
  .role-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .gen-dialog-split {
    grid-template-columns: minmax(0, 1fr);
    gap: 16px;
  }

  .gen-dialog-params {
    padding-right: 0;
    padding-bottom: 16px;
    border-right: 0;
    border-bottom: 1px solid var(--c-border);
  }
}

@media (max-width: 767.98px) {
  .reference-library {
    padding: 14px;
  }

  .pool-batch-select {
    width: 100%;
  }

  .role-grid,
  .role-grid--single {
    grid-template-columns: minmax(0, 1fr);
  }

  .param-row {
    grid-template-columns: minmax(0, 1fr);
    gap: 0;
  }

  .size-inline-row {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>
