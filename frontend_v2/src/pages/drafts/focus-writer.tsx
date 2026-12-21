// R-278：沉浸写作（全屏专注）视图
//
// 设计依据：requirements/R-278-immersive-writing.md、development-design/R-278-immersive-writing.md
// - 纸张 68ch 居中、无内层滚动；字号/行距存 localStorage；
// - 选中文字 → ScriptEditor 气泡 → 这里发请求、预览、确认替换；
// - 作品信息收右侧面板，字段复用 DraftMetaForm；
// - Esc 优先级：AI 面板 → 作品信息 → 字号设置 → 退出专注。
import { useEffect, useMemo, useRef, useState } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { ArrowLeft, Check, LoaderCircle, PanelRight, RotateCcw, Sparkles, X } from 'lucide-react'
import type { Editor } from '@tiptap/core'
import { apiJson } from '@/api/client'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ThinkingDots } from '@/components/ui/thinking-dots'
import { toast } from '@/components/ui/toaster'
import { softIn } from '@/lib/motion'
import { cn } from '@/lib/utils'
import { scriptDuration, spokenLengthLabel } from '@/pages/prompter/prompter-text'
import type { AutoSaveStatus } from './autosave'
import type { LocalDraftCopy } from './local-copy'
import type { DraftEditState } from './edit-state'
import type { Draft, VideoOpt } from './types'
import { DraftMetaForm } from './draft-meta-form'
import { SaveStatus } from './draft-save-status'
import { ScriptEditor } from './script-editor'
import {
  buildRewritePayload,
  captureSelection,
  isSelectionTooLong,
  isSnapshotIntact,
  paragraphsToContent,
  readCandidate,
  replacementPlan,
  type RewriteMode,
  type SelectionSnapshot
} from './ai-selection'
import { FONT_SIZES, LINE_HEIGHTS, readWriterPrefs, writeWriterPrefs, type WriterPrefs } from './writer-prefs'

const AI_TIMEOUT_MS = 45_000

type AiState =
  | { phase: 'loading'; snap: SelectionSnapshot; mode: RewriteMode }
  | { phase: 'ready'; snap: SelectionSnapshot; mode: RewriteMode; candidate: string }
  | { phase: 'error'; snap: SelectionSnapshot; mode: RewriteMode; message: string }

function charCount(text: string): number {
  return Array.from(text || '').length
}

