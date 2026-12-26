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
    compileScript(descriptor, { id: `outline-ux-${path.basename(relPath)}` }).content,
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

const makeTranslator = () => (key, params) =>
  params ? `${key}:${JSON.stringify(params)}` : key

test('outlineUi 正确判断版本分支条件、格式化引用摘要，并为 StageStatusStrip 角色项提供跳转动作', () => {
  const loader = createSrcLoader()
  const outlineUi = loader.load('components/outline/outlineUi.ts')
  const stageStatus = loader.load('components/workspace/stageStatus.ts')

  const draftVersion = {
    version_id: 1,
    project_id: 1,
    version_no: 1,
    outline: '# 草稿',
    source: 'manual',
    status: 'active',
    created_at: '2026-12-14T00:00:00Z',
    updated_at: '2026-12-14T00:00:00Z',
    confirmed_at: null,
    referenced_scripts: [],
  }
  const confirmedVersion = {
    ...draftVersion,
    version_id: 2,
    version_no: 2,
    confirmed_at: '2026-12-14T01:00:00Z',
  }
  const referencedVersion = {
    ...draftVersion,
    version_id: 3,
    version_no: 3,
    referenced_scripts: [{ id: 10, title: '雾港旧机器' }],
  }

  assert.equal(outlineUi.shouldForceNewOutlineVersion(null), false)
  assert.equal(outlineUi.shouldForceNewOutlineVersion(draftVersion), false)
  assert.equal(outlineUi.shouldForceNewOutlineVersion(confirmedVersion), true)
  assert.equal(outlineUi.shouldForceNewOutlineVersion(referencedVersion), true)
  assert.equal(outlineUi.getNextOutlineVersionNo([draftVersion, referencedVersion]), 4)

  const t = (key, params = {}) => {
    if (key === 'outline.panel.listSeparator') return '、'
    if (key === 'outline.panel.scriptTitleQuote') return `《${params.title}》`
    if (key === 'outline.characters.usageScriptEntry') return `${params.title}（${params.sections}）`
    return key
  }

  assert.equal(
    outlineUi.formatReferencedScriptTitles(
      [
        { id: 1, title: '剧本甲' },
        { id: 2, title: '剧本乙' },
      ],
      t,
    ),
    '《剧本甲》、《剧本乙》',
  )

  assert.equal(
    outlineUi.formatCharacterUsageSummary(
      {
        id: 7,
        binding_count: 3,
        scripts: [
          { id: 1, title: '雾港旧机器', section_nos: [1, 2] },
          { id: 2, title: '月面便利店', section_nos: [3] },
        ],
      },
      t,
    ),
    '《雾港旧机器》（S1、S2）、《月面便利店》（S3）',
  )

  assert.deepEqual(
    outlineUi.extractCharacterInUseParams({
      payload: { detail: { params: { binding_count: 2, script_titles: ['剧本一'] } } },
    }),
    { bindingCount: 2, scriptTitles: ['剧本一'] },
  )

  let openCharCalls = 0
  const items = outlineUi.buildOutlineStageItems({
    hasOutline: true,
    characterCount: 0,
    isConfirmed: false,
    confirming: false,
    onOpenCharacters: () => {
      openCharCalls += 1
    },
    t: makeTranslator(),
  })
  const charItem = items.find((item) => item.key === 'characters')
  assert.equal(charItem.actionLabel, 'outline.readiness.setupCharacters')
  charItem.onAction()
  assert.equal(openCharCalls, 1)

  // 已确认且 0 角色时保留 allReady === true，同时仍提供查看/配置入口
  const readyItems = outlineUi.buildOutlineStageItems({
    hasOutline: true,
    characterCount: 0,
    isConfirmed: true,
    confirming: false,
    onOpenCharacters: () => {},
    t: makeTranslator(),
  })
  assert.equal(stageStatus.summarizeStageItems(readyItems).allReady, true)
})

