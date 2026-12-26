import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

import {
  canStudentEnableRecording,
  clearGrowthReturnState,
  consumeGrowthReturnState,
  formatAbstainReason,
  formatActionLabel,
  formatCorrectionBadge,
  formatSourceStatus,
  formatUptakeStatus,
  isGlobalProfileEnabled,
  isValidQuestionInputOrigin,
  parsePositiveIntQuery,
  resolvePilotSubjects,
  resolveRevisionTag,
  saveGrowthReturnState,
} from '../src/utils/questionProfile.ts'

// 1. Pure helper checks
assert.equal(
  isValidQuestionInputOrigin({ kind: 'assistant_option', source_assistant_message_id: 42, option_index: 0 }),
  true,
)
assert.equal(
  isValidQuestionInputOrigin({ kind: 'assistant_option', source_assistant_message_id: 0, option_index: 0 }),
  false,
)
assert.equal(
  isValidQuestionInputOrigin({ kind: 'assistant_option', source_assistant_message_id: 42, option_index: -1 }),
  false,
)
assert.equal(
  isValidQuestionInputOrigin({ kind: 'self_typed', source_assistant_message_id: 42, option_index: 0 }),
  false,
)

assert.equal(resolveRevisionTag('"rev-3"', 3), '"rev-3"')
assert.equal(resolveRevisionTag(null, 5), '5')
assert.deepEqual(resolvePilotSubjects(null), ['物理', '语文'])
assert.deepEqual(
  resolvePilotSubjects({
    record_enabled: false,
    teacher_share_enabled: false,
    history_enabled: false,
    pilot_subjects: ['物理', '语文'],
    generation: 1,
    revision: 1,
  }),
  ['物理', '语文'],
)
assert.equal(
  isGlobalProfileEnabled({
    record_enabled: true,
    teacher_share_enabled: false,
    history_enabled: false,
    global_enabled: false,
    generation: 1,
    revision: 1,
  }),
  false,
)
assert.equal(
  canStudentEnableRecording({
    record_enabled: false,
    teacher_share_enabled: false,
    history_enabled: false,
    global_enabled: true,
    pilot_eligible: false,
    generation: 1,
    revision: 1,
  }),
  false,
)

assert.equal(formatActionLabel('verify'), '核验思路')
assert.equal(formatActionLabel('compare'), '对照方法')
assert.equal(formatSourceStatus('assistant_option'), '来自推荐追问')
assert.match(formatUptakeStatus('acknowledge_only'), /不代表已理解/)
assert.match(formatCorrectionBadge('solved_on_paper'), /不升为独立迁移/)
assert.match(formatAbstainReason('unclear_image'), /暂未纳入近期总结/)
assert.equal(parsePositiveIntQuery('42'), 42)
assert.equal(parsePositiveIntQuery('0'), null)
assert.equal(parsePositiveIntQuery('abc'), null)

// Account-scoped return state isolation
clearGrowthReturnState()
saveGrowthReturnState({ ownerId: 101, scrollY: 320, subject: '物理', expandedEvidenceId: 9 })
assert.equal(consumeGrowthReturnState(202), null, 'another account must never read student 101 return state')
saveGrowthReturnState({ ownerId: 101, scrollY: 320, subject: '物理', expandedEvidenceId: 9 })
const restored = consumeGrowthReturnState(101)
assert.deepEqual(restored, { ownerId: 101, scrollY: 320, subject: '物理', expandedEvidenceId: 9 })
assert.equal(consumeGrowthReturnState(101), null, 'return state should be single-use')

