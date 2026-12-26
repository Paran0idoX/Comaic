const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const ts = require('typescript')
const vue = require('vue')
const { createSrcLoader } = require('./helpers/ts-runtime.cjs')

// 使用现有编译器与响应式运行时，所有查询都以注入的 mock 替代。
function loadTs(file, imports = {}, globals = {}) {
  const source = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8')
  const output = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText
  const exports = {}
  vm.runInNewContext(output, { exports, require: (name) => {
    if (name in imports) return imports[name]
    if (name === 'vue') return vue
    if (name === 'pinia') return { defineStore: (_name, setup) => setup }
    throw new Error(`Unexpected import: ${name}`)
  }, URL, URLSearchParams, Date, Map, ...globals })
  return exports
}
const helpers = loadTs('utils/workspaceActivity.ts')
const activity = (overrides = {}) => ({ id: 'reference-7', kind: 'referenceImage', label: 'Hero',
  status: 'running', progress: 30, route: '/visual-settings?tab=references', projectId: 1,
  characterId: 4, referenceTaskId: 7, updatedAt: '2026-10-01T00:00:00Z', ...overrides })

test('activity deep link restores project A and exact character/task from project B', () => {
  const result = new URL(helpers.activityRoute(activity()), 'http://local')
  assert.equal(result.pathname, '/visual-settings')
  assert.equal(result.searchParams.get('project_id'), '1')
  assert.equal(result.searchParams.get('character_id'), '4')
  assert.equal(result.searchParams.get('reference_task_id'), '7')
  assert.equal(result.searchParams.get('tab'), 'references')
})
test('drawing activity carries the chosen version without inventing a batch', () => {
  const result = new URL(helpers.activityRoute(activity({ kind: 'imageGeneration', characterId: undefined,
    referenceTaskId: undefined, drawingVersionId: 8, route: '/image-generation?tab=results' })), 'http://local')
  assert.equal(result.searchParams.get('project_id'), '1')
  assert.equal(result.searchParams.get('drawing_version_id'), '8')
  assert.equal(result.searchParams.has('batch_id'), false)
})
test('existing query locators are compatible and invalid IDs are rejected', () => {
  assert.equal(helpers.positiveId('0'), null)
  assert.equal(helpers.positiveId('1.5'), null)
  assert.equal(helpers.positiveId(['12', '13']), 12)
  assert.equal(helpers.hasExactActivityLocation(activity({ kind: 'imageSpec',
    route: '/image-specs?project_id=1&script_id=20&compilation_id=30' })), true)
  assert.equal(helpers.hasExactActivityLocation(activity({ kind: 'characterExtraction',
    characterId: undefined, referenceTaskId: undefined, route: '/outline?project_id=1&tab=characters' })), true)
  assert.equal(helpers.hasExactActivityLocation(activity({ kind: 'scriptPlan',
    characterId: undefined, referenceTaskId: undefined, scriptId: 20, route: '/scripts?project_id=1&script_id=20&tab=plan' })), true)
  assert.equal(helpers.hasExactActivityLocation(activity({ kind: 'scriptWrite',
    characterId: undefined, referenceTaskId: undefined, scriptId: 20, route: '/scripts?project_id=1&script_id=20&tab=write' })), true)
  assert.equal(helpers.normalizeActivityStatus('waiting_resource'), 'pending')
})

