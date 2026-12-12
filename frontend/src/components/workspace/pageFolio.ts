/** 将页码格式化为等宽页码签（默认 P01），非法或空值安全降级为 P--。 */
export const formatPageFolio = (
  pageNo: number | string | null | undefined,
  prefix = 'P',
  padWidth = 2,
): string => {
  const safePad = Number.isFinite(padWidth) && padWidth > 0 ? Math.trunc(padWidth) : 2
  if (typeof pageNo === 'number') {
    if (!Number.isFinite(pageNo) || pageNo < 0) return `${prefix}${'-'.repeat(safePad)}`
    return `${prefix}${String(Math.trunc(pageNo)).padStart(safePad, '0')}`
  }
  if (typeof pageNo === 'string') {
    const trimmed = pageNo.trim()
    if (!trimmed) return `${prefix}${'-'.repeat(safePad)}`
    if (/^\d+$/.test(trimmed)) {
      return `${prefix}${trimmed.padStart(safePad, '0')}`
    }
    return trimmed
  }
  return `${prefix}${'-'.repeat(safePad)}`
}
