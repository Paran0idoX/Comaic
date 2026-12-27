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

function compileSfcSetup(relPath, stubs = {}) {
  const fullPath = path.join(SRC_ROOT, relPath)
  const { descriptor } = parse(fs.readFileSync(fullPath, 'utf8'))
  const compiled = ts.transpileModule(
    compileScript(descriptor, { id: `test-${path.basename(relPath)}` }).content,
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
  for (let i = 0; i < 6; i += 1) {
    await vue.nextTick()
    await new Promise(setImmediate)
  }
}

test('outlineUi 正确解析 tab、计算 80px 跟底阈值、校验 LLM 就绪与空项目人工确认中性态', () => {
  const loader = createSrcLoader()
  const outlineUi = loader.load('components/outline/outlineUi.ts')
  const stageStatus = loader.load('components/workspace/stageStatus.ts')

  // ?tab= 解析与回退
  assert.equal(outlineUi.parseOutlineTab('outline'), 'outline')
  assert.equal(outlineUi.parseOutlineTab('characters'), 'characters')
  assert.equal(outlineUi.parseOutlineTab('versions'), 'versions')
  assert.equal(outlineUi.parseOutlineTab(['versions', 'outline']), 'versions')
  assert.equal(outlineUi.parseOutlineTab('unknown'), 'outline')
  assert.equal(outlineUi.parseOutlineTab(undefined), 'outline')

  // 80px 跟底边界
  assert.equal(outlineUi.computeDistanceFromBottom({ scrollHeight: 1000, scrollTop: 600, clientHeight: 400 }), 0)
  assert.equal(outlineUi.isScrolledAwayFromBottom({ scrollHeight: 1000, scrollTop: 520, clientHeight: 400 }), false)
  assert.equal(outlineUi.isScrolledAwayFromBottom({ scrollHeight: 1000, scrollTop: 519, clientHeight: 400 }), true)
  assert.equal(outlineUi.computeDistanceFromBottom({ scrollHeight: Number.NaN, scrollTop: 0, clientHeight: 0 }), 0)

  // LLM 配置就绪判断（含 Ollama 免 Key、OpenAI 兼容强校验 base_url）
  assert.equal(outlineUi.isActiveLlmConfigReady({ items: [], active_config_id: null }), false)
  assert.equal(
    outlineUi.isActiveLlmConfigReady({
      active_config_id: 1,
      items: [{ id: 1, provider: 'deepseek', base_url: '', default_model: 'deepseek-chat', api_key_set: false, is_active: true }],
    }),
    false,
  )
  assert.equal(
    outlineUi.isActiveLlmConfigReady({
      active_config_id: 1,
      items: [{ id: 1, provider: 'deepseek', base_url: '', default_model: 'deepseek-chat', api_key_set: true, is_active: true }],
    }),
    true,
  )
  assert.equal(
    outlineUi.isActiveLlmConfigReady({
      active_config_id: 2,
      items: [{ id: 2, provider: 'ollama', base_url: '', default_model: 'qwen2.5', api_key_set: false, is_active: true }],
    }),
    true,
  )
  assert.equal(
    outlineUi.isActiveLlmConfigReady({
      active_config_id: 3,
      items: [{ id: 3, provider: 'openai_compatible', base_url: '   ', default_model: 'gpt-4o', api_key_set: true, is_active: true }],
    }),
    false,
  )
  assert.equal(
    outlineUi.isActiveLlmConfigReady({
      active_config_id: 3,
      items: [{ id: 3, provider: 'openai_compatible', base_url: 'https://api.example.com/v1', default_model: 'gpt-4o', api_key_set: true, is_active: true }],
    }),
    true,
  )

  // 空项目：人工确认显示中性未生成，不得显示红叉 blocked
  const t = (key, params) => (params ? `${key}:${JSON.stringify(params)}` : key)
  const emptyItems = outlineUi.buildOutlineStageItems({
    hasOutline: false,
    characterCount: 0,
    isConfirmed: false,
    confirming: false,
    t,
  })
  const emptyConfirm = emptyItems.find((item) => item.key === 'confirmation')
  assert.equal(emptyConfirm.status, 'notStarted')
  assert.equal(emptyConfirm.detail, 'outline.readiness.notGenerated')
  assert.equal(stageStatus.summarizeStageItems(emptyItems).blockedCount, 0)
  assert.equal(stageStatus.summarizeStageItems(emptyItems).allReady, false)

  // 已生成未确认：待确认（不显示红叉）并带确认操作
  let confirmedCalls = 0
  const pendingItems = outlineUi.buildOutlineStageItems({
    hasOutline: true,
    characterCount: 2,
    isConfirmed: false,
    confirming: false,
    onConfirm: () => { confirmedCalls += 1 },
    t,
  })
  const pendingConfirm = pendingItems.find((item) => item.key === 'confirmation')
  assert.equal(pendingConfirm.status, 'pending')
  assert.equal(pendingConfirm.actionLabel, 'outline.panel.confirm')
  pendingConfirm.onAction()
  assert.equal(confirmedCalls, 1)

  // 已确认：全部就绪（StageStatusStrip 自动收折）
  const readyItems = outlineUi.buildOutlineStageItems({
    hasOutline: true,
    characterCount: 0,
    isConfirmed: true,
    confirming: false,
    t,
  })
  assert.equal(stageStatus.summarizeStageItems(readyItems).allReady, true)
})

test('ConversationPanel 距底超过 80px 暂停自动跟底并显示回到底部按钮，支持取消流式生成', async () => {
  const loader = createSrcLoader()
  const outlineUi = loader.load('components/outline/outlineUi.ts')
  const emitted = []
  const scrollCalls = []

  const comp = compileSfcSetup('components/outline/ConversationPanel.vue', {
    '@element-plus/icons-vue': {},
    'markdown-it': class {
      render(text) {
        return text
      }
    },
    'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
    '@/components/outline/outlineUi': outlineUi,
    '@/components/outline/OutlineAskCard.vue': {},
    '@/components/workspace/OutputLanguageSelect.vue': {},
  })

  const props = vue.reactive({
    messages: [{ id: 1, role: 'agent', content: '初始内容', streaming: true }],
    threadId: 'thread-1',
    loading: false,
    streaming: true,
    disabled: false,
  })

  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (event, payload) => emitted.push([event, payload]),
      expose() {},
    }),
  )
  try {
    const fakeContainer = {
      scrollHeight: 1200,
      clientHeight: 400,
      scrollTop: 800,
      scrollTo(opts) {
        scrollCalls.push(opts)
        this.scrollTop = opts.top
      },
    }
    state.scrollContainerRef.value = fakeContainer

    // 向上滚离底部 81px：暂停跟底，显示回到底部
    fakeContainer.scrollTop = 719
    state.handleScroll()
    assert.equal(state.autoFollow.value, false)
    assert.equal(state.showScrollToBottom.value, true)

    // 新 token 到达不强行拉回底部
    props.messages = [{ id: 1, role: 'agent', content: '初始内容 + 新增 token', streaming: true }]
    await flush()
    assert.equal(scrollCalls.length, 0)

    // 点击回到底部：平滑滚动中间帧触发 scroll（仍距底 >80px）不闪回按钮也不关闭 autoFollow
    let smoothTarget = null
    fakeContainer.scrollTop = 100
    fakeContainer.scrollTo = (opts) => {
      scrollCalls.push(opts)
      smoothTarget = opts
    }
    state.handleScroll()
    assert.equal(state.showScrollToBottom.value, true)
    assert.equal(state.autoFollow.value, false)

    await state.jumpToBottom()
    assert.equal(state.autoFollow.value, true)
    assert.equal(state.showScrollToBottom.value, false)
    assert.equal(scrollCalls.length, 1)
    assert.equal(smoothTarget.behavior, 'smooth')

    // 模拟平滑滚动向下经过中间位置（scrollTop 从 100 -> 350，距底仍 450px > 80px）
    fakeContainer.scrollTop = 350
    state.handleScroll()
    assert.equal(state.autoFollow.value, true)
    assert.equal(state.showScrollToBottom.value, false)

    // 途中用户主动向上滚（350 -> 260）：立刻取消自动回底并恢复按钮
    fakeContainer.scrollTop = 260
    state.handleScroll()
    assert.equal(state.autoFollow.value, false)
    assert.equal(state.showScrollToBottom.value, true)

    // 再次点击回到底部并到达底部：清理状态并保持跟底
    await state.jumpToBottom()
    fakeContainer.scrollTop = 780
    state.handleScroll()
    assert.equal(state.autoFollow.value, true)
    assert.equal(state.showScrollToBottom.value, false)

    // 再次到达底部 80px 边界：继续跟底
    fakeContainer.scrollTo = (opts) => {
      scrollCalls.push(opts)
      fakeContainer.scrollTop = opts.top
    }
    fakeContainer.scrollTop = 720
    state.handleScroll()
    assert.equal(state.autoFollow.value, true)
    assert.equal(state.showScrollToBottom.value, false)

    // 流式期间可取消，非流式期间忽略取消
    state.cancelStreaming()
    assert.deepEqual(emitted, [['cancel', undefined]])
    props.streaming = false
    state.cancelStreaming()
    assert.equal(emitted.length, 1)

    // 发送消息恢复跟底并派发 send
    state.autoFollow.value = false
    state.showScrollToBottom.value = true
    state.draft.value = '  补充主角设定  '
    state.sendMessage()
    assert.equal(state.autoFollow.value, true)
    assert.equal(state.showScrollToBottom.value, false)
    assert.deepEqual(emitted[1], ['send', '补充主角设定'])

    // 切换 threadId 重置跟底状态
    state.autoFollow.value = false
    state.showScrollToBottom.value = true
    props.threadId = 'thread-2'
    await flush()
    assert.equal(state.autoFollow.value, true)
    assert.equal(state.showScrollToBottom.value, false)
  } finally {
    scope.stop()
  }
})

