const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const Module = require('node:module')
const test = require('node:test')
const vue = require('vue')
const { parse, compileScript } = require('@vue/compiler-sfc')
const ts = require('typescript')
const { createSrcLoader, createFakeEventSource } = require('./helpers/ts-runtime.cjs')
const errorsMod = createSrcLoader().load('api/errors.ts')

const SRC_ROOT = path.resolve(__dirname, '../src')

function compileSfcSetup(relPath, stubs = {}) {
  const fullPath = path.join(SRC_ROOT, relPath)
  const { descriptor } = parse(fs.readFileSync(fullPath, 'utf8'))
  const compiled = ts.transpileModule(
    compileScript(descriptor, { id: `test-3b-${path.basename(relPath)}` }).content,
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
  for (let i = 0; i < 8; i += 1) {
    await vue.nextTick()
    await new Promise(setImmediate)
  }
}

test('scriptUi 正确解析两步页签与筛选、映射逐规则 JSON Pointer、判断脏态与下游过期及阶段就绪条', () => {
  const loader = createSrcLoader()
  const scriptUi = loader.load('components/scripts/scriptUi.ts')
  const stageStatus = loader.load('components/workspace/stageStatus.ts')

  // 两步页签解析兼容历史 pages 并收敛为 plan / write
  assert.equal(scriptUi.parseScriptStep('plan'), 'plan')
  assert.equal(scriptUi.parseScriptStep('write'), 'write')
  assert.equal(scriptUi.parseScriptStep('pages'), 'write')
  assert.equal(scriptUi.parseScriptStep('bad'), 'plan')

  // 筛选解析（含 outdated、unreviewed 兼容）与状态匹配/计数（F7）
  assert.equal(scriptUi.parseScriptStatusFilter('failed'), 'failed')
  assert.equal(scriptUi.parseScriptStatusFilter('manual'), 'manual')
  assert.equal(scriptUi.parseScriptStatusFilter('outdated'), 'outdated')
  assert.equal(scriptUi.parseScriptStatusFilter('unreviewed'), 'pending')
  assert.equal(scriptUi.parseScriptStatusFilter('other'), 'all')
  assert.equal(scriptUi.parsePositiveQueryInt('3'), 3)
  assert.equal(scriptUi.parsePositiveQueryInt('0'), null)
  assert.equal(scriptUi.parsePositiveQueryInt('abc'), null)

  const samplePages = [
    { script_review_status: 'passed', script_source: 'generated', plan_outdated: false },
    { script_review_status: 'unreviewed', script_source: 'manual', plan_outdated: true },
    { script_review_status: 'reviewing', script_source: 'generated', plan_outdated: false },
    { script_review_status: 'failed', script_source: 'manual', plan_outdated: true },
  ]
  assert.equal(scriptUi.matchesScriptPageStatusFilter(samplePages[1], 'pending'), true)
  assert.equal(scriptUi.matchesScriptPageStatusFilter(samplePages[2], 'pending'), true)
  assert.equal(scriptUi.matchesScriptPageStatusFilter(samplePages[0], 'pending'), false)
  assert.deepEqual(scriptUi.countScriptPagesByFilter(samplePages), {
    all: 4,
    unwritten: 0,
    passed: 1,
    pending: 2,
    failed: 1,
    manual: 2,
    outdated: 2,
  })
  // 未写作空白页仅归入 unwritten，不混入 pending（待审查），确保与审查待处理按钮计数一致
  const mixedPages = [
    { script_review_status: 'unreviewed', script_source: 'generated', plan_outdated: false, visual_description: '' },
    { script_review_status: 'unreviewed', script_source: 'generated', plan_outdated: false, visual_description: '正文内容' },
    { script_review_status: 'passed', script_source: 'generated', plan_outdated: false, visual_description: '已通过正文' },
  ]
  assert.equal(scriptUi.matchesScriptPageStatusFilter(mixedPages[0], 'unwritten'), true)
  assert.equal(scriptUi.matchesScriptPageStatusFilter(mixedPages[0], 'pending'), false)
  assert.equal(scriptUi.matchesScriptPageStatusFilter(mixedPages[1], 'pending'), true)
  assert.deepEqual(scriptUi.countScriptPagesByFilter(mixedPages), {
    all: 3,
    unwritten: 1,
    passed: 1,
    pending: 1,
    failed: 0,
    manual: 0,
    outdated: 0,
  })

  // 时间线事件格式化与技术详情（F8）
  const tFmt = (key, params) => (params ? `${key}:${JSON.stringify(params)}` : key)
  const reviewEvent = scriptUi.formatScriptTimelineEvent(
    {
      seq: 5,
      kind: 'review',
      payload: {
        section_no: 1,
        page_no: 3,
        passed: false,
        review_source: 'llm',
        summary: '动作链冲突',
      },
    },
    0,
    tFmt,
  )
  assert.equal(reviewEvent.type, 'danger')
  assert.equal(reviewEvent.title, 'scripts.events.review')
  assert.match(reviewEvent.content, /P03/)
  assert.match(reviewEvent.content, /动作链冲突/)
  assert.match(reviewEvent.rawJson, /"page_no": 3/)

  // 延迟序列化模式：不急切 JSON.stringify，保留 rawPayload 供抽屉按需展开
  const lazyEvent = scriptUi.formatScriptTimelineEvent(
    {
      seq: 6,
      kind: 'page',
      payload: { page_no: 4, action: 'created' },
    },
    1,
    tFmt,
    { includeRawJson: false },
  )
  assert.equal(lazyEvent.rawJson, undefined)
  assert.deepEqual(lazyEvent.rawPayload, { page_no: 4, action: 'created' })

  // 409 占用任务冲突解析
  const { ApiError } = loader.load('api/errors.ts')
  const conflictErr = new ApiError('busy', {
    code: 'job.already_active',
    status: 409,
    payload: {
      detail: {
        code: 'job.already_active',
        params: { active_job_id: 88, active_job_kind: 'script_writing', active_job_status: 'running' },
      },
    },
  })
  assert.deepEqual(scriptUi.extractScriptActiveJobConflict(conflictErr), {
    jobId: 88,
    kind: 'script_writing',
    status: 'running',
    code: 'job.already_active',
  })
  assert.equal(scriptUi.extractScriptActiveJobConflict(new Error('other')), null)

  // 去除硬编码对白哨兵 '无'
  assert.equal(scriptUi.normalizeDialogueForEditor(null), '')
  assert.equal(scriptUi.normalizeDialogueForEditor(''), '')
  assert.equal(scriptUi.normalizeDialogueForEditor('无'), '')
  assert.equal(scriptUi.normalizeDialogueForEditor('  无  '), '')
  assert.equal(scriptUi.normalizeDialogueForEditor('你好'), '你好')

  // JSON Pointer 映射到编辑器对应字段
  const grouped = scriptUi.groupAnnotationsByField([
    {
      rule_id: 'single_moment',
      rule_name: '单一瞬间',
      reason: '动作链',
      source_path: '/pages/2/visual_description',
      target_field: 'visual_description',
      quote: '起身推门',
      revision_suggestions: ['保留单一动作'],
    },
    {
      rule_id: 'scene_conditions',
      rule_name: '页面条件一致',
      reason: '天气矛盾',
      source_path: '/pages/2/scene_conditions/weather',
      target_field: null,
      quote: '薄雾',
      revision_suggestions: ['统一天气'],
    },
    {
      rule_id: 'visible_bindings',
      rule_name: '可见人物绑定',
      reason: '漏绑人物',
      source_path: '/pages/2/character_keys/0',
      target_field: null,
      quote: 'hero',
      revision_suggestions: ['补绑人物'],
    },
    {
      rule_id: 'scene_constraints',
      rule_name: '固定场景一致',
      reason: '场景不符',
      source_path: '/pages/2/scene_key',
      target_field: 'scene_key',
      quote: 'harbor',
      revision_suggestions: ['更换场景'],
    },
    {
      rule_id: 'core_story',
      rule_name: '核心剧情成立',
      reason: '跨段问题',
      source_path: '/section_plan/description',
      target_field: null,
      quote: '剧情',
      revision_suggestions: ['补充钥匙线索'],
    },
  ])
  assert.equal(grouped.byField.visual_description?.length, 1)
  assert.equal(grouped.byField['scene_conditions.weather']?.length, 1)
  assert.equal(grouped.byField.section_character_ids?.length, 1)
  assert.equal(grouped.byField.scene_id?.length, 1)
  assert.equal(grouped.unmapped.length, 1)
  assert.equal(grouped.unmapped[0].rule_id, 'core_story')

  // 脏态判定：section_character_ids 顺序无关，任一正文或条件改动即判脏
  const baseForm = {
    scene_id: 301,
    section_character_ids: [1, 2],
    scene_conditions: { time_of_day: '清晨', weather: '薄雾', lighting: '', atmosphere: '' },
    visual_description: '林夏身穿工装在维修店俯身倾听',
    composition: '中景',
    temporary_state: '',
    dialogue: '',
  }
  const reordered = {
    ...baseForm,
    section_character_ids: [2, 1],
    scene_conditions: { ...baseForm.scene_conditions },
  }
  assert.equal(scriptUi.isScriptFormDirty(reordered, baseForm), false)
  assert.equal(
    scriptUi.isScriptFormDirty(
      { ...reordered, scene_conditions: { ...baseForm.scene_conditions, weather: '暴雨' } },
      baseForm,
    ),
    true,
  )

  // 下游规格过期识别
  assert.equal(scriptUi.isPageDownstreamAffected({ id: 1, page_no: 1, status: 'spec_ready' }, []), true)
  assert.equal(scriptUi.isPageDownstreamAffected({ id: 1, page_no: 1, status: 'image_selected' }, []), true)
  assert.equal(
    scriptUi.isPageDownstreamAffected({ id: 1, page_no: 1, status: 'script_ready' }, [{ page_id: 1, page_no: 1 }]),
    true,
  )
  assert.equal(scriptUi.isPageDownstreamAffected({ id: 1, page_no: 1, status: 'script_ready' }, []), false)

  // StageStatusStrip 汇总：全部就绪自动收折；存在规划过期页或下游过期规格时展开并带重编路由
  const t = (key, params) => (params ? `${key}:${JSON.stringify(params)}` : key)
  const readyItems = scriptUi.buildScriptStageItems({
    projectId: 1,
    hasConfirmedOutline: true,
    outlineVersionNo: 1,
    hasScript: true,
    planStatus: 'confirmed',
    totalPages: 2,
    passedPages: 2,
    failedPages: 0,
    outdatedPages: 0,
    staleDownstreamPageNos: [],
    recompileTo: { path: '/image-specs', query: { project_id: '1', script_id: '101' } },
    onCreateScript: () => {},
    onGoPlan: () => {},
    onGoWrite: () => {},
    t,
  })
  assert.equal(stageStatus.summarizeStageItems(readyItems).allReady, true)

  const draftPlanItems = scriptUi.buildScriptStageItems({
    projectId: 1,
    hasConfirmedOutline: true,
    outlineVersionNo: 1,
    hasScript: true,
    planStatus: 'draft',
    totalPages: 2,
    passedPages: 0,
    failedPages: 0,
    outdatedPages: 0,
    staleDownstreamPageNos: [],
    recompileTo: null,
    onCreateScript: () => {},
    onGoPlan: () => {},
    onGoWrite: () => {},
    t,
  })
  assert.equal(draftPlanItems.find((item) => item.key === 'plan')?.status, 'pending')
  assert.equal(draftPlanItems.find((item) => item.key === 'write')?.status, 'notStarted')

  const staleItems = scriptUi.buildScriptStageItems({
    projectId: 1,
    hasConfirmedOutline: true,
    outlineVersionNo: 1,
    hasScript: true,
    planStatus: 'confirmed',
    totalPages: 2,
    passedPages: 1,
    failedPages: 0,
    outdatedPages: 1,
    staleDownstreamPageNos: [2],
    recompileTo: { path: '/image-specs', query: { project_id: '1', script_id: '101' } },
    onCreateScript: () => {},
    onGoPlan: () => {},
    onGoWrite: () => {},
    t,
  })
  assert.equal(staleItems.find((item) => item.key === 'write')?.status, 'stale')
  const downstream = staleItems.find((item) => item.key === 'downstream')
  assert.equal(downstream?.status, 'stale')
  assert.equal(downstream?.actionLabel, 'scripts.actions.goRecompile')
  assert.equal(stageStatus.summarizeStageItems(staleItems).allReady, false)

  // 已在 Step 2（write）时，隐藏重复的“进入页面脚本”动作按钮
  const onStep2Items = scriptUi.buildScriptStageItems({
    projectId: 1,
    activeStep: 'write',
    hasConfirmedOutline: true,
    outlineVersionNo: 1,
    hasScript: true,
    planStatus: 'confirmed',
    totalPages: 2,
    passedPages: 1,
    failedPages: 0,
    outdatedPages: 1,
    staleDownstreamPageNos: [],
    recompileTo: null,
    onCreateScript: () => {},
    onGoPlan: () => {},
    onGoWrite: () => {},
    t,
  })
  assert.equal(onStep2Items.find((item) => item.key === 'write')?.actionLabel, undefined)
})

test('ScriptPageEditorDrawer 接入 useUnsavedGuard、Ctrl/Cmd+S 与字段级 blocked 批注映射', async () => {
  const loader = createSrcLoader()
  const scriptUi = loader.load('components/scripts/scriptUi.ts')
  let confirmResult = false
  let confirmCalls = 0
  const emitted = []

  const comp = compileSfcSetup('components/scripts/ScriptPageEditorDrawer.vue', {
    '@element-plus/icons-vue': {},
    'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
    '@/components/scripts/ScriptReviewAnnotationBlock.vue': {},
    '@/components/scripts/scriptUi': scriptUi,
    '@/components/workspace/InfoTip.vue': {},
    '@/components/workspace/PageFolioBadge.vue': {},
    '@/composables/useUnsavedGuard': {
      useUnsavedGuard: ({ isDirty }) => ({
        dirty: vue.computed(() => Boolean(vue.toValue(isDirty))),
        confirmDiscard: async () => {
          confirmCalls += 1
          return confirmResult
        },
        bypassNextLeave: () => {},
        dispose: () => {},
      }),
    },
  })

  const form = vue.reactive({
    scene_id: 301,
    section_character_ids: [401],
    scene_conditions: { time_of_day: '清晨', weather: '薄雾', lighting: '暖灯', atmosphere: '' },
    visual_description: '林夏身穿工装在维修店执行原动作',
    composition: '中景',
    temporary_state: '',
    dialogue: '',
  })

  const props = vue.reactive({
    visible: true,
    page: {
      id: 1002,
      page_no: 2,
      script_source: 'manual',
      script_review_status: 'failed',
      script_review_error: '动作链',
      script_review_annotations: [
        {
          rule_id: 'single_moment',
          rule_name: '单一瞬间',
          reason: '动作链违规',
          source_path: '/pages/2/visual_description',
          target_field: 'visual_description',
          quote: '原动作',
          revision_suggestions: ['改为单一瞬间'],
        },
      ],
    },
    form,
    scenes: [{ id: 301, name: '雾港维修店' }],
    characters: [{ id: 401, name: '林夏' }],
    canSave: true,
    saving: false,
    isReadOnlyLocked: false,
  })

  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (event, ...args) => emitted.push([event, ...args]),
      expose() {},
    }),
  )

  try {
    // 刚打开无脏态，字段级批注映射到 visual_description
    assert.equal(state.isDirty.value, false)
    assert.equal(state.annotationsForField('visual_description').length, 1)
    assert.equal(state.annotationsForField('composition').length, 0)

    // 修改字段后触发脏态；尝试关闭被 useUnsavedGuard 拦截
    form.visual_description = '只保留检查齿轮的瞬间'
    assert.equal(state.isDirty.value, true)
    const blockedClose = await state.requestClose()
    assert.equal(blockedClose, false)
    assert.equal(confirmCalls, 1)

    // Ctrl+S 触发 save
    let prevented = false
    state.handleKeydown({
      ctrlKey: true,
      metaKey: false,
      key: 's',
      preventDefault() { prevented = true },
    })
    assert.equal(prevented, true)
    assert.equal(emitted.filter(([e]) => e === 'save').length, 1)

    // 运行锁态下 Ctrl+S 不得派发 save
    props.isReadOnlyLocked = true
    state.handleKeydown({
      ctrlKey: true,
      metaKey: false,
      key: 's',
      preventDefault() {},
    })
    assert.equal(emitted.filter(([e]) => e === 'save').length, 1)
    props.isReadOnlyLocked = false

    // 用户确认放弃后允许关闭并通知 update:visible=false
    confirmResult = true
    const allowedClose = await state.requestClose()
    assert.equal(allowedClose, true)
    assert.deepEqual(emitted.at(-1), ['update:visible', false])

    // 空必填字段点击保存时给出内联必填提示且不派发 save
    props.visible = true
    form.scene_id = null
    form.visual_description = ''
    form.composition = ''
    const beforeSaveCount = emitted.filter(([e]) => e === 'save').length
    state.handleSave()
    assert.equal(emitted.filter(([e]) => e === 'save').length, beforeSaveCount)
    assert.equal(state.sceneError.value, 'scripts.bindings.sceneRequired')
    assert.equal(state.visualDescriptionError.value, 'scripts.editor.visualDescriptionRequired')
    assert.equal(state.compositionError.value, 'scripts.editor.compositionRequired')
  } finally {
    scope.stop()
  }
})

