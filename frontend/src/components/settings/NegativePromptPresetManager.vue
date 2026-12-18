<script setup lang="ts">
import { Delete, Plus } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { apiErrorMessage } from '@/api/errors'
import {
  createImageSpecPreset,
  deleteImageSpecPreset,
  listImageSpecPresets,
  updateImageSpecPreset,
  type ImageSpecPreset,
} from '@/api/imageSpecs'
import InfoTip from '@/components/workspace/InfoTip.vue'

const emit = defineEmits<{
  'dirty-change': [dirty: boolean]
}>()

const { t } = useI18n()

const loading = ref(false)
const saving = ref(false)
const presets = ref<ImageSpecPreset[]>([])
const selectedId = ref<number | null>(null)
const isCreating = ref(false)
const validationAttempted = ref(false)

const form = reactive({
  name: '',
  description: '',
  tag_content: '',
  natural_language_content: '',
  is_default: false,
})

const savedSnapshot = ref('')

const serializeForm = () =>
  JSON.stringify({
    name: form.name,
    description: form.description,
    tag_content: form.tag_content,
    natural_language_content: form.natural_language_content,
    is_default: form.is_default,
  })

const selectedPreset = computed(
  () => presets.value.find((item) => item.id === selectedId.value) ?? null,
)

const hasContent = computed(
  () =>
    form.tag_content.trim().length > 0 || form.natural_language_content.trim().length > 0,
)

const canSave = computed(
  () => form.name.trim().length > 0 && hasContent.value && !saving.value,
)

const dirty = computed(
  () =>
    (isCreating.value || selectedPreset.value !== null) &&
    serializeForm() !== savedSnapshot.value,
)

const nameError = computed(() =>
  validationAttempted.value && form.name.trim().length === 0
    ? t('negativePresets.nameRequired')
    : '',
)

const contentError = computed(() =>
  (validationAttempted.value || dirty.value) && !hasContent.value
    ? t('negativePresets.contentRequired')
    : '',
)

const fillForm = (preset: ImageSpecPreset) => {
  form.name = preset.name
  form.description = preset.description ?? ''
  form.tag_content = preset.tag_content ?? ''
  form.natural_language_content = preset.natural_language_content ?? ''
  form.is_default = preset.is_default
  savedSnapshot.value = serializeForm()
}

const resetForm = () => {
  form.name = ''
  form.description = ''
  form.tag_content = ''
  form.natural_language_content = ''
  form.is_default = presets.value.length === 0
  savedSnapshot.value = serializeForm()
}

const confirmDiscardIfDirty = async (): Promise<boolean> => {
  if (!dirty.value) return true
  try {
    await ElMessageBox.confirm(
      t('unsavedGuard.message'),
      t('unsavedGuard.title'),
      {
        type: 'warning',
        confirmButtonText: t('unsavedGuard.confirm'),
        cancelButtonText: t('unsavedGuard.cancel'),
        distinguishCancelAndClose: true,
      },
    )
    return true
  } catch {
    return false
  }
}

const applySelectPreset = (preset: ImageSpecPreset) => {
  isCreating.value = false
  selectedId.value = preset.id
  validationAttempted.value = false
  fillForm(preset)
}

const applyStartCreate = () => {
  isCreating.value = true
  selectedId.value = null
  validationAttempted.value = false
  resetForm()
}

const selectPreset = async (preset: ImageSpecPreset): Promise<boolean> => {
  if (!isCreating.value && selectedId.value === preset.id) return true
  if (!(await confirmDiscardIfDirty())) return false
  applySelectPreset(preset)
  return true
}

const startCreate = async (): Promise<boolean> => {
  if (isCreating.value) return true
  if (!(await confirmDiscardIfDirty())) return false
  applyStartCreate()
  return true
}

const load = async () => {
  loading.value = true
  try {
    const items = await listImageSpecPresets('negative_prompt')
    presets.value = items
    if (selectedId.value !== null) {
      const existing = items.find((item) => item.id === selectedId.value)
      if (existing) {
        validationAttempted.value = false
        fillForm(existing)
        return
      }
    }
    const defaultItem = items.find((item) => item.is_default) ?? items[0] ?? null
    if (defaultItem) {
      applySelectPreset(defaultItem)
    } else {
      applyStartCreate()
    }
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('negativePresets.loadFailed')))
  } finally {
    loading.value = false
  }
}

