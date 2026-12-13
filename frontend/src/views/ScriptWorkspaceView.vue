<script setup lang="ts">
import {
  ArrowRight,
  Delete,
  Document,
  EditPen,
  MoreFilled,
  Plus,
  Refresh,
  Search,
  Setting,
  Tickets,
  View,
  WarningFilled,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, unref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter, type LocationQueryRaw, type RouteLocationRaw } from 'vue-router'

import { ApiError, apiErrorMessage } from '@/api/errors'
import { listImageSpecs, type ImageSpec } from '@/api/imageSpecs'
import { isActiveJobStatus, type BackgroundJob, type JobStatus, type JobStreamEvent } from '@/api/jobs'
import { resolveOutlineSession, type OutlineVersion } from '@/api/outline'
import type { Project } from '@/api/projects'
import {
  clearPageScript,
  continueScriptGeneration,
  createPageScript,
  deleteAllProjectPages,
  deleteScriptTaskSections,
  listProjectScriptTasks,
  listScriptTaskCharacters,
  listScriptTaskPages,
  listScriptTaskScenes,
  listScriptTaskSections,
  reviewScriptPages,
  startBatchScriptGeneration,
  updatePageScript,
  type SceneConditions,
  type ScriptCharacter,
  type ScriptPage,
  type ScriptScene,
  type ScriptSection,
  type ScriptTask,
} from '@/api/scripts'
import { listLLMConfigs } from '@/api/settings'
import JobInlineBanner from '@/components/jobs/JobInlineBanner.vue'
import ProjectManagerDialog from '@/components/layout/ProjectManagerDialog.vue'
import { buildSettingsTabLocation } from '@/components/layout/shellNavigation'
import { isActiveLlmConfigReady } from '@/components/outline/outlineUi'
import ScriptPageDetailDrawer from '@/components/scripts/ScriptPageDetailDrawer.vue'
import ScriptPageEditorDrawer from '@/components/scripts/ScriptPageEditorDrawer.vue'
import ScriptProgressDrawer, {
  type ScriptTimelineEvent,
} from '@/components/scripts/ScriptProgressDrawer.vue'
import ScriptRunConfigDrawer from '@/components/scripts/ScriptRunConfigDrawer.vue'
import {
  buildScriptStageItems,
  formatFolioList,
  isPageDownstreamAffected,
  normalizeDialogueForEditor,
  parsePositiveQueryInt,
  parseScriptStatusFilter,
  parseScriptTab,
  parseSearchQuery,
  type ScriptEditorFormState,
  type ScriptPageStatusFilter,
  type ScriptWorkspaceTab,
} from '@/components/scripts/scriptUi'
import EmptyGuidance from '@/components/workspace/EmptyGuidance.vue'
import PageFolioBadge from '@/components/workspace/PageFolioBadge.vue'
import StageStatusStrip from '@/components/workspace/StageStatusStrip.vue'
import WorkspaceContextBar from '@/components/workspace/WorkspaceContextBar.vue'
import { useJob } from '@/composables/useJob'
import {
  applyScriptRunToTask,
  createScriptRunState,
  mergeScriptPages,
  mergeScriptSections,
  reduceScriptRunEvent,
  type ScriptJobKind,
  type ScriptRunState,
} from '@/runs/scriptGeneration'
import { useActivityCenterStore } from '@/stores/activityCenter'
import { useJobsStore } from '@/stores/jobs'
import { useProjectContextStore } from '@/stores/projectContext'
import { formatLocalDateTime, formatLocalNowTime } from '@/utils/datetime'
import { normalizeActivityStatus } from '@/utils/workspaceActivity'

type TimelineLevel = 'primary' | 'success' | 'warning' | 'danger' | 'info'

const route = useRoute()
const router = useRouter()
const { locale, t } = useI18n()

const isZhLocale = computed(() => locale.value.toLowerCase().startsWith('zh'))
const listSeparator = computed(() => (isZhLocale.value ? '、' : ', '))
const semicolonSeparator = computed(() => (isZhLocale.value ? '；' : '; '))
const colonSeparator = computed(() => (isZhLocale.value ? '：' : ': '))
const projectContext = useProjectContextStore()
const activityCenter = useActivityCenterStore()
const jobsStore = useJobsStore()
const { selectedProjectId, projects, loadingProjects } = storeToRefs(projectContext)

const outlineVersions = ref<OutlineVersion[]>([])
const scriptTasks = ref<ScriptTask[]>([])
const sections = ref<ScriptSection[]>([])
const scenes = ref<ScriptScene[]>([])
const visualCharacters = ref<ScriptCharacter[]>([])
const pages = ref<ScriptPage[]>([])
const taskImageSpecs = ref<ImageSpec[]>([])
const editedDownstreamStalePageNos = ref<number[]>([])
const staleBannerDismissed = ref(false)
const llmConfigMissing = ref(false)
const projectManagerVisible = ref(false)

const selectedOutlineVersionId = ref<number | null>(null)
const selectedTaskId = ref<number | null>(null)
const unavailableTaskId = ref<number | null>(null)
const selectedSectionNo = ref<number | null>(parsePositiveQueryInt(route.query.section))

// 生成配置与运行日志收拢至右侧抽屉。
const configurationExpanded = ref(false)
const progressDrawerVisible = ref(false)

const totalPages = ref(12)
const userRequirement = ref('')
const localProgressEvents = ref<ScriptTimelineEvent[]>([])
const selectedPage = ref<ScriptPage | null>(null)
const detailVisible = ref(false)
const scriptDialogVisible = ref(false)
const scriptDialogMode = ref<'create' | 'edit'>('create')
const scriptFormPageNo = ref(1)
const editingPageId = ref<number | null>(null)
const scriptEditorRef = ref<{ syncBaseline: () => void } | null>(null)

const scriptForm = reactive<ScriptEditorFormState>({
  scene_id: null,
  character_ids: [],
  scene_conditions: { time_of_day: '', weather: '', lighting: '', atmosphere: '' },
  summary: '',
  characters: '',
  clothing: '',
  scene: '',
  composition: '',
  character_action: '',
  dialogue: '',
})
const savingScript = ref(false)

const loadingOutlineVersions = ref(false)
const loadingTasks = ref(false)
const loadingSections = ref(false)
const loadingVisualSettings = ref(false)
const loadingPages = ref(false)
const submittingGeneration = ref(false)
const submittingContinue = ref(false)
const submittingReview = ref(false)
const suspendingJob = ref(false)
const lastSubmittedAction = ref<'batch' | 'continue' | 'review'>('batch')
const needsOutline = ref(false)
const eventSequence = ref(1)

const activeScriptTab = ref<ScriptWorkspaceTab>(parseScriptTab(route.query.tab))
const pageSearch = ref(parseSearchQuery(route.query.q))
const pageStatusFilter = ref<ScriptPageStatusFilter>(parseScriptStatusFilter(route.query.status))
const pageTablePage = ref(1)
const pageTablePageSize = ref(20)

// 4 档断点：<768px 切卡片视图；768–1023px 精简更新时间列避免窄屏挤压。
const isMobileViewport = ref(false)
const isCompactTableViewport = ref(false)
let mobileMediaQuery: MediaQueryList | null = null
let compactTableMediaQuery: MediaQueryList | null = null

const syncViewportMedia = () => {
  if (mobileMediaQuery) isMobileViewport.value = mobileMediaQuery.matches
  if (compactTableMediaQuery) isCompactTableViewport.value = compactTableMediaQuery.matches
}

const selectedProject = computed(() =>
  projects.value.find((project) => project.id === selectedProjectId.value),
)

const rawCurrentTask = computed(
  () => scriptTasks.value.find((task) => task.id === selectedTaskId.value) ?? null,
)
const selectedOutlineVersion = computed(
  () =>
    outlineVersions.value.find((version) => version.version_id === selectedOutlineVersionId.value) ??
    null,
)
const isSelectedOutlineConfirmed = computed(() => Boolean(selectedOutlineVersion.value?.confirmed_at))

const latestJobKindForSelectedTask = (): ScriptJobKind | null => {
  if (selectedTaskId.value === null) return null
  const kind = jobsStore.getLatestJobForTarget('script_generation_task', selectedTaskId.value)?.kind
  return kind === 'script_review' || kind === 'script_generation' ? kind : null
}

let lastStructureRevision = 0
let viewMounted = true
let jobFinalizing = false
let lastNotifiedTerminalJobId: number | null = null
let submittedTaskSwitchingId: number | null = null
let specsRequest = 0

const scriptJob = useJob<ScriptRunState>('script_generation_task', selectedTaskId, {
  reducer: reduceScriptRunEvent,
  initialState: () => createScriptRunState(rawCurrentTask.value, latestJobKindForSelectedTask()),
  autoDiscover: false,
  enabled: () => selectedTaskId.value !== null,
  onEvent: (_event, currentJob, nextState) => {
    handleJobStreamEvent(_event, currentJob, nextState)
  },
  onDone: (finishedJob, finalState) => {
    void handleJobDone(finishedJob, finalState)
  },
  onError: (error) => {
    handleJobStreamError(error)
  },
})

const activeJobOnSelectedTask = computed<BackgroundJob | null>(() => {
  if (selectedTaskId.value === null) return null
  const storeActive = jobsStore.getActiveJobForTarget('script_generation_task', selectedTaskId.value)
  if (storeActive) return storeActive
  const current = scriptJob.job.value
  return current && isActiveJobStatus(current.status) ? current : null
})

const selectedTaskHasActiveJob = computed(
  () => activeJobOnSelectedTask.value !== null || scriptJob.isActive.value,
)

const currentJobKind = computed<ScriptJobKind | null>(() => {
  const kind = activeJobOnSelectedTask.value?.kind ?? scriptJob.job.value?.kind ?? null
  return kind === 'script_review' || kind === 'script_generation' ? kind : null
})

const currentTask = computed<ScriptTask | null>(() => {
  const base = rawCurrentTask.value
  if (!base) return null
  if (!scriptJob.isActive.value || currentJobKind.value === 'script_review') return base
  return applyScriptRunToTask(base, scriptJob.state.value)
})

const mergedSections = computed<ScriptSection[]>(() =>
  scriptJob.isActive.value
    ? mergeScriptSections(sections.value, scriptJob.state.value.sectionsById, selectedTaskId.value)
    : sections.value,
)

const mergedPages = computed<ScriptPage[]>(() =>
  scriptJob.isActive.value
    ? mergeScriptPages(
        pages.value,
        scriptJob.state.value.pagesById,
        selectedProjectId.value,
        selectedTaskId.value,
      )
    : pages.value,
)

const sortedPages = computed(() =>
  [...mergedPages.value].sort((left, right) => left.page_no - right.page_no),
)

const displayedPages = computed(() => {
  if (selectedSectionNo.value === null) {
    return sortedPages.value
  }
  return sortedPages.value.filter((page) => page.section_no === selectedSectionNo.value)
})

const filteredPages = computed(() => {
  const query = pageSearch.value.trim().toLowerCase()
  return displayedPages.value.filter((page) => {
    const statusMatches =
      pageStatusFilter.value === 'all' ||
      (pageStatusFilter.value === 'passed' && page.script_review_status === 'passed') ||
      (pageStatusFilter.value === 'pending' &&
        page.summary !== null &&
        !['passed', 'failed'].includes(page.script_review_status)) ||
      (pageStatusFilter.value === 'failed' && page.script_review_status === 'failed') ||
      (pageStatusFilter.value === 'manual' &&
        page.script_source === 'manual' &&
        Boolean(page.summary))
    if (!statusMatches) return false
    if (!query) return true
    return [page.page_no, page.summary, page.scene, page.characters, page.dialogue]
      .filter((value) => value !== null)
      .some((value) => String(value).toLowerCase().includes(query))
  })
})

const paginatedPages = computed(() => {
  const start = (pageTablePage.value - 1) * pageTablePageSize.value
  return filteredPages.value.slice(start, start + pageTablePageSize.value)
})

const hasActivePageFilters = computed(
  () =>
    pageSearch.value.trim().length > 0 ||
    pageStatusFilter.value !== 'all' ||
    selectedSectionNo.value !== null,
)

const taskTotalPages = computed(() => {
  if (currentTask.value === null) return totalPages.value
  return currentTask.value.mode === 'single' ? 1 : currentTask.value.total_pages
})
const completedPageCount = computed(
  () => mergedPages.value.filter((page) => page.script_review_status === 'passed').length,
)
const failedPageCount = computed(
  () => mergedPages.value.filter((page) => page.script_review_status === 'failed').length,
)
const manualPendingPages = computed(() =>
  mergedPages.value.filter(
    (page) =>
      page.script_source === 'manual' &&
      Boolean(page.summary) &&
      page.script_review_status !== 'passed',
  ),
)
const completionPercentage = computed(() => {
  if (currentTask.value === null || taskTotalPages.value <= 0) {
    return 0
  }
  return Math.min(100, Math.round((completedPageCount.value / taskTotalPages.value) * 100))
})

const activeProgressPercentage = computed(() => {
  if (selectedTaskHasActiveJob.value && scriptJob.state.value.total > 0) {
    return scriptJob.state.value.percentage
  }
  return completionPercentage.value
})

const activeProgressSummary = computed(() => {
  if (selectedTaskHasActiveJob.value && currentJobKind.value === 'script_review') {
    const processed = scriptJob.state.value.completed + scriptJob.state.value.failed
    const total = scriptJob.state.value.total || pendingReviewCount.value
    return t('scripts.taskProgress.completed', { completed: processed, total }, total)
  }
  return t(
    'scripts.taskProgress.completed',
    { completed: completedPageCount.value, total: taskTotalPages.value },
    taskTotalPages.value,
  )
})

const currentTaskErrorMessage = computed<string | null>(() => {
  const task = currentTask.value
  if (!task || selectedTaskHasActiveJob.value) return null
  if (!['failed', 'suspended'].includes(task.status)) return null
  if (task.error_code) {
    const key = `backendErrors.${task.error_code}`
    const translated = t(key)
    if (translated !== key) return translated
    return task.error_message || task.error_code
  }
  return task.error_message || null
})

const expandedCharacterGroups = ref<string[]>([])
const groupedVisualCharacters = computed(() => {
  const groups = new Map<
    string,
    {
      character_key: string
      name: string
      items: ScriptCharacter[]
    }
  >()

  const sortedCharacters = [...visualCharacters.value].sort((left, right) => {
    const keyOrder = left.character_key.localeCompare(right.character_key)
    if (keyOrder !== 0) {
      return keyOrder
    }
    return (left.section_no ?? 0) - (right.section_no ?? 0)
  })

  for (const character of sortedCharacters) {
    const group = groups.get(character.character_key) ?? {
      character_key: character.character_key,
      name: character.name,
      items: [],
    }
    if (!group.name && character.name) {
      group.name = character.name
    }
    group.items.push(character)
    groups.set(character.character_key, group)
  }

  return [...groups.values()]
})

