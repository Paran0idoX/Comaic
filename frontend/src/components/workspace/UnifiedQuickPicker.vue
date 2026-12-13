<script setup lang="ts">
import {
  ArrowDown,
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  Check,
  ZoomIn,
} from '@element-plus/icons-vue'
import { computed, onBeforeUnmount, onMounted, ref, useSlots, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import InfoTip from '@/components/workspace/InfoTip.vue'
import {
  resolveQuickPickerKeyAction,
  type QuickPickerContext,
  type QuickPickerItem,
  type QuickPickerSection,
} from '@/components/workspace/quickPicker'

// 统一暗室快速选图弹窗：承载漫画选图与参考图选图的共享灯箱、键盘快捷键、无障碍卡片与折叠脚本/参考上下文条。
const props = withDefaults(
  defineProps<{
    dialogClass?: string
    title: string
    help?: string
    sections: QuickPickerSection[]
    highlightedKey?: string | null
    busy?: boolean
    loading?: boolean
    alertTitle?: string | null
    emptyDescription: string
    positionText: string
    reachedEnd?: boolean
    reachedEndText?: string
    canPrevious: boolean
    canNext: boolean
    previousLabel: string
    nextLabel: string
    closeLabel: string
    previewLabel: string
    noPreviewText: string
    resetScrollKey?: unknown
    mediaHeight?: number
    contextLabel?: string
    contextSummary?: QuickPickerContext | null
    defaultContextExpanded?: boolean
    numberKeyAction?: 'confirm' | 'highlight'
  }>(),
  {
    dialogClass: '',
    help: '',
    highlightedKey: undefined,
    busy: false,
    loading: false,
    alertTitle: null,
    reachedEnd: false,
    reachedEndText: '',
    mediaHeight: 240,
    contextLabel: undefined,
    contextSummary: null,
    defaultContextExpanded: true,
    numberKeyAction: 'confirm',
  },
)

const emit = defineEmits<{
  close: []
  move: [direction: -1 | 1]
  highlight: [key: string]
  confirm: [key: string]
}>()

const { t } = useI18n()
const slots = useSlots()

const gallery = ref<HTMLElement | null>(null)
const internalHighlightedKey = ref<string | null>(null)
const previewUrls = ref<string[]>([])
const previewIndex = ref<number | null>(null)
const contextExpanded = ref(props.defaultContextExpanded)

const locked = computed(() => props.busy || props.loading)

const visibleSections = computed(() =>
  props.sections.filter((section) => section.items.length > 0),
)

const flatItems = computed<QuickPickerItem[]>(() =>
  visibleSections.value.flatMap((section) => section.items),
)

const shortcutIndexByKey = computed(() => {
  const map = new Map<string, number>()
  flatItems.value.forEach((item, index) => {
    if (index < 4) {
      map.set(item.key, index)
    }
  })
  return map
})

const activeHighlightedKey = computed<string | null>(() =>
  props.highlightedKey !== undefined ? props.highlightedKey : internalHighlightedKey.value,
)

const hasStructuredContext = computed(() => {
  const ctx = props.contextSummary
  if (!ctx) return false
  return Boolean(
    ctx.summary?.trim() ||
      ctx.characterAction?.trim() ||
      ctx.dialogue?.trim() ||
      (ctx.references && ctx.references.length > 0),
  )
})

const showContextPanel = computed(() => Boolean(slots.context) || hasStructuredContext.value)

const resolvedDialogClass = computed(() =>
  ['unified-quick-dialog', props.dialogClass].filter(Boolean).join(' '),
)

const handleHighlight = (item: QuickPickerItem) => {
  if (locked.value) return
  if (props.highlightedKey === undefined) {
    internalHighlightedKey.value = item.key
  }
  emit('highlight', item.key)
}

const handleConfirm = (item: QuickPickerItem) => {
  if (locked.value || !item.canConfirm || item.isFinal || item.confirmDisabled) return
  emit('confirm', item.key)
}

const openPreview = (item: QuickPickerItem) => {
  if (!item.imageUrl) return
  const previewItems = flatItems.value.filter(
    (entry): entry is QuickPickerItem & { imageUrl: string } => Boolean(entry.imageUrl),
  )
  const index = previewItems.findIndex((entry) => entry.key === item.key)
  previewUrls.value =
    previewItems.length > 0 ? previewItems.map((entry) => entry.imageUrl) : [item.imageUrl]
  previewIndex.value = index >= 0 ? index : 0
}

const openReferencePreview = (refKey: string, url: string) => {
  const refs = (props.contextSummary?.references ?? []).filter((item) => Boolean(item.url))
  const index = refs.findIndex((item) => item.key === refKey)
  previewUrls.value = refs.length > 0 ? refs.map((item) => item.url) : [url]
  previewIndex.value = index >= 0 ? index : 0
}

const closePreview = () => {
  previewIndex.value = null
  previewUrls.value = []
}

const handleDialogClose = () => {
  if (props.busy) return
  emit('close')
}

const handleKeydown = (event: KeyboardEvent) => {
  const action = resolveQuickPickerKeyAction(event, {
    locked: locked.value,
    busy: props.busy,
    viewerOpen: previewIndex.value !== null,
    canPrevious: props.canPrevious,
    canNext: props.canNext,
    items: flatItems.value,
    highlightedKey: activeHighlightedKey.value,
    numberKeyAction: props.numberKeyAction,
  })

  if (action.type === 'none') return

  event.preventDefault()
  if (action.type === 'closeViewer') {
    event.stopPropagation()
    closePreview()
    return
  }
  if (action.type === 'closeDialog') {
    event.stopPropagation()
    emit('close')
    return
  }
  if (action.type === 'move') {
    emit('move', action.direction)
    return
  }
  if (action.type === 'highlight') {
    handleHighlight(action.item)
    return
  }
  if (action.type === 'confirm') {
    handleHighlight(action.item)
    handleConfirm(action.item)
    return
  }
  if (action.type === 'zoom') {
    openPreview(action.item)
  }
}

watch(
  () => props.resetScrollKey,
  () => {
    if (props.highlightedKey === undefined) {
      internalHighlightedKey.value = null
    }
    closePreview()
    gallery.value?.closest('.el-dialog__body')?.scrollTo({ top: 0 })
  },
  { flush: 'post', deep: true },
)

onMounted(() => {
  if (typeof window !== 'undefined') {
    window.addEventListener('keydown', handleKeydown, true)
  }
})

onBeforeUnmount(() => {
  if (typeof window !== 'undefined') {
    window.removeEventListener('keydown', handleKeydown, true)
  }
})
</script>

<template>
  <el-dialog
    :class="resolvedDialogClass"
    :model-value="true"
    append-to-body
    :title="title"
    width="min(1140px, calc(100vw - 28px))"
    top="24px"
    :close-on-click-modal="!busy"
    :close-on-press-escape="false"
    :show-close="!busy"
    @close="handleDialogClose"
  >
    <template #header>
      <div class="unified-quick-header">
        <div class="unified-quick-header__intro">
          <h2>{{ title }}</h2>
          <InfoTip v-if="help" :content="help" :label="title" />
        </div>
        <div v-if="$slots.controls" class="unified-quick-controls">
          <slot name="controls" />
        </div>
      </div>
    </template>

    <div
      ref="gallery"
      v-loading="loading"
      class="quick-images"
      :aria-busy="locked"
      :style="{ '--quick-media-height': `${mediaHeight}px` }"
    >
      <section v-if="showContextPanel" class="quick-context">
        <button
          type="button"
          class="quick-context__toggle"
          :aria-expanded="contextExpanded"
          @click="contextExpanded = !contextExpanded"
        >
          <span class="quick-context__title">
            {{ contextLabel || t('quickPicker.contextTitle') }}
          </span>
          <span class="quick-context__state">
            <span>
              {{
                contextExpanded
                  ? t('quickPicker.contextToggleHide')
                  : t('quickPicker.contextToggleShow')
              }}
            </span>
            <el-icon aria-hidden="true">
              <component :is="contextExpanded ? ArrowUp : ArrowDown" />
            </el-icon>
          </span>
        </button>

        <div v-if="contextExpanded" class="quick-context__body">
          <slot name="context">
            <div v-if="contextSummary" class="quick-context__grid">
              <div
                v-if="contextSummary.summary || contextSummary.characterAction || contextSummary.dialogue"
                class="quick-context__script"
              >
                <p v-if="contextSummary.summary" class="quick-context__line">
                  <strong>{{ t('quickPicker.contextSummary') }}</strong>
                  <span>{{ contextSummary.summary }}</span>
                </p>
                <p v-if="contextSummary.characterAction" class="quick-context__line">
                  <strong>{{ t('quickPicker.contextAction') }}</strong>
                  <span>{{ contextSummary.characterAction }}</span>
                </p>
                <p v-if="contextSummary.dialogue" class="quick-context__line">
                  <strong>{{ t('quickPicker.contextDialogue') }}</strong>
                  <span>{{ contextSummary.dialogue }}</span>
                </p>
              </div>

              <div v-if="contextSummary.references?.length" class="quick-context__refs">
                <span class="quick-context__refs-label">
                  {{ t('quickPicker.contextReferences') }}
                </span>
                <div class="quick-context__ref-strip">
                  <button
                    v-for="refItem in contextSummary.references"
                    :key="refItem.key"
                    type="button"
                    class="quick-context__ref-thumb"
                    :aria-label="refItem.label"
                    @click="openReferencePreview(refItem.key, refItem.url)"
                  >
                    <el-image :src="refItem.url" :alt="refItem.label" fit="cover" lazy />
                    <span>{{ refItem.label }}</span>
                  </button>
                </div>
              </div>
            </div>
          </slot>
        </div>
      </section>

      <el-alert v-if="alertTitle" type="warning" :closable="false" :title="alertTitle" />

      <slot v-else-if="flatItems.length === 0" name="empty">
        <el-empty :image-size="64" :description="emptyDescription" />
      </slot>

      <template v-else>
        <section v-for="section in visibleSections" :key="section.key" class="quick-section">
          <h3 v-if="section.title" class="quick-section__title">
            <span>{{ section.title }}</span>
            <span class="quick-section__count tabular">{{ section.items.length }}</span>
          </h3>

          <div class="quick-grid">
            <article
              v-for="item in section.items"
              :key="item.key"
              class="quick-image"
              :class="{
                'is-highlighted': activeHighlightedKey === item.key,
                'is-selected': activeHighlightedKey === item.key,
                'is-final': item.isFinal,
              }"
              :data-image-id="item.dataImageId"
              :data-image-key="item.key"
            >
              <div class="quick-image-media">
                <button
                  type="button"
                  class="quick-image-trigger"
                  :disabled="locked"
                  :aria-pressed="activeHighlightedKey === item.key"
                  :aria-label="item.ariaLabel"
                  @click="handleHighlight(item)"
                >
                  <el-image
                    v-if="item.imageUrl"
                    :src="item.imageUrl"
                    :alt="item.ariaLabel"
                    fit="contain"
                    lazy
                  />
                  <div v-else class="quick-placeholder">{{ noPreviewText }}</div>
                </button>

                <span
                  v-if="shortcutIndexByKey.has(item.key)"
                  class="quick-shortcut-kbd tabular"
                  :title="t('quickPicker.shortcutKey', { key: (shortcutIndexByKey.get(item.key) ?? 0) + 1 })"
                  aria-hidden="true"
                >
                  {{ (shortcutIndexByKey.get(item.key) ?? 0) + 1 }}
                </span>

                <el-button
                  v-if="item.canConfirm && !item.isFinal"
                  class="quick-confirm-btn"
                  :class="item.confirmButtonClass"
                  type="success"
                  size="small"
                  :icon="Check"
                  :loading="Boolean(item.confirmLoading)"
                  :disabled="locked || Boolean(item.confirmDisabled)"
                  @click="handleConfirm(item)"
                >
                  {{ item.confirmLabel }}
                </el-button>
              </div>

              <div class="quick-image-meta">
                <strong class="quick-image-label">{{ item.label }}</strong>
                <span v-if="item.subtitle" class="quick-applicability">{{ item.subtitle }}</span>
                <slot name="card-meta" :item="item" />
              </div>

              <div class="quick-image-actions">
                <span
                  class="quick-status-pill"
                  :class="item.isFinal ? 'is-final' : 'is-draft'"
                >
                  {{ item.statusLabel }}
                </span>
                <el-button
                  v-if="item.imageUrl"
                  class="quick-preview-btn"
                  size="small"
                  :icon="ZoomIn"
                  :aria-label="`${previewLabel} · ${item.label}`"
                  @click="openPreview(item)"
                >
                  {{ previewLabel }}
                </el-button>
              </div>
            </article>
          </div>
        </section>
      </template>
    </div>

    <template #footer>
      <div class="quick-footer">
        <div class="quick-position tabular" aria-live="polite">
          <span>{{ positionText }}</span>
          <span v-if="reachedEnd && reachedEndText" class="quick-position__end">
            {{ reachedEndText }}
          </span>
        </div>

        <span class="quick-shortcuts-hint">{{ t('quickPicker.shortcuts') }}</span>

        <slot name="footer-extra" />

        <div class="quick-navigation">
          <el-button
            class="quick-nav-btn"
            :icon="ArrowLeft"
            :disabled="locked || !canPrevious"
            @click="emit('move', -1)"
          >
            {{ previousLabel }}
          </el-button>
          <el-button
            class="quick-nav-btn"
            :icon="ArrowRight"
            :disabled="locked || !canNext"
            @click="emit('move', 1)"
          >
            {{ nextLabel }}
          </el-button>
        </div>

        <div class="quick-close">
          <el-button class="quick-close-btn" :disabled="busy" @click="handleDialogClose">
            {{ closeLabel }}
          </el-button>
        </div>
      </div>
    </template>
  </el-dialog>

  <el-image-viewer
    v-if="previewIndex !== null && previewUrls.length > 0"
    :url-list="previewUrls"
    :initial-index="previewIndex"
    teleported
    @close="closePreview"
  />
