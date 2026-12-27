import type { ApiError } from './errors'
import { request } from './http'
import type { BackgroundJob } from './jobs'
import type { AIOutputLanguage } from './settings'
import { parseSseJsonData, ssePayloadToApiError, streamSse } from './sse'
import type { CharacterVisualType } from './visualSettings'

export type OutlineReferencedScript = {
  id: number
  title: string
}

export type OutlineVersion = {
  target_pages: number | null
  author_decisions: Array<{content:string;message_id:string|null;revision:number}>
  version_id: number
  project_id: number
  version_no: number
  outline: string
  source: 'ai' | 'manual' | string
  status: 'draft' | 'confirmed' | 'active' | 'archived' | string
  created_at: string
  updated_at: string
  confirmed_at: string | null
  referenced_scripts?: OutlineReferencedScript[]
}

export type ProjectCharacterUsageScript = {
  id: number
  title: string
  section_nos: number[]
}

export type ProjectCharacterUsage = {
  id: number
  binding_count: number
  scripts: ProjectCharacterUsageScript[]
}

export type ProjectCharacter = {
  id: number
  project_id: number
  character_key: string
  name: string
  role: string
  background: string
  appearance: string
  default_hairstyle: string
  default_clothing: string
  default_accessories: string
  default_color_palette: string
  visual_type: CharacterVisualType
  source: 'ai' | 'manual' | string
  status: 'active' | 'archived' | string
  created_at: string
  updated_at: string
}

export type CreateProjectCharacterPayload = {
  character_key?: string | null
  name: string
  role?: string
  background?: string
  appearance: string
  default_hairstyle?: string
  default_clothing?: string
  default_accessories?: string
  default_color_palette?: string
  visual_type?: CharacterVisualType
}

export type UpdateProjectCharacterPayload = {
  name?: string
  role?: string
  background?: string
  appearance?: string
  default_hairstyle?: string
  default_clothing?: string
  default_accessories?: string
  default_color_palette?: string
  visual_type?: CharacterVisualType
  status?: 'active' | 'archived'
}

export type ExtractedCharacterPayload = {
  character_key: string
  name: string
  role: string
  background: string
  appearance: string
  default_hairstyle: string
  default_clothing: string
  default_accessories: string
  default_color_palette: string
}

export type CharacterFieldDiff = {
  field: string
  current: string
  extracted: string
}

export type CharacterExtractionChangeType = 'added' | 'updated' | 'unchanged' | 'missing'

export type CharacterExtractionDiffItem = {
  change_type: CharacterExtractionChangeType
  character_key: string
  existing_character_id: number | null
  current: ProjectCharacter | null
  extracted: ExtractedCharacterPayload | null
  changed_fields: CharacterFieldDiff[]
}

export type CharacterExtractionProposal = {
  id: number
  project_id: number
  outline_version_id: number | null
  job_id: number | null
  status: 'pending' | 'applied' | 'discarded' | string
  items: CharacterExtractionDiffItem[]
  created_at: string
  updated_at: string
}

export type CharacterMergeDecisionItem = {
  existing_character_id?: number | null
  character_key: string
  name: string
  role: string
  background: string
  appearance: string
  default_hairstyle: string
  default_clothing: string
  default_accessories: string
  default_color_palette: string
  visual_type?: CharacterVisualType | null
}

export type ApplyCharacterExtractionPayload = {
  upserts: CharacterMergeDecisionItem[]
  archive_character_ids: number[]
}

export type ApplyCharacterExtractionResponse = {
  proposal: CharacterExtractionProposal
  characters: ProjectCharacter[]
}

export type OutlineMessage = {
  message_id: string | null
  role: 'user' | 'agent'
  content: string
}

export type OutlineAskQuestion = {
  id: string
  question: string
  options: string[]
  multi_select: boolean
  recommended: string | null
}

export type OutlineAskCard = {
  ask_id: string
  questions: OutlineAskQuestion[]
}

export type OutlineAskAnswerItem = {
  question_id: string
  question: string
  selected_options: string[]
  custom_text: string
  skipped: boolean
}

export type OutlineAskAnswersPayload = {
  ask_id: string
  answers: OutlineAskAnswerItem[]
  skipped_all: boolean
}

export type OutlineSession = {
  session_id: number
  project_id: number
  thread_id: string
  purpose: string
  outline_versions: OutlineVersion[]
  characters: ProjectCharacter[]
  pending_extraction: CharacterExtractionProposal | null
  pending_ask?: OutlineAskCard | null
  messages: OutlineMessage[]
}

export type StreamOutlineChatOptions = {
  threadId: string
  message: string
  askAnswers?: OutlineAskAnswersPayload | null
  outputLanguage?: AIOutputLanguage | null
  signal?: AbortSignal
  onToken: (text: string) => void
  onOutlineSaved?: (outline: OutlineVersion) => void
  onAskUser?: (ask: OutlineAskCard) => void
  onDone: (
    threadId: string,
    outline?: OutlineVersion | null,
    askUser?: OutlineAskCard | null,
  ) => void
  onError: (error: ApiError) => void
}

