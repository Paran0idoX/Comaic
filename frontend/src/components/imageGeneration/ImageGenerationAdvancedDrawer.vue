<script setup lang="ts">
import { Setting } from '@element-plus/icons-vue'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter, type RouteLocationRaw } from 'vue-router'

import type { GenerationTask, ImageGenerationTool } from '@/api/imageGeneration'
import type { ImageGenerationAdvancedTab } from '@/components/imageGeneration/imageGenerationUi'
import JobStatusBadge from '@/components/jobs/JobStatusBadge.vue'
import { formatLocalDateTime } from '@/utils/datetime'

export type GenerationTimelineEvent = {
  id: number
  title: string
  content: string
  timestamp: string
  type: 'primary' | 'success' | 'warning' | 'danger' | 'info'
}

// 高级出图参数与批次日志抽屉：收拢轮询间隔、超时、Seed 策略与历史批次，释放首屏画廊高度。
const props = defineProps<{
  visible: boolean
  activeTab: ImageGenerationAdvancedTab
  pollIntervalSeconds: number
  waitTimeoutSeconds: number
  seedStrategy: 'per_page' | 'shared_candidate'
  selectedTool: ImageGenerationTool | null
  providerLabel: string
  settingsToolsLocation: RouteLocationRaw
  batches: GenerationTask[]
  workflows?: ImageGenerationTool[]
  selectedBatchId: number | null
  progressEvents: GenerationTimelineEvent[]
  generationRunning: boolean
}>()

const emit = defineEmits<{
  'update:visible': [value: boolean]
  'update:activeTab': [value: ImageGenerationAdvancedTab]
  'update:pollIntervalSeconds': [value: number]
  'update:waitTimeoutSeconds': [value: number]
  'update:seedStrategy': [value: 'per_page' | 'shared_candidate']
  selectBatch: [batchId: number]
}>()

const router = useRouter()
const { locale, t } = useI18n()

const workflowNameById = computed(
  () => new Map((props.workflows ?? []).map((item) => [item.id, item.name])),
)

const formatBatchTitle = (batch: GenerationTask, index: number): string => {
  const ordinal = Math.max(1, props.batches.length - index)
  const toolName =
    batch.tool_preset_id !== null ? workflowNameById.value.get(batch.tool_preset_id) : undefined
  const parts = [t('imageGeneration.advancedDrawer.batchOrdinal', { n: ordinal })]
  if (toolName) parts.push(toolName)
  return parts.join(' · ')
}

const formatBatchUpdatedTime = (batch: GenerationTask): string =>
  formatLocalDateTime(batch.updated_at, locale?.value ?? 'zh')

const drawerVisible = computed({
  get: () => props.visible,
  set: (value: boolean) => emit('update:visible', value),
})

const currentTab = computed<ImageGenerationAdvancedTab>({
  get: () => props.activeTab,
  set: (value: ImageGenerationAdvancedTab) => emit('update:activeTab', value),
})

const localPollInterval = computed({
  get: () => props.pollIntervalSeconds,
  set: (value: number | undefined) => {
    if (typeof value === 'number' && Number.isFinite(value)) {
      emit('update:pollIntervalSeconds', Math.max(0.5, Math.min(20, value)))
    }
  },
})

const localWaitTimeout = computed({
  get: () => props.waitTimeoutSeconds,
  set: (value: number | undefined) => {
    if (typeof value === 'number' && Number.isFinite(value)) {
      emit('update:waitTimeoutSeconds', Math.max(30, Math.min(3600, value)))
    }
  },
})

const localSeedStrategy = computed({
  get: () => props.seedStrategy,
  set: (value: 'per_page' | 'shared_candidate') => emit('update:seedStrategy', value),
})

const openToolsSettings = async () => {
  drawerVisible.value = false
  await router.push(props.settingsToolsLocation)
}

const handleTabKeydown = (event: KeyboardEvent) => {
  if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
    event.preventDefault()
    currentTab.value = currentTab.value === 'params' ? 'batches' : 'params'
  } else if (event.key === 'Home') {
    event.preventDefault()
    currentTab.value = 'params'
  } else if (event.key === 'End') {
    event.preventDefault()
    currentTab.value = 'batches'
  }
}
</script>

