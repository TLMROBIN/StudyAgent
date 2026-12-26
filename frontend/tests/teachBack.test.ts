import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { test } from 'node:test'

import {
  appendCarryOverToDraft,
  buildStuckCarryOverText,
  buildTeachBackDraftKey,
  buildTeachBackPendingKey,
  canStartTeachBackAtMessage,
  clearAllTeachBackStorage,
  clearTeachBackStorageForConversation,
  groupTeachBackEpisodesForAnchor,
  isExplicitNewTopicIntent,
  isModelAllowedForTeachBack,
  isStaleTeachBackEvent,
  isStandaloneHelpPhrase,
  readTeachBackDraft,
  readTeachBackPending,
  saveTeachBackPending,
  teachBackTargetOptionsFor,
  writeTeachBackDraft,
} from '../src/utils/teachBack.ts'
import type { ChatMessageRead, TeachBackSummary } from '../src/utils/api.ts'

function createMemoryStorage(): Storage {
  const map = new Map<string, string>()
  return {
    get length() { return map.size },
    clear() { map.clear() },
    getItem(k: string) { return map.has(k) ? map.get(k)! : null },
    key(index: number) { return Array.from(map.keys())[index] ?? null },
    removeItem(k: string) { map.delete(k) },
    setItem(k: string, v: string) { map.set(k, String(v)) },
  }
}

function baseSummary(overrides: Partial<TeachBackSummary> = {}): TeachBackSummary {
  return {
    conversation_id: 42,
    available: true,
    version: 6,
    mode: 'ordinary',
    allowed_targets: ['reason', 'relation'],
    latest_anchor_message_id: 91,
    allowed_model_keys: ['demo-physics'],
    episode_id: null,
    anchor_message_id: null,
    task_start_message_id: 88,
    target: null,
    pending: false,
    pending_request_id: null,
    turns: [],
    ...overrides,
  }
}

const baseMessages: ChatMessageRead[] = [
  { id: 88, role: 'user', content: '竖直上抛小球到最高点时速度为零，它还受重力吗？', delivery_status: 'completed' },
  { id: 91, role: 'assistant', content: '想一想：小球离开手之后，有哪些物体还在对它施力？', delivery_status: 'completed' },
]

test('A01/A02/A03: teach-back entry visibility strictly enforces role, subject, context, feature flag, and anchor', () => {
  const valid = {
    role: 'student',
    subject: '物理',
    conversationId: 42,
    archived: false,
    resolved: false,
    hasIntegrationContext: false,
    teachBack: baseSummary(),
    teachBackUnsupported: false,
    sending: false,
    teachBackSending: false,
    hasStoppedQuestion: false,
    messages: baseMessages,
    messageIndex: 1,
  }
  assert.equal(canStartTeachBackAtMessage(valid), true)
  assert.equal(canStartTeachBackAtMessage({ ...valid, teachBack: null }), false, 'missing field hides entry')
  assert.equal(canStartTeachBackAtMessage({ ...valid, teachBack: baseSummary({ available: false }) }), false, 'disabled hides entry')
  assert.equal(canStartTeachBackAtMessage({ ...valid, teachBackUnsupported: true }), false, '404/405 unsupported hides entry')
  assert.equal(canStartTeachBackAtMessage({ ...valid, role: 'teacher' }), false, 'teacher cannot start')
  assert.equal(canStartTeachBackAtMessage({ ...valid, role: 'admin' }), false, 'admin cannot start')
  assert.equal(canStartTeachBackAtMessage({ ...valid, subject: '数学' }), false, 'non-physics excluded')
  assert.equal(canStartTeachBackAtMessage({ ...valid, archived: true }), false, 'archived excluded')
  assert.equal(canStartTeachBackAtMessage({ ...valid, resolved: true }), false, 'resolved excluded')
  assert.equal(canStartTeachBackAtMessage({ ...valid, hasIntegrationContext: true }), false, 'cross-system integration excluded')
  assert.equal(canStartTeachBackAtMessage({ ...valid, hasStoppedQuestion: true }), false, 'stopped question blocks entry')
  assert.equal(canStartTeachBackAtMessage({ ...valid, teachBack: baseSummary({ mode: 'listening' }) }), false, 'already active')
  assert.equal(canStartTeachBackAtMessage({ ...valid, teachBack: baseSummary({ pending: true }) }), false, 'pending blocks entry')
  assert.equal(canStartTeachBackAtMessage({ ...valid, teachBack: baseSummary({ allowed_targets: [] }) }), false, 'empty targets')
  assert.equal(canStartTeachBackAtMessage({ ...valid, teachBack: baseSummary({ latest_anchor_message_id: 99 }) }), false, 'anchor mismatch')
  assert.equal(canStartTeachBackAtMessage({ ...valid, messageIndex: 0 }), false, 'non-latest message')
})

