import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { apiJson } from '@/api/client'
import DraftsPage from './index'
import type { GenerationRun } from './generation-run-panels'

vi.mock('@/api/client', () => ({ apiJson: vi.fn() }))
vi.mock('./script-editor', () => ({
  ScriptEditor: ({ value, onChange }: { value: string; onChange: (value: string) => void }) => (
    <>
      <div data-testid="script">{value}</div>
      <button onClick={() => onChange('我刚亲手改过的正文')}>模拟手改</button>
    </>
  )
}))
vi.mock('./focus-writer', () => ({ FocusWriter: () => null }))
vi.mock('./draft-meta-form', () => ({
  DraftMetaForm: ({ state }: { state: { title: string; cover_text: string } }) => (
    <div>
      {state.title} · {state.cover_text}
    </div>
  )
}))

function Address() {
  return <output>{useLocation().search}</output>
}

function workbench(url = '/drafts') {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <QueryClientProvider client={new QueryClient()}>
        <Address />
        <DraftsPage />
      </QueryClientProvider>
    </MemoryRouter>
  )
}

const draft = { id: 7, edit_revision: 'r3', title: '跳槽', cover_text: '怎么讲', script: '手改正文', quality: {}, tags: [], source_ref: {} }
const running: GenerationRun = {
  draft_id: 7,
  run_id: 11,
  topic: '跳槽',
  quality_passed: false,
  status: 'running',
  stage: 'pitch',
  stage_label: '构思',
  attempts: { composition_version: 'R-283' }
}

function mockDraft(readRun: () => GenerationRun, exists = true, data = draft, reviewEdit?: () => Promise<unknown>) {
  vi.mocked(apiJson).mockImplementation(async (path) => {
    if (path === '/api/creators/current') return { id: 5 }
    if (path.includes('/api/drafts/7/history')) {
      const record = { record_key: 'generation:11', kind: 'generation', current: true, status: 'succeeded', stage: 'done', quality_passed: true }
      if (path.endsWith('/history')) return { draft_id: 7, items: [record] }
      return {
        draft_id: 7,
        record,
        view: 'thinking',
        data: {
          basis: { author_assets: [], references: [], samples: [], limitations: [], questions: [] },
          sources: { state: 'not_needed', counts: {}, items: [], providers: [] },
          discussion: { steps: [{ kind: 'review', status: 'completed', review: reviewed.review }] },
          quality: { review_step_index: 0, opening_check: null, edit_indices: [0] }
        }
      }
    }
    if (path === '/api/drafts/7/review-edit') return reviewEdit?.()
    if (path === '/api/drafts/generate-async') {
      exists = true
      return { draft_id: 7, task_id: 1, run_id: 11 }
    }
    if (path === '/api/drafts?limit=500') return exists ? [data] : []
    if (path === '/api/drafts/7') return data
    if (path === '/api/drafts/7/generation-runs/latest') return readRun()
    if (path === '/api/drafts/7/debate-status') return {}
    if (path === '/api/videos?limit=500') return { items: [] }
    if (path === '/api/drafts/7/check') return { ok: true, issues: [] }
    return []
  })
}

beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }))
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

const reviewed: GenerationRun = {
  ...running,
  attempts: { composition_version: 'R-284' },
  status: 'succeeded',
  stage: 'done',
  quality_passed: true,
  current: true,
  can_review: true,
  can_apply_edit: true,
  base_hash: 'original',
  base_version: 3,
  undo_version_id: null,
  review: { executed: true, edits: [{ quote: '手改', replacement: '更清楚的', reason: '明确先后顺序' }] }
}

