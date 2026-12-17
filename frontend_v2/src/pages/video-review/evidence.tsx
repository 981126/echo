import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { motion, useReducedMotion } from 'framer-motion'
import { ChevronDown, Loader2, Play } from 'lucide-react'
import { apiJson } from '@/api/client'
import { Button } from '@/components/ui/button'
import { Progress } from '@/components/ui/progress'
import { cn } from '@/lib/utils'
import { formatMetric, WatchTrendChart } from './charts'
import { waitForReviewTask } from './use-review-task'
import type { EvidenceSegment, Modality, Review, Verification } from './types'

interface Scope {
  task_id?: number
  provider: string
  model: string
  range: [number, number]
  enabled: Record<Modality, boolean>
  modalities: Modality[]
  frame_count: number
  frame_ms?: number[]
  audio_seconds: number
  confirmation: string
  reused?: boolean
  limitations?: string[]
}

interface PanelProps {
  review: Review
  reload: (postId: number) => Promise<void>
  adopt: (action: string) => void
  adopting: boolean
}

const seconds = (ms: number) => `${ms / 1000} 秒`
const span = (start: number, end: number) => `${start / 1000}–${seconds(end)}`
const pct = (ratio: number) => `${(ratio * 100).toFixed(2)}%`
const modality = { image: '画面', audio: '原声' }
const choices = ['image', 'audio'] as const
const stamp = (date?: string | null) => date?.slice(0, 16).replace('T', ' ') || '时间未知'

function RangeResult({ segment }: { segment: EvidenceSegment }) {
  if (segment.kind === 'opening')
    return <p className="text-sm text-muted-foreground">仅回看开场，现有数据无法定位明显流失。</p>
  const d = segment.delta_pp
  return (
    <div className="grid gap-3 rounded-xl bg-muted/50 p-3 text-sm sm:grid-cols-2">
      <div>
        <div className="mb-1 text-xs text-muted-foreground">本条留存</div>
        {segment.current_start != null && segment.current_end != null && (
          <strong className="tnum">
            {pct(segment.current_start)} → {pct(segment.current_end)}
          </strong>
        )}
        {segment.drop_pp != null && <div className="mt-1 text-xs">下降 {segment.drop_pp} 个百分点</div>}
      </div>
      <div>
        <div className="mb-1 text-xs text-muted-foreground">此时段平台同类参考</div>
        {segment.reference_start != null && segment.reference_end != null ? (
          <>
            <strong className="tnum">
              {pct(segment.reference_start)} → {pct(segment.reference_end)}
            </strong>
            {segment.reference_drop_pp != null && (
              <div className="mt-1 text-xs">
                {segment.reference_drop_pp < 0 ? '上升' : '下降'} {Math.abs(segment.reference_drop_pp)} 个百分点
              </div>
            )}
          </>
        ) : (
          <span className="text-xs">缺少同一时刻的参考数据</span>
        )}
      </div>
      {d != null && (
        <p className="border-t border-border pt-2 text-xs leading-5 sm:col-span-2">
          <strong className={d > 0 ? 'text-amber-700 dark:text-amber-300' : 'text-foreground'}>
            {d === 0 ? '与参考跌幅相同' : `较参考${d > 0 ? '多' : '少'}跌 ${Math.abs(d)} 个百分点`}
          </strong>
          <span className="ml-2 text-muted-foreground">时间重合不能证明原因。</span>
        </p>
      )}
    </div>
  )
}

