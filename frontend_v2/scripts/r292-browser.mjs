import assert from 'node:assert/strict'
import { once } from 'node:events'
import { chromium } from 'playwright'
import { preview } from './r292-preview.mjs'

const baseline = process.argv.includes('--baseline')
const frozen = process.argv.includes('--second') ? 'second' : process.argv.includes('--frozen')
const total = process.argv.includes('--long') ? 127 : process.argv.includes('--keyboard') ? 80 : 67
const server = preview(baseline, total, frozen).listen(0, '127.0.0.1')
await once(server, 'listening')
const host = 'http://127.0.0.1:' + server.address().port
const url = host + '/#/videos'
const errors = []
const browser = await chromium.launch({ args: ['--disable-background-networking', '--no-proxy-server', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'] })
const key = 'echo_v2:videos:card-density'

async function open(width, height, touch = false) {
  const page = await browser.newPage({ viewport: { width, height }, hasTouch: touch, serviceWorkers: 'block', deviceScaleFactor: 1, reducedMotion: 'reduce' })
  page.setDefaultTimeout(4500)
  page.on('pageerror', e => errors.push(e.message))
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()) })
  await page.route('**/*', route => {
    if (new URL(route.request().url()).origin === host) return route.continue()
    errors.push('Unexpected external request')
    return route.abort()
  })
  return page
}

const cards = 'main div[style*="content-visibility"]'
async function measure(page) {
  await page.waitForSelector(cards)
  await page.evaluate(() => document.fonts.ready)
  return page.evaluate(selector => {
    const all = [...document.querySelectorAll(selector)]
    const wall = all[0].parentElement.parentElement
    const main = document.querySelector('main')
    const bottom = Math.min(main.getBoundingClientRect().bottom, document.querySelector('main .sticky').getBoundingClientRect().top)
    const boxes = all.map(el => el.getBoundingClientRect())
    return {
      width: wall.getBoundingClientRect().width,
      cols: wall.children.length,
      wall: wall.getBoundingClientRect().top,
      titles: all.filter(el => el.querySelector('p').getBoundingClientRect().bottom <= bottom).length,
      summaries: all.filter(el => {
        const numbers = [...el.querySelectorAll('span.tnum')].filter(s => /▶|👍/.test(s.textContent))
        return numbers.length === 2 && numbers.every(s => {
          const r = s.getBoundingClientRect()
          return r.height && r.bottom <= bottom
        })
      }).length,
      full: boxes.filter(b => b.top >= main.getBoundingClientRect().top && b.bottom <= bottom).length,
      card: +boxes[0].width.toFixed(2),
      firstHeight: +boxes[0].height.toFixed(2),
      gap: getComputedStyle(wall).columnGap,
      rowGap: getComputedStyle(wall.firstElementChild).rowGap,
      padding: getComputedStyle(all[0].children[1]).padding,
      scroll: main.scrollTop, overflow: main.scrollWidth - main.clientWidth
    }
  }, cards)
}

const radio = (page, name) => page.getByRole('radio', { name, exact: true })

async function verifyContent(page, width) {
  const metrics = await page.locator(cards).first().evaluate(el => {
    const cover = el.firstElementChild.getBoundingClientRect()
    const title = el.querySelector('p')
    const style = getComputedStyle(title)
    const cells = [...el.querySelectorAll('span[aria-label]')].filter(s => s.clientWidth)
    const overflow = [...el.querySelectorAll('*')].filter(child =>
      child !== title && child.clientWidth && child.scrollWidth > child.clientWidth + 1)
    return {
      ratio: cover.width / cover.height, font: style.fontSize, lines: title.clientHeight / parseFloat(style.lineHeight),
      cells: cells.length, overflow: overflow.length,
      exact: cells.every(cell => cell.querySelector('[title]') && getComputedStyle(cell).fontSize === '10px')
    }
  })
  assert.ok(Math.abs(metrics.ratio - 4 / 3) < 0.001)
  assert.equal(metrics.font, '13px')
  assert.ok(Math.abs(metrics.lines - 2) < 0.1)
  assert.equal(metrics.cells, width >= 768 ? 15 : 0)
  assert.ok(metrics.exact)
  assert.equal(metrics.overflow, 0)
}

