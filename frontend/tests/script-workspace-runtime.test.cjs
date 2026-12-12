const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const Module = require('node:module')
const test = require('node:test')
const vue = require('vue')
const { parse, compileScript } = require('@vue/compiler-sfc')
const ts = require('typescript')
const { createSrcLoader } = require('./helpers/ts-runtime.cjs')
const workspaceActivity = createSrcLoader().load('utils/workspaceActivity.ts')

const sourcePath = path.resolve(__dirname, '../src/views/ScriptWorkspaceView.vue')
const { descriptor } = parse(fs.readFileSync(sourcePath, 'utf8'))
const compiled = ts.transpileModule(compileScript(descriptor, { id: 'script-runtime-test' }).content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText

const deferred = () => {
  let resolve
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
}

// 编译实际组件脚本并注入离线接口；保留真实 Vue watch，覆盖请求与 SSE 交错到达的场景。
const harness = () => {
  const local = new Map()
  global.localStorage = { getItem: (key) => local.get(key) ?? null, setItem: (key, value) => local.set(key, value) }
  const route = vue.reactive({ path: '/scripts', query: { project_id: '1', script_task_id: '11' } })
  const selectedProjectId = vue.ref(1)
  const projects = vue.ref([{ id: 1, title: '甲' }, { id: 2, title: '乙' }])
  const loadingProjects = vue.ref(false)
  const activities = new Map()
  const replacements = []
  const suspended = []
  const continued = []
  const generated = []
  const lifecycle = {}
  const tasks = [
    { id: 12, project_id: 1, outline_version_id: 102, status: 'succeeded', mode: 'batch', total_pages: 2 },
    { id: 11, project_id: 1, outline_version_id: 101, status: 'succeeded', mode: 'batch', total_pages: 2 },
    { id: 21, project_id: 2, outline_version_id: 201, status: 'succeeded', mode: 'batch', total_pages: 2 },
    { id: 22, project_id: 2, outline_version_id: 201, status: 'succeeded', mode: 'batch', total_pages: 2 },
  ].map((item) => ({ ...item, updated_at: '2026-10-01T00:00:00Z' }))
  const page = (taskId, id = taskId * 10) => ({
    id, task_id: taskId, project_id: Math.floor(taskId / 10), page_no: 1,
    summary: '页面', script_review_status: 'passed', updated_at: '2026-10-01T00:00:00Z',
  })
  let pendingPages = null
  let streamCallbacks = null
  const stream = deferred()
  const confirm = { current: Promise.resolve() }
  const cleared = []
  const saved = []
  const api = {
    listProjectScriptTasks: async (projectId, options = {}) => tasks.filter((item) => item.project_id === projectId && (!options.outlineVersionId || item.outline_version_id === options.outlineVersionId)),
    listScriptTaskPages: async (taskId) => pendingPages?.taskId === taskId ? pendingPages.promise : [page(taskId)],
    listScriptTaskSections: async () => [],
    listScriptTaskScenes: async () => [],
    listScriptTaskCharacters: async () => [],
    streamBatchScriptGeneration: async (payload, callbacks) => { generated.push(payload); streamCallbacks = callbacks; await stream.promise },
    streamContinueScriptGeneration: async (id, _payload, callbacks) => { continued.push(id); streamCallbacks = callbacks; await stream.promise },
    suspendScriptTask: async (id) => { suspended.push(id) },
    clearPageScript: async (projectId, pageNo, taskId) => { cleared.push({ projectId, pageNo, taskId }); return page(taskId) },
    updatePageScript: async (projectId, pageNo, payload) => { saved.push({ projectId, pageNo, payload }); return { ...page(payload.task_id), ...payload, page_no: pageNo, script_review_status: 'unreviewed' } },
    createPageScript: async (projectId, payload) => { saved.push({ projectId, pageNo: payload.page_no, payload }); return { ...page(payload.task_id, payload.task_id * 10 + payload.page_no), ...payload, script_review_status: 'unreviewed' } },
  }
  const router = {
    replace: async (next) => { replacements.push(next); route.query = { ...next.query } },
    push: async (next) => { route.path = next.path; route.query = { ...next.query } },
  }
  const stubs = {
    vue: { ...vue, onMounted: (fn) => { lifecycle.mounted = fn }, onActivated: (fn) => { lifecycle.activated = fn }, onDeactivated: (fn) => { lifecycle.deactivated = fn } },
    pinia: { storeToRefs: (store) => store },
    'vue-router': { useRoute: () => route, useRouter: () => router },
    '@/components/workspace/InfoTip.vue': {},
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (key) => key }) },
    'element-plus': { ElMessage: { error() {}, warning() {}, success() {}, info() {} }, ElMessageBox: { confirm: () => confirm.current } },
    '@element-plus/icons-vue': {},
    '@/api/projects': { listProjects: async () => projects.value },
    '@/api/outline': { resolveOutlineSession: async (id) => ({ outline_versions: (id === 1 ? [102, 101] : [id * 100 + 1]).map((version_id) => ({ version_id, confirmed_at: 'yes', status: 'ready' })) }) },
    '@/api/errors': { ApiError: class extends Error {}, apiErrorMessage: (_error, _t, fallback) => fallback },
    '@/api/scripts': api,
    '@/utils/datetime': { formatLocalDateTime: () => '', formatLocalNowTime: () => '' },
    '@/utils/workspaceActivity': workspaceActivity,
    '@/stores/projectContext': { useProjectContextStore: () => ({ selectedProjectId, projects, loadingProjects, refreshProjects: async () => {} }) },
    '@/stores/activityCenter': { useActivityCenterStore: () => ({ upsertActivity: (activity) => activities.set(activity.id, activity) }) },
  }
  const runtime = new Module(sourcePath, module)
  runtime.filename = sourcePath
  runtime.paths = module.paths
  runtime.require = (id) => Object.hasOwn(stubs, id) ? stubs[id] : require(id)
  runtime._compile(compiled, sourcePath)
  const scope = vue.effectScope()
  const state = scope.run(() => runtime.exports.default.setup({}, { expose() {} }))
  const flush = async () => { for (let i = 0; i < 8; i++) { await vue.nextTick(); await new Promise(setImmediate) } }
  return { state, route, selectedProjectId, projects, tasks, activities, suspended, continued, generated, replacements, lifecycle, stream, confirm, cleared, saved, api, page,
    get callbacks() { return streamCallbacks },
    holdPages(taskId) { pendingPages = { taskId, ...deferred() }; return pendingPages },
    flush, close: () => scope.stop(),
  }
}

