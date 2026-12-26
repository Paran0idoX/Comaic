const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const Module = require('node:module')
const test = require('node:test')
const vue = require('vue')
const { parse, compileScript } = require('@vue/compiler-sfc')
const ts = require('typescript')
const { createSrcLoader } = require('./helpers/ts-runtime.cjs')

const SRC_ROOT = path.resolve(__dirname, '../src')

function makeStorage(initial = {}) {
  const map = new Map(Object.entries(initial))
  return {
    map,
    api: {
      getItem: (key) => (map.has(key) ? map.get(key) : null),
      setItem: (key, value) => map.set(key, String(value)),
      removeItem: (key) => map.delete(key),
    },
  }
}

function compileSfcSetup(relPath, stubs) {
  const fullPath = path.join(SRC_ROOT, relPath)
  const { descriptor } = parse(fs.readFileSync(fullPath, 'utf8'))
  const compiled = ts.transpileModule(
    compileScript(descriptor, { id: `test-${path.basename(relPath)}` }).content,
    {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        esModuleInterop: true,
      },
    },
  ).outputText

  const runtime = new Module(fullPath, module)
  runtime.filename = fullPath
  runtime.paths = module.paths
  runtime.require = (id) => {
    if (Object.hasOwn(stubs, id)) return stubs[id]
    if (id === 'vue') {
      return (
        stubs.vue ?? {
          ...vue,
          onMounted: () => {},
          onBeforeUnmount: () => {},
        }
      )
    }
    if (id === 'pinia') return stubs.pinia ?? { storeToRefs: (store) => store }
    return require(id)
  }
  runtime._compile(compiled, fullPath)
  return runtime.exports.default
}

const flush = async () => {
  for (let i = 0; i < 6; i++) {
    await vue.nextTick()
    await new Promise(setImmediate)
  }
}

