<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { RouterLink, useRoute, type RouteLocationRaw } from 'vue-router'

import { ApiError, apiErrorMessage } from '@/api/errors'
import { currentDrawing } from '@/api/http'
import type { ImageGenerationTool } from '@/api/imageGeneration'
import {
  listImageSpecPresets,
  renderNegativePresetForPromptType,
  type ImageSpecPreset,
} from '@/api/imageSpecs'
import { isActiveJobStatus, type BackgroundJob, type JobStatus, type JobStreamEvent } from '@/api/jobs'
import {
  createReferenceBatch,
  previewReferencePrompts,
  submitReferencePromptBatch,
  type ReferenceCategory,
  type ReferenceCategoryDefinition,
  type ReferencePromptPreview,
  type ReferenceRequest,
  type ReferenceRole,
  type ReferenceSize,
  type ReferenceTask,
  type ReferenceTaskRequest,
} from '@/api/references'
import type { OutfitVariant, ProjectProp, ProjectScene, VisualAsset } from '@/api/visualSettings'
import type { AIOutputLanguageOverride } from '@/api/settings'
import JobInlineBanner from '@/components/jobs/JobInlineBanner.vue'
import JobProgressBar from '@/components/jobs/JobProgressBar.vue'
import JobStatusBadge from '@/components/jobs/JobStatusBadge.vue'
import InfoTip from '@/components/workspace/InfoTip.vue'
import OutputLanguageSelect from '@/components/workspace/OutputLanguageSelect.vue'
import { useJob } from '@/composables/useJob'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'
import {
  createReferencePromptBatchRunState,
  reduceReferencePromptBatchEvent,
  type ReferencePromptBatchRunState,
} from '@/runs/referencePromptBatch'
import { useActivityCenterStore } from '@/stores/activityCenter'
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
import { normalizeActivityStatus } from '@/utils/workspaceActivity'
import { outfitLabel, ownerAssets, type ReferenceOwner } from './referenceLibrary'

const props = defineProps<{
  projectId: number
  characters: Array<{ id: number; label: string }>
  scenes: ProjectScene[]
  propsList: ProjectProp[]
  catalog: ReferenceCategoryDefinition[]
  tools: ImageGenerationTool[]
  assets: VisualAsset[]
  outfits: OutfitVariant[]
  currentCharacters: Array<{ character_id: number; outfit_variant_id: number | null }>
  negativePresets?: ImageSpecPreset[]
  taskUpdates?: ReferenceTask[]
}>()

const emit = defineEmits<{
  close: []
  submitted: [tasks: ReferenceTask[], jobs?: BackgroundJob[]]
}>()

const { locale, t } = useI18n()
const route = useRoute()
const isZhLocale = computed(() => String(locale?.value ?? 'zh').toLowerCase().startsWith('zh'))
const listSeparator = computed(() => (isZhLocale.value ? '、' : ', '))
const semicolonSeparator = computed(() => (isZhLocale.value ? '；' : '; '))

const jobsStore = useJobsStore()
const activityCenter = useActivityCenterStore()

const supportsSize = (tool: ImageGenerationTool) =>
  tool.provider === 'openai_images_compatible' ||
  tool.provider === 'gemini_generate_content' ||
  ['render.width', 'render.height'].every((source) =>
    tool.bindings?.bindings?.some((binding) => binding.source === source),
  )

const form = reactive({
  toolId: (props.tools.find((tool) => tool.is_default)?.id ?? props.tools[0]?.id ?? null) as
    | number
    | null,
  candidateCount: 2,
  outputLanguage: null as AIOutputLanguageOverride,
  sourceMode: 'auto' as 'auto' | 'none',
  keys: { character: [], scene: [], prop: [] } as Record<ReferenceCategory, string[]>,
  roles: Object.fromEntries(
    props.catalog.map((item) => [
      item.entity_type,
      item.roles
        .filter((entry) => !['identity_side', 'identity_back'].includes(entry.role))
        .map((entry) => entry.role),
    ]),
  ) as Record<ReferenceCategory, ReferenceRole[]>,
  sizes: Object.fromEntries(
    props.catalog.flatMap((item) =>
      item.roles.map(({ role }) => [
        role,
        referenceSizeForTier(
          role,
          inferReferenceTierForTool(
            props.tools.filter(supportsSize).find((tool) => tool.is_default) ??
              props.tools.filter(supportsSize)[0] ??
              props.tools[0] ??
              null,
          ),
        ),
      ]),
    ),
  ) as Record<ReferenceRole, ReferenceSize>,
  negativePresetId: null as number | null,
  negativePrompt: '',
  skipApproved: false,
})

const negativePresetsList = ref<ImageSpecPreset[]>(props.negativePresets ? [...props.negativePresets] : [])
const negativePromptEdited = ref(false)
const settingsNegativePresetsLocation = computed<RouteLocationRaw>(() => ({
  path: '/settings',
  query: { tab: 'image-tools', section: 'negative-presets', return_to: route.fullPath },
  hash: '#negative-presets',
}))

const categories = props.catalog.map((item) => item.entity_type)
const owners: ReferenceOwner[] = [
  ...props.characters.map((character) => ({
    key: `character:${character.id}`,
    category: 'character' as const,
    name: character.label,
    characterId: character.id,
    sceneId: null,
    propId: null,
    description: '',
  })),
  ...props.scenes
    .filter((scene) => scene.status !== 'archived')
    .map((scene) => ({
      key: `scene:${scene.id}`,
      category: 'scene' as const,
      name: scene.name,
      characterId: null,
      sceneId: scene.id,
      propId: null,
      description: scene.environment_details,
    })),
  ...props.propsList
    .filter((prop) => prop.status !== 'archived')
    .map((prop) => ({
      key: `prop:${prop.id}`,
      category: 'prop' as const,
      name: prop.name,
      characterId: null,
      sceneId: null,
      propId: prop.id,
      description: prop.description,
    })),
]

const ownersByCategory: Record<ReferenceCategory, ReferenceOwner[]> = {
  character: owners.filter((owner) => owner.category === 'character'),
  scene: owners.filter((owner) => owner.category === 'scene'),
  prop: owners.filter((owner) => owner.category === 'prop'),
}

const catalogRolesByCategory: Record<
  ReferenceCategory,
  Array<{ role: ReferenceRole; label_key: string }>
> = {
  character: props.catalog.find((item) => item.entity_type === 'character')?.roles ?? [],
  scene: props.catalog.find((item) => item.entity_type === 'scene')?.roles ?? [],
  prop: props.catalog.find((item) => item.entity_type === 'prop')?.roles ?? [],
}

const roleLabelKeyMap = new Map<string, string>(
  props.catalog.flatMap((item) => item.roles.map((entry) => [entry.role, entry.label_key] as const)),
)

const selections = reactive<Record<string, { outfitIds: number[]; canvasId: number | null }>>({})
// 每个主体单独保存服装及画布，不把同一人物或场景的输入套到其它对象。
for (const owner of owners) {
  const currentIds = [
    ...new Set(
      props.currentCharacters
        .filter((character) => character.character_id === owner.characterId)
        .map((character) => character.outfit_variant_id)
        .filter(
          (id): id is number =>
            id !== null &&
            props.outfits.some((outfit) => outfit.id === id && outfit.status !== 'archived'),
        ),
    ),
  ]
  selections[owner.key] = {
    outfitIds:
      owner.category === 'character'
        ? currentIds.length === 1
          ? currentIds
          : currentIds.length
            ? []
            : [0]
        : [],
    canvasId: null,
  }
}

const selectedOwners = computed(() =>
  owners.filter((owner) => form.keys[owner.category]?.includes(owner.key)),
)
const selectedTool = computed(() => props.tools.find((tool) => tool.id === form.toolId))
const customSizes = computed(() => Boolean(selectedTool.value && supportsSize(selectedTool.value)))
const needsCanvas = computed(() =>
  Boolean(selectedTool.value?.capabilities.reference_images?.requires_canvas),
)
const canvasOptions = computed(() =>
  props.assets.filter(
    (asset) =>
      asset.project_id === props.projectId &&
      asset.status === 'approved' &&
      ['character', 'scene', 'prop'].includes(asset.entity_type) &&
      Boolean(asset.object_url),
  ),
)