test('CharacterExtractionDiffDrawer 阻断缺失必填项提交、默认折叠/缺项自动展开、支持 visual_type/保留原值反馈、丢弃二次确认与脏态关闭拦截', async () => {
  const emitted = []
  const warnings = []
  const confirmCalls = []
  let confirmResult = true
  let unsavedConfirmResult = false
  let unsavedConfirmCalls = 0
  const focused = []
  const scrolled = []

  const comp = compileSfcSetup('components/outline/CharacterExtractionDiffDrawer.vue', {
    '@element-plus/icons-vue': {},
    'element-plus': {
      ElMessage: {
        warning: (msg) => warnings.push(msg),
        error() {},
        success() {},
      },
      ElMessageBox: {
        confirm: async (msg, title) => {
          confirmCalls.push({ msg, title })
          if (!confirmResult) throw new Error('cancel')
        },
      },
    },
    'vue-i18n': { useI18n: () => ({ t: makeTranslator(), te: () => true }) },
    '@/composables/useUnsavedGuard': {
      useUnsavedGuard: ({ isDirty }) => ({
        dirty: vue.computed(() => Boolean(vue.toValue(isDirty))),
        confirmDiscard: async () => {
          unsavedConfirmCalls += 1
          return unsavedConfirmResult
        },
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
      id: 77,
      project_id: 1,
      outline_version_id: 5,
      job_id: 200,
      status: 'pending',
      items: [
        {
          change_type: 'added',
          character_key: 'valid_char',
          existing_character_id: null,
          current: null,
          extracted: {
            character_key: 'valid_char',
            name: '机械师',
            role: '配角',
            background: '',
            appearance: '短发戴护目镜',
            default_hairstyle: '短发',
            default_clothing: '工装',
            default_accessories: '护目镜',
            default_color_palette: '铁灰',
          },
          changed_fields: [],
        },
        {
          change_type: 'added',
          character_key: 'incomplete_char',
          existing_character_id: null,
          current: null,
          extracted: {
            character_key: 'incomplete_char',
            name: '缺样貌角色',
            role: '反派',
            background: '',
            appearance: '   ',
            default_hairstyle: '',
            default_clothing: '',
            default_accessories: '',
            default_color_palette: '',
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
            appearance: '黑长发',
            default_hairstyle: '长发',
            default_clothing: '风衣',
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
            appearance: '银短发',
            default_hairstyle: '短发',
            default_clothing: '夹克',
            default_accessories: '',
            default_color_palette: '',
          },
          changed_fields: [{ field: 'appearance', current: '黑长发', extracted: '银短发' }],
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
    // 完整卡片默认折叠；缺必填 appearance 的卡片自动展开
    const [validCard, incompleteCard, updatedCard] = state.editableItems.value
    assert.equal(validCard.expanded, false)
    assert.equal(incompleteCard.expanded, true)
    assert.equal(updatedCard.expanded, false)
    assert.equal(state.isDirty.value, false)

    // 仅展开/折叠卡片不触发脏态
    state.toggleItemExpanded(validCard)
    assert.equal(validCard.expanded, true)
    assert.equal(state.isDirty.value, false)

    // 模拟 DOM ref 后直接提交：必须阻断 apply，展开并滚动聚焦首错项
    incompleteCard.expanded = false
    state.cardElements.set(incompleteCard.key, {
      scrollIntoView: (opts) => scrolled.push({ key: incompleteCard.key, opts }),
    })
    state.setAppearanceInputRef(incompleteCard.key, {
      focus: () => focused.push(incompleteCard.key),
    })

    state.handleApply()
    await flush()
    assert.equal(emitted.length, 0, '缺失必填项时严禁跳过提交')
    assert.equal(incompleteCard.expanded, true)
    assert.equal(warnings.length, 1)
    assert.equal(scrolled[0]?.key, incompleteCard.key)
    assert.deepEqual(focused, [incompleteCard.key])

    // 补全必填项并选择 non_human 类型
    incompleteCard.draft.appearance = '斗篷遮面'
    incompleteCard.draft.visual_type = 'non_human'
    assert.equal(state.isDirty.value, true)

    // 对 updated 项点击「保留现有值」：恢复原值、取消勾选并标记 current
    state.useCurrentValues(updatedCard)
    assert.equal(updatedCard.draft.appearance, '黑长发')
    assert.equal(updatedCard.draft.visual_type, 'realistic_human')
    assert.equal(updatedCard.selected, false)
    assert.equal(updatedCard.valueChoice, 'current')

    // 全部取消勾选时禁用提交且阻断 apply
    validCard.selected = false
    incompleteCard.selected = false
    assert.equal(state.hasSelectedAction.value, false)
    state.handleApply()
    assert.equal(emitted.length, 0)

    // 恢复勾选并提交：包含用户选定的 visual_type
    incompleteCard.selected = true
    state.useExtractedValues(updatedCard)
    assert.equal(updatedCard.selected, true)
    assert.equal(updatedCard.valueChoice, 'extracted')
    state.handleApply()
    assert.equal(emitted.length, 1)
    assert.equal(emitted[0][0], 'apply')
    assert.equal(emitted[0][2].upserts.length, 2)
    assert.equal(emitted[0][2].upserts[0].visual_type, 'non_human')

    // 脏态下 before-close 拦截取消与放行
    let closedCount = 0
    unsavedConfirmResult = false
    await state.handleBeforeClose(() => {
      closedCount += 1
    })
    assert.equal(unsavedConfirmCalls, 1)
    assert.equal(closedCount, 0)

    unsavedConfirmResult = true
    await state.handleBeforeClose(() => {
      closedCount += 1
    })
    assert.equal(unsavedConfirmCalls, 2)
    assert.equal(closedCount, 1)

    // 丢弃草案必须经过二次确认
    confirmResult = false
    await state.handleDiscard()
    assert.equal(confirmCalls.length, 1)
    assert.equal(emitted.length, 1)

    confirmResult = true
    await state.handleDiscard()
    assert.equal(confirmCalls.length, 2)
    assert.deepEqual(emitted[1], ['discard', 77])
  } finally {
    scope.stop()
  }
})

test('OutlinePanel 等待父组件保存成功再退出编辑态、拦截未保存取消/版本恢复/后台 AI 新版本并支持历史版本预览', async () => {
  const emitted = []
  let confirmDiscardResult = false
  let confirmDiscardCalls = 0

  const comp = compileSfcSetup('components/outline/OutlinePanel.vue', {
    '@element-plus/icons-vue': {},
    'markdown-it': class FakeMarkdown {
      constructor() {
        this.core = { ruler: { push() {} } }
      }
      render(text) {
        return `<p>${text}</p>`
      }
    },
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: makeTranslator() }) },
    '@/components/outline/outlineUi': createSrcLoader().load('components/outline/outlineUi.ts'),
    '@/components/workspace/InfoTip.vue': {},
    '@/utils/datetime': { formatLocalDateTime: (v) => v },
    '@/composables/useUnsavedGuard': {
      useUnsavedGuard: ({ isDirty }) => ({
        dirty: vue.computed(() => Boolean(vue.toValue(isDirty))),
        confirmDiscard: async () => {
          confirmDiscardCalls += 1
          return confirmDiscardResult
        },
        bypassNextLeave: () => {},
        dispose: () => {},
      }),
    },
  })

  const v1 = {
    version_id: 1,
    project_id: 1,
    version_no: 1,
    outline: '# 第一版大纲',
    source: 'ai',
    status: 'active',
    created_at: '2026-12-14T00:00:00Z',
    updated_at: '2026-12-14T00:00:00Z',
    confirmed_at: null,
    referenced_scripts: [],
  }
  const props = vue.reactive({
    outline: v1.outline,
    versions: [v1],
    characters: [],
    pendingExtraction: null,
    loading: false,
    confirming: false,
    savingOutline: false,
    extracting: false,
    activatingVersionId: null,
    activeTab: 'outline',
    llmConfigMissing: false,
  })

  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (...args) => emitted.push(args),
      expose() {},
    }),
  )

  try {
    // 1. 开始编辑并修改内容，保存失败时必须保留编辑态与用户输入
    state.startEditingOutline()
    assert.equal(state.editingOutline.value, true)
    assert.equal(state.isOutlineDirty.value, false)

    state.outlineDraft.value = '# 手工修改后的大纲'
    await flush()
    assert.equal(state.isOutlineDirty.value, true)

    state.submitOutline(false)
    const saveEvent = emitted.find(([name]) => name === 'save-outline')
    assert.ok(saveEvent)
    assert.equal(saveEvent[1].saveAsNew, false)
    assert.equal(state.editingOutline.value, true, '收到保存结果前不得提前退出编辑态')

    // 模拟保存失败：编辑态与草稿保持不动
    saveEvent[1].onResult(false)
    assert.equal(state.editingOutline.value, true)
    assert.equal(state.outlineDraft.value, '# 手工修改后的大纲')

    // 2. 取消编辑走未保存拦截
    confirmDiscardResult = false
    await state.cancelEditingOutline()
    assert.equal(confirmDiscardCalls, 1)
    assert.equal(state.editingOutline.value, true)

    // 3. 后台 AI 推入新版本 v2 时，绝不静默清空当前未保存编辑草稿
    const v2 = {
      version_id: 2,
      project_id: 1,
      version_no: 2,
      outline: '# AI 新生成大纲',
      source: 'ai',
      status: 'active',
      created_at: '2026-12-14T01:00:00Z',
      updated_at: '2026-12-14T01:00:00Z',
      confirmed_at: null,
      referenced_scripts: [],
    }
    props.versions = [v2, { ...v1, status: 'archived' }]
    props.outline = v2.outline
    await flush()
    assert.equal(state.editingOutline.value, true)
    assert.equal(state.outlineDraft.value, '# 手工修改后的大纲')
    assert.equal(state.incomingVersionNotice.value?.version_id, 2)
    assert.equal(state.forceSaveAsNew.value, true)

    // 保存成功回调关闭编辑态
    state.submitOutline(false)
    const secondSave = emitted.filter(([name]) => name === 'save-outline')[1]
    assert.equal(secondSave[1].saveAsNew, true, '版本切换后保存必须强制生成新版本')
    secondSave[1].onResult(true)
    assert.equal(state.editingOutline.value, false)
    assert.equal(state.isOutlineDirty.value, false)

    // 4. 编辑被剧本引用的版本时强制另存为新版本
    const v3 = {
      ...v2,
      version_id: 3,
      version_no: 3,
      referenced_scripts: [{ id: 10, title: '雾港旧机器' }],
    }
    props.versions = [v3, { ...v2, status: 'archived' }]
    props.outline = v3.outline
    await flush()
    state.startEditingOutline()
    state.outlineDraft.value = '# 衍生新版本'
    assert.equal(state.forceSaveAsNew.value, true)
    assert.equal(state.nextVersionNo.value, 4)

    // 5. 历史版本支持展开与收起预览
    assert.equal(state.isVersionExpanded(2), false)
    state.toggleVersionPreview(2)
    assert.equal(state.isVersionExpanded(2), true)
    state.toggleVersionPreview(2)
    assert.equal(state.isVersionExpanded(2), false)
  } finally {
    scope.stop()
  }
})

