<script setup lang="ts">
import { EditPen, MagicStick, Refresh, RefreshLeft, Search, Setting, View } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter, type RouteLocationRaw } from 'vue-router'

import { apiErrorMessage } from '@/api/errors'
import {
  compileImageSpecs,
  createImageSpecPreset,
  deleteImageSpecPreset,
  getImageSpecCompilation,
  listImageSpecCompilations,
  listImageSpecPresets,
  listImageSpecs,
  resetImageSpec,
  updateImageSpec,
  updateImageSpecPreset,
  type ImagePromptType,
  type ImageSpec,
  type ImageSpecCompilation,
  type ImageSpecPreset,
  type ImageSpecPresetKind,
} from '@/api/imageSpecs'
import { isTerminalJobStatus, type JobStatus } from '@/api/jobs'
import { listProjectCharacters, type ProjectCharacter } from '@/api/outline'
import { listProjectScripts, type ComicScript } from '@/api/scripts'
import { listLLMConfigs } from '@/api/settings'
import {
  listProjectProps,
  listProjectScenes,
  listVisualAssets,
  type ProjectProp,
  type ProjectScene,
  type VisualAsset,
} from '@/api/visualSettings'
import ImageSpecConfigDrawer from '@/components/imageSpecs/ImageSpecConfigDrawer.vue'
import ImageSpecEditorDrawer from '@/components/imageSpecs/ImageSpecEditorDrawer.vue'
import {
  buildImageSpecStageItems,
  IMAGE_SPEC_PROMPT_TYPE_ORDER,
  parsePromptType,
  resolvePageSpecForType,
  shouldAutoOpenSpecConfigDrawer,
  type ImageSpecDrawerSection,
} from '@/components/imageSpecs/imageSpecUi'
import JobInlineBanner from '@/components/jobs/JobInlineBanner.vue'
import ProjectManagerDialog from '@/components/layout/ProjectManagerDialog.vue'
import { buildSettingsTabLocation } from '@/components/layout/shellNavigation'
import { isActiveLlmConfigReady } from '@/components/outline/outlineUi'
import EmptyGuidance from '@/components/workspace/EmptyGuidance.vue'
import PageFolioBadge from '@/components/workspace/PageFolioBadge.vue'
import ReferenceImagePlan from '@/components/workspace/ReferenceImagePlan.vue'
import type { StageStatusItem } from '@/components/workspace/stageStatus'
import StageStatusStrip from '@/components/workspace/StageStatusStrip.vue'
import WorkspaceContextBar from '@/components/workspace/WorkspaceContextBar.vue'
import { useJob } from '@/composables/useJob'
import { usePromptLanguage } from '@/composables/usePromptLanguage'
import {
  applyImageSpecCompileRunToCompilation,
  createImageSpecCompileRunState,
  reduceImageSpecCompileEvent,
} from '@/runs/imageSpecCompile'
import { useActivityCenterStore } from '@/stores/activityCenter'
import { useJobsStore } from '@/stores/jobs'
import { useProjectContextStore } from '@/stores/projectContext'
import { normalizeActivityStatus } from '@/utils/workspaceActivity'

type LegacyReadinessItem = {
  key: string
  label: string
  detail: string
  status: 'ready' | 'pending' | 'blocked' | 'info'
  to?: RouteLocationRaw
  actionLabel?: string
}

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const projectContext = useProjectContextStore()
const activityCenter = useActivityCenterStore()
const jobsStore = useJobsStore()
const { selectedProjectId, projects } = storeToRefs(projectContext)

const tasks = ref<ComicScript[]>([])
const presets = ref<ImageSpecPreset[]>([])
const specs = ref<ImageSpec[]>([])
const specCompilations = ref<ImageSpecCompilation[]>([])
const approvedAssets = ref<VisualAsset[]>([])
const projectCharacters = ref<ProjectCharacter[]>([])
const projectScenes = ref<ProjectScene[]>([])
const projectProps = ref<ProjectProp[]>([])
const selectedTaskId = ref<number | null>(null)
const shotPresetId = ref<number | null>(null)
const negativePresetId = ref<number | null>(null)
const promptLanguage = usePromptLanguage(selectedTaskId)
const concurrency = ref(8)
const overwriteManual = ref(false)
const compileSubmitting = ref(false)
const compileSuspending = ref(false)
const selectedCompilationId = ref<number | null>(null)
const loadingTasks = ref(false)
const llmConfigMissing = ref(false)
const projectManagerVisible = ref(false)
const configDrawerVisible = ref(false)
const configDrawerSection = ref<ImageSpecDrawerSection>('config')
const drawerOpenedAutomatically = ref(false)
const dismissedAutoDrawerTaskId = ref<number | null>(null)
const selectedPromptType = ref<ImagePromptType>(
  parsePromptType(
    typeof localStorage !== 'undefined' ? localStorage.getItem('comaic-image-spec-prompt-type') : null,
  ),
)
const taskLocationUnavailable = ref(false)
const compilationLocationUnavailable = ref(false)
const targetUnavailable = computed(
  () => taskLocationUnavailable.value || compilationLocationUnavailable.value,
)
let projectLoadToken = 0
let taskLoadToken = 0
let viewMounted = true
let compileFinalizing = false
let lastNotifiedTerminalJobId: number | null = null
let compileRunBaseline: ImageSpecCompilation | null = null

type CompilationFailure = {
  code: string | null
  message: string
  completedSpecs: number
  failedPages: number[]
}

const sortedFailedPageNumbers = (items: ReadonlyArray<{ page_no: unknown }>) =>
  items
    .map((item) => Number(item.page_no))
    .filter((page) => Number.isInteger(page) && page > 0)
    .sort((left, right) => left - right)

// 准备失败可能尚未创建编译记录；保留本次请求错误，不能只依赖结果面板或短暂 toast。
const compileFailure = ref<CompilationFailure | null>(null)
const compileFailureMessage = computed(() => {
  const failure = compileFailure.value
  if (failure === null) return ''
  if (failure.code) {
    const key = `backendErrors.${failure.code}`
    const translated = t(key)
    if (translated !== key) return translated
  }
  return failure.message || t('imageSpecs.errors.compile')
})

const compileClock = ref(Date.now())
const compileClockStartedAt = ref(Date.now())
let compileClockTimer: ReturnType<typeof setInterval> | null = null
const stopCompileClock = () => {
  if (compileClockTimer !== null) clearInterval(compileClockTimer)
  compileClockTimer = null
}
const startCompileClock = (startedAt?: number) => {
  const start = startedAt && Number.isFinite(startedAt) ? startedAt : Date.now()
  compileClockStartedAt.value = start
  compileClock.value = Math.max(Date.now(), start)
  if (compileClockTimer === null) {
    compileClockTimer = setInterval(() => {
      compileClock.value = Date.now()
    }, 1000)
  }
}

const queryId = (value: unknown) => {
  const id = Number(value)
  return Number.isInteger(id) && id > 0 ? id : null
}
const legacyActivityLocation = computed(() => route.query.activity_legacy === '1')

// 默认直达逐页提示词结果列表；兼容历史 URL query tab=compile / presets。
const activeSpecTab = ref<'compile' | 'presets' | 'results'>(
  ['compile', 'presets', 'results'].includes(String(route.query.tab))
    ? (String(route.query.tab) as 'compile' | 'presets' | 'results')
    : 'results',
)
const specPageSearch = ref('')
const specListPage = ref(1)
const specListPageSize = ref(10)

const detailSpec = ref<ImageSpec | null>(null)
const detailVisible = ref(false)
const editingSpec = ref<ImageSpec | null>(null)
const editorVisible = ref(false)
const specSaving = ref(false)
const specResetting = ref(false)
const presetDialogVisible = ref(false)
const presetSaving = ref(false)
const editingPresetId = ref<number | null>(null)
const presetForm = reactive({
  name: '',
  kind: 'shot_planner_system_prompt' as ImageSpecPresetKind,
  description: '',
  content: '',
  tag_content: '',
  natural_language_content: '',
  is_default: false,
})

const promptTypeOrder: ImagePromptType[] = [...IMAGE_SPEC_PROMPT_TYPE_ORDER]
const promptTypeSegmentOptions = computed(() =>
  promptTypeOrder.map((type) => ({
    label: t(`imageSpecs.promptTypes.${type}`),
    value: type,
  })),
)

