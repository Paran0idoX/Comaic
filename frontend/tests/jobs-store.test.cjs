const { test } = require('node:test')
const assert = require('node:assert/strict')
const vue = require('vue')
const { createSrcLoader, createFakeEventSource } = require('./helpers/ts-runtime.cjs')

const makeJob = (overrides = {}) => ({
  id: 101,
  kind: 'reference_generation',
  lane: 'render',
  project_id: 1,
  target_type: 'reference_generation_task',
  target_id: 41,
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

const flush = async () => {
  for (let i = 0; i < 8; i++) {
    await vue.nextTick()
    await new Promise((resolve) => setImmediate(resolve))
  }
}

function createJobTestEnv(apiOverrides = {}) {
  const { FakeEventSource, instances } = createFakeEventSource()
  const originalEventSource = global.EventSource
  const originalWindow = global.window
  const windowListeners = new Map()
  global.EventSource = FakeEventSource
  global.window = {
    addEventListener(type, fn) {
      if (!windowListeners.has(type)) windowListeners.set(type, new Set())
      windowListeners.get(type).add(fn)
    },
    removeEventListener(type, fn) {
      windowListeners.get(type)?.delete(fn)
    },
    dispatch(type) {
      for (const fn of Array.from(windowListeners.get(type) ?? [])) {
        windowListeners.get(type)?.delete(fn)
        fn()
      }
    },
  }

  const baseLoader = createSrcLoader()
  const errorsMod = baseLoader.load('api/errors.ts')
  const jobsApiReal = baseLoader.load('api/jobs.ts')
  const jobsApi = {
    ...jobsApiReal,
    listJobs: apiOverrides.listJobs ?? (async () => []),
    getJob: apiOverrides.getJob ?? (async (id) => makeJob({ id })),
    suspendJob: apiOverrides.suspendJob ?? (async (id) => makeJob({ id, status: 'suspended', cancel_requested: true })),
  }

  let singletonStore = null
  const loader = createSrcLoader({
    '@/api/errors': errorsMod,
    '@/api/jobs': jobsApi,
    pinia: {
      defineStore: (_name, setup) => () => {
        if (!singletonStore) singletonStore = setup()
        return singletonStore
      },
    },
  })

  const { useJobsStore } = loader.load('stores/jobs.ts')
  const { useJob, useTargetJobWatchers } = loader.load('composables/useJob.ts')
  const refRun = loader.load('runs/referenceGeneration.ts')
  const evalRun = loader.load('runs/consistencyEvaluation.ts')
  const store = useJobsStore()

  return {
    store,
    useJob,
    useTargetJobWatchers,
    refRun,
    evalRun,
    ApiError: errorsMod.ApiError,
    instances,
    windowListeners,
    jobsApi,
    cleanup() {
      store.disposeAll()
      global.EventSource = originalEventSource
      global.window = originalWindow
    },
  }
}

test('reference generation reducer folds status, progress, error and done purely and idempotently', () => {
  const loader = createSrcLoader()
  const {
    createReferenceGenerationRunState,
    reduceReferenceGenerationEvent,
    applyReferenceRunToTask,
  } = loader.load('runs/referenceGeneration.ts')
  const { reduceJobEvents } = loader.load('runs/types.ts')

  const initial = createReferenceGenerationRunState({
    id: 41,
    status: 'pending',
    progress: { completed: 0, failed: 0, total: 2 },
    error_code: null,
  })
  const events = [
    { type: 'status', seq: 1, data: { status: 'running', attempt: 1 } },
    {
      type: 'progress',
      seq: 2,
      data: {
        task_id: 41,
        run_id: 401,
        candidate_index: 1,
        role: 'identity_face',
        error_code: null,
        progress: { completed: 1, failed: 0, total: 2 },
      },
    },
    // 重复 seq=2 不应重复追加或回退状态
    {
      type: 'progress',
      seq: 2,
      data: {
        task_id: 41,
        run_id: 401,
        candidate_index: 1,
        role: 'identity_face',
        error_code: null,
        progress: { completed: 1, failed: 0, total: 2 },
      },
    },
    {
      type: 'progress',
      seq: 3,
      data: {
        task_id: 41,
        run_id: 402,
        candidate_index: 2,
        role: 'identity_face',
        error_code: 'image_generation.provider_failed',
        progress: { completed: 1, failed: 1, total: 2 },
      },
    },
    { type: 'error', seq: 4, data: { error_code: 'reference_generation.partial_failure', error_params: {} } },
    {
      type: 'done',
      seq: 4, // 后端 done 复用最后一个 seq
      data: makeJob({ status: 'failed', error_code: 'reference_generation.partial_failure' }),
    },
  ]

  const final = reduceJobEvents(initial, events, reduceReferenceGenerationEvent)
  assert.equal(initial.runUpdates.length, 0, '入参状态保持不可变')
  assert.equal(final.status, 'failed')
  assert.equal(final.completed, 1)
  assert.equal(final.failed, 1)
  assert.equal(final.total, 2)
  assert.equal(final.percentage, 100)
  assert.equal(final.runUpdates.length, 2)
  assert.equal(final.errorCode, 'reference_generation.partial_failure')
  assert.equal(final.done, true)

  const mergedTask = applyReferenceRunToTask(
    { id: 41, status: 'pending', progress: { completed: 0, failed: 0, total: 2 }, error_code: null },
    final,
  )
  assert.equal(mergedTask.status, 'failed')
  assert.equal(mergedTask.progress.completed, 1)
  assert.equal(mergedTask.progress.failed, 1)
  assert.equal(mergedTask.error_code, 'reference_generation.partial_failure')

  // 跨任务 ID 不得覆写其他任务
  const untouched = applyReferenceRunToTask(
    { id: 99, status: 'running', progress: { completed: 0, failed: 0, total: 4 }, error_code: null },
    final,
  )
  assert.equal(untouched.status, 'running')
})

test('consistency evaluation reducer maps waiting_comfyui -> vistorybench -> terminal phases cleanly', () => {
  const loader = createSrcLoader()
  const {
    createConsistencyEvaluationRunState,
    reduceConsistencyEvaluationEvent,
    applyConsistencyRunToTask,
  } = loader.load('runs/consistencyEvaluation.ts')

  let state = createConsistencyEvaluationRunState({
    id: 55,
    status: 'pending',
    progress: {},
    error_code: null,
  })
  state = reduceConsistencyEvaluationEvent(state, {
    type: 'status',
    seq: 1,
    data: { status: 'running', attempt: 1 },
  })
  state = reduceConsistencyEvaluationEvent(state, {
    type: 'progress',
    seq: 2,
    data: { task_id: 55, phase: 'waiting_comfyui', completed: 0 },
  })
  assert.equal(state.taskStatus, 'waiting_resource')
  assert.equal(state.phase, 'waiting_comfyui')

  state = reduceConsistencyEvaluationEvent(state, {
    type: 'progress',
    seq: 3,
    data: { task_id: 55, phase: 'vistorybench', completed: 0, total: 2, comfyui: { released: true } },
  })
  assert.equal(state.taskStatus, 'running')
  assert.equal(state.phase, 'vistorybench')
  assert.equal(state.total, 2)
  assert.equal(state.percentage, 0)

  state = reduceConsistencyEvaluationEvent(state, {
    type: 'progress',
    seq: 4,
    data: { task_id: 55, phase: 'completed', completed_tracks: 2, total_tracks: 2 },
  })
  assert.equal(state.percentage, 100)

  state = reduceConsistencyEvaluationEvent(state, {
    type: 'done',
    seq: 4,
    data: makeJob({
      id: 202,
      kind: 'consistency_evaluation',
      lane: 'eval',
      target_type: 'consistency_evaluation_task',
      target_id: 55,
      status: 'succeeded',
    }),
  })
  assert.equal(state.done, true)
  assert.equal(state.taskStatus, 'succeeded')

  const updated = applyConsistencyRunToTask(
    { id: 55, status: 'pending', progress: {}, error_code: null },
    state,
  )
  assert.equal(updated.status, 'succeeded')
  assert.equal(updated.progress.phase, 'completed')
  assert.equal(updated.progress.completed_tracks, 2)
})

test('stores/jobs shares a ref-counted EventSource, resumes from last_event_id and delivers done reusing last_seq', () => {
  const env = createJobTestEnv()
  try {
    const job = makeJob({ id: 101, status: 'queued' })
    env.store.upsertJob(job)

    const seenA = []
    const seenB = []
    const unsubA = env.store.subscribe(101, { onEvent: (ev) => seenA.push(ev.type) })
    const unsubB = env.store.subscribe(101, { onEvent: (ev) => seenB.push(ev.type) })
    assert.equal(env.instances.length, 1, '两个订阅者共享同一 EventSource')
    assert.equal(env.instances[0].url, '/api/jobs/101/events')

    env.instances[0].emitOpen()
    env.instances[0].emitEvent('status', { status: 'running', attempt: 1 }, 1)
    env.instances[0].emitEvent('progress', { task_id: 41, progress: { completed: 1, total: 2 } }, 2)
    assert.deepEqual(seenA, ['status', 'progress'])
    assert.deepEqual(seenB, ['status', 'progress'])

    // 取消 A，引用计数仍为 1，连接保持打开；重复调用 unsubA 幂等
    unsubA()
    unsubA()
    assert.equal(env.instances[0].closed, false)

    // 取消 B，引用计数归零，连接关闭但 lastSeq 保留
    unsubB()
    assert.equal(env.instances[0].closed, true)
    assert.equal(env.store.getJobRecord(101).lastSeq, 2)

    // 重新进入页面后再次订阅：携带 last_event_id=2 续传，重复 seq=2 去重，done(seq=3) 完整送达
    const seenC = []
    const unsubC = env.store.subscribe(101, { onEvent: (ev) => seenC.push([ev.type, ev.seq]) })
    assert.equal(env.instances.length, 2)
    assert.equal(env.instances[1].url, '/api/jobs/101/events?last_event_id=2')

    env.instances[1].emitEvent('progress', { task_id: 41, progress: { completed: 1, total: 2 } }, 2)
    env.instances[1].emitEvent('progress', { task_id: 41, progress: { completed: 2, total: 2 } }, 3)
    // done 复用 seq=3，绝不能被去重逻辑吞掉
    env.instances[1].emitEvent('done', makeJob({ id: 101, status: 'succeeded' }), 3)
    assert.deepEqual(seenC, [
      ['progress', 3],
      ['done', 3],
    ])
    assert.equal(env.store.getJobRecord(101).job.status, 'succeeded')
    assert.equal(env.store.getJobRecord(101).doneReceived, true)
    assert.equal(env.instances[1].closed, true)
    unsubC()
  } finally {
    env.cleanup()
  }
})

test('stores/jobs distinguishes server error events from transport disconnects and reconnects without dropping events', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'], now: 0 })
  let currentJob = makeJob({ id: 105, status: 'running' })
  let getJobCalls = 0
  const env = createJobTestEnv({
    getJob: async (id) => {
      getJobCalls += 1
      assert.equal(id, 105)
      return currentJob
    },
  })
  try {
    env.store.upsertJob(currentJob)
    const received = []
    const streamErrors = []
    const unsub = env.store.subscribe(105, {
      onEvent: (ev) => received.push(ev),
      onError: (err) => streamErrors.push(err),
    })

    const first = env.instances[0]
    first.emitOpen()
    first.emitEvent('progress', { task_id: 41, progress: { completed: 1, total: 3 } }, 1)
    // 服务端结构化 business error 事件（含 data），不能误判为网络断连
    first.emitEvent('error', { error_code: 'reference_generation.partial_failure', error_params: {} }, 2)
    assert.equal(streamErrors.length, 0)
    assert.equal(env.store.getJobRecord(105).job.error_code, 'reference_generation.partial_failure')

    // 1) 临时断连（CONNECTING）：保持原生 EventSource 自动重连，不重建连接
    first.emitConnectionError(0)
    assert.equal(env.store.getJobRecord(105).connectionState, 'reconnecting')
    assert.equal(env.instances.length, 1)

    // 2) 连接彻底关闭（CLOSED）：安排退避重连，恢复后带 last_event_id=2 补发事件
    first.emitConnectionError(2)
    assert.equal(first.closed, true)
    assert.equal(env.store.getJobRecord(105).connectionState, 'reconnecting')

    t.mock.timers.tick(1000)
    await flush()
    assert.equal(getJobCalls, 1)
    assert.equal(env.instances.length, 2)
    assert.equal(env.instances[1].url, '/api/jobs/105/events?last_event_id=2')

    env.instances[1].emitEvent('progress', { task_id: 41, progress: { completed: 2, total: 3 } }, 3)
    env.instances[1].emitEvent('done', makeJob({ id: 105, status: 'succeeded' }), 3)
    assert.deepEqual(
      received.map((ev) => [ev.type, ev.seq]),
      [
        ['progress', 1],
        ['error', 2],
        ['progress', 3],
        ['done', 3],
      ],
    )
    assert.equal(streamErrors.length, 0)
    unsub()
  } finally {
    env.cleanup()
  }
})

test('stores/jobs stops reconnecting on 404 job.not_found and reports stream error', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'], now: 0 })
  let env
  env = createJobTestEnv({
    getJob: async () => {
      throw new env.ApiError('Not found', { status: 404, code: 'job.not_found' })
    },
  })
  try {
    env.store.upsertJob(makeJob({ id: 109, status: 'running' }))
    const errors = []
    const unsub = env.store.subscribe(109, { onError: (err) => errors.push(err) })
    env.instances[0].emitConnectionError(2)
    t.mock.timers.tick(1000)
    await flush()
    assert.equal(errors.length, 1)
    assert.equal(errors[0].code, 'job.not_found')
    assert.equal(env.store.getJobRecord(109).connectionState, 'closed')
    // 后续时间推进不再重连
    t.mock.timers.tick(30_000)
    await flush()
    assert.equal(env.instances.length, 1)
    unsub()
  } finally {
    env.cleanup()
  }
})

