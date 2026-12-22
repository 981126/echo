import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef } from 'react'
import { useInfiniteQuery, useQueryClient } from '@tanstack/react-query'
import { ExternalLink, RefreshCw, PackagePlus } from 'lucide-react'
import { apiJson } from '@/api/client'
import { CoverImage } from '@/components/ui/cover-image'
import { platformName, fmtMetric, fmtDate } from '@/lib/format'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Skeleton } from '@/components/ui/skeleton'
import { toast } from '@/components/ui/toaster'
import { EASE_OUT_EXPO } from '@/lib/motion'
import { isIssue, type SyncResponse } from '../videos/media-sync'
import { useMediaTask } from '../videos/use-media-task'
import type { AccountMeta, PlatformPostItem } from './types'

export function PostsDialog({
  account,
  open,
  onOpenChange
}: {
  account: AccountMeta | null
  open: boolean
  onOpenChange: (v: boolean) => void
}) {
  const qc = useQueryClient()
  const scroller = useRef<HTMLDivElement>(null)
  const more = useRef<HTMLButtonElement>(null)
  const id = account?.id
  const q = useInfiniteQuery({
    queryKey: ['account-posts', id],
    initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => apiJson<{ items: PlatformPostItem[]; total: number }>(
      `/api/platform/posts?account_id=${id}&limit=${pageParam === 0 ? 12 : 24}&offset=${pageParam}`, { signal }
    ),
    getNextPageParam: (last, pages, offset) => {
      const previous = new Set(pages.slice(0, -1).flatMap(p => p.items.map(row => row.id)))
      if (!last.items.some(row => !previous.has(row.id))) return undefined
      const next = offset + last.items.length
      return next < last.total ? next : undefined
    },
    enabled: open && !!id
  })
  const pages = q.data?.pages
  const items = useMemo(() => [...new Map(pages?.flatMap(p => p.items.map(row => [row.id, row] as const))).values()], [pages])
  const total = pages?.at(-1)?.total ?? 0
  const stalled = !!pages && !q.hasNextPage && items.length < total
  const { hasNextPage, isFetching, isError, fetchNextPage } = q
  useEffect(() => {
    if (!open || !more.current || !hasNextPage || isFetching || isError || typeof IntersectionObserver === 'undefined') return
    const observer = new IntersectionObserver(entries => {
      if (entries.some(e => e.isIntersecting)) void fetchNextPage({ cancelRefetch: false })
    }, { root: scroller.current, rootMargin: '350px' })
    observer.observe(more.current)
    return () => observer.disconnect()
  }, [hasNextPage, isFetching, isError, fetchNextPage, open, id])

  const anchor = useRef<{ id: string; top: number } | null>(null)
  useLayoutEffect(() => {
    const el = scroller.current
    if (!el || !anchor.current || isFetching) return
    const item = el.querySelector(`[data-post="${anchor.current.id}"]`)
    if (item) el.scrollTop += item.getBoundingClientRect().top - anchor.current.top
    anchor.current = null
  }, [items, isFetching])

  const onAction = useCallback(async (postId: number, action: PostAction, headers?: HeadersInit) => {
    const el = scroller.current
    try {
      const result = await apiJson<SyncResponse>(`/api/platform/posts/${postId}/${action}`, { method: 'POST', headers })
      if (action === 'sync') {
        if (result.ok !== false && !result.media_items?.some(isIssue))
          toast.success(result.media?.task_id ? '作品数据已更新，视频或转写将在后台补齐' : '作品数据已更新')
      } else {
        toast.success('已转入素材库')
        void qc.invalidateQueries({ queryKey: ['works'] })
        void qc.invalidateQueries({ queryKey: ['videos'] })
      }
      if (el && el === scroller.current) {
        const top = el.getBoundingClientRect().top
        const row = Array.from(el.querySelectorAll<HTMLElement>('[data-post]')).find(item => item.getBoundingClientRect().bottom > top)
        anchor.current = row ? { id: row.dataset.post!, top: row.getBoundingClientRect().top } : null
      }
      void qc.invalidateQueries({ queryKey: ['account-posts', id] })
      return result
    } catch (e) {
      if (action === 'sync') throw e
      toast.error((e as Error).message)
      return {}
    }
  }, [id, qc])

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="w-[min(860px,96vw)]">
        <DialogHeader>
          <DialogTitle>
            {account?.nickname || platformName(account?.platform || '')} 的作品
            <span className="ml-2 text-xs font-normal text-muted-foreground">{total} 条</span>
          </DialogTitle>
        </DialogHeader>
        <div key={id} ref={scroller} className="max-h-[calc(100dvh-7rem)] overflow-y-auto md:max-h-[70vh]">
          {q.isLoading ? (
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
              {Array.from({ length: 6 }).map((_, i) => (
                <Skeleton key={i} className="aspect-[4/3] w-full" />
              ))}
            </div>
          ) : !items.length && !stalled && !q.isError ? (
            <div className="flex h-32 items-center justify-center text-sm text-muted-foreground">
              暂无作品（先点「同步」拉取）
            </div>
          ) : (
            <ul className="grid grid-cols-2 gap-3 sm:grid-cols-3">
              {items.map((p, i) => (
                <PostCard key={p.id} post={p} index={i} onAction={onAction} />
              ))}
            </ul>
          )}
          {(q.isError || stalled) && (
            <div role="alert" className="py-3 text-center text-sm">
              {stalled ? '作品列表已变化，请重新加载' : '读取作品失败'}
              <Button variant="ghost" onClick={() => q.isFetchNextPageError ? void q.fetchNextPage() : void q.refetch()}>重试</Button>
            </div>
          )}
          {q.hasNextPage && !q.isError && (
            <Button ref={more} className="mt-2 w-full" variant="ghost" disabled={q.isFetching}
              onClick={() => void q.fetchNextPage({ cancelRefetch: false })}>
              {q.isFetchingNextPage ? '加载中…' : '加载更多作品'}
            </Button>
          )}
        </div>
      </DialogContent>
    </Dialog>
  )
}

