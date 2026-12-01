import { useEffect, useMemo, useRef, useState, type MutableRefObject } from 'react'
import { useEditor, EditorContent, type Editor } from '@tiptap/react'
import { BubbleMenu } from '@tiptap/react/menus'
import StarterKit from '@tiptap/starter-kit'
import Image from '@tiptap/extension-image'
import Placeholder from '@tiptap/extension-placeholder'
import { TableKit } from '@tiptap/extension-table'
import { TaskItem, TaskList } from '@tiptap/extension-list'
import { Markdown } from '@tiptap/markdown'
import {
  Bold,
  Italic,
  Strikethrough,
  Heading2,
  Heading3,
  Quote,
  List,
  ListOrdered,
  Code,
  Minus,
  Table,
  Link2,
  ImagePlus,
  Undo2,
  Redo2,
  LoaderCircle,
  Sparkles
} from 'lucide-react'
import { cn } from '@/lib/utils'
import { uploadFile } from '@/api/client'
import { toast } from '@/components/ui/toaster'
import { createSlashExtension, type SlashItem } from './slash-menu'
import type { RewriteMode } from './ai-selection'

// R-150 对齐：对外仍是 Markdown 字符串，drafts.script 契约不变
// R-278：新增 floating（专注模式：隐藏常驻工具栏、选中出气泡、行首 / 命令）/ readOnly / 自动聚焦 / AI 动作
export function ScriptEditor({
  value,
  onChange,
  placeholder = '在这里撰写 / 改写脚本',
  floating = false,
  readOnly = false,
  autoFocus = false,
  editorRef,
  onAiAction
}: {
  value: string
  onChange: (v: string) => void
  placeholder?: string
  floating?: boolean
  readOnly?: boolean
  autoFocus?: boolean
  editorRef?: MutableRefObject<Editor | null>
  onAiAction?: (mode: RewriteMode) => void
}) {
  const imgInput = useRef<HTMLInputElement>(null)
  // R-243：记住「自己 onUpdate 发出的 markdown」，外部 value 同步时先做 O(1) 比较，
  // 避免每键再调一次 editor.getMarkdown()（原来每个按键全量序列化两次）。
  const lastEmittedRef = useRef('')
  const [uploading, setUploading] = useState(false)
  const slashItemsRef = useRef<SlashItem[]>([])

  const editor = useEditor({
    immediatelyRender: false,
    content: value || '',
    contentType: 'markdown',
    extensions: [
      StarterKit.configure({ link: { openOnClick: false, autolink: true } }),
      Image.configure({ inline: false, allowBase64: false }),
      Placeholder.configure({ placeholder }),
      TableKit.configure({ table: { resizable: false } }),
      TaskList,
      TaskItem,
      Markdown,
      ...(floating ? [createSlashExtension(() => slashItemsRef.current)] : [])
    ],
    editorProps: {
      attributes: { class: 'prose-echo' },
      handlePaste: (_view, event) => {
        const file = firstImageFile(event.clipboardData)
        if (!file) return false
        event.preventDefault()
        void uploadAndInsert(file)
        return true
      },
      handleDrop: (_view, event, _slice, moved) => {
        if (moved) return false
        const file = firstImageFile(event.dataTransfer)
        if (!file) return false
        event.preventDefault()
        void uploadAndInsert(file)
        return true
      }
    },
    onUpdate: ({ editor }) => {
      const markdown = editor.getMarkdown()
      lastEmittedRef.current = markdown
      onChange(markdown)
    }
  })

  // 外部换稿（AI 回填/切换草稿）时同步；自己敲字触发的回写不重设，避免光标跳走。
  // R-243：先用 lastEmittedRef 判断「这次 value 变化是否就是自己刚发出的」——是则直接返回，
  // 不再为每个按键做第二次全量 getMarkdown()；外部改稿路径语义不变（仍比对内容后 setContent）。
  useEffect(() => {
    if (!editor) return
    const next = value || ''
    if (next === lastEmittedRef.current) return
    if (next === editor.getMarkdown()) {
      lastEmittedRef.current = next
      return
    }
    editor.commands.setContent(next, { contentType: 'markdown', emitUpdate: false })
    lastEmittedRef.current = next
  }, [editor, value])

  // R-278：AI 请求 / AI 讨论进行中只读（选区不漂移）
  useEffect(() => {
    if (!editor) return
    editor.setEditable(!readOnly)
  }, [editor, readOnly])

  // R-278：专注模式下把实例交给上层，替换 AI 候选时需要定位选区
  useEffect(() => {
    if (!editor || !editorRef) return
    editorRef.current = editor
    return () => {
      if (editorRef.current === editor) editorRef.current = null
    }
  }, [editor, editorRef])

  // R-278：新建空白稿进入专注后光标直接落在正文
  useEffect(() => {
    if (!editor || !autoFocus) return
    if (value.trim()) return
    editor.commands.focus('end')
    // 只在实例就绪时执行一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editor])

  function firstImageFile(data?: DataTransfer | null): File | null {
    const files = data?.files || []
    for (const f of Array.from(files)) {
      if (f.type?.startsWith('image/')) return f
    }
    return null
  }

  async function uploadAndInsert(file: File) {
    setUploading(true)
    try {
      const r = await uploadFile<{ url: string }>('/api/uploads/image', file)
      editor?.chain().focus().setImage({ src: r.url, alt: '图片' }).run()
      toast.success('图片已插入')
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setUploading(false)
    }
  }

  function run(fn: (e: Editor) => void) {
    if (editor) fn(editor)
  }

  function setLink() {
    if (!editor) return
    const prev = editor.getAttributes('link').href || ''
    const url = window.prompt('链接地址', prev)
    if (url === null) return
    if (!url) {
      editor.chain().focus().unsetLink().run()
      return
    }
    editor.chain().focus().setLink({ href: url }).run()
  }

  // R-278：斜杠命令表（命令闭包引用组件内的上传函数，菜单打开时读取最新值）
  const slashItems = useMemo<SlashItem[]>(
    () => [
      {
        title: '标题2',
        hint: 'H2',
        keywords: ['h2', 'heading', '标题'],
        icon: Heading2,
        run: (e) => e.chain().focus().toggleHeading({ level: 2 }).run()
      },
      {
        title: '标题3',
        hint: 'H3',
        keywords: ['h3', 'heading', '标题'],
        icon: Heading3,
        run: (e) => e.chain().focus().toggleHeading({ level: 3 }).run()
      },
      {
        title: '引用',
        hint: 'Quote',
        keywords: ['quote', '引用'],
        icon: Quote,
        run: (e) => e.chain().focus().toggleBlockquote().run()
      },
      {
        title: '无序列表',
        hint: 'List',
        keywords: ['ul', 'list', '列表'],
        icon: List,
        run: (e) => e.chain().focus().toggleBulletList().run()
      },
      {
        title: '有序列表',
        hint: '1.2.3',
        keywords: ['ol', 'list', '列表', '序号'],
        icon: ListOrdered,
        run: (e) => e.chain().focus().toggleOrderedList().run()
      },
      {
        title: '分割线',
        hint: 'HR',
        keywords: ['hr', 'divider', '分割线'],
        icon: Minus,
        run: (e) => e.chain().focus().setHorizontalRule().run()
      },
      {
        title: '表格',
        hint: '3×3',
        keywords: ['table', '表格'],
        icon: Table,
        run: (e) => e.chain().focus().insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run()
      },
      {
        title: '图片',
        hint: '上传',
        keywords: ['image', 'img', '图片', '插图'],
        icon: ImagePlus,
        run: () => imgInput.current?.click()
      }
    ],
    []
  )
  slashItemsRef.current = slashItems

  const btn = (active?: boolean) =>
    cn(
      'flex h-7 min-w-7 items-center justify-center rounded-md px-1.5 text-xs text-muted-foreground transition-colors hover:bg-muted hover:text-foreground cursor-pointer',
      active && 'bg-accent-soft text-accent'
    )

  const bubbleBtn = (active?: boolean) =>
    cn(
      'flex h-7 min-w-7 items-center justify-center rounded-md px-1.5 text-xs text-muted-foreground transition-colors hover:bg-muted hover:text-foreground cursor-pointer disabled:opacity-40',
      active && 'bg-accent-soft text-accent'
    )

  const toolbar = (
    <div className="flex flex-wrap items-center gap-0.5 border-b border-border bg-muted/40 px-2 py-1.5">
      <button type="button" className={btn(editor?.isActive('bold'))} onClick={() => run((e) => e.chain().focus().toggleBold().run())} title="加粗"><Bold className="h-3.5 w-3.5" /></button>
      <button type="button" className={btn(editor?.isActive('italic'))} onClick={() => run((e) => e.chain().focus().toggleItalic().run())} title="斜体"><Italic className="h-3.5 w-3.5" /></button>
      <button type="button" className={btn(editor?.isActive('strike'))} onClick={() => run((e) => e.chain().focus().toggleStrike().run())} title="删除线"><Strikethrough className="h-3.5 w-3.5" /></button>
      <span className="mx-1 h-4 w-px bg-border" />
      <button type="button" className={btn(editor?.isActive('heading', { level: 2 }))} onClick={() => run((e) => e.chain().focus().toggleHeading({ level: 2 }).run())} title="标题2"><Heading2 className="h-3.5 w-3.5" /></button>
      <button type="button" className={btn(editor?.isActive('heading', { level: 3 }))} onClick={() => run((e) => e.chain().focus().toggleHeading({ level: 3 }).run())} title="标题3"><Heading3 className="h-3.5 w-3.5" /></button>
      <button type="button" className={btn(editor?.isActive('blockquote'))} onClick={() => run((e) => e.chain().focus().toggleBlockquote().run())} title="引用"><Quote className="h-3.5 w-3.5" /></button>
      <span className="mx-1 h-4 w-px bg-border" />
      <button type="button" className={btn(editor?.isActive('bulletList'))} onClick={() => run((e) => e.chain().focus().toggleBulletList().run())} title="列表"><List className="h-3.5 w-3.5" /></button>
      <button type="button" className={btn(editor?.isActive('orderedList'))} onClick={() => run((e) => e.chain().focus().toggleOrderedList().run())} title="有序列表"><ListOrdered className="h-3.5 w-3.5" /></button>
      <button type="button" className={btn(editor?.isActive('codeBlock'))} onClick={() => run((e) => e.chain().focus().toggleCodeBlock().run())} title="代码块"><Code className="h-3.5 w-3.5" /></button>
      <button type="button" className={btn()} onClick={() => run((e) => e.chain().focus().setHorizontalRule().run())} title="分隔线"><Minus className="h-3.5 w-3.5" /></button>
      <button type="button" className={btn()} onClick={() => run((e) => e.chain().focus().insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run())} title="表格"><Table className="h-3.5 w-3.5" /></button>
      <button type="button" className={btn(editor?.isActive('link'))} onClick={setLink} title="链接"><Link2 className="h-3.5 w-3.5" /></button>
      <button type="button" className={btn()} onClick={() => imgInput.current?.click()} title="插图" disabled={uploading}>
        {uploading ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <ImagePlus className="h-3.5 w-3.5" />}
      </button>
      <span className="mx-1 h-4 w-px bg-border" />
      <button type="button" className={btn()} disabled={!editor?.can().undo()} onClick={() => run((e) => e.chain().focus().undo().run())} title="撤销"><Undo2 className="h-3.5 w-3.5" /></button>
      <button type="button" className={btn()} disabled={!editor?.can().redo()} onClick={() => run((e) => e.chain().focus().redo().run())} title="重做"><Redo2 className="h-3.5 w-3.5" /></button>
      <span className="flex-1" />
      <span className="text-xs md:text-[10px] text-muted-foreground">支持粘贴/拖拽图片</span>
    </div>
  )

  return (
    <>
      {floating && editor && (
        <BubbleMenu
          editor={editor}
          appendTo={() => document.body}
          options={{ placement: 'top', offset: 8 }}
          shouldShow={({ editor: e, from, to }) => from !== to && e.isEditable && !e.isActive('codeBlock')}
          data-testid="draft-bubble"
          className="z-[60] flex max-w-[calc(100vw-24px)] flex-wrap items-center gap-0.5 rounded-lg border border-border bg-card p-1 shadow-lg"
        >
          <button type="button" className={bubbleBtn(editor.isActive('bold'))} onMouseDown={(e) => e.preventDefault()} onClick={() => run((e) => e.chain().focus().toggleBold().run())} title="加粗" aria-label="加粗"><Bold className="h-3.5 w-3.5" /></button>
          <button type="button" className={bubbleBtn(editor.isActive('italic'))} onMouseDown={(e) => e.preventDefault()} onClick={() => run((e) => e.chain().focus().toggleItalic().run())} title="斜体" aria-label="斜体"><Italic className="h-3.5 w-3.5" /></button>
          <button type="button" className={bubbleBtn(editor.isActive('strike'))} onMouseDown={(e) => e.preventDefault()} onClick={() => run((e) => e.chain().focus().toggleStrike().run())} title="删除线" aria-label="删除线"><Strikethrough className="h-3.5 w-3.5" /></button>
          <span className="mx-0.5 h-4 w-px bg-border" />
          <button type="button" className={bubbleBtn(editor.isActive('heading', { level: 2 }))} onMouseDown={(e) => e.preventDefault()} onClick={() => run((e) => e.chain().focus().toggleHeading({ level: 2 }).run())} title="标题2" aria-label="标题2"><Heading2 className="h-3.5 w-3.5" /></button>
          <button type="button" className={bubbleBtn(editor.isActive('blockquote'))} onMouseDown={(e) => e.preventDefault()} onClick={() => run((e) => e.chain().focus().toggleBlockquote().run())} title="引用" aria-label="引用"><Quote className="h-3.5 w-3.5" /></button>
          <button type="button" className={bubbleBtn(editor.isActive('link'))} onMouseDown={(e) => e.preventDefault()} onClick={setLink} title="链接" aria-label="链接"><Link2 className="h-3.5 w-3.5" /></button>
          {onAiAction && (
            <>
              <span className="mx-0.5 h-4 w-px bg-border" />
              <button
                type="button"
                data-testid="draft-ai-rewrite"
                className={bubbleBtn()}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => onAiAction('rewrite')}
                title="AI 改写选中文字"
              >
                <Sparkles className="h-3.5 w-3.5" /> 改写
              </button>
              <button
                type="button"
                data-testid="draft-ai-expand"
                className={bubbleBtn()}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => onAiAction('expand')}
                title="AI 扩写选中文字"
              >
                <Sparkles className="h-3.5 w-3.5" /> 扩写
              </button>
            </>
          )}
        </BubbleMenu>
      )}
      {floating ? (
        <div data-testid="focus-editor">
          <EditorContent editor={editor} className="script-editor-content" />
        </div>
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          {toolbar}
          <EditorContent editor={editor} className="script-editor-content" />
        </div>
      )}
      <input ref={imgInput} type="file" accept="image/*" className="hidden" onChange={(e) => e.target.files?.[0] && uploadAndInsert(e.target.files[0])} />
    </>
  )
}
