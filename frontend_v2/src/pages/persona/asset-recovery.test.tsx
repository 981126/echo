import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { apiJson } from '@/api/client'
import { AssetRecovery } from './asset-recovery'

vi.mock('@/api/client', () => ({ apiJson: vi.fn() }))

const url = '/api/persona/author-assets/recovery'
const row = {
  id: 8,
  video_id: 19,
  title: '面试追问',
  content: '主动引导',
  quote: '把话题带到你擅长的事情上。',
  eligible: true,
  reason: '',
  digest: 'abc'
}
const data = {
  total_videos: 78,
  covered_videos: 33,
  recoverable_count: 1,
  total: 2,
  rebuild_task_id: 3,
  items: [row, { ...row, id: 9, video_id: null, title: '', eligible: false, reason: '原句已变化' }]
}

function mount() {
  const client = new QueryClient()
  render(
    <QueryClientProvider client={client}>
      <AssetRecovery />
    </QueryClientProvider>
  )
  return client
}

beforeEach(() => {
  vi.mocked(apiJson)
    .mockReset()
    .mockImplementation(async (path) => {
      if (path === '/api/creators/current') return { id: 4 }
      if (path === '/api/tasks/3')
        return { status: 'done', result: JSON.stringify({ succeeded: 38, retained: 9, failed: 40, rejected: 6 }) }
      if (path === url) return { restored_ids: [8] }
      return data
    })
})

it('shows coverage and a read-only rebuild report, then restores only explicitly checked evidence', async () => {
  mount()
  expect(await screen.findByText(/33\s*\/\s*78/)).toBeInTheDocument()
  expect(screen.getByText(/待确认.*1/)).toBeInTheDocument()
  expect(await screen.findByText(/成功 38.*失败 40.*保留 9.*6/)).toBeInTheDocument()
  expect(vi.mocked(apiJson).mock.calls.every(([, opts]) => !opts?.method)).toBe(true)
  fireEvent.click(screen.getByText('查看原话'))
  expect(screen.getByText('面试追问')).toHaveAttribute('href', '#/videos?edit=19')
  expect(screen.getByText(/原句已变化/)).toBeInTheDocument()
  const [first, second] = screen.getAllByRole('checkbox')
  expect(first).not.toBeChecked()
  expect(second).toBeDisabled()
  const submit = screen.getByRole('button', { name: /恢复所选/ })
  expect(submit).toBeDisabled()
  fireEvent.click(first)
  fireEvent.click(submit)
  await waitFor(() =>
    expect(apiJson).toHaveBeenCalledWith(url, { method: 'POST', body: '{"items":[{"id":8,"digest":"abc"}]}' })
  )
  await waitFor(() =>
    expect(vi.mocked(apiJson).mock.calls.filter(([path]) => path === url + '?offset=0&limit=20')).toHaveLength(2)
  )
  expect(first).not.toBeChecked()
})

it('preserves context after a conflict, requires fresh consent and explains empty results', async () => {
  mount()
  await screen.findByText(/33\s*\/\s*78/)
  fireEvent.click(screen.getByText('查看原话'))
  fireEvent.click(screen.getAllByRole('checkbox')[0])
  vi.mocked(apiJson).mockRejectedValueOnce(Object.assign(new Error('摘要过期'), { status: 409 }))
  fireEvent.click(screen.getByRole('button', { name: /恢复所选/ }))
  expect(await screen.findByText(/已变化.*刷新/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: /恢复所选/ })).toBeDisabled()
  vi.mocked(apiJson).mockResolvedValueOnce({ ...data, total: 0, items: [], recoverable_count: 0 })
  fireEvent.click(screen.getByRole('button', { name: '刷新原话' }))
  expect(await screen.findByText(/暂无.*归档素材/)).toBeInTheDocument()
})

