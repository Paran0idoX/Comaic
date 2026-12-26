import { request } from './http'
import type { ImagePromptType, ImageSpecSource } from './imageSpecs'
import type { BackgroundJob } from './jobs'
import type { ComicScript } from './scripts'

export type ImageGenerationTool = {
  id: number
  name: string
  provider: 'comfyui' | 'openai_images_compatible' | 'gemini_generate_content'
  prompt_type: 'tag' | 'natural_language' | 'hybrid'
  description: string | null
  comfy_base_url: string | null
  workflow_json: string | null
  is_default: boolean
  capabilities: {
    features?: string[]
    limits?: Record<string, number>
    reference_images?: {
      max_images: number
      label_format: 'image_N' | 'picture_N' | 'bracket_N'
      requires_canvas: boolean
      transport: 'none' | 'multipart' | 'json_data_url'
      edit_endpoint_path?: string | null
      image_field_name: string
    }
  }
  bindings: {
    schema_version?: number
    bindings?: Array<{ source: string; node_id: string; input_name: string }>
    reference_slots?: Array<{
      node_id: string
      input_name: string
      disconnect: Array<{ node_id: string; input_name: string }>
    }>
  }
  api_base_url: string | null
  endpoint_path: string | null
  api_key: string | null
  model: string | null
  size: string | null
  response_format: string | null
  seed_field_name: string | null
  negative_prompt_field_name: string | null
  extra_body_json: string | null
  created_at: string
  updated_at: string
}

export type ImageGenerationToolPayload = {
  name: string
  provider: 'comfyui' | 'openai_images_compatible' | 'gemini_generate_content'
  prompt_type: 'tag' | 'natural_language' | 'hybrid'
  description?: string | null
  is_default: boolean
  capabilities?: Record<string, unknown>
  bindings?: Record<string, unknown>
  comfy_base_url?: string | null
  workflow_json?: string | null
  api_base_url?: string | null
  endpoint_path?: string | null
  api_key?: string | null
  model?: string | null
  size?: string | null
  response_format?: string | null
  seed_field_name?: string | null
  negative_prompt_field_name?: string | null
  extra_body_json?: string | null
}

export type GeneratedImage = {
  id: number
  page_id: number
  generation_run_id: number | null
  artifact_index: number
  object_id: number
  object_url: string
  seed: number | null
  workflow_name: string | null
  prompt: string | null
  negative_prompt: string | null
  score: number | null
  sha256: string | null
  width: number | null
  height: number | null
  is_selected: boolean
  created_at: string
}

export type ImageGenerationReferenceItem = {
  object_id: number | null
  object_url: string
  label: string
  role: string | null
  slot_label: string | null
}

export type ImageGenerationPage = {
  page_id: number
  page_no: number
  prompt_type: ImagePromptType | null
  available_prompt_types?: ImagePromptType[]
  positive_prompt: string | null
  status: string
  selected_image_id: number | null
  review_image_id?: number | null
  scope_revision: string
  selection_revision: number
  latest_spec_id: number | null
  spec_source?: ImageSpecSource | null
  spec_stale?: boolean
  spec_warnings: Array<{ code?: string; message?: string }>
  completed_candidates: number
  images: GeneratedImage[]
  script_visual_description?: string | null
  script_composition?: string | null
  script_dialogue?: string | null
  reference_images?: ImageGenerationReferenceItem[]
}

export type GenerateImagesPayload = {
  width?: number
  height?: number
  expected_scope: Record<number, string>
  tool_preset_id: number
  poll_interval_seconds: number
  wait_timeout_seconds: number
  candidates_per_page: number
  seed_strategy: 'per_page' | 'shared_candidate'
  negative_prompt?: string | null
  negative_prompt_preset_id?: number | null
}

export type GenerationRun = {
  id: number
  generation_task_id: number
  batch_task_id: number | null
  page_id: number
  image_spec_id: number
  tool_preset_id: number
  provider: 'comfyui' | 'openai_images_compatible' | 'gemini_generate_content'
  prompt_type: 'tag' | 'natural_language' | 'hybrid'
  candidate_index: number
  seed: number | null
  seed_applied: boolean
  seed_strategy: string
  status: string
  external_request_id: string | null
  workflow: Record<string, unknown> | null
  workflow_hash: string | null
  bindings: Record<string, unknown>
  resolved_assets: unknown[]
  degradations: unknown[]
  applied_spec: Record<string, unknown>
  error_code: string | null
  error_message: string | null
  created_at: string
  updated_at: string
  finished_at: string | null
}

