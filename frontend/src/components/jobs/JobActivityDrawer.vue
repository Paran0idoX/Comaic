<script setup lang="ts">
import { Delete, Refresh, VideoPause } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { storeToRefs } from 'pinia'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'

import { apiErrorMessage } from '@/api/errors'
import type { JobLane } from '@/api/jobs'
import JobProgressBar from '@/components/jobs/JobProgressBar.vue'
import JobStatusBadge from '@/components/jobs/JobStatusBadge.vue'
import {
  groupActivities,
  laneForActivityKind,
  normalizeJobUiStatus,
  type ActivityScopeFilter,
} from '@/components/jobs/jobUi'
import { useActivityCenterStore, type WorkspaceActivity } from '@/stores/activityCenter'
import { useJobsStore } from '@/stores/jobs'
import { useProjectContextStore } from '@/stores/projectContext'
import { formatLocalDateTime } from '@/utils/datetime'
import { activityLocator, activityRoute, hasExactActivityLocation } from '@/utils/workspaceActivity'

const props = defineProps<{
  modelValue: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()

const { locale, t } = useI18n()
const router = useRouter()
const activityCenter = useActivityCenterStore()
const jobsStore = useJobsStore()
const projectContext = useProjectContextStore()
const { projects, selectedProjectId } = storeToRefs(projectContext)

const scopeFilter = ref<ActivityScopeFilter>('all')
const suspendingJobIds = ref<number[]>([])

const drawerVisible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

// 仅在抽屉打开时拉取一次最新状态，移除历史 5 秒轮询；活跃进度由 stores/jobs 实时更新。
watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      void activityCenter.refreshActivities()
    }
  },
)

watch(selectedProjectId, (projectId) => {
  if (projectId === null && scopeFilter.value === 'current') {
    scopeFilter.value = 'all'
  }
})

const grouped = computed(() =>
  groupActivities(activityCenter.activities, scopeFilter.value, selectedProjectId.value),
)

const totalVisibleCount = computed(
  () =>
    grouped.value.active.length +
    grouped.value.attention.length +
    grouped.value.completed.length,
)

const hasCompleted = computed(() => grouped.value.completed.length > 0)

const handleClearFinished = () => {
  const scopeProjectId = scopeFilter.value === 'current' ? selectedProjectId.value : null
  activityCenter.clearFinished(scopeProjectId)
}

const sections = computed(() =>
  [
    { key: 'active', title: t('jobs.groups.active'), items: grouped.value.active },
    { key: 'attention', title: t('jobs.groups.attention'), items: grouped.value.attention },
    { key: 'completed', title: t('jobs.groups.completed'), items: grouped.value.completed },
  ].filter((section) => section.items.length > 0),
)

const resolveLane = (activity: WorkspaceActivity): JobLane => {
  if (activity.jobId !== undefined) {
    const job = jobsStore.getJobRecord(activity.jobId)?.job
    if (job) return job.lane
  }
  return laneForActivityKind(activity.kind)
}

const isCancelRequested = (activity: WorkspaceActivity): boolean => {
  if (activity.jobId === undefined) return false
  return jobsStore.getJobRecord(activity.jobId)?.job.cancel_requested === true
}

const isSuspending = (activity: WorkspaceActivity): boolean =>
  activity.jobId !== undefined && suspendingJobIds.value.includes(activity.jobId)

const canSuspend = (activity: WorkspaceActivity): boolean => {
  if (activity.jobId === undefined) return false
  const status = normalizeJobUiStatus(activity.status)
  return status === 'running' || status === 'queued'
}

const handleSuspend = async (activity: WorkspaceActivity) => {
  const jobId = activity.jobId
  if (jobId === undefined || suspendingJobIds.value.includes(jobId) || isCancelRequested(activity)) {
    return
  }
  suspendingJobIds.value = [...suspendingJobIds.value, jobId]
  try {
    const updated = await jobsStore.suspend(jobId)
    ElMessage.info(
      t(updated.status === 'suspended' ? 'jobs.messages.suspended' : 'jobs.messages.suspendRequested'),
    )
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('jobs.messages.suspendFailed')))
    void jobsStore.refreshJob(jobId).catch(() => undefined)
  } finally {
    suspendingJobIds.value = suspendingJobIds.value.filter((id) => id !== jobId)
  }
}

const openActivity = async (activity: WorkspaceActivity) => {
  if (!activityLocator(activity).projectId) {
    ElMessage.info(t('activityCenter.unknownLocation'))
    return
  }
  drawerVisible.value = false
  if (!hasExactActivityLocation(activity)) {
    ElMessage.info(t('activityCenter.unknownLocation'))
    return
  }
  await router.push(activityRoute(activity))
}

