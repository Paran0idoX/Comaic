<script setup lang="ts">
import { computed, reactive, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type { OutlineVersion } from '@/api/outline'
import type { ComicScript, CreateComicScriptPayload, UpdateComicScriptPayload } from '@/api/scripts'

const props = defineProps<{
  visible: boolean
  editingScript: ComicScript | null
  outlineVersions: OutlineVersion[]
  saving: boolean
}>()

const emit = defineEmits<{
  'update:visible': [value: boolean]
  create: [payload: CreateComicScriptPayload]
  update: [scriptId: number, payload: UpdateComicScriptPayload]
  goOutline: []
}>()

const { t } = useI18n()

const dialogVisible = computed({
  get: () => props.visible,
  set: (value: boolean) => emit('update:visible', value),
})

const isEdit = computed(() => props.editingScript !== null)
const confirmedVersions = computed(() =>
  props.outlineVersions.filter((item) => Boolean(item.confirmed_at)),
)

const form = reactive({
  title: '',
  total_pages: 12,
  outline_version_id: null as number | null,
  user_requirement: '',
})

watch(
  () => [props.visible, props.editingScript] as const,
  ([open, script]) => {
    if (!open) return
    if (script) {
      form.title = script.title
      form.total_pages = script.total_pages
      form.outline_version_id = script.outline_version_id
      form.user_requirement = script.user_requirement ?? ''
    } else {
      const latestConfirmed = confirmedVersions.value[0] ?? null
      form.title = ''
      form.total_pages = 12
      form.outline_version_id = latestConfirmed?.version_id ?? null
      form.user_requirement = ''
    }
  },
  { immediate: true },
)

const canSubmit = computed(() => {
  if (props.saving || form.total_pages < 1 || form.total_pages > 500) return false
  if (isEdit.value) return form.title.trim().length > 0
  return confirmedVersions.value.length > 0
})

const submit = () => {
  if (!canSubmit.value) return
  if (props.editingScript) {
    emit('update', props.editingScript.id, {
      title: form.title.trim(),
      total_pages: form.total_pages,
      user_requirement: form.user_requirement.trim() || null,
    })
  } else {
    emit('create', {
      title: form.title.trim() || undefined,
      total_pages: form.total_pages,
      outline_version_id: form.outline_version_id,
      user_requirement: form.user_requirement.trim() || null,
    })
  }
}
</script>

<template>
  <el-dialog
    v-model="dialogVisible"
    :title="isEdit ? t('scripts.dialog.editTitle') : t('scripts.dialog.createTitle')"
    width="min(520px, calc(100vw - 32px))"
    append-to-body
  >
    <el-alert
      v-if="!isEdit && confirmedVersions.length === 0"
      type="warning"
      :closable="false"
      show-icon
      :title="t('backendErrors.outline.version_not_confirmed')"
      style="margin-bottom: 14px"
    >
      <template #default>
        <el-button link type="primary" size="small" @click="emit('goOutline')">
          {{ t('scripts.needsOutline.action') }}
        </el-button>
      </template>
    </el-alert>

    <el-form label-position="top" @submit.prevent="submit">
      <el-form-item :label="t('scripts.dialog.titleLabel')" :required="isEdit">
        <el-input
          v-model="form.title"
          maxlength="255"
          :placeholder="t('scripts.dialog.titlePlaceholder')"
        />
      </el-form-item>

      <el-form-item v-if="!isEdit && confirmedVersions.length > 0" :label="t('scripts.config.outlineVersion')">
        <el-select v-model="form.outline_version_id" style="width: 100%">
          <el-option
            v-for="ver in confirmedVersions"
            :key="ver.version_id"
            :value="ver.version_id"
            :label="`v${ver.version_no}`"
          />
        </el-select>
      </el-form-item>

      <el-form-item :label="t('scripts.config.totalPages')" required>
        <el-input-number v-model="form.total_pages" :min="1" :max="500" class="tabular" />
      </el-form-item>

      <el-form-item :label="t('scripts.config.requirement')">
        <el-input
          v-model="form.user_requirement"
          type="textarea"
          :rows="3"
          :placeholder="t('scripts.config.requirementPlaceholder')"
        />
      </el-form-item>
    </el-form>

    <template #footer>
      <el-button :disabled="saving" @click="dialogVisible = false">
        {{ t('projects.cancel') }}
      </el-button>
      <el-button type="primary" :loading="saving" :disabled="!canSubmit" @click="submit">
        {{ isEdit ? t('projects.save') : t('scripts.actions.createScript') }}
      </el-button>
    </template>
  </el-dialog>
</template>
