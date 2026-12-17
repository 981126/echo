import { ExternalLink } from 'lucide-react'
import { platformName } from '@/lib/format'

export interface TopicSource {
  kind: 'hot' | 'comment'
  id: number
  title: string
  platform: string
  date: string
  url?: string
  heat?: string
  source_kind?: string
  creator_name?: string
}

export interface TopicEvidenceData {
  sources?: TopicSource[]
  quotes?: { idea_id: number; text: string; side: 'mine' | 'peer' }[]
  author_refs?: { kind: 'asset' | 'tag' | 'video'; id: number; text: string; video_id?: number }[]
}

export function TopicEvidence({ evidence }: { evidence: TopicEvidenceData }) {
  const { sources = [], quotes = [], author_refs: refs = [] } = evidence
  return (
    <div className="space-y-2 break-words text-xs leading-relaxed text-muted-foreground">
      {sources.map((s) => {
        const quote = s.kind === 'comment' ? quotes.find((q) => q.idea_id === s.id) : null
        const label = quote
          ? quote.side === 'mine'
            ? '我的观众'
            : '同行观众'
          : s.source_kind === 'suggestion'
            ? '搜索联想'
            : s.source_kind === 'trend'
              ? '热榜'
              : '平台收录'
        return (
          <div key={s.kind + s.id}>
            <div>
              {label} · {platformName(s.platform, '平台')} {s.creator_name} · {s.date} 收录
              {s.kind === 'hot' && <> · 热度 {s.heat || '暂无'}</>}
            </div>
            {quote && <p className="whitespace-pre-line text-foreground">“{quote.text}”</p>}
            {s.title || '原作品未命名'}
            {s.url && /^https?:\/\//i.test(s.url) && (
              <a
                className="ml-2 inline-flex items-center gap-1 text-accent"
                href={s.url}
                target="_blank"
                rel="noreferrer"
              >
                查看原文 <ExternalLink className="h-3 w-3" />
              </a>
            )}
          </div>
        )
      })}
      {!sources.length && <p>暂无可核实来源</p>}
      {!quotes.length && <p>暂无对应观众原话</p>}
      {refs.map((ref) => (
        <p key={ref.kind + ref.id}>
          {ref.kind === 'asset' ? '本人原话' : ref.kind === 'tag' ? '已确认标签' : '相关作品标题'} · {ref.text}
          {ref.video_id && <span className="ml-1">（作品 #{ref.video_id}）</span>}
        </p>
      ))}
      {!refs.length && <p>暂无作者依据</p>}
    </div>
  )
}
