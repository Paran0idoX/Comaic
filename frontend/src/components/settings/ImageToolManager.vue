<script setup lang="ts">
import { Connection, Delete, EditPen, Plus, Search, Upload } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { InputInstance, UploadFile } from 'element-plus'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { apiErrorMessage } from '@/api/errors'
import {
  checkComfyUITool,
  createImageGenerationTool,
  deleteImageGenerationTool,
  listImageGenerationTools,
  updateImageGenerationTool,
  type ComfyUICheckResponse,
  type ImageGenerationTool,
} from '@/api/imageGeneration'
import {
  hasExplicitBindingSource,
  isJsonObjectString,
  parseJsonObjectValue,
  validateImageToolForm,
  type ImageToolDialogTab,
  type ImageToolFieldKey,
} from '@/components/settings/settingsUi'
import InfoTip from '@/components/workspace/InfoTip.vue'
import ReferenceToolConfiguration from '@/components/workspace/ReferenceToolConfiguration.vue'
import {
  parseComfyWorkflowGraph,
  toolSupportsNegativePrompt,
  type ComfyWorkflowNode,
} from '@/utils/comfyWorkflowParser'

// 设置页集中维护工具；参考图和漫画工作台只读取并选择已有配置。
const emit = defineEmits<{
  'dirty-change': [dirty: boolean]
}>()

const { t } = useI18n()
const workflows = ref<ImageGenerationTool[]>([])
const loading = ref(false)
const providerLabel = (provider: ImageGenerationTool['provider']) =>
  t(
    provider === 'openai_images_compatible'
      ? 'imageGeneration.workflows.kindOpenAIImagesCompatible'
      : provider === 'gemini_generate_content'
        ? 'imageGeneration.workflows.kindGeminiGenerateContent'
        : 'imageGeneration.workflows.kindComfyUI',
  )
const loadWorkflows = async () => {
  workflows.value = await listImageGenerationTools()
}

const workflowDialogVisible = ref(false)
const workflowDialogMode = ref<'create' | 'edit'>('create')
const activeDialogTab = ref<ImageToolDialogTab>('basic')
const workflowAdvancedSections = ref<string[]>([])
const savingWorkflow = ref(false)
const checkingComfyui = ref(false)
const comfyCheckResult = ref<ComfyUICheckResponse | null>(null)
const editingWorkflowId = ref<number | null>(null)
const bindingsJsonEdited = ref(false)
const initialDialogSnapshot = ref('')
const invalidFieldKey = ref<ImageToolFieldKey | null>(null)

const workflowDialogTabs = computed<Array<{ key: ImageToolDialogTab; label: string }>>(() => [
  { key: 'basic', label: t('imageGeneration.workflows.tabs.basic') },
  {
    key: 'workflow',
    label:
      workflowForm.provider === 'comfyui'
        ? t('imageGeneration.workflows.tabs.workflowComfy')
        : t('imageGeneration.workflows.tabs.workflowOpenAI'),
  },
  { key: 'advanced', label: t('imageGeneration.workflows.tabs.advanced') },
])

const workflowEndpointSummary = (workflow: ImageGenerationTool) =>
  workflow.provider === 'openai_images_compatible' ||
  workflow.provider === 'gemini_generate_content'
    ? [workflow.api_base_url, workflow.model].filter(Boolean).join(' · ')
    : workflow.comfy_base_url || t('imageGeneration.workflows.comfyBaseUrlDefault')

const nameInputRef = ref<InputInstance | null>(null)
const workflowJsonInputRef = ref<InputInstance | null>(null)
const apiBaseUrlInputRef = ref<InputInstance | null>(null)
const modelInputRef = ref<InputInstance | null>(null)
const positiveNodeInputRef = ref<InputInstance | null>(null)
const positiveInputNameRef = ref<InputInstance | null>(null)
const seedNodeInputRef = ref<InputInstance | null>(null)
const seedInputNameRef = ref<InputInstance | null>(null)
const extraBodyInputRef = ref<InputInstance | null>(null)
const capabilitiesInputRef = ref<InputInstance | null>(null)
const bindingsInputRef = ref<InputInstance | null>(null)

const fieldInputRefs: Record<ImageToolFieldKey, typeof nameInputRef> = {
  name: nameInputRef,
  workflow_json: workflowJsonInputRef,
  api_base_url: apiBaseUrlInputRef,
  model: modelInputRef,
  positiveNodeId: positiveNodeInputRef,
  positiveInputName: positiveInputNameRef,
  seedNodeId: seedNodeInputRef,
  seedInputName: seedInputNameRef,
  extra_body_json: extraBodyInputRef,
  capabilities_json: capabilitiesInputRef,
  bindings_json: bindingsInputRef,
}

const workflowForm = reactive({
  name: '',
  provider: 'comfyui' as 'comfyui' | 'openai_images_compatible' | 'gemini_generate_content',
  prompt_type: 'natural_language' as 'tag' | 'natural_language' | 'hybrid',
  description: '',
  comfy_base_url: '',
  workflow_json: '',
  is_default: false,
  positiveNodeId: '',
  positiveInputName: 'text',
  negativeNodeId: '',
  negativeInputName: '',
  seedNodeId: '',
  seedInputName: '',
  widthNodeId: '',
  widthInputName: '',
  heightNodeId: '',
  heightInputName: '',
  api_base_url: '',
  endpoint_path: '/images/generations',
  api_key: '',
  model: '',
  size: '1024x1024',
  response_format: 'b64_json',
  seed_field_name: '',
  negative_prompt_field_name: '',
  extra_body_json: '',
  capabilities_json: '{\n  "features": ["txt2img"],\n  "limits": {}\n}',
  bindings_json: '{\n  "schema_version": 1,\n  "bindings": []\n}',
})

const serializeWorkflowForm = () => JSON.stringify({ ...workflowForm })
const workflowDialogDirty = computed(
  () =>
    workflowDialogVisible.value &&
    initialDialogSnapshot.value !== '' &&
    serializeWorkflowForm() !== initialDialogSnapshot.value,
)

const isJsonObjectText = (content: string) => isJsonObjectString(content)

const workflowJsonValid = computed(
  () => workflowForm.workflow_json.trim().length > 0 && isJsonObjectText(workflowForm.workflow_json),
)
const advancedJsonValid = computed(
  () =>
    isJsonObjectText(workflowForm.capabilities_json) &&
    isJsonObjectText(workflowForm.bindings_json),
)
const explicitBindings = computed(() => parseJsonObjectValue(workflowForm.bindings_json)?.bindings)
const hasExplicitBindings = computed(
  () => Array.isArray(explicitBindings.value) && explicitBindings.value.length > 0,
)
/** 显式 binding 与后端一样优先，避免要求重复填写旧字段或用旧字段掩盖缺项。 */
const hasBindingSource = (bindings: unknown, source: string) =>
  hasExplicitBindingSource(bindings, source)