const latestSpecCompilation = computed(() =>
  compilationLocationUnavailable.value
    ? null
    : specCompilations.value.find((item) => item.id === selectedCompilationId.value) ??
      specCompilations.value[0] ??
      null,
)
const activeTaskCompilation = computed(
  () => specCompilations.value.find((item) => ['pending', 'running'].includes(item.status)) ?? null,
)
const compilationActive = computed(() =>
  ['pending', 'running'].includes(latestSpecCompilation.value?.status ?? ''),
)
const compiling = computed(() => compileSubmitting.value || compilationActive.value)
const latestCompilationErrorMessage = computed(() => {
  const comp = latestSpecCompilation.value
  if (!comp) return ''
  if (comp.error_code) {
    const key = `backendErrors.${comp.error_code}`
    const translated = t(key)
    if (translated !== key) return translated
  }
  return comp.error_message || ''
})

const syncCompileBaseline = (items: ImageSpecCompilation[], compilationId: number | null) => {
  const current = items.find((item) => item.id === compilationId) ?? items[0] ?? null
  compileRunBaseline = current ? { ...current } : null
}

const replaceCompilation = (
  next: ImageSpecCompilation,
  options: { updateBaseline?: boolean } = {},
) => {
  const index = specCompilations.value.findIndex((item) => item.id === next.id)
  if (index >= 0) {
    const updated = [...specCompilations.value]
    updated.splice(index, 1, next)
    specCompilations.value = updated
  } else {
    specCompilations.value = [next, ...specCompilations.value]
  }
  if (
    options.updateBaseline &&
    (selectedCompilationId.value === null || selectedCompilationId.value === next.id)
  ) {
    compileRunBaseline = { ...next }
  }
}

const compileJob = useJob(
  'image_spec_compilation',
  computed(() => latestSpecCompilation.value?.id ?? null),
  {
    enabled: compilationActive,
    reducer: reduceImageSpecCompileEvent,
    initialState: () =>
      createImageSpecCompileRunState(
        compileRunBaseline && compileRunBaseline.id === latestSpecCompilation.value?.id
          ? compileRunBaseline
          : null,
      ),
    onEvent: (event, job, runState) => {
      if (!job) return
      const targetId = job.target_id
      const current = specCompilations.value.find((item) => item.id === targetId)
      if (!current) return
      if (event.type === 'status' && isTerminalJobStatus(event.data.status)) {
        // 后端先发终态 status 再发 done；等待 done 到达后再切换终态并回读完整规格，
        // 避免提前关闭 compilationActive 导致 EventSource 在 done 前断连。
        replaceCompilation({
          ...current,
          total_pages: runState.totalPages > 0 ? runState.totalPages : current.total_pages,
          completed_pages: Math.max(current.completed_pages, runState.completedPages),
          total_specs: runState.totalSpecs > 0 ? runState.totalSpecs : current.total_specs,
          completed_specs: Math.max(current.completed_specs, runState.completedSpecs),
          failed_pages: runState.failedPages.length > 0 ? runState.failedPages : current.failed_pages,
        })
        return
      }
      if (event.type === 'progress' || event.type === 'status' || event.type === 'error') {
        const updated = applyImageSpecCompileRunToCompilation(current, runState)
        replaceCompilation(updated)
        syncCompilationActivity(updated, job.project_id ?? selectedProjectId.value, job.id)
      }
    },
    onDone: async (doneJob, runState) => {
      const targetId = doneJob.target_id
      const token = taskLoadToken
      compileFinalizing = true
      try {
        const current = specCompilations.value.find((item) => item.id === targetId)
        if (current) {
          replaceCompilation(applyImageSpecCompileRunToCompilation(current, runState))
        }
        let refreshed: ImageSpecCompilation | null = null
        try {
          refreshed = await getImageSpecCompilation(targetId)
          syncCompilationActivity(refreshed, doneJob.project_id ?? selectedProjectId.value, doneJob.id)
        } catch (error) {
          if (viewMounted && token === taskLoadToken && latestSpecCompilation.value?.id === targetId) {
            ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.errors.load')))
          }
        }
        if (!viewMounted || token !== taskLoadToken) return
        const finalComp = refreshed ?? specCompilations.value.find((item) => item.id === targetId) ?? null
        if (finalComp === null || finalComp.script_id !== selectedTaskId.value) return
        replaceCompilation(finalComp, { updateBaseline: true })
        try {
          const [specItems, compilationItems] = await Promise.all([
            listImageSpecs(finalComp.script_id),
            listImageSpecCompilations(finalComp.script_id),
          ])
          if (viewMounted && token === taskLoadToken && selectedTaskId.value === finalComp.script_id) {
            specs.value = specItems
            specCompilations.value = compilationItems
            syncCompileBaseline(compilationItems, selectedCompilationId.value)
          }
        } catch (error) {
          if (viewMounted && token === taskLoadToken) {
            ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.errors.load')))
          }
        }
        if (!viewMounted || token !== taskLoadToken || selectedTaskId.value !== finalComp.script_id) return
        if (doneJob.status === 'suspended' || finalComp.status === 'suspended') {
          compileFailure.value = null
          if (lastNotifiedTerminalJobId !== doneJob.id) {
            lastNotifiedTerminalJobId = doneJob.id
            ElMessage.info(t('imageSpecs.messages.suspended'))
          }
          return
        }
        const hasFailures =
          doneJob.status === 'failed' ||
          finalComp.status === 'failed' ||
          finalComp.failed_pages.length > 0
        if (hasFailures) {
          const code = finalComp.error_code ?? doneJob.error_code ?? runState.errorCode ?? null
          compileFailure.value = {
            code,
            message: finalComp.error_message ?? t('imageSpecs.errors.compile'),
            completedSpecs: Math.max(finalComp.completed_specs, runState.completedSpecs),
            failedPages: sortedFailedPageNumbers(finalComp.failed_pages),
          }
          if (lastNotifiedTerminalJobId !== doneJob.id) {
            lastNotifiedTerminalJobId = doneJob.id
            if (finalComp.completed_specs > 0) {
              ElMessage.warning(t('imageSpecs.messages.compiledWithFailures'))
            } else {
              ElMessage.error(compileFailureMessage.value)
            }
          }
          return
        }
        compileFailure.value = null
        activeSpecTab.value = 'results'
        configDrawerVisible.value = false
        if (lastNotifiedTerminalJobId !== doneJob.id) {
          lastNotifiedTerminalJobId = doneJob.id
          ElMessage.success(t('imageSpecs.messages.compiled'))
        }
      } finally {
        compileFinalizing = false
      }
    },
    onError: (error) => {
      if (viewMounted && compilationActive.value) {
        ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.errors.compile')))
      }
    },
  },
)

const visibleCompilation = computed(() => {
  const comp = latestSpecCompilation.value
  if (!comp || !['pending', 'running'].includes(comp.status)) return null
  const run = compileJob.state.value
  const totalPages =
    run.totalPages > 0 ? run.totalPages : comp.total_pages || selectedTask.value?.total_pages || 0
  const totalSpecs =
    run.totalSpecs > 0 ? run.totalSpecs : comp.total_specs || totalPages * promptTypeOrder.length
  const completedSpecs = Math.max(comp.completed_specs, run.completedSpecs)
  const parsedCreated = Date.parse(comp.created_at)
  const startedAt = Number.isFinite(parsedCreated) ? parsedCreated : compileClockStartedAt.value
  return {
    projectId: selectedProjectId.value,
    scriptId: comp.script_id,
    compilationId: comp.id,
    phase: 'specs' as const,
    startedAt,
    reportedElapsedSeconds: 0,
    totalPages,
    completedSpecs,
    totalSpecs,
  }
})

const compilationElapsedSeconds = computed(() => {
  const context = visibleCompilation.value
  return context === null
    ? 0
    : Math.max(
        context.reportedElapsedSeconds,
        Math.floor((compileClock.value - context.startedAt) / 1000),
        0,
      )
})
const compilationElapsedTime = computed(
  () =>
    `${Math.floor(compilationElapsedSeconds.value / 60)}:${String(compilationElapsedSeconds.value % 60).padStart(2, '0')}`,
)

const activeCompilePercentage = computed<number | null>(() => {
  const ctx = visibleCompilation.value
  if (!ctx || ctx.totalSpecs <= 0) return null
  return Math.min(100, Math.round((ctx.completedSpecs * 100) / ctx.totalSpecs))
})

const activeCompileBannerStatus = computed<JobStatus>(() => {
  const jobStatus = compileJob.job.value?.status
  if (jobStatus === 'queued' || jobStatus === 'running') return jobStatus
  return latestSpecCompilation.value?.status === 'pending' ? 'queued' : 'running'
})

const activeCompileSummary = computed(() => {
  const ctx = visibleCompilation.value
  if (!ctx) return ''
  const total = ctx.totalSpecs || ctx.totalPages * promptTypeOrder.length
  const progress = t(
    'imageSpecs.runtime.specProgress',
    { completed: ctx.completedSpecs, total },
    total,
  )
  return `${progress} · ${t('imageSpecs.runtime.elapsed', { time: compilationElapsedTime.value })}`
})