test('fetchActiveJobs reconciles previously active jobs that finished while unsubscribed without regressing terminal records', async () => {
  const refreshed = []
  let activeResponse = []
  const env = createJobTestEnv({
    listJobs: async () => activeResponse,
    getJob: async (id) => {
      refreshed.push(id)
      return makeJob({ id, status: 'succeeded', finished_at: '2026-10-01T00:05:00Z' })
    },
  })
  try {
    env.store.upsertJob(makeJob({ id: 301, project_id: 1, status: 'running' }))
    env.store.upsertJob(makeJob({ id: 302, project_id: 2, status: 'running' }))

    // 仅查询项目 1 的活跃任务：项目 1 的 301 消失则补拉终态，项目 2 的 302 不受影响
    activeResponse = []
    await env.store.fetchActiveJobs({ projectId: 1 })
    assert.deepEqual(refreshed, [301])
    assert.equal(env.store.getJobRecord(301).job.status, 'succeeded')
    assert.equal(env.store.getJobRecord(302).job.status, 'running')

    // 晚到的旧 active 状态不得把已终态的 301 倒退回 running
    env.store.upsertJob(makeJob({ id: 301, project_id: 1, status: 'running' }))
    assert.equal(env.store.getJobRecord(301).job.status, 'succeeded')
  } finally {
    env.cleanup()
  }
})