test('target options hide diagram when server omits it and enforce allowed_model_keys', () => {
  assert.deepEqual(teachBackTargetOptionsFor(['reason', 'relation']).map((t) => t.value), ['reason', 'relation'])
  assert.deepEqual(teachBackTargetOptionsFor(['reason', 'relation', 'diagram']).map((t) => t.value), ['reason', 'relation', 'diagram'])
  assert.deepEqual(teachBackTargetOptionsFor([]), [])

  const summary = baseSummary({ allowed_model_keys: ['demo-physics'] })
  assert.equal(isModelAllowedForTeachBack(summary, { key: 'demo-physics', name: '物理模型', description: '' }).allowed, true)
  const blocked = isModelAllowedForTeachBack(summary, { key: 'other-model', name: '其他模型', description: '' })
  assert.equal(blocked.allowed, false)
  assert.match(blocked.reason, /讲解稿已保留/)
  const emptyAllowed = isModelAllowedForTeachBack(baseSummary({ allowed_model_keys: [] }), { key: 'demo-physics', name: '物理模型', description: '' })
  assert.equal(emptyAllowed.allowed, false)
})

test('local help and new-topic detection distinguish standalone phrases from substantive physics explanations and rephrasing', () => {
  assert.equal(isStandaloneHelpPhrase('我也卡住了'), true)
  assert.equal(isStandaloneHelpPhrase('不知道。'), true)
  assert.equal(isStandaloneHelpPhrase('不会！'), true)
  assert.equal(
    isStandaloneHelpPhrase('我不知道是不是这样，因为手已经离开了，地球对球的吸引还在，所以不能光看速度。'),
    false,
    'hesitation followed by substantive explanation must be evaluated, not intercepted',
  )
  assert.equal(isExplicitNewTopicIntent('换一道题，我发张新图。'), true)
  assert.equal(isExplicitNewTopicIntent('发张新图问下一题'), true)
  assert.equal(
    isExplicitNewTopicIntent('换个说法，我还是在讲这一瞬间的受力。'),
    false,
    'rephrasing must NOT trigger topic switch',
  )
})

test('episode grouping separates episodes per anchor, deduplicates turns, flags unsettled, and supports active empty episode', () => {
  const summary = baseSummary({
    mode: 'listening',
    episode_id: 'ep-2',
    anchor_message_id: 91,
    target: 'relation',
    turns: [
      {
        request_id: 'tb-1',
        episode_id: 'ep-1',
        anchor_message_id: 91,
        target: 'reason',
        message: '球离手后地球还在吸引它。',
        content: '我跟上了，这一步的依据讲清了。',
        status: 'completed',
      },
      {
        request_id: 'tb-1',
        episode_id: 'ep-1',
        anchor_message_id: 91,
        target: 'reason',
        message: 'duplicate',
        content: 'duplicate',
        status: 'completed',
      },
      {
        request_id: 'tb-u',
        episode_id: 'ep-u',
        anchor_message_id: 91,
        target: 'reason',
        message: '合力等于质量乘加速度。',
        content: '你这里的合力指谁受到的力？',
        status: 'unsettled',
      },
    ],
  })

  const groups = groupTeachBackEpisodesForAnchor(summary, 91)
  assert.equal(groups.length, 3)
  assert.equal(groups[0].episodeId, 'ep-1')
  assert.equal(groups[0].turns.length, 1, 'duplicate request_id must be deduplicated')
  assert.equal(groups[0].isActive, false)
  assert.equal(groups[1].episodeId, 'ep-u')
  assert.equal(groups[1].hasUnsettled, true)
  assert.equal(groups[2].episodeId, 'ep-2')
  assert.equal(groups[2].isActive, true)
  assert.equal(groups[2].turns.length, 0)
})

