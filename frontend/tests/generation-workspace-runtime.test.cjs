const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const Module = require('node:module')
const test = require('node:test')
const vue = require('vue')
const { parse, compileScript } = require('@vue/compiler-sfc')
const ts = require('typescript')
const { createSrcLoader, createFakeEventSource } = require('./helpers/ts-runtime.cjs')
const errorsMod = createSrcLoader().load('api/errors.ts')

const deferred = () => {
  let resolve
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
}

// 运行实际组件的 setup 和 Vue watch，接口只返回本地 fixture，绝不调用生图服务。
const harness = (kind = 'image', query = {}) => {
  const { FakeEventSource, instances: eventSources } = createFakeEventSource()
  const originalEventSource = global.EventSource
  global.EventSource = FakeEventSource
  const filename = kind === 'image' ? 'ImageGenerationWorkspaceView.vue' : 'ImageSpecWorkspaceView.vue'
  const sourcePath = kind === 'tools' ? path.resolve(__dirname, '../src/components/settings/ImageToolManager.vue') : path.resolve(__dirname, '../src/views', filename)
  const { descriptor } = parse(fs.readFileSync(sourcePath, 'utf8'))
  const compiled = ts.transpileModule(compileScript(descriptor, { id: filename }).content, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  const local = new Map()
  global.localStorage = {
    getItem: (key) => local.get(key) ?? null,
    setItem: (key, value) => local.set(key, value),
    removeItem: (key) => local.delete(key),
  }
  const route = vue.reactive({ path: kind === 'image' ? '/image-generation' : '/image-specs', query: { project_id: '1', script_id: '11', ...query } })
  const selectedProjectId = vue.ref(1)
  const projects = vue.ref([])
  const loadingProjects = vue.ref(false)
  const lastScriptByProject = new Map()
  const projectContext = {
    selectedProjectId,
    projects,
    loadingProjects,
    refreshProjects: async () => { projects.value = [{ id: 1, title: '甲' }, { id: 2, title: '乙' }] },
    getLastScriptId: (projectId) => lastScriptByProject.get(projectId) ?? null,
    setLastScriptId: (projectId, scriptId) => { if (projectId != null && scriptId != null) lastScriptByProject.set(projectId, scriptId) },
    clearLastScriptId: (projectId) => { if (projectId != null) lastScriptByProject.delete(projectId) },
  }
  const activities = new Map()
  const notifications = []
  const translations = {}
  const suspended = []
  const suspendedJobs = []
  const lifecycle = {}
  const tasks = [11, 12, 21].map((id) => ({ id, project_id: id < 20 ? 1 : 2, title: `剧本 ${id}`, total_pages: 1, plan_status: 'confirmed' }))
  const batches = [111, 121, 211].map((id) => ({ id, project_id: id < 200 ? 1 : 2, script_id: Math.floor(id / 10), tool_preset_id: 1, status: 'succeeded', candidate_count: 1, seed_strategy: 'per_page', updated_at: '2026-10-01T00:00:00Z' }))
  const page = (taskId) => ({ page_id: taskId * 10, page_no: 1, images: [], selected_image_id: null, latest_spec_id: taskId, spec_source: 'compiled', spec_warnings: [], positive_prompt: '页面', completed_candidates: 0 })
  const compilation = (taskId, id = taskId * 10 + 1) => ({ id, script_id: taskId, status: 'succeeded', total_pages: 1, completed_pages: 1, total_specs: 3, completed_specs: 3, failed_pages: [], source_hash: 'hash', updated_at: '2026-10-01T00:00:00Z' })
  const presets = [
    { id: 1, name: '规划规则', kind: 'shot_planner_system_prompt', is_default: true },
    { id: 2, name: '排除内容', kind: 'negative_prompt', is_default: true },
  ]
  let stream = deferred()
  const continued = []
  const generated = []
  const compileRequests = []
  const compilationItems = tasks.flatMap((task) => [compilation(task.id, task.id * 10 + 2), compilation(task.id)])
  let callbacks = null
  let pendingPages = null
  const jobList = []
  const jobsApi = {
    isActiveJobStatus: (status) => status === 'queued' || status === 'running',
    isTerminalJobStatus: (status) => status === 'succeeded' || status === 'failed' || status === 'suspended',
    jobEventsUrl: (jobId, lastSeq) => lastSeq > 0 ? `/api/jobs/${jobId}/events?last_event_id=${lastSeq}` : `/api/jobs/${jobId}/events`,
    listJobs: async (params = {}) => jobList.filter((item) =>
      (params.projectId == null || item.project_id === params.projectId) &&
      (!params.targetType || item.target_type === params.targetType) &&
      (params.targetId == null || item.target_id === params.targetId) &&
      (params.active === undefined || (params.active ? ['queued', 'running'].includes(item.status) : !['queued', 'running'].includes(item.status)))),
    getJob: async (jobId) => jobList.find((item) => item.id === jobId) ?? { id: jobId, kind: 'consistency_evaluation', lane: 'eval', project_id: 1, target_type: 'consistency_evaluation_task', target_id: jobId - 7000, status: 'running', cancel_requested: false, error_code: null, error_params: {}, attempt: 1, started_at: null, finished_at: null, created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z' },
    suspendJob: async (jobId) => {
      suspendedJobs.push(jobId)
      const found = jobList.find((item) => item.id === jobId)
      if (found) {
        found.cancel_requested = true
        if (found.status === 'queued') {
          found.status = 'suspended'
          if (found.target_type === 'generation_task') {
            const b = batches.find((item) => item.id === found.target_id)
            if (b) b.status = 'suspended'
          } else if (found.target_type === 'image_spec_compilation') {
            const c = compilationItems.find((item) => item.id === found.target_id)
            if (c) c.status = 'suspended'
          }
        }
        return { ...found }
      }
      return { id: jobId, kind: 'consistency_evaluation', lane: 'eval', project_id: 1, target_type: 'consistency_evaluation_task', target_id: jobId - 7000, status: 'suspended', cancel_requested: true, error_code: null, error_params: {}, attempt: 1, started_at: null, finished_at: null, created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z' }
    },
  }
  let jobsSingleton = null
  const srcLoader = createSrcLoader({
    '@/api/jobs': jobsApi,
    pinia: {
      defineStore: (_name, setup) => () => {
        if (!jobsSingleton) jobsSingleton = setup()
        return jobsSingleton
      },
    },
  })
  const jobsStoreMod = srcLoader.load('stores/jobs.ts')
  const useJobMod = srcLoader.load('composables/useJob.ts')
  const evalRunMod = srcLoader.load('runs/consistencyEvaluation.ts')
  const genRunMod = srcLoader.load('runs/imageGeneration.ts')
  const specRunMod = srcLoader.load('runs/imageSpecCompile.ts')
  const workspaceActivityMod = srcLoader.load('utils/workspaceActivity.ts')
  const imageSpecUiMod = srcLoader.load('components/imageSpecs/imageSpecUi.ts')
  const imageGenerationUiMod = srcLoader.load('components/imageGeneration/imageGenerationUi.ts')
  const outlineUiMod = srcLoader.load('components/outline/outlineUi.ts')
  const shellNavigationMod = srcLoader.load('components/layout/shellNavigation.ts')
  const jobsStore = jobsStoreMod.useJobsStore()
  let nextJobId = 8000
  let nextBatchId = 112
  let nextCompilationId = 113
  const makeJobRecord = (overrides = {}) => ({
    id: ++nextJobId,
    kind: 'image_generation',
    lane: 'render',
    project_id: 1,
    target_type: 'generation_task',
    target_id: 111,
    status: 'queued',
    cancel_requested: false,
    error_code: null,
    error_params: {},
    attempt: 0,
    started_at: null,
    finished_at: null,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:00Z',
    ...overrides,
  })
  const imageApi = {
    listImageGenerationTools: async () => [{ id: 1, name: '模拟工具', provider: 'comfyui', prompt_type: 'natural_language', is_default: true, bindings: { schema_version: 1, bindings: [{ source: 'render.seed', node_id: '1', input_name: 'seed' }] } }],
    listGenerationBatches: async (scriptId) => batches.filter((item) => item.script_id === scriptId).map((item) => ({ ...item })),
    getGenerationBatch: async (batchId) => {
      const found = batches.find((item) => item.id === batchId)
      if (!found) throw new Error(`Batch ${batchId} not found`)
      return { ...found }
    },
    listImageGenerationPages: async (scriptId) => pendingPages?.taskId === scriptId ? pendingPages.promise : [page(scriptId)],
    generateImagesForScript: async (scriptId, payload) => {
      generated.push({ scriptId, taskId: scriptId, payload })
      const taskInfo = tasks.find((item) => item.id === scriptId)
      const batchId = nextBatchId++
      const batch = {
        id: batchId,
        project_id: taskInfo?.project_id ?? 1,
        page_id: null,
        script_id: scriptId,
        tool_preset_id: payload.tool_preset_id,
        parent_task_id: null,
        task_kind: 'batch',
        seed_strategy: payload.seed_strategy,
        candidate_count: payload.candidates_per_page,
        external_request_id: null,
        status: 'pending',
        batch_size: (payload.page_ids?.length ?? 1) * payload.candidates_per_page,
        error_code: null,
        error_message: null,
        progress: { completed_candidates: 0, images_count: 0, latest_image_id: null, active_runs: 1 },
        created_at: '2026-10-01T00:00:00Z',
        updated_at: '2026-10-01T00:00:00Z',
      }
      batches.unshift(batch)
      const job = makeJobRecord({ project_id: batch.project_id, target_id: batch.id })
      jobList.unshift(job)
      return { job: { ...job }, task: { ...batch } }
    },
    generateImagesForPage: async (pageId, payload) => {
      generated.push({ pageId, payload })
      const scriptId = Math.floor(pageId / 10)
      const taskInfo = tasks.find((item) => item.id === scriptId)
      const batchId = nextBatchId++
      const batch = {
        id: batchId,
        project_id: taskInfo?.project_id ?? 1,
        page_id: pageId,
        script_id: scriptId,
        tool_preset_id: payload.tool_preset_id,
        parent_task_id: null,
        task_kind: 'batch',
        seed_strategy: payload.seed_strategy,
        candidate_count: payload.candidates_per_page,
        external_request_id: null,
        status: 'pending',
        batch_size: payload.candidates_per_page,
        error_code: null,
        error_message: null,
        progress: { completed_candidates: 0, images_count: 0, latest_image_id: null, active_runs: 1 },
        created_at: '2026-10-01T00:00:00Z',
        updated_at: '2026-10-01T00:00:00Z',
      }
      batches.unshift(batch)
      const job = makeJobRecord({ project_id: batch.project_id, target_id: batch.id })
      jobList.unshift(job)
      return { job: { ...job }, task: { ...batch } }
    },
    continueImagesForBatch: async (batchId, _payload) => {
      continued.push(batchId)
      const batch = batches.find((item) => item.id === batchId)
      if (!batch) throw new Error(`Batch ${batchId} not found`)
      batch.status = 'pending'
      const job = makeJobRecord({ project_id: batch.project_id, target_id: batch.id })
      jobList.unshift(job)
      return { job: { ...job }, task: { ...batch } }
    },
  }
  const specEdits = []
  const specResets = []
  const specApi = {
    listImageSpecPresets: async (kind) => (kind ? presets.filter((item) => item.kind === kind) : presets),
    renderNegativePresetForPromptType: (preset, promptType) => {
      if (!preset) return ''
      const tag = (preset.tag_content ?? '').trim()
      const nl = (preset.natural_language_content ?? '').trim()
      if (promptType === 'tag') return tag
      if (promptType === 'natural_language') return nl
      return [nl, tag].filter(Boolean).join('\n')
    },
    listImageSpecs: async (scriptId) => [{ id: scriptId, page_id: scriptId * 10, page_no: 1, prompt_type: 'natural_language', source: 'compiled', spec_stale: false, stale_reasons: [], positive_prompt: '页面', warnings: [], spec: {} }],
    listImageSpecCompilations: async (scriptId) => compilationItems.filter((item) => item.script_id === scriptId).map((item) => ({ ...item })),
    getImageSpecCompilation: async (compilationId) => {
      const found = compilationItems.find((item) => item.id === compilationId)
      if (!found) throw new Error(`Compilation ${compilationId} not found`)
      return { ...found }
    },
    updateImageSpec: async (specId, payload) => {
      specEdits.push({ specId, payload })
      return {
        id: specId,
        page_id: specId * 10,
        page_no: 1,
        prompt_type: 'natural_language',
        source: 'manual',
        spec_stale: false,
        stale_reasons: [],
        positive_prompt: payload.positive_prompt,
        negative_prompt: payload.negative_prompt,
        warnings: [],
        spec: { reference_plan: { selected_asset_ids: payload.reference_asset_ids } },
      }
    },
    resetImageSpec: async (specId) => {
      specResets.push(specId)
      return {
        id: specId,
        page_id: specId * 10,
        page_no: 1,
        prompt_type: 'natural_language',
        source: 'compiled',
        spec_stale: false,
        stale_reasons: [],
        positive_prompt: '恢复后的编译提示词',
        negative_prompt: '',
        warnings: [],
        spec: {},
      }
    },
    compileImageSpecs: async (scriptId, payload) => {
      compileRequests.push({ scriptId, taskId: scriptId, payload })
      const taskInfo = tasks.find((item) => item.id === scriptId)
      const compId = nextCompilationId++
      const comp = {
        id: compId,
        script_id: scriptId,
        source_hash: 'hash',
        status: 'pending',
        total_pages: taskInfo?.total_pages ?? 1,
        completed_pages: 0,
        total_specs: (taskInfo?.total_pages ?? 1) * 3,
        completed_specs: 0,
        failed_pages: [],
        error_code: null,
        error_message: null,
        created_at: '2026-10-01T00:00:00Z',
        updated_at: '2026-10-01T00:00:00Z',
      }
      compilationItems.unshift(comp)
      const job = makeJobRecord({
        kind: 'image_spec_compile',
        lane: 'llm',
        project_id: taskInfo?.project_id ?? 1,
        target_type: 'image_spec_compilation',
        target_id: comp.id,
      })
      jobList.unshift(job)
      return { job: { ...job }, task: { ...comp } }
    },
  }
  const consistencyApi = { getConsistencyReadiness: async () => ({ ready: false, errors: [], warnings: [] }), listConsistencyEvaluations: async () => [] }
  const router = {
    replace: async (next) => { route.query = { ...next.query } },
    push: async (next) => { route.path = next.path; route.query = { ...next.query } },
  }
  const modePath = path.resolve(__dirname, '../src/composables/usePromptLanguage.ts')
  const modeModule = new Module(modePath, module)
  modeModule.paths = module.paths
  modeModule._compile(ts.transpileModule(fs.readFileSync(modePath, 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, modePath)
  const httpMod = createSrcLoader().load('@/api/http')
  const stubs = {
    '@/composables/usePromptLanguage': modeModule.exports,
    vue: { ...vue, onMounted: (fn) => { lifecycle.mounted = fn }, onBeforeUnmount: (fn) => { lifecycle.unmounted = fn } },
    pinia: { storeToRefs: (store) => store },
    'vue-router': { useRoute: () => route, useRouter: () => router, RouterLink: {} },
    '@/components/workspace/InfoTip.vue': {},
    '@/components/workspace/ComicQuickPicker.vue': {},
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (key, values = {}) => Object.entries(values).reduce((message, [name, value]) => message.replaceAll(`{${name}}`, String(value)), translations[key] ?? key) }) },
    'element-plus': { ElMessage: Object.fromEntries(['error', 'warning', 'success', 'info'].map(level => [level, message => notifications.push({ level, message })])), ElMessageBox: { confirm: async () => {} } },
    '@element-plus/icons-vue': {},
    '@/api/projects': { listProjects: async () => [{ id: 1, title: '甲' }, { id: 2, title: '乙' }] },
    '@/api/outline': { listProjectCharacters: async () => [] },
    '@/api/scripts': {
      listProjectScripts: async (projectId) => tasks.filter((item) => item.project_id === projectId),
      listScriptPages: async id => [{id:id * 10,page_no:1}],
    },
    '@/api/errors': { ...errorsMod, apiErrorMessage: (error, translate, fallback) => {
      const key = `backendErrors.${error?.code}`
      return error?.code && translate(key) !== key ? translate(key) : fallback
    } },
    '@/api/http': httpMod,
    '@/api/jobs': jobsApi,
    '@/api/imageGeneration': imageApi,
    '@/api/imageSpecs': specApi,
    '@/api/references': { listProjectReferenceCharacters: async () => [], listReferenceCategories: async () => [] },
    '@/api/visualSettings': { listVisualAssets: async () => [], listProjectScenes: async () => [], listProjectProps: async () => [], listOutfits: async () => [], promoteGeneratedImage: async () => ({}) },
    '@/api/consistencyEvaluation': consistencyApi,
    '@/api/settings': {
      listLLMConfigs: async () => ({
        active_config_id: 1,
        items: [{ id: 1, provider: 'deepseek', base_url: '', default_model: 'deepseek-chat', api_key_set: true, is_active: true }],
      }),
    },
    '@/utils/datetime': { formatLocalNowTime: () => '', formatLocalDateTime: () => '2026-10-01 09:00' },
    '@/utils/imageUrl': createSrcLoader().load('@/utils/imageUrl'),
    '@/utils/comfyWorkflowParser': createSrcLoader().load('@/utils/comfyWorkflowParser'),
    '@/utils/resolutionPresets': createSrcLoader().load('@/utils/resolutionPresets'),
    '@/utils/workspaceActivity': workspaceActivityMod,
    '@/stores/projectContext': { useProjectContextStore: () => projectContext },
    '@/stores/activityCenter': { useActivityCenterStore: () => ({ upsertActivity: (activity) => activities.set(activity.id, activity) }) },
    '@/stores/jobs': jobsStoreMod,
    '@/composables/useJob': useJobMod,
    '@/runs/consistencyEvaluation': evalRunMod,
    '@/runs/imageGeneration': genRunMod,
    '@/runs/imageSpecCompile': specRunMod,
    '@/components/imageSpecs/ImageSpecConfigDrawer.vue': {},
    '@/components/imageSpecs/ImageSpecEditorDrawer.vue': {},
    '@/components/imageSpecs/imageSpecUi': imageSpecUiMod,
    '@/components/imageGeneration/ImageGenerationAdvancedDrawer.vue': {},
    '@/components/imageGeneration/imageGenerationUi': imageGenerationUiMod,
    '@/components/jobs/JobInlineBanner.vue': {},
    '@/components/jobs/JobProgressBar.vue': {},
    '@/components/jobs/JobStatusBadge.vue': {},
    '@/components/layout/ProjectManagerDialog.vue': {},
    '@/components/layout/shellNavigation': shellNavigationMod,
    '@/components/outline/outlineUi': outlineUiMod,
    '@/components/workspace/ComicStripPreviewModal.vue': {},
    '@/components/workspace/DrawingVersionSelector.vue': {},
    '@/components/workspace/EmptyGuidance.vue': {},
    '@/components/workspace/PageFolioBadge.vue': {},
    '@/components/workspace/StageStatusStrip.vue': {},
    '@/components/workspace/WorkspaceContextBar.vue': {},
    '@/components/workspace/ReferenceImagePlan.vue': {},
    '@/components/workspace/ReferenceToolConfiguration.vue': {},
    '@/components/settings/settingsUi': srcLoader.load('components/settings/settingsUi.ts'),
  }
  const runtime = new Module(sourcePath, module)
  runtime.filename = sourcePath
  runtime.paths = module.paths
  runtime.require = (id) => Object.hasOwn(stubs, id) ? stubs[id] : require(id)
  runtime._compile(compiled, sourcePath)
  const scope = vue.effectScope()
  const state = scope.run(() => runtime.exports.default.setup({}, { expose() {} }))
  const flush = async () => { for (let i = 0; i < 12; i++) { await vue.nextTick(); await new Promise(setImmediate) } }
  return { state, route, selectedProjectId, projects, activities, notifications, translations, suspended, suspendedJobs, continued, generated, modeModule, compileRequests, specEdits, specResets, lifecycle, batches, presets, page, compilation, compilationItems, flush, imageApi, specApi, consistencyApi, jobsApi, jobsStore, jobList, eventSources, makeJobRecord, httpMod,
    get stream() { return stream },
    get callbacks() { return callbacks },
    resetStream() { stream = deferred() },
    holdPages(taskId) { pendingPages = { taskId, ...deferred() }; return pendingPages },
    close: () => { lifecycle.unmounted?.(); scope.stop(); jobsStore.disposeAll(); global.EventSource = originalEventSource },
  }
}

// 快速选图复用真实终稿保存入口，验证跨页推进、互斥请求和上下文隔离。
test('漫画快速选图跨列表分页浏览全部筛选页，确认后更新终稿并前进，末页不循环', async () => {
  const h = harness()
  const selected = []
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.pages.value = Array.from({ length: 24 }, (_, index) => ({
      ...h.page(11), page_id: 110 + index, page_no: index + 1,
      images: [{ id: 900 + index, page_id: 110 + index, is_selected: index === 0 }],
      selected_image_id: index === 0 ? 900 : null,
    }))
    h.imageApi.selectGeneratedImage = async (pageId, imageId) => {
      selected.push({ pageId, imageId })
      return { ...h.state.pages.value.find(page => page.page_id === pageId), selected_image_id: imageId,
        images: [{ id: imageId, page_id: pageId, is_selected: true }] }
    }
    h.state.openQuickPicker()
    assert.equal(h.state.quickPages.value.length, 24)
    assert.equal(h.state.quickPageId.value, 111, '优先定位有候选但未选终稿的页面')
    await h.state.confirmQuickImage(901)
    assert.deepEqual(selected, [{ pageId: 111, imageId: 901 }])
    assert.equal(h.state.pages.value[1].selected_image_id, 901)
    assert.equal(h.state.quickPageId.value, 112)
    h.state.changeQuickPage(133)
    await h.state.confirmQuickImage(923)
    assert.equal(h.state.quickPageId.value, 133)
    assert.equal(h.state.quickReachedEnd.value, true)
    h.state.moveQuickPage(1)
    assert.equal(h.state.quickPageId.value, 133)
    h.state.moveQuickPage(-1)
    assert.equal(h.state.quickReachedEnd.value, false)
    assert.equal(h.state.quickPageId.value, 132)
  } finally { h.close() }
})

test('快速选图冻结筛选范围，保留空候选页并允许跳过，不影响重画勾选', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.pages.value = [
      { ...h.page(11), page_id: 110, page_no: 1, positive_prompt: '目标', images: [{ id: 900 }] },
      { ...h.page(11), page_id: 111, page_no: 2, positive_prompt: '目标空页', images: [] },
      { ...h.page(11), page_id: 112, page_no: 3, positive_prompt: '其它', images: [{ id: 902 }] },
    ]
    h.state.pageSearch.value = '目标'
    h.state.selectedPageIds.value = [112]
    h.state.openQuickPicker()
    assert.deepEqual(h.state.quickPages.value.map(page => page.page_id), [110, 111])
    h.state.pageSearch.value = '其它'
    assert.deepEqual(h.state.quickPages.value.map(page => page.page_id), [110, 111])
    h.state.moveQuickPage(1)
    assert.equal(h.state.quickPage.value.images.length, 0)
    await h.state.confirmQuickImage(902)
    assert.equal(h.state.quickPageId.value, 111)
    h.state.moveQuickPage(-1)
    assert.equal(h.state.quickPageId.value, 110)
    assert.deepEqual(h.state.selectedPageIds.value, [112])
    h.state.closeQuickPicker()
    h.state.openQuickPicker()
    assert.deepEqual(h.state.quickPages.value.map(page => page.page_id), [112])
  } finally { h.close() }
})

