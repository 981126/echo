import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { motion, useReducedMotion } from 'framer-motion'
import { apiJson } from '@/api/client'
import { subscribeEvents } from '@/api/sse'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ThinkingDots } from '@/components/ui/thinking-dots'
import { softIn } from '@/lib/motion'
import { DraftAiStatus } from './draft-ai-status'
import { HistoryDiscussion, Revision } from './history-discussion'
import { HistorySources } from './history-sources'
import { isNearBottom } from './discuss-follow'
import {
  isLive,
  recordLabel,
  stageLabels,
  statusLabels,
  type HistoryDetail,
  type HistoryIndex,
  type HistoryRecord,
  type HistoryView,
  type SourceQuote
} from './history'
import type { DebateState, Draft } from './types'

function unavailable(error: unknown): boolean {
  const status = (error as { status?: number } | null)?.status
  return status === 403 || status === 404
}

function LoadError({ retry }: { retry: () => void }) {
  return (
    <div role="alert" className="flex flex-wrap items-center gap-2 text-sm text-warning">
      记录读取失败
      <Button variant="outline" size="sm" onClick={retry}>
        重新加载
      </Button>
    </div>
  )
}

function Loading() {
  return (
    <p role="status" className="flex items-center gap-2 p-3 text-sm text-muted-foreground">
      <ThinkingDots />
      正在读取记录…
    </p>
  )
}

function useHistoryDetail(
  owner: number,
  draft: number,
  record: HistoryRecord | undefined,
  view: HistoryView,
  enabled = true
) {
  const key = record?.record_key
  const query = useQuery({
    queryKey: ['draft-history', owner, draft, key, view],
    queryFn: async ({ signal }) => {
      const result = await apiJson<HistoryDetail>(
        `/api/drafts/${draft}/history/${encodeURIComponent(key!)}?view=${view}`,
        { signal }
      )
      if (result.draft_id !== draft || result.record?.record_key !== key || result.view !== view)
        throw new Error('记录不匹配')
      return result
    },
    enabled: enabled && !!key,
    gcTime: 0,
    retry: false,
    refetchInterval: (q) => (!unavailable(q.state.error) && isLive(record) ? 3000 : false)
  })
  const previous = useRef(record)
  const { refetch } = query
  useEffect(() => {
    if (enabled && key && key === previous.current?.record_key && isLive(previous.current) && !isLive(record))
      void refetch()
    previous.current = record
  }, [enabled, key, record, refetch])
  return query
}

