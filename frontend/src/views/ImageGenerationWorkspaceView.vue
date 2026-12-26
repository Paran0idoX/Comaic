<script setup lang="ts">
import {
  ArrowDown,
  Close,
  InfoFilled,
  MoreFilled,
  Picture,
  Reading,
  Refresh,
  Search,
  Select,
  Setting,
  Switch,
  VideoPause,
  View,
  Warning,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { RouterLink, useRoute, useRouter, type RouteLocationRaw } from 'vue-router'

import {
  adoptConsistencyTrack,
  createConsistencyEvaluation,
  getConsistencyEvaluation,
  getConsistencyReadiness,
  listConsistencyEvaluations,
  type ConsistencyEvaluationTask,
  type ConsistencyMetricKey,
  type ConsistencyReadiness,
  type ConsistencyTrack,
} from '@/api/consistencyEvaluation'
import { apiErrorMessage, extractActiveJobConflict, extractApiErrorParams } from '@/api/errors'
import { isAbortError, isOutsideDrawingScope } from '@/api/http'
import {
  continueImagesForBatch,
  generateImagesForPage,
  generateImagesForScript,
  getGenerationBatch,
  getGenerationRun,
  listGenerationBatches,
  listImageGenerationPages,
  listImageGenerationTools,
  selectGeneratedImage,
  restoreImageSelection,
  type GeneratedImage,
  type GenerationRun,
  type GenerationTask,
  type ImageGenerationPage,
  type ImageGenerationTool,
} from '@/api/imageGeneration'
import {
  listImageSpecPresets,
  renderNegativePresetForPromptType,
  type ImagePromptType,
  type ImageSpecPreset,
} from '@/api/imageSpecs'
import { isTerminalJobStatus, type BackgroundJob, type JobStatus } from '@/api/jobs'
import {
  listProjectReferenceCharacters,
  listReferenceCategories,
  type ReferenceCategoryDefinition,
  type ReferenceCharacter,
} from '@/api/references'
import { listProjectScripts, type ComicScript } from '@/api/scripts'
import { toolSupportsNegativePrompt } from '@/utils/comfyWorkflowParser'
import {
  applyAspectRatioChange,
  applyResolutionTierChange,
  ASPECT_RATIO_OPTIONS,
  detectAspectRatio,
  detectResolutionTier,
  extractComfyWorkflowDefaultSize,
  formatMegapixels,
  isValidRenderSize,
  MAX_RENDER_DIMENSION,
  MIN_RENDER_DIMENSION,
  normalizeRenderDimension,
  RENDER_DIMENSION_STEP,
  RESOLUTION_PRESET_GROUPS,
  type ResolutionTierKey,
} from '@/utils/resolutionPresets'
import {
  listOutfits,
  listProjectProps,
  listProjectScenes,
  promoteGeneratedImage,
  type OutfitVariant,
  type ProjectProp,
  type ProjectScene,
  type VisualAssetRole,
  type VisualEntityType,
} from '@/api/visualSettings'
import ImageGenerationAdvancedDrawer, {
  type GenerationTimelineEvent,
} from '@/components/imageGeneration/ImageGenerationAdvancedDrawer.vue'
import {
  buildComicStripPages,
  buildImageGenerationStageItems,
  buildQuickPickerContextForPage,
  countTrackAdoptedPages,
  type ImageGenerationAdvancedTab,
} from '@/components/imageGeneration/imageGenerationUi'
import JobInlineBanner from '@/components/jobs/JobInlineBanner.vue'
import JobStatusBadge from '@/components/jobs/JobStatusBadge.vue'
import ProjectManagerDialog from '@/components/layout/ProjectManagerDialog.vue'
import { buildSettingsTabLocation } from '@/components/layout/shellNavigation'
import ComicQuickPicker from '@/components/workspace/ComicQuickPicker.vue'
import ComicStripPreviewModal from '@/components/workspace/ComicStripPreviewModal.vue'
import DrawingVersionSelector from '@/components/workspace/DrawingVersionSelector.vue'
import EmptyGuidance from '@/components/workspace/EmptyGuidance.vue'
import InfoTip from '@/components/workspace/InfoTip.vue'
import PageFolioBadge from '@/components/workspace/PageFolioBadge.vue'
import ReferenceImagePlan from '@/components/workspace/ReferenceImagePlan.vue'
import type { StageStatusItem } from '@/components/workspace/stageStatus'
import StageStatusStrip from '@/components/workspace/StageStatusStrip.vue'
import WorkspaceContextBar from '@/components/workspace/WorkspaceContextBar.vue'
import { useJob } from '@/composables/useJob'
import {
  applyConsistencyRunToTask,
  createConsistencyEvaluationRunState,
  reduceConsistencyEvaluationEvent,
} from '@/runs/consistencyEvaluation'
import {
  applyImageGenerationRunToBatch,
  createImageGenerationRunState,
  GENERATION_RECOVERY_GUARD_CODES,
  reduceImageGenerationEvent,
} from '@/runs/imageGeneration'
import { useActivityCenterStore } from '@/stores/activityCenter'
import { useJobsStore } from '@/stores/jobs'
import { useProjectContextStore } from '@/stores/projectContext'
import { formatLocalDateTime, formatLocalNowTime } from '@/utils/datetime'
import { thumbnailUrl } from '@/utils/imageUrl'
import { normalizeActivityStatus } from '@/utils/workspaceActivity'

type TimelineLevel = 'primary' | 'success' | 'warning' | 'danger' | 'info'

type ReadinessItem = {
  key: string
  label: string
  detail: string
  status: 'ready' | 'pending' | 'blocked' | 'info'
  to?: RouteLocationRaw
  actionLabel?: string
}

const { locale, t, te } = useI18n()
const route = useRoute()
const router = useRouter()
const projectContext = useProjectContextStore()
const activityCenter = useActivityCenterStore()
const jobsStore = useJobsStore()
const { selectedProjectId, projects } = storeToRefs(projectContext)

const tasks = ref<ComicScript[]>([])
const workflows = ref<ImageGenerationTool[]>([])
const negativePresets = ref<ImageSpecPreset[]>([])
const selectedNegativePresetId = ref<number | null>(null)
const negativePromptText = ref('')
const negativePromptEdited = ref(false)
const negativePromptEditedFormat = ref<ImagePromptType | null>(null)
const negativePanelExpanded = ref(false)
const pageRangePopoverVisible = ref(false)
const resultsTabRef = ref<HTMLButtonElement | null>(null)
const consistencyTabRef = ref<HTMLButtonElement | null>(null)
const isNarrow = ref(typeof window !== 'undefined' ? window.innerWidth < 768 : false)
let narrowMediaQuery: MediaQueryList | null = null
const updateNarrowState = () => {
  if (narrowMediaQuery) {
    isNarrow.value = narrowMediaQuery.matches
  } else if (typeof window !== 'undefined') {
    isNarrow.value = window.innerWidth < 768
  }
}

type GenerationActionErrorState = {
  message: string
  code: string | null
  assetId: number | null
  toolPresetId: number | null
  activeJobId: number | null
}
const generationActionError = ref<GenerationActionErrorState | null>(null)
const pages = ref<ImageGenerationPage[]>([])
const batches = ref<GenerationTask[]>([])
const selectedTaskId = ref<number | null>(null)
const selectedPageIds = ref<number[]>([])
const pageRangeStart = ref<number | null>(null)
const pageRangeEnd = ref<number | null>(null)
const selectedBatchId = ref<number | null>(null)
const selectedWorkflowId = ref<number | null>(null)
const loading = ref(false)
const loadingTasks = ref(false)
const loadingPages = ref(false)
const selectingImageId = ref<number | null>(null)
const quickDialog = ref(false)
const quickPageId = ref<number | null>(null)
const quickPageIds = ref<number[]>([])
const quickReachedEnd = ref(false)
const stripPreviewVisible = ref(false)
const projectManagerVisible = ref(false)
let quickSession = 0
const submittingAction = ref<'generate' | 'continue' | null>(null)
const lastGenerationAction = ref<'generate' | 'continue'>('generate')
const suspending = ref(false)
const detailImage = ref<GeneratedImage | null>(null)
const detailVisible = ref(false)
const generationRun = ref<GenerationRun | null>(null)
const provenanceVisible = ref(false)
const provenanceLoading = ref(false)
const promoteImage = ref<GeneratedImage | null>(null)
const promoteVisible = ref(false)
const promotionProjectId = ref<number | null>(null)
const promotionCharacters = ref<ReferenceCharacter[]>([])
const promotionScenes = ref<ProjectScene[]>([])
const promotionProps = ref<ProjectProp[]>([])
const promotionCatalog = ref<ReferenceCategoryDefinition[]>([])
const promotionOutfits = ref<OutfitVariant[]>([])
const promoting = ref(false)
const consistencyReadiness = ref<ConsistencyReadiness | null>(null)
const consistencyTask = ref<ConsistencyEvaluationTask | null>(null)
const evaluateBook = ref(false)
const includePreviews = ref(false)
const bookSources = computed(() => {
  const byId = new Map(pages.value.map((page) => [page.page_id, page]))
  return (consistencyReadiness.value?.book_pages ?? []).map((row) => ({
    ...row,
    url: byId.get(row.page_id)?.images.find((image) => image.id === row.image_id)?.object_url,
  }))
})
const previewPages = computed(() =>
  bookSources.value.filter((row) => row.temporary).map((row) => row.page_no),
)
const missingForBook = computed(() =>
  sortedPages.value
    .filter((page) => !page.selected_image_id && (!includePreviews.value || !page.images.length))
    .map((page) => page.page_no),
)
const consistencyLoading = ref(false)
const consistencySubmitting = ref(false)
const consistencySuspending = ref(false)
const adoptingTrackId = ref<number | null>(null)
const adoptConfirming = ref(false)
const activeGenerationTab = ref<'consistency' | 'results'>(
  ['consistency', 'results'].includes(String(route.query.tab))
    ? (String(route.query.tab) as 'consistency' | 'results')
    : 'results',
)
const pageSearch = ref('')
const pageStatusFilter = ref<
  'all' | 'ready' | 'missing' | 'generated' | 'selected' | 'needsReview' | 'pendingPick' | 'undrawn'
>('all')
const pageTablePage = ref(1)
const pageTablePageSize = ref(20)
const batchSelectPopoverVisible = ref(false)
const activePreviewImageIdByPage = reactive<Record<number, number>>({})
const scriptDrawerVisible = ref(false)
const scriptDrawerPage = ref<ImageGenerationPage | null>(null)
let consistencyLoadToken = 0
let projectLoadToken = 0
let pageLoadToken = 0
let batchLoadToken = 0
let viewMounted = true
let restoringProject = false
let generationFinalizing = false
let lastNotifiedTerminalJobId: number | null = null
let generationRunBaseline: GenerationTask | null = null
const recoveryFallbackStatuses = new Map<number, GenerationTask['status']>()
const timelineTimestamps = new Map<string, string>()
const advancedDrawerVisible = ref(false)
const advancedDrawerTab = ref<ImageGenerationAdvancedTab>('params')
const taskLocationUnavailable = ref(false)
const batchLocationUnavailable = ref(false)
const targetUnavailable = computed(
  () => taskLocationUnavailable.value || batchLocationUnavailable.value,
)

const queryId = (value: unknown) => {
  const id = Number(value)
  return Number.isInteger(id) && id > 0 ? id : null
}

const generationForm = reactive({
  width: 1024,
  height: 1536,
  poll_interval_seconds: 2,
  wait_timeout_seconds: 600,
  candidates_per_page: 1,
  seed_strategy: 'per_page' as 'per_page' | 'shared_candidate',
})

const promoteForm = reactive({
  entity_type: 'character' as VisualEntityType,
  character_id: null as number | null,
  scene_id: null as number | null,
  prop_id: null as number | null,
  outfit_variant_id: null as number | null,
  role: 'identity_face' as VisualAssetRole,
  approve: false,
})

const selectedProject = computed(
  () => projects.value.find((project) => project.id === selectedProjectId.value) ?? null,
)
const selectedWorkflow = computed(
  () => workflows.value.find((workflow) => workflow.id === selectedWorkflowId.value) ?? null,
)
const selectedBatch = computed(
  () => batches.value.find((batch) => batch.id === selectedBatchId.value) ?? null,
)
const generationBatchActive = computed(() =>
  ['pending', 'running'].includes(selectedBatch.value?.status ?? ''),
)
const generating = computed(
  () =>
    submittingAction.value === 'generate' ||
    (generationBatchActive.value && lastGenerationAction.value !== 'continue'),
)
const continuing = computed(
  () =>
    submittingAction.value === 'continue' ||
    (generationBatchActive.value && lastGenerationAction.value === 'continue'),
)
const generationRunning = computed(
  () => submittingAction.value !== null || generationBatchActive.value,
)
const visibleGenerationRunning = computed(() => generationRunning.value)
const sortedPages = computed(() =>
  [...pages.value].sort((left, right) => left.page_no - right.page_no),
)
const maxPageNumber = computed(() => sortedPages.value.at(-1)?.page_no ?? 0)
const pageRangeValid = computed(
  () =>
    pageRangeStart.value !== null &&
    pageRangeEnd.value !== null &&
    Number.isInteger(pageRangeStart.value) &&
    Number.isInteger(pageRangeEnd.value) &&
    pageRangeStart.value >= 1 &&
    pageRangeStart.value <= pageRangeEnd.value &&
    pageRangeEnd.value <= maxPageNumber.value,
)
const pagesInRange = computed(() =>
  pageRangeValid.value
    ? sortedPages.value.filter(
        (page) => page.page_no >= pageRangeStart.value! && page.page_no <= pageRangeEnd.value!,
      )
    : [],
)
const canSelectPageRange = computed(
  () => !generationRunning.value && !loadingPages.value && pagesInRange.value.length > 0,
)
const selectPageRange = () => {
  if (!canSelectPageRange.value) return
  // 按真实页码跨分页选择，替换旧选择，避免把范围外页面意外提交给生图服务。
  selectedPageIds.value = pagesInRange.value.map((page) => page.page_id)
}
const applyPageRangeSelection = () => {
  if (!canSelectPageRange.value) return
  selectPageRange()
  batchSelectPopoverVisible.value = false
  pageRangePopoverVisible.value = false
}

const promptTypeLabel = (type: ImagePromptType) => t(`imageSpecs.promptTypes.${type}`)
const workflowOptionLabel = (workflow: ImageGenerationTool) =>
  `${workflow.name} · ${promptTypeLabel(workflow.prompt_type)}`

const availableOtherFormatsForPage = (page: ImageGenerationPage): ImagePromptType[] => {
  const currentType = selectedWorkflow.value?.prompt_type ?? null
  const available = Array.isArray(page.available_prompt_types) ? page.available_prompt_types : []
  return [...new Set(available)].filter((type) => type !== currentType)
}

const formatMismatchDiagnosticForPages = (
  target: readonly ImageGenerationPage[],
): string | null => {
  const tool = selectedWorkflow.value
  if (!tool) return null
  const missingPages = target.filter((page) => !pageSpecificationReady(page) && !page.spec_stale)
  if (missingPages.length === 0) return null
  const otherFormats = [
    ...new Set(missingPages.flatMap((page) => availableOtherFormatsForPage(page))),
  ]
  if (otherFormats.length === 0) return null
  return t('imageGeneration.generation.formatMismatchSummary', {
    required: promptTypeLabel(tool.prompt_type),
    available: otherFormats.map(promptTypeLabel).join(' / '),
  })
}

const promptFormatMismatchDiagnostic = computed(() => formatMismatchDiagnosticForPages(pages.value))

const pageFormatMismatchText = (page: ImageGenerationPage): string | null => {
  const tool = selectedWorkflow.value
  if (!tool || pageSpecificationReady(page) || page.spec_stale) return null
  const otherFormats = availableOtherFormatsForPage(page)
  if (otherFormats.length === 0) return null
  return t('imageGeneration.generation.pageFormatMismatch', {
    required: promptTypeLabel(tool.prompt_type),
    available: otherFormats.map(promptTypeLabel).join(' / '),
  })
}

const selectedWorkflowSupportsNegative = computed(() =>
  toolSupportsNegativePrompt(selectedWorkflow.value),
)

const aspectRatioOptions = ASPECT_RATIO_OPTIONS
const resolutionTierOptions = RESOLUTION_PRESET_GROUPS

const activeAspectRatio = computed(() =>
  detectAspectRatio(generationForm.width, generationForm.height),
)

const activeResolutionTier = computed(() =>
  detectResolutionTier(generationForm.width, generationForm.height),
)

const currentMegapixels = computed(() =>
  formatMegapixels(generationForm.width, generationForm.height),
)

const sizeWithinPixelBudget = computed(
  () =>
    !selectedWorkflowSupportsSize.value ||
    isValidRenderSize(
      normalizeRenderDimension(generationForm.width, 1024),
      normalizeRenderDimension(generationForm.height, 1536),
    ),
)

const handleAspectRatioChange = (ratio: string) => {
  if (!ratio) return
  const next = applyAspectRatioChange(generationForm.width, generationForm.height, ratio)
  generationForm.width = next.width
  generationForm.height = next.height
}

const handleResolutionTierChange = (tier: ResolutionTierKey) => {
  if (!tier) return
  const next = applyResolutionTierChange(generationForm.width, generationForm.height, tier)
  generationForm.width = next.width
  generationForm.height = next.height
}

const swapDimensions = () => {
  const nextWidth = generationForm.height
  const nextHeight = generationForm.width
  generationForm.width = nextWidth
  generationForm.height = nextHeight
}

const syncDimensionsFromWorkflowDefault = () => {
  const workflowDefault = extractComfyWorkflowDefaultSize(selectedWorkflow.value)
  if (!workflowDefault) return
  generationForm.width = workflowDefault.width
  generationForm.height = workflowDefault.height
}

const negativePromptStatus = computed<'default' | 'custom' | 'empty' | 'unsupported'>(() => {
  if (!selectedWorkflowSupportsNegative.value) return 'unsupported'
  if (negativePromptText.value.trim().length === 0) return 'empty'
  if (negativePromptEdited.value) return 'custom'
  return 'default'
})

const negativePromptStatusLabel = computed(() => {
  if (negativePromptStatus.value === 'unsupported') {
    return t('imageGeneration.negativePrompt.statusUnsupported')
  }
  if (negativePromptStatus.value === 'empty') {
    return t('imageGeneration.negativePrompt.statusEmpty')
  }
  if (negativePromptStatus.value === 'custom') {
    return t('imageGeneration.negativePrompt.statusCustom')
  }
  return t('imageGeneration.negativePrompt.statusDefault')
})

const negativePromptFormatMismatch = computed(
  () =>
    selectedWorkflowSupportsNegative.value &&
    negativePromptEdited.value &&
    negativePromptEditedFormat.value !== null &&
    selectedWorkflow.value !== null &&
    selectedWorkflow.value.prompt_type !== negativePromptEditedFormat.value,
)

// 页面接口按工具的 Prompt 类型取提示词；缺少参考图的提示不阻止出图。
const pageSpecificationReady = (page: ImageGenerationPage) =>
  page.latest_spec_id !== null && !page.spec_stale
const specReadyPageCount = computed(
  () => pages.value.filter((page) => pageSpecificationReady(page)).length,
)
const staleSpecPageCount = computed(
  () => pages.value.filter((page) => Boolean(page.spec_stale)).length,
)
const generatedPageCount = computed(
  () => pages.value.filter((page) => page.images.length > 0).length,
)
// 选页、预览和提交共享目标清单，只有主动补缺时才扫描整本。
const targetPages = computed(() => {
  if (selectedPageIds.value.length) {
    const ids = new Set(selectedPageIds.value)
    return sortedPages.value.filter((page) => ids.has(page.page_id))
  }
  if (!pageSearch.value.trim() && pageStatusFilter.value === 'all') return []
  return filteredPages.value.length === 1 ? filteredPages.value : []
})
const hiddenSelections = computed(
  () =>
    targetPages.value.filter((p) => !filteredPages.value.some((f) => f.page_id === p.page_id))
      .length,
)
function selectMissing() {
  selectedPageIds.value = sortedPages.value.filter((p) => !p.images.length).map((p) => p.page_id)
}
const togglePageSelection = (pageId: number, checked: boolean) => {
  selectedPageIds.value = checked
    ? [...new Set([...selectedPageIds.value, pageId])]
    : selectedPageIds.value.filter((id) => id !== pageId)
}
const selectedImagePageCount = computed(
  () => pages.value.filter((page) => page.selected_image_id !== null).length,
)

const filteredPages = computed(() => {
  const query = pageSearch.value.trim().toLowerCase()
  return sortedPages.value.filter((page) => {
    const statusMatches =
      pageStatusFilter.value === 'all' ||
      (pageStatusFilter.value === 'ready' && pageSpecificationReady(page)) ||
      (pageStatusFilter.value === 'missing' && !pageSpecificationReady(page)) ||
      (pageStatusFilter.value === 'generated' && page.images.length > 0) ||
      (pageStatusFilter.value === 'selected' && page.selected_image_id !== null) ||
      (pageStatusFilter.value === 'needsReview' && Boolean(page.review_image_id)) ||
      (pageStatusFilter.value === 'pendingPick' &&
        page.images.length > 0 &&
        !page.selected_image_id &&
        !page.review_image_id) ||
      (pageStatusFilter.value === 'undrawn' && page.images.length === 0)
    if (!statusMatches) return false
    if (!query) return true
    if (/^\d+$/.test(query)) return page.page_no === Number(query)
    return [page.page_no, page.positive_prompt, page.script_visual_description ?? null]
      .filter((value) => value !== null)
      .some((value) => String(value).toLowerCase().includes(query))
  })
})

const getActiveCardImage = (page: ImageGenerationPage): GeneratedImage | null => {
  if (page.images.length === 0) return null
  const pickedId = activePreviewImageIdByPage[page.page_id]
  return (
    page.images.find((img) => img.id === pickedId) ??
    page.images.find((img) => img.is_selected) ??
    page.images[0] ??
    null
  )
}

const getActiveCardImageIndex = (page: ImageGenerationPage, image: GeneratedImage): number => {
  const idx = page.images.findIndex((item) => item.id === image.id)
  return idx >= 0 ? idx + 1 : 1
}

const selectCardPreviewImage = (pageId: number, imageId: number) => {
  activePreviewImageIdByPage[pageId] = imageId
}

const paramsSummaryText = computed(() => {
  const parts: string[] = []
  if (selectedWorkflow.value?.name) parts.push(selectedWorkflow.value.name)
  if (activeResolutionTier.value) {
    parts.push(t(`imageGeneration.paramBar.resolutionTiers.${activeResolutionTier.value}`))
  } else {
    parts.push(`${generationForm.width}×${generationForm.height}`)
  }
  parts.push(`${normalizedCandidatesPerPage.value}${t('workbench.perPage')}`)
  return parts.join(' · ')
})
const paginatedPages = computed(() => {
  const start = (pageTablePage.value - 1) * pageTablePageSize.value
  return filteredPages.value.slice(start, start + pageTablePageSize.value)
})

const translateRoleLabel = (role: string) => {
  const key = `visualSettings.roleLabels.${role}`
  return typeof te === 'function' && te(key) ? t(key) : role
}

// 打开时固定筛选范围，避免保存或后台刷新改变待浏览的页面集合。
const quickPages = computed(() =>
  sortedPages.value.filter((page) => quickPageIds.value.includes(page.page_id)),
)
const quickPage = computed(
  () => quickPages.value.find((page) => page.page_id === quickPageId.value) ?? null,
)
const quickPageContext = computed(() =>
  buildQuickPickerContextForPage(quickPage.value, translateRoleLabel),
)
const canOpenQuickPicker = computed(
  () =>
    !loadingPages.value &&
    !targetUnavailable.value &&
    selectingImageId.value === null &&
    filteredPages.value.some((page) => page.images.length > 0),
)
const comicStripPages = computed(() => buildComicStripPages(sortedPages.value))
const canOpenStripPreview = computed(
  () => !loadingPages.value && !targetUnavailable.value && sortedPages.value.length > 0,
)
const stripPreviewTitle = computed(() =>
  selectedProject.value?.title
    ? `${t('comicStrip.title')} · ${selectedProject.value.title}`
    : t('comicStrip.title'),
)

const closeQuickPicker = () => {
  quickSession += 1
  quickDialog.value = false
  quickPageId.value = null
  quickPageIds.value = []
  quickReachedEnd.value = false
}
const openQuickPicker = () => {
  if (!canOpenQuickPicker.value) return
  closeQuickPicker()
  quickPageIds.value = filteredPages.value.map((page) => page.page_id)
  quickPageId.value =
    (
      quickPages.value.find((page) => page.images.length && page.selected_image_id === null) ??
      quickPages.value.find((page) => page.images.length)
    )?.page_id ?? null
  quickDialog.value = true
}
const openQuickPickerForPage = (pageId: number) => {
  if (loadingPages.value || targetUnavailable.value || selectingImageId.value !== null) return
  const target = sortedPages.value.find((page) => page.page_id === pageId)
  if (!target || target.images.length === 0) return
  closeQuickPicker()
  // 从单页卡片直进暗室选图时仅载入有候选图的页，避免 100 页长篇在空页间打转。
  const withCandidates = sortedPages.value.filter((page) => page.images.length > 0)
  quickPageIds.value = (withCandidates.length > 0 ? withCandidates : sortedPages.value).map(
    (page) => page.page_id,
  )
  quickPageId.value = pageId
  quickDialog.value = true
}
const changeQuickPage = (pageId: number) => {
  if (
    !quickDialog.value ||
    selectingImageId.value !== null ||
    loadingPages.value ||
    !quickPages.value.some((page) => page.page_id === pageId)
  ) {
    return
  }
  quickPageId.value = pageId
  quickReachedEnd.value = false
}
const moveQuickPage = (direction: -1 | 1) => {
  const index = quickPages.value.findIndex((page) => page.page_id === quickPageId.value)
  const next = index >= 0 ? quickPages.value[index + direction] : undefined
  if (next) changeQuickPage(next.page_id)
}

const openAdvancedDrawer = (tab: ImageGenerationAdvancedTab = 'params') => {
  advancedDrawerTab.value = tab
  advancedDrawerVisible.value = true
}

const handleViewTabKeydown = (event: KeyboardEvent) => {
  let nextTab: 'consistency' | 'results' | null = null
  if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
    nextTab = activeGenerationTab.value === 'results' ? 'consistency' : 'results'
  } else if (event.key === 'Home') {
    nextTab = 'results'
  } else if (event.key === 'End') {
    nextTab = 'consistency'
  }
  if (nextTab !== null) {
    event.preventDefault()
    activeGenerationTab.value = nextTab
    void nextTick(() => {
      const target = nextTab === 'results' ? resultsTabRef.value : consistencyTabRef.value
      target?.focus()
    })
  }
}

