const assert = require('node:assert/strict')
const test = require('node:test')
const { createSrcLoader } = require('./helpers/ts-runtime.cjs')

const loader = createSrcLoader({})
const promptBatchRun = loader.load('runs/referencePromptBatch.ts')
const outlineSnapshotRun = loader.load('runs/outlineSnapshot.ts')
const activityHelpers = loader.load('utils/workspaceActivity.ts')

const makeJob = (overrides = {}) => ({
  id: 900,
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
  started_at: '2026-12-12T00:00:00Z',
  finished_at: null,
  created_at: '2026-12-12T00:00:00Z',
  updated_at: '2026-12-12T00:00:00Z',
  ...overrides,
})

test('referencePromptBatch reducer handles accepted, running/succeeded/failed items, replay idempotency, and done', () => {
  let state = promptBatchRun.createReferencePromptBatchRunState(1, 0)
  assert.equal(state.done, false)

  state = promptBatchRun.reduceReferencePromptBatchEvent(state, {
    type: 'progress',
    seq: 1,
    data: { kind: 'accepted', project_id: 1, total: 2, completed: 0, failed: 0, concurrency: 5 },
  })
  assert.equal(state.status, 'running')
  assert.equal(state.total, 2)
  assert.equal(state.concurrency, 5)

  state = promptBatchRun.reduceReferencePromptBatchEvent(state, {
    type: 'progress',
    seq: 2,
    data: { kind: 'item', project_id: 1, index: 0, status: 'running', completed: 0, failed: 0, total: 2 },
  })
  assert.equal(state.itemsByIndex[0].status, 'running')

  const preview = {
    prompt_type: 'natural_language',
    prompts: { identity_face: { positive: 'Portrait', negative: '' } },
    visual_profiles: [],
  }
  state = promptBatchRun.reduceReferencePromptBatchEvent(state, {
    type: 'progress',
    seq: 3,
    data: { kind: 'item', project_id: 1, index: 0, status: 'succeeded', preview, completed: 1, failed: 0, total: 2 },
  })
  assert.equal(state.completed, 1)
  assert.equal(state.percentage, 50)
  assert.deepEqual(state.itemsByIndex[0].preview, preview)

  // 重复 seq 重放幂等忽略
  const replayed = promptBatchRun.reduceReferencePromptBatchEvent(state, {
    type: 'progress',
    seq: 3,
    data: { kind: 'item', project_id: 1, index: 0, status: 'failed', error_code: 'stale', completed: 99, total: 2 },
  })
  assert.strictEqual(replayed, state)

  state = promptBatchRun.reduceReferencePromptBatchEvent(state, {
    type: 'progress',
    seq: 4,
    data: {
      kind: 'item',
      project_id: 1,
      index: 1,
      status: 'failed',
      error_code: 'reference.owner_invalid',
      error_params: { owner: 2 },
      completed: 1,
      failed: 1,
      total: 2,
    },
  })
  assert.equal(state.failed, 1)
  assert.equal(state.percentage, 100)
  assert.equal(state.itemsByIndex[1].errorCode, 'reference.owner_invalid')
  assert.deepEqual(state.itemsByIndex[1].errorParams, { owner: 2 })

  state = promptBatchRun.reduceReferencePromptBatchEvent(state, {
    type: 'done',
    seq: 5,
    data: makeJob({ status: 'failed', error_code: 'reference.owner_invalid' }),
  })
  assert.equal(state.done, true)
  assert.equal(state.status, 'failed')
  assert.equal(state.errorCode, 'reference.owner_invalid')
})

