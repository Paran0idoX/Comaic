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

const SRC_ROOT = path.resolve(__dirname, '../src')

function compileSfcSetup(relPath, stubs = {}) {
  const fullPath = path.join(SRC_ROOT, relPath)
  const { descriptor } = parse(fs.readFileSync(fullPath, 'utf8'))
  const compiled = ts.transpileModule(
    compileScript(descriptor, { id: `test-3c-${path.basename(relPath)}` }).content,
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
  for (let i = 0; i < 8; i += 1) {
    await vue.nextTick()
    await new Promise(setImmediate)
  }
}

test('visualSettingsUi 解析单层 2 页签与历史别名、构建 O(1) 服装绑定查找表、校验 JSON 与节流回焦刷新', () => {
  const loader = createSrcLoader()
  const ui = loader.load('components/visualSettings/visualSettingsUi.ts')

  // 页签与历史深链别名解析
  assert.equal(ui.parseVisualSettingsTab('references'), 'references')
  assert.equal(ui.parseVisualSettingsTab('assets'), 'references')
  assert.equal(ui.parseVisualSettingsTab('settings'), 'settings')
  assert.equal(ui.parseVisualSettingsTab('bindings'), 'settings')
  assert.equal(ui.parseVisualSettingsTab('drafts'), 'settings')
  assert.equal(ui.parseVisualSettingsTab(['assignments', 'drafts']), 'settings')
  assert.equal(ui.parseVisualSettingsTab('unknown'), 'settings')
  assert.equal(ui.parseVisualSettingsTab(undefined), 'settings')

  // 角色评测人脸类型归一化
  assert.equal(ui.normalizeCharacterVisualType('realistic_human'), 'realistic_human')
  assert.equal(ui.normalizeCharacterVisualType('non_human'), 'non_human')
  assert.equal(ui.normalizeCharacterVisualType('stylized_human'), 'stylized_human')
  assert.equal(ui.normalizeCharacterVisualType(null), 'stylized_human')
  assert.equal(ui.normalizeCharacterVisualType(''), 'stylized_human')

  // JSON 解析与分隔符校验（支持英文逗号、中文逗号与中文顿号）
  assert.deepEqual(ui.splitCommaValues('旧船坞, 铁桥，灯塔、石桥 , '), ['旧船坞', '铁桥', '灯塔', '石桥'])
  assert.deepEqual(ui.parseJsonObject('{"pier":"south"}', 'spatial_relations'), { pier: 'south' })
  assert.throws(() => ui.parseJsonObject('[]', 'spatial_relations'), /spatial_relations must be a JSON object/)
  assert.throws(() => ui.parseJsonObject('{broken', 'spatial_relations', '自定义错误'), /自定义错误/)
  assert.deepEqual(ui.parseJsonArray('[{"lens":35}]', 'err'), [{ lens: 35 }])
  assert.throws(() => ui.parseJsonArray('{}', 'camera_presets invalid'), /camera_presets invalid/)
  assert.throws(() => ui.parseJsonArray('[broken', 'camera_presets invalid'), /camera_presets invalid/)

  // O(1) 服装绑定查找表预计算（基于强外键 character_id）
  const outfits = [
    { id: 1, character_id: 100, status: 'approved', name: '工装', version: 1 },
    { id: 2, character_id: 100, status: 'draft', name: '雨衣', version: 1 },
    { id: 3, character_id: 100, status: 'draft', name: '未绑草稿', version: 1 },
    { id: 4, character_id: 100, status: 'archived', name: '旧装', version: 1 },
    { id: 5, character_id: 200, status: 'approved', name: '他人服装', version: 1 },
  ]
  const sectionCharacters = [
    { id: 10, character_id: 100, outfit_variant_id: 2, name: '林夏' },
    { id: 11, character_id: 999, outfit_variant_id: null, name: '路人' },
  ]
  const lookups = ui.buildOutfitBindingLookups(sectionCharacters, outfits)
  assert.deepEqual(
    lookups.characterOutfitOptions.get(10).map((item) => item.id),
    [1, 2],
  )
  assert.deepEqual(lookups.characterOutfitOptions.get(11), [])
  assert.equal(lookups.outfitById.get(2)?.name, '雨衣')

  // 草稿审核箱确认服装自动绑定目标解析：不覆盖已确认绑定，仅在唯一未定目标时自动绑定
  assert.equal(
    ui.resolveAutoApplyCharacterForDraftOutfit(outfits[1], sectionCharacters, lookups.outfitById),
    null,
    '已绑定到此草稿的角色无需重复绑定',
  )
  assert.equal(
    ui.resolveAutoApplyCharacterForDraftOutfit(outfits[2], sectionCharacters, lookups.outfitById)?.id,
    10,
    '唯一同项目角色当前仅绑定草稿时允许自动应用',
  )
  const approvedBoundChars = [{ id: 10, character_id: 100, outfit_variant_id: 1, name: '林夏' }]
  assert.equal(
    ui.resolveAutoApplyCharacterForDraftOutfit(outfits[2], approvedBoundChars, lookups.outfitById),
    null,
    '已有已确认服装绑定时不得静默覆盖',
  )

  // window.focus 1500ms 冷却节流
  let clock = 10_000
  const throttle = ui.createFocusThrottle(ui.FOCUS_REFRESH_COOLDOWN_MS, () => clock)
  assert.equal(throttle.shouldTrigger(), true)
  throttle.markTriggered()
  clock += 500
  assert.equal(throttle.shouldTrigger(), false)
  clock += 999
  assert.equal(throttle.shouldTrigger(), false)
  clock += 1
  assert.equal(throttle.shouldTrigger(), true)
  throttle.markTriggered()
  throttle.reset()
  assert.equal(throttle.shouldTrigger(), true)
})

test('renderNegativePresetForPromptType 按工具提示词格式提取对应负向词', () => {
  const loader = createSrcLoader()
  const { renderNegativePresetForPromptType } = loader.load('api/imageSpecs.ts')

  const preset = {
    tag_content: 'lowres, bad anatomy',
    natural_language_content: 'Avoid blurry artifacts.',
  }
  assert.equal(renderNegativePresetForPromptType(preset, 'tag'), 'lowres, bad anatomy')
  assert.equal(renderNegativePresetForPromptType(preset, 'natural_language'), 'Avoid blurry artifacts.')
  assert.equal(
    renderNegativePresetForPromptType(preset, 'hybrid'),
    'Avoid blurry artifacts.\nlowres, bad anatomy',
  )
  assert.equal(
    renderNegativePresetForPromptType({ tag_content: 'lowres', natural_language_content: '' }, 'hybrid'),
    'lowres',
  )
  assert.equal(renderNegativePresetForPromptType(null, 'natural_language'), '')
})

test('ReferenceLibrary 支持草稿造型行内确认、4 槽缩略图预计算、替换已确认参考图触发下游过期提示与回焦节流', async () => {
  const { FakeEventSource } = createFakeEventSource()
  const originalEventSource = global.EventSource
  const originalWindow = global.window
  global.EventSource = FakeEventSource

  const focusListeners = []
  global.window = {
    addEventListener(event, fn) {
      if (event === 'focus') focusListeners.push(fn)
    },
    removeEventListener(event, fn) {
      const idx = focusListeners.indexOf(fn)
      if (idx >= 0) focusListeners.splice(idx, 1)
    },
  }

  let singletonJobs = null
  const loader = createSrcLoader({
    '@/api/jobs': {
      isActiveJobStatus: (s) => s === 'queued' || s === 'running',
      isTerminalJobStatus: (s) => ['succeeded', 'failed', 'suspended'].includes(s),
      jobEventsUrl: (id) => `/api/jobs/${id}/events`,
      listJobs: async () => [],
      getJob: async () => ({ id: 1, status: 'succeeded' }),
      suspendJob: async () => ({ id: 1, status: 'suspended' }),
    },
    pinia: {
      defineStore: (_name, setup) => () => {
        if (!singletonJobs) singletonJobs = setup()
        return singletonJobs
      },
    },
  })
  const jobsStoreMod = loader.load('stores/jobs.ts')
  const useJobMod = loader.load('composables/useJob.ts')
  const useUnsavedGuardMod = createSrcLoader({
    'element-plus': { ElMessageBox: { confirm: async () => {} } },
    'vue-router': { onBeforeRouteLeave: () => {} },
  }).load('composables/useUnsavedGuard.ts')
  const refRunMod = loader.load('runs/referenceGeneration.ts')
  const refLibHelper = loader.load('components/referenceLibrary/referenceLibrary.ts')
  const visualSettingsUiMod = loader.load('components/visualSettings/visualSettingsUi.ts')
  const datetimeMod = loader.load('utils/datetime.ts')

  const makeAsset = (id, overrides = {}) => ({
    id,
    project_id: 1,
    entity_type: 'character',
    character_id: 11,
    scene_id: null,
    prop_id: null,
    outfit_variant_id: null,
    role: 'identity_face',
    status: 'approved',
    version: id,
    object_id: id,
    object_url: `/api/objects/${id}/content`,
    ...overrides,
  })

  const props = vue.reactive({
    projectId: 1,
    scriptId: 77,
    characters: [{ id: 11, label: '林夏' }],
    scenes: [],
    propsList: [],
    outfits: [
      { id: 51, character_id: 11, name: '工装', version: 1, status: 'approved', accessories: [] },
      { id: 52, character_id: 11, name: '雨衣', version: 1, status: 'draft', accessories: [] },
    ],
    currentCharacters: [],
    assets: [
      makeAsset(1, { role: 'identity_face', status: 'approved' }),
      makeAsset(2, { role: 'identity_face', status: 'draft' }),
      makeAsset(3, { role: 'identity_side', status: 'draft' }),
      makeAsset(4, { role: 'identity_full_body', outfit_variant_id: 51, status: 'approved' }),
    ],
    tools: [
      {
        id: 1,
        name: 'OpenAI',
        provider: 'openai_images_compatible',
        is_default: true,
        capabilities: { features: ['txt2img'] },
      },
    ],
  })

  const route = vue.reactive({ path: '/visual-settings', query: { project_id: '1' } })
  const emitted = []
  let mountedHook = null
  let unmountedHook = null
  let listTasksCalls = 0

  const taskItem = {
    id: 300,
    project_id: 1,
    entity_type: 'character',
    character_id: 11,
    scene_id: null,
    prop_id: null,
    outfit_variant_id: null,
    status: 'succeeded',
    tool_name: 'OpenAI',
    selected_roles: ['identity_face'],
    progress: { completed: 1, failed: 0, total: 1 },
    updated_at: '2026-10-01T12:00:00Z',
    candidates: [
      {
        candidate_index: 1,
        roles: {
          identity_face: {
            status: 'succeeded',
            review_status: 'draft',
            images: [{ id: 901, object_id: 901, object_url: '/api/objects/901/content', promoted_asset_id: null }],
          },
        },
      },
    ],
  }

  const comp = compileSfcSetup('components/referenceLibrary/ReferenceLibrary.vue', {
    vue: {
      ...vue,
      onMounted: (fn) => { mountedHook = fn },
      onBeforeUnmount: (fn) => { unmountedHook = fn },
    },
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (k) => k }) },
    'vue-router': {
      RouterLink: {},
      useRoute: () => route,
      useRouter: () => ({
        replace: async (next) => { route.query = { ...next.query } },
        push: async (next) => { route.path = next.path; route.query = { ...next.query } },
      }),
    },
    'element-plus': {
      ElMessage: { success() {}, error() {}, warning() {} },
      ElMessageBox: { confirm: async () => {} },
    },
    '@element-plus/icons-vue': {},
    '@/api/errors': loader.load('api/errors.ts'),
    '@/api/imageSpecs': {
      listImageSpecPresets: async () => [],
      renderNegativePresetForPromptType: () => '',
    },
    '@/api/references': {
      listReferenceCategories: async () => [
        {
          entity_type: 'character',
          roles: [
            { role: 'identity_face', label_key: 'identity_face' },
            { role: 'identity_full_body', label_key: 'identity_full_body' },
            { role: 'identity_side', label_key: 'identity_side' },
            { role: 'identity_back', label_key: 'identity_back' },
          ],
        },
        { entity_type: 'scene', roles: [{ role: 'scene_master', label_key: 'scene_master' }] },
        { entity_type: 'prop', roles: [{ role: 'prop_reference', label_key: 'prop_reference' }] },
      ],
      listReferenceTasks: async () => {
        listTasksCalls += 1
        return [taskItem]
      },
      getReferenceTask: async () => taskItem,
      previewReferencePrompts: async () => ({ prompts: {} }),
      createReferenceTask: async () => ({}),
      continueReferenceTask: async () => ({}),
      approveReferenceImage: async () => makeAsset(999, { role: 'identity_face', status: 'approved' }),
    },
    '@/api/visualSettings': {
      createProjectScene: async () => ({}),
      updateProjectScene: async () => ({}),
      createProjectProp: async () => ({}),
      updateProjectProp: async () => ({}),
      uploadVisualAsset: async () => makeAsset(500, { role: 'identity_face', status: 'approved' }),
      setVisualAssetStatus: async (id, status) => {
        const found = props.assets.find((item) => item.id === id)
        return { ...found, status }
      },
    },
    '@/components/jobs/JobInlineBanner.vue': {},
    '@/components/jobs/JobProgressBar.vue': {},
    '@/components/jobs/JobStatusBadge.vue': {},
    '@/components/workspace/EmptyGuidance.vue': {},
    '@/components/workspace/InfoTip.vue': {},
    '@/components/workspace/OutputLanguageSelect.vue': {},
    '@/components/visualSettings/ProjectSceneDialog.vue': {},
    '@/components/visualSettings/visualSettingsUi': visualSettingsUiMod,
    '@/composables/useJob': useJobMod,
    '@/composables/useUnsavedGuard': useUnsavedGuardMod,
    '@/runs/referenceGeneration': refRunMod,
    '@/stores/jobs': jobsStoreMod,
    '@/stores/drawingScope': {
      useDrawingScopeStore: () => ({
        items: vue.ref([]),
        current: vue.ref(null),
        hasMultipleVersions: vue.ref(false),
        otherVersions: vue.ref([]),
      }),
    },
    '@/api/drawings': {
      listReusableReferences: async () => [],
      reuseReferences: async () => ({}),
    },
    '@/utils/datetime': datetimeMod,
    '@/utils/comfyWorkflowParser': createSrcLoader().load('@/utils/comfyWorkflowParser'),
    '@/utils/resolutionPresets': createSrcLoader().load('@/utils/resolutionPresets'),
    './referenceLibrary': refLibHelper,
    './ReferenceBatchGenerator.vue': {},
    './ReferenceQuickPicker.vue': {},
    './VisualProfileEditor.vue': {},
  })

  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (...args) => emitted.push(args),
      expose() {},
    }),
  )

  try {
    mountedHook?.()
    await flush()

    // 1. 槽位缩略图预计算（脸部 1 张 + 工装全身 1 张）
    assert.equal(state.approvedSlotMap.value.get('identity_face')?.[0]?.id, 1)
    assert.equal(state.approvedSlotMap.value.get('identity_full_body')?.[0]?.id, 4)
    assert.equal(state.approvedSlotMap.value.get('identity_side')?.length, 0)

    // 2. 草稿造型行内提示 + 「立即确认」派发 approveOutfit
    assert.equal(state.isSelectedOutfitDraft.value, false)
    await state.quickChangeOutfit(52)
    await flush()
    assert.equal(state.isSelectedOutfitDraft.value, true)
    assert.equal(state.selectedOutfitVariant.value?.id, 52)
    state.confirmSelectedDraftOutfit()
    assert.deepEqual(emitted.at(-1), ['approveOutfit', 52])

    await state.quickChangeOutfit(51)
    await flush()
    assert.equal(state.isSelectedOutfitDraft.value, false)

    // 3. 首次确认空槽位（identity_side）不触发过期提示
    await state.approveAsset(props.assets[2])
    await flush()
    assert.equal(state.downstreamStaleNotice.value, false)

    // 4. 确认草稿替换已有已确认脸部参考图 -> 触发下游过期提示，直链 /image-specs?script_id=77
    await state.approveAsset(props.assets[1])
    await flush()
    assert.equal(state.downstreamStaleNotice.value, true)
    assert.deepEqual(state.recompileSpecsLocation.value, {
      path: '/image-specs',
      query: { project_id: '1', script_id: '77' },
    })

    // 5. 关闭提示后，通过生成候选确认替换已确认参考图再次触发提示
    state.dismissDownstreamStaleNotice()
    assert.equal(state.downstreamStaleNotice.value, false)
    await state.approveImage(901, taskItem)
    await flush()
    assert.equal(state.downstreamStaleNotice.value, true)

    // 6. 关闭提示后，通过快速选图确认替换已确认参考图再次触发提示
    state.dismissDownstreamStaleNotice()
    props.assets = [
      makeAsset(1, { role: 'identity_face', status: 'approved' }),
      makeAsset(2, { role: 'identity_face', status: 'draft' }),
    ]
    await state.quickChangeOutfit(-1)
    await flush()
    state.openQuickPicker()
    await flush()
    await state.confirmQuickImage('asset-2')
    await flush()
    assert.equal(state.downstreamStaleNotice.value, true)

    // 7. 窗口回焦节流：1500ms 内连续回焦仅触发 1 次刷新
    const beforeCalls = listTasksCalls
    assert.equal(focusListeners.length, 1)
    state.handleWindowFocus()
    await flush()
    const afterFirst = listTasksCalls
    assert.equal(afterFirst, beforeCalls + 1)
    state.handleWindowFocus()
    state.handleWindowFocus()
    await flush()
    assert.equal(listTasksCalls, afterFirst, '冷却期内重复 focus 不得再次请求')
  } finally {
    unmountedHook?.()
    scope.stop()
    jobsStoreMod.useJobsStore().disposeAll()
    global.EventSource = originalEventSource
    global.window = originalWindow
  }
})

