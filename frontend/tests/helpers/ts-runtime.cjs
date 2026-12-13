const fs = require('node:fs')
const path = require('node:path')
const Module = require('node:module')
const ts = require('typescript')
const vue = require('vue')

const SRC_ROOT = path.resolve(__dirname, '../../src')

/**
 * 面向 Node 原生测试的轻量 TS 模块加载器：按需编译 frontend/src 下的真实源码，
 * 支持 @/ 别名与相对路径解析，并允许测试仅替换外部 API/DOM 边界。
 */
function createSrcLoader(overrides = {}, globals = {}) {
  const cache = new Map()

  const resolveTsFile = (fromFile, specifier) => {
    let basePath
    if (specifier.startsWith('@/')) {
      basePath = path.join(SRC_ROOT, specifier.slice(2))
    } else if (specifier.startsWith('.')) {
      basePath = path.resolve(path.dirname(fromFile), specifier)
    } else {
      return null
    }
    const candidates = [
      basePath,
      `${basePath}.ts`,
      `${basePath}.js`,
      path.join(basePath, 'index.ts'),
      path.join(basePath, 'index.js'),
    ]
    return candidates.find((candidate) => fs.existsSync(candidate) && fs.statSync(candidate).isFile()) ?? null
  }

  const load = (relOrAbsPath) => {
    const absPath = path.isAbsolute(relOrAbsPath)
      ? relOrAbsPath
      : resolveTsFile(path.join(SRC_ROOT, '_entry.ts'), relOrAbsPath.startsWith('@/') ? relOrAbsPath : `./${relOrAbsPath}`)
    if (!absPath) {
      throw new Error(`Unable to resolve source file: ${relOrAbsPath}`)
    }
    if (cache.has(absPath)) {
      return cache.get(absPath).exports
    }
    const source = fs.readFileSync(absPath, 'utf8')
    const compiled = ts.transpileModule(source, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        esModuleInterop: true,
      },
      fileName: absPath,
    }).outputText

    const mod = new Module(absPath, module)
    mod.filename = absPath
    mod.paths = module.paths
    cache.set(absPath, mod)

    mod.require = (id) => {
      if (Object.hasOwn(overrides, id)) return overrides[id]
      if (id === 'vue') return overrides.vue ?? vue
      if (id === 'pinia') {
        return overrides.pinia ?? {
          defineStore: (_name, setup) => setup,
          storeToRefs: (store) => store,
        }
      }
      const resolved = resolveTsFile(absPath, id)
      if (resolved) {
        const aliasKey = `@/${path.relative(SRC_ROOT, resolved).replace(/\\/g, '/').replace(/\.ts$/, '')}`
        if (Object.hasOwn(overrides, aliasKey)) return overrides[aliasKey]
        return load(resolved)
      }
      return require(id)
    }

    const previousGlobals = new Map()
    for (const [key, value] of Object.entries(globals)) {
      previousGlobals.set(key, Object.getOwnPropertyDescriptor(globalThis, key))
      globalThis[key] = value
    }
    try {
      mod._compile(compiled, absPath)
    } finally {
      for (const [key, desc] of previousGlobals.entries()) {
        if (desc === undefined) delete globalThis[key]
        else Object.defineProperty(globalThis, key, desc)
      }
    }
    return mod.exports
  }

  return { load }
}

/** 构造可精确驱动 open/event/error/close 生命周期的离线 EventSource 测试替身。 */
function createFakeEventSource() {
  const instances = []

  class FakeEventSource {
    static CONNECTING = 0
    static OPEN = 1
    static CLOSED = 2

    constructor(url) {
      this.url = url
      this.readyState = FakeEventSource.CONNECTING
      this.onopen = null
      this.onerror = null
      this.closed = false
      this._listeners = new Map()
      instances.push(this)
    }

    addEventListener(type, listener) {
      if (!this._listeners.has(type)) this._listeners.set(type, new Set())
      this._listeners.get(type).add(listener)
    }

    removeEventListener(type, listener) {
      this._listeners.get(type)?.delete(listener)
    }

    close() {
      this.closed = true
      this.readyState = FakeEventSource.CLOSED
    }

    emitOpen() {
      if (this.closed) return
      this.readyState = FakeEventSource.OPEN
      this.onopen?.({ type: 'open' })
      for (const listener of Array.from(this._listeners.get('open') ?? [])) {
        listener({ type: 'open' })
      }
    }

    emitEvent(type, payload, seq = 0) {
      if (this.closed) return
      if (this.readyState === FakeEventSource.CONNECTING) {
        this.readyState = FakeEventSource.OPEN
      }
      const event = {
        type,
        data: typeof payload === 'string' ? payload : JSON.stringify(payload),
        lastEventId: seq > 0 ? String(seq) : '',
      }
      for (const listener of Array.from(this._listeners.get(type) ?? [])) {
        listener(event)
      }
    }

    emitConnectionError(nextReadyState = FakeEventSource.CLOSED) {
      if (this.closed) return
      this.readyState = nextReadyState
      const event = { type: 'error' }
      this.onerror?.(event)
      for (const listener of Array.from(this._listeners.get('error') ?? [])) {
        listener(event)
      }
    }
  }

  return { FakeEventSource, instances }
}

module.exports = {
  createSrcLoader,
  createFakeEventSource,
}
