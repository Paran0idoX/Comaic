import type { BackgroundJob, JobKind, JobProgressEventData } from '@/api/jobs'

export type ActivityKind =
  | 'characterExtraction'
  | 'scriptPlan'
  | 'scriptWrite'
  | 'imageSpec'
  | 'referenceImage'
  | 'referencePromptBatch'
  | 'imageGeneration'
  | 'consistencyEvaluation'

export type ActivityStatus = 'pending' | 'running' | 'suspended' | 'failed' | 'succeeded'

export type WorkspaceActivity = {
  id: string
  kind: ActivityKind
  label: string
  status: ActivityStatus
  progress: number | null
  route: string
  drawingVersionId?: number
  projectId: number | null
  jobId?: number
  scriptId?: number
  batchId?: number
  characterId?: number
  sceneId?: number
  propId?: number
  referenceTaskId?: number
  entityType?: 'character' | 'scene' | 'prop'
  compilationId?: number
  evaluationTaskId?: number
  updatedAt: string
  refreshFailed?: boolean
}

/** 只接受正整数主键，防止缺失参数或数组被当作另一个业务对象。 */
export const positiveId = (value: unknown): number | null => {
  const first = Array.isArray(value) ? value[0] : value
  if (typeof first !== 'string' && typeof first !== 'number') return null
  const id = Number(first)
  return Number.isSafeInteger(id) && id > 0 ? id : null
}

const locatorFields = {
  projectId: 'project_id',
  drawingVersionId: 'drawing_version_id',
  scriptId: 'script_id',
  batchId: 'batch_id',
  characterId: 'character_id',
  sceneId: 'scene_id',
  propId: 'prop_id',
  referenceTaskId: 'reference_task_id',
  compilationId: 'compilation_id',
  evaluationTaskId: 'evaluation_task_id',
} as const

/** 先读取结构化定位字段，再回退解析 route 查询参数。 */
export const activityLocator = (activity: WorkspaceActivity) => {
  const query = new URL(activity.route, 'http://workspace.local').searchParams
  return Object.fromEntries(
    Object.entries(locatorFields).map(([field, key]) => [
      field,
      positiveId(activity[field as keyof WorkspaceActivity]) ?? positiveId(query.get(key)),
    ]),
  ) as Record<keyof typeof locatorFields, number | null>
}

export const hasExactActivityLocation = (activity: WorkspaceActivity): boolean => {
  const ids = activityLocator(activity)
  if (!ids.projectId) return false
  if (activity.kind === 'characterExtraction') return true
  if (activity.kind === 'scriptPlan' || activity.kind === 'scriptWrite') return ids.scriptId !== null
  if (activity.kind === 'referenceImage') return !!ids.referenceTaskId
  if (activity.kind === 'referencePromptBatch') return true
  if (activity.kind === 'imageSpec') return !!ids.scriptId && !!ids.compilationId
  if (activity.kind === 'imageGeneration') return !!ids.scriptId && !!ids.batchId
  return !!ids.scriptId && !!ids.batchId && !!ids.evaluationTaskId
}

/** 根据活动定位生成精确的目标工作台路由。 */
export const activityRoute = (activity: WorkspaceActivity): string => {
  const ids = activityLocator(activity)
  const pathByKind: Record<ActivityKind, string> = {
    characterExtraction: '/outline',
    scriptPlan: '/scripts',
    scriptWrite: '/scripts',
    imageSpec: '/image-specs',
    referenceImage: '/visual-settings',
    referencePromptBatch: '/visual-settings',
    imageGeneration: '/image-generation',
    consistencyEvaluation: '/image-generation',
  }
  const params = new URLSearchParams()
  if (ids.projectId) params.set('project_id', String(ids.projectId))
  if (ids.drawingVersionId) params.set('drawing_version_id', String(ids.drawingVersionId))
  if (ids.scriptId) params.set('script_id', String(ids.scriptId))
  const original = new URL(activity.route, 'http://workspace.local')
  const defaultTab =
    activity.kind === 'characterExtraction'
      ? 'characters'
      : activity.kind === 'scriptPlan'
        ? 'plan'
        : activity.kind === 'scriptWrite'
          ? 'write'
          : activity.kind === 'referenceImage' || activity.kind === 'referencePromptBatch'
            ? 'references'
            : activity.kind === 'consistencyEvaluation'
              ? 'consistency'
              : null
  const tab = original.searchParams.get('tab') ?? defaultTab
  if (tab) params.set('tab', tab)
  if (activity.kind === 'referenceImage') params.set('reference_task_kind', 'referenceImage')
  if (hasExactActivityLocation(activity)) {
    if (activity.entityType) params.set('entity_type', activity.entityType)
    for (const [field, key] of Object.entries(locatorFields)) {
      const id = ids[field as keyof typeof locatorFields]
      if (id) params.set(key, String(id))
    }
  }
  return `${pathByKind[activity.kind]}?${params}`
}

