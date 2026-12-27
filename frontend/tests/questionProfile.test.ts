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
  formatActionLabel,
  formatCorrectionBadge,
  formatSourceStatus,
  formatUptakeStatus,
  isPilotAvailable,
  isValidQuestionInputOrigin,
  parsePositiveIntQuery,
  QUESTION_PROFILE_NOTICE_VERSION,
  resolveAvailableSubjects,
  resolveRevisionTag,
  saveGrowthReturnState,
  serializeQuestionInputOrigin,
  shouldShowQuestionProfileCard,
} from '../src/utils/questionProfile.ts'

// 1. Pure helper positive & negative checks (strict b0dc54c contract)
assert.equal(QUESTION_PROFILE_NOTICE_VERSION, 'question-profile-p1')
assert.equal(
  isValidQuestionInputOrigin({ assistant_message_id: 84, option_index: 0 }),
  true,
  'option_index === 0 must be accepted and never dropped as falsy',
)
assert.equal(
  isValidQuestionInputOrigin({ assistant_message_id: 84, option_index: 31 }),
  true,
)
assert.equal(
  serializeQuestionInputOrigin({ assistant_message_id: 84, option_index: 0 }),
  '{"assistant_message_id":84,"option_index":0}',
)

// Negative origin shapes that backend ConfigDict(extra="forbid") rejects
for (const invalid of [
  { kind: 'assistant_option', assistant_message_id: 84, option_index: 0 },
  { kind: 'assistant_option', source_assistant_message_id: 84, option_index: 0 },
  { source_assistant_message_id: 84, option_index: 0 },
  { assistant_message_id: 0, option_index: 0 },
  { assistant_message_id: 84, option_index: -1 },
  { assistant_message_id: 84, option_index: 32 },
  { assistant_message_id: 84.5, option_index: 0 },
  { assistant_message_id: 84 },
  null,
]) {
  assert.equal(isValidQuestionInputOrigin(invalid), false, `must reject invalid origin: ${JSON.stringify(invalid)}`)
}

assert.equal(resolveRevisionTag('"2"', 2), '"2"')
assert.equal(resolveRevisionTag(null, 0), '"0"')
assert.deepEqual(resolveAvailableSubjects(null), [])
assert.deepEqual(
  resolveAvailableSubjects({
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
  }),
  ['物理', '语文'],
)
assert.equal(
  isPilotAvailable({
    record_enabled: true,
    teacher_share_enabled: false,
    history_enabled: false,
    pilot_available: false,
    available_subjects: [],
    share_scope: [],
    generation: 1,
    revision: 1,
    notice_version: 'question-profile-p1',
    updated_at: null,
  }),
  false,
)
assert.equal(
  shouldShowQuestionProfileCard({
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
  }),
  false,
  'non-pilot student with no prior opt-in/generation stays hidden without disturbing growth page',
)
assert.equal(
  shouldShowQuestionProfileCard({
    record_enabled: false,
    teacher_share_enabled: false,
    history_enabled: false,
    pilot_available: false,
    available_subjects: [],
    share_scope: [],
    generation: 2,
    revision: 3,
    notice_version: 'question-profile-p1',
    updated_at: '2026-12-26T09:00:00+00:00',
  }),
  true,
  'globally paused pilot must remain visible for prior opt-in student to opt out or delete',
)
assert.equal(
  canStudentEnableRecording({
    record_enabled: false,
    teacher_share_enabled: false,
    history_enabled: false,
    pilot_available: true,
    available_subjects: [],
    share_scope: [],
    generation: 0,
    revision: 0,
    notice_version: 'question-profile-p1',
    updated_at: null,
  }),
  false,
)

assert.equal(formatActionLabel('追问原因或依据'), '追问原因或依据', 'Chinese backend action passes through cleanly')
assert.equal(formatActionLabel('verify'), '核验判断')
assert.equal(formatSourceStatus('assistant_option'), '来自推荐追问')
assert.equal(formatSourceStatus('student_disputed'), '已标记来源存疑')
assert.match(formatUptakeStatus('acknowledge_only'), /不代表已理解/)
assert.match(formatUptakeStatus('apply'), /非独立理解/)
assert.match(formatCorrectionBadge('wrong_source'), /来源判断不准确/)
assert.match(formatCorrectionBadge('wrong_action'), /提问动作归类不准确/)
assert.match(formatCorrectionBadge('wrong_context'), /题目或上下文归属有误/)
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

