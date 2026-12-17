import { useState, type ReactNode } from 'react'
import { motion } from 'framer-motion'
import { BarChart3, Clock3, Eye, Heart, MessageCircle, Play, Table2, TrendingDown, UserPlus } from 'lucide-react'
import type { Charts, Metric } from './types'
import { cn } from '@/lib/utils'

export function formatMetric(value: number | null | undefined, unit: string): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '暂无数据'
  if (unit === 'ratio') return `${(value * 100).toFixed(1)}%`
  if (unit === '秒') return `${value.toFixed(value >= 100 ? 0 : 1)}秒`
  return `${new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 }).format(value)}${unit === '人' ? '人' : unit}`
}

export function metricStateText(metric: Metric, arrow = false): string {
  if (metric.missing) return '暂无历史对比'
  if (metric.state === 'limited') return '样本较少'
  if (metric.state === 'high') return arrow ? '↑ 高于平时' : '高于平时'
  if (metric.state === 'low') return arrow ? '↓ 低于平时' : '低于平时'
  return '接近平时'
}

function ChartFrame({ title, conclusion, headers, rows, children }: { title: string; conclusion?: string; headers: string[]; rows: Array<Array<string | number>>; children: ReactNode }) {
  const [table, setTable] = useState(false)
  return (
    <section className="rounded-xl border border-border bg-card p-4 shadow-card">
      <div className="mb-4 flex items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold">{title}</h3>
          {conclusion && <p className="mt-1 text-xs leading-5 text-muted-foreground">{conclusion}</p>}
        </div>
        <button type="button" onClick={() => setTable((v) => !v)} className="flex h-11 shrink-0 items-center gap-1.5 rounded-md border border-border px-2 text-xs text-muted-foreground hover:bg-muted hover:text-foreground md:h-8">
          {table ? <BarChart3 className="h-3.5 w-3.5" /> : <Table2 className="h-3.5 w-3.5" />}
          {table ? '看图' : '数据表'}
        </button>
      </div>
      {table ? (
        <>
          {/* R-218：<md 卡片式指标行（同源 rows，不横滚也看得全）；md+ 保持原表格 */}
          <div className="space-y-2 md:hidden">
            {rows.length ? (
              rows.map((row, i) => (
                <div key={i} className="rounded-md border border-border px-2.5 py-2">
                  {row.map((cell, j) => (
                    <div key={j} className="flex items-start justify-between gap-3 py-0.5 text-xs">
                      <span className="shrink-0 text-muted-foreground">{headers[j]}</span>
                      <span className="tnum min-w-0 break-words text-right">{cell}</span>
                    </div>
                  ))}
                </div>
              ))
            ) : (
              <div className="py-6 text-center text-xs text-muted-foreground">暂无数据</div>
            )}
          </div>
          <div className="hidden overflow-x-auto md:block">
            <table className="w-full min-w-[420px] text-left text-xs">
              <thead><tr className="border-b border-border text-muted-foreground">{headers.map((x) => <th key={x} className="px-2 py-2 font-medium">{x}</th>)}</tr></thead>
              <tbody>{rows.map((row, i) => <tr key={i} className="border-b border-border/60 last:border-0">{row.map((cell, j) => <td key={j} className="px-2 py-2">{cell}</td>)}</tr>)}</tbody>
            </table>
          </div>
        </>
      ) : children}
    </section>
  )
}

const metricIcons: Record<string, ReactNode> = {
  plays: <Play className="h-4 w-4" />, likes: <Heart className="h-4 w-4" />, comments: <MessageCircle className="h-4 w-4" />,
  finish_rate: <Clock3 className="h-4 w-4" />, finish_5s_rate: <Clock3 className="h-4 w-4" />, bounce_2s_rate: <TrendingDown className="h-4 w-4" />,
  profile_visits: <Eye className="h-4 w-4" />, follower_gain: <UserPlus className="h-4 w-4" />, follower_per_1k: <UserPlus className="h-4 w-4" />
}

export function MetricCards({ metrics }: { metrics: Metric[] }) {
  const preferred = ['plays', 'likes', 'finish_rate', 'follower_gain', 'bounce_2s_rate', 'finish_5s_rate', 'avg_play_seconds', 'profile_visits']
  const selected = preferred.map((key) => metrics.find((m) => m.key === key)).filter((x): x is Metric => Boolean(x))
  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      {selected.map((metric) => (
        <motion.div key={metric.key} initial={{ opacity: 0.7, y: 5 }} animate={{ opacity: 1, y: 0 }} className="rounded-xl border border-border bg-card p-4 shadow-card">
          <div className="flex items-center gap-2 text-xs text-muted-foreground">{metricIcons[metric.key] ?? <BarChart3 className="h-4 w-4" />}<span>{metric.label}</span></div>
          <div className="tnum mt-3 text-xl font-semibold">{formatMetric(metric.value, metric.unit)}</div>
          <div className="mt-1 text-xs md:text-[11px] text-muted-foreground">
            平时 {formatMetric(metric.baseline, metric.unit)} · {metricStateText(metric)}
          </div>
        </motion.div>
      ))}
    </div>
  )
}

