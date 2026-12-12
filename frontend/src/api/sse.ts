import { ApiError, apiHeaders, normalizeBackendError, parseApiErrorResponse } from './errors'

export type SseFrame = {
  event: string
  id: string | null
  data: string
}

export type StreamSseOptions = {
  url: string
  method?: 'POST' | 'GET'
  body?: unknown
  headers?: Record<string, string>
  signal?: AbortSignal
  onEvent: (frame: SseFrame) => void
}

/** 增量 SSE 行/帧解析器：按 WHATWG EventStream 规则处理任意分片边界的 CRLF/LF/CR 换行。 */
export const createSseParser = (onEvent: (frame: SseFrame) => void) => {
  let lineBuffer = ''
  let pendingCr = false
  let event = 'message'
  let id: string | null = null
  let dataLines: string[] = []
  let hasField = false

  const dispatchFrame = () => {
    if (hasField && dataLines.length > 0) {
      onEvent({
        event,
        id,
        data: dataLines.join('\n'),
      })
    }
    event = 'message'
    id = null
    dataLines = []
    hasField = false
  }

  const processLine = (line: string) => {
    if (line === '') {
      dispatchFrame()
      return
    }
    if (line.startsWith(':')) {
      return
    }
    const colonIndex = line.indexOf(':')
    const field = colonIndex === -1 ? line : line.slice(0, colonIndex)
    let value = colonIndex === -1 ? '' : line.slice(colonIndex + 1)
    if (value.startsWith(' ')) {
      value = value.slice(1)
    }
    if (field === 'event') {
      event = value.trim() || 'message'
      hasField = true
    } else if (field === 'data') {
      dataLines.push(value)
      hasField = true
    } else if (field === 'id') {
      id = value
      hasField = true
    }
  }

  const feed = (chunk: string) => {
    let start = 0
    for (let index = 0; index < chunk.length; index += 1) {
      const ch = chunk[index]
      if (pendingCr) {
        pendingCr = false
        if (ch === '\n') {
          start = index + 1
          continue
        }
      }
      if (ch === '\r' || ch === '\n') {
        const line = lineBuffer + chunk.slice(start, index)
        lineBuffer = ''
        processLine(line)
        if (ch === '\r') {
          pendingCr = true
        }
        start = index + 1
      }
    }
    if (start < chunk.length) {
      lineBuffer += chunk.slice(start)
    }
  }

  const flush = () => {
    pendingCr = false
    if (lineBuffer.length > 0) {
      const remaining = lineBuffer
      lineBuffer = ''
      processLine(remaining)
    }
    dispatchFrame()
  }

  return { feed, flush }
}

/** 解析单个 SSE 事件块：兼容 CRLF/LF/CR 换行、跳过注释心跳帧、拼接多行 data 字段。 */
export const parseSseChunk = (chunk: string): SseFrame | null => {
  let result: SseFrame | null = null
  const parser = createSseParser((frame) => {
    if (result === null) {
      result = frame
    }
  })
  parser.feed(chunk)
  parser.flush()
  return result
}

/** 安全解析 SSE 帧中的 JSON 载荷；空载荷返回空对象，非法 JSON 抛出 ApiError。 */
export const parseSseJsonData = <T = Record<string, unknown>>(frame: SseFrame): T => {
  if (!frame.data.trim()) {
    return {} as T
  }
  try {
    return JSON.parse(frame.data) as T
  } catch (error) {
    throw new ApiError(
      error instanceof Error && error.message ? `Invalid SSE JSON payload: ${error.message}` : 'Invalid SSE JSON payload',
      { payload: frame.data },
    )
  }
}

/** 把后端 sse_error_payload 转为统一的 ApiError，保留稳定错误码。 */
export const ssePayloadToApiError = (payload: unknown, fallbackMessage = 'Stream error'): ApiError => {
  const normalized = normalizeBackendError(payload)
  return new ApiError(normalized.message || fallbackMessage, {
    code: normalized.code,
    payload,
  })
}

/**
 * 统一的 POST-SSE 流客户端（当前仅用于交互式大纲对话流）：
 * 支持 AbortSignal、CRLF/多字节分片边界、跳过心跳注释帧，并在 HTTP 失败时提前抛出 ApiError。
 */
export const streamSse = async ({
  url,
  method = 'POST',
  body,
  headers,
  signal,
  onEvent,
}: StreamSseOptions): Promise<void> => {
  const mergedHeaders = apiHeaders({
    Accept: 'text/event-stream',
    ...headers,
  })

  const response = await fetch(url, {
    method,
    headers: mergedHeaders,
    body: body === undefined ? undefined : typeof body === 'string' ? body : JSON.stringify(body),
    signal,
  })

  if (!response.ok) {
    throw await parseApiErrorResponse(response)
  }
  if (response.body === null) {
    throw new ApiError('Missing SSE response stream')
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  const parser = createSseParser(onEvent)

  try {
    while (true) {
      const { done, value } = await reader.read()
      const decoded = done ? decoder.decode() : decoder.decode(value, { stream: true })
      if (decoded) {
        parser.feed(decoded)
      }
      if (done) {
        parser.flush()
        break
      }
    }
  } finally {
    await reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}
