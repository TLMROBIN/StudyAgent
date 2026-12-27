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
const screenshotDir = process.env.QP_N3N5_SCREENSHOTS || ''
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

function parseIfMatch(header) {
  if (!header) return null
  let value = String(header).trim()
  if (value.startsWith('"') && value.endsWith('"')) value = value.slice(1, -1)
  if (!/^\d+$/.test(value)) return NaN
  return Number(value)
}

function makeDependentItems(totalWithDependent = 11) {
  // Item 601 (A) is prior hint evidence; Item 602 (B) depends on A's hint (prior_hint_message_id)
  const items = [
    {
      id: 601,
      occurred_at: '2026-12-26T10:59:00+00:00',
      task_label: '前置提示证据A',
      actions: ['追问原因或依据'],
      source_status: 'self_explicit',
      uptake_status: 'unknown',
      revision: 1,
      correction_code: null,
      conversation_id: 42,
      user_message_id: 401,
      depends_on: null,
    },
    {
      id: 602,
      occurred_at: '2026-12-26T10:58:00+00:00',
      task_label: '依赖提示的关联证据B',
      actions: ['核验判断'],
      source_status: 'self_explicit',
      uptake_status: 'apply',
      revision: 1,
      correction_code: null,
      conversation_id: 42,
      user_message_id: 403,
      depends_on: 601,
    },
  ]
  for (let i = 2; i < totalWithDependent; i++) {
    const id = 601 + i
    items.push({
      id,
      occurred_at: new Date(Date.UTC(2026, 11, 26, 10, 59 - i, 0)).toISOString(),
      task_label: i === totalWithDependent - 1 ? '第二页末尾记录C' : `普通物理记录${i + 1}`,
      actions: ['对照方法或说法'],
      source_status: 'self_explicit',
      uptake_status: 'unknown',
      revision: 1,
      correction_code: null,
      conversation_id: 42,
      user_message_id: 410 + i,
      depends_on: null,
    })
  }
  return items
}