const promptMappingReady = computed(() =>
  bindingsJsonEdited.value && hasExplicitBindings.value
    ? hasBindingSource(explicitBindings.value, 'prompt.positive')
    : (workflowForm.positiveNodeId.trim().length > 0 &&
        workflowForm.positiveInputName.trim().length > 0) ||
      hasBindingSource(explicitBindings.value, 'prompt.positive'),
)
const canParseWorkflowNodes = computed(
  () => workflowForm.provider === 'comfyui' && workflowJsonValid.value,
)
const canSaveWorkflow = computed(() => {
  if (!workflowForm.name.trim() || !advancedJsonValid.value || savingWorkflow.value) {
    return false
  }
  if (workflowForm.provider === 'comfyui') {
    const seedFieldsMatch =
      Boolean(workflowForm.seedNodeId.trim()) === Boolean(workflowForm.seedInputName.trim())
    return (
      workflowJsonValid.value &&
      promptMappingReady.value &&
      (bindingsJsonEdited.value || seedFieldsMatch)
    )
  }
  return (
    workflowForm.api_base_url.trim().length > 0 &&
    workflowForm.model.trim().length > 0 &&
    (!workflowForm.extra_body_json.trim() || isJsonObjectText(workflowForm.extra_body_json))
  )
})

const resetWorkflowForm = () => {
  workflowForm.name = ''
  workflowForm.provider = 'comfyui'
  workflowForm.prompt_type = 'natural_language'
  workflowForm.description = ''
  workflowForm.comfy_base_url = ''
  workflowForm.workflow_json = ''
  workflowForm.is_default = false
  workflowForm.positiveNodeId = ''
  workflowForm.positiveInputName = 'text'
  workflowForm.negativeNodeId = ''
  workflowForm.negativeInputName = ''
  workflowForm.seedNodeId = ''
  workflowForm.seedInputName = ''
  workflowForm.widthNodeId = ''
  workflowForm.widthInputName = ''
  workflowForm.heightNodeId = ''
  workflowForm.heightInputName = ''
  comfyCheckResult.value = null
  workflowForm.api_base_url = ''
  workflowForm.endpoint_path = '/images/generations'
  workflowForm.api_key = ''
  workflowForm.model = ''
  workflowForm.size = '1024x1024'
  workflowForm.response_format = 'b64_json'
  workflowForm.seed_field_name = ''
  workflowForm.negative_prompt_field_name = ''
  workflowForm.extra_body_json = ''
  workflowForm.capabilities_json = '{\n  "features": ["txt2img"],\n  "limits": {}\n}'
  workflowForm.bindings_json = '{\n  "schema_version": 1,\n  "bindings": []\n}'
  bindingsJsonEdited.value = false
  invalidFieldKey.value = null
}

const parseWorkflowJson = (content: string) => {
  try {
    const parsed = JSON.parse(content) as unknown
    if (parsed === null || Array.isArray(parsed) || typeof parsed !== 'object') {
      throw new Error('Workflow JSON must be an object.')
    }
    return parsed as Record<string, ComfyWorkflowNode>
  } catch {
    ElMessage.error(t('imageGeneration.errors.workflowJsonInvalid'))
    return null
  }
}

/** 通用图结构解析：一次同步正向/负向（含 ZeroOut）、种子、宽高与 LoadImage 参考图槽位。 */
const applyWorkflowCandidates = (workflow: Record<string, ComfyWorkflowNode>) => {
  const parsed = parseComfyWorkflowGraph(workflow)
  const summaryParts: string[] = []

  if (parsed.positive) {
    workflowForm.positiveNodeId = parsed.positive.nodeId
    workflowForm.positiveInputName = parsed.positive.inputName
    summaryParts.push(
      t('imageGeneration.workflows.parsedPositive', { node: parsed.positive.nodeId }),
    )
  } else {
    ElMessage.warning(t('imageGeneration.messages.workflowPositiveNotFound'))
  }

  if (parsed.negativeZeroedOut) {
    workflowForm.negativeNodeId = ''
    workflowForm.negativeInputName = ''
    summaryParts.push(t('imageGeneration.workflows.parsedNegativeZeroOut'))
  } else if (parsed.negative) {
    workflowForm.negativeNodeId = parsed.negative.nodeId
    workflowForm.negativeInputName = parsed.negative.inputName
    summaryParts.push(
      t('imageGeneration.workflows.parsedNegative', { node: parsed.negative.nodeId }),
    )
  }

  if (parsed.seed) {
    workflowForm.seedNodeId = parsed.seed.nodeId
    workflowForm.seedInputName = parsed.seed.inputName
    summaryParts.push(t('imageGeneration.workflows.parsedSeed', { node: parsed.seed.nodeId }))
  } else {
    ElMessage.warning(t('imageGeneration.messages.workflowSeedNotFound'))
  }

  if (parsed.width && parsed.height) {
    workflowForm.widthNodeId = parsed.width.nodeId
    workflowForm.widthInputName = parsed.width.inputName
    workflowForm.heightNodeId = parsed.height.nodeId
    workflowForm.heightInputName = parsed.height.inputName
    summaryParts.push(t('imageGeneration.workflows.parsedSize', { node: parsed.width.nodeId }))
  }

  if (parsed.referenceSlots.length > 0) {
    const existingBindings = parseJsonObjectValue(workflowForm.bindings_json) ?? {
      schema_version: 1,
      bindings: [],
    }
    const nextBindings = mergeStandardBindings({
      ...existingBindings,
      reference_slots: parsed.referenceSlots,
    })
    workflowForm.bindings_json = JSON.stringify(nextBindings, null, 2)
    bindingsJsonEdited.value = false

    const existingCaps = parseJsonObjectValue(workflowForm.capabilities_json) ?? {
      features: ['txt2img'],
      limits: {},
    }
    const existingFeatures = Array.isArray(existingCaps.features)
      ? (existingCaps.features as string[])
      : ['txt2img']
    const existingRefCfg =
      existingCaps.reference_images && typeof existingCaps.reference_images === 'object'
        ? (existingCaps.reference_images as Record<string, unknown>)
        : {}
    const nextCaps = {
      ...existingCaps,
      features: [...new Set([...existingFeatures, 'txt2img', 'reference_image'])],
      reference_images: {
        requires_canvas: false,
        transport: 'none',
        ...existingRefCfg,
        max_images: parsed.referenceSlots.length,
        label_format: parsed.suggestedLabelFormat ?? existingRefCfg.label_format ?? 'image_N',
      },
    }
    workflowForm.capabilities_json = JSON.stringify(nextCaps, null, 2)
    summaryParts.push(
      t('imageGeneration.workflows.parsedRefSlots', { count: parsed.referenceSlots.length }),
    )
  }

  if (summaryParts.length > 0) {
    ElMessage.success(
      t('imageGeneration.workflows.parsedSummary', { summary: summaryParts.join(' · ') }),
    )
  }
}

