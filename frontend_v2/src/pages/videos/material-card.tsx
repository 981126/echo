import { forwardRef, memo, useMemo } from 'react'
import { motion, useReducedMotion } from 'framer-motion'
import { Play, RefreshCw, CheckCheck, Trash2, Split, Layers, LoaderCircle } from 'lucide-react'
import { cn } from '@/lib/utils'
import { platformName, fmtNum, fmtDate } from '@/lib/format'
import { EASE_OUT_EXPO, listReplace, softIn } from '@/lib/motion'
import { Badge } from '@/components/ui/badge'
import { Checkbox } from '@/components/ui/checkbox'
import { Progress } from '@/components/ui/progress'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { isDeleted, type CardItem, type LatestStat } from './types'
import type { MediaPart } from './media-sync'
import { Button } from '@/components/ui/button'
import { CoverImage } from '@/components/ui/cover-image'
import type { CardTaskState } from './use-card-tasks'

const PLATFORM_DOT: Record<string, string> = {
  douyin: 'bg-[#fe2c55]',
  xiaohongshu: 'bg-[#ff2442]',
  bilibili: 'bg-[#00a1d6]'
}

/** R-260：卡片内逐平台展示的 5 项指标（顺序固定）。 */
const METRIC_COLS = [
  { key: 'plays', label: '播放' },
  { key: 'likes', label: '点赞' },
  { key: 'favorites', label: '收藏' },
  { key: 'comments', label: '评论' },
  { key: 'shares', label: '转发' }
] as const
type MetricKey = (typeof METRIC_COLS)[number]['key']

/** 平台展示顺序：抖音 → B站 → 小红书（与作者描述一致） */
const PLATFORM_ORDER = ['douyin', 'bilibili', 'xiaohongshu']

/** R-260：实测接口拿不到的指标——B 站（列表/详情）不返回转发、小红书不返回播放量；
 *  这两类字段该列一律置灰「-」；若个别作品确实有值（>0）仍照常展示。 */
const MISSING_METRICS: Record<string, MetricKey[]> = {
  bilibili: ['shares'],
  xiaohongshu: ['plays']
}

/** R-260：某平台某指标要展示的文本；`null` = 接口没有该数据 → 置灰「-」。 */
function metricText(platform: string, stat: LatestStat | null | undefined, key: MetricKey): string | null {
  if (stat?.[key] == null || stat.unknown_fields?.includes(key)) return null
  const value = stat[key]
  if (stat.unknown_fields || stat.retained_fields) return fmtNum(value)
  if ((MISSING_METRICS[platform] || []).includes(key)) return value > 0 ? fmtNum(value) : null
  // 抖音播放量：公开接口恒 0 视为未知（创作者中心/统计接口才可信）；未知且为 0 → 灰色「-」
  if (key === 'plays' && platform === 'douyin' && stat.plays_known === false && value === 0) return null
  return fmtNum(value)
}

interface MaterialCardProps {
  item: CardItem
  index: number
  compact?: boolean
  /** R-179：来自后续批次的卡片（滚到底加载的）——用轻淡入，不做列表 stagger、不跳版 */
  append?: boolean
  /** R-199：属于「换一批结果」（切博主/改筛选查询）的新卡——等旧卡退场后再入场 */
  replace?: boolean
  selectMode: boolean
  selected: boolean
  task?: CardTaskState
  busy?: boolean
  onOpen: (it: CardItem) => void
  onToggle: (it: CardItem) => void
  onPlay: (it: CardItem) => void
  actionError?: string
  checking?: boolean
  onCheck?: (key: string) => void
  onSync: (it: CardItem, part?: MediaPart) => void
  onConfirmTags: (it: CardItem) => void
  onDelete: (it: CardItem) => void
  onSplit: (it: CardItem) => void
}

/**
 * R-199 关键修复：**必须把 ref 透传到根 `motion.div`**。
 *
 * `AnimatePresence mode="popLayout"` 是靠给每个子元素挂 ref、量出它的盒子再把「正在退场的子元素」
 * 用 `position: absolute !important` 弹出文档流的（见 framer-motion `PopChild`）。原来这里是
 * `memo(function …)` 且没有 forwardRef → framer 量不到元素（宽度/高度为 0）→ **退场卡一直留在流里**，
 * 结果换批时那 20 张正在退场的卡仍占着前 5 行，新卡被挤到第 6–10 行（**屏幕外**）去播入场动画，
 * 等退场卡终于被移除，新卡「啪」地弹回可视区 —— 这就是「结果卡没有动画 / 入场一点都不明显」的真凶。
 */