export function FocusWriter({
  durationRequired,
  state,
  setState,
  draft,
  sourceRef,
  autoStatus,
  autoSavedAt,
  autoAttempt,
  localCopy,
  onRestoreLocalCopy,
  onDropLocalCopy,
  discussing,
  debateNote,
  videos,
  titleOptions,
  coverTextOptions,
  tagOptions,
  onSaved,
  onExit
}: {
  durationRequired?: boolean
  state: DraftEditState
  setState: (s: DraftEditState) => void
  draft: Draft | null
  sourceRef?: Draft['source_ref']
  autoStatus: AutoSaveStatus
  autoSavedAt: Date | null
  autoAttempt: number
  localCopy: LocalDraftCopy | null
  onRestoreLocalCopy: () => void
  onDropLocalCopy: () => void
  discussing: boolean
  debateNote: string
  videos: VideoOpt[]
  titleOptions: string[]
  coverTextOptions: string[]
  tagOptions: string[]
  onSaved: () => void
  onExit: () => void
}) {
  const editorRef = useRef<Editor | null>(null)
  const abortRef = useRef<AbortController | null>(null)
  const [prefs, setPrefs] = useState<WriterPrefs>(readWriterPrefs)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [metaOpen, setMetaOpen] = useState(false)
  const [ai, setAi] = useState<AiState | null>(null)
  const [elapsed, setElapsed] = useState(0)

  const stats = useMemo(() => scriptDuration(state.script), [state.script])

  const aiLoading = ai?.phase === 'loading'

  // 请求计时：加载态每秒 +1，用于「非实时结果可见」
  useEffect(() => {
    if (!aiLoading) {
      setElapsed(0)
      return
    }
    const timer = window.setInterval(() => setElapsed((v) => v + 1), 1000)
    return () => window.clearInterval(timer)
  }, [aiLoading])

  // 卸载时取消未完成的请求
  useEffect(() => () => abortRef.current?.abort('unmount'), [])

  function updatePrefs(patch: Partial<WriterPrefs>) {
    setPrefs((prev) => writeWriterPrefs({ ...prev, ...patch }))
  }

  function cancelAi() {
    const ctrl = abortRef.current
    abortRef.current = null
    ctrl?.abort('cancel')
    setAi(null)
  }

  async function requestRewrite(snap: SelectionSnapshot, mode: RewriteMode) {
    const text = snap.text.trim()
    if (!text) return
    if (isSelectionTooLong(text)) {
      toast.warning('一次最多改写 2000 字，请分段选择')
      return
    }
    const ctrl = new AbortController()
    abortRef.current?.abort('superseded')
    abortRef.current = ctrl
    setAi({ phase: 'loading', snap, mode })
    const timer = window.setTimeout(() => ctrl.abort('timeout'), AI_TIMEOUT_MS)
    try {
      const r = await apiJson<{ text?: string }>('/api/drafts/rewrite-selection', {
        method: 'POST',
        body: JSON.stringify(buildRewritePayload(snap, state.title, mode)),
        signal: ctrl.signal
      })
      const candidate = readCandidate(r?.text)
      if (abortRef.current !== ctrl) return
      setAi({ phase: 'ready', snap, mode, candidate })
    } catch (error) {
      if (ctrl.signal.aborted) {
        if (ctrl.signal.reason === 'timeout') {
          setAi({ phase: 'error', snap, mode, message: 'AI 改写超时，请重试' })
        }
        return
      }
      setAi({ phase: 'error', snap, mode, message: error instanceof Error && /核对/.test(error.message) ? error.message : 'AI 改写失败，请重试' })
    } finally {
      window.clearTimeout(timer)
      if (abortRef.current === ctrl) abortRef.current = null
    }
  }

  function onAiAction(mode: RewriteMode) {
    const editor = editorRef.current
    if (!editor || discussing || aiLoading) return
    const snap = captureSelection(editor)
    if (!snap) return
    void requestRewrite(snap, mode)
  }

  function applyAi() {
    const editor = editorRef.current
    if (!editor || !ai || ai.phase !== 'ready') return
    if (!isSnapshotIntact(editor, ai.snap)) {
      toast.warning('正文已变化，请重新选择')
      setAi(null)
      return
    }
    const $from = editor.state.doc.resolve(ai.snap.from)
    const $to = editor.state.doc.resolve(ai.snap.to)
    const sameTextblock = $from.parent === $to.parent && $from.parent.isTextblock
    const plan = replacementPlan(sameTextblock, ai.candidate)
    if (plan.kind === 'inline') {
      editor
        .chain()
        .focus()
        .insertContentAt({ from: ai.snap.from, to: ai.snap.to }, { type: 'text', text: plan.text })
        .run()
    } else {
      editor
        .chain()
        .focus()
        .insertContentAt({ from: ai.snap.from, to: ai.snap.to }, paragraphsToContent(plan.paragraphs))
        .run()
    }
    setAi(null)
    toast.success('已替换 · ⌘Z 可撤销')
  }

  // Esc 优先级：AI 面板 → 作品信息 → 字号设置 → 退出专注
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented || e.isComposing) return
      // 放大器：编辑器/Radix 弹层可能给 Esc 调 stopPropagation，这里用捕获阶段先接住；
      // 但对话框/下拉里的 Esc 归它们自己关，别把整个专注模式退掉。
      const target = e.target as HTMLElement | null
      // 抽屉自身也是 role=dialog；只有「抽屉里再开的 Radix 弹层」才让它自己处理 Esc
      const dialog = target?.closest('[role="dialog"]')
      if (dialog && dialog.getAttribute('data-echo-drawer') !== 'true') return
      if (target?.closest('[data-radix-popper-content-wrapper]')) return
      // 捕获阶段处理完要立刻止住：否则 focus=false 触发重渲染、抽屉在同一事件里接回 Esc 监听，会把抽屉也关掉
      const consume = () => {
        e.preventDefault()
        e.stopPropagation()
      }
      if (ai) {
        consume()
        cancelAi()
        return
      }
      if (metaOpen) {
        consume()
        setMetaOpen(false)
        return
      }
      if (settingsOpen) {
        consume()
        setSettingsOpen(false)
        return
      }
      consume()
      onExit()
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [ai, metaOpen, settingsOpen, onExit])

  const busyAiChars = ai ? charCount(ai.snap.text) : 0

  return (
    <div className={cn('relative flex h-full min-h-0 flex-col bg-background transition-[padding] duration-200', metaOpen && 'lg:pr-[400px]')}>
      <header className="relative z-20 flex shrink-0 flex-wrap items-center gap-1.5 border-b border-border px-2 py-2 md:gap-2 md:px-5">
        <Button variant="ghost" size="sm" onClick={onExit} aria-label="退出专注" title="退出专注（Esc）">
          <ArrowLeft className="h-4 w-4" />
          <span className="hidden md:inline">退出专注</span>
        </Button>
        <input
          value={state.title}
          onChange={(e) => setState({ ...state, title: e.target.value })}
          placeholder="无标题脚本"
          aria-label="草稿标题"
          data-testid="focus-title"
          className="order-last w-full min-w-0 rounded-md border-0 bg-transparent px-2 py-1 text-center text-sm font-medium outline-none placeholder:text-muted-foreground focus:bg-muted/50 sm:order-none sm:w-auto sm:flex-1"
        />
        <SaveStatus
          status={autoStatus}
          savedAt={autoSavedAt}
          attempt={autoAttempt}
          className="ml-auto shrink-0 md:ml-0"
        />
        <Button
          variant="ghost"
          size="icon"
          className="h-9 w-9 md:h-8 md:w-8"
          aria-label="字号与行距"
          title="字号与行距"
          data-testid="writer-prefs"
          onClick={() => setSettingsOpen((v) => !v)}
        >
          <span className="text-sm font-medium leading-none">Aa</span>
        </Button>
        <Button
          variant="ghost"
          size="sm"
          aria-label="作品信息"
          title="作品信息"
          data-testid="focus-meta"
          onClick={() => setMetaOpen(true)}
        >
          <PanelRight className="h-4 w-4" />
          <span className="hidden md:inline">作品信息</span>
        </Button>
      </header>

      <main className="min-h-0 flex-1 overflow-y-auto">
        <div
          className="focus-writer mx-auto w-full max-w-[60rem] px-4 pb-[40vh] pt-8 md:px-6 md:pt-12"
          style={
            {
              '--writer-font-size': `${prefs.fontSize}px`,
              '--writer-line-height': prefs.lineHeight
            } as React.CSSProperties
          }
        >
          {discussing && (
            <div className="mb-4 flex items-center gap-2 rounded-lg border border-accent/30 bg-accent-soft px-3 py-2 text-xs text-accent">
              <ThinkingDots />
              <span className="flex-1">
                AI 正在生成/讨论这篇，完成后自动回填{debateNote ? `：${debateNote}` : ''}
              </span>
            </div>
          )}
          {!!localCopy && (
            <div data-testid="focus-local-copy" className="mb-4 flex flex-wrap items-center gap-2 rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-xs">
              <span className="flex-1">发现一份没同步到服务器的本地内容，要恢复到编辑器吗？</span>
              <Button size="sm" className="h-7 px-2 text-xs" onClick={onRestoreLocalCopy}>恢复</Button>
              <Button variant="ghost" size="sm" className="h-7 px-2 text-xs" onClick={onDropLocalCopy}>丢弃</Button>
            </div>
          )}
          <ScriptEditor
            value={state.script}
            onChange={(v) => setState({ ...state, script: v })}
            floating
            readOnly={discussing || aiLoading}
            autoFocus={!state.script}
            editorRef={editorRef}
            onAiAction={onAiAction}
            placeholder="先写第一句…"
          />
        </div>
      </main>

      <footer className="flex shrink-0 items-center gap-2 border-t border-border px-3 py-2 text-xs text-muted-foreground md:px-6">
        <span data-testid="writer-stats" className="tnum">
          {stats.chars} 字 · 预计 {spokenLengthLabel(stats.chars)}
          {durationRequired && !stats.met && stats.chars > 0 && ` · 还差 ${stats.missing_chars} 字`}
        </span>
        <span className="flex-1" />
        <span className="hidden md:inline">/ 命令 · 选中文字可 AI 改写</span>
        <span className="hidden sm:inline">Esc 退出专注</span>
      </footer>

      {/* 字号/行距设置：点击遮罩关闭 */}
      <AnimatePresence>
        {settingsOpen && (
          <>
            <div className="fixed inset-0 z-30" aria-hidden onClick={() => setSettingsOpen(false)} />
            <motion.div
              initial={{ opacity: 0, y: -4 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -4, transition: { duration: 0.12 } }}
              transition={softIn}
              data-testid="writer-settings"
              className="absolute right-3 top-14 z-40 w-64 rounded-xl border border-border bg-card p-3 shadow-xl"
            >
              <div className="text-xs font-medium text-muted-foreground">字号</div>
              <div className="mt-1.5 flex gap-1">
                {FONT_SIZES.map((size) => (
                  <button
                    key={size}
                    type="button"
                    data-testid={`writer-font-${size}`}
                    onClick={() => updatePrefs({ fontSize: size })}
                    className={cn(
                      'flex h-8 flex-1 items-center justify-center rounded-md border text-xs transition-colors',
                      prefs.fontSize === size
                        ? 'border-accent bg-accent-soft text-accent'
                        : 'border-border text-muted-foreground hover:bg-muted'
                    )}
                  >
                    {size}
                  </button>
                ))}
              </div>
              <div className="mt-3 text-xs font-medium text-muted-foreground">行距</div>
              <div className="mt-1.5 flex gap-1">
                {LINE_HEIGHTS.map((lh) => (
                  <button
                    key={lh}
                    type="button"
                    data-testid={`writer-line-${lh}`}
                    onClick={() => updatePrefs({ lineHeight: lh })}
                    className={cn(
                      'flex h-8 flex-1 items-center justify-center rounded-md border text-xs transition-colors',
                      prefs.lineHeight === lh
                        ? 'border-accent bg-accent-soft text-accent'
                        : 'border-border text-muted-foreground hover:bg-muted'
                    )}
                  >
                    {lh.toFixed(1)}
                  </button>
                ))}
              </div>
            </motion.div>
          </>
        )}
      </AnimatePresence>

      {/* 作品信息面板 */}
      <AnimatePresence>
        {metaOpen && (
          <>
            <div
              className="fixed inset-0 z-30 bg-black/30 md:hidden"
              aria-hidden
              onClick={() => setMetaOpen(false)}
            />
            <motion.aside
              initial={{ x: 24, opacity: 0.9 }}
              animate={{ x: 0, opacity: 1 }}
              exit={{ x: 24, opacity: 0.9, transition: { duration: 0.12 } }}
              transition={softIn}
              data-testid="focus-meta-panel"
              className="absolute inset-y-0 right-0 z-40 flex w-full max-w-full flex-col border-l border-border bg-card shadow-2xl md:w-[400px]"
            >
              <div className="flex items-center gap-2 border-b border-border px-4 py-3">
                <span className="text-sm font-medium">作品信息</span>
                <span className="flex-1" />
                <Button variant="ghost" size="icon" onClick={() => setMetaOpen(false)} aria-label="关闭作品信息">
                  <X className="h-4 w-4" />
                </Button>
              </div>
              <div className="min-h-0 flex-1 overflow-y-auto p-4">
                {!!sourceRef?.source_title && (
                  <p className="mb-3 text-xs text-muted-foreground">来源素材：{sourceRef.source_title}</p>
                )}
                <DraftMetaForm
                  state={state}
                  setState={setState}
                  videos={videos}
                  titleOptions={titleOptions}
                  coverTextOptions={coverTextOptions}
                  tagOptions={tagOptions}
                  draft={draft}
                  onSaved={onSaved}
                  compact
                />
              </div>
            </motion.aside>
          </>
        )}
      </AnimatePresence>

      {/* AI 改写/扩写面板 */}
      <AnimatePresence>
        {ai && (
          <motion.section
            initial={{ opacity: 0, y: 14 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: 10, transition: { duration: 0.12 } }}
            transition={softIn}
            data-testid="draft-ai-panel"
            data-phase={ai.phase}
            className="absolute inset-x-3 bottom-10 z-40 mx-auto w-[min(560px,calc(100vw-24px))] overflow-hidden rounded-xl border border-border bg-card shadow-2xl"
          >
            <div className="flex items-center gap-2 border-b border-border px-3 py-2 text-xs">
              <Badge variant="secondary">{ai.mode === 'expand' ? '扩写' : '改写'}</Badge>
              {ai.phase === 'loading' ? (
                <span className="text-muted-foreground">选中 {busyAiChars} 字 · 已用 {elapsed}s</span>
              ) : (
                <span className="text-muted-foreground">
                  选中 {busyAiChars} 字{ai.phase === 'ready' ? ` → 候选 ${charCount(ai.candidate)} 字` : ''}
                </span>
              )}
              <span className="flex-1" />
              <Button variant="ghost" size="icon" className="h-7 w-7" onClick={cancelAi} aria-label="关闭 AI 面板">
                <X className="h-3.5 w-3.5" />
              </Button>
            </div>

            {ai.phase === 'loading' ? (
              <div className="flex flex-col items-center gap-2 px-4 py-6 text-sm text-muted-foreground">
                <div className="flex items-center gap-2 text-accent">
                  <LoaderCircle className="h-4 w-4 animate-spin" />
                  AI 正在{ai.mode === 'expand' ? '扩写' : '改写'}这一段…
                </div>
                <Button variant="ghost" size="sm" onClick={cancelAi}>取消</Button>
              </div>
            ) : ai.phase === 'error' ? (
              <div className="space-y-3 px-4 py-5 text-sm">
                <p className="text-warning">{ai.message}</p>
                <div className="flex justify-end gap-2">
                  <Button variant="ghost" size="sm" onClick={cancelAi}>取消</Button>
                  <Button variant="secondary" size="sm" onClick={() => void requestRewrite(ai.snap, ai.mode)}>
                    <RotateCcw className="h-3.5 w-3.5" /> 重试
                  </Button>
                </div>
              </div>
            ) : (
              <>
                <div className="max-h-[42vh] space-y-2 overflow-y-auto px-3 py-2 text-sm">
                  <div>
                    <div className="text-[11px] text-muted-foreground">原文</div>
                    <p className="whitespace-pre-wrap break-words text-muted-foreground">{ai.snap.text}</p>
                  </div>
                  <div>
                    <div className="flex items-center gap-1 text-[11px] text-muted-foreground">
                      候选 <Sparkles className="h-3 w-3 text-accent" />
                    </div>
                    <p className="whitespace-pre-wrap break-words">{ai.candidate}</p>
                  </div>
                </div>
                <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border px-3 py-2">
                  <Button variant="ghost" size="sm" onClick={cancelAi}>取消</Button>
                  <Button variant="secondary" size="sm" onClick={() => void requestRewrite(ai.snap, ai.mode)}>
                    <RotateCcw className="h-3.5 w-3.5" /> 重试
                  </Button>
                  <Button size="sm" onClick={applyAi} data-testid="draft-ai-apply">
                    <Check className="h-3.5 w-3.5" /> 替换
                  </Button>
                </div>
              </>
            )}
          </motion.section>
        )}
      </AnimatePresence>
    </div>
  )
}