async function compare() {
  for (const [width, height] of [[320, 740], [390, 844], [640, 900], [768, 1024], [1024, 900], [1279, 900], [1280, 720], [1280, 900], [1440, 900], [1920, 1080], [2560, 1440], [3840, 2160]]) {
    const page = await open(width, height, width < 768)
    await page.goto(url)
    for (const density of baseline ? ['原版'] : ['标准', '紧凑']) {
      if (density === '紧凑') await radio(page, density).check()
      await page.waitForSelector(cards)
      await page.waitForTimeout(width >= 2560 ? 900 : 350)
      const m = await measure(page)
      console.log(width, height, density, JSON.stringify(m))
      if (baseline) continue
      if (!frozen) {
        if (width === 390) assert.ok(m.titles >= 2)
        if (width === 640) assert.ok(m.summaries >= 2)
        if (width === 1280 && height === 720) assert.ok(m.full >= 5)
      }
      await verifyContent(page, width)
      const compact = density === '紧凑'
      const gap = compact ? 8 : 12
      assert.equal(m.cols, width < 640 ? 2 : width < 1024 ? 3 : width < 1280 ? 4 : Math.max(1, Math.floor((m.width + gap) / (compact ? 224 : 236))))
      assert.equal(m.gap, gap + 'px')
      assert.equal(m.rowGap, m.gap)
      assert.equal(m.padding, m.gap)
      assert.equal(m.overflow, 0)
      assert.equal(m.scroll, 0)
    }
    await page.close()
  }
}

async function waitCount(page, count) {
  await page.waitForFunction(([selector, n]) => document.querySelectorAll(selector).length === n, [cards, count])
}

async function checkWidths() {
  const page = await open(1600, 900)
  await page.goto(url)
  const wall = page.getByRole('region', { name: '素材列表' })
  await wall.locator('[class*="animate-pulse"]').first().waitFor({ state: 'attached' })
  const skeleton = await wall.evaluate(el => el.firstElementChild.clientWidth)
  await waitCount(page, 20)
  assert.ok(Math.abs((await measure(page)).card - skeleton) < 1)
  for (const [density, boundary] of [['标准', 1404], ['紧凑', 1336]]) {
    await radio(page, density).check()
    for (const width of [boundary - 1, boundary, boundary + 1]) {
      // 窗口不变，仅改变实际占宽的侧栏。
      await page.locator('aside').evaluate((el, w) => { el.style.width = (innerWidth - 32 - w) + 'px' }, width)
      const expected = width < boundary ? 5 : 6
      await page.waitForFunction(n => document.querySelector('[aria-label="素材列表"]').childElementCount === n, expected)
      const m = await measure(page)
      assert.equal(m.width, width)
      assert.ok(m.card >= (density === '标准' ? 224 : 216) - 0.02)
      console.log('侧栏临界', density, width, m.cols, m.card)
    }
  }
  await page.locator('aside').evaluate(el => el.style.removeProperty('width'))
  for (const width of [1279, 1280, 1279, 1440]) {
    await page.setViewportSize({ width, height: 900 })
    await page.waitForFunction(n => document.querySelector('[aria-label="素材列表"]').childElementCount === n,
      width === 1279 ? 4 : width === 1280 ? 5 : 6)
  }
  const before = await measure(page)
  const search = page.getByPlaceholder('搜索标题…')
  await search.fill('独立')
  await search.press('Enter')
  await waitCount(page, 1)
  assert.equal((await measure(page)).card, before.card)
  await search.fill('空结果')
  await search.press('Enter')
  await page.getByText('没有匹配的素材', { exact: false }).first().waitFor()
  await page.getByRole('button', { name: '清除筛选' }).click()
  await waitCount(page, 20)
  await page.close()
}

