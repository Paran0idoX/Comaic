const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const Module = require('node:module')
const test = require('node:test')
const vue = require('vue')
const { parse, compileScript } = require('@vue/compiler-sfc')
const ts = require('typescript')
const { createSrcLoader, createFakeEventSource } = require('./helpers/ts-runtime.cjs')

const sourcePath = path.resolve(__dirname, '../src/views/VisualSettingsWorkspaceView.vue')
const { descriptor } = parse(fs.readFileSync(sourcePath, 'utf8'))
const compiled = ts.transpileModule(compileScript(descriptor, { id: 'visual-settings-runtime-test' }).content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText
const deferred = () => {
  let resolve
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
}
const fixtureOutfit = (projectId = 1) => ({
  id: projectId * 10, project_id: projectId, outline_character_id: projectId * 100,
  key: 'hero-outfit', version: 1, name: '旅行装', status: 'approved',
  garment_components: [{ garment: '外套', details: ['口袋', '袖口'] }],
  layer_order: ['衬衣', '外套'], colors: ['蓝'], materials: ['棉'], patterns: ['条纹'],
  accessories: ['手表'], trigger_tokens: ['travel'], negative_constraints: '不要改色',
})

// 执行真实 setup/watch；所有接口均使用内存 fixture，不请求模型、图片服务或真实数据库。
const harness = (query = { project_id: '1', script_task_id: '11' }) => {
  const { FakeEventSource, instances: eventSources } = createFakeEventSource()
  const originalEventSource = global.EventSource
  global.EventSource = FakeEventSource
  const route = vue.reactive({ path: '/visual-settings', query })
  const selectedProjectId = vue.ref(1)
  const lifecycle = {}
  const activities = new Map()
  const saved = { outfits: [], scenes: [], assets: [], bindings: [], removals: [], statuses: [] }
  const confirmations = []
  let confirmation = async () => {}
  const warnings = []
  const appliedOutfits = new Map()
  const appliedScenes = new Map()
  const tasks = [11, 12, 21].map((id) => ({ id, project_id: id < 20 ? 1 : 2, outline_version_id: id * 10, status: 'succeeded', total_pages: 2 }))
  const outlineCharacter = (id) => ({ id, name: `角色 ${id}`, character_key: `character-${id}`, visual_type: 'stylized_human' })
  const characterIds = { 11: 100, 12: 120, 21: 200 }
  const character = (taskId) => ({ id: taskId * 100, outline_character_id: characterIds[taskId], name: `角色 ${characterIds[taskId]}`, character_key: `character-${characterIds[taskId]}`, section_no: 1, outfit_variant_id: appliedOutfits.get(taskId * 100) ?? (taskId < 20 ? 10 : 20) })
  const referenceTask = (characterId, id, status) => ({
    id, project_id: characterId < 200 ? 1 : 2, outline_character_id: characterId,
    character_name: `角色 ${characterId}`, candidate_count: 2, progress: { total: 6, completed: status === 'succeeded' ? 6 : 0 },
    status, updated_at: '2026-10-01T00:00:00Z', candidates: [],
  })
  const referenceLists = new Map([100, 120, 200].map((id) => [id, [referenceTask(id, id + 3, 'succeeded'), referenceTask(id, id + 2, 'failed'), referenceTask(id, id + 1, 'running')]]))
  const makeJob = (task) => ({
    id: 5000 + task.id,
    kind: 'reference_generation',
    lane: 'render',
    project_id: task.project_id,
    target_type: 'reference_generation_task',
    target_id: task.id,
    status: task.status === 'pending' ? 'queued' : task.status,
    cancel_requested: false,
    error_code: null,
    error_params: {},
    attempt: task.status === 'running' ? 1 : 0,
    started_at: null,
    finished_at: null,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: task.updated_at,
  })
  const jobList = [...referenceLists.values()].flat().filter((item) => item.status === 'running').map(makeJob)
  const jobsApi = {
    isActiveJobStatus: (status) => status === 'queued' || status === 'running',
    isTerminalJobStatus: (status) => status === 'succeeded' || status === 'failed' || status === 'suspended',
    jobEventsUrl: (jobId, lastSeq) => lastSeq > 0 ? `/api/jobs/${jobId}/events?last_event_id=${lastSeq}` : `/api/jobs/${jobId}/events`,
    listJobs: async (params = {}) => jobList.filter((item) =>
      (params.projectId == null || item.project_id === params.projectId) &&
      (!params.targetType || item.target_type === params.targetType) &&
      (params.targetId == null || item.target_id === params.targetId) &&
      (params.active === undefined || (params.active ? ['queued', 'running'].includes(item.status) : !['queued', 'running'].includes(item.status)))),
    getJob: async (jobId) => jobList.find((item) => item.id === jobId) ?? makeJob(referenceTask(100, jobId - 5000, 'running')),
    suspendJob: async (jobId) => ({ ...jobList.find((item) => item.id === jobId), id: jobId, status: 'suspended', cancel_requested: true }),
  }
  let jobsSingleton = null
  const srcLoader = createSrcLoader({
    '@/api/jobs': jobsApi,
    pinia: {
      defineStore: (_name, setup) => () => {
        if (!jobsSingleton) jobsSingleton = setup()
        return jobsSingleton
      },
    },
  })
  const jobsStoreMod = srcLoader.load('stores/jobs.ts')
  const useJobMod = srcLoader.load('composables/useJob.ts')
  const refRunMod = srcLoader.load('runs/referenceGeneration.ts')
  const workspaceActivityMod = srcLoader.load('utils/workspaceActivity.ts')
  const jobsStore = jobsStoreMod.useJobsStore()
  const outfits = [fixtureOutfit(1), fixtureOutfit(2)]
  let pendingCharacters = null
  const scene = { id: 1100, project_id: 1, script_scene_id: 110, version: 1, landmarks: ['灯塔'], spatial_relations: { path: ['港口', '灯塔'] }, camera_presets: [{ lens: 35 }], object_states: {}, color_palette: ['灰'], lighting_state: {}, status: 'approved' }
  const sceneVersions = [scene]
  const visualApi = {
    listOutfits: async (projectId) => outfits.filter((item) => item.project_id === projectId),
    listSceneVersions: async (projectId) => sceneVersions.filter((item) => item.project_id === projectId),
    listVisualAssets: async () => [],
    createOutfit: async (projectId, payload) => { saved.outfits.push({ projectId, payload }); const result = { ...payload, id: 15, project_id: projectId, version: 2, status: payload.apply_to ? 'approved' : 'draft' }; if (payload.apply_to) appliedOutfits.set(payload.apply_to.script_character_id, result.id); outfits.push(result); return result },
    createSceneVersion: async (projectId, payload) => { saved.scenes.push({ projectId, payload }); if (payload.apply_to) appliedScenes.set(payload.script_scene_id, 1101); return { ...payload, id: 1101, project_id: projectId, version: 2, status: payload.apply_to ? 'approved' : 'draft' } },
    uploadVisualAsset: async (projectId, form) => { saved.assets.push({ projectId, form }); return { id: 80, project_id: projectId } },
    setConfigurationStatus: async (kind, id, status) => { saved.statuses.push({ kind, id, status }); if (kind === 'outfit') outfits.find((item) => item.id === id).status = status; if (kind === 'scene') sceneVersions.find((item) => item.id === id).status = status; return { id, status } },
    getConfigurationUsage: async (kind, id) => ({ id, binding_count: 2, bindings: [{ id: 1100, name: '角色 100' }, { id: 1200, name: '角色 120' }] }),
    deleteConfigurationDraft: async (kind, id) => { saved.removals.push({ kind, id }); const index = outfits.findIndex(item => item.id === id); if (index !== -1) outfits.splice(index, 1); return { id } },
    assignOutfitVariant: async (characterId, versionId) => { saved.bindings.push({ characterId, versionId }); return { id: characterId, outfit_variant_id: versionId } },
  }
  const router = {
    replace: async (next) => { route.query = { ...next.query } },
    push: async (next) => { route.path = next.path; route.query = { ...next.query } },
    resolve: (next) => ({ fullPath: next.path + '?' + new URLSearchParams(Object.entries(next.query).filter(([, value]) => value !== undefined)).toString() }),
  }
  const stubs = {
    vue: { ...vue, onMounted: (fn) => { lifecycle.mounted = fn }, onBeforeUnmount: (fn) => { lifecycle.unmounted = fn } },
    pinia: { storeToRefs: (store) => store },
    'vue-router': { useRoute: () => route, useRouter: () => router },
    '@/components/workspace/InfoTip.vue': {},
    'vue-i18n': { useI18n: () => ({ t: (key) => key }) },
    'element-plus': { ElMessage: { error() {}, warning(message) { warnings.push(message) }, success() {}, info() {} }, ElMessageBox: { confirm: async (...args) => { confirmations.push(args); await confirmation() } } },
    '@element-plus/icons-vue': {},
    '@/api/errors': srcLoader.load('api/errors.ts'),
    '@/api/jobs': jobsApi,
    '@/api/scripts': {
      listProjectScriptTasks: async (projectId) => tasks.filter((item) => item.project_id === projectId),
      listScriptTaskCharacters: async (taskId) => pendingCharacters?.taskId === taskId ? pendingCharacters.promise : [character(taskId)],
      listScriptTaskScenes: async (taskId) => [{ id: taskId * 10, task_id: taskId, name: `场景 ${taskId}`, selected_visual_version_id: appliedScenes.get(taskId * 10) ?? (taskId === 11 ? scene.id : null) }],
    },
    '@/api/references': {
      listProjectReferenceCharacters: async (projectId) => (projectId === 1 ? [100, 120] : [200]).map(outlineCharacter),
      listOutlineReferenceCharacters: async (versionId) => [outlineCharacter(characterIds[versionId / 10])],
      listReferenceTasks: async (_projectId, filters) => referenceLists.get(filters?.entityId) || [],
      getReferenceTask: async (taskId) => [...referenceLists.values()].flat().find((item) => item.id === taskId) ?? referenceTask(100, taskId, 'succeeded'),
    },
    '@/api/imageGeneration': { listImageGenerationTools: async () => [] },
    '@/api/visualSettings': visualApi,
    '@/stores/projectContext': { useProjectContextStore: () => ({ selectedProjectId }) },
    '@/stores/activityCenter': { useActivityCenterStore: () => ({ upsertActivity: (activity) => activities.set(activity.id, activity) }) },
    '@/stores/jobs': jobsStoreMod,
    '@/composables/useJob': useJobMod,
    '@/runs/referenceGeneration': refRunMod,
    '@/components/workspace/WorkflowReadiness.vue': {},
    '@/components/workspace/VisualSettingDetails.vue': {},
    '@/components/referenceLibrary/ReferenceLibrary.vue': {},
    '@/utils/workspaceActivity': workspaceActivityMod,
  }
  const runtime = new Module(sourcePath, module)
  runtime.filename = sourcePath
  runtime.paths = module.paths
  runtime.require = (id) => Object.hasOwn(stubs, id) ? stubs[id] : require(id)
  runtime._compile(compiled, sourcePath)
  const scope = vue.effectScope()
  const state = scope.run(() => runtime.exports.default.setup({}, { expose() {} }))
  const flush = async () => { for (let i = 0; i < 10; i++) { await vue.nextTick(); await new Promise(setImmediate) } }
  return { state, route, selectedProjectId, tasks, activities, eventSources, jobsStore, saved, warnings, lifecycle, referenceTask, scene, sceneVersions, flush, visualApi, confirmations,
    setConfirmation(fn) { confirmation = fn },
    holdCharacters(taskId) { pendingCharacters = { taskId, ...deferred() }; return pendingCharacters },
    close() { lifecycle.unmounted?.(); scope.stop(); jobsStore.disposeAll(); global.EventSource = originalEventSource },
  }
}

test('空工作区不误报就绪，可进入当前项目脚本或脚本前准备素材', async () => {
  const h = harness({ project_id: '1' })
  try {
    h.tasks.splice(0)
    await h.lifecycle.mounted(); await h.flush()
    h.state.outfits.value = []; h.state.sceneVersions.value = []
    h.state.outlineCharacters.value = []; h.state.projectOutlineCharacters.value = []
    assert.ok(h.state.readinessItems.value.every((item) => item.status === 'notStarted'))
    assert.ok(h.state.readinessItems.value.every((item) => Number(item.to.query.project_id) === 1))
    assert.equal(h.state.readinessItems.value.find(item => item.key === 'assignments').to.path, '/scripts')
    assert.equal(h.state.readinessItems.value.find(item => item.key === 'references').to.path, '/visual-settings')
  } finally { h.close() }
})

test('场景审核按所选任务筛选全部版本与状态，清空任务后才展示项目全量', async () => {
  const h = harness()
  try {
    h.scene.status = 'draft'
    h.sceneVersions.push(
      { ...h.scene, id: 1101, version: 2, status: 'approved' },
      { ...h.scene, id: 1102, version: 3, status: 'archived' },
      { ...h.scene, id: 1200, script_scene_id: 120 },
      { ...h.scene, id: 1201, script_scene_id: 120, version: 2, status: 'archived' },
    )
    await h.lifecycle.mounted(); await h.flush()
    assert.deepEqual(h.state.filteredSceneVersions.value.map(item => item.id), [1100])
    assert.equal(h.state.draftScenes.value.length, 1)
    h.state.libraryStatusFilter.value = 'approved'
    assert.deepEqual(h.state.filteredSceneVersions.value.map(item => item.id), [1101])
    h.state.libraryStatusFilter.value = 'archived'
    assert.deepEqual(h.state.filteredSceneVersions.value.map(item => item.id), [1102])
    h.state.libraryStatusFilter.value = 'all'
    assert.deepEqual(h.state.filteredSceneVersions.value.map(item => item.id), [1100, 1101])
    assert.equal(h.state.sceneVersions.value.length, 5)

    const held = h.holdCharacters(12)
    h.route.query = { project_id: '1', script_task_id: '12' }
    await h.flush()
    assert.equal(h.state.draftScenes.value.length, 0)
    assert.equal(h.state.filteredSceneVersions.value.length, 0)
    held.resolve([{ id: 1200, outline_character_id: 120 }])
    await h.flush()
    assert.deepEqual(h.state.filteredSceneVersions.value.map(item => item.id), [1200])
    assert.equal(h.state.sceneVersionLabel(h.state.filteredSceneVersions.value[0]), '场景 12 · v1')
    assert.equal(h.state.draftScenes.value.length, 1)

    h.state.selectedTaskId.value = null
    h.state.handleScriptTaskSelection()
    await h.flush()
    assert.deepEqual(h.state.filteredSceneVersions.value.map(item => item.id), [1100, 1101, 1200])
    assert.equal(h.state.draftScenes.value.length, 2)
  } finally { h.close() }
})

test('批量确认只提交当前任务的场景草稿，历史任务与已确认版本不被提交', async () => {
  const h = harness()
  try {
    h.scene.status = 'draft'
    const otherTaskDraft = { ...h.scene, id: 1200, script_scene_id: 120 }
    h.sceneVersions.push(otherTaskDraft, { ...h.scene, id: 1101, version: 2, status: 'approved' })
    await h.lifecycle.mounted(); await h.flush()
    await h.state.approveAllDrafts('scene'); await h.flush()
    assert.deepEqual(h.saved.statuses, [{ kind: 'scene', id: 1100, status: 'approved' }])
    assert.equal(otherTaskDraft.status, 'draft')
    assert.equal(h.state.draftScenes.value.length, 0)
    assert.equal(h.state.readinessItems.value.find(item => item.key === 'drafts').status, 'ready')
  } finally { h.close() }
})

test('场景批量确认期间切换任务后不再提交旧任务草稿', async () => {
  const h = harness()
  try {
    h.scene.status = 'draft'
    h.sceneVersions.push({ ...h.scene, id: 1200, script_scene_id: 120 })
    await h.lifecycle.mounted(); await h.flush()
    const wait = deferred()
    h.setConfirmation(() => wait.promise)
    const approving = h.state.approveAllDrafts('scene')
    await h.flush()
    h.route.query = { project_id: '1', script_task_id: '12' }
    await h.flush()
    wait.resolve()
    await approving
    assert.deepEqual(h.saved.statuses, [])
    assert.equal(h.state.batchApprovingKind.value, null)
    assert.deepEqual(h.state.draftScenes.value.map(item => item.id), [1200])
  } finally { h.close() }
})

test('人物直接上传预填归属与部位，切项目后提交仍归属于打开表单时的项目', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.assetForm.entity_type = 'scene'
    h.state.openAssetUploader({ id: 100 }, 'identity_full_body')
    await h.flush()
    assert.equal(h.state.assetForm.entity_type, 'character')
    assert.equal(h.state.assetForm.entity_id, 100)
    assert.equal(h.state.assetForm.role, 'identity_full_body')
    assert.equal(h.state.assetForm.approve, false)
    h.state.selectedFile.value = new File(['fixture'], 'reference.png', { type: 'image/png' })
    h.route.query = { project_id: '2', script_task_id: '21' }
    await h.flush()
    await h.state.saveAsset()
    assert.equal(h.saved.assets[0].projectId, 1)
    assert.equal(h.saved.assets[0].form.get('entity_id'), '100')
    assert.equal(h.saved.assets[0].form.get('role'), 'identity_full_body')
    assert.equal(h.saved.assets[0].form.get('approve'), 'false')
  } finally { h.close() }
})

