<script setup lang="ts">
import { Lock, WarningFilled } from '@element-plus/icons-vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type {
  SceneConditions,
  ScriptCharacter,
  ScriptPage,
  ScriptPageReviewAnnotation,
  ScriptScene,
} from '@/api/scripts'
import ScriptReviewAnnotationBlock from '@/components/scripts/ScriptReviewAnnotationBlock.vue'
import {
  cloneScriptEditorForm,
  groupAnnotationsByField,
  isScriptFormDirty,
  type ScriptEditorFieldKey,
  type ScriptEditorFormState,
} from '@/components/scripts/scriptUi'
import InfoTip from '@/components/workspace/InfoTip.vue'
import PageFolioBadge from '@/components/workspace/PageFolioBadge.vue'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'

const props = withDefaults(
  defineProps<{
    visible: boolean
    mode: 'create' | 'edit'
    pageNo: number
    maxPageNo: number
    disablePageNo?: boolean
    page?: ScriptPage | null
    form: ScriptEditorFormState
    scenes: ScriptScene[]
    characters: ScriptCharacter[]
    loadingVisualSettings?: boolean
    canSave: boolean
    saving: boolean
    isReadOnlyLocked?: boolean
  }>(),
  {
    disablePageNo: false,
    page: null,
    loadingVisualSettings: false,
    isReadOnlyLocked: false,
  },
)

const emit = defineEmits<{
  'update:visible': [value: boolean]
  'update:pageNo': [value: number]
  updateField: [field: Exclude<keyof ScriptEditorFormState, 'scene_conditions'>, value: unknown]
  updateCondition: [field: keyof SceneConditions, value: string]
  save: []
}>()

const { t } = useI18n()

const conditionFields: Array<keyof SceneConditions> = [
  'time_of_day',
  'weather',
  'lighting',
  'atmosphere',
]

const baselineForm = ref<ScriptEditorFormState>(cloneScriptEditorForm(props.form))
const baselinePageNo = ref<number>(props.pageNo)

const syncBaseline = () => {
  baselineForm.value = cloneScriptEditorForm(props.form)
  baselinePageNo.value = props.pageNo
}

watch(
  () => [props.visible, props.mode, props.page?.id ?? null] as const,
  ([visible], prev) => {
    const wasVisible = prev?.[0] ?? false
    if (visible && (!wasVisible || prev?.[1] !== props.mode || prev?.[2] !== (props.page?.id ?? null))) {
      syncBaseline()
    }
  },
  { immediate: true, flush: 'sync' },
)

const isDirty = computed(() =>
  props.visible && isScriptFormDirty(props.form, baselineForm.value, props.pageNo, baselinePageNo.value),
)

const unsavedGuard = useUnsavedGuard({
  isDirty,
  title: () => t('scripts.editor.discardTitle'),
  message: () => t('scripts.editor.discardMessage'),
  confirmLabel: () => t('scripts.editor.discardConfirm'),
  cancelLabel: () => t('scripts.editor.discardCancel'),
})

const pageAnnotations = computed<ScriptPageReviewAnnotation[]>(() => {
  if (props.mode !== 'edit' || !props.page || props.page.script_review_status !== 'failed') {
    return []
  }
  return props.page.script_review_annotations ?? []
})

const groupedAnnotations = computed(() => groupAnnotationsByField(pageAnnotations.value))

const annotationsForField = (field: ScriptEditorFieldKey): ScriptPageReviewAnnotation[] =>
  groupedAnnotations.value.byField[field] ?? []

const showFallbackReviewError = computed(
  () =>
    props.mode === 'edit' &&
    props.page?.script_review_status === 'failed' &&
    pageAnnotations.value.length === 0 &&
    Boolean(props.page.script_review_error),
)

const showManualBadge = computed(
  () => props.mode === 'edit' && props.page?.script_source === 'manual' && Boolean(props.page?.summary),
)

const localPageNo = computed({
  get: () => props.pageNo,
  set: (value: number | undefined) => {
    if (typeof value === 'number' && Number.isFinite(value)) {
      emit('update:pageNo', Math.max(1, Math.min(props.maxPageNo, Math.trunc(value))))
    }
  },
})

const sceneIdModel = computed({
  get: () => props.form.scene_id,
  set: (value: number | null) => emit('updateField', 'scene_id', value),
})

const characterIdsModel = computed({
  get: () => props.form.character_ids,
  set: (value: number[]) => emit('updateField', 'character_ids', value),
})

