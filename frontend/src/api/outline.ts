import type { ApiError } from './errors'
import { request } from './http'
import type { BackgroundJob } from './jobs'
import type { AIOutputLanguage } from './settings'
import { parseSseJsonData, ssePayloadToApiError, streamSse } from './sse'

export type OutlineVersion = {
  version_id: number
  version_no: number
  outline: string
  status: string
  created_at: string
  confirmed_at: string | null
  characters: OutlineCharacter[]
}

export type OutlineCharacter = {
  id: number
  outline_version_id: number
  character_key: string
  name: string
  role: string
  background: string
  appearance: string
  negative_constraints: string
  default_hairstyle: string
  default_clothing: string
  default_accessories: string
  default_color_palette: string
  created_at: string
  updated_at: string
}

export type OutlineSession = {
  session_id: number
  project_id: number
  thread_id: string
  purpose: string
  outline_versions: OutlineVersion[]
  messages: OutlineMessage[]
}

export type OutlineMessage = {
  role: 'user' | 'agent'
  content: string
}

export type StreamOutlineChatOptions = {
  threadId: string
  message: string
  outputLanguage?: AIOutputLanguage | null
  signal?: AbortSignal
  onToken: (text: string) => void
  onOutline?: (outline: OutlineVersion) => void
  onSnapshotJob?: (job: BackgroundJob) => void
  onDone: (threadId: string, snapshotJob?: BackgroundJob | null) => void
  onError: (error: ApiError) => void
}

export const resolveOutlineSession = (projectId: number): Promise<OutlineSession> =>
  request<OutlineSession>('/api/outline/sessions/resolve', {
    method: 'POST',
    body: JSON.stringify({ project_id: projectId }),
  })

export const confirmOutlineVersion = (versionId: number): Promise<OutlineVersion> =>
  request<OutlineVersion>(`/api/outline/versions/${versionId}/confirm`, {
    method: 'POST',
  })

/** 交互式逐 token 大纲对话：复用统一 POST-SSE 客户端，并接收后台 outline_snapshot Job 句柄。 */
export const streamOutlineChat = async ({
  threadId,
  message,
  outputLanguage,
  signal,
  onToken,
  onOutline,
  onSnapshotJob,
  onDone,
  onError,
}: StreamOutlineChatOptions): Promise<void> => {
  const body: Record<string, unknown> = {
    thread_id: threadId,
    message,
  }
  if (outputLanguage) {
    body.output_language = outputLanguage
  }
  await streamSse({
    url: '/api/outline/chat/stream',
    method: 'POST',
    body,
    signal,
    onEvent: (frame) => {
      const payload = parseSseJsonData<Record<string, unknown>>(frame)
      if (frame.event === 'token') {
        onToken(String(payload.text ?? ''))
      } else if (frame.event === 'snapshot_job') {
        const job = payload.job as BackgroundJob | undefined
        if (job) {
          onSnapshotJob?.(job)
        }
      } else if (frame.event === 'outline') {
        onOutline?.(payload as unknown as OutlineVersion)
      } else if (frame.event === 'done') {
        const snapshotJob = (payload.snapshot_job as BackgroundJob | null | undefined) ?? null
        onDone(String(payload.thread_id ?? threadId), snapshotJob)
      } else if (frame.event === 'error') {
        onError(ssePayloadToApiError(payload, 'Stream error'))
      }
    },
  })
}
