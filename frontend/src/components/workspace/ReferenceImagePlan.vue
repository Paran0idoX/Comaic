<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import {
  buildKeyedReferenceItems,
  buildReferencePlanAlt,
  type ReferencePlanData,
  type ReferencePlanItem,
} from '@/components/workspace/referencePlan'
import { thumbnailUrl } from '@/utils/imageUrl'

const props = defineProps<{ plan: unknown; actual?: boolean }>()
const { t, te } = useI18n()

const value = computed<ReferencePlanData>(() =>
  props.plan && typeof props.plan === 'object' ? (props.plan as ReferencePlanData) : {},
)

const keyedItems = computed(() => buildKeyedReferenceItems(value.value.items, 'items'))
const keyedOmitted = computed(() => buildKeyedReferenceItems(value.value.omitted, 'omitted'))
const keyedFallbacks = computed(() => buildKeyedReferenceItems(value.value.fallbacks, 'fallbacks'))

const source = (item: ReferencePlanItem) =>
  item.object_url || (item.object_id ? `/api/objects/${item.object_id}/content` : '')

const reason = (item: ReferencePlanItem) => {
  const key = `referenceInputs.${item.reason_code?.split('.').pop()}`
  return item.reason_code && te(key) ? t(key, item.reason_params ?? {}) : item.reason ?? ''
}

const purposeText = (purpose?: string) => {
  const normalized = purpose || 'identity'
  const key = `referenceInputs.${normalized}`
  return te(key) ? t(key) : normalized
}

const roleText = (role?: string) => {
  if (!role) return undefined
  const key = `visualSettings.roleLabels.${role}`
  return te(key) ? t(key) : role
}

const imageAlt = (item: ReferencePlanItem, orderNumber: number) =>
  buildReferencePlanAlt(item, orderNumber, {
    purposeLabel: purposeText(item.purpose),
    roleLabel: roleText(item.role),
    orderLabel: t('referenceInputs.order', { order: orderNumber }),
  })
</script>

<template>
  <section class="reference-plan">
    <h3>{{ t(actual ? 'referenceInputs.actual' : 'referenceInputs.planned') }}</h3>
    <el-alert
      v-if="actual && value.order_known !== true"
      type="info"
      :closable="false"
      :title="t('referenceInputs.historical')"
    />
    <template v-else>
      <p v-if="actual && value.capacity !== undefined" class="reference-capacity tabular">
        {{ t('referenceInputs.capacity', { count: value.capacity }) }}
      </p>
      <div v-if="keyedItems.length" class="reference-grid">
        <article v-for="entry in keyedItems" :key="entry.key" class="reference-item">
          <el-image
            v-if="source(entry.item)"
            :src="thumbnailUrl(source(entry.item), 480)"
            :alt="imageAlt(entry.item, entry.orderNumber)"
            :preview-src-list="[source(entry.item)]"
            lazy
            preview-teleported
            fit="contain"
          >
            <template #error>
              <span>{{ t('referenceInputs.file_unavailable') }}</span>
            </template>
          </el-image>
          <div class="reference-item__body">
            <el-tag size="small" class="tabular">
              {{ t('referenceInputs.order', { order: entry.orderNumber }) }}
            </el-tag>
            <strong>{{ entry.item.owner?.name || entry.item.owner?.key }}</strong>
            <p>
              {{ purposeText(entry.item.purpose)
              }}<template v-if="entry.item.role">
                · {{ roleText(entry.item.role) }}
              </template>
            </p>
            <p v-if="reason(entry.item)">{{ reason(entry.item) }}</p>
          </div>
        </article>
      </div>
      <p v-else class="reference-empty">
        {{ t(actual ? 'referenceInputs.actualEmpty' : 'referenceInputs.empty') }}
      </p>
      <div v-if="keyedOmitted.length" class="reference-notes">
        <h4>{{ t('referenceInputs.omitted') }}</h4>
        <p v-for="entry in keyedOmitted" :key="entry.key">
          {{ entry.item.owner?.name || entry.item.owner?.key
          }}<template v-if="entry.item.role"> · {{ roleText(entry.item.role) }}</template> · {{ reason(entry.item) }}
        </p>
      </div>
      <div v-if="keyedFallbacks.length" class="reference-notes">
        <h4>{{ t('referenceInputs.fallbacks') }}</h4>
        <p v-for="entry in keyedFallbacks" :key="entry.key">
          {{ entry.item.owner?.name || entry.item.owner?.key }} · {{ reason(entry.item) }}
        </p>
      </div>
    </template>
  </section>
</template>

<style scoped>
.reference-plan {
  min-width: 0;
  margin: 16px 0;
  padding: 0 20px;
}

.reference-plan h3 {
  margin: 0 0 12px;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
}

.reference-capacity {
  margin: 0 0 10px;
  color: var(--c-ink-secondary);
  font-size: 13px;
}

.reference-empty {
  margin: 0;
  color: var(--c-ink-muted);
  font-size: 13px;
}

.reference-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 230px), 320px));
  gap: 12px;
  min-width: 0;
}

.reference-item {
  display: flex;
  gap: 12px;
  min-width: 0;
  padding: 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.reference-item__body {
  flex: 1;
  min-width: 0;
}

.reference-item .el-image {
  width: 88px;
  height: 112px;
  flex-shrink: 0;
  border-radius: var(--radius-sm);
  background: var(--c-surface-subtle);
}

.reference-item strong {
  display: block;
  margin-top: 6px;
  color: var(--c-ink-primary);
  overflow-wrap: anywhere;
}

.reference-item p {
  margin: 6px 0;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.reference-notes {
  min-width: 0;
  margin-top: 12px;
  color: var(--c-ink-secondary);
  font-size: 13px;
}

.reference-notes h4 {
  margin: 0 0 6px;
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
}

.reference-notes p {
  margin: 4px 0;
  overflow-wrap: anywhere;
}

@media (max-width: 767.98px) {
  .reference-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