test('projectContext 按 projectId 持久化最近 script_id，校验非法值并在删除/刷新后清理残留', async () => {
  const storage = makeStorage({
    'comaic-selected-project-id': '2',
    'comaic-project-script-ids': JSON.stringify({ 1: 11, 2: 22, bad: 5, 3: -4, 4: 0 }),
  })
  const projectList = [
    { id: 1, title: '雾港', created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z' },
    { id: 2, title: '山城', created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z' },
  ]
  const loadStore = () => {
    const loader = createSrcLoader(
      { '@/api/projects': { listProjects: async () => [...projectList] } },
      { localStorage: storage.api },
    )
    return loader.load('stores/projectContext.ts').useProjectContextStore()
  }

  const store = loadStore()
  assert.equal(store.selectedProjectId.value, 2)
  assert.equal(store.getLastScriptId(1), 11)
  assert.equal(store.getLastScriptId(2), 22)
  assert.equal(store.getLastScriptId(3), null)
  assert.equal(store.getLastScriptId(4), null)
  assert.equal(store.selectedProjectLastScriptId.value, 22)

  // 非法值静默忽略，合法更新写回 localStorage
  store.setLastScriptId(2, 0)
  store.setLastScriptId(2, -9)
  store.setLastScriptId(2, 1.5)
  assert.equal(store.getLastScriptId(2), 22)

  store.setLastScriptId(2, 29)
  await flush()
  assert.equal(store.selectedProjectLastScriptId.value, 29)
  assert.deepEqual(JSON.parse(storage.map.get('comaic-project-script-ids')), { 1: 11, 2: 29 })

  // 新实例可从 localStorage 还原
  const reloaded = loadStore()
  assert.equal(reloaded.getLastScriptId(2), 29)
  assert.equal(reloaded.getLastScriptId(1), 11)

  // 删除项目 2 后，refreshProjects 自动清理已移除项目的剧本记录
  projectList.pop()
  await store.refreshProjects({ force: true })
  await flush()
  assert.equal(store.selectedProjectId.value, 1)
  assert.equal(store.getLastScriptId(2), null)
  assert.equal(store.getLastScriptId(1), 11)
  assert.deepEqual(JSON.parse(storage.map.get('comaic-project-script-ids')), { 1: 11 })

  // 清除最后一个条目时删除存储键
  store.setLastScriptId(1, null)
  await flush()
  assert.equal(store.getLastScriptId(1), null)
  assert.equal(storage.map.has('comaic-project-script-ids'), false)
})

test('projectContext 对损坏或非对象 localStorage 内容安全降级', () => {
  for (const raw of ['1', '[]', '{invalid', 'null']) {
    const storage = makeStorage({ 'comaic-project-script-ids': raw })
    const loader = createSrcLoader(
      { '@/api/projects': { listProjects: async () => [] } },
      { localStorage: storage.api },
    )
    const store = loader.load('stores/projectContext.ts').useProjectContextStore()
    assert.deepEqual(store.scriptByProject.value, {})
    assert.equal(store.getLastScriptId(1), null)
  }
})

test('jobUi 正确收敛 5 态、钳位进度、映射通道并按 3 组拆分和汇总胶囊状态', () => {
  const loader = createSrcLoader()
  const jobUi = loader.load('components/jobs/jobUi.ts')

  assert.equal(jobUi.normalizeJobUiStatus('pending'), 'queued')
  assert.equal(jobUi.normalizeJobUiStatus('waiting_resource'), 'queued')
  assert.equal(jobUi.normalizeJobUiStatus('queued'), 'queued')
  assert.equal(jobUi.normalizeJobUiStatus('running'), 'running')
  assert.equal(jobUi.normalizeJobUiStatus('succeeded'), 'succeeded')
  assert.equal(jobUi.normalizeJobUiStatus('failed'), 'failed')
  assert.equal(jobUi.normalizeJobUiStatus('suspended'), 'suspended')
  assert.equal(jobUi.normalizeJobUiStatus('unknown'), 'queued')

  assert.equal(jobUi.clampProgress(-10), 0)
  assert.equal(jobUi.clampProgress(128.4), 100)
  assert.equal(jobUi.clampProgress(42.6), 43)
  assert.equal(jobUi.clampProgress(null), null)
  assert.equal(jobUi.clampProgress(Number.NaN), null)

  assert.equal(jobUi.laneForActivityKind('characterExtraction'), 'llm')
  assert.equal(jobUi.laneForActivityKind('scriptPlan'), 'llm')
  assert.equal(jobUi.laneForActivityKind('scriptWrite'), 'llm')
  assert.equal(jobUi.laneForActivityKind('imageSpec'), 'llm')
  assert.equal(jobUi.laneForActivityKind('referencePromptBatch'), 'llm')
  assert.equal(jobUi.laneForActivityKind('imageGeneration'), 'render')
  assert.equal(jobUi.laneForActivityKind('referenceImage'), 'render')
  assert.equal(jobUi.laneForActivityKind('consistencyEvaluation'), 'eval')

  const sample = [
    { id: 'q1', kind: 'scriptWrite', label: 'A', status: 'pending', progress: null, route: '/scripts', projectId: 1, updatedAt: '' },
    { id: 'r1', kind: 'imageGeneration', label: 'B', status: 'running', progress: 35, route: '/image-generation', projectId: 2, updatedAt: '' },
    { id: 'f1', kind: 'consistencyEvaluation', label: 'C', status: 'failed', progress: 50, route: '/image-generation', projectId: 1, updatedAt: '' },
    { id: 's1', kind: 'imageSpec', label: 'D', status: 'suspended', progress: 20, route: '/image-specs', projectId: 1, updatedAt: '' },
    { id: 'ok1', kind: 'referenceImage', label: 'E', status: 'succeeded', progress: 100, route: '/visual-settings', projectId: 2, updatedAt: '' },
  ]

  const allGroups = jobUi.groupActivities(sample, 'all', 1)
  assert.deepEqual(allGroups.active.map((x) => x.id), ['r1', 'q1'])
  assert.deepEqual(allGroups.attention.map((x) => x.id), ['f1', 's1'])
  assert.deepEqual(allGroups.completed.map((x) => x.id), ['ok1'])

  const currentGroups = jobUi.groupActivities(sample, 'current', 1)
  assert.deepEqual(currentGroups.active.map((x) => x.id), ['q1'])
  assert.deepEqual(currentGroups.attention.map((x) => x.id), ['f1', 's1'])
  assert.deepEqual(currentGroups.completed.map((x) => x.id), [])

  assert.deepEqual(jobUi.summarizeActivityPill(sample), {
    running: 1,
    queued: 1,
    active: 2,
    attention: 2,
    mode: 'running',
  })
  assert.equal(jobUi.summarizeActivityPill([sample[0]]).mode, 'queued')
  assert.equal(jobUi.summarizeActivityPill([sample[2]]).mode, 'attention')
  assert.equal(jobUi.summarizeActivityPill([sample[4]]).mode, 'idle')
  assert.equal(jobUi.summarizeActivityPill([]).mode, 'idle')
})

test('shellNavigation 正确构造工序继承路由与项目切换 query', () => {
  const loader = createSrcLoader()
  const nav = loader.load('components/layout/shellNavigation.ts')

  assert.deepEqual(nav.buildWorkflowLocation('/scripts', null, 11), { path: '/scripts' })
  assert.deepEqual(nav.buildWorkflowLocation('/outline', 1, 11), {
    path: '/outline',
    query: { project_id: '1' },
  })
  assert.deepEqual(nav.buildWorkflowLocation('/visual-settings', 1, 11), {
    path: '/visual-settings',
    query: { project_id: '1', script_id: '11' },
  })
  assert.deepEqual(nav.buildWorkflowLocation('/image-specs', 1, null), {
    path: '/image-specs',
    query: { project_id: '1' },
  })

  assert.deepEqual(nav.buildSettingsLocation('/scripts', '/scripts?project_id=1'), {
    path: '/settings',
    query: { return_to: '/scripts?project_id=1' },
  })
  assert.equal(
    nav.buildSettingsLocation('/settings', '/settings?tab=api&return_to=%2Fscripts%3Fproject_id%3D1'),
    '/settings?tab=api&return_to=%2Fscripts%3Fproject_id%3D1',
  )
  assert.deepEqual(nav.buildSettingsLocation('/settings', ''), {
    path: '/settings',
  })

  // 切项目清除旧 batch_id/compilation_id，并在脚本下游页恢复目标项目最近 script_id
  assert.deepEqual(
    nav.buildProjectSwitchQuery(
      '/image-generation',
      { project_id: '1', script_id: '11', batch_id: '401', tab: 'results' },
      2,
      22,
    ),
    { tab: 'results', project_id: '2', script_id: '22' },
  )
  // 大纲页切项目不保留旧 tab
  assert.deepEqual(
    nav.buildProjectSwitchQuery('/outline', { project_id: '1', tab: 'characters' }, 2, 22),
    { project_id: '2' },
  )
  // 设置页切项目保留 tab 与 return_to，不向设置页注入无关 project_id
  assert.deepEqual(
    nav.buildProjectSwitchQuery(
      '/settings',
      { tab: 'api', return_to: '/scripts?project_id=1' },
      2,
      22,
    ),
    { tab: 'api', return_to: '/scripts?project_id=1' },
  )
})

test('JobActivityDrawer 打开仅刷新一次、无定时轮询，并支持通道识别与行内暂停防重入', async () => {
  const loader = createSrcLoader()
  const jobUi = loader.load('components/jobs/jobUi.ts')
  const workspaceActivity = loader.load('utils/workspaceActivity.ts')

  let refreshCalls = 0
  const clearFinishedCalls = []
  const suspended = []
  const refreshedJobs = []
  const messages = []
  let suspendOutcome = async (jobId) => {
    suspended.push(jobId)
    return { id: jobId, status: 'running', cancel_requested: true }
  }

  const jobRecords = vue.reactive({
    501: { job: { id: 501, lane: 'render', cancel_requested: false, status: 'running', error_code: null } },
    502: {
      job: {
        id: 502,
        lane: 'llm',
        cancel_requested: false,
        status: 'failed',
        error_code: 'llm.timeout',
        error_params: {},
      },
    },
  })
  const activities = vue.ref([
    {
      id: 'image-generation-401',
      kind: 'imageGeneration',
      label: '#401',
      status: 'running',
      progress: 40,
      route: '/image-generation?project_id=1&script_id=11&batch_id=401',
      projectId: 1,
      jobId: 501,
      updatedAt: '2026-10-01T00:00:00Z',
    },
    {
      id: 'script-write-12',
      kind: 'scriptWrite',
      label: '#12',
      status: 'failed',
      progress: 30,
      route: '/scripts?project_id=1&script_id=12&tab=write',
      projectId: 1,
      jobId: 502,
      updatedAt: '2026-10-01T00:01:00Z',
    },
    {
      id: 'ref-9',
      kind: 'referenceImage',
      label: '#9',
      status: 'succeeded',
      progress: 100,
      route: '/visual-settings?project_id=2&reference_task_id=9',
      projectId: 2,
      jobId: 503,
      updatedAt: '2026-10-01T00:02:00Z',
    },
  ])
  const selectedProjectId = vue.ref(1)
  const projects = vue.ref([{ id: 1, title: '甲' }, { id: 2, title: '乙' }])

  const comp = compileSfcSetup('components/jobs/JobActivityDrawer.vue', {
    '@element-plus/icons-vue': {},
    'element-plus': {
      ElMessage: {
        info: (msg) => messages.push({ type: 'info', msg }),
        error: (msg) => messages.push({ type: 'error', msg }),
      },
    },
    'vue-i18n': {
      useI18n: () => ({
        locale: vue.ref('zh'),
        t: (k) => (k === 'backendErrors.llm.timeout' ? '模型请求超时' : k),
      }),
    },
    'vue-router': { useRouter: () => ({ push: async () => {} }) },
    '@/api/errors': { apiErrorMessage: (err, _t, fallback) => err?.code || fallback },
    '@/components/jobs/JobProgressBar.vue': {},
    '@/components/jobs/JobStatusBadge.vue': {},
    '@/components/jobs/jobUi': jobUi,
    '@/stores/activityCenter': {
      useActivityCenterStore: () => ({
        get activities() {
          return activities.value
        },
        refreshing: false,
        refreshActivities: async () => {
          refreshCalls += 1
        },
        clearFinished: (projectId) => {
          clearFinishedCalls.push(projectId)
        },
      }),
    },
    '@/stores/jobs': {
      useJobsStore: () => ({
        getJobRecord: (id) => jobRecords[id] ?? null,
        suspend: (id) => suspendOutcome(id),
        refreshJob: async (id) => {
          refreshedJobs.push(id)
          return null
        },
      }),
    },
    '@/stores/projectContext': {
      useProjectContextStore: () => ({ projects, selectedProjectId }),
    },
    '@/utils/datetime': { formatLocalDateTime: () => '2026-10-01 00:00:00' },
    '@/utils/workspaceActivity': workspaceActivity,
  })

  const props = vue.reactive({ modelValue: false })
  const scope = vue.effectScope()
  const state = scope.run(() => comp.setup(props, { emit: () => {}, expose() {} }))
  try {
    props.modelValue = true
    await flush()
    assert.equal(refreshCalls, 1)
    assert.equal(state.resolveLane(activities.value[0]), 'render')
    assert.equal(state.canSuspend(activities.value[0]), true)

    await state.handleSuspend(activities.value[0])
    assert.deepEqual(suspended, [501])
    assert.equal(messages[0].msg, 'jobs.messages.suspendRequested')

    // 已经 cancel_requested 后不可重复触发暂停
    jobRecords[501].job.cancel_requested = true
    await state.handleSuspend(activities.value[0])
    assert.deepEqual(suspended, [501])

    // 暂停接口报错时展示错误并补拉该 Job 快照
    jobRecords[501].job.cancel_requested = false
    suspendOutcome = async () => {
      throw { code: 'job.state_invalid' }
    }
    await state.handleSuspend(activities.value[0])
    assert.deepEqual(refreshedJobs, [501])
    assert.equal(messages[messages.length - 1].type, 'error')

    // 失败任务显示本地化错误码译文，空时间安全降级为 '-'
    assert.equal(state.failureMessage(activities.value[1]), '模型请求超时')
    assert.equal(state.failureMessage(activities.value[0]), null)
    assert.equal(state.formatUpdatedAt(''), '-')

    // 当前项目筛选下，仅当当前项目存在已完成任务时才显示清除按钮，且清理按当前范围传参
    assert.equal(state.hasCompleted.value, true)
    state.handleClearFinished()
    assert.deepEqual(clearFinishedCalls, [null])

    state.scopeFilter.value = 'current'
    assert.equal(state.hasCompleted.value, false)
    activities.value = [
      ...activities.value,
      {
        id: 'ref-10',
        kind: 'referenceImage',
        label: '#10',
        status: 'succeeded',
        progress: 100,
        route: '/visual-settings?project_id=1&reference_task_id=10',
        projectId: 1,
        jobId: 504,
        updatedAt: '2026-10-01T00:03:00Z',
      },
    ]
    assert.equal(state.hasCompleted.value, true)
    state.handleClearFinished()
    assert.deepEqual(clearFinishedCalls, [null, 1])

    // 清空选中项目时，当前项目筛选自动回退为全部项目
    selectedProjectId.value = null
    await flush()
    assert.equal(state.scopeFilter.value, 'all')
  } finally {
    scope.stop()
  }

  // 确认组件源码中已彻底移除 setInterval 轮询
  const drawerSource = fs.readFileSync(path.join(SRC_ROOT, 'components/jobs/JobActivityDrawer.vue'), 'utf8')
  const topBarSource = fs.readFileSync(path.join(SRC_ROOT, 'components/layout/TopBar.vue'), 'utf8')
  assert.doesNotMatch(drawerSource, /\bsetInterval\b/)
  assert.doesNotMatch(topBarSource, /\bsetInterval\b/)
})

test('ProjectManagerDialog 创建、重命名与删除项目正确清理 projectContext 脚本记忆', async () => {
  const created = []
  const updated = []
  const deleted = []
  const clearedProjectIds = []
  const clearedActivityProjectIds = []
  const errorMessages = []
  let refreshForceCalls = 0
  let failNextRefresh = false
  let confirmShouldResolve = true

  const projects = vue.ref([
    { id: 1, title: '旧标题', created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z' },
  ])
  const selectedProjectId = vue.ref(1)
  const loadingProjects = vue.ref(false)
  const emitted = []

  const comp = compileSfcSetup('components/layout/ProjectManagerDialog.vue', {
    '@element-plus/icons-vue': {},
    'element-plus': {
      ElMessage: {
        success: () => {},
        error: (msg) => errorMessages.push(msg),
      },
      ElMessageBox: {
        confirm: () => (confirmShouldResolve ? Promise.resolve() : Promise.reject('cancel')),
      },
    },
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (k) => k }) },
    '@/api/errors': { apiErrorMessage: (_e, _t, fallback) => fallback },
    '@/api/projects': {
      createProject: async ({ title }) => {
        const p = { id: 2, title, created_at: '2026-10-02T00:00:00Z', updated_at: '2026-10-02T00:00:00Z' }
        created.push(p)
        projects.value = [...projects.value, p]
        return p
      },
      updateProject: async (id, { title }) => {
        updated.push({ id, title })
        return { id, title, created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-02T00:00:00Z' }
      },
      deleteProject: async (id) => {
        deleted.push(id)
      },
    },
    '@/stores/activityCenter': {
      useActivityCenterStore: () => ({
        removeProjectActivities: (id) => clearedActivityProjectIds.push(id),
      }),
    },
    '@/stores/projectContext': {
      useProjectContextStore: () => ({
        projects,
        selectedProjectId,
        loadingProjects,
        refreshProjects: async (opts = {}) => {
          if (opts.force) refreshForceCalls += 1
          if (failNextRefresh) {
            failNextRefresh = false
            throw new Error('network')
          }
        },
        clearLastScriptId: (id) => clearedProjectIds.push(id),
      }),
    },
    '@/utils/datetime': { formatLocalDateTime: () => '2026-10-01 00:00:00' },
  })

  const props = vue.reactive({ modelValue: true })
  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (event, payload) => emitted.push([event, payload]),
      expose() {},
    }),
  )
  try {
    state.newProjectTitle.value = '  新漫画  '
    await state.handleCreate()
    assert.equal(created.length, 1)
    assert.equal(created[0].title, '新漫画')
    assert.equal(refreshForceCalls, 1)
    assert.ok(emitted.some(([ev, payload]) => ev === 'created' && payload.id === 2))

    // 同名重命名不发请求
    state.startRename(projects.value[0])
    await state.saveRename(projects.value[0])
    assert.equal(updated.length, 0)

    // 修改名称后保存并刷新
    state.startRename(projects.value[0])
    state.editingTitle.value = '改名后'
    await state.saveRename(projects.value[0])
    assert.deepEqual(updated, [{ id: 1, title: '改名后' }])
    assert.equal(refreshForceCalls, 2)

    // 取消删除不调用接口
    confirmShouldResolve = false
    await state.confirmDelete(projects.value[0])
    assert.deepEqual(deleted, [])

    // 确认删除后即使后续 refreshProjects 暂时失败，也不应误报删除失败或漏发 deleted 事件
    confirmShouldResolve = true
    failNextRefresh = true
    await state.confirmDelete(projects.value[0])
    assert.deepEqual(deleted, [1])
    assert.deepEqual(clearedProjectIds, [1])
    assert.deepEqual(clearedActivityProjectIds, [1])
    assert.ok(emitted.some(([ev, payload]) => ev === 'deleted' && payload === 1))
    assert.deepEqual(errorMessages, ['projects.loadError'])
    assert.equal(state.formatUpdatedAt(''), '-')
  } finally {
    scope.stop()
  }
})

