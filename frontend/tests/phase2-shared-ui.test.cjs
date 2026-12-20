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
    if (id === '@/utils/imageUrl') return createSrcLoader().load('@/utils/imageUrl')
    if (id === 'vue') {
      return (
        stubs.vue ?? {
          ...vue,
          onMounted: () => {},
          onBeforeUnmount: () => {},
          useSlots: () => ({}),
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
  for (let i = 0; i < 6; i++) {
    await vue.nextTick()
    await new Promise(setImmediate)
  }
}

test('useUnsavedGuard 按脏态懒绑定 beforeunload、拦截路由离开、支持单次放行与防重复弹窗', async () => {
  const listeners = new Map()
  const fakeWindow = {
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, new Set())
      listeners.get(type).add(fn)
    },
    removeEventListener(type, fn) {
      listeners.get(type)?.delete(fn)
    },
    dispatchBeforeUnload() {
      const event = {
        defaultPrevented: false,
        returnValue: undefined,
        preventDefault() {
          this.defaultPrevented = true
        },
      }
      for (const fn of Array.from(listeners.get('beforeunload') ?? [])) {
        fn(event)
      }
      return event
    },
  }

  let routeLeaveGuard = null
  let confirmCalls = 0
  let resolveConfirm = null
  const loader = createSrcLoader(
    {
      'element-plus': {
        ElMessageBox: {
          confirm: () => {
            confirmCalls += 1
            return new Promise((resolve, reject) => {
              resolveConfirm = { resolve, reject }
            })
          },
        },
      },
      'vue-i18n': { useI18n: () => ({ t: (key) => key }) },
      'vue-router': {
        onBeforeRouteLeave: (fn) => {
          routeLeaveGuard = fn
        },
      },
    },
    { window: fakeWindow },
  )

  const originalWindow = globalThis.window
  globalThis.window = fakeWindow
  const isDirty = vue.ref(false)
  const scope = vue.effectScope()
  try {
    const { useUnsavedGuard } = loader.load('composables/useUnsavedGuard.ts')
    const guard = scope.run(() => useUnsavedGuard({ isDirty }))

    // 干净状态不挂载 beforeunload，放行离开且不弹窗
    assert.equal(listeners.get('beforeunload')?.size ?? 0, 0)
    assert.equal(await guard.confirmDiscard(), true)
    assert.equal(await routeLeaveGuard(), true)
    assert.equal(confirmCalls, 0)

    // 变为脏态后同步挂载 beforeunload（无需等待微任务）并拦截刷新
    isDirty.value = true
    assert.equal(listeners.get('beforeunload')?.size, 1)
    const unloadDirty = fakeWindow.dispatchBeforeUnload()
    assert.equal(unloadDirty.defaultPrevented, true)
    assert.equal(unloadDirty.returnValue, '')

    // 并发调用 confirmDiscard 复用同一次弹窗；取消时阻止路由离开
    const first = routeLeaveGuard()
    const second = guard.confirmDiscard()
    assert.equal(confirmCalls, 1)
    resolveConfirm.reject('cancel')
    assert.equal(await first, false)
    assert.equal(await second, false)

    // 再次离开并确认则放行
    const confirmed = routeLeaveGuard()
    assert.equal(confirmCalls, 2)
    resolveConfirm.resolve('confirm')
    assert.equal(await confirmed, true)

    // bypassNextLeave 仅放行下一次离开，随后自动恢复拦截
    guard.bypassNextLeave()
    const unloadBypassed = fakeWindow.dispatchBeforeUnload()
    assert.equal(unloadBypassed.defaultPrevented, false)
    assert.equal(await routeLeaveGuard(), true)
    assert.equal(confirmCalls, 2)
    const afterBypass = routeLeaveGuard()
    assert.equal(confirmCalls, 3)
    resolveConfirm.reject('close')
    assert.equal(await afterBypass, false)

    // 未消费的 bypassNextLeave 在恢复干净态后自动清空，重新修改后必须继续拦截
    guard.bypassNextLeave()
    isDirty.value = false
    assert.equal(listeners.get('beforeunload')?.size ?? 0, 0)
    isDirty.value = true
    assert.equal(listeners.get('beforeunload')?.size, 1)
    const reEditedLeave = routeLeaveGuard()
    assert.equal(confirmCalls, 4)
    resolveConfirm.reject('cancel')
    assert.equal(await reEditedLeave, false)

    // dispose 后同时停用 beforeunload 与已注册的 onBeforeRouteLeave
    guard.dispose()
    assert.equal(listeners.get('beforeunload')?.size ?? 0, 0)
    assert.equal(await routeLeaveGuard(), true)
    assert.equal(confirmCalls, 4)

    // 自定义 confirmLeave 抛异常时安全拦截为 false，不产生未处理 rejection
    const guardWithThrowingConfirm = scope.run(() =>
      useUnsavedGuard({
        isDirty: vue.ref(true),
        enableRouteGuard: false,
        confirmLeave: async () => {
          throw new Error('confirm failed')
        },
      }),
    )
    assert.equal(await guardWithThrowingConfirm.confirmDiscard(), false)
    guardWithThrowingConfirm.dispose()

    // 销毁作用域自动清理剩余监听器
    scope.stop()
    assert.equal(listeners.get('beforeunload')?.size ?? 0, 0)
  } finally {
    scope.stop()
    if (originalWindow === undefined) delete globalThis.window
    else globalThis.window = originalWindow
  }
})

test('JobInlineBanner 正确组合 5 态、运行只读锁、防重入暂停与错误码本地化', async () => {
  const loader = createSrcLoader()
  const jobUi = loader.load('components/jobs/jobUi.ts')

  const emitted = []
  const comp = compileSfcSetup('components/jobs/JobInlineBanner.vue', {
    '@element-plus/icons-vue': {},
    'vue-i18n': {
      useI18n: () => ({
        t: (key, params = {}) => {
          if (key === 'backendErrors.llm.timeout') return `模型超时 ${params.seconds ?? ''}`.trim()
          if (key === 'jobs.banner.unknownError') return '任务执行失败，请稍后重试。'
          return key
        },
        te: (key) => key === 'backendErrors.llm.timeout',
      }),
    },
    '@/components/jobs/JobProgressBar.vue': {},
    '@/components/jobs/JobStatusBadge.vue': {},
    '@/components/jobs/jobUi': jobUi,
  })

  const props = vue.reactive({
    status: 'running',
    title: '正在生成分页脚本',
    summary: '2 / 8',
    percentage: 25,
    showPercentage: true,
    showProgress: undefined,
    lane: 'llm',
    locked: true,
    readOnlyLockNote: null,
    errorCode: null,
    errorParams: null,
    errorMessage: null,
    canPause: true,
    pausing: false,
    cancelRequested: false,
    pauseLabel: undefined,
    dismissible: true,
  })

  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (event, payload) => emitted.push([event, payload]),
      expose() {},
    }),
  )
  try {
    assert.equal(state.normalizedStatus.value, 'running')
    assert.equal(state.showLockNote.value, true)
    assert.equal(state.showPauseButton.value, true)
    assert.equal(state.shouldRenderProgress.value, true)
    assert.equal(state.resolvedError.value, null)

    state.handlePause()
    assert.deepEqual(emitted, [['pause', undefined]])

    // cancelRequested 或 pausing 状态下禁止重复触发 pause
    props.cancelRequested = true
    assert.equal(state.resolvedPauseLabel.value, 'jobs.actions.suspending')
    state.handlePause()
    assert.equal(emitted.length, 1)

    // 切为 failed 且 percentage 为 NaN 时不渲染进度条
    props.status = 'failed'
    props.percentage = Number.NaN
    props.cancelRequested = false
    props.errorCode = 'llm.timeout'
    props.errorParams = { seconds: 30 }
    await flush()
    assert.equal(state.showLockNote.value, false)
    assert.equal(state.showPauseButton.value, false)
    assert.equal(state.shouldRenderProgress.value, false)
    assert.equal(state.resolvedError.value, '模型超时 30')

    // 未知错误码回退到显式 errorMessage 或通用兜底，绝不暴露裸键名
    props.errorCode = 'unknown.internal_boom'
    props.errorMessage = '自定义降级提示'
    assert.equal(state.resolvedError.value, '自定义降级提示')
    props.errorMessage = null
    assert.equal(state.resolvedError.value, '任务执行失败，请稍后重试。')

    // 切为 succeeded 时隐藏错误与只读锁
    props.status = 'succeeded'
    assert.equal(state.resolvedError.value, null)
    assert.equal(state.showLockNote.value, false)
  } finally {
    scope.stop()
  }
})