const outfitsByCharacterId = computed(() => {
  const map = new Map<number, OutfitVariant[]>()
  for (const outfit of props.outfits) {
    if (outfit.status === 'archived') continue
    const list = map.get(outfit.character_id)
    if (list) list.push(outfit)
    else map.set(outfit.character_id, [outfit])
  }
  return map
})

const outfitById = computed(() => new Map(props.outfits.map((outfit) => [outfit.id, outfit])))

const outfitOptions = (owner: ReferenceOwner) =>
  owner.characterId !== null ? (outfitsByCharacterId.value.get(owner.characterId) ?? []) : []

const selectAllOutfits = (owner: ReferenceOwner) => {
  selections[owner.key]!.outfitIds = outfitOptions(owner).map((outfit) => outfit.id)
}

const roleLabel = (role: ReferenceRole) =>
  t(roleLabelKeyMap.get(role) || `visualSettings.roleLabels.${role}`)

const characterLabelById = computed(
  () => new Map(props.characters.map((item) => [item.id, item.label])),
)
const sceneNameById = computed(() => new Map(props.scenes.map((item) => [item.id, item.name])))
const propNameById = computed(() => new Map(props.propsList.map((item) => [item.id, item.name])))

const canvasAssetLabel = (asset: VisualAsset) => {
  const ownerName =
    asset.entity_type === 'character' && asset.character_id !== null
      ? characterLabelById.value.get(asset.character_id)
      : asset.entity_type === 'scene' && asset.scene_id !== null
        ? sceneNameById.value.get(asset.scene_id)
        : asset.entity_type === 'prop' && asset.prop_id !== null
          ? propNameById.value.get(asset.prop_id)
          : undefined
  return `${ownerName || t(`referenceLibrary.categories.${asset.entity_type}`)} · ${t(`visualSettings.roleLabels.${asset.role}`)} · v${asset.version}`
}

const selectedRoles = computed(() => [
  ...new Set(selectedOwners.value.flatMap((owner) => form.roles[owner.category] || [])),
])

const ownersWithExtraOptions = computed(() =>
  selectedOwners.value.filter(
    (owner) =>
      owner.category === 'scene' ||
      needsCanvas.value ||
      (owner.category === 'character' && form.roles.character.some((role) => role !== 'identity_face')),
  ),
)

const ownerApprovedCount = (owner: ReferenceOwner) =>
  ownerAssets(props.assets, owner, props.projectId).filter((asset) => asset.status === 'approved')
    .length

const hasApprovedSlot = (
  owner: ReferenceOwner,
  role: ReferenceRole,
  outfitId: number | null | undefined,
): boolean =>
  ownerAssets(props.assets, owner, props.projectId).some((asset) => {
    if (asset.status !== 'approved' || asset.role !== role) return false
    if (owner.category !== 'character' || role === 'identity_face') return true
    return (asset.outfit_variant_id ?? null) === (outfitId ?? null)
  })

const approvedOverlapCount = computed(() =>
  rawRequests().reduce(
    (sum, item) =>
      sum +
      item.request.roles.filter((role) =>
        hasApprovedSlot(item.owner, role, item.request.outfit_variant_id),
      ).length,
    0,
  ),
)

const plannedTasks = computed(() => requests())
const requestCount = computed(() =>
  plannedTasks.value.reduce((count, item) => count + item.request.roles.length * form.candidateCount, 0),
)

const referenceSizeTiers: readonly ReferenceSizeTierKey[] = ['1k', '2k', '3k']
const applyBatchSizeTier = (tier: ReferenceSizeTierKey) => {
  for (const item of props.catalog) {
    for (const entry of item.roles) {
      form.sizes[entry.role] = referenceSizeForTier(entry.role, tier)
    }
  }
}

const selectionValid = computed(
  () =>
    selectedOwners.value.length > 0 &&
    plannedTasks.value.length > 0 &&
    plannedTasks.value.length <= 100 &&
    Boolean(selectedTool.value) &&
    selectedOwners.value.every(
      (owner) =>
        (form.roles[owner.category]?.length || 0) > 0 &&
        (!needsCanvas.value ||
          canvasOptions.value.some((asset) => asset.id === selections[owner.key]!.canvasId)) &&
        (owner.category !== 'character' ||
          !form.roles.character.some((role) => role !== 'identity_face') ||
          (selections[owner.key]!.outfitIds.length > 0 &&
            selections[owner.key]!.outfitIds.every(
              (id) => id === 0 || outfitOptions(owner).some((outfit) => outfit.id === id),
            ))),
    ) &&
    (!customSizes.value ||
      selectedRoles.value.every((role) =>
        isValidRenderSize(form.sizes[role]?.width, form.sizes[role]?.height),
      )),
)

type PromptStatus = 'pending' | 'preparing' | 'ready' | 'failed'
type PromptState = { status: PromptStatus; error: string }
type PreparedRow = {
  key: string
  owner: ReferenceOwner
  request: ReferenceTaskRequest
  error: string
  baseline: string
  ready: boolean
  running: boolean
  activeTab: string
  states: Partial<Record<ReferenceRole, PromptState>>
}

const rows = ref<PreparedRow[]>([])
// 按完整准备输入缓存方案，返回阶段和重新勾选对象都不丢失人工编辑。
const rowCache = new Map<string, PreparedRow>()
const stage = ref(0)
const preparing = ref(false)
const submitting = ref(false)
const reviewing = computed(() => stage.value === 1)
const createdTasks = ref<ReferenceTask[]>([])
const submittedInput = ref('')
const currentInput = computed(() =>
  JSON.stringify({
    items: rows.value.map((row) => row.request),
    negative_prompt: form.negativePrompt,
    negative_prompt_preset_id: form.negativePresetId,
  }),
)
const draftChanged = computed(() => currentInput.value !== submittedInput.value)
const selectionLocked = computed(
  () => preparing.value || submitting.value || rows.value.some((row) => row.running),
)

const selectedToolSupportsNegative = computed(() =>
  toolSupportsNegativePrompt(selectedTool.value),
)

const syncBatchNegativePrompt = (force = false) => {
  if (!force && negativePromptEdited.value) return
  const preset =
    negativePresetsList.value.find((item) => item.id === form.negativePresetId) ?? null
  form.negativePrompt = renderNegativePresetForPromptType(
    preset,
    selectedTool.value?.prompt_type,
  )
}

const handleBatchNegativePresetChange = () => {
  negativePromptEdited.value = false
  syncBatchNegativePrompt(true)
}

const initBatchNegativePresets = async () => {
  if (!props.negativePresets || props.negativePresets.length === 0) {
    try {
      negativePresetsList.value = await listImageSpecPresets('negative_prompt')
    } catch {
      negativePresetsList.value = []
    }
  }
  const defaultPreset =
    negativePresetsList.value.find((item) => item.is_default) ??
    negativePresetsList.value[0] ??
    null
  form.negativePresetId = defaultPreset?.id ?? null
  negativePromptEdited.value = false
  syncBatchNegativePrompt(true)
}

watch(
  () => props.negativePresets,
  (next) => {
    if (!next || next.length === 0) return
    negativePresetsList.value = [...next]
    if (
      form.negativePresetId === null ||
      !negativePresetsList.value.some((item) => item.id === form.negativePresetId)
    ) {
      const defaultPreset =
        negativePresetsList.value.find((item) => item.is_default) ??
        negativePresetsList.value[0] ??
        null
      form.negativePresetId = defaultPreset?.id ?? null
    }
    syncBatchNegativePrompt(false)
  },
)

watch(
  () => form.toolId,
  () => {
    syncBatchNegativePrompt(false)
    applyBatchSizeTier(inferReferenceTierForTool(selectedTool.value))
  },
)

onMounted(() => {
  void initBatchNegativePresets()
})

// 复用素材库已有的任务订阅，弹窗只展示本次创建的任务，不重复提交或建立订阅。
const generationTasks = computed(() =>
  createdTasks.value.map(
    (task) =>
      props.taskUpdates?.find(
        (update) => update.id === task.id && update.project_id === props.projectId,
      ) || task,
  ),
)
const generationComplete = computed(
  () =>
    generationTasks.value.length > 0 &&
    generationTasks.value.every((task) => task.status === 'succeeded'),
)
const generationAttention = computed(() =>
  generationTasks.value.some((task) => ['failed', 'suspended'].includes(task.status)),
)