// 2. API contract tests via bundled api.ts (matching b0dc54c router exact shapes)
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
        headers: { etag: '"0"' },
        config,
        data: {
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
      }
    }
    if (config.url === '/question-profile/me/preferences' && config.method === 'put') {
      return {
        status: 200,
        statusText: 'OK',
        headers: { etag: '"1"' },
        config,
        data: {
          record_enabled: true,
          teacher_share_enabled: false,
          history_enabled: false,
          pilot_available: true,
          available_subjects: ['物理', '语文'],
          share_scope: [],
          generation: 1,
          revision: 1,
          notice_version: 'question-profile-p1',
          updated_at: '2026-12-26T09:00:00+00:00',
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
          status: 'ready',
          window_days: 28,
          distinct_tasks: 3,
          known_tasks: 3,
          observations: [
            {
              action: 'explain',
              description: '近四周物理，3道可核对的题中，有2道出现过「追问原因或依据」。',
              source_count: 3,
              supporting_tasks: 2,
              after_hint: null,
              evidence_ids: [17, 18],
            },
          ],
          coverage_truncated: false,
          records_may_be_incomplete: true,
          updated_at: '2026-12-26T09:30:00+00:00',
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
              id: 17,
              occurred_at: '2026-12-26T09:30:00+00:00',
              task_label: '题目关系待确认',
              actions: ['追问原因或依据'],
              source_status: 'student_typed_source_unknown',
              uptake_status: 'unknown',
              revision: 1,
              correction_code: null,
              conversation_id: 41,
              user_message_id: 85,
            },
          ],
          next_cursor: 'opaque-cursor-1',
        },
      }
    }
    if (config.url === '/question-profile/me/evidence/17' && config.method === 'patch') {
      const payload = typeof config.data === 'string' ? JSON.parse(config.data) : config.data
      const isUndo = payload.action === 'undo_correction'
      return {
        status: 200,
        statusText: 'OK',
        headers: { etag: isUndo ? '"3"' : '"2"' },
        config,
        data: {
          id: 17,
          occurred_at: '2026-12-26T09:30:00+00:00',
          task_label: '题目关系待确认',
          actions: ['追问原因或依据'],
          source_status: isUndo ? 'student_typed_source_unknown' : 'student_disputed',
          uptake_status: 'unknown',
          revision: isUndo ? 3 : 2,
          correction_code: isUndo ? null : payload.reason_code,
          conversation_id: 41,
          user_message_id: 85,
        },
      }
    }
    return { status: 204, statusText: 'No Content', headers: { etag: '"2"' }, config, data: '' }
  }

  const prefs = await apiModule.fetchQuestionProfilePreferences()
  assert.equal(prefs.etag, '"0"')
  assert.equal(prefs.pilot_available, true)
  assert.deepEqual(prefs.available_subjects, ['物理', '语文'])

  const updatedPrefs = await apiModule.updateQuestionProfilePreferences(
    {
      record_enabled: true,
      teacher_share_enabled: false,
      history_enabled: false,
      notice_version: 'question-profile-p1',
    },
    prefs.etag,
  )
  assert.equal(updatedPrefs.etag, '"1"')
  assert.equal(recorded[1].headers['if-match'], '"0"')
  assert.equal(recorded[1].headers['cache-control'], 'no-store')
  assert.deepEqual(recorded[1].data, {
    record_enabled: true,
    teacher_share_enabled: false,
    history_enabled: false,
    notice_version: 'question-profile-p1',
  })

  const summary = await apiModule.fetchQuestionProfileSummary('物理')
  assert.equal(summary.status, 'ready')
  assert.equal(summary.records_may_be_incomplete, true)
  assert.equal(summary.observations[0].action, 'explain')
  assert.match(summary.observations[0].description, /追问原因或依据/)

  const page = await apiModule.fetchQuestionProfileEvidence('物理', { cursor: 'cur-0', limit: 99 })
  assert.equal(recorded[3].params.limit, 30, 'evidence page limit must clamp to 30')
  assert.equal(page.next_cursor, 'opaque-cursor-1')
  assert.equal(page.items[0].etag, '"1"')
  assert.deepEqual(page.items[0].actions, ['追问原因或依据'])

  const corrected = await apiModule.patchQuestionProfileEvidence(
    17,
    { action: 'correct', reason_code: 'wrong_source' },
    page.items[0].etag,
  )
  assert.equal(corrected.etag, '"2"')
  assert.equal(corrected.source_status, 'student_disputed')
  assert.equal(recorded[4].headers['if-match'], '"1"')
  assert.deepEqual(recorded[4].data, { action: 'correct', reason_code: 'wrong_source' })

  const undone = await apiModule.patchQuestionProfileEvidence(17, { action: 'undo_correction' }, corrected.etag)
  assert.equal(undone.etag, '"3"')
  assert.equal(undone.correction_code, null)
  assert.deepEqual(recorded[5].data, { action: 'undo_correction' }, 'undo must not include reason_code')

  await assert.rejects(apiModule.deleteQuestionProfileEvidenceItem(17, ''), /需要当前修订版本/)
  await apiModule.deleteQuestionProfileEvidenceItem(17, '"3"')
  assert.equal(recorded[6].method, 'DELETE')
  assert.equal(recorded[6].url, '/question-profile/me/evidence/17')
  assert.equal(recorded[6].headers['if-match'], '"3"')

  await assert.rejects(
    apiModule.deleteQuestionProfileSubjectEvidence('   ', '"1"'),
    /必须指定有效学科/,
    'missing subject must never become delete-all',
  )
  const subjectEtag = await apiModule.deleteQuestionProfileSubjectEvidence('物理', '"1"')
  assert.equal(subjectEtag, '"2"')
  assert.deepEqual(recorded[7].params, { subject: '物理' })
  assert.equal(recorded[7].headers['if-match'], '"1"')

  const allEtag = await apiModule.deleteAllQuestionProfileEvidence('"2"', 1)
  assert.equal(allEtag, '"2"')
  assert.deepEqual(recorded[8].params, { scope: 'all', generation: 1 })
  assert.equal(recorded[8].headers['if-match'], '"2"')

  // Verify streamChat omits question_input_origin by default, serializes strict 2-key JSON with option_index=0, and drops invalid legacy shapes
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
      '{"assistant_message_id":501,"option_index":0}',
      'option_index 0 must serialize strictly with only assistant_message_id and option_index',
    )
    return new Response('event: done\ndata: {"content":"说说你对受力方向的判断。"}\n\n')
  }
  await apiModule.streamChat({
    subject: '物理',
    message: '先帮我检查受力分析',
    question_input_origin: { assistant_message_id: 501, option_index: 0 },
  }, () => {})

  // Negative: legacy invalid origin shape with kind/source_assistant_message_id must NOT be sent
  globalThis.fetch = async (_url, options) => {
    const body = options?.body as FormData
    assert.equal(body.has('question_input_origin'), false, 'invalid extra-key origin must be dropped before FormData')
    return new Response('event: done\ndata: {"content":"好的"}\n\n')
  }
  await apiModule.streamChat({
    subject: '物理',
    message: '测试非法来源',
    question_input_origin: { kind: 'assistant_option', source_assistant_message_id: 501, option_index: 0 } as any,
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
assert.match(cardSource, /AUTH_BOUNDARY_EVENT/, 'profile card must clear memory immediately on same-tab logout')
assert.match(cardSource, /GENERATION_KEY/, 'profile card must clear memory on cross-tab auth boundary change')
assert.match(cardSource, /subjectReadEpoch/, 'profile card must guard against stale cross-subject pagination and delete races')
assert.match(cardSource, /subjectViewEpoch/, 'profile card must track subject view epoch across subject switches and resets')
assert.match(cardSource, /isSameSubjectContext/, 'async mutation and read handlers must verify account, subject, and view epoch')
assert.match(cardSource, /verifySubjectVisibility/, 'empty continuation tails and end-of-lookup paths must run bounded visibility check')
assert.match(cardSource, /clearLocalProfileView\('prefs_failed'\)\s*\n\s*subjectError\.value =/, '503 visibility check failure must fail closed and hide stale summary/evidence/cursor')
assert.match(cardSource, /invalidateOpenItemDialogs/, 'protective clear must invalidate stale ETags on open single-item dialogs in the same scope')
assert.match(cardSource, /syncDisabledStateAfterRead[\s\S]*?syncReadEpoch[\s\S]*?verifySubjectVisibility\(subject,[\s\S]*?stillActive:\s*\(\)\s*=>\s*syncReadEpoch === subjectReadEpoch[\s\S]*?if \(vis\.status === 'failed'\) return 'failed'/, 'syncDisabledStateAfterRead must reuse verifySubjectVisibility with read-epoch isolation so prefs 503 fails closed without fabricating pilot_disabled')
assert.match(cardSource, /function classifyReadDenialReason[\s\S]*?if \(!prefs\.record_enabled\)[\s\S]*?return 'recording_paused'[\s\S]*?return 'temporarily_unreadable'/, 'read denials with readable preferences must classify as temporarily_unreadable rather than personal pause')
assert.match(cardSource, /暂时无法读取这条记录，请刷新后再试。/, 'temporary unreadable read denial must use neutral retry copy without claiming personal pause or deletion')
assert.match(cardSource, /isSubjectReadValid/, 'initial reads, pagination, and dialog lookups must share unified commit validity checks')
assert.match(cardSource, /retryLoadSubjectData[\s\S]*?verifySubjectVisibility/, 'manual read retry must re-verify visibility before reading subject details')
assert.match(cardSource, /type EvidenceTargetRef = \{ id: number; etag: string \| null \}/, 'dialogs must keep minimal id+etag target refs instead of full evidence objects')
assert.match(cardSource, /correctionDialogEpoch[\s\S]*?deleteDialogEpoch/, 'dialog close/reopen must isolate stale lookups via monotonic dialog epochs')
assert.match(cardSource, /@close="handleCorrectionDialogClose"[\s\S]*?@close="handleDeleteDialogClose"/, 'closing dialogs via Escape/cancel/backdrop must immediately clear dialog targets')
assert.match(cardSource, /showLoading:\s*false,\s*\n\s*isOperationActive:\s*ctx\.stillOpen/, 'dialog Page-1 refresh must avoid replacing view loading state and must validate dialog before committing')
assert.match(cardSource, /if \(!isSubjectReadValid\(commitCtx\)\)\s*\{\s*return \{ status: 'aborted' \}/, 'closed/superseded dialog lookups must abort before merging non-empty rows or mutating cursor')
assert.match(cardSource, /refreshDeleteTarget/, 'delete 409 refresh must rebind target revision')
assert.match(cardSource, /MAX_TARGET_LOOKUP_PAGES[\s\S]*?seenCursors/, 'page-2+ 409 refresh must use bounded cursor lookup with loop guard')
assert.match(cardSource, /reloadSubjectAfterMutation/, 'correct/undo/delete must invalidate stale summary/evidence and reload bounded range from API')
assert.match(cardSource, /summaryData\.status === 'disabled'/, '409 refresh and subject reload must distinguish disabled/revoked permission from deleted')
assert.match(cardSource, /pauseStepDone/, 'pause+delete partial success must disclose paused state and allow delete retry')
assert.match(cardSource, /records_may_be_incomplete/, 'profile card must surface records_may_be_incomplete notice')
assert.doesNotMatch(cardSource, /has_more|partial_generation_notice|pilot_eligible|global_enabled|from_teacher_or_template|solved_on_paper/, 'stale pre-contract fields must not remain in QuestionProfileCard')
assert.doesNotMatch(chatSource, /history_opt_out|source_assistant_message_id/, 'P1 chat must not use P3 history_opt_out or wrong origin key')
assert.match(chatSource, /invalidateConversationNavigation/, 'chat must cancel stale located conversation loads on new chat, send, or draft input')
assert.match(chatSource, /const assistantBubble:\s*ChatMessageRead\s*=\s*messages\.value\[messages\.value\.length - 1\]/, 'chat stream must bind directly to the reactive proxy inside messages.value')
assert.match(chatSource, /authStore\.user\?\.role === 'student'[\s\S]*?assistant_message_id:\s*assistantMessageId,[\s\S]*?option_index:\s*optionIndex/, 'only student suggested-reply clicks attach strict 2-key question_input_origin')

console.log('questionProfile unit + b0dc54c API contract + guardrails: passed')
