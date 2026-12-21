import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { DraftAiStatus } from './draft-ai-status'
import type { DebateState } from './types'

const running: DebateState = {
  state: 'running',
  kind: 'rewrite',
  note: 'MODEL1 正在按评审修订第 3/3 轮…',
  actor: 'model1',
  phase: 'revise',
  round: 3,
  rounds: 3
}

const failed: DebateState = {
  state: 'failed',
  kind: 'rewrite',
  note: '洗稿中断：timeout',
  actor: '',
  phase: '',
  round: null,
  rounds: null
}

describe('DraftAiStatus（R-173）', () => {
  it('审稿中断提示单独重试，待补充时不指向可能不存在的创作思路', () => {
    const review = { ...failed, kind: 'generate', phase: 'review', note: '审稿超时' }
    const { rerender } = render(<DraftAiStatus debate={review} />)
    expect(screen.getByTestId('draft-ai-status')).toHaveTextContent('重试审稿')
    expect(screen.getByTestId('draft-ai-status')).not.toHaveTextContent('重新生成')
    rerender(<DraftAiStatus debate={{ ...review, phase: 'pitch', note: '待补信息：当时你怎么回答的？' }} />)
    expect(screen.getByTestId('draft-ai-status')).not.toHaveTextContent('创作思路')
  })

  it('没有任务时不渲染', () => {
    const { container } = render(<DraftAiStatus debate={null} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('running：显示类型 + 模型/步骤文案 + 第 x/y 轮 + 三点跳动', () => {
    const { container } = render(<DraftAiStatus debate={running} />)
    const box = screen.getByTestId('draft-ai-status')
    expect(box.dataset.state).toBe('running')
    expect(box.textContent).toContain('洗稿讨论')
    expect(box.textContent).toContain('MODEL1 正在按评审修订第 3/3 轮…')
    expect(box.textContent).toContain('第 3/3 轮')
    // 三点跳动：三个 motion span
    expect(container.querySelectorAll('span.block').length).toBe(3)
  })

  it('failed：显示「上次{类型}中断」并提示可重新讨论（不是 running 动画）', () => {
    render(<DraftAiStatus debate={failed} />)
    const box = screen.getByTestId('draft-ai-status')
    expect(box.dataset.state).toBe('failed')
    expect(box.textContent).toContain('上次洗稿讨论中断') // R-211：失败文案带 kind 类型名
    expect(box.textContent).toContain('洗稿中断：timeout')
    expect(box.textContent).toContain('重新讨论')
  })

  it('failed（学习分析）：提示下次完成/不采用会重试，不提示重新讨论（R-211）', () => {
    render(<DraftAiStatus debate={{ ...failed, kind: 'feedback', note: '学习分析中断：timeout' }} />)
    const box = screen.getByTestId('draft-ai-status')
    expect(box.textContent).toContain('上次学习分析中断')
    expect(box.textContent).toContain('下次完成/不采用会重试')
    expect(box.textContent).not.toContain('重新讨论')
  })
})

describe('R-286 一分钟口播稿进度', () => {
  it('补写进行中显示实际阶段，待补充时保留具体问题、不显示中断或重试', () => {
    const expand = { ...failed, phase: 'expand', kind: 'generate', state: 'running', note: '' }
    const { rerender } = render(<DraftAiStatus debate={expand} />)
    const box = screen.getByTestId('draft-ai-status')
    expect(box).toHaveTextContent('正在补写')
    rerender(<DraftAiStatus debate={{ ...expand, state: 'failed', note: '待补充：还差 1 字。你怎么回答的？' }} />)
    expect(box).toHaveTextContent('待补充：还差 1 字。你怎么回答的？')
    expect(box).toHaveTextContent('打开草稿')
    expect(box).not.toHaveTextContent(/中断|重试|重新生成/)
    expect(box.querySelector('span.block')).toBeNull()
  })

  it.each([
    ['queued', '排队中'],
    ['pitch', '构思'],
    ['writing', '写稿'],
    ['review', '审稿']
  ])('阶段 %s 单独标注，不丢失服务端说明', (phase, label) => {
    render(<DraftAiStatus debate={{ ...running, kind: 'generate', phase, note: '正在处理《跳槽》' }} />)
    const box = screen.getByTestId('draft-ai-status')
    expect(box).toHaveTextContent(label)
    expect(box).toHaveTextContent('正在处理《跳槽》')
  })

  it('补写失败提示重新生成，不与重试审稿混淆', () => {
    const expand = { ...failed, kind: 'generate', phase: 'expand', note: '补写失败，初稿已保留' }
    render(<DraftAiStatus debate={expand} />)
    const box = screen.getByTestId('draft-ai-status')
    expect(box).toHaveTextContent('补写失败，初稿已保留')
    expect(box).toHaveTextContent('重新生成')
    expect(box).not.toHaveTextContent('重试审稿')
  })
})
