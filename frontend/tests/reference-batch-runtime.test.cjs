const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const Module = require('node:module')
const test = require('node:test')
const vue = require('vue')
const { parse, compileScript } = require('@vue/compiler-sfc')
const ts = require('typescript')

const file = path.resolve(__dirname, '../src/components/referenceLibrary/ReferenceBatchGenerator.vue')
const compiled = ts.transpileModule(compileScript(parse(fs.readFileSync(file, 'utf8')).descriptor, { id: 'reference-batch-test' }).content,
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText
const helperPath = path.resolve(__dirname, '../src/components/referenceLibrary/referenceLibrary.ts')
const helper = new Module(helperPath, module)
helper._compile(ts.transpileModule(fs.readFileSync(helperPath, 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, helperPath)
const { createSrcLoader } = require('./helpers/ts-runtime.cjs')
const srcLoader = createSrcLoader({})
const promptBatchRun = srcLoader.load('runs/referencePromptBatch.ts')
const activityUtils = srcLoader.load('utils/workspaceActivity.ts')
const jobsApiHelpers = srcLoader.load('api/jobs.ts')
const roles = { character: ['identity_face', 'identity_full_body', 'identity_side', 'identity_back'], scene: ['scene_master'], prop: ['prop_reference'] }
const harness = (overrides = {}, options = {}) => {
  const drawingScope = options.drawingScope ?? null
  const events = [], previews = [], batches = [], promptBatches = [], activities = [], lifecycle = {}, confirmation = { allow: true, calls: [] }
  const props = vue.reactive({
    projectId: 1, characters: [{ id: 11, label: '林' }, { id: 12, label: '陈' }],
    scenes: [{ id: 21, project_id: 1, name: '车站', location_type: '', environment_details: '站台', color_palette: '', landmarks: [], spatial_relations: {}, camera_presets: [], negative_constraints: '', status: 'approved' }],
    propsList: [{ id: 22, project_id: 1, name: '怀表', description: '黄铜', negative_constraints: '', status: 'approved' }],
    catalog: Object.entries(roles).map(([entity_type, list]) => ({ entity_type, roles: list.map(role => ({ role, label_key: role })) })),
    tools: [{ id: 1, name: '工具', provider: 'openai_images_compatible', is_default: true, negative_prompt_field_name: 'negative_prompt', capabilities: { features: ['txt2img'] } }],
    outfits: [{ id: 51, character_id: 11, name: '旅行装', version: 1, accessories: ['围巾'], status: 'approved' }, { id: 52, character_id: 11, name: '旅行装', version: 1, accessories: ['胸针'], status: 'draft' }],
    currentCharacters: [{ character_id: 11, outfit_variant_id: 51 }],
    assets: [{ id: 81, project_id: 1, status: 'approved', entity_type: 'scene', character_id: null, scene_id: 21, prop_id: null, role: 'scene_master', object_id: 81, object_url: '/api/objects/81/content' }],
    taskUpdates: [],
    ...overrides,
  })
  const jobRuns = new Map()
  let nextJobId = 6000
  let activeJobHandle = null
  const currentJobRef = vue.ref(null)

  const emitToSubscriber = (jobId, event, job) => {
    const run = jobRuns.get(jobId)
    if (!run) return
    run.events.push(event)
    if (activeJobHandle && activeJobHandle.subscribedJobId === jobId) {
      activeJobHandle.onEvent?.(event, job)
      if (event.type === 'done') {
        activeJobHandle.subscribedJobId = null
        activeJobHandle.onDone?.(event.data)
      }
    }
  }

  const startMockPromptBatchRunner = (job, items) => {
    const run = { job, items, cancelled: false, events: [], seq: 0, started: false }
    jobRuns.set(job.id, run)
    run.kickoff = () => {
      if (run.started) return
      run.started = true
      let next = 0, completed = 0, failed = 0, firstErrorCode = null
      job.status = 'running'
      const workers = Array.from({ length: Math.min(5, items.length) }, async () => {
        while (!run.cancelled) {
          const index = next++, request = items[index]
          if (!request) return
          emitToSubscriber(job.id, {
            type: 'progress',
            seq: ++run.seq,
            data: { kind: 'item', project_id: job.target_id, index, status: 'running', completed, failed, total: items.length },
          }, job)
          try {
            const preview = await api.previewReferencePrompts(job.project_id, request)
            completed += 1
            emitToSubscriber(job.id, {
              type: 'progress',
              seq: ++run.seq,
              data: { kind: 'item', project_id: job.target_id, index, status: 'succeeded', preview, completed, failed, total: items.length },
            }, job)
          } catch (error) {
            failed += 1
            const errorCode = error.code || error.message || 'reference.profile_extraction_failed'
            firstErrorCode = firstErrorCode || errorCode
            emitToSubscriber(job.id, {
              type: 'progress',
              seq: ++run.seq,
              data: { kind: 'item', project_id: job.target_id, index, status: 'failed', error_code: errorCode, error_params: {}, completed, failed, total: items.length },
            }, job)
          }
        }
      })
      Promise.all(workers).then(() => {
        job.status = run.cancelled ? 'suspended' : (failed > 0 ? 'failed' : 'succeeded')
        job.error_code = run.cancelled ? null : firstErrorCode
        if (currentJobRef.value?.id === job.id) currentJobRef.value = { ...job }
        emitToSubscriber(job.id, { type: 'done', seq: ++run.seq, data: { ...job } }, { ...job })
      })
    }
    return run
  }

  const api = {
    previewReferencePrompts: async (projectId, request) => {
      previews.push({ projectId, request })
      return {
        prompts: Object.fromEntries(request.roles.map(role => [role, `${request.entity_type}-${role}`])),
      }
    },
    submitReferencePromptBatch: async (projectId, items) => {
      promptBatches.push({ projectId, items })
      const targetProjectId =
        drawingScope && drawingScope.project_id === projectId
          ? drawingScope.render_project_id
          : projectId
      const job = {
        id: ++nextJobId,
        kind: 'reference_prompt_batch',
        lane: 'llm',
        project_id: projectId,
        drawing_version_id: drawingScope?.id ?? null,
        script_id: drawingScope?.script_id ?? null,
        target_type: 'comic_project',
        target_id: targetProjectId,
        status: 'queued',
        cancel_requested: false,
        error_code: null,
        error_params: {},
        attempt: 0,
        started_at: null,
        finished_at: null,
        created_at: '2026-10-01T00:00:00Z',
        updated_at: '2026-10-01T00:00:00Z',
      }
      startMockPromptBatchRunner(job, items)
      return { job }
    },
    createReferenceBatch: async (projectId, items, outputLanguage, options) => {
      batches.push({ projectId, items, outputLanguage, options })
      return items.map((item, index) => {
        const task = { ...item, selected_roles: item.roles, subject_name: `对象 ${index}`, progress: { completed: 0, failed: 0, total: item.roles.length * item.candidate_count }, id: index + batches.length * 100, project_id: projectId, status: 'pending' }
        const job = { id: 5000 + task.id, kind: 'reference_generation', lane: 'render', project_id: projectId, target_type: 'reference_generation_task', target_id: task.id, status: 'queued', cancel_requested: false, error_code: null, error_params: {}, attempt: 0, started_at: null, finished_at: null, created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z' }
        return { job, task }
      })
    },
  }
  const upsertedJobs = []
  class TestApiError extends Error {
    constructor(message, options = {}) {
      super(message || options.code || '')
      Object.assign(this, options)
    }
  }
  const runtime = new Module(file, module)
  runtime.require = id => ({
    '@/components/jobs/JobInlineBanner.vue': {},
    '@/components/jobs/JobProgressBar.vue': {},
    '@/components/jobs/JobStatusBadge.vue': {},
    vue: { ...vue, onMounted: fn => { lifecycle.mounted = fn }, onBeforeUnmount: fn => { lifecycle.unmounted = fn } },
    'vue-router': { RouterLink: {}, useRoute: () => ({ fullPath: '/visual-settings?tab=references' }) },
    '@/components/workspace/InfoTip.vue': {},
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: key => key }) },
    'element-plus': { ElMessage: { success() {}, error() {} }, ElMessageBox: { confirm: async (...args) => { confirmation.calls.push(args); if (!confirmation.allow) throw new Error('cancel') } } },
    '@/api/errors': { ApiError: TestApiError, apiErrorMessage: (error, _t, fallback) => error?.code || error?.message || fallback },
    '@/api/http': { currentDrawing: () => drawingScope },
    '@/api/imageSpecs': {
      listImageSpecPresets: async () => [],
      renderNegativePresetForPromptType: (preset, promptType) => {
        if (!preset) return ''
        const tag = (preset.tag_content ?? '').trim()
        const nl = (preset.natural_language_content ?? '').trim()
        if (promptType === 'tag') return tag
        if (promptType === 'natural_language') return nl
        return [nl, tag].filter(Boolean).join('\n')
      },
    },
    '@/api/references': api,
    '@/api/jobs': jobsApiHelpers,
    '@/runs/referencePromptBatch': promptBatchRun,
    '@/utils/workspaceActivity': activityUtils,
    '@/utils/comfyWorkflowParser': createSrcLoader().load('@/utils/comfyWorkflowParser'),
    '@/utils/resolutionPresets': createSrcLoader().load('@/utils/resolutionPresets'),
    '@/stores/activityCenter': { useActivityCenterStore: () => ({ upsertActivity: (item) => activities.push(item) }) },
    '@/stores/jobs': {
      useJobsStore: () => ({
        upsertJob: (job) => { upsertedJobs.push(job); currentJobRef.value = { ...job } },
        upsertJobs: (jobs) => upsertedJobs.push(...jobs),
      }),
    },
    '@/composables/useUnsavedGuard': createSrcLoader({
      'element-plus': {
        ElMessageBox: {
          confirm: async (...args) => {
            confirmation.calls.push(args)
            if (!confirmation.allow) throw new Error('cancel')
          },
        },
      },
      'vue-router': { onBeforeRouteLeave: () => {} },
    }).load('composables/useUnsavedGuard.ts'),
    '@/composables/useJob': {
      useJob: (targetType, targetId, options) => {
        const resolveTargetId = () => (typeof targetId === 'function' ? targetId() : vue.unref(targetId))
        activeJobHandle = {
          targetType,
          get targetId() { return resolveTargetId() },
          kind: options.kind,
          subscribedJobId: null,
          onEvent: options.onEvent,
          onDone: options.onDone,
          onError: options.onError,
          job: currentJobRef,
          attach: (job) => {
            currentJobRef.value = { ...job }
            if (job.target_type !== targetType || job.target_id !== resolveTargetId()) return
            activeJobHandle.subscribedJobId = job.id
            const run = jobRuns.get(job.id)
            if (run) run.kickoff()
          },
          stop: () => {
            activeJobHandle.subscribedJobId = null
          },
          suspend: async () => {
            const job = currentJobRef.value
            if (!job) return null
            const run = jobRuns.get(job.id)
            if (run) {
              run.cancelled = true
              job.cancel_requested = true
            }
            return job
          },
        }
        return activeJobHandle
      },
    },
    '@/components/workspace/OutputLanguageSelect.vue': {},
    './referenceLibrary': helper.exports,
  }[id] || require(id))
  runtime._compile(compiled, file)
  const scope = vue.effectScope()
  const state = scope.run(() => runtime.exports.default.setup(props, { emit: (...event) => events.push(event), expose() {} }))
  return {
    props, state, api, previews, batches, promptBatches, activities, events, confirmation, jobRuns, currentJobRef, emitToSubscriber,
    get jobScope() { return activeJobHandle ? { targetType: activeJobHandle.targetType, targetId: activeJobHandle.targetId, kind: activeJobHandle.kind } : null },
    triggerStreamError(error, job) { activeJobHandle?.onError?.(error, job) },
    close() { lifecycle.unmounted?.(); scope.stop() },
  }
}

test('固定场景批量生成提交强外键 scene_id，useJob 限定 reference_prompt_batch', async () => {
  const h = harness({ scenes: [{ id: 21, project_id: 1, name: '储物间', environment_details: '', negative_constraints: '', status: 'approved' }] })
  try {
    assert.deepEqual(h.jobScope, { targetType: 'comic_project', targetId: 1, kind: 'reference_prompt_batch' })
    h.state.form.keys.scene = ['scene:21']
    await h.state.prepare(); await h.state.submit()
    assert.equal(h.batches[0].items[0].character_id, null)
    assert.equal(h.batches[0].items[0].scene_id, 21)
    assert.equal(h.batches[0].items[0].prop_id, null)
  } finally { h.close() }
})

test('混合多选按对象创建请求，用途、尺寸、服装、场景和手改描述独立保存', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11', 'character:12']
    h.state.form.keys.scene = ['scene:21']; h.state.form.keys.prop = ['prop:22']
    h.state.form.roles.character = ['identity_face', 'identity_back']
    h.state.form.sizes.identity_back = { width: 640, height: 960 }
    assert.equal(h.state.selectionValid.value, true)
    assert.equal(h.state.requestCount.value, 12)
    await h.state.prepare()
    assert.equal(h.previews.length, 4)
    assert.equal(h.state.ready.value, true)
    h.state.rows.value[0].request.prompts.identity_back = '用户编辑的背面描述'
    await h.state.submit()
    const { projectId, items } = h.batches[0]
    assert.equal(projectId, 1); assert.equal(items.length, 4)
    assert.deepEqual(items[0].roles, ['identity_face', 'identity_back'])
    assert.deepEqual(items[0].sizes.identity_back, { width: 640, height: 960 })
    assert.equal(items[0].character_id, 11); assert.equal(items[0].outfit_variant_id, 51)
    assert.equal(items[1].character_id, 12); assert.equal(items[1].outfit_variant_id, null)
    assert.equal(items[2].character_id, null); assert.equal(items[2].scene_id, 21); assert.equal(items[2].prop_id, null)
    assert.equal(items[3].character_id, null); assert.equal(items[3].scene_id, null); assert.equal(items[3].prop_id, 22)
    assert.equal(items[0].prompts.identity_back, '用户编辑的背面描述')
    assert.deepEqual(h.events.map(event => event[0]), ['submitted'])
    assert.equal(h.state.stage.value, 2)
  } finally { h.close() }
})

