import { useState } from 'react'
import { motion } from 'framer-motion'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { toast } from '@/components/ui/toaster'
import { softIn } from '@/lib/motion'
import type { DraftEditState } from './edit-state'

const fields = {
  title: '标题',
  cover_text: '封面字',
  script: '正文',
  tagsText: '标签',
  video_id: '关联素材',
  publish_platform: '发布平台',
  publish_url: '发布链接',
  published_at: '发布时间'
}
const keys = Object.keys(fields) as Array<keyof typeof fields>

export function DraftConflict({
  local,
  latest,
  retry,
  resolve
}: {
  local: DraftEditState
  latest: DraftEditState | null
  retry: () => void
  resolve: (merged?: DraftEditState) => void
}) {
  const [open, setOpen] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const [merge, setMerge] = useState<DraftEditState | null>(null)
  const text = keys.map((k) => fields[k] + '\n' + (local[k] ?? '')).join('\n\n')
  async function copy() {
    try {
      await navigator.clipboard.writeText(text)
      toast.success('已复制我的修改')
    } catch {
      setOpen(true)
      toast.info('请选中本地内容手动复制')
    }
  }
  return (
    <motion.div
      role="alert"
      initial={{ opacity: 0.85, y: -4 }}
      animate={{ opacity: 1, y: 0 }}
      transition={softIn}
      className="flex shrink-0 flex-wrap items-center gap-2 border-b border-warning/30 bg-warning/10 px-4 py-2 text-xs"
    >
      <span>这篇文案已在其他地方更新，你的修改已保留</span>
      <Button size="sm" variant="outline" onClick={() => setOpen(true)}>
        查看差异
      </Button>
      <Button size="sm" variant="outline" onClick={copy}>
        复制我的修改
      </Button>
      {latest ? (
        <Button size="sm" onClick={() => setConfirm(true)}>
          使用最新稿
        </Button>
      ) : (
        <Button size="sm" variant="outline" onClick={retry}>
          重新读取最新稿
        </Button>
      )}
      <Dialog
        open={open}
        onOpenChange={(v) => {
          setOpen(v)
          if (!v) setMerge(null)
        }}
      >
        <DialogContent className="w-[min(840px,96vw)]">
          <DialogHeader>
            <DialogTitle>对照文案</DialogTitle>
          </DialogHeader>
          <div className="max-h-[65dvh] space-y-3 overflow-y-auto text-sm">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              <div className="min-w-0">
                <b>我的修改</b>
                <pre className="select-text whitespace-pre-wrap break-all font-sans">{text}</pre>
              </div>
              <div className="min-w-0">
                <b>最新稿</b>
                {latest ? (
                  keys.map((k) => (
                    <div key={k} className={latest[k] !== local[k] ? 'bg-warning/10' : ''}>
                      <p>{fields[k]}</p>
                      <p className="mb-5 whitespace-pre-wrap break-all">{latest[k] ?? '—'}</p>
                    </div>
                  ))
                ) : (
                  <p>尚未取得最新稿</p>
                )}
              </div>
            </div>
            {merge &&
              keys.map((k) => (
                <label className="block" key={k}>
                  合并后的{fields[k]}
                  <textarea
                    className="w-full rounded border border-border bg-background p-2"
                    rows={k === 'script' ? 6 : 1}
                    value={merge[k] ?? ''}
                    onChange={(e) =>
                      setMerge({ ...merge, [k]: k === 'video_id' ? Number(e.target.value) || null : e.target.value })
                    }
                  />
                </label>
              ))}
          </div>
          {latest && (
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="ghost" onClick={() => setOpen(false)}>
                取消
              </Button>
              {merge ? (
                <Button onClick={() => resolve(merge)}>以最新稿为基础保存合并稿</Button>
              ) : (
                <Button onClick={() => setMerge(latest)}>手动合并</Button>
              )}
            </div>
          )}
        </DialogContent>
      </Dialog>
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="使用最新稿？"
        description="将替换当前窗口的本地修改。其他窗口的暂存内容会保留。"
        confirmText="确认替换"
        onConfirm={() => resolve()}
      />
    </motion.div>
  )
}
