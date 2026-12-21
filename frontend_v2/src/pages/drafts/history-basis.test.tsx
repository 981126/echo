import { fireEvent, render, screen } from '@testing-library/react'
import { HistoryBasis, BasisStatus, type BasisData } from './history-basis'

const empty: BasisData = {
  pitch: null,
  selected_angle: null,
  voice: null,
  origin: null,
  edit_pair: null,
  legacy: null,
  references: [],
  samples: [],
  author_assets: [],
  limitations: [],
  questions: [],
  notice: null
}

function show(fields: Partial<BasisData>, running = false) {
  return render(<HistoryBasis data={{ ...empty, ...fields }} running={running} />)
}

function expand() {
  fireEvent.click(screen.getByRole('button', { name: /查看依据/ }))
}

describe('HistoryBasis', () => {
  it('keeps the chosen pitch, angle and missing material visible, with full saved context on demand', () => {
    const data: BasisData = {
      ...empty,
      pitch: {
        source: 'model',
        text: '带着面试官追问',
        audience: '只会自报姓名',
        stance: '主动选方向',
        opening: '为什么老问你不擅长的？',
        development: '说一句可以追问的话',
        payoff: '把话题引回来',
        question: '怎么让对方追问？',
        answer: '先讲一个例子'
      },
      selected_angle: { title: '自我介绍的切口', promise: '把长处讲清楚' },
      voice: {
        mode: '实用',
        dimensions: [
          { label: '判断过程', source_id: 'video:19', quote: '要想办法引导。', purpose: '比较被动和主动' },
          { label: '本人经历', source_id: '', quote: '', purpose: '无证据' }
        ]
      },
      author_assets: [
        {
          id: 27,
          kind: 'experience',
          content: '第一次面试',
          evidence_refs: [{ quote: '我当时也紧张。', video_id: 19 }]
        }
      ],
      edit_pair: { before: '旧口吻', after: '本人改句' },
      limitations: ['缺少实战案例'],
      questions: ['具体是哪一年？']
    }
    const { container, rerender } = show(data)
    expect(render(<BasisStatus data={data} running={false} />).container).toHaveTextContent('待补充')
    for (const text of ['带着面试官追问', '自我介绍的切口', '把长处讲清楚', '推测', '缺少实战案例', '具体是哪一年？']) {
      expect(container).toHaveTextContent(text)
    }
    expect(screen.queryByText(/旧口吻/)).not.toBeInTheDocument()
    expand()
    rerender(<HistoryBasis data={{ ...data, notice: '本次已更新' }} running={false} />)
    for (const text of [
      '只会自报姓名',
      '主动选方向',
      '为什么老问你不擅长的？',
      '说一句可以追问的话',
      '把话题引回来',
      '怎么让对方追问？',
      '先讲一个例子',
      '实用',
      '判断过程',
      '作品 #19',
      '要想办法引导。',
      '比较被动和主动',
      '素材 #27',
      '经历',
      '第一次面试',
      '我当时也紧张。',
      '修改前',
      '旧口吻',
      '修改后',
      '本人改句'
    ]) {
      expect(container).toHaveTextContent(text)
    }
    expect(container).not.toHaveTextContent('无证据')
    expect(screen.getByRole('link', { name: /原 ASR/ })).toHaveAttribute('href', '#/videos?edit=19')
    fireEvent.click(screen.getByRole('button', { name: /收起依据/ }))
    expect(screen.getByRole('button', { name: /查看依据/ })).toHaveAttribute('aria-expanded', 'false')
  })

  it('counts distinct works, keeps every excerpt, and distinguishes rates from counts per 1,000 plays', () => {
    const ref = {
      video_id: 12,
      post_id: 23,
      title: '面试追问',
      quote: '他问我，为什么现在走？',
      percentile: 82.5,
      comparison_count: 18,
      snapshot_date: '2026-12-15'
    }
    show({
      references: [
        { ...ref, focus: 'finish_5s_rate', value: 0.693 },
        { ...ref, video_id: 13, post_id: 24, title: '作品二', focus: 'finish_rate', value: 0.17 },
        { ...ref, video_id: 14, post_id: 25, title: '作品三', focus: 'follower_per_1k', value: 2.3467981 },
        { ...ref, video_id: 15, post_id: 26, title: '作品四', focus: 'comments_per_1k', value: 0 }
      ],
      samples: [
        { video_id: 12, quote: '我先问了一句。', start_char: 42, scene: '还原对话', reason: '场景相同' },
        { video_id: 12, quote: '再追问一句。', start_char: 0 }
      ],
      edit_pair: { before: '原句', after: '改句' }
    })
    expect(screen.getByText(/本人作品 4 条 · 改稿记录 1 条/)).toBeInTheDocument()
    expand()
    expect(screen.getByText('面试追问')).toHaveAttribute('href', '#/videos?edit=12')
    expect(screen.getByText(/5 秒完播率 69.3%/)).toHaveAttribute('href', '#/video-review?post=23')
    expect(screen.getByText(/完整播放率 17%/)).toBeInTheDocument()
    expect(screen.getByText(/每千次播放新增关注 2.35/)).toBeInTheDocument()
    expect(screen.getByText(/每千次播放评论 0/)).toBeInTheDocument()
    expect(screen.getAllByText(/18 条.*第 82.5 百分位.*2026-12-15/)).toHaveLength(4)
    expect(screen.getAllByText(ref.quote)).toHaveLength(4)
    expect(screen.getByText(/整条作品.*不能.*单句/)).toBeInTheDocument()
    for (const text of ['我先问了一句。', '再追问一句。', '第 43 字起', '第 1 字起', '还原对话', '场景相同']) {
      expect(document.body).toHaveTextContent(text)
    }
  })

  it('uses only the current angle for a missing pitch and omits unreliable counts, links, positions and incomplete edits', () => {
    const { container } = show({
      pitch: { text: '  ' },
      selected_angle: { title: '当轮角度' },
      references: [{ title: '无指标', video_id: -1, post_id: 0, focus: 'finish_rate' }],
      samples: [{ quote: '无位置', start_char: -4 }],
      edit_pair: { before: '孤句', after: ' ' }
    })
    expect(container).toHaveTextContent('当轮角度')
    expect(container).toHaveTextContent('本人作品')
    expect(container).not.toHaveTextContent(/本人作品 \d|改稿记录/)
    expand()
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
    expect(container).toHaveTextContent('无指标')
    expect(container).toHaveTextContent('无位置')
    expect(container).not.toHaveTextContent(/孤句|字起|0%|0 条|undefined|NaN/)
  })

  it('preserves topic provenance, including safe topic links, separate from web search', () => {
    const { container } = show({
      origin: {
        kind: 'topic',
        angle: '选题讲法',
        evidence: {
          title: '原选题',
          reason: '选题理由',
          sources: [
            {
              kind: 'comment',
              id: 7,
              title: '评论出处',
              platform: 'douyin',
              date: '2026-12-15',
              url: 'https://example.com/topic'
            },
            {
              kind: 'hot',
              id: 8,
              title: '热榜出处',
              platform: 'douyin',
              date: '2026-12-16',
              url: 'https://name@example.com'
            }
          ],
          quotes: [{ idea_id: 7, side: 'peer', text: '怎么用？' }],
          author_refs: [{ kind: 'asset', id: 10, text: '真实经历' }]
        }
      }
    })
    expand()
    expect(screen.getByRole('link')).toHaveAttribute('href', 'https://example.com/topic')
    for (const text of ['原选题', '选题讲法', '选题理由', '同行观众', '怎么用？', '真实经历'])
      expect(container).toHaveTextContent(text)
    expect(container).not.toHaveTextContent(/联网搜索|引用 \d/)
  })

  it('only shows a valid time range for the saved review quote', () => {
    const origin = {
      kind: 'review' as const,
      experiment: '改开场',
      evidence: {
        title: '复盘',
        quote: '原话',
        observation: '中途离开',
        start_ms: 1000,
        end_ms: 2500,
        target_metric: '完播率',
        limitations: ['样本偏少']
      }
    }
    const { container, rerender } = show({ origin })
    expand()
    for (const text of ['第 1–2.5 秒', '原话', '中途离开', '改开场', '完播率', '样本偏少'])
      expect(container).toHaveTextContent(text)
    rerender(
      <HistoryBasis
        data={{ ...empty, origin: { ...origin, evidence: { ...origin.evidence, end_ms: 0 } } }}
        running={false}
      />
    )
    expect(container).not.toHaveTextContent(/秒/)
  })

  it('shows saved legacy claims, drift and attribution up front, keeping personal and benchmark material separate', () => {
    const legacy = {
      outlines: [{ claim: '初稿论点', support: '支撑细节' }],
      outline: '旧的单条论点',
      outline_drift: true,
      station: {
        author: [{ kind: 'experience', title: '本人案例', platform: 'douyin' }],
        benchmark: [{ title: '另一条作品', blogger: '对标甲' }]
      }
    }
    const { container, rerender } = show({ legacy, notice: '无法确定所属记录' })
    expect(container).toHaveTextContent('初稿论点')
    expect(container).toHaveTextContent('以正文为准')
    expect(container).toHaveTextContent('无法确定所属记录')
    expect(container).not.toHaveTextContent(/旧的单条论点|选定讲法|联网搜索/)
    expand()
    for (const text of ['支撑细节', '本人案例', '另一条作品', '对标甲']) expect(container).toHaveTextContent(text)
    rerender(<HistoryBasis data={{ ...empty, legacy: { ...legacy, outlines: [{ claim: ' ' }] } }} running={false} />)
    expect(container).toHaveTextContent('旧的单条论点')
  })

  it('does not create empty detail controls, infer missing materials or mix a finished empty record with progress', () => {
    const { container, rerender } = show(
      { notice: '本次未记录创作依据', samples: [{ start_char: -3 }], references: [{ value: 45 }] },
      true
    )
    expect(container).not.toHaveTextContent('本次未记录创作依据')
    expect(screen.getByRole('status')).toHaveTextContent(/正在.*依据/)
    const status = render(<BasisStatus data={empty} running />)
    expect(status.container).toHaveTextContent('材料准备中')
    rerender(<HistoryBasis data={empty} running={false} />)
    expect(container).toHaveTextContent('本次未记录创作依据')
    status.rerender(<BasisStatus data={empty} running={false} />)
    expect(status.container).toHaveTextContent('未记录')
    rerender(<HistoryBasis data={{ ...empty, pitch: { source: 'origin', text: '只留讲法' } }} running={false} />)
    status.rerender(<BasisStatus data={{ ...empty, pitch: { source: 'origin', text: '只留讲法' } }} running={false} />)
    expect(status.container).toHaveTextContent('选定讲法')
    expect(container).toHaveTextContent('只留讲法')
    expect(container).not.toHaveTextContent(/本次未记录|缺少本人依据/)
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })
})
