const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const Module = require('node:module')
const test = require('node:test')
const vue = require('vue')
const { parse, compileScript } = require('@vue/compiler-sfc')
const ts = require('typescript')
const { createSrcLoader, createFakeEventSource } = require('./helpers/ts-runtime.cjs')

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

test('scriptUi 正确解析 URL 页签与筛选、映射逐规则 JSON Pointer、判断脏态与下游过期及阶段就绪条', () => {
  const loader = createSrcLoader()
  const scriptUi = loader.load('components/scripts/scriptUi.ts')
  const stageStatus = loader.load('components/workspace/stageStatus.ts')

  // Tab 解析兼容历史 visual 并收敛为单层 3 页签
  assert.equal(scriptUi.parseScriptTab('pages'), 'pages')
  assert.equal(scriptUi.parseScriptTab('sections'), 'sections')
  assert.equal(scriptUi.parseScriptTab('cast-scenes'), 'cast-scenes')
  assert.equal(scriptUi.parseScriptTab('visual'), 'cast-scenes')
  assert.equal(scriptUi.parseScriptTab('bad'), 'pages')

  // 筛选解析
  assert.equal(scriptUi.parseScriptStatusFilter('failed'), 'failed')
  assert.equal(scriptUi.parseScriptStatusFilter('manual'), 'manual')
  assert.equal(scriptUi.parseScriptStatusFilter('other'), 'all')
  assert.equal(scriptUi.parsePositiveQueryInt('3'), 3)
  assert.equal(scriptUi.parsePositiveQueryInt('0'), null)
  assert.equal(scriptUi.parsePositiveQueryInt('abc'), null)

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
      source_path: '/pages/2/character_action',
      target_field: 'character_action',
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
  assert.equal(grouped.byField.character_action?.length, 1)
  assert.equal(grouped.byField['scene_conditions.weather']?.length, 1)
  assert.equal(grouped.byField.character_ids?.length, 1)
  assert.equal(grouped.byField.scene_id?.length, 1)
  assert.equal(grouped.unmapped.length, 1)
  assert.equal(grouped.unmapped[0].rule_id, 'core_story')

  // 脏态判定：character_ids 顺序无关，任一正文或条件改动即判脏
  const baseForm = {
    scene_id: 301,
    character_ids: [1, 2],
    scene_conditions: { time_of_day: '清晨', weather: '薄雾', lighting: '', atmosphere: '' },
    summary: '摘要',
    characters: '林夏',
    clothing: '工装',
    scene: '维修店',
    composition: '中景',
    character_action: '俯身倾听',
    dialogue: '',
  }
  const reordered = { ...baseForm, character_ids: [2, 1], scene_conditions: { ...baseForm.scene_conditions } }
  assert.equal(scriptUi.isScriptFormDirty(reordered, baseForm, 1, 1), false)
  assert.equal(
    scriptUi.isScriptFormDirty(
      { ...reordered, scene_conditions: { ...baseForm.scene_conditions, weather: '暴雨' } },
      baseForm,
      1,
      1,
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

  // StageStatusStrip 汇总：全部就绪自动收折；存在过期下游规格时展开并带重编路由
  const t = (key, params) => (params ? `${key}:${JSON.stringify(params)}` : key)
  const readyItems = scriptUi.buildScriptStageItems({
    projectId: 1,
    hasOutlineVersion: true,
    outlineVersionNo: 1,
    isOutlineConfirmed: true,
    llmConfigMissing: false,
    settingsApiTo: { path: '/settings', query: { tab: 'api' } },
    hasTask: true,
    taskStatus: 'succeeded',
    totalPages: 2,
    completedPages: 2,
    failedPages: 0,
    manualPendingPages: 0,
    pendingReviewPages: 0,
    canContinue: false,
    canReview: false,
    canGenerate: true,
    isActiveJob: false,
    staleDownstreamPageNos: [],
    recompileTo: { path: '/image-specs', query: { project_id: '1', script_task_id: '101' } },
    onOpenConfig: () => {},
    onFilterFailed: () => {},
    onReviewManual: () => {},
    onReviewPending: () => {},
    onContinue: () => {},
    t,
  })
  assert.equal(stageStatus.summarizeStageItems(readyItems).allReady, true)

  const staleItems = scriptUi.buildScriptStageItems({
    projectId: 1,
    hasOutlineVersion: true,
    outlineVersionNo: 1,
    isOutlineConfirmed: true,
    llmConfigMissing: false,
    settingsApiTo: { path: '/settings', query: { tab: 'api' } },
    hasTask: true,
    taskStatus: 'succeeded',
    totalPages: 2,
    completedPages: 1,
    failedPages: 0,
    manualPendingPages: 1,
    pendingReviewPages: 1,
    canContinue: false,
    canReview: true,
    canGenerate: true,
    isActiveJob: false,
    staleDownstreamPageNos: [2],
    recompileTo: { path: '/image-specs', query: { project_id: '1', script_task_id: '101' } },
    onOpenConfig: () => {},
    onFilterFailed: () => {},
    onReviewManual: () => {},
    onReviewPending: () => {},
    onContinue: () => {},
    t,
  })
  const downstream = staleItems.find((item) => item.key === 'downstream')
  assert.equal(downstream?.status, 'stale')
  assert.equal(downstream?.actionLabel, 'scripts.actions.goRecompile')
  assert.equal(stageStatus.summarizeStageItems(staleItems).allReady, false)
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
    character_ids: [401],
    scene_conditions: { time_of_day: '清晨', weather: '薄雾', lighting: '暖灯', atmosphere: '' },
    summary: '原摘要',
    characters: '林夏',
    clothing: '工装',
    scene: '维修店',
    composition: '中景',
    character_action: '原动作',
    dialogue: '',
  })

  const props = vue.reactive({
    visible: true,
    mode: 'edit',
    pageNo: 2,
    maxPageNo: 4,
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
          source_path: '/pages/2/character_action',
          target_field: 'character_action',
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
    // 刚打开无脏态，字段级批注映射到 character_action
    assert.equal(state.isDirty.value, false)
    assert.equal(state.annotationsForField('character_action').length, 1)
    assert.equal(state.annotationsForField('summary').length, 0)

    // 修改字段后触发脏态；尝试关闭被 useUnsavedGuard 拦截
    form.character_action = '只保留检查齿轮的瞬间'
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
  } finally {
    scope.stop()
  }
})

test('ScriptWorkspaceView 同步 3 页签/筛选到 URL、清理失效 script_task_id 缓存、复审已修改页、下游过期提示与双确认清空', async () => {
  const { FakeEventSource } = createFakeEventSource()
  const originalEventSource = global.EventSource
  global.EventSource = FakeEventSource

  const route = vue.reactive({
    path: '/scripts',
    fullPath: '/scripts?project_id=1&script_task_id=999&tab=sections&status=failed',
    query: { project_id: '1', script_task_id: '999', tab: 'sections', status: 'failed' },
  })
  const selectedProjectId = vue.ref(1)
  const projects = vue.ref([{ id: 1, title: '雾港故事' }])
  const loadingProjects = vue.ref(false)
  const cachedTaskByProject = new Map([[1, 999]])
  const clearedProjectIds = []
  const reviewedPayloads = []
  const savedPayloads = []
  let deleteAllCalls = 0
  const notifications = []

  let confirmImpl = async () => {}
  let promptImpl = async () => ({ value: '错误名字' })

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
      defineStore: (_name, setup) => {
        let singleton = null
        return () => {
          if (!singleton) singleton = setup()
          return singleton
        }
      },
    },
  })
  const jobsStoreMod = loader.load('stores/jobs.ts')
  const useJobMod = loader.load('composables/useJob.ts')
  const scriptRunMod = loader.load('runs/scriptGeneration.ts')
  const workspaceActivityMod = loader.load('utils/workspaceActivity.ts')
  const scriptUiMod = loader.load('components/scripts/scriptUi.ts')
  const outlineUiMod = loader.load('components/outline/outlineUi.ts')
  const shellNavigationMod = loader.load('components/layout/shellNavigation.ts')

  const task101 = {
    id: 101,
    project_id: 1,
    outline_version_id: 21,
    status: 'succeeded',
    mode: 'batch',
    total_pages: 2,
    target_page_no: null,
    user_requirement: null,
    section_plan: null,
    error_code: null,
    error_message: null,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: '2026-10-01T00:00:00Z',
  }
  const page1 = {
    id: 1001,
    project_id: 1,
    task_id: 101,
    section_id: 201,
    section_no: 1,
    scene_id: 301,
    scene_key: 'harbor',
    character_keys: ['hero'],
    page_no: 1,
    summary: '第 1 页',
    characters: '林夏',
    clothing: '蓝工装',
    scene: '维修店',
    composition: '中景',
    character_action: '检查机器',
    dialogue: '无',
    status: 'spec_ready',
    script_source: 'generated',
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
    summary: '第 2 页',
    script_source: 'manual',
    script_review_status: 'failed',
    script_review_error: '动作链',
    script_review_annotations: [
      {
        rule_id: 'single_moment',
        rule_name: '单一瞬间',
        reason: '动作链',
        source_path: '/pages/2/character_action',
        target_field: 'character_action',
        quote: '检查机器',
        revision_suggestions: ['改为单一动作'],
      },
    ],
  }

  let mountedHook = null
  let unmountedHook = null

  const comp = compileSfcSetup('views/ScriptWorkspaceView.vue', {
    vue: {
      ...vue,
      onMounted: (fn) => { mountedHook = fn },
      onBeforeUnmount: (fn) => { unmountedHook = fn },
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
      ElMessageBox: {
        confirm: (...args) => confirmImpl(...args),
        prompt: (...args) => promptImpl(...args),
      },
    },
    '@/api/errors': { ApiError: Error, apiErrorMessage: (e, _t, fb) => e?.message || fb },
    '@/api/imageSpecs': { listImageSpecs: async () => [{ page_id: 1001, page_no: 1, spec_stale: false }] },
    '@/api/jobs': {
      isActiveJobStatus: (s) => s === 'queued' || s === 'running',
      isTerminalJobStatus: (s) => ['succeeded', 'failed', 'suspended'].includes(s),
    },
    '@/api/outline': {
      resolveOutlineSession: async () => ({
        outline_versions: [{ version_id: 21, version_no: 1, confirmed_at: '2026-10-01T00:00:00Z', status: 'active', created_at: '2026-10-01T00:00:00Z', characters: [] }],
      }),
    },
    '@/api/scripts': {
      listProjectScriptTasks: async () => [task101],
      listScriptTaskPages: async () => [page1, page2],
      listScriptTaskSections: async () => [
        { id: 201, task_id: 101, section_no: 1, page_start: 1, page_end: 2, title: '段一', description: '内容', status: 'completed', error_message: null, pages: [] },
      ],
      listScriptTaskScenes: async () => [{ id: 301, task_id: 101, scene_key: 'harbor', name: '雾港维修店' }],
      listScriptTaskCharacters: async () => [{ id: 401, task_id: 101, section_id: 201, section_no: 1, character_key: 'hero', name: '林夏' }],
      reviewScriptPages: async (taskId, payload) => {
        reviewedPayloads.push({ taskId, payload })
        return {
          task: task101,
          job: { id: 8801, kind: 'script_review', lane: 'llm', project_id: 1, target_type: 'script_generation_task', target_id: taskId, status: 'succeeded', cancel_requested: false, error_code: null, error_params: {}, attempt: 1, created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z' },
        }
      },
      updatePageScript: async (projectId, pageNo, payload) => {
        savedPayloads.push({ projectId, pageNo, payload })
        return { ...page1, ...payload, page_no: pageNo, status: 'script_ready', script_source: 'manual', script_review_status: 'unreviewed', script_review_annotations: [] }
      },
      createPageScript: async () => page1,
      clearPageScript: async () => page1,
      deleteAllProjectPages: async () => {
        deleteAllCalls += 1
        return []
      },
      deleteScriptTaskSections: async () => undefined,
      startBatchScriptGeneration: async () => ({ task: task101, job: { id: 1, status: 'running' } }),
      continueScriptGeneration: async () => ({ task: task101, job: { id: 1, status: 'running' } }),
    },
    '@/api/settings': {
      listLLMConfigs: async () => ({
        active_config_id: 1,
        items: [{ id: 1, provider: 'deepseek', base_url: '', default_model: 'deepseek-chat', api_key_set: true, is_active: true }],
      }),
    },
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
    '@/composables/useJob': useJobMod,
    '@/runs/scriptGeneration': scriptRunMod,
    '@/stores/activityCenter': { useActivityCenterStore: () => ({ upsertActivity: () => {} }) },
    '@/stores/jobs': jobsStoreMod,
    '@/stores/projectContext': {
      useProjectContextStore: () => ({
        selectedProjectId,
        projects,
        loadingProjects,
        refreshProjects: async () => {},
        getLastScriptTaskId: (pid) => cachedTaskByProject.get(pid) ?? null,
        setLastScriptTaskId: (pid, tid) => cachedTaskByProject.set(pid, tid),
        clearLastScriptTaskId: (pid) => {
          clearedProjectIds.push(pid)
          cachedTaskByProject.delete(pid)
        },
      }),
    },
    '@/utils/datetime': { formatLocalDateTime: () => '10-01 09:00', formatLocalNowTime: () => '09:00' },
    '@/utils/workspaceActivity': workspaceActivityMod,
  })

  const scope = vue.effectScope()
  const state = scope.run(() => comp.setup({}, { emit() {}, expose() {} }))
  try {
    await mountedHook()
    await flush()

    // 1. 失效深链 script_task_id=999 必须清理 projectContext 中的过期缓存，且同步 URL 的 tab/status
    assert.equal(state.unavailableTaskId.value, 999)
    assert.ok(clearedProjectIds.includes(1))
    assert.equal(cachedTaskByProject.has(1), false)
    assert.equal(state.activeScriptTab.value, 'sections')
    assert.equal(state.pageStatusFilter.value, 'failed')

    // 2. 切回有效任务 101 并跳到分段 1 的页面脚本，URL 同步 ?section=1（默认 tab=pages 省略）
    state.selectedTaskId.value = 101
    await flush()
    state.viewSectionPages(1)
    await flush()
    assert.equal(state.activeScriptTab.value, 'pages')
    assert.equal(state.selectedSectionNo.value, 1)
    assert.equal(route.query.section, '1')
    assert.equal(route.query.tab, undefined)

    // 切到 cast-scenes 同步 ?tab=cast-scenes
    state.activeScriptTab.value = 'cast-scenes'
    await flush()
    assert.equal(route.query.tab, 'cast-scenes')

    // 3. 快捷操作「复审已修改页」仅提交人工已改待审页 [2]
    await state.reviewEditedPages()
    assert.equal(reviewedPayloads.length, 1)
    assert.deepEqual(reviewedPayloads[0], { taskId: 101, payload: { page_nos: [2] } })

    // 4. 编辑已有下游规格（spec_ready）的 P01：去除硬编码 '无' 哨兵，保存后触发下游生图准备过期提示
    state.openEditScript(page1)
    assert.equal(state.scriptForm.dialogue, '')
    state.scriptForm.summary = '人工更新第 1 页摘要'
    await state.saveManualScript()
    assert.equal(savedPayloads[0].payload.dialogue, '')
    assert.deepEqual(state.editedDownstreamStalePageNos.value, [1])
    assert.deepEqual(state.imageSpecsRecompileLocation.value, {
      path: '/image-specs',
      query: { project_id: '1', script_task_id: '101' },
    })

    // 5. 清空全项目脚本必须通过二次确认且核对项目名称
    await state.deleteAllScripts()
    assert.equal(deleteAllCalls, 0)
    assert.ok(notifications.some((n) => n.msg === 'scripts.messages.deleteAllStep2Mismatch'))

    promptImpl = async () => ({ value: '雾港故事' })
    await state.deleteAllScripts()
    assert.equal(deleteAllCalls, 1)
  } finally {
    unmountedHook?.()
    scope.stop()
    global.EventSource = originalEventSource
  }
})

