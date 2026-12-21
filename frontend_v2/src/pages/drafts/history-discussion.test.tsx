import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { DiscussionData, HistoryRecord, HistoryStep } from './history'
import { HistoryDiscussion, Revision } from './history-discussion'

function step(kind: string, values: Partial<HistoryStep> = {}): HistoryStep {
  return {
    kind,
    status: 'completed',
    created_at: '2026-12-18T11:30:25',
    actor: null,
    round: null,
    text: null,
    reused_from: null,
    model_label: null,
    ...values
  }
}

function processData(...steps: HistoryStep[]): DiscussionData {
  return { steps, rounds: null, rounds_done: null, degraded: false }
}

const duration = { chars: 268, seconds: 67, met: true, min_chars: 240, missing_chars: 0 }

describe('AI 创作过程速览', () => {
  beforeEach(() => {
    vi.stubGlobal('scrollTo', vi.fn())
  })
  afterEach(() => vi.unstubAllGlobals())

  it('按保存顺序展示时间线，写稿行可见字数和时长，审稿行展开后仅保留时间和摘要', async () => {
    const user = userEvent.setup()
    const data = processData(
      step('pitch', { text: '选定对比演示\n备选讲法 · 先给结论', model_label: '豆包' }),
      step('writing', { text: '这是一篇创作稿。'.repeat(50), model_label: '实际写稿模型' }),
      step('review', {
        model_label: '实际审稿模型',
        review: {
          executed: true,
          logic_passed: false,
          attraction_score: 4,
          edits: [{ quote: '原话', replacement: '改后的写法', reason: '简短一点' }],
          issues: [{ quote: '原话', problem: '缺少证据', fix: '补上依据' }]
        }
      })
    )
    render(<HistoryDiscussion data={{ ...data, duration }} />)
    const rows = screen.getAllByRole('listitem')
    expect(rows).toHaveLength(3)
    expect(rows[0]).toHaveTextContent('构思')
    expect(rows[0]).toHaveTextContent('选定对比演示')
    expect(rows[1]).toHaveTextContent(/写稿.*268 字.*67 秒/)
    expect(rows[1]).toHaveTextContent('实际写稿模型')
    expect(rows[2]).toHaveTextContent('逻辑与事实未通过')
    expect(screen.queryByText(/备选讲法/)).toBeNull()
    expect(screen.queryByText('缺少证据')).toBeNull()
    expect(screen.queryByText(/11:30:25/)).toBeNull()
    await user.click(within(rows[2]).getByRole('button'))
    expect(rows[2]).toHaveTextContent('实际审稿模型')
    expect(rows[2]).toHaveTextContent('已完成')
    expect(rows[2]).not.toHaveTextContent(/原话|缺少证据|补上依据|改后的写法|吸引力/)
    expect(screen.getByText(/11:30:25/)).toBeVisible()
    await user.click(within(rows[1]).getByRole('button'))
    await user.click(screen.getByRole('button', { name: /展开正文/ }))
    expect(screen.getByRole('button', { name: /收起正文/ })).toBeVisible()
  })

  it('仅复核标明沿用，不把步骤完成当成审稿通过', () => {
    render(
      <HistoryDiscussion
        data={processData(
          step('writing', { status: 'reused', text: '保存稿' }),
          step('review', { review: { executed: false, logic_passed: true } })
        )}
      />
    )
    expect(screen.getByText(/沿用/)).toBeVisible()
    expect(screen.getByText('未审稿')).toBeVisible()
    expect(screen.queryByText(/通过/)).toBeNull()
    expect(screen.queryByText(/历史未记录模型/)).toBeNull()
  })

  it('补写对比入口按需展开，明确标注初稿与补写稿各自的时长', async () => {
    const user = userEvent.setup()
    const data = processData(step('writing'), step('expand', { text: '补写稿已选为送审稿' }))
    render(
      <HistoryDiscussion
        data={{ ...data, duration }}
        revision={
          <Revision
            data={{
              state: 'accepted',
              original_script: '短初稿',
              expanded_script: '已补足的脚本',
              original_duration: { ...duration, chars: 220, seconds: 55, missing_chars: 20, met: false },
              expanded_duration: duration
            }}
          />
        }
      />
    )
    expect(screen.queryByText('短初稿')).toBeNull()
    expect(screen.getAllByRole('listitem')[0]).not.toHaveTextContent('268 字')
    await user.click(screen.getByRole('button', { name: /补写稿已选为送审稿/ }))
    expect(screen.getByText('短初稿')).toBeVisible()
    expect(screen.getByText('已补足的脚本')).toBeVisible()
    expect(screen.getByText(/220 字.*55 秒/)).toBeVisible()
    expect(screen.getByText(/268 字.*67 秒/)).toBeVisible()
  })

  it('仅在最后一次已执行审稿显示本轮质量结论，待修改不能仅显示逻辑通过', () => {
    const record: HistoryRecord = {
      record_key: 'generation:5',
      action: 'generate',
      kind: 'generation',
      created_at: null,
      status: 'succeeded',
      quality_passed: true,
      stage: 'done',
      current: true,
      reverted: false,
      has_revision: false
    }
    const data = processData(
      step('review', { review: { executed: true, logic_passed: false } }),
      step('review', { review: { executed: true, logic_passed: true } })
    )
    const quality = { review_step_index: 1, opening_check: null, edit_indices: [] }
    const { rerender } = render(<HistoryDiscussion data={data} record={record} quality={quality} />)
    expect(screen.getAllByRole('listitem')[0]).toHaveTextContent('逻辑与事实未通过')
    expect(screen.getByText('本次审稿通过')).toBeVisible()
    rerender(
      <HistoryDiscussion
        data={data}
        quality={quality}
        record={{ ...record, status: 'needs_review', quality_passed: false }}
      />
    )
    expect(screen.queryByText('本次审稿通过')).toBeNull()
    expect(screen.getAllByRole('listitem')[1]).toHaveTextContent('待修改')
    rerender(<HistoryDiscussion data={data} record={record} quality={{ ...quality, review_step_index: null }} />)
    expect(screen.queryByText('本次审稿通过')).toBeNull()
    rerender(<HistoryDiscussion data={data} record={record} />)
    expect(screen.queryByText('本次审稿通过')).toBeNull()
  })

  it('轮询保留展开的早期步骤，新增的运行步骤不自动展开', async () => {
    const user = userEvent.setup()
    const first = step('pitch', { text: '作者指定讲法\n第一段细节' })
    const { rerender } = render(<HistoryDiscussion data={processData(first)} />)
    await user.click(screen.getByRole('button', { name: /构思/ }))
    rerender(<HistoryDiscussion data={processData(first, step('writing', { status: 'running' }))} />)
    expect(screen.getByText(/第一段细节/)).toBeVisible()
    expect(screen.getByRole('button', { name: /写稿.*进行中/ })).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('历史未记录模型')).toBeNull()
  })

  it('旧版 review 只有逐轮发言时，仍可展开阅读原文', async () => {
    const user = userEvent.setup()
    const data = processData(step('review', { round: 2, text: '旧评审发言\n保留这条详细意见' }))
    render(<HistoryDiscussion data={data} />)
    await user.click(screen.getByRole('button', { name: /独立审稿/ }))
    expect(screen.getByText(/保留这条详细意见/)).toBeVisible()
  })

  it('旧讨论保留轮次、实际模型和中断状态，缺失步骤时不虚构发言', () => {
    const data = processData(
      step('draft', { round: 1, actor: '生成方', model_label: '模型甲', text: '第一轮内容' }),
      step('critique', { round: 1, actor: '评审方', status: 'interrupted' })
    )
    const { rerender } = render(<HistoryDiscussion data={{ ...data, configured: { gen: '配置模型' } }} />)
    const rows = screen.getAllByRole('listitem')
    expect(rows[0]).toHaveTextContent(/第 1 轮.*初稿.*生成方.*模型甲/)
    expect(rows[1]).toHaveTextContent('中断')
    expect(rows[1]).toHaveTextContent('历史未记录模型')
    rerender(<HistoryDiscussion data={processData()} />)
    expect(screen.getByText(/暂无讨论记录/)).toBeVisible()
    expect(screen.queryByRole('listitem')).toBeNull()
  })
})