/** 全局唯一活动状态归一化入口：统一映射后端任务与 BackgroundJob 状态，避免各工作台各自漂移。 */
export const normalizeActivityStatus = (status: string): ActivityStatus => {
  if (status === 'waiting_resource' || status === 'queued') return 'pending'
  if (
    status === 'pending' ||
    status === 'running' ||
    status === 'suspended' ||
    status === 'failed' ||
    status === 'succeeded'
  ) {
    return status
  }
  return 'pending'
}

export const taskProgressPercent = (progress: Record<string, unknown> | null | undefined): number | null => {
  if (!progress || typeof progress !== 'object') return null
  const nested =
    progress.progress && typeof progress.progress === 'object' && !Array.isArray(progress.progress)
      ? (progress.progress as Record<string, unknown>)
      : progress
  const totalCandidates = Number(nested.total_candidates ?? 0)
  const completedCandidates = Number(nested.completed_candidates ?? 0)
  if (totalCandidates > 0 && Number.isFinite(completedCandidates)) {
    return Math.max(0, Math.min(100, Math.round((completedCandidates / totalCandidates) * 100)))
  }
  const total = Number(nested.total ?? nested.total_tracks ?? 0)
  const completed = Number(nested.completed ?? nested.completed_tracks ?? 0)
  const failed = Number(nested.failed ?? 0)
  const processed = completed + (Number.isFinite(failed) ? failed : 0)
  return total > 0 && Number.isFinite(processed)
    ? Math.max(0, Math.min(100, Math.round((processed / total) * 100)))
    : null
}

export const activityKindForJobKind = (kind: JobKind): ActivityKind | null => {
  if (kind === 'character_extraction') return 'characterExtraction'
  if (kind === 'script_planning') return 'scriptPlan'
  if (kind === 'script_writing' || kind === 'script_review') return 'scriptWrite'
  if (kind === 'image_spec_compile') return 'imageSpec'
  if (kind === 'image_generation') return 'imageGeneration'
  if (kind === 'reference_generation') return 'referenceImage'
  if (kind === 'reference_prompt_batch') return 'referencePromptBatch'
  if (kind === 'consistency_evaluation') return 'consistencyEvaluation'
  return null
}

export const activityIdForJob = (job: Pick<BackgroundJob, 'kind' | 'target_id'>): string | null => {
  if (job.kind === 'character_extraction') return `character-extraction-${job.target_id}`
  if (job.kind === 'script_planning') return `script-plan-${job.target_id}`
  if (job.kind === 'script_writing' || job.kind === 'script_review') return `script-write-${job.target_id}`
  if (job.kind === 'image_spec_compile') return `image-spec-${job.target_id}`
  if (job.kind === 'image_generation') return `image-generation-${job.target_id}`
  if (job.kind === 'reference_generation') return `reference-image-${job.target_id}`
  if (job.kind === 'reference_prompt_batch') return `reference-prompt-batch-${job.target_id}`
  if (job.kind === 'consistency_evaluation') return `consistency-${job.target_id}`
  return null
}

export const defaultRouteForJob = (
  job: Pick<BackgroundJob, 'kind' | 'project_id' | 'target_id'>,
  scriptId?: number | null,
): string => {
  const params = new URLSearchParams()
  if (job.project_id !== null) params.set('project_id', String(job.project_id))
  if (job.kind === 'character_extraction') {
    params.set('tab', 'characters')
    return `/outline?${params}`
  }
  if (job.kind === 'script_planning') {
    params.set('script_id', String(job.target_id))
    params.set('tab', 'plan')
    return `/scripts?${params}`
  }
  if (job.kind === 'script_writing' || job.kind === 'script_review') {
    params.set('script_id', String(job.target_id))
    params.set('tab', 'write')
    return `/scripts?${params}`
  }
  if (job.kind === 'reference_generation') {
    params.set('reference_task_id', String(job.target_id))
    params.set('reference_task_kind', 'referenceImage')
    params.set('tab', 'references')
    return `/visual-settings?${params}`
  }
  if (job.kind === 'reference_prompt_batch') {
    params.set('tab', 'references')
    return `/visual-settings?${params}`
  }
  if (job.kind === 'consistency_evaluation') {
    if (scriptId) params.set('script_id', String(scriptId))
    params.set('evaluation_task_id', String(job.target_id))
    params.set('tab', 'consistency')
    return `/image-generation?${params}`
  }
  if (job.kind === 'image_generation') {
    if (scriptId) params.set('script_id', String(scriptId))
    params.set('batch_id', String(job.target_id))
    params.set('tab', 'results')
    return `/image-generation?${params}`
  }
  if (scriptId) params.set('script_id', String(scriptId))
  params.set('compilation_id', String(job.target_id))
  params.set('tab', 'results')
  return `/image-specs?${params}`
}

