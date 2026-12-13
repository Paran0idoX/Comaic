<script setup lang="ts">
import { Check, Delete } from '@element-plus/icons-vue'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type {
  ApplyCharacterExtractionPayload,
  CharacterExtractionDiffItem,
  CharacterExtractionProposal,
  CharacterMergeDecisionItem,
} from '@/api/outline'

type EditableDraftItem = {
  key: string
  change_type: CharacterExtractionDiffItem['change_type']
  existing_character_id: number | null
  selected: boolean
  archive: boolean
  changed_fields: CharacterExtractionDiffItem['changed_fields']
  current: CharacterExtractionDiffItem['current']
  extracted: CharacterExtractionDiffItem['extracted']
  draft: CharacterMergeDecisionItem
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

const toDraftPayload = (item: CharacterExtractionDiffItem): CharacterMergeDecisionItem => {
  const source = item.extracted ?? item.current
  return {
    existing_character_id: item.existing_character_id,
    character_key: item.character_key,
    name: source?.name ?? item.character_key,
    role: source?.role ?? '',
    background: source?.background ?? '',
    appearance: source?.appearance ?? '',
    negative_constraints: source?.negative_constraints ?? '',
    default_hairstyle: source?.default_hairstyle ?? '',
    default_clothing: source?.default_clothing ?? '',
    default_accessories: source?.default_accessories ?? '',
    default_color_palette: source?.default_color_palette ?? '',
    visual_type: item.current?.visual_type ?? 'stylized_human',
  }
}

watch(
  () => [props.modelValue, props.proposal] as const,
  ([open, proposal]) => {
    if (!open || !proposal) {
      editableItems.value = []
      return
    }
    editableItems.value = proposal.items.map((item, idx) => ({
      key: `${item.change_type}:${item.character_key}:${item.existing_character_id ?? idx}`,
      change_type: item.change_type,
      existing_character_id: item.existing_character_id,
      // 新增与变更默认勾选合并；缺失角色默认保留不动（不自动归档）。
      selected: item.change_type === 'added' || item.change_type === 'updated',
      archive: false,
      changed_fields: item.changed_fields,
      current: item.current,
      extracted: item.extracted,
      draft: toDraftPayload(item),
    }))
  },
  { immediate: true },
)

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

const useExtractedValues = (item: EditableDraftItem) => {
  if (!item.extracted) return
  item.draft = {
    ...item.draft,
    name: item.extracted.name,
    role: item.extracted.role,
    background: item.extracted.background,
    appearance: item.extracted.appearance,
    negative_constraints: item.extracted.negative_constraints,
    default_hairstyle: item.extracted.default_hairstyle,
    default_clothing: item.extracted.default_clothing,
    default_accessories: item.extracted.default_accessories,
    default_color_palette: item.extracted.default_color_palette,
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
    negative_constraints: item.current.negative_constraints,
    default_hairstyle: item.current.default_hairstyle,
    default_clothing: item.current.default_clothing,
    default_accessories: item.current.default_accessories,
    default_color_palette: item.current.default_color_palette,
  }
}

const fieldLabel = (field: string): string => {
  const key = `outline.extraction.fields.${field}`
  return te(key) ? t(key) : field
}

const tagType = (changeType: CharacterExtractionDiffItem['change_type']) => {
  if (changeType === 'added') return 'success'
  if (changeType === 'updated') return 'warning'
  if (changeType === 'missing') return 'danger'
  return 'info'
}

const handleApply = () => {
  if (!props.proposal || props.applying) return
  const upserts: CharacterMergeDecisionItem[] = []
  const archiveIds: number[] = []
  for (const item of editableItems.value) {
    if ((item.change_type === 'added' || item.change_type === 'updated') && item.selected) {
      if (!item.draft.name.trim() || !item.draft.appearance.trim()) {
        continue
      }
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

const handleDiscard = () => {
  if (!props.proposal || props.discarding) return
  emit('discard', props.proposal.id)
}
</script>

<template>
  <el-drawer
    v-model="visible"
    :title="t('outline.extraction.drawerTitle')"
    size="min(780px, 95vw)"
    append-to-body
  >
    <div v-if="proposal" class="diff-drawer">
      <div class="diff-drawer__summary">
        <el-tag type="success" effect="plain">
          {{ t('outline.extraction.summary.added', { count: counts.added }) }}
        </el-tag>
        <el-tag type="warning" effect="plain">
          {{ t('outline.extraction.summary.updated', { count: counts.updated }) }}
        </el-tag>
        <el-tag type="info" effect="plain">
          {{ t('outline.extraction.summary.unchanged', { count: counts.unchanged }) }}
        </el-tag>
        <el-tag v-if="counts.missing > 0" type="danger" effect="plain">
          {{ t('outline.extraction.summary.missing', { count: counts.missing }) }}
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
          class="diff-card"
          :class="`diff-card--${item.change_type}`"
        >
          <header class="diff-card__header">
            <div class="diff-card__title-group">
              <el-checkbox
                v-if="item.change_type === 'added' || item.change_type === 'updated'"
                v-model="item.selected"
              >
                <strong>{{ item.draft.name || item.draft.character_key }}</strong>
              </el-checkbox>
              <strong v-else>{{ item.current?.name || item.draft.character_key }}</strong>
              <span class="diff-card__key tabular">{{ item.draft.character_key }}</span>
              <el-tag :type="tagType(item.change_type)" effect="plain" size="small">
                {{ t(`outline.extraction.changeTypes.${item.change_type}`) }}
              </el-tag>
            </div>

            <div v-if="item.change_type === 'updated'" class="diff-card__quick-actions">
              <el-button size="small" text @click="useCurrentValues(item)">
                {{ t('outline.extraction.keepCurrent') }}
              </el-button>
              <el-button size="small" text type="primary" @click="useExtractedValues(item)">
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
          </header>

          <p v-if="item.change_type === 'missing'" class="diff-card__note">
            {{ t('outline.extraction.missingHint') }}
          </p>
          <p v-else-if="item.change_type === 'unchanged'" class="diff-card__note">
            {{ t('outline.extraction.unchangedHint') }}
          </p>

          <template v-else>
            <div v-if="item.changed_fields.length > 0" class="diff-table">
              <div v-for="diff in item.changed_fields" :key="diff.field" class="diff-table__row">
                <span class="diff-table__field">{{ fieldLabel(diff.field) }}</span>
                <div class="diff-table__old">{{ diff.current || '—' }}</div>
                <div class="diff-table__new">{{ diff.extracted || '—' }}</div>
              </div>
            </div>

            <div v-if="item.selected" class="diff-editor">
              <div class="diff-editor__grid">
                <label class="diff-editor__field">
                  <span>{{ t('outline.characters.name') }}</span>
                  <el-input v-model="item.draft.name" size="small" />
                </label>
                <label class="diff-editor__field">
                  <span>{{ t('outline.characters.role') }}</span>
                  <el-input v-model="item.draft.role" size="small" />
                </label>
              </div>
              <label class="diff-editor__field">
                <span>{{ t('outline.characters.appearance') }}</span>
                <el-input v-model="item.draft.appearance" type="textarea" :rows="2" size="small" />
              </label>
              <label class="diff-editor__field">
                <span>{{ t('outline.characters.background') }}</span>
                <el-input v-model="item.draft.background" type="textarea" :rows="2" size="small" />
              </label>
              <div class="diff-editor__grid">
                <label class="diff-editor__field">
                  <span>{{ t('outline.characters.defaultHairstyle') }}</span>
                  <el-input v-model="item.draft.default_hairstyle" size="small" />
                </label>
                <label class="diff-editor__field">
                  <span>{{ t('outline.characters.defaultClothing') }}</span>
                  <el-input v-model="item.draft.default_clothing" size="small" />
                </label>
                <label class="diff-editor__field">
                  <span>{{ t('outline.characters.defaultAccessories') }}</span>
                  <el-input v-model="item.draft.default_accessories" size="small" />
                </label>
                <label class="diff-editor__field">
                  <span>{{ t('outline.characters.defaultColorPalette') }}</span>
                  <el-input v-model="item.draft.default_color_palette" size="small" />
                </label>
              </div>
              <label class="diff-editor__field">
                <span>{{ t('visualSettings.details.negativeConstraints') }}</span>
                <el-input v-model="item.draft.negative_constraints" size="small" />
              </label>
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
          <span class="diff-drawer__selection-hint">
            {{
              t('outline.extraction.applyHint', {
                upserts: selectedUpsertCount,
                archives: selectedArchiveCount,
              })
            }}
          </span>
          <el-button
            type="primary"
            :icon="Check"
            :loading="applying"
            :disabled="discarding"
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
  border-color: var(--el-color-success-light-5);
}

.diff-card--updated {
  border-color: var(--el-color-warning-light-5);
}

.diff-card--missing {
  border-color: var(--el-color-danger-light-5);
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

.diff-table {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px;
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
  font-size: 12px;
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
}

.diff-table__old {
  padding: 4px 6px;
  border-radius: var(--radius-sm);
  background: rgba(239, 68, 68, 0.08);
  color: var(--c-ink-secondary);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.diff-table__new {
  padding: 4px 6px;
  border-radius: var(--radius-sm);
  background: rgba(34, 197, 94, 0.1);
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
}

.diff-drawer__footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}

.diff-drawer__footer-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.diff-drawer__selection-hint {
  color: var(--c-ink-muted);
  font-size: 12px;
}
</style>
