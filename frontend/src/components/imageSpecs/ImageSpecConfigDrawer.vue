<script setup lang="ts">
import { Delete, EditPen, MagicStick, MoreFilled, Plus } from '@element-plus/icons-vue'
import { computed, nextTick, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import type { ImagePromptType, ImageSpecPreset, ImageSpecPresetKind } from '@/api/imageSpecs'
import {
  IMAGE_SPEC_PROMPT_TYPE_ORDER,
  type ImageSpecDrawerSection,
} from '@/components/imageSpecs/imageSpecUi'
import InfoTip from '@/components/workspace/InfoTip.vue'
import OutputLanguageSelect from '@/components/workspace/OutputLanguageSelect.vue'
import type { PromptLanguage } from '@/composables/usePromptLanguage'

// 编译配置与提示词规则右侧抽屉：收敛全部准备参数与分镜规划系统提示词预设管理。
const props = defineProps<{
  visible: boolean
  section: ImageSpecDrawerSection
  promptType: ImagePromptType
  promptLanguage: PromptLanguage
  shotPresetId: number | null
  concurrency: number
  overwriteManual: boolean
  shotPresets: ImageSpecPreset[]
  totalPages: number
  expectedSpecCount: number
  compiling: boolean
  canCompile: boolean
}>()

const emit = defineEmits<{
  'update:visible': [value: boolean]
  'update:section': [value: ImageSpecDrawerSection]
  'update:promptType': [value: ImagePromptType]
  'update:promptLanguage': [value: PromptLanguage]
  'update:shotPresetId': [value: number | null]
  'update:concurrency': [value: number]
  'update:overwriteManual': [value: boolean]
  compile: []
  createPreset: [kind: ImageSpecPresetKind]
  editPreset: [preset: ImageSpecPreset]
  removePreset: [preset: ImageSpecPreset]
}>()

const { t } = useI18n()

const promptTypesInfoContent = computed(() =>
  [
    t('imageSpecs.promptTypeHint'),
    ...IMAGE_SPEC_PROMPT_TYPE_ORDER.map(
      (type) => `${t(`imageSpecs.promptTypes.${type}`)}${t('reviewRules.labelSeparator')}${t(`imageSpecs.promptTypes.${type}Hint`)}`,
    ),
  ].join(' '),
)

const drawerVisible = computed({
  get: () => props.visible,
  set: (value: boolean) => emit('update:visible', value),
})

const activeSection = computed<ImageSpecDrawerSection>({
  get: () => props.section,
  set: (value: ImageSpecDrawerSection) => emit('update:section', value),
})

const localPromptType = computed<ImagePromptType>({
  get: () => props.promptType,
  set: (value: ImagePromptType) => emit('update:promptType', value),
})

const localPromptLanguage = computed<PromptLanguage>({
  get: () => props.promptLanguage,
  set: (value: PromptLanguage) => emit('update:promptLanguage', value),
})

const localShotPresetId = computed<number | null>({
  get: () => props.shotPresetId,
  set: (value: number | null) => emit('update:shotPresetId', value),
})

const localConcurrency = computed<number>({
  get: () => props.concurrency,
  set: (value: number | undefined) => {
    if (typeof value === 'number' && Number.isFinite(value)) {
      emit('update:concurrency', Math.max(1, Math.min(20, Math.trunc(value))))
    }
  },
})

const localOverwriteManual = computed<boolean>({
  get: () => props.overwriteManual,
  set: (value: boolean) => emit('update:overwriteManual', value),
})

const scopeText = computed(() =>
  t('imageSpecs.readiness.scopeDetail', {
    pages: t('imageSpecs.readiness.pageCount', { count: props.totalPages }, props.totalPages),
    specs: t(
      'imageSpecs.readiness.specCount',
      { count: props.expectedSpecCount },
      props.expectedSpecCount,
    ),
  }),
)

const configTabRef = ref<HTMLButtonElement | null>(null)
const presetsTabRef = ref<HTMLButtonElement | null>(null)

const compileButtonLabel = computed(() =>
  t('imageSpecs.compileForType', {
    type: t(`imageSpecs.promptTypes.${localPromptType.value}`),
  }),
)

const focusTab = (section: ImageSpecDrawerSection) => {
  void nextTick(() => {
    const target = section === 'config' ? configTabRef.value : presetsTabRef.value
    target?.focus()
  })
}

const handleTabKeydown = (event: KeyboardEvent) => {
  let nextSection: ImageSpecDrawerSection | null = null
  if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
    nextSection = activeSection.value === 'config' ? 'presets' : 'config'
  } else if (event.key === 'Home') {
    nextSection = 'config'
  } else if (event.key === 'End') {
    nextSection = 'presets'
  }
  if (nextSection !== null) {
    event.preventDefault()
    activeSection.value = nextSection
    focusTab(nextSection)
  }
}
</script>