test('ReturnToWorkspaceBar 与 shellNavigation 严格校验 return_to 并防止开放重定向', async () => {
  const loader = createSrcLoader()
  const nav = loader.load('components/layout/shellNavigation.ts')

  // 合法工作台路径保留完整查询参数并解析标题键
  assert.deepEqual(nav.resolveReturnToLocation('/scripts?project_id=2&script_id=14'), {
    fullPath: '/scripts?project_id=2&script_id=14',
    path: '/scripts',
    titleKey: 'routeTitles.scripts',
  })
  assert.deepEqual(nav.resolveReturnToLocation(['/outline?project_id=1', '/ignored']), {
    fullPath: '/outline?project_id=1',
    path: '/outline',
    titleKey: 'routeTitles.outline',
  })
  // 尾部多余斜杠须规范化，确保 vue-router 能精确匹配工作台路径
  assert.deepEqual(nav.resolveReturnToLocation('/outline///?project_id=1#top'), {
    fullPath: '/outline?project_id=1#top',
    path: '/outline',
    titleKey: 'routeTitles.outline',
  })

  // 非法或恶意地址全部拒绝
  for (const invalid of [
    null,
    undefined,
    '',
    '   ',
    'https://evil.example/outline',
    '//evil.example/outline',
    '/\\evil.example/outline',
    'javascript:alert(1)',
    '/settings',
    '/settings?tab=api',
    '/unknown-route',
    '/outline\r\nSet-Cookie: bad=1',
    '/outline\0?project_id=1',
  ]) {
    assert.equal(nav.resolveReturnToLocation(invalid), null, `Expected rejection for ${String(invalid)}`)
  }

  // buildSettingsTabLocation 生成指定设置页签链接并携带安全 return_to
  assert.deepEqual(nav.buildSettingsTabLocation('api', '/outline', '/outline?project_id=3'), {
    path: '/settings',
    query: { tab: 'api', return_to: '/outline?project_id=3' },
  })
  assert.deepEqual(
    nav.buildSettingsTabLocation('image-tools', '/settings', '/settings?tab=api', '/image-generation?project_id=3'),
    {
      path: '/settings',
      query: { tab: 'image-tools', return_to: '/image-generation?project_id=3' },
    },
  )

  // 组件测试：读取 route.query.return_to 并在点击时跳转和派发事件
  const route = vue.reactive({ query: { return_to: '/image-specs?project_id=5' } })
  const pushed = []
  const emitted = []
  let abortNextNavigation = false
  const comp = compileSfcSetup('components/layout/ReturnToWorkspaceBar.vue', {
    '@element-plus/icons-vue': {},
    'vue-i18n': {
      useI18n: () => ({
        t: (key, params) => (params ? `${key}:${JSON.stringify(params)}` : key),
      }),
    },
    'vue-router': {
      useRoute: () => route,
      useRouter: () => ({
        push: async (target) => {
          pushed.push(target)
          if (abortNextNavigation) {
            abortNextNavigation = false
            return { type: 4, from: { path: '/settings' }, to: { path: String(target) } }
          }
          return undefined
        },
      }),
    },
    '@/components/layout/shellNavigation': nav,
  })

  const props = vue.reactive({ returnTo: undefined, fallbackTo: null, hint: undefined })
  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (event, payload) => emitted.push([event, payload]),
      expose() {},
    }),
  )
  try {
    assert.equal(state.targetLocation.value, '/image-specs?project_id=5')
    assert.equal(state.actionLabel.value, 'returnBar.backToNamed:{"name":"routeTitles.imageSpecs"}')
    await state.handleReturn()
    assert.deepEqual(pushed, ['/image-specs?project_id=5'])
    assert.deepEqual(emitted, [['return', '/image-specs?project_id=5']])

    // 导航被未保存拦截取消时不得误派发 return 事件
    abortNextNavigation = true
    await state.handleReturn()
    assert.equal(pushed.length, 2)
    assert.equal(emitted.length, 1)

    // 非法 return_to 且无 fallback 时隐藏返回栏
    route.query = { return_to: '//evil.com' }
    await flush()
    assert.equal(state.targetLocation.value, null)

    // 配置 fallbackTo 时回退展示通用返回文案
    props.fallbackTo = { path: '/outline' }
    assert.deepEqual(state.targetLocation.value, { path: '/outline' })
    assert.equal(state.actionLabel.value, 'returnBar.backToWorkspace')
  } finally {
    scope.stop()
  }
})

test('WorkspaceContextBar 支持右侧工序交接按钮、禁用拦截与无项目名重复设计', async () => {
  const pushed = []
  const emitted = []
  const comp = compileSfcSetup('components/workspace/WorkspaceContextBar.vue', {
    '@element-plus/icons-vue': {},
    'vue-router': {
      useRouter: () => ({ push: async (target) => pushed.push(target) }),
    },
  })

  const props = vue.reactive({
    nextLabel: '前往分页脚本',
    nextTo: { path: '/scripts', query: { project_id: '1' } },
    nextDisabled: false,
    nextHint: undefined,
    ariaLabel: '大纲上下文',
    sticky: false,
  })
  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (event) => emitted.push(event),
      expose() {},
    }),
  )
  try {
    assert.equal(state.hasHandoff.value, true)
    await state.handleNext()
    assert.deepEqual(emitted, ['next'])
    assert.deepEqual(pushed, [{ path: '/scripts', query: { project_id: '1' } }])

    props.nextDisabled = true
    await state.handleNext()
    assert.equal(emitted.length, 1)
    assert.equal(pushed.length, 1)

    props.nextLabel = '   '
    assert.equal(state.hasHandoff.value, false)
  } finally {
    scope.stop()
  }
})

test('StageStatusStrip 默认保持 40px 单行收折，仅硬阻塞自动展开并支持行内快捷操作', async () => {
  const loader = createSrcLoader()
  const stageStatus = loader.load('components/workspace/stageStatus.ts')

  assert.equal(
    stageStatus.summarizeStageItems([
      { key: 'a', label: 'A', status: 'ready' },
      { key: 'b', label: 'B', status: 'notRequired' },
    ]).allReady,
    true,
  )
  const staleSummary = stageStatus.summarizeStageItems([
    { key: 'a', label: 'A', status: 'ready' },
    { key: 'b', label: 'B', status: 'stale' },
  ])
  assert.equal(staleSummary.hasAttention, true)
  assert.equal(staleSummary.overallTone, 'stale')
  assert.equal(staleSummary.staleCount, 1)

  const pushed = []
  const emitted = []
  let callbackCount = 0

  const comp = compileSfcSetup('components/workspace/StageStatusStrip.vue', {
    '@element-plus/icons-vue': {},
    'vue-i18n': {
      useI18n: () => ({
        t: (key, params) => (params ? `${key}:${JSON.stringify(params)}` : key),
      }),
    },
    'vue-router': {
      useRouter: () => ({ push: async (target) => pushed.push(target) }),
    },
    '@/components/workspace/stageStatus': stageStatus,
  })

  const props = vue.reactive({
    title: undefined,
    items: [
      { key: 'script', label: '脚本', status: 'ready', detail: '8 页' },
      { key: 'refs', label: '参考图', status: 'notRequired' },
    ],
    primaryActionLabel: '前往漫画出图',
    primaryActionTo: { path: '/image-generation' },
    primaryActionDisabled: false,
  })

  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (event, payload) => emitted.push([event, payload]),
      expose() {},
    }),
  )
  try {
    // 全部就绪默认收折；打开浮层时直接展开详情（不再二次折叠）
    assert.equal(state.summary.value.allReady, true)
    assert.equal(state.expanded.value, false)
    assert.equal(state.popoverVisible.value, false)

    state.popoverVisible.value = true
    assert.equal(state.popoverVisible.value, true)
    state.popoverVisible.value = false
    assert.equal(state.popoverVisible.value, false)

    // 出现非阻塞过期页时默认保持单行收折，并通过行内摘要和直达操作减少首屏占位
    const staleItem = {
      key: 'specs',
      label: '生图准备',
      status: 'stale',
      detail: '3 页提示词已过期',
      actionLabel: '仅重编过期页',
      onAction: () => {
        callbackCount += 1
      },
      to: { path: '/image-specs' },
    }
    props.items = [...props.items, staleItem]
    await flush()
    assert.equal(state.expanded.value, false)
    assert.equal(state.summary.value.overallTone, 'stale')
    assert.equal(state.summaryHeadline.value, '3 页提示词已过期')
    assert.equal(state.attentionBadges.value.length, 0)
    assert.equal(state.collapsedInlineDetail.value, '')

    // 升级为存在硬阻塞（blocked）时自动展开，且混合多类待办时主摘要与分类胶囊清晰分工
    props.items = [
      ...props.items,
      { key: 'tool', label: '生图工具', status: 'blocked' },
    ]
    await flush()
    assert.equal(state.expanded.value, true)
    assert.equal(state.summaryHeadline.value, 'stageStatus.attentionSummary:{"count":2}')
    assert.deepEqual(
      state.attentionBadges.value.map((b) => b.key),
      ['blocked', 'stale'],
    )

    // 空列表或仅含 notStarted 时绝不得误报 allReady
    props.items = [{ key: 'outline', label: '大纲', status: 'notStarted' }]
    await flush()
    assert.equal(state.summary.value.allReady, false)
    assert.equal(state.summaryHeadline.value, 'stageStatus.overview')
    assert.equal(state.expanded.value, false)

    // 行内动作同时执行回调、派发事件与路由跳转
    await state.handleItemAction(staleItem)
    assert.equal(callbackCount, 1)
    assert.equal(emitted[0][0], 'action')
    assert.equal(emitted[0][1].key, 'specs')
    assert.deepEqual(pushed, [{ path: '/image-specs' }])

    // 全部恢复就绪后自动收折
    props.items = [{ key: 'specs', label: '生图准备', status: 'ready' }]
    await flush()
    assert.equal(state.expanded.value, false)
    assert.equal(state.summaryHeadline.value, 'stageStatus.allReady')
    assert.equal(state.showReadyNote.value, false)

    // 顶部主动作
    await state.handlePrimaryAction()
    assert.equal(emitted[1][0], 'primaryAction')
    assert.deepEqual(pushed[1], { path: '/image-generation' })
  } finally {
    scope.stop()
  }

  // 结构核查：40px 单行状态条
  const stripSource = fs.readFileSync(path.join(SRC_ROOT, 'components/workspace/StageStatusStrip.vue'), 'utf8')
  assert.match(stripSource, /min-height:\s*40px/)
})

