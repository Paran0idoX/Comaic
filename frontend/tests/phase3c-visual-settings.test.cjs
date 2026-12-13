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

test('visualSettingsUi 解析单层 3 页签与历史别名、构建 O(1) 绑定查找表、区分场景新增与复制、节流回焦刷新', () => {
  const loader = createSrcLoader()
  const ui = loader.load('components/visualSettings/visualSettingsUi.ts')

  // 页签与历史深链别名解析
  assert.equal(ui.parseVisualSettingsTab('references'), 'references')
  assert.equal(ui.parseVisualSettingsTab('bindings'), 'bindings')
  assert.equal(ui.parseVisualSettingsTab('drafts'), 'drafts')
  assert.equal(ui.parseVisualSettingsTab('assignments'), 'bindings')
  assert.equal(ui.parseVisualSettingsTab('library'), 'drafts')
  assert.equal(ui.parseVisualSettingsTab('assets'), 'references')
  assert.equal(ui.parseVisualSettingsTab(['assignments', 'drafts']), 'bindings')
  assert.equal(ui.parseVisualSettingsTab('unknown'), 'references')
  assert.equal(ui.parseVisualSettingsTab(undefined), 'references')

  // 角色评测人脸类型归一化（防止空值导致 36px 空白下拉）
  assert.equal(ui.normalizeCharacterVisualType('realistic_human'), 'realistic_human')
  assert.equal(ui.normalizeCharacterVisualType('non_human'), 'non_human')
  assert.equal(ui.normalizeCharacterVisualType('stylized_human'), 'stylized_human')
  assert.equal(ui.normalizeCharacterVisualType(null), 'stylized_human')
  assert.equal(ui.normalizeCharacterVisualType(''), 'stylized_human')

  // 场景复制清空临时状态（且不解析历史残值），显式新建/编辑则保留并校验 object_states 与 lighting_state
  const existingScene = {
    id: 10,
    project_id: 1,
    script_scene_id: 20,
    version: 1,
    landmarks: ['码头灯塔'],
    spatial_relations: { pier: 'south' },
    camera_presets: [{ lens: 35 }],
    object_states: { gate: 'open' },
    color_palette: ['冷蓝'],
    lighting_state: { lamp: 'warm' },
    status: 'approved',
  }
  const copiedPayload = ui.buildSceneVersionPayload(
    {
      script_scene_id: 20,
      landmarks: '码头灯塔',
      spatial_relations: '{"pier":"south"}',
      camera_presets: '[{"lens":35}]',
      object_states: '历史残值不解析',
      color_palette: '["冷蓝"]',
      lighting_state: '历史光照不解析',
    },
    existingScene,
    null,
    'save error',
  )
  assert.deepEqual(copiedPayload.object_states, {})
  assert.deepEqual(copiedPayload.lighting_state, {})
  assert.deepEqual(copiedPayload.landmarks, ['码头灯塔'])
  assert.deepEqual(copiedPayload.spatial_relations, { pier: 'south' })

  const freshPayload = ui.buildSceneVersionPayload(
    {
      script_scene_id: 20,
      landmarks: '旧船坞, 铁桥',
      spatial_relations: '{"bridge":"north"}',
      camera_presets: '[]',
      object_states: '{"door":"closed"}',
      color_palette: '["石板灰"]',
      lighting_state: '{"overhead":"dim"}',
    },
    null,
    null,
    'save error',
  )
  assert.deepEqual(freshPayload.object_states, { door: 'closed' })
  assert.deepEqual(freshPayload.lighting_state, { overhead: 'dim' })
  assert.deepEqual(freshPayload.landmarks, ['旧船坞', '铁桥'])

  assert.throws(
    () =>
      ui.buildSceneVersionPayload(
        {
          script_scene_id: 20,
          landmarks: '',
          spatial_relations: '{}',
          camera_presets: '[]',
          object_states: '[]',
          color_palette: '[]',
          lighting_state: '{}',
        },
        null,
        null,
        'save error',
      ),
    /object_states must be a JSON object/,
  )

  // O(1) 绑定查找表预计算
  const outfits = [
    { id: 1, outline_character_id: 100, status: 'approved', name: '工装', version: 1 },
    { id: 2, outline_character_id: 100, status: 'draft', name: '雨衣', version: 1 },
    { id: 3, outline_character_id: 100, status: 'draft', name: '未绑草稿', version: 1 },
    { id: 4, outline_character_id: 100, status: 'archived', name: '旧装', version: 1 },
    { id: 5, outline_character_id: 200, status: 'approved', name: '他人服装', version: 1 },
  ]
  const characters = [
    { id: 10, outline_character_id: 100, outfit_variant_id: 2, name: '林夏' },
    { id: 11, outline_character_id: null, outfit_variant_id: null, name: '路人' },
  ]
  const sceneVersions = [
    { id: 50, script_scene_id: 30, version: 1, status: 'approved' },
    { id: 51, script_scene_id: 30, version: 2, status: 'draft' },
    { id: 52, script_scene_id: 30, version: 3, status: 'draft' },
  ]
  const scenes = [{ id: 30, name: '维修店', selected_visual_version_id: 51 }]
  const lookups = ui.buildBindingLookups(characters, scenes, outfits, sceneVersions)
  assert.deepEqual(
    lookups.characterOutfitOptions.get(10).map((item) => item.id),
    [1, 2],
  )
  assert.deepEqual(lookups.characterOutfitOptions.get(11), [])
  assert.deepEqual(
    lookups.sceneVersionOptions.get(30).map((item) => item.id),
    [50, 51],
  )
  assert.equal(lookups.outfitById.get(2)?.name, '雨衣')
  assert.equal(lookups.sceneVersionById.get(51)?.version, 2)

  // 草稿审核箱「确认并应用」目标解析：不覆盖已确认绑定，仅在唯一未定目标时自动绑定
  assert.equal(
    ui.resolveAutoApplyCharacterForDraftOutfit(outfits[1], characters, lookups.outfitById),
    null,
    '已绑定到此草稿的角色无需重复绑定',
  )
  assert.equal(
    ui.resolveAutoApplyCharacterForDraftOutfit(outfits[2], characters, lookups.outfitById)?.id,
    10,
    '唯一同大纲角色当前仅绑定草稿时允许自动应用',
  )
  const approvedBoundChars = [{ id: 10, outline_character_id: 100, outfit_variant_id: 1, name: '林夏' }]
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

test('visualProfileUi 与 VisualProfileEditor 使用结构化脏态比对、唯一稳定 fact key 与预计算视角', async () => {
  const loader = createSrcLoader()
  const profileUi = loader.load('components/referenceLibrary/visualProfileUi.ts')

  assert.deepEqual(profileUi.viewsForProfileKind('character'), [
    'identity_face',
    'identity_full_body',
    'identity_side',
    'identity_back',
  ])
  assert.deepEqual(profileUi.viewsForProfileKind('outfit'), [
    'identity_face',
    'identity_full_body',
    'identity_side',
    'identity_back',
  ])
  assert.deepEqual(profileUi.viewsForProfileKind('scene_subject'), ['scene_master'])
  assert.deepEqual(profileUi.viewsForProfileKind('prop_subject'), ['prop_reference'])

  const makeFact = (attribute, natural) => ({
    kind: 'head',
    attribute,
    must_keep: true,
    polarity: 'required',
    source_field: 'appearance',
    source_excerpt: attribute,
    views: ['identity_face'],
    selected: 0,
    default_index: 0,
    selection_reason: 'explicit',
    options: [{ natural, tags: [attribute] }],
  })
  const initialProfiles = [
    {
      id: 9,
      revision: 1,
      source_hash: 'b'.repeat(64),
      kind: 'character',
      project_id: 1,
      owner_id: 11,
      format_version: 1,
      data: {
        human: true,
        facts: [makeFact('hair_color', 'Black hair'), makeFact('eye_color', 'Amber eyes')],
      },
    },
  ]

  const comp = compileSfcSetup('components/referenceLibrary/VisualProfileEditor.vue', {
    './visualProfileUi': profileUi,
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('en'), t: (k) => k }) },
    'element-plus': { ElMessage: { error() {} } },
    '@/api/errors': { apiErrorMessage: (e) => e.message },
    '@/api/references': {
      updateVisualProfile: async (profile) => ({ ...profile, revision: profile.revision + 1 }),
    },
  })

  const props = vue.reactive({
    disabled: false,
    confirmReplacement: async () => true,
    profiles: initialProfiles,
  })
  const scope = vue.effectScope()
  const state = scope.run(() => comp.setup(props, { emit() {}, expose() {} }))
  try {
    assert.equal(state.dirty.value, false)
    assert.equal(state.colonSeparator.value, ': ')
    const [firstFact, secondFact] = state.drafts.value[0].data.facts
    const key1 = state.factKeyOf(firstFact)
    const key2 = state.factKeyOf(secondFact)
    assert.notEqual(key1, key2)

    // 修改后结构化脏态立即变 true；改回原值后变回 false（无 JSON.stringify）
    secondFact.options[0].tags = ['amber eyes', 'bright']
    await vue.nextTick()
    assert.equal(state.dirty.value, true)
    secondFact.options[0].tags = ['eye_color']
    await vue.nextTick()
    assert.equal(state.dirty.value, false)

    // 删除首条事实后，第二条事实的渲染 key 必须保持不变
    state.removeFact(state.drafts.value[0], firstFact)
    await vue.nextTick()
    assert.equal(state.dirty.value, true)
    assert.equal(state.drafts.value[0].data.facts.length, 1)
    assert.equal(state.factKeyOf(state.drafts.value[0].data.facts[0]), key2)
  } finally {
    scope.stop()
  }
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
  const refRunMod = loader.load('runs/referenceGeneration.ts')
  const refLibHelper = loader.load('components/referenceLibrary/referenceLibrary.ts')
  const visualSettingsUiMod = loader.load('components/visualSettings/visualSettingsUi.ts')
  const datetimeMod = loader.load('utils/datetime.ts')

  const makeAsset = (id, overrides = {}) => ({
    id,
    project_id: 1,
    entity_type: 'character',
    entity_id: 11,
    reference_subject_id: null,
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
    scriptTaskId: 77,
    characters: [{ id: 11, label: '林夏' }],
    outfits: [
      { id: 51, outline_character_id: 11, name: '工装', version: 1, status: 'approved', accessories: [] },
      { id: 52, outline_character_id: 11, name: '雨衣', version: 1, status: 'draft', accessories: [] },
    ],
    currentCharacters: [],
    scenes: [],
    sceneVersions: [],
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
    entity_id: 11,
    reference_subject_id: null,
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
    '@/api/references': {
      visualProfileRefs: (profiles) => profiles.map(({ id, revision, source_hash }) => ({ id, revision, source_hash })),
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
      listReferenceSubjects: async () => [],
      listReferenceTasks: async () => {
        listTasksCalls += 1
        return [taskItem]
      },
      getReferenceTask: async () => taskItem,
      createReferenceSubject: async () => ({}),
      updateReferenceSubject: async () => ({}),
      bindSceneReferenceSubject: async () => ({}),
      previewReferencePrompts: async () => ({ visual_profiles: [], prompts: {} }),
      createReferenceTask: async () => ({}),
      continueReferenceTask: async () => ({}),
      approveReferenceImage: async () => makeAsset(999, { role: 'identity_face', status: 'approved' }),
    },
    '@/api/visualSettings': {
      uploadVisualAsset: async () => makeAsset(500, { role: 'identity_face', status: 'approved' }),
      setVisualAssetStatus: async (id, status) => {
        const found = props.assets.find((item) => item.id === id)
        return { ...found, status }
      },
    },
    '@/components/jobs/JobProgressBar.vue': {},
    '@/components/jobs/JobStatusBadge.vue': {},
    '@/components/workspace/EmptyGuidance.vue': {},
    '@/components/workspace/InfoTip.vue': {},
    '@/components/visualSettings/visualSettingsUi': visualSettingsUiMod,
    '@/composables/useJob': useJobMod,
    '@/runs/referenceGeneration': refRunMod,
    '@/stores/jobs': jobsStoreMod,
    '@/utils/datetime': datetimeMod,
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

    // 4. 确认草稿替换已有已确认脸部参考图 -> 触发下游过期提示，直链 /image-specs
    await state.approveAsset(props.assets[1])
    await flush()
    assert.equal(state.downstreamStaleNotice.value, true)
    assert.deepEqual(state.recompileSpecsLocation.value, {
      path: '/image-specs',
      query: { project_id: '1', script_task_id: '77' },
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

test('VisualSettingsWorkspaceView 同步单层 3 页签与旧别名、清理失效 script_task_id 缓存、修复 saveScene 与草稿确认并应用', async () => {
  const route = vue.reactive({
    path: '/visual-settings',
    query: { project_id: '1', script_task_id: '999', tab: 'assignments' },
  })
  const selectedProjectId = vue.ref(1)
  const cachedScriptTasks = new Map([[1, 999]])
  const clearedProjects = []
  const savedScenes = []
  const savedStatuses = []
  const savedOutfitBindings = []
  const savedSceneBindings = []
  const warnings = []

  const loader = createSrcLoader({})
  const visualSettingsUiMod = loader.load('components/visualSettings/visualSettingsUi.ts')
  const workspaceActivityMod = loader.load('utils/workspaceActivity.ts')

  const task11 = { id: 11, project_id: 1, outline_version_id: 110, status: 'succeeded', total_pages: 4 }
  const draftOutfit = {
    id: 31,
    project_id: 1,
    outline_character_id: 101,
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
  const draftScene = {
    id: 41,
    project_id: 1,
    script_scene_id: 201,
    version: 1,
    status: 'draft',
    landmarks: ['钟楼'],
    spatial_relations: {},
    camera_presets: [],
    object_states: {},
    color_palette: [],
    lighting_state: {},
  }
  const outfitsData = [draftOutfit]
  const sceneVersionsData = [draftScene]
  let mountedHook = null

  const comp = compileSfcSetup('views/VisualSettingsWorkspaceView.vue', {
    vue: { ...vue, onMounted: (fn) => { mountedHook = fn } },
    pinia: { storeToRefs: (store) => store },
    'vue-router': {
      useRoute: () => route,
      useRouter: () => ({
        replace: async (next) => { route.query = { ...next.query } },
        push: async (next) => { route.path = next.path; route.query = { ...next.query } },
        resolve: (next) => ({ fullPath: next.path }),
      }),
    },
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (k) => k }) },
    '@element-plus/icons-vue': {},
    'element-plus': {
      ElMessage: {
        error() {},
        warning: (msg) => warnings.push(msg),
        success() {},
      },
      ElMessageBox: { confirm: async () => {} },
    },
    '@/api/errors': loader.load('api/errors.ts'),
    '@/api/imageGeneration': { listImageGenerationTools: async () => [] },
    '@/api/references': {
      listProjectReferenceCharacters: async () => [{ id: 101, name: '林夏', character_key: 'linxia', visual_type: '' }],
      listOutlineReferenceCharacters: async () => [{ id: 101, name: '林夏', character_key: 'linxia', visual_type: '' }],
    },
    '@/api/scripts': {
      listProjectScriptTasks: async () => [task11],
      listScriptTaskCharacters: async () => [
        { id: 1001, outline_character_id: 101, name: '林夏', character_key: 'linxia', section_no: 1, outfit_variant_id: null },
      ],
      listScriptTaskScenes: async () => [
        { id: 201, task_id: 11, name: '钟楼广场', selected_visual_version_id: null },
      ],
    },
    '@/api/visualSettings': {
      listOutfits: async () => outfitsData,
      listSceneVersions: async () => sceneVersionsData,
      listVisualAssets: async () => [],
      createOutfit: async (_pid, payload) => ({ ...payload, id: 32, project_id: 1, version: 2, status: 'draft' }),
      createSceneVersion: async (_pid, payload) => {
        savedScenes.push(payload)
        return { ...payload, id: 42, project_id: 1, version: 2, status: 'draft' }
      },
      setConfigurationStatus: async (kind, id, status) => {
        savedStatuses.push({ kind, id, status })
        if (kind === 'outfit') outfitsData.find((i) => i.id === id).status = status
        if (kind === 'scene') sceneVersionsData.find((i) => i.id === id).status = status
        return { id, status }
      },
      assignOutfitVariant: async (charId, outfitId) => {
        savedOutfitBindings.push({ charId, outfitId })
        return { id: charId, outfit_variant_id: outfitId }
      },
      selectSceneVisualVersion: async (sceneId, versionId) => {
        savedSceneBindings.push({ sceneId, versionId })
        return { id: sceneId, selected_visual_version_id: versionId }
      },
      getConfigurationUsage: async () => ({ id: 1, binding_count: 0, bindings: [] }),
      deleteConfigurationDraft: async () => ({ id: 1 }),
      updateOutlineCharacterVisualType: async (id, visual_type) => ({ id, visual_type }),
    },
    '@/components/layout/ProjectManagerDialog.vue': {},
    '@/components/referenceLibrary/ReferenceLibrary.vue': {},
    '@/components/visualSettings/visualSettingsUi': visualSettingsUiMod,
    '@/components/workspace/EmptyGuidance.vue': {},
    '@/components/workspace/StageStatusStrip.vue': {},
    '@/components/workspace/VisualSettingDetails.vue': {},
    '@/components/workspace/WorkspaceContextBar.vue': {},
    '@/stores/activityCenter': { useActivityCenterStore: () => ({ upsertActivity() {} }) },
    '@/stores/jobs': { useJobsStore: () => ({ getLatestJobForTarget: () => null }) },
    '@/stores/projectContext': {
      useProjectContextStore: () => ({
        selectedProjectId,
        getLastScriptTaskId: (pid) => cachedScriptTasks.get(pid) ?? null,
        setLastScriptTaskId: (pid, tid) => cachedScriptTasks.set(pid, tid),
        clearLastScriptTaskId: (pid) => {
          clearedProjects.push(pid)
          cachedScriptTasks.delete(pid)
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

    // 1. 历史 tab=assignments 归一化到 bindings 并同步回 URL；失效 script_task_id=999 清理 projectContext 缓存
    assert.equal(state.activeBibleTab.value, 'bindings')
    assert.equal(route.query.tab, 'bindings')
    assert.ok(clearedProjects.includes(1))
    assert.equal(cachedScriptTasks.has(1), false)
    assert.ok(warnings.includes('visualSettings.errors.targetUnavailable'))

    // 2. 角色评测类型空值归一化为 stylized_human
    assert.equal(state.outlineCharacterOptions.value[0].visual_type, 'stylized_human')

    // 3. 双向同步 URL ?tab=drafts / ?tab=library 别名
    route.query = { ...route.query, tab: 'library' }
    await flush()
    assert.equal(state.activeBibleTab.value, 'drafts')
    assert.equal(route.query.tab, 'drafts')

    // 4. 切到有效脚本任务 11，测试「确认并应用」草稿自动审批并绑定唯一未定角色与场景
    route.query = { project_id: '1', script_task_id: '11', tab: 'drafts' }
    await flush()
    assert.equal(state.selectedTaskId.value, 11)
    await state.approveAndApplyDraft('outfit', draftOutfit)
    await flush()
    assert.deepEqual(savedStatuses[0], { kind: 'outfit', id: 31, status: 'approved' })
    assert.deepEqual(savedOutfitBindings[0], { charId: 1001, outfitId: 31 })

    await state.approveAndApplyDraft('scene', draftScene)
    await flush()
    assert.deepEqual(savedStatuses[1], { kind: 'scene', id: 41, status: 'approved' })
    assert.deepEqual(savedSceneBindings[0], { sceneId: 201, versionId: 41 })

    // 5. 显式新增场景（非复制）保留编辑的 object_states 与 lighting_state；复制场景则清空
    state.openSceneEditor()
    state.sceneForm.script_scene_id = 201
    state.sceneForm.landmarks = '钟楼拱门'
    state.sceneForm.object_states = '{"bell":"intact"}'
    state.sceneForm.lighting_state = '{"sky":"overcast"}'
    await state.saveScene(false)
    assert.deepEqual(savedScenes[0].object_states, { bell: 'intact' })
    assert.deepEqual(savedScenes[0].lighting_state, { sky: 'overcast' })

    state.openSceneEditor({
      ...draftScene,
      object_states: { bell: 'cracked' },
      lighting_state: { sky: 'night' },
    })
    await state.saveScene(false)
    assert.deepEqual(savedScenes[1].object_states, {})
    assert.deepEqual(savedScenes[1].lighting_state, {})
  } finally {
    scope.stop()
  }
})

test('Phase 3C 源码静态红线校验：零 el-badge、零 Emoji、零 legacy CSS、零 toLocaleString、零硬编码中文标点、单层 3 页签与无障碍完备', () => {
  const phase3cFiles = [
    'views/VisualSettingsWorkspaceView.vue',
    'components/referenceLibrary/ReferenceLibrary.vue',
    'components/referenceLibrary/ReferenceBatchGenerator.vue',
    'components/referenceLibrary/VisualProfileEditor.vue',
    'components/referenceLibrary/ReferenceQuickPicker.vue',
    'components/referenceLibrary/referenceLibrary.ts',
    'components/referenceLibrary/visualProfileUi.ts',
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
    }
  }

  // VisualSettingsWorkspaceView 特定红线
  const viewSrc = fs.readFileSync(path.join(SRC_ROOT, 'views/VisualSettingsWorkspaceView.vue'), 'utf8')
  const viewTpl = parse(viewSrc).descriptor.template.content
  assert.equal(viewSrc.includes('WorkflowReadiness'), false)
  assert.equal(viewSrc.includes('scripts.config.pagesUnit'), false)
  assert.equal(viewSrc.includes('scripts.config.pagesCount'), true)
  assert.equal(viewSrc.includes('ai-gradient-button'), false)
  assert.equal((viewTpl.match(/<el-tabs\b/g) || []).length, 1, 'must flatten to single-layer el-tabs')
  assert.equal(viewTpl.includes('.filter('), false, 'bindings/drafts templates must not run O(N*M) .filter()')
  assert.equal(viewTpl.includes('.find('), false, 'bindings/drafts templates must not run O(N*M) .find()')

  // VisualProfileEditor 特定红线
  const profileSrc = fs.readFileSync(
    path.join(SRC_ROOT, 'components/referenceLibrary/VisualProfileEditor.vue'),
    'utf8',
  )
  assert.equal(profileSrc.includes('JSON.stringify'), false)
  assert.equal(profileSrc.includes('InfoTip'), false)
  assert.equal(profileSrc.includes(':key="index"'), false)

  // ReferenceLibrary 特定红线：每个 el-image 均有 :alt，文件选择框有显式 id/label，960px 双栏拆分
  const libSrc = fs.readFileSync(
    path.join(SRC_ROOT, 'components/referenceLibrary/ReferenceLibrary.vue'),
    'utf8',
  )
  const libTpl = parse(libSrc).descriptor.template.content
  const imageTags = libTpl.match(/<el-image\b[^>]*>/g) || []
  assert.ok(imageTags.length >= 4)
  for (const tag of imageTags) {
    assert.ok(/\s:?alt=/.test(tag), `el-image missing alt attribute: ${tag}`)
  }
  assert.ok(libTpl.includes('type="file"'))
  assert.ok(libTpl.includes(':id="uploadFileInputId"'))
  assert.ok(libTpl.includes(':for="uploadFileInputId"'))
  assert.ok(libSrc.includes('min(960px, calc(100vw - 32px))'))
  assert.ok(libSrc.includes('formatLocalDateTime'))

  // ReferenceBatchGenerator 特定红线：分阶段 v-if、content-visibility: auto、scroll-padding-top: 84px、Job 组件
  const batchSrc = fs.readFileSync(
    path.join(SRC_ROOT, 'components/referenceLibrary/ReferenceBatchGenerator.vue'),
    'utf8',
  )
  assert.equal(batchSrc.includes('v-show="stage'), false)
  assert.ok(batchSrc.includes('v-if="stage === 0"'))
  assert.ok(batchSrc.includes('v-else-if="stage === 1"'))
  assert.ok(batchSrc.includes('content-visibility: auto'))
  assert.ok(batchSrc.includes('scroll-padding-top: 84px'))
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
  assert.equal(zh.visualSettings.tabs.bindings, '脚本视觉绑定')
  assert.equal(zh.visualSettings.tabs.drafts, '草稿审核箱')
  assert.equal(zh.visualSettings.actionsColumn, '操作')
  assert.equal(en.visualSettings.actionsColumn, 'Actions')
  assert.equal(zh.visualSettings.assignments.faceEvalType, '评测人脸类型')
  assert.equal(zh.visualSettings.review.approveAndApply, '确认并应用')
  assert.equal(zh.referenceLibrary.confirmOutfitNow, '立即确认')
  assert.equal(zh.referenceLibrary.goRecompile, '前往重编')
  assert.equal(zh.visualSettings.next.handoffToSpecs, '前往生图准备')
})
