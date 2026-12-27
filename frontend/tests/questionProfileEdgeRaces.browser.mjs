import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { mkdir, readFile } from 'node:fs/promises'
import { extname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

async function loadPlaywright() {
  const candidates = [
    process.env.PLAYWRIGHT_MODULE,
    'playwright/test',
    join(resolve(process.execPath, '../..'), 'lib/node_modules/playwright/test.mjs'),
  ].filter(Boolean)
  let lastError
  for (const specifier of candidates) {
    try {
      return await import(specifier)
    } catch (err) {
      lastError = err
    }
  }
  throw lastError
}

const { chromium, expect } = await loadPlaywright()

const testDir = fileURLToPath(new URL('.', import.meta.url))
const distDir = resolve(testDir, '../dist')
const screenshotDir = process.env.QP_T4T5_SCREENSHOTS || ''
if (screenshotDir) {
  await mkdir(screenshotDir, { recursive: true })
}

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.json': 'application/json; charset=utf-8',
  '.woff2': 'font/woff2',
  '.woff': 'font/woff',
}

function createGate() {
  let resolveGate
  const promise = new Promise((res) => { resolveGate = res })
  return { promise, release: (value) => resolveGate(value) }
}

function parseIfMatch(header) {
  if (!header) return null
  let value = String(header).trim()
  if (value.startsWith('"') && value.endsWith('"')) value = value.slice(1, -1)
  if (!/^\d+$/.test(value)) return NaN
  return Number(value)
}

function make11PhysicsItems() {
  const items = []
  for (let i = 0; i < 11; i++) {
    const id = 501 + i
    items.push({
      id,
      occurred_at: new Date(Date.UTC(2026, 11, 26, 10, 59 - i, 0)).toISOString(),
      task_label: i === 10 ? '第11条物理第二页记录' : (i === 0 ? '物理第1条待撤回记录' : `物理普通记录${i + 1}`),
      actions: ['核验判断'],
      source_status: i === 0 ? 'student_disputed' : 'self_explicit',
      uptake_status: 'apply',
      revision: 1,
      correction_code: i === 0 ? 'wrong_source' : null,
      conversation_id: 42,
      user_message_id: 401 + i,
    })
  }
  return items
}

function makeChineseItems() {
  return [
    {
      id: 601,
      occurred_at: '2026-12-26T09:00:00+00:00',
      task_label: '语文独立记录601',
      actions: ['对照方法或说法'],
      source_status: 'self_explicit',
      uptake_status: 'unknown',
      revision: 1,
      correction_code: null,
      conversation_id: 43,
      user_message_id: 601,
    },
  ]
}

function createState() {
  return {
    user: {
      id: 1001,
      username: 'stu_t4t5',
      full_name: '林同学',
      role: 'student',
      must_change_password: false,
      must_accept_user_notice: false,
    },
    preferences: {
      record_enabled: true,
      teacher_share_enabled: false,
      history_enabled: false,
      pilot_available: true,
      available_subjects: ['物理', '语文'],
      share_scope: [],
      generation: 1,
      revision: 1,
      notice_version: 'question-profile-p1',
      updated_at: '2026-12-26T08:00:00+00:00',
    },
    evidenceBySubject: {
      物理: make11PhysicsItems(),
      语文: makeChineseItems(),
    },
    failNextPatch409: false,
    failNextDelete409: false,
    failNextPrefs503: false,
    failNextPhysicsPage1Status: 0,
    failNextPhysicsPage2Status: 0,
    gates: {
      patch: null,
      deleteItem: null,
      deleteSubject: null,
      physicsPage1: null,
      physicsPage2: null,
      prefsGet: null,
    },
    patchCount: 0,
    deleteCount: 0,
    prefsGetCount: 0,
    logoutCalled: false,
  }
}

let state = createState()

async function readBody(req) {
  const chunks = []
  for await (const chunk of req) chunks.push(chunk)
  return Buffer.concat(chunks)
}

const server = createServer(async (req, res) => {
  const url = new URL(req.url, 'http://127.0.0.1')
  const pathname = url.pathname

  if (pathname.startsWith('/api/')) {
    const rawBody = await readBody(req)
    const sendJson = (status, data, extraHeaders = {}) => {
      res.writeHead(status, {
        'Content-Type': 'application/json; charset=utf-8',
        'Cache-Control': 'no-store',
        ...extraHeaders,
      })
      res.end(JSON.stringify(data))
    }

    if (pathname === '/api/auth/me') return sendJson(200, state.user)
    if (pathname === '/api/auth/logout' && req.method === 'POST') {
      state.logoutCalled = true
      return sendJson(200, { detail: 'ok' })
    }
    if (pathname === '/api/feedback/unread-summary') {
      return sendJson(200, { unread_feedback_replies: 0, unread_release_notes: 0, has_unread: false })
    }
    if (pathname === '/api/incentive/me/summary') {
      return sendJson(200, {
        total_points: 120, level: 2, next_level_points: 250,
        current_streak_days: 3, longest_streak_days: 5, badges: [], counters: {}, has_unread_praise: false,
      })
    }
    if (pathname === '/api/incentive/me/report') {
      return sendJson(200, {
        period: 'week', event_counts: {}, subject_points: {}, daily_points: [],
        followup_rate: 0, early_resolve_rate: 0, narrative: '保持思考节奏。',
      })
    }
    if (pathname === '/api/incentive/me/praises') return sendJson(200, [])
    if (pathname === '/api/notifications/active') return sendJson(200, [])

    if (pathname === '/api/question-profile/me/preferences' && req.method === 'GET') {
      state.prefsGetCount += 1
      if (state.gates.prefsGet) {
        const g = state.gates.prefsGet
        state.gates.prefsGet = null
        const override = await g.promise
        if (override && typeof override === 'object' && 'status' in override) {
          return sendJson(override.status, override.data ?? { detail: '偏好服务暂时不可用' }, override.headers || {})
        }
      }
      if (state.failNextPrefs503) {
        state.failNextPrefs503 = false
        return sendJson(503, { detail: '偏好服务暂时不可用' })
      }
      return sendJson(200, state.preferences, { ETag: `"${state.preferences.revision}"` })
    }
    if (pathname === '/api/question-profile/me' && req.method === 'GET') {
      const subject = url.searchParams.get('subject') || '物理'
      if (!state.preferences.pilot_available || !state.preferences.record_enabled) {
        return sendJson(200, {
          status: 'disabled', window_days: 28, distinct_tasks: 0, known_tasks: 0,
          observations: [], coverage_truncated: false, records_may_be_incomplete: false, updated_at: null,
        })
      }
      return sendJson(200, {
        status: subject === '物理' ? 'ready' : 'collecting',
        window_days: 28,
        distinct_tasks: subject === '物理' ? 4 : 1,
        known_tasks: subject === '物理' ? 3 : 1,
        observations: subject === '物理' ? [{
          action: 'verify',
          description: '近四周物理，3道可核对的题中，有2道出现过「核验判断」。',
          source_count: 3,
          supporting_tasks: 2,
          after_hint: null,
          evidence_ids: [502],
        }] : [],
        coverage_truncated: false,
        records_may_be_incomplete: false,
        updated_at: '2026-12-26T10:59:00+00:00',
      })
    }
    if (pathname === '/api/question-profile/me/evidence' && req.method === 'GET') {
      const subject = url.searchParams.get('subject') || '物理'
      const cursor = url.searchParams.get('cursor')
      if (subject === '物理' && !cursor && state.gates.physicsPage1) {
        const g = state.gates.physicsPage1
        state.gates.physicsPage1 = null
        await g.promise
      }
      if (subject === '物理' && !cursor && state.failNextPhysicsPage1Status) {
        const status = state.failNextPhysicsPage1Status
        state.failNextPhysicsPage1Status = 0
        return sendJson(status, { detail: '当前暂无访问权限' })
      }
      if (subject === '物理' && cursor === 'cursor-page-2' && state.gates.physicsPage2) {
        const g = state.gates.physicsPage2
        state.gates.physicsPage2 = null
        await g.promise
      }
      if (subject === '物理' && cursor === 'cursor-page-2' && state.failNextPhysicsPage2Status) {
        const status = state.failNextPhysicsPage2Status
        state.failNextPhysicsPage2Status = 0
        return sendJson(status, { detail: '当前暂无访问权限' })
      }
      // Real backend contract: disabled/opted-out returns HTTP 200 with empty items and null cursor
      if (!state.preferences.pilot_available || !state.preferences.record_enabled) {
        return sendJson(200, { items: [], next_cursor: null })
      }
      const all = state.evidenceBySubject[subject] || []
      if (!cursor) {
        const page1 = all.slice(0, 10)
        return sendJson(200, { items: page1, next_cursor: all.length > 10 ? 'cursor-page-2' : null })
      }
      if (cursor === 'cursor-page-2') {
        return sendJson(200, { items: all.slice(10), next_cursor: null })
      }
      return sendJson(200, { items: [], next_cursor: null })
    }
    if (pathname.startsWith('/api/question-profile/me/evidence/') && req.method === 'PATCH') {
      state.patchCount += 1
      const id = Number(pathname.split('/').pop())
      const expected = parseIfMatch(req.headers['if-match'])
      const body = JSON.parse(rawBody.toString('utf8'))
      if (state.gates.patch) {
        const g = state.gates.patch
        state.gates.patch = null
        await g.promise
      }
      for (const list of Object.values(state.evidenceBySubject)) {
        const hit = list.find((item) => item.id === id)
        if (hit) {
          if (state.failNextPatch409) {
            state.failNextPatch409 = false
            hit.revision += 1
            return sendJson(409, { detail: '记录已更新，请刷新后重试' })
          }
          if (expected !== hit.revision) return sendJson(409, { detail: '记录已更新，请刷新后重试' })
          hit.correction_code = body.action === 'correct' ? body.reason_code : null
          hit.source_status = body.action === 'correct' && body.reason_code === 'wrong_source' ? 'student_disputed' : 'self_explicit'
          hit.revision += 1
          return sendJson(200, hit, { ETag: `"${hit.revision}"` })
        }
      }
      return sendJson(404, { detail: '记录不存在' })
    }
    if (pathname === '/api/question-profile/me/evidence' && req.method === 'DELETE') {
      state.deleteCount += 1
      const subject = url.searchParams.get('subject')
      const scope = url.searchParams.get('scope')
      const expected = parseIfMatch(req.headers['if-match'])
      if (state.gates.deleteSubject) {
        const g = state.gates.deleteSubject
        state.gates.deleteSubject = null
        await g.promise
      }
      if (expected !== state.preferences.revision) {
        return sendJson(409, { detail: '偏好版本已更新，请刷新后重试' })
      }
      if (scope === 'all') {
        for (const key of Object.keys(state.evidenceBySubject)) {
          state.evidenceBySubject[key] = []
        }
        state.preferences.generation += 1
        state.preferences.revision += 1
        res.writeHead(204, { 'Cache-Control': 'no-store', ETag: `"${state.preferences.revision}"` })
        res.end()
        return
      }
      if (subject && state.evidenceBySubject[subject]) {
        state.evidenceBySubject[subject] = []
        state.preferences.revision += 1
        res.writeHead(204, { 'Cache-Control': 'no-store', ETag: `"${state.preferences.revision}"` })
        res.end()
        return
      }
      return sendJson(400, { detail: 'missing subject' })
    }
    if (pathname.startsWith('/api/question-profile/me/evidence/') && req.method === 'DELETE') {
      state.deleteCount += 1
      const id = Number(pathname.split('/').pop())
      const expected = parseIfMatch(req.headers['if-match'])
      if (state.gates.deleteItem) {
        const g = state.gates.deleteItem
        state.gates.deleteItem = null
        await g.promise
      }
      for (const subject of Object.keys(state.evidenceBySubject)) {
        const hit = state.evidenceBySubject[subject].find((item) => item.id === id)
        if (hit) {
          if (state.failNextDelete409) {
            state.failNextDelete409 = false
            hit.revision += 1
            return sendJson(409, { detail: '记录已更新，请刷新后重试' })
          }
          if (expected !== hit.revision) return sendJson(409, { detail: '记录已更新，请刷新后重试' })
          state.evidenceBySubject[subject] = state.evidenceBySubject[subject].filter((item) => item.id !== id)
          res.writeHead(204, { 'Cache-Control': 'no-store' })
          res.end()
          return
        }
      }
      return sendJson(404, { detail: '记录不存在' })
    }
    return sendJson(404, { detail: 'unmocked api: ' + pathname })
  }

  const relPath = pathname === '/' ? 'index.html' : pathname.replace(/^\/+/, '')
  const candidate = resolve(distDir, relPath)
  try {
    if (candidate.startsWith(distDir)) {
      const content = await readFile(candidate)
      res.writeHead(200, { 'Content-Type': MIME[extname(candidate)] || 'application/octet-stream' })
      res.end(content)
      return
    }
  } catch { /* SPA fallback */ }
  const indexHtml = await readFile(join(distDir, 'index.html'))
  res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' })
  res.end(indexHtml)
})

