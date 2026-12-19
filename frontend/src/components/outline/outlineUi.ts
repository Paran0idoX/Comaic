import type {
  OutlineReferencedScript,
  OutlineVersion,
  ProjectCharacterUsage,
} from '@/api/outline'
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

export type TranslateFn = (
  key: string,
  named?: Record<string, unknown>,
  plural?: number,
) => string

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

/** 判断大纲版本编辑保存时是否必须生成新版本（已确认或已被剧本引用时禁止原地覆盖）。 */
export const shouldForceNewOutlineVersion = (version: OutlineVersion | null): boolean => {
  if (!version) return false
  return Boolean(version.confirmed_at) || (version.referenced_scripts?.length ?? 0) > 0
}

/** 计算下一个手动保存生成的大纲版本号（取历史最大版本号 + 1）。 */
export const getNextOutlineVersionNo = (versions: readonly OutlineVersion[]): number =>
  versions.reduce((max, item) => Math.max(max, item.version_no), 0) + 1

/** 格式化引用当前大纲版本的剧本标题列表。 */
export const formatReferencedScriptTitles = (
  scripts: readonly OutlineReferencedScript[],
  t: TranslateFn,
): string => {
  const separator = t('outline.panel.listSeparator')
  return scripts
    .map((script) => t('outline.panel.scriptTitleQuote', { title: script.title }))
    .join(separator)
}

/** 格式化角色被引用的剧本及分段列表，供删除/归档二次确认展示。 */
export const formatCharacterUsageSummary = (
  usage: ProjectCharacterUsage,
  t: TranslateFn,
): string => {
  const separator = t('outline.panel.listSeparator')
  return usage.scripts
    .map((script) => {
      const quoted = t('outline.panel.scriptTitleQuote', { title: script.title })
      if (!script.section_nos || script.section_nos.length === 0) {
        return quoted
      }
      const sections = script.section_nos
        .map((no) => {
          const formatted = t('workbench.section', { n: no })
          return formatted === 'workbench.section' ? `S${no}` : formatted
        })
        .join(separator)
      return t('outline.characters.usageScriptEntry', {
        title: quoted,
        sections,
      })
    })
    .join(separator)
}

/** 从 409 outline.character_in_use 错误对象提取结构化引用参数（兼容 payload.detail.params 与 params）。 */
export const extractCharacterInUseParams = (
  error: unknown,
): { bindingCount: number; scriptTitles: string[] } | null => {
  if (!error || typeof error !== 'object') return null
  const record = error as Record<string, unknown>
  const payload = record.payload as Record<string, unknown> | undefined
  const detail = payload?.detail as Record<string, unknown> | undefined
  const params = (record.params ?? detail?.params ?? payload?.params) as
    | Record<string, unknown>
    | undefined
  if (!params || typeof params !== 'object') return null
  const bindingCount = Number(params.binding_count)
  const rawTitles = Array.isArray(params.script_titles) ? params.script_titles : []
  const scriptTitles = rawTitles.filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
  if (!Number.isFinite(bindingCount) && scriptTitles.length === 0) return null
  return {
    bindingCount: Number.isFinite(bindingCount) ? bindingCount : scriptTitles.length,
    scriptTitles,
  }
}

export type OutlineStageStatusInput = {
  hasOutline: boolean
  characterCount: number
  isConfirmed: boolean
  confirming: boolean
  onConfirm?: () => void
  onOpenCharacters?: () => void
  t: TranslateFn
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
  onOpenCharacters,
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
        actionLabel: onOpenCharacters ? t('outline.readiness.setupCharacters') : undefined,
        onAction: onOpenCharacters,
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
      actionLabel:
        characterCount > 0
          ? t('outline.readiness.viewCharacters')
          : t('outline.readiness.setupCharacters'),
      onAction: onOpenCharacters,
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
