import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { mkdir, readFile, stat } from 'node:fs/promises'
import { extname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = fileURLToPath(new URL('.', import.meta.url))
const distDir = process.env.TEACH_BACK_DIST || resolve(__dirname, '../dist')
const screenshotDir = process.env.TEACH_BACK_SCREENSHOTS || ''
const playwrightModule = process.env.PLAYWRIGHT_MODULE || 'playwright/test'

const { chromium, expect } = await import(playwrightModule)

const TINY_PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==',
  'base64',
)

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.mjs': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.woff2': 'font/woff2',
  '.woff': 'font/woff',
  '.ttf': 'font/ttf',
  '.json': 'application/json',
}

function createFixtureState() {
  return {
    quotaRemaining: 5,
    version: 6,
    mode: 'ordinary',
    available: true,
    omitTeachBackField: false,
    episodeSeq: 0,
    episodeId: null,
    anchorMessageId: null,
    target: null,
    pending: false,
    pendingRequestId: null,
    pendingStatus: null,
    stopLeavesUnsettled: false,
    ordinaryPosts: [],
    ordinaryAllowed: false,
    resolved: false,
    archived: false,
    subjectsEnabled: true,
    turns: [],
    nextStreamBehavior: 'turn1',
    ordinaryPostCount: 0,
    teachBackControlCalls: [],
    teachBackStreamCalls: [],
    retryCheckCalls: [],
    deleteRequestCalls: [],
    holdStreamResolve: null,
  }
}

let state = createFixtureState()

function buildTeachBackSummary() {
  if (state.omitTeachBackField) return undefined
  return {
    conversation_id: 42,
    available: state.available,
    version: state.version,
    mode: state.mode,
    allowed_targets: ['reason', 'relation', 'diagram'],
    latest_anchor_message_id: 91,
    allowed_model_keys: ['demo-physics', 'demo-reasoning'],
    episode_id: state.episodeId,
    anchor_message_id: state.anchorMessageId,
    task_start_message_id: 88,
    target: state.target,
    pending: state.pending,
    pending_request_id: state.pendingRequestId,
    pending_status: state.pendingStatus,
    turns: state.turns,
  }
}

async function readBody(req) {
  const chunks = []
  for await (const chunk of req) chunks.push(chunk)
  return Buffer.concat(chunks)
}

async function readJsonBody(req) {
  const raw = (await readBody(req)).toString('utf8')
  return raw ? JSON.parse(raw) : {}
}

function sendJson(res, status, data) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' })
  res.end(JSON.stringify(data))
}

