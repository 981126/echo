import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { TooltipProvider } from '@/components/ui/tooltip'
import { apiJson } from '@/api/client'
import { CoverImage } from '@/components/ui/cover-image'
import CreatorsPage from '../creators'
import VideosPage from './index'
import { buildLibraryQuery, loadFilters, saveFilters } from './types'

vi.mock('@/api/client', () => ({ apiJson: vi.fn() }))
vi.mock('@/hooks/use-media-query', () => ({ useMediaQuery: () => false, useCoarsePointer: () => false }))
vi.mock('@/components/timeline-card', () => ({ TimelineCard: () => null }))

const api = vi.mocked(apiJson)
const owner = { id: 1, kind: 'owner', name: '我的账号', is_current: true, accounts: [], account_count: 0 }
const card = {
  kind: 'cloud',
  type: 'work',
  id: 1,
  key: 'w1',
  creator_id: 1,
  title: '正常素材',
  platforms: ['douyin'],
  tags: [],
  cloudPosts: [{ id: 5, platform: 'douyin' }]
}
const deleted = {
  ...card,
  id: 2,
  key: 'w2',
  title: '合并作品',
  deletion_state: 'partial',
  deleted_platforms: ['bilibili'],
  restore_version: 'version2'
}
const stage = { state: 'failed', reason: '视频目录不可写', retryable: true }
const media = { post_id: 5, platform: 'douyin', title: '单条作品', download: stage, comments: { state: 'updated' } }
const task = { id: 38, status: 'done', result: JSON.stringify({ outcome: 'partial', download: stage }) }

function mount(page = <VideosPage />) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <TooltipProvider>{page}</TooltipProvider>
      </MemoryRouter>
    </QueryClientProvider>
  )
  return userEvent.setup()
}

beforeEach(() => {
  api.mockReset()
  vi.stubGlobal('scrollTo', vi.fn())
  HTMLElement.prototype.scrollIntoView = vi.fn()
})
afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
  sessionStorage.clear()
})

it('删除范围不持久化，保留平台、点赞 0 和标题', () => {
  const filters = { ...loadFilters(), deletion: 'deleted' as const, platforms: ['douyin'], likesMin: 0, kw: '求职' }
  expect(buildLibraryQuery(filters, '')).toContain('deletion=deleted')
  saveFilters(filters)
  expect(loadFilters()).toEqual({ ...filters, deletion: 'normal' })
  expect(localStorage.getItem('echo_v2:videos:filters.v1')).not.toContain('deletion')
})

it('合并卡封面先退回原图，再换下一平台，候选变化后重置', () => {
  const view = render(
    <CoverImage alt="封面" url="/covers/a" candidates={['/covers/a', '/covers/b']} placeholder="无封面" />
  )
  fireEvent.error(screen.getByRole('img'))
  expect(screen.getByRole('img')).toHaveAttribute('src', '/covers/a')
  fireEvent.error(screen.getByRole('img'))
  expect(screen.getByRole('img').getAttribute('src')).toContain('/covers/b?')
  fireEvent.error(screen.getByRole('img'))
  fireEvent.error(screen.getByRole('img'))
  expect(screen.getByText('无封面')).toBeVisible()
  view.rerender(<CoverImage alt="封面" url="/covers/a" candidates={['/covers/a', '/covers/c']} />)
  expect(screen.getByRole('img').getAttribute('src')).toContain('/covers/a?')
})

