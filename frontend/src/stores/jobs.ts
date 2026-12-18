import { computed, markRaw, ref } from 'vue'
import { defineStore } from 'pinia'
import { ApiError } from '@/api/errors'
import {
  getJob,
  isActiveJobStatus,
  isTerminalJobStatus,
  jobEventsUrl,
  listJobs,
  suspendJob,
  type BackgroundJob,
  type JobErrorEventData,
  type JobKind,
  type JobProgressEventData,
  type JobStatusEventData,
  type JobStreamEvent,
  type JobTargetType,
} from '@/api/jobs'

export type JobConnectionState = 'idle' | 'connecting' | 'open' | 'reconnecting' | 'closed'

export type JobRecord = {
  job: BackgroundJob
  events: JobStreamEvent[]
  lastSeq: number
  lastProgress: JobProgressEventData | null
  connectionState: JobConnectionState
  streamError: ApiError | null
  doneReceived: boolean
}

export type JobEventListener = (event: JobStreamEvent, job: BackgroundJob | null) => void
export type JobErrorListener = (error: ApiError, job: BackgroundJob | null) => void

export type SubscribeJobOptions = {
  onEvent?: JobEventListener
  onError?: JobErrorListener
  /** 新订阅者接入已存在事件缓冲的 Job 时，是否立即同步重放已有事件。 */
  replay?: boolean
  /** 若调用方刚拿到已终态的 Job 且尚未消费过其 SSE 事件流，允许打开一次事件流补齐持久化事件与 done。 */
  replayTerminalStream?: boolean
}

type SubscriptionEntry = {
  refCount: number
  source: EventSource | null
  reconnectTimer: ReturnType<typeof setTimeout> | null
  reconnectAttempt: number
  onlineHandler: (() => void) | null
  listeners: Set<JobEventListener>
  errorListeners: Set<JobErrorListener>
  lastSeq: number
  doneReceived: boolean
  generation: number
  /** 在首次 refreshJob 完成前已收到的事件暂存于此，建档时按序并入避免丢事件。 */
  pendingEvents: JobStreamEvent[]
}

const MAX_RECONNECT_DELAY_MS = 10_000
const BASE_RECONNECT_DELAY_MS = 1000
// HTTP/1.1 同源最多 6 条并发连接；限制 SSE 并发数为 3，避免队列长任务占满连接池导致页面 fetch 一直转圈。
const MAX_CONCURRENT_STREAMS = 3

const parseSeq = (raw: string | null | undefined): number => {
  if (!raw) return 0
  const parsed = Number(raw)
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : 0
}

const toApiError = (error: unknown, fallback: string): ApiError =>
  error instanceof ApiError
    ? error
    : new ApiError(error instanceof Error && error.message ? error.message : fallback)

const extractProgress = (source: unknown): JobProgressEventData | null => {
  if (source !== null && typeof source === 'object' && !Array.isArray(source)) {
    return source as JobProgressEventData
  }
  return null
}

/**
 * 统一后台 Job 注册表：以 jobId 为键缓存任务与事件缓冲，通过引用计数共享 EventSource，
 * 并在断网重连、页面刷新与项目切换时从数据库事实源无损续传进度。
 */
