import type { ImageGenerationTool } from '@/api/imageGeneration'

/** 与后端 reference_render_size.py 及 GenerateImagesRequest 保持一致的渲染尺寸边界。 */
export const MIN_RENDER_DIMENSION = 256
export const MAX_RENDER_DIMENSION = 6144
export const RENDER_DIMENSION_STEP = 32
export const MAX_RENDER_PIXELS = 25_000_000

export type ResolutionTierKey = 'standard_1k' | 'hd_2k' | 'uhd_3k' | 'ultra_4k'
export type ReferenceSizeTierKey = '1k' | '2k' | '3k'

export interface AspectRatioOption {
  ratio: string
  rw: number
  rh: number
}

export interface ResolutionPresetItem {
  ratio: string
  width: number
  height: number
  label: string
}

export interface ResolutionPresetGroup {
  key: ResolutionTierKey
  megapixels: number
  items: ResolutionPresetItem[]
}

export const ASPECT_RATIO_OPTIONS: readonly AspectRatioOption[] = [
  { ratio: '2:3', rw: 2, rh: 3 },
  { ratio: '3:4', rw: 3, rh: 4 },
  { ratio: '1:1', rw: 1, rh: 1 },
  { ratio: '4:3', rw: 4, rh: 3 },
  { ratio: '3:2', rw: 3, rh: 2 },
  { ratio: '9:16', rw: 9, rh: 16 },
  { ratio: '16:9', rw: 16, rh: 9 },
]

const snapToStep = (value: number, step = RENDER_DIMENSION_STEP): number =>
  Math.round(value / step) * step

export const normalizeRenderDimension = (value: unknown, fallback: number): number => {
  const num =
    typeof value === 'number' && Number.isFinite(value)
      ? snapToStep(value)
      : fallback
  return Math.max(MIN_RENDER_DIMENSION, Math.min(MAX_RENDER_DIMENSION, num))
}

export const isValidRenderSize = (width: unknown, height: unknown): boolean =>
  typeof width === 'number' &&
  typeof height === 'number' &&
  Number.isInteger(width) &&
  Number.isInteger(height) &&
  width >= MIN_RENDER_DIMENSION &&
  width <= MAX_RENDER_DIMENSION &&
  height >= MIN_RENDER_DIMENSION &&
  height <= MAX_RENDER_DIMENSION &&
  width % RENDER_DIMENSION_STEP === 0 &&
  height % RENDER_DIMENSION_STEP === 0 &&
  width * height <= MAX_RENDER_PIXELS

/** 按目标宽高比与百万像素（MP）计算最接近的 32 倍数像素尺寸，与 ComfyUI 32 倍数画幅计算一致。 */
export const computeDimensionsForMegapixels = (
  ratioW: number,
  ratioH: number,
  megapixels: number,
  step = RENDER_DIMENSION_STEP,
): { width: number; height: number } => {
  const safeArea = Math.min(Math.max(megapixels, 0.25) * 1_000_000, MAX_RENDER_PIXELS)
  const rawW = Math.sqrt((safeArea * ratioW) / ratioH)
  const rawH = Math.sqrt((safeArea * ratioH) / ratioW)
  let width = Math.max(MIN_RENDER_DIMENSION, Math.min(MAX_RENDER_DIMENSION, snapToStep(rawW, step)))
  let height = Math.max(MIN_RENDER_DIMENSION, Math.min(MAX_RENDER_DIMENSION, snapToStep(rawH, step)))
  while (width * height > MAX_RENDER_PIXELS && width > MIN_RENDER_DIMENSION && height > MIN_RENDER_DIMENSION) {
    if (width >= height) width -= step
    else height -= step
  }
  return { width, height }
}

export const formatMegapixels = (width: number, height: number): string => {
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
    return ''
  }
  return `${((width * height) / 1_000_000).toFixed(1)} MP`
}

const makePreset = (ratio: string, width: number, height: number): ResolutionPresetItem => ({
  ratio,
  width,
  height,
  label: `${ratio} · ${width}×${height}`,
})

