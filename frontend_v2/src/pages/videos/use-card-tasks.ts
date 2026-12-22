import { useCallback, useEffect, useRef, useState } from 'react'
import { apiJson } from '@/api/client'
import { subscribeEvents } from '@/api/sse'
import type { TaskUpdateEvent } from '@/api/types'
import { isDeleted, type CardItem } from './types'
import {
  mediaFeedback,
  readMediaTask,
  rememberTask,
  savedTask,
  submitMedia,
  type MediaItem,
  type TaskRef,
  type TaskRow
} from './media-sync'
export type { TaskRow } from './media-sync'

export interface CardTaskState {
  progress: number
  note: string
  taskId?: number
  local?: boolean
  failed?: boolean
  check?: boolean
  retryVideo?: boolean
  retryCover?: boolean
}

// 任务 payload → 卡片 key（视频/合并作品/平台帖三路认领）
export function cardKeyForPayload(payload: unknown, cards: CardItem[]): string {
  let pl: Record<string, unknown> = {}
  try {
    pl = typeof payload === 'string' ? JSON.parse(payload) : (payload as Record<string, unknown>) || {}
  } catch {
    return ''
  }
  for (const c of cards) {
    if (isDeleted(c) || (pl.creator_id && c.creator_id && pl.creator_id !== c.creator_id)) continue
    if (pl.video_id != null && (c.kind === 'local' ? c.id : c.local_video_id) === Number(pl.video_id)) return c.key
    if (pl.work_id != null && c.kind === 'cloud' && c.type === 'work' && c.id === Number(pl.work_id)) return c.key
    if (pl.post_id != null && c.kind === 'cloud' && c.cloudPosts.some((x) => Number(x.id) === Number(pl.post_id)))
      return c.key
  }
  return ''
}

// R-220：未认领池重映射——任务恢复时卡片可能还没加载（/api/tasks 比 /api/library 先回），
// 入池暂存，等卡片每次变化（首帧到位/翻页加载）再按当前列表重新匹配，命中即认领。
// 纯函数：已被认领（claimedIds）/已终态 → 出池丢弃；命中但卡片已被其它任务接管（claimedKeys）→ 留池待重试。
export function claimPool(
  pool: Map<number, TaskRow>,
  cards: CardItem[],
  claimedIds: Set<number>,
  claimedKeys: Set<string>
): { claims: { key: string; task: TaskRow }[]; pool: Map<number, TaskRow> } {
  const next = new Map(pool)
  const occupied = new Set(claimedKeys)
  const claims: { key: string; task: TaskRow }[] = []
  for (const [id, t] of pool) {
    if (claimedIds.has(id) || t.status === 'done' || t.status === 'failed') {
      next.delete(id)
      continue
    }
    const key = cardKeyForPayload(t.payload, cards)
    if (!key || occupied.has(key)) continue
    occupied.add(key)
    next.delete(id)
    claims.push({ key, task: t })
  }
  return { claims, pool: next }
}