export function BaselineBars({ metrics, title = '这条视频和平时相比，差别有多大？' }: { metrics: Metric[]; title?: string }) {
  const visible = metrics.filter((m) => !m.missing && m.value !== null && m.baseline !== null)
  return (
    <ChartFrame title={title} conclusion="蓝色是这条视频，灰色是相近视频在相同发布天数下的平时中位数。" headers={['指标', '这条视频', '平时', '判断']} rows={visible.map((m) => [m.label, formatMetric(m.value, m.unit), formatMetric(m.baseline, m.unit), metricStateText(m)])}>
      <div className="space-y-4">
        {visible.map((metric) => {
          const max = Math.max(metric.value ?? 0, metric.baseline ?? 0, 0.0001)
          return (
            <div key={metric.key}>
              <div className="mb-1.5 flex items-center justify-between text-xs"><span>{metric.label}{metric.key === 'bounce_2s_rate' ? '（越低越好）' : ''}</span><span className={cn('tnum font-medium', metric.state === 'high' && 'text-emerald-600', metric.state === 'low' && 'text-amber-600')}>{metricStateText(metric, true)}</span></div>
              <div className="space-y-1.5">
                <div className="flex items-center gap-2"><span className="w-9 text-xs md:text-[10px] text-muted-foreground">这条</span><div className="h-3 flex-1 rounded-full bg-muted"><motion.div initial={{ width: 0 }} animate={{ width: `${Math.max(2, ((metric.value ?? 0) / max) * 100)}%` }} className="h-3 rounded-full bg-indigo-500" /></div><span className="tnum w-20 text-right text-xs md:text-[11px]">{formatMetric(metric.value, metric.unit)}</span></div>
                <div className="flex items-center gap-2"><span className="w-9 text-xs md:text-[10px] text-muted-foreground">平时</span><div className="h-3 flex-1 rounded-full bg-muted"><div style={{ width: `${Math.max(2, ((metric.baseline ?? 0) / max) * 100)}%` }} className="h-3 rounded-full bg-zinc-300 dark:bg-zinc-600" /></div><span className="tnum w-20 text-right text-xs md:text-[11px]">{formatMetric(metric.baseline, metric.unit)}</span></div>
              </div>
            </div>
          )
        })}
      </div>
    </ChartFrame>
  )
}