test('VisualSettingsWorkspaceView 管理角色造型、项目固定场景/物品 CRUD、强外键跳转参考图与草稿服装自动绑定', async () => {
  const route = vue.reactive({
    path: '/visual-settings',
    query: { project_id: '1', script_id: '11', tab: 'bindings' },
  })
  const selectedProjectId = vue.ref(1)
  const loadingProjects = vue.ref(false)
  const cachedScripts = new Map([[1, 11]])
  const createdScenes = []
  const updatedScenes = []
  const createdProps = []
  const updatedProps = []
  const savedOutfitStatuses = []
  const savedOutfitBindings = []
  const activities = []

  const loader = createSrcLoader({})
  const visualSettingsUiMod = loader.load('components/visualSettings/visualSettingsUi.ts')
  const refLibHelper = loader.load('components/referenceLibrary/referenceLibrary.ts')
  const workspaceActivityMod = loader.load('utils/workspaceActivity.ts')
  const useUnsavedGuardMod = createSrcLoader({
    'element-plus': { ElMessageBox: { confirm: async () => {} } },
    'vue-router': { onBeforeRouteLeave: () => {} },
  }).load('composables/useUnsavedGuard.ts')

  const script11 = { id: 11, project_id: 1, title: '第 1 话', total_pages: 4, plan_status: 'confirmed' }
  const draftOutfit = {
    id: 31,
    project_id: 1,
    character_id: 101,
    key: 'k1',
    version: 1,
    name: '夜行服',
    status: 'draft',
    garment_components: ['披风'],
    layer_order: [],
    colors: [],
    materials: [],
    patterns: [],
    accessories: [],
    trigger_tokens: [],
    negative_constraints: '',
  }
  const scenesData = [
    {
      id: 201,
      project_id: 1,
      scene_key: 'clock_tower',
      name: '钟楼广场',
      location_type: 'outdoor',
      environment_details: '石板路与铁钟楼',
      color_palette: '冷蓝',
      landmarks: ['钟楼'],
      spatial_relations: {},
      camera_presets: [],
      negative_constraints: '',
      status: 'draft',
    },
  ]
  const propsData = [
    {
      id: 301,
      project_id: 1,
      prop_key: 'pocket_watch',
      name: '铜怀表',
      description: '刻着星图的旧怀表',
      negative_constraints: '',
      status: 'draft',
    },
  ]
  const outfitsData = [draftOutfit]
  let mountedHook = null

  const comp = compileSfcSetup('views/VisualSettingsWorkspaceView.vue', {
    vue: { ...vue, onMounted: (fn) => { mountedHook = fn } },
    pinia: { storeToRefs: (store) => store },
    'vue-router': {
      RouterLink: {},
      useRoute: () => route,
      useRouter: () => ({
        replace: async (next) => { route.query = { ...next.query } },
        push: async (next) => { route.path = next.path; route.query = { ...next.query } },
      }),
    },
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (k) => k }) },
    '@element-plus/icons-vue': {},
    'element-plus': {
      ElMessage: { error() {}, warning() {}, success() {} },
      ElMessageBox: { confirm: async () => {} },
    },
    '@/api/errors': loader.load('api/errors.ts'),
    '@/api/imageGeneration': { listImageGenerationTools: async () => [] },
    '@/api/outline': {
      listProjectCharacters: async () => [
        { id: 101, project_id: 1, character_key: 'linxia', name: '林夏', appearance: '黑发', visual_type: 'stylized_human', status: 'active' },
      ],
    },
    '@/api/scripts': {
      listProjectScripts: async () => [script11],
      listScriptCharacters: async () => [
        { id: 1001, character_id: 101, name: '林夏', character_key: 'linxia', section_no: 1, outfit_variant_id: null },
      ],
      listScriptSections: async () => [],
    },
    '@/api/drawings': {
      updateAppearance: async () => ({}),
    },
    '@/api/visualSettings': {
      listProjectScenes: async () => [...scenesData],
      createProjectScene: async (_pid, payload) => {
        createdScenes.push(payload)
        const created = { id: 202, project_id: 1, scene_key: 'new_scene', status: 'draft', ...payload }
        scenesData.push(created)
        return created
      },
      updateProjectScene: async (id, payload) => {
        updatedScenes.push({ id, payload })
        return { ...scenesData[0], ...payload }
      },
      setProjectSceneStatus: async (id, status) => {
        scenesData.find((s) => s.id === id).status = status
        return scenesData.find((s) => s.id === id)
      },
      deleteProjectScene: async () => undefined,
      getSceneUsage: async (id) => ({ id, binding_count: 0, asset_count: 0, scripts: [] }),
      listProjectProps: async () => [...propsData],
      createProjectProp: async (_pid, payload) => {
        createdProps.push(payload)
        const created = { id: 302, project_id: 1, prop_key: 'new_prop', status: 'draft', ...payload }
        propsData.push(created)
        return created
      },
      updateProjectProp: async (id, payload) => {
        updatedProps.push({ id, payload })
        return { ...propsData[0], ...payload }
      },
      setProjectPropStatus: async (id, status) => {
        propsData.find((p) => p.id === id).status = status
        return propsData.find((p) => p.id === id)
      },
      deleteProjectProp: async () => undefined,
      getPropUsage: async (id) => ({ id, asset_count: 0, task_count: 0 }),
      listOutfits: async () => [...outfitsData],
      createOutfit: async (_pid, payload) => ({ ...payload, id: 32, project_id: 1, version: 2, status: 'draft' }),
      setOutfitStatus: async (id, status) => {
        savedOutfitStatuses.push({ id, status })
        outfitsData.find((o) => o.id === id).status = status
        return { id, status }
      },
      getOutfitUsage: async (id) => ({ id, status: 'approved', binding_count: 0, bindings: [] }),
      deleteOutfitDraft: async () => ({ id: 31 }),
      assignOutfitVariant: async (scId, outfitId) => {
        savedOutfitBindings.push({ scId, outfitId })
        return { id: scId, outfit_variant_id: outfitId }
      },
      updateCharacterVisualType: async (id, visual_type) => ({ id, visual_type }),
      listVisualAssets: async () => [],
    },
    '@/components/layout/ProjectManagerDialog.vue': {},
    '@/components/referenceLibrary/ReferenceLibrary.vue': {},
    '@/components/referenceLibrary/referenceLibrary': refLibHelper,
    '@/components/visualSettings/ProjectSceneDialog.vue': {},
    '@/components/visualSettings/visualSettingsUi': visualSettingsUiMod,
    '@/components/workspace/DrawingVersionSelector.vue': {},
    '@/components/workspace/EmptyGuidance.vue': {},
    '@/components/workspace/StageStatusStrip.vue': {},
    '@/components/workspace/VisualSettingDetails.vue': {},
    '@/components/workspace/WorkspaceContextBar.vue': {},
    '@/composables/useUnsavedGuard': useUnsavedGuardMod,
    '@/stores/activityCenter': { useActivityCenterStore: () => ({ upsertActivity: (a) => activities.push(a) }) },
    '@/stores/projectContext': {
      useProjectContextStore: () => ({
        selectedProjectId,
        loadingProjects,
        refreshProjects: async () => {},
        getLastScriptId: (pid) => cachedScripts.get(pid) ?? null,
        setLastScriptId: (pid, sid) => cachedScripts.set(pid, sid),
      }),
    },
    '@/utils/workspaceActivity': workspaceActivityMod,
  })

  const scope = vue.effectScope()
  const state = scope.run(() => comp.setup({}, { emit() {}, expose() {} }))
  try {
    await mountedHook()
    await flush()

    // 1. 历史 ?tab=bindings 自动归一为 settings；切换到 references 写入 URL
    assert.equal(state.activeTab.value, 'settings')
    assert.equal(state.selectedScriptId.value, 11)
    assert.equal(state.activeCharacters.value.length, 1)
    assert.equal(state.scenes.value.length, 1)
    assert.equal(state.propsList.value.length, 1)

    // 2. 确认草稿造型并自动绑定到当前剧本唯一未绑定分段角色
    await state.handleApproveOutfit(31)
    await flush()
    assert.deepEqual(savedOutfitStatuses, [{ id: 31, status: 'approved' }])
    assert.deepEqual(savedOutfitBindings, [{ scId: 1001, outfitId: 31 }])

    // 3. 固定场景新增与编辑（经统一 ProjectSceneDialog 提交）
    state.openSceneDialog()
    assert.equal(state.sceneDialogVisible.value, true)
    assert.equal(state.editingScene.value, null)
    await state.submitScene({
      name: '旧船坞',
      location_type: 'outdoor',
      environment_details: '',
      color_palette: '',
      landmarks: ['灯塔', '铁桥'],
      spatial_relations: {},
      camera_presets: [],
    })
    assert.equal(createdScenes.length, 1)
    assert.deepEqual(createdScenes[0].landmarks, ['灯塔', '铁桥'])

    state.openSceneDialog(scenesData[0])
    assert.equal(state.editingScene.value.id, 201)
    await state.submitScene({
      name: scenesData[0].name,
      location_type: scenesData[0].location_type,
      environment_details: '雨后的石板路',
      color_palette: scenesData[0].color_palette,
      landmarks: scenesData[0].landmarks,
      spatial_relations: scenesData[0].spatial_relations,
      camera_presets: scenesData[0].camera_presets,
    })
    assert.equal(updatedScenes.length, 1)
    assert.equal(updatedScenes[0].id, 201)

    // 4. 固定物品新增与编辑
    state.openPropDialog()
    state.propForm.name = '黄铜钥匙'
    state.propForm.description = '带齿轮纹路'
    await state.submitProp()
    assert.equal(createdProps.length, 1)
    assert.equal(createdProps[0].name, '黄铜钥匙')

    state.openPropDialog(propsData[0])
    state.propForm.description = '更新后的描述'
    await state.submitProp()
    assert.equal(updatedProps.length, 1)
    assert.equal(updatedProps[0].id, 301)

    // 5. 从角色/场景/物品跳转到参考图页签携带对应强外键参数
    state.openOwnerInReferences('scene', 201)
    assert.equal(state.activeTab.value, 'references')
    assert.equal(route.query.scene_id, '201')
    assert.equal(route.query.reference_category, 'scene')

    state.openOwnerInReferences('prop', 301)
    assert.equal(route.query.prop_id, '301')
    assert.equal(route.query.reference_category, 'prop')

    // 6. 参考图任务回报写入活动中心携带强外键
    state.handleReferenceTask(
      {
        id: 88,
        project_id: 1,
        entity_type: 'prop',
        character_id: null,
        scene_id: null,
        prop_id: 301,
        subject_name: '铜怀表',
        status: 'running',
        progress: { completed: 1, total: 2 },
        updated_at: '2026-10-01T00:00:00Z',
      },
      11,
    )
    assert.equal(activities.length, 1)
    assert.equal(activities[0].propId, 301)
    assert.equal(activities[0].scriptId, 11)
    assert.match(activities[0].route, /script_id=11.*reference_task_id=88/)
  } finally {
    scope.stop()
  }
})