test('同人物多造型身体图独立生成，脸部只生成一组，审核和任务键互不覆盖', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']
    h.state.selections['character:11'].outfitIds = [52, 51]
    h.state.form.roles.character = roles.character
    assert.equal(h.state.selectionValid.value, true)
    assert.equal(h.state.requestCount.value, 14)
    await h.state.prepare()
    assert.deepEqual(h.previews.map(item => item.request.outfit_variant_id), [null, 51, 52])
    assert.deepEqual(h.previews[0].request.roles, ['identity_face'])
    assert.deepEqual(h.previews[1].request.roles, ['identity_full_body', 'identity_side', 'identity_back'])
    assert.equal(new Set(h.state.rows.value.map(row => row.key)).size, 3)
    assert.match(h.state.rowLabel(h.state.rows.value[1]), /围巾/)
    assert.match(h.state.rowLabel(h.state.rows.value[2]), /胸针/)
    h.state.rows.value[1].request.prompts.identity_side = '围巾造型侧面'
    h.state.rows.value[2].request.prompts.identity_side = '胸针造型侧面'
    await h.state.submit()
    const items = h.batches[0].items
    assert.equal(items.length, 3)
    assert.equal(items.flatMap(item => item.roles).filter(role => role === 'identity_face').length, 1)
    assert.equal(items[1].prompts.identity_side, '围巾造型侧面')
    assert.equal(items[2].prompts.identity_side, '胸针造型侧面')
    assert.deepEqual(Object.keys(items[0].sizes), ['identity_face'])
    assert.deepEqual(Object.keys(items[1].sizes), ['identity_full_body', 'identity_side', 'identity_back'])
  } finally { h.close() }
})