const buildTierItems = (
  megapixels: number,
  squareOverride?: number,
): ResolutionPresetItem[] =>
  ASPECT_RATIO_OPTIONS.map(({ ratio, rw, rh }) => {
    if (ratio === '1:1' && squareOverride) {
      return makePreset(ratio, squareOverride, squareOverride)
    }
    const { width, height } = computeDimensionsForMegapixels(rw, rh, megapixels)
    return makePreset(ratio, width, height)
  })

/** 模型无关的分档画幅预设：覆盖 1K 常规、2K(4MP)、3K(8MP)、4K(16MP)，全部对齐 32 像素倍数。 */
export const RESOLUTION_PRESET_GROUPS: readonly ResolutionPresetGroup[] = [
  {
    key: 'standard_1k',
    megapixels: 1.5,
    items: [
      makePreset('2:3', 1024, 1536),
      makePreset('3:4', 1152, 1536),
      makePreset('1:1', 1024, 1024),
      makePreset('4:3', 1536, 1152),
      makePreset('3:2', 1536, 1024),
      makePreset('9:16', 896, 1600),
      makePreset('16:9', 1600, 896),
    ],
  },
  {
    key: 'hd_2k',
    megapixels: 4,
    items: buildTierItems(4, 2048),
  },
  {
    key: 'uhd_3k',
    megapixels: 8,
    items: buildTierItems(8),
  },
  {
    key: 'ultra_4k',
    megapixels: 16,
    items: buildTierItems(16, 4096),
  },
]

export const ALL_RESOLUTION_PRESETS: readonly ResolutionPresetItem[] =
  RESOLUTION_PRESET_GROUPS.flatMap((group) => group.items)

/** 根据指定比例与分辨率档位解析 32 倍数像素尺寸。 */
export const resolvePresetSize = (
  ratio: string,
  tier: ResolutionTierKey,
): { width: number; height: number } => {
  const group = RESOLUTION_PRESET_GROUPS.find((item) => item.key === tier)
  const exact = group?.items.find((item) => item.ratio === ratio)
  if (exact) return { width: exact.width, height: exact.height }
  const ratioOpt = ASPECT_RATIO_OPTIONS.find((item) => item.ratio === ratio)
  const mp = group?.megapixels ?? 1.5
  return computeDimensionsForMegapixels(ratioOpt?.rw ?? 2, ratioOpt?.rh ?? 3, mp)
}

/** 识别当前像素宽高对应的标准比例；未命中标准比例返回空字符串。 */
export const detectAspectRatio = (width: number, height: number): string => {
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) return ''
  const exact = ALL_RESOLUTION_PRESETS.find((item) => item.width === width && item.height === height)
  if (exact) return exact.ratio
  const actual = width / height
  let bestRatio = ''
  let bestDelta = Infinity
  for (const option of ASPECT_RATIO_OPTIONS) {
    const target = option.rw / option.rh
    const relDiff = Math.abs(actual - target) / target
    if (relDiff <= 0.025 && relDiff < bestDelta) {
      bestDelta = relDiff
      bestRatio = option.ratio
    }
  }
  return bestRatio
}

/** 识别当前像素宽高对应的分辨率档位；自定义面积未落在各档容差内时返回空字符串。 */
export const detectResolutionTier = (width: number, height: number): ResolutionTierKey | '' => {
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) return ''
  for (const group of RESOLUTION_PRESET_GROUPS) {
    if (group.items.some((item) => item.width === width && item.height === height)) {
      return group.key
    }
  }
  const mp = (width * height) / 1_000_000
  let bestKey: ResolutionTierKey | '' = ''
  let bestDelta = Infinity
  for (const group of RESOLUTION_PRESET_GROUPS) {
    const relDiff = Math.abs(mp - group.megapixels) / group.megapixels
    if (relDiff <= 0.1 && relDiff < bestDelta) {
      bestDelta = relDiff
      bestKey = group.key
    }
  }
  return bestKey
}

