const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const Module = require('node:module')
const test = require('node:test')
const vue = require('vue')
const { parse, compileScript } = require('@vue/compiler-sfc')
const ts = require('typescript')
const { createSrcLoader, createFakeEventSource } = require('./helpers/ts-runtime.cjs')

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

// 编译实际组件脚本并注入真实 stores/jobs + useJob + runs/scriptGeneration，覆盖无 KeepAlive 卸载重挂载与 SSE 交错。
const harness = (options = {}) => {
  const { FakeEventSource, instances: eventSources } = createFakeEventSource()
  const originalEventSource = global.EventSource
  global.EventSource = FakeEventSource
  const local = new Map()
  global.localStorage = { getItem: (key) => local.get(key) ?? null, setItem: (key, value) => local.set(key, value) }

  const route = vue.reactive({
    path: '/scripts',
    query: { project_id: '1', script_task_id: '11', ...options.query },
  })
  const selectedProjectId = vue.ref(1)
  const projects = vue.ref([{ id: 1, title: '甲' }, { id: 2, title: '乙' }])
  const loadingProjects = vue.ref(false)
  const activities = new Map()
  const replacements = []
  const suspendedJobs = []
  const continued = []
  const generated = []
  const reviewed = []
  const cleared = []
  const saved = []
  const notifications = []

  const tasks = [
    { id: 12, project_id: 1, outline_version_id: 102, status: 'succeeded', mode: 'batch', total_pages: 2, target_page_no: null, error_code: null, error_message: null },
    { id: 11, project_id: 1, outline_version_id: 101, status: 'succeeded', mode: 'batch', total_pages: 2, target_page_no: null, error_code: null, error_message: null },
    { id: 21, project_id: 2, outline_version_id: 201, status: 'succeeded', mode: 'batch', total_pages: 2, target_page_no: null, error_code: null, error_message: null },
    { id: 22, project_id: 2, outline_version_id: 201, status: 'succeeded', mode: 'batch', total_pages: 2, target_page_no: null, error_code: null, error_message: null },
  ].map((item) => ({ ...item, updated_at: '2026-10-01T00:00:00Z' }))

  const page = (taskId, id = taskId * 10, overrides = {}) => ({
    id,
    task_id: taskId,
    project_id: Math.floor(taskId / 10),
    section_id: taskId * 100,
    section_no: 1,
    scene_id: 71,
    scene_key: 'room',
    character_keys: [],
    page_no: 1,
    summary: '页面',
    characters: '林',
    clothing: '校服',
    scene: '教室',
    composition: '中景',
    character_action: '站立',
    dialogue: '无',
    status: 'script_ready',
    script_source: 'generated',
    script_review_status: 'passed',
    script_review_error: null,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:00Z',
    ...overrides,
  })

  const pagesByTask = new Map()
  const sectionsByTask = new Map()
  let pendingPages = null
  const confirm = { current: Promise.resolve() }
  const jobList = []
  let nextJobId = 9000
  let nextTaskId = 13

  const makeJob = (overrides = {}) => ({
    id: ++nextJobId,
    kind: 'script_generation',
    lane: 'llm',
    project_id: 1,
    target_type: 'script_generation_task',
    target_id: 11,
    status: 'running',
    cancel_requested: false,
    error_code: null,
    error_params: {},
    attempt: 1,
    started_at: '2026-10-01T00:00:00Z',
    finished_at: null,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:00Z',
    ...overrides,
  })

  const jobsApi = {
    isActiveJobStatus: (status) => status === 'queued' || status === 'running',
    isTerminalJobStatus: (status) => status === 'succeeded' || status === 'failed' || status === 'suspended',
    jobEventsUrl: (jobId, lastSeq) =>
      lastSeq > 0 ? `/api/jobs/${jobId}/events?last_event_id=${lastSeq}` : `/api/jobs/${jobId}/events`,
    listJobs: async (params = {}) =>
      jobList.filter(
        (item) =>
          (params.projectId == null || item.project_id === params.projectId) &&
          (!params.targetType || item.target_type === params.targetType) &&
          (params.targetId == null || item.target_id === params.targetId) &&
          (params.active === undefined ||
            (params.active
              ? ['queued', 'running'].includes(item.status)
              : !['queued', 'running'].includes(item.status))),
      ),
    getJob: async (jobId) => jobList.find((item) => item.id === jobId) ?? makeJob({ id: jobId }),
    suspendJob: async (jobId) => {
      suspendedJobs.push(jobId)
      const found = jobList.find((item) => item.id === jobId)
      if (found) {
        found.cancel_requested = true
        if (found.status === 'queued') {
          found.status = 'suspended'
        }
        return { ...found }
      }
      return makeJob({ id: jobId, cancel_requested: true })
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
  const scriptRunMod = srcLoader.load('runs/scriptGeneration.ts')
  const workspaceActivityMod = srcLoader.load('utils/workspaceActivity.ts')
  const scriptUiMod = srcLoader.load('components/scripts/scriptUi.ts')
  const outlineUiMod = srcLoader.load('components/outline/outlineUi.ts')
  const shellNavigationMod = srcLoader.load('components/layout/shellNavigation.ts')
  const jobsStore = jobsStoreMod.useJobsStore()

  const api = {
    listProjectScriptTasks: async (projectId, opts = {}) =>
      tasks.filter(
        (item) =>
          item.project_id === projectId &&
          (!opts.outlineVersionId || item.outline_version_id === opts.outlineVersionId),
      ),
    listScriptTaskPages: async (taskId) => {
      if (pendingPages?.taskId === taskId) return pendingPages.promise
      return pagesByTask.has(taskId) ? [...pagesByTask.get(taskId)] : [page(taskId)]
    },
    listScriptTaskSections: async (taskId) => sectionsByTask.get(taskId) ?? [],
    listScriptTaskScenes: async () => [],
    listScriptTaskCharacters: async () => [],
    startBatchScriptGeneration: async (payload) => {
      generated.push(payload)
      const task = {
        id: nextTaskId++,
        project_id: payload.project_id,
        outline_version_id: payload.outline_version_id ?? null,
        status: 'pending',
        mode: 'batch',
        total_pages: payload.total_pages,
        target_page_no: null,
        user_requirement: payload.user_requirement ?? null,
        section_plan: null,
        error_code: null,
        error_message: null,
        created_at: '2026-10-01T00:00:00Z',
        updated_at: '2026-10-01T00:00:00Z',
      }
      tasks.unshift(task)
      pagesByTask.set(task.id, [])
      const job = makeJob({
        kind: 'script_generation',
        project_id: task.project_id,
        target_id: task.id,
        status: 'running',
      })
      jobList.push(job)
      return { job: { ...job }, task: { ...task } }
    },
    continueScriptGeneration: async (id, payload) => {
      continued.push({ id, payload })
      const task = tasks.find((item) => item.id === id)
      if (task) task.status = 'pending'
      const job = makeJob({
        kind: 'script_generation',
        project_id: task?.project_id ?? 1,
        target_id: id,
        status: 'running',
      })
      jobList.push(job)
      return { job: { ...job }, task: { ...task } }
    },
    reviewScriptPages: async (id, payload) => {
      reviewed.push({ id, payload })
      const task = tasks.find((item) => item.id === id)
      const job = makeJob({
        kind: 'script_review',
        project_id: task?.project_id ?? 1,
        target_id: id,
        status: 'running',
      })
      jobList.push(job)
      return { job: { ...job }, task: { ...task } }
    },
    clearPageScript: async (projectId, pageNo, taskId) => {
      cleared.push({ projectId, pageNo, taskId })
      return page(taskId, taskId * 10, { summary: null, script_source: 'generated' })
    },
    updatePageScript: async (projectId, pageNo, payload) => {
      saved.push({ projectId, pageNo, payload })
      return {
        ...page(payload.task_id),
        ...payload,
        page_no: pageNo,
        script_source: 'manual',
        script_review_status: 'unreviewed',
      }
    },
    createPageScript: async (projectId, payload) => {
      saved.push({ projectId, pageNo: payload.page_no, payload })
      return {
        ...page(payload.task_id, payload.task_id * 10 + payload.page_no),
        ...payload,
        script_source: 'manual',
        script_review_status: 'unreviewed',
      }
    },
    deleteAllProjectPages: async () => [],
    deleteScriptTaskSections: async () => undefined,
  }

  const router = {
    replace: async (next) => { replacements.push(next); route.query = { ...next.query } },
    push: async (next) => { route.path = next.path; route.query = { ...next.query } },
  }

  const mountComponent = () => {
    const lifecycle = {}
    const stubs = {
      vue: {
        ...vue,
        onMounted: (fn) => { lifecycle.mounted = fn },
        onBeforeUnmount: (fn) => { lifecycle.beforeUnmount = fn },
      },
      pinia: { storeToRefs: (store) => store },
      'vue-router': { useRoute: () => route, useRouter: () => router },
      '@/components/workspace/InfoTip.vue': {},
      '@/components/jobs/JobInlineBanner.vue': {},
      '@/components/layout/ProjectManagerDialog.vue': {},
      '@/components/layout/shellNavigation': shellNavigationMod,
      '@/components/outline/outlineUi': outlineUiMod,
      '@/components/scripts/ScriptPageDetailDrawer.vue': {},
      '@/components/scripts/ScriptPageEditorDrawer.vue': {},
      '@/components/scripts/ScriptProgressDrawer.vue': {},
      '@/components/scripts/ScriptRunConfigDrawer.vue': {},
      '@/components/scripts/scriptUi': scriptUiMod,
      '@/components/workspace/EmptyGuidance.vue': {},
      '@/components/workspace/OutputLanguageSelect.vue': {},
      '@/components/workspace/PageFolioBadge.vue': {},
      '@/components/workspace/StageStatusStrip.vue': {},
      '@/components/workspace/WorkspaceContextBar.vue': {},
      '@/api/imageSpecs': { listImageSpecs: async () => [] },
      '@/api/settings': {
        listLLMConfigs: async () => ({
          active_config_id: 1,
          items: [
            {
              id: 1,
              provider: 'deepseek',
              base_url: '',
              default_model: 'deepseek-chat',
              api_key_set: true,
              is_active: true,
            },
          ],
        }),
      },
      'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (key) => key }) },
      'element-plus': {
        ElMessage: {
          error: (msg) => notifications.push({ type: 'error', msg }),
          warning: (msg) => notifications.push({ type: 'warning', msg }),
          success: (msg) => notifications.push({ type: 'success', msg }),
          info: (msg) => notifications.push({ type: 'info', msg }),
        },
        ElMessageBox: { confirm: () => confirm.current },
      },
      '@element-plus/icons-vue': {},
      '@/api/projects': { listProjects: async () => projects.value },
      '@/api/outline': {
        resolveOutlineSession: async (id) => ({
          outline_versions: (id === 1 ? [102, 101] : [id * 100 + 1]).map((version_id) => ({
            version_id,
            confirmed_at: 'yes',
            status: 'ready',
          })),
        }),
      },
      '@/api/errors': {
        ApiError: class extends Error {
          constructor(message, opts = {}) {
            super(message)
            this.code = opts.code
            this.status = opts.status
            this.payload = opts.payload
          }
        },
        apiErrorMessage: (error, _t, fallback) => error?.code || fallback,
      },
      '@/api/jobs': jobsApi,
      '@/api/scripts': api,
      '@/composables/useJob': useJobMod,
      '@/runs/scriptGeneration': scriptRunMod,
      '@/utils/datetime': { formatLocalDateTime: () => '', formatLocalNowTime: () => '' },
      '@/utils/workspaceActivity': workspaceActivityMod,
      '@/stores/projectContext': {
        useProjectContextStore: () => ({
          selectedProjectId,
          projects,
          loadingProjects,
          refreshProjects: async () => {},
        }),
      },
      '@/stores/activityCenter': {
        useActivityCenterStore: () => ({ upsertActivity: (activity) => activities.set(activity.id, activity) }),
      },
      '@/stores/jobs': jobsStoreMod,
    }
    const runtime = new Module(sourcePath, module)
    runtime.filename = sourcePath
    runtime.paths = module.paths
    runtime.require = (id) => (Object.hasOwn(stubs, id) ? stubs[id] : require(id))
    runtime._compile(compiled, sourcePath)
    const scope = vue.effectScope()
    const state = scope.run(() => runtime.exports.default.setup({}, { expose() {} }))
    return {
      state,
      lifecycle,
      unmount: () => {
        lifecycle.beforeUnmount?.()
        scope.stop()
      },
    }
  }

  let current = mountComponent()
  const flush = async () => {
    for (let i = 0; i < 8; i++) {
      await vue.nextTick()
      await new Promise(setImmediate)
    }
  }
  const latestSourceForJob = (jobId) =>
    [...eventSources].reverse().find((es) => es.url.includes(`/api/jobs/${jobId}/events`))

  return {
    get state() { return current.state },
    get lifecycle() { return current.lifecycle },
    route,
    selectedProjectId,
    projects,
    tasks,
    pagesByTask,
    sectionsByTask,
    jobList,
    jobsStore,
    activities,
    suspendedJobs,
    continued,
    generated,
    reviewed,
    replacements,
    confirm,
    cleared,
    saved,
    notifications,
    eventSources,
    latestSourceForJob,
    makeJob,
    api,
    page,
    holdPages(taskId) {
      pendingPages = { taskId, ...deferred() }
      return pendingPages
    },
    remount() {
      current.unmount()
      current = mountComponent()
      return current
    },
    flush,
    close() {
      current.unmount()
      jobsStore.reset?.()
      global.EventSource = originalEventSource
    },
  }
}

test('已完成批次可打开新任务配置，旧页面慢响应不回填，新提交使用当前大纲且保留历史批次', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()
    assert.equal(h.state.currentTask.value.id, 11)
    assert.equal(h.state.configurationExpanded.value, false)

    const oldRead = h.holdPages(11)
    const loading = h.state.loadPages()
    h.state.startNewScriptTask()
    await h.flush()
    assert.equal(h.state.currentTask.value, null)
    assert.equal(h.state.configurationExpanded.value, true)
    assert.equal(h.state.selectedOutlineVersionId.value, 101)
    assert.equal(h.route.query.script_task_id, undefined)
    assert.equal(h.state.pages.value.length, 0)
    assert.equal(h.generated.length, 0)
    oldRead.resolve([h.page(11, 999)])
    await loading
    assert.equal(h.state.pages.value.length, 0)

    h.state.totalPages.value = 5
    h.state.userRequirement.value = '  合成要求  '
    await h.state.generateBatch()
    await h.flush()
    assert.deepEqual(
      { ...h.generated[0] },
      { project_id: 1, outline_version_id: 101, total_pages: 5, user_requirement: '合成要求' },
    )
    assert.equal(h.state.selectedTaskId.value, 13)
    // 运行中禁止打开新任务配置，也禁止人工编辑
    assert.equal(h.state.canEditScripts.value, false)
    h.state.startNewScriptTask()
    await h.flush()
    assert.equal(h.state.selectedTaskId.value, 13)

    const job = h.jobList[0]
    const es = h.latestSourceForJob(job.id)
    assert.ok(es)
    h.tasks.find((task) => task.id === 13).status = 'succeeded'
    job.status = 'succeeded'
    es.emitEvent('done', { ...job, status: 'succeeded' }, 2)
    await h.flush()
    assert.equal(h.tasks.find((task) => task.id === 11).status, 'succeeded')
    assert.ok(h.state.scriptTasks.value.some((task) => task.id === 11))
    assert.equal(h.state.canEditScripts.value, true)
  } finally {
    h.close()
  }
})