const historicalCompileBanner = computed<{
  status: JobStatus
  title: string
  summary?: string
  percentage: number | null
  errorCode: string | null
  errorMessage: string | null
  failedPages: number[]
} | null>(() => {
  if (visibleCompilation.value !== null) return null
  if (compileFailure.value !== null) {
    const failure = compileFailure.value
    const comp = latestSpecCompilation.value
    const totalSpecs = comp?.total_specs ?? 0
    return {
      status: 'failed',
      title:
        failure.completedSpecs > 0
          ? t('imageSpecs.compilationStatus.statuses.failed')
          : t('imageSpecs.errors.compile'),
      summary:
        failure.completedSpecs > 0
          ? t('imageSpecs.messages.compiledWithFailures')
          : undefined,
      percentage:
        totalSpecs > 0 ? Math.min(100, Math.round((failure.completedSpecs * 100) / totalSpecs)) : null,
      errorCode: failure.code,
      errorMessage: compileFailureMessage.value,
      failedPages: failure.failedPages,
    }
  }
  const comp = latestSpecCompilation.value
  if (!comp || (comp.status === 'succeeded' && comp.failed_pages.length === 0)) return null
  const percentage =
    comp.total_specs > 0 ? Math.min(100, Math.round((comp.completed_specs * 100) / comp.total_specs)) : null
  const summary = t('imageSpecs.compilationStatus.summary', {
    pages: t(
      'imageSpecs.compilationStatus.pageProgress',
      { pages: comp.completed_pages, total: comp.total_pages },
      comp.total_pages,
    ),
    specs: t(
      'imageSpecs.compilationStatus.specProgress',
      { specs: comp.completed_specs, total: comp.total_specs },
      comp.total_specs,
    ),
  })
  const effectiveStatus = comp.status === 'suspended' ? 'suspended' : 'failed'
  return {
    status: effectiveStatus,
    title:
      comp.status === 'succeeded'
        ? t('imageSpecs.compilationStatus.statuses.failed')
        : t(`imageSpecs.compilationStatus.statuses.${comp.status}`),
    summary,
    percentage,
    errorCode: comp.error_code ?? null,
    errorMessage: latestCompilationErrorMessage.value || null,
    failedPages: sortedFailedPageNumbers(comp.failed_pages),
  }
})

const shotPresets = computed(() =>
  presets.value.filter((item) => item.kind === 'shot_planner_system_prompt'),
)
const negativePresets = computed(() =>
  presets.value.filter((item) => item.kind === 'negative_prompt'),
)
const presetsReady = computed(
  () =>
    shotPresets.value.some((item) => item.id === shotPresetId.value) &&
    negativePresets.value.some((item) => item.id === negativePresetId.value),
)
const selectedTask = computed(
  () => tasks.value.find((item) => item.id === selectedTaskId.value) ?? null,
)
const canCompile = computed(
  () =>
    selectedTask.value !== null &&
    presetsReady.value &&
    !compiling.value &&
    activeTaskCompilation.value === null,
)
const expectedSpecCount = computed(() => (selectedTask.value?.total_pages ?? 0) * 3)
const canSavePreset = computed(() => {
  if (!presetForm.name.trim()) return false
  if (presetForm.kind === 'shot_planner_system_prompt') return Boolean(presetForm.content.trim())
  return Boolean(presetForm.tag_content.trim() && presetForm.natural_language_content.trim())
})

const specsByPage = computed(() => {
  const result = new Map<number, ImageSpec[]>()
  for (const spec of specs.value) {
    const values = result.get(spec.page_no) ?? []
    values.push(spec)
    result.set(spec.page_no, values)
  }
  return [...result.entries()]
    .sort(([left], [right]) => left - right)
    .map(
      ([pageNo, values]) =>
        [
          pageNo,
          [...values].sort(
            (left, right) =>
              promptTypeOrder.indexOf(left.prompt_type) - promptTypeOrder.indexOf(right.prompt_type),
          ),
        ] as const,
    )
})

// 一页三种格式都有效才计入准备完成，过期结果仍保留供用户查看。
const pageSpecsReady = (values: readonly ImageSpec[]) =>
  promptTypeOrder.every((type) =>
    values.some((spec) => spec.prompt_type === type && spec.spec_stale === false),
  )
const validSpecPageCount = computed(
  () => specsByPage.value.filter(([, values]) => pageSpecsReady(values)).length,
)
const staleSpecPageCount = computed(
  () => specsByPage.value.filter(([, values]) => values.some((spec) => spec.spec_stale)).length,
)
const staleReasonsForPage = (values: readonly ImageSpec[]) => [
  ...new Set(values.flatMap((spec) => spec.stale_reasons ?? [])),
]
const staleReasonText = (reason: string) => {
  const key = `imageSpecs.freshness.reasons.${reason}`
  const translated = t(key)
  return translated === key ? t('imageSpecs.freshness.reasons.inputs_changed') : translated
}

const filteredSpecsByPage = computed(() => {
  const query = specPageSearch.value.trim().toLowerCase()
  if (!query) return specsByPage.value
  return specsByPage.value.filter(([pageNo, values]) =>
    [pageNo, ...values.flatMap((item) => [item.positive_prompt, item.negative_prompt])]
      .filter((value) => value !== null)
      .some((value) => String(value).toLowerCase().includes(query)),
  )
})
const paginatedSpecsByPage = computed(() => {
  const start = (specListPage.value - 1) * specListPageSize.value
  return filteredSpecsByPage.value.slice(start, start + specListPageSize.value)
})

const paginatedPageEntries = computed(() =>
  paginatedSpecsByPage.value.map(([pageNo, pageSpecs]) => {
    const activeSpec = resolvePageSpecForType(pageSpecs, selectedPromptType.value)
    const isStale = pageSpecs.some((spec) => spec.spec_stale)
    const isReady = pageSpecsReady(pageSpecs)
    return {
      pageNo,
      pageSpecs,
      activeSpec,
      isStale,
      isReady,
      staleReasons: isStale ? staleReasonsForPage(pageSpecs) : [],
      referencePlan: activeSpec?.spec?.reference_plan ?? pageSpecs[0]?.spec?.reference_plan,
    }
  }),
)

const taskOptionLabel = (task: ComicScript) =>
  `${task.title || `#${task.id}`} (#${task.id}) · ${t('scripts.config.pagesCount', { count: task.total_pages }, task.total_pages)}`

const scriptsLocation = computed<RouteLocationRaw>(() => ({
  path: '/scripts',
  query: { project_id: selectedProjectId.value?.toString() },
}))

const settingsLlmLocation = computed<RouteLocationRaw>(() =>
  buildSettingsTabLocation('api', route.path, route.fullPath, route.query.return_to),
)

const imageGenerationLocation = computed<RouteLocationRaw>(() => ({
  path: '/image-generation',
  query: {
    project_id: selectedProjectId.value?.toString(),
    script_id: selectedTaskId.value?.toString(),
  },
}))

const canHandoffToGeneration = computed(
  () => selectedTask.value !== null && validSpecPageCount.value > 0 && !targetUnavailable.value,
)

const openConfigDrawer = (section: ImageSpecDrawerSection = 'config') => {
  drawerOpenedAutomatically.value = false
  configDrawerSection.value = section
  configDrawerVisible.value = true
}

const handleConfigDrawerVisibleChange = (visible: boolean) => {
  configDrawerVisible.value = visible
  if (!visible) {
    drawerOpenedAutomatically.value = false
    if (selectedTaskId.value !== null) {
      dismissedAutoDrawerTaskId.value = selectedTaskId.value
    }
    if (activeSpecTab.value === 'presets') {
      activeSpecTab.value = 'results'
    }
  }
}

