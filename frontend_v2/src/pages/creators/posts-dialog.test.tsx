import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, expect, it, vi } from 'vitest'
import { PostsDialog } from './posts-dialog'
import type { AccountMeta } from './types'

const { api, success, renderCover } = vi.hoisted(() => ({
  api: vi.fn(),
  success: vi.fn(),
  renderCover: vi.fn(() => null)
}))
vi.mock('@/api/client', () => ({ apiJson: api }))
vi.mock('@/components/ui/toaster', () => ({ toast: { success } }))
vi.mock('@/components/ui/cover-image', () => ({ CoverImage: renderCover }))

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
})

function openDialog() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <PostsDialog account={{ id: 4 } as AccountMeta} open onOpenChange={() => {}} />
    </QueryClientProvider>
  )
}

it('作品弹窗先渲染 12 张，追加时不重绘旧卡，按实际条数抵达 200 以后的尾页', async () => {
  api.mockImplementation(async (path: string) => {
    const query = new URL(path, 'https://example.invalid').searchParams
    const offset = Number(query.get('offset'))
    const length = Math.min(Number(query.get('limit')), 201 - offset)
    return {
      items: Array.from({ length }, (_, i) => ({ id: offset + i + 1, title: '作品' + (offset + i + 1) })),
      total: 201
    }
  })
  openDialog()
  await screen.findByText('作品1')
  expect(api.mock.calls[0][0]).toContain('limit=12&offset=0')
  for (let n = 12; n < 201; n += 24) {
    fireEvent.click(await screen.findByRole('button', { name: '加载更多作品' }))
    await screen.findByText('作品' + (n + 1))
    expect(api.mock.calls.at(-1)?.[0]).toContain('limit=24&offset=' + n)
  }
  expect(await screen.findByText('作品201')).toBeInTheDocument()
  expect(renderCover).toHaveBeenCalledTimes(201)
  expect(screen.queryByRole('button', { name: '加载更多作品' })).toBeNull()
}, 15000)

it.each([
  [{ status: 'skip' }, '作品数据已更新'],
  [{ status: 'started', task_id: 8 }, '作品数据已更新，视频或转写将在后台补齐'],
  [{ status: 'duplicate', task_id: 8 }, '作品数据已更新，视频或转写将在后台补齐']
])('同步区分即时完成和媒体后台补齐 %o', async (media, message) => {
  api.mockImplementation(async (path: string) =>
    path.endsWith('/sync')
      ? { media }
      : {
          items: [{ id: 1, title: '作品1' }],
          total: 1
        }
  )
  openDialog()
  fireEvent.click(await screen.findByRole('button', { name: '同步作品' }))
  await waitFor(() => expect(success).toHaveBeenCalledWith(message))
})

it('首批不足请求数时按实际条数推进，整页重复则停止自动追加并保留重试', async () => {
  const item = { id: 1, title: '作品1' }
  api.mockResolvedValue({ items: [item], total: 2 })
  openDialog()
  fireEvent.click(await screen.findByRole('button', { name: '加载更多作品' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('作品列表已变化')
  expect(api.mock.calls.at(-1)?.[0]).toContain('offset=1')
  expect(screen.getAllByText('作品1')).toHaveLength(1)
  expect(screen.getByRole('button', { name: '重试' })).toBeEnabled()
})

it('单个作品指标更新失败仍跟进视频，最终状态不报全成功', async () => {
  api.mockImplementation(async (path: string) => {
    if (path.endsWith('/sync')) return {
      ok: false, media: { status:'started', task_id:22 },
      media_items:[{post_id:1,data:{state:'failed',reason:'平台未更新'}}]
    }
    if (path === '/api/tasks/22') return {
      id:22, status:'done', result: JSON.stringify({download:{state:'downloaded'}})
    }
    return {items:[{id:1, title:'作品1'}],total:1}
  })
  openDialog()
  fireEvent.click(await screen.findByRole('button', { name: '同步作品' }))
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(/视频已下载/))
  expect(screen.getByRole('status')).toHaveTextContent('平台未更新')
  expect(success).not.toHaveBeenCalled()
})
