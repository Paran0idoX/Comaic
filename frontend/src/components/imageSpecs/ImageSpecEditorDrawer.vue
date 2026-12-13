<script setup lang="ts">
import { ArrowDown, ArrowUp, Delete, Plus, RefreshLeft } from '@element-plus/icons-vue'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import type { ImageSpec } from '@/api/imageSpecs'
import type { VisualAsset, VisualEntityType } from '@/api/visualSettings'
import PageFolioBadge from '@/components/workspace/PageFolioBadge.vue'
import type { ReferencePlanData } from '@/components/workspace/referencePlan'

// 单页 ImageSpec 人工编辑抽屉：支持修改正/负向提示词并从已通过参考图中重排选择，保存后标记为 manual。
const props = defineProps<{
  visible: boolean
  spec: ImageSpec | null
  approvedAssets: VisualAsset[]
  assetOwnerLabel: (asset: VisualAsset) => string
  saving?: boolean
  resetting?: boolean
}>()

const emit = defineEmits<{
  'update:visible': [value: boolean]
  save: [
    specId: number,
    payload: {
      positive_prompt: string
      negative_prompt: string
      reference_asset_ids: number[]
    },
  ]
  reset: [specId: number]
}>()

const { t, te } = useI18n()

const positivePrompt = ref('')
const negativePrompt = ref('')
const selectedAssetIds = ref<number[]>([])
const assetFilter = ref<'all' | VisualEntityType>('all')
const assetToAdd = ref<number | null>(null)

const drawerVisible = computed({
  get: () => props.visible,
  set: (value: boolean) => emit('update:visible', value),
})

const approvedAssetMap = computed(() => {
  const map = new Map<number, VisualAsset>()
  for (const asset of props.approvedAssets) {
    map.set(asset.id, asset)
  }
  return map
})

const extractInitialAssetIds = (spec: ImageSpec | null): number[] => {
  if (!spec) return []
  const plan = (spec.spec?.reference_plan ?? null) as ReferencePlanData | null
  const items = Array.isArray(plan?.items) ? plan.items : []
  const ids: number[] = []
  for (const item of items) {
    const id = typeof item.asset_id === 'number' ? item.asset_id : null
    if (id !== null && !ids.includes(id) && approvedAssetMap.value.has(id)) {
      ids.push(id)
    }
  }
  return ids
}

watch(
  () => [props.visible, props.spec?.id] as const,
  ([visible]) => {
    if (!visible || !props.spec) return
    positivePrompt.value = props.spec.positive_prompt ?? ''
    negativePrompt.value = props.spec.negative_prompt ?? ''
    selectedAssetIds.value = extractInitialAssetIds(props.spec)
    assetFilter.value = 'all'
    assetToAdd.value = null
  },
  { immediate: true },
)

const selectedAssets = computed(() =>
  selectedAssetIds.value
    .map((id) => approvedAssetMap.value.get(id))
    .filter((asset): asset is VisualAsset => asset !== undefined),
)

const availableAssets = computed(() =>
  props.approvedAssets.filter((asset) => {
    if (selectedAssetIds.value.includes(asset.id)) return false
    if (assetFilter.value !== 'all' && asset.entity_type !== assetFilter.value) return false
    return true
  }),
)

const roleLabel = (role: string) => {
  const key = `visualSettings.roleLabels.${role}`
  return te(key) ? t(key) : role
}

const entityLabel = (entityType: VisualEntityType) => {
  const key = `visualSettings.entityLabels.${entityType}`
  return te(key) ? t(key) : entityType
}

const assetOptionLabel = (asset: VisualAsset) =>
  `${entityLabel(asset.entity_type)} · ${props.assetOwnerLabel(asset)} · ${roleLabel(asset.role)} (v${asset.version})`

const addSelectedAsset = () => {
  if (assetToAdd.value === null) return
  if (!selectedAssetIds.value.includes(assetToAdd.value)) {
    selectedAssetIds.value = [...selectedAssetIds.value, assetToAdd.value]
  }
  assetToAdd.value = null
}