const runComfyUICheck = async () => {
  if (checkingComfyui.value) return
  checkingComfyui.value = true
  comfyCheckResult.value = null
  try {
    const result = await checkComfyUITool({
      comfy_base_url: workflowForm.comfy_base_url.trim() || null,
      workflow_json: workflowJsonValid.value ? workflowForm.workflow_json : null,
    })
    comfyCheckResult.value = result
    if (!result.reachable) {
      ElMessage.error(
        t('imageGeneration.workflows.checkComfyuiUnreachable', {
          url: result.base_url,
          error: result.error ?? '',
        }),
      )
    } else if (result.missing_node_types.length > 0) {
      ElMessage.warning(
        t('imageGeneration.workflows.checkComfyuiMissingNodes', {
          nodes: result.missing_node_types.join(', '),
        }),
      )
    } else {
      ElMessage.success(
        result.checked_node_types > 0
          ? t('imageGeneration.workflows.checkComfyuiOk', { count: result.checked_node_types })
          : t('imageGeneration.workflows.checkComfyuiReachableNoNodes', { url: result.base_url }),
      )
    }
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.errors.workflowJsonInvalid')))
  } finally {
    checkingComfyui.value = false
  }
}

const parseWorkflowNodesFromTextarea = () => {
  const workflow = parseWorkflowJson(workflowForm.workflow_json)
  if (workflow !== null) {
    applyWorkflowCandidates(workflow)
  }
}

const handleWorkflowFile = (file: File) => {
  const reader = new FileReader()
  reader.onload = () => {
    const content = String(reader.result ?? '')
    const workflow = parseWorkflowJson(content)
    if (workflow === null) {
      return
    }
    workflowForm.workflow_json = JSON.stringify(workflow, null, 2)
    applyWorkflowCandidates(workflow)
  }
  reader.onerror = () => {
    ElMessage.error(t('imageGeneration.errors.workflowJsonInvalid'))
  }
  reader.readAsText(file)
}

// auto-upload=false 时 before-upload 不会自动执行；用 on-change 读取浏览器本地文件。
const handleWorkflowFileChange = (uploadFile: UploadFile) => {
  if (uploadFile.raw === undefined) {
    ElMessage.error(t('imageGeneration.errors.workflowJsonInvalid'))
    return
  }
  handleWorkflowFile(uploadFile.raw)
}

const parseConfigurationObject = (content: string, field: string) => {
  try {
    const parsed = JSON.parse(content || '{}') as unknown
    if (parsed === null || Array.isArray(parsed) || typeof parsed !== 'object') {
      throw new Error(`${field} must be an object`)
    }
    return parsed as Record<string, unknown>
  } catch {
    throw new Error(t('imageGeneration.errors.configurationJsonInvalid', { field }))
  }
}

const mergeStandardBindings = (parsed: Record<string, unknown>) => {
  if (workflowForm.provider !== 'comfyui' || bindingsJsonEdited.value) {
    return parsed
  }
  const existing = Array.isArray(parsed.bindings)
    ? (parsed.bindings as Array<Record<string, unknown>>)
    : []
  const standardSources = new Set([
    'prompt.positive',
    'prompt.negative',
    'render.seed',
    'render.width',
    'render.height',
  ])
  const preserved = existing.filter(
    (item) => typeof item?.source === 'string' && !standardSources.has(item.source),
  )
  const merged: Array<Record<string, unknown>> = []
  for (const [source, nodeId, inputName] of [
    ['prompt.positive', workflowForm.positiveNodeId.trim(), workflowForm.positiveInputName.trim()],
    ['prompt.negative', workflowForm.negativeNodeId.trim(), workflowForm.negativeInputName.trim()],
    ['render.seed', workflowForm.seedNodeId.trim(), workflowForm.seedInputName.trim()],
    ['render.width', workflowForm.widthNodeId.trim(), workflowForm.widthInputName.trim()],
    ['render.height', workflowForm.heightNodeId.trim(), workflowForm.heightInputName.trim()],
  ] as const) {
    if (nodeId && inputName) {
      merged.push({ source, node_id: nodeId, input_name: inputName })
    }
  }
  return {
    schema_version: 1,
    ...parsed,
    bindings: [...merged, ...preserved],
  }
}

const workflowPayload = () => ({
  name: workflowForm.name.trim(),
  provider: workflowForm.provider,
  prompt_type: workflowForm.prompt_type,
  description: workflowForm.description.trim() || null,
  is_default: workflowForm.is_default,
  capabilities: parseConfigurationObject(
    workflowForm.capabilities_json,
    t('imageGeneration.workflows.capabilities'),
  ),
  bindings: mergeStandardBindings(
    parseConfigurationObject(workflowForm.bindings_json, t('imageGeneration.workflows.bindings')),
  ),
  comfy_base_url: workflowForm.comfy_base_url.trim() || null,
  workflow_json: workflowForm.workflow_json.trim() || null,
  api_base_url: workflowForm.api_base_url.trim() || null,
  endpoint_path: workflowForm.endpoint_path.trim() || null,
  api_key: workflowForm.api_key.trim() || null,
  model: workflowForm.model.trim() || null,
  size: workflowForm.size.trim() || null,
  response_format: workflowForm.response_format.trim() || null,
  seed_field_name: workflowForm.seed_field_name.trim() || null,
  negative_prompt_field_name: workflowForm.negative_prompt_field_name.trim() || null,
  extra_body_json: workflowForm.extra_body_json.trim() || null,
})

const formatExtraBodyJson = () => {
  const content = workflowForm.extra_body_json.trim()
  if (!content) return
  const parsed = parseJsonObjectValue(content)
  if (parsed !== null) {
    workflowForm.extra_body_json = JSON.stringify(parsed, null, 2)
  }
}

let pendingFocusCleanup: (() => void) | null = null

const cancelPendingFocus = () => {
  pendingFocusCleanup?.()
  pendingFocusCleanup = null
}

