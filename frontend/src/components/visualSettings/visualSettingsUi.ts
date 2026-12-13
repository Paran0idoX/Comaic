import type { ScriptCharacter, ScriptScene } from '@/api/scripts'
import type {
  CharacterVisualType,
  OutfitVariant,
  SceneVisualVersion,
} from '@/api/visualSettings'

export type VisualSettingsTab = 'bindings' | 'references'

/** 解析画面设定页单层 2 页签参数，默认落在左侧「造型与场景」，兼容历史 assignments / drafts / library / assets 深链别名。 */
export const parseVisualSettingsTab = (raw: unknown): VisualSettingsTab => {
  const first = Array.isArray(raw) ? raw[0] : raw
  const value = typeof first === 'string' ? first.trim() : ''
  if (value === 'references' || value === 'assets') return 'references'
  if (value === 'bindings' || value === 'assignments' || value === 'drafts' || value === 'library') {
    return 'bindings'
  }
  return 'bindings'
}

/** 判断输入是否为已知角色评测类型枚举值，用于合并时保留有效基准值。 */
export const parseValidCharacterVisualType = (value: unknown): CharacterVisualType | null => {
  if (value === 'realistic_human' || value === 'stylized_human' || value === 'non_human') {
    return value
  }
  return null
}

/** 将角色评测类型收敛到已知枚举，避免历史空值导致下拉框呈现空白。 */
export const normalizeCharacterVisualType = (value: unknown): CharacterVisualType =>
  parseValidCharacterVisualType(value) ?? 'stylized_human'

export const FOCUS_REFRESH_COOLDOWN_MS = 1500

export type FocusThrottle = {
  shouldTrigger: () => boolean
  markTriggered: () => void
  reset: () => void
}

/** 限制 window.focus 触发频率，防止切窗或弹窗关闭回焦引起并发请求风暴。 */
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

export type SceneFormDraft = {
  script_scene_id: number | null
  landmarks: string
  spatial_relations: string
  camera_presets: string
  object_states: string
  color_palette: string
  lighting_state: string
}

export type SceneEditApplyTarget = {
  id: number
  taskId: number
  previousVersionId: number | null
  label: string
}

export type SceneVersionCreatePayload = Omit<
  SceneVisualVersion,
  'id' | 'project_id' | 'version' | 'status' | 'approved_at' | 'created_at' | 'updated_at'
> & {
  apply_to?: {
    script_task_id: number
    expected_visual_version_id: number | null
  }
}

export const splitCommaValues = (value: string): string[] =>
  value
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean)

export const formatArrayText = (values: unknown[]): string =>
  values.map((value) => (typeof value === 'string' ? value : JSON.stringify(value))).join(', ')

const cloneValue = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T

export const resolveEditedArray = (value: string, original?: unknown[]): unknown[] =>
  original && value === formatArrayText(original) ? cloneValue(original) : splitCommaValues(value)

export const parseJsonArray = (value: string, errorMessage: string): unknown[] => {
  const parsed: unknown = JSON.parse(value || '[]')
  if (!Array.isArray(parsed)) throw new Error(errorMessage)
  return parsed
}

export const parseJsonObject = (value: string, label: string): Record<string, unknown> => {
  const parsed: unknown = JSON.parse(value || '{}')
  if (parsed === null || Array.isArray(parsed) || typeof parsed !== 'object') {
    throw new Error(`${label} must be a JSON object`)
  }
  return parsed as Record<string, unknown>
}

/**
 * 组装场景版本提交载荷：
 * - 复制既有场景（copiedScene !== null）时隐藏并始终清空临时状态（object_states / lighting_state），且不解析历史残值；
 * - 显式新增/编辑场景（copiedScene === null）时解析并保留用户填写的 object_states / lighting_state。
 */
export const buildSceneVersionPayload = (
  form: SceneFormDraft,
  copiedScene: SceneVisualVersion | null,
  applyTarget: SceneEditApplyTarget | null,
  arrayErrorMessage: string,
): SceneVersionCreatePayload => {
  if (form.script_scene_id === null) {
    throw new Error(arrayErrorMessage)
  }
  const preserveTransientStates = copiedScene === null
  return {
    script_scene_id: form.script_scene_id,
    landmarks: resolveEditedArray(form.landmarks, copiedScene?.landmarks),
    spatial_relations: parseJsonObject(form.spatial_relations, 'spatial_relations'),
    camera_presets: parseJsonArray(form.camera_presets, arrayErrorMessage),
    object_states: preserveTransientStates ? parseJsonObject(form.object_states, 'object_states') : {},
    color_palette: parseJsonArray(form.color_palette, arrayErrorMessage),
    lighting_state: preserveTransientStates ? parseJsonObject(form.lighting_state, 'lighting_state') : {},
    ...(applyTarget
      ? {
          apply_to: {
            script_task_id: applyTarget.taskId,
            expected_visual_version_id: applyTarget.previousVersionId,
          },
        }
      : {}),
  }
}