const activeScriptJobs = computed<BackgroundJob[]>(() => {
  const list = unref(jobsStore.activeJobs) as BackgroundJob[]
  return list.filter((item) => item.target_type === 'script_generation_task')
})
const otherActiveScriptJob = computed<BackgroundJob | null>(
  () => activeScriptJobs.value.find((item) => item.target_id !== selectedTaskId.value) ?? null,
)
const projectHasActiveScriptJob = computed(() =>
  activeScriptJobs.value.some((item) => item.project_id === selectedProjectId.value),
)

const anySubmitting = computed(
  () => submittingGeneration.value || submittingContinue.value || submittingReview.value,
)
const generatingBatch = computed(
  () =>
    submittingGeneration.value ||
    (selectedTaskHasActiveJob.value &&
      currentJobKind.value === 'script_generation' &&
      lastSubmittedAction.value !== 'continue'),
)
const continuingBatch = computed(
  () =>
    submittingContinue.value ||
    (selectedTaskHasActiveJob.value &&
      currentJobKind.value === 'script_generation' &&
      lastSubmittedAction.value === 'continue'),
)
const reviewingPages = computed(
  () =>
    submittingReview.value ||
    (selectedTaskHasActiveJob.value && currentJobKind.value === 'script_review'),
)

const canGenerate = computed(
  () =>
    selectedProjectId.value !== null &&
    selectedOutlineVersionId.value !== null &&
    isSelectedOutlineConfirmed.value &&
    !llmConfigMissing.value &&
    !needsOutline.value &&
    !loadingOutlineVersions.value &&
    !loadingTasks.value &&
    !anySubmitting.value &&
    !selectedTaskHasActiveJob.value,
)

const generationDisabled = computed(() => !canGenerate.value)
const canEditScripts = computed(
  () =>
    selectedProjectId.value !== null &&
    selectedTaskId.value !== null &&
    !anySubmitting.value &&
    !selectedTaskHasActiveJob.value &&
    currentTask.value?.status !== 'pending' &&
    currentTask.value?.status !== 'running',
)
const canDeleteTaskSections = computed(
  () => canEditScripts.value && mergedSections.value.length > 0,
)
const canDeleteAllScripts = computed(
  () => canEditScripts.value && !projectHasActiveScriptJob.value && mergedPages.value.length > 0,
)
const pendingReviewCount = computed(
  () =>
    mergedPages.value.filter(
      (page) => page.summary !== null && page.script_review_status !== 'passed',
    ).length,
)
const canReviewPages = computed(
  () =>
    currentTask.value?.status === 'succeeded' &&
    pendingReviewCount.value > 0 &&
    !llmConfigMissing.value &&
    !anySubmitting.value &&
    !selectedTaskHasActiveJob.value,
)
const canReviewManualPages = computed(
  () =>
    currentTask.value?.status === 'succeeded' &&
    manualPendingPages.value.length > 0 &&
    !llmConfigMissing.value &&
    !anySubmitting.value &&
    !selectedTaskHasActiveJob.value,
)
const canContinueBatch = computed(
  () =>
    currentTask.value !== null &&
    ['batch', 'single'].includes(currentTask.value.mode) &&
    ['suspended', 'failed'].includes(currentTask.value.status) &&
    !llmConfigMissing.value &&
    !anySubmitting.value &&
    !selectedTaskHasActiveJob.value,
)
const canSuspendCurrentJob = computed(() => selectedTaskHasActiveJob.value)

const editingPage = computed<ScriptPage | null>(() => {
  if (scriptDialogMode.value !== 'edit') return null
  if (editingPageId.value !== null) {
    return mergedPages.value.find((page) => page.id === editingPageId.value) ?? null
  }
  return mergedPages.value.find((page) => page.page_no === scriptFormPageNo.value) ?? null
})

// 汇总本任务所有下游已过期页码（服务端 spec_stale + 本次手工修改已触达页）。
const staleDownstreamPageNos = computed<number[]>(() => {
  const pageSet = new Set<number>(editedDownstreamStalePageNos.value)
  for (const spec of taskImageSpecs.value) {
    if (spec.spec_stale && Number.isInteger(spec.page_no) && spec.page_no > 0) {
      pageSet.add(spec.page_no)
    }
  }
  return [...pageSet].sort((a, b) => a - b)
})

const visualSettingsHandoffLocation = computed<RouteLocationRaw | null>(() => {
  if (selectedProjectId.value === null) return null
  return {
    path: '/visual-settings',
    query: {
      project_id: String(selectedProjectId.value),
      ...(selectedTaskId.value !== null ? { script_task_id: String(selectedTaskId.value) } : {}),
    },
  }
})

const imageSpecsRecompileLocation = computed<RouteLocationRaw | null>(() => {
  if (selectedProjectId.value === null) return null
  return {
    path: '/image-specs',
    query: {
      project_id: String(selectedProjectId.value),
      ...(selectedTaskId.value !== null ? { script_task_id: String(selectedTaskId.value) } : {}),
    },
  }
})

const settingsApiLocation = computed<RouteLocationRaw>(() =>
  buildSettingsTabLocation('api', route.path, route.fullPath, route.query.return_to),
)

const activeBannerStatus = computed<JobStatus | null>(() => {
  if (selectedTaskHasActiveJob.value) {
    const rawStatus = activeJobOnSelectedTask.value?.status ?? scriptJob.status.value
    if (rawStatus === 'queued' || rawStatus === 'running') return rawStatus
    return 'running'
  }
  if (currentTask.value?.status === 'suspended') return 'suspended'
  if (currentTask.value?.status === 'failed') return 'failed'
  return null
})

const showInlineJobBanner = computed(
  () =>
    selectedTaskHasActiveJob.value ||
    (currentTask.value !== null && ['suspended', 'failed'].includes(currentTask.value.status)),
)

const inlineBannerTitle = computed(() => {
  if (selectedTaskHasActiveJob.value) {
    if (currentJobKind.value === 'script_review') return t('scripts.banner.reviewingTitle')
    if (lastSubmittedAction.value === 'continue') return t('scripts.banner.continuingTitle')
    return t('scripts.banner.generatingTitle')
  }
  if (currentTask.value?.status === 'suspended') return t('scripts.banner.suspendedTitle')
  return t('scripts.banner.failedTitle')
})

const progressDrawerStatus = computed<JobStatus | null>(() => {
  if (activeBannerStatus.value) return activeBannerStatus.value
  if (currentTask.value?.status === 'succeeded') return 'succeeded'
  return null
})

const formatDateTime = (value: string) =>
  formatLocalDateTime(value, locale.value, {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })

const nowLabel = () => formatLocalNowTime(locale.value)

const scriptSummary = (summary: string | null) => {
  if (!summary) {
    return t('scripts.pages.noScript')
  }
  const compact = summary.replace(/\s+/g, ' ').trim()
  return compact.length > 104 ? `${compact.slice(0, 104)}…` : compact
}

const resetScriptForm = () => {
  scriptForm.scene_id = null
  scriptForm.character_ids = []
  scriptForm.scene_conditions = { time_of_day: '', weather: '', lighting: '', atmosphere: '' }
  scriptForm.summary = ''
  scriptForm.characters = ''
  scriptForm.clothing = ''
  scriptForm.scene = ''
  scriptForm.composition = ''
  scriptForm.character_action = ''
  scriptForm.dialogue = ''
}

const fillScriptForm = (page: ScriptPage) => {
  scriptForm.scene_id = page.scene_id ?? null
  scriptForm.character_ids = pageCharacterBindings(page).map((character) => character.id)
  scriptForm.scene_conditions = { ...pageConditions(page) }
  scriptForm.summary = page.summary ?? ''
  scriptForm.characters = page.characters ?? ''
  scriptForm.clothing = page.clothing ?? ''
  scriptForm.scene = page.scene ?? ''
  scriptForm.composition = page.composition ?? ''
  scriptForm.character_action = page.character_action ?? ''
  scriptForm.dialogue = normalizeDialogueForEditor(page.dialogue)
}

const buildScriptPayload = () => ({
  ...(scriptForm.scene_id !== null ? { scene_id: scriptForm.scene_id } : {}),
  character_ids: [...scriptForm.character_ids],
  scene_conditions: { ...scriptForm.scene_conditions },
  summary: scriptForm.summary.trim(),
  characters: scriptForm.characters.trim(),
  clothing: scriptForm.clothing.trim(),
  scene: scriptForm.scene.trim(),
  composition: scriptForm.composition.trim(),
  character_action: scriptForm.character_action.trim(),
  dialogue: scriptForm.dialogue.trim(),
})

const requiredScriptFieldsFilled = () =>
  Boolean(
    scriptForm.summary.trim() &&
      scriptForm.characters.trim() &&
      scriptForm.clothing.trim() &&
      scriptForm.scene.trim() &&
      scriptForm.composition.trim() &&
      scriptForm.character_action.trim(),
  )

const pageCharacterBindings = (page: ScriptPage) =>
  page.character_bindings ??
  visualCharacters.value.filter(
    (character) =>
      character.section_id === page.section_id &&
      (page.character_keys ?? []).includes(character.character_key),
  )

const pageSceneName = (page: ScriptPage) =>
  page.reference_subject_name ||
  page.scene_name ||
  scenes.value.find((scene) => scene.id === page.scene_id)?.name ||
  t('scripts.bindings.unbound')

const pageConditions = (page: ScriptPage): SceneConditions => {
  const scene = scenes.value.find((item) => item.id === page.scene_id)
  return (
    page.scene_conditions ?? {
      time_of_day: scene?.time_of_day || '',
      weather: scene?.weather || '',
      lighting: scene?.lighting || '',
      atmosphere: '',
    }
  )
}

const pageCharacterDetails = (page: ScriptPage) =>
  pageCharacterBindings(page)
    .map((binding) => visualCharacters.value.find((character) => character.id === binding.id))
    .filter((character): character is ScriptCharacter => Boolean(character))

const pageSceneDetails = (page: ScriptPage) =>
  scenes.value.find((scene) => scene.id === page.scene_id) ?? null

const editorSection = computed(() =>
  scriptDialogMode.value === 'edit'
    ? mergedSections.value.find(
        (section) =>
          section.id ===
          mergedPages.value.find((page) => page.page_no === scriptFormPageNo.value)?.section_id,
      )
    : mergedSections.value.find(
        (section) =>
          section.page_start <= scriptFormPageNo.value && section.page_end >= scriptFormPageNo.value,
      ),
)
const editorCharacters = computed(() =>
  visualCharacters.value.filter((character) => character.section_id === editorSection.value?.id),
)

watch(scriptFormPageNo, () => {
  if (scriptDialogMode.value !== 'create') return
  const allowed = new Set(editorCharacters.value.map((character) => character.id))
  scriptForm.character_ids = scriptForm.character_ids.filter((id) => allowed.has(id))
})

const reviewStatusLabel = (status: string) => {
  const key = `scripts.reviewStatus.${status}`
  const translated = t(key)
  return translated === key ? status : translated
}

const reviewStatusTagType = (status: string): 'success' | 'danger' | 'warning' | 'info' => {
  if (status === 'passed') return 'success'
  if (status === 'failed') return 'danger'
  if (status === 'reviewing') return 'warning'
  return 'info'
}

const sectionStatusLabel = (status: string) => {
  const key = `scripts.sectionStatus.${status}`
  const translated = t(key)
  return translated === key ? status : translated
}

const sectionStatusTagType = (status: string): 'success' | 'danger' | 'warning' => {
  if (status === 'completed') return 'success'
  if (status === 'failed') return 'danger'
  return 'warning'
}

const outlineStatusLabel = (status: string) => {
  const key = `outline.versionStatus.${status}`
  const translated = t(key)
  return translated === key ? status : translated
}

const outlineVersionLabel = (version: OutlineVersion) =>
  `v${version.version_no} · ${outlineStatusLabel(version.status)} · ${
    version.confirmed_at ? t('scripts.config.outlineConfirmed') : t('scripts.config.outlineUnconfirmed')
  } · ${formatDateTime(version.created_at)}`

const taskStatusLabel = (status: string) => {
  const key = `scripts.taskStatus.${status}`
  const translated = t(key)
  return translated === key ? status : translated
}

const taskModeLabel = (mode: string) => {
  const key = `scripts.taskMode.${mode}`
  const translated = t(key)
  return translated === key ? mode : translated
}

const scriptTaskLabel = (task: ScriptTask) =>
  `#${task.id} · ${taskModeLabel(task.mode)} · ${taskStatusLabel(task.status)} · ${t(
    'scripts.config.pagesCount',
    { count: task.total_pages },
    task.total_pages,
  )} · ${formatDateTime(task.updated_at)}`

const sectionPageRange = (section: ScriptSection) =>
  `${t('scripts.pages.pageNoPrefix')}${section.page_start}-${section.page_end}${t('scripts.pages.pageNoSuffix')}`

const firstMissingPageNo = () => {
  if (currentTask.value?.mode === 'single' && currentTask.value.target_page_no !== null) {
    return currentTask.value.target_page_no
  }
  const total = currentTask.value?.total_pages ?? totalPages.value
  const completed = new Set(
    mergedPages.value.filter((page) => page.summary).map((page) => page.page_no),
  )
  for (let pageNo = 1; pageNo <= total; pageNo += 1) {
    if (!completed.has(pageNo)) {
      return pageNo
    }
  }
  return Math.min(total + 1, 300)
}

const parseFiniteInteger = (value: unknown): number | null => {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && /^\d+$/.test(value.trim())) return Number(value.trim())
  return null
}

