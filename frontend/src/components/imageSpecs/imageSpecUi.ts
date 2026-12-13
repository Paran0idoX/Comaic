import type { RouteLocationRaw } from 'vue-router'

import type { ImagePromptType, ImageSpec } from '@/api/imageSpecs'
import type { StageStatusItem } from '@/components/workspace/stageStatus'

export const IMAGE_SPEC_PROMPT_TYPE_ORDER: readonly ImagePromptType[] = [
  'tag',
  'natural_language',
  'hybrid',
]

export type ImageSpecDrawerSection = 'config' | 'presets'

/** 解析或规整提示词格式，默认展示更易阅读的描述式（natural_language）。 */
export const parsePromptType = (value: unknown): ImagePromptType => {
  if (value === 'tag' || value === 'natural_language' || value === 'hybrid') {
    return value
  }
  return 'natural_language'
}

/** 按全局所选格式在单页规格列表中定位对应条目，缺失时返回 null 以便页面显式提示。 */
export const resolvePageSpecForType = (
  pageSpecs: readonly ImageSpec[],
  promptType: ImagePromptType,
): ImageSpec | null => pageSpecs.find((spec) => spec.prompt_type === promptType) ?? null

export type AutoOpenSpecDrawerParams = {
  specsCount: number
  compilationActive: boolean
  submitting: boolean
  hasValidTask: boolean
  targetUnavailable: boolean
  legacyLocation: boolean
  dismissedForTask: boolean
  llmConfigMissing?: boolean
}

/** 仅当已选中有效脚本任务、尚无已编译规格、无活跃编译且已配置 LLM 时自动展开编译配置抽屉。 */
export const shouldAutoOpenSpecConfigDrawer = (params: AutoOpenSpecDrawerParams): boolean =>
  params.hasValidTask &&
  !params.targetUnavailable &&
  !params.legacyLocation &&
  !params.compilationActive &&
  !params.submitting &&
  !params.dismissedForTask &&
  !params.llmConfigMissing &&
  params.specsCount === 0

export type ImageSpecStageItemsInput = {
  hasTask: boolean
  taskDetail: string
  taskLabel: string
  openScriptsLabel: string
  scriptsLocation: RouteLocationRaw
  llmMissing: boolean
  llmLabel: string
  llmMissingDetail: string
  openSettingsLabel: string
  settingsLlmLocation: RouteLocationRaw
  presetsReady: boolean
  presetsLabel: string
  presetsDetail: string
  managePresetsLabel: string
  onManagePresets: () => void
  totalPages: number
  validSpecPageCount: number
  staleSpecPageCount: number
  staleLabel: string
  staleDetail: string
  recompileStaleLabel: string
  canCompile: boolean
  onRecompileStale: () => void
  resultLabel: string
  resultDetail: string
}

/** 构建生图准备阶段状态条：全部就绪时收敛为 ready 自动收折，存在过期页时显式提供「仅重编过期页」入口。 */
export const buildImageSpecStageItems = (input: ImageSpecStageItemsInput): StageStatusItem[] => {
  const items: StageStatusItem[] = [
    {
      key: 'task',
      label: input.taskLabel,
      detail: input.taskDetail,
      status: input.hasTask ? 'ready' : 'blocked',
      to: input.hasTask ? undefined : input.scriptsLocation,
      actionLabel: input.hasTask ? undefined : input.openScriptsLabel,
    },
  ]

  if (input.llmMissing) {
    items.push({
      key: 'llm',
      label: input.llmLabel,
      detail: input.llmMissingDetail,
      status: 'blocked',
      to: input.settingsLlmLocation,
      actionLabel: input.openSettingsLabel,
    })
  }

  items.push({
    key: 'presets',
    label: input.presetsLabel,
    detail: input.presetsDetail,
    status: input.presetsReady ? 'ready' : 'blocked',
    actionLabel: input.presetsReady ? undefined : input.managePresetsLabel,
    onAction: input.presetsReady ? undefined : input.onManagePresets,
  })

  if (input.staleSpecPageCount > 0) {
    items.push({
      key: 'stale',
      label: input.staleLabel,
      detail: input.staleDetail,
      status: 'stale',
      actionLabel: input.recompileStaleLabel,
      actionDisabled: !input.canCompile,
      onAction: input.onRecompileStale,
    })
  } else {
    const allPagesReady =
      input.hasTask && input.totalPages > 0 && input.validSpecPageCount === input.totalPages
    items.push({
      key: 'result',
      label: input.resultLabel,
      detail: input.resultDetail,
      status: allPagesReady ? 'ready' : 'pending',
    })
  }

  return items
}