async function checkState() {
  const page = await open(1440, 900)
  const requests = []
  page.on('request', r => {
    const u = new URL(r.url())
    if (u.pathname === '/api/library') requests.push(u.search)
  })
  await page.goto(url)
  await waitCount(page, 20)
  const first = page.locator(cards).first()
  const left = await first.evaluate(el => el.getBoundingClientRect().left)
  await page.locator('main').evaluate(el => el.scrollTop = el.scrollHeight)
  await waitCount(page, 40)
  assert.equal(await first.evaluate(el => el.getBoundingClientRect().left), left)
  await page.locator('main').evaluate(el => el.scrollTop = 0)
  const search = page.getByPlaceholder('搜索标题…')
  await search.fill('未提交')
  await page.getByRole('button', { name: '多选' }).click()
  await page.getByRole('checkbox').first().check()
  await radio(page, '标准').focus()
  await page.keyboard.press('ArrowRight')
  assert.ok(await radio(page, '紧凑').isChecked())
  assert.ok(await radio(page, '紧凑').evaluate(el => el.matches(':focus-visible')))
  await page.setViewportSize({ width: 1279, height: 900 })
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.getByText('已选 1 项').waitFor()
  assert.equal(await search.inputValue(), '未提交')
  assert.equal(await page.getByRole('checkbox', { checked: true }).count(), 1)
  assert.equal(await page.locator(cards).count(), 40)
  assert.deepEqual(requests, ['?limit=20', '?limit=20&cursor=20'])
  await page.getByRole('button', { name: '取消' }).click()
  await search.clear()
  for (const count of [60, 67]) {
    await page.locator('main').evaluate(el => el.scrollTop = el.scrollHeight)
    await waitCount(page, count)
  }
  assert.equal(new Set(requests).size, 4)
  assert.equal(requests.length, 4)
  const widths = await page.locator(cards).evaluateAll(els => els.map(el => el.getBoundingClientRect().width))
  assert.ok(Math.max(...widths) - Math.min(...widths) < 0.1)
  console.log('分页、多选、跨断点及尾行', requests)
  // 已应用的关键字与未提交输入分开保留，且能继续按同一游标追加。
  await search.fill('城市')
  await search.press('Enter')
  await page.getByText('样本 1 独立', { exact: false }).first().waitFor({ state: 'hidden' })
  await page.getByText('样本 3 城市漫步', { exact: true }).waitFor()
  await search.fill('不会提交')
  await radio(page, '标准').check()
  await page.locator('main').evaluate(el => el.scrollTop = el.scrollHeight)
  await waitCount(page, 33)
  assert.deepEqual(requests.slice(4).map(q => new URLSearchParams(q).get('kw')), ['城市', '城市'])
  await search.clear()
  await radio(page, '紧凑').check()
  await page.reload()
  await waitCount(page, 20)
  assert.ok(await radio(page, '紧凑').isChecked())
  await page.getByText('47%').first().waitFor()
  await page.goto(host + '/#/login')
  await page.goto(url)
  await radio(page, '紧凑').waitFor({ state: 'attached' })
  assert.ok(await radio(page, '紧凑').isChecked())
  await page.evaluate(name => localStorage.setItem(name, 'broken'), key)
  await page.reload()
  await waitCount(page, 20)
  assert.ok(await radio(page, '标准').isChecked())
  // 仅令密度键抛错，保留独立模拟页面自己的登录标记。
  await page.addInitScript(name => {
    for (const method of ['getItem', 'setItem']) {
      const original = Storage.prototype[method]
      Storage.prototype[method] = function (...args) {
        if (args[0] === name) throw new DOMException('Blocked', 'SecurityError')
        return original.apply(this, args)
      }
    }
  }, key)
  await page.reload()
  await waitCount(page, 20)
  assert.ok(await radio(page, '标准').isChecked())
  await radio(page, '紧凑').check()
  assert.equal((await measure(page)).cols, 6)
  await page.close()
}

async function checkTouch() {
  const page = await open(320, 844, true)
  await page.goto(url)
  await waitCount(page, 20)
  for (const name of ['紧凑', '标准']) {
    const option = radio(page, name)
    await option.tap()
    assert.ok(await option.isChecked())
    assert.ok((await option.boundingBox()).height >= 44)
    const first = page.locator(cards).first()
    assert.ok(await first.locator('button').evaluateAll(buttons => buttons.every(b => b.clientHeight >= 44 && b.clientWidth >= 44)))
    await page.getByRole('button', { name: '多选' }).tap()
    const task = page.locator(cards).filter({ hasText: '47%' }).first()
    const box = task.getByRole('checkbox')
    await box.tap()
    assert.ok(await box.isChecked())
    await task.getByText('47%').tap()
    assert.ok(!(await box.isChecked()))
    await page.getByRole('button', { name: '取消' }).tap()
    await first.getByRole('button', { name: '拆分合并' }).tap()
    await page.getByRole('dialog').getByText('取消').tap()
    await first.locator('p').first().tap()
    await page.getByRole('dialog').getByText(/转本地素材：样本 1/).waitFor()
    await page.keyboard.press('Escape')
    await page.getByRole('dialog').waitFor({ state: 'hidden' })
  }
  await page.close()
}

