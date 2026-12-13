import { request } from './http'
import type { BackgroundJob } from './jobs'
import type { AIOutputLanguage } from './settings'

export type ImagePromptType = 'tag' | 'natural_language' | 'hybrid'
export type ImageSpecPresetKind = 'shot_planner_system_prompt' | 'negative_prompt'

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

export type ImageSpecCompilation = {
  id: number
  task_id: number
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
  shot_plan_id: number
  prompt_type: ImagePromptType
  spec: Record<string, unknown>
  positive_prompt: string
  negative_prompt: string
  required_capabilities: string[]
  warnings: Array<Record<string, string>>
  source_hash: string
  spec_hash: string
  compiler_key: string
  compiler_version: string
  created_at: string
  spec_stale: boolean
  stale_reasons: string[]
}

export type CompileImageSpecsPayload = {
  output_language?: AIOutputLanguage | null
  shot_planner_preset_id: number | null
  negative_prompt_preset_id: number | null
  concurrency: number
  resume_existing: boolean
}

export const listImageSpecs = (taskId: number): Promise<ImageSpec[]> =>
  request(`/api/image-specs/script-tasks/${taskId}`)

export const listImageSpecPresets = (): Promise<ImageSpecPreset[]> =>
  request('/api/image-specs/presets')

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

export const listImageSpecCompilations = (taskId: number): Promise<ImageSpecCompilation[]> =>
  request(`/api/image-specs/script-tasks/${taskId}/compilations`)

export const getImageSpecCompilation = (compilationId: number): Promise<ImageSpecCompilation> =>
  request(`/api/image-specs/compilations/${compilationId}`)

export const compileImageSpecs = (
  taskId: number,
  payload: CompileImageSpecsPayload,
): Promise<ImageSpecCompilationJobResponse> =>
  request<ImageSpecCompilationJobResponse>(`/api/image-specs/script-tasks/${taskId}/compile`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