const MaterialCardBase = forwardRef<HTMLDivElement, MaterialCardProps>(function MaterialCard(
  {
    item,
    index,
    compact,
    selectMode,
    selected,
    task,
    busy,
    onOpen,
    onToggle,
    onPlay,
    onSync,
    actionError,
    checking,
    onCheck,
    onConfirmTags,
    onDelete,
    onSplit,
    append,
    replace
  },
  ref
) {
  const stats = item.cloudPosts.map((p) => p.latest_stat).filter(Boolean)
  const knownLikes = stats.filter((s) => s?.likes != null && !s.unknown_fields?.includes('likes'))
  const likes = knownLikes.reduce((m, s) => Math.max(m, Number(s?.likes || 0)), 0)
  const knownPlays = stats.filter((s) => s?.plays != null && !s.unknown_fields?.includes('plays') &&
    (s.plays_known || s.unknown_fields || s.retained_fields))
  const playsSource = knownPlays.length ? knownPlays : stats.filter((s) => !s?.unknown_fields?.includes('plays'))
  const plays = playsSource.reduce((m, s) => Math.max(m, Number(s?.plays || 0)), 0)
  const showPlays = knownPlays.length > 0 || plays > 0
  const reduce = useReducedMotion()
  const syncing = !!task && task.progress < 100
  const deleted = isDeleted(item)
  const retryVideo = task?.retryVideo ?? item.can_retry_video
  const retryCover = task?.retryCover ?? !!item.cover_missing_count
  // R-260：逐平台指标行——同一平台取互动最高的一条；没有发布作品的平台不出现。
  const statRows = useMemo(() => {
    const best = new Map<string, LatestStat | null>()
    const score = (s: LatestStat | null | undefined) =>
      s ? Number(s.likes || 0) + Number(s.favorites || 0) + Number(s.comments || 0) + Number(s.shares || 0) : -1
    for (const post of item.cloudPosts) {
      if (!post.platform) continue
      if (!best.has(post.platform) || score(post.latest_stat) > score(best.get(post.platform))) {
        best.set(post.platform, post.latest_stat ?? null)
      }
    }
    const rank = (platform: string) => {
      const i = PLATFORM_ORDER.indexOf(platform)
      return i === -1 ? PLATFORM_ORDER.length : i
    }
    return [...best.entries()]
      .sort((a, b) => rank(a[0]) - rank(b[0]))
      .map(([platform, stat]) => {
        const values = METRIC_COLS.map(m => metricText(platform, stat, m.key))
        return { platform, stat, values }
      })
  }, [item.cloudPosts])
  const hasStatTable = statRows.length > 0
  // 预留平台 42px、列缝 10px、数字每字符约 7px。空间不足时转置表格，五项指标共用行名。
  const digits = Math.max(0, ...statRows.flatMap(row => row.values.map(value => value?.length ?? 0)))
  // 大列表性能：前 40 张有入场动画，其余直接呈现（避免集体动画卡顿）；
  // 仅在位置变化时量测布局，删除平滑补位，进度更新不触发整墙测量。
  // R-179：分批加载后每批只有 20 张，入场动画只作用于「首批」；后续批次用 0.85→1 轻淡入（R-175：不能从 0 起步）
  // R-199：换一批结果时**逐格交接**——新卡的入场延迟 = 本格旧卡的退场延迟 + 退场时长 + 呼吸量；
  //        退场（老动画）严格保持原样：0.35s 淡出 + 缩到 0.94 + index×0.035 错峰扫过，
  //        append 卡沿用 softIn、40 张之后的卡沿用 0.15s。
  //        **新卡进场 = 退场倒着播（幅度拉大 + 回弹）**：从 `opacity 0 / fromScale 0.78` 显影长大回 1，
  //        节奏沿用退场的错峰，但放慢并用 backOut 过冲（0.8 → 冲过 1 → 落回），保证肉眼看得见。
  const animateEnter = !append && index < 40
  const replacing = !!replace && animateEnter
  const exitDelay = Math.min(index, listReplace.exit.maxItems) * listReplace.exit.stagger
  const enterDelay = exitDelay + listReplace.exit.duration + listReplace.enter.breathAfterExit
  // 老动画：退场沿用「这张卡原本的过渡规则」
  const baseTransition = append
    ? softIn
    : animateEnter
      ? { duration: listReplace.exit.duration, delay: exitDelay, ease: EASE_OUT_EXPO }
      : { duration: 0.15 }
  // 入场：换批时按「退场倒放 + 慢一点 + 过冲」来，其余情况与原来完全一致
  const enterTransition = replacing
    ? { duration: listReplace.enter.duration, delay: enterDelay, ease: listReplace.enter.ease }
    : baseTransition

  return (
    <motion.div
      ref={ref}
      data-card-key={item.key}
      layout={reduce ? false : 'position'}
      layoutDependency={index}
      initial={reduce ? false :
        append
          ? { opacity: 0.85, y: 8 }
          : replacing
            ? { opacity: 0, scale: listReplace.enter.fromScale } // 退场的反向：更小、透明 → 长大、显影
            : animateEnter
              ? { opacity: 0, y: 18, scale: 0.97 }
              : false
      }
      animate={{ opacity: 1, y: 0, scale: 1 }}
      exit={reduce ? undefined : { opacity: 0, scale: listReplace.exit.scale, transition: baseTransition }}
      transition={reduce ? { duration: 0 } : { ...enterTransition, layout: softIn }}
      whileHover={reduce || deleted ? undefined : { y: -4 }}
      style={{ contentVisibility: 'auto', containIntrinsicSize: 'auto 356px' } as React.CSSProperties}
      className={cn(
        'group relative overflow-hidden rounded-lg border bg-card shadow-[var(--shadow-card)] transition-colors',
        selectMode && 'rounded-tr-none',
        selected ? 'border-accent ring-2 ring-[var(--ring)]' : 'border-border'
      )}
    >
      {/* 封面 */}
      <div className={cn('@container relative aspect-[4/3] overflow-hidden bg-muted', (!deleted || selectMode) && 'cursor-pointer')}
        onClick={() => (selectMode ? onToggle(item) : !deleted && onPlay(item))}>
        <CoverImage
          // R-179：封面走缩略图；R-249：缩略图坏图回退原图，再失败用占位，避免裂图
          url={item.cover_url}
          candidates={item.cover_candidates}
          alt={item.title}
          className="h-full w-full object-cover transition-transform duration-500 ease-out motion-safe:group-hover:scale-[1.04]"
          placeholder={
            <div className="flex h-full w-full items-center justify-center bg-gradient-to-br from-muted to-accent-soft">
              <span className="text-xs text-muted-foreground">无封面</span>
            </div>
          }
        />

        {/* hover 播放按钮 */}
        {!selectMode && !deleted && !syncing && item.hasVideo && (
          <div className="absolute inset-0 flex items-center justify-center bg-black/0 opacity-0 transition-all duration-300 group-hover:bg-black/25 group-hover:opacity-100 max-md:opacity-100">
            <motion.span
              initial={false}
              className="flex h-11 w-11 items-center justify-center rounded-full bg-white/90 text-black shadow-lg"
            >
              <Play className="ml-0.5 h-5 w-5" fill="currentColor" />
            </motion.span>
          </div>
        )}

        {/* 角标行 */}
        <div className={cn(
          'absolute left-1 top-1 z-10 flex flex-wrap gap-0.5 @max-[190px]:[&>span]:px-0.5 @max-[190px]:[&>span]:py-0 @max-[190px]:[&>span]:gap-0.5',
          selectMode ? 'right-11' : 'right-1'
        )}>
          {item.kind === 'cloud' ? (
            <Badge variant="secondary" className="bg-black/45 text-white border-transparent backdrop-blur-sm">
              云端
            </Badge>
          ) : (
            <Badge variant="secondary" className="bg-black/45 text-white border-transparent backdrop-blur-sm">
              本地
            </Badge>
          )}
          {item.merged > 1 && (
            <Badge variant="secondary" className="bg-black/45 text-white border-transparent backdrop-blur-sm">
              <Layers className="h-3 w-3" /> {item.merged} 平台
            </Badge>
          )}
          {item.is_ad && <Badge variant="warning" className="backdrop-blur-sm">广告</Badge>}
        </div>

        {/* 多选框 */}
        {selectMode && (
          <div className="absolute right-0 top-0 z-20 flex h-11 w-11 items-center justify-center" onClick={(e) => e.stopPropagation()}>
            <Checkbox aria-label={`选择${item.title}`} checked={selected} onCheckedChange={() => onToggle(item)} className="border-white bg-black/45 after:absolute after:inset-0 data-[state=checked]:border-accent" />
          </div>
        )}

        {/* 操作即时反馈（拆分/删除等快操作） */}
        {busy && !task && (
          <div className="absolute inset-0 z-10 flex items-center justify-center bg-black/45 backdrop-blur-[2px]">
            <LoaderCircle className="h-6 w-6 animate-spin text-white" />
          </div>
        )}

        {/* 同步进度覆盖层 */}
        {task && syncing && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-1 bg-black/55 pt-6 text-white backdrop-blur-[2px] @max-[190px]:justify-end @max-[190px]:pb-1">
            <div className="flex items-center gap-1.5">
              <LoaderCircle className="h-4 w-4 animate-spin" />
              <span className="tnum text-xs md:text-[10px]">{Math.round(task.progress)}%</span>
            </div>
            <Progress value={task.progress} className="w-3/4 bg-white/20" />
            <span title={task.note} className="max-w-[95%] truncate text-xs md:text-[11px]">{task.note}</span>
          </div>
        )}
      </div>

      {/* 信息区 */}
      <div className={cn('wrap-anywhere', compact ? 'p-2' : 'p-3', (!deleted || selectMode) && 'cursor-pointer')}
        onClick={() => (selectMode ? onToggle(item) : !deleted && onOpen(item))}>
        {deleted && (
          <motion.div initial={reduce ? false : { opacity: 0.6 }} animate={{ opacity: 1 }} className="mb-1 space-y-1">
            <Badge variant="destructive">{item.deletion_state === 'partial' ? '部分已删除' : '已删除'}</Badge>
            {!!item.deleted_platforms?.length && (
              <div className="text-xs text-muted-foreground">已删除平台 · {item.deleted_platforms.map(p => platformName(p)).join('、')}</div>
            )}
          </motion.div>
        )}
        <p title={item.title} className="line-clamp-2 text-[13px] font-medium leading-snug">{item.title}</p>

        {/* R-260：逐平台 播放/点赞/收藏/评论/转发（桌面端表格）；接口没有的字段置灰「-」 */}
        {hasStatTable && (
          <div className="@container mt-2 hidden md:block">
            <div className={cn(
              'grid auto-cols-fr grid-cols-[42px_repeat(5,minmax(0,1fr))] items-center gap-x-0.5 gap-y-1 text-right text-[10px] leading-none',
              digits === 5 && '@max-[227px]:grid-flow-col @max-[227px]:grid-rows-6 @max-[227px]:grid-cols-[20px]',
              digits === 6 && '@max-[262px]:grid-flow-col @max-[262px]:grid-rows-6 @max-[262px]:grid-cols-[20px]',
              digits >= 7 && '@max-[297px]:grid-flow-col @max-[297px]:grid-rows-6 @max-[297px]:grid-cols-[20px]'
            )}>
              <span />
              {METRIC_COLS.map(m => (
                <span key={m.key} className="text-muted-foreground/60">{m.label}</span>
              ))}
              {statRows.map(row => (
                <div key={row.platform} className="contents">
                  <span className="flex items-center gap-1 text-muted-foreground">
                    <span className={cn('h-1.5 w-1.5 shrink-0 rounded-full', PLATFORM_DOT[row.platform] || 'bg-muted-foreground')} />
                    <span className="truncate">{platformName(row.platform)}</span>
                  </span>
                  {METRIC_COLS.map((m, i) => {
                    const text = row.values[i]
                    const retained = row.stat?.retained_fields?.includes(m.key)
                    return (
                      <span
                        key={m.key}
                        aria-label={`${platformName(row.platform)}${m.label}`}
                        title={retained ? '本次未更新' : undefined}
                        className={cn('tnum min-w-0', text === null ? 'text-muted-foreground/40' : 'text-foreground/80')}
                      >
                        {text === null
                          ? (row.stat?.unknown_fields ? '—' : '-')
                          : <span title={String(row.stat?.[m.key]) + (retained ? ' · 本次未更新' : '')}>{text}</span>}
                      </span>
                    )
                  })}
                </div>
              ))}
            </div>
          </div>
        )}

        {/* 聚合行：移动端始终展示；桌面端只在没有逐平台指标（本地素材等）时展示 */}
        <div className={cn('mt-2 flex flex-wrap items-center gap-x-1.5 gap-y-0.5', hasStatTable && 'md:hidden')}>
          {item.platforms.map((p) => (
            <Tooltip key={p} delayDuration={0}>
              <TooltipTrigger asChild>
                <span className={cn('h-2 w-2 rounded-full', PLATFORM_DOT[p] || 'bg-muted-foreground')} />
              </TooltipTrigger>
              <TooltipContent>{platformName(p)}</TooltipContent>
            </Tooltip>
          ))}
          {showPlays && <span className="tnum text-xs md:text-[11px] text-muted-foreground">▶ {fmtNum(plays)}</span>}
          {knownLikes.length > 0 && <span className="tnum text-xs md:text-[11px] text-muted-foreground">👍 {fmtNum(likes)}</span>}
        </div>

        {statRows.some((row) => row.stat?.retained_fields?.length) && (
          <p className="mt-1 text-xs text-muted-foreground">部分指标本次未更新</p>
        )}
        <div className="mt-1.5 flex flex-wrap items-center gap-1">
          {item.tags.slice(0, 3).map((t) => (
            <span key={t} className="min-w-0 max-w-full rounded-full bg-muted px-1.5 py-0.5 text-xs md:text-[10px] text-muted-foreground">
              {t}
            </span>
          ))}
          {item.tags.length > 3 && <span className="text-xs md:text-[10px] text-muted-foreground">+{item.tags.length - 3}</span>}
        </div>
        {/* R-269：发布时间单独一行、靠右 */}
        <div className="mt-1 flex justify-end">
          <span className="whitespace-nowrap text-xs md:text-[11px] text-muted-foreground">{fmtDate(item.date)}</span>
        </div>
      </div>

      {actionError && <p className="wrap-anywhere px-3 pb-2 text-xs text-destructive">{actionError}</p>}
      {task && !syncing && (
        <p role="status" className={cn('break-words px-3 pb-2 text-xs', task.failed || task.check ? 'text-destructive' : 'text-muted-foreground')}>
          {task.note}
        </p>
      )}
      {!selectMode && deleted && (
        <div className="flex justify-end border-t border-border p-2">
          <Button variant="outline" size="sm" className="pointer-coarse:min-h-11" disabled={!item.restore_version || checking} onClick={() => onDelete(item)}>
            {checking ? '正在核对…' : '恢复'}
          </Button>
        </div>
      )}
      {/* 操作行 */}
      {!selectMode && !deleted && (
        <div className="flex flex-wrap items-center gap-0.5 border-t border-border px-2 py-1.5 pointer-coarse:[&_button]:min-h-11 pointer-coarse:[&_button]:min-w-11">
          <Tooltip delayDuration={0}>
            <TooltipTrigger asChild>
              <button aria-label="数据同步" disabled={syncing || task?.check} onClick={() => onSync(item)} className="flex h-11 w-11 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground cursor-pointer max-md:flex-1 md:h-7 md:w-7">
                <RefreshCw className="h-3.5 w-3.5" />
              </button>
            </TooltipTrigger>
            <TooltipContent>数据同步</TooltipContent>
          </Tooltip>
          {task?.check ? (
            <Button variant="ghost" size="sm" onClick={() => onCheck?.(item.key)}>重新加载</Button>
          ) : !syncing && (
            <>
              {retryVideo && !item.hasVideo && <Button size="sm" variant="ghost" className="md:px-2" onClick={() => onSync(item, 'video')}>补下载</Button>}
              {retryCover && <Button size="sm" variant="ghost" className="md:px-2" onClick={() => onSync(item, 'cover')}>补封面</Button>}
            </>
          )}
          {item.kind === 'local' && item.tags_confirmed === false && (
            <Tooltip delayDuration={0}>
              <TooltipTrigger asChild>
                <button aria-label="确认标签" onClick={() => onConfirmTags(item)} className="flex h-11 w-11 items-center justify-center rounded-md text-warning transition-colors hover:bg-muted cursor-pointer max-md:flex-1 md:h-7 md:w-7">
                  <CheckCheck className="h-3.5 w-3.5" />
                </button>
              </TooltipTrigger>
              <TooltipContent>确认标签</TooltipContent>
            </Tooltip>
          )}
          {item.kind === 'cloud' && item.type === 'work' && item.merged > 1 && (
            <Tooltip delayDuration={0}>
              <TooltipTrigger asChild>
                <button aria-label="拆分合并" onClick={() => onSplit(item)} className="flex h-11 w-11 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground cursor-pointer max-md:flex-1 md:h-7 md:w-7">
                  <Split className="h-3.5 w-3.5" />
                </button>
              </TooltipTrigger>
              <TooltipContent>拆分合并</TooltipContent>
            </Tooltip>
          )}
          <span className="hidden flex-1 md:block" />
          <Tooltip delayDuration={0}>
            <TooltipTrigger asChild>
              <button aria-label="删除素材" onClick={() => onDelete(item)} className="flex h-11 w-11 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-[rgba(239,68,68,0.1)] hover:text-destructive cursor-pointer max-md:flex-1 md:h-7 md:w-7">
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </TooltipTrigger>
            <TooltipContent>删除</TooltipContent>
          </Tooltip>
        </div>
      )}
    </motion.div>
  )
})

/** popLayout 需要子元素可被 ref 量测（见上方说明），这里用 memo 包住 forwardRef 的结果 */
export const MaterialCard = memo(MaterialCardBase)