test('stale event guard and append-only carry-over helper protect UI state and ordinary drafts', () => {
  assert.equal(isStaleTeachBackEvent({
    expectedConversationId: 42,
    expectedEpisodeId: 'ep-a',
    expectedRequestId: 'tb-1',
    currentVersion: 8,
    data: { conversation_id: 42, episode_id: 'ep-a', request_id: 'tb-1', version: 9 },
  }), false)
  assert.equal(isStaleTeachBackEvent({
    expectedConversationId: 42,
    expectedEpisodeId: 'ep-a',
    expectedRequestId: 'tb-1',
    currentVersion: 8,
    data: { conversation_id: 99, episode_id: 'ep-a', request_id: 'tb-1', version: 9 },
  }), true, 'other conversation')
  assert.equal(isStaleTeachBackEvent({
    expectedConversationId: 42,
    expectedEpisodeId: 'ep-a',
    expectedRequestId: 'tb-1',
    currentVersion: 8,
    data: { conversation_id: 42, episode_id: 'ep-old', request_id: 'tb-1', version: 9 },
  }), true, 'old episode')
  assert.equal(isStaleTeachBackEvent({
    expectedConversationId: 42,
    expectedEpisodeId: 'ep-a',
    expectedRequestId: 'tb-1',
    currentVersion: 8,
    data: { conversation_id: 42, episode_id: 'ep-a', request_id: 'tb-old', version: 9 },
  }), true, 'old request')
  assert.equal(isStaleTeachBackEvent({
    expectedConversationId: 42,
    expectedEpisodeId: 'ep-a',
    expectedRequestId: 'tb-1',
    currentVersion: 8,
    data: { conversation_id: 42, episode_id: 'ep-a', request_id: 'tb-1', version: 7 },
  }), true, 'lower version')

  const carry = buildStuckCarryOverText('reason', '到顶速度为零，是不是不受力？')
  assert.match(carry, /为什么能这样判断/)
  assert.match(carry, /到顶速度为零/)
  assert.equal(
    appendCarryOverToDraft('我原本写了一半的问题', carry),
    `我原本写了一半的问题\n${carry}`,
    'ordinary draft must be preserved and appended, never overwritten',
  )
  assert.equal(appendCarryOverToDraft('   ', carry), carry)
})

test('A19: storage keys require valid numeric userId and clear cleanly on logout or conversation delete', () => {
  const prevWindow = globalThis.window
  const sessionStorage = createMemoryStorage()
  const localStorage = createMemoryStorage()
  globalThis.window = { sessionStorage, localStorage } as unknown as Window & typeof globalThis
  try {
    assert.equal(buildTeachBackDraftKey(undefined, '物理', 42, 'ep-a'), '', 'never fall back to shared student key')
    assert.equal(buildTeachBackDraftKey('student', '物理', 42, 'ep-a'), '')
    assert.equal(buildTeachBackPendingKey(null), '')

    const keyA = buildTeachBackDraftKey(101, '物理', 42, 'ep-a')
    const keyB = buildTeachBackDraftKey(202, '物理', 42, 'ep-a')
    assert.notEqual(keyA, keyB)

    assert.equal(writeTeachBackDraft(keyA, '账号甲的讲解草稿'), true)
    assert.equal(writeTeachBackDraft(keyB, '账号乙的讲解草稿'), true)
    assert.equal(readTeachBackDraft(keyA).value, '账号甲的讲解草稿')
    assert.equal(readTeachBackDraft(keyB).value, '账号乙的讲解草稿')

    saveTeachBackPending(101, { requestId: 'tb-1', conversationId: 42, episodeId: 'ep-a', expectedVersion: 7 })
    assert.equal(readTeachBackPending(101)?.requestId, 'tb-1')
    assert.equal(readTeachBackPending(202), null)

    clearTeachBackStorageForConversation(101, 42)
    assert.equal(readTeachBackDraft(keyA).value, '')
    assert.equal(readTeachBackPending(101), null)
    assert.equal(readTeachBackDraft(keyB).value, '账号乙的讲解草稿', 'other account untouched')

    clearAllTeachBackStorage()
    assert.equal(readTeachBackDraft(keyB).value, '')
  } finally {
    globalThis.window = prevWindow
  }
})