const normalizedDimension = (value: unknown, fallback: number) =>
  normalizeRenderDimension(value, fallback)

const normalizedCandidatesPerPage = computed(() => {
  const raw = generationForm.candidates_per_page
  if (typeof raw !== 'number' || !Number.isFinite(raw)) return 1
  return Math.max(1, Math.min(4, Math.trunc(raw)))
})

const canGenerate = computed(
  () =>
    selectedTaskId.value !== null &&
    selectedWorkflowId.value !== null &&
    sizeWithinPixelBudget.value &&
    targetPages.value.length > 0 &&
    targetPages.value.every(pageSpecificationReady) &&
    !generationRunning.value &&
    !loadingPages.value,
)

const generateDisabledHint = computed(() => {
  if (canGenerate.value || generationRunning.value) return undefined
  if (!sizeWithinPixelBudget.value) {
    return t('imageGeneration.paramBar.pixelBudgetExceeded')
  }
  if (targetPages.value.some((page) => page.spec_stale)) {
    return t('imageGeneration.pages.staleHelp')
  }
  if (targetPages.value.some((page) => !pageSpecificationReady(page))) {
    return (
      formatMismatchDiagnosticForPages(targetPages.value) ??
      promptFormatMismatchDiagnostic.value ??
      t('imageGeneration.errors.prepareFirst')
    )
  }
  if (
    selectedTaskId.value &&
    selectedWorkflowId.value &&
    pages.value.length &&
    !targetPages.value.length
  ) {
    return t('workbench.emptyScope')
  }
  return t('imageGeneration.readiness.completeSelections')
})

const scriptsLocation = computed<RouteLocationRaw>(() => ({
  path: '/scripts',
  query: { project_id: selectedProjectId.value?.toString() },
}))

const visualReferencesLocation = computed<RouteLocationRaw>(() => ({
  path: '/visual-settings',
  query: {
    project_id: selectedProjectId.value?.toString(),
    script_id: selectedTaskId.value?.toString(),
    tab: 'references',
  },
}))

const imageSpecsLocation = computed<RouteLocationRaw>(() => ({
  path: '/image-specs',
  query: {
    project_id: selectedProjectId.value?.toString(),
    script_id: selectedTaskId.value?.toString(),
    ...(selectedWorkflow.value?.prompt_type
      ? { prompt_type: selectedWorkflow.value.prompt_type }
      : {}),
  },
}))

const settingsToolsLocation = computed<RouteLocationRaw>(() =>
  buildSettingsTabLocation('image-tools', route.path, route.fullPath, route.query.return_to),
)

const settingsNegativePresetsLocation = computed<RouteLocationRaw>(() => {
  const base = buildSettingsTabLocation(
    'image-tools',
    route.path,
    route.fullPath,
    route.query.return_to,
  )
  const baseQuery =
    typeof base === 'object' && base !== null && 'query' in base && base.query ? base.query : {}
  return {
    path: '/settings',
    query: {
      ...baseQuery,
      section: 'negative-presets',
    },
    hash: '#negative-presets',
  }
})

const generationReadinessItems = computed<ReadinessItem[]>(() => [
  {
    key: 'task',
    label: t('imageGeneration.readiness.scriptTask'),
    detail: selectedTaskId.value
      ? t('imageGeneration.readiness.selectedTask', { id: selectedTaskId.value })
      : t('imageGeneration.readiness.taskMissing'),
    status: selectedTaskId.value ? 'ready' : 'blocked',
    to: selectedTaskId.value ? undefined : scriptsLocation.value,
    actionLabel: selectedTaskId.value ? undefined : t('imageGeneration.readiness.openScripts'),
  },
  {
    key: 'specs',
    label: t('imageGeneration.readiness.specs'),
    detail:
      promptFormatMismatchDiagnostic.value ??
      t(
        'imageGeneration.readiness.specProgress',
        { ready: specReadyPageCount.value, total: pages.value.length },
        pages.value.length,
      ),
    status:
      pages.value.length > 0 && specReadyPageCount.value === pages.value.length
        ? 'ready'
        : 'blocked',
    to: imageSpecsLocation.value,
    actionLabel: t('imageGeneration.readiness.openSpecs'),
  },
  {
    key: 'tool',
    label: t('imageGeneration.readiness.tool'),
    detail: selectedWorkflow.value
      ? workflowOptionLabel(selectedWorkflow.value)
      : t('imageGeneration.readiness.toolMissing'),
    status: selectedWorkflow.value ? 'ready' : 'blocked',
    to: settingsToolsLocation.value,
    actionLabel: t('imageGeneration.readiness.manageTools'),
  },
  {
    key: 'results',
    label: t('imageGeneration.readiness.results'),
    detail: t(
      'imageGeneration.readiness.resultProgress',
      {
        generated: generatedPageCount.value,
        selected: selectedImagePageCount.value,
        total: pages.value.length,
      },
      pages.value.length,
    ),
    status:
      pages.value.length > 0 && selectedImagePageCount.value === pages.value.length
        ? 'ready'
        : generatedPageCount.value > 0
          ? 'info'
          : 'pending',
    to: { path: '/image-generation', query: { ...route.query, tab: 'results' } },
    actionLabel: t('imageGeneration.readiness.openResults'),
  },
])

const stageStatusItems = computed<StageStatusItem[]>(() => {
  const byKey = new Map(generationReadinessItems.value.map((item) => [item.key, item]))
  return buildImageGenerationStageItems({
    hasTask: selectedTaskId.value !== null,
    taskLabel: t('imageGeneration.readiness.scriptTask'),
    taskDetail: byKey.get('task')?.detail ?? t('imageGeneration.readiness.taskMissing'),
    openScriptsLabel: t('imageGeneration.readiness.openScripts'),
    scriptsLocation: scriptsLocation.value,
    totalPages: pages.value.length,
    specReadyPageCount: specReadyPageCount.value,
    staleSpecPageCount: staleSpecPageCount.value,
    specsLabel: t('imageGeneration.readiness.specs'),
    specsDetail: byKey.get('specs')?.detail ?? '',
    specsStaleLabel: t('imageGeneration.readiness.specsStale'),
    specsStaleDetail: t(
      'imageGeneration.readiness.specsStaleDetail',
      { count: staleSpecPageCount.value },
      staleSpecPageCount.value,
    ),
    openSpecsLabel: t('imageGeneration.readiness.openSpecs'),
    goRecompileLabel: t('imageGeneration.actions.goRecompile'),
    imageSpecsLocation: imageSpecsLocation.value,
    hasTool: selectedWorkflow.value !== null,
    toolLabel: t('imageGeneration.readiness.tool'),
    toolDetail: byKey.get('tool')?.detail ?? t('imageGeneration.readiness.toolMissing'),
    manageToolsLabel: t('imageGeneration.readiness.manageTools'),
    settingsToolsLocation: settingsToolsLocation.value,
    generatedPageCount: generatedPageCount.value,
    selectedImagePageCount: selectedImagePageCount.value,
    resultsLabel: t('imageGeneration.readiness.results'),
    resultsDetail: byKey.get('results')?.detail ?? '',
  })
})

const batchCanContinue = computed(
  () =>
    selectedBatch.value !== null && ['failed', 'suspended'].includes(selectedBatch.value.status),
)
const canContinueGeneration = computed(
  () =>
    selectedBatch.value !== null &&
    selectedBatch.value.tool_preset_id !== null &&
    batchCanContinue.value &&
    !generationRunning.value,
)
const consistencyRunning = computed(() =>
  ['pending', 'waiting_resource', 'running'].includes(consistencyTask.value?.status ?? ''),
)
const consistencyResultCurrent = computed(
  () =>
    consistencyTask.value?.status === 'succeeded' &&
    consistencyTask.value.source_hash === consistencyReadiness.value?.source_hash &&
    consistencyTask.value.metric_version === consistencyReadiness.value?.metric_version,
)
const canEvaluateConsistency = computed(
  () =>
    selectedBatch.value !== null &&
    !consistencyLoading.value &&
    consistencyReadiness.value?.ready === true &&
    !consistencyRunning.value &&
    !consistencyResultCurrent.value &&
    !consistencySubmitting.value,
)
const consistencyMetricKeys: ConsistencyMetricKey[] = [
  'cids_cross',
  'cids_self',
  'csd_cross',
  'csd_self',
  'occm',
  'copy_paste',
]
const nowLabel = () => formatLocalNowTime(locale.value)

const appliedPrompt = computed(
  () => generationRun.value?.applied_spec?.prompt as Record<string, unknown> | undefined,
)

const taskLabel = (task: ComicScript) =>
  `${task.title || `#${task.id}`} · ${task.total_pages} ${t('imageGeneration.generation.pagesUnit', task.total_pages)}`

const batchLabel = (batch: GenerationTask) => {
  const idx = batches.value.findIndex((item) => item.id === batch.id)
  const ordinal = idx >= 0 ? Math.max(1, batches.value.length - idx) : 1
  const toolName =
    batch.tool_preset_id !== null
      ? workflows.value.find((w) => w.id === batch.tool_preset_id)?.name
      : undefined
  const timeText = formatLocalDateTime(batch.updated_at, locale?.value ?? 'zh')
  const parts = [t('imageGeneration.advancedDrawer.batchOrdinal', { n: ordinal })]
  if (toolName) parts.push(toolName)
  parts.push(t(`imageGeneration.batchStatuses.${batch.status}`))
  if (timeText && timeText !== '-') parts.push(timeText)
  return parts.join(' · ')
}

const consistencyStatusType = (status: string): TimelineLevel => {
  if (status === 'succeeded' || status === 'passed') return 'success'
  if (status === 'failed' || status === 'error') return 'danger'
  if (status === 'suspended') return 'warning'
  if (status === 'running' || status === 'waiting_resource') return 'primary'
  return 'info'
}

const consistencyJobUiStatus = (status: string | null | undefined): JobStatus => {
  if (status === 'running') return 'running'
  if (status === 'succeeded') return 'succeeded'
  if (status === 'failed' || status === 'error') return 'failed'
  if (status === 'suspended') return 'suspended'
  return 'queued'
}

const consistencyIssueText = (issue: { code?: string | null; message?: string | null }) => {
  if (issue.code) {
    const key = `backendErrors.${issue.code}`
    const translated = t(key)
    if (translated !== key) return translated
  }
  return issue.message || t('imageGeneration.consistency.unknownIssue')
}

const metricApplicable = (track: ConsistencyTrack, key: ConsistencyMetricKey) =>
  track.details.applicability?.[key] !== false

const metricPassed = (track: ConsistencyTrack, key: ConsistencyMetricKey) =>
  track.details.checks?.[key]?.passed === true

const trackStatusLabel = (track: ConsistencyTrack) =>
  track.status === 'passed'
    ? t('imageGeneration.consistency.benchmarkReached')
    : track.status === 'failed'
      ? t('imageGeneration.consistency.benchmarkNotReached')
      : t(`imageGeneration.consistency.statuses.${track.status}`)

const metricType = (track: ConsistencyTrack, key: ConsistencyMetricKey): TimelineLevel => {
  if (!metricApplicable(track, key)) return 'info'
  return metricPassed(track, key) ? 'success' : 'danger'
}

const formatMetric = (track: ConsistencyTrack, key: ConsistencyMetricKey) => {
  if (!metricApplicable(track, key)) return t('imageGeneration.consistency.notApplicable')
  const value = track.metrics[key]
  if (typeof value !== 'number' || !Number.isFinite(value)) return '-'
  return key === 'occm' ? value.toFixed(1) : value.toFixed(4)
}

const metricThreshold = (key: ConsistencyMetricKey) => {
  const thresholds = consistencyTask.value?.thresholds
  if (thresholds === undefined) return null
  const fieldByMetric = {
    cids_cross: 'cids_cross_min',
    cids_self: 'cids_self_min',
    csd_cross: 'csd_cross_min',
    csd_self: 'csd_self_min',
    occm: 'occm_min',
    copy_paste: 'copy_paste_max',
  } as const
  return thresholds[fieldByMetric[key]]
}

const metricColumnLabel = (key: ConsistencyMetricKey) => {
  const label = t(`imageGeneration.consistency.metrics.${key}`)
  const threshold = metricThreshold(key)
  if (threshold === null) return label
  return `${label} ${key === 'copy_paste' ? '≤' : '≥'} ${threshold}`
}

const shortHash = (value: string | null) => (value ? `${value.slice(0, 12)}…` : '-')

const providerLabel = (provider: ImageGenerationTool['provider']) =>
  provider === 'openai_images_compatible'
    ? t('imageGeneration.workflows.kindOpenAIImagesCompatible')
    : provider === 'gemini_generate_content'
      ? t('imageGeneration.workflows.kindGeminiGenerateContent')
      : t('imageGeneration.workflows.kindComfyUI')

// done 只表示流已结束；旧后端也可能携带 succeeded 状态和非零失败数。
const generationHasFailures = (payload: Record<string, unknown>) =>
  payload.status === 'failed' || Number(payload.failed ?? 0) > 0

const eventType = (event: string, payload: Record<string, unknown>): TimelineLevel => {
  if (event === 'done' && generationHasFailures(payload)) {
    return 'danger'
  }
  if (event === 'done' || event === 'image' || event === 'page_done') {
    return 'success'
  }
  if (event === 'suspended' || event === 'busy' || event === 'recovery_blocked') {
    return 'warning'
  }
  if (event === 'error') {
    return 'danger'
  }
  return 'primary'
}

const describePayload = (event: string, payload: Record<string, unknown>) => {
  if (event === 'done' && generationHasFailures(payload)) {
    return t('imageGeneration.messages.generatedWithFailures')
  }
  if (typeof payload.code === 'string') {
    const key = `backendErrors.${payload.code}`
    const translated = t(key)
    if (translated !== key) {
      return translated
    }
  }
  if (event === 'start') {
    const rawTotal = payload.total
    const numericTotal =
      typeof rawTotal === 'number' && Number.isFinite(rawTotal)
        ? rawTotal
        : typeof rawTotal === 'string' && /^\d+$/.test(rawTotal.trim())
          ? Number(rawTotal.trim())
          : null
    const startParams = {
      taskId: String(payload.task_id ?? '-'),
      total: numericTotal ?? String(payload.total ?? '-'),
    }
    // total 缺失时传复数档 2，防止英文管道文案误退为单数 “1 page”。
    return t('imageGeneration.events.startText', startParams, numericTotal ?? 2)
  }
  if (event === 'page_task') {
    return t('imageGeneration.events.pageTaskText', {
      pageNo: String(payload.page_no ?? '-'),
      taskId: String(payload.page_task_id ?? '-'),
    })
  }
  if (event === 'image') {
    return t('imageGeneration.events.imageText', {
      pageNo: String(payload.page_no ?? '-'),
      imageId: String(payload.id ?? '-'),
    })
  }
  if (event === 'queued') {
    return t('imageGeneration.events.queuedText', {
      pageNo: String(payload.page_no ?? '-'),
      promptId: String(payload.external_request_id ?? '-'),
    })
  }
  if (event === 'polling') {
    return t('imageGeneration.events.pollingText', {
      pageNo: String(payload.page_no ?? '-'),
      count: String(payload.poll_count ?? '-'),
    })
  }
  if (event === 'progress' || event === 'page_done') {
    return t('imageGeneration.events.progressText', {
      completed: String(payload.completed ?? '-'),
      total: String(payload.total ?? '-'),
      succeeded: String(payload.succeeded ?? '-'),
      failed: String(payload.failed ?? '-'),
    })
  }
  if (event === 'error') {
    return String(payload.message ?? t('imageGeneration.errors.generateFailed'))
  }
  if (event === 'suspended') {
    return t('imageGeneration.events.suspendedText', {
      taskId: String(payload.task_id ?? '-'),
    })
  }
  return String(payload.message ?? payload.status ?? '')
}