// 2. API contract tests via bundled api.ts
const dir = await mkdtemp(join(tmpdir(), 'studyagent-qp-api-test-'))
try {
  await build({
    entryPoints: [new URL('../src/utils/api.ts', import.meta.url).pathname],
    outfile: join(dir, 'api.mjs'),
    bundle: true,
    format: 'esm',
    platform: 'browser',
    define: { 'import.meta.env': JSON.stringify({ BASE_URL: '/', VITE_API_BASE_URL: '/api' }) },
  })
  globalThis.window = {
    setTimeout,
    clearTimeout,
    localStorage: { getItem: () => '' },
    location: { origin: 'http://test.local' },
  } as any
  const apiModule = await import(pathToFileURL(join(dir, 'api.mjs')).href)

  const recorded: Array<{ method: string; url: string; headers: Record<string, string>; params?: unknown; data?: unknown }> = []
  apiModule.api.defaults.adapter = async (config: any) => {
    const headers: Record<string, string> = {}
    const rawHeaders = typeof config.headers?.toJSON === 'function' ? config.headers.toJSON() : (config.headers || {})
    for (const [k, v] of Object.entries(rawHeaders)) {
      if (v !== undefined) headers[k.toLowerCase()] = String(v)
    }
    recorded.push({
      method: String(config.method || 'get').toUpperCase(),
      url: String(config.url || ''),
      headers,
      params: config.params,
      data: typeof config.data === 'string' ? JSON.parse(config.data) : config.data,
    })

    if (config.url === '/question-profile/me/preferences' && config.method === 'get') {
      return {
        status: 200,
        statusText: 'OK',
        headers: { etag: '"pref-v2"' },
        config,
        data: {
          record_enabled: false,
          teacher_share_enabled: false,
          history_enabled: false,
          global_enabled: true,
          pilot_subjects: ['物理', '语文'],
          generation: 2,
          revision: 2,
        },
      }
    }
    if (config.url === '/question-profile/me/preferences' && config.method === 'put') {
      return {
        status: 200,
        statusText: 'OK',
        headers: { etag: '"pref-v3"' },
        config,
        data: {
          record_enabled: true,
          teacher_share_enabled: false,
          history_enabled: false,
          global_enabled: true,
          pilot_subjects: ['物理', '语文'],
          generation: 2,
          revision: 3,
        },
      }
    }
    if (config.url === '/question-profile/me' && config.method === 'get') {
      return {
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        data: {
          subject: '物理',
          status: 'collecting',
          window_days: 28,
          distinct_tasks: 1,
          known_tasks: 1,
          observations: [],
        },
      }
    }
    if (config.url === '/question-profile/me/evidence' && config.method === 'get') {
      return {
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        data: {
          items: [
            {
              id: 77,
              occurred_at: '2026-12-26T08:00:00Z',
              task_label: '上抛球最高点分析',
              actions: ['verify'],
              source_status: 'self_explicit',
              uptake_status: 'apply',
              revision: 4,
              conversation_id: 12,
              user_message_id: 95,
            },
          ],
          next_cursor: 'opaque-cursor-1',
          has_more: true,
        },
      }
    }
    if (config.url === '/question-profile/me/evidence/77' && config.method === 'patch') {
      return {
        status: 200,
        statusText: 'OK',
        headers: { etag: '"ev-5"' },
        config,
        data: {
          id: 77,
          occurred_at: '2026-12-26T08:00:00Z',
          task_label: '上抛球最高点分析',
          actions: ['verify'],
          source_status: 'teacher_template',
          uptake_status: 'apply',
          correction_code: 'from_teacher_or_template',
          can_undo_correction: true,
          revision: 5,
          conversation_id: 12,
          user_message_id: 95,
        },
      }
    }
    return { status: 204, statusText: 'No Content', headers: {}, config, data: '' }
  }

  const prefs = await apiModule.fetchQuestionProfilePreferences()
  assert.equal(prefs.etag, '"pref-v2"')
  const updatedPrefs = await apiModule.updateQuestionProfilePreferences({ record_enabled: true, teacher_share_enabled: false, history_enabled: false }, prefs.etag)
  assert.equal(updatedPrefs.etag, '"pref-v3"')
  assert.equal(recorded[1].headers['if-match'], '"pref-v2"')
  assert.equal(recorded[1].headers['cache-control'], 'no-store')

  const summary = await apiModule.fetchQuestionProfileSummary('物理')
  assert.equal(summary.status, 'collecting')
  const page = await apiModule.fetchQuestionProfileEvidence('物理', { cursor: 'cur-0', limit: 99 })
  assert.equal(recorded[3].params.limit, 30, 'evidence page limit must clamp to 30')
  assert.equal(page.items[0].etag, '4')

  const patched = await apiModule.patchQuestionProfileEvidence(
    77,
    { action: 'correct', reason_code: 'from_teacher_or_template' },
    '4',
  )
  assert.equal(patched.etag, '"ev-5"')
  assert.equal(recorded[4].headers['if-match'], '4')

  await apiModule.deleteQuestionProfileEvidenceItem(77, '"ev-5"')
  assert.equal(recorded[5].method, 'DELETE')
  assert.equal(recorded[5].url, '/question-profile/me/evidence/77')
  assert.equal(recorded[5].headers['if-match'], '"ev-5"')

  await assert.rejects(
    apiModule.deleteQuestionProfileSubjectEvidence('   ', '"pref-v3"'),
    /必须指定有效学科/,
    'missing subject must never become delete-all',
  )

  await apiModule.deleteQuestionProfileSubjectEvidence('物理', '"pref-v3"')
  assert.deepEqual(recorded[6].params, { subject: '物理' })

  await apiModule.deleteAllQuestionProfileEvidence('"pref-v3"', 2)
  assert.deepEqual(recorded[7].params, { scope: 'all', generation: 2 })
  assert.equal(recorded[7].headers['if-match'], '"pref-v3"')

  // Verify streamChat omits question_input_origin by default and attaches when valid
  globalThis.fetch = async (_url, options) => {
    const body = options?.body as FormData
    assert.equal(body.has('question_input_origin'), false, 'default chat send must omit question_input_origin')
    assert.equal(body.has('history_opt_out'), false, 'P1 must not send P3 history_opt_out')
    return new Response('event: done\ndata: {"content":"先看题干给了哪些已知量？"}\n\n')
  }
  await apiModule.streamChat({ subject: '物理', message: '这题怎么分析？' }, () => {})

  globalThis.fetch = async (_url, options) => {
    const body = options?.body as FormData
    assert.equal(
      body.get('question_input_origin'),
      JSON.stringify({ kind: 'assistant_option', source_assistant_message_id: 501, option_index: 2 }),
    )
    return new Response('event: done\ndata: {"content":"说说你对受力方向的判断。"}\n\n')
  }
  await apiModule.streamChat({
    subject: '物理',
    message: '先帮我检查受力分析',
    question_input_origin: { kind: 'assistant_option', source_assistant_message_id: 501, option_index: 2 },
  }, () => {})
} finally {
  await rm(dir, { recursive: true, force: true })
}

