const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const Module = require('node:module')
const test = require('node:test')
const vue = require('vue')
const { parse, compileScript } = require('@vue/compiler-sfc')
const ts = require('typescript')
const { createSrcLoader } = require('./helpers/ts-runtime.cjs')

const sourcePath = path.resolve(__dirname, '../src/views/VisualSettingsWorkspaceView.vue')
const { descriptor } = parse(fs.readFileSync(sourcePath, 'utf8'))
const compiled = ts.transpileModule(
  compileScript(descriptor, { id: 'visual-settings-runtime-test' }).content,
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } },
).outputText

const deferred = () => {
  let resolve
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
}

const fixtureOutfit = (projectId = 1, overrides = {}) => ({
  id: projectId * 10,
  project_id: projectId,
  character_id: projectId * 100,
  key: 'hero-outfit',
  version: 1,
  name: '旅行装',
  status: 'approved',
  garment_components: ['外套', '衬衫'],
  layer_order: ['衬衫', '外套'],
  colors: ['蓝'],
  materials: ['棉'],
  patterns: ['条纹'],
  accessories: ['手表'],
  trigger_tokens: ['travel'],
  negative_constraints: '不要改色',
  ...overrides,
})

const fixtureScene = (projectId = 1, overrides = {}) => ({
  id: projectId * 200 + 1,
  project_id: projectId,
  name: `港口 ${projectId}`,
  location_type: '室外',
  environment_details: '海风吹拂的石阶码头',
  color_palette: '冷灰蓝',
  landmarks: ['灯塔', '防波堤'],
  spatial_relations: { path: ['港口', '灯塔'] },
  camera_presets: [{ lens: 35 }],
  negative_constraints: '不要出现现代高楼',
  status: 'approved',
  ...overrides,
})

const fixtureProp = (projectId = 1, overrides = {}) => ({
  id: projectId * 300 + 1,
  project_id: projectId,
  name: `怀表 ${projectId}`,
  description: '黄铜盖面带刻纹',
  negative_constraints: '不要塑料质感',
  status: 'approved',
  ...overrides,
})