test('useJob auto-discovers active job after page reload, reduces events, and triggers onDone when job finished in race window', async () => {
  const targetJobs = {
    55: [
      makeJob({
        id: 501,
        kind: 'consistency_evaluation',
        lane: 'eval',
        target_type: 'consistency_evaluation_task',
        target_id: 55,
        status: 'running',
      }),
    ],
    56: [
      makeJob({
        id: 502,
        kind: 'consistency_evaluation',
        lane: 'eval',
        target_type: 'consistency_evaluation_task',
        target_id: 56,
        status: 'succeeded',
      }),
    ],
  }
  const env = createJobTestEnv({
    listJobs: async (params) => targetJobs[params.targetId] ?? [],
  })
  const scope = vue.effectScope()
  try {
    const targetId = vue.ref(55)
    const doneJobs = []
    const composable = scope.run(() =>
      env.useJob('consistency_evaluation_task', targetId, {
        reducer: env.evalRun.reduceConsistencyEvaluationEvent,
        initialState: () => env.evalRun.createConsistencyEvaluationRunState(),
        onDone: (job) => doneJobs.push(job.id),
      }),
    )
    await flush()
    assert.equal(env.instances.length, 1)
    assert.equal(env.instances[0].url, '/api/jobs/501/events')

    env.instances[0].emitEvent('progress', { task_id: 55, phase: 'vistorybench', completed: 1, total: 2 }, 1)
    assert.equal(composable.state.value.phase, 'vistorybench')
    assert.equal(composable.state.value.percentage, 50)

    // 切换到另一个在列表读取与发现之间已终态的目标 56：释放 501 并触发一次 onDone，不进入循环
    targetId.value = 56
    await flush()
    assert.equal(env.instances[0].closed, true)
    assert.deepEqual(doneJobs, [502])
    assert.equal(env.instances.length, 1, '已终态且无未收事件的 Job 不打开多余 SSE')
  } finally {
    scope.stop()
    env.cleanup()
  }
})

