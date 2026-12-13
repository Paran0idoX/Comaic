<script setup lang="ts">
import { Delete, Refresh, Tickets, WarningFilled } from '@element-plus/icons-vue'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import type { OutlineVersion } from '@/api/outline'
import type { ScriptTask } from '@/api/scripts'

const props = withDefaults(
  defineProps<{
    visible: boolean
    totalPages: number
    userRequirement: string
    selectedOutlineVersion: OutlineVersion | null
    isSelectedOutlineConfirmed: boolean
    currentTask: ScriptTask | null
    canGenerate: boolean
    canContinue: boolean
    generatingBatch: boolean
    continuingBatch: boolean
    canDeleteTaskSections: boolean
    canDeleteAllScripts: boolean
    isReadOnlyLocked: boolean
  }>(),
  {},
)

const emit = defineEmits<{
  'update:visible': [value: boolean]
  'update:totalPages': [value: number]
  'update:userRequirement': [value: string]
  generateBatch: []
  continueBatch: []
  deleteTaskSections: []
  deleteAllScripts: []
  goOutline: []
}>()

const { t } = useI18n()

const drawerVisible = computed({
  get: () => props.visible,
  set: (value: boolean) => emit('update:visible', value),
})

const localTotalPages = computed({
  get: () => props.totalPages,
  set: (value: number | undefined) => {
    if (typeof value === 'number' && Number.isFinite(value)) {
      emit('update:totalPages', Math.max(1, Math.min(300, Math.trunc(value))))
    }
  },
})

const localRequirement = computed({
  get: () => props.userRequirement,
  set: (value: string) => emit('update:userRequirement', value),
})

const showContinuePrimary = computed(() => props.canContinue && props.currentTask !== null)
</script>

<template>
  <el-drawer
    v-model="drawerVisible"
    direction="rtl"
    size="min(460px, 100vw)"
    class="script-config-drawer"
    append-to-body
  >
    <template #header>
      <div class="script-config-drawer__header">
        <div class="script-config-drawer__title-row">
          <h2 class="script-config-drawer__title">{{ t('scripts.config.title') }}</h2>
          <span
            v-if="showContinuePrimary && currentTask"
            class="count-pill tabular"
          >
            #{{ currentTask.id }}
          </span>
        </div>
        <p class="script-config-drawer__subtitle">{{ t('scripts.config.drawerSubtitle') }}</p>
      </div>
    </template>

    <div class="script-config-drawer__body">
      <section class="script-config-drawer__card">
        <div class="script-config-drawer__outline">
          <div class="script-config-drawer__outline-meta">
            <span class="script-config-drawer__meta-label">{{ t('scripts.config.outlineVersion') }}</span>
            <strong v-if="selectedOutlineVersion" class="tabular">
              v{{ selectedOutlineVersion.version_no }}
            </strong>
            <span v-else class="script-config-drawer__muted">
              {{ t('scripts.readiness.outlineMissing') }}
            </span>
          </div>
          <el-tag
            v-if="selectedOutlineVersion"
            size="small"
            :type="isSelectedOutlineConfirmed ? 'success' : 'warning'"
            effect="light"
          >
            {{
              isSelectedOutlineConfirmed
                ? t('scripts.config.outlineConfirmed')
                : t('scripts.config.outlineUnconfirmed')
            }}
          </el-tag>
          <el-button v-else link type="primary" size="small" @click="emit('goOutline')">
            {{ t('scripts.needsOutline.action') }}
          </el-button>
        </div>

        <el-alert
          v-if="selectedOutlineVersion && !isSelectedOutlineConfirmed"
          class="script-config-drawer__notice"
          type="warning"
          :closable="false"
          show-icon
          :title="t('backendErrors.outline.version_not_confirmed')"
        >
          <template #default>
            <el-button link type="primary" size="small" @click="emit('goOutline')">
              {{ t('scripts.needsOutline.action') }}
            </el-button>
          </template>
        </el-alert>

        <el-form label-position="top" class="script-config-drawer__form">
          <el-form-item :label="t('scripts.config.totalPages')">
            <el-input-number
              v-model="localTotalPages"
              class="tabular"
              :min="1"
              :max="300"
              :disabled="isReadOnlyLocked"
            />
          </el-form-item>

          <el-form-item :label="t('scripts.config.requirement')">
            <el-input
              v-model="localRequirement"
              type="textarea"
              :rows="5"
              :disabled="isReadOnlyLocked"
              :placeholder="t('scripts.config.requirementPlaceholder')"
            />
          </el-form-item>
        </el-form>

        <div class="script-config-drawer__actions">
          <el-button
            v-if="showContinuePrimary"
            :class="{ 'ai-gradient-button': canContinue && !isReadOnlyLocked }"
            type="primary"
            :icon="Refresh"
            :loading="continuingBatch"
            :disabled="!canContinue || isReadOnlyLocked"
            @click="emit('continueBatch')"
          >
            {{ t('scripts.actions.continueBatch') }}
          </el-button>

          <el-button
            :class="{ 'ai-gradient-button': !showContinuePrimary && canGenerate && !isReadOnlyLocked }"
            :type="showContinuePrimary ? 'default' : 'primary'"
            :plain="showContinuePrimary"
            :icon="Tickets"
            :loading="generatingBatch"
            :disabled="!canGenerate || isReadOnlyLocked"
            @click="emit('generateBatch')"
          >
            {{ t('scripts.actions.generateBatch') }}
          </el-button>
        </div>
      </section>

      <section class="script-config-drawer__danger" :aria-label="t('scripts.config.dangerTitle')">
        <div class="script-config-drawer__danger-head">
          <el-icon class="script-config-drawer__danger-icon" aria-hidden="true">
            <WarningFilled />
          </el-icon>
          <div>
            <h3>{{ t('scripts.config.dangerTitle') }}</h3>
            <p>{{ t('scripts.config.dangerDescription') }}</p>
          </div>
        </div>

        <div v-if="currentTask" class="script-config-drawer__danger-row">
          <div class="script-config-drawer__danger-copy">
            <strong>{{ t('scripts.actions.deleteTaskSections') }}</strong>
            <span>{{ t('scripts.config.deleteTaskSectionsHint', { taskId: currentTask.id }) }}</span>
          </div>
          <el-button
            type="danger"
            plain
            size="small"
            :icon="Delete"
            :disabled="!canDeleteTaskSections || isReadOnlyLocked"
            @click="emit('deleteTaskSections')"
          >
            {{ t('scripts.actions.deleteTaskSections') }}
          </el-button>
        </div>

        <div class="script-config-drawer__danger-row">
          <div class="script-config-drawer__danger-copy">
            <strong>{{ t('scripts.actions.deleteAllScripts') }}</strong>
            <span>{{ t('scripts.config.deleteAllScriptsHint') }}</span>
          </div>
          <el-button
            type="danger"
            plain
            size="small"
            :icon="Delete"
            :disabled="!canDeleteAllScripts || isReadOnlyLocked"
            @click="emit('deleteAllScripts')"
          >
            {{ t('scripts.actions.deleteAllScripts') }}
          </el-button>
        </div>
      </section>
    </div>
  </el-drawer>
