import { Suspense } from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import VideosPage from './index'

const { api, gate } = vi.hoisted(() => ({
  api: vi.fn(),
  gate: { pending: null as Promise<void> | null, attempted: vi.fn() }
}))
vi.mock('@/api/client', () => ({ apiJson: api }))
vi.mock('./material-card', () => ({
  MaterialCard: ({ item }: { item: { title: string } }) => {
    if (item.title === '旧博主追加' && gate.pending) {
      gate.attempted()
      throw gate.pending
    }
    return <span>{item.title}</span>
  }
}))
vi.mock('./edit-drawer', () => ({ EditDrawer: () => null }))
vi.mock('./cloud-drawer', () => ({ CloudDrawer: () => null }))
vi.mock('./player-dialog', () => ({ PlayerDialog: () => null }))

const scrollIntoView = HTMLElement.prototype.scrollIntoView
afterEach(() => {
  HTMLElement.prototype.scrollIntoView = scrollIntoView
  vi.unstubAllGlobals()
  localStorage.clear()
  gate.pending = null
})

it('连续触底只请求一页，切换博主和查询时不会重新展示延后的旧卡', async () => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  HTMLElement.prototype.scrollIntoView = vi.fn()
  let intersect!: () => void
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      constructor(callback: (entries: { isIntersecting: boolean }[]) => void) {
        intersect = () => callback([{ isIntersecting: true }])
      }
      observe() {}
      disconnect() {}
    }
  )
  const requests: string[] = []
  api.mockImplementation(async (path: string) => {
    if (path === '/api/creators')
      return [
        { id: 1, name: '甲' },
        { id: 2, name: '乙' }
      ]
    if (path === '/api/creators/current') return { id: 1 }
    if (!path.startsWith('/api/library?')) return []
    const query = new URLSearchParams(path.split('?')[1])
    const title =
      query.get('kw') || (query.has('creator_id') ? '乙博主' : query.has('cursor') ? '旧博主追加' : '甲博主')
    requests.push(title)
    return { items: [{ key: title, title }], facets: { tags: [] }, next_cursor: String(requests.length) }
  })
  const client = new QueryClient()
  render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <Suspense fallback={<span>整页等待</span>}>
          <VideosPage />
        </Suspense>
      </QueryClientProvider>
    </MemoryRouter>
  )
  await screen.findByText('甲博主')
  await act(async () => {})
  let release!: () => void
  gate.pending = new Promise((resolve) => {
    release = resolve
  })
  act(() => {
    intersect()
    intersect()
  })
  await waitFor(() => expect(requests).toEqual(['甲博主', '旧博主追加']))
  await waitFor(() => expect(gate.attempted).toHaveBeenCalled())
  expect(screen.getByText('加载中…')).toBeVisible()
  expect(screen.queryByText('整页等待')).toBeNull()
  act(() => intersect())
  expect(requests).toHaveLength(2)

  fireEvent.keyDown(screen.getAllByRole('combobox')[0], { key: 'Enter' })
  fireEvent.click(await screen.findByRole('option', { name: '乙' }))
  fireEvent.click(screen.getByRole('button', { name: '查询' }))
  await screen.findByText('乙博主')
  const input = screen.getByPlaceholderText('搜索标题…')
  fireEvent.change(input, { target: { value: '新关键词' } })
  fireEvent.keyDown(input, { key: 'Enter' })
  await screen.findByText('新关键词')
  await act(async () => {
    gate.pending = null
    release()
  })
  expect(screen.queryByText('旧博主追加')).toBeNull()
  expect(screen.queryByText('甲博主')).toBeNull()
  expect(screen.queryByText('乙博主')).toBeNull()
  expect(requests).toEqual(['甲博主', '旧博主追加', '乙博主', '新关键词'])
})
