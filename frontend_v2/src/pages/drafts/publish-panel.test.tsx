import { fireEvent, render, screen } from '@testing-library/react'
import { PublishPanel } from './publish-panel'
import { apiJson } from '@/api/client'

vi.mock('@/api/client', () => ({ apiJson: vi.fn() }))

it('keeps measured zero distinct from missing values and does not attribute performance to an unverified opening', () => {
  const draft = {
    id: 1,
    post_id: 7,
    performance: {
      metrics: { comments_per_1k: { value: 0, missing: false }, follower_per_1k: { value: null, missing: true } },
      adoption: {
        segments: [{ in_final: true, in_video: false, quote: '原话', asset_ids: [], opening_percentile: 95 }]
      }
    }
  }
  render(<PublishPanel draft={draft} onChanged={vi.fn()} />)
  expect(screen.getByText('千播评论').parentElement).toHaveTextContent('0')
  expect(screen.getByText('千播涨粉').parentElement).toHaveTextContent('暂无数据')
  expect(screen.queryByText(/第 95 百分位/)).not.toBeInTheDocument()
})

it('hides the old adoption and measures immediately after unbinding', async () => {
  vi.mocked(apiJson).mockResolvedValue({ items: [] })
  const draft = { id: 1, post_id: 7, performance: { post_title: '上次绑定的作品' } }
  render(<PublishPanel draft={draft} onChanged={vi.fn()} />)
  fireEvent.click(screen.getByText('解除绑定'))
  expect(await screen.findByPlaceholderText('按标题搜索作品')).toBeInTheDocument()
  expect(screen.queryByText('上次绑定的作品')).not.toBeInTheDocument()
  expect(screen.queryByText('千播涨粉')).not.toBeInTheDocument()
})