// SSE 事件数据来源不完全一致，这里统一提取最有用的信息写入时间线。
const describePayload = (event: string, payload: Record<string, unknown>) => {
  if (typeof payload.code === 'string') {
    const key = `backendEvents.${payload.code}`
    const numericCount = parseFiniteInteger(payload.count)
    const numericOutfitCount = parseFiniteInteger(payload.outfit_count)
    const numericSceneCount = parseFiniteInteger(payload.scene_count)
    const outfitCount =
      numericOutfitCount !== null
        ? t('backendEvents.script.visual_settings.outfitCount', { count: numericOutfitCount })
        : String(payload.outfit_count ?? '-')
    const sceneCount =
      numericSceneCount !== null
        ? t('backendEvents.script.visual_settings.sceneCount', { count: numericSceneCount })
        : String(payload.scene_count ?? '-')
    const eventParams = {
      attempt: String(payload.attempt ?? '-'),
      sectionNo: String(payload.section_no ?? '-'),
      pageNo: String(payload.page_no ?? '-'),
      pageStart: String(payload.page_start ?? '-'),
      pageEnd: String(payload.page_end ?? '-'),
      count: numericCount ?? String(payload.count ?? '-'),
      outfitCount,
      sceneCount,
    }
    const translated = t(key, eventParams, numericCount ?? 2)
    if (translated !== key) {
      return translated
    }
    const errorKey = `backendErrors.${payload.code}`
    const errorParams =
      payload.error_params &&
      typeof payload.error_params === 'object' &&
      !Array.isArray(payload.error_params)
        ? (payload.error_params as Record<string, unknown>)
        : {}
    const errorText = t(errorKey, errorParams)
    if (errorText !== errorKey) {
      return errorText
    }
  }
  if (event === 'task') {
    return `#${String(payload.task_id ?? '-')}: ${String(payload.status ?? '-')}`
  }
  if (event === 'page') {
    const page = payload.page as ScriptPage | undefined
    const pageNo = String(page?.page_no ?? payload.page_no ?? '-')
    if (payload.action === 'created') {
      return t('scripts.events.pageCreated', { pageNo })
    }
    if (payload.action === 'updated') {
      const revisionNote = String(payload.revision_note ?? '')
      return revisionNote
        ? t('scripts.events.pageUpdatedWithNote', { pageNo, revisionNote })
        : t('scripts.events.pageUpdated', { pageNo })
    }
    return `${t('scripts.pages.pageNoPrefix')}${pageNo}${t('scripts.pages.pageNoSuffix')}`
  }
  if (event === 'section_pages') {
    const section = payload.section as Record<string, unknown> | undefined
    const pageCount = Array.isArray(payload.pages) ? payload.pages.length : 0
    return t(
      'scripts.events.sectionPagesSaved',
      {
        sectionNo: String(section?.section_no ?? '-'),
        pageStart: String(section?.page_start ?? '-'),
        pageEnd: String(section?.page_end ?? '-'),
        count: pageCount,
      },
      pageCount,
    )
  }
  if (event === 'section') {
    const rawSection = (payload.section ?? payload) as Record<string, unknown>
    const sectionNo = rawSection.section_no
    const pageStart = rawSection.page_start
    const pageEnd = rawSection.page_end
    if (sectionNo !== undefined && pageStart !== undefined && pageEnd !== undefined) {
      return t('scripts.events.sectionRange', {
        sectionNo: String(sectionNo),
        pageStart: String(pageStart),
        pageEnd: String(pageEnd),
        title: String(rawSection.title ?? ''),
        description: String(rawSection.description ?? ''),
      })
    }
  }
  if (event === 'review') {
    const pageNo = payload.page_no
    const source =
      payload.review_source === 'jev'
        ? t('scripts.events.reviewJev')
        : payload.review_source === 'llm'
          ? t('scripts.events.reviewLlm')
          : payload.review_source === 'structural'
            ? t('scripts.events.reviewStructural')
            : ''
    const sourcePrefix = source ? `[${source}] ` : ''
    const summary =
      payload.summary_code === 'script.review.jev_passed'
        ? t('scripts.events.jevPassed')
        : payload.summary_code === 'script.review.semantic_disabled'
          ? t('scripts.events.semanticDisabled')
          : payload.summary_code === 'script.review.llm_uncertain'
            ? t('scripts.events.llmUncertain')
            : payload.summary_code === 'script.review.llm_passed'
              ? t('reviewRules.llmPassed')
              : String(payload.summary ?? t('scripts.events.reviewDone'))
    const suggestions = Array.isArray(payload.revision_suggestions)
      ? payload.revision_suggestions
          .map((item) => String(item))
          .filter(Boolean)
          .join(semicolonSeparator.value)
      : ''
    if (pageNo !== undefined && suggestions) {
      return `${sourcePrefix}${t('scripts.pages.pageNoPrefix')}${String(pageNo)}${t('scripts.pages.pageNoSuffix')}${colonSeparator.value}${suggestions}`
    }
    if (pageNo !== undefined) {
      return `${sourcePrefix}${t('scripts.pages.pageNoPrefix')}${String(pageNo)}${t('scripts.pages.pageNoSuffix')}${colonSeparator.value}${summary}`
    }
    return String(
      payload.message ?? payload.result ?? payload.comment ?? payload.summary ?? t('scripts.events.reviewDone'),
    )
  }
  if (event === 'error') {
    return String(payload.message ?? t('scripts.errors.batchFailed'))
  }
  if (event === 'suspended') {
    return `#${String(payload.task_id ?? '-')}: ${String(payload.status ?? 'suspended')}`
  }

  return String(payload.message ?? payload.description ?? payload.section ?? payload.status ?? '')
}

const eventType = (event: string): TimelineLevel => {
  if (event === 'done' || event === 'page' || event === 'section_pages') return 'success'
  if (event === 'review' || event === 'suspended') return 'warning'
  if (event === 'error') return 'danger'
  return 'primary'
}

const eventTitle = (event: string) => {
  const titleKey = `scripts.events.${event}`
  return t(titleKey) === titleKey ? event : t(titleKey)
}

const addLocalProgressEvent = (event: string, payload: Record<string, unknown> = {}) => {
  localProgressEvents.value.unshift({
    id: eventSequence.value,
    title: eventTitle(event),
    content: describePayload(event, payload),
    timestamp: nowLabel(),
    type: eventType(event),
  })
  eventSequence.value += 1
}

const progressEvents = computed<ScriptTimelineEvent[]>(() => {
  const jobEntries: ScriptTimelineEvent[] = scriptJob.state.value.timeline.map((entry, index) => ({
    id: entry.seq > 0 ? entry.seq * 1000 + index : index + 1,
    title: eventTitle(entry.kind),
    content: describePayload(entry.kind, entry.payload),
    timestamp: entry.seq > 0 ? `#${entry.seq}` : '',
    type: eventType(entry.kind),
  }))
  return [...localProgressEvents.value, ...jobEntries]
})

const upsertPageInList = (page: ScriptPage) => {
  if (page.project_id !== selectedProjectId.value || page.task_id !== selectedTaskId.value) return
  pagesRequest += 1
  loadingPages.value = false
  const index = pages.value.findIndex((item) => item.id === page.id)
  if (index === -1) {
    pages.value = [...pages.value, page]
  } else {
    pages.value.splice(index, 1, page)
  }

  if (selectedPage.value?.id === page.id || selectedPage.value?.page_no === page.page_no) {
    selectedPage.value = page
  }
}

const upsertTaskInList = (task: ScriptTask) => {
  const index = scriptTasks.value.findIndex((item) => item.id === task.id)
  if (index === -1) {
    scriptTasks.value = [task, ...scriptTasks.value]
  } else {
    scriptTasks.value.splice(index, 1, task)
  }
}

const checkLlmConfig = async () => {
  try {
    const response = await listLLMConfigs()
    llmConfigMissing.value = !isActiveLlmConfigReady(response)
  } catch {
    llmConfigMissing.value = false
  }
}

const loadProjects = async () => {
  try {
    await projectContext.refreshProjects()

    const queryProjectId = route.path === '/scripts' ? Number(route.query.project_id) : NaN
    if (
      Number.isFinite(queryProjectId) &&
      projects.value.some((project) => project.id === queryProjectId)
    ) {
      selectedProjectId.value = queryProjectId
      return
    }

    if (!projects.value.some((project) => project.id === selectedProjectId.value)) {
      selectedProjectId.value = projects.value[0]?.id ?? null
    }
  } catch {
    ElMessage.error(t('scripts.errors.loadProjects'))
  }
}

let pagesRequest = 0
let sectionsRequest = 0
let visualRequest = 0
let tasksRequest = 0
let outlineRequest = 0
let routeSelectionRequest = 0
let applyingRouteSelection = false

const clearTaskView = () => {
  pages.value = []
  sections.value = []
  scenes.value = []
  visualCharacters.value = []
  taskImageSpecs.value = []
  editedDownstreamStalePageNos.value = []
  staleBannerDismissed.value = false
  selectedPage.value = null
  detailVisible.value = false
  scriptDialogVisible.value = false
  editingPageId.value = null
  localProgressEvents.value = []
  lastStructureRevision = 0
}

const loadTaskImageSpecs = async () => {
  const request = ++specsRequest
  const projectId = selectedProjectId.value
  const taskId = selectedTaskId.value
  if (taskId === null) {
    taskImageSpecs.value = []
    return
  }
  try {
    const items = await listImageSpecs(taskId)
    if (
      request === specsRequest &&
      projectId === selectedProjectId.value &&
      taskId === selectedTaskId.value
    ) {
      taskImageSpecs.value = items
    }
  } catch {
    // 规格列表仅作下游过期提示，读取失败时不打断脚本主流程。
    if (request === specsRequest && taskId === selectedTaskId.value) {
      taskImageSpecs.value = []
    }
  }
}

const loadPages = async () => {
  const request = ++pagesRequest
  const projectId = selectedProjectId.value
  const taskId = selectedTaskId.value
  if (taskId === null) {
    pages.value = []
    loadingPages.value = false
    return
  }

  loadingPages.value = true
  try {
    const items = await listScriptTaskPages(taskId)
    if (
      request === pagesRequest &&
      projectId === selectedProjectId.value &&
      taskId === selectedTaskId.value
    ) {
      pages.value = items
    }
  } catch {
    if (request === pagesRequest && taskId === selectedTaskId.value) {
      ElMessage.error(t('scripts.errors.loadPages'))
    }
  } finally {
    if (request === pagesRequest) loadingPages.value = false
  }
}

const loadSections = async () => {
  const request = ++sectionsRequest
  const projectId = selectedProjectId.value
  const taskId = selectedTaskId.value
  if (taskId === null) {
    sections.value = []
    loadingSections.value = false
    return
  }

  loadingSections.value = true
  try {
    const items = await listScriptTaskSections(taskId)
    if (
      request === sectionsRequest &&
      projectId === selectedProjectId.value &&
      taskId === selectedTaskId.value
    ) {
      sections.value = items
    }
  } catch {
    if (request === sectionsRequest && taskId === selectedTaskId.value) {
      ElMessage.error(t('scripts.errors.loadSections'))
    }
  } finally {
    if (request === sectionsRequest) loadingSections.value = false
  }
}

const loadVisualSettings = async () => {
  const request = ++visualRequest
  const projectId = selectedProjectId.value
  const taskId = selectedTaskId.value
  if (taskId === null) {
    scenes.value = []
    visualCharacters.value = []
    loadingVisualSettings.value = false
    return
  }

  loadingVisualSettings.value = true
  try {
    const [sceneItems, characterItems] = await Promise.all([
      listScriptTaskScenes(taskId),
      listScriptTaskCharacters(taskId),
    ])
    if (
      request === visualRequest &&
      projectId === selectedProjectId.value &&
      taskId === selectedTaskId.value
    ) {
      scenes.value = sceneItems
      visualCharacters.value = characterItems
    }
  } catch {
    if (request === visualRequest && taskId === selectedTaskId.value) {
      ElMessage.error(t('scripts.errors.loadVisualSettings'))
    }
  } finally {
    if (request === visualRequest) loadingVisualSettings.value = false
  }
}

let refreshingTaskStructure = false
let pendingTaskStructureRefresh = false

const refreshTaskStructure = () => {
  if (selectedTaskId.value === null) return
  if (refreshingTaskStructure) {
    pendingTaskStructureRefresh = true
    return
  }

  refreshingTaskStructure = true
  void Promise.all([loadSections(), loadVisualSettings()]).finally(() => {
    refreshingTaskStructure = false
    if (pendingTaskStructureRefresh) {
      pendingTaskStructureRefresh = false
      refreshTaskStructure()
    }
  })
}

const clearStaleCachedScriptTask = (projectId: number | null, invalidTaskId?: number | null) => {
  if (projectId === null) return
  const cachedTaskId = projectContext.getLastScriptTaskId?.(projectId) ?? null
  if (cachedTaskId === null) return
  if (invalidTaskId === undefined || invalidTaskId === null || cachedTaskId === invalidTaskId) {
    projectContext.clearLastScriptTaskId?.(projectId)
  }
}

const loadScriptTasks = async (preferredTaskId?: number | null) => {
  const request = ++tasksRequest
  const projectId = selectedProjectId.value
  const outlineId = selectedOutlineVersionId.value
  if (projectId === null || outlineId === null) {
    scriptTasks.value = []
    selectedTaskId.value = null
    loadingTasks.value = false
    return
  }

  loadingTasks.value = true
  try {
    const items = await listProjectScriptTasks(projectId, {
      outlineVersionId: outlineId,
    })
    if (
      request !== tasksRequest ||
      projectId !== selectedProjectId.value ||
      outlineId !== selectedOutlineVersionId.value
    ) {
      return
    }
    scriptTasks.value = items
    const routeTaskId =
      route.path === '/scripts' && Number(route.query.project_id) === projectId
        ? Number(route.query.script_task_id)
        : NaN
    const requestedTaskId =
      preferredTaskId ?? (Number.isSafeInteger(routeTaskId) && routeTaskId > 0 ? routeTaskId : null)
    unavailableTaskId.value =
      requestedTaskId !== null && !items.some((task) => task.id === requestedTaskId)
        ? requestedTaskId
        : null

    if (unavailableTaskId.value !== null) {
      clearStaleCachedScriptTask(projectId, unavailableTaskId.value)
    }

    const cachedTaskId = projectContext.getLastScriptTaskId?.(projectId) ?? null
    const candidates = [
      preferredTaskId,
      Number.isFinite(routeTaskId) ? routeTaskId : null,
      selectedTaskId.value,
      cachedTaskId,
      scriptTasks.value[0]?.id ?? null,
    ]
    selectedTaskId.value =
      unavailableTaskId.value !== null ||
      (route.query.activity_legacy === '1' && preferredTaskId == null)
        ? null
        : (candidates.find(
            (taskId) => taskId !== null && scriptTasks.value.some((task) => task.id === taskId),
          ) ?? null)

    if (selectedTaskId.value !== null) {
      projectContext.setLastScriptTaskId?.(projectId, selectedTaskId.value)
    }
  } catch {
    if (
      request !== tasksRequest ||
      projectId !== selectedProjectId.value ||
      outlineId !== selectedOutlineVersionId.value
    ) {
      return
    }
    ElMessage.error(t('scripts.errors.loadTasks'))
    scriptTasks.value = []
    selectedTaskId.value = null
  } finally {
    if (request === tasksRequest) loadingTasks.value = false
  }
}