const taskProgress = (task: ReferenceTask) => {
  const total = task.progress?.total ?? task.selected_roles.length * task.candidate_count
  const completed = task.progress?.completed ?? 0
  const failed = task.progress?.failed ?? 0
  return {
    total,
    completed,
    failed,
    percentage: total ? Math.min(100, Math.round((completed / total) * 100)) : 0,
  }
}

const generationProgress = computed(() => {
  const totals = generationTasks.value.reduce(
    (sum, task) => {
      const item = taskProgress(task)
      return {
        total: sum.total + item.total,
        completed: sum.completed + item.completed,
        failed: sum.failed + item.failed,
      }
    },
    { total: 0, completed: 0, failed: 0 },
  )
  return {
    ...totals,
    percentage: totals.total
      ? Math.min(100, Math.round((totals.completed / totals.total) * 100))
      : 0,
  }
})

const generationBarStatus = computed<JobStatus>(() => {
  if (generationComplete.value) return 'succeeded'
  if (generationTasks.value.some((task) => task.status === 'failed')) return 'failed'
  if (generationTasks.value.some((task) => task.status === 'suspended')) return 'suspended'
  if (generationTasks.value.some((task) => task.status === 'running')) return 'running'
  return 'queued'
})

const selectionLabel = (name: string, outfitId: number | null | undefined) => {
  const outfit = outfitId ? outfitById.value.get(outfitId) : undefined
  return outfit ? `${name} · ${outfitLabel(outfit)}` : `${name} · ${t('referenceLibrary.anyOutfit')}`
}

const rowLabel = (row: PreparedRow) =>
  row.owner.category === 'character'
    ? selectionLabel(row.owner.name, row.request.outfit_variant_id)
    : row.owner.name

let sequence = 0
let disposed = false
type ActivePromptBatch = {
  token: number
  jobId: number
  targetProjectId: number
  rows: PreparedRow[]
  rolesList: ReferenceRole[][]
  finished: Set<number>
  resolve: () => void
}
let activeBatch: ActivePromptBatch | null = null
const activeBatchJobId = ref<number | null>(null)

const promptStatusToJobStatus = (status: PromptStatus): JobStatus => {
  if (status === 'preparing') return 'running'
  if (status === 'ready') return 'succeeded'
  if (status === 'failed') return 'failed'
  return 'queued'
}

const progress = computed(() => {
  const states = rows.value.flatMap((row) => row.request.roles.map((role) => row.states[role]!))
  const completed = states.filter((state) => state.status === 'ready').length
  const failed = states.filter((state) => state.status === 'failed').length
  return {
    total: states.length,
    completed,
    failed,
    pending: states.filter((state) => state.status === 'pending').length,
    percentage: states.length ? Math.round(((completed + failed) / states.length) * 100) : 0,
  }
})

const promptBarStatus = computed<JobStatus>(() => {
  if (preparing.value) return 'running'
  if (progress.value.failed > 0) return 'failed'
  if (progress.value.total > 0 && progress.value.completed === progress.value.total) return 'succeeded'
  return 'queued'
})

const currentPrompts = computed(() =>
  rows.value
    .filter((row) => row.running)
    .map(
      (row) =>
        `${rowLabel(row)} · ${row.request.roles
          .filter((role) => row.states[role]?.status === 'preparing')
          .map(roleLabel)
          .join(listSeparator.value)}`,
    )
    .join(semicolonSeparator.value),
)

const syncRow = (row: PreparedRow) => {
  row.error = row.request.roles.map((role) => row.states[role]?.error).find(Boolean) || ''
  row.ready = row.request.roles.every((role) => row.states[role]?.status === 'ready')
}

function rawRequests(): Array<{ owner: ReferenceOwner; request: ReferenceRequest }> {
  return selectedOwners.value.flatMap((owner) => {
    const selection = selections[owner.key]!
    const roles = [...form.roles[owner.category]]
    const bodyRoles = roles.filter((role) => role !== 'identity_face')
    const outfitIds = [...new Set(selection.outfitIds)].sort((a, b) => a - b)
    // 脸部在多造型之间共用，只准备一份；身体图按明确造型分别冻结。
    const variants =
      owner.category !== 'character' || !bodyRoles.length
        ? [{ outfitId: null, roles }]
        : outfitIds.length === 1
          ? [{ outfitId: outfitIds[0] || null, roles }]
          : [
              ...(roles.includes('identity_face')
                ? [{ outfitId: null, roles: ['identity_face'] as ReferenceRole[] }]
                : []),
              ...outfitIds.map((id) => ({ outfitId: id || null, roles: bodyRoles })),
            ]
    return variants.map((variant) => ({
      owner,
      request: {
        entity_type: owner.category,
        character_id: owner.characterId,
        scene_id: owner.sceneId,
        prop_id: owner.propId,
        outfit_variant_id: variant.outfitId,
        tool_preset_id: form.toolId!,
        roles: variant.roles,
        source_mode: form.sourceMode,
        canvas_asset_id: needsCanvas.value ? selection.canvasId : null,
        // 固定尺寸工作流不接收宽高覆盖；支持尺寸输入的工具才冻结各用途的自定义尺寸。
        sizes: customSizes.value
          ? Object.fromEntries(variant.roles.map((role) => [role, { ...form.sizes[role] }]))
          : {},
        ...(form.outputLanguage ? { output_language: form.outputLanguage } : {}),
      },
    }))
  })
}

function requests(): Array<{ owner: ReferenceOwner; request: ReferenceRequest }> {
  const items = rawRequests()
  if (!form.skipApproved) return items
  return items.flatMap((item) => {
    const remainingRoles = item.request.roles.filter(
      (role) => !hasApprovedSlot(item.owner, role, item.request.outfit_variant_id),
    )
    if (!remainingRoles.length) return []
    return [
      {
        owner: item.owner,
        request: {
          ...item.request,
          roles: remainingRoles,
          sizes: customSizes.value
            ? Object.fromEntries(remainingRoles.map((role) => [role, { ...form.sizes[role] }]))
            : {},
        },
      },
    ]
  })
}

const requestKey = (owner: ReferenceOwner, request: ReferenceRequest) =>
  JSON.stringify([
    owner.key,
    request.tool_preset_id,
    props.tools.find((tool) => tool.id === request.tool_preset_id)?.prompt_type,
    request.character_id,
    request.scene_id,
    request.prop_id,
    request.outfit_variant_id,
    request.source_mode,
    request.canvas_asset_id,
    request.output_language ?? null,
    [...request.roles].sort(),
  ])

const selectionMatches = computed(
  () =>
    selectionValid.value &&
    requests().length === rows.value.length &&
    requests().every((item, index) => {
      const row = rows.value[index]!
      return (
        requestKey(item.owner, item.request) === requestKey(row.owner, row.request) &&
        row.request.candidate_count === form.candidateCount &&
        item.request.roles.every(
          (role) =>
            item.request.sizes?.[role]?.width === row.request.sizes?.[role]?.width &&
            item.request.sizes?.[role]?.height === row.request.sizes?.[role]?.height,
        )
      )
    }),
)

const applyPreview = (
  row: PreparedRow,
  preview: ReferencePromptPreview,
  roles = row.request.roles,
) => {
  const baseline = row.baseline ? JSON.parse(row.baseline) : {}
  for (const role of roles) {
    const prompt = preview.prompts[role]
    if (typeof prompt === 'string' && prompt.trim()) {
      row.request.prompts[role] = prompt
      baseline[role] = prompt
      row.states[role] = { status: 'ready', error: '' }
    } else {
      row.states[role] = { status: 'failed', error: t('referenceLibrary.errors.prompt') }
    }
  }
  row.baseline = JSON.stringify(baseline)
}

const toPreviewRequest = (request: ReferenceTaskRequest): ReferenceRequest => ({
  entity_type: request.entity_type,
  character_id: request.character_id,
  scene_id: request.scene_id,
  prop_id: request.prop_id,
  outfit_variant_id: request.outfit_variant_id,
  tool_preset_id: request.tool_preset_id,
  roles: request.roles,
  source_mode: request.source_mode,
  source_asset_ids: request.source_asset_ids,
  canvas_asset_id: request.canvas_asset_id,
  sizes: request.sizes,
  refresh_prompts: request.refresh_prompts,
  ...(request.output_language ? { output_language: request.output_language } : {}),
})