<template>
  <el-drawer
    v-model="drawerVisible"
    direction="rtl"
    size="min(520px, 100vw)"
    class="spec-config-drawer"
    append-to-body
  >
    <template #header>
      <div class="spec-config-drawer__header">
        <h2 class="spec-config-drawer__title">{{ t('imageSpecs.configDrawerTitle') }}</h2>
      </div>
    </template>

    <div class="spec-config-drawer__body">
      <div
        class="spec-config-drawer__switch"
        role="tablist"
        :aria-label="t('imageSpecs.configDrawerTitle')"
        @keydown="handleTabKeydown"
      >
        <button
          id="spec-drawer-tab-config"
          ref="configTabRef"
          type="button"
          role="tab"
          class="spec-config-drawer__tab"
          :class="{ 'is-active': activeSection === 'config' }"
          :aria-selected="activeSection === 'config'"
          :tabindex="activeSection === 'config' ? 0 : -1"
          aria-controls="spec-drawer-panel-config"
          @click="activeSection = 'config'"
        >
          <span>{{ t('imageSpecs.drawerTabs.config') }}</span>
        </button>
        <button
          id="spec-drawer-tab-presets"
          ref="presetsTabRef"
          type="button"
          role="tab"
          class="spec-config-drawer__tab"
          :class="{ 'is-active': activeSection === 'presets' }"
          :aria-selected="activeSection === 'presets'"
          :tabindex="activeSection === 'presets' ? 0 : -1"
          aria-controls="spec-drawer-panel-presets"
          @click="activeSection = 'presets'"
        >
          <span>{{ t('imageSpecs.drawerTabs.presets') }}</span>
          <span v-if="shotPresets.length > 0" class="count-pill tabular">{{ shotPresets.length }}</span>
        </button>
      </div>

      <section
        v-if="activeSection === 'config'"
        id="spec-drawer-panel-config"
        role="tabpanel"
        aria-labelledby="spec-drawer-tab-config"
        class="spec-config-drawer__section"
      >
        <el-form label-position="top" class="spec-config-drawer__form">
          <el-form-item for="" :label="t('imageSpecs.promptTypeLabel')">
            <template #label>
              <span class="field-with-info">
                {{ t('imageSpecs.promptTypeLabel') }}
                <InfoTip :content="promptTypesInfoContent" :label="t('imageSpecs.promptTypeLabel')" />
              </span>
            </template>
            <el-select
              v-model="localPromptType"
              :disabled="compiling"
              :aria-label="t('imageSpecs.promptTypeLabel')"
            >
              <el-option
                v-for="type in IMAGE_SPEC_PROMPT_TYPE_ORDER"
                :key="type"
                :label="t(`imageSpecs.promptTypes.${type}`)"
                :value="type"
              />
            </el-select>
          </el-form-item>

          <el-form-item for="" :label="t('ux.promptLanguage')">
            <template #label>
              <span class="field-with-info">
                {{ t('ux.promptLanguage') }}
                <InfoTip :content="t('ux.promptLanguageHelp')" :label="t('ux.promptLanguage')" />
              </span>
            </template>
            <OutputLanguageSelect
              v-model="localPromptLanguage"
              variant="form"
              :disabled="compiling"
              :aria-label="t('ux.promptLanguage')"
              test-id="image-spec-output-language"
            />
          </el-form-item>

          <el-form-item :label="t('imageSpecs.shotPlanner')">
            <el-select v-model="localShotPresetId" :disabled="compiling">
              <el-option
                v-for="item in shotPresets"
                :key="item.id"
                :label="item.name"
                :value="item.id"
              />
            </el-select>
          </el-form-item>

          <el-form-item :label="t('imageSpecs.concurrency')">
            <el-input-number
              v-model="localConcurrency"
              class="tabular"
              :min="1"
              :max="20"
              :disabled="compiling"
            />
          </el-form-item>

          <el-form-item>
            <el-checkbox v-model="localOverwriteManual" :disabled="compiling">
              {{ t('imageSpecs.overwriteManual') }}
            </el-checkbox>
            <p class="spec-config-drawer__overwrite-hint">
              {{ t('imageSpecs.overwriteManualHint') }}
            </p>
          </el-form-item>
        </el-form>

        <div class="spec-config-drawer__scope">
          <span class="spec-config-drawer__scope-label field-with-info">
            {{ t('imageSpecs.readiness.scope') }}
            <InfoTip :content="t('imageSpecs.readiness.scopeHint')" :label="t('imageSpecs.readiness.scope')" />
          </span>
          <strong class="tabular">{{ scopeText }}</strong>
        </div>

        <div class="spec-config-drawer__submit">
          <el-button
            :class="{ 'ai-gradient-button': canCompile }"
            type="primary"
            :icon="MagicStick"
            :loading="compiling"
            :disabled="!canCompile"
            @click="emit('compile')"
          >
            {{ compileButtonLabel }}
          </el-button>
        </div>
      </section>

      <section
        v-else
        id="spec-drawer-panel-presets"
        role="tabpanel"
        aria-labelledby="spec-drawer-tab-presets"
        class="spec-config-drawer__section"
      >
        <div class="spec-config-drawer__presets-bar">
          <h3>{{ t('imageSpecs.presets.title') }}</h3>
          <el-button
            size="small"
            :icon="Plus"
            @click="emit('createPreset', 'shot_planner_system_prompt')"
          >
            {{ t('imageSpecs.presets.create') }}
          </el-button>
        </div>

        <div class="spec-config-drawer__preset-list">
          <article v-for="preset in shotPresets" :key="preset.id" class="spec-config-drawer__preset-card">
            <div class="spec-config-drawer__preset-tags">
              <el-tag size="small">{{ t(`imageSpecs.presets.kinds.${preset.kind}`) }}</el-tag>
              <el-tag v-if="preset.is_default" size="small" type="success">
                {{ t('imageSpecs.presets.default') }}
              </el-tag>
            </div>
            <strong class="spec-config-drawer__preset-name">{{ preset.name }}</strong>
            <p v-if="preset.description" class="spec-config-drawer__preset-desc">
              {{ preset.description }}
            </p>
            <div class="spec-config-drawer__preset-actions">
              <el-button link type="primary" :icon="EditPen" @click="emit('editPreset', preset)">
                {{ t('projects.edit') }}
              </el-button>
              <el-dropdown trigger="click">
                <el-button link :icon="MoreFilled" :aria-label="t('imageSpecs.presets.more')" />
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item :icon="Delete" @click="emit('removePreset', preset)">
                      {{ t('projects.delete') }}
                    </el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </article>
        </div>
      </section>
    </div>
  </el-drawer>
