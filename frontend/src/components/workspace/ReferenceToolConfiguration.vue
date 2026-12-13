<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import InfoTip from '@/components/workspace/InfoTip.vue'

const props = defineProps<{
  modelValue: string
  provider: string
  flat?: boolean
}>()
const emit = defineEmits<{ 'update:modelValue': [value: string] }>()
const { t } = useI18n()

const value = computed(() => {
  try {
    return JSON.parse(props.modelValue).reference_images ?? {}
  } catch {
    return {}
  }
})

const referenceHelpContent = computed(() =>
  props.provider === 'comfyui'
    ? `${t('toolReference.helpTransport')} ${t('toolReference.helpSlots')}`
    : t('toolReference.helpTransport'),
)

const update = (key: string, next: unknown) => {
  try {
    const payload = JSON.parse(props.modelValue)
    payload.reference_images = {
      max_images: 0,
      label_format: 'image_N',
      requires_canvas: false,
      transport: 'none',
      edit_endpoint_path: '/images/edits',
      image_field_name: 'image[]',
      ...payload.reference_images,
      [key]: next,
    }
    if (payload.reference_images.max_images > 0) {
      payload.features = [...new Set([...(payload.features ?? ['txt2img']), 'reference_image'])]
    }
    emit('update:modelValue', JSON.stringify(payload, null, 2))
  } catch {
    /* 原JSON语法错误留给现有校验提示，不覆盖用户输入。 */
  }
}
</script>

<template>
  <section class="reference-tool reference-tool--flat">
    <div class="title-with-info reference-tool__header">
      <h4 class="reference-tool__title">{{ t('toolReference.title') }}</h4>
      <InfoTip :content="referenceHelpContent" :label="t('toolReference.title')" />
    </div>
    <div class="reference-tool-grid">
      <el-form-item :label="t('toolReference.maxImages')">
        <el-input-number
          class="tabular"
          :model-value="value.max_images ?? 0"
          :min="0"
          :max="100"
          @update:model-value="update('max_images', $event)"
        />
      </el-form-item>
      <el-form-item :label="t('toolReference.labelFormat')">
        <el-select
          :model-value="value.label_format ?? 'image_N'"
          @update:model-value="update('label_format', $event)"
        >
          <el-option label="image N" value="image_N" />
          <el-option label="Picture N" value="picture_N" />
          <el-option label="[N]" value="bracket_N" />
        </el-select>
      </el-form-item>
      <el-form-item :label="t('toolReference.requiresCanvas')">
        <el-switch
          :model-value="value.requires_canvas ?? false"
          @update:model-value="update('requires_canvas', $event)"
        />
      </el-form-item>
      <template v-if="provider === 'openai_images_compatible'">
        <el-form-item :label="t('toolReference.transport')">
          <el-select
            :model-value="value.transport ?? 'none'"
            @update:model-value="update('transport', $event)"
          >
            <el-option :label="t('referenceInputs.empty')" value="none" />
            <el-option label="multipart" value="multipart" />
            <el-option label="JSON data URL" value="json_data_url" />
          </el-select>
        </el-form-item>
        <el-form-item :label="t('toolReference.editEndpoint')">
          <el-input
            :model-value="value.edit_endpoint_path ?? '/images/edits'"
            :spellcheck="false"
            @update:model-value="update('edit_endpoint_path', $event)"
          />
        </el-form-item>
        <el-form-item :label="t('toolReference.imageField')">
          <el-input
            :model-value="value.image_field_name ?? 'image[]'"
            :spellcheck="false"
            @update:model-value="update('image_field_name', $event)"
          />
        </el-form-item>
      </template>
    </div>
  </section>
</template>

<style scoped>
.reference-tool {
  margin: 16px 0;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
}

.reference-tool--flat {
  margin: 0 0 18px;
  padding: 0 0 14px;
  border: 0;
  border-bottom: 1px solid var(--c-border);
  border-radius: 0;
}

.reference-tool__header {
  margin-bottom: 10px;
}

.reference-tool__title {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.4;
}

.reference-tool :deep(.el-collapse-item__header) {
  padding: 0 14px;
  font-weight: 600;
  color: var(--c-ink-primary);
}

.reference-tool :deep(.el-collapse-item__content) {
  padding: 12px 14px 14px;
}

.reference-tool__hint {
  margin: 0 0 12px;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.55;
}

.reference-tool__hint:last-child {
  margin-bottom: 0;
}

.reference-tool-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

@media (max-width: 767.98px) {
  .reference-tool-grid {
    grid-template-columns: 1fr;
  }
}
</style>
