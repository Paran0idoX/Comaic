<script setup lang="ts">
import type { ReferencePlanData } from '@/components/workspace/referencePlan'
import {
  ArrowDown,
  EditPen,
  MagicStick,
  MoreFilled,
  Refresh,
  RefreshLeft,
  Search,
  Setting,
  View,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter, type RouteLocationRaw } from 'vue-router'

import { apiErrorMessage, extractActiveJobConflict } from '@/api/errors'
import { isAbortError, isOutsideDrawingScope } from '@/api/http'
import { listImageGenerationTools } from '@/api/imageGeneration'
import {
  compileImageSpecs,
  createImageSpecPreset,
  createManualImageSpec,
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
  type PreparationResult,
  type ImageSpecPreset,
  type ImageSpecPresetKind,
} from '@/api/imageSpecs'
import { isTerminalJobStatus, type JobStatus } from '@/api/jobs'
import { listProjectCharacters, type ProjectCharacter } from '@/api/outline'
import {
  listProjectScripts,
  listScriptPages,
  type ComicScript,
  type ScriptPage,
} from '@/api/scripts'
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
import ImageSpecEditorDrawer, {
  type ManualSpecCreateTarget,
} from '@/components/imageSpecs/ImageSpecEditorDrawer.vue'
import {
  buildImageSpecStageItems,
  IMAGE_SPEC_PROMPT_TYPE_ORDER,
  parsePromptType,
  resolvePageSpecForType,
  type ImageSpecDrawerSection,
} from '@/components/imageSpecs/imageSpecUi'
import JobInlineBanner from '@/components/jobs/JobInlineBanner.vue'
import ProjectManagerDialog from '@/components/layout/ProjectManagerDialog.vue'
import { buildSettingsTabLocation } from '@/components/layout/shellNavigation'
import { isActiveLlmConfigReady } from '@/components/outline/outlineUi'
import DrawingVersionSelector from '@/components/workspace/DrawingVersionSelector.vue'
import EmptyGuidance from '@/components/workspace/EmptyGuidance.vue'
import InfoTip from '@/components/workspace/InfoTip.vue'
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
import { thumbnailUrl } from '@/utils/imageUrl'
import { normalizeActivityStatus } from '@/utils/workspaceActivity'

type ReadinessItem = {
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
const scriptPages = ref<ScriptPage[]>([])
const presets = ref<ImageSpecPreset[]>([])
const specs = ref<ImageSpec[]>([])
const specCompilations = ref<ImageSpecCompilation[]>([])
const approvedAssets = ref<VisualAsset[]>([])
const projectCharacters = ref<ProjectCharacter[]>([])
const projectScenes = ref<ProjectScene[]>([])
const projectProps = ref<ProjectProp[]>([])
const selectedTaskId = ref<number | null>(null)
const shotPresetId = ref<number | null>(null)
const promptLanguage = usePromptLanguage(selectedTaskId)
const concurrency = ref(8)
const proposeManual = ref(false)
const compileSubmitting = ref(false)
const compileSuspending = ref(false)
const selectedCompilationId = ref<number | null>(null)
const loadingTasks = ref(false)
const llmConfigMissing = ref(false)
const projectManagerVisible = ref(false)
const configDrawerVisible = ref(false)
const configDrawerSection = ref<ImageSpecDrawerSection>('config')
const parseOptionalPromptType = (value: unknown): ImagePromptType | null => {
  const candidate = Array.isArray(value) ? value[0] : value
  if (candidate === 'tag' || candidate === 'natural_language' || candidate === 'hybrid') {
    return candidate
  }
  return null
}
const initialQueryPromptType = parseOptionalPromptType(route.query.prompt_type)
const storedPromptType =
  typeof localStorage !== 'undefined' ? localStorage.getItem('comaic-image-spec-prompt-type') : null
const selectedPromptType = ref<ImagePromptType>(
  initialQueryPromptType ?? parsePromptType(storedPromptType),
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

const specPageSearch = ref('')
const specListPage = ref(1)
const specListPageSize = ref(10)

const detailSpec = ref<ImageSpec | null>(null)
const detailVisible = ref(false)
const editingSpec = ref<ImageSpec | null>(null)
const creatingSpecTarget = ref<ManualSpecCreateTarget | null>(null)
const editingPageContext = ref<Partial<ManualSpecCreateTarget> | null>(null)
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
  is_default: false,
})
const presetBaseline = reactive({
  name: '',
  description: '',
  content: '',
  is_default: false,
})
const presetTouched = reactive({
  name: false,
  content: false,
})

const promptTypeOrder: ImagePromptType[] = [...IMAGE_SPEC_PROMPT_TYPE_ORDER]
const promptTypeSegmentOptions = computed(() =>
  promptTypeOrder.map((type) => ({
    label: t(`imageSpecs.promptTypes.${type}`),
    value: type,
  })),
)
const primaryCompileLabel = computed(() =>
  t('imageSpecs.compileForType', {
    type: t(`imageSpecs.promptTypes.${selectedPromptType.value}`),
  }),
)

const latestSpecCompilation = computed(() =>
  compilationLocationUnavailable.value
    ? null
    : (specCompilations.value.find((item) => item.id === selectedCompilationId.value) ??
      specCompilations.value[0] ??
      null),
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
          failed_pages:
            runState.failedPages.length > 0 ? runState.failedPages : current.failed_pages,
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
          syncCompilationActivity(
            refreshed,
            doneJob.project_id ?? selectedProjectId.value,
            doneJob.id,
          )
        } catch (error) {
          if (
            viewMounted &&
            token === taskLoadToken &&
            latestSpecCompilation.value?.id === targetId
          ) {
            ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.errors.load')))
          }
        }
        if (!viewMounted || token !== taskLoadToken) return
        const finalComp =
          refreshed ?? specCompilations.value.find((item) => item.id === targetId) ?? null
        if (finalComp === null || finalComp.script_id !== selectedTaskId.value) return
        replaceCompilation(finalComp, { updateBaseline: true })
        try {
          const [specItems, compilationItems] = await Promise.all([
            listImageSpecs(finalComp.script_id),
            listImageSpecCompilations(finalComp.script_id),
          ])
          if (
            viewMounted &&
            token === taskLoadToken &&
            selectedTaskId.value === finalComp.script_id
          ) {
            specs.value = specItems
            specCompilations.value = compilationItems
            syncCompileBaseline(compilationItems, selectedCompilationId.value)
          }
        } catch (error) {
          if (viewMounted && token === taskLoadToken) {
            ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.errors.load')))
          }
        }
        if (!viewMounted || token !== taskLoadToken || selectedTaskId.value !== finalComp.script_id)
          return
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
  const totalSpecs = run.totalSpecs > 0 ? run.totalSpecs : comp.total_specs || totalPages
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
  const total = ctx.totalSpecs || ctx.totalPages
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
        failure.completedSpecs > 0 ? t('imageSpecs.messages.compiledWithFailures') : undefined,
      percentage:
        totalSpecs > 0
          ? Math.min(100, Math.round((failure.completedSpecs * 100) / totalSpecs))
          : null,
      errorCode: failure.code,
      errorMessage: compileFailureMessage.value,
      failedPages: failure.failedPages,
    }
  }
  const comp = latestSpecCompilation.value
  if (!comp || (comp.status === 'succeeded' && comp.failed_pages.length === 0)) return null
  const percentage =
    comp.total_specs > 0
      ? Math.min(100, Math.round((comp.completed_specs * 100) / comp.total_specs))
      : null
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
const presetsReady = computed(() =>
  shotPresets.value.some((item) => item.id === shotPresetId.value),
)
const selectedTask = computed(
  () => tasks.value.find((item) => item.id === selectedTaskId.value) ?? null,
)
const canCompile = computed(
  () =>
    selectedTask.value !== null &&
    !llmConfigMissing.value &&
    presetsReady.value &&
    !compiling.value &&
    activeTaskCompilation.value === null,
)
const expectedSpecCount = computed(() => selectedTask.value?.total_pages ?? 0)
const canSavePreset = computed(() => Boolean(presetForm.name.trim() && presetForm.content.trim()))
const presetNameError = computed(() =>
  presetTouched.name && !presetForm.name.trim() ? t('imageSpecs.presets.nameRequired') : '',
)
const presetContentError = computed(() =>
  presetTouched.content && !presetForm.content.trim()
    ? t('imageSpecs.presets.contentRequired')
    : '',
)
const presetFormDirty = computed(
  () =>
    presetDialogVisible.value &&
    (presetForm.name !== presetBaseline.name ||
      presetForm.description !== presetBaseline.description ||
      presetForm.content !== presetBaseline.content ||
      presetForm.is_default !== presetBaseline.is_default),
)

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
              promptTypeOrder.indexOf(left.prompt_type) -
              promptTypeOrder.indexOf(right.prompt_type),
          ),
        ] as const,
    )
})