export type BindingLookups = {
  outfitById: Map<number, OutfitVariant>
  sceneVersionById: Map<number, SceneVisualVersion>
  sceneById: Map<number, ScriptScene>
  characterOutfitOptions: Map<number, OutfitVariant[]>
  sceneVersionOptions: Map<number, SceneVisualVersion[]>
}

/** 预计算 O(1) 绑定查找表，消除表格模板渲染期 O(N×M) 的 filter/find 遍历。 */
export const buildBindingLookups = (
  characters: readonly ScriptCharacter[],
  scenes: readonly ScriptScene[],
  outfits: readonly OutfitVariant[],
  sceneVersions: readonly SceneVisualVersion[],
): BindingLookups => {
  const outfitById = new Map<number, OutfitVariant>()
  const outfitsByOutlineCharacter = new Map<number, OutfitVariant[]>()
  for (const outfit of outfits) {
    outfitById.set(outfit.id, outfit)
    const bucket = outfitsByOutlineCharacter.get(outfit.outline_character_id)
    if (bucket) bucket.push(outfit)
    else outfitsByOutlineCharacter.set(outfit.outline_character_id, [outfit])
  }

  const sceneVersionById = new Map<number, SceneVisualVersion>()
  const versionsBySceneId = new Map<number, SceneVisualVersion[]>()
  for (const version of sceneVersions) {
    sceneVersionById.set(version.id, version)
    const bucket = versionsBySceneId.get(version.script_scene_id)
    if (bucket) bucket.push(version)
    else versionsBySceneId.set(version.script_scene_id, [version])
  }

  const sceneById = new Map<number, ScriptScene>()
  for (const scene of scenes) {
    sceneById.set(scene.id, scene)
  }

  const characterOutfitOptions = new Map<number, OutfitVariant[]>()
  for (const character of characters) {
    if (character.outline_character_id === null) {
      characterOutfitOptions.set(character.id, [])
      continue
    }
    const candidates = outfitsByOutlineCharacter.get(character.outline_character_id) ?? []
    characterOutfitOptions.set(
      character.id,
      candidates.filter(
        (item) =>
          item.status === 'approved' ||
          (item.status === 'draft' && item.id === character.outfit_variant_id),
      ),
    )
  }

  const sceneVersionOptions = new Map<number, SceneVisualVersion[]>()
  for (const scene of scenes) {
    const candidates = versionsBySceneId.get(scene.id) ?? []
    sceneVersionOptions.set(
      scene.id,
      candidates.filter(
        (item) =>
          item.status === 'approved' ||
          (item.status === 'draft' && item.id === scene.selected_visual_version_id),
      ),
    )
  }

  return {
    outfitById,
    sceneVersionById,
    sceneById,
    characterOutfitOptions,
    sceneVersionOptions,
  }
}

/**
 * 草稿审核箱「确认并应用」：
 * - 若当前任务中已有分段角色绑定到此服装，确认后立即生效，无需额外写入；
 * - 否则仅在当前任务中存在唯一同大纲角色且其尚未绑定其他已确认服装时自动绑定，避免误覆盖多段或人工选定造型。
 */
export const resolveAutoApplyCharacterForDraftOutfit = (
  outfit: OutfitVariant,
  characters: readonly ScriptCharacter[],
  outfitById: ReadonlyMap<number, OutfitVariant>,
): ScriptCharacter | null => {
  const matching = characters.filter(
    (character) => character.outline_character_id === outfit.outline_character_id,
  )
  if (matching.length === 0) return null
  if (matching.some((character) => character.outfit_variant_id === outfit.id)) return null
  if (matching.length !== 1) return null
  const candidate = matching[0]!
  const currentOutfit =
    candidate.outfit_variant_id !== null ? outfitById.get(candidate.outfit_variant_id) : undefined
  if (currentOutfit?.status === 'approved') return null
  return candidate
}

/** 草稿审核箱「确认并应用」：当场景归属于当前任务且尚未选中此版本（或未绑定其他已确认版本）时自动绑定。 */
export const resolveAutoApplySceneForDraftVersion = (
  version: SceneVisualVersion,
  sceneById: ReadonlyMap<number, ScriptScene>,
  sceneVersionById: ReadonlyMap<number, SceneVisualVersion>,
): ScriptScene | null => {
  const scene = sceneById.get(version.script_scene_id)
  if (!scene || scene.selected_visual_version_id === version.id) return null
  const current =
    scene.selected_visual_version_id !== null
      ? sceneVersionById.get(scene.selected_visual_version_id)
      : undefined
  if (current?.status === 'approved') return null
  return scene
}