test('outlineSnapshot reducer captures extracting phase, saved outline, status result fallback, and errors', () => {
  let state = outlineSnapshotRun.createOutlineSnapshotRunState(7, 1)
  assert.equal(state.phase, 'idle')

  state = outlineSnapshotRun.reduceOutlineSnapshotEvent(state, {
    type: 'progress',
    seq: 1,
    data: { kind: 'extracting_characters', session_id: 7, project_id: 1, thread_id: 'th-1' },
  })
  assert.equal(state.status, 'running')
  assert.equal(state.phase, 'extracting_characters')
  assert.equal(state.threadId, 'th-1')

  const outline = {
    version_id: 42,
    version_no: 2,
    outline: '# 更新后的故事',
    status: 'active',
    created_at: '2026-12-12T00:00:00Z',
    confirmed_at: null,
    characters: [],
  }
  state = outlineSnapshotRun.reduceOutlineSnapshotEvent(state, {
    type: 'progress',
    seq: 2,
    data: { kind: 'outline_saved', session_id: 7, project_id: 1, thread_id: 'th-1', outline },
  })
  assert.equal(state.phase, 'saved')
  assert.equal(state.savedOutline.version_id, 42)

  // 重复 seq 重放保持引用不变
  assert.strictEqual(
    outlineSnapshotRun.reduceOutlineSnapshotEvent(state, {
      type: 'progress',
      seq: 2,
      data: { kind: 'extracting_characters' },
    }),
    state,
  )

  state = outlineSnapshotRun.reduceOutlineSnapshotEvent(state, {
    type: 'done',
    seq: 3,
    data: makeJob({
      kind: 'outline_snapshot',
      target_type: 'conversation_session',
      target_id: 7,
      status: 'succeeded',
    }),
  })
  assert.equal(state.done, true)
  assert.equal(state.status, 'succeeded')
  assert.equal(state.errorCode, null)

  // 若只收到终态 status 里的 result.outline（跳过中间 progress），也能还原 savedOutline
  let fallbackState = outlineSnapshotRun.createOutlineSnapshotRunState(7, 1)
  fallbackState = outlineSnapshotRun.reduceOutlineSnapshotEvent(fallbackState, {
    type: 'status',
    seq: 1,
    data: { status: 'succeeded', result: { session_id: 7, project_id: 1, thread_id: 'th-1', outline } },
  })
  assert.equal(fallbackState.savedOutline.version_id, 42)
  assert.equal(fallbackState.phase, 'saved')
})

test('workspaceActivity maps reference_prompt_batch and outline_snapshot to routes and activityCenter kinds', () => {
  const promptBatchJob = makeJob({
    id: 910,
    kind: 'reference_prompt_batch',
    project_id: 3,
    target_type: 'comic_project',
    target_id: 3,
    status: 'running',
  })
  const promptActivity = activityHelpers.deriveActivityFromJob(promptBatchJob, {
    completed: 3,
    failed: 1,
    total: 8,
  })
  assert.equal(promptActivity.kind, 'referencePromptBatch')
  assert.equal(promptActivity.id, 'reference-prompt-batch-3')
  assert.equal(promptActivity.progress, 50)
  assert.equal(activityHelpers.hasExactActivityLocation(promptActivity), true)
  assert.equal(activityHelpers.activityRoute(promptActivity), '/visual-settings?project_id=3&tab=references')

  const outlineJob = makeJob({
    id: 911,
    kind: 'outline_snapshot',
    project_id: 3,
    target_type: 'conversation_session',
    target_id: 15,
    status: 'queued',
  })
  const outlineActivity = activityHelpers.deriveActivityFromJob(outlineJob, null)
  assert.equal(outlineActivity.kind, 'outlineSnapshot')
  assert.equal(outlineActivity.id, 'outline-snapshot-15')
  assert.equal(outlineActivity.sessionId, 15)
  assert.equal(outlineActivity.status, 'pending')
  assert.equal(activityHelpers.hasExactActivityLocation(outlineActivity), true)
  assert.equal(activityHelpers.activityRoute(outlineActivity), '/outline?project_id=3&session_id=15')
})

