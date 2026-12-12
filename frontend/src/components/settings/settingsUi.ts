import type { ConsistencyThresholds } from '@/api/consistencyEvaluation'
import type { LLMProvider } from '@/api/settings'
import type { SettingsTabKey } from '@/components/layout/shellNavigation'

export const SETTINGS_TABS: readonly SettingsTabKey[] = [
  'general',
  'api',
  'image-tools',
  'prompts',
  'review-rules',
]

/** 解析系统设置页的 ?tab= 查询参数，未知或空值统一回退到 general。 */
export const parseSettingsTab = (raw: unknown): SettingsTabKey => {
  const candidate = Array.isArray(raw) ? raw[0] : raw
  if (
    candidate === 'general' ||
    candidate === 'api' ||
    candidate === 'image-tools' ||
    candidate === 'prompts' ||
    candidate === 'review-rules'
  ) {
    return candidate
  }
  return 'general'
}

export type LlmFormSnapshotInput = {
  name: string
  provider: LLMProvider
  base_url: string
  api_key: string
  clear_api_key: boolean
  model_names: string[]
  default_model: string
}

/** 序列化 LLM 配置表单用于精准脏检测，忽略列表对象引用差异。 */
export const serializeLlmForm = (form: LlmFormSnapshotInput): string =>
  JSON.stringify({
    name: form.name,
    provider: form.provider,
    base_url: form.base_url,
    api_key: form.api_key,
    clear_api_key: form.clear_api_key,
    model_names: [...form.model_names],
    default_model: form.default_model,
  })

/** 序列化一致性评测参考值表单用于脏检测。 */
export const serializeConsistencySettings = (settings: ConsistencyThresholds): string =>
  JSON.stringify({
    cids_cross_min: settings.cids_cross_min,
    cids_self_min: settings.cids_self_min,
    csd_cross_min: settings.csd_cross_min,
    csd_self_min: settings.csd_self_min,
    occm_min: settings.occm_min,
    copy_paste_max: settings.copy_paste_max,
  })

export type ImageToolCollapseSection = 'node-mapping' | 'provider-options' | 'structured-json'

export type ImageToolFieldKey =
  | 'name'
  | 'workflow_json'
  | 'api_base_url'
  | 'model'
  | 'positiveNodeId'
  | 'positiveInputName'
  | 'seedNodeId'
  | 'seedInputName'
  | 'extra_body_json'
  | 'capabilities_json'
  | 'bindings_json'

export type ImageToolValidationIssue = {
  field: ImageToolFieldKey
  section: ImageToolCollapseSection | null
  messageKey: string
  fieldLabelKey?: string
}

export type ImageToolFormValidationInput = {
  name: string
  provider: 'comfyui' | 'openai_images_compatible'
  workflow_json: string
  positiveNodeId: string
  positiveInputName: string
  seedNodeId: string
  seedInputName: string
  api_base_url: string
  model: string
  extra_body_json: string
  capabilities_json: string
  bindings_json: string
  bindingsJsonEdited: boolean
}

export const parseJsonObjectValue = (content: string): Record<string, unknown> | null => {
  try {
    const parsed = JSON.parse(content) as unknown
    return parsed !== null && !Array.isArray(parsed) && typeof parsed === 'object'
      ? (parsed as Record<string, unknown>)
      : null
  } catch {
    return null
  }
}

export const isJsonObjectString = (content: string): boolean => parseJsonObjectValue(content) !== null

export const hasExplicitBindingSource = (bindings: unknown, source: string): boolean =>
  Array.isArray(bindings) &&
  bindings.some(
    (binding) =>
      binding &&
      typeof binding === 'object' &&
      (binding as Record<string, unknown>).source === source &&
      typeof (binding as Record<string, unknown>).node_id === 'string' &&
      String((binding as Record<string, unknown>).node_id).trim().length > 0 &&
      typeof (binding as Record<string, unknown>).input_name === 'string' &&
      String((binding as Record<string, unknown>).input_name).trim().length > 0,
  )

