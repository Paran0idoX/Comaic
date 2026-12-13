import type { ReferenceCategory, ReferenceRole } from '@/api/references'
import type { OutfitVariant, VisualAsset } from '@/api/visualSettings'

/** 同名服装可能拥有不同配件；选择时展示差异，不按名称合并独立造型。 */
export const outfitLabel = (outfit: OutfitVariant): string =>
  [outfit.name, `v${outfit.version}`, ...(outfit.accessories || []).filter(value => typeof value === 'string')].join(' · ')

export const REFERENCE_ROLES: Record<ReferenceCategory, ReferenceRole[]> = {
  character: ['identity_face', 'identity_full_body', 'identity_side', 'identity_back'],
  scene: ['scene_master'], prop: ['prop_reference'],
}
export type ReferenceOwner = {
  key: string; category: ReferenceCategory; name: string; characterId: number | null
  subjectId: number | null; description: string; negativeConstraints: string
  sceneVersionId?: number | null
}

/** 快速选图只传展示数据和明确的确认目标，弹窗不负责请求或改变素材归属。 */
export type QuickReferenceImage = {
  key: string; imageUrl: string | null; label: string; applicability: string | null
  approved: boolean; canApprove: boolean
  target: { kind: 'asset'; id: number } | { kind: 'image'; id: number; taskId: number }
}

/** 互斥只发生在同一用途与适用范围；人物造型和场景版本分别保留自己的确认图。 */
export const sameReferenceSlot = (asset: VisualAsset, confirmed: VisualAsset): boolean => {
  if (asset.project_id !== confirmed.project_id || asset.entity_type !== confirmed.entity_type || asset.role !== confirmed.role) return false
  if (confirmed.entity_type === 'character' && REFERENCE_ROLES.character.includes(confirmed.role as ReferenceRole)) {
    return asset.entity_id === confirmed.entity_id && (confirmed.role === 'identity_face' ||
      (asset.outfit_variant_id ?? null) === (confirmed.outfit_variant_id ?? null))
  }
  if (confirmed.entity_type === 'scene' && confirmed.role === 'scene_master') {
    return (asset.entity_id ?? null) === (confirmed.entity_id ?? null) &&
      ((asset.reference_subject_id ?? null) === (confirmed.reference_subject_id ?? null) ||
        confirmed.entity_id != null && asset.reference_subject_id == null) &&
      (confirmed.reference_subject_id != null || confirmed.entity_id != null || asset.entity_key === confirmed.entity_key)
  }
  return confirmed.entity_type === 'prop' && confirmed.role === 'prop_reference' &&
    (asset.entity_id ?? null) === (confirmed.entity_id ?? null) &&
    (asset.reference_subject_id ?? null) === (confirmed.reference_subject_id ?? null) &&
    (confirmed.reference_subject_id != null || asset.entity_key === confirmed.entity_key)
}

/** 原图按业务归属筛选，避免同名对象或跨项目图片混入；旧资产仍保留原归属。 */
export const ownerAssets = (assets: VisualAsset[], owner: ReferenceOwner, projectId: number): VisualAsset[] =>
  assets.filter(asset => asset.project_id === projectId && asset.status !== 'archived' &&
    (owner.category === 'character'
      ? asset.entity_type === 'character' && asset.entity_id === owner.characterId
      : asset.entity_type === owner.category && asset.reference_subject_id === owner.subjectId &&
        (owner.category !== 'scene' || owner.sceneVersionId === undefined || (asset.entity_id ?? null) === owner.sceneVersionId)))
    .sort((a, b) => b.version - a.version || b.id - a.id)

export const autoFaceAsset = (assets: VisualAsset[], owner: ReferenceOwner, projectId: number): VisualAsset | null =>
  ownerAssets(assets, owner, projectId).find(asset => asset.role === 'identity_face' && asset.status === 'approved' && Boolean(asset.object_url)) ?? null

export const assetImageUrl = (asset: VisualAsset): string | null =>
  asset.object_url ?? null

export const validReferenceRoles = (category: ReferenceCategory, roles: ReferenceRole[]): ReferenceRole[] =>
  REFERENCE_ROLES[category].filter(role => roles.includes(role))
/** 人物身体图使用竖幅；每种用途独立保留手动尺寸。 */
export const defaultReferenceSize = (role: string) => role === 'identity_face' ? { width: 768, height: 768 }
  : ['identity_full_body', 'identity_side', 'identity_back'].includes(role) ? { width: 512, height: 768 }
  : { width: 1024, height: 1024 }

/** 判断确认或直接入库某参考图是否会替换同槽已确认参考图，用于触发下游生图准备过期提示。 */
export const willReplaceApprovedReference = (
  existingAssets: readonly VisualAsset[],
  candidate: VisualAsset,
): boolean =>
  existingAssets.some(
    (asset) =>
      asset.id !== candidate.id &&
      asset.status === 'approved' &&
      sameReferenceSlot(asset, candidate),
  )

/** 预计算当前对象按视角分组的已确认参考图，避免槽位卡片渲染期反复 filter。 */
export const buildApprovedSlotMap = (
  assets: readonly VisualAsset[],
  roles: readonly ReferenceRole[],
  matchesScope: (role: string, outfitId: number | null | undefined) => boolean,
): Map<ReferenceRole, VisualAsset[]> => {
  const map = new Map<ReferenceRole, VisualAsset[]>()
  for (const role of roles) {
    map.set(role, [])
  }
  for (const asset of assets) {
    if (asset.status !== 'approved') continue
    const bucket = map.get(asset.role as ReferenceRole)
    if (!bucket) continue
    if (!matchesScope(asset.role, asset.outfit_variant_id)) continue
    bucket.push(asset)
  }
  return map
}