test('OutlineWorkspaceView 支持移动端 tablist 键盘切换聚焦、删除/归档前查询角色引用，以及切项目未保存拦截', async () => {
  const loader = createSrcLoader()
  const outlineUi = loader.load('components/outline/outlineUi.ts')
  const extractionRun = loader.load('runs/characterExtraction.ts')
  const activityHelpers = loader.load('utils/workspaceActivity.ts')

  const route = vue.reactive({ path: '/outline', query: { project_id: '1' } })
  const routeReplacements = []
  const selectedProjectId = vue.ref(1)
  const projects = vue.ref([
    { id: 1, title: '项目一' },
    { id: 2, title: '项目二' },
  ])
  const loadingProjects = vue.ref(false)
  const confirmCalls = []
  let confirmAccept = true
  const updatedCharacters = []
  const deletedCharacterIds = []
  let usageResponse = { id: 10, binding_count: 0, scripts: [] }

  const comp = compileSfcSetup('views/OutlineWorkspaceView.vue', {
    vue: { ...vue, onMounted: () => {}, onBeforeUnmount: () => {} },
    'element-plus': {
      ElMessage: { success() {}, info() {}, error() {} },
      ElMessageBox: {
        confirm: async (message, title, options) => {
          confirmCalls.push({ message, title, options })
          if (!confirmAccept) throw new Error('cancel')
        },
      },
    },
    'vue-i18n': { useI18n: () => ({ t: makeTranslator() }) },
    'vue-router': {
      useRoute: () => route,
      useRouter: () => ({
        replace: async (target) => {
          routeReplacements.push(target)
          route.query = { ...target.query }
        },
      }),
    },
    '@/api/errors': { ApiError: Error, apiErrorMessage: (e, _t, fb) => e?.message || fb },
    '@/api/outline': {
      resolveOutlineSession: async (pid) => ({
        session_id: pid,
        project_id: pid,
        thread_id: `t-${pid}`,
        purpose: 'outline',
        outline_versions: [],
        characters: [],
        pending_extraction: null,
        messages: [],
      }),
      listOutlineVersions: async () => [],
      listProjectCharacters: async () => [],
      getPendingCharacterExtraction: async () => null,
      getProjectCharacterUsage: async () => usageResponse,
      createOutlineVersion: async () => ({}),
      updateOutlineVersion: async () => ({}),
      activateOutlineVersion: async () => ({}),
      confirmOutlineVersion: async () => ({}),
      createProjectCharacter: async () => ({}),
      updateProjectCharacter: async (id, payload) => {
        updatedCharacters.push({ id, payload })
        return { id, ...payload }
      },
      deleteProjectCharacter: async (id) => {
        deletedCharacterIds.push(id)
      },
      extractCharactersFromOutline: async () => ({ job: { id: 1, target_id: 1, status: 'queued' } }),
      applyCharacterExtraction: async () => ({ proposal: {}, characters: [] }),
      discardCharacterExtraction: async () => ({}),
      streamOutlineChat: async () => {},
    },
    '@/api/settings': { listLLMConfigs: async () => ({ active_config_id: null, items: [] }) },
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
    // 1. 移动端 tablist 键盘左右键切换并移动焦点
    const focusLog = []
    state.chatTabButtonRef.value = { focus: () => focusLog.push('chat') }
    state.outlineTabButtonRef.value = { focus: () => focusLog.push('outline') }
    state.mobilePane.value = 'chat'

    let prevented = false
    state.handleMobileTabKeydown({
      key: 'ArrowRight',
      preventDefault: () => {
        prevented = true
      },
    })
    assert.equal(prevented, true)
    assert.equal(state.mobilePane.value, 'outline')
    assert.deepEqual(focusLog, ['outline'])

    state.handleMobileTabKeydown({ key: 'Home', preventDefault() {} })
    assert.equal(state.mobilePane.value, 'chat')
    assert.deepEqual(focusLog, ['outline', 'chat'])

    // 2. 删除被剧本引用的角色：引导改为归档而非盲目调用 DELETE
    usageResponse = {
      id: 10,
      binding_count: 2,
      scripts: [{ id: 3, title: '雾港旧机器', section_nos: [1, 2] }],
    }
    confirmAccept = true
    await state.handleDeleteCharacter({ id: 10, name: '林夏', status: 'active' })
    assert.equal(deletedCharacterIds.length, 0)
    assert.deepEqual(updatedCharacters, [{ id: 10, payload: { status: 'archived' } }])
    assert.match(confirmCalls[0].message, /outline\.characters\.deleteInUseGuide/)

    // 3. 归档被引用的角色时弹出含引用清单的确认弹窗；取消不修改
    confirmAccept = false
    await state.handleToggleCharacterStatus({ id: 10, name: '林夏', status: 'active' })
    assert.equal(updatedCharacters.length, 1)
    assert.match(confirmCalls[1].message, /outline\.characters\.archiveConfirmInUse/)

    // 4. 删除未被引用的角色时正常执行 DELETE
    usageResponse = { id: 11, binding_count: 0, scripts: [] }
    confirmAccept = true
    await state.handleDeleteCharacter({ id: 11, name: '路人甲', status: 'active' })
    assert.deepEqual(deletedCharacterIds, [11])

    // 5. 大纲存在未保存手改时切换项目被拦截（模拟 TopBar 先更新 route.query.project_id 再切项目）：
    // 取消后同时恢复 selectedProjectId 与 route.query.project_id，不污染 URL
    let closedEditor = false
    let allowSwitch = false
    state.outlineEditingDirty.value = true
    state.outlinePanelRef.value = {
      confirmDiscardOutlineEdit: async () => allowSwitch,
      closeOutlineEditor: () => {
        closedEditor = true
      },
    }
    route.query = { project_id: '2' }
    selectedProjectId.value = 2
    await flush()
    assert.equal(selectedProjectId.value, 1, '取消切项目后应恢复原项目')
    assert.equal(route.query.project_id, '1', '取消切项目后应同步回退 URL 中的 project_id')
    assert.equal(routeReplacements.at(-1)?.query?.project_id, '1')
    assert.equal(closedEditor, false)

    allowSwitch = true
    route.query = { project_id: '2' }
    selectedProjectId.value = 2
    await flush()
    assert.equal(selectedProjectId.value, 2)
    assert.equal(route.query.project_id, '2')
    assert.equal(closedEditor, true)
  } finally {
    scope.stop()
  }
})

test('ProjectCharacterDialog 编辑态保留只读 character_key、内联必填校验聚焦与脏态关闭拦截', async () => {
  const emitted = []
  const focused = []
  let unsavedResult = false
  let unsavedCalls = 0

  const comp = compileSfcSetup('components/outline/ProjectCharacterDialog.vue', {
    'vue-i18n': { useI18n: () => ({ t: makeTranslator() }) },
    '@/composables/useUnsavedGuard': {
      useUnsavedGuard: ({ isDirty }) => ({
        dirty: vue.computed(() => Boolean(vue.toValue(isDirty))),
        confirmDiscard: async () => {
          unsavedCalls += 1
          return unsavedResult
        },
        bypassNextLeave: () => {},
        dispose: () => {},
      }),
    },
  })

  const props = vue.reactive({
    modelValue: true,
    saving: false,
    character: null,
  })
  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (...args) => emitted.push(args),
      expose() {},
    }),
  )

  try {
    state.nameInputRef.value = { focus: () => focused.push('name') }
    state.appearanceInputRef.value = { focus: () => focused.push('appearance') }

    // 必填校验失败时显示内联错误并聚焦首错字段
    state.submit()
    assert.equal(emitted.length, 0)
    assert.equal(state.nameError.value, 'outline.characters.nameRequired')
    assert.equal(state.appearanceError.value, 'outline.characters.appearanceRequired')
    assert.deepEqual(focused, ['name'])

    state.form.name = '林夏'
    state.submit()
    assert.equal(emitted.length, 0)
    assert.equal(state.nameError.value, '')
    assert.equal(state.appearanceError.value, 'outline.characters.appearanceRequired')
    assert.deepEqual(focused, ['name', 'appearance'])

    // 脏态关闭拦截
    assert.equal(state.isDirty.value, true)
    let closed = 0
    unsavedResult = false
    await state.handleBeforeClose(() => {
      closed += 1
    })
    assert.equal(unsavedCalls, 1)
    assert.equal(closed, 0)

    unsavedResult = true
    await state.handleBeforeClose(() => {
      closed += 1
    })
    assert.equal(unsavedCalls, 2)
    assert.equal(closed, 1)

    // 切换编辑态保留 character_key 且重置脏态
    props.character = {
      id: 9,
      project_id: 1,
      character_key: 'lin_xia',
      name: '林夏',
      role: '主角',
      background: '',
      appearance: '黑短发',
      default_hairstyle: '',
      default_clothing: '',
      default_accessories: '',
      default_color_palette: '',
      visual_type: 'stylized_human',
      source: 'manual',
      status: 'active',
      created_at: '',
      updated_at: '',
    }
    await flush()
    assert.equal(state.isEdit.value, true)
    assert.equal(state.form.character_key, 'lin_xia')
    assert.equal(state.isDirty.value, false)

    state.submit()
    assert.equal(emitted.length, 1)
    assert.equal(emitted[0][0], 'update')
    assert.equal(emitted[0][1], 9)
  } finally {
    scope.stop()
  }
})

