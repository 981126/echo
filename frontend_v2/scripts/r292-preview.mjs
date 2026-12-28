// R-292 离线点检。只读指定构建，所有接口、封面及任务均为本进程的合成数据。
import { createServer } from 'node:http'
import { readFileSync } from 'node:fs'
import { pathToFileURL } from 'node:url'

const author = { id: 1, name: '演示博主', kind: 'main' }
const task = {
  id: 92, kind: 'platform_media', status: 'running', progress: 47,
  payload: { work_id: 2, creator_id: 1 }, note: '正在下载视频并同步平台数据'
}
const platforms = ['douyin', 'bilibili', 'xiaohongshu']
const samples = Array.from({ length: 128 }, (_, index) => {
  const id = index + 1
  const local = id % 3 === 0
  const extreme = id === 1
  const sites = local ? [] : platforms.slice(0, id % 2 || id === 2 ? 3 : 1)
  return {
    id, key: 'demo-' + id, creator_id: 1, kind: local ? 'local' : 'cloud', type: local ? undefined : 'work',
    title: '样本 ' + id + (extreme ? ' 独立长标题 ' + '山谷拍摄记录'.repeat(9) : id % 2 ? ' 城市漫步' : ' 海边日记'),
    platforms: sites, is_ad: id <= 2, merged: sites.length, status: 'published', hasVideo: local,
    cover_url: id === 5 ? '' : '/covers/' + id, can_retry_video: extreme, cover_missing_count: extreme ? 1 : 0,
    date: '2026-12-28', tags_confirmed: false,
    tags: extreme ? ['Studio'.repeat(7), '自然', '生活', '影像'] : ['旅行', '风景'],
    cloudPosts: sites.map((platform, n) => ({
      platform, id: id * 10 + n, latest_stat: extreme
        ? { plays: 9876543210, likes: 888888888, favorites: 77777777, comments: 666666666, shares: 555555555, retained_fields: ['likes'] }
        : { plays: 18660, likes: 156, favorites: 17, comments: 6, shares: 0, plays_known: true }
    }))
  }
})

export function preview(baseline, total = 67, frozen = false) {
  const build = baseline ? 'original' : frozen === 'second' ? 'b2/release' : frozen ? 'b1/.tmp/r292-current' : 'current'
  const dir = new URL('../../.tmp/r292-' + build + '/', import.meta.url)
  const items = samples.slice(0, total + 1)
  const html = readFileSync(new URL('index.html', dir), 'utf8').replace(
    '<head>', '<head><script>localStorage.setItem("echo_v2_token","local-mock");if(!location.hash)location.hash="/videos"</script>'
  )
  const deleted = new Set([total + 1])
  return createServer(async (req, res) => {
    const { pathname: path, searchParams: query } = new URL(req.url, 'http://127.0.0.1')
    res.setHeader('Cache-Control', 'no-store')
    res.setHeader('Content-Security-Policy', "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:")
    const send = (body, type = 'application/json') => {
      res.setHeader('Content-Type', type)
      res.end(type === 'application/json' ? JSON.stringify(body) : body)
    }
    if (path === '/') return send(html, 'text/html; charset=utf-8')
    if (/^\/assets\/[\w.-]+\.(js|css|woff2)$/.test(path)) {
      const mime = { js: 'text/javascript', css: 'text/css', woff2: 'font/woff2' }
      try { return send(readFileSync(new URL(path.slice(1), dir)), mime[path.split('.').pop()]) }
      catch { res.writeHead(404).end(); return }
    }
    if (path.startsWith('/covers/')) {
      const id = Number(path.slice(8))
      return send(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 300"><rect width="400" height="300" fill="hsl(${id * 31 % 360},35%,40%)"/><text x="200" y="165" text-anchor="middle" font-size="42" fill="white">${id}</text></svg>`, 'image/svg+xml')
    }
    if (path === '/api/events') {
      res.writeHead(200, { 'Content-Type': 'text/event-stream' })
      res.write(': mock\n\n')
      return
    }
    if (req.method === 'GET' && /^\/api\/videos\/\d+$/.test(path)) return send(items[Number(path.split('/').pop()) - 1])
    if (path === '/api/creators') return send([author])
    if (path === '/api/creators/current') return send(author)
    if (path === '/api/notifications/unread-count') return send({ unread: 0 })
    if (path === '/api/tasks') return send([task])
    if (path === '/api/tasks/92') return send(task)
    if (path === '/api/platform/jobs') return send({ items: [] })
    if (path === '/api/library') {
      const start = Number(query.get('cursor'))
      const end = start + 20
      const scope = query.get('deletion') || 'normal'
      const rows = items.filter(it => scope === 'all' || deleted.has(it.id) === (scope === 'deleted'))
      const found = rows.filter(it => it.title.includes(query.get('kw') || ''))
      const page = found.slice(start, end).map(it => deleted.has(it.id)
        ? { ...it, deletion_state: 'deleted', restore_version: 'mock' } : it)
      await new Promise(resolve => setTimeout(resolve, 140))
      return send({ total: rows.length, filtered_total: found.length, items: page, facets: { tags: ['旅行', '自然'] },
        next_cursor: found.length > end ? String(end) : null, has_more: found.length > end })
    }
    if (req.method === 'DELETE' && /^\/api\/(videos|works)\/\d+$/.test(path)) {
      deleted.add(Number(path.split('/').pop()))
      return send({ ok: true })
    }
    if (path === '/api/library/restore') {
      let raw = ''
      for await (const part of req) raw += part
      const data = JSON.parse(raw)
      return send({ ok: true, changed: deleted.delete(data.work_id ?? data.video_id) })
    }
    if (path.startsWith('/api/') && req.method === 'GET') return send([])
    if (path.startsWith('/api/')) return send({ ok: false, message: '离线预览没有提交此操作' })
    res.writeHead(204).end()
  })
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const baseline = process.argv.includes('--baseline')
  const frozen = process.argv.includes('--second') ? 'second' : process.argv.includes('--frozen')
  const port = baseline ? 4293 : frozen === 'second' ? 4295 : frozen ? 4294 : 4292
  const total = process.argv.includes('--long') ? 127 : process.argv.includes('--keyboard') ? 80 : 67
  preview(baseline, total, frozen).listen(port, '127.0.0.1', () => console.log('http://127.0.0.1:' + port + '/#/videos'))
}