const focusInvalidField = async (field: ImageToolFieldKey, expandedSection = false) => {
  cancelPendingFocus()
  await nextTick()
  const scrollAndFocus = (behavior: ScrollBehavior) => {
    const targetRef = fieldInputRefs[field]?.value
    if (!targetRef) return null
    const rootEl = (targetRef as unknown as { $el?: HTMLElement }).$el
    rootEl?.scrollIntoView?.({ block: 'center', behavior })
    targetRef.focus?.()
    return rootEl ?? null
  }

  const reducedMotion =
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches

  const rootEl = scrollAndFocus(reducedMotion || expandedSection ? 'auto' : 'smooth')
  if (!expandedSection || reducedMotion || !rootEl || typeof rootEl.closest !== 'function') {
    return
  }

  // Element Plus el-collapse 展开带 ~300ms 高度过渡，待展开定型后再补一次滚入可视区与聚焦，避免目标输入项留在弹窗视口外。
  const collapseWrap = rootEl.closest<HTMLElement>('.el-collapse-item__wrap')
  if (!collapseWrap) return

  let settled = false
  const settle = () => {
    if (settled) return
    settled = true
    cancelPendingFocus()
    if (!workflowDialogVisible.value || invalidFieldKey.value !== field) return
    scrollAndFocus('auto')
  }
  const onTransitionEnd = (event: TransitionEvent) => {
    if (event.target === collapseWrap && (event.propertyName === 'height' || event.propertyName === 'max-height')) {
      settle()
    }
  }
  collapseWrap.addEventListener('transitionend', onTransitionEnd)
  const timer = setTimeout(settle, 360)
  pendingFocusCleanup = () => {
    collapseWrap.removeEventListener('transitionend', onTransitionEnd)
    clearTimeout(timer)
  }
}

const openCreateWorkflow = () => {
  workflowDialogMode.value = 'create'
  editingWorkflowId.value = null
  resetWorkflowForm()
  activeDialogTab.value = 'basic'
  workflowAdvancedSections.value = []
  initialDialogSnapshot.value = serializeWorkflowForm()
  workflowDialogVisible.value = true
}

const openEditWorkflow = (workflow: ImageGenerationTool) => {
  workflowDialogMode.value = 'edit'
  editingWorkflowId.value = workflow.id
  workflowForm.name = workflow.name
  workflowForm.provider = workflow.provider
  workflowForm.prompt_type = workflow.prompt_type
  workflowForm.description = workflow.description ?? ''
  workflowForm.comfy_base_url = workflow.comfy_base_url ?? ''
  workflowForm.workflow_json = workflow.workflow_json ?? ''
  workflowForm.is_default = workflow.is_default
  const existingBindings = Array.isArray(workflow.bindings?.bindings) ? workflow.bindings.bindings : []
  const bindingFor = (source: string) => existingBindings.find((item) => item.source === source)
  workflowForm.positiveNodeId = bindingFor('prompt.positive')?.node_id ?? ''
  workflowForm.positiveInputName = bindingFor('prompt.positive')?.input_name ?? 'text'
  workflowForm.negativeNodeId = bindingFor('prompt.negative')?.node_id ?? ''
  workflowForm.negativeInputName = bindingFor('prompt.negative')?.input_name ?? ''
  workflowForm.seedNodeId = bindingFor('render.seed')?.node_id ?? ''
  workflowForm.seedInputName = bindingFor('render.seed')?.input_name ?? ''
  workflowForm.widthNodeId = bindingFor('render.width')?.node_id ?? ''
  workflowForm.widthInputName = bindingFor('render.width')?.input_name ?? ''
  workflowForm.heightNodeId = bindingFor('render.height')?.node_id ?? ''
  workflowForm.heightInputName = bindingFor('render.height')?.input_name ?? ''
  comfyCheckResult.value = null
  workflowForm.api_base_url = workflow.api_base_url ?? ''
  workflowForm.endpoint_path = workflow.endpoint_path ?? '/images/generations'
  workflowForm.api_key = workflow.api_key ?? ''
  workflowForm.model = workflow.model ?? ''
  workflowForm.size = workflow.size ?? '1024x1024'
  workflowForm.response_format = workflow.response_format ?? 'b64_json'
  workflowForm.seed_field_name = workflow.seed_field_name ?? ''
  workflowForm.negative_prompt_field_name = workflow.negative_prompt_field_name ?? ''
  workflowForm.extra_body_json = workflow.extra_body_json ?? ''
  workflowForm.capabilities_json = JSON.stringify(workflow.capabilities, null, 2)
  workflowForm.bindings_json = JSON.stringify(workflow.bindings, null, 2)
  bindingsJsonEdited.value = false
  invalidFieldKey.value = null
  activeDialogTab.value = 'basic'
  workflowAdvancedSections.value = []
  initialDialogSnapshot.value = serializeWorkflowForm()
  workflowDialogVisible.value = true
}

const discardWorkflowDialog = () => {
  initialDialogSnapshot.value = ''
  invalidFieldKey.value = null
  workflowDialogVisible.value = false
}

const requestCloseWorkflowDialog = async () => {
  if (savingWorkflow.value) return
  if (!workflowDialogDirty.value) {
    discardWorkflowDialog()
    return
  }
  try {
    await ElMessageBox.confirm(
      t('imageGeneration.workflows.closeUnsavedConfirm'),
      t('unsavedGuard.title'),
      {
        type: 'warning',
        confirmButtonText: t('unsavedGuard.confirm'),
        cancelButtonText: t('unsavedGuard.cancel'),
        distinguishCancelAndClose: true,
      },
    )
    discardWorkflowDialog()
  } catch {
    // 留在编辑窗继续编辑
  }
}

const handleDialogBeforeClose = (done: () => void) => {
  if (savingWorkflow.value) return
  if (!workflowDialogDirty.value) {
    initialDialogSnapshot.value = ''
    invalidFieldKey.value = null
    done()
    return
  }
  void ElMessageBox.confirm(
    t('imageGeneration.workflows.closeUnsavedConfirm'),
    t('unsavedGuard.title'),
    {
      type: 'warning',
      confirmButtonText: t('unsavedGuard.confirm'),
      cancelButtonText: t('unsavedGuard.cancel'),
      distinguishCancelAndClose: true,
    },
  )
    .then(() => {
      initialDialogSnapshot.value = ''
      invalidFieldKey.value = null
      done()
    })
    .catch(() => {
      // 取消关闭
    })
}

