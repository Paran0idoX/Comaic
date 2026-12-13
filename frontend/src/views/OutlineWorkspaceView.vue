<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter, type LocationQueryRaw, type RouteLocationRaw } from 'vue-router'

import { ApiError, apiErrorMessage } from '@/api/errors'
import type { BackgroundJob, JobStatus } from '@/api/jobs'
import {
  confirmOutlineVersion,
  resolveOutlineSession,
  streamOutlineChat,
  type OutlineVersion,
} from '@/api/outline'
import type { Project } from '@/api/projects'
import { listLLMConfigs, type AIOutputLanguageOverride } from '@/api/settings'
import JobInlineBanner from '@/components/jobs/JobInlineBanner.vue'
import ProjectManagerDialog from '@/components/layout/ProjectManagerDialog.vue'
import ConversationPanel, {
  type ConversationMessage,
} from '@/components/outline/ConversationPanel.vue'
import OutlinePanel, { type OutlineVersionItem } from '@/components/outline/OutlinePanel.vue'
import {
  buildOutlineStageItems,
  isActiveLlmConfigReady,
  parseOutlineTab,
  type OutlinePanelTab,
} from '@/components/outline/outlineUi'
import EmptyGuidance from '@/components/workspace/EmptyGuidance.vue'
import StageStatusStrip from '@/components/workspace/StageStatusStrip.vue'
import WorkspaceContextBar from '@/components/workspace/WorkspaceContextBar.vue'
import { useJob } from '@/composables/useJob'
import {
  createOutlineSnapshotRunState,
  reduceOutlineSnapshotEvent,
  type OutlineSnapshotRunState,
} from '@/runs/outlineSnapshot'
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
const outputLanguage = ref<AIOutputLanguageOverride>(null)
const pausingSnapshot = ref(false)
const llmConfigMissing = ref(false)
const projectManagerVisible = ref(false)
const dismissedSnapshotJobId = ref<number | null>(null)
const sessionId = ref<number | null>(null)
const threadId = ref('')
const messages = ref<ConversationMessage[]>([])
const versions = ref<OutlineVersionItem[]>([])
const messageId = ref(1)
const activeOutlineTab = ref<OutlinePanelTab>(parseOutlineTab(route.query.tab))
const mobilePane = ref<'chat' | 'outline'>(activeOutlineTab.value === 'outline' ? 'chat' : 'outline')
let sessionLoadToken = 0
let chatAbortController: AbortController | null = null
let streamingAgentMessageId: number | null = null

const routeProjectId = computed(() => {
  const rawProjectId = route.query.project_id
  const value = Array.isArray(rawProjectId) ? rawProjectId[0] : rawProjectId
  const parsed = Number(value)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null
})

const currentOutline = computed(() => versions.value[0]?.outline ?? '')
const currentOutlineVersion = computed(() => versions.value[0] ?? null)
const currentCharacterCount = computed(() => currentOutlineVersion.value?.characters.length ?? 0)
const isOutlineConfirmed = computed(() => Boolean(currentOutlineVersion.value?.confirmed_at))
const hasWorkspaceContent = computed(
  () => messages.value.length > 0 || currentOutline.value.trim().length > 0,
)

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

const toOutlineVersionItem = (version: OutlineVersion): OutlineVersionItem => ({
  version_id: version.version_id,
  version_no: version.version_no,
  outline: version.outline,
  status: version.status,
  created_at: version.created_at,
  confirmed_at: version.confirmed_at,
  characters: version.characters,
})

const appendVersion = (version: OutlineVersion) => {
  const nextVersion = toOutlineVersionItem(version)
  versions.value = [
    nextVersion,
    ...versions.value
      .filter((item) => item.version_id !== nextVersion.version_id)
      .map((item) => ({
        ...item,
        status: 'archived',
      })),
  ].slice(0, 5)
}

const refreshOutlineVersions = async (projectId: number, expectedSessionId: number) => {
  try {
    const session = await resolveOutlineSession(projectId)
    if (projectId !== selectedProjectId.value || sessionId.value !== expectedSessionId) return
    versions.value = session.outline_versions.map(toOutlineVersionItem)
  } catch {
    // 版本补拉失败不影响当前对话内容；用户刷新或再次进入会重新同步。
  }
}

