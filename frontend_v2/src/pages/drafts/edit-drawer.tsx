import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import type { Editor } from '@tiptap/react'
import { AnimatePresence, motion, MotionConfig } from 'framer-motion'
import {
  Save,
  BadgeCheck,
  X,
  LoaderCircle,
  Stethoscope,
  Recycle,
  Eye,
  Pencil,
  RotateCcw,
  CloudOff,
  Captions,
  Sparkles,
  Maximize2
} from 'lucide-react'
import MarkdownIt from 'markdown-it'
import { apiJson } from '@/api/client'
import { cn } from '@/lib/utils'
import { fmtDate, fmtTime } from '@/lib/format'
import { Drawer, DrawerHeader, DrawerTitle, DrawerBody, DrawerFooter } from '@/components/ui/drawer'
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { Badge } from '@/components/ui/badge'
import { Select, SelectValue, SelectTrigger, SelectContent, SelectItem } from '@/components/ui/select'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { toast } from '@/components/ui/toaster'
import { ScriptEditor } from './script-editor'
import { FocusWriter } from './focus-writer'
import { scriptDuration, spokenLengthLabel } from '../prompter/prompter-text'
import { DraftMetaForm } from './draft-meta-form'
import { SaveStatus } from './draft-save-status'
import { ErrorBoundary } from '@/components/ui/error-boundary'
import { GenerationRunPanels, type GenerationRun, type ReviewEdit, type ReworkOptions, type ScriptCandidate } from './generation-run-panels'
import { createAutoSaver, draftFingerprint, type AutoSaveStatus } from './autosave'
import { createDraftCopies, type LocalDraftCopy } from './local-copy'
import { DraftConflict } from './draft-conflict'
import { editSnapshot, revisionHeaders, PublishRevision } from './draft-revision'
import { operationOwner } from '@/api/operations'
import { DraftHistory } from './draft-history'
import type { SourceQuote } from './history'
import type { ReadingPosition } from './history-reading'
import { buildDiff } from './diff'
import { softIn } from '@/lib/motion'
import {
  VERSION_SOURCE,
  aiKindLabel,
  discussionModelInfo,
  type DebateState,
  type Draft,
  type DraftVersion,
  type VideoOpt
} from './types'
import { ThinkingDots } from '@/components/ui/thinking-dots'

const md = new MarkdownIt({ html: false, linkify: true })

// R-243：类型/空稿常量已抽到 `./edit-state`（列表页只依赖该文件，不再静态拉起本编辑器）；
// 这里 re-export 保持既有 import 兼容（autosave/local-copy/测试等）。
export type { DraftEditState } from './edit-state'
export { EMPTY_DRAFT } from './edit-state'
import type { DraftEditState } from './edit-state'

interface CheckInfo {
  ok: boolean
  issues: string[]
}

/** R-243：关联素材下拉的模块级缓存（60s）——同一浏览器标签内多次开抽屉只拉一次；
 *  失败不写缓存，下次打开照旧重试；语义仍等价于"打开时取一次列表"。 */
const VIDEO_OPTIONS_TTL = 60_000
let videoOptionsCache: { at: number; items: VideoOpt[] } | null = null

function loadVideoOptions(): Promise<VideoOpt[]> {
  if (videoOptionsCache && Date.now() - videoOptionsCache.at < VIDEO_OPTIONS_TTL) {
    return Promise.resolve(videoOptionsCache.items)
  }
  return apiJson<{ items: VideoOpt[] }>('/api/videos?limit=500').then((r) => {
    videoOptionsCache = { at: Date.now(), items: r.items ?? [] }
    return videoOptionsCache.items
  })
}

/** R-173：`/api/drafts/{id}/debate-status` 返回（status 为老字段=人类可读文案） */
interface DebateStatusRow {
  status?: string | null
  state?: 'running' | 'failed' | null
  kind?: string
  note?: string
  actor?: string
  phase?: string
  round?: number | null
  rounds?: number | null
}

function toDebateState(row: DebateStatusRow): DebateState | null {
  if (!row.state) return null
  return {
    state: row.state,
    kind: row.kind || '',
    note: row.note || row.status || '',
    actor: row.actor || '',
    phase: row.phase || '',
    round: row.round ?? null,
    rounds: row.rounds ?? null
  }
}

function generating(run?: GenerationRun | null): boolean {
  return run?.status === 'running' || run?.status === 'queued'
}

