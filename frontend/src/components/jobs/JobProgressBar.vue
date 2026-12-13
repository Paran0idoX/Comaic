<script setup lang="ts">
import { computed } from 'vue'

import type { JobStatus } from '@/api/jobs'
import { clampProgress, normalizeJobUiStatus } from '@/components/jobs/jobUi'

const props = withDefaults(
  defineProps<{
    percentage: number | null | undefined
    status?: JobStatus | string | null
    height?: number
    showText?: boolean
    label?: string
  }>(),
  {
    status: 'running',
    height: 3,
    showText: false,
    label: undefined,
  },
)

const normalizedStatus = computed<JobStatus>(() => normalizeJobUiStatus(props.status))

const resolvedPercentage = computed<number | null>(() => {
  if (normalizedStatus.value === 'succeeded') return 100
  return clampProgress(props.percentage)
})

const isIndeterminate = computed(
  () => resolvedPercentage.value === null && normalizedStatus.value === 'running',
)

const progressCssValue = computed(() => `${resolvedPercentage.value ?? 0}%`)
</script>

<template>
  <div class="job-progress">
    <div
      class="job-progress__track"
      role="progressbar"
      aria-valuemin="0"
      aria-valuemax="100"
      :aria-valuenow="resolvedPercentage !== null ? resolvedPercentage : undefined"
      :aria-label="label"
      :style="{ height: `${Math.max(2, Number.isFinite(height) ? height : 3)}px` }"
    >
      <div
        class="job-progress__fill"
        :class="[
          `job-progress__fill--${normalizedStatus}`,
          { 'is-indeterminate': isIndeterminate },
        ]"
        :style="{ '--progress': progressCssValue }"
      />
    </div>
    <span v-if="showText && resolvedPercentage !== null" class="job-progress__text tabular">
      {{ resolvedPercentage }}%
    </span>
  </div>
</template>

<style scoped>
.job-progress {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
}

.job-progress__track {
  position: relative;
  flex: 1;
  min-width: 0;
  overflow: hidden;
  border-radius: var(--radius-pill);
  background: var(--c-surface-hover);
}

/* 整轨定锚渐变：内层固定 100% 宽度，仅用 clip-path 随 --progress 从左向右显露，避免低进度压缩渐变。 */
.job-progress__fill {
  width: 100%;
  height: 100%;
  border-radius: var(--radius-pill);
  clip-path: inset(0 calc(100% - var(--progress, 0%)) 0 0 round 9999px);
  transition: clip-path 240ms cubic-bezier(0.22, 1, 0.36, 1);
}

.job-progress__fill--running {
  background: var(--c-brand-gradient-h);
}

.job-progress__fill--succeeded {
  background: var(--c-job-succeeded-fg);
}

.job-progress__fill--failed {
  background: var(--c-job-failed-fg);
}

.job-progress__fill--suspended {
  background: var(--c-job-suspended-fg);
}

.job-progress__fill--queued {
  background: var(--c-job-queued-fg);
}

.job-progress__fill--running.is-indeterminate {
  animation: job-progress-indeterminate 1.5s ease-in-out infinite;
}

@keyframes job-progress-indeterminate {
  0% {
    clip-path: inset(0 100% 0 0 round 9999px);
  }
  50% {
    clip-path: inset(0 25% 0 25% round 9999px);
  }
  100% {
    clip-path: inset(0 0 0 100% round 9999px);
  }
}

@media (prefers-reduced-motion: reduce) {
  .job-progress__fill {
    transition: none;
  }

  .job-progress__fill--running.is-indeterminate {
    animation: none;
    clip-path: inset(0 65% 0 0 round 9999px);
  }
}

.job-progress__text {
  flex: 0 0 auto;
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
}
</style>
