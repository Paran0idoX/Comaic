<script setup lang="ts">
import { Delete, EditPen, Plus, VideoPause } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox, type SelectInstance } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter, type LocationQueryRaw, type RouteLocationRaw } from 'vue-router'

import { ApiError, apiErrorMessage } from '@/api/errors'
import { listDrawingImpact, type DrawingImpact } from '@/api/imageSpecs'
import type { BackgroundJob, JobStatus } from '@/api/jobs'
import {
  listOutlineVersions,
  listProjectCharacters,
  type OutlineVersion,
  type ProjectCharacter,
} from '@/api/outline'
import {
  approvePageScriptManual,
  clearPageScript,
  confirmScriptPlan,
  createProjectScript,
  deleteScript,
  generateScriptPlan,
  listProjectScripts,
  listScriptCharacters,
  listScriptPages,
  listScriptScenes,
  listScriptSections,
  reviewScriptPages,
  saveScriptPlan,
  unlockScriptPlan,
  updatePageScript,
  updateScript,
  writeScriptPages,
  type ComicScript,
  type CreateComicScriptPayload,
  type SaveScriptPlanPayload,
  type SceneConditions,
  type ScriptPage,
  type ScriptSection,
  type ScriptSectionCharacter,
  type ScriptSectionSceneItem,
  type UpdateComicScriptPayload,
} from '@/api/scripts'
import { listLLMConfigs, type AIOutputLanguageOverride } from '@/api/settings'
import {
  createStoryScene as createProjectScene,
  listStoryScenes as listProjectScenes,
  type ProjectScene,
  type ProjectSceneCreatePayload,
} from '@/api/visualSettings'
import JobInlineBanner from '@/components/jobs/JobInlineBanner.vue'
import ProjectManagerDialog from '@/components/layout/ProjectManagerDialog.vue'
import { isActiveLlmConfigReady } from '@/components/outline/outlineUi'
import ScriptCreateDialog from '@/components/scripts/ScriptCreateDialog.vue'
import ScriptPageEditorDrawer from '@/components/scripts/ScriptPageEditorDrawer.vue'
import ScriptPlanStep from '@/components/scripts/ScriptPlanStep.vue'
import ScriptWritingStep from '@/components/scripts/ScriptWritingStep.vue'
import {
  buildScriptStageItems,
  extractScriptActiveJobConflict,
  formatFolioList,
  isPageDownstreamAffected,
  normalizeDialogueForEditor,
  parsePositiveQueryInt,
  parseScriptStatusFilter,
  parseScriptStep,
  parseSearchQuery,
  type ActiveJobConflictInfo,
  type ScriptEditorFormState,
  type ScriptPageStatusFilter,
  type ScriptWorkspaceStep,
} from '@/components/scripts/scriptUi'
import EmptyGuidance from '@/components/workspace/EmptyGuidance.vue'
import StageStatusStrip from '@/components/workspace/StageStatusStrip.vue'
import WorkspaceContextBar from '@/components/workspace/WorkspaceContextBar.vue'
import { useJob } from '@/composables/useJob'
import {
  createScriptPlanningRunState,
  reduceScriptPlanningEvent,
  type ScriptPlanningRunState,
} from '@/runs/scriptPlanning'
import {
  createScriptWritingRunState,
  mergeScriptPages,
  mergeScriptSections,
  reduceScriptWritingEvent,
  type ScriptWritingRunState,
} from '@/runs/scriptWriting'
import { useActivityCenterStore } from '@/stores/activityCenter'
import { useJobsStore } from '@/stores/jobs'
import { useProjectContextStore } from '@/stores/projectContext'
import { normalizeActivityStatus, positiveId } from '@/utils/workspaceActivity'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const projectContext = useProjectContextStore()
const jobsStore = useJobsStore()
const activityCenter = useActivityCenterStore()
const { selectedProjectId, loadingProjects } = storeToRefs(projectContext)

const loading = ref(false)
const llmConfigMissing = ref(false)
const projectManagerVisible = ref(false)
const scriptDialogVisible = ref(false)
const editingScriptMeta = ref<ComicScript | null>(null)
const savingScriptMeta = ref(false)
const savingPlan = ref(false)
const confirmingPlan = ref(false)
const unlockingPlan = ref(false)
const creatingScene = ref(false)
const pausingJob = ref(false)
const approvingPageId = ref<number | null>(null)
const outputLanguage = ref<AIOutputLanguageOverride>(null)

const activeStep = ref<ScriptWorkspaceStep>(parseScriptStep(route.query.tab))
const statusFilter = ref<ScriptPageStatusFilter>(parseScriptStatusFilter(route.query.status))
const sectionFilter = ref<number | null>(parsePositiveQueryInt(route.query.section_id))
const searchQuery = ref<string>(parseSearchQuery(route.query.q))

const outlineVersions = ref<OutlineVersion[]>([])
const projectCharacters = ref<ProjectCharacter[]>([])
const projectScenes = ref<ProjectScene[]>([])
const scripts = ref<ComicScript[]>([])
const selectedScriptId = ref<number | null>(null)
const sections = ref<ScriptSection[]>([])
const pages = ref<ScriptPage[]>([])
const scriptScenes = ref<ScriptSectionSceneItem[]>([])
const scriptCharacters = ref<ScriptSectionCharacter[]>([])
const imageSpecs = ref<DrawingImpact[]>([])

// 子组件与页签焦点引用
const planStepRef = ref<InstanceType<typeof ScriptPlanStep> | null>(null)
const planTabRef = ref<HTMLButtonElement | null>(null)
const writeTabRef = ref<HTMLButtonElement | null>(null)

// 横幅关闭与 409 占用任务冲突状态
const dismissedBannerKey = ref<string | null>(null)
const blockingJobConflict = ref<ActiveJobConflictInfo | null>(null)
const pausingConflictJob = ref(false)

// 编辑抽屉
const editorDrawerVisible = ref(false)
const editorPage = ref<ScriptPage | null>(null)
const savingPage = ref(false)

const emptyConditions = (): SceneConditions => ({
  time_of_day: '',
  weather: '',
  lighting: '',
  atmosphere: '',
})

const editorForm = reactive<ScriptEditorFormState>({
  scene_id: null,
  section_character_ids: [],
  scene_conditions: emptyConditions(),
  visual_description: '',
  composition: '',
  temporary_state: '',
  dialogue: '',
})

let projectLoadToken = 0
let scriptLoadToken = 0

const currentScript = computed(
  () => scripts.value.find((item) => item.id === selectedScriptId.value) ?? null,
)
const confirmedOutlines = computed(() =>
  outlineVersions.value.filter((item) => Boolean(item.confirmed_at)),
)
const activeConfirmedOutline = computed(() => confirmedOutlines.value[0] ?? null)

const outlineTo = computed<RouteLocationRaw>(() => ({
  path: '/outline',
  query:
    selectedProjectId.value !== null ? { project_id: String(selectedProjectId.value) } : undefined,
}))

