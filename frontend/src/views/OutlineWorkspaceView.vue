<script setup lang="ts">
import { Setting } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter, type LocationQueryRaw, type RouteLocationRaw } from 'vue-router'

import { ApiError, apiErrorMessage } from '@/api/errors'
import type { BackgroundJob, JobStatus } from '@/api/jobs'
import {
  activateOutlineVersion,
  applyCharacterExtraction,
  confirmOutlineVersion,
  createOutlineVersion,
  createProjectCharacter,
  deleteProjectCharacter,
  discardCharacterExtraction,
  extractCharactersFromOutline,
  getPendingCharacterExtraction,
  getProjectCharacterUsage,
  listOutlineVersions,
  listProjectCharacters,
  resolveOutlineSession,
  streamOutlineChat,
  updateOutlineVersion,
  updateProjectCharacter,
  type ApplyCharacterExtractionPayload,
  type CharacterExtractionProposal,
  type CreateProjectCharacterPayload,
  type OutlineVersion,
  type ProjectCharacter,
  type ProjectCharacterUsage,
  type UpdateProjectCharacterPayload,
} from '@/api/outline'
import type { Project } from '@/api/projects'
import { listLLMConfigs, type AIOutputLanguageOverride } from '@/api/settings'
import JobInlineBanner from '@/components/jobs/JobInlineBanner.vue'
import ProjectManagerDialog from '@/components/layout/ProjectManagerDialog.vue'
import CharacterExtractionDiffDrawer from '@/components/outline/CharacterExtractionDiffDrawer.vue'
import ConversationPanel, {
  type ConversationMessage,
} from '@/components/outline/ConversationPanel.vue'
import OutlinePanel, {
  type SaveOutlineRequestPayload,
} from '@/components/outline/OutlinePanel.vue'
import ProjectCharacterDialog from '@/components/outline/ProjectCharacterDialog.vue'
import {
  buildOutlineStageItems,
  extractCharacterInUseParams,
  formatCharacterUsageSummary,
  isActiveLlmConfigReady,
  parseOutlineTab,
  type OutlinePanelTab,
} from '@/components/outline/outlineUi'
import EmptyGuidance from '@/components/workspace/EmptyGuidance.vue'
import OutputLanguageSelect from '@/components/workspace/OutputLanguageSelect.vue'
import StageStatusStrip from '@/components/workspace/StageStatusStrip.vue'
import WorkspaceContextBar from '@/components/workspace/WorkspaceContextBar.vue'
import { useJob } from '@/composables/useJob'
import {
  createCharacterExtractionRunState,
  reduceCharacterExtractionEvent,
  type CharacterExtractionRunState,
} from '@/runs/characterExtraction'
import { useActivityCenterStore } from '@/stores/activityCenter'
import { useJobsStore } from '@/stores/jobs'
import { useProjectContextStore } from '@/stores/projectContext'
import { normalizeActivityStatus } from '@/utils/workspaceActivity'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const projectContext = useProjectContextStore()
const jobsStore = useJobsStore()
const activityCenter = useActivityCenterStore()
const { selectedProjectId, projects, loadingProjects } = storeToRefs(projectContext)

const loading = ref(false)
const streaming = ref(false)
const confirming = ref(false)
const savingOutline = ref(false)
const activatingVersionId = ref<number | null>(null)
const savingCharacter = ref(false)
const applyingProposal = ref(false)
const discardingProposal = ref(false)
const pausingExtraction = ref(false)
const outputLanguage = ref<AIOutputLanguageOverride>(null)
const llmConfigMissing = ref(false)
const projectManagerVisible = ref(false)
const characterDialogVisible = ref(false)
const editingCharacter = ref<ProjectCharacter | null>(null)
const diffDrawerVisible = ref(false)
const dismissedExtractionJobId = ref<number | null>(null)
const outlineEditingDirty = ref(false)

const outlinePanelRef = ref<InstanceType<typeof OutlinePanel> | null>(null)
const chatTabButtonRef = ref<HTMLButtonElement | null>(null)
const outlineTabButtonRef = ref<HTMLButtonElement | null>(null)

const threadId = ref('')
const messages = ref<ConversationMessage[]>([])
const versions = ref<OutlineVersion[]>([])
const characters = ref<ProjectCharacter[]>([])
const pendingExtraction = ref<CharacterExtractionProposal | null>(null)
const messageId = ref(1)
const activeOutlineTab = ref<OutlinePanelTab>(parseOutlineTab(route.query.tab))
const mobilePane = ref<'chat' | 'outline'>(activeOutlineTab.value === 'outline' ? 'chat' : 'outline')
let sessionLoadToken = 0
let chatAbortController: AbortController | null = null
let streamingAgentMessageId: number | null = null
let revertingProjectSwitch = false

const routeProjectId = computed(() => {
  const rawProjectId = route.query.project_id
  const value = Array.isArray(rawProjectId) ? rawProjectId[0] : rawProjectId
  const parsed = Number(value)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null
})

