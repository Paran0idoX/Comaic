<script setup lang="ts">
import { Lock, WarningFilled } from '@element-plus/icons-vue'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type {
  SceneConditions,
  ScriptPage,
  ScriptPageReviewAnnotation,
  ScriptSectionCharacter,
  ScriptSectionSceneItem,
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
    page: ScriptPage | null
    form: ScriptEditorFormState
    scenes: ScriptSectionSceneItem[]
    characters: ScriptSectionCharacter[]
    loadingVisualSettings?: boolean
    canSave: boolean
    saving: boolean
    isReadOnlyLocked?: boolean
  }>(),
  {
    loadingVisualSettings: false,
    isReadOnlyLocked: false,
  },
)

const emit = defineEmits<{
  'update:visible': [value: boolean]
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
const attemptedSave = ref(false)
const touchedFields = reactive({
  scene_id: false,
  visual_description: false,
  composition: false,
})

const resetValidationUi = () => {
  attemptedSave.value = false
  touchedFields.scene_id = false
  touchedFields.visual_description = false
  touchedFields.composition = false
}

const syncBaseline = () => {
  baselineForm.value = cloneScriptEditorForm(props.form)
  resetValidationUi()
}

watch(
  () => [props.visible, props.page?.id ?? null] as const,
  ([visible], prev) => {
    const wasVisible = prev?.[0] ?? false
    if (visible && (!wasVisible || prev?.[1] !== (props.page?.id ?? null))) {
      syncBaseline()
    }
  },
  { immediate: true, flush: 'sync' },
)

const isDirty = computed(() =>
  props.visible && isScriptFormDirty(props.form, baselineForm.value),
)

const unsavedGuard = useUnsavedGuard({
  isDirty,
  title: () => t('scripts.editor.discardTitle'),
  message: () => t('scripts.editor.discardMessage'),
  confirmLabel: () => t('scripts.editor.discardConfirm'),
  cancelLabel: () => t('scripts.editor.discardCancel'),
})

const pageAnnotations = computed<ScriptPageReviewAnnotation[]>(() => {
  if (!props.page || props.page.script_review_status !== 'failed') {
    return []
  }
  return props.page.script_review_annotations ?? []
})

const groupedAnnotations = computed(() => groupAnnotationsByField(pageAnnotations.value))

const annotationsForField = (field: ScriptEditorFieldKey): ScriptPageReviewAnnotation[] =>
  groupedAnnotations.value.byField[field] ?? []

const showFallbackReviewError = computed(
  () =>
    props.page?.script_review_status === 'failed' &&
    pageAnnotations.value.length === 0 &&
    Boolean(props.page.script_review_error),
)

const showManualBadge = computed(
  () => props.page?.script_source === 'manual' && Boolean(props.page?.visual_description),
)

const pageNo = computed(() => props.page?.page_no ?? 1)

const sceneIdModel = computed({
  get: () => props.form.scene_id,
  set: (value: number | null) => emit('updateField', 'scene_id', value),
})

const characterIdsModel = computed({
  get: () => props.form.section_character_ids,
  set: (value: number[]) => emit('updateField', 'section_character_ids', value),
})

const visualDescriptionModel = computed({
  get: () => props.form.visual_description,
  set: (value: string) => emit('updateField', 'visual_description', value),
})

const compositionModel = computed({
  get: () => props.form.composition,
  set: (value: string) => emit('updateField', 'composition', value),
})

const temporaryStateModel = computed({
  get: () => props.form.temporary_state,
  set: (value: string) => emit('updateField', 'temporary_state', value),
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

const sceneError = computed(() =>
  (attemptedSave.value || touchedFields.scene_id) && props.form.scene_id === null
    ? t('scripts.bindings.sceneRequired')
    : '',
)

const visualDescriptionError = computed(() =>
  (attemptedSave.value || touchedFields.visual_description) &&
  !props.form.visual_description.trim()
    ? t('scripts.editor.visualDescriptionRequired')
    : '',
)

const compositionError = computed(() =>
  (attemptedSave.value || touchedFields.composition) && !props.form.composition.trim()
    ? t('scripts.editor.compositionRequired')
    : '',
)

const handleSave = () => {
  if (props.saving || props.isReadOnlyLocked) return
  attemptedSave.value = true
  if (
    !props.canSave ||
    props.form.scene_id === null ||
    !props.form.visual_description.trim() ||
    !props.form.composition.trim()
  ) {
    return
  }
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
  handleSave,
  sceneError,
  visualDescriptionError,
  compositionError,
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
            {{ t('scripts.editor.editTitle', { pageNo }) }}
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

      <div v-if="page?.plan_beat" class="script-editor-drawer__plan-ref">
        <strong>{{ t('scripts.plan.pageBeatLabel') }}</strong>
        <span>{{ page.plan_beat }}</span>
        <span v-if="page.planned_scene_name" class="script-editor-drawer__plan-scene">
          ({{ page.planned_scene_name }})
        </span>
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

          <el-form-item :label="t('scripts.bindings.scene')" required :error="sceneError">
            <el-select
              v-model="sceneIdModel"
              filterable
              :loading="loadingVisualSettings"
              :disabled="isReadOnlyLocked"
              :placeholder="t('scripts.bindings.selectScene')"
              class="script-editor-drawer__full"
              @blur="touchedFields.scene_id = true"
              @change="touchedFields.scene_id = true"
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
              :annotations="annotationsForField('section_character_ids')"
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

          <el-form-item
            :label="t('scripts.fields.visualDescription')"
            required
            :error="visualDescriptionError"
          >
            <el-input
              v-model="visualDescriptionModel"
              type="textarea"
              :rows="5"
              :disabled="isReadOnlyLocked"
              :placeholder="t('scripts.editor.visualDescriptionPlaceholder')"
              @blur="touchedFields.visual_description = true"
            />
            <ScriptReviewAnnotationBlock :annotations="annotationsForField('visual_description')" />
          </el-form-item>

          <el-form-item
            :label="t('scripts.fields.composition')"
            required
            :error="compositionError"
          >
            <el-input
              v-model="compositionModel"
              type="textarea"
              :rows="3"
              :disabled="isReadOnlyLocked"
              :placeholder="t('scripts.editor.compositionPlaceholder')"
              @blur="touchedFields.composition = true"
            />
            <ScriptReviewAnnotationBlock :annotations="annotationsForField('composition')" />
          </el-form-item>

          <el-form-item :label="t('scripts.fields.temporaryState')">
            <el-input
              v-model="temporaryStateModel"
              type="textarea"
              :rows="2"
              :disabled="isReadOnlyLocked"
              :placeholder="t('scripts.editor.temporaryStatePlaceholder')"
            />
            <ScriptReviewAnnotationBlock :annotations="annotationsForField('temporary_state')" />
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
            :disabled="saving || isReadOnlyLocked"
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

.script-editor-drawer__plan-ref {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  padding: 10px 12px;
  border: 1px solid var(--c-accent-border);
  border-radius: var(--radius-sm);
  background: var(--c-accent-soft);
  font-size: 13px;
  color: var(--c-ink-primary);
}

.script-editor-drawer__plan-scene {
  color: var(--c-ink-muted);
  font-size: 12px;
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
