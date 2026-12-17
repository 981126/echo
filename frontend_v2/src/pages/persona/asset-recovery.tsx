import { useEffect, useRef, useState } from 'react'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { motion } from 'framer-motion'
import { BookOpen, LoaderCircle, RefreshCw } from 'lucide-react'
import { apiJson } from '@/api/client'
import { getTask } from '@/api/task'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { toast } from '@/components/ui/toaster'
import { itemVariants, softIn } from '@/lib/motion'

const endpoint = '/api/persona/author-assets/recovery'
const limit = 20
type Selection = { id: number; digest: string }
type Preview = {
  total_videos: number
  covered_videos: number
  recoverable_count: number
  rebuild_task_id?: number | null
  total: number
  items: (Selection & {
    video_id: number | null
    title: string
    content: string
    quote: string
    eligible: boolean
    reason: string
  })[]
}

function RebuildReport({ taskId }: { taskId: number }) {
  const qc = useQueryClient()
  const task = useQuery({
    queryKey: ['asset-rebuild', taskId],
    queryFn: () => getTask(taskId),
    refetchInterval: (query) => (['running', 'pending'].includes(query.state.data?.status ?? '') ? 3000 : false)
  })
  const active = ['running', 'pending'].includes(task.data?.status ?? '')
  const seen = useRef(false)
  useEffect(() => {
    if (seen.current && !active) void qc.invalidateQueries({ queryKey: ['persona', 'asset-recovery'] })
    seen.current = active
  }, [active, qc])
  if (task.isError)
    return (
      <Button size="sm" variant="outline" onClick={() => void task.refetch()}>
        重试读取重建结果
      </Button>
    )
  if (active)
    return (
      <span className="flex items-center gap-1">
        <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
        正在整理作品素材 {task.data?.progress ?? 0}%
      </span>
    )
  if (task.data?.status === 'failed') return <span>上次重建中断，{task.data.error || '请查看任务记录'}</span>
  if (!task.data?.result) return null
  try {
    const report = JSON.parse(task.data.result) as Record<string, number>
    return (
      <span>
        上次重建 · 成功 {report.succeeded ?? '未知'} 篇，失败 {report.failed ?? '未知'} 篇，其中保留{' '}
        {report.retained ?? '未知'} 篇旧素材，跳过 {report.rejected ?? '未知'} 条无效引用
      </span>
    )
  } catch {
    return <span>上次重建没有可读取的统计</span>
  }
}

export function AssetRecovery() {
  const current = useQuery({
    queryKey: ['creators', 'current'],
    queryFn: () => apiJson<{ id: number | null }>('/api/creators/current')
  })
  if (current.isError)
    return (
      <Button variant="outline" size="sm" onClick={() => void current.refetch()}>
        重试读取主博主
      </Button>
    )
  if (!current.data?.id)
    return current.isLoading ? null : <p className="text-sm text-muted-foreground">选择主博主后可查看作品素材</p>
  return <RecoveryCard key={current.data.id} owner={current.data.id} />
}

