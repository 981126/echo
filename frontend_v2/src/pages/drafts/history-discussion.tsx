import type { ReactNode } from 'react'
import { motion, useReducedMotion } from 'framer-motion'
import { Check, ChevronDown, CircleAlert, CornerDownRight, Minus } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ThinkingDots } from '@/components/ui/thinking-dots'
import { softIn } from '@/lib/motion'
import { cn } from '@/lib/utils'
import {
  historyTime,
  stageLabels,
  type DiscussionData,
  type HistoryRecord,
  type HistoryStep,
  type RevisionData
} from './history'
import { useReadingState } from './history-reading'
import type { ScriptDuration } from '../prompter/prompter-text'
import type { GenerationReview } from './generation-run-panels'

const stepStates = {
  completed: '已完成',
  running: '进行中',
  failed: '失败',
  interrupted: '中断',
  reused: '沿用',
  unknown: '状态未记录'
}
const reviewDimensions: Record<string, string> = {
  first5: '五秒留人',
  hold: '中段推进',
  follow: '关注理由',
  response: '讨论或共鸣'
}
const revisionStates = {
  running: '正在补写',
  accepted: '补写稿已选为送审稿',
  too_short: '补写后仍不足，待补充，未审稿',
  needs_input: '待补充，未审稿',
  failed: '补写失败，未审稿',
  interrupted: '补写中断，未审稿'
}

function Duration({ value }: { value?: ScriptDuration | null }) {
  return (
    value &&
    value.chars != null &&
    value.seconds != null && (
      <p className="tnum text-xs text-muted-foreground">
        {value.chars} 字 · 预计 {value.seconds} 秒
        {value.met ? ' · 已达标' : value.missing_chars != null && ` · 还差 ${value.missing_chars} 字`}
      </p>
    )
  )
}

function StepText({ text, stateKey }: { text: string; stateKey: string }) {
  const [expanded, setExpanded] = useReadingState('process-text-' + stateKey, false)
  const reduced = useReducedMotion()
  const long = text.length > 260 || text.split('\n').length > 8
  return (
    <div>
      <motion.p
        initial={false}
        animate={{ height: expanded || !long ? 'auto' : '10.5rem' }}
        transition={reduced ? { duration: 0 } : softIn}
        className="overflow-hidden whitespace-pre-wrap text-sm leading-6"
      >
        {text}
      </motion.p>
      {long && (
        <Button type="button" variant="ghost" size="sm" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          {expanded ? '收起正文' : '展开正文'}{' '}
          <ChevronDown className={cn('h-3 w-3 motion-safe:transition-transform', expanded && 'rotate-180')} />
        </Button>
      )}
    </div>
  )
}

function Review({ review }: { review: GenerationReview }) {
  if (review.executed === false) return <p>未审稿</p>
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-x-3">
        {review.logic_passed != null && <b>逻辑与事实{review.logic_passed ? '通过' : '未通过'}</b>}
        {review.attraction_score != null && <span>吸引力 {review.attraction_score}/5</span>}
        {review.author_score != null && <span>作者感 {review.author_score}/5</span>}
      </div>
      {(
        [
          ['开场承诺', review.promise_quote],
          ['后文兑现', review.payoff_quote],
          ['切入点', review.angle_quote],
          ['待验证改动', review.experiment_quote],
          ['回应原句', review.answer_quote]
        ] as const
      ).map(
        ([label, quote]) =>
          quote && (
            <p key={label}>
              {label} · 「{quote}」
            </p>
          )
      )}
      {Object.entries(review.watch ?? {}).map(([key, item]) => (
        <div key={key}>
          <b>
            {reviewDimensions[key] || key}
            {item.score != null && ` · ${item.score}/5`}
          </b>
          {item.quote && <p>「{item.quote}」</p>}
          {item.reason && <p>{item.reason}</p>}
        </div>
      ))}
      {[...(review.hard_issues ?? []), ...(review.issues ?? [])].map((issue, i) => (
        <div key={i} className="space-y-1 border-l-2 border-warning/50 pl-2">
          {'dimension' in issue && typeof issue.dimension === 'string' && (
            <b>{reviewDimensions[issue.dimension] || issue.dimension}</b>
          )}
          {issue.quote && <p>「{issue.quote}」</p>}
          {issue.problem && <p>{issue.problem}</p>}
          {issue.fix && <p>建议 · {issue.fix}</p>}
        </div>
      ))}
      {review.edits?.map((edit, i) => (
        <div key={i} className="space-y-1 border-l-2 border-accent/50 pl-2">
          {edit.quote && <p>「{edit.quote}」</p>}
          {edit.replacement && <p>建议改为「{edit.replacement}」</p>}
          {edit.reason && <p>{edit.reason}</p>}
        </div>
      ))}
    </div>
  )
}

