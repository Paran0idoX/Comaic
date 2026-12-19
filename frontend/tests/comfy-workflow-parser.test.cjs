const test = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const fs = require('node:fs')
const ts = require('typescript')

const loadTsModule = (relPath) => {
  const fullPath = path.resolve(__dirname, '..', relPath)
  const source = fs.readFileSync(fullPath, 'utf8')
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  })
  const mod = { exports: {} }
  const fn = new Function('exports', 'require', 'module', outputText)
  fn(mod.exports, require, mod)
  return mod.exports
}

const parser = loadTsModule('src/utils/comfyWorkflowParser.ts')

test('解析 MiniMax H3 类 CFG=1 多图工作流：识别 prompt、ZeroOut、尺寸与 8 个参考槽位', () => {
  const workflow = {
    '1': { class_type: 'UNETLoader', inputs: { unet_name: 'model.safetensors' } },
    '4': {
      class_type: 'MiniMaxH3ImageConditioning',
      inputs: {
        clip: ['2', 0],
        vae: ['3', 0],
        prompt: '',
        width: 1024,
        height: 1536,
        'images.image_1': ['11', 0],
        'images.image_2': ['12', 0],
        'images.image_3': ['13', 0],
      },
    },
    '5': { class_type: 'ConditioningZeroOut', inputs: { conditioning: ['4', 0] } },
    '6': {
      class_type: 'KSampler',
      inputs: {
        model: ['1', 0],
        positive: ['4', 0],
        negative: ['5', 0],
        latent_image: ['4', 1],
        seed: 42,
        steps: 8,
        cfg: 1.0,
      },
    },
    '11': { class_type: 'LoadImage', inputs: { image: 'a.png' } },
    '12': { class_type: 'LoadImage', inputs: { image: 'b.png' } },
    '13': { class_type: 'LoadImage', inputs: { image: 'c.png' } },
  }
  const parsed = parser.parseComfyWorkflowGraph(workflow)
  assert.deepEqual(parsed.positive, { nodeId: '4', inputName: 'prompt' })
  assert.equal(parsed.negative, null)
  assert.equal(parsed.negativeZeroedOut, true)
  assert.deepEqual(parsed.seed, { nodeId: '6', inputName: 'seed' })
  assert.deepEqual(parsed.width, { nodeId: '4', inputName: 'width' })
  assert.deepEqual(parsed.height, { nodeId: '4', inputName: 'height' })
  assert.equal(parsed.referenceSlots.length, 3)
  assert.deepEqual(parsed.referenceSlots[0], {
    node_id: '11',
    input_name: 'image',
    disconnect: [{ node_id: '4', input_name: 'images.image_1' }],
  })
  assert.equal(parsed.suggestedLabelFormat, 'picture_N')
})

test('解析 Qwen 2.1 双提示词与独立 EmptyLatentImage 工作流：识别正负向词、尺寸与槽位顺序', () => {
  const workflow = {
    '3': { class_type: 'TextEncodeQwenImage21', inputs: { prompt: 'blurry' } },
    '4': {
      class_type: 'TextEncodeQwenImage21',
      inputs: { prompt: 'hello', image2: ['12', 0], image1: ['11', 0] },
    },
    '8': { class_type: 'EmptySD3LatentImage', inputs: { width: 1024, height: 1536, batch_size: 1 } },
    '5': {
      class_type: 'KSampler',
      inputs: { positive: ['4', 0], negative: ['3', 0], latent_image: ['8', 0], seed: 123 },
    },
    '11': { class_type: 'LoadImage', inputs: { image: '1.png' } },
    '12': { class_type: 'LoadImage', inputs: { image: '2.png' } },
    '99': { class_type: 'LoadImage', inputs: { image: 'unused.png' } },
  }
  const parsed = parser.parseComfyWorkflowGraph(workflow)
  assert.deepEqual(parsed.positive, { nodeId: '4', inputName: 'prompt' })
  assert.deepEqual(parsed.negative, { nodeId: '3', inputName: 'prompt' })
  assert.equal(parsed.negativeZeroedOut, false)
  assert.deepEqual(parsed.seed, { nodeId: '5', inputName: 'seed' })
  assert.deepEqual(parsed.width, { nodeId: '8', inputName: 'width' })
  assert.deepEqual(parsed.height, { nodeId: '8', inputName: 'height' })
  assert.deepEqual(
    parsed.referenceSlots.map((slot) => slot.node_id),
    ['11', '12'],
  )
  assert.equal(parsed.suggestedLabelFormat, 'image_N')
})

test('toolSupportsNegativePrompt 与 formatReferenceSlotLabel 与后端契约严格一致', () => {
  assert.equal(
    parser.toolSupportsNegativePrompt({
      provider: 'comfyui',
      bindings: { bindings: [{ source: 'prompt.positive', node_id: '4', input_name: 'prompt' }] },
      negative_prompt_field_name: null,
    }),
    false,
  )
  assert.equal(
    parser.toolSupportsNegativePrompt({
      provider: 'comfyui',
      bindings: {
        bindings: [
          { source: 'prompt.positive', node_id: '4', input_name: 'prompt' },
          { source: 'prompt.negative', node_id: '3', input_name: 'prompt' },
        ],
      },
      negative_prompt_field_name: null,
    }),
    true,
  )
  assert.equal(
    parser.toolSupportsNegativePrompt({
      provider: 'gemini_generate_content',
      bindings: { bindings: [] },
      negative_prompt_field_name: null,
    }),
    false,
  )
  assert.equal(parser.formatReferenceSlotLabel(1, 1, 'picture_N', 'zh'), '<Picture 1>')
  assert.equal(parser.formatReferenceSlotLabel(2, 3, 'bracket_N', 'zh'), '[2]')
  assert.equal(parser.formatReferenceSlotLabel(1, 1, 'image_N', 'zh'), '该参考图')
  assert.equal(parser.formatReferenceSlotLabel(1, 2, 'image_N', 'zh'), '<image1>')
})
