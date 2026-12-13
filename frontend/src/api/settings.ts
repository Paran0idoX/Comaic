import { request } from './http'

export type LLMProvider =
  | 'openai_compatible'
  | 'deepseek'
  | 'anthropic'
  | 'google_genai'
  | 'mistralai'
  | 'groq'
  | 'cohere'
  | 'ollama'
  | 'aws_bedrock'
  | 'xai'

export type LLMConfig = {
  id: number
  name: string
  provider: LLMProvider
  base_url: string
  model_names: string[]
  default_model: string
  api_key: string | null
  api_key_set: boolean
  is_active: boolean
  updated_at: string
}

export type LLMProviderOption = {
  value: LLMProvider
  label: string
  requires_base_url: boolean
  model_prefixes: string[]
}

export type LLMConfigListResponse = {
  items: LLMConfig[]
  active_config_id: number | null
}

export type CreateLLMConfigPayload = {
  name: string
  provider: LLMProvider
  base_url?: string | null
  model_names: string[]
  default_model?: string | null
  api_key?: string | null
  is_active?: boolean
}

export type UpdateLLMConfigPayload = {
  name: string
  provider: LLMProvider
  base_url?: string | null
  model_names: string[]
  default_model?: string | null
  api_key?: string | null
  clear_api_key?: boolean
}

export type TestLLMConfigPayload = {
  config_id?: number | null
  provider?: LLMProvider | null
  base_url?: string | null
  model?: string | null
  api_key?: string | null
  clear_api_key?: boolean
}

export type AIOutputLanguage = 'follow_ui' | 'zh' | 'en'
export type ResolvedOutputLanguage = 'zh' | 'en'
export type AIOutputLanguageOverride = AIOutputLanguage | null

export type AppSettings = {
  script_section_max_concurrency: number
  ai_output_language: AIOutputLanguage
}

export type UpdateAppSettingsPayload = Partial<AppSettings>

export type SystemPrompt = {
  key: string
  content: string
  default_content: string
  is_overridden: boolean
  default_files: string[]
}

export const listSystemPrompts = (): Promise<SystemPrompt[]> =>
  request<SystemPrompt[]>('/api/settings/system-prompts')

export const updateSystemPrompt = (key: string, content: string | null): Promise<SystemPrompt> =>
  request<SystemPrompt>(`/api/settings/system-prompts/${encodeURIComponent(key)}`, {
    method: 'PUT', body: JSON.stringify({ content }),
  })

export const listModelSystemPrompts = (configId: number): Promise<SystemPrompt[]> =>
  request<SystemPrompt[]>(`/api/settings/llm/configs/${configId}/system-prompts`)

export const updateModelSystemPrompt = (
  configId: number, model: string, content: string | null,
): Promise<SystemPrompt> =>
  request<SystemPrompt>(`/api/settings/llm/configs/${configId}/system-prompts`, {
    method: 'PUT', body: JSON.stringify({ model, content }),
  })

export const listLLMConfigs = (): Promise<LLMConfigListResponse> =>
  request<LLMConfigListResponse>('/api/settings/llm')

export const getAppSettings = (): Promise<AppSettings> =>
  request<AppSettings>('/api/settings/app')

