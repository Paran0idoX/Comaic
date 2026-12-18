<script setup lang="ts">
import { ArrowDown, ArrowUp, Check, Delete } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, nextTick, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type {
  ApplyCharacterExtractionPayload,
  CharacterExtractionDiffItem,
  CharacterExtractionProposal,
  CharacterMergeDecisionItem,
} from '@/api/outline'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'

type ValueChoice = 'extracted' | 'current' | 'custom'

type EditableDraftItem = {
  key: string
  change_type: CharacterExtractionDiffItem['change_type']
  existing_character_id: number | null
  selected: boolean
  archive: boolean
  expanded: boolean
  valueChoice: ValueChoice
  changed_fields: CharacterExtractionDiffItem['changed_fields']
  current: CharacterExtractionDiffItem['current']
  extracted: CharacterExtractionDiffItem['extracted']
  draft: CharacterMergeDecisionItem
}

type FocusableInput = {
  focus?: () => void
  $el?: HTMLElement
}

const props = defineProps<{
  modelValue: boolean
  proposal: CharacterExtractionProposal | null
  applying: boolean
  discarding: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  apply: [proposalId: number, payload: ApplyCharacterExtractionPayload]
  discard: [proposalId: number]
}>()

const { t, te } = useI18n()

const visible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

const editableItems = ref<EditableDraftItem[]>([])
const initialSnapshotJson = ref('')
const validationAttempted = ref(false)
const cardElements = new Map<string, HTMLElement>()
const nameInputRefs = new Map<string, FocusableInput>()
const appearanceInputRefs = new Map<string, FocusableInput>()

const setCardRef = (key: string, el: unknown) => {
  if (el instanceof HTMLElement) {
    cardElements.set(key, el)
  } else {
    cardElements.delete(key)
  }
}

const setNameInputRef = (key: string, el: unknown) => {
  if (el && typeof el === 'object') {
    nameInputRefs.set(key, el as FocusableInput)
  } else {
    nameInputRefs.delete(key)
  }
}

const setAppearanceInputRef = (key: string, el: unknown) => {
  if (el && typeof el === 'object') {
    appearanceInputRefs.set(key, el as FocusableInput)
  } else {
    appearanceInputRefs.delete(key)
  }
}

const toDraftPayload = (item: CharacterExtractionDiffItem): CharacterMergeDecisionItem => {
  const source = item.extracted ?? item.current
  return {
    existing_character_id: item.existing_character_id,
    character_key: item.character_key,
    name: source?.name ?? item.character_key,
    role: source?.role ?? '',
    background: source?.background ?? '',
    appearance: source?.appearance ?? '',
    default_hairstyle: source?.default_hairstyle ?? '',
    default_clothing: source?.default_clothing ?? '',
    default_accessories: source?.default_accessories ?? '',
    default_color_palette: source?.default_color_palette ?? '',
    visual_type: item.current?.visual_type ?? 'stylized_human',
  }
}

const serializeEditableItems = (items: EditableDraftItem[]): string =>
  JSON.stringify(
    items.map((item) => ({
      key: item.key,
      selected: item.selected,
      archive: item.archive,
      draft: item.draft,
    })),
  )

const isMissingRequiredFields = (draft: CharacterMergeDecisionItem): boolean =>
  !draft.name.trim() || !draft.appearance.trim()

watch(
  () => [props.modelValue, props.proposal] as const,
  ([open, proposal]) => {
    validationAttempted.value = false
    if (!open || !proposal) {
      editableItems.value = []
      initialSnapshotJson.value = ''
      cardElements.clear()
      nameInputRefs.clear()
      appearanceInputRefs.clear()
      return
    }
    const nextItems = proposal.items.map((item, idx) => {
      const draft = toDraftPayload(item)
      // 新增与变更默认勾选合并；缺失角色默认保留不动（不自动归档）。
      const selected = item.change_type === 'added' || item.change_type === 'updated'
      // 默认折叠 8 字段编辑表单；缺少必填名称或固定样貌时自动展开提示补全。
      const expanded = selected && isMissingRequiredFields(draft)
      return {
        key: `${item.change_type}:${item.character_key}:${item.existing_character_id ?? idx}`,
        change_type: item.change_type,
        existing_character_id: item.existing_character_id,
        selected,
        archive: false,
        expanded,
        valueChoice: (item.extracted ? 'extracted' : 'current') as ValueChoice,
        changed_fields: item.changed_fields,
        current: item.current,
        extracted: item.extracted,
        draft,
      }
    })
    editableItems.value = nextItems
    initialSnapshotJson.value = serializeEditableItems(nextItems)
  },
  { immediate: true },
)