const summaryModel = computed({
  get: () => props.form.summary,
  set: (value: string) => emit('updateField', 'summary', value),
})

const charactersModel = computed({
  get: () => props.form.characters,
  set: (value: string) => emit('updateField', 'characters', value),
})

const clothingModel = computed({
  get: () => props.form.clothing,
  set: (value: string) => emit('updateField', 'clothing', value),
})

const sceneTextModel = computed({
  get: () => props.form.scene,
  set: (value: string) => emit('updateField', 'scene', value),
})

const compositionModel = computed({
  get: () => props.form.composition,
  set: (value: string) => emit('updateField', 'composition', value),
})

const characterActionModel = computed({
  get: () => props.form.character_action,
  set: (value: string) => emit('updateField', 'character_action', value),
})

const dialogueModel = computed({
  get: () => props.form.dialogue,
  set: (value: string) => emit('updateField', 'dialogue', value),
})

const drawerVisible = computed({
  get: () => props.visible,
  set: (value: boolean) => emit('update:visible', value),
})

const requestClose = async (): Promise<boolean> => {
  if (props.saving) return false
  if (isDirty.value) {
    const confirmed = await unsavedGuard.confirmDiscard()
    if (!confirmed) return false
  }
  syncBaseline()
  emit('update:visible', false)
  return true
}

const handleBeforeClose = (done: () => void) => {
  void requestClose().then((ok) => {
    if (ok) done()
  })
}

const handleSave = () => {
  if (!props.canSave || props.saving || props.isReadOnlyLocked) return
  emit('save')
}

const handleKeydown = (event: KeyboardEvent) => {
  if (!props.visible) return
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
    event.preventDefault()
    handleSave()
  }
}

onMounted(() => {
  if (typeof window !== 'undefined') {
    window.addEventListener('keydown', handleKeydown)
  }
})

onBeforeUnmount(() => {
  if (typeof window !== 'undefined') {
    window.removeEventListener('keydown', handleKeydown)
  }
})

defineExpose({
  isDirty,
  syncBaseline,
  requestClose,
  handleKeydown,
})
</script>

