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

// 编译实际组件脚本并注入真实 stores/jobs + useJob + runs/scriptPlanning + runs/scriptWriting，覆盖两步剧本工作流与无 KeepAlive 续接。
const harness = (options = {}) => {
  const { FakeEventSource, instances: eventSources } = createFakeEventSource()
  const originalEventSource = global.EventSource
  global.EventSource = FakeEventSource
  const local = new Map()
  global.localStorage = { getItem: (key) => local.get(key) ?? null, setItem: (key, value) => local.set(key, value) }

  const route = vue.reactive({
    path: '/scripts',
    query: { project_id: '1', script_id: '11', ...options.query },
  })
  const selectedProjectId = vue.ref(options.projectId ?? 1)
  const loadingProjects = vue.ref(false)
  const lastScriptByProject = new Map(options.lastScriptByProject ?? [])
  const activities = new Map()
  const replacements = []
  const pushes = []
  const suspendedJobs = []
  const planGenerated = []
  const planSaved = []
  const planConfirmed = []
  const planUnlocked = []
  const written = []
  const reviewed = []
  const cleared = []
  const approvedManual = []
  const savedPages = []
  const createdScripts = []
  const updatedScripts = []
  const deletedScripts = []
  const createdScenes = []
  const notifications = []

  const scripts = [
    {
      id: 11,
      project_id: 1,
      outline_version_id: 101,
      title: '第一话',
      total_pages: 2,
      user_requirement: '开篇',
      plan_status: 'confirmed',
      plan_confirmed_at: '2026-10-01T00:00:00Z',
      created_at: '2026-10-01T00:00:00Z',
      updated_at: '2026-10-01T00:00:00Z',
    },
    {
      id: 12,
      project_id: 1,
      outline_version_id: 101,
      title: '第二话',
      total_pages: 4,
      user_requirement: null,
      plan_status: 'draft',
      plan_confirmed_at: null,
      created_at: '2026-10-01T00:00:00Z',
      updated_at: '2026-10-01T00:00:00Z',
    },
    {
      id: 21,
      project_id: 2,
      outline_version_id: 201,
      title: '乙项目剧本',
      total_pages: 2,
      user_requirement: null,
      plan_status: 'confirmed',
      plan_confirmed_at: '2026-10-01T00:00:00Z',
      created_at: '2026-10-01T00:00:00Z',
      updated_at: '2026-10-01T00:00:00Z',
    },
  ]

  const outlinesByProject = new Map([
    [1, [{ id: 101, project_id: 1, version_no: 2, confirmed_at: '2026-10-01T00:00:00Z', summary: '大纲一' }]],
    [2, [{ id: 201, project_id: 2, version_no: 1, confirmed_at: '2026-10-01T00:00:00Z', summary: '大纲二' }]],
  ])

  const projectCharactersByProject = new Map([
    [1, [{ id: 31, project_id: 1, name: '林', appearance: '短发', status: 'active' }]],
    [2, [{ id: 41, project_id: 2, name: '周', appearance: '长发', status: 'active' }]],
  ])

  const projectScenesByProject = new Map([
    [1, [{ id: 71, project_id: 1, name: '储物间', location_type: '室内', environment_details: '昏暗', color_palette: '冷灰', landmarks: [], spatial_relations: {}, camera_presets: [], negative_constraints: '', status: 'approved' }]],
    [2, [{ id: 81, project_id: 2, name: '港口', location_type: '室外', environment_details: '海风', color_palette: '蓝灰', landmarks: [], spatial_relations: {}, camera_presets: [], negative_constraints: '', status: 'approved' }]],
  ])

  const makePage = (scriptId, id = scriptId * 10, overrides = {}) => ({
    id,
    script_id: scriptId,
    project_id: scriptId >= 20 ? 2 : 1,
    section_id: scriptId * 100,
    section_no: 1,
    planned_scene_id: 71,
    planned_scene_name: '储物间',
    scene_id: 71,
    scene_name: '储物间',
    character_bindings: [],
    scene_conditions: { time_of_day: '白天', weather: '晴', lighting: '自然光', atmosphere: '平静' },
    page_no: 1,
    visual_description: '林穿校服在储物间站立',
    composition: '中景',
    temporary_state: '',
    dialogue: '无',
    status: 'script_ready',
    script_source: 'generated',
    script_review_status: 'passed',
    script_review_error: null,
    plan_outdated: false,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:00Z',
    ...overrides,
  })

  const pagesByScript = new Map()
  const sectionsByScript = new Map()
  const scenesByScript = new Map()
  const charactersByScript = new Map()
  const imageSpecsByScript = new Map()
  let pendingPages = null
  let pendingScriptsLoad = null
  const confirm = { current: Promise.resolve() }
  const jobList = []
  let nextJobId = 9000
  let nextScriptId = 13
  let nextSceneId = 75

  const makeJob = (overrides = {}) => ({
    id: ++nextJobId,
    kind: 'script_writing',
    lane: 'llm',
    project_id: 1,
    target_type: 'comic_script',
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
          (!params.kind ||
            (Array.isArray(params.kind) ? params.kind.includes(item.kind) : item.kind === params.kind)) &&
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
  const scriptPlanningMod = srcLoader.load('runs/scriptPlanning.ts')
  const scriptWritingMod = srcLoader.load('runs/scriptWriting.ts')
  const workspaceActivityMod = srcLoader.load('utils/workspaceActivity.ts')
  const scriptUiMod = srcLoader.load('components/scripts/scriptUi.ts')
  const outlineUiMod = srcLoader.load('components/outline/outlineUi.ts')
  const jobsStore = jobsStoreMod.useJobsStore()

  const scriptsApi = {
    listProjectScripts: async (projectId) => {
      if (pendingScriptsLoad?.projectId === projectId) return pendingScriptsLoad.promise
      return scripts.filter((item) => item.project_id === projectId).map((item) => ({ ...item }))
    },
    createProjectScript: async (projectId, payload) => {
      createdScripts.push({ projectId, payload })
      const created = {
        id: nextScriptId++,
        project_id: projectId,
        outline_version_id: payload.outline_version_id ?? null,
        title: payload.title,
        total_pages: payload.total_pages,
        user_requirement: payload.user_requirement ?? null,
        plan_status: 'draft',
        plan_confirmed_at: null,
        created_at: '2026-10-01T00:00:00Z',
        updated_at: '2026-10-01T00:00:00Z',
      }
      scripts.push(created)
      pagesByScript.set(created.id, [])
      return { ...created }
    },
    updateScript: async (scriptId, payload) => {
      updatedScripts.push({ scriptId, payload })
      const found = scripts.find((item) => item.id === scriptId)
      if (found) Object.assign(found, payload)
      return { ...found }
    },
    deleteScript: async (scriptId) => {
      deletedScripts.push(scriptId)
      const idx = scripts.findIndex((item) => item.id === scriptId)
      if (idx >= 0) scripts.splice(idx, 1)
    },
    generateScriptPlan: async (scriptId, payload) => {
      planGenerated.push({ scriptId, payload })
      const script = scripts.find((item) => item.id === scriptId)
      const job = makeJob({
        kind: 'script_planning',
        project_id: script?.project_id ?? 1,
        target_id: scriptId,
        status: 'running',
      })
      jobList.push(job)
      return { job: { ...job }, script: { ...script } }
    },
    saveScriptPlan: async (scriptId, payload) => {
      planSaved.push({ scriptId, payload })
      const script = scripts.find((item) => item.id === scriptId)
      const nextSections = (payload.sections || []).map((sec, idx) => ({
        id: scriptId * 100 + idx + 1,
        script_id: scriptId,
        section_no: sec.section_no,
        title: sec.title,
        summary: sec.summary,
        page_start: sec.page_start,
        page_end: sec.page_end,
        scenes: [],
        characters: [],
        pages: [],
      }))
      sectionsByScript.set(scriptId, nextSections)
      return { script: { ...script }, sections: nextSections }
    },
    confirmScriptPlan: async (scriptId) => {
      planConfirmed.push(scriptId)
      const script = scripts.find((item) => item.id === scriptId)
      if (script) {
        script.plan_status = 'confirmed'
        script.plan_confirmed_at = '2026-10-01T01:00:00Z'
      }
      return { script: { ...script }, created_outfits: 2, reused_outfits: 1 }
    },
    unlockScriptPlan: async (scriptId) => {
      planUnlocked.push(scriptId)
      const script = scripts.find((item) => item.id === scriptId)
      if (script) {
        script.plan_status = 'draft'
        script.plan_confirmed_at = null
      }
      return { ...script }
    },
    listScriptSections: async (scriptId) => sectionsByScript.get(scriptId) ?? [],
    listScriptPages: async (scriptId) => {
      if (pendingPages?.scriptId === scriptId) return pendingPages.promise
      return pagesByScript.has(scriptId) ? [...pagesByScript.get(scriptId)] : [makePage(scriptId)]
    },
    listScriptScenes: async (scriptId) => scenesByScript.get(scriptId) ?? [],
    listScriptCharacters: async (scriptId) => charactersByScript.get(scriptId) ?? [],
    writeScriptPages: async (scriptId, payload) => {
      written.push({ scriptId, payload })
      if (options.writeError) throw options.writeError
      const script = scripts.find((item) => item.id === scriptId)
      const job = makeJob({
        kind: 'script_writing',
        project_id: script?.project_id ?? 1,
        target_id: scriptId,
        status: 'running',
      })
      jobList.push(job)
      return {
        job: { ...job },
        script: { ...script },
        skipped_manual_page_nos: options.skippedManualPageNos ?? [],
      }
    },
    reviewScriptPages: async (scriptId, payload) => {
      reviewed.push({ scriptId, payload })
      const script = scripts.find((item) => item.id === scriptId)
      const job = makeJob({
        kind: 'script_review',
        project_id: script?.project_id ?? 1,
        target_id: scriptId,
        status: 'running',
      })
      jobList.push(job)
      return { job: { ...job }, script: { ...script } }
    },
    updatePageScript: async (pageId, payload) => {
      savedPages.push({ pageId, payload })
      for (const [sid, list] of pagesByScript.entries()) {
        const idx = list.findIndex((p) => p.id === pageId)
        if (idx >= 0) {
          const updated = {
            ...list[idx],
            ...payload,
            script_source: 'manual',
            script_review_status: 'unreviewed',
          }
          list[idx] = updated
          pagesByScript.set(sid, [...list])
          return updated
        }
      }
      return {
        ...makePage(11, pageId),
        ...payload,
        script_source: 'manual',
        script_review_status: 'unreviewed',
      }
    },
    clearPageScript: async (pageId) => {
      cleared.push(pageId)
      return makePage(11, pageId, { summary: null, status: 'pending', script_source: 'generated' })
    },
    approvePageScriptManual: async (pageId) => {
      approvedManual.push(pageId)
      return makePage(11, pageId, { script_source: 'manual', script_review_status: 'passed' })
    },
  }

  const router = {
    replace: async (next) => { replacements.push(next); route.query = { ...next.query } },
    push: async (next) => { pushes.push(next); route.path = next.path; route.query = { ...next.query } },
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
      '@/components/jobs/JobInlineBanner.vue': {},
      '@/components/layout/ProjectManagerDialog.vue': {},
      '@/components/outline/outlineUi': outlineUiMod,
      '@/components/scripts/ScriptCreateDialog.vue': {},
      '@/components/scripts/ScriptPageDetailDrawer.vue': {},
      '@/components/scripts/ScriptPageEditorDrawer.vue': {},
      '@/components/scripts/ScriptPlanStep.vue': {},
      '@/components/scripts/ScriptProgressDrawer.vue': {},
      '@/components/scripts/ScriptWritingStep.vue': {},
      '@/components/scripts/scriptUi': scriptUiMod,
      '@/components/workspace/EmptyGuidance.vue': {},
      '@/components/workspace/StageStatusStrip.vue': {},
      '@/components/workspace/WorkspaceContextBar.vue': {},
      '@/api/imageSpecs': {
        listImageSpecs: async (scriptId) => imageSpecsByScript.get(scriptId) ?? [],
      },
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
      '@/api/outline': {
        listOutlineVersions: async (projectId) => outlinesByProject.get(projectId) ?? [],
        listProjectCharacters: async (projectId) => projectCharactersByProject.get(projectId) ?? [],
      },
      '@/api/visualSettings': {
        listProjectScenes: async (projectId) => [...(projectScenesByProject.get(projectId) ?? [])],
        createProjectScene: async (projectId, payload) => {
          createdScenes.push({ projectId, payload })
          const scene = {
            id: nextSceneId++,
            project_id: projectId,
            location_type: '',
            environment_details: '',
            color_palette: '',
            landmarks: [],
            spatial_relations: {},
            camera_presets: [],
            negative_constraints: '',
            status: 'approved',
            ...payload,
          }
          const existing = projectScenesByProject.get(projectId) ?? []
          existing.push(scene)
          projectScenesByProject.set(projectId, existing)
          return scene
        },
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
      '@/api/scripts': scriptsApi,
      '@/composables/useJob': useJobMod,
      '@/runs/scriptPlanning': scriptPlanningMod,
      '@/runs/scriptWriting': scriptWritingMod,
      '@/utils/workspaceActivity': workspaceActivityMod,
      '@/stores/projectContext': {
        useProjectContextStore: () => ({
          selectedProjectId,
          loadingProjects,
          refreshProjects: async () => {},
          getLastScriptId: (projectId) => lastScriptByProject.get(projectId) ?? null,
          setLastScriptId: (projectId, scriptId) => {
            if (projectId != null && scriptId != null) lastScriptByProject.set(projectId, scriptId)
          },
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
    lastScriptByProject,
    scripts,
    pagesByScript,
    sectionsByScript,
    scenesByScript,
    charactersByScript,
    imageSpecsByScript,
    jobList,
    jobsStore,
    activities,
    suspendedJobs,
    planGenerated,
    planSaved,
    planConfirmed,
    planUnlocked,
    written,
    reviewed,
    createdScripts,
    updatedScripts,
    deletedScripts,
    createdScenes,
    replacements,
    pushes,
    confirm,
    cleared,
    approvedManual,
    savedPages,
    notifications,
    eventSources,
    latestSourceForJob,
    makeJob,
    makePage,
    scriptsApi,
    holdPages(scriptId) {
      pendingPages = { scriptId, ...deferred() }
      return pendingPages
    },
    holdScripts(projectId) {
      pendingScriptsLoad = { projectId, ...deferred() }
      return pendingScriptsLoad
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

test('挂载加载剧本与记忆选择，新建/编辑剧本切回规划步，旧页面慢响应不覆盖新剧本', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()
    assert.equal(h.state.currentScript.value.id, 11)
    assert.equal(h.state.activeStep.value, 'write')
    assert.equal(h.lastScriptByProject.get(1), 11)

    const oldRead = h.holdPages(11)
    const staleLoad = h.state.loadScriptDetails(11)
    await h.state.handleSelectScript(12)
    await h.flush()
    assert.equal(h.state.selectedScriptId.value, 12)
    assert.equal(h.route.query.script_id, '12')
    assert.equal(h.lastScriptByProject.get(1), 12)

    oldRead.resolve([h.makePage(11, 999)])
    await staleLoad
    assert.ok(h.state.pages.value.every((p) => p.script_id === 12))

    await h.state.handleCreateScript({
      title: '第三话',
      total_pages: 5,
      outline_version_id: 101,
      user_requirement: '慢节奏',
    })
    await h.flush()
    assert.equal(h.createdScripts.length, 1)
    assert.equal(h.state.selectedScriptId.value, 13)
    assert.equal(h.state.activeStep.value, 'plan')
    assert.equal(h.route.query.script_id, '13')

    await h.state.handleUpdateScriptMeta(13, { title: '第三话（修订）' })
    await h.flush()
    assert.equal(h.state.currentScript.value.title, '第三话（修订）')
  } finally {
    h.close()
  }
})

test('Step 1 分段规划 Job 挂载、暂停、完成刷新与保存/确认/解锁/快建场景闭环', async () => {
  const h = harness({ query: { project_id: '1', script_id: '12', tab: 'plan' } })
  try {
    await h.lifecycle.mounted()
    await h.flush()
    assert.equal(h.state.currentScript.value.id, 12)
    assert.equal(h.state.activeStep.value, 'plan')
    assert.equal(h.state.nextWorkspaceTo.value, null)

    await h.state.handleGeneratePlan('  紧凑冲突  ')
    await h.flush()
    assert.deepEqual(h.planGenerated, [
      { scriptId: 12, payload: { user_requirement: '紧凑冲突', output_language: null } },
    ])
    assert.equal(h.state.planningActive.value, true)
    assert.equal(h.state.writingActive.value, false)
    assert.equal(h.state.anyJobActive.value, true)
    assert.equal(h.state.activeJobBanner.value.kind, 'plan')

    const activity = h.activities.get('script-plan-12')
    assert.ok(activity)
    assert.equal(activity.kind, 'scriptPlan')
    assert.equal(activity.scriptId, 12)
    assert.match(activity.route, /script_id=12&tab=plan/)

    // 规划运行期间阻止删除和触发写作
    await h.state.handleDeleteScript()
    await h.state.handleWriteAll(false)
    assert.equal(h.deletedScripts.length, 0)
    assert.equal(h.written.length, 0)

    // 暂停规划 Job
    const planJob = h.jobList[0]
    await h.state.handlePauseActiveJob()
    assert.deepEqual(h.suspendedJobs, [planJob.id])

    // 规划完成事件触发详情重载与成功提示
    const es = h.latestSourceForJob(planJob.id)
    assert.ok(es)
    planJob.status = 'succeeded'
    es.emitEvent('done', { ...planJob, status: 'succeeded' }, 2)
    await h.flush()
    assert.equal(h.state.planningActive.value, false)
    assert.ok(h.notifications.some((n) => n.type === 'success' && n.msg === 'scripts.plan.generateSuccess'))

    // 手动保存规划、确认、解锁与快速新建固定场景
    await h.state.handleSavePlan({
      sections: [
        { section_no: 1, title: '起', summary: '开场', page_start: 1, page_end: 4, scene_ids: [71], characters: [], pages: [] },
      ],
    })
    assert.equal(h.planSaved.length, 1)
    assert.equal(h.state.sections.value.length, 1)

    await h.state.handleConfirmPlan()
    assert.deepEqual(h.planConfirmed, [12])
    assert.equal(h.state.currentScript.value.plan_status, 'confirmed')
    assert.deepEqual(h.state.nextWorkspaceTo.value, {
      path: '/visual-settings',
      query: { project_id: '1', script_id: '12' },
    })

    await h.state.handleUnlockPlan()
    assert.deepEqual(h.planUnlocked, [12])
    assert.equal(h.state.currentScript.value.plan_status, 'draft')
    assert.equal(h.state.nextWorkspaceTo.value, null)

    await h.state.handleQuickCreateScene({ name: '天台', environment_details: '开阔' })
    assert.equal(h.createdScenes.length, 1)
    assert.ok(h.state.projectScenes.value.some((s) => s.name === '天台'))
  } finally {
    h.close()
  }
})

test('Step 2 写作与复审使用独立 writingJob，无 KeepAlive 卸载重挂载后自动续接并重放页面事件', async () => {
  const h = harness()
  try {
    h.pagesByScript.set(11, [])
    await h.lifecycle.mounted()
    await h.flush()

    await h.state.handleWriteAll(false)
    await h.flush()
    assert.deepEqual(h.written, [
      { scriptId: 11, payload: { overwrite_passed: false, output_language: null } },
    ])
    const job = h.jobList[0]
    assert.equal(job.kind, 'script_writing')
    assert.equal(h.state.writingActive.value, true)
    assert.equal(h.state.planningActive.value, false)
    assert.equal(h.state.activeJobBanner.value.kind, 'write')
    assert.equal(h.activities.get('script-write-11')?.kind, 'scriptWrite')

    const es1 = h.latestSourceForJob(job.id)
    assert.ok(es1)
    const conditions = { time_of_day: '夜晚', weather: '雨', lighting: '室内灯光', atmosphere: '紧张' }
    const livePage = h.makePage(11, 110, {
      scene_name: '教学楼储物间',
      character_bindings: [{ id: 51, character_id: 31, name: '林', outfit_variant_id: 41 }],
      scene_conditions: conditions,
      script_review_status: 'passed',
    })
    es1.emitEvent(
      'progress',
      {
        kind: 'page',
        script_id: 11,
        project_id: 1,
        completed: 1,
        failed: 0,
        total: 2,
        page_no: 1,
        page: livePage,
      },
      1,
    )
    await h.flush()
    assert.equal(h.state.mergedPages.value.length, 1)
    assert.equal(h.state.timelineEvents.value.length, 1)

    // 模拟切走再切回 /scripts（无 KeepAlive 卸载重挂载）
    h.route.query = { project_id: '1', script_id: '11', tab: 'write' }
    h.remount()
    await h.lifecycle.mounted()
    await h.flush()

    assert.equal(h.state.selectedScriptId.value, 11)
    assert.equal(h.state.writingActive.value, true)
    assert.equal(h.state.planningActive.value, false)
    const replayed = h.state.mergedPages.value.find((p) => p.id === 110)
    assert.ok(replayed)
    assert.equal(replayed.scene_name, '教学楼储物间')
    assert.deepEqual(replayed.scene_conditions, conditions)
    assert.equal(replayed.character_bindings[0].name, '林')

    const es2 = h.latestSourceForJob(job.id)
    assert.ok(es2)
    h.pagesByScript.set(11, [livePage])
    job.status = 'succeeded'
    es2.emitEvent('done', { ...job, status: 'succeeded' }, 2)
    await h.flush()
    assert.equal(h.state.writingActive.value, false)
    assert.ok(h.notifications.some((n) => n.type === 'success' && n.msg === 'scripts.write.writeDone'))

    // 按分段、单页写作和复审调用契约 + 复审失败提示
    await h.state.handleReviewPages([1])
    await h.flush()
    const revJob = h.jobList.at(-1)
    assert.equal(revJob.kind, 'script_review')
    assert.equal(h.state.activeJobBanner.value.title, 'scripts.write.reviewBannerTitle')
    await h.state.handlePauseActiveJob()
    assert.equal(h.suspendedJobs.at(-1), revJob.id)

    const revEs = h.latestSourceForJob(revJob.id)
    revJob.status = 'failed'
    revJob.error_code = 'jev.timeout'
    revEs.emitEvent('done', { ...revJob }, 2)
    await h.flush()
    assert.equal(h.state.writingActive.value, false)
    assert.ok(h.notifications.some((n) => n.type === 'error' && n.msg === 'jev.timeout'))

    await h.state.handleWriteSections([1101], true)
    await h.flush()
    assert.deepEqual(h.written.at(-1), {
      scriptId: 11,
      payload: { section_ids: [1101], overwrite_passed: true, output_language: null },
    })
    const secJob = h.jobList.at(-1)
    secJob.status = 'succeeded'
    h.latestSourceForJob(secJob.id).emitEvent('done', { ...secJob }, 2)
    await h.flush()

    await h.state.handleWriteSinglePage(2)
    await h.flush()
    assert.deepEqual(h.written.at(-1), {
      scriptId: 11,
      payload: { page_nos: [2], overwrite_passed: true, output_language: null },
    })
  } finally {
    h.close()
  }
})

test('页面脚本编辑器回填分段角色与场景条件，按 pageId 保存并区分下游提示', async () => {
  const h = harness()
  try {
    const sec1Char = { id: 51, section_id: 101, section_no: 1, character_id: 31, name: '林', current_clothing: '校服' }
    const sec2Char = { id: 52, section_id: 102, section_no: 2, character_id: 32, name: '陈', current_clothing: '外套' }
    const sec1Scene = { id: 71, name: '储物间' }
    const sec2Scene = { id: 72, name: '图书室' }
    h.sectionsByScript.set(11, [
      { id: 101, script_id: 11, section_no: 1, title: '起', summary: '', page_start: 1, page_end: 1, scenes: [sec1Scene], characters: [sec1Char], pages: [] },
      { id: 102, script_id: 11, section_no: 2, title: '承', summary: '', page_start: 2, page_end: 2, scenes: [sec2Scene], characters: [sec2Char], pages: [] },
    ])
    h.scenesByScript.set(11, [sec1Scene, sec2Scene])
    h.charactersByScript.set(11, [sec1Char, sec2Char])
    const conditions = { time_of_day: '白天', weather: '晴', lighting: '窗外自然光', atmosphere: '安静' }
    const targetPage = h.makePage(11, 111, {
      section_id: 101,
      planned_scene_id: 71,
      scene_id: null,
      character_bindings: [{ id: 51, character_id: 31, name: '林', outfit_variant_id: 41 }],
      scene_conditions: conditions,
    })
    h.pagesByScript.set(11, [targetPage])
    h.imageSpecsByScript.set(11, [{ id: 501, page_id: 111, page_no: 1, spec_stale: false }])

    await h.lifecycle.mounted()
    await h.flush()

    assert.deepEqual(h.state.sectionCharactersForPage(targetPage).map((c) => c.id), [51])
    assert.deepEqual(h.state.sectionScenesForPage(targetPage).map((s) => s.id), [71])

    h.state.openEditPage(targetPage)
    assert.equal(h.state.editorForm.scene_id, 71)
    assert.deepEqual([...h.state.editorForm.section_character_ids], [51])
    assert.deepEqual({ ...h.state.editorForm.scene_conditions }, conditions)

    h.state.editorForm.scene_id = 72
    h.state.editorForm.section_character_ids = []
    h.state.editorForm.scene_conditions.time_of_day = '夜晚'
    await h.state.handleSavePageScript()
    await h.flush()

    assert.equal(h.savedPages.length, 1)
    assert.equal(h.savedPages[0].pageId, 111)
    assert.equal(h.savedPages[0].payload.scene_id, 72)
    assert.deepEqual(h.savedPages[0].payload.section_character_ids, [])
    assert.equal(h.savedPages[0].payload.scene_conditions.time_of_day, '夜晚')
    assert.ok(
      h.notifications.some((n) => n.type === 'success' && n.msg === 'scripts.editor.savedWithDownstreamHint'),
    )
    assert.equal(h.state.pages.value[0].script_source, 'manual')
    assert.equal(h.state.pages.value[0].script_review_status, 'unreviewed')
  } finally {
    h.close()
  }
})

test('切项目隔离过期请求与清空确认，删除剧本遵守确认弹窗并清空无项目状态', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()

    // 切项目期间旧项目慢响应不得覆盖新项目
    const heldProject1 = h.holdScripts(1)
    const staleProjectLoad = h.state.loadProjectData()
    h.selectedProjectId.value = 2
    await h.flush()
    heldProject1.resolve([h.scripts[0]])
    await staleProjectLoad
    await h.flush()
    assert.equal(h.state.selectedScriptId.value, 21)
    assert.ok(h.state.pages.value.every((p) => p.project_id === 2))

    // 清空页面确认期间切回项目 1，仍清空原点击页面 ID 且不串写新项目列表
    const confirmation = deferred()
    h.confirm.current = confirmation.promise
    const pageFromProject2 = h.makePage(21, 210)
    const clearing = h.state.handleClearPage(pageFromProject2)
    h.selectedProjectId.value = 1
    await h.flush()
    confirmation.resolve()
    await clearing
    await h.flush()
    assert.deepEqual(h.cleared, [210])
    assert.ok(h.state.pages.value.every((p) => p.project_id === 1))

    // 取消删除不发起请求；确认删除后刷新列表
    h.confirm.current = Promise.reject(new Error('cancel'))
    await h.state.handleDeleteScript()
    assert.equal(h.deletedScripts.length, 0)

    h.confirm.current = Promise.resolve()
    const deletedId = h.state.selectedScriptId.value
    await h.state.handleDeleteScript()
    await h.flush()
    assert.deepEqual(h.deletedScripts, [deletedId])

    // 清空选中项目后重置状态
    h.selectedProjectId.value = null
    await h.flush()
    assert.equal(h.state.selectedScriptId.value, null)
    assert.equal(h.state.scripts.value.length, 0)
    assert.equal(h.state.pages.value.length, 0)
  } finally {
    h.close()
  }
})

test('暂停任务横幅支持一键继续与关闭，一键重写过期页提示跳过人工页，人工页支持本地校验通过，409 冲突可暂停占用任务', async () => {
  const h = harness({ skippedManualPageNos: [2] })
  try {
    await h.lifecycle.mounted()
    await h.flush()
    // 确认规划的剧本自动落 Step 2 并同步 tab=write 到 URL
    assert.equal(h.state.activeStep.value, 'write')
    assert.equal(h.route.query.tab, 'write')

    // 1. 筛选状态双向同步 URL
    h.state.statusFilter.value = 'pending'
    h.state.searchQuery.value = '雾港'
    await h.flush()
    assert.equal(h.route.query.status, 'pending')
    assert.equal(h.route.query.q, '雾港')

    // 2. 一键重写规划已更新页透传 outdated_only 并提示跳过人工页
    await h.state.handleWriteOutdated()
    await h.flush()
    assert.deepEqual(h.written[0], {
      scriptId: 11,
      payload: { outdated_only: true, output_language: null },
    })
    assert.ok(h.notifications.some((n) => n.type === 'warning' && n.msg === 'scripts.write.skippedManualNotice'))

    // 3. 任务转为 suspended 时，横幅仍可见并可一键继续或关闭（F9）
    const activeJob = h.jobList[0]
    const es = h.latestSourceForJob(activeJob.id)
    activeJob.status = 'suspended'
    es.emitEvent('done', { ...activeJob, status: 'suspended' }, 2)
    await h.flush()
    assert.equal(h.state.activeJobBanner.value?.status, 'suspended')
    assert.equal(h.state.activeJobBanner.value?.title, 'scripts.write.suspendedBannerTitle')

    h.state.handleDismissBanner()
    assert.equal(h.state.activeJobBanner.value, null)

    // 4. 人工页本地校验并通过（F28）
    const manualPage = h.makePage(11, 118, { script_source: 'manual', script_review_status: 'unreviewed' })
    await h.state.handleApproveManualPage(manualPage)
    await h.flush()
    assert.deepEqual(h.approvedManual, [118])
    assert.ok(h.notifications.some((n) => n.type === 'success' && n.msg === 'scripts.actions.approveManualSuccess'))

    // 5. 409 占用任务错误浮现冲突提示并可一键暂停占用任务
    const { ApiError } = createSrcLoader().load('api/errors.ts')
    const conflictError = new ApiError('already active', {
      code: 'job.already_active',
      status: 409,
      payload: {
        detail: {
          code: 'job.already_active',
          params: { active_job_id: 9999, active_job_kind: 'script_writing', active_job_status: 'running' },
        },
      },
    })
    h.jobList.push(h.makeJob({ id: 9999, status: 'running' }))
    h.state.handleScriptApiError(conflictError, 'fallback')
    assert.equal(h.state.blockingJobConflict.value?.jobId, 9999)
    await h.state.handleSuspendConflictJob()
    assert.equal(h.suspendedJobs.at(-1), 9999)
    assert.equal(h.state.blockingJobConflict.value, null)
  } finally {
    h.close()
  }
})