</template>

<style scoped>
/* 暗室选图灯箱：严格使用 DESIGN.md 锁定的 #0B0F17 / #151B27 / #263042 暗室 Token。 */
:global(.unified-quick-dialog) {
  display: flex;
  flex-direction: column;
  height: min(860px, calc(100dvh - 48px));
  margin-bottom: 24px;
  border: 1px solid var(--c-lightbox-border) !important;
  background: var(--c-lightbox-bg) !important;
  color: var(--c-ink-inverse);
  --el-bg-color: var(--c-lightbox-surface);
  --el-bg-color-overlay: var(--c-lightbox-surface);
  --el-fill-color-blank: var(--c-lightbox-surface);
  --el-fill-color-light: var(--c-lightbox-surface);
  --el-border-color: var(--c-lightbox-border);
  --el-border-color-light: var(--c-lightbox-border);
  --el-text-color-primary: var(--c-ink-inverse);
  --el-text-color-regular: #cbd5e1;
  --el-text-color-secondary: #94a3b8;
  --el-text-color-placeholder: #94a3b8;
}

:global(.unified-quick-dialog .el-dialog__header) {
  flex-shrink: 0;
  margin-right: 0;
  padding: 16px 20px 14px;
  border-bottom: 1px solid var(--c-lightbox-border);
  background: var(--c-lightbox-surface);
}

