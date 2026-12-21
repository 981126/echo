// R-278：作品信息表单（抽屉与专注模式右侧面板共用，字段与行为保持不变）
import { CreatableSelect } from '@/components/ui/creatable-select'
import { CreatableMultiSelect } from '@/components/ui/creatable-multi-select'
import { Input } from '@/components/ui/input'
import { Select, SelectValue, SelectTrigger, SelectContent, SelectItem } from '@/components/ui/select'
import { cn } from '@/lib/utils'
import type { DraftEditState } from './edit-state'
import { PublishPanel } from './publish-panel'
import type { Draft, VideoOpt } from './types'

export function DraftMetaForm({
  state,
  setState,
  videos,
  titleOptions,
  coverTextOptions,
  tagOptions,
  draft,
  onSaved,
  compact = false
}: {
  state: DraftEditState
  setState: (s: DraftEditState) => void
  videos: VideoOpt[]
  titleOptions: string[]
  coverTextOptions: string[]
  tagOptions: string[]
  draft: Draft | null
  onSaved: () => void
  /** R-278：专注模式的 400px 侧栏里单列排，抽屉里保持原两列/三列 */
  compact?: boolean
}) {
  return (
    <div className="space-y-3">
      <div className={cn('grid grid-cols-1 gap-3', !compact && 'md:grid-cols-2')}>
        <div data-draft-field="title">
          <label className="mb-1.5 block text-xs font-medium text-muted-foreground">标题</label>
          <CreatableSelect
            value={state.title}
            options={titleOptions}
            onChange={(v) => setState({ ...state, title: v })}
            placeholder="视频标题"
          />
        </div>
        <div data-draft-field="cover_text">
          <label className="mb-1.5 block text-xs font-medium text-muted-foreground">封面字（3-8 字）</label>
          <CreatableSelect
            value={state.cover_text}
            options={coverTextOptions}
            onChange={(v) => setState({ ...state, cover_text: v })}
            placeholder="封面字"
          />
        </div>
      </div>
      <div className={cn('grid grid-cols-1 gap-3', !compact && 'md:grid-cols-2')}>
        <div>
          <label className="mb-1.5 block text-xs font-medium text-muted-foreground">关联素材视频（可选）</label>
          <Select
            value={state.video_id ? String(state.video_id) : 'none'}
            onValueChange={(v) => setState({ ...state, video_id: v === 'none' ? null : Number(v) })}
          >
            <SelectTrigger className="h-9"><SelectValue placeholder="选择一个素材视频" /></SelectTrigger>
            <SelectContent>
              <SelectItem value="none">不关联</SelectItem>
              {videos.map((v) => (
                <SelectItem key={v.id} value={String(v.id)}>
                  #{v.id} {v.title || v.filename}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div>
          <label className="mb-1.5 block text-xs font-medium text-muted-foreground">素材标签</label>
          <CreatableMultiSelect
            className="w-full"
            options={tagOptions}
            value={state.tagsText.split(/[,，]/).map((x) => x.trim()).filter(Boolean)}
            onChange={(v) => setState({ ...state, tagsText: v.join(', ') })}
            placeholder="选择或输入标签"
          />
        </div>
      </div>
      {/* R-267 发布绑定：选作品回填播放/完播/留存 */}
      {draft && <PublishPanel draft={draft} onChanged={onSaved} />}
      {/* R-184 发布回填：记录发布链接/平台/时间，关联素材后可看表现 */}
      <div className={cn('grid grid-cols-1 gap-3', !compact && 'md:grid-cols-3')}>
        <div>
          <label className="mb-1.5 block text-xs font-medium text-muted-foreground">发布平台（可选）</label>
          <Select value={state.publish_platform || 'none'} onValueChange={(v) => setState({ ...state, publish_platform: v === 'none' ? '' : v })}>
            <SelectTrigger className="h-9"><SelectValue placeholder="未发布" /></SelectTrigger>
            <SelectContent>
              <SelectItem value="none">未发布</SelectItem>
              <SelectItem value="douyin">抖音</SelectItem>
              <SelectItem value="bilibili">B站</SelectItem>
              <SelectItem value="xiaohongshu">小红书</SelectItem>
            </SelectContent>
          </Select>
        </div>
        <div>
          <label className="mb-1.5 block text-xs font-medium text-muted-foreground">发布链接（可选）</label>
          <Input value={state.publish_url} onChange={(e) => setState({ ...state, publish_url: e.target.value })} placeholder="粘贴作品链接" />
        </div>
        <div>
          <label className="mb-1.5 block text-xs font-medium text-muted-foreground">发布时间（可选）</label>
          <Input type="datetime-local" value={state.published_at ? state.published_at.slice(0, 16) : ''} onChange={(e) => setState({ ...state, published_at: e.target.value })} />
        </div>
      </div>
    </div>
  )
}