export function Revision({ data }: { data: RevisionData }) {
  return (
    <div className="space-y-3 border-l-2 border-border pl-3">
      {data.state && (
        <p>
          {data.state === 'running' && <ThinkingDots />} {revisionStates[data.state]}
        </p>
      )}
      {data.notice && <p>{data.notice}</p>}
      {data.original_script && (
        <div className="space-y-1">
          <b>补写前的初稿</b>
          <Duration value={data.original_duration} />
          <StepText stateKey="original" text={data.original_script} />
        </div>
      )}
      {data.expanded_script && (
        <div className="space-y-1">
          <b>补写稿</b>
          <Duration value={data.expanded_duration} />
          <StepText stateKey="expanded" text={data.expanded_script} />
        </div>
      )}
    </div>
  )
}

function outcome(step: HistoryStep, duration?: ScriptDuration | null, lastReview?: HistoryRecord): string {
  if (step.kind === 'writing' && duration?.chars != null && duration.seconds != null) {
    return duration.chars + ' 字 · 预计 ' + duration.seconds + ' 秒'
  }
  if (step.kind === 'review') {
    const review = step.review
    if (review?.executed === false) return '未审稿'
    if (step.status !== 'completed') return ''
    if (
      review?.executed &&
      review.logic_passed !== false &&
      lastReview?.status === 'succeeded' &&
      lastReview.quality_passed
    ) {
      return '质量通过'
    }
    if (review?.executed && lastReview?.status === 'needs_review') return '待修改'
    if (review?.logic_passed != null) return review.logic_passed ? '逻辑与事实通过' : '逻辑与事实未通过'
    return '未记录审稿结论'
  }
  const first = step.text?.trim().split('\n', 1)[0] || ''
  return first.replace(/^(.{30}).+$/u, '$1…')
}