const removeAssetAt = (index: number) => {
  selectedAssetIds.value = selectedAssetIds.value.filter((_, idx) => idx !== index)
}

const moveAsset = (index: number, delta: -1 | 1) => {
  const nextIndex = index + delta
  if (nextIndex < 0 || nextIndex >= selectedAssetIds.value.length) return
  const next = [...selectedAssetIds.value]
  const current = next[index]
  const target = next[nextIndex]
  if (current === undefined || target === undefined) return
  next[index] = target
  next[nextIndex] = current
  selectedAssetIds.value = next
}

const canSave = computed(
  () => Boolean(props.spec) && positivePrompt.value.trim().length > 0 && !props.saving && !props.resetting,
)

const submit = () => {
  if (!props.spec || !canSave.value) return
  emit('save', props.spec.id, {
    positive_prompt: positivePrompt.value.trim(),
    negative_prompt: negativePrompt.value.trim(),
    reference_asset_ids: [...selectedAssetIds.value],
  })
}
</script>

<template>
  <el-drawer
    v-model="drawerVisible"
    direction="rtl"
    size="min(720px, 96vw)"
    class="spec-editor-drawer"
    append-to-body
  >
    <template #header>
      <div class="spec-editor-drawer__header">
        <div class="spec-editor-drawer__title-row">
          <h2>{{ t('imageSpecs.editor.title') }}</h2>
          <PageFolioBadge v-if="spec" :page-no="spec.page_no" />
          <el-tag v-if="spec" size="small">
            {{ t(`imageSpecs.promptTypes.${spec.prompt_type}`) }}
          </el-tag>
          <el-tag v-if="spec?.source === 'manual'" size="small" type="primary" effect="plain">
            {{ t('imageSpecs.source.manual') }}
          </el-tag>
        </div>
        <p class="spec-editor-drawer__hint">{{ t('imageSpecs.editor.hint') }}</p>
      </div>
    </template>

    <div v-if="spec" class="spec-editor-drawer__body">
      <el-form label-position="top">
        <el-form-item :label="t('imageSpecs.positivePrompt')" required>
          <el-input
            v-model="positivePrompt"
            type="textarea"
            :rows="8"
            :disabled="saving || resetting"
          />
        </el-form-item>

        <el-form-item :label="t('imageSpecs.negativePromptTitle')">
          <el-input
            v-model="negativePrompt"
            type="textarea"
            :rows="4"
            :disabled="saving || resetting"
          />
        </el-form-item>

        <el-form-item :label="t('imageSpecs.editor.references')">
          <div class="spec-editor-refs">
            <div class="spec-editor-refs__picker">
              <el-select
                v-model="assetFilter"
                size="small"
                class="spec-editor-refs__filter"
                :disabled="saving || resetting"
              >
                <el-option :label="t('imageSpecs.editor.allCategories')" value="all" />
                <el-option :label="t('visualSettings.entityLabels.character')" value="character" />
                <el-option :label="t('visualSettings.entityLabels.scene')" value="scene" />
                <el-option :label="t('visualSettings.entityLabels.prop')" value="prop" />
              </el-select>
              <el-select
                v-model="assetToAdd"
                size="small"
                filterable
                clearable
                class="spec-editor-refs__select"
                :disabled="saving || resetting || availableAssets.length === 0"
                :placeholder="t('imageSpecs.editor.selectAssetPlaceholder')"
              >
                <el-option
                  v-for="asset in availableAssets"
                  :key="asset.id"
                  :label="assetOptionLabel(asset)"
                  :value="asset.id"
                />
              </el-select>
              <el-button
                size="small"
                type="primary"
                plain
                :icon="Plus"
                :disabled="assetToAdd === null || saving || resetting"
                @click="addSelectedAsset"
              >
                {{ t('imageSpecs.editor.addAsset') }}
              </el-button>
            </div>

            <div v-if="selectedAssets.length > 0" class="spec-editor-refs__list">
              <article
                v-for="(asset, index) in selectedAssets"
                :key="asset.id"
                class="spec-editor-refs__item"
              >
                <span class="spec-editor-refs__order tabular">#{{ index + 1 }}</span>
                <el-image
                  :src="asset.object_url"
                  fit="contain"
                  class="spec-editor-refs__thumb"
                  preview-teleported
                  :preview-src-list="[asset.object_url]"
                />
                <div class="spec-editor-refs__meta">
                  <strong>{{ assetOwnerLabel(asset) }}</strong>
                  <span>
                    {{ entityLabel(asset.entity_type) }} · {{ roleLabel(asset.role) }} · v{{ asset.version }}
                  </span>
                </div>
                <div class="spec-editor-refs__actions">
                  <el-button
                    size="small"
                    circle
                    :icon="ArrowUp"
                    :disabled="index === 0 || saving || resetting"
                    :aria-label="t('imageSpecs.editor.moveUp')"
                    @click="moveAsset(index, -1)"
                  />
                  <el-button
                    size="small"
                    circle
                    :icon="ArrowDown"
                    :disabled="index === selectedAssets.length - 1 || saving || resetting"
                    :aria-label="t('imageSpecs.editor.moveDown')"
                    @click="moveAsset(index, 1)"
                  />
                  <el-button
                    size="small"
                    circle
                    type="danger"
                    plain
                    :icon="Delete"
                    :disabled="saving || resetting"
                    :aria-label="t('projects.delete')"
                    @click="removeAssetAt(index)"
                  />
                </div>
              </article>
            </div>
            <p v-else class="spec-editor-refs__empty">
              {{ t('imageSpecs.editor.emptyReferences') }}
            </p>
          </div>
        </el-form-item>
      </el-form>
    </div>

    <template #footer>
      <div class="spec-editor-drawer__footer">
        <el-button
          v-if="spec?.source === 'manual'"
          plain
          type="warning"
          :icon="RefreshLeft"
          :loading="resetting"
          :disabled="saving"
          @click="spec && emit('reset', spec.id)"
        >
          {{ t('imageSpecs.editor.resetToCompiled') }}
        </el-button>
        <span class="spec-editor-drawer__footer-spacer" />
        <el-button :disabled="saving || resetting" @click="drawerVisible = false">
          {{ t('projects.cancel') }}
        </el-button>
        <el-button type="primary" :loading="saving" :disabled="!canSave" @click="submit">
          {{ t('imageSpecs.editor.saveManual') }}
        </el-button>
      </div>
    </template>
  </el-drawer>
