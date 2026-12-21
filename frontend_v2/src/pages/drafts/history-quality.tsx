import { useState } from 'react'
import { motion, useReducedMotion } from 'framer-motion'
import { ChevronDown, LocateFixed } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ThinkingDots } from '@/components/ui/thinking-dots'
import { softIn } from '@/lib/motion'
import { cn } from '@/lib/utils'
import type { GenerationReview } from './generation-run-panels'
import {
  finalReview,
  historyTime,
  isLive,
  stageLabels,
  type DiscussionData,
  type HistoryRecord,
  type HistoryStep,
  type QualityData
} from './history'
import { useReadingState } from './history-reading'

export interface QualityActions {
  busy: boolean
  onLocate: (quote: string) => Promise<string>
  onApply?: (index: number) => void
  onReplace?: (quote: string, replacement: string) => Promise<string>
}

interface QualityProps {
  record: HistoryRecord
  discussion: DiscussionData
  quality?: QualityData
  actions?: QualityActions
  notice?: string
}

const dimensions = { first5: '五秒留人', hold: '中段推进', follow: '关注理由', response: '讨论或共鸣' }
const quotes = {
  promise_quote: '开头承诺',
  payoff_quote: '正文兑现',
  angle_quote: '指定讲法',
  experiment_quote: '复盘实验',
  answer_quote: '回应追问'
}
const meta = 'text-xs leading-relaxed text-muted-foreground'

function validScore(value?: number): value is number {
  return typeof value === 'number' && value >= 1 && value <= 5
}

function verdict({ record, discussion, quality, notice }: QualityProps) {
  if (record.status === 'queued') return '排队中'
  if (record.status === 'running') {
    if (record.stage === 'review') return '检查中'
    return record.stage && stageLabels[record.stage] ? stageLabels[record.stage] + '中' : '创作进行中'
  }
  if (record.status === 'failed') return record.stage === 'review' ? '检查失败' : '创作失败'
  if (record.status === 'interrupted') return record.stage === 'review' ? '检查中断' : '创作中断'
  if (record.status === 'needs_input') return '待补充'
  const review = finalReview(discussion, quality)
  if (!review || quality?.review_step_index == null) return '未记录'
  if (review.executed === false) return '未执行评审'
  if (review.executed !== true) return '执行状态未记录'
  const state = discussion.steps[quality.review_step_index].status
  if (state === 'failed') return '检查失败'
  if (state === 'interrupted') return '检查中断'
  if (record.status === 'needs_review') return '待修改'
  if (review.logic_passed === false) return '未通过'
  if (state === 'completed' && record.status === 'succeeded' && record.quality_passed === true) {
    return notice || record.current !== true || record.reverted ? '当时质量通过' : '质量通过'
  }
  return '结论未记录'
}

export function QualityStatus(props: QualityProps) {
  const label = verdict(props)
  if (isLive(props.record))
    return (
      <span className="inline-flex items-center gap-1 text-accent">
        <ThinkingDots />
        {label}
      </span>
    )
  const variant =
    label === '质量通过'
      ? 'success'
      : ['待补充', '待修改', '未通过', '检查中断', '检查失败'].includes(label)
        ? 'warning'
        : 'secondary'
  return <Badge variant={variant}>{label}</Badge>
}

function CheckButton({ busy, run, replace = false }: { busy: boolean; run: () => Promise<string>; replace?: boolean }) {
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  return (
    <>
      <Button
        type="button"
        variant={replace ? 'outline' : 'link'}
        size="sm"
        className={replace ? undefined : 'px-0'}
        disabled={busy || pending}
        onClick={async () => {
          setPending(true)
          setError('')
          try {
            setError(await run())
          } catch {
            setError('暂时无法核对当前稿，请稍后再试')
          } finally {
            setPending(false)
          }
        }}
      >
        {pending ? <ThinkingDots /> : !replace && <LocateFixed aria-hidden className="h-3.5 w-3.5" />}
        {replace ? '仅替换这句' : '定位原句'}
      </Button>
      {error && (
        <p role="alert" className="text-xs text-warning">
          {error}
        </p>
      )}
    </>
  )
}