// 执行真实 setup/watch；所有接口均使用内存 fixture，不请求真实后端或模型服务。
const harness = (options = {}) => {
  const route = vue.reactive({
    path: '/visual-settings',
    query: options.query ? { ...options.query } : { project_id: '1', script_id: '11' },
  })
  const selectedProjectId = vue.ref(options.projectId ?? 1)
  const loadingProjects = vue.ref(false)
  const lastScriptByProject = new Map(options.lastScriptByProject ?? [])
  const lifecycle = {}
  const activities = new Map()
  const replacements = []
  const notifications = []
  const confirmations = []
  let confirmation = async () => {}

  const saved = {
    outfits: [],
    outfitStatuses: [],
    outfitDeletes: [],
    bindings: [],
    visualTypes: [],
    scenesCreated: [],
    scenesUpdated: [],
    sceneStatuses: [],
    sceneDeletes: [],
    propsCreated: [],
    propsUpdated: [],
    propStatuses: [],
    propDeletes: [],
  }

  const characters = [
    { id: 100, project_id: 1, name: '角色 100', appearance: '短发', visual_type: 'stylized_human', status: 'active' },
    { id: 101, project_id: 1, name: '归档角色', appearance: '帽子', visual_type: 'stylized_human', status: 'archived' },
    { id: 200, project_id: 2, name: '角色 200', appearance: '长发', visual_type: 'realistic_human', status: 'active' },
  ]
  const scripts = [
    { id: 11, project_id: 1, title: '第一话', total_pages: 4, plan_status: 'confirmed' },
    { id: 12, project_id: 1, title: '第二话', total_pages: 6, plan_status: 'confirmed' },
    { id: 21, project_id: 2, title: '乙项目第一话', total_pages: 2, plan_status: 'confirmed' },
  ]
  const sectionCharactersByScript = new Map([
    [11, [{ id: 1100, section_id: 1, section_no: 1, character_id: 100, name: '角色 100', current_clothing: '旅行装', outfit_variant_id: 10 }]],
    [12, [{ id: 1200, section_id: 2, section_no: 1, character_id: 100, name: '角色 100', current_clothing: '未指定', outfit_variant_id: null }]],
    [21, [{ id: 2100, section_id: 3, section_no: 1, character_id: 200, name: '角色 200', current_clothing: '制服', outfit_variant_id: 20 }]],
  ])
  const outfits = [fixtureOutfit(1), fixtureOutfit(2)]
  const scenes = [fixtureScene(1), fixtureScene(2)]
  const propsList = [fixtureProp(1), fixtureProp(2)]
  let nextOutfitId = 15
  let nextSceneId = 250
  let nextPropId = 350
  let pendingCharactersLoad = null

  const srcLoader = createSrcLoader({})
  const errorsMod = srcLoader.load('api/errors.ts')
  const visualSettingsUiMod = srcLoader.load('components/visualSettings/visualSettingsUi.ts')
  const referenceLibraryMod = srcLoader.load('components/referenceLibrary/referenceLibrary.ts')
  const workspaceActivityMod = srcLoader.load('utils/workspaceActivity.ts')
  const useUnsavedGuardMod = createSrcLoader({
    'element-plus': {
      ElMessageBox: {
        confirm: async (...args) => {
          confirmations.push(args)
          await confirmation()
        },
      },
    },
    'vue-router': { onBeforeRouteLeave: () => {} },
  }).load('composables/useUnsavedGuard.ts')

  const sceneUsageMap = new Map()
  const propUsageMap = new Map()
  const outfitUsageMap = new Map()

  const visualApi = {
    listOutfits: async (projectId) => outfits.filter((o) => o.project_id === projectId).map((o) => ({ ...o })),
    createOutfit: async (projectId, payload) => {
      saved.outfits.push({ projectId, payload })
      const created = {
        ...payload,
        id: nextOutfitId++,
        project_id: projectId,
        version: 2,
        status: payload.apply_to ? 'approved' : 'draft',
      }
      outfits.push(created)
      if (payload.apply_to) {
        const list = sectionCharactersByScript.get(payload.apply_to.script_id) ?? []
        const target = list.find((sc) => sc.id === payload.apply_to.section_character_id)
        if (target) target.outfit_variant_id = created.id
      }
      return created
    },
    setOutfitStatus: async (outfitId, status) => {
      saved.outfitStatuses.push({ outfitId, status })
      const found = outfits.find((o) => o.id === outfitId)
      if (found) found.status = status
      return { ...found }
    },
    getOutfitUsage: async (outfitId) =>
      outfitUsageMap.get(outfitId) ?? { id: outfitId, status: 'approved', binding_count: 0, bindings: [] },
    deleteOutfitDraft: async (outfitId) => {
      saved.outfitDeletes.push(outfitId)
      const idx = outfits.findIndex((o) => o.id === outfitId)
      if (idx >= 0) outfits.splice(idx, 1)
    },
    assignOutfitVariant: async (sectionCharacterId, outfitId) => {
      saved.bindings.push({ sectionCharacterId, outfitId })
      for (const list of sectionCharactersByScript.values()) {
        const found = list.find((sc) => sc.id === sectionCharacterId)
        if (found) found.outfit_variant_id = outfitId
      }
      return { id: sectionCharacterId, outfit_variant_id: outfitId }
    },
    updateCharacterVisualType: async (characterId, visualType) => {
      saved.visualTypes.push({ characterId, visualType })
      const found = characters.find((c) => c.id === characterId)
      if (found) found.visual_type = visualType
      return { ...found }
    },
    listProjectScenes: async (projectId) => scenes.filter((s) => s.project_id === projectId).map((s) => ({ ...s })),
    createProjectScene: async (projectId, payload) => {
      saved.scenesCreated.push({ projectId, payload })
      const created = { ...payload, id: nextSceneId++, project_id: projectId, status: 'draft' }
      scenes.push(created)
      return created
    },
    updateProjectScene: async (sceneId, payload) => {
      saved.scenesUpdated.push({ sceneId, payload })
      const found = scenes.find((s) => s.id === sceneId)
      if (found) Object.assign(found, payload)
      return { ...found }
    },
    setProjectSceneStatus: async (sceneId, status) => {
      saved.sceneStatuses.push({ sceneId, status })
      const found = scenes.find((s) => s.id === sceneId)
      if (found) found.status = status
      return { ...found }
    },
    getSceneUsage: async (sceneId) =>
      sceneUsageMap.get(sceneId) ?? { id: sceneId, binding_count: 0, asset_count: 0, scripts: [] },
    deleteProjectScene: async (sceneId) => {
      saved.sceneDeletes.push(sceneId)
      const idx = scenes.findIndex((s) => s.id === sceneId)
      if (idx >= 0) scenes.splice(idx, 1)
    },
    listProjectProps: async (projectId) => propsList.filter((p) => p.project_id === projectId).map((p) => ({ ...p })),
    createProjectProp: async (projectId, payload) => {
      saved.propsCreated.push({ projectId, payload })
      const created = { ...payload, id: nextPropId++, project_id: projectId, status: 'draft' }
      propsList.push(created)
      return created
    },
    updateProjectProp: async (propId, payload) => {
      saved.propsUpdated.push({ propId, payload })
      const found = propsList.find((p) => p.id === propId)
      if (found) Object.assign(found, payload)
      return { ...found }
    },
    setProjectPropStatus: async (propId, status) => {
      saved.propStatuses.push({ propId, status })
      const found = propsList.find((p) => p.id === propId)
      if (found) found.status = status
      return { ...found }
    },
    getPropUsage: async (propId) =>
      propUsageMap.get(propId) ?? { id: propId, asset_count: 0, task_count: 0 },
    deleteProjectProp: async (propId) => {
      saved.propDeletes.push(propId)
      const idx = propsList.findIndex((p) => p.id === propId)
      if (idx >= 0) propsList.splice(idx, 1)
    },
    listVisualAssets: async () => [],
  }

  const router = {
    replace: async (next) => { replacements.push(next); route.query = { ...next.query } },
    push: async (next) => { route.path = next.path; route.query = { ...next.query } },
  }

  const stubs = {
    vue: {
      ...vue,
      onMounted: (fn) => { lifecycle.mounted = fn },
      onBeforeUnmount: (fn) => { lifecycle.unmounted = fn },
    },
    pinia: { storeToRefs: (store) => store },
    'vue-router': { useRoute: () => route, useRouter: () => router },
    '@element-plus/icons-vue': {},
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (key) => key }) },
    'element-plus': {
      ElMessage: {
        error: (msg) => notifications.push({ type: 'error', msg }),
        warning: (msg) => notifications.push({ type: 'warning', msg }),
        success: (msg) => notifications.push({ type: 'success', msg }),
        info: (msg) => notifications.push({ type: 'info', msg }),
      },
      ElMessageBox: {
        confirm: async (...args) => {
          confirmations.push(args)
          await confirmation()
        },
      },
    },
    '@/api/errors': errorsMod,
    '@/api/imageGeneration': { listImageGenerationTools: async () => [] },
    '@/api/http': createSrcLoader().load('@/api/http'),
    '@/api/outline': {
      listProjectCharacters: async (projectId) => {
        if (pendingCharactersLoad?.projectId === projectId) return pendingCharactersLoad.promise
        return characters.filter((c) => c.project_id === projectId).map((c) => ({ ...c }))
      },
    },
    '@/api/scripts': {
      listProjectScripts: async (projectId) => scripts.filter((s) => s.project_id === projectId).map((s) => ({ ...s })),
      listScriptCharacters: async (scriptId) => (sectionCharactersByScript.get(scriptId) ?? []).map((sc) => ({ ...sc })),
      listScriptSections: async () => [],
    },
    '@/api/drawings': {
      updateAppearance: async () => ({}),
    },
    '@/api/visualSettings': visualApi,
    '@/components/layout/ProjectManagerDialog.vue': {},
    '@/components/referenceLibrary/ReferenceLibrary.vue': {},
    '@/components/referenceLibrary/referenceLibrary': referenceLibraryMod,
    '@/components/visualSettings/ProjectSceneDialog.vue': {},
    '@/components/visualSettings/visualSettingsUi': visualSettingsUiMod,
    '@/components/workspace/DrawingVersionSelector.vue': {},
    '@/components/workspace/EmptyGuidance.vue': {},
    '@/components/workspace/StageStatusStrip.vue': {},
    '@/components/workspace/VisualSettingDetails.vue': {},
    '@/components/workspace/WorkspaceContextBar.vue': {},
    '@/composables/useUnsavedGuard': useUnsavedGuardMod,
    '@/stores/projectContext': {
      useProjectContextStore: () => ({
        selectedProjectId,
        loadingProjects,
        refreshProjects: async () => {},
        getLastScriptId: (projectId) => lastScriptByProject.get(projectId) ?? null,
        setLastScriptId: (projectId, scriptId) => {
          if (projectId != null && scriptId != null) lastScriptByProject.set(projectId, scriptId)
        },
      }),
    },
    '@/stores/activityCenter': {
      useActivityCenterStore: () => ({ upsertActivity: (activity) => activities.set(activity.id, activity) }),
    },
    '@/utils/workspaceActivity': workspaceActivityMod,
    '@/utils/imageUrl': createSrcLoader().load('@/utils/imageUrl'),
  }

  const runtime = new Module(sourcePath, module)
  runtime.filename = sourcePath
  runtime.paths = module.paths
  runtime.require = (id) => (Object.hasOwn(stubs, id) ? stubs[id] : require(id))
  runtime._compile(compiled, sourcePath)
  const scope = vue.effectScope()
  const state = scope.run(() => runtime.exports.default.setup({}, { expose() {} }))
  const flush = async () => {
    for (let i = 0; i < 8; i++) {
      await vue.nextTick()
      await new Promise(setImmediate)
    }
  }

  return {
    state,
    route,
    selectedProjectId,
    lastScriptByProject,
    characters,
    scripts,
    sectionCharactersByScript,
    outfits,
    scenes,
    propsList,
    activities,
    replacements,
    notifications,
    confirmations,
    saved,
    lifecycle,
    visualApi,
    errorsMod,
    sceneUsageMap,
    propUsageMap,
    outfitUsageMap,
    flush,
    setConfirmation(fn) { confirmation = fn },
    holdCharacters(projectId) {
      pendingCharactersLoad = { projectId, ...deferred() }
      return pendingCharactersLoad
    },
    close() {
      lifecycle.unmounted?.()
      scope.stop()
    },
  }
}

