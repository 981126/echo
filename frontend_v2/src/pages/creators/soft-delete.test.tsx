import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { ActiveWorkProvider } from '@/hooks/use-active-work'
import { TooltipProvider } from '@/components/ui/tooltip'
import { apiJson } from '@/api/client'
import { toast } from '@/components/ui/toaster'
import CreatorsPage from './index'
import VideosPage from '../videos'
import BenchmarkPage from '../benchmark'

vi.mock('@/api/client', () => ({ apiJson: vi.fn() }))
vi.mock('@/components/ui/toaster', () => ({ toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() } }))
vi.mock('@/hooks/use-media-query', () => ({ useMediaQuery: () => false, useCoarsePointer: () => false }))
vi.mock('@/components/timeline-card', () => ({ TimelineCard: () => null }))

const owner = { id: 1, kind: 'owner', name: '主博主', is_current: true, accounts: [], account_count: 0 }
const api = vi.mocked(apiJson)

function setup(page: React.ReactElement) {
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

describe('R-285 删除与恢复', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    vi.stubGlobal('scrollTo', vi.fn())
  })

  afterEach(() => vi.unstubAllGlobals())

  it('最后一位主博主受保护，零对标时仍能配置首账号，保存前不创建空博主', async () => {
    api.mockImplementation(async (path) => {
      if (path === '/api/creators') return [owner]
      if (path === '/api/creators/current') return owner
      return { items: [] }
    })
    const user = setup(<CreatorsPage />)
    await user.click(await screen.findByRole('button', { name: '删除博主' }))
    expect(toast.error).toHaveBeenCalledWith('至少保留一位主博主')
    await user.click(screen.getByRole('button', { name: '对标' }))
    await user.type(screen.getByPlaceholderText('博主名称'), '原来的博主')
    await user.click(screen.getByText('下一步，配置账号'))
    expect(api.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false)
    await user.type(screen.getByLabelText('平台用户 ID'), 'old-user')
    await user.click(screen.getByText('保存'))
    const posts = api.mock.calls.filter(([, init]) => init?.method === 'POST')
    expect(posts).toHaveLength(1)
    expect(posts[0][0]).toBe('/api/creators')
    const body = JSON.parse(String(posts[0][1]?.body))
    expect(body).toMatchObject({ kind: 'benchmark', parent_id: 1, name: '原来的博主', account: { platform: 'douyin', platform_user_id: 'old-user' } })
    expect(body.account).not.toHaveProperty('douyin_credential')
  })

  it('当前主博主需先手动切换，取消删除其他主博主不提交', async () => {
    api.mockImplementation(async (path) => {
      if (path === '/api/creators') return [owner, { ...owner, id: 2, name: '另一位', is_current: false }]
      if (path === '/api/creators/current') return owner
      return { items: [] }
    })
    const user = setup(<CreatorsPage />)
    const remove = await screen.findAllByRole('button', { name: '删除博主' })
    await user.click(remove[0])
    expect(toast.error).toHaveBeenCalledWith('请先切换到其他主博主再删除')
    expect(screen.queryByRole('dialog')).toBeNull()
    await user.click(remove[1])
    const dialog = within(await screen.findByRole('dialog'))
    expect(dialog.getByText(/删除博主「另一位」/)).toBeVisible()
    expect(dialog.getByText(/名下账号、对标博主和对应素材/)).toBeVisible()
    await user.click(dialog.getByText('取消'))
    expect(api.mock.calls.some(([, init]) => init?.method)).toBe(false)
  })

  it('博主对标中真实零、未知和沿用的互动指标分开展示', async () => {
    const item = {
      key: 'post:1', post_id: 1, platforms: ['douyin'], tags: [], title: '代表作品',
      likes: 0, comments: 0, favorites: 8, plays: 23, unknown_fields: ['comments'], retained_fields: ['favorites']
    }
    api.mockResolvedValue({ benchmarks: [{ benchmark_id: 2, name: '对标样例', items: [item] }] })
    setup(<BenchmarkPage />)
    expect(await screen.findByText('👍 0')).toBeInTheDocument()
    expect(screen.getByText('💬 —')).toBeInTheDocument()
    expect(screen.getByText('⭐ 8（本次未更新）')).toBeInTheDocument()
  })

  it('刷新时恢复排队提示，任务开始前也能看见更新范围', async () => {
    api.mockImplementation(async (path) => {
      if (path === '/api/creators') return [owner]
      if (path.startsWith('/api/tasks?')) return [{
        id: 51, kind: 'platform_sync', status: 'pending',
        payload: JSON.stringify({ reason: 'restore', creator_id: 1, account_id: null, top_n: 7 })
      }]
      return { items: [] }
    })
    setup(<ActiveWorkProvider><CreatorsPage /></ActiveWorkProvider>)
    expect(await screen.findByText(/更新主页和最新 7 条作品.*排队中/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '同步' })).toBeDisabled()
  })

  it('重新进入页面后恢复失败的任务只重试原账号，不触发普通同步', async () => {
    const job = { id: 11, creator_id: 1, account_id: 93, job_type: 'restore', status: 'failed', stats: { task_id: 42 }, message: '平台超时', finished_at: new Date().toISOString() }
    api.mockImplementation(async (path) => {
      if (path === '/api/creators') return [{ ...owner, accounts: [{ id: 93, platform: 'douyin', enabled: true }] }]
      if (path.startsWith('/api/platform/jobs')) return { items: [job] }
      return {}
    })
    const user = setup(<CreatorsPage />)
    await user.click(await screen.findByText('重试'))
    const sync = api.mock.calls.find(([path]) => path === '/api/platform/sync')
    expect(JSON.parse(String(sync?.[1]?.body))).toMatchObject({ reason: 'restore', creator_id: 1, account_id: 93, top_n: 7, retry_task_id: 42 })
  })

  it('单删取消时保留列表，确认后防止连点，回查失败也不会把已隐藏的卡片放回', async () => {
    let resolveDelete: () => void = () => {}
    const request = new Promise<void>((resolve) => { resolveDelete = resolve })
    let hidden = false
    api.mockImplementation(async (path, init) => {
      if (path === '/api/creators') return [owner]
      if (path === '/api/creators/current') return owner
      if (path.startsWith('/api/library')) {
        if (hidden) throw new Error('读取失败')
        const item = { id: 4, key: 'v4', kind: 'local', title: '待隐藏', platforms: [], cloudPosts: [], tags: [] }
        return { items: [item], total: 1, filtered_total: 1 }
      }
      if (init?.method === 'DELETE') {
        await request
        hidden = true
        return { ok: true }
      }
      return []
    })
    const user = setup(<VideosPage />)
    const button = await screen.findByRole('button', { name: '删除素材' })
    await user.click(button)
    await user.click(within(await screen.findByRole('dialog')).getByText('取消'))
    expect(api.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(false)
    await user.click(button)
    const dialog = within(await screen.findByRole('dialog'))
    await user.click(dialog.getByText('删除'))
    expect(dialog.getByText('删除中…')).toBeDisabled()
    resolveDelete()
    expect(await screen.findByRole('alert')).toHaveTextContent('读取失败')
    await waitFor(() => expect(screen.queryByText('待隐藏')).toBeNull())
    expect(api.mock.calls.filter(([, init]) => init?.method === 'DELETE')).toHaveLength(1)
  })

  it('批量删除先确认，部分失败继续处理，成功项消失只保留失败项选中', async () => {
    const removed = new Set<string>()
    const paths = ['/api/videos/1', '/api/works/2?kind=post', '/api/works/3?kind=work']
    api.mockImplementation(async (path, init) => {
      if (path === '/api/creators') return [owner]
      if (path === '/api/creators/current') return owner
      if (path.startsWith('/api/library')) {
        const items = paths.map((url, i) => ({
          id: i + 1, key: url, kind: i ? 'cloud' : 'local', type: i === 2 ? 'work' : 'post',
          title: '素材' + (i + 1), platforms: [], cloudPosts: [], tags: []
        })).filter((it) => !removed.has(it.key))
        return { items, total: items.length, filtered_total: items.length }
      }
      if (init?.method === 'DELETE') {
        if (path === paths[1]) throw new Error('请重试')
        removed.add(path)
        return { ok: true }
      }
      return []
    })
    const user = setup(<VideosPage />)
    await user.click(await screen.findByText('多选'))
    for (const title of ['素材1', '素材2', '素材3']) await user.click(await screen.findByText(title))
    await user.click(screen.getByText('删除所选'))
    expect(removed.size).toBe(0)
    const dialog = within(await screen.findByRole('dialog'))
    expect(dialog.getByText(/仅从素材库隐藏/)).toBeVisible()
    await user.click(dialog.getByText('删除'))
    await waitFor(() => expect(removed.size).toBe(2))
    expect(screen.getByText('已选 1 项')).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByText('素材3')).toBeNull())
    expect(screen.getByText('素材2')).toBeInTheDocument()
    expect(screen.getByRole('checkbox')).toHaveAttribute('aria-checked', 'true')
  })
})