function VerificationRows({ review, reload }: Pick<PanelProps, 'review' | 'reload'>) {
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  async function confirm(row: Verification, adoption: Verification['adoption']) {
    setSaving(true)
    setError('')
    try {
      await apiJson(`/api/douyin-review/reviews/${review.id}/verification`, {
        method: 'PUT',
        body: JSON.stringify({ run_id: row.run_id, post_id: row.post_id, adoption })
      })
      await reload(review.post.post_id)
    } catch (e) {
      setError(e instanceof Error ? e.message : '确认失败，请重试')
    } finally {
      setSaving(false)
    }
  }
  return (
    <>
      {review.verification?.map((row) => (
        <div key={row.run_id} className="space-y-2 rounded-xl border border-border p-3 text-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h4 className="font-medium">上次准备改什么</h4>
            <Link className="text-xs text-indigo-600 dark:text-indigo-300" to={`/drafts?id=${row.draft_id}`}>
              查看草稿 ↗
            </Link>
          </div>
          <p>{row.action}</p>
          {saving && (
            <p role="status" className="flex items-center gap-2 text-xs">
              <Loader2 className="h-3 w-3 animate-spin" />
              正在保存采用情况
            </p>
          )}
          {row.post_id && (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-xs">发布时实际改了吗？</span>
              {(['applied', 'not_applied', 'unknown'] as const).map((v, i) => (
                <Button
                  key={v}
                  size="sm"
                  disabled={saving}
                  aria-pressed={v === row.adoption}
                  variant={v === row.adoption ? 'default' : 'outline'}
                  onClick={() => void confirm(row, v)}
                >
                  {['已采用', '未采用', '暂不确定'][i]}
                </Button>
              ))}
            </div>
          )}
          {row.age_days != null && (
            <p>
              发布后第 {row.age_days} 天 · {row.label} · {formatMetric(row.before, row.unit)} →{' '}
              {formatMetric(row.after, row.unit)}
            </p>
          )}
          <p className="text-xs text-muted-foreground">{row.limitations.join(' · ')}</p>
        </div>
      ))}
      {error && (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      )}
    </>
  )
}