test('空项目与剧本切换正确维护 nextWorkspaceTo、记忆剧本及归档角色过滤', async () => {
  const h = harness({ query: { project_id: '1' }, lastScriptByProject: [[1, 12]] })
  try {
    await h.lifecycle.mounted()
    await h.flush()
    // 路由无 script_id 时优先回填 projectContext 记忆剧本 12
    assert.equal(h.state.selectedScriptId.value, 12)
    assert.deepEqual(h.state.activeCharacters.value.map((c) => c.id), [100])
    assert.deepEqual(h.state.nextWorkspaceTo.value, {
      path: '/image-specs',
      query: { project_id: '1', script_id: '12' },
    })

    await h.state.handleSelectScript(11)
    assert.equal(h.lastScriptByProject.get(1), 11)
    assert.equal(h.route.query.script_id, '11')
    assert.equal(h.state.sectionCharacters.value[0].id, 1100)

    await h.state.handleSelectScript(null)
    assert.equal(h.route.query.script_id, undefined)
    assert.equal(h.state.sectionCharacters.value.length, 0)
    assert.equal(h.state.nextWorkspaceTo.value, null)

    h.selectedProjectId.value = null
    await h.flush()
    assert.equal(h.state.characters.value.length, 0)
    assert.equal(h.state.scenes.value.length, 0)
    assert.equal(h.state.propsList.value.length, 0)
    assert.equal(h.state.outfits.value.length, 0)
  } finally {
    h.close()
  }
})