:global(.unified-quick-dialog .el-dialog__headerbtn .el-dialog__close) {
  color: #cbd5e1;
}

:global(.unified-quick-dialog .el-dialog__headerbtn:hover .el-dialog__close) {
  color: var(--c-ink-inverse);
}

:global(.unified-quick-dialog .el-dialog__body) {
  flex: 1;
  min-height: 0;
  padding: 16px 20px;
  overflow-y: auto;
  overscroll-behavior: contain;
  background: var(--c-lightbox-bg);
  color: var(--c-ink-inverse);
}

:global(.unified-quick-dialog .el-dialog__footer) {
  flex-shrink: 0;
  padding: 12px 20px;
  border-top: 1px solid var(--c-lightbox-border);
  background: var(--c-lightbox-surface);
}

:global(.unified-quick-dialog .el-select__wrapper) {
  background: var(--c-lightbox-bg);
  box-shadow: 0 0 0 1px var(--c-lightbox-border) inset;
}

:global(.unified-quick-dialog .el-select__selected-item),
:global(.unified-quick-dialog .el-select__input) {
  color: var(--c-ink-inverse);
}

:global(.unified-quick-dialog .el-segmented) {
  --el-segmented-bg-color: var(--c-lightbox-bg);
  --el-segmented-item-selected-bg-color: var(--c-accent);
  --el-segmented-item-selected-color: var(--c-ink-inverse);
  --el-segmented-color: #cbd5e1;
  --el-segmented-item-hover-color: var(--c-ink-inverse);
  border: 1px solid var(--c-lightbox-border);
}