it('changes pages without submitting a stale checkbox and can retry a failed read', async () => {
  vi.mocked(apiJson)
    .mockImplementation(async (path) => {
      if (path === '/api/creators/current') return { id: 9 }
      if (path === url + '?offset=20&limit=20')
        return { ...data, total: 21, rebuild_task_id: null, items: [{ ...row, id: 21, title: '另一篇作品' }] }
      return { ...data, total: 21, rebuild_task_id: null }
    })
    .mockResolvedValueOnce({ id: 9 })
    .mockRejectedValueOnce(new Error('暂时不可用'))
  mount()
  expect(await screen.findByRole('alert')).toHaveTextContent('暂时不可用')
  fireEvent.click(screen.getByText('刷新原话'))
  await screen.findByText(/33\s*\/\s*78/)
  fireEvent.click(screen.getByText('查看原话'))
  fireEvent.click(screen.getAllByRole('checkbox')[0])
  fireEvent.click(screen.getByText('下一页'))
  expect(await screen.findByText('另一篇作品')).toBeVisible()
  expect(screen.getByRole('checkbox')).not.toBeChecked()
  expect(screen.getByRole('button', { name: /恢复所选/ })).toBeDisabled()
})

it('resumes an active rebuild and refreshes coverage on completion without starting another task', async () => {
  let complete = false
  vi.mocked(apiJson).mockImplementation(async (path) => {
    if (path === '/api/creators/current') return { id: 4 }
    if (path === '/api/tasks/3')
      return complete
        ? { status: 'done', result: '{"succeeded":2,"failed":1,"rejected":0}' }
        : { status: 'running', progress: 60 }
    return { ...data, covered_videos: complete ? 36 : 33 }
  })
  const client = mount()
  expect(await screen.findByText(/整理作品素材.*60%/)).toBeInTheDocument()
  complete = true
  await client.invalidateQueries({ queryKey: ['asset-rebuild', 3] })
  expect(await screen.findByText(/保留 未知/)).toBeInTheDocument()
  expect(await screen.findByText(/36\s*\/\s*78/)).toBeInTheDocument()
  expect(vi.mocked(apiJson).mock.calls.every(([, opts]) => !opts?.method)).toBe(true)
})

it('searches all pages only on submit and clears both selection and pagination when the filter changes', async () => {
  const requests: URLSearchParams[] = []
  vi.mocked(apiJson).mockImplementation(async (path) => {
    if (path === '/api/creators/current') return { id: 9 }
    const params = new URL(path, 'http://localhost').searchParams
    requests.push(params)
    const query = params.get('q')
    const total = !query ? 1245 : query === '提炼 & 原话' ? 1 : 0
    return {
      ...data,
      total,
      recoverable_count: 1245,
      rebuild_task_id: null,
      items: total ? [{ ...row, title: query ? '命中结果' : params.get('offset') === '20' ? '第二页' : '第一页' }] : []
    }
  })
  mount()
  await screen.findByText(/待确认素材 1245 条/)
  fireEvent.click(screen.getByText('查看原话'))
  fireEvent.click(screen.getByText('下一页'))
  await screen.findByText('第二页')
  fireEvent.click(screen.getByRole('checkbox'))
  const input = screen.getByLabelText('搜索作品素材')
  fireEvent.change(input, { target: { value: '  提炼 & 原话 ' } })
  expect(requests).toHaveLength(2)
  expect(screen.getByRole('checkbox')).toBeChecked()
  fireEvent.submit(input.closest('form')!)
  expect(await screen.findByText('命中结果')).toBeInTheDocument()
  expect(requests[2].get('q')).toBe('提炼 & 原话')
  expect(requests[2].get('offset')).toBe('0')
  expect(screen.getByRole('checkbox')).not.toBeChecked()
  expect(screen.getByText(/待确认素材 1245 条/)).toBeInTheDocument()
  expect(screen.getByText(/匹配 1 条/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.change(input, { target: { value: '不匹配' } })
  fireEvent.click(screen.getByRole('button', { name: '搜索' }))
  expect(await screen.findByText(/未找到.*不匹配/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '清除' }))
  expect(await screen.findByText('第一页')).toBeInTheDocument()
  expect(input).toHaveValue('')
  expect(screen.getByRole('checkbox')).not.toBeChecked()
  expect(screen.getByText('上一页')).toBeDisabled()
})