test('过期项目加载不得覆盖新项目，跨项目参考图活动保持强外键与原项目归属', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()

    const held = h.holdCharacters(1)
    const staleLoad = h.state.loadProjectData()
    h.selectedProjectId.value = 2
    await h.flush()
    held.resolve([{ id: 999, project_id: 1, name: '旧项目角色', appearance: '', visual_type: 'stylized_human', status: 'active' }])
    await staleLoad
    await h.flush()
    assert.deepEqual(h.state.characters.value.map((c) => c.id), [200])

    h.state.handleReferenceTask(
      {
        id: 101,
        project_id: 1,
        entity_type: 'character',
        character_id: 100,
        scene_id: null,
        prop_id: null,
        subject_name: '角色 100',
        status: 'succeeded',
        progress: { total: 4, completed: 4 },
        updated_at: '2026-10-01T00:00:00Z',
      },
      11,
    )
    const activity = h.activities.get('reference-image-101')
    assert.ok(activity)
    assert.equal(activity.projectId, 1)
    assert.equal(activity.scriptId, 11)
    assert.equal(activity.characterId, 100)
    assert.equal(activity.sceneId, undefined)
    assert.equal(activity.propId, undefined)
    assert.match(activity.route, /project_id=1&script_id=11&tab=references&reference_task_id=101/)
    assert.equal(h.state.characters.value[0].id, 200)
  } finally {
    h.close()
  }
})

