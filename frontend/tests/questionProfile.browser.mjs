import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { mkdir, readFile } from 'node:fs/promises'
import { extname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const playwrightPath = process.env.PLAYWRIGHT_MODULE || '/Users/binyu/.local/opt/node-v22.22.2-darwin-arm64/lib/node_modules/playwright/test.mjs'
const { chromium, expect } = await import(playwrightPath)

const testDir = fileURLToPath(new URL('.', import.meta.url))
const distDir = resolve(testDir, '../dist')
const screenshotDir = process.env.QP_SCREENSHOTS || ''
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

function createInitialState() {
  return {
    user: {
      id: 1001,
      username: 'stu_pilot_a',
      full_name: '林同学',
      role: 'student',
      must_change_password: false,
      must_accept_user_notice: false,
    },
    // Exact b0dc54c preference_payload contract
    preferences: {
      record_enabled: false,
      teacher_share_enabled: false,
      history_enabled: false,
      pilot_available: true,
      available_subjects: ['物理', '语文'],
      share_scope: [],
      generation: 0,
      revision: 0,
      notice_version: 'question-profile-p1',
      updated_at: null,
    },
    failNextPatch409: false,
    failNextChatStreamRetryable: false,
    // Exact b0dc54c summarize_row contract (Chinese actions, no raw transcript copies)
    evidenceBySubject: {
      物理: [
        {
          id: 501,
          occurred_at: '2026-12-26T09:10:00+00:00',
          task_label: '已识别题目',
          actions: ['核验判断', '追问原因或依据'],
          source_status: 'self_explicit',
          uptake_status: 'apply',
          revision: 1,
          correction_code: null,
          conversation_id: 42,
          user_message_id: 401,
        },
        {
          id: 502,
          occurred_at: '2026-12-25T11:20:00+00:00',
          task_label: '题目关系待确认',
          actions: [],
          source_status: 'student_typed_source_unknown',
          uptake_status: 'unknown',
          revision: 1,
          correction_code: null,
          conversation_id: 42,
          user_message_id: 403,
        },
        {
          id: 503,
          occurred_at: '2026-12-24T08:15:00+00:00',
          task_label: '已识别题目',
          actions: ['对照方法或说法'],
          source_status: 'self_explicit',
          uptake_status: 'extend_or_correct',
          revision: 1,
          correction_code: null,
          conversation_id: 42,
          user_message_id: 400,
        },
      ],
      语文: [
        {
          id: 601,
          occurred_at: '2026-12-26T07:45:00+00:00',
          task_label: '题目关系待确认',
          actions: ['对照方法或说法', '解读或评价'],
          source_status: 'assistant_option',
          uptake_status: 'acknowledge_only',
          revision: 1,
          correction_code: null,
          conversation_id: 43,
          user_message_id: 410,
        },
      ],
    },
    apiLog: [],
    chatPosts: [],
  }
}

let state = createInitialState()

function parseIfMatch(header) {
  if (!header) return null
  let value = String(header).trim()
  if (value.startsWith('"') && value.endsWith('"')) value = value.slice(1, -1)
  if (!/^\d+$/.test(value)) return NaN
  return Number(value)
}

function buildSummary(subject) {
  if (!state.preferences.record_enabled || !state.preferences.pilot_available) {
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
  const items = state.evidenceBySubject[subject] || []
  if (!items.length) {
    return {
      status: 'no_evidence',
      window_days: 28,
      distinct_tasks: 0,
      known_tasks: 0,
      observations: [],
      coverage_truncated: false,
      records_may_be_incomplete: true,
      updated_at: null,
    }
  }
  if (subject === '语文') {
    return {
      status: 'collecting',
      window_days: 28,
      distinct_tasks: 1,
      known_tasks: 1,
      observations: [],
      coverage_truncated: false,
      records_may_be_incomplete: true,
      updated_at: '2026-12-26T07:45:00+00:00',
    }
  }
  const corrected501 = items.find((i) => i.id === 501)?.correction_code
  if (corrected501) {
    return {
      status: 'collecting',
      window_days: 28,
      distinct_tasks: 2,
      known_tasks: 1,
      observations: [],
      coverage_truncated: false,
      records_may_be_incomplete: true,
      updated_at: '2026-12-26T09:12:00+00:00',
    }
  }
  return {
    status: 'ready',
    window_days: 28,
    distinct_tasks: 4,
    known_tasks: 3,
    observations: [
      {
        action: 'explain',
        description: '近四周物理，3道可核对的题中，有2道出现过「追问原因或依据」。',
        source_count: 3,
        supporting_tasks: 2,
        after_hint: null,
        evidence_ids: [501, 503],
        comparison: {
          previous: { known_tasks: 3, supporting_tasks: 1 },
          recent: { known_tasks: 3, supporting_tasks: 2 },
        },
      },
      {
        action: 'verify',
        description: '近四周物理，3道可核对的题中，有2道出现过「核验判断」。',
        source_count: 3,
        supporting_tasks: 2,
        after_hint: true,
        evidence_ids: [501],
      },
    ],
    coverage_truncated: false,
    records_may_be_incomplete: true,
    updated_at: '2026-12-26T09:12:00+00:00',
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
    state.apiLog.push({ method: req.method, path: pathname + url.search, ifMatch: req.headers['if-match'] || null })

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
        total_points: 180,
        level: 3,
        next_level_points: 250,
        current_streak_days: 4,
        longest_streak_days: 6,
        badges: ['追问能手', '独立推导'],
        counters: {},
        has_unread_praise: false,
      })
    }
    if (pathname === '/api/incentive/me/report') {
      return sendJson(200, {
        period: 'week',
        event_counts: { followup_answered: 8 },
        subject_points: { 物理: 120, 语文: 60 },
        daily_points: [
          { date: '2026-12-23', points: 30 },
          { date: '2026-12-24', points: 45 },
          { date: '2026-12-25', points: 50 },
          { date: '2026-12-26', points: 55 },
        ],
        followup_rate: 0.8,
        early_resolve_rate: 0.75,
        narrative: '本周保持了稳定的追问节奏，继续围绕关键条件梳理思路。',
      })
    }
    if (pathname === '/api/incentive/me/praises') {
      return sendJson(200, [
        { id: 1, teacher_name: '物理张老师', content: '能主动画出受力图再提问，很好！', points: 10, created_at: '2026-12-25T10:00:00Z' },
      ])
    }
    if (pathname === '/api/notifications/active') return sendJson(200, [])
    if (pathname === '/api/chat/subjects') {
      return sendJson(200, [
        { name: '物理', knowledge_base_available: true, question_bank_available: true },
        { name: '语文', knowledge_base_available: true, question_bank_available: false },
      ])
    }
    if (pathname === '/api/chat/models') {
      return sendJson(200, [
        {
          key: 'basic',
          name: '基础答疑',
          description: '合成测试模型',
          billing_mode: 'request_count',
          quota: { daily_request_limit: 5, remaining_requests: 5, quota_exhausted: false, message: '5 / 5 次' },
        },
      ])
    }
    if (pathname === '/api/chat/models/status') {
      return sendJson(200, [{ key: 'basic', status: 'available', message: '正常' }])
    }
    if (pathname === '/api/chat/roles') return sendJson(200, [])
    if (pathname === '/api/chat/history') {
      return sendJson(200, [
        {
          id: 42,
          subject: '物理',
          topic: '竖直上抛小球最高点速度与加速度',
          guidance_stage: 'scaffold_hint',
          resolved: false,
          is_archived: false,
          is_pinned: false,
          last_message_at: '2026-12-26T09:10:00Z',
        },
      ])
    }
    if (pathname === '/api/chat/history/42') {
      return sendJson(200, {
        id: 42,
        subject: '物理',
        topic: '竖直上抛小球最高点速度与加速度',
        guidance_stage: 'scaffold_hint',
        resolved: false,
        duration_seconds: 180,
        created_at: '2026-12-26T09:05:00Z',
        is_archived: false,
        is_pinned: false,
        last_message_at: '2026-12-26T09:10:00Z',
        messages: [
          { id: 400, role: 'user', content: '老师，竖直上抛小球到最高点呢？', delivery_status: 'completed' },
          { id: 4001, role: 'assistant', content: '你是想问最高点的速度、加速度，还是所受的力？', delivery_status: 'completed' },
          { id: 401, role: 'user', content: '速度是零，那加速度也该是零吗？我选向上为正，前面速度正、后面速度负。', delivery_status: 'completed' },
          {
            id: 402,
            role: 'assistant',
            content: '你已经注意到前后速度符号相反了。如果把比较的时间间隔缩短，速度变化的方向会怎样？',
            delivery_status: 'completed',
            suggested_replies: ['变化方向还是向下', '我再检查一下正方向规定'],
          },
        ],
      })
    }
    if (/^\/api\/chat\/requests\/[^/]+\/retry-check$/.test(pathname) && req.method === 'POST') {
      return sendJson(200, { user_message_id: 405 })
    }
    if ((pathname === '/api/chat/stream' || pathname === '/api/chat/stream/retry') && req.method === 'POST') {
      const form = await new Request(`http://127.0.0.1${pathname}`, {
        method: 'POST',
        headers: req.headers,
        body: rawBody,
      }).formData()
      const originRaw = form.get('question_input_origin')
      // Enforce strict b0dc54c QuestionInputOrigin schema (extra="forbid")
      if (originRaw !== null) {
        const parsed = JSON.parse(String(originRaw))
        const keys = Object.keys(parsed).sort()
        if (keys.join(',') !== 'assistant_message_id,option_index') {
          return sendJson(422, { detail: 'Invalid chat payload' })
        }
      }
      state.chatPosts.push({
        endpoint: pathname,
        message: form.get('message'),
        retry_of: form.get('retry_of'),
        question_input_origin: originRaw,
        history_opt_out: form.get('history_opt_out'),
      })
      res.writeHead(200, { 'Content-Type': 'text/event-stream; charset=utf-8' })
      if (state.failNextChatStreamRetryable) {
        state.failNextChatStreamRetryable = false
        res.end(
          'event: meta\ndata: {"conversation_id":42,"user_message_id":405,"guidance_stage":"scaffold_hint"}\n\n'
          + 'event: error\ndata: {"code":"upstream_busy","message":"答疑服务暂时繁忙，请稍后重试。","retry_allowed":true}\n\n',
        )
        return
      }
      res.end(
        'event: meta\ndata: {"conversation_id":42,"user_message_id":405,"guidance_stage":"scaffold_hint"}\n\n'
        + 'event: chunk\ndata: {"content":"很好，那你能把这一步写成加速度的定义式吗？"}\n\n'
        + 'event: done\ndata: {"message_id":406,"content":"很好，那你能把这一步写成加速度的定义式吗？","suggested_replies":["用Δv除以Δt看方向","再核对一下正方向"]}\n\n',
      )
      return
    }

    // Question Profile P1 endpoints (strict b0dc54c backend contract)
    if (pathname === '/api/question-profile/me/preferences' && req.method === 'GET') {
      if (state.user.role !== 'student') return sendJson(403, { detail: '仅限学生本人' })
      return sendJson(200, state.preferences, { ETag: `"${state.preferences.revision}"` })
    }
    if (pathname === '/api/question-profile/me/preferences' && req.method === 'PUT') {
      const expected = parseIfMatch(req.headers['if-match'])
      if (expected === null) return sendJson(428, { detail: '需要 If-Match 修订号' })
      if (Number.isNaN(expected)) return sendJson(422, { detail: '无效的 If-Match 修订号' })
      if (expected !== state.preferences.revision) return sendJson(409, { detail: '记录已更新，请刷新后重试' })

      const body = JSON.parse(rawBody.toString('utf8'))
      const allowedKeys = new Set(['record_enabled', 'teacher_share_enabled', 'history_enabled', 'notice_version'])
      for (const k of Object.keys(body)) {
        if (!allowedKeys.has(k)) return sendJson(422, { detail: '提问记录请求字段无效' })
      }
      if (body.notice_version !== undefined && body.notice_version !== null && body.notice_version !== 'question-profile-p1') {
        return sendJson(422, { detail: '提问记录请求字段无效' })
      }
      if (body.record_enabled && !state.preferences.pilot_available) {
        return sendJson(409, { detail: '当前没有开放提问记录试点' })
      }
      state.preferences = {
        ...state.preferences,
        record_enabled: Boolean(body.record_enabled),
        teacher_share_enabled: false,
        history_enabled: false,
        generation: state.preferences.generation + 1,
        revision: state.preferences.revision + 1,
        updated_at: new Date().toISOString(),
      }
      return sendJson(200, state.preferences, { ETag: `"${state.preferences.revision}"` })
    }
    if (pathname === '/api/question-profile/me' && req.method === 'GET') {
      const subject = url.searchParams.get('subject') || '物理'
      return sendJson(200, buildSummary(subject))
    }
    if (pathname === '/api/question-profile/me/evidence' && req.method === 'GET') {
      const subject = url.searchParams.get('subject') || '物理'
      const cursor = url.searchParams.get('cursor')
      const all = state.evidenceBySubject[subject] || []
      // Paginate 2 items on page 1 when > 2 items exist to verify next_cursor pagination without has_more
      if (subject === '物理' && all.length > 2 && !cursor) {
        return sendJson(200, { items: all.slice(0, 2), next_cursor: 'cursor-phy-p2' })
      }
      if (subject === '物理' && cursor === 'cursor-phy-p2') {
        return sendJson(200, { items: all.slice(2), next_cursor: null })
      }
      return sendJson(200, { items: all, next_cursor: null })
    }
    if (pathname.startsWith('/api/question-profile/me/evidence/') && req.method === 'PATCH') {
      const id = Number(pathname.split('/').pop())
      const expected = parseIfMatch(req.headers['if-match'])
      if (expected === null) return sendJson(428, { detail: '需要 If-Match 修订号' })
      if (Number.isNaN(expected)) return sendJson(422, { detail: '无效的 If-Match 修订号' })

      if (state.failNextPatch409) {
        state.failNextPatch409 = false
        for (const list of Object.values(state.evidenceBySubject)) {
          const hit = list.find((item) => item.id === id)
          if (hit) hit.revision += 1
        }
        return sendJson(409, { detail: '记录已更新，请刷新后重试' })
      }
      const body = JSON.parse(rawBody.toString('utf8'))
      const validReasons = new Set(['wrong_source', 'wrong_action', 'wrong_context'])
      if (body.action === 'correct') {
        if (!validReasons.has(body.reason_code)) return sendJson(422, { detail: '提问记录请求字段无效' })
      } else if (body.action === 'undo_correction') {
        if (body.reason_code !== undefined && body.reason_code !== null) {
          return sendJson(422, { detail: '纠错需要原因，撤销无需原因' })
        }
      } else {
        return sendJson(422, { detail: '提问记录请求字段无效' })
      }

      for (const list of Object.values(state.evidenceBySubject)) {
        const hit = list.find((item) => item.id === id)
        if (hit) {
          if (expected !== hit.revision) return sendJson(409, { detail: '记录已更新，请刷新后重试' })
          if (body.action === 'correct') {
            hit.correction_code = body.reason_code
            if (body.reason_code === 'wrong_source') hit.source_status = 'student_disputed'
          } else {
            hit.correction_code = null
            hit.source_status = 'self_explicit'
          }
          hit.revision += 1
          return sendJson(200, hit, { ETag: `"${hit.revision}"` })
        }
      }
      return sendJson(404, { detail: '记录不存在' })
    }
    if (pathname.startsWith('/api/question-profile/me/evidence/') && req.method === 'DELETE') {
      const id = Number(pathname.split('/').pop())
      const expected = parseIfMatch(req.headers['if-match'])
      if (expected === null) return sendJson(428, { detail: '需要 If-Match 修订号' })
      for (const subject of Object.keys(state.evidenceBySubject)) {
        const hit = state.evidenceBySubject[subject].find((item) => item.id === id)
        if (hit) {
          if (expected !== hit.revision) return sendJson(409, { detail: '记录已更新，请刷新后重试' })
          state.evidenceBySubject[subject] = state.evidenceBySubject[subject].filter((item) => item.id !== id)
          res.writeHead(204, { 'Cache-Control': 'no-store' })
          res.end()
          return
        }
      }
      return sendJson(404, { detail: '记录不存在' })
    }
    if (pathname === '/api/question-profile/me/evidence' && req.method === 'DELETE') {
      const expected = parseIfMatch(req.headers['if-match'])
      if (expected === null) return sendJson(428, { detail: '需要 If-Match 修订号' })
      if (expected !== state.preferences.revision) return sendJson(409, { detail: '记录已更新，请刷新后重试' })
      const scope = url.searchParams.get('scope')
      const subject = url.searchParams.get('subject')
      if (scope === 'all') {
        const genParam = url.searchParams.get('generation')
        if (genParam !== null && Number(genParam) !== state.preferences.generation) {
          return sendJson(409, { detail: 'generation mismatch' })
        }
        state.evidenceBySubject = { 物理: [], 语文: [] }
        state.preferences.generation += 1
        state.preferences.revision += 1
        res.writeHead(204, { 'Cache-Control': 'no-store', ETag: `"${state.preferences.revision}"` })
        res.end()
        return
      }
      if (subject) {
        state.evidenceBySubject[subject] = []
        state.preferences.revision += 1
        res.writeHead(204, { 'Cache-Control': 'no-store', ETag: `"${state.preferences.revision}"` })
        res.end()
        return
      }
      return sendJson(422, { detail: '必须指定一个学科或 scope=all' })
    }

    return sendJson(404, { detail: 'unmocked api: ' + pathname })
  }

  // Static SPA serving from frontend/dist
  const relPath = pathname === '/' ? 'index.html' : pathname.replace(/^\/+/, '')
  const candidate = resolve(distDir, relPath)
  try {
    if (candidate.startsWith(distDir)) {
      const content = await readFile(candidate)
      res.writeHead(200, { 'Content-Type': MIME[extname(candidate)] || 'application/octet-stream' })
      res.end(content)
      return
    }
  } catch {
    // SPA fallback
  }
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