export function WatchTrendChart({ data, onLocate }: { data: Charts['retention']; onLocate?: (index: number) => void }) {
  const points = data.points.filter((p) => typeof p.current === 'number')
  if (!points.length) return <ChartFrame title="观众在哪些时间点继续看或离开？" headers={['时间', '留存']} rows={[]}><div className="py-12 text-center text-sm text-muted-foreground">暂无观看趋势数据</div></ChartFrame>
  const width = 720, height = 220, left = 42, right = 18, top = 18, bottom = 36
  const maxTime = Math.max(...points.map((p) => p.time_seconds), 1)
  const xy = (p: { time_seconds: number; current?: number; similar_author?: number }, key: 'current' | 'similar_author') => {
    const value = p[key]
    return [left + (p.time_seconds / maxTime) * (width - left - right), top + (1 - (typeof value === 'number' ? value : 0)) * (height - top - bottom)] as const
  }
  const path = (key: 'current' | 'similar_author') => points.map((p, i) => typeof p[key] !== 'number' ? '' : `${i && typeof points[i-1][key] === 'number' ? 'L' : 'M'}${xy(p, key).join(',')}`).join(' ')
  // R-265：优先标出后端对齐好的流失点（最多 3 个）；历史复盘没有 drops 时退回「最大掉点」
  const markers = (() => {
    const aligned = (data.drops ?? []).filter((drop) => drop.drop >= 0.05)
    if (aligned.length) {
      return aligned.map((drop) => {
        const point = points.reduce((best, p) => (Math.abs(p.time_seconds - drop.end_seconds) < Math.abs(best.time_seconds - drop.end_seconds) ? p : best), points[0])
        return {
          key: drop.time_label,
          x: xy(point, 'current')[0],
          y: xy(point, 'current')[1],
          text: `↓${(drop.drop * 100).toFixed(1)}`,
          tip: `${drop.time_label} 下降 ${(drop.drop * 100).toFixed(1)} 个百分点${drop.sentence?.text ? `：${drop.sentence.text.slice(0, 40)}` : ''}`
        }
      })
    }
    if (data.drops || !data.reliable) return []
    const deltas = points.slice(1).map((p, i) => ({ index: i + 1, value: (points[i].current ?? 0) - (p.current ?? 0) }))
    const biggest = deltas.reduce((a, b) => (b.value > a.value ? b : a), { index: 0, value: 0 })
    if (biggest.value < 0.05) return []
    const point = points[biggest.index]
    return [{ key: 'top', x: xy(point, 'current')[0], y: xy(point, 'current')[1], text: `↓${(biggest.value * 100).toFixed(1)}`, tip: `${point.time_label} 下降 ${(biggest.value * 100).toFixed(1)} 个百分点` }]
  })()
  const conclusion = data.reliable
    ? `${data.historical ? '历史曲线与当时平台对照。' : ''}实线为本片。${points.some((p) => p.similar_author != null) ? '虚线为平台同类参考。' : '暂无同一时段的参考。'}${markers.length && onLocate ? '点下降标记定位原片。' : ''}`
    : '有效数据不足，趋势仅供参考。'
  return (
    <ChartFrame title="观众在哪些时间点继续看或离开？" conclusion={conclusion} headers={['时间', '当前视频', '同类参考']} rows={points.map((p) => [p.time_label, formatMetric(p.current, 'ratio'), formatMetric(p.similar_author, 'ratio')])}>
      <div className="overflow-x-auto">
        <svg viewBox={`0 0 ${width} ${height}`} className="h-auto w-full md:min-w-[560px]" role="img" aria-label="观看趋势折线图">
          <title>观看趋势：当前视频与同类作者参考</title><desc>横轴为视频时间，纵轴为留存比例</desc>
          {[0, 0.25, 0.5, 0.75, 1].map((v) => <g key={v}><line x1={left} x2={width - right} y1={top + (1 - v) * (height - top - bottom)} y2={top + (1 - v) * (height - top - bottom)} stroke="var(--border)" /><text x={4} y={top + (1 - v) * (height - top - bottom) + 4} fill="var(--muted-foreground)" fontSize="10">{v * 100}%</text></g>)}
          <motion.path initial={{ opacity: 0.7 }} animate={{ opacity: 1 }} d={path('current')} fill="none" stroke="var(--accent)" strokeWidth="3" strokeLinejoin="round" />
          <path d={path('similar_author')} fill="none" stroke="var(--muted-foreground)" strokeWidth="2" strokeDasharray="6 5" />
          {points.map((p, i) => <circle key={i} cx={xy(p, 'current')[0]} cy={xy(p, 'current')[1]} r={2.5} fill="var(--accent)"><title>{`${p.time_label}：当前${formatMetric(p.current, 'ratio')}，同类${formatMetric(p.similar_author, 'ratio')}`}</title></circle>)}
          {markers.map((marker, index) => <g key={marker.key} {...(onLocate ? {
            role: 'button', tabIndex: 0, className: 'cursor-pointer', 'aria-label': '查看 ' + marker.key,
            onClick: () => onLocate(index),
            onKeyDown: (e: React.KeyboardEvent) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onLocate(index) } }
          } : {})}>
            <circle cx={marker.x} cy={marker.y} r={12} fill="transparent" />
            <line x1={marker.x} x2={marker.x} y1={top} y2={height - bottom} stroke="var(--warning)" strokeWidth="1" strokeDasharray="4 4" opacity={0.5} />
            <circle cx={marker.x} cy={marker.y} r={5} fill="var(--warning)"><title>{marker.tip}</title></circle>
            <text x={Math.min(width - 130, marker.x + 8)} y={Math.max(14, marker.y - 10)} fill="var(--warning)" fontSize="11">{marker.text}</text>
          </g>)}
          {points.map((p, i) => (i === 0 || i === points.length - 1 || i === Math.floor(points.length / 2)) && <text key={`t${i}`} x={xy(p, 'current')[0] - 12} y={height - 8} fill="var(--muted-foreground)" fontSize="10">{p.time_label}</text>)}
        </svg>
      </div>
    </ChartFrame>
  )
}

export function SimpleBars({ title, conclusion, items, unit = '次' }: { title: string; conclusion?: string; items: Array<{ label: string; value: number; detail?: string }>; unit?: string }) {
  const max = Math.max(...items.map((x) => x.value), 1)
  return (
    <ChartFrame title={title} conclusion={conclusion} headers={['项目', '数值', '说明']} rows={items.map((x) => [x.label, x.value, x.detail ?? ''])}>
      {items.length ? <div className="space-y-3">{items.map((item) => <div key={item.label} className="grid grid-cols-[minmax(64px,0.8fr)_2fr_auto] items-center gap-2 text-xs md:grid-cols-[minmax(90px,0.8fr)_2fr_auto] md:gap-3"><span className="truncate" title={item.label}>{item.label}</span><div className="h-2.5 rounded-full bg-muted"><motion.div initial={{ width: 0 }} animate={{ width: `${Math.max(2, item.value / max * 100)}%` }} className="h-2.5 rounded-full bg-indigo-500" /></div><span className="tnum text-right">{item.value.toLocaleString('zh-CN')}{unit}<span className="ml-1 text-muted-foreground">{item.detail}</span></span></div>)}</div> : <div className="py-8 text-center text-sm text-muted-foreground">暂无数据</div>}
    </ChartFrame>
  )
}
