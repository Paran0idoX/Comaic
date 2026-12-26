<script setup lang="ts">
import { Picture, Warning, ZoomIn } from '@element-plus/icons-vue'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import PageFolioBadge from '@/components/workspace/PageFolioBadge.vue'
import {
  buildComicStripEntries,
  summarizeComicStrip,
  type ComicStripEntry,
  type ComicStripPage,
} from '@/components/workspace/comicStrip'
import { thumbnailUrl } from '@/utils/imageUrl'

// 整本终稿浅色连看弹窗：按 P01→Pn 连续排布终稿画面，显式标注未选终稿与尚未生图的空缺页并支持直跳选图。
const props = withDefaults(
  defineProps<{
    modelValue: boolean
    pages: ComicStripPage[]
    title?: string
    scriptId?: number | null
    dialogues?: Record<number, string>
    initialPageId?: number | null
  }>(),
  {
    title: undefined,
    scriptId: null,
    dialogues: undefined,
    initialPageId: null,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  selectPage: [pageId: number]
}>()

const { t } = useI18n()

const filterMode = ref<'all' | 'selected' | 'missing'>('all')
const viewerIndex = ref<number | null>(null)
// 临时补位只投影到阅读视图。终稿、缺口、放大浏览与评测仍只认正式选择。
const fillGaps = ref(false)
const showWords = ref(false)
const readPageNo = ref<number | null>(null)
const readingKey = computed(() => (props.scriptId ? 'comaic:reading:' + props.scriptId : ''))
const temporaryImages = computed(
  () =>
    new Map(
      props.pages.map((page) => [
        page.page_id,
        page.images.find((img) => Boolean(img.object_url))?.object_url,
      ]),
    ),
)
const currentLocation = () => {
  if (!readingKey.value) return null
  try {
    const last = Number(localStorage.getItem(readingKey.value))
    return props.pages.some((page) => page.page_id === last) ? last : null
  } catch {
    return null
  }
}
const rememberPage = (id: number) => {
  if (!readingKey.value) return
  try {
    localStorage.setItem(readingKey.value, String(id))
  } catch {
    /* 仅影响下次定位。 */
  }
}
const rememberVisiblePage = () => {
  const box = stripContainer.value?.parentElement
  if (!box || !props.modelValue || !box.clientHeight) return
  const top = box.getBoundingClientRect().top
  const target = Array.from(box.querySelectorAll<HTMLElement>('[data-strip-page-id]')).find(
    (el) => el.getBoundingClientRect().bottom > top + 48,
  )
  const id = Number(target?.dataset.stripPageId)
  if (id) rememberPage(id)
}
let scrollBox: HTMLElement | null = null
let scrollTimer: ReturnType<typeof setTimeout> | undefined
const onStripScroll = () => {
  clearTimeout(scrollTimer)
  scrollTimer = setTimeout(rememberVisiblePage, 160)
}
const releaseScroll = () => {
  clearTimeout(scrollTimer)
  scrollBox?.removeEventListener('scroll', onStripScroll)
  scrollBox = null
}

const stripContainer = ref<HTMLElement | null>(null)

const visible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

const entries = computed<ComicStripEntry[]>(() => buildComicStripEntries(props.pages))
const summary = computed(() => summarizeComicStrip(entries.value))

const displayedEntries = computed(() => {
  if (filterMode.value === 'missing') {
    return entries.value.filter((entry) => entry.state !== 'selected')
  }
  if (filterMode.value === 'selected') {
    return entries.value.filter((entry) => entry.state === 'selected')
  }
  return entries.value
})

const selectedEntries = computed(() =>
  entries.value.filter(
    (entry): entry is ComicStripEntry & { imageUrl: string } =>
      entry.state === 'selected' && Boolean(entry.imageUrl),
  ),
)

const selectedImageUrls = computed(() => selectedEntries.value.map((entry) => entry.imageUrl))

const resolvedTitle = computed(() => props.title?.trim() || t('comicStrip.title'))

const progressText = computed(() =>
  t(
    'comicStrip.progressSummary',
    { selected: summary.value.selected, total: summary.value.total },
    summary.value.total,
  ),
)

const openZoom = (entry: ComicStripEntry) => {
  if (!entry.imageUrl) return
  const index = selectedEntries.value.findIndex((item) => item.pageId === entry.pageId)
  if (index >= 0) {
    viewerIndex.value = index
  }
}

const closeZoom = () => {
  viewerIndex.value = null
}

const jumpToPage = (pageId: number) => {
  const target = stripContainer.value?.querySelector<HTMLElement>(
    `[data-strip-page-id="${pageId}"]`,
  )
  target?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

// 仅当目标页不在当前筛选结果中时才切回全部，避免在“仅看已定稿/仅看空缺页”下点可见页码重置筛选。
const handleFolioJump = async (pageId: number) => {
  if (
    filterMode.value !== 'all' &&
    !displayedEntries.value.some((entry) => entry.pageId === pageId)
  ) {
    filterMode.value = 'all'
    await nextTick()
  }
  jumpToPage(pageId)
}

const handleDialogOpened = () => {
  releaseScroll()
  const target = props.initialPageId ?? currentLocation()
  if (target) jumpToPage(target)
  scrollBox = stripContainer.value?.parentElement ?? null
  scrollBox?.addEventListener('scroll', onStripScroll, { passive: true })
}
const jumpToNumber = () => {
  const page = entries.value.find((entry) => entry.pageNo === readPageNo.value)
  if (page) void handleFolioJump(page.pageId)
}

const handleSelectPage = (pageId: number) => {
  rememberPage(pageId)
  emit('selectPage', pageId)
}

const handleClose = () => {
  closeZoom()
  visible.value = false
}

const hasHigherOverlay = (): boolean => {
  if (typeof document === 'undefined') return false
  return Boolean(document.querySelector('.unified-quick-dialog, .el-message-box__wrapper'))
}

const handleKeydown = (event: KeyboardEvent) => {
  if (!props.modelValue || event.key !== 'Escape' || event.repeat || event.isComposing) return
  if (hasHigherOverlay()) return
  if (viewerIndex.value !== null) {
    event.preventDefault()
    event.stopPropagation()
    closeZoom()
    return
  }
  event.preventDefault()
  event.stopPropagation()
  handleClose()
}

let keydownBound = false
const bindKeydown = () => {
  if (keydownBound || typeof window === 'undefined') return
  window.addEventListener('keydown', handleKeydown, true)
  keydownBound = true
}

const unbindKeydown = () => {
  if (!keydownBound || typeof window === 'undefined') return
  window.removeEventListener('keydown', handleKeydown, true)
  keydownBound = false
}

watch(
  () => props.modelValue,
  async (open) => {
    if (!open) {
      releaseScroll()
      unbindKeydown()
      closeZoom()
      return
    }
    fillGaps.value = false
    readPageNo.value = null
    bindKeydown()
    filterMode.value = 'all'
    if (props.initialPageId !== null) {
      await nextTick()
      jumpToPage(props.initialPageId)
    }
  },
  { flush: 'post', immediate: true },
)

watch(
  () => summary.value.gapCount,
  (gapCount) => {
    if (gapCount === 0 && filterMode.value === 'missing') {
      filterMode.value = 'all'
    }
  },
)

onBeforeUnmount(() => {
  releaseScroll()
  unbindKeydown()
})
</script>

<template>
  <el-dialog
    v-model="visible"
    class="comic-strip-dialog"
    fullscreen
    append-to-body
    :title="resolvedTitle"
    :close-on-press-escape="false"
    @opened="handleDialogOpened"
    @close="handleClose"
  >
    <template #header>
      <div class="comic-strip-header">
        <div class="comic-strip-header__top">
          <div class="comic-strip-header__titles">
            <h2>{{ resolvedTitle }}</h2>
          </div>

          <div class="comic-strip-header__metrics">
            <form class="comic-strip-jump" @submit.prevent="jumpToNumber">
              <el-input-number
                v-model="readPageNo"
                size="small"
                :min="1"
                :max="Math.max(1, summary.total)"
                :controls="false"
                class="comic-strip-jump__input tabular"
                :placeholder="t('workbench.readAt')"
                :aria-label="t('workbench.readAt')"
              />
              <el-button size="small" native-type="submit">{{ t('workbench.go') }}</el-button>
            </form>
            <el-button
              v-if="summary.unselected"
              size="small"
              :type="fillGaps ? 'primary' : undefined"
              :plain="fillGaps"
              :aria-pressed="fillGaps"
              @click="fillGaps = !fillGaps"
            >
              {{ t('workbench.previewFill') }}
            </el-button>
            <el-button
              v-if="dialogues"
              size="small"
              :type="showWords ? 'primary' : undefined"
              :plain="showWords"
              :aria-pressed="showWords"
              @click="showWords = !showWords"
            >
              {{ t('workbench.showWords') }}
            </el-button>
            <span class="comic-strip-pill tabular">{{ progressText }}</span>
            <span
              v-if="summary.gapCount > 0"
              class="comic-strip-pill comic-strip-pill--gap tabular"
            >
              {{ t('comicStrip.missingCount', { count: summary.gapCount }) }}
            </span>
            <span v-else-if="summary.total > 0" class="comic-strip-pill comic-strip-pill--ready">
              {{ t('comicStrip.allFinalized') }}
            </span>

            <div
              v-if="summary.gapCount > 0"
              class="comic-strip-filter"
              role="group"
              :aria-label="resolvedTitle"
            >
              <button
                type="button"
                class="comic-strip-filter__btn"
                :class="{ 'is-active': filterMode === 'all' }"
                :aria-pressed="filterMode === 'all'"
                @click="filterMode = 'all'"
              >
                {{ t('comicStrip.filterAll') }}
              </button>
              <button
                v-if="summary.selected > 0"
                type="button"
                class="comic-strip-filter__btn"
                :class="{ 'is-active': filterMode === 'selected' }"
                :aria-pressed="filterMode === 'selected'"
                @click="filterMode = 'selected'"
              >
                {{ t('comicStrip.filterSelected') }}
              </button>
              <button
                type="button"
                class="comic-strip-filter__btn"
                :class="{ 'is-active': filterMode === 'missing' }"
                :aria-pressed="filterMode === 'missing'"
                @click="filterMode = 'missing'"
              >
                {{ t('comicStrip.filterMissing') }}
              </button>
            </div>
          </div>
        </div>

        <nav
          v-if="displayedEntries.length > 0"
          class="comic-strip-folio-rail"
          :aria-label="resolvedTitle"
        >
          <button
            v-for="entry in displayedEntries"
            :key="entry.pageId"
            type="button"
            class="comic-strip-folio-btn tabular"
            :class="`comic-strip-folio-btn--${entry.state}`"
            :aria-label="t('comicStrip.jumpTo', { folio: entry.folio })"
            @click="handleFolioJump(entry.pageId)"
          >
            {{ entry.folio }}
          </button>
        </nav>
      </div>
    </template>

    <div ref="stripContainer" class="comic-strip-body">
      <el-empty v-if="displayedEntries.length === 0" :description="t('comicStrip.empty')" />

      <ol v-else class="comic-strip-list">
        <li
          v-for="entry in displayedEntries"
          :key="entry.pageId"
          class="comic-strip-page"
          :class="`comic-strip-page--${entry.state}`"
          :data-strip-page-id="entry.pageId"
        >
          <header class="comic-strip-page__bar">
            <div class="comic-strip-page__meta">
              <PageFolioBadge
                :page-no="entry.pageNo"
                :tone="entry.state === 'selected' ? 'success' : 'warning'"
              />
              <span v-if="entry.summary" class="comic-strip-page__summary">
                {{ entry.summary }}
              </span>
            </div>

            <div class="comic-strip-page__actions">
              <el-button
                v-if="entry.state === 'selected'"
                class="comic-strip-dark-btn"
                size="small"
                :icon="ZoomIn"
                :aria-label="t('comicStrip.zoomPage', { folio: entry.folio })"
                @click="openZoom(entry)"
              >
                {{ t('imageGeneration.quick.preview') }}
              </el-button>
              <el-button
                v-if="entry.state !== 'missing'"
                class="comic-strip-dark-btn"
                size="small"
                @click="handleSelectPage(entry.pageId)"
              >
                {{
                  entry.state === 'selected'
                    ? t('comicStrip.changeFinal')
                    : t('comicStrip.selectNow')
                }}
              </el-button>
            </div>
          </header>

          <button
            v-if="entry.state === 'selected' && entry.imageUrl"
            type="button"
            class="comic-strip-page__art-btn"
            :aria-label="t('comicStrip.zoomPage', { folio: entry.folio })"
            @click="openZoom(entry)"
          >
            <el-image
              :src="thumbnailUrl(entry.imageUrl, 960)"
              :alt="t('imageGeneration.pages.pageLabel', { page: entry.pageNo })"
              fit="contain"
              lazy
            />
          </button>

          <div v-else-if="fillGaps && temporaryImages.get(entry.pageId)" class="comic-strip-temp">
            <strong>{{ t('workbench.temporaryArt') }}</strong>
            <img
              loading="lazy"
              decoding="async"
              :src="thumbnailUrl(temporaryImages.get(entry.pageId), 960) || undefined"
              :alt="t('workbench.page', { n: entry.pageNo })"
            />
          </div>
          <div v-else class="comic-strip-gap">
            <el-icon class="comic-strip-gap__icon" aria-hidden="true">
              <component :is="entry.state === 'unselected' ? Picture : Warning" />
            </el-icon>
            <strong class="comic-strip-gap__title">
              {{
                entry.state === 'unselected'
                  ? t('comicStrip.unselectedTitle')
                  : t('comicStrip.missingTitle')
              }}
            </strong>
            <p v-if="entry.state === 'unselected'" class="comic-strip-gap__hint">
              {{ t('comicStrip.unselectedHint', { count: entry.candidateCount }) }}
            </p>
            <el-button
              v-if="entry.state === 'unselected'"
              type="primary"
              size="small"
              @click="handleSelectPage(entry.pageId)"
            >
              {{ t('comicStrip.selectNow') }}
            </el-button>
          </div>
          <p class="strip-dialogue" v-if="showWords">
            {{ dialogues?.[entry.pageId] || t('workbench.noDialogue') }}
          </p>
        </li>
      </ol>
    </div>

    <template #footer>
      <div class="comic-strip-footer">
        <span class="comic-strip-footer__meta tabular">{{ progressText }}</span>
        <el-button class="comic-strip-dark-btn" @click="handleClose">
          {{ t('comicStrip.close') }}
        </el-button>
      </div>
    </template>
  </el-dialog>

  <el-image-viewer
    v-if="viewerIndex !== null && selectedImageUrls.length > 0"
    :url-list="selectedImageUrls"
    :initial-index="viewerIndex"
    teleported
    @close="closeZoom"
  />
</template>

<style scoped>
:global(.comic-strip-dialog) {
  display: flex;
  flex-direction: column;
  background: var(--c-canvas) !important;
  color: var(--c-ink-primary);
}

:global(.comic-strip-dialog .el-dialog__header) {
  flex-shrink: 0;
  margin-right: 0;
  padding: 14px 20px 12px;
  border-bottom: 1px solid var(--c-border);
  background: var(--c-surface);
}

:global(.comic-strip-dialog .el-dialog__body) {
  flex: 1;
  min-height: 0;
  padding: 20px 16px 32px;
  overflow-y: auto;
  overscroll-behavior: contain;
  background: var(--c-canvas);
}

:global(.comic-strip-dialog .el-dialog__footer) {
  flex-shrink: 0;
  padding: 10px 20px;
  border-top: 1px solid var(--c-border);
  background: var(--c-surface);
}

.comic-strip-header {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-right: 28px;
}

.comic-strip-header__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 16px;
}

.comic-strip-header__titles h2 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 16px;
  font-weight: 600;
}