await new Promise((resolveListen) => server.listen(0, '127.0.0.1', resolveListen))
const { port } = server.address()
const baseUrl = `http://127.0.0.1:${port}`
const browser = await chromium.launch({ channel: 'chrome', args: ['--disable-background-networking'] })

async function shot(page, name) {
  if (screenshotDir) {
    await page.screenshot({ path: join(screenshotDir, `${name}.png`), fullPage: false, animations: 'disabled' })
  }
}

async function openContext(viewport = { width: 1024, height: 768 }, hasTouch = false) {
  const context = await browser.newContext({ baseURL: baseUrl, viewport, hasTouch, serviceWorkers: 'block' })
  await context.addInitScript(() => {
    localStorage.setItem('studyagent-access-token', 'synthetic-t4t5')
    localStorage.setItem('studyagent-refresh-token', 'synthetic-refresh')
    localStorage.setItem('studyagent-campus-sso-session', '1')
    localStorage.setItem('studyagent-sidebar-collapsed', '1')
  })
  const page = await context.newPage()
  const errors = []
  page.on('pageerror', (err) => errors.push(err.message))
  return { context, page, errors }
}

const failures = []
async function runCase(name, fn) {
  try {
    await fn()
    console.log(`PASS ${name}`)
  } catch (err) {
    console.error(`FAIL ${name}: ${err.message}`)
    failures.push({ name, message: err.message })
  }
}