function Quote({ text, label, actions }: { text?: string; label?: string; actions?: QualityActions }) {
  if (!text?.trim()) return null
  return (
    <div className="flex flex-wrap items-center gap-x-2">
      <p className="min-w-0 whitespace-pre-wrap">
        {label && <span className={meta}>{label} · </span>}
        {text}
      </p>
      {actions && <CheckButton busy={actions.busy} run={() => actions.onLocate(text)} />}
    </div>
  )
}

function Report({
  review,
  quality,
  actions
}: {
  review?: GenerationReview
  quality?: QualityData
  actions?: QualityActions
}) {
  const opening = quality?.opening_check
  const preview = opening?.preview
  const characters = preview?.characters
  const samples = preview?.sample_count
  const charsKnown = characters != null && Number.isSafeInteger(characters) && characters >= 0
  const samplesKnown = samples != null && Number.isSafeInteger(samples) && samples > 0
  const watch = (Object.keys(dimensions) as (keyof typeof dimensions)[]).filter((key) =>
    validScore(review?.watch?.[key]?.score)
  )
  const checks = (Object.keys(quotes) as (keyof typeof quotes)[]).filter((key) => review?.[key]?.trim())
  return (
    <div className="space-y-3">
      {review?.executed === true && (
        <div className="tnum flex flex-wrap items-center gap-x-3 gap-y-1">
          {review.logic_passed != null && (
            <Badge variant={review.logic_passed ? 'success' : 'destructive'}>
              逻辑与事实{review.logic_passed ? '通过' : '未通过'}
            </Badge>
          )}
          {validScore(review.attraction_score) && <span>吸引力 {review.attraction_score}/5</span>}
          {validScore(review.author_score) && <span>作者感 {review.author_score}/5</span>}
        </div>
      )}
      {(preview?.text?.trim() || charsKnown || samplesKnown) && (
        <div>
          <p className={cn(meta, 'tnum')}>
            前 5 秒估读
            {charsKnown && ` · 约 ${characters} 字`}
            {' · '}
            {samplesKnown ? `按 ${samples} 条本人口播的语速估算` : '粗估'}
          </p>
          {preview?.text && (
            <blockquote className="mt-1 whitespace-pre-line border-l-2 border-accent/40 pl-2">
              {preview.text}
            </blockquote>
          )}
        </div>
      )}
      {watch.length > 0 && (
        <div className="space-y-2">
          <p className={meta}>编辑判断 · 仅供改稿参考，不代表平台预测</p>
          {watch.map((key) => {
            const item = review?.watch?.[key]
            return (
              item && (
                <div key={key}>
                  <h4 className="tnum font-medium">
                    {dimensions[key]} · {item.score}/5
                  </h4>
                  {item.reason && <p>{item.reason}</p>}
                  <Quote text={item.quote} label="原句" actions={actions} />
                </div>
              )
            )
          })}
        </div>
      )}
      {checks.length > 0 && (
        <div className="space-y-1">
          <h4 className="font-medium">内容核对</h4>
          {checks.map((key) => (
            <Quote key={key} label={quotes[key]} text={review?.[key]} actions={actions} />
          ))}
        </div>
      )}
      {opening?.warnings?.map(
        ({ detail }, i) =>
          detail?.trim() && (
            <p key={i} className="text-xs text-warning">
              开场提示 · {detail}
            </p>
          )
      )}
      {(['hard_issues', 'issues'] as const).map((group) =>
        review?.[group]?.map((issue, i) => {
          const { dimension, problem, quote, fix } = issue
          if (!(problem?.trim() || quote?.trim() || fix?.trim())) return null
          const hard = group === 'hard_issues'
          return (
            <div
              key={group + i}
              className={cn('space-y-1 border-l-2 pl-2', hard ? 'border-warning/50' : 'border-border')}
            >
              <h4 className={cn('font-medium', hard && 'text-warning')}>
                {hard ? '必须解决' : '一般建议'}
                {dimension && ` · ${dimensions[dimension as keyof typeof dimensions] || dimension}`}
              </h4>
              {problem && <p>{problem}</p>}
              <Quote text={quote} label="原句" actions={actions} />
              {fix && <p>建议 · {fix}</p>}
            </div>
          )
        })
      )}
      {review?.edits?.map(({ quote, replacement, reason }, i) => {
        if (!(quote?.trim() || replacement?.trim() || reason?.trim())) return null
        const index = quality?.edit_indices?.[i]
        const change = quote?.trim() && replacement?.trim() && quote !== replacement
        const replace = actions?.onReplace
        return (
          <div key={i} className="space-y-1 border-t border-border pt-3">
            <Quote text={quote} label="原句" actions={actions} />
            {replacement && (
              <p className="whitespace-pre-wrap">
                <span className={meta}>建议改为 · </span>
                {replacement}
              </p>
            )}
            {reason && <p className={meta}>{reason}</p>}
            {actions?.onApply && change && reason?.trim() && (index === 0 || index === 1) && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={actions.busy}
                onClick={() => actions.onApply?.(index)}
              >
                采用这处
              </Button>
            )}
            {actions && !actions.onApply && replace && change && (
              <CheckButton busy={actions.busy} replace run={() => replace(quote, replacement)} />
            )}
          </div>
        )
      })}
    </div>
  )
}

