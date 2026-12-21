import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { SourcesData } from './history'
import { HistorySources } from './history-sources'
import { ReadingContext } from './history-reading'

function sources(): SourcesData {
  return {
    state: 'ready',
    mode: 'cache',
    complete: true,
    partial: true,
    reused_from: null,
    providers: [
      { provider: 'doubao', query: '拍摄时的视线', state: 'ok', cached: true, raw_count: 7, kept_count: 5 },
      { provider: 'deepseek', query: null, state: 'timeout', cached: false, raw_count: null, kept_count: null }
    ],
    counts: { candidate: 5, selected: 2, cited: 1 },
    citation_state: 'confirmed',
    items: Array.from({ length: 5 }, (_, i) => ({
      id: String(i),
      title: '来源' + i,
      url: i ? 'javascript:alert(1)' : 'https://example.org/post',
      site: '影像手记',
      date: '2026-12-18',
      providers: ['doubao'],
      selected: i < 2,
      cited: i === 0,
      reason: i < 2 ? '适合实际演示' : '',
      summary: '镜头高度建议',
      quotes: i ? [] : [{ field: 'script', text: '直视镜头。', location: 'unique' }]
    }))
  }
}

describe('联网搜索速览', () => {
  it('仅在当前记录内筛选，默认引用，再展示入选和全部候选，轮询保留手选范围', async () => {
    const user = userEvent.setup()
    const data = sources()
    const { rerender } = render(<HistorySources data={data} current onLocate={vi.fn()} />)
    expect(screen.getByRole('button', { name: /已引用 1/, pressed: true })).toBeVisible()
    expect(screen.getAllByRole('article')).toHaveLength(1)
    expect(screen.getByText(/部分渠道/)).toBeVisible()
    expect(screen.queryByText('镜头高度建议')).toBeNull()
    await user.click(screen.getByRole('button', { name: /已入选 2/ }))
    expect(screen.getAllByRole('article')).toHaveLength(2)
    expect(screen.getByText(/入选，未引用/)).toBeVisible()
    await user.click(screen.getByRole('button', { name: /全部候选 5/ }))
    rerender(<HistorySources data={sources()} current onLocate={vi.fn()} />)
    expect(screen.getAllByRole('article')).toHaveLength(5)
    expect(screen.getByRole('button', { name: /全部候选 5/, pressed: true })).toBeVisible()
    await user.click(screen.getByRole('button', { name: /来源2/ }))
    expect(screen.queryByRole('link')).toBeNull()
    expect(screen.getByText('未记录可打开的原文链接')).toBeVisible()
  })

  it('搜索词与来源分开查看，原句定位不折叠内容，保留安全链接和失败说明', async () => {
    const user = userEvent.setup()
    const data = sources()
    const locate = vi.fn().mockResolvedValue('正文尚未保存')
    render(<HistorySources data={data} current onLocate={locate} />)
    expect(screen.queryByText(/拍摄时的视线/)).toBeNull()
    expect(screen.queryByRole('button', { name: '定位原句' })).toBeNull()
    await user.click(screen.getByRole('button', { name: /搜索词与渠道/ }))
    expect(screen.getByText(/拍摄时的视线/)).toBeVisible()
    expect(screen.getByText(/豆包.*缓存.*返回 7.*筛选后 5/)).toBeVisible()
    expect(screen.getByText(/DeepSeek.*超时/)).toBeVisible()
    await user.click(screen.getByRole('button', { name: /引用原句/ }))
    const row = within(screen.getByRole('article'))
    expect(row.getByText('直视镜头。')).toBeVisible()
    expect(row.getByText(/适合实际演示/)).toBeVisible()
    expect(row.getByRole('link', { name: '查看原文' })).toHaveAttribute('rel', 'noopener noreferrer')
    await user.click(row.getByRole('button', { name: '定位原句' }))
    expect(locate).toHaveBeenCalledWith('0', data.items[0].quotes[0])
    expect(await row.findByRole('alert')).toHaveTextContent('正文尚未保存')
    expect(row.getByRole('button', { name: /引用原句/ })).toHaveAttribute('aria-expanded', 'true')
  })

  it('待核实时不把引用标记当成结论，默认入选，缺少入选时回落到留存的候选', () => {
    const data = sources()
    data.citation_state = 'pending'
    data.counts.cited = null
    const { rerender } = render(<HistorySources data={data} current onLocate={vi.fn()} />)
    expect(screen.getByRole('button', { name: /已入选 2/, pressed: true })).toBeVisible()
    expect(screen.getByRole('button', { name: /已引用 待核实/ })).toBeVisible()
    expect(screen.queryByText('引用原句')).toBeNull()
    expect(screen.queryByText(/入选，未引用/)).toBeNull()
    rerender(
      <HistorySources
        current={null}
        onLocate={vi.fn()}
        data={{
          ...data,
          complete: false,
          citation_state: 'unknown',
          items: data.items.slice(2),
          counts: { candidate: null, selected: null, cited: null }
        }}
      />
    )
    expect(screen.getByRole('button', { name: /已记录资料 未记录/, pressed: true })).toBeVisible()
    expect(screen.getAllByRole('article')).toHaveLength(3)
  })

  it('初稿引用仍可查看，不能跳转定位', async () => {
    const user = userEvent.setup()
    const data = sources()
    data.citation_state = 'initial'
    render(<HistorySources data={data} current onLocate={vi.fn()} />)
    expect(screen.getByRole('button', { name: /初稿引用 1/, pressed: true })).toBeVisible()
    await user.click(screen.getByRole('button', { name: /引用原句/ }))
    expect(screen.getByText('直视镜头。')).toBeVisible()
    expect(screen.queryByRole('button', { name: '定位原句' })).toBeNull()
  })

  it('沿用的检索只读展示，切回同轮时保留来源和渠道详情，其他轮次从初值开始', async () => {
    const user = userEvent.setup()
    const data = sources()
    data.mode = 'reuse'
    const saved = { fields: new Map<string, unknown>() }
    function panel(key: string, fields = saved) {
      return (
        <ReadingContext.Provider key={key} value={fields}>
          <HistorySources data={data} current={false} onLocate={vi.fn()} />
        </ReadingContext.Provider>
      )
    }
    const { rerender } = render(panel('a'))
    await user.click(screen.getByRole('button', { name: /已入选 2/ }))
    await user.click(screen.getByRole('button', { name: /搜索词与渠道/ }))
    await user.click(screen.getByRole('button', { name: /引用原句/ }))
    expect(screen.getByText('稿件已修改')).toBeVisible()
    expect(screen.queryByRole('button', { name: '定位原句' })).toBeNull()
    rerender(panel('b', { fields: new Map() }))
    expect(screen.queryByText('直视镜头。')).toBeNull()
    expect(screen.queryByText('沿用上次资料')).toBeNull()
    rerender(panel('a'))
    expect(screen.getByRole('button', { name: /已入选 2/, pressed: true })).toBeVisible()
    expect(screen.getByText('直视镜头。')).toBeVisible()
    expect(screen.getByText('沿用上次资料')).toBeVisible()
  })

  it('有入选但确认没有引用时显示零并回落到入选资料', () => {
    const data = sources()
    data.counts.cited = 0
    data.items[0].cited = false
    render(<HistorySources data={data} current={null} onLocate={vi.fn()} />)
    expect(screen.getByRole('button', { name: /已引用 0/ })).toBeVisible()
    expect(screen.getByRole('button', { name: /已入选 2/, pressed: true })).toBeVisible()
    expect(screen.getAllByRole('article')).toHaveLength(2)
  })

  it('部分渠道超时但其他渠道也无结果时，不声称保留了可用资料', () => {
    const data = sources()
    data.state = 'empty'
    data.items = []
    data.providers[0].state = 'empty'
    render(<HistorySources data={data} current={null} onLocate={vi.fn()} />)
    expect(screen.getByText('搜索未返回结果')).toBeVisible()
    expect(screen.queryByText(/已保留其他结果/)).toBeNull()
    expect(screen.queryByRole('group', { name: '筛选搜索结果' })).toBeNull()
  })

  it.each(['disabled', 'empty', 'failed', 'not_needed', 'unknown'] as const)(
    '无资料时只显示 %s 状态和原因',
    (state) => {
      render(
        <HistorySources
          data={{ ...sources(), state, items: [], providers: [], partial: false, notice: '本次没有可展示的网页' }}
          current={null}
          onLocate={vi.fn()}
        />
      )
      expect(screen.getByText('本次没有可展示的网页')).toBeVisible()
      expect(screen.queryByRole('button')).toBeNull()
    }
  )
})
