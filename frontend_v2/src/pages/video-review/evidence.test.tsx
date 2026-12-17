import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { EvidencePanel } from './evidence'
import { apiJson } from '@/api/client'
import type { Review } from './types'

vi.mock('@/api/client', () => ({ apiJson: vi.fn() }))

const data = {
  id: 32,
  post: { post_id: 99 },
  warnings: [],
  local_video_url: '/media/videos/test.mp4',
  metrics: [],
  comparison: { count: 2 },
  charts: { retention: { historical: true, data_at: '2026-11-30', plays: 815009 } },
  evidence_review: {
    text_length: 120,
    text_ranges: [{ start: 0, end: 120 }],
    sources: [{ kind: 'text', status: 'done', model: 'DeepSeek' }],
    segments: [
      {
        id: '2000-6000',
        kind: 'drop',
        start_ms: 2000,
        end_ms: 6000,
        preview_start_ms: 0,
        preview_end_ms: 8000,
        current_start: 0.7283,
        current_end: 0.433,
        reference_start: 0.7139,
        reference_end: 0.4603,
        drop_pp: 29.53,
        reference_drop_pp: 25.36,
        delta_pp: 4.17,
        precision: 'sentence',
        sentences: [{ id: 'line:2', text: '下一句话', start_ms: 3325, end_ms: 6090, role: 'inside' }],
        local_marks: [],
        media: [],
        measured: '1',
        frame_ms: [0, 4000],
        audio_allowed: true
      }
    ]
  }
} as unknown as Review

beforeEach(() => {
  vi.mocked(apiJson).mockReset()
})

function open(report: Review = data, reload = vi.fn()) {
  render(
    <MemoryRouter>
      <EvidencePanel review={report} reload={reload} adopt={vi.fn()} adopting={false} />
    </MemoryRouter>
  )
}
describe('视频复盘证据', () => {
  it('区分历史曲线与最新数据，分开标注文本和音画', () => {
    open()
    expect(screen.getByText(/历史曲线.*2026-11-30.*815,009/)).toBeInTheDocument()
    expect(screen.getByText(/多跌 4.17 个百分点/)).toBeInTheDocument()
    expect(screen.getByText('3.325 秒')).toBeInTheDocument()
    expect(screen.getByText(/未看画面/)).toBeInTheDocument()
    expect(screen.getByText(/未听原声/)).toBeInTheDocument()
    expect(apiJson).not.toHaveBeenCalled()
  })
  it('取消授权只请求预览，未就绪的媒体不可勾选', async () => {
    const request = vi.mocked(apiJson)
    const preview = {
      provider: 'kimi',
      model: 'kimi-k2.6',
      range: [0, 8000],
      enabled: { image: true, audio: false },
      frame_count: 2,
      confirmation: 'ok',
      modalities: ['image']
    }
    request.mockResolvedValueOnce({ ...preview, modalities: [] }).mockResolvedValueOnce(preview)
    open()
    fireEvent.click(screen.getByRole('button', { name: '分析这一段' }))
    expect(await screen.findByLabelText('原声')).toBeDisabled()
    fireEvent.click(screen.getByLabelText('画面'))
    expect(await screen.findByText(/2 张静帧/)).toBeInTheDocument()
    fireEvent.click(screen.getByText('取消'))
    expect(request.mock.calls.every(([, config]) => JSON.parse(String(config?.body)).preview_only)).toBe(true)
  })

  it('只在确认后发送所选范围，轮询完成后刷新原作品', async () => {
    const request = vi.mocked(apiJson)
    const reload = vi.fn()
    const scope = {
      provider: 'kimi',
      model: 'kimi-k2.6',
      range: [0, 8000],
      enabled: { image: true, audio: false },
      frame_count: 0,
      modalities: [],
      confirmation: 'preview'
    }
    request
      .mockResolvedValueOnce(scope)
      .mockResolvedValueOnce({
        ...scope,
        frame_count: 2,
        frame_ms: [0, 4000],
        modalities: ['image'],
        confirmation: 'frame-approval'
      })
      .mockResolvedValueOnce({ task_id: 7 })
      .mockResolvedValueOnce({ id: 7, status: 'done' })
    open(data, reload)
    fireEvent.click(screen.getByText('分析这一段'))
    expect(await screen.findByLabelText('画面')).not.toBeChecked()
    expect(screen.getByText('确认发送所选内容')).toBeDisabled()
    fireEvent.click(screen.getByLabelText('画面'))
    expect(await screen.findByText(/2 张静帧.*0 秒、4 秒/)).toBeInTheDocument()
    expect(request).toHaveBeenCalledTimes(2)
    fireEvent.click(screen.getByText('确认发送所选内容'))
    await waitFor(() => expect(reload).toHaveBeenCalledWith(99))
    expect(JSON.parse(String(request.mock.calls[2][1]?.body))).toEqual({
      modalities: ['image'],
      preview_only: false,
      confirmation: 'frame-approval'
    })
    expect(request.mock.calls[3][0]).toBe('/api/tasks/7')
  })
  it('仅文字能力时提示设置，两个发送选项都不可用', async () => {
    vi.mocked(apiJson).mockResolvedValueOnce({
      provider: 'deepseek',
      model: 'text',
      range: [0, 8000],
      enabled: { image: false, audio: false },
      modalities: []
    })
    open()
    fireEvent.click(screen.getByText('分析这一段'))
    expect(await screen.findByRole('link', { name: 'AI 设置' })).toHaveAttribute('href', '/prompts')
    expect(screen.getByLabelText('原声')).toBeDisabled()
    expect(screen.getByLabelText('画面')).toBeDisabled()
    expect(screen.getByText('确认发送所选内容')).toBeDisabled()
  })
  it('恢复片段任务只查询原任务，不自动补发授权', async () => {
    const reload = vi.fn()
    vi.mocked(apiJson).mockResolvedValueOnce({ id: 42, status: 'done' })
    open({ ...data, segment_tasks: [{ segment_id: '2000-6000', id: 42, progress: 55, note: '核对画面' }] }, reload)
    expect(screen.getByText('核对画面')).toBeInTheDocument()
    await waitFor(() => expect(reload).toHaveBeenCalledWith(99))
    expect(apiJson).toHaveBeenCalledTimes(1)
    expect(vi.mocked(apiJson).mock.calls[0][0]).toBe('/api/tasks/42')
  })
  it('对缓存的原声只显示实际听过的片段，保留未看画面提示', async () => {
    const report = structuredClone(data)
    report.evidence_review!.segments[0].media.push({
      kind: 'audio',
      frame_ms: [],
      start_ms: 0,
      end_ms: 8000,
      source: { kind: 'audio', status: 'done', model: '音频模型', processed_at: '2026-11-30', reused: true },
      observations: [{ start_ms: 1000, end_ms: 3000, observation: '听到短促提示音' }]
    })
    open(report)
    expect(screen.getByText(/已听 · 0–8 秒/)).toBeInTheDocument()
    expect(screen.getByText(/未看画面/)).toBeInTheDocument()
    expect(screen.getByText(/音频模型.*已复用/)).toBeInTheDocument()
    expect(apiJson).not.toHaveBeenCalled()
  })
})