export type GenerationTask = {
  id: number
  project_id: number
  page_id: number | null
  script_id: number | null
  tool_preset_id: number | null
  parent_task_id: number | null
  task_kind: 'batch' | 'page'
  seed_strategy: 'per_page' | 'shared_candidate' | null
  candidate_count: number
  external_request_id: string | null
  status: string
  batch_size: number
  error_code?: string | null
  error_message: string | null
  created_at: string
  updated_at: string
  progress?: {
    completed_candidates: number
    images_count: number
    latest_image_id: number | null
    active_runs: number
  } | null
}

export type GenerationTaskJobResponse = {
  job: BackgroundJob
  task: GenerationTask
}

export type ComfyUICheckResponse = {
  reachable: boolean
  base_url: string
  checked_node_types: number
  missing_node_types: string[]
  error: string | null
}

export const checkComfyUITool = (payload: {
  comfy_base_url?: string | null
  workflow_json?: string | null
}): Promise<ComfyUICheckResponse> =>
  request<ComfyUICheckResponse>('/api/image-generation/tools/check-comfyui', {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const listImageGenerationTools = async (): Promise<ImageGenerationTool[]> => {
  const result = await request<{ items: ImageGenerationTool[] }>('/api/image-generation/tools')
  return result.items
}

export const createImageGenerationTool = (
  payload: ImageGenerationToolPayload,
): Promise<ImageGenerationTool> =>
  request<ImageGenerationTool>('/api/image-generation/tools', {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const updateImageGenerationTool = (
  toolId: number,
  payload: ImageGenerationToolPayload,
): Promise<ImageGenerationTool> =>
  request<ImageGenerationTool>(`/api/image-generation/tools/${toolId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const deleteImageGenerationTool = (toolId: number): Promise<void> =>
  request<void>(`/api/image-generation/tools/${toolId}`, {
    method: 'DELETE',
  })

export const listImageGenerationPages = async (
  scriptId: number,
  options: {
    promptType?: 'tag' | 'natural_language' | 'hybrid'
  } = {},
): Promise<ImageGenerationPage[]> => {
  const result = await request<{ items: ImageGenerationPage[] }>(
    `/api/image-generation/scripts/${scriptId}/pages`,
    { query: { prompt_type: options.promptType } },
  )
  return result.items
}

export const listGenerationBatches = async (scriptId: number): Promise<GenerationTask[]> => {
  const result = await request<{ items: GenerationTask[] }>(
    `/api/image-generation/scripts/${scriptId}/batches`,
  )
  return result.items
}

export const getGenerationBatch = (batchTaskId: number): Promise<GenerationTask> =>
  request<GenerationTask>(`/api/image-generation/batches/${batchTaskId}`)

export const selectGeneratedImage = (
  pageId: number,
  imageId: number,
  options: {
    expectedRevision: number
    promptType?: 'tag' | 'natural_language' | 'hybrid'
  },
): Promise<ImageGenerationPage> =>
  request<ImageGenerationPage>(`/api/image-generation/pages/${pageId}/images/${imageId}/select`, {
    method: 'POST',
    query: { expected_revision: options.expectedRevision, prompt_type: options.promptType },
  })

export const restoreImageSelection = (
  pageId: number,
  previous: {expected_revision: number; expected_image_id: number; previous_image_id: number | null; previous_under_review: boolean},
) => request<void>('/api/image-generation/pages/'+pageId+'/selection/restore', {
  method:'POST', body: JSON.stringify(previous),
})

export const getGenerationRun = (runId: number): Promise<GenerationRun> =>
  request<GenerationRun>(`/api/image-generation/runs/${runId}`)

export const generateImagesForScript = (
  scriptId: number,
  payload: GenerateImagesPayload & { page_ids: number[] },
): Promise<GenerationTaskJobResponse> =>
  request<GenerationTaskJobResponse>(`/api/image-generation/scripts/${scriptId}/generate`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const continueImagesForBatch = (
  batchTaskId: number,
  payload: Omit<GenerateImagesPayload, 'expected_scope' | 'width' | 'height' | 'negative_prompt' | 'negative_prompt_preset_id'>,
): Promise<GenerationTaskJobResponse> =>
  request<GenerationTaskJobResponse>(`/api/image-generation/batches/${batchTaskId}/continue`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const generateImagesForPage = (
  pageId: number,
  payload: GenerateImagesPayload,
): Promise<GenerationTaskJobResponse> =>
  request<GenerationTaskJobResponse>(`/api/image-generation/pages/${pageId}/generate`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export type { ComicScript }