test('多分段造型要求明确多选，全选排除归档和其它人物造型，通用图可单独选入', async () => {
  const h = harness({ currentCharacters: [{ character_id: 11, outfit_variant_id: 51 }, { character_id: 11, outfit_variant_id: 52 }] })
  try {
    h.props.outfits.push({ id: 53, character_id: 11, status: 'archived' }, { id: 54, character_id: 12, status: 'approved' })
    h.state.form.keys.character = ['character:11']
    assert.equal(h.state.selectionValid.value, false)
    h.state.selectAllOutfits(h.state.selectedOwners.value[0])
    assert.deepEqual(h.state.selections['character:11'].outfitIds, [51, 52])
    assert.equal(h.state.selectionValid.value, true)
    h.state.form.roles.character = ['identity_full_body']
    h.state.selections['character:11'].outfitIds = [0, 51]
    await h.state.prepare(); await h.state.submit()
    assert.deepEqual(h.batches[0].items.map(item => item.outfit_variant_id), [null, 51])
    await h.state.back()
    h.state.selections['character:11'].outfitIds = [54]
    assert.equal(h.state.selectionValid.value, false)
    h.state.selections['character:11'].outfitIds = [53]
    assert.equal(h.state.selectionValid.value, false)
  } finally { h.close() }
})

test('只生成脸部不按造型重复准备，任务上限按展开后的造型计数', async () => {
  const h = harness()
  try {
    h.props.outfits = Array.from({ length: 100 }, (_, index) => ({ id: index + 51, character_id: 11, status: 'approved' }))
    h.state.form.keys.character = ['character:11']
    h.state.selectAllOutfits(h.state.selectedOwners.value[0])
    assert.equal(h.state.plannedTasks.value.length, 101)
    assert.equal(h.state.selectionValid.value, false)
    await h.state.prepare(); assert.equal(h.promptBatches.length, 0)
    h.state.form.roles.character = ['identity_face']
    assert.equal(h.state.plannedTasks.value.length, 1)
    assert.equal(h.state.requestCount.value, 2)
    await h.state.prepare(); await h.state.submit()
    assert.equal(h.batches[0].items.length, 1)
    assert.equal(h.batches[0].items[0].outfit_variant_id, null)
  } finally { h.close() }
})

test('多造型方案取消再选回保留各自编辑，支持批量统一覆盖负向词', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']
    h.state.form.roles.character = ['identity_full_body']
    h.state.selections['character:11'].outfitIds = [51, 52]
    await h.state.prepare()
    const first = h.state.rows.value[0], second = h.state.rows.value[1]
    first.request.prompts.identity_full_body = '造型一编辑'
    second.request.prompts.identity_full_body = '造型二编辑'
    await h.state.back(); h.state.selections['character:11'].outfitIds = [52]; await h.state.prepare()
    assert.equal(h.state.rows.value[0], second)
    await h.state.back(); h.state.selections['character:11'].outfitIds = [51, 52]; await h.state.prepare()
    assert.equal(h.state.rows.value[0], first)
    assert.equal(first.request.prompts.identity_full_body, '造型一编辑')
    assert.equal(second.request.prompts.identity_full_body, '造型二编辑')
    assert.equal(h.promptBatches.length, 1)
    h.state.form.negativePrompt = '批量自定义负向'
    await h.state.submit()
    assert.equal(h.batches[0].options.negative_prompt, '批量自定义负向')
  } finally { h.close() }
})