test('精准人物历史深链选中目标任务，含终态的全部任务同步任务中心', async () => {
  const h = harness({ project_id: '1', script_task_id: '11', character_id: '100', reference_task_id: '102', tab: 'references' })
  try {
    await h.lifecycle.mounted(); await h.flush()
    assert.equal(h.state.expandedReferenceCharacter.value, 100)
    assert.equal(h.state.displayedReferenceTask(100).id, 102)
    assert.equal(h.activities.get('reference-image-103').status, 'succeeded')
    assert.equal(h.activities.get('reference-image-102').status, 'failed')
    h.route.query = { project_id: '1', script_task_id: '12', character_id: '120', reference_task_id: '122', tab: 'references' }
    await h.flush()
    assert.equal(h.state.selectedTaskId.value, 12)
    assert.equal(h.state.expandedReferenceCharacter.value, 120)
    assert.equal(h.state.displayedReferenceTask(120).id, 122)
    const target = h.activities.get('reference-image-122')
    assert.equal(target.characterId, 120)
    assert.equal(target.referenceTaskId, 122)
    assert.match(target.route, /project_id=1&script_task_id=12&character_id=120&reference_task_id=122/)
  } finally { h.close() }
})

test('通用参考图深链交给素材库，旧人物套组不会报失效或改选任务', async () => {
  const h = harness({ project_id: '1', script_task_id: '11', character_id: '100', reference_task_id: '1801', reference_task_kind: 'referenceImage', tab: 'references' })
  try {
    await h.lifecycle.mounted(); await h.flush()
    assert.deepEqual(h.warnings, []); assert.equal(h.state.expandedReferenceCharacter.value, null)
    assert.equal(h.eventSources.length, 0); assert.equal(h.activities.size, 0)
    h.route.query = { ...h.route.query, reference_task_id: '1802' }; await h.flush()
    await h.state.loadProjectData(); await h.flush()
    assert.deepEqual(h.warnings, []); assert.equal(h.route.query.reference_task_id, '1802')
  } finally { h.close() }
})

