import { useCallback, useDeferredValue, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { AnimatePresence, motion } from 'framer-motion'
import {
  Upload,
  LoaderCircle,
  Merge,
  RefreshCw,
  Trash2,
  RotateCcw,
  X,
  CheckSquare,
  Layers
} from 'lucide-react'
import { apiJson, uploadFile } from '@/api/client'
import { useMediaQuery } from '@/hooks/use-media-query'
import { randomUuid } from '@/lib/uuid'
import { platformName } from '@/lib/format'
import { changeVisibility, updateVisibility } from './library-actions'
import { listVariants } from '@/lib/motion'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { Skeleton } from '@/components/ui/skeleton'
import { Select, SelectValue, SelectTrigger, SelectContent, SelectItem } from '@/components/ui/select'
import { MultiSelect } from '@/components/ui/multi-select'
import { FilterValue } from '@/components/ui/filter-value' // R-198：筛选下拉默认态灰字
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { toast } from '@/components/ui/toaster'
import {
  DEFAULT_FILTERS,
  buildLibraryQuery,
  loadFilters,
  saveFilters,
  isDeleted,
  cardTarget,
  PAGE_SIZE,
  type CardItem,
  type Filters,
  type LibraryPage,
  type VideoItem
} from './types'
import { settleBatch, waitRewrite, type BatchRow } from './sync-batch'
import { useCardTasks } from './use-card-tasks'
import { retryMedia, mediaFeedback, type MediaPart, type SyncResponse } from './media-sync'
import { MaterialCard } from './material-card'
import { EditDrawer } from './edit-drawer'
import { CloudDrawer } from './cloud-drawer'
import { PlayerDialog } from './player-dialog'

/** R-179 返回态：离开素材库时记住滚动位置（模块级，跨路由挂载保留） */
let savedScroll: { top: number | null; count: number } = { top: null, count: 0 }

interface Creator {
  id: number
  name: string
  kind: string
  is_current?: boolean
}

const CARD_DENSITY = 'echo_v2:videos:card-density'

function useColumnCount(compact: boolean) {
  const sm = useMediaQuery('(min-width: 640px)')
  const lg = useMediaQuery('(min-width: 1024px)')
  const desktop = useMediaQuery('(min-width: 1280px)')
  const wall = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)
  const gap = compact ? 8 : 12
  const min = compact ? 216 : 224
  const capacity = width ? Math.max(1, Math.floor((width + gap) / (min + gap))) : 5

  useLayoutEffect(() => {
    const element = wall.current
    if (!desktop || !element) return
    // 同列数下卡高也会随净宽变化。只测量卡墙本身，不再扣侧栏和留白。
    const update = (value: number) => { if (value > 0) setWidth(value) }
    const measure = () => update(element.getBoundingClientRect().width)
    measure()
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', measure)
      return () => window.removeEventListener('resize', measure)
    }
    const observer = new ResizeObserver(([entry]) => update(entry.contentRect.width))
    observer.observe(element)
    return () => observer.disconnect()
  }, [desktop])

  // 桌面换列会重建列节点，浏览器的原生滚动锚点也随之消失。
  const reading = useRef<{ key: string; y: number; visible: number } | null>(null)
  useLayoutEffect(() => {
    const element = wall.current
    const main = element?.closest('main')
    if (!desktop || !element || !main) {
      reading.current = null
      return
    }
    const remember = () => {
      reading.current = null
      const top = main.getBoundingClientRect().top
      if (element.getBoundingClientRect().top > top) return
      for (const card of element.firstElementChild?.children ?? []) {
        const rect = card.getBoundingClientRect()
        if (rect.bottom <= top) continue
        const key = card.getAttribute('data-card-key')
        if (key) reading.current = { key, y: rect.top - top, visible: rect.bottom - top }
        break
      }
    }
    // 同一段重排始终使用第一次换列前的浮点坐标。夹到页尾、卡变矮都不覆盖它。
    const anchor = reading.current
    const card = anchor && element.querySelector<HTMLElement>(`[data-card-key="${CSS.escape(anchor.key)}"]`)
    let following = !!card && main.scrollTop > 0
    let compensated = main.scrollTop
    let sample = 0
    const restore = () => {
      if (!following || !anchor || !card?.isConnected) return
      const rect = card.getBoundingClientRect()
      const target = Math.max(anchor.y, Math.min(44, anchor.visible) - rect.height)
      const delta = rect.top - main.getBoundingClientRect().top - target
      if (Math.abs(delta) > 0.5) main.scrollTop += delta
      compensated = main.scrollTop
    }
    // 屏外卡展开时列高仍会变，按实际布局变化校正，不用定时器划分一次往返。
    const observer = following && typeof ResizeObserver !== 'undefined' ? new ResizeObserver(restore) : null
    if (card?.parentElement) {
      observer?.observe(card.parentElement)
      observer?.observe(card)
      restore()
    }
    const scheduleSample = () => {
      if (following) return
      cancelAnimationFrame(sample)
      sample = requestAnimationFrame(() => { sample = requestAnimationFrame(remember) })
    }
    const release = () => {
      // 在下次取样前也不能用旧卡把正在滚动的用户拉回去。
      reading.current = null
      following = false
      observer?.disconnect()
      scheduleSample()
    }
    const scroll = () => {
      // 变宽时浏览器可能先执行自身的滚动锚定，随后才通知 ResizeObserver。
      if ((following && main.scrollTop === compensated) || element.getBoundingClientRect().width !== width) return
      release()
    }
    const onKey = (event: KeyboardEvent) => {
      if (event.target instanceof HTMLInputElement && event.target.name === 'card-density' && event.key.startsWith('Arrow')) {
        if (!following) remember()
        return
      }
      if (['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(event.key)) release()
    }
    scheduleSample()
    element.addEventListener('contentvisibilityautostatechange', scheduleSample, true)
    main.addEventListener('scroll', scroll, { passive: true })
    main.addEventListener('wheel', release, { passive: true })
    main.addEventListener('touchmove', release, { passive: true })
    main.addEventListener('keydown', onKey)
    return () => {
      observer?.disconnect()
      cancelAnimationFrame(sample)
      element.removeEventListener('contentvisibilityautostatechange', scheduleSample, true)
      main.removeEventListener('scroll', scroll)
      main.removeEventListener('wheel', release)
      main.removeEventListener('touchmove', release)
      main.removeEventListener('keydown', onKey)
    }
  }, [desktop, compact, width])

  return { wall, columnCount: desktop ? capacity : lg ? 4 : sm ? 3 : 2 }
}

/**
 * R-259：素材库瀑布流分列——按卡片 key 记住列号，滚到底追加/删除时其余卡片不换列；
 * 新卡进当前最短列，列内保持接口返回顺序；切筛选/换博主后只保留当前列表的列号。
 */
function useCardColumns(
  cards: CardItem[],
  count: number
): { columns: CardItem[][]; indexOf: Map<string, number> } {
  const layout = useRef<{ count: number; col: Map<string, number> } | null>(null)
  return useMemo(() => {
    if (!layout.current || layout.current.count !== count) layout.current = { count, col: new Map() }
    const col = layout.current.col
    const indexOf = new Map<string, number>()
    cards.forEach((it, i) => indexOf.set(it.key, i))
    for (const k of [...col.keys()]) if (!indexOf.has(k)) col.delete(k)
    const sizes = Array.from({ length: count }, () => 0)
    for (const it of cards) {
      const c = col.get(it.key)
      if (c !== undefined && c < count) sizes[c]++
    }
    for (const it of cards) {
      const c = col.get(it.key)
      if (c !== undefined && c < count) continue
      let best = 0
      for (let i = 1; i < count; i++) if (sizes[i] < sizes[best]) best = i
      col.set(it.key, best)
      sizes[best]++
    }
    const columns: CardItem[][] = Array.from({ length: count }, () => [])
    for (const it of cards) {
      const c = col.get(it.key)
      if (c !== undefined && c < count) columns[c].push(it)
    }
    return { columns, indexOf }
  }, [cards, count])
}

export default function VideosPage() {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const qc = useQueryClient()

  const [filters, setFilters] = useState<Filters>(loadFilters)
  const [applied, setApplied] = useState<Filters>(loadFilters)
  const [selectMode, setSelectMode] = useState(false)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [batchBusy, setBatchBusy] = useState('')
  const [uploading, setUploading] = useState(false)
  const [busy, setBusy] = useState<Record<string, boolean>>({})  // 单卡操作（拆分/删除/同步）即时反馈

  const [editId, setEditId] = useState<number | null>(null)
  const [cloudItem, setCloudItem] = useState<CardItem | null>(null)
  const [player, setPlayer] = useState<{ id: number; title: string } | null>(null)
  const [actionItems, setActionItems] = useState<CardItem[]>([])
  const [splitItem, setSplitItem] = useState<CardItem | null>(null)
  const restoring = !!actionItems[0] && isDeleted(actionItems[0])
  const [processed, setProcessed] = useState<number | null>(null)
  const changing = processed !== null
  const [actionErrors, setActionErrors] = useState<Record<string, string>>({})
  const [rewriting, setRewriting] = useState(false)
  const uploadInputRef = useRef<HTMLInputElement>(null)

  // ---------- 数据 ----------
  const creatorsQ = useQuery({ queryKey: ['creators'], queryFn: () => apiJson<Creator[]>('/api/creators') })
  const currentQ = useQuery({
    queryKey: ['creators', 'current'],
    queryFn: () => apiJson<Creator>('/api/creators/current')
  })
  const currentCreatorId = currentQ.data?.id ?? 0

  // R-179：素材库改成服务端统一分页（合并去重/筛选/计数都在后端），前端只发参数 + 无限滚动
  const owner = applied.creatorId || currentCreatorId
  const libQ = useInfiniteQuery({
    queryKey: ['library', owner, applied],
    enabled: !!currentQ.data,
    queryFn: ({ pageParam, signal }) =>
      apiJson<LibraryPage>(`/api/library?${buildLibraryQuery(applied, pageParam as string)}`, { signal }),
    initialPageParam: '',
    getNextPageParam: (last, _pages, _cursor, cursors) =>
      last.items.length && last.next_cursor && !cursors.includes(last.next_cursor) ? last.next_cursor : undefined,
    placeholderData: (old, previous) => previous?.queryKey[1] === owner ? old : undefined,
    staleTime: 30_000
  })

  // 仅在原结果末尾追加一页时允许延后渲染。换博主、换筛选或刷新旧页时直接使用新结果。
  const pages = libQ.data?.pages
  const deferred = useDeferredValue(pages)
  const appending = !!pages && !!deferred && pages.length === deferred.length + 1 &&
    deferred.every((page, i) => page === pages[i])
  const visible = appending ? deferred : pages
  const cards = useMemo(() => visible?.flatMap(p => p.items) ?? [], [visible])
  const loadingNext = libQ.isFetchingNextPage || appending
  // 第一批之后的卡片用「淡入」而不是列表 stagger（R-179：新批次不跳版、不从 0 起步）
  const firstPageLen = libQ.data?.pages[0]?.items.length ?? 0
  const total = libQ.data?.pages[0]?.total ?? 0
  const filteredTotal = libQ.data?.pages[0]?.filtered_total ?? 0
  const allTags = libQ.data?.pages[0]?.facets?.tags ?? []
  const filtered = cards
  // R-259：瀑布流列数 + 按卡片 key 稳定的分列（宽度固定、高度由内容决定）
  const [compact, setCompact] = useState(() => {
    try {
      return localStorage.getItem(CARD_DENSITY) === 'compact'
    } catch {
      return false
    }
  })
  function changeDensity(value: boolean) {
    setCompact(value)
    try {
      localStorage.setItem(CARD_DENSITY, value ? 'compact' : 'standard')
    } catch {
      // 浏览器禁用存储时仍允许在当前页面切换。
    }
  }
  const gap = compact ? 'gap-2' : 'gap-3'
  const { wall, columnCount } = useColumnCount(compact)
  const { columns: cardColumns, indexOf: cardIndex } = useCardColumns(filtered, columnCount)

  // R-199：首卡变了 = 换了一批结果（切博主 / 改筛选后查询）。此刻给新卡加基础延迟，
  // 让旧卡的退场动画先走完——否则两组卡在同一批网格位置上交叉淡入，看起来「结果卡没有动画」。
  const firstKey = cards[0]?.key ?? ''
  const prevFirstKeyRef = useRef(firstKey)
  const replaced = !!firstKey && prevFirstKeyRef.current !== firstKey
  useEffect(() => {
    prevFirstKeyRef.current = firstKey
  }, [firstKey])

  const reload = useCallback(() => {
    qc.invalidateQueries({ queryKey: ['library'] })
    qc.invalidateQueries({ queryKey: ['videos'] })
    qc.invalidateQueries({ queryKey: ['works'] })
  }, [qc])

  const { tasks, begin, claim, finish, refreshActive, hasTask, checkTask, submit } = useCardTasks(cards, reload, currentCreatorId)

  // 已删除的博主可能仍在上次保存的筛选中，保留其余条件。
  useEffect(() => {
    const available = creatorsQ.data
    if (!available) return
    const resetMissing = (f: Filters) =>
      f.creatorId && !available.some((c) => c.id === f.creatorId) ? { ...f, creatorId: 0 } : f
    setFilters(resetMissing)
    setApplied(resetMissing)
  }, [creatorsQ.data])

  // 筛选持久化
  useEffect(() => saveFilters(filters), [filters])

  // 深链 ?edit=
  useEffect(() => {
    const edit = params.get('edit')
    if (edit && !libQ.isLoading) {
      setEditId(Number(edit))
      setParams({}, { replace: true })
    }
  }, [params, setParams, libQ.isLoading])

  // ---------- 动作 ----------
  async function doUpload(file: File) {
    setUploading(true)
    try {
      const v = await uploadFile<VideoItem>('/api/videos/upload', file)
      toast.success('上传成功，可在编辑页转写')
      reload()
      setEditId(v.id)
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setUploading(false)
    }
  }

  const openItem = useCallback((it: CardItem) => {
    if (it.kind === 'cloud') {
      if (it.local_video_id) setEditId(it.local_video_id)
      else setCloudItem(it)
    } else {
      setEditId(it.id)
    }
  }, [])

  const onPlay = useCallback(async (it: CardItem) => {
    const vid = it.kind === 'local' ? it.id : it.local_video_id
    if (!it.hasVideo || (it.kind === 'cloud' && !it.local_video_id)) {
      openItem(it)
      return
    }
    if (!vid) {
      openItem(it)
      return
    }
    setPlayer({ id: vid, title: it.title })
  }, [openItem])

  const onVisibility = useCallback((it: CardItem) => setActionItems([it]), [])
  const onSplitCb = useCallback((it: CardItem) => setSplitItem(it), [])

  const onSyncCb = useCallback(async (it: CardItem, part?: MediaPart) => {
    if (hasTask(it.key) || isDeleted(it)) return
    begin(it.key, part ? '提交中…' : undefined)
    try {
      const resource = it.kind === 'local' ? 'videos' : it.type === 'work' ? 'works' : 'posts'
      const r = await submit<SyncResponse>([it.key], async headers => part
        ? { media: await retryMedia(cardTarget(it), part, headers) }
        : apiJson(`/api/platform/${resource}/${it.id}/sync`, { method: 'POST', headers }))
      if (r.media?.task_id) {
        claim(it.key, r.media.task_id, r.media_items)
      } else {
        if (!r.media) await refreshActive()
        const feedback = mediaFeedback({ id: 0, status: 'done' }, r.media_items)
        const note = [r.media_items?.length ? feedback.note : r.message, r.media?.reason].filter(Boolean).join('；')
        finish(it.key, r.ok !== false && !feedback.failed && !feedback.check, note || '本次未记录明细', false)
      }
      reload()
    } catch (e) {
      finish(it.key, false, (e as Error).message)
      toast.error((e as Error).message)
    }
  }, [begin, claim, finish, refreshActive, reload, hasTask, submit])

  const onConfirmTags = useCallback(async (it: CardItem) => {
    try {
      await apiJson(`/api/videos/${it.id}/confirm-tags`, { method: 'POST', body: JSON.stringify({ tags_confirmed: true }) })
      toast.success('标签已确认')
      reload()
    } catch (e) {
      toast.error((e as Error).message)
    }
  }, [reload])

  // 恢复请求只保留当前身份及操作编号。失联或刷新后只读回执，不自动重发。
  const receiptsKey = 'echo:library:restore:' + currentCreatorId
  const [pending, setPending] = useState<Record<string, string>>({})
  useEffect(() => {
    try { setPending(JSON.parse(sessionStorage.getItem(receiptsKey) || '{}')) } catch { setPending({}) }
    setActionErrors({})
  }, [receiptsKey])

  const track = useCallback((key: string, id?: string) => {
    let next: Record<string, string> = {}
    try { next = JSON.parse(sessionStorage.getItem(receiptsKey) || '{}') } catch { /* 内存兜底 */ }
    if (id) next[key] = id
    else delete next[key]
    try { sessionStorage.setItem(receiptsKey, JSON.stringify(next)) } catch { /* 仅本页核对 */ }
    setPending(next)
  }, [receiptsKey])

  useEffect(() => {
    if (changing || !Object.keys(pending).length) return
    let stopped = false
    async function check() {
      for (const [key, id] of Object.entries(pending)) {
        try {
          const r = await apiJson<{ state: string; result_ref?: { ok: boolean; changed: boolean } }>('/api/operations/' + id)
          if (stopped) return
          if (r.state === 'completed' && r.result_ref?.ok) {
            track(key)
            const remaining = new Set([...selected].filter(k => k !== key))
            setSelected(remaining)
            if (!remaining.size) setSelectMode(false)
            toast.success(r.result_ref.changed ? '已恢复素材' : '素材已是正常')
            await updateVisibility(qc, new Set([key]), true, owner)
          } else if (r.state === 'failed') {
            track(key)
            setActionErrors(prev => ({ ...prev, [key]: '恢复失败，请刷新后重试' }))
          }
        } catch { /* 无法核对时保留原编号 */ }
      }
    }
    void check()
    const timer = setInterval(check, 5000)
    return () => { stopped = true; clearInterval(timer) }
  }, [changing, pending, qc, track, owner, selected])

  async function confirmVisibility() {
    if (!actionItems.length || changing) return
    const success = new Set<string>()
    const failed = new Map<string, string>()
    let unchanged = 0
    let unknown = 0
    setProcessed(0)
    try {
      for (const [key, c] of new Map(actionItems.map(it => [it.key, it]))) {
        const id = randomUuid()
        if (restoring) track(key, id)
        try {
          if (!await changeVisibility(c, id)) unchanged++
          success.add(key)
          if (restoring) track(key)
        } catch (e) {
          const error = e as Error & { status?: number }
          if (restoring && (e instanceof TypeError || !error.status || error.status >= 500)) unknown++
          else {
            if (restoring) track(key)
            failed.set(key, error.message)
          }
        }
        setProcessed(success.size + failed.size + unknown)
      }
      await updateVisibility(qc, success, restoring, owner)
      if (selectMode) {
        const remaining = new Set([...selected].filter(k => !success.has(k)))
        setSelected(remaining)
        setSelectMode(remaining.size > 0)
      }
      setActionErrors(Object.fromEntries(failed))
      setActionItems([])
      const summary = restoring
        ? `已恢复 ${success.size - unchanged} 项，已是正常 ${unchanged} 项，失败 ${failed.size} 项，待核对 ${unknown} 项`
        : `已隐藏 ${success.size} 项，失败 ${failed.size} 项`
      if (failed.size || unknown) toast.warning([summary, ...new Set(failed.values())].join('。'))
      else toast.success(restoring ? summary : selectMode ? `已隐藏 ${success.size} 项` : '已从素材库隐藏')
    } finally {
      setProcessed(null)
    }
  }

  async function doSplit() {
    if (!splitItem) return
    const key = splitItem.key
    setBusy((b) => ({ ...b, [key]: true }))  // 拆分即时反馈（卡片 spinner）
    try {
      await apiJson(`/api/works/${splitItem.id}/split`, { method: 'POST', body: JSON.stringify({ platform_post_ids: [] }) })
      toast.success('已拆分')
      setSplitItem(null)
      reload()
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setBusy((b) => {
        const n = { ...b }
        delete n[key]
        return n
      })
    }
  }

  async function autoMergeAll() {
    try {
      const r = await apiJson<{ merged?: number; message?: string }>('/api/works/auto-merge', { method: 'POST', body: '{}' })
      toast.success(r.message || `自动合并完成（${r.merged ?? 0} 组）`)
      reload()
    } catch (e) {
      toast.error((e as Error).message)
    }
  }

  // ---------- 无限滚动（距底约 1 屏就预取下一批 → 滚到底前数据已到） ----------
  const counter = useRef<HTMLDivElement>(null)
  const sentinelRef = useRef<HTMLDivElement | null>(null)
  // 首屏较短时哨兵可能从骨架起一直可见。每页上屏后重新观察，拒绝空页和循环游标。
  const next = visible?.at(-1)?.next_cursor
  const canLoad = libQ.hasNextPage && !libQ.isPlaceholderData && !libQ.isFetching && !appending && !libQ.isError
  const fetchNextPage = libQ.fetchNextPage
  useEffect(() => {
    const el = sentinelRef.current
    if (!el || !canLoad || typeof IntersectionObserver === 'undefined') return
    let active = true
    const io = new IntersectionObserver(
      (entries) => {
        if (!active || !entries.some(e => e.isIntersecting)) return
        active = false
        void fetchNextPage({ cancelRefetch: false })
      },
      { rootMargin: '1200px 0px' }
    )
    io.observe(el)
    return () => {
      active = false
      io.disconnect()
    }
  }, [canLoad, fetchNextPage, next])

  // 返回态（R-179）：滚动时持续记住位置（被动 effect 的 cleanup 跑在 DOM 移除**之后**，
  // 那时 scrollTop 已被夹到 0，所以不能只在卸载时保存），回来把这批数据原样滚回去，不重拉不闪。
  const cardsRef = useRef<CardItem[]>([])
  cardsRef.current = cards
  useLayoutEffect(() => {
    const el = document.querySelector('main')
    if (!el) return
    const onScroll = () => {
      if (el.scrollTop > 0 || savedScroll.top === null) {
        savedScroll = { top: Math.round(el.scrollTop), count: cardsRef.current.length }
      }
    }
    el.addEventListener('scroll', onScroll, { passive: true })
    let tries = 0
    let timer = 0
    const target = savedScroll.top ?? 0
    const restore = () => {
      if (target <= 0) return
      el.scrollTop = target
      tries += 1
      if (tries < 15 && Math.abs(el.scrollTop - target) > 4) timer = window.setTimeout(restore, 120)
    }
    restore()
    return () => {
      window.clearTimeout(timer)
      el.removeEventListener('scroll', onScroll)
    }
  }, [])

  // 换筛选/查询 = 新的结果集 → 回到顶部（其它情况保持滚动位置）
  const prevAppliedRef = useRef({ applied, owner })
  useEffect(() => {
    if (prevAppliedRef.current.applied === applied && prevAppliedRef.current.owner === owner) return
    prevAppliedRef.current = { applied, owner }
    setActionItems([])
    setSelected(new Set())
    savedScroll = { top: null, count: 0 }
    document.querySelector('main')?.scrollTo({ top: 0 })
  }, [applied, owner])

  function applyFilters(next: Filters) {
    // 相同身份切换条件时留住当前画面。曾经翻过页的目标条件也要从第一页重新查询。
    qc.removeQueries({ queryKey: ['library', next.creatorId || currentCreatorId, next], type: 'inactive', exact: true })
    setApplied({ ...next })
  }

  const toggleSel = useCallback((it: CardItem) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(it.key)) next.delete(it.key)
      else next.add(it.key)
      return next
    })
  }, [])

  const selectedCards = cards.filter((c) => selected.has(c.key))
  const normal = selectedCards.filter(c => !isDeleted(c))
  const recoverable = selectedCards.filter(c => isDeleted(c) && c.restore_version && !pending[c.key])
  const hasDeleted = normal.length !== selectedCards.length
  const blocked = !!batchBusy || changing || libQ.isPlaceholderData
  const cloudCount = normal.filter((c) => c.kind === 'cloud').length

  async function batch(action: 'merge' | 'sync') {
    setBatchBusy(action)
    try {
      if (action === 'merge') {
        const ids = [...new Set(selectedCards.filter((c) => c.kind === 'cloud').flatMap((c) => c.cloudPosts.map((p) => p.id)))]
        await apiJson('/api/works/merge', { method: 'POST', body: JSON.stringify({ platform_post_ids: ids }) })
        toast.success('已合并所选')
      } else {
        // R-244 v33：批量同步走统一接口——同账号抖音作品合并 overview（ids 批量），评论 6h 复用
        const items = selectedCards.filter(c => !hasTask(c.key)).map(c => ({ key: c.key, kind: c.kind, type: c.type ?? null, id: c.id }))
        if (!items.length) return
        const started = items.map(c => c.key)
        begin(started)
        const rows: BatchRow[] = []
        let failed: string[] = []
        try {
          for (let i = 0; i < items.length; i += 20) {
            const group = items.slice(i, i + 20)
            const res = await submit(group.map(item => item.key), headers =>
              apiJson<{ items: BatchRow[] }>('/api/platform/posts/sync-batch', {
                method: 'POST', headers, body: JSON.stringify({ items: group })
              }))
            if (Array.isArray(res?.items)) rows.push(...res.items)
          }
        } finally {
          failed = settleBatch(started, rows, { claim, finish, hasTask })
          void refreshActive()
          if (failed.length) {
            setSelected(new Set(failed))
            if (rows.length) toast.warning(`有 ${failed.length} 项未完成，请核对后重试`)
          }
          if (rows.length) reload()
        }
        if (!failed.length) { setSelectMode(false); setSelected(new Set()) }
        return
      }
      setSelectMode(false)
      setSelected(new Set())
      reload()
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setBatchBusy('')
    }
  }

  const rewritePoll = useRef<AbortController | null>(null)
  useEffect(() => () => { rewritePoll.current?.abort() }, [currentCreatorId])

  async function onRewrite(videoId: number) {
    if (rewritePoll.current && !rewritePoll.current.signal.aborted) return
    const controller = new AbortController()
    rewritePoll.current = controller
    setRewriting(true)
    try {
      const d = await apiJson<{ task_id: number }>('/api/benchmark/rewrite-source', {
        method: 'POST',
        body: JSON.stringify({ video_id: videoId })
      })
      if (controller.signal.aborted) return
      toast.info('洗稿进行中（双模型讨论）…')
      const draftId = await waitRewrite(d.task_id, controller.signal)
      if (controller.signal.aborted) return
      toast.success(`洗稿完成${draftId ? `，已存草稿 #${draftId}` : ''}`)
      navigate(draftId ? `/drafts?id=${draftId}` : '/drafts')
    } catch (e) {
      if (!controller.signal.aborted) toast.error((e as Error).message)
    } finally {
      if (rewritePoll.current === controller) {
        rewritePoll.current = null
        setRewriting(false)
      }
    }
  }

  // ---------- 渲染 ----------
  const creatorOptions = creatorsQ.data ?? []
  const loadError = currentQ.error || libQ.error
  const loading = currentQ.isLoading || libQ.isLoading // 首次加载才铺骨架；切筛选靠 keepPreviousData 留住旧列表
  const refreshing = libQ.isFetching && !libQ.isFetchingNextPage && !loading

  return (
    <motion.div variants={listVariants} initial="initial" animate="animate" className="space-y-2">
      {/* 上传 + 工具栏 */}
      {/* R-218：<md 两列栅格（搜索标题/标签整行），md+ 恢复原行内换行布局 */}
      <motion.div variants={listVariants} className="grid grid-cols-2 items-center gap-x-2 gap-y-1 md:flex md:flex-wrap md:gap-y-2">
        <input
          ref={uploadInputRef}
          type="file"
          accept="video/*"
          className="hidden"
          onChange={(e) => e.target.files?.[0] && doUpload(e.target.files[0])}
        />
        <Button size="sm" className="max-md:w-full" onClick={() => uploadInputRef.current?.click()} disabled={uploading}>
          {uploading ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
          {uploading ? '上传中…' : '上传视频'}
        </Button>

        <Select
          value={String(filters.creatorId)}
          onValueChange={(v) => setFilters({ ...filters, creatorId: Number(v) })}
        >
          <SelectTrigger className="h-9 w-full md:w-44">
            <SelectValue placeholder="博主（默认当前主博主）">
              <FilterValue
                active={!!filters.creatorId}
                name="当前主博主"
                label={creatorOptions.find((c) => c.id === filters.creatorId)?.name ?? '指定博主'}
              />
            </SelectValue>
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="0">当前主博主</SelectItem>
            {creatorOptions.map((c) => (
              <SelectItem key={c.id} value={String(c.id)}>
                {c.name}{c.kind === 'benchmark' ? '（对标）' : ''}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>

        <MultiSelect
          options={['douyin', 'xiaohongshu', 'bilibili']}
          value={filters.platforms}
          onChange={(v) => setFilters({ ...filters, platforms: v })}
          placeholder="平台"
          className="w-full md:w-32"
        />
        <Select value={filters.status || 'all'} onValueChange={(v) => setFilters({ ...filters, status: v === 'all' ? '' : v })}>
          <SelectTrigger className="h-9 w-full md:w-28">
            <SelectValue placeholder="发布状态">
              <FilterValue active={!!filters.status} name="发布状态" label={filters.status === 'published' ? '已发布' : '待发布'} />
            </SelectValue>
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">全部</SelectItem>
            <SelectItem value="planned">待发布</SelectItem>
            <SelectItem value="published">已发布</SelectItem>
          </SelectContent>
        </Select>
        <Select value={filters.deletion} onValueChange={(v: Filters['deletion']) => setFilters({ ...filters, deletion: v })}>
          <SelectTrigger aria-label="删除状态" className="h-9 w-full gap-1 whitespace-nowrap md:w-36">
            <span aria-hidden="true" className="text-xs text-muted-foreground">删除状态</span>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">全部</SelectItem>
            <SelectItem value="normal">正常</SelectItem>
            <SelectItem value="deleted">删除</SelectItem>
          </SelectContent>
        </Select>
        <Select value={filters.video || 'all'} onValueChange={(v) => setFilters({ ...filters, video: v === 'all' ? '' : v })}>
          <SelectTrigger className="h-9 w-full md:w-28">
            <SelectValue placeholder="有无视频">
              <FilterValue active={!!filters.video} name="有无视频" label={filters.video === 'yes' ? '有视频' : '无视频'} />
            </SelectValue>
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">全部</SelectItem>
            <SelectItem value="yes">有视频</SelectItem>
            <SelectItem value="no">无视频</SelectItem>
          </SelectContent>
        </Select>
        <Select value={filters.ad || 'all'} onValueChange={(v) => setFilters({ ...filters, ad: v === 'all' ? '' : v })}>
          <SelectTrigger className="h-9 w-full md:w-28">
            <SelectValue placeholder="是否广告">
              <FilterValue active={!!filters.ad} name="是否广告" label={filters.ad === 'ad' ? '仅广告' : '非广告'} />
            </SelectValue>
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">全部</SelectItem>
            <SelectItem value="ad">仅广告</SelectItem>
            <SelectItem value="no">非广告</SelectItem>
          </SelectContent>
        </Select>
        <Input
          value={filters.kw}
          onChange={(e) => setFilters({ ...filters, kw: e.target.value })}
          placeholder="搜索标题…"
          className="h-9 w-full md:w-36"
          onKeyDown={(e) => e.key === 'Enter' && applyFilters(filters)}
        />
        <MultiSelect options={allTags} value={filters.tags} onChange={(v) => setFilters({ ...filters, tags: v })} placeholder="标签" className="w-full max-md:col-span-2 md:w-32" />
        <div className="grid grid-cols-2 gap-2 max-md:col-span-2">
          <Input
            type="number"
            min={0}
            value={filters.likesMin ?? ''}
            onChange={(e) => setFilters({ ...filters, likesMin: e.target.value === '' ? null : Number(e.target.value) })}
            placeholder="≥ 点赞"
            className="h-9 w-full md:w-24 [appearance:textfield] [&::-webkit-inner-spin-button]:m-0 [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:m-0 [&::-webkit-outer-spin-button]:appearance-none"
          />
          <Input
            type="number"
            min={0}
            value={filters.likesMax ?? ''}
            onChange={(e) => setFilters({ ...filters, likesMax: e.target.value === '' ? null : Number(e.target.value) })}
            placeholder="≤ 点赞"
            className="h-9 w-full md:w-24 [appearance:textfield] [&::-webkit-inner-spin-button]:m-0 [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:m-0 [&::-webkit-outer-spin-button]:appearance-none"
          />
        </div>
        <Button size="sm" className="max-md:w-full" onClick={() => applyFilters(filters)}>查询</Button>
        <Button variant="outline" size="sm" className="max-md:w-full" disabled={applied.deletion === 'deleted' || hasDeleted || blocked} onClick={autoMergeAll}>
          <Merge className="h-3.5 w-3.5" /> 自动合并
        </Button>
      </motion.div>

      {/* 多选栏 */}
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 md:gap-y-2">
        {!selectMode ? (
          <Button variant="secondary" size="sm" onClick={() => setSelectMode(true)}>
            <CheckSquare className="h-3.5 w-3.5" /> 多选
          </Button>
        ) : (
          <motion.div
            initial={{ opacity: 0, y: -6 }}
            animate={{ opacity: 1, y: 0 }}
            className="flex flex-wrap items-center gap-2 rounded-lg border border-accent/40 bg-accent-soft px-3 py-1 max-md:w-full md:py-1.5"
          >
            <span className="text-xs text-muted-foreground">已选 {selectedCards.length} 项</span>
            {applied.deletion === 'all' && <span className="text-xs">正常 {normal.length} · 可恢复 {recoverable.length}</span>}
            <Button size="sm" disabled={blocked || hasDeleted || cloudCount < 2} onClick={() => batch('merge')}>
              {batchBusy === 'merge' ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Layers className="h-3.5 w-3.5" />}
              合并所选
            </Button>
            <Button variant="secondary" size="sm" disabled={blocked || hasDeleted || !selectedCards.length} onClick={() => batch('sync')}>
              {batchBusy === 'sync' ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
              同步所选
            </Button>
            <Button variant="destructive" size="sm" disabled={blocked || !normal.length} onClick={() => setActionItems(normal)}>
              {changing && !restoring ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Trash2 className="h-3.5 w-3.5" />}
              删除所选
            </Button>
            {applied.deletion !== 'normal' && (
              <Button size="sm" disabled={blocked || !recoverable.length} onClick={() => setActionItems(recoverable)}>
                <RotateCcw className="h-3.5 w-3.5" /> 恢复所选（{recoverable.length}）
              </Button>
            )}
            <Button variant="ghost" size="sm" disabled={blocked} onClick={() => { setSelectMode(false); setSelected(new Set()) }}>
              <X className="h-3.5 w-3.5" /> 取消
            </Button>
          </motion.div>
        )}
        <span className={`text-xs text-muted-foreground ${selectMode
          ? 'max-md:min-w-28 max-md:flex-1'
          : 'max-md:order-last max-md:basis-full'}`}>
          共 {total} 个素材 · 筛选后 {filteredTotal} 个 · 点赞筛选任一平台命中即可
        </span>
        <AnimatePresence>
          {refreshing && (
            <motion.span
              initial={{ opacity: 0.85 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              className="flex items-center gap-1 text-xs md:text-[11px] text-muted-foreground"
            >
              <LoaderCircle className="h-3 w-3 animate-spin" /> 正在刷新…
            </motion.span>
          )}
        </AnimatePresence>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <span className="text-xs text-muted-foreground">日期倒序</span>
          <fieldset
            aria-label="卡片密度"
            className="flex rounded-lg bg-muted ring-1 ring-border"
            onKeyDown={(e) => {
              if (e.altKey || e.ctrlKey || e.metaKey || !['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(e.key)) return
              const next = e.currentTarget.querySelector<HTMLInputElement>('input:not(:checked)')
              if (!next) return
              e.preventDefault()
              next.focus({ preventScroll: true })
              next.click()
            }}
          >
            {['标准', '紧凑'].map((label) => (
              <label key={label} className="relative cursor-pointer">
                <input
                  type="radio"
                  name="card-density"
                  className="peer absolute inset-0 h-full w-full cursor-pointer opacity-0"
                  checked={compact === (label === '紧凑')}
                  onChange={() => changeDensity(label === '紧凑')}
                />
                <span className="flex h-11 items-center rounded-md px-3 text-xs font-medium text-muted-foreground transition-colors peer-checked:bg-accent peer-checked:text-accent-foreground peer-checked:shadow-sm peer-focus-visible:ring-2 peer-focus-visible:ring-accent peer-focus-visible:ring-offset-2 md:h-8 pointer-coarse:h-11">
                  {label}
                </span>
              </label>
            ))}
          </fieldset>
        </div>
      </div>

      {loadError && (
        <div role="alert" className="flex items-center gap-2 text-sm text-destructive">
          {loadError.message}
          <Button size="sm" variant="outline" onClick={() => currentQ.isError ? currentQ.refetch() : libQ.refetch()}>重试</Button>
        </div>
      )}

      {Object.keys(pending).length > 0 && !changing && (
        <p role="status" className="text-sm text-muted-foreground">正在核对 {Object.keys(pending).length} 项恢复结果…</p>
      )}

      {/* 卡片墙 */}
      <div
        ref={wall}
        onFocus={(event) => {
          const target = event.target
          const main = event.currentTarget.closest('main')
          const footer = counter.current
          if (!main || !footer || !target.matches(':focus-visible')) return
          // 浏览器的原生 Tab 滚动不扣贴底计数和手机导航，额外保留焦点环。
          const box = target.matches('[role=checkbox]') ? target.parentElement : target
          if (!box) return
          const rect = box.getBoundingClientRect()
          const top = main.getBoundingClientRect().top + 4
          const bottom = footer.getBoundingClientRect().top - 4
          if (rect.top < top) main.scrollTop -= Math.ceil(top - rect.top)
          else if (rect.bottom > bottom) main.scrollTop += Math.ceil(rect.bottom - bottom)
        }}
        role="region"
        aria-label="素材列表"
        aria-busy={loading}
        inert={libQ.isPlaceholderData || changing}
        className={`flex items-start ${gap}`}
      >
        {cardColumns.map((col, ci) => (
          // 分列变化时直接显示已有卡片；同列数时保留换批、追加和删除动画。
          <div key={`${owner}-${columnCount}-${ci}`} className={`relative flex min-w-0 flex-1 flex-col ${gap}`}>
            {loading && Array.from({ length: Math.ceil(PAGE_SIZE / columnCount) }).map((_, i) => (
              <div key={i} className="overflow-hidden rounded-lg border border-border bg-card">
                <Skeleton className="aspect-[4/3] w-full" />
                <div className={compact ? 'space-y-2 p-2' : 'space-y-2 p-3'}>
                  <Skeleton className="h-3.5 w-4/5" />
                  <Skeleton className="h-3 w-2/5" />
                </div>
                <div className="border-t border-border px-2 py-1.5">
                  <Skeleton className="h-7 w-24" />
                </div>
              </div>
            ))}
            <AnimatePresence mode="popLayout" initial={false}>
              {col.map((it) => {
                const i = cardIndex.get(it.key) ?? 0
                return (
                  <MaterialCard
                    key={it.key}
                    item={it}
                    compact={compact}
                    index={i}
                    append={i >= firstPageLen}
                    replace={replaced}
                    selectMode={selectMode}
                    selected={selected.has(it.key)}
                    task={isDeleted(it) ? undefined : tasks[it.key]}
                    actionError={actionErrors[it.key]}
                    checking={!!pending[it.key]}
                    busy={!!busy[it.key]}
                    onOpen={openItem}
                    onToggle={toggleSel}
                    onPlay={onPlay}
                    onSync={onSyncCb}
                    onCheck={checkTask}
                    onConfirmTags={onConfirmTags}
                    onDelete={onVisibility}
                    onSplit={onSplitCb}
                  />
                )
              })}
            </AnimatePresence>
          </div>
        ))}
      </div>

      {!loading && !filtered.length && !loadError && !(refreshing && libQ.hasNextPage) && (
        <motion.div initial={{ opacity: 0.85 }} animate={{ opacity: 1 }} className="flex h-48 flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-border text-sm text-muted-foreground">
          {total ? '没有匹配的素材，请调整筛选条件' : applied.deletion === 'deleted' ? '暂无已删除素材' : '暂无素材，可上传视频或去「博主管理」同步'}
          {(total > 0 || applied.deletion !== 'normal') && (
            <Button size="sm" variant="outline" onClick={() => {
              const cleared = { ...DEFAULT_FILTERS, creatorId: applied.creatorId }
              setFilters(cleared)
              applyFilters(cleared)
            }}>清除筛选</Button>
          )}
        </motion.div>
      )}

      {/* 触底哨兵（R-243：加载提示/计数统一移到贴底栏，避免追加新卡时被顶出视口造成滚动 CLS） */}
      <div ref={sentinelRef} className="h-px w-full" aria-hidden />

      {/* 抽屉与弹窗 */}
      <EditDrawer
        videoId={editId}
        open={editId !== null}
        onClose={() => setEditId(null)}
        onSaved={reload}
        currentCreatorId={currentCreatorId}
        onPlay={(id, title) => setPlayer({ id, title })}
        onRewrite={onRewrite}
        rewriting={rewriting}
      />
      <CloudDrawer
        item={cloudItem}
        open={cloudItem !== null}
        onClose={() => setCloudItem(null)}
        onConverted={(videoId, transcribe) => {
          reload()
          if (videoId) {
            setEditId(videoId)
            if (transcribe) toast.info('已转入编辑页，可点「语音转文字」')
          }
        }}
      />
      <PlayerDialog
        videoId={player?.id ?? null}
        title={player?.title ?? ''}
        open={player !== null}
        onOpenChange={(v) => !v && setPlayer(null)}
      />
      <ConfirmDialog
        open={actionItems.length > 0}
        onOpenChange={(v) => !v && !changing && setActionItems([])}
        title={restoring
          ? selectMode ? `恢复选中的 ${actionItems.length} 张素材卡？` : `恢复「${actionItems[0].title}」？`
          : selectMode ? `删除选中的 ${actionItems.length} 张素材卡？` : '删除这张素材卡？'}
        description={restoring
          ? `恢复${[...new Set(actionItems.flatMap(c => c.deleted_platforms || []))].map(p => platformName(p)).join('、') || '本地'}素材，保留原有文件与文案。`
          : '仅从素材库隐藏，视频、封面、文案和历史数据都会保留。'}
        confirmText={changing
          ? (restoring ? '恢复中…' : '删除中…') + (actionItems.length > 1 ? ` ${processed}/${actionItems.length}` : '')
          : restoring ? '确认恢复' : '删除'}
        destructive={!restoring}
        loading={changing}
        onConfirm={confirmVisibility}
      />
      <ConfirmDialog
        open={splitItem !== null}
        onOpenChange={(v) => !v && setSplitItem(null)}
        title="拆分合并作品？"
        description="将拆分为各平台独立作品"
        confirmText="拆分"
        onConfirm={doSplit}
      />

      {/* 底部提示 + 计数：贴底常显（height 稳定），无限滚动追加时不再被新卡顶出视口 */}
      <div ref={counter} className="sticky bottom-0 z-10 -mx-1 flex h-11 box-content items-center justify-between gap-2 rounded-md bg-background px-2 text-xs text-muted-foreground pb-[env(safe-area-inset-bottom)] md:h-9 md:bg-background/85 md:pb-0 md:backdrop-blur-sm">
        {libQ.hasNextPage || appending ? (
          loadingNext ? (
            <span className="flex items-center gap-1.5">
              <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> 加载中…
            </span>
          ) : (
            <span className="opacity-60">继续下滑加载更多</span>
          )
        ) : (
          <span />
        )}
        <Badge variant="secondary" className="tnum">{filtered.length} / {filteredTotal}</Badge>
      </div>
    </motion.div>
  )
}
