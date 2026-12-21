import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { GenerationReview } from './generation-run-panels'
import { finalReview, type DiscussionData, type HistoryRecord, type HistoryStep, type QualityData } from './history'
import { HistoryQuality, QualityStatus, type QualityActions } from './history-quality'

const record: HistoryRecord = {
  record_key: 'generation:5',
  action: 'generate',
  kind: 'generation',
  created_at: null,
  status: 'succeeded',
  stage: 'done',
  quality_passed: true,
  current: true,
  reverted: false,
  has_revision: false
}

function step(review?: GenerationReview, patch: Partial<HistoryStep> = {}): HistoryStep {
  return {
    kind: 'review',
    actor: '审稿方',
    status: 'completed',
    created_at: '2026-12-18T11:30:25',
    model_label: '审稿模型',
    round: null,
    text: null,
    reused_from: null,
    review,
    ...patch
  }
}

function process(...steps: HistoryStep[]): DiscussionData {
  return { steps, rounds: null, rounds_done: null, degraded: false }
}

const edit = { quote: '今天天气真好。', replacement: '窗外终于放晴了。', reason: '更具体' }
const completed: GenerationReview = {
  executed: true,
  logic_passed: true,
  attraction_score: 4,
  author_score: 5,
  edits: [edit]
}
const discussion = process(step(completed))
const quality: QualityData = { review_step_index: 0, opening_check: null, edit_indices: [1] }
const props = { record, discussion, quality }

function controls(): QualityActions {
  return { busy: false, onLocate: vi.fn().mockResolvedValue(''), onApply: vi.fn() }
}

