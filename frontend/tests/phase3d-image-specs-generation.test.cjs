const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const Module = require('node:module')
const test = require('node:test')
const vm = require('node:vm')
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
    compileScript(descriptor, { id: `test-3d-${path.basename(relPath)}` }).content,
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
    if (id === '@/utils/imageUrl') return createSrcLoader().load('@/utils/imageUrl')
    if (id === '@/api/http') return createSrcLoader().load('@/api/http')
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
  for (let i = 0; i < 10; i += 1) {
    await vue.nextTick()
    await new Promise(setImmediate)
  }
}

test('imageSpecUi 正确解析格式、控制空结果自动展开抽屉并构建含过期重编动作的阶段条', () => {
  const loader = createSrcLoader()
  const ui = loader.load('components/imageSpecs/imageSpecUi.ts')
  const stageStatus = loader.load('components/workspace/stageStatus.ts')

  assert.equal(ui.parsePromptType('tag'), 'tag')
  assert.equal(ui.parsePromptType('natural_language'), 'natural_language')
  assert.equal(ui.parsePromptType('hybrid'), 'hybrid')
  assert.equal(ui.parsePromptType('invalid'), 'natural_language')

  const specs = [
    { id: 1, prompt_type: 'tag', positive_prompt: 'tag text' },
    { id: 2, prompt_type: 'hybrid', positive_prompt: 'hybrid text' },
  ]
  assert.equal(ui.resolvePageSpecForType(specs, 'tag')?.id, 1)
  assert.equal(ui.resolvePageSpecForType(specs, 'natural_language'), null)

  // 仅当有效任务、无 specs、无活跃编译且未被用户手动关闭时才自动打开抽屉
  assert.equal(
    ui.shouldAutoOpenSpecConfigDrawer({
      specsCount: 0,
      compilationActive: false,
      submitting: false,
      hasValidTask: true,
      targetUnavailable: false,
      legacyLocation: false,
      dismissedForTask: false,
    }),
    true,
  )
  assert.equal(
    ui.shouldAutoOpenSpecConfigDrawer({
      specsCount: 3,
      compilationActive: false,
      submitting: false,
      hasValidTask: true,
      targetUnavailable: false,
      legacyLocation: false,
      dismissedForTask: false,
    }),
    false,
  )
  assert.equal(
    ui.shouldAutoOpenSpecConfigDrawer({
      specsCount: 0,
      compilationActive: true,
      submitting: false,
      hasValidTask: true,
      targetUnavailable: false,
      legacyLocation: false,
      dismissedForTask: false,
    }),
    false,
  )
  assert.equal(
    ui.shouldAutoOpenSpecConfigDrawer({
      specsCount: 0,
      compilationActive: false,
      submitting: false,
      hasValidTask: true,
      targetUnavailable: false,
      legacyLocation: false,
      dismissedForTask: false,
      llmConfigMissing: true,
    }),
    false,
  )

  let recompiled = 0
  const staleItems = ui.buildImageSpecStageItems({
    hasTask: true,
    taskLabel: '脚本任务',
    taskDetail: '#101 · 2 页',
    openScriptsLabel: '前往分页脚本',
    scriptsLocation: { path: '/scripts' },
    llmMissing: false,
    llmLabel: 'LLM',
    llmMissingDetail: '缺省',
    openSettingsLabel: '去配置',
    settingsLlmLocation: { path: '/settings' },
    presetsReady: true,
    presetsLabel: '规划规则',
    presetsDetail: '1/1',
    managePresetsLabel: '管理规则',
    onManagePresets: () => {},
    totalPages: 2,
    validSpecPageCount: 1,
    staleSpecPageCount: 1,
    staleLabel: '过期页面',
    staleDetail: '1 页已过期',
    recompileStaleLabel: '仅重编过期页',
    canCompile: true,
    onRecompileStale: () => {
      recompiled += 1
    },
    resultLabel: '当前有效提示词',
    resultDetail: '1/2 页',
  })
  const staleSummary = stageStatus.summarizeStageItems(staleItems)
  assert.equal(staleSummary.overallTone, 'stale')
  assert.equal(staleSummary.staleCount, 1)
  const staleItem = staleItems.find((item) => item.key === 'stale')
  assert.equal(staleItem.actionLabel, '仅重编过期页')
  staleItem.onAction()
  assert.equal(recompiled, 1)

  // 全部就绪时收敛为 allReady 自动收折
  const readyItems = ui.buildImageSpecStageItems({
    hasTask: true,
    taskLabel: '脚本任务',
    taskDetail: '#101 · 2 页',
    openScriptsLabel: '前往分页脚本',
    scriptsLocation: { path: '/scripts' },
    llmMissing: false,
    llmLabel: 'LLM',
    llmMissingDetail: '缺省',
    openSettingsLabel: '去配置',
    settingsLlmLocation: { path: '/settings' },
    presetsReady: true,
    presetsLabel: '规划规则',
    presetsDetail: '1/1',
    managePresetsLabel: '管理规则',
    onManagePresets: () => {},
    totalPages: 2,
    validSpecPageCount: 2,
    staleSpecPageCount: 0,
    staleLabel: '过期页面',
    staleDetail: '',
    recompileStaleLabel: '仅重编过期页',
    canCompile: true,
    onRecompileStale: () => {},
    resultLabel: '当前有效提示词',
    resultDetail: '2/2 页',
  })
  assert.equal(stageStatus.summarizeStageItems(readyItems).allReady, true)
})

test('imageGenerationUi 正确映射暗室选图上下文、整本连看排序、整轨页数统计及过期提示词状态条', () => {
  const loader = createSrcLoader()
  const ui = loader.load('components/imageGeneration/imageGenerationUi.ts')
  const stageStatus = loader.load('components/workspace/stageStatus.ts')

  const ctx = ui.buildQuickPickerContextForPage(
    {
      page_id: 1001,
      page_no: 1,
      script_visual_description: '林夏在雾港维修店检查旧机器',
      script_composition: '俯身贴近外壳倾听',
      script_dialogue: '这声音是谁留下的？',
      reference_images: [
        {
          object_id: 12,
          object_url: '/api/objects/12/content',
          label: '林夏',
          role: 'identity_face',
          slot_label: '<image1>',
        },
        {
          object_id: null,
          object_url: '   ',
          label: '无效条目',
          role: null,
          slot_label: null,
        },
      ],
    },
    (role) => (role === 'identity_face' ? '脸部参考图' : role),
  )
  assert.equal(ctx.summary, '林夏在雾港维修店检查旧机器')
  assert.equal(ctx.characterAction, '俯身贴近外壳倾听')
  assert.equal(ctx.dialogue, '这声音是谁留下的？')
  assert.equal(ctx.references.length, 1)
  assert.equal(ctx.references[0].url, '/api/objects/12/content')
  assert.equal(ctx.references[0].label, '<image1> · 林夏 · 脸部参考图')
  assert.equal(ui.buildQuickPickerContextForPage({ page_id: 1, page_no: 1, images: [] }), null)

  // 整本连看按页码升序排列，保留中文摘要与候选图 URL
  const stripPages = ui.buildComicStripPages([
    {
      page_id: 202,
      page_no: 2,
      selected_image_id: null,
      images: [{ id: 21, object_url: '/api/objects/21/content' }],
      script_visual_description: '第二页摘要',
    },
    {
      page_id: 201,
      page_no: 1,
      selected_image_id: 11,
      images: [{ id: 11, object_url: '/api/objects/11/content' }],
      script_visual_description: '第一页摘要',
    },
  ])
  assert.deepEqual(
    stripPages.map((item) => item.page_no),
    [1, 2],
  )
  assert.equal(stripPages[0].summary, '第一页摘要')
  assert.equal(stripPages[1].selected_image_id, null)

  assert.equal(ui.countTrackAdoptedPages({ image_ids: { 1001: 91, 1002: 92, 1003: 93 } }), 3)

  // 存在过期规格时状态条透出 stale 项与直跳 /image-specs 入口
  const items = ui.buildImageGenerationStageItems({
    hasTask: true,
    taskLabel: '脚本任务',
    taskDetail: '已选择任务 #101',
    openScriptsLabel: '前往分页脚本',
    scriptsLocation: { path: '/scripts' },
    totalPages: 2,
    specReadyPageCount: 1,
    staleSpecPageCount: 1,
    specsLabel: '生图准备',
    specsDetail: '1/2 页',
    specsStaleLabel: '过期提示词',
    specsStaleDetail: '1 页已过期',
    openSpecsLabel: '前往生图准备',
    goRecompileLabel: '前往重编',
    imageSpecsLocation: { path: '/image-specs', query: { project_id: '1', script_id: '101' } },
    hasTool: true,
    toolLabel: '生图工具',
    toolDetail: '工具 A',
    manageToolsLabel: '管理工具',
    settingsToolsLocation: { path: '/settings', query: { tab: 'image-tools' } },
    generatedPageCount: 2,
    selectedImagePageCount: 2,
    resultsLabel: '候选与终稿',
    resultsDetail: '2/2',
  })
  const summary = stageStatus.summarizeStageItems(items)
  assert.equal(summary.overallTone, 'stale')
  const staleEntry = items.find((item) => item.key === 'specs-stale')
  assert.equal(staleEntry.actionLabel, '前往重编')
  assert.equal(staleEntry.to.path, '/image-specs')
})