test('OutlineWorkspaceView 支持 ?tab= 双向同步、切项目重置、缺失 LLM 诊断、大纲手动编辑与 AbortController 取消流式对话', async () => {
  const loader = createSrcLoader()
  const outlineUi = loader.load('components/outline/outlineUi.ts')
  const extractionRun = loader.load('runs/characterExtraction.ts')
  const activityHelpers = loader.load('utils/workspaceActivity.ts')

  const route = vue.reactive({
    path: '/outline',
    fullPath: '/outline?project_id=1&tab=characters',
    query: { project_id: '1', tab: 'characters' },
  })
  const replacements = []
  const errorMessages = []
  const selectedProjectId = vue.ref(1)
  const projects = vue.ref([
    { id: 1, title: '项目一' },
    { id: 2, title: '项目二' },
  ])
  const loadingProjects = vue.ref(false)
  let llmResponse = {
    active_config_id: 1,
    items: [{ id: 1, provider: 'deepseek', base_url: '', default_model: 'deepseek-chat', api_key_set: true, is_active: true }],
  }
  let storedVersions = []

  let activeSignal = null
  let rejectStream = null
  let mountedHook = null
  let unmountedHook = null

  const comp = compileSfcSetup('views/OutlineWorkspaceView.vue', {
    vue: {
      ...vue,
      onMounted: (fn) => { mountedHook = fn },
      onBeforeUnmount: (fn) => { unmountedHook = fn },
    },
    'element-plus': {
      ElMessage: {
        success() {},
        info() {},
        error(msg) { errorMessages.push(msg) },
      },
      ElMessageBox: { confirm: async () => {} },
    },
    'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
    'vue-router': {
      useRoute: () => route,
      useRouter: () => ({
        replace: async (target) => {
          replacements.push(target)
          route.query = { ...target.query }
        },
      }),
    },
    '@/api/errors': { ApiError: Error, apiErrorMessage: (e, _t, fb) => e?.message || fb },
    '@/api/outline': {
      resolveOutlineSession: async (pid) => ({
        session_id: pid * 10,
        project_id: pid,
        thread_id: `thread-${pid}`,
        purpose: 'outline',
        outline_versions: [],
        characters: [],
        pending_extraction: null,
        messages: [],
      }),
      listOutlineVersions: async () => [...storedVersions],
      listProjectCharacters: async () => [],
      getPendingCharacterExtraction: async () => null,
      createOutlineVersion: async (projectId, payload) => {
        const created = {
          version_id: 99,
          project_id: projectId,
          version_no: 1,
          outline: payload.content,
          source: 'manual',
          status: 'active',
          created_at: '2026-12-12T00:00:00Z',
          updated_at: '2026-12-12T00:00:00Z',
          confirmed_at: null,
        }
        storedVersions = [created]
        return created
      },
      updateOutlineVersion: async (versionId, payload) => {
        const updated = {
          version_id: versionId,
          project_id: 1,
          version_no: 1,
          outline: payload.content,
          source: 'manual',
          status: 'active',
          created_at: '2026-12-12T00:00:00Z',
          updated_at: '2026-12-12T00:01:00Z',
          confirmed_at: null,
        }
        storedVersions = [updated]
        return updated
      },
      activateOutlineVersion: async (versionId) => storedVersions.find((v) => v.version_id === versionId),
      confirmOutlineVersion: async (versionId) => {
        const confirmed = {
          version_id: versionId,
          project_id: 1,
          version_no: 1,
          outline: '# 大纲',
          source: 'manual',
          status: 'active',
          created_at: '2026-12-12T00:00:00Z',
          updated_at: '2026-12-12T00:05:00Z',
          confirmed_at: '2026-12-12T00:05:00Z',
        }
        storedVersions = [confirmed]
        return confirmed
      },
      createProjectCharacter: async () => ({}),
      updateProjectCharacter: async () => ({}),
      deleteProjectCharacter: async () => undefined,
      getProjectCharacterUsage: async () => ({ id: 1, binding_count: 0, scripts: [] }),
      extractCharactersFromOutline: async () => ({ job: { id: 1, target_id: 1, status: 'queued' } }),
      applyCharacterExtraction: async () => ({ proposal: {}, characters: [] }),
      discardCharacterExtraction: async () => ({}),
      streamOutlineChat: ({ signal, onToken }) =>
        new Promise((_resolve, reject) => {
          activeSignal = signal
          rejectStream = reject
          onToken('第一段')
          signal?.addEventListener('abort', () => {
            const err = new Error('Aborted')
            err.name = 'AbortError'
            reject(err)
          })
        }),
    },
    '@/api/settings': { listLLMConfigs: async () => llmResponse },
    '@/components/jobs/JobInlineBanner.vue': {},
    '@/components/layout/ProjectManagerDialog.vue': {},
    '@/components/outline/CharacterExtractionDiffDrawer.vue': {},
    '@/components/outline/ConversationPanel.vue': {},
    '@/components/outline/AuthorRecords.vue': {},
    '@/components/outline/OutlinePanel.vue': {},
    '@/components/outline/ProjectCharacterDialog.vue': {},
    '@/components/outline/outlineUi': outlineUi,
    '@/components/workspace/EmptyGuidance.vue': {},
    '@/components/workspace/OutputLanguageSelect.vue': {},
    '@/components/workspace/StageStatusStrip.vue': {},
    '@/components/workspace/WorkspaceContextBar.vue': {},
    '@/runs/characterExtraction': extractionRun,
    '@/utils/workspaceActivity': activityHelpers,
    '@/stores/projectContext': {
      useProjectContextStore: () => ({
        selectedProjectId,
        projects,
        loadingProjects,
        refreshProjects: async () => {},
      }),
    },
    '@/stores/jobs': { useJobsStore: () => ({ upsertJob: () => {} }) },
    '@/stores/activityCenter': { useActivityCenterStore: () => ({ upsertActivity: () => {} }) },
    '@/composables/useJob': {
      useJob: () => ({
        job: vue.ref(null),
        status: vue.ref(null),
        state: vue.ref(extractionRun.createCharacterExtractionRunState()),
        isActive: vue.ref(false),
        attach: () => {},
        suspend: async () => {},
      }),
    },
  })

  const scope = vue.effectScope()
  const state = scope.run(() => comp.setup({}, { emit() {}, expose() {} }))
  try {
    await mountedHook()
    // 初始深链 ?tab=characters 保留，不误重置
    assert.equal(state.activeOutlineTab.value, 'characters')
    assert.equal(state.llmConfigMissing.value, false)
    assert.equal(state.scriptsHandoffLocation.value, null)

    // 切换右侧 tab 同步写入 ?tab=
    state.setOutlineTab('versions')
    assert.equal(state.activeOutlineTab.value, 'versions')
    assert.equal(route.query.tab, 'versions')

    // 开始流式对话并主动取消：触发 AbortController，不报错误吐司
    const pendingSend = state.sendMessage('测试流式取消')
    await flush()
    assert.equal(state.streaming.value, true)
    assert.equal(activeSignal.aborted, false)
    state.abortActiveChat(true)
    await pendingSend
    assert.equal(activeSignal.aborted, true)
    assert.equal(state.streaming.value, false)
    assert.equal(state.messages.value[1].cancelled, true)
    assert.equal(state.messages.value[1].streaming, false)
    assert.equal(errorMessages.length, 0)

    // 手动创建并确认大纲后出现「进入分页脚本」交接目标
    await state.handleSaveOutline({ content: '# 大纲', saveAsNew: false })
    assert.equal(state.versions.value.length, 1)
    assert.equal(state.versions.value[0].version_id, 99)
    await state.confirmCurrentOutline()
    assert.deepEqual(state.scriptsHandoffLocation.value, {
      path: '/scripts',
      query: { project_id: '1', outline_version_id: '99' },
    })

    // 再次发起流式对话后切换项目：自动中止旧流、重置 tab 回 outline 并清理 ?tab=
    const streamBeforeSwitch = state.sendMessage('切项目自动取消')
    await flush()
    const signalBeforeSwitch = activeSignal
    selectedProjectId.value = 2
    await flush()
    await streamBeforeSwitch.catch(() => {})
    assert.equal(signalBeforeSwitch.aborted, true)
    assert.equal(state.activeOutlineTab.value, 'outline')
    assert.equal(state.mobilePane.value, 'chat')
    assert.equal(route.query.tab, undefined)
    assert.equal(route.query.project_id, '2')

    // 路由外部切换到 ?tab=characters 时，移动端面板也切到 outline 以便直接看到目标页签
    route.query = { project_id: '2', tab: 'characters' }
    await flush()
    assert.equal(state.activeOutlineTab.value, 'characters')
    assert.equal(state.mobilePane.value, 'outline')

    // 缺失 LLM 配置时标记 llmConfigMissing 并禁用发送
    llmResponse = { active_config_id: null, items: [] }
    await state.checkLlmConfig()
    assert.equal(state.llmConfigMissing.value, true)
    assert.equal(state.isChatDisabled.value, true)
    const beforeCount = state.messages.value.length
    await state.sendMessage('缺配置不可发送')
    assert.equal(state.messages.value.length, beforeCount)
    void rejectStream
  } finally {
    unmountedHook?.()
    scope.stop()
  }
})