type PostAction = 'sync' | 'to-material'

// 只为首屏六张卡错峰；后续整批用 CSS 短过渡，不为每个已加载作品创建动画控制器。
const PostCard = memo(function PostCard({ post: p, index, onAction }: {
  post: PlatformPostItem
  index: number
  onAction: (postId: number, action: PostAction, headers?: HeadersInit) => Promise<SyncResponse>
}) {
  const first = index < 6
  const qc = useQueryClient()
  const media = useMediaTask(`echo:post:${p.id}`, () => {
    void qc.invalidateQueries({ queryKey: ['library'] })
    void qc.invalidateQueries({ queryKey: ['account-posts', p.account_id] })
  })
  const sync = () => media.run(async headers => {
    const result = await onAction(p.id, 'sync', headers)
    return { ...(result.media || { status: 'skip', reason: result.message }), media_items: result.media_items }
  })
  return (
    <li
      data-post={p.id}
      className={`overflow-hidden rounded-lg border border-border bg-card motion-safe:animate-in fade-in-85 ${first ? 'slide-in-from-bottom-[14px]' : 'slide-in-from-bottom-1'}`}
      style={{
        animationFillMode: 'both',
        animationDuration: first ? '340ms' : '160ms',
        animationDelay: first ? `${index * 45}ms` : undefined,
        animationTimingFunction: `cubic-bezier(${EASE_OUT_EXPO.join(',')})`
      }}
    >
      <div className="relative aspect-[4/3] bg-muted">
        <CoverImage
          url={p.cover}
          alt=""
          className="h-full w-full object-cover"
          placeholder={<div className="flex h-full items-center justify-center text-xs md:text-[10px] font-semibold text-muted-foreground/60">ECHO</div>}
        />
        {p.page_url && (
          <a
            href={p.page_url}
            target="_blank"
            rel="noreferrer"
            className="absolute right-1.5 top-1.5 flex h-11 w-11 items-center justify-center rounded-md bg-black/45 p-1 text-white backdrop-blur-sm hover:bg-black/65"
          >
            <ExternalLink className="h-3 w-3" />
          </a>
        )}
      </div>
      <div className="p-2.5">
        <p className="line-clamp-2 min-h-8 text-xs font-medium leading-snug">{p.title || '（无标题）'}</p>
        <div className="tnum mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs md:text-[10px] text-muted-foreground">
          <span>👍 {fmtMetric(p.latest_stat, 'likes')}</span>
          <span>💬 {fmtMetric(p.latest_stat, 'comments')}</span>
          <span>⭐ {fmtMetric(p.latest_stat, 'favorites')}</span>
          <span className="flex-1" />
          <span className="whitespace-nowrap">{fmtDate(p.publish_time)}</span>
        </div>
        <div className="mt-2 flex items-center gap-1">
          {p.local_video_id ? (
            <Badge variant="success" className="text-xs md:text-[10px]">已转素材</Badge>
          ) : (
            <Button variant="outline" size="sm" className="h-11 text-xs md:h-7 md:text-[11px]" onClick={() => onAction(p.id, 'to-material')}>
              <PackagePlus className="h-3 w-3" /> 转素材
            </Button>
          )}
          <span className="flex-1" />
          <Button variant="ghost" size="icon" className="h-11 w-11 md:h-7 md:w-7" aria-label="同步作品" disabled={media.busy} onClick={sync}>
            <RefreshCw className={media.busy ? 'h-3 w-3 animate-spin' : 'h-3 w-3'} />
          </Button>
        </div>
        {media.message && (
          <p role="status" className={`mt-1 break-words text-xs ${media.issue ? 'text-destructive' : 'text-muted-foreground'}`}>
            {media.message}
            {media.busy && media.issue && <Button size="sm" variant="ghost" onClick={media.check}>重新加载</Button>}
          </p>
        )}
      </div>
    </li>
  )
})
