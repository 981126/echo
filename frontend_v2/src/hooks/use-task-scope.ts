// R-202：任务号与对应结果一起恢复。刷新中继续保留上次成功结果。
import { useCallback, useEffect, useRef, useState } from 'react'
import { getTask, startTask, waitTaskResult } from '@/api/task'
import { toast } from '@/components/ui/toaster'

export interface TaskScope<T> {
  data: T | null
  taskId: number | null
  running: boolean
  error: string
  run: (url: string, body?: unknown) => Promise<T | null>
  clear: () => void
}

export function useTaskScope<T>(scope: string, ownerId?: number): TaskScope<T> {
  const key = 'echo.task.' + scope
  const previous = key + '.done'
  const [result, setResult] = useState<{ data: T; taskId: number } | null>(null)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState('')
  const revision = useRef(0)
  const invalidate = useCallback(() => {
    revision.current += 1
  }, [])

  const read = useCallback(
    async (taskId: number, version: number) => {
      const data = await waitTaskResult<T>(taskId)
      if (ownerId && (data as { owner_id?: number })?.owner_id !== ownerId) {
        if (revision.current === version) {
          if (Number(sessionStorage.getItem(key)) === taskId) sessionStorage.removeItem(key)
          if (Number(sessionStorage.getItem(previous)) === taskId) sessionStorage.removeItem(previous)
        }
        throw new Error('这批选题来源已失效，请重新生成')
      }
      if (revision.current === version) {
        setResult({ data, taskId })
        if (ownerId) sessionStorage.setItem(previous, String(taskId))
      }
      return data
    },
    [key, ownerId, previous]
  )

  const failed = useCallback(
    (e: unknown, version: number) => {
      if (revision.current !== version) return
      const message = e instanceof Error ? e.message : '任务失败，请重试'
      setError(message)
      toast.error(message)
      if (!ownerId) sessionStorage.removeItem(key)
    },
    [key, ownerId]
  )

  useEffect(() => {
    const version = ++revision.current
    const id = Number(sessionStorage.getItem(key))
    const last = ownerId && Number(sessionStorage.getItem(previous))
    setResult(null)
    setRunning(!!id)
    setError('')
    async function restore() {
      if (last && last !== id) await read(last, version).catch(() => undefined)
      if (id && revision.current === version) await read(id, version)
    }
    void restore()
      .catch((e) => failed(e, version))
      .finally(() => {
        if (revision.current === version) setRunning(false)
      })
    return invalidate
  }, [key, previous, ownerId, read, failed, invalidate])

  const run = useCallback(
    async (url: string, body?: unknown) => {
      const version = ++revision.current
      setRunning(true)
      setError('')
      try {
        let id = Number(sessionStorage.getItem(key))
        if (ownerId && id && id !== Number(sessionStorage.getItem(previous))) {
          const old = await getTask(id).catch(() => null)
          if (old && old.status !== 'failed') return await read(id, version)
        }
        id = await startTask(url, body)
        sessionStorage.setItem(key, String(id))
        return await read(id, version)
      } catch (e) {
        failed(e, version)
        return null
      } finally {
        if (revision.current === version) setRunning(false)
      }
    },
    [key, ownerId, previous, read, failed]
  )

  const clear = useCallback(() => {
    ++revision.current
    sessionStorage.removeItem(key)
    sessionStorage.removeItem(previous)
    setResult(null)
    setRunning(false)
    setError('')
  }, [key, previous])

  return { data: result?.data ?? null, taskId: result?.taskId ?? null, running, error, run, clear }
}