test('TopBar 删除非当前项目保留原路由参数，删除当前项目才切换，胶囊按活跃态汇总文案', async () => {
  const loader = createSrcLoader()
  const jobUi = loader.load('components/jobs/jobUi.ts')
  const shellNavigation = loader.load('components/layout/shellNavigation.ts')
  const workspaceActivity = loader.load('utils/workspaceActivity.ts')

  const route = vue.reactive({
    path: '/image-generation',
    query: { project_id: '1', script_id: '11', batch_id: '401', tab: 'results' },
  })
  const replacements = []
  const router = {
    replace: async (next) => {
      replacements.push(next)
      route.query = { ...next.query }
    },
    push: async () => {},
  }
  const selectedProjectId = vue.ref(1)
  const projects = vue.ref([{ id: 1, title: '甲' }, { id: 2, title: '乙' }])
  const loadingProjects = vue.ref(false)
  const activities = vue.ref([])

  const comp = compileSfcSetup('components/layout/TopBar.vue', {
    '@element-plus/icons-vue': {},
    'element-plus': {
      ElMessage: { error: () => {}, success: () => {} },
      ElMessageBox: { confirm: async () => {} },
    },
    'vue-i18n': {
      useI18n: () => ({
        locale: vue.ref('zh'),
        t: (k, params) => (params ? `${k}:${JSON.stringify(params)}` : k),
      }),
    },
    'vue-router': { useRoute: () => route, useRouter: () => router },
    '@/api/projects': {
      createProject: async ({ title }) => ({ id: 3, title }),
      updateProject: async (id, { title }) => ({ id, title }),
      deleteProject: async () => undefined,
    },
    '@/components/jobs/JobActivityDrawer.vue': {},
    '@/components/jobs/jobUi': jobUi,
    '@/components/layout/shellNavigation': shellNavigation,
    '@/i18n': { setLocale: () => {} },
    '@/stores/activityCenter': {
      useActivityCenterStore: () => ({
        get activities() {
          return activities.value
        },
        refreshActivities: async () => {},
      }),
    },
    '@/stores/jobs': { useJobsStore: () => ({ fetchActiveJobs: async () => [] }) },
    '@/stores/projectContext': {
      useProjectContextStore: () => ({
        projects,
        selectedProjectId,
        loadingProjects,
        refreshProjects: async () => {},
        clearLastScriptId: () => {},
        getLastScriptId: (id) => (id === 2 ? 22 : 11),
      }),
    },
    '@/utils/workspaceActivity': workspaceActivity,
  })

  const scope = vue.effectScope()
  const state = scope.run(() => comp.setup({ title: '漫画出图' }, { emit: () => {}, expose() {} }))
  try {
    assert.equal(state.jobPillLabel.value, 'shell.tasksIdle')

    activities.value = [
      { id: '1', kind: 'scriptWrite', label: '#1', status: 'running', progress: 10, route: '/scripts', projectId: 1, updatedAt: '' },
    ]
    assert.equal(state.jobPillLabel.value, 'shell.tasksRunning:{"count":1}')

    activities.value = [
      ...activities.value,
      { id: '2', kind: 'imageSpec', label: '#2', status: 'pending', progress: null, route: '/image-specs', projectId: 1, updatedAt: '' },
    ]
    assert.equal(state.jobPillLabel.value, 'shell.tasksActive:{"count":2}')

    // 删除非当前项目 2：保留当前项目 1 的 batch_id=401，不触发 router.replace
    await state.handleProjectDeleted(2)
    assert.equal(replacements.length, 0)
    assert.equal(route.query.batch_id, '401')

    // 删除当前项目 1（store 已切到 2）：触发切换并恢复项目 2 记住的 script_id=22
    selectedProjectId.value = 2
    await state.handleProjectDeleted(1)
    assert.equal(replacements.length, 1)
    assert.deepEqual(replacements[0].query, { tab: 'results', project_id: '2', script_id: '22' })

    // 切到系统设置路由时识别为全局作用域（隐藏项目下拉框）
    assert.equal(state.isSettingsRoute.value, false)
    route.path = '/settings'
    assert.equal(state.isSettingsRoute.value, true)
  } finally {
    scope.stop()
  }
})

