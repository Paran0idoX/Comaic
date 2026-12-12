import { computed, ref, unref, watch } from 'vue'
import { defineStore } from 'pinia'
import { getScriptTask } from '@/api/scripts'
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

const STORAGE_KEY = 'comaic-workspace-activities'
const MAX_ACTIVITIES = 20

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
        [
          'script',
          'imageSpec',
          'referenceImage',
          'referencePromptBatch',
          'imageGeneration',
          'consistencyEvaluation',
          'outlineSnapshot',
        ].includes((item as WorkspaceActivity).kind),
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
  if (activity.kind === 'referenceImage' && ids.referenceTaskId) {
    return `referenceImage:${ids.referenceTaskId}`
  }
  if (activity.kind === 'referencePromptBatch' && ids.projectId) {
    return `referencePromptBatch:${ids.projectId}`
  }
  if (activity.kind === 'outlineSnapshot' && ids.sessionId) {
    return `outlineSnapshot:${ids.sessionId}`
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
  if (activity.kind === 'script' && ids.scriptTaskId) {
    return `script:${ids.scriptTaskId}`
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
 * - 已接入 backend/jobs 的任务在刷新或跨页后直接由 /api/jobs?active=true 找回并实时反映状态；
 * - 尚未迁移的传统任务与人工可读标签/定位信息保存在轻量本地快照中，二者按目标自动合并。
 */
export const useActivityCenterStore = defineStore('activityCenter', () => {
  const jobsStore = useJobsStore()
  const storedActivities = ref<WorkspaceActivity[]>(readStoredActivities())
  const dismissedJobIds = ref<number[]>([])
  const refreshing = ref(false)
  let refreshPromise: Promise<void> | null = null

  /** 同一业务目标可能存在多条历史/续跑 Job，先按“活跃优先、其次最新 jobId”选出代表，再过滤已清理终态，防止旧任务复活。 */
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
      if ((nextActive && !currentActive) || (nextActive === currentActive && record.job.id > current.job.id)) {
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

    // 活跃或新发现的后台任务置顶，保持最近可见项在上限内。
    return [...derivedOnly, ...merged].slice(0, MAX_ACTIVITIES)
  })

  const upsertActivity = (
    activity: Omit<WorkspaceActivity, 'updatedAt'> & { updatedAt?: string },
  ) => {
    const next: WorkspaceActivity = {
      ...activity,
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
    // 必须先对当前派生列表拍快照，避免先修改 dismissedJobIds 导致旧本地快照回退为非 succeeded 而漏清。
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

  const refreshSingleActivity = async (
    activity: WorkspaceActivity,
    batches: Map<number, ReturnType<typeof listGenerationBatches>>,
    compilations: Map<number, ReturnType<typeof listImageSpecCompilations>>,
  ): Promise<WorkspaceActivity | null> => {
    const ids = activityLocator(activity)
    let task: { status: string; updated_at: string } | undefined
    let progress = activity.progress
    let enriched: Partial<WorkspaceActivity> = {}

    if (activity.kind === 'script' && ids.scriptTaskId) {
      const result = await getScriptTask(ids.scriptTaskId)
      if (ids.projectId !== null && result.project_id !== ids.projectId) throw new Error('Project mismatch')
      task = result
      enriched = {
        projectId: result.project_id,
        scriptTaskId: result.id,
        route: `/scripts?project_id=${result.project_id}&script_task_id=${result.id}`,
      }
    } else if (activity.kind === 'referenceImage' && ids.referenceTaskId) {
      const result = await getReferenceTask(ids.referenceTaskId)
      if (ids.projectId !== null && result.project_id !== ids.projectId) throw new Error('Project mismatch')
      task = result
      progress = taskProgressPercent(result.progress)
      enriched = {
        projectId: result.project_id,
        label: activity.label.startsWith('#')
          ? result.subject_name || result.character_name || activity.label
          : activity.label,
        characterId:
          activity.characterId ??
          (result.entity_type === 'character' ? (result.entity_id ?? result.outline_character_id ?? undefined) : undefined),
        referenceSubjectId: activity.referenceSubjectId ?? result.reference_subject_id ?? undefined,
        entityType: activity.entityType ?? result.entity_type,
      }
    } else if (activity.kind === 'imageGeneration' && ids.batchId) {
      let result: Awaited<ReturnType<typeof getGenerationBatch>> | undefined
      if (ids.scriptTaskId) {
        if (!batches.has(ids.scriptTaskId)) {
          batches.set(ids.scriptTaskId, listGenerationBatches(ids.scriptTaskId))
        }
        result = (await batches.get(ids.scriptTaskId))?.find(
          (item) => item.id === ids.batchId && (ids.projectId === null || item.project_id === ids.projectId),
        )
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
        const scriptTaskId = result.script_task_id ?? ids.scriptTaskId ?? undefined
        enriched = {
          projectId: result.project_id,
          scriptTaskId,
          batchId: result.id,
          route:
            ids.scriptTaskId !== null
              ? activity.route
              : `/image-generation?project_id=${result.project_id}${scriptTaskId ? `&script_task_id=${scriptTaskId}` : ''}&batch_id=${result.id}&tab=results`,
        }
      }
    } else if (activity.kind === 'imageSpec' && ids.compilationId) {
      let result: Awaited<ReturnType<typeof getImageSpecCompilation>> | undefined
      if (ids.scriptTaskId) {
        if (!compilations.has(ids.scriptTaskId)) {
          compilations.set(ids.scriptTaskId, listImageSpecCompilations(ids.scriptTaskId))
        }
        result = (await compilations.get(ids.scriptTaskId))?.find(
          (item) => item.id === ids.compilationId,
        )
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
          scriptTaskId: result.task_id,
          compilationId: result.id,
          label: activity.label.startsWith('#')
            ? `#${result.id} · ${result.completed_specs}/${result.total_specs}`
            : activity.label,
          route:
            ids.scriptTaskId !== null
              ? activity.route
              : `/image-specs?project_id=${projectId ?? ''}&script_task_id=${result.task_id}&compilation_id=${result.id}&tab=results`,
        }
      }
    } else if (activity.kind === 'consistencyEvaluation' && ids.evaluationTaskId) {
      const result = await getConsistencyEvaluation(ids.evaluationTaskId)
      if (ids.scriptTaskId !== null && result.script_task_id !== ids.scriptTaskId) {
        throw new Error('Task mismatch')
      }
      task = result
      progress = taskProgressPercent(result.progress)
      const projectId = ids.projectId
      enriched = {
        scriptTaskId: result.script_task_id,
        batchId: result.batch_task_id,
        evaluationTaskId: result.id,
        route:
          ids.scriptTaskId !== null && ids.batchId !== null
            ? activity.route
            : `/image-generation?project_id=${projectId ?? ''}&script_task_id=${result.script_task_id}&batch_id=${result.batch_task_id}&evaluation_task_id=${result.id}&tab=consistency`,
      }
    } else if (activity.kind === 'referencePromptBatch' || activity.kind === 'outlineSnapshot') {
      if (activity.jobId === undefined) return null
      const result = await jobsStore.refreshJob(activity.jobId)
      if (!result) throw new Error('Job unavailable')
      if (ids.projectId !== null && result.project_id !== null && result.project_id !== ids.projectId) {
        throw new Error('Project mismatch')
      }
      task = result
      progress = taskProgressPercent(jobsStore.getJobRecord(result.id)?.lastProgress) ?? progress
      enriched = {
        projectId: result.project_id ?? activity.projectId,
        jobId: result.id,
        ...(activity.kind === 'outlineSnapshot' ? { sessionId: result.target_id } : {}),
      }
    } else {
      return null // 旧记录缺少主键时保留快照，点击后说明无法精确定位。
    }

    if (!task) throw new Error('Task unavailable')
    const status = normalizeActivityStatus(task.status)
    return {
      ...activity,
      ...enriched,
      status,
      progress: status === 'succeeded' ? 100 : progress,
      updatedAt: task.updated_at,
      refreshFailed: false,
    }
  }

  /** 打开任务中心或窗口获焦时并行同步 /api/jobs 活跃列表与业务任务终态。 */
  const refreshActivities = (): Promise<void> => {
    if (refreshPromise) return refreshPromise
    refreshing.value = true
    const snapshots = [...activities.value]
    const initialStored = new Map(storedActivities.value.map((item) => [item.id, item]))
    // 同一脚本的多个批次/编译记录共用一次列表请求。
    const batches = new Map<number, ReturnType<typeof listGenerationBatches>>()
    const compilations = new Map<number, ReturnType<typeof listImageSpecCompilations>>()

    const jobsSync = jobsStore.fetchActiveJobs().catch(() => [])
    const detailSync = Promise.allSettled(
      snapshots.map((activity) => refreshSingleActivity(activity, batches, compilations)),
    )

    refreshPromise = (async () => {
      const [activeJobs, results] = await Promise.all([jobsSync, detailSync])
      const updatedById = new Map<string, WorkspaceActivity>()

      const dismissedSet = new Set(dismissedJobIds.value)
      snapshots.forEach((snapshot, index) => {
        const currentStored = storedActivities.value.find((item) => item.id === snapshot.id)
        const originalStored = initialStored.get(snapshot.id)
        // 刷新期间用户主动清除或删除的活动、以及已忽略的 jobId 不得被慢响应复活。
        if (snapshot.jobId !== undefined && dismissedSet.has(snapshot.jobId)) {
          return
        }
        if (originalStored && !currentStored) {
          return
        }
        // 查询期间页面可能收到更新的流式事件，不用旧查询覆盖该快照。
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
          if (result.value) updatedById.set(snapshot.id, result.value)
        } else {
          updatedById.set(snapshot.id, { ...snapshot, refreshFailed: true })
        }
      })

      if (updatedById.size > 0) {
        const existingIds = new Set(storedActivities.value.map((item) => item.id))
        const nextStored = storedActivities.value.map((item) => updatedById.get(item.id) ?? item)
        for (const [id, item] of updatedById.entries()) {
          if (!existingIds.has(id)) nextStored.unshift(item)
        }
        storedActivities.value = nextStored.slice(0, MAX_ACTIVITIES)
      }

      // 首次从 /api/jobs?active=true 发现的新任务若无本地元数据，顺带补拉一次标签与定位参数。
      const refreshedIds = new Set(snapshots.map((item) => item.id))
      const refreshedTargetKeys = new Set(
        snapshots.map((item) => activityTargetKey(item)).filter((key): key is string => key !== null),
      )
      const newlyDiscovered = activeJobs
        .map((job) => {
          if (dismissedSet.has(job.id)) return null
          const id = activityIdForJob(job)
          const kind = activityKindForJobKind(job.kind)
          if (!id || !kind || refreshedIds.has(id) || refreshedTargetKeys.has(jobTargetKey(kind, job.target_id))) {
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
            outcome.value &&
            (outcome.value.jobId === undefined || !latestDismissed.has(outcome.value.jobId))
          ) {
            upsertActivity(outcome.value)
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

  return { activities, refreshing, upsertActivity, refreshActivities, clearFinished, removeActivity }
})