test('失败预览禁止整批提交，单项重试不覆盖已成功的手改描述', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']; h.state.form.keys.prop = ['prop:22']
    const original = h.api.previewReferencePrompts
    h.api.previewReferencePrompts = async (id, request) => { if (request.entity_type === 'prop') throw new Error('bad prop'); return original(id, request) }
    await h.state.prepare()
    assert.equal(h.state.ready.value, false)
    await h.state.submit(); assert.equal(h.batches.length, 0)
    h.state.rows.value[0].request.prompts.identity_face = '保留编辑'
    h.api.previewReferencePrompts = original
    await h.state.retryRow(h.state.rows.value[1])
    assert.equal(h.state.ready.value, true)
    assert.equal(h.state.rows.value[0].request.prompts.identity_face, '保留编辑')
  } finally { h.close() }
})

test('空选择、缺少用途、非法尺寸和未选择编辑画布不能准备任务', async () => {
  const h = harness()
  try {
    assert.equal(h.state.selectionValid.value, false)
    h.state.form.keys.character = ['character:11']
    h.state.form.roles.character = []; assert.equal(h.state.selectionValid.value, false)
    h.state.form.roles.character = ['identity_face']
    h.state.form.sizes.identity_face.width = 513; assert.equal(h.state.selectionValid.value, false)
    h.state.form.sizes.identity_face.width = 768
    h.props.tools[0].capabilities.reference_images = { requires_canvas: true }
    // 生产 props 为响应式；触发本测试 computed 重新读取工具。
    h.state.form.toolId = null; void h.state.selectionValid.value; h.state.form.toolId = 1
    assert.equal(h.state.selectionValid.value, false)
    h.state.selections['character:11'].canvasId = 81
    assert.equal(h.state.selectionValid.value, true)
    await h.state.prepare()
    assert.equal(h.previews[0].request.canvas_asset_id, 81)
  } finally { h.close() }
})

test('固定尺寸工作流允许批量生成且不提交宽高覆盖', async () => {
  const h = harness()
  try {
    h.props.tools[0].provider = 'comfyui'
    h.state.form.keys.character = ['character:11']
    assert.equal(h.state.customSizes.value, false)
    assert.equal(h.state.selectionValid.value, true)
    await h.state.prepare()
    assert.deepEqual(h.previews[0].request.sizes, {})
    await h.state.submit()
    assert.deepEqual(h.batches[0].items[0].sizes, {})
  } finally { h.close() }
})

test('前端重复点击只提交一次，后台响应前不能关闭弹窗', async () => {
  const h = harness()
  try {
    assert.deepEqual({ ...h.state.form.sizes.scene_master }, { width: 1024, height: 1536 })
    assert.deepEqual({ ...h.state.form.sizes.prop_reference }, { width: 1024, height: 1024 })
    h.state.form.keys.scene = ['scene:21']
    await h.state.prepare()
    assert.deepEqual(h.previews[0].request.sizes, { scene_master: { width: 1024, height: 1536 } })
    let resolve
    const wait = new Promise(done => { resolve = done })
    h.api.createReferenceBatch = async () => { h.batches.push({}); await wait; return [] }
    const first = h.state.submit()
    await h.state.submit(); h.state.close()
    assert.equal(h.batches.length, 1); assert.equal(h.events.length, 0)
    resolve(); await first
    assert.equal(h.state.submitting.value, false)
  } finally { h.close() }
})

test('任一对象的提示词为空或重新准备失败都阻止整批提交，不影响其它对象手改内容', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']; h.state.form.keys.prop = ['prop:22']
    await h.state.prepare()
    const [character, object] = h.state.rows.value
    character.request.prompts.identity_face = '保留人物编辑'
    object.request.prompts.prop_reference = '   '
    assert.equal(h.state.ready.value, false)
    await h.state.submit(); assert.equal(h.batches.length, 0)
    const original = h.api.previewReferencePrompts
    h.api.previewReferencePrompts = async () => { throw new Error('reference.profile_extraction_failed') }
    await h.state.retryRow(object, true, true)
    assert.equal(object.ready, false); assert.equal(h.state.ready.value, false)
    assert.equal(character.request.prompts.identity_face, '保留人物编辑')
    h.api.previewReferencePrompts = original
    await h.state.retryRow(object, true, true)
    assert.equal(h.state.ready.value, true)
    await h.state.submit()
    assert.equal(h.batches.length, 1)
  } finally { h.close() }
})

test('首次准备按用途反馈等待、生成中、成功和失败，完成数与真实响应同步', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']; h.state.form.keys.prop = ['prop:22']
    let finishFirst
    const waiting = new Promise(resolve => { finishFirst = resolve })
    const original = h.api.previewReferencePrompts
    h.api.previewReferencePrompts = async (id, request) => {
      if (request.entity_type === 'prop') throw new Error('prop failed')
      await waiting; return original(id, request)
    }
    const prepare = h.state.prepare()
    await flushPromises()
    const [character, prop] = h.state.rows.value
    assert.equal(character.states.identity_face.status, 'preparing')
    assert.equal(character.states.identity_full_body.status, 'preparing')
    assert.equal(prop.states.prop_reference.status, 'failed')
    assert.equal(prop.states.prop_reference.error, 'prop failed')
    assert.deepEqual(h.state.progress.value, { total: 3, completed: 0, failed: 1, pending: 0, percentage: 33 })
    assert.match(h.state.currentPrompts.value, /林.*identity_face.*identity_full_body/)
    finishFirst(); await prepare
    assert.equal(character.states.identity_face.status, 'ready')
    assert.equal(prop.states.prop_reference.status, 'failed')
    assert.equal(prop.states.prop_reference.error, 'prop failed')
    assert.deepEqual(h.state.progress.value, { total: 3, completed: 2, failed: 1, pending: 0, percentage: 100 })
    assert.equal(h.state.currentPrompts.value, '')
    assert.equal(h.state.ready.value, false)
  } finally { h.close() }
})

test('逐条重生成只请求目标用途和尺寸，保留同对象其它手改 Prompt 与对象输入', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']; await h.state.prepare()
    const row = h.state.rows.value[0]
    row.request.prompts.identity_full_body = '保留全身编辑'
    await h.state.retryPrompt(row, 'identity_face')
    const last = h.previews.at(-1).request
    assert.deepEqual(last.roles, ['identity_face'])
    assert.deepEqual(last.sizes, { identity_face: { width: 1024, height: 1024 } })
    assert.equal(last.outfit_variant_id, 51)
    assert.equal(last.refresh_prompts, true)
    assert.equal(row.request.prompts.identity_full_body, '保留全身编辑')
    assert.equal(h.confirmation.calls.length, 0)
    assert.equal(h.state.ready.value, true)
    row.request.prompts.identity_face = '手改脸部'
    h.confirmation.allow = false
    const count = h.previews.length
    await h.state.retryPrompt(row, 'identity_face')
    assert.equal(h.previews.length, count)
    assert.equal(row.request.prompts.identity_face, '手改脸部')
    assert.equal(h.confirmation.calls.length, 1)
    h.confirmation.allow = true
    await h.state.retryPrompt(row, 'identity_face')
    assert.equal(row.request.prompts.identity_face, 'character-identity_face')
    assert.equal(row.request.prompts.identity_full_body, '保留全身编辑')
  } finally { h.close() }
})

