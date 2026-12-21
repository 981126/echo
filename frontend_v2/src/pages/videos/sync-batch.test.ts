import { expect, it, vi } from 'vitest'
import { settleBatch, waitRewrite } from './sync-batch'

it('整批失败只结束本轮临时遮罩，服务端接管的卡片继续追踪', () => {
  const finish = vi.fn(),
    claim = vi.fn()
  const failed = settleBatch(['a', 'b', 'c'], undefined, { finish, claim, hasTask: (k) => k === 'c' })
  expect(failed).toEqual(['a', 'b'])
  expect(finish.mock.calls.map((c) => c[0])).toEqual(['a', 'b'])
})
it('缺失、无效、重复和陌生回包不误报成功，已有任务按编号接管', () => {
  const finish = vi.fn(),
    claim = vi.fn()
  const failed = settleBatch(
    ['a', 'b', 'c', 'd'],
    [
      { key: 'b', ok: true, media: { task_id: 2 } },
      { key: 'd', ok: true, media: { status: 'skip' } },
      { key: 'a', ok: false },
      { key: 'a', ok: true },
      { key: 'other', ok: true }
    ],
    { finish, claim, hasTask: () => false }
  )
  expect(failed).toEqual(['a', 'c'])
  expect(claim).toHaveBeenCalledWith('b', 2)
  expect(finish.mock.calls.map((c) => c[0])).toEqual(['a', 'c', 'd'])
})
it('洗稿查询异常会终止，离页后立即取消等待', async () => {
  const ctrl = new AbortController()
  const read = vi.fn().mockRejectedValue(new Error('503'))
  await expect(waitRewrite(1, ctrl.signal, read, 1)).rejects.toThrow('503')
  const p = waitRewrite(1, ctrl.signal, read, 10000)
  ctrl.abort()
  await expect(p).rejects.toMatchObject({ name: 'AbortError' })
  expect(read).toHaveBeenCalledTimes(1)
})