const syncProjectQuery = () => {
  if (route.path !== '/scripts' || applyingRouteSelection || selectedProjectId.value === null) {
    return
  }

  const trimmedSearch = pageSearch.value.trim()
  const query: Record<string, string> = {
    project_id: String(selectedProjectId.value),
    ...(selectedOutlineVersionId.value !== null
      ? { outline_version_id: String(selectedOutlineVersionId.value) }
      : {}),
    ...(selectedTaskId.value !== null || unavailableTaskId.value !== null
      ? { script_task_id: String(selectedTaskId.value ?? unavailableTaskId.value) }
      : {}),
    ...(route.query.activity_legacy === '1' && selectedTaskId.value === null
      ? { activity_legacy: '1' }
      : {}),
    ...(activeScriptTab.value !== 'pages' ? { tab: activeScriptTab.value } : {}),
    ...(pageStatusFilter.value !== 'all' ? { status: pageStatusFilter.value } : {}),
    ...(selectedSectionNo.value !== null ? { section: String(selectedSectionNo.value) } : {}),
    ...(trimmedSearch ? { q: trimmedSearch } : {}),
  }
  const currentKeys = Object.keys(route.query)
  const nextKeys = Object.keys(query)
  if (
    currentKeys.length === nextKeys.length &&
    nextKeys.every((key) => route.query[key] === query[key])
  ) {
    return
  }
  void router.replace({ path: '/scripts', query: query as LocationQueryRaw })
}

const loadOutlineVersions = async (projectId: number) => {
  const request = ++outlineRequest
  loadingOutlineVersions.value = true
  try {
    const session = await resolveOutlineSession(projectId)
    if (request !== outlineRequest || projectId !== selectedProjectId.value) return
    outlineVersions.value = session.outline_versions
    const queryOutlineVersionId = Number(route.query.outline_version_id)
    const queryVersion = outlineVersions.value.find(
      (version) => version.version_id === queryOutlineVersionId,
    )

    if (queryVersion !== undefined) {
      selectedOutlineVersionId.value = queryVersion.version_id
    } else {
      selectedOutlineVersionId.value = outlineVersions.value[0]?.version_id ?? null
    }

    needsOutline.value = outlineVersions.value.length === 0
  } catch {
    if (request !== outlineRequest || projectId !== selectedProjectId.value) return
    outlineVersions.value = []
    selectedOutlineVersionId.value = null
    needsOutline.value = true
    ElMessage.error(t('scripts.errors.loadOutlineVersions'))
  } finally {
    if (request === outlineRequest) loadingOutlineVersions.value = false
  }
}

const isOutlineMissingError = (error: unknown) =>
  error instanceof ApiError &&
  (error.code === 'outline.required' || error.code === 'outline.version_not_found')

const handleGenerationError = (error: unknown, fallback: string) => {
  if (isOutlineMissingError(error)) {
    needsOutline.value = true
    addLocalProgressEvent('missing_outline', { message: t('scripts.needsOutline.description') })
    ElMessage.warning(t('scripts.needsOutline.title'))
    return
  }

  const message = apiErrorMessage(error, t, fallback)
  addLocalProgressEvent('error', {
    code: error instanceof ApiError ? error.code : undefined,
    message,
  })
  ElMessage.error(message)
}

const validateBatchGenerationInput = () => {
  if (selectedProjectId.value === null) {
    ElMessage.warning(t('scripts.errors.selectProject'))
    return false
  }

  if (selectedOutlineVersionId.value === null) {
    ElMessage.warning(t('scripts.errors.selectOutlineVersion'))
    return false
  }

  if (!isSelectedOutlineConfirmed.value) {
    ElMessage.warning(t('backendErrors.outline.version_not_confirmed'))
    return false
  }

  return true
}

const discoverActiveJobForTask = async (taskId: number | null) => {
  if (taskId === null) return
  try {
    await jobsStore.fetchTargetJobs('script_generation_task', taskId, {
      activeOnly: true,
      limit: 1,
    })
  } catch {
    // 发现活跃任务失败时静默保留数据库快照，不阻塞页面浏览。
  }
}

const syncScriptActivity = (
  task: Pick<ScriptTask, 'id' | 'project_id' | 'mode' | 'total_pages' | 'status' | 'updated_at'>,
  job: BackgroundJob,
  runState?: ScriptRunState,
) => {
  const expectedTotal = task.mode === 'single' ? 1 : task.total_pages
  const isReview = job.kind === 'script_review'
  const completedCount = isReview
    ? (runState?.completed ?? 0)
    : runState && runState.total > 0
      ? runState.completed
      : selectedTaskId.value === task.id
        ? completedPageCount.value
        : 0
  const labelTotal = isReview && runState && runState.total > 0 ? runState.total : expectedTotal
  const progress =
    job.status === 'succeeded'
      ? 100
      : runState
        ? runState.percentage
        : isReview
          ? 0
          : expectedTotal > 0
            ? Math.min(100, Math.round((completedCount / expectedTotal) * 100))
            : 0
  activityCenter.upsertActivity({
    id: `script-${task.id}`,
    kind: 'script',
    label: `#${task.id} · ${completedCount}/${labelTotal}`,
    status: normalizeActivityStatus(job.status),
    progress,
    route: `/scripts?project_id=${task.project_id}&script_task_id=${task.id}`,
    projectId: task.project_id,
    scriptTaskId: task.id,
    jobId: job.id,
    updatedAt: job.updated_at,
  })
}

const handleJobStreamEvent = (
  event: JobStreamEvent,
  currentJob: BackgroundJob | null,
  nextState: ScriptRunState,
) => {
  if (!viewMounted || selectedTaskId.value === null) return
  if (nextState.taskId !== null && nextState.taskId !== selectedTaskId.value) return
  if (nextState.structureRevision > lastStructureRevision) {
    lastStructureRevision = nextState.structureRevision
    refreshTaskStructure()
  }
  if (event.type === 'progress' && event.data.kind === 'page') {
    const incoming = event.data.page as ScriptPage | undefined
    if (incoming && selectedPage.value?.id === incoming.id) {
      selectedPage.value = incoming
    }
  }
  if (currentJob && (event.type === 'status' || event.type === 'progress' || event.type === 'error')) {
    const task = rawCurrentTask.value
    if (task && task.id === currentJob.target_id) {
      syncScriptActivity(task, currentJob, nextState)
    }
  }
}

const handleJobStreamError = (error: ApiError) => {
  if (!viewMounted || selectedTaskId.value === null) return
  addLocalProgressEvent('error', {
    code: error.code,
    message: apiErrorMessage(error, t, t('scripts.errors.batchFailed')),
  })
}

const notifyJobTerminalMessage = (finishedJob: BackgroundJob, finalState?: ScriptRunState) => {
  if (!viewMounted || lastNotifiedTerminalJobId === finishedJob.id) return
  lastNotifiedTerminalJobId = finishedJob.id

  if (finishedJob.kind === 'script_review') {
    if (finishedJob.status === 'succeeded') {
      const failed = finalState?.reviewSummary?.failed ?? 0
      const passed = finalState?.reviewSummary?.passed ?? 0
      if (failed > 0) {
        ElMessage.warning(t('scripts.messages.reviewPartial', { passed, failed }, failed))
      } else {
        ElMessage.success(t('scripts.messages.reviewSuccess', { count: passed }, passed))
      }
    } else if (finishedJob.status === 'suspended') {
      ElMessage.warning(t('scripts.messages.reviewSuspended'))
    } else if (finishedJob.status === 'failed') {
      const err = new ApiError('', {
        code: finishedJob.error_code ?? undefined,
        payload: finishedJob.error_params,
      })
      ElMessage.error(apiErrorMessage(err, t, t('scripts.errors.reviewFailed')))
    }
    return
  }

  if (finishedJob.status === 'succeeded') {
    ElMessage.success(
      lastSubmittedAction.value === 'continue'
        ? t('scripts.messages.continueSuccess')
        : t('scripts.messages.batchSuccess'),
    )
  } else if (finishedJob.status === 'suspended') {
    ElMessage.warning(t('scripts.messages.batchSuspended'))
  } else if (finishedJob.status === 'failed') {
    const err = new ApiError('', {
      code: finishedJob.error_code ?? undefined,
      payload: finishedJob.error_params,
    })
    const fallback =
      lastSubmittedAction.value === 'continue'
        ? t('scripts.errors.continueFailed')
        : t('scripts.errors.batchFailed')
    ElMessage.error(apiErrorMessage(err, t, fallback))
  }
}

const handleJobDone = async (finishedJob: BackgroundJob, finalState: ScriptRunState) => {
  suspendingJob.value = false
  const taskId = finishedJob.target_id
  const projectId = selectedProjectId.value
  const outlineId = selectedOutlineVersionId.value
  const existingTask = scriptTasks.value.find((task) => task.id === taskId) ?? null
  if (existingTask) {
    syncScriptActivity(existingTask, finishedJob, finalState)
  }
  if (!viewMounted || selectedTaskId.value !== taskId) {
    return
  }

  sections.value = mergeScriptSections(sections.value, finalState.sectionsById, taskId)
  pages.value = mergeScriptPages(pages.value, finalState.pagesById, selectedProjectId.value, taskId)
  const base = rawCurrentTask.value
  if (base && finishedJob.kind !== 'script_review') {
    upsertTaskInList(applyScriptRunToTask(base, finalState))
  }

  notifyJobTerminalMessage(finishedJob, finalState)

  jobFinalizing = true
  try {
    await loadScriptTasks(taskId)
    if (
      viewMounted &&
      selectedProjectId.value === projectId &&
      selectedOutlineVersionId.value === outlineId &&
      selectedTaskId.value === taskId
    ) {
      await loadTaskView()
    }
  } finally {
    jobFinalizing = false
  }
}

/** 打开新任务配置抽屉；实际创建仍由批量生成提交，历史任务保留在选择列表中。 */
const startNewScriptTask = () => {
  if (!canGenerate.value) return
  selectedTaskId.value = null
  unavailableTaskId.value = null
  selectedSectionNo.value = null
  clearTaskView()
  configurationExpanded.value = true
  syncProjectQuery()
}

const openConfigDrawer = () => {
  configurationExpanded.value = true
}

const openProgressDrawer = () => {
  progressDrawerVisible.value = true
}

const generateBatch = async () => {
  if (
    !validateBatchGenerationInput() ||
    selectedProjectId.value === null ||
    selectedOutlineVersionId.value === null
  ) {
    return
  }

  submittingGeneration.value = true
  lastSubmittedAction.value = 'batch'
  needsOutline.value = false
  const projectId = selectedProjectId.value
  const outlineVersionId = selectedOutlineVersionId.value
  const requirement = userRequirement.value.trim() || undefined

  try {
    const { job, task } = await startBatchScriptGeneration({
      project_id: projectId,
      total_pages: totalPages.value,
      outline_version_id: outlineVersionId,
      user_requirement: requirement,
    })
    jobsStore.upsertJob(job)
    if (selectedProjectId.value === projectId && selectedOutlineVersionId.value === outlineVersionId) {
      clearTaskView()
      upsertTaskInList(task)
      unavailableTaskId.value = null
      submittedTaskSwitchingId = task.id
      selectedTaskId.value = task.id
      projectContext.setLastScriptTaskId?.(projectId, task.id)
      configurationExpanded.value = false
      scriptJob.attach(job)
      syncProjectQuery()
    }
    syncScriptActivity(task, job)
  } catch (error) {
    handleGenerationError(error, t('scripts.errors.batchFailed'))
  } finally {
    submittingGeneration.value = false
  }
}

const continueBatch = async () => {
  if (selectedTaskId.value === null || !canContinueBatch.value) {
    ElMessage.warning(t('scripts.errors.selectTask'))
    return
  }

  const taskId = selectedTaskId.value
  const requirement = userRequirement.value.trim() || undefined
  submittingContinue.value = true
  lastSubmittedAction.value = 'continue'

  try {
    const { job, task } = await continueScriptGeneration(taskId, {
      user_requirement: requirement,
    })
    localProgressEvents.value = []
    lastStructureRevision = 0
    upsertTaskInList(task)
    jobsStore.upsertJob(job)
    configurationExpanded.value = false
    if (selectedTaskId.value === taskId) {
      scriptJob.attach(job)
    }
    syncScriptActivity(task, job)
  } catch (error) {
    handleGenerationError(error, t('scripts.errors.continueFailed'))
    void discoverActiveJobForTask(taskId)
  } finally {
    submittingContinue.value = false
  }
}

const submitReviewPagesInternal = async (
  pageNos: number[] | undefined,
  confirmMessage: string,
  confirmTitle: string,
) => {
  if (selectedTaskId.value === null || !canReviewPages.value) {
    ElMessage.warning(t('scripts.errors.noPagesToReview'))
    return
  }
  const taskId = selectedTaskId.value
  const projectId = selectedProjectId.value

  try {
    await ElMessageBox.confirm(confirmMessage, confirmTitle, {
      type: 'warning',
      confirmButtonText: confirmTitle,
      cancelButtonText: t('projects.cancel'),
    })
  } catch (error) {
    if (error === 'cancel' || error === 'close') {
      return
    }
    throw error
  }

  if (
    taskId !== selectedTaskId.value ||
    projectId !== selectedProjectId.value ||
    !canReviewPages.value
  ) {
    return
  }
  submittingReview.value = true
  lastSubmittedAction.value = 'review'

  try {
    const payload = pageNos && pageNos.length > 0 ? { page_nos: pageNos } : {}
    const { job, task } = await reviewScriptPages(taskId, payload)
    localProgressEvents.value = []
    lastStructureRevision = 0
    jobsStore.upsertJob(job)
    if (selectedTaskId.value === taskId) {
      scriptJob.attach(job)
    }
    syncScriptActivity(task, job)
  } catch (error) {
    handleGenerationError(error, t('scripts.errors.reviewFailed'))
    void discoverActiveJobForTask(taskId)
  } finally {
    submittingReview.value = false
  }
}

const reviewPendingPages = () =>
  submitReviewPagesInternal(
    undefined,
    t('scripts.messages.reviewConfirm', { count: pendingReviewCount.value }, pendingReviewCount.value),
    t('scripts.actions.reviewPending', { count: pendingReviewCount.value }),
  )

const reviewEditedPages = () => {
  const editedNos = manualPendingPages.value.map((page) => page.page_no)
  if (editedNos.length === 0) {
    ElMessage.warning(t('scripts.errors.noPagesToReview'))
    return Promise.resolve()
  }
  return submitReviewPagesInternal(
    editedNos,
    t('scripts.messages.reviewEditedConfirm', { count: editedNos.length }, editedNos.length),
    t('scripts.actions.reviewEditedShort'),
  )
}