const currentOutlineVersion = computed(
  () => versions.value.find((v) => v.status === 'active') ?? versions.value[0] ?? null,
)
const currentOutline = computed(() => currentOutlineVersion.value?.outline ?? '')
const activeCharacterCount = computed(
  () => characters.value.filter((item) => item.status !== 'archived').length,
)
const isOutlineConfirmed = computed(() => Boolean(currentOutlineVersion.value?.confirmed_at))

const scriptsHandoffLocation = computed<RouteLocationRaw | null>(() => {
  if (!isOutlineConfirmed.value || selectedProjectId.value === null || !currentOutlineVersion.value) {
    return null
  }
  return {
    path: '/scripts',
    query: {
      project_id: String(selectedProjectId.value),
      outline_version_id: String(currentOutlineVersion.value.version_id),
    },
  }
})

const contextStatusTag = computed<{
  type: 'info' | 'warning' | 'success'
  label: string
}>(() => {
  if (!currentOutlineVersion.value) {
    return { type: 'info', label: t('outline.context.statusNotGenerated') }
  }
  if (isOutlineConfirmed.value) {
    return { type: 'success', label: t('outline.context.statusConfirmed') }
  }
  return { type: 'warning', label: t('outline.context.statusPending') }
})

const refreshVersionsAndCharacters = async (projectId: number) => {
  const [nextVersions, nextCharacters, nextPending] = await Promise.all([
    listOutlineVersions(projectId),
    listProjectCharacters(projectId, { includeArchived: true }),
    getPendingCharacterExtraction(projectId),
  ])
  if (projectId !== selectedProjectId.value) return
  versions.value = nextVersions
  characters.value = nextCharacters
  pendingExtraction.value = nextPending
}

const extractionJob = useJob<CharacterExtractionRunState>('comic_project', selectedProjectId, {
  kind: 'character_extraction',
  reducer: reduceCharacterExtractionEvent,
  initialState: () => createCharacterExtractionRunState(selectedProjectId.value),
  autoDiscover: true,
  discoverActiveOnly: true,
  enabled: () => selectedProjectId.value !== null,
  onEvent: (event, currentJob) => {
    if (
      currentJob &&
      currentJob.project_id !== null &&
      currentJob.project_id !== selectedProjectId.value
    ) {
      return
    }
    if (
      event.type === 'progress' &&
      event.data.kind === 'extraction_ready' &&
      event.data.proposal
    ) {
      pendingExtraction.value = event.data.proposal as CharacterExtractionProposal
    }
  },
  onDone: async (job, runState) => {
    if (job.project_id !== null && job.project_id !== selectedProjectId.value) return
    if (job.status === 'succeeded') {
      if (runState.proposal) {
        pendingExtraction.value = runState.proposal
      } else if (selectedProjectId.value !== null) {
        pendingExtraction.value = await getPendingCharacterExtraction(
          selectedProjectId.value,
        ).catch(() => pendingExtraction.value)
      }
      if (pendingExtraction.value) {
        activeOutlineTab.value = 'characters'
        diffDrawerVisible.value = true
      }
      ElMessage.success(t('outline.extraction.readySuccess'))
      return
    }
    if (job.status === 'failed' || (job.status === 'suspended' && job.error_code)) {
      ElMessage.error(
        apiErrorMessage(
          new ApiError('', {
            code: job.error_code ?? undefined,
            payload: { code: job.error_code, params: job.error_params },
          }),
          t,
          t('outline.extraction.failed'),
        ),
      )
    }
  },
})

const extracting = computed(() => extractionJob.isActive.value)
const currentExtractionJob = computed<BackgroundJob | null>(() => extractionJob.job?.value ?? null)
const currentExtractionRunState = computed<CharacterExtractionRunState | null>(
  () => extractionJob.state?.value ?? null,
)
const extractionBannerStatus = computed<JobStatus | null>(() => {
  const status = extractionJob.status?.value ?? currentExtractionJob.value?.status ?? null
  if (status) return status
  return extracting.value ? 'running' : null
})
const showExtractionBanner = computed(() => {
  if (extracting.value) return true
  const job = currentExtractionJob.value
  if (!job) return false
  if (dismissedExtractionJobId.value === job.id) return false
  return job.status === 'failed' || job.status === 'suspended'
})

const isChatDisabled = computed(
  () => loading.value || selectedProjectId.value === null || !threadId.value || llmConfigMissing.value,
)

const selectMobilePane = (pane: 'chat' | 'outline', moveFocus = false) => {
  mobilePane.value = pane
  if (!moveFocus) return
  if (pane === 'chat') {
    chatTabButtonRef.value?.focus()
  } else {
    outlineTabButtonRef.value?.focus()
  }
}

const handleMobileTabKeydown = (event: KeyboardEvent) => {
  if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
    event.preventDefault()
    selectMobilePane(mobilePane.value === 'chat' ? 'outline' : 'chat', true)
  } else if (event.key === 'Home') {
    event.preventDefault()
    selectMobilePane('chat', true)
  } else if (event.key === 'End') {
    event.preventDefault()
    selectMobilePane('outline', true)
  }
}