test('角色视觉类型与服装复制、新建绑定(apply_to)、草稿审批自动绑定、归档与删除完整流转', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()

    // 切换角色视觉类型
    await h.state.handleVisualTypeChange(100, 'realistic_human')
    assert.deepEqual(h.saved.visualTypes, [{ characterId: 100, visualType: 'realistic_human' }])
    assert.equal(h.state.characters.value.find((c) => c.id === 100).visual_type, 'realistic_human')

    // 复制已有服装为草稿（不带 apply_to）
    const original = fixtureOutfit(1)
    h.state.openCreateOutfit(100, null, original)
    h.state.outfitForm.name = '旅行装调整版'
    await h.state.submitOutfit()
    await h.flush()
    const createdPayload = h.saved.outfits[0].payload
    assert.equal(createdPayload.character_id, 100)
    assert.deepEqual(createdPayload.garment_components, original.garment_components)
    assert.deepEqual(createdPayload.colors, original.colors)
    assert.equal(createdPayload.apply_to, undefined)
    assert.equal(h.state.draftOutfits.value.length, 1)

    // 切换到剧本 12（唯一未绑定的 sectionCharacter 1200），审批草稿应自动绑定
    await h.state.handleSelectScript(12)
    await h.state.handleApproveOutfit(15)
    await h.flush()
    assert.deepEqual(h.saved.outfitStatuses, [{ outfitId: 15, status: 'approved' }])
    assert.deepEqual(h.saved.bindings, [{ sectionCharacterId: 1200, outfitId: 15 }])

    // 新建并直接绑定到分段角色（携带 apply_to）
    await h.state.handleSelectScript(11)
    h.state.openCreateOutfit(100, {
      section_character_id: 1100,
      script_id: 11,
      expected_outfit_variant_id: 10,
    })
    h.state.outfitForm.name = '雨夜风衣'
    await h.state.submitOutfit()
    await h.flush()
    assert.deepEqual(h.saved.outfits[1].payload.apply_to, {
      section_character_id: 1100,
      script_id: 11,
      expected_outfit_variant_id: 10,
    })
    assert.equal(h.state.sectionCharacters.value[0].outfit_variant_id, 16)

    // 手动解绑与归档
    await h.state.handleAssignOutfit(1100, null)
    assert.equal(h.state.sectionCharacters.value[0].outfit_variant_id, null)
    await h.state.handleArchiveOutfit(10)
    assert.equal(h.state.outfits.value.find((o) => o.id === 10).status, 'archived')

    // 取消删除不提交，确认删除提交 deleteOutfitDraft
    const draft = fixtureOutfit(1, { id: 19, status: 'draft', name: '临时草稿' })
    h.outfits.push(draft)
    await h.state.loadProjectData()
    h.setConfirmation(async () => { throw new Error('cancel') })
    await h.state.handleDeleteOutfit(draft)
    assert.equal(h.saved.outfitDeletes.length, 0)

    h.setConfirmation(async () => {})
    await h.state.handleDeleteOutfit(draft)
    assert.deepEqual(h.saved.outfitDeletes, [19])

    // 保存失败保留弹窗与输入
    h.state.openCreateOutfit(100)
    h.state.outfitForm.name = '保留输入'
    h.visualApi.createOutfit = async () => { throw new Error('save failed') }
    await h.state.submitOutfit()
    assert.equal(h.state.outfitDialogVisible.value, true)
    assert.equal(h.state.outfitForm.name, '保留输入')
  } finally {
    h.close()
  }
})

