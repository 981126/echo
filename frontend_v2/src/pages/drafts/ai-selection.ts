// R-278：选中段落 AI 改写/扩写的纯逻辑层（不碰 React/DOM，便于 vitest 断言）
//
// 设计口径（见 development-design/R-278 §5.9 / §5.13）：
// - 快照记 from/to/text，替换前必须逐字校验，防止 AI 返回期间正文被改过；
// - 上下文各取 200 字，客户端裁剪一次、服务端再夹一次；
// - 同一文本块内只做行内替换，跨块才拆段落，避免把行内选区撑成多个块。
import type { Editor, JSONContent } from '@tiptap/core'

export type RewriteMode = 'rewrite' | 'expand'

export const MAX_SELECTION_CHARS = 2000
export const MAX_CONTEXT_CHARS = 200
export const MAX_TITLE_CHARS = 120

export interface SelectionSnapshot {
  from: number
  to: number
  text: string
  before: string
  after: string
}

export interface RewritePayload {
  text: string
  before: string
  after: string
  title: string
  mode: RewriteMode
}

/** 取选区快照；空选区/纯空白返回 null。前后各看 400 字窗口，再裁到靠近选区的 200 字。 */
export function captureSelection(editor: Editor): SelectionSnapshot | null {
  const { from, to } = editor.state.selection
  if (from === to) return null
  const text = editor.state.doc.textBetween(from, to, '\n')
  if (!text.trim()) return null
  const size = editor.state.doc.content.size
  const before = editor.state.doc.textBetween(Math.max(0, from - 400), from, '\n').slice(-MAX_CONTEXT_CHARS)
  const after = editor.state.doc.textBetween(to, Math.min(size, to + 400), '\n').slice(0, MAX_CONTEXT_CHARS)
  return { from, to, text, before, after }
}

/** 按码点计数（中文/emoji 都算 1 个字），与后端 Python len 口径一致 */
export function isSelectionTooLong(text: string): boolean {
  return Array.from(text).length > MAX_SELECTION_CHARS
}

export function buildRewritePayload(snap: SelectionSnapshot, title: string, mode: RewriteMode): RewritePayload {
  return {
    text: snap.text,
    before: snap.before.slice(-MAX_CONTEXT_CHARS),
    after: snap.after.slice(0, MAX_CONTEXT_CHARS),
    title: (title || '').trim().slice(0, MAX_TITLE_CHARS),
    mode
  }
}

/** 接口返回的候选：非字符串/纯空白视为失败，由调用方展示可重试错误 */
export function readCandidate(raw: unknown): string {
  const text = typeof raw === 'string' ? raw.trim() : ''
  if (!text) throw new Error('AI 改写失败，请重试')
  return text
}

/** 替换前校验：选区文字必须与快照逐字一致；正文变过就放弃替换 */
export function isSnapshotIntact(editor: Editor, snap: SelectionSnapshot): boolean {
  return editor.state.doc.textBetween(snap.from, snap.to, '\n') === snap.text
}

export type ReplacementPlan =
  | { kind: 'inline'; text: string }
  | { kind: 'blocks'; paragraphs: string[][] }

/**
 * 同块选区 → 单个文本节点（多行压成空格，避免把行内选段撑成多个块）；
 * 跨块选区 → 按空行拆段、段内单换行保留为硬换行。
 */
export function replacementPlan(sameTextblock: boolean, candidate: string): ReplacementPlan {
  const text = (candidate || '').replace(/\r\n/g, '\n').trim()
  if (sameTextblock) return { kind: 'inline', text: text.replace(/\s+/g, ' ').trim() }
  const paragraphs = text
    .split(/\n\s*\n/)
    .map((p) => p.split('\n').map((line) => line.trim()))
    .filter((lines) => lines.some(Boolean))
  return { kind: 'blocks', paragraphs: paragraphs.length ? paragraphs : [['']] }
}

/** 段落数组 → Tiptap JSON：段内多行用 hardBreak，空段保留为空段落 */
export function paragraphsToContent(paragraphs: string[][]): JSONContent[] {
  return paragraphs.map((lines) => {
    const content: JSONContent[] = []
    lines.forEach((line, i) => {
      if (i > 0) content.push({ type: 'hardBreak' })
      if (line) content.push({ type: 'text', text: line })
    })
    return content.length ? { type: 'paragraph', content } : { type: 'paragraph' }
  })
}