</template>

<style scoped>
.script-config-drawer__header {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.script-config-drawer__title-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.script-config-drawer__title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.35;
}

.script-config-drawer__subtitle {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 13px;
  line-height: 1.45;
}

.script-config-drawer__body {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.script-config-drawer__card {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 16px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.script-config-drawer__outline {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
}

.script-config-drawer__outline-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.script-config-drawer__meta-label {
  color: var(--c-ink-secondary);
  font-size: 12px;
}

.script-config-drawer__muted {
  color: var(--c-ink-muted);
  font-size: 13px;
}

.script-config-drawer__notice {
  margin: 0;
}

.script-config-drawer__form :deep(.el-form-item:last-child) {
  margin-bottom: 0;
}

.script-config-drawer__actions {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.script-config-drawer__actions :deep(.el-button) {
  width: 100%;
  margin-left: 0;
}

.script-config-drawer__danger {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px 16px;
  border: 1px solid var(--c-job-failed-border);
  border-radius: var(--radius-md);
  background: var(--c-job-failed-bg);
}

.script-config-drawer__danger-head {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.script-config-drawer__danger-icon {
  flex: 0 0 auto;
  margin-top: 2px;
  color: var(--c-job-failed-fg);
  font-size: 16px;
}

.script-config-drawer__danger-head h3 {
  margin: 0;
  color: var(--c-job-failed-fg);
  font-size: 14px;
  font-weight: 600;
}

.script-config-drawer__danger-head p {
  margin: 2px 0 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.45;
}

.script-config-drawer__danger-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface);
}

.script-config-drawer__danger-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.script-config-drawer__danger-copy strong {
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
}

.script-config-drawer__danger-copy span {
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.4;
}

@media (max-width: 767.98px) {
  .script-config-drawer__danger-row {
    flex-direction: column;
    align-items: stretch;
  }
}
</style>