:global(.unified-quick-dialog .el-empty__description p) {
  color: #cbd5e1;
}

/* 暗室下拉浮层：el-select 默认 teleport 到 body，通过 popper-class 继承暗室配色。 */
:global(.unified-quick-select-popper.el-popper) {
  border-color: var(--c-lightbox-border) !important;
  background: var(--c-lightbox-surface) !important;
  color: var(--c-ink-inverse);
  --el-bg-color-overlay: var(--c-lightbox-surface);
  --el-fill-color-light: #1e293b;
  --el-border-color-light: var(--c-lightbox-border);
  --el-text-color-regular: #cbd5e1;
  --el-text-color-secondary: #94a3b8;
}

:global(.unified-quick-select-popper .el-popper__arrow::before) {
  border-color: var(--c-lightbox-border) !important;
  background: var(--c-lightbox-surface) !important;
}

:global(.unified-quick-select-popper .el-select-dropdown__item) {
  color: #cbd5e1;
}

:global(.unified-quick-select-popper .el-select-dropdown__item.is-hovering) {
  background: #1e293b;
  color: var(--c-ink-inverse);
}

:global(.unified-quick-select-popper .el-select-dropdown__item.is-selected) {
  color: #60a5fa;
  font-weight: 600;
}

:global(.unified-quick-select-popper .el-select-dropdown__empty) {
  color: #94a3b8;
}