function EarlierReport({ step, number, expanded }: { step: HistoryStep; number: number; expanded: boolean }) {
  const [open, setOpen] = useReadingState('quality-review-' + number, expanded)
  const reduced = useReducedMotion()
  return (
    <div className="border-t border-border pt-1">
      <Button
        type="button"
        variant="ghost"
        size="sm"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="h-auto min-h-11 w-full flex-wrap justify-start whitespace-normal px-1 py-2 text-left md:h-auto md:min-h-8"
      >
        <span>第 {number} 次审稿 · 只读</span>
        <span className={cn(meta, 'tnum')}>{historyTime(step.created_at)}</span>
        <ChevronDown
          aria-hidden
          className={cn('ml-auto h-3.5 w-3.5 motion-safe:transition-transform', open && 'rotate-180')}
        />
      </Button>
      {open && (
        <motion.div
          initial={reduced ? false : { opacity: 0.85 }}
          animate={{ opacity: 1 }}
          transition={softIn}
          className="space-y-2 py-2"
        >
          {step.model_label && <p className={meta}>{step.model_label}</p>}
          {step.review?.executed !== true && (
            <p className={meta}>{step.review?.executed === false ? '未执行评审' : '执行状态未记录'}</p>
          )}
          <Report review={step.review ?? undefined} />
        </motion.div>
      )}
    </div>
  )
}

export function HistoryQuality(props: QualityProps) {
  const { record, discussion, quality, actions, notice } = props
  const review = finalReview(discussion, quality)
  const index = review ? quality?.review_step_index : null
  const step = index != null ? discussion.steps[index] : undefined
  const earlier = discussion.steps.filter((item, i) => item.kind === 'review' && item.review && i !== index)
  const live = isLive(record)
  const editable =
    actions &&
    record.kind === 'generation' &&
    record.current === true &&
    !record.reverted &&
    (record.status === 'succeeded' || record.status === 'needs_review') &&
    review?.executed === true &&
    step?.status === 'completed'
  const allowed =
    editable && actions
      ? {
          ...actions,
          onApply: record.stage === 'done' ? actions.onApply : undefined
        }
      : undefined
  const label = verdict(props)
  const warning = record.notice || discussion.notice
  return (
    <div className="min-w-0 space-y-3 text-sm leading-relaxed text-foreground [overflow-wrap:anywhere]">
      {notice && (
        <p role="alert" className="text-xs text-warning">
          {notice}
        </p>
      )}
      {live ? (
        <p role="status" className={meta}>
          <ThinkingDots /> {label}
          {review && ' · 已保存的中间结果只读'}
        </p>
      ) : !review && earlier.length ? (
        <p className={meta}>末次检查结果未记录，已保存的报告仅供回看。</p>
      ) : !review ? (
        <p className={meta}>本次未记录质量检查</p>
      ) : (
        <p className={meta}>
          {label}
          {step?.model_label && ` · ${step.model_label}`}
        </p>
      )}
      {warning && warning !== notice && <p className="text-xs text-warning">{warning}</p>}
      {actions?.busy && (
        <p role="status" className={meta}>
          <ThinkingDots /> 正在核对当前稿
        </p>
      )}
      <Report review={review} quality={quality} actions={allowed} />
      {earlier.map((item, i) => (
        <EarlierReport key={i} step={item} number={i + 1} expanded={!quality && earlier.length === 1} />
      ))}
    </div>
  )
}
