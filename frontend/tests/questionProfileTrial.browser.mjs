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
  let releaseGate
  const promise = new Promise((res) => { releaseGate = res })
  return { promise, release: () => releaseGate() }
}

function createState() {
  return {
    user: {
      id: 2101,
      username: 'stu_trial_a',
      full_name: '测试学生甲',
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
    ratings: {
      'obs-phy-conv-1': null,
      'obs-phy-task-2': null,
    },
    feedbackRevisions: {
      'obs-phy-conv-1': 0,
      'obs-phy-task-2': 0,
    },
    summaryCoverageTruncated: false,
    failNextFeedback409: false,
    failNextFeedback503: false,
    feedbackGate: null,
    adminStudentGates: {},
    adminStudentError: {},
    adminSummaries: {
      '2101:物理': {
        status: 'ready',
        window_days: 28,
        distinct_tasks: 0,
        known_tasks: 0,
        distinct_conversations: 6,
        known_conversations: 5,
        observations: [
          {
            observation_id: 'must-strip-in-admin',
            action: 'explain',
            description: '近四周物理，5次可核对的对话中，有3次出现过「追问原因或依据」。',
            source_count: 5,
            supporting_tasks: 3,
            after_hint: null,
            unit: 'conversation',
            evidence_ids: [701, 702],
            rating: 'accurate',
            comparison: {
              previous: { known_tasks: 2, supporting_tasks: 1 },
              recent: { known_tasks: 3, supporting_tasks: 2 },
            },
          },
        ],
        coverage_truncated: true,
        records_may_be_incomplete: false,
        updated_at: '2026-12-27T08:30:00+00:00',
      },
      '2101:语文': {
        status: 'collecting',
        window_days: 28,
        distinct_tasks: 0,
        known_tasks: 0,
        distinct_conversations: 2,
        known_conversations: 1,
        observations: [],
        coverage_truncated: false,
        records_may_be_incomplete: false,
        updated_at: '2026-12-27T08:00:00+00:00',
      },
      '2102:物理': {
        status: 'disabled',
        window_days: 28,
        distinct_tasks: 0,
        known_tasks: 0,
        distinct_conversations: 0,
        known_conversations: 0,
        observations: [],
        coverage_truncated: false,
        records_may_be_incomplete: false,
        updated_at: null,
      },
    },
    users: [
      {
        id: 2101,
        username: 'stu_trial_a',
        full_name: '测试学生甲',
        role: 'student',
        grade: 1,
        grade_label: '高一',
        is_graduated: false,
        is_active: true,
        classroom_name: '3班',
        classroom_label: '高一（3）班',
        must_change_password: false,
        chat_banned: false,
      },
      {
        id: 2102,
        username: 'stu_trial_b',
        full_name: '测试学生乙',
        role: 'student',
        grade: 1,
        grade_label: '高一',
        is_graduated: false,
        is_active: true,
        classroom_name: '3班',
        classroom_label: '高一（3）班',
        must_change_password: false,
        chat_banned: false,
      },
      {
        id: 2201,
        username: 'teacher_demo',
        full_name: '测试物理老师',
        role: 'teacher',
        grade: null,
        grade_label: null,
        is_graduated: false,
        is_active: true,
        classroom_name: null,
        classroom_label: null,
        must_change_password: false,
        chat_banned: false,
      },
    ],
    evidenceBySubject: {
      物理: [
        {
          id: 701,
          occurred_at: '2026-12-27T08:20:00+00:00',
          task_label: '题目关系待确认',
          actions: ['追问原因或依据'],
          source_status: 'student_typed_source_unknown',
          uptake_status: 'apply',
          revision: 1,
          correction_code: null,
          conversation_id: 91,
          user_message_id: 901,
        },
      ],
      语文: [],
    },
    apiLog: [],
    prefPuts: [],
    feedbackPuts: [],
  }
}

let state = createState()

function parseIfMatch(header) {
  if (!header) return null
  let value = String(header).trim()
  if (value.startsWith('"') && value.endsWith('"')) value = value.slice(1, -1)
  if (!/^\d+$/.test(value)) return NaN
  return Number(value)
}

function buildStudentSummary(subject) {
  if (!state.preferences.record_enabled || !state.preferences.pilot_available) {
    return {
      status: 'disabled',
      window_days: 28,
      distinct_tasks: 0,
      known_tasks: 0,
      distinct_conversations: 0,
      known_conversations: 0,
      observations: [],
      coverage_truncated: false,
      records_may_be_incomplete: false,
      updated_at: null,
    }
  }
  if (subject === '语文') {
    return {
      status: 'collecting',
      window_days: 28,
      distinct_tasks: 0,
      known_tasks: 0,
      distinct_conversations: 2,
      known_conversations: 1,
      observations: [],
      coverage_truncated: false,
      records_may_be_incomplete: false,
      updated_at: '2026-12-27T08:00:00+00:00',
    }
  }
  return {
    status: 'ready',
    window_days: 28,
    distinct_tasks: 3,
    known_tasks: 3,
    distinct_conversations: 6,
    known_conversations: 5,
    observations: [
      {
        observation_id: 'obs-phy-conv-1',
        action: 'explain',
        description: '近四周物理，5次可核对的对话中，有3次出现过「追问原因或依据」。',
        source_count: 5,
        supporting_tasks: 3,
        after_hint: null,
        unit: 'conversation',
        evidence_ids: [701],
        rating: state.ratings['obs-phy-conv-1'],
        feedback_revision: state.feedbackRevisions['obs-phy-conv-1'],
        comparison: {
          previous: { known_tasks: 2, supporting_tasks: 1 },
          recent: { known_tasks: 3, supporting_tasks: 2 },
        },
      },
      {
        observation_id: 'obs-phy-task-2',
        action: 'verify',
        description: '近四周物理，3道可核对的题中，有2道出现过「核验判断」。',
        source_count: 3,
        supporting_tasks: 2,
        after_hint: true,
        evidence_ids: [701],
        rating: state.ratings['obs-phy-task-2'],
        feedback_revision: state.feedbackRevisions['obs-phy-task-2'],
      },
    ],
    coverage_truncated: state.summaryCoverageTruncated,
    records_may_be_incomplete: false,
    updated_at: '2026-12-27T08:30:00+00:00',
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
    state.apiLog.push({
      method: req.method,
      path: pathname + url.search,
      cacheControl: req.headers['cache-control'] || null,
      ifMatch: req.headers['if-match'] || null,
    })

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
        total_points: 160,
        level: 3,
        next_level_points: 250,
        current_streak_days: 3,
        longest_streak_days: 5,
        badges: ['追问能手'],
        counters: {},
        has_unread_praise: false,
      })
    }
    if (pathname === '/api/incentive/me/report') {
      return sendJson(200, {
        period: 'week',
        event_counts: { followup_answered: 6 },
        subject_points: { 物理: 110, 语文: 50 },
        daily_points: [
          { date: '2026-12-25', points: 40 },
          { date: '2026-12-26', points: 60 },
          { date: '2026-12-27', points: 60 },
        ],
        followup_rate: 0.75,
        early_resolve_rate: 0.67,
        narrative: '近期保持了稳定的物理与语文追问习惯。',
      })
    }
    if (pathname === '/api/incentive/me/praises') return sendJson(200, [])
    if (pathname === '/api/admin/users' && req.method === 'GET') return sendJson(200, state.users)
    if (pathname === '/api/admin/classrooms' && req.method === 'GET') {
      return sendJson(200, [{ id: 1, grade: 1, name: '3班', label: '高一（3）班' }])
    }

    if (pathname === '/api/question-profile/me/preferences' && req.method === 'GET') {
      if (state.user.role !== 'student') return sendJson(403, { detail: '仅限学生本人' })
      return sendJson(200, state.preferences, { ETag: `"${state.preferences.revision}"` })
    }
    if (pathname === '/api/question-profile/me/preferences' && req.method === 'PUT') {
      const expected = parseIfMatch(req.headers['if-match'])
      if (expected !== state.preferences.revision) return sendJson(409, { detail: '记录已更新，请刷新后重试' })
      const body = JSON.parse(rawBody.toString('utf8'))
      state.prefPuts.push(body)
      state.preferences = {
        ...state.preferences,
        record_enabled: Boolean(body.record_enabled),
        ai_enabled: Boolean(body.record_enabled && body.ai_enabled),
        teacher_share_enabled: false,
        history_enabled: false,
        generation: state.preferences.generation + 1,
        revision: state.preferences.revision + 1,
        notice_version: body.record_enabled ? (body.notice_version || 'question-profile-trial-v2') : null,
        updated_at: '2026-12-27T08:30:00+00:00',
      }
      return sendJson(200, state.preferences, { ETag: `"${state.preferences.revision}"` })
    }
    if (pathname === '/api/question-profile/me' && req.method === 'GET') {
      const subject = url.searchParams.get('subject') || '物理'
      return sendJson(200, buildStudentSummary(subject))
    }
    if (pathname === '/api/question-profile/me/evidence' && req.method === 'GET') {
      const subject = url.searchParams.get('subject') || '物理'
      return sendJson(200, { items: state.evidenceBySubject[subject] || [], next_cursor: null })
    }
    if (pathname === '/api/question-profile/me/feedback' && req.method === 'PUT') {
      const body = JSON.parse(rawBody.toString('utf8'))
      const expectedRev = parseIfMatch(req.headers['if-match'])
      state.feedbackPuts.push({ ...body, ifMatch: req.headers['if-match'] || null })
      if (state.feedbackGate) {
        const gate = state.feedbackGate
        state.feedbackGate = null
        await gate.promise
      }
      if (state.failNextFeedback409) {
        state.failNextFeedback409 = false
        return sendJson(409, { detail: '画像内容已更新，评价已过期' })
      }
      if (state.failNextFeedback503) {
        state.failNextFeedback503 = false
        return sendJson(503, { detail: '反馈服务暂时不可用' })
      }
      const currentRev = state.feedbackRevisions[body.observation_id] ?? 0
      if (expectedRev !== currentRev) {
        return sendJson(409, { detail: '评价版本已变化，请刷新后再试' })
      }
      state.ratings[body.observation_id] = body.rating
      state.feedbackRevisions[body.observation_id] = currentRev + 1
      return sendJson(200, {
        observation_id: body.observation_id,
        rating: body.rating,
        feedback_revision: state.feedbackRevisions[body.observation_id],
      })
    }
    const adminMatch = pathname.match(/^\/api\/question-profile\/admin\/students\/(\d+)$/)
    if (adminMatch && req.method === 'GET') {
      if (state.user.role !== 'admin') return sendJson(403, { detail: '仅限管理员' })
      const studentId = adminMatch[1]
      const subject = url.searchParams.get('subject') || '物理'
      const key = `${studentId}:${subject}`
      if (state.adminStudentGates[key]) {
        const gate = state.adminStudentGates[key]
        delete state.adminStudentGates[key]
        await gate.promise
      }
      if (state.adminStudentError[key]) {
        const errStatus = state.adminStudentError[key]
        delete state.adminStudentError[key]
        return sendJson(errStatus, { detail: `mock error ${errStatus}` })
      }
      const data = state.adminSummaries[key]
      if (!data) return sendJson(404, { detail: '未找到学生画像' })
      return sendJson(200, data)
    }

    return sendJson(404, { detail: 'unmocked: ' + pathname })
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

