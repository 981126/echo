export interface VideoItem {
  post_id: number
  title: string
  cover_url?: string | null
  publish_time?: string | null
  video_url?: string | null
  duration_seconds?: number | null
  /** 作品状态（v30：来自平台作品指标，approved/private/rejected/published/unknown） */
  status?: string | null
  status_label?: string | null
  /** v32：最新统计（视频切换下拉展示用） */
  plays?: number | null
  likes?: number | null
  favorites?: number | null
  shares?: number | null
  latest_review_id?: number | null
  review_status?: string | null
  latest_sync_at?: string | null
  running_task_id?: number | null
}

export interface Metric {
  key: string
  label: string
  unit: string
  value?: number | null
  baseline?: number | null
  percentile?: number | null
  state: string
  sample_count: number
  missing: boolean
}

export type FindingVerdict = 'strength' | 'weak' | 'neutral' | 'unknown' | ''

/** R-248：归因证据结构化（新分析由程序构造；历史数据可能是旧结构，渲染侧做兼容）。 */
export interface FindingMetricEvidence {
  evidence_id?: string
  key?: string
  label?: string
  value?: number | null
  baseline?: number | null
  unit?: string
  state?: string
  sample_count?: number
  time?: string
  drop?: number
}

export interface FindingContentEvidence {
  evidence_id?: string
  text?: string
  source?: string
}

export interface Finding {
  id: number
  dimension: string
  title: string
  judgement_type: 'fact' | 'hypothesis' | 'unknown'
  conclusion: string
  suggestion: string
  target_metric: string
  /** R-248：归因方向（程序按真实指标判定）；历史数据为空串/缺省 */
  verdict?: FindingVerdict
  metric_evidence: FindingMetricEvidence[]
  content_evidence: FindingContentEvidence[]
}

export interface Topic {
  id?: number
  role?: string
  rank?: number
  topic: string
  reason: string
  fit_reason: string
  evidence: Array<Record<string, unknown>>
  outline?: string[]
  opening_line?: string
  target_metric: string
  follow_up_role?: string
  score?: number
  score_detail?: Record<string, unknown>
}

export interface NewTopic {
  topic: string
  reason: string
  fit_reason: string
  first_step: string
  evidence?: Array<Record<string, unknown>>
  target_metric?: string
}

/** R-265：留存流失点（与句子对齐；无时间轴时 sentence 为空）。 */
export interface RetentionDrop {
  start_seconds: number
  end_seconds: number
  time_label: string
  drop: number
  drop_ratio: number
  category: '' | 'hook' | 'body' | 'tail'
  confidence: 'sentence' | 'window' | 'none'
  sentence?: { text: string; start_ms: number; end_ms: number } | null
}

/** R-265：复盘分诊（时长 + 推荐流量占比）。 */
export interface RetentionTriage {
  duration_seconds?: number | null
  duration_bucket?: string
  duration_known?: boolean
  traffic?: { recommended_ratio?: number | null; level?: 'normal' | 'limited' | 'unknown' }
  notes?: string[]
}

export interface Charts {
  comparison: Metric[]
  retention: {
    historical?: boolean
    data_at?: string | null
    points: Array<{ time_seconds: number; time_label: string; current?: number; similar_author?: number }>
    reliable: boolean
    plays?: number
    has_timed_transcript: boolean
    timeline_precision?: string
    drops?: RetentionDrop[]
    drops_reason?: string
  }
  triage?: RetentionTriage | null
  traffic: Array<{ name: string; value: number; ratio: number }>
  search_terms: Array<{ term?: string; keyword?: string; value: number }>
  comment_questions: Array<{
    group_title: string
    commenter_count: number
    likes: number
    comments?: Array<{ id: number; text: string; likes: number }>
  }>
  follower_topics: Array<{ topic: string; follower_gain: number; follower_per_1k?: number; sample_count: number }>
  peer_comparisons: Array<{
    post_id: number
    title: string
    plays: number
    baseline: number
    play_multiple: number
    sample_count: number
  }>
}