const suspendJob = async (explicitJob?: BackgroundJob | null) => {
  const target = explicitJob ?? activeJobOnSelectedTask.value
  if (!target && selectedTaskId.value === null) {
    ElMessage.warning(t('scripts.errors.noCurrentBatchTask'))
    return
  }

  suspendingJob.value = true
  try {
    const updatedJob = target
      ? await jobsStore.suspend(target.id)
      : await scriptJob.suspend()
    if (!viewMounted) return
    if (updatedJob && updatedJob.status === 'suspended') {
      const task = scriptTasks.value.find((item) => item.id === updatedJob.target_id) ?? null
      if (task) {
        syncScriptActivity(task, updatedJob)
      }
      if (updatedJob.target_id === selectedTaskId.value) {
        notifyJobTerminalMessage(updatedJob)
        await loadScriptTasks(updatedJob.target_id)
        if (viewMounted && selectedTaskId.value === updatedJob.target_id) {
          await loadTaskView()
        }
      }
      return
    }
    ElMessage.info(t('scripts.messages.suspendRequested'))
  } catch (error) {
    if (viewMounted) {
      ElMessage.error(apiErrorMessage(error, t, t('scripts.errors.suspendFailed')))
    }
  } finally {
    suspendingJob.value = false
  }
}

const returnToRunningTask = (job?: BackgroundJob | null) => {
  const target = job ?? otherActiveScriptJob.value
  if (!target) return
  void router.push({
    path: '/scripts',
    query: {
      ...(target.project_id !== null ? { project_id: String(target.project_id) } : {}),
      script_task_id: String(target.target_id),
    },
  })
}

const openDetail = (page: ScriptPage) => {
  selectedPage.value = page
  detailVisible.value = true
}

const openCreateScript = () => {
  if (!canEditScripts.value) return
  if (selectedTaskId.value === null) {
    ElMessage.warning(t('scripts.errors.selectTask'))
    return
  }
  scriptDialogMode.value = 'create'
  editingPageId.value = null
  scriptFormPageNo.value = firstMissingPageNo()
  resetScriptForm()
  scriptDialogVisible.value = true
}

const openEditScript = (page: ScriptPage) => {
  if (!canEditScripts.value) return
  detailVisible.value = false
  scriptDialogMode.value = 'edit'
  editingPageId.value = page.id
  scriptFormPageNo.value = page.page_no
  fillScriptForm(page)
  scriptDialogVisible.value = true
}

const updateScriptFormField = (
  field: Exclude<keyof ScriptEditorFormState, 'scene_conditions'>,
  value: unknown,
) => {
  if (field === 'scene_id') {
    scriptForm.scene_id = typeof value === 'number' ? value : null
    return
  }
  if (field === 'character_ids') {
    scriptForm.character_ids = Array.isArray(value)
      ? value.filter((item): item is number => typeof item === 'number')
      : []
    return
  }
  scriptForm[field] = typeof value === 'string' ? value : ''
}

const updateScriptFormCondition = (field: keyof SceneConditions, value: string) => {
  scriptForm.scene_conditions[field] = value
}

const saveManualScript = async () => {
  if (!canEditScripts.value) return
  if (selectedProjectId.value === null) {
    ElMessage.warning(t('scripts.errors.selectProject'))
    return
  }
  if (selectedTaskId.value === null) {
    ElMessage.warning(t('scripts.errors.selectTask'))
    return
  }
  if (!requiredScriptFieldsFilled()) {
    ElMessage.warning(t('scripts.errors.emptyScript'))
    return
  }
  if (scriptForm.scene_id === null) {
    ElMessage.warning(t('scripts.bindings.sceneRequired'))
    return
  }

  const projectId = selectedProjectId.value
  const taskId = selectedTaskId.value
  const pageNo = scriptFormPageNo.value
  const mode = scriptDialogMode.value
  const existingBeforeSave = mergedPages.value.find((item) => item.page_no === pageNo) ?? null
  const hadDownstreamSpecs = isPageDownstreamAffected(existingBeforeSave, taskImageSpecs.value)
  const payload = buildScriptPayload()

  savingScript.value = true
  try {
    const page =
      mode === 'create'
        ? await createPageScript(projectId, {
            page_no: pageNo,
            task_id: taskId,
            ...payload,
          })
        : await updatePageScript(projectId, pageNo, {
            task_id: taskId,
            ...payload,
          })
    upsertPageInList(page)
    if (projectId === selectedProjectId.value && taskId === selectedTaskId.value) {
      scriptEditorRef.value?.syncBaseline()
      await loadSections()
      scriptDialogVisible.value = false
      ElMessage.success(t('scripts.messages.scriptSaved'))
      if (hadDownstreamSpecs) {
        if (!editedDownstreamStalePageNos.value.includes(page.page_no)) {
          editedDownstreamStalePageNos.value = [
            ...editedDownstreamStalePageNos.value,
            page.page_no,
          ].sort((a, b) => a - b)
        }
        staleBannerDismissed.value = false
        void loadTaskImageSpecs()
      }
    }
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('scripts.errors.saveScriptFailed')))
  } finally {
    savingScript.value = false
  }
}

const clearManualScript = async (page: ScriptPage) => {
  if (selectedProjectId.value === null) return
  const projectId = page.project_id
  const taskId = page.task_id

  try {
    await ElMessageBox.confirm(
      t('scripts.messages.clearConfirm', { pageNo: page.page_no }),
      t('scripts.actions.clearScript'),
      {
        type: 'warning',
        confirmButtonText: t('scripts.actions.clearScript'),
        cancelButtonText: t('projects.cancel'),
      },
    )
    const nextPage = await clearPageScript(projectId, page.page_no, taskId ?? undefined)
    upsertPageInList(nextPage)
    if (projectId === selectedProjectId.value && taskId === selectedTaskId.value) {
      await loadSections()
      ElMessage.success(t('scripts.messages.scriptCleared'))
    }
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') {
      ElMessage.error(apiErrorMessage(error, t, t('scripts.errors.clearScriptFailed')))
    }
  }
}

/** 危险操作（清空全项目脚本）：从单任务工具栏移出至生成配置危险区，强制二次确认。 */
const deleteAllScripts = async () => {
  if (selectedProjectId.value === null) {
    ElMessage.warning(t('scripts.errors.selectProject'))
    return
  }
  const projectId = selectedProjectId.value
  const projectTitle = selectedProject.value?.title?.trim() || `#${projectId}`

  try {
    // 第一重确认：说明跨任务、跨阶段清空影响
    await ElMessageBox.confirm(
      t('scripts.messages.deleteAllConfirm'),
      t('scripts.actions.deleteAllScripts'),
      {
        type: 'warning',
        confirmButtonText: t('scripts.actions.deleteAllScripts'),
        cancelButtonText: t('projects.cancel'),
        distinguishCancelAndClose: true,
      },
    )
    // 第二重确认：要求手动输入项目名称，彻底防止误点清空全项目脚本
    const promptResult = await ElMessageBox.prompt(
      t('scripts.messages.deleteAllStep2Message', { project: projectTitle }),
      t('scripts.messages.deleteAllStep2Title'),
      {
        type: 'error',
        confirmButtonText: t('scripts.messages.deleteAllStep2Confirm'),
        cancelButtonText: t('projects.cancel'),
        inputPlaceholder: t('scripts.messages.deleteAllStep2Placeholder', { project: projectTitle }),
        distinguishCancelAndClose: true,
      },
    )
    const typed = typeof promptResult === 'object' && promptResult !== null
      ? String((promptResult as { value?: unknown }).value ?? '').trim()
      : ''
    if (typed !== projectTitle) {
      ElMessage.warning(t('scripts.messages.deleteAllStep2Mismatch'))
      return
    }

    await deleteAllProjectPages(projectId)
    if (projectId === selectedProjectId.value) {
      pages.value = []
      taskImageSpecs.value = []
      editedDownstreamStalePageNos.value = []
      await loadSections()
      selectedPage.value = null
      detailVisible.value = false
      configurationExpanded.value = false
      ElMessage.success(t('scripts.messages.allScriptsDeleted'))
    }
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') {
      ElMessage.error(apiErrorMessage(error, t, t('scripts.errors.deleteAllScriptsFailed')))
    }
  }
}

const deleteCurrentTaskSections = async () => {
  if (selectedTaskId.value === null) {
    ElMessage.warning(t('scripts.errors.noCurrentTask'))
    return
  }

  const taskId = selectedTaskId.value
  try {
    await ElMessageBox.confirm(
      t('scripts.messages.deleteTaskSectionsConfirm', { taskId }),
      t('scripts.actions.deleteTaskSections'),
      {
        type: 'warning',
        confirmButtonText: t('scripts.actions.deleteTaskSections'),
        cancelButtonText: t('projects.cancel'),
      },
    )
    await deleteScriptTaskSections(taskId)
    if (taskId !== selectedTaskId.value) return
    pages.value = []
    sections.value = []
    scenes.value = []
    visualCharacters.value = []
    taskImageSpecs.value = []
    editedDownstreamStalePageNos.value = []
    selectedSectionNo.value = null
    selectedPage.value = selectedPage.value?.task_id === taskId ? null : selectedPage.value
    if (selectedPage.value === null) {
      detailVisible.value = false
    }
    await loadScriptTasks(taskId)
    await loadSections()
    await loadVisualSettings()
    ElMessage.success(t('scripts.messages.taskSectionsDeleted'))
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') {
      ElMessage.error(apiErrorMessage(error, t, t('scripts.errors.deleteTaskSectionsFailed')))
    }
  }
}

const goOutline = () => {
  if (selectedProjectId.value === null) return
  void router.push({
    path: '/outline',
    query: { project_id: String(selectedProjectId.value) },
  })
}

const goRecompileImageSpecs = () => {
  if (!imageSpecsRecompileLocation.value) return
  void router.push(imageSpecsRecompileLocation.value)
}

const resetPageFilters = () => {
  pageSearch.value = ''
  pageStatusFilter.value = 'all'
  selectedSectionNo.value = null
}

const focusFailedPages = () => {
  activeScriptTab.value = 'pages'
  pageStatusFilter.value = 'failed'
  selectedSectionNo.value = null
}

const viewSectionPages = (sectionNo: number) => {
  selectedSectionNo.value = sectionNo
  activeScriptTab.value = 'pages'
}

const stageItems = computed(() =>
  buildScriptStageItems({
    projectId: selectedProjectId.value,
    hasOutlineVersion: selectedOutlineVersion.value !== null,
    outlineVersionNo: selectedOutlineVersion.value?.version_no ?? null,
    isOutlineConfirmed: isSelectedOutlineConfirmed.value,
    llmConfigMissing: llmConfigMissing.value,
    settingsApiTo: settingsApiLocation.value,
    hasTask: currentTask.value !== null,
    taskStatus: currentTask.value?.status ?? null,
    totalPages: taskTotalPages.value,
    completedPages: completedPageCount.value,
    failedPages: failedPageCount.value,
    manualPendingPages: manualPendingPages.value.length,
    pendingReviewPages: pendingReviewCount.value,
    canContinue: canContinueBatch.value,
    canReview: canReviewPages.value,
    canGenerate: canGenerate.value,
    isActiveJob: selectedTaskHasActiveJob.value,
    staleDownstreamPageNos: staleDownstreamPageNos.value,
    recompileTo: imageSpecsRecompileLocation.value,
    onOpenConfig: openConfigDrawer,
    onFilterFailed: focusFailedPages,
    onReviewManual: () => {
      void reviewEditedPages()
    },
    onReviewPending: () => {
      void reviewPendingPages()
    },
    onContinue: () => {
      void continueBatch()
    },
    t,
  }),
)

const loadTaskView = () =>
  Promise.all([loadSections(), loadVisualSettings(), loadPages(), loadTaskImageSpecs()])

/** 深链接先解析所属大纲与缓存任务，失效任务自动清理 projectContext 残留。 */
const applyRouteSelection = async () => {
  if (route.path !== '/scripts') return
  activeScriptTab.value = parseScriptTab(route.query.tab)
  pageStatusFilter.value = parseScriptStatusFilter(route.query.status)
  selectedSectionNo.value = parsePositiveQueryInt(route.query.section)
  pageSearch.value = parseSearchQuery(route.query.q)

  const projectId = Number(route.query.project_id) || selectedProjectId.value
  if (projectId === null || !projects.value.some((project) => project.id === projectId)) return
  const taskId = Number(route.query.script_task_id) || null
  const outlineId = Number(route.query.outline_version_id) || null
  const legacy = route.query.activity_legacy === '1'
  if (
    projectId === selectedProjectId.value &&
    (!legacy || selectedTaskId.value === null) &&
    (!taskId || taskId === selectedTaskId.value) &&
    (!outlineId || outlineId === selectedOutlineVersionId.value) &&
    outlineVersions.value.length > 0
  ) {
    return
  }

  const request = ++routeSelectionRequest
  applyingRouteSelection = true
  try {
    selectedProjectId.value = projectId
    selectedOutlineVersionId.value = null
    selectedTaskId.value = null
    scriptTasks.value = []
    clearTaskView()
    await loadOutlineVersions(projectId)
    if (request !== routeSelectionRequest || selectedProjectId.value !== projectId) return

    let preferredTaskId: number | null = taskId
    if (taskId !== null) {
      const projectTasks = await listProjectScriptTasks(projectId)
      if (request !== routeSelectionRequest || selectedProjectId.value !== projectId) return
      const target = projectTasks.find((task) => task.id === taskId)
      if (target) {
        if (target.outline_version_id !== null && target.outline_version_id !== undefined) {
          selectedOutlineVersionId.value = target.outline_version_id
        }
      } else {
        // 深链接指向不存在或已删除任务时，主动清理 projectContext 中的失效 script_task_id 缓存。
        clearStaleCachedScriptTask(projectId, taskId)
      }
    } else if (!legacy && outlineId === null) {
      const cachedTaskId = projectContext.getLastScriptTaskId?.(projectId) ?? null
      if (cachedTaskId !== null) {
        const projectTasks = await listProjectScriptTasks(projectId)
        if (request !== routeSelectionRequest || selectedProjectId.value !== projectId) return
        const cachedTarget = projectTasks.find((task) => task.id === cachedTaskId)
        if (cachedTarget) {
          if (
            cachedTarget.outline_version_id !== null &&
            cachedTarget.outline_version_id !== undefined
          ) {
            selectedOutlineVersionId.value = cachedTarget.outline_version_id
          }
          preferredTaskId = cachedTarget.id
        } else {
          clearStaleCachedScriptTask(projectId, cachedTaskId)
        }
      }
    }

    await loadScriptTasks(preferredTaskId)
    if (request !== routeSelectionRequest || selectedProjectId.value !== projectId) return
    await nextTick()
    if (request !== routeSelectionRequest) return
    clearTaskView()
    await Promise.all([loadTaskView(), discoverActiveJobForTask(selectedTaskId.value)])
  } catch (error) {
    if (request === routeSelectionRequest) {
      ElMessage.error(apiErrorMessage(error, t, t('scripts.errors.loadTasks')))
    }
  } finally {
    if (request === routeSelectionRequest) {
      applyingRouteSelection = false
      syncProjectQuery()
    }
  }
}

