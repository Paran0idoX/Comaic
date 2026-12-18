import {
  computed,
  getCurrentScope,
  onScopeDispose,
  ref,
  toValue,
  watch,
  type MaybeRefOrGetter,
} from 'vue'
import { ApiError } from '@/api/errors'
import {
  isActiveJobStatus,
  isTerminalJobStatus,
  type BackgroundJob,
  type JobKind,
  type JobStatus,
  type JobStreamEvent,
  type JobTargetType,
} from '@/api/jobs'
import { reduceJobEvents, type JobReducer } from '@/runs/types'
import { useJobsStore, type JobConnectionState, type JobRecord } from '@/stores/jobs'

export type UseJobOptions<State> = {
  /** 限定监听的 JobKind（同 target_type 下有多种任务时必须指定，避免互相串线）。 */
  kind?: JobKind | readonly JobKind[]
  reducer?: JobReducer<State>
  initialState?: () => State
  /** 是否在当前目标处于活跃状态但本地尚无 Job 记录时自动查询 /api/jobs 续接。 */
  autoDiscover?: boolean
  /** 自动发现时是否仅查询活跃 Job（避免在打开页面时对历史终态任务重放 onDone/错误提示）。 */
  discoverActiveOnly?: boolean
  /** 控制是否启用自动发现/订阅（默认 true）；对历史终态对象可设为 false 避免多余请求。 */
  enabled?: MaybeRefOrGetter<boolean>
  onEvent?: (event: JobStreamEvent, job: BackgroundJob | null, state: State) => void
  onDone?: (job: BackgroundJob, state: State) => void
  onError?: (error: ApiError, job: BackgroundJob | null) => void
}

const defaultInitialState = <State>(): State => [] as unknown as State
const defaultReducer = <State>(state: State, event: JobStreamEvent): State =>
  [...(Array.isArray(state) ? state : []), event] as unknown as State

/**
 * 面向单一业务目标的响应式后台 Job 订阅组合式函数：
 * 自动按 (targetType, targetId) 发现或绑定活跃 Job，经纯函数 reducer 归约事件流，并在作用域销毁时释放引用计数。
 */
