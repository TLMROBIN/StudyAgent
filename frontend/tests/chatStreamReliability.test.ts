import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'

const dir = await mkdtemp(join(tmpdir(), 'studyagent-stream-test-'))
try {
  await build({ entryPoints: [new URL('../src/utils/api.ts', import.meta.url).pathname], outfile: join(dir, 'api.mjs'), bundle: true, format: 'esm', platform: 'browser', define: { 'import.meta.env': JSON.stringify({ BASE_URL: '/', VITE_API_BASE_URL: '/api' }) } })
  globalThis.window = { setTimeout, clearTimeout, localStorage: { getItem: () => '' }, location: { origin: 'http://test.local' } } as any
  const { ChatGenerationInProgressError, StreamResponseError, streamChat } = await import(pathToFileURL(join(dir, 'api.mjs')).href)
  const payload = { subject: '数学', message: '函数如何判断' }
  let calls = 0
  const failure = '模型调用失败，请联系管理员老师或稍后再试。'
  globalThis.fetch = async () => {
    calls++
    return new Response(`event: error\ndata: ${JSON.stringify({ message: failure })}\n\n`)
  }
  await assert.rejects(streamChat(payload, () => {}, { retryAttempts: 2, retryDelayMs: 1 }), { message: failure })
  assert.equal(calls, 1, 'model failure must not trigger an automatic retry')

  for (const [status, code, resendAllowed] of [
    [502, 'image_recognition_failed', true],
    [502, 'bad_gateway', false],
    [503, 'llm_quota_unavailable', false],
  ] as const) {
    globalThis.fetch = async () => Response.json({ detail: { code, message: '暂时不可用' } }, { status })
    await assert.rejects(streamChat(payload, () => {}), (error) =>
      error instanceof StreamResponseError && error.status === status && error.resendAllowed === resendAllowed)
  }

  const unavailableMessage = '学科识别服务暂时繁忙，暂未完成判断（不是你的题目不合规）。你的内容已保留在输入框，不扣今日次数，请稍后重新发送。'
  calls = 0
  globalThis.fetch = async () => {
    calls++
    return Response.json({ detail: { code: 'topic_classifier_unavailable', message: unavailableMessage } }, { status: 503 })
  }
  await assert.rejects(streamChat(payload, () => assert.fail('classifier outage must not emit a refusal'),
    { retryDelayMs: 1 }), (error) =>
    error instanceof StreamResponseError && error.status === 503
      && error.code === 'topic_classifier_unavailable' && error.message === unavailableMessage
      && error.resendAllowed && !error.retryAllowed)
  assert.equal(calls, 1, 'classifier outage leaves the next send to the student')

  const refusal = '当前问题超出所选学科的高中学习范围。请检查当前所选学科，或改问该学科的高中学习问题。'
  globalThis.fetch = async () => new Response(`event: done\ndata: ${JSON.stringify({ content: refusal })}\n\n`)
  const refusalEvents: unknown[] = []
  await streamChat(payload, ({ event, data }) => refusalEvents.push([event, data.content]))
  assert.deepEqual(refusalEvents, [['done', refusal]])

  const view = await readFile(new URL('../src/views/StudentChat.vue', import.meta.url), 'utf8')
  assert.match(view, /if \(error\.code === 'topic_classifier_unavailable'\) return message/)
  assert.match(view, /restoreSubmittedDraft\(\s*submissionDraftKey, revision\?\.text \?\? recovery\?\.message \?\? draftText,[\s\S]*?ElMessage\.error\(failureMessage\)/)
  assert.match(view, /function restoreSubmittedDraft\([\s\S]*?setDraftInput\(value\)[\s\S]*?persistDraft\(value\)/)

  const repairMessage = '这一步暂时没能生成合适的引导。可以稍后重试，或说明你卡在上一问的哪一步。草稿已保留，本次不扣今日额度。'
  calls = 0
  globalThis.fetch = async () => {
    calls++
    return new Response(`event: error\ndata: ${JSON.stringify({
      code: 'math_followup_repair_unavailable', message: repairMessage, resend_allowed: true, retry_allowed: false,
    })}\n\n`)
  }
  await assert.rejects(streamChat(payload, () => assert.fail('failure must not emit a reply')), (error) =>
    error instanceof StreamResponseError && error.code === 'math_followup_repair_unavailable'
      && error.message === repairMessage && error.resendAllowed && !error.retryAllowed)
  assert.equal(calls, 1, 'repair failure must wait for an explicit resend')
  assert.match(view, /if \(error\.code === 'math_followup_repair_unavailable'\) return message/)

  globalThis.fetch = async () => new Response(
    'event: error\ndata: {"code":"upstream_busy","resend_allowed":true,"retry_allowed":false}\n\n',
  )
  await assert.rejects(streamChat(payload, () => {}), (error) =>
    error instanceof StreamResponseError && error.resendAllowed && !error.retryAllowed)

  globalThis.fetch = async (url, options) => {
    assert.equal(url, '/api/chat/stream/retry')
    assert.equal((options?.body as FormData).get('retry_of'), 'previous-request')
    assert.equal((options?.body as FormData).get('retry_image_message_id'), '42')
    assert.equal((options?.body as FormData).get('image'), null)
    assert.equal((options?.body as FormData).get('question_input_origin'), null)
    return new Response(
      'event: error\ndata: {"code":"upstream_busy","message":"答疑服务暂时繁忙，请稍后重试。","retry_allowed":true}\n\n',
    )
  }
  await assert.rejects(streamChat({ ...payload, retry_of: 'previous-request', retry_image_message_id: 42 }, () => {}), (error) =>
    error instanceof StreamResponseError && error.code === 'upstream_busy' && error.retryAllowed)

  globalThis.fetch = async (_url, options) => {
    const body = options?.body as FormData
    assert.equal(
      body.get('question_input_origin'),
      JSON.stringify({ kind: 'assistant_option', source_assistant_message_id: 88, option_index: 1 }),
    )
    return new Response('event: done\ndata: {"content":"请说说你选这一步的依据。"}\n\n')
  }
  await streamChat({
    ...payload,
    question_input_origin: { kind: 'assistant_option', source_assistant_message_id: 88, option_index: 1 },
  }, () => {})

  for (const status of [405, 503]) {
    const attempts: string[] = []
    globalThis.fetch = async (url, options) => {
      attempts.push(`${options?.method} ${url}`)
      return Response.json({
        detail: status === 503 ? { code: 'chat_queue_admission_refused', message: '暂时排满' } : 'Method Not Allowed',
      }, { status })
    }
    await assert.rejects(streamChat({ ...payload, retry_of: 'previous-request' }, () => {}), (error) =>
      error instanceof StreamResponseError && error.status === status
      && (status !== 503 || error.code === 'chat_queue_admission_refused'))
    assert.deepEqual(attempts, ['POST /api/chat/stream/retry'])
  }

  globalThis.fetch = async () => new Response(
    'event: error\ndata: {"code":"upstream_connection_failed","message":"连接中断","retry_allowed":true}\n\n',
  )
  await assert.rejects(streamChat(payload, () => {}), (error) =>
    error instanceof StreamResponseError && error.code === 'upstream_connection_failed' && !error.retryAllowed)

  globalThis.fetch = async (_url, options) => {
    const body = options?.body as FormData
    assert.equal(body.get('llm_model'), 'chosen')
    assert.equal(body.get('explicit_model'), 'true')
    return new Response('event: error\ndata: {"code":"selected_model_unavailable","retry_allowed":true}\n\n')
  }
  await assert.rejects(streamChat({ ...payload, llm_model: 'chosen', explicit_model: true }, () => {}), (error) =>
    error instanceof StreamResponseError && error.code === 'selected_model_unavailable' && error.retryAllowed)

  globalThis.fetch = async () => Response.json({
    detail: { code: 'llm_quota_exhausted', message: '今日额度已用完' },
  }, { status: 429 })
  await assert.rejects(streamChat(payload, () => {}), (error) =>
    error instanceof StreamResponseError && error.code === 'llm_quota_exhausted' && error.message === '今日额度已用完')

  const transportAttempts: string[] = []
  const interruptedEvents: string[] = []
  globalThis.fetch = async (url, options) => {
    transportAttempts.push(`${options?.method} ${url}`)
    if (options?.method === 'POST') {
      return new Response('event: chunk\ndata: {"content":"先圈出已知条件。"}\n\n')
    }
    return Response.json({ detail: 'request no longer available' }, { status: 404 })
  }
  await assert.rejects(
    streamChat({ ...payload, request_id: 'uncertain-request' }, ({ event }) => interruptedEvents.push(event), { retryDelayMs: 1 }),
    (error) => error instanceof StreamResponseError && error.code === 'chat_resume_not_found',
  )
  assert.deepEqual(transportAttempts, ['POST /api/chat/stream', 'GET /api/chat/stream/uncertain-request'])
  assert.deepEqual(interruptedEvents, ['chunk'], 'a failed reattachment leaves the visible partial reply intact')

  calls = 0
  const controller = new AbortController()
  globalThis.fetch = async () => { calls++; throw new TypeError('network interrupted') }
  const stopped = streamChat(payload, () => {}, { signal: controller.signal, retryDelayMs: 1000 })
  setTimeout(() => controller.abort(), 10)
  await assert.rejects(stopped, { name: 'AbortError' })
  assert.equal(calls, 1, 'stopping during backoff must not send a second request')

  calls = 0
  globalThis.fetch = async (_url, options) => {
    calls++
    return new Response(new ReadableStream({ start(stream) {
      options?.signal?.addEventListener('abort', () => stream.error(new DOMException('Aborted', 'AbortError')), { once: true })
    } }))
  }
  const active = new AbortController()
  const reading = streamChat(payload, () => {}, { signal: active.signal })
  setTimeout(() => active.abort(), 10)
  await assert.rejects(reading, { name: 'AbortError' })
  assert.equal(calls, 1)
  const recovered: string[] = []
  globalThis.fetch = async (url, options) => {
    assert.equal(url, '/api/chat/stream/saved-request')
    assert.equal(options?.method, 'GET')
    assert.equal(options?.body, undefined, 'recovery must not submit another question or require the image again')
    return new Response('event: meta\ndata: {"conversation_id":42}\n\nevent: chunk\ndata: {"content":"先圈出已知条件。"}\n\nevent: done\ndata: {"content":"先圈出已知条件。"}\n\n')
  }
  await streamChat(payload, ({ event }) => recovered.push(event), { resumeRequestId: 'saved-request' })
  assert.deepEqual(recovered, ['meta', 'chunk', 'done'])

  const savedWhileUnsettled: string[] = []
  calls = 0
  globalThis.fetch = async (url, options) => {
    calls++
    assert.equal(url, '/api/chat/stream/unconfirmed-request')
    assert.equal(options?.method, 'GET')
    return new Response('event: meta\ndata: {"conversation_id":42,"user_message_id":7}\n\n'
      + 'event: chunk\ndata: {"content":"先圈出已知条件。"}\n\n'
      + 'event: error\ndata: {"code":"quota_settlement_unconfirmed","message":"回答已保存，额度结算未确认。"}\n\n')
  }
  await assert.rejects(
    streamChat(payload, ({ event }) => savedWhileUnsettled.push(event), { resumeRequestId: 'unconfirmed-request' }),
    (error) => error instanceof StreamResponseError && error.code === 'quota_settlement_unconfirmed' && !error.retryAllowed && !error.resendAllowed,
  )
  assert.deepEqual(savedWhileUnsettled, ['meta', 'chunk'])
  assert.equal(calls, 1)

  calls = 0
  globalThis.fetch = async () => {
    calls++
    return Response.json({
      detail: { code: 'chat_generation_in_progress', message: '已有一个回答正在生成', active_request_id: 'saved-request' },
    }, { status: 429 })
  }
  await assert.rejects(streamChat(payload, () => {}), (error) =>
    error instanceof ChatGenerationInProgressError && error.activeRequestId === 'saved-request')
  assert.equal(calls, 1, 'a conflict must not generate an automatic POST retry')

  globalThis.fetch = async () => Response.json({ detail: 'Too many requests' }, { status: 429 })
  await assert.rejects(streamChat(payload, () => {}), (error) =>
    error instanceof Error && !(error instanceof ChatGenerationInProgressError))
  console.log('stream failure / retry cancellation / active cancellation: passed')
} finally {
  await rm(dir, { recursive: true, force: true })
}