test('固定场景 ProjectScene 创建、编辑、归档使用量确认、引用删除引导归档与恢复启用', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()

    // 创建场景（经统一 ProjectSceneDialog 提交 payload）
    h.state.openSceneDialog()
    assert.equal(h.state.sceneDialogVisible.value, true)
    assert.equal(h.state.editingScene.value, null)
    await h.state.submitScene({
      name: '废弃车站',
      location_type: '室外',
      environment_details: '生锈站牌与月台',
      color_palette: '冷灰',
      landmarks: ['月台', '铁轨'],
      spatial_relations: { platform: 'north' },
      camera_presets: [{ lens: 50 }],
    })
    await h.flush()
    assert.equal(h.saved.scenesCreated.length, 1)
    assert.deepEqual(h.saved.scenesCreated[0].payload.landmarks, ['月台', '铁轨'])
    assert.deepEqual(h.saved.scenesCreated[0].payload.spatial_relations, { platform: 'north' })
    assert.deepEqual(h.saved.scenesCreated[0].payload.camera_presets, [{ lens: 50 }])

    // 编辑已有场景
    const existing = h.state.scenes.value.find((s) => s.id === 201)
    h.state.openSceneDialog(existing)
    assert.equal(h.state.editingScene.value.id, 201)
    await h.state.submitScene({
      name: '港口码头（修订）',
      location_type: existing.location_type,
      environment_details: existing.environment_details,
      color_palette: existing.color_palette,
      landmarks: existing.landmarks,
      spatial_relations: existing.spatial_relations,
      camera_presets: existing.camera_presets,
    })
    assert.equal(h.saved.scenesUpdated.length, 1)
    assert.equal(h.saved.scenesUpdated[0].sceneId, 201)

    // 归档前查 usage 并二次确认；显示已归档开关控制可见性，支持恢复启用
    h.sceneUsageMap.set(201, {
      id: 201,
      binding_count: 2,
      asset_count: 1,
      scripts: [{ id: 11, title: '第一话', section_nos: [1, 2] }],
    })
    h.setConfirmation(async () => { throw new Error('cancel') })
    await h.state.handleSceneStatus(existing, 'archived')
    assert.equal(h.saved.sceneStatuses.length, 0)

    h.setConfirmation(async () => {})
    await h.state.handleSceneStatus(existing, 'archived')
    assert.deepEqual(h.saved.sceneStatuses, [{ sceneId: 201, status: 'archived' }])
    assert.equal(h.state.visibleScenes.value.some((s) => s.id === 201), false)
    h.state.showArchivedScenes.value = true
    assert.equal(h.state.visibleScenes.value.some((s) => s.id === 201), true)

    // 恢复启用
    await h.state.handleSceneStatus(h.state.scenes.value.find((s) => s.id === 201), 'approved')
    assert.equal(h.state.scenes.value.find((s) => s.id === 201).status, 'approved')

    // 被剧本引用时删除引导改为归档，不调用 deleteProjectScene
    h.setConfirmation(async () => {})
    await h.state.handleDeleteScene(h.state.scenes.value.find((s) => s.id === 201))
    assert.equal(h.saved.sceneDeletes.length, 0)
    assert.equal(h.saved.sceneStatuses.at(-1).status, 'archived')

    // 无引用时取消删除不提交，确认删除提交 deleteProjectScene
    h.sceneUsageMap.set(201, { id: 201, binding_count: 0, asset_count: 0, scripts: [] })
    h.setConfirmation(async () => { throw new Error('cancel') })
    await h.state.handleDeleteScene(existing)
    assert.equal(h.saved.sceneDeletes.length, 0)

    h.setConfirmation(async () => {})
    await h.state.handleDeleteScene(existing)
    assert.deepEqual(h.saved.sceneDeletes, [201])
  } finally {
    h.close()
  }
})