function storeWith(queries = {}, stored = [], initialJobs = []) {
  const storage = new Map([['comaic-workspace-activities-v2', JSON.stringify(stored)]])
  const fallback = async () => { throw new Error('Unexpected query') }
  let jobsSingleton = null
  const jobsApi = {
    isActiveJobStatus: (status) => status === 'queued' || status === 'running',
    isTerminalJobStatus: (status) => status === 'succeeded' || status === 'failed' || status === 'suspended',
    listJobs: queries.listJobs ?? (async () => initialJobs),
    getJob: queries.getJob ?? fallback,
    suspendJob: queries.suspendJob ?? fallback,
    jobEventsUrl: (id) => `/api/jobs/${id}/events`,
  }
  const loader = createSrcLoader(
    {
      '@/utils/workspaceActivity': helpers,
      '@/api/jobs': jobsApi,
      '@/api/http': {currentDrawing:()=>null},
      '@/api/scripts': { getScript: queries.getScript ?? fallback },
      '@/api/references': { getReferenceTask: queries.getReferenceTask ?? fallback },
      '@/api/imageGeneration': {
        listGenerationBatches: queries.listGenerationBatches ?? fallback,
        getGenerationBatch: queries.getGenerationBatch ?? fallback,
      },
      '@/api/imageSpecs': {
        listImageSpecCompilations: queries.listImageSpecCompilations ?? fallback,
        getImageSpecCompilation: queries.getImageSpecCompilation ?? fallback,
      },
      '@/api/consistencyEvaluation': { getConsistencyEvaluation: queries.getConsistencyEvaluation ?? fallback },
      pinia: {
        defineStore: (name, setup) => () => {
          if (name === 'jobs') {
            if (!jobsSingleton) jobsSingleton = setup()
            return jobsSingleton
          }
          return setup()
        },
      },
    },
    {
      localStorage: {
        getItem: (key) => storage.get(key),
        setItem: (key, value) => storage.set(key, value),
      },
    },
  )
  const jobsStore = loader.load('stores/jobs.ts').useJobsStore()
  if (initialJobs.length > 0) jobsStore.upsertJobs(initialJobs)
  const activityStore = loader.load('stores/activityCenter.ts').useActivityCenterStore()
  activityStore.jobsStore = jobsStore
  activityStore.ApiError = loader.load('api/errors.ts').ApiError
  activityStore.readPersisted = () => JSON.parse(storage.get('comaic-workspace-activities-v2') ?? '[]')
  return activityStore
}
test('opening the center refreshes a reference task that completed while away', async () => {
  const store = storeWith({ getReferenceTask: async (id) => {
    assert.equal(id, 7)
    return { id, project_id: 1, status: 'succeeded', progress: { completed: 3, total: 3 }, updated_at: '2026-10-01T01:00:00Z' }
  } }, [activity()])
  await store.refreshActivities()
  assert.equal(store.activities.value[0].status, 'succeeded')
  assert.equal(store.activities.value[0].progress, 100)
  assert.equal(store.activities.value[0].updatedAt, '2026-10-01T01:00:00Z')
})

test('scene reference activity restores its own project and scene and refreshes generic terminal state', async () => {
  const sceneActivity = activity({ kind: 'referenceImage', characterId: undefined, sceneId: 18, entityType: 'scene' })
  const url = new URL(helpers.activityRoute(sceneActivity), 'http://local')
  assert.equal(url.searchParams.get('scene_id'), '18')
  assert.equal(url.searchParams.get('entity_type'), 'scene')
  assert.equal(url.searchParams.get('reference_task_kind'), 'referenceImage')
  const store = storeWith({ getReferenceTask: async () => ({ project_id: 1, scene_id: 18, entity_type: 'scene', status: 'succeeded', progress: { completed: 2, total: 2 }, updated_at: '2026-10-01T01:00:00Z' }) }, [sceneActivity])
  await store.refreshActivities()
  assert.equal(store.activities.value[0].status, 'succeeded')
  assert.equal(store.activities.value[0].sceneId, 18)
})
test('refresh never replaces a newer stream update or a foreign project snapshot', async () => {
  let resolve
  const store = storeWith({ getReferenceTask: () => new Promise((r) => { resolve = r }) }, [activity()])
  const refreshing = store.refreshActivities()
  store.upsertActivity(activity({ status: 'succeeded', progress: 100, updatedAt: '2026-10-01T02:00:00Z' }))
  resolve({ project_id: 1, status: 'running', progress: { total: 3, completed: 1 }, updated_at: '2026-10-01T01:00:00Z' })
  await refreshing
  assert.equal(store.activities.value[0].status, 'succeeded')
  const foreign = storeWith({ getReferenceTask: async () => ({ project_id: 2, status: 'succeeded' }) }, [activity()])
  await foreign.refreshActivities()
  assert.equal(foreign.activities.value[0].status, 'running')
  assert.equal(foreign.activities.value[0].refreshFailed, true)
})
test('multiple activities for one script share list reads and retain individual batch IDs', async () => {
  let calls = 0
  const store = storeWith({ listGenerationBatches: async () => {
    calls++
    return [10, 11].map((id) => ({ id, project_id: 1, script_id: 20, status: id === 10 ? 'succeeded' : 'failed', updated_at: '2026-10-01T03:00:00Z' }))
  } }, [10, 11].map((id) => activity({ id: `batch-${id}`, kind: 'imageGeneration', scriptId: 20, batchId: id })))
  await store.refreshActivities()
  assert.equal(calls, 1)
  assert.equal(store.activities.value[0].status, 'succeeded')
  assert.equal(store.activities.value[1].status, 'failed')
})