const syncGenerationBaseline = (items: GenerationTask[], batchId: number | null) => {
  const current = items.find((item) => item.id === batchId) ?? null
  generationRunBaseline = current ? { ...current } : null
}

const replaceBatch = (next: GenerationTask, options: { updateBaseline?: boolean } = {}) => {
  const index = batches.value.findIndex((item) => item.id === next.id)
  if (index >= 0) {
    const updated = [...batches.value]
    updated.splice(index, 1, next)
    batches.value = updated
  } else {
    batches.value = [next, ...batches.value]
  }
  if (options.updateBaseline && selectedBatchId.value === next.id) {
    generationRunBaseline = { ...next }
  }
}

const upsertImagePayload = (payload: Record<string, unknown>) => {
  // 页码在不同项目里会重复，图片必须按页面主键匹配。
  const page = pages.value.find((item) => item.page_id === Number(payload.page_id))
  if (page === undefined) {
    return
  }
  const image = payload as unknown as GeneratedImage
  const index = page.images.findIndex((item) => item.id === image.id)
  if (index >= 0) {
    page.images.splice(index, 1, image)
  } else {
    page.images.unshift(image)
  }
}

const generationJob = useJob(
  'generation_task',
  computed(() => selectedBatch.value?.id ?? null),
  {
    enabled: generationBatchActive,
    reducer: reduceImageGenerationEvent,
    initialState: () =>
      createImageGenerationRunState(
        generationRunBaseline && generationRunBaseline.id === selectedBatch.value?.id
          ? generationRunBaseline
          : null,
      ),
    onEvent: (event, job, runState) => {
      if (!job) return
      const targetId = job.target_id
      const current = batches.value.find((item) => item.id === targetId)
      if (!current) return
      if (event.type === 'status' && isTerminalJobStatus(event.data.status)) {
        // 后端先发终态 status 再发 done；等待 done 到达后再切换终态并回读完整页面与批次，
        // 避免提前关闭 generationBatchActive 导致 EventSource 在 done 前断连。
        const completedCandidates = Math.max(
          current.progress?.completed_candidates ?? 0,
          runState.completedCandidates,
        )
        replaceBatch({
          ...current,
          progress:
            current.progress || runState.totalCandidates > 0 || completedCandidates > 0
              ? {
                  completed_candidates: completedCandidates,
                  images_count: Math.max(
                    current.progress?.images_count ?? 0,
                    runState.images.length,
                  ),
                  latest_image_id:
                    runState.images.at(-1)?.id ?? current.progress?.latest_image_id ?? null,
                  active_runs: current.progress?.active_runs ?? 1,
                }
              : current.progress,
        })
        return
      }
      if (event.type === 'progress' || event.type === 'status' || event.type === 'error') {
        const isRecoveryGuard =
          event.type === 'error' && GENERATION_RECOVERY_GUARD_CODES.has(event.data.error_code)
        if (isRecoveryGuard) {
          // 恢复保护错误由紧随其后的 done 帧统一恢复原批次状态并警告，不触发中途状态与活动覆写。
          return
        }
        const updated = applyImageGenerationRunToBatch(current, runState, {
          fallbackStatus: recoveryFallbackStatuses.get(targetId),
        })
        replaceBatch(updated)
        if (
          viewMounted &&
          selectedBatchId.value === targetId &&
          event.type === 'progress' &&
          event.data.stage === 'image' &&
          event.data.image &&
          typeof event.data.image === 'object'
        ) {
          upsertImagePayload(event.data.image as Record<string, unknown>)
        }
        syncGenerationActivity(updated, pages.value.length, job.id)
      }
    },
    onDone: async (doneJob, runState) => {
      const targetId = doneJob.target_id
      const token = batchLoadToken
      const projectId = selectedProjectId.value
      const scriptTaskId = selectedTaskId.value
      const fallbackStatus = recoveryFallbackStatuses.get(targetId)
      generationFinalizing = true
      try {
        const current = batches.value.find((item) => item.id === targetId)
        if (current) {
          replaceBatch(applyImageGenerationRunToBatch(current, runState, { fallbackStatus }))
        }
        let refreshed: GenerationTask | null = null
        try {
          refreshed = await getGenerationBatch(targetId)
          syncGenerationActivity(refreshed, pages.value.length, doneJob.id)
        } catch {
          // 回读失败时保留已归约的终态，随后由常规刷新补齐。
        }
        recoveryFallbackStatuses.delete(targetId)
        if (!viewMounted || token !== batchLoadToken || selectedBatchId.value !== targetId) return
        if (refreshed !== null) {
          replaceBatch(refreshed, { updateBaseline: true })
        }
        await Promise.all([loadPages({ silent: true }), loadBatches()])
        if (
          !viewMounted ||
          projectId !== selectedProjectId.value ||
          scriptTaskId !== selectedTaskId.value ||
          selectedBatchId.value !== targetId
        ) {
          return
        }
        if (lastNotifiedTerminalJobId === doneJob.id) return
        lastNotifiedTerminalJobId = doneJob.id
        const errorCode = doneJob.error_code ?? runState.errorCode
        if (
          doneJob.status === 'failed' &&
          errorCode &&
          GENERATION_RECOVERY_GUARD_CODES.has(errorCode)
        ) {
          const key = `backendErrors.${errorCode}`
          const translated = t(key)
          ElMessage.warning(
            translated !== key ? translated : t('imageGeneration.errors.continueFailed'),
          )
          return
        }
        if (doneJob.status === 'suspended' || refreshed?.status === 'suspended') {
          ElMessage.warning(t('imageGeneration.messages.suspended'))
          return
        }
        activeGenerationTab.value = 'results'
        if (
          doneJob.status === 'failed' ||
          refreshed?.status === 'failed' ||
          runState.failedPages > 0
        ) {
          ElMessage.warning(t('imageGeneration.messages.generatedWithFailures'))
        } else {
          ElMessage.success(t('imageGeneration.messages.generated'))
        }
      } finally {
        generationFinalizing = false
      }
    },
    onError: (error) => {
      if (viewMounted && generationBatchActive.value) {
        ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.errors.generateFailed')))
      }
    },
  },
)

const generationBanner = computed<{
  status: JobStatus
  title: string
  summary: string
  percentage: number | null
  errorCode: string | null
  errorMessage: string | null
} | null>(() => {
  const batch = selectedBatch.value
  if (!batch) return null
  if (!['pending', 'running', 'suspended', 'failed'].includes(batch.status)) return null
  const runState = generationJob.state.value
  const total = Math.max(
    batch.batch_size || 0,
    runState.totalCandidates || 0,
    batch.progress?.completed_candidates ?? 0,
  )
  const completed = Math.max(
    batch.progress?.completed_candidates ?? 0,
    runState.completedCandidates || 0,
  )
  const percentage = total > 0 ? Math.min(100, Math.round((completed * 100) / total)) : null
  const jobStatus = generationJob.job.value?.status
  const status: JobStatus =
    batch.status === 'running'
      ? 'running'
      : batch.status === 'pending'
        ? jobStatus === 'running'
          ? 'running'
          : 'queued'
        : batch.status === 'suspended'
          ? 'suspended'
          : 'failed'
  const titleKey =
    status === 'running'
      ? 'imageGeneration.banner.runningTitle'
      : status === 'queued'
        ? 'imageGeneration.banner.queuedTitle'
        : status === 'suspended'
          ? 'imageGeneration.banner.suspendedTitle'
          : 'imageGeneration.banner.failedTitle'
  return {
    status,
    title: `${t(titleKey)} #${batch.id}`,
    summary:
      total > 0
        ? t('imageGeneration.banner.progressSummary', { completed, total })
        : batchLabel(batch),
    percentage,
    errorCode: batch.error_code ?? null,
    errorMessage: batch.error_message ?? null,
  }
})

const progressEvents = computed<GenerationTimelineEvent[]>(() => {
  const entries = generationJob.state.value.timeline
  const jobKey = generationJob.job.value?.id ?? 0
  return [...entries].reverse().map((entry, idx) => {
    const stampKey = `${jobKey}:${entry.seq}:${entry.kind}`
    let timestamp = timelineTimestamps.get(stampKey)
    if (timestamp === undefined) {
      timestamp = nowLabel()
      timelineTimestamps.set(stampKey, timestamp)
    }
    const titleKey = `imageGeneration.events.${
      entry.kind === 'done' && generationHasFailures(entry.payload)
        ? 'doneWithFailures'
        : entry.kind
    }`
    const translated = t(titleKey)
    return {
      id: entry.seq > 0 ? entry.seq * 10 + idx : idx + 1,
      title: translated === titleKey ? entry.kind : translated,
      content: describePayload(entry.kind, entry.payload),
      timestamp,
      type: eventType(entry.kind, entry.payload),
    }
  })
})

const workflowSupportsCustomSize = (tool: ImageGenerationTool | null | undefined) => {
  if (!tool) return false
  if (tool.provider === 'openai_images_compatible' || tool.provider === 'gemini_generate_content') {
    return true
  }
  const bindings = tool.bindings?.bindings ?? []
  return ['render.width', 'render.height'].every((source) =>
    bindings.some((binding) => binding.source === source),
  )
}

const selectedWorkflowSupportsSize = computed(() =>
  workflowSupportsCustomSize(selectedWorkflow.value),
)

const streamPayload = () => ({
  ...(selectedWorkflowSupportsSize.value
    ? {
        width: normalizedDimension(generationForm.width, 1024),
        height: normalizedDimension(generationForm.height, 1536),
      }
    : {}),
  tool_preset_id: selectedWorkflowId.value ?? 0,
  poll_interval_seconds:
    typeof generationForm.poll_interval_seconds === 'number' &&
    Number.isFinite(generationForm.poll_interval_seconds)
      ? generationForm.poll_interval_seconds
      : 2,
  wait_timeout_seconds:
    typeof generationForm.wait_timeout_seconds === 'number' &&
    Number.isFinite(generationForm.wait_timeout_seconds)
      ? generationForm.wait_timeout_seconds
      : 600,
  candidates_per_page: normalizedCandidatesPerPage.value,
  seed_strategy: generationForm.seed_strategy,
  ...(selectedWorkflowSupportsNegative.value
    ? {
        negative_prompt: negativePromptText.value,
        negative_prompt_preset_id: selectedNegativePresetId.value,
      }
    : {}),
})

const continuationPayload = (batch: GenerationTask) => ({
  tool_preset_id: batch.tool_preset_id ?? 0,
  poll_interval_seconds: generationForm.poll_interval_seconds,
  wait_timeout_seconds: generationForm.wait_timeout_seconds,
  candidates_per_page: batch.candidate_count,
  seed_strategy: batch.seed_strategy ?? 'per_page',
})

const loadProjects = async () => {
  await projectContext.refreshProjects()
}

const syncNegativePromptFromPreset = (force = false) => {
  if (!force && negativePromptEdited.value) return
  const preset =
    negativePresets.value.find((item) => item.id === selectedNegativePresetId.value) ?? null
  negativePromptText.value = renderNegativePresetForPromptType(
    preset,
    selectedWorkflow.value?.prompt_type,
  )
}

const handleNegativePresetChange = () => {
  negativePromptEdited.value = false
  negativePromptEditedFormat.value = null
  syncNegativePromptFromPreset(true)
}

const handleNegativePromptInput = () => {
  negativePromptEdited.value = true
  negativePromptEditedFormat.value = selectedWorkflow.value?.prompt_type ?? null
}

const resetNegativePromptToPreset = () => {
  negativePromptEdited.value = false
  negativePromptEditedFormat.value = null
  syncNegativePromptFromPreset(true)
}

const loadNegativePresets = async () => {
  try {
    negativePresets.value = await listImageSpecPresets('negative_prompt')
    if (
      selectedNegativePresetId.value === null ||
      !negativePresets.value.some((item) => item.id === selectedNegativePresetId.value)
    ) {
      const defaultPreset =
        negativePresets.value.find((item) => item.is_default) ?? negativePresets.value[0] ?? null
      selectedNegativePresetId.value = defaultPreset?.id ?? null
    }
    syncNegativePromptFromPreset(false)
  } catch {
    negativePresets.value = []
  }
}

const loadWorkflows = async () => {
  workflows.value = await listImageGenerationTools()
  const defaultWorkflow =
    workflows.value.find((workflow) => workflow.is_default) ?? workflows.value[0]
  if (
    selectedWorkflowId.value === null ||
    !workflows.value.some((workflow) => workflow.id === selectedWorkflowId.value)
  ) {
    selectedWorkflowId.value = defaultWorkflow?.id ?? null
  }
  syncNegativePromptFromPreset(false)
}

const loadTasks = async () => {
  const projectId = selectedProjectId.value
  const token = ++projectLoadToken
  restoringProject = true
  if (projectId === null) {
    tasks.value = []
    selectedTaskId.value = null
    return
  }
  loadingTasks.value = true
  try {
    const items = await listProjectScripts(projectId)
    if (token !== projectLoadToken || projectId !== selectedProjectId.value) return
    tasks.value = items
    const queryProjectId = queryId(route.query.project_id)
    const requested =
      queryProjectId === null || queryProjectId === projectId
        ? queryId(route.query.script_id)
        : null
    taskLocationUnavailable.value =
      requested !== null && !items.some((item) => item.id === requested)
    if (taskLocationUnavailable.value) {
      projectContext.clearLastScriptId?.(projectId)
      selectedTaskId.value = null
    } else if (requested !== null && items.some((item) => item.id === requested)) {
      selectedTaskId.value = requested
    } else {
      const cachedTaskId = projectContext.getLastScriptId?.(projectId) ?? null
      if (cachedTaskId !== null && items.some((item) => item.id === cachedTaskId)) {
        selectedTaskId.value = cachedTaskId
      } else {
        if (cachedTaskId !== null) {
          projectContext.clearLastScriptId?.(projectId)
        }
        selectedTaskId.value = items.some((item) => item.id === selectedTaskId.value)
          ? selectedTaskId.value
          : (items[0]?.id ?? null)
      }
    }
    if (selectedTaskId.value !== null && items.some((item) => item.id === selectedTaskId.value)) {
      projectContext.setLastScriptId?.(projectId, selectedTaskId.value)
    }
  } finally {
    if (token === projectLoadToken) {
      loadingTasks.value = false
      restoringProject = false
    }
  }
}

const loadPages = async ({
  silent = false,
  isCurrent = () => true,
}: { silent?: boolean; isCurrent?: () => boolean } = {}) => {
  const taskId = selectedTaskId.value
  const projectId = selectedProjectId.value
  const token = ++pageLoadToken
  if (taskId === null) {
    pages.value = []
    return false
  }
  if (isOutsideDrawingScope(projectId, taskId)) {
    return false
  }
  if (!silent) loadingPages.value = true
  try {
    const items = await listImageGenerationPages(taskId, {
      promptType: selectedWorkflow.value?.prompt_type,
    })
    if (
      token !== pageLoadToken ||
      taskId !== selectedTaskId.value ||
      projectId !== selectedProjectId.value ||
      !isCurrent()
    ) {
      return false
    }
    pages.value = batchLocationUnavailable.value ? [] : items
    selectedPageIds.value = selectedPageIds.value.filter((id) =>
      pages.value.some((page) => page.page_id === id),
    )
    return true
  } catch (error) {
    if (isAbortError(error)) return false
    if (token === pageLoadToken && isCurrent() && !silent) {
      pages.value = []
      ElMessage.error(t('imageGeneration.errors.loadPagesFailed'))
    }
    return false
  } finally {
    if (token === pageLoadToken && !silent) loadingPages.value = false
  }
}

const refreshOnFocus = () => {
  if (
    !viewMounted ||
    selectedProjectId.value === null ||
    selectedTaskId.value === null ||
    submittingAction.value !== null ||
    generationFinalizing
  ) {
    return
  }
  if (generationBatchActive.value) {
    if (generationJob.connectionState.value === 'idle') {
      void generationJob.discover(false)
    }
    return
  }
  void loadBatches()
}

let consistencyRunBaseline: ConsistencyEvaluationTask | null = null

const setConsistencyTask = (next: ConsistencyEvaluationTask | null) => {
  consistencyRunBaseline = next
  consistencyTask.value = next
}

const clearConsistencyState = () => {
  consistencyLoadToken += 1
  consistencyJob.stop()
  consistencyReadiness.value = null
  setConsistencyTask(null)
}

const consistencyJob = useJob(
  'consistency_evaluation_task',
  computed(() => consistencyTask.value?.id ?? null),
  {
    enabled: consistencyRunning,
    reducer: reduceConsistencyEvaluationEvent,
    initialState: () =>
      createConsistencyEvaluationRunState(
        consistencyRunBaseline && consistencyRunBaseline.id === consistencyTask.value?.id
          ? consistencyRunBaseline
          : null,
      ),
    onEvent: (event, _job, runState) => {
      if (!consistencyTask.value) return
      if (event.type === 'status' && isTerminalJobStatus(event.data.status)) {
        // 后端先推终态 status 再在后续帧推 done；等待 done 到达后再切换终态并回读轨道，
        // 防止提前关闭 consistencyRunning 导致 EventSource 在 done 前断开。
        consistencyTask.value = {
          ...consistencyTask.value,
          progress: { ...consistencyTask.value.progress, ...runState.progress },
        }
        return
      }
      if (event.type === 'progress' || event.type === 'status' || event.type === 'error') {
        consistencyTask.value = applyConsistencyRunToTask(consistencyTask.value, runState)
      }
    },
    onDone: async (doneJob, runState) => {
      const targetId = doneJob.target_id
      const token = consistencyLoadToken
      if (consistencyTask.value?.id === targetId) {
        consistencyTask.value = applyConsistencyRunToTask(consistencyTask.value, runState)
      }
      try {
        const refreshed = await getConsistencyEvaluation(targetId)
        if (!viewMounted || token !== consistencyLoadToken) return
        if (consistencyTask.value?.id === targetId) {
          setConsistencyTask(refreshed)
        }
      } catch (error) {
        if (
          viewMounted &&
          token === consistencyLoadToken &&
          consistencyTask.value?.id === targetId
        ) {
          ElMessage.error(
            apiErrorMessage(error, t, t('imageGeneration.consistency.errors.loadTask')),
          )
        }
      }
    },
    onError: (error) => {
      if (viewMounted && consistencyTask.value !== null) {
        ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.consistency.errors.loadTask')))
      }
    },
  },
)

const consistencyBannerPercentage = computed<number | null>(() => {
  const task = consistencyTask.value
  if (!task) return null
  const completed = Number(task.progress.completed_tracks ?? task.progress.completed ?? 0)
  const total = Number(task.progress.total_tracks ?? task.progress.total ?? task.tracks.length ?? 0)
  if (!Number.isFinite(total) || total <= 0) return null
  return Math.min(100, Math.round((completed * 100) / total))
})

const changeBookSource = () => {
  if (!evaluateBook.value) includePreviews.value = false
  consistencyReadiness.value = null
  setConsistencyTask(null)
  void loadConsistencyState(false)
}

const loadConsistencyState = async (followTask: boolean | Event = true) => {
  if (activeGenerationTab.value !== 'consistency') return
  const batchId = selectedBatchId.value
  const scriptTaskId = selectedTaskId.value
  const projectId = selectedProjectId.value
  consistencyLoadToken += 1
  const token = consistencyLoadToken
  if (batchId === null || scriptTaskId === null) {
    consistencyJob.stop()
    consistencyReadiness.value = null
    setConsistencyTask(null)
    return
  }
  consistencyLoading.value = true
  try {
    const [readiness, taskItems] = await Promise.all([
      getConsistencyReadiness(batchId, evaluateBook.value, includePreviews.value),
      listConsistencyEvaluations(batchId),
      projectId !== null
        ? jobsStore
            .fetchActiveJobs({ projectId, targetType: 'consistency_evaluation_task' })
            .catch(() => [])
        : Promise.resolve([]),
    ])
    if (token !== consistencyLoadToken) return
    const target =
      followTask === true
        ? taskItems.find((item) => item.id === queryId(route.query.evaluation_task_id))
        : undefined
    if (
      target &&
      (Boolean(target.whole_book) !== evaluateBook.value ||
        Boolean(target.include_previews) !== includePreviews.value)
    ) {
      evaluateBook.value = Boolean(target.whole_book)
      includePreviews.value = Boolean(target.include_previews)
      await loadConsistencyState()
      return
    }
    consistencyReadiness.value = readiness
    const matching = taskItems.filter(
      (item) =>
        Boolean(item.whole_book) === evaluateBook.value &&
        Boolean(item.include_previews) === includePreviews.value,
    )
    setConsistencyTask(
      target ??
        matching.sort(
          (left, right) => Date.parse(right.created_at) - Date.parse(left.created_at),
        )[0] ??
        null,
    )
  } catch (error) {
    if (isAbortError(error)) return
    if (token === consistencyLoadToken) {
      consistencyReadiness.value = null
      setConsistencyTask(null)
      ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.consistency.errors.load')))
    }
  } finally {
    if (token === consistencyLoadToken) consistencyLoading.value = false
  }
}

