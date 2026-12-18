<script setup lang="ts">
import { VideoPause } from '@element-plus/icons-vue'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type { JobStatus } from '@/api/jobs'
import JobProgressBar from '@/components/jobs/JobProgressBar.vue'
import JobStatusBadge from '@/components/jobs/JobStatusBadge.vue'

export type ScriptTimelineEvent = {
  id: number
  title: string
  content: string
  timestamp: string
  type: 'primary' | 'success' | 'warning' | 'danger' | 'info'
  rawJson?: string
  rawPayload?: Record<string, unknown>
}

const props = withDefaults(
  defineProps<{
    visible: boolean
    events: ScriptTimelineEvent[]
    jobStatus: JobStatus | string | null
    isActive: boolean
    percentage: number
    progressSummary: string
    canSuspend: boolean
    suspending: boolean
    cancelRequested?: boolean
    suspendLabel?: string
  }>(),
  {
    cancelRequested: false,
    suspendLabel: undefined,
  },
)

const emit = defineEmits<{
  'update:visible': [value: boolean]
  suspend: []
}>()

const { t } = useI18n()

const drawerVisible = computed({
  get: () => props.visible,
  set: (value: boolean) => emit('update:visible', value),
})

const eventCountLabel = computed(() =>
  t('scripts.progress.eventCount', { count: props.events.length }, props.events.length),
)

const expandedRawIds = ref<Set<number>>(new Set())

watch(
  () => props.visible,
  (open) => {
    if (!open && expandedRawIds.value.size > 0) {
      expandedRawIds.value = new Set()
    }
  },
)

const handleRawToggle = (id: number, event: Event) => {
  const isOpen = Boolean((event.target as HTMLDetailsElement | null)?.open)
  const next = new Set(expandedRawIds.value)
  if (isOpen) {
    next.add(id)
  } else {
    next.delete(id)
  }
  expandedRawIds.value = next
}

const formatRawJson = (event: ScriptTimelineEvent): string => {
  if (event.rawJson !== undefined) return event.rawJson
  if (!event.rawPayload) return ''
  try {
    return JSON.stringify(event.rawPayload, null, 2)
  } catch {
    return ''
  }
}
</script>

<template>
  <el-drawer
    v-model="drawerVisible"
    direction="rtl"
    size="min(480px, 100vw)"
    class="script-progress-drawer"
    append-to-body
  >
    <template #header>
      <div class="script-progress-drawer__header">
        <div class="script-progress-drawer__title-row">
          <h2 class="script-progress-drawer__title">{{ t('scripts.progress.title') }}</h2>
          <span v-if="events.length > 0" class="count-pill tabular">{{ eventCountLabel }}</span>
        </div>
      </div>
    </template>

    <div class="script-progress-drawer__body">
      <section v-if="jobStatus" class="script-progress-drawer__status sheet">
        <div class="script-progress-drawer__status-top">
          <div class="script-progress-drawer__status-meta">
            <JobStatusBadge :status="jobStatus" size="sm" />
            <span v-if="progressSummary" class="script-progress-drawer__summary tabular">
              {{ progressSummary }}
            </span>
          </div>
          <el-button
            v-if="canSuspend && isActive"
            size="small"
            plain
            :icon="VideoPause"
            :loading="suspending"
            :disabled="suspending || cancelRequested"
            @click="emit('suspend')"
          >
            {{
              suspending || cancelRequested
                ? t('jobs.actions.suspending')
                : suspendLabel || t('jobs.actions.suspend')
            }}
          </el-button>
        </div>

        <JobProgressBar
          :percentage="percentage"
          :status="jobStatus"
          :label="t('scripts.progress.title')"
        />
      </section>

      <div class="script-progress-drawer__timeline">
        <el-empty
          v-if="events.length === 0"
          :description="t('scripts.progress.empty')"
          :image-size="88"
        />
        <el-timeline v-else>
          <el-timeline-item
            v-for="event in events"
            :key="event.id"
            :timestamp="event.timestamp"
            :type="event.type"
          >
            <div class="script-progress-drawer__item">
              <strong>{{ event.title }}</strong>
              <p class="prose-measure">{{ event.content }}</p>
              <details
                v-if="event.rawJson || event.rawPayload"
                class="script-progress-drawer__raw"
                @toggle="handleRawToggle(event.id, $event)"
              >
                <summary>{{ t('scripts.progress.technicalDetails') }}</summary>
                <pre v-if="expandedRawIds.has(event.id)" class="script-progress-drawer__json"><code>{{ formatRawJson(event) }}</code></pre>
              </details>
            </div>
          </el-timeline-item>
        </el-timeline>
      </div>
    </div>
  </el-drawer>
</template>

<style scoped>
.script-progress-drawer__header {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.script-progress-drawer__title-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.script-progress-drawer__title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.35;
}

.script-progress-drawer__subtitle {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 13px;
  line-height: 1.45;
}

.script-progress-drawer__body {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-height: 0;
}

.script-progress-drawer__status {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
}

.script-progress-drawer__status-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.script-progress-drawer__status-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.script-progress-drawer__summary {
  color: var(--c-ink-secondary);
  font-size: 12px;
}

.script-progress-drawer__timeline {
  min-width: 0;
}

.script-progress-drawer__timeline :deep(.el-timeline) {
  padding-left: 2px;
}

.script-progress-drawer__timeline :deep(.el-timeline-item__timestamp) {
  font-variant-numeric: tabular-nums;
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--c-ink-muted);
}

.script-progress-drawer__item strong {
  display: block;
  margin-bottom: 4px;
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
}

.script-progress-drawer__item p {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.script-progress-drawer__raw {
  margin-top: 6px;
  padding: 6px 8px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
  font-size: 12px;
  color: var(--c-ink-muted);
}

.script-progress-drawer__raw summary {
  cursor: pointer;
  font-weight: 500;
  color: var(--c-ink-secondary);
}

.script-progress-drawer__json {
  margin: 6px 0 0;
  padding: 8px;
  max-height: 220px;
  overflow: auto;
  border-radius: var(--radius-sm);
  background: var(--c-surface);
  color: var(--c-ink-secondary);
  font-family: var(--font-mono);
  font-size: 11px;
  line-height: 1.45;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