async function openContext(viewport, hasTouch = false, token = 'synthetic-trial-token') {
  const context = await browser.newContext({ baseURL: baseUrl, viewport, hasTouch, serviceWorkers: 'block' })
  await context.addInitScript((tok) => {
    localStorage.setItem('studyagent-access-token', tok)
    localStorage.setItem('studyagent-refresh-token', 'synthetic-refresh')
    localStorage.setItem('studyagent-campus-sso-session', '1')
    localStorage.setItem('studyagent-sidebar-collapsed', '1')
  }, token)
  const page = await context.newPage()
  const errors = []
  page.on('pageerror', (err) => errors.push(err.message))
  return { context, page, errors }
}

async function assertNoOverflow(page, label) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  assert.ok(overflow <= 2, `${label}: horizontal overflow (${overflow}px)`)
}

try {
  // Suite 1: Student opt-in notice (admin visible, teacher hidden, AI unchecked by default), opt-in local-only -> enable AI -> independently revoke AI -> observation feedback (keyboard, toggle, undo, reload, 409, stale subject switch)
  {
    const { context, page, errors } = await openContext({ width: 1440, height: 900 })
    await page.goto('/student/growth')
    const card = page.locator('.qp-panel')
    await expect(card).toContainText('试行版：新功能刚上线，可能还不稳定，判断也可能不准。')
    await expect(card).toContainText('欢迎反馈，也可随时关闭或删除记录。')
    await expect(card).toContainText('本人和管理员可见，教师暂不可见')
    const aiCheckbox = card.locator('.qp-ai-optin input[type="checkbox"]')
    await expect(aiCheckbox).not.toBeChecked()
    await expect(card).toContainText('每次只分析一条符合条件的新文字提问（不占答疑次数）')
    await expect(card).toContainText('不发送历史记录、图片、附件、模板和身份信息')
    await assertNoOverflow(page, 'desktop student opt-in')
    await shot(page, '01-student-desktop-optin')

    // Opt-in WITHOUT checking AI -> rule-only, notice_version = question-profile-trial-v2, ai_enabled = false
    await page.getByRole('button', { name: '开启提问记录' }).click()
    await expect(card).toContainText('● 记录已开启')
    await expect(card).toContainText('只用校内规则判断')
    assert.equal(state.prefPuts[0].ai_enabled, false)
    assert.equal(state.prefPuts[0].notice_version, 'question-profile-trial-v2')

    // Verify conversation-unit observation uses 对话/次 (not 道题), and task-unit uses 道
    const firstObs = card.locator('.qp-observation-card').nth(0)
    await expect(firstObs).toContainText('5次可核对的对话中，有3次出现过「追问原因或依据」')
    await expect(firstObs).toContainText('支持对话：3 次')
    await expect(firstObs).toContainText('可核对对话：5 次')
    await expect(firstObs).toContainText('次对话')
    const secondObs = card.locator('.qp-observation-card').nth(1)
    await expect(secondObs).toContainText('支持题数：2 道')
    await expect(secondObs).toContainText('可对照题数：3 道')

    // Keyboard feedback: focus 准 -> Enter -> 准 active -> switch to 不准 -> click 不准 again to undo -> click 准 and verify persistence across reload
    const accBtn = firstObs.getByRole('button', { name: /准$/ }).first()
    const inaccBtn = firstObs.getByRole('button', { name: /不准$/ })
    await accBtn.focus()
    await page.keyboard.press('Enter')
    await expect(accBtn).toHaveAttribute('aria-pressed', 'true')
    await expect(inaccBtn).toHaveAttribute('aria-pressed', 'false')

    await inaccBtn.click()
    await expect(inaccBtn).toHaveAttribute('aria-pressed', 'true')
    await expect(accBtn).toHaveAttribute('aria-pressed', 'false')

    await inaccBtn.click()
    await expect(inaccBtn).toHaveAttribute('aria-pressed', 'false')
    await expect(accBtn).toHaveAttribute('aria-pressed', 'false')
    assert.equal(state.feedbackPuts.at(-1).rating, null)
    assert.deepEqual(
      state.feedbackPuts.map((entry) => entry.ifMatch),
      ['0', '1', '2'],
      'sequential feedback clicks must send advancing If-Match feedback_revision headers',
    )

    await accBtn.click()
    await expect(accBtn).toHaveAttribute('aria-pressed', 'true')
    assert.equal(state.feedbackPuts.at(-1).ifMatch, '3')
    await shot(page, '02-student-desktop-ready-feedback')

    // Reload restores persisted rating
    await page.reload()
    await expect(page.locator('.qp-observation-card').nth(0).getByRole('button', { name: /准$/ }).first()).toHaveAttribute('aria-pressed', 'true')

    // 409 expired feedback -> shows expired alert + 刷新画像 button without mutating rating
    state.failNextFeedback409 = true
    const obs2Inacc = page.locator('.qp-observation-card').nth(1).getByRole('button', { name: /不准$/ })
    await obs2Inacc.click()
    await expect(page.locator('.qp-observation-card').nth(1)).toContainText('画像内容已更新，这条评价已过期')
    await expect(obs2Inacc).toHaveAttribute('aria-pressed', 'false')
    await page.locator('.qp-observation-card').nth(1).getByRole('button', { name: '刷新画像' }).click()
    await expect(page.locator('.qp-observation-card').nth(1)).not.toContainText('这条评价已过期')

    // Stale feedback response race across subject switch: delay feedback PUT on 物理 -> switch to 语文 -> release -> 语文 stays clean
    const fbGate = createGate()
    state.feedbackGate = fbGate
    await page.locator('.qp-observation-card').nth(1).getByRole('button', { name: /不准$/ }).click()
    await expect(page.locator('.qp-observation-card').nth(1)).toContainText('保存中…')
    await page.getByRole('tab', { name: '语文' }).click()
    await expect(card).toContainText('正在积累提问，记录足够后会自动更新')
    fbGate.release()
    await page.waitForTimeout(120)
    await expect(card).toContainText('正在积累提问，记录足够后会自动更新')

    // Independent AI toggle ON then OFF in Settings dialog (keeps record_enabled: true!)
    await page.getByRole('button', { name: '隐私与开关设置' }).click()
    const settingsDialog = page.getByRole('dialog', { name: '提问记录隐私与开关设置' })
    await expect(settingsDialog).toContainText('试行版：新功能刚上线，可能还不稳定，判断也可能不准。')
    await expect(settingsDialog).toContainText('学校 AI 分析新文字提问')
    await expect(settingsDialog).toContainText('从更改那一刻重新积累画像，旧摘要和相关反馈不再显示，原答疑对话保留')
    const aiSwitch = settingsDialog.locator('.qp-setting-row', { hasText: '学校 AI 分析新文字提问' }).locator('.el-switch')
    await aiSwitch.click()
    await expect(card).toContainText('学校 AI 分析已开')
    assert.equal(state.prefPuts.at(-1).record_enabled, true)
    assert.equal(state.prefPuts.at(-1).ai_enabled, true)
    await shot(page, '03-student-desktop-settings-ai')

    // Turn AI OFF independently while keeping recording ON
    await aiSwitch.click()
    await expect(card).toContainText('只用校内规则判断')
    assert.equal(state.prefPuts.at(-1).record_enabled, true)
    assert.equal(state.prefPuts.at(-1).ai_enabled, false)

    // Verify rolling 120-record coverage_truncated message
    state.summaryCoverageTruncated = true
    await settingsDialog.locator('.el-dialog__headerbtn').click()
    await page.getByRole('tab', { name: '物理' }).click()
    await expect(card).toContainText('最近 120 条记录统计')

    assert.deepEqual(errors, [])
    console.log('PASS trial suite 1: student opt-in, AI independent withdraw, conversation counts, feedback keyboard/undo/409/race')
    await context.close()
  }

  // Suite 2: Admin read-only personal summary in /admin/users + no feedback/evidence + stale student switch race + error clears prior student
  {
    state = createState()
    state.user = {
      id: 1,
      username: 'admin_demo',
      full_name: '测试管理员',
      role: 'admin',
      must_change_password: false,
      must_accept_user_notice: false,
    }
    const { context, page, errors } = await openContext({ width: 1440, height: 900 }, false, 'synthetic-admin-token')
    await page.goto('/admin/users')
    await expect(page.getByText('测试学生甲')).toBeVisible()
    // Teacher row must NOT have 提问画像 button
    const teacherRow = page.locator('.table-row', { hasText: '测试物理老师' })
    await expect(teacherRow.getByRole('button', { name: '提问画像' })).toHaveCount(0)

    // Open Student A summary
    const studentARow = page.locator('.table-row', { hasText: '测试学生甲' })
    const beforeOpenCount = state.apiLog.filter((e) => e.path.startsWith('/api/question-profile/admin/students/2101')).length
    await studentARow.getByRole('button', { name: '提问画像' }).click()
    const adminDialog = page.getByRole('dialog', { name: /学生提问画像（只读）.*测试学生甲/ })
    await expect(adminDialog).toContainText('试行版：新功能刚上线，可能还不稳定，判断也可能不准。')
    const afterOpenCount = state.apiLog.filter((e) => e.path.startsWith('/api/question-profile/admin/students/2101')).length
    assert.equal(afterOpenCount - beforeOpenCount, 1, 'opening admin summary dialog must send exactly one request')
    await expect(adminDialog).toContainText('可核对对话 5 / 6 次')
    await expect(adminDialog).toContainText('支持对话：3 次')
    await expect(adminDialog).toContainText('最近 120 条记录统计')
    // Must NEVER render feedback buttons or evidence controls
    await expect(adminDialog.getByRole('button', { name: /准$/ })).toHaveCount(0)
    await expect(adminDialog.getByRole('button', { name: /不准$/ })).toHaveCount(0)
    await expect(adminDialog).not.toContainText('纠正这条记录')
    await expect(adminDialog).not.toContainText('定位原对话')
    await assertNoOverflow(page, 'desktop admin read-only dialog')
    await shot(page, '04-admin-desktop-readonly-summary')

    // Switch subject to 语文 -> collecting copy
    await adminDialog.getByRole('tab', { name: '语文' }).click()
    await expect(adminDialog).toContainText('正在积累提问，记录足够后会自动更新')
    await adminDialog.getByRole('button', { name: '关闭' }).click()

    // Race test: delay Student A 物理 response -> close & open Student B (returns 403) -> release Student A -> Student B must NOT show Student A data!
    const studentAGate = createGate()
    state.adminStudentGates['2101:物理'] = studentAGate
    state.adminStudentError['2102:物理'] = 403
    await studentARow.getByRole('button', { name: '提问画像' }).click()
    await adminDialog.getByRole('button', { name: '关闭' }).click()

    const studentBRow = page.locator('.table-row', { hasText: '测试学生乙' })
    await studentBRow.getByRole('button', { name: '提问画像' }).click()
    const adminDialogB = page.getByRole('dialog', { name: /学生提问画像（只读）.*测试学生乙/ })
    await expect(adminDialogB).toContainText('尚未授权新版提问画像试行')
    studentAGate.release()
    await page.waitForTimeout(150)
    await expect(adminDialogB).not.toContainText('5次可核对的对话中')
    await expect(adminDialogB).toContainText('尚未授权新版提问画像试行')
    await adminDialogB.getByRole('button', { name: '关闭' }).click()

    // Verify cache-control: no-store sent on admin summary requests
    const adminCalls = state.apiLog.filter((e) => e.path.startsWith('/api/question-profile/admin/students/'))
    assert.ok(adminCalls.length >= 3)
    assert.ok(adminCalls.every((e) => e.cacheControl === 'no-store'))

    assert.deepEqual(errors, [])
    console.log('PASS trial suite 2: admin read-only summary, no feedback/evidence, race & failure isolation')
    await context.close()
  }

  // Suite 3: Tablet (1024x768) & Mobile (360x780) touch verification + screenshots
  {
    state = createState()
    state.preferences.record_enabled = true
    state.preferences.ai_enabled = true
    state.preferences.generation = 1
    state.preferences.revision = 1
    state.ratings['obs-phy-conv-1'] = 'accurate'

    const tab = await openContext({ width: 1024, height: 768 }, true)
    await tab.page.goto('/student/growth')
    await expect(tab.page.locator('.qp-panel')).toContainText('学校 AI 分析已开')
    await assertNoOverflow(tab.page, 'tablet landscape 1024x768 student')
    await shot(tab.page, '05-student-tablet-1024-ready')
    await tab.context.close()

    const mob = await openContext({ width: 360, height: 780 }, true)
    await mob.page.goto('/student/growth')
    const firstObs = mob.page.locator('.qp-observation-card').nth(0)
    const inaccBtn = firstObs.getByRole('button', { name: /不准$/ })
    const box = await inaccBtn.boundingBox()
    assert.ok(box && box.height >= 44, `mobile feedback touch target height must be >= 44px, got ${box?.height}`)
    await inaccBtn.tap()
    await expect(inaccBtn).toHaveAttribute('aria-pressed', 'true')
    await assertNoOverflow(mob.page, 'mobile 360x780 student feedback')
    await shot(mob.page, '06-student-mobile-360-feedback')
    await mob.context.close()

    // Admin tablet portrait check
    state.user = {
      id: 1,
      username: 'admin_demo',
      full_name: '测试管理员',
      role: 'admin',
      must_change_password: false,
      must_accept_user_notice: false,
    }
    const adminTab = await openContext({ width: 768, height: 1024 }, true, 'synthetic-admin-token')
    await adminTab.page.goto('/admin/users')
    await adminTab.page.locator('.table-row', { hasText: '测试学生甲' }).getByRole('button', { name: '提问画像' }).tap()
    await expect(adminTab.page.getByRole('dialog', { name: /学生提问画像（只读）/ })).toContainText('试行版：新功能刚上线，可能还不稳定，判断也可能不准。')
    await assertNoOverflow(adminTab.page, 'tablet portrait 768x1024 admin dialog')
    await shot(adminTab.page, '07-admin-tablet-768-readonly')
    await adminTab.context.close()

    console.log('PASS trial suite 3: tablet & mobile touch verification + screenshots')
  }
} finally {
  await browser.close()
  server.close()
}