const isDirty = computed(
  () =>
    props.modelValue &&
    props.proposal !== null &&
    serializeEditableItems(editableItems.value) !== initialSnapshotJson.value,
)

const unsavedGuard = useUnsavedGuard({
  isDirty,
  enableRouteGuard: false,
  title: () => t('outline.extraction.unsavedTitle'),
  message: () => t('outline.extraction.unsavedMessage'),
  confirmLabel: () => t('outline.extraction.unsavedConfirm'),
  cancelLabel: () => t('outline.extraction.unsavedCancel'),
})

const handleBeforeClose = async (done: () => void) => {
  if (props.applying || props.discarding) return
  if (!isDirty.value) {
    done()
    return
  }
  const confirmed = await unsavedGuard.confirmDiscard()
  if (confirmed) {
    done()
  }
}

const counts = computed(() => {
  const result = { added: 0, updated: 0, unchanged: 0, missing: 0 }
  for (const item of editableItems.value) {
    result[item.change_type] += 1
  }
  return result
})

const selectedUpsertCount = computed(
  () =>
    editableItems.value.filter(
      (item) => (item.change_type === 'added' || item.change_type === 'updated') && item.selected,
    ).length,
)

const selectedArchiveCount = computed(
  () =>
    editableItems.value.filter(
      (item) => item.change_type === 'missing' && item.archive && item.existing_character_id !== null,
    ).length,
)

const hasSelectedAction = computed(() => selectedUpsertCount.value + selectedArchiveCount.value > 0)

const getItemErrors = (item: EditableDraftItem): { name: boolean; appearance: boolean } => {
  if ((item.change_type !== 'added' && item.change_type !== 'updated') || !item.selected) {
    return { name: false, appearance: false }
  }
  return {
    name: !item.draft.name.trim(),
    appearance: !item.draft.appearance.trim(),
  }
}

const hasItemValidationError = (item: EditableDraftItem): boolean => {
  const errors = getItemErrors(item)
  return errors.name || errors.appearance
}

const invalidSelectedItems = computed(() =>
  editableItems.value.filter((item) => hasItemValidationError(item)),
)

const markDraftEdited = (item: EditableDraftItem) => {
  item.valueChoice = 'custom'
}

const handleSelectedChange = (item: EditableDraftItem) => {
  if (item.selected) {
    if (item.valueChoice === 'current') {
      item.valueChoice = 'custom'
    }
    if (isMissingRequiredFields(item.draft)) {
      item.expanded = true
    }
  }
}

const toggleItemExpanded = (item: EditableDraftItem) => {
  item.expanded = !item.expanded
}

const useExtractedValues = (item: EditableDraftItem) => {
  if (!item.extracted) return
  item.draft = {
    ...item.draft,
    name: item.extracted.name,
    role: item.extracted.role,
    background: item.extracted.background,
    appearance: item.extracted.appearance,
    default_hairstyle: item.extracted.default_hairstyle,
    default_clothing: item.extracted.default_clothing,
    default_accessories: item.extracted.default_accessories,
    default_color_palette: item.extracted.default_color_palette,
  }
  item.valueChoice = 'extracted'
  item.selected = true
  if (isMissingRequiredFields(item.draft)) {
    item.expanded = true
  }
}

const useCurrentValues = (item: EditableDraftItem) => {
  if (!item.current) return
  item.draft = {
    ...item.draft,
    name: item.current.name,
    role: item.current.role,
    background: item.current.background,
    appearance: item.current.appearance,
    default_hairstyle: item.current.default_hairstyle,
    default_clothing: item.current.default_clothing,
    default_accessories: item.current.default_accessories,
    default_color_palette: item.current.default_color_palette,
    visual_type: item.current.visual_type,
  }
  item.valueChoice = 'current'
  item.selected = false
}

const fieldLabel = (field: string): string => {
  const key = `outline.extraction.fields.${field}`
  return typeof te === 'function' && te(key) ? t(key) : field
}

const tagType = (changeType: CharacterExtractionDiffItem['change_type']) => {
  if (changeType === 'added') return 'success'
  if (changeType === 'updated') return 'warning'
  if (changeType === 'missing') return 'danger'
  return 'info'
}

