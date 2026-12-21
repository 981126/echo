// R-213：草稿的本地「未同步副本」——断网 / 后端不可达时先把改动留在浏览器里，服务器确认落库后再清掉。
// R-288：当前窗口的暂存副本独立管理，旧单键副本只能显式查看。
// 读/写/删都不抛：隐私模式、配额满、手改过 localStorage 都不该影响正常保存。
import { randomUuid } from '@/lib/uuid'
import type { DraftEditState } from './edit-drawer'

export const LOCAL_COPY_KEY = 'echo_v2_draft_local_copy'

export interface LocalDraftCopy {
  /** 编辑器内容快照 */
  state: DraftEditState
  /** 写入时间（ISO 字符串，UI 显示「HH:MM 保存」） */
  at: string
  /** 这份副本对应的草稿 id（0 = 还没在服务端建过稿） */
  id: number
  revision?: string
  sequence?: number
  key?: string
  operation?: string
}

/** 兜底解析：字段缺失/类型不对一律降级成空串，绝不把坏数据灌进编辑器 */
function normalizeState(raw: unknown): DraftEditState | null {
  if (!raw || typeof raw !== 'object') return null
  const s = raw as Record<string, unknown>
  const str = (v: unknown) => (typeof v === 'string' ? v : '')
  const videoId = s.video_id
  return {
    id: Number(s.id) || 0,
    title: str(s.title),
    cover_text: str(s.cover_text),
    script: str(s.script),
    video_id: videoId == null || videoId === '' ? null : Number(videoId) || null,
    tagsText: str(s.tagsText),
    publish_platform: str(s.publish_platform),
    publish_url: str(s.publish_url),
    published_at: str(s.published_at)
  }
}

export function readLocalCopy(key = LOCAL_COPY_KEY): LocalDraftCopy | null {
  try {
    const raw = window.localStorage.getItem(key)
    if (!raw) return null
    const data = JSON.parse(raw) as Record<string, unknown>
    const state = normalizeState(data?.state)
    if (!state) return null
    return {
      state, key, at: typeof data.at === 'string' ? data.at : '', id: Number(data.id) || 0,
      sequence: Number(data.sequence) || 0,
      revision: typeof data.revision === 'string' ? data.revision : undefined,
      operation: typeof data.operation === 'string' ? data.operation : undefined
    }
  } catch {
    return null
  }
}

export function writeLocalCopy(copy: LocalDraftCopy, key = LOCAL_COPY_KEY): void {
  try {
    window.localStorage.setItem(key, JSON.stringify(copy))
  } catch {
    /* 配额满 / 隐私模式：本地兜底失败不该阻断保存主路径 */
  }
}

export function clearLocalCopy(key = LOCAL_COPY_KEY): void {
  try {
    window.localStorage.removeItem(key)
  } catch {
    /* ignore */
  }
}

// 复制标签页也会复制 sessionStorage。仅真正刷新时延用窗口编号。
function documentId(): string {
  const name = 'echo:writer-window'
  const id = randomUuid()
  try {
    const nav = performance.getEntriesByType?.('navigation')[0] as PerformanceNavigationTiming | undefined
    const existing = nav?.type === 'reload' && sessionStorage.getItem(name)
    if (existing) return existing
    sessionStorage.setItem(name, id)
  } catch { /* 禁用存储时仍隔离当前页面 */ }
  return id
}

const windowId = documentId()

export function createDraftCopies(owner: number, draftId: number) {
  const prefix = `${LOCAL_COPY_KEY}:${owner}:${windowId}:`
  const temp = 'new-' + randomUuid()
  let key = prefix + (draftId || temp)
  let sequence = 0
  function recover(): LocalDraftCopy | null {
    try {
      const keys = draftId ? [key] : Object.keys(localStorage).filter(k => k.startsWith(prefix + 'new-'))
      const copy = keys.map(k => readLocalCopy(k)).filter((c): c is LocalDraftCopy => !!c && c.id === draftId)
        .sort((a,b) => b.at.localeCompare(a.at))[0]
      if (copy) {
        key = copy.key!
        sequence = copy.sequence || 0
        return copy
      }
      const legacy = readLocalCopy()
      return legacy && legacy.id === draftId ? legacy : null
    } catch { return null }
  }
  return {
    get key() { return key },
    recover,
    write(state: DraftEditState, id: number, revision?: string, operation?: string) {
      const previous = key
      if (id) key = prefix + id
      writeLocalCopy({ state: { ...state, id }, id, at: new Date().toISOString(), sequence: ++sequence, revision, operation }, key)
      if (key !== previous && readLocalCopy(key)) clearLocalCopy(previous)
    },
    clear() {
      if (readLocalCopy(key)?.sequence === sequence) clearLocalCopy(key)
    }
  }
}
