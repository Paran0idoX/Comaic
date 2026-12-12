<script setup lang="ts">
import { Delete, EditPen, MoreFilled, Plus, Search, UploadFilled } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { InputInstance, UploadFile } from 'element-plus'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { apiErrorMessage } from '@/api/errors'
import {
  createImageGenerationTool,
  deleteImageGenerationTool,
  listImageGenerationTools,
  updateImageGenerationTool,
  type ImageGenerationTool,
} from '@/api/imageGeneration'
import {
  hasExplicitBindingSource,
  isJsonObjectString,
  parseJsonObjectValue,
  validateImageToolForm,
  type ImageToolFieldKey,
} from '@/components/settings/settingsUi'
import ReferenceToolConfiguration from '@/components/workspace/ReferenceToolConfiguration.vue'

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
      : 'imageGeneration.workflows.kindComfyUI',
  )
const loadWorkflows = async () => {
  workflows.value = await listImageGenerationTools()
}

type WorkflowNode = {
  class_type?: unknown
  inputs?: Record<string, unknown>
}

type PromptNodeCandidate = {
  nodeId: string
  inputName: string
  text: string
}

type SeedNodeCandidate = {
  nodeId: string
  inputName: string
  classType: string
}

const workflowDialogVisible = ref(false)
const workflowDialogMode = ref<'create' | 'edit'>('create')
const workflowAdvancedSections = ref<string[]>([])
const savingWorkflow = ref(false)
const editingWorkflowId = ref<number | null>(null)
const bindingsJsonEdited = ref(false)
const initialDialogSnapshot = ref('')
const invalidFieldKey = ref<ImageToolFieldKey | null>(null)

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
  provider: 'comfyui' as 'comfyui' | 'openai_images_compatible',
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
    return parsed as Record<string, WorkflowNode>
  } catch {
    ElMessage.error(t('imageGeneration.errors.workflowJsonInvalid'))
    return null
  }
}

const isTextEncodeNode = (node: WorkflowNode) => {
  const classType = String(node.class_type ?? '')
  const inputs = node.inputs
  return (
    inputs !== undefined &&
    typeof inputs.text === 'string' &&
    (classType === 'CLIPTextEncode' || classType.includes('TextEncode'))
  )
}

const looksLikeNegativePrompt = (text: string) => {
  const normalized = text.toLowerCase()
  return ['negative', 'low quality', 'bad anatomy', 'blurry', 'watermark', 'worst quality'].some(
    (keyword) => normalized.includes(keyword),
  )
}

const findPositivePromptCandidate = (workflow: Record<string, WorkflowNode>) => {
  const candidates: PromptNodeCandidate[] = Object.entries(workflow)
    .filter(([, node]) => isTextEncodeNode(node))
    .map(([nodeId, node]) => ({
      nodeId,
      inputName: 'text',
      text: String(node.inputs?.text ?? ''),
    }))

  if (candidates.length === 0) {
    return { candidate: null, multiple: false }
  }

  const positiveCandidates = candidates.filter(
    (candidate) => !looksLikeNegativePrompt(candidate.text),
  )
  const candidate = positiveCandidates[0] ?? candidates[0] ?? null
  return {
    candidate,
    multiple: candidates.length > 1,
  }
}

const isSeedNode = (node: WorkflowNode) => {
  const classType = String(node.class_type ?? '')
  const inputs = node.inputs
  return (
    inputs !== undefined &&
    ('seed' in inputs || 'noise_seed' in inputs) &&
    (classType === 'KSampler' || classType === 'KSamplerAdvanced' || classType.includes('Sampler'))
  )
}

