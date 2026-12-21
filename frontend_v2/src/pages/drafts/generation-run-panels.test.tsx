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
      { angle_id: 'a2', title: '备选角度', promise: '另一个核心承诺', total_score: 65 }
    ],
    evidence: { author_assets: [], online_sources: [], questions: [] },
    review: { executed: true, logic_passed: true, attraction_score: 4, author_score: 4, issues: [] },
    quality_passed: true,
    ...patch
  }
}

describe('GenerationRunPanels', () => {
  it.each(['R-284', 'R-283'])('keeps editing actions without duplicate materials or search links (%s)', (version) => {
    const item = run({
      attempts: { composition_version: version },
      evidence: {
        pitch: { source: 'model', text: '带着面试官追问' },
        edit_pair: { before: '旧口吻', after: '本人改句' },
        online_sources: [{ id: 's1', url: 'https://example.com', title: '一次访谈' }]
      }
    })
    const onAngle = vi.fn()
    render(<GenerationRunPanels run={item} onAngle={onAngle} reworking={false} />)
    expect(screen.queryByText(/创作依据|素材依据|旧口吻|本人改句|外部来源|一次访谈/)).not.toBeInTheDocument()
    expect(screen.getByText('创作思路')).toBeInTheDocument()
    fireEvent.click(screen.getByText('用此角度重新生成'))
    expect(onAngle).toHaveBeenCalledWith('a2')
  })

  it('never uses local replacement on R-284, even for missing metadata or stale, ambiguous text', () => {
    const item = run({ attempts: { composition_version: 'R-284' }, review: { executed: true,
      edits: [{ quote: '原句', replacement: '新句', reason: '说清楚' }] }, can_apply_edit: true, current: true })
    const props = { run: item, script: '原句', onAngle: vi.fn(), onApply: vi.fn(), onReviewEdit: vi.fn(), reworking: false }
    const { rerender } = render(<GenerationRunPanels {...props} />)
    expect(screen.queryByText(/缺少本人依据/)).not.toBeInTheDocument()
    expect(screen.queryByText(/仅替换这句|采用这处/)).not.toBeInTheDocument()
    const valid = { ...item, base_hash: 'abc', base_version: 3 }
    rerender(<GenerationRunPanels {...props} run={valid} unsaved />)
    expect(screen.queryByText(/仅替换这句|采用这处/)).not.toBeInTheDocument()
    rerender(<GenerationRunPanels {...props} run={valid} script="原句原句" />)
    expect(screen.queryByText(/仅替换这句|采用这处/)).not.toBeInTheDocument()
    rerender(<GenerationRunPanels {...props} run={valid} changed />)
    expect(screen.queryByText(/仅替换这句|采用这处/)).not.toBeInTheDocument()
  })

  it('shows the actual lines fulfilling the agreed angle and experiment, never a missing line', () => {
    const item = run({ attempts: { composition_version: 'R-284' }, review: {
      executed: true, angle_quote: '从那张单子讲起。', experiment_quote: '上面是谁签的字？', answer_quote: '稿中不存在的回答'
    } })
    render(<GenerationRunPanels run={item} script="从那张单子讲起。上面是谁签的字？" onAngle={vi.fn()} reworking={false} />)
    expect(screen.getByText(/指定讲法.*从那张单子讲起/)).toBeInTheDocument()
    expect(screen.getByText(/实验.*上面是谁签的字/)).toBeInTheDocument()
    expect(screen.queryByText(/稿中不存在的回答/)).not.toBeInTheDocument()
  })

  it('shows only real creative material and scores for a spoken draft', () => {
    const item = run({
      attempts: { composition_version: 'R-283' },
      selected_angle: undefined,
      angles: [{ angle_id: 'bad', title: '未入选', total_score: 64 }],
      evidence: { pitch: {} },
      review: { executed: true, logic_passed: true }
    })
    const onRequest = vi.fn()
    const props = { run: item, script: '正文', onAngle: vi.fn(), onRequest, reworking: false }
    const { rerender } = render(<GenerationRunPanels {...props} />)
    expect(screen.queryByText(/创作思路|角度尚未确定|重新生成前|用此角度|复核当前稿|吸引力|作者感/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('重新生成'))
    expect(onRequest).toHaveBeenCalledWith()
    rerender(<GenerationRunPanels {...props} run={{ ...item, models: { pitch: { model: '构思模型' } }, evidence: { pitch: { source: 'model', text: '从报销单上的签字讲起', question: '签完字还要核对什么？' } } }} />)
    expect(screen.getByText(/构思 · 构思模型/)).toBeInTheDocument()
    expect(screen.getByText(/创作思路/)).toBeInTheDocument()
    expect(screen.getByText('从报销单上的签字讲起')).toBeInTheDocument()
    expect(screen.getByText('签完字还要核对什么？')).toBeInTheDocument()
    expect(screen.queryByText(/角度尚未确定|推荐角度|未选开场/)).not.toBeInTheDocument()
  })

  it('keeps an interrupted review separate from rewriting and applies only supplied fields', () => {
    const onRequest = vi.fn()
    const onApply = vi.fn()
    render(<GenerationRunPanels run={run({
      status: 'failed', stage: 'review', review: { executed: false }, can_review: true,
      candidate: { title: ' ', cover_text: '', script: '候选正文' }
    })} script="手改正文" onAngle={vi.fn()} onRequest={onRequest} onApply={onApply} reworking={false} />)
    expect(screen.queryByText('质量通过')).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('重试审稿'))
    expect(onRequest).toHaveBeenCalledWith({ retry: true })
    expect(onApply).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('将候选稿放入编辑器'))
    expect(onApply).toHaveBeenCalledWith({ script: '候选正文' })
  })

  it('shows real quality result and switches angle', () => {
    const onAngle = vi.fn()
    render(<GenerationRunPanels run={run()} onAngle={onAngle} reworking={false} />)
    expect(screen.getByText('质量通过')).toBeInTheDocument()
    expect(screen.getByText('一个核心承诺')).toBeInTheDocument()
    fireEvent.click(screen.getByText('用此角度重新生成'))
    expect(onAngle).toHaveBeenCalledWith('a2')
    expect(screen.queryByText(/前 5 秒估读|历史作品参考|未选开场|编辑判断/)).not.toBeInTheDocument()
  })

  it('keeps unused openings read-only and locates the reviewed line', () => {
    const onLocate = vi.fn()
    const script = '面试官问我，为什么现在走？'
    const preview = { text: script, characters: 11, sample_count: 7 }
    const watch = {
      first5: { score: 4, quote: script, reason: '直接还原了问题' },
      hold: { score: 3, quote: '先别忙着解释。', reason: '这里可以更快给出答案' }
    }
    render(<GenerationRunPanels run={run({
      blueprint: { hook: { alternatives: ['我会先反问一句。'] } },
      attempts: { stages: { opening_check: { preview } } },
      review: { executed: true, watch }
    })} script={script} onAngle={vi.fn()} onLocate={onLocate} reworking={false} />)
    expect(screen.getByText('我会先反问一句。').closest('button')).toBeNull()
    expect(screen.getByText(/前 5 秒估读.*11 字.*7 条本人/)).toBeInTheDocument()
    expect(screen.getByText(script)).toBeInTheDocument()
    expect(screen.getByText(/编辑判断.*平台预测/)).toBeInTheDocument()
    expect(screen.getByText(/五秒留人.*4\/5/)).toBeInTheDocument()
    expect(screen.getByText(/中段推进.*3\/5/)).toBeInTheDocument()
    expect(screen.getByText(/直接还原了问题/)).toBeInTheDocument()
    expect(screen.queryByText(/关注理由/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('定位原句 · ' + script))
    expect(onLocate).toHaveBeenCalledWith(script)
  })

  it('labels rough estimates and does not present an old opening as the current draft', () => {
    const preview = { text: '修改前的开头', characters: 6, sample_count: 0 }
    const item = run({ attempts: { stages: { opening_check: { preview } } },
      review: { executed: true, watch: { follow: { score: 2, quote: preview.text, reason: '价值不明' } } } })
    const props = { run: item, script: preview.text, onAngle: vi.fn(), onLocate: vi.fn(), reworking: false }
    const { rerender } = render(<GenerationRunPanels {...props} />)
    expect(screen.getByText(/前 5 秒估读.*粗估/)).toBeInTheDocument()
    rerender(<GenerationRunPanels {...props} changed script="改过的正文" />)
    expect(screen.getByText(/上次审稿结果/)).toBeInTheDocument()
    expect(screen.queryByText(/前 5 秒估读/)).not.toBeInTheDocument()
    expect(screen.getByText('定位原句 · ' + preview.text)).toBeDisabled()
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

  it('keeps the sample in AI thinking and uses only the selected edit', () => {
    const onApply = vi.fn()
    const onRequest = vi.fn()
    render(<GenerationRunPanels
      run={run({ current: true, can_review: true,
        evidence: { samples: [{ video_id: 8, title: '原作品', quote: '我先问了一句。', start_char: 42, scene: '还原对话', reason: '场景相同' }] },
        review: { executed: true, edits: [{ quote: '原稿', replacement: '新句', reason: '更口语' }] } })}
      script="开头。原稿。结尾。" onApply={onApply} onRequest={onRequest} onAngle={vi.fn()} reworking={false} />)
    expect(screen.queryByText('我先问了一句。')).not.toBeInTheDocument()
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
