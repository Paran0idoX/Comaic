<script setup lang="ts">
import {
  ArrowDown,
  ArrowRight,
  CircleCheck,
  Clock,
  InfoFilled,
  Warning,
} from '@element-plus/icons-vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter, type RouteLocationRaw } from 'vue-router'

import {
  summarizeStageItems,
  type StageStatusItem,
  type StageStatusTone,
} from '@/components/workspace/stageStatus'

// 40px 单行阶段状态条：默认保持单行收折并露出最关键的一条行内操作，仅在存在硬阻塞（blocked）时自动展开明细卡。
const props = withDefaults(
  defineProps<{
    title?: string
    readyLabel?: string
    items: StageStatusItem[]
    primaryActionLabel?: string
    primaryActionTo?: RouteLocationRaw | null
    primaryActionDisabled?: boolean
  }>(),
  {
    title: undefined,
    readyLabel: undefined,
    primaryActionLabel: undefined,
    primaryActionTo: null,
    primaryActionDisabled: false,
  },
)

const emit = defineEmits<{
  action: [item: StageStatusItem]
  primaryAction: []
}>()

const router = useRouter()
const { t } = useI18n()

const summary = computed(() => summarizeStageItems(props.items))
const expanded = ref(summary.value.blockedCount > 0)
const popoverVisible = ref(false)

const handlePopoverKeydown = (event: KeyboardEvent) => {
  if (event.key === 'Escape' && popoverVisible.value) {
    popoverVisible.value = false
  }
}

watch(popoverVisible, (open) => {
  if (typeof window === 'undefined') return
  if (open) {
    expanded.value = true
    window.addEventListener('keydown', handlePopoverKeydown)
  } else {
    window.removeEventListener('keydown', handlePopoverKeydown)
  }
})

onBeforeUnmount(() => {
  if (typeof window !== 'undefined') {
    window.removeEventListener('keydown', handlePopoverKeydown)
  }
})

// 仅在出现硬阻塞（blocked）时自动展开明细；全部就绪或无阻塞切换时保持轻盈单行收折，避免每个页面首屏都被 4 张状态卡压低。
watch(
  () => [summary.value.blockedCount > 0, summary.value.allReady] as const,
  ([hasBlocked, allReady], [prevBlocked, prevAllReady]) => {
    if (hasBlocked && !prevBlocked) {
      expanded.value = true
      return
    }
    if (allReady && !prevAllReady) {
      expanded.value = false
      return
    }
    if (!hasBlocked && prevBlocked) {
      expanded.value = false
    }
  },
)

const ATTENTION_PRIORITY: Record<StageStatusTone, number> = {
  blocked: 0,
  stale: 1,
  pending: 2,
  info: 3,
  notStarted: 4,
  ready: 5,
  notRequired: 6,
}

const primaryAttentionItem = computed<StageStatusItem | null>(() => {
  const candidates = props.items.filter(
    (item) => item.status === 'blocked' || item.status === 'stale' || item.status === 'pending',
  )
  if (candidates.length === 0) return null
  return (
    [...candidates].sort(
      (a, b) => ATTENTION_PRIORITY[a.status] - ATTENTION_PRIORITY[b.status],
    )[0] ?? null
  )
})

const summaryHeadline = computed(() => {
  if (customTitle.value) {
    return customTitle.value
  }
  if (summary.value.allReady) {
    return t('stageStatus.allReady')
  }
  // 收折且仅存在单条待处理项时，直接以该项具体明细作为主标题（如“3 页提示词已过期”），避免“1 项已过期 · 3 页提示词已过期”数字打架。
  if (
    !expanded.value &&
    summary.value.attentionCount === 1 &&
    primaryAttentionItem.value?.detail?.trim()
  ) {
    return primaryAttentionItem.value.detail.trim()
  }
  if (rawAttentionBuckets.value.length === 1) {
    return rawAttentionBuckets.value[0]!.text
  }
  if (rawAttentionBuckets.value.length > 1) {
    return t('stageStatus.attentionSummary', { count: summary.value.attentionCount })
  }
  return t('stageStatus.overview')
})

// 收折态单行内联呈现次级明细：当主标题本身已直接使用该明细时不再重复展示。
const collapsedInlineDetail = computed(() => {
  if (expanded.value || summary.value.allReady) return ''
  const item = primaryAttentionItem.value
  if (!item?.detail?.trim()) return ''
  if (!customTitle.value && summary.value.attentionCount === 1) return ''
  return `${item.label}：${item.detail.trim()}`
})

