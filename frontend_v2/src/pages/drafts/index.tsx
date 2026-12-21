import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AnimatePresence, motion, type Variants } from 'framer-motion'
import { Plus, Trash2, PenLine, LoaderCircle, CheckSquare, Sparkles } from 'lucide-react'
import { apiJson } from '@/api/client'
import { useMediaQuery } from '@/hooks/use-media-query'
import { fmtDate, fmtNum } from '@/lib/format'
import { listVariants, itemVariants, EASE_OUT_EXPO, softIn } from '@/lib/motion'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { Checkbox } from '@/components/ui/checkbox'
import { toast } from '@/components/ui/toaster'
import { DraftAiStatus } from './draft-ai-status'
import { EMPTY_DRAFT, type DraftEditState } from './edit-state'
import { modelInfo, srcLabel, srcTitle, type Draft } from './types'

// R-243：编辑器（tiptap/markdown ~600KB chunk）按需加载——列表页首屏不再静态 import edit-drawer；
// 用户点「新建草稿」/点卡片时才加载，页面挂载后用空闲时间预取，点开仍秒开。
const DraftEditDrawer = lazy(() => import('./edit-drawer').then((m) => ({ default: m.DraftEditDrawer })))

const STATUS_TABS = [
  { key: 'draft', label: '草稿' },
  { key: 'used', label: '待制作' },
  { key: 'done', label: '完成' },
  { key: 'archived', label: '废稿' }
] as const

type Status = (typeof STATUS_TABS)[number]['key']

/** R-250：卡片入场动画（stagger 只作用于 opacity/y）；重排动画由 `layout="position"` + 组件 transition 控制。 */
const draftTileVariants: Variants = {
  initial: { opacity: 0, y: 14 },
  animate: (index: number) => ({
    opacity: 1,
    y: 0,
    transition: { duration: 0.34, ease: EASE_OUT_EXPO, delay: Math.min(index, 12) * 0.03 }
  })
}

/** R-258/R-259：瀑布流列数（卡片宽度不固定，随窗口自适应；一行最多 5 个）。
 *  <640 1 列 / 640 2 列 / 1024 3 列 / 1280 4 列 / >=1400 5 列（5 列时卡片仍 >=247px）。 */
function useColumnCount(): number {
  const sm = useMediaQuery('(min-width: 640px)')
  const lg = useMediaQuery('(min-width: 1024px)')
  const xl = useMediaQuery('(min-width: 1280px)')
  const wide = useMediaQuery('(min-width: 1400px)')
  return wide ? 5 : xl ? 4 : lg ? 3 : sm ? 2 : 1
}

/**
 * R-258：按 tab 把草稿分到 N 列（每列尽量少），并按「tab + 草稿 id」记住列号。
 * 删除/改状态时同一 tab 内其余卡片只在本列内上移，不会整墙换列跳动（R-250 的平滑重排保持）。
 */
function useDraftColumns(drafts: Draft[], count: number): Record<Status, Draft[][]> {
  const layout = useRef<{ count: number; col: Record<Status, Map<number, number>> } | null>(null)
  return useMemo(() => {
    const empty = (): Record<Status, Map<number, number>> => ({
      draft: new Map(),
      used: new Map(),
      done: new Map(),
      archived: new Map()
    })
    if (!layout.current || layout.current.count !== count) layout.current = { count, col: empty() }
    const col = layout.current.col
    const out = {} as Record<Status, Draft[][]>
    for (const t of STATUS_TABS) {
      const rows = drafts.filter((d) => d.status === t.key)
      const sizes = Array.from({ length: count }, () => 0)
      for (const d of rows) {
        const c = col[t.key].get(d.id)
        if (c !== undefined && c < count) sizes[c]++
      }
      for (const d of rows) {
        const c = col[t.key].get(d.id)
        if (c !== undefined && c < count) continue
        let best = 0
        for (let i = 1; i < count; i++) if (sizes[i] < sizes[best]) best = i
        col[t.key].set(d.id, best)
        sizes[best]++
      }
      const buckets: Draft[][] = Array.from({ length: count }, () => [])
      for (const d of rows) {
        const c = col[t.key].get(d.id)
        if (c !== undefined && c < count) buckets[c].push(d)
      }
      out[t.key] = buckets
    }
    return out
  }, [drafts, count])
}

