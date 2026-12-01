// R-278：专注写字号/行距偏好单测
import { describe, expect, it } from 'vitest'
import {
  FONT_SIZES,
  LINE_HEIGHTS,
  WRITER_PREFS_DEFAULT,
  WRITER_PREFS_KEY,
  normalizePrefs,
  readWriterPrefs,
  writeWriterPrefs,
  type PrefsStore
} from './writer-prefs'

function memoryStore(initial: Record<string, string> = {}): PrefsStore & { data: Record<string, string> } {
  const data = { ...initial }
  return {
    data,
    getItem: (k) => (k in data ? data[k] : null),
    setItem: (k, v) => {
      data[k] = v
    }
  }
}

describe('normalizePrefs', () => {
  it('默认 18 / 1.8', () => {
    expect(normalizePrefs(null)).toEqual(WRITER_PREFS_DEFAULT)
    expect(WRITER_PREFS_DEFAULT).toEqual({ fontSize: 18, lineHeight: 1.8 })
  })

  it('只接受档位内的值', () => {
    expect(normalizePrefs({ fontSize: 20, lineHeight: 2.2 })).toEqual({ fontSize: 20, lineHeight: 2.2 })
    for (const fontSize of [15, 19, 999]) expect(normalizePrefs({ fontSize }).fontSize).toBe(18)
    for (const lineHeight of [1.9, 3, -1]) expect(normalizePrefs({ lineHeight }).lineHeight).toBe(1.8)
    expect(FONT_SIZES).toContain(22)
    expect(LINE_HEIGHTS).toContain(1.6)
  })

  it('脏类型（字符串/NaN/数组）回默认', () => {
    expect(normalizePrefs({ fontSize: '20', lineHeight: '1.8' })).toEqual(WRITER_PREFS_DEFAULT)
    expect(normalizePrefs({ fontSize: Number.NaN })).toEqual(WRITER_PREFS_DEFAULT)
    expect(normalizePrefs('oops')).toEqual(WRITER_PREFS_DEFAULT)
  })
})

describe('readWriterPrefs / writeWriterPrefs', () => {
  it('没有存储或没有值 → 默认', () => {
    expect(readWriterPrefs(null)).toEqual(WRITER_PREFS_DEFAULT)
    expect(readWriterPrefs(memoryStore())).toEqual(WRITER_PREFS_DEFAULT)
  })

  it('坏 JSON → 默认，不抛错', () => {
    expect(readWriterPrefs(memoryStore({ [WRITER_PREFS_KEY]: '{oops' }))).toEqual(WRITER_PREFS_DEFAULT)
  })

  it('写入后读回一致，越界值落盘前夹紧', () => {
    const store = memoryStore()
    expect(writeWriterPrefs({ fontSize: 22, lineHeight: 2 }, store)).toEqual({ fontSize: 22, lineHeight: 2 })
    expect(readWriterPrefs(store)).toEqual({ fontSize: 22, lineHeight: 2 })

    expect(writeWriterPrefs({ fontSize: 99, lineHeight: 9 }, store)).toEqual(WRITER_PREFS_DEFAULT)
    expect(readWriterPrefs(store)).toEqual(WRITER_PREFS_DEFAULT)
  })

  it('存储抛错（隐私模式）不影响返回', () => {
    const store: PrefsStore = {
      getItem: () => null,
      setItem: () => {
        throw new Error('QuotaExceededError')
      }
    }
    expect(writeWriterPrefs({ fontSize: 20, lineHeight: 1.6 }, store)).toEqual({ fontSize: 20, lineHeight: 1.6 })
  })
})