test('旧任务读取和后台回调不得串入新任务或新项目', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    const held = h.holdCharacters(11)
    const oldRead = h.state.loadTaskVisuals()
    h.route.query = { project_id: '1', script_task_id: '12' }
    await h.flush()
    held.resolve([{ id: 999, outline_character_id: 100 }])
    await oldRead; await h.flush()
    assert.equal(h.state.characters.value[0].outline_character_id, 120)
    const project1Source = h.eventSources.find((src) => src.url === '/api/jobs/5101/events')
    assert.ok(project1Source)
    h.route.query = { project_id: '2', script_task_id: '21' }
    await h.flush()
    assert.equal(project1Source.closed, true, '切换项目时立即释放原项目 Job SSE 订阅')
    h.state.updateReferenceTask(h.referenceTask(100, 101, 'succeeded'))
    assert.equal(h.activities.get('reference-image-101').projectId, 1)
    assert.equal(h.activities.get('reference-image-101').status, 'succeeded')
    assert.equal(h.state.referenceTasks.value[100], undefined)
    assert.equal(h.state.characters.value[0].outline_character_id, 200)
  } finally { h.close() }
})

test('复制服装保留完整结构与原选择，新版本确认后还须显式绑定', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    const original = fixtureOutfit()
    h.state.openOutfitEditor(original)
    h.state.outfitForm.name = '旅行装调整版'
    await h.state.saveOutfit(); await h.flush()
    const payload = h.saved.outfits[0].payload
    for (const field of ['garment_components', 'layer_order', 'colors', 'materials', 'patterns', 'accessories', 'trigger_tokens', 'negative_constraints']) assert.deepEqual(payload[field], original[field])
    assert.equal(h.state.characters.value[0].outfit_variant_id, 10)
    assert.equal(h.saved.bindings.length, 0)
    assert.equal(h.state.detailVersion.value.status, 'draft')
    await h.state.approveConfig('outfit', 15); await h.flush()
    assert.equal(h.saved.bindings.length, 0)
    h.state.bindingCharacterId.value = 1100
    await h.state.useSettingVersion()
    assert.deepEqual(h.saved.bindings, [{ characterId: 1100, versionId: 15 }])
  } finally { h.close() }
})