test('AppShell 同步 html lang 并在脚本下游页记录 script_id', async () => {
  const loader = createSrcLoader()
  const shellNavigation = loader.load('components/layout/shellNavigation.ts')
  const workspaceActivity = loader.load('utils/workspaceActivity.ts')

  const originalDocument = global.document
  const fakeDoc = { documentElement: { lang: '' } }
  global.document = fakeDoc

  const locale = vue.ref('zh')
  const route = vue.reactive({
    path: '/scripts',
    fullPath: '/scripts?project_id=1&script_id=15',
    query: { project_id: '1', script_id: '15' },
    meta: { titleKey: 'routeTitles.scripts' },
  })
  const selectedProjectId = vue.ref(1)
  const recorded = []

  const comp = compileSfcSetup('components/layout/AppShell.vue', {
    'vue-i18n': { useI18n: () => ({ locale, t: (k) => k }) },
    'vue-router': {
      useRoute: () => route,
      useRouter: () => ({
        beforeEach: () => () => {},
        afterEach: () => () => {},
        onError: () => () => {},
      }),
    },
    '@/components/layout/SidebarNav.vue': {},
    '@/components/layout/TopBar.vue': {},
    '@/components/layout/DrawingPicker.vue': {},
    '@/components/layout/shellNavigation': shellNavigation,
    '@/stores/projectContext': {
      useProjectContextStore: () => ({
        selectedProjectId,
        setLastScriptId: (p, s) => recorded.push([p, s]),
      }),
    },
    '@/utils/workspaceActivity': workspaceActivity,
  })

  const scope = vue.effectScope()
  try {
    scope.run(() => comp.setup({}, { expose() {} }))
    assert.equal(fakeDoc.documentElement.lang, 'zh-CN')
    assert.deepEqual(recorded, [[1, 15]])

    locale.value = 'en'
    await flush()
    assert.equal(fakeDoc.documentElement.lang, 'en')

    // 未指定剧本时保留原记忆
    route.query = { project_id: '1', drawing_version_id: '8' }
    await flush()
    assert.deepEqual(recorded, [[1, 15]])

    // 缺少显式 project_id 时切换 selectedProjectId 不得将旧剧本串写到新项目
    route.query = { script_id: '77' }
    selectedProjectId.value = 2
    await flush()
    assert.deepEqual(recorded, [[1, 15]])

    // 正常访问下游页更新记忆
    route.path = '/image-specs'
    route.query = { project_id: '1', script_id: '18' }
    await flush()
    assert.deepEqual(recorded, [[1, 15], [1, 18]])
  } finally {
    scope.stop()
    if (originalDocument === undefined) delete global.document
    else global.document = originalDocument
  }
})