const imageSpecReadinessItems = computed<LegacyReadinessItem[]>(() => [
  {
    key: 'task',
    label: t('imageSpecs.readiness.task'),
    detail: selectedTask.value
      ? taskOptionLabel(selectedTask.value)
      : t('imageSpecs.readiness.taskMissing'),
    status: selectedTask.value ? 'ready' : 'blocked',
    to: selectedTask.value ? undefined : scriptsLocation.value,
    actionLabel: selectedTask.value ? undefined : t('imageSpecs.readiness.openScripts'),
  },
  {
    key: 'presets',
    label: t('imageSpecs.readiness.presets'),
    detail: t('imageSpecs.readiness.presetCount', {
      shot: shotPresets.value.length,
      negative: negativePresets.value.length,
    }),
    status: presetsReady.value ? 'ready' : 'blocked',
    to: presetsReady.value
      ? undefined
      : { path: '/image-specs', query: { ...route.query, tab: 'presets' } },
    actionLabel: presetsReady.value ? undefined : t('imageSpecs.presets.manage'),
  },
  {
    key: 'scope',
    label: t('imageSpecs.readiness.scope'),
    detail: t('imageSpecs.readiness.scopeDetail', {
      pages: t(
        'imageSpecs.readiness.pageCount',
        { count: selectedTask.value?.total_pages ?? 0 },
        selectedTask.value?.total_pages ?? 0,
      ),
      specs: t(
        'imageSpecs.readiness.specCount',
        { count: expectedSpecCount.value },
        expectedSpecCount.value,
      ),
    }),
    status: selectedTask.value ? 'info' : 'pending',
  },
  {
    key: 'result',
    label: t('imageSpecs.readiness.result'),
    detail: t(
      'imageSpecs.readiness.resultDetail',
      {
        pages: validSpecPageCount.value,
        total: selectedTask.value?.total_pages ?? 0,
      },
      selectedTask.value?.total_pages ?? 0,
    ),
    status:
      selectedTask.value && validSpecPageCount.value === selectedTask.value.total_pages
        ? 'ready'
        : staleSpecPageCount.value > 0
          ? 'blocked'
          : 'pending',
  },
])

const stageStatusItems = computed<StageStatusItem[]>(() => {
  const byKey = new Map(imageSpecReadinessItems.value.map((item) => [item.key, item]))
  return buildImageSpecStageItems({
    hasTask: selectedTask.value !== null,
    taskLabel: t('imageSpecs.readiness.task'),
    taskDetail: byKey.get('task')?.detail ?? t('imageSpecs.readiness.taskMissing'),
    openScriptsLabel: t('imageSpecs.readiness.openScripts'),
    scriptsLocation: scriptsLocation.value,
    llmMissing: llmConfigMissing.value,
    llmLabel: t('imageSpecs.readiness.llm'),
    llmMissingDetail: t('imageSpecs.readiness.llmMissing'),
    openSettingsLabel: t('imageSpecs.readiness.openSettings'),
    settingsLlmLocation: settingsLlmLocation.value,
    presetsReady: presetsReady.value,
    presetsLabel: t('imageSpecs.readiness.presets'),
    presetsDetail: byKey.get('presets')?.detail ?? '',
    managePresetsLabel: t('imageSpecs.presets.manage'),
    onManagePresets: () => openConfigDrawer('presets'),
    totalPages: selectedTask.value?.total_pages ?? 0,
    validSpecPageCount: validSpecPageCount.value,
    staleSpecPageCount: staleSpecPageCount.value,
    staleLabel: t('imageSpecs.readiness.staleItem'),
    staleDetail: t(
      'imageSpecs.freshness.staleSummary',
      { count: staleSpecPageCount.value },
      staleSpecPageCount.value,
    ),
    recompileStaleLabel: t('imageSpecs.actions.recompileStale'),
    canCompile: canCompile.value,
    onRecompileStale: () => {
      void recompileStalePages()
    },
    resultLabel: t('imageSpecs.readiness.result'),
    resultDetail: byKey.get('result')?.detail ?? '',
  })
})

const selectPresetDefaults = () => {
  if (!shotPresets.value.some((item) => item.id === shotPresetId.value)) {
    shotPresetId.value =
      (shotPresets.value.find((item) => item.is_default) ?? shotPresets.value[0])?.id ?? null
  }
  if (!negativePresets.value.some((item) => item.id === negativePresetId.value)) {
    negativePresetId.value =
      (negativePresets.value.find((item) => item.is_default) ?? negativePresets.value[0])?.id ?? null
  }
}

const loadLlmReadiness = async () => {
  try {
    const response = await listLLMConfigs()
    llmConfigMissing.value = !isActiveLlmConfigReady(response)
  } catch {
    // 离线测试或配置接口暂不可用时不阻塞现有流程。
    llmConfigMissing.value = false
  }
}

const loadPresets = async () => {
  presets.value = await listImageSpecPresets()
  selectPresetDefaults()
}

const loadProjectVisualReferences = async (projectId: number, token: number) => {
  try {
    const [assets, characters, scenes, propsList] = await Promise.all([
      listVisualAssets(projectId, { approvalStatus: 'approved' }),
      listProjectCharacters(projectId, { includeArchived: true }),
      listProjectScenes(projectId, { includeArchived: true }),
      listProjectProps(projectId, { includeArchived: true }),
    ])
    if (token !== projectLoadToken || projectId !== selectedProjectId.value) return
    approvedAssets.value = assets
    projectCharacters.value = characters
    projectScenes.value = scenes
    projectProps.value = propsList
  } catch {
    if (token !== projectLoadToken || projectId !== selectedProjectId.value) return
    approvedAssets.value = []
    projectCharacters.value = []
    projectScenes.value = []
    projectProps.value = []
  }
}

const assetOwnerLabel = (asset: VisualAsset): string => {
  if (asset.entity_type === 'character' && asset.character_id !== null) {
    return (
      projectCharacters.value.find((item) => item.id === asset.character_id)?.name ??
      `#${asset.character_id}`
    )
  }
  if (asset.entity_type === 'scene' && asset.scene_id !== null) {
    return (
      projectScenes.value.find((item) => item.id === asset.scene_id)?.name ?? `#${asset.scene_id}`
    )
  }
  if (asset.entity_type === 'prop' && asset.prop_id !== null) {
    return projectProps.value.find((item) => item.id === asset.prop_id)?.name ?? `#${asset.prop_id}`
  }
  return `#${asset.id}`
}

const loadProject = async () => {
  const projectId = selectedProjectId.value
  const token = ++projectLoadToken
  ++taskLoadToken
  tasks.value = []
  specs.value = []
  specCompilations.value = []
  approvedAssets.value = []
  projectCharacters.value = []
  projectScenes.value = []
  projectProps.value = []
  if (projectId === null) {
    selectedTaskId.value = null
    return
  }
  loadingTasks.value = true
  void loadProjectVisualReferences(projectId, token)
  try {
    const taskItems = await listProjectScripts(projectId)
    if (token !== projectLoadToken || projectId !== selectedProjectId.value) return
    tasks.value = taskItems
    const queryProjectId = queryId(route.query.project_id)
    const requestedTaskId =
      queryProjectId === null || queryProjectId === projectId
        ? queryId(route.query.script_id)
        : null
    taskLocationUnavailable.value =
      !legacyActivityLocation.value &&
      requestedTaskId !== null &&
      !tasks.value.some((item) => item.id === requestedTaskId)
    if (taskLocationUnavailable.value) {
      projectContext.clearLastScriptId?.(projectId)
      selectedTaskId.value = null
    } else if (legacyActivityLocation.value) {
      selectedTaskId.value = null
    } else if (requestedTaskId !== null && tasks.value.some((item) => item.id === requestedTaskId)) {
      selectedTaskId.value = requestedTaskId
    } else {
      const cachedTaskId = projectContext.getLastScriptId?.(projectId) ?? null
      if (cachedTaskId !== null && tasks.value.some((item) => item.id === cachedTaskId)) {
        selectedTaskId.value = cachedTaskId
      } else {
        if (cachedTaskId !== null) {
          projectContext.clearLastScriptId?.(projectId)
        }
        if (!tasks.value.some((item) => item.id === selectedTaskId.value)) {
          selectedTaskId.value = tasks.value[0]?.id ?? null
        }
      }
    }
    if (selectedTaskId.value !== null && tasks.value.some((item) => item.id === selectedTaskId.value)) {
      projectContext.setLastScriptId?.(projectId, selectedTaskId.value)
    }
    await loadTask()
  } catch (error) {
    if (token === projectLoadToken) ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.errors.load')))
  } finally {
    if (token === projectLoadToken) loadingTasks.value = false
  }
}