test('CharacterExtractionDiffDrawer 默认勾选新增/更新且不自动归档未提及角色，支持保留现值/采用提取值并提交合并载荷', async () => {
  const emitted = []
  const comp = compileSfcSetup('components/outline/CharacterExtractionDiffDrawer.vue', {
    '@element-plus/icons-vue': {},
    'element-plus': {
      ElMessage: { success() {}, error() {}, warning() {}, info() {} },
      ElMessageBox: { confirm: async () => 'confirm' },
    },
    'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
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
    modelValue: true,
    applying: false,
    discarding: false,
    proposal: {
      id: 42,
      project_id: 1,
      outline_version_id: 10,
      job_id: 900,
      status: 'pending',
      items: [
        {
          change_type: 'added',
          character_key: 'new_char',
          existing_character_id: null,
          current: null,
          extracted: {
            character_key: 'new_char',
            name: '新角色',
            role: '配角',
            background: '背景',
            appearance: '银发',
            negative_constraints: '',
            default_hairstyle: '长发',
            default_clothing: '披风',
            default_accessories: '',
            default_color_palette: '银灰',
          },
          changed_fields: [],
        },
        {
          change_type: 'updated',
          character_key: 'hero',
          existing_character_id: 11,
          current: {
            id: 11,
            project_id: 1,
            character_key: 'hero',
            name: '林夏',
            role: '主角',
            background: '旧背景',
            appearance: '旧样貌',
            negative_constraints: '',
            default_hairstyle: '',
            default_clothing: '',
            default_accessories: '',
            default_color_palette: '',
            visual_type: 'realistic_human',
            source: 'manual',
            status: 'active',
          },
          extracted: {
            character_key: 'hero',
            name: '林夏',
            role: '主角',
            background: '新背景',
            appearance: '新样貌',
            negative_constraints: '',
            default_hairstyle: '短发',
            default_clothing: '工装',
            default_accessories: '',
            default_color_palette: '',
          },
          changed_fields: [{ field: 'appearance', current: '旧样貌', extracted: '新样貌' }],
        },
        {
          change_type: 'missing',
          character_key: 'old_npc',
          existing_character_id: 12,
          current: { id: 12, character_key: 'old_npc', name: '旧配角', appearance: '灰衣', visual_type: 'stylized_human' },
          extracted: null,
          changed_fields: [],
        },
      ],
    },
  })
  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (...args) => emitted.push(args),
      expose() {},
    }),
  )
  try {
    assert.deepEqual(state.counts.value, { added: 1, updated: 1, unchanged: 0, missing: 1 })
    assert.equal(state.selectedUpsertCount.value, 2)
    assert.equal(state.selectedArchiveCount.value, 0, '缺失角色默认保留不自动归档')

    // 对 updated 条目点击「保留现值」恢复旧字段，同时保留 visual_type
    const updatedItem = state.editableItems.value[1]
    assert.equal(updatedItem.draft.appearance, '新样貌')
    assert.equal(updatedItem.draft.visual_type, 'realistic_human')
    state.useCurrentValues(updatedItem)
    assert.equal(updatedItem.draft.appearance, '旧样貌')
    state.useExtractedValues(updatedItem)
    assert.equal(updatedItem.draft.appearance, '新样貌')

    // 勾选归档缺失角色并提交
    state.editableItems.value[2].archive = true
    assert.equal(state.selectedArchiveCount.value, 1)
    state.handleApply()
    assert.equal(emitted.length, 1)
    assert.equal(emitted[0][0], 'apply')
    assert.equal(emitted[0][1], 42)
    assert.equal(emitted[0][2].upserts.length, 2)
    assert.deepEqual(emitted[0][2].archive_character_ids, [12])

    await state.handleDiscard()
    assert.deepEqual(emitted[1], ['discard', 42])
  } finally {
    scope.stop()
  }
})