test('A01/A11/A14/A15/A16: streamTeachBack enforces JSON contract, done-only filtering, GET reconnect, no ordinary fallback, and error codes', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'studyagent-tb-stream-test-'))
  const prevWindow = globalThis.window
  const prevFetch = globalThis.fetch
  try {
    await build({
      entryPoints: [new URL('../src/utils/api.ts', import.meta.url).pathname],
      outfile: join(dir, 'api.mjs'),
      bundle: true,
      format: 'esm',
      platform: 'browser',
      define: { 'import.meta.env': JSON.stringify({ BASE_URL: '/', VITE_API_BASE_URL: '/api' }) },
    })

    const localStorage = createMemoryStorage()
    const sessionStorage = createMemoryStorage()
    localStorage.setItem('studyagent-access-token', 'token-a')
    localStorage.setItem('studyagent-login-generation', 'gen-1')
    globalThis.window = { setTimeout, clearTimeout, localStorage, sessionStorage, location: { origin: 'http://test.local' } } as any

    const { ChatGenerationInProgressError, StreamResponseError, streamTeachBack } = await import(pathToFileURL(join(dir, 'api.mjs')).href)

    // 1. JSON payload contract + strict SSE allowlist (drops chunk / reasoning_progress / learning_summary)
    const receivedEvents: Array<{ event: string; data: Record<string, unknown> }> = []
    globalThis.fetch = async (url, init) => {
      assert.equal(url, '/api/chat/stream/teach-back/42')
      assert.equal(init?.method, 'POST')
      assert.equal((init?.headers as Record<string, string>)['Content-Type'], 'application/json')
      const body = JSON.parse(String(init?.body))
      assert.deepEqual(body, {
        episode_id: 'ep-a',
        expected_version: 7,
        request_id: 'tb-001',
        message: '球离手后地球还在吸引它。',
        llm_model: 'demo-physics',
        explicit_model: false,
        deep_reasoning: false,
      })
      return new Response(
        'event: meta\ndata: {"conversation_id":42,"request_id":"tb-001","episode_id":"ep-a","mode":"checking","version":8,"role_applied":false,"role_status":"bypassed"}\n\n'
        + 'event: heartbeat\ndata: {}\n\n'
        + 'event: chunk\ndata: {"content":"LEAKED_PARTIAL_JSON"}\n\n'
        + 'event: reasoning_progress\ndata: {"summary":"LEAKED_REASONING"}\n\n'
        + 'event: learning_summary\ndata: {"content":"LEAKED_SUMMARY"}\n\n'
        + 'event: error\ndata: {"conversation_id":42,"episode_id":"old","request_id":"tb-001","version":8,"message":"OLD_ERROR","retry_allowed":true}\n\n'
        + 'event: done\ndata: {"request_id":"tb-001","conversation_id":42,"episode_id":"ep-a","version":7,"mode":"ordinary","content":"OLD_DONE"}\n\n'
        + 'event: done\ndata: {"request_id":"tb-001","conversation_id":42,"episode_id":"ep-a","version":9,"mode":"ordinary","content":"我跟上了，这个作用的来源讲清了。","assets":[],"suggested_replies":[]}\n\n',
      )
    }
    await streamTeachBack(
      42,
      {
        episode_id: 'ep-a',
        expected_version: 7,
        request_id: 'tb-001',
        message: '球离手后地球还在吸引它。',
        llm_model: 'demo-physics',
        explicit_model: false,
        deep_reasoning: false,
      },
      (ev: { event: string; data: Record<string, unknown> }) => receivedEvents.push(ev),
      { retryDelayMs: 1 },
    )
    assert.deepEqual(receivedEvents.map((e) => e.event), ['meta', 'done'], 'chunk/reasoning_progress/learning_summary must never reach UI')
    assert.equal(receivedEvents[1].data.content, '我跟上了，这个作用的来源讲清了。')

    // 2. Network interruption reconnects ONLY via GET /api/chat/stream/{request_id}, never re-POST
    const transportLog: string[] = []
    const resumedEvents: string[] = []
    globalThis.fetch = async (url, init) => {
      transportLog.push(`${init?.method} ${url}`)
      if (init?.method === 'POST') {
        return new Response('event: meta\ndata: {"conversation_id":42,"request_id":"tb-drop","episode_id":"ep-a","mode":"checking","version":8}\n\n')
      }
      return new Response('event: done\ndata: {"request_id":"tb-drop","conversation_id":42,"episode_id":"ep-a","version":9,"mode":"waiting","content":"你这里的合力指谁受到的力？","assets":[],"suggested_replies":[]}\n\n')
    }
    await streamTeachBack(
      42,
      {
        episode_id: 'ep-a',
        expected_version: 7,
        request_id: 'tb-drop',
        message: '就是 F 合等于 ma。',
        llm_model: 'demo-physics',
        explicit_model: true,
        deep_reasoning: false,
      },
      (ev: { event: string }) => resumedEvents.push(ev.event),
      { retryDelayMs: 1 },
    )
    assert.deepEqual(transportLog, ['POST /api/chat/stream/teach-back/42', 'GET /api/chat/stream/tb-drop'])
    assert.deepEqual(resumedEvents, ['meta', 'restart', 'done'])

    // 3. Old backend 404/405 never falls back to ordinary /api/chat/stream
    for (const status of [404, 405] as const) {
      const calls: string[] = []
      globalThis.fetch = async (url, init) => {
        calls.push(`${init?.method} ${url}`)
        return new Response('Not Found', { status })
      }
      await assert.rejects(
        streamTeachBack(42, {
          episode_id: 'ep-a', expected_version: 7, request_id: `tb-${status}`, message: '测试',
          llm_model: 'demo-physics', explicit_model: false, deep_reasoning: false,
        }, () => {}, { retryDelayMs: 1 }),
        (err: unknown) => err instanceof StreamResponseError && err.status === status,
      )
      assert.deepEqual(calls, ['POST /api/chat/stream/teach-back/42'])
    }

    // 4. 409 teach_back_stale exposes currentVersion without retry
    let staleCalls = 0
    globalThis.fetch = async () => {
      staleCalls += 1
      return Response.json({ detail: { code: 'teach_back_stale', message: '这段对话已更新，请确认后再发。', current_version: 10 } }, { status: 409 })
    }
    await assert.rejects(
      streamTeachBack(42, {
        episode_id: 'ep-a', expected_version: 7, request_id: 'tb-stale', message: '测试',
        llm_model: 'demo-physics', explicit_model: false, deep_reasoning: false,
      }, () => {}, { retryDelayMs: 1 }),
      (err: unknown) => err instanceof StreamResponseError && err.status === 409 && err.code === 'teach_back_stale' && err.currentVersion === 10,
    )
    assert.equal(staleCalls, 1)

    // 5. 429 chat_generation_in_progress
    globalThis.fetch = async () => Response.json({
      detail: { code: 'chat_generation_in_progress', message: '已有生成中', active_request_id: 'tb-active-99' },
    }, { status: 429 })
    await assert.rejects(
      streamTeachBack(42, {
        episode_id: 'ep-a', expected_version: 7, request_id: 'tb-429', message: '测试',
        llm_model: 'demo-physics', explicit_model: false, deep_reasoning: false,
      }, () => {}, { retryDelayMs: 1 }),
      (err: unknown) => err instanceof ChatGenerationInProgressError && err.activeRequestId === 'tb-active-99',
    )

    // 6. SSE error rules: unverified & unsettled NEVER retryAllowed; explicit upstream_busy with retry_allowed=true IS retryAllowed
    for (const [code, serverRetry, expectedRetry] of [
      ['teach_back_unverified', true, false],
      ['quota_settlement_unconfirmed', true, false],
      ['upstream_busy', true, true],
      ['upstream_busy', false, false],
    ] as const) {
      globalThis.fetch = async () => new Response(
        `event: error\ndata: ${JSON.stringify({ conversation_id: 42, episode_id: 'ep-a', request_id: `tb-${code}`, version: 8, code, message: '测试错误', retry_allowed: serverRetry })}\n\n`,
      )
      await assert.rejects(
        streamTeachBack(42, {
          episode_id: 'ep-a', expected_version: 7, request_id: `tb-${code}`, message: '测试',
          llm_model: 'demo-physics', explicit_model: false, deep_reasoning: false,
        }, () => {}, { retryDelayMs: 1 }),
        (err: unknown) => err instanceof StreamResponseError && err.code === code && err.retryAllowed === expectedRetry,
      )
    }

    // 7. Generation switch aborts stream immediately
    globalThis.fetch = async () => {
      localStorage.setItem('studyagent-login-generation', 'logout:switched')
      return new Response('event: done\ndata: {"content":"should not arrive"}\n\n')
    }
    await assert.rejects(
      streamTeachBack(42, {
        episode_id: 'ep-a', expected_version: 7, request_id: 'tb-gen', message: '测试',
        llm_model: 'demo-physics', explicit_model: false, deep_reasoning: false,
      }, () => assert.fail('switched account must not receive late frame'), { retryDelayMs: 1 }),
      { name: 'AbortError' },
    )
  } finally {
    globalThis.window = prevWindow
    globalThis.fetch = prevFetch
    await rm(dir, { recursive: true, force: true })
  }
})