function Clip({
  review,
  segment,
  reload,
  active
}: Pick<PanelProps, 'review' | 'reload'> & { segment: EvidenceSegment; active: boolean }) {
  const video = useRef<HTMLVideoElement>(null)
  const [player, setPlayer] = useState<{ ms: number; play: boolean } | null>(null)
  const [scope, setScope] = useState<Scope | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const running = review.segment_tasks?.find((t) => t.segment_id === segment.id)
  const [taskId, setTaskId] = useState<number | undefined>(running?.id)
  const [progress, setProgress] = useState({ note: running?.note || '正在准备片段', progress: running?.progress || 5 })
  const [showPanel, setShowPanel] = useState(false)
  const url = `/api/douyin-review/reviews/${review.id}/segments/${segment.id}/analyze`
  const postId = review.post.post_id
  const busy = pending || !!taskId
  const request = useRef(0)
  const local = review.local_video_url
  const canAnalyze = !!local && !!segment.preview_end_ms

  async function submit(modes: Modality[], confirmation?: string) {
    const id = ++request.current
    setPending(true)
    setError('')
    try {
      const response = await apiJson<Scope>(url, {
        method: 'POST',
        body: JSON.stringify({
          modalities: modes,
          preview_only: !confirmation,
          ...(confirmation ? { confirmation } : {})
        })
      })
      if (id !== request.current) return
      if (response.task_id) {
        setTaskId(response.task_id)
        setProgress({ note: confirmation ? '核对已授权内容' : '正在本地测量', progress: 5 })
      } else if (confirmation) await reload(postId)
      else setScope(response)
      if (confirmation) {
        setShowPanel(false)
        setScope(null)
      }
    } catch (e) {
      if (id !== request.current) return
      setError(e instanceof Error ? e.message : '本项核对失败，请重试')
      setScope(null)
      setShowPanel(false)
    } finally {
      if (id === request.current) setPending(false)
    }
  }

  useEffect(() => {
    if (!taskId) return
    const controller = new AbortController()
    const { signal } = controller
    void waitForReviewTask(taskId, signal, setProgress)
      .then(async () => {
        if (!signal.aborted) await reload(postId)
        if (showPanel && !signal.aborted) {
          const data = await apiJson<Scope>(url, {
            method: 'POST',
            body: JSON.stringify({ modalities: [], preview_only: true }),
            signal
          })
          if (!signal.aborted && !data.task_id) setScope(data)
        }
      })
      .catch((e) => {
        if (!signal.aborted) {
          setShowPanel(false)
          setScope(null)
          setError(e instanceof Error ? e.message : '片段处理未完成，请重试')
        }
      })
      .finally(() => {
        if (!signal.aborted) setTaskId(undefined)
      })
    return () => controller.abort()
  }, [taskId, postId, reload, showPanel, url])

  function locate(ms: number, play = false) {
    setPlayer({ ms, play })
    const el = video.current
    if (el) {
      el.currentTime = ms / 1000
      if (play) void el.play().catch(() => setError('请在播放器中手动播放'))
      else el.pause()
    }
    if (!busy && canAnalyze && !segment.measured) void submit([])
  }

  function cancel() {
    request.current++
    setPending(false)
    setScope(null)
    setShowPanel(false)
  }
  // 收起片段时继续跟进后台任务，卸载播放器，避免隐藏的原声继续播放。
  if (!active) return null
  const selected = scope?.modalities ?? []
  return (
    <div className="space-y-4">
      <RangeResult segment={segment} />
      {segment.sentences.length > 0 ? (
        <div className="space-y-1 text-sm leading-6">
          <p className="text-xs font-medium text-muted-foreground">
            {segment.precision === 'chunk' ? '仅能定位到转写片段，无法判断具体句子' : '当时说了什么 · 含前后文'}
          </p>
          {segment.sentences.map((line) => (
            <div
              key={line.id}
              className={cn(
                'flex items-baseline gap-3 rounded-md px-2 py-1',
                line.role === 'inside'
                  ? 'border-l-2 border-indigo-400 bg-indigo-50/60 dark:bg-indigo-950/30'
                  : 'text-muted-foreground'
              )}
            >
              <button
                disabled={!local}
                className="tnum shrink-0 text-xs enabled:cursor-pointer enabled:text-indigo-600 enabled:hover:underline dark:enabled:text-indigo-300"
                onClick={() => locate(line.start_ms)}
              >
                {seconds(line.start_ms)}
              </button>
              <span>{line.text}</span>
            </div>
          ))}
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">暂无可对齐的分句时间。可从作品概况核对已有转写。</p>
      )}
      {local ? (
        <div className="space-y-3">
          <div className="flex flex-wrap gap-2">
            <Button data-locate size="sm" variant="outline" onClick={() => locate(segment.start_ms)}>
              <Play className="h-3.5 w-3.5" />
              定位原片
            </Button>
            <Button size="sm" variant="outline" onClick={() => locate(segment.preview_start_ms)}>
              查看关键帧
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={segment.has_audio === false}
              onClick={() => locate(segment.preview_start_ms, true)}
            >
              播放原声
            </Button>
            <Button
              size="sm"
              disabled={busy || !canAnalyze || showPanel}
              onClick={() => {
                setShowPanel(true)
                void submit([])
              }}
            >
              分析这一段
            </Button>
          </div>
          {!canAnalyze && <p className="text-xs text-muted-foreground">时长未核实，仅能本地回看。</p>}
          {player && (
            <div className="space-y-2 rounded-lg border border-border p-3">
              <video
                ref={video}
                className="max-h-[45vh] w-full rounded-lg bg-black"
                playsInline
                controls
                preload="metadata"
                src={local}
                onError={() => setError('原片无法播放，请检查本地素材或重新分析。')}
                onLoadedMetadata={(e) => {
                  e.currentTarget.currentTime = player.ms / 1000
                  if (player.play) void e.currentTarget.play().catch(() => setError('请在播放器中手动播放'))
                }}
                onTimeUpdate={(e) => {
                  if (
                    player.play &&
                    segment.preview_end_ms &&
                    e.currentTarget.currentTime * 1000 >= segment.preview_end_ms
                  )
                    e.currentTarget.pause()
                }}
              />
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="text-muted-foreground">仅本地预览</span>
                {segment.frame_ms?.map((ms) => (
                  <Button key={ms} size="sm" variant="outline" onClick={() => locate(ms)}>
                    帧 · {seconds(ms)}
                  </Button>
                ))}
                <Button size="sm" variant="ghost" onClick={() => locate(segment.preview_start_ms, true)}>
                  重播
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setPlayer(null)}>
                  关闭播放器
                </Button>
              </div>
            </div>
          )}
          {segment.measured && (
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              本地测量
              {segment.local_marks.length === 0 && <span>暂无明显标记</span>}
              {segment.local_marks.map((mark) => (
                <button
                  key={mark.kind + mark.start_ms}
                  className="cursor-pointer rounded bg-muted px-2 py-1 hover:underline"
                  onClick={() => locate(mark.start_ms)}
                >
                  {span(mark.start_ms, mark.end_ms)} · {mark.kind === 'change' ? '画面变化较大' : '低音量'}
                </button>
              ))}
            </div>
          )}
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">
          本地原片缺失或已变化，无法定位和发送片段。可在素材库核对关联后重新分析。
        </p>
      )}
      {busy && (
        <div role="status" className="space-y-2 text-xs">
          <div className="flex items-center gap-2">
            <Loader2 className="h-3 w-3 animate-spin" />
            {taskId ? progress.note : '正在核对范围'}
          </div>
          {taskId && <Progress value={progress.progress} />}
        </div>
      )}
      {error && (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      )}
      {showPanel && scope && (
        <motion.div
          className="space-y-3 rounded-xl border border-indigo-200 bg-indigo-50/40 p-4 text-sm dark:border-indigo-900 dark:bg-indigo-950/30"
          initial={{ opacity: 0.5 }}
          animate={{ opacity: 1 }}
        >
          <h4 className="font-medium">确认本次分析范围</h4>
          <p>
            {scope.provider} · {scope.model} · {span(...scope.range)}
          </p>
          <div className="flex gap-4">
            {choices.map((kind) => (
              <label key={kind} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={selected.includes(kind)}
                  disabled={busy || !scope.enabled[kind]}
                  onChange={(e) =>
                    void submit(e.target.checked ? [...selected, kind] : selected.filter((v) => v !== kind))
                  }
                />
                {modality[kind]}
              </label>
            ))}
          </div>
          {!scope.enabled.image && segment.frame_ms?.length === 0 && (
            <p className="text-xs">没有可用关键帧，请核对原片。</p>
          )}
          {!scope.enabled.image && segment.frame_ms?.length !== 0 && (
            <p className="text-xs">
              当前未启用画面分析。可到
              <Link to="/prompts" className="text-indigo-600 underline">
                {' '}
                AI 设置{' '}
              </Link>
              将「视频复盘」切换到支持看图的 Kimi，再回来确认片段。
            </p>
          )}
          {!scope.enabled.audio && (
            <p className="text-xs">
              {segment.has_audio === false
                ? '未检测到音轨，无法听取原声。'
                : '当前模型不支持原声或此段没有可发送的局部音轨，仍可本地回听。'}
            </p>
          )}
          {scope.limitations?.map((note) => (
            <p key={note}>{note}</p>
          ))}
          <p className="text-xs leading-5">
            {scope.reused
              ? '已复用之前的分析，没有重新发送。'
              : [
                  scope.frame_count
                    ? `${scope.frame_count} 张静帧（${scope.frame_ms?.map(seconds).join('、') ?? '所选片段'}）`
                    : '',
                  scope.audio_seconds ? `${scope.audio_seconds} 秒原声` : ''
                ]
                  .filter(Boolean)
                  .join(' · ') || '选择需要核对的媒体。'}{' '}
            原片留在本地。
          </p>
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              disabled={busy || !selected.length || !scope.confirmation || !!scope.reused}
              onClick={() => void submit(selected, scope.confirmation)}
            >
              确认发送所选内容
            </Button>
            <Button size="sm" variant="outline" disabled={busy} onClick={cancel}>
              取消
            </Button>
          </div>
        </motion.div>
      )}
      {segment.media.map((item) => (
        <div key={item.kind} className="space-y-1 rounded-lg bg-muted/50 p-3 text-sm">
          <div className="text-xs text-muted-foreground">
            {modality[item.kind]}观察 · {item.source.model} · {stamp(item.source.processed_at)}
            {item.source.reused && ' · 已复用'}
          </div>
          {item.source.reason && <p>{item.source.reason}</p>}
          {item.observations.map((o, i) => (
            <div key={i}>
              <button
                disabled={!local}
                className="mr-2 text-indigo-500 enabled:cursor-pointer"
                onClick={() => locate(o.start_ms, item.kind === 'audio')}
              >
                {o.start_ms === o.end_ms ? seconds(o.start_ms) : span(o.start_ms, o.end_ms)}
              </button>
              {o.observation}
            </div>
          ))}
        </div>
      ))}
    </div>
  )
}

