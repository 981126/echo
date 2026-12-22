import { useEffect, useMemo, useReducer, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AnimatePresence, motion } from 'framer-motion'
import {
  Plus,
  RefreshCw,
  LoaderCircle,
  Users,
  Crown,
  Target,
  Trash2,
  Pencil,
  UserPlus,
  Wallet,
  Link2
} from 'lucide-react'
import { apiJson } from '@/api/client'
import { useActiveWork } from '@/hooks/use-active-work'
import { refreshCreatorData } from '@/hooks/use-events'
import { coverThumb } from '@/lib/covers'
import { platformName, fmtNum, fmtDate } from '@/lib/format'
import { listVariants, itemVariants } from '@/lib/motion'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { Skeleton } from '@/components/ui/skeleton'
import { Avatar, AvatarImage, AvatarFallback } from '@/components/ui/avatar'
import { Switch } from '@/components/ui/switch'
import { Select, SelectValue, SelectTrigger, SelectContent, SelectItem } from '@/components/ui/select'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from '@/components/ui/dialog'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { toast } from '@/components/ui/toaster'
import { restoreNeedsRetry, type CreatorMeta, type AccountMeta, type DouyinCredential, type SyncJob, type SyncSkipped } from './types'
import { AccountRow } from './account-row'
import { SyncProgressBar, SyncSkippedBar } from './sync-progress-bar'
import { PostsDialog } from './posts-dialog'
import { SyncDetails } from './sync-details'
import { TimelineCard } from '@/components/timeline-card'

interface CreatorForm {
  id: number
  kind: 'owner' | 'benchmark'
  name: string
  parent_id: number | null
  note: string
}

interface AccountForm {
  id: number
  creator_id: number
  platform: string
  nickname: string
  home_link: string
  platform_user_id: string
  cookie: string
  douyinEnabled?: boolean
  douyinCookie: string
  douyinStatus: DouyinCredential | null
}

interface SaveResult {
  id: number
  restored: boolean
  sync_task_id?: number | null
  sync_warning?: string
}

function restoreRequest(creatorId: number, accountId?: number | null, taskId?: number) {
  return { scope: 'daily', reason: 'restore', creator_id: creatorId, account_id: accountId ?? null, top_n: 7, retry_task_id: taskId }
}

const EMPTY_CREATOR: CreatorForm = { id: 0, kind: 'owner', name: '', parent_id: null, note: '' }
const EMPTY_ACCOUNT: AccountForm = { id: 0, creator_id: 0, platform: 'douyin', nickname: '', home_link: '', platform_user_id: '', cookie: '', douyinCookie: '', douyinStatus: null }

// R-219：完成/失败的同步条延迟消失——done 停留 8s、failed 停留 60s（含原因），超时淡出；
// 历史旧记录（超阈值）打开页面不误显示。后端时间是无时区尾缀的北京时间（core/timeutil），
// 浏览器不在 +08:00 时区时补偏移再比较，避免时区差导致条永不消失/立即消失。
const DONE_LINGER_MS = 8000
const FAILED_LINGER_MS = 60000

function jobAgeMs(job: SyncJob): number {
  const raw = job.finished_at || job.started_at
  if (!raw) return Number.POSITIVE_INFINITY
  const iso = raw.includes('T') ? raw : raw.replace(' ', 'T')
  const hasZone = /Z$|[+-]\d{2}:?\d{2}$/.test(iso)
  const t = new Date(hasZone ? iso : `${iso}+08:00`).getTime()
  return Number.isNaN(t) ? Number.POSITIVE_INFINITY : Date.now() - t
}

function visibleJob(job: SyncJob | null): SyncJob | null {
  if (!job) return null
  if (job.status === 'running' || job.status === 'pending' || restoreNeedsRetry(job)) return job
  return jobAgeMs(job) < (job.status === 'failed' ? FAILED_LINGER_MS : DONE_LINGER_MS) ? job : null
}

// R-171：CreatorBlock 必须定义在组件外部——定义在 CreatorsPage 内部会因每次渲染都是新组件类型，
// 导致 jobs 轮询更新时整块卡片被 remount，进度条反复播放进入动画（视觉上「消失又出现」）。
interface CreatorBlockHandlers {
  onSyncAll: () => void
  onSync: (body: Record<string, unknown>, msg?: string) => void
  onSwitch: (c: CreatorMeta) => void
  onBenchmarkToggle: (c: CreatorMeta, on: boolean) => void
  onDeleteCreator: (c: CreatorMeta) => void
  onEditCreator: (c: CreatorMeta) => void
  onAddAccount: (c: CreatorMeta) => void
  onAddBenchmark: (c: CreatorMeta) => void
  onEditAccount: (c: CreatorMeta, a: AccountMeta) => void
  onRemoveAccount: (a: AccountMeta) => void
  onPosts: (a: AccountMeta) => void
  onToggleEnabled: (a: AccountMeta, on: boolean) => void
}