test('settingsUi 与 ImageToolManager 校验失败自动展开折叠区、聚焦首错项并使用 apiErrorMessage 精准报错', async () => {
  const loader = createSrcLoader()
  const settingsUi = loader.load('components/settings/settingsUi.ts')

  assert.equal(settingsUi.parseSettingsTab('api'), 'api')
  assert.equal(settingsUi.parseSettingsTab('review-rules'), 'review-rules')
  assert.equal(settingsUi.parseSettingsTab('evaluation'), 'evaluation')
  assert.equal(settingsUi.parseSettingsTab('general'), 'api')
  assert.equal(settingsUi.parseSettingsTab('bad'), 'api')

  // OpenAI 兼容生图工具缺名称时返回 emptyTool 而非 ComfyUI 的 emptyWorkflow
  const missingOpenAiName = settingsUi.validateImageToolForm({
    name: '',
    provider: 'openai_images_compatible',
    workflow_json: '',
    positiveNodeId: '',
    positiveInputName: '',
    seedNodeId: '',
    seedInputName: '',
    api_base_url: 'https://api.example.com/v1',
    model: 'gpt-image-1',
    extra_body_json: '',
    capabilities_json: '{}',
    bindings_json: '{}',
    bindingsJsonEdited: false,
  })
  assert.equal(missingOpenAiName?.field, 'name')
  assert.equal(missingOpenAiName?.messageKey, 'imageGeneration.errors.emptyTool')

  const warnings = []
  const errors = []
  const emitted = []
  const focused = []
  let shouldFailSave = false

  const comp = compileSfcSetup('components/settings/ImageToolManager.vue', {
    '@element-plus/icons-vue': {},
    'element-plus': {
      ElMessage: {
        warning(msg) { warnings.push(msg) },
        error(msg) { errors.push(msg) },
        success() {},
      },
      ElMessageBox: { confirm: async () => {} },
    },
    'vue-i18n': { useI18n: () => ({ t: (k, params) => (params ? `${k}:${JSON.stringify(params)}` : k) }) },
    '@/api/errors': {
      apiErrorMessage: (err, _t, fb) => (err?.code ? `backendErrors.${err.code}` : fb),
    },
    '@/api/imageGeneration': {
      listImageGenerationTools: async () => [],
      createImageGenerationTool: async () => {
        if (shouldFailSave) {
          const err = new Error('boom')
          err.code = 'workflow.invalid_binding'
          throw err
        }
        return { id: 1 }
      },
      updateImageGenerationTool: async () => ({ id: 1 }),
      deleteImageGenerationTool: async () => {
        const err = new Error('in use')
        err.code = 'workflow.in_use'
        throw err
      },
    },
    '@/components/settings/settingsUi': settingsUi,
    '@/utils/comfyWorkflowParser': createSrcLoader().load('@/utils/comfyWorkflowParser'),
    '@/components/workspace/InfoTip.vue': {},
    '@/components/workspace/ReferenceToolConfiguration.vue': {},
  })

  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup({}, { emit: (e, v) => emitted.push([e, v]), expose() {} }),
  )
  try {
    state.openCreateWorkflow()
    assert.equal(state.workflowDialogDirty.value, false)

    // 仅填名称与合法 workflow_json，node-mapping 折叠且缺正向节点：提交自动展开 node-mapping 并聚焦 positiveNodeId
    state.workflowForm.name = 'Comfy 测试'
    state.workflowForm.workflow_json = '{"1":{"class_type":"CLIPTextEncode","inputs":{"text":""}}}'
    state.positiveNodeInputRef.value = {
      focus: () => focused.push('positiveNodeId'),
      $el: { scrollIntoView: () => {} },
    }
    await flush()
    assert.equal(state.workflowDialogDirty.value, true)
    assert.deepEqual(emitted.at(-1), ['dirty-change', true])

    const savedMissingNode = await state.saveWorkflow()
    assert.equal(savedMissingNode, false)
    assert.equal(state.activeDialogTab.value, 'workflow')
    assert.ok(state.workflowAdvancedSections.value.includes('node-mapping'))
    assert.deepEqual(focused, ['positiveNodeId'])
    assert.equal(state.invalidFieldKey.value, 'positiveNodeId')
    assert.equal(warnings.at(-1), 'imageGeneration.workflows.nodeMappingRequired')

    // 修正报错字段后自动清除 aria-invalid 标记
    state.workflowForm.positiveNodeId = '6'
    await flush()
    assert.equal(state.invalidFieldKey.value, null)

    // OpenAI 工具 extra_body_json 非法：自动切换至 advanced 标签页、展开 provider-options 并聚焦 extra_body_json
    state.workflowAdvancedSections.value = []
    state.activeDialogTab.value = 'basic'
    state.workflowForm.provider = 'openai_images_compatible'
    state.workflowForm.api_base_url = 'https://api.example.com/v1'
    state.workflowForm.model = 'gpt-image-1'
    state.workflowForm.extra_body_json = '{bad json'
    state.extraBodyInputRef.value = {
      focus: () => focused.push('extra_body_json'),
      $el: { scrollIntoView: () => {} },
    }
    const savedBadExtra = await state.saveWorkflow()
    assert.equal(savedBadExtra, false)
    assert.equal(state.activeDialogTab.value, 'advanced')
    assert.ok(state.workflowAdvancedSections.value.includes('provider-options'))
    assert.equal(focused.at(-1), 'extra_body_json')

    // 后端报错经 apiErrorMessage 精准映射稳定错误码
    state.workflowForm.extra_body_json = '{"quality":"high"}'
    shouldFailSave = true
    const savedBackendFail = await state.saveWorkflow()
    assert.equal(savedBackendFail, false)
    assert.equal(errors.at(-1), 'backendErrors.workflow.invalid_binding')

    await state.removeWorkflow({ id: 9, name: '占用中的工具' })
    assert.equal(errors.at(-1), 'backendErrors.workflow.in_use')

    // 放弃弹窗修改清除脏态
    state.discardWorkflowDialog()
    await flush()
    assert.equal(state.workflowDialogDirty.value, false)
    assert.deepEqual(emitted.at(-1), ['dirty-change', false])
  } finally {
    scope.stop()
  }
})