test('PageFolioBadge 与 formatPageFolio 正确格式化等宽页码并安全降级异常输入', () => {
  const loader = createSrcLoader()
  const { formatPageFolio } = loader.load('components/workspace/pageFolio.ts')

  assert.equal(formatPageFolio(1), 'P01')
  assert.equal(formatPageFolio(9), 'P09')
  assert.equal(formatPageFolio(12), 'P12')
  assert.equal(formatPageFolio(105), 'P105')
  assert.equal(formatPageFolio(0), 'P00')
  assert.equal(formatPageFolio('7'), 'P07')
  assert.equal(formatPageFolio('Cover'), 'Cover')
  assert.equal(formatPageFolio(-1), 'P--')
  assert.equal(formatPageFolio(Number.NaN), 'P--')
  assert.equal(formatPageFolio(null), 'P--')
  assert.equal(formatPageFolio('   '), 'P--')
  assert.equal(formatPageFolio(3, 'S', 3), 'S003')

  const comp = compileSfcSetup('components/workspace/PageFolioBadge.vue', {
    'vue-i18n': {
      useI18n: () => ({ t: (key, params) => `${key}:${params.page}` }),
    },
    '@/components/workspace/pageFolio': { formatPageFolio },
  })
  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup({ pageNo: 4, prefix: 'P', padWidth: 2, tone: 'default', size: 'md' }, { expose() {} }),
  )
  const sectionState = scope.run(() =>
    comp.setup({ pageNo: 3, prefix: 'S', padWidth: 2, tone: 'default', size: 'md' }, { expose() {} }),
  )
  try {
    assert.equal(state.formatted.value, 'P04')
    assert.equal(state.resolvedAriaLabel.value, 'imageGeneration.pages.pageLabel:4')
    assert.equal(sectionState.formatted.value, 'S03')
    assert.equal(sectionState.resolvedAriaLabel.value, 'S03')
  } finally {
    scope.stop()
  }
})