test('空任务列表和失效深链接仍可打开新任务配置，大纲未确认时不离开当前任务', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()
    h.state.outlineVersions.value.find((version) => version.version_id === 101).confirmed_at = null
    h.state.startNewScriptTask()
    await h.flush()
    assert.equal(h.state.selectedTaskId.value, 11)

    h.state.outlineVersions.value.find((version) => version.version_id === 101).confirmed_at = 'yes'
    h.tasks.length = 0
    await h.state.loadScriptTasks()
    await h.flush()
    assert.equal(h.state.unavailableTaskId.value, 11)
    h.state.startNewScriptTask()
    await h.flush()
    assert.equal(h.state.unavailableTaskId.value, null)
    assert.equal(h.route.query.script_task_id, undefined)
    assert.equal(h.state.canGenerate.value, true)
    assert.equal(h.state.configurationExpanded.value, true)
    assert.equal(h.generated.length, 0)
  } finally {
    h.close()
  }
})

test('脚本关联名称、详情和环境条件回填后一起保存为 manual，人物选择只包含当前分段', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()
    h.state.sections.value = [
      { id: 101, task_id: 11, section_no: 1, page_start: 1, page_end: 1 },
      { id: 102, task_id: 11, section_no: 2, page_start: 2, page_end: 2 },
    ]
    h.state.scenes.value = [
      { id: 71, scene_key: 'room', name: '储物间', time_of_day: 'night' },
      { id: 72, scene_key: 'library', name: '图书室' },
    ]
    h.state.visualCharacters.value = [
      {
        id: 51,
        section_id: 101,
        section_no: 1,
        character_key: 'lin',
        name: '林',
        outline_character: { appearance: '短发' },
        current_clothing: '校服',
      },
      { id: 52, section_id: 102, section_no: 2, character_key: 'chen', name: '陈' },
    ]
    const conditions = { time_of_day: '白天', weather: '晴', lighting: '窗外自然光', atmosphere: '安静' }
    const page = {
      ...h.page(11),
      section_id: 101,
      scene_id: 71,
      scene_name: '储物间',
      reference_subject_name: '教学楼储物间',
      character_bindings: [{ id: 51, name: '林', outline_character_id: 31, outfit_variant_id: 41 }],
      scene_conditions: conditions,
      characters: '林',
      clothing: '校服',
      scene: '原脚本文字',
      composition: '全景',
      character_action: '翻找',
      dialogue: '无',
    }
    h.state.pages.value = [page]
    assert.equal(h.state.pageSceneName(page), '教学楼储物间')
    assert.deepEqual(h.state.pageCharacterBindings(page).map((item) => item.name), ['林'])
    assert.equal(h.state.pageCharacterDetails(page)[0].current_clothing, '校服')

    h.state.openEditScript(page)
    await h.flush()
    assert.deepEqual({ ...h.state.scriptForm.scene_conditions }, conditions)
    assert.deepEqual([...h.state.scriptForm.character_ids], [51])
    assert.deepEqual(h.state.editorCharacters.value.map((item) => item.id), [51])
    h.state.scriptForm.scene_id = 72
    h.state.scriptForm.character_ids = []
    h.state.scriptForm.scene_conditions.time_of_day = '夜晚'
    await h.state.saveManualScript()
    assert.equal(h.saved[0].payload.scene_id, 72)
    assert.deepEqual(h.saved[0].payload.character_ids, [])
    assert.equal(h.saved[0].payload.scene_conditions.time_of_day, '夜晚')
    assert.equal(h.saved[0].payload.scene, '原脚本文字')
    assert.equal(h.state.pages.value[0].script_source, 'manual')
    assert.equal(h.state.pages.value[0].script_review_status, 'unreviewed')
  } finally {
    h.close()
  }
})

