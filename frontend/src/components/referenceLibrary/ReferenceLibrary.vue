<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  ArrowRight,
  Check,
  Edit,
  MagicStick,
  Picture,
  Plus,
  Refresh,
  Upload,
  WarningFilled,
} from '@element-plus/icons-vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter, type RouteLocationRaw } from 'vue-router'

import { apiErrorMessage } from '@/api/errors'
import type { ImageGenerationTool } from '@/api/imageGeneration'
import type { BackgroundJob } from '@/api/jobs'
import type { AIOutputLanguageOverride } from '@/api/settings'
import {
  approveReferenceImage,
  bindSceneReferenceSubject,
  continueReferenceTask,
  createReferenceSubject,
  createReferenceTask,
  getReferenceTask,
  listReferenceCategories,
  listReferenceSubjects,
  listReferenceTasks,
  previewReferencePrompts,
  updateReferenceSubject,
  visualProfileRefs,
  type ReferenceCategory,
  type ReferenceCategoryDefinition,
  type ReferenceImage,
  type ReferenceRequest,
  type ReferenceRole,
  type ReferenceSize,
  type ReferenceSubject,
  type ReferenceTask,
  type VisualProfile,
} from '@/api/references'
import {
  setVisualAssetStatus,
  uploadVisualAsset,
  type OutfitVariant,
  type SceneVisualVersion,
  type VisualAsset,
} from '@/api/visualSettings'
import JobProgressBar from '@/components/jobs/JobProgressBar.vue'
import JobStatusBadge from '@/components/jobs/JobStatusBadge.vue'
import EmptyGuidance from '@/components/workspace/EmptyGuidance.vue'
import InfoTip from '@/components/workspace/InfoTip.vue'
import OutputLanguageSelect from '@/components/workspace/OutputLanguageSelect.vue'
import {
  createFocusThrottle,
  FOCUS_REFRESH_COOLDOWN_MS,
} from '@/components/visualSettings/visualSettingsUi'
import { useTargetJobWatchers } from '@/composables/useJob'
import {
  applyReferenceRunToTask,
  createReferenceGenerationRunState,
  reduceReferenceGenerationEvent,
} from '@/runs/referenceGeneration'
import { useJobsStore } from '@/stores/jobs'
import { formatLocalDateTime } from '@/utils/datetime'
import {
  assetImageUrl,
  autoFaceAsset,
  buildApprovedSlotMap,
  defaultReferenceSize,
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
import VisualProfileEditor from './VisualProfileEditor.vue'

const props = defineProps<{
  projectId: number | null
  scriptTaskId: number | null
  characters: Array<{ id: number; label: string }>
  outfits: OutfitVariant[]
  currentCharacters?: Array<{ outline_character_id: number | null; outfit_variant_id: number | null }>
  scenes: Array<{ id: number; name: string; reference_subject_id?: number | null }>
  sceneVersions?: SceneVisualVersion[]
  assets: VisualAsset[]
  tools: ImageGenerationTool[]
  approvingOutfitId?: number | null
}>()

const emit = defineEmits<{
  changed: []
  task: [task: ReferenceTask, scriptTaskId: number | null]
  bound: [sceneId: number, subjectId: number | null]
  approveOutfit: [outfitId: number]
}>()

const { locale, t } = useI18n()
const isZhLocale = computed(() => String(locale?.value ?? 'zh').toLowerCase().startsWith('zh'))
const listSeparator = computed(() => (isZhLocale.value ? '、' : ', '))
const colonSeparator = computed(() => (isZhLocale.value ? '：' : ': '))

const route = useRoute()
const router = useRouter()
const jobsStore = useJobsStore()

const catalog = ref<ReferenceCategoryDefinition[]>([])
const categories = computed(() => catalog.value.map((item) => item.entity_type))
const catalogFailed = ref(false)
const subjects = ref<ReferenceSubject[]>([])
const tasks = ref<ReferenceTask[]>([])
const category = ref<ReferenceCategory>('character')
const selectedOwnerKey = ref<string | null>(null)
const statusFilter = ref<'all' | 'draft' | 'approved'>('all')
const loading = ref(false)
const busyIds = ref<string[]>([])
const selectedTaskId = ref<number | null>(null)
const selectedSceneScope = ref(0)
const selectedOutfitScope = ref(-1)
const quickDialog = ref(false)
const quickSelectedImageKey = ref<string | null>(null)
const quickConfirming = ref(false)
const quickReachedEnd = ref(false)
const approvedAssets = ref<Record<number, VisualAsset>>({})
const downstreamStaleNotice = ref(false)

let quickSession = 0
let libraryDisposed = false
const uploadDialog = ref(false)
const generateDialog = ref(false)
const batchContext = ref<{
  projectId: number
  scriptTaskId: number | null
  characters: Array<{ id: number; label: string }>
  subjects: ReferenceSubject[]
  catalog: ReferenceCategoryDefinition[]
  tools: ImageGenerationTool[]
  assets: VisualAsset[]
  outfits: OutfitVariant[]
  currentCharacters: Array<{ outline_character_id: number | null; outfit_variant_id: number | null }>
  scenes: Array<{ id: number; name: string; reference_subject_id?: number | null }>
  sceneVersions: SceneVisualVersion[]
  taskUpdates: ReferenceTask[]
} | null>(null)
const subjectDialog = ref(false)
const saving = ref(false)
const promptLoading = ref(false)
const submitting = ref(false)
const editorProjectId = ref<number | null>(null)
const editorOwner = ref<ReferenceOwner | null>(null)
const editorAssets = ref<VisualAsset[]>([])
const editorOutfits = ref<OutfitVariant[]>([])
const editorTools = ref<ImageGenerationTool[]>([])
const editorCurrentOutfitIds = ref<number[]>([])
const editorSceneScopeOptions = ref<Array<{ id: number; label: string; status: string }>>([])
const fileInputKey = ref(0)
const uploadFileInputId = 'reference-upload-file-input'
const selectedFiles = ref<File[]>([])
const promptBaseline = ref('')
const visualProfiles = ref<VisualProfile[]>([])
const previewReady = ref(false)
const visualDirty = ref(false)
const visualBusy = ref(false)
const profileRebuilt = ref(false)
const editedSubjectId = ref<number | null>(null)
const bindSceneId = ref<number | null>(null)
const inputContextScriptTaskId = ref<number | null>(null)
let loadSequence = 0
let promptSequence = 0
const taskScriptContexts = new Map<number, number | null>()
const knownTasks = new Map<number, ReferenceTask>()
const taskRefreshSequences = new Map<number, number>()
const focusRefreshThrottle = createFocusThrottle(FOCUS_REFRESH_COOLDOWN_MS)

const subjectForm = reactive({
  entity_type: 'scene' as 'scene' | 'prop',
  name: '',
  description: '',
  negative_constraints: '',
})
const uploadForm = reactive({
  role: 'identity_face' as ReferenceRole,
  outfit_variant_id: null as number | null,
  scene_scope: 0,
})
const generateForm = reactive({
  tool_preset_id: null as number | null,
  roles: ['identity_face'] as ReferenceRole[],
  candidate_count: 2,
  output_language: null as AIOutputLanguageOverride,
  outfit_variant_id: null as number | null,
  canvas_asset_id: null as number | null,
  scene_scope: 0,
  sizes: {} as Partial<Record<ReferenceRole, ReferenceSize>>,
  source_mode: 'auto' as 'auto' | 'none' | 'manual',
  source_asset_ids: [] as number[],
  prompts: {} as Partial<Record<ReferenceRole, { positive: string; negative: string }>>,
})

const owners = computed<ReferenceOwner[]>(() =>
  category.value === 'character'
    ? props.characters.map((character) => ({
        key: `character:${character.id}`,
        category: 'character',
        name: character.label,
        characterId: character.id,
        subjectId: null,
        description: '',
        negativeConstraints: '',
      }))
    : subjects.value
        .filter(
          (subject) =>
            subject.project_id === props.projectId && subject.entity_type === category.value,
        )
        .map((subject) => ({
          key: `${subject.entity_type}:${subject.id}`,
          category: subject.entity_type,
          name: subject.name,
          characterId: null,
          subjectId: subject.id,
          description: subject.description,
          negativeConstraints: subject.negative_constraints,
        })),
)
const selectedOwner = computed(
  () => owners.value.find((owner) => owner.key === selectedOwnerKey.value) ?? null,
)
const editingFixedScene = computed(() => subjectForm.entity_type === 'scene')
const sceneScopeOptions = computed<Array<{ id: number; status: string; label: string }>>(() => [])
const sceneScopeAvailable = computed(
  () =>
    selectedSceneScope.value === 0 ||
    sceneScopeOptions.value.some((option) => option.id === selectedSceneScope.value),
)
const sceneScopeEditable = computed(
  () =>
    sceneScopeAvailable.value &&
    !sceneScopeOptions.value.some(
      (option) => option.id === selectedSceneScope.value && option.status === 'archived',
    ),
)

// 确认接口返回的素材立即用于展示，父页面刷新完成后再交回其素材列表。
const availableAssets = computed(() => [
  ...new Map([...props.assets, ...Object.values(approvedAssets.value)].map((asset) => [asset.id, asset])).values(),
])
const currentAssets = computed(() =>
  selectedOwner.value && props.projectId !== null
    ? ownerAssets(
        availableAssets.value,
        {
          ...selectedOwner.value,
          ...(category.value === 'scene' ? { sceneVersionId: selectedSceneScope.value || null } : {}),
        },
        props.projectId,
      )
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
      matchesOutfitScope(asset.role, asset.outfit_variant_id) &&
      (statusFilter.value === 'all' || asset.status === statusFilter.value),
  ),
)