<template>
  <el-drawer
    v-model="drawerVisible"
    direction="rtl"
    size="min(880px, 100vw)"
    class="script-editor-drawer"
    :before-close="handleBeforeClose"
    append-to-body
  >
    <template #header>
      <div class="script-editor-drawer__header">
        <div class="script-editor-drawer__title-row">
          <PageFolioBadge :page-no="pageNo" tone="accent" />
          <h2 class="script-editor-drawer__title">
            {{
              mode === 'create'
                ? t('scripts.editor.createTitle')
                : t('scripts.editor.editTitle', { pageNo })
            }}
          </h2>
          <el-tag
            v-if="showManualBadge"
            size="small"
            type="info"
            effect="plain"
          >
            {{ t('scripts.scriptSource.manual') }}
          </el-tag>
          <span v-if="isDirty" class="script-editor-drawer__dirty-pill">
            {{ t('scripts.editor.unsavedBadge') }}
          </span>
          <span
            v-if="pageAnnotations.length > 0"
            class="script-editor-drawer__blocker-pill tabular"
          >
            <el-icon aria-hidden="true"><WarningFilled /></el-icon>
            {{ t('scripts.annotations.countBadge', { count: pageAnnotations.length }, pageAnnotations.length) }}
          </span>
        </div>
      </div>
    </template>

    <div class="script-editor-drawer__body">
      <div v-if="isReadOnlyLocked" class="script-editor-drawer__lock-banner" role="status">
        <el-icon aria-hidden="true"><Lock /></el-icon>
        <span>{{ t('scripts.editor.readOnlyNotice') }}</span>
      </div>

      <el-form
        label-position="top"
        class="script-editor-drawer__grid"
        @submit.prevent="handleSave"
      >
        <!-- 左栏 36%：绑定与环境条件 -->
        <section class="script-editor-drawer__column script-editor-drawer__column--left">
          <div class="title-with-info script-editor-drawer__section-head">
            <h3 class="script-editor-drawer__section-title">
              {{ t('scripts.editor.bindingsHeading') }}
            </h3>
            <InfoTip
              :content="t('scripts.bindings.editHelp')"
              :label="t('scripts.editor.bindingsHeading')"
            />
          </div>

          <el-form-item :label="t('scripts.pages.columns.pageNo')">
            <el-input-number
              v-model="localPageNo"
              class="tabular"
              :min="1"
              :max="maxPageNo"
              :disabled="disablePageNo || mode === 'edit' || isReadOnlyLocked"
            />
          </el-form-item>

          <el-form-item :label="t('scripts.bindings.scene')" required>
            <el-select
              v-model="sceneIdModel"
              filterable
              :loading="loadingVisualSettings"
              :disabled="isReadOnlyLocked"
              :placeholder="t('scripts.bindings.selectScene')"
              class="script-editor-drawer__full"
            >
              <el-option
                v-for="sceneItem in scenes"
                :key="sceneItem.id"
                :value="sceneItem.id"
                :label="sceneItem.name"
              />
            </el-select>
            <ScriptReviewAnnotationBlock
              :annotations="annotationsForField('scene_id')"
              compact
            />
          </el-form-item>

          <el-form-item :label="t('scripts.bindings.characters')">
            <el-select
              v-model="characterIdsModel"
              multiple
              filterable
              :loading="loadingVisualSettings"
              :disabled="isReadOnlyLocked"
              :placeholder="t('scripts.bindings.selectCharacters')"
              class="script-editor-drawer__full"
            >
              <el-option
                v-for="character in characters"
                :key="character.id"
                :value="character.id"
                :label="character.name"
              />
            </el-select>
            <ScriptReviewAnnotationBlock
              :annotations="annotationsForField('character_ids')"
              compact
            />
          </el-form-item>

          <div class="script-editor-drawer__conditions">
            <h4 class="script-editor-drawer__sub-title">
              {{ t('scripts.bindings.conditions') }}
            </h4>
            <ScriptReviewAnnotationBlock
              :annotations="annotationsForField('scene_conditions')"
              compact
            />
            <el-form-item
              v-for="field in conditionFields"
              :key="field"
              :label="t(`scripts.bindings.${field}`)"
              class="script-editor-drawer__condition-item"
            >
              <el-input
                :model-value="form.scene_conditions[field]"
                :disabled="isReadOnlyLocked"
                :placeholder="t('scripts.bindings.unspecified')"
                @update:model-value="(val: string) => emit('updateCondition', field, val)"
              />
              <ScriptReviewAnnotationBlock
                :annotations="annotationsForField(`scene_conditions.${field}`)"
                compact
              />
            </el-form-item>
          </div>
        </section>

        <!-- 右栏 64%：页面脚本正文与字段级阻断批注 -->
        <section class="script-editor-drawer__column script-editor-drawer__column--right">
          <h3 class="script-editor-drawer__section-title">
            {{ t('scripts.editor.contentHeading') }}
          </h3>

          <div
            v-if="groupedAnnotations.unmapped.length > 0"
            class="script-editor-drawer__unmapped"
          >
            <ScriptReviewAnnotationBlock :annotations="groupedAnnotations.unmapped" />
          </div>

          <el-alert
            v-else-if="showFallbackReviewError && page?.script_review_error"
            class="script-editor-drawer__fallback-error"
            type="error"
            :title="t('scripts.annotations.fallbackTitle')"
            :description="page.script_review_error"
            :closable="false"
            show-icon
          />

          <el-form-item :label="t('scripts.fields.summary')" required>
            <el-input
              v-model="summaryModel"
              type="textarea"
              :rows="2"
              :disabled="isReadOnlyLocked"
              :placeholder="t('scripts.editor.summaryPlaceholder')"
            />
            <ScriptReviewAnnotationBlock :annotations="annotationsForField('summary')" />
          </el-form-item>

          <el-form-item :label="t('scripts.fields.characters')" required>
            <el-input
              v-model="charactersModel"
              type="textarea"
              :rows="3"
              :disabled="isReadOnlyLocked"
            />
            <ScriptReviewAnnotationBlock :annotations="annotationsForField('characters')" />
          </el-form-item>

          <el-form-item :label="t('scripts.fields.clothing')" required>
            <el-input
              v-model="clothingModel"
              type="textarea"
              :rows="3"
              :disabled="isReadOnlyLocked"
            />
            <ScriptReviewAnnotationBlock :annotations="annotationsForField('clothing')" />
          </el-form-item>

          <el-form-item :label="t('scripts.fields.scene')" required>
            <el-input
              v-model="sceneTextModel"
              type="textarea"
              :rows="3"
              :disabled="isReadOnlyLocked"
            />
            <ScriptReviewAnnotationBlock :annotations="annotationsForField('scene')" />
          </el-form-item>

          <el-form-item :label="t('scripts.fields.composition')" required>
            <el-input
              v-model="compositionModel"
              type="textarea"
              :rows="3"
              :disabled="isReadOnlyLocked"
            />
            <ScriptReviewAnnotationBlock :annotations="annotationsForField('composition')" />
          </el-form-item>

          <el-form-item :label="t('scripts.fields.characterAction')" required>
            <el-input
              v-model="characterActionModel"
              type="textarea"
              :rows="3"
              :disabled="isReadOnlyLocked"
            />
            <ScriptReviewAnnotationBlock :annotations="annotationsForField('character_action')" />
          </el-form-item>

          <el-form-item :label="t('scripts.fields.dialogue')">
            <el-input
              v-model="dialogueModel"
              type="textarea"
              :rows="3"
              :disabled="isReadOnlyLocked"
              :placeholder="t('scripts.editor.dialoguePlaceholder')"
            />
            <ScriptReviewAnnotationBlock :annotations="annotationsForField('dialogue')" />
          </el-form-item>
        </section>
      </el-form>
    </div>

    <template #footer>
      <div class="script-editor-drawer__footer">
        <span class="script-editor-drawer__shortcut">{{ t('scripts.editor.shortcutHint') }}</span>
        <div class="script-editor-drawer__footer-actions">
          <el-button :disabled="saving" @click="requestClose">
            {{ t('projects.cancel') }}
          </el-button>
          <el-button
            type="primary"
            :loading="saving"
            :disabled="!canSave || saving || isReadOnlyLocked"
            @click="handleSave"
          >
            {{ t('projects.save') }}
          </el-button>
        </div>
      </div>
    </template>
  </el-drawer>