const loadTask = async (options: { preferActive?: boolean } = {}) => {
  const taskId = selectedTaskId.value
  const projectId = selectedProjectId.value
  const token = ++taskLoadToken
  if (taskId === null) {
    compileJob.stop()
    compileRunBaseline = null
    specs.value = []
    specCompilations.value = []
    return
  }
  try {
    const [specItems, compilationItems] = await Promise.all([
      listImageSpecs(taskId),
      listImageSpecCompilations(taskId),
      projectId !== null
        ? jobsStore
            .fetchActiveJobs({ projectId, targetType: 'image_spec_compilation' })
            .catch(() => [])
        : Promise.resolve([]),
    ])
    if (
      token !== taskLoadToken ||
      taskId !== selectedTaskId.value ||
      projectId !== selectedProjectId.value
    ) {
      return
    }
    specs.value = specItems
    specCompilations.value = compilationItems
    const requested = queryId(route.query.compilation_id)
    const activeItem = options.preferActive
      ? compilationItems.find((item) => ['pending', 'running'].includes(item.status)) ?? null
      : null
    compilationLocationUnavailable.value =
      activeItem === null &&
      requested !== null &&
      !compilationItems.some((item) => item.id === requested)
    selectedCompilationId.value = activeItem
      ? activeItem.id
      : compilationLocationUnavailable.value
        ? null
        : compilationItems.some((item) => item.id === requested)
          ? requested
          : compilationItems[0]?.id ?? null
    syncCompileBaseline(compilationItems, selectedCompilationId.value)
    if (compilationLocationUnavailable.value) specs.value = []
    if (
      shouldAutoOpenSpecConfigDrawer({
        specsCount: specs.value.length,
        compilationActive: compilationActive.value,
        submitting: compileSubmitting.value,
        hasValidTask: selectedTask.value !== null,
        targetUnavailable: targetUnavailable.value,
        legacyLocation: legacyActivityLocation.value,
        dismissedForTask: dismissedAutoDrawerTaskId.value === taskId,
        llmConfigMissing: llmConfigMissing.value,
      })
    ) {
      drawerOpenedAutomatically.value = true
      configDrawerSection.value = 'config'
      configDrawerVisible.value = true
    } else if (specs.value.length > 0 && drawerOpenedAutomatically.value) {
      drawerOpenedAutomatically.value = false
      configDrawerVisible.value = false
    }
    syncContextQuery()
    for (const compilation of compilationItems) {
      const activeJob = jobsStore.getActiveJobForTarget('image_spec_compilation', compilation.id)
      syncCompilationActivity(compilation, projectId, activeJob?.id)
    }
  } catch (error) {
    if (token === taskLoadToken) ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.errors.load')))
  }
}

const compile = async () => {
  if (!canCompile.value || selectedTaskId.value === null || selectedProjectId.value === null) return
  const projectId = selectedProjectId.value
  const scriptTaskId = selectedTaskId.value
  const token = taskLoadToken
  compileFailure.value = null
  compileSubmitting.value = true
  try {
    const { job, task: compilation } = await compileImageSpecs(scriptTaskId, {
      shot_planner_preset_id: shotPresetId.value,
      negative_prompt_preset_id: negativePresetId.value,
      ...(promptLanguage.value ? { output_language: promptLanguage.value } : {}),
      concurrency: concurrency.value,
      resume_existing: true,
      overwrite_manual: overwriteManual.value,
    })
    jobsStore.upsertJob(job)
    syncCompilationActivity(compilation, projectId, job.id)
    if (
      !viewMounted ||
      token !== taskLoadToken ||
      projectId !== selectedProjectId.value ||
      scriptTaskId !== selectedTaskId.value
    ) {
      return
    }
    compilationLocationUnavailable.value = false
    selectedCompilationId.value = compilation.id
    replaceCompilation(compilation, { updateBaseline: true })
    drawerOpenedAutomatically.value = false
    configDrawerVisible.value = false
    syncContextQuery()
    compileJob.attach(job)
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
      compileFailure.value = {
        code,
        message: apiErrorMessage(error, t, t('imageSpecs.errors.compile')),
        completedSpecs: 0,
        failedPages: [],
      }
      ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.errors.compile')))
    }
  } finally {
    compileSubmitting.value = false
  }
}

/** 仅重编过期或缺失页：底层固定提交 resume_existing=true，保留所有仍有效的页面规格。 */
const recompileStalePages = async () => {
  await compile()
}

const suspendCompile = async () => {
  const compilation = latestSpecCompilation.value
  if (!compilation || !compilationActive.value || compileSuspending.value) return
  const projectId = selectedProjectId.value
  const token = taskLoadToken
  compileSuspending.value = true
  try {
    if (!compileJob.job.value && projectId !== null) {
      await jobsStore
        .fetchActiveJobs({ projectId, targetType: 'image_spec_compilation' })
        .catch(() => [])
    }
    const updatedJob = await compileJob.suspend()
    if (updatedJob && updatedJob.status === 'suspended') {
      const refreshed = await getImageSpecCompilation(compilation.id)
      syncCompilationActivity(refreshed, projectId, updatedJob.id)
      if (
        viewMounted &&
        token === taskLoadToken &&
        latestSpecCompilation.value?.id === compilation.id
      ) {
        replaceCompilation(refreshed, { updateBaseline: true })
        if (lastNotifiedTerminalJobId !== updatedJob.id) {
          lastNotifiedTerminalJobId = updatedJob.id
          ElMessage.info(t('imageSpecs.messages.suspended'))
        }
      }
      return
    }
    if (viewMounted && token === taskLoadToken) {
      ElMessage.info(t('imageSpecs.messages.suspendRequested'))
    }
  } catch (error) {
    if (viewMounted) {
      ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.errors.suspend')))
    }
  } finally {
    compileSuspending.value = false
  }
}

const openDetail = (spec: ImageSpec) => {
  detailSpec.value = spec
  detailVisible.value = true
}

const replacePageSpecInList = (updated: ImageSpec) => {
  const index = specs.value.findIndex(
    (item) => item.page_id === updated.page_id && item.prompt_type === updated.prompt_type,
  )
  if (index >= 0) {
    const next = [...specs.value]
    next.splice(index, 1, updated)
    specs.value = next
  } else {
    specs.value = [...specs.value, updated]
  }
  if (
    detailSpec.value &&
    detailSpec.value.page_id === updated.page_id &&
    detailSpec.value.prompt_type === updated.prompt_type
  ) {
    detailSpec.value = updated
  }
  if (
    editingSpec.value &&
    editingSpec.value.page_id === updated.page_id &&
    editingSpec.value.prompt_type === updated.prompt_type
  ) {
    editingSpec.value = updated
  }
}

const openSpecEditor = (spec: ImageSpec) => {
  editingSpec.value = spec
  editorVisible.value = true
}

const saveEditedSpec = async (
  specId: number,
  payload: { positive_prompt: string; negative_prompt: string; reference_asset_ids: number[] },
) => {
  specSaving.value = true
  try {
    const updated = await updateImageSpec(specId, payload)
    replacePageSpecInList(updated)
    editorVisible.value = false
    ElMessage.success(t('imageSpecs.editor.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.editor.saveFailed')))
  } finally {
    specSaving.value = false
  }
}

const resetEditedSpec = async (spec: ImageSpec) => {
  try {
    await ElMessageBox.confirm(
      t('imageSpecs.editor.resetConfirm', { page: spec.page_no }),
      t('imageSpecs.editor.resetTitle'),
      { type: 'warning' },
    )
  } catch {
    return
  }
  specResetting.value = true
  try {
    const restored = await resetImageSpec(spec.id)
    replacePageSpecInList(restored)
    editorVisible.value = false
    ElMessage.success(t('imageSpecs.editor.resetDone'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.editor.resetFailed')))
  } finally {
    specResetting.value = false
  }
}

const resetPresetForm = (kind: ImageSpecPresetKind) => {
  editingPresetId.value = null
  presetForm.name = ''
  presetForm.kind = kind
  presetForm.description = ''
  presetForm.content = ''
  presetForm.tag_content = ''
  presetForm.natural_language_content = ''
  presetForm.is_default = false
}

const openCreatePreset = (kind: ImageSpecPresetKind = 'shot_planner_system_prompt') => {
  resetPresetForm(kind)
  presetDialogVisible.value = true
}

const openEditPreset = (preset: ImageSpecPreset) => {
  editingPresetId.value = preset.id
  presetForm.name = preset.name
  presetForm.kind = preset.kind
  presetForm.description = preset.description ?? ''
  presetForm.content = preset.content
  presetForm.tag_content = preset.tag_content
  presetForm.natural_language_content = preset.natural_language_content
  presetForm.is_default = preset.is_default
  presetDialogVisible.value = true
}

const savePreset = async () => {
  if (!canSavePreset.value) return
  presetSaving.value = true
  const payload = {
    name: presetForm.name,
    kind: presetForm.kind,
    description: presetForm.description || null,
    content: presetForm.content,
    tag_content: presetForm.tag_content,
    natural_language_content: presetForm.natural_language_content,
    is_default: presetForm.is_default,
  }
  try {
    if (editingPresetId.value === null) await createImageSpecPreset(payload)
    else await updateImageSpecPreset(editingPresetId.value, payload)
    presetDialogVisible.value = false
    await loadPresets()
    ElMessage.success(t('imageSpecs.presets.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.presets.saveFailed')))
  } finally {
    presetSaving.value = false
  }
}

const removePreset = async (preset: ImageSpecPreset) => {
  try {
    await ElMessageBox.confirm(
      t('imageSpecs.presets.deleteConfirm', { name: preset.name }),
      t('imageSpecs.presets.deleteTitle'),
      { type: 'warning' },
    )
    await deleteImageSpecPreset(preset.id)
    await loadPresets()
    ElMessage.success(t('imageSpecs.presets.deleted'))
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') {
      ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.presets.deleteFailed')))
    }
  }
}