test('监督时间线显示 Jev/LLM 来源并翻译稳定结论文案，保留局部修改建议', () => {
  const h = harness()
  try {
    const jev = h.state.describePayload('review', {
      page_no: 1,
      review_source: 'jev',
      summary_code: 'script.review.jev_passed',
      summary: 'raw',
    })
    assert.ok(jev.includes('scripts.events.reviewJev'))
    assert.ok(jev.includes('scripts.events.jevPassed'))
    const structural = h.state.describePayload('review', {
      page_no: 1,
      review_source: 'structural',
      summary_code: 'script.review.semantic_disabled',
      summary: 'raw',
    })
    assert.ok(
      structural.includes('scripts.events.reviewStructural') &&
        structural.includes('scripts.events.semanticDisabled'),
    )
    assert.equal(jev.includes('raw'), false)
    const llm = h.state.describePayload('review', {
      page_no: 2,
      review_source: 'llm',
      revision_suggestions: ['保持眼镜已戴好'],
    })
    assert.ok(llm.includes('scripts.events.reviewLlm') && llm.includes('保持眼镜已戴好'))
    const uncertain = h.state.describePayload('review', {
      page_no: 2,
      review_source: 'llm',
      summary_code: 'script.review.llm_uncertain',
      summary: 'raw',
      revision_suggestions: [],
    })
    assert.ok(uncertain.includes('scripts.events.llmUncertain') && !uncertain.includes('raw'))
  } finally {
    h.close()
  }
})