const saveWorkflow = async (): Promise<boolean> => {
  if (savingWorkflow.value) return false
  const issue = validateImageToolForm({
    name: workflowForm.name,
    provider: workflowForm.provider,
    workflow_json: workflowForm.workflow_json,
    positiveNodeId: workflowForm.positiveNodeId,
    positiveInputName: workflowForm.positiveInputName,
    seedNodeId: workflowForm.seedNodeId,
    seedInputName: workflowForm.seedInputName,
    api_base_url: workflowForm.api_base_url,
    model: workflowForm.model,
    extra_body_json: workflowForm.extra_body_json,
    capabilities_json: workflowForm.capabilities_json,
    bindings_json: workflowForm.bindings_json,
    bindingsJsonEdited: bindingsJsonEdited.value,
  })

  if (issue) {
    invalidFieldKey.value = issue.field
    const switchedTab = activeDialogTab.value !== issue.tab
    activeDialogTab.value = issue.tab
    const expandedSection = Boolean(
      issue.section && !workflowAdvancedSections.value.includes(issue.section),
    )
    if (issue.section && expandedSection) {
      workflowAdvancedSections.value = [...workflowAdvancedSections.value, issue.section]
    }
    const message = issue.fieldLabelKey
      ? t(issue.messageKey, { field: t(issue.fieldLabelKey) })
      : t(issue.messageKey)
    ElMessage.warning(message)
    await focusInvalidField(issue.field, expandedSection || switchedTab)
    return false
  }

  invalidFieldKey.value = null
  if (
    workflowForm.provider === 'openai_images_compatible' ||
    workflowForm.provider === 'gemini_generate_content'
  ) {
    formatExtraBodyJson()
  }

  let payload: ReturnType<typeof workflowPayload>
  try {
    payload = workflowPayload()
  } catch (error) {
    ElMessage.warning(
      error instanceof Error ? error.message : t('imageGeneration.errors.configurationJsonInvalid'),
    )
    return false
  }

  savingWorkflow.value = true
  try {
    if (workflowDialogMode.value === 'create' || editingWorkflowId.value === null) {
      await createImageGenerationTool(payload)
    } else {
      await updateImageGenerationTool(editingWorkflowId.value, payload)
    }
    initialDialogSnapshot.value = ''
    workflowDialogVisible.value = false
    await loadWorkflows()
    ElMessage.success(t('imageGeneration.messages.workflowSaved'))
    return true
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.errors.saveWorkflowFailed')))
    return false
  } finally {
    savingWorkflow.value = false
  }
}

const removeWorkflow = async (workflow: ImageGenerationTool) => {
  try {
    await ElMessageBox.confirm(
      t('imageGeneration.messages.deleteWorkflowConfirm', { name: workflow.name }),
      t('imageGeneration.actions.deleteWorkflow'),
      { type: 'warning' },
    )
    await deleteImageGenerationTool(workflow.id)
    await loadWorkflows()
    ElMessage.success(t('imageGeneration.messages.workflowDeleted'))
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') {
      ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.errors.deleteWorkflowFailed')))
    }
  }
}

watch(
  () => workflowForm.provider,
  (nextProvider, prevProvider) => {
    if (nextProvider === prevProvider || !workflowDialogVisible.value) return
    if (nextProvider === 'gemini_generate_content') {
      if (!workflowForm.api_base_url.trim()) {
        workflowForm.api_base_url = 'https://generativelanguage.googleapis.com/v1beta'
      }
      if (!workflowForm.endpoint_path.trim() || workflowForm.endpoint_path === '/images/generations') {
        workflowForm.endpoint_path = '/models/{model}:generateContent'
      }
    } else if (nextProvider === 'openai_images_compatible') {
      if (workflowForm.endpoint_path === '/models/{model}:generateContent') {
        workflowForm.endpoint_path = '/images/generations'
      }
    }
  },
)

watch(workflowDialogDirty, (dirty) => {
  emit('dirty-change', dirty)
})

watch(
  [invalidFieldKey, () => (invalidFieldKey.value ? workflowForm[invalidFieldKey.value] : null)],
  ([field, nextValue], [prevField, prevValue]) => {
    if (field !== null && field === prevField && nextValue !== prevValue) {
      invalidFieldKey.value = null
    }
  },
)

onMounted(async () => {
  loading.value = true
  try {
    await loadWorkflows()
  } catch (error) {
    ElMessage.error(apiErrorMessage(error, t, t('imageGeneration.errors.loadFailed')))
  } finally {
    loading.value = false
  }
})

onBeforeUnmount(() => {
  cancelPendingFocus()
  if (workflowDialogDirty.value) {
    emit('dirty-change', false)
  }
})

defineExpose({
  isDirty: workflowDialogDirty,
  canSaveWorkflow,
  save: saveWorkflow,
  discard: discardWorkflowDialog,
})
</script>