try {
  // T4a + T4b + T4c: Delayed Physics undo / correct / delete resolving after switching to 语文 must NOT wipe 语文; switching back to 物理 reads fresh state!
  await runCase('T4a+T4b+T4c delayed Physics undo/correct/delete after switching to Chinese never clears Chinese and reloads Physics on return', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.getByText('物理第1条待撤回记录')).toBeVisible()

    // T4a: Delayed undo on Physics -> switch to Chinese -> release Physics PATCH
    const undoGate = createGate()
    state.gates.patch = undoGate
    await page.locator('.qp-evidence-card').filter({ hasText: '物理第1条待撤回记录' }).getByRole('button', { name: '撤销更正' }).tap()
    await page.getByRole('tab', { name: '语文' }).tap()
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    undoGate.release()
    await page.waitForTimeout(200)
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    assert.equal(state.patchCount, 1)

    // Switch back to Physics -> reads fresh uncorrected state (no longer has wrong_source badge)
    await page.getByRole('tab', { name: '物理' }).tap()
    const card1 = page.locator('.qp-evidence-card').filter({ hasText: '物理第1条待撤回记录' })
    await expect(card1).toBeVisible()
    await expect(card1).toContainText('● 可核对')
    await expect(card1).not.toContainText('已更正')

    // T4b: Delayed correction on Physics -> switch to Chinese -> release Physics PATCH
    const corrGate = createGate()
    state.gates.patch = corrGate
    await card1.getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByText('提问动作归类不准确').tap()
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    // Wait briefly so PATCH is in flight, then close dialog & switch to Chinese
    await page.waitForTimeout(50)
    await page.keyboard.press('Escape')
    await page.getByRole('tab', { name: '语文' }).tap()
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    corrGate.release()
    await page.waitForTimeout(200)
    await expect(page.getByText('语文独立记录601')).toBeVisible()

    // T4c: Switch back to Physics, delayed single-delete -> switch to Chinese -> release DELETE
    await page.getByRole('tab', { name: '物理' }).tap()
    await expect(card1).toContainText('已更正：提问动作归类不准确')
    const delGate = createGate()
    state.gates.deleteItem = delGate
    await card1.getByRole('button', { name: '删除这条' }).tap()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await page.waitForTimeout(50)
    await page.keyboard.press('Escape')
    await page.getByRole('tab', { name: '语文' }).tap()
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    delGate.release()
    await page.waitForTimeout(200)
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    await page.getByRole('tab', { name: '物理' }).tap()
    await expect(page.getByText('物理第1条待撤回记录')).toHaveCount(0)

    assert.deepEqual(errors, [])
    await context.close()
  })

  // T5a: 409 correction refresh where pilot disables BETWEEN page 1 and page 2 (page 2 returns HTTP 200 empty tail)
  await runCase('T5a 409 correction refresh detects mid-pagination pilot disable on 200 empty tail and wipes old evidence', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()

    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByText('提问动作归类不准确').tap()
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')

    const p2Gate = createGate()
    state.gates.physicsPage2 = p2Gate
    const patchesBefore = state.patchCount
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await page.waitForTimeout(120)
    // Disable pilot while page 2 is in flight so page 2 returns HTTP 200 { items: [], next_cursor: null }
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    p2Gate.release()

    await expect(corrDialog).not.toContainText('已被删除')
    await expect(corrDialog).toContainText('试点已暂停')
    await expect(corrDialog.locator('input[value="wrong_action"]')).toBeChecked()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()
    assert.equal(state.patchCount, patchesBefore)
    await shot(page, 't5a-tablet-1024-mid-page-disabled-correction')

    await corrDialog.getByRole('button', { name: '取消' }).tap()
    await expect(page.locator('.qp-panel')).toContainText('○ 试点已暂停')
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(page.getByText('物理第1条待撤回记录')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '关闭我的记录' })).toBeVisible()
    await expect(page.getByRole('button', { name: '删除我的提问记录' })).toBeVisible()
    assert.deepEqual(errors, [])
    await context.close()
  })

  // T5b: 409 single-delete refresh where pilot disables BETWEEN page 1 and page 2 (page 2 returns 200 empty tail)
  await runCase('T5b 409 single-delete refresh detects mid-pagination pilot disable on 200 empty tail and wipes old evidence', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 360, height: 780 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()

    state.failNextDelete409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '删除这条' }).tap()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toContainText('记录版本已变化')

    const p2Gate = createGate()
    state.gates.physicsPage2 = p2Gate
    const deletesBefore = state.deleteCount
    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()
    await page.waitForTimeout(120)
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    p2Gate.release()

    await expect(delDialog).not.toContainText('已被删除')
    await expect(delDialog).toContainText('试点已暂停')
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeDisabled()
    assert.equal(state.deleteCount, deletesBefore)
    await shot(page, 't5b-mobile-360-mid-page-disabled-delete')

    await delDialog.getByRole('button', { name: '取消' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(page.locator('.qp-panel')).toContainText('○ 试点已暂停')
    assert.deepEqual(errors, [])
    await context.close()
  })

  // T5c: 409 correction refresh where page 2 returns 200 empty tail AND visibility check fails 503 -> must NOT say deleted AND must immediately hide old summary/evidence/locate/cursor!
  await runCase('T5c correction 409 empty tail with 503 visibility check hides old view, preserves selection, and supports read-only recovery', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()

    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByText('题目或上下文归属有误').tap()
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')

    const p2Gate = createGate()
    state.gates.physicsPage2 = p2Gate
    const patchesBefore = state.patchCount
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await page.waitForTimeout(120)
    // Disable pilot while page 2 is in flight so page 2 returns 200 empty tail, and make tail prefs check return 503
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    state.failNextPrefs503 = true
    p2Gate.release()

    await expect(corrDialog).toContainText('刷新最新版本失败')
    await expect(corrDialog).not.toContainText('已被删除')
    await expect(corrDialog.locator('input[value="wrong_context"]')).toBeChecked()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()
    assert.equal(state.patchCount, patchesBefore)
    // Sensitive old summary, evidence, locate buttons, and cursor must ALREADY be hidden even before closing dialog
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(page.getByText('近四周物理，3道可核对的题中')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '定位原对话' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: '加载更多记录' })).toHaveCount(0)

    await corrDialog.getByRole('button', { name: '取消' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(page.getByText('近四周物理，3道可核对的题中')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '重新加载' })).toBeVisible()
    // Recovery after prefs 503 clears: now pilot is confirmed paused -> transitions to paused state with opt-out/delete
    await page.getByRole('button', { name: '重新加载' }).tap()
    await expect(page.locator('.qp-panel')).toContainText('○ 试点已暂停')
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '关闭我的记录' })).toBeVisible()
    await expect(page.getByRole('button', { name: '删除我的提问记录' })).toBeVisible()
    assert.equal(state.patchCount, patchesBefore)
    assert.deepEqual(errors, [])
    await context.close()
  })

  // T5g: 409 single-delete refresh where page 2 returns 200 empty tail AND visibility check fails 503 -> hides old view immediately & recovers cleanly
  await runCase('T5g single-delete 409 empty tail with 503 visibility check hides old view and recovers cleanly', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 360, height: 780 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()

    state.failNextDelete409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '删除这条' }).tap()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toContainText('记录版本已变化')

    const p2Gate = createGate()
    state.gates.physicsPage2 = p2Gate
    const deletesBefore = state.deleteCount
    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()
    await page.waitForTimeout(120)
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    state.failNextPrefs503 = true
    p2Gate.release()

    await expect(delDialog).toContainText('刷新最新版本失败')
    await expect(delDialog).not.toContainText('已被删除')
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeDisabled()
    assert.equal(state.deleteCount, deletesBefore)
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(page.getByText('近四周物理，3道可核对的题中')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '定位原对话' })).toHaveCount(0)

    await delDialog.getByRole('button', { name: '取消' }).tap()
    await expect(delDialog).toBeHidden()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '重新加载' })).toBeVisible()
    await page.locator('.qp-panel').scrollIntoViewIfNeeded()
    await shot(page, 't5g-mobile-360-delete-503-hidden-retry')

    // Pilot recovers as enabled -> read-only retry restores fresh records without replaying delete
    state.preferences.pilot_available = true
    state.preferences.available_subjects = ['物理', '语文']
    await page.getByRole('button', { name: '重新加载' }).tap()
    await expect(page.getByText('近四周物理，3道可核对的题中')).toBeVisible()
    assert.equal(state.deleteCount, deletesBefore)
    assert.deepEqual(errors, [])
    await context.close()
  })

  // T5h: Ordinary pagination (加载更多记录) empty tail + prefs 503 -> immediately hides old summary/evidence/cursor & recovers on manual retry
  await runCase('T5h ordinary pagination empty tail with 503 visibility check hides old view and recovers on retry', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)

    const p2Gate = createGate()
    state.gates.physicsPage2 = p2Gate
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await page.waitForTimeout(100)
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    state.failNextPrefs503 = true
    p2Gate.release()

    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(page.getByText('近四周物理，3道可核对的题中')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '定位原对话' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: '加载更多记录' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: '重新加载' })).toBeVisible()
    await page.locator('.qp-panel').scrollIntoViewIfNeeded()
    await shot(page, 't5h-tablet-1024-pagination-503-hidden-retry')

    // Restore permissions and manually retry read -> restores view cleanly
    state.preferences.pilot_available = true
    state.preferences.available_subjects = ['物理', '语文']
    await page.getByRole('button', { name: '重新加载' }).tap()
    await expect(page.getByText('近四周物理，3道可核对的题中')).toBeVisible()
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)
    assert.deepEqual(errors, [])
    await context.close()
  })

  // T5i: Subject switch, dialog cancel, and account switch while tail prefs 503 is in flight
  await runCase('T5i subject switch, dialog cancel, and account switch during in-flight tail 503 remain isolated and safe', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)

    // Sub-check A: Physics pagination empty tail -> gate prefs 503 -> switch to Chinese -> release 503 -> Chinese must NOT be wiped!
    const p2Gate = createGate()
    const prefs503Gate = createGate()
    state.gates.physicsPage2 = p2Gate
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await page.waitForTimeout(80)
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    state.failNextPrefs503 = true
    state.gates.prefsGet = prefs503Gate
    p2Gate.release()
    await page.waitForTimeout(80)
    // Re-enable pilot for Chinese tab load while old Physics prefs503Gate is still paused
    state.preferences.pilot_available = true
    state.preferences.available_subjects = ['物理', '语文']
    await page.getByRole('tab', { name: '语文' }).tap()
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    prefs503Gate.release()
    await page.waitForTimeout(150)
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    await expect(page.getByRole('button', { name: '重新加载' })).toHaveCount(0)

    // Sub-check B: Switch back to Physics, correction 409 refresh -> gate tail prefs 503 -> cancel dialog -> release 503 -> old Physics view MUST still be hidden!
    await page.getByRole('tab', { name: '物理' }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')

    const p2GateB = createGate()
    const prefs503GateB = createGate()
    state.gates.physicsPage2 = p2GateB
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await page.waitForTimeout(120)
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    state.failNextPrefs503 = true
    state.gates.prefsGet = prefs503GateB
    p2GateB.release()
    await page.waitForTimeout(80)
    // User cancels dialog while tail prefs 503 is in flight
    await corrDialog.getByRole('button', { name: '取消' }).tap()
    prefs503GateB.release()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(page.getByText('近四周物理，3道可核对的题中')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '重新加载' })).toBeVisible()

    // Sub-check C: Account switch during in-flight retry prefs 503 leaves card completely cleared without stale error
    const prefs503GateC = createGate()
    state.failNextPrefs503 = true
    state.gates.prefsGet = prefs503GateC
    await page.getByRole('button', { name: '重新加载' }).tap()
    await page.waitForTimeout(50)
    await page.evaluate(() => {
      localStorage.removeItem('studyagent-access-token')
      localStorage.setItem('studyagent-auth-generation', String(Date.now()))
      window.dispatchEvent(new CustomEvent('studyagent:auth-boundary'))
    })
    prefs503GateC.release()
    await page.waitForTimeout(150)
    await expect(page.locator('.qp-panel')).toHaveCount(0)
    assert.deepEqual(errors, [])
    await context.close()
  })

  // T6a: Correction 409 refresh -> close dialog (Escape) while non-empty Page 2 is in flight -> must NOT merge item #11 or clear cursor; normal pagination still works
  await runCase('T6a correction 409 cancel via Escape before non-empty Page 2 resolves does not merge rows or alter cursor', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)

    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByText('提问动作归类不准确').tap()
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')

    const p2Gate = createGate()
    state.gates.physicsPage2 = p2Gate
    const patchesBefore = state.patchCount
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await page.waitForTimeout(120)
    // Close dialog via Escape while Page 2 is still in flight
    await page.keyboard.press('Escape')
    await expect(corrDialog).toBeHidden()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)
    await expect(page.getByRole('button', { name: '加载更多记录' })).toBeVisible()

    // Release normal non-empty Page 2 containing item #11 (id=511, revision=2)
    p2Gate.release()
    await page.waitForTimeout(200)
    // Must stay at 10 items, item #11 and its locate button must NOT be merged, cursor stays intact
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)
    await expect(page.getByText('第11条物理第二页记录')).toHaveCount(0)
    await expect(page.locator('#qp-locate-511')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '加载更多记录' })).toBeVisible()
    assert.equal(state.patchCount, patchesBefore)

    // Normal pagination still works afterwards
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)
    await expect(page.getByText('第11条物理第二页记录')).toBeVisible()
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).scrollIntoViewIfNeeded()
    await shot(page, 't6a-tablet-1024-cancel-nonempty-preserved')
    assert.deepEqual(errors, [])
    await context.close()
  })

  // T6b: Single-delete 409 refresh -> touch cancel while non-empty Page 2 is in flight -> reopen different target & same target -> old lookup cannot merge rows or hijack reopened dialog
  await runCase('T6b single-delete 409 touch cancel and reopen same/different target isolates stale lookup cleanly', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 360, height: 780 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)

    state.failNextDelete409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '删除这条' }).tap()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toContainText('记录版本已变化')

    const p2Gate = createGate()
    state.gates.physicsPage2 = p2Gate
    const deletesBefore = state.deleteCount
    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()
    await page.waitForTimeout(120)
    // Touch-close dialog while Page 2 is in flight
    await delDialog.getByRole('button', { name: '取消' }).tap()
    await expect(delDialog).toBeHidden()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)

    // Reopen delete dialog on a DIFFERENT item (#2) before releasing stale Page 2
    await page.locator('.qp-evidence-card').filter({ hasText: '物理普通记录2' }).getByRole('button', { name: '删除这条' }).tap()
    await expect(delDialog).toBeVisible()
    p2Gate.release()
    await page.waitForTimeout(200)
    // Stale lookup must NOT merge item #11, must NOT alter cursor, and must NOT overwrite reopened dialog
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)
    await expect(page.getByText('第11条物理第二页记录')).toHaveCount(0)
    await expect(page.locator('#qp-locate-511')).toHaveCount(0)
    await expect(delDialog).toBeVisible()
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeEnabled()
    await expect(delDialog).not.toContainText('已同步最新版本')
    assert.equal(state.deleteCount, deletesBefore)
    await delDialog.getByRole('button', { name: '取消' }).tap()
    await expect(delDialog).toBeHidden()

    // Reopen SAME target (#2) while its own old 409 refresh prefs check is still in flight -> old lookup must not hijack reopened dialog
    state.failNextPatch409 = true
    const card2 = page.locator('.qp-evidence-card').filter({ hasText: '物理普通记录2' })
    await card2.getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')

    const sameTargetPrefsGate = createGate()
    state.gates.prefsGet = sameTargetPrefsGate
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await page.waitForTimeout(60)
    await corrDialog.getByRole('button', { name: '取消' }).tap()
    await expect(corrDialog).toBeHidden()
    // Reopen SAME item (#2) immediately and pick wrong_action
    await card2.getByRole('button', { name: '纠正这条记录' }).tap()
    await corrDialog.getByText('提问动作归类不准确').tap()
    // Release old lookup's prefs gate -> because dialogEpoch changed, old lookup must abort without touching reopened dialog
    sameTargetPrefsGate.release()
    await page.waitForTimeout(200)
    await expect(corrDialog.locator('input[value="wrong_action"]')).toBeChecked()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeEnabled()
    await shot(page, 't6b-mobile-360-reopen-isolated')
    assert.deepEqual(errors, [])
    await context.close()
  })

  // T6c: Contrast — cancel dialog while Page 2 is in flight, then Page 2 returns 200 EMPTY TAIL + prefs 503 -> STILL protectively wipes Page-1 view!
  await runCase('T6c cancel while Page 2 is in flight still wipes Page-1 view when Page 2 resolves to empty tail + 503', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 360, height: 780 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()

    state.failNextDelete409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '删除这条' }).tap()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toContainText('记录版本已变化')

    const p2Gate = createGate()
    state.gates.physicsPage2 = p2Gate
    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()
    await page.waitForTimeout(120)
    // Close dialog via Escape while Page 2 is STILL in flight
    await page.keyboard.press('Escape')
    await expect(delDialog).toBeHidden()
    // Pilot disables + tail prefs returns 503 -> Page 2 resolves as 200 empty tail
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    state.failNextPrefs503 = true
    p2Gate.release()

    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(page.getByText('近四周物理，3道可核对的题中')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '定位原对话' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: '重新加载' })).toBeVisible()
    // Manual read-only recovery confirms pilot disabled
    await page.getByRole('button', { name: '重新加载' }).tap()
    await expect(page.locator('.qp-panel')).toContainText('○ 试点已暂停')
    assert.deepEqual(errors, [])
    await context.close()
  })

  // X4a: Cancel correction A (#11) while Page 2 is in flight -> open correction B (#2) -> A's empty tail hits prefs 503 -> B MUST immediately become non-writable with stripped ETag, preserve choice, and recover via manual read-only refresh
  await runCase('X4a A correction empty-tail 503 invalidates newly opened correction dialog B ETag and recovers on manual retry', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)

    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')

    const p2Gate = createGate()
    state.gates.physicsPage2 = p2Gate
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await page.waitForTimeout(120)
    // Cancel A and open correction dialog B on Page-1 item #2 with choice wrong_action
    await corrDialog.getByRole('button', { name: '取消' }).tap()
    await expect(corrDialog).toBeHidden()
    await page.locator('.qp-evidence-card').filter({ hasText: '物理普通记录2' }).getByRole('button', { name: '纠正这条记录' }).tap()
    await corrDialog.getByText('提问动作归类不准确').tap()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeEnabled()

    // Release A's empty tail + prefs 503 while B is open!
    const patchesBefore = state.patchCount
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    state.failNextPrefs503 = true
    p2Gate.release()

    // Background view cleared AND dialog B's submit MUST be disabled with stripped ETag, preserving choice!
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(corrDialog).toContainText('刷新最新版本失败')
    await expect(corrDialog.locator('input[value="wrong_action"]')).toBeChecked()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()
    await expect(corrDialog.getByRole('button', { name: '刷新最新版本' })).toBeVisible()
    assert.equal(state.patchCount, patchesBefore)
    await shot(page, 'x4a-tablet-1024-cross-dialog-503-invalidated')

    // Permissions recover (bump item #2 revision to 3 so stale ETag "1" would 409) -> manual read-only refresh rebinds B -> manual submit succeeds
    state.preferences.pilot_available = true
    state.preferences.available_subjects = ['物理', '语文']
    const item2 = state.evidenceBySubject['物理'].find((i) => i.id === 502)
    item2.revision = 3
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeEnabled()
    await expect(corrDialog.locator('input[value="wrong_action"]')).toBeChecked()
    assert.equal(state.patchCount, patchesBefore, 'manual refresh must not auto-replay writes')
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toBeHidden()
    assert.equal(state.patchCount, patchesBefore + 1)
    assert.equal(item2.correction_code, 'wrong_action')
    assert.deepEqual(errors, [])
    await context.close()
  })

  // X4b: Cross-operation A (single-delete 409) cancel -> open B (single-delete AND correction) -> A's empty tail confirms pilot_available=false OR 503 -> B disabled; delete-all legal path stays usable!
  await runCase('X4b single-delete and cross-operation empty-tail disable/503 invalidates open dialog B while keeping delete-all usable', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 360, height: 780 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()

    // Part 1: A = single-delete 409 -> cancel -> open B = single-delete #2 -> A empty tail + 503
    state.failNextDelete409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '删除这条' }).tap()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toContainText('记录版本已变化')

    const p2Gate1 = createGate()
    state.gates.physicsPage2 = p2Gate1
    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()
    await page.waitForTimeout(120)
    await delDialog.getByRole('button', { name: '取消' }).tap()
    await expect(delDialog).toBeHidden()

    await page.locator('.qp-evidence-card').filter({ hasText: '物理普通记录2' }).getByRole('button', { name: '删除这条' }).tap()
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeEnabled()
    const deletesBefore = state.deleteCount
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    state.failNextPrefs503 = true
    p2Gate1.release()

    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(delDialog).toContainText('刷新最新版本失败')
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeDisabled()
    assert.equal(state.deleteCount, deletesBefore)
    await shot(page, 'x4b-mobile-360-delete-cross-503-invalidated')

    // Now prefs confirms pilot_available=false -> manual refresh in B reports pilot paused (not deleted), closing B exposes legal opt-out & delete-all
    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()
    await expect(delDialog).toContainText('试点已暂停')
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeDisabled()
    await delDialog.getByRole('button', { name: '取消' }).tap()
    await expect(page.locator('.qp-panel')).toContainText('○ 试点已暂停')
    await expect(page.getByRole('button', { name: '关闭我的记录' })).toBeVisible()
    await expect(page.getByRole('button', { name: '删除我的提问记录' })).toBeVisible()
    // Legal delete-all entry under global pilot disable must remain fully executable
    await page.getByRole('button', { name: '删除我的提问记录' }).tap()
    const delAllDialog = page.getByRole('dialog', { name: '删除我的全部提问记录' })
    await delAllDialog.getByText('我确认删除全部提问记录').tap()
    await delAllDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delAllDialog).toBeHidden()
    assert.equal(state.deleteCount, deletesBefore + 1)

    // Restore fixture records for Part 2
    state.evidenceBySubject['物理'] = make11PhysicsItems()
    state.evidenceBySubject['语文'] = makeChineseItems()

    // Part 2: Cross-operation A = correction 409 -> cancel -> open B = single-delete #2 -> A empty tail confirms pilot_available=false
    state.preferences.pilot_available = true
    state.preferences.available_subjects = ['物理', '语文']
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')

    const p2Gate2 = createGate()
    state.gates.physicsPage2 = p2Gate2
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await page.waitForTimeout(120)
    await corrDialog.getByRole('button', { name: '取消' }).tap()
    await expect(corrDialog).toBeHidden()

    await page.locator('.qp-evidence-card').filter({ hasText: '物理普通记录2' }).getByRole('button', { name: '删除这条' }).tap()
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeEnabled()
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    p2Gate2.release()

    await expect(delDialog).toContainText('试点已暂停')
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeDisabled()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    assert.deepEqual(errors, [])
    await context.close()
  })

  // X5a & X5b: Cancel correction / single-delete 409 refresh BEFORE Page 1 resolves -> late non-empty Page 1 MUST NOT reset loaded 11-item range or cursor!
  await runCase('X5a+X5b cancel correction and single-delete 409 refresh before Page 1 resolves keeps 11-item range and null cursor intact', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)
    await expect(page.getByRole('button', { name: '加载更多记录' })).toHaveCount(0)

    // X5a: Correction 409 -> refresh -> gate Page 1 -> Escape before Page 1 resolves -> release normal Page 1
    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')

    const p1GateA = createGate()
    state.gates.physicsPage1 = p1GateA
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await page.waitForTimeout(100)
    await page.keyboard.press('Escape')
    await expect(corrDialog).toBeHidden()
    // Release normal Page 1 (10 items + cursor-page-2) AFTER dialog closed
    p1GateA.release()
    await page.waitForTimeout(200)
    // Loaded 11-item range and null cursor MUST remain intact (NOT truncated back to 10!)
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)
    await expect(page.getByText('第11条物理第二页记录')).toBeVisible()
    await expect(page.getByRole('button', { name: '加载更多记录' })).toHaveCount(0)

    // X5b: Single-delete 409 -> refresh -> gate Page 1 -> touch 取消 before Page 1 resolves -> release normal Page 1
    state.failNextDelete409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '删除这条' }).tap()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toContainText('记录版本已变化')

    const p1GateB = createGate()
    state.gates.physicsPage1 = p1GateB
    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()
    await page.waitForTimeout(100)
    await delDialog.getByRole('button', { name: '取消' }).tap()
    await expect(delDialog).toBeHidden()
    p1GateB.release()
    await page.waitForTimeout(200)
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)
    await expect(page.getByText('第11条物理第二页记录')).toBeVisible()
    await expect(page.getByRole('button', { name: '加载更多记录' })).toHaveCount(0)

    // X5c: Cancel correction A on #11 during Page 1 -> immediately reopen SAME #11 as single-delete B -> late Page 1 must not reset 11 items or hijack B
    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '纠正这条记录' }).tap()
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')
    const p1GateC = createGate()
    state.gates.physicsPage1 = p1GateC
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await page.waitForTimeout(100)
    await page.keyboard.press('Escape')
    await expect(corrDialog).toBeHidden()
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '删除这条' }).tap()
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeEnabled()
    p1GateC.release()
    await page.waitForTimeout(200)
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)
    await expect(delDialog).toBeVisible()
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeEnabled()
    await delDialog.getByRole('button', { name: '取消' }).tap()

    // X5d: Cancel single-delete A on #11 during Page 1 -> reopen SAME #11 as correction B (wrong_context) -> Page 1 resolves to empty + prefs 503 -> background wiped AND B immediately invalidated while keeping choice
    state.failNextDelete409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '删除这条' }).tap()
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toContainText('记录版本已变化')
    const p1GateD = createGate()
    state.gates.physicsPage1 = p1GateD
    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()
    await page.waitForTimeout(100)
    await delDialog.getByRole('button', { name: '取消' }).tap()
    await expect(delDialog).toBeHidden()
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '纠正这条记录' }).tap()
    await corrDialog.getByText('题目或上下文归属有误').tap()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeEnabled()
    const patchesBeforeX5d = state.patchCount
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    state.failNextPrefs503 = true
    p1GateD.release()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(corrDialog).toContainText('刷新最新版本失败')
    await expect(corrDialog.locator('input[value="wrong_context"]')).toBeChecked()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()
    assert.equal(state.patchCount, patchesBeforeX5d)
    // Recover permissions -> manual retry in B rebinds #11 across Page 2 -> cancel B -> normal pagination works on fresh Page-1 load
    state.preferences.pilot_available = true
    state.preferences.available_subjects = ['物理', '语文']
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeEnabled()
    await expect(corrDialog.locator('input[value="wrong_context"]')).toBeChecked()
    await corrDialog.getByRole('button', { name: '取消' }).tap()
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)

    // X4c: Switch to Chinese & open Chinese correction dialog B while Physics A empty-tail 503 is in flight -> Chinese view and dialog B stay untouched
    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '纠正这条记录' }).tap()
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')
    const p2GateCh = createGate()
    const prefs503Ch = createGate()
    state.gates.physicsPage2 = p2GateCh
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await page.waitForTimeout(120)
    await corrDialog.getByRole('button', { name: '取消' }).tap()
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    state.failNextPrefs503 = true
    state.gates.prefsGet = prefs503Ch
    p2GateCh.release()
    await page.waitForTimeout(80)
    state.preferences.pilot_available = true
    state.preferences.available_subjects = ['物理', '语文']
    await page.getByRole('tab', { name: '语文' }).tap()
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    await page.locator('.qp-evidence-card').filter({ hasText: '语文独立记录601' }).getByRole('button', { name: '纠正这条记录' }).tap()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeEnabled()
    prefs503Ch.release()
    await page.waitForTimeout(180)
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeEnabled()
    await expect(corrDialog).not.toContainText('刷新最新版本失败')
    assert.deepEqual(errors, [])
    await context.close()
  })

  // X6a: Physics 403 -> suspended syncDisabledStateAfterRead prefs check -> switch to Chinese (late 503 AND late stale 200 disabled) + switch away-and-back to Physics -> never wipes current view or misreports paused
  await runCase('X6a stale syncDisabledStateAfterRead prefs 503 and 200 after subject switch or away-and-back never wipe active view', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)

    // Part 1: Exact review.md repro — Physics loadMoreEvidence gets 403 -> suspend prefs recheck -> switch to Chinese -> old recheck returns 503
    const prefs503Gate = createGate()
    state.failNextPhysicsPage2Status = 403
    state.gates.prefsGet = prefs503Gate
    const patchesBefore = state.patchCount
    const deletesBefore = state.deleteCount
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await page.waitForTimeout(100)
    await page.getByRole('tab', { name: '语文' }).tap()
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    prefs503Gate.release({ status: 503, data: { detail: '偏好服务暂时不可用' } })
    await page.waitForTimeout(200)
    await expect(page.locator('.qp-panel')).toContainText('● 记录已开启')
    await expect(page.locator('.qp-panel')).not.toContainText('○ 试点已暂停')
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    await shot(page, 'x6a-tablet-1024-403-switch-chinese-preserved')

    // Part 2: Switch back to Physics -> Physics loadMoreEvidence gets 403 -> suspend prefs recheck -> switch to Chinese -> old recheck returns late 200 pilot_available=false
    await page.getByRole('tab', { name: '物理' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)
    const prefsStale200Gate = createGate()
    state.failNextPhysicsPage2Status = 403
    state.gates.prefsGet = prefsStale200Gate
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await page.waitForTimeout(100)
    await page.getByRole('tab', { name: '语文' }).tap()
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    prefsStale200Gate.release({
      status: 200,
      data: { ...state.preferences, pilot_available: false, available_subjects: [] },
      headers: { ETag: `"${state.preferences.revision}"` },
    })
    await page.waitForTimeout(200)
    await expect(page.locator('.qp-panel')).toContainText('● 记录已开启')
    await expect(page.getByText('语文独立记录601')).toBeVisible()

    // Part 3: Same-subject away-and-back — Physics fetchSubjectRange gets 403 -> suspend prefs recheck -> switch to Chinese -> switch BACK to Physics (loads cleanly) -> old recheck returns 503
    const prefsAwayBackGate = createGate()
    state.failNextPhysicsPage1Status = 403
    state.gates.prefsGet = prefsAwayBackGate
    await page.getByRole('tab', { name: '物理' }).tap()
    await page.waitForTimeout(100)
    await page.getByRole('tab', { name: '语文' }).tap()
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    await page.getByRole('tab', { name: '物理' }).tap()
    await expect(page.getByText('物理第1条待撤回记录')).toBeVisible()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)
    prefsAwayBackGate.release({ status: 503, data: { detail: '偏好服务暂时不可用' } })
    await page.waitForTimeout(200)
    await expect(page.locator('.qp-panel')).toContainText('● 记录已开启')
    await expect(page.getByText('物理第1条待撤回记录')).toBeVisible()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)
    assert.equal(state.patchCount, patchesBefore)
    assert.equal(state.deleteCount, deletesBefore)
    assert.deepEqual(errors, [])
    await context.close()
  })

  // X6b: Conflict lookup 403 isolated on subject switch; true current-view 403+503 still fail-closed & invalidates open item dialog ETag while keeping opt-out/delete-all usable; account switch isolated
  await runCase('X6b conflict-lookup 403 switch isolation, current-view 403 fail-closed with legal delete-all, and auth-boundary contrast', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 360, height: 780 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)

    // Part 1: Conflict lookup (findLatestEvidenceItemById Page 2) gets 403 -> suspend prefs recheck -> cancel & switch to Chinese -> late 503 must not touch Chinese
    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')
    const p2LookupGate = createGate()
    const lookupPrefs503Gate = createGate()
    state.gates.physicsPage2 = p2LookupGate
    state.failNextPhysicsPage2Status = 403
    const patchesAfter409 = state.patchCount
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await page.waitForTimeout(120)
    state.gates.prefsGet = lookupPrefs503Gate
    p2LookupGate.release()
    await page.waitForTimeout(100)
    await corrDialog.getByRole('button', { name: '取消' }).tap()
    await page.getByRole('tab', { name: '语文' }).tap()
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    lookupPrefs503Gate.release({ status: 503, data: { detail: '偏好服务暂时不可用' } })
    await page.waitForTimeout(200)
    await expect(page.locator('.qp-panel')).toContainText('● 记录已开启')
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    assert.equal(state.patchCount, patchesAfter409)

    // Part 2: Current view TRUE loss of permission — stay on Physics with open single-item correction dialog while Page 2 returns 403 -> prefs recheck returns 503 -> protective clear + old ETag invalidated + legal opt-out/delete-all still usable!
    await page.getByRole('tab', { name: '物理' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)
    const p2Gate = createGate()
    const currentPrefs503Gate = createGate()
    state.gates.physicsPage2 = p2Gate
    state.failNextPhysicsPage2Status = 403
    state.gates.prefsGet = currentPrefs503Gate
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await page.waitForTimeout(80)
    // Open single-item correction dialog on item #2 while Page 2 is in flight
    await page.locator('.qp-evidence-card').filter({ hasText: '物理普通记录2' }).getByRole('button', { name: '纠正这条记录' }).tap()
    await corrDialog.getByText('提问动作归类不准确').tap()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeEnabled()
    const deletesBefore = state.deleteCount
    p2Gate.release()
    await page.waitForTimeout(100)
    currentPrefs503Gate.release({ status: 503, data: { detail: '偏好服务暂时不可用' } })
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(page.locator('.qp-panel')).toContainText('● 记录已开启')
    await expect(page.locator('.qp-panel')).not.toContainText('○ 试点已暂停')
    await expect(corrDialog).toContainText('暂时无法确认当前权限')
    await expect(corrDialog.locator('input[value="wrong_action"]')).toBeChecked()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()
    assert.equal(state.patchCount, patchesAfter409, 'no write replay on 403/503 fail-closed')
    await shot(page, 'x6b-mobile-360-403-current-view-fail-closed')
    await corrDialog.getByRole('button', { name: '取消' }).tap()
    await expect(page.getByRole('button', { name: '重新加载' })).toBeVisible()
    // Confirmed pilot disable on subsequent manual read switches header to paused and keeps legal opt-out/delete-all executable
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    await page.getByRole('button', { name: '重新加载' }).tap()
    await expect(page.locator('.qp-panel')).toContainText('○ 试点已暂停')
    await expect(page.getByRole('button', { name: '关闭我的记录' })).toBeVisible()
    await expect(page.getByRole('button', { name: '删除我的提问记录' })).toBeVisible()
    // Legal delete-all remains executable under confirmed global paused view
    await page.getByRole('button', { name: '删除我的提问记录' }).tap()
    const delAllDialog = page.getByRole('dialog', { name: '删除我的全部提问记录' })
    await delAllDialog.getByText('我确认删除全部提问记录').tap()
    await delAllDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delAllDialog).toBeHidden()
    assert.equal(state.deleteCount, deletesBefore + 1)

    // Part 3: Auth-boundary / account-switch contrast during suspended syncDisabledStateAfterRead prefs recheck
    state.preferences.pilot_available = true
    state.preferences.available_subjects = ['物理', '语文']
    state.evidenceBySubject['物理'] = make11PhysicsItems()
    state.evidenceBySubject['语文'] = makeChineseItems()
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)
    const authPrefsGate = createGate()
    state.failNextPhysicsPage2Status = 403
    state.gates.prefsGet = authPrefsGate
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await page.waitForTimeout(100)
    await page.evaluate(() => {
      localStorage.removeItem('studyagent-access-token')
      localStorage.setItem('studyagent-auth-generation', String(Date.now()))
      window.dispatchEvent(new CustomEvent('studyagent:auth-boundary'))
    })
    authPrefsGate.release({
      status: 200,
      data: { ...state.preferences, pilot_available: true, record_enabled: true },
      headers: { ETag: `"${state.preferences.revision}"` },
    })
    await page.waitForTimeout(200)
    await expect(page.locator('.qp-panel')).toHaveCount(0)
    assert.equal(state.patchCount, patchesAfter409)
    assert.deepEqual(errors, [])
    await context.close()
  })

  // G4a: Correction 409 lookup hits 403 while prefs 200 still has pilot_available=true & record_enabled=true -> must show temporary-unreadable copy (NOT personal paused / pilot paused / deleted), fail closed with disabled submit, recover on manual refresh; contrast with confirmed personal pause & subject revocation
  await runCase('G4a correction 403 with readable prefs 200 shows temporary unreadable (not personal paused), recovers manually, and contrasts confirmed pause/revocation', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)

    // Part 1: Exact G4 repro — correction 409 -> lookup Page 2 returns 403 -> prefs returns 200 with pilot_available=true & record_enabled=true
    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByText('提问动作归类不准确').tap()
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')

    const patchesAfter409 = state.patchCount
    state.failNextPhysicsPage2Status = 403
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()

    // Protective clear + submit disabled + exact temporary-unreadable wording (NEVER falsely claims personal pause, global pause, or deleted)
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(corrDialog).toContainText('暂时无法读取这条记录，请刷新后再试。')
    await expect(corrDialog).not.toContainText('你已暂停保存提问记录')
    await expect(corrDialog).not.toContainText('试点已暂停')
    await expect(corrDialog).not.toContainText('已被删除')
    await expect(corrDialog.locator('input[value="wrong_action"]')).toBeChecked()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()
    assert.equal(state.patchCount, patchesAfter409, 'no automatic write replay on G4 temporary unreadable')
    await shot(page, 'g4a-tablet-1024-correction-403-readable-prefs')

    // Manual read-only refresh recovers #11 with fresh ETag -> explicit submit succeeds
    const item11 = state.evidenceBySubject['物理'].find((i) => i.id === 511)
    item11.revision = 4
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeEnabled()
    await expect(corrDialog.locator('input[value="wrong_action"]')).toBeChecked()
    assert.equal(state.patchCount, patchesAfter409, 'manual refresh must stay read-only')
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toBeHidden()
    assert.equal(state.patchCount, patchesAfter409 + 1)
    assert.equal(item11.correction_code, 'wrong_action')

    // Part 2: Contrast — confirmed subject removal (pilot_available=true, record_enabled=true, available_subjects=['语文']) must report pilot_disabled (NOT personal paused)
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)
    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '修改更正原因' }).tap()
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')
    const p2RevokeGate = createGate()
    state.gates.physicsPage2 = p2RevokeGate
    state.failNextPhysicsPage2Status = 403
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await page.waitForTimeout(120)
    state.preferences.available_subjects = ['语文']
    p2RevokeGate.release()
    await expect(corrDialog).toContainText('试点已暂停或你暂无该学科读取权限')
    await expect(corrDialog).not.toContainText('你已暂停保存提问记录')
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()

    // Part 3: Contrast — confirmed personal pause (pilot_available=true, available_subjects=['物理','语文'], record_enabled=false) DOES show personal paused copy
    state.preferences.available_subjects = ['物理', '语文']
    state.preferences.record_enabled = false
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await expect(corrDialog).toContainText('你已暂停保存提问记录')
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()
    await corrDialog.getByRole('button', { name: '取消' }).tap()
    await expect(page.getByRole('button', { name: '删除我的提问记录' })).toBeVisible()
    assert.deepEqual(errors, [])
    await context.close()
  })

  // G4b: Single-delete 409 lookup hits Page-2 403 and Page-1 403 with readable prefs 200 -> temporary-unreadable copy, manual recovery, plus cross-subject & auth-boundary non-backfill contrast
  await runCase('G4b single-delete Page-2 and Page-1 403 with readable prefs 200 shows temporary unreadable, recovers manually, and stays isolated across subject/auth switch', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 360, height: 780 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)

    // Part 1: Single-delete 409 -> lookup Page 2 returns 403 -> prefs 200 still readable
    state.failNextDelete409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '删除这条' }).tap()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toContainText('记录版本已变化')

    const deletesAfter409 = state.deleteCount
    state.failNextPhysicsPage2Status = 403
    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()

    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(delDialog).toContainText('暂时无法读取这条记录，请刷新后再试。')
    await expect(delDialog).not.toContainText('你已暂停保存提问记录')
    await expect(delDialog).not.toContainText('试点已暂停')
    await expect(delDialog).not.toContainText('已被删除')
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeDisabled()
    assert.equal(state.deleteCount, deletesAfter409)
    await shot(page, 'g4b-mobile-360-delete-403-readable-prefs')

    // Part 2: Page-1 403 with readable prefs 200 also reports temporary-unreadable (NOT personal paused)
    state.failNextPhysicsPage1Status = 403
    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()
    await expect(delDialog).toContainText('暂时无法读取这条记录，请刷新后再试。')
    await expect(delDialog).not.toContainText('你已暂停保存提问记录')
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeDisabled()
    assert.equal(state.deleteCount, deletesAfter409)

    // Manual recovery succeeds and explicit delete commits
    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeEnabled()
    assert.equal(state.deleteCount, deletesAfter409, 'manual refresh must not auto-replay delete')
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toBeHidden()
    assert.equal(state.deleteCount, deletesAfter409 + 1)

    // Part 3: Cross-subject & auth-boundary contrast — late readable-prefs 200 after Physics 403 must never backfill temporary-unreadable error onto Chinese or cleared auth state
    state.evidenceBySubject['物理'] = make11PhysicsItems()
    await page.getByRole('tab', { name: '语文' }).tap()
    await page.getByRole('tab', { name: '物理' }).tap()
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    const p2SwitchGate = createGate()
    const readablePrefsLateGate = createGate()
    state.gates.physicsPage2 = p2SwitchGate
    state.failNextPhysicsPage2Status = 403
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await page.waitForTimeout(80)
    state.gates.prefsGet = readablePrefsLateGate
    p2SwitchGate.release()
    await page.waitForTimeout(80)
    await page.getByRole('tab', { name: '语文' }).tap()
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    readablePrefsLateGate.release({
      status: 200,
      data: { ...state.preferences, pilot_available: true, record_enabled: true },
      headers: { ETag: `"${state.preferences.revision}"` },
    })
    await page.waitForTimeout(200)
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    await expect(page.locator('.qp-panel')).not.toContainText('暂时无法读取')

    // Auth-boundary contrast — logout/account switch while readable-prefs 200 after 403 is in flight must never restore panel or error
    await page.getByRole('tab', { name: '物理' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)
    const p2AuthGate = createGate()
    const authReadablePrefsGate = createGate()
    state.gates.physicsPage2 = p2AuthGate
    state.failNextPhysicsPage2Status = 403
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await page.waitForTimeout(80)
    state.gates.prefsGet = authReadablePrefsGate
    p2AuthGate.release()
    await page.waitForTimeout(80)
    await page.evaluate(() => {
      localStorage.removeItem('studyagent-access-token')
      localStorage.setItem('studyagent-auth-generation', String(Date.now()))
      window.dispatchEvent(new CustomEvent('studyagent:auth-boundary'))
    })
    authReadablePrefsGate.release({
      status: 200,
      data: { ...state.preferences, pilot_available: true, record_enabled: true },
      headers: { ETag: `"${state.preferences.revision}"` },
    })
    await page.waitForTimeout(200)
    await expect(page.locator('.qp-panel')).toHaveCount(0)
    assert.deepEqual(errors, [])
    await context.close()
  })

  // M4a: Exact M4 repro — #11 correction 409 -> refresh -> Page-2 403 -> prefs 503 -> must NOT flip header to "试点已暂停" or claim pilot_disabled; keeps protective clear, disabled old ETag, preserved choice, manual read-only recovery; contrasts with confirmed pilot disable
  await runCase('M4a correction 409 Page-2 403 then prefs 503 keeps header honest (not pilot paused), clears view, recovers manually, and contrasts true disable', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)

    // Part 1: Exact M4 repro — #11 correction 409 -> refresh -> Page-2 403 -> prefs GET 503
    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByText('提问动作归类不准确').tap()
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')

    const p2Gate = createGate()
    const prefs503Gate = createGate()
    state.gates.physicsPage2 = p2Gate
    state.failNextPhysicsPage2Status = 403
    const patchesAfter409 = state.patchCount
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await page.waitForTimeout(120)
    state.gates.prefsGet = prefs503Gate
    p2Gate.release()
    await page.waitForTimeout(80)
    prefs503Gate.release({ status: 503, data: { detail: '偏好服务暂时不可用' } })

    // Header MUST stay honest ("● 记录已开启", NOT "○ 试点已暂停"); dialog shows prefs verification failure (NOT pilot paused / personal paused / deleted)
    await expect(page.locator('.qp-panel')).toContainText('● 记录已开启')
    await expect(page.locator('.qp-panel')).not.toContainText('○ 试点已暂停')
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(page.getByText('近四周物理，3道可核对的题中')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '定位原对话' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: '加载更多记录' })).toHaveCount(0)
    await expect(corrDialog).toContainText('暂时无法确认当前权限')
    await expect(corrDialog).not.toContainText('试点已暂停')
    await expect(corrDialog).not.toContainText('你已暂停保存提问记录')
    await expect(corrDialog.locator('input[value="wrong_action"]')).toBeChecked()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()
    assert.equal(state.patchCount, patchesAfter409, 'no automatic write replay on 403+503')
    await shot(page, 'm4a-tablet-1024-correction-403-prefs-503-honest-header')

    // Manual read-only refresh recovers #11 with bumped ETag -> explicit submit sends single write
    const item11 = state.evidenceBySubject['物理'].find((i) => i.id === 511)
    item11.revision = 5
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeEnabled()
    await expect(corrDialog.locator('input[value="wrong_action"]')).toBeChecked()
    assert.equal(state.patchCount, patchesAfter409, 'manual refresh must stay read-only')
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toBeHidden()
    assert.equal(state.patchCount, patchesAfter409 + 1)
    assert.equal(item11.correction_code, 'wrong_action')

    // Part 2: Contrast — confirmed global pilot pause (Page-2 403 -> prefs 200 pilot_available=false) DOES switch header to "○ 试点已暂停" and keeps opt-out/delete-all usable
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)
    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '修改更正原因' }).tap()
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')
    const p2DisableGate = createGate()
    state.gates.physicsPage2 = p2DisableGate
    state.failNextPhysicsPage2Status = 403
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await page.waitForTimeout(120)
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    p2DisableGate.release()
    await expect(corrDialog).toContainText('试点已暂停')
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()
    await corrDialog.getByRole('button', { name: '取消' }).tap()
    await expect(page.locator('.qp-panel')).toContainText('○ 试点已暂停')
    await expect(page.getByRole('button', { name: '关闭我的记录' })).toBeVisible()
    await expect(page.getByRole('button', { name: '删除我的提问记录' })).toBeVisible()
    assert.deepEqual(errors, [])
    await context.close()
  })

  // M4b: Mobile 360x780 — single-delete Page-2 403 + prefs 503 AND Page-1 403 + prefs 503 keep header honest, clear stale view, disable old ETag, recover manually, and confirm prefs 403 revocation
  await runCase('M4b single-delete Page-2 and Page-1 403 then prefs 503 keeps header honest on mobile, recovers manually, and confirms prefs 403 revocation', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 360, height: 780 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)

    // Part 1: Single-delete 409 -> Page-2 403 -> prefs 503
    state.failNextDelete409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '删除这条' }).tap()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toContainText('记录版本已变化')

    const p2Gate = createGate()
    const prefs503Gate = createGate()
    state.gates.physicsPage2 = p2Gate
    state.failNextPhysicsPage2Status = 403
    const deletesAfter409 = state.deleteCount
    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()
    await page.waitForTimeout(120)
    state.gates.prefsGet = prefs503Gate
    p2Gate.release()
    await page.waitForTimeout(80)
    prefs503Gate.release({ status: 503, data: { detail: '偏好服务暂时不可用' } })

    await expect(page.locator('.qp-panel')).toContainText('● 记录已开启')
    await expect(page.locator('.qp-panel')).not.toContainText('○ 试点已暂停')
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(delDialog).toContainText('暂时无法确认当前权限')
    await expect(delDialog).not.toContainText('试点已暂停')
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeDisabled()
    assert.equal(state.deleteCount, deletesAfter409)
    await shot(page, 'm4b-mobile-360-delete-403-prefs-503-honest-header')

    // Part 2: Page-1 403 -> prefs 503 also keeps header honest and shows prefs verification failure
    const p1Gate = createGate()
    const p1Prefs503Gate = createGate()
    state.gates.physicsPage1 = p1Gate
    state.failNextPhysicsPage1Status = 403
    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()
    await page.waitForTimeout(100)
    state.gates.prefsGet = p1Prefs503Gate
    p1Gate.release()
    await page.waitForTimeout(80)
    p1Prefs503Gate.release({ status: 503, data: { detail: '偏好服务暂时不可用' } })
    await expect(page.locator('.qp-panel')).toContainText('● 记录已开启')
    await expect(page.locator('.qp-panel')).not.toContainText('○ 试点已暂停')
    await expect(delDialog).toContainText('暂时无法确认当前权限')
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeDisabled()

    // Manual recovery succeeds and explicit delete commits
    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeEnabled()
    assert.equal(state.deleteCount, deletesAfter409)
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toBeHidden()
    assert.equal(state.deleteCount, deletesAfter409 + 1)
    assert.deepEqual(errors, [])
    await context.close()
  })

  // T5d: Ordinary pagination (加载更多记录) hits 200 empty tail after pilot disable -> wipes existing Page-1 evidence & switches to paused view!
  await runCase('T5d ordinary pagination 200 empty tail after pilot disable wipes existing page-1 evidence', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)

    const p2Gate = createGate()
    state.gates.physicsPage2 = p2Gate
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await page.waitForTimeout(100)
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    p2Gate.release()

    await expect(page.locator('.qp-panel')).toContainText('○ 试点已暂停')
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(page.getByText('近四周物理，3道可核对的题中')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '删除我的提问记录' })).toBeVisible()
    assert.deepEqual(errors, [])
    await context.close()
  })

  // T5e: Post-mutation bounded reload hits 200 empty tail on page 2 after pilot disable -> does NOT commit stale page-1 evidence/summary!
  await runCase('T5e post-mutation bounded reload 200 empty tail after pilot disable wipes sensitive view cleanly', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)

    const p2Gate = createGate()
    state.gates.physicsPage2 = p2Gate
    await page.locator('.qp-evidence-card').filter({ hasText: '物理第1条待撤回记录' }).getByRole('button', { name: '撤销更正' }).tap()
    await page.waitForTimeout(120)
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    p2Gate.release()

    await expect(page.locator('.qp-panel')).toContainText('○ 试点已暂停')
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(page.getByText('近四周物理，3道可核对的题中')).toHaveCount(0)
    assert.deepEqual(errors, [])
    await context.close()
  })

  // T4d: Switch Physics -> Chinese -> back to Physics while Physics undo PATCH is in flight (fresh post-write state wins)
  //      + switch account / logout mid-flight leaves zero stale toast/mutation for Student B
  await runCase('T4d switch away-and-back during in-flight undo reads fresh post-write state and account switch isolates writes', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    const card1 = page.locator('.qp-evidence-card').filter({ hasText: '物理第1条待撤回记录' })
    await expect(card1).toContainText('已更正：来源判断不准确')

    const undoGate = createGate()
    state.gates.patch = undoGate
    await card1.getByRole('button', { name: '撤销更正' }).tap()
    await page.getByRole('tab', { name: '语文' }).tap()
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    // Switch back to Physics BEFORE undoGate releases (initial Physics load still sees pre-undo data)
    await page.getByRole('tab', { name: '物理' }).tap()
    await expect(card1).toContainText('已更正：来源判断不准确')
    // Release undoGate -> post-write reload runs on Physics and replaces stale pre-undo card with fresh state
    undoGate.release()
    await expect(card1).toContainText('● 可核对')
    await expect(card1).not.toContainText('已更正')

    // Now start a delayed correction on Physics, then logout (auth boundary change) before it resolves
    const corrGate = createGate()
    state.gates.patch = corrGate
    await card1.getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await page.waitForTimeout(50)
    // Trigger auth boundary reset (logout/account switch)
    await page.evaluate(() => {
      localStorage.removeItem('studyagent-access-token')
      localStorage.setItem('studyagent-auth-generation', String(Date.now()))
      window.dispatchEvent(new CustomEvent('studyagent:auth-boundary'))
    })
    corrGate.release()
    await page.waitForTimeout(150)
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    assert.deepEqual(errors, [])
    await context.close()
  })

  // T4e: Delayed Physics subject-delete resolving after switching to Chinese must NOT clear Chinese
  await runCase('T4e delayed Physics subject-delete after switching to Chinese preserves Chinese and reloads empty Physics on return', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.getByText('物理第1条待撤回记录')).toBeVisible()

    const delSubGate = createGate()
    state.gates.deleteSubject = delSubGate
    await page.getByRole('button', { name: '删除「物理」记录' }).tap()
    const delDialog = page.getByRole('dialog', { name: '删除「物理」全部提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await page.waitForTimeout(50)
    await page.keyboard.press('Escape')
    await page.getByRole('tab', { name: '语文' }).tap()
    await expect(page.getByText('语文独立记录601')).toBeVisible()

    delSubGate.release()
    await page.waitForTimeout(200)
    // Chinese MUST stay visible and untouched
    await expect(page.getByText('语文独立记录601')).toBeVisible()
    // Switching back to Physics reads fresh empty Physics
    await page.getByRole('tab', { name: '物理' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    assert.deepEqual(errors, [])
    await context.close()
  })

  // T5f: True Page-2 deletion while pilot stays enabled still distinguishes real deletion cleanly with bounded prefs calls
  await runCase('T5f true Page-2 deletion while pilot stays enabled distinguishes real deletion cleanly', async () => {
    state = createState()
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()

    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条物理第二页记录' }).getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')

    // Truly remove item 511 while pilot remains enabled
    state.evidenceBySubject['物理'] = state.evidenceBySubject['物理'].filter((i) => i.id !== 511)
    const prefsBefore = state.prefsGetCount
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()

    await expect(corrDialog).toContainText('这条记录已被删除或不再有效')
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toHaveCount(0)
    // Bounded visibility verification: at most 2 prefs checks (initial + end-of-lookup), NEVER per-item (11)
    assert.ok(state.prefsGetCount - prefsBefore <= 2, `expected <= 2 prefs checks, got ${state.prefsGetCount - prefsBefore}`)
    assert.deepEqual(errors, [])
    await context.close()
  })
} finally {
  await browser.close()
  server.closeAllConnections?.()
  server.close()
}

if (failures.length) {
  console.error(`\nTOTAL FAILURES: ${failures.length}`)
  process.exit(1)
}
process.exit(0)
