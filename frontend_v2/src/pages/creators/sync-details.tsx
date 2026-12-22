import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'
import { ChevronDown, LoaderCircle } from 'lucide-react'
import { apiJson } from '@/api/client'
import { Button } from '@/components/ui/button'
import { platformName } from '@/lib/format'
import { outcomeText, postStatus, retryMedia, type MediaItem, type MediaPart } from '../videos/media-sync'
import { useMediaTask } from '../videos/use-media-task'
import type { CreatorMeta, SyncJob } from './types'

function DetailRow({ item, jobId, account }: { item: MediaItem; jobId: number; account?: string }) {
  const qc = useQueryClient()
  const task = useMediaTask(item.post_id ? `echo:sync:${jobId}:${item.post_id}` : '', () => {
    void qc.invalidateQueries({ queryKey: ['library'] })
  })
  const retry = (part: MediaPart) => {
    if (item.post_id) {
      const target = { post_id: item.post_id }
      void task.run((headers) => retryMedia(target, part, headers))
    }
  }
  return (
    <li className="flex flex-wrap items-center gap-2 py-2 text-xs">
      <div className="min-w-0 flex-1 basis-56 space-y-1 break-words">
        <p className="font-medium">{item.title || '无标题'}</p>
        <p className="text-muted-foreground">
          {[account, platformName(item.platform), postStatus(item)].filter(Boolean).join(' · ')}
        </p>
        {task.message && (
          <p role="status" className={task.issue ? 'text-destructive' : 'text-accent'}>
            {task.message}
          </p>
        )}
      </div>
      {task.busy && <LoaderCircle className="h-4 w-4 animate-spin" />}
      {task.busy && task.issue && (
        <Button size="sm" variant="ghost" onClick={task.check}>
          重新加载
        </Button>
      )}
      {item.post_id && item.download?.retryable && (
        <Button size="sm" variant="outline" disabled={task.busy} onClick={() => retry('video')}>
          补下载
        </Button>
      )}
      {item.post_id && item.cover?.retryable && (
        <Button size="sm" variant="outline" disabled={task.busy} onClick={() => retry('cover')}>
          补封面
        </Button>
      )}
    </li>
  )
}

export function SyncDetails({ creator, job }: { creator: CreatorMeta; job: SyncJob | null }) {
  const [open, setOpen] = useState(false)
  const reduce = useReducedMotion()
  const latest = useQuery({
    queryKey: ['sync-jobs', 'creator', creator.id],
    queryFn: () => apiJson<{ items: SyncJob[] }>(`/api/platform/jobs?creator_id=${creator.id}&limit=50`),
    enabled: open && !job
  })
  const current = job || latest.data?.items.find((j) => j.creator_id === creator.id && j.job_type !== 'single')
  const detail = useQuery({
    queryKey: ['sync-jobs', 'detail', creator.id, current?.id],
    queryFn: () => apiJson<{ items: SyncJob[] }>('/api/platform/jobs?job_id=' + current?.id),
    enabled: open && !!current,
    refetchInterval: (q) => (q.state.data?.items[0]?.status === 'running' ? 4000 : false)
  })
  const row = detail.data?.items.find((j) => j.id === current?.id && j.creator_id === creator.id)
  const failed = current ? detail.isError : latest.isError
  const conclusion = row?.stats?.outcome || row?.outcome || current?.stats?.outcome || current?.outcome || ''
  const reload = () => (current ? detail.refetch() : latest.refetch())
  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-center gap-x-2">
        <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          <ChevronDown
            className={`h-3.5 w-3.5 transition-transform motion-reduce:transition-none ${open ? 'rotate-180' : ''}`}
          />
          {open ? '收起明细' : '查看明细'}
        </Button>
        {conclusion && conclusion !== 'running' && (
          <span className="text-xs text-muted-foreground">{outcomeText[conclusion]}</span>
        )}
      </div>
      <AnimatePresence initial={false}>
        {open && (
          <motion.div
            initial={{ opacity: 0.7, height: 0 }}
            animate={{ opacity: 1, height: 'auto' }}
            exit={{ opacity: 0, height: 0 }}
            transition={{ duration: reduce ? 0 : 0.18 }}
            className="overflow-hidden"
          >
            <div className="mt-1 max-h-96 overflow-auto rounded-md border border-border bg-muted/25 px-3 py-2 text-xs">
              {row?.message && <p className="break-words py-1">{row.message}</p>}
              {failed || conclusion === 'pending_check' ? (
                <div className="flex items-center justify-between gap-2">
                  <span>正在核对同步结果…</span>
                  <Button size="sm" variant="outline" onClick={() => void reload()}>
                    重新加载
                  </Button>
                </div>
              ) : null}
              {row?.media_items?.length ? (
                <ul className="divide-y divide-border">
                  {row.media_items.map((item, index) => (
                    <DetailRow
                      key={`${row.id}-${item.post_id || index}-${index}`}
                      item={item}
                      jobId={row.id}
                      account={creator.accounts.find((a) => a.id === item.account_id)?.nickname}
                    />
                  ))}
                </ul>
              ) : (
                !failed && (
                  <p className="py-2 text-muted-foreground">
                    {detail.isLoading || latest.isLoading || current?.status === 'running'
                      ? '正在读取同步明细…'
                      : conclusion === 'empty'
                        ? '暂无作品'
                        : '本次未记录明细'}
                  </p>
                )
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}