watch(selectedProjectId, async (projectId) => {
  if (applyingRouteSelection) return
  const request = ++routeSelectionRequest
  needsOutline.value = false
  selectedOutlineVersionId.value = null
  selectedTaskId.value = null
  unavailableTaskId.value = null
  selectedSectionNo.value = null
  pageStatusFilter.value = 'all'
  pageSearch.value = ''
  scriptTasks.value = []
  outlineVersions.value = []
  clearTaskView()
  if (projectId === null) return
  await loadOutlineVersions(projectId)
  if (request !== routeSelectionRequest || projectId !== selectedProjectId.value) return
  await loadScriptTasks()
  if (request === routeSelectionRequest) syncProjectQuery()
})

watch(selectedOutlineVersionId, async () => {
  if (applyingRouteSelection) return
  const projectId = selectedProjectId.value
  const outlineId = selectedOutlineVersionId.value
  selectedTaskId.value = null
  selectedSectionNo.value = null
  clearTaskView()
  await loadScriptTasks()
  if (projectId === selectedProjectId.value && outlineId === selectedOutlineVersionId.value) {
    syncProjectQuery()
  }
})

watch(selectedTaskId, async () => {
  if (applyingRouteSelection) return
  const taskId = selectedTaskId.value
  if (taskId !== null && submittedTaskSwitchingId === taskId) {
    submittedTaskSwitchingId = null
    configurationExpanded.value = false
    if (rawCurrentTask.value !== null) totalPages.value = rawCurrentTask.value.total_pages
    return
  }
  submittedTaskSwitchingId = null
  if (taskId !== null) {
    unavailableTaskId.value = null
    if (selectedProjectId.value !== null) {
      projectContext.setLastScriptTaskId?.(selectedProjectId.value, taskId)
    }
  }
  const projectId = selectedProjectId.value
  selectedSectionNo.value = null
  clearTaskView()
  if (taskId !== null) {
    configurationExpanded.value = false
  }
  if (rawCurrentTask.value !== null) totalPages.value = rawCurrentTask.value.total_pages
  await Promise.all([loadTaskView(), discoverActiveJobForTask(taskId)])
  if (projectId === selectedProjectId.value && taskId === selectedTaskId.value) {
    syncProjectQuery()
  }
})

watch(
  () => [
    route.path,
    route.query.project_id,
    route.query.script_task_id,
    route.query.outline_version_id,
    route.query.activity_legacy,
  ],
  () => {
    if (route.path === '/scripts') void applyRouteSelection()
  },
)

watch(
  () => [route.path, route.query.tab, route.query.status, route.query.section, route.query.q],
  () => {
    if (route.path !== '/scripts' || applyingRouteSelection) return
    const nextTab = parseScriptTab(route.query.tab)
    const nextStatus = parseScriptStatusFilter(route.query.status)
    const nextSection = parsePositiveQueryInt(route.query.section)
    const nextSearch = parseSearchQuery(route.query.q)
    if (activeScriptTab.value !== nextTab) activeScriptTab.value = nextTab
    if (pageStatusFilter.value !== nextStatus) pageStatusFilter.value = nextStatus
    if (selectedSectionNo.value !== nextSection) selectedSectionNo.value = nextSection
    if (pageSearch.value !== nextSearch) pageSearch.value = nextSearch
  },
)

watch(groupedVisualCharacters, (groups) => {
  const validKeys = new Set(groups.map((group) => group.character_key))
  expandedCharacterGroups.value = expandedCharacterGroups.value.filter((key) => validKeys.has(key))
  if (expandedCharacterGroups.value.length === 0 && groups[0] !== undefined) {
    expandedCharacterGroups.value = [groups[0].character_key]
  }
})

watch([activeScriptTab, pageSearch, pageStatusFilter, selectedSectionNo], () => {
  pageTablePage.value = 1
  syncProjectQuery()
})

let lastWindowFocusRefreshAt = 0

const handleWindowFocus = () => {
  if (!viewMounted || anySubmitting.value || jobFinalizing) return
  const now = Date.now()
  if (now - lastWindowFocusRefreshAt < 1500) return
  lastWindowFocusRefreshAt = now
  void jobsStore.fetchActiveJobs().catch(() => [])
  void checkLlmConfig()
  if (selectedTaskId.value === null) return
  if (selectedTaskHasActiveJob.value) {
    if (scriptJob.connectionState.value === 'idle') {
      void scriptJob.discover(false)
    }
    return
  }
  void Promise.all([
    loadScriptTasks(selectedTaskId.value),
    loadTaskView(),
    discoverActiveJobForTask(selectedTaskId.value),
  ])
}

const handleProjectCreated = (project: Project) => {
  selectedProjectId.value = project.id
}

onMounted(async () => {
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    mobileMediaQuery = window.matchMedia('(max-width: 767.98px)')
    compactTableMediaQuery = window.matchMedia('(max-width: 1023.98px)')
    syncViewportMedia()
    mobileMediaQuery.addEventListener('change', syncViewportMedia)
    compactTableMediaQuery.addEventListener('change', syncViewportMedia)
  }
  await Promise.all([loadProjects(), checkLlmConfig()])
  await jobsStore.fetchActiveJobs().catch(() => [])
  await applyRouteSelection()
  if (typeof window !== 'undefined') {
    window.addEventListener('focus', handleWindowFocus)
  }
})

onBeforeUnmount(() => {
  viewMounted = false
  scriptJob.stop()
  mobileMediaQuery?.removeEventListener('change', syncViewportMedia)
  compactTableMediaQuery?.removeEventListener('change', syncViewportMedia)
  if (typeof window !== 'undefined') {
    window.removeEventListener('focus', handleWindowFocus)
  }
})
</script>

