import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode, type Ref } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { motion, useReducedMotion } from 'framer-motion'
import { ChevronDown, Globe, Layers, ShieldCheck, Workflow, type LucideIcon } from 'lucide-react'
import { cn } from '@/lib/utils'
import { apiJson } from '@/api/client'
import { subscribeEvents } from '@/api/sse'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ThinkingDots } from '@/components/ui/thinking-dots'
import { softIn } from '@/lib/motion'
import { DraftAiStatus } from './draft-ai-status'
import { HistoryBasis, BasisStatus } from './history-basis'
import { ReadingContext, useReadingState, type ReadingPosition } from './history-reading'
import { HistoryDiscussion, Revision } from './history-discussion'
import { HistorySources } from './history-sources'
import { HistoryQuality, QualityStatus, type QualityActions } from './history-quality'
import type { GenerationRun } from './generation-run-panels'
import { NEAR_BOTTOM_PX } from './discuss-follow'
import {
  finalReview,
  hasReviewQuote,
  isLive,
  recordLabel,
  stageLabels,
  statusLabels,
  type HistoryDetail,
  type HistoryIndex,
  type HistoryRecord,
  type HistoryView,
  type SourcesData,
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
      if (result.view === 'thinking' && (!result.data?.basis || !result.data.sources || !result.data.discussion))
        throw new Error('记录不完整')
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

function sourceSummary(data: SourcesData): string {
  if (data.partial) return '部分渠道未成功'
  if (data.state === 'searching') return '搜索中'
  if (data.state === 'not_needed') return '无需联网'
  if (data.state === 'disabled') return '未开启'
  if (data.state === 'failed') return '搜索失败'
  if (data.state === 'empty' || data.state === 'filtered') return '无符合条件的结果'
  if (data.citation_state === 'pending') return '引用待核实'
  const label = data.citation_state === 'initial' ? '初稿引用' : '已引用'
  return data.counts.cited != null ? `${label} ${data.counts.cited} 条` : '引用未记录'
}

function Section({
  sectionRef,
  title,
  summary,
  icon: Icon,
  open,
  toggle,
  children,
  afterOpen
}: {
  sectionRef?: Ref<HTMLElement>
  title: string
  summary: ReactNode
  icon: LucideIcon
  open: boolean
  toggle: () => void
  afterOpen?: () => void
  children: ReactNode
}) {
  const id = useId()
  const reduced = useReducedMotion()
  return (
    <section ref={sectionRef} className="min-w-0 border-b border-border py-2 last:border-b-0">
      <button
        type="button"
        aria-label={title}
        aria-expanded={open}
        aria-controls={id}
        onClick={toggle}
        className="flex min-h-11 w-full items-center gap-2 rounded-md text-left text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring md:min-h-9"
      >
        <Icon className="h-4 w-4 shrink-0 text-accent" />
        {title}
        <span className="ml-auto text-right text-xs font-normal text-muted-foreground">{summary}</span>
        <ChevronDown
          className={cn(
            'h-4 w-4 shrink-0 text-muted-foreground motion-safe:transition-transform',
            !open && '-rotate-90'
          )}
        />
      </button>
      <motion.div
        id={id}
        initial={false}
        inert={!open}
        onAnimationComplete={open ? afterOpen : undefined}
        aria-hidden={!open}
        animate={{ height: open ? 'auto' : 0, opacity: open ? 1 : 0 }}
        transition={reduced ? { duration: 0 } : softIn}
        className="overflow-hidden"
      >
        <div className="pb-2 pt-1">{children}</div>
      </motion.div>
    </section>
  )
}

// 报告在时间线之后，新增步骤只跟随到创作过程的末尾。
function processEnd(node: HTMLElement, section: HTMLElement) {
  return section.offsetTop + section.offsetHeight - node.clientHeight
}

function nearProcessEnd(node: HTMLElement, section: HTMLElement) {
  return Math.abs(processEnd(node, section) - node.scrollTop) <= NEAR_BOTTOM_PX
}

function ReadingArea({
  record,
  data,
  saved,
  onLocate,
  actions,
  notice,
  revision,
  action
}: {
  record: HistoryRecord
  data: Extract<HistoryDetail, { view: 'thinking' }>['data']
  saved: ReadingPosition
  onLocate: (id: string, quote: SourceQuote) => Promise<string>
  actions?: QualityActions
  notice?: string
  revision: ReactNode
  action: ReactNode
}) {
  const { basis, sources, discussion, quality } = data
  const report = { record, discussion, quality, actions, notice }
  const [closed, setClosed] = useReadingState<string[]>('closed', [])
  const viewport = useRef<HTMLDivElement>(null)
  const process = useRef<HTMLElement>(null)
  const follow = useRef(false)
  const [pending, setPending] = useState(false)
  const reduced = useReducedMotion()
  const processOpen = !closed.includes('discussion')
  const latest = useRef(discussion.steps)
  const reveal = useRef(false)
  useLayoutEffect(() => {
    const node = viewport.current!
    node.scrollTop = saved.top ?? 0
    follow.current = node.scrollTop > 0 && nearProcessEnd(node, process.current!)
    return () => {
      saved.top = node.scrollTop
    }
  }, [saved])
  useLayoutEffect(() => {
    if (latest.current === discussion.steps) return
    latest.current = discussion.steps
    const node = viewport.current!
    const end = processEnd(node, process.current!)
    if (processOpen && follow.current) node.scrollTop = end
    else if (!processOpen || end > node.scrollTop || end + node.clientHeight < node.scrollTop) setPending(true)
  }, [discussion.steps, processOpen])

  function section(name: string) {
    return {
      open: !closed.includes(name),
      toggle: () => {
        follow.current = false
        setClosed((prev) => (prev.includes(name) ? prev.filter((n) => n !== name) : [...prev, name]))
      }
    }
  }
  function showLatest() {
    const node = viewport.current!
    node.scrollTo({ top: processEnd(node, process.current!), behavior: reduced ? 'auto' : 'smooth' })
    setPending(false)
  }
  const stage = record.stage && stageLabels[record.stage]
  const progress = isLive(record) && stage ? stage : statusLabels[record.status]
  return (
    <div className="relative min-h-32 flex-1">
      <motion.div
        ref={viewport}
        role="region"
        aria-label="记录内容"
        tabIndex={0}
        initial={{ opacity: 0.85, y: reduced ? 0 : 5 }}
        animate={{ opacity: 1, y: 0 }}
        transition={softIn}
        className="relative h-full overflow-y-auto overscroll-contain pr-1 outline-none focus-visible:ring-1 focus-visible:ring-accent"
        onScroll={(e) => {
          follow.current = processOpen && nearProcessEnd(e.currentTarget, process.current!)
          if (follow.current) setPending(false)
        }}
      >
        <Section
          {...section('basis')}
          title="创作依据"
          icon={Layers}
          summary={<BasisStatus data={basis} running={isLive(record)} />}
        >
          <HistoryBasis data={basis} running={isLive(record)} />
        </Section>
        <Section {...section('sources')} title="联网搜索" icon={Globe} summary={sourceSummary(sources)}>
          <HistorySources data={sources} current={record.current} onLocate={onLocate} />
        </Section>
        <Section
          {...section('discussion')}
          sectionRef={process}
          title="AI 创作过程"
          icon={Workflow}
          summary={progress}
          afterOpen={() => {
            if (reveal.current) {
              reveal.current = false
              showLatest()
            }
          }}
        >
          <HistoryDiscussion data={discussion} record={record} revision={revision} quality={quality} />
          {action && <div className="mt-3">{action}</div>}
        </Section>
        <Section {...section('quality')} title="质量检查" icon={ShieldCheck} summary={<QualityStatus {...report} />}>
          <HistoryQuality {...report} />
        </Section>
      </motion.div>
      {pending && (
        <Button
          className="absolute bottom-2 left-1/2 -translate-x-1/2 shadow-md"
          size="sm"
          onClick={() => {
            if (processOpen) showLatest()
            else {
              reveal.current = true
              section('discussion').toggle()
            }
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
  selected?: string
  select: (key: string) => void
  debate: DebateState | null
  running: boolean
  legacyAction?: ReactNode
  onUnavailable: () => void
  onRunning: () => void
  onLocate: (quote: SourceQuote, saved: Draft, replacement?: string) => string
  editor: {
    run: GenerationRun | null
    revision?: string
    blocked?: string
    busy: boolean
    apply: (index: number) => void
  }
  positions: Record<string, ReadingPosition>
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
  running,
  debate,
  selected,
  select,
  onUnavailable,
  onRunning,
  onLocate,
  editor,
  legacyAction,
  positions
}: Props & { owner: number }) {
  const client = useQueryClient()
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

  const detail = useHistoryDetail(owner, draftId, record, 'thinking')
  const denied = [list.error, detail.error].some(unavailable)
  useEffect(() => {
    if (denied) onUnavailable()
  }, [denied, onUnavailable])
  const locateRequest = useRef<AbortController | null>(null)
  useLayoutEffect(() => () => locateRequest.current?.abort(), [key, editor.busy, editor.blocked, editor.revision])
  const run = editor.run
  async function locate(id: string | null, quote: SourceQuote, replacement?: string): Promise<string> {
    locateRequest.current?.abort()
    const controller = new AbortController()
    locateRequest.current = controller
    try {
      const [latest, saved, freshRun] = await Promise.all([
        detail.refetch({ throwOnError: true }),
        apiJson<Draft>(`/api/drafts/${draftId}`, { signal: controller.signal }),
        id === null
          ? apiJson<GenerationRun>(`/api/drafts/${draftId}/generation-runs/latest`, {
              signal: controller.signal
            }).catch((error) => {
              if (error.status === 404) return null
              throw error
            })
          : null
      ])
      if (controller.signal.aborted) return ''
      if (saved.creator_id != null && saved.creator_id !== owner) {
        onUnavailable()
        return ''
      }
      const result = latest.data
      if (result?.view !== 'thinking' || !result.record.current || saved.id !== draftId) return '稿件已修改'
      if (id === null) {
        if (
          !freshRun?.current ||
          freshRun.draft_id !== draftId ||
          freshRun.run_id !== run?.run_id ||
          key !== `generation:${freshRun.run_id}` ||
          freshRun.base_version !== run.base_version ||
          freshRun.base_hash !== run.base_hash ||
          saved.creator_id !== owner ||
          saved.version !== run.base_version ||
          !saved.edit_revision ||
          saved.edit_revision !== editor.revision ||
          saved.status === 'archived' ||
          freshRun.status !== run.status ||
          freshRun.stage !== 'done' ||
          result.record.status !== run.status ||
          saved.debate?.state === 'running' ||
          freshRun.undo_version_id
        )
          return '稿件或审稿记录已变化，请重新核对'
        const review = finalReview(result.data.discussion, result.data.quality)
        if (!review?.executed || !hasReviewQuote(review, quote.text, replacement)) return '未能核对原句'
        if (replacement !== undefined && freshRun.attempts?.composition_version === 'R-284')
          return '改句建议已变化，请重新核对'
        return onLocate(quote, saved, replacement)
      }
      if (result.data.sources.citation_state !== 'confirmed') return '稿件已修改'
      const source = result.data.sources.items.find((s) => s.id === id && s.cited)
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
  const result = detail.data?.view === 'thinking' ? detail.data : null
  const report = result?.data
  const review = report && finalReview(report.discussion, report.quality)
  const selectedRun =
    run &&
    run.draft_id === draftId &&
    key === `generation:${run.run_id}` &&
    !items.some((item) => item.kind === 'generation' && Number(item.record_key.split(':')[1]) > run.run_id)
  let notice: string | undefined
  let actions: QualityActions | undefined
  if (result && review?.executed && !isLive(result.record)) {
    if (!selectedRun) notice = '当时的检查结果，仅供回看'
    else if (editor.blocked) notice = editor.blocked
    else if (!run.current || !result.record.current || run.undo_version_id)
      notice = '当前稿需复核，以下为当时的检查结果'
    else if (
      running ||
      active ||
      list.isError ||
      detail.isError ||
      !editor.revision ||
      !run.base_hash ||
      run.base_version == null ||
      run.stage !== 'done' ||
      run.status !== result.record.status
    )
      notice = '暂时无法核对当前稿，仅供回看'
    else {
      const revised = run.attempts?.composition_version === 'R-284'
      const checkQuote = (text: string, replacement?: string) =>
        locate(null, { field: 'script', text, location: 'unique' }, replacement)
      actions = {
        busy: editor.busy,
        onLocate: checkQuote,
        onReplace: revised ? undefined : checkQuote,
        onApply: revised && run.can_apply_edit ? editor.apply : undefined
      }
    }
  }
  const live = isLive(record)
  const positionKey = `${owner}:${draftId}:${key}`
  const saved = record && (positions[positionKey] ??= { fields: new Map<string, unknown>() })
  const hasGeneration = items.some((item) => item.kind === 'generation')
  const action = !hasGeneration && !running && !active && (!items.length || key === latest) && legacyAction
  return (
    <div className="flex h-full min-w-0 flex-col gap-3">
      {running && !active && selected == null && debate && <DraftAiStatus debate={debate} />}
      {list.isError && <LoadError retry={() => void list.refetch()} />}
      {items.length > 0 ? (
        <>
          <div className="flex shrink-0 flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <select
              aria-label="创作记录"
              value={record?.record_key ?? ''}
              onChange={(e) => select(e.target.value)}
              className="h-11 min-w-0 max-w-full flex-1 basis-full truncate sm:basis-60 rounded-lg border border-border bg-card px-2 text-sm text-foreground md:h-9"
            >
              {!record && (
                <option value="" disabled>
                  请选择要查看的创作记录
                </option>
              )}
              {items.map((item) => (
                <option key={item.record_key} value={item.record_key}>
                  {recordLabel(item, item.record_key === key)}
                </option>
              ))}
            </select>
            {record?.current === true && <Badge>与保存稿一致</Badge>}
            {record?.current === false && <Badge variant="outline">历史稿</Badge>}
            {record && (
              <Badge variant={live ? 'default' : 'secondary'}>
                {live && <ThinkingDots />}
                {statusLabels[record.status]}
              </Badge>
            )}
          </div>
          {!record && <p className="text-xs text-muted-foreground">无法确认所属轮次，请选择创作记录。</p>}
          {latest && key !== latest && (
            <Button size="sm" variant="outline" onClick={() => select(latest)}>
              {active ? '新任务进行中，查看最新记录' : '查看最新记录'}
            </Button>
          )}
          {record?.reverted && <Badge variant="warning">已回退</Badge>}
          {record?.notice && record.notice !== result?.data.discussion.notice && (
            <p className="text-xs text-muted-foreground">{record.notice}</p>
          )}
          {record && active === key && debate?.state === 'running' && <DraftAiStatus debate={debate} />}
          {record && detail.isPending && <Loading />}
          {record && detail.isError && <LoadError retry={() => void detail.refetch()} />}
          {saved && result && (
            <ReadingContext.Provider key={positionKey} value={saved}>
              <ReadingArea
                saved={saved}
                record={result.record}
                data={result.data}
                onLocate={locate}
                actions={actions}
                notice={notice}
                action={!list.isError && action}
                revision={
                  result.record.has_revision && (
                    <RevisionDetail
                      owner={owner}
                      draftId={draftId}
                      record={result.record}
                      onUnavailable={onUnavailable}
                    />
                  )
                }
              />
            </ReadingContext.Provider>
          )}
        </>
      ) : (
        !list.isError &&
        (running ? (
          !debate && <Loading />
        ) : (
          <p className="py-6 text-center text-sm text-muted-foreground">这篇文案还没有创作记录</p>
        ))
      )}
      {!list.isError && !items.length && action}
    </div>
  )
}

function RevisionDetail({
  owner,
  draftId,
  record,
  onUnavailable
}: {
  owner: number
  draftId: number
  record: HistoryRecord
  onUnavailable: () => void
}) {
  const [expanded, setExpanded] = useReadingState('revision', false)
  const revision = useHistoryDetail(owner, draftId, record, 'revision', expanded)
  const denied = unavailable(revision.error)
  useEffect(() => {
    if (denied) onUnavailable()
  }, [denied, onUnavailable])
  if (denied) return null
  return (
    <div className="space-y-2">
      <Button variant="outline" size="sm" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        {expanded ? '收起补写前后正文' : '查看补写前后正文'}
      </Button>
      {expanded && revision.isPending && <Loading />}
      {expanded && revision.isError && <LoadError retry={() => void revision.refetch()} />}
      {expanded && revision.data?.view === 'revision' && <Revision data={revision.data.data} />}
    </div>
  )
}