const scriptPageByNoMap = computed(() => {
  const map = new Map<number, ScriptPage>()
  for (const page of scriptPages.value) {
    map.set(page.page_no, page)
  }
  return map
})

const scriptPageByIdMap = computed(() => {
  const map = new Map<number, ScriptPage>()
  for (const page of scriptPages.value) {
    map.set(page.id, page)
  }
  return map
})

// 当前所选格式有效即计入准备完成，过期结果仍保留供用户查看。
const pageSpecsReady = (values: readonly ImageSpec[]) =>
  values.some((spec) => spec.prompt_type === selectedPromptType.value && spec.spec_stale === false)
const validSpecPageCount = computed(
  () => specsByPage.value.filter(([, values]) => pageSpecsReady(values)).length,
)
const staleSpecPageCount = computed(
  () =>
    specsByPage.value.filter(([, values]) => {
      const activeSpec = resolvePageSpecForType(values, selectedPromptType.value)
      return Boolean(activeSpec?.spec_stale)
    }).length,
)
const staleReasonsForPage = (values: readonly ImageSpec[]) => {
  const activeSpec = resolvePageSpecForType(values, selectedPromptType.value)
  return activeSpec?.spec_stale ? [...new Set(activeSpec.stale_reasons ?? [])] : []
}
const staleReasonText = (reason: string) => {
  const key = `imageSpecs.freshness.reasons.${reason}`
  const translated = t(key)
  return translated === key ? t('imageSpecs.freshness.reasons.inputs_changed') : translated
}

// 合并脚本页面与已编译规格：无 LLM 或尚未编译时仍展示每页卡片，支持直接手动编写提示词或按页单独重编。
const allPageEntries = computed(() => {
  const specsMap = new Map<number, readonly ImageSpec[]>(specsByPage.value)
  const pageNumbers = new Set<number>()
  for (const page of scriptPages.value) pageNumbers.add(page.page_no)
  for (const [pageNo] of specsByPage.value) pageNumbers.add(pageNo)
  return [...pageNumbers]
    .sort((left, right) => left - right)
    .map((pageNo) => {
      const scriptPage = scriptPageByNoMap.value.get(pageNo) ?? null
      const pageSpecs = specsMap.get(pageNo) ?? []
      const activeSpec = resolvePageSpecForType(pageSpecs, selectedPromptType.value)
      const isStale = Boolean(activeSpec?.spec_stale)
      const isReady = pageSpecsReady(pageSpecs)
      const pageId = scriptPage?.id ?? activeSpec?.page_id ?? pageSpecs[0]?.page_id ?? null
      return {
        pageNo,
        pageId,
        scriptPage,
        pageSpecs,
        activeSpec,
        isStale,
        isReady,
        staleReasons: isStale ? staleReasonsForPage(pageSpecs) : [],
        thumbs:
          (
            (activeSpec?.spec?.reference_plan ?? pageSpecs[0]?.spec?.reference_plan) as
              | ReferencePlanData
              | undefined
          )?.items ?? [],
        referencePlan: activeSpec?.spec?.reference_plan ?? pageSpecs[0]?.spec?.reference_plan,
      }
    })
})

const quickSpec = ref('all')
const expandedRefPageNo = ref<number | null>(null)

const toggleRefExpand = (pageNo: number) => {
  expandedRefPageNo.value = expandedRefPageNo.value === pageNo ? null : pageNo
}

const handleSpecEscape = (event: KeyboardEvent) => {
  if (event.key === 'Escape') {
    expandedRefPageNo.value = null
  }
}
const specCondition = (entry: (typeof allPageEntries.value)[number], k: string) =>
  k === 'all' ||
  (k === 'manual'
    ? entry.activeSpec?.source === 'manual'
    : k === 'stale'
      ? entry.isStale
      : !entry.activeSpec)
const specModes = computed(
  () =>
    [
      ['all', t('workbench.all')],
      ['stale', t('workbench.stale')],
      ['manual', t('workbench.edited')],
      ['none', t('workbench.noSpec')],
    ] as const,
)
const visibleSpecs = computed(() =>
  allPageEntries.value.filter((e) => specCondition(e, quickSpec.value)),
)
function filterSpecs(k: string) {
  quickSpec.value = k
  specListPage.value = 1
  specPageSearch.value = ''
}

const filteredPageEntries = computed(() => {
  const query = specPageSearch.value.trim().toLowerCase()
  if (!query) return visibleSpecs.value
  if (/^\d+$/.test(query))
    return visibleSpecs.value.filter((entry) => entry.pageNo === Number(query))
  return visibleSpecs.value.filter((entry) =>
    [
      entry.pageNo,
      entry.scriptPage?.plan_beat ?? null,
      entry.scriptPage?.visual_description ?? null,
      ...entry.pageSpecs.map((item) => item.positive_prompt),
    ]
      .filter((value) => value !== null)
      .some((value) => String(value).toLowerCase().includes(query)),
  )
})
const paginatedPageEntries = computed(() => {
  const start = (specListPage.value - 1) * specListPageSize.value
  return filteredPageEntries.value.slice(start, start + specListPageSize.value)
})

type CompileScopeMode = 'pending' | 'filtered' | 'range' | 'sections' | 'all'
const compileScopeDialogVisible = ref(false)
const compileScopeMode = ref<CompileScopeMode>('pending')
const compileScopeStartPage = ref<number | null>(1)
const compileScopeEndPage = ref<number | null>(1)
const compileScopeSectionIds = ref<number[]>([])
const compileScopeSkipReady = ref(true)

const sortedScriptPages = computed(() =>
  [...scriptPages.value].sort((left, right) => left.page_no - right.page_no),
)
const maxScriptPageNo = computed(() =>
  sortedScriptPages.value.length > 0
    ? sortedScriptPages.value[sortedScriptPages.value.length - 1]!.page_no
    : 0,
)
const readyPageIdSet = computed(() => {
  const readyIds = new Set<number>()
  for (const entry of allPageEntries.value) {
    if (entry.isReady && entry.pageId !== null) readyIds.add(entry.pageId)
  }
  return readyIds
})
const pendingScopePageIds = computed(() =>
  allPageEntries.value
    .filter((entry) => !entry.isReady && entry.pageId !== null)
    .map((entry) => entry.pageId as number),
)
const hasActiveSpecFilter = computed(
  () => quickSpec.value !== 'all' || Boolean(specPageSearch.value.trim()),
)
const filteredScopePageIds = computed(() =>
  filteredPageEntries.value
    .map((entry) => entry.pageId)
    .filter((id): id is number => id !== null),
)
const showFilteredScopeOption = computed(
  () =>
    hasActiveSpecFilter.value &&
    filteredScopePageIds.value.length > 0 &&
    filteredScopePageIds.value.length < scriptPages.value.length,
)
const compileScopeSections = computed(() => {
  const grouped = new Map<
    number,
    { sectionId: number; sectionNo: number; pageNos: number[]; pageIds: number[] }
  >()
  for (const page of sortedScriptPages.value) {
    if (page.section_no === null || page.section_no === undefined) continue
    let bucket = grouped.get(page.section_id)
    if (!bucket) {
      bucket = {
        sectionId: page.section_id,
        sectionNo: page.section_no,
        pageNos: [],
        pageIds: [],
      }
      grouped.set(page.section_id, bucket)
    }
    bucket.pageNos.push(page.page_no)
    bucket.pageIds.push(page.id)
  }
  return [...grouped.values()]
    .sort((left, right) => left.sectionNo - right.sectionNo || left.sectionId - right.sectionId)
    .map((item) => ({
      sectionId: item.sectionId,
      sectionNo: item.sectionNo,
      pageStart: item.pageNos[0]!,
      pageEnd: item.pageNos[item.pageNos.length - 1]!,
      pageIds: item.pageIds,
    }))
})
const compileRangeValid = computed(() => {
  const start = compileScopeStartPage.value
  const end = compileScopeEndPage.value
  const max = maxScriptPageNo.value
  return (
    max > 0 &&
    start !== null &&
    end !== null &&
    Number.isInteger(start) &&
    Number.isInteger(end) &&
    start >= 1 &&
    end >= start &&
    end <= max
  )
})
const rangeScopePageIds = computed(() => {
  if (!compileRangeValid.value) return []
  const start = compileScopeStartPage.value!
  const end = compileScopeEndPage.value!
  return sortedScriptPages.value
    .filter((page) => page.page_no >= start && page.page_no <= end)
    .map((page) => page.id)
})
const sectionScopePageIds = computed(() => {
  if (!compileScopeSectionIds.value.length) return []
  const selected = new Set(compileScopeSectionIds.value)
  return sortedScriptPages.value
    .filter((page) => selected.has(page.section_id))
    .map((page) => page.id)
})
const compileScopeSelectedPageIds = computed(() => {
  if (compileScopeMode.value === 'pending') return pendingScopePageIds.value
  if (compileScopeMode.value === 'filtered') return filteredScopePageIds.value
  if (compileScopeMode.value === 'range') return rangeScopePageIds.value
  if (compileScopeMode.value === 'sections') return sectionScopePageIds.value
  return sortedScriptPages.value.map((page) => page.id)
})
const compileScopeReadyCountInSelection = computed(
  () =>
    compileScopeSelectedPageIds.value.filter((pageId) => readyPageIdSet.value.has(pageId)).length,
)
const compileScopeEffectiveResumeExisting = computed(() =>
  compileScopeMode.value === 'pending' ? true : compileScopeSkipReady.value,
)
const canConfirmCompileScope = computed(
  () => canCompile.value && compileScopeSelectedPageIds.value.length > 0,
)