test('快速选图保存失败留在原页，重复点击和请求期间切页不会重复保存', async () => {
  const h = harness()
  const pending = deferred()
  let saves = 0
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.pages.value = [
      { ...h.page(11), page_id: 110, page_no: 1, images: [{ id: 900 }, { id: 901 }] },
      { ...h.page(11), page_id: 111, page_no: 2, images: [{ id: 902 }] },
    ]
    h.imageApi.selectGeneratedImage = async () => { saves++; await pending.promise; throw new Error('offline failure') }
    h.state.openQuickPicker()
    const saving = h.state.confirmQuickImage(900)
    assert.equal(h.state.selectingImageId.value, 900)
    await h.state.confirmQuickImage(901)
    h.state.moveQuickPage(1)
    assert.equal(h.state.quickPageId.value, 110)
    assert.equal(saves, 1)
    pending.resolve(); await saving
    assert.equal(h.state.quickPageId.value, 110)
    assert.equal(h.state.pages.value[0].selected_image_id, null)
    assert.equal(h.state.selectingImageId.value, null)
    assert.ok(h.notifications.some(item => item.message === 'imageGeneration.errors.selectImageFailed'))
    h.imageApi.selectGeneratedImage = async (_pageId, imageId) => ({ ...h.state.pages.value[0], selected_image_id: imageId })
    await h.state.confirmQuickImage(901)
    assert.equal(h.state.quickPageId.value, 111)
  } finally { h.close() }
})

test('切换项目或关闭重开后，旧终稿响应不会移动新快速选图弹窗', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    const first = { ...h.page(11), page_id: 110, page_no: 1, images: [{ id: 900 }] }
    h.state.pages.value = [first, { ...h.page(11), page_id: 111, page_no: 2, images: [{ id: 901 }] }]
    const pending = deferred()
    h.imageApi.selectGeneratedImage = async () => pending.promise
    h.state.openQuickPicker()
    const saving = h.state.confirmQuickImage(900)
    h.state.closeQuickPicker()
    h.state.openQuickPicker()
    assert.equal(h.state.quickDialog.value, false, '保存中不能重开弹窗')
    pending.resolve({ ...first, selected_image_id: 900 }); await saving
    assert.equal(h.state.quickDialog.value, false, '旧响应不会重新打开弹窗')
    h.state.openQuickPicker()
    h.state.changeQuickPage(110)
    assert.equal(h.state.quickPageId.value, 110)
    const nextSaving = h.state.confirmQuickImage(900)
    assert.equal(h.state.selectingImageId.value, null, '已确认的同一张图不重复保存')
    await nextSaving
    const projectPending = deferred()
    h.state.changeQuickPage(111)
    h.imageApi.selectGeneratedImage = async () => projectPending.promise
    const projectSaving = h.state.confirmQuickImage(901)
    h.selectedProjectId.value = 2
    assert.equal(h.state.quickDialog.value, false)
    await h.flush()
    projectPending.resolve({ ...first, selected_image_id: 901 }); await projectSaving
    assert.ok(h.state.pages.value.every(page => page.page_id === 210))
    assert.equal(h.state.quickDialog.value, false)
  } finally { h.close() }
})

