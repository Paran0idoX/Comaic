<script setup lang="ts">
import { Close, Lock, VideoPause, WarningFilled } from '@element-plus/icons-vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type { JobLane, JobStatus } from '@/api/jobs'
import JobProgressBar from '@/components/jobs/JobProgressBar.vue'
import JobStatusBadge from '@/components/jobs/JobStatusBadge.vue'
import { clampProgress, normalizeJobUiStatus, resolveJobErrorMessage } from '@/components/jobs/jobUi'

// 顶部内联后台任务横幅：统一组合 5 态徽标、整轨渐变进度条、运行只读锁提示、暂停按钮与稳定错误码译文。
const props = withDefaults(
  defineProps<{
    status: JobStatus | string | null | undefined
    title?: string
    summary?: string | null
    percentage?: number | null
    showPercentage?: boolean
    showProgress?: boolean
    lane?: JobLane | null
    locked?: boolean
    readOnlyLockNote?: string | null
    errorCode?: string | null
    errorParams?: Record<string, unknown> | null
    errorMessage?: string | null
    canPause?: boolean
    pausing?: boolean
    cancelRequested?: boolean
    pauseLabel?: string
    dismissible?: boolean
  }>(),
  {
    title: undefined,
    summary: null,
    percentage: null,
    showPercentage: true,
    showProgress: undefined,
    lane: null,
    locked: false,
    readOnlyLockNote: null,
    errorCode: null,
    errorParams: null,
    errorMessage: null,
    canPause: true,
    pausing: false,
    cancelRequested: false,
    pauseLabel: undefined,
    dismissible: false,
  },
)

const emit = defineEmits<{
  pause: []
  dismiss: []
}>()

const { t, te } = useI18n()

const normalizedStatus = computed<JobStatus>(() => normalizeJobUiStatus(props.status))
const isActive = computed(
  () => normalizedStatus.value === 'queued' || normalizedStatus.value === 'running',
)

const resolvedTitle = computed(
  () => props.title?.trim() || t(`jobs.banner.defaultTitles.${normalizedStatus.value}`),
)

const showLockNote = computed(
  () => isActive.value && (props.locked || Boolean(props.readOnlyLockNote?.trim())),
)

const resolvedLockNote = computed(
  () => props.readOnlyLockNote?.trim() || t('jobs.banner.readOnlyLock'),
)

const resolvedError = computed<string | null>(() => {
  if (normalizedStatus.value === 'succeeded') return null
  return resolveJobErrorMessage(
    props.errorCode,
    props.errorParams,
    t,
    te,
    props.errorMessage,
  )
})

const clampedPercentage = computed<number | null>(() => clampProgress(props.percentage))

// 不确定进度长任务（如 100 页规划）实时计时，缓解等待焦虑。
const startedAtMs = ref<number | null>(null)
const elapsedSeconds = ref(0)
let elapsedTimer: ReturnType<typeof setInterval> | null = null

const stopElapsedTimer = () => {
  if (elapsedTimer !== null) {
    clearInterval(elapsedTimer)
    elapsedTimer = null
  }
}

watch(
  isActive,
  (active) => {
    if (active) {
      if (startedAtMs.value === null) {
        startedAtMs.value = Date.now()
        elapsedSeconds.value = 0
      }
      if (elapsedTimer === null && typeof setInterval === 'function') {
        elapsedTimer = setInterval(() => {
          if (startedAtMs.value !== null) {
            elapsedSeconds.value = Math.max(0, Math.floor((Date.now() - startedAtMs.value) / 1000))
          }
        }, 1000)
      }
    } else {
      stopElapsedTimer()
      startedAtMs.value = null
      elapsedSeconds.value = 0
    }
  },
  { immediate: true },
)

onBeforeUnmount(stopElapsedTimer)

const elapsedLabel = computed(() => {
  if (!isActive.value || clampedPercentage.value !== null || elapsedSeconds.value < 1) return ''
  const mins = Math.floor(elapsedSeconds.value / 60)
  const secs = elapsedSeconds.value % 60
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
})

const shouldRenderProgress = computed(() => {
  if (props.showProgress === false) return false
  if (props.showProgress === true) return true
  return isActive.value || clampedPercentage.value !== null
})

const showPauseButton = computed(() => props.canPause && isActive.value)
const pauseDisabled = computed(() => props.pausing || props.cancelRequested)

const resolvedPauseLabel = computed(() => {
  if (props.pausing || props.cancelRequested) {
    return t('jobs.actions.suspending')
  }
  return props.pauseLabel?.trim() || t('jobs.actions.suspend')
})

const handlePause = () => {
  if (pauseDisabled.value) return
  emit('pause')
}
</script>

