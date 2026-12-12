import { formatPageFolio } from './pageFolio'

export type ComicStripImage = {
  id: number
  object_url?: string | null
}

export type ComicStripPage = {
  page_id: number
  page_no: number
  selected_image_id: number | null
  images: ComicStripImage[]
  summary?: string | null
}

export type ComicStripEntryState = 'selected' | 'unselected' | 'missing'

export type ComicStripEntry = {
  pageId: number
  pageNo: number
  folio: string
  state: ComicStripEntryState
  imageUrl: string | null
  candidateCount: number
  summary: string | null
}

export type ComicStripSummary = {
  total: number
  selected: number
  unselected: number
  missing: number
  gapCount: number
}

/** 按页码升序构造整本连看条目，明确区分已选终稿、已有候选未选终稿与尚未生图三态。 */
export const buildComicStripEntries = (pages: readonly ComicStripPage[]): ComicStripEntry[] => {
  return [...pages]
    .sort((left, right) => left.page_no - right.page_no || left.page_id - right.page_id)
    .map((page) => {
      const images = Array.isArray(page.images) ? page.images : []
      const selected =
        page.selected_image_id !== null
          ? images.find((img) => img.id === page.selected_image_id && Boolean(img.object_url)) ??
            null
          : null
      const state: ComicStripEntryState = selected?.object_url
        ? 'selected'
        : images.length > 0
          ? 'unselected'
          : 'missing'

      return {
        pageId: page.page_id,
        pageNo: page.page_no,
        folio: formatPageFolio(page.page_no),
        state,
        imageUrl: selected?.object_url ?? null,
        candidateCount: images.length,
        summary: page.summary?.trim() || null,
      }
    })
}

/** 汇总整本连看终稿覆盖率与空缺页数量。 */
export const summarizeComicStrip = (entries: readonly ComicStripEntry[]): ComicStripSummary => {
  let selected = 0
  let unselected = 0
  let missing = 0

  for (const entry of entries) {
    if (entry.state === 'selected') selected += 1
    else if (entry.state === 'unselected') unselected += 1
    else missing += 1
  }

  return {
    total: entries.length,
    selected,
    unselected,
    missing,
    gapCount: unselected + missing,
  }
}