const openCompileScopeDialog = () => {
  if (!canCompile.value) return
  if (!sortedScriptPages.value.length) {
    void compile()
    return
  }
  compileScopeStartPage.value = sortedScriptPages.value[0]?.page_no ?? 1
  compileScopeEndPage.value = maxScriptPageNo.value || 1
  compileScopeSectionIds.value = []
  compileScopeSkipReady.value = true
  if (showFilteredScopeOption.value) {
    compileScopeMode.value = 'filtered'
  } else if (pendingScopePageIds.value.length > 0) {
    compileScopeMode.value = 'pending'
  } else {
    compileScopeMode.value = 'range'
  }
  compileScopeDialogVisible.value = true
}

const submitCompileScope = async () => {
  if (!canConfirmCompileScope.value) return
  const pageIds = [...compileScopeSelectedPageIds.value]
  const resumeExisting = compileScopeEffectiveResumeExisting.value
  compileScopeDialogVisible.value = false
  await compile({ pageIds, resumeExisting })
}

const taskOptionLabel = (task: ComicScript) =>
  `${task.title || `#${task.id}`} · ${t('scripts.config.pagesCount', { count: task.total_pages }, task.total_pages)}`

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
  configDrawerSection.value = section
  configDrawerVisible.value = true
}

const handleConfigDrawerVisibleChange = (visible: boolean) => {
  configDrawerVisible.value = visible
}