it('全部允许混选，只发两张已选可恢复卡。失败和未参与的卡仍选中', async () => {
  const restored: unknown[] = []
  api.mockImplementation(async (path, init) => {
    if (path === '/api/creators') return [owner]
    if (path === '/api/creators/current') return owner
    if (path.startsWith('/api/library?')) {
      const items = path.includes('deletion=all')
        ? [
            card,
            restored.length ? { ...card, id: 2, key: 'w2', title: '合并作品' } : deleted,
            {
              ...deleted,
              key: 'p3',
              type: 'post',
              id: 3,
              title: '单帖',
              deletion_state: 'deleted',
              restore_version: 'version3'
            },
            { ...deleted, key: 'p4', type: 'post', id: 4, title: '未勾选', deletion_state: 'deleted' }
          ]
        : [card]
      return { items, total: items.length, filtered_total: items.length }
    }
    if (path === '/api/library/restore') {
      restored.push(JSON.parse(String(init?.body)))
      if (restored.length === 2) throw Object.assign(new Error('归属变化'), { status: 409 })
      return { ok: true, changed: true }
    }
    return []
  })
  const user = mount()
  const select = await screen.findByRole('combobox', { name: '删除状态' })
  expect(select).toHaveTextContent('正常')
  fireEvent.keyDown(select, { key: 'Enter' })
  await user.click(await screen.findByRole('option', { name: '全部' }))
  expect(screen.queryByText('合并作品')).toBeNull()
  await user.click(screen.getByText('查询'))
  await screen.findByText('合并作品')
  await waitFor(() => expect(screen.getByText(/部分已删除/)).toBeVisible())
  const partial = screen.getByText('合并作品').parentElement!.parentElement!
  await user.click(within(partial).getByRole('button', { name: '恢复' }))
  const dialog = within(await screen.findByRole('dialog'))
  expect(dialog.getByText(/合并作品/)).toBeVisible()
  expect(dialog.getByText(/B站/)).toBeVisible()
  await user.click(dialog.getByText('取消'))
  expect(restored).toHaveLength(0)
  await user.click(screen.getByText('多选'))
  for (const name of ['正常素材', '合并作品', '单帖']) await user.click(screen.getByText(name))
  expect(screen.getByText('同步所选')).toBeDisabled()
  await user.click(screen.getByText('恢复所选（2）'))
  await user.click(within(await screen.findByRole('dialog')).getByText('确认恢复'))
  await waitFor(() =>
    expect(restored).toEqual([
      { work_id: 2, creator_id: 1, restore_version: 'version2' },
      { post_id: 3, creator_id: 1, restore_version: 'version3' }
    ])
  )
  await screen.findByText('恢复所选（1）')
  expect(screen.getAllByRole('checkbox', { checked: true })).toHaveLength(2)
})

it('博主进度淡出仍能查看明细，针对一帖只补下载', async () => {
  api.mockImplementation(async (path) => {
    if (path === '/api/creators') return [owner]
    if (path === '/api/creators/current') return owner
    if (path.startsWith('/api/platform/jobs'))
      return {
        items: [
          {
            id: 23,
            creator_id: 1,
            job_type: 'daily',
            status: 'done',
            media_items: [media],
            stats: { outcome: 'partial' }
          }
        ]
      }
    if (path === '/api/platform/media/retry') return { status: 'skip', reason: '已有视频' }
    return {}
  })
  const user = mount(<CreatorsPage />)
  await user.click(await screen.findByText('查看明细'))
  await screen.findByText('单条作品')
  expect(screen.getByText(/视频目录不可写/)).toBeInTheDocument()
  await user.click(screen.getByText('补下载'))
  const posts = api.mock.calls.filter(([, init]) => init?.method === 'POST')
  expect(posts.map(([path]) => path)).toEqual(['/api/platform/media/retry'])
  expect(JSON.parse(String(posts[0][1]?.body))).toEqual({ post_id: 5, part: 'video' })
})

it('素材同步已完成但视频失败时显示原因，不显示全成功', async () => {
  api.mockImplementation(async (path) => {
    if (path === '/api/creators') return [owner]
    if (path === '/api/creators/current') return owner
    if (path.startsWith('/api/library?')) return { items: [card], total: 1, filtered_total: 1 }
    if (path === '/api/platform/works/1/sync') return { media: { task_id: 38, status: 'started' } }
    if (path === '/api/tasks/38') return task
    return []
  })
  const user = mount()
  await user.click(await screen.findByRole('button', { name: '数据同步' }))
  await screen.findByText(/视频目录不可写/)
  expect(screen.queryByText('同步完成')).toBeNull()
  expect(screen.getByText('补下载')).toBeEnabled()
})

it('视频任务未重拉的数据和评论保留原结果，封面明确不可重试时隐藏操作', async () => {
  const original = { ...media, data: { state: 'updated' }, comments: { state: 'failed', reason: '评论同步失败' } }
  const noRead = { state: 'not_requested', retryable: false }
  const result = {
    outcome: 'partial',
    download: stage,
    posts: [
      { post_id: 5, data: noRead, comments: noRead, cover: { state: 'failed', reason: '账号停用', retryable: false } }
    ]
  }
  api.mockImplementation(async (path) => {
    if (path === '/api/creators') return [owner]
    if (path === '/api/creators/current') return owner
    if (path.startsWith('/api/library?'))
      return { items: [{ ...card, cover_missing_count: 1 }], total: 1, filtered_total: 1 }
    if (path === '/api/platform/works/1/sync') return { media: { task_id: 38 }, media_items: [original] }
    if (path === '/api/tasks/38') return { ...task, result: JSON.stringify(result) }
    return []
  })
  const user = mount()
  await user.click(await screen.findByRole('button', { name: '数据同步' }))
  await screen.findByText(/视频目录不可写/)
  expect(screen.getByRole('status')).toHaveTextContent(/数据已更新，视频下载全部失败/)
  expect(screen.getByRole('status')).toHaveTextContent(/评论同步失败/)
  expect(screen.queryByText('补封面')).toBeNull()
})