async function checkMotion() {
  const page = await open(1440, 900)
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  await page.goto(url)
  await waitCount(page, 20)
  await page.waitForTimeout(1600)
  await page.evaluate(selector => {
    window.framesChecked = []
    function sample() {
      const list = [...document.querySelectorAll(selector)]
      const visible = list.filter(el => +getComputedStyle(el).opacity > 0 && el.getBoundingClientRect().top < innerHeight)
      window.framesChecked.push([visible.length, list.length, new Set(list.map(el => el.querySelector('p').textContent)).size])
      if (window.framesChecked.length < 180) requestAnimationFrame(sample)
    }
    sample()
  }, cards)
  await radio(page, '紧凑').check()
  await radio(page, '标准').check()
  await page.waitForTimeout(300)
  const frames = await page.evaluate(() => window.framesChecked)
  assert.ok(frames.length > 2 && frames.every(([visible, n, unique]) => visible > 0 && n === 20 && n === unique))
  const search = page.getByPlaceholder('搜索标题…')
  await search.fill('海边')
  await search.press('Enter')
  await page.waitForFunction(s => document.querySelectorAll(s).length > 20, cards)
  await waitCount(page, 20)
  await page.waitForTimeout(750)
  const all = await page.evaluate(() => window.framesChecked)
  assert.ok(all.every(([visible]) => visible > 0))
  console.log('切档与换批帧', frames.length, all.length, '空白帧 0')
  await page.locator(cards).first().getByRole('button', { name: '删除素材' }).click()
  await page.getByRole('dialog').getByRole('button', { name: '删除', exact: true }).click()
  await page.getByText('已从素材库隐藏').first().waitFor()
  const deleted = page.getByRole('combobox', { name: '删除状态' })
  await deleted.click()
  await page.getByRole('option', { name: '删除', exact: true }).click()
  await page.getByRole('button', { name: '查询' }).click()
  await waitCount(page, 2)
  await page.locator(cards).first().getByRole('button', { name: '恢复' }).click()
  await page.getByRole('dialog').getByRole('button', { name: '确认恢复' }).click()
  await waitCount(page, 1)
  await page.getByText('样本 68 海边日记', { exact: true }).waitFor()
  console.log('模拟删除、查询删除状态与恢复成功')
  await page.close()
}

// 与独立验收同口径，取左列第一张可见卡，换列后在全部列中寻找原 ID。
async function position(page, anchor) {
  return page.evaluate(([selector, id]) => {
    const main = document.querySelector('main')
    const top = main.getBoundingClientRect().top
    const bottom = document.querySelector('main .sticky').getBoundingClientRect().top
    const list = [...main.querySelectorAll(selector)]
    const wall = list[0].parentElement.parentElement
    const rows = list.map(el => {
      const rect = el.getBoundingClientRect()
      return {
        id: Number(el.querySelector('p').textContent.match(/样本 (\d+)/)[1]),
        y: rect.top - top, height: rect.height, visible: rect.bottom > top && rect.top < bottom,
        checked: !!el.querySelector('[role=checkbox][aria-checked=true]')
      }
    })
    const first = rows.find(row => row.visible)
    const card = rows.find(row => row.id === id) || first
    return {
      width: innerWidth, grid: wall.clientWidth, columns: wall.childElementCount,
      scroll: main.scrollTop, max: main.scrollHeight - main.clientHeight,
      first: first.id, id: card.id, y: card.y, height: card.height, visible: card.visible,
      allIds: rows.map(r => r.id).sort((a, b) => a - b).every((n, i) => n === i + 1),
      count: rows.length, selected: rows.filter(r => r.checked).map(r => r.id).sort((a, b) => a - b),
      focus: document.activeElement.closest('label')?.textContent
    }
  }, [cards, anchor])
}

