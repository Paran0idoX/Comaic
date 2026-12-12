<script setup lang="ts">
import InfoTip from '@/components/workspace/InfoTip.vue'
import { Delete, EditPen, MagicStick, MoreFilled, Plus, Refresh, Search, Setting, VideoPause, View } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'

import { apiErrorMessage } from '@/api/errors'
import {
  compileImageSpecs,
  createImageSpecPreset,
  deleteImageSpecPreset,
  getImageSpecCompilation,
  listImageSpecCompilations,
  listImageSpecPresets,
  listImageSpecs,
  updateImageSpecPreset,
  type ImagePromptType,
  type ImageSpec,
  type ImageSpecCompilation,
  type ImageSpecPreset,
  type ImageSpecPresetKind,
} from '@/api/imageSpecs'
import { isTerminalJobStatus } from '@/api/jobs'
import { listProjectScriptTasks, type ScriptTask } from '@/api/scripts'
import ReferenceImagePlan from '@/components/workspace/ReferenceImagePlan.vue'
import { useJob } from '@/composables/useJob'
import { useProjectContextStore } from '@/stores/projectContext'
import { usePromptLanguage } from '@/composables/usePromptLanguage'
import { useActivityCenterStore } from '@/stores/activityCenter'
import { useJobsStore } from '@/stores/jobs'
import {
  applyImageSpecCompileRunToCompilation,
  createImageSpecCompileRunState,
  reduceImageSpecCompileEvent,
} from '@/runs/imageSpecCompile'
import { normalizeActivityStatus } from '@/utils/workspaceActivity'
import WorkflowReadiness, {
  type ReadinessItem,
} from '@/components/workspace/WorkflowReadiness.vue'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const projectContext = useProjectContextStore()
const activityCenter = useActivityCenterStore()
const jobsStore = useJobsStore()
const { selectedProjectId, projects } = storeToRefs(projectContext)

const tasks = ref<ScriptTask[]>([])
const presets = ref<ImageSpecPreset[]>([])
const specs = ref<ImageSpec[]>([])
const specCompilations = ref<ImageSpecCompilation[]>([])
const selectedTaskId = ref<number | null>(null)
const shotPresetId = ref<number | null>(null)
const negativePresetId = ref<number | null>(null)
const promptLanguage = usePromptLanguage(selectedTaskId)
const concurrency = ref(8)
const compileSubmitting = ref(false)
const compileSuspending = ref(false)
const selectedCompilationId = ref<number | null>(null)
const configurationOpen = ref(true)
const taskLocationUnavailable = ref(false)
const compilationLocationUnavailable = ref(false)
const targetUnavailable = computed(() => taskLocationUnavailable.value || compilationLocationUnavailable.value)
let projectLoadToken = 0
let taskLoadToken = 0
let viewMounted = true
let compileFinalizing = false
let lastNotifiedTerminalJobId: number | null = null
let compileRunBaseline: ImageSpecCompilation | null = null
type CompilationFailure = { code: string | null; message: string; completedSpecs: number; failedPages: number[] }
const sortedFailedPageNumbers = (items: ReadonlyArray<{ page_no: unknown }>) =>
  items.map(item => Number(item.page_no)).filter(page => Number.isInteger(page) && page > 0).sort((left, right) => left - right)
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
const activeSpecTab = ref<'compile' | 'presets' | 'results'>(
  (['compile', 'presets', 'results'].includes(String(route.query.tab)) ? String(route.query.tab) as 'compile' | 'presets' | 'results' : null) ||
  (localStorage.getItem('comaic-image-spec-tab') as 'compile' | 'presets' | 'results') ||
    'compile',
)
const specPageSearch = ref('')
const specListPage = ref(1)
const specListPageSize = ref(10)

const detailSpec = ref<ImageSpec | null>(null)
const detailVisible = ref(false)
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

