/**
 * 通用 ComfyUI 工作流图结构解析与工具能力辅助函数（纯函数，无模型名硬编码分支）。
 * 从 KSampler 图边反推正向/负向提示词、种子、宽高及 LoadImage 参考图槽位。
 */

import type { ImageGenerationTool } from '@/api/imageGeneration'

export type ComfyWorkflowNode = {
  class_type?: string
  inputs?: Record<string, unknown>
}

export type NodeInputTarget = {
  nodeId: string
  inputName: string
}

export type ComfyReferenceSlot = {
  node_id: string
  input_name: string
  disconnect: Array<{ node_id: string; input_name: string }>
}

export type ParsedComfyWorkflow = {
  positive: NodeInputTarget | null
  positiveMultiple: boolean
  negative: NodeInputTarget | null
  negativeZeroedOut: boolean
  seed: NodeInputTarget | null
  seedMultiple: boolean
  width: NodeInputTarget | null
  height: NodeInputTarget | null
  referenceSlots: ComfyReferenceSlot[]
  suggestedLabelFormat: 'image_N' | 'picture_N' | null
}

/** 判断生图工具是否声明了负向词消费入口，与后端 negative_prompt_resolver.supports_negative_prompt 对齐。 */
export const toolSupportsNegativePrompt = (
  tool: ImageGenerationTool | null | undefined,
): boolean => {
  if (!tool) return true
  if (tool.provider === 'comfyui') {
    return Boolean(tool.bindings?.bindings?.some((item) => item.source === 'prompt.negative'))
  }
  return Boolean((tool.negative_prompt_field_name ?? '').trim())
}

/** 按工具声明的 label_format 预览参考图编号标签，与后端 reference_prompt_service.format_reference_label 对齐。 */
export const formatReferenceSlotLabel = (
  index: number,
  total: number,
  labelFormat: 'image_N' | 'picture_N' | 'bracket_N' | null | undefined = 'image_N',
  locale: 'zh' | 'en' = 'zh',
): string => {
  if (labelFormat === 'picture_N') {
    return `<Picture ${index}>`
  }
  if (labelFormat === 'bracket_N') {
    return `[${index}]`
  }
  if (total > 1) {
    return `<image${index}>`
  }
  return locale === 'zh' ? '该参考图' : 'the image'
}

const extractLinkNodeId = (value: unknown): string | null => {
  if (
    Array.isArray(value) &&
    value.length >= 2 &&
    (typeof value[0] === 'string' || typeof value[0] === 'number')
  ) {
    return String(value[0])
  }
  return null
}

const isPositiveInteger = (value: unknown): boolean =>
  typeof value === 'number' && Number.isInteger(value) && value > 0

const looksLikeNegativeText = (text: string): boolean => {
  const normalized = text.toLowerCase()
  return [
    'negative',
    'low quality',
    'bad anatomy',
    'blurry',
    'watermark',
    'worst quality',
    '低质量',
    '模糊',
    '水印',
  ].some((keyword) => normalized.includes(keyword))
}

const promptInputNameForNode = (node: ComfyWorkflowNode): string | null => {
  const classType = String(node.class_type ?? '')
  const inputs = node.inputs
  if (!inputs) return null
  const isPromptCarrier =
    classType === 'CLIPTextEncode' ||
    classType.includes('TextEncode') ||
    classType.includes('Conditioning') ||
    classType.includes('Prompt')
  if (!isPromptCarrier) return null
  if (typeof inputs.prompt === 'string') return 'prompt'
  if (typeof inputs.text === 'string') return 'text'
  return null
}

const isZeroOutNode = (node: ComfyWorkflowNode | undefined): boolean => {
  if (!node) return false
  const classType = String(node.class_type ?? '')
  return classType.includes('ZeroOut')
}

const traceUpstream = (
  workflow: Record<string, ComfyWorkflowNode>,
  startId: string | null,
  predicate: (nodeId: string, node: ComfyWorkflowNode) => boolean,
): { nodeId: string; node: ComfyWorkflowNode } | null => {
  if (!startId) return null
  const visited = new Set<string>()
  const queue: string[] = [startId]
  while (queue.length > 0) {
    const currentId = queue.shift()!
    if (visited.has(currentId)) continue
    visited.add(currentId)
    const node = workflow[currentId]
    if (!node) continue
    if (predicate(currentId, node)) {
      return { nodeId: currentId, node }
    }
    for (const val of Object.values(node.inputs ?? {})) {
      const nextId = extractLinkNodeId(val)
      if (nextId && !visited.has(nextId)) {
        queue.push(nextId)
      }
    }
  }
  return null
}