export interface MetricAdvice {
  dimension: string
  title: string
  target_metric: string
  gap: string
  judgement_type: 'fact' | 'hypothesis'
  reasons: string[]
  actions: string[]
  copy_refs: string[]
  evidence: string[]
}

export interface Review {
  id: number
  status: string
  error?: string
  rule_version?: string
  rule_version_stale?: boolean
  post: VideoItem
  data_time: string
  summary: string
  overall_result: string
  comparison: { count: number; post_ids: number[]; sample_note: string }
  metrics: Metric[]
  findings: Finding[]
  advices: MetricAdvice[]
  follower_analysis: {
    strong_topics: Charts['follower_topics']
    homepage: {
      bio?: string
      direction_note?: string
      pinned_post_ids?: number[]
      needs_author_input?: boolean
      message?: string
    }
  }
  recommendations: { primary?: Topic | null; backups: Topic[]; follow_ups: Topic[] }
  new_topics: NewTopic[]
  charts: Charts
  warnings: string[]
  model_name?: string
  evidence_review?: ReviewEvidence | null
  segment_tasks?: Array<{ id: number; segment_id: string; progress: number; note: string }>
  local_video_url?: string | null
  verification?: Verification[]
  baseline_note?: string
}

export interface FailedReview {
  id: number
  error?: string
  created_at?: string
  task_id?: number | null
}

export interface ReferenceItem {
  id: string
  kind: 'peer' | 'low_fan'
  title: string
  cover_url?: string | null
  author_nickname: string
  author_followers?: number | null
  publish_time?: string | null
  plays?: number | null
  likes?: number | null
  comments?: number | null
  video_url?: string | null
  verdict: string
  verdict_evidence: {
    baseline_plays?: number
    play_multiple?: number
    sample_count?: number
    source?: string
    label?: string
  }
  relevance: number
}

export interface Credential {
  account_id: number
  enabled?: boolean
  status: 'missing' | 'valid' | 'invalid' | 'disabled' | string
  status_label?: string
  has_cookie: boolean
  last_validated_at?: string | null
  last_success_at?: string | null
  last_error?: string
}

export type Modality = 'image' | 'audio'
interface EvidenceSource {
  kind: 'computed' | 'text' | Modality
  model?: string
  status: string
  reason?: string
  reused?: boolean
  processed_at?: string
}
export interface EvidenceSegment {
  id: string
  kind: 'drop' | 'opening'
  start_ms: number
  end_ms: number
  preview_start_ms: number
  preview_end_ms: number | null
  precision: 'sentence' | 'chunk' | 'none'
  current_start: number | null
  current_end: number | null
  reference_start: number | null
  reference_end: number | null
  drop_pp: number | null
  reference_drop_pp: number | null
  delta_pp: number | null
  sentences: Array<{ id: string; text: string; start_ms: number; end_ms: number; role: 'before' | 'inside' | 'after' }>
  local_marks: Array<{ kind: 'change' | 'quiet'; start_ms: number; end_ms: number }>
  media: Array<{
    kind: Modality
    frame_ms: number[]
    start_ms: number | null
    end_ms: number | null
    source: EvidenceSource
    observations: Array<{ start_ms: number; end_ms: number; observation: string }>
  }>
  measured?: string
  frame_ms?: number[]
  has_audio?: boolean
  audio_allowed?: boolean
}

export interface ReviewEvidence {
  data_at?: string | null
  text_length: number
  text_ranges: Array<{ start?: number; end?: number; start_ms?: number; end_ms?: number }>
  sources: EvidenceSource[]
  segments: EvidenceSegment[]
  experiment?: { action: string; target_metric: string; observation: string; segment_id: string; quote?: string } | null
  retryable?: boolean
}

export interface Verification {
  run_id: number
  draft_id: number
  post_id: number | null
  action: string
  adoption: 'applied' | 'not_applied' | 'unknown'
  label: string
  unit: string
  age_days: number | null
  before: number | null
  after: number | null
  limitations: string[]
}