export function useJob<State = JobStreamEvent[]>(
  targetType: MaybeRefOrGetter<JobTargetType>,
  targetId: MaybeRefOrGetter<number | null | undefined>,
  options: UseJobOptions<State> = {},
) {
  const jobsStore = useJobsStore()
  const reducer = options.reducer ?? defaultReducer<State>
  const createInitialState = options.initialState ?? defaultInitialState<State>

  const resolvedTargetType = computed(() => toValue(targetType))
  const resolvedTargetId = computed(() => {
    const value = toValue(targetId)
    return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 ? value : null
  })
  const isEnabled = computed(() => (options.enabled === undefined ? true : Boolean(toValue(options.enabled))))

  const attachedJobId = ref<number | null>(null)
  const discovering = ref(false)
  let unsubscribeCurrent: (() => void) | null = null
  let subscribedJobId: number | null = null
  let subscribedTargetKey: string | null = null
  let discoverSequence = 0
  let doneNotifiedJobId: number | null = null
  let discoveredTargetKey: string | null = null

  const matchesKind = (jobKind: JobKind): boolean => {
    if (!options.kind) return true
    return typeof options.kind === 'string'
      ? jobKind === options.kind
      : options.kind.includes(jobKind)
  }

  const job = computed<BackgroundJob | null>(() => {
    const type = resolvedTargetType.value
    const id = resolvedTargetId.value
    if (id === null) return null
    const latest = jobsStore.getLatestJobForTarget(type, id, options.kind)
    if (attachedJobId.value !== null) {
      const explicit = jobsStore.getJobRecord(attachedJobId.value)?.job ?? null
      if (
        explicit &&
        explicit.target_type === type &&
        explicit.target_id === id &&
        matchesKind(explicit.kind)
      ) {
        // 同目标出现新的活跃任务或更高 id 的续跑任务时，不能被旧附着句柄遮蔽。
        if (
          latest &&
          latest.id !== explicit.id &&
          (isActiveJobStatus(latest.status) || (!isActiveJobStatus(explicit.status) && latest.id > explicit.id))
        ) {
          return latest
        }
        return explicit
      }
    }
    return latest
  })

  const record = computed<JobRecord | null>(() =>
    job.value ? jobsStore.getJobRecord(job.value.id) : null,
  )
  const status = computed<JobStatus | null>(() => job.value?.status ?? null)
  const isActive = computed(() => isActiveJobStatus(status.value))
  const isTerminal = computed(() => isTerminalJobStatus(status.value))
  const connectionState = computed<JobConnectionState>(() => record.value?.connectionState ?? 'idle')
  const streamError = computed<ApiError | null>(() => record.value?.streamError ?? null)
  const events = computed<JobStreamEvent[]>(() => record.value?.events ?? [])

  // 增量归约缓存：事件序列仅尾部追加时按 O(1) 推进，避免长任务上千条 SSE 事件触发 O(N^2) 全量重放卡死主线程。
  let cachedJobId: number | null = null
  let cachedTargetKey: string | null = null
  let cachedEventsLength = 0
  let cachedFirstEvent: JobStreamEvent | null = null
  let cachedLastEvent: JobStreamEvent | null = null
  let cachedState: State | null = null
  let hasCachedState = false

  const state = computed<State>(() => {
    const currentJobId = job.value?.id ?? null
    const currentTargetKey =
      resolvedTargetId.value !== null
        ? `${resolvedTargetType.value}:${resolvedTargetId.value}`
        : null
    const list = events.value
    const canAdvance =
      hasCachedState &&
      cachedEventsLength > 0 &&
      currentJobId === cachedJobId &&
      currentTargetKey === cachedTargetKey &&
      list.length >= cachedEventsLength &&
      list[0] === cachedFirstEvent &&
      list[cachedEventsLength - 1] === cachedLastEvent

    let nextState: State
    if (canAdvance) {
      nextState = cachedState as State
      for (let i = cachedEventsLength; i < list.length; i += 1) {
        nextState = reducer(nextState, list[i]!)
      }
    } else {
      nextState = reduceJobEvents(createInitialState(), list, reducer)
    }

    cachedJobId = currentJobId
    cachedTargetKey = currentTargetKey
    cachedEventsLength = list.length
    cachedFirstEvent = list.length > 0 ? list[0]! : null
    cachedLastEvent = list.length > 0 ? list[list.length - 1]! : null
    cachedState = nextState
    hasCachedState = true
    return nextState
  })

  const stop = () => {
    discoverSequence += 1
    if (unsubscribeCurrent !== null) {
      unsubscribeCurrent()
      unsubscribeCurrent = null
    }
    subscribedJobId = null
    subscribedTargetKey = null
  }

  const subscribeToJob = (
    targetJob: BackgroundJob,
    subscribeOptions: { replayTerminalStream?: boolean } = {},
  ) => {
    if (subscribedJobId === targetJob.id && unsubscribeCurrent !== null) return
    if (unsubscribeCurrent !== null) {
      unsubscribeCurrent()
      unsubscribeCurrent = null
    }
    const targetKey = `${targetJob.target_type}:${targetJob.target_id}`
    subscribedJobId = targetJob.id
    subscribedTargetKey = targetKey
    discoveredTargetKey = targetKey

    let released = false
    let unsubscribe: (() => void) | null = null
    const release = () => {
      if (released) return
      released = true
      if (subscribedJobId === targetJob.id) {
        subscribedJobId = null
        subscribedTargetKey = null
        unsubscribeCurrent = null
      }
      unsubscribe?.()
      unsubscribe = null
    }
    unsubscribeCurrent = release
    unsubscribe = jobsStore.subscribe(targetJob.id, {
      replayTerminalStream: subscribeOptions.replayTerminalStream,
      onEvent: (event, currentJob) => {
        if (released || subscribedJobId !== targetJob.id) return
        const isDone = event.type === 'done' && doneNotifiedJobId !== event.data.id
        // 未注册逐事件回调且非终态帧时不强制同步求值 state，交由 Vue 在单帧内合并推进。
        if (!options.onEvent && !isDone) return
        const nextState = state.value
        options.onEvent?.(event, currentJob, nextState)
        if (isDone) {
          doneNotifiedJobId = event.data.id
          release()
          options.onDone?.(event.data, nextState)
        }
      },
      onError: (error, currentJob) => {
        if (released || subscribedJobId !== targetJob.id) return
        options.onError?.(error, currentJob)
      },
    })
    if (released) {
      unsubscribe()
      unsubscribe = null
    }
  }

  const discover = async (activeOnly = false): Promise<BackgroundJob | null> => {
    const type = resolvedTargetType.value
    const id = resolvedTargetId.value
    if (id === null) return null
    const token = ++discoverSequence
    discovering.value = true
    try {
      const items = await jobsStore.fetchTargetJobs(type, id, {
        activeOnly,
        limit: Array.isArray(options.kind) ? 5 : 1,
        kind: options.kind,
      })
      if (token !== discoverSequence || resolvedTargetType.value !== type || resolvedTargetId.value !== id) {
        return null
      }
      const latest = items[0] ?? null
      if (!latest) return null
      attachedJobId.value = latest.id
      if (isActiveJobStatus(latest.status)) {
        subscribeToJob(latest)
      } else if (isEnabled.value && doneNotifiedJobId !== latest.id) {
        // 业务任务列表读到 running、但在发现 Job 前后端已转终态时，立即触发终态回读防止界面卡死。
        doneNotifiedJobId = latest.id
        options.onDone?.(latest, state.value)
      }
      return latest
    } catch (error) {
      if (token === discoverSequence && resolvedTargetType.value === type && resolvedTargetId.value === id) {
        options.onError?.(
          error instanceof ApiError ? error : new ApiError('Failed to discover background job'),
          null,
        )
      }
      return null
    } finally {
      if (token === discoverSequence) {
        discovering.value = false
      }
    }
  }

  const attach = (nextJob: BackgroundJob) => {
    const upserted = jobsStore.upsertJob(nextJob)
    if (subscribedJobId !== null && subscribedJobId !== upserted.job.id) {
      stop()
    }
    attachedJobId.value = upserted.job.id
    doneNotifiedJobId = null
    if (
      !isEnabled.value ||
      resolvedTargetType.value !== upserted.job.target_type ||
      resolvedTargetId.value !== upserted.job.target_id ||
      !matchesKind(upserted.job.kind)
    ) {
      return
    }
    const hasStreamDone = upserted.events.some((event) => event.type === 'done')
    if (!upserted.doneReceived || !hasStreamDone) {
      subscribeToJob(upserted.job, { replayTerminalStream: !hasStreamDone })
      return
    }
    const nextState = state.value
    for (const buffered of upserted.events) {
      options.onEvent?.(buffered, upserted.job, nextState)
    }
    if (doneNotifiedJobId !== upserted.job.id) {
      doneNotifiedJobId = upserted.job.id
      options.onDone?.(upserted.job, nextState)
    }
  }

  const suspend = async (): Promise<BackgroundJob | null> => {
    const current = job.value
    if (current && isActiveJobStatus(current.status)) {
      return jobsStore.suspend(current.id)
    }
    const id = resolvedTargetId.value
    if (id === null) return null
    return jobsStore.suspendTarget(resolvedTargetType.value, id, options.kind)
  }

  watch(
    [resolvedTargetType, resolvedTargetId, isEnabled, () => job.value?.id ?? null],
    ([type, id, enabled, currentJobId], previous) => {
      const prevType = previous?.[0]
      const prevId = previous?.[1]
      const prevEnabled = previous?.[2]
      const nextTargetKey = id !== null ? `${type}:${id}` : null
      if (type !== prevType || id !== prevId) {
        // attach() 可能在同一次事件循环内早于 watch 触发；若已订阅的正是当前目标则直接复用，不重复断连重建。
        if (subscribedTargetKey !== nextTargetKey) {
          stop()
        }
        const attachedRecord =
          attachedJobId.value !== null ? jobsStore.getJobRecord(attachedJobId.value) : null
        if (
          !attachedRecord ||
          attachedRecord.job.target_type !== type ||
          attachedRecord.job.target_id !== id
        ) {
          attachedJobId.value = null
          doneNotifiedJobId = null
        }
        discoveredTargetKey = null
      } else if (enabled && prevEnabled === false) {
        discoveredTargetKey = null
      }

      if (id === null || !enabled) {
        stop()
        return
      }

      const active =
        currentJobId !== null
          ? jobsStore.getJobRecord(currentJobId)?.job ?? null
          : jobsStore.getActiveJobForTarget(type, id, options.kind)

      if (active && isActiveJobStatus(active.status)) {
        subscribeToJob(active)
        return
      }

      const existingRecord = active ? jobsStore.getJobRecord(active.id) : null
      if (active && existingRecord && !existingRecord.doneReceived) {
        subscribeToJob(active)
        return
      }

      const targetKey = `${type}:${id}`
      if (options.autoDiscover !== false && discoveredTargetKey !== targetKey) {
        // 同一目标在当前激活周期只自动发现一次，避免终态回写时触发重复查询循环。
        discoveredTargetKey = targetKey
        void discover(Boolean(options.discoverActiveOnly))
      }
    },
    { immediate: true },
  )

  if (getCurrentScope()) {
    onScopeDispose(stop)
  }

  return {
    job,
    record,
    status,
    isActive,
    isTerminal,
    connectionState,
    streamError,
    events,
    state,
    discovering,
    attach,
    discover,
    suspend,
    stop,
  }
}