// 3. Guardrail assertions on Vue sources
const testDir = dirname(fileURLToPath(import.meta.url))
const growthSource = await readFile(resolve(testDir, '../src/views/StudentGrowth.vue'), 'utf8')
const cardSource = await readFile(resolve(testDir, '../src/components/QuestionProfileCard.vue'), 'utf8')
const chatSource = await readFile(resolve(testDir, '../src/views/StudentChat.vue'), 'utf8')

assert.match(growthSource, /<QuestionProfileCard v-if="isStudent" \/>/, 'teacher growth page must not mount student question profile card')
assert.doesNotMatch(cardSource, /localStorage\.setItem|sessionStorage\.setItem/, 'question profile UI must not persist profile data offline')
assert.match(cardSource, /分享给任课老师[\s\S]*?:model-value="false" disabled/, 'P2 teacher share must stay disabled in P1')
assert.match(cardSource, /用于后续提示[\s\S]*?:model-value="false" disabled/, 'P3 history prompt must stay disabled in P1')
assert.match(cardSource, /SESSION_EXPIRED_EVENT/, 'profile card must clear memory on session expiry')
assert.match(cardSource, /GENERATION_KEY/, 'profile card must clear memory on cross-tab auth boundary change')
assert.doesNotMatch(chatSource, /history_opt_out/, 'P1 chat must not implement P3 history_opt_out')
assert.match(chatSource, /authStore\.user\?\.role === 'student'[\s\S]*?kind: 'assistant_option'/, 'only student suggested-reply clicks attach question_input_origin')

console.log('questionProfile unit + API contract + guardrails: passed')