test('无 KeepAlive 卸载重挂载后自动续接运行中 Job 并重放页面关联、条件与时间线', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()
    await h.state.generateBatch()
    await h.flush()
    const job = h.jobList[0]
    const es1 = h.latestSourceForJob(job.id)
    assert.ok(es1)
    const conditions = { time_of_day: '夜晚', weather: '雨', lighting: '室内灯光', atmosphere: '紧张' }
    const livePage = h.page(13, 130, {
      scene_name: '储物间',
      reference_subject_name: '教学楼储物间',
      character_bindings: [{ id: 51, name: '林', outline_character_id: 31, outfit_variant_id: 41 }],
      scene_conditions: conditions,
      script_review_status: 'passed',
    })
    es1.emitEvent(
      'progress',
      {
        kind: 'page',
        task_id: 13,
        project_id: 1,
        completed: 1,
        failed: 0,
        total: 2,
        action: 'created',
        page_no: 1,
        page: livePage,
      },
      1,
    )
    await h.flush()
    assert.equal(h.state.mergedPages.value.length, 1)

    // 模拟切到其他路由导致组件完全卸载（无 KeepAlive），再导航回 /scripts 重新挂载
    h.route.query = { project_id: '1', script_task_id: '13' }
    h.remount()
    await h.lifecycle.mounted()
    await h.flush()

    assert.equal(h.state.selectedTaskId.value, 13)
    assert.equal(h.state.selectedTaskHasActiveJob.value, true)
    assert.equal(h.state.canEditScripts.value, false)
    const replayed = h.state.mergedPages.value.find((p) => p.id === 130)
    assert.ok(replayed)
    assert.equal(h.state.pageSceneName(replayed), '教学楼储物间')
    assert.deepEqual({ ...h.state.pageConditions(replayed) }, conditions)
    assert.equal(h.state.pageCharacterBindings(replayed)[0].name, '林')
    assert.ok(h.state.progressEvents.value.length >= 1)

    // 重新挂载后继续接收后续事件直至完成
    const es2 = h.latestSourceForJob(job.id)
    assert.ok(es2)
    h.tasks.find((task) => task.id === 13).status = 'succeeded'
    h.pagesByTask.set(13, [livePage])
    job.status = 'succeeded'
    es2.emitEvent('done', { ...job, status: 'succeeded' }, 2)
    await h.flush()
    assert.equal(h.state.selectedTaskHasActiveJob.value, false)
    assert.equal(h.state.canEditScripts.value, true)
  } finally {
    h.close()
  }
})

