import type { ScriptDuration } from '../prompter/prompter-text'
import type { BasisData } from './history-basis'
import type { GenerationReview } from './generation-run-panels'

export const actionLabels = {
  generate: '生成',
  rework: '重新生成',
  retry: '重试',
  review: '仅复核',
  rewrite: '洗稿',
  discuss: '原文讨论',
  legacy: '历史讨论',
  orphan: '历史记录，轮次不详',
  snapshot: '历史资料，未记录所属轮次'
}
export const statusLabels = {
  queued: '排队中',
  running: '进行中',
  needs_input: '待补充',
  needs_review: '待修改',
  succeeded: '已完成',
  failed: '失败',
  interrupted: '中断',
  unknown: '状态未记录'
}

export const stageLabels: Record<string, string> = {
  queued: '等待开始',
  assets: '查找材料',
  evidence: '检索资料',
  search: '联网搜索',
  pitch: '构思',
  writing: '写稿',
  expand: '补写',
  review: '独立审稿',
  question: '待回答的问题',
  note: '系统说明',
  draft: '初稿',
  critique: '评审',
  revise: '修订',
  facts: '核实事实',
  opening_check: '检查开场',
  done: '完成'
}
export type HistoryView = 'thinking' | 'revision'
export interface HistoryRecord {
  record_key: string
  action: keyof typeof actionLabels
  kind: 'generation' | 'rewrite' | 'discuss' | 'legacy' | 'orphan' | 'snapshot'
  created_at: string | null
  status: keyof typeof statusLabels
  quality_passed?: boolean
  stage: string | null
  current: boolean | null
  reverted: boolean
  has_revision: boolean
  notice?: string | null
}

export interface HistoryIndex {
  draft_id: number
  active_key: string | null
  items: HistoryRecord[]
}

export interface HistoryStep {
  kind: string
  status: 'completed' | 'running' | 'failed' | 'interrupted' | 'reused' | 'unknown'
  round: number | null
  created_at: string | null
  actor: string | null
  model_label: string | null
  text: string | null
  reused_from: string | null
  review?: GenerationReview | null
}

export interface DiscussionData {
  steps: HistoryStep[]
  rounds: number | null
  rounds_done: number | null
  configured?: { gen?: string | null; critic?: string | null }
  degraded: boolean
  duration?: ScriptDuration | null
  notice?: string
}

export interface QualityData {
  review_step_index: number | null
  opening_check: {
    preview: { text: string; characters: number | null; sample_count: number | null }
    warnings: { detail: string }[]
  } | null
  edit_indices: (0 | 1 | null)[]
}

export function finalReview(discussion: DiscussionData, quality?: QualityData): GenerationReview | undefined {
  const index = quality?.review_step_index
  if (index == null || index < 0 || !Number.isInteger(index)) return
  const { steps } = discussion
  if (steps[index]?.kind !== 'review' || steps.slice(index + 1).some((step) => step.kind === 'review')) return
  return steps[index].review ?? undefined
}

export function hasReviewQuote(review: GenerationReview, text: string, replacement?: string): boolean {
  if (!text.trim()) return false
  if (replacement !== undefined)
    return !!review.edits?.some((edit) => edit.quote === text && edit.replacement === replacement)
  const quotes = [
    review.promise_quote,
    review.payoff_quote,
    review.angle_quote,
    review.experiment_quote,
    review.answer_quote
  ]
  if (quotes.includes(text)) return true
  return [review.hard_issues, review.issues, review.edits, Object.values(review.watch ?? {})].some((items) =>
    items?.some((item) => item?.quote === text)
  )
}

export interface RevisionData {
  state: 'running' | 'accepted' | 'too_short' | 'needs_input' | 'failed' | 'interrupted' | null
  original_script: string | null
  expanded_script: string | null
  original_duration: ScriptDuration | null
  expanded_duration: ScriptDuration | null
  notice?: string
}

export interface SourceQuote {
  field: 'title' | 'cover_text' | 'script'
  text: string
  location: 'unique' | 'changed' | 'multiple' | 'missing' | 'unknown'
}

export interface SourcesData {
  state: 'not_needed' | 'disabled' | 'searching' | 'failed' | 'empty' | 'filtered' | 'ready' | 'unknown'
  mode: 'live' | 'cache' | 'reuse' | 'unknown'
  complete: boolean
  partial: boolean
  reused_from: string | null
  providers: {
    provider: string
    query: string | null
    state: 'disabled' | 'running' | 'ok' | 'empty' | 'failed' | 'timeout' | 'unknown'
    cached: boolean
    raw_count: number | null
    kept_count: number | null
  }[]
  counts: { candidate: number | null; selected: number | null; cited: number | null }
  citation_state: 'pending' | 'confirmed' | 'initial' | 'unknown'
  items: {
    id: string
    title: string
    url: string | null
    site: string
    date: string
    providers: string[]
    selected: boolean | null
    cited: boolean | null
    reason: string
    summary: string
    quotes: SourceQuote[]
  }[]
  notice?: string
}

export type HistoryDetail = {
  draft_id: number
  record: HistoryRecord
} & (
  | {
      view: 'thinking'
      data: { basis: BasisData; sources: SourcesData; discussion: DiscussionData; quality?: QualityData }
    }
  | { view: 'revision'; data: RevisionData }
)

export function safeSourceUrl(input?: string | null): string | null {
  if (!input || !/^https?:\/\/[^/\\\s]/i.test(input) || /[\p{Cc}\\]/u.test(input)) return null
  try {
    const url = new URL(input)
    if (!url.hostname || url.username || url.password || input.split('/')[2].includes('@')) return null
    return url.href
  } catch {
    return null
  }
}

export function historyTime(date?: string | null): string {
  return date ? date.replace('T', ' ').slice(0, 19) : '时间未记录'
}

export function isLive(record?: HistoryRecord): boolean {
  return record?.status === 'running' || record?.status === 'queued'
}

export function recordLabel(record: HistoryRecord, compact = false): string {
  const action = actionLabels[record.action] ?? (record.kind === 'generation' ? '生成' : '历史讨论')
  if (compact) return [historyTime(record.created_at), action].join(' · ')
  const match = record.current === false ? '历史稿' : record.current ? '与保存稿一致' : '稿件未核对'
  return [historyTime(record.created_at), action, statusLabels[record.status] ?? '状态未记录', match].join(' · ')
}