export const resolveOutlineSession = (projectId: number): Promise<OutlineSession> =>
  request<OutlineSession>('/api/outline/sessions/resolve', {
    method: 'POST',
    body: JSON.stringify({ project_id: projectId }),
  })

export const listOutlineVersions = (projectId: number): Promise<OutlineVersion[]> =>
  request<OutlineVersion[]>(`/api/outline/projects/${projectId}/versions`)

export const createOutlineVersion = (
  projectId: number,
  payload: { content: string; confirm?: boolean },
): Promise<OutlineVersion> =>
  request<OutlineVersion>(`/api/outline/projects/${projectId}/versions`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const updateOutlineVersion = (
  versionId: number,
  payload: { content: string; save_as_new?: boolean },
): Promise<OutlineVersion> =>
  request<OutlineVersion>(`/api/outline/versions/${versionId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const activateOutlineVersion = (versionId: number): Promise<OutlineVersion> =>
  request<OutlineVersion>(`/api/outline/versions/${versionId}/activate`, {
    method: 'POST',
  })

export const confirmOutlineVersion = (versionId: number): Promise<OutlineVersion> =>
  request<OutlineVersion>(`/api/outline/versions/${versionId}/confirm`, {
    method: 'POST',
  })

export const listProjectCharacters = (
  projectId: number,
  options: { includeArchived?: boolean } = {},
): Promise<ProjectCharacter[]> =>
  request<ProjectCharacter[]>(`/api/outline/projects/${projectId}/characters`, {
    query: {
      include_archived: options.includeArchived ? true : undefined,
    },
  })

export const createProjectCharacter = (
  projectId: number,
  payload: CreateProjectCharacterPayload,
): Promise<ProjectCharacter> =>
  request<ProjectCharacter>(`/api/outline/projects/${projectId}/characters`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const updateProjectCharacter = (
  characterId: number,
  payload: UpdateProjectCharacterPayload,
): Promise<ProjectCharacter> =>
  request<ProjectCharacter>(`/api/outline/characters/${characterId}`, {
    method: 'PUT',
    body: JSON.stringify(payload),
  })

export const getProjectCharacterUsage = (
  characterId: number,
): Promise<ProjectCharacterUsage> =>
  request<ProjectCharacterUsage>(`/api/outline/characters/${characterId}/usage`)

export const deleteProjectCharacter = (characterId: number): Promise<void> =>
  request<void>(`/api/outline/characters/${characterId}`, {
    method: 'DELETE',
  })

export const extractCharactersFromOutline = (
  projectId: number,
  payload: { outline_version_id?: number | null; output_language?: AIOutputLanguage | null } = {},
): Promise<{ job: BackgroundJob }> =>
  request<{ job: BackgroundJob }>(`/api/outline/projects/${projectId}/characters/extract`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })

export const getPendingCharacterExtraction = (
  projectId: number,
): Promise<CharacterExtractionProposal | null> =>
  request<CharacterExtractionProposal | null>(
    `/api/outline/projects/${projectId}/character-extractions/pending`,
  )

export const getCharacterExtractionProposal = (
  proposalId: number,
): Promise<CharacterExtractionProposal> =>
  request<CharacterExtractionProposal>(`/api/outline/character-extractions/${proposalId}`)

export const applyCharacterExtraction = (
  proposalId: number,
  payload: ApplyCharacterExtractionPayload,
): Promise<ApplyCharacterExtractionResponse> =>
  request<ApplyCharacterExtractionResponse>(
    `/api/outline/character-extractions/${proposalId}/apply`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  )

export const discardCharacterExtraction = (
  proposalId: number,
): Promise<CharacterExtractionProposal> =>
  request<CharacterExtractionProposal>(`/api/outline/character-extractions/${proposalId}/discard`, {
    method: 'POST',
  })

/** 交互式逐 token 大纲对话：更新大纲时同步返回新版本，不自动修改项目角色表。 */
export const streamOutlineChat = async ({
  threadId,
  message,
  askAnswers,
  outputLanguage,
  signal,
  onToken,
  onOutlineSaved,
  onAskUser,
  onDone,
  onError,
}: StreamOutlineChatOptions): Promise<void> => {
  const body: Record<string, unknown> = {
    thread_id: threadId,
    request_id: crypto.randomUUID(),
    message,
  }
  if (askAnswers) {
    body.ask_answers = askAnswers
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
      } else if (frame.event === 'outline_saved') {
        const outline = payload.outline as OutlineVersion | undefined
        if (outline) {
          onOutlineSaved?.(outline)
        }
      } else if (frame.event === 'ask_user') {
        const ask = (payload.ask ?? payload) as OutlineAskCard | undefined
        if (ask && Array.isArray(ask.questions) && ask.questions.length > 0) {
          onAskUser?.(ask)
        }
      } else if (frame.event === 'done') {
        const outline = (payload.outline as OutlineVersion | null | undefined) ?? null
        const askUser = (payload.ask_user as OutlineAskCard | null | undefined) ?? null
        onDone(String(payload.thread_id ?? threadId), outline, askUser)
      } else if (frame.event === 'error') {
        onError(ssePayloadToApiError(payload, 'Stream error'))
      }
    },
  })
}