/** R-211：「记反馈」行内展开状态（每篇草稿一份） */
interface FeedbackUI {
  open: boolean
  text: string
  saving: boolean
}

/** 卡片上的操作回调（R-173：DraftTile/Actions 提到模块作用域，靠 handlers 传参） */
interface TileHandlers {
  open: (d: Draft) => void
  selectMode: boolean
  toggleSelect: (d: Draft) => void
  setStatus: (d: Draft, status: Status, msg: string) => void
  remove: (d: Draft) => void
  toggleFeedback: (d: Draft) => void
  setFeedbackText: (id: number, text: string) => void
  submitFeedback: (d: Draft) => void
}

const PLATFORM_LABEL: Record<string, string> = { douyin: '抖音', bilibili: 'B站', xiaohongshu: '小红书' }

function Actions({ d, busy, h }: { d: Draft; busy: boolean; h: TileHandlers }) {
  return (
    <div className="flex flex-wrap items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
      {busy && <LoaderCircle className="h-3.5 w-3.5 animate-spin text-accent" />}
      {d.status === 'draft' && (
        <>
          <Button variant="secondary" size="sm" className="h-11 text-xs md:h-7" onClick={() => h.setStatus(d, 'used', '已采用，移入待制作')}>✅ 采用</Button>
          <Button variant="secondary" size="sm" className="h-11 text-xs md:h-7" onClick={() => h.setStatus(d, 'archived', '已移入废稿')}>不采用</Button>
        </>
      )}
      {d.status === 'used' && (
        <>
          <Button size="sm" className="h-11 text-xs md:h-7" onClick={() => h.setStatus(d, 'done', '已完成')}>完成</Button>
          <Button variant="secondary" size="sm" className="h-11 text-xs md:h-7" onClick={() => h.setStatus(d, 'draft', '已退回草稿')}>退回草稿</Button>
          <Button variant="secondary" size="sm" className="h-11 text-xs md:h-7" onClick={() => h.setStatus(d, 'archived', '已移入废稿')}>移入废稿</Button>
        </>
      )}
      {d.status === 'done' && (
        <Button variant="secondary" size="sm" className="h-11 text-xs md:h-7" onClick={() => h.setStatus(d, 'used', '已退回待制作')}>退回待制作</Button>
      )}
      {d.status === 'archived' && (
        <Button variant="secondary" size="sm" className="h-11 text-xs md:h-7" onClick={() => h.setStatus(d, 'draft', '已恢复为草稿')}>恢复为草稿</Button>
      )}
      <Button variant="ghost" size="icon" className="h-11 w-11 text-destructive md:h-7 md:w-7" aria-label="删除草稿" onClick={() => h.remove(d)}>
        <Trash2 className="h-3.5 w-3.5" />
      </Button>
    </div>
  )
}