const server = createServer(async (req, res) => {
  const url = new URL(req.url || '/', 'http://127.0.0.1')
  const path = url.pathname

  try {
    if (path === '/api/auth/me') {
      const beta = req.headers.authorization === 'Bearer synthetic-student-beta'
      return sendJson(res, 200, {
        id: beta ? 102 : 101,
        username: beta ? 'student_demo_b' : 'student_demo_a',
        full_name: beta ? '模拟学生乙' : '模拟学生甲',
        role: 'student',
        must_change_password: false,
        chat_banned: false,
        must_accept_user_notice: false,
      })
    }
    if (path === '/api/notifications/active') return sendJson(res, 200, [])
    if (path === '/api/feedback/unread-summary') {
      return sendJson(res, 200, { unread_feedback_replies: 0, unread_release_notes: 0, has_unread: false })
    }
    if (path === '/api/incentive/me/summary') {
      return sendJson(res, 200, {
        total_points: 10, level: 1, next_level_points: 50,
        current_streak_days: 2, longest_streak_days: 2, badges: [], counters: {}, has_unread_praise: false,
      })
    }
    if (path === '/api/chat/subjects') {
      if (!state.subjectsEnabled) return sendJson(res, 200, [])
      return sendJson(res, 200, [
        { name: '物理', knowledge_base_available: true, question_bank_available: true },
        { name: '数学', knowledge_base_available: false, question_bank_available: false },
      ])
    }
    if (path === '/api/agent-roles/enabled') {
      return sendJson(res, 200, [
        { id: 7, name: 'warm', display_name: '温和启发', emoji: '', description: '循序渐进', subjects: ['物理'] },
      ])
    }
    if (path === '/api/chat/models') {
      return sendJson(res, 200, [
        {
          key: 'demo-physics',
          name: '物理答疑模型',
          description: '高中物理',
          supports_deep_reasoning: false,
          billing_mode: 'request_count',
          quota: {
            daily_request_limit: 5,
            remaining_requests: state.quotaRemaining,
            quota_exhausted: state.quotaRemaining <= 0,
            message: '',
          },
        },
        {
          key: 'demo-reasoning',
          name: '深度推理模型',
          description: '支持深度推理',
          supports_deep_reasoning: true,
          billing_mode: 'token_usage',
          quota: {
            daily_token_limit: 16000,
            remaining_tokens: 15000,
            quota_exhausted: false,
            message: '',
          },
        },
        {
          key: 'demo-unlisted',
          name: '普通备用模型',
          description: '未开放反向讲解',
          supports_deep_reasoning: false,
          billing_mode: 'free_local',
          quota: { quota_exhausted: false, message: '不限次数' },
        },
      ])
    }
    if (path === '/api/chat/models/status') {
      return sendJson(res, 200, [
        { key: 'demo-physics', status: 'available', explicit_status: 'available', message: '' },
        { key: 'demo-reasoning', status: 'available', explicit_status: 'available', message: '' },
        { key: 'demo-unlisted', status: 'available', explicit_status: 'available', message: '' },
      ])
    }
    if (path === '/api/chat/attachments/501') {
      res.writeHead(200, { 'Content-Type': 'image/png' })
      return res.end(TINY_PNG)
    }
    if (path === '/api/chat/history') {
      if (req.headers.authorization === 'Bearer synthetic-student-beta') return sendJson(res, 200, [])
      return sendJson(res, 200, [
        {
          id: 42,
          subject: '物理',
          topic: '竖直上抛最高点受力分析',
          guidance_stage: 'scaffold_hint',
          resolved: state.resolved,
          is_archived: state.archived,
          is_pinned: false,
          last_message_at: '2026-12-26T16:00:00Z',
        },
      ])
    }
    if (path === '/api/chat/history/42') {
      if (req.headers.authorization === 'Bearer synthetic-student-beta') return sendJson(res, 404, {})
      const payload = {
        id: 42,
        subject: '物理',
        topic: '竖直上抛最高点受力分析',
        guidance_stage: 'scaffold_hint',
        resolved: state.resolved,
        duration_seconds: 120,
        created_at: '2026-12-26T15:55:00Z',
        is_archived: state.archived,
        is_pinned: false,
        messages: [
          {
            id: 88,
            role: 'user',
            content: '小球竖直上抛离开手后，忽略空气阻力。到最高点时速度为零，它还受力吗？',
            delivery_status: 'completed',
            attachment: {
              attachment_id: '501',
              filename: 'vertical-throw-diagram.png',
              content_type: 'image/png',
              url: '/api/chat/attachments/501',
            },
          },
          {
            id: 91,
            role: 'assistant',
            content: '想一想：小球离开手之后，判断它受不受力时，为什么不能只看某一瞬间的速度？',
            delivery_status: 'completed',
            assets: [],
            suggested_replies: ['我觉得速度为零就不受力', '地球一直在吸引小球'],
          },
        ],
      }
      const tb = buildTeachBackSummary()
      if (tb !== undefined) payload.teach_back = tb
      return sendJson(res, 200, payload)
    }
    if (path === '/api/chat/42/teach-back' && req.method === 'POST') {
      const body = await readJsonBody(req)
      state.teachBackControlCalls.push(body)
      if (body.action === 'start') {
        assert.equal(body.expected_version, state.version)
        state.version += 1
        state.episodeSeq += 1
        state.episodeId = `ep-${state.episodeSeq}`
        state.anchorMessageId = body.anchor_message_id
        state.target = body.target
        state.mode = 'listening'
        state.pending = false
        state.pendingRequestId = null
        return sendJson(res, 200, buildTeachBackSummary())
      }
      if (body.action === 'exit') {
        assert.equal(body.expected_version, state.version)
        assert.equal(body.episode_id, state.episodeId)
        state.version += 1
        state.mode = 'ordinary'
        state.episodeId = null
        state.anchorMessageId = null
        state.target = null
        if (!state.stopLeavesUnsettled) {
          state.pending = false
          state.pendingRequestId = null
        }
        return sendJson(res, 200, buildTeachBackSummary())
      }
      return sendJson(res, 422, { detail: { code: 'invalid_action', message: '无效动作' } })
    }
    if (path === '/api/chat/stream' && req.method === 'POST') {
      state.ordinaryPostCount += 1
      if (!state.ordinaryAllowed) return sendJson(res, 500, { detail: 'unexpected ordinary POST during teach-back test' })
      const request = new Request(url, {
        method: 'POST', headers: { 'Content-Type': req.headers['content-type'] }, body: await readBody(req),
      })
      state.ordinaryPosts.push(Object.fromEntries(await request.formData()))
      res.writeHead(200, { 'Content-Type': 'text/event-stream; charset=utf-8' })
      return res.end('event: done\ndata: {"content":"你想先核对哪个条件？"}\n\n')
    }
    if (path === '/api/chat/stream/teach-back/42' && req.method === 'POST') {
      const body = await readJsonBody(req)
      state.teachBackStreamCalls.push(body)
      res.writeHead(200, {
        'Content-Type': 'text/event-stream; charset=utf-8',
        'Cache-Control': 'no-cache',
      })

      if (state.nextStreamBehavior === 'retryable_error') {
        state.nextStreamBehavior = 'retry_success'
        state.version += 2
        state.mode = 'waiting'
        const identity = { conversation_id: 42, request_id: body.request_id, episode_id: body.episode_id }
        res.write(`event: meta\ndata: ${JSON.stringify({ ...identity, mode: 'checking', version: state.version - 1, role_applied: false, role_status: 'bypassed' })}\n\n`)
        res.write(`event: error\ndata: ${JSON.stringify({ ...identity, mode: state.mode, version: state.version, code: 'upstream_busy', message: '答疑服务暂时繁忙，讲解稿已保留，可重试。', retry_allowed: true })}\n\n`)
        return res.end()
      }

      if (state.nextStreamBehavior === 'hold_for_mid_exit') {
        state.version += 1
        state.mode = 'checking'
        state.pending = true
        state.pendingRequestId = body.request_id
        res.write(`event: meta\ndata: ${JSON.stringify({ conversation_id: 42, request_id: body.request_id, episode_id: body.episode_id, mode: 'checking', version: state.version, role_applied: false, role_status: 'bypassed' })}\n\n`)
        await new Promise((resolveHold) => {
          state.holdStreamResolve = resolveHold
          setTimeout(resolveHold, 4000)
        })
        // Late frame sent after exit — client MUST discard it!
        res.write(`event: done\ndata: ${JSON.stringify({ request_id: body.request_id, conversation_id: 42, episode_id: body.episode_id, version: state.version + 1, mode: 'waiting', content: 'LATE_FRAME_SHOULD_BE_DROPPED', assets: [], suggested_replies: [] })}\n\n`)
        return res.end()
      }

      const checkingVersion = state.version + 1
      const doneVersion = state.version + 2
      state.version = doneVersion
      state.quotaRemaining = Math.max(0, state.quotaRemaining - 1)

      let replyContent = '从这一刻的速度，你怎么判断还有没有物体在对它施力？'
      let nextMode = 'waiting'
      if (state.nextStreamBehavior === 'turn2_close' || state.nextStreamBehavior === 'retry_success') {
        replyContent = '我听懂了，你把这一刻的运动和受力的依据分开了。'
        nextMode = 'ordinary'
      }

      state.turns.push({
        request_id: body.request_id,
        episode_id: body.episode_id,
        anchor_message_id: state.anchorMessageId || 91,
        target: state.target || 'reason',
        message: body.message,
        content: replyContent,
        status: 'completed',
        explained: nextMode === 'ordinary',
      })
      state.mode = nextMode
      if (nextMode === 'ordinary') {
        state.episodeId = null
        state.anchorMessageId = null
        state.target = null
      }
      state.pending = false
      state.pendingRequestId = null

      res.write(`event: meta\ndata: ${JSON.stringify({ conversation_id: 42, request_id: body.request_id, episode_id: body.episode_id, mode: 'checking', version: checkingVersion, role_applied: false, role_status: 'bypassed' })}\n\n`)
      res.write('event: heartbeat\ndata: {}\n\n')
      // Inject forbidden chunk/reasoning events to prove client drops them!
      res.write('event: chunk\ndata: {"content":"LEAKED_INTERNAL_JSON"}\n\n')
      res.write('event: reasoning_progress\ndata: {"summary":"LEAKED_INTERNAL_REASONING"}\n\n')
      res.write(`event: done\ndata: ${JSON.stringify({ request_id: body.request_id, conversation_id: 42, episode_id: body.episode_id, version: doneVersion, mode: nextMode, explained: nextMode === 'ordinary', content: replyContent, assets: [], suggested_replies: [] })}\n\n`)
      return res.end()
    }
    if (path.startsWith('/api/chat/requests/') && path.endsWith('/retry-check') && req.method === 'POST') {
      const body = await readJsonBody(req)
      state.retryCheckCalls.push({ path, body })
      return sendJson(res, 200, { retry_allowed: true, current_version: state.version })
    }
    if (path.startsWith('/api/chat/requests/') && req.method === 'DELETE') {
      state.deleteRequestCalls.push(path)
      state.pending = state.stopLeavesUnsettled
      state.pendingStatus = state.stopLeavesUnsettled ? 'unsettled' : null
      if (!state.pending) state.pendingRequestId = null
      if (state.holdStreamResolve) {
        state.holdStreamResolve()
        state.holdStreamResolve = null
      }
      return sendJson(res, 200, { stopped: true, pending: state.pending, editable: false, message_id: null, conversation_id: 42 })
    }

    // Static dist serving with SPA fallback
    const safePath = path === '/' ? '/index.html' : path
    let filePath = join(distDir, safePath)
    try {
      const s = await stat(filePath)
      if (!s.isFile()) filePath = join(distDir, 'index.html')
    } catch {
      filePath = join(distDir, 'index.html')
    }
    const content = await readFile(filePath)
    res.writeHead(200, { 'Content-Type': MIME[extname(filePath)] || 'application/octet-stream' })
    res.end(content)
  } catch (err) {
    res.writeHead(500, { 'Content-Type': 'text/plain' })
    res.end(String(err))
  }
})

