import { useState } from 'react'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'
import { CircleAlert, ExternalLink, FileText, Lightbulb, LoaderCircle, ShieldCheck } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { softIn } from '@/lib/motion'
import { safeSourceUrl } from './history'
import { TopicEvidence, type TopicEvidenceData } from '../topic-evidence'
import { Textarea } from '@/components/ui/textarea'
import { spokenLengthLabel, type ScriptDuration } from '../prompter/prompter-text'

export type ReworkOptions = { supplement: string } | { retry: true } | { review_only: true }
export type ReviewEdit = { edit_index: number } | { undo_version_id: number }
export type ScriptCandidate = { title: string; cover_text: string; script: string }

type Origin = {
  kind: 'review' | 'topic'
  angle: string
  experiment?: string
  evidence: TopicEvidenceData & {
    title?: string
    reason?: string
    observation?: string
    quote?: string
    start_ms?: number | null
    end_ms?: number | null
    target_metric?: string
    limitations?: string[]
  }
}

export interface GenerationAngle {
  angle_id: string
  title: string
  audience?: string
  promise?: string
  hook?: string
  reasoning?: string[]
  total_score?: number
  reject_reasons?: string[]
}

export interface GenerationAsset {
  id: number
  kind: string
  content: string
  evidence_refs?: { video_id?: number; quote?: string }[]
  score?: number
}

const REFERENCE_LABELS = {
  finish_5s_rate: '5 秒完播率',
  finish_rate: '完整播放率',
  follower_per_1k: '每千次播放新增关注',
  comments_per_1k: '每千次播放评论'
}

const WATCH_LABELS = { first5: '五秒留人', hold: '中段推进', follow: '关注理由', response: '讨论或共鸣' }
const PITCH_LABELS = { model: '本次构思', selected: '已选角度', origin: '指定讲法', fallback: '按题直写' }
const PITCH_FIELDS = { audience: '观众的困惑', stance: '这次的判断', opening: '开头', development: '中段新信息', payoff: '后文兑现' }

export interface GenerationReview {
  executed?: boolean
  logic_passed?: boolean
  promise_quote?: string
  payoff_quote?: string
  angle_quote?: string
  experiment_quote?: string
  answer_quote?: string
  edits?: { quote: string; replacement: string; reason: string }[]
  attraction_score?: number
  author_score?: number
  watch?: Partial<Record<keyof typeof WATCH_LABELS, { score: number; quote: string; reason: string }>>
  hard_issues?: { quote?: string; problem?: string; fix?: string }[]
  issues?: { dimension?: string; quote?: string; problem?: string; fix?: string }[]
}

export interface GenerationRun {
  duration_required?: boolean
  duration?: ScriptDuration | null
  expand_state?: 'running' | 'accepted' | 'too_short' | 'needs_input' | 'failed' | 'interrupted' | null
  run_id: number
  draft_id: number
  status: 'queued' | 'running' | 'needs_input' | 'needs_review' | 'succeeded' | 'failed' | 'legacy' | string
  stage: string
  stage_label?: string
  models?: Partial<Record<'pitch' | 'writing' | 'review', { model?: string }>>
  topic: string
  origin?: Origin
  current?: boolean
  can_review?: boolean
  base_hash?: string
  base_version?: number
  undo_version_id?: number | null
  can_apply_edit?: boolean
  candidate?: ScriptCandidate
  attempts?: { composition_version?: string; stages?: { opening_check?: {
    warnings?: { detail: string }[]
    preview?: { text: string; characters: number; sample_count: number }
  } } }
  selected_angle?: GenerationAngle
  angles?: GenerationAngle[]
  blueprint?: {
    goal?: unknown
    audience?: unknown
    core_promise?: unknown
    hook?: { text?: string; payoff?: string; alternatives?: string[] }
    reasoning_steps?: { claim?: string; inference?: string; limitations?: string }[]
    actions?: { precondition?: string; action?: string; expected_result?: string }[]
    ending?: string
  }
  evidence?: {
    pitch?: { text?: string; question?: string; source?: keyof typeof PITCH_LABELS } & Partial<Record<keyof typeof PITCH_FIELDS, string>>
    voice?: { mode: string; dimensions: { label: string; source_id: string; quote: string; purpose: string }[] }
    references?: {
      video_id: number; post_id: number; title: string; quote: string; focus: keyof typeof REFERENCE_LABELS
      value: number; percentile: number; comparison_count: number; snapshot_date: string
    }[]
    author_assets?: GenerationAsset[]
    samples?: { video_id: number; title: string; quote: string; reason: string; scene: string; start_char: number }[]
    limitations?: string[]
    edit_pair?: { before: string; after: string } | null
    online_sources?: { id: string; title?: string; url?: string; site?: string; summary?: string }[]
    questions?: string[]
  }
  review?: GenerationReview
  quality_passed: boolean
  legacy_unverified?: boolean
  error?: string
}