<template>
  <div v-loading="loading" class="image-tool-manager">
    <section class="sheet workflow-panel">
      <header class="panel-header">
        <div class="panel-header__copy">
          <div class="panel-header__title-row">
            <h2>{{ t('imageGeneration.workflows.title') }}</h2>
            <span v-if="workflows.length > 0" class="count-pill tabular">
              {{ workflows.length }}
            </span>
          </div>
        </div>
        <el-button type="primary" plain :icon="Plus" @click="openCreateWorkflow">
          {{ t('imageGeneration.actions.addWorkflow') }}
        </el-button>
      </header>

      <div class="workflow-list">
        <article v-for="workflow in workflows" :key="workflow.id" class="workflow-item">
          <div class="workflow-item__info">
            <div class="workflow-item__title">
              <strong>{{ workflow.name }}</strong>
              <el-tag size="small" effect="plain" :disable-transitions="true">
                {{ providerLabel(workflow.provider) }}
              </el-tag>
              <el-tag
                v-if="workflow.is_default"
                type="success"
                size="small"
                effect="plain"
                :disable-transitions="true"
              >
                {{ t('imageGeneration.workflows.default') }}
              </el-tag>
              <el-tag type="primary" size="small" effect="plain" :disable-transitions="true">
                {{ t(`imageSpecs.promptTypes.${workflow.prompt_type}`) }}
              </el-tag>
              <el-tag
                v-if="!toolSupportsNegativePrompt(workflow)"
                type="info"
                size="small"
                effect="plain"
                :disable-transitions="true"
              >
                {{ t('negativePresets.runNegativeButton') }}: {{ t('imageGeneration.negativePrompt.statusUnsupported') }}
              </el-tag>
            </div>
            <p v-if="workflow.description" class="workflow-item__desc">{{ workflow.description }}</p>
            <p class="workflow-item__endpoint">{{ workflowEndpointSummary(workflow) }}</p>
          </div>
          <div class="workflow-actions">
            <el-button link type="primary" :icon="EditPen" @click="openEditWorkflow(workflow)">
              {{ t('projects.edit') }}
            </el-button>
            <el-button link type="danger" :icon="Delete" @click="removeWorkflow(workflow)">
              {{ t('imageGeneration.actions.deleteWorkflow') }}
            </el-button>
          </div>
        </article>
        <el-empty
          v-if="workflows.length === 0"
          :description="t('imageGeneration.workflows.empty')"
        />
      </div>
    </section>

    <el-dialog
      v-if="workflowDialogVisible"
      v-model="workflowDialogVisible"
      destroy-on-close
      :before-close="handleDialogBeforeClose"
      :title="t('imageGeneration.workflows.editorTitle')"
      width="min(860px, 94vw)"
      class="workflow-dialog"
    >
      <div
        class="workflow-dialog__tabs"
        role="tablist"
        :aria-label="t('imageGeneration.workflows.editorTitle')"
      >
        <button
          v-for="tab in workflowDialogTabs"
          :key="tab.key"
          type="button"
          role="tab"
          class="workflow-dialog__tab"
          :class="{ 'is-active': activeDialogTab === tab.key }"
          :aria-selected="activeDialogTab === tab.key"
          :data-testid="`tool-dialog-tab-${tab.key}`"
          @click="activeDialogTab = tab.key"
        >
          {{ tab.label }}
        </button>
      </div>

      <el-form label-position="top" class="workflow-dialog__form">
        <div v-show="activeDialogTab === 'basic'" class="workflow-tab-pane">
          <div class="workflow-form-grid">
            <el-form-item :label="t('imageGeneration.workflows.name')" required>
              <el-input
                ref="nameInputRef"
                v-model="workflowForm.name"
                :aria-label="t('imageGeneration.workflows.name')"
                :aria-invalid="invalidFieldKey === 'name'"
                :placeholder="t('imageGeneration.workflows.namePlaceholder')"
              />
            </el-form-item>
            <el-form-item :label="t('imageGeneration.workflows.kind')">
              <el-select
                v-model="workflowForm.provider"
                :aria-label="t('imageGeneration.workflows.kind')"
              >
                <el-option :label="t('imageGeneration.workflows.kindComfyUI')" value="comfyui" />
                <el-option
                  :label="t('imageGeneration.workflows.kindOpenAIImagesCompatible')"
                  value="openai_images_compatible"
                />
                <el-option
                  :label="t('imageGeneration.workflows.kindGeminiGenerateContent')"
                  value="gemini_generate_content"
                />
              </el-select>
            </el-form-item>
            <el-form-item :label="t('imageGeneration.workflows.promptType')" required>
              <template #label>
                <span class="field-with-info">
                  {{ t('imageGeneration.workflows.promptType') }}
                  <InfoTip
                    :content="t('imageGeneration.workflows.structuredHint')"
                    :label="t('imageGeneration.workflows.promptType')"
                  />
                </span>
              </template>
              <el-select v-model="workflowForm.prompt_type">
                <el-option :label="t('imageSpecs.promptTypes.tag')" value="tag" />
                <el-option
                  :label="t('imageSpecs.promptTypes.natural_language')"
                  value="natural_language"
                />
                <el-option :label="t('imageSpecs.promptTypes.hybrid')" value="hybrid" />
              </el-select>
            </el-form-item>
          </div>

          <el-form-item :label="t('imageGeneration.workflows.descriptionLabel')">
            <el-input
              v-model="workflowForm.description"
              type="textarea"
              :rows="2"
              resize="none"
              :placeholder="t('imageGeneration.workflows.descriptionPlaceholder')"
            />
          </el-form-item>

          <div class="workflow-default-row">
            <el-checkbox v-model="workflowForm.is_default">
              {{ t('imageGeneration.workflows.setDefault') }}
            </el-checkbox>
          </div>
        </div>

        <div v-show="activeDialogTab === 'workflow'" class="workflow-tab-pane">
          <template v-if="workflowForm.provider === 'comfyui'">
            <el-form-item :label="t('imageGeneration.workflows.comfyBaseUrl')">
              <el-input
                v-model="workflowForm.comfy_base_url"
                type="url"
                :spellcheck="false"
                :placeholder="t('imageGeneration.workflows.comfyBaseUrlPlaceholder')"
              />
            </el-form-item>

            <el-form-item :label="t('imageGeneration.workflows.workflowJson')" required>
              <div class="workflow-json-bar">
                <div class="workflow-json-bar__actions">
                  <el-upload
                    accept=".json,application/json"
                    :show-file-list="false"
                    :auto-upload="false"
                    :on-change="handleWorkflowFileChange"
                  >
                    <el-button :icon="Upload" size="small">
                      {{ t('imageGeneration.workflows.importJson') }}
                    </el-button>
                  </el-upload>
                  <el-button
                    size="small"
                    :icon="Search"
                    :disabled="!canParseWorkflowNodes"
                    @click="parseWorkflowNodesFromTextarea"
                  >
                    {{ t('imageGeneration.actions.parseWorkflowNodes') }}
                  </el-button>
                  <el-button
                    size="small"
                    :icon="Connection"
                    :loading="checkingComfyui"
                    @click="runComfyUICheck"
                  >
                    {{
                      checkingComfyui
                        ? t('imageGeneration.workflows.checkingComfyui')
                        : t('imageGeneration.workflows.checkComfyui')
                    }}
                  </el-button>
                </div>
                <span
                  class="json-validation json-validation--inline"
                  :class="{ 'json-validation--invalid': !workflowJsonValid }"
                >
                  {{
                    workflowJsonValid
                      ? t('imageGeneration.workflows.jsonValid')
                      : t('imageGeneration.workflows.workflowJsonRequired')
                  }}
                </span>
              </div>
              <el-input
                ref="workflowJsonInputRef"
                v-model="workflowForm.workflow_json"
                type="textarea"
                :rows="8"
                resize="none"
                class="mono-textarea"
                :spellcheck="false"
                :aria-label="t('imageGeneration.workflows.workflowJson')"
                :aria-invalid="invalidFieldKey === 'workflow_json'"
              />
              <el-alert
                v-if="comfyCheckResult"
                class="comfy-check-alert"
                :type="
                  !comfyCheckResult.reachable
                    ? 'error'
                    : comfyCheckResult.missing_node_types.length > 0
                      ? 'warning'
                      : 'success'
                "
                :closable="false"
                show-icon
                :title="
                  !comfyCheckResult.reachable
                    ? t('imageGeneration.workflows.checkComfyuiUnreachable', {
                        url: comfyCheckResult.base_url,
                        error: comfyCheckResult.error ?? '',
                      })
                    : comfyCheckResult.missing_node_types.length > 0
                      ? t('imageGeneration.workflows.checkComfyuiMissingNodes', {
                          nodes: comfyCheckResult.missing_node_types.join(', '),
                        })
                      : comfyCheckResult.checked_node_types > 0
                        ? t('imageGeneration.workflows.checkComfyuiOk', {
                            count: comfyCheckResult.checked_node_types,
                          })
                        : t('imageGeneration.workflows.checkComfyuiReachableNoNodes', {
                            url: comfyCheckResult.base_url,
                          })
                "
              />
            </el-form-item>

            <section class="workflow-subsection">
              <div class="workflow-subsection__header">
                <h3>{{ t('imageGeneration.workflows.nodeMappingSection') }}</h3>
                <el-tag
                  v-if="!promptMappingReady"
                  type="warning"
                  size="small"
                  effect="plain"
                  :disable-transitions="true"
                >
                  {{ t('imageGeneration.workflows.nodeMappingRequired') }}
                </el-tag>
              </div>
              <div class="workflow-node-grid">
                <el-form-item
                  :label="t('imageGeneration.workflows.positiveNode')"
                  :required="!bindingsJsonEdited"
                >
                  <el-input
                    ref="positiveNodeInputRef"
                    v-model="workflowForm.positiveNodeId"
                    :spellcheck="false"
                    :aria-invalid="invalidFieldKey === 'positiveNodeId'"
                  />
                </el-form-item>
                <el-form-item
                  :label="t('imageGeneration.workflows.positiveInput')"
                  :required="!bindingsJsonEdited"
                >
                  <el-input
                    ref="positiveInputNameRef"
                    v-model="workflowForm.positiveInputName"
                    :spellcheck="false"
                    :aria-invalid="invalidFieldKey === 'positiveInputName'"
                  />
                </el-form-item>
                <el-form-item :label="t('imageGeneration.workflows.negativeNode')">
                  <el-input v-model="workflowForm.negativeNodeId" :spellcheck="false" />
                </el-form-item>
                <el-form-item :label="t('imageGeneration.workflows.negativeInput')">
                  <el-input v-model="workflowForm.negativeInputName" :spellcheck="false" />
                </el-form-item>
                <el-form-item :label="t('imageGeneration.workflows.seedNode')">
                  <el-input
                    ref="seedNodeInputRef"
                    v-model="workflowForm.seedNodeId"
                    :spellcheck="false"
                    :aria-invalid="invalidFieldKey === 'seedNodeId'"
                  />
                </el-form-item>
                <el-form-item :label="t('imageGeneration.workflows.seedInput')">
                  <el-input
                    ref="seedInputNameRef"
                    v-model="workflowForm.seedInputName"
                    :spellcheck="false"
                    :aria-invalid="invalidFieldKey === 'seedInputName'"
                  />
                </el-form-item>
                <el-form-item :label="t('imageGeneration.workflows.widthNode')">
                  <el-input v-model="workflowForm.widthNodeId" :spellcheck="false" />
                </el-form-item>
                <el-form-item :label="t('imageGeneration.workflows.widthInput')">
                  <el-input v-model="workflowForm.widthInputName" :spellcheck="false" />
                </el-form-item>
                <el-form-item :label="t('imageGeneration.workflows.heightNode')">
                  <el-input v-model="workflowForm.heightNodeId" :spellcheck="false" />
                </el-form-item>
                <el-form-item :label="t('imageGeneration.workflows.heightInput')">
                  <el-input v-model="workflowForm.heightInputName" :spellcheck="false" />
                </el-form-item>
              </div>
            </section>
          </template>

          <template v-else>
            <div class="workflow-two-col">
              <el-form-item :label="t('imageGeneration.workflows.apiBaseUrl')" required>
                <el-input
                  ref="apiBaseUrlInputRef"
                  v-model="workflowForm.api_base_url"
                  type="url"
                  :spellcheck="false"
                  :aria-invalid="invalidFieldKey === 'api_base_url'"
                  :placeholder="
                    workflowForm.provider === 'gemini_generate_content'
                      ? 'https://generativelanguage.googleapis.com/v1beta'
                      : 'https://api.example.com/v1…'
                  "
                />
              </el-form-item>
              <el-form-item :label="t('imageGeneration.workflows.endpointPath')">
                <el-input v-model="workflowForm.endpoint_path" :spellcheck="false" />
              </el-form-item>
              <el-form-item :label="t('imageGeneration.workflows.model')" required>
                <el-input
                  ref="modelInputRef"
                  v-model="workflowForm.model"
                  :spellcheck="false"
                  :aria-invalid="invalidFieldKey === 'model'"
                />
              </el-form-item>
              <el-form-item :label="t('imageGeneration.workflows.apiKey')">
                <el-input
                  v-model="workflowForm.api_key"
                  type="password"
                  show-password
                  autocomplete="off"
                  :spellcheck="false"
                />
              </el-form-item>
            </div>

            <section class="workflow-subsection">
              <div class="workflow-subsection__header">
                <h3>{{ t('imageGeneration.workflows.providerOptionsSection') }}</h3>
              </div>
              <div class="workflow-two-col">
                <el-form-item :label="t('imageGeneration.workflows.size')">
                  <el-input
                    v-model="workflowForm.size"
                    :spellcheck="false"
                    placeholder="1024x1024"
                  />
                </el-form-item>
                <el-form-item
                  v-if="workflowForm.provider !== 'gemini_generate_content'"
                  :label="t('imageGeneration.workflows.responseFormat')"
                >
                  <el-select v-model="workflowForm.response_format" allow-create filterable>
                    <el-option label="b64_json" value="b64_json" />
                    <el-option label="url" value="url" />
                  </el-select>
                </el-form-item>
                <el-form-item :label="t('imageGeneration.workflows.seedFieldName')">
                  <el-input v-model="workflowForm.seed_field_name" :spellcheck="false" />
                </el-form-item>
                <el-form-item :label="t('imageGeneration.workflows.negativePromptFieldName')">
                  <el-input v-model="workflowForm.negative_prompt_field_name" :spellcheck="false" />
                </el-form-item>
              </div>
            </section>
          </template>
        </div>

        <div v-show="activeDialogTab === 'advanced'" class="workflow-tab-pane">
          <ReferenceToolConfiguration
            v-model="workflowForm.capabilities_json"
            :provider="workflowForm.provider"
            flat
          />

          <el-form-item
            v-if="
              workflowForm.provider === 'openai_images_compatible' ||
              workflowForm.provider === 'gemini_generate_content'
            "
            :label="t('imageGeneration.workflows.extraBodyJson')"
          >
            <el-input
              ref="extraBodyInputRef"
              v-model="workflowForm.extra_body_json"
              type="textarea"
              :rows="5"
              resize="none"
              class="mono-textarea"
              :spellcheck="false"
              :aria-invalid="invalidFieldKey === 'extra_body_json'"
            />
            <p
              v-if="workflowForm.extra_body_json.trim()"
              class="json-validation"
              :class="{
                'json-validation--invalid': !isJsonObjectText(workflowForm.extra_body_json),
              }"
            >
              {{
                isJsonObjectText(workflowForm.extra_body_json)
                  ? t('imageGeneration.workflows.jsonValid')
                  : t('imageGeneration.workflows.jsonInvalid')
              }}
            </p>
          </el-form-item>

          <section class="workflow-subsection workflow-subsection--borderless">
            <div class="workflow-subsection__header">
              <h3>{{ t('imageGeneration.workflows.advancedSection') }}</h3>
            </div>
            <div class="workflow-structured-grid">
              <el-form-item :label="t('imageGeneration.workflows.capabilities')">
                <el-input
                  ref="capabilitiesInputRef"
                  v-model="workflowForm.capabilities_json"
                  type="textarea"
                  :rows="7"
                  resize="none"
                  class="mono-textarea"
                  :spellcheck="false"
                  :aria-invalid="invalidFieldKey === 'capabilities_json'"
                />
                <p
                  class="json-validation"
                  :class="{
                    'json-validation--invalid': !isJsonObjectText(workflowForm.capabilities_json),
                  }"
                >
                  {{
                    isJsonObjectText(workflowForm.capabilities_json)
                      ? t('imageGeneration.workflows.jsonValid')
                      : t('imageGeneration.workflows.jsonInvalid')
                  }}
                </p>
              </el-form-item>
              <el-form-item :label="t('imageGeneration.workflows.bindings')">
                <el-input
                  ref="bindingsInputRef"
                  v-model="workflowForm.bindings_json"
                  type="textarea"
                  :rows="7"
                  resize="none"
                  class="mono-textarea"
                  :spellcheck="false"
                  :aria-invalid="invalidFieldKey === 'bindings_json'"
                  @input="bindingsJsonEdited = true"
                />
                <p
                  class="json-validation"
                  :class="{
                    'json-validation--invalid': !isJsonObjectText(workflowForm.bindings_json),
                  }"
                >
                  {{
                    isJsonObjectText(workflowForm.bindings_json)
                      ? t('imageGeneration.workflows.jsonValid')
                      : t('imageGeneration.workflows.jsonInvalid')
                  }}
                </p>
              </el-form-item>
            </div>
          </section>
        </div>
      </el-form>
      <template #footer>
        <el-button :disabled="savingWorkflow" @click="requestCloseWorkflowDialog">
          {{ t('projects.cancel') }}
        </el-button>
        <el-button
          type="primary"
          :loading="savingWorkflow"
          :disabled="savingWorkflow"
          @click="saveWorkflow"
        >
          {{ t('projects.save') }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.image-tool-manager {
  min-width: 0;
}

.workflow-panel {
  padding: 20px 24px;
}

.panel-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
}

