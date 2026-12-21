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

  it.each(['R-284', 'R-283'])('omits the report and its actions even when edits are available (%s)', (version) => {
    const quote = '从那张单子讲起。'
    const item = run({
      attempts: {
        composition_version: version,
        stages: {
          opening_check: {
            preview: { text: quote, characters: 8, sample_count: 7 },
            warnings: [{ detail: '开场提示' }]
          }
        }
      },
      current: true,
      can_apply_edit: true,
      base_hash: 'abc',
      base_version: 3,
      review: {
        executed: true,
        logic_passed: true,
        attraction_score: 4,
        author_score: 4,
        watch: { first5: { score: 4, quote, reason: '直接还原问题' } },
        angle_quote: quote,
        hard_issues: [{ quote, problem: '缺少证据' }],
        issues: [{ quote, problem: '表达重复', fix: '精简' }],
        edits: [{ quote, replacement: '先说单子。', reason: '更口语' }]
      }
    })
    const onApply = vi.fn()
    const onReviewEdit = vi.fn()
    const { container } = render(
      <GenerationRunPanels
        run={item}
        script={quote}
        onAngle={vi.fn()}
        onApply={onApply}
        onReviewEdit={onReviewEdit}
        reworking={false}
      />
    )
    expect(container).not.toHaveTextContent(/质量检查|质量通过|逻辑与事实|吸引力|作者感|前 5 秒估读|五秒留人/)
    expect(container).not.toHaveTextContent(/从那张单子讲起|开场提示|缺少证据|表达重复|精简|先说单子|更口语/)
    expect(container).not.toHaveTextContent(/定位原句|仅替换这句|采用这处/)
    expect(onApply).not.toHaveBeenCalled()
    expect(onReviewEdit).not.toHaveBeenCalled()
  })

  it('keeps real creative material in the editor and model details in AI thinking', () => {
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
    expect(screen.queryByText(/构思 · 构思模型/)).not.toBeInTheDocument()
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

  it('keeps unused openings read-only without repeating the opening assessment', () => {
    const item = run({
      blueprint: { hook: { alternatives: ['我会先反问一句。'] } },
      attempts: { stages: { opening_check: { preview: { text: '修改前的开头', characters: 6, sample_count: 0 } } } }
    })
    const { rerender } = render(<GenerationRunPanels run={item} onAngle={vi.fn()} reworking={false} />)
    expect(screen.getByText('我会先反问一句。').closest('button')).toBeNull()
    expect(screen.queryByText(/前 5 秒估读|修改前的开头/)).not.toBeInTheDocument()
    rerender(<GenerationRunPanels run={item} changed onAngle={vi.fn()} reworking={false} />)
    expect(screen.queryByText(/上次审稿结果|质量检查/)).not.toBeInTheDocument()
    expect(screen.getByText('一个核心承诺')).toBeInTheDocument()
  })

  it('keeps undo and review available after applying an edit, with version and busy guards', () => {
    const item = run({
      attempts: { composition_version: 'R-284' },
      current: false,
      can_review: true,
      base_version: 4,
      base_hash: 'edited',
      undo_version_id: 21,
      candidate: { title: '', cover_text: '', script: '候选稿' }
    })
    const onReviewEdit = vi.fn()
    const onRequest = vi.fn()
    const props = { run: item, script: '已采用的稿件', onAngle: vi.fn(), onReviewEdit, onRequest, reworking: false }
    const { rerender } = render(<GenerationRunPanels {...props} />)
    expect(screen.queryByText(/重新生成|预览候选稿|补充|质量检查/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '撤销' }))
    expect(onReviewEdit).toHaveBeenCalledWith({ undo_version_id: 21 })
    fireEvent.click(screen.getByRole('button', { name: '仅复核' }))
    expect(onRequest).toHaveBeenCalledWith({ review_only: true })
    rerender(<GenerationRunPanels {...props} editing />)
    expect(screen.getByRole('status')).toHaveTextContent('正在保存修订')
    expect(screen.getByText('撤销')).toBeDisabled()
    expect(screen.getByText('仅复核')).toBeDisabled()
    rerender(<GenerationRunPanels {...props} changed />)
    expect(screen.queryByText('撤销')).not.toBeInTheDocument()
    rerender(<GenerationRunPanels {...props} unsaved />)
    expect(screen.queryByText('撤销')).not.toBeInTheDocument()
    rerender(<GenerationRunPanels {...props} script=" " run={{ ...item, base_hash: undefined }} />)
    expect(screen.queryByText('撤销')).not.toBeInTheDocument()
    expect(screen.getByText('仅复核')).toBeDisabled()
  })

  it('retains missing information and questions without an unexecuted review report', () => {
    render(
      <GenerationRunPanels
        run={run({ status: 'needs_input', quality_passed: false, error: '缺少关键目标', review: { executed: false }, evidence: { questions: ['真正目标是什么？'], author_assets: [], online_sources: [] } })}
        onAngle={vi.fn()}
        reworking={false}
      />
    )
    expect(screen.getByText(/待补信息/)).toBeInTheDocument()
    expect(screen.getByText('真正目标是什么？')).toBeInTheDocument()
    expect(screen.queryByText('评审未执行')).not.toBeInTheDocument()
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
    expect(screen.queryByText(/质量通过|未通过/)).not.toBeInTheDocument()
  })

  it('keeps legacy review available without duplicating sample or local edit actions', () => {
    const onApply = vi.fn()
    const onRequest = vi.fn()
    render(<GenerationRunPanels
      run={run({ current: true, can_review: true,
        evidence: { samples: [{ video_id: 8, title: '原作品', quote: '我先问了一句。', start_char: 42, scene: '还原对话', reason: '场景相同' }] },
        review: { executed: true, edits: [{ quote: '原稿', replacement: '新句', reason: '更口语' }] } })}
      script="开头。原稿。结尾。" onApply={onApply} onRequest={onRequest} onAngle={vi.fn()} reworking={false} />)
    expect(screen.queryByText('我先问了一句。')).not.toBeInTheDocument()
    expect(onApply).not.toHaveBeenCalled()
    expect(screen.queryByText('仅替换这句')).not.toBeInTheDocument()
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
