// R-278：斜杠命令菜单视图（独立文件，避免 Fast Refresh 把「组件 + 扩展工厂」混在一个模块里）
import { forwardRef, useEffect, useImperativeHandle, useState } from 'react'
import type { Editor } from '@tiptap/core'
import type { LucideIcon } from 'lucide-react'
import { cn } from '@/lib/utils'

export interface SlashItem {
  title: string
  hint: string
  keywords: string[]
  icon: LucideIcon
  run: (editor: Editor) => void
}

export interface SlashMenuHandle {
  onKeyDown: (props: { event: KeyboardEvent }) => boolean
}

export interface MenuProps {
  items: SlashItem[]
  command: (item: SlashItem) => void
}

export const SlashMenuView = forwardRef<SlashMenuHandle, MenuProps>(function SlashMenuViewInner({ items, command }, ref) {
  const [index, setIndex] = useState(0)

  useEffect(() => {
    setIndex((i) => Math.min(i, Math.max(0, items.length - 1)))
  }, [items])

  useImperativeHandle(
    ref,
    () => ({
      onKeyDown: ({ event }) => {
        if (!items.length) return event.key === 'Enter' || event.key === 'Escape'
        if (event.key === 'ArrowUp') {
          setIndex((i) => (i + items.length - 1) % items.length)
          return true
        }
        if (event.key === 'ArrowDown') {
          setIndex((i) => (i + 1) % items.length)
          return true
        }
        if (event.key === 'Enter') {
          const item = items[index]
          if (item) command(item)
          return true
        }
        return event.key === 'Escape'
      }
    }),
    [items, index, command]
  )

  return (
    <div
      data-testid="slash-menu"
      className="w-56 overflow-hidden rounded-lg border border-border bg-card p-1 shadow-xl"
    >
      {items.length === 0 ? (
        <div className="px-2 py-2 text-xs text-muted-foreground">没有匹配的命令</div>
      ) : (
        items.map((item, i) => {
          const Icon = item.icon
          return (
            <button
              key={item.title}
              type="button"
              data-testid={`slash-item-${item.title}`}
              onMouseDown={(e) => e.preventDefault()}
              onMouseEnter={() => setIndex(i)}
              onClick={() => command(item)}
              className={cn(
                'flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-xs transition-colors',
                i === index ? 'bg-accent-soft text-accent' : 'text-foreground hover:bg-muted'
              )}
            >
              <Icon className="h-3.5 w-3.5 shrink-0" />
              <span className="flex-1">{item.title}</span>
              <span className="text-[10px] text-muted-foreground">{item.hint}</span>
            </button>
          )
        })
      )}
    </div>
  )
})

