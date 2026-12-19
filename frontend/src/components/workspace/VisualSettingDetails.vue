<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import type { OutfitVariant, ProjectProp, ProjectScene } from '@/api/visualSettings'

const props = defineProps<{
  kind: 'outfit' | 'scene' | 'prop'
  value: OutfitVariant | ProjectScene | ProjectProp
}>()
const { t } = useI18n()

const fields = computed(() => {
  if (props.kind === 'outfit') {
    const item = props.value as OutfitVariant
    return [
      ['garments', item.garment_components],
      ['layerOrder', item.layer_order],
      ['colors', item.colors],
      ['materials', item.materials],
      ['patterns', item.patterns],
      ['accessories', item.accessories],
      ['triggerTokens', item.trigger_tokens],
    ]
  }
  if (props.kind === 'prop') {
    const item = props.value as ProjectProp
    return [['description', item.description]]
  }
  const item = props.value as ProjectScene
  return [
    ['locationType', item.location_type],
    ['environmentDetails', item.environment_details],
    ['colorPalette', item.color_palette],
    ['landmarks', item.landmarks],
    ['spatialRelations', item.spatial_relations],
    ['cameraPresets', item.camera_presets],
  ]
})

const formatValue = (value: unknown): string => {
  if (Array.isArray(value)) return value.map(formatValue).filter(Boolean).join('\n')
  if (value && typeof value === 'object') {
    return Object.entries(value)
      .map(([key, item]) => `${key}: ${formatValue(item)}`)
      .join('\n')
  }
  return value === null || value === undefined ? '' : String(value)
}
</script>

<template>
  <dl class="setting-details">
    <div v-for="[field, content] in fields" :key="String(field)">
      <dt>{{ t(`visualSettings.details.${field}`) }}</dt>
      <dd>{{ formatValue(content) || t('visualSettings.details.empty') }}</dd>
    </div>
  </dl>
</template>

<style scoped>
.setting-details {
  display: grid;
  gap: 16px;
  margin: 20px 0;
}
.setting-details > div {
  border-bottom: 1px solid var(--c-border);
  padding-bottom: 14px;
}
.setting-details dt {
  color: var(--c-ink-muted);
  font-size: 13px;
  margin-bottom: 7px;
}
.setting-details dd {
  margin: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.6;
}
</style>