const collapsedActionItem = computed<StageStatusItem | null>(() => {
  if (expanded.value || props.primaryActionLabel) return null
  const candidates = props.items.filter(
    (item) =>
      (item.status === 'blocked' || item.status === 'stale' || item.status === 'pending') &&
      Boolean(item.actionLabel?.trim()),
  )
  if (candidates.length === 0) return null
  return (
    [...candidates].sort(
      (a, b) => ATTENTION_PRIORITY[a.status] - ATTENTION_PRIORITY[b.status],
    )[0] ?? null
  )
})

const toneIcon = (tone: StageStatusTone) => {
  if (tone === 'ready') return CircleCheck
  if (tone === 'blocked' || tone === 'stale') return Warning
  if (tone === 'pending') return Clock
  return InfoFilled
}

type AttentionBadge = {
  key: 'blocked' | 'stale' | 'pending'
  tone: 'blocked' | 'stale' | 'pending'
  text: string
}

const rawAttentionBuckets = computed<AttentionBadge[]>(() => {
  const list: AttentionBadge[] = []
  if (summary.value.blockedCount > 0) {
    list.push({
      key: 'blocked',
      tone: 'blocked',
      text: t('stageStatus.blockedSummary', { count: summary.value.blockedCount }),
    })
  }
  if (summary.value.staleCount > 0) {
    list.push({
      key: 'stale',
      tone: 'stale',
      text: t('stageStatus.staleSummary', { count: summary.value.staleCount }),
    })
  }
  if (summary.value.pendingCount > 0) {
    list.push({
      key: 'pending',
      tone: 'pending',
      text: t('stageStatus.pendingSummary', { count: summary.value.pendingCount }),
    })
  }
  return list
})

const customTitle = computed(() => props.title?.trim() || '')

// 无自定义标题且仅存在单类待处理项时，标题本身已给出该摘要，不再并排重复渲染同文案胶囊。
const attentionBadges = computed<AttentionBadge[]>(() => {
  if (customTitle.value) {
    return rawAttentionBuckets.value
  }
  return rawAttentionBuckets.value.length > 1 ? rawAttentionBuckets.value : []
})

const showReadyNote = computed(() => summary.value.allReady && Boolean(customTitle.value))

const itemDetailText = (item: StageStatusItem) =>
  item.detail?.trim() || t(`stageStatus.statuses.${item.status}`)

const handleItemAction = async (item: StageStatusItem) => {
  if (item.actionDisabled) return
  popoverVisible.value = false
  item.onAction?.()
  emit('action', item)
  if (item.to) {
    await router.push(item.to)
  }
}

const handlePrimaryAction = async () => {
  if (props.primaryActionDisabled) return
  popoverVisible.value = false
  emit('primaryAction')
  if (props.primaryActionTo) {
    await router.push(props.primaryActionTo)
  }
}
</script>

