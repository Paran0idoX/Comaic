<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import { formatPageFolio } from '@/components/workspace/pageFolio'

// 等宽页码签（如 P01）：复用 surfaces.css 的 .folio-badge，统一 tabular-nums 与语义色变体。
const props = withDefaults(
  defineProps<{
    pageNo: number | string | null | undefined
    prefix?: string
    padWidth?: number
    tone?: 'default' | 'accent' | 'success' | 'warning' | 'danger' | 'dark'
    size?: 'sm' | 'md'
    ariaLabel?: string
  }>(),
  {
    prefix: 'P',
    padWidth: 2,
    tone: 'default',
    size: 'md',
    ariaLabel: undefined,
  },
)

const { t } = useI18n()

const formatted = computed(() => formatPageFolio(props.pageNo, props.prefix, props.padWidth))

const resolvedAriaLabel = computed(() => {
  if (props.ariaLabel) return props.ariaLabel
  if (props.prefix === 'P') {
    const numeric = typeof props.pageNo === 'number' ? props.pageNo : Number(props.pageNo)
    if (Number.isInteger(numeric) && numeric > 0) {
      return t('imageGeneration.pages.pageLabel', { page: numeric })
    }
  }
  return formatted.value
})
</script>

<template>
  <span
    class="folio-badge page-folio-badge tabular"
    :class="[`is-tone-${tone}`, `is-size-${size}`]"
    :aria-label="resolvedAriaLabel"
  >
    {{ formatted }}
  </span>
</template>

<style scoped>
.page-folio-badge.is-size-sm {
  min-width: 32px;
  height: 20px;
  padding: 0 6px;
  font-size: 11px;
}

.page-folio-badge.is-tone-accent {
  border-color: var(--c-accent-border);
  background: var(--c-accent-soft);
  color: var(--c-accent-text);
}

.page-folio-badge.is-tone-success {
  border-color: var(--c-job-succeeded-border);
  background: var(--c-job-succeeded-bg);
  color: var(--c-job-succeeded-fg);
}

.page-folio-badge.is-tone-warning {
  border-color: var(--c-job-suspended-border);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
}

.page-folio-badge.is-tone-danger {
  border-color: var(--c-job-failed-border);
  background: var(--c-job-failed-bg);
  color: var(--c-job-failed-fg);
}

.page-folio-badge.is-tone-dark {
  border-color: var(--c-lightbox-border);
  background: var(--c-lightbox-surface);
  color: var(--c-ink-inverse);
}
</style>