it('applies the server-verified edit once, invalidates the score, and undoes with the new version', async () => {
  let run = reviewed
  mockDraft(
    () => run,
    true,
    draft,
    async () => {
      const applying = run === reviewed
      run = {
        ...reviewed,
        current: false,
        can_apply_edit: false,
        quality_passed: false,
        base_hash: applying ? 'edited' : 'restored',
        base_version: applying ? 4 : 5,
        undo_version_id: applying ? 21 : null
      }
      return {
        edit_revision: applying ? 'r4' : 'r5',
        version_id: applying ? 21 : 22,
        version: run.base_version,
        hash: run.base_hash,
        quality_passed: false,
        script: applying ? '更清楚的正文' : '手改正文'
      }
    }
  )
  workbench('/drafts?id=7')
  fireEvent.click(await screen.findByText('查看AI思考'))
  fireEvent.click(await screen.findByText('采用这处'))
  expect(await screen.findByText('更清楚的正文')).toBeInTheDocument()
  expect(screen.getByRole('tab', { name: '编辑' })).toHaveAttribute('aria-selected', 'true')
  expect(screen.queryByText('质量通过')).not.toBeInTheDocument()
  expect(screen.queryByText('采用这处')).not.toBeInTheDocument()
  const url = '/api/drafts/7/review-edit'
  expect(apiJson).toHaveBeenCalledWith(url, {
    method: 'POST',
    headers: { 'X-Expected-Draft-Revision': 'r3' },
    body: JSON.stringify({ run_id: 11, base_version: 3, base_hash: 'original', edit_index: 0 })
  })
  const undo = await screen.findByText('撤销')
  expect(screen.queryByText('重新生成')).not.toBeInTheDocument()
  fireEvent.click(undo)
  await waitFor(() => expect(screen.getByTestId('script')).toHaveTextContent('手改正文'))
  expect(screen.queryByText('质量通过')).not.toBeInTheDocument()
  expect(screen.queryByText('采用这处')).not.toBeInTheDocument()
  expect(screen.queryByText('撤销')).not.toBeInTheDocument()
  expect(apiJson).toHaveBeenCalledWith(url, {
    method: 'POST',
    headers: { 'X-Expected-Draft-Revision': 'r4' },
    body: JSON.stringify({ run_id: 11, base_version: 4, base_hash: 'edited', undo_version_id: 21 })
  })
  expect(vi.mocked(apiJson).mock.calls.some(([, opts]) => opts?.method === 'PATCH')).toBe(false)
  fireEvent.click(screen.getByText('查看AI思考'))
  expect(await screen.findByText(/当前稿需复核/)).toBeInTheDocument()
  expect(screen.queryByText('采用这处')).not.toBeInTheDocument()
  fireEvent.mouseDown(screen.getByRole('tab', { name: '编辑' }), { button: 0 })
  fireEvent.click(screen.getByText('仅复核'))
  await waitFor(() =>
    expect(apiJson).toHaveBeenCalledWith('/api/drafts/7/rework', { method: 'POST', headers: { 'X-Expected-Draft-Revision': 'r5' }, body: '{"review_only":true}' })
  )
})

it('keeps old advice read-only after a server conflict and never sends the editor text', async () => {
  mockDraft(
    () => reviewed,
    true,
    draft,
    async () => {
      throw Object.assign(new Error('版本不符'), { status: 409 })
    }
  )
  workbench('/drafts?id=7')
  fireEvent.click(await screen.findByText('查看AI思考'))
  fireEvent.click(await screen.findByText('采用这处'))
  await waitFor(() => expect(screen.getByRole('region', { name: '记录内容' })).toHaveTextContent('未覆盖'))
  expect(screen.queryByText('采用这处')).not.toBeInTheDocument()
  fireEvent.mouseDown(screen.getByRole('tab', { name: '编辑' }), { button: 0 })
  expect(screen.getByTestId('script')).toHaveTextContent('手改正文')
  expect(screen.queryByText('采用这处')).not.toBeInTheDocument()
  expect(screen.queryByText('质量通过')).not.toBeInTheDocument()
  expect(vi.mocked(apiJson).mock.calls.some(([, opts]) => opts?.method === 'PATCH')).toBe(false)
})