</template>

<style scoped>
.spec-editor-drawer__header {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.spec-editor-drawer__title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.spec-editor-drawer__title-row h2 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 16px;
  font-weight: 600;
}

.spec-editor-drawer__hint {
  margin: 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.5;
}

.spec-editor-drawer__body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.spec-editor-refs {
  display: flex;
  flex-direction: column;
  gap: 12px;
  width: 100%;
}

.spec-editor-refs__picker {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.spec-editor-refs__filter {
  width: 120px;
}

.spec-editor-refs__select {
  flex: 1;
  min-width: 200px;
}

.spec-editor-refs__list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.spec-editor-refs__item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
}

.spec-editor-refs__order {
  color: var(--c-ink-muted);
  font-size: 12px;
  font-weight: 600;
  min-width: 24px;
}

.spec-editor-refs__thumb {
  width: 48px;
  height: 48px;
  border-radius: var(--radius-sm);
  background: var(--c-surface);
  flex-shrink: 0;
}

.spec-editor-refs__meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  flex: 1;
  min-width: 0;
}

.spec-editor-refs__meta strong {
  color: var(--c-ink-primary);
  font-size: 13px;
  overflow-wrap: anywhere;
}

.spec-editor-refs__meta span {
  color: var(--c-ink-secondary);
  font-size: 12px;
}

.spec-editor-refs__actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}

.spec-editor-refs__empty {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 13px;
}

.spec-editor-drawer__footer {
  display: flex;
  align-items: center;
  gap: 8px;
}

.spec-editor-drawer__footer-spacer {
  flex: 1;
}
</style>