test('复制场景时保留色彩及全部空间字段，始终清空临时状态', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.openSceneEditor(h.scene)
    await h.state.saveScene(); await h.flush()
    for (const field of ['landmarks', 'spatial_relations', 'camera_presets', 'color_palette']) assert.deepEqual(h.saved.scenes[0].payload[field], h.scene[field])
    assert.deepEqual(h.saved.scenes[0].payload.lighting_state, {})
    assert.deepEqual(h.saved.scenes[0].payload.object_states, {})
    assert.equal(h.saved.bindings.length, 0)
  } finally { h.close() }
})

test('分段角色编辑一次保存并应用，只提交当前角色和原绑定，原版本保持确认', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    const original = h.state.outfits.value[0]
    h.state.openSettingDetails('outfit', original, 1100)
    h.state.copySettingVersion()
    assert.equal(h.state.canApplyOutfit.value, true)
    h.state.outfitForm.name = '新造型'
    await h.state.saveOutfit(true); await h.flush()
    assert.deepEqual(h.saved.outfits[0].payload.apply_to, {
      script_character_id: 1100, script_task_id: 11, expected_outfit_variant_id: 10,
    })
    assert.equal(h.state.characters.value[0].outfit_variant_id, 15)
    assert.equal(original.status, 'approved')
    assert.equal(h.saved.bindings.length, 0)
    assert.equal(h.state.activeBibleTab.value, 'assignments')
  } finally { h.close() }
})