const loadBatches = async () => {
  const taskId = selectedTaskId.value
  const projectId = selectedProjectId.value
  const token = ++batchLoadToken
  if (taskId === null) {
    generationJob.stop()
    generationRunBaseline = null
    batches.value = []
    selectedBatchId.value = null
    clearConsistencyState()
    return
  }
  if (isOutsideDrawingScope(projectId, taskId)) {
    return
  }
  const previous = selectedBatchId.value
  try {
    const [items] = await Promise.all([
      listGenerationBatches(taskId),
      projectId !== null
        ? jobsStore.fetchActiveJobs({ projectId, targetType: 'generation_task' }).catch(() => [])
        : Promise.resolve([]),
    ])
    if (
      token !== batchLoadToken ||
      taskId !== selectedTaskId.value ||
      projectId !== selectedProjectId.value
    ) {
      return
    }
    batches.value = items
    const requested = queryId(route.query.batch_id)
    batchLocationUnavailable.value =
      requested !== null && !items.some((batch) => batch.id === requested)
    if (batchLocationUnavailable.value) pages.value = []
    const next = batchLocationUnavailable.value
      ? null
      : items.some((batch) => batch.id === requested)
        ? requested
        : batches.value.some((batch) => batch.id === previous)
          ? previous
          : (batches.value[0]?.id ?? null)
    selectedBatchId.value = next
    syncGenerationBaseline(items, next)
    syncContextQuery()
    for (const batch of items) {
      const activeJob = jobsStore.getActiveJobForTarget('generation_task', batch.id)
      syncGenerationActivity(batch, pages.value.length, activeJob?.id)
    }
    if (next === previous) await loadConsistencyState()
  } catch (error) {
    if (isAbortError(error) || token !== batchLoadToken) return
    generationRunBaseline = null
    batches.value = []
    selectedBatchId.value = null
    clearConsistencyState()
    ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.consistency.errors.loadBatches')))
  }
}

const refreshAll = async () => {
  loading.value = true
  try {
    await Promise.all([loadProjects(), loadWorkflows(), loadNegativePresets()])
    await loadTasks()
    await Promise.all([loadPages(), loadBatches()])
  } catch (error) {
    if (!isAbortError(error)) {
      ElMessage.error(t('imageGeneration.errors.loadFailed'))
    }
  } finally {
    loading.value = false
  }
}

const submitGenerationJob = async (
  action: 'generate' | 'continue',
  projectId: number,
  scriptTaskId: number,
  submit: () => Promise<{ job: BackgroundJob; task: GenerationTask }>,
) => {
  const failureKey =
    action === 'continue'
      ? 'imageGeneration.errors.continueFailed'
      : 'imageGeneration.errors.generateFailed'
  const token = batchLoadToken
  generationActionError.value = null
  submittingAction.value = action
  lastGenerationAction.value = action
  activeGenerationTab.value = 'results'
  try {
    const { job, task } = await submit()
    jobsStore.upsertJob(job)
    syncGenerationActivity(task, pages.value.length, job.id)
    if (
      !viewMounted ||
      token !== batchLoadToken ||
      projectId !== selectedProjectId.value ||
      scriptTaskId !== selectedTaskId.value
    ) {
      return
    }
    // 范围仅供本次提交，失败或返回时保留，成功入队后避免下次意外再次重画。
    if (action === 'generate') selectedPageIds.value = []
    batchLocationUnavailable.value = false
    selectedBatchId.value = task.id
    replaceBatch(task, { updateBaseline: true })
    syncContextQuery()
    generationJob.attach(job)
  } catch (error) {
    if (
      viewMounted &&
      projectId === selectedProjectId.value &&
      scriptTaskId === selectedTaskId.value
    ) {
      const code =
        error !== null &&
        typeof error === 'object' &&
        'code' in error &&
        typeof error.code === 'string'
          ? error.code
          : null
      const errorParams = extractApiErrorParams(error) ?? {}
      const assetId = typeof errorParams.asset_id === 'number' ? errorParams.asset_id : null
      const toolPresetId =
        typeof errorParams.tool_preset_id === 'number' ? errorParams.tool_preset_id : null
      const activeJobId =
        extractActiveJobConflict(error)?.jobId ??
        (typeof errorParams.active_job_id === 'number' ? errorParams.active_job_id : null)
      const message = apiErrorMessage(error, t, t(failureKey))
      if (code === 'image_generation.scope_changed') {
        await loadPages()
        if (projectId === selectedProjectId.value && scriptTaskId === selectedTaskId.value) {
          checkScope.value = true
        }
      }
      const shouldShowPersistentAlert =
        assetId !== null ||
        toolPresetId !== null ||
        activeJobId !== null ||
        (code !== null &&
          (code.startsWith('reference.') ||
            code.startsWith('workflow.') ||
            code.startsWith('image_spec.') ||
            code.startsWith('image_generation.workflow_') ||
            code === 'job.already_active'))
      if (shouldShowPersistentAlert) {
        generationActionError.value = {
          message,
          code,
          assetId,
          toolPresetId,
          activeJobId,
        }
      }
      ElMessage.error(message)
    }
  } finally {
    submittingAction.value = null
  }
}

// 单页与批量使用相同的预览修订，防止另一个窗口换页或重画后按旧范围提交。
const expectedScope = (items: ImageGenerationPage[]) =>
  Object.fromEntries(items.map((page) => [page.page_id, page.scope_revision]))

const generateBatch = async () => {
  if (targetPages.value.some((page) => !pageSpecificationReady(page))) {
    ElMessage.warning(t('imageGeneration.errors.prepareFirst'))
    return
  }
  if (!canGenerate.value || selectedTaskId.value === null) {
    ElMessage.warning(t('imageGeneration.errors.selectTaskAndWorkflow'))
    return
  }
  if (selectedProjectId.value === null) return
  const projectId = selectedProjectId.value
  const scriptTaskId = selectedTaskId.value
  const pageIds = targetPages.value.map((page) => page.page_id)
  const payload = {
    ...streamPayload(),
    page_ids: pageIds,
    expected_scope: expectedScope(targetPages.value),
  }
  await submitGenerationJob('generate', projectId, scriptTaskId, () =>
    generateImagesForScript(scriptTaskId, payload),
  )
}

const continueBatch = async () => {
  const batch = selectedBatch.value
  if (batch === null || batch.tool_preset_id === null) {
    ElMessage.warning(t('imageGeneration.errors.selectTaskAndWorkflow'))
    return
  }
  if (!batchCanContinue.value) {
    ElMessage.info(t('imageGeneration.messages.noPagesToContinue'))
    return
  }
  if (!canContinueGeneration.value) {
    return
  }
  const batchWorkflow = workflows.value.find((workflow) => workflow.id === batch.tool_preset_id)
  // 续跑由后端校验冻结的绑定；当前工具改动不能否决历史批次的原始输入。
  if (batchWorkflow === undefined) {
    ElMessage.warning(t('imageGeneration.errors.selectWorkflow'))
    return
  }
  if (batch.script_id === null) return
  recoveryFallbackStatuses.set(batch.id, batch.status)
  const payload = continuationPayload(batch)
  await submitGenerationJob('continue', batch.project_id, batch.script_id, () =>
    continueImagesForBatch(batch.id, payload),
  )
}

