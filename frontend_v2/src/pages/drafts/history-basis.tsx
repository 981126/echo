import { motion, useReducedMotion } from 'framer-motion'
import { ChevronDown, Files } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { ThinkingDots } from '@/components/ui/thinking-dots'
import { platformName } from '@/lib/format'
import { softIn } from '@/lib/motion'
import { cn } from '@/lib/utils'
import { TopicEvidence } from '../topic-evidence'
import type { GenerationRun } from './generation-run-panels'
import { safeSourceUrl } from './history'
import { useReadingState } from './history-reading'

type Evidence = NonNullable<GenerationRun['evidence']>
type Reference = Partial<NonNullable<Evidence['references']>[number]>
type Origin = NonNullable<GenerationRun['origin']>

export interface BasisData {
  pitch: (NonNullable<Evidence['pitch']> & { answer?: string }) | null
  selected_angle: { title?: string; promise?: string } | null
  voice: { mode?: string; dimensions: { label: string; source_id: string; quote: string; purpose?: string }[] } | null
  references: Reference[]
  samples: Partial<NonNullable<Evidence['samples']>[number]>[]
  author_assets: {
    id?: number
    kind?: string
    content?: string
    evidence_refs: { video_id?: number; quote: string }[]
  }[]
  edit_pair: { before: string; after: string } | null
  origin: (Omit<Origin, 'angle'> & { angle?: string }) | null
  legacy: {
    outlines: { claim: string; support?: string }[]
    outline: string
    station: {
      author: { kind?: string; title?: string; platform?: string }[]
      benchmark: { title?: string; blogger?: string }[]
    }
    outline_drift: boolean
  } | null
  limitations: string[]
  questions: string[]
  notice: string | null
}

const pitchLabels = { model: '本次构思', selected: '已选角度', origin: '指定讲法', fallback: '按题直写' }
const pitchFields = {
  question: '观众可能会问',
  answer: '回答',
  audience: '观众的困惑',
  stance: '这次的判断',
  opening: '开头',
  development: '中段新信息',
  payoff: '后文兑现'
}
const focusLabels = {
  finish_5s_rate: '5 秒完播率',
  finish_rate: '完整播放率',
  follower_per_1k: '每千次播放新增关注',
  comments_per_1k: '每千次播放评论'
}
const kinds: Record<string, string> = {
  fact: '事实',
  viewpoint: '观点',
  experience: '经历',
  structure: '结构',
  expression: '表达'
}
const noBasis = '本次未记录创作依据'
const quoteStyle = 'mt-1 whitespace-pre-line border-l-2 border-accent/40 pl-2'
const meta = 'text-xs leading-relaxed text-muted-foreground'

function validId(id?: number): id is number {
  return id != null && Number.isSafeInteger(id) && id > 0
}

function WorkTitle({ video_id: id, title }: { video_id?: number; title?: string }) {
  return validId(id) ? (
    <a className="text-accent hover:underline" href={`#/videos?edit=${id}`}>
      {title?.trim() || `原视频 #${id}`}
    </a>
  ) : (
    title
  )
}

function WorkReference({ item }: { item: Reference }) {
  const { focus, value, post_id, comparison_count, percentile, snapshot_date } = item
  const rate = focus === 'finish_rate' || focus === 'finish_5s_rate'
  const metric =
    focus && focusLabels[focus] && value != null && Number.isFinite(value)
      ? `${focusLabels[focus]} ${rate ? Number((value * 100).toFixed(1)) + '%' : Number(value.toFixed(2))}`
      : ''
  const stats = [
    comparison_count != null && `同账号可比作品 ${comparison_count} 条`,
    percentile != null && `第 ${percentile} 百分位`,
    snapshot_date
  ]
    .filter(Boolean)
    .join(' · ')
  return (
    <div>
      <div className="flex flex-wrap gap-x-2">
        <WorkTitle {...item} />
        {validId(post_id) ? (
          <a className="tnum text-accent hover:underline" href={`#/video-review?post=${post_id}`}>
            {metric || '查看复盘'}
          </a>
        ) : (
          metric && <span className="tnum">{metric}</span>
        )}
      </div>
      {stats && <p className={cn(meta, 'tnum')}>{stats}</p>}
      {item.quote && <blockquote className={quoteStyle}>{item.quote}</blockquote>}
    </div>
  )
}

