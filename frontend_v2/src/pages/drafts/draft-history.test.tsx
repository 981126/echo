import { useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { apiJson } from '@/api/client'
import { subscribeEvents } from '@/api/sse'
import { safeSourceUrl } from './history'
import { EMPTY_DRAFT } from './edit-state'
import type { Draft } from './types'
import { DraftEditDrawer } from './edit-drawer'

vi.mock('@/api/sse', () => ({ subscribeEvents: vi.fn(() => () => {}) }))
vi.mock('@/api/client', () => ({ apiJson: vi.fn() }))
vi.mock('./script-editor', () => ({
  ScriptEditor: ({ value, onChange }: { value: string; onChange: (v: string) => void }) => (
    <textarea aria-label="正文" value={value} onChange={(e) => onChange(e.target.value)} />
  )
}))
vi.mock('./focus-writer', () => ({ FocusWriter: () => null }))
vi.mock('./publish-panel', () => ({ PublishPanel: () => null }))

const api = vi.mocked(apiJson)
const draft = { id: 3, edit_revision: 'r1', creator_id: 7, title: '今天的选题', script: '一段正文', quality: {}, tags: [] } as unknown as Draft
const current = {
  record_key: 'generation:9',
  kind: 'generation',
  action: 'generate',
  status: 'succeeded',
  current: true,
  has_revision: true
}
const legacy = { record_key: 'legacy:8:3', kind: 'legacy', action: 'legacy', status: 'interrupted', current: false }
const records = [current, legacy]
const sources = {
  state: 'ready',
  mode: 'cache',
  partial: true,
  complete: true,
  citation_state: 'confirmed',
  counts: { candidate: 2, selected: 1, cited: 1 },
  providers: [{ provider: 'doubao', state: 'timeout', query: '搜索词' }],
  items: [
    {
      id: 'a',
      title: '帖子甲',
      url: 'https://example.org/post',
      providers: ['deepseek'],
      selected: true,
      cited: true,
      quotes: [{ field: 'title', text: '选题', location: 'unique' }]
    },
    { id: 'b', title: '帖子乙', url: 'javascript:alert(1)', providers: [], quotes: [] }
  ]
}

function response(path: string) {
  if (path === '/api/creators/current') return { id: 7 }
  if (path.endsWith('/generation-runs/latest')) return { draft_id: 3, run_id: 9, status: 'succeeded', current: true }
  if (path.endsWith('/debate-status')) return { state: 'idle' }
  if (path.endsWith('/history')) return { draft_id: 3, items: records, active_key: null }
  if (path.includes('/history/')) {
    const url = new URL(decodeURIComponent(path), 'https://example.org')
    const view = url.searchParams.get('view')
    const record = records.find((item) => url.pathname.endsWith(item.record_key))
    const data =
      view === 'sources'
        ? sources
        : view === 'revision'
          ? {
              state: 'accepted',
              original_script: '补写前的正文',
              expanded_script: '补写后的正文',
              original_duration: { chars: 220, seconds: 55, missing_chars: 20, met: false },
              expanded_duration: { chars: 286, seconds: 71.5, missing_chars: 0, met: true }
            }
          : {
              steps:
                record === legacy
                  ? [{ kind: 'critique', status: 'completed', round: 2, text: '以前的评审' }]
                  : [
                      { kind: 'writing', status: 'completed', text: '当次写出的正文', model_label: '本次写稿模型' },
                      {
                        kind: 'review',
                        status: 'completed',
                        review: { issues: [{ quote: '原句', problem: '缺少证据', fix: '补上依据' }] }
                      }
                    ]
            }
    return { draft_id: 3, record, view, data }
  }
  if (path === '/api/drafts/3') return { ...draft, cover_text: '' }
  return []
}

function Editor() {
  const [state, setState] = useState({ ...EMPTY_DRAFT, id: 3, title: draft.title, script: draft.script })
  return (
    <DraftEditDrawer
      open
      draft={draft}
      state={state}
      setState={setState}
      onClose={vi.fn()}
      onCreated={vi.fn()}
      onDiscardEmpty={vi.fn()}
      onSaved={vi.fn()}
    />
  )
}

function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <Editor />
      </QueryClientProvider>
    </MemoryRouter>
  )
  return userEvent.setup()
}