const currentTasks = computed(() =>
  selectedOwner.value
    ? tasks.value
        .filter(
          (task) =>
            task.project_id === props.projectId &&
            task.entity_type === selectedOwner.value!.category &&
            (selectedOwner.value!.category === 'character'
              ? task.entity_id === selectedOwner.value!.characterId
              : task.reference_subject_id === selectedOwner.value!.subjectId &&
                (selectedOwner.value!.category !== 'scene' ||
                  (task.entity_id ?? null) === (selectedSceneScope.value || null))),
        )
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
      outfit.outline_character_id === editorOwner.value?.characterId &&
      outfit.status !== 'archived',
  ),
)
const ambiguousOutfits = computed(() => editorCurrentOutfitIds.value.length > 1)
const sourceOptions = computed(() =>
  editorAssets.value.filter(
    (asset) =>
      asset.project_id === editorProjectId.value &&
      asset.status === 'approved' &&
      (Boolean(asset.object_url) ||
        (selectedTool.value?.provider === 'comfyui' && Boolean(asset.renderer_locator))) &&
      ['character', 'scene', 'prop'].includes(asset.entity_type),
  ),
)
const autoSource = computed(() =>
  editorOwner.value?.category === 'character' &&
  editorProjectId.value !== null &&
  generateForm.roles.some((role) => role !== 'identity_face')
    ? autoFaceAsset(editorAssets.value, editorOwner.value, editorProjectId.value)
    : null,
)
const selectedTool = computed(() =>
  editorTools.value.find((tool) => tool.id === generateForm.tool_preset_id),
)
const supportsSize = (tool: ImageGenerationTool) =>
  tool.provider === 'openai_images_compatible' ||
  tool.provider === 'gemini_generate_content' ||
  ['render.width', 'render.height'].every((source) =>
    tool.bindings?.bindings?.some((binding) => binding.source === source),
  )
const toolSupportsSize = computed(() => Boolean(selectedTool.value && supportsSize(selectedTool.value)))
const sizesValid = computed(() =>
  generateForm.roles.every((role) => {
    const size = generateForm.sizes[role]
    return (
      size &&
      [size.width, size.height].every(
        (value) => Number.isInteger(value) && value >= 256 && value <= 2048 && value % 32 === 0,
      )
    )
  }),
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
const effectiveSourceIds = computed(() =>
  generateForm.source_mode === 'none'
    ? []
    : generateForm.source_mode === 'manual'
      ? generateForm.source_asset_ids
      : autoSource.value && toolSupportsImages.value
        ? [autoSource.value.id]
        : [],
)
const selectedSourcesAvailable = computed(() =>
  [...effectiveSourceIds.value, ...(effectiveCanvasId.value ? [effectiveCanvasId.value] : [])].every(
    (id) => sourceOptions.value.some((asset) => asset.id === id),
  ),
)
const editorAssetById = computed(() => new Map(editorAssets.value.map((asset) => [asset.id, asset])))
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
    generateForm.roles.every((role) => Boolean(generateForm.prompts[role]?.positive.trim())),
)
const canSubmit = computed(
  () =>
    previewReady.value &&
    !visualDirty.value &&
    !visualBusy.value &&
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
    (editorOwner.value?.category !== 'scene' ||
      generateForm.scene_scope === 0 ||
      editorSceneScopeOptions.value.some(
        (option) => option.id === generateForm.scene_scope && option.status !== 'archived',
      )) &&
    (!ambiguousOutfits.value ||
      generateForm.roles.every((role) => role === 'identity_face') ||
      generateForm.outfit_variant_id != null),
)
const requestCount = computed(() => generateForm.roles.length * generateForm.candidate_count)
const boundScenes = computed(() =>
  props.scenes.filter((scene) => scene.reference_subject_id === selectedOwner.value?.subjectId),
)
const historicalAssets = computed(() =>
  props.assets.filter(
    (asset) =>
      asset.entity_type === 'control' ||
      (asset.entity_type === 'scene' && !asset.reference_subject_id),
  ),
)
const locationUnavailable = computed(
  () =>
    !loading.value &&
    (((Number(route.query.character_id) > 0 || Number(route.query.reference_subject_id) > 0) &&
      !selectedOwner.value) ||
      (Number(route.query.reference_task_id) > 0 && !displayedTask.value) ||
      (category.value === 'scene' && !sceneScopeAvailable.value) ||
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
    script_task_id: props.scriptTaskId !== null ? String(props.scriptTaskId) : undefined,
  },
}))