const prepareRow = async (
  row: PreparedRow,
  token: number,
  force = false,
  roles = row.request.roles,
) => {
  row.ready = false
  row.running = true
  for (const role of roles) row.states[role] = { status: 'preparing', error: '' }
  try {
    const selection = toPreviewRequest(row.request)
    const preview = await previewReferencePrompts(props.projectId, {
      ...selection,
      roles,
      sizes: Object.fromEntries(
        roles
          .filter((role) => selection.sizes?.[role])
          .map((role) => [role, selection.sizes![role]]),
      ),
      refresh_prompts: force,
    })
    if (token !== sequence) return
    applyPreview(row, preview, roles)
  } catch (error) {
    if (token === sequence) {
      for (const role of roles) {
        row.states[role] = {
          status: 'failed',
          error: apiErrorMessage(error, t, t('referenceLibrary.errors.prompt')),
        }
      }
    }
  } finally {
    if (token === sequence) {
      row.running = false
      syncRow(row)
    }
  }
}

const formatJobError = (errorCode: unknown, errorParams: unknown, fallback: string) =>
  apiErrorMessage(
    new ApiError('', {
      code: typeof errorCode === 'string' && errorCode ? errorCode : undefined,
      payload: {
        code: typeof errorCode === 'string' ? errorCode : undefined,
        params:
          errorParams && typeof errorParams === 'object' && !Array.isArray(errorParams)
            ? (errorParams as Record<string, unknown>)
            : {},
      },
    }),
    t,
    fallback,
  )

const finishActiveBatch = (job: BackgroundJob) => {
  if (!activeBatch || activeBatch.jobId !== job.id) return
  const batch = activeBatch
  activeBatch = null
  activeBatchJobId.value = null
  if (!disposed && batch.token === sequence) {
    const fallbackError = job.error_code
      ? formatJobError(job.error_code, job.error_params, t('referenceLibrary.errors.prompt'))
      : job.status === 'suspended'
        ? t('referenceLibrary.batch.preparationSuspended')
        : t('referenceLibrary.errors.prompt')
    for (const [index, row] of batch.rows.entries()) {
      if (!batch.finished.has(index)) {
        const targetRoles = batch.rolesList[index] ?? row.request.roles
        for (const role of targetRoles) {
          row.states[role] = { status: 'failed', error: fallbackError }
        }
        row.running = false
        syncRow(row)
      }
    }
    preparing.value = false
  }
  batch.resolve()
}

const handlePromptBatchEvent = (event: JobStreamEvent, currentJob: BackgroundJob | null) => {
  if (!activeBatch || disposed || activeBatch.token !== sequence) return
  if (currentJob && currentJob.id !== activeBatch.jobId) return
  if (event.type !== 'progress' || event.data.kind !== 'item') return
  const projectId = event.data.project_id
  const index = event.data.index
  if (
    projectId !== activeBatch.targetProjectId ||
    typeof index !== 'number' ||
    !Number.isInteger(index) ||
    activeBatch.finished.has(index)
  ) {
    return
  }
  const row = activeBatch.rows[index]
  if (!row) return
  const targetRoles = activeBatch.rolesList[index] ?? row.request.roles
  const itemStatus = event.data.status
  if (itemStatus === 'running') {
    row.running = true
    for (const role of targetRoles) row.states[role] = { status: 'preparing', error: '' }
  } else if (itemStatus === 'succeeded' || itemStatus === 'failed') {
    activeBatch.finished.add(index)
    if (itemStatus === 'succeeded' && event.data.preview && typeof event.data.preview === 'object') {
      applyPreview(row, event.data.preview as ReferencePromptPreview, targetRoles)
    } else {
      const errorMessage = formatJobError(
        event.data.error_code,
        event.data.error_params,
        t('referenceLibrary.errors.prompt'),
      )
      for (const role of targetRoles) {
        row.states[role] = { status: 'failed', error: errorMessage }
      }
    }
    row.running = false
    syncRow(row)
  }
}

const handlePromptBatchError = (error: ApiError, currentJob: BackgroundJob | null) => {
  if (!activeBatch || disposed || activeBatch.token !== sequence) return
  if (currentJob && currentJob.id !== activeBatch.jobId) return
  const batch = activeBatch
  activeBatch = null
  activeBatchJobId.value = null
  const errorMessage = apiErrorMessage(error, t, t('referenceLibrary.errors.stream'))
  for (const [index, row] of batch.rows.entries()) {
    if (!batch.finished.has(index)) {
      const targetRoles = batch.rolesList[index] ?? row.request.roles
      for (const role of targetRoles) {
        row.states[role] = { status: 'failed', error: errorMessage }
      }
      row.running = false
      syncRow(row)
    }
  }
  preparing.value = false
  batch.resolve()
}

// 绘制版本模式下批量准备请求会被重写到 render_project_id，Job 的 target_id 与事件 project_id 均以此为准。
const promptBatchTargetId = computed(() => {
  const scope = currentDrawing()
  return scope && scope.project_id === props.projectId ? scope.render_project_id : props.projectId
})

const promptBatchJob = useJob<ReferencePromptBatchRunState>(
  'comic_project',
  () => promptBatchTargetId.value,
  {
    kind: 'reference_prompt_batch',
    reducer: reduceReferencePromptBatchEvent,
    initialState: () => createReferencePromptBatchRunState(promptBatchTargetId.value),
    autoDiscover: true,
    discoverActiveOnly: true,
    onEvent: (event, currentJob) => handlePromptBatchEvent(event, currentJob),
    onDone: (job) => finishActiveBatch(job),
    onError: (error, currentJob) => handlePromptBatchError(error, currentJob),
  },
)

const activeBackgroundBatchJob = computed<BackgroundJob | null>(() => {
  const job = promptBatchJob.job.value
  if (!job || job.kind !== 'reference_prompt_batch' || !isActiveJobStatus(job.status)) return null
  return job
})

const hasExternalActiveBatch = computed(
  () =>
    activeBackgroundBatchJob.value !== null &&
    activeBatchJobId.value !== activeBackgroundBatchJob.value.id,
)

const suspendPreparation = async () => {
  if (disposed) return
  try {
    await promptBatchJob.suspend()
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('referenceLibrary.errors.stream')))
  }
}

const runPromptBatch = async (
  batchRows: PreparedRow[],
  force = false,
  rolesList?: ReferenceRole[][],
) => {
  if (!batchRows.length) return
  const resolvedRolesList = rolesList ?? batchRows.map((row) => [...row.request.roles])
  const token = ++sequence
  preparing.value = true
  try {
    const { job } = await submitReferencePromptBatch(
      props.projectId,
      batchRows.map((row, index) => {
        const selection = toPreviewRequest(row.request)
        const targetRoles = resolvedRolesList[index] ?? row.request.roles
        return {
          ...selection,
          roles: targetRoles,
          sizes: Object.fromEntries(
            targetRoles
              .filter((role) => selection.sizes?.[role])
              .map((role) => [role, selection.sizes![role]!]),
          ),
          refresh_prompts: force,
        }
      }),
      form.outputLanguage,
    )
    if (disposed || token !== sequence) return
    jobsStore.upsertJob(job)
    activityCenter.upsertActivity({
      id: `reference-prompt-batch-${job.target_id}`,
      kind: 'referencePromptBatch',
      label: t('referenceLibrary.batch.activityLabel', { total: batchRows.length }, batchRows.length),
      status: normalizeActivityStatus(job.status),
      progress: 0,
      route: `/visual-settings?project_id=${props.projectId}&tab=references`,
      projectId: props.projectId,
      jobId: job.id,
    })
    await new Promise<void>((resolve) => {
      activeBatch = {
        token,
        jobId: job.id,
        targetProjectId: job.target_id,
        rows: batchRows,
        rolesList: resolvedRolesList,
        finished: new Set<number>(),
        resolve,
      }
      activeBatchJobId.value = job.id
      promptBatchJob.attach(job)
    })
  } catch (error) {
    if (!disposed && token === sequence) {
      const message = apiErrorMessage(error, t, t('referenceLibrary.errors.prompt'))
      batchRows.forEach((row, index) => {
        const targetRoles = resolvedRolesList[index] ?? row.request.roles
        for (const role of targetRoles) {
          row.states[role] = { status: 'failed', error: message }
        }
        row.running = false
        syncRow(row)
      })
      preparing.value = false
    }
  }
}

