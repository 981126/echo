import { fireEvent, render, screen } from '@testing-library/react'
import { GenerationRunPanels, type GenerationRun } from './generation-run-panels'

function run(patch: Partial<GenerationRun> = {}): GenerationRun {
  return {
    run_id: 1,
    draft_id: 2,
    status: 'succeeded',
    stage: 'done',
    topic: '主题',
    selected_angle: { angle_id: 'a1', title: '最佳角度', promise: '一个核心承诺', total_score: 88 },
    angles: [
      { angle_id: 'a1', title: '最佳角度', promise: '一个核心承诺' },
      { angle_id: 'a2', title: '备选角度', promise: '另一个核心承诺' }
    ],
    evidence: { author_assets: [], online_sources: [], questions: [] },
    review: { executed: true, logic_passed: true, attraction_score: 4, author_score: 4, issues: [] },
    quality_passed: true,
    ...patch
  }
}

describe('GenerationRunPanels', () => {
  it('shows real quality result and switches angle', () => {
    const onAngle = vi.fn()
    render(<GenerationRunPanels run={run()} onAngle={onAngle} reworking={false} />)
    expect(screen.getByText('质量通过')).toBeInTheDocument()
    expect(screen.getByText('一个核心承诺')).toBeInTheDocument()
    fireEvent.click(screen.getByText('用此角度重新生成'))
    expect(onAngle).toHaveBeenCalledWith('a2')
  })

  it('distinguishes needs_input and unexecuted review', () => {
    render(
      <GenerationRunPanels
        run={run({ status: 'needs_input', quality_passed: false, error: '缺少关键目标', review: { executed: false }, evidence: { questions: ['真正目标是什么？'], author_assets: [], online_sources: [] } })}
        onAngle={vi.fn()}
        reworking={false}
      />
    )
    expect(screen.getByText(/待补信息/)).toBeInTheDocument()
    expect(screen.getByText('真正目标是什么？')).toBeInTheDocument()
    expect(screen.getByText('评审未执行')).toBeInTheDocument()
    expect(screen.queryByText('质量通过')).not.toBeInTheDocument()
  })

  it('renders structured blueprint fields without crashing', () => {
    render(
      <GenerationRunPanels
        run={run({ blueprint: { goal: '明确目标', audience: { fit: '上班族', not_fit: '客服' }, core_promise: '一个核心承诺', reasoning_steps: [], actions: [] } })}
        onAngle={vi.fn()}
        reworking={false}
      />
    )
    expect(screen.getByText(/fit：上班族/)).toBeInTheDocument()
    expect(screen.getByText(/not_fit：客服/)).toBeInTheDocument()
  })

  it('does not present failed generation as success', () => {
    render(<GenerationRunPanels run={run({ status: 'failed', quality_passed: false, error: '模型超时', review: { executed: false } })} onAngle={vi.fn()} reworking={false} />)
    expect(screen.getByText(/模型超时/)).toBeInTheDocument()
    expect(screen.getByText('未通过')).toBeInTheDocument()
  })

  it('shows the actual author sample and uses only the selected edit', () => {
    const onApply = vi.fn()
    const onRequest = vi.fn()
    render(<GenerationRunPanels
      run={run({ current: true, can_review: true,
        evidence: { samples: [{ video_id: 8, title: '原作品', quote: '我先问了一句。', start_char: 42, scene: '还原对话', reason: '场景相同' }] },
        review: { executed: true, edits: [{ quote: '原稿', replacement: '新句', reason: '更口语' }] } })}
      script="开头。原稿。结尾。" onApply={onApply} onRequest={onRequest} onAngle={vi.fn()} reworking={false} />)
    expect(screen.getByText('我先问了一句。')).toBeInTheDocument()
    expect(onApply).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('仅替换这句'))
    expect(onApply).toHaveBeenCalledWith({ script: '开头。新句。结尾。' })
    fireEvent.click(screen.getByText('复核当前稿'))
    expect(onRequest).toHaveBeenCalledWith({ review_only: true })
  })

  it('supplements an incomplete task and suppresses stale approval', () => {
    const onRequest = vi.fn()
    render(<GenerationRunPanels run={run({ status: 'needs_input', current: false })} onRequest={onRequest} onAngle={vi.fn()} reworking={false} />)
    expect(screen.queryByText('质量通过')).not.toBeInTheDocument()
    expect(screen.getByText('补充并重试')).toBeDisabled()
    fireEvent.change(screen.getByLabelText('补充信息'), { target: { value: '本人补充' } })
    fireEvent.click(screen.getByText('补充并重试'))
    expect(onRequest).toHaveBeenCalledWith({ supplement: '本人补充' })
  })
})
