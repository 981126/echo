import type { NavigateFunction } from 'react-router-dom'
import { apiJson } from '@/api/client'
import { toast } from '@/components/ui/toaster'

export async function openWorkTarget(target: string, navigate: NavigateFunction) {
  const match = /^\/drafts\?id=(\d+)$/.exec(target)
  if (!match) {
    if (target) void navigate(target)
    return
  }
  const origin = location.hash
  try {
    const draft = await apiJson<{ id: number }>(`/api/drafts/${match[1]}`)
    if (draft.id !== Number(match[1])) throw new Error()
    if (location.hash === origin) void navigate(target)
  } catch {
    toast.warning('暂无法打开这篇文案，请检查当前主博主和稿件状态')
  }
}