.panel-header__copy {
  min-width: 0;
}

.panel-header__title-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.panel-header h2 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}

.panel-header p {
  margin: 4px 0 0;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.55;
}

.workflow-list {
  display: grid;
  gap: 0;
  margin-top: 16px;
  border-top: 1px solid var(--c-border);
}

.workflow-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  padding: 14px 2px;
  border-bottom: 1px solid var(--c-border);
  background: var(--c-surface);
}

.workflow-item:last-child {
  border-bottom: 0;
  padding-bottom: 2px;
}

.workflow-item__info {
  flex: 1;
  min-width: 0;
}

.workflow-item__desc {
  margin: 5px 0 0;
  color: var(--c-ink-secondary);
  font-size: 13px;
  line-height: 1.5;
}

.workflow-item__endpoint {
  margin: 4px 0 0;
  color: var(--c-ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.workflow-item__title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.workflow-actions {
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  flex-shrink: 0;
  gap: 10px;
}

.workflow-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.workflow-dialog__tabs {
  display: flex;
  align-items: center;
  gap: 4px;
  margin: -4px 0 18px;
  border-bottom: 1px solid var(--c-border);
  overflow-x: auto;
}

.workflow-dialog__tab {
  position: relative;
  padding: 8px 14px;
  border: 0;
  background: transparent;
  color: var(--c-ink-secondary);
  font: inherit;
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition: color 140ms ease;
}

.workflow-dialog__tab:hover {
  color: var(--c-ink-primary);
}

.workflow-dialog__tab.is-active {
  color: var(--c-accent-text);
  font-weight: 600;
}

.workflow-dialog__tab.is-active::after {
  content: '';
  position: absolute;
  left: 8px;
  right: 8px;
  bottom: 0;
  height: 2px;
  border-radius: 2px 2px 0 0;
  background: var(--c-accent);
}

.workflow-tab-pane {
  min-width: 0;
}

.workflow-form-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0 14px;
}

.workflow-node-grid,
.workflow-two-col,
.workflow-structured-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 14px;
}

