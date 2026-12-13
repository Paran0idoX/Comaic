import type { JobStreamEvent } from '@/api/jobs'

/** 纯函数事件归约器：给定当前状态与一条 Job SSE 事件，返回新的不可变状态快照。 */
export type JobReducer<State> = (state: State, event: JobStreamEvent) => State

/** 将按 seq 排序的事件序列归约到初始状态，用于断线重连和页面刷新后的确定性重放。 */
export const reduceJobEvents = <State>(
  initialState: State,
  events: readonly JobStreamEvent[],
  reducer: JobReducer<State>,
): State => events.reduce(reducer, initialState)