test('历史出图批次深链准确选择项目、脚本和批次；同路由切换也能恢复', async () => {
  const h = harness('image', { batch_id: '111', tab: 'results' })
  try {
    await h.lifecycle.mounted(); await h.flush()
    assert.equal(h.state.selectedTaskId.value, 11)
    assert.equal(h.state.selectedBatchId.value, 111)
    h.route.query = { project_id: '2', script_id: '21', batch_id: '211', tab: 'results' }
    await h.flush()
    assert.equal(h.selectedProjectId.value, 2)
    assert.equal(h.state.selectedTaskId.value, 21)
    assert.equal(h.state.selectedBatchId.value, 211)
    assert.ok(h.state.pages.value.every((item) => item.page_id === 210))
  } finally { h.close() }
})

test('刷新出图页面后自动发现运行中批次 Job 并重放候选图与时间线，终态 status 与 done 分帧不断连', async () => {
  const h = harness('image', { batch_id: '111', tab: 'results' })
  Object.assign(h.batches[0], {
    status: 'running',
    batch_size: 2,
    progress: { completed_candidates: 0, images_count: 0, latest_image_id: null, active_runs: 1 },
  })
  const activeJob = h.makeJobRecord({ id: 8101, target_id: 111, status: 'running', attempt: 1 })
  h.jobList.unshift(activeJob)
  let imageItems = []
  h.imageApi.listImageGenerationPages = async taskId => [{ ...h.page(taskId), images: imageItems }]
  try {
    await h.lifecycle.mounted(); await h.flush()
    assert.equal(h.eventSources.length, 1)
    assert.equal(h.eventSources[0].url, '/api/jobs/8101/events')

    h.eventSources[0].emitEvent('progress', {
      stage: 'start', task_id: 111, script_id: 11, total: 2, batch_size: 2,
      completed: 0, succeeded: 0, failed: 0, completed_candidates: 0, total_candidates: 2,
    }, 1)
    const img = { id: 900, page_id: 110, page_no: 1, object_id: 900, object_url: '/api/objects/900/content' }
    imageItems = [img]
    h.eventSources[0].emitEvent('progress', {
      stage: 'image', task_id: 111, script_id: 11, page_id: 110, page_no: 1, image: img,
      completed: 0, succeeded: 0, failed: 0, total: 2, completed_candidates: 1, total_candidates: 2,
    }, 2)
    await h.flush()
    assert.equal(h.state.pages.value[0].images[0].id, 900)
    assert.equal(h.activities.get('image-generation-111').progress, 50)
    assert.equal(h.state.progressEvents.value.length, 2)

    // 模拟后端先推送终态 status 再推送 done：不得提前关闭 EventSource。
    h.batches[0].status = 'succeeded'
    h.batches[0].progress = { completed_candidates: 2, images_count: 2, latest_image_id: 901, active_runs: 0 }
    imageItems = [img, { id: 901, page_id: 110, page_no: 1, object_id: 901, object_url: '/api/objects/901/content' }]
    h.eventSources[0].emitEvent('status', {
      status: 'succeeded',
      result: { task_id: 111, script_id: 11, total: 2, succeeded: 2, failed: 0, progress: { completed: 2, succeeded: 2, failed: 0, total: 2, completed_candidates: 2, total_candidates: 2 } },
    }, 3)
    await h.flush()
    assert.equal(h.eventSources[0].closed, false, '终态 status 到达时须继续等待 done 帧')
    assert.equal(h.state.generationBatchActive.value, true)

    h.eventSources[0].emitEvent('done', { ...activeJob, status: 'succeeded' }, 3)
    await h.flush()
    assert.equal(h.eventSources[0].closed, true)
    assert.equal(h.state.selectedBatch.value.status, 'succeeded')
    assert.equal(h.state.pages.value[0].images.length, 2)
    assert.equal(h.activities.get('image-generation-111').status, 'succeeded')
    assert.deepEqual(h.continued, [])
  } finally { h.close() }
})

test('切批次和切项目时关闭旧出图 SSE，慢页面查询不得覆盖新批次或新项目', async () => {
  const h = harness('image', { batch_id: '111', tab: 'results' })
  Object.assign(h.batches[0], { status: 'running', batch_size: 2 })
  h.batches.push({ ...h.batches[0], id: 112, status: 'succeeded' })
  h.jobList.unshift(h.makeJobRecord({ id: 8102, target_id: 111, status: 'running', attempt: 1 }))
  try {
    await h.lifecycle.mounted(); await h.flush()
    assert.equal(h.eventSources.length, 1)
    assert.equal(h.eventSources[0].closed, false)
    const slowPages = h.holdPages(11)
    const loadingOld = h.state.loadPages()
    h.state.selectedBatchId.value = 112; await h.flush()
    assert.equal(h.eventSources[0].closed, true, '切离运行中批次应立即关闭旧 SSE')
    h.selectedProjectId.value = 2; await h.flush()
    slowPages.resolve([{ ...h.page(11), images: [{ id: 900, page_id: 110 }] }]); await loadingOld; await h.flush()
    assert.equal(h.state.selectedBatch.value.id, 211)
    assert.ok(h.state.pages.value.every(page => page.page_id === 210))
  } finally { h.close() }
})

test('窗口获焦刷新活跃出图任务，恢复外部新发起的批次订阅', async () => {
  const h = harness('image', { batch_id: '111', tab: 'results' })
  try {
    await h.lifecycle.mounted(); await h.flush()
    assert.equal(h.eventSources.length, 0)
    h.batches[0].status = 'running'
    h.jobList.unshift(h.makeJobRecord({ id: 8103, target_id: 111, status: 'running', attempt: 1 }))
    h.state.refreshOnFocus(); await h.flush()
    assert.equal(h.state.selectedBatch.value.status, 'running')
    assert.equal(h.eventSources.length, 1)
    assert.equal(h.eventSources[0].url, '/api/jobs/8103/events')
  } finally { h.close() }
})

test('刷新准备页自动发现运行中编译 Job 并通过 useJob 续接进度与暂停', async () => {
  const h = harness('spec', { compilation_id: '112', tab: 'compile' })
  const activeComp = h.compilationItems.find((item) => item.id === 112)
  Object.assign(activeComp, { status: 'running', total_pages: 4, completed_pages: 1, total_specs: 12, completed_specs: 3 })
  const activeJob = h.makeJobRecord({
    id: 8201,
    kind: 'image_spec_compile',
    lane: 'llm',
    project_id: 1,
    target_type: 'image_spec_compilation',
    target_id: 112,
    status: 'running',
    attempt: 1,
  })
  h.jobList.unshift(activeJob)
  try {
    await h.lifecycle.mounted(); await h.flush()
    assert.equal(h.eventSources.length, 1)
    assert.equal(h.eventSources[0].url, '/api/jobs/8201/events')
    assert.equal(h.state.compiling.value, true)
    assert.equal(h.state.visibleCompilation.value.completedSpecs, 3)

    h.eventSources[0].emitEvent('progress', {
      kind: 'page_done', script_id: 11, compilation_id: 112,
      total_pages: 4, completed_pages: 2, completed: 6, total: 12,
      completed_specs: 6, total_specs: 12, failed_pages: [],
    }, 1)
    await h.flush()
    assert.equal(h.state.visibleCompilation.value.completedSpecs, 6)
    assert.equal(h.activities.get('image-spec-112').progress, 50)

    await h.state.suspendCompile()
    assert.deepEqual(h.suspendedJobs, [8201])
    activeComp.status = 'suspended'
    h.eventSources[0].emitEvent('status', { status: 'suspended' }, 2)
    await h.flush()
    assert.equal(h.eventSources[0].closed, false, '终态 status 到达时须继续等待 done 帧')

    h.eventSources[0].emitEvent('done', { ...activeJob, status: 'suspended' }, 2)
    await h.flush()
    assert.equal(h.eventSources[0].closed, true)
    assert.equal(h.state.latestSpecCompilation.value.status, 'suspended')
    assert.equal(h.state.compiling.value, false)
    assert.equal(h.state.canCompile.value, true)
  } finally { h.close() }
})

test('设置中的工具必须绑定正向提示词，Seed 可选且不接受半填字段', async () => {
  const h = harness('tools')
  try {
    Object.assign(h.state.workflowForm, {
      name: 'Qwen 工作流', workflow_json: JSON.stringify({ 1: { class_type: 'TextEncode', inputs: { text: '' } }, 2: { class_type: 'RandomNoise', inputs: { noise_seed: 1 } } }),
      bindings_json: JSON.stringify({ schema_version: 1, bindings: [
        { source: 'prompt.positive', node_id: '1', input_name: 'text' },
        { source: 'render.seed', node_id: '2', input_name: 'noise_seed' },
      ] }),
    })
    assert.equal(h.state.canSaveWorkflow.value, true)
    h.state.workflowForm.bindings_json = JSON.stringify({ bindings: [{ source: 'prompt.negative', node_id: '1', input_name: 'text' }] })
    h.state.workflowForm.seedNodeId = '2'; h.state.workflowForm.seedInputName = 'noise_seed'
    assert.equal(h.state.canSaveWorkflow.value, false)
    h.state.workflowForm.bindings_json = JSON.stringify({ bindings: [{ source: 'prompt.positive', node_id: '1', input_name: 'text' }] })
    assert.equal(h.state.canSaveWorkflow.value, true)
    h.state.workflowForm.bindings_json = JSON.stringify({ bindings: [] })
    h.state.workflowForm.positiveNodeId = '1'; h.state.workflowForm.positiveInputName = 'text'
    h.state.workflowForm.seedNodeId = ''; h.state.workflowForm.seedInputName = ''
    assert.equal(h.state.canSaveWorkflow.value, true)
    h.state.workflowForm.seedNodeId = '2'
    assert.equal(h.state.canSaveWorkflow.value, false)
  } finally { h.close() }
})

test('普通出图和逐页选图不请求旁路评测，评测服务不可用也不影响结果', async () => {
  const h = harness('image')
  let probes = 0
  try {
    h.consistencyApi.getConsistencyReadiness = async () => { probes += 1; throw Error('offline') }
    h.imageApi.selectGeneratedImage = async (pageId, imageId) => ({ ...h.page(11), page_id: pageId, selected_image_id: imageId })
    await h.lifecycle.mounted(); await h.flush()
    assert.equal(probes, 0)
    await h.state.selectFinalImage(h.state.pages.value[0], { id: 900 })
    assert.equal(h.state.pages.value[0].selected_image_id, 900)
    assert.equal(h.notifications.at(-1).level, 'success')
    h.state.activeGenerationTab.value = 'consistency'; await h.flush()
    assert.equal(probes, 1)
    assert.equal(h.state.pages.value[0].selected_image_id, 900)
  } finally { h.close() }
})

test('未达评测参考值的完整候选仍允许人工采用', async () => {
  const h = harness('image')
  const adopted = []
  try {
    await h.lifecycle.mounted(); await h.flush()
    const track = { id: 1, candidate_index: 1, status: 'failed', passed: false, image_ids: { 110: 900 }, details: {}, metrics: {} }
    h.state.consistencyTask.value = { id: 1, status: 'succeeded', tracks: [track], progress: {}, source_hash: 'test', metric_version: 'test' }
    h.consistencyApi.adoptConsistencyTrack = async id => { adopted.push(id); return { ...track, adopted_at: 'now' } }
    await h.state.adoptTrack(track)
    assert.deepEqual(adopted, [1])
    assert.equal(h.notifications.at(-1).level, 'success')
  } finally { h.close() }
})

test('生成批次标签使用生成状态，不能复用一致性评测中的状态文案', () => {
  const h = harness('image')
  try {
    const label = h.state.batchLabel({ ...h.batches[0], status: 'running' })
    assert.match(label, /imageGeneration\.batchStatuses\.running/)
    assert.doesNotMatch(label, /consistency\.statuses/)
  } finally { h.close() }
})

test('切看历史批次不覆盖当前生成工具与参数，新提示词查询按当前工具类型查询且允许续跑暂停批次', async () => {
  const h = harness('image', { batch_id: '111', tab: 'results' })
  const queries = []
  try {
    Object.assign(h.batches[0], { seed_strategy: 'shared_candidate', candidate_count: 3, tool_preset_id: 2 })
    h.imageApi.listImageGenerationTools = async () => [
      { id: 1, name: '默认文字工具', provider: 'comfyui', prompt_type: 'natural_language', is_default: true },
      { id: 2, name: '批次所用工具', provider: 'comfyui', prompt_type: 'hybrid', is_default: false },
    ]
    h.imageApi.listImageGenerationPages = async (taskId, options) => {
      queries.push(options)
      return [{ ...h.page(taskId), latest_spec_id: options.promptType === 'natural_language' ? 14 : null }]
    }
    await h.lifecycle.mounted(); await h.flush()
    assert.equal(h.state.selectedBatchId.value, 111)
    assert.equal(h.state.selectedWorkflowId.value, 1)
    assert.equal(h.state.generationForm.seed_strategy, 'per_page')
    assert.equal(h.state.generationForm.candidates_per_page, 1)
    assert.deepEqual(queries.at(-1), { promptType: 'natural_language' })
    assert.equal(h.state.pages.value[0].latest_spec_id, 14)
    assert.equal(h.state.specReadyPageCount.value, 1)
    h.state.selectedBatch.value.status = 'suspended'
    assert.equal(h.state.canContinueGeneration.value, true)
    await h.state.loadBatches(); await h.flush()
    assert.equal(h.state.selectedWorkflowId.value, 1)
  } finally { h.close() }
})

