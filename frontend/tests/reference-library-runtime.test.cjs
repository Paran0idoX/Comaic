const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const Module = require('node:module')
const test = require('node:test')
const vue = require('vue')
const { parse, compileScript } = require('@vue/compiler-sfc')
const ts = require('typescript')
const { createSrcLoader, createFakeEventSource } = require('./helpers/ts-runtime.cjs')

const compile = (file) =>
  ts.transpileModule(compileScript(parse(fs.readFileSync(file, 'utf8')).descriptor, { id: 'reference-library-test' }).content, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText

const sourcePath = path.resolve(__dirname, '../src/components/referenceLibrary/ReferenceLibrary.vue')
const compiled = compile(sourcePath)
const helperPath = path.resolve(__dirname, '../src/components/referenceLibrary/referenceLibrary.ts')
const helper = new Module(helperPath, module)
helper._compile(
  ts.transpileModule(fs.readFileSync(helperPath, 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
  helperPath,
)

const roles = {
  character: ['identity_face', 'identity_full_body', 'identity_side', 'identity_back'],
  scene: ['scene_master'],
  prop: ['prop_reference'],
}

const asset = (id, overrides = {}) => {
  const entityType = overrides.entity_type ?? 'character'
  const defaults =
    entityType === 'character'
      ? { character_id: 11, scene_id: null, prop_id: null }
      : entityType === 'scene'
        ? { character_id: null, scene_id: 21, prop_id: null }
        : { character_id: null, scene_id: null, prop_id: 22 }
  return {
    id,
    project_id: 1,
    entity_type: entityType,
    ...defaults,
    outfit_variant_id: null,
    role: 'identity_face',
    status: 'approved',
    version: id,
    object_id: id,
    object_url: `/api/objects/${id}/content`,
    ...overrides,
  }
}

const sceneFixture = (id, projectId = 1, overrides = {}) => ({
  id,
  project_id: projectId,
  name: `场景 ${id}`,
  location_type: '室内',
  environment_details: '蓝色',
  color_palette: '',
  landmarks: [],
  spatial_relations: {},
  camera_presets: [],
  negative_constraints: '不改变颜色',
  status: 'approved',
  ...overrides,
})

const propFixture = (id, projectId = 1, overrides = {}) => ({
  id,
  project_id: projectId,
  name: `物品 ${id}`,
  description: '蓝色',
  negative_constraints: '不改变颜色',
  status: 'approved',
  ...overrides,
})

const referenceTask = (id, ownerId, overrides = {}) => {
  const entityType = overrides.entity_type ?? 'scene'
  const fkDefaults =
    entityType === 'character'
      ? { character_id: ownerId ?? 11, scene_id: null, prop_id: null }
      : entityType === 'scene'
        ? { character_id: null, scene_id: ownerId, prop_id: null }
        : { character_id: null, scene_id: null, prop_id: ownerId }
  const values = {
    id,
    project_id: 1,
    entity_type: entityType,
    ...fkDefaults,
    status: 'succeeded',
    tool_name: '测试工具',
    outfit_variant_id: null,
    updated_at: '2026-10-03',
    selected_roles: ['scene_master'],
    progress: { completed: 1, total: 1 },
    ...overrides,
  }
  return {
    ...values,
    candidates: values.selected_roles.map((role, index) => ({
      candidate_index: index + 1,
      roles: {
        [role]: {
          status: 'succeeded',
          review_status: 'draft',
          images: [
            {
              id: id * 10 + index,
              object_id: id * 10 + index,
              object_url: `/api/objects/${id * 10 + index}/content`,
              promoted_asset_id: null,
            },
          ],
        },
      },
    })),
  }
}

const harness = (query = {}) => {
  const { FakeEventSource, instances: eventSources } = createFakeEventSource()
  const originalEventSource = global.EventSource
  global.EventSource = FakeEventSource
  const props = vue.reactive({
    projectId: 1,
    scriptId: null,
    characters: [{ id: 11, label: '林夏' }],
    scenes: [sceneFixture(21)],
    propsList: [propFixture(22)],
    outfits: [{ id: 51, character_id: 11, name: '旅行装', version: 1, accessories: ['围巾'], status: 'approved' }],
    currentCharacters: [],
    assets: [asset(1)],
    tools: [
      { id: 1, provider: 'openai_images_compatible', name: '文字工具', is_default: true, negative_prompt_field_name: 'negative_prompt', capabilities: { features: ['txt2img'] } },
      {
        id: 2,
        provider: 'openai_images_compatible',
        name: '图片工具',
        negative_prompt_field_name: 'negative_prompt',
        capabilities: { features: ['txt2img', 'img2img'], reference_images: { max_images: 3, transport: 'multipart' } },
      },
    ],
  })
  const route = vue.reactive({ path: '/visual-settings', query: { project_id: '1', ...query } })
  const lifecycle = {}
  const events = []
  const confirmations = []
  let confirmationAllow = true
  const calls = {
    upload: [],
    previews: [],
    created: [],
    approved: [],
    assetStatuses: [],
    scenesCreated: [],
    scenesUpdated: [],
    propsCreated: [],
    propsUpdated: [],
    suspendedJobs: [],
    continued: [],
  }
  let heldTasks = null
  let taskList = []
  const taskSnapshots = new Map()
  const makeJob = (task, overrides = {}) => ({
    id: overrides.id ?? 5000 + task.id,
    kind: 'reference_generation',
    lane: 'render',
    project_id: task.project_id ?? 1,
    target_type: 'reference_generation_task',
    target_id: task.id,
    status: task.status === 'pending' ? 'queued' : task.status ?? 'queued',
    cancel_requested: false,
    error_code: task.error_code ?? null,
    error_params: {},
    attempt: task.status === 'running' ? 1 : 0,
    started_at: null,
    finished_at: null,
    created_at: '2026-10-01T00:00:00Z',
    updated_at: task.updated_at ?? '2026-10-01T00:00:00Z',
    ...overrides,
  })
  const jobList = []
  const jobsApi = {
    isActiveJobStatus: (status) => status === 'queued' || status === 'running',
    isTerminalJobStatus: (status) => status === 'succeeded' || status === 'failed' || status === 'suspended',
    jobEventsUrl: (jobId, lastSeq) =>
      lastSeq > 0 ? `/api/jobs/${jobId}/events?last_event_id=${lastSeq}` : `/api/jobs/${jobId}/events`,
    listJobs: async (params = {}) =>
      jobList.filter(
        (item) =>
          (params.projectId == null || item.project_id === params.projectId) &&
          (!params.targetType || item.target_type === params.targetType) &&
          (params.targetId == null || item.target_id === params.targetId) &&
          (params.active === undefined ||
            (params.active
              ? ['queued', 'running'].includes(item.status)
              : !['queued', 'running'].includes(item.status))),
      ),
    getJob: async (jobId) =>
      jobList.find((item) => item.id === jobId) ?? makeJob({ id: jobId - 5000, status: 'running' }, { id: jobId }),
    suspendJob: async (jobId) => {
      calls.suspendedJobs.push(jobId)
      const found = jobList.find((item) => item.id === jobId)
      if (found) {
        found.status = 'suspended'
        found.cancel_requested = true
        return { ...found }
      }
      return makeJob({ id: jobId - 5000, status: 'suspended' }, { id: jobId, cancel_requested: true })
    },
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
  const useUnsavedGuardMod = createSrcLoader({
    'element-plus': {
      ElMessageBox: {
        confirm: async (...args) => {
          confirmations.push(args)
          if (!confirmationAllow) throw new Error('cancel')
        },
      },
    },
    'vue-router': { onBeforeRouteLeave: () => {} },
  }).load('composables/useUnsavedGuard.ts')
  const refRunMod = srcLoader.load('runs/referenceGeneration.ts')
  const visualSettingsUiMod = srcLoader.load('components/visualSettings/visualSettingsUi.ts')
  const datetimeMod = srcLoader.load('utils/datetime.ts')
  const jobsStore = jobsStoreMod.useJobsStore()
  const api = {
    visualProfileRefs: (profiles) => profiles.map(({ id, revision, source_hash }) => ({ id, revision, source_hash })),
    listReferenceCategories: async () =>
      Object.entries(roles).map(([entity_type, values]) => ({
        entity_type,
        roles: values.map((role) => ({ role, label_key: role })),
      })),
    listReferenceTasks: async (projectId) =>
      heldTasks?.projectId === projectId ? heldTasks.promise : taskList.filter((item) => item.project_id === projectId),
    getReferenceTask: async (taskId) =>
      taskSnapshots.get(taskId) ??
      taskList.find((item) => item.id === taskId) ?? {
        id: taskId,
        project_id: 1,
        entity_type: 'character',
        character_id: 11,
        scene_id: null,
        prop_id: null,
        status: 'succeeded',
        progress: { completed: 1, total: 1 },
        candidates: [],
        updated_at: '2026-10-01',
      },
    previewReferencePrompts: async (projectId, payload) => {
      calls.previews.push({ projectId, payload })
      return {
        prompts: Object.fromEntries(payload.roles.map((role) => [role, `生成 ${role}`])),
      }
    },
    createReferenceTask: async (projectId, payload) => {
      calls.created.push({ projectId, payload })
      const task = {
        ...payload,
        id: 100,
        project_id: projectId,
        status: 'succeeded',
        updated_at: '2026-10-01',
        progress: { total: 1, completed: 1 },
        candidates: [],
      }
      const job = makeJob(task)
      taskList = [task]
      taskSnapshots.set(task.id, task)
      jobList.unshift(job)
      return { job, task }
    },
    continueReferenceTask: async (taskId) => {
      calls.continued.push(taskId)
      const base =
        taskSnapshots.get(taskId) ??
        taskList.find((item) => item.id === taskId) ?? {
          id: taskId,
          project_id: 1,
          entity_type: 'character',
          character_id: 11,
          scene_id: null,
          prop_id: null,
          progress: { completed: 0, total: 2 },
          candidates: [],
        }
      const task = { ...base, status: 'pending', updated_at: '2026-10-02' }
      const job = makeJob(task, { id: 6000 + calls.continued.length, status: 'queued' })
      taskSnapshots.set(task.id, task)
      jobList.unshift(job)
      return { job, task }
    },
    approveReferenceImage: async (imageId) => {
      calls.approved.push(imageId)
      for (const task of taskList) {
        for (const candidate of task.candidates || []) {
          for (const [role, run] of Object.entries(candidate.roles)) {
            const image = run.images.find((item) => item.id === imageId)
            if (image) {
              image.promoted_asset_id = imageId + 10000
              return asset(image.promoted_asset_id, {
                project_id: task.project_id,
                entity_type: task.entity_type,
                character_id: task.character_id,
                scene_id: task.scene_id,
                prop_id: task.prop_id,
                outfit_variant_id: task.outfit_variant_id,
                role,
              })
            }
          }
        }
      }
      return asset(imageId)
    },
  }
  const visualApi = {
    uploadVisualAsset: async (projectId, form) => {
      calls.upload.push({ projectId, form })
      return asset(99)
    },
    setVisualAssetStatus: async (id, status) => {
      calls.assetStatuses.push({ id, status })
      return { ...(props.assets.find((item) => item.id === id) || asset(id)), status }
    },
    createProjectScene: async (projectId, payload) => {
      const created = sceneFixture(31, projectId, payload)
      calls.scenesCreated.push({ projectId, payload, created })
      if (projectId === props.projectId) props.scenes = [...props.scenes, created]
      return created
    },
    updateProjectScene: async (sceneId, payload) => {
      calls.scenesUpdated.push({ sceneId, payload })
      return sceneFixture(sceneId, props.projectId, payload)
    },
    createProjectProp: async (projectId, payload) => {
      const created = propFixture(32, projectId, payload)
      calls.propsCreated.push({ projectId, payload, created })
      if (projectId === props.projectId) props.propsList = [...props.propsList, created]
      return created
    },
    updateProjectProp: async (propId, payload) => {
      calls.propsUpdated.push({ propId, payload })
      return propFixture(propId, props.projectId, payload)
    },
  }
  const stubs = {
    vue: { ...vue, onMounted: (fn) => { lifecycle.mounted = fn }, onBeforeUnmount: (fn) => { lifecycle.unmounted = fn } },
    '@/components/workspace/InfoTip.vue': {},
    '@/components/workspace/EmptyGuidance.vue': {},
    '@/components/workspace/OutputLanguageSelect.vue': {},
    '@/components/jobs/JobProgressBar.vue': {},
    '@/components/jobs/JobStatusBadge.vue': {},
    '@/components/visualSettings/ProjectSceneDialog.vue': {},
    '@/components/visualSettings/visualSettingsUi': visualSettingsUiMod,
    '@/utils/datetime': datetimeMod,
    '@/utils/comfyWorkflowParser': createSrcLoader().load('@/utils/comfyWorkflowParser'),
    '@/utils/resolutionPresets': createSrcLoader().load('@/utils/resolutionPresets'),
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (key) => key }) },
    'vue-router': {
      RouterLink: {},
      useRoute: () => route,
      useRouter: () => ({ replace: async (next) => { route.query = { ...next.query } } }),
    },
    'element-plus': {
      ElMessage: { success() {}, error() {} },
      ElMessageBox: {
        confirm: async (...args) => {
          confirmations.push(args)
          if (!confirmationAllow) throw new Error('cancel')
        },
      },
    },
    '@element-plus/icons-vue': {},
    '@/api/errors': srcLoader.load('api/errors.ts'),
    '@/api/imageSpecs': {
      listImageSpecPresets: async () => [
        {
          id: 9,
          name: '全局默认负向',
          kind: 'negative_prompt',
          content: '',
          tag_content: 'lowres, bad hands',
          natural_language_content: 'Avoid blurry artifacts.',
          description: null,
          is_default: true,
        },
      ],
      renderNegativePresetForPromptType: (preset, promptType) => {
        if (!preset) return ''
        const tag = (preset.tag_content ?? '').trim()
        const nl = (preset.natural_language_content ?? '').trim()
        if (promptType === 'tag') return tag
        if (promptType === 'natural_language') return nl
        return [nl, tag].filter(Boolean).join('\n')
      },
    },
    '@/api/jobs': jobsApi,
    '@/api/references': api,
    '@/api/visualSettings': visualApi,
    '@/stores/jobs': jobsStoreMod,
    '@/composables/useJob': useJobMod,
    '@/composables/useUnsavedGuard': useUnsavedGuardMod,
    '@/runs/referenceGeneration': refRunMod,
    './referenceLibrary': helper.exports,
    './ReferenceBatchGenerator.vue': {},
    './ReferenceQuickPicker.vue': {},
    './VisualProfileEditor.vue': {},
  }
  const runtime = new Module(sourcePath, module)
  runtime.require = (id) => (Object.hasOwn(stubs, id) ? stubs[id] : require(id))
  runtime._compile(compiled, sourcePath)
  const scope = vue.effectScope()
  const state = scope.run(() => runtime.exports.default.setup(props, { emit: (...args) => events.push(args), expose() {} }))
  const flush = async () => {
    for (let i = 0; i < 8; i++) {
      await vue.nextTick()
      await new Promise(setImmediate)
    }
  }
  return {
    props,
    route,
    state,
    calls,
    events,
    confirmations,
    setConfirmationAllow(value) { confirmationAllow = value },
    flush,
    api,
    visualApi,
    jobsStore,
    eventSources,
    jobList,
    taskSnapshots,
    makeJob,
    setTasks(value) {
      taskList = value
      value.forEach((item) => taskSnapshots.set(item.id, item))
    },
    holdTasks(projectId) {
      let resolve
      const promise = new Promise((done) => { resolve = done })
      heldTasks = { projectId, promise }
      return { resolve }
    },
    close() {
      lifecycle.unmounted?.()
      scope.stop()
      jobsStore.disposeAll()
      global.EventSource = originalEventSource
    },
  }
}
global.window = { addEventListener() {}, removeEventListener() {} }

const prepareQuickPicker = async (h) => {
  await h.flush()
  await h.state.refresh()
  await h.flush()
  h.state.openQuickPicker()
  await h.flush()
}

test('固定场景上传与生成提交强外键 scene_id，不附带人物或物品键', async () => {
  const h = harness({ reference_category: 'scene', scene_id: '21' })
  try {
    await prepareQuickPicker(h)
    h.state.selectCategory('scene')
    await h.flush()
    assert.equal(h.state.selectedOwner.value.sceneId, 21)
    assert.equal(h.state.selectedSceneScope.value, 0)
    assert.deepEqual(h.state.sceneScopeOptions.value, [])
    h.state.openGenerator('scene_master')
    await h.flush()
    assert.deepEqual({ ...h.state.generateForm.sizes.scene_master }, { width: 1024, height: 1536 })
    assert.deepEqual(h.state.requestPayload().sizes, { scene_master: { width: 1024, height: 1536 } })
    assert.equal(h.state.requestPayload().scene_id, 21)
    assert.equal(h.state.requestPayload().character_id, null)
    assert.equal(h.state.requestPayload().prop_id, null)
    await h.state.submitGeneration()
    assert.equal(h.calls.created[0].payload.scene_id, 21)
    assert.equal(h.calls.created[0].payload.character_id, null)
    assert.deepEqual(h.calls.created[0].payload.sizes, { scene_master: { width: 1024, height: 1536 } })
    h.state.openUpload('scene_master')
    h.state.selectedFiles.value = [new Blob(['fixture'], { type: 'image/png' })]
    await h.state.saveUpload()
    assert.equal(h.calls.upload[0].form.get('scene_id'), '21')
    assert.equal(h.calls.upload[0].form.get('character_id'), null)
  } finally {
    h.close()
  }
})

test('提示词生成失败保留手改描述并禁止提交，重试成功后可携带自定义负向词提交', async () => {
  const h = harness()
  try {
    await h.flush()
    h.state.openGenerator('identity_face')
    await h.flush()
    h.state.generateForm.prompts.identity_face = '手改内容'
    const original = h.api.previewReferencePrompts
    h.api.previewReferencePrompts = async () => { throw new Error('reference.profile_extraction_failed') }
    await h.state.refreshPrompts(false, true)
    assert.equal(h.state.generateForm.prompts.identity_face, '手改内容')
    assert.equal(h.state.previewReady.value, false)
    assert.equal(h.state.canCreate.value, false)
    await h.state.submitGeneration()
    assert.equal(h.calls.created.length, 0)
    h.api.previewReferencePrompts = original
    await h.state.refreshPrompts(false)
    h.state.generateForm.negative_prompt = '本次临时排除水印'
    await h.state.submitGeneration()
    assert.equal(h.calls.created[0].payload.prompts.identity_face, '生成 identity_face')
    assert.equal(h.calls.created[0].payload.negative_prompt, '本次临时排除水印')
  } finally {
    h.close()
  }
})

test('修改工具或预设按 prompt_type 自动填充负向词，清空仅影响本次提交', async () => {
  const h = harness()
  try {
    h.props.tools[0].prompt_type = 'natural_language'
    h.props.tools[1].prompt_type = 'tag'
    await h.state.loadNegativePresets()
    await h.flush()
    h.state.openGenerator('identity_face')
    await h.flush()
    assert.equal(h.state.generateForm.negative_prompt, 'Avoid blurry artifacts.')
    h.state.generateForm.tool_preset_id = 2
    h.state.configurationChanged()
    await h.flush()
    assert.equal(h.state.generateForm.negative_prompt, 'lowres, bad hands')
    h.state.generateForm.negative_prompt = ''
    await h.state.submitGeneration()
    assert.equal(h.calls.created[0].payload.negative_prompt, '')
  } finally {
    h.close()
  }
})

test('用户刷新同步已确认素材，内部任务刷新不误报其它项目素材变化', async () => {
  const h = harness()
  try {
    await h.flush()
    h.events.length = 0
    await h.state.refresh()
    assert.equal(h.events.some((event) => event[0] === 'changed'), false)
    await h.state.refreshLibrary()
    assert.equal(h.events.filter((event) => event[0] === 'changed').length, 1)
    h.props.assets = [asset(1), asset(2, { role: 'identity_full_body' })]
    await h.flush()
    assert.equal(h.state.approvedCount(h.state.selectedOwner.value), 2)
  } finally {
    h.close()
  }
})

test('脸部和全身各自默认尺寸，修改尺寸在切换用途后保留并随请求提交', async () => {
  const h = harness()
  try {
    await h.flush()
    h.state.openGenerator('identity_full_body')
    await h.flush()
    assert.deepEqual({ ...h.state.generateForm.sizes.identity_full_body }, { width: 896, height: 1344 })
    h.state.generateForm.sizes.identity_full_body = { width: 640, height: 960 }
    h.state.generateForm.roles = ['identity_face', 'identity_full_body']
    h.state.rolesChanged()
    await h.flush()
    assert.deepEqual(h.state.requestPayload().sizes, {
      identity_face: { width: 1024, height: 1024 },
      identity_full_body: { width: 640, height: 960 },
    })
    h.state.generateForm.roles = ['identity_face']
    h.state.rolesChanged()
    await h.flush()
    assert.deepEqual(h.state.requestPayload().sizes, { identity_face: { width: 1024, height: 1024 } })
    h.state.generateForm.roles = ['identity_face', 'identity_full_body']
    h.state.rolesChanged()
    await h.flush()
    await h.state.submitGeneration()
    assert.deepEqual(h.calls.created[0].payload.sizes.identity_full_body, { width: 640, height: 960 })
    h.state.openGenerator('identity_face')
    await h.flush()
    assert.deepEqual(h.state.requestPayload().sizes, { identity_face: { width: 1024, height: 1024 } })
  } finally {
    h.close()
  }
})

test('无尺寸绑定工具不会静默忽略宽高，非法尺寸禁止提交', async () => {
  const h = harness()
  try {
    await h.flush()
    h.props.tools[0].provider = 'comfyui'
    h.props.tools[0].bindings = { bindings: [] }
    h.state.openGenerator('identity_face')
    await h.flush()
    assert.equal(h.state.generateForm.tool_preset_id, 2)
    h.state.generateForm.tool_preset_id = 1
    assert.equal(h.state.canCreate.value, false)
    await h.state.submitGeneration()
    assert.equal(h.calls.created.length, 0)
    h.state.generateForm.tool_preset_id = 2
    h.state.generateForm.sizes.identity_face.width = 513
    assert.equal(h.state.canCreate.value, false)
    h.state.generateForm.sizes.identity_face.width = 768
    assert.equal(h.state.canCreate.value, true)
  } finally {
    h.close()
  }
})

test('分类来自后端目录，四人物类可单独生成且原图不拼接', async () => {
  const h = harness()
  try {
    await h.flush()
    assert.deepEqual(h.state.categories.value, ['character', 'scene', 'prop'])
    h.state.openGenerator('identity_side')
    await h.flush()
    h.state.generateForm.candidate_count = 4
    assert.equal(h.state.canSubmit.value, true)
    await h.state.submitGeneration()
    const payload = h.calls.created[0].payload
    assert.deepEqual(payload.roles, ['identity_side'])
    assert.equal(payload.candidate_count, 4)
    assert.deepEqual(Object.keys(payload.prompts), ['identity_side'])
    assert.equal(payload.source_mode, 'none')
  } finally {
    h.close()
  }
})

test('自动脸图在文字工具上回退；手工选图必须有图片输入能力', async () => {
  const h = harness()
  try {
    await h.flush()
    h.state.openGenerator('identity_back')
    await h.flush()
    assert.equal(h.state.autoSource.value.id, 1)
    assert.equal(h.state.canSubmit.value, true)
    h.state.generateForm.source_mode = 'manual'
    h.state.generateForm.source_asset_ids = [1]
    assert.equal(h.state.canSubmit.value, false)
    h.state.generateForm.tool_preset_id = 2
    assert.equal(h.state.canSubmit.value, true)
    assert.deepEqual(h.state.requestPayload().source_asset_ids, [1])
  } finally {
    h.close()
  }
})

test('上传编辑器固定原项目、人物、用途与适用服装，切项目后不串写', async () => {
  const h = harness()
  try {
    await h.flush()
    h.state.openUpload('identity_full_body')
    h.state.uploadForm.outfit_variant_id = 51
    h.state.selectedFiles.value = [new File(['fixture'], 'face.png', { type: 'image/png' })]
    h.props.projectId = 2
    h.props.assets = [asset(9, { project_id: 2, character_id: 12 })]
    await h.flush()
    await h.state.saveUpload()
    const call = h.calls.upload[0]
    assert.equal(call.projectId, 1)
    assert.equal(call.form.get('character_id'), '11')
    assert.equal(call.form.get('role'), 'identity_full_body')
    assert.equal(call.form.get('outfit_variant_id'), '51')
    assert.equal(call.form.get('approve'), 'false')
    assert.ok(!h.events.some((event) => event[0] === 'changed'))
  } finally {
    h.close()
  }
})

test('参考库内复用 ProjectSceneDialog 新建与编辑固定场景，以及固定物品 CRUD 并绑定强外键上传', async () => {
  const h = harness()
  try {
    await h.flush()
    h.state.selectCategory('scene')
    h.state.openSubjectEditor(false)
    assert.equal(h.state.sceneDialogVisible.value, true)
    assert.equal(h.state.editingScene.value, null)
    await h.state.handleSceneDialogSubmit({
      name: '仓库',
      location_type: '室内',
      environment_details: '木墙',
      color_palette: '暖棕',
      landmarks: ['木箱'],
      spatial_relations: { door: 'east' },
      camera_presets: [{ lens: 35 }],
    })
    await h.flush()
    assert.equal(h.calls.scenesCreated[0].payload.name, '仓库')
    assert.equal(h.calls.scenesCreated[0].payload.environment_details, '木墙')
    assert.deepEqual(h.calls.scenesCreated[0].payload.landmarks, ['木箱'])
    assert.equal(h.state.selectedOwnerKey.value, 'scene:31')
    h.state.openUpload('scene_master')
    h.state.selectedFiles.value = [new File(['fixture'], 'scene.png', { type: 'image/png' })]
    await h.state.saveUpload()
    assert.equal(h.calls.upload[0].form.get('scene_id'), '31')
    assert.equal(h.calls.upload[0].form.get('character_id'), null)

    h.state.selectCategory('prop')
    h.state.openSubjectEditor(false)
    Object.assign(h.state.subjectForm, { name: '指南针', description: '黄铜指针' })
    await h.state.saveSubject()
    await h.flush()
    assert.equal(h.calls.propsCreated[0].payload.name, '指南针')
    assert.equal(h.state.selectedOwnerKey.value, 'prop:32')
    h.state.openUpload('prop_reference')
    h.state.selectedFiles.value = [new File(['fixture'], 'prop.png', { type: 'image/png' })]
    await h.state.saveUpload()
    assert.equal(h.calls.upload[1].form.get('prop_id'), '32')
    assert.equal(h.calls.upload[1].form.get('scene_id'), null)
  } finally {
    h.close()
  }
})

test('单对象生成弹窗默认收起高级选项、遇画布要求自动展开、提供视角就绪判断与未保存关闭确认', async () => {
  const h = harness()
  try {
    await h.flush()
    h.state.openGenerator('identity_face')
    await h.flush()
    assert.deepEqual(h.state.advancedGeneratePanels.value, [])
    assert.equal(h.state.isRolePromptReady('identity_face'), true)
    assert.equal(h.state.settingsNegativePresetsLocation.value.hash, '#negative-presets')
    assert.equal(h.state.settingsNegativePresetsLocation.value.query.section, 'negative-presets')

    // 编辑提示词后关闭弹窗触发确认；取消保持打开，确认后关闭
    h.state.generateForm.prompts.identity_face = '手改脸部提示词'
    assert.equal(h.state.hasUnsavedGenerateEdits.value, true)
    h.setConfirmationAllow(false)
    let closed = false
    await h.state.handleGenerateDialogBeforeClose(() => { closed = true })
    assert.equal(closed, false)
    assert.equal(h.confirmations.length, 1)

    h.setConfirmationAllow(true)
    await h.state.handleGenerateDialogBeforeClose(() => { closed = true })
    assert.equal(closed, true)

    // 需要编辑画布时自动展开高级选项
    h.props.tools[1].capabilities.reference_images.requires_canvas = true
    h.state.openGenerator('identity_face')
    h.state.generateForm.tool_preset_id = 2
    await h.flush()
    assert.deepEqual(h.state.advancedGeneratePanels.value, ['advanced'])
  } finally {
    h.close()
  }
})

test('单图确认只提交对应图片，不要求其它用途或候选完成', async () => {
  const h = harness()
  try {
    await h.flush()
    await h.state.approveImage(701, { id: 100, project_id: 1 })
    assert.deepEqual(h.calls.approved, [701])
    assert.ok(h.events.some((event) => event[0] === 'changed'))
  } finally {
    h.close()
  }
})

test('固定场景图片与候选始终按 scene_id 归属隔离', async () => {
  const h = harness()
  try {
    h.props.scenes = [sceneFixture(21), sceneFixture(23)]
    h.props.assets = [
      asset(11, { entity_type: 'scene', scene_id: 21, role: 'scene_master' }),
      asset(12, { entity_type: 'scene', scene_id: 23, role: 'scene_master' }),
    ]
    await h.flush()
    h.state.selectCategory('scene')
    await h.flush()
    h.state.tasks.value = [
      { project_id: 1, entity_type: 'scene', character_id: null, scene_id: 21, prop_id: null, id: 81 },
      { project_id: 1, entity_type: 'scene', character_id: null, scene_id: 23, prop_id: null, id: 82 },
    ]
    assert.deepEqual(h.state.currentAssets.value.map((item) => item.id), [11])
    assert.deepEqual(h.state.currentTasks.value.map((item) => item.id), [81])
  } finally {
    h.close()
  }
})

test('从当前剧本生成和确认后保持 script_id 定位，历史刷新不重新绑定其他剧本', async () => {
  const h = harness()
  try {
    h.props.scriptId = 101
    await h.flush()
    h.state.openGenerator('identity_face')
    await h.flush()
    await h.state.submitGeneration()
    assert.equal(h.route.query.script_id, '101')
    const task = h.state.tasks.value[0]
    h.props.scriptId = 202
    await h.state.refresh()
    await h.flush()
    const lastSnapshot = h.events.filter((event) => event[0] === 'task' && event[1].id === task.id).at(-1)
    assert.equal(lastSnapshot[2], 101)
    await h.state.approveImage(701, task)
    assert.equal(h.route.query.script_id, '101')
  } finally {
    h.close()
  }
})

test('精确历史定位失效时保持空选择，不跳到第一对象或第一任务', async () => {
  const h = harness({ scene_id: '999', reference_category: 'scene', reference_task_id: '999' })
  try {
    await h.flush()
    assert.equal(h.state.selectedOwner.value, null)
    assert.equal(h.state.displayedTask.value, null)
    assert.equal(h.state.locationUnavailable.value, true)
    assert.equal(h.route.query.scene_id, '999')
  } finally {
    h.close()
  }
})

test('只有参考任务 ID 时从该任务恢复准确对象；失效 ID 不跳到第一人物', async () => {
  const h = harness()
  try {
    await h.flush()
    h.state.tasks.value = [
      { id: 81, project_id: 1, entity_type: 'scene', character_id: null, scene_id: 21, prop_id: null, selected_roles: ['scene_master'] },
    ]
    h.route.query = { project_id: '1', reference_task_id: '81', reference_task_kind: 'referenceImage' }
    await h.flush()
    assert.equal(h.state.selectedOwner.value.sceneId, 21)
    assert.equal(h.state.displayedTask.value.id, 81)
    h.route.query = { ...h.route.query, reference_task_id: '999' }
    await h.flush()
    assert.equal(h.state.selectedOwner.value, null)
    assert.equal(h.state.displayedTask.value, null)
  } finally {
    h.close()
  }
})

test('晚到的旧项目任务响应不能覆盖新项目素材库', async () => {
  const h = harness()
  try {
    await h.flush()
    const held = h.holdTasks(1)
    const pending = h.state.refresh()
    h.props.projectId = 2
    await h.flush()
    held.resolve([referenceTask(98, 21, { project_id: 1 })])
    await pending
    await h.flush()
    assert.deepEqual(h.state.tasks.value, [])
    assert.equal(h.state.selectedOwnerKey.value, 'character:11')
  } finally {
    h.close()
  }
})

test('同人自动脸图排除其它项目与人物，并优先新确认版本', () => {
  const owner = { category: 'character', characterId: 11, sceneId: null, propId: null }
  const result = helper.exports.autoFaceAsset(
    [asset(8, { project_id: 2 }), asset(7, { character_id: 12 }), asset(5, { status: 'draft' }), asset(4), asset(2)],
    owner,
    1,
  )
  assert.equal(result.id, 4)
})

test('当前剧本的唯一分段造型默认用于生成和上传，脚本前使用人物基准', async () => {
  const h = harness()
  try {
    h.props.currentCharacters = [{ character_id: 11, outfit_variant_id: 51 }]
    await h.flush()
    h.state.openGenerator('identity_back')
    await h.flush()
    assert.equal(h.state.generateForm.outfit_variant_id, 51)
    h.state.openUpload('identity_side')
    assert.equal(h.state.uploadForm.outfit_variant_id, 51)
    h.props.currentCharacters = []
    h.state.openGenerator('identity_full_body')
    await h.flush()
    assert.equal(h.state.generateForm.outfit_variant_id, null)
  } finally {
    h.close()
  }
})

test('多个分段造型不自动猜测；显式选用或深链造型才能提交非脸部参考，草稿造型可触发行内确认', async () => {
  const h = harness()
  try {
    h.props.outfits.push({ id: 52, character_id: 11, name: '雨衣', version: 1, status: 'draft' })
    h.props.currentCharacters = [
      { character_id: 11, outfit_variant_id: 51 },
      { character_id: 11, outfit_variant_id: 52 },
    ]
    await h.flush()
    h.state.openGenerator('identity_back')
    await h.flush()
    assert.equal(h.state.generateForm.outfit_variant_id, null)
    assert.equal(h.state.canCreate.value, false)
    h.state.generateForm.outfit_variant_id = 52
    assert.equal(h.state.canCreate.value, true)
    h.route.query.outfit_variant_id = '51'
    h.state.openGenerator('identity_side')
    await h.flush()
    assert.equal(h.state.generateForm.outfit_variant_id, 51)
    assert.equal(h.state.canCreate.value, true)

    await h.state.quickChangeOutfit(52)
    assert.equal(h.state.isSelectedOutfitDraft.value, true)
    h.state.confirmSelectedDraftOutfit()
    assert.ok(h.events.some((ev) => ev[0] === 'approveOutfit' && ev[1] === 52))
  } finally {
    h.close()
  }
})

test('要求编辑画布的工具不猜脸图作为画布；明确选择后才能提交', async () => {
  const h = harness()
  try {
    h.props.tools[1].capabilities.reference_images = { max_images: 2, requires_canvas: true, transport: 'multipart' }
    await h.flush()
    h.state.openGenerator('identity_side')
    h.state.generateForm.tool_preset_id = 2
    await h.flush()
    assert.equal(h.state.autoSource.value.id, 1)
    assert.equal(h.state.generateForm.canvas_asset_id, null)
    assert.equal(h.state.canCreate.value, false)
    h.state.generateForm.canvas_asset_id = 1
    assert.equal(h.state.canCreate.value, true)
    assert.equal(h.state.requestPayload().canvas_asset_id, 1)
  } finally {
    h.close()
  }
})

test('目录读取失败时不悄悄回退硬编码创作类别，刷新后可恢复', async () => {
  const h = harness()
  try {
    await h.flush()
    const list = h.api.listReferenceCategories
    h.api.listReferenceCategories = async () => { throw new Error('offline') }
    await h.state.refresh()
    assert.equal(h.state.catalogFailed.value, true)
    assert.deepEqual(h.state.categories.value, [])
    h.api.listReferenceCategories = list
    await h.state.refresh()
    assert.equal(h.state.catalogFailed.value, false)
    assert.deepEqual(h.state.categories.value, ['character', 'scene', 'prop'])
  } finally {
    h.close()
  }
})

test('自动脸图和手选来源排除没有对象地址的素材，ComfyUI 容量受 reference_slots 限制', async () => {
  const h = harness()
  try {
    h.props.assets = [asset(4, { object_id: null, object_url: null }), asset(2), asset(3)]
    h.props.tools[1].provider = 'comfyui'
    h.props.tools[1].bindings = {
      bindings: [{ source: 'render.width' }, { source: 'render.height' }],
      reference_slots: [{ node_id: '1' }],
    }
    await h.flush()
    h.state.openGenerator('identity_side')
    await h.flush()
    assert.equal(h.state.autoSource.value.id, 3)
    assert.deepEqual(h.state.sourceOptions.value.map((item) => item.id), [2, 3])
    h.state.generateForm.tool_preset_id = 2
    h.state.generateForm.source_mode = 'manual'
    h.state.generateForm.source_asset_ids = [2, 3]
    assert.equal(h.state.imageCapacity.value, 1)
    assert.equal(h.state.canCreate.value, false)
    h.state.generateForm.source_asset_ids = [2]
    assert.equal(h.state.canCreate.value, true)
  } finally {
    h.close()
  }
})

test('由编辑工具切换到普通工具时，隐藏画布不占容量也不提交', async () => {
  const h = harness()
  try {
    h.props.tools[1].capabilities.reference_images.requires_canvas = true
    await h.flush()
    h.state.openGenerator('identity_side')
    await h.flush()
    h.state.generateForm.tool_preset_id = 2
    h.state.generateForm.canvas_asset_id = 1
    assert.equal(h.state.requestPayload().canvas_asset_id, 1)
    h.state.generateForm.tool_preset_id = 1
    h.state.configurationChanged()
    await h.flush()
    assert.equal(h.state.canCreate.value, true)
    assert.equal(h.state.requestPayload().canvas_asset_id, null)
  } finally {
    h.close()
  }
})

test('批量上传中途失败立即刷新成功素材，重试仅提交剩余文件', async () => {
  const h = harness()
  try {
    await h.flush()
    h.state.openUpload('identity_full_body')
    h.state.selectedFiles.value = [
      new File(['first'], 'first.png', { type: 'image/png' }),
      new File(['second'], 'second.png', { type: 'image/png' }),
    ]
    const upload = h.visualApi.uploadVisualAsset
    let failed = false
    h.visualApi.uploadVisualAsset = async (projectId, form) => {
      if (form.get('file').name === 'second.png' && !failed) {
        failed = true
        throw new Error('temporary failure')
      }
      return upload(projectId, form)
    }
    await h.state.saveUpload()
    assert.equal(h.state.uploadDialog.value, true)
    assert.deepEqual(h.state.selectedFiles.value.map((file) => file.name), ['second.png'])
    assert.ok(h.events.some((event) => event[0] === 'changed'))
    await h.state.saveUpload()
    assert.deepEqual(h.calls.upload.map((call) => call.form.get('file').name), ['first.png', 'second.png'])
    assert.equal(h.state.uploadDialog.value, false)
  } finally {
    h.close()
  }
})

test('批量弹窗冻结打开时的项目和剧本上下文，晚到任务不串入新项目', async () => {
  const h = harness()
  try {
    h.props.scriptId = 7
    await h.flush()
    h.state.openBatchGenerator()
    assert.equal(h.state.batchContext.value.projectId, 1)
    assert.equal(h.state.batchContext.value.scriptId, 7)
    assert.equal(h.state.batchContext.value.scenes.length, 1)
    assert.equal(h.state.batchContext.value.propsList.length, 1)
    h.props.projectId = 2
    h.props.scriptId = 8
    await h.flush()
    const created = [{ id: 91, project_id: 1, entity_type: 'character', character_id: 11, scene_id: null, prop_id: null, status: 'pending' }]
    h.state.batchSubmitted(created)
    assert.equal(h.state.tasks.value.some((task) => task.id === 91), false)
    assert.ok(h.events.some((event) => event[0] === 'task' && event[1].id === 91 && event[2] === 7))
    assert.equal(h.state.batchContext.value.projectId, 1)
  } finally {
    h.close()
  }
})

test('批量生成阶段复用素材库订阅，跨项目切换仍更新原批次，关闭后不停止后台任务', async () => {
  const h = harness()
  try {
    await h.flush()
    h.state.openBatchGenerator()
    const task = {
      id: 92,
      project_id: 1,
      entity_type: 'character',
      character_id: 11,
      scene_id: null,
      prop_id: null,
      status: 'pending',
      progress: { completed: 0, failed: 0, total: 2 },
      candidates: [],
    }
    const job = h.makeJob(task, { id: 5092, status: 'queued' })
    h.taskSnapshots.set(92, task)
    h.jobList.unshift(job)
    h.state.batchSubmitted([task], [job])
    assert.equal(h.eventSources.length, 1)
    assert.equal(h.eventSources[0].url, '/api/jobs/5092/events')
    assert.equal(h.state.batchContext.value.taskUpdates[0].status, 'pending')
    h.props.projectId = 2
    await h.flush()
    assert.equal(h.eventSources[0].closed, false)
    h.taskSnapshots.set(92, { ...task, status: 'running', progress: { completed: 1, failed: 0, total: 2 } })
    h.eventSources[0].emitEvent('status', { status: 'running', attempt: 1 }, 1)
    h.eventSources[0].emitEvent(
      'progress',
      { task_id: 92, run_id: 921, candidate_index: 1, role: 'identity_face', error_code: null, progress: { completed: 1, failed: 0, total: 2 } },
      2,
    )
    await h.flush()
    assert.equal(h.state.batchContext.value.taskUpdates[0].status, 'running')
    assert.equal(h.state.tasks.value.some((item) => item.id === 92), false)
    h.state.receiveTask({ ...task, project_id: 2, status: 'succeeded' }, null)
    assert.equal(h.state.batchContext.value.taskUpdates[0].status, 'running')
    h.state.batchContext.value = null
    h.taskSnapshots.set(92, { ...task, status: 'succeeded', progress: { completed: 2, failed: 0, total: 2 } })
    h.eventSources[0].emitEvent('done', { ...job, status: 'succeeded' }, 2)
    await h.flush()
    assert.ok(h.events.some((event) => event[0] === 'task' && event[1].id === 92 && event[1].status === 'succeeded'))
  } finally {
    h.close()
  }
})

test('回退修改后提交新一批保留原批次订阅和实时进度', async () => {
  const h = harness()
  try {
    await h.flush()
    h.state.openBatchGenerator()
    const first = {
      id: 93,
      project_id: 1,
      entity_type: 'character',
      character_id: 11,
      scene_id: null,
      prop_id: null,
      status: 'pending',
      progress: { completed: 0, failed: 0, total: 2 },
      candidates: [],
    }
    const second = { ...first, id: 94 }
    const job93 = h.makeJob(first, { id: 5093, status: 'queued' })
    const job94 = h.makeJob(second, { id: 5094, status: 'queued' })
    h.taskSnapshots.set(93, first)
    h.taskSnapshots.set(94, second)
    h.jobList.unshift(job93, job94)
    h.state.batchSubmitted([first], [job93])
    h.state.batchSubmitted([second], [job94])
    assert.deepEqual(h.state.batchContext.value.taskUpdates.map((task) => task.id).sort(), [93, 94])
    h.taskSnapshots.set(93, { ...first, status: 'succeeded', progress: { completed: 2, failed: 0, total: 2 } })
    h.eventSources[0].emitEvent('done', { ...job93, status: 'succeeded' }, 1)
    h.taskSnapshots.set(94, { ...second, status: 'running', progress: { completed: 1, failed: 0, total: 2 } })
    h.eventSources[1].emitEvent('status', { status: 'running', attempt: 1 }, 1)
    await h.flush()
    assert.equal(h.state.batchContext.value.taskUpdates.find((task) => task.id === 93).status, 'succeeded')
    assert.equal(h.state.batchContext.value.taskUpdates.find((task) => task.id === 94).status, 'running')
    h.props.projectId = 2
    await h.flush()
    assert.equal(h.eventSources[1].closed, false)
  } finally {
    h.close()
  }
})

test('刷新页面后自动通过 /api/jobs 恢复运行中参考图任务进度，支持暂停与续跑切换新 Job', async () => {
  const h = harness()
  try {
    const runningTask = referenceTask(105, 11, {
      entity_type: 'character',
      status: 'running',
      selected_roles: ['identity_face'],
      progress: { completed: 0, failed: 0, total: 2 },
    })
    const activeJob = h.makeJob(runningTask, { id: 5105, status: 'running' })
    h.setTasks([runningTask])
    h.jobList.unshift(activeJob)
    await h.state.refresh()
    await h.flush()
    assert.equal(h.eventSources.length, 1)
    assert.equal(h.eventSources[0].url, '/api/jobs/5105/events')

    h.taskSnapshots.set(105, { ...runningTask, progress: { completed: 1, failed: 0, total: 2 } })
    h.eventSources[0].emitEvent(
      'progress',
      { task_id: 105, run_id: 1051, candidate_index: 1, role: 'identity_face', error_code: null, progress: { completed: 1, failed: 0, total: 2 } },
      1,
    )
    await h.flush()
    assert.equal(h.state.tasks.value.find((item) => item.id === 105).progress.completed, 1)

    h.taskSnapshots.set(105, { ...runningTask, status: 'suspended', progress: { completed: 1, failed: 0, total: 2 } })
    await h.state.taskAction(h.state.tasks.value.find((item) => item.id === 105), false)
    assert.deepEqual(h.calls.suspendedJobs, [5105])
    assert.equal(h.state.tasks.value.find((item) => item.id === 105).status, 'suspended')

    await h.state.taskAction(h.state.tasks.value.find((item) => item.id === 105), true)
    await h.flush()
    assert.deepEqual(h.calls.continued, [105])
    assert.equal(h.eventSources.at(-1).url, '/api/jobs/6001/events')
  } finally {
    h.close()
  }
})

test('快速选图默认最新记录，切历史和重开都不自动选图片', async () => {
  const h = harness({ reference_category: 'scene', scene_id: '21' })
  try {
    h.setTasks([
      referenceTask(82, 21),
      referenceTask(81, 21),
      referenceTask(999, 21, { project_id: 2 }),
      referenceTask(998, 23),
    ])
    await prepareQuickPicker(h)
    assert.equal(h.state.selectedSceneScope.value, 0)
    assert.equal(h.state.selectedTaskId.value, 82)
    assert.equal(h.state.quickSelectedImageKey.value, null)
    assert.deepEqual(h.state.quickCandidates.value.map((item) => item.target.id), [820])
    await h.state.quickChangeTask(81)
    await h.flush()
    assert.equal(h.route.query.reference_task_id, '81')
    h.state.quickSelectImage('image-810')
    assert.equal(h.state.quickSelectedImageKey.value, 'image-810')
    h.state.closeQuickPicker()
    h.state.openQuickPicker()
    await h.flush()
    assert.equal(h.state.selectedTaskId.value, 82)
    assert.equal(h.state.quickSelectedImageKey.value, null)
    await h.state.confirmQuickImage()
    assert.deepEqual(h.calls.approved, [])
  } finally {
    h.close()
  }
})

test('快速选图只显示当前对象的有效用途，隔离跨项目、归档和历史控制图', async () => {
  const h = harness({ reference_category: 'scene', scene_id: '21' })
  try {
    const sceneAsset = (id, extra = {}) =>
      asset(id, { entity_type: 'scene', scene_id: 21, role: 'scene_master', ...extra })
    h.props.assets = [
      sceneAsset(10, { status: 'draft' }),
      sceneAsset(11),
      sceneAsset(13, { project_id: 2 }),
      sceneAsset(14, { scene_id: 23 }),
      sceneAsset(15, { role: 'depth' }),
      sceneAsset(16, { status: 'archived' }),
    ]
    await prepareQuickPicker(h)
    assert.deepEqual(h.state.quickAssets.value.map((item) => item.target.id), [11, 10])
    assert.equal(h.state.quickAssets.value[0].canApprove, false)
    assert.equal(h.state.quickAssets.value[1].canApprove, true)
  } finally {
    h.close()
  }
})

test('场景草稿确认后进入下一个空场景，仍可继续查看已有参考图的场景', async () => {
  const h = harness({ reference_category: 'scene', scene_id: '21', script_id: '101' })
  try {
    h.props.scriptId = 101
    h.props.scenes.push(sceneFixture(23), sceneFixture(24))
    h.props.assets = [
      asset(10, { entity_type: 'scene', scene_id: 21, role: 'scene_master', status: 'draft' }),
      asset(11, { entity_type: 'scene', scene_id: 24, role: 'scene_master' }),
    ]
    await prepareQuickPicker(h)
    assert.equal(h.state.quickSelectedImageKey.value, null)
    await h.state.confirmQuickImage('asset-10')
    await h.flush()
    assert.deepEqual(h.calls.assetStatuses, [{ id: 10, status: 'approved' }])
    assert.equal(h.state.quickDialog.value, true)
    assert.equal(h.state.selectedOwnerKey.value, 'scene:23')
    assert.equal(h.state.quickSelectedImageKey.value, null)
    assert.equal(h.state.quickAssets.value.length, 0)
    assert.equal(h.route.query.scene_id, '23')
    assert.equal(h.route.query.script_id, '101')
    await h.state.moveQuickOwner(1)
    await h.flush()
    assert.equal(h.state.selectedOwnerKey.value, 'scene:24')
    assert.equal(h.state.quickAssets.value[0].approved, true)
    await h.state.moveQuickOwner(-1)
    await h.state.moveQuickOwner(-1)
    await h.flush()
    assert.equal(h.state.quickAssets.value[0].approved, true)
    assert.equal(h.state.quickOwners.value[0].approvedCount, 1)
    h.props.assets = h.props.assets.map((item) => ({ ...item, status: 'approved' }))
    await h.flush()
    await h.state.refresh()
    await h.flush()
    assert.equal(h.state.selectedOwnerKey.value, 'scene:21')
    assert.equal(h.state.quickAssets.value[0].approved, true)
  } finally {
    h.close()
  }
})

test('场景候选确认后进入下一场景，刷新不回退原对象', async () => {
  const h = harness({ reference_category: 'scene', scene_id: '21' })
  try {
    h.props.scenes.push(sceneFixture(23))
    h.setTasks([referenceTask(90, 21), referenceTask(91, 23)])
    await prepareQuickPicker(h)
    h.state.quickSelectImage('image-900')
    await h.state.confirmQuickImage()
    await h.flush()
    assert.deepEqual(h.calls.approved, [900])
    assert.equal(h.state.selectedOwnerKey.value, 'scene:23')
    assert.deepEqual(h.state.quickCandidates.value.map((item) => item.target.id), [910])
    await h.state.refresh()
    await h.flush()
    assert.equal(h.state.selectedOwnerKey.value, 'scene:23')
    h.state.closeQuickPicker()
    h.state.openQuickPicker()
    await h.flush()
    assert.equal(h.state.selectedOwnerKey.value, 'scene:23')
    assert.equal(h.state.quickSelectedImageKey.value, null)
  } finally {
    h.close()
  }
})

test('人物确认后停留，可继续确认其他视角，造型标签完整且未知用途不可选', async () => {
  const h = harness()
  try {
    h.props.characters.push({ id: 12, label: '其他人物' })
    h.setTasks([
      referenceTask(100, 11, {
        entity_type: 'character',
        outfit_variant_id: 51,
        selected_roles: ['identity_face', 'identity_full_body', 'unknown_role'],
      }),
    ])
    await prepareQuickPicker(h)
    assert.deepEqual(h.state.quickCandidates.value.map((item) => item.target.id), [1000, 1001])
    assert.equal(h.state.quickCandidates.value[0].applicability, null)
    assert.equal(h.state.quickCandidates.value[1].applicability, '旅行装 · v1 · 围巾')
    h.state.quickSelectImage('image-1002')
    assert.equal(h.state.quickSelectedImageKey.value, null)
    h.state.quickSelectImage('image-1000')
    await h.state.confirmQuickImage()
    await h.flush()
    assert.equal(h.state.selectedOwnerKey.value, 'character:11')
    assert.equal(h.state.quickSelectedImageKey.value, null)
    assert.equal(h.state.quickCandidates.value[0].approved, true)
    assert.equal(h.state.quickCandidates.value[0].canApprove, false)
    h.state.quickSelectImage('image-1001')
    await h.state.confirmQuickImage()
    await h.flush()
    assert.equal(h.state.selectedOwnerKey.value, 'character:11')
    assert.deepEqual(h.calls.approved, [1000, 1001])
    await h.state.moveQuickOwner(1)
    await h.flush()
    assert.equal(h.state.selectedOwnerKey.value, 'character:12')
  } finally {
    h.close()
  }
})

test('快速选图按人物造型隔离身体候选与素材，脸部共用且各造型可连续切换确认', async () => {
  const h = harness()
  try {
    h.props.outfits.push({ id: 52, character_id: 11, name: '旅行装', version: 1, accessories: ['胸针'], status: 'approved' })
    h.props.assets = [
      asset(1),
      asset(2, { role: 'identity_full_body', outfit_variant_id: 51 }),
      asset(3, { role: 'identity_full_body', outfit_variant_id: 52 }),
      asset(4, { role: 'identity_side', outfit_variant_id: null }),
    ]
    h.setTasks([
      referenceTask(100, 11, { entity_type: 'character', selected_roles: ['identity_face'] }),
      referenceTask(101, 11, { entity_type: 'character', outfit_variant_id: 51, selected_roles: ['identity_full_body', 'identity_side'] }),
      referenceTask(102, 11, { entity_type: 'character', outfit_variant_id: 52, selected_roles: ['identity_full_body'] }),
    ])
    await prepareQuickPicker(h)
    await h.state.quickChangeOutfit(51)
    await h.flush()
    assert.equal(h.state.selectedTaskId.value, 101)
    assert.equal(h.route.query.reference_outfit_id, '51')
    assert.deepEqual(h.state.scopedTasks.value.map((task) => task.id), [101, 100])
    assert.deepEqual(h.state.quickCandidates.value.map((item) => item.target.id), [1010, 1011])
    assert.deepEqual(h.state.quickAssets.value.map((item) => item.target.id).sort(), [1, 2])
    assert.equal(h.state.outfitScopeOptions.value[1].label, '旅行装 · v1 · 胸针')
    await h.state.confirmQuickImage('image-1020')
    assert.deepEqual(h.calls.approved, [])
    await h.state.confirmQuickImage('image-1010')
    await h.flush()
    assert.equal(h.state.selectedOutfitScope.value, 51)
    assert.equal(h.state.outfitScopeOptions.value[0].approvedCount, 1)
    assert.equal(h.state.outfitScopeOptions.value[1].approvedCount, 1)
    await h.state.moveQuickOutfit(1)
    await h.flush()
    assert.equal(h.state.selectedOutfitScope.value, 52)
    assert.equal(h.state.selectedTaskId.value, 102)
    assert.deepEqual(h.state.quickAssets.value.map((item) => item.target.id).sort(), [1, 3])
    await h.state.confirmQuickImage('image-1020')
    await h.flush()
    assert.equal(h.state.selectedOutfitScope.value, 52)
    assert.deepEqual(h.calls.approved, [1010, 1020])
    assert.equal(h.state.availableAssets.value.filter((item) => item.status === 'approved' && item.role === 'identity_full_body').length, 2)
    await h.state.quickChangeTask(100)
    await h.flush()
    assert.deepEqual(h.state.quickCandidates.value.map((item) => item.target.id), [1000])
    await h.state.confirmQuickImage('image-1000')
    await h.flush()
    assert.equal(h.state.selectedOutfitScope.value, 52)
    await h.state.quickChangeOutfit(0)
    await h.flush()
    assert.equal(h.state.quickAssets.value.filter((item) => item.applicability).length, 1)
    assert.equal(h.state.quickAssets.value.find((item) => item.target.id === 4).applicability, 'referenceLibrary.anyOutfit')
    await h.state.quickChangeOutfit(-1)
    await h.flush()
    assert.equal(h.state.quickAssets.value.filter((item) => item.approved).length, 4)
    assert.equal(h.route.query.reference_outfit_id, undefined)
  } finally {
    h.close()
  }
})

test('造型深链接保留筛选，选图时不能切造型，切人物重置范围，缺失造型不误确认', async () => {
  const h = harness({ character_id: '11', reference_outfit_id: '51' })
  try {
    h.props.characters.push({ id: 12, label: '其他人物' })
    h.props.outfits.push({ id: 52, character_id: 11, name: '雨衣', version: 1, accessories: [], status: 'approved' })
    h.setTasks([referenceTask(101, 11, { entity_type: 'character', outfit_variant_id: 51, selected_roles: ['identity_side'] })])
    await prepareQuickPicker(h)
    assert.equal(h.state.selectedOutfitScope.value, 51)
    const original = h.api.approveReferenceImage
    let resolve
    h.api.approveReferenceImage = async (id) => {
      await new Promise((done) => { resolve = done })
      return original(id)
    }
    const pending = h.state.confirmQuickImage('image-1010')
    await h.flush()
    await h.state.quickChangeOutfit(52)
    await h.state.moveQuickOutfit(1)
    assert.equal(h.state.selectedOutfitScope.value, 51)
    resolve()
    await pending
    await h.flush()
    assert.equal(h.state.selectedOutfitScope.value, 51)
    await h.state.refresh()
    await h.flush()
    assert.equal(h.state.selectedOutfitScope.value, 51)
    h.state.openGenerator('identity_back')
    await h.flush()
    assert.equal(h.state.generateForm.outfit_variant_id, 51)
    await h.state.quickChangeOwner('character:12')
    await h.flush()
    assert.equal(h.state.selectedOutfitScope.value, -1)
    assert.equal(h.route.query.reference_outfit_id, undefined)
    h.route.query = { project_id: '1', character_id: '11', reference_outfit_id: '999' }
    await h.flush()
    assert.equal(h.state.locationUnavailable.value, true)
    await h.state.confirmQuickImage('asset-1')
    assert.equal(h.calls.assetStatuses.length, 0)
  } finally {
    h.close()
  }
})

test('批量提交后保留当前造型定位，优先同造型身体任务，不跳到其它造型', async () => {
  const h = harness({ character_id: '11', reference_outfit_id: '51' })
  try {
    h.props.outfits.push({ id: 52, character_id: 11, name: '雨衣', version: 1, accessories: [], status: 'approved' })
    h.setTasks([referenceTask(201, 11, { entity_type: 'character', outfit_variant_id: 51, selected_roles: ['identity_side'] })])
    await prepareQuickPicker(h)
    h.state.batchSubmitted([referenceTask(301, 11, { entity_type: 'character', outfit_variant_id: 52, selected_roles: ['identity_side'] })])
    await h.flush()
    assert.equal(h.state.selectedTaskId.value, 201)
    assert.equal(h.state.selectedOutfitScope.value, 51)
    assert.equal(h.state.locationUnavailable.value, false)
    h.state.batchSubmitted([
      referenceTask(401, 11, { entity_type: 'character', selected_roles: ['identity_face'] }),
      referenceTask(402, 11, { entity_type: 'character', outfit_variant_id: 51, selected_roles: ['identity_full_body'] }),
      referenceTask(403, 11, { entity_type: 'character', outfit_variant_id: 52, selected_roles: ['identity_full_body'] }),
    ])
    await h.flush()
    assert.equal(h.state.selectedTaskId.value, 402)
    assert.equal(h.route.query.reference_outfit_id, '51')
    assert.equal(h.route.query.reference_task_id, '402')
  } finally {
    h.close()
  }
})

test('物品确认后自动前进，最后对象停留提示，不循环或跨类别', async () => {
  const h = harness({ reference_category: 'prop', prop_id: '22' })
  try {
    h.props.propsList.push(propFixture(25))
    h.props.assets = [
      asset(10, { entity_type: 'prop', prop_id: 22, role: 'prop_reference', status: 'draft' }),
      asset(11, { entity_type: 'prop', prop_id: 25, role: 'prop_reference', status: 'draft' }),
    ]
    await prepareQuickPicker(h)
    h.state.quickSelectImage('asset-10')
    await h.state.confirmQuickImage()
    await h.flush()
    assert.equal(h.state.selectedOwnerKey.value, 'prop:25')
    h.state.quickSelectImage('asset-11')
    await h.state.confirmQuickImage()
    await h.flush()
    assert.equal(h.state.quickReachedEnd.value, true)
    assert.equal(h.state.selectedOwnerKey.value, 'prop:25')
    await h.state.moveQuickOwner(1)
    assert.equal(h.state.selectedOwnerKey.value, 'prop:25')
    assert.equal(h.state.category.value, 'prop')
    h.state.quickSelectImage('asset-11')
    await h.state.confirmQuickImage()
    assert.equal(h.calls.assetStatuses.length, 2)
  } finally {
    h.close()
  }
})

test('直接确认图片时禁止重复、切换和关闭；失败保留所选图片，重试成功才前进', async () => {
  const h = harness({ reference_category: 'scene', scene_id: '21' })
  try {
    h.props.scenes.push(sceneFixture(23))
    h.setTasks([referenceTask(100, 21)])
    await prepareQuickPicker(h)
    const original = h.api.approveReferenceImage
    let reject
    let requests = 0
    h.api.approveReferenceImage = () => {
      requests++
      return new Promise((_resolve, fail) => { reject = fail })
    }
    const pending = h.state.confirmQuickImage('image-1000')
    await h.flush()
    assert.equal(h.state.quickConfirming.value, true)
    await h.state.confirmQuickImage('image-1000')
    h.state.closeQuickPicker()
    await h.state.quickChangeCategory('prop')
    await h.state.quickChangeOwner('scene:23')
    await h.state.moveQuickOwner(1)
    assert.equal(requests, 1)
    assert.equal(h.state.quickDialog.value, true)
    assert.equal(h.state.selectedOwnerKey.value, 'scene:21')
    reject(new Error('temporary failure'))
    await pending
    await h.flush()
    assert.equal(h.state.quickConfirming.value, false)
    assert.equal(h.state.quickSelectedImageKey.value, 'image-1000')
    assert.equal(h.state.selectedOwnerKey.value, 'scene:21')
    h.api.approveReferenceImage = original
    await h.state.confirmQuickImage()
    await h.flush()
    assert.equal(h.state.selectedOwnerKey.value, 'scene:23')
    assert.deepEqual(h.calls.approved, [1000])
  } finally {
    h.close()
  }
})

test('图片按钮直接确认指定候选，不确认先前选中的图片，也不接受其他对象或未知用途', async () => {
  const h = harness()
  try {
    h.setTasks([
      referenceTask(100, 11, {
        entity_type: 'character',
        selected_roles: ['identity_face', 'identity_full_body', 'unknown_role'],
      }),
    ])
    await prepareQuickPicker(h)
    await h.state.confirmQuickImage('image-1002')
    await h.state.confirmQuickImage('image-9999')
    assert.deepEqual(h.calls.approved, [])
    assert.equal(h.state.quickSelectedImageKey.value, null)
    h.state.quickSelectImage('image-1000')
    await h.state.confirmQuickImage('image-1001')
    await h.flush()
    assert.deepEqual(h.calls.approved, [1001])
    assert.equal(h.state.selectedOwnerKey.value, 'character:11')
    assert.equal(h.state.quickCandidates.value[0].approved, false)
    assert.equal(h.state.quickCandidates.value[1].approved, true)
    await h.state.confirmQuickImage('image-1001')
    assert.deepEqual(h.calls.approved, [1001])
  } finally {
    h.close()
  }
})

test('同用途候选跨记录互斥确认，旧图可再次直接确认且不会重复转存', async () => {
  const h = harness()
  try {
    h.props.assets = []
    const first = referenceTask(100, 11, { entity_type: 'character', selected_roles: ['identity_face'] })
    const second = referenceTask(101, 11, { entity_type: 'character', selected_roles: ['identity_face'] })
    h.setTasks([first, second])
    await prepareQuickPicker(h)
    await h.state.quickChangeTask(100)
    await h.flush()
    await h.state.confirmQuickImage('image-1000')
    await h.flush()
    const originalId = first.candidates[0].roles.identity_face.images[0].promoted_asset_id
    await h.state.quickChangeTask(101)
    await h.flush()
    await h.state.confirmQuickImage('image-1010')
    await h.flush()
    assert.equal(h.state.quickOwners.value[0].approvedCount, 1)
    await h.state.quickChangeTask(100)
    await h.flush()
    assert.equal(h.state.quickCandidates.value[0].approved, false)
    assert.equal(h.state.quickCandidates.value[0].canApprove, true)
    await h.state.confirmQuickImage('image-1000')
    await h.flush()
    assert.equal(first.candidates[0].roles.identity_face.images[0].promoted_asset_id, originalId)
    assert.deepEqual(h.calls.approved, [1000, 1010, 1000])
    assert.equal(h.state.quickAssets.value.filter((item) => item.approved).length, 1)
    assert.equal(h.state.quickAssets.value.length, 2)
    h.props.assets = h.state.availableAssets.value.map((item) => ({ ...item }))
    await h.flush()
    h.state.closeQuickPicker()
    h.state.openQuickPicker()
    await h.flush()
    assert.equal(h.state.quickCandidates.value[0].approved, false)
    assert.equal(h.state.quickCandidates.value[0].canApprove, true)
  } finally {
    h.close()
  }
})

test('身体图确认只撤回同用途同造型的旧图，不改变脸部、其他视角或其他造型', async () => {
  const h = harness()
  try {
    h.props.assets = [
      asset(1),
      asset(2, { role: 'identity_full_body', outfit_variant_id: 51 }),
      asset(3, { role: 'identity_side', outfit_variant_id: 51 }),
      asset(4, { role: 'identity_full_body', outfit_variant_id: 52 }),
      asset(5, { role: 'identity_full_body', outfit_variant_id: null }),
    ]
    h.setTasks([referenceTask(100, 11, { entity_type: 'character', outfit_variant_id: 51, selected_roles: ['identity_full_body'] })])
    await prepareQuickPicker(h)
    await h.state.confirmQuickImage('image-1000')
    await h.flush()
    assert.equal(h.state.quickAssets.value.find((item) => item.key === 'asset-2').approved, false)
    for (const id of [1, 3, 4, 5]) {
      assert.equal(h.state.quickAssets.value.find((item) => item.key === `asset-${id}`).approved, true)
    }
  } finally {
    h.close()
  }
})

test('确认上传草稿会把旧生成图退回可确认候选，主页面和弹窗共享当前状态', async () => {
  const h = harness()
  try {
    const task = referenceTask(100, 11, { entity_type: 'character', selected_roles: ['identity_face'] })
    task.candidates[0].roles.identity_face.images[0].promoted_asset_id = 10
    task.candidates[0].roles.identity_face.images[0].promoted_asset_status = 'approved'
    h.props.assets = [asset(10), asset(11, { status: 'draft' })]
    h.setTasks([task])
    await prepareQuickPicker(h)
    await h.state.confirmQuickImage('asset-11')
    await h.flush()
    assert.equal(h.state.quickCandidates.value[0].approved, false)
    assert.equal(h.state.quickCandidates.value[0].canApprove, true)
    assert.equal(h.state.referenceImageStatus(task.candidates[0].roles.identity_face.images[0]), 'draft')
    assert.equal(h.state.quickAssets.value.find((item) => item.key === 'asset-10').approved, false)
  } finally {
    h.close()
  }
})

test('切项目关闭并重置弹窗，旧确认响应不能污染新项目或触发自动前进', async () => {
  const h = harness({ reference_category: 'scene', scene_id: '21' })
  try {
    h.setTasks([referenceTask(100, 21)])
    await prepareQuickPicker(h)
    h.state.quickSelectImage('image-1000')
    let resolve
    h.api.approveReferenceImage = () => new Promise((done) => { resolve = done })
    const pending = h.state.confirmQuickImage()
    h.props.projectId = 2
    h.route.query = { project_id: '2' }
    await h.flush()
    assert.equal(h.state.quickDialog.value, false)
    assert.equal(h.state.quickSelectedImageKey.value, null)
    await h.state.quickChangeCategory('character')
    h.state.openQuickPicker()
    await h.flush()
    const key = h.state.selectedOwnerKey.value
    h.events.length = 0
    resolve(asset(11000, { entity_type: 'scene', scene_id: 21, role: 'scene_master' }))
    await pending
    await h.flush()
    assert.equal(h.state.quickDialog.value, true)
    assert.equal(h.state.selectedOwnerKey.value, key)
    assert.equal(h.state.quickAssets.value.length, 0)
    assert.equal(h.events.some((event) => event[0] === 'changed'), false)
  } finally {
    h.close()
  }
})

test('切剧本上下文关闭弹窗；重新打开后旧确认不能清除新选择或锁定状态', async () => {
  const h = harness({ reference_category: 'scene', scene_id: '21' })
  try {
    h.props.scriptId = 101
    h.props.scenes.push(sceneFixture(23))
    h.setTasks([referenceTask(100, 21)])
    h.props.assets = [asset(11, { entity_type: 'scene', scene_id: 23, role: 'scene_master', status: 'draft' })]
    await prepareQuickPicker(h)
    h.state.quickSelectImage('image-1000')
    let resolve
    h.api.approveReferenceImage = () => new Promise((done) => { resolve = done })
    const pending = h.state.confirmQuickImage()
    h.props.scriptId = 202
    await h.flush()
    assert.equal(h.state.quickDialog.value, false)
    assert.equal(h.state.quickConfirming.value, false)
    await h.state.quickChangeOwner('scene:23')
    h.state.openQuickPicker()
    await h.flush()
    h.state.quickSelectImage('asset-11')
    resolve(asset(11000, { entity_type: 'scene', scene_id: 21, role: 'scene_master' }))
    await pending
    await h.flush()
    assert.equal(h.state.selectedOwnerKey.value, 'scene:23')
    assert.equal(h.state.quickSelectedImageKey.value, 'asset-11')
    assert.equal(h.state.quickConfirming.value, false)
    assert.equal(h.route.query.script_id, '202')
  } finally {
    h.close()
  }
})
