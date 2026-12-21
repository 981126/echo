import { createContext } from 'react'
import type { DraftEditState } from './edit-state'
import type { Draft } from './types'

export function editSnapshot(d: Draft): DraftEditState {
  return {
    id: d.id,
    title: d.title || '',
    cover_text: d.cover_text || '',
    script: d.script === '（正在整理创作思路…）' ? '' : d.script || '',
    video_id: d.video_id ?? null,
    tagsText: (d.tags || []).join(', '),
    publish_platform: d.publish_platform || '',
    publish_url: d.publish_url || '',
    published_at: d.published_at || ''
  }
}

export function revisionHeaders(revision: string | undefined) {
  if (!revision) throw Object.assign(new Error('请先核对稿件最新版本'), { status: 409 })
  return { 'X-Expected-Draft-Revision': revision }
}

export const PublishRevision = createContext<{
  prepare: () => Promise<string>
  applied: (revision: string) => Promise<void>
  onError: (error: unknown) => void
} | null>(null)
