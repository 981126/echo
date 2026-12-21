import { useEffect } from 'react'
import { type QueryClient, useQueryClient } from '@tanstack/react-query'
import { connectEvents, disconnectEvents, subscribeEvents } from '@/api/sse'
import type { EchoEvent, SyncJobEvent } from '@/api/types'

export function refreshCreatorData(qc: QueryClient, clearInactive = false): void {
  for (const key of ['creators', 'benchmark', 'library', 'videos', 'works', 'account-posts', 'dashboard']) {
    // 删除后离开管理页时，避免已隐藏对象从其他页面缓存中短暂出现。
    if (clearInactive) qc.removeQueries({ queryKey: [key], type: 'inactive' })
    void qc.invalidateQueries({ queryKey: [key] })
  }
}

// 全局 SSE：挂载即连接；事件驱动相关 query 失效刷新
export function useEventStream(onEvent?: (ev: EchoEvent) => void) {
  const qc = useQueryClient()

  useEffect(() => {
    connectEvents()
    const off = subscribeEvents((ev) => {
      if (ev.type === 'notification.new') {
        qc.invalidateQueries({ queryKey: ['notifications'] })
      } else if (ev.type === 'task.update') {
        qc.invalidateQueries({ queryKey: ['tasks'] })
      } else if (ev.type === 'sync.job') {
        qc.invalidateQueries({ queryKey: ['sync-jobs'] })
        const job = ev.data as SyncJobEvent
        if (job.job_type === 'restore' && ['done', 'failed'].includes(job.status)) refreshCreatorData(qc)
      }
      onEvent?.(ev)
    })
    return () => {
      off()
      disconnectEvents()
    }
  }, [qc, onEvent])
}
