const assert = require('node:assert/strict')
const test = require('node:test')
const { createSrcLoader } = require('./helpers/ts-runtime.cjs')

const loader = createSrcLoader({})
const scriptRun = loader.load('runs/scriptGeneration.ts')

const makeJob = (overrides = {}) => ({
  id: 300,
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

const makeTask = (overrides = {}) => ({
  id: 11,
  project_id: 1,
  outline_version_id: 101,
  status: 'pending',
  mode: 'batch',
  total_pages: 2,
  target_page_no: null,
  user_requirement: null,
  section_plan: null,
  error_code: null,
  error_message: null,
  created_at: '2026-10-01T00:00:00Z',
  updated_at: '2026-10-01T00:00:00Z',
  ...overrides,
})

const makeSection = (overrides = {}) => ({
  id: 101,
  task_id: 11,
  section_no: 1,
  page_start: 1,
  page_end: 2,
  title: '开篇',
  description: '引入主角',
  status: 'generating',
  error_message: null,
  created_at: '2026-10-01T00:00:00Z',
  updated_at: '2026-10-01T00:00:00Z',
  pages: [],
  ...overrides,
})

const makePage = (overrides = {}) => ({
  id: 501,
  project_id: 1,
  section_id: 101,
  section_no: 1,
  task_id: 11,
  scene_id: 71,
  scene_key: 'room_a',
  character_keys: ['alice'],
  page_no: 1,
  summary: '第 1 页摘要',
  characters: 'Alice',
  clothing: '风衣',
  scene: '书房',
  composition: '中景',
  character_action: '翻书',
  dialogue: '无',
  status: 'script_ready',
  script_source: 'generated',
  script_review_status: 'reviewing',
  script_review_error: null,
  created_at: '2026-10-01T00:00:00Z',
  updated_at: '2026-10-01T00:00:00Z',
  ...overrides,
})

test('scriptGeneration reducer handles planning, sections, pages, duplicate seq replay, and done cleanly', () => {
  const baseline = makeTask({ status: 'failed', error_code: 'common.internal_error' })
  let state = scriptRun.createScriptRunState(baseline, 'script_generation')
  assert.equal(state.done, false)

  state = scriptRun.reduceScriptRunEvent(state, {
    type: 'status',
    seq: 1,
    data: { status: 'running', attempt: 1 },
  })
  assert.equal(state.status, 'running')
  assert.equal(state.errorCode, null)

  const sec = makeSection()
  state = scriptRun.reduceScriptRunEvent(state, {
    type: 'progress',
    seq: 2,
    data: {
      kind: 'section_plan',
      task_id: 11,
      project_id: 1,
      completed: 0,
      failed: 0,
      total: 2,
      sections: [sec],
    },
  })
  assert.equal(state.sectionsById[101].title, '开篇')
  assert.equal(state.structureRevision, 1)

  const page1 = makePage({ id: 501, page_no: 1, script_review_status: 'passed', script_source: 'manual' })
  state = scriptRun.reduceScriptRunEvent(state, {
    type: 'progress',
    seq: 3,
    data: {
      kind: 'page',
      task_id: 11,
      project_id: 1,
      completed: 1,
      failed: 0,
      total: 2,
      action: 'updated',
      page_no: 1,
      page: page1,
    },
  })
  assert.equal(state.completed, 1)
  assert.equal(state.percentage, 50)
  assert.equal(state.pagesById[501].script_source, 'manual')

  // 重复 seq 重放必须幂等忽略，不得覆写或重复计入 timeline。
  const replayed = scriptRun.reduceScriptRunEvent(state, {
    type: 'progress',
    seq: 3,
    data: { kind: 'page', completed: 99, total: 2, page: makePage({ id: 501, summary: 'stale' }) },
  })
  assert.strictEqual(replayed, state)

  state = scriptRun.reduceScriptRunEvent(state, {
    type: 'progress',
    seq: 4,
    data: {
      kind: 'section_pages',
      task_id: 11,
      project_id: 1,
      completed: 2,
      failed: 0,
      total: 2,
      section: makeSection({ status: 'completed' }),
      pages: [page1, makePage({ id: 502, page_no: 2, script_review_status: 'passed' })],
      reviews: [{ page_no: 1, passed: true }, { page_no: 2, passed: true }],
    },
  })
  assert.equal(state.structureRevision, 2)
  assert.equal(state.sectionsById[101].status, 'completed')
  assert.equal(Object.keys(state.pagesById).length, 2)

  state = scriptRun.reduceScriptRunEvent(state, {
    type: 'done',
    seq: 5,
    data: makeJob({ status: 'succeeded' }),
  })
  assert.equal(state.done, true)
  assert.equal(state.status, 'succeeded')
  assert.equal(state.percentage, 100)
  assert.equal(state.timeline[0].kind, 'done')

  const appliedTask = scriptRun.applyScriptRunToTask(baseline, state)
  assert.equal(appliedTask.status, 'succeeded')
  assert.equal(appliedTask.error_code, null)

  const mergedPages = scriptRun.mergeScriptPages([], state.pagesById, 1, 11)
  assert.deepEqual(mergedPages.map((p) => p.page_no), [1, 2])
  assert.equal(mergedPages[0].script_source, 'manual')
})

test('script_review reducer captures reviewSummary and never mutates task.status', () => {
  const succeededTask = makeTask({ status: 'succeeded' })
  let state = scriptRun.createScriptRunState(succeededTask, 'script_review')

  state = scriptRun.reduceScriptRunEvent(state, {
    type: 'progress',
    seq: 1,
    data: {
      kind: 'phase',
      code: 'script.review_existing.started',
      task_id: 11,
      project_id: 1,
      completed: 0,
      failed: 0,
      total: 2,
    },
  })
  assert.equal(state.jobKind, 'script_review')
  assert.equal(state.status, 'running')

  // 复审运行中或失败时，都不能改写已完成任务的主状态。
  assert.equal(scriptRun.applyScriptRunToTask(succeededTask, state).status, 'succeeded')

  state = scriptRun.reduceScriptRunEvent(state, {
    type: 'status',
    seq: 2,
    data: {
      status: 'succeeded',
      result: {
        task_id: 11,
        project_id: 1,
        total: 2,
        passed: 1,
        failed: 1,
        failed_page_nos: [2],
        progress: { completed: 1, failed: 1, total: 2 },
      },
    },
  })
  state = scriptRun.reduceScriptRunEvent(state, {
    type: 'done',
    seq: 3,
    data: makeJob({ kind: 'script_review', status: 'succeeded' }),
  })
  assert.equal(state.done, true)
  assert.deepEqual(state.reviewSummary, { total: 2, passed: 1, failed: 1, failedPageNos: [2] })
  assert.equal(scriptRun.applyScriptRunToTask(succeededTask, state).status, 'succeeded')
})

test('scriptGeneration reducer handles suspended/interrupted and failed error_code propagation', () => {
  const task = makeTask({ status: 'running' })
  let state = scriptRun.createScriptRunState(task, 'script_generation')
  state = scriptRun.reduceScriptRunEvent(state, {
    type: 'status',
    seq: 1,
    data: { status: 'suspended', error_code: 'job.interrupted', error_params: {} },
  })
  state = scriptRun.reduceScriptRunEvent(state, {
    type: 'done',
    seq: 2,
    data: makeJob({ status: 'suspended', error_code: 'job.interrupted' }),
  })
  assert.equal(state.status, 'suspended')
  assert.equal(state.errorCode, 'job.interrupted')
  assert.equal(state.timeline[0].kind, 'suspended')
  const applied = scriptRun.applyScriptRunToTask(task, state)
  assert.equal(applied.status, 'suspended')
  assert.equal(applied.error_code, 'job.interrupted')
})

test('scriptGeneration reducer clears stale errorCode on queued and succeeded status frames', () => {
  const failedTask = makeTask({ status: 'failed', error_code: 'script.section_pages_invalid' })
  let state = scriptRun.createScriptRunState(failedTask, 'script_generation')
  assert.equal(state.errorCode, 'script.section_pages_invalid')

  state = scriptRun.reduceScriptRunEvent(state, {
    type: 'status',
    seq: 1,
    data: { status: 'queued' },
  })
  assert.equal(state.errorCode, null)
  assert.deepEqual(state.errorParams, {})

  state = scriptRun.reduceScriptRunEvent(state, {
    type: 'error',
    seq: 2,
    data: { error_code: 'common.internal_error', error_params: { foo: 'bar' } },
  })
  assert.equal(state.errorCode, 'common.internal_error')

  state = scriptRun.reduceScriptRunEvent(state, {
    type: 'status',
    seq: 3,
    data: { status: 'succeeded' },
  })
  assert.equal(state.errorCode, null)
  assert.deepEqual(state.errorParams, {})
  assert.equal(state.percentage, 100)
})
