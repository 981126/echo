import { useState } from 'react'
import { ExternalLink, LocateFixed } from 'lucide-react'
import { motion } from 'framer-motion'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ThinkingDots } from '@/components/ui/thinking-dots'
import { softIn } from '@/lib/motion'
import { safeSourceUrl, type SourceQuote, type SourcesData } from './history'

const searchLabels = {
  not_needed: '本次无需联网，未触发搜索',
  disabled: '搜索渠道未配置或未开启',
  searching: '正在联网搜索',
  failed: '搜索失败，未能取得资料',
  empty: '搜索未返回结果',
  filtered: '搜索结果中没有符合条件的网页',
  ready: '已检索到候选网页',
  unknown: '历史未记录搜索过程'
}
const providerStates = {
  disabled: '未开启',
  running: '检索中',
  ok: '完成',
  empty: '无返回',
  failed: '失败',
  timeout: '超时',
  unknown: '未记录'
}
const modes = { live: '新搜索', cache: '使用缓存', reuse: '沿用上次资料', unknown: '' }
const fields = { title: '标题', cover_text: '封面字', script: '正文' }
const locationReason = {
  multiple: '有多处相同原句',
  missing: '未找到原句',
  unknown: '历史未记录可核对的原句',
  changed: '稿件已修改'
}

function channel(provider: string): string {
  return provider === 'doubao' ? '豆包' : provider === 'deepseek' ? 'DeepSeek' : provider || '渠道未记录'
}

function Citation({
  quote,
  canLocate,
  onLocate
}: {
  quote: SourceQuote
  canLocate: boolean
  onLocate: (quote: SourceQuote) => Promise<string>
}) {
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const reason = quote.location === 'unique' ? (canLocate ? '' : '无法核对当前稿') : locationReason[quote.location]
  return (
    <blockquote className="space-y-1 border-l-2 border-accent/50 pl-3">
      <p className="text-muted-foreground">{fields[quote.field]}原句</p>
      <p className="whitespace-pre-wrap">{quote.text}</p>
      {reason ? (
        <p className="text-warning">{reason}</p>
      ) : (
        <Button
          variant="outline"
          size="sm"
          disabled={loading}
          onClick={async () => {
            setLoading(true)
            setError(await onLocate(quote))
            setLoading(false)
          }}
        >
          {loading ? <ThinkingDots /> : <LocateFixed className="h-3.5 w-3.5" />}定位原句
        </Button>
      )}
      {error && (
        <p role="alert" className="text-warning">
          {error}
        </p>
      )}
    </blockquote>
  )
}

export function HistorySources({
  data,
  current,
  onLocate
}: {
  data: SourcesData
  current: boolean | null
  onLocate: (id: string, quote: SourceQuote) => Promise<string>
}) {
  const { counts, citation_state: citation, state } = data
  const summary =
    counts.selected === 0 && counts.candidate
      ? '有候选，未选用'
      : citation === 'pending'
        ? '引用待核实'
        : citation === 'initial'
          ? data.notice?.includes('初稿引用')
            ? ''
            : '初稿引用可能与后续成稿不同'
          : citation === 'unknown'
            ? '历史未记录核验结果'
            : counts.selected && counts.cited === 0
              ? '已选用但未引用'
              : ''
  return (
    <div className="space-y-3 break-words text-sm leading-relaxed">
      <div className="space-y-2 rounded-lg border border-border bg-muted/25 p-3 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          {(state === 'searching' || data.providers.some((p) => p.state === 'running')) && <ThinkingDots />}
          <b>{searchLabels[state]}</b>
          {modes[data.mode] && <Badge variant="secondary">{modes[data.mode]}</Badge>}
          {data.partial && <span className="text-warning">部分渠道未成功，已保留其他结果</span>}
        </div>
        {data.providers.map((p, i) => (
          <div key={i} className="space-y-1">
            <span className="text-muted-foreground">
              {channel(p.provider)} · {providerStates[p.state]}
              {p.cached && ' · 缓存'}
              {' · 返回 '}
              {p.raw_count ?? '未记录'}
              {' · 筛选后 '}
              {p.kept_count ?? '未记录'}
            </span>
            {p.query && <p>搜索词「{p.query}」</p>}
          </div>
        ))}
        {data.notice && <p>{data.notice}</p>}
      </div>
      <div className="grid grid-cols-3 gap-2">
        {(
          [
            ['候选', counts.candidate],
            ['已选用', counts.selected],
            [citation === 'initial' ? '初稿引用' : '已引用', counts.cited]
          ] as const
        ).map(([label, count]) => (
          <div key={label} className="rounded-lg border border-border p-2 text-center">
            <div className="text-xs text-muted-foreground">{label}</div>
            <div className="tnum mt-1 font-semibold">{count ?? '未记录'}</div>
          </div>
        ))}
      </div>
      {data.items.length > 0 && !data.complete && !data.notice?.includes('候选未完整记录') && (
        <p className="text-xs text-muted-foreground">候选未完整记录</p>
      )}
      {data.items.length > 0 && summary && <p className="text-xs text-muted-foreground">{summary}</p>}
      {data.items.map((item) => {
        const href = safeSourceUrl(item.url)
        const title = item.title || item.site || href || '标题未记录'
        return (
          <motion.article
            key={item.id}
            initial={{ opacity: 0.85 }}
            animate={{ opacity: 1 }}
            transition={softIn}
            className="space-y-2 rounded-lg border border-border p-3 [overflow-wrap:anywhere]"
          >
            <div className="flex flex-wrap items-center gap-2 font-medium">
              {item.cited && <Badge variant="success">{citation === 'initial' ? '初稿引用' : '已引用'}</Badge>}
              {item.selected && <Badge variant="secondary">已选用</Badge>}
              {href ? (
                <a href={href} target="_blank" rel="noopener noreferrer" className="inline text-accent hover:underline">
                  {title} <ExternalLink className="inline h-3.5 w-3.5" />
                </a>
              ) : (
                title
              )}
            </div>
            <div className="text-xs text-muted-foreground">
              {[item.site, item.date?.slice(0, 10), ...item.providers.map(channel)].filter(Boolean).join(' · ')}
            </div>
            {!href && <p className="text-xs text-muted-foreground">未记录可打开的原文链接</p>}
            {item.summary && <p>{item.summary}</p>}
            {item.reason && <p className="text-xs text-muted-foreground">选用理由 · {item.reason}</p>}
            {item.cited && !item.quotes.length && (
              <p className="text-xs text-muted-foreground">未记录对应原句，无法定位</p>
            )}
            {item.quotes.map((quote, i) => (
              <Citation
                key={i}
                quote={quote}
                canLocate={current === true && citation === 'confirmed' && item.cited === true}
                onLocate={(q) => onLocate(item.id, q)}
              />
            ))}
          </motion.article>
        )
      })}
    </div>
  )
}
