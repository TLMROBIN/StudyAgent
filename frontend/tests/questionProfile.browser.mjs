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

function createGate() {
  let resolveGate
  const promise = new Promise((res) => { resolveGate = res })
  return { promise, release: () => resolveGate() }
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
    preferences: {
      record_enabled: false,
      ai_enabled: false,
      teacher_share_enabled: false,
      history_enabled: false,
      pilot_available: true,
      available_subjects: ['物理', '语文'],
      share_scope: [],
      generation: 0,
      revision: 0,
      notice_version: 'question-profile-trial-v2',
      updated_at: null,
    },
    failNextPatch409: false,
    failNextDeleteItem409: false,
    failNextDeleteAll409: false,
    failNextEvidenceGet503: false,
    failNextChatStreamRetryable: false,
    overlappingPage2: false,
    gates: {
      evidencePage2: null,
      preferencesGet: null,
      history42: null,
      logout: null,
    },
    stalePrefsOverrideOnGate: null,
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
    if (pathname === '/api/auth/logout' && req.method === 'POST') {
      if (state.gates.logout) {
        const gate = state.gates.logout
        state.gates.logout = null
        await gate.promise
      }
      return sendJson(200, { ok: true })
    }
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
      if (state.gates.history42) {
        const gate = state.gates.history42
        state.gates.history42 = null
        await gate.promise
      }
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
    if (pathname === '/api/chat/history/9999') {
      return sendJson(404, { detail: 'Conversation not found' })
    }
    if (/^\/api\/chat\/requests\/[^/]+\/retry-check$/.test(pathname) && req.method === 'POST') {
      return sendJson(200, { user_message_id: 405 })
    }
    if (pathname.startsWith('/api/chat/stream/') && req.method === 'GET') {
      res.writeHead(200, { 'Content-Type': 'text/event-stream; charset=utf-8' })
      res.end(
        'event: meta\ndata: {"conversation_id":77,"user_message_id":701,"guidance_stage":"initial_guidance"}\n\n'
        + 'event: chunk\ndata: {"content":"这是续接回来的原有答疑回复。"}\n\n'
        + 'event: done\ndata: {"message_id":702,"content":"这是续接回来的原有答疑回复。","suggested_replies":[]}\n\n',
      )
      return
    }
    if ((pathname === '/api/chat/stream' || pathname === '/api/chat/stream/retry') && req.method === 'POST') {
      const form = await new Request(`http://127.0.0.1${pathname}`, {
        method: 'POST',
        headers: req.headers,
        body: rawBody,
      }).formData()
      const originRaw = form.get('question_input_origin')
      if (originRaw !== null) {
        const parsed = JSON.parse(String(originRaw))
        const keys = Object.keys(parsed).sort()
        if (keys.join(',') !== 'assistant_message_id,option_index') {
          return sendJson(422, { detail: 'Invalid chat payload' })
        }
      }
      state.chatPosts.push({
        endpoint: pathname,
        conversation_id: form.get('conversation_id'),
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
      const isNewConv = !form.get('conversation_id')
      const replyText = isNewConv ? '这是新会话的专属回复，绝不能写进历史气泡。' : '很好，那你能把这一步写成加速度的定义式吗？'
      res.end(
        `event: meta\ndata: {"conversation_id":${isNewConv ? 99 : 42},"user_message_id":405,"guidance_stage":"scaffold_hint"}\n\n`
        + `event: chunk\ndata: {"content":"${replyText}"}\n\n`
        + `event: done\ndata: {"message_id":406,"content":"${replyText}","suggested_replies":["用Δv除以Δt看方向","再核对一下正方向"]}\n\n`,
      )
      return
    }

    // Question Profile P1 endpoints (strict b0dc54c backend contract)
    if (pathname === '/api/question-profile/me/preferences' && req.method === 'GET') {
      if (state.user.role !== 'student') return sendJson(403, { detail: '仅限学生本人' })
      if (state.gates.preferencesGet) {
        const gate = state.gates.preferencesGet
        const snapshot = state.stalePrefsOverrideOnGate
        state.gates.preferencesGet = null
        state.stalePrefsOverrideOnGate = null
        await gate.promise
        if (snapshot) return sendJson(200, snapshot, { ETag: `"${snapshot.revision}"` })
      }
      return sendJson(200, state.preferences, { ETag: `"${state.preferences.revision}"` })
    }
    if (pathname === '/api/question-profile/me/preferences' && req.method === 'PUT') {
      const expected = parseIfMatch(req.headers['if-match'])
      if (expected === null) return sendJson(428, { detail: '需要 If-Match 修订号' })
      if (Number.isNaN(expected)) return sendJson(422, { detail: '无效的 If-Match 修订号' })
      if (expected !== state.preferences.revision) return sendJson(409, { detail: '记录已更新，请刷新后重试' })

      const body = JSON.parse(rawBody.toString('utf8'))
      const allowedKeys = new Set(['record_enabled', 'ai_enabled', 'teacher_share_enabled', 'history_enabled', 'notice_version'])
      for (const k of Object.keys(body)) {
        if (!allowedKeys.has(k)) return sendJson(422, { detail: '提问记录请求字段无效' })
      }
      if (
        body.notice_version !== undefined
        && body.notice_version !== null
        && body.notice_version !== 'question-profile-trial-v2'
        && body.notice_version !== 'question-profile-p1'
      ) {
        return sendJson(422, { detail: '提问记录请求字段无效' })
      }
      if (body.record_enabled && !state.preferences.pilot_available) {
        return sendJson(409, { detail: '当前没有开放提问记录试点' })
      }
      state.preferences = {
        ...state.preferences,
        record_enabled: Boolean(body.record_enabled),
        ai_enabled: Boolean(body.record_enabled && body.ai_enabled),
        teacher_share_enabled: false,
        history_enabled: false,
        generation: state.preferences.generation + 1,
        revision: state.preferences.revision + 1,
        notice_version: body.record_enabled ? (body.notice_version || 'question-profile-trial-v2') : null,
        updated_at: new Date().toISOString(),
      }
      return sendJson(200, state.preferences, { ETag: `"${state.preferences.revision}"` })
    }
    if (pathname === '/api/question-profile/me' && req.method === 'GET') {
      const subject = url.searchParams.get('subject') || '物理'
      return sendJson(200, buildSummary(subject))
    }
    if (pathname === '/api/question-profile/me/evidence' && req.method === 'GET') {
      if (state.failNextEvidenceGet503) {
        state.failNextEvidenceGet503 = false
        return sendJson(503, { detail: '证据服务暂时不可用' })
      }
      const subject = url.searchParams.get('subject') || '物理'
      const cursor = url.searchParams.get('cursor')
      const all = state.evidenceBySubject[subject] || []
      if (subject === '物理' && cursor === 'cursor-phy-p2') {
        const snapshotItems = state.overlappingPage2
          ? [all[0] || {
              id: 501,
              occurred_at: '2026-12-26T09:10:00+00:00',
              task_label: '已识别题目',
              actions: ['核验判断'],
              source_status: 'self_explicit',
              uptake_status: 'apply',
              revision: 1,
              correction_code: null,
              conversation_id: 42,
              user_message_id: 401,
            }]
          : all.slice(2)
        if (state.gates.evidencePage2) {
          const gate = state.gates.evidencePage2
          state.gates.evidencePage2 = null
          await gate.promise
        }
        return sendJson(200, { items: snapshotItems, next_cursor: null })
      }
      if (subject === '物理' && all.length > 2 && !cursor) {
        return sendJson(200, { items: all.slice(0, 2), next_cursor: 'cursor-phy-p2' })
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
          if (state.failNextDeleteItem409) {
            state.failNextDeleteItem409 = false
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
    if (pathname === '/api/question-profile/me/evidence' && req.method === 'DELETE') {
      const expected = parseIfMatch(req.headers['if-match'])
      if (expected === null) return sendJson(428, { detail: '需要 If-Match 修订号' })
      const scope = url.searchParams.get('scope')
      const subject = url.searchParams.get('subject')
      if (scope === 'all') {
        if (state.failNextDeleteAll409) {
          state.failNextDeleteAll409 = false
          state.preferences.revision += 1
          return sendJson(409, { detail: '记录已更新，请刷新后重试' })
        }
        if (expected !== state.preferences.revision) return sendJson(409, { detail: '记录已更新，请刷新后重试' })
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
      if (expected !== state.preferences.revision) return sendJson(409, { detail: '记录已更新，请刷新后重试' })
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

async function openContext(viewport, hasTouch = false, token = 'synthetic-student-a', initExtra = null) {
  const context = await browser.newContext({ baseURL: baseUrl, viewport, hasTouch, serviceWorkers: 'block' })
  await context.addInitScript(([tok, extra]) => {
    localStorage.setItem('studyagent-access-token', tok)
    localStorage.setItem('studyagent-refresh-token', 'synthetic-refresh')
    localStorage.setItem('studyagent-campus-sso-session', '1')
    localStorage.setItem('studyagent-sidebar-collapsed', '1')
    if (extra?.pendingChat) {
      localStorage.setItem('studyagent:pending-chat:1001', JSON.stringify(extra.pendingChat))
    }
    if (extra?.legacyDraftSubmission) {
      const key = 'studyagent-student-chat-draft:v1:1001:物理:conversation-42'
      sessionStorage.setItem(key, extra.legacyDraftSubmission.text)
      sessionStorage.setItem(`${key}:submission`, JSON.stringify(extra.legacyDraftSubmission))
    }
  }, [token, initExtra])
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
  // 1. Desktop (1440x900): Default-off -> Opt-in -> Ready & next_cursor -> R13 (409 + refresh 503) -> Undo -> Source jump -> Suggested reply index 0 + retry + manual edit
  {
    const { context, page, errors } = await openContext({ width: 1440, height: 900 })
    await page.goto('/student/growth')
    const card = page.locator('.qp-panel')
    await expect(card).toContainText('○ 默认关闭')
    await assertNoHorizontalOverflow(page, 'desktop default-off')
    await shot(page, '01-desktop-default-off')

    await page.getByRole('button', { name: '开启提问记录' }).click()
    await expect(card).toContainText('● 记录已开启')
    await expect(card).toContainText('近四周物理，3道可核对的题中，有2道出现过「追问原因或依据」')
    await expect(card).toContainText('部分记录可能因排队或重试限制未能生成')

    await page.getByRole('button', { name: /展开核对逐条记录/ }).click()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(2)
    await page.getByRole('button', { name: '加载更多记录' }).click()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(3)
    await shot(page, '02-desktop-ready-evidence')

    // R13: Correction 409 -> refresh fails 503 -> selection preserved & submit disabled -> next refresh succeeds -> save -> undo
    state.failNextPatch409 = true
    await page.getByRole('button', { name: '纠正这条记录' }).first().click()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await corrDialog.getByText('提问动作归类不准确').click()
    await corrDialog.getByRole('button', { name: '保存更正' }).click()
    await expect(corrDialog).toContainText('这条记录的版本已变化')
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()

    state.failNextEvidenceGet503 = true
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).click()
    await expect(corrDialog).toContainText('刷新最新版本失败')
    await expect(corrDialog.locator('input[value="wrong_action"]')).toBeChecked()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeDisabled()

    await corrDialog.getByRole('button', { name: '刷新最新版本' }).click()
    await expect(corrDialog.getByRole('button', { name: '保存更正' })).toBeEnabled()
    await corrDialog.getByRole('button', { name: '保存更正' }).click()
    await expect(corrDialog).toBeHidden()
    await expect(card).toContainText('已更正：提问动作归类不准确')

    await page.getByRole('button', { name: '撤销更正' }).click()
    await expect(card).toContainText('近四周物理，3道可核对的题中')

    // Source location + suggested reply index 0 + retry + manual edit
    await page.getByRole('button', { name: '定位原对话' }).first().click()
    await page.waitForURL(/\/student\?.*conversation_id=42/)
    await expect(page.locator('#msg-401')).toHaveClass(/message-body--located/)

    state.failNextChatStreamRetryable = true
    await page.getByRole('button', { name: '变化方向还是向下' }).click()
    const retryBtn = page.getByRole('button', { name: '重试本次答疑' })
    await expect(retryBtn).toBeVisible()
    assert.equal(state.chatPosts[0].question_input_origin, '{"assistant_message_id":402,"option_index":0}')
    assert.equal(state.chatPosts[0].history_opt_out, null)

    await retryBtn.click()
    await expect(page.getByText('很好，那你能把这一步写成加速度的定义式吗？', { exact: true })).toBeVisible()
    assert.equal(state.chatPosts[1].endpoint, '/api/chat/stream/retry')
    assert.equal(state.chatPosts[1].question_input_origin, '{"assistant_message_id":402,"option_index":0}')

    state.failNextChatStreamRetryable = true
    await page.getByRole('button', { name: '用Δv除以Δt看方向' }).click()
    await expect(page.getByRole('button', { name: '重试本次答疑' })).toBeVisible()
    assert.equal(state.chatPosts[2].question_input_origin, '{"assistant_message_id":406,"option_index":0}')
    await page.getByRole('textbox', { name: '输入你的问题或当前思路' }).fill('用Δv除以Δt看方向，且合力向下。')
    await page.getByRole('button', { name: '发送问题', exact: true }).click()
    await expect.poll(() => state.chatPosts.length).toBe(4)
    assert.equal(state.chatPosts[3].question_input_origin, null, 'manual edit drops question_input_origin')

    await page.getByRole('button', { name: '返回提问记录' }).click()
    await page.waitForURL(/\/student\/growth/)
    assert.deepEqual(errors, [])
    console.log('PASS suite 1: desktop workflow + R13 + origin index 0 / retry / manual edit')
    await context.close()
  }

  // 2. R1, R2, R3, R4, R14: Cross-subject stale pagination, overlapping page after single delete, delete 409 ETag rebind, subject delete immediate clear, pause+delete partial success
  {
    state = createInitialState()
    state.preferences.record_enabled = true
    state.preferences.generation = 1
    state.preferences.revision = 1
    const { context, page, errors } = await openContext({ width: 1280, height: 800 })
    await page.goto('/student/growth')
    const card = page.locator('.qp-panel')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).click()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(2)

    // R1: Delay Physics page 2 -> switch to 语文 -> release Physics page 2 -> 语文 stays clean (1 card)
    const r1Gate = createGate()
    state.gates.evidencePage2 = r1Gate
    await page.getByRole('button', { name: '加载更多记录' }).click()
    await page.getByRole('tab', { name: '语文' }).click()
    await expect(card).toContainText('正在积累提问，记录足够后会自动更新')
    await expect(page.locator('.qp-evidence-card')).toHaveCount(1)
    r1Gate.release()
    await page.waitForTimeout(150)
    await expect(page.locator('.qp-evidence-card')).toHaveCount(1)
    await expect(card).not.toContainText('核验判断')

    // Switch back to 物理 for R4 (single delete 409 refresh rebinds ETag) & R3 (delayed overlapping page after delete)
    await page.getByRole('tab', { name: '物理' }).click()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(2)

    // R4: Single delete 501 returns 409 (server rev -> 2) -> refresh rebinds to rev 2 -> delete succeeds
    state.failNextDeleteItem409 = true
    await page.getByRole('button', { name: '删除这条' }).first().click()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await delDialog.getByRole('button', { name: '确认删除' }).click()
    await expect(delDialog).toContainText('记录版本已变化')
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeDisabled()
    await delDialog.getByRole('button', { name: '刷新最新状态' }).click()
    await expect(delDialog.getByRole('button', { name: '确认删除' })).toBeEnabled()

    // R3: While overlapping page 2 (containing id 501) is delayed, confirm delete 501 -> release delayed page -> 501 must NOT reappear!
    const r3Gate = createGate()
    state.gates.evidencePage2 = r3Gate
    state.overlappingPage2 = true
    await delDialog.getByRole('button', { name: '确认删除' }).click()
    await expect(delDialog).toBeHidden()
    r3Gate.release()
    await page.waitForTimeout(150)
    const delCalls = state.apiLog.filter((e) => e.method === 'DELETE' && e.path === '/api/question-profile/me/evidence/501')
    assert.equal(delCalls.at(-1)?.ifMatch, '"2"', 'R4: second single-delete must use refreshed ETag "2"')
    assert.equal(state.evidenceBySubject['物理'].some((i) => i.id === 501), false)

    // R2: Subject delete clears DOM immediately even while post-delete preferences refresh is hung
    const r2Gate = createGate()
    state.gates.preferencesGet = r2Gate
    await page.getByRole('button', { name: '删除「物理」记录' }).click()
    const subDelDialog = page.getByRole('dialog', { name: '删除「物理」全部提问记录' })
    await subDelDialog.getByRole('button', { name: '确认删除' }).click()
    await expect(subDelDialog).toBeHidden()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(0)
    r2Gate.release()
    await expect(card).toContainText('暂时还没有可核对的提问记录')

    // R14: Pause & delete partial success (PUT succeeds -> DELETE 409 -> shows paused banner + refresh + retry delete)
    state.failNextDeleteAll409 = true
    await page.getByRole('button', { name: '隐私与开关设置' }).click()
    await page.getByRole('button', { name: '暂停保存' }).click()
    const pauseDialog = page.getByRole('dialog', { name: '暂停保存提问记录' })
    await pauseDialog.getByRole('button', { name: '暂停并删除全部记录' }).click()
    await expect(pauseDialog).toContainText('已暂停保存新的提问记录')
    await expect(pauseDialog).toContainText('删除已有记录时偏好版本已变化')
    await expect(pauseDialog.getByRole('button', { name: '重试删除全部记录' })).toBeDisabled()
    await pauseDialog.getByRole('button', { name: '刷新最新状态' }).click()
    await expect(pauseDialog.getByRole('button', { name: '重试删除全部记录' })).toBeEnabled()
    await pauseDialog.getByRole('button', { name: '重试删除全部记录' }).click()
    await expect(pauseDialog).toBeHidden()
    assert.equal(state.preferences.record_enabled, false)
    assert.equal(state.evidenceBySubject['语文'].length, 0)

    assert.deepEqual(errors, [])
    console.log('PASS suite 2: R1/R2/R3/R4/R14 race & conflict recovery')
    await context.close()
  }

  // 3. R11, R12, R6, R7 + legacy origin strip: Chat locate races, draft preservation, pending recovery priority, 404 return link
  {
    state = createInitialState()
    // R11: Delayed locate GET /chat/history/42 -> click 新问题 & send -> release GET 42 -> new reply stays in new bubble!
    const r11Gate = createGate()
    state.gates.history42 = r11Gate
    const { context, page, errors } = await openContext({ width: 1280, height: 800 })
    await page.goto('/student?conversation_id=42&message_id=401&source=question_profile&subject=%E7%89%A9%E7%90%86')
    await page.getByRole('button', { name: '新问题' }).click()
    await page.getByRole('textbox', { name: '输入你的问题或当前思路' }).fill('全新的物理问题，不要被历史覆盖。')
    await page.getByRole('button', { name: '发送问题', exact: true }).click()
    r11Gate.release()
    await expect(page.getByText('这是新会话的专属回复，绝不能写进历史气泡。', { exact: true })).toBeVisible()
    await expect(page.getByText('速度是零，那加速度也该是零吗？')).toHaveCount(0)
    assert.deepEqual(errors, [])
    await context.close()

    // R12: Delayed locate GET /chat/history/42 -> user types draft -> release GET 42 -> draft preserved!
    const r12Gate = createGate()
    state.gates.history42 = r12Gate
    const draftRun = await openContext({ width: 1280, height: 800 })
    await draftRun.page.goto('/student?conversation_id=42&message_id=401&source=question_profile&subject=%E7%89%A9%E7%90%86')
    const draftInput = draftRun.page.getByRole('textbox', { name: '输入你的问题或当前思路' })
    await draftInput.fill('我正在输入的未发送草稿')
    r12Gate.release()
    await draftRun.page.waitForTimeout(200)
    await expect(draftInput).toHaveValue('我正在输入的未发送草稿')
    assert.deepEqual(draftRun.errors, [])
    await draftRun.context.close()

    // R6: Pending chat recovery takes precedence over locate query + keeps 返回提问记录 button
    const r6Run = await openContext({ width: 1280, height: 800 }, false, 'synthetic-student-a', {
      pendingChat: {
        requestId: 'pending-req-77',
        subject: '物理',
        message: '之前正在生成的提问',
        conversationId: null,
        historyLength: 0,
        deepReasoning: false,
      },
    })
    await r6Run.page.goto('/student?conversation_id=42&message_id=401&source=question_profile&subject=%E7%89%A9%E7%90%86')
    await expect(r6Run.page.getByText('这是续接回来的原有答疑回复。', { exact: true })).toBeVisible()
    await expect(r6Run.page.getByRole('button', { name: '返回提问记录' })).toBeVisible()
    assert.ok(state.apiLog.some((e) => e.method === 'GET' && e.path === '/api/chat/stream/pending-req-77'))
    assert.deepEqual(r6Run.errors, [])
    await r6Run.context.close()

    // R7: Locate 404 still shows 返回提问记录 & leaves chat usable
    const r7Run = await openContext({ width: 1280, height: 800 })
    await r7Run.page.goto('/student?conversation_id=9999&message_id=1&source=question_profile&subject=%E7%89%A9%E7%90%86')
    await expect(r7Run.page.getByRole('button', { name: '返回提问记录' })).toBeVisible()
    await expect(r7Run.page.getByRole('textbox', { name: '输入你的问题或当前思路' })).toBeEnabled()
    assert.deepEqual(r7Run.errors, [])
    await r7Run.context.close()

    // Legacy SubmittedDraft origin shape in sessionStorage must be stripped and never sent as 422
    state.chatPosts = []
    const legacyRun = await openContext({ width: 1280, height: 800 }, false, 'synthetic-student-a', {
      legacyDraftSubmission: {
        requestId: 'old-req-1',
        conversationId: 42,
        text: '旧推荐文案',
        imageMessageId: null,
        userMessageId: 405,
        resendAllowed: true,
        questionInputOrigin: { kind: 'assistant_option', source_assistant_message_id: 402, option_index: 0 },
      },
    })
    await legacyRun.page.goto('/student?conversation_id=42&message_id=401&source=question_profile')
    await expect(legacyRun.page.locator('#msg-401')).toBeVisible()
    await legacyRun.page.getByRole('button', { name: '发送问题', exact: true }).click()
    await expect.poll(() => state.chatPosts.length).toBe(1)
    assert.equal(state.chatPosts[0].question_input_origin, null, 'legacy invalid origin must be stripped and never sent')
    assert.deepEqual(legacyRun.errors, [])
    await legacyRun.context.close()

    console.log('PASS suite 3: R11/R12/R6/R7 chat locate races + legacy origin strip')
  }

  // 4. R5, R9, R10 + msg_3278f1574280 + msg_8d9d2ede7bda: Global disabled (never-enabled, paused-with-history, enabled-with-history, stale response race) + Same-tab logout wipe + Teacher isolation
  {
    // 4a. pilot_available=false & never enabled (generation=0) -> hidden, zero enable btn, zero detail GET
    state = createInitialState()
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    const neverEnabled = await openContext({ width: 1024, height: 768 })
    await neverEnabled.page.goto('/student/growth')
    await expect(neverEnabled.page.getByText('成长报告')).toBeVisible()
    await expect(neverEnabled.page.locator('.qp-panel')).toHaveCount(0)
    assert.equal(state.apiLog.some((e) => e.path.startsWith('/api/question-profile/me?')), false)
    assert.equal(state.apiLog.some((e) => e.path.startsWith('/api/question-profile/me/evidence')), false)
    await neverEnabled.context.close()

    // 4b. pilot_available=false & previously enabled but currently paused (record_enabled=false, generation=2) -> compact delete directly visible, zero enable btn, zero detail GET!
    state = createInitialState()
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    state.preferences.record_enabled = false
    state.preferences.generation = 2
    state.preferences.revision = 3
    const pausedHistory = await openContext({ width: 1024, height: 768 })
    await pausedHistory.page.goto('/student/growth')
    const pausedCard = pausedHistory.page.locator('.qp-panel')
    await expect(pausedCard).toContainText('○ 试点已暂停')
    await expect(pausedHistory.page.getByRole('button', { name: '开启提问记录' })).toHaveCount(0)
    await expect(pausedHistory.page.getByRole('button', { name: '删除我的提问记录' })).toBeVisible()
    assert.equal(state.apiLog.some((e) => e.path.startsWith('/api/question-profile/me?')), false)
    assert.equal(state.apiLog.some((e) => e.path.startsWith('/api/question-profile/me/evidence')), false)
    await pausedHistory.page.getByRole('button', { name: '删除我的提问记录' }).click()
    const delAll = pausedHistory.page.getByRole('dialog', { name: '删除我的全部提问记录' })
    await delAll.getByText('我确认删除全部提问记录').click()
    await delAll.getByRole('button', { name: '确认删除' }).click()
    await expect(delAll).toBeHidden()
    assert.equal(state.evidenceBySubject['物理'].length, 0)
    await pausedHistory.context.close()

    // 4c. Stale pilot_available=true response arriving AFTER pilot_available=false refresh cannot restore enable button
    state = createInitialState()
    const staleGate = createGate()
    state.gates.preferencesGet = staleGate
    state.stalePrefsOverrideOnGate = {
      ...state.preferences,
      pilot_available: true,
      available_subjects: ['物理', '语文'],
      revision: 0,
    }
    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    state.preferences.generation = 1
    state.preferences.revision = 1
    const staleRace = await openContext({ width: 1024, height: 768 })
    const nav = staleRace.page.goto('/student/growth')
    await nav
    await staleRace.page.waitForTimeout(100)
    // Reload triggers a newer loadProfile (gets pilot_available=false), then release stale gate (pilot_available=true)
    await staleRace.page.reload()
    await expect(staleRace.page.locator('.qp-panel')).toContainText('○ 试点已暂停')
    staleGate.release()
    await staleRace.page.waitForTimeout(150)
    await expect(staleRace.page.getByRole('button', { name: '开启提问记录' })).toHaveCount(0)
    await staleRace.context.close()

    // 4d. R9: Same-tab logout wipes profile card IMMEDIATELY while POST /api/auth/logout is still pending!
    state = createInitialState()
    state.preferences.record_enabled = true
    state.preferences.generation = 1
    state.preferences.revision = 1
    const logoutGate = createGate()
    state.gates.logout = logoutGate
    const logoutRun = await openContext({ width: 1024, height: 768 })
    await logoutRun.page.goto('/student/growth')
    await expect(logoutRun.page.locator('.qp-panel')).toContainText('近四周物理，3道可核对的题中')
    logoutRun.page.on('dialog', (dialog) => dialog.accept())
    await logoutRun.page.getByRole('button', { name: '退出登录' }).click()
    // BEFORE logoutGate is released, profile panel & evidence MUST ALREADY be gone!
    await expect(logoutRun.page.locator('.qp-panel')).toHaveCount(0)
    logoutGate.release()
    await logoutRun.context.close()

    // 4e. Teacher role isolation
    state = createInitialState()
    state.user = { id: 2001, username: 'teacher_phy', full_name: '物理张老师', role: 'teacher', must_change_password: false, must_accept_user_notice: false }
    const teacherRun = await openContext({ width: 1024, height: 768 }, false, 'synthetic-teacher')
    await teacherRun.page.goto('/teacher/growth')
    await expect(teacherRun.page.getByText('成长报告')).toBeVisible()
    await expect(teacherRun.page.locator('.qp-panel')).toHaveCount(0)
    assert.deepEqual(state.apiLog.filter((e) => e.path.includes('/question-profile')), [])
    await teacherRun.context.close()

    console.log('PASS suite 4: R5/R9/R10 + pilot_available=false cases + stale race + same-tab logout + teacher isolation')
  }

  // 5. Mobile 360x780 (+ 360x440 soft keyboard), Tablet 768x1024 portrait, Tablet 1024x768 landscape screenshots
  {
    state = createInitialState()
    state.preferences.record_enabled = true
    state.preferences.generation = 1
    state.preferences.revision = 1

    const mob = await openContext({ width: 360, height: 780 }, true)
    await mob.page.goto('/student/growth')
    const expandBtn = mob.page.getByRole('button', { name: /展开核对逐条记录/ })
    const btnBox = await expandBtn.boundingBox()
    assert.ok(btnBox && btnBox.height >= 44)
    await expandBtn.tap()
    await assertNoHorizontalOverflow(mob.page, 'mobile 360 evidence')
    await shot(mob.page, '03-mobile-360-evidence')

    await mob.page.getByRole('button', { name: '纠正这条记录' }).first().tap()
    const corrDialog = mob.page.getByRole('dialog', { name: '纠正这条提问记录' })
    await mob.page.setViewportSize({ width: 360, height: 440 })
    const saveBtnBox = await corrDialog.getByRole('button', { name: '保存更正' }).boundingBox()
    assert.ok(saveBtnBox && saveBtnBox.y + saveBtnBox.height <= 440)
    await assertNoHorizontalOverflow(mob.page, 'mobile 360 soft keyboard')
    await shot(mob.page, '04-mobile-360-correction-dialog')
    await corrDialog.getByRole('button', { name: '取消' }).tap()
    await mob.page.setViewportSize({ width: 360, height: 780 })
    await mob.page.getByRole('button', { name: '隐私与开关设置' }).tap()
    await shot(mob.page, '05-mobile-360-privacy-settings')
    assert.deepEqual(mob.errors, [])
    await mob.context.close()

    const tabP = await openContext({ width: 768, height: 1024 }, true)
    await tabP.page.goto('/student/growth')
    await tabP.page.getByRole('tab', { name: '语文' }).tap()
    await tabP.page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await assertNoHorizontalOverflow(tabP.page, 'tablet portrait 768x1024')
    await shot(tabP.page, '06-tablet-portrait-768-collecting')
    assert.deepEqual(tabP.errors, [])
    await tabP.context.close()

    const tabL = await openContext({ width: 1024, height: 768 }, true)
    await tabL.page.goto('/student/growth')
    await tabL.page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await assertNoHorizontalOverflow(tabL.page, 'tablet landscape 1024x768')
    await shot(tabL.page, '07-tablet-landscape-1024-evidence')
    await tabL.page.getByRole('button', { name: '定位原对话' }).first().tap()
    await tabL.page.waitForURL(/\/student\?.*conversation_id=42/)
    await expect(tabL.page.locator('#msg-401')).toHaveClass(/message-body--located/)
    await shot(tabL.page, '08-tablet-landscape-1024-located-chat')

    state.preferences.pilot_available = false
    state.preferences.available_subjects = []
    await tabL.page.goto('/student/growth')
    await expect(tabL.page.locator('.qp-panel')).toContainText('○ 试点已暂停')
    await shot(tabL.page, '09-tablet-landscape-global-off')
    assert.deepEqual(tabL.errors, [])
    await tabL.context.close()

    console.log('PASS suite 5: mobile & tablet responsive screenshots')
  }
} finally {
  await browser.close()
  server.close()
}