const snapshotJob = useJob<OutlineSnapshotRunState>('conversation_session', sessionId, {
  reducer: reduceOutlineSnapshotEvent,
  initialState: () => createOutlineSnapshotRunState(sessionId.value, selectedProjectId.value),
  autoDiscover: true,
  discoverActiveOnly: true,
  enabled: () => sessionId.value !== null,
  onEvent: (event, currentJob) => {
    if (currentJob && currentJob.project_id !== null && currentJob.project_id !== selectedProjectId.value) {
      return
    }
    if (event.type === 'progress' && event.data.kind === 'outline_saved' && event.data.outline) {
      appendVersion(event.data.outline as OutlineVersion)
    }
  },
  onDone: (job, runState) => {
    if (job.project_id !== null && job.project_id !== selectedProjectId.value) return
    if (job.status === 'succeeded') {
      if (runState.savedOutline) {
        appendVersion(runState.savedOutline)
      } else if (selectedProjectId.value !== null && sessionId.value !== null) {
        void refreshOutlineVersions(selectedProjectId.value, sessionId.value)
      }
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
          t('outline.errors.stream'),
        ),
      )
    }
  },
})

const snapshotSaving = computed(() => snapshotJob.isActive.value)
const currentSnapshotJob = computed<BackgroundJob | null>(() => snapshotJob.job?.value ?? null)
const currentSnapshotRunState = computed<OutlineSnapshotRunState | null>(
  () => snapshotJob.state?.value ?? null,
)
const snapshotBannerStatus = computed<JobStatus | null>(() => {
  const status = snapshotJob.status?.value ?? currentSnapshotJob.value?.status ?? null
  if (status) return status
  return snapshotSaving.value ? 'running' : null
})
const showSnapshotBanner = computed(() => {
  if (snapshotSaving.value) return true
  const job = currentSnapshotJob.value
  if (!job) return false
  if (dismissedSnapshotJobId.value === job.id) return false
  return job.status === 'failed' || job.status === 'suspended'
})
const snapshotBannerTitle = computed(() => {
  if (snapshotBannerStatus.value === 'failed') return t('outline.snapshot.failed')
  if (snapshotBannerStatus.value === 'suspended') return t('outline.snapshot.paused')
  return t('outline.snapshot.savingLabel')
})
const snapshotBannerSummary = computed<string | null>(() => {
  if (!snapshotSaving.value) return null
  if (currentSnapshotRunState.value?.phase === 'extracting_characters') {
    return t('outline.snapshot.extractingCharacters')
  }
  return t('outline.snapshot.saving')
})
const snapshotBannerErrorCode = computed(
  () => currentSnapshotJob.value?.error_code ?? currentSnapshotRunState.value?.errorCode ?? null,
)
const snapshotBannerErrorParams = computed(
  () => currentSnapshotJob.value?.error_params ?? currentSnapshotRunState.value?.errorParams ?? null,
)

const isDisabled = computed(
  () =>
    loading.value ||
    selectedProjectId.value === null ||
    !threadId.value ||
    snapshotSaving.value ||
    llmConfigMissing.value,
)

const confirmCurrentOutline = async () => {
  const projectId = selectedProjectId.value
  const currentVersion = versions.value[0]
  if (!currentVersion || confirming.value) {
    return
  }
  confirming.value = true
  try {
    const confirmed = await confirmOutlineVersion(currentVersion.version_id)
    if (projectId !== selectedProjectId.value) return
    appendVersion(confirmed)
    ElMessage.success(t('outline.panel.confirmSuccess'))
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('outline.errors.confirm')))
  } finally {
    confirming.value = false
  }
}

const outlineStageItems = computed(() =>
  buildOutlineStageItems({
    hasOutline: Boolean(currentOutline.value),
    characterCount: currentCharacterCount.value,
    isConfirmed: isOutlineConfirmed.value,
    confirming: confirming.value,
    onConfirm: () => {
      void confirmCurrentOutline()
    },
    t,
  }),
)