test('stores/jobs reconnects immediately on browser online event, supports replay and handles malformed JSON safely', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'], now: 0 })
  const env = createJobTestEnv({
    getJob: async (id) => makeJob({ id, status: 'running' }),
  })
  try {
    env.store.upsertJob(makeJob({ id: 210, status: 'running' }))
    const errors = []
    const unsub1 = env.store.subscribe(210, { onError: (err) => errors.push(err) })
    env.instances[0].emitEvent('progress', { task_id: 41, progress: { completed: 1, total: 2 } }, 1)

    // 非法 JSON 帧不抛未捕获异常，而是上报 onError
    env.instances[0].emitEvent('progress', '{broken-json', 2)
    assert.equal(errors.length, 1)

    // 后接入订阅者开启 replay=true 可立即收到已缓冲事件
    const replayed = []
    const unsub2 = env.store.subscribe(210, {
      replay: true,
      onEvent: (ev) => replayed.push([ev.type, ev.seq]),
    })
    assert.deepEqual(replayed, [['progress', 1]])

    // 连接彻底关闭后不等退避计时器，浏览器 online 事件立即触发续传重连
    env.instances[0].emitConnectionError(2)
    global.window.dispatch('online')
    await flush()
    assert.equal(env.instances.length, 2)
    assert.equal(env.instances[1].url, '/api/jobs/210/events?last_event_id=1')
    unsub1()
    unsub2()
  } finally {
    env.cleanup()
  }
})