const evaluateConsistency = async () => {
  const batchId = selectedBatchId.value
  const projectId = selectedProjectId.value
  const token = consistencyLoadToken
  if (batchId === null || !canEvaluateConsistency.value) {
    ElMessage.warning(t('imageGeneration.consistency.errors.notReady'))
    return
  }
  consistencySubmitting.value = true
  try {
    const { job, task } = await createConsistencyEvaluation(
      batchId,
      evaluateBook.value,
      includePreviews.value,
      consistencyReadiness.value?.source_hash,
    )
    if (job !== null) {
      jobsStore.upsertJob(job)
    }
    if (
      projectId !== selectedProjectId.value ||
      batchId !== selectedBatchId.value ||
      token !== consistencyLoadToken
    ) {
      activityCenter.upsertActivity({
        id: `consistency-${task.id}`,
        kind: 'consistencyEvaluation',
        label: `#${task.id}`,
        status: normalizeActivityStatus(task.status),
        progress: null,
        route: `/image-generation?project_id=${projectId}&script_id=${task.script_id}&batch_id=${batchId}&evaluation_task_id=${task.id}&tab=consistency`,
        projectId,
        jobId: job?.id,
        scriptId: task.script_id,
        batchId,
        evaluationTaskId: task.id,
        updatedAt: task.updated_at,
      })
      return
    }
    setConsistencyTask(task)
    if (job !== null) {
      consistencyJob.attach(job)
    }
    ElMessage.success(t('imageGeneration.consistency.messages.started'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.consistency.errors.start')))
  } finally {
    consistencySubmitting.value = false
  }
}

const suspendConsistencyEvaluation = async () => {
  const task = consistencyTask.value
  if (task === null || !consistencyRunning.value || consistencySuspending.value) return
  const token = consistencyLoadToken
  consistencySuspending.value = true
  try {
    const updatedJob = await consistencyJob.suspend()
    if (updatedJob && updatedJob.status === 'suspended') {
      const refreshed = await getConsistencyEvaluation(task.id)
      if (viewMounted && token === consistencyLoadToken && consistencyTask.value?.id === task.id) {
        setConsistencyTask(refreshed)
      }
    }
    if (viewMounted) {
      ElMessage.info(t('imageGeneration.consistency.messages.suspended'))
    }
  } catch (error) {
    if (viewMounted) {
      ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.consistency.errors.suspend')))
    }
  } finally {
    consistencySuspending.value = false
  }
}

/** 整套采用会批量覆写多页终稿，执行前必须经过明确告知影响页数的二次确认，且禁止并发重入。 */
const adoptTrack = async (track: ConsistencyTrack) => {
  if (
    adoptingTrackId.value !== null ||
    adoptConfirming.value ||
    !['passed', 'failed'].includes(track.status) ||
    consistencyTask.value?.status !== 'succeeded'
  ) {
    return
  }
  const projectId = selectedProjectId.value
  const scriptTaskId = selectedTaskId.value
  const evaluationId = consistencyTask.value.id
  const affectedCount = countTrackAdoptedPages(track)
  adoptConfirming.value = true
  try {
    await ElMessageBox.confirm(
      evaluateBook.value
        ? t('workbench.adoptBook', { numbers: previewPages.value.join('、') })
        : t(
            'imageGeneration.consistency.adoptConfirm',
            { candidate: track.candidate_index, count: affectedCount },
            affectedCount,
          ),
      t('imageGeneration.consistency.adoptConfirmTitle'),
      {
        type: 'warning',
        confirmButtonText: t('imageGeneration.consistency.adoptTrack'),
        cancelButtonText: t('projects.cancel'),
      },
    )
  } catch (error) {
    if (error === 'cancel' || error === 'close') return
    return
  } finally {
    adoptConfirming.value = false
  }
  if (
    projectId !== selectedProjectId.value ||
    scriptTaskId !== selectedTaskId.value ||
    evaluationId !== consistencyTask.value?.id
  ) {
    return
  }
  adoptingTrackId.value = track.id
  try {
    const adopted = await adoptConsistencyTrack(track.id)
    if (
      projectId !== selectedProjectId.value ||
      scriptTaskId !== selectedTaskId.value ||
      evaluationId !== consistencyTask.value?.id
    ) {
      return
    }
    if (consistencyTask.value !== null) {
      const index = consistencyTask.value.tracks.findIndex((item) => item.id === adopted.id)
      if (index >= 0) consistencyTask.value.tracks.splice(index, 1, adopted)
    }
    await loadPages()
    await loadConsistencyState(false)
    ElMessage.success(
      t('imageGeneration.consistency.messages.adopted', {
        candidate: track.candidate_index,
      }),
    )
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.consistency.errors.adopt')))
  } finally {
    adoptingTrackId.value = null
  }
}

const generatePage = async (page: ImageGenerationPage) => {
  if (!pageSpecificationReady(page)) {
    ElMessage.warning(t('imageGeneration.errors.prepareFirst'))
    return
  }
  if (generationRunning.value) {
    return
  }
  if (selectedWorkflowId.value === null) {
    ElMessage.warning(t('imageGeneration.errors.selectWorkflow'))
    return
  }
  if (selectedProjectId.value === null || selectedTaskId.value === null) return
  const projectId = selectedProjectId.value
  const scriptTaskId = selectedTaskId.value
  const payload = { ...streamPayload(), expected_scope: expectedScope([page]) }
  await submitGenerationJob('generate', projectId, scriptTaskId, () =>
    generateImagesForPage(page.page_id, payload),
  )
}

const suspendGeneration = async () => {
  const batch = selectedBatch.value
  if (batch === null || !generationBatchActive.value) {
    ElMessage.warning(t('imageGeneration.errors.noCurrentTask'))
    return
  }
  const projectId = selectedProjectId.value
  const scriptTaskId = selectedTaskId.value
  const token = batchLoadToken
  suspending.value = true
  try {
    if (!generationJob.job.value && projectId !== null) {
      await jobsStore.fetchActiveJobs({ projectId, targetType: 'generation_task' }).catch(() => [])
    }
    const updatedJob = await generationJob.suspend()
    if (updatedJob === null) {
      if (
        viewMounted &&
        projectId === selectedProjectId.value &&
        scriptTaskId === selectedTaskId.value
      ) {
        ElMessage.warning(t('imageGeneration.errors.noCurrentTask'))
      }
      return
    }
    if (updatedJob.status === 'suspended') {
      const refreshed = await getGenerationBatch(batch.id)
      syncGenerationActivity(refreshed, pages.value.length, updatedJob.id)
      if (viewMounted && token === batchLoadToken && selectedBatchId.value === batch.id) {
        replaceBatch(refreshed, { updateBaseline: true })
        if (lastNotifiedTerminalJobId !== updatedJob.id) {
          lastNotifiedTerminalJobId = updatedJob.id
          ElMessage.info(t('imageGeneration.messages.suspended'))
        }
      }
      return
    }
    if (
      viewMounted &&
      projectId === selectedProjectId.value &&
      scriptTaskId === selectedTaskId.value
    ) {
      ElMessage.info(t('imageGeneration.messages.suspendRequested'))
    }
  } catch (error) {
    if (viewMounted) {
      ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.errors.suspendFailed')))
    }
  } finally {
    suspending.value = false
  }
}

const lastChoice = ref<{
  pageId: number
  pageNo: number
  expected_revision: number
  expected_image_id: number
  previous_image_id: number | null
  previous_under_review: boolean
} | null>(null)
const undoSelection = async () => {
  const choice = lastChoice.value
  const scriptId = selectedTaskId.value
  if (!choice || selectingImageId.value !== null) return
  selectingImageId.value = choice.expected_image_id
  const { pageId, expected_image_id, previous_image_id, previous_under_review } = choice
  try {
    await restoreImageSelection(pageId, {
      expected_revision: choice.expected_revision,
      expected_image_id,
      previous_image_id,
      previous_under_review,
    })
    if (scriptId === selectedTaskId.value) {
      lastChoice.value = null
      await loadPages()
    }
  } catch (error) {
    if (scriptId === selectedTaskId.value) {
      ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.errors.selectImageFailed')))
      await loadPages()
    }
  } finally {
    selectingImageId.value = null
  }
}
const selectFinalImage = async (page: ImageGenerationPage, image: GeneratedImage) => {
  if (selectingImageId.value !== null || page.selected_image_id === image.id) return false
  const projectId = selectedProjectId.value
  const scriptTaskId = selectedTaskId.value
  selectingImageId.value = image.id
  try {
    const nextPage = await selectGeneratedImage(page.page_id, image.id, {
      expectedRevision: page.selection_revision,
      promptType: selectedWorkflow.value?.prompt_type,
    })
    if (
      !viewMounted ||
      projectId !== selectedProjectId.value ||
      scriptTaskId !== selectedTaskId.value
    ) {
      return false
    }
    const index = pages.value.findIndex((item) => item.page_id === nextPage.page_id)
    if (index >= 0) {
      pages.value.splice(index, 1, nextPage)
    }
    activePreviewImageIdByPage[page.page_id] = image.id
    lastChoice.value = {
      pageId: page.page_id,
      pageNo: page.page_no,
      expected_revision: nextPage.selection_revision,
      expected_image_id: image.id,
      previous_image_id: page.selected_image_id ?? page.review_image_id ?? null,
      previous_under_review: Boolean(page.review_image_id),
    }
    ElMessage.success(t('imageGeneration.messages.imageSelected'))
    return true
  } catch {
    if (
      viewMounted &&
      projectId === selectedProjectId.value &&
      scriptTaskId === selectedTaskId.value
    ) {
      ElMessage.error(t('imageGeneration.errors.selectImageFailed'))
    }
    return false
  } finally {
    selectingImageId.value = null
  }
}

/** 保存成功后才前进；关闭重开或切换上下文时，旧请求不得移动新弹窗。 */
const confirmQuickImage = async (imageId: number) => {
  const page = quickPage.value
  const image = page?.images.find((item) => item.id === imageId)
  if (!quickDialog.value || loadingPages.value || targetUnavailable.value || !page || !image) return
  const session = quickSession
  const succeeded = await selectFinalImage(page, image)
  if (
    !succeeded ||
    !quickDialog.value ||
    session !== quickSession ||
    quickPageId.value !== page.page_id
  ) {
    return
  }
  const index = quickPages.value.findIndex((item) => item.page_id === page.page_id)
  // 优先跳过无候选空页直达下一张有候选图的页；若后方均为无候选空页，则视当前已选完。
  const nextWithCandidates =
    index >= 0
      ? quickPages.value.slice(index + 1).find((item) => item.images.length > 0)
      : undefined
  if (nextWithCandidates) changeQuickPage(nextWithCandidates.page_id)
  else quickReachedEnd.value = true
}

const openProvenance = async (image: GeneratedImage) => {
  if (image.generation_run_id === null) return
  provenanceVisible.value = true
  provenanceLoading.value = true
  generationRun.value = null
  try {
    generationRun.value = await getGenerationRun(image.generation_run_id)
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.errors.loadProvenanceFailed')))
  } finally {
    provenanceLoading.value = false
  }
}

const promotionRoles = computed(
  () =>
    promotionCatalog.value.find((item) => item.entity_type === promoteForm.entity_type)?.roles ??
    [],
)
const promotionOwners = computed(() => {
  if (promoteForm.entity_type === 'character') {
    return promotionCharacters.value.map((item) => ({ id: item.id, name: item.name }))
  }
  if (promoteForm.entity_type === 'scene') {
    return promotionScenes.value.map((item) => ({ id: item.id, name: item.name }))
  }
  return promotionProps.value.map((item) => ({ id: item.id, name: item.name }))
})
const filteredPromotionOutfits = computed(() =>
  promotionOutfits.value.filter((item) => item.character_id === promoteForm.character_id),
)
watch(
  () => promoteForm.entity_type,
  () => {
    promoteForm.character_id = null
    promoteForm.scene_id = null
    promoteForm.prop_id = null
    promoteForm.outfit_variant_id = null
    promoteForm.role = promotionRoles.value[0]?.role ?? 'identity_face'
  },
)

const openPromote = async (image: GeneratedImage) => {
  const projectId = selectedProjectId.value
  if (projectId === null) return
  promotionProjectId.value = projectId
  promoteImage.value = image
  promoteForm.entity_type = 'character'
  promoteForm.character_id = null
  promoteForm.scene_id = null
  promoteForm.prop_id = null
  promoteForm.outfit_variant_id = null
  promoteForm.role = 'identity_face'
  promoteForm.approve = false
  promoteVisible.value = true
  promotionCharacters.value = []
  promotionScenes.value = []
  promotionProps.value = []
  try {
    const [characters, scenes, propsList, catalog, outfits] = await Promise.all([
      listProjectReferenceCharacters(projectId),
      listProjectScenes(projectId),
      listProjectProps(projectId),
      listReferenceCategories(),
      listOutfits(projectId),
    ])
    if (projectId !== selectedProjectId.value || image !== promoteImage.value) return
    promotionCharacters.value = characters
    promotionScenes.value = scenes
    promotionProps.value = propsList
    promotionCatalog.value = catalog
    promotionOutfits.value = outfits
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.errors.promoteFailed')))
  }
}

const syncGenerationActivity = (batch: GenerationTask, pageCount: number, jobId?: number) => {
  const total = Math.max(1, batch.progress ? batch.batch_size : pageCount)
  const completed =
    batch.status === 'succeeded'
      ? total
      : (batch.progress?.completed_candidates ??
        (selectedBatchId.value === batch.id ? generatedPageCount.value : 0))
  activityCenter.upsertActivity({
    id: `image-generation-${batch.id}`,
    kind: 'imageGeneration',
    label: batchLabel(batch),
    status: normalizeActivityStatus(batch.status),
    progress: batch.status === 'running' && completed === 0 ? null : (completed / total) * 100,
    route: `/image-generation?project_id=${batch.project_id}&script_id=${batch.script_id ?? ''}&batch_id=${batch.id}&tab=results`,
    projectId: batch.project_id,
    jobId:
      jobId ??
      (generationJob.job.value?.target_id === batch.id ? generationJob.job.value.id : undefined),
    scriptId: batch.script_id ?? undefined,
    batchId: batch.id,
    updatedAt: batch.updated_at,
  })
}

const syncConsistencyActivity = () => {
  const task = consistencyTask.value
  if (!task) return
  const projectId =
    batches.value.find((item) => item.id === task.batch_task_id)?.project_id ??
    selectedProjectId.value
  const completed = Number(task.progress.completed_tracks ?? task.progress.completed ?? 0)
  const total = Number(task.progress.total_tracks ?? task.progress.total ?? task.tracks.length ?? 0)
  const scriptTitle =
    tasks.value.find((item) => item.id === task.script_id)?.title ||
    tasks.value.find((item) => item.id === selectedTaskId.value)?.title ||
    `#${task.id}`
  activityCenter.upsertActivity({
    id: `consistency-${task.id}`,
    kind: 'consistencyEvaluation',
    label: `${scriptTitle} · ${completed}/${total}`,
    status: normalizeActivityStatus(task.status),
    progress: total > 0 ? (completed / total) * 100 : null,
    route: `/image-generation?project_id=${projectId}&script_id=${task.script_id}&batch_id=${task.batch_task_id}&evaluation_task_id=${task.id}&tab=consistency`,
    projectId,
    jobId: consistencyJob.job.value?.id,
    scriptId: task.script_id,
    batchId: task.batch_task_id,
    evaluationTaskId: task.id,
    updatedAt: task.updated_at,
  })
}

const hasPromoteOwner = computed(() => {
  if (promoteForm.entity_type === 'character') return promoteForm.character_id !== null
  if (promoteForm.entity_type === 'scene') return promoteForm.scene_id !== null
  return promoteForm.prop_id !== null
})

const savePromotion = async () => {
  const image = promoteImage.value
  if (
    image === null ||
    promotionProjectId.value !== selectedProjectId.value ||
    !hasPromoteOwner.value
  ) {
    ElMessage.warning(t('imageGeneration.errors.promoteOwnerRequired'))
    return
  }
  promoting.value = true
  try {
    await promoteGeneratedImage(image.id, {
      entity_type: promoteForm.entity_type,
      character_id: promoteForm.entity_type === 'character' ? promoteForm.character_id : null,
      scene_id: promoteForm.entity_type === 'scene' ? promoteForm.scene_id : null,
      prop_id: promoteForm.entity_type === 'prop' ? promoteForm.prop_id : null,
      outfit_variant_id:
        promoteForm.entity_type === 'character' ? promoteForm.outfit_variant_id : null,
      role: promoteForm.role,
      approve: promoteForm.approve,
    })
    promoteVisible.value = false
    if (selectedBatchId.value !== null) void loadConsistencyState()
    ElMessage.success(t('imageGeneration.messages.promoted'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.errors.promoteFailed')))
  } finally {
    promoting.value = false
  }
}

const syncContextQuery = () => {
  if (route.path !== '/image-generation' || restoringProject) return
  const query = {
    ...route.query,
    project_id: selectedProjectId.value?.toString(),
    script_id: taskLocationUnavailable.value
      ? route.query.script_id
      : selectedTaskId.value?.toString(),
    batch_id:
      targetUnavailable.value && selectedBatchId.value === null
        ? route.query.batch_id
        : selectedBatchId.value?.toString(),
    tab: activeGenerationTab.value,
  }
  if (Object.entries(query).some(([key, value]) => route.query[key] !== value)) {
    void router.replace({ query })
  }
}

const applyRouteContext = () => {
  if (route.query.tab === 'tools') {
    void router.replace({ path: '/settings', query: { tab: 'image-tools' } })
    return
  }
  if (route.path !== '/image-generation') return
  const projectId = queryId(route.query.project_id)
  if (projectId !== null && projectId !== selectedProjectId.value) {
    selectedProjectId.value = projectId
    return
  }
  const taskId = queryId(route.query.script_id)
  if (taskId !== null && !loadingTasks.value && !tasks.value.some((item) => item.id === taskId)) {
    taskLocationUnavailable.value = true
    if (selectedProjectId.value !== null) {
      projectContext.clearLastScriptId?.(selectedProjectId.value)
    }
    selectedTaskId.value = null
    pages.value = []
    return
  }
  if (
    taskId !== null &&
    tasks.value.some((item) => item.id === taskId) &&
    taskId !== selectedTaskId.value
  ) {
    taskLocationUnavailable.value = false
    selectedTaskId.value = taskId
    return
  }
  const batchId = queryId(route.query.batch_id)
  if (
    batchId !== null &&
    selectedTaskId.value !== null &&
    !batches.value.some((item) => item.id === batchId)
  ) {
    batchLocationUnavailable.value = true
    selectedBatchId.value = null
    pages.value = []
    return
  }
  if (batchId !== null && batches.value.some((item) => item.id === batchId)) {
    batchLocationUnavailable.value = false
    if (batchId !== selectedBatchId.value) selectedBatchId.value = batchId
  }
  if (['generate', 'consistency', 'results'].includes(String(route.query.tab))) {
    activeGenerationTab.value = route.query.tab === 'consistency' ? 'consistency' : 'results'
  }
}

watch([selectedProjectId, selectedTaskId, selectedBatchId], closeQuickPicker, { flush: 'sync' })

watch(selectedProjectId, () => {
  generationActionError.value = null
  pageRangeStart.value = null
  pageRangeEnd.value = null
  pageRangePopoverVisible.value = false
  stripPreviewVisible.value = false
  restoringProject = true
  taskLocationUnavailable.value = false
  batchLocationUnavailable.value = false
  ++pageLoadToken
  ++batchLoadToken
  generationJob.stop()
  generationRunBaseline = null
  recoveryFallbackStatuses.clear()
  timelineTimestamps.clear()
  tasks.value = []
  pages.value = []
  batches.value = []
  selectedBatchId.value = null
  if (queryId(route.query.project_id) !== selectedProjectId.value) {
    void router.replace({
      query: {
        ...route.query,
        project_id: selectedProjectId.value?.toString(),
        script_id: undefined,
        batch_id: undefined,
        evaluation_task_id: undefined,
      },
    })
  }
  clearConsistencyState()
  if (isOutsideDrawingScope(selectedProjectId.value)) {
    restoringProject = false
    return
  }
  void loadTasks()
})

watch(selectedTaskId, () => {
  evaluateBook.value = false
  includePreviews.value = false
  lastChoice.value = null
  generationActionError.value = null
  checkScope.value = false
  pageStatusFilter.value = 'all'
  try {
    pageSearch.value = selectedTaskId.value
      ? (localStorage.getItem('comaic-image-page-search:' + route.query.drawing_version_id) ?? '')
      : ''
  } catch {
    pageSearch.value = ''
  }
  selectedPageIds.value = []
  pageRangeStart.value = null
  pageRangeEnd.value = null
  pageRangePopoverVisible.value = false
  stripPreviewVisible.value = false
  if (selectedTaskId.value !== null && queryId(route.query.script_id) !== selectedTaskId.value) {
    taskLocationUnavailable.value = false
  }
  if (
    selectedProjectId.value !== null &&
    selectedTaskId.value !== null &&
    tasks.value.some((item) => item.id === selectedTaskId.value)
  ) {
    projectContext.setLastScriptId?.(selectedProjectId.value, selectedTaskId.value)
  }
  batchLocationUnavailable.value = false
  ++pageLoadToken
  ++batchLoadToken
  generationJob.stop()
  generationRunBaseline = null
  recoveryFallbackStatuses.clear()
  timelineTimestamps.clear()
  pages.value = []
  batches.value = []
  selectedBatchId.value =
    queryId(route.query.script_id) === selectedTaskId.value ? queryId(route.query.batch_id) : null
  syncContextQuery()
  clearConsistencyState()
  void Promise.all([loadPages(), loadBatches()])
})

// 深链先恢复 ID，批次对象随后才返回；只读切换历史批次时绝不静默覆盖用户当前选中的出图工具与候选数。
watch([selectedBatchId, () => selectedBatch.value?.id ?? null], () => {
  if (selectedBatchId.value !== null && queryId(route.query.batch_id) !== selectedBatchId.value) {
    batchLocationUnavailable.value = false
  }
  syncGenerationBaseline(batches.value, selectedBatchId.value)
  syncContextQuery()
  if (selectedBatchId.value !== null) void loadPages()
  void loadConsistencyState()
})

watch(selectedWorkflowId, () => {
  generationActionError.value = null
  syncDimensionsFromWorkflowDefault()
  syncNegativePromptFromPreset(false)
  if (negativePromptFormatMismatch.value) {
    negativePanelExpanded.value = true
  }
  void loadPages()
})

watch(activeGenerationTab, (tab) => {
  batchSelectPopoverVisible.value = false
  if (route.query.tab !== tab) syncContextQuery()
  if (tab === 'consistency') void loadConsistencyState()
})

watch(
  () => route.query.evaluation_task_id,
  () => {
    void loadConsistencyState()
  },
)

watch(() => route.query, applyRouteContext, { deep: true })

watch([pageSearch, pageStatusFilter], () => {
  pageTablePage.value = 1
  try {
    if (selectedTaskId.value)
      localStorage.setItem(
        'comaic-image-page-search:' + route.query.drawing_version_id,
        pageSearch.value,
      )
  } catch {
    // 忽略禁用本地存储时的写入失败。
  }
})

// 50 页批次分页后切换到较短批次或增大每页数量，不能停留在不存在的页码。
watch([() => filteredPages.value.length, pageTablePageSize], () => {
  pageTablePage.value = Math.min(
    pageTablePage.value,
    Math.max(1, Math.ceil(filteredPages.value.length / pageTablePageSize.value)),
  )
})

watch([selectedBatch, generatedPageCount], () => {
  if (selectedBatch.value) syncGenerationActivity(selectedBatch.value, pages.value.length)
})
watch(consistencyTask, syncConsistencyActivity, { deep: true })

onMounted(async () => {
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    narrowMediaQuery = window.matchMedia('(max-width: 767.98px)')
    updateNarrowState()
    narrowMediaQuery.addEventListener?.('change', updateNarrowState)
  }
  const requestedProject = queryId(route.query.project_id)
  if (requestedProject !== null) selectedProjectId.value = requestedProject
  await refreshAll()
  applyRouteContext()
  if (typeof window !== 'undefined') {
    window.addEventListener('focus', refreshOnFocus)
    window.addEventListener('keydown', handleGenerationEscape)
  }
})

onBeforeUnmount(() => {
  viewMounted = false
  closeQuickPicker()
  narrowMediaQuery?.removeEventListener?.('change', updateNarrowState)
  narrowMediaQuery = null
  if (typeof window !== 'undefined') {
    window.removeEventListener('focus', refreshOnFocus)
    window.removeEventListener('keydown', handleGenerationEscape)
  }
  ++projectLoadToken
  ++pageLoadToken
  ++batchLoadToken
  consistencyLoadToken += 1
  generationJob.stop()
  consistencyJob.stop()
})

const checkScope = ref(false)
const showParams = ref(false)

const openStartGenerationScope = () => {
  if (selectedPageIds.value.length === 0) {
    selectMissing()
  }
  checkScope.value = true
}

const openScopeForPage = (page: ImageGenerationPage) => {
  selectedPageIds.value = [page.page_id]
  checkScope.value = true
}

const handleQuickRegenerate = (pageId: number) => {
  const page = pages.value.find((item) => item.page_id === pageId)
  if (!page) return
  closeQuickPicker()
  openScopeForPage(page)
}

const openPageScriptDrawer = (page: ImageGenerationPage) => {
  scriptDrawerPage.value = page
  scriptDrawerVisible.value = true
}

function submitScope() {
  if (!canGenerate.value) return
  checkScope.value = false
  if (targetPages.value.length === 1) void generatePage(targetPages.value[0]!)
  else void generateBatch()
}

const handleGenerationEscape = (event: KeyboardEvent) => {
  if (event.key !== 'Escape') return
  batchSelectPopoverVisible.value = false
  pageRangePopoverVisible.value = false
}

const pageCardStatus = (
  page: ImageGenerationPage,
): { label: string; tone: 'final' | 'verify' | 'pending' | 'warn' | 'muted' } => {
  if (page.review_image_id) return { label: t('workbench.verify'), tone: 'verify' }
  if (page.selected_image_id) return { label: t('workbench.final'), tone: 'final' }
  if (page.images.length > 0) return { label: t('workbench.pending'), tone: 'pending' }
  if (page.spec_stale) return { label: t('workbench.outdated'), tone: 'warn' }
  if (!page.latest_spec_id) return { label: t('workbench.noPrompt'), tone: 'warn' }
  return { label: t('imageGeneration.pages.filters.undrawn'), tone: 'muted' }
}

const pageFolioTone = (
  page: ImageGenerationPage,
): 'default' | 'success' | 'warning' => {
  if (page.selected_image_id) return 'success'
  if (page.spec_stale || !page.latest_spec_id || page.spec_warnings.length > 0) return 'warning'
  return 'default'
}
</script>

<template>
  <section v-loading="loading" class="image-generation-page">
    <el-alert
      v-if="targetUnavailable"
      type="warning"
      :closable="false"
      :title="t('activityCenter.targetUnavailable')"
    />

    <WorkspaceContextBar :aria-label="t('imageGeneration.title')">
      <el-select
        v-model="selectedTaskId"
        class="context-select context-select--task"
        :loading="loadingTasks"
        :placeholder="t('imageGeneration.generation.scriptTask')"
        :aria-label="t('imageGeneration.generation.scriptTask')"
        filterable
      >
        <el-option v-for="task in tasks" :key="task.id" :label="taskLabel(task)" :value="task.id" />
      </el-select>

      <DrawingVersionSelector />

      <template #actions>
        <el-button
          v-if="workflows.length && selectedTaskId !== null && !targetUnavailable"
          size="small"
          :type="showParams ? 'primary' : undefined"
          plain
          :icon="Setting"
          class="params-summary-btn"
          :aria-expanded="showParams"
          :title="paramsSummaryText"
          @click="showParams = !showParams"
        >
          <span>{{ t('imageGeneration.actions.generationSettings') }}</span>
          <span class="params-summary-btn__meta tabular">{{ paramsSummaryText }}</span>
        </el-button>
        <el-button
          size="small"
          :icon="Reading"
          :disabled="!canOpenStripPreview"
          @click="stripPreviewVisible = true"
        >
          {{ t('imageGeneration.actions.stripPreview') }}
        </el-button>
        <el-button
          size="small"
          class="ai-gradient-button"
          type="primary"
          :icon="Picture"
          :loading="visibleGenerationRunning && generating"
          :disabled="generationRunning || !pages.length"
          :title="generateDisabledHint"
          @click="openStartGenerationScope"
        >
          {{
            selectedPageIds.length > 0
              ? t(
                  'imageGeneration.actions.generateSelected',
                  { count: selectedPageIds.length },
                  selectedPageIds.length,
                )
              : t('imageGeneration.actions.startGeneration')
          }}
        </el-button>
        <el-button
          v-if="batchCanContinue"
          size="small"
          type="primary"
          plain
          :icon="Picture"
          :loading="visibleGenerationRunning && continuing"
          :disabled="!canContinueGeneration"
          @click="continueBatch"
        >
          {{ t('imageGeneration.actions.continue') }}
        </el-button>
        <el-button
          v-if="generationBatchActive"
          size="small"
          type="warning"
          :icon="VideoPause"
          :loading="suspending"
          :disabled="suspending"
          @click="suspendGeneration"
        >
          {{ t('imageGeneration.actions.suspend') }}
        </el-button>
      </template>
      <StageStatusStrip v-if="selectedProjectId" :items="stageStatusItems" />
    </WorkspaceContextBar>

    <EmptyGuidance
      v-if="projects.length === 0 || selectedProjectId === null"
      kind="missing-project"
      @action="projectManagerVisible = true"
    />

    <template v-else>
      <el-dialog
        v-model="checkScope"
        :title="t('workbench.checkScope')"
        width="min(460px, 94vw)"
        class="scope-confirm-dialog"
        append-to-body
      >
        <div class="scope-confirm">
          <div class="scope-confirm__summary">
            <div class="scope-confirm__headline">
              <span class="scope-confirm__mode">
                {{ t(selectedPageIds.length ? 'workbench.selectedPages' : 'workbench.currentMatch') }}
              </span>
              <strong class="scope-confirm__count tabular">
                {{
                  t('workbench.count', {
                    n: targetPages.length,
                    k: normalizedCandidatesPerPage,
                    total: targetPages.length * normalizedCandidatesPerPage,
                  })
                }}
              </strong>
            </div>
            <p class="scope-confirm__spec tabular">
              {{ selectedWorkflow?.name }} · {{ generationForm.width }} × {{ generationForm.height }}
            </p>
          </div>

          <div v-if="!targetPages.length" class="scope-confirm__alert scope-confirm__alert--warning">
            <el-icon :size="14" aria-hidden="true"><Warning /></el-icon>
            <span>{{ t('workbench.emptyScope') }}</span>
          </div>

          <div v-if="hiddenSelections" class="scope-confirm__alert scope-confirm__alert--warning">
            <el-icon :size="14" aria-hidden="true"><Warning /></el-icon>
            <span>{{ t('workbench.hiddenSelected', { n: hiddenSelections }) }}</span>
          </div>

          <div
            v-if="targetPages.some((p) => !pageSpecificationReady(p))"
            class="scope-confirm__alert scope-confirm__alert--danger"
          >
            <el-icon :size="14" aria-hidden="true"><Warning /></el-icon>
            <span>{{ t('workbench.checkSpec') }}</span>
          </div>

          <p class="scope-confirm__note tabular">
            <el-icon :size="14" aria-hidden="true"><InfoFilled /></el-icon>
            <span>
              {{
                t('workbench.existing', {
                  drawn: targetPages.filter((p) => p.images.length).length,
                  chosen: targetPages.filter((p) => p.selected_image_id).length,
                })
              }}
            </span>
          </p>
        </div>

        <template #footer>
          <el-button @click="checkScope = false">{{ t('workbench.back') }}</el-button>
          <el-button type="primary" :disabled="!canGenerate" @click="submitScope">
            {{ t('workbench.submitPages', { n: targetPages.length }) }}
          </el-button>
        </template>
      </el-dialog>

      <EmptyGuidance v-if="!loading && workflows.length === 0" kind="missing-image-tool" compact />

      <EmptyGuidance
        v-else-if="!loading && !loadingTasks && tasks.length === 0 && !taskLocationUnavailable"
        kind="missing-script"
      />

      <div
        v-if="workflows.length && selectedTaskId !== null && !targetUnavailable && showParams"
        class="workspace-params"
      >
        <section
          v-if="workflows.length > 0 && selectedTaskId !== null && !targetUnavailable"
          class="sheet generation-param-bar"
          :aria-label="t('imageGeneration.generation.title')"
        >
          <div class="generation-param-bar__item generation-param-bar__item--tool">
            <el-select
              v-model="selectedWorkflowId"
              size="small"
              filterable
              :placeholder="t('imageGeneration.generation.workflow')"
              :aria-label="t('imageGeneration.generation.workflow')"
            >
              <el-option
                v-for="workflow in workflows"
                :key="workflow.id"
                :label="workflowOptionLabel(workflow)"
                :value="workflow.id"
              >
                <div class="generation-tool-option">
                  <span class="generation-tool-option__name">{{ workflow.name }}</span>
                  <el-tag size="small" effect="plain" class="generation-tool-option__tag">
                    {{ promptTypeLabel(workflow.prompt_type) }}
                  </el-tag>
                </div>
              </el-option>
            </el-select>
          </div>

          <div class="generation-param-bar__item">
            <span class="generation-param-bar__label">
              {{ t('imageGeneration.generation.candidates') }}
            </span>
            <el-input-number
              v-model="generationForm.candidates_per_page"
              size="small"
              class="generation-param-bar__num tabular"
              :min="1"
              :max="4"
              :value-on-clear="1"
              :disabled="generationRunning"
              :aria-label="t('imageGeneration.generation.candidates')"
            />
          </div>

          <div class="generation-param-bar__item generation-param-bar__dims">
            <span class="generation-param-bar__label">
              {{ t('imageGeneration.paramBar.dimensions') }}
            </span>
            <el-input-number
              v-model="generationForm.width"
              size="small"
              class="generation-param-bar__dim tabular"
              :min="MIN_RENDER_DIMENSION"
              :max="MAX_RENDER_DIMENSION"
              :step="RENDER_DIMENSION_STEP"
              :value-on-clear="1024"
              step-strictly
              :controls="false"
              :disabled="generationRunning || !selectedWorkflowSupportsSize"
              :aria-label="t('imageGeneration.paramBar.widthLabel')"
            />
            <span class="generation-param-bar__times" aria-hidden="true">×</span>
            <el-input-number
              v-model="generationForm.height"
              size="small"
              class="generation-param-bar__dim tabular"
              :min="MIN_RENDER_DIMENSION"
              :max="MAX_RENDER_DIMENSION"
              :step="RENDER_DIMENSION_STEP"
              :value-on-clear="1536"
              step-strictly
              :controls="false"
              :disabled="generationRunning || !selectedWorkflowSupportsSize"
              :aria-label="t('imageGeneration.paramBar.heightLabel')"
            />
            <el-button
              size="small"
              plain
              class="generation-param-bar__swap"
              :icon="Switch"
              :disabled="generationRunning || !selectedWorkflowSupportsSize"
              :title="t('imageGeneration.paramBar.swapDimensions')"
              :aria-label="t('imageGeneration.paramBar.swapDimensions')"
              @click="swapDimensions"
            />
            <span class="generation-param-bar__presets">
              <el-select
                :model-value="activeAspectRatio"
                size="small"
                class="generation-param-bar__ratio"
                :disabled="generationRunning || !selectedWorkflowSupportsSize"
                :placeholder="t('imageGeneration.paramBar.aspectPresets')"
                :aria-label="t('imageGeneration.paramBar.aspectPresets')"
                @change="handleAspectRatioChange"
              >
                <el-option
                  v-for="item in aspectRatioOptions"
                  :key="item.ratio"
                  :label="item.ratio"
                  :value="item.ratio"
                />
              </el-select>
              <el-select
                :model-value="activeResolutionTier"
                size="small"
                class="generation-param-bar__tier"
                :disabled="generationRunning || !selectedWorkflowSupportsSize"
                :placeholder="t('imageGeneration.paramBar.resolutionTier')"
                :aria-label="t('imageGeneration.paramBar.resolutionTier')"
                @change="handleResolutionTierChange"
              >
                <el-option
                  v-for="tier in resolutionTierOptions"
                  :key="tier.key"
                  :label="t(`imageGeneration.paramBar.resolutionTiers.${tier.key}`)"
                  :value="tier.key"
                />
              </el-select>
            </span>
            <span
              v-if="
                selectedWorkflowSupportsSize &&
                currentMegapixels &&
                (!activeResolutionTier || !sizeWithinPixelBudget)
              "
              class="generation-param-bar__mp tabular"
              :class="{ 'is-exceeded': !sizeWithinPixelBudget }"
              :title="
                !sizeWithinPixelBudget
                  ? t('imageGeneration.paramBar.pixelBudgetExceeded')
                  : undefined
              "
            >
              {{ currentMegapixels }}
            </span>
          </div>

          <div class="generation-param-bar__scope">
            <span v-if="canGenerate || selectedPageIds.length > 0" class="count-pill tabular">
              {{
                t(
                  'imageGeneration.paramBar.scopeSummary',
                  {
                    pages: targetPages.length,
                    candidates: normalizedCandidatesPerPage,
                    total: targetPages.length * normalizedCandidatesPerPage,
                  },
                  targetPages.length * normalizedCandidatesPerPage,
                )
              }}
            </span>
            <span v-else class="generation-param-bar__hint">
              {{ t('imageGeneration.paramBar.selectPagesHint') }}
            </span>
            <el-button
              v-if="selectedPageIds.length > 0"
              link
              size="small"
              type="primary"
              :disabled="generationRunning"
              @click="selectedPageIds = []"
            >
              {{ t('imageGeneration.actions.clearSelection') }}
            </el-button>
          </div>

          <div class="generation-param-bar__right">
            <el-button
              v-if="selectedWorkflowSupportsNegative"
              size="small"
              plain
              :type="
                negativePromptFormatMismatch
                  ? 'warning'
                  : negativePromptEdited
                    ? 'primary'
                    : undefined
              "
              :aria-expanded="negativePanelExpanded"
              aria-controls="generation-negative-panel"
              @click="negativePanelExpanded = !negativePanelExpanded"
            >
              <span>{{ t('negativePresets.runNegativeButton') }}</span>
              <span
                class="negative-status-pill"
                :class="`negative-status-pill--${negativePromptStatus}`"
              >
                {{ negativePromptStatusLabel }}
              </span>
            </el-button>
            <el-button size="small" :icon="Setting" @click="openAdvancedDrawer('params')">
              {{ t('imageGeneration.actions.advancedParams') }}
            </el-button>
          </div>
        </section>

        <section
          v-if="
            selectedWorkflowSupportsNegative &&
            negativePanelExpanded &&
            workflows.length > 0 &&
            selectedTaskId !== null &&
            !targetUnavailable
          "
          id="generation-negative-panel"
          class="sheet generation-negative-bar"
          :aria-label="t('negativePresets.runNegativeLabel')"
        >
          <div
            v-if="negativePromptFormatMismatch && negativePromptEditedFormat && selectedWorkflow"
            class="generation-negative-bar__mismatch"
            role="alert"
          >
            <span>
              {{
                t('imageGeneration.negativePrompt.formatMismatchWarning', {
                  editedFormat: promptTypeLabel(negativePromptEditedFormat),
                  currentFormat: promptTypeLabel(selectedWorkflow.prompt_type),
                })
              }}
            </span>
            <el-button
              size="small"
              type="warning"
              plain
              :disabled="generationRunning"
              @click="resetNegativePromptToPreset"
            >
              {{ t('imageGeneration.negativePrompt.resetForNewFormat') }}
            </el-button>
          </div>
          <div class="generation-negative-bar__header">
            <div class="generation-negative-bar__title">
              <strong>{{ t('negativePresets.runNegativeLabel') }}</strong>
              <el-select
                v-if="negativePresets.length > 0"
                v-model="selectedNegativePresetId"
                size="small"
                clearable
                :value-on-clear="null"
                :disabled="generationRunning"
                :placeholder="t('negativePresets.selectPresetPlaceholder')"
                :aria-label="t('imageGeneration.negativePrompt.presetSelectAria')"
                class="generation-negative-bar__preset"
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
            </div>
            <div class="generation-negative-bar__actions">
              <el-button
                v-if="negativePromptEdited && selectedNegativePresetId !== null"
                link
                size="small"
                type="primary"
                :disabled="generationRunning"
                @click="resetNegativePromptToPreset"
              >
                {{ t('negativePresets.resetToPreset') }}
              </el-button>
              <RouterLink
                :to="settingsNegativePresetsLocation"
                target="_blank"
                rel="noopener noreferrer"
                class="generation-negative-bar__link"
              >
                {{ t('negativePresets.manageLink') }}
              </RouterLink>
            </div>
          </div>
          <el-input
            v-model="negativePromptText"
            type="textarea"
            :rows="2"
            :disabled="generationRunning"
            :placeholder="t('negativePresets.runNegativePlaceholder')"
            :aria-label="t('imageGeneration.negativePrompt.inputAria')"
            @input="handleNegativePromptInput"
          />
          <p class="generation-negative-bar__hint">{{ t('negativePresets.runNegativeHint') }}</p>
        </section>
      </div>
      <el-alert
        v-if="generationActionError && !targetUnavailable"
        type="error"
        :title="t('imageGeneration.preflight.title')"
        class="generation-preflight-alert"
        @close="generationActionError = null"
      >
        <div class="generation-preflight-alert__body">
          <p class="generation-preflight-alert__message">
            {{ generationActionError.message }}
            <span v-if="generationActionError.activeJobId !== null" class="tabular">
              ({{
                t('imageGeneration.preflight.activeJobNote', {
                  id: generationActionError.activeJobId,
                })
              }})
            </span>
          </p>
          <div class="generation-preflight-alert__links">
            <RouterLink
              v-if="
                generationActionError.assetId !== null ||
                generationActionError.code?.startsWith('reference.')
              "
              :to="visualReferencesLocation"
              class="generation-inline-link"
            >
              {{ t('imageGeneration.preflight.openReferenceLibrary') }}
            </RouterLink>
            <RouterLink
              v-if="
                generationActionError.toolPresetId !== null ||
                generationActionError.code?.startsWith('workflow.') ||
                generationActionError.code?.startsWith('image_generation.workflow_')
              "
              :to="settingsToolsLocation"
              class="generation-inline-link"
            >
              {{ t('imageGeneration.preflight.openToolSettings') }}
            </RouterLink>
            <RouterLink
              v-if="generationActionError.code?.startsWith('image_spec.')"
              :to="imageSpecsLocation"
              class="generation-inline-link"
            >
              {{ t('imageGeneration.preflight.openSpecs') }}
            </RouterLink>
          </div>
        </div>
      </el-alert>

      <el-alert
        v-if="promptFormatMismatchDiagnostic && !targetUnavailable"
        type="warning"
        :closable="false"
        :title="promptFormatMismatchDiagnostic"
        class="generation-mismatch-alert"
      >
        <RouterLink v-if="selectedWorkflow" :to="imageSpecsLocation" class="generation-inline-link">
          {{
            t('imageGeneration.generation.prepareRequiredFormat', {
              type: promptTypeLabel(selectedWorkflow.prompt_type),
            })
          }}
        </RouterLink>
      </el-alert>

      <JobInlineBanner
        v-if="generationBanner"
        :status="generationBanner.status"
        lane="render"
        :title="generationBanner.title"
        :summary="generationBanner.summary"
        :percentage="generationBanner.percentage"
        :error-code="generationBanner.errorCode"
        :error-message="generationBanner.errorMessage"
        :can-pause="generationBatchActive"
        :pausing="suspending"
        :cancel-requested="Boolean(generationJob.job.value?.cancel_requested)"
        :pause-label="t('imageGeneration.actions.suspend')"
        @pause="suspendGeneration"
      >
        <template #actions>
          <el-button
            v-if="batchCanContinue"
            size="small"
            plain
            type="primary"
            :loading="visibleGenerationRunning && continuing"
            :disabled="!canContinueGeneration"
            @click="continueBatch"
          >
            {{ t('imageGeneration.actions.continue') }}
          </el-button>
          <el-button size="small" plain @click="openAdvancedDrawer('batches')">
            {{ t('imageGeneration.banner.viewLog') }}
          </el-button>
        </template>
      </JobInlineBanner>

      <!-- 第 2 层：视图切签 + 筛选与批量勾选 + 逐张挑图合并为单行工具栏 -->
      <div
        v-if="selectedTaskId !== null && !targetUnavailable"
        class="generation-unified-bar sheet"
      >
        <div
          class="generation-view-tabs__group"
          role="tablist"
          :aria-label="t('imageGeneration.tabs.switchLabel')"
          @keydown="handleViewTabKeydown"
        >
          <button
            id="gen-view-tab-results"
            ref="resultsTabRef"
            type="button"
            role="tab"
            class="generation-view-tabs__btn"
            :class="{ 'is-active': activeGenerationTab === 'results' }"
            :aria-selected="activeGenerationTab === 'results'"
            :tabindex="activeGenerationTab === 'results' ? 0 : -1"
            aria-controls="gen-view-panel-results"
            @click="activeGenerationTab = 'results'"
          >
            <span>{{ t('imageGeneration.tabs.results') }}</span>
            <span v-if="pages.length > 0" class="count-pill tabular">
              {{ selectedImagePageCount }}/{{ pages.length }}
            </span>
          </button>
          <button
            id="gen-view-tab-consistency"
            ref="consistencyTabRef"
            type="button"
            role="tab"
            class="generation-view-tabs__btn"
            :class="{ 'is-active': activeGenerationTab === 'consistency' }"
            :aria-selected="activeGenerationTab === 'consistency'"
            :tabindex="activeGenerationTab === 'consistency' ? 0 : -1"
            aria-controls="gen-view-panel-consistency"
            @click="activeGenerationTab = 'consistency'"
          >
            <span>{{ t('imageGeneration.tabs.consistency') }}</span>
            <JobStatusBadge
              v-if="consistencyTask"
              :status="consistencyJobUiStatus(consistencyTask.status)"
              :label="t(`imageGeneration.consistency.statuses.${consistencyTask.status}`)"
              size="sm"
            />
          </button>
        </div>

        <div
          v-if="activeGenerationTab === 'results'"
          class="generation-unified-bar__filters"
        >
          <el-input
            v-model="pageSearch"
            size="small"
            clearable
            class="generation-filter-search"
            :prefix-icon="Search"
            :placeholder="t('imageGeneration.pages.search')"
            :aria-label="t('imageGeneration.pages.search')"
          />
          <el-select
            v-model="pageStatusFilter"
            size="small"
            class="generation-filter-status"
            :aria-label="t('imageGeneration.pages.filter')"
          >
            <el-option :label="t('imageGeneration.pages.filters.all')" value="all" />
            <el-option :label="t('imageGeneration.pages.filters.needsReview')" value="needsReview" />
            <el-option :label="t('imageGeneration.pages.filters.pendingPick')" value="pendingPick" />
            <el-option :label="t('imageGeneration.pages.filters.undrawn')" value="undrawn" />
            <el-option :label="t('imageGeneration.pages.filters.selected')" value="selected" />
            <el-option :label="t('imageGeneration.pages.filters.missing')" value="missing" />
          </el-select>

          <el-popover
            v-model:visible="batchSelectPopoverVisible"
            trigger="click"
            placement="bottom-start"
            :width="310"
          >
            <template #reference>
              <el-button
                size="small"
                :disabled="generationRunning || loadingPages || !pages.length"
              >
                <span>
                  {{
                    selectedPageIds.length > 0
                      ? t('imageGeneration.actions.batchSelectCount', {
                          count: selectedPageIds.length,
                        })
                      : t('imageGeneration.actions.batchSelect')
                  }}
                </span>
                <el-icon class="workspace-down" aria-hidden="true"><ArrowDown /></el-icon>
              </el-button>
            </template>
            <div class="batch-select-popover">
              <div class="batch-select-popover__quick">
                <el-button
                  size="small"
                  plain
                  :disabled="generationRunning || !filteredPages.length"
                  @click="
                    () => {
                      selectedPageIds = [
                        ...new Set([...selectedPageIds, ...filteredPages.map((page) => page.page_id)]),
                      ]
                      batchSelectPopoverVisible = false
                    }
                  "
                >
                  {{ t('imageGeneration.actions.selectFiltered') }}
                </el-button>
                <el-button
                  v-if="selectedPageIds.length > 0"
                  size="small"
                  text
                  type="danger"
                  :disabled="generationRunning"
                  @click="
                    () => {
                      selectedPageIds = []
                      batchSelectPopoverVisible = false
                    }
                  "
                >
                  {{ t('imageGeneration.actions.clearSelection') }}
                </el-button>
              </div>
              <form class="page-range-popover" @submit.prevent="applyPageRangeSelection">
                <span class="batch-select-popover__label">{{ t('imageGeneration.pageRange.label') }}</span>
                <div class="page-range-popover__inputs">
                  <el-input-number
                    v-model="pageRangeStart"
                    size="small"
                    class="tabular"
                    :min="1"
                    :max="maxPageNumber || 1"
                    :step="1"
                    step-strictly
                    :controls="false"
                    :disabled="generationRunning || loadingPages || !pages.length"
                    :placeholder="t('imageGeneration.pageRange.start')"
                    :aria-label="t('imageGeneration.pageRange.start')"
                  />
                  <span class="page-range-popover__sep">{{ t('imageGeneration.pageRange.to') }}</span>
                  <el-input-number
                    v-model="pageRangeEnd"
                    size="small"
                    class="tabular"
                    :min="1"
                    :max="maxPageNumber || 1"
                    :step="1"
                    step-strictly
                    :controls="false"
                    :disabled="generationRunning || loadingPages || !pages.length"
                    :placeholder="t('imageGeneration.pageRange.end')"
                    :aria-label="t('imageGeneration.pageRange.end')"
                  />
                  <el-button
                    size="small"
                    type="primary"
                    native-type="submit"
                    :disabled="!canSelectPageRange"
                  >
                    {{ t('imageGeneration.pageRange.select') }}
                  </el-button>
                </div>
                <p class="page-range-popover__hint">{{ t('imageGeneration.pageRange.hint') }}</p>
                <p
                  v-if="pageRangeStart !== null && pageRangeEnd !== null && !pageRangeValid"
                  class="page-range-error tabular"
                  role="alert"
                  aria-live="polite"
                >
                  {{ t('imageGeneration.pageRange.invalid', { max: maxPageNumber }) }}
                </p>
              </form>
            </div>
          </el-popover>
        </div>

        <div
          v-if="activeGenerationTab === 'results'"
          class="generation-unified-bar__right"
        >
          <el-button
            size="small"
            type="primary"
            plain
            :icon="Select"
            :disabled="!canOpenQuickPicker"
            @click="openQuickPicker"
          >
            {{ t('imageGeneration.quick.title') }}
          </el-button>
        </div>
      </div>

      <!-- 选图后的临时撤销轻提示条 -->
      <div
        v-if="lastChoice && activeGenerationTab === 'results' && selectedTaskId !== null && !targetUnavailable"
        class="undo-choice-strip"
        role="status"
        aria-live="polite"
      >
        <span>
          {{ t('imageGeneration.messages.selectedPageUndoHint', { page: lastChoice.pageNo }) }}
        </span>
        <div class="undo-choice-strip__actions">
          <el-button
            size="small"
            link
            type="primary"
            :disabled="selectingImageId !== null"
            @click="undoSelection"
          >
            {{ t('workbench.undo') }}
          </el-button>
          <el-button
            size="small"
            link
            :icon="Close"
            :aria-label="t('common.close')"
            @click="lastChoice = null"
          />
        </div>
      </div>

      <section
        v-if="
          activeGenerationTab === 'consistency' && selectedTaskId !== null && !targetUnavailable
        "
        id="gen-view-panel-consistency"
        role="tabpanel"
        aria-labelledby="gen-view-tab-consistency"
        class="sheet consistency-panel"
      >
        <header class="panel-header consistency-header">
          <div class="title-with-info">
            <h2>{{ t('imageGeneration.consistency.title') }}</h2>
            <InfoTip
              :content="`${t('imageGeneration.consistency.description')} ${t('imageGeneration.consistency.manualHint')}`"
              :label="t('imageGeneration.consistency.title')"
            />
          </div>
          <div class="consistency-header__actions">
            <el-button
              size="small"
              :disabled="selectedBatchId === null"
              :loading="consistencyLoading"
              @click="loadConsistencyState"
            >
              {{ t('imageGeneration.consistency.refresh') }}
            </el-button>
          </div>
        </header>

        <el-empty
          v-if="selectedBatch === null"
          :description="t('imageGeneration.consistency.noBatch')"
        />
        <div v-else v-loading="consistencyLoading" class="consistency-content">
          <div class="editor-row">
            <el-radio-group
              v-model="evaluateBook"
              :disabled="consistencyRunning || consistencySubmitting || adoptingTrackId !== null"
              @change="changeBookSource"
            >
              <el-radio-button :value="false">{{ t('workbench.currentBatch') }}</el-radio-button>
              <el-radio-button :value="true">{{ t('workbench.acrossBatches') }}</el-radio-button>
            </el-radio-group>
            <el-checkbox
              v-if="evaluateBook"
              v-model="includePreviews"
              :disabled="consistencyRunning || consistencySubmitting || adoptingTrackId !== null"
              @change="changeBookSource"
            >
              {{ t('workbench.previewGaps') }}
            </el-checkbox>
          </div>
          <template v-if="evaluateBook">
            <span>{{ t('workbench.bookNote') }}</span>
            <span v-if="missingForBook.length" class="diff-removed">{{
              t('workbench.noBook', { numbers: missingForBook.join('、') })
            }}</span>
            <details v-if="bookSources.length" class="book-sources">
              <summary>
                {{ t('workbench.bookSources', { n: bookSources.length, k: previewPages.length }) }}
              </summary>
              <div>
                <figure v-for="row in bookSources" :key="row.page_id">
                  <img
                    v-if="row.url"
                    :src="thumbnailUrl(row.url, 160)"
                    loading="lazy"
                    decoding="async"
                    :alt="String(row.page_no)"
                  />
                  <figcaption>
                    {{
                      row.batch_task_id
                        ? t('workbench.fromBatch', { n: row.page_no, id: row.batch_task_id })
                        : t('workbench.redrawnSource', { n: row.page_no })
                    }}
                    <strong v-if="row.temporary">{{ t('workbench.previewFill') }}</strong>
                  </figcaption>
                </figure>
              </div>
            </details>
          </template>
          <details
            class="book-evaluation-details"
            :open="!consistencyReadiness?.runtime?.ready || consistencyRunning"
          >
            <summary>{{ t('workbench.evalDetails') }}</summary>
            <div class="consistency-meta">
              <el-tag v-if="!evaluateBook" effect="plain" class="tabular">{{
                batchLabel(selectedBatch)
              }}</el-tag>
              <el-tag
                :type="consistencyReadiness?.runtime?.ready ? 'success' : 'danger'"
                effect="plain"
              >
                {{
                  consistencyReadiness?.runtime?.ready
                    ? t('imageGeneration.consistency.runtimeReady', {
                        device: consistencyReadiness.runtime.cuda_device,
                      })
                    : t('imageGeneration.consistency.runtimeNotReady')
                }}
              </el-tag>
              <el-tag v-if="consistencyReadiness?.reference_baseline" type="success" effect="plain">
                {{
                  t(
                    'imageGeneration.consistency.referenceBaseline',
                    { count: consistencyReadiness.reference_baseline.reference_count },
                    consistencyReadiness.reference_baseline.reference_count,
                  )
                }}
              </el-tag>
              <span class="muted tabular">
                {{ t('imageGeneration.consistency.sourceHash') }}
                {{ shortHash(consistencyReadiness?.source_hash ?? null) }}
              </span>
            </div>

            <div v-if="consistencyTask" class="consistency-task-meta tabular">
              <JobStatusBadge
                :status="consistencyJobUiStatus(consistencyTask.status)"
                :label="t(`imageGeneration.consistency.statuses.${consistencyTask.status}`)"
                size="sm"
              />
              <span>{{ t('imageGeneration.consistency.taskId', { id: consistencyTask.id }) }}</span>
              <span>{{ consistencyTask.metric_version }}</span>
              <span>
                {{ t('imageGeneration.consistency.phase') }} ·
                {{ consistencyTask.progress.phase ?? '-' }}
              </span>
            </div>
          </details>
          <el-alert
            v-if="
              consistencyTask?.status === 'succeeded' &&
              !consistencyResultCurrent &&
              !consistencyLoading &&
              !consistencyTask.tracks.some((track) => track.adopted_at)
            "
            type="warning"
            :closable="false"
            :title="t('workbench.evalOlder')"
          />
          <el-alert
            v-for="issue in (consistencyReadiness?.errors ?? []).filter(
              (item) =>
                !(
                  evaluateBook &&
                  missingForBook.length &&
                  item.code === 'consistency.no_complete_track'
                ),
            )"
            :key="`error-${issue.code}-${JSON.stringify(issue.details ?? {})}`"
            type="error"
            :closable="false"
            :title="
              evaluateBook && issue.code === 'consistency.no_complete_track'
                ? t('workbench.bookIncomplete')
                : consistencyIssueText(issue)
            "
          />
          <el-alert
            v-for="issue in consistencyReadiness?.warnings ?? []"
            :key="`warning-${issue.code}-${JSON.stringify(issue.details ?? {})}`"
            type="warning"
            :closable="false"
            :title="consistencyIssueText(issue)"
          />

          <div
            v-if="(consistencyReadiness?.incomplete_tracks.length ?? 0) > 0"
            class="incomplete-tracks"
          >
            <strong>{{ t('imageGeneration.consistency.incompleteTracks') }}</strong>
            <el-tag
              v-for="track in consistencyReadiness?.incomplete_tracks ?? []"
              :key="track.candidate_index"
              type="warning"
              effect="plain"
            >
              {{
                t('imageGeneration.consistency.incompleteTrack', {
                  candidate: track.candidate_index,
                  pages: track.missing_pages.join(', '),
                })
              }}
            </el-tag>
          </div>

          <div v-if="!consistencyResultCurrent" class="consistency-actions">
            <el-button
              type="primary"
              :loading="consistencySubmitting || consistencyRunning"
              :disabled="!canEvaluateConsistency"
              @click="evaluateConsistency"
            >
              {{
                consistencyResultCurrent
                  ? t('imageGeneration.consistency.evaluated')
                  : consistencyTask?.status === 'succeeded'
                    ? t('imageGeneration.consistency.evaluateAgain')
                    : t('imageGeneration.consistency.evaluate')
              }}
            </el-button>
            <el-button
              v-if="consistencyRunning"
              type="warning"
              :icon="VideoPause"
              :loading="consistencySuspending"
              :disabled="consistencySuspending"
              @click="suspendConsistencyEvaluation"
            >
              {{ t('imageGeneration.consistency.suspend') }}
            </el-button>
          </div>

          <JobInlineBanner
            v-if="
              consistencyTask &&
              ['pending', 'waiting_resource', 'running', 'suspended', 'failed', 'error'].includes(
                consistencyTask.status,
              )
            "
            :status="consistencyJobUiStatus(consistencyTask.status)"
            lane="eval"
            :title="t('imageGeneration.consistency.taskId', { id: consistencyTask.id })"
            :summary="`${t('imageGeneration.consistency.phase')} · ${consistencyTask.progress.phase ?? '-'}`"
            :percentage="consistencyBannerPercentage"
            :error-code="consistencyTask.error_code"
            :error-message="consistencyTask.error_message"
            :can-pause="consistencyRunning"
            :pausing="consistencySuspending"
            :cancel-requested="Boolean(consistencyJob.job.value?.cancel_requested)"
            :pause-label="t('imageGeneration.consistency.suspend')"
            @pause="suspendConsistencyEvaluation"
          />

          <div v-if="(consistencyTask?.tracks.length ?? 0) > 0" class="consistency-tracks">
            <article
              v-for="track in consistencyTask?.tracks ?? []"
              :key="track.id"
              class="consistency-track"
            >
              <header class="consistency-track__header">
                <div class="consistency-track__title">
                  <strong v-if="consistencyTask?.whole_book">{{
                    t('workbench.acrossBatches')
                  }}</strong>
                  <strong v-else class="tabular">
                    {{ t('imageGeneration.consistency.candidate') }} #{{ track.candidate_index }}
                  </strong>
                  <el-tag :type="consistencyStatusType(track.status)" size="small">
                    {{ trackStatusLabel(track) }}
                  </el-tag>
                  <span class="muted tabular">
                    {{ t('imageGeneration.consistency.trackImages') }} ·
                    {{ Object.keys(track.image_ids).length }}
                  </span>
                </div>
                <el-tag v-if="track.adopted_at" type="success" size="small">
                  {{ t('imageGeneration.consistency.adopted') }}
                </el-tag>
                <span
                  v-else-if="evaluateBook && consistencyResultCurrent && !previewPages.length"
                  >{{ t('workbench.bookAlreadyFinal') }}</span
                >
                <el-button
                  v-else
                  plain
                  type="success"
                  :loading="adoptingTrackId === track.id"
                  :disabled="
                    !consistencyResultCurrent ||
                    adoptingTrackId !== null ||
                    adoptConfirming ||
                    !['passed', 'failed'].includes(track.status) ||
                    consistencyTask?.status !== 'succeeded'
                  "
                  @click="adoptTrack(track)"
                >
                  {{ t('imageGeneration.consistency.adoptTrack') }}
                </el-button>
              </header>
              <p v-if="track.error_code || track.error_message" class="track-error">
                {{ consistencyIssueText({ code: track.error_code, message: track.error_message }) }}
              </p>
              <div class="consistency-metrics">
                <div
                  v-for="metric in consistencyMetricKeys"
                  :key="metric"
                  class="consistency-metric"
                >
                  <el-tooltip
                    :content="t(`imageGeneration.consistency.metricHelp.${metric}`)"
                    placement="top"
                  >
                    <span class="metric-header" tabindex="0">{{ metricColumnLabel(metric) }}</span>
                  </el-tooltip>
                  <el-tag :type="metricType(track, metric)" effect="plain" class="tabular">
                    {{ formatMetric(track, metric) }}
                  </el-tag>
                </div>
              </div>
            </article>
          </div>
          <el-empty
            v-else-if="consistencyTask === null"
            :description="t('imageGeneration.consistency.noEvaluation')"
          />
        </div>
      </section>

      <section
        v-if="activeGenerationTab === 'results' && selectedTaskId !== null && !targetUnavailable"
        id="gen-view-panel-results"
        role="tabpanel"
        aria-labelledby="gen-view-tab-results"
        class="sheet result-panel"
      >
        <div v-if="paginatedPages.length > 0" v-loading="loadingPages" class="page-results">
          <article
            v-for="page in paginatedPages"
            :key="page.page_id"
            class="page-result"
            :class="{ 'page-result--final': Boolean(page.selected_image_id) }"
          >
            <header class="page-result__header">
              <div class="page-result__title">
                <el-checkbox
                  :model-value="selectedPageIds.includes(page.page_id)"
                  :disabled="generationRunning"
                  :aria-label="t('imageGeneration.actions.selectPage', { page: page.page_no })"
                  @change="togglePageSelection(page.page_id, Boolean($event))"
                />
                <h3>
                  <PageFolioBadge :page-no="page.page_no" :tone="pageFolioTone(page)" />
                </h3>
                <span
                  class="page-result__state"
                  :class="`page-result__state--${pageCardStatus(page).tone}`"
                >
                  {{ pageCardStatus(page).label }}
                </span>
              </div>
              <el-dropdown trigger="click" placement="bottom-end">
                <el-button
                  size="small"
                  link
                  :icon="MoreFilled"
                  :aria-label="t('imageGeneration.actions.more')"
                />
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item
                      :icon="Refresh"
                      :disabled="
                        generationRunning || !selectedWorkflowId || !pageSpecificationReady(page)
                      "
                      @click="openScopeForPage(page)"
                    >
                      {{
                        page.images.length > 0
                          ? t('imageGeneration.actions.redrawPage')
                          : t('imageGeneration.actions.generatePage')
                      }}
                    </el-dropdown-item>
                    <el-dropdown-item :icon="View" @click="openPageScriptDrawer(page)">
                      {{ t('imageGeneration.actions.viewScriptAndPrompt') }}
                    </el-dropdown-item>
                    <template v-if="getActiveCardImage(page)">
                      <el-dropdown-item
                        divided
                        @click="openPromote(getActiveCardImage(page)!)"
                      >
                        {{ t('imageGeneration.actions.promote') }}
                      </el-dropdown-item>
                      <el-dropdown-item
                        v-if="getActiveCardImage(page)!.generation_run_id"
                        @click="openProvenance(getActiveCardImage(page)!)"
                      >
                        {{ t('imageGeneration.actions.provenance') }}
                      </el-dropdown-item>
                    </template>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </header>

            <p v-if="pageFormatMismatchText(page)" class="page-result__mismatch">
              <span>{{ pageFormatMismatchText(page) }}</span>
              <RouterLink :to="imageSpecsLocation" class="generation-inline-link">
                {{
                  selectedWorkflow
                    ? t('imageGeneration.generation.prepareRequiredFormat', {
                        type: promptTypeLabel(selectedWorkflow.prompt_type),
                      })
                    : t('imageGeneration.readiness.openSpecs')
                }}
              </RouterLink>
            </p>

            <!-- 等宽 3:4 主画布 + 卡内微型候选切换轨 -->
            <template v-if="getActiveCardImage(page)">
              <button
                type="button"
                class="card-canvas"
                :aria-label="
                  t('imageGeneration.pages.candidateImage', {
                    page: page.page_no,
                    index: getActiveCardImageIndex(page, getActiveCardImage(page)!),
                  })
                "
                @click="openQuickPickerForPage(page.page_id)"
              >
                <el-image
                  :src="thumbnailUrl(getActiveCardImage(page)!.object_url, 480)"
                  :alt="
                    t('imageGeneration.pages.candidateImage', {
                      page: page.page_no,
                      index: getActiveCardImageIndex(page, getActiveCardImage(page)!),
                    })
                  "
                  fit="contain"
                  lazy
                  class="card-canvas__img"
                />
                <span v-if="page.images.length > 1" class="card-canvas__count tabular">
                  {{
                    t(
                      'imageGeneration.quick.candidateCount',
                      { count: page.images.length },
                      page.images.length,
                    )
                  }}
                </span>
              </button>

              <div v-if="page.images.length > 1" class="mini-thumb-strip">
                <button
                  v-for="(img, idx) in page.images"
                  :key="img.id"
                  type="button"
                  class="mini-thumb"
                  :class="{
                    'is-active': getActiveCardImage(page)?.id === img.id,
                    'is-selected': img.is_selected,
                  }"
                  :aria-label="`${t('workbench.candidate')} ${idx + 1}`"
                  @click="selectCardPreviewImage(page.page_id, img.id)"
                >
                  <img
                    :src="thumbnailUrl(img.object_url, 160)"
                    :alt="`${t('workbench.candidate')} ${idx + 1}`"
                    loading="lazy"
                    decoding="async"
                  />
                  <span v-if="img.is_selected" class="mini-thumb__final-dot" aria-hidden="true" />
                </button>
              </div>

              <div class="card-footer">
                <span class="card-footer__meta tabular">
                  {{ t('workbench.candidate') }}
                  {{ getActiveCardImageIndex(page, getActiveCardImage(page)!) }}
                </span>
                <div class="card-footer__actions">
                  <el-button
                    v-if="!getActiveCardImage(page)!.is_selected"
                    size="small"
                    type="success"
                    plain
                    :icon="Select"
                    :loading="selectingImageId === getActiveCardImage(page)!.id"
                    :disabled="selectingImageId !== null"
                    @click="selectFinalImage(page, getActiveCardImage(page)!)"
                  >
                    {{
                      page.review_image_id === getActiveCardImage(page)!.id
                        ? t('workbench.keepSelection')
                        : t('imageGeneration.actions.select')
                    }}
                  </el-button>
                  <el-button
                    size="small"
                    link
                    type="primary"
                    @click="openQuickPickerForPage(page.page_id)"
                  >
                    {{ t('workbench.compare') }}
                  </el-button>
                </div>
              </div>
            </template>

            <div v-else class="page-result__empty">
              <span class="page-result__empty-title">{{ t('imageGeneration.pages.noImages') }}</span>
              <span class="page-result__empty-sub">
                {{
                  page.spec_stale
                    ? t('imageGeneration.pages.specStale')
                    : page.latest_spec_id
                      ? t('imageGeneration.pages.promptReady')
                      : t('imageGeneration.pages.specMissing')
                }}
              </span>
              <el-button
                size="small"
                plain
                type="primary"
                :disabled="
                  generationRunning || !selectedWorkflowId || !pageSpecificationReady(page)
                "
                @click="openScopeForPage(page)"
              >
                {{ t('imageGeneration.actions.generatePage') }}
              </el-button>
            </div>
          </article>
        </div>

        <el-empty v-else :description="t('imageGeneration.pages.emptyFiltered')">
          <RouterLink
            v-if="specReadyPageCount < pages.length"
            :to="imageSpecsLocation"
            class="generation-specs-link"
          >
            {{
              selectedWorkflow
                ? t('imageGeneration.generation.prepareRequiredFormat', {
                    type: promptTypeLabel(selectedWorkflow.prompt_type),
                  })
                : t('imageGeneration.readiness.openSpecs')
            }}
          </RouterLink>
        </el-empty>

        <div v-if="filteredPages.length > 10" class="result-pagination">
          <el-pagination
            v-model:current-page="pageTablePage"
            v-model:page-size="pageTablePageSize"
            :total="filteredPages.length"
            :page-sizes="[10, 20, 50]"
            layout="total, sizes, prev, pager, next"
            :pager-count="5"
            background
          />
        </div>
      </section>
    </template>

    <ComicQuickPicker
      v-if="quickDialog"
      :pages="quickPages"
      :page-id="quickPageId"
      :saving-image-id="selectingImageId"
      :loading="loadingPages"
      :reached-end="quickReachedEnd"
      :page-context="quickPageContext"
      :can-regenerate="
        !generationRunning &&
        selectedWorkflowId !== null &&
        quickPage !== null &&
        pageSpecificationReady(quickPage)
      "
      :regenerating="generationRunning"
      @close="closeQuickPicker"
      @page="changeQuickPage"
      @move="moveQuickPage"
      @confirm="confirmQuickImage"
      @regenerate="(page: ImageGenerationPage) => handleQuickRegenerate(page.page_id)"
    />

    <!-- 页面脚本与提示词抽屉 -->
    <el-drawer
      v-model="scriptDrawerVisible"
      :title="
        scriptDrawerPage
          ? `${t('workbench.page', { n: scriptDrawerPage.page_no })} · ${t('imageGeneration.actions.viewScriptAndPrompt')}`
          : t('imageGeneration.actions.viewScriptAndPrompt')
      "
      size="min(560px, 94vw)"
      append-to-body
    >
      <div v-if="scriptDrawerPage" class="script-prompt-drawer">
        <div class="script-prompt-drawer__meta">
          <PageFolioBadge :page-no="scriptDrawerPage.page_no" :tone="pageFolioTone(scriptDrawerPage)" />
          <el-tag
            size="small"
            :type="
              scriptDrawerPage.spec_stale
                ? 'warning'
                : scriptDrawerPage.latest_spec_id
                  ? 'success'
                  : 'info'
            "
          >
            {{
              scriptDrawerPage.spec_stale
                ? t('imageGeneration.pages.specStale')
                : scriptDrawerPage.latest_spec_id
                  ? t('imageGeneration.pages.promptReady')
                  : t('imageGeneration.pages.specMissing')
            }}
          </el-tag>
          <el-tag
            v-if="scriptDrawerPage.spec_source === 'manual'"
            size="small"
            type="primary"
            effect="plain"
          >
            {{ t('imageSpecs.source.manual') }}
          </el-tag>
        </div>
        <div v-if="scriptDrawerPage.script_visual_description" class="script-prompt-drawer__block">
          <h4>{{ t('workbench.script') }}</h4>
          <p>{{ scriptDrawerPage.script_visual_description }}</p>
        </div>
        <div v-if="scriptDrawerPage.script_dialogue" class="script-prompt-drawer__block">
          <h4>{{ t('workbench.dialogue') }}</h4>
          <p>{{ scriptDrawerPage.script_dialogue }}</p>
        </div>
        <div v-if="scriptDrawerPage.positive_prompt" class="script-prompt-drawer__block">
          <h4>{{ t('imageSpecs.positivePrompt') }}</h4>
          <pre class="script-prompt-drawer__code">{{ scriptDrawerPage.positive_prompt }}</pre>
        </div>
      </div>
    </el-drawer>

    <ComicStripPreviewModal
      v-model="stripPreviewVisible"
      :pages="comicStripPages"
      :script-id="Number(route.query.drawing_version_id)"
      :dialogues="
        Object.fromEntries(pages.map((page) => [page.page_id, page.script_dialogue || '']))
      "
      :title="stripPreviewTitle"
      @select-page="openQuickPickerForPage"
    />

    <ImageGenerationAdvancedDrawer
      :visible="advancedDrawerVisible"
      :active-tab="advancedDrawerTab"
      :poll-interval-seconds="generationForm.poll_interval_seconds"
      :wait-timeout-seconds="generationForm.wait_timeout_seconds"
      :seed-strategy="generationForm.seed_strategy"
      :selected-tool="selectedWorkflow"
      :provider-label="selectedWorkflow ? providerLabel(selectedWorkflow.provider) : ''"
      :settings-tools-location="settingsToolsLocation"
      :batches="batches"
      :workflows="workflows"
      :selected-batch-id="selectedBatchId"
      :progress-events="progressEvents"
      :generation-running="generationRunning"
      @update:visible="advancedDrawerVisible = $event"
      @update:active-tab="advancedDrawerTab = $event"
      @update:poll-interval-seconds="generationForm.poll_interval_seconds = $event"
      @update:wait-timeout-seconds="generationForm.wait_timeout_seconds = $event"
      @update:seed-strategy="generationForm.seed_strategy = $event"
      @select-batch="selectedBatchId = $event"
    />

    <el-dialog
      v-model="detailVisible"
      :title="t('imageGeneration.detail.title')"
      width="min(920px, 92vw)"
      top="4vh"
      class="image-detail-dialog"
    >
      <el-image
        v-if="detailImage?.object_url"
        :src="thumbnailUrl(detailImage.object_url, 960)"
        :preview-src-list="[detailImage.object_url]"
        preview-teleported
        :alt="t('imageGeneration.detail.title')"
        fit="contain"
        class="detail-image"
      />
      <el-collapse>
        <el-collapse-item :title="t('ux.advancedSettings')" name="details">
          <pre class="image-meta">{{ detailImage }}</pre>
        </el-collapse-item>
      </el-collapse>
    </el-dialog>

    <el-drawer v-model="provenanceVisible" size="min(860px, 94vw)" append-to-body>
      <template #header>
        <h2 class="provenance-drawer-title">
          {{
            generationRun
              ? `${t('imageGeneration.provenance.title')} #${generationRun.id}`
              : t('imageGeneration.provenance.title')
          }}
        </h2>
      </template>
      <section v-loading="provenanceLoading" class="provenance-content">
        <template v-if="generationRun">
          <el-descriptions :column="isNarrow ? 1 : 2" border>
            <el-descriptions-item :label="t('imageGeneration.provenance.status')">
              <JobStatusBadge :status="generationRun.status" size="sm" />
            </el-descriptions-item>
            <el-descriptions-item :label="t('imageGeneration.provenance.preparedPrompt')">
              <span class="tabular">#{{ generationRun.image_spec_id }}</span>
            </el-descriptions-item>
            <el-descriptions-item :label="t('imageGeneration.workflows.kind')">
              {{ providerLabel(generationRun.provider) }}
            </el-descriptions-item>
            <el-descriptions-item :label="t('imageGeneration.workflows.promptType')">
              {{ t(`imageSpecs.promptTypes.${generationRun.prompt_type}`) }}
            </el-descriptions-item>
            <el-descriptions-item :label="t('imageGeneration.provenance.seed')">
              <span class="tabular">
                {{ generationRun.seed ?? '-' }} ·
                {{
                  generationRun.seed_strategy === 'shared_candidate'
                    ? t('imageGeneration.generation.sharedCandidateSeed')
                    : t('imageGeneration.generation.perPageSeed')
                }}
              </span>
            </el-descriptions-item>
            <el-descriptions-item :label="t('imageGeneration.provenance.workflowHash')">
              <span class="tabular">{{ generationRun.workflow_hash || '-' }}</span>
            </el-descriptions-item>
            <el-descriptions-item :label="t('imageGeneration.provenance.externalRequest')">
              <span class="tabular">{{ generationRun.external_request_id || '-' }}</span>
            </el-descriptions-item>
          </el-descriptions>
          <ReferenceImagePlan :plan="generationRun.applied_spec.reference_inputs" actual />
          <h3>{{ t('imageSpecs.positivePrompt') }}</h3>
          <pre>{{ appliedPrompt?.positive }}</pre>
          <template v-if="appliedPrompt?.negative">
            <h3>{{ t('imageSpecs.negativePromptTitle') }}</h3>
            <pre>{{ appliedPrompt?.negative }}</pre>
          </template>
          <el-collapse>
            <el-collapse-item :title="t('imageGeneration.provenance.techDetails')" name="json">
              <template v-if="generationRun.degradations?.length">
                <h3>{{ t('imageGeneration.provenance.degradations') }}</h3>
                <pre>{{ JSON.stringify(generationRun.degradations, null, 2) }}</pre>
              </template>
              <h3>{{ t('imageGeneration.provenance.bindings') }}</h3>
              <pre>{{ JSON.stringify(generationRun.bindings, null, 2) }}</pre>
              <h3>{{ t('imageGeneration.provenance.workflowJson') }}</h3>
              <pre>{{ JSON.stringify(generationRun.workflow, null, 2) }}</pre>
            </el-collapse-item>
          </el-collapse>
        </template>
      </section>
    </el-drawer>

    <el-dialog
      v-model="promoteVisible"
      :title="t('imageGeneration.promotion.title')"
      width="min(620px, 94vw)"
    >
      <el-form label-position="top" class="promotion-form">
        <div class="promotion-form__grid">
          <el-form-item :label="t('imageGeneration.promotion.entityType')">
            <el-select v-model="promoteForm.entity_type">
              <el-option
                v-for="item in promotionCatalog"
                :key="item.entity_type"
                :label="t(`visualSettings.entityLabels.${item.entity_type}`)"
                :value="item.entity_type"
              />
            </el-select>
          </el-form-item>
          <el-form-item :label="t('imageGeneration.promotion.ownerId')" required>
            <el-select
              v-if="promoteForm.entity_type === 'character'"
              v-model="promoteForm.character_id"
              filterable
            >
              <el-option
                v-for="owner in promotionOwners"
                :key="owner.id"
                :label="owner.name"
                :value="owner.id"
              />
            </el-select>
            <el-select
              v-else-if="promoteForm.entity_type === 'scene'"
              v-model="promoteForm.scene_id"
              filterable
            >
              <el-option
                v-for="owner in promotionOwners"
                :key="owner.id"
                :label="owner.name"
                :value="owner.id"
              />
            </el-select>
            <el-select v-else v-model="promoteForm.prop_id" filterable>
              <el-option
                v-for="owner in promotionOwners"
                :key="owner.id"
                :label="owner.name"
                :value="owner.id"
              />
            </el-select>
          </el-form-item>
          <el-form-item
            v-if="promoteForm.entity_type === 'character'"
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
              v-model="promoteForm.outfit_variant_id"
              clearable
              :placeholder="t('referenceLibrary.anyOutfit')"
              :aria-label="t('referenceLibrary.applicability')"
            >
              <el-option
                v-for="outfit in filteredPromotionOutfits"
                :key="outfit.id"
                :label="outfit.name"
                :value="outfit.id"
              />
            </el-select>
          </el-form-item>
          <el-form-item :label="t('imageGeneration.promotion.role')">
            <el-select v-model="promoteForm.role" filterable>
              <el-option
                v-for="item in promotionRoles"
                :key="item.role"
                :label="t(`visualSettings.roleLabels.${item.role}`)"
                :value="item.role"
              />
            </el-select>
          </el-form-item>
          <el-form-item>
            <el-checkbox v-model="promoteForm.approve">
              {{ t('imageGeneration.promotion.approve') }}
            </el-checkbox>
          </el-form-item>
        </div>
      </el-form>
      <template #footer>
        <el-button @click="promoteVisible = false">{{ t('projects.cancel') }}</el-button>
        <el-button
          type="primary"
          :loading="promoting"
          :disabled="!hasPromoteOwner"
          @click="savePromotion"
        >
          {{ t('imageGeneration.actions.promote') }}
        </el-button>
      </template>
    </el-dialog>

    <ProjectManagerDialog v-model="projectManagerVisible" />
  </section>
</template>

<style scoped>
.image-generation-page {
  container-type: inline-size;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  min-width: 0;
  gap: 12px;
}

.context-select--task {
  width: 250px;
  max-width: 100%;
}

.context-select--batch {
  width: 260px;
  max-width: 100%;
}

.generation-negative-bar {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 16px;
}

.generation-negative-bar__mismatch {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 8px 12px;
  border: 1px solid var(--c-job-suspended-border);
  border-radius: var(--radius-sm);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
  font-size: 12px;
  line-height: 1.5;
}

.negative-status-pill {
  display: inline-flex;
  align-items: center;
  height: 18px;
  margin-left: 6px;
  padding: 0 6px;
  border-radius: var(--radius-pill);
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
}

.negative-status-pill--default {
  background: var(--c-surface-subtle);
  color: var(--c-ink-secondary);
}

.negative-status-pill--custom {
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
}

.negative-status-pill--empty {
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
}

.negative-status-pill--unsupported {
  background: var(--c-surface-subtle);
  color: var(--c-ink-muted);
}

.generation-tool-option {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
}

.generation-tool-option__name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.generation-tool-option__tag {
  flex-shrink: 0;
}

.generation-preflight-alert__body {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 4px;
}

.generation-preflight-alert__message {
  margin: 0;
  font-size: 13px;
  line-height: 1.5;
}

.generation-preflight-alert__links {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
}

.generation-inline-link {
  display: inline-flex;
  align-items: center;
  color: var(--c-accent-text);
  font-size: 12px;
  font-weight: 600;
  text-decoration: underline;
  text-underline-offset: 2px;
}

.generation-inline-link:hover {
  color: var(--c-accent-hover);
}

.generation-specs-link {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 32px;
  padding: 6px 14px;
  border: 1px solid var(--c-accent-border);
  border-radius: var(--radius-sm);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-size: 13px;
  font-weight: 500;
}

.generation-specs-link:hover {
  border-color: var(--c-accent);
  color: var(--c-accent-hover);
}

.generation-negative-bar__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.generation-negative-bar__title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 13px;
  color: var(--c-ink-primary);
}