</template>

<style scoped>
.script-editor-drawer__header {
  display: flex;
  align-items: center;
  min-width: 0;
}

.script-editor-drawer__title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.script-editor-drawer__title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.35;
}

.script-editor-drawer__dirty-pill {
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 8px;
  border: 1px solid var(--c-job-suspended-border);
  border-radius: var(--radius-pill);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
  font-size: 11px;
  font-weight: 600;
}

.script-editor-drawer__blocker-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 22px;
  padding: 0 8px;
  border: 1px solid var(--c-job-failed-border);
  border-radius: var(--radius-pill);
  background: var(--c-job-failed-bg);
  color: var(--c-job-failed-fg);
  font-size: 11px;
  font-weight: 600;
}

.script-editor-drawer__body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.script-editor-drawer__lock-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--c-job-running-border);
  border-radius: var(--radius-sm);
  background: var(--c-job-running-bg);
  color: var(--c-job-running-fg);
  font-size: 13px;
}

/* 880px 双栏分屏：左 36% 绑定与场景条件，右 64% 正文。 */
.script-editor-drawer__grid {
  display: grid;
  grid-template-columns: minmax(250px, 36%) minmax(0, 64%);
  gap: 20px;
  align-items: start;
}

.script-editor-drawer__column {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.script-editor-drawer__column--left {
  padding: 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.script-editor-drawer__column--right {
  min-width: 0;
}

.script-editor-drawer__column--right :deep(.el-textarea__inner) {
  max-width: 68ch;
  line-height: 1.55;
}

.script-editor-drawer__section-title {
  margin: 0 0 12px;
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
}

.script-editor-drawer__sub-title {
  margin: 4px 0 8px;
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 600;
}

.script-editor-drawer__full {
  width: 100%;
}

.script-editor-drawer__conditions {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding-top: 8px;
  border-top: 1px solid var(--c-border);
}

.script-editor-drawer__condition-item {
  margin-bottom: 10px;
}

.script-editor-drawer__help {
  margin: 6px 0 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.script-editor-drawer__unmapped,
.script-editor-drawer__fallback-error {
  margin-bottom: 14px;
}

.script-editor-drawer__footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
}

.script-editor-drawer__shortcut {
  color: var(--c-ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
}

.script-editor-drawer__footer-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

@media (max-width: 767.98px) {
  .script-editor-drawer__grid {
    grid-template-columns: 1fr;
    gap: 16px;
  }

  .script-editor-drawer__shortcut {
    display: none;
  }

  .script-editor-drawer__footer {
    justify-content: flex-end;
  }
}
</style>