function ReadingArea({
  live,
  updates,
  saved,
  children
}: {
  live: boolean
  updates: unknown
  saved: { top?: number }
  children: ReactNode
}) {
  const viewport = useRef<HTMLDivElement>(null)
  const follow = useRef(true)
  const [pending, setPending] = useState(false)
  const reduced = useReducedMotion()
  useLayoutEffect(() => {
    const node = viewport.current!
    if (saved.top != null) node.scrollTop = saved.top
    else if (live) node.scrollTop = node.scrollHeight
    follow.current = isNearBottom(node)
    return () => {
      saved.top = node.scrollTop
    }
    // 只在进入记录时恢复阅读位置，轮询不重置。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  const previous = useRef(updates)
  useLayoutEffect(() => {
    if (previous.current === updates) return
    previous.current = updates
    const node = viewport.current!
    if (follow.current) node.scrollTop = node.scrollHeight
    else setPending(true)
  }, [updates])
  return (
    <div className="relative">
      <motion.div
        ref={viewport}
        role="region"
        aria-label="记录内容"
        tabIndex={0}
        initial={{ opacity: 0.85, y: reduced ? 0 : 5 }}
        animate={{ opacity: 1, y: 0 }}
        transition={softIn}
        className="max-h-[55dvh] overflow-y-auto overscroll-contain pr-1 outline-none focus-visible:ring-1 focus-visible:ring-accent"
        onScroll={(e) => {
          follow.current = isNearBottom(e.currentTarget)
          if (follow.current) setPending(false)
        }}
      >
        {children}
      </motion.div>
      {pending && (
        <Button
          className="absolute bottom-2 left-1/2 -translate-x-1/2 shadow-md"
          size="sm"
          onClick={() => {
            const node = viewport.current!
            node.scrollTo({ top: node.scrollHeight, behavior: reduced ? 'auto' : 'smooth' })
            setPending(false)
          }}
        >
          有新消息 ↓
        </Button>
      )}
    </div>
  )
}

interface Props {
  draftId: number
  view: 'discussion' | 'sources'
  selected?: string
  select: (key: string) => void
  debate: DebateState | null
  running: boolean
  legacyAction?: ReactNode
  onUnavailable: () => void
  onRunning: () => void
  onLocate: (quote: SourceQuote, saved: Draft) => string
  positions: Record<string, { top?: number }>
}

export function DraftHistory(props: Props) {
  const { draftId, onUnavailable } = props
  const owner = useQuery({
    queryKey: ['creators', 'current'],
    queryFn: ({ signal }) => apiJson<{ id: number | null }>('/api/creators/current', { signal }),
    enabled: draftId > 0,
    retry: false,
    refetchOnMount: 'always'
  })
  const id = owner.data?.id
  const originalOwner = useRef<number | null>(null)
  const denied =
    unavailable(owner.error) || (owner.isSuccess && (!id || (!!originalOwner.current && originalOwner.current !== id)))
  useEffect(() => {
    if (denied) onUnavailable()
    if (id) originalOwner.current = id
  }, [id, denied, onUnavailable])
  if (!draftId) return <p className="py-6 text-center text-sm text-muted-foreground">请先保存草稿，再查看创作记录。</p>
  if (denied) return null
  if (owner.isError) return <LoadError retry={() => void owner.refetch()} />
  if (!id || !owner.isFetchedAfterMount) return <Loading />
  return <HistoryBody {...props} owner={id} key={`${id}:${draftId}`} />
}

function HistoryBody({
  owner,
  draftId,
  view,
  running,
  debate,
  selected,
  select,
  onUnavailable,
  onRunning,
  onLocate,
  legacyAction,
  positions
}: Props & { owner: number }) {
  const client = useQueryClient()
  const [expandedKey, setExpandedKey] = useState('')
  const list = useQuery({
    queryKey: ['draft-history', owner, draftId, 'list'],
    queryFn: async ({ signal }) => {
      const result = await apiJson<HistoryIndex>(`/api/drafts/${draftId}/history`, { signal })
      if (result.draft_id !== draftId) throw new Error('稿件不匹配')
      return result
    },
    gcTime: 0,
    retry: false,
    refetchInterval: (q) => (!unavailable(q.state.error) && (running || q.state.data?.active_key) ? 3000 : false)
  })
  const { refetch } = list
  const wasRunning = useRef(false)
  useEffect(() => {
    if (running !== wasRunning.current) void refetch()
    wasRunning.current = running
    return subscribeEvents((event) => {
      if (event.type !== 'task.update') return
      const payload = event.data.payload as { draft_id?: number } | undefined
      if (Number(payload?.draft_id) === draftId)
        void client.invalidateQueries({ queryKey: ['draft-history', owner, draftId] })
    })
  }, [client, draftId, owner, refetch, running])
  const items = list.data?.items ?? []
  const active = list.data?.active_key
  const latest = active || items[0]?.record_key
  const key = selected ?? latest
  const record = items.find((item) => item.record_key === key)
  useEffect(() => {
    if (selected == null && latest && (active || !running)) select(latest)
  }, [latest, active, running, selected, select])
  const notified = useRef<string | null>(null)
  useEffect(() => {
    if (active && !running && active !== notified.current) onRunning()
    notified.current = active ?? null
  }, [active, onRunning, running])

  const detail = useHistoryDetail(owner, draftId, record, view)
  const expanded = !!record?.has_revision && view === 'discussion' && expandedKey === key
  const revision = useHistoryDetail(owner, draftId, record, 'revision', expanded)
  const denied = [list.error, detail.error, revision.error].some(unavailable)
  useEffect(() => {
    if (denied) onUnavailable()
  }, [denied, onUnavailable])
  const locateRequest = useRef<AbortController | null>(null)
  useEffect(() => () => locateRequest.current?.abort(), [view, key])
  async function locate(id: string, quote: SourceQuote): Promise<string> {
    locateRequest.current?.abort()
    const controller = new AbortController()
    locateRequest.current = controller
    try {
      const [latest, saved] = await Promise.all([
        detail.refetch({ throwOnError: true }),
        apiJson<Draft>(`/api/drafts/${draftId}`, { signal: controller.signal })
      ])
      if (controller.signal.aborted) return ''
      const result = latest.data
      if (
        result?.view !== 'sources' ||
        !result.record.current ||
        result.data.citation_state !== 'confirmed' ||
        saved.id !== draftId
      )
        return '稿件已修改'
      const source = result.data.items.find((s) => s.id === id && s.cited)
      const found = source?.quotes.find((q) => q.field === quote.field && q.text === quote.text)
      if (found?.location === 'multiple') return '有多处相同原句'
      if (found?.location !== 'unique') return '未能核对原句'
      return onLocate(quote, saved)
    } catch (error) {
      if (!controller.signal.aborted && unavailable(error)) onUnavailable()
      return '核对失败，请重试'
    }
  }

  if (denied) return null
  if (list.isPending) return <Loading />
  const result = detail.data
  const live = isLive(record)
  const positionKey = `${key}:${view}`
  const hasGeneration = items.some((item) => item.kind === 'generation')
  const action =
    view === 'discussion' && !hasGeneration && !running && !active && (!items.length || key === latest) && legacyAction
  return (
    <div className="min-w-0 space-y-3">
      {running && !active && selected == null && debate && <DraftAiStatus debate={debate} />}
      {list.isError && <LoadError retry={() => void list.refetch()} />}
      {items.length > 0 ? (
        <>
          <label className="block space-y-1 text-xs text-muted-foreground">
            <span>创作记录</span>
            <select
              aria-label="创作记录"
              value={record?.record_key ?? ''}
              onChange={(e) => select(e.target.value)}
              className="block h-11 w-full min-w-0 truncate rounded-lg border border-border bg-card px-2 text-sm text-foreground md:h-9"
            >
              {!record && (
                <option value="" disabled>
                  请选择要查看的创作记录
                </option>
              )}
              {items.map((item) => (
                <option key={item.record_key} value={item.record_key}>
                  {recordLabel(item)}
                </option>
              ))}
            </select>
          </label>
          {!record && <p className="text-xs text-muted-foreground">无法确认所属轮次，请选择创作记录。</p>}
          {latest && key !== latest && (
            <Button size="sm" variant="outline" onClick={() => select(latest)}>
              {active ? '新任务进行中，查看最新记录' : '查看最新记录'}
            </Button>
          )}
          {record && (
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              {live && <ThinkingDots />}
              <Badge variant={record.quality_passed ? 'success' : 'secondary'}>
                {record.quality_passed ? '已通过' : statusLabels[record.status]}
              </Badge>
              {live && record.stage && <span>{stageLabels[record.stage] || '处理中'}</span>}
              {record.current === false && <Badge variant="outline">历史稿</Badge>}
              {record.reverted && <Badge variant="warning">已回退</Badge>}
              {record.notice && record.notice !== result?.data.notice && <span>{record.notice}</span>}
            </div>
          )}
          {record && active === key && debate?.state === 'running' && <DraftAiStatus debate={debate} />}
          {record && detail.isPending && <Loading />}
          {record && detail.isError && <LoadError retry={() => void detail.refetch()} />}
          {record && result && (
            <ReadingArea key={positionKey} saved={(positions[positionKey] ??= {})} updates={result.data} live={live}>
              {result.view === 'sources' && (
                <HistorySources data={result.data} current={result.record.current} onLocate={locate} />
              )}
              {result.view === 'discussion' && (
                <HistoryDiscussion
                  data={result.data}
                  revision={
                    record.has_revision && (
                      <div className="space-y-2">
                        <Button
                          variant="outline"
                          size="sm"
                          aria-expanded={expanded}
                          onClick={() => setExpandedKey(expanded ? '' : record.record_key)}
                        >
                          {expanded ? '收起补写前后正文' : '查看补写前后正文'}
                        </Button>
                        {expanded && revision.isPending && <Loading />}
                        {expanded && revision.isError && <LoadError retry={() => void revision.refetch()} />}
                        {expanded && revision.data?.view === 'revision' && <Revision data={revision.data.data} />}
                      </div>
                    )
                  }
                />
              )}
            </ReadingArea>
          )}
        </>
      ) : (
        !list.isError &&
        (running ? (
          !debate && <Loading />
        ) : (
          <p className="py-6 text-center text-sm text-muted-foreground">
            {view === 'sources' ? '暂无联网记录' : '暂无讨论记录'}
          </p>
        ))
      )}
      {!list.isError && action}
    </div>
  )
}