test('50页候选分页只渲染当前页，切短批次或增大页容量不会出现空白页', async () => {
  const h = harness('image')
  try {
    h.state.pages.value = Array.from({ length: 50 }, (_, index) => ({ ...h.page(11), page_id: index + 1, page_no: index + 1 }))
    h.state.pageTablePage.value = 3; await h.flush()
    assert.deepEqual(h.state.paginatedPages.value.map(page => page.page_no), Array.from({ length: 10 }, (_, index) => index + 41))
    h.state.pageTablePageSize.value = 50; await h.flush()
    assert.equal(h.state.pageTablePage.value, 1)
    assert.equal(h.state.paginatedPages.value.length, 50)
    h.state.pageTablePageSize.value = 20; h.state.pageTablePage.value = 3; await h.flush()
    h.state.pages.value = h.state.pages.value.slice(0, 2); await h.flush()
    assert.equal(h.state.pageTablePage.value, 1)
    assert.deepEqual(h.state.paginatedPages.value.map(page => page.page_no), [1, 2])
  } finally { h.close() }
})

test('控制降级不阻止生成，缺少提示词的所选页须先准备', async () => {
  const h = harness('image')
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.pages.value = Array.from({ length: 50 }, (_, index) => ({
      ...h.page(11), page_id: index + 1, page_no: index + 1,
      spec_warnings: index < 23 ? [{ code: 'shot_plan.control_unavailable', message: 'Dropped unavailable shot controls: depth, pose.' }] : [],
    }))
    assert.equal(h.state.specReadyPageCount.value, 50)
    h.state.selectMissing()
    assert.equal(h.state.canGenerate.value, true)
    h.state.pageStatusFilter.value = 'ready'
    assert.equal(h.state.filteredPages.value.length, 50)
    assert.equal(h.state.pages.value[0].spec_warnings.length, 1)
    h.state.pages.value[49].latest_spec_id = null
    assert.equal(h.state.specReadyPageCount.value, 49)
    assert.equal(h.state.canGenerate.value, false)
    assert.equal(h.state.filteredPages.value.length, 49)
    h.state.pageStatusFilter.value = 'missing'
    assert.deepEqual(h.state.filteredPages.value.map(page => page.page_no), [50])
    h.state.pages.value[0].spec_stale = true
    assert.equal(h.state.specReadyPageCount.value, 48)
    assert.deepEqual(h.state.filteredPages.value.map(page => page.page_no), [1, 50])
  } finally { h.close() }
})

test('候选就绪度在所有页面人工选择终稿后完成，空列表或部分选择不误报', () => {
  const h = harness('image')
  const resultStatus = () => h.state.generationReadinessItems.value.find(item => item.key === 'results').status
  try {
    assert.equal(resultStatus(), 'pending')
    h.state.pages.value = [
      { ...h.page(11), images: [{ id: 1 }], selected_image_id: 1 },
      { ...h.page(12), images: [{ id: 2 }], selected_image_id: null },
    ]
    assert.equal(resultStatus(), 'info')
    h.state.pages.value[1].selected_image_id = 2
    assert.equal(resultStatus(), 'ready')
    h.state.pages.value[0].selected_image_id = null
    assert.equal(resultStatus(), 'info')
    h.state.pages.value = []
    assert.equal(resultStatus(), 'pending')
  } finally { h.close() }
})

test('跨项目图片 SSE 不串写；返回原批次后暂停使用统一 /api/jobs/{id}/suspend', async () => {
  const h = harness('image', { batch_id: '111', tab: 'generate' })
  h.translations['imageGeneration.events.queuedText'] = '第 {pageNo} 页任务 ID：{promptId}'
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.selectMissing()
    await h.state.generateBatch(); await h.flush()
    assert.equal(h.state.selectedBatchId.value, 112)
    assert.equal(h.eventSources.length, 1)
    const es = h.eventSources[0]
    const job = h.jobList[0]
    job.status = 'running'
    es.emitEvent('status', { status: 'running', attempt: 1 }, 1)
    es.emitEvent('progress', { stage: 'start', task_id: 112, script_id: 11, total: 1, batch_size: 1 }, 2)
    es.emitEvent('progress', { stage: 'queued', task_id: 112, script_id: 11, page_no: 1, external_request_id: 'current-provider-id', comfy_prompt_id: 'legacy-id' }, 3)
    assert.equal(h.state.progressEvents.value[0].content, '第 1 页任务 ID：current-provider-id')
    es.emitEvent('progress', { stage: 'queued', task_id: 112, script_id: 11, page_no: 1, comfy_prompt_id: 'legacy-only-id' }, 4)
    assert.equal(h.state.progressEvents.value[0].content, '第 1 页任务 ID：-')

    // 切到项目 2：关闭项目 1 的视图订阅，不向项目 2 页面串写图片。
    h.selectedProjectId.value = 2; await h.flush()
    assert.equal(es.closed, true)
    assert.equal(h.state.pages.value[0].page_id, 210)
    assert.deepEqual(h.state.pages.value[0].images, [])

    // 切回项目 1 批次 112：自动重新发现并订阅原 Job，支持暂停。
    h.batches.find((item) => item.id === 112).status = 'running'
    h.route.query = { project_id: '1', script_id: '11', batch_id: '112', tab: 'results' }; await h.flush()
    assert.equal(h.eventSources.length, 2)
    await h.state.suspendGeneration()
    assert.deepEqual(h.suspendedJobs, [job.id])

    h.batches.find((item) => item.id === 112).status = 'succeeded'
    h.eventSources[1].emitEvent('done', { ...job, status: 'succeeded' }, 5); await h.flush()
    const activity = h.activities.get('image-generation-112')
    assert.equal(activity.status, 'succeeded')
    assert.equal(activity.projectId, 1)
    assert.equal(activity.scriptId, 11)
    assert.match(activity.route, /project_id=1&script_id=11&batch_id=112/)
  } finally { h.close() }
})

for (const completion of [{ status: 'failed', failed: 1 }, { status: 'failed', failed: 2 }]) {
  test(`批次 done 报告失败并保留成功候选与可续跑状态：${JSON.stringify(completion)}`, async () => {
    const h = harness('image', { batch_id: '111', tab: 'generate' })
    try {
      await h.lifecycle.mounted(); await h.flush()
      h.state.selectMissing()
      await h.state.generateBatch(); await h.flush()
      const es = h.eventSources[0]
      const job = h.jobList[0]
      const batch = h.batches.find((item) => item.id === 112)
      const image = { id: 900, page_id: 110, page_no: 1, object_id: 900, object_url: '/api/objects/900/content' }
      es.emitEvent('status', { status: 'running', attempt: 1 }, 1)
      es.emitEvent('progress', { stage: 'start', task_id: 112, script_id: 11, total: 2, batch_size: 2, completed: 0, succeeded: 0, failed: 0, completed_candidates: 0, total_candidates: 2 }, 2)
      es.emitEvent('progress', { stage: 'image', task_id: 112, script_id: 11, page_id: 110, page_no: 1, image, completed: 0, succeeded: 0, failed: 0, total: 2, completed_candidates: 1, total_candidates: 2 }, 3)
      es.emitEvent('progress', { stage: 'page_error', task_id: 112, script_id: 11, page_id: 111, page_no: 2, error_code: 'image_generation.comfyui_execution_failed', completed: 1, succeeded: 1, failed: completion.failed, total: 2, completed_candidates: 1, total_candidates: 2 }, 4)
      await h.flush()
      assert.equal(h.state.pages.value[0].images[0].id, 900)

      h.imageApi.listImageGenerationPages = async taskId => [{ ...h.page(taskId), images: [image], completed_candidates: 1 }]
      batch.status = 'failed'
      batch.error_code = 'image_generation.partial_failure'
      es.emitEvent('status', { status: 'failed', error_code: 'image_generation.partial_failure', result: { task_id: 112, total: 2, succeeded: 1, failed: completion.failed } }, 5)
      es.emitEvent('done', { ...job, status: 'failed', error_code: 'image_generation.partial_failure' }, 5)
      await h.flush()
      assert.equal(h.activities.get('image-generation-112').status, 'failed')
      assert.equal(h.state.progressEvents.value[0].type, 'danger')
      assert.equal(h.state.progressEvents.value[0].content, 'imageGeneration.messages.generatedWithFailures')
      assert.deepEqual(h.notifications, [{ level: 'warning', message: 'imageGeneration.messages.generatedWithFailures' }])
      assert.equal(h.state.activeGenerationTab.value, 'results')
      assert.equal(h.state.pages.value[0].images[0].id, 900)
      assert.equal(h.state.canContinueGeneration.value, true)
    } finally { h.close() }
  })
}

test('过期出图页面查询不能覆盖后来选择的脚本', async () => {
  const h = harness('image')
  try {
    await h.lifecycle.mounted(); await h.flush()
    const old = h.holdPages(11)
    const loading = h.state.loadPages()
    h.route.query = { project_id: '1', script_id: '12', batch_id: '121', tab: 'results' }; await h.flush()
    old.resolve([h.page(11)]); await loading
    assert.equal(h.state.selectedTaskId.value, 12)
    assert.ok(h.state.pages.value.every((item) => item.page_id === 120))
  } finally { h.close() }
})

test('准备页按钮与规则缺项状态一致，恢复准确编译', async () => {
  const h = harness('spec', { compilation_id: '111', tab: 'results' })
  try {
    await h.lifecycle.mounted(); await h.flush()
    assert.equal(h.state.latestSpecCompilation.value.id, 111, JSON.stringify({ route: h.route.query, selectedCompilationId: h.state.selectedCompilationId.value }))
    assert.equal(h.state.selectedStyleId, undefined)
    assert.equal(h.state.canCompile.value, true)
    h.state.shotPresetId.value = null
    assert.equal(h.state.canCompile.value, false)
    assert.equal(h.state.imageSpecReadinessItems.value.find((item) => item.key === 'presets').status, 'blocked')
    h.route.query = { project_id: '2', script_id: '21', compilation_id: '211', tab: 'results' }; await h.flush()
    assert.equal(h.state.selectedTaskId.value, 21)
    assert.equal(h.state.latestSpecCompilation.value.id, 211)
    assert.equal(h.state.selectedStyleId, undefined)
  } finally { h.close() }
})

test('继续生成提交所选历史批次，离页卸载后重新进入仍可发现终态结果', async () => {
  const h = harness('image', { batch_id: '111', tab: 'generate' })
  try {
    h.batches.find((item) => item.id === 111).status = 'suspended'
    await h.lifecycle.mounted(); await h.flush()
    await h.state.continueBatch(); await h.flush()
    assert.deepEqual(h.continued, [111])
    assert.equal(h.eventSources.length, 1)
    assert.equal(h.activities.get('image-generation-111').jobId, h.jobList[0].id)

    h.lifecycle.unmounted()
    assert.equal(h.eventSources[0].closed, true)
    // 后台任务在离页期间完成，本地不向旧视图报错也不改路由。
    h.route.path = '/visual-settings'; h.route.query = { project_id: '2' }
    h.selectedProjectId.value = 2
    assert.equal(h.route.path, '/visual-settings')
  } finally { h.close() }
})

for (const code of ['image_generation.batch_busy', 'image_generation.batch_recovery_unavailable', 'image_generation.batch_recovery_unsupported']) {
test(`继续请求保护拒绝只警告，不将原暂停批次伪装成失败：${code}`, async () => {
  const h = harness('image', { batch_id: '111', tab: 'generate' })
  h.translations[`backendErrors.${code}`] = `本次请求未执行：${code}`
  try {
    h.batches[0].status = 'suspended'
    await h.lifecycle.mounted(); await h.flush()
    await h.state.continueBatch(); await h.flush()
    const es = h.eventSources[0]
    const job = h.jobList[0]
    // 后端恢复保护拒绝续跑时，批次记录恢复为原 suspended 状态。
    h.batches[0].status = 'suspended'
    es.emitEvent('error', { error_code: code, error_params: {} }, 1)
    es.emitEvent('status', { status: 'failed', error_code: code, error_params: {} }, 2)
    es.emitEvent('done', { ...job, status: 'failed', error_code: code, error_params: {} }, 2)
    await h.flush()
    assert.equal(h.state.selectedBatch.value.status, 'suspended')
    assert.equal(h.activities.get('image-generation-111').status, 'suspended')
    assert.equal(h.state.progressEvents.value[0].type, 'warning')
    assert.equal(h.state.progressEvents.value[0].content, `本次请求未执行：${code}`)
    assert.deepEqual(h.notifications, [{ level: 'warning', message: `本次请求未执行：${code}` }])
    assert.equal(h.state.continuing.value, false)
  } finally { h.close() }
})
}