test('已完成批次可打开新任务配置，旧页面慢响应不回填，新提交使用当前大纲且保留历史批次', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    assert.equal(h.state.currentTask.value.id, 11)
    assert.equal(h.state.configurationExpanded.value, false)
    const oldRead = h.holdPages(11)
    const loading = h.state.loadPages()
    h.state.startNewScriptTask(); await h.flush()
    assert.equal(h.state.currentTask.value, null)
    assert.equal(h.state.configurationExpanded.value, true)
    assert.equal(h.state.selectedOutlineVersionId.value, 101)
    assert.equal(h.route.query.script_task_id, undefined)
    assert.equal(h.state.pages.value.length, 0)
    assert.equal(h.generated.length, 0)
    oldRead.resolve([h.page(11, 999)]); await loading
    assert.equal(h.state.pages.value.length, 0)
    h.state.totalPages.value = 5
    h.state.userRequirement.value = '  合成要求  '
    const running = h.state.generateBatch(); await h.flush()
    assert.deepEqual({ ...h.generated[0] }, { project_id: 1, outline_version_id: 101, total_pages: 5, user_requirement: '合成要求' })
    h.tasks.push({ id: 13, project_id: 1, outline_version_id: 101, status: 'running', mode: 'batch', total_pages: 5 })
    h.callbacks.onEvent('task', { task_id: 13 }); await h.flush()
    h.state.startNewScriptTask(); await h.flush()
    assert.equal(h.state.selectedTaskId.value, 13)
    h.tasks.find(task => task.id === 13).status = 'succeeded'
    h.callbacks.onEvent('done', {}); h.stream.resolve(); await running
    assert.equal(h.tasks.find(task => task.id === 11).status, 'succeeded')
    assert.ok(h.state.scriptTasks.value.some(task => task.id === 11))
  } finally { h.stream.resolve(); h.close() }
})

