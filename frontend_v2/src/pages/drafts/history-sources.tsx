import { useState } from 'react'
import { ChevronDown, ExternalLink, FileText, LocateFixed, Search } from 'lucide-react'
import { motion, useReducedMotion } from 'framer-motion'
import { Button } from '@/components/ui/button'
import { ThinkingDots } from '@/components/ui/thinking-dots'
import { softIn } from '@/lib/motion'
import { cn } from '@/lib/utils'
import { safeSourceUrl, type SourceQuote, type SourcesData } from './history'
import { useReadingState } from './history-reading'

const searchLabels = {
  not_needed: '本次无需联网，未触发搜索',
  disabled: '搜索渠道未配置或未开启',
  searching: '正在联网搜索',
  failed: '搜索失败，未能取得资料',
  empty: '搜索未返回结果',
  filtered: '搜索结果中没有符合条件的网页',
  ready: '本次未保留可查看的候选网页',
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

interface SourcesProps {
  data: SourcesData
  current: boolean | null
  onLocate: (id: string, quote: SourceQuote) => Promise<string>
}

function Citation({
  quote,
  unavailable,
  onLocate
}: {
  quote: SourceQuote
  unavailable: string
  onLocate: (quote: SourceQuote) => Promise<string>
}) {
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const reason =
    quote.location === 'unique'
      ? quote.text.trim()
        ? unavailable
        : locationReason.unknown
      : locationReason[quote.location] || locationReason.unknown
  return (
    <blockquote className="space-y-1 border-l-2 border-border pl-3">
      <p className="text-xs text-muted-foreground">{fields[quote.field]}原句</p>
      <p className="whitespace-pre-wrap">{quote.text}</p>
      {reason ? (
        <p className="text-xs text-warning">{reason}</p>
      ) : (
        <Button
          type="button"
          variant="link"
          size="sm"
          className="px-0"
          disabled={loading}
          onClick={async () => {
            setLoading(true)
            try {
              setError(await onLocate(quote))
            } catch {
              setError('暂时无法核对当前稿，请稍后再试')
            } finally {
              setLoading(false)
            }
          }}
        >
          {loading ? <ThinkingDots /> : <LocateFixed className="h-3.5 w-3.5" />}定位原句
        </Button>
      )}
      {error && (
        <p role="alert" className="text-xs text-warning">
          {error}
        </p>
      )}
    </blockquote>
  )
}

function SourceRow({
  item,
  citation,
  current,
  onLocate
}: Omit<SourcesProps, 'data'> & { item: SourcesData['items'][number]; citation: SourcesData['citation_state'] }) {
  const [open, setOpen] = useReadingState('search-item-' + item.id, false)
  const reduced = useReducedMotion()
  const href = safeSourceUrl(item.url)
  const title = item.title || item.site || href || '标题未记录'
  const known = citation === 'confirmed' || citation === 'initial'
  const cited = known && item.cited === true
  let status = item.selected === false ? '候选' : '入选情况未记录'
  if (item.selected) status = known && item.cited === false ? '入选，未引用' : '已入选'
  if (cited) status = citation === 'initial' ? '初稿引用' : '已引用'
  let unavailable = current === true ? '' : current === false ? '稿件已修改' : '无法核对当前稿'
  if (citation === 'initial') unavailable = '仅记录初稿引用，无法定位到当前稿'
  return (
    <article>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="group flex min-h-11 w-full items-center gap-2 rounded-md py-2 text-left outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <FileText aria-hidden className="h-4 w-4 shrink-0 text-muted-foreground" />
        <span className="min-w-0 flex-1">
          <span className="block font-medium group-hover:text-accent">{title}</span>
          <span className="block text-xs text-muted-foreground">
            {[item.site, item.date?.slice(0, 10), status].filter(Boolean).join(' · ')}
          </span>
        </span>
        {cited && item.quotes.length > 0 && <span className="shrink-0 text-xs text-accent">引用原句</span>}
        <ChevronDown
          aria-hidden
          className={cn(
            'h-4 w-4 shrink-0 text-muted-foreground motion-safe:transition-transform',
            open && 'rotate-180'
          )}
        />
      </button>
      {open && (
        <motion.div
          initial={reduced ? false : { opacity: 0.85 }}
          animate={{ opacity: 1 }}
          transition={softIn}
          className="space-y-2 pb-2 pl-6"
        >
          {cited && !item.quotes.length && <p className="text-xs text-muted-foreground">未记录对应原句，无法定位</p>}
          {cited &&
            item.quotes.map((quote, i) => (
              <Citation key={i} quote={quote} unavailable={unavailable} onLocate={(q) => onLocate(item.id, q)} />
            ))}
          {item.summary && <p>{item.summary}</p>}
          {item.reason && <p className="text-xs text-muted-foreground">入选理由 · {item.reason}</p>}
          {item.providers.length > 0 && (
            <p className="text-xs text-muted-foreground">渠道 · {item.providers.map(channel).join('、')}</p>
          )}
          {href ? (
            <Button asChild variant="link" size="sm" className="px-0">
              <a href={href} target="_blank" rel="noopener noreferrer">
                查看原文 <ExternalLink aria-hidden className="h-3.5 w-3.5" />
              </a>
            </Button>
          ) : (
            <p className="text-xs text-muted-foreground">未记录可打开的原文链接</p>
          )}
        </motion.div>
      )}
    </article>
  )
}

export function HistorySources({ data, current, onLocate }: SourcesProps) {
  const [choice, setChoice] = useReadingState<keyof SourcesData['counts'] | null>('search-scope', null)
  const [channelsOpen, setChannelsOpen] = useReadingState('search-channels', false)
  const reduced = useReducedMotion()
  const { counts, citation_state: citation, state, items, providers } = data
  const known = citation === 'confirmed' || citation === 'initial'
  const results = {
    cited: known ? items.filter((item) => item.cited === true) : [],
    selected: items.filter((item) => item.selected === true),
    candidate: items
  }
  const scope = choice ?? (results.cited.length ? 'cited' : results.selected.length ? 'selected' : 'candidate')
  const running = state === 'searching' || providers.some((p) => p.state === 'running')
  return (
    <div className="space-y-2 text-sm leading-relaxed [overflow-wrap:anywhere]">
      {(state !== 'ready' || running || !items.length) && (
        <p className="flex items-center gap-2 text-muted-foreground">
          {running && <ThinkingDots />}
          {running ? searchLabels.searching : searchLabels[state]}
        </p>
      )}
      {data.partial && <p className="text-xs text-warning">部分渠道未成功{items.length > 0 && '，已保留其他结果'}</p>}
      {data.notice && <p className="text-xs text-muted-foreground">{data.notice}</p>}
      {items.length > 0 && (
        <>
          <div role="group" aria-label="筛选搜索结果" className="flex items-stretch gap-1">
            {(
              [
                ['cited', citation === 'initial' ? '初稿引用' : '已引用'],
                ['selected', '已入选'],
                ['candidate', data.complete ? '全部候选' : '已记录资料']
              ] as const
            ).map(([key, label]) => (
              <Button
                type="button"
                key={key}
                variant={scope === key ? 'secondary' : 'ghost'}
                size="sm"
                aria-pressed={scope === key}
                onClick={() => setChoice(key)}
                className={cn(
                  'h-auto min-h-11 min-w-0 flex-wrap gap-x-1 gap-y-0 whitespace-normal px-1 py-1 md:h-auto md:min-h-8 md:px-2',
                  scope === key ? 'text-accent' : 'text-muted-foreground'
                )}
              >
                {label}{' '}
                <span className="tnum">
                  {key === 'cited' && citation === 'pending' ? '待核实' : (counts[key] ?? '未记录')}
                </span>
              </Button>
            ))}
          </div>
          <motion.div
            key={scope}
            aria-live="polite"
            initial={reduced ? false : { opacity: 0.85 }}
            animate={{ opacity: 1 }}
            transition={softIn}
            className="divide-y divide-border"
          >
            {results[scope].map((item) => (
              <SourceRow key={item.id} item={item} citation={citation} current={current} onLocate={onLocate} />
            ))}
            {!results[scope].length && (
              <p className="py-2 text-xs text-muted-foreground">
                {scope === 'cited' ? (known ? '暂未记录引用' : '暂无可核实的引用') : '暂未记录入选资料'}
              </p>
            )}
          </motion.div>
        </>
      )}
      {(providers.length > 0 || (items.length > 0 && modes[data.mode])) && (
        <div className="text-xs text-muted-foreground">
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="px-1"
            aria-expanded={channelsOpen}
            onClick={() => setChannelsOpen(!channelsOpen)}
          >
            <Search aria-hidden className="h-3.5 w-3.5" />
            搜索词与渠道
            <ChevronDown
              aria-hidden
              className={cn('h-3.5 w-3.5 motion-safe:transition-transform', channelsOpen && 'rotate-180')}
            />
          </Button>
          {channelsOpen && (
            <motion.div
              initial={reduced ? false : { opacity: 0.85 }}
              animate={{ opacity: 1 }}
              transition={softIn}
              className="space-y-2 pt-1"
            >
              {modes[data.mode] && <p>{modes[data.mode]}</p>}
              {providers.map((p, i) => (
                <div key={i} className="space-y-1">
                  {p.query && <p className="text-foreground">搜索词「{p.query}」</p>}
                  <p>
                    {channel(p.provider)} · {providerStates[p.state]}
                    {p.cached && ' · 缓存'}
                    {' · 返回 '}
                    {p.raw_count ?? '未记录'}
                    {' · 筛选后 '}
                    {p.kept_count ?? '未记录'}
                  </p>
                </div>
              ))}
            </motion.div>
          )}
        </div>
      )}
    </div>
  )
}
