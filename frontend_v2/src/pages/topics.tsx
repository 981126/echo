import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AnimatePresence, motion, MotionConfig } from 'framer-motion'
import { RefreshCw, Shuffle, Sparkles, LoaderCircle, Lightbulb } from 'lucide-react'
import { apiJson, ApiError } from '@/api/client'
import { TopicEvidence, type TopicEvidenceData } from './topic-evidence'
import { useTaskScope, type TaskScope } from '@/hooks/use-task-scope'
import { platformName, fmtNum } from '@/lib/format'
import { listVariants, itemVariants } from '@/lib/motion'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { toast } from '@/components/ui/toaster'

interface IdeaItem extends TopicEvidenceData {
  id: number
  title: string
  source: 'hot' | 'comment'
  platform: string
  likes?: number
  heat?: string
  source_kind?: string
  match_state?: 'related' | 'low' | 'unknown'
  score?: number
}
interface Suggestion extends TopicEvidenceData {
  title: string
  angle: string
  reason: string
  track?: 'familiar' | 'explore' | 'raw'
  tier?: 'mine' | 'industry' | 'external'
  question_count?: number
  post_count?: number
}
interface Collection {
  owner_id: number
  generated_at: string
  engine: string
  note?: string
  warnings?: { message: string }[]
  items?: Suggestion[]
  clusters?: Suggestion[]
  counts?: {
    hot: { unique: number }
    mine: { unique: number }
    peer: { unique: number }
    excluded: Record<string, number>
  }
}
interface RefreshResult {
  fetched: number
  generated_at: string
  platforms?: { platform: string; added: number; updated: number; unchanged: number; note?: string }[]
}
interface Generation {
  generating: string | null
  generate: (id: string, title: string, angle: string) => Promise<void>
}
interface AttrTag {
  tag: string
  count: number
  avg_engagement: number
}
interface Attribution {
  by_tag: AttrTag[]
  good_tags: string[]
  draft_count: number
  avg_engagement?: number
}

const normTitle = (s: string) =>
  s
    .normalize('NFKC')
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, '')

function TopicActions({
  id,
  item,
  recommended,
  generating,
  generate
}: Generation & { id: string; item: Suggestion | IdeaItem; recommended?: boolean }) {
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState(false)
  const suggested = 'angle' in item ? item.angle : item.title
  const [angle, setAngle] = useState(suggested)
  const mock = 'source_kind' in item && item.source_kind === 'mock'
  return (
    <>
      {'reason' in item && <p className="text-xs leading-relaxed text-muted-foreground">{item.reason}</p>}
      {recommended && !editing && <p className="text-[13px] leading-relaxed">{angle}</p>}
      {editing && (
        <textarea
          aria-label="创作角度"
          rows={2}
          maxLength={2000}
          value={angle}
          onChange={(e) => setAngle(e.target.value)}
          className="w-full resize-y rounded-lg border bg-background px-3 py-2 text-[13px] outline-none focus:border-accent"
        />
      )}
      <div className="flex flex-wrap items-center gap-1">
        <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? '收起依据' : '查看依据'}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => {
            if (editing) setAngle(suggested)
            setEditing(!editing)
          }}
        >
          {editing ? '取消' : '调整角度'}
        </Button>
        <div className="ml-auto flex flex-wrap items-center justify-end gap-1">
          {!mock && <span className="text-xs text-muted-foreground">预计口播至少 1 分钟</span>}
          <Button
            size="sm"
            variant={recommended ? 'secondary' : 'ghost'}
            disabled={!!generating || !item.title.trim() || !angle.trim() || mock}
            onClick={() => void generate(id, item.title, angle.trim())}
          >
            {generating === id ? (
              <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Sparkles className="h-3.5 w-3.5" />
            )}
            {mock ? '模拟数据' : generating === id ? '提交中…' : '生成文案'}
          </Button>
        </div>
      </div>
      <AnimatePresence initial={false}>
        {open && (
          <motion.div
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: 'auto', opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.18 }}
            className="overflow-hidden"
          >
            <div className="rounded-lg bg-muted/50 p-3">
              <TopicEvidence evidence={item} />
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </>
  )
}

