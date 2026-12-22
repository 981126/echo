import { useEffect, useRef, useState } from 'react'
import { subscribeEvents } from '@/api/sse'
import {
  mediaFeedback,
  readMediaTask,
  rememberTask,
  savedTask,
  submitMedia,
  type Submission,
  type TaskRef,
  type MediaItem
} from './media-sync'

// 抽屉和博主明细按原任务编号核对补齐结果。只允许当前条目的最新查询更新界面。
export function useMediaTask(key: string, onSettled: () => void) {
  const [tracking, setTracking] = useState<{ key: string; ref: TaskRef }>(() => ({
    key,
    ref: key ? savedTask(key) : 0
  }))
  const ref = tracking.key === key ? tracking.ref : 0
  const [sending, setSending] = useState(false)
  const [message, setMessage] = useState('')
  const [issue, setIssue] = useState(false)
  const current = useRef(key)
  current.current = key
  const settled = useRef(onSettled)
  settled.current = onSettled
  const original = useRef<MediaItem[]>([])
  const check = useRef<() => void>(() => {})

  useEffect(() => {
    original.current = []
    setTracking((prev) => (prev.key === key ? prev : { key, ref: key ? savedTask(key) : 0 }))
    setSending(false)
    setMessage('')
    setIssue(false)
  }, [key])

  useEffect(() => {
    if (!ref || !key) return
    let seq = 0
    let stopped = false
    async function read() {
      const token = ++seq
      try {
        const t = await readMediaTask(ref)
        if (stopped || token !== seq || (typeof ref === 'number' && t.id !== ref)) return
        if (t.status === 'running' || t.status === 'pending') {
          if (t.id !== ref) {
            rememberTask(key, t.id)
            setTracking({ key, ref: t.id })
          }
          setIssue(false)
          setMessage(t.note || '排队中…')
          return
        }
        const feedback = mediaFeedback(t, original.current)
        setMessage(feedback.note)
        setIssue(feedback.failed || feedback.check)
        if (feedback.check) return
        stopped = true
        rememberTask(key)
        setTracking({ key, ref: 0 })
        settled.current()
      } catch {
        if (stopped || token !== seq) return
        setIssue(true)
        setMessage('正在核对上次任务…')
      }
    }
    check.current = read
    void read()
    const timer = setInterval(read, 5000)
    const off = subscribeEvents((event) => {
      if (
        event.type === 'task.update' &&
        event.data.id === ref &&
        (event.data.status === 'done' || event.data.status === 'failed')
      )
        void read()
    })
    return () => {
      stopped = true
      clearInterval(timer)
      off()
    }
  }, [key, ref])

  async function run(
    send: (headers: HeadersInit) => Promise<Submission & { media_items?: MediaItem[] }>,
    prepare?: () => Promise<void>
  ) {
    if (ref || sending || !key) return
    setSending(true)
    setIssue(false)
    setMessage('提交中…')
    try {
      await prepare?.()
      const result = await submitMedia([key], send)
      if (result.task_id) rememberTask(key, result.task_id)
      if (current.current !== key) return
      original.current = result.media_items || []
      setTracking({ key, ref: result.task_id || 0 })
      if (result.task_id) setMessage('排队中…')
      else {
        const feedback = mediaFeedback({ id: 0, status: 'done' }, original.current)
        setIssue(feedback.failed || feedback.check)
        setMessage(
          [original.current.length && feedback.note, result.reason].filter(Boolean).join('；') || '本次未记录明细'
        )
        settled.current()
      }
    } catch (e) {
      if (current.current === key) {
        const pending = savedTask(key)
        setTracking({ key, ref: pending })
        setIssue(true)
        setMessage(pending ? '正在核对上次操作…' : (e as Error).message)
      }
    } finally {
      if (current.current === key) setSending(false)
    }
  }

  return { busy: sending || !!ref, message, issue, run, check: () => check.current() }
}