.unified-quick-header {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  padding-right: 28px;
}

.unified-quick-header__intro {
  display: flex;
  align-items: center;
  gap: 6px;
}

.unified-quick-header__intro h2 {
  margin: 0;
  color: var(--c-ink-inverse);
  font-size: 17px;
  font-weight: 600;
  line-height: 1.35;
}

.unified-quick-header__intro :deep(.info-tip) {
  color: #cbd5e1;
}

.unified-quick-header__intro :deep(.info-tip:hover),
.unified-quick-header__intro :deep(.info-tip:focus-visible) {
  background: rgba(255, 255, 255, 0.12);
  color: var(--c-ink-inverse);
}

.unified-quick-controls {
  min-width: 0;
}

.quick-images {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.quick-context {
  border: 1px solid var(--c-lightbox-border);
  border-radius: var(--radius-md);
  background: var(--c-lightbox-surface);
  overflow: hidden;
}

.quick-context__toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  min-height: 38px;
  padding: 8px 12px;
  border: 0;
  background: transparent;
  color: var(--c-ink-inverse);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.quick-context__state {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: #94a3b8;
  font-weight: 500;
}

.quick-context__body {
  padding: 10px 12px 12px;
  border-top: 1px solid var(--c-lightbox-border);
}

.quick-context__grid {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.quick-context__script {
  display: grid;
  gap: 6px;
}

.quick-context__line {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0;
  color: #cbd5e1;
  font-size: 12px;
  line-height: 1.5;
}

.quick-context__line strong {
  color: #94a3b8;
  font-weight: 600;
}

.quick-context__refs {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.quick-context__refs-label {
  color: #94a3b8;
  font-size: 11px;
  font-weight: 600;
}

.quick-context__ref-strip {
  display: flex;
  gap: 8px;
  overflow-x: auto;
  padding-bottom: 2px;
}

.quick-context__ref-thumb {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  width: 68px;
  flex: 0 0 auto;
  padding: 4px;
  border: 1px solid var(--c-lightbox-border);
  border-radius: var(--radius-sm);
  background: var(--c-lightbox-bg);
  color: #cbd5e1;
  font-size: 11px;
  cursor: pointer;
}

.quick-context__ref-thumb:hover {
  border-color: var(--c-accent);
}

.quick-context__ref-thumb .el-image {
  width: 58px;
  height: 58px;
  border-radius: 4px;
}

.quick-context__ref-thumb span {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.quick-section + .quick-section {
  margin-top: 8px;
}

.quick-section__title {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 12px;
  color: var(--c-ink-inverse);
  font-size: 14px;
  font-weight: 600;
}

.quick-section__count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 20px;
  height: 20px;
  padding: 0 6px;
  border-radius: var(--radius-pill);
  background: var(--c-lightbox-surface);
  border: 1px solid var(--c-lightbox-border);
  color: #cbd5e1;
  font-size: 11px;
  font-weight: 600;
}

.quick-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 220px), 1fr));
  gap: 14px;
}

.quick-image {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  padding: 10px;
  border: 2px solid var(--c-lightbox-border);
  border-radius: var(--radius-md);
  background: var(--c-lightbox-surface);
  font-size: 13px;
  transition: border-color 140ms ease, background-color 140ms ease;
}

