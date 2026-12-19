<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { RouteLocationRaw } from 'vue-router'

import type { OutlineVersion } from '@/api/outline'
import type { ComicScript, CreateComicScriptPayload, UpdateComicScriptPayload } from '@/api/scripts'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'
import { formatLocalDateTime } from '@/utils/datetime'

const props = withDefaults(
  defineProps<{
    visible: boolean
    editingScript: ComicScript | null
    outlineVersions: OutlineVersion[]
    saving: boolean
    outlineTo?: RouteLocationRaw
  }>(),
  {
    outlineTo: '/outline',
  },
)

const emit = defineEmits<{
  'update:visible': [value: boolean]
  create: [payload: CreateComicScriptPayload]
  update: [scriptId: number, payload: UpdateComicScriptPayload]
}>()

const { locale, t } = useI18n()

const dialogVisible = computed({
  get: () => props.visible,
  set: (value: boolean) => emit('update:visible', value),
})

const isEdit = computed(() => props.editingScript !== null)
const totalPagesLocked = computed(
  () => isEdit.value && props.editingScript !== null && props.editingScript.plan_status !== 'empty',
)
const confirmedVersions = computed(() =>
  props.outlineVersions.filter((item) => Boolean(item.confirmed_at)),
)

// 仅接受大纲中唯一、明确的总页数。范围、多个备选值和章节编号不替用户做决定。
const suggestedPages = (version?: OutlineVersion | null) => {
  if (version?.target_pages) return version.target_pages
  const text = version?.outline || ''
  if (/\d+\s*(?:[-~—–至或到])\s*\d+\s*(页|pages?\b)/i.test(text)) return null
  const values = new Set(
    [...text.matchAll(/(?<![第\d.])(\d{1,3})\s*(?:页(?!码)|pages?\b)/gi)].map((m) => Number(m[1])),
  )
  const n = Array.from(values)[0]
  return values.size === 1 && n && n <= 500 ? n : null
}
const outlineSuggestion = computed(() =>
  suggestedPages(confirmedVersions.value.find((v) => v.version_id === form.outline_version_id)),
)
type ScriptDialogForm = {
  title: string
  total_pages: number
  outline_version_id: number | null
  user_requirement: string
}

const form = reactive<ScriptDialogForm>({
  title: '',
  total_pages: 12,
  outline_version_id: null,
  user_requirement: '',
})

const baseline = ref<ScriptDialogForm>({
  title: '',
  total_pages: 12,
  outline_version_id: null,
  user_requirement: '',
})

const attemptedSubmit = ref(false)
const touched = reactive({
  title: false,
  total_pages: false,
})

const syncBaseline = () => {
  baseline.value = {
    title: form.title,
    total_pages: form.total_pages,
    outline_version_id: form.outline_version_id,
    user_requirement: form.user_requirement,
  }
  attemptedSubmit.value = false
  touched.title = false
  touched.total_pages = false
}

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
      form.total_pages = suggestedPages(latestConfirmed) ?? 12
      form.outline_version_id = latestConfirmed?.version_id ?? null
      form.user_requirement = ''
    }
    syncBaseline()
  },
  { immediate: true },
)

const useSuggestedPages = () => {
  if (!touched.total_pages && form.total_pages === baseline.value.total_pages) {
    form.total_pages = outlineSuggestion.value ?? 12
    baseline.value.total_pages = form.total_pages
  }
}
const isDirty = computed(
  () =>
    props.visible &&
    (form.title !== baseline.value.title ||
      form.total_pages !== baseline.value.total_pages ||
      form.outline_version_id !== baseline.value.outline_version_id ||
      form.user_requirement !== baseline.value.user_requirement),
)

const unsavedGuard = useUnsavedGuard({
  isDirty,
  enableRouteGuard: false,
  title: () => t('scripts.dialog.discardTitle'),
  message: () => t('scripts.dialog.discardMessage'),
  confirmLabel: () => t('scripts.editor.discardConfirm'),
  cancelLabel: () => t('scripts.editor.discardCancel'),
})

const titleError = computed(() =>
  isEdit.value && (attemptedSubmit.value || touched.title) && !form.title.trim()
    ? t('scripts.dialog.titleRequired')
    : '',
)

const totalPagesError = computed(() =>
  !totalPagesLocked.value &&
  (attemptedSubmit.value || touched.total_pages) &&
  (!Number.isInteger(form.total_pages) || form.total_pages < 1 || form.total_pages > 500)
    ? t('scripts.dialog.totalPagesRequired')
    : '',
)

const canSubmit = computed(() => {
  if (props.saving) return false
  if (
    !totalPagesLocked.value &&
    (!Number.isInteger(form.total_pages) || form.total_pages < 1 || form.total_pages > 500)
  ) {
    return false
  }
  if (isEdit.value) return form.title.trim().length > 0
  return confirmedVersions.value.length > 0
})