.comic-strip-header__titles p {
  margin: 2px 0 0;
  color: var(--c-ink-muted);
  font-size: 12px;
}

.comic-strip-header__metrics {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.comic-strip-pill {
  display: inline-flex;
  align-items: center;
  height: 24px;
  padding: 0 9px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-pill);
  background: var(--c-surface-subtle);
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 500;
}

.comic-strip-pill--gap {
  border-color: var(--c-job-suspended-border);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
}

.comic-strip-pill--ready {
  border-color: var(--c-job-succeeded-border);
  background: var(--c-job-succeeded-bg);
  color: var(--c-job-succeeded-fg);
}

.comic-strip-filter {
  display: inline-flex;
  padding: 2px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.comic-strip-filter__btn {
  padding: 4px 10px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--c-ink-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}

.comic-strip-filter__btn.is-active {
  background: var(--c-surface);
  color: var(--c-accent-text);
  font-weight: 600;
  box-shadow: var(--shadow-sheet);
}

.comic-strip-folio-rail {
  display: flex;
  gap: 6px;
  overflow-x: auto;
  padding-bottom: 2px;
}

.comic-strip-folio-btn {
  flex: 0 0 auto;
  min-width: 40px;
  height: 24px;
  padding: 0 7px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface);
  color: var(--c-ink-secondary);
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}