test('Phase 3B 源码静态红线校验：无常驻侧栏、无 fixed="right"、无红色 el-badge、无系统 Emoji、英文不与 Visual Settings 撞名', () => {
  const phase3bFiles = [
    'views/ScriptWorkspaceView.vue',
    'components/scripts/ScriptRunConfigDrawer.vue',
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
  }

  const scriptViewSource = fs.readFileSync(path.join(SRC_ROOT, 'views/ScriptWorkspaceView.vue'), 'utf8')
  const batchDialogSource = fs.readFileSync(
    path.join(SRC_ROOT, 'components/scripts/ScriptRunConfigDrawer.vue'),
    'utf8',
  )
  assert.doesNotMatch(
    scriptViewSource,
    /\.script-context__select--(?:outline|task)\s*\{[^}]*width:\s*min\([^)]*100%/,
    'ScriptWorkspaceView context selects must use definite pixel widths instead of width: min(100%, ...) inside inline-flex',
  )
  assert.equal(
    scriptViewSource.includes('scripts.actions.openConfig'),
    false,
    'ScriptWorkspaceView must not render standalone Generation Setup button',
  )
  assert.match(
    batchDialogSource,
    /<el-dialog\b/,
    'ScriptRunConfigDrawer must present batch script configuration as a modal dialog',
  )

  // 确认英文页签不与 Visual Settings 撞名
  const messagesSrc = fs.readFileSync(path.join(SRC_ROOT, 'i18n/messages.ts'), 'utf8')
  const exportsObj = {}
  const transpiled = ts.transpileModule(messagesSrc, {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText
  const vm = require('node:vm')
  vm.runInNewContext(transpiled, { exports: exportsObj })
  assert.equal(exportsObj.messages.en.scripts.tabs.castScenes, 'Section Cast & Scenes')
  assert.notEqual(exportsObj.messages.en.scripts.tabs.castScenes, exportsObj.messages.en.nav.visualSettings)
  assert.equal(exportsObj.messages.zh.scripts.tabs.pages, '页面脚本')
  assert.equal(exportsObj.messages.zh.scripts.tabs.sections, '分段规划')
  assert.equal(exportsObj.messages.zh.scripts.tabs.castScenes, '分段角色与场景')
})