const formatOutlineOptionLabel = (ver: OutlineVersion): string => {
  const statusLabel = ver.confirmed_at
    ? t('scripts.config.outlineConfirmed')
    : t('scripts.config.outlineUnconfirmed')
  const sourceLabel =
    ver.source === 'manual'
      ? t('scripts.config.outlineSourceManual')
      : t('scripts.config.outlineSourceAi')
  const timeLabel = formatLocalDateTime(
    ver.confirmed_at || ver.updated_at || ver.created_at,
    locale.value,
    {
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    },
  )
  return `v${ver.version_no} · ${statusLabel} · ${sourceLabel} · ${timeLabel}`
}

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

const submit = () => {
  attemptedSubmit.value = true
  if (!canSubmit.value) return
  if (props.editingScript) {
    const payload: UpdateComicScriptPayload = {
      title: form.title.trim(),
      user_requirement: form.user_requirement.trim() || null,
    }
    if (!totalPagesLocked.value) {
      payload.total_pages = form.total_pages
    }
    emit('update', props.editingScript.id, payload)
  } else {
    emit('create', {
      title: form.title.trim() || undefined,
      total_pages: form.total_pages,
      outline_version_id: form.outline_version_id,
      user_requirement: form.user_requirement.trim() || null,
    })
  }
}

defineExpose({
  form,
  isDirty,
  totalPagesLocked,
  titleError,
  totalPagesError,
  formatOutlineOptionLabel,
  requestClose,
  submit,
})
</script>

<template>
  <el-dialog
    v-model="dialogVisible"
    :title="isEdit ? t('scripts.dialog.editTitle') : t('scripts.dialog.createTitle')"
    width="min(520px, calc(100vw - 32px))"
    :before-close="handleBeforeClose"
    append-to-body
  >
    <el-alert
      v-if="!isEdit && confirmedVersions.length === 0"
      type="warning"
      role="alert"
      :closable="false"
      show-icon
      :title="t('backendErrors.outline.version_not_confirmed')"
      class="script-create-dialog__alert"
    >
      <template #default>
        <RouterLink
          :to="outlineTo"
          class="script-create-dialog__outline-link"
          @click="dialogVisible = false"
        >
          {{ t('scripts.needsOutline.action') }}
        </RouterLink>
      </template>
    </el-alert>

    <el-form label-position="top" @submit.prevent="submit">
      <el-form-item :label="t('scripts.dialog.titleLabel')" :required="isEdit" :error="titleError">
        <el-input
          v-model="form.title"
          maxlength="255"
          :placeholder="t('scripts.dialog.titlePlaceholder')"
          @blur="touched.title = true"
        />
      </el-form-item>

      <el-form-item
        v-if="!isEdit && confirmedVersions.length > 0"
        :label="t('scripts.config.outlineVersion')"
      >
        <el-select
          v-model="form.outline_version_id"
          @change="useSuggestedPages"
          :aria-label="t('scripts.config.outlineVersion')"
          style="width: 100%"
        >
          <el-option
            v-for="ver in confirmedVersions"
            :key="ver.version_id"
            :value="ver.version_id"
            :label="formatOutlineOptionLabel(ver)"
          />
        </el-select>
      </el-form-item>

      <el-form-item :label="t('scripts.config.totalPages')" required :error="totalPagesError">
        <div class="script-create-dialog__pages-wrap">
          <el-input-number
            v-model="form.total_pages"
            :min="1"
            :max="500"
            :disabled="totalPagesLocked"
            :aria-label="t('scripts.config.totalPages')"
            class="tabular"
            @blur="touched.total_pages = true"
          />
          <small
            v-if="!isEdit && outlineSuggestion && form.total_pages === outlineSuggestion"
            class="muted"
          >
            {{ t('workbench.plannedPages', { n: outlineSuggestion }) }}
          </small>
          <p v-if="totalPagesLocked" class="script-create-dialog__field-hint">
            {{ t('scripts.dialog.totalPagesLockedHint') }}
          </p>
        </div>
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
      <el-button :disabled="saving" @click="requestClose">
        {{ t('projects.cancel') }}
      </el-button>
      <el-button
        type="primary"
        :loading="saving"
        :disabled="saving || (!isEdit && confirmedVersions.length === 0)"
        @click="submit"
      >
        {{ isEdit ? t('projects.save') : t('scripts.actions.createScript') }}
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.script-create-dialog__alert {
  margin-bottom: 14px;
}

.script-create-dialog__outline-link {
  display: inline-flex;
  align-items: center;
  margin-top: 4px;
  color: var(--c-accent-text);
  font-size: 13px;
  font-weight: 500;
  text-decoration: none;
}

.script-create-dialog__outline-link:hover {
  text-decoration: underline;
}

.script-create-dialog__pages-wrap {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  width: 100%;
}

.script-create-dialog__field-hint {
  margin: 0;
  font-size: 12px;
  line-height: 1.45;
  color: var(--c-ink-muted);
}
</style>