test('SystemPromptManager 支持 @current-change 键盘切换节点及未保存草稿批量保存/放弃', async () => {
  const savedCalls = []
  const emitted = []
  let mountedHook = null

  const comp = compileSfcSetup('components/settings/SystemPromptManager.vue', {
    vue: {
      ...vue,
      onMounted: (fn) => { mountedHook = fn },
      onBeforeUnmount: () => {},
    },
    '@element-plus/icons-vue': {},
    'element-plus': { ElMessage: { success() {}, error() {}, warning() {} } },
    'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
    '@/api/errors': { apiErrorMessage: (_e, _t, fb) => fb },
    '@/api/settings': {
      listSystemPrompts: async () => [
        { key: 'outline_conversation', content: 'A', default_content: 'A', is_overridden: false, default_files: [] },
        { key: 'script_writer', content: 'B', default_content: 'B', is_overridden: false, default_files: [] },
        { key: 'reference_prompt', content: 'C', default_content: 'C', is_overridden: false, default_files: ['reference_prompt.md'] },
      ],
      listLLMConfigs: async () => ({ items: [], active_config_id: null }),
      listModelSystemPrompts: async () => [],
      updateSystemPrompt: async (key, content) => {
        savedCalls.push([key, content])
        return { key, content, default_content: 'B', is_overridden: true, default_files: [] }
      },
      updateModelSystemPrompt: async () => ({}),
    },
    '@/components/workspace/InfoTip.vue': {},
    './SystemPromptEditor.vue': {},
  })

  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup({}, { emit: (e, ...args) => emitted.push([e, ...args]), expose() {} }),
  )
  try {
    await mountedHook()
    assert.equal(state.selectedId.value, 'task-outline_conversation')

    // 文件夹节点不改变选中叶节点，叶节点经 current-change 立即切换
    state.handleCurrentChange({ id: 'tasks', label: 'tasks', path: [], children: [] })
    assert.equal(state.selectedId.value, 'task-outline_conversation')

    const writerNode = state.allNodes.value.find((n) => n.id === 'task-script_writer')
    const referenceNode = state.allNodes.value.find((n) => n.id === 'task-reference_prompt')
    assert.ok(referenceNode, 'reference_prompt node should appear under reference group')
    state.handleCurrentChange(referenceNode)
    assert.equal(state.selectedId.value, 'task-reference_prompt')
    state.handleCurrentChange(writerNode)
    assert.equal(state.selectedId.value, 'task-script_writer')

    // 键盘焦点移动到其他叶节点（ArrowUp/ArrowDown）通过 handleTreeFocusIn 同步 setCurrentKey 与编辑区
    const setCurrentKeyCalls = []
    let folderExpanded = true
    const folderNodeMock = {
      get expanded() { return folderExpanded },
      collapse() { folderExpanded = false },
      expand() { folderExpanded = true },
    }
    state.tree.value = {
      setCurrentKey: (id) => setCurrentKeyCalls.push(id),
      getNode: (id) => (id === 'tasks' ? folderNodeMock : null),
    }
    const outlineTreeItem = { dataset: { key: 'task-outline_conversation' }, closest() { return this } }
    state.handleTreeFocusIn({ target: outlineTreeItem })
    assert.equal(state.selectedId.value, 'task-outline_conversation')
    assert.deepEqual(setCurrentKeyCalls, ['task-outline_conversation'])

    // 键盘 Enter/Space 在目录节点上切换展开折叠，在叶节点上选中节点
    let prevented = false
    const tasksTreeItem = { dataset: { key: 'tasks' }, closest() { return this } }
    state.handleTreeKeydown({ key: 'Enter', target: tasksTreeItem, preventDefault() { prevented = true } })
    assert.equal(prevented, true)
    assert.equal(folderExpanded, false)
    state.handleTreeKeydown({ key: ' ', target: tasksTreeItem, preventDefault() {} })
    assert.equal(folderExpanded, true)
    const writerTreeItem = { dataset: { key: 'task-script_writer' }, closest() { return this } }
    state.handleTreeKeydown({ key: 'Enter', target: writerTreeItem, preventDefault() {} })
    assert.equal(state.selectedId.value, 'task-script_writer')

    // 编辑草稿触发脏态 -> saveAll 批量落库 -> 恢复干净
    state.drafts.value['task-script_writer'] = 'B updated'
    await flush()
    assert.equal(state.hasDirty.value, true)
    assert.equal(state.dirtyCount.value, 1)
    assert.deepEqual(emitted.at(-1), ['dirty-change', true, 1])

    assert.equal(await state.saveAll(), true)
    assert.deepEqual(savedCalls, [['script_writer', 'B updated']])
    await flush()
    assert.equal(state.hasDirty.value, false)

    // 修改后 discardAll 清空草稿
    state.drafts.value['task-outline_conversation'] = 'A draft'
    await flush()
    assert.equal(state.hasDirty.value, true)
    state.discardAll()
    await flush()
    assert.equal(state.hasDirty.value, false)
  } finally {
    scope.stop()
  }
})

