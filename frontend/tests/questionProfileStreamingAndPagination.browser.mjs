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
const screenshotDir = process.env.QP_N1N2_SCREENSHOTS || ''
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
  return { promise, release: () => resolveGate() }
}

function make11PhysicsItems() {
  const items = []
  for (let i = 0; i < 11; i++) {
    const id = 501 + i
    items.push({
      id,
      occurred_at: new Date(Date.UTC(2026, 11, 26, 10, 59 - i, 0)).toISOString(),
      task_label: i === 10 ? '第11条斜抛运动临界条件' : `物理第${i + 1}题受力分析`,
      actions: i === 10 ? ['改变条件看变化'] : ['核验判断'],
      source_status: 'self_explicit',
      uptake_status: 'apply',
      revision: 1,
      correction_code: null,
      conversation_id: 42,
      user_message_id: 401,
    })
  }
  return items
}

function parseIfMatch(header) {
  if (!header) return null
  let value = String(header).trim()
  if (value.startsWith('"') && value.endsWith('"')) value = value.slice(1, -1)
  if (!/^\d+$/.test(value)) return NaN
  return Number(value)
}

function createState() {
  return {
    user: {
      id: 1001,
      username: 'stu_n1n2',
      full_name: '林同学',
      role: 'student',
      must_change_password: false,
      must_accept_user_notice: false,
    },
    preferences: {
      record_enabled: false,
      teacher_share_enabled: false,
      history_enabled: false,
      pilot_available: false,
      available_subjects: [],
      share_scope: [],
      generation: 0,
      revision: 0,
      notice_version: 'question-profile-p1',
      updated_at: null,
    },
    items: make11PhysicsItems(),
    // Controllable SSE step gates
    ssePlan: null,
    history42Gate: null,
    // N2 pagination controls
    failNextPatch409: false,
    failNextDelete409: false,
    failPage2With503: false,
    infiniteLoopCursor: false,
    page2Gate: null,
    evidenceGetCount: 0,
    patchLog: [],
    deleteLog: [],
    stopCalls: 0,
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
    if (pathname === '/api/chat/subjects') {
      return sendJson(200, [
        { name: '物理', knowledge_base_available: true, question_bank_available: true },
        { name: '语文', knowledge_base_available: true, question_bank_available: false },
      ])
    }
    if (pathname === '/api/chat/models') {
      return sendJson(200, [{
        key: 'basic', name: '基础答疑', description: '合成模型',
        supports_deep_reasoning: true,
        billing_mode: 'request_count',
        quota: { daily_request_limit: 5, remaining_requests: 5, quota_exhausted: false, message: '5 / 5 次' },
      }])
    }
    if (pathname === '/api/chat/models/status') return sendJson(200, [{ key: 'basic', status: 'available', message: '正常' }])
    if (pathname === '/api/chat/roles') return sendJson(200, [])
    if (pathname === '/api/chat/history') return sendJson(200, [])
    if (pathname === '/api/chat/history/42') {
      if (state.history42Gate) {
        const g = state.history42Gate
        state.history42Gate = null
        await g.promise
      }
      return sendJson(200, {
        id: 42, subject: '物理', topic: '历史题目', guidance_stage: 'scaffold_hint',
        resolved: false, duration_seconds: 60, created_at: '2026-12-26T08:00:00Z',
        is_archived: false, is_pinned: false, last_message_at: '2026-12-26T08:01:00Z',
        messages: [
          { id: 401, role: 'user', content: '历史提问气泡内容', delivery_status: 'completed' },
          { id: 402, role: 'assistant', content: '历史导师回复内容', delivery_status: 'completed' },
        ],
      })
    }
    if (/^\/api\/chat\/requests\/[^/]+$/.test(pathname) && req.method === 'DELETE') {
      state.stopCalls += 1
      return sendJson(200, { stopped: true })
    }
    if (/^\/api\/chat\/requests\/[^/]+\/retry-check$/.test(pathname) && req.method === 'POST') {
      return sendJson(200, { user_message_id: 901 })
    }
    if ((pathname === '/api/chat/stream' || pathname === '/api/chat/stream/retry') && req.method === 'POST') {
      const plan = state.ssePlan
      res.writeHead(200, {
        'Content-Type': 'text/event-stream; charset=utf-8',
        'Cache-Control': 'no-cache',
        Connection: 'keep-alive',
      })
      if (plan?.mode === 'retryable_error') {
        state.ssePlan = plan.next || null
        res.write('event: meta\ndata: {"conversation_id":99,"user_message_id":901,"guidance_stage":"initial_guidance"}\n\n')
        res.end('event: error\ndata: {"code":"upstream_busy","message":"服务繁忙，请重试","retry_allowed":true}\n\n')
        return
      }
      if (plan?.mode === 'staged') {
        state.ssePlan = plan.next || null
        res.write(`event: meta\ndata: ${JSON.stringify({
          conversation_id: plan.conversationId ?? 99,
          user_message_id: 901,
          guidance_stage: 'initial_guidance',
          deep_reasoning: Boolean(plan.deepReasoning),
        })}\n\n`)
        if (plan.afterMetaGate) await plan.afterMetaGate.promise
        if (plan.reasoningSummary) {
          res.write(`event: reasoning_progress\ndata: ${JSON.stringify({ summary: plan.reasoningSummary, elapsed_seconds: 2 })}\n\n`)
        }
        res.write(`event: chunk\ndata: ${JSON.stringify({ content: plan.chunk1 })}\n\n`)
        if (plan.afterChunk1Gate) await plan.afterChunk1Gate.promise
        if (res.destroyed || res.writableEnded) return
        if (plan.chunk2) {
          res.write(`event: chunk\ndata: ${JSON.stringify({ content: plan.chunk2 })}\n\n`)
        }
        if (plan.afterChunk2Gate) await plan.afterChunk2Gate.promise
        if (res.destroyed || res.writableEnded) return
        const full = `${plan.chunk1}${plan.chunk2 || ''}`
        res.end(`event: done\ndata: ${JSON.stringify({ message_id: 902, content: full, suggested_replies: [] })}\n\n`)
        return
      }
      res.end('event: done\ndata: {"message_id":902,"content":"默认回复"}\n\n')
      return
    }

    // Question Profile P1 endpoints
    if (pathname === '/api/question-profile/me/preferences' && req.method === 'GET') {
      return sendJson(200, state.preferences, { ETag: `"${state.preferences.revision}"` })
    }
    if (pathname === '/api/question-profile/me' && req.method === 'GET') {
      return sendJson(200, {
        status: 'collecting', window_days: 28, distinct_tasks: 2, known_tasks: 2,
        observations: [], coverage_truncated: false, records_may_be_incomplete: false, updated_at: null,
      })
    }
    if (pathname === '/api/question-profile/me/evidence' && req.method === 'GET') {
      state.evidenceGetCount += 1
      const limit = Number(url.searchParams.get('limit') || '10')
      const cursor = url.searchParams.get('cursor')
      if (state.infiniteLoopCursor) {
        if (!cursor) {
          return sendJson(200, { items: state.items.slice(0, 10), next_cursor: 'loop-cursor' })
        }
        return sendJson(200, { items: state.items.slice(0, 1), next_cursor: 'loop-cursor' })
      }
      if (!cursor) {
        const page1 = state.items.slice(0, Math.min(limit, 10))
        const nextCursor = state.items.length > page1.length ? 'cursor-page-2' : null
        return sendJson(200, { items: page1, next_cursor: nextCursor })
      }
      if (cursor === 'cursor-page-2') {
        if (state.page2Gate) {
          const g = state.page2Gate
          state.page2Gate = null
          await g.promise
        }
        if (state.failPage2With503) {
          state.failPage2With503 = false
          return sendJson(503, { detail: '第二页服务暂时不可用' })
        }
        return sendJson(200, { items: state.items.slice(10), next_cursor: null })
      }
      return sendJson(200, { items: [], next_cursor: null })
    }
    if (pathname.startsWith('/api/question-profile/me/evidence/') && req.method === 'PATCH') {
      const id = Number(pathname.split('/').pop())
      const expected = parseIfMatch(req.headers['if-match'])
      const body = JSON.parse(rawBody.toString('utf8'))
      state.patchLog.push({ id, ifMatch: req.headers['if-match'], body })
      const hit = state.items.find((item) => item.id === id)
      if (!hit) return sendJson(404, { detail: '记录不存在' })
      if (state.failNextPatch409) {
        state.failNextPatch409 = false
        hit.revision += 1
        return sendJson(409, { detail: '记录已更新，请刷新后重试' })
      }
      if (expected !== hit.revision) return sendJson(409, { detail: '记录已更新，请刷新后重试' })
      hit.correction_code = body.action === 'correct' ? body.reason_code : null
      hit.revision += 1
      return sendJson(200, hit, { ETag: `"${hit.revision}"` })
    }
    if (pathname.startsWith('/api/question-profile/me/evidence/') && req.method === 'DELETE') {
      const id = Number(pathname.split('/').pop())
      const expected = parseIfMatch(req.headers['if-match'])
      state.deleteLog.push({ id, ifMatch: req.headers['if-match'] })
      const hit = state.items.find((item) => item.id === id)
      if (!hit) return sendJson(404, { detail: '记录不存在' })
      if (state.failNextDelete409) {
        state.failNextDelete409 = false
        hit.revision += 1
        return sendJson(409, { detail: '记录已更新，请刷新后重试' })
      }
      if (expected !== hit.revision) return sendJson(409, { detail: '记录已更新，请刷新后重试' })
      state.items = state.items.filter((item) => item.id !== id)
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

async function openContext(viewport = { width: 1280, height: 800 }, hasTouch = false) {
  const context = await browser.newContext({ baseURL: baseUrl, viewport, hasTouch, serviceWorkers: 'block' })
  await context.addInitScript(() => {
    localStorage.setItem('studyagent-access-token', 'synthetic-n1n2')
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
  // N1a: Profile disabled normal chat -> staged meta, reasoning_progress, chunk1, chunk2 visible BEFORE done, final not duplicated
  await runCase('N1a staged SSE chunks & reasoning_progress visible before done (profile off)', async () => {
    state = createState()
    const afterMeta = createGate()
    const afterChunk1 = createGate()
    const afterChunk2 = createGate()
    state.ssePlan = {
      mode: 'staged',
      deepReasoning: true,
      reasoningSummary: '正在梳理已知受力条件…',
      chunk1: '第一步：先画出研究对象。',
      chunk2: '第二步：标出重力与支持力。',
      afterMetaGate: afterMeta,
      afterChunk1Gate: afterChunk1,
      afterChunk2Gate: afterChunk2,
    }
    const { context, page, errors } = await openContext({ width: 1280, height: 800 })
    await page.goto('/student')
    await page.getByRole('checkbox', { name: /深度推理/ }).check()
    await page.getByRole('textbox', { name: '输入你的问题或当前思路' }).fill('斜面上的木块怎么受力分析？')
    await page.getByRole('button', { name: '发送问题', exact: true }).click()

    await expect.poll(async () => page.evaluate(() => localStorage.getItem('studyagent:pending-chat:1001') || '')).toContain('"conversationId":99')
    afterMeta.release()

    const assistantBubble = page.locator('.bubble.assistant').last()
    await expect(assistantBubble).toContainText('第一步：先画出研究对象。', { timeout: 3000 })
    await expect(assistantBubble.locator('.reasoning-progress')).toContainText('正在梳理已知受力条件…', { timeout: 3000 })
    await shot(page, 'n1a-streaming-before-done')

    afterChunk1.release()
    await expect(assistantBubble).toContainText('第一步：先画出研究对象。第二步：标出重力与支持力。', { timeout: 3000 })

    afterChunk2.release()
    await expect(page.getByRole('button', { name: '发送问题', exact: true })).toBeVisible({ timeout: 3000 })
    const finalText = (await assistantBubble.locator('.message-body').innerText()).trim()
    assert.equal(finalText, '第一步：先画出研究对象。第二步：标出重力与支持力。', 'final text must not duplicate streamed chunks')
    assert.deepEqual(errors, [])
    await context.close()
  })

  // N1b: Delayed locate history race + staged SSE chunks appear in NEW bubble, never historical bubble
  await runCase('N1b delayed locate race keeps staged SSE chunks in new bubble', async () => {
    state = createState()
    const historyGate = createGate()
    const afterChunk1 = createGate()
    const afterChunk2 = createGate()
    state.history42Gate = historyGate
    state.ssePlan = {
      mode: 'staged',
      chunk1: '新问题首段提示。',
      chunk2: '新问题第二段提示。',
      afterChunk1Gate: afterChunk1,
      afterChunk2Gate: afterChunk2,
    }
    const { context, page, errors } = await openContext({ width: 1280, height: 800 })
    await page.goto('/student?conversation_id=42&message_id=401&source=question_profile&subject=%E7%89%A9%E7%90%86')
    await page.getByRole('button', { name: '新问题' }).click()
    await page.getByRole('textbox', { name: '输入你的问题或当前思路' }).fill('这是全新提问')
    await page.getByRole('button', { name: '发送问题', exact: true }).click()
    historyGate.release()

    const assistantBubble = page.locator('.bubble.assistant').last()
    await expect(assistantBubble).toContainText('新问题首段提示。', { timeout: 3000 })
    await expect(page.getByText('历史提问气泡内容')).toHaveCount(0)
    await expect(page.getByText('历史导师回复内容')).toHaveCount(0)

    afterChunk1.release()
    await expect(assistantBubble).toContainText('新问题首段提示。新问题第二段提示。', { timeout: 3000 })
    afterChunk2.release()
    await expect(page.getByRole('button', { name: '发送问题', exact: true })).toBeVisible({ timeout: 3000 })
    assert.equal((await assistantBubble.locator('.message-body').innerText()).trim(), '新问题首段提示。新问题第二段提示。')
    assert.deepEqual(errors, [])
    await context.close()
  })

  // N1c: Cancel mid-stream after chunk1 + Retry staged chunks before done
  await runCase('N1c mid-stream cancel & retry staged SSE chunks before done', async () => {
    state = createState()
    const cancelGate = createGate()
    state.ssePlan = {
      mode: 'staged',
      chunk1: '取消前收到的首片内容。',
      chunk2: '不应被收到的后片。',
      afterChunk1Gate: cancelGate,
    }
    const { context, page, errors } = await openContext({ width: 1280, height: 800 })
    await page.goto('/student')
    await page.getByRole('textbox', { name: '输入你的问题或当前思路' }).fill('测试流式取消')
    await page.getByRole('button', { name: '发送问题', exact: true }).click()
    await expect(page.locator('.bubble.assistant').last()).toContainText('取消前收到的首片内容。', { timeout: 3000 })
    await page.getByRole('button', { name: '停止生成' }).click()
    cancelGate.release()
    await expect.poll(() => state.stopCalls).toBe(1)

    // Retry flow with staged chunks before done
    const retryChunk1 = createGate()
    const retryChunk2 = createGate()
    state.ssePlan = {
      mode: 'retryable_error',
      next: {
        mode: 'staged',
        chunk1: '重试首片。',
        chunk2: '重试次片。',
        afterChunk1Gate: retryChunk1,
        afterChunk2Gate: retryChunk2,
      },
    }
    await page.getByRole('button', { name: '新问题' }).click()
    await page.getByRole('textbox', { name: '输入你的问题或当前思路' }).fill('测试流式重试')
    await page.getByRole('button', { name: '发送问题', exact: true }).click()
    const retryBtn = page.getByRole('button', { name: '重试本次答疑' })
    await expect(retryBtn).toBeVisible()
    await retryBtn.click()
    const retryBubble = page.locator('.bubble.assistant').last()
    await expect(retryBubble).toContainText('重试首片。', { timeout: 3000 })
    retryChunk1.release()
    await expect(retryBubble).toContainText('重试首片。重试次片。', { timeout: 3000 })
    retryChunk2.release()
    await expect(page.getByRole('button', { name: '发送问题', exact: true })).toBeVisible({ timeout: 3000 })
    assert.equal((await retryBubble.locator('.message-body').innerText()).trim(), '重试首片。重试次片。')
    assert.deepEqual(errors, [])
    await context.close()
  })

  // N2a & N2b: 11 items (10 per page) -> Page 2 item #11 correction 409 & delete 409 both recover via pagination without auto-replay
  await runCase('N2a+N2b page-2 item #11 correction 409 & single-delete 409 recover cleanly', async () => {
    state = createState()
    state.preferences.pilot_available = true
    state.preferences.available_subjects = ['物理', '语文']
    state.preferences.record_enabled = true
    state.preferences.generation = 1
    state.preferences.revision = 1
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(10)
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(11)
    const card11 = page.locator('.qp-evidence-card').filter({ hasText: '第11条斜抛运动临界条件' })
    await expect(card11).toBeVisible()

    // N2a: Correction 409 on item #11 (server keeps item 511 on page 2, bumps rev 1 -> 2)
    state.failNextPatch409 = true
    await card11.getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByText('提问动作归类不准确').tap()
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()
    const patchCountBeforeRefresh = state.patchLog.length

    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await expect(corrDialog).not.toContainText('已被删除')
    await expect(corrDialog.locator('input[value="wrong_action"]')).toBeChecked()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeEnabled()
    assert.equal(state.patchLog.length, patchCountBeforeRefresh, 'refresh must NOT auto-replay PATCH')
    await shot(page, 'n2a-page2-correction-refreshed')

    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toBeHidden()
    assert.equal(state.patchLog.at(-1)?.ifMatch, '"2"', 'page-2 correction resubmit must use refreshed ETag "2"')
    await expect(card11).toContainText('已更正：提问动作归类不准确')

    // N2b: Single-delete 409 on item #11 (rev 3 -> 4)
    state.failNextDelete409 = true
    await card11.getByRole('button', { name: '删除这条' }).tap()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toContainText('记录版本已变化')
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeDisabled()
    const delCountBeforeRefresh = state.deleteLog.length

    await delDialog.getByRole('button', { name: '刷新最新状态' }).tap()
    await expect(delDialog).not.toContainText('已被删除')
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeEnabled()
    assert.equal(state.deleteLog.length, delCountBeforeRefresh, 'refresh must NOT auto-replay DELETE')

    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toBeHidden()
    assert.equal(state.deleteLog.at(-1)?.ifMatch, '"4"', 'page-2 delete resubmit must use refreshed ETag "4"')
    assert.equal(state.items.some((item) => item.id === 511), false)
    assert.deepEqual(errors, [])
    await context.close()
  })

  // N2c, N2d, N2e, N2f: Distinguish truly deleted vs 503 refresh failure vs unconfirmed bounded loop vs cross-account abort
  await runCase('N2c+N2d+N2e+N2f distinguish deleted, 503 failure, bounded unconfirmed, and account switch', async () => {
    state = createState()
    state.preferences.pilot_available = true
    state.preferences.available_subjects = ['物理', '语文']
    state.preferences.record_enabled = true
    state.preferences.generation = 1
    state.preferences.revision = 1
    const { context, page, errors } = await openContext({ width: 360, height: 780 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    const card11 = page.locator('.qp-evidence-card').filter({ hasText: '第11条斜抛运动临界条件' })

    // Trigger 409 on item #11
    state.failNextPatch409 = true
    await card11.getByRole('button', { name: '纠正这条记录' }).tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByText('题目或上下文归属有误').tap()
    await corrDialog.getByRole('button', { name: '保存更正' }).tap()
    await expect(corrDialog).toContainText('这条记录的版本已变化')

    // N2d: Page-2 returns 503 during refresh -> shows refresh failure (NOT deleted), keeps wrong_context checked
    state.failPage2With503 = true
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await expect(corrDialog).toContainText('刷新最新版本失败')
    await expect(corrDialog).not.toContainText('已被删除')
    await expect(corrDialog.locator('input[value="wrong_context"]')).toBeChecked()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()

    // N2e: Infinite repeating cursor -> bounded stop, shows unconfirmed (NOT deleted), no runaway requests
    state.infiniteLoopCursor = true
    const getsBeforeLoop = state.evidenceGetCount
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await expect(corrDialog).toContainText('暂未能确认')
    await expect(corrDialog).not.toContainText('已被删除')
    await expect(corrDialog.locator('input[value="wrong_context"]')).toBeChecked()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()
    assert.ok(state.evidenceGetCount - getsBeforeLoop <= 4, `bounded lookup must stop immediately on repeated cursor, made ${state.evidenceGetCount - getsBeforeLoop} GETs`)
    await shot(page, 'n2e-mobile-360-unconfirmed-vs-deleted')
    state.infiniteLoopCursor = false

    // N2c: Truly removed on server -> exhausts pages cleanly, explicitly states deleted
    state.items = state.items.filter((item) => item.id !== 511)
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).tap()
    await expect(corrDialog).toContainText('已核对全部记录，这条记录已被删除或不再有效')
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toHaveCount(0)
    await corrDialog.getByRole('button', { name: '关闭' }).tap()

    // N2f: Account switch mid page-2 refresh aborts cleanly with zero backfill
    state.items = make11PhysicsItems()
    await page.reload()
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await page.getByRole('button', { name: '加载更多记录' }).tap()
    state.failNextPatch409 = true
    await page.locator('.qp-evidence-card').filter({ hasText: '第11条斜抛运动临界条件' }).getByRole('button', { name: '纠正这条记录' }).tap()
    await page.getByRole('dialog', { name: '纠正这条提问记录' }).getByRole('button', { name: '保存更正' }).tap()
    const switchGate = createGate()
    state.page2Gate = switchGate
    await page.getByRole('dialog', { name: '纠正这条提问记录' }).getByRole('button', { name: '刷新最新版本' }).tap()
    await page.waitForTimeout(100)
    await page.evaluate(() => {
      window.dispatchEvent(new StorageEvent('storage', { key: 'studyagent-login-generation', newValue: 'switch:n2f' }))
    })
    switchGate.release()
    await page.waitForTimeout(150)
    await expect(page.locator('.qp-panel')).toHaveCount(0)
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