const confirmDiscardOutlineIfDirty = async (): Promise<boolean> => {
  if (!outlineEditingDirty.value) return true
  if (outlinePanelRef.value?.confirmDiscardOutlineEdit) {
    return outlinePanelRef.value.confirmDiscardOutlineEdit()
  }
  try {
    await ElMessageBox.confirm(t('outline.panel.unsavedMessage'), t('outline.panel.unsavedTitle'), {
      type: 'warning',
      confirmButtonText: t('outline.panel.unsavedConfirm'),
      cancelButtonText: t('outline.panel.unsavedCancel'),
      distinguishCancelAndClose: true,
    })
    return true
  } catch {
    return false
  }
}

const confirmCurrentOutline = async () => {
  const projectId = selectedProjectId.value
  const currentVersion = currentOutlineVersion.value
  if (!currentVersion || confirming.value) return
  confirming.value = true
  try {
    await confirmOutlineVersion(currentVersion.version_id)
    if (projectId !== selectedProjectId.value || projectId === null) return
    versions.value = await listOutlineVersions(projectId)
    ElMessage.success(t('outline.panel.confirmSuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('outline.errors.confirm')))
  } finally {
    confirming.value = false
  }
}

const handleSaveOutline = async (payload: SaveOutlineRequestPayload): Promise<boolean> => {
  const projectId = selectedProjectId.value
  if (projectId === null || savingOutline.value) {
    payload.onResult?.(false)
    return false
  }
  savingOutline.value = true
  try {
    if (!currentOutlineVersion.value) {
      await createOutlineVersion(projectId, { content: payload.content })
    } else {
      await updateOutlineVersion(currentOutlineVersion.value.version_id, {
        content: payload.content,
        save_as_new: payload.saveAsNew,
      })
    }
    if (projectId !== selectedProjectId.value) {
      payload.onResult?.(false)
      return false
    }
    const nextVersions = await listOutlineVersions(projectId)
    if (projectId !== selectedProjectId.value) {
      payload.onResult?.(false)
      return false
    }
    // 先通知子组件退出编辑态，再刷新版本列表，避免误触发「后台产生新版本」冲突提示。
    payload.onResult?.(true)
    versions.value = nextVersions
    ElMessage.success(t('outline.panel.saveSuccess'))
    return true
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('outline.errors.save')))
    payload.onResult?.(false)
    return false
  } finally {
    savingOutline.value = false
  }
}

const handleActivateVersion = async (versionId: number) => {
  const projectId = selectedProjectId.value
  if (projectId === null || activatingVersionId.value !== null) return
  activatingVersionId.value = versionId
  try {
    await activateOutlineVersion(versionId)
    if (projectId !== selectedProjectId.value) return
    versions.value = await listOutlineVersions(projectId)
    ElMessage.success(t('outline.panel.restoreSuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('outline.errors.restore')))
  } finally {
    activatingVersionId.value = null
  }
}

const handleTriggerExtraction = async () => {
  const projectId = selectedProjectId.value
  if (projectId === null || extracting.value) return
  try {
    const { job } = await extractCharactersFromOutline(projectId, {
      outline_version_id: currentOutlineVersion.value?.version_id ?? null,
      output_language: outputLanguage.value,
    })
    dismissedExtractionJobId.value = null
    jobsStore.upsertJob(job)
    activityCenter.upsertActivity({
      id: `character-extraction-${job.target_id}`,
      kind: 'characterExtraction',
      label: t('outline.extraction.activityLabel'),
      status: normalizeActivityStatus(job.status),
      progress: null,
      route: `/outline?project_id=${projectId}&tab=characters`,
      projectId,
      jobId: job.id,
    })
    extractionJob.attach(job)
    ElMessage.info(t('outline.extraction.started'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('outline.extraction.failed')))
  }
}

const pauseExtraction = async () => {
  if (pausingExtraction.value) return
  pausingExtraction.value = true
  try {
    await extractionJob.suspend()
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('outline.extraction.failed')))
  } finally {
    pausingExtraction.value = false
  }
}

const openCreateCharacter = () => {
  editingCharacter.value = null
  characterDialogVisible.value = true
}

const openEditCharacter = (character: ProjectCharacter) => {
  editingCharacter.value = character
  characterDialogVisible.value = true
}

