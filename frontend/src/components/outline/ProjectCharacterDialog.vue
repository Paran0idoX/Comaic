<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type {
  CreateProjectCharacterPayload,
  ProjectCharacter,
  UpdateProjectCharacterPayload,
} from '@/api/outline'
import type { CharacterVisualType } from '@/api/visualSettings'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'

type FocusableInput = {
  focus?: () => void
}

const props = defineProps<{
  modelValue: boolean
  character: ProjectCharacter | null
  saving: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  create: [payload: CreateProjectCharacterPayload]
  update: [characterId: number, payload: UpdateProjectCharacterPayload]
}>()

const { t } = useI18n()

const visible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

const isEdit = computed(() => props.character !== null)
const nameInputRef = ref<FocusableInput | null>(null)
const appearanceInputRef = ref<FocusableInput | null>(null)
const submitAttempted = ref(false)
const touched = reactive({
  name: false,
  appearance: false,
})

const form = reactive({
  character_key: '',
  name: '',
  role: '',
  background: '',
  appearance: '',
  default_hairstyle: '',
  default_clothing: '',
  default_accessories: '',
  default_color_palette: '',
  visual_type: 'stylized_human' as CharacterVisualType,
})

const serializeForm = () =>
  JSON.stringify({
    character_key: form.character_key,
    name: form.name,
    role: form.role,
    background: form.background,
    appearance: form.appearance,
    default_hairstyle: form.default_hairstyle,
    default_clothing: form.default_clothing,
    default_accessories: form.default_accessories,
    default_color_palette: form.default_color_palette,
    visual_type: form.visual_type,
  })

const initialFormJson = ref('')

const resetForm = () => {
  const c = props.character
  form.character_key = c?.character_key ?? ''
  form.name = c?.name ?? ''
  form.role = c?.role ?? ''
  form.background = c?.background ?? ''
  form.appearance = c?.appearance ?? ''
  form.default_hairstyle = c?.default_hairstyle ?? ''
  form.default_clothing = c?.default_clothing ?? ''
  form.default_accessories = c?.default_accessories ?? ''
  form.default_color_palette = c?.default_color_palette ?? ''
  form.visual_type = c?.visual_type ?? 'stylized_human'
  submitAttempted.value = false
  touched.name = false
  touched.appearance = false
  initialFormJson.value = serializeForm()
}

watch(
  () => [props.modelValue, props.character] as const,
  ([open]) => {
    if (open) resetForm()
  },
  { immediate: true },
)

const isDirty = computed(() => props.modelValue && serializeForm() !== initialFormJson.value)

const unsavedGuard = useUnsavedGuard({
  isDirty,
  enableRouteGuard: false,
  title: () => t('outline.characters.unsavedTitle'),
  message: () => t('outline.characters.unsavedMessage'),
  confirmLabel: () => t('outline.characters.unsavedConfirm'),
  cancelLabel: () => t('outline.characters.unsavedCancel'),
})

const handleBeforeClose = async (done: () => void) => {
  if (props.saving) return
  if (!isDirty.value) {
    done()
    return
  }
  const confirmed = await unsavedGuard.confirmDiscard()
  if (confirmed) {
    done()
  }
}

const requestClose = () => {
  void handleBeforeClose(() => {
    visible.value = false
  })
}

const nameError = computed(() =>
  (submitAttempted.value || touched.name) && !form.name.trim()
    ? t('outline.characters.nameRequired')
    : '',
)

const appearanceError = computed(() =>
  (submitAttempted.value || touched.appearance) && !form.appearance.trim()
    ? t('outline.characters.appearanceRequired')
    : '',
)

const canSubmit = computed(
  () => form.name.trim().length > 0 && form.appearance.trim().length > 0 && !props.saving,
)

const submit = () => {
  if (props.saving) return
  submitAttempted.value = true
  if (!form.name.trim()) {
    nameInputRef.value?.focus?.()
    return
  }
  if (!form.appearance.trim()) {
    appearanceInputRef.value?.focus?.()
    return
  }
  if (props.character) {
    emit('update', props.character.id, {
      name: form.name.trim(),
      role: form.role.trim(),
      background: form.background.trim(),
      appearance: form.appearance.trim(),
      default_hairstyle: form.default_hairstyle.trim(),
      default_clothing: form.default_clothing.trim(),
      default_accessories: form.default_accessories.trim(),
      default_color_palette: form.default_color_palette.trim(),
      visual_type: form.visual_type,
    })
  } else {
    emit('create', {
      character_key: form.character_key.trim() || undefined,
      name: form.name.trim(),
      role: form.role.trim(),
      background: form.background.trim(),
      appearance: form.appearance.trim(),
      default_hairstyle: form.default_hairstyle.trim(),
      default_clothing: form.default_clothing.trim(),
      default_accessories: form.default_accessories.trim(),
      default_color_palette: form.default_color_palette.trim(),
      visual_type: form.visual_type,
    })
  }
}