test('ImageSpecWorkspaceView 过期缓存自动清理、默认直达结果列表、无规格自动展开抽屉且仅重编过期页传递 resume_existing=true', async () => {
  const { FakeEventSource } = createFakeEventSource()
  const originalEventSource = global.EventSource
  global.EventSource = FakeEventSource
  const local = new Map()
  global.localStorage = {
    getItem: (k) => local.get(k) ?? null,
    setItem: (k, v) => local.set(k, v),
  }

  let jobsSingleton = null
  const jobsApi = {
    isActiveJobStatus: (s) => s === 'queued' || s === 'running',
    isTerminalJobStatus: (s) => s === 'succeeded' || s === 'failed' || s === 'suspended',
    jobEventsUrl: (id) => `/api/jobs/${id}/events`,
    listJobs: async () => [],
    getJob: async () => null,
    suspendJob: async () => null,
  }
  const loader = createSrcLoader({
    '@/api/jobs': jobsApi,
    pinia: {
      defineStore: (_n, setup) => () => {
        if (!jobsSingleton) jobsSingleton = setup()
        return jobsSingleton
      },
    },
  })
  const jobsStoreMod = loader.load('stores/jobs.ts')
  const useJobMod = loader.load('composables/useJob.ts')
  const specRunMod = loader.load('runs/imageSpecCompile.ts')
  const imageSpecUiMod = loader.load('components/imageSpecs/imageSpecUi.ts')
  const outlineUiMod = loader.load('components/outline/outlineUi.ts')
  const shellNavigationMod = loader.load('components/layout/shellNavigation.ts')
  const workspaceActivityMod = loader.load('utils/workspaceActivity.ts')
  const promptLangMod = loader.load('composables/usePromptLanguage.ts')

  const cachedTasks = new Map([[1, 999]])
  const clearedProjects = []
  const compilePayloads = []
  const updatedSpecs = []
  const resetSpecIds = []
  let specItems = []
  const selectedProjectId = vue.ref(1)
  const projects = vue.ref([{ id: 1, title: '雾港故事' }])
  const route = vue.reactive({ path: '/image-specs', query: { project_id: '1' } })
  const router = {
    replace: async (next) => {
      route.query = { ...next.query }
    },
    push: async (next) => {
      route.path = next.path
      route.query = { ...next.query }
    },
  }
  let mountedHook = null
  let unmountedHook = null

  const comp = compileSfcSetup('views/ImageSpecWorkspaceView.vue', {
    vue: {
      ...vue,
      onMounted: (fn) => {
        mountedHook = fn
      },
      onBeforeUnmount: (fn) => {
        unmountedHook = fn
      },
    },
    pinia: { storeToRefs: (store) => store },
    'vue-router': { useRoute: () => route, useRouter: () => router },
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (k) => k }) },
    'element-plus': {
      ElMessage: { error: () => {}, warning: () => {}, success: () => {}, info: () => {} },
      ElMessageBox: { confirm: async () => {} },
    },
    '@element-plus/icons-vue': {},
    '@/api/errors': { ...errorsMod, apiErrorMessage: (_e, _t, fallback) => fallback },
    '@/api/imageGeneration': { listImageGenerationTools: async () => [] },
    '@/api/jobs': jobsApi,
    '@/api/outline': {
      listProjectCharacters: async () => [{ id: 11, name: '林夏' }],
    },
    '@/api/visualSettings': {
      listVisualAssets: async () => [
        {
          id: 501,
          project_id: 1,
          entity_type: 'character',
          character_id: 11,
          scene_id: null,
          prop_id: null,
          role: 'identity_face',
          version: 1,
          status: 'approved',
          object_id: 501,
          object_url: '/api/objects/501/content',
        },
        {
          id: 502,
          project_id: 1,
          entity_type: 'scene',
          character_id: null,
          scene_id: 21,
          prop_id: null,
          role: 'scene_master',
          version: 1,
          status: 'approved',
          object_id: 502,
          object_url: '/api/objects/502/content',
        },
      ],
      listProjectScenes: async () => [{ id: 21, name: '雾港维修店' }],
      listProjectProps: async () => [{ id: 31, name: '怀表' }],
    },
    '@/api/scripts': {
      listProjectScripts: async () => [{ id: 101, project_id: 1, title: '第 1 话', total_pages: 2, plan_status: 'confirmed' }],
      listScriptPages: async () => [{id:1001,page_no:1},{id:1002,page_no:2}],
    },
    '@/api/settings': {
      listLLMConfigs: async () => ({
        active_config_id: 1,
        items: [{ id: 1, provider: 'deepseek', base_url: '', default_model: 'deepseek-chat', api_key_set: true, is_active: true }],
      }),
    },
    '@/api/imageSpecs': {
      listImageSpecPresets: async () => [
        { id: 1, name: '规划', kind: 'shot_planner_system_prompt', is_default: true },
        { id: 2, name: '负向', kind: 'negative_prompt', is_default: true },
      ],
      listImageSpecs: async () => specItems,
      listImageSpecCompilations: async () => [],
      getImageSpecCompilation: async () => null,
      compileImageSpecs: async (scriptId, payload) => {
        compilePayloads.push({ scriptId, payload })
        return {
          job: {
            id: 5001,
            kind: 'image_spec_compile',
            lane: 'llm',
            project_id: 1,
            target_type: 'image_spec_compilation',
            target_id: 301,
            status: 'queued',
            cancel_requested: false,
            error_code: null,
            error_params: {},
            attempt: 0,
            created_at: '2026-10-01T00:00:00Z',
            updated_at: '2026-10-01T00:00:00Z',
          },
          task: {
            id: 301,
            script_id: scriptId,
            source_hash: 'h',
            status: 'pending',
            total_pages: 2,
            completed_pages: 0,
            total_specs: 6,
            completed_specs: 0,
            failed_pages: [],
            error_code: null,
            error_message: null,
            created_at: '2026-10-01T00:00:00Z',
            updated_at: '2026-10-01T00:00:00Z',
          },
        }
      },
      createManualImageSpec: async (pageId, payload) => ({
        id: 900 + pageId,
        page_id: pageId,
        page_no: 1,
        shot_plan_id: null,
        prompt_type: payload.prompt_type,
        source: 'manual',
        positive_prompt: payload.positive_prompt,
        spec_stale: false,
        stale_reasons: [],
        warnings: [],
        spec: { reference_plan: { items: [] } },
      }),
      updateImageSpec: async (specId, payload) => {
        updatedSpecs.push({ specId, payload })
        const existing = specItems.find((s) => s.id === specId)
        return {
          ...existing,
          source: 'manual',
          positive_prompt: payload.positive_prompt,
          negative_prompt: payload.negative_prompt,
          spec_stale: false,
          stale_reasons: [],
        }
      },
      resetImageSpec: async (specId) => {
        resetSpecIds.push(specId)
        const existing = specItems.find((s) => s.id === specId)
        return {
          ...existing,
          source: 'compiled',
          positive_prompt: 'restored-compiled',
        }
      },
    },
    '@/components/imageSpecs/ImageSpecConfigDrawer.vue': {},
    '@/components/imageSpecs/ImageSpecEditorDrawer.vue': {},
    '@/components/imageSpecs/imageSpecUi': imageSpecUiMod,
    '@/components/jobs/JobInlineBanner.vue': {},
    '@/components/layout/ProjectManagerDialog.vue': {},
    '@/components/layout/shellNavigation': shellNavigationMod,
    '@/components/outline/outlineUi': outlineUiMod,
    '@/components/workspace/DrawingVersionSelector.vue': {},
    '@/components/workspace/EmptyGuidance.vue': {},
    '@/components/workspace/InfoTip.vue': {},
    '@/components/workspace/PageFolioBadge.vue': {},
    '@/components/workspace/ReferenceImagePlan.vue': {},
    '@/components/workspace/StageStatusStrip.vue': {},
    '@/components/workspace/WorkspaceContextBar.vue': {},
    '@/composables/useJob': useJobMod,
    '@/composables/usePromptLanguage': promptLangMod,
    '@/runs/imageSpecCompile': specRunMod,
    '@/stores/activityCenter': { useActivityCenterStore: () => ({ upsertActivity: () => {} }) },
    '@/stores/jobs': jobsStoreMod,
    '@/stores/projectContext': {
      useProjectContextStore: () => ({
        selectedProjectId,
        projects,
        refreshProjects: async () => {},
        getLastScriptId: (pid) => cachedTasks.get(pid) ?? null,
        setLastScriptId: (pid, tid) => cachedTasks.set(pid, tid),
        clearLastScriptId: (pid) => {
          clearedProjects.push(pid)
          cachedTasks.delete(pid)
        },
      }),
    },
    '@/utils/workspaceActivity': workspaceActivityMod,
  })

  const scope = vue.effectScope()
  const state = scope.run(() => comp.setup({}, { emit() {}, expose() {} }))
  try {
    await mountedHook()
    await flush()

    // 过期缓存 999 必须被清理并落到可用任务 101；尚无 specs 时保持抽屉收起不自动弹开抢占首屏
    assert.ok(clearedProjects.includes(1))
    assert.equal(state.selectedTaskId.value, 101)
    assert.equal(cachedTasks.get(1), 101)
    assert.equal(state.configDrawerVisible.value, false)
    assert.equal(state.llmConfigMissing.value, false)

    // 有已编译过期规格时抽屉保持收起，阶段条提供「仅重编过期页」且提交 resume_existing=true
    specItems = ['tag', 'natural_language', 'hybrid'].map((type, idx) => ({
      id: idx + 1,
      page_id: 1001,
      page_no: 1,
      prompt_type: type,
      source: 'compiled',
      spec_stale: true,
      stale_reasons: ['page_script_changed'],
      positive_prompt: `prompt-${type}`,
      negative_prompt: '',
      warnings: [],
      spec: { prompt_language: 'zh', reference_plan: { items: [] } },
    }))
    await state.loadTask()
    await flush()
    assert.equal(state.configDrawerVisible.value, false)
    const staleItem = state.stageStatusItems.value.find((item) => item.key === 'stale')
    assert.ok(staleItem)
    assert.equal(staleItem.status, 'stale')
    staleItem.onAction()
    await flush()
    assert.equal(compilePayloads.length, 1)
    assert.equal(compilePayloads[0].payload.resume_existing, true)
    assert.equal(compilePayloads[0].payload.propose_manual, false)

    // 人工编辑与重置单页 ImageSpec：从详情抽屉打开编辑器自动关闭详情抽屉，保存后标记 manual 并替换列表，重置恢复 compiled
    state.openDetail(state.specs.value[1])
    assert.equal(state.detailVisible.value, true)
    state.openSpecEditor(state.specs.value[1])
    assert.equal(state.detailVisible.value, false, '打开编辑抽屉时必须关闭详情抽屉防止双抽屉叠加')
    assert.equal(state.editorVisible.value, true)
    await state.saveEditedSpec(2, {
      positive_prompt: '人工精修提示词',
      reference_asset_ids: [501, 502],
    })
    assert.equal(updatedSpecs.length, 1)
    assert.equal(state.editorVisible.value, false)
    assert.equal(state.specs.value.find((s) => s.id === 2)?.source, 'manual')
    assert.equal(state.specs.value.find((s) => s.id === 2)?.positive_prompt, '人工精修提示词')
    assert.equal(state.assetOwnerLabel(state.approvedAssets.value[0]), '林夏')
    assert.equal(state.assetOwnerLabel(state.approvedAssets.value[1]), '雾港维修店')

    await state.resetEditedSpec(state.specs.value.find((s) => s.id === 2))
    assert.deepEqual(resetSpecIds, [2])
    assert.equal(state.specs.value.find((s) => s.id === 2)?.source, 'compiled')
    assert.equal(state.specs.value.find((s) => s.id === 2)?.positive_prompt, 'restored-compiled')

    // 手动打开抽屉后，焦点刷新（loadTask）不得强行关闭用户正在编辑的抽屉
    state.specCompilations.value = [
      {
        id: 302,
        script_id: 101,
        source_hash: 'h',
        status: 'succeeded',
        total_pages: 2,
        completed_pages: 1,
        total_specs: 6,
        completed_specs: 3,
        failed_pages: [{ page_no: 2 }],
        error_code: null,
        error_message: null,
        created_at: '2026-10-01T00:00:00Z',
        updated_at: '2026-10-01T00:00:00Z',
      },
    ]
    state.selectedCompilationId.value = 302
    assert.ok(state.historicalCompileBanner.value)
    assert.equal(state.historicalCompileBanner.value.status, 'failed')
    assert.deepEqual(state.historicalCompileBanner.value.failedPages, [2])

    state.openConfigDrawer('config')
    assert.equal(state.configDrawerVisible.value, true)
    await state.loadTask()
    await flush()
    assert.equal(state.configDrawerVisible.value, true)

    // 关闭配置抽屉后不会因后续 query 变化重复弹出
    state.handleConfigDrawerVisibleChange(false)
    await flush()
    assert.equal(state.configDrawerVisible.value, false)

    // 省略 project_id 且携带失效 script_id 深链时，也必须识别失效并清理缓存
    cachedTasks.set(1, 101)
    clearedProjects.length = 0
    route.query = { script_id: '9999' }
    await state.loadProject()
    await flush()
    assert.equal(state.taskLocationUnavailable.value, true)
    assert.ok(clearedProjects.includes(1))
  } finally {
    unmountedHook?.()
    scope.stop()
    jobsStoreMod.useJobsStore().disposeAll()
    global.EventSource = originalEventSource
  }
})