test('单用途失败保留上次文字并阻止提交，成功重试恢复就绪且不重复请求', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']; await h.state.prepare()
    const row = h.state.rows.value[0], original = h.api.previewReferencePrompts
    h.api.previewReferencePrompts = async () => { throw new Error('temporary failure') }
    await h.state.retryPrompt(row, 'identity_face')
    assert.equal(row.states.identity_face.status, 'failed')
    assert.equal(row.states.identity_full_body.status, 'ready')
    assert.equal(row.request.prompts.identity_face, 'character-identity_face')
    assert.equal(h.state.ready.value, false)
    let finish
    const wait = new Promise(resolve => { finish = resolve })
    let count = 0
    h.api.previewReferencePrompts = async (id, request) => { count++; await wait; return original(id, request) }
    const retry = h.state.retryPrompt(row, 'identity_face')
    await Promise.resolve()
    assert.equal(row.states.identity_face.status, 'preparing')
    await h.state.retryPrompt(row, 'identity_face')
    await h.state.retryRow(row)
    await h.state.submit()
    assert.equal(count, 1); assert.equal(h.batches.length, 0)
    finish(); await retry
    assert.equal(row.states.identity_face.status, 'ready'); assert.equal(h.state.ready.value, true)
  } finally { h.close() }
})

test('后续对象仍在准备时，前面已完成的用途可以单独重生成', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']; h.state.form.keys.prop = ['prop:22']
    const original = h.api.previewReferencePrompts
    let finish
    const wait = new Promise(resolve => { finish = resolve })
    h.api.previewReferencePrompts = async (id, request) => {
      if (request.entity_type === 'prop') await wait
      return original(id, request)
    }
    const prepare = h.state.prepare()
    for (let i = 0; i < 6; i++) await Promise.resolve()
    const row = h.state.rows.value[0]
    assert.equal(row.ready, true); assert.equal(h.state.preparing.value, true)
    await h.state.retryPrompt(row, 'identity_face')
    assert.equal(h.previews.filter(item => item.request.entity_type === 'character').length, 2)
    finish(); await prepare
    assert.equal(h.state.ready.value, true)
  } finally { h.close() }
})

test('关闭弹窗后迟到的后台任务结果不更新已销毁视图，任务仍在后台完成', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']; h.state.form.keys.prop = ['prop:22']
    const original = h.api.previewReferencePrompts
    let finish
    const wait = new Promise(resolve => { finish = resolve })
    h.api.previewReferencePrompts = async (id, request) => { await wait; return original(id, request) }
    const prepare = h.state.prepare()
    await flushPromises()
    h.state.close(); finish(); await prepare; await flushPromises()
    assert.equal(h.previews.length, 2)
    assert.equal(h.state.rows.value[0].request.prompts.identity_face, undefined)
    assert.deepEqual(h.events, [['close']])
    assert.equal(h.batches.length, 0)
  } finally { h.close() }
})

test('打开弹窗时已有活跃后台批处理，阻止重复准备并支持手动暂停', async () => {
  const h = harness()
  try {
    const runningJob = {
      id: 6999,
      kind: 'reference_prompt_batch',
      lane: 'llm',
      project_id: 1,
      target_type: 'comic_project',
      target_id: 1,
      status: 'running',
      cancel_requested: false,
      error_code: null,
      error_params: {},
      attempt: 1,
      started_at: '2026-10-01T00:00:00Z',
      finished_at: null,
      created_at: '2026-10-01T00:00:00Z',
      updated_at: '2026-10-01T00:00:00Z',
    }
    h.jobRuns.set(runningJob.id, { job: runningJob, items: [], cancelled: false, events: [], seq: 0, started: true })
    h.currentJobRef.value = runningJob
    h.state.form.keys.character = ['character:11']
    assert.equal(h.state.hasExternalActiveBatch.value, true)
    await h.state.prepare()
    assert.equal(h.promptBatches.length, 0)
    await h.state.suspendPreparation()
    assert.equal(h.jobRuns.get(runningJob.id).cancelled, true)
  } finally { h.close() }
})

test('预览缺少某一用途时仅该 Prompt 失败，可逐条补齐后提交', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']
    const original = h.api.previewReferencePrompts
    h.api.previewReferencePrompts = async (id, request) => {
      const result = await original(id, request); delete result.prompts.identity_full_body; return result
    }
    await h.state.prepare()
    const row = h.state.rows.value[0]
    assert.equal(row.states.identity_face.status, 'ready')
    assert.equal(row.states.identity_full_body.status, 'failed')
    assert.equal(row.request.prompts.identity_full_body, undefined)
    assert.equal(h.state.progress.value.failed, 1)
    h.api.previewReferencePrompts = original
    await h.state.retryPrompt(row, 'identity_full_body')
    assert.deepEqual(h.previews.at(-1).request.roles, ['identity_full_body'])
    assert.equal(h.state.progress.value.failed, 0)
    assert.equal(h.state.ready.value, true)
    await h.state.submit(); assert.equal(h.batches.length, 1)
  } finally { h.close() }
})

test('关闭后迟到的事件不能再发起 Prompt 生成，重复关闭不重复通知', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']; await h.state.prepare()
    const row = h.state.rows.value[0], count = h.previews.length
    h.state.close(); h.state.close()
    await h.state.retryPrompt(row, 'identity_face')
    await h.state.retryRow(row)
    await h.state.prepare()
    await h.state.submit()
    assert.equal(h.previews.length, count)
    assert.equal(h.batches.length, 0)
    assert.deepEqual(h.events, [['close']])
  } finally { h.close() }
})

