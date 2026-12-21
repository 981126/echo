// 每次明确操作独立编号。请求体只在当前窗口内存中用于合并并发，不写入回执索引。
import { randomUuid } from '@/lib/uuid'
import { getToken } from '@/lib/token'

const PREFIX = 'echo:pending-operation:'
const HEADER = 'Idempotency-Key'
const inFlight = new Map<string, Promise<Response>>()
const uncertain = new Map<string, string>()
const files = new WeakMap<Blob, string>()
let creatorId = 0

export function setOperationOwner(id: number | null) {
  creatorId = Number(id) || 0
}
export function operationOwner() {
  return creatorId
}

interface Receipt {
  state: 'pending' | 'accepted' | 'completed' | 'failed' | 'unknown'
  result_ref?: Record<string, unknown>
}

function remember(id: string, value?: { owner: number; target: string }) {
  try {
    if (value) sessionStorage.setItem(PREFIX + id, JSON.stringify(value))
    else sessionStorage.removeItem(PREFIX + id)
  } catch {
    /* 存储受限时仍可按内存中的编号核对 */
  }
}

function bodyKey(body: RequestInit['body']): unknown {
  if (body instanceof FormData) return Array.from(body.entries(), ([k, v]) => [k, bodyKey(v)])
  if (body instanceof Blob) {
    if (!files.has(body)) files.set(body, randomUuid())
    return files.get(body)
  }
  return body
}

async function receipt(id: string): Promise<Receipt | null> {
  for (const wait of [0, 300, 900, 1800]) {
    if (wait) await new Promise((resolve) => setTimeout(resolve, wait))
    const response = await fetch('/api/operations/' + id, { headers: { 'X-Access-Token': getToken() } })
    if (response.status === 404) return null
    if (!response.ok) break
    const data = (await response.json()) as Receipt
    if (data.state === 'unknown') break
    if (['completed', 'accepted', 'failed'].includes(data.state)) return data
  }
  throw new Error('正在核对上次操作，请稍后再试')
}

// 刷新后只查回执，不从本地重造或重发业务请求。
export async function recoverOperations(owner: number): Promise<number> {
  let resolved = 0
  const active = new Set(Array.from(inFlight.keys(), (intent) => uncertain.get(intent)))
  for (const key of Object.keys(sessionStorage).filter((k) => k.startsWith(PREFIX))) {
    const id = key.slice(PREFIX.length)
    if (active.has(id) || !/^[a-f0-9-]{36}$/i.test(id)) continue
    let scope: { owner: number } | null
    try {
      scope = JSON.parse(sessionStorage.getItem(key) || 'null')
    } catch {
      continue
    }
    if (!scope || (scope.owner && scope.owner !== owner)) continue
    const data = await receipt(id)
    if (!data) throw new Error('正在核对上次操作，请稍后重试')
    remember(id)
    resolved++
  }
  return resolved
}

export function sendOperation(
  path: string,
  init: RequestInit,
  headers: Headers,
  send: (headers: Headers) => Promise<Response>
): Promise<Response> {
  const method = (init.method || 'GET').toUpperCase()
  if (!['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)) return send(headers)
  const target = path.split('?')[0]
  const global = /^\/api\/(creators|settings|prompts|notifications)(\/|$)/.test(target)
  if (!global && creatorId && !headers.has('X-Expected-Creator-Id'))
    headers.set('X-Expected-Creator-Id', String(creatorId))
  const owner = Number(headers.get('X-Expected-Creator-Id')) || 0
  const supplied = headers.get(HEADER)
  const intent = JSON.stringify([
    method,
    path,
    owner,
    headers.get('X-Expected-Draft-Revision'),
    supplied,
    bodyKey(init.body)
  ])
  const active = inFlight.get(intent)
  if (active) return active.then((r) => r.clone())
  const old = uncertain.get(intent)
  const id = supplied || old || randomUuid()
  headers.set(HEADER, id)
  remember(id, { owner, target })
  function finish() {
    uncertain.delete(intent)
    remember(id)
  }
  function noResult(): never {
    finish()
    throw new Error('原操作已执行，请核对最新结果后再决定是否重新发起')
  }
  const run = async () => {
    if (old) {
      const result = await receipt(id)
      if (result?.state === 'failed') {
        finish()
        throw Object.assign(new Error('上次操作失败，请重新提交'), { status: 422 })
      }
    }
    const resp = await send(headers)
    if (resp.status >= 500) return resp
    if (resp.status === 202 && resp.headers.get('Content-Type')?.includes('json')) {
      const body = await resp.clone().json()
      if (body.operation_id && body.state && !body.task_id) {
        if (body.state === 'completed') {
          if (target === '/api/chat/stream') {
            const message =
              body.message_id || body.result_ref?.message_id || (await receipt(id))?.result_ref?.message_id
            if (message) return Response.json({ message_id: message })
          }
          noResult()
        }
        const result = await receipt(id)
        if (!result) throw new Error('正在核对上次操作，请稍后再试')
        const replay = await send(headers)
        if (replay.status === 202 && replay.headers.get('Content-Type')?.includes('json')) {
          const response = await replay.clone().json()
          if (response.operation_id && response.state === 'completed') {
            const message = response.message_id || result.result_ref?.message_id
            if (target === '/api/chat/stream' && message) return Response.json({ message_id: message })
            noResult()
          }
          if (response.operation_id && response.state && !response.task_id)
            throw new Error('正在核对上次操作，请稍后再试')
        }
        return replay
      }
    }
    return resp
  }
  uncertain.set(intent, id)
  const promise = run()
    .then(async (response) => {
      if (response.status >= 500) return response
      const type = response.headers.get('Content-Type') || ''
      if (type.includes('text/event-stream') && response.body) {
        // 流首包到达后仍可能断线，读到终帧或正常 EOF 才清除操作编号。
        const reader = response.body.getReader()
        const stream = new ReadableStream<Uint8Array>({
          async pull(controller) {
            const { done, value } = await reader.read()
            if (done) {
              finish()
              controller.close()
            } else controller.enqueue(value)
          },
          cancel(reason) {
            return reader.cancel(reason)
          }
        })
        return new Response(stream, { status: response.status, headers: response.headers })
      }
      // 应答头到达但 JSON 传输中断仍属未确认。先读完再清回执，不重复解析。
      if (response.ok && response.body && type.includes('json')) {
        const bytes = await response.arrayBuffer()
        finish()
        return new Response(bytes, { status: response.status, headers: response.headers })
      }
      finish()
      return response
    })
    .finally(() => inFlight.delete(intent))
  inFlight.set(intent, promise)
  return promise
}

export async function operationFetch(request: Request): Promise<Response> {
  const { pathname, search } = new URL(request.url)
  const body = request.body ? await request.clone().text() : undefined
  return sendOperation(pathname + search, { method: request.method, body }, new Headers(request.headers), (headers) =>
    fetch(new Request(request.clone(), { headers }))
  )
}