</template>

<style scoped>
.spec-config-drawer__header {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.spec-config-drawer__title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.35;
}

.spec-config-drawer__body {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.spec-config-drawer__switch {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 4px;
  padding: 4px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.spec-config-drawer__tab {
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

.spec-config-drawer__tab.is-active {
  border-color: var(--c-border);
  background: var(--c-surface);
  color: var(--c-ink-primary);
  font-weight: 600;
  box-shadow: var(--shadow-sheet);
}

.spec-config-drawer__section {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.spec-config-drawer__form :deep(.el-select) {
  width: 100%;
}

.spec-config-drawer__form :deep(.el-form-item:last-child) {
  margin-bottom: 0;
}

.spec-config-drawer__scope {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
  font-size: 13px;
}

.spec-config-drawer__scope-label {
  color: var(--c-ink-secondary);
}

.spec-config-drawer__overwrite-hint {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.5;
}

.spec-config-drawer__submit :deep(.el-button) {
  width: 100%;
}

.spec-config-drawer__presets-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.spec-config-drawer__preset-list {
  display: grid;
  gap: 10px;
}

.spec-config-drawer__preset-card {
  display: grid;
  gap: 8px;
  padding: 12px 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.spec-config-drawer__preset-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.spec-config-drawer__preset-name {
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
  overflow-wrap: anywhere;
}

.spec-config-drawer__preset-desc {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.spec-config-drawer__preset-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}
</style>