test('UnifiedQuickPicker 键盘快捷键、暗室灯箱、脚本/参考折叠条与无嵌套按钮合规', async () => {
  const loader = createSrcLoader()
  const quickPicker = loader.load('components/workspace/quickPicker.ts')

  const makeItem = (idx, overrides = {}) => ({
    key: `img-${idx}`,
    dataImageId: 100 + idx,
    imageUrl: `/api/objects/${idx}/content`,
    label: `候选 ${idx}`,
    ariaLabel: `第 1 页 · 候选 ${idx}`,
    statusLabel: '未选终稿',
    isFinal: false,
    canConfirm: true,
    confirmLabel: '设为终稿',
    confirmDisabled: false,
    ...overrides,
  })
  const items = [makeItem(1), makeItem(2), makeItem(3, { isFinal: true, canConfirm: false }), makeItem(4)]
  const baseState = {
    locked: false,
    busy: false,
    viewerOpen: false,
    canPrevious: true,
    canNext: true,
    items,
    highlightedKey: null,
    numberKeyAction: 'confirm',
  }

  // ←/→ 切页、1-4 选定、Space 放大、Esc 关闭
  assert.deepEqual(quickPicker.resolveQuickPickerKeyAction({ key: 'ArrowLeft' }, baseState), {
    type: 'move',
    direction: -1,
  })
  assert.deepEqual(quickPicker.resolveQuickPickerKeyAction({ key: 'ArrowRight' }, baseState), {
    type: 'move',
    direction: 1,
  })
  assert.equal(
    quickPicker.resolveQuickPickerKeyAction({ key: 'ArrowLeft' }, { ...baseState, canPrevious: false }).type,
    'none',
  )
  assert.equal(
    quickPicker.resolveQuickPickerKeyAction({ key: '2' }, baseState).type,
    'confirm',
  )
  assert.equal(
    quickPicker.resolveQuickPickerKeyAction({ key: '2' }, baseState).item.key,
    'img-2',
  )
  // 已选终稿项按数字键仅高亮不重复确认
  assert.equal(
    quickPicker.resolveQuickPickerKeyAction({ key: '3' }, baseState).type,
    'highlight',
  )
  // Space 优先放大当前高亮项，未高亮时放大首张有图候选
  assert.equal(
    quickPicker.resolveQuickPickerKeyAction({ key: ' ' }, baseState).item.key,
    'img-1',
  )
  assert.equal(
    quickPicker.resolveQuickPickerKeyAction({ key: ' ' }, { ...baseState, highlightedKey: 'img-4' }).item.key,
    'img-4',
  )
  // Esc 优先关闭放大层，其次仅放行已展开的下拉框/组合框，普通折叠面板 aria-expanded="true" 仍允许 Esc 关闭弹窗
  assert.deepEqual(
    quickPicker.resolveQuickPickerKeyAction({ key: 'Escape' }, { ...baseState, viewerOpen: true }),
    { type: 'closeViewer' },
  )
  assert.deepEqual(
    quickPicker.resolveQuickPickerKeyAction(
      {
        key: 'Escape',
        target: {
          getAttribute: (name) =>
            name === 'aria-expanded' ? 'true' : name === 'role' ? 'combobox' : null,
        },
      },
      baseState,
    ),
    { type: 'none' },
  )
  assert.deepEqual(
    quickPicker.resolveQuickPickerKeyAction(
      {
        key: 'Escape',
        target: {
          tagName: 'BUTTON',
          getAttribute: (name) => (name === 'aria-expanded' ? 'true' : null),
        },
      },
      baseState,
    ),
    { type: 'closeDialog' },
  )
  assert.deepEqual(quickPicker.resolveQuickPickerKeyAction({ key: 'Escape' }, baseState), {
    type: 'closeDialog',
  })
  assert.deepEqual(
    quickPicker.resolveQuickPickerKeyAction({ key: 'Escape' }, { ...baseState, busy: true }),
    { type: 'none' },
  )
  // 长按 repeat、中文输入法 isComposing 及分段控件焦点内均不得误触发快捷键
  assert.deepEqual(
    quickPicker.resolveQuickPickerKeyAction({ key: '1', repeat: true }, baseState),
    { type: 'none' },
  )
  assert.deepEqual(
    quickPicker.resolveQuickPickerKeyAction({ key: '1', isComposing: true }, baseState),
    { type: 'none' },
  )
  assert.deepEqual(
    quickPicker.resolveQuickPickerKeyAction(
      { key: 'ArrowRight', target: { getAttribute: (name) => (name === 'role' ? 'radio' : null) } },
      baseState,
    ),
    { type: 'none' },
  )
  // Space 在普通按钮焦点下不得劫持原生点击；在图片触发器焦点下优先放大该张候选图
  assert.deepEqual(
    quickPicker.resolveQuickPickerKeyAction({ key: ' ', target: { tagName: 'BUTTON' } }, baseState),
    { type: 'none' },
  )
  assert.equal(
    quickPicker.resolveQuickPickerKeyAction(
      {
        key: ' ',
        target: {
          tagName: 'BUTTON',
          classList: { contains: (cls) => cls === 'quick-image-trigger' },
          closest: (selector) =>
            selector === '[data-image-key]' ? { getAttribute: () => 'img-2' } : null,
        },
      },
      baseState,
    ).item.key,
    'img-2',
  )
  // 输入框内及带组合键时绝不拦截
  assert.deepEqual(
    quickPicker.resolveQuickPickerKeyAction({ key: '1', target: { tagName: 'INPUT' } }, baseState),
    { type: 'none' },
  )
  assert.deepEqual(
    quickPicker.resolveQuickPickerKeyAction({ key: '1', ctrlKey: true }, baseState),
    { type: 'none' },
  )

  // 运行 UnifiedQuickPicker 组件 setup 验证事件流、上下文折叠与切换滚动重置
  const emitted = []
  let keydownHandler = null
  const originalWindow = globalThis.window
  globalThis.window = {
    addEventListener: (_type, fn) => {
      keydownHandler = fn
    },
    removeEventListener: () => {
      keydownHandler = null
    },
  }

  let mountedCb = null
  let unmountCb = null
  const comp = compileSfcSetup('components/workspace/UnifiedQuickPicker.vue', {
    '@element-plus/icons-vue': {},
    vue: {
      ...vue,
      onMounted: (cb) => {
        mountedCb = cb
      },
      onBeforeUnmount: (cb) => {
        unmountCb = cb
      },
      useSlots: () => ({}),
    },
    'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
    '@/components/workspace/InfoTip.vue': {},
    '@/components/workspace/quickPicker': quickPicker,
  })

  const props = vue.reactive({
    dialogClass: 'comic-quick-dialog',
    title: '快速选图',
    help: '',
    sections: [{ key: 's1', items }],
    highlightedKey: undefined,
    busy: false,
    loading: false,
    alertTitle: null,
    emptyDescription: '空',
    positionText: '1 / 4 页',
    reachedEnd: false,
    reachedEndText: '',
    canPrevious: false,
    canNext: true,
    previousLabel: '上一页',
    nextLabel: '下一页',
    closeLabel: '关闭',
    previewLabel: '放大预览',
    noPreviewText: '无预览',
    resetScrollKey: 1,
    mediaHeight: 260,
    contextLabel: undefined,
    contextSummary: {
      summary: '林夏在雾港维修店听见异常信号',
      characterAction: '俯身贴近老旧机器',
      dialogue: '这声音不对劲……',
      references: [{ key: 'r1', url: '/api/objects/99/content', label: '林夏 · 脸部' }],
    },
    defaultContextExpanded: true,
    numberKeyAction: 'confirm',
  })

  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (event, payload) => emitted.push([event, payload]),
      expose() {},
    }),
  )
  try {
    mountedCb()
    assert.equal(state.showContextPanel.value, true)
    assert.equal(state.contextExpanded.value, true)

    // 按 Space 打开放大层，再按 Esc 只关放大层不关弹窗
    let prevented = false
    let stopped = false
    keydownHandler({
      key: ' ',
      preventDefault: () => {
        prevented = true
      },
      stopPropagation: () => {
        stopped = true
      },
    })
    assert.equal(prevented, true)
    assert.equal(state.previewIndex.value, 0)
    assert.equal(state.previewUrls.value.length, 4)

    keydownHandler({
      key: 'Escape',
      preventDefault: () => {},
      stopPropagation: () => {
        stopped = true
      },
    })
    assert.equal(stopped, true)
    assert.equal(state.previewIndex.value, null)
    assert.equal(emitted.length, 0)

    // 按数字键 2 高亮并触发 confirm('img-2')
    keydownHandler({
      key: '2',
      preventDefault: () => {},
      stopPropagation: () => {},
    })
    assert.equal(state.activeHighlightedKey.value, 'img-2')
    assert.deepEqual(emitted, [
      ['highlight', 'img-2'],
      ['confirm', 'img-2'],
    ])

    // 切换 resetScrollKey 自动清空内部高亮
    props.resetScrollKey = 2
    await flush()
    assert.equal(state.activeHighlightedKey.value, null)

    // 重复内容寻址 URL 时放大预览按 item.key 定位准确索引
    props.sections = [
      {
        key: 'dup',
        items: [
          makeItem(1, { key: 'dup-a', imageUrl: '/api/objects/same/content' }),
          makeItem(2, { key: 'dup-b', imageUrl: '/api/objects/same/content' }),
        ],
      },
    ]
    await flush()
    state.openPreview(props.sections[0].items[1])
    assert.equal(state.previewIndex.value, 1)
    state.closePreview()

    // 再次按 Esc 关闭弹窗且阻止冒泡
    let closeStopped = false
    keydownHandler({
      key: 'Escape',
      preventDefault: () => {},
      stopPropagation: () => {
        closeStopped = true
      },
    })
    assert.equal(closeStopped, true)
    assert.deepEqual(emitted.at(-1), ['close', undefined])

    unmountCb()
    assert.equal(keydownHandler, null)
  } finally {
    scope.stop()
    if (originalWindow === undefined) delete globalThis.window
    else globalThis.window = originalWindow
  }

  // 源码结构红线检查：绝无 <article role="button"> 嵌套交互元素；统一浅色纸面样式（无暗室 --c-lightbox-bg）；包装组件复用 UnifiedQuickPicker
  const unifiedSource = fs.readFileSync(path.join(SRC_ROOT, 'components/workspace/UnifiedQuickPicker.vue'), 'utf8')
  const comicSource = fs.readFileSync(path.join(SRC_ROOT, 'components/workspace/ComicQuickPicker.vue'), 'utf8')
  const refSource = fs.readFileSync(path.join(SRC_ROOT, 'components/referenceLibrary/ReferenceQuickPicker.vue'), 'utf8')

  assert.doesNotMatch(unifiedSource, /<article[^>]*role="button"/)
  assert.doesNotMatch(comicSource, /<article[^>]*role="button"/)
  assert.doesNotMatch(refSource, /<article[^>]*role="button"/)
  assert.doesNotMatch(unifiedSource, /--c-lightbox-bg/)
  assert.match(unifiedSource, /var\(--c-surface\)/)
  assert.match(unifiedSource, /var\(--c-canvas\)/)
  assert.match(unifiedSource, /unified-quick-select-popper/)
  assert.match(unifiedSource, /class="quick-image-trigger"/)
  assert.ok(
    unifiedSource.indexOf('class="quick-grid"') < unifiedSource.indexOf('class="quick-context"'),
    '候选图网格应始终渲染在本页脚本与参考图上下文条上方',
  )
  assert.match(comicSource, /<UnifiedQuickPicker/)
  assert.match(comicSource, /popper-class="unified-quick-select-popper"/)
  assert.match(refSource, /<UnifiedQuickPicker/)
  assert.match(refSource, /popper-class="unified-quick-select-popper"/)

  // 验证 ComicQuickPicker 与 ReferenceQuickPicker 包装组件 setup 映射与事件透传
  const comicEmits = []
  const comicComp = compileSfcSetup('components/workspace/ComicQuickPicker.vue', {
    'vue-i18n': {
      useI18n: () => ({
        t: (key, params, plural) =>
          plural !== undefined ? `${key}:${JSON.stringify(params)}:${plural}` : key,
      }),
    },
    '@/components/workspace/UnifiedQuickPicker.vue': {},
  })
  const comicScope = vue.effectScope()
  const comicState = comicScope.run(() =>
    comicComp.setup(
      {
        pages: [
          {
            page_id: 101,
            page_no: 1,
            selected_image_id: 5002,
            images: [
              { id: 5001, object_url: '/api/objects/1/content' },
              { id: 5002, object_url: '/api/objects/2/content' },
            ],
          },
        ],
        pageId: 101,
        savingImageId: null,
        loading: false,
        reachedEnd: false,
        pageContext: null,
      },
      { emit: (ev, val) => comicEmits.push([ev, val]), expose() {} },
    ),
  )
  try {
    assert.equal(comicState.sections.value.length, 1)
    assert.equal(comicState.sections.value[0].items.length, 2)
    assert.equal(comicState.sections.value[0].items[0].canConfirm, true)
    assert.equal(comicState.sections.value[0].items[1].isFinal, true)
    assert.equal(comicState.sections.value[0].items[1].canConfirm, false)
    assert.equal(
      comicState.positionText.value,
      'imageGeneration.quick.position:{"current":1,"total":1}:1',
    )
    comicState.handleConfirm('5001')
    comicState.handleConfirm('not-a-number')
    assert.deepEqual(comicEmits, [['confirm', 5001]])
  } finally {
    comicScope.stop()
  }

  const refComp = compileSfcSetup('components/referenceLibrary/ReferenceQuickPicker.vue', {
    '@element-plus/icons-vue': {},
    'vue-i18n': { useI18n: () => ({ locale: vue.ref('zh'), t: (key) => key }) },
    '@/components/workspace/UnifiedQuickPicker.vue': {},
    '@/utils/datetime': { formatLocalDateTime: () => '2026-10-01 09:00' },
  })
  const refScope = vue.effectScope()
  const refState = refScope.run(() =>
    refComp.setup(
      {
        categories: ['character', 'scene', 'prop'],
        category: 'character',
        owners: [{ key: 'char-1', category: 'character', name: '林夏', approvedCount: 1 }],
        ownerKey: 'char-1',
        sceneScope: 0,
        showSceneScope: false,
        sceneScopeOptions: [],
        outfitScope: 601,
        outfitScopeOptions: [{ id: 601, label: '维修工作服', approvedCount: 1 }],
        tasks: [
          {
            id: 8,
            tool_name: 'ComfyUI',
            status: 'succeeded',
            selected_roles: ['identity_face'],
            outfit_variant_id: null,
          },
          {
            id: 9,
            tool_name: 'ComfyUI',
            status: 'succeeded',
            selected_roles: ['identity_full_body'],
            outfit_variant_id: 601,
          },
        ],
        taskId: 9,
        candidates: [
          {
            key: 'image-1',
            imageUrl: '/api/objects/1/content',
            label: '候选 1',
            applicability: '维修工作服',
            approved: false,
            canApprove: true,
            target: { kind: 'image', id: 1, taskId: 9 },
          },
        ],
        assets: [
          {
            key: 'asset-2',
            imageUrl: '/api/objects/2/content',
            label: '脸部',
            applicability: null,
            approved: true,
            canApprove: false,
            target: { kind: 'asset', id: 2 },
          },
        ],
        selectedImageKey: null,
        busy: false,
        loading: false,
        unavailable: true,
        reachedEnd: false,
      },
      { emit: () => {}, expose() {} },
    ),
  )
  try {
    assert.equal(refState.sections.value.length, 2)
    assert.equal(refState.sections.value[0].items[0].confirmDisabled, true)
    assert.equal(refState.sections.value[1].items[0].isFinal, true)
    assert.match(refState.taskLabel(refState.sections.value ? { id: 8, tool_name: 'ComfyUI', status: 'succeeded', selected_roles: ['identity_face'], outfit_variant_id: null } : {}), /sharedFace/)
    assert.match(refState.taskLabel({ id: 9, tool_name: 'ComfyUI', status: 'succeeded', selected_roles: ['identity_full_body'], outfit_variant_id: 601 }), /维修工作服/)
    assert.equal(refState.outfitIndex.value, 1)
  } finally {
    refScope.stop()
  }
})