const formatScriptOptionLabel = (item: ComicScript): string => {
  const parts: string[] = [item.title]
  if (item.outline_version_no !== null && item.outline_version_no !== undefined) {
    parts.push(t('scripts.config.outlineLabelShort', { versionNo: item.outline_version_no }))
  }
  parts.push(t(`scripts.plan.status.${item.plan_status}`))
  parts.push(`${item.passed_page_count ?? 0}/${item.total_pages}P`)
  return parts.join(' · ')
}

const planningJob = useJob<ScriptPlanningRunState>('comic_script', selectedScriptId, {
  kind: 'script_planning',
  reducer: reduceScriptPlanningEvent,
  initialState: () => createScriptPlanningRunState(selectedScriptId.value, selectedProjectId.value),
  autoDiscover: true,
  discoverActiveOnly: true,
  enabled: () => selectedScriptId.value !== null,
  onDone: async (job) => {
    if (job.target_id !== selectedScriptId.value) return
    dismissedBannerKey.value = null
    if (job.status === 'succeeded') {
      await Promise.all([
        refreshProjectScenes(),
        loadScriptDetails(job.target_id),
        refreshProjectScriptsList(),
      ])
      ElMessage.success(t('scripts.plan.generateSuccess'))
    } else if (job.status === 'failed' || (job.status === 'suspended' && job.error_code)) {
      ElMessage.error(
        apiErrorMessage(
          new ApiError('', {
            code: job.error_code ?? undefined,
            payload: { code: job.error_code, params: job.error_params },
          }),
          t,
          t('scripts.plan.generateError'),
        ),
      )
    }
  },
})

const writingJob = useJob<ScriptWritingRunState>('comic_script', selectedScriptId, {
  kind: ['script_writing', 'script_review'],
  reducer: reduceScriptWritingEvent,
  initialState: () => createScriptWritingRunState(currentScript.value),
  autoDiscover: true,
  discoverActiveOnly: true,
  enabled: () => selectedScriptId.value !== null,
  onDone: async (job) => {
    if (job.target_id !== selectedScriptId.value) return
    dismissedBannerKey.value = null
    await loadScriptDetails(job.target_id)
    await refreshProjectScriptsList()
    if (job.status === 'succeeded') {
      ElMessage.success(
        job.kind === 'script_review'
          ? t('scripts.messages.reviewDone')
          : t('scripts.write.writeDone'),
      )
    } else if (job.status === 'failed' || (job.status === 'suspended' && job.error_code)) {
      ElMessage.error(
        apiErrorMessage(
          new ApiError('', {
            code: job.error_code ?? undefined,
            payload: { code: job.error_code, params: job.error_params },
          }),
          t,
          t('scripts.messages.generationFailed'),
        ),
      )
    }
  },
})

const planningActive = computed(() => planningJob.isActive.value)
const writingActive = computed(() => writingJob.isActive.value)
const anyJobActive = computed(() => planningActive.value || writingActive.value)

// 引用等值防火墙：phase/review 等未改写页内容的事件不会更换 pagesById 引用，从而跳过整表合并与列表重算。
const liveSectionsById = computed(() => writingJob.state.value.sectionsById)
const livePagesById = computed(() => writingJob.state.value.pagesById)

const mergedSections = computed(() =>
  writingActive.value
    ? mergeScriptSections(sections.value, liveSectionsById.value, selectedScriptId.value)
    : sections.value,
)
const mergedPages = computed(() =>
  writingActive.value
    ? mergeScriptPages(
        pages.value,
        livePagesById.value,
        selectedProjectId.value,
        selectedScriptId.value,
      )
    : pages.value,
)

const writtenPageCount = computed(
  () => mergedPages.value.filter((page) => page.visual_description?.trim()).length,
)
const passedPageCount = computed(
  () => mergedPages.value.filter((p) => p.script_review_status === 'passed').length,
)
const failedPageCount = computed(
  () => mergedPages.value.filter((p) => p.script_review_status === 'failed').length,
)
const outdatedPageCount = computed(() => mergedPages.value.filter((p) => p.plan_outdated).length)
const staleDownstreamPageNos = computed(() => {
  const reviewed = new Set(
    mergedPages.value
      .filter((p) => p.script_review_status === 'passed' && !p.plan_outdated)
      .map((p) => p.id),
  )
  return [
    ...new Set(
      imageSpecs.value
        .filter((spec) => spec.spec_stale && reviewed.has(spec.page_id))
        .map((spec) => spec.page_no),
    ),
  ]
})

const visualSettingsTo = computed<RouteLocationRaw>(() => ({
  path: '/visual-settings',
  query: {
    ...(selectedProjectId.value !== null ? { project_id: String(selectedProjectId.value) } : {}),
    ...(selectedScriptId.value !== null ? { script_id: String(selectedScriptId.value) } : {}),
  },
}))

const imageSpecsTo = computed<RouteLocationRaw | null>(() => {
  if (selectedProjectId.value === null || selectedScriptId.value === null) return null
  return {
    path: '/image-specs',
    query: {
      project_id: String(selectedProjectId.value),
      script_id: String(selectedScriptId.value),
    },
  }
})

const nextWorkspaceTo = computed<RouteLocationRaw | null>(() => {
  if (!currentScript.value || currentScript.value.plan_status !== 'confirmed') return null
  return visualSettingsTo.value
})

const stageItems = computed(() =>
  buildScriptStageItems({
    projectId: selectedProjectId.value,
    activeStep: activeStep.value,
    hasConfirmedOutline: Boolean(activeConfirmedOutline.value),
    outlineVersionNo: activeConfirmedOutline.value?.version_no ?? null,
    hasScript: Boolean(currentScript.value),
    planStatus: currentScript.value?.plan_status ?? null,
    totalPages: currentScript.value?.total_pages ?? 0,
    passedPages: passedPageCount.value,
    failedPages: failedPageCount.value,
    outdatedPages: outdatedPageCount.value,
    staleDownstreamPageNos: staleDownstreamPageNos.value,
    recompileTo: imageSpecsTo.value,
    onCreateScript: () => openCreateScriptDialog(),
    onGoPlan: () => setStep('plan'),
    onGoWrite: () => setStep('write'),
    t,
  }),
)

const bannerKeyFor = (
  kind: 'plan' | 'write',
  job: BackgroundJob | null,
  status: JobStatus | null,
) => `${kind}:${job?.id ?? 0}:${status ?? ''}`