test('切项目后运行中任务通过 otherActiveScriptJob 展示且不串写当前项目，暂停走统一 /api/jobs/{id}/suspend', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()
    await h.state.generateBatch()
    await h.flush()
    const job = h.jobList[0]
    assert.equal(h.state.selectedTaskId.value, 13)
    assert.equal(h.state.otherActiveScriptJob.value, null)

    // 切换到项目 2
    h.selectedProjectId.value = 2
    await h.flush()
    const project2TaskId = h.state.selectedTaskId.value
    assert.equal(project2TaskId, 21)
    assert.equal(h.state.otherActiveScriptJob.value?.id, job.id)
    assert.equal(h.state.otherActiveScriptJob.value?.target_id, 13)
    assert.ok(h.state.mergedPages.value.every((item) => item.project_id === 2))

    // 在横幅中暂停原任务，应调用 /api/jobs/{job.id}/suspend
    await h.state.suspendJob(h.state.otherActiveScriptJob.value)
    assert.deepEqual(h.suspendedJobs, [job.id])
  } finally {
    h.close()
  }
})

test('活跃复审 Job 同样锁定所有人工编辑入口，并支持暂停复审', async () => {
  const h = harness()
  try {
    h.pagesByTask.set(11, [h.page(11, 110, { script_review_status: 'unreviewed', script_source: 'manual' })])
    await h.lifecycle.mounted()
    await h.flush()
    assert.equal(h.state.canEditScripts.value, true)
    assert.equal(h.state.canReviewPages.value, true)

    await h.state.reviewPendingPages()
    await h.flush()
    const revJob = h.jobList[0]
    assert.equal(revJob.kind, 'script_review')
    assert.equal(h.state.reviewingPages.value, true)
    assert.equal(h.state.canEditScripts.value, false)
    assert.equal(h.state.canDeleteAllScripts.value, false)
    assert.equal(h.state.canSuspendCurrentJob.value, true)

    await h.state.suspendJob()
    assert.deepEqual(h.suspendedJobs, [revJob.id])

    const es = h.latestSourceForJob(revJob.id)
    revJob.status = 'suspended'
    es.emitEvent('done', { ...revJob, status: 'suspended' }, 2)
    await h.flush()
    assert.equal(h.state.selectedTaskHasActiveJob.value, false)
    assert.equal(h.state.canEditScripts.value, true)
    assert.equal(h.state.currentTask.value.status, 'succeeded')
  } finally {
    h.close()
  }
})