it('补下载请求断线后仅查回执和原任务，不再发送写请求', async () => {
  let receipt = ''
  api.mockImplementation(async (path, init) => {
    if (path === '/api/creators') return [owner]
    if (path === '/api/creators/current') return owner
    if (path.startsWith('/api/library?'))
      return { items: [{ ...card, can_retry_video: true }], total: 1, filtered_total: 1 }
    if (path === '/api/platform/media/retry') {
      receipt = new Headers(init?.headers).get('Idempotency-Key') || ''
      throw new TypeError('网络中断')
    }
    if (receipt && path === '/api/operations/' + receipt) return { state: 'accepted', result_ref: { task_id: 38 } }
    if (path === '/api/tasks/38') return task
    return []
  })
  const user = mount()
  await user.click(await screen.findByRole('button', { name: '补下载' }))
  await screen.findByText(/视频目录不可写/)
  expect(receipt).toBeTruthy()
  expect(api.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
})

it('只恢复一张已删除卡，掉线后按操作编号核对，计数、空态及清除筛选保持正确', async () => {
  let operation = ''
  let recovered = false
  api.mockImplementation(async (path, init) => {
    if (path === '/api/creators') return [owner]
    if (path === '/api/creators/current') return owner
    if (path.startsWith('/api/library?')) {
      const items = path.includes('deletion=deleted')
        ? recovered
          ? []
          : [{ ...deleted, deletion_state: 'deleted' }]
        : [card]
      return { items, total: items.length, filtered_total: items.length }
    }
    if (path === '/api/library/restore') {
      operation = new Headers(init?.headers).get('Idempotency-Key') || ''
      throw new TypeError('网络中断')
    }
    if (operation && path === '/api/operations/' + operation) {
      recovered = true
      return { state: 'completed', result_ref: { ok: true, changed: true } }
    }
    return []
  })
  const user = mount()
  const scope = await screen.findByRole('combobox', { name: '删除状态' })
  fireEvent.keyDown(scope, { key: 'Enter' })
  await user.click(await screen.findByRole('option', { name: '删除' }))
  fireEvent.keyDown(screen.getByPlaceholderText('搜索标题…'), { key: 'Enter' })
  await user.click(await screen.findByRole('button', { name: '恢复' }))
  await user.click(within(await screen.findByRole('dialog')).getByText('确认恢复'))
  await screen.findByText('暂无已删除素材')
  expect(operation).toBeTruthy()
  expect(api.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
  expect(screen.getByText(/共 0 个素材/)).toBeVisible()
  await user.click(screen.getByText('清除筛选'))
  await screen.findByText(card.title)
  expect(scope).toHaveTextContent('正常')
})

it('刷新后仅核对当前博主遗留的已提交任务和素材恢复回执', async () => {
  sessionStorage.setItem('echo:library:task:1:w1', '38')
  sessionStorage.setItem('echo:library:task:2:w1', '39')
  sessionStorage.setItem('echo:library:restore:1', JSON.stringify({ w2: 'restore-original' }))
  sessionStorage.setItem('echo:library:restore:2', JSON.stringify({ w2: 'another-owner' }))
  api.mockImplementation(async (path) => {
    if (path === '/api/creators') return [owner]
    if (path === '/api/creators/current') return owner
    if (path.startsWith('/api/library?')) return { items: [card], total: 1, filtered_total: 1 }
    if (path === '/api/tasks/38') return task
    if (path === '/api/operations/restore-original')
      return { state: 'completed', result_ref: { ok: true, changed: false } }
    return []
  })
  mount()
  await screen.findByText(/视频目录不可写/)
  await waitFor(() => expect(sessionStorage.getItem('echo:library:restore:1')).toBe('{}'))
  expect(api.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(0)
  expect(api.mock.calls.some(([p]) => p.includes('another-owner') || p === '/api/tasks/39')).toBe(false)
  expect(sessionStorage.getItem('echo:library:task:2:w1')).toBe('39')
})
