const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const Module = require('node:module')
const test = require('node:test')
const vue = require('vue')
const { parse, compileScript } = require('@vue/compiler-sfc')
const ts = require('typescript')
const { createSrcLoader } = require('./helpers/ts-runtime.cjs')

const SRC_ROOT = path.resolve(__dirname, '../src')

function compileSfcSetup(relPath, overrides = {}) {
  const absPath = path.join(SRC_ROOT, relPath)
  const { descriptor } = parse(fs.readFileSync(absPath, 'utf8'))
  const compiled = ts.transpileModule(compileScript(descriptor, { id: relPath }).content, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
    fileName: absPath,
  }).outputText
  const runtime = new Module(absPath, module)
  runtime.filename = absPath
  runtime.paths = module.paths
  runtime.require = (id) => {
    if (Object.hasOwn(overrides, id)) return overrides[id]
    if (id === 'vue') return overrides.vue ?? vue
    if (id === 'pinia') {
      return overrides.pinia ?? { defineStore: (_name, setup) => setup, storeToRefs: (store) => store }
    }
    return require(id)
  }
  runtime._compile(compiled, absPath)
  return runtime.exports.default
}

test('useAppSettingsStore 合并并发刷新并支持从服务端结果同步', async () => {
  let fetchCalls = 0
  let resolveFetch
  const pending = new Promise((resolve) => { resolveFetch = resolve })
  let singleton = null
  const loader = createSrcLoader({
    '@/api/settings': {
      getAppSettings: async () => {
        fetchCalls += 1
        return pending
      },
    },
    pinia: {
      defineStore: (_name, setup) => () => {
        if (!singleton) singleton = setup()
        return singleton
      },
    },
  })
  const { useAppSettingsStore } = loader.load('stores/appSettings.ts')
  const store = useAppSettingsStore()

  assert.equal(store.loaded.value, false)
  assert.equal(store.aiOutputLanguage.value, 'follow_ui')

  const p1 = store.ensureLoaded()
  const p2 = store.ensureLoaded()
  assert.equal(fetchCalls, 1)

  resolveFetch({ script_section_max_concurrency: 8, ai_output_language: 'en' })
  await Promise.all([p1, p2])
  assert.equal(store.loaded.value, true)
  assert.equal(store.loading.value, false)
  assert.equal(store.aiOutputLanguage.value, 'en')
  assert.equal(store.scriptSectionMaxConcurrency.value, 8)

  // 已加载后 ensureLoaded 不重复请求
  await store.ensureLoaded()
  assert.equal(fetchCalls, 1)

  store.syncFromServer({ script_section_max_concurrency: 12, ai_output_language: 'zh' })
  assert.equal(store.aiOutputLanguage.value, 'zh')
  assert.equal(store.scriptSectionMaxConcurrency.value, 12)
})

test('OutputLanguageSelect 实时反映全局默认与界面语言，并正确双向映射 null 与空字符串', async () => {
  const locale = vue.ref('zh')
  const aiOutputLanguage = vue.ref('follow_ui')
  let ensureLoadedCalls = 0
  let mountedHook = null

  const comp = compileSfcSetup('components/workspace/OutputLanguageSelect.vue', {
    vue: { ...vue, onMounted: (fn) => { mountedHook = fn } },
    pinia: { storeToRefs: (store) => store },
    'vue-i18n': {
      useI18n: () => ({
        locale,
        t: (key, params = {}) => (params.current ? `${key}:${params.current}` : key),
      }),
    },
    '@/stores/appSettings': {
      useAppSettingsStore: () => ({
        aiOutputLanguage,
        ensureLoaded: async () => { ensureLoadedCalls += 1 },
      }),
    },
  })

  const emitted = []
  const props = vue.reactive({
    modelValue: null,
    variant: 'compact',
    disabled: false,
    inheritedLanguage: null,
  })
  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (event, payload) => emitted.push([event, payload]),
      expose() {},
    }),
  )
  try {
    mountedHook?.()
    assert.equal(ensureLoadedCalls, 1)
    assert.equal(state.internalValue.value, '')
    assert.equal(state.globalDefaultOptionLabel.value, 'aiOutputLanguage.useGlobalDefault:aiOutputLanguage.names.zh')
    assert.equal(state.followUiOptionLabel.value, 'aiOutputLanguage.followUiWithCurrent:aiOutputLanguage.names.zh')
    // 全局默认已是 follow_ui 且无剧本语言差异时，隐藏重复的 follow_ui 选项
    assert.equal(state.showFollowUiOption.value, false)

    // 当前值为 follow_ui 时保留该选项以防下拉框显示裸值
    props.modelValue = 'follow_ui'
    assert.equal(state.showFollowUiOption.value, true)
    props.modelValue = null
    assert.equal(state.showFollowUiOption.value, false)

    // 传入与全局默认不同的 inheritedLanguage 时，默认项显示沿用本剧本上次语言且展示 follow_ui 选项
    props.inheritedLanguage = 'en'
    assert.equal(state.usesInheritedLanguage.value, true)
    assert.equal(state.globalDefaultOptionLabel.value, 'aiOutputLanguage.useInheritedLanguage:aiOutputLanguage.names.en')
    assert.equal(state.showFollowUiOption.value, true)

    // 传入与全局默认一致的 inheritedLanguage 时仍显示全局默认
    props.inheritedLanguage = 'zh'
    assert.equal(state.usesInheritedLanguage.value, false)
    assert.equal(state.globalDefaultOptionLabel.value, 'aiOutputLanguage.useGlobalDefault:aiOutputLanguage.names.zh')
    assert.equal(state.showFollowUiOption.value, false)
    props.inheritedLanguage = null

    // 切换界面语言到英文时，跟随界面的全局默认实时更新
    locale.value = 'en'
    assert.equal(state.globalDefaultOptionLabel.value, 'aiOutputLanguage.useGlobalDefault:aiOutputLanguage.names.en')
    assert.equal(state.followUiOptionLabel.value, 'aiOutputLanguage.followUiWithCurrent:aiOutputLanguage.names.en')
    assert.equal(state.showFollowUiOption.value, false)

    // 全局默认固定为中文时，即使界面语言为英文仍展示当前生效中文，并展示 follow_ui 选项
    aiOutputLanguage.value = 'zh'
    assert.equal(state.globalDefaultOptionLabel.value, 'aiOutputLanguage.useGlobalDefault:aiOutputLanguage.names.zh')
    assert.equal(state.showFollowUiOption.value, true)

    // 选择英文与恢复全局默认
    state.internalValue.value = 'en'
    assert.deepEqual(emitted.slice(-2), [['update:modelValue', 'en'], ['change', 'en']])
    props.modelValue = 'en'
    assert.equal(state.internalValue.value, 'en')

    state.internalValue.value = ''
    assert.deepEqual(emitted.slice(-2), [['update:modelValue', null], ['change', null]])
  } finally {
    scope.stop()
  }

  // 结构核查：compact 模式带前缀标签与 max-width: 100%，按 showFollowUiOption 去重，且禁用像素 flex-basis 防止纵向 flex 撑高
  const selectSrc = fs.readFileSync(path.join(SRC_ROOT, 'components/workspace/OutputLanguageSelect.vue'), 'utf8')
  assert.match(selectSrc, /#prefix/)
  assert.match(selectSrc, /aiOutputLanguage\.compactPrefix/)
  assert.match(selectSrc, /v-if="showFollowUiOption"/)
  assert.match(selectSrc, /max-width:\s*100%/)
  assert.doesNotMatch(selectSrc, /flex:\s*0\s+[01]\s+\d+px/)
})