function DraftTile({
  d,
  index,
  busy,
  fb,
  h,
  selected
}: {
  d: Draft
  index: number
  busy: boolean
  fb: FeedbackUI | undefined
  h: TileHandlers
  selected: boolean
}) {
  const info = modelInfo(d)
  // R-207：红线才是硬问题（标红）；口癖/高频词覆盖率只做诊断（微标，不阻断）
  const redlineHit = d.quality?.passed === false && !d.quality?.mock && !!d.quality?.issues?.length
  const coverage = d.quality?.diagnostics?.style_coverage
  return (
    <motion.article
      layout="position"
      custom={index}
      variants={draftTileVariants}
      initial="initial"
      animate="animate"
      exit={{ opacity: 0, scale: 0.96, transition: { duration: 0.16, ease: EASE_OUT_EXPO } }}
      transition={{ layout: { duration: 0.26, ease: EASE_OUT_EXPO }, duration: 0.26, ease: EASE_OUT_EXPO }}
      onClick={() => (h.selectMode ? h.toggleSelect(d) : h.open(d))}
      className={`group relative cursor-pointer rounded-lg border bg-card p-4 shadow-[var(--shadow-card)] transition-colors hover:border-accent/40 ${
        selected ? 'border-accent ring-2 ring-accent/50' : 'border-border'
      }`}
    >
      {h.selectMode && (
        <div
          className="absolute right-2 top-2 z-10 rounded-md bg-background/90 p-1 shadow-sm"
          onClick={(e) => e.stopPropagation()}
        >
          <Checkbox
            checked={selected}
            onCheckedChange={() => h.toggleSelect(d)}
            className="border-muted-foreground/50 data-[state=checked]:border-accent"
          />
        </div>
      )}
      <div className={`flex items-start gap-2 ${h.selectMode ? 'pr-8' : ''}`}>
        <h3 className="line-clamp-2 flex-1 text-[14px] font-semibold leading-snug">{d.title || '（无标题）'}</h3>
        {/* R-210：纯手写（AI 从未参与）标 */}
        {!!d.pure_manual && (
          <Badge variant="success" className="mt-0.5 shrink-0 text-xs md:text-[10px]">纯手写</Badge>
        )}
      </div>
      <p className="mt-1 truncate text-xs text-muted-foreground">
        {srcLabel(d)}
        {srcTitle(d) ? ` · ${srcTitle(d)}` : ''} · {fmtDate(d.updated_at)}
      </p>
      {!!d.publish_url && (
        <a
          href={d.publish_url}
          target="_blank"
          rel="noreferrer"
          onClick={(e) => e.stopPropagation()}
          className="mt-1 inline-block text-xs md:text-[11px] text-accent hover:underline"
        >
          已发布{d.publish_platform ? ` · ${PLATFORM_LABEL[d.publish_platform] || d.publish_platform}` : ''}
        </a>
      )}
      {!!d.post_id && (() => {
        const metrics = d.performance?.metrics || {}
        const plays = metrics.plays?.value
        const five = metrics.finish_5s_rate?.value
        return (
          <p className="tnum mt-0.5 truncate text-xs md:text-[11px] text-emerald-700 dark:text-emerald-300">
            已发布{d.publish_platform ? ` · ${PLATFORM_LABEL[d.publish_platform] || d.publish_platform}` : ''}
            {plays != null ? ` · 播放 ${fmtNum(plays)}` : ''}
            {five != null ? ` · 5s ${(five * 100).toFixed(0)}%` : ''}
          </p>
        )
      })()}
      {!d.post_id && !!d.performance?.totals && (
        <p className="tnum mt-0.5 text-xs md:text-[11px] text-muted-foreground">
          表现：播放 {fmtNum(d.performance.totals.plays || 0)} · 赞 {fmtNum(d.performance.totals.likes || 0)} · 藏{' '}
          {fmtNum(d.performance.totals.favorites || 0)} · 评 {fmtNum(d.performance.totals.comments || 0)}
        </p>
      )}

      {/* R-173：AI 长任务进行中/中断的状态条 */}
      <DraftAiStatus debate={d.debate} className="mt-2" />

      {!!info && (
        <div className="mt-1.5 flex flex-wrap gap-1">
          <Badge variant="secondary" className="text-xs md:text-[10px]">{info}</Badge>
          {!!d.quality?.fallback && <Badge variant="warning" className="text-xs md:text-[10px]">由备用模型生成</Badge>}
        </div>
      )}
      {(redlineHit || coverage != null) && (
        <div className="mt-1.5 flex flex-wrap items-center gap-1">
          {redlineHit && <Badge variant="destructive" className="text-xs md:text-[10px]">踩红线</Badge>}
          {coverage != null && (
            <Badge
              variant="secondary"
              className="text-xs md:text-[10px] font-normal text-muted-foreground"
              title="口癖/高频词覆盖率（仅诊断，不作为重写依据）"
            >
              像作者 {Math.round(coverage * 100)}%
            </Badge>
          )}
        </div>
      )}
      {!h.selectMode && (
        <div className="mt-3">
          <Actions d={d} busy={busy} h={h} />
        </div>
      )}
      {/* R-211：记反馈（文本评价，AI 在完成/不采用时结合评价学习）；星级/四维/快速反馈已下线 */}
      <div className="mt-2 border-t border-border pt-2" onClick={(e) => e.stopPropagation()}>
        <button
          className="flex min-h-11 cursor-pointer items-center gap-1 text-xs text-muted-foreground transition-colors hover:text-foreground md:min-h-0 md:text-[11px]"
          onClick={() => h.toggleFeedback(d)}
        >
          <PenLine className="h-3 w-3" />
          记反馈
          {!fb?.open && !!d.feedback_comment && <span className="text-accent">· 已写</span>}
        </button>
        <AnimatePresence initial={false}>
          {fb?.open && (
            <motion.div
              key="fb"
              initial={{ height: 0, opacity: 0.4, y: -4 }}
              animate={{ height: 'auto', opacity: 1, y: 0 }}
              exit={{ height: 0, opacity: 0.4, y: -4 }}
              transition={{ duration: 0.2, ease: 'easeOut' }}
              className="overflow-hidden"
            >
              <textarea
                value={fb.text}
                onChange={(e) => h.setFeedbackText(d.id, e.target.value)}
                placeholder="写下你的评价：好在哪 / 差在哪（完成或不采用时，AI 会结合评价复盘学习）"
                rows={3}
                className="mt-1.5 w-full resize-y rounded-md border border-border bg-background px-2 py-1.5 text-xs outline-none focus:border-accent"
              />
              <div className="mt-1 flex items-center gap-2">
                <Button
                  size="sm"
                  className="h-11 px-2 text-xs md:h-6 md:text-[11px]"
                  disabled={fb.saving || !fb.text.trim()}
                  onClick={() => h.submitFeedback(d)}
                >
                  {fb.saving && <LoaderCircle className="h-3 w-3 animate-spin" />}
                  提交评价
                </Button>
                <span className="text-xs md:text-[10px] text-muted-foreground">完成 = 好 / 不采用 = 差，会触发 AI 复盘</span>
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    </motion.article>
  )
}

export default function DraftsPage() {
  const qc = useQueryClient()
  const [params, setParams] = useSearchParams()
  const [tab, setTab] = useState<Status>('draft')
  const [editState, setEditState] = useState<DraftEditState | null>(null)
  // R-243：编辑器 lazy 组件只有「第一次打开」后才挂载（否则 React.lazy 在页面首帧就会拉 chunk）；
  // 挂载后常驻（open=false 时仍保留），关闭动画与原来一致。
  const [drawerMounted, setDrawerMounted] = useState(false)
  const [editDraft, setEditDraft] = useState<Draft | null>(null)
  const [topic, setTopic] = useState<string | null>(null)
  const [generating, setGenerating] = useState(false)
  const [deleteDraft, setDeleteDraft] = useState<Draft | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [fbMap, setFbMap] = useState<Record<number, FeedbackUI>>({})
  const [busyId, setBusyId] = useState(0)
  // R-274：多选批量操作（草稿/待制作/完成/废稿四个 tab 共用）
  const [selectMode, setSelectMode] = useState(false)
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set())
  const [bulkBusy, setBulkBusy] = useState(false)
  const [bulkDeleteOpen, setBulkDeleteOpen] = useState(false)

  // R-243：空闲预取编辑器 chunk（不支持 requestIdleCallback 则 1.2s 后 setTimeout）。
  // 只预取模块、不挂载组件；未打开编辑器前不阻塞首屏。
  useEffect(() => {
    const idleWindow = window as Window & {
      requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number
      cancelIdleCallback?: (id: number) => void
    }
    if (typeof idleWindow.requestIdleCallback === 'function') {
      const idleId = idleWindow.requestIdleCallback(() => void import('./edit-drawer'), { timeout: 2000 })
      return () => idleWindow.cancelIdleCallback?.(idleId)
    }
    const timer = window.setTimeout(() => void import('./edit-drawer'), 1200)
    return () => window.clearTimeout(timer)
  }, [])

  const draftsQ = useQuery({
    queryKey: ['drafts'],
    queryFn: () => apiJson<Draft[]>('/api/drafts?limit=500'),
    refetchOnMount: params.has('id') ? 'always' : true,
    // R-173：只在「确实有草稿在跑 AI 任务」时轮询（讨论/洗稿/回炉/生成），否则不打扰后端
    refetchInterval: (query) => {
      const rows = query.state.data as Draft[] | undefined
      return rows?.some((d) => d.debate?.state === 'running') ? 3000 : false
    }
  })

  const drafts = useMemo(() => draftsQ.data ?? [], [draftsQ.data])
  const refreshDrafts = useCallback(() => void qc.invalidateQueries({ queryKey: ['drafts'] }), [qc])
  const listOf = (s: Status) => drafts.filter((d) => d.status === s)
  // R-258：瀑布流列数 + 按「tab + 草稿 id」稳定的分列结果
  const columnCount = useColumnCount()
  const draftColumns = useDraftColumns(drafts, columnCount)

  function toggleSelect(d: Draft) {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (next.has(d.id)) next.delete(d.id)
      else next.add(d.id)
      return next
    })
  }

  function selectAllInTab() {
    setSelectedIds(new Set(listOf(tab).map((d) => d.id)))
  }

  /** 批量请求按 6 个一组串行，避免一次打满后端连接池 */
  async function patchDrafts(ids: number[], body: Record<string, unknown>) {
    for (let i = 0; i < ids.length; i += 6) {
      await Promise.all(
        ids.slice(i, i + 6).map((id) => apiJson(`/api/drafts/${id}`, { method: 'PATCH', body: JSON.stringify(body) }))
      )
    }
  }

  async function bulkSetStatus(status: Status, msg: string) {
    const ids = [...selectedIds]
    if (!ids.length) return
    setBulkBusy(true)
    try {
      await patchDrafts(ids, { status })
      toast.success(`${msg}（${ids.length} 篇）`)
      setSelectedIds(new Set())
      qc.invalidateQueries({ queryKey: ['drafts'] })
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setBulkBusy(false)
    }
  }

  async function bulkDelete() {
    const ids = [...selectedIds]
    if (!ids.length) return
    setBulkBusy(true)
    try {
      await patchDrafts(ids, { status: 'deleted' })
      toast.success(`已删除 ${ids.length} 篇`)
      setBulkDeleteOpen(false)
      setSelectedIds(new Set())
      qc.invalidateQueries({ queryKey: ['drafts'] })
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setBulkBusy(false)
    }
  }

  // 新稿可能尚未进入列表缓存。保留深链，刷新时重新打开同一篇。
  useEffect(() => {
    const id = Number(params.get('id'))
    if (!id || editState !== null || draftsQ.isFetching) return
    const d = drafts.find((row) => row.id === id)
    if (d) open(d)
  }, [params, editState, drafts, draftsQ.isFetching])

  async function generate() {
    if (!topic?.trim() || generating) return
    setGenerating(true)
    try {
      const result = await apiJson<{ draft_id: number }>('/api/drafts/generate-async', {
        method: 'POST', body: JSON.stringify({ topic: topic.trim() })
      })
      setTopic(null)
      setTab('draft')
      setParams({ id: String(result.draft_id) }, { replace: true })
      await qc.cancelQueries({ queryKey: ['drafts'], exact: true })
      refreshDrafts()
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setGenerating(false)
    }
  }

  function open(d: Draft) {
    setDrawerMounted(true)
    setEditDraft(d)
    setEditState({
      id: d.id,
      title: d.title,
      cover_text: d.cover_text,
      script: d.script === '（正在整理创作思路…）' ? '' : d.script,
      video_id: d.video_id ?? null,
      tagsText: (d.tags || []).join(', '),
      publish_platform: d.publish_platform || '',
      publish_url: d.publish_url || '',
      published_at: d.published_at || ''
    })
  }

  function createDraft() {
    setDrawerMounted(true)
    setEditDraft(null)
    setEditState({ ...EMPTY_DRAFT })
  }

  async function setStatus(d: Draft, status: Status, msg: string) {
    setBusyId(d.id)
    try {
      await apiJson(`/api/drafts/${d.id}`, { method: 'PATCH', body: JSON.stringify({ status }) })
      toast.success(msg)
      qc.invalidateQueries({ queryKey: ['drafts'] })
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setBusyId(0)
    }
  }

  async function doDelete() {
    if (!deleteDraft) return
    setDeleting(true)
    try {
      await apiJson(`/api/drafts/${deleteDraft.id}`, { method: 'PATCH', body: JSON.stringify({ status: 'deleted' }) })
      toast.success('已删除')
      setDeleteDraft(null)
      qc.invalidateQueries({ queryKey: ['drafts'] })
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setDeleting(false)
    }
  }

  /** R-212：自动保存建出的稿被清空并关闭抽屉 → 逻辑删除它（与卡片【删除】同口径），不留空卡片 */
  function discardAutoDraft(id: number) {
    qc.setQueryData<Draft[]>(['drafts'], (rows) => (rows ?? []).filter((d) => d.id !== id))
    apiJson(`/api/drafts/${id}`, { method: 'PATCH', body: JSON.stringify({ status: 'deleted' }) })
      .catch(() => {
        /* 删不掉就不删（列表刷新后还能看到，作者可手动删） */
      })
      .finally(() => qc.invalidateQueries({ queryKey: ['drafts'] }))
  }

  // R-211：记反馈——行内展开（预填已写评价）；提交只存文本，学习在「完成/不采用」时触发
  function toggleFeedback(d: Draft) {
    const cur = fbMap[d.id]
    setFbMap({
      ...fbMap,
      [d.id]: cur
        ? { ...cur, open: !cur.open }
        : { open: true, text: d.feedback_comment || '', saving: false }
    })
  }

  function setFeedbackText(id: number, text: string) {
    const cur = fbMap[id]
    if (cur) setFbMap({ ...fbMap, [id]: { ...cur, text } })
  }

  async function submitFeedback(d: Draft) {
    const cur = fbMap[d.id]
    if (!cur || !cur.text.trim()) return
    setFbMap({ ...fbMap, [d.id]: { ...cur, saving: true } })
    try {
      await apiJson(`/api/drafts/${d.id}/feedback`, { method: 'POST', body: JSON.stringify({ comment: cur.text.trim() }) })
      toast.success('评价已记录，完成/不采用时会一起复盘')
      setFbMap((m) => ({ ...m, [d.id]: { ...m[d.id], saving: false, open: false } }))
      qc.invalidateQueries({ queryKey: ['drafts'] })
    } catch (e) {
      toast.error((e as Error).message)
      setFbMap((m) => ({ ...m, [d.id]: { ...m[d.id], saving: false } }))
    }
  }

  // 稳定的 handlers：DraftTile 在模块作用域，回调走这里（R-173 顺手去掉每渲染新建函数）
  const handlers: TileHandlers = {
    open,
    setStatus,
    selectMode,
    toggleSelect,
    remove: setDeleteDraft,
    toggleFeedback,
    setFeedbackText,
    submitFeedback
  }

  return (
    <motion.div variants={listVariants} initial="initial" animate="animate" className="space-y-4">
      <motion.div variants={itemVariants} className="flex flex-wrap items-center gap-2">
        <Button size="sm" onClick={createDraft}>
          <Plus className="h-3.5 w-3.5" /> 新建草稿
        </Button>
        <Button size="sm" variant="outline" aria-expanded={topic !== null} disabled={generating} onClick={() => setTopic(topic === null ? '' : null)}>
          <Sparkles className="h-3.5 w-3.5" /> 按题写稿
        </Button>
        <Button
          size="sm"
          variant={selectMode ? 'secondary' : 'outline'}
          onClick={() => {
            setSelectMode((v) => !v)
            setSelectedIds(new Set())
          }}
        >
          <CheckSquare className="h-3.5 w-3.5" /> {selectMode ? '退出多选' : '多选'}
        </Button>
        <span className="text-xs text-muted-foreground">完成 = 好 / 不采用 = 差，会触发 AI 复盘学习；记反馈可写下你的评价</span>
      </motion.div>

      {topic !== null && (
        <motion.form
          initial={{ opacity: 0.85, y: 6 }}
          animate={{ opacity: 1, y: 0 }}
          transition={softIn}
          className="flex items-center gap-2"
          onSubmit={(e) => { e.preventDefault(); void generate() }}
        >
          <Input autoFocus aria-label="题目" placeholder="这条视频想讲什么？" value={topic} disabled={generating} onChange={(e) => setTopic(e.target.value)} />
          <Button size="sm" type="submit" disabled={generating || !topic.trim()}>
            {generating && <LoaderCircle className="h-3.5 w-3.5 animate-spin" />}生成
          </Button>
        </motion.form>
      )}

      {selectMode && (
        <motion.div
          variants={itemVariants}
          className="flex flex-wrap items-center gap-2 rounded-lg border border-border bg-card px-3 py-2"
        >
          <span className="text-xs text-muted-foreground">已选 {selectedIds.size} 篇</span>
          <Button size="sm" variant="ghost" onClick={selectAllInTab}>
            全选本页
          </Button>
          <Button size="sm" variant="ghost" disabled={!selectedIds.size} onClick={() => setSelectedIds(new Set())}>
            清空
          </Button>
          <span className="mx-1 h-4 w-px bg-border" />
          {tab === 'draft' && (
            <>
              <Button size="sm" variant="secondary" disabled={!selectedIds.size || bulkBusy} onClick={() => bulkSetStatus('used', '已采用')}>
                采用
              </Button>
              <Button size="sm" variant="secondary" disabled={!selectedIds.size || bulkBusy} onClick={() => bulkSetStatus('archived', '已移入废稿')}>
                不采用
              </Button>
            </>
          )}
          {tab === 'used' && (
            <>
              <Button size="sm" disabled={!selectedIds.size || bulkBusy} onClick={() => bulkSetStatus('done', '已完成')}>
                完成
              </Button>
              <Button size="sm" variant="secondary" disabled={!selectedIds.size || bulkBusy} onClick={() => bulkSetStatus('draft', '已退回草稿')}>
                退回草稿
              </Button>
              <Button size="sm" variant="secondary" disabled={!selectedIds.size || bulkBusy} onClick={() => bulkSetStatus('archived', '已移入废稿')}>
                移入废稿
              </Button>
            </>
          )}
          {tab === 'done' && (
            <Button size="sm" variant="secondary" disabled={!selectedIds.size || bulkBusy} onClick={() => bulkSetStatus('used', '已退回待制作')}>
              退回待制作
            </Button>
          )}
          {tab === 'archived' && (
            <Button size="sm" variant="secondary" disabled={!selectedIds.size || bulkBusy} onClick={() => bulkSetStatus('draft', '已恢复为草稿')}>
              恢复为草稿
            </Button>
          )}
          <Button size="sm" variant="destructive" disabled={!selectedIds.size || bulkBusy} onClick={() => setBulkDeleteOpen(true)}>
            删除
          </Button>
          {bulkBusy && <LoaderCircle className="h-3.5 w-3.5 animate-spin text-accent" />}
        </motion.div>
      )}

      <motion.div variants={itemVariants}>
        <Tabs
          value={tab}
          onValueChange={(v) => {
            setTab(v as Status)
            setSelectedIds(new Set())
          }}
        >
          <TabsList>
            {STATUS_TABS.map((t) => (
              <TabsTrigger key={t.key} value={t.key}>
                {t.label} ({listOf(t.key).length})
              </TabsTrigger>
            ))}
          </TabsList>

          {draftsQ.isError && (
            <div role="alert" className="mt-3 flex flex-wrap items-center gap-2 text-xs text-warning">
              暂时无法读取最新草稿进度
              <Button
                size="sm"
                variant="secondary"
                disabled={draftsQ.isFetching}
                onClick={() => void draftsQ.refetch()}
              >
                {draftsQ.isFetching && <LoaderCircle className="h-3.5 w-3.5 animate-spin" />}
                重新读取
              </Button>
            </div>
          )}
          {STATUS_TABS.map((t) => (
            <TabsContent key={t.key} value={t.key}>
              {draftsQ.isLoading ? (
                <div className="flex items-start gap-3">
                  {Array.from({ length: columnCount }).map((_, ci) => (
                    <div key={ci} className="flex min-w-0 flex-1 flex-col gap-3">
                      {Array.from({ length: Math.max(2, Math.ceil(6 / columnCount)) }).map((_, i) => (
                        <Skeleton key={i} className="h-36 w-full" />
                      ))}
                    </div>
                  ))}
                </div>
              ) : draftsQ.isError && !drafts.length ? null : !listOf(t.key).length ? (
                <div className="flex h-36 items-center justify-center rounded-lg border border-dashed border-border text-sm text-muted-foreground">
                  {{ draft: '暂无草稿，新建或从选题灵感生成', used: '暂无待制作（点草稿的「采用」会进这里）', done: '暂无完成', archived: '废稿箱是空的' }[t.key]}
                </div>
              ) : (
                <div className="flex items-start gap-3">
                  {draftColumns[t.key].map((col, ci) => (
                    <div key={ci} className="flex min-w-0 flex-1 flex-col gap-3">
                      <AnimatePresence mode="popLayout">
                        {col.map((d, i) => (
                          <DraftTile
                            key={d.id}
                            d={d}
                            index={i}
                            busy={busyId === d.id}
                            fb={fbMap[d.id]}
                            h={handlers}
                            selected={selectedIds.has(d.id)}
                          />
                        ))}
                      </AnimatePresence>
                    </div>
                  ))}
                </div>
              )}
            </TabsContent>
          ))}
        </Tabs>
      </motion.div>

      {drawerMounted && (
        <Suspense fallback={null}>
          <DraftEditDrawer
            draft={editDraft}
            state={editState ?? EMPTY_DRAFT}
            setState={setEditState}
            sourceRef={editDraft?.source_ref}
            open={editState !== null}
            onClose={() => {
              if (params.has('id')) setParams({}, { replace: true })
              setEditState(null)
              setEditDraft(null)
              qc.invalidateQueries({ queryKey: ['drafts'] })
            }}
            onSaved={refreshDrafts}
            onCreated={(id) => {
              qc.invalidateQueries({ queryKey: ['drafts'] })
              setEditState((prev) => (prev ? { ...prev, id } : prev))
            }}
            onDiscardEmpty={discardAutoDraft}
          />
        </Suspense>
      )}

      <ConfirmDialog
        open={bulkDeleteOpen}
        onOpenChange={setBulkDeleteOpen}
        title={`删除选中的 ${selectedIds.size} 篇草稿？`}
        description="逻辑删除后任何 tab 都不可见"
        confirmText="删除"
        destructive
        loading={bulkBusy}
        onConfirm={bulkDelete}
      />

      <ConfirmDialog
        open={deleteDraft !== null}
        onOpenChange={(v) => !v && setDeleteDraft(null)}
        title={`删除草稿「${deleteDraft?.title || '（无标题）'}」？`}
        description="逻辑删除后任何 tab 都不可见"
        confirmText="删除"
        destructive
        loading={deleting}
        onConfirm={doDelete}
      />
    </motion.div>
  )
}
