// Build and preview with VITE_PUBLIC_BASE=/studyagent/. Synthetic responses only.
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
const origin = process.env.INTEGRATION_TEST_ORIGIN || 'http://127.0.0.1:18171'
assert.equal(new URL(origin).hostname, '127.0.0.1')
const fixtures = JSON.parse(
  await readFile(new URL('../../tests/fixtures/integration_v1.json', import.meta.url)),
)
const nav = fixtures[3][1].nav_id
const ticket = fixtures[16][1].handoff_id
const root = origin + '/studyagent/student'
const source = '/physics/app?module=bank'
const start = root + '?handoff_id=' + ticket + '&nav_id=' + nav + '&return_to=' + encodeURIComponent(source)
const browser = await chromium.launch({ channel: 'chrome', args: ['--disable-background-networking'] })
const ctx = await browser.newContext({
  viewport: { width: 1920, height: 1130 },
  hasTouch: true,
  serviceWorkers: 'block',
})
const page = await ctx.newPage()
const errors = []
const calls = []
page.on('pageerror', (e) => errors.push(e.message))
page.setDefaultTimeout(7500)
const hint = fixtures[46][1].hint_id
let shown = 0
let disconnected = null
let consumes = 0
let rejectSession = false
let rejectProof = ''
let logoutCalls = 0
let checkReceiptReplay = true
const historyTraceRequests = new Map()
await ctx.addInitScript(() => {
  if (!new URL(location.href).searchParams.has('handoff_id')) return
  localStorage.setItem('studyagent-access-token', 'stale')
  localStorage.setItem('studyagent-refresh-token', 'stale')
  localStorage.setItem('studyagent-id-token-hint', 'old-hint')
})
await ctx.route('**/*', async (r) => {
  const u = new URL(r.request().url())
  if (u.origin !== origin) return r.abort()
  if (u.pathname.startsWith('/api/')) {
    errors.push('Request bypassed the campus application prefix: ' + u.pathname)
    return r.abort()
  }
  if (!u.pathname.startsWith('/studyagent/api/')) {
    if (u.pathname === '/physics/app') return r.fulfill({ body: '返回成功' })
    return r.continue()
  }
  const p = u.pathname.split('/api/')[1]
  calls.push(p)
  const historyTrace = r.request().headers()['x-studyagent-history-trace']
  if (historyTrace) historyTraceRequests.set(p, historyTrace)
  if (r.request().method() === 'POST') assert.equal(r.request().headers().origin, origin)
  let json = []
  const headers = {}
  if (p.endsWith('/consume')) {
    consumes++
    if (rejectProof) {
      const expired = rejectProof === 'sso_expired'
      return r.fulfill({ status: expired ? 401 : 403, json: {
        error: rejectProof,
        message: expired ? '请从学校中控重新打开' : '请先从学校中控打开一次目标应用完成首次确认，之后即可免登互通',
        resume: null,
      } })
    }
    assert.deepEqual(r.request().postDataJSON(), {
      consume_id: nav,
      nav_id: nav,
      target_path: '/studyagent/student',
      return_to: source,
    })
    assert.equal(r.request().headers()['x-campus-request'], '1')
    json = { path: '/studyagent/student?c=1', nav_id: nav, return_to: source, session: fixtures[19][1] }
  } else if (p === 'auth/me') {
    if (rejectSession) return r.fulfill({
      status: 401, json: { detail: { error: 'campus_session_invalidated' } },
    })
    assert.equal(r.request().headers().authorization, 'Bearer synthetic-access')
    json = { id: 1, username: 'student', full_name: '示例', role: 'student', must_change_password: false }
  } else if (p === 'auth/logout') {
    logoutCalls++
    assert.equal(r.request().headers().authorization, undefined)
    assert.equal(r.request().postDataJSON().refresh_token, '')
    json = { status: 'ok' }
  } else if (p === 'auth/refresh') {
    return r.fulfill({ status: 401, json: { detail: { error: 'campus_session_invalidated' } } })
  } else if (p.includes('navigation/')) json = { return_to: source, expires_at: Date.now() + 720000 }
  else if (p.endsWith('/context')) {
    json = { context: {
      ...fixtures[21][1].context, stem_md: '合成题面![题图](asset:car)',
      child_md: '观察 $v_0$。![题图](asset:car)', images: [{ asset_id: 'car', mime: 'image/png' }],
    } }
    headers.ETag = '"' + nav + '"'
  } else if (p.endsWith('/images/car')) {
    const request = r.request().headers()
    assert.equal(request.authorization, 'Bearer synthetic-access')
    assert.equal(request['x-campus-request'], '1')
    assert.equal(request['if-match'], '"' + nav + '"')
    return r.fulfill({
      contentType: 'image/png', headers: { ETag: '"' + nav + '"' },
      body: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIW2P4//8/AwAI/AL+KDvJFAAAAABJRU5ErkJggg==', 'base64'),
    })
  } else if (p === 'chat/history/1')
    json = {
      id: 1,
      subject: '物理',
      has_integration_context: true,
      guidance_stage: 'initial_guidance',
      messages: [
        { role: 'user', id: 6, content: '质点参考系如何选？' },
        {
          role: 'assistant',
          id: 7,
          content: '先确定哪个物体的位置变化？',
          hint_id: hint,
          physics_resources: true,
        },
      ],
    }
  else if (p === 'chat/history/2')
    json = {
      id: 2,
      subject: '物理',
      has_integration_context: false,
      guidance_stage: 'initial_guidance',
      messages: [{
        role: 'user',
        id: 8,
        content: '请看上一张题图。',
        attachment: { attachment_id: '42', url: '/api/chat/attachments/42', content_type: 'image/png', filename: '题图.png' },
      }],
    }
  else if (p === 'chat/attachments/42')
    return r.fulfill({ status: 401, json: { detail: 'Invalid token' } })
  else if (p === 'chat/subjects') json = [{ name: '物理' }]
  else if (p === 'chat/models') json = [{ key: 'test', name: '示例', description: '测试' }]
  else if (p === 'chat/hints/clock') json = fixtures[43][1]
  else if (p.endsWith('/shown')) {
    const proof = r.request().postDataJSON()
    if (!checkReceiptReplay) return r.fulfill({ json: { event_id: proof.event_id, status: 'confirmed', revision: 1 } })
    if (!disconnected) {
      disconnected = proof
      return r.abort('internetdisconnected')
    }
    assert.deepEqual(proof, disconnected)
    shown++
    json = { event_id: r.request().postDataJSON().event_id, status: 'confirmed', revision: 1 }
  } else if (p.endsWith('/config')) json = fixtures[7][1]
  else if (p.endsWith('/recommendations')) json = fixtures[13][1]
  else if (p === 'chat/history') json = [
    { id: 1, subject: '物理', topic: '参考系', is_archived: false },
    { id: 2, subject: '物理', topic: '题图里的受力', guidance_stage: 'initial_guidance', is_archived: false },
  ]
  return r.fulfill({ json, headers })
})
try {
  await page.goto(start)
  await page.getByText('合成题面', { exact: true }).first().waitFor()
  await page.waitForFunction(() => document.querySelector('.campus-material img')?.naturalWidth > 0)
  assert.equal(await page.locator('.campus-material img[src^="blob:"]').count(), 1)
  assert.doesNotMatch(await page.locator('.campus-material').innerText(), /asset:|!\[题图\]/)
  assert.equal(await page.locator('.campus-material .katex').count(), 1)
  assert.equal(calls[0], 'integration/v1/handoffs/' + ticket + '/consume')
  assert.equal(await page.evaluate(() => localStorage.getItem('studyagent-id-token-hint')), null)
  assert.equal(page.url(), root + '?c=1&nav_id=' + nav)
  assert(!calls.some((p) => p === 'auth/refresh' || p === 'chat/stream'))
  const chip = page.getByRole('button', { name: /相关练习/ })
  await chip.waitFor()
  assert.equal(await chip.getAttribute('aria-expanded'), 'false')
  for (const button of [chip, page.getByRole('button', { name: '返回练习' })]) {
    const box = await button.boundingBox()
    assert(box && box.width >= 44 && box.height >= 44)
  }
  await chip.tap()
  assert.equal(await chip.getAttribute('aria-expanded'), 'true')
  await page.waitForFunction(() => document.querySelector('[data-hint-id]'))
  for (let i = 0; !disconnected && i < 40; i++) await page.waitForTimeout(50)
  assert.ok(disconnected)
  const countQueue = () =>
    page.evaluate(
      () =>
        new Promise((resolve, reject) => {
          const db = indexedDB.open('studyagent-hints-v1-1', 1)
          db.onerror = () => reject(db.error)
          db.onsuccess = () => {
            const count = db.result.transaction('events').objectStore('events').count()
            count.onsuccess = () => {
              db.result.close()
              resolve(count.result)
            }
          }
        }),
    )
  assert.equal(await countQueue(), 1)
  await page.evaluate(() => window.dispatchEvent(new Event('online')))
  for (let i = 0; !shown && i < 40; i++) await page.waitForTimeout(50)
  for (let i = 0; (await countQueue()) && i < 40; i++) await page.waitForTimeout(50)
  assert.equal(await countQueue(), 0)
  assert.equal(shown, 1)
  await page.getByRole('button', { name: '返回练习' }).tap()
  await page.waitForURL(origin + source + '&back_id=' + nav)
  await page.goto(start + '&nav_id=' + nav)
  await page.locator('.campus-stop').waitFor()
  assert.equal(consumes, 1)
  assert.equal(await page.locator('.chat-panel').count(), 0)
  checkReceiptReplay = false
  await page.goto(start)
  await page.getByText('合成题面', { exact: true }).first().waitFor()
  await page.evaluate(() => {
    sessionStorage.setItem('campus_learning_nav_stack', '[{}]')
    localStorage.setItem('studyagent-sso-session', '1')
  })
  rejectSession = true
  await page.evaluate(() => {
    window.dispatchEvent(new Event('blur'))
    document.dispatchEvent(new Event('visibilitychange'))
    window.dispatchEvent(new Event('focus'))
  })
  await page.getByText('请从学校中控重新打开', { exact: true }).first().waitFor()
  await page.waitForURL(origin + '/studyagent/login')
  assert.deepEqual(await page.evaluate(() => [
    localStorage.getItem('studyagent-access-token'),
    localStorage.getItem('studyagent-refresh-token'),
    JSON.parse(sessionStorage.getItem('campus_learning_nav_stack') || '{"frames":[]}').frames,
  ]), [null, null, []])
  assert(!calls.some(p => p === 'auth/refresh' || p === 'auth/oidc/login' || p === 'integration/v1/resume'))

  rejectSession = false
  await page.goto(start)
  await page.getByText('合成题面', { exact: true }).first().waitFor()
  await page.evaluate(() => {
    localStorage.removeItem('studyagent-access-token')
    localStorage.removeItem('studyagent-refresh-token')
  })
  page.once('dialog', dialog => dialog.accept())
  await page.getByRole('button', { name: '退出登录' }).click()
  await page.waitForURL(origin + '/studyagent/login')
  assert.equal(logoutCalls, 1)

  rejectProof = 'sso_expired'
  await page.goto(start)
  await page.locator('.campus-stop').getByText('请从学校中控重新打开').waitFor()
  rejectProof = 'identity_unbound'
  await page.goto(start)
  await page.locator('.campus-stop')
    .getByText('请先从学校中控打开一次目标应用完成首次确认，之后即可免登互通').waitFor()
  assert(!calls.some(p => p === 'auth/oidc/login' || p === 'integration/v1/resume'))

  rejectProof = ''
  await page.goto(start)
  await page.getByText('合成题面', { exact: true }).first().waitFor()
  await page.getByRole('button', { name: '对话历史', exact: true }).click()
  await page.locator('.conversation-card__open').filter({ hasText: '题图里的受力' }).click()
  await page.getByText(/^诊断编号 /).waitFor()
  assert.equal(page.url(), origin + '/studyagent/login')
  const paths = ['chat/history/2', 'chat/attachments/42', 'auth/refresh']
  const tags = paths.map(p => historyTraceRequests.get(p))
  assert(tags.every(tag => /^[0-9a-f]{32}\.[1-9]\d*$/.test(tag ?? '')))
  const [traceId] = tags[0].split('.')
  assert(tags.every(tag => tag.startsWith(traceId + '.')))
  const steps = tags.map(tag => Number(tag.split('.')[1]))
  assert(steps[0] < steps[1] && steps[1] < steps[2])
  await page.getByText('诊断编号 ' + traceId, { exact: true }).waitFor()
  await page.reload()
  await page.getByText('诊断编号 ' + traceId, { exact: true }).waitFor()
  assert.deepEqual(errors, [])
  console.log(
    'PASS masked entry, account switch, foreground invalidation, logout without tokens, expired proof, context, touch targets, receipt, return, duplicate key rejection and old-chat recovery trace',
  )
} finally {
  await browser.close()
}