const prepare = async () => {
  if (disposed || !selectionValid.value || selectionLocked.value || hasExternalActiveBatch.value) {
    return
  }
  const missing: PreparedRow[] = []
  rows.value = requests().map(({ owner, request }) => {
    const key = requestKey(owner, request)
    let row = rowCache.get(key)
    if (!row) {
      row = reactive<PreparedRow>({
        key,
        owner,
        request: { ...request, candidate_count: form.candidateCount, prompts: {} },
        error: '',
        baseline: '',
        ready: false,
        running: false,
        activeTab: `${owner.key}:${request.roles[0]}`,
        states: Object.fromEntries(
          request.roles.map((role) => [role, { status: 'pending' as PromptStatus, error: '' }]),
        ),
      })
      rowCache.set(key, row)
      missing.push(row)
    } else {
      row.request.candidate_count = form.candidateCount
      row.request.sizes = request.sizes
    }
    return row
  })
  stage.value = 1
  if (!missing.length) return
  await runPromptBatch(missing, false)
}

const hasModifiedPrompts = (row: PreparedRow, roles = row.request.roles) => {
  const baseline = row.baseline ? JSON.parse(row.baseline) : {}
  return roles.some(
    (role) =>
      baseline[role] && JSON.stringify(baseline[role]) !== JSON.stringify(row.request.prompts[role]),
  )
}

const confirmRowReplacement = async (row: PreparedRow, roles = row.request.roles) => {
  if (hasModifiedPrompts(row, roles)) {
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

const regenerateAllPrompts = async () => {
  if (
    disposed ||
    !rows.value.length ||
    preparing.value ||
    submitting.value ||
    hasExternalActiveBatch.value ||
    rows.value.some((row) => row.running)
  ) {
    return
  }
  if (rows.value.some((row) => hasModifiedPrompts(row))) {
    try {
      await ElMessageBox.confirm(
        t('referenceLibrary.replacePrompts'),
        t('referenceLibrary.batch.regenerateAll'),
        { type: 'warning' },
      )
    } catch {
      return
    }
  }
  if (disposed || preparing.value || submitting.value || hasExternalActiveBatch.value) return
  const batchRows = [...rows.value]
  for (const row of batchRows) {
    row.ready = false
    row.running = false
    row.error = ''
    for (const role of row.request.roles) {
      row.states[role] = { status: 'pending', error: '' }
    }
  }
  await runPromptBatch(batchRows, true)
}

const retryFailedPrompts = async () => {
  if (
    disposed ||
    preparing.value ||
    submitting.value ||
    hasExternalActiveBatch.value ||
    rows.value.some((row) => row.running)
  ) {
    return
  }
  const failedTargets = rows.value
    .map((row) => ({
      row,
      roles: row.request.roles.filter((role) => row.states[role]?.status === 'failed'),
    }))
    .filter((entry) => entry.roles.length > 0)
  if (!failedTargets.length) return
  for (const { row, roles } of failedTargets) {
    row.ready = false
    row.running = false
    row.error = ''
    for (const role of roles) {
      row.states[role] = { status: 'pending', error: '' }
    }
  }
  await runPromptBatch(
    failedTargets.map((entry) => entry.row),
    true,
    failedTargets.map((entry) => entry.roles),
  )
}

const retryRow = async (row: PreparedRow, force = false, confirmed = false) => {
  if (
    disposed ||
    row.running ||
    submitting.value ||
    (preparing.value && row.request.roles.every((role) => row.states[role]?.status === 'pending'))
  ) {
    return
  }
  const token = sequence
  if (!confirmed && !(await confirmRowReplacement(row))) return
  if (token !== sequence || row.running || submitting.value) return
  await prepareRow(row, token, force)
}

const retryPrompt = async (row: PreparedRow, role: ReferenceRole) => {
  if (
    disposed ||
    row.running ||
    submitting.value ||
    !['ready', 'failed'].includes(row.states[role]?.status || 'pending')
  ) {
    return
  }
  const token = sequence
  if (!(await confirmRowReplacement(row, [role]))) return
  if (token !== sequence || row.running || submitting.value) return
  await prepareRow(row, token, true, [role])
}

const ready = computed(
  () =>
    selectionMatches.value &&
    draftChanged.value &&
    reviewing.value &&
    rows.value.length > 0 &&
    !preparing.value &&
    rows.value.every(
      (row) =>
        row.ready &&
        !row.running &&
        !row.error &&
        row.request.roles.every((role) => Boolean((row.request.prompts[role] || '').trim())),
    ),
)

const canVisit = (index: number) =>
  !submitting.value &&
  (index === 0 ||
    (index === 1 && (rows.value.length > 0 || selectionValid.value)) ||
    (index === 2 && createdTasks.value.length > 0))

const goToStage = async (index: number) => {
  if (disposed || !canVisit(index)) return
  if (index === 1 && stage.value === 0 && !selectionLocked.value && selectionValid.value) {
    await prepare()
  } else {
    stage.value = index
  }
}

const back = () => goToStage(0)

const submit = async () => {
  if (disposed || !ready.value || submitting.value) return
  submitting.value = true
  try {
    // 冻结本次输入，后来返回修改不会写入正在生成或已完成的任务。
    const snapshot = currentInput.value
    const parsed = JSON.parse(snapshot) as {
      items: ReferenceTaskRequest[]
      negative_prompt: string
      negative_prompt_preset_id: number | null
    }
    const submissions = await createReferenceBatch(
      props.projectId,
      parsed.items,
      form.outputLanguage,
      selectedToolSupportsNegative.value
        ? {
            negative_prompt: parsed.negative_prompt,
            negative_prompt_preset_id: parsed.negative_prompt_preset_id,
          }
        : undefined,
    )
    const jobs = submissions.map((entry) => entry.job)
    const tasks = submissions.map((entry) => entry.task)
    jobsStore.upsertJobs(jobs)
    submittedInput.value = snapshot
    createdTasks.value.push(...tasks)
    stage.value = 2
    emit('submitted', tasks, jobs)
    ElMessage.success(t('referenceLibrary.batch.submitted', { count: tasks.length }, tasks.length))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('referenceLibrary.errors.generate')))
  } finally {
    submitting.value = false
  }
}

const cleanupSubscription = () => {
  disposed = true
  sequence += 1
  const pending = activeBatch
  activeBatch = null
  activeBatchJobId.value = null
  promptBatchJob.stop()
  pending?.resolve()
}

const hasUnsavedPromptEdits = computed(() => {
  if (stage.value === 2 && !draftChanged.value) return false
  if (rows.value.some((row) => hasModifiedPrompts(row))) return true
  if (negativePromptEdited.value && draftChanged.value) return true
  return false
})

const batchUnsavedGuard = useUnsavedGuard({
  isDirty: hasUnsavedPromptEdits,
})

const confirmCloseIfEdited = async (): Promise<boolean> => {
  if (submitting.value) return false
  if (!hasUnsavedPromptEdits.value) return true
  return batchUnsavedGuard.confirmDiscard()
}

const handleBeforeClose = async (done: () => void) => {
  if (await confirmCloseIfEdited()) {
    done()
  }
}

const requestClose = async () => {
  if (await confirmCloseIfEdited()) {
    close()
  }
}

const close = () => {
  if (!submitting.value && !disposed) {
    cleanupSubscription()
    emit('close')
  }
}

onBeforeUnmount(() => cleanupSubscription())
</script>

