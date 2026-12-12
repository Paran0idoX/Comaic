import type { RouteLocationRaw } from 'vue-router'

export type StageStatusTone =
  | 'ready'
  | 'pending'
  | 'blocked'
  | 'stale'
  | 'info'
  | 'notStarted'
  | 'notRequired'

export type StageStatusItem = {
  key: string
  label: string
  detail?: string
  status: StageStatusTone
  to?: RouteLocationRaw
  actionLabel?: string
  actionDisabled?: boolean
  onAction?: () => void
}

export type StageStatusSummary = {
  blockedCount: number
  staleCount: number
  pendingCount: number
  attentionCount: number
  hasAttention: boolean
  allReady: boolean
  overallTone: 'blocked' | 'stale' | 'pending' | 'ready' | 'info'
  attentionItems: StageStatusItem[]
}

export const isAttentionStatus = (status: StageStatusTone): boolean =>
  status === 'blocked' || status === 'stale' || status === 'pending'

/** 聚合阶段检查条目：只要存在阻塞、过期或待办项即自动展开；全部就绪则自动收折为 40px 单行状态条。 */
export const summarizeStageItems = (items: readonly StageStatusItem[]): StageStatusSummary => {
  let blockedCount = 0
  let staleCount = 0
  let pendingCount = 0
  const attentionItems: StageStatusItem[] = []

  for (const item of items) {
    if (item.status === 'blocked') {
      blockedCount += 1
      attentionItems.push(item)
    } else if (item.status === 'stale') {
      staleCount += 1
      attentionItems.push(item)
    } else if (item.status === 'pending') {
      pendingCount += 1
      attentionItems.push(item)
    }
  }

  const attentionCount = blockedCount + staleCount + pendingCount
  const hasAttention = attentionCount > 0
  const allReady =
    !hasAttention &&
    items.length > 0 &&
    items.every((item) => item.status === 'ready' || item.status === 'notRequired')

  const overallTone: StageStatusSummary['overallTone'] =
    blockedCount > 0
      ? 'blocked'
      : staleCount > 0
        ? 'stale'
        : pendingCount > 0
          ? 'pending'
          : allReady
            ? 'ready'
            : 'info'

  return {
    blockedCount,
    staleCount,
    pendingCount,
    attentionCount,
    hasAttention,
    allReady,
    overallTone,
    attentionItems,
  }
}