const findSeedCandidate = (workflow: Record<string, WorkflowNode>) => {
  const candidates: SeedNodeCandidate[] = Object.entries(workflow)
    .filter(([, node]) => isSeedNode(node))
    .map(([nodeId, node]) => ({
      nodeId,
      inputName:
        String(node.class_type ?? '') === 'KSamplerAdvanced' && 'noise_seed' in (node.inputs ?? {})
          ? 'noise_seed'
          : 'seed' in (node.inputs ?? {})
            ? 'seed'
            : 'noise_seed',
      classType: String(node.class_type ?? ''),
    }))

  if (candidates.length === 0) {
    return { candidate: null, multiple: false }
  }

  const candidate =
    candidates.find((item) => item.classType === 'KSampler') ??
    candidates.find((item) => item.classType === 'KSamplerAdvanced') ??
    candidates[0] ??
    null
  return {
    candidate,
    multiple: candidates.length > 1,
  }
}

const applyPositivePromptCandidate = (workflow: Record<string, WorkflowNode>) => {
  const { candidate, multiple } = findPositivePromptCandidate(workflow)
  if (candidate === null) {
    ElMessage.warning(t('imageGeneration.messages.workflowPositiveNotFound'))
    return
  }

  workflowForm.positiveNodeId = candidate.nodeId
  workflowForm.positiveInputName = candidate.inputName
  ElMessage.success(
    multiple
      ? t('imageGeneration.messages.workflowPositiveMultiple')
      : t('imageGeneration.messages.workflowPositiveParsed'),
  )
}

const applySeedCandidate = (workflow: Record<string, WorkflowNode>) => {
  const { candidate, multiple } = findSeedCandidate(workflow)
  if (candidate === null) {
    ElMessage.warning(t('imageGeneration.messages.workflowSeedNotFound'))
    return
  }

  workflowForm.seedNodeId = candidate.nodeId
  workflowForm.seedInputName = candidate.inputName
  ElMessage.success(
    multiple
      ? t('imageGeneration.messages.workflowSeedMultiple')
      : t('imageGeneration.messages.workflowSeedParsed'),
  )
}