const KIND_LABELS: Record<string, string> = {
  fact: '事实',
  viewpoint: '观点',
  experience: '经历',
  structure: '结构',
  expression: '表达'
}

function formatValue(value: unknown): string {
  if (value == null || value === '') return '-'
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) return value.map(formatValue).join('；')
  if (typeof value === 'object') return Object.entries(value as Record<string, unknown>).map(([key, item]) => `${key}：${formatValue(item)}`).join('；')
  return String(value)
}

function Section({ title, icon, children }: { title: string; icon: React.ReactNode; children: React.ReactNode }) {
  const [open, setOpen] = useState(false)
  const reduced = useReducedMotion()
  return (
    <details open={open} onToggle={(event) => setOpen(event.currentTarget.open)} className="group rounded-lg border border-border bg-muted/20 px-3 py-2.5">
      <summary className="flex cursor-pointer list-none items-center gap-2 text-xs font-medium">
        {icon}
        {title}
        <span className="ml-auto text-muted-foreground transition-transform group-open:rotate-90">›</span>
      </summary>
      <AnimatePresence>
        <motion.div key={String(open)} initial={{ opacity: 0.85, y: reduced ? 0 : 4 }} animate={{ opacity: 1, y: 0 }} transition={softIn} className="mt-3 space-y-3 text-xs leading-relaxed">
          {children}
        </motion.div>
      </AnimatePresence>
    </details>
  )
}