for (const fails of [false, true]) {
  test(`刷新后经 /api/jobs/{id}/suspend 暂停批次，结束必清加载状态：失败=${fails}`, async () => {
    const h = harness('image', { batch_id: '111', tab: 'generate' })
    const request = deferred()
    try {
      h.batches[0].status = 'running'
      const activeJob = h.makeJobRecord({ id: 8301, target_id: 111, status: 'running', attempt: 1 })
      h.jobList.unshift(activeJob)
      h.jobsApi.suspendJob = async id => {
        h.suspendedJobs.push(id)
        await request.promise
        if (fails) throw new Error('pause request failed')
        activeJob.cancel_requested = true
        return { ...activeJob }
      }
      await h.lifecycle.mounted(); await h.flush()
      const pausing = h.state.suspendGeneration(); await h.flush()
      assert.equal(h.state.suspending.value, true)
      request.resolve(); await pausing; await h.flush()
      assert.deepEqual(h.suspendedJobs, [8301])
      assert.equal(h.state.suspending.value, false)
      assert.deepEqual(h.notifications, [{ level: fails ? 'error' : 'info', message: fails ? 'imageGeneration.errors.suspendFailed' : 'imageGeneration.messages.suspendRequested' }])
    } finally { h.close() }
  })
}

test('准备页完成记录不能覆盖当前有效页数', async () => {
  const h = harness('spec', { tab: 'results' })
  h.translations['imageSpecs.readiness.resultDetail'] = '{pages}/{total} 页'
  h.specApi.listImageSpecs = async () => ['tag', 'natural_language', 'hybrid'].map((prompt_type, i) => ({
    id: i + 1, page_no: 1, prompt_type, spec_stale: true, stale_reasons: ['scene_inputs_changed'],
    positive_prompt: '旧提示词', negative_prompt: '', warnings: [],
  }))
  try {
    await h.lifecycle.mounted(); await h.flush()
    assert.equal(h.state.latestSpecCompilation.value.status, 'succeeded')
    assert.equal(h.state.validSpecPageCount.value, 0)
    assert.equal(h.state.staleSpecPageCount.value, 1)
    assert.equal(h.state.imageSpecReadinessItems.value.at(-1).detail, '0/1 页')
    assert.equal(h.state.imageSpecReadinessItems.value.at(-1).status, 'blocked')
    assert.deepEqual(h.state.staleReasonsForPage(h.state.specs.value), ['scene_inputs_changed'])
    // 单轨隔离：当前格式恢复有效后，其它格式的过期状态不能把当前页标成过期
    h.state.specs.value.forEach(spec => {
      if (spec.prompt_type === h.state.selectedPromptType.value) {
        spec.spec_stale = false
        spec.stale_reasons = []
      }
    })
    assert.equal(h.state.validSpecPageCount.value, 1)
    assert.equal(h.state.staleSpecPageCount.value, 0)
    assert.deepEqual(h.state.staleReasonsForPage(h.state.specs.value), [])
    assert.equal(h.state.paginatedPageEntries.value[0].isStale, false)
    assert.equal(h.state.imageSpecReadinessItems.value.at(-1).status, 'ready')
    h.state.specs.value = h.state.specs.value.filter((spec) => spec.prompt_type !== h.state.selectedPromptType.value)
    assert.equal(h.state.validSpecPageCount.value, 0)
    h.state.selectedTaskId.value = 12; await h.flush()
    assert.equal(h.state.validSpecPageCount.value, 0)
  } finally { h.close() }
})

test('准备页直接准备提示词并显示耗时', async () => {
  const h = harness('spec', { tab: 'compile' })
  try {
    await h.lifecycle.mounted(); await h.flush()
    await h.state.compile(); await h.flush()
    assert.equal(h.eventSources.length, 1)
    const es = h.eventSources[0]
    const job = h.jobList[0]
    const batch = h.compilationItems.find((item) => item.id === job.target_id)
    es.emitEvent('status', { status: 'running', attempt: 1 }, 1)
    es.emitEvent('progress', {
      kind: 'start', script_id: 11, compilation_id: batch.id,
      total_pages: 50, completed_pages: 0, completed: 0, total: 150,
      completed_specs: 0, total_specs: 150, failed_pages: [],
    }, 2)
    await h.flush()
    assert.equal(h.state.visibleCompilation.value.phase, 'specs')
    assert.equal(h.state.visibleCompilation.value.totalPages, 50)
    assert.equal(h.state.canCompile.value, false)
    h.state.compileClock.value = h.state.visibleCompilation.value.startedAt + 65000
    assert.equal(h.state.compilationElapsedTime.value, '1:05')

    es.emitEvent('progress', {
      kind: 'page_done', script_id: 11, compilation_id: batch.id,
      total_pages: 50, completed_pages: 1, completed: 3, total: 150,
      completed_specs: 3, total_specs: 150, failed_pages: [],
    }, 3)
    await h.flush()
    assert.equal(h.state.visibleCompilation.value.completedSpecs, 3)
    assert.equal(h.activities.get(`image-spec-${batch.id}`).progress, 2)

    Object.assign(batch, { status: 'succeeded', total_pages: 50, total_specs: 150, completed_specs: 150, completed_pages: 50 })
    es.emitEvent('status', { status: 'succeeded', result: { compilation_id: batch.id, script_id: 11, progress: { completed: 150, total: 150, completed_specs: 150, total_specs: 150, completed_pages: 50, total_pages: 50, failed_pages: [] } } }, 4)
    es.emitEvent('done', { ...job, status: 'succeeded' }, 4)
    await h.flush()
    assert.equal(h.state.visibleCompilation.value, null)
    assert.equal(h.state.compiling.value, false)
    assert.equal(h.state.configDrawerVisible.value, false)
    assert.deepEqual(h.notifications, [{ level: 'success', message: 'imageSpecs.messages.compiled' }])
  } finally { h.close() }
})

test('准备页编译错误退出后停止运行提示并允许重试，不报成功', async () => {
  const h = harness('spec', { tab: 'compile' })
  try {
    await h.lifecycle.mounted(); await h.flush()
    await h.state.compile(); await h.flush()
    const es = h.eventSources[0]
    const job = h.jobList[0]
    const batch = h.compilationItems.find((item) => item.id === job.target_id)
    Object.assign(batch, { status: 'failed', error_code: 'image_spec.compilation_failed' })
    es.emitEvent('error', { error_code: 'image_spec.compilation_failed', error_params: {} }, 1)
    es.emitEvent('status', { status: 'failed', error_code: 'image_spec.compilation_failed', error_params: {} }, 2)
    es.emitEvent('done', { ...job, status: 'failed', error_code: 'image_spec.compilation_failed' }, 2)
    await h.flush()
    assert.equal(h.state.visibleCompilation.value, null)
    assert.equal(h.state.compiling.value, false)
    assert.equal(h.state.canCompile.value, true)
    assert.deepEqual(h.notifications, [{ level: 'error', message: 'imageSpecs.errors.compile' }])
  } finally { h.close() }
})

test('历史连续性错误仍兼容稳定代码译文，新一轮准备才清除', async () => {
  const h = harness('spec', { tab: 'compile' })
  h.translations['backendErrors.image_spec.continuity_invalid'] = '连续性事件或视觉状态不合法。'
  try {
    await h.lifecycle.mounted(); await h.flush()
    await h.state.compile(); await h.flush()
    const es1 = h.eventSources[0]
    const job1 = h.jobList[0]
    const batch1 = h.compilationItems.find((item) => item.id === job1.target_id)
    Object.assign(batch1, { status: 'failed', error_code: 'image_spec.continuity_invalid' })
    es1.emitEvent('error', { error_code: 'image_spec.continuity_invalid', error_params: {} }, 1)
    es1.emitEvent('done', { ...job1, status: 'failed', error_code: 'image_spec.continuity_invalid' }, 2)
    await h.flush()
    assert.equal(h.state.visibleCompilation.value, null)
    assert.equal(h.state.compileFailure.value.code, 'image_spec.continuity_invalid')
    assert.equal(h.state.compileFailure.value.completedSpecs, 0)
    assert.equal(h.state.compileFailureMessage.value, '连续性事件或视觉状态不合法。')
    assert.equal(h.state.canCompile.value, true)

    await h.state.compile(); await h.flush()
    assert.equal(h.state.compileFailure.value, null)
    const es2 = h.eventSources[1]
    const job2 = h.jobList[0]
    const batch2 = h.compilationItems.find((item) => item.id === job2.target_id)
    Object.assign(batch2, { status: 'succeeded', completed_pages: 1, completed_specs: 3 })
    es2.emitEvent('done', { ...job2, status: 'succeeded' }, 1)
    await h.flush()
    assert.equal(h.state.compileFailure.value, null)
  } finally { h.close() }
})

for (const completion of [{ status: 'failed' }, { failed_pages: [{ page_id: 2, page_no: 2 }] }]) {
  test(`准备页含失败的 done 保留成功规格且不标100%成功：${JSON.stringify(completion)}`, async () => {
    const h = harness('spec', { tab: 'compile' })
    try {
      await h.lifecycle.mounted(); await h.flush()
      await h.state.compile(); await h.flush()
      const es = h.eventSources[0]
      const job = h.jobList[0]
      const batch = h.compilationItems.find((item) => item.id === job.target_id)
      Object.assign(batch, {
        status: 'failed',
        total_pages: 12,
        total_specs: 36,
        completed_pages: 9,
        completed_specs: 27,
        failed_pages: [12, 2, 10].map(page => ({ page_id: page, page_no: page })),
        error_code: 'image_spec.shot_plan_invalid',
      })
      es.emitEvent('progress', {
        kind: 'page_done', script_id: 11, compilation_id: batch.id,
        total_pages: 12, completed_pages: 9, completed: 27, total: 36,
        completed_specs: 27, total_specs: 36, failed_pages: completion.failed_pages ?? [],
      }, 1)
      es.emitEvent('done', { ...job, status: 'failed', error_code: 'image_spec.shot_plan_invalid' }, 2)
      await h.flush()
      assert.equal(h.state.visibleCompilation.value, null)
      assert.equal(h.state.specs.value[0].id, 11)
      assert.equal(h.state.canCompile.value, true)
      assert.equal(h.activities.get(`image-spec-${batch.id}`).status, 'failed')
      assert.equal(h.activities.get(`image-spec-${batch.id}`).progress, 75)
      assert.equal(h.state.compileFailure.value.completedSpecs, 27)
      assert.deepEqual(h.state.compileFailure.value.failedPages, [2, 10, 12])
      assert.deepEqual(h.state.sortedFailedPageNumbers(h.state.latestSpecCompilation.value.failed_pages), [2, 10, 12])
      assert.deepEqual(batch.failed_pages.map(item => item.page_no), [12, 2, 10])
      assert.deepEqual(h.notifications, [{ level: 'warning', message: 'imageSpecs.messages.compiledWithFailures' }])
      h.state.selectedTaskId.value = 12; await h.flush()
      assert.equal(h.state.compileFailure.value, null)
    } finally { h.close() }
  })
}

test('准备页切项目关闭旧编译 SSE，不串写新项目结果且原活动保留原项目和编译 ID', async () => {
  const h = harness('spec', { tab: 'compile' })
  try {
    await h.lifecycle.mounted(); await h.flush()
    await h.state.compile(); await h.flush()
    const es = h.eventSources[0]
    const job = h.jobList[0]
    const compId = job.target_id
    h.selectedProjectId.value = 2; await h.flush()
    assert.equal(es.closed, true)
    assert.equal(h.state.selectedTaskId.value, 21)
    assert.ok(h.state.specs.value.every((item) => item.id === 21))
    const activity = h.activities.get(`image-spec-${compId}`)
    assert.equal(activity.projectId, 1)
    assert.equal(activity.compilationId, compId)
    assert.equal(activity.jobId, job.id)
    assert.match(activity.route, new RegExp(`project_id=1&script_id=11&compilation_id=${compId}`))
  } finally { h.close() }
})

for (const kind of ['image', 'spec']) {
  test(`${kind} 路由指定剧本与绘制版时保留版本并定位当前批次`, async () => {
    const h = harness(kind, {script_id:'11', drawing_version_id:'8'})
    try {
      await h.lifecycle.mounted(); await h.flush()
      assert.equal(h.state.selectedTaskId.value, 11)
      assert.equal(h.route.query.drawing_version_id, '8')
      assert.equal(kind === 'image' ? h.state.selectedBatchId.value : h.state.latestSpecCompilation.value.id, kind === 'image' ? 111 : 112)
    } finally { h.close() }
  })

  test(`${kind} 全局新建和重命名项目会同步至工作台，无需重新加载页面`, async () => {
    const h = harness(kind)
    try {
      await h.lifecycle.mounted(); await h.flush()
      h.projects.value.find((item) => item.id === 1).title = '甲的新名称'
      assert.equal(h.state.projects.value.find((item) => item.id === 1).title, '甲的新名称')
      h.projects.value.push({ id: 3, title: '新项目' })
      h.selectedProjectId.value = 3; await h.flush()
      assert.equal(h.state.projects.value.find((item) => item.id === 3).title, '新项目')
      assert.equal(h.state.selectedProjectId.value, 3)
      if (kind === 'image') assert.equal(h.state.selectedProject.value.title, '新项目')
    } finally { h.close() }
  })

  test(`${kind} 精确脚本 ID 不存在时保留原 query 和空选择，不回退其他任务`, async () => {
    const h = harness(kind, { script_id: '999' })
    try {
      await h.lifecycle.mounted(); await h.flush()
      assert.equal(h.state.selectedTaskId.value, null)
      assert.equal(h.state.targetUnavailable.value, true)
      assert.equal(h.route.query.script_id, '999')
      assert.deepEqual(kind === 'image' ? h.state.pages.value : h.state.specs.value, [])
      h.route.query = { project_id: '1', script_id: '11' }; await h.flush()
      assert.equal(h.state.selectedTaskId.value, 11)
      assert.equal(h.state.targetUnavailable.value, false)
    } finally { h.close() }
  })

  test(`${kind} 精确批次或编译 ID 不存在时保持空结果；新有效链接可恢复`, async () => {
    const idKey = kind === 'image' ? 'batch_id' : 'compilation_id'
    const h = harness(kind, { [idKey]: '999', tab: 'results' })
    try {
      await h.lifecycle.mounted(); await h.flush()
      assert.equal(h.state.selectedTaskId.value, 11)
      assert.equal(kind === 'image' ? h.state.selectedBatchId.value : h.state.latestSpecCompilation.value, null)
      assert.equal(h.state.targetUnavailable.value, true)
      assert.equal(h.route.query[idKey], '999')
      assert.deepEqual(kind === 'image' ? h.state.pages.value : h.state.specs.value, [])
      h.route.query = { project_id: '1', script_id: '11', [idKey]: '111', tab: 'results' }; await h.flush()
      assert.equal(kind === 'image' ? h.state.selectedBatchId.value : h.state.latestSpecCompilation.value.id, 111)
      assert.equal(h.state.targetUnavailable.value, false)
      assert.ok((kind === 'image' ? h.state.pages.value : h.state.specs.value).length > 0)
    } finally { h.close() }
  })
}