test('stores/jobs deduplicates concurrent fetchActiveJobs calls and resolves suspendTarget remotely', async () => {
  let listCalls = 0
  const suspended = []
  let activeForTarget = [makeJob({ id: 888, target_id: 77, status: 'running' })]
  const env = createJobTestEnv({
    listJobs: async (params) => {
      listCalls += 1
      if (params.targetId === 77) return activeForTarget
      return []
    },
    suspendJob: async (id) => {
      suspended.push(id)
      return makeJob({ id, target_id: 77, status: 'running', cancel_requested: true })
    },
  })
  try {
    await Promise.all([env.store.fetchActiveJobs(), env.store.fetchActiveJobs()])
    assert.equal(listCalls, 1, '相同过滤条件的并发活跃查询复用同一次请求')

    const result = await env.store.suspendTarget('reference_generation_task', 77)
    assert.deepEqual(suspended, [888])
    assert.equal(result.cancel_requested, true)

    // 目标无活跃任务时抛出 409 job.state_invalid
    activeForTarget = []
    await assert.rejects(
      env.store.suspendTarget('reference_generation_task', 99),
      (err) => err instanceof env.ApiError && err.status === 409 && err.code === 'job.state_invalid',
    )
  } finally {
    env.cleanup()
  }
})

test('stores/jobs buffers events before initial refreshJob, guards monotonic fields and drops 404 disappeared jobs', async () => {
  let resolveInitial
  let deferred901 = false
  let env
  env = createJobTestEnv({
    listJobs: async () => [],
    getJob: async (id) => {
      if (id === 901 && !deferred901) {
        deferred901 = true
        return new Promise((resolve) => {
          resolveInitial = resolve
        })
      }
      if (id === 901) {
        return makeJob({ id: 901, status: 'succeeded' })
      }
      throw new env.ApiError('Not found', { status: 404, code: 'job.not_found' })
    },
  })
  try {
    // 1) 在 refreshJob 返回前收到的 SSE 事件暂存并在建档时完整回放
    const unsub = env.store.subscribe(901)
    env.instances[0].emitEvent('status', { status: 'running', attempt: 1 }, 1)
    env.instances[0].emitEvent('progress', { task_id: 41, progress: { completed: 1, total: 2 } }, 2)
    resolveInitial(makeJob({ id: 901, status: 'queued', attempt: 0 }))
    await flush()
    const record = env.store.getJobRecord(901)
    assert.equal(record.events.length, 2)
    assert.equal(record.lastSeq, 2)
    assert.equal(record.job.status, 'running')
    assert.equal(record.job.attempt, 1)
    assert.deepEqual(record.lastProgress, { task_id: 41, progress: { completed: 1, total: 2 } })
    unsub()

    // 2) 晚到的旧快照不得把 running/cancel_requested/attempt 回退
    env.store.upsertJob(makeJob({ id: 901, status: 'running', attempt: 1, cancel_requested: true }))
    env.store.upsertJob(makeJob({ id: 901, status: 'queued', attempt: 0, cancel_requested: false }))
    assert.equal(env.store.getJobRecord(901).job.status, 'running')
    assert.equal(env.store.getJobRecord(901).job.attempt, 1)
    assert.equal(env.store.getJobRecord(901).job.cancel_requested, true)

    // 3) 消失的活跃任务在 refreshJob 返回 404 且无订阅者时自动移除
    env.store.upsertJob(makeJob({ id: 902, status: 'running' }))
    await env.store.fetchActiveJobs()
    assert.equal(env.store.getJobRecord(902), null)
  } finally {
    env.cleanup()
  }
})

