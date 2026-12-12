<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'

import ConversationPanel, {
  type ConversationMessage,
} from '@/components/outline/ConversationPanel.vue'
import OutlinePanel, { type OutlineVersionItem } from '@/components/outline/OutlinePanel.vue'
import { ApiError, apiErrorMessage } from '@/api/errors'
import type { BackgroundJob } from '@/api/jobs'
import {
  confirmOutlineVersion,
  resolveOutlineSession,
  streamOutlineChat,
  type OutlineVersion,
} from '@/api/outline'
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
import WorkflowReadiness, {
  type ReadinessItem,
} from '@/components/workspace/WorkflowReadiness.vue'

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
const sessionId = ref<number | null>(null)
const threadId = ref('')
const messages = ref<ConversationMessage[]>([])
const versions = ref<OutlineVersionItem[]>([])
const messageId = ref(1)
let sessionLoadToken = 0
let chatAbortController: AbortController | null = null

const routeProjectId = computed(() => {
  const rawProjectId = route.query.project_id
  const value = Array.isArray(rawProjectId) ? rawProjectId[0] : rawProjectId
  const parsed = Number(value)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null
})

const currentOutline = computed(() => versions.value[0]?.outline ?? '')
const currentOutlineVersion = computed(() => versions.value[0] ?? null)
const outlineReadinessItems = computed<ReadinessItem[]>(() => [
  {
    key: 'outline',
    label: t('outline.readiness.outline'),
    detail: currentOutline.value
      ? t('outline.readiness.snapshotReady')
      : t('outline.readiness.snapshotMissing'),
    status: currentOutline.value ? 'ready' : 'pending',
  },
  {
    key: 'characters',
    label: t('outline.readiness.characters'),
    detail: t('outline.readiness.characterCount', {
      count: currentOutlineVersion.value?.characters.length ?? 0,
    }),
    status: (currentOutlineVersion.value?.characters.length ?? 0) > 0 ? 'ready' : 'pending',
  },
  {
    key: 'confirmation',
    label: t('outline.readiness.confirmation'),
    detail: currentOutlineVersion.value?.confirmed_at
      ? t('outline.panel.confirmed')
      : t('outline.readiness.confirmationPending'),
    status: currentOutlineVersion.value?.confirmed_at ? 'ready' : 'blocked',
  },
  {
    key: 'next',
    label: t('outline.readiness.next'),
    detail: currentOutlineVersion.value?.confirmed_at
      ? t('outline.readiness.canPlanScripts')
      : t('outline.readiness.confirmFirst'),
    status: currentOutlineVersion.value?.confirmed_at ? 'ready' : 'info',
    to: currentOutlineVersion.value?.confirmed_at
      ? {
          path: '/scripts',
          query: {
            project_id: String(selectedProjectId.value),
            outline_version_id: String(currentOutlineVersion.value.version_id),
          },
        }
      : undefined,
    actionLabel: currentOutlineVersion.value?.confirmed_at
      ? t('outline.readiness.openScripts')
      : undefined,
  },
])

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
const isDisabled = computed(
  () => loading.value || selectedProjectId.value === null || !threadId.value || snapshotSaving.value,
)

const abortActiveChat = () => {
  if (chatAbortController !== null) {
    chatAbortController.abort()
    chatAbortController = null
  }
}

const resetSessionState = () => {
  abortActiveChat()
  sessionId.value = null
  threadId.value = ''
  messages.value = []
  versions.value = []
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
    if (token === sessionLoadToken) ElMessage.error(apiErrorMessage(error, t, t('outline.errors.loadSession')))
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

const pauseOutlineSnapshot = async () => {
  try {
    await snapshotJob.suspend()
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('outline.errors.stream')))
  }
}

const updateMessage = (messageId: number, update: (message: ConversationMessage) => ConversationMessage) => {
  // token 流式到达时必须更新响应式数组里的对象，避免外部原始对象变更不触发渲染。
  messages.value = messages.value.map((message) =>
    message.id === messageId ? update(message) : message,
  )
}

const attachSnapshotJob = (job: BackgroundJob, projectId: number | null, isCurrent: () => boolean) => {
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
  if (!threadId.value || streaming.value || snapshotSaving.value) {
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

  abortActiveChat()
  const controller = new AbortController()
  chatAbortController = controller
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
      signal: controller.signal,
      onToken: (text) => {
        if (!isCurrentConversation()) return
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
        if (!isCurrentConversation()) return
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
    if (isCurrentConversation()) ElMessage.error(apiErrorMessage(error, t, t('outline.errors.stream')))
  } finally {
    if (chatAbortController === controller) {
      chatAbortController = null
    }
    updateMessage(agentMessageId, (message) => ({
      ...message,
      streaming: false,
    }))
    streaming.value = false
  }
}

onMounted(async () => {
  const previousProjectId = selectedProjectId.value
  await loadProjects()
  if (selectedProjectId.value !== null && selectedProjectId.value === previousProjectId) {
    await loadOutlineSession()
  }
})

onBeforeUnmount(() => {
  abortActiveChat()
})

watch(selectedProjectId, (nextProjectId, previousProjectId) => {
  if (nextProjectId === previousProjectId) {
    return
  }
  resetSessionState()
  if (nextProjectId === null) {
    return
  }
  if (routeProjectId.value !== nextProjectId) {
    void router.replace({
      query: {
        ...route.query,
        project_id: String(nextProjectId),
      },
    })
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
  <section :aria-busy="loadingProjects || loading">
    <WorkflowReadiness
      v-if="selectedProjectId !== null"
      class="outline-readiness"
      :title="t('outline.readiness.title')"
      :description="t('outline.readiness.description')"
      :items="outlineReadinessItems"
    />

    <el-alert
      v-if="snapshotSaving"
      class="outline-snapshot-banner"
      type="info"
      :closable="false"
      :title="t('outline.snapshot.saving')"
    >
      <template #default>
        <el-button size="small" @click="pauseOutlineSnapshot">
          {{ t('outline.snapshot.pause') }}
        </el-button>
      </template>
    </el-alert>

    <el-skeleton
      v-if="loadingProjects && selectedProjectId === null"
      class="outline-workspace__loading panel"
      :rows="9"
      animated
    />

    <el-empty
      v-else-if="selectedProjectId === null"
      class="outline-workspace__empty panel"
      :description="projects.length === 0 ? t('outline.emptyProjects') : t('outline.errors.missingProject')"
    >
      <span>{{ t('ux.createProjectHint') }}</span>
    </el-empty>

    <div v-else class="outline-workspace">
      <ConversationPanel
        :messages="messages"
        :thread-id="threadId"
        :loading="loading"
        :streaming="streaming"
        :disabled="isDisabled"
        @send="sendMessage"
      />
      <OutlinePanel
        :outline="currentOutline"
        :versions="versions"
        :loading="loading"
        :confirming="confirming"
        @confirm="confirmCurrentOutline"
      />
    </div>
  </section>
</template>

<style scoped>
.outline-workspace {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(300px, 0.85fr);
  gap: 22px;
}

.outline-readiness,
.outline-snapshot-banner {
  margin-bottom: 18px;
}

.outline-workspace__empty {
  padding: 56px 18px;
}

.outline-workspace__loading {
  min-height: 620px;
  padding: 32px;
}

@media (max-width: 980px) {
  .outline-workspace {
    grid-template-columns: 1fr;
  }

  .page-header,
  .page-actions {
    align-items: stretch;
    flex-direction: column;
  }

  .project-select {
    width: 100%;
  }
}
</style>