defineExpose({
  isDirty,
  canSubmit,
  nameError,
  appearanceError,
  handleBeforeClose,
  requestClose,
  submit,
})
</script>

<template>
  <el-dialog
    v-model="visible"
    :title="isEdit ? t('outline.characters.editTitle') : t('outline.characters.createTitle')"
    width="min(640px, 94vw)"
    :before-close="handleBeforeClose"
    append-to-body
    destroy-on-close
  >
    <el-form label-position="top" class="character-form" @submit.prevent="submit">
      <div class="character-form__row">
        <el-form-item :label="t('outline.characters.name')" :error="nameError" required>
          <el-input
            ref="nameInputRef"
            v-model="form.name"
            maxlength="255"
            autocomplete="off"
            :placeholder="t('outline.characters.namePlaceholder')"
            :aria-invalid="nameError ? 'true' : undefined"
            @blur="touched.name = true"
          />
        </el-form-item>
        <el-form-item :label="t('visualSettings.visualType.label')">
          <el-select v-model="form.visual_type" style="width: 100%">
            <el-option
              value="stylized_human"
              :label="t('visualSettings.visualType.stylized_human')"
            />
            <el-option
              value="realistic_human"
              :label="t('visualSettings.visualType.realistic_human')"
            />
            <el-option value="non_human" :label="t('visualSettings.visualType.non_human')" />
          </el-select>
        </el-form-item>
      </div>

      <div class="character-form__row">
        <el-form-item :label="t('outline.characters.key')">
          <el-input
            v-model="form.character_key"
            class="character-form__key-input"
            maxlength="120"
            :disabled="isEdit"
            :readonly="isEdit"
            :spellcheck="false"
            autocomplete="off"
            :placeholder="isEdit ? '' : t('outline.characters.keyPlaceholder')"
          />
          <span v-if="isEdit" class="character-form__field-hint">
            {{ t('outline.characters.keyReadonlyHint') }}
          </span>
        </el-form-item>
        <el-form-item :label="t('outline.characters.role')">
          <el-input v-model="form.role" :placeholder="t('outline.characters.rolePlaceholder')" />
        </el-form-item>
      </div>

      <el-form-item :label="t('outline.characters.appearance')" :error="appearanceError" required>
        <el-input
          ref="appearanceInputRef"
          v-model="form.appearance"
          type="textarea"
          :rows="3"
          :placeholder="t('outline.characters.appearancePlaceholder')"
          :aria-invalid="appearanceError ? 'true' : undefined"
          @blur="touched.appearance = true"
        />
      </el-form-item>

      <el-form-item :label="t('outline.characters.background')">
        <el-input
          v-model="form.background"
          type="textarea"
          :rows="2"
          :placeholder="t('outline.characters.backgroundPlaceholder')"
        />
      </el-form-item>

      <div class="character-form__row">
        <el-form-item :label="t('outline.characters.defaultHairstyle')">
          <el-input v-model="form.default_hairstyle" />
        </el-form-item>
        <el-form-item :label="t('outline.characters.defaultClothing')">
          <el-input v-model="form.default_clothing" />
        </el-form-item>
      </div>

      <div class="character-form__row">
        <el-form-item :label="t('outline.characters.defaultAccessories')">
          <el-input v-model="form.default_accessories" />
        </el-form-item>
        <el-form-item :label="t('outline.characters.defaultColorPalette')">
          <el-input v-model="form.default_color_palette" />
        </el-form-item>
      </div>
    </el-form>

    <template #footer>
      <el-button :disabled="saving" @click="requestClose">
        {{ t('projects.cancel') }}
      </el-button>
      <el-button type="primary" :loading="saving" :disabled="saving" @click="submit">
        {{ t('projects.save') }}
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.character-form__row {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.character-form__key-input :deep(input) {
  font-family: var(--font-mono);
}

.character-form__field-hint {
  display: block;
  margin-top: 4px;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.4;
}

@media (max-width: 640px) {
  .character-form__row {
    grid-template-columns: 1fr;
  }
}
</style>
