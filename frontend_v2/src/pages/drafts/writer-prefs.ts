// R-278：专注写作的字号/行距偏好（纯逻辑，便于 vitest 离线断言）
//
// 只存浏览器 localStorage：换设备不跟、不落库；读到坏 JSON / 越界值时回默认，绝不抛错。
export const FONT_SIZES = [16, 18, 20, 22] as const
export const LINE_HEIGHTS = [1.6, 1.8, 2.0, 2.2] as const
export const WRITER_PREFS_KEY = 'echo_v2_writer_prefs'

export interface WriterPrefs {
  fontSize: number
  lineHeight: number
}

export const WRITER_PREFS_DEFAULT: WriterPrefs = { fontSize: 18, lineHeight: 1.8 }

export interface PrefsStore {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
}

function defaultStore(): PrefsStore | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage
  } catch {
    return null
  }
}

/** 任意输入 → 合法偏好：只认数字且在档位内，其余一律回默认值（含 NaN/字符串/负数/数组） */
export function normalizePrefs(input: unknown): WriterPrefs {
  const raw = (input && typeof input === 'object' ? input : {}) as Record<string, unknown>
  const fontSize = typeof raw.fontSize === 'number' ? raw.fontSize : Number.NaN
  const lineHeight = typeof raw.lineHeight === 'number' ? raw.lineHeight : Number.NaN
  return {
    fontSize: (FONT_SIZES as readonly number[]).includes(fontSize) ? fontSize : WRITER_PREFS_DEFAULT.fontSize,
    lineHeight: (LINE_HEIGHTS as readonly number[]).includes(lineHeight)
      ? lineHeight
      : WRITER_PREFS_DEFAULT.lineHeight
  }
}

export function readWriterPrefs(store: PrefsStore | null = defaultStore()): WriterPrefs {
  if (!store) return { ...WRITER_PREFS_DEFAULT }
  try {
    const raw = store.getItem(WRITER_PREFS_KEY)
    if (!raw) return { ...WRITER_PREFS_DEFAULT }
    return normalizePrefs(JSON.parse(raw))
  } catch {
    return { ...WRITER_PREFS_DEFAULT }
  }
}

/** 写入前夹紧；存储不可用（隐私模式/配额满）时静默降级，本次会话仍用返回值 */
export function writeWriterPrefs(prefs: WriterPrefs, store: PrefsStore | null = defaultStore()): WriterPrefs {
  const next = normalizePrefs(prefs)
  try {
    store?.setItem(WRITER_PREFS_KEY, JSON.stringify(next))
  } catch {
    /* 浏览器不让写就不写，不影响本次使用 */
  }
  return next
}