const save = async (): Promise<boolean> => {
  validationAttempted.value = true
  if (!canSave.value) return false
  saving.value = true
  try {
    const payload = {
      name: form.name.trim(),
      kind: 'negative_prompt' as const,
      content: '',
      description: form.description.trim() || null,
      tag_content: form.tag_content.trim(),
      natural_language_content: form.natural_language_content.trim(),
      is_default: form.is_default,
    }
    const saved =
      isCreating.value || !selectedPreset.value
        ? await createImageSpecPreset(payload)
        : await updateImageSpecPreset(selectedPreset.value.id, payload)
    ElMessage.success(t('negativePresets.saved'))
    selectedId.value = saved.id
    isCreating.value = false
    validationAttempted.value = false
    await load()
    return true
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('negativePresets.saveFailed')))
    return false
  } finally {
    saving.value = false
  }
}

const removePreset = async (preset: ImageSpecPreset) => {
  if (saving.value) return
  try {
    await ElMessageBox.confirm(
      t('negativePresets.deleteConfirm', { name: preset.name }),
      t('negativePresets.deleteTitle'),
      {
        type: 'warning',
        confirmButtonText: t('projects.delete'),
        cancelButtonText: t('projects.cancel'),
      },
    )
  } catch {
    return
  }
  saving.value = true
  try {
    await deleteImageSpecPreset(preset.id)
    ElMessage.success(t('negativePresets.deleted'))
    if (selectedId.value === preset.id) {
      selectedId.value = null
    }
    await load()
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('negativePresets.deleteFailed')))
  } finally {
    saving.value = false
  }
}

const discard = () => {
  validationAttempted.value = false
  if (selectedPreset.value) {
    isCreating.value = false
    fillForm(selectedPreset.value)
  } else {
    resetForm()
  }
}

watch(
  dirty,
  (next) => emit('dirty-change', next),
  { immediate: true },
)

onMounted(() => {
  void load()
})

onBeforeUnmount(() => {
  emit('dirty-change', false)
})

defineExpose({
  isDirty: dirty,
  discard,
  reload: load,
})
</script>

