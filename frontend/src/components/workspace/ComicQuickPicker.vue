<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import type { ImageGenerationPage } from '@/api/imageGeneration'
import UnifiedQuickPicker from '@/components/workspace/UnifiedQuickPicker.vue'
import type { QuickPickerContext, QuickPickerSection } from '@/components/workspace/quickPicker'

// 工作台负责保存终稿与切换页面；弹窗委托 UnifiedQuickPicker 提供统一浅色挑图工作台、快捷键与脚本/参考上下文条。
const props = defineProps<{
  pages: ImageGenerationPage[]
  pageId: number | null
  savingImageId: number | null
  loading: boolean
  reachedEnd: boolean
  pageContext?: QuickPickerContext | null
  canRegenerate?: boolean
  regenerating?: boolean
}>()

const emit = defineEmits<{
  close: []
  page: [id: number]
  move: [direction: -1 | 1]
  confirm: [imageId: number]
  regenerate: [page: ImageGenerationPage]
}>()

const { t } = useI18n()

const pageIndex = computed(() => props.pages.findIndex((page) => page.page_id === props.pageId))
const currentPage = computed(() => props.pages[pageIndex.value] ?? null)
const locked = computed(() => props.savingImageId !== null || props.loading)

const sections = computed<QuickPickerSection[]>(() => {
  const page = currentPage.value
  if (!page?.images.length) return []
  return [
    {
      key: `page-${page.page_id}`,
      items: page.images.map((image, index) => {
        const isFinal = page.selected_image_id === image.id
        return {
          key: String(image.id),
          dataImageId: image.id,
          imageUrl: image.object_url || null,
          label: t('imageGeneration.quick.candidate', { index: index + 1 }),
          ariaLabel: t('imageGeneration.pages.candidateImage', {
            page: page.page_no,
            index: index + 1,
          }),
          statusLabel: t(
            isFinal ? 'imageGeneration.pages.selected' : 'imageGeneration.quick.unselected',
          ),
          isFinal,
          canConfirm: !isFinal,
          confirmLabel: t('imageGeneration.actions.select'),
          confirmButtonClass: 'quick-confirm',
          confirmLoading: props.savingImageId === image.id,
          confirmDisabled: locked.value,
        }
      }),
    },
  ]
})

const positionText = computed(() =>
  t(
    'imageGeneration.quick.position',
    { current: pageIndex.value + 1, total: props.pages.length },
    props.pages.length,
  ),
)

const handleConfirm = (key: string) => {
  const imageId = Number(key)
  if (Number.isInteger(imageId) && imageId > 0) {
    emit('confirm', imageId)
  }
}
</script>

<template>
  <UnifiedQuickPicker
    dialog-class="comic-quick-dialog"
    :title="t('imageGeneration.quick.title')"
    :help="t('imageGeneration.quick.help')"
    :sections="sections"
    :busy="savingImageId !== null"
    :loading="loading"
    :empty-description="t('imageGeneration.pages.noImages')"
    :position-text="positionText"
    :reached-end="reachedEnd"
    :reached-end-text="t('imageGeneration.quick.end')"
    :can-previous="pageIndex > 0"
    :can-next="pageIndex >= 0 && pageIndex < pages.length - 1"
    :previous-label="t('imageGeneration.quick.previous')"
    :next-label="t('imageGeneration.quick.next')"
    :close-label="t('imageGeneration.quick.close')"
    :preview-label="t('imageGeneration.quick.preview')"
    :no-preview-text="t('visualSettings.assets.noLocalPreview')"
    :reset-scroll-key="pageId"
    :media-height="260"
    :context-summary="pageContext ?? null"
    @close="emit('close')"
    @move="emit('move', $event)"
    @confirm="handleConfirm"
  >
    <template #controls>
      <div class="comic-quick-controls">
        <label class="quick-field">
          <span>{{ t('imageGeneration.quick.page') }}</span>
          <el-select
            :model-value="pageId"
            filterable
            popper-class="unified-quick-select-popper"
            :disabled="locked"
            :aria-label="t('imageGeneration.quick.page')"
            @change="emit('page', $event)"
          >
            <el-option
              v-for="page in pages"
              :key="page.page_id"
              :value="page.page_id"
              :label="`${t('imageGeneration.pages.pageLabel', { page: page.page_no })} · ${t(page.selected_image_id !== null ? 'imageGeneration.pages.selected' : 'imageGeneration.quick.unselected')} · ${t('imageGeneration.quick.candidateCount', { count: page.images.length }, page.images.length)}`"
            />
          </el-select>
        </label>
        <el-button
          v-if="currentPage && canRegenerate"
          size="small"
          plain
          type="primary"
          class="comic-quick-controls__regen"
          :loading="Boolean(regenerating)"
          :disabled="locked || Boolean(regenerating)"
          @click="emit('regenerate', currentPage)"
        >
          {{ t('imageGeneration.actions.generatePage') }}
        </el-button>
      </div>
    </template>

    <template v-if="$slots.context" #context>
      <slot name="context" />
    </template>
  </UnifiedQuickPicker>
</template>

<style scoped>
.comic-quick-controls {
  display: flex;
  align-items: flex-end;
  gap: 10px;
  flex-wrap: wrap;
}

.quick-field {
  display: grid;
  flex: 1 1 280px;
  min-width: 0;
  gap: 4px;
  color: var(--c-ink-secondary);
  font-size: 12px;
}

.quick-field .el-select {
  width: 100%;
}

.comic-quick-controls__regen {
  flex: 0 0 auto;
}
</style>
