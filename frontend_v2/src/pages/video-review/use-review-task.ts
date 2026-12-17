import { apiJson } from '@/api/client'

export interface TaskState {
  id: number
  status: string
  progress: number
  note: string
  error?: string
  result?: string
}

export async function waitForReviewTask(
  taskId: number,
  signal?: AbortSignal,
  onProgress?: (task: TaskState) => void
): Promise<TaskState> {
  for (;;) {
    signal?.throwIfAborted()
    const task = await apiJson<TaskState>(`/api/tasks/${taskId}`, { signal })
    signal?.throwIfAborted()
    if (task.status === 'done') return task
    if (['failed', 'cancelled', 'canceled'].includes(task.status)) throw new Error(task.error || '分析失败，请稍后重试')
    onProgress?.(task)
    await new Promise<void>((resolve) => window.setTimeout(resolve, 1000))
  }
}
