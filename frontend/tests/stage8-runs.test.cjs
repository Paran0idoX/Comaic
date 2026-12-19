const assert = require('node:assert/strict')
const test = require('node:test')
const { createSrcLoader } = require('./helpers/ts-runtime.cjs')

const loader = createSrcLoader({})
const promptBatchRun = loader.load('runs/referencePromptBatch.ts')
const extractionRun = loader.load('runs/characterExtraction.ts')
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

test('characterExtraction reducer captures extracting phase, diff proposal, status result fallback, replay idempotency, and errors', () => {
  let state = extractionRun.createCharacterExtractionRunState(1)
  assert.equal(state.phase, 'idle')

  state = extractionRun.reduceCharacterExtractionEvent(state, {
    type: 'progress',
    seq: 1,
    data: { kind: 'extracting_characters', project_id: 1, outline_version_id: 42 },
  })
  assert.equal(state.status, 'running')
  assert.equal(state.phase, 'extracting_characters')
  assert.equal(state.outlineVersionId, 42)

  const proposal = {
    id: 77,
    project_id: 1,
    outline_version_id: 42,
    job_id: 911,
    status: 'pending',
    items: [
      {
        change_type: 'added',
        character_key: 'lin_xia',
        existing_character_id: null,
        current: null,
        extracted: {
          character_key: 'lin_xia',
          name: '林夏',
          role: '主角',
          background: '机械师',
          appearance: '黑色短发',
          negative_constraints: '',
          default_hairstyle: '短发',
          default_clothing: '蓝工装',
          default_accessories: '',
          default_color_palette: '冷蓝',
        },
        changed_fields: [],
      },
    ],
    created_at: '2026-12-12T00:00:00Z',
    updated_at: '2026-12-12T00:00:00Z',
  }
  state = extractionRun.reduceCharacterExtractionEvent(state, {
    type: 'progress',
    seq: 2,
    data: { kind: 'extraction_ready', project_id: 1, outline_version_id: 42, proposal },
  })
  assert.equal(state.phase, 'ready')
  assert.equal(state.proposal?.id, 77)
  assert.equal(state.proposal?.items.length, 1)

  // 重复 seq 重放保持引用不变
  assert.strictEqual(
    extractionRun.reduceCharacterExtractionEvent(state, {
      type: 'progress',
      seq: 2,
      data: { kind: 'extracting_characters' },
    }),
    state,
  )

  state = extractionRun.reduceCharacterExtractionEvent(state, {
    type: 'done',
    seq: 3,
    data: makeJob({
      id: 911,
      kind: 'character_extraction',
      target_type: 'comic_project',
      target_id: 1,
      status: 'succeeded',
    }),
  })
  assert.equal(state.done, true)
  assert.equal(state.status, 'succeeded')
  assert.equal(state.errorCode, null)

  // 若只收到终态 status 里的 result.proposal（跳过中间 progress），也能还原 proposal
  let fallbackState = extractionRun.createCharacterExtractionRunState(1)
  fallbackState = extractionRun.reduceCharacterExtractionEvent(fallbackState, {
    type: 'status',
    seq: 1,
    data: { status: 'succeeded', result: { project_id: 1, proposal } },
  })
  assert.equal(fallbackState.proposal?.id, 77)
  assert.equal(fallbackState.phase, 'ready')

  // 失败时保留错误码与参数
  let failedState = extractionRun.createCharacterExtractionRunState(1)
  failedState = extractionRun.reduceCharacterExtractionEvent(failedState, {
    type: 'error',
    seq: 1,
    data: { error_code: 'outline.characters_invalid', error_params: { field: 'name' } },
  })
  failedState = extractionRun.reduceCharacterExtractionEvent(failedState, {
    type: 'done',
    seq: 2,
    data: makeJob({
      id: 912,
      kind: 'character_extraction',
      target_type: 'comic_project',
      target_id: 1,
      status: 'failed',
      error_code: 'outline.characters_invalid',
    }),
  })
  assert.equal(failedState.status, 'failed')
  assert.equal(failedState.errorCode, 'outline.characters_invalid')
  assert.deepEqual(failedState.errorParams, { field: 'name' })
})

