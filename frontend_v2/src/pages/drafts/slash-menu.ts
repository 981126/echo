// R-278：斜杠命令（/）扩展
//
// 触发：空段落行首输入 `/`（@tiptap/suggestion 负责匹配与键盘事件）；
// UI：菜单挂到 body + fixed 定位，避免被专注模式的滚动容器裁切。
import { Extension } from '@tiptap/core'
import { ReactRenderer } from '@tiptap/react'
import Suggestion, { type SuggestionOptions, type SuggestionProps } from '@tiptap/suggestion'
import { SlashMenuView, type MenuProps, type SlashItem, type SlashMenuHandle } from './slash-menu-view'

export type { SlashItem, SlashMenuHandle } from './slash-menu-view'

/** 把菜单挂到 body 上；滚动/退出时销毁（不缓存 DOM，避免悬空节点） */
function suggestionRender(): NonNullable<SuggestionOptions<SlashItem>['render']> {
  return () => {
    let component: ReactRenderer<SlashMenuHandle, MenuProps> | null = null
    let el: HTMLDivElement | null = null
    let latest: SuggestionProps<SlashItem> | null = null

    const place = (props: SuggestionProps<SlashItem>) => {
      if (!el) return
      const rect = props.clientRect?.()
      if (!rect) return
      const width = 224
      const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8))
      const flip = rect.bottom + 300 > window.innerHeight
      el.style.left = `${left}px`
      el.style.top = `${flip ? rect.top - 6 : rect.bottom + 6}px`
      el.style.transform = flip ? 'translateY(-100%)' : 'none'
    }

    const close = () => {
      component?.destroy()
      component = null
      el?.remove()
      el = null
    }

    // 滚动时按最新光标位置重排（不关闭菜单：浏览器/输入法会自动滚一下，关掉会让菜单刚出现就消失）
    const onScroll = () => {
      if (latest) place(latest)
    }

    return {
      onStart: (props) => {
        el = document.createElement('div')
        el.style.position = 'fixed'
        el.style.zIndex = '60'
        document.body.appendChild(el)
        component = new ReactRenderer(SlashMenuView, { props, editor: props.editor })
        el.appendChild(component.element)
        latest = props
        place(props)
        window.addEventListener('scroll', onScroll, true)
      },
      onUpdate: (props) => {
        latest = props
        component?.updateProps(props)
        place(props)
      },
      onKeyDown: ({ event }) => {
        if (event.key === 'Escape') {
          close()
          return true
        }
        return component?.ref?.onKeyDown({ event }) ?? false
      },
      onExit: () => {
        window.removeEventListener('scroll', onScroll, true)
        latest = null
        close()
      }
    }
  }
}

/**
 * 创建斜杠命令扩展。`getItems` 每次打开菜单时读取最新命令表，
 * 这样命令闭包可以安全地引用组件内的上传函数。
 */
export function createSlashExtension(getItems: () => SlashItem[]) {
  return Extension.create({
    name: 'slashCommand',
    addProseMirrorPlugins() {
      return [
        Suggestion<SlashItem, SlashItem>({
          editor: this.editor,
          char: '/',
          startOfLine: true,
          allowSpaces: false,
          // 只在「空段落行首」触发：段落里已有文字时，"/" 按普通字符输入
          allow: ({ state, range }) => {
            const $from = state.doc.resolve(range.from)
            if (!$from.parent.isTextblock || $from.parentOffset !== 0) return false
            const after = state.doc.textBetween(range.to, $from.end(), '\n')
            return after.trim() === ''
          },
          command: ({ editor, range, props }) => {
            editor.chain().focus().deleteRange(range).run()
            props.run(editor)
          },
          items: ({ query }) => {
            const q = query.trim().toLowerCase()
            const items = getItems()
            if (!q) return items
            return items.filter((item) => `${item.title} ${item.keywords.join(' ')}`.toLowerCase().includes(q))
          },
          render: suggestionRender()
        })
      ]
    }
  })
}