const applyWorkflowCandidates = (workflow: Record<string, WorkflowNode>) => {
  applyPositivePromptCandidate(workflow)
  applySeedCandidate(workflow)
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
  const standardSources = new Set(['prompt.positive', 'prompt.negative', 'render.seed'])
  const preserved = existing.filter(
    (item) => typeof item?.source === 'string' && !standardSources.has(item.source),
  )
  const merged: Array<Record<string, unknown>> = []
  for (const [source, nodeId, inputName] of [
    ['prompt.positive', workflowForm.positiveNodeId.trim(), workflowForm.positiveInputName.trim()],
    ['prompt.negative', workflowForm.negativeNodeId.trim(), workflowForm.negativeInputName.trim()],
    ['render.seed', workflowForm.seedNodeId.trim(), workflowForm.seedInputName.trim()],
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
    await focusInvalidField(issue.field, expandedSection)
    return false
  }

  invalidFieldKey.value = null
  if (workflowForm.provider === 'openai_images_compatible') {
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
          <p>{{ t('imageGeneration.workflows.description') }}</p>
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
              <el-tag size="small" effect="plain">{{ providerLabel(workflow.provider) }}</el-tag>
              <el-tag v-if="workflow.is_default" type="success" size="small" effect="plain">
                {{ t('imageGeneration.workflows.default') }}
              </el-tag>
              <el-tag type="primary" size="small" effect="plain">
                {{ t(`imageSpecs.promptTypes.${workflow.prompt_type}`) }}
              </el-tag>
            </div>
            <p v-if="workflow.description">{{ workflow.description }}</p>
          </div>
          <div class="workflow-actions">
            <el-button link type="primary" :icon="EditPen" @click="openEditWorkflow(workflow)">
              {{ t('projects.edit') }}
            </el-button>
            <el-dropdown trigger="click">
              <el-button link :icon="MoreFilled" :aria-label="t('imageGeneration.actions.more')" />
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item :icon="Delete" @click="removeWorkflow(workflow)">
                    {{ t('imageGeneration.actions.deleteWorkflow') }}
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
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
      width="min(920px, 94vw)"
    >
      <el-form label-position="top">
        <h3 class="workflow-section-title">{{ t('imageGeneration.workflows.basicSection') }}</h3>
        <div class="workflow-form-grid">
          <el-form-item :label="t('imageGeneration.workflows.name')" required>
            <el-input
              ref="nameInputRef"
              v-model="workflowForm.name"
              :aria-label="t('imageGeneration.workflows.name')"
              :aria-invalid="invalidFieldKey === 'name'"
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
            </el-select>
          </el-form-item>
          <el-form-item :label="t('imageGeneration.workflows.promptType')" required>
            <el-select v-model="workflowForm.prompt_type">
              <el-option :label="t('imageSpecs.promptTypes.tag')" value="tag" />
              <el-option
                :label="t('imageSpecs.promptTypes.natural_language')"
                value="natural_language"
              />
              <el-option :label="t('imageSpecs.promptTypes.hybrid')" value="hybrid" />
            </el-select>
          </el-form-item>
          <el-form-item>
            <el-checkbox v-model="workflowForm.is_default">
              {{ t('imageGeneration.workflows.default') }}
            </el-checkbox>
          </el-form-item>
        </div>
        <el-form-item :label="t('imageGeneration.workflows.descriptionLabel')">
          <el-input v-model="workflowForm.description" />
        </el-form-item>
        <ReferenceToolConfiguration
          v-model="workflowForm.capabilities_json"
          :provider="workflowForm.provider"
        />

        <template v-if="workflowForm.provider === 'comfyui'">
          <h3 class="workflow-section-title">
            {{ t('imageGeneration.workflows.connectionSection') }}
          </h3>
          <el-form-item :label="t('imageGeneration.workflows.comfyBaseUrl')">
            <el-input
              v-model="workflowForm.comfy_base_url"
              :spellcheck="false"
              :placeholder="t('imageGeneration.workflows.comfyBaseUrlPlaceholder')"
            />
          </el-form-item>
          <el-form-item :label="t('imageGeneration.workflows.workflowJson')" required>
            <div class="workflow-json-tools">
              <el-upload
                drag
                accept=".json,application/json"
                :show-file-list="false"
                :auto-upload="false"
                :on-change="handleWorkflowFileChange"
                class="workflow-upload"
              >
                <el-icon class="workflow-upload__icon" aria-hidden="true"><UploadFilled /></el-icon>
                <div class="workflow-upload__text">
                  {{ t('imageGeneration.workflows.uploadHint') }}
                </div>
              </el-upload>
              <el-button
                :icon="Search"
                :disabled="!canParseWorkflowNodes"
                @click="parseWorkflowNodesFromTextarea"
              >
                {{ t('imageGeneration.actions.parseWorkflowNodes') }}
              </el-button>
            </div>
            <el-input
              ref="workflowJsonInputRef"
              v-model="workflowForm.workflow_json"
              type="textarea"
              :rows="12"
              resize="none"
              :spellcheck="false"
              :aria-label="t('imageGeneration.workflows.workflowJson')"
              :aria-invalid="invalidFieldKey === 'workflow_json'"
            />
            <p class="json-validation" :class="{ 'json-validation--invalid': !workflowJsonValid }">
              {{
                workflowJsonValid
                  ? t('imageGeneration.workflows.jsonValid')
                  : t('imageGeneration.workflows.workflowJsonRequired')
              }}
            </p>
          </el-form-item>
        </template>

        <template v-else>
          <h3 class="workflow-section-title">
            {{ t('imageGeneration.workflows.connectionSection') }}
          </h3>
          <div class="workflow-node-grid">
            <el-form-item :label="t('imageGeneration.workflows.apiBaseUrl')" required>
              <el-input
                ref="apiBaseUrlInputRef"
                v-model="workflowForm.api_base_url"
                :spellcheck="false"
                :aria-invalid="invalidFieldKey === 'api_base_url'"
                placeholder="https://api.example.com/v1"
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
        </template>

        <el-collapse v-model="workflowAdvancedSections" class="workflow-advanced">
          <el-collapse-item
            v-if="workflowForm.provider === 'comfyui'"
            name="node-mapping"
            :title="t('imageGeneration.workflows.nodeMappingSection')"
          >
            <el-alert
              v-if="!promptMappingReady"
              type="warning"
              :closable="false"
              :title="t('imageGeneration.workflows.nodeMappingRequired')"
            />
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
            </div>
          </el-collapse-item>

          <el-collapse-item
            v-else
            name="provider-options"
            :title="t('imageGeneration.workflows.providerOptionsSection')"
          >
            <div class="workflow-node-grid">
              <el-form-item :label="t('imageGeneration.workflows.size')">
                <el-input
                  v-model="workflowForm.size"
                  :spellcheck="false"
                  placeholder="1024x1024"
                />
              </el-form-item>
              <el-form-item :label="t('imageGeneration.workflows.responseFormat')">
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
            <el-form-item :label="t('imageGeneration.workflows.extraBodyJson')">
              <el-input
                ref="extraBodyInputRef"
                v-model="workflowForm.extra_body_json"
                type="textarea"
                :rows="7"
                resize="none"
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
          </el-collapse-item>

          <el-collapse-item
            name="structured-json"
            :title="t('imageGeneration.workflows.advancedSection')"
          >
            <p class="workflow-section-hint">{{ t('imageGeneration.workflows.advancedHint') }}</p>
            <div class="workflow-structured-grid">
              <el-form-item :label="t('imageGeneration.workflows.capabilities')">
                <el-input
                  ref="capabilitiesInputRef"
                  v-model="workflowForm.capabilities_json"
                  type="textarea"
                  :rows="8"
                  resize="none"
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
                  :rows="8"
                  resize="none"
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
          </el-collapse-item>
        </el-collapse>

        <el-alert
          v-if="!canSaveWorkflow && !savingWorkflow"
          class="workflow-form-status"
          type="info"
          :closable="false"
          :title="t('imageGeneration.workflows.formIncomplete')"
        />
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
  gap: 12px;
  margin-top: 18px;
}

.workflow-item {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
  background: var(--c-surface);
}

.workflow-item__info {
  min-width: 0;
}

.workflow-item p {
  margin: 6px 0 0;
  color: var(--c-ink-muted);
  font-size: 13px;
}

.workflow-item__title,
.workflow-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.workflow-form-grid,
.workflow-node-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}

.workflow-structured-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.workflow-json-tools {
  display: grid;
  gap: 12px;
  width: 100%;
  margin-bottom: 10px;
}

.workflow-section-title {
  margin: 20px 0 12px;
  color: var(--c-ink-primary);
  font-size: 14px;
  font-weight: 600;
}

.workflow-section-title:first-child {
  margin-top: 0;
}

.workflow-section-hint {
  margin: 0 0 12px;
  color: var(--c-ink-muted);
  font-size: 12px;
  line-height: 1.55;
}

.workflow-advanced {
  margin-top: 16px;
  border: 1px solid var(--c-border);
  border-radius: var(--radius-md);
}

.workflow-advanced :deep(.el-collapse-item__header) {
  padding: 0 14px;
  font-weight: 600;
  color: var(--c-ink-primary);
}

.workflow-advanced :deep(.el-collapse-item__content) {
  padding: 14px;
}

.workflow-form-status {
  margin-top: 16px;
}

.json-validation {
  width: 100%;
  margin: 6px 0 0;
  color: var(--c-job-succeeded-fg);
  font-size: 12px;
}

.json-validation--invalid {
  color: var(--c-job-failed-fg);
}

.workflow-upload {
  width: 100%;
}

.workflow-upload__icon {
  margin-bottom: 10px;
  color: var(--c-ink-muted);
  font-size: 32px;
}

.workflow-upload__text {
  color: var(--c-ink-muted);
  font-size: 13px;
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
  .workflow-structured-grid {
    grid-template-columns: 1fr;
  }

  .workflow-item {
    flex-wrap: wrap;
  }
}
</style>