test('AppShell 懒加载路由顶栏进度条仅在跨路径慢切换（>120ms）显示并在卸载时清理钩子', () => {
  const loader = createSrcLoader()
  const shellNavigation = loader.load('components/layout/shellNavigation.ts')
  const workspaceActivity = loader.load('utils/workspaceActivity.ts')

  const originalSetTimeout = globalThis.setTimeout
  const originalClearTimeout = globalThis.clearTimeout
  let now = 0
  let nextTimerId = 1
  const timers = new Map()
  const advanceTime = (ms) => {
    now += ms
    while (true) {
      let dueEntry = null
      for (const entry of timers.values()) {
        if (entry.dueAt <= now && (dueEntry === null || entry.dueAt < dueEntry.dueAt)) {
          dueEntry = entry
        }
      }
      if (!dueEntry) break
      timers.delete(dueEntry.id)
      dueEntry.fn()
    }
  }
  globalThis.setTimeout = (fn, delay = 0) => {
    const id = nextTimerId++
    timers.set(id, { id, fn, dueAt: now + Number(delay) })
    return id
  }
  globalThis.clearTimeout = (id) => {
    timers.delete(id)
  }

  let beforeEachHook = null
  let afterEachHook = null
  let onErrorHook = null
  let unregisteredCount = 0

  const route = vue.reactive({
    path: '/outline',
    fullPath: '/outline?project_id=1',
    query: { project_id: '1' },
    meta: { titleKey: 'routeTitles.outline' },
  })

  const comp = compileSfcSetup('components/layout/AppShell.vue', {
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (k) => k }) },
    'vue-router': {
      useRoute: () => route,
      useRouter: () => ({
        beforeEach: (fn) => {
          beforeEachHook = fn
          return () => {
            unregisteredCount += 1
          }
        },
        afterEach: (fn) => {
          afterEachHook = fn
          return () => {
            unregisteredCount += 1
          }
        },
        onError: (fn) => {
          onErrorHook = fn
          return () => {
            unregisteredCount += 1
          }
        },
      }),
    },
    '@/components/layout/SidebarNav.vue': {},
    '@/components/layout/TopBar.vue': {},
    '@/components/layout/DrawingPicker.vue': {},
    '@/components/layout/shellNavigation': shellNavigation,
    '@/stores/projectContext': {
      useProjectContextStore: () => ({
        selectedProjectId: vue.ref(1),
        setLastScriptId: () => {},
      }),
    },
    '@/utils/workspaceActivity': workspaceActivity,
  })

  const scope = vue.effectScope()
  try {
    const state = scope.run(() => comp.setup({}, { expose() {} }))
    assert.equal(state.routeBarVisible.value, false)

    // 同路径仅改 query（切项目/切页签）：永不触发顶栏进度条
    beforeEachHook(
      { path: '/outline', matched: [{}] },
      { path: '/outline', matched: [{}] },
    )
    advanceTime(500)
    assert.equal(state.routeBarVisible.value, false)
    afterEachHook()

    // 首次进入（from.matched 为空）：不触发顶栏进度条
    beforeEachHook(
      { path: '/outline', matched: [{}] },
      { path: '/', matched: [] },
    )
    advanceTime(500)
    assert.equal(state.routeBarVisible.value, false)
    afterEachHook()

    // 快切（<120ms）：不闪现进度条
    beforeEachHook(
      { path: '/scripts', matched: [{}] },
      { path: '/outline', matched: [{}] },
    )
    advanceTime(80)
    assert.equal(state.routeBarVisible.value, false)
    afterEachHook()
    advanceTime(500)
    assert.equal(state.routeBarVisible.value, false)

    // 慢切（>120ms）：显示进度条、推进并在导航完成后收尾隐藏
    beforeEachHook(
      { path: '/visual-settings', matched: [{}] },
      { path: '/scripts', matched: [{}] },
    )
    advanceTime(120)
    assert.equal(state.routeBarVisible.value, true)
    assert.equal(state.routeBarScale.value, 0.32)
    advanceTime(240)
    assert.equal(state.routeBarScale.value, 0.82)
    afterEachHook()
    assert.equal(state.routeBarScale.value, 1)
    assert.equal(state.routeBarFinishing.value, true)
    advanceTime(180)
    assert.equal(state.routeBarVisible.value, false)
    assert.equal(state.routeBarFinishing.value, false)
    assert.equal(state.routeBarScale.value, 0)

    // 懒加载异常（onError）：同样安全收尾
    beforeEachHook(
      { path: '/image-generation', matched: [{}] },
      { path: '/visual-settings', matched: [{}] },
    )
    advanceTime(130)
    assert.equal(state.routeBarVisible.value, true)
    onErrorHook(new Error('chunk failed'))
    assert.equal(state.routeBarFinishing.value, true)
    advanceTime(180)
    assert.equal(state.routeBarVisible.value, false)
  } finally {
    scope.stop()
    globalThis.setTimeout = originalSetTimeout
    globalThis.clearTimeout = originalClearTimeout
  }

  assert.equal(unregisteredCount, 3)
  assert.equal(timers.size, 0)
})

