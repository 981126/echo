import type { InfiniteData, QueryClient } from '@tanstack/react-query'
import { apiJson } from '@/api/client'
import { refreshCreatorData } from '@/hooks/use-events'
import { cardTarget, isDeleted, type CardItem, type Filters, type LibraryPage } from './types'

export async function changeVisibility(item: CardItem, operation: string): Promise<boolean> {
  if (!isDeleted(item)) {
    const url =
      item.kind === 'local'
        ? `/api/videos/${item.id}`
        : `/api/works/${item.id}?kind=${item.type === 'work' ? 'work' : 'post'}`
    await apiJson(url, { method: 'DELETE' })
    return true
  }
  if (!item.restore_version) throw new Error('无法恢复，请刷新后核对')
  const result = await apiJson<{ ok: boolean; changed: boolean }>('/api/library/restore', {
    method: 'POST',
    body: JSON.stringify({
      ...cardTarget(item),
      creator_id: item.creator_id ?? null,
      restore_version: item.restore_version
    }),
    headers: { 'Idempotency-Key': operation }
  })
  if (!result.ok) throw new Error('未能确认恢复结果')
  return result.changed
}

export async function updateVisibility(qc: QueryClient, keys: Set<string>, restore: boolean, owner: number) {
  if (!keys.size) return
  const scope = { queryKey: ['library', owner] }
  await qc.cancelQueries(scope)
  // 只改动已经加载的命中项，另一范围的分页、标签与总数由后端重新计算。
  for (const [key, data] of qc.getQueriesData<InfiniteData<LibraryPage>>(scope)) {
    if (!data) continue
    const range = (key[2] as Filters).deletion
    if (range === (restore ? 'normal' : 'deleted')) continue
    const count = data.pages.reduce((n, p) => n + p.items.filter((it) => keys.has(it.key)).length, 0)
    if (!count) continue
    const removed = range === 'all' ? 0 : count
    qc.setQueryData(key, {
      ...data,
      pages: data.pages.map((page) => ({
        ...page,
        items: removed
          ? page.items.filter((it) => !keys.has(it.key))
          : page.items.map((it) =>
              keys.has(it.key)
                ? {
                    ...it,
                    deletion_state: restore ? 'normal' : 'deleted',
                    deleted_platforms: restore ? [] : it.platforms,
                    restore_version: null
                  }
                : it
            ),
        total: Math.max(0, page.total - removed),
        filtered_total: Math.max(0, page.filtered_total - removed)
      }))
    })
  }
  refreshCreatorData(qc)
}