.comic-strip-folio-btn--unselected {
  border-color: var(--c-job-suspended-border);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
}

.comic-strip-folio-btn--missing {
  border-style: dashed;
  border-color: var(--c-job-failed-border);
  background: var(--c-job-failed-bg);
  color: var(--c-job-failed-fg);
}

.comic-strip-folio-btn:hover {
  border-color: var(--c-accent);
  color: var(--c-accent-text);
}

.comic-strip-body {
  max-width: 860px;
  margin: 0 auto;
}

.comic-strip-list {
  display: flex;
  flex-direction: column;
  gap: 20px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.comic-strip-page {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
  overflow: hidden;
  scroll-margin-top: 16px;
}

.comic-strip-page--unselected {
  border-color: var(--c-job-suspended-border);
}

.comic-strip-page--missing {
  border-style: dashed;
  border-color: var(--c-job-failed-border);
}

.comic-strip-page__bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 10px 14px;
  border-bottom: 1px solid var(--c-border);
}

.comic-strip-page__meta {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: 1;
  min-width: 0;
}

.comic-strip-page__summary {
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.45;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.comic-strip-page__actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.comic-strip-page__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.comic-strip-page__art-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  padding: 14px;
  border: 0;
  background: var(--c-surface-subtle);
  cursor: zoom-in;
}

