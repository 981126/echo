// R-202：全局「进行中」事实源的客户端镜像。
// 三段式刷新：① 挂载/周期回扫 GET /api/tasks?status=pending,running（+ 平台同步 jobs）
// ② SSE task.update / sync.job 实时增量 ③ 有进行中项时 10s 轮询兜底（SSE 断线不重放事件）。
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode
} from 'react'
import { apiJson } from '@/api/client'
import { subscribeEvents } from '@/api/sse'
import type { SyncJobEvent, TaskUpdateEvent } from '@/api/types'

export interface ActiveItem {
  key: string // `task:12` | `sync:3`
  source: 'task' | 'sync'
  id: number
  kind: string
  label: string
  status: string
  progress: number
  note: string
  target: string
  payload: Record<string, unknown>
}

interface TaskRow {
  id: number
  kind: string
  status: string
  progress?: number
  note?: string
  label?: string
  target?: string
  payload?: unknown
}

interface SyncJob {
  id: number
  creator_id?: number | null
  status: string
  progress_done?: number
  progress_total?: number
  progress_note?: string
  message?: string
  scope?: string
}

const ACTIVE = new Set(['pending', 'running'])

function parsePayload(p: unknown): Record<string, unknown> {
  if (!p) return {}
  if (typeof p === 'string') {
    try {
      return JSON.parse(p) as Record<string, unknown>
    } catch {
      return {}
    }
  }
  return (p as Record<string, unknown>) || {}
}

export function taskRowToActiveItem(r: TaskRow): ActiveItem {
  return {
    key: `task:${r.id}`,
    source: 'task',
    id: r.id,
    kind: r.kind,
    label: r.label || r.kind,
    status: r.status,
    progress: Math.max(0, Math.min(100, Number(r.progress) || 0)),
    note: r.note || '',
    target: r.target || '',
    payload: parsePayload(r.payload)
  }
}

export function syncJobToActiveItem(j: SyncJob): ActiveItem {
  const total = Number(j.progress_total) || 0
  const done = Number(j.progress_done) || 0
  const pct = total > 0 ? Math.round((done / total) * 100) : done > 0 ? 40 : 5
  return {
    key: `sync:${j.id}`,
    source: 'sync',
    id: j.id,
    kind: 'platform_sync',
    label: '平台数据同步',
    status: j.status,
    progress: Math.max(0, Math.min(ACTIVE.has(j.status) ? 99 : 100, pct)),
    note: j.progress_note || j.message || '同步中…',
    target: '/creators',
    payload: { creator_id: j.creator_id ?? undefined, scope: j.scope }
  }
}

interface ActiveWorkCtx {
  stale: boolean
  rescan: () => Promise<void>
  items: ActiveItem[]
  tasks: ActiveItem[]
  has: (pred: (t: ActiveItem) => boolean) => boolean
  find: (pred: (t: ActiveItem) => boolean) => ActiveItem | undefined
}

const fallback: ActiveWorkCtx = { stale: false, rescan: async () => {}, items: [], tasks: [], has: () => false, find: () => undefined }
const Ctx = createContext<ActiveWorkCtx>(fallback)