test('阶段从选择到 Prompt 再到图片生成，失败创建保留 Prompt 阶段，成功后不重复提交', async () => {
  const h = harness()
  try {
    assert.equal(h.state.stage.value, 0)
    h.state.form.keys.character = ['character:11']; await h.state.prepare()
    assert.equal(h.state.stage.value, 1)
    const original = h.api.createReferenceBatch
    h.api.createReferenceBatch = async () => { throw new Error('create failed') }
    await h.state.submit()
    assert.equal(h.state.stage.value, 1); assert.equal(h.state.ready.value, true)
    h.api.createReferenceBatch = original
    await h.state.submit()
    assert.equal(h.state.stage.value, 2); assert.equal(h.state.ready.value, false)
    assert.deepEqual(h.events.map(event => event[0]), ['submitted'])
    await h.state.submit(); await h.state.back(); await h.state.prepare()
    assert.equal(h.batches.length, 1); assert.equal(h.state.stage.value, 1)
    assert.equal(h.state.ready.value, false)
    await h.state.goToStage(2)
    assert.equal(h.state.stage.value, 2)
    h.state.close()
    assert.deepEqual(h.events.map(event => event[0]), ['submitted', 'close'])
  } finally { h.close() }
})

test('图片阶段只读取本批次同项目任务更新，成功失败暂停分别影响真实进度', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']; h.state.form.keys.prop = ['prop:22']
    await h.state.prepare(); await h.state.submit()
    const [character, prop] = h.state.createdTasks.value
    assert.deepEqual(h.state.generationProgress.value, { total: 6, completed: 0, failed: 0, percentage: 0 })
    h.props.taskUpdates = [
      { ...character, project_id: 2, status: 'succeeded', progress: { total: 4, completed: 4, failed: 0 } },
      { ...prop, id: 999, status: 'succeeded', progress: { total: 2, completed: 2, failed: 0 } },
    ]
    assert.equal(h.state.generationProgress.value.completed, 0)
    h.props.taskUpdates = [
      { ...character, status: 'succeeded', progress: { total: 4, completed: 4, failed: 0 } },
      { ...prop, status: 'failed', progress: { total: 2, completed: 1, failed: 1 } },
    ]
    assert.deepEqual(h.state.generationProgress.value, { total: 6, completed: 5, failed: 1, percentage: 83 })
    assert.equal(h.state.generationComplete.value, false); assert.equal(h.state.generationAttention.value, true)
    h.props.taskUpdates[1] = { ...prop, status: 'suspended', progress: { total: 2, completed: 1, failed: 0 } }
    assert.equal(h.state.generationAttention.value, true)
    h.props.taskUpdates[1] = { ...prop, status: 'succeeded', progress: { total: 2, completed: 2, failed: 0 } }
    assert.equal(h.state.generationComplete.value, true); assert.equal(h.state.generationAttention.value, false)
    assert.equal(h.state.generationProgress.value.completed, 6)
    assert.equal(h.batches.length, 1)
  } finally { h.close() }
})


const parallelCharacters = Array.from({ length: 8 }, (_, index) => ({ id: 100 + index, label: `人物 ${index}` }))
const flushPromises = () => new Promise(resolve => setImmediate(resolve))

test('五个对象并行准备，乱序完成立即补位，失败不阻塞其它对象或覆盖手改内容', async () => {
  const h = harness({ characters: parallelCharacters })
  try {
    h.state.form.keys.character = parallelCharacters.map(item => `character:${item.id}`)
    const original = h.api.previewReferencePrompts
    const gates = new Map(), started = []
    let active = 0, peak = 0
    h.api.previewReferencePrompts = async (id, request) => {
      started.push(request.character_id); active++; peak = Math.max(peak, active)
      try {
        await new Promise((resolve, reject) => gates.set(request.character_id, { resolve, reject }))
        return await original(id, request)
      } finally { active-- }
    }
    const preparing = h.state.prepare()
    await flushPromises()
    assert.equal(h.promptBatches.length, 1)
    assert.equal(h.promptBatches[0].items.length, 8)
    assert.deepEqual(started, [100, 101, 102, 103, 104])
    assert.equal(h.state.progress.value.pending, 6)
    gates.get(103).resolve(); await flushPromises()
    assert.deepEqual(started, [100, 101, 102, 103, 104, 105])
    const edited = h.state.rows.value[3]
    edited.request.prompts.identity_face = '保留并行准备期间的编辑'
    gates.get(101).reject(new Error('single failure')); await flushPromises()
    assert.equal(started.at(-1), 106)
    assert.equal(h.state.progress.value.failed, 2)
    gates.get(105).resolve(); await flushPromises()
    assert.equal(started.at(-1), 107)
    for (const id of [107, 104, 106, 102, 100]) gates.get(id).resolve()
    await preparing
    assert.equal(peak, 5); assert.equal(active, 0)
    assert.equal(new Set(started).size, 8)
    assert.equal(h.state.progress.value.completed, 14)
    assert.equal(h.promptBatches.length, 1)
    assert.equal(h.state.ready.value, false)
    await h.state.submit(); assert.equal(h.batches.length, 0)
    h.api.previewReferencePrompts = original
    await h.state.retryRow(h.state.rows.value[1])
    assert.equal(h.state.ready.value, true)
    assert.equal(edited.request.prompts.identity_face, '保留并行准备期间的编辑')
    assert.equal(h.previews.length, 8)
  } finally { h.close() }
})

test('主动暂停后台批处理阻止后续对象启动；关闭弹窗仅解绑订阅不改写已销毁视图', async () => {
  const h = harness({ characters: parallelCharacters })
  try {
    h.state.form.keys.character = parallelCharacters.map(item => `character:${item.id}`)
    const original = h.api.previewReferencePrompts, finishes = [], started = []
    h.api.previewReferencePrompts = async (id, request) => {
      started.push(request.character_id)
      await new Promise(resolve => finishes.push(resolve))
      return original(id, request)
    }
    const preparing = h.state.prepare()
    await flushPromises()
    assert.equal(started.length, 5)
    await h.state.suspendPreparation()
    h.state.close()
    finishes.forEach(finish => finish())
    await preparing
    assert.equal(started.length, 5)
    assert.ok(h.state.rows.value.every(row => Object.keys(row.request.prompts).length === 0))
    assert.deepEqual(h.events, [['close']])
  } finally { h.close() }
})