// 固定一整段重排开始时的 ID 和原始 y，往返之间不重新挑左上角。
async function checkCycles(page, density, cursors, ids, threshold) {
  const keyboard = total === 80
  const main = page.locator('main')
  const resize = width => page.setViewportSize({ width, height: 900 })
  const search = page.getByPlaceholder('搜索标题…')
  const compact = density === '紧凑'
  const press = forward => page.keyboard.press(forward === compact ? 'ArrowLeft' : 'ArrowRight')
  const settle = async (id, delay = 600) => {
    await page.waitForTimeout(delay)
    let last = await position(page, id)
    for (let attempt = 0; attempt < 10; attempt++) {
      await page.waitForTimeout(88)
      const sample = await position(page, id)
      if (last.y === sample.y && last.scroll === sample.scroll) return sample
      last = sample
    }
    assert.fail('页面未稳定')
  }
  const check = async (name, step, start, returned, delay) => {
    const after = await settle(start.id, delay)
    const delta = after.y - start.y
    const draft = await search.inputValue()
    console.log(JSON.stringify({ density, name, step, start, after, delta, cursors, draft }))
    assert.equal(draft, '未提交的搜索')
    assert.deepEqual(after.selected, ids)
    assert.equal(after.count, total)
    assert.ok(after.allIds)
    assert.deepEqual(cursors, Array.from({ length: Math.ceil(total / 20) }, (_, i) => i * 20))
    if (keyboard && !baseline) {
      assert.equal(after.focus, returned ? density : compact ? '标准' : '紧凑')
      assert.ok(await page.locator('[name=card-density]:checked').evaluate(el => el.matches(':focus-visible')))
    }
    if (!baseline && !frozen) {
      assert.equal(after.id, start.id)
      assert.ok(after.visible)
      if (returned) assert.ok(Math.abs(delta) <= 1, name + ' 发生累积偏移 ' + delta)
    }
  }

  if (keyboard) {
    if (!baseline) await radio(page, density).click()
    else await search.evaluate(el => el.blur())
    await page.mouse.move(1000, 560)
    await page.waitForTimeout(400)
    const target = compact ? 3342 : 4068
    for (let n = 0; n < 4; n++) {
      const distance = target - await main.evaluate(el => el.scrollTop)
      if (!distance) break
      await page.mouse.wheel(0, distance)
      await page.waitForTimeout(360)
    }
    const start = await settle()
    assert.equal(start.scroll, target)
    for (let i = 1; i <= 6; i++) {
      await press(i % 2 === 1)
      await check('连续方向键', i, start, i % 2 === 0, 822)
    }
    if (baseline || frozen) return
    for (const delay of [2600, 150]) {
      await press(true)
      await check('不同间隔' + delay, 1, start, false, delay)
      await press(false)
      await check('不同间隔' + delay, 2, start, true, delay)
    }
    for (let i = 0; i < 10; i++) await press(i % 2 === 0)
    await check('快速连按', 10, start, true)
    return
  }

  if (process.argv.includes('--scroll')) {
    // 换列后真实输入改变浏览位置。直到下一次滚动，只允许相对新卡校正。
    const cdp = await page.context().newCDPSession(page)
    const swipe = async () => {
      for (let i = 0; i <= 12; i++) {
        await cdp.send('Input.dispatchTouchEvent', {
          type: i ? 'touchMove' : 'touchStart', touchPoints: [{ x: 930, y: 730 - i * 42 }]
        })
        await page.waitForTimeout(35)
      }
      await page.waitForTimeout(160)
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
    }
    await radio(page, density).focus()
    await main.evaluate(el => { el.scrollTop = (el.scrollHeight - el.clientHeight) * 0.44 })
    await settle()
    await resize(threshold)
    for (const [action, move] of [
      ['滚轮', () => page.mouse.wheel(0, 890)],
      ['PageUp', () => page.keyboard.press('PageUp')],
      ['触屏', swipe],
    ]) {
      const prior = await settle()
      await move()
      const next = await settle()
      console.log(JSON.stringify({ density, action, prior, next }))
      assert.ok(Math.abs(prior.scroll - next.scroll) > 250)
      assert.notEqual(prior.id, next.id)
      await page.waitForTimeout(450)
      assert.equal((await position(page)).scroll, next.scroll)
      await resize(threshold - 1)
      await check(action, 1, next, false)
      await resize(threshold)
      await check(action, 2, next, true)
    }
    await page.getByRole('button', { name: '查询', exact: true }).evaluate(el => el.click())
    await page.getByText('没有匹配的素材，请调整筛选条件').waitFor()
    await resize(threshold - 1)
    await page.waitForTimeout(700)
    assert.equal(await main.evaluate(el => el.scrollTop), 0)
    assert.equal(cursors.length, 8)
    await page.getByText('已选 0 项').waitFor()
    console.log(density, '提交筛选后清空选择并回顶，列表请求共 8 次')
    return
  }

  for (let n = 0; n < 8; n++) {
    const { y } = await position(page, 96)
    if (Math.abs(y + 50) <= 0.5) break
    await main.evaluate((el, distance) => { el.scrollTop += distance }, y + 50)
    await page.waitForTimeout(350)
  }
  const start = await settle()
  assert.equal(start.id, 96)
  assert.ok(Math.abs(start.y + 50) <= 1)
  for (let i = 1; i <= 6; i++) {
    await resize(threshold - (i % 2 === 0 ? 1 : 0))
    await check('素材96', i, start, i % 2 === 0)
  }
  for (const direction of [1, -1]) {
    const width = threshold + (direction === 1 ? -2 : 1)
    await resize(width)
    await page.waitForTimeout(450)
    await main.evaluate(el => { el.scrollTop = (el.scrollHeight - el.clientHeight) * 0.82 })
    const origin = await settle()
    for (const step of [1, 2, 3, 2, 1, 0]) {
      await resize(width + direction * step)
      await check('逐像素' + direction, step, origin, step === 0)
    }
  }
  if (baseline || frozen) return
  await resize(1440)
  await page.waitForTimeout(600)
  await main.evaluate(el => { el.scrollTop = el.scrollHeight })
  const last = await settle()
  await resize(2560)
  await check('页尾', 1, last, false)
  await resize(1440)
  await check('页尾', 2, last, true)
}

