import type { ScriptSectionCharacter } from '@/api/scripts'
import type { CharacterVisualType, OutfitVariant } from '@/api/visualSettings'

export type VisualSettingsTab = 'settings' | 'references'

/** 解析画面设定页 2 页签参数：settings（角色造型/固定场景/物品）与 references（参考原图）。 */
export const parseVisualSettingsTab = (raw: unknown): VisualSettingsTab => {
  const first = Array.isArray(raw) ? raw[0] : raw
  const value = typeof first === 'string' ? first.trim() : ''
  if (value === 'references' || value === 'assets') return 'references'
  return 'settings'
}

export const parseValidCharacterVisualType = (value: unknown): CharacterVisualType | null => {
  if (value === 'realistic_human' || value === 'stylized_human' || value === 'non_human') {
    return value
  }
  return null
}

export const normalizeCharacterVisualType = (value: unknown): CharacterVisualType =>
  parseValidCharacterVisualType(value) ?? 'stylized_human'

export const FOCUS_REFRESH_COOLDOWN_MS = 1500

export type FocusThrottle = {
  shouldTrigger: () => boolean
  markTriggered: () => void
  reset: () => void
}

export const createFocusThrottle = (
  cooldownMs = FOCUS_REFRESH_COOLDOWN_MS,
  now: () => number = () => Date.now(),
): FocusThrottle => {
  let lastTriggeredAt = Number.NEGATIVE_INFINITY
  return {
    shouldTrigger: () => now() - lastTriggeredAt >= cooldownMs,
    markTriggered: () => {
      lastTriggeredAt = now()
    },
    reset: () => {
      lastTriggeredAt = Number.NEGATIVE_INFINITY
    },
  }
}

export const splitCommaValues = (value: string): string[] =>
  value
    .split(/[,，、]/)
    .map((item) => item.trim())
    .filter(Boolean)

export const formatArrayText = (values: unknown[]): string =>
  values.map((value) => (typeof value === 'string' ? value : JSON.stringify(value))).join(', ')

export const parseJsonArray = (value: string, errorMessage: string): unknown[] => {
  let parsed: unknown
  try {
    parsed = JSON.parse(value || '[]')
  } catch {
    throw new Error(errorMessage)
  }
  if (!Array.isArray(parsed)) throw new Error(errorMessage)
  return parsed
}

export const parseJsonObject = (
  value: string,
  label: string,
  errorMessage?: string,
): Record<string, unknown> => {
  let parsed: unknown
  try {
    parsed = JSON.parse(value || '{}')
  } catch {
    throw new Error(errorMessage ?? `${label} must be a JSON object`)
  }
  if (parsed === null || Array.isArray(parsed) || typeof parsed !== 'object') {
    throw new Error(errorMessage ?? `${label} must be a JSON object`)
  }
  return parsed as Record<string, unknown>
}

export type OutfitBindingLookups = {
  outfitById: Map<number, OutfitVariant>
  characterOutfitOptions: Map<number, OutfitVariant[]>
}

/** 预计算 O(1) 服装造型查找表，供分段角色绑定下拉框复用。 */
export const buildOutfitBindingLookups = (
  sectionCharacters: readonly ScriptSectionCharacter[],
  outfits: readonly OutfitVariant[],
): OutfitBindingLookups => {
  const outfitById = new Map<number, OutfitVariant>()
  const outfitsByCharacterId = new Map<number, OutfitVariant[]>()
  for (const outfit of outfits) {
    outfitById.set(outfit.id, outfit)
    const bucket = outfitsByCharacterId.get(outfit.character_id)
    if (bucket) bucket.push(outfit)
    else outfitsByCharacterId.set(outfit.character_id, [outfit])
  }

  const characterOutfitOptions = new Map<number, OutfitVariant[]>()
  for (const sc of sectionCharacters) {
    const candidates = outfitsByCharacterId.get(sc.character_id) ?? []
    characterOutfitOptions.set(
      sc.id,
      candidates.filter(
        (item) =>
          item.status === 'approved' ||
          (item.status === 'draft' && item.id === sc.outfit_variant_id),
      ),
    )
  }

  return { outfitById, characterOutfitOptions }
}

/** 草稿审核箱确认服装后，仅在当前剧本中存在唯一同角色且尚未绑定已确认服装时自动绑定。 */
export const resolveAutoApplyCharacterForDraftOutfit = (
  outfit: OutfitVariant,
  sectionCharacters: readonly ScriptSectionCharacter[],
  outfitById: ReadonlyMap<number, OutfitVariant>,
): ScriptSectionCharacter | null => {
  const matching = sectionCharacters.filter((sc) => sc.character_id === outfit.character_id)
  if (matching.length === 0) return null
  if (matching.some((sc) => sc.outfit_variant_id === outfit.id)) return null
  if (matching.length !== 1) return null
  const candidate = matching[0]!
  const currentOutfit =
    candidate.outfit_variant_id !== null ? outfitById.get(candidate.outfit_variant_id) : undefined
  if (currentOutfit?.status === 'approved') return null
  return candidate
}