test('ScriptPlanStep 保留 page_id、允许空情节点保存草稿、等待父保存成功再清脏态并在缩减页数时预览影响', async () => {
  const loader = createSrcLoader()
  const scriptUi = loader.load('components/scripts/scriptUi.ts')
  const pageFolio = loader.load('components/workspace/pageFolio.ts')
  const previewCalls = []
  const confirmCalls = []
  let nextSaveOk = false

  const comp = compileSfcSetup('components/scripts/ScriptPlanStep.vue', {
    '@element-plus/icons-vue': {},
    'element-plus': {
      ElMessage: { error() {}, warning() {}, success() {}, info() {} },
      ElMessageBox: {
        confirm: async (msg, title) => {
          confirmCalls.push({ msg, title })
        },
      },
    },
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (k) => k }) },
    '@/api/errors': { ...errorsMod, apiErrorMessage: (_e, _t, fb) => fb },
    '@/api/scripts': {
      previewScriptPlanImpact: async (scriptId, payload) => {
        previewCalls.push({ scriptId, payload })
        return {
          deleted_pages: [
            { page_id: 902, page_no: 2, has_script: true, image_count: 3, has_selected_image: true },
          ],
          outdated_page_nos: [1],
          stale_spec_page_nos: [],
          dropped_character_bindings: [],
        }
      },
    },
    '@/components/scripts/scriptUi': scriptUi,
    '@/components/workspace/OutputLanguageSelect.vue': {},
    '@/components/workspace/PageFolioBadge.vue': {},
    '@/components/workspace/pageFolio': pageFolio,
    '@/composables/useUnsavedGuard': {
      useUnsavedGuard: ({ isDirty }) => ({
        dirty: vue.computed(() => Boolean(vue.toValue(isDirty))),
        confirmDiscard: async () => true,
        bypassNextLeave: () => {},
        dispose: () => {},
      }),
    },
  })

  const props = vue.reactive({
    script: {
      id: 101,
      project_id: 1,
      title: '测试剧本',
      total_pages: 2,
      user_requirement: '',
      plan_status: 'draft',
      ready_page_count: 1,
      updated_at: '2026-10-01T00:00:00Z',
    },
    sections: [
      {
        id: 201,
        script_id: 101,
        section_no: 1,
        page_start: 1,
        page_end: 2,
        title: '第一段',
        description: '',
        scenes: [{ id: 301, name: '雾港' }],
        characters: [],
        pages: [
          { id: 901, page_no: 1, planned_scene_id: 301, plan_beat: '开场' },
          { id: 902, page_no: 2, planned_scene_id: 301, plan_beat: '推进' },
        ],
      },
    ],
    projectScenes: [{ id: 301, name: '雾港', status: 'approved' }],
    projectCharacters: [{ id: 11, name: '林夏', status: 'active' }],
    planningActive: false,
    savingPlan: false,
    confirmingPlan: false,
    unlockingPlan: false,
    creatingScene: false,
    llmConfigMissing: false,
    outputLanguage: null,
    inheritedLanguage: 'zh',
  })

  const emittedSaves = []
  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (event, ...args) => {
        if (event === 'save-plan') {
          emittedSaves.push(args[0])
          args[1]?.onDone?.(nextSaveOk)
        }
      },
      expose() {},
    }),
  )

  try {
    // 1. 清空 plan_beat 且缩减页数：草稿校验通过（确认校验拦截）
    state.draftSections.value[0].page_plans[0].plan_beat = ''
    state.draftSections.value[0].page_plans.pop()
    state.draftSections.value[0].page_end = 1
    state.draftTotalPages.value = 1
    state.planDirty.value = true

    assert.equal(state.draftValidationError.value, null)
    assert.equal(state.confirmValidationError.value, 'scripts.plan.validation.missingPageBeat')

    // 2. 缩减页数触发 preview-impact；父保存失败时保持 planDirty=true
    nextSaveOk = false
    const failedSave = await state.handleSavePlan()
    assert.equal(failedSave, false)
    assert.equal(previewCalls.length, 1)
    assert.equal(confirmCalls.length, 1)
    assert.equal(emittedSaves[0].sections[0].page_plans[0].page_id, 901)
    assert.equal(state.planDirty.value, true)

    // 3. 父保存成功时才清除 planDirty
    nextSaveOk = true
    const okSave = await state.handleSavePlan()
    assert.equal(okSave, true)
    assert.equal(state.planDirty.value, false)
  } finally {
    scope.stop()
  }
})