const promptTypeOrder: ImagePromptType[] = ['tag', 'natural_language', 'hybrid']
const latestSpecCompilation = computed(() =>
  compilationLocationUnavailable.value ? null : specCompilations.value.find((item) => item.id === selectedCompilationId.value) ?? specCompilations.value[0] ?? null,
)
const activeTaskCompilation = computed(() =>
  specCompilations.value.find((item) => ['pending', 'running'].includes(item.status)) ?? null,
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
        if (finalComp === null || finalComp.task_id !== selectedTaskId.value) return
        replaceCompilation(finalComp, { updateBaseline: true })
        try {
          const [specItems, compilationItems] = await Promise.all([
            listImageSpecs(finalComp.task_id),
            listImageSpecCompilations(finalComp.task_id),
          ])
          if (viewMounted && token === taskLoadToken && selectedTaskId.value === finalComp.task_id) {
            specs.value = specItems
            specCompilations.value = compilationItems
            syncCompileBaseline(compilationItems, selectedCompilationId.value)
          }
        } catch (error) {
          if (viewMounted && token === taskLoadToken) {
            ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.errors.load')))
          }
        }
        if (!viewMounted || token !== taskLoadToken || selectedTaskId.value !== finalComp.task_id) return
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
        configurationOpen.value = false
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
    scriptTaskId: comp.task_id,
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
    : Math.max(context.reportedElapsedSeconds, Math.floor((compileClock.value - context.startedAt) / 1000), 0)
})
const compilationElapsedTime = computed(
  () => `${Math.floor(compilationElapsedSeconds.value / 60)}:${String(compilationElapsedSeconds.value % 60).padStart(2, '0')}`,
)
const shotPresets = computed(() =>
  presets.value.filter((item) => item.kind === 'shot_planner_system_prompt'),
)
const negativePresets = computed(() =>
  presets.value.filter((item) => item.kind === 'negative_prompt'),
)
const presetsReady = computed(() =>
  shotPresets.value.some((item) => item.id === shotPresetId.value) &&
  negativePresets.value.some((item) => item.id === negativePresetId.value),
)
const canCompile = computed(
  () => selectedTask.value !== null && presetsReady.value && !compiling.value && activeTaskCompilation.value === null,
)
const selectedTask = computed(
  () => tasks.value.find((item) => item.id === selectedTaskId.value) ?? null,
)
const expectedSpecCount = computed(() => (selectedTask.value?.total_pages ?? 0) * 3)
const canSavePreset = computed(() => {
  if (!presetForm.name.trim()) return false
  if (presetForm.kind === 'shot_planner_system_prompt') return Boolean(presetForm.content.trim())
  return Boolean(
    presetForm.tag_content.trim() && presetForm.natural_language_content.trim(),
  )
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
    .map(([pageNo, values]) => [
      pageNo,
      [...values].sort(
        (left, right) =>
          promptTypeOrder.indexOf(left.prompt_type) - promptTypeOrder.indexOf(right.prompt_type),
      ),
    ] as const)
})
// 一页三种格式都有效才计入准备完成，过期结果仍保留供用户查看。
const pageSpecsReady = (values: ImageSpec[]) => promptTypeOrder.every(type =>
  values.some(spec => spec.prompt_type === type && spec.spec_stale === false))