const syncCompilationActivity = (
  compilation: ImageSpecCompilation,
  projectId: number | null,
  jobId?: number,
) => {
  if (projectId === null) return
  const total = Math.max(1, compilation.total_specs)
  activityCenter.upsertActivity({
    id: `image-spec-${compilation.id}`,
    kind: 'imageSpec',
    label: `#${compilation.id} · ${compilation.completed_specs}/${compilation.total_specs}`,
    status:
      compilation.status === 'succeeded' && compilation.failed_pages.length > 0
        ? 'failed'
        : normalizeActivityStatus(compilation.status),
    progress: (compilation.completed_specs / total) * 100,
    route: `/image-specs?project_id=${projectId}&script_id=${compilation.script_id}&compilation_id=${compilation.id}&tab=results`,
    projectId,
    jobId:
      jobId ?? (compileJob.job.value?.target_id === compilation.id ? compileJob.job.value.id : undefined),
    scriptId: compilation.script_id,
    compilationId: compilation.id,
    updatedAt: compilation.updated_at,
  })
}

const syncContextQuery = () => {
  if (route.path !== '/image-specs') return
  const query = {
    ...route.query,
    project_id: selectedProjectId.value?.toString(),
    script_id: taskLocationUnavailable.value
      ? route.query.script_id
      : selectedTaskId.value?.toString(),
    compilation_id:
      targetUnavailable.value && selectedCompilationId.value === null
        ? route.query.compilation_id
        : selectedCompilationId.value?.toString(),
    tab: activeSpecTab.value,
    activity_legacy: selectedTaskId.value === null ? route.query.activity_legacy : undefined,
  }
  if (Object.entries(query).some(([key, value]) => route.query[key] !== value)) {
    void router.replace({ query })
  }
}

const applyRouteContext = async () => {
  if (route.path !== '/image-specs') return
  const projectId = queryId(route.query.project_id)
  if (projectId !== null && projectId !== selectedProjectId.value) {
    selectedProjectId.value = projectId
    return
  }
  const taskId = queryId(route.query.script_id)
  if (legacyActivityLocation.value) {
    taskLocationUnavailable.value = false
    compilationLocationUnavailable.value = false
    selectedTaskId.value = null
    selectedCompilationId.value = null
    specs.value = []
    specCompilations.value = []
    if (['compile', 'presets', 'results'].includes(String(route.query.tab))) {
      activeSpecTab.value = String(route.query.tab) as typeof activeSpecTab.value
    }
    return
  }
  if (taskId !== null && !loadingTasks.value && !tasks.value.some((item) => item.id === taskId)) {
    taskLocationUnavailable.value = true
    if (selectedProjectId.value !== null) {
      projectContext.clearLastScriptId?.(selectedProjectId.value)
    }
    selectedTaskId.value = null
    specs.value = []
    return
  }
  if (
    taskId !== null &&
    tasks.value.some((item) => item.id === taskId) &&
    taskId !== selectedTaskId.value
  ) {
    taskLocationUnavailable.value = false
    selectedTaskId.value = taskId
  }
  const compilationId = queryId(route.query.compilation_id)
  if (
    compilationId !== null &&
    selectedTaskId.value !== null &&
    !specCompilations.value.some((item) => item.id === compilationId)
  ) {
    compilationLocationUnavailable.value = true
    selectedCompilationId.value = null
    specs.value = []
    return
  }
  if (compilationId !== null) {
    const previouslyUnavailable = compilationLocationUnavailable.value
    compilationLocationUnavailable.value = false
    selectedCompilationId.value = compilationId
    syncCompileBaseline(specCompilations.value, compilationId)
    if (previouslyUnavailable) void loadTask()
  }
  if (['compile', 'presets', 'results'].includes(String(route.query.tab))) {
    activeSpecTab.value = String(route.query.tab) as typeof activeSpecTab.value
    if (route.query.tab === 'presets') {
      openConfigDrawer('presets')
    }
  }
}

watch(selectedProjectId, () => {
  compileFailure.value = null
  compileRunBaseline = null
  taskLocationUnavailable.value = false
  compilationLocationUnavailable.value = false
  selectedCompilationId.value = null
  dismissedAutoDrawerTaskId.value = null
  if (queryId(route.query.project_id) !== selectedProjectId.value) {
    void router.replace({
      query: {
        ...route.query,
        project_id: selectedProjectId.value?.toString(),
        script_id: undefined,
        compilation_id: undefined,
      },
    })
  }
  void loadProject()
})

watch(selectedTaskId, () => {
  compileFailure.value = null
  compileRunBaseline = null
  dismissedAutoDrawerTaskId.value = null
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
  compilationLocationUnavailable.value = false
  selectedCompilationId.value =
    queryId(route.query.script_id) === selectedTaskId.value
      ? queryId(route.query.compilation_id)
      : null
  specs.value = []
  specCompilations.value = []
  syncContextQuery()
  void loadTask()
})

watch(presets, selectPresetDefaults)
watch(activeSpecTab, () => {
  syncContextQuery()
})
watch(selectedPromptType, (value) => {
  try {
    localStorage.setItem('comaic-image-spec-prompt-type', value)
  } catch {
    // 忽略禁用本地存储时的写入失败。
  }
})
watch(specPageSearch, () => {
  specListPage.value = 1
})
watch([() => filteredSpecsByPage.value.length, specListPageSize], () => {
  specListPage.value = Math.min(
    specListPage.value,
    Math.max(1, Math.ceil(filteredSpecsByPage.value.length / specListPageSize.value)),
  )
})
watch(() => route.query, applyRouteContext, { deep: true })

const refreshOnFocus = () => {
  if (
    !viewMounted ||
    selectedProjectId.value === null ||
    selectedTaskId.value === null ||
    compileSubmitting.value ||
    compileFinalizing
  ) {
    return
  }
  if (compilationActive.value) {
    if (compileJob.connectionState.value === 'idle') {
      void compileJob.discover(false)
    }
    return
  }
  void loadTask({ preferActive: true })
}

onMounted(async () => {
  try {
    const previousProjectId = selectedProjectId.value
    await Promise.all([projectContext.refreshProjects(), loadPresets(), loadLlmReadiness()])
    const requestedProject = queryId(route.query.project_id)
    if (projects.value.some((item) => item.id === requestedProject)) {
      selectedProjectId.value = requestedProject
    }
    if (selectedProjectId.value !== null && selectedProjectId.value === previousProjectId) {
      await loadProject()
    }
    await applyRouteContext()
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.errors.load')))
  }
  if (typeof window !== 'undefined') window.addEventListener('focus', refreshOnFocus)
})