test('ScriptWritingStep 修复待审查筛选为 unreviewed、提供人工页保护与本地校验并通过入口', async () => {
  const loader = createSrcLoader()
  const scriptUi = loader.load('components/scripts/scriptUi.ts')

  const comp = compileSfcSetup('components/scripts/ScriptWritingStep.vue', {
    '@element-plus/icons-vue': {},
    'element-plus': { ElMessageBox: { confirm: async () => {} } },
    'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
    '@/components/scripts/scriptUi': scriptUi,
    '@/components/workspace/OutputLanguageSelect.vue': {},
    '@/components/workspace/PageFolioBadge.vue': {},
  })

  const pages = [
    {
      id: 1,
      section_id: 10,
      page_no: 1,
      plan_beat: '开场',
      plan_outdated: false,
      visual_description: '人工正文',
      script_source: 'manual',
      script_review_status: 'unreviewed',
      script_review_annotations: [],
    },
    {
      id: 2,
      section_id: 10,
      page_no: 2,
      plan_beat: '冲突',
      plan_outdated: true,
      visual_description: '异常正文',
      script_source: 'generated',
      script_review_status: 'failed',
      script_review_annotations: [
        { rule_id: 'single_moment', rule_name: '单一瞬间', reason: '包含先后动作', revision_suggestions: [] },
      ],
    },
  ]

  const props = vue.reactive({
    script: { id: 101, plan_status: 'confirmed', total_pages: 2 },
    sections: [{ id: 10, section_no: 1, title: '段一', page_start: 1, page_end: 2 }],
    pages,
    writingActive: false,
    llmConfigMissing: true,
    outputLanguage: null,
    timelineCount: 0,
  })

  const emitted = []
  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (e, ...args) => emitted.push([e, ...args]),
      expose() {},
    }),
  )

  try {
    state.statusFilter.value = 'pending'
    assert.deepEqual(state.filteredPages.value.map((p) => p.id), [1])
    assert.equal(state.filterCounts.value.pending, 1)
    assert.equal(state.filterCounts.value.failed, 1)
    assert.equal(state.filterCounts.value.outdated, 1)
    assert.equal(state.isManualProtected(pages[0]), true)
    assert.equal(state.canApproveManual(pages[0]), true)
    assert.equal(state.canApproveManual(pages[1]), false)
    assert.match(state.failedInlineSummary(pages[1]), /包含先后动作/)

    // 人工受保护页不允许触发 AI 重写
    await state.handleWriteSinglePage(pages[0])
    assert.equal(emitted.filter(([e]) => e === 'write-page').length, 0)

    // 长篇剧本分页切片与筛选重置：75 页默认每页 5 条，切换筛选自动回到第 1 页
    props.pages = Array.from({ length: 75 }, (_, idx) => ({
      id: idx + 1,
      section_id: 10,
      page_no: idx + 1,
      plan_beat: `节拍 ${idx + 1}`,
      plan_outdated: false,
      visual_description: `画面 ${idx + 1}`,
      script_source: 'generated',
      script_review_status: idx % 2 === 0 ? 'passed' : 'unreviewed',
      script_review_annotations: [],
    }))
    state.statusFilter.value = 'all'
    await vue.nextTick()
    assert.equal(state.filteredPages.value.length, 75)
    assert.equal(state.pageSize.value, 5)
    assert.equal(state.paginatedPages.value.length, 5)
    state.currentPage.value = 15
    assert.equal(state.paginatedPages.value.length, 5)
    assert.equal(state.paginatedPages.value[0].page_no, 71)
    state.statusFilter.value = 'passed'
    await vue.nextTick()
    assert.equal(state.currentPage.value, 1)
  } finally {
    scope.stop()
  }
})