test('SettingsView 双向同步 ?tab=、保留 return_to，并将全部 5 个页签表单接入 useUnsavedGuard 切页拦截', async () => {
  const loader = createSrcLoader()
  const settingsUi = loader.load('components/settings/settingsUi.ts')

  const route = vue.reactive({
    path: '/settings',
    query: { tab: 'review-rules', return_to: '/outline?project_id=3' },
  })
  const replacements = []
  let confirmResult = false
  let confirmCalls = 0
  let routeUpdateGuard = null
  let mountedHook = null
  let savedConcurrency = 10
  let savedAiOutputLanguage = 'follow_ui'
  const syncedAppSettings = []

  const comp = compileSfcSetup('views/SettingsView.vue', {
    vue: {
      ...vue,
      onMounted: (fn) => { mountedHook = fn },
      onBeforeUnmount: () => {},
    },
    '@element-plus/icons-vue': {},
    'element-plus': {
      ElMessage: { success() {}, error() {}, info() {} },
      ElMessageBox: { confirm: async () => {} },
    },
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (k) => k }) },
    'vue-router': {
      useRoute: () => route,
      useRouter: () => ({
        replace: async (target) => {
          replacements.push(target)
          route.query = { ...target.query }
        },
      }),
      onBeforeRouteUpdate: (fn) => { routeUpdateGuard = fn },
    },
    '@/api/errors': { apiErrorMessage: (_e, _t, fb) => fb },
    '@/api/consistencyEvaluation': {
      getConsistencySettings: async () => ({
        cids_cross_min: 0.45,
        cids_self_min: 0.6,
        csd_cross_min: 0.35,
        csd_self_min: 0.6,
        occm_min: 70,
        copy_paste_max: 0.3,
        runtime: { ready: true, cuda_device: null, torch_version: '2.0', arcface_provider: 'cpu', python_executable: 'python', missing_modules: [], missing_source_files: [], missing_weights: [], invalid_source_files: [], invalid_weights: [] },
        metric_version: '1.0',
      }),
      updateConsistencySettings: async (payload) => ({
        ...payload,
        runtime: { ready: true, cuda_device: null, torch_version: '2.0', arcface_provider: 'cpu', python_executable: 'python', missing_modules: [], missing_source_files: [], missing_weights: [], invalid_source_files: [], invalid_weights: [] },
        metric_version: '1.0',
      }),
    },
    '@/api/settings': {
      listLLMConfigs: async () => ({
        active_config_id: 1,
        items: [{ id: 1, name: 'DeepSeek', provider: 'deepseek', base_url: '', model_names: ['deepseek-chat'], default_model: 'deepseek-chat', api_key: 'sk-1', api_key_set: true, is_active: true, updated_at: '2026-12-12T00:00:00Z' }],
      }),
      listLLMProviders: async () => [{ value: 'deepseek', label: 'DeepSeek', requires_base_url: false, model_prefixes: ['deepseek'] }],
      getAppSettings: async () => ({
        script_section_max_concurrency: savedConcurrency,
        ai_output_language: savedAiOutputLanguage,
      }),
      updateAppSettings: async (payload) => {
        if (payload.script_section_max_concurrency !== undefined) {
          savedConcurrency = payload.script_section_max_concurrency
        }
        if (payload.ai_output_language !== undefined) {
          savedAiOutputLanguage = payload.ai_output_language
        }
        return {
          script_section_max_concurrency: savedConcurrency,
          ai_output_language: savedAiOutputLanguage,
        }
      },
      createLLMConfig: async () => ({ id: 2 }),
      updateLLMConfig: async () => ({ id: 1 }),
      deleteLLMConfig: async () => {},
      activateLLMConfig: async () => ({ id: 1 }),
      testLLMConfig: async () => ({ ok: true }),
    },
    '@/components/layout/ReturnToWorkspaceBar.vue': {},
    '@/components/settings/ImageToolManager.vue': {},
    '@/components/settings/JevSettingsCard.vue': {},
    '@/components/settings/NegativePromptPresetManager.vue': {},
    '@/components/settings/ScriptReviewRuleManager.vue': {},
    '@/components/settings/SystemPromptManager.vue': {},
    '@/components/settings/settingsUi': settingsUi,
    '@/utils/comfyWorkflowParser': createSrcLoader().load('@/utils/comfyWorkflowParser'),
    '@/components/workspace/InfoTip.vue': {},
    '@/stores/appSettings': {
      useAppSettingsStore: () => ({
        syncFromServer: (settings) => { syncedAppSettings.push(settings) },
      }),
    },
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
    '@/utils/datetime': { formatLocalDateTime: (v) => v },
  })

  const scope = vue.effectScope()
  const state = scope.run(() => comp.setup({}, { emit() {}, expose() {} }))
  try {
    mountedHook()
    await flush()
    assert.equal(state.activeSettingsTab.value, 'review-rules')
    assert.equal(state.hasUnsavedChanges.value, false)

    // 修改脚本与监督页签的并发数 -> 出现未保存状态
    state.appSettings.script_section_max_concurrency = 6
    assert.equal(state.appSettingsDirty.value, true)
    assert.equal(state.hasUnsavedChanges.value, true)
    assert.equal(state.unsavedChangeCount.value, 1)

    // 切 tab 被取消时留在原 tab 且保留未保存值
    confirmResult = false
    await state.selectSettingsTab('api')
    assert.equal(confirmCalls, 1)
    assert.equal(state.activeSettingsTab.value, 'review-rules')
    assert.equal(state.appSettings.script_section_max_concurrency, 6)

    // 浏览器后退引起的同路由 ?tab= 变化同样被 onBeforeRouteUpdate 拦截
    assert.equal(await routeUpdateGuard({ query: { tab: 'prompts' } }), false)
    assert.equal(confirmCalls, 2)

    // 卡片内独立保存并发数 -> 落库并清空脏态
    assert.equal(await state.saveAppSettings(), true)
    assert.equal(savedConcurrency, 6)
    assert.equal(state.hasUnsavedChanges.value, false)

    // 干净态切换 tab 双向同步 ?tab= 并保留 return_to
    await state.selectSettingsTab('api')
    assert.equal(state.activeSettingsTab.value, 'api')
    assert.deepEqual(replacements.at(-1), {
      query: { tab: 'api', return_to: '/outline?project_id=3' },
    })

    // API 页签：独立修改 AI 输出语言 -> 仅影响 API 页签脏态，保存不覆盖并发数
    state.appSettings.ai_output_language = 'en'
    assert.equal(state.aiOutputLanguageDirty.value, true)
    assert.equal(state.unsavedChangeCount.value, 1)
    assert.equal(await state.saveAiOutputLanguage(), true)
    assert.equal(savedAiOutputLanguage, 'en')
    assert.equal(savedConcurrency, 6)
    assert.equal(state.aiOutputLanguageDirty.value, false)
    assert.equal(syncedAppSettings.at(-1)?.ai_output_language, 'en')

    // API 页签：LLM 表单存在未保存修改时点击「激活配置」，只同步列表状态而不覆盖未保存表单
    state.form.name = 'DeepSeek 改名'
    assert.equal(state.llmFormDirty.value, true)
    await state.activateSelectedConfig()
    assert.equal(state.form.name, 'DeepSeek 改名')
    assert.equal(state.llmFormDirty.value, true)

    // API 页签：LLM 表单 + Jev 连接同时未保存 -> 计数为 2；确认切换则丢弃并切页
    state.jevConnectionDirty.value = true
    assert.equal(state.unsavedChangeCount.value, 2)
    confirmResult = true
    await state.selectSettingsTab('prompts')
    assert.equal(state.activeSettingsTab.value, 'prompts')
    assert.equal(state.form.name, 'DeepSeek')
    assert.equal(state.hasUnsavedChanges.value, false)

    // 子模块脏态同样汇总至 hasUnsavedChanges（prompts / image-tools / review-rules / evaluation）
    state.onSystemPromptsDirtyChange(true, 3)
    assert.equal(state.hasUnsavedChanges.value, true)
    assert.equal(state.unsavedChangeCount.value, 3)

    route.query = { tab: 'review-rules', return_to: '/outline?project_id=3' }
    await flush()
    assert.equal(state.activeSettingsTab.value, 'review-rules')
    state.reviewRulesDirty.value = true
    assert.equal(state.hasUnsavedChanges.value, true)

    route.query = { tab: 'image-tools', return_to: '/outline?project_id=3' }
    await flush()
    assert.equal(state.activeSettingsTab.value, 'image-tools')
    state.imageToolDirty.value = true
    assert.equal(state.hasUnsavedChanges.value, true)

    route.query = { tab: 'evaluation', return_to: '/outline?project_id=3' }
    await flush()
    assert.equal(state.activeSettingsTab.value, 'evaluation')
    state.consistencySettings.occm_min = 80
    assert.equal(state.consistencySettingsDirty.value, true)
    assert.equal(state.hasUnsavedChanges.value, true)

    // 恢复干净后测试键盘 Left/Right/Home/End 导航并聚焦激活标签
    state.discardConsistencySettings()
    assert.equal(state.hasUnsavedChanges.value, false)
    const focusedTabs = []
    for (const key of ['api', 'image-tools', 'prompts', 'review-rules', 'evaluation']) {
      state.setTabButtonRef(key, { focus: () => focusedTabs.push(key) })
    }
    let keyPrevented = false
    await state.handleSettingsTabKeydown({ key: 'ArrowRight', preventDefault: () => { keyPrevented = true } }, 4)
    assert.equal(keyPrevented, true)
    assert.equal(state.activeSettingsTab.value, 'api')
    assert.equal(focusedTabs.at(-1), 'api')
    await state.handleSettingsTabKeydown({ key: 'ArrowLeft', preventDefault: () => {} }, 0)
    assert.equal(state.activeSettingsTab.value, 'evaluation')
    assert.equal(focusedTabs.at(-1), 'evaluation')
    await state.handleSettingsTabKeydown({ key: 'Home', preventDefault: () => {} }, 4)
    assert.equal(state.activeSettingsTab.value, 'api')
    assert.equal(focusedTabs.at(-1), 'api')

    // 移动端横向可滚动检测控制右侧渐隐提示状态
    state.tabsListRef.value = { scrollWidth: 500, clientWidth: 320, scrollLeft: 0 }
    state.syncTabsScrollState()
    assert.equal(state.canScrollTabsRight.value, true)
    state.tabsListRef.value = { scrollWidth: 500, clientWidth: 320, scrollLeft: 180 }
    state.syncTabsScrollState()
    assert.equal(state.canScrollTabsRight.value, false)

    // section=negative-presets 深链自动切到 image-tools、滚动定位并短暂高亮
    let scrolledToNegative = false
    state.negativePresetsAnchorRef.value = {
      scrollIntoView: () => { scrolledToNegative = true },
    }
    route.query = { tab: 'image-tools', section: 'negative-presets', return_to: '/outline?project_id=3' }
    await flush()
    assert.equal(state.activeSettingsTab.value, 'image-tools')
    state.onSettingsPanelAfterEnter()
    await flush()
    assert.equal(scrolledToNegative, true)
    assert.equal(state.highlightNegativePresets.value, true)

    // 从深链切走其他 tab 时清理 section 参数，不会弹回 image-tools
    await state.selectSettingsTab('api')
    assert.equal(state.activeSettingsTab.value, 'api')
    assert.equal(route.query.section, undefined)
  } finally {
    scope.stop()
  }
})