test('outline API、无障碍结构、Token 规范与中英文案自检', async () => {
  const requests = []
  const loader = createSrcLoader({
    '@/api/http': {
      request: async (url, options = {}) => {
        requests.push({ url, options })
        return { id: 42, binding_count: 1, scripts: [] }
      },
    },
    '@/api/sse': {
      streamSse: async () => {},
      parseSseJsonData: (f) => JSON.parse(f.data),
      ssePayloadToApiError: (p, fb) => new Error(p?.message || fb),
    },
  })
  const outlineApi = loader.load('api/outline.ts')
  await outlineApi.getProjectCharacterUsage(42)
  assert.equal(requests[0].url, '/api/outline/characters/42/usage')

  const read = (rel) => fs.readFileSync(path.join(SRC_ROOT, rel), 'utf8')
  const emojiRe = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u

  const diffDrawer = read('components/outline/CharacterExtractionDiffDrawer.vue')
  assert.equal(diffDrawer.includes('rgba('), false, 'DiffDrawer must not use hardcoded rgba()')
  assert.equal(diffDrawer.includes('--el-color-'), false, 'DiffDrawer must use --c-job-* tokens')
  assert.match(diffDrawer, /--c-job-failed-bg/)
  assert.match(diffDrawer, /--c-job-succeeded-bg/)
  assert.match(diffDrawer, /diff-table__header/)
  assert.match(diffDrawer, /visual_type/)
  assert.match(diffDrawer, /:before-close=/)
  assert.match(diffDrawer, /@media \(max-width: 767\.98px\)/)

  const convPanel = read('components/outline/ConversationPanel.vue')
  assert.equal(convPanel.includes('OutputLanguageSelect'), false, 'OutputLanguageSelect moved to ContextBar')
  assert.equal(convPanel.includes('conversation-panel__subtitle'), false, 'Dead CSS removed')
  assert.match(convPanel, /role="log"/)
  assert.match(convPanel, /aria-live="polite"/)

  const outlineView = read('views/OutlineWorkspaceView.vue')
  assert.match(outlineView, /<OutputLanguageSelect/)
  assert.match(outlineView, /aria-controls="outline-mobile-panel-chat"/)
  assert.match(outlineView, /role="tabpanel"/)
  assert.match(outlineView, /handleMobileTabKeydown/)

  const outlinePanel = read('components/outline/OutlinePanel.vue')
  assert.match(outlinePanel, /:aria-label="t\('outline\.panel\.editorAriaLabel'\)"/)
  assert.match(outlinePanel, /deleteCharacterAria/)
  assert.match(outlinePanel, /el-tooltip/)
  assert.match(outlinePanel, /role="status"/)
  assert.equal(outlinePanel.includes('--el-color-warning-light-5'), false)
  assert.match(outlinePanel, /--c-job-suspended-border/)
  assert.equal(outlinePanel.includes('opacity: 0.72'), false, 'Archived card must keep full contrast')
  assert.match(outlinePanel, /@media \(max-width: 767\.98px\)/)

  const charDialog = read('components/outline/ProjectCharacterDialog.vue')
  assert.match(charDialog, /:disabled="isEdit"/)
  assert.match(charDialog, /:spellcheck="false"/)
  assert.match(charDialog, /autocomplete="off"/)
  assert.match(charDialog, /:before-close="handleBeforeClose"/)

  for (const rel of [
    'views/OutlineWorkspaceView.vue',
    'components/outline/ConversationPanel.vue',
    'components/outline/OutlinePanel.vue',
    'components/outline/CharacterExtractionDiffDrawer.vue',
    'components/outline/ProjectCharacterDialog.vue',
  ]) {
    const content = read(rel)
    const template = content.match(/<template>[\s\S]*<\/template>/)?.[0] || ''
    assert.equal(emojiRe.test(content), false, `${rel} must not contain emoji`)
    assert.equal(template.includes('：'), false, `${rel} template must not hardcode Chinese colon`)
    assert.equal(content.includes('el-badge'), false, `${rel} must not use el-badge`)
    assert.equal(/<h1[\s>]/.test(template), false, `${rel} must not render <h1>`)
  }

  // 检查 zh.outline 与 en.outline 键对称且不含工程黑话
  const messagesSrc = read('i18n/messages.ts')
  const vm = require('node:vm')
  const out = {}
  vm.runInNewContext(
    ts.transpileModule(messagesSrc, { compilerOptions: { module: ts.ModuleKind.CommonJS } })
      .outputText,
    { exports: out },
  )
  const flatten = (obj, prefix = '') =>
    Object.entries(obj).flatMap(([k, v]) =>
      typeof v === 'object' && !Array.isArray(v) ? flatten(v, `${prefix}${k}.`) : [`${prefix}${k}`],
    )
  assert.deepEqual(
    flatten(out.messages.zh.outline).sort(),
    flatten(out.messages.en.outline).sort(),
  )
  const flattenValues = (obj) =>
    Object.values(obj).flatMap((v) =>
      typeof v === 'object' && v !== null && !Array.isArray(v)
        ? flattenValues(v)
        : Array.isArray(v)
          ? v.map(String)
          : [String(v)],
    )
  const zhOutlineValues = flattenValues(out.messages.zh.outline).join('\n')
  const enOutlineValues = flattenValues(out.messages.en.outline).join('\n')
  assert.equal(zhOutlineValues.includes('Diff'), false, 'zh.outline should avoid Diff jargon')
  assert.equal(zhOutlineValues.includes('稳定 Key'), false, 'zh.outline should avoid 稳定 Key jargon')
  assert.equal(zhOutlineValues.includes('active 大纲'), false, 'zh.outline should avoid active 大纲 jargon')
  assert.equal(emojiRe.test(zhOutlineValues), false)
  assert.equal(emojiRe.test(enOutlineValues), false)
})