await new Promise((resolveListen) => server.listen(0, '127.0.0.1', resolveListen))
const address = server.address()
assert.ok(address && typeof address === 'object')
const base = new URL(`http://127.0.0.1:${address.port}`)

if (screenshotDir) {
  await mkdir(screenshotDir, { recursive: true })
}

async function shot(page, name) {
  if (screenshotDir) {
    await page.screenshot({ path: join(screenshotDir, `${name}.png`), animations: 'disabled' })
  }
}

const browser = await chromium.launch({ channel: 'chrome', args: ['--disable-background-networking'] })

async function openStudentPage(viewport, hasTouch = false, restrictExitStorage = false) {
  const context = await browser.newContext({ baseURL: base.href, viewport, hasTouch, serviceWorkers: 'block' })
  await context.addInitScript((restrict) => {
    if (restrict) {
      const setItem = Storage.prototype.setItem
      Storage.prototype.setItem = function (key, value) {
        if (key.startsWith('studyagent:teach-back-exit:')) throw new DOMException('Fixture storage disabled', 'SecurityError')
        return setItem.call(this, key, value)
      }
    }
    if (localStorage.getItem('studyagent-login-generation')) return
    localStorage.setItem('studyagent-access-token', 'synthetic-student-token')
    localStorage.setItem('studyagent-login-generation', 'gen-tb-demo')
    localStorage.setItem('studyagent:last-conversation:v1:101', '42')
  }, restrictExitStorage)
  await context.route('**/*', (route) => (
    new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort()
  ))
  const page = await context.newPage()
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(new URL('/student', base).href)
  await expect(page.getByText('想一想：小球离开手之后')).toBeVisible()
  return { context, page, errors }
}

const ordinaryBox = page => page.getByRole('textbox', { name: '输入你的问题或当前思路' })
const lectureBox = page => page.getByRole('textbox', { name: '讲给 AI 听的这一步说明' })
const sendQuestion = page => page.getByRole('button', { name: '发送问题' })
const checkExitStatus = page => page.getByRole('button', { name: '查看最新状态', exact: true })
const retryExit = page => page.getByRole('button', { name: '重试退出', exact: true })
const exitStatus = page => page.locator('#teach-back-exit-status')
const noAutoPost = () => assert.equal(state.ordinaryPostCount, 0)
const exitPost = request => request.method() === 'POST' && request.postDataJSON()?.action === 'exit'
const stopDelete = request => request.method() === 'DELETE'
const lectureDraft = '合力和加速度的方向一致。'
const ordinaryDraftText = '普通草稿：我想核对另一个条件。'

async function holdExitRequest(page, pattern, match) {
  let entered, release
  const intercepted = new Promise(resolve => { entered = resolve })
  const wait = new Promise(resolve => { release = resolve })
  await page.route(pattern, async (route) => {
    if (!match(route.request())) return route.fallback()
    entered()
    const outcome = await wait
    await (outcome === 'abort' ? route.abort('failed') : route.continue()).catch(() => {})
  }, { times: 1 })
  return { intercepted, release }
}