const activeJobBanner = computed<{
  key: string
  job: BackgroundJob | null
  status: JobStatus | null
  title: string
  percentage: number | null
  kind: 'plan' | 'write'
} | null>(() => {
  const planJob = planningJob.job.value
  const planStatus = planningJob.status.value
  if (planningActive.value || planJob?.status === 'failed' || planJob?.status === 'suspended') {
    const key = bannerKeyFor('plan', planJob, planStatus)
    if (!planningActive.value && dismissedBannerKey.value === key) return null
    const title =
      planStatus === 'suspended'
        ? t('scripts.plan.suspendedBannerTitle')
        : planStatus === 'failed'
          ? t('scripts.plan.failedBannerTitle')
          : t('scripts.plan.bannerTitle')
    return {
      key,
      job: planJob,
      status: planStatus,
      title,
      percentage: null,
      kind: 'plan',
    }
  }

  const writeJob = writingJob.job.value
  const writeStatus = writingJob.status.value
  if (writingActive.value || writeJob?.status === 'failed' || writeJob?.status === 'suspended') {
    const key = bannerKeyFor('write', writeJob, writeStatus)
    if (!writingActive.value && dismissedBannerKey.value === key) return null
    const isReview = writeJob?.kind === 'script_review'
    const title =
      writeStatus === 'suspended'
        ? isReview
          ? t('scripts.write.reviewSuspendedBannerTitle')
          : t('scripts.write.suspendedBannerTitle')
        : writeStatus === 'failed'
          ? isReview
            ? t('scripts.write.reviewFailedBannerTitle')
            : t('scripts.write.failedBannerTitle')
          : isReview
            ? t('scripts.write.reviewBannerTitle')
            : t('scripts.write.bannerTitle')
    return {
      key,
      job: writeJob,
      status: writeStatus,
      title,
      percentage: writingJob.state.value.percentage,
      kind: 'write',
    }
  }
  return null
})

const handleDismissBanner = () => {
  if (activeJobBanner.value) {
    dismissedBannerKey.value = activeJobBanner.value.key
  }
}

const applyStep = (step: ScriptWorkspaceStep) => {
  activeStep.value = step
  const nextQuery: LocationQueryRaw = { ...route.query, tab: step }
  if (route.query.tab !== step) {
    void router.replace({ query: nextQuery })
  }
}

const setStep = (step: ScriptWorkspaceStep) => {
  if (step === activeStep.value) return
  if (activeStep.value === 'plan' && planStepRef.value?.isDirty) {
    void planStepRef.value.confirmDiscard().then((ok) => {
      if (!ok) return
      applyStep(step)
    })
    return
  }
  applyStep(step)
}

const handleStepTabKeydown = (event: KeyboardEvent) => {
  const key = event.key
  if (key !== 'ArrowLeft' && key !== 'ArrowRight' && key !== 'Home' && key !== 'End') return
  event.preventDefault()
  const targetStep: ScriptWorkspaceStep =
    key === 'Home'
      ? 'plan'
      : key === 'End'
        ? 'write'
        : activeStep.value === 'plan'
          ? 'write'
          : 'plan'
  setStep(targetStep)
  if (targetStep === 'plan') {
    planTabRef.value?.focus()
  } else {
    writeTabRef.value?.focus()
  }
}

const syncFilterQuery = () => {
  const nextQuery: LocationQueryRaw = { ...route.query }
  if (statusFilter.value !== 'all') {
    nextQuery.status = statusFilter.value
  } else {
    delete nextQuery.status
  }
  if (sectionFilter.value !== null) {
    nextQuery.section_id = String(sectionFilter.value)
  } else {
    delete nextQuery.section_id
  }
  const trimmedSearch = searchQuery.value.trim()
  if (trimmedSearch) {
    nextQuery.q = trimmedSearch
  } else {
    delete nextQuery.q
  }
  const sameStatus = (route.query.status ?? undefined) === (nextQuery.status ?? undefined)
  const sameSection = (route.query.section_id ?? undefined) === (nextQuery.section_id ?? undefined)
  const sameQ = (route.query.q ?? undefined) === (nextQuery.q ?? undefined)
  if (!sameStatus || !sameSection || !sameQ) {
    void router.replace({ query: nextQuery })
  }
}

watch([statusFilter, sectionFilter, searchQuery], () => {
  syncFilterQuery()
})

const syncScriptQuery = (scriptId: number | null, stepOverride?: ScriptWorkspaceStep) => {
  const nextQuery: LocationQueryRaw = { ...route.query }
  if (selectedProjectId.value !== null) {
    nextQuery.project_id = String(selectedProjectId.value)
  }
  if (scriptId !== null) {
    nextQuery.script_id = String(scriptId)
    projectContext.setLastScriptId(selectedProjectId.value, scriptId)
  } else {
    delete nextQuery.script_id
  }
  if (stepOverride) {
    nextQuery.tab = stepOverride
  }
  void router.replace({ query: nextQuery })
}

const handleScriptApiError = (error: unknown, fallback: string) => {
  ElMessage.error(apiErrorMessage(error, t, fallback))
  const conflict = extractScriptActiveJobConflict(error)
  if (conflict) {
    blockingJobConflict.value = conflict
    void jobsStore.refreshJob?.(conflict.jobId).catch(() => undefined)
  }
}

const handleSuspendConflictJob = async () => {
  const conflict = blockingJobConflict.value
  if (!conflict || pausingConflictJob.value) return
  pausingConflictJob.value = true
  try {
    await jobsStore.suspend(conflict.jobId)
    blockingJobConflict.value = null
    ElMessage.info(t('scripts.banner.conflictSuspended'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('jobs.messages.suspendFailed')))
  } finally {
    pausingConflictJob.value = false
  }
}

const checkLlmConfig = async () => {
  try {
    const result = await listLLMConfigs()
    llmConfigMissing.value = !isActiveLlmConfigReady(result)
  } catch {
    llmConfigMissing.value = false
  }
}

const refreshProjectScriptsList = async () => {
  const projectId = selectedProjectId.value
  if (projectId === null) return
  scripts.value = await listProjectScripts(projectId)
}

const refreshProjectScenes = async () => {
  const projectId = selectedProjectId.value
  if (projectId === null) return
  const scenes = await listProjectScenes(projectId, { includeArchived: true })
  if (projectId === selectedProjectId.value) {
    projectScenes.value = scenes
  }
}

const loadScriptDetails = async (scriptId: number) => {
  const token = ++scriptLoadToken
  try {
    const [secItems, pageItems, sceneItems, charItems, specItems] = await Promise.all([
      listScriptSections(scriptId),
      listScriptPages(scriptId),
      listScriptScenes(scriptId),
      listScriptCharacters(scriptId),
      listDrawingImpact(scriptId),
    ])
    if (token !== scriptLoadToken || scriptId !== selectedScriptId.value) return
    sections.value = secItems
    pages.value = pageItems
    scriptScenes.value = sceneItems
    scriptCharacters.value = charItems
    imageSpecs.value = specItems
  } catch (error) {
    if (token === scriptLoadToken) {
      ElMessage.error(apiErrorMessage(error, t, t('scripts.messages.loadError')))
    }
  }
}