test('activityCenter.clearFinished 按项目范围只清理目标项目已完成任务，传 null 时清理全部', () => {
  const storage = makeStorage()
  const jobsRecords = vue.ref({
    10: {
      job: {
        id: 10,
        kind: 'reference_generation',
        lane: 'render',
        project_id: 1,
        target_type: 'reference_generation_task',
        target_id: 100,
        status: 'succeeded',
        cancel_requested: false,
        error_code: null,
        error_params: {},
        attempt: 1,
        started_at: '2026-10-01T00:00:00Z',
        finished_at: '2026-10-01T00:01:00Z',
        created_at: '2026-10-01T00:00:00Z',
        updated_at: '2026-10-01T00:01:00Z',
      },
      events: [],
      lastSeq: 1,
      lastProgress: null,
      connectionState: 'closed',
      streamError: null,
      doneReceived: true,
    },
    20: {
      job: {
        id: 20,
        kind: 'reference_generation',
        lane: 'render',
        project_id: 2,
        target_type: 'reference_generation_task',
        target_id: 200,
        status: 'succeeded',
        cancel_requested: false,
        error_code: null,
        error_params: {},
        attempt: 1,
        started_at: '2026-10-01T00:00:00Z',
        finished_at: '2026-10-01T00:02:00Z',
        created_at: '2026-10-01T00:00:00Z',
        updated_at: '2026-10-01T00:02:00Z',
      },
      events: [],
      lastSeq: 1,
      lastProgress: null,
      connectionState: 'closed',
      streamError: null,
      doneReceived: true,
    },
  })
  const loader = createSrcLoader(
    {
      '@/api/scripts': {},
      '@/api/references': {},
      '@/api/imageGeneration': {},
      '@/api/imageSpecs': {},
      '@/api/consistencyEvaluation': {},
      '@/stores/jobs': {
        useJobsStore: () => ({
          records: jobsRecords,
          fetchActiveJobs: async () => [],
          getJobRecord: (id) => jobsRecords.value[id] ?? null,
          refreshJob: async () => null,
        }),
      },
    },
    { localStorage: storage.api },
  )
  const store = loader.load('stores/activityCenter.ts').useActivityCenterStore()
  assert.equal(store.activities.value.length, 2)

  // 只清理项目 1 的已完成任务，保留项目 2
  store.clearFinished(1)
  assert.deepEqual(
    store.activities.value.map((item) => item.projectId),
    [2],
  )

  // 不传参时清理剩余全部已完成任务
  store.clearFinished()
  assert.equal(store.activities.value.length, 0)
})