test('activityCenter refreshes referencePromptBatch and outlineSnapshot jobs via jobsStore.refreshJob', async () => {
  const vue = require('vue')
  let jobsSingleton = null
  const jobSnapshots = {
    910: makeJob({
      id: 910,
      kind: 'reference_prompt_batch',
      project_id: 3,
      target_type: 'comic_project',
      target_id: 3,
      status: 'succeeded',
      updated_at: '2026-12-12T00:05:00Z',
    }),
    911: makeJob({
      id: 911,
      kind: 'outline_snapshot',
      project_id: 3,
      target_type: 'conversation_session',
      target_id: 15,
      status: 'failed',
      error_code: 'outline.characters_invalid',
      updated_at: '2026-12-12T00:06:00Z',
    }),
  }
  const storage = new Map()
  const mockLoader = createSrcLoader(
    {
      '@/api/jobs': {
        isActiveJobStatus: (s) => s === 'queued' || s === 'running',
        isTerminalJobStatus: (s) => s === 'succeeded' || s === 'failed' || s === 'suspended',
        listJobs: async () => [],
        getJob: async (id) => jobSnapshots[id],
        suspendJob: async () => { throw new Error('unused') },
        jobEventsUrl: (id) => `/api/jobs/${id}/events`,
      },
      '@/api/scripts': { getScriptTask: async () => { throw new Error('unused') } },
      '@/api/references': { getReferenceTask: async () => { throw new Error('unused') } },
      '@/api/imageGeneration': {
        listGenerationBatches: async () => { throw new Error('unused') },
        getGenerationBatch: async () => { throw new Error('unused') },
      },
      '@/api/imageSpecs': {
        listImageSpecCompilations: async () => { throw new Error('unused') },
        getImageSpecCompilation: async () => { throw new Error('unused') },
      },
      '@/api/consistencyEvaluation': { getConsistencyEvaluation: async () => { throw new Error('unused') } },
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
  const jobsStore = mockLoader.load('stores/jobs.ts').useJobsStore()
  jobsStore.upsertJobs([
    { ...jobSnapshots[910], status: 'running', updated_at: '2026-12-12T00:01:00Z' },
    { ...jobSnapshots[911], status: 'queued', updated_at: '2026-12-12T00:01:00Z' },
  ])
  const activityStore = mockLoader.load('stores/activityCenter.ts').useActivityCenterStore()
  assert.equal(activityStore.activities.value.length, 2)
  await activityStore.refreshActivities()
  const byId = Object.fromEntries(activityStore.activities.value.map((item) => [item.id, item]))
  assert.equal(byId['reference-prompt-batch-3'].status, 'succeeded')
  assert.equal(byId['reference-prompt-batch-3'].progress, 100)
  assert.equal(byId['outline-snapshot-15'].status, 'failed')
  assert.equal(vue.isRef(activityStore.activities), true)
})

test('OutlineWorkspaceView attaches snapshot_job from streamOutlineChat once and appends saved version', async () => {
  const fs = require('node:fs')
  const path = require('node:path')
  const Module = require('node:module')
  const vue = require('vue')
  const ts = require('typescript')
  const { parse, compileScript } = require('@vue/compiler-sfc')

  const file = path.resolve(__dirname, '../src/views/OutlineWorkspaceView.vue')
  const compiled = ts.transpileModule(
    compileScript(parse(fs.readFileSync(file, 'utf8')).descriptor, { id: 'outline-view-test' }).content,
    { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } },
  ).outputText

  const attachedJobs = []
  const activities = []
  const errorMessages = []
  let useJobOptions = null
  const isActiveRef = vue.ref(false)
  const snapshotJobPayload = makeJob({
    id: 950,
    kind: 'outline_snapshot',
    project_id: 1,
    target_type: 'conversation_session',
    target_id: 12,
    status: 'queued',
  })
  const savedVersion = {
    version_id: 55,
    version_no: 2,
    outline: '# 新版本大纲',
    status: 'active',
    created_at: '2026-12-12T00:02:00Z',
    confirmed_at: null,
    characters: [],
  }

  const selectedProjectId = vue.ref(1)
  const projects = vue.ref([{ id: 1, title: '雾港故事' }])
  const loadingProjects = vue.ref(false)
  let mountedHook = null
  let unmountedHook = null

  const runtime = new Module(file, module)
  runtime.require = (id) =>
    ({
      vue: {
        ...vue,
        onMounted: (fn) => { mountedHook = fn },
        onBeforeUnmount: (fn) => { unmountedHook = fn },
      },
      'element-plus': { ElMessage: { success() {}, error(msg) { errorMessages.push(msg) } } },
      pinia: { storeToRefs: (s) => s },
      'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
      'vue-router': { useRoute: () => ({ query: { project_id: '1' } }), useRouter: () => ({ replace: async () => {} }) },
      '@/components/outline/ConversationPanel.vue': {},
      '@/components/outline/OutlinePanel.vue': {},
      '@/components/outline/outlineUi': loader.load('components/outline/outlineUi.ts'),
      '@/components/jobs/JobInlineBanner.vue': {},
      '@/components/layout/ProjectManagerDialog.vue': {},
      '@/components/workspace/EmptyGuidance.vue': {},
      '@/components/workspace/StageStatusStrip.vue': {},
      '@/components/workspace/WorkspaceContextBar.vue': {},
      '@/api/settings': {
        listLLMConfigs: async () => ({
          items: [
            {
              id: 1,
              name: 'Default',
              provider: 'deepseek',
              base_url: '',
              model_names: ['deepseek-chat'],
              default_model: 'deepseek-chat',
              api_key: 'sk-test',
              api_key_set: true,
              is_active: true,
              updated_at: '2026-12-12T00:00:00Z',
            },
          ],
          active_config_id: 1,
        }),
      },
      '@/api/errors': { ApiError: Error, apiErrorMessage: (e, _t, fb) => e?.code || e?.message || fb },
      '@/api/outline': {
        resolveOutlineSession: async () => ({
          session_id: 12,
          project_id: 1,
          thread_id: 'thread-12',
          purpose: 'outline',
          outline_versions: [],
          messages: [],
        }),
        confirmOutlineVersion: async () => savedVersion,
        streamOutlineChat: async ({ onToken, onSnapshotJob, onDone }) => {
          onToken('已更新大纲')
          onSnapshotJob(snapshotJobPayload)
          onDone('thread-12', snapshotJobPayload)
        },
      },
      '@/runs/outlineSnapshot': outlineSnapshotRun,
      '@/utils/workspaceActivity': activityHelpers,
      '@/stores/projectContext': {
        useProjectContextStore: () => ({ selectedProjectId, projects, loadingProjects, refreshProjects: async () => {} }),
      },
      '@/stores/jobs': {
        useJobsStore: () => ({ upsertJob: () => {} }),
      },
      '@/stores/activityCenter': {
        useActivityCenterStore: () => ({ upsertActivity: (item) => activities.push(item) }),
      },
      '@/composables/useJob': {
        useJob: (_targetType, _targetId, options) => {
          useJobOptions = options
          return {
            isActive: isActiveRef,
            attach: (job) => {
              attachedJobs.push(job)
              isActiveRef.value = true
            },
            suspend: async () => { isActiveRef.value = false },
          }
        },
      },
    }[id] || require(id))

  runtime._compile(compiled, file)
  const scope = vue.effectScope()
  const state = scope.run(() => runtime.exports.default.setup({}, { emit() {}, expose() {} }))
  try {
    await mountedHook()
    assert.equal(state.sessionId.value, 12)
    await state.sendMessage('新增主角设定')
    // 即使 snapshot_job 事件与 done 帧同时携带同一个 job，attach 也只触发一次
    assert.equal(attachedJobs.length, 1)
    assert.equal(attachedJobs[0].id, 950)
    assert.equal(activities.length, 1)
    assert.equal(activities[0].kind, 'outlineSnapshot')
    assert.equal(state.snapshotSaving.value, true)
    assert.equal(state.isDisabled.value, true)

    // 模拟后台 outline_snapshot 推送 outline_saved 并完成
    useJobOptions.onEvent(
      {
        type: 'progress',
        seq: 1,
        data: { kind: 'outline_saved', session_id: 12, project_id: 1, outline: savedVersion },
      },
      snapshotJobPayload,
    )
    isActiveRef.value = false
    useJobOptions.onDone({ ...snapshotJobPayload, status: 'succeeded' }, { savedOutline: savedVersion })
    assert.equal(state.versions.value.length, 1)
    assert.equal(state.versions.value[0].version_id, 55)
    assert.equal(state.versions.value[0].outline, '# 新版本大纲')
    assert.equal(errorMessages.length, 0)
  } finally {
    unmountedHook?.()
    scope.stop()
  }
})

test('useJob.attach replays persisted job_event stream even when submitted job is already terminal, and discoverActiveOnly skips historical failures', async () => {
  const vue = require('vue')
  const { createFakeEventSource } = require('./helpers/ts-runtime.cjs')
  const { FakeEventSource, instances } = createFakeEventSource()
  const originalEventSource = global.EventSource
  global.EventSource = FakeEventSource

  const listCalls = []
  let jobsSingleton = null
  const envLoader = createSrcLoader({
    '@/api/jobs': {
      isActiveJobStatus: (s) => s === 'queued' || s === 'running',
      isTerminalJobStatus: (s) => s === 'succeeded' || s === 'failed' || s === 'suspended',
      listJobs: async (query) => {
        listCalls.push(query)
        return []
      },
      getJob: async () => { throw new Error('unused') },
      suspendJob: async () => { throw new Error('unused') },
      jobEventsUrl: (id, lastSeq) => (lastSeq ? `/api/jobs/${id}/events?last_event_id=${lastSeq}` : `/api/jobs/${id}/events`),
    },
    pinia: {
      defineStore: (_name, setup) => () => {
        if (!jobsSingleton) jobsSingleton = setup()
        return jobsSingleton
      },
    },
  })
  const { useJobsStore } = envLoader.load('stores/jobs.ts')
  const { useJob } = envLoader.load('composables/useJob.ts')
  const jobsStore = useJobsStore()

  const scope = vue.effectScope()
  const seenEvents = []
  const doneJobs = []
  try {
    const handle = scope.run(() =>
      useJob('comic_project', () => 1, {
        reducer: promptBatchRun.reduceReferencePromptBatchEvent,
        initialState: () => promptBatchRun.createReferencePromptBatchRunState(1),
        autoDiscover: true,
        discoverActiveOnly: true,
        onEvent: (event) => seenEvents.push(event),
        onDone: (job) => doneJobs.push(job),
      }),
    )
    await Promise.resolve()
    await Promise.resolve()
    // discoverActiveOnly=true 只查询 active=true，不会因历史失败任务误触发 onDone
    assert.equal(listCalls.length, 1)
    assert.equal(listCalls[0].active, true)
    assert.equal(doneJobs.length, 0)

    // 模拟 mock_workspace_api / 缓存秒完场景：202 返回时 job.status 已是 succeeded
    const terminalJob = makeJob({ id: 5001, status: 'succeeded' })
    jobsStore.upsertJob(terminalJob)
    handle.attach(terminalJob)

    assert.equal(instances.length, 1)
    assert.equal(instances[0].url, '/api/jobs/5001/events')

    const preview = {
      prompt_type: 'natural_language',
      prompts: { identity_face: { positive: 'Portrait.', negative: '' } },
      visual_profiles: [],
    }
    instances[0].emitEvent(
      'progress',
      { kind: 'item', project_id: 1, index: 0, status: 'succeeded', preview, completed: 1, failed: 0, total: 1 },
      1,
    )
    instances[0].emitEvent('done', terminalJob, 1)

    assert.equal(seenEvents.some((ev) => ev.type === 'progress' && ev.data.preview?.prompts?.identity_face?.positive === 'Portrait.'), true)
    assert.equal(doneJobs.length, 1)
    assert.equal(doneJobs[0].status, 'succeeded')
    assert.equal(instances[0].closed, true)
  } finally {
    scope.stop()
    global.EventSource = originalEventSource
  }
})