async function checkReading(density) {
  const keyboard = total === 80
  const threshold = density === '标准' ? 1504 : 1436
  const page = await open(keyboard ? 1440 : threshold - 1, 900, process.argv.includes('--scroll'))
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  const cursors = []
  page.on('request', r => {
    const u = new URL(r.url())
    if (u.pathname === '/api/library') cursors.push(Number(u.searchParams.get('cursor')))
  })
  await page.goto(url)
  await waitCount(page, 20)
  const main = page.locator('main')
  const scroll = ratio => main.evaluate((el, r) => { el.scrollTop = (el.scrollHeight - el.clientHeight) * r }, ratio)
  const resize = width => page.setViewportSize({ width, height: 900 })
  if (!baseline) await radio(page, density).check()
  for (let n = 20; n < total; n += 20) {
    await scroll(1)
    await waitCount(page, Math.min(n + 20, total))
  }
  await scroll(0)
  await page.getByRole('button', { name: '多选' }).click()
  const ids = keyboard ? [3, 8, 25, 57] : [3, 8, 25, 79, 115]
  for (const id of ids) {
    await page.locator('[role=checkbox][aria-label^="选择样本 ' + id + ' "]').evaluate(el => el.click())
  }
  const search = page.getByPlaceholder('搜索标题…')
  const cycles = process.argv.includes('--cycles') || process.argv.includes('--scroll')
  await search.fill(cycles ? '未提交的搜索' : '未提交')
  await page.mouse.move(1000, 560)
  await page.waitForTimeout(420)
  if (cycles) {
    await checkCycles(page, density, cursors, ids, threshold)
    await page.close()
    return
  }
  const comparePosition = async (change, action, original) => {
    const before = await position(page, original)
    if (keyboard && !baseline) assert.equal(before.focus, density)
    await action()
    await page.waitForTimeout(baseline && change.startsWith('旧断点') ? 1400 : 500)
    const after = await position(page, before.id)
    const delta = after.y - before.y
    console.log(JSON.stringify({ density, change, before, after, delta, cursors }))
    // 原版跨断点仍可能同时存在进场和退场两批，单独记录。
    if (baseline && change.startsWith('旧断点')) return
    assert.deepEqual(after.selected, ids)
    assert.equal(after.count, total)
    assert.equal(await search.inputValue(), '未提交')
    assert.deepEqual(cursors, Array.from({ length: Math.ceil(total / 20) }, (_, i) => i * 20))
    if (!baseline && !frozen && !change.startsWith('旧断点')) {
      assert.equal(after.visible, true)
      assert.ok(after.scroll > 0)
      if (change.startsWith('换列')) {
        assert.equal(Math.abs(after.columns - before.columns), 1)
        if (!change.endsWith('0.98')) assert.ok(Math.abs(delta) <= 2)
      }
      if (keyboard) {
        assert.equal(after.focus, density === '标准' ? '紧凑' : '标准')
        assert.ok(await page.locator('[name=card-density]:checked').evaluate(el => el.matches(':focus-visible')))
      }
    }
  }
  for (const ratio of [0.46, 0.82, 0.98]) {
    if (keyboard) {
      await scroll(0)
      if (baseline) await search.evaluate(el => el.blur())
      if (!baseline) await radio(page, density).click()
      await page.mouse.move(1000, 560)
      await page.waitForTimeout(300)
      await page.mouse.wheel(0, Math.round((await position(page)).max * ratio))
      await page.waitForTimeout(350)
      await comparePosition('方向键' + ratio, () => page.keyboard.press(density === '标准' ? 'ArrowRight' : 'ArrowLeft'))
    } else {
      for (const width of [threshold, threshold - 1]) {
        await scroll(ratio)
        await page.waitForTimeout(300)
        await comparePosition('换列' + ratio, () => resize(width))
      }
    }
  }
  if (!keyboard) {
    await resize(1600)
    const sidebar = width => page.locator('aside').evaluate((el, w) => { el.style.width = w + 'px' }, width)
    await sidebar(260)
    await page.waitForTimeout(350)
    await scroll(0.46)
    await page.waitForTimeout(300)
    const sidebarStart = await position(page)
    await comparePosition('侧栏', () => sidebar(0))
    await comparePosition('侧栏恢复', () => sidebar(260), sidebarStart.id)
    await sidebar(68)
    await resize(1440)
    await page.waitForTimeout(400)
    await scroll(0.46)
    await page.waitForTimeout(320)
    const wideStart = await position(page)
    await comparePosition('跨多列', () => resize(2560))
    await comparePosition('跨多列返回', () => resize(1440), wideStart.id)
    await resize(1279)
    await page.waitForTimeout(350)
    await scroll(0.46)
    await page.waitForTimeout(300)
    await comparePosition('旧断点升', () => resize(1280))
    await comparePosition('旧断点降', () => resize(1279))
  }
  const start = await main.evaluate(el => el.scrollTop)
  await page.mouse.wheel(0, start > 120 ? -120 : 120)
  await page.waitForTimeout(300)
  assert.ok(Math.abs(await main.evaluate(el => el.scrollTop) - start) > 80)
  if (!baseline) {
    await page.getByRole('button', { name: '查询', exact: true }).evaluate(el => el.click())
    await page.getByText('没有匹配的素材，请调整筛选条件').waitFor()
    assert.equal(await main.evaluate(el => el.scrollTop), 0)
    assert.equal(cursors.length, Math.ceil(total / 20) + 1)
  }
  await page.close()
}

