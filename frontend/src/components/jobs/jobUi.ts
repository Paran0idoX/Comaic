import type { JobLane, JobStatus } from '@/api/jobs'
import type { ActivityKind, WorkspaceActivity } from '@/utils/workspaceActivity'

export type ActivityScopeFilter = 'all' | 'current'

export type ActivityGroups = {
  active: WorkspaceActivity[]
  attention: WorkspaceActivity[]
  completed: WorkspaceActivity[]
}

export type ActivityPillSummary = {
  running: number
  queued: number
  active: number
  attention: number
  mode: 'running' | 'queued' | 'attention' | 'idle'
}

/** 将活动或后台任务状态收敛为标准 5 态（queued / running / succeeded / failed / suspended）。 */
export const normalizeJobUiStatus = (status: string | null | undefined): JobStatus => {
  if (status === 'running') return 'running'
  if (status === 'succeeded') return 'succeeded'
  if (status === 'failed') return 'failed'
  if (status === 'suspended') return 'suspended'
  return 'queued'
}

/** 进度百分比钳位到 0..100；未知或无效数值返回 null 以表达不确定进度。 */
export const clampProgress = (value: number | null | undefined): number | null => {
  if (value === null || value === undefined || typeof value !== 'number' || !Number.isFinite(value)) {
    return null
  }
  return Math.max(0, Math.min(100, Math.round(value)))
}

/** 按业务任务类型推导默认执行通道（与 backend/jobs 的 JobLane 保持一致）。 */
export const laneForActivityKind = (kind: ActivityKind): JobLane => {
  if (kind === 'imageGeneration' || kind === 'referenceImage') return 'render'
  if (kind === 'consistencyEvaluation') return 'eval'
  return 'llm'
}

/** 按项目范围过滤并拆分为 进行中与排队 / 需处理 / 已完成 3 组。 */
export const groupActivities = (
  activities: readonly WorkspaceActivity[],
  scope: ActivityScopeFilter,
  selectedProjectId: number | null,
): ActivityGroups => {
  const filtered =
    scope === 'current' && selectedProjectId !== null
      ? activities.filter((item) => item.projectId === selectedProjectId)
      : [...activities]

  const active: WorkspaceActivity[] = []
  const attention: WorkspaceActivity[] = []
  const completed: WorkspaceActivity[] = []

  for (const item of filtered) {
    const status = normalizeJobUiStatus(item.status)
    if (status === 'running' || status === 'queued') {
      active.push(item)
    } else if (status === 'failed' || status === 'suspended') {
      attention.push(item)
    } else {
      completed.push(item)
    }
  }

  // 进行中组内让运行中的任务排在排队任务之前，保持原有同态时间顺序。
  active.sort((left, right) => {
    const leftRunning = normalizeJobUiStatus(left.status) === 'running' ? 0 : 1
    const rightRunning = normalizeJobUiStatus(right.status) === 'running' ? 0 : 1
    return leftRunning - rightRunning
  })

  return { active, attention, completed }
}

/** 汇总顶栏聚合胶囊所需的活跃与待处理计数。 */
export const summarizeActivityPill = (
  activities: readonly WorkspaceActivity[],
): ActivityPillSummary => {
  let running = 0
  let queued = 0
  let attention = 0

  for (const item of activities) {
    const status = normalizeJobUiStatus(item.status)
    if (status === 'running') running += 1
    else if (status === 'queued') queued += 1
    else if (status === 'failed' || status === 'suspended') attention += 1
  }

  const active = running + queued
  const mode: ActivityPillSummary['mode'] =
    running > 0 ? 'running' : queued > 0 ? 'queued' : attention > 0 ? 'attention' : 'idle'

  return { running, queued, active, attention, mode }
}