test('各前端 API 统一透传 output_language 字段且不发送旧 prompt_language 字段', async () => {
  const requests = []
  const sseRequests = []
  const loader = createSrcLoader({
    '@/api/http': {
      request: async (url, options = {}) => {
        requests.push({
          url,
          body: typeof options.body === 'string' ? JSON.parse(options.body) : options.body,
        })
        return {}
      },
      buildRequestUrl: (url) => url,
    },
    '@/api/sse': {
      streamSse: async (options = {}) => {
        sseRequests.push(options)
      },
      parseSseJsonData: (frame) => JSON.parse(frame.data),
      ssePayloadToApiError: (payload, fallback) => new Error(payload?.message || fallback),
    },
  })

  const outlineApi = loader.load('api/outline.ts')
  const scriptsApi = loader.load('api/scripts.ts')
  const settingsApi = loader.load('api/settings.ts')
  const imageSpecsApi = loader.load('api/imageSpecs.ts')
  const referencesApi = loader.load('api/references.ts')

  await outlineApi.streamOutlineChat({
    threadId: 't1',
    message: 'hello',
    outputLanguage: 'en',
    onToken() {},
    onDone() {},
    onError() {},
  })
  assert.match(sseRequests.at(-1).body.request_id, /^[0-9a-f-]{36}$/)
  assert.deepEqual(sseRequests.at(-1).body, {
    request_id: sseRequests.at(-1).body.request_id,
    thread_id: 't1',
    message: 'hello',
    output_language: 'en',
  })

  await outlineApi.streamOutlineChat({
    threadId: 't1',
    message: 'follow global',
    outputLanguage: null,
    onToken() {},
    onDone() {},
    onError() {},
  })
  assert.match(sseRequests.at(-1).body.request_id, /^[0-9a-f-]{36}$/)
  assert.deepEqual(sseRequests.at(-1).body, {
    request_id: sseRequests.at(-1).body.request_id,
    thread_id: 't1',
    message: 'follow global',
  })

  await settingsApi.testScriptReviewRules(1, [], new AbortController().signal, 'zh')
  assert.equal(requests.at(-1).body.page_id, 1)
  assert.equal(requests.at(-1).body.output_language, 'zh')

  await outlineApi.extractCharactersFromOutline(1, { output_language: 'en' })
  assert.equal(requests.at(-1).body.output_language, 'en')

  await scriptsApi.generateScriptPlan(10, { output_language: 'en' })
  assert.equal(requests.at(-1).body.output_language, 'en')

  await scriptsApi.writeScriptPages(10, { output_language: 'zh' })
  assert.equal(requests.at(-1).body.output_language, 'zh')

  await scriptsApi.reviewScriptPages(10, { expected_pages:{1:{page_id:1,plan_version:1}}, output_language: 'follow_ui' })
  assert.equal(requests.at(-1).body.output_language, 'follow_ui')

  await imageSpecsApi.compileImageSpecs(10, { page_ids:[1], output_language: 'en' })
  assert.equal(requests.at(-1).body.output_language, 'en')
  assert.equal(Object.hasOwn(requests.at(-1).body, 'prompt_language'), false)

  await referencesApi.previewReferencePrompts(1, {
    entity_type: 'character',
    character_id: 2,
    roles: ['identity_face'],
    output_language: 'en',
  })
  assert.equal(requests.at(-1).body.output_language, 'en')

  await referencesApi.submitReferencePromptBatch(1, [], 'follow_ui')
  assert.equal(requests.at(-1).body.output_language, 'follow_ui')

  await referencesApi.createReferenceBatch(1, [], 'en')
  assert.equal(requests.at(-1).body.output_language, 'en')
})