async function startExitScenario(page, { generating = false, touch = false } = {}) {
  const press = async locator => touch ? locator.tap() : locator.click()
  await press(page.getByRole('button', { name: '换我来讲' }))
  await press(page.getByRole('group', { name: '选择要讲的一步' }).getByRole('button', { name: /^为什么能这样判断/ }))
  await expect(lectureBox(page)).toBeVisible()
  await lectureBox(page).fill(lectureDraft)
  if (generating) {
    state.nextStreamBehavior = 'hold_for_mid_exit'
    await press(page.getByRole('button', { name: '讲给 AI 听' }))
    await expect.poll(() => state.pending).toBe(true)
  }
  return press
}

async function assertEditingDuringExit(page, draft, screenshotName, { canSend = false } = {}) {
  await expect(lectureBox(page)).toHaveCount(0)
  await expect(ordinaryBox(page)).toBeEditable()
  await expect(ordinaryBox(page)).toHaveValue(draft)
  if (canSend) {
    await expect(sendQuestion(page)).toBeEnabled()
  } else {
    await expect(sendQuestion(page)).toBeDisabled()
  }
  await expect(exitStatus(page)).toBeVisible()
  for (const locator of [ordinaryBox(page), sendQuestion(page), exitStatus(page)]) {
    const box = await locator.boundingBox()
    const viewport = page.viewportSize()
    assert.ok(box && box.x >= 0 && box.y >= 0 && box.x + box.width <= viewport.width + 1
      && box.y + box.height <= viewport.height + 1, `${screenshotName}: control is in viewport`)
  }
  await shot(page, screenshotName)
  const nextDraft = draft + ' edit'
  await ordinaryBox(page).focus()
  await ordinaryBox(page).press('End')
  await ordinaryBox(page).pressSequentially(' edit')
  await expect(ordinaryBox(page)).toHaveValue(nextDraft)
  noAutoPost()
  return nextDraft
}

function markExitConfirmed() {
  state.version += 1
  state.mode = 'ordinary'
  state.episodeId = null
  state.target = null
  state.anchorMessageId = null
  state.pending = false
  state.pendingRequestId = null
  state.pendingStatus = null
}