const loadProjectData = async () => {
  const projectId = selectedProjectId.value
  const token = ++projectLoadToken
  blockingJobConflict.value = null
  if (projectId === null) {
    outlineVersions.value = []
    projectCharacters.value = []
    projectScenes.value = []
    scripts.value = []
    selectedScriptId.value = null
    sections.value = []
    pages.value = []
    return
  }

  loading.value = true
  try {
    const [versions, chars, pScenes, projectScripts] = await Promise.all([
      listOutlineVersions(projectId),
      listProjectCharacters(projectId, { includeArchived: true }),
      listProjectScenes(projectId, { includeArchived: true }),
      listProjectScripts(projectId),
    ])
    if (token !== projectLoadToken || projectId !== selectedProjectId.value) return
    outlineVersions.value = versions
    projectCharacters.value = chars
    projectScenes.value = pScenes
    scripts.value = projectScripts

    const routeScriptId = positiveId(route.query.script_id)
    const rememberedScriptId = projectContext.getLastScriptId(projectId)
    const targetId =
      projectScripts.find((s) => s.id === routeScriptId)?.id ??
      projectScripts.find((s) => s.id === rememberedScriptId)?.id ??
      projectScripts[0]?.id ??
      null
    selectedScriptId.value = targetId
    if (targetId !== null) {
      syncScriptQuery(targetId)
      await loadScriptDetails(targetId)
    } else {
      sections.value = []
      pages.value = []
    }
  } catch (error) {
    if (token === projectLoadToken) {
      ElMessage.error(apiErrorMessage(error, t, t('scripts.messages.loadError')))
    }
  } finally {
    if (token === projectLoadToken) loading.value = false
  }
}

const handleSelectScript = async (scriptId: number) => {
  if (scriptId === selectedScriptId.value) return
  if (activeStep.value === 'plan' && planStepRef.value?.isDirty) {
    const confirmed = await planStepRef.value.confirmDiscard()
    if (!confirmed) return
  }
  blockingJobConflict.value = null
  dismissedBannerKey.value = null
  selectedScriptId.value = scriptId
  syncScriptQuery(scriptId)
  await loadScriptDetails(scriptId)
}

const openCreateScriptDialog = () => {
  editingScriptMeta.value = null
  scriptDialogVisible.value = true
}

const openEditScriptDialog = (target?: ComicScript | null) => {
  const script = target ?? currentScript.value
  if (!script) return
  editingScriptMeta.value = script
  scriptDialogVisible.value = true
}

const handleCreateScript = async (payload: CreateComicScriptPayload) => {
  const projectId = selectedProjectId.value
  if (projectId === null || savingScriptMeta.value) return
  savingScriptMeta.value = true
  try {
    const created = await createProjectScript(projectId, payload)
    scriptDialogVisible.value = false
    await refreshProjectScriptsList()
    selectedScriptId.value = created.id
    syncScriptQuery(created.id, 'plan')
    activeStep.value = 'plan'
    await loadScriptDetails(created.id)
    ElMessage.success(t('scripts.dialog.createSuccess'))
  } catch (error) {
    handleScriptApiError(error, t('scripts.dialog.saveError'))
  } finally {
    savingScriptMeta.value = false
  }
}

const handleUpdateScriptMeta = async (scriptId: number, payload: UpdateComicScriptPayload) => {
  if (savingScriptMeta.value) return
  savingScriptMeta.value = true
  try {
    await updateScript(scriptId, payload)
    scriptDialogVisible.value = false
    await refreshProjectScriptsList()
    ElMessage.success(t('scripts.dialog.updateSuccess'))
  } catch (error) {
    handleScriptApiError(error, t('scripts.dialog.saveError'))
  } finally {
    savingScriptMeta.value = false
  }
}