const validSpecPageCount = computed(() => specsByPage.value.filter(([, values]) => pageSpecsReady(values)).length)
const staleSpecPageCount = computed(() => specsByPage.value.filter(([, values]) => values.some(spec => spec.spec_stale)).length)
const staleReasonsForPage = (values: ImageSpec[]) => [...new Set(values.flatMap(spec => spec.stale_reasons ?? []))]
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
const imageSpecReadinessItems = computed<ReadinessItem[]>(() => [
  {
    key: 'task',
    label: t('imageSpecs.readiness.task'),
    detail: selectedTask.value
      ? `#${selectedTask.value.id} · ${selectedTask.value.total_pages}p`
      : t('imageSpecs.readiness.taskMissing'),
    status: selectedTask.value ? 'ready' : 'blocked',
    to: selectedTask.value ? undefined : { path: '/scripts', query: { project_id: selectedProjectId.value ?? undefined } },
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
    to: presetsReady.value ? undefined : { path: '/image-specs', query: { ...route.query, tab: 'presets' } },
    actionLabel: presetsReady.value ? undefined : t('imageSpecs.presets.manage'),
  },
  {
    key: 'scope',
    label: t('imageSpecs.readiness.scope'),
    detail: t('imageSpecs.readiness.scopeDetail', {
      pages: t('imageSpecs.readiness.pageCount', { count: selectedTask.value?.total_pages ?? 0 }),
      specs: t('imageSpecs.readiness.specCount', { count: expectedSpecCount.value }),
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
    status: selectedTask.value && validSpecPageCount.value === selectedTask.value.total_pages
      ? 'ready' : staleSpecPageCount.value > 0 ? 'blocked' : 'pending',
  },
])

const selectPresetDefaults = () => {
  if (!shotPresets.value.some((item) => item.id === shotPresetId.value)) {
    shotPresetId.value =
      (shotPresets.value.find((item) => item.is_default) ?? shotPresets.value[0])?.id ?? null
  }
  if (!negativePresets.value.some((item) => item.id === negativePresetId.value)) {
    negativePresetId.value =
      (negativePresets.value.find((item) => item.is_default) ?? negativePresets.value[0])?.id ??
      null
  }
}

const loadPresets = async () => {
  presets.value = await listImageSpecPresets()
  selectPresetDefaults()
}

const loadProject = async () => {
  const projectId = selectedProjectId.value
  const token = ++projectLoadToken
  ++taskLoadToken
  tasks.value = []
  specs.value = []
  specCompilations.value = []
  if (projectId === null) {
    selectedTaskId.value = null
    return
  }
  try {
    const taskItems = await listProjectScriptTasks(projectId, { status: 'succeeded' })
    if (token !== projectLoadToken || projectId !== selectedProjectId.value) return
    tasks.value = taskItems
    const requestedTaskId = queryId(route.query.project_id) === projectId ? queryId(route.query.script_task_id) : null
    taskLocationUnavailable.value = !legacyActivityLocation.value && requestedTaskId !== null && !tasks.value.some((item) => item.id === requestedTaskId)
    if (legacyActivityLocation.value || taskLocationUnavailable.value) {
      selectedTaskId.value = null
    } else if (requestedTaskId !== null && tasks.value.some((item) => item.id === requestedTaskId)) {
      selectedTaskId.value = requestedTaskId
    }
    if (!legacyActivityLocation.value && !taskLocationUnavailable.value && !tasks.value.some((item) => item.id === selectedTaskId.value)) {
      selectedTaskId.value = tasks.value[0]?.id ?? null
    }
    await loadTask()
  } catch (error) {
    if (token === projectLoadToken) ElMessage.error(apiErrorMessage(error, t, t('imageSpecs.errors.load')))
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
    if (token !== taskLoadToken || taskId !== selectedTaskId.value || projectId !== selectedProjectId.value) return
    specs.value = specItems
    specCompilations.value = compilationItems
    const requested = queryId(route.query.compilation_id)
    const activeItem = options.preferActive
      ? compilationItems.find((item) => ['pending', 'running'].includes(item.status)) ?? null
      : null
    compilationLocationUnavailable.value =
      activeItem === null && requested !== null && !compilationItems.some((item) => item.id === requested)
    selectedCompilationId.value = activeItem
      ? activeItem.id
      : compilationLocationUnavailable.value
        ? null
        : compilationItems.some((item) => item.id === requested)
          ? requested
          : compilationItems[0]?.id ?? null
    syncCompileBaseline(compilationItems, selectedCompilationId.value)
    if (compilationLocationUnavailable.value) specs.value = []
    configurationOpen.value = latestSpecCompilation.value?.status !== 'succeeded'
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
      prompt_language: promptLanguage.value,
      concurrency: concurrency.value,
      resume_existing: true,
    })
    jobsStore.upsertJob(job)
    syncCompilationActivity(compilation, projectId, job.id)
    if (!viewMounted || token !== taskLoadToken || projectId !== selectedProjectId.value || scriptTaskId !== selectedTaskId.value) {
      return
    }
    compilationLocationUnavailable.value = false
    selectedCompilationId.value = compilation.id
    replaceCompilation(compilation, { updateBaseline: true })
    syncContextQuery()
    compileJob.attach(job)
  } catch (error) {
    if (viewMounted && projectId === selectedProjectId.value && scriptTaskId === selectedTaskId.value) {
      const code =
        error !== null && typeof error === 'object' && 'code' in error && typeof error.code === 'string'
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
      if (viewMounted && token === taskLoadToken && latestSpecCompilation.value?.id === compilation.id) {
        replaceCompilation(refreshed, { updateBaseline: true })
        if (lastNotifiedTerminalJobId !== updatedJob.id) {
          lastNotifiedTerminalJobId = updatedJob.id
          ElMessage.info(t('imageSpecs.messages.suspended'))
        }
      }
      return
    }
    if (viewMounted && token === taskLoadToken) ElMessage.info(t('imageSpecs.messages.suspendRequested'))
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
    status: compilation.status === 'succeeded' && compilation.failed_pages.length > 0 ? 'failed' : normalizeActivityStatus(compilation.status),
    progress: (compilation.completed_specs / total) * 100,
    route: `/image-specs?project_id=${projectId}&script_task_id=${compilation.task_id}&compilation_id=${compilation.id}&tab=results`,
    projectId,
    jobId: jobId ?? (compileJob.job.value?.target_id === compilation.id ? compileJob.job.value.id : undefined),
    scriptTaskId: compilation.task_id,
    compilationId: compilation.id,
    updatedAt: compilation.updated_at,
  })
}

const syncContextQuery = () => {
  if (route.path !== '/image-specs') return
  const query = { ...route.query, project_id: selectedProjectId.value?.toString(), script_task_id: taskLocationUnavailable.value ? route.query.script_task_id : selectedTaskId.value?.toString(), compilation_id: targetUnavailable.value && selectedCompilationId.value === null ? route.query.compilation_id : selectedCompilationId.value?.toString(), tab: activeSpecTab.value, activity_legacy: selectedTaskId.value === null ? route.query.activity_legacy : undefined }
  if (Object.entries(query).some(([key, value]) => route.query[key] !== value)) void router.replace({ query })
}