test('生成漫画须主动选择补缺，未选终稿的已有候选页不会重生成', async () => {
  const h = harness('image')
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.pages.value = [
      { ...h.page(11), page_id: 110 },
      { ...h.page(11), page_id: 111, page_no: 2, images: [{ id: 800 }], selected_image_id: null },
      { ...h.page(11), page_id: 112, page_no: 3, images: [{ id: 801 }], selected_image_id: 801 },
    ]
    assert.equal(h.state.canGenerate.value, false)
    await h.state.generateBatch()
    assert.equal(h.generated.length, 0)
    h.state.selectMissing()
    assert.equal(h.state.canGenerate.value, true)
    await h.state.generateBatch(); await h.flush()
    assert.deepEqual(h.generated[0].payload.page_ids, [110])
    assert.equal(h.state.selectedBatch.value.batch_size, 1)
    const job = h.jobList[0]
    h.batches.find((item) => item.id === job.target_id).status = 'succeeded'
    h.eventSources[0].emitEvent('done', { ...job, status: 'succeeded' }, 1); await h.flush()
    h.state.pages.value = [{ ...h.page(11), images: [{ id: 800 }], selected_image_id: null }]
    h.state.selectMissing()
    assert.equal(h.state.canGenerate.value, false)
  } finally { h.close() }
})

test('按页码范围跨分页替换选择，忽略搜索过滤并仅提交范围内真实页面', async () => {
  const h = harness('image')
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.pages.value = Array.from({ length: 80 }, (_, i) => ({ ...h.page(11), page_id: 1000 + i * 3, page_no: i + 1 }))
    h.state.pages.value[20].images = [{ id: 800 }]
    h.state.selectedPageIds.value = [1000]
    h.state.pageSearch.value = '80'
    h.state.pageStatusFilter.value = 'generated'
    h.state.pageRangeStart.value = 20
    h.state.pageRangeEnd.value = 22
    assert.equal(h.state.canSelectPageRange.value, true)
    h.state.selectPageRange()
    assert.deepEqual(h.state.selectedPageIds.value, [1057, 1060, 1063])
    await h.state.generateBatch(); await h.flush()
    assert.deepEqual(h.generated[0].payload.page_ids, [1057, 1060, 1063])
    assert.equal(h.state.selectedBatch.value.batch_size, 3)
    assert.equal(h.state.canSelectPageRange.value, false)
  } finally { h.close() }
})

test('无效范围不改变选择，单页和缺号范围只选择实际页码；切换脚本清除范围', async () => {
  const h = harness('image')
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.pages.value = [1, 3, 5].map(n => ({ ...h.page(11), page_id: 100 + n, page_no: n }))
    h.state.selectedPageIds.value = [101]
    for (const [start, end] of [[null, 3], [1, null], [4, 2], [0, 3], [1, 6], [1.5, 3], [2, 2]]) {
      h.state.pageRangeStart.value = start; h.state.pageRangeEnd.value = end
      assert.equal(h.state.canSelectPageRange.value, false)
      h.state.selectPageRange()
      assert.deepEqual(h.state.selectedPageIds.value, [101])
    }
    h.state.pageRangeStart.value = 3; h.state.pageRangeEnd.value = 3
    h.state.selectPageRange()
    assert.deepEqual(h.state.selectedPageIds.value, [103])
    h.state.pageRangeEnd.value = 5
    h.state.selectPageRange()
    assert.deepEqual(h.state.selectedPageIds.value, [103, 105])
    h.state.selectedTaskId.value = 12; await h.flush()
    assert.equal(h.state.pageRangeStart.value, null)
    assert.equal(h.state.pageRangeEnd.value, null)
    assert.deepEqual(h.state.selectedPageIds.value, [])
  } finally { h.close() }
})

test('范围选择保留过期页供修复，不能绕过提示词校验或在加载期间改选', async () => {
  const h = harness('image')
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.pages.value = [
      { ...h.page(11), page_id: 101, page_no: 1 },
      { ...h.page(11), page_id: 102, page_no: 2, spec_stale: true },
    ]
    h.state.pageRangeStart.value = 1; h.state.pageRangeEnd.value = 2
    h.state.loadingPages.value = true
    h.state.selectPageRange()
    assert.deepEqual(h.state.selectedPageIds.value, [])
    h.state.loadingPages.value = false
    h.state.selectPageRange()
    assert.deepEqual(h.state.selectedPageIds.value, [101, 102])
    assert.equal(h.state.canGenerate.value, false)
    await h.state.generateBatch()
    assert.equal(h.generated.length, 0)
  } finally { h.close() }
})

test('选中已准备页面批量追加，保留已有候选', async () => {
  const h = harness('image')
  try {
    const initialPages = [
      { ...h.page(11), page_id: 110, images: [{ id: 800 }] },
      { ...h.page(11), page_id: 111, page_no: 2, images: [] },
    ]
    h.imageApi.listImageGenerationPages = async () => initialPages.map((item) => ({ ...item, images: [...item.images] }))
    await h.lifecycle.mounted(); await h.flush()
    h.state.togglePageSelection(110, true)
    h.state.activeGenerationTab.value = 'results'
    await h.state.generateBatch(); await h.flush()
    assert.deepEqual(h.generated[0].payload.page_ids, [110])
    assert.equal(h.state.activeGenerationTab.value, 'results')
    assert.equal(h.state.generating.value, true)
    assert.equal(h.state.selectedBatchId.value, 112)
    assert.equal(h.state.pages.value[0].images[0].id, 800)
    assert.equal(h.notifications.length, 0)
  } finally { h.close() }
})

test('缺少提示词的单页禁止生成；切换脚本清除批量选择', async () => {
  const h = harness('image')
  try {
    await h.lifecycle.mounted(); await h.flush()
    await h.state.generatePage({ ...h.page(11), latest_spec_id: null }); await h.flush()
    assert.equal(h.generated.length, 0)
    assert.ok(h.notifications.length > 0)
    h.state.togglePageSelection(110, true)
    h.state.selectedTaskId.value = 12; await h.flush()
    assert.deepEqual([...h.state.selectedPageIds.value], [])
  } finally { h.close() }
})

test('工作台不提供模式选择，生图请求不携带模式字段', async () => {
  const h = harness('image')
  try {
    await h.lifecycle.mounted(); await h.flush()
    assert.equal(h.state.generationMode, undefined)
    assert.equal(Object.hasOwn(h.state.streamPayload(), 'generation_mode'), false)
    assert.equal(h.modeModule.exports.useGenerationMode, undefined)
  } finally { h.close() }
})

test('生图准备语言按脚本保存，与界面语言独立', () => {
  const h = harness('image')
  try {
    localStorage.setItem('comaic-prompt-language-13', 'original')
    const first = h.modeModule.exports.usePromptLanguage(vue.ref(11))
    const same = h.modeModule.exports.usePromptLanguage(vue.ref(11))
    const other = h.modeModule.exports.usePromptLanguage(vue.ref(12))
    const legacy = h.modeModule.exports.usePromptLanguage(vue.ref(13))
    assert.equal(first.value, null)
    assert.equal(legacy.value, null)
    first.value = 'zh'
    assert.equal(same.value, 'zh')
    assert.equal(other.value, null)
    assert.equal(localStorage.getItem('comaic-prompt-language-11'), 'zh')
    same.value = 'en'
    assert.equal(first.value, 'en')
    same.value = null
    assert.equal(first.value, null)
    assert.equal(localStorage.getItem('comaic-prompt-language-11'), null)
  } finally { h.close() }
})

test('出图仅使用已准备的提示词，不提供语言和准备重试入口', async () => {
  const h = harness('image')
  try {
    await h.lifecycle.mounted(); await h.flush()
    assert.equal(h.state.promptLanguage, undefined)
    assert.equal(h.state.retryPreparation, undefined)
    await h.state.generatePage(h.page(11)); await h.flush()
    assert.equal(h.generated[0].payload.prompt_language, undefined)
    assert.equal(h.generated[0].payload.output_language, undefined)
  } finally { h.close() }
})

test('冻结子集续跑进度由服务端剩余候选数校正，不使用任务全页数', async () => {
  const h = harness('image')
  try {
    h.batches[0].status = 'suspended'
    h.batches[0].candidate_count = 3
    h.batches[0].batch_size = 6
    h.batches[0].progress = { completed_candidates: 3, images_count: 3, latest_image_id: null, active_runs: 0 }
    await h.lifecycle.mounted(); await h.flush()
    h.state.pages.value = Array.from({ length: 10 }, (_, i) => ({ ...h.page(11), page_id: 110 + i, page_no: i + 1 }))
    await h.state.continueBatch(); await h.flush()
    h.eventSources[0].emitEvent('progress', {
      stage: 'start', task_id: 111, script_id: 11, total: 1, batch_size: 2,
      completed: 0, succeeded: 0, failed: 0, completed_candidates: 3, total_candidates: 5,
    }, 1)
    await h.flush()
    assert.equal(h.state.generationJob.state.value.batchSize, 2)
    assert.equal(h.state.generationJob.state.value.totalCandidates, 5)
  } finally { h.close() }
})

test('浏览器禁用存储时提示词语言仍保留；页面刷新清除失效选择', async () => {
  const h = harness('image')
  try {
    await h.lifecycle.mounted(); await h.flush()
    global.localStorage = { getItem: () => { throw Error('disabled') }, setItem: () => { throw Error('disabled') } }
    const language = h.modeModule.exports.usePromptLanguage(vue.ref(90))
    assert.equal(language.value, null)
    language.value = 'en'
    assert.equal(h.modeModule.exports.usePromptLanguage(vue.ref(90)).value, 'en')
    h.state.togglePageSelection(110, true)
    h.state.togglePageSelection(999, true)
    await h.state.loadPages()
    assert.deepEqual([...h.state.selectedPageIds.value], [110])
  } finally { h.close() }
})


test('无 Seed 绑定时允许新生成和单页重画，冻结批次仍能续跑', async () => {
  const h = harness('image', { batch_id: '111', tab: 'generate' })
  try {
    h.batches[0].status = 'suspended'
    await h.lifecycle.mounted(); await h.flush()
    h.state.workflows.value[0].bindings = { schema_version: 1, bindings: [] }
    h.state.selectMissing()
    await h.state.generateBatch(); await h.flush()
    assert.equal(h.generated.length, 1)
    let job = h.jobList[0]
    h.batches.find((item) => item.id === job.target_id).status = 'succeeded'
    h.eventSources.at(-1).emitEvent('done', { ...job, status: 'succeeded' }, 1); await h.flush()

    await h.state.generatePage(h.state.pages.value[0]); await h.flush()
    assert.equal(h.generated.length, 2)
    job = h.jobList[0]
    h.batches.find((item) => item.id === job.target_id).status = 'succeeded'
    h.eventSources.at(-1).emitEvent('done', { ...job, status: 'succeeded' }, 1); await h.flush()

    h.state.selectedBatchId.value = 111; await h.flush()
    await h.state.continueBatch(); await h.flush()
    assert.deepEqual(h.continued, [111])
    job = h.jobList[0]
    h.batches.find((item) => item.id === 111).status = 'suspended'
    h.eventSources.at(-1).emitEvent('done', { ...job, status: 'suspended' }, 1); await h.flush()

    h.state.workflows.value = []
    await h.state.continueBatch()
    assert.deepEqual(h.continued, [111])
    assert.equal(h.notifications.at(-1).message, 'imageGeneration.errors.selectWorkflow')
  } finally { h.close() }
})