const handleDeleteScript = async (target?: ComicScript | null) => {
  const script = target ?? currentScript.value
  if (!script || anyJobActive.value) return
  const writtenCount = Math.max(
    script.ready_page_count ?? 0,
    pages.value.filter((p) => p.script_id === script.id && Boolean(p.visual_description)).length,
  )
  const imageCount = script.generated_image_count ?? 0
  const selectedImageCount = script.selected_image_count ?? 0
  try {
    await ElMessageBox.confirm(
      t('scripts.dialog.deleteConfirm', {
        title: script.title,
        written: writtenCount,
        images: imageCount,
        selected: selectedImageCount,
      }),
      t('scripts.dialog.deleteTitle'),
      { type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await deleteScript(script.id)
    activityCenter.removeScriptActivities(script.id)
    blockingJobConflict.value = null
    ElMessage.success(t('scripts.dialog.deleteSuccess'))
    await loadProjectData()
  } catch (error) {
    handleScriptApiError(error, t('scripts.dialog.deleteError'))
  }
}

// Step 1 Actions
const handleGeneratePlan = async (requirement: string) => {
  const script = currentScript.value
  if (!script || anyJobActive.value) return
  try {
    const { job, script: updated } = await generateScriptPlan(script.id, {
      user_requirement: requirement.trim() || null,
      output_language: outputLanguage.value,
    })
    blockingJobConflict.value = null
    dismissedBannerKey.value = null
    scripts.value = scripts.value.map((item) => (item.id === updated.id ? updated : item))
    jobsStore.upsertJob(job)
    activityCenter.upsertActivity({
      id: `script-plan-${script.id}`,
      kind: 'scriptPlan',
      label: updated.title,
      status: normalizeActivityStatus(job.status),
      progress: null,
      route: `/scripts?project_id=${script.project_id}&script_id=${script.id}&tab=plan`,
      projectId: script.project_id,
      scriptId: script.id,
      jobId: job.id,
    })
    planningJob.attach(job)
    ElMessage.info(t('scripts.plan.generateStarted'))
  } catch (error) {
    handleScriptApiError(error, t('scripts.plan.generateError'))
  }
}

const handleSavePlan = async (
  payload: SaveScriptPlanPayload,
  options?: { onDone?: (ok: boolean) => void },
): Promise<boolean> => {
  const script = currentScript.value
  if (!script || savingPlan.value) {
    options?.onDone?.(false)
    return false
  }
  savingPlan.value = true
  try {
    const result = await saveScriptPlan(script.id, payload)
    blockingJobConflict.value = null
    scripts.value = scripts.value.map((item) =>
      item.id === result.script.id ? result.script : item,
    )
    sections.value = result.sections
    options?.onDone?.(true)
    await loadScriptDetails(script.id)
    const outdatedCount = result.impact_summary?.outdated_page_nos?.length ?? 0
    if (outdatedCount > 0) {
      ElMessage.warning(t('scripts.plan.saveSuccessWithImpact', { outdated: outdatedCount }))
    } else {
      ElMessage.success(t('scripts.plan.saveSuccess'))
    }
    return true
  } catch (error) {
    options?.onDone?.(false)
    handleScriptApiError(error, t('scripts.plan.saveError'))
    return false
  } finally {
    savingPlan.value = false
  }
}

const handleConfirmPlan = async () => {
  const script = currentScript.value
  if (!script || confirmingPlan.value) return
  confirmingPlan.value = true
  try {
    const result = await confirmScriptPlan(script.id)
    blockingJobConflict.value = null
    scripts.value = scripts.value.map((item) =>
      item.id === result.script.id ? result.script : item,
    )
    await loadScriptDetails(script.id)
    ElMessage.success(
      t('scripts.plan.confirmSuccess', {
        created: result.created_outfits,
        reused: result.reused_outfits,
      }),
    )
  } catch (error) {
    handleScriptApiError(error, t('scripts.plan.confirmError'))
  } finally {
    confirmingPlan.value = false
  }
}

const handleUnlockPlan = async () => {
  const script = currentScript.value
  if (!script || unlockingPlan.value) return
  unlockingPlan.value = true
  try {
    const updated = await unlockScriptPlan(script.id)
    blockingJobConflict.value = null
    scripts.value = scripts.value.map((item) => (item.id === updated.id ? updated : item))
    ElMessage.info(t('scripts.plan.unlockSuccess'))
  } catch (error) {
    handleScriptApiError(error, t('scripts.plan.unlockError'))
  } finally {
    unlockingPlan.value = false
  }
}

const handleQuickCreateScene = async (
  payload: ProjectSceneCreatePayload,
  onDone?: (created: ProjectScene | null) => void,
) => {
  const projectId = selectedProjectId.value
  if (projectId === null || creatingScene.value) {
    onDone?.(null)
    return
  }
  creatingScene.value = true
  try {
    const created = await createProjectScene(projectId, payload)
    projectScenes.value = [...projectScenes.value, created]
    onDone?.(created)
    ElMessage.success(t('visualSettings.scenes.createSuccess'))
  } catch (error) {
    onDone?.(null)
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.scenes.saveError')))
  } finally {
    creatingScene.value = false
  }
}

// Step 2 Actions
const attachWritingJob = (job: BackgroundJob, script: ComicScript) => {
  blockingJobConflict.value = null
  dismissedBannerKey.value = null
  scripts.value = scripts.value.map((item) => (item.id === script.id ? script : item))
  jobsStore.upsertJob(job)
  activityCenter.upsertActivity({
    id: `script-write-${script.id}`,
    kind: 'scriptWrite',
    label: script.title,
    status: normalizeActivityStatus(job.status),
    progress: 0,
    route: `/scripts?project_id=${script.project_id}&script_id=${script.id}&tab=write`,
    projectId: script.project_id,
    scriptId: script.id,
    jobId: job.id,
  })
  writingJob.attach(job)
}

const notifySkippedManualPages = (skipped?: number[]) => {
  if (skipped && skipped.length > 0) {
    ElMessage.warning(t('scripts.write.skippedManualNotice', { pages: formatFolioList(skipped) }))
  }
}

type LastWriteScope =
  | { mode: 'all' }
  | { mode: 'outdated' }
  | { mode: 'sections'; sectionIds: number[] }
  | { mode: 'page'; pageNo: number }

const lastWriteScope = ref<LastWriteScope | null>(null)

const handleWriteAll = async (overwritePassed: boolean) => {
  const script = currentScript.value
  if (!script || anyJobActive.value) return
  lastWriteScope.value = { mode: 'all' }
  try {
    const {
      job,
      script: updated,
      skipped_manual_page_nos,
    } = await writeScriptPages(script.id, {
      overwrite_passed: overwritePassed,
      output_language: outputLanguage.value,
    })
    attachWritingJob(job, updated)
    ElMessage.info(t('scripts.write.started'))
    notifySkippedManualPages(skipped_manual_page_nos)
  } catch (error) {
    handleScriptApiError(error, t('scripts.messages.generationFailed'))
  }
}

const handleWriteOutdated = async () => {
  const script = currentScript.value
  if (!script || anyJobActive.value) return
  lastWriteScope.value = { mode: 'outdated' }
  try {
    const {
      job,
      script: updated,
      skipped_manual_page_nos,
    } = await writeScriptPages(script.id, {
      outdated_only: true,
      output_language: outputLanguage.value,
    })
    attachWritingJob(job, updated)
    ElMessage.info(t('scripts.write.started'))
    notifySkippedManualPages(skipped_manual_page_nos)
  } catch (error) {
    handleScriptApiError(error, t('scripts.messages.generationFailed'))
  }
}

const handleWriteSections = async (sectionIds: number[], overwritePassed: boolean) => {
  const script = currentScript.value
  if (!script || anyJobActive.value || sectionIds.length === 0) return
  lastWriteScope.value = { mode: 'sections', sectionIds: [...sectionIds] }
  try {
    const {
      job,
      script: updated,
      skipped_manual_page_nos,
    } = await writeScriptPages(script.id, {
      section_ids: sectionIds,
      overwrite_passed: overwritePassed,
      output_language: outputLanguage.value,
    })
    attachWritingJob(job, updated)
    ElMessage.info(t('scripts.write.started'))
    notifySkippedManualPages(skipped_manual_page_nos)
  } catch (error) {
    handleScriptApiError(error, t('scripts.messages.generationFailed'))
  }
}

const handleWriteSinglePage = async (pageNo: number) => {
  const script = currentScript.value
  if (!script || anyJobActive.value) return
  lastWriteScope.value = { mode: 'page', pageNo }
  try {
    const {
      job,
      script: updated,
      skipped_manual_page_nos,
    } = await writeScriptPages(script.id, {
      page_nos: [pageNo],
      overwrite_passed: true,
      output_language: outputLanguage.value,
    })
    attachWritingJob(job, updated)
    ElMessage.info(t('scripts.write.started'))
    notifySkippedManualPages(skipped_manual_page_nos)
  } catch (error) {
    handleScriptApiError(error, t('scripts.messages.generationFailed'))
  }
}

const handleReviewPages = async (pageNos?: number[]) => {
  const script = currentScript.value
  if (!script || anyJobActive.value) return
  try {
    const targets = pages.value.filter((p) =>
      pageNos
        ? pageNos.includes(p.page_no)
        : p.visual_description?.trim() && p.script_review_status !== 'passed',
    )
    if (!targets.length || (pageNos && targets.length !== new Set(pageNos).size)) return
    const { job, script: updated } = await reviewScriptPages(script.id, {
      expected_pages: Object.fromEntries(
        targets.map((p) => [p.page_no, { page_id: p.id, plan_version: p.plan_version }]),
      ),
      output_language: outputLanguage.value,
    })
    attachWritingJob(job, updated)
    ElMessage.info(t('scripts.messages.reviewStarted'))
  } catch (error) {
    handleScriptApiError(error, t('scripts.messages.reviewFailed'))
  }
}

const handleApproveManualPage = async (page: ScriptPage) => {
  if (anyJobActive.value || approvingPageId.value !== null) return
  approvingPageId.value = page.id
  try {
    await approvePageScriptManual(page.id)
    blockingJobConflict.value = null
    if (selectedScriptId.value !== null) {
      await Promise.all([loadScriptDetails(selectedScriptId.value), refreshProjectScriptsList()])
    }
    ElMessage.success(t('scripts.actions.approveManualSuccess', { pageNo: page.page_no }))
  } catch (error) {
    handleScriptApiError(error, t('scripts.actions.approveManualError'))
  } finally {
    approvingPageId.value = null
  }
}

const handleResumeFromBanner = () => {
  if (!activeJobBanner.value) return
  if (activeJobBanner.value.kind === 'plan') {
    void handleGeneratePlan(currentScript.value?.user_requirement ?? '')
  } else if (activeJobBanner.value.job?.kind === 'script_review') {
    void handleReviewPages()
  } else {
    // 暂停单段或指定页写作后点“继续”，严格沿用上次写作范围，避免意外扩散到全本 100 页。
    const scope = lastWriteScope.value
    if (scope?.mode === 'sections' && scope.sectionIds.length > 0) {
      void handleWriteSections(scope.sectionIds, false)
    } else if (scope?.mode === 'page') {
      void handleWriteSinglePage(scope.pageNo)
    } else if (scope?.mode === 'outdated') {
      void handleWriteOutdated()
    } else {
      void handleWriteAll(false)
    }
  }
}

const handlePauseActiveJob = async () => {
  if (pausingJob.value || !activeJobBanner.value) return
  pausingJob.value = true
  try {
    if (activeJobBanner.value.kind === 'plan') {
      await planningJob.suspend()
    } else {
      await writingJob.suspend()
    }
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('jobs.messages.suspendFailed')))
  } finally {
    pausingJob.value = false
  }
}