test('source contract: StudentChat & TeachBackPanel never auto-send on exit, keep ordinary draft separate, and preserve accessibility baseline', async () => {
  const view = await readFile(new URL('../src/views/StudentChat.vue', import.meta.url), 'utf8')
  const panel = await readFile(new URL('../src/components/TeachBackPanel.vue', import.meta.url), 'utf8')
  const styles = await readFile(new URL('../src/styles.css', import.meta.url), 'utf8')

  assert.match(view, /teachBackInput\s*=\s*ref\(''\)/, 'teach-back draft must be separated from ordinary form.message')
  assert.match(view, /streamTeachBack\(/, 'teach-back must use dedicated JSON stream endpoint')
  assert.match(view, /retryCheckTeachBack\(/, 'explicit retry must check retry-check endpoint first')
  assert.match(view, /我也卡住了/, 'stuck exit control must always be available')
  assert.match(view, /换我来讲/, 'entry trigger must use teacher-reviewed label')
  assert.match(panel, /这张图还没发出。要用它，请先在普通答疑里发送。/, 'unsent image warning must appear in picker')
  assert.match(panel, /带上刚才的卡点/, 'stuck exit must offer optional previewed carry-over')
  assert.match(styles, /\.teach-back-trigger-btn\s*\{[^}]*min-height:\s*44px/, 'trigger must meet 44px touch target')
  assert.match(styles, /\.teach-back-action-btn\s*\{[^}]*min-height:\s*44px/, 'actions must meet 44px touch target')
})