watch(
  compilationActive,
  (active) => {
    if (active) {
      const created = Date.parse(latestSpecCompilation.value?.created_at ?? '')
      startCompileClock(Number.isFinite(created) ? created : Date.now())
    } else {
      stopCompileClock()
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  viewMounted = false
  if (typeof window !== 'undefined') window.removeEventListener('focus', refreshOnFocus)
  stopCompileClock()
  compileJob.stop()
  ++projectLoadToken
  ++taskLoadToken
})
</script>

<template>
  <div class="image-spec-page">
    <el-alert
      v-if="legacyActivityLocation"
      type="info"
      :closable="false"
      :title="t('activityCenter.legacyLocation')"
    />
    <el-alert
      v-if="targetUnavailable"
      type="warning"
      :closable="false"
      :title="t('activityCenter.targetUnavailable')"
    />

    <WorkspaceContextBar
      :aria-label="t('imageSpecs.title')"
      :next-label="t('imageSpecs.actions.goToGeneration')"
      :next-to="imageGenerationLocation"
      :next-disabled="!canHandoffToGeneration"
    >
      <el-select
        v-model="selectedTaskId"
        class="context-task-select"
        :loading="loadingTasks"
        :placeholder="t('imageSpecs.task')"
        :aria-label="t('imageSpecs.task')"
        filterable
      >
        <el-option
          v-for="item in tasks"
          :key="item.id"
          :label="taskOptionLabel(item)"
          :value="item.id"
        />
      </el-select>

      <span v-if="selectedTask" class="count-pill tabular">
        {{
          t(
            'imageSpecs.readiness.resultDetail',
            { pages: validSpecPageCount, total: selectedTask.total_pages },
            selectedTask.total_pages,
          )
        }}
      </span>

      <template #actions>
        <el-button
          :icon="Refresh"
          :aria-label="t('imageSpecs.refresh')"
          @click="() => loadTask({ preferActive: true })"
        >
          {{ t('imageSpecs.refresh') }}
        </el-button>
        <el-button :icon="Setting" @click="openConfigDrawer('config')">
          {{ t('imageSpecs.openConfig') }}
        </el-button>
        <el-button @click="openConfigDrawer('presets')">
          <span>{{ t('imageSpecs.drawerTabs.presets') }}</span>
          <span v-if="presets.length > 0" class="count-pill tabular context-btn-count">
            {{ presets.length }}
          </span>
        </el-button>
        <el-button
          :class="{ 'ai-gradient-button': canCompile && !configDrawerVisible }"
          type="primary"
          :icon="MagicStick"
          :loading="compiling"
          :disabled="!canCompile"
          @click="compile"
        >
          {{ t('imageSpecs.compileAllTypes') }}
        </el-button>
      </template>
    </WorkspaceContextBar>

    <EmptyGuidance
      v-if="projects.length === 0 || selectedProjectId === null"
      kind="missing-project"
      @action="projectManagerVisible = true"
    />

    <template v-else>
      <StageStatusStrip :items="stageStatusItems" />

      <EmptyGuidance v-if="llmConfigMissing" kind="missing-llm" compact />

      <EmptyGuidance
        v-else-if="
          !loadingTasks && tasks.length === 0 && !legacyActivityLocation && !taskLocationUnavailable
        "
        kind="missing-script"
      />

      <JobInlineBanner
        v-if="visibleCompilation"
        :status="activeCompileBannerStatus"
        lane="llm"
        :title="t('imageSpecs.runtime.specs')"
        :summary="activeCompileSummary"
        :percentage="activeCompilePercentage"
        :can-pause="true"
        :pausing="compileSuspending"
        :cancel-requested="Boolean(compileJob.job.value?.cancel_requested)"
        :pause-label="t('imageSpecs.actions.suspend')"
        @pause="suspendCompile"
      />

      <JobInlineBanner
        v-else-if="historicalCompileBanner"
        :status="historicalCompileBanner.status"
        lane="llm"
        :title="historicalCompileBanner.title"
        :summary="historicalCompileBanner.summary"
        :percentage="historicalCompileBanner.percentage"
        :error-code="historicalCompileBanner.errorCode"
        :error-message="historicalCompileBanner.errorMessage"
        :can-pause="false"
      >
        <template #actions>
          <el-button
            size="small"
            plain
            type="primary"
            :disabled="!canCompile"
            @click="compile"
          >
            {{ t('imageSpecs.actions.retryCompile') }}
          </el-button>
        </template>
        <p v-if="historicalCompileBanner.failedPages.length > 0" class="compile-banner-failed-pages tabular">
          {{
            t('imageSpecs.compilationStatus.failedPages', {
              pages: historicalCompileBanner.failedPages.join(', '),
            })
          }}
        </p>
      </JobInlineBanner>

      <section v-if="selectedTask !== null && !targetUnavailable" class="spec-results-section">
        <div class="spec-result-toolbar sheet workspace-toolbar">
          <el-segmented
            v-model="selectedPromptType"
            :options="promptTypeSegmentOptions"
            :aria-label="t('imageSpecs.promptTypeSwitchLabel')"
          />
          <el-input
            v-model="specPageSearch"
            clearable
            :prefix-icon="Search"
            :placeholder="t('imageSpecs.search')"
            :aria-label="t('imageSpecs.search')"
          />
          <span class="workspace-toolbar__spacer" />
          <el-button
            v-if="staleSpecPageCount > 0"
            size="small"
            plain
            type="warning"
            :disabled="!canCompile"
            @click="recompileStalePages"
          >
            {{ t('imageSpecs.actions.recompileStale') }}
          </el-button>
          <span class="spec-result-toolbar__count tabular">
            {{
              t('imageSpecs.resultCount', { count: filteredSpecsByPage.length }, filteredSpecsByPage.length)
            }}
          </span>
        </div>

        <section v-if="paginatedPageEntries.length > 0" class="spec-list">
          <article
            v-for="entry in paginatedPageEntries"
            :key="entry.pageNo"
            class="sheet spec-card"
          >
            <header class="spec-card__header">
              <div class="spec-card__title-group">
                <PageFolioBadge
                  :page-no="entry.pageNo"
                  :tone="entry.isStale ? 'warning' : entry.isReady ? 'success' : 'default'"
                />
                <h2>{{ t('imageSpecs.page', { page: entry.pageNo }) }}</h2>
                <el-tag
                  size="small"
                  :type="entry.isStale ? 'warning' : entry.isReady ? 'success' : 'info'"
                >
                  {{
                    t(
                      entry.isStale
                        ? 'imageSpecs.freshness.stale'
                        : entry.isReady
                          ? 'imageSpecs.freshness.ready'
                          : 'imageSpecs.freshness.incomplete',
                    )
                  }}
                </el-tag>
                <el-tag v-if="entry.activeSpec" size="small" effect="plain">
                  {{
                    t(
                      `ux.promptLanguages.${entry.activeSpec.spec?.prompt_language || 'original'}`,
                    )
                  }}
                </el-tag>
                <el-tag
                  v-if="entry.activeSpec?.source === 'manual'"
                  size="small"
                  type="primary"
                  effect="plain"
                >
                  {{ t('imageSpecs.source.manual') }}
                </el-tag>
                <el-tag
                  v-if="entry.activeSpec?.warnings.length"
                  size="small"
                  type="warning"
                  class="tabular"
                >
                  {{
                    t(
                      'imageSpecs.warningCount',
                      { count: entry.activeSpec.warnings.length },
                      entry.activeSpec.warnings.length,
                    )
                  }}
                </el-tag>
              </div>

              <div v-if="entry.activeSpec" class="spec-card__actions">
                <el-button
                  link
                  type="primary"
                  :icon="EditPen"
                  @click="openSpecEditor(entry.activeSpec)"
                >
                  {{ t('imageSpecs.actions.editSpec') }}
                </el-button>
                <el-button
                  v-if="entry.activeSpec.source === 'manual'"
                  link
                  type="warning"
                  :icon="RefreshLeft"
                  @click="resetEditedSpec(entry.activeSpec)"
                >
                  {{ t('imageSpecs.actions.resetSpec') }}
                </el-button>
                <el-button
                  link
                  type="primary"
                  :icon="View"
                  @click="openDetail(entry.activeSpec)"
                >
                  {{ t('imageSpecs.detail') }}
                </el-button>
              </div>
            </header>

            <el-alert
              v-if="entry.isStale"
              class="spec-card__stale-alert"
              type="warning"
              :closable="false"
              :title="t('imageSpecs.freshness.staleHelp')"
            >
              <p
                v-for="reason in entry.staleReasons"
                :key="reason"
                class="spec-card__stale-reason"
              >
                {{ staleReasonText(reason) }}
              </p>
            </el-alert>

            <div class="spec-card__body">
              <div v-if="entry.activeSpec" class="spec-card__prompt-block">
                <p class="spec-card__prompt-text">
                  {{ entry.activeSpec.positive_prompt }}
                </p>
              </div>
              <p v-else class="spec-card__missing-format">
                {{ t('imageSpecs.missingFormat') }}
              </p>
            </div>

            <div class="spec-card__references">
              <ReferenceImagePlan :plan="entry.referencePlan" />
            </div>
          </article>
        </section>

        <section v-else-if="specsByPage.length > 0" class="sheet spec-list__empty">
          <el-empty :description="t('imageSpecs.emptyFiltered')">
            <el-button plain type="primary" @click="specPageSearch = ''">
              {{ t('imageSpecs.actions.clearSearch') }}
            </el-button>
          </el-empty>
        </section>

        <section v-else class="sheet spec-list__empty">
          <el-empty :description="t('imageSpecs.empty')">
            <p class="spec-list__empty-hint">{{ t('imageSpecs.emptyHint') }}</p>
            <el-button plain type="primary" :icon="Setting" @click="openConfigDrawer('config')">
              {{ t('imageSpecs.openConfig') }}
            </el-button>
          </el-empty>
        </section>

        <div v-if="filteredSpecsByPage.length > specListPageSize" class="spec-pagination sheet">
          <el-pagination
            v-model:current-page="specListPage"
            v-model:page-size="specListPageSize"
            :total="filteredSpecsByPage.length"
            :page-sizes="[5, 10, 20]"
            layout="total, sizes, prev, pager, next, jumper"
            background
          />
        </div>
      </section>
    </template>

    <ImageSpecConfigDrawer
      :visible="configDrawerVisible"
      :section="configDrawerSection"
      :prompt-language="promptLanguage"
      :shot-preset-id="shotPresetId"
      :negative-preset-id="negativePresetId"
      :concurrency="concurrency"
      :overwrite-manual="overwriteManual"
      :shot-presets="shotPresets"
      :negative-presets="negativePresets"
      :presets="presets"
      :total-pages="selectedTask?.total_pages ?? 0"
      :expected-spec-count="expectedSpecCount"
      :compiling="compiling"
      :can-compile="canCompile"
      @update:visible="handleConfigDrawerVisibleChange"
      @update:section="configDrawerSection = $event"
      @update:prompt-language="promptLanguage = $event"
      @update:shot-preset-id="shotPresetId = $event"
      @update:negative-preset-id="negativePresetId = $event"
      @update:concurrency="concurrency = $event"
      @update:overwrite-manual="overwriteManual = $event"
      @compile="compile"
      @create-preset="openCreatePreset"
      @edit-preset="openEditPreset"
      @remove-preset="removePreset"
    />

    <el-drawer
      v-model="detailVisible"
      size="min(860px, 94vw)"
      :title="t('imageSpecs.detail')"
      append-to-body
    >
      <template v-if="detailSpec">
        <div class="spec-detail">
          <div class="spec-detail__meta">
            <PageFolioBadge :page-no="detailSpec.page_no" />
            <el-tag size="small">{{ t(`imageSpecs.promptTypes.${detailSpec.prompt_type}`) }}</el-tag>
            <el-tag size="small" effect="plain">
              {{ t(`ux.promptLanguages.${detailSpec.spec?.prompt_language || 'original'}`) }}
            </el-tag>
            <el-tag v-if="detailSpec.source === 'manual'" size="small" type="primary" effect="plain">
              {{ t('imageSpecs.source.manual') }}
            </el-tag>
            <el-button
              size="small"
              plain
              type="primary"
              :icon="EditPen"
              @click="openSpecEditor(detailSpec)"
            >
              {{ t('imageSpecs.actions.editSpec') }}
            </el-button>
          </div>
          <el-alert
            v-if="detailSpec.spec_stale"
            type="warning"
            :closable="false"
            :title="t('imageSpecs.freshness.staleHelp')"
          >
            <p v-for="reason in detailSpec.stale_reasons" :key="reason">
              {{ staleReasonText(reason) }}
            </p>
          </el-alert>
          <ReferenceImagePlan :plan="detailSpec.spec?.reference_plan" />
          <el-alert
            v-for="warning in detailSpec.warnings"
            :key="warning.code"
            type="warning"
            :closable="false"
            :title="warning.message"
          />
          <h3>{{ t('imageSpecs.positivePrompt') }}</h3>
          <pre class="spec-detail__code">{{ detailSpec.positive_prompt }}</pre>
          <h3>{{ t('imageSpecs.negativePromptTitle') }}</h3>
          <pre class="spec-detail__code">{{ detailSpec.negative_prompt }}</pre>
          <el-collapse>
            <el-collapse-item :title="`${t('ux.advancedSettings')} · ${t('imageSpecs.specJson')}`" name="json">
              <pre class="spec-detail__code">{{ JSON.stringify(detailSpec.spec, null, 2) }}</pre>
            </el-collapse-item>
          </el-collapse>
        </div>
      </template>
    </el-drawer>

    <el-dialog
      v-model="presetDialogVisible"
      destroy-on-close
      :title="t('imageSpecs.presets.editorTitle')"
      width="min(760px, 94vw)"
    >
      <el-form label-position="top">
        <div class="dialog-grid">
          <el-form-item :label="t('imageSpecs.presets.name')" required>
            <el-input v-model="presetForm.name" />
          </el-form-item>
          <el-form-item :label="t('imageSpecs.presets.kind')" required>
            <el-select v-model="presetForm.kind">
              <el-option
                :label="t('imageSpecs.presets.kinds.shot_planner_system_prompt')"
                value="shot_planner_system_prompt"
              />
              <el-option
                :label="t('imageSpecs.presets.kinds.negative_prompt')"
                value="negative_prompt"
              />
            </el-select>
          </el-form-item>
        </div>
        <el-form-item :label="t('imageSpecs.presets.description')">
          <el-input v-model="presetForm.description" />
        </el-form-item>
        <el-form-item
          v-if="presetForm.kind === 'shot_planner_system_prompt'"
          :label="t('imageSpecs.presets.shotContent')"
          required
        >
          <el-input v-model="presetForm.content" type="textarea" :rows="14" />
        </el-form-item>
        <template v-else>
          <el-form-item :label="t('imageSpecs.presets.tagNegative')" required>
            <el-input v-model="presetForm.tag_content" type="textarea" :rows="6" />
          </el-form-item>
          <el-form-item :label="t('imageSpecs.presets.naturalNegative')" required>
            <el-input v-model="presetForm.natural_language_content" type="textarea" :rows="6" />
          </el-form-item>
        </template>
        <el-checkbox v-model="presetForm.is_default">
          {{ t('imageSpecs.presets.setDefault') }}
        </el-checkbox>
      </el-form>
      <template #footer>
        <el-button @click="presetDialogVisible = false">{{ t('projects.cancel') }}</el-button>
        <el-button
          type="primary"
          :loading="presetSaving"
          :disabled="!canSavePreset"
          @click="savePreset"
        >
          {{ t('projects.save') }}
        </el-button>
      </template>
    </el-dialog>

    <ImageSpecEditorDrawer
      :visible="editorVisible"
      :spec="editingSpec"
      :approved-assets="approvedAssets"
      :asset-owner-label="assetOwnerLabel"
      :saving="specSaving"
      :resetting="specResetting"
      @update:visible="editorVisible = $event"
      @save="saveEditedSpec"
      @reset="editingSpec && resetEditedSpec(editingSpec)"
    />

    <ProjectManagerDialog v-model="projectManagerVisible" />
  </div>
</template>

<style scoped>
.image-spec-page {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  min-width: 0;
  gap: 14px;
}

.context-task-select {
  width: 260px;
  max-width: 100%;
}

.context-btn-count {
  margin-left: 6px;
}

.compile-banner-failed-pages {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.5;
}

.spec-results-section {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 14px;
  min-width: 0;
}

.spec-result-toolbar {
  padding: 10px 14px;
}

.spec-result-toolbar :deep(.el-input) {
  width: 280px;
  max-width: 100%;
}

.spec-result-toolbar__count {
  color: var(--c-ink-muted);
  font-size: 13px;
}

.spec-list {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 14px;
  min-width: 0;
}

.spec-card {
  display: flex;
  flex-direction: column;
  min-width: 0;
  overflow: hidden;
}

.spec-card__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 14px;
  padding: 12px 18px;
  border-bottom: 1px solid var(--c-border);
  background: var(--c-surface-subtle);
}