<template>
  <section
    class="job-inline-banner"
    :class="`job-inline-banner--${normalizedStatus}`"
    role="region"
    :aria-label="resolvedTitle"
  >
    <div class="job-inline-banner__top">
      <div class="job-inline-banner__identity" role="status" aria-live="polite">
        <JobStatusBadge :status="normalizedStatus" size="sm" />
        <span v-if="lane" class="job-inline-banner__lane" :class="`job-inline-banner__lane--${lane}`">
          {{ t(`jobs.lanes.${lane}`) }}
        </span>
        <strong class="job-inline-banner__title">{{ resolvedTitle }}</strong>
        <span v-if="summary" class="job-inline-banner__summary tabular">{{ summary }}</span>
        <span v-if="elapsedLabel" class="job-inline-banner__elapsed tabular">
          {{ t('jobs.banner.elapsed', { time: elapsedLabel }) }}
        </span>
      </div>

      <div class="job-inline-banner__actions">
        <slot name="actions" />
        <el-button
          v-if="showPauseButton"
          size="small"
          plain
          :icon="VideoPause"
          :loading="pausing"
          :disabled="pauseDisabled"
          @click="handlePause"
        >
          {{ resolvedPauseLabel }}
        </el-button>
        <button
          v-if="dismissible && !isActive"
          type="button"
          class="job-inline-banner__dismiss"
          :aria-label="t('jobs.banner.dismiss')"
          @click="emit('dismiss')"
        >
          <el-icon aria-hidden="true"><Close /></el-icon>
        </button>
      </div>
    </div>

    <div v-if="shouldRenderProgress" class="job-inline-banner__progress">
      <JobProgressBar
        :percentage="clampedPercentage"
        :status="normalizedStatus"
        :label="resolvedTitle"
        :show-text="showPercentage && clampedPercentage !== null"
      />
    </div>

    <div v-if="showLockNote" class="job-inline-banner__lock">
      <el-icon class="job-inline-banner__lock-icon" aria-hidden="true"><Lock /></el-icon>
      <span>{{ resolvedLockNote }}</span>
    </div>

    <div v-if="resolvedError" class="job-inline-banner__error" role="alert">
      <el-icon class="job-inline-banner__error-icon" aria-hidden="true"><WarningFilled /></el-icon>
      <span>{{ resolvedError }}</span>
    </div>

    <div v-if="$slots.default" class="job-inline-banner__extra">
      <slot />
    </div>
  </section>
</template>

<style scoped>
.job-inline-banner {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  padding: 12px 16px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
  box-shadow: var(--shadow-sheet);
}

.job-inline-banner--queued {
  border-color: var(--c-job-queued-border);
  background: var(--c-job-queued-bg);
}

.job-inline-banner--running {
  border-color: var(--c-job-running-border);
  background: var(--c-job-running-bg);
}

.job-inline-banner--succeeded {
  border-color: var(--c-job-succeeded-border);
  background: var(--c-job-succeeded-bg);
}

.job-inline-banner--failed {
  border-color: var(--c-job-failed-border);
  background: var(--c-job-failed-bg);
}

.job-inline-banner--suspended {
  border-color: var(--c-job-suspended-border);
  background: var(--c-job-suspended-bg);
}

.job-inline-banner__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  min-width: 0;
}

.job-inline-banner__identity {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  flex: 1 1 260px;
  min-width: 0;
}

.job-inline-banner__lane {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface);
  color: var(--c-ink-secondary);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.3;
}

.job-inline-banner__lane--llm {
  color: var(--c-accent-text);
  border-color: var(--c-accent-border);
}

.job-inline-banner__lane--render {
  color: #6d28d9;
  border-color: #ddd6fe;
}

.job-inline-banner__lane--eval {
  color: var(--c-job-succeeded-fg);
  border-color: var(--c-job-succeeded-border);
}

.job-inline-banner__title {
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.job-inline-banner__summary {
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.job-inline-banner__elapsed {
  padding: 1px 6px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--c-accent-border);
  background: var(--c-surface);
  color: var(--c-accent-text);
  font-size: 11px;
  line-height: 1.4;
}

.job-inline-banner__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  flex-shrink: 0;
}

.job-inline-banner__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.job-inline-banner__dismiss {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  padding: 0;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--c-ink-secondary);
  cursor: pointer;
}

.job-inline-banner__dismiss:hover {
  background: var(--c-surface);
  border-color: var(--c-border);
  color: var(--c-ink-primary);
}

.job-inline-banner__progress {
  min-width: 0;
}

.job-inline-banner__lock {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.45;
}

.job-inline-banner__lock-icon {
  flex: 0 0 auto;
  font-size: 14px;
  color: var(--c-accent-text);
}

.job-inline-banner__error {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  color: var(--c-job-failed-fg);
  font-size: 12px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.job-inline-banner__error-icon {
  flex: 0 0 auto;
  margin-top: 2px;
  font-size: 14px;
}

.job-inline-banner__extra {
  min-width: 0;
}

@media (max-width: 767.98px) {
  .job-inline-banner {
    padding: 10px 12px;
  }

  .job-inline-banner__actions {
    width: 100%;
    justify-content: flex-end;
  }
}
</style>
