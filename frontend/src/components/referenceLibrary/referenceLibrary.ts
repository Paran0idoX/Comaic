import type { ReferenceCategory, ReferenceRole } from '@/api/references'
import type { OutfitVariant, VisualAsset } from '@/api/visualSettings'

/** 同名服装可能拥有不同配件；选择时展示差异，不按名称合并独立造型。 */
export const outfitLabel = (outfit: OutfitVariant): string =>
  [
    outfit.name,
    `v${outfit.version}`,
    ...(outfit.accessories || []).filter((value) => typeof value === 'string'),
  ].join(' · ')

export const REFERENCE_ROLES: Record<ReferenceCategory, ReferenceRole[]> = {
  character: ['identity_face', 'identity_full_body', 'identity_side', 'identity_back'],
  scene: ['scene_master'],
  prop: ['prop_reference'],
}

export type ReferenceOwner = {
  key: string
  category: ReferenceCategory
  name: string
  characterId: number | null
  sceneId: number | null
  propId: number | null
  description: string
}

/** 快速选图只传展示数据和明确的确认目标，弹窗不负责请求或改变素材归属。 */
export type QuickReferenceImage = {
  key: string
  imageUrl: string | null
  label: string
  applicability: string | null
  approved: boolean
  canApprove: boolean
  target: { kind: 'asset'; id: number } | { kind: 'image'; id: number; taskId: number }
}

/** 互斥只发生在同一强类型主体、用途与造型范围。 */
export const sameReferenceSlot = (asset: VisualAsset, confirmed: VisualAsset): boolean => {
  if (
    asset.project_id !== confirmed.project_id ||
    asset.entity_type !== confirmed.entity_type ||
    asset.role !== confirmed.role
  ) {
    return false
  }
  if (confirmed.entity_type === 'character') {
    return (
      asset.character_id !== null &&
      asset.character_id === confirmed.character_id &&
      (confirmed.role === 'identity_face' ||
        (asset.outfit_variant_id ?? null) === (confirmed.outfit_variant_id ?? null))
    )
  }
  if (confirmed.entity_type === 'scene') {
    return asset.scene_id !== null && asset.scene_id === confirmed.scene_id
  }
  return asset.prop_id !== null && asset.prop_id === confirmed.prop_id
}

/** 原图按强类型主键归属筛选，避免同名对象或跨项目图片混入。 */
export const ownerAssets = (
  assets: VisualAsset[],
  owner: ReferenceOwner,
  projectId: number,
): VisualAsset[] =>
  assets
    .filter((asset) => {
      if (asset.project_id !== projectId || asset.status === 'archived') return false
      if (owner.category === 'character') {
        return asset.entity_type === 'character' && asset.character_id === owner.characterId
      }
      if (owner.category === 'scene') {
        return asset.entity_type === 'scene' && asset.scene_id === owner.sceneId
      }
      return asset.entity_type === 'prop' && asset.prop_id === owner.propId
    })
    .sort((a, b) => b.version - a.version || b.id - a.id)

export const autoFaceAsset = (
  assets: VisualAsset[],
  owner: ReferenceOwner,
  projectId: number,
): VisualAsset | null =>
  ownerAssets(assets, owner, projectId).find(
    (asset) =>
      asset.role === 'identity_face' && asset.status === 'approved' && Boolean(asset.object_url),
  ) ?? null

/** 与后端 AUTO 模式对齐：生成身体/背面参考图时按序预览已确认的正脸与侧面图，并排除当前正在生成的视角本身。 */
export const autoIdentityAssets = (
  assets: VisualAsset[],
  owner: ReferenceOwner,
  projectId: number,
  targetRoles: readonly ReferenceRole[],
  capacity = 2,
): VisualAsset[] => {
  if (owner.category !== 'character' || capacity <= 0) return []
  const nonFaceRoles = targetRoles.filter((role) => role !== 'identity_face')
  if (nonFaceRoles.length === 0) return []
  const scoped = ownerAssets(assets, owner, projectId).filter(
    (asset) => asset.status === 'approved' && Boolean(asset.object_url),
  )
  const face = scoped.find((asset) => asset.role === 'identity_face') ?? null
  const side =
    nonFaceRoles.some((role) => role !== 'identity_side')
      ? (scoped.find((asset) => asset.role === 'identity_side') ?? null)
      : null
  const picked: VisualAsset[] = []
  for (const candidate of [face, side]) {
    if (candidate && picked.length < capacity && !picked.some((item) => item.id === candidate.id)) {
      picked.push(candidate)
    }
  }
  return picked
}

export const assetImageUrl = (asset: VisualAsset): string | null => asset.object_url || null

export const validReferenceRoles = (
  category: ReferenceCategory,
  roles: ReferenceRole[],
): ReferenceRole[] => REFERENCE_ROLES[category].filter((role) => roles.includes(role))

/** 人物身体图与场景图使用竖幅；每种用途独立保留手动尺寸，确保脸部与手足像素清晰。 */
export const defaultReferenceSize = (role: string) => {
  if (role === 'identity_face') {
    return { width: 1024, height: 1024 }
  }
  if (['identity_full_body', 'identity_side', 'identity_back'].includes(role)) {
    return { width: 896, height: 1344 }
  }
  if (role === 'scene_master') {
    return { width: 1024, height: 1536 }
  }
  return { width: 1024, height: 1024 }
}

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