const focusInvalidItem = async (item: EditableDraftItem) => {
  await nextTick()
  const cardEl = cardElements.get(item.key)
  cardEl?.scrollIntoView?.({ behavior: 'smooth', block: 'center' })
  const errors = getItemErrors(item)
  const targetInput = errors.name
    ? nameInputRefs.get(item.key)
    : appearanceInputRefs.get(item.key)
  targetInput?.focus?.()
}

const handleApply = () => {
  if (!props.proposal || props.applying || !hasSelectedAction.value) return
  const invalidItems = invalidSelectedItems.value
  if (invalidItems.length > 0) {
    validationAttempted.value = true
    for (const item of invalidItems) {
      item.expanded = true
    }
    ElMessage?.warning?.(t('outline.extraction.validationError', { count: invalidItems.length }))
    void focusInvalidItem(invalidItems[0]!)
    return
  }

  const upserts: CharacterMergeDecisionItem[] = []
  const archiveIds: number[] = []
  for (const item of editableItems.value) {
    if ((item.change_type === 'added' || item.change_type === 'updated') && item.selected) {
      upserts.push({
        ...item.draft,
        name: item.draft.name.trim(),
        appearance: item.draft.appearance.trim(),
      })
    } else if (
      item.change_type === 'missing' &&
      item.archive &&
      item.existing_character_id !== null
    ) {
      archiveIds.push(item.existing_character_id)
    }
  }
  emit('apply', props.proposal.id, {
    upserts,
    archive_character_ids: archiveIds,
  })
}

const handleDiscard = async () => {
  if (!props.proposal || props.discarding) return
  try {
    await ElMessageBox.confirm(
      t('outline.extraction.discardConfirmMessage'),
      t('outline.extraction.discardConfirmTitle'),
      {
        type: 'warning',
        confirmButtonText: t('outline.extraction.discard'),
        cancelButtonText: t('projects.cancel'),
        distinguishCancelAndClose: true,
      },
    )
  } catch {
    return
  }
  emit('discard', props.proposal.id)
}

defineExpose({
  isDirty,
  confirmDiscard: () => unsavedGuard.confirmDiscard(),
})
</script>