function RecoveryCard({ owner }: { owner: number }) {
  const [offset, setOffset] = useState(0)
  const [keyword, setKeyword] = useState('')
  const [query, setQuery] = useState('')
  const [expanded, setExpanded] = useState(false)
  const [selected, setSelected] = useState<Selection[]>([])
  const qc = useQueryClient()
  const preview = useQuery({
    queryKey: ['persona', 'asset-recovery', owner, offset, query],
    queryFn: () =>
      apiJson<Preview>(`${endpoint}?offset=${offset}&limit=${limit}${query ? '&q=' + encodeURIComponent(query) : ''}`),
    placeholderData: keepPreviousData,
    retry: false
  })
  const restore = useMutation({
    mutationFn: (items: Selection[]) =>
      apiJson<{ restored_ids: number[] }>(endpoint, { method: 'POST', body: JSON.stringify({ items }) }),
    onSuccess: async (result) => {
      setSelected([])
      setOffset(0)
      toast.success(`已恢复 ${result.restored_ids.length} 条作品素材`)
      await qc.invalidateQueries({ queryKey: ['persona', 'asset-recovery', owner] })
    }
  })
  const page = preview.data
  const conflict = [404, 409].includes((restore.error as { status?: number } | null)?.status ?? 0)
  const busy = restore.isPending || preview.isFetching
  const stale = selected.some((s) => !page?.items.some((i) => i.eligible && i.id === s.id && i.digest === s.digest))
  function refresh() {
    restore.reset()
    setSelected([])
    void preview.refetch()
  }
  function move(next: number) {
    setSelected([])
    restore.reset()
    setOffset(next)
  }
  function search(value: string) {
    if (busy) return
    const next = value.trim()
    setKeyword(next)
    setQuery(next)
    if (next === query && !offset) refresh()
    else move(0)
  }
  return (
    <motion.section variants={itemVariants}>
      <Card>
        <CardHeader className="flex-row flex-wrap items-center gap-2">
          <BookOpen className="h-4 w-4 text-accent" />
          <CardTitle>作品素材</CardTitle>
          {page && (
            <>
              <span className="text-xs text-muted-foreground">
                已覆盖 {page.covered_videos} / {page.total_videos} 篇有效作品
              </span>
              <span className="text-xs text-muted-foreground">待确认素材 {page.recoverable_count} 条</span>
            </>
          )}
          <span className="flex-1" />
          {preview.isError && (
            <span role="alert" className="text-xs text-destructive">
              {preview.error.message}
            </span>
          )}
          <Button size="sm" variant="ghost" disabled={busy} onClick={refresh}>
            {preview.isFetching ? (
              <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <RefreshCw className="h-3.5 w-3.5" />
            )}
            刷新原话
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={(!page && !expanded) || restore.isPending}
            aria-expanded={expanded}
            onClick={() => setExpanded(!expanded)}
          >
            {expanded ? '收起原话' : '查看原话'}
          </Button>
        </CardHeader>
        {!!page?.rebuild_task_id && (
          <CardContent className="pt-0 text-xs text-muted-foreground">
            <RebuildReport key={page.rebuild_task_id} taskId={page.rebuild_task_id} />
          </CardContent>
        )}
        {expanded && (
          <CardContent className="space-y-3 pt-0 text-xs">
            <form
              className="flex flex-wrap items-center gap-2"
              onSubmit={(event) => {
                event.preventDefault()
                search(keyword)
              }}
            >
              <Input
                aria-label="搜索作品素材"
                maxLength={100}
                className="min-w-36 max-w-md flex-1"
                placeholder="作品标题、原话或旧提炼"
                value={keyword}
                onChange={(event) => setKeyword(event.target.value)}
              />
              <Button size="sm" variant="outline" type="submit" disabled={busy}>
                搜索
              </Button>
              <Button
                size="sm"
                variant="ghost"
                type="button"
                disabled={busy || (!keyword && !query)}
                onClick={() => search('')}
              >
                清除
              </Button>
              <span role="status" className="text-muted-foreground">
                {preview.isFetching ? '查询中…' : query && page ? `匹配 ${page.total} 条` : ''}
              </span>
            </form>
            {!page ? null : !page.total ? (
              <p className="break-words text-muted-foreground">
                {query
                  ? `未找到与“${query}”匹配的素材，请换个关键词或清除搜索。`
                  : '暂无可核对的归档素材。只有本人已发布作品的旧提炼会在这里显示。'}
              </p>
            ) : (
              <>
                <p className="text-muted-foreground">请核对原话和旧提炼。只恢复本页勾选的素材，其他资料保持归档。</p>
                <motion.div
                  key={preview.isPlaceholderData ? 'loading' : `${offset}:${query}`}
                  initial={{ opacity: 0.85, y: 4 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={softIn}
                  className="max-h-96 divide-y overflow-y-auto rounded-lg border px-3"
                >
                  {page.items.map((row) => (
                    <div key={row.id} className="flex items-start gap-3 py-3">
                      <Checkbox
                        aria-label={`选择素材 ${row.id}`}
                        checked={selected.some((s) => s.id === row.id)}
                        disabled={busy || !row.eligible || conflict || stale || !row.digest}
                        onCheckedChange={(checked) =>
                          setSelected((old) =>
                            checked ? [...old, { id: row.id, digest: row.digest }] : old.filter((s) => s.id !== row.id)
                          )
                        }
                      />
                      <div className="min-w-0 space-y-1 break-words">
                        {row.video_id ? (
                          <a href={`#/videos?edit=${row.video_id}`} className="font-medium text-accent hover:underline">
                            {row.title || `作品 #${row.video_id}`}
                          </a>
                        ) : (
                          <b>原作品不可用</b>
                        )}
                        {row.quote && <blockquote className="border-l-2 border-accent/40 pl-2">{row.quote}</blockquote>}
                        {row.content && <p className="text-muted-foreground">旧提炼 · {row.content}</p>}
                        {row.reason && <p className="text-warning">{row.reason}</p>}
                      </div>
                    </div>
                  ))}
                </motion.div>
                {(restore.isError || stale) && (
                  <p role="alert" className="text-destructive">
                    {conflict || stale ? '原话或素材状态已变化，请刷新后重新勾选。' : restore.error?.message}
                  </p>
                )}
                <div className="flex flex-wrap items-center gap-2">
                  {page.total > limit && (
                    <>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={busy || !offset}
                        onClick={() => move(offset - limit)}
                      >
                        上一页
                      </Button>
                      <span>
                        {offset / limit + 1} / {Math.ceil(page.total / limit)}
                      </span>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={busy || offset + limit >= page.total}
                        onClick={() => move(offset + limit)}
                      >
                        下一页
                      </Button>
                    </>
                  )}
                  <Button
                    size="sm"
                    className="ml-auto"
                    disabled={busy || conflict || stale || !selected.length}
                    onClick={() => restore.mutate(selected)}
                  >
                    {restore.isPending && <LoaderCircle className="h-3.5 w-3.5 animate-spin" />}恢复所选（
                    {selected.length}）
                  </Button>
                </div>
              </>
            )}
          </CardContent>
        )}
      </Card>
    </motion.section>
  )
}
