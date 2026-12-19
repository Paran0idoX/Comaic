import { currentDrawing } from '@/api/http'
import { computed, ref, unref, watch } from 'vue'
import { defineStore } from 'pinia'
import { ApiError } from '@/api/errors'
import { getScript } from '@/api/scripts'
import { getReferenceTask } from '@/api/references'
import { getGenerationBatch, listGenerationBatches } from '@/api/imageGeneration'
import { getImageSpecCompilation, listImageSpecCompilations } from '@/api/imageSpecs'
import { getConsistencyEvaluation } from '@/api/consistencyEvaluation'
import { isActiveJobStatus } from '@/api/jobs'
import { useJobsStore, type JobRecord } from '@/stores/jobs'
import {
  activityIdForJob,
  activityKindForJobKind,
  activityLocator,
  deriveActivityFromJob,
  normalizeActivityStatus,
  taskProgressPercent,
} from '@/utils/workspaceActivity'
import type { ActivityKind, WorkspaceActivity } from '@/utils/workspaceActivity'

export type { ActivityKind, ActivityStatus, WorkspaceActivity } from '@/utils/workspaceActivity'

const STORAGE_KEY = 'comaic-workspace-activities-v2'
const MAX_ACTIVITIES = 20

const VALID_KINDS: ReadonlySet<string> = new Set([
  'characterExtraction',
  'scriptPlan',
  'scriptWrite',
  'imageSpec',
  'referenceImage',
  'referencePromptBatch',
  'imageGeneration',
  'consistencyEvaluation',
])

const readStoredActivities = (): WorkspaceActivity[] => {
  try {
    if (typeof localStorage === 'undefined') return []
    const parsed = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '[]') as unknown
    if (!Array.isArray(parsed)) return []
    return parsed.filter(
      (item): item is WorkspaceActivity =>
        item !== null &&
        typeof item === 'object' &&
        typeof (item as WorkspaceActivity).id === 'string' &&
        typeof (item as WorkspaceActivity).route === 'string' &&
        VALID_KINDS.has((item as WorkspaceActivity).kind),
    )
  } catch {
    return []
  }
}

const writeStoredActivities = (value: WorkspaceActivity[]) => {
  try {
    if (typeof localStorage === 'undefined') return
    localStorage.setItem(STORAGE_KEY, JSON.stringify(value))
  } catch {
    // 浏览器禁用存储时静默降级为内存态，不中断主流程。
  }
}

const activityTargetKey = (activity: WorkspaceActivity): string | null => {
  const ids = activityLocator(activity)
  if (activity.kind === 'characterExtraction' && ids.projectId) {
    return `characterExtraction:${ids.projectId}`
  }
  if (activity.kind === 'scriptPlan' && ids.scriptId) {
    return `scriptPlan:${ids.scriptId}`
  }
  if (activity.kind === 'scriptWrite' && ids.scriptId) {
    return `scriptWrite:${ids.scriptId}`
  }
  if (activity.kind === 'referenceImage' && ids.referenceTaskId) {
    return `referenceImage:${ids.referenceTaskId}`
  }
  if (activity.kind === 'referencePromptBatch' && ids.projectId) {
    return `referencePromptBatch:${ids.projectId}`
  }
  if (activity.kind === 'consistencyEvaluation' && ids.evaluationTaskId) {
    return `consistencyEvaluation:${ids.evaluationTaskId}`
  }
  if (activity.kind === 'imageGeneration' && ids.batchId) {
    return `imageGeneration:${ids.batchId}`
  }
  if (activity.kind === 'imageSpec' && ids.compilationId) {
    return `imageSpec:${ids.compilationId}`
  }
  return null
}

const jobTargetKey = (kind: ActivityKind, targetId: number): string => `${kind}:${targetId}`

const parseTime = (value: string): number => {
  const parsed = Date.parse(value)
  return Number.isFinite(parsed) ? parsed : 0
}

/**
 * 任务中心状态由统一后台 Job 注册表（stores/jobs）与本地元数据快照共同派生：
 * - 活跃与近期后台任务在刷新或跨页后直接由 /api/jobs?active=true 找回并实时反映状态；
 * - 人工可读标签与定位信息保存在轻量本地快照中，二者按业务目标自动合并。
 */