export function ActiveWorkProvider({ children, page, owner }: { children: ReactNode; page?: string; owner?: number }) {
  const [map, setMap] = useState<Record<string, ActiveItem>>({})
  const [stale, setStale] = useState(false)
  const [disconnected, setDisconnected] = useState(false)
  const current = useRef<Record<string, ActiveItem>>({})
  const inflight = useRef<Set<string> | null>(null)
  const terminal = useRef(new Set<string>())
  const identity = useRef(owner)

  const commit = useCallback((next: Record<string, ActiveItem>) => {
    // 空快照没有变化，避免重连和路由回扫让所有任务订阅页面重绘。
    if (!Object.keys(next).length && !Object.keys(current.current).length) return
    current.current = next
    setMap(next)
  }, [])

  const rescan = useCallback(async () => {
    if (inflight.current) return
    const changed = new Set<string>()
    inflight.current = changed
    const [tasks, jobs] = await Promise.allSettled([
      apiJson<TaskRow[]>('/api/tasks?status=pending,running&limit=200'),
      apiJson<{ items: SyncJob[] }>('/api/platform/jobs?status=running&limit=50')
    ])
    if (inflight.current !== changed) return
    let failed = false
    const snapshots = new Map<string, ActiveItem | null>()
    const check: Promise<void>[] = []
    function merge(source: ActiveItem['source'], rows: ActiveItem[] | undefined, limit: number) {
      if (!rows) {
        failed = true
        return
      }
      for (const item of rows) snapshots.set(item.key, item)
      for (const item of Object.values(current.current)) {
        if (item.source !== source || snapshots.has(item.key) || changed.has(item.key)) continue
        if (rows.length < limit) snapshots.set(item.key, null)
        else {
          // 满页时缺席不代表完成，单独核对被挤出当前页的已知任务。
          const details = source === 'task'
            ? apiJson<TaskRow>('/api/tasks/' + item.id).then(taskRowToActiveItem)
            : apiJson<{ items: SyncJob[] }>('/api/platform/jobs?job_id=' + item.id)
                .then(r => r.items.find(j => j.id === item.id)).then(j => j && syncJobToActiveItem(j))
          check.push(details.then(row => {
            if (row && row.key === item.key) snapshots.set(item.key, row)
            else failed = true
          }).catch(() => { failed = true }))
        }
      }
    }
    const taskRows = tasks.status === 'fulfilled' ? tasks.value : null
    const jobRows = jobs.status === 'fulfilled' ? jobs.value?.items : null
    merge('task', Array.isArray(taskRows) ? taskRows.map(taskRowToActiveItem) : undefined, 200)
    merge('sync', Array.isArray(jobRows) ? jobRows.map(syncJobToActiveItem) : undefined, 50)
    await Promise.all(check)
    if (inflight.current !== changed) return
    const next = { ...current.current }
    for (const [key, item] of snapshots) {
      if (changed.has(key) || terminal.current.has(key)) continue
      if (!item || !ACTIVE.has(item.status)) delete next[key]
      else next[key] = { ...item, progress: Math.max(item.progress, next[key]?.progress ?? 0) }
    }
    inflight.current = null
    commit(next)
    setStale(failed)
  }, [commit])

  useEffect(() => {
    const off = subscribeEvents(ev => {
      if (ev.type === 'connection') {
        const online = !!ev.data.connected
        setDisconnected(!online)
        if (online) void rescan()
        return
      }
      if (ev.type !== 'task.update' && ev.type !== 'sync.job') return
      const data = ev.data as TaskUpdateEvent & TaskRow & SyncJobEvent
      if (!data?.id) return
      const key = (ev.type === 'task.update' ? 'task:' : 'sync:') + data.id
      if (terminal.current.has(key)) return
      inflight.current?.add(key)
      const next = { ...current.current }
      const old = next[key]
      if (ACTIVE.has(data.status)) {
        const item = ev.type === 'task.update' ? taskRowToActiveItem({ ...old, ...data }) : syncJobToActiveItem(data)
        next[key] = { ...item, progress: Math.max(old?.progress ?? 0, item.progress) }
      } else {
        terminal.current.add(key)
        delete next[key]
      }
      commit(next)
    })
    const visible = () => { if (!document.hidden) void rescan() }
    document.addEventListener('visibilitychange', visible)
    return () => {
      off()
      inflight.current = null
      document.removeEventListener('visibilitychange', visible)
    }
  }, [commit, rescan])

  useEffect(() => {
    const previous = identity.current
    identity.current = owner
    // 首次解析出当前身份不需要第二次全量回扫，真正切换后才隔离旧快照。
    if (previous === undefined || owner === previous) return
    inflight.current = null
    terminal.current.clear()
    commit({})
    void rescan()
  }, [owner, commit, rescan])
  useEffect(() => { void rescan() }, [page, rescan])

  const poll = stale || disconnected || Object.keys(map).length > 0
  useEffect(() => {
    if (!poll) return
    const timer = setInterval(() => void rescan(), 10_000)
    return () => clearInterval(timer)
  }, [poll, rescan])

  const value = useMemo<ActiveWorkCtx>(() => {
    const items = Object.values(map).sort(
      (a, b) => Number(a.source === 'sync') - Number(b.source === 'sync') || a.id - b.id
    )
    const tasks = items.filter((i) => i.source === 'task')
    return {
      items,
      stale,
      tasks,
      rescan,
      has: (pred) => items.some(pred),
      find: (pred) => items.find(pred)
    }
  }, [map, rescan, stale])

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export function useActiveWork(): ActiveWorkCtx {
  return useContext(Ctx)
}

/** 取某个/某类 kind 的进行中任务（可再传 payload 匹配，如 draft_id）。 */
export function useActiveTask(
  kinds: string | string[],
  match?: (t: ActiveItem) => boolean
): ActiveItem | undefined {
  const { tasks } = useActiveWork()
  const wantKey = (Array.isArray(kinds) ? kinds : [kinds]).join('|')
  return useMemo(() => {
    const want = wantKey.split('|')
    return tasks.find((t) => want.includes(t.kind) && (!match || match(t)))
  }, [tasks, wantKey, match])
}