export const useJobsStore = defineStore('jobs', () => {
  const records = ref<Record<number, JobRecord>>({})
  const subscriptions = new Map<number, SubscriptionEntry>()
  const inFlightActiveFetches = new Map<string, Promise<BackgroundJob[]>>()

  const getOrCreateSubscription = (jobId: number): SubscriptionEntry => {
    let entry = subscriptions.get(jobId)
    if (!entry) {
      const existing = records.value[jobId]
      entry = {
        refCount: 0,
        source: null,
        reconnectTimer: null,
        reconnectAttempt: 0,
        onlineHandler: null,
        listeners: new Set(),
        errorListeners: new Set(),
        lastSeq: existing?.lastSeq ?? 0,
        doneReceived: existing?.doneReceived ?? false,
        generation: 0,
        pendingEvents: [],
      }
      subscriptions.set(jobId, entry)
    }
    return entry
  }

  const clearReconnectHooks = (entry: SubscriptionEntry) => {
    if (entry.reconnectTimer !== null) {
      clearTimeout(entry.reconnectTimer)
      entry.reconnectTimer = null
    }
    if (entry.onlineHandler !== null && typeof window !== 'undefined') {
      window.removeEventListener('online', entry.onlineHandler)
      entry.onlineHandler = null
    }
  }

  const activeStreamIds = new Set<number>()
  const pendingStreamQueue: number[] = []

  const dequeuePendingStream = (jobId: number) => {
    const index = pendingStreamQueue.indexOf(jobId)
    if (index !== -1) pendingStreamQueue.splice(index, 1)
  }

  const enqueuePendingStream = (jobId: number) => {
    if (activeStreamIds.has(jobId) || pendingStreamQueue.includes(jobId)) return
    if (records.value[jobId]?.job.status === 'running') {
      pendingStreamQueue.unshift(jobId)
    } else {
      pendingStreamQueue.push(jobId)
    }
  }

  const closeConnection = (jobId: number, entry: SubscriptionEntry, nextState: JobConnectionState = 'closed') => {
    entry.generation += 1
    clearReconnectHooks(entry)
    if (entry.source !== null) {
      entry.source.close()
      entry.source = null
    }
    const hadActiveSlot = activeStreamIds.delete(jobId)
    dequeuePendingStream(jobId)
    const record = records.value[jobId]
    if (record) {
      record.connectionState = nextState
    }
    if (hadActiveSlot) {
      pumpPendingStreams()
    }
  }

  const applyStreamEventToRecord = (record: JobRecord, event: JobStreamEvent) => {
    if (event.type === 'done') return
    // SSE 事件与负载均不可变，使用 markRaw 避免 Vue 递归代理兆字节级历史事件数组导致主线程卡顿。
    const rawEvent = markRaw(event)
    record.lastSeq = Math.max(record.lastSeq, rawEvent.seq)
    record.streamError = null
    record.events = markRaw([...record.events, rawEvent])

    if (rawEvent.type === 'status') {
      const incomingTerminal = isTerminalJobStatus(rawEvent.data.status)
      const existingTerminal = isTerminalJobStatus(record.job.status)
      const nextStatus =
        existingTerminal && !incomingTerminal
          ? record.job.status
          : record.job.status === 'running' && rawEvent.data.status === 'queued'
            ? 'running'
            : rawEvent.data.status
      record.job = {
        ...record.job,
        status: nextStatus,
        attempt: Math.max(record.job.attempt, rawEvent.data.attempt ?? record.job.attempt),
        error_code:
          nextStatus === 'running'
            ? null
            : rawEvent.data.error_code !== undefined
              ? rawEvent.data.error_code
              : record.job.error_code,
        error_params:
          nextStatus === 'running'
            ? {}
            : rawEvent.data.error_params !== undefined
              ? { ...rawEvent.data.error_params }
              : record.job.error_params,
        updated_at: new Date().toISOString(),
      }
      const resultProgress = extractProgress(rawEvent.data.result?.progress)
      if (resultProgress) {
        record.lastProgress = markRaw(resultProgress)
      }
    } else if (rawEvent.type === 'progress') {
      record.lastProgress = markRaw(rawEvent.data)
      if (record.job.status === 'queued') {
        record.job = {
          ...record.job,
          status: 'running',
          updated_at: new Date().toISOString(),
        }
      }
    } else if (rawEvent.type === 'error') {
      record.job = {
        ...record.job,
        error_code: rawEvent.data.error_code,
        error_params: { ...rawEvent.data.error_params },
        updated_at: new Date().toISOString(),
      }
    }
  }

  const upsertJob = (job: BackgroundJob): JobRecord => {
    const existing = records.value[job.id]
    if (!existing) {
      const entry = subscriptions.get(job.id)
      const terminal = isTerminalJobStatus(job.status)
      const record: JobRecord = {
        job: { ...job, error_params: { ...job.error_params } },
        events: markRaw([]),
        lastSeq: entry?.lastSeq ?? 0,
        lastProgress: null,
        connectionState: entry?.source ? 'open' : 'idle',
        streamError: null,
        doneReceived: entry?.doneReceived ?? terminal,
      }
      records.value[job.id] = record
      const reactiveRecord = records.value[job.id]!
      if (entry && entry.pendingEvents.length > 0) {
        const drained = entry.pendingEvents
          .splice(0, entry.pendingEvents.length)
          .map((item) => markRaw(item))
        if (terminal) {
          reactiveRecord.events = markRaw([...drained])
          for (const buffered of drained) {
            reactiveRecord.lastSeq = Math.max(reactiveRecord.lastSeq, buffered.seq)
            if (buffered.type === 'progress') {
              reactiveRecord.lastProgress = markRaw(buffered.data)
            } else if (buffered.type === 'status') {
              const resultProgress = extractProgress(buffered.data.result?.progress)
              if (resultProgress) reactiveRecord.lastProgress = markRaw(resultProgress)
            }
          }
        } else {
          for (const buffered of drained) {
            applyStreamEventToRecord(reactiveRecord, buffered)
          }
        }
      }
      return reactiveRecord
    }
    // 同一 jobId 一旦进入终态不可回退为活跃态，且 running/cancel_requested/attempt 均单调不回退。
    if (isTerminalJobStatus(existing.job.status) && isActiveJobStatus(job.status)) {
      return existing
    }
    const preventQueueRegression = existing.job.status === 'running' && job.status === 'queued'
    const nextStatus = preventQueueRegression ? 'running' : job.status
    const existingMs = Date.parse(existing.job.updated_at)
    const incomingMs = Date.parse(job.updated_at)
    const keepExistingTimestamp =
      preventQueueRegression &&
      Number.isFinite(existingMs) &&
      (!Number.isFinite(incomingMs) || existingMs > incomingMs)
    existing.job = {
      ...job,
      status: nextStatus,
      cancel_requested: existing.job.cancel_requested || job.cancel_requested,
      attempt: Math.max(existing.job.attempt, job.attempt),
      started_at: job.started_at ?? existing.job.started_at,
      updated_at: keepExistingTimestamp ? existing.job.updated_at : job.updated_at,
      error_params: { ...job.error_params },
    }
    return existing
  }

  const upsertJobs = (jobs: BackgroundJob[]): JobRecord[] => jobs.map((job) => upsertJob(job))

  const getJobRecord = (jobId: number): JobRecord | null => records.value[jobId] ?? null

  const matchesJobKind = (
    jobKind: JobKind,
    filter?: JobKind | readonly JobKind[],
  ): boolean => {
    if (!filter) return true
    return typeof filter === 'string' ? jobKind === filter : filter.includes(jobKind)
  }

  const getActiveJobForTarget = (
    targetType: JobTargetType,
    targetId: number,
    kind?: JobKind | readonly JobKind[],
  ): BackgroundJob | null => {
    let best: BackgroundJob | null = null
    for (const record of Object.values(records.value)) {
      const job = record.job
      if (job.target_type !== targetType || job.target_id !== targetId) continue
      if (!matchesJobKind(job.kind, kind)) continue
      if (!isActiveJobStatus(job.status)) continue
      if (best === null || job.id > best.id) best = job
    }
    return best
  }

  const getLatestJobForTarget = (
    targetType: JobTargetType,
    targetId: number,
    kind?: JobKind | readonly JobKind[],
  ): BackgroundJob | null => {
    const active = getActiveJobForTarget(targetType, targetId, kind)
    if (active !== null) return active
    let best: BackgroundJob | null = null
    for (const record of Object.values(records.value)) {
      const job = record.job
      if (job.target_type !== targetType || job.target_id !== targetId) continue
      if (!matchesJobKind(job.kind, kind)) continue
      if (best === null || job.id > best.id) best = job
    }
    return best
  }

  const listJobsForProject = (
    projectId: number | null,
    filters: { kind?: JobKind; targetType?: JobTargetType; activeOnly?: boolean } = {},
  ): BackgroundJob[] =>
    Object.values(records.value)
      .map((record) => record.job)
      .filter((job) => {
        if (projectId !== null && job.project_id !== projectId) return false
        if (filters.kind && job.kind !== filters.kind) return false
        if (filters.targetType && job.target_type !== filters.targetType) return false
        if (filters.activeOnly && !isActiveJobStatus(job.status)) return false
        return true
      })
      .sort((left, right) => right.id - left.id)

  const activeJobs = computed<BackgroundJob[]>(() =>
    Object.values(records.value)
      .map((record) => record.job)
      .filter((job) => isActiveJobStatus(job.status))
      .sort((left, right) => right.id - left.id),
  )

  const refreshJob = async (jobId: number): Promise<BackgroundJob | null> => {
    try {
      const job = await getJob(jobId)
      upsertJob(job)
      return job
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        return null
      }
      throw error
    }
  }

  const fetchActiveJobs = (
    options: { projectId?: number | null; kind?: JobKind; targetType?: JobTargetType } = {},
  ): Promise<BackgroundJob[]> => {
    const scopeKey = JSON.stringify([
      options.projectId ?? null,
      options.kind ?? null,
      options.targetType ?? null,
    ])
    const existingFetch = inFlightActiveFetches.get(scopeKey)
    if (existingFetch) return existingFetch

    const previouslyActiveIds = Object.values(records.value)
      .filter((record) => {
        const job = record.job
        if (!isActiveJobStatus(job.status)) return false
        if (options.projectId != null && job.project_id !== options.projectId) return false
        if (options.kind && job.kind !== options.kind) return false
        if (options.targetType && job.target_type !== options.targetType) return false
        return true
      })
      .map((record) => record.job.id)

    const pending = (async () => {
      const items = await listJobs({
        active: true,
        projectId: options.projectId,
        kind: options.kind,
        targetType: options.targetType,
      })
      upsertJobs(items)

      const activeIds = new Set(items.map((job) => job.id))
      // 离页期间完成或失败的 Job 会从 active=true 列表消失，主动补拉终态快照避免状态卡死。
      const disappearedIds = previouslyActiveIds.filter((id) => {
        if (activeIds.has(id)) return false
        const current = records.value[id]
        return current !== undefined && isActiveJobStatus(current.job.status)
      })
      if (disappearedIds.length > 0) {
        const refreshed = await Promise.allSettled(disappearedIds.map((id) => refreshJob(id)))
        refreshed.forEach((outcome, index) => {
          const jobId = disappearedIds[index]!
          // 已删除项目的 Job 返回 404 且无活跃订阅时清理本地残留，防止顶栏一直显示幽灵运行态。
          if (
            outcome.status === 'fulfilled' &&
            outcome.value === null &&
            (subscriptions.get(jobId)?.refCount ?? 0) === 0
          ) {
            delete records.value[jobId]
          }
        })
      }
      return items
    })().finally(() => {
      inFlightActiveFetches.delete(scopeKey)
    })

    inFlightActiveFetches.set(scopeKey, pending)
    return pending
  }

  const fetchTargetJobs = async (
    targetType: JobTargetType,
    targetId: number,
    options: { activeOnly?: boolean; limit?: number; kind?: JobKind | readonly JobKind[] } = {},
  ): Promise<BackgroundJob[]> => {
    const singleKind = typeof options.kind === 'string' ? options.kind : undefined
    const items = await listJobs({
      targetType,
      targetId,
      kind: singleKind,
      active: options.activeOnly ? true : undefined,
      limit: options.limit ?? 10,
    })
    const filtered = options.kind
      ? items.filter((item) => matchesJobKind(item.kind, options.kind))
      : items
    upsertJobs(filtered)
    return filtered
  }

  const notifyEvent = (jobId: number, entry: SubscriptionEntry, event: JobStreamEvent) => {
    const job = records.value[jobId]?.job ?? null
    for (const listener of Array.from(entry.listeners)) {
      listener(event, job)
    }
  }

  const notifyError = (jobId: number, entry: SubscriptionEntry, error: ApiError) => {
    const record = records.value[jobId]
    if (record) record.streamError = error
    const job = record?.job ?? null
    for (const listener of Array.from(entry.errorListeners)) {
      listener(error, job)
    }
  }

  const handleParsedEvent = (jobId: number, entry: SubscriptionEntry, event: JobStreamEvent) => {
    const record = records.value[jobId]
    if (event.type === 'done') {
      if (entry.doneReceived) return
      entry.doneReceived = true
      entry.lastSeq = Math.max(entry.lastSeq, event.seq)
      const rawDoneEvent = markRaw(event)
      const updatedRecord = upsertJob(rawDoneEvent.data)
      updatedRecord.doneReceived = true
      updatedRecord.lastSeq = entry.lastSeq
      updatedRecord.streamError = null
      updatedRecord.connectionState = 'closed'
      updatedRecord.events = markRaw([...updatedRecord.events, rawDoneEvent])
      closeConnection(jobId, entry, 'closed')
      notifyEvent(jobId, entry, rawDoneEvent)
      return
    }

    if (event.seq > 0 && event.seq <= entry.lastSeq) {
      return
    }
    if (event.seq > entry.lastSeq) {
      entry.lastSeq = event.seq
    }

    const rawEvent = markRaw(event)
    if (record) {
      if (record.connectionState !== 'open') {
        record.connectionState = 'open'
      }
      applyStreamEventToRecord(record, rawEvent)
    } else {
      entry.pendingEvents.push(rawEvent)
    }

    notifyEvent(jobId, entry, rawEvent)
  }

  const scheduleReconnect = (jobId: number, entry: SubscriptionEntry) => {
    if (entry.refCount <= 0 || entry.doneReceived || entry.reconnectTimer !== null) return
    const generation = entry.generation
    const delay = Math.min(
      BASE_RECONNECT_DELAY_MS * 2 ** entry.reconnectAttempt,
      MAX_RECONNECT_DELAY_MS,
    )
    entry.reconnectAttempt += 1

    const record = records.value[jobId]
    if (record) record.connectionState = 'reconnecting'

    const attemptReconnect = async () => {
      clearReconnectHooks(entry)
      if (entry.refCount <= 0 || entry.doneReceived || entry.generation !== generation) return
      try {
        const latest = await getJob(jobId)
        if (entry.refCount <= 0 || entry.doneReceived || entry.generation !== generation) return
        upsertJob(latest)
        const current = records.value[jobId]
        if (current) current.streamError = null
        // 即使 latest 已终态，仍按 lastSeq 打开一次事件流以补发断线期间遗漏的增量事件与 done。
        openConnection(jobId, entry)
      } catch (error) {
        if (entry.refCount <= 0 || entry.doneReceived || entry.generation !== generation) return
        const apiError = toApiError(error, 'Background job stream reconnect failed')
        if (apiError.status === 404) {
          closeConnection(jobId, entry, 'closed')
          notifyError(jobId, entry, apiError)
          return
        }
        if (records.value[jobId]) {
          records.value[jobId]!.streamError = apiError
        }
        scheduleReconnect(jobId, entry)
      }
    }

    if (typeof window !== 'undefined') {
      entry.onlineHandler = () => {
        entry.reconnectAttempt = 0
        void attemptReconnect()
      }
      window.addEventListener('online', entry.onlineHandler, { once: true })
    }
    entry.reconnectTimer = setTimeout(() => {
      void attemptReconnect()
    }, delay)
  }

  function pumpPendingStreams() {
    while (activeStreamIds.size < MAX_CONCURRENT_STREAMS && pendingStreamQueue.length > 0) {
      let pickIndex = pendingStreamQueue.findIndex(
        (id) => records.value[id]?.job.status === 'running',
      )
      if (pickIndex === -1) pickIndex = 0
      const [nextJobId] = pendingStreamQueue.splice(pickIndex, 1)
      if (nextJobId === undefined) continue
      const nextEntry = subscriptions.get(nextJobId)
      if (!nextEntry || nextEntry.refCount <= 0 || nextEntry.doneReceived || nextEntry.source !== null) {
        continue
      }
      openConnection(nextJobId, nextEntry)
    }
  }

  const openConnection = (jobId: number, entry: SubscriptionEntry) => {
    if (entry.refCount <= 0 || entry.doneReceived || entry.source !== null) return
    if (typeof EventSource === 'undefined') {
      notifyError(jobId, entry, new ApiError('EventSource is not available'))
      return
    }
    if (!activeStreamIds.has(jobId) && activeStreamIds.size >= MAX_CONCURRENT_STREAMS) {
      enqueuePendingStream(jobId)
      return
    }
    dequeuePendingStream(jobId)
    activeStreamIds.add(jobId)
    clearReconnectHooks(entry)
    const generation = ++entry.generation
    const record = records.value[jobId]
    if (record) {
      record.connectionState = entry.reconnectAttempt > 0 ? 'reconnecting' : 'connecting'
    }

    const source = new EventSource(jobEventsUrl(jobId, entry.lastSeq))
    entry.source = source

    const isCurrent = () =>
      entry.source === source && entry.generation === generation && entry.refCount > 0

    const dispatchTyped = (
      type: JobStreamEvent['type'],
      rawEvent: MessageEvent<unknown>,
    ) => {
      if (!isCurrent()) return
      if (typeof rawEvent.data !== 'string' || !rawEvent.data.length) return
      let parsed: unknown
      try {
        parsed = JSON.parse(rawEvent.data)
      } catch (error) {
        notifyError(jobId, entry, toApiError(error, 'Invalid job event payload'))
        return
      }
      const seq = parseSeq(rawEvent.lastEventId)
      if (type === 'status') {
        handleParsedEvent(jobId, entry, { type: 'status', seq, data: parsed as JobStatusEventData })
      } else if (type === 'progress') {
        handleParsedEvent(jobId, entry, { type: 'progress', seq, data: parsed as JobProgressEventData })
      } else if (type === 'error') {
        handleParsedEvent(jobId, entry, { type: 'error', seq, data: parsed as JobErrorEventData })
      } else {
        handleParsedEvent(jobId, entry, { type: 'done', seq, data: parsed as BackgroundJob })
      }
    }

    source.onopen = () => {
      if (!isCurrent()) return
      entry.reconnectAttempt = 0
      const current = records.value[jobId]
      if (current) {
        current.connectionState = 'open'
        current.streamError = null
      }
    }

    source.addEventListener('status', (raw) => dispatchTyped('status', raw as MessageEvent<unknown>))
    source.addEventListener('progress', (raw) =>
      dispatchTyped('progress', raw as MessageEvent<unknown>),
    )
    source.addEventListener('done', (raw) => dispatchTyped('done', raw as MessageEvent<unknown>))

    // EventSource 的 'error' 同时承载服务端业务 error 事件（含 data）与传输层断连（无 data）。
    source.addEventListener('error', (raw) => {
      if (!isCurrent()) return
      const messageEvent = raw as MessageEvent<unknown>
      if (typeof messageEvent.data === 'string' && messageEvent.data.length > 0) {
        dispatchTyped('error', messageEvent)
        return
      }
      if (entry.doneReceived) return
      const current = records.value[jobId]
      if (source.readyState === EventSource.CLOSED) {
        source.close()
        entry.source = null
        activeStreamIds.delete(jobId)
        pumpPendingStreams()
        scheduleReconnect(jobId, entry)
      } else if (current) {
        // CONNECTING 状态下浏览器原生 EventSource 会自动携带 Last-Event-ID 发起重连。
        current.connectionState = 'reconnecting'
      }
    })
  }

  const subscribe = (jobId: number, options: SubscribeJobOptions = {}): (() => void) => {
    const entry = getOrCreateSubscription(jobId)
    entry.refCount += 1
    if (options.onEvent) entry.listeners.add(options.onEvent)
    if (options.onError) entry.errorListeners.add(options.onError)

    const existing = records.value[jobId]
    const hasStreamDone = existing?.events.some((event) => event.type === 'done') ?? false
    if (options.replayTerminalStream && entry.doneReceived && !hasStreamDone) {
      entry.doneReceived = false
      if (existing) {
        existing.doneReceived = false
      }
    }
    if (options.replay && options.onEvent && existing && existing.events.length > 0) {
      for (const buffered of existing.events) {
        options.onEvent(buffered, existing.job)
      }
    }

    if (!existing) {
      void refreshJob(jobId).catch(() => undefined)
    }
    if (!entry.doneReceived) {
      openConnection(jobId, entry)
    }

    let released = false
    return () => {
      if (released) return
      released = true
      if (options.onEvent) entry.listeners.delete(options.onEvent)
      if (options.onError) entry.errorListeners.delete(options.onError)
      entry.refCount = Math.max(0, entry.refCount - 1)
      if (entry.refCount === 0) {
        closeConnection(jobId, entry, 'idle')
      }
    }
  }

  const suspend = async (jobId: number): Promise<BackgroundJob> => {
    const updated = await suspendJob(jobId)
    upsertJob(updated)
    return updated
  }

  const suspendTarget = async (
    targetType: JobTargetType,
    targetId: number,
    kind?: JobKind | readonly JobKind[],
  ): Promise<BackgroundJob> => {
    let job = getActiveJobForTarget(targetType, targetId, kind)
    if (!job) {
      const fetched = await fetchTargetJobs(targetType, targetId, {
        activeOnly: true,
        limit: 5,
        kind,
      })
      job = fetched[0] ?? null
    }
    if (!job) {
      throw new ApiError('No active background job for target', {
        code: 'job.state_invalid',
        status: 409,
      })
    }
    return suspend(job.id)
  }

  const disposeAll = () => {
    for (const [jobId, entry] of subscriptions.entries()) {
      entry.refCount = 0
      entry.listeners.clear()
      entry.errorListeners.clear()
      closeConnection(jobId, entry, 'closed')
    }
    subscriptions.clear()
  }

  return {
    records,
    activeJobs,
    upsertJob,
    upsertJobs,
    getJobRecord,
    getActiveJobForTarget,
    getLatestJobForTarget,
    listJobsForProject,
    refreshJob,
    fetchActiveJobs,
    fetchTargetJobs,
    subscribe,
    suspend,
    suspendTarget,
    disposeAll,
  }
})