test('后台批处理暂停或中断时仅标记未完成项失败，已成功与手改 Prompt 保留并可逐项重试', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']; h.state.form.keys.prop = ['prop:22']
    const originalSubmit = h.api.submitReferencePromptBatch
    h.api.submitReferencePromptBatch = async (projectId, items) => {
      const job = {
        id: 7777,
        kind: 'reference_prompt_batch',
        lane: 'llm',
        project_id: projectId,
        target_type: 'comic_project',
        target_id: projectId,
        status: 'running',
        cancel_requested: false,
        error_code: null,
        error_params: {},
        attempt: 1,
        started_at: '2026-10-01T00:00:00Z',
        finished_at: null,
        created_at: '2026-10-01T00:00:00Z',
        updated_at: '2026-10-01T00:00:00Z',
      }
      h.jobRuns.set(job.id, {
        job,
        items,
        cancelled: false,
        events: [],
        seq: 0,
        started: false,
        kickoff: async () => {
          const preview0 = await h.api.previewReferencePrompts(projectId, items[0])
          h.emitToSubscriber(job.id, {
            type: 'progress',
            seq: 1,
            data: { kind: 'item', project_id: projectId, index: 0, status: 'succeeded', preview: preview0, completed: 1, failed: 0, total: 2 },
          }, job)
          h.state.rows.value[0].request.prompts.identity_face = '保留成功内容的人工修改'
          const terminal = { ...job, status: 'suspended', error_code: 'job.interrupted' }
          h.emitToSubscriber(job.id, { type: 'done', seq: 2, data: terminal }, terminal)
        },
      })
      return { job }
    }
    await h.state.prepare()
    h.api.submitReferencePromptBatch = originalSubmit
    assert.equal(h.state.rows.value[0].ready, true)
    assert.equal(h.state.rows.value[1].states.prop_reference.status, 'failed')
    assert.equal(h.state.rows.value[1].states.prop_reference.error, 'job.interrupted')
    assert.equal(h.state.ready.value, false)
    await h.state.retryRow(h.state.rows.value[1])
    assert.equal(h.state.ready.value, true)
    assert.equal(h.state.rows.value[0].request.prompts.identity_face, '保留成功内容的人工修改')
  } finally { h.close() }
})

test('返回选择和 Prompt 保留输入、手改文字和选中视角，不再请求模型', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']; await h.state.prepare()
    const row = h.state.rows.value[0]
    row.request.prompts.identity_face = '手改脸部'
    h.state.form.negativePrompt = '手改排除'
    row.activeTab = 'character:11:identity_full_body'
    await h.state.back()
    assert.equal(h.state.stage.value, 0)
    assert.deepEqual(h.state.form.keys.character, ['character:11'])
    assert.deepEqual(h.state.selections['character:11'].outfitIds, [51])
    await h.state.goToStage(1)
    assert.equal(h.state.rows.value[0], row)
    assert.equal(row.request.prompts.identity_face, '手改脸部')
    assert.equal(h.state.form.negativePrompt, '手改排除')
    assert.equal(row.activeTab, 'character:11:identity_full_body')
    assert.equal(h.promptBatches.length, 1); assert.equal(h.confirmation.calls.length, 0)
  } finally { h.close() }
})

test('修改对象选择只准备新增对象，取消勾选再选回恢复其手改内容', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']; h.state.form.keys.prop = ['prop:22']
    await h.state.prepare()
    const prop = h.state.rows.value[1]
    prop.request.prompts.prop_reference = '记住物品修改'
    await h.state.back(); h.state.form.keys.prop = []; await h.state.prepare()
    assert.equal(h.promptBatches.length, 1)
    await h.state.back(); h.state.form.keys.prop = ['prop:22']; h.state.form.keys.scene = ['scene:21']
    await h.state.prepare()
    assert.equal(h.promptBatches.length, 2)
    assert.equal(h.promptBatches[1].items.length, 1)
    assert.equal(h.promptBatches[1].items[0].entity_type, 'scene')
    assert.equal(h.state.rows.value[2], prop)
    assert.equal(prop.request.prompts.prop_reference, '记住物品修改')
    assert.equal(h.state.ready.value, true)
  } finally { h.close() }
})

test('调整数量和尺寸保留手改 Prompt，切换服装方案后可恢复原方案', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']; await h.state.prepare()
    const original = h.state.rows.value[0]
    original.request.prompts.identity_face = '原方案脸部编辑'
    await h.state.back(); h.state.form.candidateCount = 3
    h.state.form.sizes.identity_full_body = { width: 640, height: 960 }
    await h.state.prepare()
    assert.equal(h.state.rows.value[0], original)
    assert.equal(original.request.candidate_count, 3)
    assert.deepEqual(original.request.sizes.identity_full_body, { width: 640, height: 960 })
    assert.equal(h.promptBatches.length, 1)
    await h.state.back(); h.state.selections['character:11'].outfitIds = [52]; await h.state.prepare()
    assert.equal(h.promptBatches.length, 2)
    assert.notEqual(h.state.rows.value[0], original)
    await h.state.back(); h.state.selections['character:11'].outfitIds = [51]; await h.state.prepare()
    assert.equal(h.state.rows.value[0], original)
    assert.equal(original.request.prompts.identity_face, '原方案脸部编辑')
    assert.equal(h.promptBatches.length, 2)
  } finally { h.close() }
})

test('图片阶段回退保留实时进度，修改后显式新建批次，原任务的冻结 Prompt 不变', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']; await h.state.prepare(); await h.state.submit()
    const first = h.state.createdTasks.value[0]
    const frozen = first.prompts.identity_face
    await h.state.goToStage(1)
    assert.equal(h.state.ready.value, false)
    await h.state.submit(); assert.equal(h.batches.length, 1)
    h.props.taskUpdates = [{ ...first, status: 'running', progress: { total: 4, completed: 1, failed: 0 } }]
    await h.state.back(); await h.state.goToStage(2)
    assert.equal(h.state.generationProgress.value.completed, 1)
    await h.state.goToStage(1)
    h.state.rows.value[0].request.prompts.identity_face = '第二批修改'
    assert.equal(h.state.ready.value, true)
    assert.equal(first.prompts.identity_face, frozen)
    await h.state.submit()
    assert.equal(h.batches.length, 2)
    assert.equal(h.state.createdTasks.value.length, 2)
    assert.equal(first.prompts.identity_face, frozen)
    assert.equal(h.state.createdTasks.value[1].prompts.identity_face, '第二批修改')
    assert.equal(h.promptBatches.length, 1)
    assert.equal(h.state.generationProgress.value.total, 8)
  } finally { h.close() }
})