function ProcessStep({
  step,
  stateKey,
  duration,
  lastReview,
  revision
}: {
  step: HistoryStep
  stateKey: string
  duration?: ScriptDuration | null
  lastReview?: HistoryRecord
  revision?: ReactNode
}) {
  const [open, setOpen] = useReadingState('process-step-' + stateKey, false)
  const reduced = useReducedMotion()
  const stage = stageLabels[step.kind] || step.actor || '记录'
  const running = step.status === 'running'
  const warning = step.status === 'failed' || step.status === 'interrupted'
  const Icon = warning
    ? CircleAlert
    : step.status === 'reused'
      ? CornerDownRight
      : step.status === 'completed'
        ? Check
        : Minus
  const speaks = ['writing', 'expand', 'review', 'draft', 'critique', 'revise'].includes(step.kind)
  const model =
    step.status !== 'reused' && step.review?.executed !== false
      ? step.model_label || (speaks && !running ? '历史未记录模型' : '')
      : ''
  const summary = outcome(step, duration, lastReview)
  const actor = step.actor && step.actor !== stage ? step.actor : null
  return (
    <li className="relative before:absolute before:inset-y-0 before:left-2.5 before:border-l before:border-border first:before:top-5 last:before:bottom-auto last:before:h-5 only:before:hidden">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="group relative flex min-h-11 w-full items-start gap-2 rounded-md py-2.5 text-left outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <span
          className={cn(
            'mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-border bg-card',
            warning ? 'text-warning' : 'text-muted-foreground'
          )}
        >
          {running ? <ThinkingDots className="scale-75 text-accent" /> : <Icon aria-hidden className="h-3 w-3" />}
        </span>
        <span className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2 gap-y-0.5">
          <span className="font-medium group-hover:text-accent">
            {step.round != null && step.round > 0 && <>第 {step.round} 轮 · </>}
            {stage}
          </span>
          {summary && <span className="tnum min-w-0 text-muted-foreground">{summary}</span>}
          <span className="ml-auto flex min-w-0 flex-wrap items-baseline gap-x-2 text-xs text-muted-foreground">
            {actor && !['系统', '写稿方', '审稿方'].includes(actor) && <span>{actor}</span>}
            {model && <span>{model}</span>}
            <span className={cn(warning && 'text-warning', running && 'text-accent')}>{stepStates[step.status]}</span>
          </span>
        </span>
        <ChevronDown
          aria-hidden
          className={cn(
            'mt-1 h-4 w-4 shrink-0 text-muted-foreground motion-safe:transition-transform',
            open && 'rotate-180'
          )}
        />
      </button>
      {open && (
        <motion.div
          initial={reduced ? false : { opacity: 0.85 }}
          animate={{ opacity: 1 }}
          transition={softIn}
          className="space-y-2 pb-3 pl-7"
        >
          <p className="text-xs text-muted-foreground">
            {actor && <>{actor} · </>}
            <time>{historyTime(step.created_at)}</time>
          </p>
          {step.text && step.text !== summary && <StepText stateKey={stateKey} text={step.text} />}
          {step.kind === 'writing' && duration && <Duration value={duration} />}
          {step.kind === 'writing' && !step.text && revision && <p>可在补写记录中查看初稿。</p>}
          {step.review && step.review.executed !== false && <Review review={step.review} />}
          {step.kind === 'expand' && revision}
        </motion.div>
      )}
    </li>
  )
}

export function HistoryDiscussion({
  data,
  record,
  revision
}: {
  data: DiscussionData
  record?: HistoryRecord
  revision?: ReactNode
}) {
  const { configured, steps } = data
  const hasExpansion = steps.some((step) => step.kind === 'expand')
  const lastReview = steps.map((step) => step.kind).lastIndexOf('review')
  return (
    <div className="space-y-2 text-sm leading-relaxed [overflow-wrap:anywhere]">
      {(configured?.gen || configured?.critic) && (
        <p className="text-xs text-muted-foreground">
          当时配置 · 生成方 {configured.gen || '未记录'} · 评审方 {configured.critic || '未记录'}
        </p>
      )}
      {data.rounds_done != null && (
        <p className="tnum text-xs text-muted-foreground">
          已完成 {data.rounds_done}
          {data.rounds != null && <>/{data.rounds}</>} 轮讨论
        </p>
      )}
      {data.degraded && <Badge variant="warning">曾切换到备用模型</Badge>}
      {data.notice && <p className="text-xs text-muted-foreground">{data.notice}</p>}
      {!steps.length && !data.notice && <p className="text-muted-foreground">本次暂无讨论记录</p>}
      {steps.length > 0 && (
        <ol aria-label="创作步骤">
          {steps.map((step, i) => {
            const key = step.kind + '-' + i
            return (
              <ProcessStep
                key={key}
                stateKey={key}
                step={step}
                lastReview={i === lastReview ? record : undefined}
                duration={hasExpansion || revision || record?.has_revision ? undefined : data.duration}
                revision={revision}
              />
            )
          })}
        </ol>
      )}
      {!hasExpansion && revision}
    </div>
  )
}