test('ImageGenerationWorkspaceView 透出暗室选图脚本与参考上下文、支持整本连看，且采用整套候选前强制二次确认', async () => {
  const { FakeEventSource } = createFakeEventSource()
  const originalEventSource = global.EventSource
  global.EventSource = FakeEventSource
  const local = new Map()
  global.localStorage = {
    getItem: (k) => local.get(k) ?? null,
    setItem: (k, v) => local.set(k, v),
  }

  let jobsSingleton = null
  const jobsApi = {
    isActiveJobStatus: (s) => s === 'queued' || s === 'running',
    isTerminalJobStatus: (s) => s === 'succeeded' || s === 'failed' || s === 'suspended',
    jobEventsUrl: (id) => `/api/jobs/${id}/events`,
    listJobs: async () => [],
    getJob: async () => null,
    suspendJob: async () => null,
  }
  const loader = createSrcLoader({
    '@/api/jobs': jobsApi,
    pinia: {
      defineStore: (_n, setup) => () => {
        if (!jobsSingleton) jobsSingleton = setup()
        return jobsSingleton
      },
    },
  })
  const jobsStoreMod = loader.load('stores/jobs.ts')
  const useJobMod = loader.load('composables/useJob.ts')
  const genRunMod = loader.load('runs/imageGeneration.ts')
  const evalRunMod = loader.load('runs/consistencyEvaluation.ts')
  const imageGenerationUiMod = loader.load('components/imageGeneration/imageGenerationUi.ts')
  const shellNavigationMod = loader.load('components/layout/shellNavigation.ts')
  const workspaceActivityMod = loader.load('utils/workspaceActivity.ts')

  const confirmCalls = []
  let shouldConfirmAdopt = false
  let pendingConfirmResolve = null
  const adoptedIds = []
  const selectedImageCalls = []
  const cachedTasks = new Map([[1, 888]])
  const clearedProjects = []
  const selectedProjectId = vue.ref(1)
  const projects = vue.ref([{ id: 1, title: '雾港故事' }])
  const route = vue.reactive({ path: '/image-generation', query: { project_id: '1' } })
  const router = {
    replace: async (next) => {
      route.query = { ...next.query }
    },
    push: async (next) => {
      route.path = next.path
      route.query = { ...next.query }
    },
  }
  let mountedHook = null
  let unmountedHook = null

  const comp = compileSfcSetup('views/ImageGenerationWorkspaceView.vue', {
    vue: {
      ...vue,
      onMounted: (fn) => {
        mountedHook = fn
      },
      onBeforeUnmount: (fn) => {
        unmountedHook = fn
      },
    },
    pinia: { storeToRefs: (store) => store },
    'vue-router': { useRoute: () => route, useRouter: () => router, RouterLink: {} },
    'vue-i18n': {
      useI18n: () => ({
        locale: vue.ref('zh'),
        te: (k) => k === 'visualSettings.roleLabels.identity_face',
        t: (key, values = {}) =>
          key === 'visualSettings.roleLabels.identity_face'
            ? '脸部参考图'
            : `${key}:${JSON.stringify(values)}`,
      }),
    },
    'element-plus': {
      ElMessage: { error: () => {}, warning: () => {}, success: () => {}, info: () => {} },
      ElMessageBox: {
        confirm: async (message, title) => {
          confirmCalls.push({ message, title })
          if (pendingConfirmResolve) {
            await new Promise((resolve) => {
              const prev = pendingConfirmResolve
              pendingConfirmResolve = () => {
                prev?.()
                resolve()
              }
            })
          }
          if (!shouldConfirmAdopt) throw 'cancel'
        },
      },
    },
    '@element-plus/icons-vue': {},
    '@/api/errors': { ...errorsMod, apiErrorMessage: (_e, _t, fallback) => fallback },
    '@/api/imageSpecs': {
      listImageSpecPresets: async () => [],
      renderNegativePresetForPromptType: () => '',
    },
    '@/api/jobs': jobsApi,
    '@/api/scripts': {
      listProjectScripts: async () => [{ id: 101, project_id: 1, title: '第 1 话', total_pages: 2, plan_status: 'confirmed' }],
      listScriptPages: async () => [{id:1001,page_no:1},{id:1002,page_no:2}],
    },
    '@/api/imageGeneration': {
      listImageGenerationTools: async () => [
        { id: 1, name: '测试工具', provider: 'comfyui', prompt_type: 'natural_language', is_default: true, bindings: { bindings: [] } },
        {
          id: 2,
          name: '混合工具',
          provider: 'comfyui',
          prompt_type: 'hybrid',
          is_default: false,
          bindings: {
            bindings: [
              { source: 'render.width', node_id: '8', input_name: 'width' },
              { source: 'render.height', node_id: '8', input_name: 'height' },
            ],
          },
        },
      ],
      listGenerationBatches: async () => [],
      selectGeneratedImage: async (pageId, imageId, options) => {
        selectedImageCalls.push({ pageId, imageId, options })
        return {
          page_id: pageId,
          page_no: pageId === 1001 ? 1 : 2,
          prompt_type: options?.promptType ?? 'natural_language',
          positive_prompt: '选图后保留提示词',
          status: 'spec_ready',
          selected_image_id: imageId,
          latest_spec_id: 22,
          spec_stale: true,
          spec_warnings: [],
          completed_candidates: 1,
          images: [{ id: imageId, page_id: pageId, object_id: imageId, object_url: `/api/objects/${imageId}/content`, is_selected: true }],
          script_visual_description: '第二页剧情摘要',
          script_composition: '举起齿轮观察',
          script_dialogue: '这是父亲的缩写',
          reference_images: [],
        }
      },
      listImageGenerationPages: async () => [
        {
          page_id: 1002,
          selection_revision: 3,
          page_no: 2,
          prompt_type: 'natural_language',
          positive_prompt: '第二页提示词',
          status: 'spec_ready',
          selected_image_id: null,
          latest_spec_id: 22,
          spec_stale: true,
          spec_warnings: [],
          completed_candidates: 1,
          images: [{ id: 902, page_id: 1002, object_id: 902, object_url: '/api/objects/902/content', is_selected: false }],
          script_visual_description: '第二页剧情摘要',
          script_composition: '举起齿轮观察',
          script_dialogue: '这是父亲的缩写',
          reference_images: [],
        },
        {
          page_id: 1001,
          page_no: 1,
          prompt_type: 'natural_language',
          positive_prompt: '第一页提示词',
          status: 'spec_ready',
          selected_image_id: 901,
          latest_spec_id: 21,
          spec_stale: false,
          spec_warnings: [],
          completed_candidates: 1,
          images: [{ id: 901, page_id: 1001, object_id: 901, object_url: '/api/objects/901/content', is_selected: true }],
          script_visual_description: '第一页剧情摘要',
          script_composition: '俯身贴近外壳倾听',
          script_dialogue: '这声音是谁留下的？',
          reference_images: [
            {
              object_id: 401,
              object_url: '/api/objects/401/content',
              label: '林夏',
              role: 'identity_face',
              slot_label: '<image1>',
            },
          ],
        },
      ],
    },
    '@/api/consistencyEvaluation': {
      getConsistencyReadiness: async () => ({ ready: false, errors: [], warnings: [], incomplete_tracks: [] }),
      listConsistencyEvaluations: async () => [],
      adoptConsistencyTrack: async (id) => {
        adoptedIds.push(id)
        return { id, candidate_index: 2, status: 'passed', passed: true, image_ids: { 1001: 901, 1002: 902 }, details: {}, metrics: {}, adopted_at: 'now' }
      },
    },
    '@/api/references': {},
    '@/api/visualSettings': {},
    '@/components/imageGeneration/ImageGenerationAdvancedDrawer.vue': {},
    '@/components/imageGeneration/imageGenerationUi': imageGenerationUiMod,
    '@/components/jobs/JobInlineBanner.vue': {},
    '@/components/jobs/JobStatusBadge.vue': {},
    '@/components/layout/ProjectManagerDialog.vue': {},
    '@/components/layout/shellNavigation': shellNavigationMod,
    '@/components/workspace/ComicQuickPicker.vue': {},
    '@/components/workspace/ComicStripPreviewModal.vue': {},
    '@/components/workspace/DrawingVersionSelector.vue': {},
    '@/components/workspace/EmptyGuidance.vue': {},
    '@/components/workspace/InfoTip.vue': {},
    '@/components/workspace/PageFolioBadge.vue': {},
    '@/components/workspace/ReferenceImagePlan.vue': {},
    '@/components/workspace/StageStatusStrip.vue': {},
    '@/components/workspace/WorkspaceContextBar.vue': {},
    '@/composables/useJob': useJobMod,
    '@/runs/consistencyEvaluation': evalRunMod,
    '@/runs/imageGeneration': genRunMod,
    '@/stores/activityCenter': { useActivityCenterStore: () => ({ upsertActivity: () => {} }) },
    '@/stores/jobs': jobsStoreMod,
    '@/stores/projectContext': {
      useProjectContextStore: () => ({
        selectedProjectId,
        projects,
        refreshProjects: async () => {},
        getLastScriptId: (pid) => cachedTasks.get(pid) ?? null,
        setLastScriptId: (pid, tid) => cachedTasks.set(pid, tid),
        clearLastScriptId: (pid) => {
          clearedProjects.push(pid)
          cachedTasks.delete(pid)
        },
      }),
    },
    '@/utils/datetime': { formatLocalNowTime: () => '09:00', formatLocalDateTime: () => '2026-10-01 09:00' },
    '@/utils/comfyWorkflowParser': createSrcLoader().load('@/utils/comfyWorkflowParser'),
    '@/utils/resolutionPresets': createSrcLoader().load('@/utils/resolutionPresets'),
    '@/utils/workspaceActivity': workspaceActivityMod,
  })

  const scope = vue.effectScope()
  const state = scope.run(() => comp.setup({}, { emit() {}, expose() {} }))
  try {
    await mountedHook()
    await flush()

    // 1. 过期缓存 888 被清理，回落到 101；存在过期规格时状态条出现 stale 项
    assert.ok(clearedProjects.includes(1))
    assert.equal(state.selectedTaskId.value, 101)
    assert.equal(
      state.stageStatusItems.value.some((item) => item.key === 'specs-stale' && item.status === 'stale'),
      true,
    )

    // 2. 整本连看按 P01->P02 升序映射，并支持点击空缺页直跳暗室选图
    assert.deepEqual(
      state.comicStripPages.value.map((p) => p.page_no),
      [1, 2],
    )
    state.openQuickPickerForPage(1001)
    assert.equal(state.quickDialog.value, true)
    assert.equal(state.quickPageId.value, 1001)
    assert.equal(state.quickPageContext.value.summary, '第一页剧情摘要')
    assert.equal(state.quickPageContext.value.characterAction, '俯身贴近外壳倾听')
    assert.equal(state.quickPageContext.value.dialogue, '这声音是谁留下的？')
    assert.equal(state.quickPageContext.value.references.length, 1)
    assert.equal(state.quickPageContext.value.references[0].label, '<image1> · 林夏 · 脸部参考图')

    // 3. 采用整套候选前必须弹二次确认且注明影响页数；取消不发起 API，确认才执行
    const track = {
      id: 77,
      candidate_index: 2,
      status: 'passed',
      passed: true,
      image_ids: { 1001: 901, 1002: 902 },
      details: {},
      metrics: {},
      adopted_at: null,
    }
    state.consistencyTask.value = {
      id: 9,
      status: 'succeeded',
      tracks: [track],
      progress: {},
      source_hash: 'h',
      metric_version: 'v1',
    }

    shouldConfirmAdopt = false
    await state.adoptTrack(track)
    assert.equal(confirmCalls.length, 1)
    assert.match(confirmCalls[0].message, /"count":2/)
    assert.deepEqual(adoptedIds, [])

    shouldConfirmAdopt = true
    await state.adoptTrack(track)
    assert.equal(confirmCalls.length, 2)
    assert.deepEqual(adoptedIds, [77])

    // 4. adoptTrack 确认框打开期间并发重复点击不得弹出第二个确认框或并发采用
    pendingConfirmResolve = () => {}
    shouldConfirmAdopt = false
    const pendingAdopt = state.adoptTrack(track)
    await state.adoptTrack({ ...track, id: 78, candidate_index: 3 })
    assert.equal(confirmCalls.length, 3)
    const finishConfirm = pendingConfirmResolve
    pendingConfirmResolve = null
    finishConfirm()
    await pendingAdopt
    assert.deepEqual(adoptedIds, [77])

    // 5. 切换为 hybrid 工具后选图必须透传当前工具的 promptType，避免覆盖提示词类型与过期标记
    state.selectedWorkflowId.value = 2
    await flush()
    const targetPage = state.pages.value.find((p) => p.page_id === 1002)
    await state.selectFinalImage(targetPage, targetPage.images[0])
    assert.equal(selectedImageCalls.length, 1)
    assert.deepEqual(selectedImageCalls[0], {
      pageId: 1002,
      imageId: 902,
      options: { expectedRevision: 3, promptType: 'hybrid' },
    })
    assert.equal(state.pages.value.find((p) => p.page_id === 1002).spec_stale, true)

    // 6. 清空数字输入时不得出现 NaN；支持自定义尺寸的工具带回退值，不支持的工具省略宽高避免 422
    state.generationForm.width = undefined
    state.generationForm.height = undefined
    state.generationForm.candidates_per_page = undefined
    assert.equal(state.normalizedCandidatesPerPage.value, 1)
    assert.equal(state.streamPayload().width, 1024)
    assert.equal(state.streamPayload().height, 1536)
    assert.equal(state.streamPayload().candidates_per_page, 1)
    state.selectedWorkflowId.value = 1
    assert.equal('width' in state.streamPayload(), false)
    assert.equal('height' in state.streamPayload(), false)
    state.selectedWorkflowId.value = 2

    // 7. 省略 project_id 且携带失效 script_id 深链时，也必须识别失效并清理缓存
    cachedTasks.set(1, 101)
    clearedProjects.length = 0
    route.query = { script_id: '9999' }
    await state.loadTasks()
    await flush()
    assert.equal(state.taskLocationUnavailable.value, true)
    assert.ok(clearedProjects.includes(1))
  } finally {
    unmountedHook?.()
    scope.stop()
    jobsStoreMod.useJobsStore().disposeAll()
    global.EventSource = originalEventSource
  }
})

