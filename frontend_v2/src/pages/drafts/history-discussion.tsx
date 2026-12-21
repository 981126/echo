import { useState, type ReactNode } from 'react'
import { motion, useReducedMotion } from 'framer-motion'
import { ChevronDown } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ThinkingDots } from '@/components/ui/thinking-dots'
import { softIn } from '@/lib/motion'
import { cn } from '@/lib/utils'
import { historyTime, stageLabels, type DiscussionData, type RevisionData } from './history'
import type { ScriptDuration } from '../prompter/prompter-text'
import type { GenerationReview } from './generation-run-panels'

const stepStates = {
  completed: '已完成',
  running: '进行中',
  failed: '失败',
  interrupted: '中断',
  reused: '沿用上次',
  unknown: ''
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

function StepText({ text }: { text: string }) {
  const [expanded, setExpanded] = useState(false)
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
        <Button variant="ghost" size="sm" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          {expanded ? '收起正文' : '展开正文'}{' '}
          <ChevronDown className={cn('h-3 w-3 transition-transform', expanded && 'rotate-180')} />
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
    <div className="space-y-3 rounded-md border border-border bg-card p-3">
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
          <StepText text={data.original_script} />
        </div>
      )}
      {data.expanded_script && (
        <div className="space-y-1">
          <b>补写稿</b>
          <Duration value={data.expanded_duration} />
          <StepText text={data.expanded_script} />
        </div>
      )}
    </div>
  )
}

export function HistoryDiscussion({ data, revision }: { data: DiscussionData; revision?: ReactNode }) {
  const { configured, steps } = data
  return (
    <div className="space-y-3 text-xs leading-relaxed [overflow-wrap:anywhere]">
      {(configured?.gen || configured?.critic) && (
        <p className="text-muted-foreground">
          当时配置 · 生成方 {configured.gen || '未记录'} · 评审方 {configured.critic || '未记录'}
        </p>
      )}
      {data.rounds_done != null && (
        <p>
          已完成 {data.rounds_done}
          {data.rounds != null && `/${data.rounds}`} 轮讨论
        </p>
      )}
      {data.degraded && <Badge variant="warning">曾切换到备用模型</Badge>}
      {data.notice && <p>{data.notice}</p>}
      {!steps.length && !data.notice && <p className="text-muted-foreground">本次暂无讨论记录</p>}
      {steps.map((step, i) => {
        const speaks =
          ['writing', 'expand', 'review', 'draft', 'critique', 'revise'].includes(step.kind) &&
          step.status !== 'reused' &&
          step.review?.executed !== false
        const stage =
          step.kind === 'writing' && step.status === 'reused'
            ? '沿用已保存正文'
            : stageLabels[step.kind] || step.actor || '记录'
        return (
          <motion.article
            key={i}
            initial={{ opacity: 0.85 }}
            animate={{ opacity: 1 }}
            transition={softIn}
            className="space-y-2 rounded-lg border border-border p-3"
          >
            <div className="flex flex-wrap items-center gap-2">
              <b>
                {step.round != null && step.round > 0 && `第 ${step.round} 轮 · `}
                {stage}
              </b>
              {step.actor && step.actor !== stage && <span>{step.actor}</span>}
              {step.model_label ? (
                <Badge variant="secondary">{step.model_label}</Badge>
              ) : (
                speaks && step.status !== 'running' && <span className="text-muted-foreground">历史未记录模型</span>
              )}
              {step.status === 'running' && <ThinkingDots />}
              <span className="ml-auto text-muted-foreground">{stepStates[step.status]}</span>
              {step.created_at && <time className="text-muted-foreground">{historyTime(step.created_at)}</time>}
            </div>
            {step.kind === 'writing' && !step.text && revision && <span>可在补写记录中查看初稿。</span>}
            {step.text && <StepText text={step.text} />}
            {step.review && <Review review={step.review} />}
            {step.kind === 'expand' && revision}
          </motion.article>
        )
      })}
      {!steps.some((s) => s.kind === 'expand') && revision}
      <Duration value={data.duration} />
    </div>
  )
}
