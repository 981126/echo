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
  vi.restoreAllMocks()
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

function renderLibrary() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <VideosPage />
      </QueryClientProvider>
    </MemoryRouter>
  )
}

it('桌面按容器净宽切列，列表未满也保留列宽，宽度和偏好不触发查询', async () => {
  vi.stubGlobal('matchMedia', () => ({ matches: true, addEventListener() {}, removeEventListener() {} }))
  let resize!: (width: number) => void
  vi.stubGlobal('ResizeObserver', class {
    constructor(cb: ResizeObserverCallback) {
      resize = width => cb([{ contentRect: { width } } as ResizeObserverEntry], this as ResizeObserver)
    }
    observe() {}
    disconnect() {}
    unobserve() {}
  })
  const queries = vi.fn(async () => ({ items: [{ title: '仅此一张', key: 'one' }], next_cursor: null }))
  api.mockImplementation(async (path: string) => {
    if (path === '/api/creators/current') return { id: 1 }
    if (path.startsWith('/api/library?')) return queries()
    return []
  })
  localStorage.setItem('echo_v2:videos:card-density', 'invalid')
  const view = renderLibrary()
  const wall = screen.getByRole('region', { name: '素材列表' })
  expect(screen.getByRole('radio', { name: '标准' })).toBeChecked()
  act(() => resize(1403))
  expect(wall.children).toHaveLength(5)
  await screen.findByText('仅此一张')
  for (const [width, count] of [[1404, 6], [1405, 6], [0, 6], [1336, 5], [200, 1], [1335, 5]]) {
    act(() => resize(width))
    expect(wall.children).toHaveLength(count)
  }
  const standard = screen.getByRole('radio', { name: '标准' })
  const compact = screen.getByRole('radio', { name: '紧凑' })
  const focus = vi.spyOn(compact, 'focus')
  standard.focus()
  fireEvent.keyDown(standard, { key: 'ArrowRight' })
  expect(focus).toHaveBeenCalledWith({ preventScroll: true })
  expect(compact).toHaveFocus()
  expect(compact).toBeChecked()
  fireEvent.keyDown(compact, { key: 'ArrowLeft' })
  expect(standard).toHaveFocus()
  expect(standard).toBeChecked()
  fireEvent.click(compact)
  for (const [width, count] of [[1335, 5], [1336, 6], [1337, 6], [3740, 16]]) {
    act(() => resize(width))
    expect(wall.children).toHaveLength(count)
  }
  expect(queries).toHaveBeenCalledTimes(1)
  view.unmount()
  renderLibrary()
  expect(screen.getByRole('radio', { name: '紧凑' })).toBeChecked()
})

it('窄屏保持旧列数，读写密度偏好失败不影响本次选择', async () => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  const get = Storage.prototype.getItem
  const set = Storage.prototype.setItem
  vi.spyOn(Storage.prototype, 'getItem').mockImplementation(function (this: Storage, name) {
    if (name.endsWith('card-density')) throw new Error('disabled')
    return get.call(this, name)
  })
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, name, value) {
    if (name.endsWith('card-density')) throw new Error('full')
    set.call(this, name, value)
  })
  api.mockImplementation(async (path: string) => path === '/api/creators/current' ? { id: 1 } :
    path.startsWith('/api/library?') ? { items: [], next_cursor: null } : [])
  renderLibrary()
  await screen.findByText(/暂无素材/)
  expect(screen.getByRole('radio', { name: '标准' })).toBeChecked()
  fireEvent.click(screen.getByRole('radio', { name: '紧凑' }))
  expect(screen.getByRole('radio', { name: '紧凑' })).toBeChecked()
  expect(screen.getByRole('region', { name: '素材列表' }).children).toHaveLength(2)
})

it('首屏哨兵一直可见时继续加载，服务返回重复游标时停止', async () => {
  vi.stubGlobal('matchMedia', () => ({ matches: true, addEventListener() {}, removeEventListener() {} }))
  vi.stubGlobal('IntersectionObserver', class {
    constructor(private callback: (entries: { isIntersecting: boolean }[]) => void) {}
    observe() { this.callback([{ isIntersecting: true }]) }
    disconnect() {}
  })
  const requests: string[] = []
  api.mockImplementation(async (path: string) => {
    if (path === '/api/creators/current') return { id: 1 }
    if (!path.startsWith('/api/library?')) return []
    const cursor = new URLSearchParams(path.split('?')[1]).get('cursor') ?? ''
    requests.push(cursor)
    const title = '第' + requests.length + '页'
    return { items: [{ title, key: title }], next_cursor: requests.length === 1 ? 'a' : 'b' }
  })
  renderLibrary()
  await screen.findByText('第3页')
  expect(requests).toEqual(['', 'a', 'b'])
  expect(screen.queryByText('继续下滑加载更多')).toBeNull()
})
