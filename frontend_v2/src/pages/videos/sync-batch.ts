import { apiJson } from '@/api/client'

export interface BatchRow {
  key: string
  ok: boolean
  message?: string
  media?: { task_id?: number; status?: string }
}

export function settleBatch(
  started: string[],
  rows: BatchRow[] | undefined,
  tasks: {
    hasTask: (key: string) => boolean
    claim: (key: string, id: number) => void
    finish: (key: string, ok: boolean, note: string, refresh: boolean) => void
  }
): string[] {
  const results = new Map<string, BatchRow | null>()
  for (const row of Array.isArray(rows) ? rows : []) {
    if (typeof row?.key === 'string') results.set(row.key, results.has(row.key) ? null : row)
  }
  const failed = []
  for (const key of started) {
    if (tasks.hasTask(key)) continue
    const row = results.get(key)
    const id = row?.media?.task_id
    if (id && Number.isSafeInteger(id) && id > 0) tasks.claim(key, id)
    else {
      const ok = row?.ok === true && id == null
      if (!ok) failed.push(key)
      const note =
        ok && row?.media?.status === 'skip'
          ? '已是最新，无需补齐'
          : row?.message || (ok ? '同步完成' : '同步未完成，请重试')
      tasks.finish(key, ok, note, false)
    }
  }
  return failed
}

type Rewrite = { status: string; result?: string; error?: string }
export async function waitRewrite(
  id: number,
  signal: AbortSignal,
  read: (path: string, init: RequestInit) => Promise<Rewrite> = apiJson,
  delay = 2000
): Promise<number> {
  for (;;) {
    signal.throwIfAborted()
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => {
        signal.removeEventListener('abort', cancel)
        resolve()
      }, delay)
      function cancel() {
        clearTimeout(timer)
        reject(signal.reason)
      }
      signal.addEventListener('abort', cancel, { once: true })
    })
    const t = await read('/api/tasks/' + id, { signal })
    signal.throwIfAborted()
    if (t.status === 'done') return Number(JSON.parse(t.result || '{}').draft_id || 0)
    if (t.status !== 'running' && t.status !== 'pending') throw new Error(t.error || '洗稿失败')
  }
}
