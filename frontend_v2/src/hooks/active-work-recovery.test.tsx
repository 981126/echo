import { act, renderHook } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ActiveWorkProvider, useActiveWork } from './use-active-work'
import type { EchoEvent } from '@/api/types'

const mocks = vi.hoisted(() => ({ api: vi.fn(), event: (_e: EchoEvent) => {} }))
vi.mock('@/api/client', () => ({ apiJson: mocks.api }))
vi.mock('@/api/sse', () => ({
  subscribeEvents: (fn: typeof mocks.event) => {
    mocks.event = fn
    return () => {}
  }
}))
afterEach(() => {
  vi.useRealTimers()
  mocks.api.mockReset()
})
it('任务查询 503 保留旧值并继续兜底，恢复后确认清空', async () => {
  vi.useFakeTimers()
  let attempts = 0
  mocks.api.mockImplementation(async (path: string) => {
    if (!path.startsWith('/api/tasks')) return { items: [] }
    if (++attempts === 2) throw new Error('503')
    return attempts === 1 ? [{ id: 1, status: 'running' }] : []
  })
  const { result } = renderHook(useActiveWork, { wrapper: ActiveWorkProvider })
  await act(async () => {})
  expect(result.current.items).toHaveLength(1)
  await act(() => vi.advanceTimersByTimeAsync(10000))
  expect(result.current.items).toHaveLength(1)
  expect(result.current.stale).toBe(true)
  await act(() => vi.advanceTimersByTimeAsync(10000))
  expect(result.current.items).toHaveLength(0)
  expect(attempts).toBe(3)
})
it('旧快照不能清空新任务、复活终态或回退进度', async () => {
  mocks.api.mockImplementation(async (path: string) =>
    path.startsWith('/api/tasks') ? [{ id: 1, status: 'running' }] : { items: [] }
  )
  const { result } = renderHook(useActiveWork, { wrapper: ActiveWorkProvider })
  await act(async () => {
    mocks.event({ type: 'task.update', data: { id: 1, status: 'done' } })
    mocks.event({ type: 'task.update', data: { id: 2, status: 'running', progress: 54 } })
    mocks.event({ type: 'task.update', data: { id: 2, status: 'running', progress: 9 } })
  })
  expect(result.current.items.map((t) => [t.id, t.progress])).toEqual([[2, 54]])
})
it('达到任务及同步上限时，按编号核对已知但不在首屏的项目', async () => {
  let full = false
  mocks.api.mockImplementation(async (path: string) => {
    const known = { id: 500, status: 'running', progress: 44 }
    if (path === '/api/tasks/500') return known
    if (path === '/api/platform/jobs?job_id=500') return { items: [{ id: 500, status: 'done' }] }
    const isTask = path.startsWith('/api/tasks')
    const items = full
      ? Array.from({ length: isTask ? 200 : 50 }, (_, i) => ({ id: i + 1, status: 'running' }))
      : [known]
    return isTask ? items : { items }
  })
  const { result } = renderHook(useActiveWork, { wrapper: ActiveWorkProvider })
  await act(async () => {})
  full = true
  await act(() => result.current.rescan())
  expect(result.current.items).toHaveLength(251)
  expect(result.current.items.find((t) => t.key === 'task:500')?.progress).toBe(44)
  expect(result.current.items.find((t) => t.key === 'sync:500')).toBeUndefined()
})

it('初次回扫全部失败时依然会重试', async () => {
  vi.useFakeTimers()
  let failed = true
  mocks.api.mockImplementation(async (path: string) => {
    if (failed) throw new Error('503')
    return path.startsWith('/api/tasks') ? [{ id: 7, status: 'pending' }] : { items: [] }
  })
  const { result } = renderHook(useActiveWork, { wrapper: ActiveWorkProvider })
  await act(async () => {})
  expect(result.current.stale).toBe(true)
  failed = false
  await act(() => vi.advanceTimersByTimeAsync(10000))
  expect(result.current.stale).toBe(false)
  expect(result.current.tasks[0]?.id).toBe(7)
})

it('无进行中任务时重复空快照不刷新各页订阅者', async () => {
  mocks.api.mockImplementation(async (path: string) => (path.startsWith('/api/tasks') ? [] : { items: [] }))
  const { result } = renderHook(useActiveWork, { wrapper: ActiveWorkProvider })
  await act(async () => {})
  const snapshot = result.current
  await act(() => result.current.rescan())
  expect(result.current).toBe(snapshot)
})