export function GenerationRunPanels({ run, onAngle, reworking, onRequest, onApply, onReviewEdit, editing, unsaved, onLocate, script, changed }: {
  run: GenerationRun
  onAngle: (angleId: string) => void
  reworking: boolean
  onRequest?: (options?: ReworkOptions) => void
  onApply?: (candidate: Partial<ScriptCandidate>) => void
  onReviewEdit?: (action: ReviewEdit) => void
  editing?: boolean
  unsaved?: boolean
  onLocate?: (quote: string) => void
  script?: string
  changed?: boolean
}) {
  const [supplement, setSupplement] = useState('')
  const [adding, setAdding] = useState(false)
  const origin = run.origin
  const current = !changed && run.current !== false
  const running = run.status === 'running' || run.status === 'queued'
  const busy = reworking || running || editing
  const revised = run.attempts?.composition_version === 'R-284'
  const awaitingReview = revised && !!run.undo_version_id
  const versioned = revised && onReviewEdit && run.base_hash && run.base_version != null && !changed && !unsaved
  const undoId = versioned && run.undo_version_id
  const canApply = versioned && !undoId && run.current && run.can_apply_edit
  const reviewFailed = run.status === 'failed' && run.stage === 'review'
  const pitch = run.evidence?.pitch
  const voice = run.evidence?.voice
  const dimensions = voice?.dimensions?.filter(d => d.label && d.source_id && d.quote?.trim()) ?? []
  const pitchFields = (Object.keys(PITCH_FIELDS) as (keyof typeof PITCH_FIELDS)[]).filter(key => pitch?.[key]?.trim())
  const { warnings = [], preview } = run.attempts?.stages?.opening_check ?? {}
  const openings = run.blueprint?.hook?.alternatives
  const selected = run.selected_angle?.angle_id
  const alternatives = (run.angles || []).filter((angle) =>
    angle.angle_id && angle.angle_id !== selected && !angle.reject_reasons?.length && (angle.total_score ?? 0) >= 65
  )
  const review = run.review || { executed: false }
  const watch = review.watch
  return (
    <div className="space-y-2" data-testid="generation-run-panels">
      {run.legacy_unverified && (
        <div className="rounded-md bg-muted px-3 py-2 text-xs text-muted-foreground">旧版留痕，未按新质量门禁验证；旧的质量结果不会作为新稿推荐依据。</div>
      )}
      {run.status === 'needs_input' && (
        <div className="rounded-md border border-amber-300/40 bg-amber-50/60 px-3 py-2 text-xs text-amber-800 dark:bg-amber-950/20 dark:text-amber-300">
          <b>{run.duration_required ? '待补充' : '待补信息'} · </b>{run.error || '现有信息不足以形成可靠角度'}
          {!!run.evidence?.questions?.length && <ul className="mt-1 list-inside list-disc">{run.evidence.questions.filter(q => !run.error?.includes(q)).map((question) => <li key={question}>{question}</li>)}</ul>}
        </div>
      )}
      {run.status === 'needs_review' && (
        <div className="rounded-md border border-amber-300/40 bg-amber-50/60 px-3 py-2 text-xs text-amber-800 dark:bg-amber-950/20 dark:text-amber-300">
          <b>待作者修改：</b>{run.error || '仍有未解决的质量问题'}，这篇不会标为质量通过。
        </div>
      )}
      {run.status === 'failed' && <div className="rounded-md bg-destructive/10 px-3 py-2 text-xs text-destructive">
        {reviewFailed ? '审稿中断，重试只会补审。' : run.stage === 'expand' ? '' : `${run.stage_label || '生成'}失败。`}{run.error || '模型或阶段执行失败'}
      </div>}
      {onRequest && (
        <div className="flex flex-wrap gap-2">
          {run.status === 'failed' && run.stage !== 'expand' && <Button size="sm" variant="outline" disabled={busy} onClick={() => onRequest({ retry: true })}>{reviewFailed ? '重试审稿' : '重试'}</Button>}
          {run.topic && !running && !awaitingReview && <Button size="sm" variant="outline" disabled={busy} onClick={() => onRequest()}>重新生成</Button>}
          {run.can_review && <Button size="sm" variant="outline" disabled={busy || !script?.trim()} onClick={() => onRequest({ review_only: true })}>{revised ? '仅复核' : '复核当前稿'}</Button>}
          {!!undoId && <Button size="sm" variant="outline" disabled={busy} onClick={() => onReviewEdit?.({ undo_version_id: undoId })}>撤销</Button>}
          {editing && <span role="status" className="flex items-center gap-1 text-xs text-muted-foreground"><LoaderCircle className="h-3.5 w-3.5 animate-spin" />正在保存修订</span>}
          {!awaitingReview && run.status === 'succeeded' && <Button size="sm" variant="outline" disabled={busy} aria-expanded={adding} onClick={() => setAdding(!adding)}>{adding ? '收起补充' : '补充'}</Button>}
          {!awaitingReview && (adding || run.status === 'needs_input' || run.status === 'needs_review' || (run.status === 'failed' && run.stage === 'expand')) && <motion.div className="w-full space-y-2" initial={{ opacity: 0.85 }} animate={{ opacity: 1 }} transition={softIn}>
            <Textarea aria-label="补充信息" rows={2} maxLength={4000} placeholder="补充你亲历的细节、限制或希望回答的问题" value={supplement} onChange={e => setSupplement(e.target.value)} />
            <Button size="sm" disabled={busy || !supplement.trim()} onClick={() => onRequest({ supplement: supplement.trim() })}>补充并重试</Button>
          </motion.div>}
        </div>
      )}
      {!awaitingReview && run.candidate?.script?.trim() && <Section title="预览候选稿" icon={<FileText className="h-3.5 w-3.5" />}>
        {run.duration && <p>候选稿 {run.duration.chars} 字 · 预计 {spokenLengthLabel(run.duration.chars)}{!run.duration.met && ` · 还差 ${run.duration.missing_chars} 字`}</p>}
        {run.candidate.title?.trim() && <b>{run.candidate.title}</b>}
        {run.candidate.cover_text?.trim() && <p>{run.candidate.cover_text}</p>}
        <p className="whitespace-pre-wrap">{run.candidate.script}</p>
        <Button size="sm" variant="outline" disabled={busy} onClick={() => {
          const candidate = run.candidate
          if (candidate) onApply?.({
            ...(candidate.title?.trim() && { title: candidate.title }),
            ...(candidate.cover_text?.trim() && { cover_text: candidate.cover_text }),
            script: candidate.script
          })
        }}>将候选稿放入编辑器</Button>
      </Section>}
      {((!revised && pitch?.text?.trim()) || run.selected_angle?.promise || !!openings?.length || !!alternatives.length) && <Section title="创作思路" icon={<Lightbulb className="h-3.5 w-3.5 text-accent" />}>
        {!revised && pitch?.text?.trim() && <div><b>{pitch.source && PITCH_LABELS[pitch.source]}</b><p className="whitespace-pre-line">{pitch.text}</p></div>}
        {!revised && pitch?.question && <div><b>观众可能会问</b><p>{pitch.question}</p></div>}
        {run.selected_angle?.promise && (
          <>
            <div><span className="text-muted-foreground">核心承诺：</span>{formatValue(run.selected_angle.promise)}</div>
            {run.selected_angle.title && <div><span className="text-muted-foreground">推荐角度：</span>{run.selected_angle.title}{run.selected_angle.total_score != null && `（${run.selected_angle.total_score} 分）`}</div>}
            {run.blueprint?.goal && <div><span className="text-muted-foreground">真实目标：</span>{formatValue(run.blueprint.goal)}</div>}
            {run.blueprint?.audience && <div><span className="text-muted-foreground">适用对象：</span>{formatValue(run.blueprint.audience)}</div>}
            {!!run.blueprint?.reasoning_steps?.length && (
              <ol className="list-inside list-decimal space-y-1">
                {run.blueprint.reasoning_steps.map((step, index) => <li key={index}><b>{formatValue(step.claim)}</b>：{formatValue(step.inference)}{step.limitations ? `（边界：${formatValue(step.limitations)}）` : ''}</li>)}
              </ol>
            )}
            {!!run.blueprint?.actions?.length && (
              <ul className="space-y-1">{run.blueprint.actions.map((action, index) => <li key={index}>当 {formatValue(action.precondition)} 时，{formatValue(action.action)}；预期：{formatValue(action.expected_result)}</li>)}</ul>
            )}
          </>
        )}
        {!!openings?.length && <div className="space-y-1">
          <span className="text-muted-foreground">未选开场 · 仅供参考</span>
          {openings.map((line, i) => <p key={i}>{line}</p>)}
        </div>}
        {!awaitingReview && !!alternatives.length && (
          <div className="space-y-2 border-t border-border/60 pt-2">
            <span className="text-muted-foreground">备选角度（切换前会保存当前版本）</span>
            {alternatives.map((angle) => (
              <div key={angle.angle_id} className="flex items-start gap-2 rounded-md border border-border/70 p-2">
                <div className="min-w-0 flex-1"><b>{formatValue(angle.title)}</b><p className="text-muted-foreground">{formatValue(angle.promise)}</p></div>
                <Button variant="outline" size="sm" disabled={busy} onClick={() => onAngle(angle.angle_id)}>用此角度重新生成</Button>
              </div>
            ))}
          </div>
        )}
      </Section>}
      <Section title={revised ? '创作依据' : '素材依据'} icon={<FileText className="h-3.5 w-3.5 text-accent" />}>
        {revised && (pitch?.text || pitchFields.length > 0 || pitch?.question) && <div className="space-y-1">
          <b>{pitch?.source ? PITCH_LABELS[pitch.source] : '选中的讲法'}{voice?.mode && ` · ${voice.mode}`}</b>
          {pitch?.text && <p className="whitespace-pre-line">{pitch.text}</p>}
          {pitchFields.map(key => <p key={key}><span className="text-muted-foreground">{PITCH_FIELDS[key]} · </span>{pitch?.[key]}</p>)}
          {pitch?.question && <p>观众可能会问 · {pitch.question}</p>}
          {pitch?.source === 'model' && <p className="text-muted-foreground">以上是本次构思与推测，不能当作本人经历或观众原话。</p>}
        </div>}
        {revised && dimensions.map((d, i) => (
          <div key={i} className="space-y-1">
            <b>{d.label}</b>
            <span className="ml-2 text-muted-foreground">{d.source_id.replace(/^video:/, '作品 #').replace(/^asset:/, '素材 #')}</span>
            <blockquote className="whitespace-pre-line border-l-2 border-accent/40 pl-2">{d.quote}</blockquote>
            {d.purpose && <p className="text-muted-foreground">{d.purpose}</p>}
          </div>
        ))}
        {revised && !running && !dimensions.length && !run.evidence?.samples?.length && !run.evidence?.references?.length && !run.evidence?.author_assets?.length &&
          !run.evidence?.limitations?.some(text => text.includes('缺少本人依据')) && <p className="text-warning">缺少本人依据</p>}
        {origin && <div className="space-y-2 border-b border-border/60 pb-2">
          <b>{origin.kind === 'topic' ? '来自选题' : '来自复盘'} · {origin.evidence.title}</b>
          <p>选定讲法 · {origin.angle}</p>
          {origin.kind === 'topic' ? <>
            <p>{origin.evidence.reason}</p>
            <TopicEvidence evidence={origin.evidence} />
          </> : <>
            <p>{origin.evidence.observation}</p>
            {origin.evidence.quote && <blockquote className="border-l-2 border-accent/40 pl-2">
              {origin.evidence.start_ms != null && origin.evidence.end_ms != null && <span>第 {origin.evidence.start_ms / 1000}–{origin.evidence.end_ms / 1000} 秒 · </span>}
              {origin.evidence.quote}
            </blockquote>}
            {origin.experiment && <p>待验证改动 · {origin.experiment}</p>}
            {origin.evidence.target_metric && <p>观察指标 · {origin.evidence.target_metric}</p>}
            {origin.evidence.limitations?.map(text => <p key={text} className="text-muted-foreground">{text}</p>)}
          </>}
        </div>}
        {run.evidence?.limitations?.map(text => <p key={text} className="text-muted-foreground">{text}</p>)}
        {!!run.evidence?.references?.length && <div className="space-y-2">
          <b>历史作品参考</b>
          <p className="text-muted-foreground">数据反映整条作品的表现，不能归因于单句。评论多也可能是批评。</p>
          {run.evidence.references.map(ref => (
            <div key={ref.post_id}>
              <a href={`#/videos?edit=${ref.video_id}`} className="text-accent hover:underline">{ref.title || `原视频 #${ref.video_id}`}</a>
              {' · '}
              <a href={`#/video-review?post=${ref.post_id}`} className="text-accent hover:underline">
                {REFERENCE_LABELS[ref.focus]} {ref.focus.endsWith('_rate') ? Number((ref.value * 100).toFixed(1)) + '%' : Number(ref.value.toFixed(2))}
              </a>
              <p className="text-muted-foreground">同账号可比作品 {ref.comparison_count} 条 · 第 {ref.percentile} 百分位 · {ref.snapshot_date}</p>
              <blockquote className="mt-1 whitespace-pre-line border-l-2 border-accent/40 pl-2">{ref.quote}</blockquote>
            </div>
          ))}
        </div>}
        {!!run.evidence?.samples?.length && <b>本人连续口播 · 仅参考表达和节奏</b>}
        {run.evidence?.samples?.map(sample => <div key={sample.video_id}>
          <a href={`#/videos?edit=${sample.video_id}`} className="text-accent hover:underline">{sample.title || `原视频 #${sample.video_id}`}</a>
          <span className="text-muted-foreground"> · {sample.scene} · {sample.reason} · 第 {sample.start_char + 1} 字起</span>
          <blockquote className="mt-1 whitespace-pre-line border-l-2 border-accent/40 pl-2">{sample.quote}</blockquote>
        </div>)}
        {run.evidence?.edit_pair && <div className="space-y-1">
          <b>你曾经这样修改</b>
          <p className="text-muted-foreground">{run.evidence.edit_pair.before}</p>
          <p>{run.evidence.edit_pair.after}</p>
        </div>}
        {run.evidence?.author_assets?.length ? run.evidence.author_assets.map((asset) => (
          <div key={asset.id} className="rounded-md border border-border/60 p-2">
            <Badge variant="secondary">{KIND_LABELS[asset.kind] || asset.kind}</Badge>
            <p className="mt-1">{formatValue(asset.content)}</p>
            {(asset.evidence_refs || []).map((ref, index) => (
              <blockquote key={index} className="mt-1 border-l-2 border-accent/40 pl-2 text-muted-foreground">
                “{ref.quote}”
                {ref.video_id && <a className="ml-1 inline-flex items-center text-accent" href={`#/videos?edit=${ref.video_id}`}>原 ASR #{ref.video_id}</a>}
              </blockquote>
            ))}
          </div>
        )) : !revised && <p className="text-muted-foreground">本次没有使用作者资产；不会把外部素材冒充作者经历。</p>}
        {!!run.evidence?.online_sources?.length && (
          <div className="space-y-1 border-t border-border/60 pt-2">
            <span className="text-muted-foreground">外部来源</span>
            {run.evidence.online_sources.map((source) => {
              const href = safeSourceUrl(source.url)
              return href ? (
                <a key={source.id} href={href} target="_blank" rel="noopener noreferrer" className="flex items-center gap-1 text-accent hover:underline">
                  <ExternalLink className="h-3 w-3" />{source.title || source.site || href}
                </a>
              ) : <p key={source.id}>{source.title || source.site}（未记录可打开的原文链接）</p>
            })}
          </div>
        )}
      </Section>
      <Section title="质量检查" icon={<ShieldCheck className="h-3.5 w-3.5 text-accent" />}>
        <div className="flex flex-wrap items-center gap-2">
          {!current && review.executed ? <Badge variant="warning">稿件已变更，以下为上次审稿结果</Badge> : running ? <Badge variant="secondary">进行中</Badge> : run.status === 'succeeded' && review.executed && run.quality_passed ? <Badge variant="success">质量通过</Badge> : <Badge variant="secondary">未通过</Badge>}
          {current && review.executed && review.logic_passed != null && <Badge variant={review.logic_passed ? 'success' : 'destructive'}>逻辑与事实{review.logic_passed ? '通过' : '未通过'}</Badge>}
          {!running && !review.executed && <Badge variant="secondary">评审未执行</Badge>}
          {review.executed && review.attraction_score != null && <span>吸引力 {review.attraction_score}/5</span>}
          {review.executed && review.author_score != null && <span>作者感 {review.author_score}/5</span>}
        </div>
        {(run.models?.pitch?.model || run.models?.writing?.model || run.models?.review?.model) && (
          <p className="text-muted-foreground">
            {run.models.pitch?.model && <span>构思 · {run.models.pitch.model} </span>}
            {run.models.writing?.model && <span>写稿 · {run.models.writing.model} </span>}
            {run.models.review?.model && <span>审稿 · {run.models.review.model}</span>}
          </p>
        )}
        {current && preview?.text && <div>
          <p className="text-muted-foreground">前 5 秒估读 · 约 {preview.characters} 字 · {preview.sample_count ? `按 ${preview.sample_count} 条本人口播的语速估算` : '粗估'}</p>
          <blockquote className="mt-1 whitespace-pre-line border-l-2 border-accent/40 pl-2">{preview.text}</blockquote>
        </div>}
        {watch && Object.keys(watch).length > 0 && <div className="space-y-2">
          <p className="text-muted-foreground">编辑判断 · 仅供改稿参考，不代表平台预测</p>
          {(Object.keys(WATCH_LABELS) as (keyof typeof WATCH_LABELS)[]).map(key => {
            const item = watch[key]
            return item && <div key={key}>
              <b>{WATCH_LABELS[key]} · {item.score}/5</b>
              <p>{item.reason}</p>
              {item.quote && <button type="button" disabled={busy || !current || !onLocate || !script?.includes(item.quote)}
                className="text-left underline disabled:opacity-60" onClick={() => onLocate?.(item.quote)}>定位原句 · {item.quote}</button>}
            </div>
          })}
        </div>}
        {review.promise_quote && <p>开头承诺 · {formatValue(review.promise_quote)}</p>}
        {review.payoff_quote && <p>正文兑现 · {formatValue(review.payoff_quote)}</p>}
        {revised && current && review.executed && <>
          {review.angle_quote && script?.includes(review.angle_quote) && <p>指定讲法 · {review.angle_quote}</p>}
          {review.experiment_quote && script?.includes(review.experiment_quote) && <p>复盘实验 · {review.experiment_quote}</p>}
          {review.answer_quote && script?.includes(review.answer_quote) && <p>回应追问 · {review.answer_quote}</p>}
        </>}
        {warnings.map(({ detail }) => <p key={detail} className="text-muted-foreground">提示 · {detail}</p>)}
        {review.edits?.map((edit, i) => (
          <div key={i} className="space-y-1 rounded-md border p-2">
            <p className="text-muted-foreground">{edit.reason}</p>
            <p><del>{edit.quote}</del></p>
            <p>{edit.replacement}</p>
            {canApply && edit.quote?.trim() && edit.replacement?.trim() && script?.includes(edit.quote) && script.indexOf(edit.quote) === script.lastIndexOf(edit.quote) &&
              <Button size="sm" variant="outline" disabled={busy} onClick={() => onReviewEdit?.({ edit_index: i })}>采用这处</Button>}
            {!revised && onApply && <Button size="sm" variant="outline" disabled={busy || !current || script?.split(edit.quote).length !== 2}
              onClick={() => onApply({ script: script?.replace(edit.quote, () => edit.replacement) })}>仅替换这句</Button>}
          </div>
        ))}
        {!!review.hard_issues?.length && <ul className="list-inside list-disc text-destructive">{review.hard_issues.map((issue, index) => <li key={index}>{formatValue(issue.problem)}{issue.quote && <button type="button" disabled={busy} className="ml-1 underline" onClick={() => onLocate?.(issue.quote!)}>定位原句 · {formatValue(issue.quote)}</button>}</li>)}</ul>}
        {!!review.issues?.length && (
          <ul className="space-y-1">{review.issues.map((issue, index) => <li key={index}><b>{formatValue(issue.dimension || '问题')}：</b>{formatValue(issue.problem)}{issue.fix ? `；建议：${formatValue(issue.fix)}` : ''}{issue.quote && <button type="button" disabled={busy} className="ml-1 underline" onClick={() => onLocate?.(issue.quote!)}>定位原句 · {formatValue(issue.quote)}</button>}</li>)}</ul>
        )}
        {!running && !review.executed && <p className="flex items-center gap-1 text-muted-foreground"><CircleAlert className="h-3 w-3" />未执行评审不能显示质量通过。</p>}
      </Section>
    </div>
  )
}