test('ComicStripPreviewModal 按 P01→Pn 排序、高亮空缺页、支持筛选与 Esc 分层关闭', async () => {
  const loader = createSrcLoader()
  const comicStrip = loader.load('components/workspace/comicStrip.ts')

  const unsortedPages = [
    { page_id: 30, page_no: 3, selected_image_id: null, images: [] },
    {
      page_id: 10,
      page_no: 1,
      selected_image_id: 101,
      images: [{ id: 101, object_url: '/api/objects/101/content' }],
      summary: '开场雨夜',
    },
    {
      page_id: 20,
      page_no: 2,
      selected_image_id: null,
      images: [
        { id: 201, object_url: '/api/objects/201/content' },
        { id: 202, object_url: '/api/objects/202/content' },
      ],
    },
  ]

  const entries = comicStrip.buildComicStripEntries(unsortedPages)
  assert.deepEqual(
    entries.map((e) => [e.folio, e.state]),
    [
      ['P01', 'selected'],
      ['P02', 'unselected'],
      ['P03', 'missing'],
    ],
  )
  assert.deepEqual(comicStrip.summarizeComicStrip(entries), {
    total: 3,
    selected: 1,
    unselected: 1,
    missing: 1,
    gapCount: 2,
  })

  const emitted = []
  const comp = compileSfcSetup('components/workspace/ComicStripPreviewModal.vue', {
    '@element-plus/icons-vue': {},
    'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
    '@/components/workspace/PageFolioBadge.vue': {},
    '@/components/workspace/comicStrip': comicStrip,
  })

  const props = vue.reactive({
    modelValue: true,
    pages: unsortedPages,
    title: undefined,
    initialPageId: null,
  })
  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (event, payload) => emitted.push([event, payload]),
      expose() {},
    }),
  )
  try {
    assert.equal(state.displayedEntries.value.length, 3)
    state.filterMode.value = 'missing'
    assert.deepEqual(
      state.displayedEntries.value.map((e) => e.folio),
      ['P02', 'P03'],
    )

    // 从 missing 筛选点击已选页快跳时，先切回 all 并等待 nextTick 后再滚动定位
    let scrolledPageId = null
    state.stripContainer.value = {
      querySelector: (selector) => {
        if (state.filterMode.value !== 'all') return null
        const m = selector.match(/data-strip-page-id="(\d+)"/)
        return m
          ? {
              scrollIntoView: () => {
                scrolledPageId = Number(m[1])
              },
            }
          : null
      },
    }
    await state.handleFolioJump(10)
    assert.equal(state.filterMode.value, 'all')
    assert.equal(scrolledPageId, 10)

    state.handleSelectPage(20)
    assert.deepEqual(emitted, [['selectPage', 20]])

    // 重复内容寻址 URL 时放大预览按 pageId 定位准确索引
    const dupPage4 = {
      page_id: 40,
      page_no: 4,
      selected_image_id: 401,
      images: [{ id: 401, object_url: '/api/objects/101/content' }],
    }
    props.pages = [...unsortedPages, dupPage4]
    await flush()
    state.openZoom(state.entries.value.find((entry) => entry.pageId === 40))
    assert.equal(state.viewerIndex.value, 1)

    // 放大选中图后按 Esc 仅关闭放大层，再次按 Esc 关闭整本连看弹窗且阻止冒泡
    let stripStopped = false
    state.handleKeydown({
      key: 'Escape',
      preventDefault: () => {},
      stopPropagation: () => {
        stripStopped = true
      },
    })
    assert.equal(stripStopped, true)
    assert.equal(state.viewerIndex.value, null)
    assert.equal(emitted.some(([ev]) => ev === 'update:modelValue'), false)

    // 若上层已叠加 UnifiedQuickPicker，连看弹窗不得截走 Esc
    const originalDoc = globalThis.document
    globalThis.document = {
      querySelector: (sel) => (sel.includes('.unified-quick-dialog') ? {} : null),
    }
    try {
      state.handleKeydown({ key: 'Escape', preventDefault: () => {}, stopPropagation: () => {} })
      assert.equal(emitted.some(([ev]) => ev === 'update:modelValue'), false)
    } finally {
      if (originalDoc === undefined) delete globalThis.document
      else globalThis.document = originalDoc
    }

    state.handleKeydown({ key: 'Escape', preventDefault: () => {}, stopPropagation: () => {} })
    assert.deepEqual(emitted.at(-1), ['update:modelValue', false])

    // 当空缺全部补齐后，筛选自动回退为全部页面
    state.filterMode.value = 'missing'
    props.pages = [unsortedPages[1]]
    await flush()
    assert.equal(state.filterMode.value, 'all')
  } finally {
    scope.stop()
  }

  // 结构核查：未生图（missing）页顶部操作栏不出现矛盾的“立即选图”按钮
  const stripModalSource = fs.readFileSync(
    path.join(SRC_ROOT, 'components/workspace/ComicStripPreviewModal.vue'),
    'utf8',
  )
  assert.match(stripModalSource, /v-if="entry\.state !== 'missing'"/)
})

