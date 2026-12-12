<script setup lang="ts">
import { ArrowLeft, ArrowRight } from '@element-plus/icons-vue'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import type { ReferenceCategory, ReferenceTask } from '@/api/references'
import UnifiedQuickPicker from '@/components/workspace/UnifiedQuickPicker.vue'
import type { QuickPickerItem, QuickPickerSection } from '@/components/workspace/quickPicker'
import type { QuickReferenceImage, ReferenceOwner } from './referenceLibrary'

// 对象与图片选择由素材库统一维护；弹窗委托 UnifiedQuickPicker 提供暗室灯箱、快捷键与无障碍卡片。
const props = defineProps<{
  categories: ReferenceCategory[]
  category: ReferenceCategory
  owners: Array<ReferenceOwner & { approvedCount: number }>
  ownerKey: string | null
  sceneScope: number
  showSceneScope?: boolean
  sceneScopeOptions: Array<{ id: number; label: string }>
  outfitScope: number
  outfitScopeOptions: Array<{ id: number; label: string; approvedCount: number }>
  tasks: ReferenceTask[]
  taskId: number | null
  candidates: QuickReferenceImage[]
  assets: QuickReferenceImage[]
  selectedImageKey: string | null
  busy: boolean
  loading: boolean
  unavailable: boolean
  reachedEnd: boolean
}>()

const emit = defineEmits<{
  close: []
  category: [value: ReferenceCategory]
  owner: [key: string]
  sceneScope: [id: number]
  outfitScope: [id: number]
  moveOutfit: [direction: -1 | 1]
  task: [id: number]
  select: [key: string]
  move: [direction: -1 | 1]
  confirm: [key: string]
}>()

const { t } = useI18n()

const ownerIndex = computed(() => props.owners.findIndex((owner) => owner.key === props.ownerKey))
const locked = computed(() => props.busy || props.loading)
const outfitIndex = computed(() =>
  [0, ...props.outfitScopeOptions.map((option) => option.id)].indexOf(props.outfitScope),
)

const taskLabel = (task: ReferenceTask) => {
  const label = `#${task.id} · ${task.tool_name} · ${t(`visualSettings.references.status.${task.status}`)}`
  if (props.category !== 'character') return label
  const applicability = task.selected_roles.some((role) => role !== 'identity_face')
    ? props.outfitScopeOptions.find((option) => option.id === task.outfit_variant_id)?.label ||
      t('referenceLibrary.anyOutfit')
    : t('referenceLibrary.quick.sharedFace')
  return `${label} · ${applicability}`
}

const mapReferenceItem = (image: QuickReferenceImage): QuickPickerItem => ({
  key: image.key,
  imageUrl: image.imageUrl,
  label: image.label,
  subtitle: image.applicability,
  ariaLabel: [image.label, image.applicability].filter(Boolean).join(' · '),
  statusLabel: t(image.approved ? 'visualSettings.status.approved' : 'visualSettings.status.draft'),
  isFinal: image.approved,
  canConfirm: !image.approved,
  confirmLabel: t('visualSettings.approve'),
  confirmButtonClass: 'quick-approve',
  confirmLoading: props.busy && props.selectedImageKey === image.key,
  confirmDisabled: locked.value || props.unavailable || !image.canApprove,
})

const sections = computed<QuickPickerSection[]>(() => [
  {
    key: 'candidates',
    title: t('referenceLibrary.quick.candidates'),
    items: props.candidates.map(mapReferenceItem),
  },
  {
    key: 'assets',
    title: t('referenceLibrary.images'),
    items: props.assets.map(mapReferenceItem),
  },
])

const resetScrollKey = computed(() => [
  props.category,
  props.ownerKey,
  props.sceneScope,
  props.outfitScope,
  props.taskId,
])
</script>