describe('质量报告与本轮末审', () => {
  it('只认服务器明确标记的有效末审，不以较早报告或其他步骤替代', () => {
    const steps = process(step(completed), step(undefined, { kind: 'note' }))
    expect(finalReview(steps, quality)).toBe(completed)
    expect(finalReview(steps)).toBeUndefined()
    for (const index of [null, -1, 0.5, 1, 77]) {
      expect(finalReview(steps, { ...quality, review_step_index: index })).toBeUndefined()
    }
    expect(finalReview(process(step()), quality)).toBeUndefined()
    expect(finalReview(process(step(completed), step()), quality)).toBeUndefined()
  })

  it('按本轮阶段和末审执行状态判断结果，不能按分数或任务成功推断通过', () => {
    const { container, rerender } = render(<QualityStatus {...props} />)
    expect(container).toHaveTextContent('质量通过')
    rerender(<QualityStatus {...props} notice="当前稿需复核" />)
    expect(container).toHaveTextContent(/当时.*通过|需复核/)
    rerender(<QualityStatus {...props} notice="历史记录，只读" />)
    expect(container).toHaveTextContent(/当时.*通过/)
    for (const [status, stage, expected] of [
      ['queued', 'queued', '排队'],
      ['running', 'writing', '写稿'],
      ['running', 'review', '检查中'],
      ['failed', 'review', '失败'],
      ['interrupted', 'review', '中断'],
      ['needs_input', 'expand', '待补充'],
      ['needs_review', 'done', '待修改']
    ] as const) {
      rerender(<QualityStatus {...props} record={{ ...record, status, stage }} />)
      expect(container).toHaveTextContent(expected)
      expect(container).not.toHaveTextContent('质量通过')
    }
    rerender(<QualityStatus {...props} discussion={process(step({ ...completed, logic_passed: false }))} />)
    expect(container).toHaveTextContent('未通过')
    rerender(<QualityStatus {...props} discussion={process(step({ ...completed, executed: false }))} />)
    expect(container).toHaveTextContent('未执行评审')
    rerender(<QualityStatus {...props} discussion={process(step({ attraction_score: 5 }))} />)
    expect(container).toHaveTextContent('状态未记录')
    rerender(<QualityStatus {...props} discussion={process(step(completed, { status: 'unknown' }))} />)
    expect(container).not.toHaveTextContent('质量通过')
    rerender(<QualityStatus {...props} record={{ ...record, quality_passed: false }} />)
    expect(container).not.toHaveTextContent('质量通过')
  })

  it('显示检查进度、失败原因、未执行与旧讨论空态，保留当前轮的原始开场片段', () => {
    const { container, rerender } = render(
      <HistoryQuality {...props} record={{ ...record, status: 'running', stage: 'review' }} actions={controls()} />
    )
    expect(screen.getByRole('status')).toHaveTextContent(/检查中/)
    expect(screen.queryByRole('button')).toBeNull()
    rerender(
      <HistoryQuality {...props} record={{ ...record, status: 'failed', notice: '本次创作失败，已保留完成的步骤' }} />
    )
    expect(container).toHaveTextContent('本次创作失败，已保留完成的步骤')
    rerender(<HistoryQuality {...props} discussion={process(step({ executed: false, attraction_score: 5 }))} />)
    expect(container).toHaveTextContent('未执行评审')
    expect(container).not.toHaveTextContent(/吸引力|质量通过/)
    rerender(
      <HistoryQuality
        {...props}
        record={{ ...record, kind: 'legacy' }}
        discussion={process(step(undefined, { kind: 'critique', text: '旧版发言' }))}
        quality={{ ...quality, review_step_index: null }}
      />
    )
    expect(container).toHaveTextContent('本次未记录质量检查')
    expect(container).not.toHaveTextContent('旧版发言')
    rerender(
      <HistoryQuality
        {...props}
        discussion={process()}
        quality={{
          ...quality,
          review_step_index: null,
          opening_check: { preview: { text: '旧开头', characters: 3, sample_count: 0 }, warnings: [] }
        }}
      />
    )
    expect(container).toHaveTextContent(/前 5 秒估读.*3 字.*粗估/)
    expect(container).toHaveTextContent('旧开头')
  })

  it('保留四个观看维度的原始顺序、五处核对与评分，硬问题优先，开场提示和改句归属本轮', () => {
    const review = {
      ...completed,
      promise_quote: '承诺原句',
      payoff_quote: '兑现原句',
      angle_quote: '讲法原句',
      experiment_quote: '实验原句',
      answer_quote: '回应原句',
      watch: {
        response: { score: 1, quote: '共鸣原句', reason: '真实困惑' },
        follow: { score: 2, quote: '关注原句', reason: '系列主题' },
        hold: { score: 3, quote: '中段原句', reason: '给出例子' },
        first5: { score: 4, quote: '开场原句', reason: '问题明确' }
      },
      hard_issues: [{ dimension: 'first5', quote: '硬问题原话', problem: '缺少证据', fix: '补上依据' }],
      issues: [{ dimension: '表达', quote: '建议原话', problem: '背景太长', fix: '压缩成一句' }]
    }
    const { container } = render(
      <HistoryQuality
        {...props}
        discussion={process(step(review))}
        notice="历史记录，只读"
        quality={{
          ...quality,
          opening_check: {
            preview: { text: '当时的开头', characters: 5, sample_count: 7 },
            warnings: [{ detail: '开场太长' }]
          }
        }}
      />
    )
    for (const text of [
      '历史记录，只读',
      '逻辑与事实通过',
      '吸引力 4/5',
      '作者感 5/5',
      '前 5 秒估读',
      '5 字',
      '7 条本人',
      '当时的开头',
      '平台预测',
      '承诺原句',
      '兑现原句',
      '讲法原句',
      '实验原句',
      '回应原句',
      '共鸣原句',
      '关注原句',
      '中段原句',
      '开场原句',
      '问题明确',
      '开场太长',
      '硬问题原话',
      '补上依据',
      '建议原话',
      '压缩成一句',
      edit.quote,
      edit.replacement,
      edit.reason
    ])
      expect(container).toHaveTextContent(text)
    expect(container).toHaveTextContent(/五秒留人.*4\/5.*中段推进.*3\/5.*关注理由.*2\/5.*讨论或共鸣.*1\/5/)
    expect(container).toHaveTextContent(/缺少证据.*背景太长.*更具体/)
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('分数只接受 1 至 5 的数值，不补缺项', () => {
    const { container } = render(
      <HistoryQuality
        {...props}
        discussion={process(
          step({
            ...completed,
            attraction_score: 6,
            author_score: true as unknown as number,
            watch: {
              first5: { score: 0, reason: '无效项', quote: '' },
              hold: { score: 3.5, reason: '有效项', quote: '' }
            }
          })
        )}
      />
    )
    expect(container).not.toHaveTextContent(/吸引力|作者感|无效项|五秒留人|关注理由/)
    expect(container).toHaveTextContent(/中段推进.*3.5\/5.*有效项/)
  })

  it('同轮更早报告可展开且永远只读，缺失末审位置不把历史结论当作本轮结果', () => {
    const first = step({ ...completed, edits: [{ ...edit, quote: '先前的一句' }] })
    const data = process(first, step(completed))
    const { container, rerender } = render(
      <HistoryQuality
        {...props}
        discussion={data}
        quality={{ ...quality, review_step_index: 1 }}
        actions={controls()}
      />
    )
    expect(container).toHaveTextContent(edit.quote)
    expect(container).not.toHaveTextContent('先前的一句')
    fireEvent.click(screen.getByRole('button', { name: /第 1 次.*只读/ }))
    expect(container).toHaveTextContent('先前的一句')
    expect(screen.getAllByRole('button', { name: '采用这处' })).toHaveLength(1)
    expect(screen.getAllByRole('button', { name: /定位原句/ })).toHaveLength(1)
    rerender(
      <HistoryQuality
        {...props}
        discussion={data}
        quality={{ ...quality, review_step_index: null }}
        actions={controls()}
      />
    )
    expect(container).toHaveTextContent(/末次.*未记录/)
    expect(screen.queryByRole('button', { name: /采用这处|定位原句/ })).toBeNull()
    rerender(<HistoryQuality {...props} quality={undefined} actions={controls()} />)
    expect(container).toHaveTextContent(edit.quote)
    expect(container).toHaveTextContent('只读')
    expect(screen.queryByRole('button', { name: /采用这处|定位原句/ })).toBeNull()
  })

  it('按公开行对应的原始下标采用，空值、越界与只读稿不提供入口，发送中阻止连点', () => {
    const actions = controls()
    const review = { ...completed, edits: [edit, { ...edit, quote: '第二句' }, { ...edit, quote: '第三句' }] }
    const current = {
      ...props,
      discussion: process(step(review)),
      quality: { ...quality, edit_indices: [null, 1, 2] as unknown as QualityData['edit_indices'] },
      actions
    }
    const { rerender } = render(<HistoryQuality {...current} />)
    const button = screen.getByRole('button', { name: '采用这处' })
    fireEvent.click(button)
    expect(actions.onApply).toHaveBeenCalledWith(1)
    rerender(<HistoryQuality {...props} actions={actions} quality={{ ...quality, edit_indices: [0] }} />)
    fireEvent.click(screen.getByRole('button', { name: '采用这处' }))
    expect(actions.onApply).toHaveBeenLastCalledWith(0)
    expect(screen.queryByText('仅替换这句')).toBeNull()
    rerender(<HistoryQuality {...current} actions={{ ...actions, busy: true }} />)
    expect(screen.getByRole('button', { name: '采用这处' })).toBeDisabled()
    expect(screen.getAllByRole('button', { name: /定位原句/ }).every((b) => b.hasAttribute('disabled'))).toBe(true)
    rerender(<HistoryQuality {...current} record={{ ...record, current: false }} notice="当前稿需复核" />)
    expect(screen.queryByRole('button')).toBeNull()
    expect(screen.getByRole('alert')).toHaveTextContent('当前稿需复核')
  })

  it('只在父层允许时提供旧版替换，定位失败和替换失败在原位说明原因', async () => {
    const onReplace = vi.fn().mockResolvedValue('正文已改动')
    const onLocate = vi.fn().mockResolvedValue('正文中有多个相同原句')
    const { container } = render(
      <HistoryQuality
        {...props}
        record={{ ...record, stage: 'review' }}
        actions={{ busy: false, onLocate, onReplace }}
      />
    )
    fireEvent.click(within(container).getByRole('button', { name: /定位原句/ }))
    expect(await screen.findByText('正文中有多个相同原句')).toBeVisible()
    expect(onLocate).toHaveBeenCalledWith(edit.quote)
    fireEvent.click(screen.getByRole('button', { name: '仅替换这句' }))
    expect(await screen.findByText('正文已改动')).toBeVisible()
    expect(onReplace).toHaveBeenCalledWith(edit.quote, edit.replacement)
    expect(screen.queryByText('采用这处')).toBeNull()
  })
})
