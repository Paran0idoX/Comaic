<script setup lang="ts">
import { computed, reactive, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type {
  CreateProjectCharacterPayload,
  ProjectCharacter,
  UpdateProjectCharacterPayload,
} from '@/api/outline'
import type { CharacterVisualType } from '@/api/visualSettings'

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
  negative_constraints: '',
  visual_type: 'stylized_human' as CharacterVisualType,
})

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
  form.negative_constraints = c?.negative_constraints ?? ''
  form.visual_type = c?.visual_type ?? 'stylized_human'
}

watch(
  () => [props.modelValue, props.character] as const,
  ([open]) => {
    if (open) resetForm()
  },
  { immediate: true },
)

const canSubmit = computed(
  () => form.name.trim().length > 0 && form.appearance.trim().length > 0 && !props.saving,
)

const submit = () => {
  if (!canSubmit.value) return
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
      negative_constraints: form.negative_constraints.trim(),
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
      negative_constraints: form.negative_constraints.trim(),
      visual_type: form.visual_type,
    })
  }
}
</script>

<template>
  <el-dialog
    v-model="visible"
    :title="isEdit ? t('outline.characters.editTitle') : t('outline.characters.createTitle')"
    width="min(640px, 94vw)"
    append-to-body
    destroy-on-close
  >
    <el-form label-position="top" class="character-form" @submit.prevent="submit">
      <div class="character-form__row">
        <el-form-item :label="t('outline.characters.name')" required>
          <el-input
            v-model="form.name"
            maxlength="255"
            :placeholder="t('outline.characters.namePlaceholder')"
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
        <el-form-item v-if="!isEdit" :label="t('outline.characters.key')">
          <el-input
            v-model="form.character_key"
            maxlength="120"
            :placeholder="t('outline.characters.keyPlaceholder')"
          />
        </el-form-item>
        <el-form-item :label="t('outline.characters.role')">
          <el-input v-model="form.role" :placeholder="t('outline.characters.rolePlaceholder')" />
        </el-form-item>
      </div>

      <el-form-item :label="t('outline.characters.appearance')" required>
        <el-input
          v-model="form.appearance"
          type="textarea"
          :rows="3"
          :placeholder="t('outline.characters.appearancePlaceholder')"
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

      <el-form-item :label="t('visualSettings.details.negativeConstraints')">
        <el-input
          v-model="form.negative_constraints"
          type="textarea"
          :rows="2"
          :placeholder="t('outline.characters.negativePlaceholder')"
        />
      </el-form-item>
    </el-form>

    <template #footer>
      <el-button :disabled="saving" @click="visible = false">
        {{ t('projects.cancel') }}
      </el-button>
      <el-button type="primary" :loading="saving" :disabled="!canSubmit" @click="submit">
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

@media (max-width: 640px) {
  .character-form__row {
    grid-template-columns: 1fr;
  }
}
</style>