test('EmptyGuidance 针对缺 LLM 与缺生图工具自动直链对应设置页并携带 return_to', async () => {
  const loader = createSrcLoader()
  const nav = loader.load('components/layout/shellNavigation.ts')

  const route = vue.reactive({
    path: '/outline',
    fullPath: '/outline?project_id=7',
    query: { project_id: '7' },
  })
  const pushed = []
  const emitted = []

  const comp = compileSfcSetup('components/workspace/EmptyGuidance.vue', {
    '@element-plus/icons-vue': {},
    'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
    'vue-router': {
      useRoute: () => route,
      useRouter: () => ({ push: async (target) => pushed.push(target) }),
    },
    '@/components/layout/shellNavigation': nav,
  })

  const props = vue.reactive({
    kind: 'missing-llm',
    title: undefined,
    description: undefined,
    actionLabel: undefined,
    actionTo: undefined,
    secondaryActionLabel: '次要动作',
    secondaryActionTo: { path: '/scripts' },
    compact: false,
  })
  const scope = vue.effectScope()
  const state = scope.run(() =>
    comp.setup(props, {
      emit: (event) => emitted.push(event),
      expose() {},
    }),
  )
  try {
    await state.handleAction()
    assert.deepEqual(pushed[0], {
      path: '/settings',
      query: { tab: 'api', return_to: '/outline?project_id=7' },
    })

    route.path = '/image-generation'
    route.fullPath = '/image-generation?project_id=7&script_id=12'
    props.kind = 'missing-image-tool'
    await state.handleAction()
    assert.deepEqual(pushed[1], {
      path: '/settings',
      query: { tab: 'image-tools', return_to: '/image-generation?project_id=7&script_id=12' },
    })

    await state.handleSecondaryAction()
    assert.deepEqual(pushed[2], { path: '/scripts' })
    assert.deepEqual(emitted, ['action', 'action', 'secondaryAction'])
  } finally {
    scope.stop()
  }
})