// Page Detail / Editor
const sectionScenesForPage = (page: ScriptPage | null): ScriptSectionSceneItem[] => {
  if (!page) return scriptScenes.value
  const sec = mergedSections.value.find((s) => s.id === page.section_id)
  return sec && sec.scenes.length > 0 ? sec.scenes : scriptScenes.value
}

const sectionCharactersForPage = (page: ScriptPage | null): ScriptSectionCharacter[] => {
  if (!page) return scriptCharacters.value
  const sec = mergedSections.value.find((s) => s.id === page.section_id)
  return sec ? sec.characters : scriptCharacters.value
}

const openEditPage = (page: ScriptPage) => {
  editorPage.value = page
  editorForm.scene_id = page.scene_id ?? page.planned_scene_id
  editorForm.section_character_ids = page.character_bindings.map((b) => b.id)
  editorForm.scene_conditions = {
    time_of_day: page.scene_conditions?.time_of_day ?? '',
    weather: page.scene_conditions?.weather ?? '',
    lighting: page.scene_conditions?.lighting ?? '',
    atmosphere: page.scene_conditions?.atmosphere ?? '',
  }
  editorForm.visual_description = page.visual_description ?? ''
  editorForm.composition = page.composition ?? ''
  editorForm.temporary_state = page.temporary_state ?? ''
  editorForm.dialogue = normalizeDialogueForEditor(page.dialogue)
  editorDrawerVisible.value = true
}

const canSavePageEditor = computed(
  () =>
    editorForm.scene_id !== null &&
    editorForm.visual_description.trim().length > 0 &&
    editorForm.composition.trim().length > 0,
)

const handleSavePageScript = async (mode: 'save' | 'approve' | 'review' = 'save') => {
  const page = editorPage.value
  if (!page || !canSavePageEditor.value || savingPage.value || anyJobActive.value) return
  savingPage.value = true
  try {
    const affected = isPageDownstreamAffected(page, imageSpecs.value)
    await updatePageScript(page.id, {
      expected_updated_at: page.updated_at,
      scene_id: editorForm.scene_id!,
      section_character_ids: editorForm.section_character_ids,
      scene_conditions: { ...editorForm.scene_conditions },
      visual_description: editorForm.visual_description.trim(),
      composition: editorForm.composition.trim(),
      temporary_state: editorForm.temporary_state.trim(),
      dialogue: editorForm.dialogue.trim(),
    })
    if (mode === 'approve') {
      await approvePageScriptManual(page.id)
    }
    blockingJobConflict.value = null
    editorDrawerVisible.value = false
    if (selectedScriptId.value !== null) {
      await Promise.all([loadScriptDetails(selectedScriptId.value), refreshProjectScriptsList()])
    }
    if (mode === 'approve') {
      ElMessage.success(t('scripts.actions.approveManualSuccess', { pageNo: page.page_no }))
    } else if (mode === 'review') {
      await handleReviewPages([page.page_no])
    } else {
      ElMessage.success(
        affected ? t('scripts.editor.savedWithDownstreamHint') : t('scripts.editor.saveSuccess'),
      )
    }
  } catch (error) {
    handleScriptApiError(error, t('scripts.editor.saveError'))
  } finally {
    savingPage.value = false
  }
}

const handleClearPage = async (page: ScriptPage): Promise<boolean> => {
  try {
    await ElMessageBox.confirm(
      t('scripts.actions.clearPageConfirm', { pageNo: page.page_no }),
      t('scripts.actions.clearPageTitle'),
      { type: 'warning' },
    )
  } catch {
    return false
  }
  try {
    await clearPageScript(page.id)
    blockingJobConflict.value = null
    if (selectedScriptId.value !== null) {
      await Promise.all([loadScriptDetails(selectedScriptId.value), refreshProjectScriptsList()])
    }
    ElMessage.success(t('scripts.actions.clearPageSuccess'))
    return true
  } catch (error) {
    handleScriptApiError(error, t('scripts.editor.saveError'))
    return false
  }
}

const handleClearEditorPage = async () => {
  const page = editorPage.value
  if (!page || anyJobActive.value) return
  const cleared = await handleClearPage(page)
  if (cleared) {
    editorDrawerVisible.value = false
  }
}

onMounted(async () => {
  await Promise.all([projectContext.refreshProjects().catch(() => undefined), checkLlmConfig()])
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
      activeStep.value = parseScriptStep(raw)
    }
  },
)

watch(
  () => [route.query.status, route.query.section_id, route.query.q] as const,
  ([rawStatus, rawSection, rawQ]) => {
    const nextStatus = parseScriptStatusFilter(rawStatus)
    const nextSection = parsePositiveQueryInt(rawSection)
    const nextQ = parseSearchQuery(rawQ)
    if (statusFilter.value !== nextStatus) statusFilter.value = nextStatus
    if (sectionFilter.value !== nextSection) sectionFilter.value = nextSection
    if (searchQuery.value !== nextQ) searchQuery.value = nextQ
  },
)

watch(
  () => route.query.script_id,
  (raw) => {
    const requested = positiveId(raw)
    if (
      requested !== null &&
      requested !== selectedScriptId.value &&
      scripts.value.some((item) => item.id === requested)
    ) {
      void handleSelectScript(requested)
    }
  },
)