<template>
  <el-dialog
    class="reference-batch-dialog"
    append-to-body
    :model-value="true"
    :title="t('referenceLibrary.batch.title')"
    width="min(980px, calc(100vw - 28px))"
    top="24px"
    :close-on-click-modal="!submitting"
    :close-on-press-escape="!submitting"
    :show-close="!submitting"
    :before-close="handleBeforeClose"
    @close="close"
  >
    <template #header>
      <div class="batch-dialog-heading">
        <span>{{ t('referenceLibrary.batch.title') }}</span>
      </div>
      <ol class="batch-stages" :aria-label="t('referenceLibrary.batch.stagesLabel')">
        <li
          v-for="(name, index) in ['select', 'prompts', 'images']"
          :key="name"
          :class="{
            'is-current': index === stage,
            'is-complete':
              (index === 0 && rows.length > 0) ||
              (index === 1 && createdTasks.length > 0) ||
              (index === 2 && generationComplete),
          }"
        >
          <button
            type="button"
            :disabled="!canVisit(index)"
            :aria-current="index === stage ? 'step' : undefined"
            @click="goToStage(index)"
          >
            <span class="batch-stage-number tabular">{{ String(index + 1).padStart(2, '0') }}</span>
            <span>{{ t(`referenceLibrary.batch.stages.${name}`) }}</span>
          </button>
        </li>
      </ol>
    </template>

    <!-- 阶段 0：选择参考对象、用途与尺寸 -->
    <el-form v-if="stage === 0" label-position="top" :disabled="selectionLocked">
      <JobInlineBanner
        v-if="hasExternalActiveBatch && activeBackgroundBatchJob"
        class="batch-summary"
        :status="activeBackgroundBatchJob.status"
        lane="llm"
        :title="t('referenceLibrary.batch.backgroundRunning')"
        :show-progress="false"
        :can-pause="true"
        :pause-label="t('referenceLibrary.batch.pausePreparation')"
        @pause="suspendPreparation"
      />
      <div class="batch-grid">
        <el-form-item :label="t('visualSettings.references.tool')" required>
          <el-select v-model="form.toolId">
            <el-option v-for="tool in tools" :key="tool.id" :value="tool.id" :label="tool.name" />
          </el-select>
        </el-form-item>
        <el-form-item :label="t('referenceLibrary.candidateCount')">
          <el-input-number
            v-model="form.candidateCount"
            class="tabular batch-candidate-count"
            :min="1"
            :max="4"
            controls-position="right"
          />
        </el-form-item>
        <el-form-item for="" :label="t('aiOutputLanguage.label')">
          <template #label>
            <span class="field-with-info">
              {{ t('aiOutputLanguage.label') }}
              <InfoTip :content="t('aiOutputLanguage.runHelp')" :label="t('aiOutputLanguage.label')" />
            </span>
          </template>
          <OutputLanguageSelect
            v-model="form.outputLanguage"
            variant="form"
            :aria-label="t('aiOutputLanguage.label')"
            :disabled="selectionLocked"
            test-id="reference-batch-output-language"
          />
        </el-form-item>
      </div>
      <section v-for="kind in categories" :key="kind" class="batch-category">
        <div class="batch-category-heading">
          <strong>{{ t(`referenceLibrary.categories.${kind}`) }}</strong>
          <el-button
            link
            type="primary"
            :disabled="selectionLocked"
            @click="form.keys[kind] = ownersByCategory[kind].map((owner) => owner.key)"
          >
            {{ t('referenceLibrary.batch.selectAll') }}
          </el-button>
        </div>
        <el-select
          v-model="form.keys[kind]"
          :aria-label="t(`referenceLibrary.categories.${kind}`)"
          multiple
          filterable
          collapse-tags
          collapse-tags-tooltip
          :max-collapse-tags="3"
          :placeholder="t('referenceLibrary.batch.selectSubjects')"
        >
          <el-option
            v-for="owner in ownersByCategory[kind]"
            :key="owner.key"
            :value="owner.key"
            :label="owner.name"
          >
            <div class="batch-owner-option">
              <span>{{ owner.name }}</span>
              <span v-if="ownerApprovedCount(owner) > 0" class="batch-owner-option__badge tabular">
                {{ t('referenceLibrary.confirmedCount', { count: ownerApprovedCount(owner) }) }}
              </span>
            </div>
          </el-option>
        </el-select>
        <el-checkbox-group
          v-if="form.keys[kind].length"
          v-model="form.roles[kind]"
          class="batch-role-options"
        >
          <el-checkbox
            v-for="entry in catalogRolesByCategory[kind]"
            :key="entry.role"
            :value="entry.role"
          >
            {{ roleLabel(entry.role) }}
          </el-checkbox>
        </el-checkbox-group>
      </section>
      <el-form-item for="" :label="t('referenceLibrary.inputImages')">
        <template #label>
          <span class="field-with-info">
            {{ t('referenceLibrary.inputImages') }}
            <InfoTip :content="t('referenceLibrary.batch.sourcesHelp')" :label="t('referenceLibrary.inputImages')" />
          </span>
        </template>
        <el-segmented
          v-model="form.sourceMode"
          :aria-label="t('referenceLibrary.inputImages')"
          :options="['auto', 'none'].map((value) => ({ value, label: t(`referenceLibrary.sourceModes.${value}`) }))"
        />
      </el-form-item>
      <el-collapse v-if="selectedRoles.length && customSizes" class="batch-sizes-collapse">
        <el-collapse-item name="sizes" :title="t('referenceLibrary.batch.sizes')">
          <p class="batch-help">{{ t('referenceLibrary.sizeHelp') }}</p>
          <div class="batch-size-tiers">
            <span class="batch-size-tiers__label">{{ t('referenceLibrary.sizeTierLabel') }}</span>
            <el-button
              v-for="tier in referenceSizeTiers"
              :key="tier"
              size="small"
              plain
              @click="applyBatchSizeTier(tier)"
            >
              {{ t(`referenceLibrary.sizeTiers.${tier}`) }}
            </el-button>
          </div>
          <div v-for="role in selectedRoles" :key="role" class="batch-size-row">
            <strong>{{ roleLabel(role) }}</strong>
            <el-input-number
              v-model="form.sizes[role].width"
              class="tabular"
              :min="MIN_RENDER_DIMENSION"
              :max="MAX_RENDER_DIMENSION"
              :step="RENDER_DIMENSION_STEP"
              step-strictly
              :aria-label="`${roleLabel(role)} · ${t('referenceLibrary.width')}`"
            />
            <span>×</span>
            <el-input-number
              v-model="form.sizes[role].height"
              class="tabular"
              :min="MIN_RENDER_DIMENSION"
              :max="MAX_RENDER_DIMENSION"
              :step="RENDER_DIMENSION_STEP"
              step-strictly
              :aria-label="`${roleLabel(role)} · ${t('referenceLibrary.height')}`"
            />
          </div>
        </el-collapse-item>
      </el-collapse>
      <p v-if="selectedTool && !customSizes" class="batch-help">{{ t('referenceLibrary.batch.fixedSizes') }}</p>
      <div v-for="owner in ownersWithExtraOptions" :key="owner.key" class="batch-owner-options">
        <strong>{{ owner.name }}</strong>
        <el-form-item
          v-if="owner.category === 'character' && form.roles.character.some((role) => role !== 'identity_face')"
          for=""
          :label="t('referenceLibrary.applicability')"
        >
          <template #label>
            <span class="field-with-info">
              {{ t('referenceLibrary.applicability') }}
              <InfoTip
                :content="`${t('referenceLibrary.outfitHelp')} ${t('referenceLibrary.batch.outfitsHelp')}`"
                :label="t('referenceLibrary.applicability')"
              />
            </span>
          </template>
          <el-select
            v-model="selections[owner.key]!.outfitIds"
            multiple
            filterable
            collapse-tags
            collapse-tags-tooltip
            :max-collapse-tags="2"
            :aria-label="`${owner.name} · ${t('referenceLibrary.applicability')}`"
            :placeholder="t('referenceLibrary.batch.selectOutfits')"
          >
            <el-option :value="0" :label="t('referenceLibrary.anyOutfit')" />
            <el-option
              v-for="outfit in outfitOptions(owner)"
              :key="outfit.id"
              :value="outfit.id"
              :label="outfitLabel(outfit)"
            />
          </el-select>
          <el-button
            link
            type="primary"
            :disabled="selectionLocked || !outfitOptions(owner).length"
            @click="selectAllOutfits(owner)"
          >
            {{ t('referenceLibrary.batch.allOutfits') }}
          </el-button>
        </el-form-item>
        <el-form-item v-if="needsCanvas" :label="t('referenceInputs.canvas')" required>
          <el-select
            v-model="selections[owner.key]!.canvasId"
            clearable
            :value-on-clear="null"
            :placeholder="t('referenceLibrary.selectCanvas')"
          >
            <el-option
              v-for="asset in canvasOptions"
              :key="asset.id"
              :value="asset.id"
              :label="canvasAssetLabel(asset)"
            />
          </el-select>
        </el-form-item>
      </div>
      <div v-if="approvedOverlapCount > 0" class="batch-skip-approved">
        <el-checkbox v-model="form.skipApproved">
          {{ t('referenceLibrary.batch.skipApprovedLabel', { count: approvedOverlapCount }) }}
        </el-checkbox>
        <p v-if="form.skipApproved && plannedTasks.length === 0" class="batch-help batch-skip-approved__hint">
          {{ t('referenceLibrary.batch.allSkippedHint') }}
        </p>
      </div>
      <el-alert
        v-if="plannedTasks.length > 100"
        type="warning"
        :closable="false"
        :title="t('referenceLibrary.batch.limit')"
      />
    </el-form>

    <!-- 阶段 1：检查与修改批量提示词 -->
    <section v-else-if="stage === 1" class="batch-prompts-stage">
      <el-alert
        v-if="createdTasks.length"
        class="batch-summary"
        type="info"
        :closable="false"
        :title="t('referenceLibrary.batch.savedTasksHelp')"
      />
      <div class="batch-prompt-progress" role="status" aria-live="polite">
        <div class="batch-progress-heading">
          <div class="batch-progress-title">
            <JobStatusBadge :status="promptBarStatus" size="sm" />
            <strong class="tabular">{{ t('referenceLibrary.batch.promptProgress', progress) }}</strong>
          </div>
          <div class="batch-progress-actions">
            <span class="tabular">{{ t('referenceLibrary.batch.promptCounts', progress) }}</span>
            <el-button
              v-if="progress.failed > 0"
              size="small"
              type="warning"
              plain
              :disabled="
                preparing ||
                submitting ||
                hasExternalActiveBatch ||
                rows.some((row) => row.running)
              "
              @click="retryFailedPrompts"
            >
              {{ t('referenceLibrary.batch.retryFailed', { count: progress.failed }) }}
            </el-button>
            <el-button
              v-if="rows.length"
              size="small"
              :disabled="
                preparing ||
                submitting ||
                hasExternalActiveBatch ||
                rows.some((row) => row.running)
              "
              @click="regenerateAllPrompts"
            >
              {{ t('referenceLibrary.batch.regenerateAll') }}
            </el-button>
            <el-button
              v-if="preparing && activeBackgroundBatchJob"
              size="small"
              @click="suspendPreparation"
            >
              {{ t('referenceLibrary.batch.pausePreparation') }}
            </el-button>
          </div>
        </div>
        <JobProgressBar
          :percentage="progress.percentage"
          :status="promptBarStatus"
          :label="t('referenceLibrary.batch.promptProgress', progress)"
          show-text
        />
        <p v-if="currentPrompts" class="batch-help">
          {{ t('referenceLibrary.batch.currentPrompt', { name: currentPrompts }) }}
        </p>
        <el-alert
          v-if="progress.failed > 0 && !preparing"
          class="batch-prompt-progress__alert"
          type="warning"
          :closable="false"
          :title="t('referenceLibrary.batch.failedSummary', { count: progress.failed }, progress.failed)"
        />
      </div>
      <div class="batch-negative-panel">
        <div class="batch-negative-panel__header">
          <strong>{{ t('negativePresets.runNegativeLabel') }}</strong>
          <RouterLink
            v-if="selectedToolSupportsNegative"
            :to="settingsNegativePresetsLocation"
            target="_blank"
            rel="noopener noreferrer"
            class="batch-negative-panel__link"
          >
            {{ t('negativePresets.manageLink') }}
          </RouterLink>
        </div>
        <p v-if="!selectedToolSupportsNegative" class="batch-help">
          {{ t('imageGeneration.negativePrompt.unsupportedHint') }}
        </p>
        <template v-else>
          <el-select
            v-if="negativePresetsList.length > 0"
            v-model="form.negativePresetId"
            size="small"
            clearable
            :value-on-clear="null"
            :disabled="submitting"
            :aria-label="t('negativePresets.selectPresetPlaceholder')"
            :placeholder="t('negativePresets.selectPresetPlaceholder')"
            @change="handleBatchNegativePresetChange"
          >
            <el-option
              v-for="preset in negativePresetsList"
              :key="preset.id"
              :value="preset.id"
              :label="preset.is_default ? `${preset.name} (${t('negativePresets.defaultBadge')})` : preset.name"
            />
          </el-select>
          <el-input
            v-model="form.negativePrompt"
            type="textarea"
            :rows="2"
            :disabled="submitting"
            :aria-label="t('negativePresets.runNegativeLabel')"
            :placeholder="t('negativePresets.runNegativePlaceholder')"
            @input="negativePromptEdited = true"
          />
          <p class="batch-help">{{ t('negativePresets.runNegativeHint') }}</p>
        </template>
      </div>
      <el-collapse>
        <el-collapse-item
          v-for="row in rows"
          :key="row.key"
          :name="row.key"
          class="batch-prompt-item"
        >
          <template #title>
            <div class="batch-row-title">
              <strong>{{ rowLabel(row) }}</strong>
              <span v-for="role in row.request.roles" :key="role" class="batch-role-status">
                <span>{{ roleLabel(role) }}</span>
                <JobStatusBadge
                  :status="promptStatusToJobStatus(row.states[role]!.status)"
                  :label="t(`referenceLibrary.batch.promptStatuses.${row.states[role]!.status}`)"
                  size="sm"
                />
              </span>
            </div>
          </template>
          <div class="batch-row-actions">
            <el-button
              v-if="row.request.roles.length > 1"
              :disabled="row.running || submitting"
              @click="retryRow(row, true)"
            >
              {{ t(row.error ? 'referenceLibrary.batch.retrySubject' : 'referenceLibrary.batch.regenerateSubject') }}
            </el-button>
          </div>
          <el-tabs v-model="row.activeTab">
            <el-tab-pane
              v-for="role in row.request.roles"
              :key="role"
              :name="`${row.owner.key}:${role}`"
              :label="roleLabel(role)"
            >
              <div class="batch-prompt-toolbar">
                <JobStatusBadge
                  :status="promptStatusToJobStatus(row.states[role]!.status)"
                  :label="t(`referenceLibrary.batch.promptStatuses.${row.states[role]!.status}`)"
                  size="sm"
                />
                <el-button
                  :loading="row.states[role]!.status === 'preparing'"
                  :disabled="
                    row.running ||
                    submitting ||
                    row.states[role]!.status === 'pending'
                  "
                  :aria-label="
                    t('referenceLibrary.batch.regenerateNamed', {
                      name: rowLabel(row),
                      role: roleLabel(role),
                    })
                  "
                  @click="retryPrompt(row, role)"
                >
                  {{ t('referenceLibrary.batch.regeneratePrompt') }}
                </el-button>
              </div>
              <el-alert
                v-if="row.states[role]!.error"
                type="error"
                :closable="false"
                :title="row.states[role]!.error"
              />
              <el-form v-if="row.request.prompts[role] !== undefined" label-position="top">
                <el-form-item :label="t('imageSpecs.positivePrompt')">
                  <el-input
                    :model-value="row.request.prompts[role] || ''"
                    type="textarea"
                    :rows="4"
                    :disabled="submitting || row.states[role]!.status === 'preparing'"
                    @update:model-value="row.request.prompts[role] = $event"
                  />
                </el-form-item>
              </el-form>
            </el-tab-pane>
          </el-tabs>
        </el-collapse-item>
      </el-collapse>
    </section>

    <!-- 阶段 2：后台图片生成进度 -->
    <section v-else class="batch-images-stage">
      <div class="batch-prompt-progress" role="status" aria-live="polite">
        <div class="batch-progress-heading">
          <div class="batch-progress-title">
            <JobStatusBadge :status="generationBarStatus" size="sm" />
            <strong class="tabular">{{ t('referenceLibrary.batch.imageProgress', generationProgress) }}</strong>
          </div>
          <span class="tabular">{{ t('referenceLibrary.batch.imageFailures', generationProgress) }}</span>
        </div>
        <JobProgressBar
          :percentage="generationProgress.percentage"
          :status="generationBarStatus"
          :label="t('referenceLibrary.batch.imageProgress', generationProgress)"
          show-text
        />
      </div>
      <p class="batch-help">{{ t('referenceLibrary.batch.generationHelp') }}</p>
      <article v-for="task in generationTasks" :key="task.id" class="batch-generation-task">
        <div class="batch-progress-heading">
          <strong class="batch-generation-task__title">
            {{
              task.entity_type === 'character'
                ? selectionLabel(task.subject_name || '', task.outfit_variant_id)
                : task.subject_name
            }}
          </strong>
          <JobStatusBadge :status="task.status" size="sm" />
        </div>
        <p class="batch-help">
          {{ task.selected_roles.map((role) => roleLabel(role as ReferenceRole)).join(listSeparator) }}
        </p>
        <JobProgressBar
          :percentage="taskProgress(task).percentage"
          :status="task.status"
          :label="t('referenceLibrary.batch.imageProgress', taskProgress(task))"
          show-text
        />
        <div class="batch-generation-task__meta tabular">
          <span class="batch-help">{{ t('referenceLibrary.batch.imageProgress', taskProgress(task)) }}</span>
          <span v-if="taskProgress(task).failed > 0" class="batch-help batch-generation-task__failed">
            {{ t('referenceLibrary.batch.imageFailures', taskProgress(task)) }}
          </span>
        </div>
      </article>
      <el-alert
        v-if="generationAttention"
        type="warning"
        :closable="false"
        :title="t('referenceLibrary.batch.generationAttention')"
      />
    </section>

    <template #footer>
      <div v-if="stage === 2" class="batch-footer">
        <el-button @click="back">{{ t('referenceLibrary.batch.back') }}</el-button>
        <el-button @click="goToStage(1)">{{ t('referenceLibrary.batch.backPrompts') }}</el-button>
        <el-button type="primary" @click="close">{{ t('referenceLibrary.batch.closeGeneration') }}</el-button>
      </div>
      <template v-else>
        <span class="batch-footer-summary tabular">
          {{
            t('referenceLibrary.batch.summary', {
              subjects: t(
                'referenceLibrary.batch.subjectCount',
                { count: selectedOwners.length },
                selectedOwners.length,
              ),
              tasks: t(
                'referenceLibrary.batch.taskCount',
                { count: plannedTasks.length },
                plannedTasks.length,
              ),
              count: t(
                'referenceLibrary.batch.requestCount',
                { count: requestCount },
                requestCount,
              ),
            })
          }}
        </span>
        <div class="batch-footer">
          <el-button :disabled="submitting" @click="requestClose">{{ t('projects.cancel') }}</el-button>
          <el-button v-if="reviewing" :disabled="submitting" @click="back">
            {{ t('referenceLibrary.batch.back') }}
          </el-button>
          <el-button
            v-if="createdTasks.length"
            :disabled="submitting"
            :type="reviewing && !draftChanged ? 'primary' : 'default'"
            @click="goToStage(2)"
          >
            {{ t('referenceLibrary.batch.viewGeneration') }}
          </el-button>
          <el-button
            v-if="stage === 0"
            type="primary"
            :disabled="!selectionValid || selectionLocked || hasExternalActiveBatch"
            :loading="preparing"
            @click="prepare"
          >
            {{ t('referenceLibrary.batch.prepare') }}
          </el-button>
          <el-button
            v-else-if="!createdTasks.length || draftChanged"
            type="primary"
            :class="{ 'ai-gradient-button': ready && !submitting }"
            :disabled="!ready"
            :loading="submitting"
            @click="submit"
          >
            {{ t(createdTasks.length ? 'referenceLibrary.batch.submitNew' : 'referenceLibrary.batch.submit') }}
          </el-button>
        </div>
      </template>
    </template>
  </el-dialog>