test('ReferenceImagePlan 使用稳定去重 key、语义 alt 与 min-width: 0，彻底消除 :key="index"', () => {
  const loader = createSrcLoader()
  const planMod = loader.load('components/workspace/referencePlan.ts')

  const keyed = planMod.buildKeyedReferenceItems(
    [
      { asset_id: 11, role: 'identity_face', owner: { key: 'char_linxia', name: '林夏' } },
      { asset_id: 11, role: 'identity_face', owner: { key: 'char_linxia', name: '林夏' } },
      { owner: { key: 'scene_shop' }, reason_code: 'reference.selection.not_needed' },
    ],
    'items',
  )
  assert.equal(new Set(keyed.map((entry) => entry.key)).size, 3)
  assert.notEqual(keyed[0].key, '0')
  assert.ok(keyed[1].key.endsWith('#2'))

  assert.equal(
    planMod.buildReferencePlanAlt(keyed[0].item, 1, {
      purposeLabel: '人物身份',
      roleLabel: '脸部参考图',
      orderLabel: '第1张',
    }),
    '林夏 · 脸部参考图',
  )
  assert.equal(
    planMod.buildReferencePlanAlt({}, 2, {
      orderLabel: '第2张',
    }),
    '第2张',
  )

  const planSource = fs.readFileSync(path.join(SRC_ROOT, 'components/workspace/ReferenceImagePlan.vue'), 'utf8')
  assert.doesNotMatch(planSource, /:key="index"/)
  assert.match(planSource, /:alt="imageAlt\(/)
  assert.match(planSource, /min-width:\s*0/)
})

test('messages.ts 复数管道在 vue-i18n 运行时对 0/1/2 全量正确，且术语、引号、省略号与零 Emoji 合规', async () => {
  const loader = createSrcLoader()
  const { messages } = loader.load('i18n/messages.ts')
  const { zh, en } = messages

  const { createI18n } = await import('vue-i18n')
  const i18nEn = createI18n({ legacy: false, locale: 'en', messages })
  const tEn = i18nEn.global.t

  // 1. 运行时检验全量关键英文复数条目在 0 / 1 / 2 下的语法正确性
  const pluralChecks = [
    ['reviewRules.requestBytes', (n) => [{ bytes: n }, n], /1 UTF-8 byte/, /2 UTF-8 bytes/],
    ['systemPrompts.count', (n) => [{ count: n }], /^1 prompt$/, /^2 prompts$/],
    ['systemPrompts.characters', (n) => [{ count: n }], /^1 char$/, /^2 chars$/],
    ['referenceInputs.capacity', (n) => [{ count: n }], /up to 1 image$/, /up to 2 images$/],
    ['referenceLibrary.readinessSummary', (n) => [{ count: n, pending: 1 }], /1 approved reference/, /2 approved references/],
    ['referenceLibrary.pendingUploads', (n) => [{ count: n }], /^1 image waiting/, /^2 images waiting/],
    ['referenceLibrary.requestCount', (n) => [{ count: n }], /^1 image request \(billed per tool\)$/, /^2 image requests \(billed per tool\)$/],
    ['referenceLibrary.batch.activityLabel', (n) => [{ total: n }, n], /^1 reference item$/, /^2 reference items$/],
    ['referenceLibrary.batch.subjectCount', (n) => [{ count: n }], /^1 subject$/, /^2 subjects$/],
    ['referenceLibrary.batch.taskCount', (n) => [{ count: n }], /^1 task$/, /^2 tasks$/],
    ['referenceLibrary.batch.requestCount', (n) => [{ count: n }], /^1 image request$/, /^2 image requests$/],
    ['referenceLibrary.batch.submitted', (n) => [{ count: n }], /^1 reference task submitted/, /^2 reference tasks submitted/],
    ['outline.readiness.characterCount', (n) => [{ count: n }], /^1 character identified$/, /^2 characters identified$/],
    ['scripts.filters.resultCount', (n) => [{ count: n }], /^1 page$/, /^2 pages$/],
    ['scripts.taskProgress.completed', (n) => [{ completed: 1, total: n }, n], /1 \/ 1 page complete$/, /1 \/ 2 pages complete$/],
    ['scripts.events.sectionPagesSaved', (n) => [{ sectionNo: 1, pageStart: 1, pageEnd: n, count: n }], /1 page$/, /2 pages$/],
    ['scripts.messages.reviewConfirm', (n) => [{ count: n }], /send 1 page script /, /send 2 page scripts /],
    ['scripts.messages.reviewSuccess', (n) => [{ count: n }], /^1 page script passed/, /^2 page scripts passed/],
    ['scripts.messages.reviewPartial', (n) => [{ passed: 3, failed: n }, n], /1 needs more edits$/, /2 need more edits$/],
    ['settings.llm.modelCount', (n) => [{ count: n }], /^1 model$/, /^2 models$/],
    ['imageGeneration.readiness.specProgress', (n) => [{ ready: 1, total: n }, n], /^1\/1 page ready$/, /^1\/2 pages ready$/],
    ['imageGeneration.readiness.resultProgress', (n) => [{ generated: 1, selected: 1, total: n }, n], /^1\/1 page has candidates/, /^1\/2 pages have candidates/],
    ['imageGeneration.actions.generateSelected', (n) => [{ count: n }], /^Generate 1 selected page$/, /^Generate 2 selected pages$/],
    ['imageGeneration.quick.candidateCount', (n) => [{ count: n }], /^1 candidate$/, /^2 candidates$/],
    ['imageGeneration.quick.position', (n) => [{ current: 1, total: n }, n], /^1 \/ 1 page$/, /^1 \/ 2 pages$/],
    ['imageGeneration.generation.missingScope', (n) => [{ count: n }], /Fill the 1 page /, /Fill the 2 pages /],
    ['imageGeneration.generation.selectedScope', (n) => [{ count: n }], /only 1 selected page /, /only 2 selected pages /],
    ['imageGeneration.consistency.candidateCount', (n) => [{ count: n }], /^1 candidate track$/, /^2 candidate tracks$/],
    ['imageGeneration.consistency.referenceBaseline', (n) => [{ count: n }], /^1 approved reference /, /^2 approved references /],
    ['imageGeneration.events.startText', (n) => [{ taskId: 9, total: n }, n], /, 1 page$/, /, 2 pages$/],
    ['imageGeneration.pages.warningCount', (n) => [{ count: n }], /^1 degradation warning$/, /^2 degradation warnings$/],
    ['imageGeneration.pages.resultCount', (n) => [{ count: n }], /^1 page$/, /^2 pages$/],
    ['visualSettings.readiness.assignmentPending', (n) => [{ count: n }], /^1 selection still lacks/, /^2 selections still lack/],
    ['visualSettings.readiness.referenceProgress', (n) => [{ completed: 1, total: n }, n], /^1\/1 character has approved/, /^1\/2 characters have approved/],
    ['visualSettings.review.approveAllConfirm', (n) => [{ count: n }], /^Approve 1 draft /, /^Approve all 2 drafts /],
    ['visualSettings.review.approvedCount', (n) => [{ count: n }], /^Approved 1 visual configuration$/, /^Approved 2 visual configurations$/],
    ['visualSettings.review.deleteBindings', (n) => [{ count: n, names: 'A' }], /^1 script binding will be cleared.*this item\.$/, /^2 script bindings will be cleared.*these items\.$/],
    ['visualSettings.review.archiveBindings', (n) => [{ count: n, names: 'A' }], /^1 script binding will be cleared.*this item\.$/, /^2 script bindings will be cleared.*these items\.$/],
    ['visualSettings.references.requestCount', (n) => [{ count: n }], /^1 image request total$/, /^2 image requests total$/],
    ['visualSettings.references.charactersCount', (n) => [{ count: n }], /^1 character$/, /^2 characters$/],
    ['visualSettings.references.degradations', (n) => [{ count: n }], /^1 degradation$/, /^2 degradations$/],
    ['imageSpecs.readiness.pageCount', (n) => [{ count: n }], /^1 page$/, /^2 pages$/],
    ['imageSpecs.readiness.specCount', (n) => [{ count: n }], /^about 1 prompt$/, /^about 2 prompts$/],
    ['imageSpecs.readiness.resultDetail', (n) => [{ pages: 1, total: n }, n], /^1\/1 page$/, /^1\/2 pages$/],
    ['imageSpecs.freshness.staleSummary', (n) => [{ count: n }], /^1 page has outdated prompts/, /^2 pages have outdated prompts/],
    ['imageSpecs.runtime.specProgress', (n) => [{ completed: 1, total: n }, n], /^1\/1 prompt completed$/, /^1\/2 prompts completed$/],
    ['imageSpecs.compilationStatus.pageProgress', (n) => [{ pages: 1, total: n }, n], /^1\/1 page$/, /^1\/2 pages$/],
    ['imageSpecs.compilationStatus.specProgress', (n) => [{ specs: 1, total: n }, n], /^1\/1 prompt$/, /^1\/2 prompts$/],
    ['imageSpecs.resultCount', (n) => [{ count: n }], /^1 page$/, /^2 pages$/],
    ['imageSpecs.eventCount', (n) => [{ count: n }], /^1 event$/, /^2 events$/],
    ['imageSpecs.specCount', (n) => [{ count: n }], /^1 prompt$/, /^2 prompts$/],
    ['imageSpecs.warningCount', (n) => [{ count: n }], /^1 warning$/, /^2 warnings$/],
    ['backendEvents.script.visual_settings.outfitCount', (n) => [{ count: n }], /^1 character look$/, /^2 character looks$/],
    ['backendEvents.script.visual_settings.sceneCount', (n) => [{ count: n }], /^1 scene setting$/, /^2 scene settings$/],
    ['backendEvents.script.sections.concurrent_started', (n) => [{ count: n }], /1 unfinished section$/, /2 unfinished sections concurrently$/],
    ['backendEvents.script.review_existing.started', (n) => [{ count: n }], /1 existing page$/, /2 existing pages with concurrent sections$/],
    ['backendEvents.script.section.validated', (n) => [{ sectionNo: 1, count: n }], /Saving 1 page$/, /Saving 2 pages$/],
    ['stageStatus.attentionSummary', (n) => [{ count: n }], /^1 item needs attention$/, /^2 items need attention$/],
    ['stageStatus.blockedSummary', (n) => [{ count: n }], /^1 item pending$/, /^2 items pending$/],
    ['stageStatus.staleSummary', (n) => [{ count: n }], /^1 outdated item$/, /^2 outdated items$/],
    ['stageStatus.pendingSummary', (n) => [{ count: n }], /^1 pending item$/, /^2 pending items$/],
    ['scripts.config.pagesCount', (n) => [{ count: n }], /^1 page$/, /^2 pages$/],
    ['imageGeneration.generation.pagesUnit', (n) => [n], /^page$/, /^pages$/],
    ['comicStrip.progressSummary', (n) => [{ selected: 1, total: n }, n], /^1 \/ 1 page finalized$/, /^1 \/ 2 pages finalized$/],
    ['comicStrip.missingCount', (n) => [{ count: n }], /^1 page missing$/, /^2 pages missing$/],
    ['comicStrip.unselectedHint', (n) => [{ count: n }], /^1 candidate available/, /^2 candidates available/],
  ]

  assert.ok(pluralChecks.length >= 42, `Expected at least 42 plural checks, got ${pluralChecks.length}`)
  for (const [key, buildArgs, singularRe, pluralRe] of pluralChecks) {
    const out1 = tEn(key, ...buildArgs(1))
    const out2 = tEn(key, ...buildArgs(2))
    const out0 = tEn(key, ...buildArgs(0))
    assert.match(out1, singularRe, `Singular failed for ${key}: "${out1}"`)
    assert.match(out2, pluralRe, `Plural(2) failed for ${key}: "${out2}"`)
    assert.doesNotMatch(out0, /\b1\s+[a-z]+s\b/i, `Zero failed for ${key}: "${out0}"`)
  }
  // 缺失数字时传入复数兜底档 2 不得误报 “1 page”
  assert.equal(tEn('imageGeneration.events.startText', { taskId: '9', total: '-' }, 2), 'Task #9 started, - pages')
  assert.equal(
    tEn('backendEvents.script.section.validated', { sectionNo: '1', count: '-' }, 2),
    'Section 1 passed validation. Saving - pages',
  )

  // 2. 术语统一校验：道具/Prop、已确认/Approved、待确认/Pending、已暂停/Paused
  const flattenValues = (obj, prefix = '') =>
    Object.entries(obj).flatMap(([k, v]) => {
      const next = prefix ? `${prefix}.${k}` : k
      if (v && typeof v === 'object' && !Array.isArray(v)) return flattenValues(v, next)
      if (Array.isArray(v)) return v.map((item, idx) => [`${next}[${idx}]`, item])
      return [[next, v]]
    })

  const zhEntries = flattenValues(zh)
  const enEntries = flattenValues(en)

  assert.equal(zh.referenceLibrary.categories.prop, '道具')
  assert.equal(zh.referenceInputs.prop, '道具')
  assert.equal(en.referenceInputs.prop, 'Prop')
  assert.equal(zh.visualSettings.status.draft, '待确认')
  assert.equal(en.visualSettings.status.draft, 'Pending')
  assert.equal(en.visualSettings.review.draft, 'Pending')
  assert.equal(zh.visualSettings.status.approved, '已确认')
  assert.equal(en.visualSettings.status.approved, 'Approved')
  assert.equal(en.visualSettings.review.approved, 'Approved')
  assert.equal(en.jobs.status.suspended, 'Paused')
  assert.equal(en.scripts.taskStatus.suspended, 'Paused')
  assert.equal(en.imageGeneration.batchStatuses.suspended, 'Paused')
  assert.equal(en.imageGeneration.consistency.statuses.suspended, 'Paused')
  assert.equal(en.imageSpecs.compilationStatus.statuses.suspended, 'Paused')

  // 3. 禁止旧术语残留、ASCII ...、不统一「」以及任何系统 Emoji
  const emojiRe = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u
  for (const [key, value] of zhEntries) {
    if (typeof value !== 'string') continue
    assert.equal(value.includes('物品'), false, `zh.${key} still contains "物品": ${value}`)
    assert.equal(value.includes('...'), false, `zh.${key} contains ASCII "...": ${value}`)
    assert.equal(/[「」"']/.test(value), false, `zh.${key} contains inconsistent quotes: ${value}`)
    assert.equal(emojiRe.test(value), false, `zh.${key} contains system emoji: ${value}`)
  }
  for (const [key, value] of enEntries) {
    if (typeof value !== 'string') continue
    assert.equal(value.includes('...'), false, `en.${key} contains ASCII "...": ${value}`)
    assert.equal(/["']/.test(value), false, `en.${key} contains straight quotes: ${value}`)
    assert.equal(/\bSuspended\b/.test(value), false, `en.${key} still uses "Suspended": ${value}`)
    assert.equal(emojiRe.test(value), false, `en.${key} contains system emoji: ${value}`)
  }

  // 4. 加载态与共享占位文案统一使用 …
  for (const val of [
    zh.projects.saving,
    zh.projects.loading,
    zh.projects.search,
    zh.projects.projectNamePlaceholder,
    en.projects.saving,
    en.projects.loading,
    en.projects.search,
    en.projects.projectNamePlaceholder,
    zh.systemPrompts.search,
    en.systemPrompts.search,
    zh.negativePresets.namePlaceholder,
    zh.negativePresets.tagPlaceholder,
    zh.negativePresets.nlPlaceholder,
    en.negativePresets.namePlaceholder,
    en.negativePresets.tagPlaceholder,
    en.negativePresets.nlPlaceholder,
    zh.outline.conversation.loadingSession,
    en.outline.conversation.loadingSession,
    zh.outline.conversation.streaming,
    en.outline.conversation.streaming,
    zh.outline.conversation.streamingHint,
    en.outline.conversation.streamingHint,
    zh.imageSpecs.runtime.specs,
    en.imageSpecs.runtime.specs,
  ]) {
    assert.ok(val.endsWith('…'), `Loading/placeholder copy should end with "…": ${val}`)
  }

  // 5. 新增道具删除保护与输出语言继承/前缀键中英对称
  assert.ok(zh.backendErrors.visual.prop_in_use)
  assert.ok(en.backendErrors.visual.prop_in_use)
  assert.ok(zh.aiOutputLanguage.useInheritedLanguage.includes('{current}'))
  assert.ok(en.aiOutputLanguage.useInheritedLanguage.includes('{current}'))
  assert.ok(zh.aiOutputLanguage.compactPrefix)
  assert.ok(en.aiOutputLanguage.compactPrefix)
})

test('api/errors.ts 保留结构化 params 并准确提取 409 活跃任务锁冲突', async () => {
  const loader = createSrcLoader()
  const {
    ApiError,
    parseApiErrorResponse,
    extractApiErrorParams,
    extractActiveJobConflict,
    apiErrorMessage,
  } = loader.load('api/errors.ts')

  const lockResp = new Response(
    JSON.stringify({
      detail: {
        code: 'job.already_active',
        message: '该目标已有任务运行中',
        params: {
          active_job_id: 77,
          active_job_kind: 'script_writing',
          active_job_status: 'running',
        },
      },
    }),
    { status: 409, headers: { 'Content-Type': 'application/json' } },
  )

  const lockErr = await parseApiErrorResponse(lockResp)
  assert.ok(lockErr instanceof ApiError)
  assert.equal(lockErr.status, 409)
  assert.equal(lockErr.code, 'job.already_active')
  assert.deepEqual(lockErr.params, {
    active_job_id: 77,
    active_job_kind: 'script_writing',
    active_job_status: 'running',
  })
  assert.deepEqual(extractActiveJobConflict(lockErr), {
    jobId: 77,
    kind: 'script_writing',
    status: 'running',
    code: 'job.already_active',
  })

  // script.edit_running 也识别为活跃任务冲突；支持字符串数字 ID
  const editErr = new ApiError('editing locked', {
    code: 'script.edit_running',
    status: 409,
    params: { active_job_id: '88', active_job_kind: 'script_planning', active_job_status: 'queued' },
  })
  assert.deepEqual(extractActiveJobConflict(editErr), {
    jobId: 88,
    kind: 'script_planning',
    status: 'queued',
    code: 'script.edit_running',
  })

  // 非 409、无 active_job_id 或非锁冲突码返回 null
  assert.equal(
    extractActiveJobConflict(
      new ApiError('bad', { code: 'job.already_active', status: 400, params: { active_job_id: 1 } }),
    ),
    null,
  )
  assert.equal(
    extractActiveJobConflict(
      new ApiError('in use', { code: 'visual.prop_in_use', status: 409, params: { asset_count: 2 } }),
    ),
    null,
  )
  assert.equal(
    extractActiveJobConflict(new ApiError('missing id', { code: 'job.already_active', status: 409 })),
    null,
  )

  // 其他结构化 params（如 section_no、page_no、asset_id、binding_count）完整透传并传给 i18n
  const planErr = await parseApiErrorResponse(
    new Response(
      JSON.stringify({
        detail: {
          code: 'visual.prop_in_use',
          message: '道具被占用',
          params: { asset_count: 3, task_count: 1, asset_id: 99, section_no: 2, page_no: 5 },
        },
      }),
      { status: 409 },
    ),
  )
  assert.deepEqual(extractApiErrorParams(planErr), {
    asset_count: 3,
    task_count: 1,
    asset_id: 99,
    section_no: 2,
    page_no: 5,
  })
  let receivedParams = null
  const msg = apiErrorMessage(
    planErr,
    (key, params) => {
      receivedParams = params
      return key === 'backendErrors.visual.prop_in_use' ? 'translated prop_in_use' : key
    },
    'fallback',
  )
  assert.equal(msg, 'translated prop_in_use')
  assert.deepEqual(receivedParams, planErr.params)
})

test('基础设计系统合规：theme-color、WCAG 对比度 Token、element-overrides 零硬编码色与精准 reduced-motion', () => {
  const indexHtml = fs.readFileSync(path.resolve(SRC_ROOT, '../index.html'), 'utf8')
  const tokensCss = fs.readFileSync(path.join(SRC_ROOT, 'assets/styles/tokens.css'), 'utf8')
  const overridesCss = fs.readFileSync(path.join(SRC_ROOT, 'assets/styles/element-overrides.css'), 'utf8')
  const surfacesCss = fs.readFileSync(path.join(SRC_ROOT, 'assets/styles/surfaces.css'), 'utf8')

  assert.match(indexHtml, /<meta\s+name="theme-color"\s+content="#F7F9FC"/i)

  // tokens.css 达标对比度
  assert.match(tokensCss, /--c-ink-muted:\s*#526075/)
  assert.match(tokensCss, /--c-ink-inverse:\s*#ffffff/)
  assert.match(tokensCss, /--c-accent:\s*#1565f0/)
  assert.match(tokensCss, /--c-job-failed-fg:\s*#c81e1e/)

  // element-overrides.css 全部引用 tokens.css 变量，无裸 hex / rgba，映射 light-5，textarea 使用 :focus-visible
  assert.equal(/#[0-9a-fA-F]{3,8}\b/.test(overridesCss), false, 'element-overrides.css must not hardcode hex colors')
  assert.equal(/rgba?\(/.test(overridesCss), false, 'element-overrides.css must not hardcode rgb/rgba colors')
  assert.match(overridesCss, /--el-color-success-light-5:\s*var\(--c-job-succeeded-border\)/)
  assert.match(overridesCss, /--el-color-warning-light-5:\s*var\(--c-job-suspended-border\)/)
  assert.match(overridesCss, /--el-color-danger-light-5:\s*var\(--c-job-failed-border\)/)
  assert.match(overridesCss, /\.el-textarea__inner:focus-visible/)
  assert.doesNotMatch(overridesCss, /\.el-textarea__inner:focus(?!-visible)\b/)

  // surfaces.css 吸顶滚动留白、标题 balance、transform skip-link 与精准 reduced-motion
  assert.match(surfacesCss, /scroll-padding-top:\s*calc\(var\(--topbar-height\) \+ 60px\)/)
  assert.match(surfacesCss, /text-wrap:\s*balance/)
  assert.match(surfacesCss, /\.skip-link[\s\S]*transform:\s*translateY\(/)
  assert.doesNotMatch(surfacesCss, /transition:\s*top\b/)
  assert.doesNotMatch(surfacesCss, /transition-duration:\s*0\.01ms/)
  assert.doesNotMatch(surfacesCss, /animation-duration:\s*0\.01ms/)
  assert.match(surfacesCss, /@media\s*\(prefers-reduced-motion:\s*reduce\)/)
})
