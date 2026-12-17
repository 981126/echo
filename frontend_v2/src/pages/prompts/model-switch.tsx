import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { motion, useReducedMotion } from 'framer-motion'
import { LoaderCircle } from 'lucide-react'
import { apiJson } from '@/api/client'
import { startTask, type TaskSnapshot } from '@/api/task'
import { taskRowToActiveItem } from '@/hooks/use-active-work'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardHeader, CardTitle, CardDescription, CardContent } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Switch } from '@/components/ui/switch'
import { toast } from '@/components/ui/toaster'

const purposes = { writer: '普通脚本写作', reviewer: '脚本评审', ideas: '选题', video_review: '视频复盘' }
type Purpose = keyof typeof purposes
export type Selection = { enabled: boolean; model: string; uses: Purpose[] }
export type OpenAISettings = Selection & {
  key_present: boolean
  ready: boolean
  models: string[]
  capabilities: { text: boolean; image: boolean; audio: boolean }
}
type Task = TaskSnapshot & { payload: string; kind: string }

function running(t: Task): boolean {
  return t.status === 'running' || t.status === 'pending'
}

export function ConnectionTest({
  target,
  vendor,
  model,
  ready,
  changed
}: {
  target: string
  vendor: string
  model: string
  ready: boolean
  changed: boolean
}) {
  const [pending, setPending] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const checks = useQuery({
    queryKey: ['model-connection-checks'],
    queryFn: () => apiJson<Task[]>('/api/tasks?kind=model_selfcheck'),
    refetchInterval: (q) => (q.state.data?.some(running) ? 1800 : false),
    staleTime: 1000
  })
  const task = checks.data?.find((row) => {
    const p = taskRowToActiveItem(row).payload
    return p.target === target && p.vendor === vendor && p.model === model
  })
  const busy = pending || (task && running(task))
  async function execute() {
    setPending(true)
    try {
      await startTask('/api/settings/models/test', { target, vendor, model })
      await checks.refetch()
      setConfirm(false)
    } catch (e) {
      toast.error((e as Error).message)
    } finally {
      setPending(false)
    }
  }
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <Button
        size="sm"
        variant="outline"
        disabled={!ready || changed || busy || checks.isLoading}
        onClick={() => setConfirm(true)}
      >
        {busy && <LoaderCircle className="h-3.5 w-3.5 animate-spin" />}
        {busy ? (task?.status === 'pending' ? '排队中' : '测试中') : '测试连接'}
      </Button>
      <span
        role="status"
        className={task?.status === 'failed' && !changed ? 'text-destructive' : 'text-muted-foreground'}
      >
        {changed
          ? '先保存再测试'
          : checks.isError
            ? '测试记录读取失败'
            : !ready
              ? '暂不可测试'
              : busy
                ? model
                : task?.status === 'done'
                  ? '上次测试通过'
                  : task?.error || '未测试'}
      </span>
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title={`测试 ${model}`}
        description="将向这个模型发送一次简单的连接测试，可能产生费用。不会发送作品或个人资料。"
        confirmText="发送一次测试"
        loading={pending}
        onConfirm={execute}
      />
    </div>
  )
}

export function ModelSwitch({
  saved,
  value,
  onChange,
  base
}: {
  saved: OpenAISettings
  value: Selection
  onChange: (selection: Selection) => void
  base: Record<Purpose, string>
}) {
  const reduce = useReducedMotion()
  const changed =
    value.enabled !== saved.enabled || value.model !== saved.model || value.uses.join() !== saved.uses.join()
  const supported = Object.entries({ text: '文字', image: '图片', audio: '原声' })
    .filter(([key]) => saved.capabilities[key as keyof OpenAISettings['capabilities']])
    .map(([, label]) => label)
  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-center gap-2">
          <CardTitle>OpenAI</CardTitle>
          {changed ? (
            <Badge variant="warning">尚未保存</Badge>
          ) : (
            <Badge variant={saved.ready ? 'success' : 'secondary'}>
              {saved.ready ? '已启用' : saved.key_present ? '已关闭' : '未配置'}
            </Badge>
          )}
          <Switch
            aria-label="启用 OpenAI"
            className="ml-auto"
            checked={value.enabled}
            disabled={!saved.key_present && !value.enabled}
            onCheckedChange={(enabled) => onChange({ ...value, enabled, uses: [] })}
          />
        </div>
        <CardDescription>
          {saved.key_present
            ? '仅用于勾选的功能。取消勾选并保存后，恢复原模型。'
            : saved.enabled
              ? '服务端凭据缺失，已勾选的功能暂不可用。请恢复凭据，或关闭并保存以切回原模型。'
              : '默认关闭。需要时在服务端 .env 配置 ECHO_OPENAI_API_KEY 并重新加载后端。'}
        </CardDescription>
      </CardHeader>
      {value.enabled && (
        <motion.div
          initial={reduce ? false : { opacity: 0.85, y: -4 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.18 }}
        >
          <CardContent className="space-y-3">
            <div className="flex flex-wrap items-center gap-3">
              <Select value={value.model} onValueChange={(model) => onChange({ ...value, model })}>
                <SelectTrigger aria-label="OpenAI 型号" className="w-full md:w-56">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {saved.models.map((model) => (
                    <SelectItem key={model} value={model}>
                      {model}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <ConnectionTest
                target="openai"
                vendor="openai"
                ready={saved.ready}
                model={value.model}
                changed={changed}
              />
              {saved.model === value.model && (
                <span className="text-xs text-muted-foreground">可处理{supported.join('、')}</span>
              )}
            </div>
            <div className="grid gap-2 sm:grid-cols-2">
              {(Object.keys(purposes) as Purpose[]).map((purpose) => {
                const checked = value.uses.includes(purpose)
                return (
                  <label
                    key={purpose}
                    className="flex cursor-pointer items-center gap-3 rounded-lg border border-border p-3 transition-colors hover:bg-muted/60"
                  >
                    <Checkbox
                      aria-label={purposes[purpose]}
                      checked={checked}
                      onCheckedChange={(next) =>
                        onChange({
                          ...value,
                          uses: next ? [...value.uses, purpose] : value.uses.filter((p) => p !== purpose)
                        })
                      }
                    />
                    <span className="min-w-0 text-sm">
                      {purposes[purpose]}
                      <span className="mt-1 block break-words text-xs text-muted-foreground">
                        {base[purpose]}
                        {checked && <span className="text-accent"> → {value.model}</span>}
                      </span>
                    </span>
                  </label>
                )
              })}
            </div>
            <p className="text-xs text-muted-foreground">
              {value.uses.length
                ? '复盘的画面和原声需要单独确认。此处不影响转写、标题和对标改写。'
                : '未选择功能时只可手动测试，所有业务继续使用原模型。'}
            </p>
          </CardContent>
        </motion.div>
      )}
    </Card>
  )
}