test('useTargetJobWatchers closes EventSource on onError/done and switches to newer active job without leaks', async () => {
  const env = createJobTestEnv()
  const scope = vue.effectScope()
  try {
    const errors = []
    const doneIds = []
    const watchers = scope.run(() =>
      env.useTargetJobWatchers('reference_generation_task', {
        reducer: env.refRun.reduceReferenceGenerationEvent,
        initialState: () => env.refRun.createReferenceGenerationRunState(),
        onDone: (_targetId, job) => doneIds.push(job?.id ?? null),
        onError: (_targetId, err) => errors.push(err),
      }),
    )

    // 1) 非法 JSON 触发 onError 时立即释放订阅并关闭 EventSource，避免泄露
    watchers.watch(41, makeJob({ id: 601, target_id: 41, status: 'running' }))
    assert.equal(env.instances.length, 1)
    env.instances[0].emitEvent('progress', '{broken-json', 1)
    assert.equal(errors.length, 1)
    assert.equal(env.instances[0].closed, true)

    // 2) done 后自动归零引用计数；同目标出现新活跃 Job 时 watch(targetId) 切换到新 Job
    const job602 = makeJob({ id: 602, target_id: 41, status: 'running' })
    watchers.watch(41, job602)
    assert.equal(env.instances.length, 2)
    const job603 = makeJob({ id: 603, target_id: 41, status: 'running' })
    env.store.upsertJob(job603)
    watchers.watch(41)
    assert.equal(env.instances[1].closed, true, '切换到新活跃 Job 时关闭旧流')
    assert.equal(env.instances.length, 3)
    assert.equal(env.instances[2].url, '/api/jobs/603/events')

    env.instances[2].emitEvent('done', { ...job603, status: 'succeeded' }, 1)
    assert.deepEqual(doneIds, [603])
    assert.equal(env.instances[2].closed, true)
  } finally {
    scope.stop()
    env.cleanup()
  }
})

test('useJob switches from stale terminal attachedJobId to newer active job and respects enabled on attach', async () => {
  const env = createJobTestEnv()
  const scope = vue.effectScope()
  try {
    const targetId = vue.ref(55)
    const enabled = vue.ref(false)
    const handle = scope.run(() =>
      env.useJob('consistency_evaluation_task', targetId, {
        enabled,
        autoDiscover: false,
      }),
    )

    // enabled=false 时 attach 不打开多余 EventSource
    const oldJob = makeJob({
      id: 701,
      kind: 'consistency_evaluation',
      lane: 'eval',
      target_type: 'consistency_evaluation_task',
      target_id: 55,
      status: 'suspended',
    })
    handle.attach(oldJob)
    await flush()
    assert.equal(env.instances.length, 0)

    // 同目标出现新活跃 Job 时不能被旧终态 attachedJobId 遮蔽
    const newJob = makeJob({
      id: 702,
      kind: 'consistency_evaluation',
      lane: 'eval',
      target_type: 'consistency_evaluation_task',
      target_id: 55,
      status: 'running',
    })
    env.store.upsertJob(newJob)
    assert.equal(handle.job.value?.id, 702)

    enabled.value = true
    await flush()
    assert.equal(env.instances.length, 1)
    assert.equal(env.instances[0].url, '/api/jobs/702/events')
  } finally {
    scope.stop()
    env.cleanup()
  }
})