test('分段场景编辑沿用明确入口并应用，素材库复制保持草稿路径', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.openSettingDetails('scene', h.scene, 110)
    h.state.copySettingVersion()
    assert.equal(h.state.canApplyScene.value, true)
    await h.state.saveScene(true); await h.flush()
    assert.deepEqual(h.saved.scenes[0].payload.apply_to, { script_task_id: 11, expected_visual_version_id: 1100 })
    assert.equal(h.state.scenes.value[0].selected_visual_version_id, 1101)
    h.state.openSceneEditor(h.scene)
    assert.equal(h.state.canApplyScene.value, false)
    await h.state.saveScene(false)
    assert.equal(h.saved.scenes[1].payload.apply_to, undefined)
  } finally { h.close() }
})

test('复制其它批次的场景仍隐藏临时状态，并只保存空间字段', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.openSceneEditor({ ...h.scene, script_scene_id: 999 })
    h.state.sceneForm.lighting_state = '历史光照无需解析'
    h.state.sceneForm.object_states = '临时状态无需解析'
    await h.state.saveScene(false)
    assert.deepEqual(h.saved.scenes[0].payload.lighting_state, {})
    assert.deepEqual(h.saved.scenes[0].payload.object_states, {})
  } finally { h.close() }
})

test('有应用目标仍可仅存草稿，且重新打开素材库不会沿用旧目标', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.openOutfitEditor(fixtureOutfit(), 1100)
    await h.state.saveOutfit(false); await h.flush()
    assert.equal(h.saved.outfits[0].payload.apply_to, undefined)
    assert.equal(h.state.characters.value[0].outfit_variant_id, 10)
    h.state.openOutfitEditor(fixtureOutfit())
    assert.equal(h.state.outfitEditTarget.value, null)
    await h.state.saveOutfit(true)
    assert.equal(h.saved.outfits.length, 1)
  } finally { h.close() }
})