.spec-card__title-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.spec-card__title-group h2 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.spec-card__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.spec-card__stale-alert {
  border-radius: 0;
  border-left: 0;
  border-right: 0;
}

.spec-card__stale-reason {
  margin: 2px 0 0;
  font-size: 12px;
  line-height: 1.5;
}

.spec-card__body {
  padding: 16px 18px 8px;
  min-width: 0;
}

.spec-card__prompt-block {
  min-width: 0;
}

.spec-card__prompt-text {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 14px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.spec-card__missing-format {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 13px;
  line-height: 1.5;
}

.spec-card__references {
  min-width: 0;
  padding-bottom: 4px;
}

.spec-list__empty {
  padding: 28px 20px;
  text-align: center;
}

.spec-list__empty-hint {
  margin: 0 0 12px;
  color: var(--c-ink-secondary);
  font-size: 13px;
}

.spec-pagination {
  display: flex;
  justify-content: flex-end;
  padding: 12px 16px;
}

.spec-detail {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.spec-detail__meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.spec-detail h3 {
  margin: 4px 0 0;
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
}

.spec-detail__code {
  margin: 0;
  overflow: auto;
  padding: 14px;
  border: 1px solid var(--c-lightbox-border);
  border-radius: var(--radius-md);
  background: var(--c-lightbox-surface);
  color: var(--c-ink-inverse);
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.dialog-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}

@media (max-width: 1439.98px) {
  .spec-card__header {
    padding: 12px 16px;
  }

  .spec-card__body {
    padding: 14px 16px 8px;
  }
}

@media (max-width: 1023.98px) {
  .spec-result-toolbar :deep(.el-input) {
    width: 240px;
    max-width: 100%;
  }
}

@media (max-width: 767.98px) {
  .context-task-select {
    width: 100%;
  }

  .spec-result-toolbar {
    align-items: stretch;
    flex-direction: column;
  }

  .spec-result-toolbar :deep(.el-input) {
    width: 100%;
  }

  .spec-result-toolbar .workspace-toolbar__spacer {
    display: none;
  }

  .spec-pagination {
    justify-content: flex-start;
    overflow-x: auto;
  }

  .dialog-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