test('空任务列表和失效深链接仍可打开新任务配置，大纲未确认时不离开当前任务', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.outlineVersions.value.find(version => version.version_id === 101).confirmed_at = null
    h.state.startNewScriptTask(); await h.flush()
    assert.equal(h.state.selectedTaskId.value, 11)
    h.state.outlineVersions.value.find(version => version.version_id === 101).confirmed_at = 'yes'
    h.tasks.length = 0
    await h.state.loadScriptTasks(); await h.flush()
    assert.equal(h.state.unavailableTaskId.value, 11)
    h.state.startNewScriptTask(); await h.flush()
    assert.equal(h.state.unavailableTaskId.value, null)
    assert.equal(h.route.query.script_task_id, undefined)
    assert.equal(h.state.canGenerate.value, true)
    assert.equal(h.state.configurationExpanded.value, true)
    assert.equal(h.generated.length, 0)
  } finally { h.close() }
})

test('脚本关联名称、详情和环境条件回填后一起保存，人物选择只包含当前分段', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.sections.value = [{ id: 101, section_no: 1, page_start: 1, page_end: 1 }, { id: 102, section_no: 2, page_start: 2, page_end: 2 }]
    h.state.scenes.value = [{ id: 71, scene_key: 'room', name: '储物间', time_of_day: 'night' }, { id: 72, scene_key: 'library', name: '图书室' }]
    h.state.visualCharacters.value = [{ id: 51, section_id: 101, section_no: 1, character_key: 'lin', name: '林', outline_character: { appearance: '短发' }, current_clothing: '校服' },
      { id: 52, section_id: 102, section_no: 2, character_key: 'chen', name: '陈' }]
    const conditions = { time_of_day: '白天', weather: '晴', lighting: '窗外自然光', atmosphere: '安静' }
    const page = { ...h.page(11), section_id: 101, scene_id: 71, scene_name: '储物间', reference_subject_name: '教学楼储物间',
      character_bindings: [{ id: 51, name: '林', outline_character_id: 31, outfit_variant_id: 41 }], scene_conditions: conditions,
      characters: '林', clothing: '校服', scene: '原脚本文字', composition: '全景', character_action: '翻找', dialogue: '无' }
    h.state.pages.value = [page]
    assert.equal(h.state.pageSceneName(page), '教学楼储物间')
    assert.deepEqual(h.state.pageCharacterBindings(page).map(item => item.name), ['林'])
    assert.equal(h.state.pageCharacterDetails(page)[0].current_clothing, '校服')
    h.state.openEditScript(page); await h.flush()
    assert.deepEqual({ ...h.state.scriptForm.scene_conditions }, conditions)
    assert.deepEqual([...h.state.scriptForm.character_ids], [51])
    assert.deepEqual(h.state.editorCharacters.value.map(item => item.id), [51])
    h.state.scriptForm.scene_id = 72; h.state.scriptForm.character_ids = []
    h.state.scriptForm.scene_conditions.time_of_day = '夜晚'
    await h.state.saveManualScript()
    assert.equal(h.saved[0].payload.scene_id, 72)
    assert.deepEqual(h.saved[0].payload.character_ids, [])
    assert.equal(h.saved[0].payload.scene_conditions.time_of_day, '夜晚')
    assert.equal(h.saved[0].payload.scene, '原脚本文字')
    assert.equal(h.state.pages.value[0].script_review_status, 'unreviewed')
  } finally { h.close() }
})

test('监督时间线显示 Jev/LLM 来源并翻译稳定结论文案，保留局部修改建议', () => {
  const h = harness()
  try {
    const jev = h.state.describePayload('review', { page_no: 1, review_source: 'jev', summary_code: 'script.review.jev_passed', summary: 'raw' })
    assert.ok(jev.includes('scripts.events.reviewJev'))
    assert.ok(jev.includes('scripts.events.jevPassed'))
    const structural = h.state.describePayload('review', { page_no: 1, review_source: 'structural', summary_code: 'script.review.semantic_disabled', summary: 'raw' })
    assert.ok(structural.includes('scripts.events.reviewStructural') && structural.includes('scripts.events.semanticDisabled'))
    assert.equal(jev.includes('raw'), false)
    const llm = h.state.describePayload('review', { page_no: 2, review_source: 'llm', revision_suggestions: ['保持眼镜已戴好'] })
    assert.ok(llm.includes('scripts.events.reviewLlm') && llm.includes('保持眼镜已戴好'))
    const uncertain = h.state.describePayload('review', { page_no: 2, review_source: 'llm',
      summary_code: 'script.review.llm_uncertain', summary: 'raw', revision_suggestions: [] })
    assert.ok(uncertain.includes('scripts.events.llmUncertain') && !uncertain.includes('raw'))
  } finally { h.close() }
})