const updateMessage = (
  targetMessageId: number,
  update: (message: ConversationMessage) => ConversationMessage,
) => {
  // token 流式到达时必须更新响应式数组里的对象，避免外部原始对象变更不触发渲染。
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

const cancelActiveChat = () => {
  abortActiveChat(true)
}

const resetSessionState = () => {
  abortActiveChat(false)
  dismissedSnapshotJobId.value = null
  sessionId.value = null
  threadId.value = ''
  messages.value = []
  versions.value = []
}

const setOutlineTab = (nextTab: OutlinePanelTab) => {
  const normalized = parseOutlineTab(nextTab)
  activeOutlineTab.value = normalized
  const nextQuery: LocationQueryRaw = { ...route.query, tab: normalized }
  if (route.query.tab !== normalized) {
    void router.replace({ query: nextQuery })
  }
}

const checkLlmConfig = async () => {
  try {
    const result = await listLLMConfigs()
    llmConfigMissing.value = !isActiveLlmConfigReady(result)
  } catch {
    // 读取 LLM 配置列表失败时不阻断既有会话操作。
    llmConfigMissing.value = false
  }
}

const loadOutlineSession = async () => {
  const projectId = selectedProjectId.value
  const token = ++sessionLoadToken
  if (selectedProjectId.value === null) {
    resetSessionState()
    return
  }

  loading.value = true
  try {
    const session = await resolveOutlineSession(projectId!)
    if (token !== sessionLoadToken || projectId !== selectedProjectId.value) return
    sessionId.value = session.session_id
    threadId.value = session.thread_id
    versions.value = session.outline_versions.map(toOutlineVersionItem)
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
  selectedProjectId.value = project.id
  await router.replace({ query: { project_id: String(project.id) } })
}

const handleProjectSelected = async (projectId: number) => {
  selectedProjectId.value = projectId
  await router.replace({ query: { project_id: String(projectId) } })
}

const pauseOutlineSnapshot = async () => {
  if (pausingSnapshot.value) return
  pausingSnapshot.value = true
  try {
    await snapshotJob.suspend()
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('outline.errors.stream')))
  } finally {
    pausingSnapshot.value = false
  }
}

const dismissSnapshotBanner = () => {
  if (currentSnapshotJob.value) {
    dismissedSnapshotJobId.value = currentSnapshotJob.value.id
  }
}

const attachSnapshotJob = (
  job: BackgroundJob,
  projectId: number | null,
  isCurrent: () => boolean,
) => {
  dismissedSnapshotJobId.value = null
  jobsStore.upsertJob(job)
  activityCenter.upsertActivity({
    id: `outline-snapshot-${job.target_id}`,
    kind: 'outlineSnapshot',
    label: t('outline.snapshot.savingLabel'),
    status: normalizeActivityStatus(job.status),
    progress: null,
    route: `/outline?project_id=${projectId ?? ''}&session_id=${job.target_id}`,
    projectId,
    jobId: job.id,
    sessionId: job.target_id,
  })
  if (isCurrent()) {
    snapshotJob.attach(job)
  }
}

