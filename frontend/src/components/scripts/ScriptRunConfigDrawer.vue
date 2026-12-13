<script setup lang="ts">
import { Tickets } from '@element-plus/icons-vue'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import type { OutlineVersion } from '@/api/outline'
import type { AIOutputLanguageOverride } from '@/api/settings'
import InfoTip from '@/components/workspace/InfoTip.vue'
import OutputLanguageSelect from '@/components/workspace/OutputLanguageSelect.vue'

/** 点击“批量生成脚本 / 新建脚本任务”时弹出的居中配置弹窗，承接总页数、输出语言与补充要求并直接发起生成。 */
const props = withDefaults(
  defineProps<{
    visible: boolean
    totalPages: number
    userRequirement: string
    outputLanguage?: AIOutputLanguageOverride
    selectedOutlineVersion: OutlineVersion | null
    isSelectedOutlineConfirmed: boolean
    canGenerate: boolean
    generatingBatch: boolean
    isReadOnlyLocked: boolean
  }>(),
  {
    outputLanguage: null,
  },
)

const emit = defineEmits<{
  'update:visible': [value: boolean]
  'update:totalPages': [value: number]
  'update:userRequirement': [value: string]
  'update:outputLanguage': [value: AIOutputLanguageOverride]
  generateBatch: []
  goOutline: []
}>()

const { t } = useI18n()

const dialogVisible = computed({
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

const localOutputLanguage = computed<AIOutputLanguageOverride>({
  get: () => props.outputLanguage ?? null,
  set: (value) => emit('update:outputLanguage', value),
})
</script>

<template>
  <el-dialog
    v-model="dialogVisible"
    :title="t('scripts.actions.generateBatch')"
    width="min(520px, calc(100vw - 32px))"
    class="script-batch-dialog"
    append-to-body
  >
    <div class="script-batch-dialog__body">
      <div class="script-batch-dialog__outline">
        <div class="script-batch-dialog__outline-meta">
          <span class="script-batch-dialog__meta-label">{{ t('scripts.config.outlineVersion') }}</span>
          <strong v-if="selectedOutlineVersion" class="tabular">
            v{{ selectedOutlineVersion.version_no }}
          </strong>
          <span v-else class="script-batch-dialog__muted">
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
        class="script-batch-dialog__notice"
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

      <el-form label-position="top" class="script-batch-dialog__form">
        <el-form-item :label="t('scripts.config.totalPages')">
          <el-input-number
            v-model="localTotalPages"
            class="tabular"
            :min="1"
            :max="300"
            :disabled="isReadOnlyLocked"
          />
        </el-form-item>

        <el-form-item :label="t('aiOutputLanguage.label')">
          <template #label>
            <span class="field-with-info">
              {{ t('aiOutputLanguage.label') }}
              <InfoTip :content="t('aiOutputLanguage.runHelp')" :label="t('aiOutputLanguage.label')" />
            </span>
          </template>
          <OutputLanguageSelect
            v-model="localOutputLanguage"
            variant="form"
            :disabled="isReadOnlyLocked"
            test-id="script-batch-output-language"
          />
        </el-form-item>

        <el-form-item :label="t('scripts.config.requirement')">
          <el-input
            v-model="localRequirement"
            type="textarea"
            :rows="4"
            :disabled="isReadOnlyLocked"
            :placeholder="t('scripts.config.requirementPlaceholder')"
          />
        </el-form-item>
      </el-form>
    </div>

    <template #footer>
      <el-button :disabled="generatingBatch" @click="dialogVisible = false">
        {{ t('projects.cancel') }}
      </el-button>
      <el-button
        :class="{ 'ai-gradient-button': canGenerate && !isReadOnlyLocked }"
        type="primary"
        :icon="Tickets"
        :loading="generatingBatch"
        :disabled="!canGenerate || isReadOnlyLocked"
        @click="emit('generateBatch')"
      >
        {{ t('scripts.actions.generateBatch') }}
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.script-batch-dialog__body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.script-batch-dialog__outline {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
}

.script-batch-dialog__outline-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.script-batch-dialog__meta-label {
  color: var(--c-ink-secondary);
  font-size: 12px;
}

.script-batch-dialog__muted {
  color: var(--c-ink-muted);
  font-size: 13px;
}

.script-batch-dialog__notice {
  margin: 0;
}

.script-batch-dialog__form :deep(.el-form-item:last-child) {
  margin-bottom: 0;
}
</style>
