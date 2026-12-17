import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { apiJson } from '@/api/client'
import DraftsPage from './index'
import type { GenerationRun } from './generation-run-panels'

vi.mock('@/api/client', () => ({ apiJson: vi.fn() }))
vi.mock('./script-editor', () => ({
  ScriptEditor: ({ value }: { value: string }) => <div data-testid="script">{value}</div>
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

const draft = { id: 7, title: '跳槽', cover_text: '怎么讲', script: '手改正文', quality: {}, tags: [], source_ref: {} }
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

function mockDraft(readRun: () => GenerationRun, exists = true, data = draft) {
  vi.mocked(apiJson).mockImplementation(async (path) => {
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
      body: '{"retry":true}'
    })
  )
}, 8000)
