// R-278：选中段落 AI 改写/扩写纯逻辑单测
import { describe, expect, it } from 'vitest'
import type { Editor } from '@tiptap/core'
import {
  MAX_CONTEXT_CHARS,
  MAX_SELECTION_CHARS,
  buildRewritePayload,
  isSelectionTooLong,
  isSnapshotIntact,
  paragraphsToContent,
  readCandidate,
  replacementPlan,
  type SelectionSnapshot
} from './ai-selection'

function snap(patch: Partial<SelectionSnapshot> = {}): SelectionSnapshot {
  return { from: 3, to: 9, text: '很多人以为考研是唯一出路', before: '前文', after: '后文', ...patch }
}

function fakeEditor(textBetween: () => string): Editor {
  return { state: { doc: { textBetween } } } as unknown as Editor
}

describe('buildRewritePayload', () => {
  it('前后文各裁到 200 字，且保留靠近选区的部分', () => {
    const before = '甲'.repeat(500) + '乙'.repeat(50) // 只有最后 200 字应保留
    const after = '丙'.repeat(50) + '丁'.repeat(500) // 只有最前 200 字应保留
    const payload = buildRewritePayload(snap({ before, after }), '  标题  ', 'expand')
    expect(payload.before).toBe(before.slice(-MAX_CONTEXT_CHARS))
    expect(payload.after).toBe(after.slice(0, MAX_CONTEXT_CHARS))
    expect(payload.title).toBe('标题')
    expect(payload.mode).toBe('expand')
    expect(payload.text).toBe('很多人以为考研是唯一出路')
  })

  it('标题截到 120 字，空标题原样为空', () => {
    expect(buildRewritePayload(snap(), '标'.repeat(200), 'rewrite').title).toHaveLength(120)
    expect(buildRewritePayload(snap(), '', 'rewrite').title).toBe('')
  })
})

describe('isSelectionTooLong', () => {
  it('2000 字以内可用，2001 字拒绝（按码点）', () => {
    expect(isSelectionTooLong('字'.repeat(MAX_SELECTION_CHARS))).toBe(false)
    expect(isSelectionTooLong('字'.repeat(MAX_SELECTION_CHARS + 1))).toBe(true)
    expect(isSelectionTooLong('😀'.repeat(MAX_SELECTION_CHARS + 1))).toBe(true)
  })
})

describe('readCandidate', () => {
  it('非空字符串去空白；空/非字符串报可重试错误', () => {
    expect(readCandidate('  改写后的句子 \n')).toBe('改写后的句子')
    expect(() => readCandidate('')).toThrow('AI 改写失败，请重试')
    expect(() => readCandidate(null)).toThrow('AI 改写失败，请重试')
    expect(() => readCandidate(42)).toThrow('AI 改写失败，请重试')
  })
})

describe('isSnapshotIntact', () => {
  it('选区文字逐字一致才算有效', () => {
    expect(isSnapshotIntact(fakeEditor(() => '很多人以为考研是唯一出路'), snap())).toBe(true)
    expect(isSnapshotIntact(fakeEditor(() => '很多人以为考研是唯一路'), snap())).toBe(false)
  })
})

describe('replacementPlan', () => {
  it('同一文本块内 → 行内文本（多行压成空格）', () => {
    expect(replacementPlan(true, '第一行\n第二行')).toEqual({ kind: 'inline', text: '第一行 第二行' })
    expect(replacementPlan(true, '  单个句子  ')).toEqual({ kind: 'inline', text: '单个句子' })
  })

  it('跨块 → 按空行拆段；单换行留在段内；空段丢弃', () => {
    expect(replacementPlan(false, '第一段\n\n\n第二段\n第二行\n\n第三段')).toEqual({
      kind: 'blocks',
      paragraphs: [['第一段'], ['第二段', '第二行'], ['第三段']]
    })
  })

  it('CRLF 归一；全空候选保留一个空段落', () => {
    expect(replacementPlan(false, '甲\r\n\r\n乙')).toEqual({ kind: 'blocks', paragraphs: [['甲'], ['乙']] })
    expect(replacementPlan(false, '   ')).toEqual({ kind: 'blocks', paragraphs: [['']] })
  })
})

describe('paragraphsToContent', () => {
  it('段内多行转 hardBreak，单行只出 text，空段保留空 paragraph', () => {
    expect(paragraphsToContent([['第一行', '第二行'], ['']])).toEqual([
      {
        type: 'paragraph',
        content: [{ type: 'text', text: '第一行' }, { type: 'hardBreak' }, { type: 'text', text: '第二行' }]
      },
      { type: 'paragraph' }
    ])
  })
})