test('编辑期间切换任务禁用应用，但草稿仍保存到原项目', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.openOutfitEditor(fixtureOutfit(), 1100)
    h.state.openSceneEditor(h.scene, 110)
    h.route.query = { project_id: '2', script_task_id: '21' }
    await h.flush()
    assert.equal(h.state.canApplyOutfit.value, false)
    assert.equal(h.state.canApplyScene.value, false)
    await h.state.saveOutfit(true); await h.state.saveScene(true)
    assert.equal(h.saved.outfits.length + h.saved.scenes.length, 0)
    await h.state.saveOutfit(false); await h.state.saveScene(false)
    assert.equal(h.saved.outfits[0].projectId, 1)
    assert.equal(h.saved.scenes[0].projectId, 1)
    assert.equal(h.saved.outfits[0].payload.apply_to, undefined)
    assert.equal(h.saved.scenes[0].payload.apply_to, undefined)
  } finally { h.close() }
})

test('保存并应用失败保留输入和编辑器，不追加批准或绑定请求', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    h.state.openOutfitEditor(fixtureOutfit(), 1100)
    h.state.outfitForm.name = '保留编辑'
    h.visualApi.createOutfit = async () => { throw new Error('binding changed') }
    await h.state.saveOutfit(true)
    assert.equal(h.state.outfitDialog.value, true)
    assert.equal(h.state.outfitForm.name, '保留编辑')
    assert.equal(h.state.savingConfiguration.value, null)
    assert.equal(h.saved.bindings.length, 0)
    assert.equal(h.state.characters.value[0].outfit_variant_id, 10)
  } finally { h.close() }
})


