<script setup lang="ts">
import { WarningFilled } from '@element-plus/icons-vue'
import { useI18n } from 'vue-i18n'

import type { ScriptPageReviewAnnotation } from '@/api/scripts'

defineProps<{
  annotations: readonly ScriptPageReviewAnnotation[]
  compact?: boolean
}>()

const { t } = useI18n()
</script>

<template>
  <div
    v-if="annotations.length > 0"
    class="review-annotation-list"
    :class="{ 'review-annotation-list--compact': compact }"
    role="alert"
  >
    <article
      v-for="(item, index) in annotations"
      :key="`${item.rule_id}-${item.source_path ?? index}`"
      class="review-annotation"
    >
      <header class="review-annotation__head">
        <span class="review-annotation__rule">
          <el-icon class="review-annotation__icon" aria-hidden="true">
            <WarningFilled />
          </el-icon>
          <span>{{ item.rule_name || item.rule_id }}</span>
        </span>
        <code v-if="item.source_path" class="review-annotation__pointer">
          {{ item.source_path }}
        </code>
      </header>

      <p v-if="item.reason" class="review-annotation__reason">{{ item.reason }}</p>

      <p v-if="item.quote" class="review-annotation__quote">
        <span class="review-annotation__label">{{ t('scripts.annotations.quoteLabel') }}</span>
        <span>{{ item.quote }}</span>
      </p>

      <div v-if="item.revision_suggestions.length > 0" class="review-annotation__suggestions">
        <span class="review-annotation__label">{{ t('scripts.annotations.suggestionLabel') }}</span>
        <ul>
          <li v-for="(suggestion, sIdx) in item.revision_suggestions" :key="`${item.rule_id}-s-${sIdx}`">
            {{ suggestion }}
          </li>
        </ul>
      </div>
    </article>
  </div>
</template>

<style scoped>
.review-annotation-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: 100%;
  margin-top: 6px;
}

.review-annotation {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  border: 1px solid var(--c-job-failed-border);
  border-left: 3px solid var(--c-job-failed-fg);
  border-radius: var(--radius-sm);
  background: var(--c-job-failed-bg);
  color: var(--c-ink-primary);
  font-size: 12px;
  line-height: 1.5;
}

.review-annotation-list--compact .review-annotation {
  padding: 8px 10px;
}

.review-annotation__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px 8px;
}

.review-annotation__rule {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--c-job-failed-fg);
  font-weight: 600;
}

.review-annotation__icon {
  font-size: 14px;
  flex: 0 0 auto;
}

.review-annotation__pointer {
  padding: 1px 6px;
  border: 1px solid var(--c-job-failed-border);
  border-radius: var(--radius-sm);
  background: var(--c-surface);
  color: var(--c-ink-secondary);
  font-family: var(--font-mono);
  font-size: 11px;
  overflow-wrap: anywhere;
}

.review-annotation__reason {
  margin: 0;
  color: var(--c-ink-primary);
  overflow-wrap: anywhere;
}

.review-annotation__quote {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  margin: 0;
  padding: 4px 8px;
  border-radius: var(--radius-sm);
  background: var(--c-surface);
  color: var(--c-ink-secondary);
  overflow-wrap: anywhere;
}

.review-annotation__label {
  color: var(--c-ink-muted);
  font-size: 11px;
  font-weight: 600;
  flex: 0 0 auto;
}

.review-annotation__suggestions {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.review-annotation__suggestions ul {
  margin: 0;
  padding-left: 16px;
  color: var(--c-ink-primary);
}

.review-annotation__suggestions li {
  overflow-wrap: anywhere;
}
</style>
