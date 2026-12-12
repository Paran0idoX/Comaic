<script setup lang="ts">
import { CircleCheck, CircleClose, Clock, VideoPause } from '@element-plus/icons-vue'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import type { JobStatus } from '@/api/jobs'
import { normalizeJobUiStatus } from '@/components/jobs/jobUi'

const props = withDefaults(
  defineProps<{
    status: JobStatus | string | null | undefined
    label?: string
    size?: 'sm' | 'md'
  }>(),
  {
    label: undefined,
    size: 'md',
  },
)

const { t } = useI18n()

const normalizedStatus = computed<JobStatus>(() => normalizeJobUiStatus(props.status))

const badgeLabel = computed(() => props.label ?? t(`jobs.status.${normalizedStatus.value}`))

const iconComponent = computed(() => {
  switch (normalizedStatus.value) {
    case 'succeeded':
      return CircleCheck
    case 'failed':
      return CircleClose
    case 'suspended':
      return VideoPause
    case 'queued':
      return Clock
    default:
      return null
  }
})
</script>

<template>
  <span
    class="job-status-badge"
    :class="[`job-status-badge--${normalizedStatus}`, `job-status-badge--${size}`]"
  >
    <span
      v-if="normalizedStatus === 'running'"
      class="job-status-badge__dot"
      aria-hidden="true"
    />
    <el-icon v-else-if="iconComponent" class="job-status-badge__icon" aria-hidden="true">
      <component :is="iconComponent" />
    </el-icon>
    <span class="job-status-badge__text">{{ badgeLabel }}</span>
  </span>
</template>

<style scoped>
.job-status-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  border: 1px solid transparent;
  border-radius: var(--radius-pill);
  font-weight: 500;
  line-height: 1.2;
  white-space: nowrap;
  vertical-align: middle;
}

.job-status-badge--md {
  padding: 3px 9px;
  font-size: 12px;
}

.job-status-badge--sm {
  padding: 2px 8px;
  font-size: 11px;
}

.job-status-badge__icon {
  flex: 0 0 auto;
  font-size: 14px;
  color: currentColor;
}

.job-status-badge--sm .job-status-badge__icon {
  font-size: 13px;
}

/* 运行中状态使用 8px 蓝色脉动圆点，prefers-reduced-motion 下保持静态。 */
.job-status-badge__dot {
  position: relative;
  width: 8px;
  height: 8px;
  flex: 0 0 auto;
  border-radius: 50%;
  background: var(--c-accent);
  animation: job-dot-pulse 1.6s ease-in-out infinite;
}

@keyframes job-dot-pulse {
  0%,
  100% {
    opacity: 1;
    box-shadow: 0 0 0 0 rgba(23, 109, 255, 0.36);
  }
  50% {
    opacity: 0.72;
    box-shadow: 0 0 0 4px rgba(23, 109, 255, 0);
  }
}

@media (prefers-reduced-motion: reduce) {
  .job-status-badge__dot {
    animation: none;
    box-shadow: none;
    opacity: 1;
  }
}

.job-status-badge--queued {
  color: var(--c-job-queued-fg);
  background: var(--c-job-queued-bg);
  border-color: var(--c-job-queued-border);
}

.job-status-badge--running {
  color: var(--c-job-running-fg);
  background: var(--c-job-running-bg);
  border-color: var(--c-job-running-border);
}

.job-status-badge--succeeded {
  color: var(--c-job-succeeded-fg);
  background: var(--c-job-succeeded-bg);
  border-color: var(--c-job-succeeded-border);
}

.job-status-badge--failed {
  color: var(--c-job-failed-fg);
  background: var(--c-job-failed-bg);
  border-color: var(--c-job-failed-border);
}

.job-status-badge--suspended {
  color: var(--c-job-suspended-fg);
  background: var(--c-job-suspended-bg);
  border-color: var(--c-job-suspended-border);
}
</style>