test('workspaceActivity maps reference_prompt_batch and character_extraction to routes and activityCenter kinds', () => {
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

  const extractJob = makeJob({
    id: 911,
    kind: 'character_extraction',
    project_id: 3,
    target_type: 'comic_project',
    target_id: 3,
    status: 'queued',
  })
  const extractActivity = activityHelpers.deriveActivityFromJob(extractJob, null)
  assert.equal(extractActivity.kind, 'characterExtraction')
  assert.equal(extractActivity.id, 'character-extraction-3')
  assert.equal(extractActivity.status, 'pending')
  assert.equal(activityHelpers.hasExactActivityLocation(extractActivity), true)
  assert.equal(activityHelpers.activityRoute(extractActivity), '/outline?project_id=3&tab=characters')
})

test('activityCenter refreshes referencePromptBatch and characterExtraction jobs via jobsStore.refreshJob', async () => {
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
      kind: 'character_extraction',
      project_id: 3,
      target_type: 'comic_project',
      target_id: 3,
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
      '@/api/scripts': { getScript: async () => { throw new Error('unused') } },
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
  assert.equal(byId['character-extraction-3'].status, 'failed')
  assert.equal(vue.isRef(activityStore.activities), true)
})

test('OutlineWorkspaceView saves outline synchronously from chat and runs explicit character extraction with Diff drawer', async () => {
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
  const appliedPayloads = []
  let useJobArgs = null
  const isActiveRef = vue.ref(false)
  const extractionJobPayload = makeJob({
    id: 950,
    kind: 'character_extraction',
    project_id: 1,
    target_type: 'comic_project',
    target_id: 1,
    status: 'queued',
  })
  const savedVersion = {
    version_id: 55,
    project_id: 1,
    version_no: 2,
    outline: '# 新版本大纲',
    source: 'ai',
    status: 'active',
    created_at: '2026-12-12T00:02:00Z',
    updated_at: '2026-12-12T00:02:00Z',
    confirmed_at: null,
  }
  const proposal = {
    id: 88,
    project_id: 1,
    outline_version_id: 55,
    job_id: 950,
    status: 'pending',
    items: [
      {
        change_type: 'added',
        character_key: 'hero',
        existing_character_id: null,
        current: null,
        extracted: {
          character_key: 'hero',
          name: '林夏',
          role: '主角',
          background: '',
          appearance: '黑发',
          negative_constraints: '',
          default_hairstyle: '',
          default_clothing: '',
          default_accessories: '',
          default_color_palette: '',
        },
        changed_fields: [],
      },
    ],
    created_at: '2026-12-12T00:02:00Z',
    updated_at: '2026-12-12T00:02:00Z',
  }
  const charactersData = []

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
      'element-plus': {
        ElMessage: { success() {}, info() {}, error(msg) { errorMessages.push(msg) } },
        ElMessageBox: { confirm: async () => {} },
      },
      pinia: { storeToRefs: (s) => s },
      'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
      'vue-router': { useRoute: () => ({ query: { project_id: '1' } }), useRouter: () => ({ replace: async () => {} }) },
      '@/components/outline/CharacterExtractionDiffDrawer.vue': {},
      '@/components/outline/ConversationPanel.vue': {},
      '@/components/outline/AuthorRecords.vue': {},
      '@/components/outline/OutlinePanel.vue': {},
      '@/components/outline/ProjectCharacterDialog.vue': {},
      '@/components/outline/outlineUi': loader.load('components/outline/outlineUi.ts'),
      '@/components/jobs/JobInlineBanner.vue': {},
      '@/components/layout/ProjectManagerDialog.vue': {},
      '@/components/workspace/EmptyGuidance.vue': {},
      '@/components/workspace/OutputLanguageSelect.vue': {},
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
          characters: [],
          pending_extraction: null,
          messages: [],
        }),
        listOutlineVersions: async () => [savedVersion],
        listProjectCharacters: async () => [...charactersData],
        getPendingCharacterExtraction: async () => null,
        createOutlineVersion: async () => savedVersion,
        updateOutlineVersion: async () => savedVersion,
        activateOutlineVersion: async () => savedVersion,
        confirmOutlineVersion: async () => savedVersion,
        createProjectCharacter: async () => ({}),
        updateProjectCharacter: async () => ({}),
        deleteProjectCharacter: async () => undefined,
        getProjectCharacterUsage: async () => ({ id: 1, binding_count: 0, scripts: [] }),
        extractCharactersFromOutline: async () => ({ job: extractionJobPayload }),
        applyCharacterExtraction: async (proposalId, payload) => {
          appliedPayloads.push({ proposalId, payload })
          charactersData.push({ id: 301, project_id: 1, character_key: 'hero', name: '林夏', status: 'active' })
          return { proposal: { ...proposal, status: 'applied' }, characters: [...charactersData] }
        },
        discardCharacterExtraction: async () => ({ ...proposal, status: 'discarded' }),
        streamOutlineChat: async ({ onToken, onOutlineSaved, onDone }) => {
          onToken('已更新大纲')
          onOutlineSaved(savedVersion)
          onDone('thread-12', savedVersion)
        },
      },
      '@/runs/characterExtraction': extractionRun,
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
        useJob: (targetType, _targetId, options) => {
          useJobArgs = { targetType, options }
          return {
            job: vue.ref(null),
            status: vue.ref(null),
            state: vue.ref(extractionRun.createCharacterExtractionRunState(1)),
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
    assert.equal(useJobArgs.targetType, 'comic_project')
    assert.equal(useJobArgs.options.kind, 'character_extraction')

    // 1. 大纲对话直接同步保存新版本，不自动触动角色表
    await state.sendMessage('新增主角设定')
    assert.equal(state.versions.value.length, 1)
    assert.equal(state.versions.value[0].version_id, 55)
    assert.equal(state.versions.value[0].outline, '# 新版本大纲')
    assert.equal(state.characters.value.length, 0)

    // 2. 显式触发角色提取 Job，绑定活动并弹出 Diff 抽屉
    await state.handleTriggerExtraction()
    assert.equal(attachedJobs.length, 1)
    assert.equal(attachedJobs[0].id, 950)
    assert.equal(activities.length, 1)
    assert.equal(activities[0].kind, 'characterExtraction')
    assert.equal(state.extracting.value, true)

    useJobArgs.options.onEvent(
      {
        type: 'progress',
        seq: 1,
        data: { kind: 'extraction_ready', project_id: 1, proposal },
      },
      extractionJobPayload,
    )
    isActiveRef.value = false
    await useJobArgs.options.onDone({ ...extractionJobPayload, status: 'succeeded' }, { proposal })
    assert.equal(state.pendingExtraction.value?.id, 88)
    assert.equal(state.activeOutlineTab.value, 'characters')
    assert.equal(state.diffDrawerVisible.value, true)

    // 3. 确认应用变更后更新角色列表并关闭 Diff 抽屉
    await state.handleApplyProposal(88, { upserts: [proposal.items[0].extracted], archive_character_ids: [] })
    assert.equal(appliedPayloads.length, 1)
    assert.equal(state.diffDrawerVisible.value, false)
    assert.equal(state.characters.value.length, 1)
    assert.equal(state.characters.value[0].name, '林夏')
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
        kind: 'reference_prompt_batch',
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
    // discoverActiveOnly=true 只查询 active=true，并透传 kind 隔离同项目异类 Job
    assert.equal(listCalls.length, 1)
    assert.equal(listCalls[0].active, true)
    assert.equal(listCalls[0].kind, 'reference_prompt_batch')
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