const applyRouteContext = async () => {
  if (route.path !== '/image-specs') return
  const projectId = queryId(route.query.project_id)
  if (projectId !== null && projectId !== selectedProjectId.value) {
    selectedProjectId.value = projectId
    return
  }
  const taskId = queryId(route.query.script_task_id)
  if (legacyActivityLocation.value) {
    taskLocationUnavailable.value = false
    compilationLocationUnavailable.value = false
    selectedTaskId.value = null
    selectedCompilationId.value = null
    specs.value = []
    specCompilations.value = []
    if (['compile', 'presets', 'results'].includes(String(route.query.tab))) activeSpecTab.value = String(route.query.tab) as typeof activeSpecTab.value
    return
  }
  if (taskId !== null && !tasks.value.some((item) => item.id === taskId)) {
    taskLocationUnavailable.value = true
    selectedTaskId.value = null
    specs.value = []
    return
  }
  if (taskId !== null && tasks.value.some((item) => item.id === taskId) && taskId !== selectedTaskId.value) {
    taskLocationUnavailable.value = false
    selectedTaskId.value = taskId
  }
  const compilationId = queryId(route.query.compilation_id)
  if (compilationId !== null && selectedTaskId.value !== null && !specCompilations.value.some((item) => item.id === compilationId)) {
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
  if (['compile', 'presets', 'results'].includes(String(route.query.tab))) activeSpecTab.value = String(route.query.tab) as typeof activeSpecTab.value
}

watch(selectedProjectId, () => {
  compileFailure.value = null
  compileRunBaseline = null
  taskLocationUnavailable.value = false
  compilationLocationUnavailable.value = false
  selectedCompilationId.value = null
  if (queryId(route.query.project_id) !== selectedProjectId.value) {
    void router.replace({ query: { ...route.query, project_id: selectedProjectId.value?.toString(), script_task_id: undefined, compilation_id: undefined } })
  }
  void loadProject()
})
watch(selectedTaskId, () => {
  compileFailure.value = null
  compileRunBaseline = null
  if (selectedTaskId.value !== null && queryId(route.query.script_task_id) !== selectedTaskId.value) taskLocationUnavailable.value = false
  compilationLocationUnavailable.value = false
  selectedCompilationId.value = queryId(route.query.script_task_id) === selectedTaskId.value ? queryId(route.query.compilation_id) : null
  specs.value = []
  specCompilations.value = []
  syncContextQuery()
  void loadTask()
})
watch(presets, selectPresetDefaults)
watch(activeSpecTab, (value) => { localStorage.setItem('comaic-image-spec-tab', value); syncContextQuery() })
watch(specPageSearch, () => {
  specListPage.value = 1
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
    await Promise.all([projectContext.refreshProjects(), loadPresets()])
    const requestedProject = queryId(route.query.project_id)
    if (projects.value.some((item) => item.id === requestedProject)) selectedProjectId.value = requestedProject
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
    <el-alert v-if="legacyActivityLocation" type="info" :closable="false" :title="t('activityCenter.legacyLocation')" />
    <el-alert v-if="targetUnavailable" type="warning" :closable="false" :title="t('activityCenter.targetUnavailable')" />
    <div class="page-header">
      <el-select v-model="selectedTaskId" class="context-task-select" :placeholder="t('imageSpecs.task')" :aria-label="t('imageSpecs.task')" filterable>
        <el-option v-for="item in tasks" :key="item.id" :label="`#${item.id} · ${item.total_pages}p`" :value="item.id" />
      </el-select>
      <el-button :icon="Refresh" @click="() => loadTask({ preferActive: true })">{{ t('imageSpecs.refresh') }}</el-button>
      <el-button :icon="Setting" @click="activeSpecTab = 'presets'">
        {{ t('imageSpecs.presets.manage') }}
      </el-button>
      <el-button v-if="activeSpecTab === 'compile'" class="ai-gradient-button" type="primary" :icon="MagicStick" :loading="compiling" :disabled="!canCompile" @click="compile">
        {{ t('imageSpecs.compileAllTypes') }}
      </el-button>
      <el-button v-if="activeSpecTab === 'compile' && compilationActive" type="warning" :icon="VideoPause" :loading="compileSuspending" :disabled="compileSuspending" @click="suspendCompile">
        {{ t('imageSpecs.actions.suspend') }}
      </el-button>
    </div>

    <WorkflowReadiness
      :title="t('imageSpecs.readiness.title')"
      :description="t('imageSpecs.readiness.description')"
      :items="imageSpecReadinessItems"
    />

    <el-alert v-if="staleSpecPageCount > 0" type="warning" :closable="false" show-icon
      :title="t('imageSpecs.freshness.staleSummary', { count: staleSpecPageCount })">
      <el-button link type="primary" @click="activeSpecTab = 'compile'">{{ t('imageSpecs.compileAllTypes') }}</el-button>
    </el-alert>

    <el-tabs v-model="activeSpecTab" class="workspace-tabs image-spec-tabs">
      <el-tab-pane :label="t('imageSpecs.tabs.compile')" name="compile" />
      <el-tab-pane name="presets">
        <template #label>{{ t('imageSpecs.tabs.presets') }}<el-badge :value="presets.length" /></template>
      </el-tab-pane>
      <el-tab-pane name="results">
        <template #label>{{ t('imageSpecs.tabs.results') }}<el-badge :value="specsByPage.length" :hidden="specsByPage.length === 0" /></template>
      </el-tab-pane>
    </el-tabs>

    <el-alert
      v-if="compileFailure"
      :type="compileFailure.completedSpecs > 0 ? 'warning' : 'error'"
      :title="compileFailure.completedSpecs > 0 ? t('imageSpecs.compilationStatus.statuses.failed') : t('imageSpecs.errors.compile')"
      :closable="false"
      show-icon
    >
      <p>{{ compileFailureMessage }}</p>
      <p v-if="compileFailure.failedPages.length">{{ t('imageSpecs.compilationStatus.failedPages', { pages: compileFailure.failedPages.join(', ') }) }}</p>
      <p>{{ compileFailure.completedSpecs > 0 ? t('imageSpecs.messages.compiledWithFailures') : t('imageSpecs.runtime.retryAfterFix') }}</p>
    </el-alert>

    <section v-if="visibleCompilation && activeSpecTab === 'compile'" class="panel compile-runtime" aria-live="polite">
      <div class="compile-runtime__heading">
        <strong>{{ t('imageSpecs.runtime.specs') }}</strong>
        <span>{{ t('imageSpecs.runtime.elapsed', { time: compilationElapsedTime }) }}</span>
      </div>
      <p>{{ t('imageSpecs.runtime.specProgress', { completed: visibleCompilation.completedSpecs, total: visibleCompilation.totalSpecs || visibleCompilation.totalPages * promptTypeOrder.length }, visibleCompilation.totalSpecs || visibleCompilation.totalPages * promptTypeOrder.length) }}</p>
      <el-progress v-if="visibleCompilation.totalSpecs > 0" :percentage="Math.min(100, Math.round(visibleCompilation.completedSpecs * 100 / visibleCompilation.totalSpecs))" />
    </section>

    <section v-show="activeSpecTab === 'compile'" class="panel controls">
      <header class="panel-heading">
        <div>
          <div class="title-with-info"><h2>{{ t('imageSpecs.configTitle') }}</h2><InfoTip :content="t('imageSpecs.promptTypeHint')" :label="t('imageSpecs.configTitle')" /></div>
        </div>
        <el-button link type="primary" @click="configurationOpen = !configurationOpen">{{ t(configurationOpen ? 'ux.hideConfiguration' : 'ux.showConfiguration') }}</el-button>
      </header>
      <div v-show="configurationOpen" class="panel-body controls-body">
        <el-form label-position="top">
          <div class="control-grid">
            <el-form-item :label="t('ux.promptLanguage')">
              <template #label><span class="field-with-info">{{ t('ux.promptLanguage') }}<InfoTip :content="t('ux.promptLanguageHelp')" :label="t('ux.promptLanguage')" /></span></template>
              <el-select v-model="promptLanguage" :disabled="compiling" :aria-label="t('ux.promptLanguage')">
                <el-option v-for="value in ['original', 'zh', 'en']" :key="value" :label="t(`ux.promptLanguages.${value}`)" :value="value" />
              </el-select>
            </el-form-item>
          </div>
          <el-collapse class="advanced-settings">
            <el-collapse-item :title="t('ux.advancedSettings')" name="advanced">
          <div class="control-grid secondary">
            <el-form-item :label="t('imageSpecs.shotPlanner')">
              <el-select v-model="shotPresetId">
                <el-option v-for="item in shotPresets" :key="item.id" :label="item.name" :value="item.id" />
              </el-select>
            </el-form-item>
            <el-form-item :label="t('imageSpecs.negativePrompt')">
              <el-select v-model="negativePresetId">
                <el-option v-for="item in negativePresets" :key="item.id" :label="item.name" :value="item.id" />
              </el-select>
            </el-form-item>
            <el-form-item :label="t('imageSpecs.concurrency')">
              <el-input-number v-model="concurrency" :min="1" :max="20" />
            </el-form-item>
          </div>
          <div class="prompt-type-strip">
            <div v-for="type in promptTypeOrder" :key="type" class="prompt-type-card">
              <strong>{{ t(`imageSpecs.promptTypes.${type}`) }}</strong>
              <span>{{ t(`imageSpecs.promptTypes.${type}Hint`) }}</span>
            </div>
          </div>
            </el-collapse-item>
          </el-collapse>
        </el-form>
      </div>
    </section>

    <section v-show="activeSpecTab === 'compile'" v-if="latestSpecCompilation && latestSpecCompilation.status !== 'succeeded' && !visibleCompilation && !compileFailure" class="panel compilation-status">
      <header class="panel-heading">
        <div>
          <h2>{{ t(`imageSpecs.compilationStatus.statuses.${latestSpecCompilation.status}`) }}</h2>
        </div>
        <el-tag
          :type="latestSpecCompilation.status === 'failed' ? 'danger' : 'warning'"
        >
          {{ t(`imageSpecs.compilationStatus.statuses.${latestSpecCompilation.status}`) }}
        </el-tag>
      </header>
      <div class="compilation-status__body">
        <p>
          {{
            t('imageSpecs.compilationStatus.summary', {
              pages: t(
                'imageSpecs.compilationStatus.pageProgress',
                {
                  pages: latestSpecCompilation.completed_pages,
                  total: latestSpecCompilation.total_pages,
                },
                latestSpecCompilation.total_pages,
              ),
              specs: t(
                'imageSpecs.compilationStatus.specProgress',
                {
                  specs: latestSpecCompilation.completed_specs,
                  total: latestSpecCompilation.total_specs,
                },
                latestSpecCompilation.total_specs,
              ),
            })
          }}
        </p>
        <el-progress
          :percentage="latestSpecCompilation.total_specs ? Math.round(latestSpecCompilation.completed_specs * 100 / latestSpecCompilation.total_specs) : 0"
        />
        <el-alert
          v-if="latestCompilationErrorMessage"
          :type="latestSpecCompilation.status === 'suspended' ? 'warning' : 'error'"
          :closable="false"
          :title="latestCompilationErrorMessage"
        />
        <el-alert
          v-if="latestSpecCompilation.failed_pages.length"
          type="error"
          :closable="false"
          :title="t('imageSpecs.compilationStatus.failedPages', {
            pages: sortedFailedPageNumbers(latestSpecCompilation.failed_pages).join(', '),
          })"
        />
      </div>
    </section>

    <section v-show="activeSpecTab === 'presets'" class="panel preset-panel">
      <header class="panel-heading">
        <div>
          <div class="title-with-info"><h2>{{ t('imageSpecs.presets.title') }}</h2><InfoTip :content="t('imageSpecs.presets.hint')" :label="t('imageSpecs.presets.title')" /></div>
        </div>
        <el-button :icon="Plus" @click="openCreatePreset()">{{ t('imageSpecs.presets.create') }}</el-button>
      </header>
      <div class="preset-grid">
        <article v-for="preset in presets" :key="preset.id" class="preset-card">
          <div>
            <el-tag size="small">{{ t(`imageSpecs.presets.kinds.${preset.kind}`) }}</el-tag>
            <el-tag v-if="preset.is_default" size="small" type="success">{{ t('imageSpecs.presets.default') }}</el-tag>
          </div>
          <strong>{{ preset.name }}</strong>
          <p v-if="preset.description">{{ preset.description }}</p>
          <div class="preset-actions">
            <el-button link type="primary" :icon="EditPen" @click="openEditPreset(preset)">
              {{ t('projects.edit') }}
            </el-button>
            <el-dropdown trigger="click">
              <el-button link :icon="MoreFilled" :aria-label="t('imageSpecs.presets.more')" />
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item :icon="Delete" @click="removePreset(preset)">
                    {{ t('projects.delete') }}
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </div>
        </article>
      </div>
    </section>

    <div v-show="activeSpecTab === 'results'" class="spec-result-toolbar panel workspace-toolbar">
      <el-input
        v-model="specPageSearch"
        clearable
        :prefix-icon="Search"
        :placeholder="t('imageSpecs.search')"
        :aria-label="t('imageSpecs.search')"
      />
      <span class="workspace-toolbar__spacer" />
      <span>{{ t('imageSpecs.resultCount', { count: filteredSpecsByPage.length }) }}</span>
    </div>

    <section v-show="activeSpecTab === 'results'" class="spec-list">
      <article v-for="[pageNo, pageSpecs] in paginatedSpecsByPage" :key="pageNo" class="panel spec-card">
        <header class="panel-heading">
          <h2>{{ t('imageSpecs.page', { page: pageNo }) }}</h2>
          <el-tag :type="pageSpecsReady(pageSpecs) ? 'success' : 'warning'">
            {{ t(pageSpecs.some(spec => spec.spec_stale) ? 'imageSpecs.freshness.stale' : pageSpecsReady(pageSpecs) ? 'imageSpecs.freshness.ready' : 'imageSpecs.freshness.incomplete') }}
          </el-tag>
        </header>
        <el-alert v-if="pageSpecs.some(spec => spec.spec_stale)" type="warning" :closable="false"
          :title="t('imageSpecs.freshness.staleHelp')">
          <p v-for="reason in staleReasonsForPage(pageSpecs)" :key="reason">{{ staleReasonText(reason) }}</p>
        </el-alert>
        <ReferenceImagePlan :plan="pageSpecs[0]?.spec.reference_plan" />
        <el-tabs class="spec-tabs">
          <el-tab-pane
            v-for="spec in pageSpecs"
            :key="spec.id"
            :label="t(`imageSpecs.promptTypes.${spec.prompt_type}`)"
          >
            <div class="spec-content">
              <div class="tags">
                <el-tag>{{ t(`imageSpecs.promptTypes.${spec.prompt_type}`) }}</el-tag>
                <el-tag v-if="spec.spec_stale" type="warning">{{ t('imageSpecs.freshness.stale') }}</el-tag>
                <el-tag>{{ t(`ux.promptLanguages.${spec.spec.prompt_language || 'original'}`) }}</el-tag>
                <el-tag v-if="spec.warnings.length" type="warning">
                  {{ t('imageSpecs.warningCount', { count: spec.warnings.length }) }}
                </el-tag>
              </div>
              <p>{{ spec.positive_prompt }}</p>
              <div class="spec-footer">
                <el-button link type="primary" :icon="View" @click="openDetail(spec)">{{ t('imageSpecs.detail') }}</el-button>
              </div>
            </div>
          </el-tab-pane>
        </el-tabs>
      </article>
      <el-empty v-if="filteredSpecsByPage.length === 0" class="panel spec-list__empty" :description="t('imageSpecs.empty')" />
    </section>

    <div
      v-show="activeSpecTab === 'results'"
      v-if="filteredSpecsByPage.length > specListPageSize"
      class="spec-pagination panel"
    >
      <el-pagination
        v-model:current-page="specListPage"
        v-model:page-size="specListPageSize"
        :total="filteredSpecsByPage.length"
        :page-sizes="[5, 10, 20]"
        layout="total, sizes, prev, pager, next, jumper"
        background
      />
    </div>

    <el-drawer v-model="detailVisible" size="min(860px, 94vw)" :title="t('imageSpecs.detail')">
      <template v-if="detailSpec">
        <el-alert v-if="detailSpec.spec_stale" type="warning" :closable="false" :title="t('imageSpecs.freshness.staleHelp')">
          <p v-for="reason in detailSpec.stale_reasons" :key="reason">{{ staleReasonText(reason) }}</p>
        </el-alert>
        <ReferenceImagePlan :plan="detailSpec.spec.reference_plan" />
        <el-alert
          v-for="warning in detailSpec.warnings"
          :key="warning.code"
          type="warning"
          :closable="false"
          :title="warning.message"
        />
        <h3>{{ t('imageSpecs.positivePrompt') }}</h3><pre>{{ detailSpec.positive_prompt }}</pre>
        <h3>{{ t('imageSpecs.negativePromptTitle') }}</h3><pre>{{ detailSpec.negative_prompt }}</pre>
        <el-collapse><el-collapse-item :title="`${t('ux.advancedSettings')} · JSON`" name="json"><pre>{{ JSON.stringify(detailSpec.spec, null, 2) }}</pre></el-collapse-item></el-collapse>
      </template>
    </el-drawer>

    <el-dialog v-model="presetDialogVisible" destroy-on-close :title="t('imageSpecs.presets.editorTitle')" width="min(760px, 94vw)">
      <el-form label-position="top">
        <div class="dialog-grid">
          <el-form-item :label="t('imageSpecs.presets.name')" required><el-input v-model="presetForm.name" /></el-form-item>
          <el-form-item :label="t('imageSpecs.presets.kind')" required>
            <el-select v-model="presetForm.kind">
              <el-option :label="t('imageSpecs.presets.kinds.shot_planner_system_prompt')" value="shot_planner_system_prompt" />
              <el-option :label="t('imageSpecs.presets.kinds.negative_prompt')" value="negative_prompt" />
            </el-select>
          </el-form-item>
        </div>
        <el-form-item :label="t('imageSpecs.presets.description')"><el-input v-model="presetForm.description" /></el-form-item>
        <el-form-item v-if="presetForm.kind === 'shot_planner_system_prompt'" :label="t('imageSpecs.presets.shotContent')" required>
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
        <el-checkbox v-model="presetForm.is_default">{{ t('imageSpecs.presets.setDefault') }}</el-checkbox>
      </el-form>
      <template #footer>
        <el-button @click="presetDialogVisible = false">{{ t('projects.cancel') }}</el-button>
        <el-button type="primary" :loading="presetSaving" :disabled="!canSavePreset" @click="savePreset">{{ t('projects.save') }}</el-button>
      </template>
    </el-dialog>

  </div>
</template>

<style scoped>
.image-spec-page { display: grid; grid-template-columns: minmax(0, 1fr); min-width: 0; gap: 18px; }
.page-header { display: flex; align-items: center; flex-direction: row; flex-wrap: wrap; gap: 10px; margin-bottom: 0; }
.workspace-context { display: grid; gap: 5px; margin-right: auto; min-width: 0; }
.workspace-context span, .reference-help { color: var(--c-ink-secondary); font-size: 13px; }
.context-task-select { width: min(230px, 100%); }
.advanced-settings { margin-top: 12px; }
.image-spec-tabs { margin-bottom: -2px; }
.panel { min-width: 0; overflow: hidden; border: 1px solid var(--c-border); border-radius: 8px; background: #fff; box-shadow: var(--shadow-sheet); }
.panel-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; padding: 20px 22px 16px; border-bottom: 1px solid var(--c-border); }
.panel-heading h2, .panel-heading p { margin: 0; }
.panel-heading { flex-wrap: wrap; }
.panel-heading h2 { font-size: 18px; line-height: 1.4; }
.spec-card > .panel-heading > span { color: var(--c-ink-muted); font-size: 13px; }
.panel-heading p { margin-top: 6px; color: var(--c-ink-secondary); }
.panel-body { padding: 20px 22px; }
.compilation-status__body { display: grid; gap: 12px; padding: 18px 22px 22px; }
.compilation-status__body p { margin: 0; color: var(--c-ink-secondary); }
.compile-runtime { display: grid; gap: 12px; padding: 18px 22px; border-color: var(--el-color-primary-light-7); background: var(--el-color-primary-light-9); }
.compile-runtime__heading { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
.compile-runtime__heading span { color: var(--c-ink-muted); font-variant-numeric: tabular-nums; }
.compile-runtime p { margin: 0; font-size: 13px; color: var(--c-ink-muted); line-height: 1.6; }
.control-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }
.secondary { margin-top: 2px; }
.controls-actions { display: flex; align-items: center; justify-content: flex-end; gap: 16px; margin-top: 18px; }
.compile-scope { color: var(--c-ink-secondary); font-size: 13px; }
.prompt-type-strip { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin-top: 18px; }
.prompt-type-card { display: grid; gap: 6px; padding: 14px; border: 1px solid #dce8f8; border-radius: 8px; background: #f7fbff; }
.prompt-type-card span { color: var(--c-ink-secondary); font-size: 12px; line-height: 1.5; }
.preset-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; padding: 18px 22px 22px; }
.preset-card { display: grid; gap: 10px; padding: 14px; border: 1px solid #e2eaf4; border-radius: 8px; }
.preset-card p { min-height: 38px; margin: 0; color: var(--c-ink-secondary); font-size: 13px; }
.preset-actions { display: flex; justify-content: flex-end; }
.spec-result-toolbar { display: flex; align-items: center; gap: 12px; padding: 12px 16px; }
.spec-result-toolbar :deep(.el-input) { width: min(320px, 100%); }
.spec-list { display: grid; gap: 16px; }
.spec-list__empty { padding: 36px 20px; }
.spec-pagination { display: flex; justify-content: flex-end; padding: 14px 18px; }
.spec-tabs { padding: 0 22px 18px; }
.spec-content { display: grid; gap: 12px; }
.spec-content p { max-height: 110px; overflow: auto; margin: 0; color: var(--c-ink-secondary); white-space: pre-wrap; }
.spec-footer { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.tags { display: flex; flex-wrap: wrap; gap: 8px; }
pre { overflow: auto; padding: 14px; border-radius: 8px; background: #071426; color: #d8e7ff; white-space: pre-wrap; }
.dialog-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
@media (max-width: 1100px) { .control-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 720px) {
  .control-grid, .prompt-type-strip, .dialog-grid { grid-template-columns: 1fr; }
  .page-header { align-items: stretch; }
  .page-header :deep(.el-button) { margin-left: 0; }
  .context-task-select { flex: 1 1 100%; width: 100%; }
  .controls-actions, .spec-result-toolbar { align-items: stretch; flex-direction: column; }
  .spec-result-toolbar :deep(.el-input) { width: 100%; }
  .spec-pagination { overflow-x: auto; justify-content: flex-start; }
}
</style>