export const useActivityCenterStore = defineStore('activityCenter', () => {
  const jobsStore = useJobsStore()
  const storedActivities = ref<WorkspaceActivity[]>(readStoredActivities())
  const dismissedJobIds = ref<number[]>([])
  const refreshing = ref(false)
  let refreshPromise: Promise<void> | null = null

  const winningJobRecords = computed<Map<string, JobRecord>>(() => {
    const winners = new Map<string, JobRecord>()
    const rawRecords = unref(jobsStore.records) as Record<number, JobRecord>
    for (const record of Object.values(rawRecords)) {
      const kind = activityKindForJobKind(record.job.kind)
      if (!kind) continue
      const key = jobTargetKey(kind, record.job.target_id)
      const current = winners.get(key)
      if (!current) {
        winners.set(key, record)
        continue
      }
      const nextActive = isActiveJobStatus(record.job.status)
      const currentActive = isActiveJobStatus(current.job.status)
      if (
        (nextActive && !currentActive) ||
        (nextActive === currentActive && record.job.id > current.job.id)
      ) {
        winners.set(key, record)
      }
    }
    const dismissed = new Set(dismissedJobIds.value)
    for (const [key, record] of Array.from(winners.entries())) {
      if (dismissed.has(record.job.id)) {
        winners.delete(key)
      }
    }
    return winners
  })

  const activities = computed<WorkspaceActivity[]>(() => {
    const merged: WorkspaceActivity[] = []
    const consumedJobKeys = new Set<string>()
    const winners = winningJobRecords.value

    for (const stored of storedActivities.value) {
      const targetKey = activityTargetKey(stored)
      const jobRecord = targetKey ? winners.get(targetKey) : undefined
      if (jobRecord && targetKey) {
        consumedJobKeys.add(targetKey)
        const derived = deriveActivityFromJob(jobRecord.job, jobRecord.lastProgress, stored)
        merged.push(derived ?? stored)
      } else {
        merged.push(stored)
      }
    }

    const derivedOnly: WorkspaceActivity[] = []
    for (const [key, record] of winners.entries()) {
      if (consumedJobKeys.has(key)) continue
      const derived = deriveActivityFromJob(record.job, record.lastProgress)
      if (derived) derivedOnly.push(derived)
    }
    derivedOnly.sort((left, right) => parseTime(right.updatedAt) - parseTime(left.updatedAt))

    return [...derivedOnly, ...merged].slice(0, MAX_ACTIVITIES)
  })

  const upsertActivity = (
    activity: Omit<WorkspaceActivity, 'updatedAt'> & { updatedAt?: string },
  ) => {
    const scope = currentDrawing()
    const visual = !['scriptWrite', 'scriptPlan', 'characterExtraction'].includes(activity.kind)
    const source = visual && activity.projectId === scope?.project_id ? scope : null
    const next: WorkspaceActivity = {
      ...activity,
      drawingVersionId: activity.drawingVersionId ?? source?.id,
      scriptId: activity.scriptId ?? source?.script_id,
      status: normalizeActivityStatus(activity.status),
      progress:
        activity.progress === null
          ? null
          : Math.max(0, Math.min(100, Math.round(activity.progress))),
      updatedAt: activity.updatedAt ?? new Date().toISOString(),
    }
    if (next.jobId !== undefined) {
      dismissedJobIds.value = dismissedJobIds.value.filter((id) => id !== next.jobId)
    }
    const targetKey = activityTargetKey(next)
    storedActivities.value = [
      next,
      ...storedActivities.value.filter(
        (item) => item.id !== next.id && (!targetKey || activityTargetKey(item) !== targetKey),
      ),
    ].slice(0, MAX_ACTIVITIES)
  }

  const clearFinished = (projectId: number | null = null) => {
    const matchesProject = (item: WorkspaceActivity) =>
      projectId === null || item.projectId === projectId
    const finished = activities.value.filter(
      (item) => item.status === 'succeeded' && matchesProject(item),
    )
    const finishedJobIds = finished
      .map((item) => item.jobId)
      .filter((id): id is number => id !== undefined)
    const finishedIds = new Set(finished.map((item) => item.id))
    if (finishedJobIds.length > 0) {
      dismissedJobIds.value = [...new Set([...dismissedJobIds.value, ...finishedJobIds])]
    }
    storedActivities.value = storedActivities.value.filter(
      (item) => !(item.status === 'succeeded' && matchesProject(item)) && !finishedIds.has(item.id),
    )
  }

  const removeActivity = (id: string) => {
    const target = activities.value.find((item) => item.id === id)
    if (target?.jobId !== undefined) {
      dismissedJobIds.value = [...new Set([...dismissedJobIds.value, target.jobId])]
    }
    storedActivities.value = storedActivities.value.filter((item) => item.id !== id)
  }

  /** 删除项目后清理该项目关联的全部持久化活动与已记 job，避免重载触发 404 刷新。 */
  const removeProjectActivities = (projectId: number) => {
    const matchingJobIds = activities.value
      .filter((item) => item.projectId === projectId && item.jobId !== undefined)
      .map((item) => item.jobId as number)
    if (matchingJobIds.length > 0) {
      dismissedJobIds.value = [...new Set([...dismissedJobIds.value, ...matchingJobIds])]
    }
    storedActivities.value = storedActivities.value.filter((item) => item.projectId !== projectId)
  }

  /** 删除剧本后清理该剧本关联的持久化活动与已记 job，避免后续刷新触发 404。 */
  const removeScriptActivities = (scriptId: number) => {
    const matchesScript = (item: WorkspaceActivity) =>
      (item.scriptId ?? activityLocator(item).scriptId) === scriptId
    const matchingJobIds = activities.value
      .filter((item) => matchesScript(item) && item.jobId !== undefined)
      .map((item) => item.jobId as number)
    if (matchingJobIds.length > 0) {
      dismissedJobIds.value = [...new Set([...dismissedJobIds.value, ...matchingJobIds])]
    }
    storedActivities.value = storedActivities.value.filter((item) => !matchesScript(item))
  }

  type RefreshOutcome =
    | { kind: 'updated'; activity: WorkspaceActivity }
    | { kind: 'missing' }
    | { kind: 'unchanged' }

  const isNotFoundError = (error: unknown): boolean =>
    error instanceof ApiError && error.status === 404

  const refreshSingleActivity = async (
    activity: WorkspaceActivity,
    batches: Map<number, ReturnType<typeof listGenerationBatches>>,
    compilations: Map<number, ReturnType<typeof listImageSpecCompilations>>,
  ): Promise<RefreshOutcome> => {
    const ids = activityLocator(activity)
    // 非当前版本只读全局任务，避免借用当前绘制版刷新另一个版本的批次。
    if (ids.drawingVersionId && ids.drawingVersionId !== currentDrawing()?.id) {
      if (!activity.jobId) return {kind:'unchanged'}
      const job = await jobsStore.refreshJob(activity.jobId)
      if (!job || job.drawing_version_id !== ids.drawingVersionId) return {kind:'missing'}
      return {kind:'updated', activity:{...activity, status:normalizeActivityStatus(job.status),
        updatedAt:job.updated_at,refreshFailed:false}}
    }
    let task: { status: string; updated_at: string } | undefined
    let progress = activity.progress
    let enriched: Partial<WorkspaceActivity> = {}

    try {
      if (
        (activity.kind === 'scriptPlan' || activity.kind === 'scriptWrite') &&
        activity.jobId !== undefined
      ) {
        const [job, scriptOutcome] = await Promise.all([
          jobsStore.refreshJob(activity.jobId),
          ids.scriptId
            ? getScript(ids.scriptId).then(
                (value) => ({ status: 'ok' as const, value }),
                (error: unknown) => ({ status: 'error' as const, error }),
              )
            : Promise.resolve({ status: 'ok' as const, value: null }),
        ])
        if (!job) return { kind: 'missing' }
        if (scriptOutcome.status === 'error' && isNotFoundError(scriptOutcome.error)) {
          return { kind: 'missing' }
        }
        const script = scriptOutcome.status === 'ok' ? scriptOutcome.value : null
        if (ids.projectId !== null && job.project_id !== null && job.project_id !== ids.projectId) {
          throw new Error('Project mismatch')
        }
        task = job
        progress = taskProgressPercent(jobsStore.getJobRecord(job.id)?.lastProgress) ?? progress
        const tab = activity.kind === 'scriptPlan' ? 'plan' : 'write'
        const resolvedScriptId = script?.id ?? ids.scriptId ?? job.target_id
        const resolvedProjectId = script?.project_id ?? job.project_id ?? activity.projectId
        enriched = {
          projectId: resolvedProjectId,
          scriptId: resolvedScriptId,
          jobId: job.id,
          label:
            activity.label.startsWith('#') && script?.title ? script.title : activity.label,
          route: `/scripts?project_id=${resolvedProjectId ?? ''}&script_id=${resolvedScriptId}&tab=${tab}`,
        }
      } else if (activity.kind === 'referenceImage' && ids.referenceTaskId) {
        const result = await getReferenceTask(ids.referenceTaskId)
        if (ids.projectId !== null && result.project_id !== ids.projectId) {
          throw new Error('Project mismatch')
        }
        task = result
        progress = taskProgressPercent(result.progress)
        enriched = {
          projectId: result.project_id,
          label: activity.label.startsWith('#')
            ? result.subject_name || activity.label
            : activity.label,
          characterId: activity.characterId ?? result.character_id ?? undefined,
          sceneId: activity.sceneId ?? result.scene_id ?? undefined,
          propId: activity.propId ?? result.prop_id ?? undefined,
          entityType: activity.entityType ?? result.entity_type,
        }
      } else if (activity.kind === 'imageGeneration' && ids.batchId) {
        let result: Awaited<ReturnType<typeof getGenerationBatch>> | undefined
        if (ids.scriptId) {
          if (!batches.has(ids.scriptId)) {
            batches.set(ids.scriptId, listGenerationBatches(ids.scriptId))
          }
          const list = await batches.get(ids.scriptId)
          const matched = list?.find((item) => item.id === ids.batchId)
          if (matched) {
            if (ids.projectId !== null && matched.project_id !== ids.projectId) {
              throw new Error('Project mismatch')
            }
            result = matched
          } else if (list !== undefined) {
            return { kind: 'missing' }
          }
        } else {
          result = await getGenerationBatch(ids.batchId)
          if (ids.projectId !== null && result.project_id !== ids.projectId) {
            throw new Error('Project mismatch')
          }
        }
        task = result
        if (result) {
          if (result.progress && result.batch_size > 0) {
            progress = Math.max(
              0,
              Math.min(100, Math.round((result.progress.completed_candidates / result.batch_size) * 100)),
            )
          }
          const scriptId = result.script_id ?? ids.scriptId ?? undefined
          enriched = {
            projectId: result.project_id,
            scriptId,
            batchId: result.id,
            route:
              ids.scriptId !== null
                ? activity.route
                : `/image-generation?project_id=${result.project_id}${scriptId ? `&script_id=${scriptId}` : ''}&batch_id=${result.id}&tab=results`,
          }
        }
      } else if (activity.kind === 'imageSpec' && ids.compilationId) {
        let result: Awaited<ReturnType<typeof getImageSpecCompilation>> | undefined
        if (ids.scriptId) {
          if (!compilations.has(ids.scriptId)) {
            compilations.set(ids.scriptId, listImageSpecCompilations(ids.scriptId))
          }
          const list = await compilations.get(ids.scriptId)
          result = list?.find((item) => item.id === ids.compilationId)
          if (!result && list !== undefined) {
            return { kind: 'missing' }
          }
        } else {
          result = await getImageSpecCompilation(ids.compilationId)
        }
        task = result
        if (result) {
          progress =
            result.total_specs > 0
              ? Math.max(0, Math.min(100, Math.round((result.completed_specs / result.total_specs) * 100)))
              : result.total_pages > 0
                ? Math.max(0, Math.min(100, Math.round((result.completed_pages / result.total_pages) * 100)))
                : null
          const projectId = ids.projectId
          enriched = {
            scriptId: result.script_id,
            compilationId: result.id,
            label: activity.label.startsWith('#')
              ? `#${result.id} · ${result.completed_specs}/${result.total_specs}`
              : activity.label,
            route:
              ids.scriptId !== null
                ? activity.route
                : `/image-specs?project_id=${projectId ?? ''}&script_id=${result.script_id}&compilation_id=${result.id}&tab=results`,
          }
        }
      } else if (activity.kind === 'consistencyEvaluation' && ids.evaluationTaskId) {
        const result = await getConsistencyEvaluation(ids.evaluationTaskId)
        if (ids.scriptId !== null && result.script_id !== ids.scriptId) {
          throw new Error('Script mismatch')
        }
        task = result
        progress = taskProgressPercent(result.progress)
        const projectId = ids.projectId
        enriched = {
          scriptId: result.script_id,
          batchId: result.batch_task_id,
          evaluationTaskId: result.id,
          route:
            ids.scriptId !== null && ids.batchId !== null
              ? activity.route
              : `/image-generation?project_id=${projectId ?? ''}&script_id=${result.script_id}&batch_id=${result.batch_task_id}&evaluation_task_id=${result.id}&tab=consistency`,
        }
      } else if (
        activity.kind === 'referencePromptBatch' ||
        activity.kind === 'characterExtraction'
      ) {
        if (activity.jobId === undefined) return { kind: 'unchanged' }
        const result = await jobsStore.refreshJob(activity.jobId)
        if (!result) return { kind: 'missing' }
        if (ids.projectId !== null && result.project_id !== null && result.project_id !== ids.projectId) {
          throw new Error('Project mismatch')
        }
        task = result
        progress = taskProgressPercent(jobsStore.getJobRecord(result.id)?.lastProgress) ?? progress
        enriched = {
          projectId: result.project_id ?? activity.projectId,
          jobId: result.id,
        }
      } else {
        return { kind: 'unchanged' }
      }
    } catch (error) {
      // 后端明确返回 404 说明原任务或所属剧本已不存在（删剧本、重建库或切环境），清理本地残留防止反复刷 404。
      if (isNotFoundError(error)) {
        return { kind: 'missing' }
      }
      // 多绘制版改造前遗留的活动未保存 drawingVersionId：
      // 若接口因缺少 drawing_version_id 返回 422（或跨绘制版返回 409 drawing.scope），优先回退全局 /api/jobs/{id} 回填版本；无 jobId 可恢复的 422 遗留项直接清理，避免每次获焦重复触发 422。
      const isLegacyMissingScope =
        error instanceof ApiError &&
        !ids.drawingVersionId &&
        (error.status === 422 || (error.status === 409 && error.code === 'drawing.scope'))
      if (isLegacyMissingScope) {
        if (activity.jobId !== undefined) {
          const job = await jobsStore.refreshJob(activity.jobId)
          if (!job) return { kind: 'missing' }
          const nextStatus = normalizeActivityStatus(job.status)
          return {
            kind: 'updated',
            activity: {
              ...activity,
              drawingVersionId: job.drawing_version_id ?? undefined,
              status: nextStatus,
              progress: nextStatus === 'succeeded' ? 100 : progress,
              updatedAt: job.updated_at,
              refreshFailed: false,
            },
          }
        }
        return error.status === 422 ? { kind: 'missing' } : { kind: 'unchanged' }
      }
      throw error
    }

    if (!task) throw new Error('Task unavailable')
    const status = normalizeActivityStatus(task.status)
    return {
      kind: 'updated',
      activity: {
        ...activity,
        ...enriched,
        status,
        progress: status === 'succeeded' ? 100 : progress,
        updatedAt: task.updated_at,
        refreshFailed: false,
      },
    }
  }

  /** 打开任务中心或窗口获焦时并行同步 /api/jobs 活跃列表与业务任务终态。 */
  const refreshActivities = (): Promise<void> => {
    if (refreshPromise) return refreshPromise
    refreshing.value = true
    const snapshots = [...activities.value]
    const initialStored = new Map(storedActivities.value.map((item) => [item.id, item]))
    const batches = new Map<number, ReturnType<typeof listGenerationBatches>>()
    const compilations = new Map<number, ReturnType<typeof listImageSpecCompilations>>()

    const jobsSync = jobsStore.fetchActiveJobs().catch(() => [])
    const detailSync = Promise.allSettled(
      snapshots.map((activity) => refreshSingleActivity(activity, batches, compilations)),
    )

    refreshPromise = (async () => {
      const [activeJobs, results] = await Promise.all([jobsSync, detailSync])
      const updatedById = new Map<string, WorkspaceActivity>()
      const removedIds = new Set<string>()
      const removedJobIds: number[] = []

      const dismissedSet = new Set(dismissedJobIds.value)
      snapshots.forEach((snapshot, index) => {
        const currentStored = storedActivities.value.find((item) => item.id === snapshot.id)
        const originalStored = initialStored.get(snapshot.id)
        if (snapshot.jobId !== undefined && dismissedSet.has(snapshot.jobId)) {
          return
        }
        if (originalStored && !currentStored) {
          return
        }
        if (!originalStored && currentStored) {
          return
        }
        if (
          currentStored &&
          originalStored &&
          (currentStored !== originalStored ||
            currentStored.updatedAt !== originalStored.updatedAt ||
            currentStored.status !== originalStored.status)
        ) {
          return
        }
        const result = results[index]
        if (result?.status === 'fulfilled') {
          if (result.value.kind === 'updated') {
            updatedById.set(snapshot.id, result.value.activity)
          } else if (result.value.kind === 'missing') {
            removedIds.add(snapshot.id)
            if (snapshot.jobId !== undefined) {
              removedJobIds.push(snapshot.jobId)
            }
          }
        } else {
          updatedById.set(snapshot.id, { ...snapshot, refreshFailed: true })
        }
      })

      if (removedJobIds.length > 0) {
        dismissedJobIds.value = [...new Set([...dismissedJobIds.value, ...removedJobIds])]
      }
      if (removedIds.size > 0 || updatedById.size > 0) {
        const nextStored: WorkspaceActivity[] = []
        const existingIds = new Set<string>()
        for (const item of storedActivities.value) {
          if (removedIds.has(item.id)) continue
          existingIds.add(item.id)
          nextStored.push(updatedById.get(item.id) ?? item)
        }
        for (const [id, item] of updatedById.entries()) {
          if (!existingIds.has(id) && !removedIds.has(id)) nextStored.unshift(item)
        }
        storedActivities.value = nextStored.slice(0, MAX_ACTIVITIES)
      }

      const refreshedIds = new Set(snapshots.map((item) => item.id))
      const refreshedTargetKeys = new Set(
        snapshots.map((item) => activityTargetKey(item)).filter((key): key is string => key !== null),
      )
      const newlyDiscovered = activeJobs
        .map((job) => {
          if (dismissedSet.has(job.id)) return null
          const id = activityIdForJob(job)
          const kind = activityKindForJobKind(job.kind)
          if (
            !id ||
            !kind ||
            refreshedIds.has(id) ||
            refreshedTargetKeys.has(jobTargetKey(kind, job.target_id))
          ) {
            return null
          }
          return deriveActivityFromJob(job, jobsStore.getJobRecord(job.id)?.lastProgress ?? null)
        })
        .filter((item): item is WorkspaceActivity => item !== null)
      if (newlyDiscovered.length > 0) {
        const hydrated = await Promise.allSettled(
          newlyDiscovered.map((item) => refreshSingleActivity(item, batches, compilations)),
        )
        const latestDismissed = new Set(dismissedJobIds.value)
        for (const outcome of hydrated) {
          if (
            outcome.status === 'fulfilled' &&
            outcome.value.kind === 'updated' &&
            (outcome.value.activity.jobId === undefined ||
              !latestDismissed.has(outcome.value.activity.jobId))
          ) {
            upsertActivity(outcome.value.activity)
          }
        }
      }
    })().finally(() => {
      refreshing.value = false
      refreshPromise = null
    })
    return refreshPromise
  }

  watch(
    storedActivities,
    (value) => writeStoredActivities(value),
    { deep: true },
  )

  return {
    activities,
    refreshing,
    upsertActivity,
    refreshActivities,
    clearFinished,
    removeActivity,
    removeProjectActivities,
    removeScriptActivities,
  }
})
