import type { LLMConfigListResponse } from '@/api/settings'
import type { StageStatusItem } from '@/components/workspace/stageStatus'

export type OutlinePanelTab = 'outline' | 'characters' | 'versions'

export const OUTLINE_PANEL_TABS: readonly OutlinePanelTab[] = ['outline', 'characters', 'versions']

export const FOLLOW_BOTTOM_THRESHOLD_PX = 80

export type ScrollMetrics = {
  scrollHeight: number
  scrollTop: number
  clientHeight: number
}

/** 解析大纲右侧面板的 ?tab= 查询参数，未知或空值统一回退到 outline。 */
export const parseOutlineTab = (raw: unknown): OutlinePanelTab => {
  const candidate = Array.isArray(raw) ? raw[0] : raw
  if (candidate === 'outline' || candidate === 'characters' || candidate === 'versions') {
    return candidate
  }
  return 'outline'
}

/** 计算滚动容器距离底部的剩余像素，保证返回非负有限数。 */
export const computeDistanceFromBottom = (metrics: ScrollMetrics): number => {
  if (
    !Number.isFinite(metrics.scrollHeight) ||
    !Number.isFinite(metrics.scrollTop) ||
    !Number.isFinite(metrics.clientHeight)
  ) {
    return 0
  }
  return Math.max(0, metrics.scrollHeight - metrics.scrollTop - metrics.clientHeight)
}

/** 当用户向上滚离底部超过阈值（默认 80px）时暂停自动跟底。 */
export const isScrolledAwayFromBottom = (
  metrics: ScrollMetrics,
  thresholdPx: number = FOLLOW_BOTTOM_THRESHOLD_PX,
): boolean => computeDistanceFromBottom(metrics) > thresholdPx

/** 判断当前生效的 LLM 配置是否具备可调用条件（Ollama 不强求 API Key，其余服务商需配置 Key）。 */
export const isActiveLlmConfigReady = (response: LLMConfigListResponse): boolean => {
  const active =
    response.items.find((item) => item.id === response.active_config_id) ??
    response.items.find((item) => item.is_active) ??
    null
  if (!active) return false
  if (!active.default_model?.trim()) return false
  if (active.provider === 'openai_compatible' && !active.base_url?.trim()) return false
  if (active.provider !== 'ollama' && !active.api_key_set) return false
  return true
}

export type OutlineStageStatusInput = {
  hasOutline: boolean
  characterCount: number
  isConfirmed: boolean
  confirming: boolean
  onConfirm?: () => void
  t: (key: string, named?: Record<string, unknown>, plural?: number) => string
}

/**
 * 构造大纲工作台 StageStatusStrip 条目：
 * 空项目（尚未生成大纲）下「人工确认」显示中性未生成，绝不显示红叉阻塞。
 */
export const buildOutlineStageItems = ({
  hasOutline,
  characterCount,
  isConfirmed,
  confirming,
  onConfirm,
  t,
}: OutlineStageStatusInput): StageStatusItem[] => {
  if (!hasOutline) {
    return [
      {
        key: 'outline',
        label: t('outline.readiness.outline'),
        detail: t('outline.readiness.snapshotMissing'),
        status: 'notStarted',
      },
      {
        key: 'characters',
        label: t('outline.readiness.characters'),
        detail: t('outline.readiness.notGenerated'),
        status: 'notStarted',
      },
      {
        key: 'confirmation',
        label: t('outline.readiness.confirmation'),
        detail: t('outline.readiness.notGenerated'),
        status: 'notStarted',
      },
    ]
  }

  return [
    {
      key: 'outline',
      label: t('outline.readiness.outline'),
      detail: t('outline.readiness.snapshotReady'),
      status: 'ready',
    },
    {
      key: 'characters',
      label: t('outline.readiness.characters'),
      detail: t('outline.readiness.characterCount', { count: characterCount }, characterCount),
      status: characterCount > 0 ? 'ready' : isConfirmed ? 'notRequired' : 'pending',
    },
    {
      key: 'confirmation',
      label: t('outline.readiness.confirmation'),
      detail: isConfirmed
        ? t('outline.panel.confirmed')
        : t('outline.readiness.confirmationPending'),
      status: isConfirmed ? 'ready' : 'pending',
      actionLabel: isConfirmed ? undefined : t('outline.panel.confirm'),
      actionDisabled: confirming,
      onAction: isConfirmed ? undefined : onConfirm,
    },
  ]
}