export function EvidencePanel({ review, reload, adopt, adopting }: PanelProps) {
  const evidence = review.evidence_review
  const [open, setOpen] = useState(review.segment_tasks?.[0]?.segment_id || evidence?.segments[0]?.id)
  const reduced = useReducedMotion()
  const trend = review.charts.retention
  const text = evidence?.sources.find((s) => s.kind === 'text')
  const media =
    evidence?.segments.flatMap((s) => s.media.filter((m) => m.source.status === 'done' && m.observations.length)) ?? []
  const frames = [...new Set(media.filter((m) => m.kind === 'image').flatMap((m) => m.frame_ms))]
    .sort((a, b) => a - b)
    .map(seconds)
  const heard = media.flatMap((m) =>
    m.kind === 'audio' && m.start_ms != null && m.end_ms != null ? [span(m.start_ms, m.end_ms)] : []
  )
  const ranges =
    evidence?.text_ranges.flatMap((r) => (r.start != null && r.end != null ? [`第 ${r.start + 1}–${r.end} 字`] : [])) ??
    []
  const timed =
    evidence?.text_ranges.flatMap((r) =>
      r.start_ms != null && r.end_ms != null ? [span(r.start_ms, r.end_ms)] : []
    ) ?? []
  const plan = evidence?.experiment
  const content = useRef<HTMLDivElement>(null)
  return (
    <motion.section
      aria-label="本次分析依据"
      className="space-y-4 rounded-2xl border border-border bg-card p-4 shadow-card md:p-5"
      initial={reduced ? false : { opacity: 0.75 }}
      animate={{ opacity: 1 }}
      transition={{ duration: 0.18 }}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-base font-semibold">本次分析依据</h2>
        <span className="text-xs text-muted-foreground">
          {evidence ? '指标时间' : '报告时间'} · {stamp(evidence ? evidence.data_at : review.data_time)}
        </span>
      </div>
      {!evidence ? (
        <p className="rounded-lg bg-muted p-3 text-sm">历史报告，未记录音画覆盖。可使用已有数据重新分析。</p>
      ) : (
        <>
          <div className="grid gap-2 text-xs leading-5 sm:grid-cols-3">
            <div className="rounded-lg bg-muted/60 px-3 py-2">
              <div className="font-medium">
                文字 · {text?.model || '本地计算'}
                {text?.reused && ' · 已复用'}
              </div>
              {text?.processed_at && <div className="text-muted-foreground">{stamp(text.processed_at)}</div>}
              {ranges.length || timed.length ? (
                <>
                  已读 {ranges.join('、')}
                  {timed.length > 0 && (
                    <details>
                      <summary className="cursor-pointer">另含时间轴原句</summary>
                      {[...new Set(timed)].join('、')}
                    </details>
                  )}
                </>
              ) : (
                '未记录文字模型已读范围'
              )}
            </div>
            <div className="rounded-lg bg-muted/60 px-3 py-2">
              <div className="font-medium">画面</div>
              {frames.length ? '已看静帧 · ' + frames.join('、') : '未看画面'}
            </div>
            <div className="rounded-lg bg-muted/60 px-3 py-2">
              <div className="font-medium">原声</div>
              {heard.length ? '已听 · ' + heard.join('、') : '未听原声'}
            </div>
          </div>
          <p className="text-xs text-muted-foreground">
            数据由程序计算 · 本人历史对照 · {review.baseline_note || `${review.comparison.count} 条作品`}。
            {review.comparison.sample_note}
          </p>
        </>
      )}
      {!!review.warnings?.length && (
        <div className="space-y-1 border-l-2 border-amber-400 pl-3 text-xs leading-5 text-muted-foreground">
          {review.warnings.map((w, i) => (
            <p key={i}>{w}</p>
          ))}
        </div>
      )}
      {trend.historical && (
        <p className="rounded-lg bg-amber-50 px-3 py-2 text-xs leading-5 text-amber-800 dark:bg-amber-950/30 dark:text-amber-200">
          历史曲线 · {stamp(trend.data_at)} · 当时播放 {trend.plays?.toLocaleString('zh-CN') ?? '未知'}
          。以下留存与平台参考来自同一次历史记录，与本次最新统计分开看。
        </p>
      )}
      {evidence && (
        <>
          {trend.points?.length > 0 && (
            <WatchTrendChart
              data={trend}
              onLocate={(index) => {
                const segment = evidence.segments[index]
                if (!segment) return
                setOpen(segment.id)
                requestAnimationFrame(() => {
                  content.current?.scrollIntoView?.({ block: 'nearest', behavior: reduced ? 'instant' : 'smooth' })
                  content.current?.querySelector<HTMLButtonElement>('[data-locate]')?.click()
                })
              }}
            />
          )}
          <div ref={content} className="space-y-2">
            <h3 className="text-sm font-semibold">先看这一段</h3>
            {evidence.segments.map((segment) => (
              <div key={segment.id} className="rounded-xl border border-border">
                <button
                  type="button"
                  className="flex w-full cursor-pointer items-center gap-3 p-3 text-left text-sm transition-colors hover:bg-muted/40"
                  aria-expanded={open === segment.id}
                  onClick={() => setOpen(open === segment.id ? '' : segment.id)}
                >
                  <span className="tnum font-semibold">{span(segment.start_ms, segment.end_ms)}</span>
                  <span className="text-xs text-muted-foreground">
                    {segment.kind === 'opening' ? '开场观察' : '留存变化'}
                  </span>
                  <ChevronDown
                    className={cn(
                      'ml-auto h-4 w-4 transition-transform motion-reduce:transition-none',
                      open === segment.id && 'rotate-180'
                    )}
                  />
                </button>
                <motion.div
                  className={open === segment.id ? 'px-3 pb-3' : 'hidden'}
                  initial={false}
                  animate={{ opacity: open === segment.id || reduced ? 1 : 0.5 }}
                  transition={{ duration: 0.18 }}
                >
                  <Clip active={open === segment.id} review={review} segment={segment} reload={reload} />
                </motion.div>
              </div>
            ))}
          </div>
          {plan && (
            <div className="space-y-2 rounded-xl bg-indigo-50/70 p-4 text-sm leading-6 dark:bg-indigo-950/30">
              <h3 className="font-semibold">下一条只试一处</h3>
              <p className="text-muted-foreground">待验证的判断 · {plan.observation}</p>
              {plan.quote && <blockquote className="text-muted-foreground">原句「{plan.quote}」</blockquote>}
              <p>{plan.action}</p>
              <p className="text-xs text-muted-foreground">
                观察指标 · {review.metrics.find((m) => m.key === plan.target_metric)?.label || plan.target_metric}
              </p>
              <Button size="sm" disabled={adopting} onClick={() => adopt(plan.action)}>
                {adopting && <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" />}用这条改法写脚本
              </Button>
            </div>
          )}
          <VerificationRows review={review} reload={reload} />
        </>
      )}
    </motion.section>
  )
}