test('NegativePromptPresetManager 拦截未保存切换、显式内联校验且移除冲突的左下角设默认按钮', async () => {
  let mountedHook = null
  let confirmResult = false
  let confirmCalls = 0
  let createCalls = 0
  let updateCalls = 0
  const presetItems = [
    {
      id: 1,
      name: '通用漫剧负向词',
      kind: 'negative_prompt',
      content: '',
      description: '默认',
      tag_content: 'lowres, bad hands',
      natural_language_content: '',
      is_default: true,
    },
    {
      id: 2,
      name: '厚涂画风负向词',
      kind: 'negative_prompt',
      content: '',
      description: '',
      tag_content: '',
      natural_language_content: 'Avoid blurry strokes.',
      is_default: false,
    },
  ]

  const comp = compileSfcSetup('components/settings/NegativePromptPresetManager.vue', {
    vue: {
      ...vue,
      onMounted: (fn) => { mountedHook = fn },
      onBeforeUnmount: () => {},
    },
    '@element-plus/icons-vue': {},
    'element-plus': {
      ElMessage: { success() {}, error() {} },
      ElMessageBox: {
        confirm: async () => {
          confirmCalls += 1
          if (!confirmResult) throw 'cancel'
          return 'confirm'
        },
      },
    },
    'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
    '@/api/errors': { apiErrorMessage: (_e, _t, fb) => fb },
    '@/api/imageSpecs': {
      listImageSpecPresets: async () => presetItems.map((p) => ({ ...p })),
      createImageSpecPreset: async (payload) => {
        createCalls += 1
        return { id: 3, ...payload }
      },
      updateImageSpecPreset: async (id, payload) => {
        updateCalls += 1
        return { id, ...payload }
      },
      deleteImageSpecPreset: async () => {},
    },
    '@/components/workspace/InfoTip.vue': {},
  })

  const emitted = []
  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup({}, { emit: (e, v) => emitted.push([e, v]), expose() {} }),
  )
  try {
    mountedHook()
    await flush()
    assert.equal(state.selectedId.value, 1)
    assert.equal(state.dirty.value, false)

    // 修改表单产生脏态 -> 切预设或新建时弹窗确认，取消则保留当前编辑
    state.form.tag_content = 'lowres, extra limbs'
    await flush()
    assert.equal(state.dirty.value, true)
    assert.deepEqual(emitted.at(-1), ['dirty-change', true])

    confirmResult = false
    assert.equal(await state.selectPreset(presetItems[1]), false)
    assert.equal(confirmCalls, 1)
    assert.equal(state.selectedId.value, 1)
    assert.equal(state.form.tag_content, 'lowres, extra limbs')

    assert.equal(await state.startCreate(), false)
    assert.equal(confirmCalls, 2)
    assert.equal(state.isCreating.value, false)

    // 清空两个负向词框立即展示内联校验错误且阻止保存
    state.form.tag_content = '   '
    state.form.natural_language_content = ''
    assert.equal(state.contentError.value, 'negativePresets.contentRequired')
    assert.equal(await state.save(), false)
    assert.equal(updateCalls, 0)

    // 确认放弃后可切换到新建模式；缺名称和内容时点击保存显示内联报错
    confirmResult = true
    assert.equal(await state.startCreate(), true)
    assert.equal(state.isCreating.value, true)
    assert.equal(await state.save(), false)
    assert.equal(state.nameError.value, 'negativePresets.nameRequired')
    assert.equal(state.contentError.value, 'negativePresets.contentRequired')
    assert.equal(createCalls, 0)

    // 补齐名称和描述式负向词后保存成功
    state.form.name = '水墨负向词'
    state.form.natural_language_content = 'Avoid neon plastic sheen.'
    assert.equal(state.nameError.value, '')
    assert.equal(state.contentError.value, '')
    assert.equal(await state.save(), true)
    assert.equal(createCalls, 1)
  } finally {
    scope.stop()
  }
})

test('JevSettingsCard 与 ScriptReviewRuleManager 正确跟踪脏态、放弃修改并回写快照', async () => {
  const jevEmitted = []
  let jevMounted = null
  let savedJevPayload = null
  const jevComp = compileSfcSetup('components/settings/JevSettingsCard.vue', {
    vue: {
      ...vue,
      onMounted: (fn) => { jevMounted = fn },
      onBeforeUnmount: () => {},
    },
    'element-plus': { ElMessage: { success() {}, error() {} } },
    'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
    '@/api/errors': { apiErrorMessage: (_e, _t, fb) => fb },
    '@/components/workspace/InfoTip.vue': {},
    '@/api/settings': {
      getJevConfig: async () => ({
        base_url: 'https://api.typesafe.ai',
        model: 'jev-1.13.0',
        api_key: 'jev-secret',
        api_key_set: true,
        script_supervisor_enabled: false,
        pass_threshold: 0.98,
        updated_at: '2026-12-12T00:00:00Z',
      }),
      updateJevConfig: async (payload) => {
        savedJevPayload = payload
        return {
          base_url: 'https://api.typesafe.ai',
          model: 'jev-1.13.0',
          api_key: 'jev-secret',
          api_key_set: true,
          script_supervisor_enabled: Boolean(payload.script_supervisor_enabled),
          pass_threshold: payload.pass_threshold ?? 0.98,
          updated_at: '2026-12-12T00:01:00Z',
        }
      },
      testJevConfig: async () => ({ ok: true, model: 'jev-1.13.0' }),
    },
  })

  const jevScope = vue.effectScope()
  const jevState = jevScope.run(() =>
    jevComp.setup({ mode: 'supervision' }, { emit: (e, v) => jevEmitted.push([e, v]), expose() {} }),
  )
  try {
    await jevMounted()
    await flush()
    assert.equal(jevState.isDirty.value, false)

    jevState.form.pass_threshold = 0.85
    await flush()
    assert.equal(jevState.isDirty.value, true)
    assert.deepEqual(jevEmitted.at(-1), ['dirty-change', true])

    jevState.discard()
    await flush()
    assert.equal(jevState.form.pass_threshold, 0.98)
    assert.equal(jevState.isDirty.value, false)

    jevState.form.script_supervisor_enabled = true
    jevState.form.pass_threshold = 0.9
    await flush()
    assert.equal(await jevState.save(), true)
    assert.deepEqual(savedJevPayload, { script_supervisor_enabled: true, pass_threshold: 0.9 })
    assert.equal(jevState.isDirty.value, false)
  } finally {
    jevScope.stop()
  }

  // ScriptReviewRuleManager 脏态、放弃与保存
  const ruleEmitted = []
  let ruleMounted = null
  const ruleComp = compileSfcSetup('components/settings/ScriptReviewRuleManager.vue', {
    vue: {
      ...vue,
      onMounted: (fn) => { ruleMounted = fn },
      onBeforeUnmount: () => {},
    },
    '@element-plus/icons-vue': {},
    'element-plus': { ElMessage: { success() {}, error() {} } },
    'vue-i18n': { useI18n: () => ({ t: (k) => k, te: () => true }) },
    '@/api/errors': { apiErrorMessage: (_e, _t, fb) => fb },
    '@/components/workspace/InfoTip.vue': {},
    '@/components/workspace/OutputLanguageSelect.vue': {},
    '@/api/projects': { listProjects: async () => [] },
    '@/api/scripts': { listProjectScriptTasks: async () => [], listScriptTaskPages: async () => [] },
    '@/api/settings': {
      getScriptReviewRules: async () => ({
        rules: [
          { id: 'single_space', name: 'single_space', criterion: '原始标准', allowed_examples: '', blocked_examples: '', enabled: true, jev_context_sources: ['outline'] },
        ],
        defaults: [
          { id: 'single_space', name: 'single_space', criterion: '原始标准', allowed_examples: '', blocked_examples: '', enabled: true, jev_context_sources: ['outline'] },
        ],
        context_options: ['outline'],
        updated_at: null,
      }),
      updateScriptReviewRules: async (nextRules) => ({
        rules: nextRules,
        defaults: [],
        context_options: ['outline'],
        updated_at: '2026-12-12T00:00:00Z',
      }),
      testScriptReviewRules: async () => ({}),
    },
  })

  const ruleScope = vue.effectScope()
  const ruleState = ruleScope.run(() =>
    ruleComp.setup({}, { emit: (e, v) => ruleEmitted.push([e, v]), expose() {} }),
  )
  try {
    ruleMounted()
    await flush()
    assert.equal(ruleState.dirty.value, false)

    ruleState.rules.value[0].criterion = '修改后的标准'
    await flush()
    assert.equal(ruleState.dirty.value, true)
    assert.deepEqual(ruleEmitted.at(-1), ['dirty-change', true])

    ruleState.discard()
    await flush()
    assert.equal(ruleState.rules.value[0].criterion, '原始标准')
    assert.equal(ruleState.dirty.value, false)
  } finally {
    ruleScope.stop()
  }
})