test('ImageSpecEditorDrawer 支持编辑与手动创建模式、脏数据拦截、Ctrl+S 保存、脚本摘要与未确认素材提示', async () => {
  const emitted = []
  let discardDecision = false
  let confirmDiscardCalls = 0
  const comp = compileSfcSetup('components/imageSpecs/ImageSpecEditorDrawer.vue', {
    '@element-plus/icons-vue': {},
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (k) => k, te: () => true }) },
    '@/utils/comfyWorkflowParser': createSrcLoader().load('@/utils/comfyWorkflowParser'),
    '@/utils/resolutionPresets': createSrcLoader().load('@/utils/resolutionPresets'),
    '@/components/workspace/PageFolioBadge.vue': {},
    '@/composables/useUnsavedGuard': {
      useUnsavedGuard: ({ isDirty }) => ({
        dirty: isDirty,
        confirmDiscard: async () => {
          confirmDiscardCalls += 1
          return discardDecision
        },
        bypassNextLeave: () => {},
        dispose: () => {},
      }),
    },
  })
  const props = vue.reactive({
    visible: true,
    spec: {
      id: 71,
      page_id: 1001,
      page_no: 1,
      prompt_type: 'natural_language',
      source: 'manual',
      positive_prompt: '初始提示词',
      negative_prompt: '旧负向',
      plan_beat: '林夏推门进入维修店',
      script_scene_name: '雾港维修店',
      script_visual_description: '雨夜暖光中的修表台',
      script_composition: '中近景俯拍',
      script_dialogue: '这台机器还在运转？',
      spec_stale: true,
      stale_reasons: ['page_script_changed'],
      warnings: [{ code: 'ref_missing', message: '缺少道具参考图' }],
      spec: { reference_plan: { items: [{ asset_id: 501 }, { asset_id: 502 }, { asset_id: 999 }] } },
    },
    createTarget: null,
    pageContext: null,
    approvedAssets: [
      { id: 501, entity_type: 'character', character_id: 11, scene_id: null, prop_id: null, role: 'identity_face', version: 1, object_url: '/api/objects/501/content' },
      { id: 502, entity_type: 'scene', character_id: null, scene_id: 21, prop_id: null, role: 'scene_master', version: 1, object_url: '/api/objects/502/content' },
      { id: 503, entity_type: 'prop', character_id: null, scene_id: null, prop_id: 31, role: 'prop_reference', version: 1, object_url: '/api/objects/503/content' },
    ],
    assetOwnerLabel: (asset) => `#${asset.id}`,
    saving: false,
    resetting: false,
  })
  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (...args) => emitted.push(args),
      expose() {},
    }),
  )
  try {
    assert.deepEqual(state.selectedAssetIds.value, [501, 502])
    assert.equal(state.droppedUnapprovedCount.value, 1, '应提示原参考方案中丢弃的 1 张未确认素材')
    assert.equal(state.scriptContext.value.planBeat, '林夏推门进入维修店')
    assert.equal(state.scriptContext.value.sceneName, '雾港维修店')
    assert.equal(state.contextExpanded.value, true, '存在过期原因或警告时自动展开脚本参考卡')
    assert.equal(state.isDirty.value, false)
    assert.deepEqual(state.availableAssets.value.map((a) => a.id), [503])

    // 1-step 选中即添加参考图并重排，标记 dirty
    state.assetFilter.value = 'prop'
    assert.deepEqual(state.availableAssets.value.map((a) => a.id), [503])
    state.addSelectedAsset(503)
    assert.deepEqual(state.selectedAssetIds.value, [501, 502, 503])
    assert.equal(state.isDirty.value, true)
    state.moveAsset(2, -1)
    assert.deepEqual(state.selectedAssetIds.value, [501, 503, 502])
    state.removeAssetAt(0)
    assert.deepEqual(state.selectedAssetIds.value, [503, 502])

    // 脏数据时关闭抽屉触发确认拦截：拒绝关闭则保留，确认才关闭
    discardDecision = false
    assert.equal(await state.requestClose(), false)
    assert.equal(confirmDiscardCalls, 1)
    assert.equal(emitted.some((args) => args[0] === 'update:visible'), false)

    // 正向提示词为空时给出内联必填错误且不触发保存
    state.positivePrompt.value = '   '
    state.submit()
    assert.equal(state.promptError.value, 'imageSpecs.editor.positivePromptRequired')
    assert.equal(emitted.length, 0)

    // Ctrl+S 快捷键触发保存
    state.positivePrompt.value = '  人工重写提示词  '
    let prevented = false
    state.handleKeydown({ ctrlKey: true, metaKey: false, key: 's', preventDefault: () => { prevented = true } })
    assert.equal(prevented, true)
    assert.deepEqual(emitted[0], [
      'save',
      71,
      {
        positive_prompt: '人工重写提示词',
        reference_asset_ids: [503, 502],
      },
    ])

    // 切换为无 LLM 手动创建模式（POST /api/image-specs/pages/{page_id}）
    emitted.length = 0
    props.spec = null
    props.createTarget = {
      page_id: 2002,
      page_no: 2,
      prompt_type: 'tag',
      plan_beat: '巷口对峙',
      script_visual_description: '雨夜路灯拉长人影',
    }
    await flush()
    assert.equal(state.isCreateMode.value, true)
    assert.equal(state.contextExpanded.value, true)
    assert.equal(state.positivePrompt.value, '')
    state.positivePrompt.value = '1girl, rain, street lamp'
    state.addSelectedAsset(501)
    state.submit()
    assert.deepEqual(emitted[0], [
      'create',
      2002,
      {
        prompt_type: 'tag',
        positive_prompt: '1girl, rain, street lamp',
        reference_asset_ids: [501],
      },
    ])
  } finally {
    scope.stop()
  }
})