function OriginDetails({ origin }: { origin: NonNullable<BasisData['origin']> }) {
  const { evidence, angle, experiment, kind } = origin
  const { start_ms: start, end_ms: end } = evidence
  const timed = start != null && end != null && Number.isFinite(end) && start >= 0 && end >= start
  return (
    <div className="space-y-1">
      <h4 className="font-medium">
        {kind === 'topic' ? '来自选题' : '来自复盘'}
        {evidence.title && ` · ${evidence.title}`}
      </h4>
      {angle && <p>选定讲法 · {angle}</p>}
      {evidence.reason && <p>{evidence.reason}</p>}
      {evidence.observation && <p>{evidence.observation}</p>}
      {evidence.quote && (
        <blockquote className={quoteStyle}>
          {timed && (
            <span className="tnum">
              第 {start / 1000}–{end / 1000} 秒 ·{' '}
            </span>
          )}
          {evidence.quote}
        </blockquote>
      )}
      {experiment && <p>待验证改动 · {experiment}</p>}
      {evidence.target_metric && <p>观察指标 · {evidence.target_metric}</p>}
      {kind === 'topic' && (
        <TopicEvidence
          evidence={{
            ...evidence,
            sources: evidence.sources?.map((s) => ({
              ...s,
              url: safeSourceUrl(s.url) ?? undefined
            }))
          }}
        />
      )}
    </div>
  )
}

type BasisProps = { data: BasisData; running: boolean }

function basisSummary(data: BasisData) {
  const { pitch, selected_angle, edit_pair, voice, legacy, origin } = data
  const chosen = pitch?.text?.trim() || selected_angle?.title?.trim()
  const fields = (Object.keys(pitchFields) as (keyof typeof pitchFields)[]).filter((key) => pitch?.[key]?.trim())
  const dimensions = voice?.dimensions.filter((d) => d.label && d.source_id && d.quote?.trim()) ?? []
  const pair = edit_pair?.before.trim() && edit_pair.after.trim() ? edit_pair : null
  const references = data.references.filter(
    (r) =>
      validId(r.video_id) ||
      validId(r.post_id) ||
      r.title ||
      r.quote ||
      (r.focus && focusLabels[r.focus] && r.value != null) ||
      r.comparison_count != null ||
      r.percentile != null ||
      r.snapshot_date
  )
  const samples = data.samples.filter((s) => validId(s.video_id) || s.title || s.quote || s.reason || s.scene)
  const works = [...references, ...samples]
  const workCount = works.every((w) => validId(w.video_id)) ? new Set(works.map((w) => w.video_id)).size : null
  const claims = legacy?.outlines.filter((o) => o.claim.trim()) ?? []
  if (!claims.length && legacy?.outline.trim()) claims.push({ claim: legacy.outline })
  const station = [
    ...(legacy?.station.author ?? []).map((s) => [
      '本人事例',
      s.title,
      s.kind && (kinds[s.kind] || s.kind),
      platformName(s.platform)
    ]),
    ...(legacy?.station.benchmark ?? []).map((s) => ['对标参考', s.title, s.blogger])
  ].map((parts) => parts.filter(Boolean).join(' · '))
  const materials = [
    works.length && (workCount == null ? '本人作品' : `本人作品 ${workCount} 条`),
    data.author_assets.length && '作者素材',
    (dimensions.length || voice?.mode) && '表达习惯',
    pair && '改稿记录 1 条',
    origin && (origin.kind === 'topic' ? '选题依据' : '复盘依据'),
    claims.length > 1 && '初稿论点',
    station.length > (claims.length ? 0 : 1) && '站内参考'
  ].filter(Boolean)
  if (!materials.length && fields.length) materials.push('讲法细节')
  const limitations = [...data.limitations, ...(origin?.evidence.limitations ?? [])].filter((s) => s.trim())
  const questions = data.questions.filter((s) => s.trim())
  const hasBasis = Boolean(
    chosen ||
    selected_angle?.promise ||
    materials.length ||
    claims.length ||
    station.length ||
    limitations.length ||
    questions.length
  )
  return {
    chosen,
    fields,
    dimensions,
    pair,
    claims,
    station,
    materials,
    limitations,
    questions,
    references,
    samples,
    hasBasis
  }
}