function CreatorBlock({
  c,
  benchmark = false,
  job,
  running,
  syncingAll,
  skipped,
  h
}: {
  c: CreatorMeta
  benchmark?: boolean
  job: SyncJob | null
  running: boolean
  syncingAll: boolean
  skipped: SyncSkipped | null
  h: CreatorBlockHandlers
}) {
  const showProgress = visibleJob(job)
  return (
    <motion.div variants={itemVariants} className="space-y-2">
      <div className="flex flex-wrap items-center gap-2.5">
        <Avatar className="h-10 w-10">
          {c.avatar ? <AvatarImage src={coverThumb(c.avatar, 160)} alt={c.name} decoding="async" /> : null}
          <AvatarFallback>{c.name.slice(0, 1) || '博'}</AvatarFallback>
        </Avatar>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[15px] font-semibold">{c.name}</span>
            {benchmark ? (
              <Badge variant="secondary"><Target className="h-3 w-3" /> 对标</Badge>
            ) : c.is_current ? (
              <Badge><Crown className="h-3 w-3" /> 当前主博主</Badge>
            ) : (
              <Badge variant="secondary">主博主</Badge>
            )}
          </div>
          <div className="tnum text-xs md:text-[11px] text-muted-foreground">
            全网粉丝 {c.accounts.some((a) => !a.unknown_fields?.includes('followers')) ? fmtNum(c.followers_total) : '暂无'} · {c.account_count} 个账号
            {c.note ? ` · ${c.note}` : ''}
          </div>
        </div>
        <span className="flex-1" />
        <div className="flex flex-wrap items-center gap-1.5">
          {!benchmark && c.is_current && (
            <Button size="sm" variant="secondary" onClick={h.onSyncAll} disabled={syncingAll}>
              {syncingAll ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
              同步所有博主前7条
            </Button>
          )}
          <Button size="sm" variant="outline" disabled={running} onClick={() => h.onSync({ scope: 'daily', creator_id: c.id, top_n: 7 })}>
            {running ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
            同步
          </Button>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button size="sm" variant="outline" disabled={running} onClick={() => h.onSync({ scope: 'initial', creator_id: c.id }, '已入队全量同步，更新数据和封面，不下载视频')}>
                全量同步
              </Button>
            </TooltipTrigger>
            <TooltipContent>更新数据和封面，不下载视频</TooltipContent>
          </Tooltip>
          {!benchmark && !c.is_current && (
            <Button size="sm" variant="secondary" onClick={() => h.onSwitch(c)}>切换</Button>
          )}
          <Button size="sm" variant="ghost" onClick={() => h.onEditCreator(c)}>
            <Pencil className="h-3.5 w-3.5" />
          </Button>
          <Button size="sm" variant="ghost" onClick={() => h.onAddAccount(c)}>
            <Plus className="h-3.5 w-3.5" /> 账号
          </Button>
          {!benchmark && (
            <Button size="sm" variant="ghost" onClick={() => h.onAddBenchmark(c)}>
              <UserPlus className="h-3.5 w-3.5" /> 对标
            </Button>
          )}
          <Button size="sm" variant="ghost" className="text-destructive" aria-label="删除博主" onClick={() => h.onDeleteCreator(c)}>
            <Trash2 className="h-3.5 w-3.5" />
          </Button>
        </div>
      </div>

      {/* 对标开关 */}
      <div className="flex items-center justify-end gap-2">
        <span className="text-xs text-muted-foreground">{benchmark ? '恢复为独立主博主' : '对标博主'}</span>
        {/* R-218：开关视觉保持原尺寸，外层 44×44 热区（点空白处也能切换） */}
        <span
          className="flex h-11 w-11 cursor-pointer items-center justify-center md:h-auto md:w-auto"
          onClick={(e) => {
            if (e.target === e.currentTarget) h.onBenchmarkToggle(c, !benchmark)
          }}
        >
          <Switch checked={benchmark} onCheckedChange={(v) => h.onBenchmarkToggle(c, v)} aria-label={benchmark ? '恢复为独立主博主' : '设为对标博主'} />
        </span>
      </div>

      <AnimatePresence>
        {showProgress && job && <SyncProgressBar job={job} onRetry={() => h.onSync(restoreRequest(c.id, job.account_id, job.stats?.task_id), '已重新安排数据更新')} />}
      </AnimatePresence>
      <AnimatePresence>{!showProgress && skipped && <SyncSkippedBar reason={skipped.reason} />}</AnimatePresence>
      {(job || c.accounts.length > 0) && <SyncDetails creator={c} job={job?.creator_id ? job : null} />}

      <div className="space-y-2">
        <AnimatePresence>{c.accounts.map((a) => (
          <AccountRow
            key={a.id}
            account={a}
            syncing={running || a.sync_status === 'running'}
            onSync={(acc) => h.onSync({ scope: 'daily', account_id: acc.id, creator_id: c.id, top_n: 7 })}
            onPosts={h.onPosts}
            onEdit={(acc) => h.onEditAccount(c, acc)}
            onRemove={h.onRemoveAccount}
            onToggleEnabled={h.onToggleEnabled}
          />
        ))}</AnimatePresence>
        {!c.accounts.length && (
          <div className="rounded-lg border border-dashed border-border px-3 py-4 text-center text-xs text-muted-foreground">
            还没有账号，点「+ 账号」配置抖音/小红书/B站主页链接
          </div>
        )}
      </div>
    </motion.div>
  )
}

export default function CreatorsPage() {
  const qc = useQueryClient()
  const [creatorForm, setCreatorForm] = useState<CreatorForm | null>(null)
  const [accountForm, setAccountForm] = useState<AccountForm | null>(null)
  const [parsing, setParsing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [switchTo, setSwitchTo] = useState<CreatorMeta | null>(null)
  const [benchmarkToggle, setBenchmarkToggle] = useState<{ c: CreatorMeta; on: boolean } | null>(null)
  const [deleteCreator, setDeleteCreator] = useState<CreatorMeta | null>(null)
  const [deleteAccount, setDeleteAccount] = useState<AccountMeta | null>(null)
  const [postsAccount, setPostsAccount] = useState<AccountMeta | null>(null)
  const [showBudget, setShowBudget] = useState(false)
  const [budgetLimit, setBudgetLimit] = useState<number>(2000)
  const [sendingAll, setSyncingAll] = useState(false)
  const [submitting, setSubmitting] = useState<number[]>([])
  const [skippedAll, setSkippedAll] = useState<SyncSkipped[]>([])

  const creatorsQ = useQuery({ queryKey: ['creators', 'meta'], queryFn: () => apiJson<CreatorMeta[]>('/api/creators') })
  const currentQ = useQuery({
    queryKey: ['creators', 'current'],
    queryFn: () => apiJson<{ id: number | null; name: string; avatar?: string | null; followers_total: number }>('/api/creators/current')
  })
  const budgetQ = useQuery({
    queryKey: ['platform', 'budget'],
    queryFn: () => apiJson<{ limit: number; used: number; remaining: number }>('/api/platform/budget')
  })
  // R-219：拉最近全部状态任务（不再只筛 running），done/failed 条据此延迟淡出
  // R-243：有 running 任务时保持 4s 轮询；空闲降到 15s（sync.job SSE 事件仍会即时 invalidate）。
  const jobsQ = useQuery({
    queryKey: ['sync-jobs', 'recent'],
    queryFn: () => apiJson<{ items: SyncJob[] }>('/api/platform/jobs?limit=50'),
    refetchInterval: (query) =>
      (query.state.data?.items ?? []).some((j) => j.status === 'running') ? 4000 : 15_000
  })

  // 延迟淡出需要秒级重渲染：仅在存在窗口期内的 done/failed 条时开 1s 心跳，空闲零开销。
  // 每次渲染重算（不 memo）：条全部淡出后心跳自动停。
  const [, tick] = useReducer((n: number) => n + 1, 0)
  const hasLingering = (jobsQ.data?.items ?? []).some(
    (j) => j.status !== 'running' && jobAgeMs(j) < FAILED_LINGER_MS
  )
  useEffect(() => {
    if (!hasLingering) return
    const t = setInterval(tick, 1000)
    return () => clearInterval(t)
  }, [hasLingering])

  const creators = useMemo(() => creatorsQ.data ?? [], [creatorsQ.data])
  const owners = useMemo(() => creators.filter((c) => c.kind === 'owner'), [creators])
  const benchmarksOf = (c: CreatorMeta) => creators.filter((b) => b.kind === 'benchmark' && b.parent_id === c.id)
  const current = currentQ.data

  // SSE 中断时，最近任务轮询仍可刷新恢复后的数据。排队任务在 worker 启动前还没有同步记录。
  const { tasks, rescan } = useActiveWork()
  const syncing = tasks.filter(t => t.kind === 'platform_sync')
  const syncingAll = sendingAll || syncing.some(t => t.payload.scope === 'all_top15')
  const finishedRestores = useRef(new Set<number>())
  useEffect(() => {
    const finished = jobsQ.data?.items.filter((job) =>
      job.job_type === 'restore' && ['done', 'failed'].includes(job.status) && jobAgeMs(job) < FAILED_LINGER_MS
    ) ?? []
    if (finished.some((job) => !finishedRestores.current.has(job.id))) refreshCreatorData(qc)
    finishedRestores.current = new Set(finished.map((job) => job.id))
  }, [jobsQ.data, qc])

  // 优先显示运行中、排队的任务，恢复失败时保留重试入口。
  const jobFor = (c: CreatorMeta): SyncJob | null => {
    const jobs = (jobsQ.data?.items ?? []).filter((j) =>
      j.job_type !== 'single' && Number(j.creator_id) === c.id && (!j.account_id || c.accounts.some((a) => a.id === j.account_id))
    )
    const active = jobs.find((j) => j.status === 'running')
    if (active) return active
    const task = syncing.find((t) =>
      Number(t.payload.creator_id) === c.id && (!t.payload.account_id || c.accounts.some((a) => a.id === t.payload.account_id))
    )
    if (task) {
      const restore = task.payload.reason === 'restore'
      const note = restore ? '更新主页和最新 7 条作品' : '同步作品'
      return {
        id: task.id, status: task.status, scope: String(task.payload.scope || 'daily'), job_type: restore ? 'restore' : 'daily', message: '',
        progress_note: task.status === 'pending' ? note + '，排队中…' : task.note || '正在' + note + '…',
        progress_done: task.progress, progress_total: task.progress ? 100 : 0
      }
    }
    return jobs[0] ?? null
  }
  const runningCreators = new Set([
    ...(jobsQ.data?.items ?? []).filter((j) => j.status === 'running').map((j) => Number(j.creator_id)),
    ...syncing.map((t) => Number(t.payload.creator_id)),
    ...submitting
  ])
  // R-219：本轮 sync-all 被跳过的博主显示灰条；该博主真跑起来（有 running job）后移除
  const skipFor = (c: CreatorMeta): SyncSkipped | null => {
    const s = skippedAll.find((x) => x.creator_id === c.id)
    return s && !runningCreators.has(c.id) ? s : null
  }

  const reload = (clearInactive = false) => {
    refreshCreatorData(qc, clearInactive)
    qc.invalidateQueries({ queryKey: ['platform', 'budget'] })
  }

  // ---------- 博主 CRUD ----------
  async function saveCreator() {
    if (!creatorForm || saving) return
    setSaving(true)
    try {
      const body = { kind: creatorForm.kind, parent_id: creatorForm.parent_id, name: creatorForm.name, note: creatorForm.note }
      if (creatorForm.id) {
        await apiJson(`/api/creators/${creatorForm.id}`, { method: 'PATCH', body: JSON.stringify(body) })
      } else {
        await apiJson('/api/creators', { method: 'POST', body: JSON.stringify(body) })
      }
      toast.success('已保存')
      setCreatorForm(null)
      reload()
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setSaving(false)
    }
  }

  async function doSwitch() {
    if (!switchTo) return
    try {
      await apiJson(`/api/creators/${switchTo.id}/activate`, { method: 'POST' })
      toast.success(`已切换到「${switchTo.name}」，整套数据随之切换`)
      setSwitchTo(null)
      setSkippedAll([]) // R-219：切换主博主后旧批次的跳过提示不再适用
      // 切换主博主后不能让不再挂载的旧页面复用上一个身份的结果。
      qc.removeQueries({ type: 'inactive' })
      qc.invalidateQueries()
    } catch (e) {
      toast.error((e as Error).message)
    }
  }

  async function doBenchmarkToggle() {
    if (!benchmarkToggle) return
    const { c, on } = benchmarkToggle
    try {
      await apiJson(`/api/creators/${c.id}/benchmark`, { method: 'POST', body: JSON.stringify({ on }) })
      toast.success(on ? '已设为对标博主' : '已恢复为独立主博主')
      setBenchmarkToggle(null)
      reload(true)
    } catch (e) {
      toast.error((e as Error).message)
    }
  }

  async function doDelete() {
    if (deleting || (!deleteAccount && !deleteCreator)) return
    setDeleting(true)
    try {
      const path = deleteAccount ? `accounts/${deleteAccount.id}` : deleteCreator?.id
      await apiJson(`/api/creators/${path}`, { method: 'DELETE' })
      toast.success(deleteAccount ? '账号已隐藏' : '博主已隐藏')
      setDeleteCreator(null)
      setDeleteAccount(null)
      reload(true)
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setDeleting(false)
    }
  }

  // ---------- 账号 ----------
  async function saveAccount() {
    if (!accountForm || saving || parsing) return
    const form = accountForm
    const cookie = form.douyinCookie.trim()
    const changed = form.douyinEnabled != null && form.douyinEnabled !== (form.douyinStatus?.enabled ?? false)
    const credential = form.platform === 'douyin' && (cookie || changed)
      ? { cookie: cookie || undefined, enabled: form.douyinEnabled ?? true }
      : undefined
    if (credential?.enabled && !cookie && !form.douyinStatus?.has_cookie) {
      toast.error('请先粘贴抖音创作者 Cookie 后再开启创作者数据')
      return
    }
    const body = {
      platform: form.platform,
      nickname: form.nickname.trim(),
      home_link: form.home_link.trim(),
      platform_user_id: form.platform_user_id.trim(),
      extra_config: form.platform === 'bilibili' && form.cookie ? { cookie: form.cookie } : {},
      douyin_credential: form.id ? undefined : credential
    }
    setSaving(true)
    try {
      if (form.id) {
        const original = creators.find((c) => c.id === form.creator_id)?.accounts.find((a) => a.id === form.id)
        await apiJson(`/api/creators/accounts/${form.id}`, {
          method: 'PATCH',
          body: JSON.stringify({ ...body, enabled: original?.enabled, sync_frequency: original?.sync_frequency })
        })
        if (credential) {
          await apiJson(`/api/creators/accounts/${form.id}/douyin-credential`, {
            method: 'PUT', body: JSON.stringify(credential)
          })
        }
        toast.success('账号已保存')
      } else {
        // 首账号与博主一起提交。返回的 ID 可能是历史记录，不预建空博主。
        const url = creatorForm ? '/api/creators' : `/api/creators/${form.creator_id}/accounts`
        const payload = creatorForm ? {
          name: creatorForm.name, note: creatorForm.note, kind: creatorForm.kind, parent_id: creatorForm.parent_id, account: body
        } : body
        const saved = await apiJson<SaveResult>(url, { method: 'POST', body: JSON.stringify(payload) })
        toast.success(saved.restored ? '已恢复历史数据' : '账号已保存', {
          description: saved.sync_task_id ? '正在更新主页和最新 7 条作品数据' : undefined
        })
        if (saved.sync_warning) {
          const retry = creatorForm ? restoreRequest(saved.id) : restoreRequest(form.creator_id, saved.id)
          toast.warning(saved.sync_warning, {
            action: saved.sync_warning.includes('数据未更新，请重试')
              ? { label: '重试', onClick: () => runSync(retry) }
              : undefined
          })
        }
        if (saved.sync_task_id) {
          void rescan()
          qc.invalidateQueries({ queryKey: ['sync-jobs'] })
        }
      }
      setAccountForm(null)
      setCreatorForm(null)
      reload(true)
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setSaving(false)
    }
  }

  async function parseLink() {
    if (!accountForm?.home_link) return
    setParsing(true)
    try {
      const r = await apiJson<{ platform_user_id: string; nickname?: string }>('/api/creators/parse-link', {
        method: 'POST',
        body: JSON.stringify({ platform: accountForm.platform, home_link: accountForm.home_link })
      })
      setAccountForm((current) => current === accountForm
        ? { ...current, platform_user_id: r.platform_user_id, nickname: current.nickname || r.nickname || '' }
        : current)
      toast.success('解析成功')
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setParsing(false)
    }
  }

  async function toggleEnabled(a: AccountMeta, on: boolean) {
    try {
      await apiJson(`/api/creators/accounts/${a.id}/enabled`, { method: 'POST', body: JSON.stringify({ enabled: on }) })
      reload()
    } catch (e) {
      toast.error((e as Error).message)
    }
  }

  // ---------- 同步 ----------
  async function runSync(body: Record<string, unknown>, msg = '已入队同步任务') {
    const cid = Number(body.creator_id)
    setSubmitting(prev => [...prev, cid])
    try {
      await apiJson('/api/platform/sync', { method: 'POST', body: JSON.stringify(body) })
      toast.success(msg)
      await rescan()
      // R-219：手动重试即清掉该博主的「本轮跳过」提示
      if (Number.isFinite(cid) && cid > 0) setSkippedAll((prev) => prev.filter((s) => s.creator_id !== cid))
      qc.invalidateQueries({ queryKey: ['sync-jobs'] })
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setSubmitting(prev => prev.filter(id => id !== cid))
    }
  }

  async function syncAll() {
    setSyncingAll(true)
    try {
      const r = await apiJson<{ creator_count: number; skipped?: SyncSkipped[] }>('/api/platform/sync-all', { method: 'POST' })
      // R-219：跳过者落为卡片下的灰条（而不是只弹一次 toast）
      setSkippedAll(r.skipped ?? [])
      await rescan()
      toast.success(
        `已为 ${r.creator_count} 个博主入队同步${
          r.skipped?.length ? `（跳过：${r.skipped.map((s) => `${s.name}(${s.reason})`).join('、')}）` : ''
        }`
      )
      qc.invalidateQueries({ queryKey: ['sync-jobs'] })
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setSyncingAll(false)
    }
  }

  async function saveBudget() {
    try {
      await apiJson('/api/platform/budget', { method: 'PUT', body: JSON.stringify({ limit: Number(budgetLimit) }) })
      toast.success('预算已更新')
      setShowBudget(false)
      qc.invalidateQueries({ queryKey: ['platform', 'budget'] })
    } catch (e) {
      toast.error((e as Error).message)
    }
  }

  // ---------- 渲染 ----------
  const douyinEnabled = accountForm?.douyinEnabled ?? !!accountForm?.douyinCookie.trim()
  const handlers: CreatorBlockHandlers = {
    onSyncAll: syncAll,
    onSync: runSync,
    onSwitch: setSwitchTo,
    onBenchmarkToggle: (c, on) => setBenchmarkToggle({ c, on }),
    onDeleteCreator: (c) => {
      if (c.kind === 'owner' && owners.length === 1) toast.error('至少保留一位主博主')
      else if (c.is_current) toast.error('请先切换到其他主博主再删除')
      else setDeleteCreator(c)
    },
    onEditCreator: (c) => setCreatorForm({ id: c.id, kind: c.kind, name: c.name, parent_id: c.parent_id ?? null, note: c.note || '' }),
    onAddAccount: (c) => setAccountForm({ ...EMPTY_ACCOUNT, creator_id: c.id }),
    onAddBenchmark: (c) => setCreatorForm({ ...EMPTY_CREATOR, kind: 'benchmark', parent_id: c.id }),
    onEditAccount: (c, acc) =>
      setAccountForm({
        id: acc.id,
        creator_id: c.id,
        platform: acc.platform,
        nickname: acc.nickname,
        home_link: acc.home_link,
        platform_user_id: acc.platform_user_id,
        cookie: (acc.extra_config?.cookie as string) || '',
        douyinEnabled: acc.douyin_credential?.enabled ?? false,
        douyinCookie: '',
        douyinStatus: acc.douyin_credential ?? null
      }),
    onRemoveAccount: setDeleteAccount,
    onPosts: setPostsAccount,
    onToggleEnabled: toggleEnabled
  }

  return (
    <motion.div variants={listVariants} initial="initial" animate="animate" className="space-y-4">
      {/* 时间线（R-193：从主页移到这里的最上面） */}
      <TimelineCard />

      {/* 顶部条 */}
      <motion.div variants={itemVariants}>
        <Card>
          <CardContent className="flex flex-wrap items-center gap-3 py-3">
            <span className="text-xs text-muted-foreground">当前主博主：</span>
            {current?.id ? (
              <span className="flex min-w-0 max-w-full items-center gap-2 rounded-full bg-accent-soft py-1 pl-1 pr-3">
                <Avatar className="h-6 w-6">
                  {current.avatar ? <AvatarImage src={coverThumb(current.avatar, 160)} alt="" decoding="async" /> : null}
                  <AvatarFallback className="text-xs md:text-[10px]">{current.name.slice(0, 1)}</AvatarFallback>
                </Avatar>
                <b className="max-w-full truncate text-[13px]">{current.name}</b>
                <span className="tnum shrink-0 text-xs text-muted-foreground">全网粉丝 {fmtNum(current.followers_total)}</span>
              </span>
            ) : (
              <Badge variant="warning">未创建</Badge>
            )}
            <Button size="sm" variant="secondary" onClick={() => setCreatorForm({ ...EMPTY_CREATOR })}>
              <Plus className="h-3.5 w-3.5" /> 新建主博主
            </Button>
            <span className="flex-1" />
            <Tooltip delayDuration={0}>
              <TooltipTrigger asChild>
                <button onClick={() => { setBudgetLimit(budgetQ.data?.limit ?? 2000); setShowBudget(true) }} className="tnum flex cursor-pointer items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
                  <Wallet className="h-3.5 w-3.5" /> 预算 {budgetQ.data?.used ?? 0}/{budgetQ.data?.limit ?? '—'}
                </button>
              </TooltipTrigger>
              <TooltipContent>TikHub 每日请求预算（点击调整）</TooltipContent>
            </Tooltip>
            <Button size="sm" variant="ghost" onClick={() => reload()}>
              <RefreshCw className="h-3.5 w-3.5" /> 刷新
            </Button>
          </CardContent>
        </Card>
      </motion.div>

      {/* 博主卡片 */}
      {creatorsQ.isLoading ? (
        <div className="space-y-3">
          {Array.from({ length: 2 }).map((_, i) => (
            <Skeleton key={i} className="h-40 w-full" />
          ))}
        </div>
      ) : !owners.length ? (
        <Card>
          <CardContent className="flex h-40 flex-col items-center justify-center gap-3 text-sm text-muted-foreground">
            <Users className="h-6 w-6" />
            还没有博主。先点「新建主博主」创建你自己的账号，再配置抖音/小红书/B站账号。
          </CardContent>
        </Card>
      ) : (
        <AnimatePresence>{owners.map((c) => (
          <motion.div key={c.id} variants={itemVariants} layout="position" exit={{ opacity: 0, height: 0, transition: { duration: 0.2 } }}>
            <Card className={c.is_current ? 'border-accent/50' : ''}>
              <CardContent className="space-y-4 py-4">
                <CreatorBlock c={c} job={jobFor(c)} running={runningCreators.has(c.id)} syncingAll={syncingAll} skipped={skipFor(c)} h={handlers} />
                <AnimatePresence>{benchmarksOf(c).map((bm) => (
                  <motion.div key={bm.id} layout="position" exit={{ opacity: 0, height: 0, transition: { duration: 0.2 } }} className="ml-2 border-l-2 border-border pl-2 md:ml-4 md:pl-4">
                    <CreatorBlock c={bm} benchmark job={jobFor(bm)} running={runningCreators.has(bm.id)} syncingAll={syncingAll} skipped={skipFor(bm)} h={handlers} />
                  </motion.div>
                ))}</AnimatePresence>
              </CardContent>
            </Card>
          </motion.div>
        ))}</AnimatePresence>
      )}

      {/* 博主表单 */}
      <Dialog open={!!creatorForm && !accountForm} onOpenChange={(v) => !v && !saving && setCreatorForm(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{creatorForm?.id ? '编辑博主' : creatorForm?.kind === 'benchmark' ? '新建对标博主' : '新建主博主'}</DialogTitle>
            {!creatorForm?.id && <DialogDescription>找回历史数据请继续配置账号。仅保存博主不会按名称匹配。</DialogDescription>}
          </DialogHeader>
          {creatorForm && (
            <div className="space-y-3">
              {creatorForm.kind === 'benchmark' && !creatorForm.parent_id && (
                <div>
                  <label className="mb-1.5 block text-xs font-medium text-muted-foreground">所属主博主</label>
                  <Select value={String(creatorForm.parent_id ?? '')} onValueChange={(v) => setCreatorForm({ ...creatorForm, parent_id: Number(v) })}>
                    <SelectTrigger><SelectValue placeholder="选择主博主" /></SelectTrigger>
                    <SelectContent>
                      {owners.map((o) => (
                        <SelectItem key={o.id} value={String(o.id)}>{o.name}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              )}
              <div>
                <label className="mb-1.5 block text-xs font-medium text-muted-foreground">名称</label>
                <Input value={creatorForm.name} onChange={(e) => setCreatorForm({ ...creatorForm, name: e.target.value })} placeholder="博主名称" />
              </div>
              <div>
                <label className="mb-1.5 block text-xs font-medium text-muted-foreground">备注</label>
                <Textarea rows={3} value={creatorForm.note} onChange={(e) => setCreatorForm({ ...creatorForm, note: e.target.value })} placeholder="可选" />
              </div>
              <div className="flex flex-wrap justify-end gap-2">
                <Button variant="ghost" size="sm" disabled={saving} onClick={() => setCreatorForm(null)}>取消</Button>
                <Button size="sm" variant={creatorForm.id ? 'default' : 'outline'} onClick={saveCreator} disabled={saving || !creatorForm.name.trim()}>
                  {saving && <LoaderCircle className="h-3.5 w-3.5 animate-spin" />}
                  {creatorForm.id ? '保存' : '仅保存博主'}
                </Button>
                {!creatorForm.id && (
                  <Button size="sm" disabled={saving || !creatorForm.name.trim()} onClick={() => setAccountForm({ ...EMPTY_ACCOUNT })}>
                    下一步，配置账号
                  </Button>
                )}
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* 账号表单 */}
      <Dialog open={accountForm !== null} onOpenChange={(v) => {
        if (!v && !saving) {
          setCreatorForm(null)
          setAccountForm(null)
        }
      }}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{accountForm?.id ? '编辑账号' : '配置账号'}</DialogTitle>
            <DialogDescription>
              {creatorForm && `为「${creatorForm.name}」配置账号。`}填主页链接后点「解析」，或直接填写平台用户 ID。
              {!accountForm?.id && '匹配原身份后会复用历史数据。'}
            </DialogDescription>
          </DialogHeader>
          {accountForm && (
            <div className="space-y-3">
              <div>
                <label className="mb-1.5 block text-xs font-medium text-muted-foreground">平台</label>
                <Select value={accountForm.platform} onValueChange={(v) => setAccountForm({ ...EMPTY_ACCOUNT, creator_id: accountForm.creator_id, platform: v })} disabled={!!accountForm.id || saving}>
                  <SelectTrigger><SelectValue /></SelectTrigger>
                  <SelectContent>
                    {['douyin', 'xiaohongshu', 'bilibili'].map((p) => (
                      <SelectItem key={p} value={p}>{platformName(p)}</SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div>
                <label className="mb-1.5 block text-xs font-medium text-muted-foreground">主页链接</label>
                <div className="flex gap-2">
                  <Input className="min-w-0 flex-1" value={accountForm.home_link} onChange={(e) => setAccountForm({ ...accountForm, home_link: e.target.value })} placeholder="粘贴主页分享链接" />
                  <Button variant="outline" size="sm" onClick={parseLink} disabled={parsing || !accountForm.home_link}>
                    {parsing ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Link2 className="h-3.5 w-3.5" />}
                    解析
                  </Button>
                </div>
              </div>
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <div>
                  <label className="mb-1.5 block text-xs font-medium text-muted-foreground">昵称</label>
                  <Input value={accountForm.nickname} onChange={(e) => setAccountForm({ ...accountForm, nickname: e.target.value })} />
                </div>
                <div>
                  <label className="mb-1.5 block text-xs font-medium text-muted-foreground">平台用户 ID（可自动解析）</label>
                  <Input aria-label="平台用户 ID" value={accountForm.platform_user_id} onChange={(e) => setAccountForm({ ...accountForm, platform_user_id: e.target.value })} />
                </div>
              </div>
              {accountForm.platform === 'bilibili' && (
                <div>
                  <label className="mb-1.5 block text-xs font-medium text-muted-foreground">B站 Cookie（可选，yt-dlp 兜底下载用）</label>
                  <Textarea rows={2} value={accountForm.cookie} onChange={(e) => setAccountForm({ ...accountForm, cookie: e.target.value })} />
                </div>
              )}
              {accountForm.platform === 'douyin' && (
                <div className="space-y-2 rounded-lg border border-border bg-muted/40 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <div className="text-xs font-medium">启用创作者中心数据</div>
                      <p className="mt-0.5 text-xs md:text-[11px] text-muted-foreground">
                        {accountForm.id ? '开启且 Cookie 有效时，账号数据走抖音创作者中心；关闭则使用公开接口' : '无需授权即可找回账号。留空时保留原授权，新账号使用公开数据。'}
                      </p>
                    </div>
                    <span
                      className="flex h-11 w-11 shrink-0 cursor-pointer items-center justify-center"
                      onClick={(e) => {
                        if (e.target === e.currentTarget) setAccountForm({ ...accountForm, douyinEnabled: !douyinEnabled })
                      }}
                    >
                      <Switch checked={douyinEnabled} onCheckedChange={(v: boolean) => setAccountForm({ ...accountForm, douyinEnabled: v })} aria-label="启用创作者中心数据" />
                    </span>
                  </div>
                  <div>
                    <label className="mb-1.5 block text-xs font-medium text-muted-foreground">抖音创作者 Cookie（不回显，留空表示不修改）</label>
                    <Textarea
                      rows={3}
                      value={accountForm.douyinCookie}
                      onChange={(e) => setAccountForm({ ...accountForm, douyinCookie: e.target.value })}
                      placeholder="粘贴 creator.douyin.com 的完整 Cookie（含 sessionid/sid_tt）"
                      className="font-mono text-xs md:text-[11px]"
                    />
                  </div>
                  {accountForm.douyinStatus && (
                    <p className="text-xs md:text-[11px] text-muted-foreground">
                      当前状态：{accountForm.douyinStatus.status_label}
                      {accountForm.douyinStatus.last_success_at ? ` · 最近成功 ${fmtDate(accountForm.douyinStatus.last_success_at)}` : ''}
                      {accountForm.douyinStatus.last_error ? <span className="block text-destructive">{accountForm.douyinStatus.last_error}</span> : null}
                    </p>
                  )}
                </div>
              )}
              <div className="flex flex-wrap justify-end gap-2">
                <Button variant="ghost" size="sm" disabled={saving} onClick={() => setAccountForm(null)}>
                  {creatorForm ? '上一步' : '取消'}
                </Button>
                <Button size="sm" onClick={saveAccount} disabled={saving || parsing || (!accountForm.platform_user_id.trim() && !accountForm.home_link.trim())}>
                  {saving && <LoaderCircle className="h-3.5 w-3.5 animate-spin" />}
                  保存
                </Button>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* 预算 */}
      <Dialog open={showBudget} onOpenChange={setShowBudget}>
        <DialogContent className="w-[min(420px,92vw)]">
          <DialogHeader>
            <DialogTitle>TikHub 每日请求预算</DialogTitle>
            <DialogDescription>超出预算后当日同步自动停止，防止额度透支</DialogDescription>
          </DialogHeader>
          <div className="flex flex-wrap items-center gap-2">
            <Input className="min-w-0 flex-1" type="number" min={1} value={budgetLimit} onChange={(e) => setBudgetLimit(Number(e.target.value))} />
            <Button size="sm" onClick={saveBudget}>保存</Button>
          </div>
          <p className="tnum text-xs text-muted-foreground">今日已用 {budgetQ.data?.used ?? 0} · 剩余 {budgetQ.data?.remaining ?? '—'}</p>
        </DialogContent>
      </Dialog>

      {/* 确认弹窗 */}
      <ConfirmDialog
        open={switchTo !== null}
        onOpenChange={(v) => !v && setSwitchTo(null)}
        title={`切换到「${switchTo?.name}」？`}
        description="选题/素材库/脚本/人设等整套数据都会切换到该博主"
        confirmText="切换"
        onConfirm={doSwitch}
      />
      <ConfirmDialog
        open={benchmarkToggle !== null}
        onOpenChange={(v) => !v && setBenchmarkToggle(null)}
        title={benchmarkToggle?.on ? '设为对标博主？' : '恢复为独立主博主？'}
        description={benchmarkToggle?.on ? '将挂到当前主博主下参与每日对标同步' : '将不再参与对标同步'}
        confirmText="确认"
        onConfirm={doBenchmarkToggle}
      />
      <ConfirmDialog
        open={deleteCreator !== null}
        onOpenChange={(v) => !v && !deleting && setDeleteCreator(null)}
        title={`删除博主「${deleteCreator?.name}」？`}
        description={deleteCreator?.kind === 'owner'
          ? '将隐藏该主博主、名下账号、对标博主和对应素材，停止自动同步。重新配置同一账号可复用历史数据。'
          : '将隐藏该对标博主、名下账号和对应素材，停止同步和对标。在原主博主下重新配置同一账号可复用历史数据。'}
        confirmText="删除"
        destructive
        loading={deleting}
        onConfirm={doDelete}
      />
      <ConfirmDialog
        open={deleteAccount !== null}
        onOpenChange={(v) => !v && !deleting && setDeleteAccount(null)}
        title={`删除账号「${deleteAccount?.nickname || platformName(deleteAccount?.platform || '')}」？`}
        confirmText="删除"
        destructive
        description="只隐藏该平台账号和对应作品，停止该账号的自动同步。其他平台不受影响。在原博主下重新配置同一账号可复用历史数据。"
        loading={deleting}
        onConfirm={doDelete}
      />

      <PostsDialog account={postsAccount} open={postsAccount !== null} onOpenChange={(v) => !v && setPostsAccount(null)} />
    </motion.div>
  )
}