test('路由离页后长连接继续接收页面关联名称和条件，返回时保持内存结果', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    const running = h.state.generateBatch(); await h.flush()
    h.tasks.push({ id: 13, project_id: 1, outline_version_id: 101, status: 'running', mode: 'batch', total_pages: 2 })
    h.callbacks.onEvent('task', { task_id: 13 }); await h.flush()
    h.route.path = '/visual-settings'; h.lifecycle.deactivated?.(); await h.flush()
    const conditions = { time_of_day: '夜晚', weather: '雨', lighting: '室内灯光', atmosphere: '紧张' }
    h.callbacks.onEvent('page', { page: { ...h.page(13), scene_name: '储物间', reference_subject_name: '教学楼储物间',
      character_bindings: [{ id: 51, name: '林', outline_character_id: 31, outfit_variant_id: 41 }], scene_conditions: conditions } })
    await h.flush()
    const received = h.state.pages.value.find(page => page.task_id === 13)
    assert.equal(h.state.pageSceneName(received), '教学楼储物间')
    assert.deepEqual({ ...h.state.pageConditions(received) }, conditions)
    assert.equal(h.state.pageCharacterBindings(received)[0].name, '林')
    h.tasks.find(task => task.id === 13).status = 'succeeded'
    h.callbacks.onEvent('done', {}); h.stream.resolve(); await running
  } finally { h.stream.resolve(); h.close() }
})

test('通过页的输入变化后复审会回退进度，局部修订和重复事件不会多计通过页', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    const running = h.state.generateBatch(); await h.flush()
    h.tasks.push({ id: 13, project_id: 1, outline_version_id: 101, status: 'running', mode: 'batch', total_pages: 2 })
    h.callbacks.onEvent('task', { task_id: 13 }); await h.flush()
    const passed = h.page(13)
    h.callbacks.onEvent('page', { page: passed })
    const progress = h.activities.get('script-13').progress
    assert.ok(progress > 0)
    assert.equal(h.state.runContext.value.completedPageIds.size, 1)
    h.callbacks.onEvent('page', { page: { ...passed, script_review_status: 'reviewing' } })
    assert.equal(h.activities.get('script-13').progress, 0)
    assert.equal(h.state.runContext.value.completedPageIds.size, 0)
    h.callbacks.onEvent('page', { page: passed })
    h.callbacks.onEvent('section_pages', { pages: [passed, { ...h.page(13, 131), page_no: 2, script_review_status: 'reviewing' }] })
    h.callbacks.onEvent('page', { page: { ...h.page(12), script_review_status: 'reviewing' } })
    assert.equal(h.activities.get('script-13').progress, progress)
    assert.equal(h.state.runContext.value.completedPageIds.size, 1)
    h.tasks.find(task => task.id === 13).status = 'succeeded'
    h.callbacks.onEvent('done', {}); h.stream.resolve(); await running
  } finally { h.stream.resolve(); h.close() }
})

test('脚本工作台在同路由深链接中选择原批次所属大纲', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()
    assert.equal(h.state.selectedOutlineVersionId.value, 101)
    assert.equal(h.state.selectedTaskId.value, 11)
    h.route.query = { project_id: '1', script_task_id: '12' }
    await h.flush()
    assert.equal(h.state.selectedOutlineVersionId.value, 102)
    assert.equal(h.state.selectedTaskId.value, 12)
    assert.ok(h.state.pages.value.every((item) => item.task_id === 12))
  } finally { h.close() }
})

test('缓存工作台使用共享项目列表，新项目深链接与重命名即时可见', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()
    h.projects.value.push({ id: 3, title: '新项目' })
    h.tasks.push({ id: 31, project_id: 3, outline_version_id: 301, status: 'succeeded', mode: 'batch', total_pages: 2 })
    h.route.query = { project_id: '3', script_task_id: '31' }
    await h.flush()
    assert.equal(h.state.selectedTaskId.value, 31)
    assert.equal(h.state.selectedProject.value.title, '新项目')
    h.projects.value.find((item) => item.id === 3).title = '已重命名'
    assert.equal(h.state.selectedProject.value.title, '已重命名')
  } finally { h.close() }
})

