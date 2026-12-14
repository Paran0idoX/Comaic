export type BackendErrorParams = Record<string, unknown>

export type BackendErrorPayload = {
  code?: string
  message?: string
  debug_message?: string
  params?: BackendErrorParams
}

export type ActiveJobConflict = {
  jobId: number
  kind: string | null
  status: string | null
  code: string
}

export class ApiError extends Error {
  code?: string
  status?: number
  payload?: unknown
  params?: BackendErrorParams

  constructor(
    message: string,
    options: {
      code?: string
      status?: number
      payload?: unknown
      params?: BackendErrorParams
    } = {},
  ) {
    super(message)
    this.name = 'ApiError'
    this.code = options.code
    this.status = options.status
    this.payload = options.payload
    this.params = options.params
  }
}

const isPlainRecord = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value)

const extractParamsRecord = (value: unknown): BackendErrorParams | undefined => {
  if (!isPlainRecord(value)) return undefined
  return Object.keys(value).length > 0 ? { ...value } : undefined
}

const toPositiveInt = (value: unknown): number | null => {
  if (typeof value === 'number' && Number.isInteger(value) && value > 0) return value
  if (typeof value === 'string' && /^\d+$/.test(value.trim())) {
    const parsed = Number(value.trim())
    if (Number.isInteger(parsed) && parsed > 0) return parsed
  }
  return null
}

const ACTIVE_JOB_CONFLICT_CODES = new Set(['job.already_active', 'script.edit_running'])

// 与 vue-i18n 的 localStorage key 保持一致，让后端也能按当前界面语言返回文案。
export const currentApiLocale = (): string => {
  try {
    if (typeof localStorage === 'undefined') return 'zh'
    return localStorage.getItem('comaic-locale') || 'zh'
  } catch {
    return 'zh'
  }
}

export const apiHeaders = (headers: HeadersInit = {}): HeadersInit => ({
  'Content-Type': 'application/json',
  'X-Locale': currentApiLocale(),
  'Accept-Language': currentApiLocale(),
  ...headers,
})

export const parseApiErrorResponse = async (response: Response): Promise<ApiError> => {
  const text = await response.text()
  let payload: unknown = text

  if (text) {
    try {
      payload = JSON.parse(text)
    } catch {
      payload = text
    }
  }

  const backendError = normalizeBackendError(payload)
  return new ApiError(backendError.message || response.statusText, {
    code: backendError.code,
    status: response.status,
    payload,
    params: backendError.params,
  })
}

export const normalizeBackendError = (payload: unknown): BackendErrorPayload => {
  if (isPlainRecord(payload)) {
    const detail = payload.detail
    if (typeof detail === 'string') {
      return {
        message: detail,
      }
    }
    if (isPlainRecord(detail)) {
      return {
        code: typeof detail.code === 'string' ? detail.code : undefined,
        message: typeof detail.message === 'string' ? detail.message : undefined,
        debug_message:
          typeof detail.debug_message === 'string' ? detail.debug_message : undefined,
        params: extractParamsRecord(detail.params),
      }
    }
    return {
      code: typeof payload.code === 'string' ? payload.code : undefined,
      message: typeof payload.message === 'string' ? payload.message : undefined,
      debug_message: typeof payload.debug_message === 'string' ? payload.debug_message : undefined,
      params: extractParamsRecord(payload.params),
    }
  }

  return {
    message: typeof payload === 'string' ? payload : undefined,
  }
}

/** 读取 ApiError 或后端错误对象上的结构化参数（如 section_no、page_no、asset_id、binding_count）。 */
export const extractApiErrorParams = (error: unknown): BackendErrorParams | null => {
  if (error === null || typeof error !== 'object') return null
  const candidate = error as { params?: unknown; payload?: unknown }
  const direct = extractParamsRecord(candidate.params)
  if (direct) return direct
  if (candidate.payload !== undefined) {
    return normalizeBackendError(candidate.payload).params ?? null
  }
  return null
}

/**
 * 从 409 活跃任务锁冲突中提取占用任务信息，供各工作台一键跳转查看或暂停占用任务。
 */
export const extractActiveJobConflict = (error: unknown): ActiveJobConflict | null => {
  if (error === null || typeof error !== 'object') return null
  const candidate = error as {
    code?: unknown
    status?: unknown
    params?: unknown
    payload?: unknown
  }
  const code = typeof candidate.code === 'string' ? candidate.code : undefined
  if (!code || !ACTIVE_JOB_CONFLICT_CODES.has(code)) return null
  if (typeof candidate.status === 'number' && candidate.status !== 409) return null

  const params = extractApiErrorParams(candidate)
  if (!params) return null

  const jobId = toPositiveInt(params.active_job_id)
  if (jobId === null) return null

  const kind =
    typeof params.active_job_kind === 'string' && params.active_job_kind.trim()
      ? params.active_job_kind.trim()
      : null
  const status =
    typeof params.active_job_status === 'string' && params.active_job_status.trim()
      ? params.active_job_status.trim()
      : null

  return {
    jobId,
    kind,
    status,
    code,
  }
}

export const apiErrorMessage = (
  error: unknown,
  t: (key: string, params?: Record<string, unknown>) => string,
  fallback: string,
): string => {
  if (error instanceof ApiError && error.code) {
    const key = `backendErrors.${error.code}`
    const translated = error.params ? t(key, error.params) : t(key)
    if (translated !== key) {
      return translated
    }
  }
  if (error instanceof Error && error.message) {
    return error.message
  }
  return fallback
}
