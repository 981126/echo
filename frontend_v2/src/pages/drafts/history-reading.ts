import { createContext, useContext, useLayoutEffect, useState } from 'react'

export interface ReadingPosition {
  top?: number
  fields: Map<string, unknown>
}

export const ReadingContext = createContext<ReadingPosition | null>(null)

// 按创作记录保留阅读选择，随抽屉关闭一起丢弃。独立面板可直接使用本地状态。
export function useReadingState<T>(key: string, initial: T) {
  const saved = useContext(ReadingContext)
  const [value, setValue] = useState<T>(() => (saved?.fields.has(key) ? (saved.fields.get(key) as T) : initial))
  useLayoutEffect(() => {
    saved?.fields.set(key, value)
  }, [key, saved, value])
  return [value, setValue] as const
}
