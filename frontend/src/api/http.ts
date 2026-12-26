import { currentApiLocale, parseApiErrorResponse } from './errors'

export type QueryValue = string | number | boolean | null | undefined
export type QueryParams = Record<string, QueryValue> | URLSearchParams

export type RequestOptions = RequestInit & {
  query?: QueryParams
}

/** 拼接查询参数，自动忽略 undefined 与 null，避免各 API 模块手写字符串拼接。 */
export const buildRequestUrl = (url: string, query?: QueryParams): string => {
  if (!query) return url
  const params =
    query instanceof URLSearchParams ? new URLSearchParams(query) : new URLSearchParams()
  if (!(query instanceof URLSearchParams)) {
    for (const [key, value] of Object.entries(query)) {
      if (value === undefined || value === null) continue
      params.set(key, String(value))
    }
  }
  const serialized = params.toString()
  if (!serialized) return url
  return `${url}${url.includes('?') ? '&' : '?'}${serialized}`
}

const isFormDataBody = (body: BodyInit | null | undefined): boolean =>
  typeof FormData !== 'undefined' && body instanceof FormData

const buildRequestHeaders = (options: RequestInit): Headers => {
  const headers = new Headers(options.headers)
  const locale = currentApiLocale()
  if (!headers.has('X-Locale')) headers.set('X-Locale', locale)
  if (!headers.has('Accept-Language')) headers.set('Accept-Language', locale)
  // FormData 需要由浏览器自动生成 multipart boundary，禁止强行覆盖 Content-Type。
  if (!isFormDataBody(options.body) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  return headers
}

export type DrawingScope = {
  id: number
  project_id: number
  script_id: number
  render_project_id: number
  render_script_id: number
}

let drawing: DrawingScope | null = null
let drawingController = new AbortController()

export const currentDrawing = () => drawing

/** 判断错误是否为主动取消或切换绘制作用域引发的 AbortError，不应弹为业务加载失败。 */
export const isAbortError = (error: unknown): boolean =>
  error !== null &&
  typeof error === 'object' &&
  'name' in error &&
  (error as { name?: unknown }).name === 'AbortError'

/** 判断指定作者项目或剧本是否已脱离当前激活的绘制作用域（通常在等待 DrawingPicker 切换并重挂视图）。 */
export const isOutsideDrawingScope = (
  projectId?: number | null,
  scriptId?: number | null,
): boolean => {
  const scope = drawing
  if (!scope) return false
  if (projectId != null && scope.project_id !== projectId) return true
  if (scriptId != null && scope.script_id !== scriptId) return true
  return false
}

export function setDrawingScope(scope: DrawingScope | null) {
  drawingController.abort()
  drawingController = new AbortController()
  drawing = scope
}

/** 路由始终使用作者项目和剧本。绘制请求在发送前绑定版本，并单独核对资源归属。 */
function scopedUrl(url: string, method: string | undefined) {
  const scope = drawing
  const visual =
    /^\/api\/(visual-settings|references|image-specs|image-generation|consistency-evaluations)\//.test(
      url,
    ) &&
    !/^\/api\/(references\/catalog|image-specs\/presets|image-generation\/tools)(\/|$)/.test(url)
  const reading =
    (!method || method === 'GET') &&
    (/^\/api\/scripts\/\d+\/(pages|characters|scenes)$/.test(url) ||
      /^\/api\/outline\/projects\/\d+\/characters$/.test(url))
  if (!scope || (!visual && !reading)) return { url, scope: null }
  const endpoint = url.replace(/\/(projects|scripts)\/(\d+)(?=\/|$)/, (_match, kind, raw) => {
    const project = kind === 'projects'
    if (Number(raw) !== (project ? scope.project_id : scope.script_id))
      throw new DOMException('Scope changed', 'AbortError')
    return '/' + kind + '/' + (project ? scope.render_project_id : scope.render_script_id)
  })
  return { url: buildRequestUrl(endpoint, { drawing_version_id: scope.id }), scope }
}

/** 仅转换响应中的资源归属。冻结快照、提示词和任务参数始终保留原样。 */
function restoreOwner<T>(value: T, scope: DrawingScope | null): T {
  if (!scope || !value || typeof value !== 'object') return value
  if (Array.isArray(value)) {
    for (const row of value) restoreOwner(row, scope)
  } else {
    const item = value as Record<string, unknown>
    if (item.project_id === scope.render_project_id) item.project_id = scope.project_id
    if (item.script_id === scope.render_script_id) item.script_id = scope.script_id
    for (const key of ['items', 'job', 'task', 'tasks', 'script', 'characters', 'bindings']) {
      if (key in item) restoreOwner(item[key], scope)
    }
  }
  return value
}

/**
 * 统一 HTTP 请求封装：自动附加语言头、处理 204/空响应、透传 AbortSignal 并映射后端稳定错误码。
 */
export const request = async <T>(url: string, options: RequestOptions = {}): Promise<T> => {
  const { query, ...init } = options
  const binding = scopedUrl(url, init.method)
  const active = drawingController
  const response = await fetch(buildRequestUrl(binding.url, query), {
    ...init,
    ...(binding.scope && !init.signal ? { signal: active.signal } : {}),
    headers: buildRequestHeaders(init),
  })

  if (binding.scope && active.signal.aborted) throw new DOMException('Scope changed', 'AbortError')
  if (!response.ok) {
    throw await parseApiErrorResponse(response)
  }

  if (response.status === 204 || response.status === 205) {
    return undefined as T
  }

  if (response.headers?.get?.('content-length') === '0') {
    return undefined as T
  }

  if (typeof response.text === 'function') {
    const text = await response.text()
    if (!text.trim()) {
      return undefined as T
    }
    return restoreOwner(JSON.parse(text) as T, binding.scope)
  }

  return restoreOwner((await response.json()) as T, binding.scope)
}