test('删除草稿确认后刷新列表，归档版本只出现在归档筛选', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    const draft = h.state.outfits.value[0]
    draft.status = 'draft'
    await h.state.removeConfiguration('outfit', draft)
    assert.deepEqual(h.saved.removals, [{ kind: 'outfit', id: 10 }])
    assert.equal(h.state.outfits.value.length, 0)
    assert.equal(h.state.removingConfiguration.value, null)
    const archived = await h.visualApi.createOutfit(1, { ...fixtureOutfit(), name: '新版本' })
    archived.status = 'approved'
    await h.state.loadProjectData()
    await h.state.removeConfiguration('outfit', archived)
    assert.equal(archived.status, 'archived')
    h.state.libraryStatusFilter.value = 'all'
    assert.equal(h.state.filteredOutfits.value.length, 0)
    h.state.libraryStatusFilter.value = 'archived'
    assert.equal(h.state.filteredOutfits.value.length, 1)
  } finally { h.close() }
})

test('取消删除或确认期间切换项目不会提交删除', async () => {
  const h = harness()
  try {
    await h.lifecycle.mounted(); await h.flush()
    const draft = h.state.outfits.value[0]
    draft.status = 'draft'
    h.setConfirmation(async () => { throw 'cancel' })
    await h.state.removeConfiguration('outfit', draft)
    assert.equal(h.saved.removals.length, 0)
    assert.equal(h.state.removingConfiguration.value, null)
    const wait = deferred()
    h.setConfirmation(() => wait.promise)
    const removing = h.state.removeConfiguration('outfit', draft)
    await h.flush()
    h.route.query = { project_id: '2', script_task_id: '21' }
    await h.flush()
    wait.resolve()
    await removing
    assert.equal(h.saved.removals.length, 0)
    assert.equal(h.state.removingConfiguration.value, null)
  } finally { h.close() }
})