// 单趟预计算各对象已确认数量，避免下拉项渲染期重复执行 O(N×M log M) 筛选排序。
const approvedCountByOwnerKey = computed(() => {
  const counts = new Map<string, number>()
  if (props.projectId === null) return counts
  for (const asset of availableAssets.value) {
    if (asset.project_id !== props.projectId || asset.status !== 'approved') continue
    const key =
      asset.entity_type === 'character'
        ? asset.entity_id !== null
          ? `character:${asset.entity_id}`
          : null
        : asset.reference_subject_id != null
          ? `${asset.entity_type}:${asset.reference_subject_id}`
          : null
    if (key) counts.set(key, (counts.get(key) ?? 0) + 1)
  }
  return counts
})

const approvedCount = (owner: ReferenceOwner) => {
  if (props.projectId === null) return 0
  if (owner.sceneVersionId === undefined) {
    return approvedCountByOwnerKey.value.get(owner.key) ?? 0
  }
  return ownerAssets(availableAssets.value, owner, props.projectId).filter(
    (asset) => asset.status === 'approved',
  ).length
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
        outfit.outline_character_id === selectedOwner.value?.characterId &&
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
      catalog.value.flatMap((item) => item.roles.map((entry) => [entry.role, entry.label_key] as const)),
    ),
)
const roleLabel = (role: string) =>
  t(roleLabelKeyMap.value.get(role as ReferenceRole) || `visualSettings.roleLabels.${role}`)

const taskErrorText = (code: string | null) => {
  if (!code) return ''
  const key = `backendErrors.${code}`
  const translated = t(key)
  return translated === key ? t('referenceLibrary.errors.generate') : translated
}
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
        Math.round((((task.progress.completed || 0) + (task.progress.failed || 0)) / task.progress.total) * 100),
      )
    : 0
const formattedTaskUpdatedAt = computed(() =>
  displayedTask.value ? formatLocalDateTime(displayedTask.value.updated_at, locale?.value ?? 'zh') : '-',
)

const displayedTaskRoles = computed(() => {
  const task = displayedTask.value
  if (!task) return []
  return taskRoles(task).filter((role) => matchesOutfitScope(role, task.outfit_variant_id))
})

const characterLabelById = computed(
  () => new Map(props.characters.map((item) => [item.id, item.label])),
)
const subjectNameById = computed(
  () => new Map(subjects.value.map((item) => [item.id, item.name])),
)
const assetLabel = (asset: VisualAsset) => {
  const ownerName =
    asset.entity_type === 'character'
      ? asset.entity_id !== null
        ? characterLabelById.value.get(asset.entity_id)
        : undefined
      : asset.reference_subject_id != null
        ? subjectNameById.value.get(asset.reference_subject_id)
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
  (image.promoted_asset_id ? availableAssetById.value.get(image.promoted_asset_id)?.status : undefined) ??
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
    script_task_id: props.scriptTaskId ? String(props.scriptTaskId) : undefined,
    character_id: owner?.characterId ? String(owner.characterId) : undefined,
    reference_subject_id: owner?.subjectId ? String(owner.subjectId) : undefined,
    scene_visual_version_id:
      owner?.category === 'scene' && selectedSceneScope.value > 0
        ? String(selectedSceneScope.value)
        : undefined,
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
  const subjectId = Number(route.query.reference_subject_id)
  const requestedTaskId = Number(route.query.reference_task_id)
  const requestedOutfitId =
    route.query.reference_outfit_id == null ? -1 : Number(route.query.reference_outfit_id)
  if (subjectId > 0) {
    const subject = subjects.value.find((item) => item.id === subjectId)
    if (subject) {
      category.value = subject.entity_type
      selectedOwnerKey.value = `${subject.entity_type}:${subject.id}`
    } else {
      selectedOwnerKey.value = null
    }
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
          ? `character:${exactTask.entity_id}`
          : `${exactTask.entity_type}:${exactTask.reference_subject_id}`
    } else {
      selectedOwnerKey.value = null
    }
  } else if (!owners.value.some((owner) => owner.key === selectedOwnerKey.value)) {
    selectedOwnerKey.value = owners.value[0]?.key ?? null
  }
  selectedSceneScope.value = 0
  selectedOutfitScope.value =
    category.value === 'character' && Number.isInteger(requestedOutfitId) && requestedOutfitId >= 0
      ? requestedOutfitId
      : -1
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
  scriptTaskId = props.scriptTaskId,
  explicitJob?: BackgroundJob | null,
) => {
  knownTasks.set(task.id, task)
  taskScriptContexts.set(task.id, scriptTaskId)
  referenceWatchers.watch(task.id, explicitJob)
}