.comic-strip-page__art-btn .el-image {
  width: 100%;
  max-height: min(78dvh, 960px);
}

.comic-strip-gap {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 40px 20px;
  background: var(--c-surface-subtle);
  text-align: center;
}

.comic-strip-gap__icon {
  font-size: 24px;
  color: var(--c-job-suspended-fg);
}

.comic-strip-page--missing .comic-strip-gap__icon {
  color: var(--c-job-failed-fg);
}

.comic-strip-gap__title {
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
}

.comic-strip-gap__hint {
  max-width: 44ch;
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.comic-strip-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  gap: 12px;
}

.comic-strip-footer__meta {
  color: var(--c-ink-secondary);
  font-size: 12px;
}

.comic-strip-jump {
  display: inline-flex;
  gap: 6px;
  align-items: center;
}

.comic-strip-jump__input {
  width: 78px;
}

.comic-strip-temp {
  position: relative;
  padding: 14px;
  background: var(--c-surface-subtle);
  text-align: center;
}

.comic-strip-temp strong {
  position: absolute;
  top: 16px;
  left: 16px;
  border-radius: var(--radius-sm);
  padding: 4px 10px;
  border: 1px solid var(--c-job-suspended-border);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
  font-size: 12px;
}

.comic-strip-temp img {
  display: block;
  margin: auto;
  width: 100%;
  height: min(78dvh, 960px);
  object-fit: contain;
}

.strip-dialogue {
  margin: 0;
  border-top: 1px solid var(--c-border-subtle);
  background: var(--c-surface);
  color: var(--c-ink-secondary);
  font-size: 13px;
  white-space: pre-wrap;
  line-height: 1.65;
  padding: 12px 16px;
}
</style>