test('单页任务暂停或失败后也允许继续生成', async () => {
  const h = harness()
  try {
    h.tasks.push({
      id: 19,
      project_id: 1,
      outline_version_id: 101,
      status: 'suspended',
      mode: 'single',
      total_pages: 5,
      target_page_no: 3,
      error_code: null,
      error_message: null,
      updated_at: '2026-10-01T00:00:00Z',
    })
    h.route.query = { project_id: '1', script_task_id: '19' }
    await h.lifecycle.mounted()
    await h.flush()
    assert.equal(h.state.currentTask.value.id, 19)
    assert.equal(h.state.canContinueBatch.value, true)

    await h.state.continueBatch()
    await h.flush()
    assert.equal(h.continued.length, 1)
    assert.equal(h.continued[0].id, 19)
    assert.equal(h.state.selectedTaskHasActiveJob.value, true)
  } finally {
    h.close()
  }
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
  } finally {
    h.close()
  }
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
  } finally {
    h.close()
  }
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
  } finally {
    h.close()
  }
})

test('过期页面读取不得覆盖新批次；清空确认期间切项目仍携带最初点击页面的项目与任务', async () => {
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

    const confirmation = deferred()
    h.confirm.current = confirmation.promise
    const clearing = h.state.clearManualScript(h.page(11))
    h.selectedProjectId.value = 2
    await h.flush()
    confirmation.resolve()
    await clearing
    assert.deepEqual(h.cleared, [{ projectId: 1, pageNo: 1, taskId: 11 }])
    assert.ok(h.state.pages.value.every((item) => item.project_id === 2))
  } finally {
    h.close()
  }
})

