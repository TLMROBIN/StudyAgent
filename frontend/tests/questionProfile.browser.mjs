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
    preferences: {
      record_enabled: false,
      teacher_share_enabled: false,
      history_enabled: false,
      global_enabled: true,
      global_mode: 'p1_student_self_check',
      pilot_eligible: true,
      pilot_subjects: ['物理', '语文'],
      generation: 1,
      revision: 1,
      notice_version: 'p1-v1',
      updated_at: '2026-12-26T08:00:00Z',
    },
    failNextPatch409: false,
    evidenceBySubject: {
      物理: [
        {
          id: 501,
          subject: '物理',
          occurred_at: '2026-12-26T09:10:00Z',
          task_label: '竖直上抛小球最高点速度与加速度',
          actions: ['verify', 'explain'],
          question_summary: '最高点速度为零时，加速度是否也为零？',
          basis_summary: '先选定了向上为正方向，比较了最高点前后的速度符号变化。',
          after_hint_summary: '得到提示后，补充了缩短时间间隔看速度变化方向的说明。',
          source_status: 'self_explicit',
          support_dependency: 'after_hint',
          uptake_status: 'apply',
          state: 'ready',
          abstain_reason: null,
          correction_code: null,
          can_undo_correction: true,
          revision: 2,
          conversation_id: 42,
          user_message_id: 401,
        },
        {
          id: 502,
          subject: '物理',
          occurred_at: '2026-12-25T11:20:00Z',
          task_label: '斜面木块受力分析题图',
          actions: ['unclear'],
          question_summary: '只问了“这个力怎么画”，未指明作用对象。',
          basis_summary: null,
          after_hint_summary: null,
          source_status: 'student_typed_source_unknown',
          support_dependency: 'unknown',
          uptake_status: 'unknown',
          state: 'abstained',
          abstain_reason: 'unclear_image',
          correction_code: null,
          can_undo_correction: true,
          revision: 1,
          conversation_id: 42,
          user_message_id: 403,
        },
      ],
      语文: [
        {
          id: 601,
          subject: '语文',
          occurred_at: '2026-12-26T07:45:00Z',
          task_label: '小说段落反讽语句对照',
          actions: ['compare', 'interpret_evaluate'],
          question_summary: '比较前后两句描写为何产生反讽效果。',
          basis_summary: '指出前文收回雨伞与后文称“热心”存在反差。',
          after_hint_summary: null,
          source_status: 'assistant_option',
          support_dependency: 'none_visible',
          uptake_status: 'acknowledge_only',
          state: 'ready',
          abstain_reason: null,
          correction_code: null,
          can_undo_correction: true,
          revision: 1,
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

function buildSummary(subject) {
  if (!state.preferences.record_enabled || !state.preferences.global_enabled) {
    return {
      subject,
      status: 'disabled',
      window_days: 28,
      distinct_tasks: 0,
      known_tasks: 0,
      observations: [],
    }
  }
  const items = state.evidenceBySubject[subject] || []
  if (!items.length) {
    return {
      subject,
      status: 'no_evidence',
      window_days: 28,
      distinct_tasks: 0,
      known_tasks: 0,
      observations: [],
    }
  }
  if (subject === '语文') {
    return {
      subject,
      status: 'collecting',
      window_days: 28,
      distinct_tasks: 1,
      known_tasks: 1,
      observations: [],
      abstain_notice: '仅来自推荐追问或证据不足的条目不会提前归纳为近期模式。',
    }
  }
  const corrected501 = items.find((i) => i.id === 501)?.correction_code
  if (corrected501) {
    return {
      subject,
      status: 'collecting',
      window_days: 28,
      distinct_tasks: 2,
      known_tasks: 1,
      observations: [],
      abstain_notice: '已将你更正的条目从近期总结中剔除，剩余可对照样本不足，暂不生成近期总结。',
    }
  }
  return {
    subject,
    status: 'ready',
    window_days: 28,
    distinct_tasks: 4,
    known_tasks: 3,
    observations: [
      {
        id: 'obs-1',
        dimension: 'basis_before_hint',
        text: '近四周物理，三道可以对照的题里，有两道你在提示前说出了依据。另一次在收到提示后补充了依据。',
        supporting_tasks: 2,
        known_tasks: 3,
        source_count: 3,
        after_hint: false,
        context_label: '运动学与受力核验',
        evidence_ids: [501],
      },
      {
        id: 'obs-2',
        dimension: 'uptake_after_hint',
        text: '在两道力学题里，收到方向提示后你补充了正方向与速度变化说明。',
        supporting_tasks: 2,
        known_tasks: 3,
        source_count: 2,
        after_hint: true,
        context_label: '提示后补充步骤',
        evidence_ids: [501],
      },
    ],
    coverage_truncated: false,
    partial_generation_notice: false,
    updated_at: '2026-12-26T09:12:00Z',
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
    if (pathname === '/api/chat/stream' && req.method === 'POST') {
      const form = await new Request('http://127.0.0.1/api/chat/stream', {
        method: 'POST',
        headers: req.headers,
        body: rawBody,
      }).formData()
      state.chatPosts.push({
        message: form.get('message'),
        question_input_origin: form.get('question_input_origin'),
        history_opt_out: form.get('history_opt_out'),
      })
      res.writeHead(200, { 'Content-Type': 'text/event-stream; charset=utf-8' })
      res.end(
        'event: meta\ndata: {"conversation_id":42,"user_message_id":405,"guidance_stage":"scaffold_hint"}\n\n'
        + 'event: chunk\ndata: {"content":"很好，那你能把这一步写成加速度的定义式吗？"}\n\n'
        + 'event: done\ndata: {"message_id":406,"content":"很好，那你能把这一步写成加速度的定义式吗？","suggested_replies":[]}\n\n',
      )
      return
    }

    // Question Profile P1 endpoints
    if (pathname === '/api/question-profile/me/preferences' && req.method === 'GET') {
      if (state.user.role !== 'student') return sendJson(403, { detail: '仅限学生本人' })
      return sendJson(200, state.preferences, { ETag: `"pref-${state.preferences.revision}"` })
    }
    if (pathname === '/api/question-profile/me/preferences' && req.method === 'PUT') {
      const expected = `"pref-${state.preferences.revision}"`
      if (req.headers['if-match'] !== expected) {
        return sendJson(409, { detail: 'revision mismatch' })
      }
      const body = JSON.parse(rawBody.toString('utf8'))
      if (body.record_enabled && !state.preferences.global_enabled) {
        return sendJson(403, { detail: '试点当前已暂停' })
      }
      state.preferences = {
        ...state.preferences,
        record_enabled: Boolean(body.record_enabled),
        teacher_share_enabled: false,
        history_enabled: false,
        revision: state.preferences.revision + 1,
        updated_at: new Date().toISOString(),
      }
      return sendJson(200, state.preferences, { ETag: `"pref-${state.preferences.revision}"` })
    }
    if (pathname === '/api/question-profile/me' && req.method === 'GET') {
      const subject = url.searchParams.get('subject') || '物理'
      return sendJson(200, buildSummary(subject))
    }
    if (pathname === '/api/question-profile/me/evidence' && req.method === 'GET') {
      const subject = url.searchParams.get('subject') || '物理'
      return sendJson(200, {
        items: state.evidenceBySubject[subject] || [],
        next_cursor: null,
        has_more: false,
      })
    }
    if (pathname.startsWith('/api/question-profile/me/evidence/') && req.method === 'PATCH') {
      const id = Number(pathname.split('/').pop())
      if (state.failNextPatch409) {
        state.failNextPatch409 = false
        for (const list of Object.values(state.evidenceBySubject)) {
          const hit = list.find((item) => item.id === id)
          if (hit) hit.revision += 1
        }
        return sendJson(409, { detail: '证据版本已变更' })
      }
      const body = JSON.parse(rawBody.toString('utf8'))
      for (const list of Object.values(state.evidenceBySubject)) {
        const hit = list.find((item) => item.id === id)
        if (hit) {
          if (String(req.headers['if-match']) !== String(hit.revision)) {
            return sendJson(409, { detail: '证据版本冲突' })
          }
          if (body.action === 'correct') {
            hit.correction_code = body.reason_code
            hit.source_status = body.reason_code === 'from_teacher_or_template' ? 'teacher_template' : hit.source_status
          } else if (body.action === 'undo_correction') {
            hit.correction_code = null
            hit.source_status = 'self_explicit'
          }
          hit.revision += 1
          return sendJson(200, hit, { ETag: String(hit.revision) })
        }
      }
      return sendJson(404, { detail: 'not found' })
    }
    if (pathname.startsWith('/api/question-profile/me/evidence/') && req.method === 'DELETE') {
      const id = Number(pathname.split('/').pop())
      for (const subject of Object.keys(state.evidenceBySubject)) {
        state.evidenceBySubject[subject] = state.evidenceBySubject[subject].filter((item) => item.id !== id)
      }
      res.writeHead(204, { 'Cache-Control': 'no-store' })
      res.end()
      return
    }
    if (pathname === '/api/question-profile/me/evidence' && req.method === 'DELETE') {
      const scope = url.searchParams.get('scope')
      const subject = url.searchParams.get('subject')
      if (scope === 'all') {
        const expected = `"pref-${state.preferences.revision}"`
        if (req.headers['if-match'] !== expected || Number(url.searchParams.get('generation')) !== state.preferences.generation) {
          return sendJson(409, { detail: 'generation or revision mismatch' })
        }
        state.evidenceBySubject = { 物理: [], 语文: [] }
        state.preferences.generation += 1
        state.preferences.revision += 1
        res.writeHead(204, { 'Cache-Control': 'no-store' })
        res.end()
        return
      }
      if (subject) {
        state.evidenceBySubject[subject] = []
        state.preferences.revision += 1
        res.writeHead(204, { 'Cache-Control': 'no-store' })
        res.end()
        return
      }
      return sendJson(422, { detail: '必须指定 subject 或 scope=all' })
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
  // 1. Desktop (1440x900): Default-off -> Opt-in -> Ready & Evidence -> Correction 409 & Undo -> Source jump & Suggested Reply origin
  {
    const { context, page, errors } = await openContext({ width: 1440, height: 900 })
    await page.goto('/student/growth')
    const card = page.locator('.qp-panel')
    await expect(card).toBeVisible()
    await expect(card).toContainText('我的提问记录')
    await expect(card).toContainText('○ 默认关闭')
    await expect(page.getByRole('button', { name: '开启提问记录' })).toBeVisible()
    await assertNoHorizontalOverflow(page, 'desktop default-off')
    await shot(page, '01-desktop-default-off')

    // Verify no profile data persisted in localStorage/sessionStorage
    const storageDump = await page.evaluate(() => JSON.stringify({ ls: { ...localStorage }, ss: { ...sessionStorage } }))
    assert.doesNotMatch(storageDump, /上抛小球|question_profile|evidence_json/, 'no profile data may be cached offline')

    // Opt-in
    await page.getByRole('button', { name: '开启提问记录' }).click()
    await expect(card).toContainText('● 记录已开启')
    await expect(card).toContainText('近四周物理，三道可以对照的题里，有两道你在提示前说出了依据')
    await expect(card).toContainText('提示后补充（非独立理解）')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).click()
    await expect(card).toContainText('竖直上抛小球最高点速度与加速度')
    await expect(card).toContainText('题图不够清楚，无法核实锚点，暂未纳入近期总结')
    await shot(page, '02-desktop-ready-evidence')

    // 409 conflict preserves selected correction -> refresh -> save -> undo
    state.failNextPatch409 = true
    await page.getByRole('button', { name: '纠正这条记录' }).first().click()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await expect(corrDialog).toBeVisible()
    await corrDialog.getByText('这句话来自老师或课堂模板').click()
    await corrDialog.getByRole('button', { name: '保存更正' }).click()
    await expect(corrDialog).toContainText('这条记录的版本已变化')
    await expect(corrDialog.locator('input[value="from_teacher_or_template"]')).toBeChecked()
    await corrDialog.getByRole('button', { name: '刷新最新版本' }).click()
    await expect(corrDialog.locator('input[value="from_teacher_or_template"]')).toBeChecked()
    await corrDialog.getByRole('button', { name: '保存更正' }).click()
    await expect(corrDialog).toBeHidden()
    await expect(card).toContainText('✓ 已更正')
    await expect(card).toContainText('这个学科暂时只有少量可核对的记录')

    // Undo correction
    await page.getByRole('button', { name: '撤销更正' }).click()
    await expect(card).toContainText('近四周物理，三道可以对照的题里')

    // Source location round-trip + suggested reply question_input_origin
    await page.getByRole('button', { name: '定位原对话' }).first().click()
    await page.waitForURL(/\/student\?.*conversation_id=42/)
    const located = page.locator('#msg-401')
    await expect(located).toBeVisible()
    await expect(located).toHaveClass(/message-body--located/)
    await expect(page.getByRole('button', { name: '返回提问记录' })).toBeVisible()

    // Click suggested reply chip -> verify question_input_origin sent
    await page.getByRole('button', { name: '变化方向还是向下' }).click()
    await expect(page.getByText('很好，那你能把这一步写成加速度的定义式吗？', { exact: true })).toBeVisible()
    assert.equal(state.chatPosts.length, 1)
    assert.equal(
      state.chatPosts[0].question_input_origin,
      JSON.stringify({ kind: 'assistant_option', source_assistant_message_id: 402, option_index: 0 }),
    )
    assert.equal(state.chatPosts[0].history_opt_out, null)

    // Normal typed message -> verify question_input_origin omitted
    const composer = page.getByRole('textbox', { name: '输入你的问题或当前思路' })
    await composer.fill('我按定义式算出来加速度方向向下。')
    await page.getByRole('button', { name: '发送问题', exact: true }).click()
    await expect.poll(() => state.chatPosts.length).toBe(2)
    assert.equal(state.chatPosts[1].question_input_origin, null)

    // Return to growth page
    await page.getByRole('button', { name: '返回提问记录' }).click()
    await page.waitForURL(/\/student\/growth/)
    await expect(page.locator('#qp-evidence-list')).toBeVisible()

    assert.deepEqual(errors, [])
    console.log('PASS desktop full workflow')
    await context.close()
  }

  // 2. Mobile portrait (360x780, touch) + soft keyboard viewport shrink (360x440)
  {
    const { context, page, errors } = await openContext({ width: 360, height: 780 }, true)
    await page.goto('/student/growth')
    const card = page.locator('.qp-panel')
    await expect(card).toBeVisible()
    await assertNoHorizontalOverflow(page, 'mobile 360 initial')

    // Touch target size check
    const expandBtn = page.getByRole('button', { name: /展开核对逐条记录/ })
    const btnBox = await expandBtn.boundingBox()
    assert.ok(btnBox && btnBox.height >= 44, `mobile expand button height must be >= 44px, got ${btnBox?.height}`)

    await expandBtn.tap()
    await expect(card).toContainText('竖直上抛小球最高点速度与加速度')
    await assertNoHorizontalOverflow(page, 'mobile 360 expanded evidence')
    await shot(page, '03-mobile-360-evidence')

    // Open correction dialog under simulated soft keyboard height (360x440)
    await page.getByRole('button', { name: '纠正这条记录' }).first().tap()
    const corrDialog = page.getByRole('dialog', { name: '纠正这条提问记录' })
    await expect(corrDialog).toBeVisible()
    await page.setViewportSize({ width: 360, height: 440 })
    const saveBtnBox = await corrDialog.getByRole('button', { name: '保存更正' }).boundingBox()
    assert.ok(saveBtnBox && saveBtnBox.y + saveBtnBox.height <= 440, 'dialog footer actions must stay reachable under soft-keyboard height')
    await assertNoHorizontalOverflow(page, 'mobile 360 soft-keyboard dialog')
    await shot(page, '04-mobile-360-correction-dialog')
    await corrDialog.getByRole('button', { name: '取消' }).tap()
    await page.setViewportSize({ width: 360, height: 780 })

    // Verify P2/P3 switches disabled in privacy settings
    await page.getByRole('button', { name: '隐私与开关设置' }).tap()
    const settingsDialog = page.getByRole('dialog', { name: '提问记录隐私与开关设置' })
    await expect(settingsDialog).toBeVisible()
    await expect(settingsDialog).toContainText('分享给任课老师')
    await expect(settingsDialog).toContainText('用于后续提示')
    await shot(page, '05-mobile-360-privacy-settings')

    assert.deepEqual(errors, [])
    console.log('PASS mobile 360 portrait + soft keyboard')
    await context.close()
  }

  // 3. Tablet portrait (768x1024, touch): Sparse/collecting state on 语文
  {
    const { context, page, errors } = await openContext({ width: 768, height: 1024 }, true)
    await page.goto('/student/growth')
    const card = page.locator('.qp-panel')
    await expect(card).toBeVisible()
    await page.getByRole('tab', { name: '语文' }).tap()
    await expect(card).toContainText('这个学科暂时只有少量可核对的记录')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await expect(card).toContainText('小说段落反讽语句对照')
    await expect(card).toContainText('来自推荐追问')
    await expect(card).toContainText('仅确认收到（不代表已理解）')
    await assertNoHorizontalOverflow(page, 'tablet portrait 768x1024')
    await shot(page, '06-tablet-portrait-768-collecting')
    assert.deepEqual(errors, [])
    console.log('PASS tablet portrait 768x1024')
    await context.close()
  }

  // 4. Tablet landscape (1024x768, touch): Located chat + single delete + global-off opt-out/delete-all
  {
    const { context, page, errors } = await openContext({ width: 1024, height: 768 }, true)
    await page.goto('/student/growth')
    await page.getByRole('button', { name: /展开核对逐条记录/ }).tap()
    await assertNoHorizontalOverflow(page, 'tablet landscape 1024x768 growth')
    await shot(page, '07-tablet-landscape-1024-evidence')

    // Locate chat on tablet landscape
    await page.getByRole('button', { name: '定位原对话' }).first().tap()
    await page.waitForURL(/\/student\?.*conversation_id=42/)
    await expect(page.locator('#msg-401')).toHaveClass(/message-body--located/)
    await assertNoHorizontalOverflow(page, 'tablet landscape 1024x768 chat')
    await shot(page, '08-tablet-landscape-1024-located-chat')
    await page.getByRole('button', { name: '返回提问记录' }).tap()
    await page.waitForURL(/\/student\/growth/)

    // Single item delete
    await page.getByRole('button', { name: '删除这条' }).nth(1).tap()
    const delDialog = page.getByRole('dialog', { name: '删除这条提问记录' })
    await expect(delDialog).toContainText('原有')
    await delDialog.getByRole('button', { name: '确认删除' }).tap()
    await expect(page.locator('.qp-evidence-card')).toHaveCount(1)

    // Global pilot closed -> still allows opt-out & delete-all
    state.preferences.global_enabled = false
    state.preferences.global_mode = 'off'
    await page.reload()
    const card = page.locator('.qp-panel')
    await expect(card).toContainText('○ 试点已暂停')
    await expect(page.getByRole('button', { name: '关闭我的记录' })).toBeVisible()
    await expect(page.getByRole('button', { name: '删除我的提问记录' })).toBeVisible()
    await shot(page, '09-tablet-landscape-global-off')

    await page.getByRole('button', { name: '删除我的提问记录' }).tap()
    const delAllDialog = page.getByRole('dialog', { name: '删除我的全部提问记录' })
    const confirmBtn = delAllDialog.getByRole('button', { name: '确认删除' })
    await expect(confirmBtn).toBeDisabled()
    await delAllDialog.getByText('我确认删除全部提问记录').tap()
    await expect(confirmBtn).toBeEnabled()
    await confirmBtn.tap()
    await expect(delAllDialog).toBeHidden()
    assert.equal(state.evidenceBySubject['物理'].length, 0)
    assert.equal(state.evidenceBySubject['语文'].length, 0)

    assert.deepEqual(errors, [])
    console.log('PASS tablet landscape 1024x768 + global-off delete')
    await context.close()
  }

  // 5. Account switch isolation & Teacher role isolation
  {
    state = createInitialState()
    state.preferences.record_enabled = true
    const { context, page, errors } = await openContext({ width: 1024, height: 768 })
    await page.goto('/student/growth')
    await expect(page.locator('.qp-panel')).toContainText('近四周物理，三道可以对照的题里')

    // Simulate cross-tab auth boundary change (logout/switch)
    await page.evaluate(() => {
      window.dispatchEvent(new StorageEvent('storage', { key: 'studyagent-login-generation', newValue: 'switch:test' }))
    })
    await expect(page.locator('.qp-panel')).toHaveCount(0)
    assert.deepEqual(errors, [])
    await context.close()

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
    console.log('PASS account switch isolation + teacher role isolation')
    await teacherRun.context.close()
  }
} finally {
  await browser.close()
  server.close()
}