const imageSpecReadinessItems = computed<ReadinessItem[]>(() => [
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
    detail: t('imageSpecs.readiness.shotPresetCount', {
      shot: shotPresets.value.length,
    }),
    status: presetsReady.value ? 'ready' : 'blocked',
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
}

const defaultToolLabelFormat = ref<'image_N' | 'picture_N' | 'bracket_N'>('image_N')

const alignDefaultToolPromptType = async () => {
  try {
    const tools = await listImageGenerationTools()
    const defaultTool = tools.find((tool) => tool.is_default) ?? tools[0]
    if (defaultTool) {
      defaultToolLabelFormat.value =
        defaultTool.capabilities?.reference_images?.label_format ?? 'image_N'
      if (parseOptionalPromptType(route.query.prompt_type) === null && storedPromptType === null) {
        selectedPromptType.value = parsePromptType(defaultTool.prompt_type)
      }
    }
  } catch {
    // 工具列表不可用时保持默认 natural_language。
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
  presets.value = await listImageSpecPresets('shot_planner_system_prompt')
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

const characterNameById = computed(() => {
  const map = new Map<number, string>()
  for (const item of projectCharacters.value) map.set(item.id, item.name)
  return map
})
const sceneNameById = computed(() => {
  const map = new Map<number, string>()
  for (const item of projectScenes.value) map.set(item.id, item.name)
  return map
})
const propNameById = computed(() => {
  const map = new Map<number, string>()
  for (const item of projectProps.value) map.set(item.id, item.name)
  return map
})

const assetOwnerLabel = (asset: VisualAsset): string => {
  if (asset.entity_type === 'character' && asset.character_id !== null) {
    return characterNameById.value.get(asset.character_id) ?? `#${asset.character_id}`
  }
  if (asset.entity_type === 'scene' && asset.scene_id !== null) {
    return sceneNameById.value.get(asset.scene_id) ?? `#${asset.scene_id}`
  }
  if (asset.entity_type === 'prop' && asset.prop_id !== null) {
    return propNameById.value.get(asset.prop_id) ?? `#${asset.prop_id}`
  }
  return `#${asset.id}`
}

const loadProject = async () => {
  const projectId = selectedProjectId.value
  const token = ++projectLoadToken
  ++taskLoadToken
  tasks.value = []
  scriptPages.value = []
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
  if (isOutsideDrawingScope(projectId)) {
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
      requestedTaskId !== null && !tasks.value.some((item) => item.id === requestedTaskId)
    if (taskLocationUnavailable.value) {
      projectContext.clearLastScriptId?.(projectId)
      selectedTaskId.value = null
    } else if (
      requestedTaskId !== null &&
      tasks.value.some((item) => item.id === requestedTaskId)
    ) {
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
    if (
      selectedTaskId.value !== null &&
      tasks.value.some((item) => item.id === selectedTaskId.value)
    ) {
      projectContext.setLastScriptId?.(projectId, selectedTaskId.value)
    }
    await loadTask()
  } catch (error) {
    if (token === projectLoadToken && !isAbortError(error))
      ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.errors.load')))
  } finally {
    if (token === projectLoadToken) loadingTasks.value = false
  }
}

const loadScriptPagesSafe = async (scriptId: number): Promise<ScriptPage[]> => {
  try {
    return await listScriptPages(scriptId)
  } catch {
    return []
  }
}

const loadTask = async (options: { preferActive?: boolean } = {}) => {
  const taskId = selectedTaskId.value
  const projectId = selectedProjectId.value
  const token = ++taskLoadToken
  if (taskId === null) {
    compileJob.stop()
    compileRunBaseline = null
    scriptPages.value = []
    specs.value = []
    specCompilations.value = []
    return
  }
  if (isOutsideDrawingScope(projectId, taskId)) {
    return
  }
  try {
    const [specItems, compilationItems, pageItems] = await Promise.all([
      listImageSpecs(taskId),
      listImageSpecCompilations(taskId),
      loadScriptPagesSafe(taskId),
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
    scriptPages.value = pageItems
    const requested = queryId(route.query.compilation_id)
    const activeItem = options.preferActive
      ? (compilationItems.find((item) => ['pending', 'running'].includes(item.status)) ?? null)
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
          : (compilationItems[0]?.id ?? null)
    syncCompileBaseline(compilationItems, selectedCompilationId.value)
    if (compilationLocationUnavailable.value) {
      specs.value = []
      scriptPages.value = []
    }
    syncContextQuery()
    for (const compilation of compilationItems) {
      const activeJob = jobsStore.getActiveJobForTarget('image_spec_compilation', compilation.id)
      syncCompilationActivity(compilation, projectId, activeJob?.id)
    }
  } catch (error) {
    if (token === taskLoadToken && !isAbortError(error))
      ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.errors.load')))
  }
}

const compile = async (
  options: {
    pageIds?: number[]
    resumeExisting?: boolean
    forceProposeManual?: boolean
  } = {},
) => {
  if (!canCompile.value || selectedTaskId.value === null || selectedProjectId.value === null) return
  // 明确传入空集合表示没有合格页，不得省略 page_ids 后提交整本。
  const targetPageIds = [...new Set(options.pageIds ?? scriptPages.value.map((p) => p.id))]
  if (!targetPageIds.length) return
  const resumeExisting = options.resumeExisting ?? true
  const shouldProposeManual = options.forceProposeManual ?? proposeManual.value
  if (shouldProposeManual) {
    const targetIdSet = new Set(targetPageIds)
    const manualPageNos = [
      ...new Set(
        specs.value
          .filter(
            (spec) =>
              spec.prompt_type === selectedPromptType.value &&
              spec.source === 'manual' &&
              targetIdSet.has(spec.page_id),
          )
          .map((spec) => spec.page_no),
      ),
    ].sort((left, right) => left - right)
    if (manualPageNos.length > 0) {
      try {
        await ElMessageBox.confirm(
          t('imageSpecs.proposalConfirm.message', {
            pages: manualPageNos.map((no) => `P${String(no).padStart(2, '0')}`).join(', '),
          }),
          t('imageSpecs.proposalConfirm.title'),
          {
            type: 'warning',
            confirmButtonText: t('imageSpecs.proposalConfirm.confirm'),
            cancelButtonText: t('projects.cancel'),
          },
        )
      } catch {
        return
      }
    }
  }
  const projectId = selectedProjectId.value
  const scriptTaskId = selectedTaskId.value
  const token = taskLoadToken
  compileFailure.value = null
  compileSubmitting.value = true
  try {
    const { job, task: compilation } = await compileImageSpecs(scriptTaskId, {
      prompt_type: selectedPromptType.value,
      shot_planner_preset_id: shotPresetId.value,
      ...(promptLanguage.value ? { output_language: promptLanguage.value } : {}),
      concurrency: concurrency.value,
      resume_existing: resumeExisting,
      propose_manual: shouldProposeManual,
      page_ids: targetPageIds,
    })
    // 建议仅针对本次清单，避免后续重复处理作者手稿。
    proposeManual.value = false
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
      const conflict = extractActiveJobConflict(error)
      const message = conflict
        ? t('imageSpecs.activeJobConflict', { id: conflict.jobId })
        : apiErrorMessage(error, t, t('imageSpecs.errors.compile'))
      compileFailure.value = {
        code,
        message,
        completedSpecs: 0,
        failedPages: [],
      }
      ElMessage.error(message)
      if (code === 'job.already_active') {
        void loadTask({ preferActive: true })
      }
    }
  } finally {
    compileSubmitting.value = false
  }
}

/** 仅重编过期或缺失页：底层固定提交 resume_existing=true，保留所有仍有效的页面规格。 */
const recompileStalePages = async () => {
  await compile()
}

/** 按页触发单页重编：显式关闭 resume_existing 以避免复用当前页旧规格；若本页为人工版本则只生成独立建议。 */
const compileSinglePage = async (pageId: number | null) => {
  if (pageId === null) return
  const hasManualSpec = specs.value.some(
    (spec) =>
      spec.page_id === pageId &&
      spec.prompt_type === selectedPromptType.value &&
      spec.source === 'manual',
  )
  await compile({
    pageIds: [pageId],
    resumeExisting: false,
    forceProposeManual: hasManualSpec || proposeManual.value,
  })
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

const buildPageContext = (scriptPage: ScriptPage | null): Partial<ManualSpecCreateTarget> | null =>
  scriptPage
    ? {
        plan_beat: scriptPage.plan_beat || null,
        script_scene_name: scriptPage.scene_name ?? scriptPage.planned_scene_name ?? null,
        script_visual_description: scriptPage.visual_description ?? null,
        script_composition: scriptPage.composition ?? null,
        script_dialogue: scriptPage.dialogue ?? null,
      }
    : null

const openSpecEditor = (spec: ImageSpec, scriptPage?: ScriptPage | null) => {
  // 从详情抽屉进入编辑时先关闭详情抽屉，防止双抽屉叠加。
  detailVisible.value = false
  creatingSpecTarget.value = null
  editingSpec.value = spec
  editingPageContext.value = buildPageContext(
    scriptPage ?? scriptPageByIdMap.value.get(spec.page_id) ?? null,
  )
  editorVisible.value = true
}

const openManualSpecCreator = (entry: {
  pageId: number | null
  pageNo: number
  scriptPage: ScriptPage | null
}) => {
  if (entry.pageId === null) return
  detailVisible.value = false
  editingSpec.value = null
  editingPageContext.value = null
  creatingSpecTarget.value = {
    page_id: entry.pageId,
    page_no: entry.pageNo,
    prompt_type: selectedPromptType.value,
    ...buildPageContext(entry.scriptPage),
  }
  editorVisible.value = true
}

const suggested = (manual: ImageSpec) =>
  specCompilations.value.find(
    (task) => task.page_results?.[manual.page_id]?.manual_id === manual.id,
  )
const comparison = ref<{
  manual: ImageSpec
  proposal: PreparationResult
  compilation: number
} | null>(null)
const mergedPrompt = ref('')
const referenceChoice = ref<'manual' | 'proposal' | null>(null)
const showComparison = (manual: ImageSpec) => {
  const task = suggested(manual)
  const proposal = task?.page_results[manual.page_id]
  if (!task || !proposal) return
  comparison.value = { manual, proposal, compilation: task.id }
  mergedPrompt.value = manual.positive_prompt
  referenceChoice.value = null
}
const alternatives = computed(() => {
  const row = comparison.value
  if (!row) return []
  const plan = row.manual.spec.reference_plan as { items?: { asset_id: number }[] } | undefined
  return (['manual', 'proposal'] as const).map((key) => {
    const refs = key === 'manual' ? plan?.items : row.proposal.references
    return {
      key,
      text: key === 'manual' ? row.manual.positive_prompt : row.proposal.positive_prompt,
      ids: (refs ?? []).map((x) => x.asset_id),
      assets: (refs ?? []).map((x) => approvedAssets.value.find((a) => a.id === x.asset_id)),
    }
  })
})
async function saveComparison() {
  const row = comparison.value
  const selected = alternatives.value.find((x) => x.key === referenceChoice.value)
  if (!row || !selected || specSaving.value || !mergedPrompt.value.trim()) return
  specSaving.value = true
  try {
    const next = await updateImageSpec(row.manual.id, {
      positive_prompt: mergedPrompt.value,
      reference_asset_ids: selected.ids,
      proposal_id: row.compilation,
    })
    replacePageSpecInList(next)
    comparison.value = null
    ElMessage.success(t('imageSpecs.editor.saved'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.editor.saveFailed')))
  } finally {
    specSaving.value = false
  }
}
const saveEditedSpec = async (
  specId: number,
  payload: { positive_prompt: string; reference_asset_ids: number[] },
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

const createManualSpec = async (
  pageId: number,
  payload: {
    prompt_type: ImagePromptType
    positive_prompt: string
    reference_asset_ids: number[]
  },
) => {
  specSaving.value = true
  try {
    const created = await createManualImageSpec(pageId, payload)
    replacePageSpecInList(created)
    editorVisible.value = false
    creatingSpecTarget.value = null
    ElMessage.success(t('imageSpecs.editor.created'))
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

const syncPresetBaseline = () => {
  presetBaseline.name = presetForm.name
  presetBaseline.description = presetForm.description
  presetBaseline.content = presetForm.content
  presetBaseline.is_default = presetForm.is_default
}

const resetPresetForm = (kind: ImageSpecPresetKind = 'shot_planner_system_prompt') => {
  editingPresetId.value = null
  presetForm.name = ''
  presetForm.kind = kind
  presetForm.description = ''
  presetForm.content = ''
  presetForm.is_default = false
  presetTouched.name = false
  presetTouched.content = false
  syncPresetBaseline()
}

const openCreatePreset = (kind: ImageSpecPresetKind = 'shot_planner_system_prompt') => {
  resetPresetForm(kind)
  presetDialogVisible.value = true
}

const openEditPreset = (preset: ImageSpecPreset) => {
  editingPresetId.value = preset.id
  presetForm.name = preset.name
  presetForm.kind = 'shot_planner_system_prompt'
  presetForm.description = preset.description ?? ''
  presetForm.content = preset.content
  presetForm.is_default = preset.is_default
  presetTouched.name = false
  presetTouched.content = false
  syncPresetBaseline()
  presetDialogVisible.value = true
}

const requestClosePresetDialog = async (): Promise<boolean> => {
  if (presetSaving.value) return false
  if (presetFormDirty.value) {
    try {
      await ElMessageBox.confirm(
        t('imageSpecs.presets.discardMessage'),
        t('imageSpecs.presets.discardTitle'),
        {
          type: 'warning',
          confirmButtonText: t('imageSpecs.presets.discardConfirm'),
          cancelButtonText: t('imageSpecs.presets.discardCancel'),
        },
      )
    } catch {
      return false
    }
  }
  syncPresetBaseline()
  presetDialogVisible.value = false
  return true
}

const handlePresetDialogBeforeClose = (done: () => void) => {
  void requestClosePresetDialog().then((ok) => {
    if (ok) done()
  })
}

const savePreset = async () => {
  presetTouched.name = true
  presetTouched.content = true
  if (!canSavePreset.value) return
  presetSaving.value = true
  const payload = {
    name: presetForm.name,
    kind: 'shot_planner_system_prompt' as const,
    description: presetForm.description || null,
    content: presetForm.content,
    tag_content: '',
    natural_language_content: '',
    is_default: presetForm.is_default,
  }
  try {
    if (editingPresetId.value === null) await createImageSpecPreset(payload)
    else await updateImageSpecPreset(editingPresetId.value, payload)
    syncPresetBaseline()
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
  const scriptTitle =
    tasks.value.find((item) => item.id === compilation.script_id)?.title ||
    selectedTask.value?.title
  activityCenter.upsertActivity({
    id: `image-spec-${compilation.id}`,
    kind: 'imageSpec',
    label: scriptTitle
      ? `${scriptTitle} · ${compilation.completed_specs}/${compilation.total_specs}`
      : `${compilation.completed_specs}/${compilation.total_specs}`,
    status:
      compilation.status === 'succeeded' && compilation.failed_pages.length > 0
        ? 'failed'
        : normalizeActivityStatus(compilation.status),
    progress: (compilation.completed_specs / total) * 100,
    route: `/image-specs?project_id=${projectId}&script_id=${compilation.script_id}&compilation_id=${compilation.id}`,
    projectId,
    jobId:
      jobId ??
      (compileJob.job.value?.target_id === compilation.id ? compileJob.job.value.id : undefined),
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
    ...(route.query.prompt_type !== undefined ? { prompt_type: selectedPromptType.value } : {}),
    tab: undefined,
  }
  if (Object.entries(query).some(([key, value]) => route.query[key] !== value)) {
    void router.replace({ query })
  }
}

const applyRouteContext = async () => {
  if (route.path !== '/image-specs') return
  const queryPromptType = parseOptionalPromptType(route.query.prompt_type)
  if (queryPromptType !== null && queryPromptType !== selectedPromptType.value) {
    selectedPromptType.value = queryPromptType
  }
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
    scriptPages.value = []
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
    scriptPages.value = []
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
}

watch(selectedProjectId, () => {
  compileFailure.value = null
  compileRunBaseline = null
  taskLocationUnavailable.value = false
  compilationLocationUnavailable.value = false
  selectedCompilationId.value = null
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
  compileScopeDialogVisible.value = false
  compileFailure.value = null
  compileRunBaseline = null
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
  scriptPages.value = []
  specs.value = []
  specCompilations.value = []
  syncContextQuery()
  void loadTask()
})

watch(presets, selectPresetDefaults)
watch(selectedPromptType, (value) => {
  try {
    localStorage.setItem('comaic-image-spec-prompt-type', value)
  } catch {
    // 忽略禁用本地存储时的写入失败。
  }
  if (route.query.prompt_type !== undefined && route.query.prompt_type !== value) {
    syncContextQuery()
  }
})
watch(specPageSearch, () => {
  specListPage.value = 1
})
watch([() => filteredPageEntries.value.length, specListPageSize], () => {
  specListPage.value = Math.min(
    specListPage.value,
    Math.max(1, Math.ceil(filteredPageEntries.value.length / specListPageSize.value)),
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
    await Promise.all([
      projectContext.refreshProjects(),
      loadPresets(),
      loadLlmReadiness(),
      alignDefaultToolPromptType(),
    ])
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
  if (typeof window !== 'undefined') {
    window.addEventListener('focus', refreshOnFocus)
    window.addEventListener('keydown', handleSpecEscape)
  }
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
  if (typeof window !== 'undefined') {
    window.removeEventListener('focus', refreshOnFocus)
    window.removeEventListener('keydown', handleSpecEscape)
  }
  stopCompileClock()
  compileJob.stop()
  ++projectLoadToken
  ++taskLoadToken
})
</script>

<template>
  <div class="image-spec-page">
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

      <DrawingVersionSelector />

      <span v-if="selectedTask" class="count-pill tabular context-page-count">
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
        <el-button
          :class="{ 'ai-gradient-button': canCompile && !configDrawerVisible }"
          type="primary"
          :icon="MagicStick"
          :loading="compiling"
          :disabled="!canCompile"
          @click="openCompileScopeDialog"
        >
          {{ primaryCompileLabel }}
        </el-button>
      </template>
      <StageStatusStrip v-if="selectedProjectId" :items="stageStatusItems"
    /></WorkspaceContextBar>

    <EmptyGuidance
      v-if="projects.length === 0 || selectedProjectId === null"
      kind="missing-project"
      @action="projectManagerVisible = true"
    />

    <template v-else>
      <EmptyGuidance v-if="llmConfigMissing" kind="missing-llm" compact />

      <EmptyGuidance
        v-else-if="!loadingTasks && tasks.length === 0 && !taskLocationUnavailable"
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
            @click="() => compile()"
          >
            {{ t('imageSpecs.actions.retryCompile') }}
          </el-button>
        </template>
        <p
          v-if="historicalCompileBanner.failedPages.length > 0"
          class="compile-banner-failed-pages tabular"
        >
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
            size="small"
            :options="promptTypeSegmentOptions"
            :aria-label="t('imageSpecs.promptTypeSwitchLabel')"
          />
          <el-select
            :model-value="quickSpec"
            size="small"
            class="spec-result-toolbar__filter"
            :aria-label="t('workbench.specFilter')"
            @change="(val: string) => filterSpecs(val)"
          >
            <el-option
              v-for="[k, label] in specModes"
              :key="k"
              :value="k"
              :label="`${label} (${allPageEntries.filter((e) => specCondition(e, k)).length})`"
            />
          </el-select>
          <el-input
            v-model="specPageSearch"
            size="small"
            clearable
            :prefix-icon="Search"
            :placeholder="t('imageSpecs.search')"
            :aria-label="t('imageSpecs.search')"
          />
          <span class="workspace-toolbar__spacer" />
          <span class="spec-result-toolbar__count tabular">
            {{
              t(
                'imageSpecs.resultCount',
                { count: filteredPageEntries.length },
                filteredPageEntries.length,
              )
            }}
          </span>
        </div>

        <section v-if="paginatedPageEntries.length > 0" class="spec-list sheet">
          <article
            v-for="entry in paginatedPageEntries"
            :key="entry.pageNo"
            class="spec-card"
            :class="{ 'spec-card--stale': entry.isStale }"
          >
            <div class="spec-card__row">
              <header class="spec-card__header">
                <div class="spec-card__title-group">
                  <h2>
                    <PageFolioBadge
                      :page-no="entry.pageNo"
                      :tone="entry.isStale ? 'warning' : entry.isReady ? 'success' : 'default'"
                    />
                  </h2>
                  <el-tag
                    size="small"
                    :type="entry.isStale ? 'warning' : entry.isReady ? 'success' : 'info'"
                    effect="light"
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
                </div>
                <div
                  v-if="entry.activeSpec?.source === 'manual' || entry.activeSpec?.warnings.length"
                  class="spec-card__submeta"
                >
                  <span v-if="entry.activeSpec?.source === 'manual'" class="spec-card__manual-note">
                    {{ t('imageSpecs.source.manual') }}
                  </span>
                  <el-tag
                    v-if="entry.activeSpec?.warnings.length"
                    size="small"
                    type="warning"
                    effect="plain"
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
              </header>

              <div class="spec-card__body">
                <div v-if="entry.isStale" class="spec-card__stale-line">
                  <span class="spec-card__stale-summary">
                    {{
                      entry.staleReasons.length > 0
                        ? staleReasonText(entry.staleReasons[0]!)
                        : t('imageSpecs.freshness.staleHelp')
                    }}
                  </span>
                  <InfoTip
                    v-if="entry.staleReasons.length > 1"
                    :content="entry.staleReasons.map((r) => staleReasonText(r)).join(' / ')"
                    :label="t('imageSpecs.freshness.stale')"
                  />
                </div>
                <button
                  v-if="entry.activeSpec"
                  type="button"
                  class="spec-card__prompt-btn"
                  @click="openSpecEditor(entry.activeSpec, entry.scriptPage)"
                >
                  <span class="spec-card__prompt-text">
                    {{ entry.activeSpec.positive_prompt }}
                  </span>
                </button>
                <div v-else class="spec-card__missing-block">
                  <p
                    v-if="entry.scriptPage?.visual_description || entry.scriptPage?.plan_beat"
                    class="spec-card__script-preview"
                  >
                    {{ entry.scriptPage.visual_description || entry.scriptPage.plan_beat }}
                  </p>
                  <p class="spec-card__missing-format">
                    {{
                      entry.pageId !== null
                        ? t('imageSpecs.missingPageHint', {
                            type: t(`imageSpecs.promptTypes.${selectedPromptType}`),
                          })
                        : t('imageSpecs.missingFormat')
                    }}
                  </p>
                </div>
              </div>

              <div class="spec-card__refs-cell">
                <button
                  v-if="entry.referencePlan"
                  type="button"
                  class="spec-card__refs-toggle"
                  :class="{ 'is-open': expandedRefPageNo === entry.pageNo }"
                  :aria-expanded="expandedRefPageNo === entry.pageNo"
                  @click="toggleRefExpand(entry.pageNo)"
                >
                  <span class="tabular">{{ t('workbench.references') }} {{ entry.thumbs.length }}</span>
                  <span v-if="entry.thumbs.length > 0" class="workspace-thumbs">
                    <img
                      v-for="(it, index) in entry.thumbs
                        .filter((x) => x.object_url || x.object_id)
                        .slice(0, 4)"
                      :key="index"
                      :alt="it.label"
                      :src="thumbnailUrl(it.object_url || `/api/objects/${it.object_id}/content`, 160)"
                      loading="lazy"
                      decoding="async"
                      :title="it.label"
                    />
                  </span>
                  <el-icon class="spec-card__refs-chevron" aria-hidden="true"><ArrowDown /></el-icon>
                </button>
              </div>

              <div class="spec-card__actions">
                <el-button
                  v-if="entry.activeSpec && suggested(entry.activeSpec)"
                  size="small"
                  type="primary"
                  plain
                  @click="showComparison(entry.activeSpec)"
                >
                  {{ t('workbench.reviewProposal') }}
                </el-button>
                <el-button
                  v-if="entry.activeSpec"
                  size="small"
                  link
                  type="primary"
                  :icon="EditPen"
                  @click="openSpecEditor(entry.activeSpec, entry.scriptPage)"
                >
                  {{ t('workbench.edit') }}
                </el-button>
                <el-button
                  v-else-if="entry.pageId !== null"
                  size="small"
                  link
                  type="primary"
                  :icon="EditPen"
                  @click="openManualSpecCreator(entry)"
                >
                  {{ t('imageSpecs.actions.manualWrite') }}
                </el-button>
                <el-button
                  v-if="entry.pageId !== null"
                  size="small"
                  link
                  type="primary"
                  :icon="MagicStick"
                  :disabled="!canCompile"
                  @click="void compileSinglePage(entry.pageId!)"
                >
                  {{ t('imageSpecs.actions.recompilePage') }}
                </el-button>
                <el-dropdown v-if="entry.activeSpec" trigger="click" placement="bottom-end">
                  <el-button
                    size="small"
                    link
                    :icon="MoreFilled"
                    :aria-label="t('workbench.more')"
                  />
                  <template #dropdown>
                    <el-dropdown-menu>
                      <el-dropdown-item :icon="View" @click="openDetail(entry.activeSpec!)">
                        {{ t('imageSpecs.detail') }}
                      </el-dropdown-item>
                      <el-dropdown-item
                        v-if="entry.activeSpec?.source === 'manual'"
                        :icon="RefreshLeft"
                        @click="void resetEditedSpec(entry.activeSpec!)"
                      >
                        {{ t('imageSpecs.actions.resetSpec') }}
                      </el-dropdown-item>
                    </el-dropdown-menu>
                  </template>
                </el-dropdown>
              </div>
            </div>

            <div
              v-if="entry.referencePlan && expandedRefPageNo === entry.pageNo"
              class="spec-card__references"
            >
              <ReferenceImagePlan :plan="entry.referencePlan" />
            </div>
          </article>
        </section>

        <section v-else-if="allPageEntries.length > 0" class="sheet spec-list__empty">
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

        <div v-if="filteredPageEntries.length > specListPageSize" class="spec-pagination sheet">
          <el-pagination
            v-model:current-page="specListPage"
            v-model:page-size="specListPageSize"
            :total="filteredPageEntries.length"
            :page-sizes="[5, 10, 20]"
            layout="total, sizes, prev, pager, next, jumper"
            background
          />
        </div>
      </section>
    </template>

    <el-dialog
      v-model="compileScopeDialogVisible"
      :title="t('imageSpecs.scopeDialog.title')"
      width="min(520px, 94vw)"
      class="compile-scope-dialog"
      append-to-body
    >
      <div class="compile-scope">
        <div class="compile-scope__summary">
          <span class="compile-scope__format">
            {{ t(`imageSpecs.promptTypes.${selectedPromptType}`) }}
          </span>
          <strong class="compile-scope__count tabular">
            {{
              t(
                'imageSpecs.scopeDialog.selectedCount',
                { count: compileScopeSelectedPageIds.length },
                compileScopeSelectedPageIds.length,
              )
            }}
          </strong>
        </div>

        <div class="compile-scope__options">
          <label
            class="compile-scope-option"
            :class="{
              'is-selected': compileScopeMode === 'pending',
              'is-disabled': pendingScopePageIds.length === 0,
            }"
          >
            <input
              v-model="compileScopeMode"
              type="radio"
              name="image-spec-compile-scope"
              value="pending"
              :disabled="pendingScopePageIds.length === 0"
            />
            <div class="compile-scope-option__copy">
              <strong class="tabular">
                {{ t('imageSpecs.scopeDialog.pendingTitle', { count: pendingScopePageIds.length }) }}
              </strong>
              <span>
                {{
                  pendingScopePageIds.length > 0
                    ? t('imageSpecs.scopeDialog.pendingHint')
                    : t('imageSpecs.scopeDialog.pendingEmptyHint')
                }}
              </span>
            </div>
          </label>

          <label
            v-if="showFilteredScopeOption"
            class="compile-scope-option"
            :class="{ 'is-selected': compileScopeMode === 'filtered' }"
          >
            <input
              v-model="compileScopeMode"
              type="radio"
              name="image-spec-compile-scope"
              value="filtered"
            />
            <div class="compile-scope-option__copy">
              <strong class="tabular">
                {{
                  t('imageSpecs.scopeDialog.filteredTitle', { count: filteredScopePageIds.length })
                }}
              </strong>
              <span>{{ t('imageSpecs.scopeDialog.filteredHint') }}</span>
            </div>
          </label>

          <label
            class="compile-scope-option"
            :class="{ 'is-selected': compileScopeMode === 'range' }"
          >
            <input
              v-model="compileScopeMode"
              type="radio"
              name="image-spec-compile-scope"
              value="range"
            />
            <div class="compile-scope-option__copy">
              <strong>{{ t('imageSpecs.scopeDialog.rangeTitle') }}</strong>
              <span>{{ t('imageSpecs.scopeDialog.rangeHint') }}</span>
            </div>
          </label>

          <div v-if="compileScopeMode === 'range'" class="compile-scope__subpanel">
            <div class="compile-scope__range-row">
              <el-input-number
                v-model="compileScopeStartPage"
                size="small"
                class="tabular"
                :min="1"
                :max="maxScriptPageNo || 1"
                :step="1"
                step-strictly
                :controls="false"
                :placeholder="t('imageSpecs.scopeDialog.rangeStart')"
                :aria-label="t('imageSpecs.scopeDialog.rangeStart')"
              />
              <span class="compile-scope__range-sep">
                {{ t('imageSpecs.scopeDialog.rangeTo') }}
              </span>
              <el-input-number
                v-model="compileScopeEndPage"
                size="small"
                class="tabular"
                :min="1"
                :max="maxScriptPageNo || 1"
                :step="1"
                step-strictly
                :controls="false"
                :placeholder="t('imageSpecs.scopeDialog.rangeEnd')"
                :aria-label="t('imageSpecs.scopeDialog.rangeEnd')"
              />
            </div>
            <p
              v-if="
                compileScopeStartPage !== null &&
                compileScopeEndPage !== null &&
                !compileRangeValid
              "
              class="compile-scope__error tabular"
              role="alert"
            >
              {{ t('imageSpecs.scopeDialog.rangeInvalid', { max: maxScriptPageNo }) }}
            </p>
          </div>

          <label
            v-if="compileScopeSections.length > 0"
            class="compile-scope-option"
            :class="{ 'is-selected': compileScopeMode === 'sections' }"
          >
            <input
              v-model="compileScopeMode"
              type="radio"
              name="image-spec-compile-scope"
              value="sections"
            />
            <div class="compile-scope-option__copy">
              <strong>{{ t('imageSpecs.scopeDialog.sectionsTitle') }}</strong>
              <span>{{ t('imageSpecs.scopeDialog.sectionsHint') }}</span>
            </div>
          </label>

          <div
            v-if="compileScopeMode === 'sections' && compileScopeSections.length > 0"
            class="compile-scope__subpanel"
          >
            <el-select
              v-model="compileScopeSectionIds"
              multiple
              filterable
              collapse-tags
              collapse-tags-tooltip
              class="compile-scope__sections-select"
              :aria-label="t('imageSpecs.scopeDialog.sectionsPlaceholder')"
              :placeholder="t('imageSpecs.scopeDialog.sectionsPlaceholder')"
            >
              <el-option
                v-for="sec in compileScopeSections"
                :key="sec.sectionId"
                :value="sec.sectionId"
                :label="
                  t('imageSpecs.scopeDialog.sectionOption', {
                    no: sec.sectionNo,
                    start: String(sec.pageStart).padStart(2, '0'),
                    end: String(sec.pageEnd).padStart(2, '0'),
                    count: sec.pageIds.length,
                  })
                "
              />
            </el-select>
          </div>

          <label
            class="compile-scope-option"
            :class="{ 'is-selected': compileScopeMode === 'all' }"
          >
            <input
              v-model="compileScopeMode"
              type="radio"
              name="image-spec-compile-scope"
              value="all"
            />
            <div class="compile-scope-option__copy">
              <strong class="tabular">
                {{ t('imageSpecs.scopeDialog.allTitle', { count: sortedScriptPages.length }) }}
              </strong>
              <span>{{ t('imageSpecs.scopeDialog.allHint') }}</span>
            </div>
          </label>
        </div>

        <el-checkbox
          v-if="compileScopeMode !== 'pending' && compileScopeReadyCountInSelection > 0"
          v-model="compileScopeSkipReady"
          class="compile-scope__skip-ready"
        >
          {{
            t('imageSpecs.scopeDialog.skipReadyLabel', {
              count: compileScopeReadyCountInSelection,
            })
          }}
        </el-checkbox>
      </div>

      <template #footer>
        <el-button @click="compileScopeDialogVisible = false">{{ t('projects.cancel') }}</el-button>
        <el-button
          type="primary"
          :loading="compiling"
          :disabled="!canConfirmCompileScope"
          @click="submitCompileScope"
        >
          {{
            t('imageSpecs.scopeDialog.submit', { count: compileScopeSelectedPageIds.length })
          }}
        </el-button>
      </template>
    </el-dialog>

    <ImageSpecConfigDrawer
      :visible="configDrawerVisible"
      :section="configDrawerSection"
      :prompt-language="promptLanguage"
      :shot-preset-id="shotPresetId"
      :concurrency="concurrency"
      :propose-manual="proposeManual"
      :shot-presets="shotPresets"
      :total-pages="selectedTask?.total_pages ?? 0"
      :expected-spec-count="expectedSpecCount"
      :compiling="compiling"
      @update:visible="handleConfigDrawerVisibleChange"
      @update:section="configDrawerSection = $event"
      @update:prompt-language="promptLanguage = $event"
      @update:shot-preset-id="shotPresetId = $event"
      @update:concurrency="concurrency = $event"
      @update:propose-manual="proposeManual = $event"
      @create-preset="openCreatePreset"
      @edit-preset="openEditPreset"
      @remove-preset="removePreset"
    />

    <el-drawer v-model="detailVisible" size="min(860px, 94vw)" append-to-body>
      <template #header>
        <h2 class="spec-detail__drawer-title">{{ t('imageSpecs.detail') }}</h2>
      </template>
      <template v-if="detailSpec">
        <div class="spec-detail">
          <div class="spec-detail__meta">
            <PageFolioBadge :page-no="detailSpec.page_no" />
            <el-tag size="small">{{
              t(`imageSpecs.promptTypes.${detailSpec.prompt_type}`)
            }}</el-tag>
            <el-tag size="small" effect="plain">
              {{
                t(`ux.promptLanguages.${detailSpec.spec?.prompt_language === 'en' ? 'en' : 'zh'}`)
              }}
            </el-tag>
            <el-tag
              v-if="detailSpec.source === 'manual'"
              size="small"
              type="primary"
              effect="plain"
            >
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
          <el-collapse>
            <el-collapse-item
              :title="`${t('ux.advancedSettings')} · ${t('imageSpecs.specJson')}`"
              name="json"
            >
              <pre class="spec-detail__code">{{ JSON.stringify(detailSpec.spec, null, 2) }}</pre>
            </el-collapse-item>
          </el-collapse>
        </div>
      </template>
    </el-drawer>

    <el-dialog
      v-model="presetDialogVisible"
      destroy-on-close
      append-to-body
      :before-close="handlePresetDialogBeforeClose"
      :title="t('imageSpecs.presets.editorTitle')"
      width="min(760px, 94vw)"
    >
      <el-form label-position="top" @submit.prevent="savePreset">
        <el-form-item :label="t('imageSpecs.presets.name')" required>
          <el-input v-model="presetForm.name" @blur="presetTouched.name = true" />
          <p v-if="presetNameError" class="preset-field-error" role="alert">
            {{ presetNameError }}
          </p>
        </el-form-item>
        <el-form-item :label="t('imageSpecs.presets.description')">
          <el-input v-model="presetForm.description" />
        </el-form-item>
        <el-form-item :label="t('imageSpecs.presets.shotContent')" required>
          <el-input
            v-model="presetForm.content"
            type="textarea"
            :rows="14"
            @blur="presetTouched.content = true"
          />
          <p v-if="presetContentError" class="preset-field-error" role="alert">
            {{ presetContentError }}
          </p>
        </el-form-item>
        <el-checkbox v-model="presetForm.is_default">
          {{ t('imageSpecs.presets.setDefault') }}
        </el-checkbox>
      </el-form>
      <template #footer>
        <el-button :disabled="presetSaving" @click="requestClosePresetDialog">
          {{ t('projects.cancel') }}
        </el-button>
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

    <el-drawer
      :model-value="!!comparison"
      append-to-body
      :close-on-click-modal="false"
      size="min(840px,96vw)"
      :title="t('workbench.reviewProposal')"
      @close="comparison = null"
    >
      <template v-if="comparison">
        <details v-if="comparison.proposal.baseline" class="preparation-summary">
          <summary>{{ t('workbench.priorPrompt') }}</summary>
          <p>{{ comparison.proposal.baseline }}</p>
        </details>
        <div class="proposal-columns">
          <section v-for="item in alternatives" :key="item.key">
            <strong>{{ t('workbench.side_' + item.key) }}</strong>
            <p>{{ item.text }}</p>
            <el-button size="small" @click="mergedPrompt = item.text ?? ''">{{
              t('workbench.useText')
            }}</el-button>
            <div class="proposal-refs">
              <template v-for="(asset, idx) in item.assets" :key="idx">
                <el-image
                  v-if="asset"
                  fit="contain"
                  lazy
                  :alt="assetOwnerLabel(asset)"
                  :src="thumbnailUrl(asset.object_url, 480)"
                  :preview-src-list="[asset.object_url]"
                  preview-teleported
                />
                <span v-else>{{ t('workbench.unavailableRef') }}</span>
              </template>
              <span v-if="!item.assets.length">{{ t('workbench.zeroRefs') }}</span>
            </div>
            <el-radio
              v-model="referenceChoice"
              :value="item.key"
              :disabled="item.assets.some((x) => !x)"
              >{{ t('workbench.confirmRefs') }}</el-radio
            >
          </section>
        </div>
        <strong>{{ t('workbench.mergedPrompt') }}</strong>
        <el-input v-model="mergedPrompt" type="textarea" :rows="6" />
        <el-button
          class="proposal-save"
          type="primary"
          :disabled="!referenceChoice || !mergedPrompt.trim()"
          :loading="specSaving"
          @click="saveComparison"
          >{{ t('workbench.saveMerge') }}</el-button
        >
      </template>
    </el-drawer>
    <ImageSpecEditorDrawer
      :visible="editorVisible"
      :spec="editingSpec"
      :create-target="creatingSpecTarget"
      :page-context="editingPageContext"
      :approved-assets="approvedAssets"
      :asset-owner-label="assetOwnerLabel"
      :label-format="defaultToolLabelFormat"
      :saving="specSaving"
      :resetting="specResetting"
      @update:visible="editorVisible = $event"
      @save="saveEditedSpec"
      @create="createManualSpec"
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

.context-page-count {
  white-space: nowrap;
  flex-shrink: 0;
}

.compile-banner-failed-pages {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.5;
}

.preparation-summary {
  font-size: 13px;
  color: var(--el-text-color-regular);
  margin-block: 8px;
  cursor: pointer;
}
.proposal-columns {
  display: grid;
  gap: 16px;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 280px), 1fr));
  margin: 16px 0;
}
.proposal-columns section {
  padding: 16px;
  border: 1px solid var(--el-border-color);
  border-radius: 10px;
}
.proposal-columns p,
.preparation-summary p {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.7;
}
.proposal-refs {
  margin: 12px 0;
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.proposal-refs .el-image {
  width: 68px;
  height: 78px;
}
.proposal-save {
  margin-top: 12px;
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

.spec-result-toolbar__filter {
  width: 144px;
  max-width: 100%;
  flex-shrink: 0;
}

.spec-result-toolbar :deep(.el-input) {
  width: 260px;
  max-width: 100%;
}

.spec-result-toolbar__count {
  color: var(--c-ink-muted);
  font-size: 13px;
}

.spec-list {
  display: flex;
  flex-direction: column;
  min-width: 0;
  overflow: hidden;
}

/* 单层白卡片内每页由固定 4 列主行 + 可选全宽参考图展开子行组成，展开时绝不挤压操作列。 */
.spec-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  padding: 12px 18px;
  border-bottom: 1px solid var(--c-border);
  background: transparent;
  transition: background-color 140ms ease;
}

.spec-card__row {
  display: grid;
  grid-template-columns: 140px minmax(220px, 1fr) minmax(160px, 224px) auto;
  align-items: center;
  gap: 8px 16px;
  min-width: 0;
}

.spec-card:last-child {
  border-bottom: 0;
}

.spec-card:hover {
  background: var(--c-surface-subtle);
}

.spec-card--stale {
  background: color-mix(in srgb, var(--c-job-suspended-bg) 55%, var(--c-surface));
}

.spec-card--stale:hover {
  background: var(--c-job-suspended-bg);
}

.spec-card__header {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
  min-width: 0;
}

.spec-card__title-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}

.spec-card__title-group h2 {
  margin: 0;
  display: inline-flex;
  align-items: center;
  line-height: 1;
}

.spec-card__submeta {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.spec-card__manual-note {
  color: var(--c-accent-text);
  font-size: 11px;
  font-weight: 500;
}

.spec-card__actions {
  display: flex;
  align-items: center;
  flex-wrap: nowrap;
  justify-content: flex-end;
  gap: 6px;
  flex-shrink: 0;
}

.spec-card__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.spec-card__stale-line {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.spec-card__stale-summary {
  color: var(--c-job-suspended-fg);
  font-size: 12px;
  font-weight: 500;
  line-height: 1.4;
}

.spec-card__body {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.spec-card__refs-cell {
  min-width: 0;
}

.spec-card__refs-toggle {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  max-width: 100%;
  min-height: 32px;
  padding: 4px 10px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: border-color 140ms ease, background-color 140ms ease, color 140ms ease;
}

.spec-card__refs-toggle:hover,
.spec-card__refs-toggle.is-open {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
}

.spec-card__refs-chevron {
  font-size: 12px;
  transition: transform 140ms ease;
}

.spec-card__refs-toggle.is-open .spec-card__refs-chevron {
  transform: rotate(180deg);
}

.spec-card__prompt-btn {
  display: block;
  width: 100%;
  min-width: 0;
  padding: 2px 4px;
  margin: -2px -4px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  text-align: left;
  cursor: pointer;
}

.spec-card__prompt-btn:hover {
  background: var(--c-surface);
}

.spec-card__prompt-text {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  color: var(--c-ink-primary);
  font-size: 13px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.spec-card__missing-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.spec-card__script-preview {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.spec-card__missing-format {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 13px;
  line-height: 1.5;
}

.spec-detail__drawer-title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.35;
}

.preset-field-error {
  margin: 6px 0 0;
  color: var(--c-job-failed-fg);
  font-size: 12px;
  line-height: 1.45;
}

.spec-card__references {
  min-width: 0;
  padding-top: 8px;
  border-top: 1px dashed var(--c-border);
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
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
  color: var(--c-ink-primary);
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

@media (max-width: 1119.98px) {
  .spec-card {
    padding: 12px 16px;
  }

  .spec-card__row {
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: start;
  }

  .spec-card__header {
    grid-column: 1;
    grid-row: 1;
  }

  .spec-card__actions {
    grid-column: 2;
    grid-row: 1;
  }

  .spec-card__body,
  .spec-card__refs-cell {
    grid-column: 1 / -1;
  }
}

@media (max-width: 1023.98px) {
  .spec-result-toolbar :deep(.el-input) {
    width: 240px;
    max-width: 100%;
  }
}

@media (max-width: 767.98px) {
  .context-task-select,
  .spec-result-toolbar__filter {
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

  .spec-card {
    padding: 12px 14px;
  }

  .spec-card__row {
    grid-template-columns: minmax(0, 1fr);
  }

  .spec-card__actions {
    grid-column: 1;
    grid-row: auto;
    justify-content: flex-start;
    flex-wrap: wrap;
  }

  .spec-pagination {
    justify-content: flex-start;
    overflow-x: auto;
  }

  .dialog-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

:global(.compile-scope-dialog .el-dialog__header) {
  margin-right: 0;
  padding: 16px 20px 14px;
  border-bottom: 1px solid var(--c-border-subtle);
}

:global(.compile-scope-dialog .el-dialog__title) {
  font-size: 16px;
  line-height: 1.35;
}

:global(.compile-scope-dialog .el-dialog__body) {
  padding: 16px 20px;
}

:global(.compile-scope-dialog .el-dialog__footer) {
  padding: 12px 20px 16px;
  border-top: 1px solid var(--c-border-subtle);
}

.compile-scope {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.compile-scope__summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.compile-scope__format {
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

.compile-scope__count {
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
}

.compile-scope__options {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.compile-scope-option {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
  cursor: pointer;
  transition:
    border-color 140ms ease,
    background-color 140ms ease;
}

.compile-scope-option.is-selected {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.compile-scope-option.is-disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.compile-scope-option input {
  margin-top: 3px;
  accent-color: var(--c-accent);
}

.compile-scope-option__copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.compile-scope-option__copy strong {
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
}

.compile-scope-option__copy span {
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.45;
}

.compile-scope__subpanel {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 2px 0 4px 26px;
}

.compile-scope__range-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.compile-scope__range-row :deep(.el-input-number) {
  width: 112px;
}

.compile-scope__range-sep {
  color: var(--c-ink-muted);
  font-size: 12.5px;
}

.compile-scope__error {
  margin: 0;
  color: var(--c-job-failed-fg);
  font-size: 12px;
  line-height: 1.45;
}

.compile-scope__sections-select {
  width: 100%;
}

.compile-scope__skip-ready {
  height: auto;
  align-items: flex-start;
  white-space: normal;
  line-height: 1.45;
}
</style>