test('复审失败时不改写任务主状态且任务中心保持 failed，浏览历史任务不污染任务中心', async () => {
  const h = harness()
  try {
    h.pagesByTask.set(11, [h.page(11, 111, { page_no: 1, script_review_status: 'unreviewed' })])
    await h.lifecycle.mounted()
    await h.flush()

    // 仅仅打开历史任务，不应向 activityCenter 写入或复活已清理活动。
    assert.equal(h.activities.has('script-11'), false)

    await h.state.reviewPendingPages()
    await h.flush()
    const reviewJobId = h.jobList.at(-1).id
    const es = h.latestSourceForJob(reviewJobId)
    assert.ok(es)

    // 首个 status: running 帧先于 script.review_existing.started 到达时，任务主状态仍须保持 succeeded。
    es.emitEvent('status', { status: 'running', attempt: 1 }, 1)
    await h.flush()
    assert.equal(h.state.currentTask.value.status, 'succeeded')

    // 复审失败结束：任务主状态仍为 succeeded，但活动中心必须反映 failed + jobId，不得被覆写为 succeeded。
    const failedJob = {
      ...h.jobList.find((j) => j.id === reviewJobId),
      status: 'failed',
      error_code: 'jev.timeout',
      updated_at: '2026-10-01T00:05:00Z',
    }
    es.emitEvent('error', { error_code: 'jev.timeout', error_params: {} }, 2)
    es.emitEvent('done', failedJob, 3)
    await h.flush()

    assert.equal(h.state.currentTask.value.status, 'succeeded')
    const activity = h.activities.get('script-11')
    assert.ok(activity)
    assert.equal(activity.status, 'failed')
    assert.equal(activity.jobId, reviewJobId)
  } finally {
    h.close()
  }
})