test('一致性评测通过 useJob 订阅 SSE 推进阶段并在 done 后回读轨道，支持刷新恢复与暂停', async () => {
  const h = harness('image', { batch_id: '111', tab: 'consistency' })
  const baseTask = {
    id: 501,
    batch_task_id: 111,
    script_id: 11,
    status: 'pending',
    source_hash: 'hash-1',
    thresholds: { cids_cross_min: 0.5, cids_self_min: 0.5, csd_cross_min: 0.5, csd_self_min: 0.5, occm_min: 0.5, copy_paste_max: 0.5 },
    metric_version: 'v1',
    progress: {},
    error_code: null,
    error_message: null,
    finished_at: null,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:00Z',
    tracks: [],
  }
  const job = {
    id: 7501,
    kind: 'consistency_evaluation',
    lane: 'eval',
    project_id: 1,
    target_type: 'consistency_evaluation_task',
    target_id: 501,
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
  const finishedTask = {
    ...baseTask,
    status: 'succeeded',
    progress: { phase: 'completed', completed_tracks: 1, total_tracks: 1 },
    tracks: [{ id: 1, evaluation_task_id: 501, candidate_index: 1, status: 'passed', passed: true, image_ids: { 110: 900 }, metrics: { cids_cross: 0.85 }, details: {}, error_code: null, error_message: null, adopted_at: null, created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z' }],
  }
  h.consistencyApi.getConsistencyReadiness = async () => ({
    ready: true, batch_task_id: 111, metric_version: 'v1', errors: [], warnings: [],
    runtime: null, track_count: 1, incomplete_tracks: [], source_hash: 'hash-1', reference_baseline: null,
  })
  h.consistencyApi.listConsistencyEvaluations = async () => []
  h.consistencyApi.createConsistencyEvaluation = async () => {
    h.jobList.unshift(job)
    return { job, task: baseTask }
  }
  h.consistencyApi.getConsistencyEvaluation = async () => finishedTask
  try {
    await h.lifecycle.mounted(); await h.flush()
    await h.state.evaluateConsistency(); await h.flush()
    assert.equal(h.eventSources.length, 1)
    assert.equal(h.eventSources[0].url, '/api/jobs/7501/events')

    h.eventSources[0].emitEvent('status', { status: 'running', attempt: 1 }, 1)
    h.eventSources[0].emitEvent('progress', { task_id: 501, phase: 'waiting_comfyui', completed: 0 }, 2)
    assert.equal(h.state.consistencyTask.value.status, 'waiting_resource')
    assert.equal(h.state.consistencyTask.value.progress.phase, 'waiting_comfyui')

    h.eventSources[0].emitEvent('progress', { task_id: 501, phase: 'vistorybench', completed: 0, total: 1 }, 3)
    assert.equal(h.state.consistencyTask.value.status, 'running')
    assert.equal(h.state.consistencyTask.value.progress.phase, 'vistorybench')

    // 支持在运行中通过统一 /api/jobs/{id}/suspend 暂停评测
    await h.state.suspendConsistencyEvaluation()
    assert.deepEqual(h.suspendedJobs, [7501])

    // 收到 done 事件后自动回读完整轨道指标
    h.eventSources[0].emitEvent('done', { ...job, status: 'succeeded' }, 3)
    await h.flush()
    assert.equal(h.state.consistencyTask.value.status, 'succeeded')
    assert.equal(h.state.consistencyTask.value.tracks.length, 1)
    assert.equal(h.state.consistencyTask.value.tracks[0].metrics.cids_cross, 0.85)
  } finally { h.close() }
})

test('刷新评测页面后自动发现运行中一致性评测 Job 并续接进度', async () => {
  const h = harness('image', { batch_id: '111', tab: 'consistency' })
  const runningTask = {
    id: 502,
    batch_task_id: 111,
    script_id: 11,
    status: 'waiting_resource',
    source_hash: 'hash-2',
    thresholds: { cids_cross_min: 0.5, cids_self_min: 0.5, csd_cross_min: 0.5, csd_self_min: 0.5, occm_min: 0.5, copy_paste_max: 0.5 },
    metric_version: 'v1',
    progress: { phase: 'waiting_comfyui', completed: 0 },
    error_code: null,
    error_message: null,
    finished_at: null,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:00Z',
    tracks: [],
  }
  const activeJob = {
    id: 7502,
    kind: 'consistency_evaluation',
    lane: 'eval',
    project_id: 1,
    target_type: 'consistency_evaluation_task',
    target_id: 502,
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
  h.jobList.unshift(activeJob)
  h.consistencyApi.getConsistencyReadiness = async () => ({
    ready: true, batch_task_id: 111, metric_version: 'v1', errors: [], warnings: [],
    runtime: null, track_count: 2, incomplete_tracks: [], source_hash: 'hash-2', reference_baseline: null,
  })
  h.consistencyApi.listConsistencyEvaluations = async () => [runningTask]
  h.consistencyApi.getConsistencyEvaluation = async () => ({ ...runningTask, status: 'failed', error_code: 'consistency.evaluation_failed' })
  try {
    await h.lifecycle.mounted(); await h.flush()
    assert.equal(h.eventSources.length, 1)
    assert.equal(h.eventSources[0].url, '/api/jobs/7502/events')

    h.eventSources[0].emitEvent('progress', { task_id: 502, phase: 'vistorybench', completed: 1, total: 2 }, 1)
    assert.equal(h.state.consistencyTask.value.status, 'running')
    assert.equal(h.state.consistencyTask.value.progress.phase, 'vistorybench')

    h.eventSources[0].emitEvent('error', { error_code: 'consistency.evaluation_failed', error_params: {} }, 2)
    h.eventSources[0].emitEvent('status', { status: 'failed', error_code: 'consistency.evaluation_failed', error_params: {} }, 3)
    await h.flush()
    assert.equal(h.eventSources[0].closed, false, '终态 status 与 done 分帧到达时不得提前断连')
    h.eventSources[0].emitEvent('done', { ...activeJob, status: 'failed', error_code: 'consistency.evaluation_failed' }, 3)
    await h.flush()
    assert.equal(h.state.consistencyTask.value.status, 'failed')
    assert.equal(h.state.consistencyTask.value.error_code, 'consistency.evaluation_failed')
  } finally { h.close() }
})

test('一致性评测在终态 status 与 done 分帧到达时保持订阅并完整回读轨道指标', async () => {
  const h = harness('image', { batch_id: '111', tab: 'consistency' })
  const baseTask = {
    id: 503,
    batch_task_id: 111,
    script_id: 11,
    status: 'pending',
    source_hash: 'hash-3',
    thresholds: { cids_cross_min: 0.5, cids_self_min: 0.5, csd_cross_min: 0.5, csd_self_min: 0.5, occm_min: 0.5, copy_paste_max: 0.5 },
    metric_version: 'v1',
    progress: {},
    error_code: null,
    error_message: null,
    finished_at: null,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:00Z',
    tracks: [],
  }
  const job = {
    id: 7503,
    kind: 'consistency_evaluation',
    lane: 'eval',
    project_id: 1,
    target_type: 'consistency_evaluation_task',
    target_id: 503,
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
  const finishedTask = {
    ...baseTask,
    status: 'succeeded',
    progress: { phase: 'complete', completed: 1, total: 1 },
    tracks: [{ id: 9, evaluation_task_id: 503, candidate_index: 1, status: 'passed', passed: true, image_ids: { 110: 900 }, metrics: { cids_cross: 0.91 }, details: {}, error_code: null, error_message: null, adopted_at: null, created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z' }],
  }
  let getCalls = 0
  h.consistencyApi.getConsistencyReadiness = async () => ({
    ready: true, batch_task_id: 111, metric_version: 'v1', errors: [], warnings: [],
    runtime: null, track_count: 1, incomplete_tracks: [], source_hash: 'hash-3', reference_baseline: null,
  })
  h.consistencyApi.listConsistencyEvaluations = async () => []
  h.consistencyApi.createConsistencyEvaluation = async () => {
    h.jobList.unshift(job)
    return { job, task: baseTask }
  }
  h.consistencyApi.getConsistencyEvaluation = async () => {
    getCalls += 1
    return finishedTask
  }
  try {
    await h.lifecycle.mounted(); await h.flush()
    await h.state.evaluateConsistency(); await h.flush()
    h.eventSources[0].emitEvent('status', { status: 'running', attempt: 1 }, 1)
    h.eventSources[0].emitEvent('progress', { task_id: 503, phase: 'vistorybench', completed: 0, total: 1 }, 2)
    await h.flush()

    // 模拟真实 FastAPI：先发终态 status，跨事件循环后再发 done
    h.eventSources[0].emitEvent('status', { status: 'succeeded', result: { task_id: 503, progress: { phase: 'complete', completed: 1, total: 1 } } }, 3)
    await h.flush()
    assert.equal(h.eventSources[0].closed, false, '收到终态 status 后应继续等待 done 帧')
    assert.equal(h.state.consistencyRunning.value, true)

    h.eventSources[0].emitEvent('done', { ...job, status: 'succeeded' }, 3)
    await h.flush()
    assert.equal(getCalls, 1)
    assert.equal(h.state.consistencyTask.value.status, 'succeeded')
    assert.equal(h.state.consistencyTask.value.tracks.length, 1)
    assert.equal(h.state.consistencyTask.value.tracks[0].metrics.cids_cross, 0.91)
    assert.equal(h.eventSources[0].closed, true)
  } finally { h.close() }
})

test('出图提交与流式进行期间触发窗口获焦不会中断订阅或吞掉新批次', async () => {
  const h = harness('image', { batch_id: '111', tab: 'results' })
  const submitGate = deferred()
  const originalGenerate = h.imageApi.generateImagesForScript
  let listBatchCalls = 0
  const originalListBatches = h.imageApi.listGenerationBatches
  h.imageApi.listGenerationBatches = async (scriptId) => {
    listBatchCalls += 1
    return originalListBatches(scriptId)
  }
  h.imageApi.generateImagesForScript = async (scriptId, payload) => {
    await submitGate.promise
    return originalGenerate(scriptId, payload)
  }
  try {
    await h.lifecycle.mounted(); await h.flush()
    const callsBeforeSubmit = listBatchCalls
    h.state.selectMissing()
    const pendingSubmit = h.state.generateBatch()
    await h.flush()
    // POST 尚未返回时触发 window focus：不得刷掉 batchLoadToken 或触发额外 loadBatches。
    h.state.refreshOnFocus(); await h.flush()
    assert.equal(listBatchCalls, callsBeforeSubmit)

    submitGate.resolve()
    await pendingSubmit; await h.flush()
    assert.equal(h.eventSources.length, 1)
    const activeBatchId = h.state.selectedBatch.value.id
    assert.equal(h.state.generationBatchActive.value, true)

    // 活跃 SSE 订阅期间再次获焦：不得覆盖实时状态或重建拉取。
    const callsWhileRunning = listBatchCalls
    h.state.refreshOnFocus(); await h.flush()
    assert.equal(listBatchCalls, callsWhileRunning)
    assert.equal(h.state.selectedBatch.value.id, activeBatchId)
    assert.equal(h.eventSources[0].closed, false)
  } finally { h.close() }
})

test('恢复保护拒绝且单条回读失败时批次仍退回原可续跑状态，page_done 时间线文案非空', async () => {
  const h = harness('image', { batch_id: '111', tab: 'results' })
  h.translations['imageGeneration.events.progressText'] = '完成 {completed}/{total}，成功 {succeeded}，失败 {failed}'
  try {
    h.batches[0].status = 'suspended'
    await h.lifecycle.mounted(); await h.flush()
    await h.state.continueBatch(); await h.flush()
    const es = h.eventSources[0]
    const job = h.jobList[0]
    h.imageApi.getGenerationBatch = async () => { throw new Error('network down') }
    h.imageApi.listGenerationBatches = async () => [{ ...h.batches[0], status: 'suspended' }]
    es.emitEvent('status', { status: 'running', attempt: 1 }, 1)
    es.emitEvent('progress', { stage: 'page_done', task_id: 111, script_id: 11, page_id: 110, page_no: 1, completed: 1, succeeded: 1, failed: 0, total: 2, completed_candidates: 1, total_candidates: 2 }, 2)
    await h.flush()
    const pageDoneEntry = h.state.progressEvents.value.find((item) => item.content.includes('1/2'))
    assert.ok(pageDoneEntry, 'page_done 时间线应包含可读进度描述')

    es.emitEvent('error', { error_code: 'image_generation.batch_busy', error_params: {} }, 3)
    es.emitEvent('status', { status: 'failed', error_code: 'image_generation.batch_busy', error_params: {} }, 4)
    es.emitEvent('done', { ...job, status: 'failed', error_code: 'image_generation.batch_busy', error_params: {} }, 4)
    await h.flush()
    assert.equal(h.state.selectedBatch.value.status, 'suspended')
    assert.equal(h.state.generationBatchActive.value, false)
  } finally { h.close() }
})

test('准备页 onDone 刷新期间切项目不串写错误提示或标签页，且排队长按暂停不重复弹窗', async () => {
  const h = harness('spec', { tab: 'compile' })
  const slowListSpecs = deferred()
  let slowOnce = true
  const originalListSpecs = h.specApi.listImageSpecs
  h.specApi.listImageSpecs = async (taskId) => {
    if (slowOnce && taskId === 11 && h.jobList.length > 0) {
      slowOnce = false
      await slowListSpecs.promise
    }
    return originalListSpecs(taskId)
  }
  try {
    await h.lifecycle.mounted(); await h.flush()
    await h.state.compile(); await h.flush()
    const es = h.eventSources[0]
    const job = h.jobList[0]
    const batch = h.compilationItems.find((item) => item.id === job.target_id)
    Object.assign(batch, { status: 'succeeded', completed_pages: 1, completed_specs: 3 })
    es.emitEvent('status', { status: 'succeeded' }, 1)
    es.emitEvent('done', { ...job, status: 'succeeded' }, 1)
    await h.flush()

    // 在 onDone 仍等待 listImageSpecs 时切换到项目 2：旧编译完成不得切新项目 tab 或弹出成功提示。
    h.selectedProjectId.value = 2
    await h.flush()
    slowListSpecs.resolve()
    await h.flush()
    assert.deepEqual(h.notifications, [])

    // 切回项目 1，测试 queued 立即暂停与 SSE done 并发到达时不重复弹出 suspended 提示，且窗口获焦可发现新运行任务。
    h.selectedProjectId.value = 1
    await h.flush()
    const queuedComp = {
      id: 199, script_id: 11, source_hash: 'h', status: 'pending',
      total_pages: 2, completed_pages: 0, total_specs: 6, completed_specs: 0,
      failed_pages: [], error_code: null, error_message: null,
      created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z',
    }
    const queuedJob = h.makeJobRecord({
      id: 8999, kind: 'image_spec_compile', lane: 'llm', project_id: 1,
      target_type: 'image_spec_compilation', target_id: 199, status: 'queued',
    })
    h.compilationItems.unshift(queuedComp)
    h.jobList.unshift(queuedJob)
    h.state.refreshOnFocus(); await h.flush()
    assert.equal(h.state.latestSpecCompilation.value.id, 199)
    assert.equal(h.state.canCompile.value, false)

    const queuedEs = h.eventSources.at(-1)
    h.jobsApi.suspendJob = async () => {
      queuedJob.status = 'suspended'
      queuedJob.cancel_requested = true
      queuedComp.status = 'suspended'
      queuedEs.emitEvent('status', { status: 'suspended' }, 1)
      queuedEs.emitEvent('done', { ...queuedJob }, 1)
      return { ...queuedJob }
    }
    await h.state.suspendCompile(); await h.flush()
    assert.equal(h.notifications.filter((n) => n.message === 'imageSpecs.messages.suspended').length, 1)
  } finally { h.close() }
})

test('准备页有其他运行中编译时禁用编译按钮，且失败记录无 failed_pages 时仍展示 error_code 译文', async () => {
  const h = harness('spec', { compilation_id: '111', tab: 'compile' })
  h.translations['backendErrors.image_spec.compilation_interrupted'] = '生图准备编译已中断'
  try {
    h.compilationItems.unshift({
      id: 113, script_id: 11, source_hash: 'h', status: 'running',
      total_pages: 2, completed_pages: 0, total_specs: 6, completed_specs: 0,
      failed_pages: [], error_code: null, error_message: null,
      created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z',
    })
    await h.lifecycle.mounted(); await h.flush()
    assert.equal(h.state.latestSpecCompilation.value.id, 111)
    assert.equal(h.state.canCompile.value, false)

    h.compilationItems[0].status = 'suspended'
    h.compilationItems[0].error_code = 'image_spec.compilation_interrupted'
    h.route.query = { ...h.route.query, compilation_id: '113' }
    await h.state.loadTask(); await h.flush()
    assert.equal(h.state.latestSpecCompilation.value.id, 113)
    assert.equal(h.state.latestCompilationErrorMessage.value, '生图准备编译已中断')
  } finally { h.close() }
})

test('准备页支持手动编辑、重置单页规格，并将 propose_manual 传入编译请求', async () => {
  const h = harness('spec', { tab: 'results' })
  try {
    await h.lifecycle.mounted(); await h.flush()
    const targetSpec = h.state.specs.value[0]
    h.state.openSpecEditor(targetSpec)
    assert.equal(h.state.editorVisible.value, true)
    assert.equal(h.state.editingSpec.value.id, targetSpec.id)

    await h.state.saveEditedSpec(targetSpec.id, {
      positive_prompt: '人工精修提示词',
      reference_asset_ids: [81],
    })
    assert.equal(h.specEdits.length, 1)
    assert.equal(h.state.editorVisible.value, false)
    assert.equal(h.state.specs.value[0].source, 'manual')
    assert.equal(h.state.specs.value[0].positive_prompt, '人工精修提示词')

    await h.state.resetEditedSpec(h.state.specs.value[0])
    assert.deepEqual(h.specResets, [targetSpec.id])
    assert.equal(h.state.specs.value[0].source, 'compiled')
    assert.equal(h.state.specs.value[0].positive_prompt, '恢复后的编译提示词')

    h.state.proposeManual.value = true
    await h.state.compile(); await h.flush()
    assert.equal(h.compileRequests.at(-1).payload.propose_manual, true)
    assert.equal(h.state.proposeManual.value, false, '编译提交后 proposeManual 必须自动复位')
  } finally { h.close() }
})

test('十页试画仅发送第十页，隐藏选择明确计数，空筛选不能回退到整本', async () => {
  const h = harness('image')
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.pages.value = Array.from({length: 10}, (_, i) => ({
      ...h.page(11), page_id: 211+i, page_no: i+1, scope_revision:'preview-'+i,
    }))
    h.state.pageSearch.value = '1'
    assert.deepEqual(h.state.targetPages.value.map(p=>p.page_no), [1])
    h.state.pageSearch.value = '12'
    assert.equal(h.state.canGenerate.value, false)
    h.state.pageSearch.value = '10'
    h.state.selectedPageIds.value = [211,220]
    assert.equal(h.state.hiddenSelections.value,1)
    h.state.selectedPageIds.value = []
    assert.deepEqual(h.state.targetPages.value.map(p=>p.page_id),[220])
    h.state.submitScope(); await h.flush()
    assert.equal(h.generated.length,1)
    assert.deepEqual(h.generated[0].payload.expected_scope, {220:'preview-9'})
    assert.deepEqual(h.state.selectedPageIds.value, [])
  } finally { h.close() }
})

test('点击开始出图默认选中所有未生成页面，已有勾选时保留原范围', async () => {
  const h = harness('image')
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.pages.value = [
      { ...h.page(11), page_id: 301, page_no: 1, images: [{ id: 1, object_url: '/a.png', status: 'succeeded' }] },
      { ...h.page(11), page_id: 302, page_no: 2, images: [] },
      { ...h.page(11), page_id: 303, page_no: 3, images: [] },
    ]
    h.state.selectedPageIds.value = []
    h.state.openStartGenerationScope()
    assert.equal(h.state.checkScope.value, true)
    assert.deepEqual(h.state.selectedPageIds.value, [302, 303])

    h.state.checkScope.value = false
    h.state.selectedPageIds.value = [301]
    h.state.openStartGenerationScope()
    assert.equal(h.state.checkScope.value, true)
    assert.deepEqual(h.state.selectedPageIds.value, [301])
  } finally { h.close() }
})

test('生图准备支持弹窗选择准备范围：仅缺失与过期、页码区间、剧本分段、筛选结果与强制重编开关', async () => {
  const h = harness('spec')
  try {
    await h.lifecycle.mounted(); await h.flush()
    const basePage = h.state.scriptPages.value[0]
    h.state.scriptPages.value = [
      { ...basePage, id: 501, page_no: 1, section_id: 10, section_no: 1 },
      { ...basePage, id: 502, page_no: 2, section_id: 10, section_no: 1 },
      { ...basePage, id: 503, page_no: 3, section_id: 20, section_no: 2 },
      { ...basePage, id: 504, page_no: 4, section_id: 20, section_no: 2 },
    ]
    const baseSpec = h.state.specs.value[0]
    h.state.specs.value = [
      { ...baseSpec, id: 601, page_id: 501, page_no: 1, prompt_type: h.state.selectedPromptType.value, spec_stale: false },
      { ...baseSpec, id: 602, page_id: 502, page_no: 2, prompt_type: h.state.selectedPromptType.value, spec_stale: true },
    ]
    await h.flush()

    // 1. 默认打开选中「仅缺失与过期页」（P02 过期 + P03/P04 缺失），跳过有效的 P01
    h.state.openCompileScopeDialog()
    assert.equal(h.state.compileScopeDialogVisible.value, true)
    assert.equal(h.state.compileScopeMode.value, 'pending')
    assert.deepEqual(h.state.compileScopeSelectedPageIds.value, [502, 503, 504])
    await h.state.submitCompileScope(); await h.flush()
    assert.equal(h.state.compileScopeDialogVisible.value, false)
    assert.deepEqual(h.compileRequests.at(-1).payload.page_ids, [502, 503, 504])
    assert.equal(h.compileRequests.at(-1).payload.resume_existing, true)

    // 2. 切到「按页码范围」：非法区间拦截，合法区间 1-3 取消跳过已有页后提交 resume_existing=false
    h.state.specCompilations.value = h.state.specCompilations.value.map((c) => ({ ...c, status: 'succeeded' }))
    await h.flush()
    h.state.openCompileScopeDialog()
    h.state.compileScopeMode.value = 'range'
    h.state.compileScopeStartPage.value = 3
    h.state.compileScopeEndPage.value = 2
    assert.equal(h.state.compileRangeValid.value, false)
    assert.equal(h.state.canConfirmCompileScope.value, false)

    h.state.compileScopeStartPage.value = 1
    h.state.compileScopeEndPage.value = 3
    assert.equal(h.state.compileRangeValid.value, true)
    assert.equal(h.state.compileScopeReadyCountInSelection.value, 1)
    assert.deepEqual(h.state.compileScopeSelectedPageIds.value, [501, 502, 503])
    h.state.compileScopeSkipReady.value = false
    await h.state.submitCompileScope(); await h.flush()
    assert.deepEqual(h.compileRequests.at(-1).payload.page_ids, [501, 502, 503])
    assert.equal(h.compileRequests.at(-1).payload.resume_existing, false)

    // 3. 切到「按剧本分段」：仅提交所选分段 2 的页码（P03-P04）
    h.state.specCompilations.value = h.state.specCompilations.value.map((c) => ({ ...c, status: 'succeeded' }))
    await h.flush()
    h.state.openCompileScopeDialog()
    h.state.compileScopeMode.value = 'sections'
    assert.equal(h.state.compileScopeSections.value.length, 2)
    h.state.compileScopeSectionIds.value = [20]
    assert.deepEqual(h.state.compileScopeSelectedPageIds.value, [503, 504])
    await h.state.submitCompileScope(); await h.flush()
    assert.deepEqual(h.compileRequests.at(-1).payload.page_ids, [503, 504])
    assert.equal(h.compileRequests.at(-1).payload.resume_existing, true)

    // 4. 列表筛选「仅过期」时默认展示并选中「当前筛选结果」；切剧本时自动关闭弹窗
    h.state.specCompilations.value = h.state.specCompilations.value.map((c) => ({ ...c, status: 'succeeded' }))
    h.state.filterSpecs('stale')
    await h.flush()
    h.state.openCompileScopeDialog()
    assert.equal(h.state.showFilteredScopeOption.value, true)
    assert.equal(h.state.compileScopeMode.value, 'filtered')
    assert.deepEqual(h.state.compileScopeSelectedPageIds.value, [502])

    h.state.selectedTaskId.value = null
    await h.flush()
    assert.equal(h.state.compileScopeDialogVisible.value, false)
  } finally { h.close() }
})

test('绘制作用域激活时切换剧本，不抢跑旧作用域请求也不弹出 Scope changed 错误', async () => {
  const h = harness('image')
  try {
    h.httpMod.setDrawingScope({
      id: 14,
      project_id: 1,
      script_id: 11,
      render_project_id: 101,
      render_script_id: 111,
    })
    await h.lifecycle.mounted(); await h.flush()
    h.notifications.length = 0

    let staleCallCount = 0
    const origListPages = h.imageApi.listImageGenerationPages
    const origListBatches = h.imageApi.listGenerationBatches
    h.imageApi.listImageGenerationPages = async (scriptId, opts) => {
      if (scriptId !== 11) {
        staleCallCount += 1
        throw new DOMException('Scope changed', 'AbortError')
      }
      return origListPages(scriptId, opts)
    }
    h.imageApi.listGenerationBatches = async (scriptId) => {
      if (scriptId !== 11) {
        staleCallCount += 1
        throw new DOMException('Scope changed', 'AbortError')
      }
      return origListBatches(scriptId)
    }

    // 从剧本 11 切到剧本 12：只更新路由等待 DrawingPicker 切换作用域，不发必败请求，零错误 Toast
    h.state.selectedTaskId.value = 12
    await h.flush()
    assert.equal(h.route.query.script_id, '12')
    assert.equal(staleCallCount, 0)
    assert.deepEqual(
      h.notifications.filter((n) => n.level === 'error'),
      [],
    )

    // 即使在途请求因切换作用域被取消抛出 AbortError，也不得弹业务失败提示
    h.httpMod.setDrawingScope(null)
    h.imageApi.listImageGenerationPages = async () => {
      throw new DOMException('Scope changed', 'AbortError')
    }
    h.imageApi.listGenerationBatches = async () => {
      throw new DOMException('Scope changed', 'AbortError')
    }
    await h.state.loadPages()
    await h.state.loadBatches()
    assert.deepEqual(
      h.notifications.filter((n) => n.level === 'error'),
      [],
    )
  } finally {
    h.httpMod.setDrawingScope(null)
    h.close()
  }
})