<template>
  <el-popover
    v-model:visible="popoverVisible"
    trigger="click"
    placement="bottom-start"
    :width="400"
    popper-class="workspace-status-pop workspace-pop"
    @show="expanded = true"
  >
    <template #reference>
      <button
        type="button"
        class="workspace-status"
        :class="{
          clear: summary.allReady,
          'is-blocked': summary.blockedCount > 0,
        }"
        :aria-expanded="popoverVisible"
        :title="t('workbench.statusHint')"
      >
        <i class="workspace-status__dot" aria-hidden="true" />
        <span class="workspace-status__label tabular">{{
          summary.allReady
            ? readyLabel || t('workbench.ready')
            : summary.blockedCount && primaryAttentionItem
              ? primaryAttentionItem.label + ' · ' + t('stageStatus.statuses.blocked')
              : summary.attentionCount
                ? t('workbench.attention', { n: summary.attentionCount })
                : t('workbench.status')
        }}</span>
        <el-icon class="workspace-status__chevron" aria-hidden="true">
          <ArrowDown />
        </el-icon>
      </button>
    </template>
    <section class="stage-strip" :class="`stage-strip--${summary.overallTone}`">
      <div class="stage-strip__bar">
        <div class="stage-strip__toggle">
          <el-icon class="stage-strip__lead-icon" aria-hidden="true">
            <component :is="toneIcon(summary.overallTone)" />
          </el-icon>
          <span class="stage-strip__headline" aria-live="polite">{{ summaryHeadline }}</span>
          <span
            v-for="badge in attentionBadges"
            :key="badge.key"
            class="stage-strip__pill tabular"
            :class="`stage-strip__pill--${badge.tone}`"
          >
            {{ badge.text }}
          </span>
          <span v-if="showReadyNote" class="stage-strip__ready-note">
            {{ t('stageStatus.statuses.ready') }}
          </span>
          <span v-if="collapsedInlineDetail" class="stage-strip__inline-detail tabular">
            {{ collapsedInlineDetail }}
          </span>
        </div>

        <div
          v-if="$slots.actions || primaryActionLabel || collapsedActionItem"
          class="stage-strip__bar-actions"
        >
          <slot name="actions" />
          <el-button
            v-if="!$slots.actions && collapsedActionItem"
            link
            type="primary"
            size="small"
            :disabled="collapsedActionItem.actionDisabled"
            @click="handleItemAction(collapsedActionItem)"
          >
            <span>{{ collapsedActionItem.actionLabel }}</span>
            <el-icon class="stage-strip__action-icon" aria-hidden="true"><ArrowRight /></el-icon>
          </el-button>
          <el-button
            v-if="primaryActionLabel"
            size="small"
            plain
            :disabled="primaryActionDisabled"
            @click="handlePrimaryAction"
          >
            <span>{{ primaryActionLabel }}</span>
            <el-icon class="stage-strip__action-icon" aria-hidden="true"><ArrowRight /></el-icon>
          </el-button>
        </div>
      </div>

      <ul v-if="items.length > 0" class="stage-strip__list">
        <li
          v-for="item in items"
          :key="item.key"
          class="stage-strip__item"
          :class="`stage-strip__item--${item.status}`"
        >
          <el-icon class="stage-strip__item-icon" aria-hidden="true">
            <component :is="toneIcon(item.status)" />
          </el-icon>
          <div class="stage-strip__item-copy">
            <strong class="stage-strip__item-label">{{ item.label }}</strong>
            <span class="stage-strip__item-detail tabular">{{ itemDetailText(item) }}</span>
          </div>
          <el-button
            v-if="item.actionLabel"
            link
            type="primary"
            size="small"
            :disabled="item.actionDisabled"
            @click="handleItemAction(item)"
          >
            <span>{{ item.actionLabel }}</span>
            <el-icon class="stage-strip__action-icon" aria-hidden="true"><ArrowRight /></el-icon>
          </el-button>
        </li>
      </ul>
    </section>
  </el-popover>
</template>

<style scoped>
.workspace-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 30px;
  padding: 0 10px;
  border: 1px solid var(--c-job-suspended-border);
  border-radius: var(--radius-pill);
  background: var(--c-job-suspended-bg);
  color: var(--c-job-suspended-fg);
  font-family: var(--font-sans);
  font-size: 12px;
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition:
    background-color 140ms ease,
    border-color 140ms ease,
    color 140ms ease;
}

.workspace-status:hover {
  border-color: var(--c-job-suspended-fg);
}

.workspace-status.is-blocked {
  border-color: var(--c-job-failed-border);
  background: var(--c-job-failed-bg);
  color: var(--c-job-failed-fg);
}

.workspace-status.is-blocked:hover {
  border-color: var(--c-job-failed-fg);
}

.workspace-status.clear {
  border-color: var(--c-job-succeeded-border);
  background: var(--c-job-succeeded-bg);
  color: var(--c-job-succeeded-fg);
}

.workspace-status.clear:hover {
  border-color: var(--c-job-succeeded-fg);
}

.workspace-status__dot {
  width: 6px;
  height: 6px;
  flex: 0 0 auto;
  border-radius: 50%;
  background: currentColor;
}

.workspace-status__chevron {
  flex: 0 0 auto;
  font-size: 12px;
  opacity: 0.85;
}

.stage-strip {
  overflow: hidden;
  min-width: 0;
  border-radius: var(--radius-lg);
}

.stage-strip--blocked {
  border-color: var(--c-job-failed-border);
}

.stage-strip--stale,
.stage-strip--pending {
  border-color: var(--c-job-suspended-border);
}

.stage-strip--ready {
  border-color: var(--c-job-succeeded-border);
}

/* 固定 40px 单行紧凑状态条，保证不挤压工作台首屏视口。 */
.stage-strip__bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  min-height: 40px;
  padding: 4px 12px;
  min-width: 0;
}