async function openContext(viewport, hasTouch = false, token = 'synthetic-student-a') {
  const context = await browser.newContext({ baseURL: baseUrl, viewport, hasTouch, serviceWorkers: 'block' })
  await context.addInitScript((tok) => {
    localStorage.setItem('studyagent-access-token', tok)
    localStorage.setItem('studyagent-campus-sso-session', '1')
    localStorage.setItem('studyagent-sidebar-collapsed', '1')
  }, token)
  const page = await context.newPage()
  const errors = []
  page.on('pageerror', (err) => errors.push(err.message))
  return { context, page, errors }
}

async function assertNoHorizontalOverflow(page, label) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  assert.ok(overflow <= 2, `${label}: horizontal overflow detected (${overflow}px)`)
}

try {
  // 1. Desktop (1440x900): Default-off -> Opt-in -> Ready & next_cursor pagination -> Correction 409 & Undo -> Source jump -> Suggested reply (index 0) retry + manual edit origin checks
  {
    const { context, page, errors } = await openContext({ width: 1440, height: 900 })
    await page.goto('/student/growth')
    const card = page.locator('.qp-panel')
    await expect(card).toBeVisible()
    await expect(card).toContainText('我的提问记录')
    await expect(card).toContainText('○ 默认关闭')
    await assertNoHorizontalOverflow(page, 'desktop default-off')
    await shot(page, '01-desktop-default-off')

    // Opt-in with notice_version=question-profile-p1 & numeric quoted ETag
    await page.getByRole('button', { name: '开启提问记录' }).click()
    await expect(card).toContainText('● 记录已开启')
    await expect(card).toContainText('近四周物理，3道可核对的题中，有2道出现过「追问原因或依据」')
    await expect(card).toContainText('提示后出现（非独立理解）')
    await expect(card).toContainText('分段对照：前 14 天 1 / 3 道，近 14 天 2 / 3 道')
    await expect(card).toContainText('部分记录可能因排队或重试限制未能生成')

    // Expand evidence & verify next_cursor pagination (without has_more)
    await page.getByRole('button', { name: /展开核对逐条记录/ }).click()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(2)
    await expect(card).toContainText('追问原因或依据')
    await expect(card).toContainText('本轮可核对动作较少或证据不足，已留空且不计入近期总结')
    await page.getByRole('button', { name: '加载更多记录' }).click()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(3)
    await expect(page.getByRole('button', { name: '加载更多记录' })).toHaveCount(0)
    await shot(page, '02-desktop-ready-evidence')

    // 409 conflict preserves selected correction (wrong_source) -> refresh -> save -> undo
    state.failNextPatch409 = true
    await page.getByRole('button', { name: '纠正这条记录' }).first().click()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await expect(corrDialog).toBeVisible()
    await corrDialog.getByText('来源判断不准确').click()
    await corrDialog.getByRole('button', { name: '保存更正' }).click()
    await expect(corrDialog).toContainText('这条记录的版本已变化')
    await expect(corrDialog.locator('input[value="wrong_source"]')).toBeChecked()
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).click()
    await expect(corrDialog.locator('input[value="wrong_source"]')).toBeChecked()
    await corrDialog.getByRole('button', { name: '保存更正' }).click()
    await expect(corrDialog).toBeHidden()
    await expect(card).toContainText('已标记来源存疑')
    await expect(card).toContainText('这个学科暂时只有少量可核对的记录')

    // Undo correction
    await page.getByRole('button', { name: '撤销更正' }).click()
    await expect(card).toContainText('近四周物理，3道可核对的题中')

    // Source location round-trip + suggested reply option_index=0 + retry + manual edit origin check
    await page.getByRole('button', { name: '定位原对话' }).first().click()
    await page.waitForURL(/\/student\?.*conversation_id=42/)
    await expect(page.locator('#msg-401')).toHaveClass(/message-body--located/)

    // Trigger retryable failure on suggested reply index 0 -> verify strict 2-key origin with option_index=0
    state.failNextChatStreamRetryable = true
    await page.getByRole('button', { name: '变化方向还是向下' }).click()
    const retryBtn = page.getByRole('button', { name: '重试本次答疑' })
    await expect(retryBtn).toBeVisible()
    assert.equal(state.chatPosts.length, 1)
    assert.equal(state.chatPosts[0].question_input_origin, '{"assistant_message_id":402,"option_index":0}')
    assert.equal(state.chatPosts[0].history_opt_out, null)

    // Unchanged retry preserves strict 2-key origin on /api/chat/stream/retry
    await retryBtn.click()
    await expect(page.getByText('很好，那你能把这一步写成加速度的定义式吗？', { exact: true })).toBeVisible()
    assert.equal(state.chatPosts.length, 2)
    assert.equal(state.chatPosts[1].endpoint, '/api/chat/stream/retry')
    assert.equal(state.chatPosts[1].question_input_origin, '{"assistant_message_id":402,"option_index":0}')

    // Trigger retryable failure on new suggested reply index 0, then MANUALLY EDIT text -> origin MUST be omitted!
    state.failNextChatStreamRetryable = true
    await page.getByRole('button', { name: '用Δv除以Δt看方向' }).click()
    await expect(page.getByRole('button', { name: '重试本次答疑' })).toBeVisible()
    assert.equal(state.chatPosts[2].question_input_origin, '{"assistant_message_id":406,"option_index":0}')

    const composer = page.getByRole('textbox', { name: '输入你的问题或当前思路' })
    await composer.fill('用Δv除以Δt看方向，而且最高点合力竖直向下。')
    await page.getByRole('button', { name: '发送问题', exact: true }).click()
    await expect.poll(() => state.chatPosts.length).toBe(4)
    assert.equal(state.chatPosts[3].endpoint, '/api/chat/stream')
    assert.equal(state.chatPosts[3].question_input_origin, null, 'manually edited suggested reply must NOT send question_input_origin')

    await page.getByRole('button', { name: '返回提问记录' }).click()
    await page.waitForURL(/\/student\/growth/)
    await expect(page.locator('#qp-evidence-list')).toBeVisible()

    assert.deepEqual(errors, [])
    console.log('PASS desktop full workflow + retry & manual edit origin checks')
    await context.close()
  }

  // 2. Mobile portrait (360x780, touch) + soft keyboard viewport shrink (360x440)
  {
    const { context, page, errors } = await openContext({ width: 360, height: 780 }, true)
    await page.goto('/student/growth')
    const card = page.locator('.qp-panel')
    await expect(card).toBeVisible()
    await assertNoHorizontalOverflow(page, 'mobile 360 initial')

    const expandBtn = page.getByRole('button', { name: /展开核对逐条记录/ })
    const btnBox = await expandBtn.boundingBox()
    assert.ok(btnBox && btnBox.height >= 44)
    await expandBtn.tap()
    await assertNoHorizontalOverflow(page, 'mobile 360 expanded evidence')
    await shot(page, '03-mobile-360-evidence')

    await page.getByRole('button', { name: '纠正这条记录' }).first().tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await expect(corrDialog).toBeVisible()
    await page.setViewportSize({ width: 360, height: 440 })
    const saveBtnBox = await corrDialog.getByRole('button', { name: '保存更正' }).boundingBox()
    assert.ok(saveBtnBox && saveBtnBox.y + saveBtnBox.height <= 440)
    await assertNoHorizontalOverflow(page, 'mobile 360 soft-keyboard dialog')
    await shot(page, '04-mobile-360-correction-dialog')
    await corrDialog.getByRole('button', { name: '取消' }).tap()
    await page.setViewportSize({ width: 360, height: 780 })

    await page.getByRole('button', { name: '隐私与开关设置' }).tap()
    await expect(page.getByRole('dialog', { name: '提问记录隐私与开关设置' })).toBeVisible()
    await shot(page, '05-mobile-360-privacy-settings')

    assert.deepEqual(errors, [])
    console.log('PASS mobile 360 portrait + soft keyboard')
    await context.close()
  }

  // 3. Tablet portrait (768x1024, touch): Sparse/collecting on 语文
  {
    const { context, page, errors } = await openContext({ width: 768, height: 1024 }, true)
    await page.goto('/student/growth')
    const card = page.locator('.qp-panel')
    await page.getByRole('tab', { name: '语文' }).tap()
    await expect(card).toContainText('这个学科暂时只有少量可核对的记录')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(card).toContainText('来自推荐追问')
    await expect(card).toContainText('仅确认收到（不代表已理解）')
    await assertNoHorizontalOverflow(page, 'tablet portrait 768x1024')
    await shot(page, '06-tablet-portrait-768-collecting')
    assert.deepEqual(errors, [])
    console.log('PASS tablet portrait 768x1024')
    await context.close()
  }

  // 4. Tablet landscape (1024x768, touch): Located chat + single delete + global-off opt-out & delete-all
  {
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await assertNoHorizontalOverflow(page, 'tablet landscape 1024x768 growth')
    await shot(page, '07-tablet-landscape-1024-evidence')

    await page.getByRole('button', { name: '定位原对话' }).first().tap()
    await page.waitForURL(/\/student\?.*conversation_id=42/)
    await expect(page.locator('#msg-401')).toHaveClass(/message-body--located/)
    await shot(page, '08-tablet-landscape-1024-located-chat')
    await page.getByRole('button', { name: '返回提问记录' }).tap()
    await page.waitForURL(/\/student\/growth/)

    // Single delete with required If-Match
    await page.getByRole('button', { name: '删除这条' }).nth(1).tap()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(delDialog).toBeHidden()

    // Global pilot paused -> still allows opt-out & delete-all with generation + ETag
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    await page.reload()
    const card = page.locator('.qp-panel')
    await expect(card).toContainText('○ 试点已暂停')
    await expect(page.getByRole('button', { name: '关闭我的记录' })).toBeVisible()
    await expect(page.getByRole('button', { name: '删除我的提问记录' })).toBeVisible()
    await shot(page, '09-tablet-landscape-global-off')

    // Opt out while globally disabled
    await page.getByRole('button', { name: '关闭我的记录' }).tap()
    const pauseDialog = page.getByRole('dialog', { name: '暂停保存提问记录' })
    await pauseDialog.getByRole('button', { name: '暂停并删除全部记录' }).tap()
    await expect(pauseDialog).toBeHidden()
    assert.equal(state.preferences.record_enabled, false)
    assert.equal(state.evidenceBySubject['物理'].length, 0)
    assert.equal(state.evidenceBySubject['语文'].length, 0)
    const delAllCall = state.apiLog.find((entry) => entry.method === 'DELETE' && entry.path.includes('scope=all'))
    assert.ok(delAllCall && delAllCall.path.includes('generation=') && delAllCall.ifMatch, 'delete-all must send scope=all, generation, and If-Match ETag')

    assert.deepEqual(errors, [])
    console.log('PASS tablet landscape 1024x768 + global-off opt-out & delete-all')
    await context.close()
  }

  // 5. Non-pilot quiet hiding, account switch isolation & teacher role isolation
  {
    // Non-pilot student with no prior opt-in -> card hidden quietly
    state = createInitialState()
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    const nonPilot = await openContext({ width: 1024, height: 768 }, false, 'synthetic-nonpilot')
    await nonPilot.page.goto('/student/growth')
    await expect(nonPilot.page.getByText('成长报告')).toBeVisible()
    await expect(nonPilot.page.locator('.qp-panel')).toHaveCount(0)
    assert.deepEqual(nonPilot.errors, [])
    await nonPilot.context.close()

    // Account switch clears in-memory profile immediately
    state = createInitialState()
    state.preferences.record_enabled = true
    state.preferences.generation = 1
    state.preferences.revision = 1
    const switchRun = await openContext({ width: 1024, height: 768 })
    await switchRun.page.goto('/student/growth')
    await expect(switchRun.page.locator('.qp-panel')).toContainText('近四周物理，3道可核对的题中')
    await switchRun.page.evaluate(() => {
      window.dispatchEvent(new StorageEvent('storage', { key: 'studyagent-login-generation', newValue: 'switch:test' }))
    })
    await expect(switchRun.page.locator('.qp-panel')).toHaveCount(0)
    assert.deepEqual(switchRun.errors, [])
    await switchRun.context.close()

    // Teacher role on /teacher/growth must NEVER call /api/question-profile/*
    state = createInitialState()
    state.user = {
      id: 2001,
      username: 'teacher_phy',
      full_name: '物理张老师',
      role: 'teacher',
      must_change_password: false,
      must_accept_user_notice: false,
    }
    const teacherRun = await openContext({ width: 1024, height: 768 }, false, 'synthetic-teacher')
    await teacherRun.page.goto('/teacher/growth')
    await expect(teacherRun.page.getByText('成长报告')).toBeVisible()
    await expect(teacherRun.page.locator('.qp-panel')).toHaveCount(0)
    const qpCalls = state.apiLog.filter((entry) => entry.path.includes('/question-profile'))
    assert.deepEqual(qpCalls, [], 'teacher growth view must never call question-profile API')
    assert.deepEqual(teacherRun.errors, [])
    console.log('PASS non-pilot quiet hiding + account switch + teacher isolation')
    await teacherRun.context.close()
  }
} finally {
  await browser.close()
  server.close()
}
