import { request } from './http'
import type { BackgroundJob } from './jobs'
import type { AIOutputLanguage } from './settings'

export type ImagePromptType = 'tag' | 'natural_language' | 'hybrid'
export type ImageSpecPresetKind = 'shot_planner_system_prompt' | 'negative_prompt'
export type ImageSpecSource = 'compiled' | 'manual'

export type ImageSpecPreset = {
  id: number
  name: string
  kind: ImageSpecPresetKind
  content: string
  tag_content: string
  natural_language_content: string
  description: string | null
  is_default: boolean
  created_at: string
  updated_at: string
}

export type ImageSpecPresetPayload = Omit<ImageSpecPreset, 'id' | 'created_at' | 'updated_at'>

export type PreparationResult = {
  page_no: number
  outcome: 'protected'|'reused'|'updated'|'failed'|'proposal'|'pending'
  manual_id?: number
  baseline?: string | null
  positive_prompt?: string
  references?: {asset_id:number}[]
}
export type ImageSpecCompilation = {
  page_results: Record<string, PreparationResult>
  id: number
  script_id: number
  prompt_type: ImagePromptType
  source_hash: string
  status: 'pending' | 'running' | 'succeeded' | 'failed' | 'suspended'
  total_pages: number
  completed_pages: number
  total_specs: number
  completed_specs: number
  failed_pages: Array<{
    page_id: number
    page_no: number
    code?: string
    error_type?: string
    message?: string
  }>
  error_code: string | null
  error_message: string | null
  created_at: string
  updated_at: string
}

export type ImageSpecCompilationJobResponse = {
  job: BackgroundJob
  task: ImageSpecCompilation
}

export type ImageSpec = {
  id: number
  page_id: number
  page_no: number
  shot_plan_id: number | null
  prompt_type: ImagePromptType
  source: ImageSpecSource
  spec: Record<string, unknown>
  positive_prompt: string
  required_capabilities: string[]
  warnings: Array<Record<string, string>>
  source_hash: string
  spec_hash: string
  compiler_key: string
  compiler_version: string
  created_at: string
  updated_at: string
  spec_stale: boolean
  stale_reasons: string[]
  plan_beat?: string | null
  script_scene_name?: string | null
  script_visual_description?: string | null
  script_composition?: string | null
  script_dialogue?: string | null
}

export type CompileImageSpecsPayload = {
  prompt_type: ImagePromptType
  output_language?: AIOutputLanguage | null
  shot_planner_preset_id: number | null
  concurrency: number
  resume_existing: boolean
  propose_manual?: boolean
  page_ids: number[]
}

export type UpdateImageSpecPayload = {
  proposal_id?: number
  positive_prompt: string
  reference_asset_ids?: number[] | null
}

export type CreateManualImageSpecPayload = {
  prompt_type: ImagePromptType
  positive_prompt: string
  reference_asset_ids?: number[]
}

export const listImageSpecs = (
  scriptId: number,
  options: { promptType?: ImagePromptType } = {},
): Promise<ImageSpec[]> =>
  request(`/api/image-specs/scripts/${scriptId}`, {
    query: { prompt_type: options.promptType },
  })

export const listImageSpecPresets = (kind?: ImageSpecPresetKind): Promise<ImageSpecPreset[]> =>
  request('/api/image-specs/presets', {
    query: kind ? { kind } : undefined,
  })

export const createImageSpecPreset = (
  payload: ImageSpecPresetPayload,
): Promise<ImageSpecPreset> =>
  request('/api/image-specs/presets', {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const updateImageSpecPreset = (
  id: number,
  payload: ImageSpecPresetPayload,
): Promise<ImageSpecPreset> =>
  request(`/api/image-specs/presets/${id}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const deleteImageSpecPreset = (id: number): Promise<void> =>
  request(`/api/image-specs/presets/${id}`, { method: 'DELETE' })

export const listImageSpecCompilations = (scriptId: number): Promise<ImageSpecCompilation[]> =>
  request(`/api/image-specs/scripts/${scriptId}/compilations`)

export const getImageSpecCompilation = (compilationId: number): Promise<ImageSpecCompilation> =>
  request(`/api/image-specs/compilations/${compilationId}`)

export const compileImageSpecs = (
  scriptId: number,
  payload: CompileImageSpecsPayload,
): Promise<ImageSpecCompilationJobResponse> =>
  request<ImageSpecCompilationJobResponse>(`/api/image-specs/scripts/${scriptId}/compile`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const createManualImageSpec = (
  pageId: number,
  payload: CreateManualImageSpecPayload,
): Promise<ImageSpec> =>
  request<ImageSpec>(`/api/image-specs/pages/${pageId}`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const updateImageSpec = (
  specId: number,
  payload: UpdateImageSpecPayload,
): Promise<ImageSpec> =>
  request<ImageSpec>(`/api/image-specs/${specId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const resetImageSpec = (specId: number): Promise<ImageSpec> =>
  request<ImageSpec>(`/api/image-specs/${specId}/reset`, {
    method: 'POST',
  })

/** 按目标工具的 prompt_type 从全局负向词预设提取对应文本，与后端 negative_prompt_resolver 保持一致。 */
export const renderNegativePresetForPromptType = (
  preset: Pick<ImageSpecPreset, 'tag_content' | 'natural_language_content'> | null | undefined,
  promptType: ImagePromptType | null | undefined,
): string => {
  if (!preset) return ''
  const tagText = (preset.tag_content ?? '').trim()
  const naturalText = (preset.natural_language_content ?? '').trim()
  if (promptType === 'tag') return tagText
  if (promptType === 'natural_language') return naturalText
  return [naturalText, tagText].filter(Boolean).join('\n')
}

export type DrawingImpact = Pick<ImageSpec, 'page_id'|'page_no'|'spec_stale'> & {
  drawing_version_id: number
  name: string
  needs_review: boolean
}
export const listDrawingImpact = (scriptId: number) =>
  request<DrawingImpact[]>('/api/scripts/'+scriptId+'/drawing-impact')