function Recommendations({
  scope,
  heading,
  stale,
  ...actions
}: Generation & { scope: TaskScope<Collection>; heading: string; stale?: boolean }) {
  const { data, taskId, error, running } = scope
  if (!data && !error && !running) return null
  const cards = (data?.items ?? data?.clusters ?? []).map((item, i) => ({ item, id: 'task:' + taskId + ':' + i }))
  const sections = data?.clusters
    ? [
        { name: '我的观众', rows: cards.filter((c) => c.item.tier === 'mine') },
        { name: '同行观众', rows: cards.filter((c) => c.item.tier !== 'mine') }
      ]
    : [{ name: '', rows: cards }]
  const counts = data?.counts
  return (
    <section className="space-y-2 text-[13px]">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-medium">{heading}</h3>
        {running && (
          <span role="status" className="animate-pulse text-xs text-accent">
            正在整理…
          </span>
        )}
        {data && (
          <span className="text-xs text-muted-foreground">
            {data.engine === 'llm' ? 'AI 归纳' : '本地整理'} · {data.generated_at?.replace('T', ' ').slice(0, 16)}
          </span>
        )}
      </div>
      {error && (
        <p role="alert" className="text-destructive">
          {error}，可点击上方按钮重试
        </p>
      )}
      {stale && data && <p className="text-accent">热点已更新，可重新生成</p>}
      {counts && (
        <div className="text-xs text-muted-foreground">
          去重后 · 本人 {counts.mine.unique} 种原话 · 同行 {counts.peer.unique} 种原话
          {!data?.clusters && ' · 平台线索 ' + counts.hot.unique + ' 条'}
          {Object.entries(counts.excluded).map(([label, n]) => (
            <span key={label}>
              {' '}
              · {label} {n}
            </span>
          ))}
        </div>
      )}
      {data?.warnings?.map((w) => (
        <p className="text-xs text-muted-foreground" key={w.message}>
          {w.message}
        </p>
      ))}
      {data?.note && <p className="text-muted-foreground">{data.note}</p>}
      {sections.map(({ name, rows }) => (
        <div key={name} className="space-y-2">
          {name && <h4 className="text-xs font-medium">{name}</h4>}
          {name && !rows.length && (
            <p className="text-muted-foreground">本期没有合适的{name === '我的观众' ? '本人' : '同行'}评论</p>
          )}
          <div className="grid items-start gap-2 xl:grid-cols-2">
            {rows.map(({ item, id }) => (
              <motion.article
                key={id}
                initial={{ opacity: 0.85, y: 3 }}
                animate={{ opacity: 1, y: 0 }}
                className="min-w-0 space-y-2 break-words rounded-xl border border-border p-3"
              >
                <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                  {item.track === 'explore' && <Badge variant="success">拓展尝试</Badge>}
                  {item.track === 'familiar' && <Badge variant="secondary">熟悉方向</Badge>}
                  {item.sources?.some((s) => s.kind === 'hot') && (
                    <Badge variant="secondary">
                      {item.sources.some((s) => s.source_kind === 'trend')
                        ? '热榜'
                        : item.sources.some((s) => s.source_kind === 'suggestion')
                          ? '搜索联想'
                          : '平台收录'}
                    </Badge>
                  )}
                  {!!item.question_count && (
                    <span>
                      {item.question_count} 种原话 · {item.post_count} 条作品
                    </span>
                  )}
                </div>
                <h4 className="text-sm font-medium">{item.title}</h4>
                <TopicActions id={id} item={item} recommended {...actions} />
              </motion.article>
            ))}
          </div>
        </div>
      ))}
    </section>
  )
}

export default function TopicsPage() {
  const owner = useQuery({
    queryKey: ['creators', 'current'],
    queryFn: () => apiJson<{ id: number | null }>('/api/creators/current')
  })
  if (owner.isLoading) return <Skeleton className="h-40 w-full" />
  if (!owner.data?.id)
    return (
      <p className="p-6 text-muted-foreground">
        {owner.isError ? '主博主加载失败，请刷新重试' : '请先在博主管理中选择主博主'}
      </p>
    )
  return (
    <MotionConfig reducedMotion="user">
      <OwnerTopics key={owner.data.id} ownerId={owner.data.id} />
    </MotionConfig>
  )
}

