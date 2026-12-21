import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { apiJson } from '@/api/client'
import InspirationPage from './index'

vi.mock('@/api/client', () => ({ apiJson: vi.fn() }))
const tasks = vi.hoisted(() => [] as { kind: string; payload: { draft_id: number }; note: string }[])
vi.mock('@/hooks/use-active-work', () => ({ useActiveWork: () => ({ tasks }) }))

function Workbench() {
  return <output>{useLocation().search}</output>
}

function open() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <Routes>
          <Route path="/" element={<InspirationPage />} />
          <Route path="/drafts" element={<Workbench />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  )
}

beforeEach(() => {
  tasks.length = 0
  vi.mocked(apiJson).mockReset()
})

it('提炼题目时显示提交进度并防止重复提交，入队后跳转到对应草稿', async () => {
  let accept!: () => void
  const submitted = new Promise<void>((resolve) => (accept = resolve))
  vi.mocked(apiJson).mockImplementation(async (url) => {
    if (url === '/api/inspiration/7/develop') {
      await submitted
      return { task_id: 13, draft_id: 21, run_id: 3, topic: '第一次求职' }
    }
    return [{ id: 7, text: '面试经历', status: 'new' }]
  })
  open()
  const button = await screen.findByRole('button', { name: '生成' })
  expect(screen.getByText('预计口播至少 1 分钟')).toBeInTheDocument()
  fireEvent.click(button)
  expect(button).toBeDisabled()
  expect(button).toHaveTextContent('提交中')
  expect(screen.getByText(/正在提炼选题/)).toBeInTheDocument()
  fireEvent.click(button)
  expect(vi.mocked(apiJson).mock.calls.filter(([, options]) => options?.method === 'POST')).toEqual([
    ['/api/inspiration/7/develop', { method: 'POST' }]
  ])
  accept()
  expect(await screen.findByText('?id=21')).toBeInTheDocument()
})

it('恢复关联草稿的真实进度，空白随手记提示补充后再生成', async () => {
  tasks.push({ kind: 'generate_draft', payload: { draft_id: 21 }, note: '正在补写 · 初稿 239 字，还差 1 字' })
  vi.mocked(apiJson).mockResolvedValue([
    { id: 7, text: '面试经历', status: 'used', draft_id: 21 },
    { id: 8, text: '   ', status: 'new' }
  ])
  open()
  expect(await screen.findByText('面试经历')).toBeInTheDocument()
  expect(screen.getByText(/正在补写 · 初稿 239 字，还差 1 字/)).toBeInTheDocument()
  expect(screen.getByText(/请先补充随手记内容/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '生成' })).toBeDisabled()
  expect(screen.queryByText('预计口播至少 1 分钟')).not.toBeInTheDocument()
})

it('提交失败保留记录并恢复生成按钮', async () => {
  vi.mocked(apiJson).mockImplementation(async (url) => {
    if (url.endsWith('/develop')) throw new Error('网络异常')
    return [{ id: 7, text: '面试经历', status: 'new' }]
  })
  open()
  const button = await screen.findByRole('button', { name: '生成' })
  fireEvent.click(button)
  await waitFor(() => expect(button).toBeEnabled())
  expect(screen.getByText('面试经历')).toBeInTheDocument()
})