test('project mutation forces a new list after a pending read and preserves selection on errors', async () => {
  let firstResolve
  let calls = 0
  const store = loadTs('stores/projectContext.ts', { '@/api/projects': { listProjects: () => {
    calls++
    if (calls === 1) return new Promise((resolve) => { firstResolve = resolve })
    if (calls === 2) return Promise.resolve([{ id: 1, title: 'Original' }, { id: 2, title: 'New' }])
    return Promise.reject(new Error('Offline'))
  } } }, { localStorage: { getItem: () => '1', setItem: () => {}, removeItem: () => {} } }).useProjectContextStore()
  const beforeMutation = store.refreshProjects()
  const afterMutation = store.refreshProjects({ force: true })
  firstResolve([{ id: 1, title: 'Original' }])
  await Promise.all([beforeMutation, afterMutation])
  assert.equal(calls, 2)
  assert.equal(store.projects.value.length, 2)
  store.selectedProjectId.value = 2
  await assert.rejects(store.refreshProjects())
  assert.equal(store.selectedProjectId.value, 2)
  assert.equal(store.projects.value.length, 2)
})

test('activityCenter derives live activities from stores/jobs even with empty localStorage and respects clearFinished', async () => {
  const activeJob = {
    id: 401,
    kind: 'reference_generation',
    lane: 'render',
    project_id: 1,
    target_type: 'reference_generation_task',
    target_id: 88,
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
  const store = storeWith(
    {
      listJobs: async () => [activeJob],
      getReferenceTask: async (id) => ({
        id,
        project_id: 1,
        entity_type: 'character',
        character_id: 11,
        scene_id: null,
        prop_id: null,
        subject_name: '林夏',
        status: 'running',
        progress: { completed: 1, total: 2 },
        updated_at: '2026-10-01T00:01:00Z',
      }),
    },
    [],
    [activeJob],
  )

  assert.equal(store.activities.value.length, 1)
  assert.equal(store.activities.value[0].id, 'reference-image-88')
  assert.equal(store.activities.value[0].status, 'pending')
  assert.equal(helpers.hasExactActivityLocation(store.activities.value[0]), true)

  // 刷新后自动补齐业务标签，且同目标续跑的新 Job 覆盖旧终态 Job
  await store.refreshActivities()
  assert.equal(store.activities.value[0].label, '林夏')
  assert.equal(store.activities.value[0].characterId, 11)

  store.jobsStore.upsertJob({ ...activeJob, status: 'suspended', updated_at: '2026-10-01T00:02:00Z' })
  store.jobsStore.upsertJob({ ...activeJob, id: 402, status: 'succeeded', updated_at: '2026-10-01T00:03:00Z' })
  assert.equal(store.activities.value.length, 1)
  assert.equal(store.activities.value[0].jobId, 402)
  assert.equal(store.activities.value[0].status, 'succeeded')
  assert.equal(store.activities.value[0].progress, 100)

  store.clearFinished()
  assert.equal(store.activities.value.length, 0)
})

test('clearFinished during in-flight refreshActivities does not resurrect cleared activities and terminal job beats clock-skewed active snapshot', async () => {
  const skewed = helpers.deriveActivityFromJob(
    {
      id: 401,
      kind: 'reference_generation',
      lane: 'render',
      project_id: 1,
      target_type: 'reference_generation_task',
      target_id: 88,
      status: 'succeeded',
      cancel_requested: false,
      error_code: null,
      error_params: {},
      attempt: 1,
      started_at: '2026-10-01T00:00:00Z',
      finished_at: '2026-10-01T00:00:05Z',
      created_at: '2026-10-01T00:00:00Z',
      updated_at: '2026-10-01T00:00:05Z',
    },
    null,
    activity({ id: 'reference-image-88', referenceTaskId: 88, jobId: 401, status: 'running', updatedAt: '2026-10-01T00:00:10Z' }),
  )
  assert.equal(skewed.status, 'succeeded')
  assert.equal(skewed.progress, 100)

  let resolveRef
  const doneJob = {
    id: 401,
    kind: 'reference_generation',
    lane: 'render',
    project_id: 1,
    target_type: 'reference_generation_task',
    target_id: 88,
    status: 'succeeded',
    cancel_requested: false,
    error_code: null,
    error_params: {},
    attempt: 1,
    started_at: '2026-10-01T00:00:00Z',
    finished_at: '2026-10-01T00:00:05Z',
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:05Z',
  }
  const store = storeWith(
    {
      listJobs: async () => [],
      getReferenceTask: () => new Promise((resolve) => { resolveRef = resolve }),
    },
    [activity({ id: 'reference-image-88', referenceTaskId: 88, jobId: 401, status: 'succeeded', progress: 100 })],
    [doneJob],
  )
  const refreshing = store.refreshActivities()
  store.clearFinished()
  assert.equal(store.activities.value.length, 0)
  resolveRef({ id: 88, project_id: 1, status: 'succeeded', progress: { completed: 2, total: 2 }, updated_at: '2026-10-01T00:01:00Z' })
  await refreshing
  assert.equal(store.activities.value.length, 0)
})

test('activityCenter hydrates cold-discovered image_spec_compile and image_generation jobs via single-item endpoints', async () => {
  const compileJob = {
    id: 501,
    kind: 'image_spec_compile',
    lane: 'llm',
    project_id: 1,
    target_type: 'image_spec_compilation',
    target_id: 301,
    status: 'running',
    cancel_requested: false,
    error_code: null,
    error_params: {},
    attempt: 1,
    started_at: '2026-10-01T00:00:00Z',
    finished_at: null,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:05Z',
  }
  const genJob = {
    id: 502,
    kind: 'image_generation',
    lane: 'render',
    project_id: 1,
    target_type: 'generation_task',
    target_id: 401,
    status: 'running',
    cancel_requested: false,
    error_code: null,
    error_params: {},
    attempt: 1,
    started_at: '2026-10-01T00:00:00Z',
    finished_at: null,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:06Z',
  }
  const store = storeWith(
    {
      listJobs: async () => [compileJob, genJob],
      getImageSpecCompilation: async (id) => ({
        id,
        script_id: 11,
        source_hash: 'h',
        status: 'running',
        total_pages: 2,
        completed_pages: 1,
        total_specs: 6,
        completed_specs: 3,
        failed_pages: [],
        error_code: null,
        error_message: null,
        created_at: '2026-10-01T00:00:00Z',
        updated_at: '2026-10-01T00:01:00Z',
      }),
      getGenerationBatch: async (id) => ({
        id,
        project_id: 1,
        page_id: null,
        script_id: 11,
        tool_preset_id: 1,
        parent_task_id: null,
        task_kind: 'batch',
        seed_strategy: 'per_page',
        candidate_count: 2,
        comfy_prompt_id: null,
        status: 'running',
        batch_size: 4,
        error_code: null,
        error_message: null,
        progress: { completed_candidates: 1, images_count: 1, latest_image_id: 900, active_runs: 1 },
        created_at: '2026-10-01T00:00:00Z',
        updated_at: '2026-10-01T00:01:00Z',
      }),
    },
    [],
    [],
  )

  await store.refreshActivities()
  const compileItem = store.activities.value.find((item) => item.id === 'image-spec-301')
  const genItem = store.activities.value.find((item) => item.id === 'image-generation-401')
  assert.ok(compileItem)
  assert.equal(compileItem.scriptId, 11)
  assert.equal(compileItem.compilationId, 301)
  assert.equal(compileItem.progress, 50)
  assert.equal(helpers.hasExactActivityLocation(compileItem), true)
  assert.match(compileItem.route, /script_id=11&compilation_id=301/)

  assert.ok(genItem)
  assert.equal(genItem.scriptId, 11)
  assert.equal(genItem.batchId, 401)
  assert.equal(genItem.progress, 25)
  assert.equal(helpers.hasExactActivityLocation(genItem), true)
  assert.match(genItem.route, /script_id=11&batch_id=401/)
})

test('activityCenter hydrates scriptPlan, scriptWrite and characterExtraction jobs with script titles and routes', async () => {
  const planJob = {
    id: 601,
    kind: 'script_planning',
    lane: 'llm',
    project_id: 1,
    target_type: 'comic_script',
    target_id: 15,
    status: 'running',
    cancel_requested: false,
    error_code: null,
    error_params: {},
    attempt: 1,
    started_at: '2026-10-01T00:00:00Z',
    finished_at: null,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:05Z',
  }
  const writeJob = {
    id: 602,
    kind: 'script_writing',
    lane: 'llm',
    project_id: 1,
    target_type: 'comic_script',
    target_id: 16,
    status: 'running',
    cancel_requested: false,
    error_code: null,
    error_params: {},
    attempt: 1,
    started_at: '2026-10-01T00:00:00Z',
    finished_at: null,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:06Z',
  }
  const extractJob = {
    id: 603,
    kind: 'character_extraction',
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
    updated_at: '2026-10-01T00:00:07Z',
  }
  const jobsById = { 601: { ...planJob, status: 'succeeded' }, 602: writeJob, 603: { ...extractJob, status: 'succeeded' } }
  const store = storeWith(
    {
      listJobs: async () => [planJob, writeJob, extractJob],
      getJob: async (id) => jobsById[id],
      getScript: async (id) => ({ id, project_id: 1, title: `第 ${id} 话` }),
    },
    [],
    [],
  )
  await store.refreshActivities()
  const planItem = store.activities.value.find((item) => item.id === 'script-plan-15')
  const writeItem = store.activities.value.find((item) => item.id === 'script-write-16')
  const extractItem = store.activities.value.find((item) => item.id === 'character-extraction-1')
  assert.equal(planItem?.label, '第 15 话')
  assert.equal(planItem?.status, 'succeeded')
  assert.equal(planItem?.route, '/scripts?project_id=1&script_id=15&tab=plan')
  assert.equal(writeItem?.label, '第 16 话')
  assert.equal(writeItem?.route, '/scripts?project_id=1&script_id=16&tab=write')
  assert.equal(extractItem?.status, 'succeeded')
  assert.equal(helpers.activityRoute(extractItem), '/outline?project_id=1&tab=characters')
})

test('deriveActivityFromJob preserves suspended status on image_generation recovery guard failures and computes candidate progress', () => {
  assert.equal(
    helpers.taskProgressPercent({ completed: 0, total: 2, completed_candidates: 1, total_candidates: 4 }),
    25,
  )
  const guardJob = {
    id: 777,
    kind: 'image_generation',
    lane: 'render',
    project_id: 1,
    target_type: 'generation_task',
    target_id: 401,
    status: 'failed',
    cancel_requested: false,
    error_code: 'image_generation.batch_busy',
    error_params: {},
    attempt: 1,
    started_at: '2026-10-01T00:00:00Z',
    finished_at: '2026-10-01T00:00:05Z',
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:05Z',
  }
  const storedSuspended = {
    id: 'image-generation-401',
    kind: 'imageGeneration',
    label: '#401',
    status: 'suspended',
    progress: 50,
    route: '/image-generation?project_id=1&script_id=11&batch_id=401&tab=results',
    projectId: 1,
    jobId: 777,
    scriptId: 11,
    batchId: 401,
    updatedAt: '2026-10-01T00:00:04Z',
  }
  const derivedSuspended = helpers.deriveActivityFromJob(guardJob, null, storedSuspended)
  assert.equal(derivedSuspended.status, 'suspended')

  const derivedFromRunning = helpers.deriveActivityFromJob(guardJob, null, {
    ...storedSuspended,
    status: 'running',
  })
  assert.equal(derivedFromRunning.status, 'suspended')

  const derivedFailed = helpers.deriveActivityFromJob(guardJob, null, {
    ...storedSuspended,
    status: 'failed',
  })
  assert.equal(derivedFailed.status, 'failed')
})

test('refreshActivities prunes 404 or deleted stored activities from localStorage while keeping 5xx and network failures', async () => {
  const counts = {
    job5001: 0,
    job5002: 0,
    job5009: 0,
    script101: 0,
    script102: 0,
    ref801: 0,
    ref802: 0,
    batches101: 0,
    batches202: 0,
    compilations101: 0,
    eval601: 0,
  }
  let ApiErrorCtor
  const notFound = (code) => new ApiErrorCtor('Not found', { status: 404, code })
  const serverError = () => new ApiErrorCtor('Internal error', { status: 500, code: 'internal_error' })

  const store = storeWith(
    {
      listJobs: async () => [],
      getJob: async (id) => {
        if (id === 5001) {
          counts.job5001++
          throw notFound('job.not_found')
        }
        if (id === 5002) {
          counts.job5002++
          return {
            id: 5002,
            kind: 'script_writing',
            lane: 'llm',
            project_id: 1,
            target_type: 'comic_script',
            target_id: 102,
            status: 'succeeded',
            cancel_requested: false,
            error_code: null,
            error_params: {},
            attempt: 1,
            started_at: '2026-10-01T00:00:00Z',
            finished_at: '2026-10-01T00:01:00Z',
            created_at: '2026-10-01T00:00:00Z',
            updated_at: '2026-10-01T00:01:00Z',
          }
        }
        if (id === 5009) {
          counts.job5009++
          throw notFound('job.not_found')
        }
        throw new Error(`Unexpected job ${id}`)
      },
      getScript: async (id) => {
        if (id === 101) {
          counts.script101++
          throw notFound('script.not_found')
        }
        if (id === 102) {
          counts.script102++
          throw notFound('script.not_found')
        }
        throw new Error(`Unexpected script ${id}`)
      },
      getReferenceTask: async (id) => {
        if (id === 801) {
          counts.ref801++
          throw notFound('reference_generation.task_not_found')
        }
        if (id === 802) {
          counts.ref802++
          throw serverError()
        }
        throw new Error(`Unexpected ref ${id}`)
      },
      listGenerationBatches: async (scriptId) => {
        if (scriptId === 101) {
          counts.batches101++
          throw notFound('script.not_found')
        }
        if (scriptId === 202) {
          counts.batches202++
          return []
        }
        throw new Error(`Unexpected batches ${scriptId}`)
      },
      listImageSpecCompilations: async (scriptId) => {
        if (scriptId === 101) {
          counts.compilations101++
          throw notFound('script.not_found')
        }
        throw new Error(`Unexpected compilations ${scriptId}`)
      },
      getConsistencyEvaluation: async (id) => {
        if (id === 601) {
          counts.eval601++
          throw new Error('Network unreachable')
        }
        throw new Error(`Unexpected eval ${id}`)
      },
    },
    [
      activity({
        id: 'script-plan-101',
        kind: 'scriptPlan',
        scriptId: 101,
        jobId: 5001,
        characterId: undefined,
        referenceTaskId: undefined,
        route: '/scripts?project_id=1&script_id=101&tab=plan',
      }),
      activity({
        id: 'script-write-102',
        kind: 'scriptWrite',
        scriptId: 102,
        jobId: 5002,
        characterId: undefined,
        referenceTaskId: undefined,
        route: '/scripts?project_id=1&script_id=102&tab=write',
      }),
      activity({
        id: 'reference-image-801',
        kind: 'referenceImage',
        referenceTaskId: 801,
        route: '/visual-settings?project_id=1&reference_task_id=801&tab=references',
      }),
      activity({
        id: 'image-generation-901',
        kind: 'imageGeneration',
        scriptId: 101,
        batchId: 901,
        characterId: undefined,
        referenceTaskId: undefined,
        route: '/image-generation?project_id=1&script_id=101&batch_id=901&tab=results',
      }),
      activity({
        id: 'image-generation-902',
        kind: 'imageGeneration',
        scriptId: 202,
        batchId: 902,
        characterId: undefined,
        referenceTaskId: undefined,
        route: '/image-generation?project_id=1&script_id=202&batch_id=902&tab=results',
      }),
      activity({
        id: 'image-spec-701',
        kind: 'imageSpec',
        scriptId: 101,
        compilationId: 701,
        characterId: undefined,
        referenceTaskId: undefined,
        route: '/image-specs?project_id=1&script_id=101&compilation_id=701&tab=results',
      }),
      activity({
        id: 'character-extraction-9',
        kind: 'characterExtraction',
        jobId: 5009,
        characterId: undefined,
        referenceTaskId: undefined,
        route: '/outline?project_id=1&tab=characters',
      }),
      activity({
        id: 'reference-image-802',
        kind: 'referenceImage',
        referenceTaskId: 802,
        route: '/visual-settings?project_id=1&reference_task_id=802&tab=references',
      }),
      activity({
        id: 'consistency-601',
        kind: 'consistencyEvaluation',
        scriptId: 1,
        batchId: 2,
        evaluationTaskId: 601,
        characterId: undefined,
        referenceTaskId: undefined,
        route: '/image-generation?project_id=1&script_id=1&batch_id=2&evaluation_task_id=601&tab=consistency',
      }),
    ],
  )
  ApiErrorCtor = store.ApiError

  await store.refreshActivities()
  await vue.nextTick()

  assert.deepEqual(
    store.activities.value.map((item) => item.id),
    ['reference-image-802', 'consistency-601'],
  )
  assert.equal(store.activities.value[0].refreshFailed, true)
  assert.equal(store.activities.value[1].refreshFailed, true)
  assert.deepEqual(
    store.readPersisted().map((item) => item.id),
    ['reference-image-802', 'consistency-601'],
  )

  // 二次刷新不再对已清理的 404 目标发请求，仅重试暂态失败项
  await store.refreshActivities()
  assert.equal(counts.job5001, 1)
  assert.equal(counts.job5002, 1)
  assert.equal(counts.job5009, 1)
  assert.equal(counts.script101, 1)
  assert.equal(counts.script102, 1)
  assert.equal(counts.ref801, 1)
  assert.equal(counts.batches101, 1)
  assert.equal(counts.batches202, 1)
  assert.equal(counts.compilations101, 1)
  assert.equal(counts.ref802, 2)
  assert.equal(counts.eval601, 2)
})

test('removeScriptActivities clears persisted and job-backed activities for a deleted script only', () => {
  const activeJobForScript10 = {
    id: 701,
    kind: 'script_planning',
    lane: 'llm',
    project_id: 1,
    target_type: 'comic_script',
    target_id: 10,
    status: 'succeeded',
    cancel_requested: false,
    error_code: null,
    error_params: {},
    attempt: 1,
    started_at: '2026-10-01T00:00:00Z',
    finished_at: '2026-10-01T00:01:00Z',
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:01:00Z',
  }
  const store = storeWith(
    {},
    [
      activity({
        id: 'script-plan-10',
        kind: 'scriptPlan',
        scriptId: 10,
        jobId: 701,
        characterId: undefined,
        referenceTaskId: undefined,
        route: '/scripts?project_id=1&script_id=10&tab=plan',
      }),
      activity({
        id: 'image-generation-3',
        kind: 'imageGeneration',
        batchId: 3,
        characterId: undefined,
        referenceTaskId: undefined,
        route: '/image-generation?project_id=1&script_id=10&batch_id=3&tab=results',
      }),
      activity({
        id: 'script-write-11',
        kind: 'scriptWrite',
        scriptId: 11,
        jobId: 702,
        characterId: undefined,
        referenceTaskId: undefined,
        route: '/scripts?project_id=1&script_id=11&tab=write',
      }),
      activity({
        id: 'character-extraction-1',
        kind: 'characterExtraction',
        jobId: 703,
        characterId: undefined,
        referenceTaskId: undefined,
        route: '/outline?project_id=1&tab=characters',
      }),
    ],
    [activeJobForScript10],
  )

  store.removeScriptActivities(10)

  assert.deepEqual(
    store.activities.value.map((item) => item.id),
    ['script-write-11', 'character-extraction-1'],
  )
})

test('refreshActivities cleans legacy unscoped 422 reference activities and backfills job-backed ones', async () => {
  const counts = { refLegacyNoJob: 0, refLegacyWithJob: 0, refScoped: 0, job8801: 0 }
  let ApiErrorCtor
  const unprocessable = () => new ApiErrorCtor('Missing drawing_version_id', { status: 422 })

  const store = storeWith(
    {
      listJobs: async () => [],
      getReferenceTask: async (id) => {
        if (id === 901) {
          counts.refLegacyNoJob++
          throw unprocessable()
        }
        if (id === 902) {
          counts.refLegacyWithJob++
          throw unprocessable()
        }
        if (id === 903) {
          counts.refScoped++
          throw unprocessable()
        }
        throw new Error(`Unexpected ref ${id}`)
      },
      getJob: async (id) => {
        if (id === 8801) {
          counts.job8801++
          return {
            id: 8801,
            kind: 'reference_generation',
            lane: 'render',
            project_id: 1,
            drawing_version_id: 42,
            target_type: 'reference_generation_task',
            target_id: 902,
            status: 'succeeded',
            cancel_requested: false,
            error_code: null,
            error_params: {},
            attempt: 1,
            started_at: '2026-10-01T00:00:00Z',
            finished_at: '2026-10-01T00:01:00Z',
            created_at: '2026-10-01T00:00:00Z',
            updated_at: '2026-10-01T00:01:00Z',
          }
        }
        throw new Error(`Unexpected job ${id}`)
      },
    },
    [
      activity({
        id: 'reference-image-901',
        kind: 'referenceImage',
        referenceTaskId: 901,
        route: '/visual-settings?project_id=1&reference_task_id=901&tab=references',
      }),
      activity({
        id: 'reference-image-902',
        kind: 'referenceImage',
        referenceTaskId: 902,
        jobId: 8801,
        route: '/visual-settings?project_id=1&reference_task_id=902&tab=references',
      }),
    ],
  )
  ApiErrorCtor = store.ApiError

  await store.refreshActivities()
  await vue.nextTick()

  assert.deepEqual(
    store.activities.value.map((item) => item.id),
    ['reference-image-902'],
  )
  assert.equal(store.activities.value[0].status, 'succeeded')
  assert.equal(store.activities.value[0].drawingVersionId, 42)
  assert.equal(store.activities.value[0].refreshFailed, false)
  assert.deepEqual(
    store.readPersisted().map((item) => item.id),
    ['reference-image-902'],
  )

  // 二次刷新：901 已被清理不再请求，902 已带 drawingVersionId 走全局 job 刷新而不触发 422
  await store.refreshActivities()
  assert.equal(counts.refLegacyNoJob, 1)
  assert.equal(counts.refLegacyWithJob, 1)
  assert.equal(counts.job8801, 2)
})