const refresh = async () => {
  const projectId = props.projectId
  const scriptTaskId = props.scriptTaskId
  const requestedTaskId = Number(route.query.reference_task_id)
  const requestedScriptTaskId = Number(route.query.script_task_id)
  const token = ++loadSequence
  if (projectId === null) return
  loading.value = true
  try {
    const [nextCatalog, nextSubjects, nextTasks] = await Promise.all([
      listReferenceCategories(),
      listReferenceSubjects(projectId),
      listReferenceTasks(projectId),
      jobsStore.fetchActiveJobs({ projectId, targetType: 'reference_generation_task' }).catch(() => []),
    ])
    nextTasks.forEach((task) => {
      knownTasks.set(task.id, task)
      // 项目级历史列表没有原脚本信息，不能把浏览中的批次写成每项任务的原归属。
      const requestedContext =
        requestedTaskId === task.id && requestedScriptTaskId > 0 ? requestedScriptTaskId : null
      emit(
        'task',
        task,
        taskScriptContexts.has(task.id) ? taskScriptContexts.get(task.id)! : requestedContext,
      )
    })
    if (token !== loadSequence || projectId !== props.projectId) return
    catalog.value = nextCatalog
    catalogFailed.value = false
    subjects.value = nextSubjects
    tasks.value = nextTasks
    applyLocation()
    nextTasks
      .filter(
        (task) =>
          ['pending', 'running'].includes(task.status) ||
          jobsStore.getActiveJobForTarget('reference_generation_task', task.id) !== null,
      )
      .forEach((task) =>
        watchTask(
          task,
          taskScriptContexts.has(task.id)
            ? taskScriptContexts.get(task.id)!
            : requestedTaskId === task.id
              ? scriptTaskId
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
  selectedSceneScope.value = 0
  selectedOutfitScope.value = -1
  selectedOwnerKey.value = owners.value[0]?.key ?? null
  selectedTaskId.value = currentTasks.value[0]?.id ?? null
  return syncLocation(selectedOwner.value)
}

const selectOwner = (key: string) => {
  selectedOwnerKey.value = key
  selectedSceneScope.value = 0
  selectedOutfitScope.value = -1
  selectedTaskId.value = currentTasks.value[0]?.id ?? null
  bindSceneId.value = null
  return syncLocation(selectedOwner.value)
}

const selectSceneScope = () => {
  selectedSceneScope.value = 0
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
const quickChangeScope = (scope: number) => {
  if (!quickConfirming.value && !loading.value && scope === 0) return selectSceneScope()
}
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

const openSubjectEditor = (edit = false) => {
  editorProjectId.value = props.projectId
  const subject = edit
    ? subjects.value.find((item) => item.id === selectedOwner.value?.subjectId)
    : null
  editedSubjectId.value = subject?.id ?? null
  Object.assign(subjectForm, {
    entity_type: subject?.entity_type ?? (category.value === 'prop' ? 'prop' : 'scene'),
    name: subject?.name ?? '',
    description: subject?.description ?? '',
    negative_constraints: subject?.negative_constraints ?? '',
  })
  subjectDialog.value = true
}

const saveSubject = async () => {
  const projectId = editorProjectId.value
  if (projectId === null || !subjectForm.name.trim() || saving.value) return
  saving.value = true
  try {
    const result =
      editedSubjectId.value === null
        ? await createReferenceSubject(projectId, {
            ...subjectForm,
            name: subjectForm.name.trim(),
          })
        : await updateReferenceSubject(editedSubjectId.value, {
            name: subjectForm.name.trim(),
            description: subjectForm.description,
            negative_constraints: subjectForm.negative_constraints,
          })
    subjectDialog.value = false
    if (projectId === props.projectId) {
      await refresh()
      category.value = result.entity_type
      selectOwner(`${result.entity_type}:${result.id}`)
    }
    ElMessage.success(t('referenceLibrary.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('referenceLibrary.errors.save')))
  } finally {
    saving.value = false
  }
}

const openUpload = (role: ReferenceRole) => {
  if (!selectedOwner.value) return
  editorProjectId.value = props.projectId
  editorOwner.value = { ...selectedOwner.value }
  editorAssets.value = [...props.assets]
  editorOutfits.value = [...props.outfits]
  editorTools.value = [...props.tools]
  editorSceneScopeOptions.value = [...sceneScopeOptions.value]
  uploadForm.scene_scope = selectedSceneScope.value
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
        .filter((character) => character.outline_character_id === owner.characterId)
        .map((character) => character.outfit_variant_id)
        .filter(
          (value): value is number =>
            value !== null &&
            editorOutfits.value.some(
              (outfit) =>
                outfit.id === value &&
                outfit.outline_character_id === owner.characterId &&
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
        outfit.outline_character_id === owner.characterId &&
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
  if (
    projectId === null ||
    !owner ||
    selectedFiles.value.length === 0 ||
    saving.value ||
    (owner.category === 'scene' &&
      uploadForm.scene_scope > 0 &&
      !editorSceneScopeOptions.value.some(
        (option) => option.id === uploadForm.scene_scope && option.status !== 'archived',
      ))
  ) {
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
      if (owner.characterId) form.append('entity_id', String(owner.characterId))
      if (owner.subjectId) form.append('reference_subject_id', String(owner.subjectId))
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
        if (owner.category === 'scene' && selectedOwner.value?.key === owner.key) {
          selectedSceneScope.value = selection.scene_scope
          syncLocation(selectedOwner.value)
        }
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
    entity_id: editorOwner.value.category === 'scene' ? null : editorOwner.value.characterId,
    reference_subject_id: editorOwner.value.subjectId,
    outfit_variant_id: generateForm.outfit_variant_id ?? null,
    tool_preset_id: generateForm.tool_preset_id,
    roles: [...generateForm.roles],
    sizes: toolSupportsSize.value
      ? Object.fromEntries(generateForm.roles.map((role) => [role, { ...generateForm.sizes[role]! }]))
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
  previewReady.value = false
  try {
    const result = await previewReferencePrompts(projectId, {
      ...payload,
      refresh_visual_profiles: force,
    })
    if (token !== promptSequence || !generateDialog.value || projectId !== editorProjectId.value) {
      return
    }
    generateForm.prompts = result.prompts
    promptBaseline.value = JSON.stringify(result.prompts)
    visualProfiles.value = result.visual_profiles || []
    previewReady.value = visualProfiles.value.length > 0
    profileRebuilt.value = result.warnings?.includes('reference.profile_rebuilt') || false
  } catch (error) {
    if (token === promptSequence) {
      ElMessage.error(apiErrorMessage(error, t, t('referenceLibrary.errors.prompt')))
    }
  } finally {
    if (token === promptSequence) promptLoading.value = false
  }
}

const reextractProfiles = async () => {
  if (visualDirty.value || visualBusy.value || promptLoading.value) return
  try {
    await ElMessageBox.confirm(
      t('referenceLibrary.visual.reextractConfirm'),
      t('referenceLibrary.visual.reextract'),
      { type: 'warning' },
    )
  } catch {
    return
  }
  await refreshPrompts(true, true)
}

const profileUpdated = async (profiles: VisualProfile[]) => {
  visualProfiles.value = profiles
  visualDirty.value = false
  previewReady.value = false
  await refreshPrompts(false)
}

const openGenerator = (role: ReferenceRole) => {
  if (!selectedOwner.value) return
  editorProjectId.value = props.projectId
  editorOwner.value = { ...selectedOwner.value }
  inputContextScriptTaskId.value = props.scriptTaskId
  editorAssets.value = [...props.assets]
  editorOutfits.value = [...props.outfits]
  editorTools.value = [...props.tools]
  editorSceneScopeOptions.value = [...sceneScopeOptions.value]
  generateForm.scene_scope = selectedSceneScope.value
  const sizedTools = props.tools.filter(supportsSize)
  Object.assign(generateForm, {
    tool_preset_id:
      sizedTools.find((tool) => tool.is_default)?.id ??
      sizedTools[0]?.id ??
      props.tools[0]?.id ??
      null,
    roles: [role],
    sizes: Object.fromEntries(roleOptions.value.map((item) => [item, defaultReferenceSize(item)])),
    candidate_count: 2,
    output_language: null,
    outfit_variant_id: null,
    source_mode: 'auto',
    source_asset_ids: [],
    prompts: {},
  })
  generateForm.canvas_asset_id = null
  const outfitId = defaultOutfitId(editorOwner.value)
  generateForm.outfit_variant_id = role === 'identity_face' ? null : outfitId
  promptBaseline.value = ''
  visualProfiles.value = []
  previewReady.value = false
  visualDirty.value = false
  visualBusy.value = false
  generateDialog.value = true
  void refreshPrompts(false)
}

const configurationChanged = () => {
  promptSequence += 1
  promptLoading.value = false
  previewReady.value = false
  if (visualDirty.value || visualBusy.value) return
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
      visual_profile_refs: visualProfileRefs(visualProfiles.value),
      prompts: Object.fromEntries(
        generateForm.roles.map((role) => [role, { ...generateForm.prompts[role]! }]),
      ),
    })
    jobsStore.upsertJob(job)
    receiveTask(task, inputContextScriptTaskId.value)
    if (projectId === props.projectId && selectedOwner.value?.key === submittedOwner?.key) {
      if (task.entity_type === 'scene') selectedSceneScope.value = task.entity_id ?? 0
      selectedTaskId.value = task.id
      syncLocation(selectedOwner.value, task.id)
    }
    if (['pending', 'running'].includes(task.status)) {
      watchTask(task, inputContextScriptTaskId.value, job)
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
  // 弹窗使用打开时的项目和设定快照，切换项目不能把已选主体提交到另一项目。
  batchContext.value = JSON.parse(
    JSON.stringify({
      projectId: props.projectId,
      scriptTaskId: props.scriptTaskId,
      characters: props.characters,
      subjects: subjects.value,
      catalog: catalog.value,
      tools: props.tools,
      assets: props.assets,
      outfits: props.outfits,
      currentCharacters: props.currentCharacters || [],
      scenes: props.scenes,
      sceneVersions: props.sceneVersions || [],
      taskUpdates: [],
    }),
  )
}

const batchSubmitted = (createdTasks: ReferenceTask[], createdJobs: BackgroundJob[] = []) => {
  const scriptTaskId = batchContext.value?.scriptTaskId ?? null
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
    receiveTask(task, scriptTaskId)
    if (['pending', 'running'].includes(task.status)) {
      watchTask(
        task,
        scriptTaskId,
        jobByTaskId.get(task.id) ?? jobsStore.getActiveJobForTarget('reference_generation_task', task.id),
      )
    }
  }
  // 保持当前人物和造型；新批次只生成其它造型时，不把当前范围定位到不相符的任务。
  const ownerTasks = createdTasks.filter(
    (task) =>
      task.entity_type === selectedOwner.value?.category &&
      (task.entity_type === 'character'
        ? task.entity_id === selectedOwner.value?.characterId
        : task.reference_subject_id === selectedOwner.value?.subjectId),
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
    if (current.entity_type === 'scene') selectedSceneScope.value = current.entity_id ?? 0
    selectedTaskId.value = current.id
    syncLocation(selectedOwner.value, current.id)
  }
}

const runAction = async (
  key: string,
  action: () => Promise<unknown>,
  reportError = () => true,
) => {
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
          const asset = image.promoted_asset_id ? approvedAssets.value[image.promoted_asset_id] : null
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
    scriptTaskId: props.scriptTaskId,
    category: category.value,
    ownerKey: selectedOwnerKey.value,
    scope: selectedSceneScope.value,
    outfitScope: selectedOutfitScope.value,
    taskId: selectedTaskId.value,
  }
  const sessionActive = () =>
    !libraryDisposed &&
    quickDialog.value &&
    quickSession === context.session &&
    props.projectId === context.projectId &&
    props.scriptTaskId === context.scriptTaskId
  const selectionActive = () =>
    sessionActive() &&
    category.value === context.category &&
    selectedOwnerKey.value === context.ownerKey &&
    selectedSceneScope.value === context.scope &&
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
    const scriptTaskId = taskScriptContexts.get(task.id) ?? props.scriptTaskId
    if (resume) {
      const { job, task: updated } = await continueReferenceTask(task.id)
      jobsStore.upsertJob(job)
      receiveTask(updated, scriptTaskId)
      watchTask(updated, scriptTaskId, job)
      return
    }
    await referenceWatchers.suspend(task.id)
    const updated = await getReferenceTask(task.id)
    receiveTask(updated, scriptTaskId)
  })

const bindScene = () => {
  const subjectId = selectedOwner.value?.subjectId
  const sceneId = bindSceneId.value
  if (!subjectId || !sceneId) return
  return runAction(`bind-${sceneId}`, async () => {
    await bindSceneReferenceSubject(sceneId, subjectId)
    emit('bound', sceneId, subjectId)
    ElMessage.success(t('referenceLibrary.bound'))
  })
}

watch(
  () => props.projectId,
  () => {
    resetQuickPicker()
    approvedAssets.value = {}
    downstreamStaleNotice.value = false
    bindSceneId.value = null
    focusRefreshThrottle.reset()
    loadSequence += 1
    // 已打开的批量弹窗仍属于原项目，只保留其生成订阅，其余列表订阅随项目切换释放。
    const batchIds = new Set(batchContext.value?.taskUpdates.map((task) => task.id) || [])
    referenceWatchers.stopAll(batchIds)
    subjects.value = []
    tasks.value = []
    selectedOwnerKey.value = null
    selectedTaskId.value = null
    void refresh()
  },
  { immediate: true },
)
watch(
  () => props.scriptTaskId,
  () => {
    resetQuickPicker()
    downstreamStaleNotice.value = false
    bindSceneId.value = null
  },
)
watch(
  () => props.assets,
  () => {
    approvedAssets.value = {}
  },
)
watch(
  [category, selectedOwnerKey, selectedSceneScope, selectedOutfitScope, selectedTaskId],
  () => {
    quickSelectedImageKey.value = null
    quickReachedEnd.value = false
  },
  { flush: 'sync' },
)
watch(() => props.characters, applyLocation)
watch(() => props.scenes, applyLocation)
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
        <InfoTip :content="t('referenceLibrary.description')" :label="t('referenceLibrary.title')" />
      </div>
      <div class="library-heading__actions">
        <el-button
          type="primary"
          :class="{ 'ai-gradient-button': canOpenBatch && !generateDialog && !batchContext && !quickDialog }"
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
        <el-button type="primary" size="small" plain @click="router.push(recompileSpecsLocation)">
          <span>{{ t('referenceLibrary.goRecompile') }}</span>
          <el-icon class="btn-trailing-icon" aria-hidden="true"><ArrowRight /></el-icon>
        </el-button>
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

    <!-- 单行合并筛选工具条：分类、参考对象、人物造型与草稿造型行内确认 -->
    <div class="library-filter-bar">
      <el-segmented
        :model-value="category"
        :options="
          categories.map((value) => ({
            value,
            label: t(`referenceLibrary.categories.${value}`),
          }))
        "
        @change="selectCategory($event as ReferenceCategory)"
      />

      <el-select
        v-if="owners.length > 0"
        :model-value="selectedOwnerKey"
        class="owner-selector"
        filterable
        :aria-label="t('referenceLibrary.owner')"
        @change="selectOwner"
      >
        <el-option
          v-for="owner in owners"
          :key="owner.key"
          :value="owner.key"
          :label="`${owner.name} · ${t('referenceLibrary.confirmedCount', { count: approvedCount(owner) })}`"
        />
      </el-select>

      <template v-if="category === 'character' && selectedOwner">
        <el-select
          :model-value="selectedOutfitScope"
          class="outfit-scope-selector"
          filterable
          :aria-label="t('referenceLibrary.applicability')"
          @change="quickChangeOutfit"
        >
          <el-option :value="-1" :label="t('referenceLibrary.allOutfits')" />
          <el-option :value="0" :label="t('referenceLibrary.anyOutfit')" />
          <el-option
            v-for="option in outfitScopeOptions"
            :key="option.id"
            :value="option.id"
            :label="option.label"
          />
        </el-select>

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
      </template>

      <div v-if="category !== 'character'" class="library-filter-bar__subject-actions">
        <el-button :disabled="projectId === null" :icon="Plus" @click="openSubjectEditor()">
          {{ t('referenceLibrary.addSubject', { category: t(`referenceLibrary.categories.${category}`) }) }}
        </el-button>
        <el-button v-if="selectedOwner" :icon="Edit" @click="openSubjectEditor(true)">
          {{ t('referenceLibrary.editSubject') }}
        </el-button>
      </div>
    </div>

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
    <el-empty
      v-if="owners.length === 0"
      :description="t(category === 'character' ? 'referenceLibrary.noCharacters' : 'referenceLibrary.noSubjects')"
    />

    <template v-else-if="selectedOwner">
      <p
        v-if="category !== 'character' && (selectedOwner.description || selectedOwner.negativeConstraints)"
        class="owner-summary"
      >
        <span v-if="selectedOwner.description">{{ selectedOwner.description }}</span>
        <span v-if="selectedOwner.negativeConstraints">
          {{ t('referenceLibrary.constraints') }}{{ colonSeparator }}{{ selectedOwner.negativeConstraints }}
        </span>
      </p>

      <div v-if="category === 'scene' && scenes.length" class="scene-binding">
        <span>
          {{ t('referenceLibrary.boundScenes') }}{{ colonSeparator }}{{ boundScenes.map((scene) => scene.name).join(listSeparator) || t('referenceLibrary.notBound') }}
        </span>
        <el-select
          v-model="bindSceneId"
          :placeholder="t('referenceLibrary.selectScriptScene')"
          :aria-label="t('referenceLibrary.selectScriptScene')"
        >
          <el-option v-for="scene in scenes" :key="scene.id" :value="scene.id" :label="scene.name" />
        </el-select>
        <el-button :disabled="bindSceneId === null" @click="bindScene">
          {{ t('referenceLibrary.bind') }}
        </el-button>
      </div>

      <!-- 4 视角（或场景/道具）槽位卡片：直接内嵌已确认参考图缩略图 -->
      <div class="role-grid">
        <article v-for="role in activeCategoryRoles" :key="role" class="role-card">
          <div class="role-card__header">
            <strong>{{ roleLabel(role) }}</strong>
            <span
              v-if="(approvedSlotMap.get(role)?.length ?? 0) > 0"
              class="count-pill tabular"
            >
              {{ approvedSlotMap.get(role)!.length }}
            </span>
          </div>

          <div class="role-card__thumb">
            <el-image
              v-if="slotPreviewAsset(role)"
              :src="assetImageUrl(slotPreviewAsset(role)!)!"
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
            <span class="role-card__count tabular">
              {{
                t('referenceLibrary.confirmedCount', {
                  count: approvedSlotMap.get(role)?.length ?? 0,
                })
              }}
            </span>
            <div class="role-card__actions">
              <el-button
                size="small"
                :icon="Upload"
                :disabled="category === 'scene' && !sceneScopeEditable"
                @click="openUpload(role)"
              >
                {{ t('referenceLibrary.upload') }}
              </el-button>
              <el-button
                size="small"
                :disabled="tools.length === 0 || (category === 'scene' && !sceneScopeEditable)"
                @click="openGenerator(role)"
              >
                {{ t('referenceLibrary.generate') }}
              </el-button>
            </div>
          </div>
        </article>
      </div>

      <div class="assets-heading">
        <h3>{{ t('referenceLibrary.images') }}</h3>
        <el-segmented
          v-model="statusFilter"
          :options="['all', 'draft', 'approved'].map((value) => ({ value, label: t(`visualSettings.review.${value}`) }))"
        />
      </div>

      <div class="image-grid">
        <article v-for="asset in filteredAssets" :key="asset.id" class="asset-card">
          <el-image
            v-if="assetImageUrl(asset)"
            :src="assetImageUrl(asset)!"
            :preview-src-list="[assetImageUrl(asset)!]"
            :alt="assetLabel(asset)"
            fit="contain"
            lazy
            preview-teleported
          />
          <div v-else class="image-placeholder">{{ t('visualSettings.assets.noLocalPreview') }}</div>
          <strong class="tabular">{{ roleLabel(asset.role) }} · v{{ asset.version }}</strong>
          <span v-if="category === 'character' && asset.role !== 'identity_face'">
            {{ applicabilityLabel(asset) }}
          </span>
          <el-button
            v-if="asset.status === 'draft'"
            type="success"
            plain
            :icon="Check"
            :loading="busyIds.includes(`asset-${asset.id}`)"
            @click="approveAsset(asset)"
          >
            {{ t('visualSettings.approve') }}
          </el-button>
          <el-tag v-else :type="statusType(asset.status)">
            {{ t(`visualSettings.status.${asset.status}`) }}
          </el-tag>
        </article>
      </div>
      <el-empty
        v-if="filteredAssets.length === 0"
        :image-size="60"
        :description="t('referenceLibrary.noImages')"
      />

      <section v-if="scopedTasks.length" class="task-history">
        <h3>{{ t('referenceLibrary.history') }}</h3>
        <el-select
          v-model="selectedTaskId"
          class="task-history__select"
          :aria-label="t('referenceLibrary.history')"
          @change="syncLocation(selectedOwner, $event)"
        >
          <el-option
            v-for="task in scopedTasks"
            :key="task.id"
            :value="task.id"
            :label="`#${task.id} · ${task.tool_name} · ${t(`visualSettings.references.status.${task.status}`)}`"
          />
        </el-select>
        <template v-if="displayedTask">
          <div class="task-actions">
            <JobStatusBadge :status="displayedTask.status" size="sm" />
            <span class="tabular">
              {{ t('referenceLibrary.updatedAt', { time: formattedTaskUpdatedAt }) }}
            </span>
            <el-button
              v-if="['running', 'pending'].includes(displayedTask.status)"
              size="small"
              :loading="busyIds.includes(`task-${displayedTask.id}`)"
              @click="taskAction(displayedTask, false)"
            >
              {{ t('visualSettings.references.suspend') }}
            </el-button>
            <el-button
              v-if="['failed', 'suspended'].includes(displayedTask.status)"
              size="small"
              :loading="busyIds.includes(`task-${displayedTask.id}`)"
              @click="taskAction(displayedTask, true)"
            >
              {{ t('visualSettings.references.continue') }}
            </el-button>
          </div>
          <JobProgressBar
            :percentage="taskProgress(displayedTask)"
            :status="displayedTask.status"
            :label="t('referenceLibrary.history')"
            show-text
          />
          <el-alert
            v-if="displayedTask.error_code"
            type="warning"
            :closable="false"
            :title="taskErrorText(displayedTask.error_code)"
          />
          <div
            v-for="candidate in displayedTask.candidates"
            :key="candidate.candidate_index"
            class="candidate"
          >
            <strong class="tabular">
              {{ t('visualSettings.references.candidate', { index: candidate.candidate_index }) }}
            </strong>
            <div class="image-grid">
              <template v-for="role in displayedTaskRoles" :key="role">
                <article
                  v-for="image in candidate.roles[role]?.images || []"
                  :key="image.id"
                  class="asset-card"
                >
                  <el-image
                    :src="image.object_url"
                    :preview-src-list="[image.object_url]"
                    :alt="`${selectedOwner.name} · ${roleLabel(role)}`"
                    fit="contain"
                    lazy
                    preview-teleported
                  />
                  <strong>{{ roleLabel(role) }}</strong>
                  <el-tag v-if="referenceImageStatus(image) === 'approved'" type="success">
                    {{ t('visualSettings.status.approved') }}
                  </el-tag>
                  <el-button
                    v-else-if="referenceImageStatus(image) === 'draft'"
                    type="success"
                    plain
                    :loading="busyIds.includes(`image-${image.id}`)"
                    @click="approveImage(image.id, displayedTask)"
                  >
                    {{ t('visualSettings.approve') }}
                  </el-button>
                </article>
                <span v-if="!candidate.roles[role]?.images.length" class="candidate-placeholder">
                  {{ roleLabel(role) }} ·
                  {{ t(`visualSettings.references.status.${candidate.roles[role]?.status || 'pending'}`) }}
                </span>
              </template>
            </div>
          </div>
        </template>
      </section>
    </template>

    <el-collapse v-if="historicalAssets.length" class="historical-materials">
      <el-collapse-item :title="t('referenceLibrary.historical')" name="historical">
        <div class="image-grid">
          <article v-for="asset in historicalAssets" :key="asset.id" class="asset-card">
            <el-image
              v-if="assetImageUrl(asset)"
              :src="assetImageUrl(asset)!"
              :preview-src-list="[assetImageUrl(asset)!]"
              :alt="assetLabel(asset)"
              fit="contain"
              lazy
              preview-teleported
            />
            <strong class="tabular">{{ roleLabel(asset.role) }} · v{{ asset.version }}</strong>
            <el-tag>{{ t(`visualSettings.status.${asset.status}`) }}</el-tag>
          </article>
        </div>
      </el-collapse-item>
    </el-collapse>

    <ReferenceQuickPicker
      v-if="quickDialog"
      :categories="categories"
      :category="category"
      :owners="quickOwners"
      :owner-key="selectedOwnerKey"
      :scene-scope="selectedSceneScope"
      :scene-scope-options="sceneScopeOptions"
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
      v-model="subjectDialog"
      :title="t(editedSubjectId === null ? 'referenceLibrary.newSubject' : 'referenceLibrary.editSubject')"
      width="min(620px, 94vw)"
    >
      <el-form label-position="top">
        <el-form-item :label="t('referenceLibrary.name')" required>
          <el-input v-model="subjectForm.name" />
        </el-form-item>
        <el-form-item
          :label="t(editingFixedScene ? 'referenceLibrary.fixedSceneDescription' : 'referenceLibrary.appearance')"
        >
          <template v-if="editingFixedScene" #label>
            <span class="field-with-info">
              {{ t('referenceLibrary.fixedSceneDescription') }}
              <InfoTip
                :content="t('referenceLibrary.fixedSceneHelp')"
                :label="t('referenceLibrary.fixedSceneDescription')"
              />
            </span>
          </template>
          <el-input v-model="subjectForm.description" type="textarea" :rows="4" />
        </el-form-item>
        <el-form-item :label="t('referenceLibrary.constraints')">
          <el-input v-model="subjectForm.negative_constraints" type="textarea" :rows="3" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="subjectDialog = false">{{ t('projects.cancel') }}</el-button>
        <el-button
          type="primary"
          :loading="saving"
          :disabled="!subjectForm.name.trim()"
          @click="saveSubject"
        >
          {{ t('projects.save') }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="uploadDialog"
      :title="t('referenceLibrary.uploadTitle', { name: editorOwner?.name || '' })"
      width="min(620px, 94vw)"
    >
      <el-form label-position="top">
        <el-form-item :label="t('referenceLibrary.purpose')">
          <el-select v-model="uploadForm.role">
            <el-option v-for="role in roleOptions" :key="role" :value="role" :label="roleLabel(role)" />
          </el-select>
        </el-form-item>
        <el-form-item
          v-if="editorOwner?.category === 'character' && uploadForm.role !== 'identity_face'"
          :label="t('referenceLibrary.applicability')"
        >
          <template #label>
            <span class="field-with-info">
              {{ t('referenceLibrary.applicability') }}
              <InfoTip :content="t('referenceLibrary.outfitHelp')" :label="t('referenceLibrary.applicability')" />
            </span>
          </template>
          <el-select
            v-model="uploadForm.outfit_variant_id"
            clearable
            :value-on-clear="null"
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
        <el-form-item>
          <template #label>
            <span class="field-with-info">
              {{ t('visualSettings.image') }}
              <InfoTip :content="t('referenceLibrary.uploadHelp')" :label="t('visualSettings.image')" />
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
            {{ t('referenceLibrary.pendingUploads', { count: selectedFiles.length }, selectedFiles.length) }}{{ colonSeparator }}{{ selectedFiles.map((file) => file.name).join(listSeparator) }}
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

    <!-- 单对象参考图生成弹窗：960px 双栏（左栏参数 + 紧凑 W×H，右栏视觉摘要 + 提示词） -->
    <el-dialog
      v-model="generateDialog"
      class="reference-generate-dialog"
      :title="t('referenceLibrary.generateTitle', { name: editorOwner?.name || '' })"
      width="min(960px, calc(100vw - 32px))"
      top="24px"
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

          <el-form-item :label="t('aiOutputLanguage.label')">
            <template #label>
              <span class="field-with-info">
                {{ t('aiOutputLanguage.label') }}
                <InfoTip :content="t('aiOutputLanguage.runHelp')" :label="t('aiOutputLanguage.label')" />
              </span>
            </template>
            <OutputLanguageSelect
              v-model="generateForm.output_language"
              variant="form"
              :disabled="promptLoading || submitting"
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
            :label="t('referenceLibrary.applicability')"
          >
            <template #label>
              <span class="field-with-info">
                {{ t('referenceLibrary.applicability') }}
                <InfoTip :content="t('referenceLibrary.outfitHelp')" :label="t('referenceLibrary.applicability')" />
              </span>
            </template>
            <el-select
              v-model="generateForm.outfit_variant_id"
              clearable
              :value-on-clear="null"
              :placeholder="t(ambiguousOutfits ? 'referenceLibrary.chooseOutfit' : 'referenceLibrary.anyOutfit')"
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

          <el-form-item v-if="generateForm.roles.length" :label="t('referenceLibrary.sizeInlineLabel')">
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
              <div
                v-for="role in generateForm.roles"
                :key="role"
                class="size-inline-row"
              >
                <span class="size-inline-row__role">{{ roleLabel(role) }}</span>
                <div v-if="generateForm.sizes[role]" class="size-inline-row__inputs">
                  <el-input-number
                    v-model="generateForm.sizes[role]!.width"
                    class="tabular size-inline-input"
                    size="small"
                    controls-position="right"
                    :min="256"
                    :max="2048"
                    :step="32"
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
                    :min="256"
                    :max="2048"
                    :step="32"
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

          <el-form-item :label="t('referenceLibrary.inputImages')">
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
              :options="['auto', 'none', 'manual'].map((value) => ({ value, label: t(`referenceLibrary.sourceModes.${value}`) }))"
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
                  :src="sourcePreview(id)!"
                  :alt="sourcePreviewAlt(id)"
                  fit="contain"
                />
                <span v-else class="help tabular">
                  #{{ id }} · {{ t('visualSettings.assets.noLocalPreview') }}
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

          <el-form-item v-if="requiresCanvas" :label="t('referenceInputs.canvas')" required>
            <template #label>
              <span class="field-with-info">
                {{ t('referenceInputs.canvas') }}
                <InfoTip :content="t('referenceLibrary.canvasHelp')" :label="t('referenceInputs.canvas')" />
              </span>
            </template>
            <el-select
              v-model="generateForm.canvas_asset_id"
              clearable
              :value-on-clear="null"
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
                :disabled="visualDirty || visualBusy || promptLoading || submitting || !visualProfiles.length"
                @click="reextractProfiles"
              >
                {{ t('referenceLibrary.visual.reextract') }}
              </el-button>
              <el-button
                size="small"
                :icon="Refresh"
                :loading="promptLoading"
                :disabled="
                  visualDirty ||
                  visualBusy ||
                  submitting ||
                  generateForm.roles.length === 0 ||
                  generateForm.tool_preset_id === null
                "
                @click="refreshPrompts()"
              >
                {{ t('referenceLibrary.refreshPrompts') }}
              </el-button>
            </div>
          </div>

          <el-alert
            v-if="!previewReady && !promptLoading"
            class="gen-dialog-alert"
            type="warning"
            :closable="false"
            :title="t('referenceLibrary.visual.notReady')"
          />
          <el-alert
            v-if="profileRebuilt"
            class="gen-dialog-alert"
            type="info"
            :closable="false"
            :title="t('referenceLibrary.visual.rebuilt')"
          />

          <VisualProfileEditor
            :profiles="visualProfiles"
            :disabled="promptLoading || submitting"
            :confirm-replacement="confirmPromptReplacement"
            @updated="profileUpdated"
            @dirty="visualDirty = $event"
            @busy="visualBusy = $event"
          />

          <div v-loading="promptLoading" class="gen-dialog-prompt-tabs">
            <el-tabs>
              <el-tab-pane v-for="role in generateForm.roles" :key="role" :label="roleLabel(role)">
                <el-form-item :label="t('imageSpecs.positivePrompt')">
                  <el-input
                    :model-value="generateForm.prompts[role]?.positive || ''"
                    type="textarea"
                    :rows="5"
                    @update:model-value="
                      generateForm.prompts[role] = {
                        positive: $event,
                        negative: generateForm.prompts[role]?.negative || '',
                      }
                    "
                  />
                </el-form-item>
                <el-collapse>
                  <el-collapse-item :title="t('imageSpecs.negativePromptTitle')" :name="role">
                    <el-input
                      :model-value="generateForm.prompts[role]?.negative || ''"
                      type="textarea"
                      :rows="3"
                      @update:model-value="
                        generateForm.prompts[role] = {
                          positive: generateForm.prompts[role]?.positive || '',
                          negative: $event,
                        }
                      "
                    />
                  </el-collapse-item>
                </el-collapse>
              </el-tab-pane>
            </el-tabs>
          </div>
        </div>
      </el-form>
      <template #footer>
        <el-button @click="generateDialog = false">{{ t('projects.cancel') }}</el-button>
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

.btn-trailing-icon {
  margin-left: 4px;
  font-size: 13px;
}

.library-tool-guidance {
  margin-bottom: 14px;
}

/* 单行合并筛选工具条：分类 + 参考对象 + 人物造型 + 草稿造型行内确认 */
.library-filter-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  margin-bottom: 16px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.owner-selector {
  flex: 1 1 220px;
  max-width: 300px;
  min-width: 180px;
}

.outfit-scope-selector {
  flex: 1 1 220px;
  max-width: 300px;
  min-width: 180px;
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

.library-filter-bar__subject-actions {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-left: auto;
}

.library-filter-bar__subject-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.owner-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 16px;
  margin: 0 0 14px;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.scene-binding {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  margin-bottom: 16px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
  font-size: 13px;
  color: var(--c-ink-secondary);
}

.scene-binding .el-select {
  width: 240px;
  max-width: 100%;
}

/* 4 视角槽位卡片：内嵌已确认参考图缩略图 */
.role-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 22px;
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
  margin-bottom: 14px;
}

.assets-heading h3,
.task-history h3,
.gen-dialog-section-title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.image-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 184px), 1fr));
  gap: 12px;
}

.asset-card {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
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
  height: 200px;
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

.asset-card strong {
  color: var(--c-ink-primary);
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.asset-card > span {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.task-history {
  margin-top: 22px;
  padding-top: 18px;
  border-top: 1px solid var(--c-border);
}

.task-history__select {
  width: 520px;
  max-width: 100%;
  margin: 12px 0;
}

.task-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}

.task-actions > span {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.task-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.candidate {
  margin-top: 16px;
}

.candidate > strong {
  display: block;
  margin-bottom: 10px;
  color: var(--c-ink-primary);
  font-size: 13px;
}

.candidate-placeholder {
  padding: 12px;
  border: 1px dashed var(--c-border);
  border-radius: var(--radius-sm);
  color: var(--c-ink-muted);
  font-size: 12px;
}

.historical-materials {
  margin-top: 20px;
}

.historical-materials p {
  margin: 0 0 12px;
  color: var(--c-ink-muted);
  font-size: 13px;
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

  .owner-selector,
  .outfit-scope-selector,
  .scene-binding .el-select {
    max-width: 100%;
    width: 100%;
  }

  .library-filter-bar__subject-actions {
    width: 100%;
    margin-left: 0;
  }

  .role-grid {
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