export function DraftEditDrawer({
  draft,
  state,
  setState,
  sourceRef,
  open,
  onClose,
  onSaved,
  onCreated,
  onDiscardEmpty
}: {
  draft: Draft | null // null = 新建（本地空白稿）
  state: DraftEditState
  setState: (s: DraftEditState) => void
  sourceRef?: Draft['source_ref']
  open: boolean
  onClose: () => void
  onSaved: () => void
  onCreated: (id: number) => void
  /** R-212：自动保存建出的稿被清空 → 让页面把它逻辑删除（不留空卡片） */
  onDiscardEmpty: (id: number, revision: string) => void
}) {
  const navigate = useNavigate()
  const [saving, setSaving] = useState(false)
  const [finalizing, setFinalizing] = useState(false)
  const [prompterOpening, setPrompterOpening] = useState(false)
  const [preview, setPreview] = useState(false)
  const [checkInfo, setCheckInfo] = useState<CheckInfo | null>(null)
  const [reworking, setReworking] = useState(false)
  // R-173：讨论状态来自服务端（谁都能发起：抽屉里的【讨论】、素材库洗稿、回炉、AI 生成）
  const [debate, setDebate] = useState<DebateState | null>(null)
  const sawRunningRef = useRef(false) // 轮询里确认过 running（用于收尾判定，避免启动瞬间的空状态误判完成）
  const startedAtRef = useRef(0) // 自己点【讨论】的时间（乐观 running 的兜底）
  const reviewedText = useRef('')
  const editingAtStart = useRef('')
  const editorRef = useRef<Editor | null>(null)
  const [generationRun, setGenerationRun] = useState<GenerationRun | null>(null)
  const client = useQueryClient()
  const [editing, setEditing] = useState(false)
  const pendingReview = useRef<number | null>(null)
  const [editConflict, setEditConflict] = useState('')
  const [undo, setUndo] = useState<{ before: DraftEditState; after: DraftEditState } | null>(null)
  const working = generationRun?.draft_id === state.id && generating(generationRun)
  const discussing = debate?.state === 'running' || working
  const duration = useMemo(() => scriptDuration(state.script), [state.script])
  const progress = working && generationRun?.stage === 'expand' && generationRun.duration
    ? `正在补写 · 初稿 ${generationRun.duration.chars} 字，还差 ${generationRun.duration.missing_chars} 字`
    : (working && generationRun?.stage_label) || debate?.note || 'AI 处理中…'
  const [versions, setVersions] = useState<DraftVersion[]>([])
  const [cmpLeft, setCmpLeft] = useState('')
  const [cmpRight, setCmpRight] = useState('')
  const [viewVer, setViewVer] = useState<DraftVersion | null>(null)
  const [rollingBack, setRollingBack] = useState(0)
  const [videos, setVideos] = useState<VideoOpt[]>([])
  // R-224：AI 生成标题/封面字/素材标签的候选列表与任务态
  const [titleOptions, setTitleOptions] = useState<string[]>([])
  const [coverTextOptions, setCoverTextOptions] = useState<string[]>([])
  const [tagOptions, setTagOptions] = useState<string[]>([])
  const [suggesting, setSuggesting] = useState(false)
  const [suggestTaskId, setSuggestTaskId] = useState<number | null>(null)
  const [tab, setTab] = useState('edit')
  // R-278：沉浸写作（新建空白稿默认进，已有草稿由「专注写作」按钮 / ⌘⇧F 进入）
  const [focus, setFocus] = useState(false)
  const [historyKey, setHistoryKey] = useState<string>()
  const readingKey = useRef<string | undefined>(undefined)
  useLayoutEffect(() => {
    readingKey.current = tab === 'thinking' ? historyKey : undefined
  }, [tab, historyKey])
  const [unavailable, setUnavailable] = useState(false)
  const tabsRef = useRef<HTMLDivElement>(null)
  const tabScroll = useRef<Record<string, number>>({})
  const historyScroll = useRef<Record<string, ReadingPosition>>({})
  function selectTab(next: string) {
    const body = tabsRef.current?.parentElement
    if (body) tabScroll.current[tab] = body.scrollTop
    setTab(next)
  }
  useLayoutEffect(() => {
    const body = tabsRef.current?.parentElement
    if (body) body.scrollTop = tabScroll.current[tab] ?? 0
  }, [tab])

  // R-212/R-224：新建与已有草稿都在有改动时实时保存
  const [autoStatus, setAutoStatus] = useState<AutoSaveStatus>('idle')
  const [autoSavedAt, setAutoSavedAt] = useState<Date | null>(null)
  const [autoAttempt, setAutoAttempt] = useState(0) // R-213：离线重试次数
  const [localCopy, setLocalCopy] = useState<LocalDraftCopy | null>(null) // R-213：未同步的本地副本（提示条）
  // 常驻挂载的组件：回调与最新内容都走 ref，保存器只建一次也不会读到陈旧闭包
  const latestRef = useRef(state)
  const onCreatedRef = useRef(onCreated)
  const onDiscardEmptyRef = useRef(onDiscardEmpty)
  const onCloseRef = useRef(onClose)
  const [conflicted, setConflicted] = useState(false)
  const [latestDraft, setLatestDraft] = useState<Draft | null>(null)
  const [lookup, setLookup] = useState(0)
  const copies = useRef<ReturnType<typeof createDraftCopies> | null>(null)
  const owner = useRef(0)
  const session = useRef(0)
  const reportConflict = (error: unknown) => {
    if ([403, 404].includes((error as { status: number }).status)) setUnavailable(true)
    else {
      setConflicted(true)
      setLatestDraft(null)
      setLookup(n => n + 1)
      setAutoStatus('conflict')
    }
  }
  useEffect(() => {
    latestRef.current = state
    onCreatedRef.current = onCreated
    onDiscardEmptyRef.current = onDiscardEmpty
    onCloseRef.current = onClose
  })
  const autoSaver = useMemo(
    () =>
      createAutoSaver({
        read: () => latestRef.current,
        create: (body, operation) => apiJson<Draft>('/api/drafts', {
          method: 'POST', headers: { 'Idempotency-Key': operation, ...(owner.current ? { 'X-Expected-Creator-Id': String(owner.current) } : {}) },
          body: JSON.stringify(body)
        }),
        update: (draftId, body, revision, operation) =>
          apiJson<Draft>(`/api/drafts/${draftId}`, {
            method: 'PATCH',
            headers: { 'Idempotency-Key': operation, ...revisionHeaders(revision), ...(owner.current ? { 'X-Expected-Creator-Id': String(owner.current) } : {}) },
            body: JSON.stringify(body)
          }),
        storage: {
          write: (...args) => copies.current?.write(...args),
          clear: () => copies.current?.clear()
        },
        onConflict: reportConflict,
        onCreate: (newId) => onCreatedRef.current(newId),
        onDiscard: (deadId, revision) => onDiscardEmptyRef.current(deadId, revision),
        onStatus: (s, at, attempt) => {
          setAutoStatus(s)
          if (at) setAutoSavedAt(at)
          if (attempt != null) setAutoAttempt(attempt)
          // 服务器确认落库 → 本地副本已无意义（提示条跟着收掉）
          if (s === 'saved') setLocalCopy(null)
        }
      }),
    []
  )
  // 修订基线只能来自本次打开的稿件、已确认写入或作者明确选择的最新稿。
  useEffect(() => {
    if (!open) return
    const opened = ++session.current
    autoSaver.reset()
    setConflicted(false)
    setLatestDraft(null)
    setAutoStatus('idle')
    setAutoSavedAt(null)
    setAutoAttempt(0)
    const cur = latestRef.current
    owner.current = draft?.creator_id || operationOwner()
    copies.current = createDraftCopies(owner.current, cur.id)
    const copy = copies.current.recover()
    const genuine = copy && draftFingerprint(copy.state) !== draftFingerprint(cur)
    setLocalCopy(genuine ? copy : null)
    autoSaver.baseline(cur, draft?.edit_revision)
    const ctrl = new AbortController()
    if (cur.id && !draft?.edit_revision) {
      void apiJson<Draft>(`/api/drafts/${cur.id}`, { signal: ctrl.signal }).then(d => {
        if (ctrl.signal.aborted || !d.edit_revision) return
        if (draftFingerprint(editSnapshot(d)) === draftFingerprint(cur) && latestRef.current === cur) {
          autoSaver.baseline(cur, d.edit_revision)
        } else {
          autoSaver.pause()
          reportConflict({status:409})
        }
      }).catch(e => {
        if (!ctrl.signal.aborted && [403,404].includes(e.status)) setUnavailable(true)
      })
    }
    const onHide = () => autoSaver.keepLocal()
    window.addEventListener('pagehide', onHide)
    return () => {
      session.current = opened + 1
      ctrl.abort()
      window.removeEventListener('pagehide', onHide)
    }
  }, [open, draft, autoSaver])

  useEffect(() => {
    if (!open || !conflicted || !state.id) return
    const ctrl = new AbortController()
    void apiJson<Draft>(`/api/drafts/${state.id}`, {signal:ctrl.signal}).then(d => {
      if (ctrl.signal.aborted) return
      if (d.id !== state.id || (d.creator_id && owner.current && d.creator_id !== owner.current)) setUnavailable(true)
      else if (d.edit_revision) setLatestDraft(d)
    }).catch(e => {
      if (ctrl.signal.aborted) return
      if ([403,404].includes(e.status)) setUnavailable(true)
      else toast.error('读取最新稿失败，请重试')
    })
    return () => ctrl.abort()
  }, [conflicted, lookup, open, state.id])

  // R-213：浏览器恢复联网 → 立刻重试还没落库的内容（不用干等退避）
  useEffect(() => {
    const onOnline = () => autoSaver.retryNow()
    window.addEventListener('online', onOnline)
    return () => window.removeEventListener('online', onOnline)
  }, [autoSaver])
  useEffect(() => () => autoSaver.dispose(), [autoSaver])
  // 任何一处变动（标题/封面字/正文/关联素材/标签/发布信息）都排一次自动保存
  useEffect(() => {
    if (!open) return
    // R-227：AI（讨论/生成/洗稿）正在写这篇草稿时不自动保存——否则会把后端正在生成的内容 PATCH 回去，
    // 保存失败还会在该草稿上留下误报的「本地未同步内容」。等讨论完成后由轮询回填 + markSaved 落库。
    if (discussing || unavailable) return
    autoSaver.schedule()
  }, [open, state, autoSaver, discussing, unavailable])

  /** R-212：关抽屉（遮罩 / X / Esc /【关闭】）时立刻补一次保存——防抖窗口里最后几个字也不丢 */
  function handleClose() {
    if (!discussing && !unavailable) autoSaver.closeOut()
    else autoSaver.keepLocal()
    onCloseRef.current()
  }

  function restoreLocalCopy() {
    if (!localCopy) return
    const trusted = localCopy.revision !== undefined && localCopy.revision === autoSaver.revision()
    if (!trusted) {
      autoSaver.pause()
      reportConflict({status:409})
    } else {
      autoSaver.resume(localCopy.state, localCopy.operation)
      setAutoStatus('dirty')
    }
    setLocalCopy(null)
    setState(localCopy.state)
  }

  function dropLocalCopy() {
    if (copies.current?.key === localCopy?.key) copies.current?.clear()
    setLocalCopy(null)
  }

  function resolveConflict(merged?: DraftEditState) {
    if (state.id && !latestDraft?.edit_revision) return
    const base = latestDraft ? editSnapshot(latestDraft) : { ...state, title: '', script: '', cover_text: '', tagsText: '' }
    autoSaver.reset()
    autoSaver.baseline(base, latestDraft?.edit_revision)
    setEditConflict('')
    setConflicted(false)
    setLatestDraft(null)
    setUndo(null)
    setLocalCopy(null)
    setState(merged ?? base)
    if (!merged) autoSaver.markSaved(base, latestDraft?.edit_revision)
    else setAutoStatus('dirty')
    onSaved()
  }

  // R-278：每次打开决定初始模式；新建稿（draft=null）直接进专注
  useEffect(() => {
    if (!open) {
      setFocus(false)
      return
    }
    setFocus(draft === null)
  }, [open, draft])

  // R-278：⌘⇧F / Ctrl+Shift+F 切换专注（输入法组合中不处理）
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.isComposing) return
      if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key.toLowerCase() === 'f') {
        e.preventDefault()
        setFocus((v) => !v)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  const id = state.id
  const changed = reviewedText.current !== JSON.stringify([state.title, state.cover_text, state.script])
  const unsaved = !!(conflicted || saving || finalizing || rollingBack || localCopy || !['idle', 'saved'].includes(autoStatus))

  /** R-173：取一次服务端 AI 状态（打开抽屉、回炉后都用它同步） */
  async function refreshDebate(targetId = id, signal?: AbortSignal) {
    if (!targetId) return
    try {
      const row = await apiJson<DebateStatusRow>(`/api/drafts/${targetId}/debate-status`, { signal })
      if (signal?.aborted || latestRef.current.id !== targetId) return
      if (row.state === 'running') sawRunningRef.current = true
      else if (startedAtRef.current || sawRunningRef.current) return
      setDebate(toDebateState(row))
    } catch {
      /* 抖动忽略 */
    }
  }

  async function refreshGenerationRun(targetId = id, polling = false, signal?: AbortSignal) {
    if (!targetId) return
    const opened = session.current
    try {
      const run = await apiJson<GenerationRun>(`/api/drafts/${targetId}/generation-runs/latest`, { signal })
      const current = latestRef.current
      if (signal?.aborted || session.current !== opened || current.id !== targetId || run.draft_id !== targetId) return
      if (generating(run)) sawRunningRef.current = true
      if (!polling || generating(run)) {
        setGenerationRun(previous => previous && previous.run_id > run.run_id ? previous : run)
      }
      return run
    } catch {
      // 网络波动时保留当前信息，换稿时由上层清除。
    }
  }

  // 关联素材选项（R-243：模块级 60s 缓存——之前每次打开抽屉都重复拉 /api/videos?limit=500 约 45KB）
  useEffect(() => {
    if (!open) return
    let alive = true
    loadVideoOptions()
      .then((items) => {
        if (alive) setVideos(items)
      })
      .catch(() => {
        if (alive) setVideos([])
      })
    return () => {
      alive = false
    }
  }, [open])

  // 讨论/版本随 id 加载
  useEffect(() => {
    // R-206：tab 改成受控后关闭抽屉不会连带卸载 Tabs，这里显式复位，保持「每次打开都从编辑 tab 开始」
    if (!open) setTab('edit')
    sawRunningRef.current = false
    startedAtRef.current = 0
    setHistoryKey(undefined)
    if (open) setUnavailable(false)
    tabScroll.current = {}
    historyScroll.current = {}
    setDebate(null)
    setGenerationRun(null)
    pendingReview.current = null
    setEditing(false)
    setUndo(null)
    setEditConflict('')
    if (!open || !id) {
      setVersions([])
      setCheckInfo(null)
      setDebate(null)
      return
    }
    const controller = new AbortController()
    const { signal } = controller
    editingAtStart.current = draftFingerprint(state)
    // R-278：新建稿（draft=null，自动保存刚建出 id）还没有生成记录，避免打一个必然 404 的预取
    reviewedText.current = JSON.stringify([state.title, state.cover_text, state.script])
    if (draft) {
      if (draft.debate?.state === 'running') {
        sawRunningRef.current = true
        setDebate(draft.debate)
      }
      void refreshGenerationRun(id, false, signal)
    }
    apiJson<DraftVersion[]>(`/api/drafts/${id}/versions`, { signal }).then((vs) => {
      if (signal.aborted) return
      setVersions(vs)
      if (vs.length >= 2 && !cmpLeft) {
        setCmpLeft(String(vs[vs.length - 2].id))
        setCmpRight(String(vs[vs.length - 1].id))
      }
    }).catch(() => { if (!signal.aborted) setVersions([]) })
    apiJson<CheckInfo>(`/api/drafts/${id}/check`, { signal }).then(info => {
      if (!signal.aborted) setCheckInfo(info)
    }).catch(() => { if (!signal.aborted) setCheckInfo(null) })
    // R-173：打开抽屉时先取一次 AI 状态——别人（素材库洗稿/回炉/生成）发起的任务也能看到进度
    void refreshDebate(id, signal)
    return () => controller.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, id])

  // 讨论轮询（R-173：以服务端 state 为准；不再等 done/idle/failed 三个永远不出现的值）
  useEffect(() => {
    if (!open || unavailable || !discussing || !id) return
    const controller = new AbortController()
    const { signal } = controller
    let busy = false
    const timer = setInterval(async () => {
      if (busy) return
      busy = true
      try {
        const [row, run] = await Promise.all([
          apiJson<DebateStatusRow>(`/api/drafts/${id}/debate-status`, { signal }),
          refreshGenerationRun(id, true, signal)
        ])
        if (signal.aborted || latestRef.current.id !== id || (!run && working)) return
        if (row.state === 'running' || generating(run)) {
          sawRunningRef.current = true
          setDebate(toDebateState(row))
          return
        }
        // 状态已消失/失败：还没确认「跑起来过」时容忍刚入队的空窗，避免误判完成
        const graceOver = startedAtRef.current > 0 && Date.now() - startedAtRef.current > 6000
        if (!sawRunningRef.current && !graceOver) return
        const d = await apiJson<Draft>(`/api/drafts/${id}`, { signal })
        if (signal.aborted || latestRef.current.id !== id) return
        const next = toDebateState(row)
        if (run) setGenerationRun(run)
        setDebate(next)
        if (run?.status === 'needs_input') toast.warning(`待补充 · ${run.error || '请补充写稿信息'}`)
        else if (next?.state === 'failed' || run?.status === 'failed') toast.warning(run?.error || next?.note || '生成中断')
        else if (!run || run.status === 'legacy') toast.success('讨论完成，正文已更新')
        else if (run.status === 'succeeded') toast.success('本次审稿已完成')
        onSaved()
        void apiJson<DraftVersion[]>(`/api/drafts/${id}/versions`).then(rows => {
          if (latestRef.current.id === id) setVersions(rows)
        }).catch(() => {})
        const synced = editSnapshot(d)
        if (conflicted) return
        const local = latestRef.current
        if (editingAtStart.current !== draftFingerprint(local)) {
          if (run && synced.script && synced.script !== local.script) {
            setGenerationRun({ ...run, current: false, candidate: run.candidate ?? synced })
          }
          return
        }
        editingAtStart.current = draftFingerprint(synced)
        reviewedText.current = JSON.stringify([synced.title, synced.cover_text, synced.script])
        setState(synced)
        // R-212：这是服务端刚写回来的内容，标记已落库，别让自动保存再重复 PATCH 一遍
        autoSaver.markSaved(synced, d.edit_revision)
      } catch (error) {
        if (!signal.aborted && [403, 404].includes((error as { status: number }).status)) {
          autoSaver.reset()
          setUnavailable(true)
        }
      } finally {
        busy = false
      }
    }, 3000)
    return () => {
      controller.abort()
      clearInterval(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, unavailable, discussing, working, id, onSaved, setState, autoSaver, conflicted])

  const versionsDesc = useMemo(() => [...versions].sort((a, b) => b.id - a.id), [versions])
  const bodyDiff = useMemo(() => {
    const l = versions.find((v) => String(v.id) === cmpLeft)
    const r = versions.find((v) => String(v.id) === cmpRight)
    if (!l || !r) return null
    return buildDiff(l.script || '', r.script || '')
  }, [cmpLeft, cmpRight, versions])

  const canDiscuss = !!(state.script.trim() || draft?.original_script?.trim())

  // R-224：打开/切换草稿时，用当前已有值作为候选列表首项。
  // 只填候选、**不写编辑态**——否则「打开抽屉」本身就算一次改动，会被实时保存当成新内容造出空稿。
  useEffect(() => {
    if (!open) return
    const tags = state.tagsText.split(/[,，]/).map((x) => x.trim()).filter(Boolean)
    setTitleOptions(state.title ? [state.title] : [])
    setCoverTextOptions(state.cover_text ? [state.cover_text] : [])
    setTagOptions(tags)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, state.id])

  // R-224：恢复页面刷新前未完成的生成任务
  useEffect(() => {
    if (!open || !id) return
    const saved = window.localStorage.getItem(`draft_suggest_meta:${id}`)
    if (saved) {
      setSuggestTaskId(Number(saved))
      setSuggesting(true)
    }
  }, [open, id])

  // R-224：轮询生成任务（只有任务到达终态才收尾；running/pending 必须继续轮询）
  useEffect(() => {
    if (!suggestTaskId || !id) return
    setSuggesting(true)
    function finish() {
      setSuggesting(false)
      setSuggestTaskId(null)
      window.localStorage.removeItem(`draft_suggest_meta:${id}`)
    }
    const timer = setInterval(async () => {
      try {
        const task = await apiJson<{ id: number; status: string; result: string; error: string }>(`/api/tasks/${suggestTaskId}`)
        if (task.status === 'running' || task.status === 'pending') return
        clearInterval(timer)
        if (task.status === 'done') {
          const data = JSON.parse(task.result || '{}') as {
            titles?: string[]
            cover_texts?: string[]
            tags?: string[]
          }
          const newTitles = data.titles || []
          const newCovers = data.cover_texts || []
          const newTags = data.tags || []
          setTitleOptions((prev) => [...new Set([...prev, ...newTitles])])
          setCoverTextOptions((prev) => [...new Set([...prev, ...newCovers])])
          setTagOptions((prev) => [...new Set([...prev, ...newTags])])
          const total = newTitles.length + newCovers.length + newTags.length
          toast.success(`已生成 ${total} 条候选，请从下拉框选择`)
        } else {
          toast.error(task.error || '生成失败')
        }
        finish()
      } catch (e) {
        clearInterval(timer)
        toast.error((e as Error).message)
        finish()
      }
    }, 2000)
    return () => clearInterval(timer)
  }, [suggestTaskId, id])

  async function suggestMeta() {
    if (!id || suggesting) return
    setSuggesting(true)
    try {
      const res = await apiJson<{ task_id: number }>(`/api/drafts/${id}/suggest-meta`, { method: 'POST', body: '{}' })
      setSuggestTaskId(res.task_id)
      window.localStorage.setItem(`draft_suggest_meta:${id}`, String(res.task_id))
    } catch (e) {
      toast.error((e as Error).message)
      setSuggesting(false)
    }
  }

  // R-205：不再 `if (!open) return null` —— 否则父组件先卸载，抽屉的退出动画根本没机会播。
  async function ensureSaved(): Promise<number> {
    if (conflicted || unavailable || discussing) throw new Error('请先核对稿件状态')
    return autoSaver.saveNow()
  }

  function writeError(error: unknown) {
    const status = (error as {status?: number}).status
    if (status === 409 || status === 403 || status === 404) {
      autoSaver.pause()
      reportConflict(error)
    } else toast.error((error as Error).message)
  }

  /** R-214：进提词器前先把当前改动补存（提词页按 id 只读拉取，保证与眼前这版一致） */
  async function openPrompter() {
    if (!state.script.trim()) return
    setPrompterOpening(true)
    const opened = session.current
    try {
      const did = await ensureSaved()
      if (opened !== session.current) return
      navigate(`/prompter/${did}`)
    } catch (e) {
      if (opened !== session.current) return
      toast.error((e as Error).message)
    } finally {
      setPrompterOpening(false)
    }
  }

  async function save() {
    if (!state.title.trim() && !state.script.trim() && !state.cover_text.trim()) {
      toast.warning('内容为空，未保存')
      return
    }
    setSaving(true)
    const opened = session.current
    try {
      await ensureSaved()
      if (opened !== session.current) return
      toast.success('已保存')
      onSaved()
      onClose()
    } catch (e) {
      if (opened !== session.current) return
      toast.error((e as Error).message)
    } finally {
      setSaving(false)
    }
  }

  async function finalize() {
    setFinalizing(true)
    const opened = session.current
    try {
      const did = await ensureSaved()
      const result = await apiJson<{edit_revision: string}>(`/api/drafts/${did}/finalize`, {
        method: 'POST', headers: revisionHeaders(autoSaver.revision()),
        body: JSON.stringify({
          title: state.title,
          cover_text: state.cover_text,
          script: state.script,
          tags: state.tagsText.split(/[,，]/).map((x) => x.trim()).filter(Boolean),
          video_id: state.video_id
        })
      })
      if (opened !== session.current) return
      if (latestRef.current.id && latestRef.current.id !== did) return
      if (draftFingerprint(state) === draftFingerprint(latestRef.current)) autoSaver.markSaved(state, result.edit_revision)
      toast.success('已定稿并留存版本')
      const vs = await apiJson<DraftVersion[]>(`/api/drafts/${did}/versions`)
      setVersions(vs)
      onSaved()
    } catch (e) {
      if (opened !== session.current) return
      writeError(e)
    } finally {
      setFinalizing(false)
    }
  }

  async function runCheck() {
    if (!id) return
    try {
      const r = await apiJson<CheckInfo>(`/api/drafts/${id}/check`)
      setCheckInfo(r)
      toast.success(r.ok ? '体检通过' : '体检完成：建议回炉')
    } catch (e) {
      toast.error((e as Error).message)
    }
  }

  // 来源定位只改选区。跨格式标记时由 ProseMirror 文档计算位置，不使用服务端字符偏移。
  function locateSource({ field, text }: SourceQuote, saved: Draft, replacement?: string): string {
    const local = latestRef.current
    if (unsaved || editConflict || local.id !== saved.id || !text ||
        local.title !== saved.title || local.cover_text !== saved.cover_text || local.script !== saved.script) return '稿件已修改'
    const body = tabsRef.current?.parentElement
    const fieldInput = (name: string) => body?.querySelector<HTMLInputElement | HTMLTextAreaElement>(
      `[data-draft-field="${name}"] :is(input,textarea)`
    )
    // 标题和封面字输入框在确认候选前还可能有尚未写入 state 的输入。
    if (fieldInput('title')?.value !== local.title || fieldInput('cover_text')?.value !== local.cover_text) return '稿件已修改'
    const value = local[field]
    const at = value.indexOf(text)
    if (at < 0) return '未找到原句'
    if (value.indexOf(text, at + 1) >= 0) return '有多处相同原句'
    if (replacement !== undefined) {
      if (field !== 'script' || state !== local || !replacement.trim() || replacement === text ||
          saved.edit_revision !== autoSaver.revision()) return '改句建议已变化，请重新核对'
      applyCandidate({ script: value.replace(text, () => replacement) })
      selectTab('edit')
      return ''
    }
    const editor = field === 'script' ? editorRef.current : null
    const input = fieldInput(field)
    let highlight: () => void
    if (editor && !editor.isDestroyed) {
      let plain = ''
      const offsets: number[] = []
      editor.state.doc.descendants((node, pos) => {
        if (node.isTextblock && plain) plain += '\n'
        if (!node.text) return
        for (let i = 0; i < node.text.length; i++) offsets[plain.length + i] = pos + i
        plain += node.text
      })
      const start = plain.indexOf(text)
      if (start < 0 || offsets[start] == null || offsets[start + text.length - 1] == null) return '未找到原句'
      if (plain.indexOf(text, start + 1) >= 0) return '有多处相同原句'
      highlight = () => {
        if (!editor.isDestroyed) editor.chain().focus().setTextSelection({
          from: offsets[start], to: offsets[start + text.length - 1] + 1
        }).scrollIntoView().run()
      }
    } else if (input && input.value === value) {
      highlight = () => {
        input.focus()
        input.setSelectionRange(at, at + text.length)
        input.scrollIntoView?.({ block: 'center' })
      }
    } else return '未能定位，请在当前稿中核对原句'
    if (field === 'script') setPreview(false)
    selectTab('edit')
    requestAnimationFrame(() => { if (latestRef.current === local) highlight() })
    return ''
  }

  function applyCandidate(change: Partial<ScriptCandidate>) {
    const after = { ...state, ...change }
    setUndo({ before: state, after })
    setState(after)
    setCheckInfo(null)
    toast.success('已放入编辑器，请核对后复核当前稿')
  }

  async function reviewEdit(action: ReviewEdit) {
    const run = generationRun
    if (!run?.base_hash || run.base_version == null || run.draft_id !== id || editing || reworking || discussing || changed || unsaved || editConflict) return
    if ('edit_index' in action ? !run.current || !run.can_apply_edit : action.undo_version_id !== run.undo_version_id) return
    if (pendingReview.current !== null) return
    const opened = session.current
    const creator = owner.current
    pendingReview.current = opened
    setEditing(true)
    let committed = false
    try {
      const result = await apiJson<{ edit_revision: string; script: string; version: number; hash: string; quality_passed: false }>(`/api/drafts/${id}/review-edit`, {
        method: 'POST', headers: revisionHeaders(autoSaver.revision()),
        body: JSON.stringify({ run_id: run.run_id, base_version: run.base_version, base_hash: run.base_hash, ...action })
      })
      committed = true
      onSaved()
      void client.invalidateQueries({ queryKey: ['draft-history', creator, id] })
      if (opened !== session.current || latestRef.current.id !== id) return
      if (latestRef.current !== state) {
        autoSaver.pause()
        reportConflict({status:409})
        setEditConflict('已保留你的手改。服务器另存了修订版本，请核对后再复核。')
        return
      }
      if (!result.edit_revision || typeof result.script !== 'string') {
        const saved = await apiJson<Draft>(`/api/drafts/${id}`)
        if (session.current !== opened) return
        if (!result.edit_revision || result.edit_revision !== saved.edit_revision || latestRef.current !== state) {
          setEditConflict('修订已保存，未能确认最新版本。请重新打开草稿核对。')
          return writeError({status:409})
        }
        result.script = saved.script
        result.version = saved.version
      }
      const synced = { ...state, script: result.script }
      reviewedText.current = JSON.stringify([synced.title, synced.cover_text, synced.script])
      autoSaver.markSaved(synced, result.edit_revision)
      setState(synced)
      setUndo(null)
      if ('edit_index' in action && readingKey.current === `generation:${run.run_id}`) selectTab('edit')
      setGenerationRun({ ...run, current: false, quality_passed: false, can_apply_edit: false, undo_version_id: null,
        base_hash: result.hash, base_version: result.version })
      void apiJson<DraftVersion[]>(`/api/drafts/${id}/versions`).then(rows => {
        if (session.current === opened && latestRef.current.id === id) setVersions(rows)
      }).catch(() => {
        if (session.current === opened) toast.warning('修订已保存，版本列表暂未更新，请重新打开核对。')
      })
      const latest = await refreshGenerationRun(id)
      if (opened !== session.current || latestRef.current.id !== id) return
      if (!latest || latest.run_id !== run.run_id || latest.base_hash !== result.hash || latest.base_version !== result.version) {
        setEditConflict('修订已保存，未能确认最新版本。请重新打开草稿核对。')
      } else {
        toast.success('edit_index' in action ? '已采用这处，建议仅复核当前稿' : '已撤销修订')
      }
    } catch (e) {
      if (opened !== session.current) return
      if (latestRef.current.id !== id) return
      const status = (e as { status?: number }).status
      if (status === 403 || status === 404) writeError(e)
      else if (committed) setEditConflict('修订已保存，未能确认最新版本。请重新打开草稿核对。')
      else if (status === 409) setEditConflict('稿件或建议已有变化，未覆盖编辑器。请重新打开草稿核对。')
      else toast.error((e as Error).message)
    } finally {
      if (pendingReview.current === opened) {
        pendingReview.current = null
        setEditing(false)
      }
    }
  }

  async function rework(angleId = '', options?: ReworkOptions) {
    if (!id || reworking || editing || editConflict || conflicted) return
    setReworking(true)
    const opened = session.current
    try {
      if (changed || unsaved || generationRun?.attempts?.composition_version !== 'R-284') {
        await ensureSaved()
        if (latestRef.current !== state) return
      }
      await apiJson(`/api/drafts/${id}/rework`, { method: 'POST', headers: revisionHeaders(autoSaver.revision()), body: JSON.stringify(options ?? (angleId ? { angle_id: angleId } : {})) })
      if (opened !== session.current) return
      const reviewing = options && ('review_only' in options || ('retry' in options && generationRun?.stage === 'review'))
      toast.success(reviewing ? '已提交审稿' : '已提交重新生成')
      reviewedText.current = JSON.stringify([state.title, state.cover_text, state.script])
      editingAtStart.current = draftFingerprint(state)
      setUndo(null)
      sawRunningRef.current = false
      startedAtRef.current = Date.now()
      setDebate({ state: 'running', kind: 'rework', note: reviewing ? '正在核实成稿…' : '正在重新生成…', actor: '', phase: 'queued', round: null, rounds: null })
      void refreshDebate(id)
      void refreshGenerationRun(id)
      setCheckInfo(null)
      onSaved()
    } catch (e) {
      if (opened !== session.current) return
      writeError(e)
    } finally {
      setReworking(false)
    }
  }

  async function startDiscussion() {
    if (!id || conflicted) return
    const opened = session.current
    try {
      await apiJson(`/api/drafts/${id}/discuss`, { method: 'POST', headers: revisionHeaders(autoSaver.revision()), body: '{}' })
      if (opened !== session.current) return
      editingAtStart.current = draftFingerprint(state)
      // R-173：乐观进入 running（后端 worker 接手后会写入真实步骤）
      sawRunningRef.current = false
      startedAtRef.current = Date.now()
      setHistoryKey(undefined)
      setDebate({ state: 'running', kind: 'discuss', note: '讨论已入队，正在准备…', actor: '', phase: 'queued', round: null, rounds: null })
    } catch (e) {
      if (opened !== session.current) return
      writeError(e)
    }
  }

  async function rollback(ver: DraftVersion) {
    setRollingBack(ver.id)
    const opened = session.current
    try {
      if (conflicted || unavailable || discussing) return
      await ensureSaved()
      const result = await apiJson<{edit_revision:string}>(`/api/drafts/${id}/versions/${ver.id}/rollback`, {
        method: 'POST', headers: revisionHeaders(autoSaver.revision()), body: '{}'
      })
      if (opened !== session.current) return
      if (latestRef.current.id !== id) return
      if (latestRef.current !== state) return writeError({status:409})
      const reverted = { ...state, title: ver.title, cover_text: ver.cover_text, script: ver.script, tagsText: (ver.tags || []).join(', ') }
      autoSaver.markSaved(reverted, result.edit_revision)
      setState(reverted)
      toast.success(`已回滚到版本 #${ver.id}`)
      onSaved()
    } catch (e) {
      if (opened !== session.current) return
      writeError(e)
    } finally {
      setRollingBack(0)
    }
  }

  const info = draft ? discussionModelInfo([], draft) : ''
  const q = draft?.quality || {}
  const modern = generationRun && generationRun.status !== 'legacy'
  const hasSnapshot = q.outline || q.outlines?.length || q.station?.author?.length || q.station?.benchmark?.length ||
    q.sources?.length || q.references?.length || q.online_sources?.length || q.search_queries?.length
  const linkedKey = modern ? `generation:${generationRun.run_id}`
    : typeof q.discussion_header_id === 'number' ? `discussion:${q.discussion_header_id}`
    : hasSnapshot ? 'snapshot' : undefined
  function openRecord() {
    setHistoryKey(linkedKey)
    selectTab('thinking')
  }

  if (unavailable) return (
    <Drawer open={open} onOpenChange={v => { if (!v) onClose() }}>
      <DrawerBody>
        <p role="alert" className="my-4 text-sm">当前稿件已不可见。</p>
        <Button onClick={onClose}>返回工作台</Button>
      </DrawerBody>
    </Drawer>
  )

  return (
    <Drawer
      open={open}
      onOpenChange={(v) => {
        if (v) return
        if (focus) setFocus(false)
        else handleClose()
      }}
      width={focus ? '100vw' : 'min(860px, 96vw)'}
      showClose={!focus}
      escToClose={!focus}
      className={focus ? 'md:border-l-0' : undefined}
    >
      <PublishRevision.Provider value={{
        prepare: async () => {
          await ensureSaved()
          return autoSaver.revision()
        },
        applied: async revision => {
          const latest = await apiJson<Draft>(`/api/drafts/${id}`)
          if (latestRef.current.id !== id) return
          if (!revision || latest.edit_revision !== revision || latestRef.current !== state) {
            throw Object.assign(new Error('文案已更新'), {status:409})
          }
          const saved = editSnapshot(latest)
          autoSaver.markSaved(saved, revision)
          setState(saved)
        },
        onError: writeError
      }}>
      {conflicted && (
        <DraftConflict local={state} latest={latestDraft ? editSnapshot(latestDraft) : !state.id ? { ...state, title: '', script: '', cover_text: '', tagsText: '' } : null}
          retry={() => setLookup(n => n + 1)} resolve={resolveConflict} />
      )}
      {focus ? (
        <FocusWriter
          durationRequired={generationRun?.duration_required}
          state={state}
          setState={setState}
          draft={draft}
          sourceRef={sourceRef}
          autoStatus={autoStatus}
          autoSavedAt={autoSavedAt}
          autoAttempt={autoAttempt}
          localCopy={localCopy}
          onRestoreLocalCopy={restoreLocalCopy}
          onDropLocalCopy={dropLocalCopy}
          discussing={discussing}
          debateNote={progress}
          videos={videos}
          titleOptions={titleOptions}
          coverTextOptions={coverTextOptions}
          tagOptions={tagOptions}
          onSaved={onSaved}
          onExit={() => setFocus(false)}
        />
      ) : (
        <>
      <DrawerHeader>
        <DrawerTitle>{id ? `草稿 #${id}` : '新建草稿'}</DrawerTitle>
        {sourceRef?.source_title && (
          <p className="mt-0.5 flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
            来源素材：
            {sourceRef.post_id ? (
              <a href={`#/videos?post=${sourceRef.post_id}`} className="text-accent hover:underline">
                {sourceRef.source_title}
              </a>
            ) : (
              sourceRef.source_title
            )}
            {sourceRef.benchmark_name ? ` · 对标「${sourceRef.benchmark_name}」` : ''}
          </p>
        )}
      </DrawerHeader>

      <DrawerBody>
        {/* R-213：断网/后端不可达时留在浏览器里的那一次改动——不静默覆盖服务端内容，让作者选 */}
        <AnimatePresence>
          {!!localCopy && (
            <motion.div
              data-testid="draft-local-copy"
              initial={{ opacity: 0.85, y: -6 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0.85, y: -6, transition: { duration: 0.15 } }}
              transition={softIn}
              className="mb-3 flex flex-wrap items-center gap-2 rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs"
            >
              <CloudOff className="h-3.5 w-3.5 shrink-0 text-warning" />
              <span className="flex-1">
                发现一份<b>没同步到服务器</b>的本地内容
                {fmtTime(localCopy.at) ? `（${fmtTime(localCopy.at)} 暂存）` : ''}，要恢复到编辑器吗？
              </span>
              <Button size="sm" className="h-11 px-2 text-xs md:h-6 md:text-[11px]" onClick={restoreLocalCopy}>恢复</Button>
              <Button variant="ghost" size="sm" className="h-11 px-2 text-xs md:h-6 md:text-[11px]" onClick={dropLocalCopy}>丢弃</Button>
            </motion.div>
          )}
        </AnimatePresence>
        <MotionConfig reducedMotion="user">
        <Tabs ref={tabsRef} value={tab} onValueChange={selectTab}
          className={cn('min-w-0', tab === 'thinking' && 'flex h-full flex-col [&>[role=tabpanel]]:min-h-0 [&>[role=tabpanel]]:flex-1')}>
          <div className="shrink-0 overflow-x-auto">
            <TabsList className="max-md:flex-nowrap max-md:[&>button]:px-2">
              <TabsTrigger value="edit">编辑</TabsTrigger>
              <TabsTrigger value="thinking">AI思考</TabsTrigger>
              <TabsTrigger value="compare">正文对比</TabsTrigger>
              <TabsTrigger value="versions">版本{versions.length ? ` (${versions.length})` : ''}</TabsTrigger>
            </TabsList>
          </div>

          {/* 保留编辑器实例，回看记录时不丢光标与撤销栈。 */}
          <TabsContent value="edit" forceMount hidden={tab !== 'edit'} className="space-y-3">
            <DraftMetaForm
              state={state}
              setState={setState}
              videos={videos}
              titleOptions={titleOptions}
              coverTextOptions={coverTextOptions}
              tagOptions={tagOptions}
              draft={draft}
              onSaved={onSaved}
            />
            <div className="flex flex-wrap items-center gap-2">
              <label className="text-xs font-medium text-muted-foreground">口播脚本（Markdown，可插图）</label>
              <span className="flex-1" />
              {/* R-278：全屏专注写作（新建空白稿默认直接进入） */}
              <Button
                variant="ghost"
                size="sm"
                data-testid="draft-focus"
                title="全屏专注写作（⌘⇧F）"
                onClick={() => setFocus(true)}
              >
                <Maximize2 className="h-3.5 w-3.5" />
                专注写作
              </Button>
              {/* R-224：AI 生成标题/封面字/素材标签 */}
              <Button
                variant="ghost"
                size="sm"
                data-testid="draft-suggest-meta"
                disabled={!id || !state.script.trim() || suggesting}
                title={!id ? '先保存草稿' : !state.script.trim() ? '正文为空，无法生成' : '基于正文和人设生成候选'}
                onClick={() => void suggestMeta()}
              >
                {suggesting ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
                AI标题
              </Button>
              {/* R-214：一键进全屏提词器（先补存当前改动，提词页读到的一定是眼前这版；只读不回写） */}
              <Button
                variant="ghost"
                size="sm"
                data-testid="draft-prompter"
                disabled={editing || !state.script.trim()}
                title={state.script.trim() ? '全屏提词 + 录像（先保存当前内容再进入）' : '正文为空，无法提词'}
                onClick={() => void openPrompter()}
              >
                {prompterOpening ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Captions className="h-3.5 w-3.5" />}
                提词器
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setPreview(!preview)}>
                {preview ? <Pencil className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                {preview ? '返回编辑' : '预览'}
              </Button>
            </div>
            {generationRun?.duration_required && (
              <div className="tnum flex flex-wrap items-center gap-2 text-xs text-muted-foreground" data-testid="script-duration">
                {duration.chars ? (
                  <>
                    <span>预计 {spokenLengthLabel(duration.chars)} · {duration.chars} 字</span>
                    <span className={duration.met ? 'text-success' : 'text-amber-700 dark:text-amber-400'}>
                      {duration.met ? '已满 1 分钟' : `还差 ${duration.missing_chars} 字`}
                    </span>
                  </>
                ) : '暂无正文'}
                <span>按每秒 4 字估算</span>
              </div>
            )}
            {/* R-173/R-227：AI 讨论/生成进行中，正文置灰只读，中间浮出「哪个模型在干嘛」动画 */}
            <div className="relative">
              <div className={cn(discussing && 'pointer-events-none select-none opacity-50')}>
                {preview && (
                  <div
                    className="prose-echo min-h-72 rounded-lg border border-border px-4 py-3 text-sm"
                    dangerouslySetInnerHTML={{ __html: md.render(state.script || '') }}
                  />
                )}
                <div hidden={preview} data-draft-field="script">
                  <ErrorBoundary
                    fallback={
                      <div className="space-y-2">
                        <p className="text-xs text-warning">块编辑器加载失败，已切换为纯文本编辑（内容不会丢）</p>
                        <Textarea
                          rows={14}
                          value={state.script}
                          disabled={discussing}
                          onChange={(e) => setState({ ...state, script: e.target.value })}
                        />
                      </div>
                    }
                  >
                    <ScriptEditor editorRef={editorRef} value={state.script} onChange={(v) => setState({ ...state, script: v })} />
                  </ErrorBoundary>
                </div>
              </div>
              <AnimatePresence>
                {discussing && (
                  <motion.div
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    transition={{ duration: 0.2 }}
                    className="absolute inset-0 z-10 flex items-center justify-center rounded-lg bg-background/60 backdrop-blur-[2px]"
                  >
                    <motion.div
                      initial={{ opacity: 0.9, y: 6 }}
                      animate={{ opacity: 1, y: 0 }}
                      transition={softIn}
                      className="mx-4 rounded-xl border border-accent/30 bg-card/95 px-6 py-5 text-center shadow-sm"
                    >
                      <div className="mx-auto mb-2 flex justify-center">
                        <ThinkingDots />
                      </div>
                      <div className="text-sm font-medium text-accent">
                        {aiKindLabel(working ? 'generate' : debate?.kind)}进行中
                      </div>
                      <div className="mt-1 max-w-[16rem] text-xs leading-relaxed text-muted-foreground">
                        {progress}
                      </div>
                      {!!(debate?.round && debate?.rounds) && (
                        <div className="tnum mt-1 text-xs md:text-[11px] text-muted-foreground/80">
                          第 {debate.round}/{debate.rounds} 轮
                        </div>
                      )}
                    </motion.div>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>

            {!!id && checkInfo && !discussing && !['R-283', 'R-284'].includes(generationRun?.attempts?.composition_version ?? '') && (
              <motion.div
                initial={{ opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                className="rounded-lg border border-border p-3"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <Stethoscope className="h-4 w-4 text-accent" />
                  <span className="text-xs font-medium">脚本体检</span>
                  {checkInfo.ok ? <Badge variant="success">通过</Badge> : <Badge variant="warning">建议回炉</Badge>}
                  <span className="flex-1" />
                  {!checkInfo.ok && (
                    <Button variant="secondary" size="sm" onClick={() => rework()} disabled={reworking}>
                      {reworking ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Recycle className="h-3.5 w-3.5" />}
                      一键回炉重写
                    </Button>
                  )}
                  <Button variant="ghost" size="sm" onClick={runCheck}>重新体检</Button>
                </div>
                {!!checkInfo.issues?.length && (
                  <ul className="mt-2 list-inside list-disc space-y-0.5 text-xs text-warning">
                    {checkInfo.issues.map((iss, i) => (
                      <li key={i}>{iss}</li>
                    ))}
                  </ul>
                )}
              </motion.div>
            )}

            {editConflict && <p role="alert" className="text-xs text-warning">{editConflict}</p>}
            {(generationRun || info || linkedKey) && (
              <Button size="sm" variant="outline" onClick={openRecord}>查看AI思考</Button>
            )}
            {/* R-207：生成自检（红线=硬问题；口癖/高频词覆盖率/AI 腔词=只诊断、不触发重写） */}
            {!!draft?.quality?.diagnostics && (
              <div className="rounded-lg border border-border p-2.5">
                <div className="flex flex-wrap items-center gap-1.5 text-xs md:text-[11px]">
                  <Stethoscope className="h-3.5 w-3.5 shrink-0 text-accent" />
                  <span className="font-medium">生成自检</span>
                  {draft.quality.passed === false ? (
                    <Badge variant="destructive" className="text-xs md:text-[10px]">踩红线</Badge>
                  ) : (
                    <Badge variant="success" className="text-xs md:text-[10px]">无红线</Badge>
                  )}
                  <span className="tnum text-muted-foreground">
                    像作者 {Math.round((draft.quality.diagnostics.style_coverage ?? 0) * 100)}%
                  </span>
                  <span className="text-muted-foreground/70">（口癖/高频词覆盖率仅诊断，不作为重写依据）</span>
                </div>
                {!!draft.quality.issues?.length && (
                  <ul className="mt-1 list-inside list-disc text-xs md:text-[11px] text-destructive">
                    {draft.quality.issues.map((iss, i) => (
                      <li key={i}>{iss}</li>
                    ))}
                  </ul>
                )}
                {!!(draft.quality.diagnostics.style_matched?.length || draft.quality.diagnostics.style_missing?.length) && (
                  <div className="mt-1.5 flex flex-wrap items-center gap-1">
                    {(draft.quality.diagnostics.style_matched || []).map((w) => (
                      <Badge key={w} variant="success" className="text-xs md:text-[10px]">{w}</Badge>
                    ))}
                    {(draft.quality.diagnostics.style_missing || []).map((w) => (
                      <span key={w} className="rounded-full bg-muted px-1.5 py-0.5 text-xs md:text-[10px] text-muted-foreground">{w}</span>
                    ))}
                  </div>
                )}
                {!!draft.quality.diagnostics.ai_cliche?.length && (
                  <p className="mt-1 text-xs md:text-[11px] text-warning">
                    AI 腔词：{draft.quality.diagnostics.ai_cliche.join('、')}
                  </p>
                )}
              </div>
            )}
            {generationRun && (
              <GenerationRunPanels
                key={generationRun.run_id}
                run={generationRun}
                script={state.script}
                changed={changed || !!editConflict}
                unsaved={unsaved}
                editing={editing}
                onReviewEdit={action => void reviewEdit(action)}
                onAngle={(angleId) => void rework(angleId)}
                onRequest={(options) => void rework('', options)}
                onApply={applyCandidate}
                reworking={reworking || discussing || !!editConflict}
              />
            )}
            {undo && state === undo.after && !discussing && (
              <motion.div initial={{ opacity: 0.85 }} animate={{ opacity: 1 }} transition={softIn} className="flex items-center gap-2 text-xs">
                已放入编辑器
                <Button variant="outline" size="sm" onClick={() => { setState(undo.before); setUndo(null) }}>
                  <RotateCcw className="h-3.5 w-3.5" /> 撤销
                </Button>
              </motion.div>
            )}

            {!!info && (
              <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                本篇生成模型：{info}
                {!!q.fallback && <Badge variant="warning">由备用模型生成</Badge>}
                {!!q.rounds && <Badge variant="secondary">讨论 {Number(q.rounds_done ?? q.rounds)}/{q.rounds} 轮</Badge>}
                {!!q.mock && <Badge variant="destructive">mock 稿（模型不可用）</Badge>}
              </div>
            )}
          </TabsContent>

          {tab === 'thinking' && open && (
            <TabsContent value={tab} className="h-full">
              <DraftHistory key={id} draftId={id}
                selected={historyKey} select={setHistoryKey} positions={historyScroll.current}
                running={discussing} debate={debate}
                onUnavailable={() => { historyScroll.current = {}; autoSaver.reset(); setUnavailable(true) }}
                onRunning={() => { void refreshDebate(id); void refreshGenerationRun(id) }}
                onLocate={locateSource}
                editor={{
                  run: generationRun,
                  revision: autoSaver.revision(),
                  blocked: editConflict || (changed || unsaved ? '当前稿需复核，请先核对并保存改动' :
                    draft?.status === 'archived' ? '已归档，仅供回看' : undefined),
                  busy: editing || reworking,
                  apply: index => void reviewEdit({ edit_index: index })
                }}
                legacyAction={!modern && canDiscuss && (
                  <Button variant="secondary" size="sm" disabled={unsaved || reworking} onClick={startDiscussion}>
                    {info || debate?.state === 'failed' ? '重新讨论' : '讨论'}
                  </Button>
                )}
              />
            </TabsContent>
          )}

          {/* 正文对比 */}
          <TabsContent value="compare">
            {!id ? (
              <div className="flex h-40 items-center justify-center text-sm text-muted-foreground">先保存草稿，再进行正文对比</div>
            ) : versions.length < 2 ? (
              <div className="flex h-40 items-center justify-center text-sm text-muted-foreground">
                至少要有两个版本才能对比（先【定稿】，或让洗稿 / 讨论 / AI 生成自动留版）
              </div>
            ) : (
              <div className="grid gap-3 md:grid-cols-2">
                {(['left', 'right'] as const).map((side) => {
                  const val = side === 'left' ? cmpLeft : cmpRight
                  const setVal = side === 'left' ? setCmpLeft : setCmpRight
                  return (
                    <div key={side}>
                      <Select value={val} onValueChange={setVal}>
                        <SelectTrigger className="mb-2 h-8 text-xs"><SelectValue /></SelectTrigger>
                        <SelectContent>
                          {versionsDesc.map((v) => (
                            <SelectItem key={v.id} value={String(v.id)}>
                              #{v.id} {VERSION_SOURCE[v.source]?.label || v.source} · {fmtDate(v.created_at)}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                      <div className="diff-body">
                        {(side === 'left' ? bodyDiff?.left : bodyDiff?.right)?.map((seg, i) => (
                          <span key={i} className={seg.type}>{seg.text}</span>
                        ))}
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </TabsContent>

          {/* 版本 */}
          <TabsContent value="versions">
            {!id ? (
              <div className="flex h-40 items-center justify-center text-sm text-muted-foreground">先保存草稿，再进行定稿</div>
            ) : !versions.length ? (
              <div className="flex h-32 items-center justify-center text-sm text-muted-foreground">
                还没有版本，点编辑区下方的【定稿】保存一版
              </div>
            ) : (
              <ul className="space-y-2">
                <AnimatePresence initial={false}>
                  {versionsDesc.map((ver) => (
                    <motion.li
                      key={ver.id}
                      layout
                      initial={{ opacity: 0, y: 8 }}
                      animate={{ opacity: 1, y: 0 }}
                      className="flex flex-wrap items-center gap-2 rounded-lg border border-border px-3 py-2.5"
                    >
                      <Badge variant={VERSION_SOURCE[ver.source]?.variant || 'secondary'}>
                        {VERSION_SOURCE[ver.source]?.label || ver.source}
                      </Badge>
                      <span className="min-w-0 flex-1 truncate text-[13px]">
                        {ver.title || '（无标题）'}
                        {ver.note && <span className="ml-1 text-xs text-muted-foreground">· {ver.note}</span>}
                      </span>
                      <span className="text-xs text-muted-foreground">{fmtDate(ver.created_at)}</span>
                      <Button variant="outline" size="sm" className="h-11 text-xs md:h-7" disabled={!!rollingBack || conflicted} onClick={() => rollback(ver)}>
                        {rollingBack === ver.id ? <LoaderCircle className="h-3 w-3 animate-spin" /> : <RotateCcw className="h-3 w-3" />}
                        回滚到此版本
                      </Button>
                      <Button variant="ghost" size="sm" className="h-11 text-xs md:h-7" onClick={() => setViewVer(ver)}>查看</Button>
                    </motion.li>
                  ))}
                </AnimatePresence>
              </ul>
            )}
          </TabsContent>
        </Tabs>
        </MotionConfig>
      </DrawerBody>

      <DrawerFooter>
        <Button size="sm" onClick={save} disabled={saving || editing || conflicted}>
          {saving ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
          保存
        </Button>
        <Button variant="secondary" size="sm" onClick={finalize} disabled={finalizing || editing || conflicted}>
          {finalizing ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <BadgeCheck className="h-3.5 w-3.5" />}
          定稿
        </Button>
        <span className="flex-1" />
        {/* R-212/R-224：新建与已有草稿的改动都会自动落库，这里常驻「保存中 / 已自动保存 HH:MM」状态位（R-202：进行中必须可见） */}
        {/* R-218：<md 时状态位用 order-last 独占第二行（保存/定稿/关闭仍在第一行可见） */}
        <SaveStatus
          status={autoStatus}
          savedAt={autoSavedAt}
          attempt={autoAttempt}
          className="max-md:order-last max-md:w-full max-md:pt-1"
        />
        <Button variant="ghost" size="sm" onClick={handleClose}>
          <X className="h-3.5 w-3.5" /> 关闭
        </Button>
      </DrawerFooter>

      {/* 版本查看 */}
      <Dialog open={viewVer !== null} onOpenChange={(v) => !v && setViewVer(null)}>
        <DialogContent className="w-[min(760px,94vw)]">
          <DialogHeader>
            <DialogTitle>
              版本 #{viewVer?.id} · {viewVer ? VERSION_SOURCE[viewVer.source]?.label || viewVer.source : ''}
            </DialogTitle>
          </DialogHeader>
          {viewVer && (
            <div className="space-y-3 text-sm">
              <p className="text-xs text-muted-foreground">
                {fmtDate(viewVer.created_at)}{viewVer.note ? ` · ${viewVer.note}` : ''}
              </p>
              <div><span className="text-xs text-muted-foreground">标题：</span>{viewVer.title || '（无标题）'}</div>
              <div><span className="text-xs text-muted-foreground">封面字：</span>{viewVer.cover_text || '（无）'}</div>
              <div><span className="text-xs text-muted-foreground">标签：</span>{(viewVer.tags || []).join('、') || '（无）'}</div>
              <div>
                <span className="text-xs text-muted-foreground">正文：</span>
                <div className="diff-body mt-1 max-h-[46vh]">{viewVer.script || '（空）'}</div>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>
        </>
      )}
      </PublishRevision.Provider>
    </Drawer>
  )
}