async function checkEdges() {
  for (const [width, height] of [[320, 740], [390, 844], [640, 900]]) {
    const page = await open(width, height, true)
    await page.goto(url)
    await waitCount(page, 20)
    await page.getByRole('button', { name: '多选' }).tap()
    await page.waitForTimeout(300)
    for (const density of baseline ? ['原版'] : ['紧凑', '标准']) {
      await page.locator('main').evaluate(el => { el.scrollTop = 0 })
      const option = radio(page, density)
      if (!baseline) {
        const hit = await option.evaluate(el => {
          const r = el.getBoundingClientRect()
          const x = r.left + r.width / 2
          const y = r.top + r.height / 2
          return { x, y, h: r.height, hit: document.elementFromPoint(x, y) === el,
            bottom: document.querySelector('main .sticky').getBoundingClientRect().top }
        })
        await page.touchscreen.tap(hit.x, hit.y)
        hit.checked = await option.isChecked()
        if (hit.checked) {
          await page.keyboard.press('Shift+Tab')
          await page.keyboard.press('Tab')
        }
        hit.focus = await option.evaluate(el => el.matches(':focus-visible') && getComputedStyle(el.nextElementSibling).boxShadow !== 'none')
        hit.scroll = await page.locator('main').evaluate(el => el.scrollTop)
        console.log(JSON.stringify({ width, density, ...hit }))
        if (!frozen) assert.ok(hit.hit && hit.h >= 44 && hit.y + hit.h / 2 < hit.bottom && hit.checked && hit.focus && !hit.scroll)
        if (!hit.checked) await option.evaluate(el => el.click())
      }
      if (width === 640) continue
      const task = page.locator(cards).filter({ hasText: '47%' }).first()
      const box = task.getByRole('checkbox')
      const right = await task.evaluate(el => {
        el.testHits = []
        el.onclickCapture = event => el.testHits.push(!!event.target.closest('[role=checkbox]'))
        el.addEventListener('click', el.onclickCapture, true)
        const cover = el.firstElementChild
        document.querySelector('main').scrollTop += cover.getBoundingClientRect().top - 65
        return cover.getBoundingClientRect().right
      })
      await page.waitForTimeout(180)
      const results = []
      for (const [dx, dy] of [[1, 1], [2, 2], [43, 1], [43, 43], [1, 43], [22, 22]]) {
        const x = right - dx
        const y = 65 + dy
        const before = await box.isChecked()
        const target = await page.evaluate(([x, y]) => !!document.elementFromPoint(x, y).closest('[role=checkbox]'), [x, y])
        await page.touchscreen.tap(x, y)
        results.push({ x, y, target, changed: before !== await box.isChecked() })
      }
      const { top, hits } = await task.evaluate(el => {
        el.removeEventListener('click', el.onclickCapture, true)
        return { top: el.firstElementChild.getBoundingClientRect().top, hits: el.testHits }
      })
      console.log(JSON.stringify({ width, density, right, top, results, hits }))
      if (!baseline && !frozen) {
        assert.equal(top, 65)
        assert.equal(right, width - 17)
        assert.deepEqual(hits, results.map(() => true))
        assert.ok(results.every(r => r.target && r.changed))
        assert.equal(await page.getByRole('dialog').count(), 0)
        assert.equal(await page.locator('[role=checkbox][aria-checked=true]').count(), 0)
      }
    }
    await page.close()
  }
}