const sendMessage = async (content: string) => {
  if (!threadId.value || streaming.value || snapshotSaving.value || llmConfigMissing.value) {
    return
  }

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
  let attachedSnapshotJobId: number | null = null
  const ensureSnapshotJobAttached = (job: BackgroundJob) => {
    if (attachedSnapshotJobId === job.id) return
    attachedSnapshotJobId = job.id
    attachSnapshotJob(job, projectId, isCurrentConversation)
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
      onOutline: (outline) => {
        if (!isCurrentConversation()) return
        appendVersion(outline)
      },
      onSnapshotJob: (job) => {
        ensureSnapshotJobAttached(job)
      },
      onDone: (_doneThreadId, doneSnapshotJob) => {
        if (doneSnapshotJob) {
          ensureSnapshotJobAttached(doneSnapshotJob)
        }
        if (!isCurrentConversation()) return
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
  if (nextProjectId === previousProjectId) {
    return
  }
  resetSessionState()
  const isProjectSwitch = previousProjectId !== null
  if (isProjectSwitch) {
    // 切换项目后右栏自动重置回「当前大纲」，并清理旧项目的 ?tab= 查询参数。
    activeOutlineTab.value = 'outline'
    mobilePane.value = 'chat'
  }
  if (nextProjectId === null) {
    return
  }
  const nextQuery: LocationQueryRaw = { ...route.query, project_id: String(nextProjectId) }
  if (isProjectSwitch) {
    delete nextQuery.tab
  }
  if (routeProjectId.value !== nextProjectId || (isProjectSwitch && route.query.tab !== undefined)) {
    void router.replace({ query: nextQuery })
  }
  void loadOutlineSession()
})

watch(routeProjectId, (nextProjectId) => {
  if (nextProjectId === selectedProjectId.value) {
    return
  }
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
        <span v-if="currentCharacterCount > 0" class="outline-context__meta tabular">
          {{ t('outline.readiness.characterCount', { count: currentCharacterCount }, currentCharacterCount) }}
        </span>
      </WorkspaceContextBar>

      <StageStatusStrip
        class="outline-page__strip"
        :items="outlineStageItems"
      />

      <JobInlineBanner
        v-if="showSnapshotBanner && snapshotBannerStatus"
        class="outline-page__banner"
        :status="snapshotBannerStatus"
        :title="snapshotBannerTitle"
        :summary="snapshotBannerSummary"
        lane="llm"
        :show-progress="snapshotSaving"
        :show-percentage="false"
        :locked="snapshotSaving"
        :read-only-lock-note="t('outline.snapshot.lockNote')"
        :error-code="snapshotBannerErrorCode"
        :error-params="snapshotBannerErrorParams"
        :can-pause="snapshotSaving"
        :pausing="pausingSnapshot"
        :cancel-requested="Boolean(currentSnapshotJob?.cancel_requested)"
        :pause-label="t('outline.snapshot.pause')"
        :dismissible="!snapshotSaving"
        @pause="pauseOutlineSnapshot"
        @dismiss="dismissSnapshotBanner"
      />

      <EmptyGuidance
        v-if="llmConfigMissing"
        class="outline-page__llm-guidance"
        kind="missing-llm"
        :compact="hasWorkspaceContent"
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

    <template v-else-if="!llmConfigMissing || hasWorkspaceContent">
      <div
        class="outline-mobile-tabs sheet"
        role="tablist"
        :aria-label="t('outline.mobileTabs.ariaLabel')"
      >
        <button
          type="button"
          role="tab"
          class="outline-mobile-tabs__btn"
          :class="{ 'is-active': mobilePane === 'chat' }"
          :aria-selected="mobilePane === 'chat'"
          @click="mobilePane = 'chat'"
        >
          <span>{{ t('outline.mobileTabs.conversation') }}</span>
          <span v-if="messages.length > 0" class="count-pill tabular">{{ messages.length }}</span>
        </button>
        <button
          type="button"
          role="tab"
          class="outline-mobile-tabs__btn"
          :class="{ 'is-active': mobilePane === 'outline' }"
          :aria-selected="mobilePane === 'outline'"
          @click="mobilePane = 'outline'"
        >
          <span>{{ t('outline.mobileTabs.outline') }}</span>
          <span v-if="versions.length > 0" class="count-pill tabular">
            v{{ currentOutlineVersion?.version_no }}
          </span>
        </button>
      </div>

      <div
        class="outline-workspace"
        :class="`outline-workspace--pane-${mobilePane}`"
      >
        <div class="outline-workspace__chat-col">
          <ConversationPanel
            v-model:output-language="outputLanguage"
            :messages="messages"
            :thread-id="threadId"
            :loading="loading"
            :streaming="streaming"
            :disabled="isDisabled"
            @send="sendMessage"
            @cancel="cancelActiveChat"
          />
        </div>
        <div class="outline-workspace__outline-col">
          <OutlinePanel
            :outline="currentOutline"
            :versions="versions"
            :loading="loading"
            :confirming="confirming"
            :active-tab="activeOutlineTab"
            @update:active-tab="setOutlineTab"
            @confirm="confirmCurrentOutline"
          />
        </div>
      </div>
    </template>

    <ProjectManagerDialog
      v-model="projectManagerVisible"
      @created="handleProjectCreated"
      @select="handleProjectSelected"
    />
  </section>
</template>

<style scoped>
/* 纯 CSS 锁高工作台：常态占据顶栏下剩余视口、双栏各自内部滚动；顶部横幅叠加时保留最低可用高度不压塌聊天区。 */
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

.outline-mobile-tabs__btn:hover {
  background: var(--c-surface-subtle);
  color: var(--c-ink-primary);
}

.outline-mobile-tabs__btn.is-active {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
  font-weight: 600;
}

.outline-workspace {
  display: grid;
  grid-template-columns: minmax(0, 52fr) minmax(0, 48fr);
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

/* 子面板以绝对定位贴满网格单元格，避免长对话或长大纲撑破锁高视口，同时保留 min-height 兜底。 */
.outline-workspace__chat-col > :deep(*),
.outline-workspace__outline-col > :deep(*) {
  position: absolute;
  inset: 0;
}

.outline-workspace__empty {
  margin-top: 8px;
}

.outline-workspace__loading {
  flex: 1;
  min-height: 420px;
  padding: 28px;
}

@media (max-width: 1023.98px) {
  .outline-page {
    min-height: calc(100dvh - var(--topbar-height) - 32px);
  }

  .outline-mobile-tabs {
    display: flex;
  }

  .outline-workspace {
    grid-template-columns: minmax(0, 1fr);
    min-height: 440px;
  }

  .outline-workspace--pane-chat .outline-workspace__outline-col,
  .outline-workspace--pane-outline .outline-workspace__chat-col {
    display: none;
  }
}

@media (max-width: 767.98px) {
  .outline-page {
    min-height: calc(100dvh - var(--topbar-height) - 24px);
    gap: 10px;
  }

  .outline-workspace {
    min-height: 400px;
  }
}
</style>