test('暂停 queued 脚本任务不重复弹出 suspendRequested 与 batchSuspended 双重提示', async () => {
  const h = harness()
  try {
    const queuedJob = h.makeJob({ id: 9301, kind: 'script_generation', project_id: 1, target_id: 11, status: 'queued' })
    h.tasks.find((item) => item.id === 11).status = 'pending'
    h.jobList.push(queuedJob)

    await h.lifecycle.mounted()
    await h.flush()
    h.notifications.length = 0

    await h.state.suspendJob()
    await h.flush()
    const es = h.latestSourceForJob(9301)
    if (es) {
      es.emitEvent('done', { ...queuedJob, status: 'suspended', cancel_requested: true }, 1)
      await h.flush()
    }

    assert.deepEqual(h.suspendedJobs, [9301])
    const suspendRequestedToasts = h.notifications.filter((n) => n.msg === 'scripts.messages.suspendRequested')
    const suspendedToasts = h.notifications.filter((n) => n.msg === 'scripts.messages.batchSuspended')
    assert.equal(suspendRequestedToasts.length, 0)
    assert.equal(suspendedToasts.length, 1)
  } finally {
    h.close()
  }
})

test('中断或失败任务展示本地化错误提示，单页任务人工编辑保留目标页码并受编辑锁保护', async () => {
  const h = harness({ query: { project_id: '1', script_task_id: '15' } })
  try {
    h.tasks.unshift({
      id: 15,
      project_id: 1,
      outline_version_id: 101,
      status: 'suspended',
      mode: 'single',
      total_pages: 5,
      target_page_no: 3,
      error_code: 'job.interrupted',
      error_message: null,
      updated_at: '2026-10-01T00:00:00Z',
    })
    h.pagesByTask.set(15, [])
    await h.lifecycle.mounted()
    await h.flush()

    // 刷新后应展示 job.interrupted 错误码/本地化提示
    assert.equal(h.state.currentTaskErrorMessage.value, 'job.interrupted')
    // 单页任务新增脚本默认选中 target_page_no=3 而非被 taskTotalPages=1 截断为 1
    assert.equal(h.state.firstMissingPageNo(), 3)
    h.state.openCreateScript()
    assert.equal(h.state.scriptFormPageNo.value, 3)

    // 活跃 Job 出现后即使弹窗已开，saveManualScript 也不得发出写入请求
    const activeJob = h.makeJob({ id: 9401, kind: 'script_generation', project_id: 1, target_id: 15, status: 'running' })
    h.jobsStore.upsertJob(activeJob)
    await h.flush()
    assert.equal(h.state.canEditScripts.value, false)
    h.state.scriptForm.scene_id = 71
    h.state.scriptForm.summary = '人工尝试提交'
    h.state.scriptForm.characters = 'Alice'
    h.state.scriptForm.clothing = '风衣'
    h.state.scriptForm.scene = '书房'
    h.state.scriptForm.composition = '中景'
    h.state.scriptForm.character_action = '站立'
    await h.state.saveManualScript()
    assert.equal(h.saved.length, 0)
  } finally {
    h.close()
  }
})