function createState(totalItems = 11) {
  return {
    user: {
      id: 1001,
      username: 'stu_n3n5',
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
    items: makeDependentItems(totalItems),
    failNextSummary503: false,
    failNextEvidence503: false,
    failNextPatch409: false,
    failNextDelete409: false,
    // Simulates admin disabling pilot between page load and 409 refresh
    disablePilotOnNextRead: false,
    patchCount: 0,
    deleteCount: 0,
    summaryGetCount: 0,
    evidenceGetCount: 0,
  }
}

let state = createState()

function visibleItems() {
  if (!state.preferences.pilot_available || !state.preferences.record_enabled) return []
  const byId = new Map(state.items.map((item) => [item.id, item]))
  return state.items.filter((item) => {
    if (!item.depends_on) return true
    const parent = byId.get(item.depends_on)
    return Boolean(parent && !parent.correction_code)
  })
}

function stripInternal(item) {
  const { depends_on: _dep, ...pub } = item
  return pub
}

function buildSummary() {
  if (!state.preferences.pilot_available || !state.preferences.record_enabled) {
    return {
      status: 'disabled',
      window_days: 28,
      distinct_tasks: 0,
      known_tasks: 0,
      observations: [],
      coverage_truncated: false,
      records_may_be_incomplete: false,
      updated_at: null,
    }
  }
  const visible = visibleItems()
  const hasUncorrectedA = visible.some((item) => item.id === 601 && !item.correction_code)
  if (hasUncorrectedA) {
    return {
      status: 'ready',
      window_days: 28,
      distinct_tasks: 3,
      known_tasks: 3,
      observations: [
        {
          action: 'explain',
          description: '由前置提示证据A支持的近期物理观察结论。',
          source_count: 3,
          supporting_tasks: 2,
          after_hint: null,
          evidence_ids: [601],
        },
      ],
      coverage_truncated: false,
      records_may_be_incomplete: false,
      updated_at: '2026-12-26T10:59:00+00:00',
    }
  }
  return {
    status: 'collecting',
    window_days: 28,
    distinct_tasks: visible.length,
    known_tasks: Math.min(2, visible.length),
    observations: [],
    coverage_truncated: false,
    records_may_be_incomplete: false,
    updated_at: '2026-12-26T11:00:00+00:00',
  }
}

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
      return sendJson(200, state.preferences, { ETag: `"${state.preferences.revision}"` })
    }
    if (pathname === '/api/question-profile/me' && req.method === 'GET') {
      state.summaryGetCount += 1
      if (state.disablePilotOnNextRead) {
        state.preferences.pilot_available = false
        state.preferences.available_subjects = []
        state.disablePilotOnNextRead = false
      }
      if (state.failNextSummary503) {
        state.failNextSummary503 = false
        return sendJson(503, { detail: '摘要服务暂时不可用' })
      }
      return sendJson(200, buildSummary())
    }
    if (pathname === '/api/question-profile/me/evidence' && req.method === 'GET') {
      state.evidenceGetCount += 1
      if (state.failNextEvidence503) {
        state.failNextEvidence503 = false
        return sendJson(503, { detail: '证据列表暂时不可用' })
      }
      const limit = Number(url.searchParams.get('limit') || '10')
      const cursor = url.searchParams.get('cursor')
      const all = visibleItems().map(stripInternal)
      const offset = cursor && /^offset-(\d+)$/.test(cursor) ? Number(cursor.split('-')[1]) : 0
      const pageSize = Math.min(limit, 10) // enforce 10/page slices for reliable multi-page testing
      const slice = all.slice(offset, offset + pageSize)
      const nextOffset = offset + slice.length
      return sendJson(200, {
        items: slice,
        next_cursor: nextOffset < all.length ? `offset-${nextOffset}` : null,
      })
    }
    if (pathname.startsWith('/api/question-profile/me/evidence/') && req.method === 'PATCH') {
      state.patchCount += 1
      const id = Number(pathname.split('/').pop())
      const expected = parseIfMatch(req.headers['if-match'])
      const body = JSON.parse(rawBody.toString('utf8'))
      const hit = state.items.find((item) => item.id === id)
      if (!hit) return sendJson(404, { detail: '记录不存在' })
      if (state.failNextPatch409) {
        state.failNextPatch409 = false
        hit.revision += 1
        return sendJson(409, { detail: '记录已更新，请刷新后重试' })
      }
      if (expected !== hit.revision) return sendJson(409, { detail: '记录已更新，请刷新后重试' })
      hit.correction_code = body.action === 'correct' ? body.reason_code : null
      if (body.action === 'correct' && body.reason_code === 'wrong_source') {
        hit.source_status = 'student_disputed'
      } else if (body.action === 'undo_correction') {
        hit.source_status = 'self_explicit'
      }
      hit.revision += 1
      return sendJson(200, stripInternal(hit), { ETag: `"${hit.revision}"` })
    }
    if (pathname.startsWith('/api/question-profile/me/evidence/') && req.method === 'DELETE') {
      state.deleteCount += 1
      const id = Number(pathname.split('/').pop())
      const expected = parseIfMatch(req.headers['if-match'])
      const hit = state.items.find((item) => item.id === id)
      if (!hit) return sendJson(404, { detail: '记录不存在' })
      if (state.failNextDelete409) {
        state.failNextDelete409 = false
        hit.revision += 1
        return sendJson(409, { detail: '记录已更新，请刷新后重试' })
      }
      if (expected !== hit.revision) return sendJson(409, { detail: '记录已更新，请刷新后重试' })
      // Real backend deletes dependent rows referencing deleted A (question_profile.py:241-262)
      state.items = state.items.filter((item) => item.id !== id && item.depends_on !== id)
      res.writeHead(204, { 'Cache-Control': 'no-store' })
      res.end()
      return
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
    localStorage.setItem('studyagent-access-token', 'synthetic-n3n5')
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
  // N3a + N3b + N3c: Correct A hides dependent B, Undo A restores dependent B, Delete A removes dependent B — while preserving loaded page-2 range!
  await runCase('N3a+N3b+N3c dependent evidence B hides on correct A, restores on undo A, disappears on delete A (with page-2 preserved)', async () => {
    state = createState(12)
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(12)
    await expect(page.getByText('依赖提示的关联证据B')).toBeVisible()
    await expect(page.getByText('第二页末尾记录C')).toBeVisible()

    // N3b: Correct A -> server hides B -> B MUST disappear from DOM AND page-2 item C stays loaded!
    const cardA = page.locator('.qp-evidence-card').filter({ hasText: '前置提示证据A' })
    await cardA.getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByText('来源判断不准确').tap()
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toBeHidden()
    await expect(page.getByText('依赖提示的关联证据B')).toHaveCount(0, { timeout: 3000 })
    await expect(page.getByText('第二页末尾记录C')).toBeVisible()
    await expect(page.getByText('由前置提示证据A支持的近期物理观察结论。')).toHaveCount(0)

    // N3c: Undo A -> server restores B -> B MUST reappear in DOM AND page-2 item C stays loaded!
    await page.locator('.qp-evidence-card').filter({ hasText: '前置提示证据A' }).getByRole('button', { name: '撤销更正' }).tap()
    await expect(page.getByText('依赖提示的关联证据B')).toBeVisible({ timeout: 3000 })
    await expect(page.getByText('第二页末尾记录C')).toBeVisible()
    await expect(page.getByText('由前置提示证据A支持的近期物理观察结论。')).toBeVisible()

    // N3a: Delete A -> server cascades delete of B -> BOTH A and B MUST disappear from DOM!
    await page.locator('.qp-evidence-card').filter({ hasText: '前置提示证据A' }).getByRole('button', { name: '删除这条' }).tap()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toBeHidden()
    await expect(page.getByText('前置提示证据A')).toHaveCount(0)
    await expect(page.getByText('依赖提示的关联证据B')).toHaveCount(0, { timeout: 3000 })
    await expect(page.getByText('第二页末尾记录C')).toBeVisible()

    assert.deepEqual(errors, [])
    await context.close()
  })

  // N4: Summary GET 503 after successful delete must NOT keep stale summary observation; shows write-succeeded + retry-read without replaying DELETE
  await runCase('N4 summary 503 after delete clears stale summary and allows read retry without replaying write', async () => {
    state = createState(4)
    const { context, page, errors } = await openContext({ width: 360, height: 780 }, true)
    await page.goto('/student/growth')
    await expect(page.getByText('由前置提示证据A支持的近期物理观察结论。')).toBeVisible()
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()

    state.failNextSummary503 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '前置提示证据A' }).getByRole('button', { name: '删除这条' }).tap()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toBeHidden()

    // Stale summary MUST be gone even though summary GET returned 503!
    await expect(page.getByText('由前置提示证据A支持的近期物理观察结论。')).toHaveCount(0, { timeout: 3000 })
    await expect(page.getByText('依赖提示的关联证据B')).toHaveCount(0)
    await expect(page.locator('.qp-notice-box')).toContainText('已删除')
    await expect(page.locator('.qp-notice-box')).toContainText('重试读取')
    await page.locator('.qp-notice-box').scrollIntoViewIfNeeded()
    await shot(page, 'n4-mobile-360-summary-503-after-delete')

    const deletesBeforeRetry = state.deleteCount
    await page.getByRole('button', { name: /重试读取/ }).tap()
    await expect(page.locator('.qp-panel')).toContainText('正在积累提问，记录足够后会自动更新')
    assert.equal(state.deleteCount, deletesBeforeRetry, 'retrying read must NEVER replay DELETE')
    assert.deepEqual(errors, [])
    await context.close()
  })

  // N5: 409 refresh when pilot is globally disabled mid-session must distinguish disabled/lost-access from deleted, clear sensitive data, preserve selection, and never auto-replay PATCH
  await runCase('N5 409 refresh under mid-session pilot disable distinguishes disabled from deleted and clears sensitive view', async () => {
    state = createState(11)
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()

    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第二页末尾记录C' }).getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByText('提问动作归类不准确').tap()
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')

    // Admin disables global pilot before student clicks refresh (server still retains item on DB)
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    const patchesBeforeRefresh = state.patchCount

    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await expect(corrDialog).not.toContainText('已被删除')
    await expect(corrDialog).toContainText('试点已暂停')
    await expect(corrDialog.locator('input[value="wrong_action"]')).toBeChecked()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()
    assert.equal(state.patchCount, patchesBeforeRefresh, 'disabled refresh must NOT replay PATCH')
    await shot(page, 'n5-tablet-1024-disabled-vs-deleted')

    await corrDialog.getByRole('button', { name: '取消' }).tap()
    // Sensitive list behind dialog MUST already be cleared and card synced to paused state with opt-out/delete!
    await expect(page.locator('.qp-panel')).toContainText('○ 试点已暂停')
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    await expect(page.getByText('由前置提示证据A支持的近期物理观察结论。')).toHaveCount(0)
    await expect(page.getByRole('button', { name: '关闭我的记录' })).toBeVisible()
    await expect(page.getByRole('button', { name: '删除我的提问记录' })).toBeVisible()

    // Account switch clears everything cleanly
    await page.evaluate(() => {
      window.dispatchEvent(new StorageEvent('storage', { key: 'studyagent-login-generation', newValue: 'switch:n5' }))
    })
    await expect(page.locator('.qp-panel')).toHaveCount(0)
    assert.deepEqual(errors, [])
    await context.close()
  })

  // N5b: Race where preferences GET still saw pilot_available=true, then summary GET immediately returned status=disabled
  await runCase('N5b 409 refresh when summary flips to disabled mid-flight still avoids false deleted verdict', async () => {
    state = createState(11)
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()

    state.failNextDelete409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第二页末尾记录C' }).getByRole('button', { name: '删除这条' }).tap()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toContainText('记录版本已变化')

    state.disablePilotOnNextRead = true
    const deletesBeforeRefresh = state.deleteCount
    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()
    await expect(delDialog).not.toContainText('已被删除')
    await expect(delDialog).toContainText('试点已暂停')
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeDisabled()
    assert.equal(state.deleteCount, deletesBeforeRefresh)
    assert.deepEqual(errors, [])
    await context.close()
  })
} finally {
  await browser.close()
  server.close()
}

if (failures.length) {
  console.error(`\nTOTAL FAILURES: ${failures.length}`)
  process.exit(1)
}
