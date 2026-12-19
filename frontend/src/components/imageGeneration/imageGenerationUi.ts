import type { RouteLocationRaw } from 'vue-router'

import type { ConsistencyTrack } from '@/api/consistencyEvaluation'
import type { ImageGenerationPage } from '@/api/imageGeneration'
import type { ComicStripPage } from '@/components/workspace/comicStrip'
import type { QuickPickerContext, QuickPickerContextReference } from '@/components/workspace/quickPicker'
import type { StageStatusItem } from '@/components/workspace/stageStatus'

export type ImageGenerationAdvancedTab = 'params' | 'batches'

/** 将单页的只读脚本与实际传图上下文映射为暗室选图弹窗（ComicQuickPicker）所需的 QuickPickerContext。 */
export const buildQuickPickerContextForPage = (
  page: ImageGenerationPage | null,
  translateRole?: (role: string) => string,
): QuickPickerContext | null => {
  if (!page) return null
  const summary = page.script_visual_description?.trim() || null
  const characterAction = page.script_composition?.trim() || null
  const dialogue = page.script_dialogue?.trim() || null

  const references: QuickPickerContextReference[] = []
  const rawRefs = Array.isArray(page.reference_images) ? page.reference_images : []
  rawRefs.forEach((item, index) => {
    const url = item.object_url?.trim() || ''
    if (!url) return
    const roleText = item.role && translateRole ? translateRole(item.role) : item.role || ''
    const parts = [item.slot_label?.trim(), item.label?.trim(), roleText?.trim()].filter(
      (part): part is string => Boolean(part),
    )
    references.push({
      key: `${item.object_id ?? 'url'}-${item.slot_label ?? index}-${index}`,
      url,
      label: parts.join(' · ') || `#${index + 1}`,
    })
  })

  if (!summary && !characterAction && !dialogue && references.length === 0) {
    return null
  }
  return {
    summary,
    characterAction,
    dialogue,
    references,
  }
}

/** 按 P01→Pn 页码升序映射整本连看弹窗所需的页面清单。 */
export const buildComicStripPages = (
  pages: readonly ImageGenerationPage[],
): ComicStripPage[] =>
  [...pages]
    .sort((left, right) => left.page_no - right.page_no || left.page_id - right.page_id)
    .map((page) => ({
      page_id: page.page_id,
      page_no: page.page_no,
      selected_image_id: page.selected_image_id,
      images: page.images.map((img) => ({
        id: img.id,
        object_url: img.object_url,
      })),
      summary: page.script_visual_description?.trim() || null,
    }))

/** 计算整套候选采用将覆盖终稿的页面总数，用于二次确认弹窗提示。 */
export const countTrackAdoptedPages = (track: Pick<ConsistencyTrack, 'image_ids'>): number =>
  Object.keys(track.image_ids ?? {}).length

export type ImageGenerationStageItemsInput = {
  hasTask: boolean
  taskLabel: string
  taskDetail: string
  openScriptsLabel: string
  scriptsLocation: RouteLocationRaw
  totalPages: number
  specReadyPageCount: number
  staleSpecPageCount: number
  specsLabel: string
  specsDetail: string
  specsStaleLabel: string
  specsStaleDetail: string
  openSpecsLabel: string
  goRecompileLabel: string
  imageSpecsLocation: RouteLocationRaw
  hasTool: boolean
  toolLabel: string
  toolDetail: string
  manageToolsLabel: string
  settingsToolsLocation: RouteLocationRaw
  generatedPageCount: number
  selectedImagePageCount: number
  resultsLabel: string
  resultsDetail: string
}

/** 构建漫画出图阶段状态条：存在过期规格时单独透出 stale 状态项与「前往重编」直跳按钮。 */
export const buildImageGenerationStageItems = (
  input: ImageGenerationStageItemsInput,
): StageStatusItem[] => {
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

  if (input.staleSpecPageCount > 0) {
    items.push({
      key: 'specs-stale',
      label: input.specsStaleLabel,
      detail: input.specsStaleDetail,
      status: 'stale',
      to: input.imageSpecsLocation,
      actionLabel: input.goRecompileLabel,
    })
  } else {
    const specsReady = input.totalPages > 0 && input.specReadyPageCount === input.totalPages
    const specsStatus = specsReady
      ? 'ready'
      : input.specReadyPageCount > 0
        ? 'pending'
        : 'blocked'
    items.push({
      key: 'specs',
      label: input.specsLabel,
      detail: input.specsDetail,
      status: specsStatus,
      to: specsReady ? undefined : input.imageSpecsLocation,
      actionLabel: specsReady ? undefined : input.openSpecsLabel,
    })
  }

  items.push({
    key: 'tool',
    label: input.toolLabel,
    detail: input.toolDetail,
    status: input.hasTool ? 'ready' : 'blocked',
    to: input.hasTool ? undefined : input.settingsToolsLocation,
    actionLabel: input.hasTool ? undefined : input.manageToolsLabel,
  })

  const allSelected =
    input.totalPages > 0 && input.selectedImagePageCount === input.totalPages
  items.push({
    key: 'results',
    label: input.resultsLabel,
    detail: input.resultsDetail,
    status: allSelected ? 'ready' : input.generatedPageCount > 0 ? 'info' : 'pending',
  })

  return items
}