test('ScriptCreateDialog 在已有规划时锁定总页数、格式化大纲版本标签并校验空标题', async () => {
  const loader = createSrcLoader()
  const datetimeMod = loader.load('utils/datetime.ts')

  const comp = compileSfcSetup('components/scripts/ScriptCreateDialog.vue', {
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (k) => k }) },
    '@/composables/useUnsavedGuard': {
      useUnsavedGuard: ({ isDirty }) => ({
        dirty: vue.computed(() => Boolean(vue.toValue(isDirty))),
        confirmDiscard: async () => false,
        bypassNextLeave: () => {},
        dispose: () => {},
      }),
    },
    '@/utils/datetime': datetimeMod,
  })

  const props = vue.reactive({
    visible: true,
    editingScript: {
      id: 101,
      title: '第 1 话',
      total_pages: 10,
      outline_version_id: 21,
      user_requirement: '',
      plan_status: 'draft',
    },
    outlineVersions: [
      {
        version_id: 21,
        version_no: 2,
        source: 'manual',
        status: 'confirmed',
        confirmed_at: '2026-10-01T08:00:00Z',
        created_at: '2026-10-01T07:00:00Z',
        updated_at: '2026-10-01T08:00:00Z',
      },
    ],
    saving: false,
  })

  const emitted = []
  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (e, ...args) => emitted.push([e, ...args]),
      expose() {},
    }),
  )

  try {
    assert.equal(state.totalPagesLocked.value, true)
    const label = state.formatOutlineOptionLabel(props.outlineVersions[0])
    assert.match(label, /^v2 · scripts\.config\.outlineConfirmed · scripts\.config\.outlineSourceManual · /)

    // 空标题提交给出内联错误且不派发 update
    state.form.title = '   '
    state.submit()
    assert.equal(state.titleError.value, 'scripts.dialog.titleRequired')
    assert.equal(emitted.filter(([e]) => e === 'update').length, 0)

    // 脏态关闭被 useUnsavedGuard 拦截
    assert.equal(state.isDirty.value, true)
    assert.equal(await state.requestClose(), false)

    // 有效标题保存时，锁定状态下不提交 total_pages
    state.form.title = '第 1 话修订'
    state.submit()
    const updateCall = emitted.find(([e]) => e === 'update')
    assert.ok(updateCall)
    assert.equal('total_pages' in updateCall[2], false)
  } finally {
    scope.stop()
  }
})