</template>

<style scoped>
:global(.reference-batch-dialog) {
  display: flex;
  flex-direction: column;
  max-height: calc(100dvh - 48px);
  margin-bottom: 24px;
}

:global(.reference-batch-dialog .el-dialog__body) {
  overflow-y: auto;
  min-height: 0;
  scroll-padding-top: 148px;
}

:global(.reference-batch-dialog .el-dialog__header),
:global(.reference-batch-dialog .el-dialog__footer) {
  flex-shrink: 0;
}

.batch-help {
  margin: 0 0 12px;
  font-size: 13px;
  color: var(--c-ink-muted);
  line-height: 1.55;
}

.batch-dialog-heading {
  font-size: 16px;
  font-weight: 600;
  line-height: 24px;
  padding-right: 30px;
}

.batch-stages {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 20px;
  list-style: none;
  padding: 0;
  margin: 14px 0 0;
}

.batch-stages li {
  border-bottom: 2px solid var(--c-border);
  color: var(--c-ink-muted);
  font-size: 13px;
  line-height: 20px;
}

.batch-stages button {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 0 0 8px;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.batch-stages button:disabled {
  cursor: default;
}

.batch-stages button:not(:disabled):hover {
  color: var(--c-accent-text);
}

.batch-stage-number {
  font-size: 11px;
  opacity: 0.78;
}

.batch-stages .is-complete {
  color: var(--c-ink-secondary);
}

.batch-stages .is-current {
  border-bottom-color: var(--c-accent);
  color: var(--c-accent-text);
  font-weight: 600;
}

.batch-category,
.batch-owner-options,
.batch-generation-task,
.batch-prompt-item {
  content-visibility: auto;
  contain-intrinsic-size: auto 132px;
}

.batch-generation-task {
  padding: 14px;
  margin-bottom: 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.batch-generation-task .batch-progress-heading {
  flex-wrap: nowrap;
  align-items: flex-start;
}

.batch-generation-task__title {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
}

.batch-generation-task__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 6px;
}

.batch-generation-task__meta .batch-help {
  margin: 0;
}

.batch-generation-task__failed {
  color: var(--c-job-failed-fg);
}

.batch-prompt-progress {
  position: sticky;
  top: 0;
  z-index: 3;
  padding: 12px 14px;
  margin-bottom: 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
  box-shadow: var(--shadow-sheet);
}

.batch-negative-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  margin-bottom: 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.batch-negative-panel__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
  color: var(--c-ink-primary);
}