test('造型批量确认、归档用量确认与恢复、409 绑定冲突保留输入并可一键仅存草稿、道具 409 引导归档', async () => {
  const h = harness()
  try {
    h.outfits.push(
      fixtureOutfit(1, { id: 41, status: 'draft', name: '草稿一' }),
      fixtureOutfit(1, { id: 42, status: 'draft', name: '草稿二' }),
    )
    await h.lifecycle.mounted()
    await h.flush()

    // 阶段状态条正确反映待确认造型草稿
    assert.equal(h.state.stageStatusItems.value.find((i) => i.key === 'outfits').status, 'pending')

    // 一键全部确认可用
    await h.state.handleApproveAllDraftOutfits()
    await h.flush()
    assert.equal(h.state.draftOutfits.value.length, 0)
    assert.ok(h.saved.outfitStatuses.some((s) => s.outfitId === 41 && s.status === 'approved'))
    assert.ok(h.saved.outfitStatuses.some((s) => s.outfitId === 42 && s.status === 'approved'))

    // 归档服装前检查 usage 并支持恢复启用与显示已归档开关
    h.outfitUsageMap.set(41, {
      id: 41,
      status: 'approved',
      binding_count: 1,
      bindings: [{ id: 1100, script_id: 11, section_no: 1, character_id: 100 }],
    })
    const beforeConfirms = h.confirmations.length
    await h.state.handleArchiveOutfit(41)
    assert.equal(h.confirmations.length, beforeConfirms + 1)
    assert.equal(h.state.outfitsByCharacterId.value.get(100).some((o) => o.id === 41), false)
    h.state.showArchivedOutfits.value = true
    assert.equal(h.state.outfitsByCharacterId.value.get(100).some((o) => o.id === 41), true)
    await h.state.handleRestoreOutfit(h.state.outfits.value.find((o) => o.id === 41))
    assert.equal(h.state.outfits.value.find((o) => o.id === 41).status, 'approved')

    // 绑定目标冲突 (409) 保持弹窗打开并保留输入，提供一键仅存草稿兜底
    h.state.openCreateOutfit(100, {
      section_character_id: 1100,
      script_id: 11,
      expected_outfit_variant_id: 10,
    })
    assert.equal(h.state.outfitApplyContextLabel.value, 'workbench.section · 角色 100')
    h.state.outfitForm.name = '冲突兜底风衣'
    const originalCreate = h.visualApi.createOutfit
    h.visualApi.createOutfit = async (_pid, payload) => {
      if (payload.apply_to) {
        throw new h.errorsMod.ApiError('binding changed', {
          status: 409,
          code: 'visual.configuration_binding_changed',
        })
      }
      return originalCreate(_pid, payload)
    }
    await h.state.submitOutfit('apply')
    assert.equal(h.state.outfitDialogVisible.value, true)
    assert.equal(h.state.outfitForm.name, '冲突兜底风衣')
    assert.ok(h.state.outfitApplyConflict.value)

    // 一键仅存草稿兜底成功提交且不带 apply_to
    await h.state.submitOutfit('draft')
    assert.equal(h.state.outfitDialogVisible.value, false)
    assert.equal(h.saved.outfits.at(-1).payload.apply_to, undefined)
    assert.equal(h.saved.outfits.at(-1).payload.name, '冲突兜底风衣')

    // 道具存在引用时删除引导归档，且删除遇到 409 visual.prop_in_use 也引导归档
    const prop = h.state.propsList.value.find((p) => p.id === 301)
    h.propUsageMap.set(301, { id: 301, asset_count: 2, task_count: 1 })
    await h.state.handleDeleteProp(prop)
    assert.equal(h.saved.propDeletes.length, 0)
    assert.equal(h.saved.propStatuses.at(-1).status, 'archived')

    // 后端直接返回 409 visual.prop_in_use 时也自动引导归档
    h.propUsageMap.set(301, { id: 301, asset_count: 0, task_count: 0 })
    h.visualApi.deleteProjectProp = async () => {
      throw new h.errorsMod.ApiError('in use', { status: 409, code: 'visual.prop_in_use' })
    }
    await h.state.handlePropStatus(h.state.propsList.value.find((p) => p.id === 301), 'approved')
    await h.state.handleDeleteProp(h.state.propsList.value.find((p) => p.id === 301))
    assert.equal(h.state.propsList.value.find((p) => p.id === 301).status, 'archived')
  } finally {
    h.close()
  }
})