const scriptSelectRef = ref<SelectInstance>()
const needsReview = computed(() =>
  pages.value.filter(
    (p) =>
      p.plan_outdated ||
      (Boolean(p.visual_description) && ['unreviewed', 'failed'].includes(p.script_review_status)),
  ),
)
const focusNeedsReviewPages = () => {
  const hasFailed = pages.value.some(
    (p) => Boolean(p.visual_description) && p.script_review_status === 'failed',
  )
  const hasPending = pages.value.some(
    (p) => Boolean(p.visual_description) && p.script_review_status === 'unreviewed',
  )
  statusFilter.value = hasFailed ? 'failed' : hasPending ? 'pending' : 'outdated'
  sectionFilter.value = null
  searchQuery.value = ''
  setStep('write')
}
const triggerScriptMenuAction = (action: 'create' | 'edit' | 'delete', target?: ComicScript) => {
  scriptSelectRef.value?.blur()
  if (action === 'create') openCreateScriptDialog()
  else if (action === 'edit') openEditScriptDialog(target)
  else void handleDeleteScript(target)
}
</script>

<template>
  <section class="scripts-page" :aria-busy="loadingProjects || loading">
    <EmptyGuidance
      v-if="selectedProjectId === null"
      kind="missing-project"
      @action="projectManagerVisible = true"
    />

    <template v-else>
      <WorkspaceContextBar
        :aria-label="t('nav.scripts')"
        :next-label="nextWorkspaceTo ? t('scripts.plan.goVisualSettings') : undefined"
        :next-to="nextWorkspaceTo"
      >
        <el-select
          v-if="scripts.length > 0"
          ref="scriptSelectRef"
          :model-value="selectedScriptId"
          size="small"
          class="scripts-page__selector"
          :aria-label="t('scripts.config.scriptSelectorAria')"
          @change="handleSelectScript"
        >
          <el-option
            v-for="item in scripts"
            :key="item.id"
            :value="item.id"
            :label="formatScriptOptionLabel(item)"
          >
            <div class="select-option-row">
              <span class="select-option-row__label">{{ formatScriptOptionLabel(item) }}</span>
              <span class="select-option-row__actions" @click.stop>
                <button
                  type="button"
                  class="select-option-row__btn"
                  :disabled="anyJobActive"
                  :title="t('scripts.actions.editScriptMeta')"
                  :aria-label="`${t('scripts.actions.editScriptMeta')} ${item.title}`"
                  @click.stop="triggerScriptMenuAction('edit', item)"
                >
                  <el-icon aria-hidden="true"><EditPen /></el-icon>
                </button>
                <button
                  type="button"
                  class="select-option-row__btn select-option-row__btn--danger"
                  :disabled="anyJobActive"
                  :title="t('scripts.actions.deleteScript')"
                  :aria-label="`${t('scripts.actions.deleteScript')} ${item.title}`"
                  @click.stop="triggerScriptMenuAction('delete', item)"
                >
                  <el-icon aria-hidden="true"><Delete /></el-icon>
                </button>
              </span>
            </div>
          </el-option>
          <template #footer>
            <div class="scripts-page__select-footer">
              <el-button
                size="small"
                text
                type="primary"
                :icon="Plus"
                :disabled="anyJobActive"
                @click="triggerScriptMenuAction('create')"
              >
                {{ t('scripts.actions.createScript') }}
              </el-button>
            </div>
          </template>
        </el-select>
        <StageStatusStrip :items="stageItems" />
      </WorkspaceContextBar>

      <JobInlineBanner
        v-if="activeJobBanner && activeJobBanner.status"
        :status="activeJobBanner.status"
        :title="activeJobBanner.title"
        lane="llm"
        :percentage="activeJobBanner.percentage"
        :show-progress="activeJobBanner.status === 'running' || activeJobBanner.status === 'queued'"
        :error-code="activeJobBanner.job?.error_code ?? null"
        :error-params="activeJobBanner.job?.error_params ?? null"
        :can-pause="activeJobBanner.status === 'running' || activeJobBanner.status === 'queued'"
        :pausing="pausingJob"
        :cancel-requested="Boolean(activeJobBanner.job?.cancel_requested)"
        :dismissible="activeJobBanner.status !== 'running' && activeJobBanner.status !== 'queued'"
        @pause="handlePauseActiveJob"
        @dismiss="handleDismissBanner"
      >
        <template v-if="activeJobBanner.status === 'suspended'" #actions>
          <el-button
            size="small"
            type="primary"
            plain
            :disabled="llmConfigMissing"
            @click="handleResumeFromBanner"
          >
            {{
              activeJobBanner.kind === 'plan'
                ? t('scripts.banner.replan')
                : activeJobBanner.job?.kind === 'script_review'
                  ? t('scripts.banner.retryReview')
                  : t('scripts.banner.resumeUnfinished')
            }}
          </el-button>
        </template>
      </JobInlineBanner>

      <el-alert
        v-if="blockingJobConflict"
        type="warning"
        role="alert"
        show-icon
        :title="t('scripts.banner.conflictTitle', { jobId: blockingJobConflict.jobId })"
        @close="blockingJobConflict = null"
      >
        <template #default>
          <div class="scripts-page__conflict-actions">
            <el-button
              size="small"
              plain
              :icon="VideoPause"
              :loading="pausingConflictJob"
              @click="handleSuspendConflictJob"
            >
              {{ t('scripts.banner.conflictSuspend') }}
            </el-button>
          </div>
        </template>
      </el-alert>

      <EmptyGuidance v-if="llmConfigMissing" kind="missing-llm" compact />

      <div v-if="!currentScript" class="scripts-page__empty sheet">
        <el-empty :description="t('scripts.plan.noScriptYet')">
          <div class="scripts-page__empty-actions">
            <el-button
              type="primary"
              :icon="Plus"
              :disabled="!activeConfirmedOutline"
              @click="openCreateScriptDialog"
            >
              {{ t('scripts.actions.createScript') }}
            </el-button>
            <RouterLink
              v-if="!activeConfirmedOutline"
              :to="outlineTo"
              class="scripts-page__outline-link"
            >
              {{ t('scripts.needsOutline.action') }}
            </RouterLink>
          </div>
        </el-empty>
      </div>

      <template v-else>
        <!-- 显式两步切换栏：nav 包裹内层 role="tablist"，支持键盘方向键切换 -->
        <nav class="step-switcher sheet" :aria-label="t('scripts.steps.tablistLabel')">
          <div class="step-switcher__list" role="tablist" @keydown="handleStepTabKeydown">
            <button
              id="script-tab-plan"
              ref="planTabRef"
              type="button"
              role="tab"
              class="step-switcher__btn"
              :class="{ 'is-active': activeStep === 'plan' }"
              :aria-selected="activeStep === 'plan'"
              aria-controls="script-panel-plan"
              :tabindex="activeStep === 'plan' ? 0 : -1"
              @click="setStep('plan')"
            >
              <span class="step-switcher__num tabular">01</span>
              <span>{{ t('workbench.planning') }}</span>
              <el-tag
                size="small"
                :type="currentScript.plan_status === 'confirmed' ? 'success' : 'warning'"
                effect="plain"
              >
                {{ t(`scripts.plan.status.${currentScript.plan_status}`) }}
              </el-tag>
            </button>
            <button
              id="script-tab-write"
              ref="writeTabRef"
              type="button"
              role="tab"
              class="step-switcher__btn"
              :class="{ 'is-active': activeStep === 'write' }"
              :aria-selected="activeStep === 'write'"
              aria-controls="script-panel-write"
              :tabindex="activeStep === 'write' ? 0 : -1"
              @click="setStep('write')"
            >
              <span class="step-switcher__num tabular">02</span>
              <span>{{ t('workbench.writing') }}</span>
              <span class="count-pill tabular">
                {{
                  t('workbench.progress', {
                    written: writtenPageCount,
                    passed: passedPageCount,
                    total: currentScript.total_pages,
                  })
                }}
              </span>
            </button>
          </div>
          <div v-if="needsReview.length > 0" class="workspace-nav-end">
            <el-button
              size="small"
              text
              type="warning"
              @click="focusNeedsReviewPages"
            >
              {{ t('workbench.review', { n: needsReview.length }) }}
            </el-button>
          </div>
        </nav>

        <div
          v-if="activeStep === 'plan'"
          id="script-panel-plan"
          role="tabpanel"
          aria-labelledby="script-tab-plan"
          class="scripts-page__tabpanel"
        >
          <h2 class="scripts-page__step-heading">{{ t('scripts.steps.planTitle') }}</h2>
          <ScriptPlanStep
            ref="planStepRef"
            v-model:output-language="outputLanguage"
            :inherited-language="currentScript.last_output_language ?? null"
            :script="currentScript"
            :sections="mergedSections"
            :project-scenes="projectScenes"
            :project-characters="projectCharacters"
            :planning-active="planningActive"
            :saving-plan="savingPlan"
            :confirming-plan="confirmingPlan"
            :unlocking-plan="unlockingPlan"
            :creating-scene="creatingScene"
            :llm-config-missing="llmConfigMissing"
            :visual-settings-to="visualSettingsTo"
            @generate-plan="handleGeneratePlan"
            @save-plan="handleSavePlan"
            @confirm-plan="handleConfirmPlan"
            @unlock-plan="handleUnlockPlan"
            @create-scene="handleQuickCreateScene"
            @go-write="setStep('write')"
          />
        </div>

        <div
          v-else
          id="script-panel-write"
          role="tabpanel"
          aria-labelledby="script-tab-write"
          class="scripts-page__tabpanel"
        >
          <h2 class="scripts-page__step-heading">{{ t('scripts.steps.writeTitle') }}</h2>
          <ScriptWritingStep
            v-model:output-language="outputLanguage"
            v-model:status-filter="statusFilter"
            v-model:section-filter="sectionFilter"
            v-model:search-query="searchQuery"
            :inherited-language="currentScript.last_output_language ?? null"
            :script="currentScript"
            :sections="mergedSections"
            :pages="mergedPages"
            :writing-active="writingActive"
            :llm-config-missing="llmConfigMissing"
            :approving-page-id="approvingPageId"
            @go-plan="setStep('plan')"
            @write-all="handleWriteAll"
            @write-outdated="handleWriteOutdated"
            @write-sections="handleWriteSections"
            @write-page="handleWriteSinglePage"
            @review-pages="handleReviewPages"
            @approve-manual="handleApproveManualPage"
            @edit-page="openEditPage"
          />
        </div>
      </template>
    </template>

    <ScriptCreateDialog
      v-model:visible="scriptDialogVisible"
      :editing-script="editingScriptMeta"
      :outline-versions="outlineVersions"
      :saving="savingScriptMeta"
      :outline-to="outlineTo"
      @create="handleCreateScript"
      @update="handleUpdateScriptMeta"
    />

    <ScriptPageEditorDrawer
      v-model:visible="editorDrawerVisible"
      :affected-versions="[
        ...new Set(imageSpecs.filter((s) => s.page_id === editorPage?.id).map((s) => s.name)),
      ]"
      :page="editorPage"
      :form="editorForm"
      :scenes="sectionScenesForPage(editorPage)"
      :characters="sectionCharactersForPage(editorPage)"
      :can-save="canSavePageEditor"
      :saving="savingPage"
      :is-read-only-locked="anyJobActive"
      :llm-config-missing="llmConfigMissing"
      @update-field="(field, val) => ((editorForm as Record<string, unknown>)[field] = val)"
      @update-condition="(field, val) => (editorForm.scene_conditions[field] = val)"
      @save="handleSavePageScript('save')"
      @save-approve="handleSavePageScript('approve')"
      @save-review="handleSavePageScript('review')"
      @clear="handleClearEditorPage"
    />

    <ProjectManagerDialog v-model="projectManagerVisible" />
  </section>