.batch-negative-panel__link {
  font-size: 12px;
  font-weight: 500;
  color: var(--c-accent-text);
}

.batch-negative-panel__link:hover {
  text-decoration: underline;
}

.batch-negative-panel .batch-help {
  margin-bottom: 0;
}

.batch-progress-heading,
.batch-prompt-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
}

.batch-progress-title {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.batch-progress-actions {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.batch-progress-heading span {
  font-size: 12px;
  color: var(--c-ink-muted);
}

.batch-prompt-progress .batch-help {
  margin: 6px 0 0;
}

.batch-prompt-progress__alert {
  margin-top: 8px;
}

.batch-row-title {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 14px;
  align-items: center;
  min-width: 0;
  padding: 10px 0;
  line-height: 1.5;
}

.batch-row-title strong {
  overflow-wrap: anywhere;
}

.batch-row-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}

.batch-row-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.batch-role-status {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: normal;
}

:deep(.el-collapse-item__header) {
  height: auto;
  min-height: 48px;
}

.batch-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.5fr) 120px minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

.batch-candidate-count {
  width: 100%;
}

.batch-size-tiers {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: 10px;
}

.batch-size-tiers__label {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.batch-size-tiers :deep(.el-button + .el-button) {
  margin-left: 0;
}

.batch-category {
  margin-bottom: 14px;
  padding: 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.batch-category-heading,
.batch-size-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}

.batch-category-heading {
  justify-content: space-between;
}

.batch-role-options {
  margin-top: 10px;
}

.batch-sizes-collapse {
  margin-bottom: 14px;
}

.batch-size-row strong {
  min-width: 110px;
  font-size: 13px;
}

.batch-owner-options {
  margin-top: 14px;
  padding: 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.batch-owner-options > strong {
  display: block;
  margin-bottom: 10px;
  overflow-wrap: anywhere;
}

.batch-owner-options .el-form-item:last-child {
  margin-bottom: 0;
}

.batch-owner-option {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.batch-owner-option__badge {
  font-size: 12px;
  color: var(--c-ink-muted);
}

.batch-skip-approved {
  margin-top: 12px;
  padding: 10px 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.batch-skip-approved__hint {
  margin: 6px 0 0;
}

.batch-summary {
  margin-bottom: 14px;
  text-align: left;
}

.batch-footer-summary {
  margin-right: auto;
  color: var(--c-ink-muted);
  font-size: 13px;
  line-height: 1.5;
  text-align: left;
}

.batch-footer {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
}

.batch-footer .el-button + .el-button {
  margin-left: 0;
}

@media (max-width: 767.98px) {
  .batch-grid {
    grid-template-columns: minmax(0, 1fr);
    gap: 0;
  }

  .batch-stages {
    gap: 10px;
  }

  .batch-stages button {
    flex-direction: column;
    align-items: flex-start;
    gap: 2px;
  }
}
</style>