export type TargetJobWatcherOptions<State> = {
  reducer: JobReducer<State>
  initialState: (targetId: number) => State
  onEvent?: (targetId: number, event: JobStreamEvent, state: State, job: BackgroundJob | null) => void
  onDone?: (targetId: number, job: BackgroundJob | null, state: State) => void
  onError?: (targetId: number, error: ApiError) => void
}

/**
 * 面向并发多目标列表（如批量参考图生成）的统一订阅管理器：
 * 共享 useJobsStore 的引用计数连接，并按 targetId 维护纯函数归约状态与切换清理边界。
 */
export function useTargetJobWatchers<State>(
  targetType: JobTargetType,
  options: TargetJobWatcherOptions<State>,
) {
  const jobsStore = useJobsStore()
  const activeHandles = new Map<
    number,
    { jobId: number | null; stop: () => void; token: number }
  >()
  const states = new Map<number, State>()
  let sequence = 0

  const stop = (targetId: number) => {
    const existing = activeHandles.get(targetId)
    if (existing) {
      existing.token = -1
      existing.stop()
      activeHandles.delete(targetId)
    }
  }

  const stopAll = (keepTargetIds?: ReadonlySet<number>) => {
    for (const targetId of Array.from(activeHandles.keys())) {
      if (keepTargetIds?.has(targetId)) continue
      stop(targetId)
    }
  }

  const getState = (targetId: number): State => {
    let current = states.get(targetId)
    if (current === undefined) {
      current = options.initialState(targetId)
      states.set(targetId, current)
    }
    return current
  }

  const attachSubscription = (targetId: number, job: BackgroundJob, token: number) => {
    const handle = activeHandles.get(targetId)
    if (!handle || handle.token !== token) return
    const record = jobsStore.upsertJob(job)
    let runState = reduceJobEvents(options.initialState(targetId), record.events, options.reducer)
    states.set(targetId, runState)

    if (record.doneReceived) {
      activeHandles.delete(targetId)
      options.onDone?.(targetId, record.job, runState)
      return
    }

    let released = false
    let unsubscribe: (() => void) | null = null
    const release = () => {
      if (released) return
      released = true
      const currentHandle = activeHandles.get(targetId)
      if (currentHandle && currentHandle.token === token) {
        currentHandle.token = -1
        activeHandles.delete(targetId)
      }
      unsubscribe?.()
      unsubscribe = null
    }

    handle.jobId = record.job.id
    handle.stop = release
    unsubscribe = jobsStore.subscribe(record.job.id, {
      onEvent: (event, currentJob) => {
        const currentHandle = activeHandles.get(targetId)
        if (released || !currentHandle || currentHandle.token !== token) return
        runState = options.reducer(runState, event)
        states.set(targetId, runState)
        options.onEvent?.(targetId, event, runState, currentJob)
        if (event.type === 'done') {
          release()
          options.onDone?.(targetId, event.data, runState)
        }
      },
      onError: (error) => {
        const currentHandle = activeHandles.get(targetId)
        if (released || !currentHandle || currentHandle.token !== token) return
        release()
        options.onError?.(targetId, error)
      },
    })
    if (released) {
      unsubscribe()
      unsubscribe = null
    }
  }

  const watchTarget = (targetId: number, explicitJob?: BackgroundJob | null) => {
    const resolvedExplicit = explicitJob ?? jobsStore.getActiveJobForTarget(targetType, targetId)
    const existing = activeHandles.get(targetId)
    if (existing) {
      if (resolvedExplicit && existing.jobId === resolvedExplicit.id) return
      if (!resolvedExplicit) return
      stop(targetId)
    }

    const token = ++sequence
    activeHandles.set(targetId, { jobId: resolvedExplicit?.id ?? null, stop: () => {}, token })

    if (resolvedExplicit) {
      attachSubscription(targetId, resolvedExplicit, token)
      return
    }

    void jobsStore
      .fetchTargetJobs(targetType, targetId, { activeOnly: false, limit: 1 })
      .then((items) => {
        const handle = activeHandles.get(targetId)
        if (!handle || handle.token !== token) return
        const latest = items[0] ?? null
        if (!latest) {
          activeHandles.delete(targetId)
          options.onDone?.(targetId, null, getState(targetId))
          return
        }
        attachSubscription(targetId, latest, token)
      })
      .catch((error) => {
        const handle = activeHandles.get(targetId)
        if (!handle || handle.token !== token) return
        activeHandles.delete(targetId)
        options.onError?.(
          targetId,
          error instanceof ApiError ? error : new ApiError('Failed to watch background job'),
        )
      })
  }

  const suspend = (targetId: number): Promise<BackgroundJob> =>
    jobsStore.suspendTarget(targetType, targetId)

  if (getCurrentScope()) {
    onScopeDispose(() => stopAll())
  }

  return {
    watch: watchTarget,
    stop,
    stopAll,
    getState,
    suspend,
  }
}