<template>
  <section
    v-loading="loading"
    class="sheet negative-presets"
    data-testid="negative-prompt-preset-manager"
  >
    <header class="negative-presets__header">
      <div class="title-with-info">
        <h2>{{ t('negativePresets.title') }}</h2>
        <InfoTip :content="t('negativePresets.description')" :label="t('negativePresets.title')" />
        <span v-if="presets.length > 0" class="count-pill tabular">
          {{ presets.length }}
        </span>
      </div>
      <div class="negative-presets__actions">
        <el-button size="small" :icon="Plus" @click="startCreate">
          {{ t('negativePresets.createButton') }}
        </el-button>
      </div>
    </header>

    <div class="negative-presets__body">
      <aside class="negative-presets__list">
        <el-empty
          v-if="presets.length === 0 && !loading"
          :description="t('negativePresets.empty')"
          :image-size="56"
        />
        <button
          v-for="item in presets"
          :key="item.id"
          type="button"
          class="negative-presets__item"
          :class="{ 'is-selected': !isCreating && selectedId === item.id }"
          :aria-pressed="!isCreating && selectedId === item.id"
          :aria-current="!isCreating && selectedId === item.id ? 'true' : undefined"
          @click="selectPreset(item)"
        >
          <span class="negative-presets__item-head">
            <strong class="negative-presets__item-name" :title="item.name">{{ item.name }}</strong>
            <el-tag
              v-if="item.is_default"
              size="small"
              type="success"
              effect="plain"
              class="negative-presets__item-badge"
            >
              {{ t('negativePresets.defaultBadge') }}
            </el-tag>
          </span>
          <span class="negative-presets__item-meta">
            <span v-if="item.tag_content">{{ t('negativePresets.tagReady') }}</span>
            <span v-if="item.natural_language_content">{{ t('negativePresets.nlReady') }}</span>
          </span>
        </button>
      </aside>

      <el-form label-position="top" class="negative-presets__editor" @submit.prevent="save">
        <div class="negative-presets__editor-top">
          <el-form-item
            :label="t('negativePresets.name')"
            :error="nameError"
            required
            class="negative-presets__name"
          >
            <el-input
              v-model="form.name"
              maxlength="255"
              :placeholder="t('negativePresets.namePlaceholder')"
            />
          </el-form-item>
          <el-form-item :label="t('negativePresets.defaultLabel')">
            <el-switch v-model="form.is_default" />
          </el-form-item>
        </div>

        <el-form-item :label="t('negativePresets.descriptionField')">
          <el-input
            v-model="form.description"
            maxlength="500"
            :placeholder="t('negativePresets.descriptionPlaceholder')"
          />
        </el-form-item>

        <el-form-item :label="t('negativePresets.tagContent')">
          <el-input
            v-model="form.tag_content"
            type="textarea"
            :rows="3"
            :spellcheck="false"
            :placeholder="t('negativePresets.tagPlaceholder')"
          />
        </el-form-item>

        <el-form-item :label="t('negativePresets.naturalLanguageContent')">
          <el-input
            v-model="form.natural_language_content"
            type="textarea"
            :rows="3"
            :placeholder="t('negativePresets.nlPlaceholder')"
          />
        </el-form-item>

        <p v-if="contentError" role="alert" class="negative-presets__error">
          {{ contentError }}
        </p>
        <p v-else class="negative-presets__hint">{{ t('negativePresets.atLeastOneHint') }}</p>

        <div class="negative-presets__editor-actions">
          <div class="negative-presets__editor-left">
            <el-button
              v-if="selectedPreset"
              size="small"
              text
              type="danger"
              :icon="Delete"
              :disabled="saving"
              @click="removePreset(selectedPreset)"
            >
              {{ t('projects.delete') }}
            </el-button>
          </div>
          <div class="negative-presets__editor-right">
            <el-button size="small" :disabled="!dirty || saving" @click="discard">
              {{ t('projects.cancel') }}
            </el-button>
            <el-button
              size="small"
              type="primary"
              :loading="saving"
              :disabled="saving || (!isCreating && !dirty)"
              @click="save"
            >
              {{ t('projects.save') }}
            </el-button>
          </div>
        </div>
      </el-form>
    </div>
  </section>
</template>

<style scoped>
.negative-presets {
  container-type: inline-size;
  min-width: 0;
  overflow: hidden;
}

.negative-presets__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  padding: 16px 24px;
  border-bottom: 1px solid var(--c-border);
}

.negative-presets__header h2 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.negative-presets__body {
  display: grid;
  grid-template-columns: 248px minmax(0, 1fr);
}

.negative-presets__list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  padding: 14px 12px;
  background: var(--c-surface-subtle);
  border-right: 1px solid var(--c-border);
}

.negative-presets__item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  min-width: 0;
  padding: 10px 12px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  text-align: left;
  cursor: pointer;
  color: var(--c-ink-primary);
}

.negative-presets__item:hover {
  background: var(--c-surface-hover);
}

.negative-presets__item.is-selected {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
}

.negative-presets__item-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
  font-size: 13px;
}

.negative-presets__item-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.negative-presets__item-badge {
  flex-shrink: 0;
}

.negative-presets__item-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 8px;
  font-size: 11px;
  color: var(--c-ink-muted);
}

.negative-presets__editor {
  min-width: 0;
  padding: 18px 24px;
}

.negative-presets__editor-top {
  display: flex;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 16px;
}

.negative-presets__name {
  flex: 1 1 220px;
  min-width: 0;
}

.negative-presets__hint {
  margin: -6px 0 14px;
  color: var(--c-ink-muted);
  font-size: 12px;
}

.negative-presets__error {
  margin: -6px 0 14px;
  color: var(--c-job-failed-fg);
  font-size: 12px;
  font-weight: 500;
}

.negative-presets__editor-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  padding-top: 8px;
  border-top: 1px solid var(--c-border);
}

.negative-presets__editor-left,
.negative-presets__editor-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

@container (max-width: 920px) {
  .negative-presets__body {
    grid-template-columns: minmax(0, 1fr);
  }

  .negative-presets__list {
    border-right: 0;
    border-bottom: 1px solid var(--c-border);
  }
}
</style>