test('reducers fold done after stale terminal initialState and clear old error_code on succeeded/clean suspended', () => {
  const loader = createSrcLoader()
  const refRun = loader.load('runs/referenceGeneration.ts')
  const evalRun = loader.load('runs/consistencyEvaluation.ts')

  const staleRef = { id: 41, status: 'failed', progress: { completed: 0, failed: 1, total: 1 }, error_code: 'reference_generation.partial_failure' }
  let refState = refRun.createReferenceGenerationRunState(staleRef)
  refState = refRun.reduceReferenceGenerationEvent(refState, {
    type: 'done',
    seq: 1,
    data: makeJob({ target_id: 41, status: 'succeeded', error_code: null }),
  })
  assert.equal(refState.done, true)
  assert.equal(refState.status, 'succeeded')
  const mergedRef = refRun.applyReferenceRunToTask(staleRef, refState)
  assert.equal(mergedRef.status, 'succeeded')
  assert.equal(mergedRef.error_code, null)

  const staleEval = { id: 55, status: 'failed', progress: { phase: 'failed' }, error_code: 'consistency.evaluation_failed' }
  let evalState = evalRun.createConsistencyEvaluationRunState(staleEval)
  evalState = evalRun.reduceConsistencyEvaluationEvent(evalState, {
    type: 'done',
    seq: 1,
    data: makeJob({
      kind: 'consistency_evaluation',
      target_type: 'consistency_evaluation_task',
      target_id: 55,
      status: 'suspended',
      error_code: null,
    }),
  })
  assert.equal(evalState.done, true)
  const mergedEval = evalRun.applyConsistencyRunToTask(staleEval, evalState)
  assert.equal(mergedEval.status, 'suspended')
  assert.equal(mergedEval.error_code, null)

  // 中断导致的 suspended 仍保留 job.interrupted 错误码
  let interruptedEval = evalRun.createConsistencyEvaluationRunState({ ...staleEval, status: 'running', error_code: null })
  interruptedEval = evalRun.reduceConsistencyEvaluationEvent(interruptedEval, {
    type: 'done',
    seq: 1,
    data: makeJob({
      kind: 'consistency_evaluation',
      target_type: 'consistency_evaluation_task',
      target_id: 55,
      status: 'suspended',
      error_code: 'job.interrupted',
    }),
  })
  assert.equal(evalRun.applyConsistencyRunToTask(staleEval, interruptedEval).error_code, 'job.interrupted')
})

