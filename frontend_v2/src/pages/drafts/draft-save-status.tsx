// R-278：自动保存状态位（抽屉底部与专注模式顶栏共用，文案/图标保持一致）
import { motion } from 'framer-motion'
import { CircleAlert, CloudCheck, CloudOff, CloudUpload, LoaderCircle } from 'lucide-react'
import { cn } from '@/lib/utils'
import { fmtTime } from '@/lib/format'
import { softIn } from '@/lib/motion'
import type { AutoSaveStatus } from './autosave'

export function SaveStatus({
  status,
  savedAt,
  attempt = 0,
  className
}: {
  status: AutoSaveStatus
  savedAt: Date | null
  attempt?: number
  className?: string
}) {
  return (
    <motion.span
      key={status}
      data-testid="draft-autosave"
      data-state={status}
      initial={{ opacity: 0.85, y: 3 }}
      animate={{ opacity: 1, y: 0 }}
      transition={softIn}
      className={cn(
        'flex items-center gap-1 text-xs md:text-[11px]',
        status === 'error' ? 'text-warning' : 'text-muted-foreground',
        className
      )}
    >
      {status === 'offline' ? (
        <>
          <CloudOff className="h-3 w-3 text-warning" />
          连不上服务器，已本地暂存{attempt > 1 ? `（重试 ${attempt}）` : ''}
        </>
      ) : status === 'dirty' || status === 'saving' ? (
        <>
          <LoaderCircle className="h-3 w-3 animate-spin" />
          保存中…
        </>
      ) : status === 'saved' ? (
        <>
          <CloudCheck className="h-3 w-3 text-accent" />
          已自动保存{savedAt ? ` ${fmtTime(savedAt)}` : ''}
        </>
      ) : status === 'conflict' ? (
        <>自动保存已暂停</>
      ) : status === 'error' ? (
        <>
          <CircleAlert className="h-3 w-3" />
          自动保存失败，点【保存】重试
        </>
      ) : (
        <>
          <CloudUpload className="h-3 w-3" />
          改动会自动保存
        </>
      )}
    </motion.span>
  )
}