// 卡片同步进度：点击即时本地过渡 → 服务端任务接管（SSE 为主、5s 轮询兜底）
export function useCardTasks(cards: CardItem[], onSettled?: () => void, owner = 0) {
  const prefix = 'echo:library:task:' + owner + ':'
  const results = useRef(new Map<number, MediaItem[]>())
  const terminal = useRef(new Set<number>())
  const recordedVideo = useRef(new Set<number>())
  const [tasks, setTasks] = useState<Record<string, CardTaskState>>({})
  const active = useRef(false)
  const claimed = useRef(new Map<string, TaskRef>())
  const tasksRef = useRef(tasks)
  tasksRef.current = tasks
  const cardsRef = useRef(cards)
  cardsRef.current = cards
  const timersRef = useRef<Record<string, ReturnType<typeof setInterval>>>({})
  const rampsRef = useRef(new Set<string>())
  const rampTimer = useRef<ReturnType<typeof setInterval> | null>(null)
  const onSettledRef = useRef(onSettled)
  onSettledRef.current = onSettled
  // R-220：未认领池——恢复扫描/SSE 收到但卡片还没加载的任务（taskId → TaskRow）
  const poolRef = useRef<Map<number, TaskRow>>(new Map())

  const stopRamp = useCallback((key: string) => {
    rampsRef.current.delete(key)
    if (!rampsRef.current.size && rampTimer.current) {
      clearInterval(rampTimer.current)
      rampTimer.current = null
    }
  }, [])

  const clearKey = useCallback(
    (key: string) => {
      stopRamp(key)
      const t = timersRef.current[key]
      if (t) clearInterval(t)
      delete timersRef.current[key]
      claimed.current.delete(key)
      setTimeout(() => {
        if (!active.current) return
        setTasks((prev) => {
          if (prev[key]?.progress !== 100 || prev[key].failed || prev[key].check || claimed.current.has(key))
            return prev
          const next = { ...prev }
          delete next[key]
          return next
        })
      }, 1200)
    },
    [stopRamp]
  )

  const applyTask = useCallback(
    (key: string, t: TaskRow): boolean => {
      if (t.id && terminal.current.has(t.id)) return true
      if (t.status === 'running' || t.status === 'pending') {
        if (t.result && !recordedVideo.current.has(t.id)) {
          try {
            const result = JSON.parse(t.result)
            if (result.video_id || ['downloaded', 'reused'].includes(result.download?.state)) {
              recordedVideo.current.add(t.id)
              onSettledRef.current?.()
            }
          } catch {
            /* 旧任务可能没有结构化结果 */
          }
        }
        claimed.current.set(key, t.id)
        stopRamp(key) // 服务端任务接管后停掉本地过渡
        setTasks((prev) => ({
          ...prev,
          [key]: {
            progress: Math.max(
              prev[key]?.taskId === t.id || prev[key]?.local ? prev[key].progress : 2,
              Math.min(99, Number(t.progress) || 2)
            ),
            note: t.note || prev[key]?.note || '同步中…',
            taskId: t.id
          }
        }))
        return false
      }
      const feedback = mediaFeedback(t, results.current.get(t.id))
      setTasks((prev) => ({ ...prev, [key]: { progress: 100, ...feedback, taskId: t.id } }))
      if (feedback.check) return false
      results.current.delete(t.id)
      if (t.id) terminal.current.add(t.id)
      rememberTask(prefix + key)
      clearKey(key)
      onSettledRef.current?.()
      return true
    },
    [clearKey, stopRamp, prefix]
  )

  const readTask = useCallback(
    async (key: string, taskId: TaskRef) => {
      try {
        const t = await readMediaTask(taskId, key)
        if (!active.current || claimed.current.get(key) !== taskId) return
        if (typeof taskId === 'number' && t.id !== taskId) return
        if (typeof taskId === 'string' && t.id) {
          claimed.current.set(key, t.id)
          rememberTask(prefix + key, t.id)
        }
        applyTask(key, t)
      } catch {
        if (!active.current || claimed.current.get(key) !== taskId) return
        setTasks((prev) => ({ ...prev, [key]: { ...prev[key], note: '正在核对…', check: true } }))
      }
    },
    [applyTask, prefix]
  )

  const pollTask = useCallback(
    (key: string, taskId: TaskRef) => {
      if (!active.current) return
      rememberTask(prefix + key, taskId)
      if (timersRef.current[key]) clearInterval(timersRef.current[key])
      timersRef.current[key] = setInterval(() => {
        const current = claimed.current.get(key)
        if (current) void readTask(key, current)
      }, 5000)
    },
    [prefix, readTask]
  )

  // 一批卡片共用一个过渡计时器，每帧只更新一次状态。
  const begin = useCallback(
    (keys: string | string[], note = '数据/评论同步中…') => {
      const started = Array.isArray(keys) ? keys : [keys]
      for (const key of started) rampsRef.current.add(key)
      setTasks((prev) => {
        const next = { ...prev }
        for (const key of started) next[key] = { progress: 5, note, local: true }
        return next
      })
      if (rampTimer.current) return
      rampTimer.current = setInterval(() => {
        const pending = [...rampsRef.current].filter((key) => {
          if ((tasksRef.current[key]?.progress ?? 0) < 60) return true
          stopRamp(key)
          return false
        })
        if (!pending.length) return
        setTasks((prev) => {
          const next = { ...prev }
          for (const key of pending) {
            const cur = prev[key]
            if (cur?.local)
              next[key] = { ...cur, progress: Math.min(60, cur.progress + Math.max(0.5, (60 - cur.progress) * 0.04)) }
          }
          return next
        })
      }, 200)
    },
    [stopRamp]
  )

  // 服务端任务接管（同步接口返回的 media.task_id 直接传入）
  const claim = useCallback(
    (key: string, taskId: TaskRef, items?: MediaItem[]) => {
      if (items?.length && typeof taskId === 'number') results.current.set(taskId, items)
      if (!active.current) {
        rememberTask(prefix + key, taskId)
        return
      }
      if (typeof taskId === 'number') terminal.current.delete(taskId)
      claimed.current.set(key, taskId)
      stopRamp(key)
      setTasks((prev) => ({
        ...prev,
        [key]: {
          progress: Math.max(prev[key]?.progress === 100 ? 0 : prev[key]?.progress || 0, 5),
          note: typeof taskId === 'number' ? '排队中…' : '正在核对…',
          taskId: typeof taskId === 'number' ? taskId : undefined
        }
      }))
      pollTask(key, taskId)
      void readTask(key, taskId)
    },
    [pollTask, readTask, stopRamp, prefix]
  )

  // 无需补齐（skip）或同步请求结束：完成并清除
  const finish = useCallback(
    (key: string, ok = true, note?: string, refresh = true) => {
      if (!active.current || claimed.current.has(key)) return
      const pending = savedTask(prefix + key)
      if (typeof pending === 'string') {
        claim(key, pending)
        return
      }
      stopRamp(key)
      setTasks((prev) => ({
        ...prev,
        [key]: { progress: 100, failed: !ok, note: note ?? (ok ? '同步完成' : '同步失败') }
      }))
      clearKey(key)
      if (refresh) onSettledRef.current?.()
    },
    [claim, clearKey, prefix, stopRamp]
  )

  // R-220：任务统一入口——能匹配到卡片立即接管（挂遮罩+轮询），匹配不到且非终态则入池等卡片到位
  const ingestTask = useCallback(
    (t: TaskRow) => {
      if (terminal.current.has(t.id)) return
      if (Object.values(tasksRef.current).some((v) => v.taskId === t.id)) {
        poolRef.current.delete(t.id)
        return
      }
      if (t.status === 'done' || t.status === 'failed') {
        poolRef.current.delete(t.id)
        return
      }
      const key = cardKeyForPayload(t.payload, cardsRef.current)
      if (!key) {
        poolRef.current.set(t.id, t)
        return
      }
      const id = claimed.current.get(key)
      if (id && id !== t.id) {
        poolRef.current.set(t.id, t) // 该卡片已被其它服务端任务接管，留池待重试
        return
      }
      poolRef.current.delete(t.id)
      applyTask(key, t)
      pollTask(key, t.id)
    },
    [applyTask, pollTask]
  )

  // SSE 事件驱动
  useEffect(() => {
    const off = subscribeEvents((ev) => {
      if (ev.type !== 'task.update') return
      const t = ev.data as TaskUpdateEvent & { kind?: string }
      if (t.kind && t.kind !== 'platform_media' && t.kind !== 'card_sync') return
      if (!t?.id || terminal.current.has(t.id)) return
      const key: string | undefined = Object.entries(tasksRef.current).find(([, v]) => v.taskId === t.id)?.[0]
      if (!key) {
        if (t.status === 'done' || t.status === 'failed') {
          poolRef.current.delete(t.id)
          return
        }
        ingestTask(t as TaskRow) // 命中即接管；卡片未加载则入池（R-220）
        return
      }
      if (claimed.current.get(key) !== t.id) return
      if (t.status === 'running' || t.status === 'pending') applyTask(key, t as TaskRow)
      else void readTask(key, t.id)
    })
    return off
  }, [applyTask, ingestTask, readTask])

  // 挂载时扫描进行中的媒体/卡片任务（切页回来恢复动画）；含 pending 窗口（R-220）
  const refreshActive = useCallback(async () => {
    try {
      const list = await apiJson<TaskRow[]>('/api/tasks?status=pending,running&kind=platform_media,card_sync&limit=200')
      if (active.current && Array.isArray(list)) for (const t of list) ingestTask(t)
    } catch {
      /* 静默 */
    }
  }, [ingestTask])

  useEffect(() => {
    active.current = true
    poolRef.current.clear()
    setTasks({})
    void refreshActive()
    const tracked = claimed.current
    const timers = timersRef.current
    const ramps = rampsRef.current
    return () => {
      active.current = false
      Object.values(timers).forEach(clearInterval)
      tracked.clear()
      ramps.clear()
      if (rampTimer.current) clearInterval(rampTimer.current)
      rampTimer.current = null
    }
  }, [refreshActive])

  // R-220：卡片数据每次变化（首帧到位/翻页加载）都重试未认领池——修复与 /api/library 的竞速
  useEffect(() => {
    for (const c of cards) {
      if (isDeleted(c) || claimed.current.has(c.key) || rampsRef.current.has(c.key)) continue
      const id = savedTask(prefix + c.key)
      if (id && (typeof id === 'string' || !terminal.current.has(id))) claim(c.key, id)
    }
    if (!poolRef.current.size) return
    const entries = Object.entries(tasksRef.current)
    const claimedIds = new Set(entries.map(([, v]) => v.taskId).filter((x): x is number => typeof x === 'number'))
    const claimedKeys = new Set(claimed.current.keys())
    const { claims, pool } = claimPool(poolRef.current, cards, claimedIds, claimedKeys)
    poolRef.current = pool
    for (const { key, task } of claims) {
      applyTask(key, task)
      pollTask(key, task.id)
    }
  }, [cards, applyTask, pollTask, prefix, claim])

  const hasTask = useCallback((key: string) => claimed.current.has(key), [])

  const checkTask = useCallback(
    (key: string) => {
      const id = claimed.current.get(key)
      if (id) void readTask(key, id)
      else onSettledRef.current?.()
    },
    [readTask]
  )

  const submit = useCallback(
    <T>(keys: string[], send: (headers: HeadersInit) => Promise<T>) =>
      submitMedia(
        keys.map((key) => prefix + key),
        send
      ),
    [prefix]
  )

  return { tasks, begin, claim, finish, refreshActive, hasTask, checkTask, submit }
}