test('准备中可以回退查看，阶段切换不关闭流或重复整批提交，失败状态也被记住', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']
    let finish
    const original = h.api.previewReferencePrompts
    h.api.previewReferencePrompts = async (id, request) => { await new Promise(resolve => { finish = resolve }); return original(id, request) }
    const preparing = h.state.prepare()
    await h.state.back()
    assert.equal(h.state.stage.value, 0); assert.equal(h.state.selectionLocked.value, true)
    await h.state.goToStage(1)
    assert.equal(h.promptBatches.length, 1)
    finish(); await preparing
    h.api.previewReferencePrompts = async () => { throw new Error('keep failed state') }
    await h.state.retryPrompt(h.state.rows.value[0], 'identity_face')
    await h.state.back(); await h.state.prepare()
    assert.equal(h.promptBatches.length, 1)
    assert.equal(h.state.rows.value[0].states.identity_face.error, 'keep failed state')
    assert.equal(h.state.ready.value, false)
  } finally { h.close() }
})

test('订阅流致命错误时解除 preparing 锁并标记未完成项失败，任务中心标签不写死 0/N', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']
    h.api.previewReferencePrompts = () => new Promise(() => {})
    const pending = h.state.prepare()
    await Promise.resolve()
    assert.equal(h.state.preparing.value, true)
    assert.equal(h.activities.length, 1)
    assert.equal(h.activities[0].label, 'referenceLibrary.batch.activityLabel')
    h.triggerStreamError(new Error('stream lost'), h.currentJobRef.value)
    await pending
    assert.equal(h.state.preparing.value, false)
    assert.equal(h.state.rows.value[0].states.identity_face.status, 'failed')
    assert.equal(h.state.rows.value[0].states.identity_face.error, 'stream lost')
  } finally { h.close() }
})

test('仅重试失败项只重跑失败视角与失败行，保留同对象与其它对象已手改的提示词，并保护未保存关闭', async () => {
  const h = harness()
  try {
    h.state.form.keys.character = ['character:11']
    h.state.form.keys.prop = ['prop:22']
    const original = h.api.previewReferencePrompts
    h.api.previewReferencePrompts = async (id, request) => {
      if (request.entity_type === 'prop') throw new Error('prop failed')
      const result = await original(id, request)
      delete result.prompts.identity_full_body
      return result
    }
    await h.state.prepare()
    assert.equal(h.state.progress.value.failed, 2)
    const [charRow, propRow] = h.state.rows.value
    charRow.request.prompts.identity_face = '手改保留的脸部提示词'
    assert.equal(h.state.settingsNegativePresetsLocation.value.hash, '#negative-presets')
    assert.equal(h.state.settingsNegativePresetsLocation.value.query.section, 'negative-presets')

    // 未保存修改触发关闭拦截，取消不关闭
    h.confirmation.allow = false
    let closedByDialog = false
    await h.state.handleBeforeClose(() => { closedByDialog = true })
    assert.equal(closedByDialog, false)
    assert.equal(h.confirmation.calls.length, 1)

    // 仅重试失败项：角色仅请求失败的 identity_full_body，道具请求 prop_reference，已手改的 identity_face 不被覆盖
    h.api.previewReferencePrompts = original
    await h.state.retryFailedPrompts()
    assert.equal(h.promptBatches.length, 2)
    assert.deepEqual(h.promptBatches[1].items[0].roles, ['identity_full_body'])
    assert.deepEqual(h.promptBatches[1].items[1].roles, ['prop_reference'])
    assert.equal(charRow.request.prompts.identity_face, '手改保留的脸部提示词')
    assert.equal(charRow.states.identity_full_body.status, 'ready')
    assert.equal(propRow.states.prop_reference.status, 'ready')
    assert.equal(h.state.progress.value.failed, 0)
    assert.equal(h.state.ready.value, true)
  } finally { h.close() }
})

test('勾选仅补齐尚未确认用途时跳过已有确认图的脸部或造型槽位，避免误覆已上传原图', async () => {
  const h = harness({
    assets: [
      { id: 91, project_id: 1, status: 'approved', entity_type: 'character', character_id: 11, scene_id: null, prop_id: null, outfit_variant_id: null, role: 'identity_face', object_id: 91, object_url: '/api/objects/91/content' },
      { id: 92, project_id: 1, status: 'approved', entity_type: 'scene', character_id: null, scene_id: 21, prop_id: null, outfit_variant_id: null, role: 'scene_master', object_id: 92, object_url: '/api/objects/92/content' },
    ],
  })
  try {
    h.state.form.keys.character = ['character:11', 'character:12']
    h.state.form.keys.scene = ['scene:21']
    assert.equal(h.state.approvedOverlapCount.value, 2)
    assert.equal(h.state.plannedTasks.value.length, 3)

    h.state.form.skipApproved = true
    assert.equal(h.state.plannedTasks.value.length, 2)
    const char11Task = h.state.plannedTasks.value.find(item => item.request.character_id === 11)
    const char12Task = h.state.plannedTasks.value.find(item => item.request.character_id === 12)
    assert.deepEqual(char11Task.request.roles, ['identity_full_body'])
    assert.deepEqual(char12Task.request.roles, ['identity_face', 'identity_full_body'])
    assert.equal(h.state.plannedTasks.value.some(item => item.request.scene_id === 21), false)

    // 仅选已有确认图的场景且开启跳过时，不能提交空批次
    h.state.form.keys.character = []
    assert.equal(h.state.plannedTasks.value.length, 0)
    assert.equal(h.state.selectionValid.value, false)
  } finally { h.close() }
})

test('绘制版本模式下 useJob 按 render_project_id 对齐订阅与进度事件，避免批量准备提示词卡在 0%', async () => {
  const h = harness(
    {
      projectId: 26,
      scenes: [
        {
          id: 21,
          project_id: 26,
          name: '公寓客厅',
          location_type: '',
          environment_details: '客厅',
          color_palette: '',
          landmarks: [],
          spatial_relations: {},
          camera_presets: [],
          negative_constraints: '',
          status: 'approved',
        },
      ],
      assets: [],
    },
    {
      drawingScope: {
        id: 14,
        project_id: 26,
        script_id: 26,
        render_project_id: 27,
        render_script_id: 27,
      },
    },
  )
  try {
    assert.deepEqual(h.jobScope, {
      targetType: 'comic_project',
      targetId: 27,
      kind: 'reference_prompt_batch',
    })
    h.state.form.keys.scene = ['scene:21']
    await h.state.prepare()
    assert.equal(h.state.preparing.value, false)
    assert.equal(h.state.progress.value.completed, 1)
    assert.equal(h.state.progress.value.failed, 0)
    assert.equal(h.state.rows.value[0].ready, true)
    assert.equal(h.state.rows.value[0].request.prompts.scene_master, 'scene-scene_master')
    assert.equal(h.activities[0].id, 'reference-prompt-batch-27')
    assert.equal(h.activities[0].projectId, 26)
  } finally { h.close() }
})
