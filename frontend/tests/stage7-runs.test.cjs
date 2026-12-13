const assert = require('node:assert/strict')
const test = require('node:test')
const { createSrcLoader } = require('./helpers/ts-runtime.cjs')

const loader = createSrcLoader({})
const planRun = loader.load('runs/scriptPlanning.ts')
const writeRun = loader.load('runs/scriptWriting.ts')

const makeJob = (overrides = {}) => ({
  id: 300,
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

const makeScript = (overrides = {}) => ({
  id: 11,
  project_id: 1,
  outline_version_id: 101,
  outline_version_no: 1,
  title: '第 1 话',
  total_pages: 2,
  user_requirement: null,
  plan_status: 'confirmed',
  plan_confirmed_at: '2026-10-01T00:00:00Z',
  section_count: 1,
  ready_page_count: 0,
  passed_page_count: 0,
  created_at: '2026-10-01T00:00:00Z',
  updated_at: '2026-10-01T00:00:00Z',
  ...overrides,
})

const makeSection = (overrides = {}) => ({
  id: 101,
  script_id: 11,
  section_no: 1,
  page_start: 1,
  page_end: 2,
  title: '开篇',
  description: '引入主角',
  writing_status: 'running',
  error_code: null,
  scenes: [{ id: 71, project_id: 1, scene_key: 'room_a', name: '书房' }],
  characters: [{ id: 401, script_id: 11, section_id: 101, character_id: 1, character_key: 'alice', name: 'Alice' }],
  pages: [],
  created_at: '2026-10-01T00:00:00Z',
  updated_at: '2026-10-01T00:00:00Z',
  ...overrides,
})

const makePage = (overrides = {}) => ({
  id: 501,
  project_id: 1,
  script_id: 11,
  section_id: 101,
  section_no: 1,
  page_no: 1,
  planned_scene_id: 71,
  planned_scene_key: 'room_a',
  planned_scene_name: '书房',
  plan_beat: '翻开线索笔记',
  plan_version: 1,
  plan_outdated: false,
  scene_id: 71,
  scene_key: 'room_a',
  scene_name: '书房',
  character_keys: ['alice'],
  character_bindings: [{ id: 401, character_id: 1, character_key: 'alice', name: 'Alice', outfit_variant_id: null }],
  scene_conditions: { time_of_day: '清晨', weather: '晴', lighting: '窗光', atmosphere: '安静' },
  summary: '第 1 页摘要',
  characters: 'Alice',
  clothing: '风衣',
  scene: '书房',
  composition: '中景',
  character_action: '翻书',
  dialogue: '',
  status: 'script_ready',
  script_source: 'generated',
  script_plan_version: 1,
  script_review_status: 'reviewing',
  script_review_error: null,
  script_review_annotations: [],
  created_at: '2026-10-01T00:00:00Z',
  updated_at: '2026-10-01T00:00:00Z',
  ...overrides,
})

test('scriptPlanning reducer handles planning start, retry, plan_ready, replay idempotency, error and done', () => {
  let state = planRun.createScriptPlanningRunState(11, 1)
  assert.equal(state.phase, 'idle')
  assert.equal(state.done, false)

  state = planRun.reduceScriptPlanningEvent(state, {
    type: 'progress',
    seq: 1,
    data: { kind: 'phase', code: 'script.planning.started', script_id: 11, project_id: 1 },
  })
  assert.equal(state.status, 'running')
  assert.equal(state.phase, 'planning')

  state = planRun.reduceScriptPlanningEvent(state, {
    type: 'progress',
    seq: 2,
    data: { kind: 'phase', code: 'script.planning.retry', script_id: 11, project_id: 1, attempt: 2 },
  })
  assert.equal(state.phase, 'retrying')
  assert.equal(state.attempt, 2)

  // 重复 seq 幂等忽略
  const replayed = planRun.reduceScriptPlanningEvent(state, {
    type: 'progress',
    seq: 2,
    data: { kind: 'phase', code: 'script.planning.retry', attempt: 9 },
  })
  assert.strictEqual(replayed, state)

  const scriptDraft = makeScript({ plan_status: 'draft', plan_confirmed_at: null })
  const sectionDraft = makeSection({ writing_status: 'pending' })
  state = planRun.reduceScriptPlanningEvent(state, {
    type: 'progress',
    seq: 3,
    data: {
      kind: 'plan_ready',
      script_id: 11,
      project_id: 1,
      script: scriptDraft,
      sections: [sectionDraft],
    },
  })
  assert.equal(state.phase, 'ready')
  assert.equal(state.script?.id, 11)
  assert.equal(state.sections?.length, 1)

  state = planRun.reduceScriptPlanningEvent(state, {
    type: 'done',
    seq: 4,
    data: makeJob({ kind: 'script_planning', status: 'succeeded' }),
  })
  assert.equal(state.done, true)
  assert.equal(state.status, 'succeeded')
  assert.equal(state.errorCode, null)

  // 规划失败传播 error_code
  let failed = planRun.createScriptPlanningRunState(11, 1)
  failed = planRun.reduceScriptPlanningEvent(failed, {
    type: 'error',
    seq: 1,
    data: { error_code: 'script.plan_invalid', error_params: { detail: 'missing page' } },
  })
  failed = planRun.reduceScriptPlanningEvent(failed, {
    type: 'done',
    seq: 2,
    data: makeJob({ kind: 'script_planning', status: 'failed', error_code: 'script.plan_invalid' }),
  })
  assert.equal(failed.status, 'failed')
  assert.equal(failed.errorCode, 'script.plan_invalid')
  assert.deepEqual(failed.errorParams, { detail: 'missing page' })
})

test('scriptWriting reducer handles sections, pages, duplicate seq replay, merge helpers, and done cleanly', () => {
  const baseline = makeScript()
  let state = writeRun.createScriptWritingRunState(baseline, 'script_writing')
  assert.equal(state.done, false)
  assert.equal(state.total, 2)

  state = writeRun.reduceScriptWritingEvent(state, {
    type: 'status',
    seq: 1,
    data: { status: 'running', attempt: 1 },
  })
  assert.equal(state.status, 'running')
  assert.equal(state.errorCode, null)

  const sec = makeSection({ writing_status: 'running' })
  state = writeRun.reduceScriptWritingEvent(state, {
    type: 'progress',
    seq: 2,
    data: {
      kind: 'section',
      script_id: 11,
      project_id: 1,
      completed: 0,
      failed: 0,
      total: 2,
      section: sec,
    },
  })
  assert.equal(state.sectionsById[101].title, '开篇')

  const page1 = makePage({ id: 501, page_no: 1, script_review_status: 'passed', script_source: 'manual' })
  state = writeRun.reduceScriptWritingEvent(state, {
    type: 'progress',
    seq: 3,
    data: {
      kind: 'page',
      script_id: 11,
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
  const replayed = writeRun.reduceScriptWritingEvent(state, {
    type: 'progress',
    seq: 3,
    data: { kind: 'page', completed: 99, total: 2, page: makePage({ id: 501, summary: 'stale' }) },
  })
  assert.strictEqual(replayed, state)

  state = writeRun.reduceScriptWritingEvent(state, {
    type: 'progress',
    seq: 4,
    data: {
      kind: 'section_pages',
      script_id: 11,
      project_id: 1,
      completed: 2,
      failed: 0,
      total: 2,
      section: makeSection({ writing_status: 'succeeded', scenes: [], characters: [], pages: [] }),
      pages: [page1, makePage({ id: 502, page_no: 2, script_review_status: 'passed' })],
      reviews: [{ page_no: 1, passed: true }, { page_no: 2, passed: true }],
    },
  })
  assert.equal(state.structureRevision, 1)
  assert.equal(state.sectionsById[101].writing_status, 'succeeded')
  assert.equal(Object.keys(state.pagesById).length, 2)

  state = writeRun.reduceScriptWritingEvent(state, {
    type: 'done',
    seq: 5,
    data: makeJob({ kind: 'script_writing', status: 'succeeded' }),
  })
  assert.equal(state.done, true)
  assert.equal(state.status, 'succeeded')
  assert.equal(state.percentage, 100)
  assert.equal(state.timeline[0].kind, 'done')

  // mergeScriptSections 在增量分段缺少 scenes/characters 时保留基线关联数据
  const mergedSections = writeRun.mergeScriptSections([sec], state.sectionsById, 11)
  assert.equal(mergedSections.length, 1)
  assert.equal(mergedSections[0].writing_status, 'succeeded')
  assert.equal(mergedSections[0].scenes.length, 1)
  assert.equal(mergedSections[0].characters.length, 1)

  const mergedPages = writeRun.mergeScriptPages([], state.pagesById, 1, 11)
  assert.deepEqual(mergedPages.map((p) => p.page_no), [1, 2])
  assert.equal(mergedPages[0].script_source, 'manual')
})

test('script_review reducer captures reviewSummary and infers jobKind from phase event', () => {
  const baseline = makeScript()
  let state = writeRun.createScriptWritingRunState(baseline)

  state = writeRun.reduceScriptWritingEvent(state, {
    type: 'progress',
    seq: 1,
    data: {
      kind: 'phase',
      code: 'script.review_existing.started',
      script_id: 11,
      project_id: 1,
      completed: 0,
      failed: 0,
      total: 2,
    },
  })
  assert.equal(state.jobKind, 'script_review')
  assert.equal(state.status, 'running')

  state = writeRun.reduceScriptWritingEvent(state, {
    type: 'status',
    seq: 2,
    data: {
      status: 'succeeded',
      result: {
        script_id: 11,
        project_id: 1,
        total: 2,
        passed: 1,
        failed: 1,
        failed_page_nos: [2],
        progress: { completed: 1, failed: 1, total: 2 },
      },
    },
  })
  state = writeRun.reduceScriptWritingEvent(state, {
    type: 'done',
    seq: 3,
    data: makeJob({ kind: 'script_review', status: 'succeeded' }),
  })
  assert.equal(state.done, true)
  assert.deepEqual(state.reviewSummary, { total: 2, passed: 1, failed: 1, failedPageNos: [2] })
  assert.equal(state.timeline[0].payload.failed, 1)
})

test('scriptWriting reducer handles suspended/interrupted and clears stale errorCode on queued/succeeded', () => {
  const script = makeScript()
  let state = writeRun.createScriptWritingRunState(script, 'script_writing')
  state = writeRun.reduceScriptWritingEvent(state, {
    type: 'status',
    seq: 1,
    data: { status: 'suspended', error_code: 'job.interrupted', error_params: {} },
  })
  state = writeRun.reduceScriptWritingEvent(state, {
    type: 'done',
    seq: 2,
    data: makeJob({ status: 'suspended', error_code: 'job.interrupted' }),
  })
  assert.equal(state.status, 'suspended')
  assert.equal(state.errorCode, 'job.interrupted')
  assert.equal(state.timeline[0].kind, 'suspended')

  let retryState = writeRun.createScriptWritingRunState(script, 'script_writing')
  retryState = writeRun.reduceScriptWritingEvent(retryState, {
    type: 'error',
    seq: 1,
    data: { error_code: 'common.internal_error', error_params: { foo: 'bar' } },
  })
  assert.equal(retryState.errorCode, 'common.internal_error')

  retryState = writeRun.reduceScriptWritingEvent(retryState, {
    type: 'status',
    seq: 2,
    data: { status: 'queued' },
  })
  assert.equal(retryState.errorCode, null)
  assert.deepEqual(retryState.errorParams, {})

  retryState = writeRun.reduceScriptWritingEvent(retryState, {
    type: 'error',
    seq: 3,
    data: { error_code: 'script.section_pages_invalid', error_params: { section: 1 } },
  })
  retryState = writeRun.reduceScriptWritingEvent(retryState, {
    type: 'status',
    seq: 4,
    data: { status: 'succeeded' },
  })
  assert.equal(retryState.errorCode, null)
  assert.deepEqual(retryState.errorParams, {})
  assert.equal(retryState.percentage, 100)
})