const findSamplerCandidates = (workflow: Record<string, ComfyWorkflowNode>) =>
  Object.entries(workflow)
    .filter(([, node]) => {
      const classType = String(node.class_type ?? '')
      const inputs = node.inputs
      if (!inputs) return false
      return (
        classType === 'KSampler' ||
        classType === 'KSamplerAdvanced' ||
        classType.includes('Sampler')
      )
    })
    .map(([nodeId, node]) => ({ nodeId, node, classType: String(node.class_type ?? '') }))

const parseNumericSuffix = (text: string): number => {
  const match = text.match(/(\d+)(?!.*\d)/)
  return match ? Number(match[1]) : Number.MAX_SAFE_INTEGER
}

/** 通用解析 ComfyUI API Workflow JSON，自动推导正/负向提示词、种子、尺寸与参考图槽位。 */
export const parseComfyWorkflowGraph = (
  workflow: Record<string, ComfyWorkflowNode>,
): ParsedComfyWorkflow => {
  const samplers = findSamplerCandidates(workflow)
  const primarySampler =
    samplers.find((item) => item.classType === 'KSampler') ??
    samplers.find((item) => item.classType === 'KSamplerAdvanced') ??
    samplers[0] ??
    null

  // 1. Seed 节点探测（优先采样器，回退独立 Noise 节点）
  const seedCandidates: Array<NodeInputTarget & { classType: string }> = []
  for (const [nodeId, node] of Object.entries(workflow)) {
    const classType = String(node.class_type ?? '')
    const inputs = node.inputs
    if (!inputs) continue
    const isSeedCarrier =
      classType === 'KSampler' ||
      classType === 'KSamplerAdvanced' ||
      classType.includes('Sampler') ||
      classType.includes('Noise')
    if (!isSeedCarrier) continue
    if (classType === 'KSamplerAdvanced' && 'noise_seed' in inputs) {
      seedCandidates.push({ nodeId, inputName: 'noise_seed', classType })
    } else if ('seed' in inputs) {
      seedCandidates.push({ nodeId, inputName: 'seed', classType })
    } else if ('noise_seed' in inputs) {
      seedCandidates.push({ nodeId, inputName: 'noise_seed', classType })
    }
  }
  const chosenSeed =
    seedCandidates.find((item) => item.classType === 'KSampler') ??
    seedCandidates.find((item) => item.classType === 'KSamplerAdvanced') ??
    seedCandidates[0] ??
    null
  const seed: NodeInputTarget | null = chosenSeed
    ? { nodeId: chosenSeed.nodeId, inputName: chosenSeed.inputName }
    : null

  // 2. 正向 / 负向提示词探测（先沿采样器图边反推，缺失时回退文本节点扫描）
  const allPromptNodes = Object.entries(workflow)
    .map(([nodeId, node]) => {
      const inputName = promptInputNameForNode(node)
      return inputName
        ? {
            nodeId,
            inputName,
            text: String(node.inputs?.[inputName] ?? ''),
          }
        : null
    })
    .filter((item): item is { nodeId: string; inputName: string; text: string } => item !== null)

  let positive: NodeInputTarget | null = null
  let negative: NodeInputTarget | null = null
  let negativeZeroedOut = false

  if (primarySampler) {
    const posStart = extractLinkNodeId(primarySampler.node.inputs?.positive)
    const posMatch = traceUpstream(
      workflow,
      posStart,
      (_, node) => promptInputNameForNode(node) !== null,
    )
    if (posMatch) {
      positive = {
        nodeId: posMatch.nodeId,
        inputName: promptInputNameForNode(posMatch.node)!,
      }
    }

    const negStart = extractLinkNodeId(primarySampler.node.inputs?.negative)
    if (negStart && isZeroOutNode(workflow[negStart])) {
      negativeZeroedOut = true
    } else if (negStart) {
      const negMatch = traceUpstream(
        workflow,
        negStart,
        (id, node) => id !== positive?.nodeId && promptInputNameForNode(node) !== null,
      )
      if (negMatch) {
        negative = {
          nodeId: negMatch.nodeId,
          inputName: promptInputNameForNode(negMatch.node)!,
        }
      }
    }
  }

  if (!positive && allPromptNodes.length > 0) {
    const nonNegative = allPromptNodes.filter((item) => !looksLikeNegativeText(item.text))
    const picked = nonNegative[0] ?? allPromptNodes[0]
    if (picked) {
      positive = { nodeId: picked.nodeId, inputName: picked.inputName }
    }
  }
  if (!negative && !negativeZeroedOut && positive) {
    const remaining = allPromptNodes.filter((item) => item.nodeId !== positive!.nodeId)
    const explicitNeg = remaining.find((item) => looksLikeNegativeText(item.text))
    if (explicitNeg) {
      negative = { nodeId: explicitNeg.nodeId, inputName: explicitNeg.inputName }
    }
  }

  // 3. 宽高节点探测（优先正向条件节点自带宽高，其次沿 latent_image 反推，最后回退 Latent 节点）
  let width: NodeInputTarget | null = null
  let height: NodeInputTarget | null = null
  const assignDimensions = (nodeId: string, node: ComfyWorkflowNode | undefined): boolean => {
    const inputs = node?.inputs
    if (!inputs) return false
    if (isPositiveInteger(inputs.width) && isPositiveInteger(inputs.height)) {
      width = { nodeId, inputName: 'width' }
      height = { nodeId, inputName: 'height' }
      return true
    }
    return false
  }

  if (positive) {
    assignDimensions(positive.nodeId, workflow[positive.nodeId])
  }
  if (!width && primarySampler) {
    const latentStart = extractLinkNodeId(primarySampler.node.inputs?.latent_image)
    const latentMatch = traceUpstream(
      workflow,
      latentStart,
      (_, node) =>
        Boolean(
          node.inputs &&
            isPositiveInteger(node.inputs.width) &&
            isPositiveInteger(node.inputs.height),
        ),
    )
    if (latentMatch) {
      assignDimensions(latentMatch.nodeId, latentMatch.node)
    }
  }
  if (!width) {
    for (const [nodeId, node] of Object.entries(workflow)) {
      const classType = String(node.class_type ?? '')
      if (classType.includes('Latent') && assignDimensions(nodeId, node)) {
        break
      }
    }
  }

  // 4. 参考图槽位探测（LoadImage -> 下游消费节点的连线与断开目标）
  const rawSlots: Array<{
    slot: ComfyReferenceSlot
    sortInput: string
    sortNodeId: number
    usesPictureNaming: boolean
  }> = []

  for (const [loadNodeId, node] of Object.entries(workflow)) {
    const classType = String(node.class_type ?? '')
    const inputs = node.inputs
    if (!inputs) continue
    const isLoader =
      classType === 'LoadImage' ||
      (classType.includes('LoadImage') && typeof inputs.image === 'string')
    if (!isLoader) continue

    const disconnect: Array<{ node_id: string; input_name: string }> = []
    let usesPictureNaming = false
    for (const [consumerId, consumerNode] of Object.entries(workflow)) {
      if (consumerId === loadNodeId) continue
      const consumerClass = String(consumerNode.class_type ?? '').toLowerCase()
      for (const [inputName, inputVal] of Object.entries(consumerNode.inputs ?? {})) {
        if (extractLinkNodeId(inputVal) === loadNodeId) {
          disconnect.push({ node_id: consumerId, input_name: inputName })
          if (
            inputName.startsWith('images.image_') ||
            consumerClass.includes('minimax') ||
            inputName.toLowerCase().includes('picture')
          ) {
            usesPictureNaming = true
          }
        }
      }
    }
    if (disconnect.length === 0) continue

    disconnect.sort(
      (a, b) =>
        parseNumericSuffix(a.input_name) - parseNumericSuffix(b.input_name) ||
        a.input_name.localeCompare(b.input_name) ||
        Number(a.node_id) - Number(b.node_id),
    )
    rawSlots.push({
      slot: {
        node_id: loadNodeId,
        input_name: 'image',
        disconnect,
      },
      sortInput: disconnect[0]!.input_name,
      sortNodeId: Number.isNaN(Number(loadNodeId)) ? Number.MAX_SAFE_INTEGER : Number(loadNodeId),
      usesPictureNaming,
    })
  }

  rawSlots.sort(
    (a, b) =>
      parseNumericSuffix(a.sortInput) - parseNumericSuffix(b.sortInput) ||
      a.sortInput.localeCompare(b.sortInput) ||
      a.sortNodeId - b.sortNodeId,
  )

  const referenceSlots = rawSlots.map((entry) => entry.slot)
  const suggestedLabelFormat =
    referenceSlots.length === 0
      ? null
      : rawSlots.some((entry) => entry.usesPictureNaming)
        ? 'picture_N'
        : 'image_N'

  return {
    positive,
    positiveMultiple: !primarySampler && allPromptNodes.length > 1,
    negative,
    negativeZeroedOut,
    seed,
    seedMultiple: seedCandidates.length > 1,
    width,
    height,
    referenceSlots,
    suggestedLabelFormat,
  }
}