export const updateAppSettings = (payload: UpdateAppSettingsPayload): Promise<AppSettings> =>
  request<AppSettings>('/api/settings/app', {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const listLLMProviders = (): Promise<LLMProviderOption[]> =>
  request<LLMProviderOption[]>('/api/settings/llm/providers')

export const createLLMConfig = (payload: CreateLLMConfigPayload): Promise<LLMConfig> =>
  request<LLMConfig>('/api/settings/llm/configs', {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const updateLLMConfig = (
  configId: number,
  payload: UpdateLLMConfigPayload,
): Promise<LLMConfig> =>
  request<LLMConfig>(`/api/settings/llm/configs/${configId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const deleteLLMConfig = (configId: number): Promise<void> =>
  request<void>(`/api/settings/llm/configs/${configId}`, {
    method: 'DELETE',
  })

export const activateLLMConfig = (configId: number): Promise<LLMConfig> =>
  request<LLMConfig>(`/api/settings/llm/configs/${configId}/activate`, {
    method: 'POST',
  })

export const testLLMConfig = (payload: TestLLMConfigPayload): Promise<{ ok: boolean }> =>
  request<{ ok: boolean }>('/api/settings/llm/test', {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export type JevConfig = {
  base_url: string
  model: string
  api_key: string | null
  api_key_set: boolean
  script_supervisor_enabled: boolean
  pass_threshold: number
  updated_at: string | null
}

export type JevConfigPayload = Partial<Omit<JevConfig, 'api_key_set' | 'updated_at'>> & { clear_api_key?: boolean }

export const getJevConfig = (): Promise<JevConfig> => request('/api/settings/jev')

export const updateJevConfig = (payload: JevConfigPayload): Promise<JevConfig> =>
  request('/api/settings/jev', { method: 'PUT', body: JSON.stringify(payload) })

export const testJevConfig = (
  payload: Partial<Pick<JevConfigPayload, 'base_url' | 'model' | 'api_key' | 'clear_api_key'>> = {},
): Promise<{ ok: boolean; model: string }> =>
  request('/api/settings/jev/test', { method: 'POST', body: JSON.stringify(payload) })

export type ScriptReviewContextSource = 'outline' | 'section_plan' | 'page_plan' | 'bound_scene'
  | 'bound_character_baselines' | 'bound_characters' | 'page_conditions'
  | 'section_scenes' | 'section_characters' | 'outline_characters'
export type ScriptReviewRule = {
  id: string
  name: string
  criterion: string
  allowed_examples: string
  blocked_examples: string
  enabled: boolean
  jev_context_sources: ScriptReviewContextSource[]
}
export type ScriptReviewRules = { rules: ScriptReviewRule[]; defaults: ScriptReviewRule[]
  context_options: ScriptReviewContextSource[]; updated_at: string | null }
export type ScriptTrialCheck = {
  rule_id: string; choice: 'pass' | 'blocked' | 'uncertain' | null
  decision?: 'pass' | 'blocked' | 'uncertain' | null
  evidence?: { source_path: string; quote: string }[]; revision_suggestions?: string[]
  probabilities: Record<string, number> | null; passed: boolean | null; reason: string | null
  status: 'skipped' | 'completed' | 'failed' | null; reason_code: string | null
  context_sources: ScriptReviewContextSource[]; missing_context_sources: ScriptReviewContextSource[]
  model: string | null; usage: { input_tokens: number; output_tokens: number } | null
  queue_ms: number | null; elapsed_ms: number | null; request_bytes: number | null
}
export type ScriptTrialStage = {
  status: 'skipped' | 'completed' | 'failed'; reason_code: string | null; model: string | null
  elapsed_ms: number | null; usage: { input_tokens: number; output_tokens: number } | null; rule_results: ScriptTrialCheck[]
}
export type ScriptReviewTrial = {
  page_id: number; elapsed_ms: number
  review: { page_no: number; passed: boolean; summary: string; summary_code: string | null
    revision_suggestions: string[]; violated_rule_ids: string[]; review_source: 'jev' | 'llm' | 'structural' }
  structural: ScriptTrialStage; jev: ScriptTrialStage; llm: ScriptTrialStage
}
export const getScriptReviewRules = (): Promise<ScriptReviewRules> => request('/api/settings/script-review-rules')
export const updateScriptReviewRules = (rules: ScriptReviewRule[]): Promise<ScriptReviewRules> =>
  request('/api/settings/script-review-rules', { method: 'PUT', body: JSON.stringify({ rules }) })
export const testScriptReviewRules = (
  pageId: number,
  rules: ScriptReviewRule[],
  signal: AbortSignal,
  outputLanguage?: AIOutputLanguage | null,
): Promise<ScriptReviewTrial> => {
  const payload: Record<string, unknown> = { page_id: pageId, rules }
  if (outputLanguage) {
    payload.output_language = outputLanguage
  }
  return request('/api/settings/script-review-rules/test', {
    method: 'POST',
    body: JSON.stringify(payload),
    signal,
  })
}
