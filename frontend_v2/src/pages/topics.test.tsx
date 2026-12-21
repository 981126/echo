import { render, screen, fireEvent, within, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { TooltipProvider } from '@/components/ui/tooltip'
import { apiJson, ApiError } from '@/api/client'
import { toast } from '@/components/ui/toaster'
import TopicsPage from './topics'

vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  apiJson: vi.fn()
}))
vi.mock('@/components/ui/toaster', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))

const source = { kind: 'comment', id: 42, title: '原作', date: '2026-12-16', platform: 'douyin' }
const result = {
  owner_id: 9,
  generated_at: '2026-12-17T12:00:00',
  engine: 'local',
  clusters: [
    {
      title: '同行提问',
      tier: 'external',
      angle: '同行角度',
      sources: [source],
      quotes: [{ idea_id: 42, side: 'peer', text: '评论原文' }]
    },
    { title: '本人提问', tier: 'mine', angle: '原有角度', sources: [source] }
  ]
}

const open = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <TooltipProvider>
        <MemoryRouter>
          <TopicsPage />
        </MemoryRouter>
      </TooltipProvider>
    </QueryClientProvider>
  )

describe('R-281 选题来源', () => {
  afterEach(() => vi.unstubAllGlobals())

  beforeEach(() => {
    vi.stubGlobal('scrollTo', vi.fn())
    sessionStorage.clear()
    vi.mocked(apiJson)
      .mockReset()
      .mockImplementation(async (url) => {
        if (url === '/api/creators/current') return { id: 9 }
        if (url === '/api/topics/hot')
          return { items: [{ id: 18, title: '热门话题', platform: 'douyin', match_state: 'unknown' }] }
        if (url.startsWith('/api/opportunities/comments')) return { task_id: 37 }
        if (url === '/api/tasks/37') return { status: 'done', result: JSON.stringify(result) }
        if (url === '/api/tasks/38') return { status: 'failed', error: '暂时无法刷新' }
        if (url === '/api/tasks/39') return { status: 'done', result: JSON.stringify({ ...result, owner_id: 15 }) }
        if (url === '/api/drafts/generate-async') return { draft_id: 61 }
        return { items: [] }
      })
  })

  it('分组后仍然通过原始下标传递角度，不提交客户端证据', async () => {
    open()
    fireEvent.click(await screen.findByRole('button', { name: '观众提问榜' }))
    const mine = within((await screen.findByText('本人提问')).closest('article')!)
    const peer = within(screen.getByText('同行提问').closest('article')!)
    fireEvent.click(peer.getByText('查看依据'))
    expect(peer.getByText(/评论原文/)).toBeInTheDocument()
    fireEvent.click(mine.getByText('调整角度'))
    fireEvent.change(mine.getByLabelText('创作角度'), { target: { value: '作者改后的角度' } })
    expect(mine.getByText('预计口播至少 1 分钟')).toBeInTheDocument()
    fireEvent.click(mine.getByText('生成文案'))
    await waitFor(() =>
      expect(apiJson).toHaveBeenCalledWith('/api/drafts/generate-async', {
        method: 'POST',
        body: JSON.stringify({
          topic: '本人提问',
          origin: { kind: 'topic', source_id: 'task:37:1', angle: '作者改后的角度' }
        })
      })
    )
  })

  it('原始热榜使用真实编号，无资料显示待判断', async () => {
    open()
    const row = within((await screen.findByText('热门话题')).closest('li')!)
    expect(row.getByText(/待判断/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '换一批' })).toBeDisabled()
    fireEvent.click(row.getByText('生成文案'))
    await waitFor(() =>
      expect(apiJson).toHaveBeenCalledWith(
        '/api/drafts/generate-async',
        expect.objectContaining({ body: expect.stringContaining('hot:18') })
      )
    )
  })

  it('评论入口保留原始来源，提交中禁用同一按钮，不给选题推荐任务加口播提示', async () => {
    const fallback = vi.mocked(apiJson).getMockImplementation()!
    vi.mocked(apiJson).mockImplementation(async (url, options) => {
      if (url === '/api/platform/topic-pool') return { items: [{ source: 'comment', title: '真实评论', id: 29 }] }
      if (url === '/api/drafts/generate-async') return new Promise(() => {})
      return fallback(url, options)
    })
    open()
    const row = within((await screen.findByText('真实评论')).closest('li')!)
    expect(row.getByText('预计口播至少 1 分钟')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '观众提问榜' })).not.toHaveTextContent('预计口播')
    const submit = row.getByText('生成文案')
    fireEvent.click(submit)
    expect(submit).toHaveTextContent('提交中')
    expect(submit).toBeDisabled()
    fireEvent.click(submit)
    expect(vi.mocked(apiJson).mock.calls.filter(([path]) => path === '/api/drafts/generate-async')).toEqual([
      [
        '/api/drafts/generate-async',
        {
          method: 'POST',
          body: JSON.stringify({
            topic: '真实评论',
            origin: { kind: 'topic', source_id: 'comment:29', angle: '真实评论' }
          })
        }
      ]
    ])
  })

  it('失效选题提示刷新，恢复按钮且不改成普通写稿重试', async () => {
    open()
    const row = within((await screen.findByText('热门话题')).closest('li')!)
    const button = row.getByText('生成文案')
    vi.mocked(apiJson).mockRejectedValueOnce(new ApiError(404, '找不到该来源'))
    fireEvent.click(button)
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/刷新/)))
    expect(button).toBeEnabled()
    expect(vi.mocked(apiJson).mock.calls.filter(([path]) => path === '/api/drafts/generate-async')).toHaveLength(1)
  })

  it('刷新任务失败时恢复最后成功的一批及其原任务号', async () => {
    sessionStorage.setItem('echo.task.opportunity_clusters.9', '38')
    sessionStorage.setItem('echo.task.opportunity_clusters.9.done', '37')
    open()
    expect(await screen.findByText(/暂时无法刷新/)).toBeInTheDocument()
    expect(screen.getByText('本人提问')).toBeInTheDocument()
  })

  it('不展示归属不符的任务', async () => {
    sessionStorage.setItem('echo.task.opportunity_clusters.9', '39')
    open()
    expect(await screen.findByText(/来源已失效/)).toBeInTheDocument()
    expect(screen.queryByText('本人提问')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '观众提问榜' }))
    expect(await screen.findByText('本人提问')).toBeInTheDocument()
  })
})