<template>
  <section class="script-workspace-page">
    <!-- 顶部单行工作台上下文栏：选大纲版本、选脚本任务、核心生成/配置/日志按钮与右侧交接 -->
    <WorkspaceContextBar
      :aria-label="t('scripts.title')"
      :next-label="t('scripts.handoff.toVisualSettings')"
      :next-to="visualSettingsHandoffLocation"
      :next-disabled="selectedProjectId === null || selectedTaskId === null || mergedPages.length === 0"
      :next-hint="t('scripts.handoff.toVisualSettingsHint')"
    >
      <div class="script-context__selectors">
        <div class="script-context__field">
          <span class="script-context__label">{{ t('scripts.config.outlineVersion') }}</span>
          <el-select
            v-model="selectedOutlineVersionId"
            size="default"
            :loading="loadingOutlineVersions"
            :placeholder="t('scripts.config.outlineVersionPlaceholder')"
            :aria-label="t('scripts.config.outlineVersion')"
            :disabled="selectedProjectId === null || outlineVersions.length === 0"
            filterable
            class="script-context__select script-context__select--outline"
          >
            <el-option
              v-for="version in outlineVersions"
              :key="version.version_id"
              :label="outlineVersionLabel(version)"
              :value="version.version_id"
            />
          </el-select>
        </div>

        <div class="script-context__field">
          <span class="script-context__label">{{ t('scripts.config.scriptTask') }}</span>
          <el-select
            v-model="selectedTaskId"
            size="default"
            :loading="loadingTasks"
            :placeholder="t('scripts.config.scriptTaskPlaceholder')"
            :aria-label="t('scripts.config.scriptTask')"
            :disabled="selectedOutlineVersionId === null || scriptTasks.length === 0"
            filterable
            class="script-context__select script-context__select--task"
          >
            <el-option
              v-for="task in scriptTasks"
              :key="task.id"
              :label="scriptTaskLabel(task)"
              :value="task.id"
            />
          </el-select>
        </div>
      </div>

      <template #meta>
        <span v-if="currentTask" class="count-pill tabular">
          {{ completedPageCount }} / {{ taskTotalPages }}
        </span>
      </template>

      <template #actions>
        <!-- 全页至多 1 处 AI 渐变按钮：抽屉打开时由抽屉提交钮承接渐变预算 -->
        <el-button
          v-if="canContinueBatch"
          :class="{ 'ai-gradient-button': !configurationExpanded }"
          type="primary"
          :icon="Refresh"
          :loading="continuingBatch"
          :disabled="selectedTaskHasActiveJob"
          @click="continueBatch"
        >
          {{ t('scripts.actions.continueBatch') }}
        </el-button>
        <el-button
          v-else
          :class="{ 'ai-gradient-button': !configurationExpanded && !generationDisabled }"
          type="primary"
          :icon="Tickets"
          :loading="generatingBatch"
          :disabled="generationDisabled"
          @click="startNewScriptTask"
        >
          {{ currentTask ? t('scripts.actions.newTask') : t('scripts.actions.generateBatch') }}
        </el-button>

        <el-button
          plain
          :icon="Setting"
          :disabled="selectedProjectId === null"
          @click="openConfigDrawer"
        >
          {{ t('scripts.actions.openConfig') }}
        </el-button>

        <el-button plain :icon="Tickets" @click="openProgressDrawer">
          <span>{{ t('scripts.actions.openProgress') }}</span>
          <span v-if="progressEvents.length > 0" class="count-pill script-btn-pill tabular">
            {{ progressEvents.length }}
          </span>
        </el-button>
      </template>
    </WorkspaceContextBar>

    <!-- 40px 单行阶段状态条：全部就绪自动收折，存在待审/异常/过期时展开 -->
    <StageStatusStrip
      v-if="selectedProjectId !== null && !needsOutline"
      :items="stageItems"
    />

    <!-- 当前任务活跃 / 暂停 / 失败横幅（含整轨渐变进度条、只读锁提示与暂停按钮） -->
    <JobInlineBanner
      v-if="showInlineJobBanner && activeBannerStatus"
      :status="activeBannerStatus"
      lane="llm"
      :title="inlineBannerTitle"
      :summary="activeProgressSummary"
      :percentage="activeProgressPercentage"
      :locked="selectedTaskHasActiveJob"
      :read-only-lock-note="t('scripts.banner.readOnlyLock')"
      :error-code="activeJobOnSelectedTask?.error_code ?? currentTask?.error_code ?? null"
      :error-params="activeJobOnSelectedTask?.error_params ?? null"
      :error-message="currentTaskErrorMessage"
      :can-pause="canSuspendCurrentJob"
      :pausing="suspendingJob"
      :cancel-requested="Boolean(activeJobOnSelectedTask?.cancel_requested)"
      :pause-label="
        currentJobKind === 'script_review'
          ? t('scripts.actions.suspendReview')
          : t('scripts.actions.suspendBatch')
      "
      @pause="suspendJob()"
    >
      <template #actions>
        <el-button
          v-if="!selectedTaskHasActiveJob && canContinueBatch"
          size="small"
          type="primary"
          plain
          :icon="Refresh"
          :loading="continuingBatch"
          @click="continueBatch"
        >
          {{ t('scripts.actions.continueBatch') }}
        </el-button>
        <el-button size="small" plain @click="openProgressDrawer">
          {{ t('scripts.actions.openProgress') }}
        </el-button>
      </template>
    </JobInlineBanner>

    <!-- 后台其它脚本任务运行提示 -->
    <JobInlineBanner
      v-if="otherActiveScriptJob !== null"
      :status="otherActiveScriptJob.status"
      lane="llm"
      :title="t('scripts.banner.otherActiveTitle', { taskId: otherActiveScriptJob.target_id })"
      :summary="t('scripts.banner.otherActiveSummary')"
      :show-progress="false"
      :can-pause="true"
      :pausing="suspendingJob"
      :cancel-requested="otherActiveScriptJob.cancel_requested"
      :pause-label="
        otherActiveScriptJob.kind === 'script_review'
          ? t('scripts.actions.suspendReview')
          : t('scripts.actions.suspendBatch')
      "
      @pause="suspendJob(otherActiveScriptJob)"
    >
      <template #actions>
        <el-button size="small" plain @click="returnToRunningTask(otherActiveScriptJob)">
          {{ t('scripts.actions.viewRunningTask') }}
        </el-button>
      </template>
    </JobInlineBanner>

    <!-- 失效深链接提示 -->
    <el-alert
      v-if="unavailableTaskId !== null"
      type="warning"
      show-icon
      :closable="false"
      :title="t('activityCenter.targetUnavailable')"
    />

    <!-- 手工编辑已有下游生图规格页面后的显式过期提醒 + 前往重编直达链接 -->
    <section
      v-if="editedDownstreamStalePageNos.length > 0 && !staleBannerDismissed"
      class="script-stale-notice sheet"
      role="status"
    >
      <div class="script-stale-notice__copy">
        <el-icon class="script-stale-notice__icon" aria-hidden="true">
          <WarningFilled />
        </el-icon>
        <div>
          <strong>{{ t('scripts.downstreamStale.title') }}</strong>
          <p class="tabular">
            {{
              t('scripts.downstreamStale.description', {
                pages: formatFolioList(editedDownstreamStalePageNos),
              })
            }}
          </p>
        </div>
      </div>
      <div class="script-stale-notice__actions">
        <el-button type="primary" size="small" plain @click="goRecompileImageSpecs">
          <span>{{ t('scripts.actions.goRecompile') }}</span>
          <el-icon class="script-inline-arrow" aria-hidden="true"><ArrowRight /></el-icon>
        </el-button>
        <el-button link size="small" @click="staleBannerDismissed = true">
          {{ t('scripts.actions.close') }}
        </el-button>
      </div>
    </section>

    <!-- 前置空态诊断：缺项目 / 缺大纲 / 缺 LLM（无任务时）/ 无脚本任务 -->
    <EmptyGuidance
      v-if="projects.length === 0 && !loadingProjects"
      kind="missing-project"
      @action="projectManagerVisible = true"
    />

    <EmptyGuidance
      v-else-if="needsOutline && !loadingOutlineVersions"
      kind="missing-outline"
      @action="goOutline"
    />

    <EmptyGuidance
      v-else-if="llmConfigMissing && scriptTasks.length === 0 && !loadingTasks"
      kind="missing-llm"
    />

    <EmptyGuidance
      v-else-if="
        selectedProjectId !== null &&
        selectedOutlineVersionId !== null &&
        scriptTasks.length === 0 &&
        !loadingTasks &&
        unavailableTaskId === null
      "
      kind="custom"
      :title="t('scripts.messages.emptyTasksTitle')"
      :description="
        isSelectedOutlineConfirmed
          ? t('scripts.messages.emptyTasksDescription')
          : t('backendErrors.outline.version_not_confirmed')
      "
      :action-label="
        isSelectedOutlineConfirmed
          ? t('scripts.actions.generateBatch')
          : t('scripts.needsOutline.action')
      "
      @action="isSelectedOutlineConfirmed ? openConfigDrawer() : goOutline()"
    />

    <!-- 100% 宽度主工作区：单层 3 页签（页面脚本 / 分段规划 / 分段角色与场景） -->
    <div v-else class="script-main">
      <el-tabs v-model="activeScriptTab" class="workspace-tabs script-content-tabs">
        <!-- Tab 1：页面脚本 -->
        <el-tab-pane name="pages">
          <template #label>
            <span class="script-tab-label">
              <el-icon aria-hidden="true"><Document /></el-icon>
              <span>{{ t('scripts.tabs.pages') }}</span>
              <span v-if="mergedPages.length > 0" class="count-pill tabular">
                {{ mergedPages.length }}
              </span>
            </span>
          </template>

          <section v-loading="loadingPages" class="sheet script-pages-sheet">
            <div class="script-pages-toolbar workspace-toolbar">
              <el-input
                v-model="pageSearch"
                clearable
                :prefix-icon="Search"
                :placeholder="t('scripts.filters.search')"
                :aria-label="t('scripts.filters.search')"
                class="script-pages-toolbar__search"
              />
              <el-select
                v-model="pageStatusFilter"
                :aria-label="t('scripts.filters.status')"
                class="script-pages-toolbar__select"
              >
                <el-option :label="t('scripts.filters.all')" value="all" />
                <el-option :label="t('scripts.reviewStatus.passed')" value="passed" />
                <el-option :label="t('scripts.filters.pending')" value="pending" />
                <el-option :label="t('scripts.reviewStatus.failed')" value="failed" />
                <el-option :label="t('scripts.filters.manual')" value="manual" />
              </el-select>

              <el-select
                v-if="mergedSections.length > 0"
                v-model="selectedSectionNo"
                clearable
                :placeholder="t('scripts.filters.allSections')"
                :aria-label="t('scripts.sections.title')"
                class="script-pages-toolbar__section-select"
              >
                <el-option
                  v-for="section in mergedSections"
                  :key="section.id"
                  :label="`${t('scripts.sections.sectionNo', { sectionNo: section.section_no })} · ${section.title}`"
                  :value="section.section_no"
                />
              </el-select>

              <el-button v-if="hasActivePageFilters" link type="primary" @click="resetPageFilters">
                {{ t('scripts.filters.clearFilters') }}
              </el-button>

              <span class="workspace-toolbar__spacer" />

              <span class="script-pages-toolbar__count tabular">
                {{ t('scripts.filters.resultCount', { count: filteredPages.length }, filteredPages.length) }}
              </span>

              <div class="script-pages-toolbar__actions">
                <el-button
                  v-if="manualPendingPages.length > 0"
                  plain
                  type="primary"
                  :icon="Refresh"
                  :loading="reviewingPages"
                  :disabled="!canReviewManualPages"
                  @click="reviewEditedPages"
                >
                  {{
                    t(
                      'scripts.actions.reviewEdited',
                      { count: manualPendingPages.length },
                      manualPendingPages.length,
                    )
                  }}
                </el-button>

                <el-button
                  v-if="pendingReviewCount > 0 && pendingReviewCount > manualPendingPages.length"
                  plain
                  :icon="Refresh"
                  :loading="reviewingPages"
                  :disabled="!canReviewPages"
                  @click="reviewPendingPages"
                >
                  {{ t('scripts.actions.reviewPending', { count: pendingReviewCount }) }}
                </el-button>

                <el-button
                  type="primary"
                  :icon="Plus"
                  :disabled="!canEditScripts"
                  @click="openCreateScript"
                >
                  {{ t('scripts.actions.addScript') }}
                </el-button>
              </div>
            </div>

            <!-- <768px 卡片视图 -->
            <div v-if="isMobileViewport && paginatedPages.length > 0" class="script-page-cards">
              <article
                v-for="row in paginatedPages"
                :key="row.id"
                class="script-page-card"
              >
                <header class="script-page-card__head">
                  <div class="script-page-card__folio">
                    <PageFolioBadge :page-no="row.page_no" size="sm" />
                    <span v-if="row.section_no" class="count-pill tabular">S{{ row.section_no }}</span>
                  </div>
                  <div class="script-status-tags">
                    <el-tag
                      size="small"
                      :type="reviewStatusTagType(row.script_review_status)"
                      effect="light"
                    >
                      {{ reviewStatusLabel(row.script_review_status) }}
                    </el-tag>
                    <el-tooltip
                      v-if="row.script_source === 'manual' && row.summary"
                      :content="t('scripts.scriptSource.manualHint')"
                      placement="top"
                    >
                      <el-tag size="small" type="info" effect="plain">
                        {{ t('scripts.scriptSource.manual') }}
                      </el-tag>
                    </el-tooltip>
                  </div>
                </header>

                <p class="script-page-card__summary prose-measure">
                  {{ scriptSummary(row.summary) }}
                </p>

                <div
                  v-if="row.script_review_status === 'failed' && (row.script_review_annotations?.length ?? 0) > 0"
                  class="script-page-card__blockers tabular"
                >
                  <el-icon aria-hidden="true"><WarningFilled /></el-icon>
                  <span>
                    {{
                      t(
                        'scripts.annotations.countBadge',
                        { count: row.script_review_annotations?.length ?? 0 },
                        row.script_review_annotations?.length ?? 0,
                      )
                    }}
                  </span>
                </div>

                <dl class="script-page-card__meta">
                  <div>
                    <dt>{{ t('scripts.bindings.scene') }}</dt>
                    <dd>{{ pageSceneName(row) }}</dd>
                  </div>
                  <div>
                    <dt>{{ t('scripts.bindings.characters') }}</dt>
                    <dd>
                      {{
                        pageCharacterBindings(row)
                          .map((character) => character.name)
                          .join(listSeparator) || t('scripts.bindings.noCharacters')
                      }}
                    </dd>
                  </div>
                  <div>
                    <dt>{{ t('scripts.pages.columns.updatedAt') }}</dt>
                    <dd class="tabular">{{ formatDateTime(row.updated_at) }}</dd>
                  </div>
                </dl>

                <footer class="script-page-card__actions">
                  <el-button size="small" plain :icon="View" @click="openDetail(row)">
                    {{ t('scripts.actions.viewDetail') }}
                  </el-button>
                  <el-button
                    size="small"
                    type="primary"
                    plain
                    :icon="EditPen"
                    :disabled="!canEditScripts"
                    @click="openEditScript(row)"
                  >
                    {{ t('projects.edit') }}
                  </el-button>
                  <el-button
                    size="small"
                    link
                    type="danger"
                    :icon="Delete"
                    :disabled="!canEditScripts"
                    @click="clearManualScript(row)"
                  >
                    {{ t('scripts.actions.clearScript') }}
                  </el-button>
                </footer>
              </article>
            </div>

            <!-- >=768px 弹性列宽表格：不固定操作列，消除 1024px 表头覆盖 -->
            <el-table
              v-else-if="paginatedPages.length > 0"
              :data="paginatedPages"
              class="script-results__table"
              :aria-label="t('scripts.pages.title')"
            >
              <el-table-column
                :label="t('scripts.pages.columns.pageNo')"
                :width="isCompactTableViewport ? 62 : 74"
              >
                <template #default="{ row }">
                  <div class="script-folio-cell">
                    <PageFolioBadge :page-no="row.page_no" size="sm" />
                    <span v-if="row.section_no" class="script-folio-cell__section tabular">
                      S{{ row.section_no }}
                    </span>
                  </div>
                </template>
              </el-table-column>

              <el-table-column
                :label="t('scripts.pages.columns.status')"
                :width="isCompactTableViewport ? 108 : 144"
              >
                <template #default="{ row }">
                  <div class="script-status-tags">
                    <el-tooltip
                      :disabled="!row.script_review_error"
                      :content="row.script_review_error || ''"
                      placement="top"
                    >
                      <el-tag
                        size="small"
                        :type="reviewStatusTagType(row.script_review_status)"
                        effect="light"
                      >
                        {{ reviewStatusLabel(row.script_review_status) }}
                      </el-tag>
                    </el-tooltip>
                    <el-tooltip
                      v-if="row.script_source === 'manual' && row.summary"
                      :content="t('scripts.scriptSource.manualHint')"
                      placement="top"
                    >
                      <el-tag size="small" type="info" effect="plain">
                        {{ t('scripts.scriptSource.manual') }}
                      </el-tag>
                    </el-tooltip>
                    <span
                      v-if="
                        row.script_review_status === 'failed' &&
                        (row.script_review_annotations?.length ?? 0) > 0
                      "
                      class="script-blocker-chip tabular"
                    >
                      {{
                        t(
                          'scripts.annotations.countBadge',
                          { count: row.script_review_annotations?.length ?? 0 },
                          row.script_review_annotations?.length ?? 0,
                        )
                      }}
                    </span>
                  </div>
                </template>
              </el-table-column>

              <el-table-column
                :label="t('scripts.pages.columns.summary')"
                :min-width="isCompactTableViewport ? 116 : 180"
              >
                <template #default="{ row }">
                  <div class="script-summary-cell">
                    <span class="script-results__summary prose-measure">
                      {{ scriptSummary(row.summary) }}
                    </span>
                    <span
                      v-if="isCompactTableViewport"
                      class="script-summary-cell__time tabular"
                    >
                      {{ formatDateTime(row.updated_at) }}
                    </span>
                  </div>
                </template>
              </el-table-column>

              <el-table-column
                :label="t('scripts.bindings.characters')"
                :min-width="isCompactTableViewport ? 94 : 96"
              >
                <template #default="{ row }">
                  <span class="script-cell-text">
                    {{
                      pageCharacterBindings(row)
                        .map((character) => character.name)
                        .join(listSeparator) || t('scripts.bindings.noCharacters')
                    }}
                  </span>
                </template>
              </el-table-column>

              <el-table-column
                :label="t('scripts.bindings.scene')"
                :min-width="isCompactTableViewport ? 76 : 100"
              >
                <template #default="{ row }">
                  <span class="script-cell-text">{{ pageSceneName(row) }}</span>
                </template>
              </el-table-column>

              <el-table-column
                v-if="!isCompactTableViewport"
                :label="t('scripts.pages.columns.updatedAt')"
                width="106"
              >
                <template #default="{ row }">
                  <span class="script-updated-cell tabular">{{ formatDateTime(row.updated_at) }}</span>
                </template>
              </el-table-column>

              <el-table-column
                :label="t('scripts.pages.columns.actions')"
                width="172"
              >
                <template #default="{ row }">
                  <div class="table-actions">
                    <el-button link type="primary" :icon="View" @click="openDetail(row)">
                      {{ t('scripts.actions.viewDetail') }}
                    </el-button>
                    <el-button
                      link
                      type="primary"
                      :icon="EditPen"
                      :disabled="!canEditScripts"
                      @click="openEditScript(row)"
                    >
                      {{ t('projects.edit') }}
                    </el-button>
                    <el-dropdown trigger="click">
                      <el-button link :icon="MoreFilled" :aria-label="t('ux.moreActions')" />
                      <template #dropdown>
                        <el-dropdown-menu>
                          <el-dropdown-item
                            :icon="Delete"
                            :disabled="!canEditScripts"
                            @click="clearManualScript(row)"
                          >
                            {{ t('scripts.actions.clearScript') }}
                          </el-dropdown-item>
                        </el-dropdown-menu>
                      </template>
                    </el-dropdown>
                  </div>
                </template>
              </el-table-column>
            </el-table>

            <el-empty
              v-else
              class="script-results__empty"
              :description="
                hasActivePageFilters ? t('scripts.messages.emptyFilteredTitle') : t('scripts.pages.empty')
              "
              :image-size="96"
            >
              <el-button v-if="hasActivePageFilters" plain @click="resetPageFilters">
                {{ t('scripts.filters.clearFilters') }}
              </el-button>
            </el-empty>

            <div v-if="filteredPages.length > pageTablePageSize" class="script-results__pagination">
              <el-pagination
                v-model:current-page="pageTablePage"
                v-model:page-size="pageTablePageSize"
                :total="filteredPages.length"
                :page-sizes="[10, 20, 50]"
                layout="total, sizes, prev, pager, next, jumper"
                background
              />
            </div>
          </section>
        </el-tab-pane>

        <!-- Tab 2：分段规划 -->
        <el-tab-pane name="sections">
          <template #label>
            <span class="script-tab-label">
              <el-icon aria-hidden="true"><Tickets /></el-icon>
              <span>{{ t('scripts.tabs.sections') }}</span>
              <span v-if="mergedSections.length > 0" class="count-pill tabular">
                {{ mergedSections.length }}
              </span>
            </span>
          </template>

          <section v-loading="loadingSections" class="sheet script-sections-sheet">
            <header class="script-sheet-header">
              <div>
                <h2>{{ t('scripts.sections.title') }}</h2>
                <p>{{ t('scripts.sections.description') }}</p>
              </div>
              <el-button
                v-if="mergedSections.length > 0"
                type="danger"
                plain
                size="small"
                :icon="Delete"
                :disabled="!canDeleteTaskSections"
                @click="deleteCurrentTaskSections"
              >
                {{ t('scripts.actions.deleteTaskSections') }}
              </el-button>
            </header>

            <el-empty
              v-if="mergedSections.length === 0"
              class="script-sections__empty"
              :description="t('scripts.sections.empty')"
              :image-size="88"
            />

            <div v-else class="script-sections__grid">
              <article
                v-for="section in mergedSections"
                :key="section.id"
                class="script-section-card"
                :class="{ 'script-section-card--active': selectedSectionNo === section.section_no }"
              >
                <div class="script-section-card__top">
                  <div class="script-section-card__identity">
                    <span class="count-pill tabular">
                      {{ t('scripts.sections.sectionNo', { sectionNo: section.section_no }) }}
                    </span>
                    <span class="script-section-card__range tabular">
                      {{ sectionPageRange(section) }}
                    </span>
                  </div>
                  <el-tag :type="sectionStatusTagType(section.status)" size="small" effect="light">
                    {{ sectionStatusLabel(section.status) }}
                  </el-tag>
                </div>

                <h3 class="script-section-card__title">{{ section.title }}</h3>
                <p class="script-section-card__desc prose-measure">{{ section.description }}</p>

                <p v-if="section.error_message" class="script-section-card__error">
                  {{ section.error_message }}
                </p>

                <div class="script-section-card__footer">
                  <el-button
                    link
                    type="primary"
                    size="small"
                    @click="viewSectionPages(section.section_no)"
                  >
                    <span>{{ t('scripts.actions.filterSectionPages') }}</span>
                    <el-icon class="script-inline-arrow" aria-hidden="true"><ArrowRight /></el-icon>
                  </el-button>
                </div>
              </article>
            </div>
          </section>
        </el-tab-pane>

        <!-- Tab 3：分段角色与场景（英文 Section Cast & Scenes） -->
        <el-tab-pane name="cast-scenes">
          <template #label>
            <span class="script-tab-label">
              <el-icon aria-hidden="true"><View /></el-icon>
              <span>{{ t('scripts.tabs.castScenes') }}</span>
              <span v-if="visualCharacters.length + scenes.length > 0" class="count-pill tabular">
                {{ visualCharacters.length + scenes.length }}
              </span>
            </span>
          </template>

          <section v-loading="loadingVisualSettings" class="sheet script-cast-sheet">
            <header class="script-sheet-header">
              <div>
                <h2>{{ t('scripts.visual.title') }}</h2>
                <p>{{ t('scripts.visual.description') }}</p>
              </div>
            </header>

            <div class="visual-settings__grid">
              <div class="visual-settings__column">
                <div class="visual-settings__col-head">
                  <h3>{{ t('scripts.visual.characters') }}</h3>
                  <span v-if="groupedVisualCharacters.length > 0" class="count-pill tabular">
                    {{ groupedVisualCharacters.length }}
                  </span>
                </div>

                <el-empty
                  v-if="groupedVisualCharacters.length === 0"
                  :description="t('scripts.visual.emptyCharacters')"
                  :image-size="72"
                />

                <el-collapse
                  v-else
                  v-model="expandedCharacterGroups"
                  class="visual-character-groups"
                >
                  <el-collapse-item
                    v-for="group in groupedVisualCharacters"
                    :key="group.character_key"
                    :name="group.character_key"
                  >
                    <template #title>
                      <span class="visual-character-group__title">
                        <span>{{ group.name || t('imageGeneration.emptyText') }}</span>
                        <span class="count-pill tabular">{{ group.items.length }}</span>
                      </span>
                    </template>
                    <details class="script-technical-details">
                      <summary>{{ t('visualSettings.review.technicalDetails') }}</summary>
                      <p class="technical-detail">
                        {{ t('scripts.visual.characterKeys') }} · {{ group.character_key }}
                      </p>
                    </details>
                    <article
                      v-for="character in group.items"
                      :key="character.id"
                      class="visual-card"
                    >
                      <div class="visual-card__head">
                        <span v-if="character.section_no" class="count-pill tabular">
                          S{{ character.section_no }}
                        </span>
                        <strong>
                          {{
                            character.section_role ||
                            character.current_state ||
                            t('imageGeneration.emptyText')
                          }}
                        </strong>
                      </div>
                      <p class="prose-measure">
                        {{ character.current_clothing || character.current_state || character.section_role }}
                      </p>
                    </article>
                  </el-collapse-item>
                </el-collapse>
              </div>

              <div class="visual-settings__column">
                <div class="visual-settings__col-head">
                  <h3>{{ t('scripts.visual.scenes') }}</h3>
                  <span v-if="scenes.length > 0" class="count-pill tabular">
                    {{ scenes.length }}
                  </span>
                </div>

                <el-empty
                  v-if="scenes.length === 0"
                  :description="t('scripts.visual.emptyScenes')"
                  :image-size="72"
                />

                <div v-else class="visual-scene-list">
                  <article v-for="scene in scenes" :key="scene.id" class="visual-card">
                    <strong>{{ scene.name }}</strong>
                    <p class="prose-measure">{{ scene.environment_details }}</p>
                    <details class="script-technical-details">
                      <summary>{{ t('visualSettings.review.technicalDetails') }}</summary>
                      <p class="technical-detail">
                        {{ t('scripts.visual.sceneKey') }} · {{ scene.scene_key }}
                      </p>
                    </details>
                  </article>
                </div>
              </div>
            </div>
          </section>
        </el-tab-pane>
      </el-tabs>
    </div>

    <!-- 右侧抽屉 1：生成配置与危险操作 -->
    <ScriptRunConfigDrawer
      v-model:visible="configurationExpanded"
      v-model:total-pages="totalPages"
      v-model:user-requirement="userRequirement"
      :selected-outline-version="selectedOutlineVersion"
      :is-selected-outline-confirmed="isSelectedOutlineConfirmed"
      :current-task="currentTask"
      :can-generate="canGenerate"
      :can-continue="canContinueBatch"
      :generating-batch="generatingBatch"
      :continuing-batch="continuingBatch"
      :can-delete-task-sections="canDeleteTaskSections"
      :can-delete-all-scripts="canDeleteAllScripts"
      :is-read-only-locked="selectedTaskHasActiveJob"
      @generate-batch="generateBatch"
      @continue-batch="continueBatch"
      @delete-task-sections="deleteCurrentTaskSections"
      @delete-all-scripts="deleteAllScripts"
      @go-outline="goOutline"
    />

    <!-- 右侧抽屉 2：运行日志与时间线 -->
    <ScriptProgressDrawer
      v-model:visible="progressDrawerVisible"
      :events="progressEvents"
      :job-status="progressDrawerStatus"
      :is-active="selectedTaskHasActiveJob"
      :percentage="activeProgressPercentage"
      :progress-summary="activeProgressSummary"
      :can-suspend="canSuspendCurrentJob"
      :suspending="suspendingJob"
      :cancel-requested="Boolean(activeJobOnSelectedTask?.cancel_requested)"
      :suspend-label="
        currentJobKind === 'script_review'
          ? t('scripts.actions.suspendReview')
          : t('scripts.actions.suspendBatch')
      "
      @suspend="suspendJob()"
    />

    <!-- 右侧抽屉 3：页面详情 -->
    <ScriptPageDetailDrawer
      v-model:visible="detailVisible"
      :page="selectedPage"
      :character-bindings="selectedPage ? pageCharacterBindings(selectedPage) : []"
      :character-details="selectedPage ? pageCharacterDetails(selectedPage) : []"
      :scene-name="selectedPage ? pageSceneName(selectedPage) : ''"
      :scene-details="selectedPage ? pageSceneDetails(selectedPage) : null"
      :conditions="
        selectedPage
          ? pageConditions(selectedPage)
          : { time_of_day: '', weather: '', lighting: '', atmosphere: '' }
      "
      :can-edit="canEditScripts"
      :review-status-label="selectedPage ? reviewStatusLabel(selectedPage.script_review_status) : ''"
      :review-status-tag-type="
        selectedPage ? reviewStatusTagType(selectedPage.script_review_status) : 'info'
      "
      @edit="openEditScript"
    />

    <!-- 右侧抽屉 4：双栏页面编辑抽屉（880px，含字段级 blocked 批注、未保存拦截与 Ctrl/Cmd+S） -->
    <ScriptPageEditorDrawer
      ref="scriptEditorRef"
      v-model:visible="scriptDialogVisible"
      v-model:page-no="scriptFormPageNo"
      :mode="scriptDialogMode"
      :max-page-no="currentTask?.total_pages ?? totalPages"
      :disable-page-no="
        currentTask?.mode === 'single' && currentTask?.target_page_no !== null
      "
      :page="editingPage"
      :form="scriptForm"
      :scenes="scenes"
      :characters="editorCharacters"
      :loading-visual-settings="loadingVisualSettings"
      :can-save="canEditScripts"
      :saving="savingScript"
      :is-read-only-locked="selectedTaskHasActiveJob"
      @update-field="updateScriptFormField"
      @update-condition="updateScriptFormCondition"
      @save="saveManualScript"
    />

    <!-- 空项目引导直开项目管理弹窗 -->
    <ProjectManagerDialog
      v-model="projectManagerVisible"
      @created="handleProjectCreated"
    />
  </section>