<template>
  <el-drawer
    v-model="drawerVisible"
    direction="rtl"
    size="min(500px, 100vw)"
    class="generation-advanced-drawer"
    append-to-body
  >
    <template #header>
      <div class="generation-advanced-drawer__header">
        <h2 class="generation-advanced-drawer__title">
          {{ t('imageGeneration.advancedDrawer.title') }}
        </h2>
      </div>
    </template>

    <div class="generation-advanced-drawer__body">
      <div
        class="generation-advanced-drawer__switch"
        role="tablist"
        :aria-label="t('imageGeneration.advancedDrawer.title')"
        @keydown="handleTabKeydown"
      >
        <button
          id="gen-drawer-tab-params"
          type="button"
          role="tab"
          class="generation-advanced-drawer__tab"
          :class="{ 'is-active': currentTab === 'params' }"
          :aria-selected="currentTab === 'params'"
          :tabindex="currentTab === 'params' ? 0 : -1"
          aria-controls="gen-drawer-panel-params"
          @click="currentTab = 'params'"
        >
          <span>{{ t('imageGeneration.advancedDrawer.tabs.params') }}</span>
        </button>
        <button
          id="gen-drawer-tab-batches"
          type="button"
          role="tab"
          class="generation-advanced-drawer__tab"
          :class="{ 'is-active': currentTab === 'batches' }"
          :aria-selected="currentTab === 'batches'"
          :tabindex="currentTab === 'batches' ? 0 : -1"
          aria-controls="gen-drawer-panel-batches"
          @click="currentTab = 'batches'"
        >
          <span>{{ t('imageGeneration.advancedDrawer.tabs.batches') }}</span>
          <span v-if="batches.length > 0" class="count-pill tabular">{{ batches.length }}</span>
        </button>
      </div>

      <section
        v-if="currentTab === 'params'"
        id="gen-drawer-panel-params"
        role="tabpanel"
        aria-labelledby="gen-drawer-tab-params"
        class="generation-advanced-drawer__section"
      >
        <el-form label-position="top" class="generation-advanced-drawer__form">
          <el-form-item :label="t('imageGeneration.generation.pollInterval')">
            <el-input-number
              v-model="localPollInterval"
              class="tabular"
              :min="0.5"
              :max="20"
              :step="0.5"
              :disabled="generationRunning"
            />
          </el-form-item>

          <el-form-item :label="t('imageGeneration.generation.waitTimeout')">
            <el-input-number
              v-model="localWaitTimeout"
              class="tabular"
              :min="30"
              :max="3600"
              :step="30"
              :disabled="generationRunning"
            />
          </el-form-item>

          <el-form-item :label="t('imageGeneration.generation.seedStrategy')">
            <el-select v-model="localSeedStrategy" :disabled="generationRunning">
              <el-option
                :label="t('imageGeneration.generation.perPageSeed')"
                value="per_page"
              />
              <el-option
                :label="t('imageGeneration.generation.sharedCandidateSeed')"
                value="shared_candidate"
              />
            </el-select>
          </el-form-item>
        </el-form>

        <div v-if="selectedTool" class="generation-advanced-drawer__tool-card">
          <div class="generation-advanced-drawer__tool-copy">
            <strong>{{ selectedTool.name }}</strong>
            <span>
              {{
                t('imageGeneration.generation.toolPromptType', {
                  provider: providerLabel,
                  promptType: t(`imageSpecs.promptTypes.${selectedTool.prompt_type}`),
                })
              }}
            </span>
          </div>
          <el-button size="small" plain :icon="Setting" @click="openToolsSettings">
            {{ t('imageGeneration.readiness.manageTools') }}
          </el-button>
        </div>
      </section>

      <section
        v-else
        id="gen-drawer-panel-batches"
        role="tabpanel"
        aria-labelledby="gen-drawer-tab-batches"
        class="generation-advanced-drawer__section"
      >
        <div class="generation-advanced-drawer__block">
          <h3 class="generation-advanced-drawer__subhead">
            {{ t('imageGeneration.advancedDrawer.batchesTitle') }}
          </h3>
          <el-empty
            v-if="batches.length === 0"
            :image-size="56"
            :description="t('imageGeneration.advancedDrawer.noBatches')"
          />
          <ul v-else class="generation-advanced-drawer__batch-list">
            <li
              v-for="(batch, index) in batches"
              :key="batch.id"
              class="generation-advanced-drawer__batch-item"
              :class="{ 'is-selected': batch.id === selectedBatchId }"
            >
              <div class="generation-advanced-drawer__batch-top">
                <strong class="tabular">{{ formatBatchTitle(batch, index) }}</strong>
                <JobStatusBadge
                  :status="batch.status === 'pending' ? 'queued' : batch.status"
                  :label="t(`imageGeneration.batchStatuses.${batch.status}`)"
                  size="sm"
                />
              </div>
              <div class="generation-advanced-drawer__batch-bottom">
                <span class="generation-advanced-drawer__batch-meta tabular">
                  {{
                    batch.progress
                      ? `${batch.progress.completed_candidates}/${batch.batch_size}`
                      : t(
                          'imageGeneration.consistency.candidateCount',
                          { count: batch.candidate_count },
                          batch.candidate_count,
                        )
                  }}
                  · {{ formatBatchUpdatedTime(batch) }}
                </span>
                <span v-if="batch.id === selectedBatchId" class="count-pill">
                  {{ t('imageGeneration.advancedDrawer.currentBatch') }}
                </span>
                <el-button
                  v-else
                  size="small"
                  link
                  type="primary"
                  @click="emit('selectBatch', batch.id)"
                >
                  {{ t('imageGeneration.advancedDrawer.selectBatch') }}
                </el-button>
              </div>
            </li>
          </ul>
        </div>

        <div class="generation-advanced-drawer__block">
          <h3 class="generation-advanced-drawer__subhead">
            {{ t('imageGeneration.advancedDrawer.progressTitle') }}
          </h3>
          <el-empty
            v-if="progressEvents.length === 0"
            :image-size="56"
            :description="t('imageGeneration.progress.empty')"
          />
          <el-timeline v-else class="generation-advanced-drawer__timeline">
            <el-timeline-item
              v-for="event in progressEvents"
              :key="event.id"
              :timestamp="event.timestamp"
              :type="event.type"
            >
              <strong>{{ event.title }}</strong>
              <p class="generation-advanced-drawer__event-text">{{ event.content }}</p>
            </el-timeline-item>
          </el-timeline>
        </div>
      </section>
    </div>
  </el-drawer>