.workflow-default-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 16px;
  padding-top: 4px;
}

.workflow-json-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  width: 100%;
  margin-bottom: 8px;
  padding: 8px 12px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface-subtle);
}

.workflow-json-bar__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.workflow-json-bar__actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.mono-textarea :deep(textarea) {
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 1.55;
}

.workflow-subsection {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid var(--c-border);
}

.workflow-subsection--borderless {
  margin-top: 0;
  padding-top: 0;
  border-top: 0;
}

.workflow-subsection__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  margin-bottom: 12px;
}

.workflow-subsection__header h3 {
  margin: 0;
  color: var(--c-ink-primary);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.4;
}

.workflow-section-hint {
  margin: 0 0 12px;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.55;
}

.workflow-section-hint--inline {
  margin: 0;
}

.workflow-form-status {
  margin-top: 14px;
}

.json-validation {
  width: 100%;
  margin: 6px 0 0;
  color: var(--c-job-succeeded-fg);
  font-size: 12px;
}

.json-validation--inline {
  width: auto;
  margin: 0;
}

.json-validation--invalid {
  color: var(--c-job-failed-fg);
}

.comfy-check-alert {
  margin-top: 8px;
}

@media (max-width: 767.98px) {
  .workflow-panel {
    padding: 16px;
  }

  .panel-header {
    flex-wrap: wrap;
  }

  .workflow-form-grid,
  .workflow-node-grid,
  .workflow-two-col,
  .workflow-structured-grid {
    grid-template-columns: 1fr;
  }

  .workflow-item {
    flex-wrap: wrap;
    align-items: flex-start;
  }
}
</style>
