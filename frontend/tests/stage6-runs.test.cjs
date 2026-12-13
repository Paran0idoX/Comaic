const assert = require('node:assert/strict')
const test = require('node:test')
const { createSrcLoader } = require('./helpers/ts-runtime.cjs')

const loader = createSrcLoader({})
const specRun = loader.load('runs/imageSpecCompile.ts')
const genRun = loader.load('runs/imageGeneration.ts')

const makeJob = (overrides = {}) => ({
  id: 100,
  kind: 'image_spec_compile',
  lane: 'llm',
  project_id: 1,
  target_type: 'image_spec_compilation',
  target_id: 20,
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

test('imageSpecCompile reducer handles progress, partial page errors, duplicate replay seq, and done cleanly', () => {
  const baseline = {
    id: 20,
    task_id: 11,
    source_hash: 'h',
    status: 'failed',
    total_pages: 2,
    completed_pages: 0,
    total_specs: 6,
    completed_specs: 0,
    failed_pages: [],
    error_code: 'image_spec.compilation_failed',
    error_message: null,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:00Z',
  }
  let state = specRun.createImageSpecCompileRunState(baseline)
  // 即使历史基线为 failed，本轮订阅初态 done 仍必须为 false。
  assert.equal(state.done, false)

  state = specRun.reduceImageSpecCompileEvent(state, {
    type: 'status',
    seq: 1,
    data: { status: 'running', attempt: 1 },
  })
  assert.equal(state.status, 'running')
  assert.equal(state.errorCode, null)

  state = specRun.reduceImageSpecCompileEvent(state, {
    type: 'progress',
    seq: 2,
    data: {
      kind: 'page_done',
      task_id: 11,
      compilation_id: 20,
      total_pages: 2,
      completed_pages: 1,
      completed: 3,
      total: 6,
      completed_specs: 3,
      total_specs: 6,
      failed_pages: [],
    },
  })
  assert.equal(state.completedSpecs, 3)
  assert.equal(state.percentage, 50)

  // 重复/过期 seq 幂等忽略。
  const replayed = specRun.reduceImageSpecCompileEvent(state, {
    type: 'progress',
    seq: 2,
    data: { completed_specs: 99, total_specs: 6 },
  })
  assert.strictEqual(replayed, state)

  state = specRun.reduceImageSpecCompileEvent(state, {
    type: 'progress',
    seq: 3,
    data: {
      kind: 'page_error',
      task_id: 11,
      compilation_id: 20,
      page_id: 102,
      page_no: 2,
      error_code: 'image_spec.shot_plan_invalid',
      total_pages: 2,
      completed_pages: 1,
      completed: 3,
      total: 6,
      completed_specs: 3,
      total_specs: 6,
      failed_pages: [{ page_id: 102, page_no: 2, code: 'image_spec.shot_plan_invalid' }],
    },
  })
  assert.equal(state.failedPages.length, 1)
  assert.equal(state.failedPages[0].page_no, 2)

  state = specRun.reduceImageSpecCompileEvent(state, {
    type: 'done',
    seq: 4,
    data: makeJob({ status: 'failed', error_code: 'image_spec.shot_plan_invalid' }),
  })
  assert.equal(state.done, true)
  assert.equal(state.status, 'failed')
  assert.equal(state.percentage, 50)

  const applied = specRun.applyImageSpecCompileRunToCompilation(baseline, state)
  assert.equal(applied.status, 'failed')
  assert.equal(applied.completed_specs, 3)
  assert.equal(applied.failed_pages.length, 1)
  assert.equal(applied.error_code, 'image_spec.shot_plan_invalid')
})

test('imageGeneration reducer builds replayable timeline, tracks live images, and protects batch status on recovery guard errors', () => {
  const suspendedBatch = {
    id: 111,
    project_id: 1,
    page_id: null,
    script_task_id: 11,
    tool_preset_id: 1,
    parent_task_id: null,
    task_kind: 'batch',
    seed_strategy: 'per_page',
    candidate_count: 1,
    comfy_prompt_id: null,
    status: 'suspended',
    batch_size: 2,
    error_code: null,
    error_message: null,
    progress: { completed_candidates: 0, images_count: 0, latest_image_id: null, active_runs: 0 },
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:00Z',
  }
  let state = genRun.createImageGenerationRunState(suspendedBatch)
  assert.equal(state.done, false)

  state = genRun.reduceImageGenerationEvent(state, {
    type: 'progress',
    seq: 1,
    data: { stage: 'start', task_id: 111, script_task_id: 11, total: 2, batch_size: 2, completed: 0, succeeded: 0, failed: 0, completed_candidates: 0, total_candidates: 2 },
  })
  state = genRun.reduceImageGenerationEvent(state, {
    type: 'progress',
    seq: 2,
    data: { stage: 'queued', task_id: 111, script_task_id: 11, page_no: 1, external_request_id: 'req-1', completed: 0, succeeded: 0, failed: 0, total: 2, completed_candidates: 0, total_candidates: 2 },
  })
  state = genRun.reduceImageGenerationEvent(state, {
    type: 'progress',
    seq: 3,
    data: {
      stage: 'image',
      task_id: 111,
      script_task_id: 11,
      page_id: 110,
      page_no: 1,
      image: { id: 900, page_id: 110, object_id: 900, object_url: '/api/objects/900/content' },
      completed: 0,
      succeeded: 0,
      failed: 0,
      total: 2,
      completed_candidates: 1,
      total_candidates: 2,
    },
  })
  assert.equal(state.images.length, 1)
  assert.equal(state.images[0].id, 900)
  assert.equal(state.percentage, 50)
  assert.deepEqual(state.timeline.map((item) => item.kind), ['start', 'queued', 'image'])

  // 重复 seq 不会重复追加时间线或图片。
  const dup = genRun.reduceImageGenerationEvent(state, {
    type: 'progress',
    seq: 3,
    data: { stage: 'image', image: { id: 999, page_id: 110 } },
  })
  assert.strictEqual(dup, state)

  // 恢复保护错误：不把原 suspended 批次状态改写成 failed。
  let guardState = genRun.createImageGenerationRunState(suspendedBatch)
  guardState = genRun.reduceImageGenerationEvent(guardState, {
    type: 'error',
    seq: 1,
    data: { error_code: 'image_generation.batch_busy', error_params: {} },
  })
  guardState = genRun.reduceImageGenerationEvent(guardState, {
    type: 'done',
    seq: 2,
    data: makeJob({
      kind: 'image_generation',
      lane: 'render',
      target_type: 'generation_task',
      target_id: 111,
      status: 'failed',
      error_code: 'image_generation.batch_busy',
    }),
  })
  assert.equal(guardState.done, true)
  assert.deepEqual(guardState.timeline.map((item) => item.kind), ['busy'])
  const protectedBatch = genRun.applyImageGenerationRunToBatch(suspendedBatch, guardState)
  assert.equal(protectedBatch.status, 'suspended')

  // 续跑期间批次本地已切到 running/pending 时命中恢复保护，不得卡死在 running，须回落到原可续跑态。
  const runningBatch = { ...suspendedBatch, status: 'running', progress: { ...suspendedBatch.progress, active_runs: 1 } }
  const recoveredToSuspended = genRun.applyImageGenerationRunToBatch(runningBatch, guardState)
  assert.equal(recoveredToSuspended.status, 'suspended')
  assert.equal(recoveredToSuspended.progress.active_runs, 0)

  const recoveredToFailed = genRun.applyImageGenerationRunToBatch(runningBatch, guardState, { fallbackStatus: 'failed' })
  assert.equal(recoveredToFailed.status, 'failed')
  assert.equal(recoveredToFailed.progress.active_runs, 0)
})