.generation-negative-bar__preset {
  width: 220px;
  max-width: 100%;
}

.generation-negative-bar__actions {
  display: inline-flex;
  align-items: center;
  gap: 12px;
}

.generation-negative-bar__link {
  font-size: 12px;
  font-weight: 500;
  color: var(--c-accent-text);
}

.generation-negative-bar__link:hover {
  text-decoration: underline;
}

.generation-negative-bar__hint {
  margin: 0;
  font-size: 12px;
  color: var(--c-ink-muted);
}

/* 48px 单行紧凑参数条：将工具、候选数与宽高收拢于一行，保障 1280/1440 首屏直接看到候选图画廊首行。 */
.generation-param-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 8px;
  min-height: 46px;
  padding: 6px 12px;
  min-width: 0;
}

.generation-param-bar__item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.generation-param-bar__item--tool {
  width: 172px;
  max-width: 100%;
}

.generation-param-bar__item--tool :deep(.el-select) {
  width: 100%;
}

.generation-param-bar__label {
  color: var(--c-ink-secondary);
  font-size: 12px;
  white-space: nowrap;
}

.generation-param-bar__num {
  width: 72px;
}

.generation-param-bar__dims {
  flex-wrap: wrap;
  gap: 4px;
}

.generation-param-bar__dim {
  width: 68px;
}

