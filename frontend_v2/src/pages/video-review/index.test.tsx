import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { apiJson } from '@/api/client'
import VideoReviewPage from './index'

vi.mock('@/api/client', () => ({ apiJson: vi.fn() }))
vi.mock('@/pages/dashboard/post-analysis', () => ({ PostAnalysis: () => <div>作品概况</div> }))

const action = '合并开场两句，保留具体例子。'
const review = {
  id: 32,
  post: { post_id: 99, title: '开场演示' },
  data_time: '2026-12-17',
  comparison: { count: 0 },
  warnings: [],
  findings: [],
  advices: [],
  metrics: [],
  recommendations: { primary: null, backups: [], follow_ups: [] },
  new_topics: [],
  charts: { retention: { points: [], reliable: false } },
  evidence_review: {
    sources: [],
    segments: [],
    text_ranges: [],
    experiment: { action, target_metric: 'plays', observation: '两句可能重复' }
  }
}
const request = vi.mocked(apiJson)
beforeEach(() => {
  request.mockReset()
})
function open(running = false) {
  let loading = running
  request.mockImplementation(async (url) => {
    if (url.startsWith('/api/douyin-review/videos'))
      return { items: [{ post_id: 99 }], account: { id: 1, nickname: '作者' } }
    if (url.startsWith('/api/douyin-review/references')) return { items: [] }
    if (url.startsWith('/api/douyin-dashboard/works/')) return {}
    if (url.endsWith('latest-review')) return { review, running_task_id: loading ? 22 : null }
    if (url.endsWith('/analyze')) return { review, reused: true }
    if (url === '/api/tasks/22') {
      loading = false
      return { id: 22, status: 'done' }
    }
    if (url === '/api/drafts/generate-async') return { task_id: 78, draft_id: 56 }
    throw new Error('未知地址 ' + url)
  })
  render(
    <MemoryRouter>
      <Routes>
        <Route path="/" element={<VideoReviewPage />} />
        <Route path="/drafts" element={<div>脚本工作台</div>} />
      </Routes>
    </MemoryRouter>
  )
}
describe('视频复盘主页面', () => {
  it('已有数据分析只发一次请求，不默认刷新、转写或调用媒体', async () => {
    open()
    fireEvent.click(await screen.findByText('使用已有数据分析'))
    await waitFor(() => expect(screen.getByText('使用已有数据分析')).toBeEnabled())
    const posts = request.mock.calls.filter(([, init]) => init?.method === 'POST')
    expect(posts).toHaveLength(1)
    expect(posts[0][0]).toBe('/api/douyin-review/analyze')
    expect(JSON.parse(String(posts[0][1]?.body))).toEqual({ post_id: 99, refresh: false })
  })
  it('恢复任务后主动加载最新报告，避免重新提交分析', async () => {
    open(true)
    await waitFor(() => expect(request.mock.calls.filter(([url]) => url.endsWith('latest-review'))).toHaveLength(2))
    expect(request.mock.calls.some(([url]) => url === '/api/tasks/22')).toBe(true)
    expect(request.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false)
  })
  it('生成草稿携带复盘编号和唯一改法，不在浏览器拼接证据', async () => {
    open()
    fireEvent.click(await screen.findByText('用这条改法写脚本'))
    expect(await screen.findByText('脚本工作台')).toBeInTheDocument()
    const draft = request.mock.calls.find(([url]) => url === '/api/drafts/generate-async')
    expect(JSON.parse(String(draft?.[1]?.body)).origin).toEqual({
      kind: 'review',
      source_id: '32',
      angle: action,
      experiment: action
    })
  })
})