test('ImageSpecWorkspaceView 支持 query prompt_type 优先、无 LLM 手动建规格、单页重编与 proposeManual 二次确认及自动复位', async () => {
  const { FakeEventSource } = createFakeEventSource()
  const originalEventSource = global.EventSource
  global.EventSource = FakeEventSource
  const local = new Map([['comaic-image-spec-prompt-type', 'hybrid']])
  global.localStorage = {
    getItem: (k) => local.get(k) ?? null,
    setItem: (k, v) => local.set(k, v),
  }

  let jobsSingleton = null
  const jobsApi = {
    isActiveJobStatus: (s) => s === 'queued' || s === 'running',
    isTerminalJobStatus: (s) => s === 'succeeded' || s === 'failed' || s === 'suspended',
    jobEventsUrl: (id) => `/api/jobs/${id}/events`,
    listJobs: async () => [],
    getJob: async () => null,
    suspendJob: async () => null,
  }
  const loader = createSrcLoader({
    '@/api/jobs': jobsApi,
    pinia: {
      defineStore: (_n, setup) => () => {
        if (!jobsSingleton) jobsSingleton = setup()
        return jobsSingleton
      },
    },
  })
  const jobsStoreMod = loader.load('stores/jobs.ts')
  const useJobMod = loader.load('composables/useJob.ts')
  const specRunMod = loader.load('runs/imageSpecCompile.ts')
  const imageSpecUiMod = loader.load('components/imageSpecs/imageSpecUi.ts')
  const outlineUiMod = loader.load('components/outline/outlineUi.ts')
  const shellNavigationMod = loader.load('components/layout/shellNavigation.ts')
  const workspaceActivityMod = loader.load('utils/workspaceActivity.ts')
  const promptLangMod = loader.load('composables/usePromptLanguage.ts')

  const compilePayloads = []
  const createdManualPayloads = []
  const confirmCalls = []
  let confirmResult = false
  let llmActive = false
  const selectedProjectId = vue.ref(1)
  const projects = vue.ref([{ id: 1, title: '雾港故事' }])
  const route = vue.reactive({ path: '/image-specs', query: { project_id: '1', prompt_type: 'tag' } })
  const router = {
    replace: async (next) => { route.query = { ...next.query } },
    push: async (next) => { route.path = next.path; route.query = { ...next.query } },
  }
  let mountedHook = null
  let unmountedHook = null

  const comp = compileSfcSetup('views/ImageSpecWorkspaceView.vue', {
    vue: {
      ...vue,
      onMounted: (fn) => { mountedHook = fn },
      onBeforeUnmount: (fn) => { unmountedHook = fn },
    },
    pinia: { storeToRefs: (store) => store },
    'vue-router': { useRoute: () => route, useRouter: () => router },
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (k, values = {}) => `${k}:${JSON.stringify(values)}` }) },
    'element-plus': {
      ElMessage: { error: () => {}, warning: () => {}, success: () => {}, info: () => {} },
      ElMessageBox: {
        confirm: async (message, title) => {
          confirmCalls.push({ message, title })
          if (!confirmResult) throw 'cancel'
        },
      },
    },
    '@element-plus/icons-vue': {},
    '@/api/errors': { ...errorsMod, apiErrorMessage: (_e, _t, fallback) => fallback },
    '@/api/imageGeneration': {
      listImageGenerationTools: async () => [{ id: 1, name: '默认描述工具', prompt_type: 'natural_language', is_default: true }],
    },
    '@/api/jobs': jobsApi,
    '@/api/outline': { listProjectCharacters: async () => [] },
    '@/api/visualSettings': {
      listVisualAssets: async () => [],
      listProjectScenes: async () => [],
      listProjectProps: async () => [],
    },
    '@/api/scripts': {
      listProjectScripts: async () => [{ id: 101, project_id: 1, title: '第 1 话', total_pages: 2, plan_status: 'confirmed' }],
      listScriptPages: async () => [
        { id: 1001, page_no: 1, plan_beat: '第一页节拍', scene_name: '雾港', visual_description: '海雾弥漫', composition: '远景', dialogue: '' },
        { id: 1002, page_no: 2, plan_beat: '第二页节拍', scene_name: '维修店', visual_description: '修表台特写', composition: '特写', dialogue: '开始吧' },
      ],
    },
    '@/api/settings': {
      listLLMConfigs: async () => (llmActive
        ? { active_config_id: 1, items: [{ id: 1, provider: 'deepseek', default_model: 'deepseek-chat', api_key_set: true, is_active: true }] }
        : { active_config_id: null, items: [] }),
    },
    '@/api/imageSpecs': {
      listImageSpecPresets: async () => [{ id: 1, name: '规划', kind: 'shot_planner_system_prompt', is_default: true }],
      listImageSpecs: async () => [],
      listImageSpecCompilations: async () => [],
      getImageSpecCompilation: async () => null,
      createManualImageSpec: async (pageId, payload) => {
        createdManualPayloads.push({ pageId, payload })
        return {
          id: 901,
          page_id: pageId,
          page_no: pageId === 1001 ? 1 : 2,
          shot_plan_id: null,
          prompt_type: payload.prompt_type,
          source: 'manual',
          positive_prompt: payload.positive_prompt,
          spec_stale: false,
          stale_reasons: [],
          warnings: [],
          spec: { reference_plan: { items: [] } },
        }
      },
      compileImageSpecs: async (scriptId, payload) => {
        compilePayloads.push({ scriptId, payload })
        return {
          job: {
            id: 5101, kind: 'image_spec_compile', lane: 'llm', project_id: 1,
            target_type: 'image_spec_compilation', target_id: 311, status: 'queued',
            cancel_requested: false, error_code: null, error_params: {}, attempt: 0,
            created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z',
          },
          task: {
            id: 311, script_id: scriptId, prompt_type: payload.prompt_type, source_hash: 'h',
            status: 'pending', total_pages: 1, completed_pages: 0, total_specs: 1, completed_specs: 0,
            failed_pages: [], error_code: null, error_message: null,
            created_at: '2026-10-01T00:00:00Z', updated_at: '2026-10-01T00:00:00Z',
          },
        }
      },
      updateImageSpec: async () => null,
      resetImageSpec: async () => null,
    },
    '@/components/imageSpecs/ImageSpecConfigDrawer.vue': {},
    '@/components/imageSpecs/ImageSpecEditorDrawer.vue': {},
    '@/components/imageSpecs/imageSpecUi': imageSpecUiMod,
    '@/components/jobs/JobInlineBanner.vue': {},
    '@/components/layout/ProjectManagerDialog.vue': {},
    '@/components/layout/shellNavigation': shellNavigationMod,
    '@/components/outline/outlineUi': outlineUiMod,
    '@/components/workspace/DrawingVersionSelector.vue': {},
    '@/components/workspace/EmptyGuidance.vue': {},
    '@/components/workspace/InfoTip.vue': {},
    '@/components/workspace/PageFolioBadge.vue': {},
    '@/components/workspace/ReferenceImagePlan.vue': {},
    '@/components/workspace/StageStatusStrip.vue': {},
    '@/components/workspace/WorkspaceContextBar.vue': {},
    '@/composables/useJob': useJobMod,
    '@/composables/usePromptLanguage': promptLangMod,
    '@/runs/imageSpecCompile': specRunMod,
    '@/stores/activityCenter': { useActivityCenterStore: () => ({ upsertActivity: () => {} }) },
    '@/stores/jobs': jobsStoreMod,
    '@/stores/projectContext': {
      useProjectContextStore: () => ({
        selectedProjectId,
        projects,
        refreshProjects: async () => {},
        getLastScriptId: () => null,
        setLastScriptId: () => {},
        clearLastScriptId: () => {},
      }),
    },
    '@/utils/workspaceActivity': workspaceActivityMod,
  })

  const scope = vue.effectScope()
  const state = scope.run(() => comp.setup({}, { emit() {}, expose() {} }))
  try {
    await mountedHook()
    await flush()

    // 1. route.query.prompt_type=tag 优先于 localStorage(hybrid) 与默认工具(natural_language)
    assert.equal(state.selectedPromptType.value, 'tag')

    // 2. 即使 llmConfigMissing 且尚无已编译 specs，仍渲染脚本全部页面并支持手动编写规格
    assert.equal(state.llmConfigMissing.value, true)
    assert.equal(state.canCompile.value, false)
    assert.equal(state.paginatedPageEntries.value.length, 2)
    assert.equal(state.paginatedPageEntries.value[0].pageId, 1001)

    state.openManualSpecCreator(state.paginatedPageEntries.value[0])
    assert.equal(state.editorVisible.value, true)
    assert.equal(state.creatingSpecTarget.value.page_id, 1001)
    assert.equal(state.creatingSpecTarget.value.prompt_type, 'tag')
    await state.createManualSpec(1001, {
      prompt_type: 'tag',
      positive_prompt: '1girl, fog harbor',
      reference_asset_ids: [],
    })
    assert.equal(createdManualPayloads.length, 1)
    assert.equal(state.validSpecPageCount.value, 1)
    assert.equal(state.canHandoffToGeneration.value, true)

    // 3. 启用 LLM 后，单页重编非人工页必须发送 resume_existing: false 且不误弹人工覆盖确认
    llmActive = true
    await state.loadLlmReadiness()
    assert.equal(state.canCompile.value, true)
    await state.compileSinglePage(1002)
    assert.equal(confirmCalls.length, 0)
    assert.equal(compilePayloads.length, 1)
    assert.deepEqual(compilePayloads[0].payload.page_ids, [1002])
    assert.equal(compilePayloads[0].payload.resume_existing, false)
    assert.equal(compilePayloads[0].payload.propose_manual, false)

    // 清除上一轮 pending 编译状态，模拟单页重编人工页（即使未勾 proposeManual 也应弹出确认并提交 resume_existing: false + propose_manual: true）
    state.specCompilations.value = []
    state.selectedCompilationId.value = null
    confirmResult = false
    await state.compileSinglePage(1001)
    assert.equal(confirmCalls.length, 1)
    assert.match(confirmCalls[0].message, /P01/)
    assert.equal(compilePayloads.length, 1)

    confirmResult = true
    await state.compileSinglePage(1001)
    assert.equal(confirmCalls.length, 2)
    assert.equal(compilePayloads.length, 2)
    assert.deepEqual(compilePayloads[1].payload.page_ids, [1001])
    assert.equal(compilePayloads[1].payload.resume_existing, false)
    assert.equal(compilePayloads[1].payload.propose_manual, true)

    // 整本编译勾选 proposeManual 时列出人工页码确认，提交 resume_existing: true 后立即复位 proposeManual
    state.specCompilations.value = []
    state.selectedCompilationId.value = null
    state.proposeManual.value = true
    confirmResult = false
    await state.compile()
    assert.equal(confirmCalls.length, 3)
    assert.match(confirmCalls[2].message, /P01/)
    assert.equal(compilePayloads.length, 2)
    assert.equal(state.proposeManual.value, true)

    confirmResult = true
    await state.compile()
    assert.equal(confirmCalls.length, 4)
    assert.equal(compilePayloads.length, 3)
    assert.deepEqual(compilePayloads[2].payload.page_ids, [1001,1002])
    assert.equal(compilePayloads[2].payload.resume_existing, true)
    assert.equal(compilePayloads[2].payload.propose_manual, true)
    assert.equal(state.proposeManual.value, false, '编译提交后必须立即复位 proposeManual')

    // 4. 预设编辑弹窗脏数据拦截与内联必填校验
    state.openCreatePreset()
    await state.savePreset()
    assert.match(state.presetNameError.value, /imageSpecs\.presets\.nameRequired/)
    assert.match(state.presetContentError.value, /imageSpecs\.presets\.contentRequired/)
    state.presetForm.name = '自定义规则'
    confirmResult = false
    assert.equal(await state.requestClosePresetDialog(), false)
    assert.equal(state.presetDialogVisible.value, true)
  } finally {
    unmountedHook?.()
    scope.stop()
    jobsStoreMod.useJobsStore().disposeAll()
    global.EventSource = originalEventSource
  }
})