export function BasisStatus({ data, running }: BasisProps) {
  const summary = basisSummary(data)
  if (summary.questions.length) return '待补充'
  if (summary.chosen) return '选定讲法'
  if (summary.claims.length) return '初稿论点'
  if (summary.station.length || summary.materials.length || data.selected_angle?.promise) return '已有材料'
  if (summary.limitations.length) return '材料限制'
  return running ? '材料准备中' : '未记录'
}

export function HistoryBasis({ data, running }: BasisProps) {
  const [open, setOpen] = useReadingState('basis-details', false)
  const reduced = useReducedMotion()
  const { pitch, selected_angle: angle, origin, legacy } = data
  const {
    chosen,
    fields,
    dimensions,
    pair,
    claims,
    station,
    materials,
    limitations,
    questions,
    references,
    samples,
    hasBasis
  } = basisSummary(data)
  return (
    <div className="min-w-0 space-y-2 text-sm leading-relaxed text-foreground [overflow-wrap:anywhere]">
      {data.notice && data.notice !== noBasis && <p className="text-xs text-warning">{data.notice}</p>}
      {!hasBasis && running && (
        <p role="status" className={meta}>
          正在整理创作依据 <ThinkingDots />
        </p>
      )}
      {!hasBasis && !running && <p className={meta}>{noBasis}</p>}
      {(chosen || angle?.promise) && (
        <div className="space-y-1 rounded-lg bg-accent-soft px-3 py-2.5">
          {pitch?.source && <p className={meta}>{pitchLabels[pitch.source]}</p>}
          {chosen && <h4 className="whitespace-pre-line font-medium">{chosen}</h4>}
          {angle?.title && angle.title !== chosen && <p>创作角度 · {angle.title}</p>}
          {angle?.promise && <p>{angle.promise}</p>}
        </div>
      )}
      {pitch?.source === 'model' && (chosen || fields.length > 0) && (
        <p className={meta}>讲法包含模型推测，不能当作本人经历或观众原话。</p>
      )}
      {legacy?.outline_drift && (
        <p className="text-xs text-warning">论点为讨论前初稿口径，讨论后可能已调整，以正文为准。</p>
      )}
      {claims.length ? (
        <div>
          <p className="whitespace-pre-line font-medium">{claims[0].claim}</p>
          {claims[0].support && <p className={meta}>{claims[0].support}</p>}
        </div>
      ) : (
        station.length > 0 && <p>{station[0]}</p>
      )}
      {materials.length > 0 && (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="h-auto min-h-11 w-full justify-start gap-2 whitespace-normal px-1 py-2 text-left md:h-auto md:min-h-8"
        >
          <Files className="h-4 w-4 shrink-0 text-muted-foreground" />
          <span className="tnum min-w-0 flex-1 font-normal text-muted-foreground">{materials.join(' · ')}</span>
          <span className="shrink-0 text-accent">{open ? '收起依据' : '查看依据'}</span>
          <ChevronDown
            className={cn(
              'h-3.5 w-3.5 shrink-0 transition-transform motion-reduce:transition-none',
              open && 'rotate-180'
            )}
          />
        </Button>
      )}
      {materials.length > 0 && open && (
        <motion.div
          initial={reduced ? false : { opacity: 0.85, y: 4 }}
          animate={{ opacity: 1, y: 0 }}
          transition={softIn}
          className="space-y-3 border-t border-border pt-3"
        >
          {fields.length > 0 && (
            <div className="space-y-1">
              {fields.map((key) => (
                <p key={key}>
                  <span className={meta}>{pitchFields[key]} · </span>
                  {pitch?.[key]}
                </p>
              ))}
            </div>
          )}
          {references.length > 0 && (
            <div className="space-y-2">
              <h4 className="font-medium">本人作品</h4>
              <p className={meta}>数据反映整条作品的表现，不能归因于单句。评论多也可能是批评。</p>
              {references.map((item, i) => (
                <WorkReference key={i} item={item} />
              ))}
            </div>
          )}
          {samples.length > 0 && (
            <div className="space-y-2">
              <h4 className="font-medium">本人连续口播 · 仅参考表达和节奏</h4>
              {samples.map((sample, i) => {
                const start = sample.start_char
                const line = [
                  sample.scene,
                  sample.reason,
                  start != null && Number.isSafeInteger(start) && start >= 0 && `第 ${start + 1} 字起`
                ]
                return (
                  <div key={i}>
                    <WorkTitle {...sample} />
                    <p className={cn(meta, 'tnum')}>{line.filter(Boolean).join(' · ')}</p>
                    {sample.quote && <blockquote className={quoteStyle}>{sample.quote}</blockquote>}
                  </div>
                )
              })}
            </div>
          )}
          {data.author_assets.map((asset, i) => (
            <div key={i}>
              <h4 className="font-medium">
                {validId(asset.id) ? `素材 #${asset.id}` : '作者素材'}
                {asset.kind && ` · ${kinds[asset.kind] || asset.kind}`}
              </h4>
              {asset.content && <p className="whitespace-pre-line">{asset.content}</p>}
              {asset.evidence_refs.map((ref, j) => (
                <blockquote key={j} className={quoteStyle}>
                  {ref.quote}
                  {validId(ref.video_id) && (
                    <a className="ml-1 text-accent hover:underline" href={`#/videos?edit=${ref.video_id}`}>
                      原 ASR #{ref.video_id}
                    </a>
                  )}
                </blockquote>
              ))}
            </div>
          ))}
          {(data.voice?.mode || dimensions.length > 0) && (
            <div className="space-y-2">
              <h4 className="font-medium">表达习惯{data.voice?.mode && ` · ${data.voice.mode}`}</h4>
              {dimensions.map((d, i) => (
                <div key={i}>
                  <p>
                    {d.label}{' '}
                    <span className={meta}>
                      {d.source_id.replace(/^video:/, '作品 #').replace(/^asset:/, '素材 #')}
                    </span>
                  </p>
                  <blockquote className={quoteStyle}>{d.quote}</blockquote>
                  {d.purpose && <p className={meta}>{d.purpose}</p>}
                </div>
              ))}
            </div>
          )}
          {pair && (
            <div className="space-y-1 whitespace-pre-line">
              <p>
                <span className={meta}>修改前 · </span>
                {pair.before}
              </p>
              <p>
                <span className={meta}>修改后 · </span>
                {pair.after}
              </p>
            </div>
          )}
          {origin && <OriginDetails origin={origin} />}
          {claims.slice(1).map((item, i) => (
            <div key={i}>
              <p className="whitespace-pre-line font-medium">{item.claim}</p>
              {item.support && <p className={meta}>{item.support}</p>}
            </div>
          ))}
          {station.slice(claims.length ? 0 : 1).map((line, i) => (
            <p key={i}>{line}</p>
          ))}
        </motion.div>
      )}
      {limitations.map((text, i) => (
        <p key={i} className="text-xs text-warning">
          材料限制 · {text}
        </p>
      ))}
      {questions.map((text, i) => (
        <p key={i}>
          <span className="text-warning">待补充 · </span>
          {text}
        </p>
      ))}
    </div>
  )
}