/** 切换比例时保持当前分辨率档位（若为自定义像素面积则沿用当前面积按 32 倍数重算）。 */
export const applyAspectRatioChange = (
  currentWidth: number,
  currentHeight: number,
  nextRatio: string,
): { width: number; height: number } => {
  const currentTier = detectResolutionTier(currentWidth, currentHeight)
  if (currentTier) {
    return resolvePresetSize(nextRatio, currentTier)
  }
  const ratioOpt = ASPECT_RATIO_OPTIONS.find((item) => item.ratio === nextRatio)
  const currentMp =
    Number.isFinite(currentWidth) && Number.isFinite(currentHeight) && currentWidth > 0 && currentHeight > 0
      ? (currentWidth * currentHeight) / 1_000_000
      : 1.5
  return computeDimensionsForMegapixels(ratioOpt?.rw ?? 2, ratioOpt?.rh ?? 3, currentMp)
}

/** 切换分辨率档位时保持当前比例（含手填自定义比例）。 */
export const applyResolutionTierChange = (
  currentWidth: number,
  currentHeight: number,
  nextTier: ResolutionTierKey,
): { width: number; height: number } => {
  const currentRatio = detectAspectRatio(currentWidth, currentHeight)
  if (currentRatio) {
    return resolvePresetSize(currentRatio, nextTier)
  }
  const group = RESOLUTION_PRESET_GROUPS.find((item) => item.key === nextTier)
  const safeW = Number.isFinite(currentWidth) && currentWidth > 0 ? currentWidth : 2
  const safeH = Number.isFinite(currentHeight) && currentHeight > 0 ? currentHeight : 3
  return computeDimensionsForMegapixels(safeW, safeH, group?.megapixels ?? 1.5)
}

/** 从 ComfyUI 工具的工作流模板与 render.width/height 绑定读取默认像素尺寸。 */
export const extractComfyWorkflowDefaultSize = (
  tool: Pick<ImageGenerationTool, 'provider' | 'workflow_json' | 'bindings'> | null | undefined,
): { width: number; height: number } | null => {
  if (!tool || tool.provider !== 'comfyui' || !tool.workflow_json) return null
  const bindings = tool.bindings?.bindings ?? []
  const widthBinding = bindings.find((item) => item.source === 'render.width')
  const heightBinding = bindings.find((item) => item.source === 'render.height')
  if (!widthBinding || !heightBinding) return null
  try {
    const parsed = JSON.parse(tool.workflow_json) as Record<string, { inputs?: Record<string, unknown> }>
    const widthVal = parsed?.[widthBinding.node_id]?.inputs?.[widthBinding.input_name]
    const heightVal = parsed?.[heightBinding.node_id]?.inputs?.[heightBinding.input_name]
    if (isValidRenderSize(widthVal, heightVal)) {
      return { width: widthVal as number, height: heightVal as number }
    }
  } catch {
    return null
  }
  return null
}

/** 按参考图用途与分辨率档位返回建议像素尺寸（32 倍数），适配常规 1K 模型与 2K/3K 高分辨率模型。 */
export const referenceSizeForTier = (
  role: string,
  tier: ReferenceSizeTierKey,
): { width: number; height: number } => {
  if (tier === '2k') {
    if (role === 'identity_face' || role === 'prop_reference') {
      return { width: 2048, height: 2048 }
    }
    return { width: 1632, height: 2464 }
  }
  if (tier === '3k') {
    if (role === 'identity_face' || role === 'prop_reference') {
      return { width: 2816, height: 2816 }
    }
    return { width: 2304, height: 3456 }
  }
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

/** 根据 ComfyUI 工作流默认画布面积自动推断参考图档位：默认画布 ≥ 3.5 MP 时建议 2K(4MP) 参考图避免糊脸。 */
export const inferReferenceTierForTool = (
  tool: Pick<ImageGenerationTool, 'provider' | 'workflow_json' | 'bindings'> | null | undefined,
): ReferenceSizeTierKey => {
  const defaultSize = extractComfyWorkflowDefaultSize(tool)
  if (!defaultSize) return '1k'
  if (defaultSize.width * defaultSize.height >= 3_500_000) return '2k'
  return '1k'
}
