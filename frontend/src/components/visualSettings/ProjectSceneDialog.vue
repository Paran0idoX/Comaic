<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type { ProjectScene, ProjectSceneCreatePayload } from '@/api/visualSettings'
import {
  formatArrayText,
  parseJsonArray,
  parseJsonObject,
  splitCommaValues,
} from '@/components/visualSettings/visualSettingsUi'
import InfoTip from '@/components/workspace/InfoTip.vue'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'

export type ProjectSceneFormPayload = Required<
  Pick<
    ProjectSceneCreatePayload,
    | 'name'
    | 'location_type'
    | 'environment_details'
    | 'color_palette'
    | 'landmarks'
    | 'spatial_relations'
    | 'camera_presets'
  >
>

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    scene?: ProjectScene | null
    saving?: boolean
  }>(),
  {
    scene: null,
    saving: false,
  },
)

const emit = defineEmits<{
  'update:modelValue': [visible: boolean]
  submit: [payload: ProjectSceneFormPayload]
}>()

const { t } = useI18n()

const form = reactive({
  name: '',
  location_type: '',
  environment_details: '',
  color_palette: '',
  landmarks: '',
  spatial_relations: '{}',
  camera_presets: '[]',
})

const advancedPanels = ref<string[]>([])
const initialSnapshot = ref('')

const snapshotForm = () =>
  JSON.stringify({
    name: form.name,
    location_type: form.location_type,
    environment_details: form.environment_details,
    color_palette: form.color_palette,
    landmarks: form.landmarks,
    spatial_relations: form.spatial_relations,
    camera_presets: form.camera_presets,
  })

const resetFromScene = (scene: ProjectScene | null | undefined) => {
  form.name = scene?.name ?? ''
  form.location_type = scene?.location_type ?? ''
  form.environment_details = scene?.environment_details ?? ''
  form.color_palette = scene?.color_palette ?? ''
  form.landmarks = scene ? formatArrayText(scene.landmarks ?? []) : ''
  form.spatial_relations = scene ? JSON.stringify(scene.spatial_relations ?? {}, null, 2) : '{}'
  form.camera_presets = scene ? JSON.stringify(scene.camera_presets ?? [], null, 2) : '[]'
  advancedPanels.value = []
  initialSnapshot.value = snapshotForm()
}

watch(
  () => [props.modelValue, props.scene] as const,
  ([visible, scene]) => {
    if (visible) {
      resetFromScene(scene)
    }
  },
  { immediate: true },
)

const isEditing = computed(() => props.scene !== null && props.scene !== undefined)
const isDirty = computed(() => props.modelValue && snapshotForm() !== initialSnapshot.value)

const unsavedGuard = useUnsavedGuard({ isDirty })

const confirmCloseIfDirty = async (): Promise<boolean> => {
  if (props.saving) return false
  return unsavedGuard.confirmDiscard()
}

const handleBeforeClose = async (done: () => void) => {
  if (await confirmCloseIfDirty()) {
    done()
  }
}

const requestClose = async () => {
  if (await confirmCloseIfDirty()) {
    emit('update:modelValue', false)
  }
}

const handleSubmit = () => {
  if (!form.name.trim() || props.saving) return
  let spatialRelations: Record<string, unknown>
  let cameraPresets: unknown[]
  try {
    spatialRelations = parseJsonObject(
      form.spatial_relations,
      'spatial_relations',
      t('visualSettings.errors.spatialRelationsInvalid'),
    )
    cameraPresets = parseJsonArray(
      form.camera_presets,
      t('visualSettings.errors.cameraPresetsInvalid'),
    )
  } catch (error) {
    if (!advancedPanels.value.includes('advanced')) {
      advancedPanels.value = ['advanced']
    }
    ElMessage.error(error instanceof Error ? error.message : t('visualSettings.errors.invalidJson'))
    return
  }

  emit('submit', {
    name: form.name.trim(),
    location_type: form.location_type.trim(),
    environment_details: form.environment_details.trim(),
    color_palette: form.color_palette.trim(),
    landmarks: splitCommaValues(form.landmarks),
    spatial_relations: spatialRelations,
    camera_presets: cameraPresets,
  })
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    :title="isEditing ? t('visualSettings.scenes.editTitle') : t('visualSettings.scenes.addButton')"
    width="min(640px, 94vw)"
    :close-on-click-modal="!saving"
    :close-on-press-escape="!saving"
    :show-close="!saving"
    :before-close="handleBeforeClose"
    append-to-body
    @update:model-value="emit('update:modelValue', $event)"
  >
    <el-form label-position="top" @submit.prevent="handleSubmit">
      <el-form-item :label="t('visualSettings.scenes.name')" required>
        <el-input v-model="form.name" />
      </el-form-item>
      <el-form-item :label="t('scripts.bindings.attributes.location_type')">
        <el-input v-model="form.location_type" />
      </el-form-item>
      <el-form-item for="" :label="t('scripts.bindings.attributes.environment_details')">
        <template #label>
          <span class="field-with-info">
            {{ t('scripts.bindings.attributes.environment_details') }}
            <InfoTip
              :content="t('referenceLibrary.fixedSceneHelp')"
              :label="t('scripts.bindings.attributes.environment_details')"
            />
          </span>
        </template>
        <el-input
          v-model="form.environment_details"
          type="textarea"
          :rows="3"
          :aria-label="t('scripts.bindings.attributes.environment_details')"
        />
      </el-form-item>
      <el-form-item :label="t('scripts.bindings.attributes.color_palette')">
        <el-input v-model="form.color_palette" />
      </el-form-item>
      <el-form-item :label="t('visualSettings.scenes.landmarks')">
        <el-input v-model="form.landmarks" />
      </el-form-item>

      <el-collapse v-model="advancedPanels" class="scene-dialog__advanced">
        <el-collapse-item name="advanced" :title="t('visualSettings.scenes.advancedTitle')">
          <el-form-item :label="t('visualSettings.spatialRelations')">
            <el-input
              v-model="form.spatial_relations"
              type="textarea"
              :rows="3"
              :spellcheck="false"
              :placeholder="t('visualSettings.scenes.spatialRelationsPlaceholder')"
            />
          </el-form-item>
          <el-form-item :label="t('visualSettings.details.cameraPresets')">
            <el-input
              v-model="form.camera_presets"
              type="textarea"
              :rows="3"
              :spellcheck="false"
              :placeholder="t('visualSettings.scenes.cameraPresetsPlaceholder')"
            />
          </el-form-item>
        </el-collapse-item>
      </el-collapse>
      <button type="submit" class="scene-dialog__hidden-submit" tabindex="-1" aria-hidden="true" />
    </el-form>
    <template #footer>
      <el-button :disabled="saving" @click="requestClose">{{ t('projects.cancel') }}</el-button>
      <el-button
        type="primary"
        :loading="saving"
        :disabled="!form.name.trim()"
        @click="handleSubmit"
      >
        {{ t('projects.save') }}
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.scene-dialog__advanced {
  margin-top: 8px;
}

.scene-dialog__hidden-submit {
  display: none;
}
</style>