<template>
  <el-drawer
    v-model="visible"
    :title="t('outline.extraction.drawerTitle')"
    size="min(780px, 95vw)"
    :before-close="handleBeforeClose"
    append-to-body
  >
    <div v-if="proposal" class="diff-drawer">
      <div class="diff-drawer__summary">
        <el-tag type="success" effect="plain" class="tabular">
          {{ t('outline.extraction.summary.added', { count: counts.added }) }}
        </el-tag>
        <el-tag type="warning" effect="plain" class="tabular">
          {{ t('outline.extraction.summary.updated', { count: counts.updated }) }}
        </el-tag>
        <el-tag type="info" effect="plain" class="tabular">
          {{ t('outline.extraction.summary.unchanged', { count: counts.unchanged }) }}
        </el-tag>
        <el-tag v-if="counts.missing > 0" type="danger" effect="plain" class="tabular">
          {{ t('outline.extraction.summary.missing', { count: counts.missing }) }}
        </el-tag>
        <el-tag v-if="isDirty" type="warning" effect="plain">
          {{ t('outline.extraction.unsavedBadge') }}
        </el-tag>
      </div>

      <el-empty
        v-if="editableItems.length === 0"
        :description="t('outline.extraction.emptyResult')"
      />

      <div v-else class="diff-list">
        <article
          v-for="item in editableItems"
          :key="item.key"
          :ref="(el: unknown) => setCardRef(item.key, el)"
          class="diff-card"
          :class="[
            `diff-card--${item.change_type}`,
            { 'diff-card--invalid': hasItemValidationError(item) },
          ]"
        >
          <header class="diff-card__header">
            <div class="diff-card__title-group">
              <el-checkbox
                v-if="item.change_type === 'added' || item.change_type === 'updated'"
                v-model="item.selected"
                @change="handleSelectedChange(item)"
              >
                <strong>{{ item.draft.name || item.draft.character_key }}</strong>
              </el-checkbox>
              <strong v-else>{{ item.current?.name || item.draft.character_key }}</strong>
              <span class="diff-card__key tabular">{{ item.draft.character_key }}</span>
              <el-tag :type="tagType(item.change_type)" effect="plain" size="small">
                {{ t(`outline.extraction.changeTypes.${item.change_type}`) }}
              </el-tag>
              <el-tag
                v-if="item.change_type === 'updated' && item.valueChoice === 'current'"
                type="info"
                effect="plain"
                size="small"
              >
                {{ t('outline.extraction.keptCurrentBadge') }}
              </el-tag>
              <el-tag
                v-if="hasItemValidationError(item)"
                type="danger"
                effect="plain"
                size="small"
              >
                {{ t('outline.extraction.missingRequiredBadge') }}
              </el-tag>
            </div>

            <div class="diff-card__actions">
              <div v-if="item.change_type === 'updated'" class="diff-card__quick-actions">
                <el-button
                  size="small"
                  text
                  :type="item.valueChoice === 'current' ? 'primary' : undefined"
                  @click="useCurrentValues(item)"
                >
                  {{ t('outline.extraction.keepCurrent') }}
                </el-button>
                <el-button
                  size="small"
                  text
                  :type="item.valueChoice === 'extracted' ? 'primary' : undefined"
                  @click="useExtractedValues(item)"
                >
                  {{ t('outline.extraction.useExtracted') }}
                </el-button>
              </div>
              <el-checkbox
                v-else-if="item.change_type === 'missing'"
                v-model="item.archive"
                class="diff-card__archive-check"
              >
                {{ t('outline.extraction.archiveMissing') }}
              </el-checkbox>

              <el-button
                v-if="(item.change_type === 'added' || item.change_type === 'updated') && item.selected"
                size="small"
                text
                :aria-expanded="item.expanded"
                :aria-controls="`diff-editor-${item.key}`"
                @click="toggleItemExpanded(item)"
              >
                <span>
                  {{
                    item.expanded
                      ? t('outline.extraction.collapseEditor')
                      : t('outline.extraction.expandEditor')
                  }}
                </span>
                <el-icon class="diff-card__toggle-icon" aria-hidden="true">
                  <ArrowUp v-if="item.expanded" />
                  <ArrowDown v-else />
                </el-icon>
              </el-button>
            </div>
          </header>

          <p v-if="item.change_type === 'missing'" class="diff-card__note">
            {{ t('outline.extraction.missingHint') }}
          </p>
          <p v-else-if="item.change_type === 'unchanged'" class="diff-card__note">
            {{ t('outline.extraction.unchangedHint') }}
          </p>

          <template v-else>
            <div v-if="item.changed_fields.length > 0" class="diff-table">
              <div class="diff-table__header">
                <span>{{ t('outline.extraction.diffHeaders.field') }}</span>
                <span>{{ t('outline.extraction.diffHeaders.current') }}</span>
                <span>{{ t('outline.extraction.diffHeaders.extracted') }}</span>
              </div>
              <div v-for="diff in item.changed_fields" :key="diff.field" class="diff-table__row">
                <span class="diff-table__field">{{ fieldLabel(diff.field) }}</span>
                <div class="diff-table__old">
                  <span class="diff-table__mobile-label">
                    {{ t('outline.extraction.diffHeaders.current') }}
                  </span>
                  <span>{{ diff.current || '—' }}</span>
                </div>
                <div class="diff-table__new">
                  <span class="diff-table__mobile-label">
                    {{ t('outline.extraction.diffHeaders.extracted') }}
                  </span>
                  <span>{{ diff.extracted || '—' }}</span>
                </div>
              </div>
            </div>

            <div
              v-else-if="item.selected && !item.expanded"
              class="diff-card__preview"
            >
              <span v-if="item.draft.role" class="diff-card__preview-item">
                {{ item.draft.role }}
              </span>
              <span class="diff-card__preview-item">
                {{ item.draft.appearance || '—' }}
              </span>
            </div>

            <div
              v-if="item.selected && item.expanded"
              :id="`diff-editor-${item.key}`"
              class="diff-editor"
            >
              <div class="diff-editor__grid">
                <div class="diff-editor__field">
                  <label :for="`diff-name-${item.key}`" class="diff-editor__label">
                    <span>{{ t('outline.characters.name') }}</span>
                    <span class="diff-editor__required" aria-hidden="true">*</span>
                  </label>
                  <el-input
                    :id="`diff-name-${item.key}`"
                    :ref="(el: unknown) => setNameInputRef(item.key, el)"
                    v-model="item.draft.name"
                    size="small"
                    :class="{ 'is-invalid': getItemErrors(item).name }"
                    aria-required="true"
                    :aria-invalid="getItemErrors(item).name ? 'true' : undefined"
                    @input="markDraftEdited(item)"
                  />
                  <span
                    v-if="getItemErrors(item).name"
                    class="diff-editor__error"
                    role="alert"
                  >
                    {{ t('outline.characters.nameRequired') }}
                  </span>
                </div>

                <div class="diff-editor__field">
                  <span class="diff-editor__label">
                    {{ t('visualSettings.visualType.label') }}
                  </span>
                  <el-select
                    v-model="item.draft.visual_type"
                    size="small"
                    :aria-label="t('visualSettings.visualType.label')"
                    @change="markDraftEdited(item)"
                  >
                    <el-option
                      value="stylized_human"
                      :label="t('visualSettings.visualType.stylized_human')"
                    />
                    <el-option
                      value="realistic_human"
                      :label="t('visualSettings.visualType.realistic_human')"
                    />
                    <el-option
                      value="non_human"
                      :label="t('visualSettings.visualType.non_human')"
                    />
                  </el-select>
                </div>
              </div>

              <div class="diff-editor__field">
                <label :for="`diff-role-${item.key}`" class="diff-editor__label">
                  {{ t('outline.characters.role') }}
                </label>
                <el-input
                  :id="`diff-role-${item.key}`"
                  v-model="item.draft.role"
                  size="small"
                  @input="markDraftEdited(item)"
                />
              </div>

              <div class="diff-editor__field">
                <label :for="`diff-appearance-${item.key}`" class="diff-editor__label">
                  <span>{{ t('outline.characters.appearance') }}</span>
                  <span class="diff-editor__required" aria-hidden="true">*</span>
                </label>
                <el-input
                  :id="`diff-appearance-${item.key}`"
                  :ref="(el: unknown) => setAppearanceInputRef(item.key, el)"
                  v-model="item.draft.appearance"
                  type="textarea"
                  :rows="2"
                  size="small"
                  :class="{ 'is-invalid': getItemErrors(item).appearance }"
                  aria-required="true"
                  :aria-invalid="getItemErrors(item).appearance ? 'true' : undefined"
                  @input="markDraftEdited(item)"
                />
                <span
                  v-if="getItemErrors(item).appearance"
                  class="diff-editor__error"
                  role="alert"
                >
                  {{ t('outline.characters.appearanceRequired') }}
                </span>
              </div>

              <div class="diff-editor__field">
                <label :for="`diff-background-${item.key}`" class="diff-editor__label">
                  {{ t('outline.characters.background') }}
                </label>
                <el-input
                  :id="`diff-background-${item.key}`"
                  v-model="item.draft.background"
                  type="textarea"
                  :rows="2"
                  size="small"
                  @input="markDraftEdited(item)"
                />
              </div>

              <div class="diff-editor__grid">
                <div class="diff-editor__field">
                  <label :for="`diff-hair-${item.key}`" class="diff-editor__label">
                    {{ t('outline.characters.defaultHairstyle') }}
                  </label>
                  <el-input
                    :id="`diff-hair-${item.key}`"
                    v-model="item.draft.default_hairstyle"
                    size="small"
                    @input="markDraftEdited(item)"
                  />
                </div>
                <div class="diff-editor__field">
                  <label :for="`diff-clothing-${item.key}`" class="diff-editor__label">
                    {{ t('outline.characters.defaultClothing') }}
                  </label>
                  <el-input
                    :id="`diff-clothing-${item.key}`"
                    v-model="item.draft.default_clothing"
                    size="small"
                    @input="markDraftEdited(item)"
                  />
                </div>
                <div class="diff-editor__field">
                  <label :for="`diff-accessories-${item.key}`" class="diff-editor__label">
                    {{ t('outline.characters.defaultAccessories') }}
                  </label>
                  <el-input
                    :id="`diff-accessories-${item.key}`"
                    v-model="item.draft.default_accessories"
                    size="small"
                    @input="markDraftEdited(item)"
                  />
                </div>
                <div class="diff-editor__field">
                  <label :for="`diff-palette-${item.key}`" class="diff-editor__label">
                    {{ t('outline.characters.defaultColorPalette') }}
                  </label>
                  <el-input
                    :id="`diff-palette-${item.key}`"
                    v-model="item.draft.default_color_palette"
                    size="small"
                    @input="markDraftEdited(item)"
                  />
                </div>
              </div>
            </div>
          </template>
        </article>
      </div>
    </div>

    <template #footer>
      <div class="diff-drawer__footer">
        <el-button
          plain
          type="danger"
          :icon="Delete"
          :loading="discarding"
          :disabled="applying"
          @click="handleDiscard"
        >
          {{ t('outline.extraction.discard') }}
        </el-button>
        <div class="diff-drawer__footer-right">
          <span
            class="diff-drawer__selection-hint tabular"
            :class="{ 'is-empty': !hasSelectedAction }"
            :role="validationAttempted && invalidSelectedItems.length > 0 ? 'alert' : undefined"
          >
            {{
              hasSelectedAction
                ? t('outline.extraction.applyHint', {
                    upserts: selectedUpsertCount,
                    archives: selectedArchiveCount,
                  })
                : t('outline.extraction.noSelectionHint')
            }}
          </span>
          <el-button
            type="primary"
            :icon="Check"
            :loading="applying"
            :disabled="discarding || !hasSelectedAction"
            @click="handleApply"
          >
            {{ t('outline.extraction.apply') }}
          </el-button>
        </div>
      </div>
    </template>
  </el-drawer>