try {
  // ---- 1. Desktop full happy path + draft/model protection + done-only rendering ----
  state = createFixtureState()
  {
    const { context, page, errors } = await openStudentPage({ width: 1440, height: 900 })
    const ordinaryInput = page.getByRole('textbox', { name: '输入你的问题或当前思路' })
    const ordinaryDraft = '我的普通草稿：为什么加速度方向始终向下？'
    await ordinaryInput.fill(ordinaryDraft)

    await page.getByRole('button', { name: '回看本对话最近的题图' }).click()
    const imagePreview = page.getByRole('dialog', { name: '查看完整题图' })
    const previewImage = imagePreview.getByRole('img', { name: 'vertical-throw-diagram.png' })
    await expect(previewImage).toBeVisible()
    await expect.poll(() => previewImage.evaluate((image) => image.naturalWidth)).toBeGreaterThan(0)

    await previewImage.dispatchEvent('error')
    const retryImage = imagePreview.getByRole('button', { name: '重试加载' })
    const attachmentEndpoint = '**/api/chat/attachments/501'
    await page.route(attachmentEndpoint, (route) => route.fulfill({ status: 503 }), { times: 1 })
    const failedRetry = page.waitForResponse(attachmentEndpoint, { timeout: 5000 })
    await retryImage.click()
    assert.equal((await failedRetry).status(), 503)
    await expect(retryImage).toBeVisible()
    const successfulRetry = page.waitForResponse(attachmentEndpoint, { timeout: 5000 })
    await retryImage.click()
    assert.ok((await successfulRetry).ok())
    await expect.poll(() => previewImage.evaluate((image) => image.naturalWidth)).toBeGreaterThan(0)

    await imagePreview.getByRole('button', { name: '关闭题图' }).click()
    await expect(ordinaryInput).toHaveValue(ordinaryDraft)
    noAutoPost()

    // Pick explicit model to verify it is preserved through teach-back
    const modelTrigger = page.getByRole('button', { name: /^答疑模型/ })
    await expect(modelTrigger).toContainText('5 / 5 次')
    await modelTrigger.click()
    await page.getByRole('dialog', { name: '选择答疑模型' }).getByRole('button', { name: /^物理答疑模型/ }).click()
    await expect(modelTrigger).toContainText('物理答疑模型')
    await expect(modelTrigger).not.toContainText('（默认）')

    const trigger = page.getByRole('button', { name: '换我来讲' })
    await expect(trigger).toBeVisible()
    await trigger.click()

    const reasonBtn = page.getByRole('button', { name: /为什么能这样判断/ })
    await expect(reasonBtn).toBeVisible()
    await expect(reasonBtn).toBeFocused()
    await expect(page.getByRole('button', { name: /图里哪条信息有用/ })).toBeVisible()
    await shot(page, '01-desktop-target-picker')

    // Escape closes picker and restores focus with zero start calls
    await page.keyboard.press('Escape')
    await expect(reasonBtn).toBeHidden()
    await expect(trigger).toBeFocused()
    assert.equal(state.teachBackControlCalls.length, 0)

    // Start teach-back
    await trigger.click()
    await reasonBtn.click()
    await expect(page.getByText('你在讲 · 为什么能这样判断')).toBeVisible()
    await expect(page.getByText('我来听。你先讲，讲到这一步就好。')).toBeVisible()
    const tbInput = page.getByRole('textbox', { name: '讲给 AI 听的这一步说明' })
    await expect(tbInput).toBeFocused()

    // Turn 1: probe response, assert forbidden chunk/reasoning never appear
    state.nextStreamBehavior = 'turn1'
    await tbInput.fill('到顶时速度为零，所以这时候没有力。')
    await page.getByRole('button', { name: '讲给 AI 听' }).click()
    await expect(page.getByText('从这一刻的速度，你怎么判断还有没有物体在对它施力？', { exact: true })).toBeVisible()
    await expect(page.getByText('LEAKED_INTERNAL_JSON')).toHaveCount(0)
    await expect(page.getByText('LEAKED_INTERNAL_REASONING')).toHaveCount(0)
    await expect(modelTrigger).toContainText('4 / 5 次')
    await shot(page, '02-desktop-active-waiting')

    // Verify JSON payload contract
    assert.equal(state.teachBackStreamCalls.length, 1)
    assert.equal(state.teachBackStreamCalls[0].llm_model, 'demo-physics')
    assert.equal(state.teachBackStreamCalls[0].explicit_model, true)
    assert.equal(state.teachBackStreamCalls[0].deep_reasoning, false)
    assert.equal('role_id' in state.teachBackStreamCalls[0], false)

    // Turn 2: close and return to ordinary with draft & model preserved
    state.nextStreamBehavior = 'turn2_close'
    await tbInput.fill('我刚才把两件事混了。球离手后，地球还在吸引它，速度那一瞬变成零并不会让这种作用消失。')
    await page.getByRole('button', { name: '讲给 AI 听' }).click()
    await expect(page.getByText('我听懂了，你把这一刻的运动和受力的依据分开了。', { exact: true })).toBeVisible()
    await expect(ordinaryInput).toBeVisible()
    await expect(ordinaryInput).toHaveValue(ordinaryDraft)
    await expect(modelTrigger).toContainText('3 / 5 次')
    await expect(page.locator('.message-row')).toHaveCount(2, 'ordinary messages must remain untouched')
    await shot(page, '03-desktop-completed-ordinary-restored')

    // ---- 2. Stuck exit + carry-over preview + append + undo + zero auto-send ----
    await page.getByRole('button', { name: '换我来讲' }).click()
    await page.getByRole('button', { name: /这个关系为什么能用/ }).click()
    await tbInput.fill('合力等于质量乘加速度')
    await page.getByRole('button', { name: '我也卡住了' }).click()
    await expect(page.getByText('上一问还在。可以接着问，也可以把刚才没讲明白的地方带过去。')).toBeVisible()
    await shot(page, '04-desktop-stuck-carryover')
    assert.equal(state.ordinaryPostCount, 0, 'stuck exit must never auto-send')
    await page.getByRole('button', { name: '带上刚才的卡点' }).click()
    await expect(ordinaryInput).toHaveValue(/我的普通草稿：为什么加速度方向始终向下？[\s\S]*合力等于质量乘加速度/)
    assert.equal(state.ordinaryPostCount, 0, 'carry-over must never auto-send')
    await page.getByRole('button', { name: '撤回带入' }).click()
    await expect(ordinaryInput).toHaveValue(ordinaryDraft)

    // ---- 3. Retryable error -> explicit retry-check + retry_of ----
    await page.getByRole('button', { name: '换我来讲' }).click()
    await page.getByRole('group', { name: '选择要讲的一步' }).getByRole('button', { name: /^为什么能这样判断/ }).click()
    state.nextStreamBehavior = 'retryable_error'
    await tbInput.fill('地球一直在对球施加重力。')
    await page.getByRole('button', { name: '讲给 AI 听' }).click()
    const retryBtn = page.getByRole('button', { name: '重试本次讲解' })
    await expect(retryBtn).toBeVisible()
    await expect(tbInput).toHaveValue('地球一直在对球施加重力。')
    await retryBtn.click()
    await expect(ordinaryInput).toBeVisible()
    assert.equal(state.retryCheckCalls.length, 1)
    assert.equal(state.retryCheckCalls[0].body.kind, 'teach_back')
    const lastStreamCall = state.teachBackStreamCalls.at(-1)
    assert.ok(lastStreamCall.retry_of, 'explicit retry must send retry_of')
    assert.notEqual(lastStreamCall.request_id, lastStreamCall.retry_of, 'explicit retry must use a fresh request_id')

    // ---- 4. Mid-generation exit cancels and discards late frame ----
    await page.getByRole('button', { name: '换我来讲' }).click()
    await page.getByRole('group', { name: '选择要讲的一步' }).getByRole('button', { name: /^为什么能这样判断/ }).click()
    state.nextStreamBehavior = 'hold_for_mid_exit'
    await tbInput.fill('球只受重力作用。')
    await page.getByRole('button', { name: '讲给 AI 听' }).click()
    await expect(page.getByText('我在听').first()).toBeVisible()
    const deleteWait = page.waitForResponse((resp) => resp.request().method() === 'DELETE' && resp.url().includes('/api/chat/requests/'))
    await page.getByRole('button', { name: '我也卡住了' }).click()
    await expect(ordinaryInput).toBeVisible()
    await deleteWait
    await expect(page.locator('.teach-back-banner--stopping')).toBeHidden()
    await expect(page.getByText('LATE_FRAME_SHOULD_BE_DROPPED')).toHaveCount(0)
    assert.ok(state.deleteRequestCalls.length >= 1, 'mid-generation exit must send DELETE /api/chat/requests/{id}')

    assert.deepEqual(errors, [])
    await context.close()
  }

  // ---- 5. Feature disabled -> entry hidden, existing turns remain read-only ----
  state.available = false
  state.mode = 'ordinary'
  {
    const { context, page, errors } = await openStudentPage({ width: 1440, height: 900 })
    await expect(page.getByRole('button', { name: '换我来讲' })).toHaveCount(0)
    const toggle = page.getByRole('button', { name: /这一步已讲完/ }).first()
    await expect(toggle).toBeVisible()
    await toggle.click()
    await expect(page.getByText('我听懂了，你把这一刻的运动和受力的依据分开了。', { exact: true }).first()).toBeVisible()
    assert.deepEqual(errors, [])
    await context.close()
  }

  // ---- 6. Old backend without teach_back field -> zero entry, zero teach-back requests ----
  state = createFixtureState()
  state.omitTeachBackField = true
  {
    const { context, page, errors } = await openStudentPage({ width: 1440, height: 900 })
    await expect(page.getByRole('button', { name: '换我来讲' })).toHaveCount(0)
    assert.equal(state.teachBackControlCalls.length, 0)
    assert.equal(state.teachBackStreamCalls.length, 0)
    assert.deepEqual(errors, [])
    await context.close()
  }

  // ---- 7. Tablet landscape (1024x600, 720x405) & Narrow mobile (390x844) ----
  for (const [label, viewport] of [
    ['tablet-1024x600', { width: 1024, height: 600 }],
    ['tablet-720x405', { width: 720, height: 405 }],
    ['mobile-390x844', { width: 390, height: 844 }],
  ]) {
    state = createFixtureState()
    const { context, page, errors } = await openStudentPage(viewport, true)
    const trigger = page.getByRole('button', { name: '换我来讲' })
    const triggerBox = await trigger.boundingBox()
    assert.ok(triggerBox && triggerBox.height >= 44, `${label}: trigger height >= 44px`)
    await trigger.tap()
    const reasonBtn = page.getByRole('button', { name: /为什么能这样判断/ })
    const reasonBox = await reasonBtn.boundingBox()
    assert.ok(reasonBox && reasonBox.height >= 44, `${label}: target button height >= 44px`)
    if (label === 'tablet-1024x600') {
      await shot(page, '05-tablet-1024x600-picker')
    }
    await reasonBtn.tap()
    const tbInput = page.getByRole('textbox', { name: '讲给 AI 听的这一步说明' })
    const exitBtn = page.getByRole('button', { name: '我也卡住了' })
    const sendBtn = page.getByRole('button', { name: '讲给 AI 听' })
    await expect(tbInput).toBeVisible()
    await expect(exitBtn).toBeVisible()
    await expect(sendBtn).toBeVisible()
    const exitBox = await exitBtn.boundingBox()
    const minFooterHeight = viewport.height <= 420 ? 30 : 44
    assert.ok(exitBox && exitBox.height >= minFooterHeight, `${label}: exit button height >= ${minFooterHeight}px`)

    state.nextStreamBehavior = 'turn1'
    await tbInput.fill('到顶速度为零，所以不受力。')
    await sendBtn.tap()
    await expect(page.getByText('从这一刻的速度，你怎么判断还有没有物体在对它施力？', { exact: true })).toBeVisible()

    const noHorizontalOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)
    assert.equal(noHorizontalOverflow, true, `${label}: no horizontal overflow`)

    if (label === 'tablet-1024x600') await shot(page, '06-tablet-1024x600-active')
    if (label === 'tablet-720x405') await shot(page, '07-tablet-720x405-active')
    if (label === 'mobile-390x844') await shot(page, '08-mobile-390x844-active')

    assert.deepEqual(errors, [])
    await context.close()
  }

  // Delayed idle control: move focus and permit edits before the POST is released.
  state = createFixtureState()
  {
    const { context, page, errors } = await openStudentPage({ width: 1440, height: 900 })
    await ordinaryBox(page).fill(ordinaryDraftText)
    const press = await startExitScenario(page)
    const gate = await holdExitRequest(page, '**/api/chat/42/teach-back', exitPost)
    await press(page.getByRole('button', { name: '返回普通答疑', exact: true }))
    await gate.intercepted
    await expect(ordinaryBox(page)).toBeFocused()
    const latestDraft = await assertEditingDuringExit(page, ordinaryDraftText, '09-desktop-exit-post-delayed')
    gate.release()
    await expect(sendQuestion(page)).toBeEnabled()
    await expect(ordinaryBox(page)).toHaveValue(latestDraft)
    noAutoPost()
    assert.equal(state.teachBackStreamCalls.length, 0)
    assert.deepEqual(errors, [])
    await context.close()
    console.log('PASS delayed exit POST: immediate editable composer, draft retained, manual-send gate')
  }

  // Aborted DELETE, old active GET/SSE, reload, and explicit retry with failed exit POST.
  state = createFixtureState()
  {
    const { context, page, errors } = await openStudentPage({ width: 1024, height: 600 }, true)
    const model = page.getByRole('button', { name: /^答疑模型/ })
    await model.tap()
    await page.getByRole('dialog', { name: '选择答疑模型' }).getByRole('button', { name: /^深度推理模型/ }).tap()
    await ordinaryBox(page).fill(ordinaryDraftText)
    const png = await page.evaluate(() => {
      const canvas = document.createElement('canvas')
      canvas.width = 480
      canvas.height = 320
      const drawing = canvas.getContext('2d')
      drawing.fillStyle = '#fff'
      drawing.fillRect(0, 0, canvas.width, canvas.height)
      drawing.fillStyle = '#111'
      drawing.fillText('Synthetic attachment', 40, 100)
      return canvas.toDataURL()
    })
    await page.locator('input[type=file]').first().setInputFiles({
      name: 'exit-fixture.png', mimeType: 'image/png', buffer: Buffer.from(png.split(',')[1], 'base64'),
    })
    await page.getByRole('button', { name: '使用原图' }).tap()
    const image = page.getByRole('button', { name: '预览待发送题图' })
    await expect(image).toBeVisible()
    await expect(page.getByRole('button', { name: '回看本对话最近的题图' })).toHaveCount(0)
    const press = await startExitScenario(page, { generating: true, touch: true })
    const gate = await holdExitRequest(page, '**/api/chat/requests/*', stopDelete)
    await press(page.getByRole('button', { name: '返回普通答疑', exact: true }))
    await gate.intercepted
    await expect(image).toBeVisible()
    await expect(model).toContainText('深度推理模型')
    await expect(model).not.toContainText('（默认）')
    const latestDraft = await assertEditingDuringExit(page, ordinaryDraftText, '10-tablet-exit-delete-delayed')
    state.holdStreamResolve()
    gate.release('abort')
    await expect(checkExitStatus(page)).toBeVisible()
    await press(checkExitStatus(page))
    await expect(checkExitStatus(page)).toBeVisible()
    await expect(ordinaryBox(page)).toHaveValue(latestDraft)
    await expect(ordinaryBox(page)).toBeEditable()
    await expect(image).toBeVisible()
    await expect(page.getByText('LATE_FRAME_SHOULD_BE_DROPPED')).toHaveCount(0)
    assert.equal(state.deleteRequestCalls.length, 0)
    assert.equal(state.teachBackControlCalls.length, 1)
    await shot(page, '11-tablet-exit-delete-aborted')
    await page.reload()
    await expect(ordinaryBox(page)).toHaveValue(latestDraft)
    await expect(ordinaryBox(page)).toBeEditable()
    await expect(sendQuestion(page)).toBeDisabled()
    await expect(page.getByText('原题图未能恢复，请重新选图。')).toBeVisible()
    await expect(model).toContainText('深度推理模型')
    await expect(lectureBox(page)).toHaveCount(0)
    assert.equal(state.teachBackStreamCalls.length, 1)
    const exitGate = await holdExitRequest(page, '**/api/chat/42/teach-back', exitPost)
    await retryExit(page).tap()
    await exitGate.intercepted
    await expect(ordinaryBox(page)).toBeEditable()
    await expect(ordinaryBox(page)).toHaveValue(latestDraft)
    exitGate.release('abort')
    await expect(retryExit(page)).toBeVisible()
    await retryExit(page).tap()
    await expect(exitStatus(page)).toHaveCount(0)
    await page.getByRole('button', { name: '移除原题图' }).tap()
    await expect(sendQuestion(page)).toBeEnabled()
    noAutoPost()
    assert.equal(state.deleteRequestCalls.length, 1)
    assert.equal(state.teachBackControlCalls.at(-1).action, 'exit')
    assert.deepEqual(errors, [])
    await context.close()
    console.log('PASS 1024×600: slow and disconnected DELETE, late SSE, old GET, reload, failed POST and explicit retry, image and model')
  }

  // An authoritative ordinary summary unlocks explicit sends while the old request is still unsettled.
  state = createFixtureState()
  state.stopLeavesUnsettled = true
  {
    const { context, page, errors } = await openStudentPage({ width: 720, height: 405 }, true)
    await ordinaryBox(page).fill(ordinaryDraftText)
    const press = await startExitScenario(page, { generating: true, touch: true })
    await press(page.getByRole('button', { name: '我也卡住了', exact: true }))
    await expect(exitStatus(page)).toContainText('讲解已停止，计量待核')
    const latestDraft = await assertEditingDuringExit(page, ordinaryDraftText, '12-tablet-short-exit-unsettled', { canSend: true })
    await expect(retryExit(page)).toHaveCount(0)
    await press(checkExitStatus(page))
    await expect(exitStatus(page)).toContainText('计量待核')
    await page.reload()
    await expect(exitStatus(page)).toContainText('计量待核')
    await expect(ordinaryBox(page)).toHaveValue(latestDraft)
    await expect(sendQuestion(page)).toBeEnabled()
    assert.equal(state.deleteRequestCalls.length, 1)
    assert.equal(state.teachBackStreamCalls.length, 1)
    await page.evaluate(() => window.dispatchEvent(new Event('online')))
    await expect(sendQuestion(page)).toBeEnabled()
    await expect(ordinaryBox(page)).toHaveValue(latestDraft)
    noAutoPost()
    await shot(page, '13-tablet-short-exit-confirmed')
    state.ordinaryAllowed = true
    await sendQuestion(page).tap()
    await expect(page.getByText('你想先核对哪个条件？', { exact: true })).toBeVisible()
    assert.equal(state.ordinaryPostCount, 1)
    assert.equal(state.ordinaryPosts[0].message, latestDraft)
    assert.equal(state.teachBackStreamCalls.length, 1)
    assert.deepEqual(errors, [])
    await context.close()
    console.log('PASS 720×405: stopped plus unsettled, reload, read-only reconnect, exactly one student-triggered ordinary POST')
  }

  // A legacy server may expose the old active episode even when the feature is disabled.
  state = createFixtureState()
  {
    const { context, page, errors } = await openStudentPage({ width: 390, height: 844 }, true)
    await ordinaryBox(page).fill(ordinaryDraftText)
    await startExitScenario(page, { touch: true })
    const oldEpisode = state.episodeId
    const historyContent = '已经确认过的历史讲解。'
    state.turns.push({
      request_id: 'saved-approved-turn', episode_id: 'historic-episode', anchor_message_id: 91,
      target: 'reason', status: 'completed', message: '这是之前讲解过的内容。', content: historyContent, explained: true,
    })
    state.available = false
    await page.evaluate(() => window.dispatchEvent(new Event('studyagent:visible')))
    await expect(exitStatus(page)).toContainText('讲解已关闭')
    const latestDraft = await assertEditingDuringExit(page, ordinaryDraftText, '14-mobile-disabled-old-episode')
    await page.getByRole('button', { name: /这一步已讲完/ }).tap()
    await expect(page.getByText(historyContent, { exact: true })).toBeVisible()
    state.available = true
    assert.equal(state.episodeId, oldEpisode)
    await page.reload()
    await expect(lectureBox(page)).toHaveCount(0)
    await expect(ordinaryBox(page)).toHaveValue(latestDraft)
    await expect(sendQuestion(page)).toBeDisabled()
    assert.equal(state.teachBackControlCalls.length, 1)
    // An unrelated active episode is never touched by the old exit pointer.
    state.episodeId = 'new-episode-from-another-tab'
    state.version += 1
    await retryExit(page).tap()
    await expect(retryExit(page)).toBeVisible()
    assert.equal(state.teachBackControlCalls.length, 1)
    assert.equal(state.deleteRequestCalls.length, 0)
    await expect(sendQuestion(page)).toBeDisabled()
    markExitConfirmed()
    state.resolved = true
    await checkExitStatus(page).tap()
    await expect(exitStatus(page)).toHaveCount(0)
    await expect(ordinaryBox(page)).toBeDisabled()
    await expect(sendQuestion(page)).toBeDisabled()
    await expect(page.getByRole('button', { name: '换我来讲' })).toHaveCount(0)
    noAutoPost()
    assert.equal(state.teachBackStreamCalls.length, 0)
    assert.deepEqual(errors, [])
    await context.close()
    console.log('PASS 390×844: disabled/reenabled old episode, history, different-episode action rejected, resolved lock')
  }

  // Delayed status from an old question or login cannot attach to the new composer.
  state = createFixtureState()
  {
    const { context, page, errors } = await openStudentPage({ width: 1440, height: 900 })
    await ordinaryBox(page).fill(ordinaryDraftText)
    await startExitScenario(page, { generating: true })
    const deleteGate = await holdExitRequest(page, '**/api/chat/requests/*', stopDelete)
    await page.getByRole('button', { name: '返回普通答疑', exact: true }).click()
    await deleteGate.intercepted
    deleteGate.release('abort')
    await expect(checkExitStatus(page)).toBeVisible()
    const historyGate = await holdExitRequest(page, '**/api/chat/history/42', () => true)
    await checkExitStatus(page).click()
    await historyGate.intercepted
    await page.getByRole('button', { name: '新问题', exact: true }).click()
    await expect(page.getByRole('button', { name: '回看本对话最近的题图' })).toHaveCount(0)
    await ordinaryBox(page).fill('这个新问题的独立草稿。')
    historyGate.release()
    await expect(exitStatus(page)).toHaveCount(0)
    await expect(ordinaryBox(page)).toHaveValue('这个新问题的独立草稿。')
    await expect(sendQuestion(page)).toBeEnabled()
    await page.getByRole('button', { name: '对话历史', exact: true }).click()
    await page.getByRole('button', { name: /竖直上抛最高点受力分析/ }).first().click()
    await expect(ordinaryBox(page)).toHaveValue(ordinaryDraftText)
    await expect(sendQuestion(page)).toBeDisabled()
    await expect(lectureBox(page)).toHaveCount(0)
    state.archived = true
    await checkExitStatus(page).click()
    await expect(ordinaryBox(page)).toBeDisabled()
    await expect(retryExit(page)).toHaveCount(0)
    state.archived = false
    await checkExitStatus(page).click()
    await expect(retryExit(page)).toBeVisible()

    const accountGate = await holdExitRequest(page, '**/api/chat/requests/*', stopDelete)
    await retryExit(page).click()
    await accountGate.intercepted
    const otherTab = await context.newPage()
    await otherTab.goto(new URL('/login', base).href)
    await otherTab.evaluate(() => {
      localStorage.setItem('studyagent-access-token', 'synthetic-student-beta')
      localStorage.setItem('studyagent-login-generation', 'switch:gen-tb-beta')
    })
    await page.waitForURL('**/login')
    accountGate.release()
    await expect(page.getByText(ordinaryDraftText, { exact: true })).toHaveCount(0)
    const exitKeys = await page.evaluate(() => Object.keys(sessionStorage).filter(key => key.startsWith('studyagent:teach-back-exit:')))
    assert.deepEqual(exitKeys, [])
    await otherTab.goto(new URL('/student', base).href)
    await expect(ordinaryBox(otherTab)).toBeEditable()
    await expect(ordinaryBox(otherTab)).toHaveValue('')
    await expect(exitStatus(otherTab)).toHaveCount(0)
    assert.equal(state.teachBackControlCalls.length, 1)
    assert.equal(state.teachBackStreamCalls.length, 1)
    noAutoPost()
    assert.deepEqual(errors, [])
    await context.close()
    console.log('PASS same-account new question, archive lock and cross-tab account switch during recovery')
  }

  state = createFixtureState()
  {
    const { context, page, errors } = await openStudentPage({ width: 1440, height: 900 }, false, true)
    await ordinaryBox(page).fill(ordinaryDraftText)
    await startExitScenario(page)
    const gate = await holdExitRequest(page, '**/api/chat/42/teach-back', exitPost)
    await page.getByRole('button', { name: '我也卡住了', exact: true }).click()
    await gate.intercepted
    gate.release('abort')
    await expect(exitStatus(page)).toContainText('退出状态仅保留在当前页面')
    await expect(ordinaryBox(page)).toBeEditable()
    await expect(ordinaryBox(page)).toHaveValue(ordinaryDraftText)
    await expect(sendQuestion(page)).toBeDisabled()
    markExitConfirmed()
    state.subjectsEnabled = false
    const subjects = page.waitForResponse(response => response.url().endsWith('/api/chat/subjects'))
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
    await subjects
    await checkExitStatus(page).click()
    await expect(exitStatus(page)).toHaveCount(0)
    await expect(ordinaryBox(page)).toBeDisabled()
    await expect(sendQuestion(page)).toBeDisabled()
    assert.equal(state.teachBackControlCalls.length, 1)
    noAutoPost()
    assert.deepEqual(errors, [])
    await context.close()
    console.log('PASS restricted exit storage fallback and original no-subject lock')
  }

  console.log('PASS teachBack.browser.mjs (desktop, retry, mid-exit, disabled, legacy, tablet 1024x600, tablet 720x405, mobile 390x844)')
} finally {
  await browser.close()
  server.close()
}
