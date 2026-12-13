<script setup lang="ts">
import { Delete, EditPen, Plus } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter, type LocationQueryRaw, type RouteLocationRaw } from 'vue-router'

import { ApiError, apiErrorMessage } from '@/api/errors'
import { listImageSpecs, type ImageSpec } from '@/api/imageSpecs'
import type { BackgroundJob, JobStatus } from '@/api/jobs'
import {
  listOutlineVersions,
  listProjectCharacters,
  type OutlineVersion,
  type ProjectCharacter,
} from '@/api/outline'
import {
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
  createProjectScene,
  listProjectScenes,
  type ProjectScene,
  type ProjectSceneCreatePayload,
} from '@/api/visualSettings'
import JobInlineBanner from '@/components/jobs/JobInlineBanner.vue'
import ProjectManagerDialog from '@/components/layout/ProjectManagerDialog.vue'
import { isActiveLlmConfigReady } from '@/components/outline/outlineUi'
import ScriptCreateDialog from '@/components/scripts/ScriptCreateDialog.vue'
import ScriptPageDetailDrawer from '@/components/scripts/ScriptPageDetailDrawer.vue'
import ScriptPageEditorDrawer from '@/components/scripts/ScriptPageEditorDrawer.vue'
import ScriptPlanStep from '@/components/scripts/ScriptPlanStep.vue'
import ScriptProgressDrawer, {
  type ScriptTimelineEvent,
} from '@/components/scripts/ScriptProgressDrawer.vue'
import ScriptWritingStep from '@/components/scripts/ScriptWritingStep.vue'
import {
  buildScriptStageItems,
  isPageDownstreamAffected,
  normalizeDialogueForEditor,
  parseScriptStep,
  type ScriptEditorFormState,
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
const outputLanguage = ref<AIOutputLanguageOverride>(null)

const activeStep = ref<ScriptWorkspaceStep>(parseScriptStep(route.query.tab))
const outlineVersions = ref<OutlineVersion[]>([])
const projectCharacters = ref<ProjectCharacter[]>([])
const projectScenes = ref<ProjectScene[]>([])
const scripts = ref<ComicScript[]>([])
const selectedScriptId = ref<number | null>(null)
const sections = ref<ScriptSection[]>([])
const pages = ref<ScriptPage[]>([])
const scriptScenes = ref<ScriptSectionSceneItem[]>([])
const scriptCharacters = ref<ScriptSectionCharacter[]>([])
const imageSpecs = ref<ImageSpec[]>([])

// 详情 / 编辑 / 进度抽屉
const detailDrawerVisible = ref(false)
const detailPage = ref<ScriptPage | null>(null)
const editorDrawerVisible = ref(false)
const editorPage = ref<ScriptPage | null>(null)
const savingPage = ref(false)
const progressDrawerVisible = ref(false)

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
  summary: '',
  characters: '',
  clothing: '',
  scene: '',
  composition: '',
  character_action: '',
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

const planningJob = useJob<ScriptPlanningRunState>('comic_script', selectedScriptId, {
  kind: 'script_planning',
  reducer: reduceScriptPlanningEvent,
  initialState: () => createScriptPlanningRunState(selectedScriptId.value, selectedProjectId.value),
  autoDiscover: true,
  discoverActiveOnly: true,
  enabled: () => selectedScriptId.value !== null,
  onDone: async (job) => {
    if (job.target_id !== selectedScriptId.value) return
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

const mergedSections = computed(() =>
  writingActive.value
    ? mergeScriptSections(sections.value, writingJob.state.value.sectionsById, selectedScriptId.value)
    : sections.value,
)
const mergedPages = computed(() =>
  writingActive.value
    ? mergeScriptPages(
        pages.value,
        writingJob.state.value.pagesById,
        selectedProjectId.value,
        selectedScriptId.value,
      )
    : pages.value,
)

const passedPageCount = computed(
  () => mergedPages.value.filter((p) => p.script_review_status === 'passed').length,
)
const failedPageCount = computed(
  () => mergedPages.value.filter((p) => p.script_review_status === 'failed').length,
)
const outdatedPageCount = computed(() => mergedPages.value.filter((p) => p.plan_outdated).length)
const staleDownstreamPageNos = computed(() =>
  imageSpecs.value.filter((spec) => spec.spec_stale).map((spec) => spec.page_no),
)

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

const activeJobBanner = computed<{
  job: BackgroundJob | null
  status: JobStatus | null
  title: string
  percentage: number | null
  kind: 'plan' | 'write'
} | null>(() => {
  if (planningActive.value || planningJob.job.value?.status === 'failed') {
    return {
      job: planningJob.job.value,
      status: planningJob.status.value,
      title: t('scripts.plan.bannerTitle'),
      percentage: null,
      kind: 'plan',
    }
  }
  if (writingActive.value || writingJob.job.value?.status === 'failed') {
    return {
      job: writingJob.job.value,
      status: writingJob.status.value,
      title:
        writingJob.job.value?.kind === 'script_review'
          ? t('scripts.write.reviewBannerTitle')
          : t('scripts.write.bannerTitle'),
      percentage: writingJob.state.value.percentage,
      kind: 'write',
    }
  }
  return null
})

const timelineEvents = computed<ScriptTimelineEvent[]>(() =>
  writingJob.state.value.timeline.map((entry, idx) => ({
    id: entry.seq || idx + 1,
    title: entry.kind,
    content: JSON.stringify(entry.payload),
    timestamp: `#${entry.seq}`,
    type:
      entry.kind === 'error'
        ? 'danger'
        : entry.kind === 'done'
          ? 'success'
          : entry.kind === 'suspended'
            ? 'warning'
            : 'primary',
  })),
)

const setStep = (step: ScriptWorkspaceStep) => {
  activeStep.value = step
  const nextQuery: LocationQueryRaw = { ...route.query, tab: step }
  if (route.query.tab !== step) {
    void router.replace({ query: nextQuery })
  }
}

const syncScriptQuery = (scriptId: number | null) => {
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
  void router.replace({ query: nextQuery })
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
      listImageSpecs(scriptId).catch(() => [] as ImageSpec[]),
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
      const matched = projectScripts.find((s) => s.id === targetId)
      if (!route.query.tab && matched?.plan_status === 'confirmed') {
        activeStep.value = 'write'
      }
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
  selectedScriptId.value = scriptId
  syncScriptQuery(scriptId)
  await loadScriptDetails(scriptId)
}

const openCreateScriptDialog = () => {
  editingScriptMeta.value = null
  scriptDialogVisible.value = true
}

const openEditScriptDialog = () => {
  if (!currentScript.value) return
  editingScriptMeta.value = currentScript.value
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
    syncScriptQuery(created.id)
    setStep('plan')
    await loadScriptDetails(created.id)
    ElMessage.success(t('scripts.dialog.createSuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('scripts.dialog.saveError')))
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
    ElMessage.error(apiErrorMessage(error, t, t('scripts.dialog.saveError')))
  } finally {
    savingScriptMeta.value = false
  }
}

const handleDeleteScript = async () => {
  const script = currentScript.value
  if (!script || anyJobActive.value) return
  try {
    await ElMessageBox.confirm(
      t('scripts.dialog.deleteConfirm', { title: script.title }),
      t('scripts.dialog.deleteTitle'),
      { type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await deleteScript(script.id)
    ElMessage.success(t('scripts.dialog.deleteSuccess'))
    await loadProjectData()
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('scripts.dialog.deleteError')))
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
    ElMessage.error(apiErrorMessage(error, t, t('scripts.plan.generateError')))
  }
}

const handleSavePlan = async (payload: SaveScriptPlanPayload) => {
  const script = currentScript.value
  if (!script || savingPlan.value) return
  savingPlan.value = true
  try {
    const result = await saveScriptPlan(script.id, payload)
    scripts.value = scripts.value.map((item) =>
      item.id === result.script.id ? result.script : item,
    )
    sections.value = result.sections
    await loadScriptDetails(script.id)
    ElMessage.success(t('scripts.plan.saveSuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('scripts.plan.saveError')))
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
    ElMessage.error(apiErrorMessage(error, t, t('scripts.plan.confirmError')))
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
    scripts.value = scripts.value.map((item) => (item.id === updated.id ? updated : item))
    ElMessage.info(t('scripts.plan.unlockSuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('scripts.plan.unlockError')))
  } finally {
    unlockingPlan.value = false
  }
}

const handleQuickCreateScene = async (payload: ProjectSceneCreatePayload) => {
  const projectId = selectedProjectId.value
  if (projectId === null || creatingScene.value) return
  creatingScene.value = true
  try {
    const created = await createProjectScene(projectId, payload)
    projectScenes.value = [...projectScenes.value, created]
    ElMessage.success(t('visualSettings.scenes.createSuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('visualSettings.scenes.saveError')))
  } finally {
    creatingScene.value = false
  }
}

// Step 2 Actions
const attachWritingJob = (job: BackgroundJob, script: ComicScript) => {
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

const handleWriteAll = async (overwritePassed: boolean) => {
  const script = currentScript.value
  if (!script || anyJobActive.value) return
  try {
    const { job, script: updated } = await writeScriptPages(script.id, {
      overwrite_passed: overwritePassed,
      output_language: outputLanguage.value,
    })
    attachWritingJob(job, updated)
    ElMessage.info(t('scripts.write.started'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('scripts.messages.generationFailed')))
  }
}

const handleWriteSections = async (sectionIds: number[], overwritePassed: boolean) => {
  const script = currentScript.value
  if (!script || anyJobActive.value || sectionIds.length === 0) return
  try {
    const { job, script: updated } = await writeScriptPages(script.id, {
      section_ids: sectionIds,
      overwrite_passed: overwritePassed,
      output_language: outputLanguage.value,
    })
    attachWritingJob(job, updated)
    ElMessage.info(t('scripts.write.started'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('scripts.messages.generationFailed')))
  }
}

const handleWriteSinglePage = async (pageNo: number) => {
  const script = currentScript.value
  if (!script || anyJobActive.value) return
  try {
    const { job, script: updated } = await writeScriptPages(script.id, {
      page_nos: [pageNo],
      overwrite_passed: true,
      output_language: outputLanguage.value,
    })
    attachWritingJob(job, updated)
    ElMessage.info(t('scripts.write.started'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('scripts.messages.generationFailed')))
  }
}

const handleReviewPages = async (pageNos?: number[]) => {
  const script = currentScript.value
  if (!script || anyJobActive.value) return
  try {
    const { job, script: updated } = await reviewScriptPages(script.id, {
      page_nos: pageNos,
      output_language: outputLanguage.value,
    })
    attachWritingJob(job, updated)
    ElMessage.info(t('scripts.messages.reviewStarted'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('scripts.messages.reviewFailed')))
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

const openViewPage = (page: ScriptPage) => {
  detailPage.value = page
  detailDrawerVisible.value = true
}

const openEditPage = (page: ScriptPage) => {
  detailDrawerVisible.value = false
  editorPage.value = page
  editorForm.scene_id = page.scene_id ?? page.planned_scene_id
  editorForm.section_character_ids = page.character_bindings.map((b) => b.id)
  editorForm.scene_conditions = {
    time_of_day: page.scene_conditions?.time_of_day ?? '',
    weather: page.scene_conditions?.weather ?? '',
    lighting: page.scene_conditions?.lighting ?? '',
    atmosphere: page.scene_conditions?.atmosphere ?? '',
  }
  editorForm.summary = page.summary ?? ''
  editorForm.characters = page.characters ?? ''
  editorForm.clothing = page.clothing ?? ''
  editorForm.scene = page.scene ?? ''
  editorForm.composition = page.composition ?? ''
  editorForm.character_action = page.character_action ?? ''
  editorForm.dialogue = normalizeDialogueForEditor(page.dialogue)
  editorDrawerVisible.value = true
}

const canSavePageEditor = computed(
  () =>
    editorForm.scene_id !== null &&
    editorForm.summary.trim().length > 0 &&
    editorForm.characters.trim().length > 0 &&
    editorForm.clothing.trim().length > 0 &&
    editorForm.scene.trim().length > 0 &&
    editorForm.composition.trim().length > 0 &&
    editorForm.character_action.trim().length > 0,
)

const handleSavePageScript = async () => {
  const page = editorPage.value
  if (!page || !canSavePageEditor.value || savingPage.value || anyJobActive.value) return
  savingPage.value = true
  try {
    const affected = isPageDownstreamAffected(page, imageSpecs.value)
    await updatePageScript(page.id, {
      scene_id: editorForm.scene_id!,
      section_character_ids: editorForm.section_character_ids,
      scene_conditions: { ...editorForm.scene_conditions },
      summary: editorForm.summary.trim(),
      characters: editorForm.characters.trim(),
      clothing: editorForm.clothing.trim(),
      scene: editorForm.scene.trim(),
      composition: editorForm.composition.trim(),
      character_action: editorForm.character_action.trim(),
      dialogue: editorForm.dialogue.trim(),
    })
    editorDrawerVisible.value = false
    if (selectedScriptId.value !== null) {
      await loadScriptDetails(selectedScriptId.value)
    }
    ElMessage.success(
      affected ? t('scripts.editor.savedWithDownstreamHint') : t('scripts.editor.saveSuccess'),
    )
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('scripts.editor.saveError')))
  } finally {
    savingPage.value = false
  }
}

const handleClearPage = async (page: ScriptPage) => {
  try {
    await ElMessageBox.confirm(
      t('scripts.actions.clearPageConfirm', { pageNo: page.page_no }),
      t('scripts.actions.clearPageTitle'),
      { type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await clearPageScript(page.id)
    if (selectedScriptId.value !== null) {
      await loadScriptDetails(selectedScriptId.value)
    }
    ElMessage.success(t('scripts.actions.clearPageSuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('scripts.editor.saveError')))
  }
}

const detailSceneObj = computed(() =>
  detailPage.value?.scene_id
    ? scriptScenes.value.find((s) => s.id === detailPage.value?.scene_id) ?? null
    : null,
)

const goOutline = () => {
  void router.push({
    path: '/outline',
    query: selectedProjectId.value ? { project_id: String(selectedProjectId.value) } : undefined,
  })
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
          :model-value="selectedScriptId"
          size="small"
          class="scripts-page__selector"
          @change="handleSelectScript"
        >
          <el-option
            v-for="item in scripts"
            :key="item.id"
            :value="item.id"
            :label="`${item.title} (${item.total_pages}P)`"
          />
        </el-select>
        <el-button
          size="small"
          type="primary"
          plain
          :icon="Plus"
          :disabled="anyJobActive"
          @click="openCreateScriptDialog"
        >
          {{ t('scripts.actions.createScript') }}
        </el-button>
        <el-button
          v-if="currentScript"
          size="small"
          text
          :icon="EditPen"
          :disabled="anyJobActive"
          @click="openEditScriptDialog"
        >
          {{ t('scripts.actions.editScriptMeta') }}
        </el-button>
        <el-button
          v-if="currentScript"
          size="small"
          text
          type="danger"
          :icon="Delete"
          :disabled="anyJobActive"
          @click="handleDeleteScript"
        />
      </WorkspaceContextBar>

      <StageStatusStrip :items="stageItems" />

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
        @pause="handlePauseActiveJob"
      />

      <EmptyGuidance v-if="llmConfigMissing" kind="missing-llm" compact />

      <div v-if="!currentScript" class="scripts-page__empty sheet">
        <el-empty :description="t('scripts.plan.noScriptYet')">
          <el-button
            type="primary"
            :icon="Plus"
            :disabled="!activeConfirmedOutline"
            @click="openCreateScriptDialog"
          >
            {{ t('scripts.actions.createScript') }}
          </el-button>
          <el-button v-if="!activeConfirmedOutline" plain @click="goOutline">
            {{ t('scripts.needsOutline.action') }}
          </el-button>
        </el-empty>
      </div>

      <template v-else>
        <!-- 显式两步切换栏：Step 1 分段规划 -> Step 2 页面脚本 -->
        <nav class="step-switcher sheet" role="tablist">
          <button
            type="button"
            role="tab"
            class="step-switcher__btn"
            :class="{ 'is-active': activeStep === 'plan' }"
            :aria-selected="activeStep === 'plan'"
            @click="setStep('plan')"
          >
            <span class="step-switcher__num tabular">01</span>
            <span>{{ t('scripts.steps.planTitle') }}</span>
            <el-tag
              size="small"
              :type="currentScript.plan_status === 'confirmed' ? 'success' : 'warning'"
              effect="plain"
            >
              {{ t(`scripts.plan.status.${currentScript.plan_status}`) }}
            </el-tag>
          </button>
          <button
            type="button"
            role="tab"
            class="step-switcher__btn"
            :class="{ 'is-active': activeStep === 'write' }"
            :aria-selected="activeStep === 'write'"
            @click="setStep('write')"
          >
            <span class="step-switcher__num tabular">02</span>
            <span>{{ t('scripts.steps.writeTitle') }}</span>
            <span class="count-pill tabular">
              {{ passedPageCount }}/{{ currentScript.total_pages }}
            </span>
          </button>
        </nav>

        <ScriptPlanStep
          v-if="activeStep === 'plan'"
          v-model:output-language="outputLanguage"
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

        <ScriptWritingStep
          v-else
          v-model:output-language="outputLanguage"
          :script="currentScript"
          :sections="mergedSections"
          :pages="mergedPages"
          :writing-active="writingActive"
          :llm-config-missing="llmConfigMissing"
          :timeline-count="timelineEvents.length"
          @go-plan="setStep('plan')"
          @write-all="handleWriteAll"
          @write-sections="handleWriteSections"
          @write-page="handleWriteSinglePage"
          @review-pages="handleReviewPages"
          @open-progress="progressDrawerVisible = true"
          @view-page="openViewPage"
          @edit-page="openEditPage"
          @clear-page="handleClearPage"
        />
      </template>
    </template>

    <ScriptCreateDialog
      v-model:visible="scriptDialogVisible"
      :editing-script="editingScriptMeta"
      :outline-versions="outlineVersions"
      :saving="savingScriptMeta"
      @create="handleCreateScript"
      @update="handleUpdateScriptMeta"
      @go-outline="goOutline"
    />

    <ScriptPageDetailDrawer
      v-model:visible="detailDrawerVisible"
      :page="detailPage"
      :character-bindings="detailPage?.character_bindings ?? []"
      :character-details="sectionCharactersForPage(detailPage)"
      :scene-name="detailPage?.scene_name || detailPage?.planned_scene_name || '-'"
      :scene-details="detailSceneObj"
      :conditions="detailPage?.scene_conditions ?? emptyConditions()"
      :can-edit="!anyJobActive"
      :review-status-label="
        detailPage ? t(`scripts.reviewStatus.${detailPage.script_review_status}`) : ''
      "
      :review-status-tag-type="
        detailPage?.script_review_status === 'passed'
          ? 'success'
          : detailPage?.script_review_status === 'failed'
            ? 'danger'
            : 'info'
      "
      @edit="openEditPage"
    />

    <ScriptPageEditorDrawer
      v-model:visible="editorDrawerVisible"
      :page="editorPage"
      :form="editorForm"
      :scenes="sectionScenesForPage(editorPage)"
      :characters="sectionCharactersForPage(editorPage)"
      :can-save="canSavePageEditor"
      :saving="savingPage"
      :is-read-only-locked="anyJobActive"
      @update-field="(field, val) => ((editorForm as Record<string, unknown>)[field] = val)"
      @update-condition="(field, val) => (editorForm.scene_conditions[field] = val)"
      @save="handleSavePageScript"
    />

    <ScriptProgressDrawer
      v-model:visible="progressDrawerVisible"
      :events="timelineEvents"
      :job-status="writingJob.status.value"
      :is-active="writingActive"
      :percentage="writingJob.state.value.percentage"
      :progress-summary="`${writingJob.state.value.completed}/${writingJob.state.value.total}`"
      :can-suspend="writingActive"
      :suspending="pausingJob"
      :cancel-requested="Boolean(writingJob.job.value?.cancel_requested)"
      @suspend="handlePauseActiveJob"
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
  width: min(260px, 60vw);
}

.scripts-page__empty {
  padding: 36px 16px;
}

.step-switcher {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px;
  padding: 6px;
}

.step-switcher__btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-height: 40px;
  padding: 8px 14px;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--c-ink-secondary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 140ms ease, border-color 140ms ease, color 140ms ease;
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
</style>