test('ImageGenerationWorkspaceView 透出格式不匹配诊断与 prompt_type 深链、负向词状态及切格式告警与前置错误直链', async () => {
  const { FakeEventSource } = createFakeEventSource()
  const originalEventSource = global.EventSource
  global.EventSource = FakeEventSource
  const local = new Map()
  global.localStorage = { getItem: (k) => local.get(k) ?? null, setItem: (k, v) => local.set(k, v) }

  let jobsSingleton = null
  const jobsApi = {
    isActiveJobStatus: (s) => s === 'queued' || s === 'running',
    isTerminalJobStatus: (s) => s === 'succeeded' || s === 'failed' || s === 'suspended',
    jobEventsUrl: (id) => `/api/jobs/${id}/events`,
    listJobs: async () => [],
    getJob: async () => null,
    suspendJob: async () => null,
  }
  const loader = createSrcLoader({
    '@/api/jobs': jobsApi,
    pinia: {
      defineStore: (_n, setup) => () => {
        if (!jobsSingleton) jobsSingleton = setup()
        return jobsSingleton
      },
    },
  })
  const jobsStoreMod = loader.load('stores/jobs.ts')
  const useJobMod = loader.load('composables/useJob.ts')
  const genRunMod = loader.load('runs/imageGeneration.ts')
  const evalRunMod = loader.load('runs/consistencyEvaluation.ts')
  const imageGenerationUiMod = loader.load('components/imageGeneration/imageGenerationUi.ts')
  const shellNavigationMod = loader.load('components/layout/shellNavigation.ts')
  const workspaceActivityMod = loader.load('utils/workspaceActivity.ts')

  const selectedProjectId = vue.ref(1)
  const projects = vue.ref([{ id: 1, title: '雾港故事' }])
  const route = vue.reactive({ path: '/image-generation', fullPath: '/image-generation?project_id=1', query: { project_id: '1' } })
  const router = {
    replace: async (next) => { route.query = { ...next.query } },
    push: async (next) => { route.path = next.path; route.query = { ...next.query } },
  }
  let mountedHook = null
  let unmountedHook = null

  const comp = compileSfcSetup('views/ImageGenerationWorkspaceView.vue', {
    vue: {
      ...vue,
      onMounted: (fn) => { mountedHook = fn },
      onBeforeUnmount: (fn) => { unmountedHook = fn },
    },
    pinia: { storeToRefs: (store) => store },
    'vue-router': { useRoute: () => route, useRouter: () => router, RouterLink: {} },
    'vue-i18n': {
      useI18n: () => ({
        locale: vue.ref('zh'),
        te: () => true,
        t: (key, values = {}) => `${key}:${JSON.stringify(values)}`,
      }),
    },
    'element-plus': {
      ElMessage: { error: () => {}, warning: () => {}, success: () => {}, info: () => {} },
      ElMessageBox: { confirm: async () => {} },
    },
    '@element-plus/icons-vue': {},
    '@/api/errors': { ...errorsMod, apiErrorMessage: (e, _t, fallback) => e?.message || fallback },
    '@/api/imageSpecs': {
      listImageSpecPresets: async () => [
        { id: 10, name: '通用负向', kind: 'negative_prompt', is_default: true, tag_content: 'lowres, bad hands', natural_language_content: 'Avoid blurry artifacts.' },
      ],
      renderNegativePresetForPromptType: (preset, promptType) => {
        if (!preset) return ''
        return promptType === 'tag' ? preset.tag_content : preset.natural_language_content
      },
    },
    '@/api/jobs': jobsApi,
    '@/api/scripts': {
      listProjectScripts: async () => [{ id: 101, project_id: 1, title: '第 1 话', total_pages: 1, plan_status: 'confirmed' }],
    },
    '@/api/imageGeneration': {
      listImageGenerationTools: async () => [
        {
          id: 1,
          name: 'TagFlow',
          provider: 'comfyui',
          prompt_type: 'tag',
          is_default: true,
          bindings: { bindings: [{ source: 'prompt.negative', node_id: '3', input_name: 'text' }] },
        },
        {
          id: 2,
          name: 'Qwen21',
          provider: 'comfyui',
          prompt_type: 'natural_language',
          is_default: false,
          bindings: { bindings: [{ source: 'prompt.negative', node_id: '3', input_name: 'prompt' }] },
        },
      ],
      listGenerationBatches: async () => [],
      listImageGenerationPages: async (_scriptId, options) => [
        {
          page_id: 1001,
          page_no: 1,
          prompt_type: options?.promptType === 'natural_language' ? 'natural_language' : null,
          available_prompt_types: ['natural_language'],
          positive_prompt: options?.promptType === 'natural_language' ? 'a comic scene' : null,
          status: 'spec_ready',
          selected_image_id: null,
          latest_spec_id: options?.promptType === 'natural_language' ? 51 : null,
          spec_stale: false,
          spec_warnings: [],
          completed_candidates: 0,
          images: [],
        },
      ],
      generateImagesForScript: async () => {
        const err = new Error('asset missing')
        err.code = 'reference.input.file_unavailable'
        err.payload = { detail: { code: 'reference.input.file_unavailable', params: { asset_id: 88, tool_preset_id: 2 } } }
        throw err
      },
    },
    '@/api/consistencyEvaluation': {
      getConsistencyReadiness: async () => ({ ready: false, errors: [], warnings: [], incomplete_tracks: [] }),
      listConsistencyEvaluations: async () => [],
    },
    '@/api/references': {},
    '@/api/visualSettings': {},
    '@/components/imageGeneration/ImageGenerationAdvancedDrawer.vue': {},
    '@/components/imageGeneration/imageGenerationUi': imageGenerationUiMod,
    '@/components/jobs/JobInlineBanner.vue': {},
    '@/components/jobs/JobStatusBadge.vue': {},
    '@/components/layout/ProjectManagerDialog.vue': {},
    '@/components/layout/shellNavigation': shellNavigationMod,
    '@/components/workspace/ComicQuickPicker.vue': {},
    '@/components/workspace/ComicStripPreviewModal.vue': {},
    '@/components/workspace/DrawingVersionSelector.vue': {},
    '@/components/workspace/EmptyGuidance.vue': {},
    '@/components/workspace/InfoTip.vue': {},
    '@/components/workspace/PageFolioBadge.vue': {},
    '@/components/workspace/ReferenceImagePlan.vue': {},
    '@/components/workspace/StageStatusStrip.vue': {},
    '@/components/workspace/WorkspaceContextBar.vue': {},
    '@/composables/useJob': useJobMod,
    '@/runs/consistencyEvaluation': evalRunMod,
    '@/runs/imageGeneration': genRunMod,
    '@/stores/activityCenter': { useActivityCenterStore: () => ({ upsertActivity: () => {} }) },
    '@/stores/jobs': jobsStoreMod,
    '@/stores/projectContext': {
      useProjectContextStore: () => ({
        selectedProjectId,
        projects,
        refreshProjects: async () => {},
        getLastScriptId: () => null,
        setLastScriptId: () => {},
        clearLastScriptId: () => {},
      }),
    },
    '@/utils/datetime': { formatLocalNowTime: () => '09:00', formatLocalDateTime: () => '2026-10-01 09:00' },
    '@/utils/comfyWorkflowParser': createSrcLoader().load('@/utils/comfyWorkflowParser'),
    '@/utils/resolutionPresets': createSrcLoader().load('@/utils/resolutionPresets'),
    '@/utils/workspaceActivity': workspaceActivityMod,
  })

  const scope = vue.effectScope()
  const state = scope.run(() => comp.setup({}, { emit() {}, expose() {} }))
  try {
    await mountedHook()
    await flush()

    state.selectMissing()
    // 1. 当前默认工具为 tag，但页面已有 natural_language -> 展示格式不匹配诊断且 imageSpecsLocation 携带 prompt_type=tag
    assert.match(state.workflowOptionLabel(state.workflows.value[0]), /TagFlow/)
    assert.match(state.promptFormatMismatchDiagnostic.value, /imageGeneration\.generation\.formatMismatchSummary/)
    assert.match(state.generateDisabledHint.value, /imageGeneration\.generation\.formatMismatchSummary/)
    assert.equal(state.imageSpecsLocation.value.query.prompt_type, 'tag')

    // 2. 负向词状态胶囊与切换不同格式工具时的格式不匹配告警 + 一键重置
    assert.equal(state.negativePromptStatus.value, 'default')
    assert.equal(state.settingsNegativePresetsLocation.value.hash, '#negative-presets')
    assert.equal(state.settingsNegativePresetsLocation.value.query.section, 'negative-presets')
    state.negativePromptText.value = 'custom tag negative'
    state.handleNegativePromptInput()
    assert.equal(state.negativePromptStatus.value, 'custom')

    state.selectedWorkflowId.value = 2
    await flush()
    assert.equal(state.negativePromptFormatMismatch.value, true)
    assert.equal(state.negativePanelExpanded.value, true)
    state.resetNegativePromptToPreset()
    assert.equal(state.negativePromptFormatMismatch.value, false)
    assert.equal(state.negativePromptText.value, 'Avoid blurry artifacts.')
    assert.equal(state.negativePromptStatus.value, 'default')

    state.negativePromptText.value = ''
    assert.equal(state.negativePromptStatus.value, 'empty')

    // 3. 前置资源/工具错误提取 asset_id 与 tool_preset_id 渲染持久化可操作告警
    await state.generateBatch()
    await flush()
    assert.ok(state.generationActionError.value)
    assert.equal(state.generationActionError.value.assetId, 88)
    assert.equal(state.generationActionError.value.toolPresetId, 2)
  } finally {
    unmountedHook?.()
    scope.stop()
    jobsStoreMod.useJobsStore().disposeAll()
    global.EventSource = originalEventSource
  }
})

