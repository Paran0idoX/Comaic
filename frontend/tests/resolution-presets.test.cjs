const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')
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

const mod = loadTsModule('src/utils/resolutionPresets.ts')

test('computeDimensionsForMegapixels matches 32-multiple math across 4MP/8MP/16MP', () => {
  assert.deepEqual(mod.computeDimensionsForMegapixels(9, 16, 8), { width: 2112, height: 3776 })
  assert.deepEqual(mod.computeDimensionsForMegapixels(2, 3, 8), { width: 2304, height: 3456 })
  assert.deepEqual(mod.computeDimensionsForMegapixels(2, 3, 4), { width: 1632, height: 2464 })
  assert.deepEqual(mod.computeDimensionsForMegapixels(9, 16, 16), { width: 3008, height: 5344 })
})

test('isValidRenderSize enforces 256-6144 multiples of 32 and 25MP budget', () => {
  assert.equal(mod.isValidRenderSize(2112, 3776), true)
  assert.equal(mod.isValidRenderSize(3008, 5344), true)
  assert.equal(mod.isValidRenderSize(4096, 4096), true)
  assert.equal(mod.isValidRenderSize(256, 6176), false)
  assert.equal(mod.isValidRenderSize(6144, 6144), false)
  assert.equal(mod.isValidRenderSize(1025, 1024), false)
})

test('extractComfyWorkflowDefaultSize reads bound width/height and infers high-res reference tier', () => {
  const highResTool = {
    provider: 'comfyui',
    workflow_json: JSON.stringify({
      '4': { inputs: { width: 2112, height: 3776 } },
    }),
    bindings: {
      bindings: [
        { source: 'render.width', node_id: '4', input_name: 'width' },
        { source: 'render.height', node_id: '4', input_name: 'height' },
      ],
    },
  }
  assert.deepEqual(mod.extractComfyWorkflowDefaultSize(highResTool), { width: 2112, height: 3776 })
  assert.equal(mod.inferReferenceTierForTool(highResTool), '2k')
  assert.deepEqual(mod.referenceSizeForTier('identity_full_body', '2k'), { width: 1632, height: 2464 })

  const standardTool = {
    provider: 'comfyui',
    workflow_json: JSON.stringify({
      '5': { inputs: { width: 1024, height: 1536 } },
    }),
    bindings: {
      bindings: [
        { source: 'render.width', node_id: '5', input_name: 'width' },
        { source: 'render.height', node_id: '5', input_name: 'height' },
      ],
    },
  }
  assert.deepEqual(mod.extractComfyWorkflowDefaultSize(standardTool), { width: 1024, height: 1536 })
  assert.equal(mod.inferReferenceTierForTool(standardTool), '1k')
})

test('independent aspect-ratio and resolution-tier changes preserve the orthogonal axis', () => {
  assert.equal(mod.detectAspectRatio(2112, 3776), '9:16')
  assert.equal(mod.detectResolutionTier(2112, 3776), 'uhd_3k')

  // 3K 9:16 -> 切比例为 2:3，保持 3K(8MP)
  assert.deepEqual(mod.applyAspectRatioChange(2112, 3776, '2:3'), { width: 2304, height: 3456 })
  // 3K 2:3 -> 切分辨率为 2K(4MP)，保持 2:3
  assert.deepEqual(mod.applyResolutionTierChange(2304, 3456, 'hd_2k'), { width: 1632, height: 2464 })
  // 2K 2:3 -> 切分辨率为 4K(16MP)，保持 2:3
  assert.deepEqual(mod.applyResolutionTierChange(1632, 2464, 'ultra_4k'), { width: 3264, height: 4896 })
  // 自定义 4:5 比例 -> 切分辨率为 3K(8MP)，按 32 倍数保留 4:5 比例
  assert.deepEqual(mod.applyResolutionTierChange(1024, 1280, 'uhd_3k'), { width: 2528, height: 3168 })
  // 互换 3:4 <-> 4:3
  assert.equal(mod.detectAspectRatio(1536, 1152), '4:3')
})