.stage-strip--blocked .stage-strip__bar {
  background: var(--c-job-failed-bg);
}

.stage-strip--stale .stage-strip__bar,
.stage-strip--pending .stage-strip__bar {
  background: var(--c-job-suspended-bg);
}

.stage-strip--ready .stage-strip__bar {
  background: var(--c-job-succeeded-bg);
}

.stage-strip--info .stage-strip__bar {
  background: var(--c-surface-subtle);
}

.stage-strip__toggle {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 1 1 auto;
  min-width: 0;
  min-height: 30px;
  padding: 2px 4px;
  color: var(--c-ink-primary);
  text-align: left;
}

.stage-strip__lead-icon {
  flex: 0 0 auto;
  font-size: 14px;
}

.stage-strip--blocked .stage-strip__lead-icon {
  color: var(--c-job-failed-fg);
}

.stage-strip--stale .stage-strip__lead-icon,
.stage-strip--pending .stage-strip__lead-icon {
  color: var(--c-job-suspended-fg);
}

.stage-strip--ready .stage-strip__lead-icon {
  color: var(--c-job-succeeded-fg);
}

.stage-strip--info .stage-strip__lead-icon {
  color: var(--c-accent-text);
}

.stage-strip__headline {
  font-size: 13px;
  font-weight: 600;
  line-height: 1.3;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stage-strip__pill {
  display: inline-flex;
  align-items: center;
  flex: 0 0 auto;
  height: 20px;
  padding: 0 7px;
  border-radius: var(--radius-pill);
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
}

.stage-strip__pill--blocked {
  color: var(--c-job-failed-fg);
  background: var(--c-surface);
  border: 1px solid var(--c-job-failed-border);
}

.stage-strip__pill--stale,
.stage-strip__pill--pending {
  color: var(--c-job-suspended-fg);
  background: var(--c-surface);
  border: 1px solid var(--c-job-suspended-border);
}

.stage-strip__ready-note {
  flex: 0 0 auto;
  color: var(--c-job-succeeded-fg);
  font-size: 12px;
  font-weight: 500;
}

.stage-strip__inline-detail {
  min-width: 0;
  color: var(--c-ink-secondary);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stage-strip__chevron {
  flex: 0 0 auto;
  margin-left: 2px;
  font-size: 13px;
  color: var(--c-ink-muted);
}

.stage-strip__toggle-hint {
  flex: 0 0 auto;
  color: var(--c-ink-muted);
  font-size: 12px;
}

.stage-strip__bar-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  flex-shrink: 0;
}

.stage-strip__bar-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.stage-strip__action-icon {
  margin-left: 3px;
  font-size: 13px;
}

.stage-strip__list {
  display: grid;
  grid-template-columns: 1fr;
  gap: 0;
  margin: 0;
  padding: 0;
  list-style: none;
  border-top: 1px solid var(--c-border);
  background: var(--c-surface);
}

.stage-strip__item {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  padding: 10px 14px;
  background: var(--c-surface);
  border-bottom: 1px solid var(--c-border-subtle);
}

.stage-strip__item:last-child {
  border-bottom: 0;
}

.stage-strip__item-icon {
  flex: 0 0 auto;
  font-size: 14px;
  color: var(--c-ink-muted);
}

.stage-strip__item--ready .stage-strip__item-icon {
  color: var(--c-job-succeeded-fg);
}

.stage-strip__item--blocked .stage-strip__item-icon {
  color: var(--c-job-failed-fg);
}

.stage-strip__item--stale .stage-strip__item-icon,
.stage-strip__item--pending .stage-strip__item-icon {
  color: var(--c-job-suspended-fg);
}

.stage-strip__item--info .stage-strip__item-icon {
  color: var(--c-accent-text);
}

.stage-strip__item-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  flex: 1;
  min-width: 0;
}

.stage-strip__item-label {
  color: var(--c-ink-primary);
  font-size: 12px;
  font-weight: 600;
  line-height: 1.35;
}

.stage-strip__item-detail {
  color: var(--c-ink-secondary);
  font-size: 12px;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

@media (max-width: 767.98px) {
  .stage-strip__bar {
    flex-wrap: wrap;
    padding: 6px 10px;
  }

  .stage-strip__inline-detail,
  .stage-strip__toggle-hint {
    display: none;
  }

  .stage-strip__bar-actions {
    width: 100%;
    justify-content: flex-end;
  }
}
</style>