test('ScriptWorkspaceView 支持两步工作流（分段规划确认/解锁 + 页面脚本写作/复审/人工编辑/清空）与 URL 同步', async () => {
  const { FakeEventSource } = createFakeEventSource()
  const originalEventSource = global.EventSource
  global.EventSource = FakeEventSource

  const route = vue.reactive({
    path: '/scripts',
    fullPath: '/scripts?project_id=1&script_id=101',
    query: { project_id: '1', script_id: '101' },
  })
  const selectedProjectId = vue.ref(1)
  const loadingProjects = vue.ref(false)
  const cachedScriptByProject = new Map([[1, 101]])
  const planPayloads = []
  const writePayloads = []
  const reviewPayloads = []
  const savedPagePayloads = []
  const clearedPageIds = []
  const deletedScriptIds = []
  const notifications = []

  let jobsSingleton = null
  const loader = createSrcLoader({
    '@/api/jobs': {
      isActiveJobStatus: (status) => status === 'queued' || status === 'running',
      isTerminalJobStatus: (status) => ['succeeded', 'failed', 'suspended'].includes(status),
      jobEventsUrl: (id) => `/api/jobs/${id}/events`,
      listJobs: async () => [],
      getJob: async () => ({ id: 1, status: 'succeeded' }),
      suspendJob: async () => ({ id: 1, status: 'suspended' }),
    },
    pinia: {
      defineStore: (_name, setup) => () => {
        if (!jobsSingleton) jobsSingleton = setup()
        return jobsSingleton
      },
    },
  })
  const jobsStoreMod = loader.load('stores/jobs.ts')
  const useJobMod = loader.load('composables/useJob.ts')
  const planRunMod = loader.load('runs/scriptPlanning.ts')
  const writeRunMod = loader.load('runs/scriptWriting.ts')
  const workspaceActivityMod = loader.load('utils/workspaceActivity.ts')
  const scriptUiMod = loader.load('components/scripts/scriptUi.ts')
  const outlineUiMod = loader.load('components/outline/outlineUi.ts')

  let script101 = {
    id: 101,
    project_id: 1,
    outline_version_id: 21,
    outline_version_no: 1,
    title: '第 1 话',
    total_pages: 2,
    user_requirement: null,
    plan_status: 'confirmed',
    plan_confirmed_at: '2026-10-01T00:00:00Z',
    section_count: 1,
    ready_page_count: 2,
    passed_page_count: 1,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:00Z',
  }
  const page1 = {
    id: 1001,
    project_id: 1,
    script_id: 101,
    section_id: 201,
    section_no: 1,
    page_no: 1,
    planned_scene_id: 301,
    planned_scene_key: 'harbor',
    planned_scene_name: '雾港维修店',
    plan_beat: '开场检查机器',
    plan_version: 1,
    plan_outdated: false,
    scene_id: 301,
    scene_key: 'harbor',
    scene_name: '雾港维修店',
    character_keys: ['hero'],
    character_bindings: [{ id: 401, character_id: 11, character_key: 'hero', name: '林夏', outfit_variant_id: null }],
    scene_conditions: { time_of_day: '清晨', weather: '薄雾', lighting: '暖灯', atmosphere: '' },
    visual_description: '林夏穿蓝工装在维修店检查机器',
    composition: '中景',
    temporary_state: '',
    dialogue: '无',
    status: 'spec_ready',
    script_source: 'generated',
    script_plan_version: 1,
    script_review_status: 'passed',
    script_review_error: null,
    script_review_annotations: [],
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:00Z',
  }
  const page2 = {
    ...page1,
    id: 1002,
    page_no: 2,
    visual_description: '第 2 页画面描述',
    status: 'script_ready',
    script_source: 'manual',
    script_review_status: 'failed',
    script_review_error: '动作链',
    script_review_annotations: [],
  }

  let mountedHook = null

  const comp = compileSfcSetup('views/ScriptWorkspaceView.vue', {
    vue: {
      ...vue,
      onMounted: (fn) => { mountedHook = fn },
      onBeforeUnmount: () => {},
    },
    'vue-router': {
      useRoute: () => route,
      useRouter: () => ({
        replace: async (next) => { route.query = { ...next.query } },
        push: async (next) => { route.path = next.path; route.query = { ...next.query } },
      }),
    },
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (k) => k }) },
    '@element-plus/icons-vue': {},
    'element-plus': {
      ElMessage: {
        error: (msg) => notifications.push({ type: 'error', msg }),
        warning: (msg) => notifications.push({ type: 'warning', msg }),
        success: (msg) => notifications.push({ type: 'success', msg }),
        info: (msg) => notifications.push({ type: 'info', msg }),
      },
      ElMessageBox: { confirm: async () => {} },
    },
    '@/api/errors': { ...errorsMod, apiErrorMessage: (e, _t, fb) => e?.message || fb },
    '@/api/imageSpecs': { listDrawingImpact: async () => [{ page_id: 1001, page_no: 1, spec_stale: true }] },
    '@/api/outline': {
      listOutlineVersions: async () => [
        { version_id: 21, project_id: 1, version_no: 1, confirmed_at: '2026-10-01T00:00:00Z', status: 'active' },
      ],
      listProjectCharacters: async () => [{ id: 11, project_id: 1, character_key: 'hero', name: '林夏', status: 'active' }],
    },
    '@/api/visualSettings': {
      listStoryScenes: async () => [{ id: 301, project_id: 1, scene_key: 'harbor', name: '雾港维修店', status: 'approved' }],
      createStoryScene: async (_pid, payload) => ({ id: 302, project_id: 1, scene_key: 'dock', status: 'draft', ...payload }),
    },
    '@/api/scripts': {
      listProjectScripts: async () => [script101],
      createProjectScript: async (_pid, payload) => ({ ...script101, id: 102, title: payload.title || '新剧本', plan_status: 'empty' }),
      updateScript: async (id, payload) => ({ ...script101, id, ...payload }),
      deleteScript: async (id) => { deletedScriptIds.push(id) },
      generateScriptPlan: async (scriptId, payload) => {
        planPayloads.push({ scriptId, payload })
        return {
          script: script101,
          job: {
            id: 7701,
            kind: 'script_planning',
            lane: 'llm',
            project_id: 1,
            target_type: 'comic_script',
            target_id: scriptId,
            status: 'queued',
            cancel_requested: false,
            error_code: null,
            error_params: {},
            attempt: 0,
            created_at: '2026-10-01T00:00:00Z',
            updated_at: '2026-10-01T00:00:00Z',
          },
        }
      },
      saveScriptPlan: async (_scriptId, _payload) => {
        script101 = { ...script101, plan_status: 'draft' }
        return { script: script101, sections: [] }
      },
      confirmScriptPlan: async () => {
        script101 = { ...script101, plan_status: 'confirmed', plan_confirmed_at: '2026-10-01T01:00:00Z' }
        return { script: script101, created_outfits: 1, reused_outfits: 0, preserved_outfits: 0, skipped_characters: 0 }
      },
      unlockScriptPlan: async () => {
        script101 = { ...script101, plan_status: 'draft', plan_confirmed_at: null }
        return script101
      },
      listScriptSections: async () => [
        {
          id: 201,
          script_id: 101,
          section_no: 1,
          page_start: 1,
          page_end: 2,
          title: '段一',
          description: '内容',
          writing_status: 'succeeded',
          error_code: null,
          scenes: [{ id: 301, project_id: 1, scene_key: 'harbor', name: '雾港维修店' }],
          characters: [{ id: 401, script_id: 101, section_id: 201, section_no: 1, character_id: 11, character_key: 'hero', name: '林夏' }],
          pages: [page1, page2],
        },
      ],
      listScriptPages: async () => [page1, page2],
      listScriptScenes: async () => [{ id: 301, project_id: 1, scene_key: 'harbor', name: '雾港维修店' }],
      listScriptCharacters: async () => [{ id: 401, script_id: 101, section_id: 201, section_no: 1, character_id: 11, character_key: 'hero', name: '林夏' }],
      writeScriptPages: async (scriptId, payload) => {
        writePayloads.push({ scriptId, payload })
        return {
          script: script101,
          job: {
            id: 7702,
            kind: 'script_writing',
            lane: 'llm',
            project_id: 1,
            target_type: 'comic_script',
            target_id: scriptId,
            status: 'succeeded',
            cancel_requested: false,
            error_code: null,
            error_params: {},
            attempt: 1,
            created_at: '2026-10-01T00:00:00Z',
            updated_at: '2026-10-01T00:00:00Z',
          },
        }
      },
      reviewScriptPages: async (scriptId, payload) => {
        reviewPayloads.push({ scriptId, payload })
        return {
          script: script101,
          job: {
            id: 7703,
            kind: 'script_review',
            lane: 'llm',
            project_id: 1,
            target_type: 'comic_script',
            target_id: scriptId,
            status: 'succeeded',
            cancel_requested: false,
            error_code: null,
            error_params: {},
            attempt: 1,
            created_at: '2026-10-01T00:00:00Z',
            updated_at: '2026-10-01T00:00:00Z',
          },
        }
      },
      updatePageScript: async (pageId, payload) => {
        savedPagePayloads.push({ pageId, payload })
        return { ...page1, ...payload, id: pageId, script_source: 'manual' }
      },
      clearPageScript: async (pageId) => {
        clearedPageIds.push(pageId)
        return { ...page1, id: pageId, summary: null }
      },
      approvePageScriptManual: async (pageId) => ({
        ...page2,
        id: pageId,
        script_review_status: 'passed',
        script_review_error: null,
        script_review_annotations: [],
      }),
    },
    '@/api/settings': {
      listLLMConfigs: async () => ({
        active_config_id: 1,
        items: [{ id: 1, provider: 'deepseek', base_url: '', default_model: 'deepseek-chat', api_key_set: true, is_active: true }],
      }),
    },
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
    '@/composables/useJob': useJobMod,
    '@/runs/scriptPlanning': planRunMod,
    '@/runs/scriptWriting': writeRunMod,
    '@/stores/activityCenter': { useActivityCenterStore: () => ({ upsertActivity: () => {} }) },
    '@/stores/jobs': jobsStoreMod,
    '@/stores/projectContext': {
      useProjectContextStore: () => ({
        selectedProjectId,
        loadingProjects,
        refreshProjects: async () => {},
        getLastScriptId: (pid) => cachedScriptByProject.get(pid) ?? null,
        setLastScriptId: (pid, sid) => cachedScriptByProject.set(pid, sid),
      }),
    },
    '@/utils/workspaceActivity': workspaceActivityMod,
  })

  const scope = vue.effectScope()
  const state = scope.run(() => comp.setup({}, { emit() {}, expose() {} }))
  try {
    await mountedHook()
    await flush()

    // 1. 默认打开分段规划（plan），记录 script_id 并检测过期规格页
    assert.equal(state.selectedScriptId.value, 101)
    assert.equal(state.activeStep.value, 'plan')
    assert.deepEqual(state.staleDownstreamPageNos.value, [1])
    assert.deepEqual(state.imageSpecsTo.value, {
      path: '/image-specs',
      query: { project_id: '1', script_id: '101' },
    })

    // 2. 切换步进同步 ?tab=write 与 ?tab=plan，支持解锁规划、快速新建场景并重新确认
    state.setStep('write')
    assert.equal(state.activeStep.value, 'write')
    assert.equal(route.query.tab, 'write')
    state.setStep('plan')
    assert.equal(state.activeStep.value, 'plan')
    assert.equal(route.query.tab, 'plan')

    await state.handleUnlockPlan()
    assert.equal(state.currentScript.value?.plan_status, 'draft')
    await state.handleQuickCreateScene({ name: '老码头', location_type: 'outdoor' })
    assert.equal(state.projectScenes.value.length, 2)
    await state.handleConfirmPlan()
    assert.equal(state.currentScript.value?.plan_status, 'confirmed')

    // 3. Step 2 写作与复审接口参数正确透传
    await state.handleWriteSections([201], false)
    assert.deepEqual(writePayloads[0], {
      scriptId: 101,
      payload: { section_ids: [201], overwrite_passed: false, output_language: null },
    })
    await state.handleReviewPages([2])
    assert.deepEqual(reviewPayloads[0], {
      scriptId: 101,
      payload: { expected_pages: { 2: {page_id: 1002, plan_version: 1} }, output_language: null },
    })

    // 4. 编辑已有下游规格的 P01：去除硬编码 '无' 哨兵，保存后提示下游过期
    state.openEditPage(page1)
    assert.equal(state.editorForm.dialogue, '')
    state.editorForm.visual_description = '人工更新第 1 页画面描述'
    await state.handleSavePageScript()
    assert.equal(savedPagePayloads.length, 1)
    assert.equal(savedPagePayloads[0].pageId, 1001)
    assert.equal(savedPagePayloads[0].payload.dialogue, '')
    assert.ok(notifications.some((n) => n.msg === 'scripts.editor.savedWithDownstreamHint'))

    // 5. 清空单页脚本与删除剧本
    await state.handleClearPage(page2)
    assert.deepEqual(clearedPageIds, [1002])
    await state.handleDeleteScript()
    assert.deepEqual(deletedScriptIds, [101])
  } finally {
    scope.stop()
    jobsStoreMod.useJobsStore().disposeAll()
    global.EventSource = originalEventSource
  }
})

