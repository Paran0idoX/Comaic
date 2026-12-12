export type ReferencePlanItem = {
  order?: number
  label?: string
  asset_id?: number
  id?: number
  object_id?: number | null
  object_url?: string | null
  role?: string
  purpose?: string
  reason?: string
  reason_code?: string
  reason_params?: Record<string, string | number>
  owner?: { category?: string; key?: string; name?: string }
}

export type ReferencePlanData = {
  order_known?: boolean
  capacity?: number
  items?: ReferencePlanItem[]
  omitted?: ReferencePlanItem[]
  fallbacks?: ReferencePlanItem[]
}

export type KeyedReferencePlanItem = {
  key: string
  item: ReferencePlanItem
  orderNumber: number
}

/** 基于业务标识生成稳定 Vue key，并对同标识重复条目用出现次序去重，避免直接使用数组 index。 */
export const buildKeyedReferenceItems = (
  items: readonly ReferencePlanItem[] | undefined,
  scope: 'items' | 'omitted' | 'fallbacks',
): KeyedReferencePlanItem[] => {
  if (!items?.length) return []
  const seen = new Map<string, number>()

  return items.map((item, position) => {
    const baseParts = [
      scope,
      item.asset_id !== undefined ? `asset-${item.asset_id}` : null,
      item.id !== undefined ? `id-${item.id}` : null,
      item.object_id !== undefined && item.object_id !== null ? `obj-${item.object_id}` : null,
      item.owner?.category || null,
      item.owner?.key || item.owner?.name || null,
      item.role || null,
      item.purpose || null,
      item.reason_code || item.reason || null,
      item.order !== undefined ? `ord-${item.order}` : null,
    ].filter(Boolean)

    const baseKey = baseParts.length > 1 ? baseParts.join(':') : `${scope}:anonymous`
    const count = (seen.get(baseKey) ?? 0) + 1
    seen.set(baseKey, count)

    return {
      key: count === 1 ? baseKey : `${baseKey}#${count}`,
      item,
      orderNumber: item.order ?? position + 1,
    }
  })
}

/** 构造具备语义的参考图 alt 文案，覆盖归属名称、用途角色与序位回退。 */
export const buildReferencePlanAlt = (
  item: ReferencePlanItem,
  orderNumber: number,
  labels: {
    ownerFallback?: string
    purposeLabel?: string
    roleLabel?: string
    orderLabel: string
  },
): string => {
  const owner = item.owner?.name || item.owner?.key || labels.ownerFallback || ''
  const detail = labels.roleLabel || labels.purposeLabel || ''
  const parts = [owner, detail].filter(Boolean)
  return parts.length > 0 ? parts.join(' · ') : labels.orderLabel || `#${orderNumber}`
}