test('useJob isolates concurrent kinds on the same target (comic_project and comic_script)', async () => {
  const listCalls = []
  const suspended = []
  const projectExtractJob = makeJob({
    id: 910,
    kind: 'character_extraction',
    lane: 'llm',
    project_id: 1,
    target_type: 'comic_project',
    target_id: 1,
    status: 'running',
  })
  const projectPromptBatchJob = makeJob({
    id: 911,
    kind: 'reference_prompt_batch',
    lane: 'llm',
    project_id: 1,
    target_type: 'comic_project',
    target_id: 1,
    status: 'running',
  })
  const scriptPlanJob = makeJob({
    id: 920,
    kind: 'script_planning',
    lane: 'llm',
    project_id: 1,
    target_type: 'comic_script',
    target_id: 7,
    status: 'running',
  })
  const scriptWriteJob = makeJob({
    id: 921,
    kind: 'script_writing',
    lane: 'llm',
    project_id: 1,
    target_type: 'comic_script',
    target_id: 7,
    status: 'queued',
  })
  const scriptReviewJob = makeJob({
    id: 922,
    kind: 'script_review',
    lane: 'llm',
    project_id: 1,
    target_type: 'comic_script',
    target_id: 7,
    status: 'running',
  })

  const env = createJobTestEnv({
    listJobs: async (params) => {
      listCalls.push(params)
      if (params.targetType === 'comic_project' && params.kind === 'character_extraction') {
        return [projectExtractJob]
      }
      if (params.targetType === 'comic_project' && params.kind === 'reference_prompt_batch') {
        return [projectPromptBatchJob]
      }
      if (params.targetType === 'comic_script' && params.kind === 'script_planning') {
        return [scriptPlanJob]
      }
      if (params.targetType === 'comic_script' && !params.kind) {
        return [scriptReviewJob, scriptWriteJob, scriptPlanJob]
      }
      return []
    },
    suspendJob: async (id) => {
      suspended.push(id)
      return makeJob({ id, status: 'suspended', cancel_requested: true })
    },
  })
  const scope = vue.effectScope()
  try {
    const extractHandle = scope.run(() =>
      env.useJob('comic_project', () => 1, { kind: 'character_extraction', discoverActiveOnly: true }),
    )
    const promptBatchHandle = scope.run(() =>
      env.useJob('comic_project', () => 1, { kind: 'reference_prompt_batch', discoverActiveOnly: true }),
    )
    const planHandle = scope.run(() =>
      env.useJob('comic_script', () => 7, { kind: 'script_planning', discoverActiveOnly: true }),
    )
    const writeOrReviewHandle = scope.run(() =>
      env.useJob('comic_script', () => 7, {
        kind: ['script_writing', 'script_review'],
        discoverActiveOnly: true,
      }),
    )

    await flush()
    assert.equal(extractHandle.job.value?.id, 910)
    assert.equal(promptBatchHandle.job.value?.id, 911)
    assert.equal(planHandle.job.value?.id, 920)
    assert.equal(writeOrReviewHandle.job.value?.id, 922)

    // 单 kind 查询传给后端 kind 参数，多 kind 列表查询后端不传 kind 但前端精确过滤
    assert.ok(listCalls.some((c) => c.targetType === 'comic_project' && c.kind === 'character_extraction'))
    assert.ok(listCalls.some((c) => c.targetType === 'comic_project' && c.kind === 'reference_prompt_batch'))
    assert.ok(listCalls.some((c) => c.targetType === 'comic_script' && c.kind === 'script_planning'))
    assert.ok(listCalls.some((c) => c.targetType === 'comic_script' && c.kind === undefined && c.limit === 5))

    // attach 异类 Job 不会串入当前 kind 句柄
    extractHandle.attach(projectPromptBatchJob)
    assert.equal(extractHandle.job.value?.id, 910)

    // suspend 仅暂停对应 kind 的 Job
    await planHandle.suspend()
    await writeOrReviewHandle.suspend()
    assert.deepEqual(suspended, [920, 922])
  } finally {
    scope.stop()
    env.cleanup()
  }
})

test('useJob incrementally reduces appended SSE events in O(N) without deep-proxying event payloads', async () => {
  const job = makeJob({
    id: 950,
    kind: 'script_writing',
    lane: 'llm',
    target_type: 'comic_script',
    target_id: 21,
    status: 'running',
  })
  const env = createJobTestEnv({
    listJobs: async () => [job],
  })
  const scope = vue.effectScope()
  try {
    let reducerCalls = 0
    const targetId = vue.ref(21)
    const handle = scope.run(() =>
      env.useJob('comic_script', targetId, {
        kind: ['script_writing', 'script_review'],
        initialState: () => ({ count: 0, lastSeq: 0 }),
        reducer: (state, event) => {
          reducerCalls += 1
          return { count: state.count + 1, lastSeq: event.seq }
        },
      }),
    )
    await flush()
    assert.equal(env.instances.length, 1)

    // 连续推送 120 条事件且每条后读取 state，增量归约应严格线性调用 120 次（而非 O(N^2)=7260 次）
    for (let seq = 1; seq <= 120; seq += 1) {
      env.instances[0].emitEvent('progress', { kind: 'phase', page_no: seq, nested: { seq } }, seq)
      assert.equal(handle.state.value.count, seq)
    }
    assert.equal(reducerCalls, 120)

    // stores/jobs 使用 markRaw 存放事件数组与单条事件负载，避免 Vue 递归代理大负载
    const storedRecord = env.store.getJobRecord(950)
    assert.ok(storedRecord)
    assert.equal(vue.isReactive(storedRecord.events), false)
    assert.equal(vue.isReactive(storedRecord.events[0]), false)
    assert.equal(vue.isReactive(storedRecord.events[0].data), false)
    assert.equal(vue.isReactive(storedRecord.lastProgress), false)

    // 切换目标后重置增量缓存，不串用旧目标归约状态
    targetId.value = 99
    await flush()
    assert.equal(handle.state.value.count, 0)
  } finally {
    scope.stop()
    env.cleanup()
  }
})
