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
const draft = {
  id: 3,
  edit_revision: 'r1',
  creator_id: 7,
  version: 1,
  status: 'draft',
  title: '今天的选题',
  script: '一段正文',
  quality: {},
  tags: []
} as unknown as Draft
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
    if (view === 'revision')
      return {
        draft_id: 3,
        record,
        view,
        data: {
          state: 'accepted',
          original_script: '补写前的正文',
          expanded_script: '补写后的正文',
          original_duration: { chars: 220, seconds: 55, missing_chars: 20, met: false },
          expanded_duration: { chars: 286, seconds: 71.5, missing_chars: 0, met: true }
        }
      }
    const data = {
      basis: {
        pitch: { text: record === legacy ? '历史讲法' : '本次选定讲法' },
        voice: null,
        author_assets: [],
        references: [],
        samples: [],
        limitations: [],
        questions: []
      },
      sources: record === legacy ? { ...sources, items: [{ ...sources.items[0], title: '历史帖子' }] } : sources,
      discussion: {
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
    }
    return { draft_id: 3, record, view, data }
  }
  if (path === '/api/drafts/3') return { ...draft, cover_text: '' }
  return []
}

function reviewedDraft(composition = 'R-284') {
  const saved = { ...draft, cover_text: '' }
  const run = {
    run_id: 9,
    draft_id: 3,
    current: true,
    stage: 'done',
    status: 'succeeded',
    attempts: { composition_version: composition },
    can_apply_edit: true,
    base_hash: 'hash',
    base_version: 1
  }
  const old = { ...current, record_key: 'generation:8' }
  const edit = { quote: '一段', replacement: '这段', reason: '指代更清楚' }
  const write = vi.fn(async (): Promise<unknown> => ({
    script: '这段正文',
    version: 2,
    edit_revision: 'r2',
    hash: 'v2'
  }))
  api.mockImplementation(async (path) => {
    if (path.endsWith('/generation-runs/latest')) return { ...run }
    if (path.endsWith('/review-edit')) return write()
    if (path === '/api/drafts/3') return { ...saved }
    if (path.endsWith('/history')) return { draft_id: 3, items: [current, old] }
    if (path.endsWith('?view=thinking')) {
      const entry = response(path) as { data: object }
      const previous = decodeURIComponent(path).includes(old.record_key)
      const review = { executed: true, edits: [previous ? { ...edit, reason: '旧稿建议' } : { ...edit }] }
      return {
        ...entry,
        record: { ...(previous ? old : current), stage: 'done', quality_passed: true },
        data: {
          ...entry.data,
          discussion: { steps: [{ kind: 'review', status: 'completed', review }] },
          quality: { review_step_index: 0, opening_check: null, edit_indices: [1] }
        }
      }
    }
    return response(path)
  })
  return { saved, run, write, edit, old }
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

describe('R-289 文案抽屉', () => {
  beforeEach(() => {
    api.mockReset().mockImplementation(async (path) => response(path))
    vi.stubGlobal('scrollTo', vi.fn())
    localStorage.clear()
    vi.mocked(subscribeEvents).mockClear()
  })
  afterEach(() => vi.unstubAllGlobals())

  it('新稿固定四个标签，按需读历史，共用选择并保留编辑器和原选区', async () => {
    const user = setup()
    const body = (await screen.findByLabelText('正文')) as HTMLTextAreaElement
    expect(screen.getAllByRole('tab').map((el) => el.textContent)).toEqual(['编辑', 'AI思考', '正文对比', '版本'])
    expect(api.mock.calls.some(([path]) => path.includes('/history'))).toBe(false)
    await user.type(body, '未存')
    body.setSelectionRange(1, 3)
    await user.click(screen.getByRole('tab', { name: 'AI思考' }))
    expect(await screen.findByText('本次选定讲法')).toBeInTheDocument()
    const groups = ['创作依据', '联网搜索', 'AI 创作过程', '质量检查'].map((name) =>
      screen.getByRole('button', { name })
    )
    expect(groups.every((b) => b.getAttribute('aria-expanded') === 'true')).toBe(true)
    expect(groups[0].compareDocumentPosition(groups[1]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(groups[1].compareDocumentPosition(groups[2]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(groups[2].compareDocumentPosition(groups[3]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(groups[3].parentElement).toHaveTextContent('缺少证据')
    expect(groups[2].parentElement).not.toHaveTextContent('缺少证据')
    expect(api.mock.calls.filter(([path]) => path.includes('/history/'))).toHaveLength(1)
    await user.click(groups[0])
    expect(groups[0]).toHaveAttribute('aria-expanded', 'false')
    expect(groups[1]).toHaveAttribute('aria-expanded', 'true')
    expect(groups[2]).toHaveAttribute('aria-expanded', 'true')
    await user.click(screen.getByRole('button', { name: /写稿/ }))
    expect(await screen.findByText('当次写出的正文')).toBeInTheDocument()
    expect(screen.getByText(/独立审稿/)).toBeInTheDocument()
    expect(screen.getByText(/缺少证据/)).toBeInTheDocument()
    expect(api.mock.calls.some(([path]) => path.includes('view=revision'))).toBe(false)
    await user.click(screen.getByRole('button', { name: /查看补写前后/ }))
    expect(await screen.findByText('补写前的正文')).toBeInTheDocument()
    expect(screen.getByText(/286 字/)).toHaveTextContent('71.5 秒')
    await user.selectOptions(screen.getByLabelText('创作记录'), legacy.record_key)
    expect(await screen.findByText('历史讲法')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '创作依据' })).toHaveAttribute('aria-expanded', 'true')
    expect(screen.queryByText('当次写出的正文')).toBeNull()
    expect(screen.getByText('历史帖子')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /评审/ }))
    expect(await screen.findByText('以前的评审')).toBeInTheDocument()
    expect(screen.queryByText('帖子甲')).toBeNull()
    expect(screen.queryByText('本次选定讲法')).toBeNull()
    expect(screen.getByLabelText('创作记录')).toHaveValue(legacy.record_key)
    expect(api.mock.calls.map(([p]) => decodeURIComponent(p))).toContain(
      '/api/drafts/3/history/legacy:8:3?view=thinking'
    )
    await user.click(screen.getByRole('tab', { name: '编辑' }))
    expect(screen.getByLabelText('正文')).toBe(body)
    expect(body).toHaveValue('一段正文未存')
    expect(body.selectionStart).toBe(1)
    expect(body.selectionEnd).toBe(3)
  })

  it('来源保留部分失败和安全链接，引用定位到标题不写入内容', async () => {
    const user = setup()
    await user.click(await screen.findByRole('tab', { name: 'AI思考' }))
    await user.click(await screen.findByRole('button', { name: /帖子甲/ }))
    const link = await screen.findByRole('link', { name: /查看原文/ })
    expect(link).toHaveAttribute('href', 'https://example.org/post')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    await user.click(screen.getByRole('button', { name: /全部候选/ }))
    expect(await screen.findByText('帖子乙')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /帖子乙/ }))
    expect(screen.getByText('未记录可打开的原文链接')).toBeInTheDocument()
    expect(screen.getAllByRole('link', { name: /查看原文/ })).toHaveLength(1)
    await user.click(screen.getByRole('button', { name: /搜索词与渠道/ }))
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
      if (decodeURIComponent(path).includes('legacy:8:3')) throw Object.assign(new Error('无权'), { status: 403 })
      return response(path)
    })
    const user = setup()
    await user.click(await screen.findByRole('tab', { name: 'AI思考' }))
    const button = await screen.findByRole('button', { name: '重新加载' })
    expect(screen.queryByText('内部日志不可展示')).toBeNull()
    retry = true
    await user.click(button)
    expect(await screen.findByText('本次选定讲法')).toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText('创作记录'), legacy.record_key)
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
      if (decodeURIComponent(path).includes('generation:9?view=thinking')) {
        signal = init?.signal
        return delayed
      }
      return response(path)
    })
    const user = setup()
    await user.click(await screen.findByRole('tab', { name: 'AI思考' }))
    const select = await screen.findByLabelText('创作记录')
    await user.selectOptions(select, legacy.record_key)
    expect(await screen.findByText('历史讲法')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '创作依据' })).toHaveAttribute('aria-expanded', 'true')
    expect(signal?.aborted).toBe(true)
    await act(async () => resolveOld(response('/api/drafts/3/history/generation:9?view=thinking')))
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
    await user.click(screen.getByRole('tab', { name: 'AI思考' }))
    await user.click(await screen.findByRole('button', { name: /引用原句/ }))
    await user.click(await screen.findByRole('button', { name: '定位原句' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('稿件已修改')
    expect(screen.getByRole('tab', { name: 'AI思考' })).toHaveAttribute('aria-selected', 'true')
    expect(api.mock.calls.some(([, init]) => init?.method && init.method !== 'GET')).toBe(false)
  })

  it('手写稿暂无记录也保留入口，只有主动点击讨论才可发起任务', async () => {
    api.mockImplementation(async (path) => {
      if (path.endsWith('/history')) return { draft_id: 3, items: [], active_key: null }
      if (path.endsWith('/generation-runs/latest')) throw Object.assign(new Error('暂无创作过程'), { status: 404 })
      return response(path)
    })
    const user = setup()
    await user.click(await screen.findByRole('tab', { name: 'AI思考' }))
    expect(await screen.findByText('这篇文案还没有创作记录')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '讨论' })).toBeEnabled()
    expect(api.mock.calls.some(([path, init]) => path.includes('/history/') || init?.method === 'POST')).toBe(false)
  })

  it('普通稿无需联网时解释原因，不误报候选缺失或历史未核验', async () => {
    api.mockImplementation(async (path) => {
      if (path.includes('view=thinking')) {
        const entry = response(path) as { data: { sources: unknown } }
        entry.data.sources = {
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
        return entry
      }
      return response(path)
    })
    const user = setup()
    await user.click(await screen.findByRole('tab', { name: 'AI思考' }))
    expect(await screen.findByText(/本次无需联网/)).toBeInTheDocument()
    expect(screen.queryByText(/候选未完整记录|历史未记录核验结果/)).toBeNull()
    expect(screen.getByText('本次选定讲法')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^讨论$|重新讨论/ })).toBeNull()
  })

  it('历史轮次只读，无法唯一定位时保留原句和原因', async () => {
    api.mockImplementation(async (path) => {
      if (path.includes('view=thinking')) {
        const entry = response(path) as { data: { sources: unknown } }
        entry.data.sources = {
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
        return entry
      }
      return response(path)
    })
    const user = setup()
    await user.click(await screen.findByRole('button', { name: '查看AI思考' }))
    await user.click(await screen.findByRole('button', { name: /引用原句/ }))
    expect(await screen.findByText('相同语句')).toBeInTheDocument()
    expect(screen.getByText('有多处相同原句')).toBeInTheDocument()
    expect(screen.getByText('之前的封面')).toBeInTheDocument()
    expect(screen.getByText('稿件已修改')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '定位原句' })).toBeNull()
  })

  it('折叠、筛选和阅读位置仅在本轮恢复，轮询与切页不互相覆盖', async () => {
    const user = setup()
    await user.click(await screen.findByRole('button', { name: '查看AI思考' }))
    const viewport = await screen.findByRole('region', { name: '记录内容' })
    await user.click(screen.getByRole('button', { name: '创作依据' }))
    await user.click(screen.getByRole('button', { name: /全部候选/ }))
    await user.click(screen.getByRole('button', { name: /帖子甲/ }))
    await user.click(screen.getByRole('button', { name: '质量检查' }))
    viewport.scrollTop = 93
    await user.selectOptions(screen.getByLabelText('创作记录'), legacy.record_key)
    expect(await screen.findByText('历史讲法')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '创作依据' })).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('button', { name: '质量检查' })).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('region', { name: '记录内容' }).scrollTop).toBe(0)
    await user.selectOptions(screen.getByLabelText('创作记录'), current.record_key)
    expect(await screen.findByText('帖子乙')).toBeInTheDocument()
    expect(screen.getByRole('region', { name: '记录内容' }).scrollTop).toBe(93)
    await user.click(screen.getByRole('tab', { name: '版本' }))
    await user.click(screen.getByRole('tab', { name: 'AI思考' }))
    expect(await screen.findByRole('button', { name: '创作依据' })).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByRole('button', { name: '质量检查' })).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByRole('button', { name: /全部候选/ })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: /帖子甲/ })).toHaveAttribute('aria-expanded', 'true')
    expect(
      api.mock.calls.filter(([path]) => path.includes('/history/')).every(([path]) => path.endsWith('?view=thinking'))
    ).toBe(true)
  })

  it.each([
    { start: 375, end: 375, pending: true },
    { start: 376, end: 500, pending: false },
    { start: 1000, end: 1000, pending: true }
  ])('过程末尾 24px 内跟随，阅读依据或质量报告时不跳动 ($start)', async ({ start, end, pending }) => {
    let updated = false
    const running = { ...current, status: 'running', stage: 'writing' }
    api.mockImplementation(async (path) => {
      if (path.endsWith('/history')) return { draft_id: 3, items: [legacy, running], active_key: current.record_key }
      if (path.endsWith('view=thinking')) {
        const detail = response(path) as { record: unknown; data: { discussion: { steps: unknown[] } } }
        detail.record = running
        if (updated) detail.data.discussion.steps.push({ kind: 'note', status: 'completed', text: '新记录' })
        return detail
      }
      return response(path)
    })
    const user = setup()
    await user.click(await screen.findByRole('tab', { name: 'AI思考' }))
    const region = await screen.findByRole('region', { name: '记录内容' })
    expect(screen.getByLabelText('创作记录')).toHaveValue(current.record_key)
    expect(region.scrollTop).toBe(0)
    Object.defineProperties(region, { scrollHeight: { value: 1400 }, clientHeight: { value: 400 } })
    const process = screen.getByRole('button', { name: 'AI 创作过程' }).parentElement!
    Object.defineProperties(process, { offsetTop: { value: 500 }, offsetHeight: { get: () => (updated ? 400 : 300) } })
    region.scrollTop = start
    region.scrollTo = vi.fn()
    act(() => {
      region.dispatchEvent(new Event('scroll'))
      updated = true
      vi.mocked(subscribeEvents).mock.calls.at(-1)?.[0]({
        type: 'task.update',
        data: { id: 4, status: 'running', payload: { draft_id: 3 } }
      })
    })
    await waitFor(() => expect(process).toHaveTextContent('新记录'))
    expect(region.scrollTop).toBe(end)
    if (pending) {
      await user.click(screen.getByRole('button', { name: /有新消息/ }))
      expect(region.scrollTo).toHaveBeenCalledWith(expect.objectContaining({ top: 500 }))
    } else expect(screen.queryByRole('button', { name: /有新消息/ })).toBeNull()
  })

  it('同文多轮只允许最新稿操作，点击定位在编辑页选中原句且不发起写入', async () => {
    const { old } = reviewedDraft()
    const user = setup()
    await user.click(await screen.findByRole('button', { name: '查看AI思考' }))
    const select = await screen.findByLabelText('创作记录')
    await user.selectOptions(select, old.record_key)
    expect(await screen.findByText('旧稿建议')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /采用这处|定位原句|仅替换这句/ })).toBeNull()
    await user.selectOptions(select, current.record_key)
    await user.click(await screen.findByRole('button', { name: '定位原句' }))
    const body = await screen.findByRole<HTMLTextAreaElement>('textbox', { name: '正文' })
    await waitFor(() => expect([body.selectionStart, body.selectionEnd]).toEqual([0, 2]))
    expect(api.mock.calls.some(([, init]) => init?.method === 'POST' || init?.method === 'PATCH')).toBe(false)
  })

  it('定位前重读当前运行与修订标识，更新过的同文稿不能冒用原句', async () => {
    const { saved, run } = reviewedDraft()
    const user = setup()
    await user.click(await screen.findByRole('button', { name: '查看AI思考' }))
    const locate = await screen.findByRole('button', { name: '定位原句' })
    saved.edit_revision = 'r2'
    await user.click(locate)
    expect(await screen.findByRole('alert')).toHaveTextContent('已变化')
    saved.edit_revision = 'r1'
    run.run_id++
    await user.click(locate)
    expect(await screen.findByRole('alert')).toHaveTextContent('已变化')
    expect(screen.getByRole('tab', { name: 'AI思考' })).toHaveAttribute('aria-selected', 'true')
  })

  it('旧流程只替换唯一原句，保留本地撤销', async () => {
    const { write } = reviewedDraft('R-283')
    const user = setup()
    await user.click(await screen.findByRole('button', { name: '查看AI思考' }))
    await user.click(await screen.findByRole('button', { name: '仅替换这句' }))
    expect(await screen.findByLabelText('正文')).toHaveValue('这段正文')
    await user.click(screen.getByRole('button', { name: '撤销' }))
    expect(screen.getByLabelText('正文')).toHaveValue('一段正文')
    expect(write).not.toHaveBeenCalled()
  })

  it('连点只采用一次，保留原始下标，写后核对失败也不重复提交', async () => {
    const { write } = reviewedDraft()
    const user = setup()
    await user.click(await screen.findByRole('button', { name: '查看AI思考' }))
    await user.dblClick(await screen.findByRole('button', { name: '采用这处' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('修订已保存')
    expect(screen.getByLabelText('正文')).toHaveValue('这段正文')
    expect(write).toHaveBeenCalledTimes(1)
    const body = api.mock.calls.find(([path]) => path.endsWith('/review-edit'))?.[1]?.body
    expect(JSON.parse(String(body))).toMatchObject({ edit_index: 1, run_id: 9 })
    await user.click(screen.getByRole('tab', { name: 'AI思考' }))
    expect(await screen.findByText('指代更清楚')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /采用这处|仅替换这句/ })).toBeNull()
  })

  it('采用期间切到历史轮次，迟到的结果只更新编辑页，不抢走选择', async () => {
    const { write, old } = reviewedDraft()
    let finish!: (value: unknown) => void
    write.mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve
        })
    )
    const user = setup()
    await user.click(await screen.findByRole('button', { name: '查看AI思考' }))
    await user.click(await screen.findByRole('button', { name: '采用这处' }))
    await user.selectOptions(screen.getByLabelText('创作记录'), old.record_key)
    expect(await screen.findByText('旧稿建议')).toBeInTheDocument()
    await act(async () => finish({ script: '这段正文', version: 2, edit_revision: 'r2', hash: 'new' }))
    expect(screen.getByLabelText('创作记录')).toHaveValue(old.record_key)
    expect(screen.getByRole('tab', { name: 'AI思考' })).toHaveAttribute('aria-selected', 'true')
    await user.click(screen.getByRole('tab', { name: '编辑' }))
    expect(screen.getByLabelText('正文')).toHaveValue('这段正文')
  })

  it('核对原句时博主改变，清除历史详情且不向编辑器写入', async () => {
    let changed = false
    api.mockImplementation(async (path) => {
      if (changed && path === '/api/drafts/3') return { ...draft, creator_id: 8, cover_text: '' }
      return response(path)
    })
    const user = setup()
    await user.click(await screen.findByRole('tab', { name: 'AI思考' }))
    await user.click(await screen.findByRole('button', { name: /引用原句/ }))
    changed = true
    await user.click(screen.getByRole('button', { name: '定位原句' }))
    expect(await screen.findByRole('button', { name: '返回工作台' })).toBeInTheDocument()
    expect(screen.queryByLabelText('创作记录')).toBeNull()
    expect(api.mock.calls.some(([, init]) => init?.method && init.method !== 'GET')).toBe(false)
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
    await user.click(screen.getByRole('button', { name: '保存' }))
    expect(await screen.findByText(/这篇文案已在其他地方更新/)).toBeInTheDocument()
    expect(body.value).toContain('我的改动')
    expect([body.selectionStart, body.selectionEnd]).toEqual([1, 3])
    const writes = () => api.mock.calls.filter(([, opts]) => opts?.method === 'PATCH')
    expect(writes()[0][1]?.headers).toMatchObject({ 'X-Expected-Draft-Revision': 'r1' })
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
      if (options?.method === 'PATCH') return { ...draft, edit_revision: 'r2' }
      if (path.endsWith('/finalize')) return { ok: true, edit_revision: 'r3' }
      return response(path)
    })
    const user = setup()
    await user.type(await screen.findByLabelText('正文'), '新内容')
    await user.click(screen.getByRole('button', { name: '定稿' }))
    await waitFor(() =>
      expect(api.mock.calls.find(([p]) => p.endsWith('/finalize'))?.[1]?.headers).toMatchObject({
        'X-Expected-Draft-Revision': 'r2'
      })
    )
  })
})
