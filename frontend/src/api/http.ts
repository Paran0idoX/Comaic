import { currentApiLocale, parseApiErrorResponse } from './errors'

export type QueryValue = string | number | boolean | null | undefined
export type QueryParams = Record<string, QueryValue> | URLSearchParams

export type RequestOptions = RequestInit & {
  query?: QueryParams
}

/** 拼接查询参数，自动忽略 undefined 与 null，避免各 API 模块手写字符串拼接。 */
export const buildRequestUrl = (url: string, query?: QueryParams): string => {
  if (!query) return url
  const params = query instanceof URLSearchParams ? new URLSearchParams(query) : new URLSearchParams()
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

/**
 * 统一 HTTP 请求封装：自动附加语言头、处理 204/空响应、透传 AbortSignal 并映射后端稳定错误码。
 */
export const request = async <T>(url: string, options: RequestOptions = {}): Promise<T> => {
  const { query, ...init } = options
  const response = await fetch(buildRequestUrl(url, query), {
    ...init,
    headers: buildRequestHeaders(init),
  })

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
    return JSON.parse(text) as T
  }

  return (await response.json()) as T
}