/**
 * 按表单从上到下顺序校验生图工具表单，返回首个不合法字段及其所属折叠区，
 * 以便提交失败时自动展开折叠区并把焦点移到首个错误输入项。
 */
export const validateImageToolForm = (
  form: ImageToolFormValidationInput,
): ImageToolValidationIssue | null => {
  if (!form.name.trim()) {
    return {
      field: 'name',
      section: null,
      messageKey:
        form.provider === 'openai_images_compatible'
          ? 'imageGeneration.errors.emptyTool'
          : 'imageGeneration.errors.emptyWorkflow',
    }
  }

  const parsedBindings = parseJsonObjectValue(form.bindings_json)
  const explicitBindings = parsedBindings?.bindings
  const hasExplicitBindings = Array.isArray(explicitBindings) && explicitBindings.length > 0

  if (form.provider === 'comfyui') {
    if (!form.workflow_json.trim()) {
      return {
        field: 'workflow_json',
        section: null,
        messageKey: 'imageGeneration.errors.emptyWorkflow',
      }
    }
    if (!isJsonObjectString(form.workflow_json)) {
      return {
        field: 'workflow_json',
        section: null,
        messageKey: 'imageGeneration.errors.workflowJsonInvalid',
      }
    }
    if (form.bindingsJsonEdited && parsedBindings === null) {
      return {
        field: 'bindings_json',
        section: 'structured-json',
        messageKey: 'imageGeneration.errors.configurationJsonInvalid',
        fieldLabelKey: 'imageGeneration.workflows.bindings',
      }
    }
    const promptReady =
      form.bindingsJsonEdited && hasExplicitBindings
        ? hasExplicitBindingSource(explicitBindings, 'prompt.positive')
        : (form.positiveNodeId.trim().length > 0 && form.positiveInputName.trim().length > 0) ||
          hasExplicitBindingSource(explicitBindings, 'prompt.positive')
    if (!promptReady) {
      if (form.bindingsJsonEdited && hasExplicitBindings) {
        return {
          field: 'bindings_json',
          section: 'structured-json',
          messageKey: 'imageGeneration.workflows.nodeMappingRequired',
        }
      }
      return {
        field: !form.positiveNodeId.trim() ? 'positiveNodeId' : 'positiveInputName',
        section: 'node-mapping',
        messageKey: 'imageGeneration.workflows.nodeMappingRequired',
      }
    }
    const seedMismatch = Boolean(form.seedNodeId.trim()) !== Boolean(form.seedInputName.trim())
    if (!form.bindingsJsonEdited && seedMismatch) {
      return {
        field: !form.seedNodeId.trim() ? 'seedNodeId' : 'seedInputName',
        section: 'node-mapping',
        messageKey: 'imageGeneration.workflows.seedPairInvalid',
      }
    }
  } else {
    if (!form.api_base_url.trim()) {
      return {
        field: 'api_base_url',
        section: null,
        messageKey: 'imageGeneration.errors.emptyTool',
      }
    }
    if (!form.model.trim()) {
      return {
        field: 'model',
        section: null,
        messageKey: 'imageGeneration.errors.emptyTool',
      }
    }
    if (form.extra_body_json.trim() && !isJsonObjectString(form.extra_body_json)) {
      return {
        field: 'extra_body_json',
        section: 'provider-options',
        messageKey: 'imageGeneration.errors.extraBodyJsonInvalid',
      }
    }
  }

  if (!isJsonObjectString(form.capabilities_json)) {
    return {
      field: 'capabilities_json',
      section: 'structured-json',
      messageKey: 'imageGeneration.errors.configurationJsonInvalid',
      fieldLabelKey: 'imageGeneration.workflows.capabilities',
    }
  }

  if (parsedBindings === null) {
    return {
      field: 'bindings_json',
      section: 'structured-json',
      messageKey: 'imageGeneration.errors.configurationJsonInvalid',
      fieldLabelKey: 'imageGeneration.workflows.bindings',
    }
  }

  return null
}
