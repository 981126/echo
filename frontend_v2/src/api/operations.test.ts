import { afterEach, expect, it, vi } from 'vitest'
import { apiFetch, apiJson, uploadFile } from './client'
import { operationFetch } from './operations'

afterEach(() => {
  vi.unstubAllGlobals()
  sessionStorage.clear()
})
const ok = () => Response.json({ id: 17 })
const key = (init: RequestInit): string | null => new Headers(init.headers).get('Idempotency-Key')
it('同一次并发只执行一次，完成后再次明确提交得到新编号，读操作无编号', async () => {
  const fetch = vi.fn(async (_path: string, _init: RequestInit) => ok())
  vi.stubGlobal('fetch', fetch)
  const send = () => apiJson('/api/inspiration', { method: 'POST', body: '{"text":"测试"}' })
  expect(await Promise.all([send(), send()])).toEqual([{ id: 17 }, { id: 17 }])
  expect(fetch).toHaveBeenCalledTimes(1)
  await send()
  await apiJson('/api/inspiration')
  const keys = fetch.mock.calls.map(([, init]) => key(init))
  expect(keys[0]).toMatch(/^[\da-f-]{36}$/)
  expect(keys[1]).not.toEqual(keys[0])
  expect(keys[2]).toBeNull()
})
it('响应丢失先查询受理情况，原键回放，不能把 202 待核对当业务结果', async () => {
  const fetch = vi
    .fn()
    .mockRejectedValueOnce(new TypeError('offline'))
    .mockResolvedValueOnce(Response.json({ state: 'completed' }))
    .mockResolvedValueOnce(ok())
  vi.stubGlobal('fetch', fetch)
  const send = () => apiJson('/api/example', { method: 'PATCH', body: '{"text":"未同步草稿"}' })
  await expect(send()).rejects.toThrow()
  expect(JSON.stringify(sessionStorage)).not.toContain('未同步草稿')
  expect(await send()).toEqual({ id: 17 })
  const id = key(fetch.mock.calls[0][1])
  expect(fetch.mock.calls[1][0]).toBe('/api/operations/' + id)
  expect(key(fetch.mock.calls[2][1])).toBe(id)
  fetch
    .mockResolvedValueOnce(Response.json({ state: 'unknown', operation_id: crypto.randomUUID() }, { status: 202 }))
    .mockResolvedValueOnce(Response.json({ state: 'unknown' }))
  await expect(apiJson('/api/other', { method: 'POST' })).rejects.toThrow(/核对/)
})
it('流式、上传和 OpenAPI 客户端均带编号，显式编号不被替换', async () => {
  const fetch = vi.fn().mockImplementation(async () => ok())
  vi.stubGlobal('fetch', fetch)
  await apiFetch('/api/chat/stream', { method: 'POST', body: '{}' })
  await uploadFile('/api/videos/upload', new File(['clip'], 'clip.mp4'))
  const request = new Request('https://example.invalid/api/drafts', { method: 'POST', body: '{}' })
  await operationFetch(request)
  expect(fetch.mock.calls.slice(0, 2).every(([, init]) => key(init))).toBe(true)
  expect((fetch.mock.calls[2][0] as Request).headers.has('Idempotency-Key')).toBe(true)
  const id = crypto.randomUUID()
  await apiFetch('/api/remove', { method: 'DELETE', headers: { 'Idempotency-Key': id } })
  expect(key(fetch.mock.calls[3][1])).toBe(id)
})

it('已完成但结果仅可读取一次的操作不再重发，也不当作业务响应', async () => {
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(Response.json({ operation_id: crypto.randomUUID(), state: 'completed' }, { status: 202 }))
  vi.stubGlobal('fetch', fetch)
  await expect(apiJson('/api/drafts/rewrite-selection', { method: 'POST', body: '{}' })).rejects.toThrow(/已执行/)
  expect(fetch).toHaveBeenCalledTimes(1)
})

it('流式回复中断时保留原编号，重试只取回历史结果', async () => {
  const stream = new ReadableStream({
    pull(controller) {
      controller.error(new Error('连接断开'))
    }
  })
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(new Response(stream, { headers: { 'Content-Type': 'text/event-stream' } }))
    .mockResolvedValueOnce(Response.json({ state: 'completed' }))
    .mockResolvedValueOnce(Response.json({ message_id: 8 }))
  vi.stubGlobal('fetch', fetch)
  const send = () => apiFetch('/api/chat/stream', { method: 'POST', body: '{"message":"继续"}' })
  await expect((await send()).text()).rejects.toThrow('连接断开')
  const response = await send()
  expect(await response.json()).toEqual({ message_id: 8 })
  expect(key(fetch.mock.calls[0][1])).toBe(key(fetch.mock.calls[2][1]))
})

it('刷新后仅按操作编号核对本人回执，不保存正文和查询参数', async () => {
  const { setOperationOwner, recoverOperations } = await import('./operations')
  const fetch = vi
    .fn()
    .mockRejectedValueOnce(new TypeError('offline'))
    .mockResolvedValueOnce(Response.json({ state: 'accepted', result_ref: { task_id: 4 } }))
  vi.stubGlobal('fetch', fetch)
  setOperationOwner(9)
  await expect(apiJson('/api/demo?query=不存查询', { method: 'PUT', body: '不存正文' })).rejects.toThrow()
  expect(JSON.stringify(sessionStorage)).not.toMatch(/不存查询|不存正文/)
  expect(fetch.mock.calls[0][1].headers.get('X-Expected-Creator-Id')).toBe('9')
  expect(await recoverOperations(1)).toBe(0)
  expect(await recoverOperations(9)).toBe(1)
  expect(fetch.mock.calls[1][0]).toBe('/api/operations/' + key(fetch.mock.calls[0][1]))
  expect(fetch).toHaveBeenCalledTimes(2)
  setOperationOwner(null)
})

it('首屏数据刷新尚在进行时，不把本窗口刚发出的操作当作上次断线', async () => {
  const { recoverOperations } = await import('./operations')
  let complete!: (response: Response) => void
  const delayed = new Promise<Response>((resolve) => {
    complete = resolve
  })
  const fetch = vi
    .fn()
    .mockReturnValueOnce(delayed)
    .mockResolvedValue(Response.json({ state: 'completed' }))
  vi.stubGlobal('fetch', fetch)
  const sync = apiJson('/api/douyin-dashboard/overview/refresh', { method: 'POST' })
  const recovered = await recoverOperations(1)
  complete(ok())
  await sync
  expect(recovered).toBe(0)
  expect(fetch).toHaveBeenCalledTimes(1)
})

it('局域网 HTTP 浏览器没有 randomUUID 时仍用随机字节生成不同的 UUIDv4', async () => {
  vi.stubGlobal('crypto', { getRandomValues: crypto.getRandomValues.bind(crypto) })
  const fetch = vi.fn(async (_path: string, _init: RequestInit) => ok())
  vi.stubGlobal('fetch', fetch)
  await apiJson('/api/inspiration', { method: 'POST' })
  await apiJson('/api/inspiration', { method: 'POST' })
  const keys = fetch.mock.calls.map(([, init]) => key(init))
  for (const id of keys) expect(id).toMatch(/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/)
  expect(keys[0]).not.toEqual(keys[1])
})