test('缺少精确定位的旧活动只展示批次选项，不猜测或保留第一批次', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()
    h.route.query = { project_id: '1', activity_legacy: '1' }
    await h.flush()
    assert.equal(h.state.selectedTaskId.value, null)
    assert.equal(h.state.pages.value.length, 0)
    assert.ok(h.state.scriptTasks.value.length > 0)
    assert.equal(h.route.query.activity_legacy, '1')
    h.state.selectedTaskId.value = h.state.scriptTasks.value[0].id
    await h.flush()
    assert.equal(h.route.query.activity_legacy, undefined)
  } finally { h.close() }
})

test('精确定位的批次不存在时提示不可用，不打开其他批次', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()
    h.route.query = { project_id: '1', script_task_id: '999' }
    await h.flush()
    assert.equal(h.state.selectedTaskId.value, null)
    assert.equal(h.state.unavailableTaskId.value, 999)
    assert.equal(h.state.pages.value.length, 0)
    assert.equal(h.route.query.script_task_id, '999')
  } finally { h.close() }
})

test('切项目后旧 SSE 不串写，暂停仍针对原运行任务，终态记录可准确返回', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()
    const running = h.state.generateBatch()
    await h.flush()
    h.tasks.push({ id: 13, project_id: 1, outline_version_id: 101, status: 'running', mode: 'batch', total_pages: 2 })
    h.callbacks.onEvent('task', { task_id: 13 })
    await h.flush()
    h.selectedProjectId.value = 2
    await h.flush()
    const selected = h.state.selectedTaskId.value
    h.callbacks.onEvent('section_pages', { pages: [h.page(13)], section: { id: 130, task_id: 13, section_no: 1 } })
    await h.flush()
    assert.equal(h.state.selectedTaskId.value, selected)
    assert.ok(h.state.pages.value.every((item) => item.project_id === 2))
    assert.ok(h.state.sections.value.every((item) => item.task_id !== 13))
    await h.state.suspendBatch()
    assert.deepEqual(h.suspended, [13])
    h.tasks.find((item) => item.id === 13).status = 'succeeded'
    h.callbacks.onEvent('done', {})
    h.stream.resolve()
    await running
    const activity = h.activities.get('script-13')
    assert.equal(activity.status, 'succeeded')
    assert.equal(activity.projectId, 1)
    assert.match(activity.route, /project_id=1&script_task_id=13/)
  } finally { h.close() }
})

test('过期页面读取不得覆盖新批次；离页后的共享项目变化不得重写当前路由', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()
    const oldRead = h.holdPages(11)
    const loading = h.state.loadPages()
    h.route.query = { project_id: '1', script_task_id: '12' }
    await h.flush()
    oldRead.resolve([h.page(11, 999)])
    await loading
    assert.ok(h.state.pages.value.every((item) => item.task_id === 12))
    h.lifecycle.deactivated()
    h.route.path = '/visual-settings'
    h.route.query = {}
    const calls = h.replacements.length
    h.selectedProjectId.value = 2
    await h.flush()
    assert.equal(h.replacements.length, calls)
    assert.equal(h.route.path, '/visual-settings')
  } finally { h.close() }
})

test('继续生成捕获原暂停批次，切项目后仍可准确暂停该批次', async () => {
  const h = harness()
  try {
    h.tasks.find((item) => item.id === 11).status = 'suspended'
    await h.lifecycle.mounted()
    await h.flush()
    const running = h.state.continueBatch()
    await h.flush()
    h.selectedProjectId.value = 2
    await h.flush()
    assert.deepEqual(h.continued, [11])
    await h.state.suspendBatch()
    assert.deepEqual(h.suspended, [11])
    h.callbacks.onEvent('suspended', { task_id: 11 })
    h.stream.resolve()
    await running
    assert.equal(h.state.selectedProjectId.value, 2)
  } finally { h.close() }
})

test('清空确认期间切项目，提交仍携带最初点击页面的项目与任务', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()
    const confirmation = deferred()
    h.confirm.current = confirmation.promise
    const clearing = h.state.clearManualScript(h.page(11))
    h.selectedProjectId.value = 2
    await h.flush()
    confirmation.resolve()
    await clearing
    assert.deepEqual(h.cleared, [{ projectId: 1, pageNo: 1, taskId: 11 }])
    assert.ok(h.state.pages.value.every((item) => item.project_id === 2))
  } finally { h.close() }
})