test('Phase 3B 源码静态红线校验：无常驻侧栏、无 fixed="right"、无红色 el-badge、无系统 Emoji、两步结构完整', () => {
  const phase3bFiles = [
    'views/ScriptWorkspaceView.vue',
    'components/scripts/ScriptCreateDialog.vue',
    'components/scripts/ScriptPlanStep.vue',
    'components/scripts/ScriptWritingStep.vue',
    'components/scripts/ScriptProgressDrawer.vue',
    'components/scripts/ScriptPageEditorDrawer.vue',
    'components/scripts/ScriptPageDetailDrawer.vue',
    'components/scripts/ScriptReviewAnnotationBlock.vue',
    'components/scripts/scriptUi.ts',
  ]
  const emojiRe = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u
  const legacyVarRe = /--(?:color-|text-main|panel-shadow|panel-border)/

  for (const rel of phase3bFiles) {
    const content = fs.readFileSync(path.join(SRC_ROOT, rel), 'utf8')
    assert.equal(content.includes('<el-badge'), false, `${rel} must not use el-badge`)
    assert.equal(content.includes('fixed="right"'), false, `${rel} must not use fixed="right"`)
    assert.equal(content.includes('script-sidebar'), false, `${rel} must not keep permanent sidebar`)
    assert.equal(emojiRe.test(content), false, `${rel} must not contain system emojis`)
    assert.equal(legacyVarRe.test(content), false, `${rel} must not use legacy CSS variables`)
    assert.equal(
      /<RouterLink[\s\S]{0,160}<el-button/m.test(content),
      false,
      `${rel} must not nest el-button inside RouterLink`,
    )
  }

  const scriptViewSource = fs.readFileSync(path.join(SRC_ROOT, 'views/ScriptWorkspaceView.vue'), 'utf8')
  assert.match(scriptViewSource, /<ScriptPlanStep\b/)
  assert.match(scriptViewSource, /<ScriptWritingStep\b/)
  assert.match(scriptViewSource, /<ScriptCreateDialog\b/)
  assert.doesNotMatch(scriptViewSource, /<nav[^>]*role="tablist"/)
  assert.match(scriptViewSource, /role="tablist"/)
  assert.match(scriptViewSource, /role="tabpanel"/)
  assert.match(scriptViewSource, /<h2\b/)
  assert.match(scriptViewSource, /:inherited-language=/)
  assert.doesNotMatch(scriptViewSource, /:timeline-count="timelineEvents\.length"/)

  const planStepSource = fs.readFileSync(path.join(SRC_ROOT, 'components/scripts/ScriptPlanStep.vue'), 'utf8')
  assert.match(planStepSource, /current_accessories/)
  assert.match(planStepSource, /grid-column:\s*1\s*\/\s*-1/)
  assert.match(planStepSource, /role="alert"/)
  assert.match(planStepSource, /content-visibility:\s*auto/)

  const writeStepSource = fs.readFileSync(path.join(SRC_ROOT, 'components/scripts/ScriptWritingStep.vue'), 'utf8')
  assert.match(writeStepSource, /content-visibility:\s*auto/)
  assert.match(writeStepSource, /v-memo=/)
  assert.match(writeStepSource, /<el-pagination\b/)
  assert.doesNotMatch(writeStepSource, /:<\s*\/strong>/)

  const messagesSrc = fs.readFileSync(path.join(SRC_ROOT, 'i18n/messages.ts'), 'utf8')
  const exportsObj = {}
  const transpiled = ts.transpileModule(messagesSrc, {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText
  const vm = require('node:vm')
  vm.runInNewContext(transpiled, { exports: exportsObj })
  assert.equal(exportsObj.messages.zh.scripts.steps.planTitle, '第 1 步：分段规划')
  assert.equal(exportsObj.messages.zh.scripts.steps.writeTitle, '第 2 步：页面脚本')
  assert.equal(exportsObj.messages.en.scripts.tabs.castScenes, 'Section Cast & Scenes')
  assert.notEqual(exportsObj.messages.en.scripts.tabs.castScenes, exportsObj.messages.en.nav.visualSettings)
})
