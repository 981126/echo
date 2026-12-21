import { afterEach, expect, it, vi } from 'vitest'
import { createAutoSaver } from './autosave'
import { EMPTY_DRAFT } from './edit-state'
import { createDraftCopies, readLocalCopy } from './local-copy'

afterEach(() => localStorage.clear())
it('两个编辑窗口和临时稿不共享清除键，恢复时携带原修订标识', () => {
  const a = createDraftCopies(3, 0),
    b = createDraftCopies(3, 0)
  a.write({ ...EMPTY_DRAFT, title: '窗口甲' }, 0, '')
  b.write({ ...EMPTY_DRAFT, title: '窗口乙' }, 0, '')
  expect(a.key).not.toBe(b.key)
  a.clear()
  expect(readLocalCopy(b.key)?.state.title).toBe('窗口乙')
  b.write({ ...EMPTY_DRAFT, id: 1, title: '窗口乙' }, 1, 'r1')
  expect(readLocalCopy(b.key)).toMatchObject({ id: 1, revision: 'r1' })
  expect(createDraftCopies(4, 1).recover()).toBeNull()
})
it('自动保存与手动保存串行推进修订，409 后关闭和联网重试都不再写', async () => {
  let state = { ...EMPTY_DRAFT, id: 1, title: '旧标题' }
  const update = vi
    .fn()
    .mockResolvedValueOnce({ edit_revision: 'r2' })
    .mockRejectedValueOnce(Object.assign(new Error('已更新'), { status: 409 }))
  const onConflict = vi.fn()
  const saver = createAutoSaver({
    read: () => state,
    create: vi.fn(),
    update,
    onCreate: vi.fn(),
    onDiscard: vi.fn(),
    onStatus: vi.fn(),
    onConflict
  })
  saver.baseline(state, 'r1')
  state = { ...state, tagsText: '甲' }
  saver.flush()
  state = { ...state, video_id: 4 }
  await expect(saver.saveNow()).rejects.toThrow()
  expect(update.mock.calls.map((c) => c[2])).toEqual(['r1', 'r2'])
  expect(onConflict).toHaveBeenCalledTimes(1)
  saver.retryNow()
  saver.closeOut()
  expect(update).toHaveBeenCalledTimes(2)
})
it('新建中连续点保存仍只创建一篇，打开下一篇后旧回包不推进新基线', async () => {
  let state = { ...EMPTY_DRAFT, title: '新稿' }
  const onCreate = vi.fn()
  const create = vi.fn(async () => ({ id: 42, edit_revision: 'r1' }))
  const saver = createAutoSaver({
    read: () => state,
    create,
    update: vi.fn(),
    onCreate,
    onDiscard: vi.fn(),
    onStatus: vi.fn()
  })
  saver.flush()
  const save = saver.saveNow()
  saver.reset()
  state = { ...state, id: 4, title: '另一篇' }
  saver.baseline(state, 'r4')
  await expect(save).rejects.toThrow()
  expect(create).toHaveBeenCalledTimes(1)
  expect(onCreate).not.toHaveBeenCalled()
  expect(saver.revision()).toBe('r4')
})

it('创建响应丢失后继续编辑，先核对同一编号的原创建，再按新编号和确认修订更新', async () => {
  const create = vi
    .fn()
    .mockRejectedValueOnce(new TypeError('offline'))
    .mockResolvedValueOnce({ id: 9, edit_revision: 'r1' })
  const update = vi.fn().mockResolvedValue({ edit_revision: 'r2' })
  let state = { ...EMPTY_DRAFT, title: '第一次保存' }
  const saver = createAutoSaver({
    read: () => state,
    create,
    update,
    onCreate: (id) => {
      state = { ...state, id }
    },
    onDiscard: vi.fn(),
    onStatus: vi.fn()
  })
  await expect(saver.saveNow()).rejects.toThrow('offline')
  state = { ...state, title: '第二次保存' }
  expect(await saver.saveNow()).toBe(9)
  expect(create.mock.calls[0][1]).toBe(create.mock.calls[1][1])
  expect(update.mock.calls[0][1].title).toBe('第二次保存')
  expect(update.mock.calls[0][2]).toBe('r1')
  expect(update.mock.calls[0][3]).not.toBe(create.mock.calls[1][1])
  expect(saver.revision()).toBe('r2')
})