const handleCreateCharacter = async (payload: CreateProjectCharacterPayload) => {
  const projectId = selectedProjectId.value
  if (projectId === null || savingCharacter.value) return
  savingCharacter.value = true
  try {
    await createProjectCharacter(projectId, payload)
    characterDialogVisible.value = false
    await refreshVersionsAndCharacters(projectId)
    ElMessage.success(t('outline.characters.saveSuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('outline.characters.saveError')))
  } finally {
    savingCharacter.value = false
  }
}

const handleUpdateCharacter = async (
  characterId: number,
  payload: UpdateProjectCharacterPayload,
) => {
  const projectId = selectedProjectId.value
  if (projectId === null || savingCharacter.value) return
  savingCharacter.value = true
  try {
    await updateProjectCharacter(characterId, payload)
    characterDialogVisible.value = false
    await refreshVersionsAndCharacters(projectId)
    ElMessage.success(t('outline.characters.saveSuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('outline.characters.saveError')))
  } finally {
    savingCharacter.value = false
  }
}

const fetchCharacterUsageSafe = async (characterId: number): Promise<ProjectCharacterUsage> => {
  if (typeof getProjectCharacterUsage !== 'function') {
    return { id: characterId, binding_count: 0, scripts: [] }
  }
  try {
    return await getProjectCharacterUsage(characterId)
  } catch {
    return { id: characterId, binding_count: 0, scripts: [] }
  }
}

const handleToggleCharacterStatus = async (character: ProjectCharacter) => {
  const projectId = selectedProjectId.value
  if (projectId === null) return
  const nextStatus = character.status === 'archived' ? 'active' : 'archived'
  if (nextStatus === 'archived') {
    const usage = await fetchCharacterUsageSafe(character.id)
    const confirmMessage =
      usage.binding_count > 0
        ? t('outline.characters.archiveConfirmInUse', {
            name: character.name,
            count: usage.binding_count,
            scripts: formatCharacterUsageSummary(usage, t),
          })
        : t('outline.characters.archiveConfirm', { name: character.name })
    try {
      await ElMessageBox.confirm(confirmMessage, t('outline.characters.archiveTitle'), {
        type: 'warning',
        confirmButtonText: t('outline.characters.archiveButton'),
        cancelButtonText: t('projects.cancel'),
        distinguishCancelAndClose: true,
      })
    } catch {
      return
    }
  }
  try {
    await updateProjectCharacter(character.id, { status: nextStatus })
    await refreshVersionsAndCharacters(projectId)
    ElMessage.success(
      nextStatus === 'archived'
        ? t('outline.characters.archiveSuccess')
        : t('outline.characters.saveSuccess'),
    )
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('outline.characters.saveError')))
  }
}

const handleDeleteCharacter = async (character: ProjectCharacter) => {
  const projectId = selectedProjectId.value
  if (projectId === null) return
  const usage = await fetchCharacterUsageSafe(character.id)
  if (usage.binding_count > 0) {
    try {
      await ElMessageBox.confirm(
        t('outline.characters.deleteInUseGuide', {
          name: character.name,
          count: usage.binding_count,
          scripts: formatCharacterUsageSummary(usage, t),
        }),
        t('outline.characters.deleteInUseTitle'),
        {
          type: 'warning',
          confirmButtonText: t('outline.characters.archiveInstead'),
          cancelButtonText: t('projects.cancel'),
          distinguishCancelAndClose: true,
        },
      )
    } catch {
      return
    }
    try {
      await updateProjectCharacter(character.id, { status: 'archived' })
      await refreshVersionsAndCharacters(projectId)
      ElMessage.success(t('outline.characters.archiveSuccess'))
    } catch (error) {
      ElMessage.error(apiErrorMessage(error, t, t('outline.characters.saveError')))
    }
    return
  }

  try {
    await ElMessageBox.confirm(
      t('outline.characters.deleteConfirm', { name: character.name }),
      t('outline.characters.deleteTitle'),
      {
        type: 'warning',
        confirmButtonText: t('outline.characters.deleteButton'),
        cancelButtonText: t('projects.cancel'),
        distinguishCancelAndClose: true,
      },
    )
  } catch {
    return
  }
  try {
    await deleteProjectCharacter(character.id)
    await refreshVersionsAndCharacters(projectId)
    ElMessage.success(t('outline.characters.deleteSuccess'))
  } catch (error) {
    const inUseParams = extractCharacterInUseParams(error)
    if (error instanceof ApiError && error.code === 'outline.character_in_use' && inUseParams) {
      const separator = t('outline.panel.listSeparator')
      const scriptsText = inUseParams.scriptTitles
        .map((title) => t('outline.panel.scriptTitleQuote', { title }))
        .join(separator)
      ElMessage.error(
        t('outline.characters.deleteInUseErrorWithScripts', {
          count: inUseParams.bindingCount,
          scripts: scriptsText,
        }),
      )
      return
    }
    ElMessage.error(apiErrorMessage(error, t, t('outline.characters.deleteError')))
  }
}

const handleApplyProposal = async (
  proposalId: number,
  payload: ApplyCharacterExtractionPayload,
) => {
  const projectId = selectedProjectId.value
  if (projectId === null || applyingProposal.value) return
  applyingProposal.value = true
  try {
    await applyCharacterExtraction(proposalId, payload)
    diffDrawerVisible.value = false
    await refreshVersionsAndCharacters(projectId)
    ElMessage.success(t('outline.extraction.applySuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('outline.extraction.applyError')))
  } finally {
    applyingProposal.value = false
  }
}

const handleDiscardProposal = async (proposalId: number) => {
  const projectId = selectedProjectId.value
  if (projectId === null || discardingProposal.value) return
  discardingProposal.value = true
  try {
    await discardCharacterExtraction(proposalId)
    diffDrawerVisible.value = false
    pendingExtraction.value = null
    ElMessage.info(t('outline.extraction.discardSuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('outline.extraction.discardError')))
  } finally {
    discardingProposal.value = false
  }
}

const setOutlineTab = (nextTab: OutlinePanelTab) => {
  const normalized = parseOutlineTab(nextTab)
  activeOutlineTab.value = normalized
  const nextQuery: LocationQueryRaw = { ...route.query, tab: normalized }
  if (route.query.tab !== normalized) {
    void router.replace({ query: nextQuery })
  }
}

const openCharactersTab = () => {
  setOutlineTab('characters')
  mobilePane.value = 'outline'
}

const outlineStageItems = computed(() =>
  buildOutlineStageItems({
    hasOutline: Boolean(currentOutline.value),
    characterCount: activeCharacterCount.value,
    isConfirmed: isOutlineConfirmed.value,
    confirming: confirming.value,
    onConfirm: () => {
      void confirmCurrentOutline()
    },
    onOpenCharacters: openCharactersTab,
    t,
  }),
)

const updateMessage = (
  targetMessageId: number,
  update: (message: ConversationMessage) => ConversationMessage,
) => {
  messages.value = messages.value.map((message) =>
    message.id === targetMessageId ? update(message) : message,
  )
}

const abortActiveChat = (markCancelled = false) => {
  const controller = chatAbortController
  const activeAgentId = streamingAgentMessageId
  chatAbortController = null
  streamingAgentMessageId = null
  streaming.value = false
  if (markCancelled && activeAgentId !== null) {
    updateMessage(activeAgentId, (message) => ({
      ...message,
      streaming: false,
      cancelled: true,
    }))
  }
  if (controller !== null) {
    controller.abort()
  }
}

const resetSessionState = () => {
  abortActiveChat(false)
  dismissedExtractionJobId.value = null
  threadId.value = ''
  messages.value = []
  versions.value = []
  characters.value = []
  pendingExtraction.value = null
}

const checkLlmConfig = async () => {
  try {
    const result = await listLLMConfigs()
    llmConfigMissing.value = !isActiveLlmConfigReady(result)
  } catch {
    llmConfigMissing.value = false
  }
}

const loadOutlineSession = async () => {
  const projectId = selectedProjectId.value
  const token = ++sessionLoadToken
  if (projectId === null) {
    resetSessionState()
    return
  }

  loading.value = true
  try {
    const [session, allCharacters] = await Promise.all([
      resolveOutlineSession(projectId),
      listProjectCharacters(projectId, { includeArchived: true }).catch(() => null),
    ])
    if (token !== sessionLoadToken || projectId !== selectedProjectId.value) return
    threadId.value = session.thread_id
    versions.value = session.outline_versions
    characters.value = allCharacters ?? session.characters
    pendingExtraction.value = session.pending_extraction
    messages.value = session.messages.map((message) => ({
      id: messageId.value++,
      role: message.role,
      content: message.content,
    }))
  } catch (error) {
    if (token === sessionLoadToken) {
      ElMessage.error(apiErrorMessage(error, t, t('outline.errors.loadSession')))
    }
  } finally {
    if (token === sessionLoadToken) loading.value = false
  }
}

const loadProjects = async () => {
  try {
    await projectContext.refreshProjects()
  } catch {
    ElMessage.error(t('projects.loadError'))
  }
}

const handleProjectCreated = async (project: Project) => {
  if (outlineEditingDirty.value) {
    const confirmed = await confirmDiscardOutlineIfDirty()
    if (!confirmed) return
    outlinePanelRef.value?.closeOutlineEditor()
    outlineEditingDirty.value = false
  }
  selectedProjectId.value = project.id
  await router.replace({ query: { project_id: String(project.id) } })
}

const handleProjectSelected = async (projectId: number) => {
  if (projectId !== selectedProjectId.value && outlineEditingDirty.value) {
    const confirmed = await confirmDiscardOutlineIfDirty()
    if (!confirmed) return
    outlinePanelRef.value?.closeOutlineEditor()
    outlineEditingDirty.value = false
  }
  selectedProjectId.value = projectId
  await router.replace({ query: { project_id: String(projectId) } })
}

const sendMessage = async (content: string) => {
  if (!threadId.value || streaming.value || llmConfigMissing.value) return

  const userMessage: ConversationMessage = {
    id: messageId.value++,
    role: 'user',
    content,
  }
  const agentMessage: ConversationMessage = {
    id: messageId.value++,
    role: 'agent',
    content: '',
    streaming: true,
  }
  messages.value.push(userMessage, agentMessage)
  const agentMessageId = agentMessage.id
  const projectId = selectedProjectId.value
  const conversationThread = threadId.value
  const isCurrentConversation = () =>
    projectId === selectedProjectId.value && conversationThread === threadId.value

  abortActiveChat(false)
  const controller = new AbortController()
  chatAbortController = controller
  streamingAgentMessageId = agentMessageId
  streaming.value = true

  const mergeSavedVersion = (saved: OutlineVersion) => {
    versions.value = [
      saved,
      ...versions.value
        .filter((item) => item.version_id !== saved.version_id)
        .map((item) => ({ ...item, status: 'archived' })),
    ]
  }

  try {
    await streamOutlineChat({
      threadId: conversationThread,
      message: content,
      outputLanguage: outputLanguage.value,
      signal: controller.signal,
      onToken: (text) => {
        if (!isCurrentConversation() || controller.signal.aborted) return
        updateMessage(agentMessageId, (message) => ({
          ...message,
          content: message.content + text,
        }))
      },
      onOutlineSaved: (saved) => {
        if (!isCurrentConversation()) return
        mergeSavedVersion(saved)
      },
      onDone: (_doneThreadId, saved) => {
        if (!isCurrentConversation()) return
        if (saved) mergeSavedVersion(saved)
        updateMessage(agentMessageId, (message) => ({
          ...message,
          streaming: false,
        }))
      },
      onError: (error) => {
        if (!isCurrentConversation() || controller.signal.aborted) return
        updateMessage(agentMessageId, (currentMessage) => ({
          ...currentMessage,
          streaming: false,
        }))
        ElMessage.error(apiErrorMessage(error, t, t('outline.errors.stream')))
      },
    })
  } catch (error) {
    if (controller.signal.aborted) return
    updateMessage(agentMessageId, (message) => ({
      ...message,
      streaming: false,
    }))
    if (isCurrentConversation()) {
      ElMessage.error(apiErrorMessage(error, t, t('outline.errors.stream')))
    }
  } finally {
    if (chatAbortController === controller) {
      chatAbortController = null
      streamingAgentMessageId = null
      streaming.value = false
    }
    if (isCurrentConversation()) {
      updateMessage(agentMessageId, (message) => ({
        ...message,
        streaming: false,
      }))
    }
  }
}

const applyProjectSwitch = (nextProjectId: number | null, previousProjectId: number | null) => {
  resetSessionState()
  const isProjectSwitch = previousProjectId !== null
  if (isProjectSwitch) {
    activeOutlineTab.value = 'outline'
    mobilePane.value = 'chat'
  }
  if (nextProjectId === null) return
  const nextQuery: LocationQueryRaw = { ...route.query, project_id: String(nextProjectId) }
  if (isProjectSwitch) delete nextQuery.tab
  if (routeProjectId.value !== nextProjectId || (isProjectSwitch && route.query.tab !== undefined)) {
    void router.replace({ query: nextQuery })
  }
  void loadOutlineSession()
}

onMounted(async () => {
  const previousProjectId = selectedProjectId.value
  await Promise.all([loadProjects(), checkLlmConfig()])
  if (selectedProjectId.value !== null && selectedProjectId.value === previousProjectId) {
    await loadOutlineSession()
  }
})

onBeforeUnmount(() => {
  abortActiveChat(false)
})

watch(
  () => route.query.tab,
  (rawTab) => {
    const parsed = parseOutlineTab(rawTab)
    activeOutlineTab.value = parsed
    const explicitTab = Array.isArray(rawTab) ? rawTab[0] : rawTab
    if (explicitTab === 'characters' || explicitTab === 'versions') {
      mobilePane.value = 'outline'
    }
  },
)

watch(selectedProjectId, (nextProjectId, previousProjectId) => {
  if (revertingProjectSwitch) {
    revertingProjectSwitch = false
    return
  }
  if (nextProjectId === previousProjectId) return
  // 存在未保存的大纲手改草稿时，拦截顶栏或外部切项目动作，确认放弃后才重置会话。
  if (previousProjectId !== null && outlineEditingDirty.value) {
    void (async () => {
      const confirmed = await confirmDiscardOutlineIfDirty()
      if (!confirmed) {
        revertingProjectSwitch = true
        selectedProjectId.value = previousProjectId
        // TopBar.switchProject 会先更新 URL 的 ?project_id=，取消切换时同步回退路由参数。
        if (routeProjectId.value !== previousProjectId) {
          const restoredQuery: LocationQueryRaw = {
            ...route.query,
            project_id: String(previousProjectId),
          }
          if (activeOutlineTab.value !== 'outline' && restoredQuery.tab === undefined) {
            restoredQuery.tab = activeOutlineTab.value
          }
          void router.replace({ query: restoredQuery })
        }
        return
      }
      outlinePanelRef.value?.closeOutlineEditor()
      outlineEditingDirty.value = false
      applyProjectSwitch(nextProjectId, previousProjectId)
    })()
    return
  }
  applyProjectSwitch(nextProjectId, previousProjectId)
})

watch(routeProjectId, (nextProjectId) => {
  if (nextProjectId === selectedProjectId.value) return
  const matchedProject = projects.value.find((project) => project.id === nextProjectId)
  if (matchedProject !== undefined) {
    selectedProjectId.value = matchedProject.id
  }
})
</script>

<template>
  <section class="outline-page" :aria-busy="loadingProjects || loading">
    <template v-if="selectedProjectId !== null">
      <WorkspaceContextBar
        class="outline-page__bar"
        :aria-label="t('outline.context.label')"
        :next-label="isOutlineConfirmed ? t('outline.readiness.openScripts') : undefined"
        :next-to="scriptsHandoffLocation"
      >
        <span class="outline-context__version tabular">
          {{
            currentOutlineVersion
              ? t('outline.context.version', { version: currentOutlineVersion.version_no })
              : t('outline.context.noVersion')
          }}
        </span>
        <el-tag :type="contextStatusTag.type" effect="plain" size="small">
          {{ contextStatusTag.label }}
        </el-tag>
        <span v-if="activeCharacterCount > 0" class="outline-context__meta tabular">
          {{
            t(
              'outline.readiness.characterCount',
              { count: activeCharacterCount },
              activeCharacterCount,
            )
          }}
        </span>

        <template #actions>
          <el-popover placement="bottom-end" :width="260" trigger="click">
            <template #reference>
              <el-button
                size="small"
                :plain="outputLanguage !== null"
                :text="outputLanguage === null"
                :type="outputLanguage !== null ? 'primary' : undefined"
                :icon="Setting"
                :disabled="loading || streaming || extracting"
                :aria-label="t('aiOutputLanguage.label')"
                data-testid="outline-output-language-trigger"
              >
                <span v-if="outputLanguage !== null">
                  {{
                    t('aiOutputLanguage.overrideBadge', {
                      lang: t(`aiOutputLanguage.names.${outputLanguage}`),
                    })
                  }}
                </span>
              </el-button>
            </template>
            <div class="outline-lang-popover">
              <strong class="outline-lang-popover__title">{{ t('aiOutputLanguage.label') }}</strong>
              <OutputLanguageSelect
                v-model="outputLanguage"
                variant="form"
                :disabled="loading || streaming || extracting"
                test-id="outline-output-language"
              />
            </div>
          </el-popover>
        </template>
      </WorkspaceContextBar>

      <StageStatusStrip class="outline-page__strip" :items="outlineStageItems" />

      <JobInlineBanner
        v-if="showExtractionBanner && extractionBannerStatus"
        class="outline-page__banner"
        :status="extractionBannerStatus"
        :title="t('outline.extraction.bannerTitle')"
        :summary="extracting ? t('outline.extraction.runningSummary') : null"
        lane="llm"
        :show-progress="extracting"
        :show-percentage="false"
        :error-code="currentExtractionJob?.error_code ?? currentExtractionRunState?.errorCode ?? null"
        :error-params="
          currentExtractionJob?.error_params ?? currentExtractionRunState?.errorParams ?? null
        "
        :can-pause="extracting"
        :pausing="pausingExtraction"
        :cancel-requested="Boolean(currentExtractionJob?.cancel_requested)"
        :dismissible="!extracting"
        @pause="pauseExtraction"
        @dismiss="currentExtractionJob && (dismissedExtractionJobId = currentExtractionJob.id)"
      />

      <EmptyGuidance
        v-if="llmConfigMissing"
        class="outline-page__llm-guidance"
        kind="missing-llm"
        compact
      />
    </template>

    <el-skeleton
      v-if="loadingProjects && selectedProjectId === null"
      class="outline-workspace__loading sheet"
      :rows="9"
      animated
    />

    <EmptyGuidance
      v-else-if="selectedProjectId === null"
      class="outline-workspace__empty"
      kind="missing-project"
      :title="projects.length === 0 ? undefined : t('outline.errors.missingProject')"
      :description="projects.length === 0 ? undefined : t('ux.createProjectHint')"
      :action-label="projects.length === 0 ? undefined : t('shell.manageProjects')"
      @action="projectManagerVisible = true"
    />

    <template v-else>
      <div
        class="outline-mobile-tabs sheet"
        role="tablist"
        :aria-label="t('outline.mobileTabs.ariaLabel')"
      >
        <button
          id="outline-mobile-tab-chat"
          ref="chatTabButtonRef"
          type="button"
          role="tab"
          class="outline-mobile-tabs__btn"
          :class="{ 'is-active': mobilePane === 'chat' }"
          :aria-selected="mobilePane === 'chat'"
          aria-controls="outline-mobile-panel-chat"
          :tabindex="mobilePane === 'chat' ? 0 : -1"
          @click="selectMobilePane('chat')"
          @keydown="handleMobileTabKeydown"
        >
          <span>{{ t('outline.mobileTabs.conversation') }}</span>
          <span v-if="messages.length > 0" class="count-pill tabular">{{ messages.length }}</span>
        </button>
        <button
          id="outline-mobile-tab-outline"
          ref="outlineTabButtonRef"
          type="button"
          role="tab"
          class="outline-mobile-tabs__btn"
          :class="{ 'is-active': mobilePane === 'outline' }"
          :aria-selected="mobilePane === 'outline'"
          aria-controls="outline-mobile-panel-outline"
          :tabindex="mobilePane === 'outline' ? 0 : -1"
          @click="selectMobilePane('outline')"
          @keydown="handleMobileTabKeydown"
        >
          <span>{{ t('outline.mobileTabs.outline') }}</span>
          <span v-if="versions.length > 0" class="count-pill tabular">
            v{{ currentOutlineVersion?.version_no }}
          </span>
        </button>
      </div>

      <div class="outline-workspace" :class="`outline-workspace--pane-${mobilePane}`">
        <div
          id="outline-mobile-panel-chat"
          role="tabpanel"
          aria-labelledby="outline-mobile-tab-chat"
          class="outline-workspace__chat-col"
        >
          <ConversationPanel
            :messages="messages"
            :thread-id="threadId"
            :loading="loading"
            :streaming="streaming"
            :disabled="isChatDisabled"
            @send="sendMessage"
            @cancel="abortActiveChat(true)"
          />
        </div>
        <div
          id="outline-mobile-panel-outline"
          role="tabpanel"
          aria-labelledby="outline-mobile-tab-outline"
          class="outline-workspace__outline-col"
        >
          <OutlinePanel
            ref="outlinePanelRef"
            :outline="currentOutline"
            :versions="versions"
            :characters="characters"
            :pending-extraction="pendingExtraction"
            :loading="loading"
            :confirming="confirming"
            :saving-outline="savingOutline"
            :extracting="extracting"
            :activating-version-id="activatingVersionId"
            :active-tab="activeOutlineTab"
            :llm-config-missing="llmConfigMissing"
            @update:active-tab="setOutlineTab"
            @outline-dirty-change="outlineEditingDirty = $event"
            @confirm="confirmCurrentOutline"
            @save-outline="handleSaveOutline"
            @activate-version="handleActivateVersion"
            @extract-characters="handleTriggerExtraction"
            @open-extraction-diff="diffDrawerVisible = true"
            @create-character="openCreateCharacter"
            @edit-character="openEditCharacter"
            @toggle-character-status="handleToggleCharacterStatus"
            @delete-character="handleDeleteCharacter"
          />
        </div>
      </div>
    </template>

    <ProjectCharacterDialog
      v-model="characterDialogVisible"
      :character="editingCharacter"
      :saving="savingCharacter"
      @create="handleCreateCharacter"
      @update="handleUpdateCharacter"
    />

    <CharacterExtractionDiffDrawer
      v-model="diffDrawerVisible"
      :proposal="pendingExtraction"
      :applying="applyingProposal"
      :discarding="discardingProposal"
      @apply="handleApplyProposal"
      @discard="handleDiscardProposal"
    />

    <ProjectManagerDialog
      v-model="projectManagerVisible"
      @created="handleProjectCreated"
      @select="handleProjectSelected"
    />
  </section>
</template>

<style scoped>
.outline-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: calc(100dvh - var(--topbar-height) - 40px);
  min-width: 0;
}

.outline-page__bar,
.outline-page__strip,
.outline-page__banner,
.outline-page__llm-guidance {
  flex-shrink: 0;
}

.outline-context__version {
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
}

.outline-context__meta {
  color: var(--c-ink-secondary);
  font-size: 12px;
}

.outline-lang-popover {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.outline-lang-popover__title {
  font-size: 12px;
  font-weight: 600;
  color: var(--c-ink-secondary);
}

.outline-mobile-tabs {
  display: none;
  flex-shrink: 0;
  gap: 6px;
  padding: 4px;
}

.outline-mobile-tabs__btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  flex: 1 1 0;
  min-height: 36px;
  padding: 6px 12px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--c-ink-secondary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}

.outline-mobile-tabs__btn.is-active {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-weight: 600;
}

.outline-workspace {
  display: grid;
  grid-template-columns: minmax(0, 48fr) minmax(0, 52fr);
  gap: 16px;
  flex: 1 1 0;
  min-height: 460px;
}

.outline-workspace__chat-col,
.outline-workspace__outline-col {
  position: relative;
  min-width: 0;
  min-height: 0;
}

.outline-workspace__chat-col > :deep(*),
.outline-workspace__outline-col > :deep(*) {
  position: absolute;
  inset: 0;
}

.outline-workspace__empty {
  margin-top: 8px;
}

@media (max-width: 1023.98px) {
  .outline-mobile-tabs {
    display: flex;
  }

  .outline-workspace {
    grid-template-columns: minmax(0, 1fr);
  }

  .outline-workspace--pane-chat .outline-workspace__outline-col,
  .outline-workspace--pane-outline .outline-workspace__chat-col {
    display: none;
  }
}
</style>