async function checkFocus() {
  for (const [width, height] of [[390, 844], [640, 900]]) {
    for (const motion of ['no-preference', 'reduce']) {
      for (const density of baseline ? ['原版'] : ['标准', '紧凑']) {
        const page = await open(width, height, true)
        await page.emulateMedia({ reducedMotion: motion })
        if (density === '紧凑') await page.addInitScript(k => localStorage.setItem(k, 'compact'), key)
        const actions = []
        page.on('request', req => { if (req.method() !== 'GET') actions.push(req.url()) })
        await page.goto(url)
        await waitCount(page, 20)
        await page.waitForTimeout(800)
        const multi = page.getByRole('button', { name: '多选' })
        for (let i = 0; i < 32 && !await multi.evaluate(el => el === document.activeElement); i++) {
          await page.keyboard.press('Tab')
        }
        assert.ok(await multi.evaluate(el => el === document.activeElement))
        for (const selecting of [false, true]) {
          if (selecting) {
            await multi.click()
            await page.getByRole('button', { name: '取消', exact: true }).focus()
          }
          const steps = selecting ? 5 : 11
          for (const direction of ['Tab', 'Shift+Tab']) {
            for (let i = 1; i <= (direction === 'Tab' ? steps : steps - 1); i++) {
              await page.keyboard.press(direction)
              await page.waitForTimeout(120)
              const hit = await page.evaluate(selector => {
                const el = document.activeElement
                const card = el.closest(selector)
                if (!card) return null
                const main = document.querySelector('main')
                const top = main.getBoundingClientRect().top
                const bottom = main.querySelector('.sticky').getBoundingClientRect().top
                const box = el.matches('[role=checkbox]')
                const r = (box ? el.parentElement : el).getBoundingClientRect()
                const name = el.getAttribute('aria-label') || el.textContent
                return {
                  id: Number(card.querySelector('p').textContent.match(/样本 (\d+)/)[1]),
                  name: box ? '勾选' : name, y: r.top, end: r.bottom, top, bottom, scroll: main.scrollTop,
                  visible: r.top >= top + 3 && r.bottom <= bottom - 3 && r.left >= 3 && r.right <= innerWidth - 3,
                  focused: el.matches(':focus-visible'),
                  ring: getComputedStyle(el).outlineStyle !== 'none' || getComputedStyle(el).boxShadow !== 'none',
                  hit: el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2))
                }
              }, cards)
              if (!hit) {
                assert.ok(!baseline && (direction === 'Tab' ? i === 1 : i === steps - 1))
                continue
              }
              console.log(JSON.stringify({ width, motion, density, selecting, direction, i, ...hit }))
              if (!baseline && !frozen) assert.ok(hit.focused && hit.ring && hit.visible && hit.hit)
            }
          }
        }
        assert.deepEqual(actions, [])
        await page.close()
      }
    }
  }
}

try {
  if (process.argv.includes('--focus')) {
    await checkFocus()
  } else if (process.argv.includes('--edges')) {
    await checkEdges()
  } else if (total > 67) {
    for (const density of ['标准', '紧凑']) await checkReading(density)
  } else {
    await compare()
    if (!baseline) {
      await checkWidths()
      await checkState()
      await checkTouch()
      await checkMotion()
    }
  }
  assert.deepEqual(errors, [])
  console.log(browser.version(), baseline || frozen ? '对照采样完成' : '检查通过', '无控制台错误、页面异常或外部请求')
} finally {
  await browser.close()
  server.closeAllConnections()
  server.close()
}