</template>

<style scoped>
.diff-drawer {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.diff-drawer__summary {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.diff-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.diff-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.diff-card--added {
  border-color: var(--c-job-succeeded-border);
}

.diff-card--updated {
  border-color: var(--c-job-suspended-border);
}

.diff-card--missing {
  border-color: var(--c-job-failed-border);
}

.diff-card--invalid {
  border-color: var(--c-job-failed-fg);
}

.diff-card__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.diff-card__title-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.diff-card__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.diff-card__quick-actions {
  display: inline-flex;
  align-items: center;
  gap: 2px;
}

.diff-card__toggle-icon {
  margin-left: 4px;
  font-size: 13px;
}

.diff-card__key {
  color: var(--c-ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
}

.diff-card__note {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 12px;
}

.diff-card__preview {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.5;
}

.diff-card__preview-item {
  overflow-wrap: anywhere;
}

.diff-table {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px;
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
  font-size: 12px;
}

.diff-table__header {
  display: grid;
  grid-template-columns: 96px minmax(0, 1fr) minmax(0, 1fr);
  gap: 8px;
  padding-bottom: 4px;
  border-bottom: 1px solid var(--c-border);
  color: var(--c-ink-muted);
  font-size: 11px;
  font-weight: 600;
}

.diff-table__row {
  display: grid;
  grid-template-columns: 96px minmax(0, 1fr) minmax(0, 1fr);
  gap: 8px;
  align-items: start;
}

.diff-table__field {
  color: var(--c-ink-muted);
  font-weight: 600;
  padding-top: 4px;
}

.diff-table__mobile-label {
  display: none;
  margin-bottom: 2px;
  color: var(--c-ink-muted);
  font-size: 11px;
  font-weight: 600;
}

.diff-table__old {
  padding: 4px 6px;
  border: 1px solid var(--c-job-failed-border);
  border-radius: var(--radius-sm);
  background: var(--c-job-failed-bg);
  color: var(--c-ink-secondary);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.diff-table__new {
  padding: 4px 6px;
  border: 1px solid var(--c-job-succeeded-border);
  border-radius: var(--radius-sm);
  background: var(--c-job-succeeded-bg);
  color: var(--c-ink-primary);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.diff-editor {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--c-border);
}

.diff-editor__grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.diff-editor__field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--c-ink-secondary);
  min-width: 0;
}

.diff-editor__label {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-weight: 500;
  color: var(--c-ink-secondary);
}

.diff-editor__required {
  color: var(--c-job-failed-fg);
  font-weight: 600;
}

.diff-editor__error {
  color: var(--c-job-failed-fg);
  font-size: 11px;
  line-height: 1.4;
}

.diff-editor__field :deep(.is-invalid .el-input__wrapper),
.diff-editor__field :deep(.is-invalid .el-textarea__inner) {
  box-shadow: 0 0 0 1px var(--c-job-failed-fg) inset;
}

.diff-drawer__footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  width: 100%;
}

.diff-drawer__footer-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 10px;
  margin-left: auto;
}

.diff-drawer__selection-hint {
  color: var(--c-ink-muted);
  font-size: 12px;
}

.diff-drawer__selection-hint.is-empty {
  color: var(--c-job-suspended-fg);
}

@media (max-width: 767.98px) {
  .diff-table__header {
    display: none;
  }

  .diff-table__row {
    grid-template-columns: 1fr;
    gap: 4px;
    padding-bottom: 6px;
    border-bottom: 1px solid var(--c-border);
  }

  .diff-table__row:last-child {
    padding-bottom: 0;
    border-bottom: 0;
  }

  .diff-table__field {
    padding-top: 0;
  }

  .diff-table__mobile-label {
    display: block;
  }

  .diff-editor__grid {
    grid-template-columns: 1fr;
  }

  .diff-drawer__footer-right {
    width: 100%;
    margin-left: 0;
  }
}
</style>