test('ImageSpecConfigDrawer 键盘导航切换 Tab 后自动将焦点移至目标标签', async () => {
  const emitted = []
  const comp = compileSfcSetup('components/imageSpecs/ImageSpecConfigDrawer.vue', {
    '@element-plus/icons-vue': {},
    'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
    '@/components/imageSpecs/imageSpecUi': createSrcLoader().load('components/imageSpecs/imageSpecUi.ts'),
    '@/components/workspace/InfoTip.vue': {},
    '@/components/workspace/OutputLanguageSelect.vue': {},
  })
  const props = vue.reactive({
    visible: true,
    section: 'config',
    promptType: 'tag',
    promptLanguage: null,
    shotPresetId: 1,
    concurrency: 8,
    proposeManual: false,
    shotPresets: [],
    totalPages: 2,
    expectedSpecCount: 2,
    compiling: false,
    canCompile: true,
  })
  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (event, value) => {
        emitted.push([event, value])
        if (event === 'update:section') props.section = value
      },
      expose() {},
    }),
  )
  try {
    let focused = null
    state.configTabRef.value = { focus: () => { focused = 'config' } }
    state.presetsTabRef.value = { focus: () => { focused = 'presets' } }
    state.handleTabKeydown({ key: 'ArrowRight', preventDefault: () => {} })
    await flush()
    assert.equal(props.section, 'presets')
    assert.equal(focused, 'presets')

    state.handleTabKeydown({ key: 'Home', preventDefault: () => {} })
    await flush()
    assert.equal(props.section, 'config')
    assert.equal(focused, 'config')
  } finally {
    scope.stop()
  }
})