test('Phase 3C 源码静态红线校验：零 el-badge、零 Emoji、零 legacy CSS、零 toLocaleString、单层 2 页签与无障碍完备', () => {
  const phase3cFiles = [
    'views/VisualSettingsWorkspaceView.vue',
    'components/visualSettings/ProjectSceneDialog.vue',
    'components/referenceLibrary/ReferenceLibrary.vue',
    'components/referenceLibrary/ReferenceBatchGenerator.vue',
    'components/referenceLibrary/ReferenceQuickPicker.vue',
    'components/referenceLibrary/referenceLibrary.ts',
    'components/visualSettings/visualSettingsUi.ts',
  ]
  const emojiRe = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u
  const legacyVarRe = /--(?:color-|text-main|panel-shadow|panel-border)/
  const cjkPunctRe = /[：、；，。！？（）]/

  for (const rel of phase3cFiles) {
    const content = fs.readFileSync(path.join(SRC_ROOT, rel), 'utf8')
    assert.equal(content.includes('<el-badge'), false, `${rel} must not use el-badge`)
    assert.equal(emojiRe.test(content), false, `${rel} must not contain system emojis`)
    assert.equal(legacyVarRe.test(content), false, `${rel} must not use legacy CSS variables`)
    assert.equal(content.includes('toLocaleString('), false, `${rel} must not call toLocaleString()`)
    if (rel.endsWith('.vue')) {
      const { descriptor } = parse(content)
      const tplNoComments = (descriptor.template?.content || '').replace(/<!--[\s\S]*?-->/g, '')
      assert.equal(
        cjkPunctRe.test(tplNoComments),
        false,
        `${rel} template must not hardcode Chinese punctuation`,
      )
      assert.equal(
        /<el-collapse-item[\s\S]*?<template #title>[\s\S]*?<InfoTip/.test(tplNoComments),
        false,
        `${rel} must not nest InfoTip inside el-collapse-item #title`,
      )
      // 所有含 InfoTip 的 el-form-item 必须显式传 for=""，防止 Element Plus 把 button 嵌进 <label for="...">
      const formItemInfoMatches =
        tplNoComments.match(/<el-form-item\b(?:"[^"]*"|'[^']*'|[^>"'])*>[\s\S]*?<\/el-form-item>/g) || []
      for (const block of formItemInfoMatches) {
        if (block.includes('<InfoTip')) {
          const openTag = block.match(/^<el-form-item\b(?:"[^"]*"|'[^']*'|[^>"'])*>/)?.[0] || ''
          assert.ok(
            /\bfor=""/.test(openTag),
            `${rel} el-form-item with InfoTip must set for="" to avoid button-in-label: ${openTag}`,
          )
        }
      }
    }
  }

  // VisualSettingsWorkspaceView 特定红线：单层 2 页签（settings 在 references 左侧）、h2 层级、无障碍与对比度
  const viewSrc = fs.readFileSync(path.join(SRC_ROOT, 'views/VisualSettingsWorkspaceView.vue'), 'utf8')
  const viewTpl = parse(viewSrc).descriptor.template.content
  assert.equal(viewSrc.includes('WorkflowReadiness'), false)
  assert.equal(viewSrc.includes('ai-gradient-button'), false)
  assert.ok(viewTpl.includes('<StageStatusStrip'))
  assert.equal(/<h3\b/.test(viewTpl), false, 'VisualSettingsWorkspaceView must use h2 instead of skipping to h3')
  assert.equal(/<span\s+@click=/.test(viewTpl), false, 'must not use clickable <span>; use semantic <button>')
  assert.equal(viewTpl.includes('outfits.filter('), false, 'must precompute outfits-by-character map')
  assert.equal(viewSrc.includes('opacity: 0.7'), false, 'archived items must not reduce contrast with opacity: 0.7')
  assert.equal((viewTpl.match(/<el-tabs\b/g) || []).length, 1, 'must flatten to single-layer el-tabs')
  assert.equal((viewTpl.match(/<el-tab-pane\b/g) || []).length, 2, 'must merge into 2 top-level tabs')
  assert.ok(
    viewTpl.indexOf('name="settings"') < viewTpl.indexOf('name="references"'),
    '画面设定（settings）页签须位于参考素材库（references）左侧',
  )

  // ProjectSceneDialog 特定红线：无硬编码英文 JSON 错误、带表单提交与未保存关闭保护
  const sceneDlgSrc = fs.readFileSync(
    path.join(SRC_ROOT, 'components/visualSettings/ProjectSceneDialog.vue'),
    'utf8',
  )
  assert.equal(sceneDlgSrc.includes('camera_presets must be a JSON array'), false)
  assert.ok(sceneDlgSrc.includes('@submit.prevent='))
  assert.ok(sceneDlgSrc.includes(':before-close='))

  // ReferenceLibrary 特定红线：每个 el-image 均有 :alt 与 lazy，文件选择框有显式 id/label，960px 双栏拆分，不再重复挂载 ProjectSceneDialog
  const libSrc = fs.readFileSync(
    path.join(SRC_ROOT, 'components/referenceLibrary/ReferenceLibrary.vue'),
    'utf8',
  )
  const libTpl = parse(libSrc).descriptor.template.content
  const imageTags = libTpl.match(/<el-image\b[^>]*>/g) || []
  assert.ok(imageTags.length >= 4)
  for (const tag of imageTags) {
    assert.ok(/\s:?alt=/.test(tag), `el-image missing alt attribute: ${tag}`)
    assert.ok(/\blazy\b/.test(tag), `el-image missing lazy attribute: ${tag}`)
  }
  assert.equal(libTpl.includes('<ProjectSceneDialog'), false)
  assert.ok(libTpl.includes('target="_blank"'))
  assert.ok(libSrc.includes("hash: '#negative-presets'"))
  for (const linkBlock of libTpl.match(/<RouterLink\b[^>]*>[\s\S]*?<\/RouterLink>/g) || []) {
    assert.equal(linkBlock.includes('<el-button'), false, `must not nest el-button inside RouterLink: ${linkBlock}`)
  }
  assert.ok(libTpl.includes('type="file"'))
  assert.ok(libTpl.includes(':id="uploadFileInputId"'))
  assert.equal(
    (libTpl.match(/:for="uploadFileInputId"/g) || []).length,
    1,
    'upload file input should have exactly one associated label',
  )
  const labelSlotBlocks = libTpl.match(/<template #label>[\s\S]*?<\/template>/g) || []
  for (const block of labelSlotBlocks) {
    assert.equal(
      /<label\b/.test(block),
      false,
      `must not nest <label> inside el-form-item #label: ${block}`,
    )
  }
  assert.ok(libSrc.includes('min(960px, calc(100vw - 32px))'))
  assert.ok(libSrc.includes('formatLocalDateTime'))

  // ReferenceBatchGenerator 特定红线
  const batchSrc = fs.readFileSync(
    path.join(SRC_ROOT, 'components/referenceLibrary/ReferenceBatchGenerator.vue'),
    'utf8',
  )
  assert.equal(batchSrc.includes('v-show="stage'), false)
  assert.ok(batchSrc.includes('v-if="stage === 0"'))
  assert.ok(batchSrc.includes('v-else-if="stage === 1"'))
  assert.ok(batchSrc.includes('content-visibility: auto'))
  assert.ok(batchSrc.includes('scroll-padding-top: 148px'))
  assert.equal(batchSrc.includes('--c-danger'), false, 'must replace undefined --c-danger with --c-job-failed-fg')
  assert.ok(batchSrc.includes('minmax(0, 1.5fr) 120px minmax(0, 1fr)'))
  assert.ok(batchSrc.includes('retryFailedPrompts'))
  assert.ok(batchSrc.includes(':before-close='))
  assert.ok(batchSrc.includes('<JobStatusBadge'))
  assert.ok(batchSrc.includes('<JobProgressBar'))
  assert.ok(batchSrc.includes('<JobInlineBanner'))

  // 中英文 i18n 关键文案校验
  const messagesSrc = fs.readFileSync(path.join(SRC_ROOT, 'i18n/messages.ts'), 'utf8')
  const exportsObj = {}
  vm.runInNewContext(
    ts.transpileModule(messagesSrc, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
    { exports: exportsObj },
  )
  const { zh, en } = exportsObj.messages
  assert.equal(zh.visualSettings.tabs.references, '参考素材库')
  assert.equal(zh.visualSettings.tabs.bindings, '造型与场景')
  assert.equal(zh.visualSettings.actionsColumn, '操作')
  assert.equal(en.visualSettings.actionsColumn, 'Actions')
  assert.equal(zh.referenceLibrary.confirmOutfitNow, '立即确认')
  assert.equal(zh.referenceLibrary.goRecompile, '前往重编')
})

test('复审回归：ReferenceLibrary 清空 clearable 校验不绕过且槽位缩略图兼容无本地预览资产', async () => {
  const { FakeEventSource } = createFakeEventSource()
  const originalEventSource = global.EventSource
  const originalWindow = global.window
  global.EventSource = FakeEventSource
  global.window = { addEventListener() {}, removeEventListener() {} }

  let singletonJobs = null
  const loader = createSrcLoader({
    '@/api/jobs': {
      isActiveJobStatus: (s) => s === 'queued' || s === 'running',
      isTerminalJobStatus: (s) => ['succeeded', 'failed', 'suspended'].includes(s),
      jobEventsUrl: (id) => `/api/jobs/${id}/events`,
      listJobs: async () => [],
      getJob: async () => ({ id: 1, status: 'succeeded' }),
      suspendJob: async () => ({ id: 1, status: 'suspended' }),
    },
    pinia: {
      defineStore: (_name, setup) => () => {
        if (!singletonJobs) singletonJobs = setup()
        return singletonJobs
      },
    },
  })
  const jobsStoreMod = loader.load('stores/jobs.ts')
  const useJobMod = loader.load('composables/useJob.ts')
  const useUnsavedGuardMod = createSrcLoader({
    'element-plus': { ElMessageBox: { confirm: async () => {} } },
    'vue-router': { onBeforeRouteLeave: () => {} },
  }).load('composables/useUnsavedGuard.ts')
  const refRunMod = loader.load('runs/referenceGeneration.ts')
  const refLibHelper = loader.load('components/referenceLibrary/referenceLibrary.ts')
  const visualSettingsUiMod = loader.load('components/visualSettings/visualSettingsUi.ts')
  const datetimeMod = loader.load('utils/datetime.ts')

  const props = vue.reactive({
    projectId: 1,
    scriptId: 11,
    characters: [{ id: 11, label: '林夏' }],
    scenes: [{ id: 71, project_id: 1, scene_key: 'dock', name: '码头', environment_details: '', negative_constraints: '', status: 'approved' }],
    propsList: [],
    outfits: [
      { id: 51, character_id: 11, name: '工装', version: 1, status: 'approved', accessories: [] },
      { id: 52, character_id: 11, name: '雨衣', version: 1, status: 'approved', accessories: [] },
    ],
    currentCharacters: [
      { character_id: 11, outfit_variant_id: 51 },
      { character_id: 11, outfit_variant_id: 52 },
    ],
    assets: [
      {
        id: 10,
        project_id: 1,
        entity_type: 'character',
        character_id: 11,
        scene_id: null,
        prop_id: null,
        outfit_variant_id: null,
        role: 'identity_face',
        status: 'approved',
        version: 2,
        object_id: null,
        object_url: null,
      },
      {
        id: 9,
        project_id: 1,
        entity_type: 'character',
        character_id: 11,
        scene_id: null,
        prop_id: null,
        outfit_variant_id: null,
        role: 'identity_face',
        status: 'approved',
        version: 1,
        object_id: 9,
        object_url: '/api/objects/9/content',
      },
    ],
    tools: [
      {
        id: 2,
        name: 'EditTool',
        provider: 'openai_images_compatible',
        is_default: true,
        capabilities: {
          features: ['txt2img', 'img2img'],
          reference_images: { max_images: 2, requires_canvas: true, transport: 'multipart' },
        },
      },
    ],
  })

  const route = vue.reactive({ path: '/visual-settings', query: { project_id: '1' } })
  const comp = compileSfcSetup('components/referenceLibrary/ReferenceLibrary.vue', {
    vue: { ...vue, onMounted: () => {}, onBeforeUnmount: () => {} },
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (k) => k }) },
    'vue-router': {
      RouterLink: {},
      useRoute: () => route,
      useRouter: () => ({ replace: async (next) => { route.query = { ...next.query } }, push: async () => {} }),
    },
    'element-plus': { ElMessage: { success() {}, error() {}, warning() {} }, ElMessageBox: { confirm: async () => {} } },
    '@element-plus/icons-vue': {},
    '@/api/errors': loader.load('api/errors.ts'),
    '@/api/imageSpecs': {
      listImageSpecPresets: async () => [],
      renderNegativePresetForPromptType: () => '',
    },
    '@/api/references': {
      listReferenceCategories: async () => [
        {
          entity_type: 'character',
          roles: [
            { role: 'identity_face', label_key: 'identity_face' },
            { role: 'identity_full_body', label_key: 'identity_full_body' },
          ],
        },
        { entity_type: 'scene', roles: [{ role: 'scene_master', label_key: 'scene_master' }] },
      ],
      listReferenceTasks: async () => [],
      getReferenceTask: async () => ({}),
      previewReferencePrompts: async (_pid, payload) => ({
        prompts: Object.fromEntries(payload.roles.map((r) => [r, `prompt ${r}`])),
      }),
      createReferenceTask: async () => ({}),
      continueReferenceTask: async () => ({}),
      approveReferenceImage: async () => ({}),
    },
    '@/api/visualSettings': {
      createProjectScene: async () => ({}),
      updateProjectScene: async () => ({}),
      createProjectProp: async () => ({}),
      updateProjectProp: async () => ({}),
      uploadVisualAsset: async () => ({}),
      setVisualAssetStatus: async () => ({}),
    },
    '@/components/jobs/JobInlineBanner.vue': {},
    '@/components/jobs/JobProgressBar.vue': {},
    '@/components/jobs/JobStatusBadge.vue': {},
    '@/components/workspace/EmptyGuidance.vue': {},
    '@/components/workspace/InfoTip.vue': {},
    '@/components/workspace/OutputLanguageSelect.vue': {},
    '@/components/visualSettings/ProjectSceneDialog.vue': {},
    '@/components/visualSettings/visualSettingsUi': visualSettingsUiMod,
    '@/composables/useJob': useJobMod,
    '@/composables/useUnsavedGuard': useUnsavedGuardMod,
    '@/runs/referenceGeneration': refRunMod,
    '@/stores/jobs': jobsStoreMod,
    '@/stores/drawingScope': {
      useDrawingScopeStore: () => ({
        items: vue.ref([]),
        current: vue.ref(null),
        hasMultipleVersions: vue.ref(false),
        otherVersions: vue.ref([]),
      }),
    },
    '@/api/drawings': {
      listReusableReferences: async () => [],
      reuseReferences: async () => ({}),
    },
    '@/utils/datetime': datetimeMod,
    '@/utils/comfyWorkflowParser': createSrcLoader().load('@/utils/comfyWorkflowParser'),
    '@/utils/resolutionPresets': createSrcLoader().load('@/utils/resolutionPresets'),
    './referenceLibrary': refLibHelper,
    './ReferenceBatchGenerator.vue': {},
    './ReferenceQuickPicker.vue': {},
    './VisualProfileEditor.vue': {},
  })

  const scope = vue.effectScope()
  const state = scope.run(() => comp.setup(props, { emit() {}, expose() {} }))
  try {
    await flush()

    // 1. 槽位缩略图跳过无 object_url 的条目，优先命中可预览已确认图
    assert.equal(state.approvedSlotMap.value.get('identity_face')?.length, 2)
    assert.equal(state.slotPreviewAsset('identity_face')?.id, 9)
    assert.deepEqual(state.slotPreviewUrls('identity_face'), ['/api/objects/9/content'])
    assert.equal(state.approvedCount(state.selectedOwner.value), 2)

    // 2. clearable 发出 undefined 时，多造型和必选画布校验仍严格拦截
    state.openGenerator('identity_full_body')
    await flush()
    state.generateForm.outfit_variant_id = 51
    state.generateForm.canvas_asset_id = 9
    assert.equal(state.canCreate.value, true)
    state.generateForm.outfit_variant_id = undefined
    assert.equal(state.canCreate.value, false, '清空造型发出 undefined 时不得绕过多造型校验')
    state.generateForm.outfit_variant_id = 51
    state.generateForm.canvas_asset_id = undefined
    assert.equal(state.canCreate.value, false, '清空画布发出 undefined 时不得绕过画布必选校验')
  } finally {
    scope.stop()
    jobsStoreMod.useJobsStore().disposeAll()
    global.EventSource = originalEventSource
    global.window = originalWindow
  }
})

test('ProjectSceneDialog 统一场景表单支持中英文分隔地标、本地化 JSON 校验与未保存关闭保护', async () => {
  const loader = createSrcLoader()
  const visualSettingsUiMod = loader.load('components/visualSettings/visualSettingsUi.ts')
  const errors = []
  let confirmAllow = false
  let confirmCalls = 0
  const emitted = []
  const props = vue.reactive({ modelValue: true, scene: null, saving: false })

  const comp = compileSfcSetup('components/visualSettings/ProjectSceneDialog.vue', {
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (k) => k }) },
    'element-plus': {
      ElMessage: { error: (msg) => errors.push(msg), success() {}, warning() {} },
      ElMessageBox: {
        confirm: async () => {
          confirmCalls += 1
          if (!confirmAllow) throw new Error('cancel')
        },
      },
    },
    '@/components/workspace/InfoTip.vue': {},
    '@/components/visualSettings/visualSettingsUi': visualSettingsUiMod,
    '@/composables/useUnsavedGuard': createSrcLoader({
      'element-plus': {
        ElMessageBox: {
          confirm: async () => {
            confirmCalls += 1
            if (!confirmAllow) throw new Error('cancel')
          },
        },
      },
      'vue-router': { onBeforeRouteLeave: () => {} },
    }).load('composables/useUnsavedGuard.ts'),
  })

  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (...args) => emitted.push(args),
      expose() {},
    }),
  )

  try {
    // 非法 JSON 展开高级区并抛出本地化错误键，禁止提交
    state.form.name = '废弃车站'
    state.form.spatial_relations = '{broken'
    state.handleSubmit()
    assert.equal(emitted.filter((e) => e[0] === 'submit').length, 0)
    assert.deepEqual(state.advancedPanels.value, ['advanced'])
    assert.equal(errors.at(-1), 'visualSettings.errors.spatialRelationsInvalid')

    state.form.spatial_relations = '{"platform":"north"}'
    state.form.camera_presets = '{"not":"array"}'
    state.handleSubmit()
    assert.equal(errors.at(-1), 'visualSettings.errors.cameraPresetsInvalid')

    // 未保存修改触发关闭拦截，取消保留弹窗，确认放行
    assert.equal(state.isDirty.value, true)
    let doneCalled = false
    await state.handleBeforeClose(() => { doneCalled = true })
    assert.equal(confirmCalls, 1)
    assert.equal(doneCalled, false)

    confirmAllow = true
    await state.handleBeforeClose(() => { doneCalled = true })
    assert.equal(doneCalled, true)

    // 合法 JSON + 混合中英文逗号与顿号地标正常派发 submit
    state.form.camera_presets = '[{"lens":35}]'
    state.form.landmarks = '月台, 铁轨，灯塔、石桥'
    state.handleSubmit()
    const submitted = emitted.find((e) => e[0] === 'submit')
    assert.ok(submitted)
    assert.deepEqual(submitted[1].landmarks, ['月台', '铁轨', '灯塔', '石桥'])
    assert.deepEqual(submitted[1].spatial_relations, { platform: 'north' })
    assert.deepEqual(submitted[1].camera_presets, [{ lens: 35 }])
  } finally {
    scope.stop()
  }
})