const projectName = (projectId: number | null) =>
  projects.value.find((project) => project.id === projectId)?.title ??
  t('activityCenter.projectUnknown')

const failureMessage = (activity: WorkspaceActivity): string | null => {
  if (normalizeJobUiStatus(activity.status) !== 'failed' || activity.jobId === undefined) {
    return null
  }
  const job = jobsStore.getJobRecord(activity.jobId)?.job
  if (!job?.error_code) return null
  const key = `backendErrors.${job.error_code}`
  const translated = t(key, job.error_params ?? {})
  return translated !== key ? translated : null
}

const formatUpdatedAt = (value: string) => {
  if (!value) return '-'
  const normalized =
    value.endsWith('Z') || /[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`
  return formatLocalDateTime(normalized, locale.value)
}

const shouldShowProgress = (activity: WorkspaceActivity) =>
  activity.progress !== null || normalizeJobUiStatus(activity.status) === 'running'
</script>

<template>
  <el-drawer
    v-model="drawerVisible"
    :title="t('activityCenter.title')"
    size="min(460px, 92vw)"
    append-to-body
  >
    <template #header>
      <div class="job-drawer__header">
        <h2 class="job-drawer__title">{{ t('activityCenter.title') }}</h2>
      </div>
    </template>

    <div class="job-drawer__body">
      <div class="job-drawer__toolbar">
        <div class="job-drawer__toolbar-left">
          <div class="scope-filter" role="group" :aria-label="t('activityCenter.title')">
            <button
              type="button"
              class="scope-filter__btn"
              :class="{ 'is-active': scopeFilter === 'all' }"
              :aria-pressed="scopeFilter === 'all'"
              @click="scopeFilter = 'all'"
            >
              {{ t('jobs.filters.all') }}
            </button>
            <button
              type="button"
              class="scope-filter__btn"
              :class="{ 'is-active': scopeFilter === 'current' }"
              :aria-pressed="scopeFilter === 'current'"
              :disabled="selectedProjectId === null"
              @click="scopeFilter = 'current'"
            >
              {{ t('jobs.filters.currentProject') }}
            </button>
          </div>
          <span v-if="totalVisibleCount > 0" class="count-pill tabular">
            {{ totalVisibleCount }}
          </span>
        </div>

        <div class="job-drawer__toolbar-actions">
          <el-button
            size="small"
            plain
            :icon="Refresh"
            :loading="activityCenter.refreshing"
            @click="activityCenter.refreshActivities"
          >
            {{ t('activityCenter.refresh') }}
          </el-button>
          <span v-if="hasCompleted" class="job-drawer__toolbar-sep" aria-hidden="true" />
          <el-button
            v-if="hasCompleted"
            size="small"
            text
            class="job-drawer__clear-btn"
            :icon="Delete"
            @click="handleClearFinished"
          >
            {{ t('activityCenter.clearFinished') }}
          </el-button>
        </div>
      </div>

      <el-empty
        v-if="totalVisibleCount === 0"
        :description="
          scopeFilter === 'current' && activityCenter.activities.length > 0
            ? t('activityCenter.emptyFiltered')
            : t('activityCenter.empty')
        "
      />

      <div v-else class="job-drawer__sections">
        <section v-for="section in sections" :key="section.key" class="job-group">
          <header class="job-group__header">
            <h3 class="job-group__title">{{ section.title }}</h3>
            <span class="count-pill tabular">{{ section.items.length }}</span>
          </header>

          <ul class="job-group__list">
            <li v-for="activity in section.items" :key="activity.id" class="job-card">
              <div class="job-card__row">
                <button
                  type="button"
                  class="job-card__main"
                  @click="openActivity(activity)"
                >
                  <div class="job-card__top">
                    <span class="job-card__kind">
                      {{ t(`activityCenter.kinds.${activity.kind}`) }}
                    </span>
                    <span class="lane-tag" :class="`lane-tag--${resolveLane(activity)}`">
                      {{ t(`jobs.lanes.${resolveLane(activity)}`) }}
                    </span>
                    <JobStatusBadge :status="activity.status" size="sm" />
                  </div>

                  <div class="job-card__label">{{ activity.label }}</div>

                  <div class="job-card__meta">
                    <span class="job-card__project">{{ projectName(activity.projectId) }}</span>
                    <span class="job-card__sep" aria-hidden="true">·</span>
                    <span class="tabular">
                      {{ t('activityCenter.updatedAt') }} {{ formatUpdatedAt(activity.updatedAt) }}
                    </span>
                  </div>

                  <div v-if="failureMessage(activity)" class="job-card__error">
                    {{ failureMessage(activity) }}
                  </div>

                  <div v-if="activity.refreshFailed" class="job-card__warning">
                    {{ t('activityCenter.refreshFailed') }}
                  </div>

                  <div v-if="shouldShowProgress(activity)" class="job-card__progress">
                    <JobProgressBar
                      :percentage="activity.progress"
                      :status="activity.status"
                      :label="t(`activityCenter.kinds.${activity.kind}`)"
                      :show-text="activity.progress !== null"
                    />
                  </div>
                </button>

                <div v-if="canSuspend(activity)" class="job-card__actions">
                  <el-button
                    size="small"
                    plain
                    :icon="VideoPause"
                    :loading="isSuspending(activity)"
                    :disabled="isCancelRequested(activity)"
                    @click="handleSuspend(activity)"
                  >
                    {{
                      isCancelRequested(activity) || isSuspending(activity)
                        ? t('jobs.actions.suspending')
                        : t('jobs.actions.suspend')
                    }}
                  </el-button>
                </div>
              </div>
            </li>
          </ul>
        </section>
      </div>
    </div>
  </el-drawer>
</template>

<style scoped>
.job-drawer__header {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.job-drawer__title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.35;
}

.job-drawer__subtitle {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  font-weight: 400;
  line-height: 1.45;
}

.job-drawer__body {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.job-drawer__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 12px;
}

.job-drawer__toolbar-left {
  display: flex;
  align-items: center;
  gap: 8px;
}

.job-drawer__toolbar-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  max-width: 100%;
}

.job-drawer__toolbar-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.job-drawer__toolbar-sep {
  width: 1px;
  height: 14px;
  margin: 0 2px;
  background: var(--c-border);
}

.job-drawer__clear-btn {
  color: var(--c-ink-muted);
}

.job-drawer__clear-btn:hover {
  color: var(--c-job-failed-fg);
}

.scope-filter {
  display: inline-flex;
  padding: 2px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.scope-filter__btn {
  padding: 4px 10px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 140ms ease, color 140ms ease;
}

.scope-filter__btn:hover:not(:disabled) {
  color: var(--c-ink-primary);
}

.scope-filter__btn.is-active {
  background: var(--c-surface);
  color: var(--c-accent-text);
  font-weight: 600;
  box-shadow: var(--shadow-sheet);
}

.scope-filter__btn:disabled {
  color: var(--c-disabled-fg);
  cursor: not-allowed;
}

.job-drawer__sections {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.job-group {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.job-group__header {
  display: flex;
  align-items: center;
  gap: 8px;
}

.job-group__title {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.01em;
}

.job-group__list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.job-card {
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
  transition: border-color 140ms ease, background-color 140ms ease;
}

.job-card:hover {
  border-color: var(--c-border-strong);
  background: var(--c-canvas);
}

.job-card__row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.job-card__main {
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
  gap: 6px;
  padding: 12px;
  border: 0;
  border-radius: var(--radius-md);
  background: transparent;
  color: inherit;
  text-align: left;
  cursor: pointer;
}

.job-card__top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.job-card__kind {
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
}

.lane-tag {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
  color: var(--c-ink-secondary);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.3;
}

.lane-tag--llm {
  color: var(--c-accent-text);
  background: var(--c-accent-soft);
  border-color: var(--c-accent-border);
}

.lane-tag--render {
  color: #6d28d9;
  background: #f5f3ff;
  border-color: #ddd6fe;
}

.lane-tag--eval {
  color: var(--c-job-succeeded-fg);
  background: var(--c-job-succeeded-bg);
  border-color: var(--c-job-succeeded-border);
}

.job-card__label {
  overflow: hidden;
  color: var(--c-ink-secondary);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.job-card__meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  color: var(--c-ink-muted);
  font-size: 11px;
}

.job-card__project {
  max-width: 150px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.job-card__sep {
  color: var(--c-border-strong);
}

.job-card__error {
  color: var(--c-job-failed-fg);
  font-size: 12px;
  line-height: 1.45;
}

.job-card__warning {
  color: var(--c-job-suspended-fg);
  font-size: 11px;
}

.job-card__progress {
  margin-top: 2px;
}

.job-card__actions {
  flex: 0 0 auto;
  padding: 10px 10px 10px 0;
}
</style>