</template>

<style scoped>
.scripts-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.scripts-page__selector {
  width: min(280px, 64vw);
}

.scripts-page__select-footer {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 2px 0;
}

.scripts-page__select-footer :deep(.el-button) {
  width: 100%;
  margin-left: 0;
  justify-content: flex-start;
}

.scripts-page__empty {
  padding: 36px 16px;
}

.scripts-page__empty-actions {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 10px;
}

.scripts-page__outline-link {
  display: inline-flex;
  align-items: center;
  height: 32px;
  padding: 0 14px;
  border: 1px solid var(--c-border-strong);
  border-radius: var(--radius-sm);
  background: var(--c-surface);
  color: var(--c-accent-text);
  font-size: 13px;
  font-weight: 500;
  text-decoration: none;
}

.scripts-page__outline-link:hover {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.scripts-page__conflict-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 6px;
}

.step-switcher {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 6px 10px;
}

.step-switcher__list {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}

.step-switcher__btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 6px 8px;
  min-height: 36px;
  padding: 6px 14px;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--c-ink-secondary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition:
    background-color 140ms ease,
    border-color 140ms ease,
    color 140ms ease;
}

.step-switcher__btn:hover {
  background: var(--c-surface-subtle);
  color: var(--c-ink-primary);
}

.step-switcher__btn.is-active {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-weight: 600;
}

.step-switcher__num {
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 700;
  opacity: 0.75;
}

.scripts-page__tabpanel {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}

/* 保留 h2 满足 h1 -> h2 屏幕阅读器大纲层级，视觉上避免与上方步骤切换栏重复占位。 */
.scripts-page__step-heading {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
  border: 0;
}

@media (max-width: 767.98px) {
  .scripts-page {
    gap: 8px;
  }

  .scripts-page__selector {
    width: 100%;
  }

  .step-switcher {
    padding: 6px 8px;
  }

  .step-switcher__list {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    width: 100%;
  }

  .step-switcher__btn {
    min-height: 36px;
    padding: 6px 8px;
    font-size: 12px;
    gap: 4px 6px;
  }

  .scripts-page :deep(.workspace-nav-end) {
    margin-left: 0;
  }
}
</style>