test('Phase 3A 结构与视觉红线自检：零重复 h1、零渐变设置页、零 InfoTip/tabindex 噪音、零系统 Emoji 与零硬编码中文冒号', () => {
  const read = (rel) => fs.readFileSync(path.join(SRC_ROOT, rel), 'utf8')

  const outlineFiles = [
    'views/OutlineWorkspaceView.vue',
    'components/outline/ConversationPanel.vue',
    'components/outline/OutlinePanel.vue',
    'components/outline/CharacterExtractionDiffDrawer.vue',
    'components/outline/ProjectCharacterDialog.vue',
  ]
  const settingsFiles = [
    'views/SettingsView.vue',
    'components/settings/ImageToolManager.vue',
    'components/settings/JevSettingsCard.vue',
    'components/settings/NegativePromptPresetManager.vue',
    'components/settings/ScriptReviewRuleManager.vue',
    'components/settings/SystemPromptManager.vue',
    'components/settings/SystemPromptEditor.vue',
    'components/workspace/ReferenceToolConfiguration.vue',
  ]
  const allFiles = [...outlineFiles, ...settingsFiles]
  const emojiRe = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u

  for (const rel of allFiles) {
    const content = read(rel)
    const templateMatch = content.match(/<template>[\s\S]*<\/template>/)
    const template = templateMatch ? templateMatch[0] : ''
    assert.equal(/<h1[\s>]/.test(template), false, `${rel} must not contain <h1>`)
    assert.equal(content.includes('el-badge'), false, `${rel} must not use el-badge`)
    assert.equal(emojiRe.test(content), false, `${rel} must not contain system emoji`)
    assert.equal(template.includes('：'), false, `${rel} template must not hardcode Chinese colon`)
  }

  // /outline 专项检查
  const convSource = read('components/outline/ConversationPanel.vue')
  assert.equal(convSource.includes('innerHeight'), false, 'ConversationPanel must not calculate innerHeight')
  assert.equal(convSource.includes('resize-handle'), false, 'ConversationPanel must not render mouse resize handle')
  assert.match(convSource, /ai-gradient-button/, 'ConversationPanel keeps the sole AI gradient Send button')

  const outlinePanelSource = read('components/outline/OutlinePanel.vue')
  const outlinePanelTemplate = outlinePanelSource.match(/<template>[\s\S]*<\/template>/)?.[0] || ''
  assert.equal(
    /<el-tabs\b[\s\S]*?<InfoTip/.test(outlinePanelTemplate),
    false,
    'OutlinePanel must not nest InfoTip inside <el-tabs>',
  )
  assert.equal(
    /<button\b(?:(?!<\/button>)[\s\S])*?<InfoTip/.test(outlinePanelTemplate),
    false,
    'OutlinePanel must not nest InfoTip inside <button>',
  )
  assert.match(outlinePanelSource, /prose-measure/, 'OutlinePanel must apply .prose-measure for 68ch reading')
  assert.equal(outlinePanelSource.includes('localStorage'), false, 'OutlinePanel tab must sync with URL instead of localStorage')

  const outlineViewSource = read('views/OutlineWorkspaceView.vue')
  assert.match(outlineViewSource, /WorkspaceContextBar/)
  assert.match(outlineViewSource, /StageStatusStrip/)
  assert.match(outlineViewSource, /JobInlineBanner/)
  assert.match(outlineViewSource, /EmptyGuidance/)
  assert.match(outlineViewSource, /48fr.*52fr/)

  // /settings 专项检查：全页零渐变、零手写 tabindex="0" icon，InfoTip 严禁嵌套进 button 或 collapse #title
  for (const rel of settingsFiles) {
    const content = read(rel)
    const templateMatch = content.match(/<template>[\s\S]*<\/template>/)
    const template = templateMatch ? templateMatch[0] : ''
    assert.equal(/linear-gradient|radial-gradient|ai-gradient-button/.test(content), false, `${rel} must have zero gradients`)
    assert.equal(/<el-icon[^>]*tabindex=/.test(content), false, `${rel} must not use focusable el-icon`)
    assert.equal(
      /<button\b(?:(?!<\/button>)[\s\S])*?<InfoTip/.test(template),
      false,
      `${rel} must not nest InfoTip inside <button>`,
    )
    assert.equal(
      /<el-collapse-item\b(?:(?!<\/el-collapse-item>)[\s\S])*?<template #title>(?:(?!<\/template>)[\s\S])*?<InfoTip/.test(
        template,
      ),
      false,
      `${rel} must not nest InfoTip inside collapse #title`,
    )
  }

  const settingsViewSource = read('views/SettingsView.vue')
  assert.match(settingsViewSource, /ReturnToWorkspaceBar/)
  assert.match(settingsViewSource, /useUnsavedGuard/)
  assert.equal(settingsViewSource.includes('settings-unsaved-bar'), false, 'SettingsView must not render competing bottom unsaved bar')
  assert.doesNotMatch(settingsViewSource, /<nav[^>]*role="tablist"/, 'SettingsView must keep <nav> landmark and put role="tablist" on inner container')
  assert.match(settingsViewSource, /<div[\s\S]*?role="tablist"/)
  assert.match(settingsViewSource, /aria-controls="`settings-panel-/)
  assert.match(settingsViewSource, /role="tabpanel"/)
  assert.match(settingsViewSource, /aria-labelledby="settings-tab-/)
  assert.match(settingsViewSource, /id="negative-presets"/)
  assert.match(settingsViewSource, /@submit\.prevent="saveConfig"/)
  assert.match(settingsViewSource, /settings-tabs--can-scroll-right/)
  assert.match(settingsViewSource, /<button[\s\S]*class="config-item"/)
  assert.match(settingsViewSource, /autocomplete="off"/)
  assert.match(settingsViewSource, /:spellcheck="false"/)

  // SettingsView 中凡在 #label 内包含 InfoTip 的 el-form-item 均须声明 for=""，防止 button 嵌套进 <label>
  const formItemsWithInfoTip =
    settingsViewSource.match(/<el-form-item\b[\s\S]*?<\/el-form-item>/g)?.filter((block) =>
      /<template #label>[\s\S]*?<InfoTip[\s\S]*?<\/template>/.test(block),
    ) ?? []
  assert.equal(formItemsWithInfoTip.length, 8)
  for (const block of formItemsWithInfoTip) {
    assert.match(block, /<el-form-item\b[^>]*\bfor=""/, 'el-form-item with #label InfoTip must pass for=""')
    assert.match(block, /:aria-label=/, 'Control inside el-form-item[for=""] must carry explicit :aria-label')
  }

  const negativePresetsSource = read('components/settings/NegativePromptPresetManager.vue')
  assert.doesNotMatch(negativePresetsSource, /setAsDefault/, 'NegativePromptPresetManager must not keep conflicting setAsDefault button')
  assert.match(negativePresetsSource, /:aria-pressed=/)
  assert.match(negativePresetsSource, /:aria-current=/)
  assert.match(negativePresetsSource, /:spellcheck="false"/)
  assert.match(negativePresetsSource, /@container\s*\(max-width:\s*920px\)/)
  assert.match(negativePresetsSource, /role="alert"/)

  const jevSource = read('components/settings/JevSettingsCard.vue')
  assert.equal(/:key="`?\$\{loaded\}/.test(jevSource), false, 'JevSettingsCard must not use dynamic :key on threshold input')
  assert.match(jevSource, /autocomplete="off"/)

  const promptManagerSource = read('components/settings/SystemPromptManager.vue')
  const promptEditorSource = read('components/settings/SystemPromptEditor.vue')
  assert.equal(promptManagerSource.includes('prompt-manager__icon'), false, 'SystemPromptManager must not render standalone icon box')
  assert.match(promptManagerSource, /countLeafPrompts/)
  assert.match(promptManagerSource, /@current-change=/)
  for (const lowContrastHex of ['#929bad', '#a0a9b8', '#949eaf', '#9ca5b4', '#9aa4b4', '#8792a4', '#8994a6', '#7a8598']) {
    assert.equal(promptManagerSource.includes(lowContrastHex), false, `SystemPromptManager still has low-contrast ${lowContrastHex}`)
    assert.equal(promptEditorSource.includes(lowContrastHex), false, `SystemPromptEditor still has low-contrast ${lowContrastHex}`)
  }
})