function OwnerTopics({ ownerId }: { ownerId: number }) {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const [sourceTab, setSourceTab] = useState('all')
  const [batch, setBatch] = useState(0)
  const [attr, setAttr] = useState<Attribution | null>(null)
  const [attrLoading, setAttrLoading] = useState(false)
  const [generating, setGenerating] = useState<string | null>(null)

  // R-202：内容机会/抓取/回填改为后台任务，scope 存在 sessionStorage → 切页/刷新可恢复
  const packScope = useTaskScope<Collection>('opportunity_weekly.' + ownerId, ownerId)
  const clustersScope = useTaskScope<Collection>('opportunity_clusters.' + ownerId, ownerId)
  const gapScope = useTaskScope<Collection>('opportunity_gap.' + ownerId, ownerId)
  const backfillScope = useTaskScope<{ linked: number; with_performance: number }>('publish_backfill.' + ownerId)
  const hotScope = useTaskScope<RefreshResult>('hot_refresh.' + ownerId)

  const hotQ = useQuery({
    queryKey: ['topics', 'hot', ownerId],
    queryFn: () => apiJson<{ items: IdeaItem[] }>('/api/topics/hot')
  })
  const poolQ = useQuery({
    queryKey: ['topic-pool', ownerId],
    queryFn: () => apiJson<{ items: IdeaItem[] }>('/api/platform/topic-pool')
  })
  const coveredQ = useQuery({
    queryKey: ['opportunities', 'covered', ownerId],
    queryFn: () => apiJson<{ titles: string[] }>('/api/opportunities/covered?limit=300')
  })

  async function refreshHot() {
    const r = await hotScope.run('/api/topics/refresh')
    if (r) {
      if (r.fetched) toast.success('已抓取 ' + r.fetched + ' 条热点')
      else toast.error('未取到新热点，已保留原结果')
      qc.invalidateQueries({ queryKey: ['topics'] })
      qc.invalidateQueries({ queryKey: ['topic-pool'] })
    }
  }

  const coveredNorm = useMemo(
    () => (coveredQ.data?.titles ?? []).map(normTitle).filter((t) => t.length >= 4),
    [coveredQ.data]
  )
  const isMaybeRepeated = (title: string) => {
    const n = normTitle(title)
    if (n.length < 4) return false
    return coveredNorm.some((c) => n.includes(c) || c.includes(n))
  }

  // 灵感池：评论（topic-pool）+ 热榜（hot），按来源过滤，「换一批」轮转
  const ideas = useMemo(() => {
    const comments: IdeaItem[] = (poolQ.data?.items ?? []).filter((i) => i.source === 'comment')
    const hots: IdeaItem[] = (hotQ.data?.items ?? []).map((h) => ({ ...h, source: 'hot' }))
    // 相关度优先 + 评论/热榜交错
    const sortByScore = (a: IdeaItem[]) =>
      [...a].sort(
        (x, y) =>
          Number(y.match_state === 'related') - Number(x.match_state === 'related') || (y.score ?? 0) - (x.score ?? 0)
      )
    const c = sortByScore(comments)
    const h = sortByScore(hots)
    const merged: IdeaItem[] = []
    const max = Math.max(c.length, h.length)
    for (let i = 0; i < max; i++) {
      if (c[i]) merged.push(c[i])
      if (h[i]) merged.push(h[i])
    }
    return merged
  }, [poolQ.data, hotQ.data])

  const shown = useMemo(() => {
    const filtered =
      sourceTab === 'all'
        ? ideas
        : ideas.filter((i) => (sourceTab === 'hot' ? i.source === 'hot' : i.source === 'comment'))
    const n = 10
    if (filtered.length <= n) return filtered
    const off = (batch * n) % filtered.length
    return [...filtered.slice(off), ...filtered.slice(0, off)].slice(0, n)
  }, [ideas, sourceTab, batch])

  function loadPack() {
    void packScope.run('/api/opportunities/weekly?limit=20')
  }

  function loadClusters() {
    void clustersScope.run('/api/opportunities/comments?limit=15')
  }

  function loadGap() {
    void gapScope.run('/api/opportunities/gap?limit=6')
  }

  async function loadAttr() {
    setAttrLoading(true)
    try {
      const r = await apiJson<Attribution>('/api/opportunities/attribution?limit=15')
      setAttr(r)
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setAttrLoading(false)
    }
  }

  function backfillLinks() {
    void backfillScope.run('/api/drafts/publish-links/apply').then((r) => {
      if (r) {
        toast.success(`已自动关联历史发布 ${r.linked} 篇，回填表现 ${r.with_performance} 篇`)
        void loadAttr()
      }
    })
  }

  async function generate(id: string, topic: string, angle: string) {
    if (generating) return
    setGenerating(id)
    try {
      const data = await apiJson<{ draft_id: number }>('/api/drafts/generate-async', {
        method: 'POST',
        body: JSON.stringify({ topic, origin: { kind: 'topic', source_id: id, angle } })
      })
      navigate('/drafts?id=' + data.draft_id)
    } catch (e) {
      const message = e instanceof Error ? e.message : '提交失败'
      const expired = e instanceof ApiError && (e.status === 404 || (e.status === 409 && message.includes('已失效')))
      toast.error(expired ? '选题来源已失效，请刷新后重新选择' : message)
    } finally {
      setGenerating(null)
    }
  }

  const actions = { generating, generate }
  const more = ideas.filter((i) => sourceTab === 'all' || i.source === sourceTab).length > 10

  return (
    <motion.div variants={listVariants} initial="initial" animate="animate" className="space-y-6">
      {/* 内容机会（R-185）：观众提问榜 + 每周灵感包 */}
      <motion.section variants={itemVariants}>
        <Card>
          <CardHeader className="flex-row flex-wrap items-center gap-2">
            <Lightbulb className="h-4 w-4 text-accent" />
            <CardTitle>内容机会</CardTitle>
            <CardDescription>评论聚类「观众提问」+ 每周灵感包（自动去掉已讲过的话题）</CardDescription>
            <span className="flex-1" />
            <Button variant="outline" size="sm" onClick={loadClusters} disabled={clustersScope.running}>
              {clustersScope.running ? (
                <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Lightbulb className="h-3.5 w-3.5" />
              )}
              观众提问榜
            </Button>
            <Button size="sm" onClick={loadPack} disabled={packScope.running}>
              {packScope.running ? (
                <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Sparkles className="h-3.5 w-3.5" />
              )}
              生成本周灵感包
            </Button>
            <Button size="sm" variant="outline" onClick={loadGap} disabled={gapScope.running}>
              {gapScope.running ? (
                <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Sparkles className="h-3.5 w-3.5" />
              )}
              找缺口选题
            </Button>
            <Button size="sm" variant="ghost" onClick={loadAttr} disabled={attrLoading}>
              {attrLoading ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : null}
              看表现归因
            </Button>
          </CardHeader>
          <CardContent className="space-y-3">
            <Recommendations scope={clustersScope} heading="观众提问榜" {...actions} />
            <Recommendations
              scope={packScope}
              heading="本周灵感包"
              stale={
                !!hotScope.data?.platforms?.some((p) => p.added || p.updated) &&
                (hotScope.data.generated_at ?? '') > (packScope.data?.generated_at ?? '')
              }
              {...actions}
            />
            <Recommendations scope={gapScope} heading="缺口选题" {...actions} />
            {attr && (
              <div>
                <span className="mb-1.5 block text-xs font-medium text-muted-foreground">
                  表现归因（按标签聚合已发布稿件，越高越值得再做）
                </span>
                {attr.draft_count === 0 || !attr.by_tag.length ? (
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-xs text-muted-foreground">还没有已发布且回填了表现的稿件</span>
                    <Button variant="outline" size="sm" onClick={backfillLinks} disabled={backfillScope.running}>
                      {backfillScope.running ? (
                        <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <RefreshCw className="h-3.5 w-3.5" />
                      )}
                      回填历史发布（按标题自动关联作品）
                    </Button>
                  </div>
                ) : (
                  <div className="flex flex-wrap gap-1.5">
                    {attr.by_tag.map((t) => (
                      <Badge
                        key={t.tag}
                        variant={attr.good_tags.includes(t.tag) ? 'success' : 'secondary'}
                        className="text-xs md:text-[11px]"
                      >
                        {t.tag} · {fmtNum(Math.round(t.avg_engagement))}
                      </Badge>
                    ))}
                  </div>
                )}
              </div>
            )}
            {!clustersScope.data && !packScope.data && !gapScope.data && !attr && (
              <p className="py-3 text-center text-sm text-muted-foreground">
                点上方按钮：看观众反复问什么、生成本周灵感包、让 AI 找缺口选题，或看表现归因
              </p>
            )}
          </CardContent>
        </Card>
      </motion.section>

      {/* 灵感池 */}
      <motion.section variants={itemVariants}>
        <Card>
          <CardHeader className="flex-row flex-wrap items-center gap-2">
            <Lightbulb className="h-4 w-4 text-accent" />
            <CardTitle>灵感池</CardTitle>
            <CardDescription>评论、热榜和搜索联想按人设相关度展示 · 人工挑选</CardDescription>
            <div className="flex-1" />
            <Tabs
              value={sourceTab}
              onValueChange={(tab) => {
                setSourceTab(tab)
                setBatch(0)
              }}
            >
              <TabsList className="h-auto flex-wrap md:h-8">
                <TabsTrigger value="all" className="text-xs">
                  全部
                </TabsTrigger>
                <TabsTrigger value="comment" className="text-xs">
                  只看评论
                </TabsTrigger>
                <TabsTrigger value="hot" className="text-xs">
                  平台线索
                </TabsTrigger>
              </TabsList>
            </Tabs>
            <Tooltip delayDuration={0}>
              <TooltipTrigger asChild>
                <Button variant="outline" size="sm" disabled={!more} onClick={() => setBatch((b) => b + 1)}>
                  <Shuffle className="h-3.5 w-3.5" /> 换一批
                </Button>
              </TooltipTrigger>
              <TooltipContent>轮转展示其它灵感</TooltipContent>
            </Tooltip>
            <Button variant="secondary" size="sm" onClick={refreshHot} disabled={hotScope.running}>
              {hotScope.running ? (
                <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <RefreshCw className="h-3.5 w-3.5" />
              )}
              抓取更新
            </Button>
          </CardHeader>
          <CardContent>
            {!!hotScope.error && (
              <p role="alert" className="text-xs text-destructive">
                {hotScope.error}
              </p>
            )}
            {hotScope.data?.platforms?.map((p) => (
              <p key={p.platform} className="mb-1 text-xs text-muted-foreground">
                {platformName(p.platform, p.platform)} ·{' '}
                {p.note || '新增 ' + p.added + ' · 更新 ' + p.updated + ' · 已收录 ' + p.unchanged}
              </p>
            ))}
            {(hotQ.isError || poolQ.isError) && (
              <p role="alert" className="text-xs text-destructive">
                部分灵感读取失败，请刷新重试
              </p>
            )}
            {hotQ.isLoading || poolQ.isLoading ? (
              <div className="space-y-2">
                {Array.from({ length: 5 }).map((_, i) => (
                  <Skeleton key={i} className="h-9 w-full" />
                ))}
              </div>
            ) : !shown.length ? (
              <div className="flex h-24 items-center justify-center text-sm text-muted-foreground">
                {sourceTab === 'comment'
                  ? '暂无评论，请先同步作品评论'
                  : sourceTab === 'hot'
                    ? '今日无热点，可点「抓取更新」'
                    : '暂无灵感，请抓取更新或同步作品评论'}
              </div>
            ) : (
              <motion.ul
                variants={listVariants}
                initial="initial"
                animate="animate"
                className="divide-y divide-border/60"
              >
                {shown.map((it) => (
                  <motion.li
                    key={it.source + '-' + it.id}
                    initial={{ opacity: 0.8, y: 3 }}
                    animate={{ opacity: 1, y: 0 }}
                    className="space-y-1 py-3"
                  >
                    <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                      {platformName(it.platform, '综合')}
                      <Badge variant="secondary">
                        {it.source === 'comment'
                          ? '我的观众'
                          : it.source_kind === 'suggestion'
                            ? '搜索联想'
                            : it.source_kind === 'trend'
                              ? '热榜'
                              : '平台收录'}
                      </Badge>
                      {it.match_state === 'related' ? (
                        <Badge variant="success">相关</Badge>
                      ) : it.match_state === 'low' ? (
                        '低相关'
                      ) : (
                        '待判断'
                      )}
                      {it.source === 'comment' ? '赞 ' + fmtNum(it.likes ?? 0) : '热度 ' + (it.heat || '暂无')}
                      {isMaybeRepeated(it.title) && <Badge variant="warning">可能已讲</Badge>}
                    </div>
                    <p className="break-words text-[13px]">{it.title}</p>
                    <TopicActions item={it} id={it.source + ':' + it.id} {...actions} />
                  </motion.li>
                ))}
              </motion.ul>
            )}
          </CardContent>
        </Card>
      </motion.section>
    </motion.div>
  )
}