test('Phase 3D 静态红线校验：零 el-badge、零空 el-tab-pane、零 110px 滚动条、零 .workflow- 死样式、零 pollExternalBatch、零硬编码英文、零 Emoji、零旧变量', () => {
  const phase3dFiles = [
    'views/ImageSpecWorkspaceView.vue',
    'components/imageSpecs/ImageSpecConfigDrawer.vue',
    'components/imageSpecs/ImageSpecEditorDrawer.vue',
    'components/imageSpecs/imageSpecUi.ts',
    'views/ImageGenerationWorkspaceView.vue',
    'components/imageGeneration/ImageGenerationAdvancedDrawer.vue',
    'components/imageGeneration/imageGenerationUi.ts',
    'api/imageGeneration.ts',
  ]
  const emojiRe = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u
  const legacyVarRe = /--(?:color-|text-main|panel-shadow|panel-border)/

  for (const rel of phase3dFiles) {
    const content = fs.readFileSync(path.join(SRC_ROOT, rel), 'utf8')
    assert.equal(content.includes('<el-badge'), false, `${rel} must not use <el-badge>`)
    assert.equal(content.includes('<el-tab-pane'), false, `${rel} must not use empty <el-tab-pane>`)
    assert.equal(content.includes('max-height: 110px'), false, `${rel} must not use max-height: 110px mini-scrollbar`)
    assert.equal(/\.workflow-/.test(content), false, `${rel} must not keep dead .workflow-* CSS`)
    assert.equal(content.includes('pollExternalBatch'), false, `${rel} must not contain dead pollExternalBatch`)
    assert.equal(content.includes('WorkflowReadiness'), false, `${rel} must migrate off WorkflowReadiness`)
    assert.equal(content.includes('Task #'), false, `${rel} must not hardcode Task #`)
    assert.equal(content.includes('label="Seed"'), false, `${rel} must not hardcode Seed label`)
    assert.equal(content.includes('<h3>Workflow</h3>'), false, `${rel} must not hardcode Workflow heading`)
    assert.equal(/\$\{[^}]*total_pages\}p/.test(content), false, `${rel} must not hardcode 2p suffix`)
    assert.equal(emojiRe.test(content), false, `${rel} must not contain system emojis`)
    assert.equal(legacyVarRe.test(content), false, `${rel} must not use legacy CSS vars`)
    assert.equal(/<nav[^>]*role="tablist"/.test(content), false, `${rel} must not override <nav> with role="tablist"`)
  }

  // 验证 i18n 中英文键对称且新增文案无系统 Emoji
  const messagesSrc = fs.readFileSync(path.join(SRC_ROOT, 'i18n/messages.ts'), 'utf8')
  const exportsObj = {}
  const transpiled = ts.transpileModule(messagesSrc, {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText
  vm.runInNewContext(transpiled, { exports: exportsObj })
  assert.equal(emojiRe.test(JSON.stringify(exportsObj.messages.zh.imageSpecs)), false)
  assert.equal(emojiRe.test(JSON.stringify(exportsObj.messages.en.imageSpecs)), false)
  assert.equal(emojiRe.test(JSON.stringify(exportsObj.messages.zh.imageGeneration)), false)
  assert.equal(emojiRe.test(JSON.stringify(exportsObj.messages.en.imageGeneration)), false)
  assert.equal(exportsObj.messages.zh.imageSpecs.actions.recompileStale, '更新过期页')
  assert.equal(exportsObj.messages.zh.imageGeneration.actions.stripPreview, '整本预览')
  assert.equal(exportsObj.messages.zh.imageGeneration.actions.advancedParams, '高级参数')

  // 验证 InfoTip-in-label 统一使用 for="" 模式，不保留死样式与旧省略号
  const configDrawerSrc = fs.readFileSync(
    path.join(SRC_ROOT, 'components/imageSpecs/ImageSpecConfigDrawer.vue'),
    'utf8',
  )
  assert.equal(configDrawerSrc.includes('spec-config-drawer__subtitle'), false)
  assert.equal(configDrawerSrc.includes('spec-config-drawer__format-list'), false)
  assert.equal(configDrawerSrc.includes("t('imageSpecs.readiness.scopeHint')"), true)
  assert.equal((configDrawerSrc.match(/<el-form-item\s+for=""/g) ?? []).length, 1)

  const genViewSrc = fs.readFileSync(
    path.join(SRC_ROOT, 'views/ImageGenerationWorkspaceView.vue'),
    'utf8',
  )
  assert.equal(genViewSrc.includes('overscroll-behavior: contain'), true)
  assert.equal(genViewSrc.includes('router.push(imageSpecsLocation)'), false)
  assert.equal(genViewSrc.includes('role="alert"'), true)
  assert.equal(genViewSrc.includes(':column="isNarrow ? 1 : 2"'), true)

  // 验证 zh / en 的 imageSpecs 与 imageGeneration 键路径 100% 对称
  const collectKeys = (obj, prefix = '') =>
    Object.entries(obj).flatMap(([k, v]) =>
      v && typeof v === 'object' && !Array.isArray(v)
        ? collectKeys(v, prefix ? `${prefix}.${k}` : k)
        : [prefix ? `${prefix}.${k}` : k],
    ).sort()
  assert.deepEqual(
    collectKeys(exportsObj.messages.zh.imageSpecs),
    collectKeys(exportsObj.messages.en.imageSpecs),
  )
  assert.deepEqual(
    collectKeys(exportsObj.messages.zh.imageGeneration),
    collectKeys(exportsObj.messages.en.imageGeneration),
  )
})