.generation-param-bar__swap {
  padding: 4px 5px;
}

.generation-param-bar__presets {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 100%;
}

.generation-param-bar__ratio {
  width: 72px;
  max-width: 100%;
}

.generation-param-bar__tier {
  width: 96px;
  max-width: 100%;
}

.generation-param-bar__mp {
  padding: 1px 6px;
  border-radius: var(--radius-xs);
  border: 1px solid var(--c-border);
  background: var(--c-surface-subtle);
  color: var(--c-ink-secondary);
  font-size: 11px;
  line-height: 1.5;
  white-space: nowrap;
}

.generation-param-bar__mp.is-exceeded {
  border-color: var(--el-color-danger-light-5);
  background: var(--el-color-danger-light-9);
  color: var(--el-color-danger);
}

.generation-param-bar__times {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.generation-param-bar__hint {
  color: var(--c-ink-muted);
  font-size: 12px;
  white-space: nowrap;
}

.result-toolbar__count {
  font-size: 12px;
  white-space: nowrap;
}

.generation-param-bar__scope {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.generation-param-bar__right {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.params-summary-btn__meta {
  margin-left: 6px;
  color: var(--c-ink-muted);
  font-size: 11px;
  font-weight: 400;
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.generation-unified-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 8px 12px;
  min-width: 0;
}

.generation-view-tabs__group {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.generation-unified-bar__filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  flex: 1 1 280px;
  min-width: 0;
}

.generation-filter-search {
  width: 164px;
  max-width: 100%;
}

.generation-filter-status {
  width: 128px;
  max-width: 100%;
}

.generation-unified-bar__right {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.batch-select-popover {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.batch-select-popover__quick {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--c-border);
}

.batch-select-popover__label {
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 500;
}

.undo-choice-strip {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 6px 12px;
  border: 1px solid var(--c-accent-border);
  border-radius: var(--radius-sm);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-size: 12px;
}

.undo-choice-strip__actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.workspace-down {
  margin-left: 4px;
  font-size: 12px;
}

.generation-view-tabs__btn {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-height: 34px;
  padding: 6px 12px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--c-ink-secondary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}

.generation-view-tabs__btn:hover {
  background: var(--c-surface-subtle);
  color: var(--c-ink-primary);
}

.generation-view-tabs__btn.is-active {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-weight: 600;
}

.panel-header {
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}

.panel-header h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--c-ink-primary);
}

.muted {
  color: var(--c-ink-muted);
  font-size: 12px;
  overflow-wrap: anywhere;
}

.result-panel,
.consistency-panel {
  min-width: 0;
  padding: 16px;
}

.consistency-header__actions,
.consistency-meta,
.consistency-actions,
.consistency-task-meta,
.incomplete-tracks {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.consistency-content {
  display: grid;
  gap: 14px;
  margin-top: 14px;
}

.consistency-task-meta {
  color: var(--c-ink-muted);
  font-size: 13px;
  overflow-wrap: anywhere;
}

.track-error {
  margin: 0 0 10px;
  color: var(--c-job-failed-fg);
  line-height: 1.5;
  font-size: 13px;
  overflow-wrap: anywhere;
}

.consistency-tracks {
  display: grid;
  gap: 14px;
  min-width: 0;
}

.consistency-track {
  padding: 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
  min-width: 0;
}

.consistency-track__header,
.consistency-track__title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.consistency-track__header {
  justify-content: space-between;
  margin-bottom: 12px;
}

.consistency-track__title {
  font-size: 13px;
}

.consistency-track__title strong {
  font-size: 15px;
  color: var(--c-ink-primary);
}

.consistency-metrics {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.consistency-metric {
  display: grid;
  justify-items: start;
  align-content: space-between;
  gap: 10px;
  min-width: 0;
  padding: 12px;
  background: var(--c-surface);
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
}

.consistency-metric .metric-header {
  font-size: 12px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.consistency-metric .el-tag {
  font-size: 15px;
  font-weight: 600;
}

.consistency-meta :deep(.el-tag),
.incomplete-tracks :deep(.el-tag) {
  height: auto;
  min-height: 24px;
  white-space: normal;
}

.consistency-meta :deep(.el-tag__content),
.incomplete-tracks :deep(.el-tag__content) {
  white-space: normal;
  overflow-wrap: anywhere;
  line-height: 1.5;
}

.metric-header {
  border-bottom: 1px dotted currentColor;
  cursor: help;
}

.result-panel__header {
  margin-bottom: 10px;
}

.result-toolbar {
  margin-bottom: 12px;
  padding: 8px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.result-toolbar :deep(.el-input) {
  flex: 1 1 150px;
  min-width: 0;
  max-width: 200px;
}

.result-toolbar :deep(.el-select) {
  width: 124px;
}

.page-range-popover {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.page-range-popover__inputs {
  display: flex;
  align-items: center;
  gap: 6px;
}

.page-range-popover__inputs :deep(.el-input-number) {
  width: 68px;
}

.page-range-popover__sep {
  color: var(--c-ink-secondary);
  font-size: 12px;
}

.page-range-popover__hint {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.45;
}

.page-range-error {
  margin: 0;
  color: var(--c-job-failed-fg);
  font-size: 12px;
}

.page-result__mismatch {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 10px;
  margin: 0 0 10px;
  padding: 8px 10px;
  border: 1px solid var(--c-job-suspended-border);
  border-radius: var(--radius-sm);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
  font-size: 12px;
  line-height: 1.5;
}

.provenance-drawer-title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.35;
}

.page-results {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  align-items: stretch;
  gap: 14px;
}

.page-result {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
  transition: border-color 140ms ease;
}

.page-result--final {
  border-color: var(--c-job-succeeded-border);
}

.page-result__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  min-width: 0;
}

.page-result__title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.page-result__title h3 {
  margin: 0;
  display: inline-flex;
  align-items: center;
  line-height: 1;
}

.page-result__state {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 6px;
  border-radius: var(--radius-sm);
  font-size: 11px;
  font-weight: 500;
  line-height: 1;
  white-space: nowrap;
}

.page-result__state--final {
  border: 1px solid var(--c-job-succeeded-border);
  background: var(--c-job-succeeded-bg);
  color: var(--c-job-succeeded-fg);
}

.page-result__state--verify,
.page-result__state--warn {
  border: 1px solid var(--c-job-suspended-border);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
}

.page-result__state--pending {
  border: 1px solid var(--c-accent-border);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
}

.page-result__state--muted {
  border: 1px solid var(--c-border);
  background: var(--c-surface-subtle);
  color: var(--c-ink-muted);
}

.card-canvas {
  position: relative;
  display: block;
  width: 100%;
  aspect-ratio: 3 / 4;
  padding: 0;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: var(--c-surface-subtle);
  cursor: pointer;
}

.card-canvas:hover {
  border-color: var(--c-accent);
}

.card-canvas__img {
  width: 100%;
  height: 100%;
  display: block;
}

.card-canvas__count {
  position: absolute;
  top: 6px;
  right: 6px;
  padding: 2px 7px;
  border-radius: var(--radius-pill);
  background: rgba(255, 255, 255, 0.92);
  border: 1px solid var(--c-border);
  color: var(--c-ink-primary);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.3;
}

.mini-thumb-strip {
  display: flex;
  align-items: center;
  gap: 6px;
  overflow-x: auto;
  padding-bottom: 2px;
}

.mini-thumb {
  position: relative;
  flex: 0 0 36px;
  width: 36px;
  height: 48px;
  padding: 0;
  border: 1.5px solid var(--c-border);
  border-radius: var(--radius-xs);
  overflow: hidden;
  background: var(--c-surface-subtle);
  cursor: pointer;
}

.mini-thumb.is-active {
  border-color: var(--c-accent);
  box-shadow: 0 0 0 1px var(--c-accent-soft);
}

.mini-thumb.is-selected {
  border-color: var(--c-job-succeeded-fg);
}

.mini-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.mini-thumb__final-dot {
  position: absolute;
  bottom: 2px;
  right: 2px;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--c-job-succeeded-fg);
  border: 1px solid var(--c-surface);
}

.card-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-top: auto;
  padding-top: 2px;
}

.card-footer__meta {
  color: var(--c-ink-muted);
  font-size: 12px;
  white-space: nowrap;
}

.card-footer__actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.card-footer__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.page-result__empty-title {
  color: var(--c-ink-secondary);
  font-size: 13px;
  font-weight: 500;
}

.page-result__empty-sub {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.script-prompt-drawer {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.script-prompt-drawer__meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.script-prompt-drawer__block h4 {
  margin: 0 0 6px;
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
}

.script-prompt-drawer__block p {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.script-prompt-drawer__code {
  margin: 0;
  padding: 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
  color: var(--c-ink-primary);
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.page-result__empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  width: 100%;
  aspect-ratio: 3 / 4;
  padding: 16px;
  border: 1px dashed var(--c-border-strong);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
  color: var(--c-ink-muted);
  font-size: 13px;
  text-align: center;
}

.page-prompt {
  margin-bottom: 12px;
  font-size: 12px;
  color: var(--c-ink-muted);
}

.page-prompt summary {
  cursor: pointer;
  line-height: 1.6;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.page-prompt summary span {
  margin-left: 8px;
  overflow-wrap: anywhere;
}

.page-prompt p {
  padding: 10px 12px;
  margin: 6px 0 0;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
  color: var(--c-ink-secondary);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.6;
}

.image-strip {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 220px), 1fr));
  justify-content: start;
  gap: 12px;
  align-items: start;
}

.image-strip--single {
  grid-template-columns: minmax(0, 1fr);
}

.image-card {
  min-width: 0;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  overflow: hidden;
  background: var(--c-surface);
}

.image-card--selected {
  border-color: var(--c-job-succeeded-fg);
  box-shadow: 0 0 0 1px var(--c-job-succeeded-border);
}

.image-card__img {
  width: 100%;
  aspect-ratio: 3 / 4;
  display: block;
  background: var(--c-surface-subtle);
}

.image-card__actions {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  min-width: 0;
}

.image-card__bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}

.image-card__meta {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: 11px;
  color: var(--c-ink-muted);
  line-height: 1.3;
}

.image-card__meta-id {
  font-weight: 600;
  color: var(--c-ink-secondary);
}

/* 防止“最终图”徽标或“设为终稿”按钮在窄列下被压缩裁切。 */
.image-card__selection {
  flex-shrink: 0;
  width: auto;
  white-space: nowrap;
}

.image-card__selection--tag {
  height: 24px;
  padding: 0 8px;
}

.image-card__secondary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px;
  padding-top: 6px;
  border-top: 1px solid var(--c-border);
}

.image-card__actions .el-button + .el-button {
  margin-left: 0;
}

.result-pagination {
  display: flex;
  justify-content: flex-end;
  padding-top: 14px;
}

.result-pagination :deep(.el-pagination) {
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}

.detail-image {
  display: flex;
  justify-content: center;
  width: 100%;
  max-height: 76vh;
  overflow: hidden;
  border: 1px solid var(--c-border);
  background: var(--c-surface-subtle);
  border-radius: var(--radius-md);
}

.detail-image :deep(.el-image__inner) {
  width: auto;
  max-width: 100%;
  max-height: 76vh;
  object-fit: contain;
}

.image-meta {
  max-height: 200px;
  overflow: auto;
  overscroll-behavior: contain;
  white-space: pre-wrap;
  word-break: break-word;
}

.provenance-content {
  min-height: 180px;
}

.provenance-content pre {
  max-height: 360px;
  overflow: auto;
  overscroll-behavior: contain;
  padding: 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
  color: var(--c-ink-primary);
  font-family: var(--font-mono);
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-word;
}

.promotion-form {
  margin-top: 12px;
}

.promotion-form__grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

:deep(.image-detail-dialog .el-dialog__body) {
  max-height: calc(100dvh - 140px);
  overflow: auto;
}

@container (min-width: 720px) {
  .page-results {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@container (min-width: 1080px) {
  .page-results {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@container (min-width: 1440px) {
  .page-results {
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }
}

@media (min-width: 1680px) {
  .context-select--task {
    width: 340px;
  }

  .generation-param-bar__item--tool {
    width: 260px;
  }
}

@media (max-width: 1439.98px) {
  .generation-param-bar {
    gap: 8px 10px;
  }
}

@media (max-width: 1023.98px) {
  .consistency-metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .generation-param-bar__right {
    margin-left: 0;
  }
}

@media (max-width: 767.98px) {
  .context-select--task,
  .context-select--batch,
  .generation-param-bar__item--tool {
    width: 100%;
  }

  .result-panel,
  .consistency-panel {
    padding: 12px;
  }

  .page-result,
  .consistency-track {
    padding: 12px;
  }

  .consistency-metrics,
  .promotion-form__grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .result-toolbar :deep(.el-input),
  .result-toolbar :deep(.el-select) {
    width: 100%;
    max-width: none;
    flex-basis: 100%;
  }

  .result-toolbar .workspace-toolbar__spacer {
    display: none;
  }

  .result-pagination {
    justify-content: center;
  }

  .page-prompt summary span {
    display: none;
  }
}

:global(.scope-confirm-dialog .el-dialog__header) {
  margin-right: 0;
  padding: 16px 20px 14px;
  border-bottom: 1px solid var(--c-border-subtle);
}

:global(.scope-confirm-dialog .el-dialog__title) {
  font-size: 16px;
  line-height: 1.35;
}

:global(.scope-confirm-dialog .el-dialog__body) {
  padding: 16px 20px;
}

:global(.scope-confirm-dialog .el-dialog__footer) {
  padding: 12px 20px 16px;
  border-top: 1px solid var(--c-border-subtle);
}

.scope-confirm {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.scope-confirm__summary {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.scope-confirm__headline {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.scope-confirm__mode {
  display: inline-flex;
  align-items: center;
  padding: 1px 8px;
  border: 1px solid var(--c-accent-border);
  border-radius: var(--radius-sm);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-size: 12px;
  font-weight: 600;
  line-height: 1.5;
}

.scope-confirm__count {
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.35;
}

.scope-confirm__spec {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.45;
}

.scope-confirm__alert {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  padding: 8px 11px;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  font-size: 12.5px;
  line-height: 1.5;
}

.scope-confirm__alert .el-icon {
  flex-shrink: 0;
  margin-top: 2px;
}

.scope-confirm__alert--warning {
  border-color: var(--c-job-suspended-border);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
}

.scope-confirm__alert--danger {
  border-color: var(--c-job-failed-border);
  background: var(--c-job-failed-bg);
  color: var(--c-job-failed-fg);
}

.scope-confirm__note {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 12.5px;
  line-height: 1.55;
}

.scope-confirm__note .el-icon {
  flex-shrink: 0;
  margin-top: 3px;
}
</style>