</template>

<style scoped>
.script-workspace-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.script-context__selectors {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
  flex: 1 1 320px;
  min-width: 0;
}

.script-context__field {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.script-context__label {
  flex: 0 0 auto;
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
}

.script-context__select--outline {
  width: min(100%, 240px);
}

.script-context__select--task {
  width: min(100%, 290px);
}

.script-btn-pill {
  margin-left: 6px;
}

.script-stale-notice {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 14px;
  padding: 12px 16px;
  border-color: var(--c-job-suspended-border);
  background: var(--c-job-suspended-bg);
}

.script-stale-notice__copy {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  min-width: 0;
}

.script-stale-notice__icon {
  flex: 0 0 auto;
  margin-top: 2px;
  color: var(--c-job-suspended-fg);
  font-size: 16px;
}

.script-stale-notice__copy strong {
  display: block;
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
}

.script-stale-notice__copy p {
  margin: 2px 0 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.45;
}

.script-stale-notice__actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.script-inline-arrow {
  margin-left: 4px;
  font-size: 13px;
}

.script-main {
  min-width: 0;
  width: 100%;
}

.script-content-tabs {
  min-width: 0;
}

.script-tab-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.script-pages-sheet,
.script-sections-sheet,
.script-cast-sheet {
  overflow: hidden;
  min-width: 0;
}

.script-pages-toolbar {
  padding: 12px 16px;
  border-bottom: 1px solid var(--c-border);
  background: var(--c-surface-subtle);
}

.script-pages-toolbar__search {
  width: min(100%, 260px);
}

.script-pages-toolbar__select {
  width: 136px;
}

.script-pages-toolbar__section-select {
  width: 180px;
}

.script-pages-toolbar__count {
  color: var(--c-ink-muted);
  font-size: 12px;
  white-space: nowrap;
}

.script-pages-toolbar__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.script-pages-toolbar__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.script-results__table {
  width: 100%;
}

.script-results__table :deep(th .cell) {
  word-break: normal;
  overflow-wrap: break-word;
}

.script-folio-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 3px;
}

.script-folio-cell__section {
  color: var(--c-ink-muted);
  font-family: var(--font-mono);
  font-size: 11px;
}

.script-status-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
}

.script-blocker-chip {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 6px;
  border: 1px solid var(--c-job-failed-border);
  border-radius: var(--radius-pill);
  background: var(--c-job-failed-bg);
  color: var(--c-job-failed-fg);
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
}

.script-summary-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.script-results__summary {
  display: -webkit-box;
  overflow: hidden;
  color: var(--c-ink-primary);
  font-size: 13px;
  line-height: 1.5;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  overflow-wrap: anywhere;
}

.script-summary-cell__time,
.script-updated-cell {
  color: var(--c-ink-muted);
  font-size: 12px;
  white-space: nowrap;
}

.script-cell-text {
  color: var(--c-ink-secondary);
  font-size: 13px;
  overflow-wrap: anywhere;
}

.table-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
}

.table-actions :deep(.el-button) {
  margin-left: 0;
  padding-left: 4px;
  padding-right: 4px;
}

.script-results__pagination {
  display: flex;
  justify-content: flex-end;
  padding: 12px 16px 16px;
  border-top: 1px solid var(--c-border);
}

.script-results__empty {
  padding: 48px 16px;
}

/* <768px 移动端页面脚本卡片视图 */
.script-page-cards {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
}

.script-page-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.script-page-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.script-page-card__folio {
  display: flex;
  align-items: center;
  gap: 6px;
}

.script-page-card__summary {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 14px;
  overflow-wrap: anywhere;
}

.script-page-card__blockers {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  align-self: flex-start;
  padding: 3px 8px;
  border: 1px solid var(--c-job-failed-border);
  border-radius: var(--radius-pill);
  background: var(--c-job-failed-bg);
  color: var(--c-job-failed-fg);
  font-size: 12px;
  font-weight: 600;
}

.script-page-card__meta {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px 12px;
  margin: 0;
  padding-top: 8px;
  border-top: 1px solid var(--c-border);
}

.script-page-card__meta dt {
  color: var(--c-ink-muted);
  font-size: 11px;
}

.script-page-card__meta dd {
  margin: 2px 0 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  overflow-wrap: anywhere;
}

.script-page-card__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--c-border);
}

.script-page-card__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

/* Tab 2：分段规划 */
.script-sheet-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 16px;
  padding: 16px 18px 14px;
  border-bottom: 1px solid var(--c-border);
}

.script-sheet-header h2 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.script-sheet-header p {
  margin: 4px 0 0;
  color: var(--c-ink-muted);
  font-size: 13px;
  line-height: 1.45;
}

.script-sections__empty {
  padding: 36px 16px;
}

.script-sections__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 280px), 1fr));
  gap: 12px;
  padding: 16px 18px 18px;
}

.script-section-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  padding: 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
  transition: border-color 140ms ease, background-color 140ms ease;
}

.script-section-card:hover {
  border-color: var(--c-border-strong);
}

.script-section-card--active {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
}

.script-section-card__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.script-section-card__identity {
  display: flex;
  align-items: center;
  gap: 8px;
}

.script-section-card__range {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.script-section-card__title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.4;
}

.script-section-card__desc {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.script-section-card__error {
  margin: 0;
  color: var(--c-job-failed-fg);
  font-size: 12px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.script-section-card__footer {
  margin-top: auto;
  padding-top: 6px;
  border-top: 1px solid var(--c-border);
}

/* Tab 3：分段角色与场景 */
.visual-settings__grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  align-items: start;
  gap: 16px;
  padding: 16px 18px 18px;
}

.visual-settings__column {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}

.visual-settings__col-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.visual-settings__col-head h3 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
}

.visual-scene-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.visual-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  padding: 12px 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.visual-card__head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.visual-card strong {
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
}

.visual-card p {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.visual-character-groups {
  display: flex;
  flex-direction: column;
  gap: 10px;
  border: 0;
}

.visual-character-groups :deep(.el-collapse-item) {
  overflow: hidden;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.visual-character-groups :deep(.el-collapse-item__header) {
  height: 44px;
  min-height: 44px;
  padding: 0 14px;
  border-bottom: 0;
  font-weight: 600;
  color: var(--c-ink-primary);
}

.visual-character-groups :deep(.el-collapse-item__wrap) {
  border-bottom: 0;
}

.visual-character-groups :deep(.el-collapse-item__content) {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 0 14px 14px;
}

.visual-character-group__title {
  display: flex;
  align-items: center;
  min-width: 0;
  gap: 8px;
}

.visual-character-group__title > span:first-child {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.script-technical-details {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.script-technical-details summary {
  cursor: pointer;
}

.script-technical-details p {
  margin: 4px 0 0;
}

@media (max-width: 1023.98px) {
  .visual-settings__grid {
    grid-template-columns: 1fr;
  }

  .script-context__select--outline,
  .script-context__select--task {
    width: min(100%, 220px);
  }
}

@media (max-width: 767.98px) {
  .script-context__selectors {
    flex-direction: column;
    align-items: stretch;
  }

  .script-context__field {
    flex-direction: column;
    align-items: stretch;
    gap: 4px;
  }

  .script-context__select--outline,
  .script-context__select--task {
    width: 100%;
  }

  .script-pages-toolbar__search,
  .script-pages-toolbar__select,
  .script-pages-toolbar__section-select {
    width: 100%;
  }

  .script-pages-toolbar__actions {
    width: 100%;
    justify-content: flex-end;
  }
}
</style>