.quick-image:hover {
  border-color: #475569;
}

.quick-image.is-final {
  border-color: #22c55e;
}

.quick-image.is-highlighted {
  border-color: var(--c-accent);
  background: #182338;
}

.quick-image-media {
  position: relative;
  height: var(--quick-media-height, 240px);
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: var(--c-lightbox-bg);
}

.quick-image-trigger {
  display: block;
  width: 100%;
  height: 100%;
  padding: 0;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  cursor: pointer;
}

.quick-image-trigger:disabled {
  cursor: default;
}

.quick-image-trigger:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: -2px;
}

.quick-image-trigger .el-image,
.quick-placeholder {
  width: 100%;
  height: 100%;
  background: var(--c-lightbox-bg);
}

.quick-placeholder {
  display: grid;
  place-items: center;
  padding: 12px;
  color: #94a3b8;
  font-size: 12px;
  text-align: center;
}

.quick-shortcut-kbd {
  position: absolute;
  top: 6px;
  left: 6px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 22px;
  height: 22px;
  padding: 0 6px;
  border: 1px solid rgba(148, 163, 184, 0.45);
  border-radius: var(--radius-sm);
  background: rgba(11, 15, 23, 0.82);
  color: var(--c-ink-inverse);
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 600;
  pointer-events: none;
}

.quick-confirm-btn {
  position: absolute;
  right: 6px;
  bottom: 6px;
  max-width: calc(100% - 12px);
  height: auto;
  min-height: 26px;
  padding: 5px 8px;
}

.quick-confirm-btn :deep(span) {
  min-width: 0;
  white-space: normal;
}

.quick-image-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.quick-image-label {
  color: var(--c-ink-inverse);
  font-size: 13px;
  font-weight: 600;
  overflow-wrap: anywhere;
}

.quick-applicability {
  color: #94a3b8;
  font-size: 12px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.quick-image-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  justify-content: space-between;
  margin-top: auto;
}

.quick-status-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.3;
}

.quick-status-pill.is-final {
  border-color: rgba(34, 197, 94, 0.45);
  background: rgba(21, 128, 61, 0.22);
  color: #86efac;
}

.quick-status-pill.is-draft {
  border-color: var(--c-lightbox-border);
  background: var(--c-lightbox-bg);
  color: #cbd5e1;
}

.quick-preview-btn,
.quick-nav-btn,
.quick-close-btn {
  border-color: var(--c-lightbox-border);
  background: var(--c-lightbox-bg);
  color: var(--c-ink-inverse);
}

.quick-preview-btn:hover:not(:disabled),
.quick-nav-btn:hover:not(:disabled),
.quick-close-btn:hover:not(:disabled) {
  border-color: #475569;
  background: #1e293b;
  color: var(--c-ink-inverse);
}

.quick-preview-btn:disabled,
.quick-preview-btn.is-disabled,
.quick-nav-btn:disabled,
.quick-nav-btn.is-disabled,
.quick-close-btn:disabled,
.quick-close-btn.is-disabled {
  border-color: var(--c-lightbox-border);
  background: var(--c-lightbox-bg);
  color: var(--c-ink-muted);
  opacity: 0.55;
}

.quick-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 14px;
  width: 100%;
  text-align: left;
}

.quick-position {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-right: auto;
  color: #cbd5e1;
  font-size: 12px;
  line-height: 1.4;
}

.quick-position__end {
  color: #fbbf24;
  font-size: 11px;
}

.quick-shortcuts-hint {
  color: #94a3b8;
  font-size: 11px;
  white-space: nowrap;
}

.quick-navigation,
.quick-close {
  display: flex;
  gap: 8px;
}

.quick-footer :deep(.el-button + .el-button) {
  margin-left: 0;
}

@media (max-width: 1023.98px) {
  .quick-shortcuts-hint {
    display: none;
  }
}

@media (max-width: 767.98px) {
  .quick-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 8px;
  }

  .quick-image {
    padding: 7px;
    gap: 6px;
  }

  .quick-image-media {
    height: min(var(--quick-media-height, 240px), 175px);
  }

  .quick-position {
    flex-basis: 100%;
  }

  .quick-close {
    margin-left: auto;
  }

  .quick-footer :deep(.el-button) {
    padding: 7px 9px;
  }
}
</style>