test('固定物品 ProjectProp CRUD、详情抽屉及强外键跳转参考图库', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted()
    await h.flush()

    // 创建与编辑固定物品
    h.state.openPropDialog()
    h.state.propForm.name = '旧钥匙'
    h.state.propForm.description = '生锈铁钥匙'
    await h.state.submitProp()
    assert.equal(h.saved.propsCreated.length, 1)
    assert.equal(h.saved.propsCreated[0].payload.name, '旧钥匙')

    const existing = h.state.propsList.value.find((p) => p.id === 301)
    h.state.openPropDialog(existing)
    h.state.propForm.description = '精细刻纹怀表'
    await h.state.submitProp()
    assert.equal(h.saved.propsUpdated.length, 1)
    assert.equal(h.saved.propsUpdated[0].propId, 301)

    await h.state.handlePropStatus(existing, 'approved')
    assert.deepEqual(h.saved.propStatuses, [{ propId: 301, status: 'approved' }])

    await h.state.handleDeleteProp(existing)
    assert.deepEqual(h.saved.propDeletes, [301])

    // 详情抽屉
    h.state.openDetailDrawer('scene', h.scenes[0].name, h.scenes[0])
    assert.equal(h.state.detailDrawerVisible.value, true)
    assert.equal(h.state.detailTarget.value.kind, 'scene')

    // 强外键跳转参考图库（角色 / 场景 / 物品）
    h.state.openOwnerInReferences('character', 100)
    assert.equal(h.state.activeTab.value, 'references')
    assert.equal(h.route.query.reference_category, 'character')
    assert.equal(h.route.query.character_id, '100')
    assert.equal(h.route.query.scene_id, undefined)
    assert.equal(h.route.query.prop_id, undefined)

    h.state.openOwnerInReferences('scene', 201)
    assert.equal(h.route.query.reference_category, 'scene')
    assert.equal(h.route.query.scene_id, '201')
    assert.equal(h.route.query.character_id, undefined)

    h.state.openOwnerInReferences('prop', 301)
    assert.equal(h.route.query.reference_category, 'prop')
    assert.equal(h.route.query.prop_id, '301')
    assert.equal(h.route.query.scene_id, undefined)

    // 路由 tab 变化同步 activeTab
    h.route.query = { ...h.route.query, tab: 'settings' }
    await h.flush()
    assert.equal(h.state.activeTab.value, 'settings')
  } finally {
    h.close()
  }
})

test('项目固定场景与项目固定道具支持批量确认可用', async () => {
  const h = harness()
  try {
    h.scenes.push(
      { ...h.scenes[0], id: 202, scene_key: 'scene_202', name: '草稿场景一', status: 'draft' },
      { ...h.scenes[0], id: 203, scene_key: 'scene_203', name: '草稿场景二', status: 'draft' },
    )
    h.propsList.push(
      { ...h.propsList[0], id: 302, prop_key: 'prop_302', name: '草稿道具一', status: 'draft' },
      { ...h.propsList[0], id: 303, prop_key: 'prop_303', name: '草稿道具二', status: 'draft' },
    )
    await h.lifecycle.mounted()
    await h.flush()

    assert.equal(h.state.draftScenes.value.length, 2)
    assert.equal(h.state.draftProps.value.length, 2)
    assert.equal(h.state.stageStatusItems.value.find((i) => i.key === 'scenes').status, 'pending')
    assert.equal(h.state.stageStatusItems.value.find((i) => i.key === 'props').status, 'pending')

    await h.state.handleApproveAllDraftScenes()
    await h.flush()
    assert.equal(h.state.draftScenes.value.length, 0)
    assert.ok(h.saved.sceneStatuses.some((s) => s.sceneId === 202 && s.status === 'approved'))
    assert.ok(h.saved.sceneStatuses.some((s) => s.sceneId === 203 && s.status === 'approved'))
    assert.equal(h.state.stageStatusItems.value.find((i) => i.key === 'scenes').status, 'ready')

    await h.state.handleApproveAllDraftProps()
    await h.flush()
    assert.equal(h.state.draftProps.value.length, 0)
    assert.ok(h.saved.propStatuses.some((s) => s.propId === 302 && s.status === 'approved'))
    assert.ok(h.saved.propStatuses.some((s) => s.propId === 303 && s.status === 'approved'))
    assert.equal(h.state.stageStatusItems.value.find((i) => i.key === 'props').status, 'ready')
  } finally {
    h.close()
  }
})