it('protects author edits when a review-edit response arrives late and blocks extra submissions', async () => {
  let finish!: (value: unknown) => void
  const pending = new Promise((resolve) => {
    finish = resolve
  })
  mockDraft(
    () => reviewed,
    true,
    draft,
    () => pending
  )
  workbench('/drafts?id=7')
  fireEvent.click(await screen.findByText('查看AI思考'))
  const apply = await screen.findByText('采用这处')
  fireEvent.click(apply)
  expect(apply).toBeDisabled()
  fireEvent.mouseDown(screen.getByRole('tab', { name: '编辑' }), { button: 0 })
  fireEvent.click(screen.getByText('模拟手改'))
  finish({ version_id: 21, version: 4, hash: 'edited', script: '迟到的正文', quality_passed: false })
  expect(await screen.findByText(/保留.*手改/)).toBeInTheDocument()
  expect(screen.getByTestId('script')).toHaveTextContent('我刚亲手改过的正文')
  expect(screen.queryByText('采用这处')).not.toBeInTheDocument()
  expect(screen.queryByText('质量通过')).not.toBeInTheDocument()
})

it('submits just the typed topic and opens the returned draft even before the list has caught up', async () => {
  mockDraft(() => running, false, { ...draft, script: '（正在整理创作思路…）' })
  workbench()
  fireEvent.click(screen.getByRole('button', { name: '按题写稿' }))
  const generate = screen.getByRole('button', { name: '生成' })
  expect(generate).toBeDisabled()
  fireEvent.change(screen.getByLabelText('题目'), { target: { value: '  跳槽  ' } })
  fireEvent.click(generate)
  expect(apiJson).toHaveBeenCalledWith('/api/drafts/generate-async', { method: 'POST', body: '{"topic":"跳槽"}' })
  expect(await screen.findByText('构思')).toBeInTheDocument()
  expect(screen.getByTestId('script')).toBeEmptyDOMElement()
  expect(screen.getByText('?id=7')).toBeInTheDocument()
})

it('keeps the saved body accessible on a failed pitch and retries without changing the author’s input', async () => {
  mockDraft(() => ({ ...running, status: 'failed', stage_label: '构思讲法', error: '服务异常' }))
  workbench('/drafts?id=7')
  expect(await screen.findByText(/构思讲法失败.*服务异常/)).toBeInTheDocument()
  expect(screen.getByTestId('script')).toHaveTextContent('手改正文')
  expect(screen.queryByText('脚本体检')).not.toBeInTheDocument()
  fireEvent.click(screen.getByText('重试'))
  await waitFor(() =>
    expect(apiJson).toHaveBeenCalledWith('/api/drafts/7/rework', {
      method: 'POST',
      headers: { 'X-Expected-Draft-Revision': 'r3' },
      body: '{"retry":true}'
    })
  )
})

it('restores an in-flight pitch after refresh, polls to review failure and preserves edits when applying or undoing a candidate', async () => {
  let run = running
  mockDraft(() => run)
  workbench('/drafts?id=7')
  expect(await screen.findByText('构思')).toBeInTheDocument()
  expect(screen.queryByText('未通过')).not.toBeInTheDocument()
  run = {
    ...running,
    status: 'failed',
    stage: 'review',
    stage_label: '核实成稿',
    error: '审稿超时',
    candidate: { title: '', cover_text: '', script: '另写的正文' }
  }
  await waitFor(() => expect(screen.getByText('重试审稿')).toBeInTheDocument(), { timeout: 4500 })
  expect(screen.getByTestId('script')).toHaveTextContent('手改正文')
  fireEvent.click(screen.getByText('将候选稿放入编辑器'))
  expect(screen.getByTestId('script')).toHaveTextContent('另写的正文')
  expect(screen.getByText('跳槽 · 怎么讲')).toBeInTheDocument()
  fireEvent.click(screen.getByText('撤销'))
  expect(screen.getByTestId('script')).toHaveTextContent('手改正文')
  fireEvent.click(screen.getByText('重试审稿'))
  await waitFor(() =>
    expect(apiJson).toHaveBeenCalledWith('/api/drafts/7/rework', {
      method: 'POST',
      headers: { 'X-Expected-Draft-Revision': 'r3' },
      body: '{"retry":true}'
    })
  )
}, 8000)