<template>
  <UnifiedQuickPicker
    dialog-class="reference-quick-dialog"
    :title="t('referenceLibrary.quick.title')"
    :help="
      t(
        category === 'character'
          ? 'referenceLibrary.quick.characterHelp'
          : 'referenceLibrary.quick.autoHelp',
      )
    "
    :sections="sections"
    :highlighted-key="selectedImageKey"
    :busy="busy"
    :loading="loading"
    :alert-title="unavailable ? t('visualSettings.errors.targetUnavailable') : null"
    :empty-description="t('referenceLibrary.quick.noImages')"
    :position-text="
      t('referenceLibrary.quick.position', { current: ownerIndex + 1, total: owners.length })
    "
    :reached-end="reachedEnd"
    :reached-end-text="t('referenceLibrary.quick.end')"
    :can-previous="ownerIndex > 0"
    :can-next="ownerIndex >= 0 && ownerIndex < owners.length - 1"
    :previous-label="t('referenceLibrary.quick.previous')"
    :next-label="t('referenceLibrary.quick.next')"
    :close-label="t('referenceLibrary.quick.close')"
    :preview-label="t('referenceLibrary.quick.preview')"
    :no-preview-text="t('visualSettings.assets.noLocalPreview')"
    :reset-scroll-key="resetScrollKey"
    :media-height="200"
    @close="emit('close')"
    @move="emit('move', $event)"
    @highlight="emit('select', $event)"
    @confirm="emit('confirm', $event)"
  >
    <template #controls>
      <div class="quick-controls">
        <el-segmented
          class="quick-category"
          :model-value="category"
          :disabled="locked"
          :options="
            categories.map((value) => ({ value, label: t(`referenceLibrary.categories.${value}`) }))
          "
          @change="emit('category', $event as ReferenceCategory)"
        />
        <label class="quick-field">
          <span>{{ t('referenceLibrary.owner') }}</span>
          <el-select
            :model-value="ownerKey"
            filterable
            popper-class="unified-quick-select-popper"
            :disabled="locked"
            :aria-label="t('referenceLibrary.owner')"
            @change="emit('owner', $event)"
          >
            <el-option
              v-for="owner in owners"
              :key="owner.key"
              :value="owner.key"
              :label="`${owner.name} · ${t('referenceLibrary.confirmedCount', { count: owner.approvedCount })}`"
            />
          </el-select>
        </label>
        <label class="quick-field">
          <span>{{ t('referenceLibrary.history') }}</span>
          <el-select
            :model-value="taskId"
            popper-class="unified-quick-select-popper"
            :disabled="locked || tasks.length === 0"
            :placeholder="t('referenceLibrary.quick.noRecords')"
            :aria-label="t('referenceLibrary.history')"
            @change="emit('task', $event)"
          >
            <el-option
              v-for="task in tasks"
              :key="task.id"
              :value="task.id"
              :label="taskLabel(task)"
            />
          </el-select>
        </label>
        <label v-if="category === 'character'" class="quick-field quick-scope">
          <span>{{ t('referenceLibrary.applicability') }}</span>
          <div class="quick-outfit-controls">
            <el-select
              :model-value="outfitScope"
              filterable
              popper-class="unified-quick-select-popper"
              :disabled="locked"
              :aria-label="t('referenceLibrary.applicability')"
              @change="emit('outfitScope', $event)"
            >
              <el-option :value="-1" :label="t('referenceLibrary.allOutfits')" />
              <el-option :value="0" :label="t('referenceLibrary.anyOutfit')" />
              <el-option
                v-for="option in outfitScopeOptions"
                :key="option.id"
                :value="option.id"
                :label="`${option.label} · ${t('referenceLibrary.confirmedCount', { count: option.approvedCount })}`"
              />
            </el-select>
            <div class="quick-outfit-navigation">
              <el-button
                class="quick-outfit-btn"
                :icon="ArrowLeft"
                :disabled="locked || outfitIndex <= 0"
                @click="emit('moveOutfit', -1)"
              >
                {{ t('referenceLibrary.quick.previousOutfit') }}
              </el-button>
              <el-button
                class="quick-outfit-btn"
                :icon="ArrowRight"
                :disabled="locked || outfitIndex >= outfitScopeOptions.length"
                @click="emit('moveOutfit', 1)"
              >
                {{ t('referenceLibrary.quick.nextOutfit') }}
              </el-button>
            </div>
          </div>
        </label>
        <label
          v-if="category === 'scene' && showSceneScope !== false"
          class="quick-field quick-scope"
        >
          <span>{{ t('referenceLibrary.sceneScope') }}</span>
          <el-select
            :model-value="sceneScope"
            popper-class="unified-quick-select-popper"
            :disabled="locked"
            :aria-label="t('referenceLibrary.sceneScope')"
            @change="emit('sceneScope', $event)"
          >
            <el-option :value="0" :label="t('referenceLibrary.sceneGeneral')" />
            <el-option
              v-for="option in sceneScopeOptions"
              :key="option.id"
              :value="option.id"
              :label="option.label"
            />
          </el-select>
        </label>
      </div>
    </template>
  </UnifiedQuickPicker>
</template>

<style scoped>
.quick-controls {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px 14px;
}

.quick-category,
.quick-scope {
  grid-column: 1 / -1;
}

.quick-category {
  justify-self: start;
}

.quick-field {
  display: grid;
  min-width: 0;
  gap: 4px;
  color: #cbd5e1;
  font-size: 12px;
}

.quick-field .el-select {
  width: 100%;
}

.quick-outfit-controls {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.quick-outfit-controls .el-select {
  flex: 1 1 260px;
  min-width: 0;
}

.quick-outfit-navigation {
  display: flex;
  gap: 8px;
  min-width: 0;
}

.quick-outfit-navigation .el-button + .el-button {
  margin-left: 0;
}

.quick-outfit-btn {
  border-color: var(--c-lightbox-border);
  background: var(--c-lightbox-bg);
  color: var(--c-ink-inverse);
}

.quick-outfit-btn:hover:not(:disabled) {
  border-color: #475569;
  background: #1e293b;
  color: var(--c-ink-inverse);
}

.quick-outfit-btn:disabled,
.quick-outfit-btn.is-disabled {
  border-color: var(--c-lightbox-border);
  background: var(--c-lightbox-bg);
  color: var(--c-ink-muted);
  opacity: 0.55;
}

@media (max-width: 767.98px) {
  .quick-controls {
    grid-template-columns: minmax(0, 1fr);
  }

  .quick-outfit-navigation {
    width: 100%;
  }

  .quick-outfit-navigation .el-button {
    flex: 1;
    min-width: 0;
    padding: 7px 8px;
    font-size: 12px;
  }
}
</style>
