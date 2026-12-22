import { apiJson } from '@/api/client'
import { randomUuid } from '@/lib/uuid'
import { platformName } from '@/lib/format'

export type MediaPart = 'video' | 'cover'
export type MediaTarget = { video_id: number } | { work_id: number } | { post_id: number }

export interface Stage {
  state: string
  reason_code?: string
  reason?: string
  retryable?: boolean
}

export interface MediaItem {
  post_id?: number | null
  account_id?: number | null
  task_id?: number | null
  platform?: string
  title?: string
  reason?: string
  data?: Stage
  comments?: Stage
  cover?: Stage
  download?: Stage
  transcript?: Stage
}

export interface MediaResult extends MediaItem {
  outcome?: string
  message?: string
  posts?: MediaItem[]
}

export interface Submission {
  status: string
  task_id?: number | null
  reason?: string
}

export interface SyncResponse {
  message?: string
  ok?: boolean
  media?: Submission
  media_items?: MediaItem[]
}

export interface TaskRow {
  id: number
  kind?: string
  status: string
  progress?: number
  note?: string
  error?: string
  payload?: unknown
  result?: string
}

export const outcomeText: Record<string, string> = {
  running: '进行中',
  pending_check: '待核对',
  partial: '部分完成',
  failed: '同步失败',
  empty: '暂无作品',
  complete: '同步完成'
}

const stageText: Record<string, string> = {
  pending: '排队中',
  running: '进行中',
  updated: '已更新',
  downloaded: '已下载',
  existing: '已有',
  reused: '已复用',
  done: '完成',
  skipped: '跳过',
  deferred: '暂缓',
  failed: '失败',
  pending_check: '待核对',
  not_requested: '未执行'
}

function describe(label: string, stage?: Stage): string {
  if (!stage) return ''
  return label + (stageText[stage.state] || '待核对') + (stage.reason ? '（' + stage.reason + '）' : '')
}

export function postStatus(item: MediaItem): string {
  return [
    describe('数据', item.data),
    describe('评论', item.comments),
    describe('封面', item.cover),
    describe('视频', item.download),
    describe('转写', item.transcript),
    item.reason
  ]
    .filter(Boolean)
    .join(' · ')
}

export function isIssue(item: MediaItem): boolean {
  return [item.data, item.comments, item.cover, item.download, item.transcript].some(
    (s) => s && ['failed', 'pending_check', 'deferred'].includes(s.state)
  )
}

export function mediaFeedback(task: TaskRow, initial: MediaItem[] = []) {
  let result: MediaResult = {}
  try {
    result = JSON.parse(task.result || '{}') || {}
  } catch {
    /* 旧任务可能没有结构化结果 */
  }
  const posts = [...initial]
  for (const post of Array.isArray(result.posts) ? result.posts : []) {
    const i = posts.findIndex((p) => p.post_id === post.post_id)
    if (i === -1) posts.push(post)
    else {
      const original = posts[i]
      posts[i] = { ...original, ...post }
      for (const part of ['data', 'comments'] as const) {
        if (original[part] && post[part]?.state === 'not_requested') posts[i][part] = original[part]
      }
    }
  }
  const covers = posts.filter((p) => p.cover && p.cover.state !== 'not_requested')
  const failedAll = result.download?.state === 'failed' && posts.some((p) => p.data?.state === 'updated')
  const summary = [failedAll && '数据已更新，视频下载全部失败', postStatus(result)].filter(Boolean).join(' · ')
  const details = posts.map((p) => {
    const stages = {
      ...p,
      download: result.download ? undefined : p.download,
      transcript: result.transcript ? undefined : p.transcript
    }
    return [platformName(p.platform), postStatus(stages)].filter(Boolean).join(' ')
  })
  const note = [summary, ...details, task.error].filter(Boolean).join('；')
  const check =
    result.outcome === 'pending_check' ||
    [result, ...posts].some((p) =>
      [p.download, p.transcript, p.data, p.comments, p.cover].some((s) => s?.state === 'pending_check')
    )
  const failed =
    task.status === 'failed' ||
    ['partial', 'failed'].includes(result.outcome || '') ||
    isIssue(result) ||
    posts.some(isIssue)
  return {
    note: note || result.message || (failed ? '同步失败' : outcomeText[result.outcome || ''] || '本次未记录明细'),
    failed,
    check,
    retryVideo: result.download?.state === 'not_requested' ? undefined : result.download?.retryable,
    retryCover: covers.length ? covers.some((p) => p.cover?.retryable) : undefined
  }
}

export function retryMedia(target: MediaTarget, part: MediaPart, headers: HeadersInit): Promise<Submission> {
  return apiJson('/api/platform/media/retry', { method: 'POST', headers, body: JSON.stringify({ ...target, part }) })
}

// POST 尚未返回时保留操作编号，得到任务编号后替换。断线或切页只读原回执，不重发写请求。
export type TaskRef = number | string

export function rememberTask(key: string, taskId?: TaskRef) {
  try {
    if (taskId) sessionStorage.setItem(key, String(taskId))
    else sessionStorage.removeItem(key)
  } catch {
    /* 受限环境仍可通过活动任务列表恢复 */
  }
}

export function savedTask(key: string): TaskRef {
  try {
    const value = sessionStorage.getItem(key) || ''
    return /^[a-f0-9-]{36}$/i.test(value) ? value : Number(value) || 0
  } catch {
    return 0
  }
}

export async function submitMedia<T>(keys: string[], send: (headers: HeadersInit) => Promise<T>): Promise<T> {
  const operation = randomUuid()
  keys.forEach((key) => rememberTask(key, operation))
  let clear = true
  try {
    return await send({ 'Idempotency-Key': operation })
  } catch (e) {
    const status = (e as { status?: number }).status
    clear = !!status && status < 500
    throw e
  } finally {
    if (clear)
      for (const key of keys) {
        if (savedTask(key) === operation) rememberTask(key)
      }
  }
}

interface MediaReceipt {
  state: string
  result_ref?: SyncResponse & { task_id?: number; items?: (SyncResponse & { key: string })[] }
}

export async function readMediaTask(ref: TaskRef, cardKey?: string): Promise<TaskRow> {
  if (typeof ref === 'number') return apiJson<TaskRow>('/api/tasks/' + ref)
  const receipt = await apiJson<MediaReceipt>('/api/operations/' + ref)
  const result = receipt.result_ref
  const row = result?.items?.find((item) => item.key === cardKey) || result
  const taskId = row?.media?.task_id || result?.task_id
  if (taskId) return apiJson<TaskRow>('/api/tasks/' + taskId)
  if (receipt.state === 'failed' || row?.ok === false)
    return { id: 0, status: 'failed', error: '操作失败，请核对后重试' }
  if (receipt.state === 'completed') return { id: 0, status: 'done' }
  throw new Error('正在核对上次操作…')
}