describe('R-287 文案抽屉', () => {
  beforeEach(() => {
    api.mockReset().mockImplementation(async (path) => response(path))
    vi.stubGlobal('scrollTo', vi.fn())
    localStorage.clear()
    vi.mocked(subscribeEvents).mockClear()
  })
  afterEach(() => vi.unstubAllGlobals())

  it('新稿固定五个标签，按需读历史，共用选择并保留编辑器和原选区', async () => {
    const user = setup()
    const body = (await screen.findByLabelText('正文')) as HTMLTextAreaElement
    expect(screen.getAllByRole('tab').map((el) => el.textContent)).toEqual([
      '编辑',
      '模型讨论',
      '联网来源',
      '正文对比',
      '版本'
    ])
    expect(api.mock.calls.some(([path]) => path.includes('/history'))).toBe(false)
    await user.type(body, '未存')
    body.setSelectionRange(1, 3)
    await user.click(screen.getByRole('tab', { name: '模型讨论' }))
    expect(await screen.findByText('当次写出的正文')).toBeInTheDocument()
    expect(screen.getByText(/缺少证据/)).toBeInTheDocument()
    expect(api.mock.calls.some(([path]) => path.includes('view=revision'))).toBe(false)
    await user.click(screen.getByRole('button', { name: /查看补写前后/ }))
    expect(await screen.findByText('补写前的正文')).toBeInTheDocument()
    expect(screen.getByText(/286 字/)).toHaveTextContent('71.5 秒')
    await user.selectOptions(screen.getByLabelText('创作记录'), legacy.record_key)
    expect(await screen.findByText('以前的评审')).toBeInTheDocument()
    expect(screen.queryByText('当次写出的正文')).toBeNull()
    await user.click(screen.getByRole('tab', { name: '联网来源' }))
    expect(await screen.findByText('帖子甲')).toBeInTheDocument()
    expect(screen.getByLabelText('创作记录')).toHaveValue(legacy.record_key)
    expect(api.mock.calls.map(([p]) => decodeURIComponent(p))).toContain(
      '/api/drafts/3/history/legacy:8:3?view=sources'
    )
    await user.click(screen.getByRole('tab', { name: '编辑' }))
    expect(screen.getByLabelText('正文')).toBe(body)
    expect(body).toHaveValue('一段正文未存')
    expect(body.selectionStart).toBe(1)
    expect(body.selectionEnd).toBe(3)
  })

  it('来源保留部分失败和安全链接，引用定位到标题不写入内容', async () => {
    const user = setup()
    await user.click(await screen.findByRole('tab', { name: '联网来源' }))
    const link = await screen.findByRole('link', { name: /帖子甲/ })
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    expect(screen.queryByRole('link', { name: /帖子乙/ })).toBeNull()
    expect(screen.getByText('未记录可打开的原文链接')).toBeInTheDocument()
    expect(screen.getByText(/超时/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '定位原句' }))
    const input = screen.getByPlaceholderText('视频标题') as HTMLInputElement
    await waitFor(() => expect(input).toHaveFocus())
    expect(input.value.slice(input.selectionStart!, input.selectionEnd!)).toBe('选题')
    expect(api.mock.calls.some(([, init]) => init?.method && init.method !== 'GET')).toBe(false)
  })

  it('历史读取失败只重试 GET，无权访问后清除旧内容', async () => {
    let retry = false
    api.mockImplementation(async (path) => {
      if (path.endsWith('/history') && !retry) throw new Error('内部日志不可展示')
      if (path.includes('view=sources')) throw Object.assign(new Error('无权'), { status: 403 })
      return response(path)
    })
    const user = setup()
    await user.click(await screen.findByRole('tab', { name: '模型讨论' }))
    const button = await screen.findByRole('button', { name: '重新加载' })
    expect(screen.queryByText('内部日志不可展示')).toBeNull()
    retry = true
    await user.click(button)
    expect(await screen.findByText('当次写出的正文')).toBeInTheDocument()
    await user.click(screen.getByRole('tab', { name: '联网来源' }))
    expect(await screen.findByRole('button', { name: '返回工作台' })).toBeInTheDocument()
    expect(screen.queryByLabelText('创作记录')).toBeNull()
    expect(api.mock.calls.some(([, init]) => init?.method && init.method !== 'GET')).toBe(false)
  })

  it('拒绝危险协议、主机缺失、凭据和控制字符，只允许合法绝对网页链接', () => {
    for (const url of [
      'javascript:alert(1)',
      '//example.com',
      '/relative',
      'https:///host',
      'http://?q=1',
      'https://name:pass@example.com/',
      'https://@example.com/',
      'https://example.org/\npath'
    ]) {
      expect(safeSourceUrl(url)).toBeNull()
    }
    expect(safeSourceUrl('https://example.org/path#post')).toBe('https://example.org/path#post')
  })

  it('查看历史时新任务不抢选择，旧详情晚到也不覆盖后选的记录', async () => {
    let active = false
    let resolveOld: (value: unknown) => void = () => {}
    const delayed = new Promise((resolve) => {
      resolveOld = resolve
    })
    let signal: AbortSignal | null | undefined
    api.mockImplementation(async (path, init) => {
      if (path.endsWith('/history') && active)
        return {
          draft_id: 3,
          active_key: 'generation:10',
          items: [{ ...current, record_key: 'generation:10', status: 'running' }, ...records]
        }
      if (decodeURIComponent(path).includes('generation:9?view=discussion')) {
        signal = init?.signal
        return delayed
      }
      return response(path)
    })
    const user = setup()
    await user.click(await screen.findByRole('tab', { name: '模型讨论' }))
    const select = await screen.findByLabelText('创作记录')
    await user.selectOptions(select, legacy.record_key)
    expect(await screen.findByText('以前的评审')).toBeInTheDocument()
    expect(signal?.aborted).toBe(true)
    await act(async () => resolveOld(response('/api/drafts/3/history/generation:9?view=discussion')))
    expect(screen.queryByText('当次写出的正文')).toBeNull()
    active = true
    act(() =>
      vi
        .mocked(subscribeEvents)
        .mock.calls.at(-1)?.[0]({
          type: 'task.update',
          data: { id: 45, status: 'running', payload: { draft_id: 3 } }
        })
    )
    expect(await screen.findByText('新任务进行中，查看最新记录')).toBeInTheDocument()
    expect(select).toHaveValue(legacy.record_key)
  })

  it('正文任何未保存的差异都阻止定位，不切到编辑或提交内容', async () => {
    const user = setup()
    await user.type(await screen.findByLabelText('正文'), '改动')
    await user.click(screen.getByRole('tab', { name: '联网来源' }))
    await user.click(await screen.findByRole('button', { name: '定位原句' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('稿件已修改')
    expect(screen.getByRole('tab', { name: '联网来源' })).toHaveAttribute('aria-selected', 'true')
    expect(api.mock.calls.some(([, init]) => init?.method && init.method !== 'GET')).toBe(false)
  })

  it('手写稿暂无记录也保留入口，只有主动点击讨论才可发起任务', async () => {
    api.mockImplementation(async (path) => {
      if (path.endsWith('/history')) return { draft_id: 3, items: [], active_key: null }
      if (path.endsWith('/generation-runs/latest')) throw Object.assign(new Error('暂无创作过程'), { status: 404 })
      return response(path)
    })
    const user = setup()
    await user.click(await screen.findByRole('tab', { name: '模型讨论' }))
    expect(await screen.findByText('暂无讨论记录')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '讨论' })).toBeEnabled()
    await user.click(screen.getByRole('tab', { name: '联网来源' }))
    expect(await screen.findByText('暂无联网记录')).toBeInTheDocument()
    expect(api.mock.calls.some(([path, init]) => path.includes('/history/') || init?.method === 'POST')).toBe(false)
  })

  it('普通稿无需联网时解释原因，不误报候选缺失或历史未核验', async () => {
    api.mockImplementation(async (path) => {
      if (path.includes('view=sources'))
        return {
          draft_id: 3,
          record: current,
          view: 'sources',
          data: {
            ...sources,
            state: 'not_needed',
            mode: 'unknown',
            complete: false,
            providers: [],
            items: [],
            partial: false,
            citation_state: 'unknown',
            counts: { candidate: 0, selected: 0, cited: null }
          }
        }
      return response(path)
    })
    const user = setup()
    await user.click(await screen.findByRole('tab', { name: '联网来源' }))
    expect(await screen.findByText(/本次无需联网/)).toBeInTheDocument()
    expect(screen.queryByText(/候选未完整记录|历史未记录核验结果/)).toBeNull()
    await user.click(screen.getByRole('tab', { name: '模型讨论' }))
    expect(await screen.findByText('当次写出的正文')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^讨论$|重新讨论/ })).toBeNull()
  })

  it('历史轮次只读，无法唯一定位时保留原句和原因', async () => {
    api.mockImplementation(async (path) => {
      if (path.includes('view=sources'))
        return {
          draft_id: 3,
          record: current,
          view: 'sources',
          data: {
            ...sources,
            items: [
              {
                ...sources.items[0],
                quotes: [
                  { field: 'script', text: '相同语句', location: 'multiple' },
                  { field: 'cover_text', text: '之前的封面', location: 'changed' }
                ]
              }
            ]
          }
        }
      return response(path)
    })
    const user = setup()
    await user.click(await screen.findByRole('button', { name: '查看联网来源' }))
    expect(await screen.findByText('相同语句')).toBeInTheDocument()
    expect(screen.getByText('有多处相同原句')).toBeInTheDocument()
    expect(screen.getByText('之前的封面')).toBeInTheDocument()
    expect(screen.getByText('稿件已修改')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '定位原句' })).toBeNull()
  })

  it('旧稿保存冲突保留手改和选区，查看差异不提交，确认使用最新稿才替换', async () => {
    api.mockImplementation(async (path, options) => {
      if (options?.method === 'PATCH') throw Object.assign(new Error('草稿已有变化'), { status: 409 })
      if (path === '/api/drafts/3') return { ...draft, script: '另一个窗口的正文', edit_revision: 'r2' }
      return response(path)
    })
    const user = setup()
    const body = (await screen.findByLabelText('正文')) as HTMLTextAreaElement
    await user.type(body, '我的改动')
    body.setSelectionRange(1, 3)
    await user.click(screen.getByRole('button', {name:'保存'}))
    expect(await screen.findByText(/这篇文案已在其他地方更新/)).toBeInTheDocument()
    expect(body.value).toContain('我的改动')
    expect([body.selectionStart, body.selectionEnd]).toEqual([1,3])
    const writes = () => api.mock.calls.filter(([,opts]) => opts?.method === 'PATCH')
    expect(writes()[0][1]?.headers).toMatchObject({'X-Expected-Draft-Revision':'r1'})
    await user.click(screen.getByText('查看差异'))
    expect(await screen.findByText('另一个窗口的正文')).toBeInTheDocument()
    await user.click(screen.getByText('取消'))
    window.dispatchEvent(new Event('online'))
    expect(writes()).toHaveLength(1)
    await user.click(screen.getByText('使用最新稿'))
    expect(body.value).toContain('我的改动')
    await user.click(screen.getByText('确认替换'))
    expect(body.value).toBe('另一个窗口的正文')
    expect(writes()).toHaveLength(1)
  })

  it('定稿沿用刚确认的修订标识，不能使用打开时的旧值', async () => {
    api.mockImplementation(async (path, options) => {
      if (options?.method === 'PATCH') return { ...draft, edit_revision:'r2' }
      if (path.endsWith('/finalize')) return { ok:true,edit_revision:'r3' }
      return response(path)
    })
    const user=setup()
    await user.type(await screen.findByLabelText('正文'),'新内容')
    await user.click(screen.getByRole('button',{name:'定稿'}))
    await waitFor(()=>expect(api.mock.calls.find(([p])=>p.endsWith('/finalize'))?.[1]?.headers)
      .toMatchObject({'X-Expected-Draft-Revision':'r2'}))
  })
})
