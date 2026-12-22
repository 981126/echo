import { useState, type ReactNode } from 'react'
import { coverThumb } from '@/lib/covers'

/**
 * R-249：封面图统一兜底，避免出现浏览器「裂图」。
 *
 * 1) 先按显示宽度取缩略图（本地 `/covers/*` 会追加 `?w=`）；
 * 2) 缩略图加载/解码失败（历史坏缩略图缓存、缩略生成失败）→ 回退**原图**（URL 不同，跳过坏缓存）；
 * 3) 原图仍失败时依次尝试其余候选，全部失败才渲染传入的占位内容。
 */
export function CoverImage({
  url,
  candidates,
  alt,
  width = 400,
  className,
  placeholder = null
}: {
  url?: string | null
  candidates?: string[]
  alt: string
  width?: number
  className?: string
  placeholder?: ReactNode
}) {
  const sources = [
    ...new Set([url, ...(candidates || [])].flatMap((src) => (src ? [coverThumb(src, width), src] : [])))
  ]
  const key = JSON.stringify(sources)
  const [failure, setFailure] = useState({ key, next: 0 })
  const index = failure.key === key ? failure.next : 0

  if (!sources[index]) return <>{placeholder}</>
  const fail = () => setFailure({ key, next: index + 1 })
  return (
    <img
      key={sources[index]}
      src={sources[index]}
      alt={alt}
      loading="lazy"
      decoding="async"
      referrerPolicy="no-referrer"
      className={className}
      onError={fail}
      onLoad={(event) => {
        // 少数浏览器对损坏图片只触发 load、naturalWidth=0，按失败处理
        if (!event.currentTarget.naturalWidth) fail()
      }}
    />
  )
}
