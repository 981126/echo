import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { apiJson } from '@/api/client'
import DraftsPage from './index'

vi.mock('@/api/client', () => ({ apiJson: vi.fn() }))
vi.mock('./edit-drawer', () => ({
  DraftEditDrawer: ({ state }: { state: { script: string } }) => <output>{state.script}</output>
}))

const list = '/api/drafts?limit=500'
const draft = {
  id: 7,
  title: '跳槽',
  script: '保留的初稿',
  status: 'draft',
  source_ref: {},
  quality: {},
  debate: { state: 'running', phase: 'expand', kind: 'generate', note: '正在补写 · 初稿 239 字，还差 1 字' }
}

it('重查进度只读取草稿，保留已有卡片，待补充可直接打开初稿', async () => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(['drafts'], [draft])
  let reads = 0
  vi.mocked(apiJson).mockImplementation(async (path) => {
    if (path !== list) return []
    if (++reads === 1) throw new Error('断网')
    return [{ ...draft, debate: { ...draft.debate, state: 'failed', note: '待补充：初稿还差 1 字' } }]
  })
  render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <DraftsPage />
      </QueryClientProvider>
    </MemoryRouter>
  )
  const retry = await screen.findByRole('button', { name: '重新读取' })
  expect(screen.getByText(/正在补写 · 初稿 239 字/)).toBeInTheDocument()
  fireEvent.click(retry)
  const status = await screen.findByText(/待补充：初稿还差 1 字/)
  expect(screen.queryByText('重新读取')).not.toBeInTheDocument()
  fireEvent.click(status)
  expect(await screen.findByText('保留的初稿')).toBeInTheDocument()
  expect(reads).toBe(2)
  expect(vi.mocked(apiJson).mock.calls.some(([, options]) => options?.method === 'POST')).toBe(false)
})

afterEach(() => vi.unstubAllGlobals())