</template>

<style scoped>
.generation-advanced-drawer__header {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.generation-advanced-drawer__title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.35;
}

.generation-advanced-drawer__subtitle {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 13px;
  line-height: 1.45;
}

.generation-advanced-drawer__body {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.generation-advanced-drawer__switch {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 4px;
  padding: 4px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.generation-advanced-drawer__tab {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 34px;
  padding: 6px 10px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--c-ink-secondary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}

.generation-advanced-drawer__tab.is-active {
  border-color: var(--c-border);
  background: var(--c-surface);
  color: var(--c-ink-primary);
  font-weight: 600;
  box-shadow: var(--shadow-sheet);
}

.generation-advanced-drawer__section {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.generation-advanced-drawer__form :deep(.el-select) {
  width: 100%;
}

.generation-advanced-drawer__tool-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 12px 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.generation-advanced-drawer__tool-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.generation-advanced-drawer__tool-copy strong {
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
}

.generation-advanced-drawer__tool-copy span {
  color: var(--c-ink-secondary);
  font-size: 12px;
}

.generation-advanced-drawer__block {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}

.generation-advanced-drawer__subhead {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
}

.generation-advanced-drawer__batch-list {
  display: grid;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.generation-advanced-drawer__batch-item {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.generation-advanced-drawer__batch-item.is-selected {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
}

.generation-advanced-drawer__batch-top,
.generation-advanced-drawer__batch-bottom {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.generation-advanced-drawer__batch-meta {
  color: var(--c-ink-secondary);
  font-size: 12px;
}

.generation-advanced-drawer__timeline {
  padding-left: 4px;
}

.generation-advanced-drawer__event-text {
  margin: 4px 0 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
</style>