const IMAGE_GENERATION_RECOVERY_GUARD_CODES = [
  'image_generation.batch_busy',
  'image_generation.batch_recovery_unavailable',
  'image_generation.batch_recovery_unsupported',
]

/** 将 BackgroundJob 与可选的本地元数据快照合并为任务中心展示项。 */
export const deriveActivityFromJob = (
  job: BackgroundJob,
  lastProgress: JobProgressEventData | null,
  existing?: WorkspaceActivity,
): WorkspaceActivity | null => {
  const kind = activityKindForJobKind(job.kind)
  const canonicalId = activityIdForJob(job)
  if (!kind || !canonicalId) return null

  const jobUpdatedMs = Date.parse(job.updated_at)
  const existingUpdatedMs = existing ? Date.parse(existing.updatedAt) : Number.NaN
  const jobIsActive = job.status === 'queued' || job.status === 'running'
  const existingIsActive =
    existing !== undefined && (existing.status === 'pending' || existing.status === 'running')
  const isRecoveryGuardFailure =
    job.kind === 'image_generation' &&
    job.status === 'failed' &&
    typeof job.error_code === 'string' &&
    IMAGE_GENERATION_RECOVERY_GUARD_CODES.includes(job.error_code)
  const jobStatus: ActivityStatus = isRecoveryGuardFailure
    ? existing && !existingIsActive
      ? existing.status
      : 'suspended'
    : normalizeActivityStatus(job.status)
  const sameJob = existing?.jobId !== undefined && existing.jobId === job.id
  const existingIsNewer =
    !jobIsActive &&
    !sameJob &&
    !existingIsActive &&
    existing !== undefined &&
    Number.isFinite(existingUpdatedMs) &&
    (!Number.isFinite(jobUpdatedMs) || existingUpdatedMs > jobUpdatedMs)

  const progressFromJob = taskProgressPercent(lastProgress)
  const resolvedStatus = existingIsNewer ? existing.status : jobStatus
  const resolvedProgress =
    resolvedStatus === 'succeeded'
      ? 100
      : existingIsNewer
        ? existing.progress
        : progressFromJob ?? existing?.progress ?? null
  const resolvedUpdatedAt = existingIsNewer ? existing.updatedAt : job.updated_at

  const progressScriptId =
    kind === 'imageSpec' || kind === 'imageGeneration' || kind === 'consistencyEvaluation'
      ? positiveId(lastProgress?.script_id)
      : null
  const resolvedScriptId =
    job.script_id ?? existing?.scriptId ??
    (kind === 'scriptPlan' || kind === 'scriptWrite' ? job.target_id : progressScriptId ?? undefined)

  return {
    id: existing?.id ?? canonicalId,
    kind,
    label: existing?.label || `#${job.target_id}`,
    status: resolvedStatus,
    progress: resolvedProgress,
    route: existing?.route || defaultRouteForJob(job, resolvedScriptId ?? null),
    projectId: existing?.projectId ?? job.project_id,
    jobId: job.id,
    drawingVersionId: job.drawing_version_id ?? existing?.drawingVersionId,
    scriptId: resolvedScriptId,
    batchId: existing?.batchId ?? (kind === 'imageGeneration' ? job.target_id : undefined),
    characterId: existing?.characterId,
    sceneId: existing?.sceneId,
    propId: existing?.propId,
    referenceTaskId:
      existing?.referenceTaskId ?? (kind === 'referenceImage' ? job.target_id : undefined),
    entityType: existing?.entityType,
    compilationId: existing?.compilationId ?? (kind === 'imageSpec' ? job.target_id : undefined),
    evaluationTaskId:
      existing?.evaluationTaskId ?? (kind === 'consistencyEvaluation' ? job.target_id : undefined),
    updatedAt: resolvedUpdatedAt,
    refreshFailed: existing?.refreshFailed,
  }
}