test('Phase 1 外壳与视觉红线结构自检：无 KeepAlive、无 legacy CSS 变量、无系统 Emoji、整轨渐变进度条', () => {
  const appShellSource = fs.readFileSync(path.join(SRC_ROOT, 'components/layout/AppShell.vue'), 'utf8')
  const sidebarSource = fs.readFileSync(path.join(SRC_ROOT, 'components/layout/SidebarNav.vue'), 'utf8')
  const topBarSource = fs.readFileSync(path.join(SRC_ROOT, 'components/layout/TopBar.vue'), 'utf8')
  const progressSource = fs.readFileSync(path.join(SRC_ROOT, 'components/jobs/JobProgressBar.vue'), 'utf8')
  const mainSource = fs.readFileSync(path.join(SRC_ROOT, 'main.ts'), 'utf8')

  // AppShell 无 KeepAlive，有 skip-link，同步 html lang，移动端抽屉仅在 isMobile 挂载，切页过渡按 route.path 建 key
  assert.doesNotMatch(appShellSource, /<KeepAlive/i)
  assert.match(appShellSource, /class="skip-link"/)
  assert.match(appShellSource, /document\.documentElement\.lang/)
  assert.match(appShellSource, /<el-drawer[\s\S]*?v-if="isMobile"/)
  assert.match(appShellSource, /<Transition\s+name="workspace-route"\s+mode="out-in"/)
  assert.match(appShellSource, /:key="currentRoute\.path \+ drawingKey"/)
  assert.match(appShellSource, /app-shell__route-bar/)

  // element-overrides.css 不破坏全屏对话窗且仅对左右抽屉设置 100dvh
  const overridesSource = fs.readFileSync(path.join(SRC_ROOT, 'assets/styles/element-overrides.css'), 'utf8')
  assert.match(overridesSource, /\.el-dialog:not\(\.is-fullscreen\)/)
  assert.match(overridesSource, /\.el-drawer\.ltr,\s*\.el-drawer\.rtl/)

  // SidebarNav 使用 RouterLink 而非 el-menu，覆盖 01-05 与 settings，并包含滑移指示条
  assert.doesNotMatch(sidebarSource, /<el-menu/i)
  assert.match(sidebarSource, /<RouterLink/)
  assert.match(sidebarSource, /\/settings/)
  assert.match(sidebarSource, /sidebar-nav__active-indicator/)

  // TopBar 承载唯一 h1，带轻淡切换过渡，移除 local 标签与重复设置按钮，空列表不重复渲染管理项目按钮
  assert.match(topBarSource, /<Transition\s+name="topbar-title"\s+mode="out-in"/)
  assert.match(topBarSource, /<h1\b/)
  assert.doesNotMatch(topBarSource, /app\.env/)
  assert.doesNotMatch(topBarSource, /router\.push\('\/settings'\)/)
  assert.equal((topBarSource.match(/openCreateProjectDialog/g) ?? []).length, 2)

  // JobProgressBar 使用整轨定锚 clip-path 与 ARIA progressbar
  assert.match(progressSource, /role="progressbar"/)
  assert.match(progressSource, /aria-valuenow/)
  assert.match(progressSource, /clip-path:\s*inset\(0 calc\(100% - var\(--progress, 0%\)\) 0 0 round 9999px\)/)

  // 三层样式按序引入且已移除 global.css 与 workspace.css 全局覆盖表
  assert.equal(fs.existsSync(path.join(SRC_ROOT, 'assets/styles/global.css')), false)
  assert.equal(fs.existsSync(path.join(SRC_ROOT, 'assets/styles/workspace.css')), false)
  assert.equal(mainSource.includes('workspace.css'), false)
  const tokensIdx = mainSource.indexOf('@/assets/styles/tokens.css')
  const overridesIdx = mainSource.indexOf('@/assets/styles/element-overrides.css')
  const surfacesIdx = mainSource.indexOf('@/assets/styles/surfaces.css')
  assert.ok(tokensIdx > 0 && overridesIdx > tokensIdx && surfacesIdx > overridesIdx)

  // 扫描全量 frontend/src：零历史重复变量、零系统 Emoji
  const legacyVarRe =
    /--(app-bg|app-bg-deep|panel-bg|panel-border|panel-shadow|text-strong|text-regular|text-soft|text-secondary|text-main|brand|brand-cyan|brand-violet|success|color-bg|color-border|color-muted|color-primary|shadow-soft)\b/
  const emojiRe = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u

  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name)
      if (entry.isDirectory()) {
        walk(full)
      } else if (/\.(vue|ts|css)$/.test(entry.name)) {
        const content = fs.readFileSync(full, 'utf8')
        assert.equal(
          legacyVarRe.test(content),
          false,
          `Found legacy CSS variable in ${path.relative(SRC_ROOT, full)}`,
        )
        assert.equal(
          emojiRe.test(content),
          false,
          `Found system emoji in ${path.relative(SRC_ROOT, full)}`,
        )
      }
    }
  }
  walk(SRC_ROOT)
})
