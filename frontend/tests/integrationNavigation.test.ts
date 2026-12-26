import assert from 'node:assert/strict'
import { test, after } from 'node:test'
import { createServer } from 'vite'

const server = await createServer({
  root: 'frontend', configFile: false, base: '/studyagent/',
  server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => server.close())
const entry = await server.ssrLoadModule('/src/utils/integration.ts')
const auth = await server.ssrLoadModule('/src/utils/authSession.ts')
const { frames, saveFrames, leaveChat, planChatLanding } = await server.ssrLoadModule('/src/utils/navigation.ts')

function storage() {
  const values = new Map<string, string>()
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  }
}
const origin = 'http://127.0.0.1:18080'
const chat = '/studyagent/student?c=7'
const es9 = '/edusimu/animations/9'
const practice = '/physics/app?module=bank'
const id = (n: number) => '12345678-1234-4234-8234-' + String(n).padStart(12, '0')
const frame = (n: number, app: string, path: string) => ({
  source_app: app, nav_id: id(n), path, created_at: Date.now(), title: '', scroll_y: 120, filters: {}, anchor: '',
})
const es = frame(1, 'edusimu', es9)
const hsp = frame(2, 'hsp', practice)
const sa = frame(3, 'studyagent', chat + '#msg-8')

function setup(cold: boolean) {
  const localStorage = storage()
  const sessionStorage = storage()
  const location = {
    origin,
    href: origin + '/studyagent/student?handoff_id=' + 'A'.repeat(43) + '&nav_id=' + id(2)
      + '&return_to=' + encodeURIComponent(practice),
    replace(url: string) { this.href = url },
  }
  Object.assign(globalThis, {
    localStorage, sessionStorage, location, window: { localStorage, sessionStorage },
    history: { replaceState() {} },
    document: { documentElement: { classList: { toggle() {} } } },
    fetch: async (url: string, init: RequestInit) => {
      const headers = new Headers(init.headers)
      assert.equal(headers.get('X-Campus-Request'), '1')
      if (url.endsWith('/consume')) {
        assert.equal(headers.get('Authorization'), cold ? null : 'Bearer access')
        const session = cold ? { app: 'studyagent', access_token: 'access', refresh_token: 'refresh' } : null
        return Response.json({ nav_id: id(2), path: chat, return_to: practice, session })
      }
      assert.equal(headers.get('Authorization'), 'Bearer access')
      if (url.endsWith('/auth/me')) return Response.json({ role: 'student', id: 1 })
      if (url.includes('/navigation/')) return Response.json({ return_to: url.endsWith(id(1)) ? es9 : practice })
      if (url.endsWith('/history/7')) return Response.json({ id: 7, subject: '物理', has_integration_context: true })
      if (url.endsWith('/context')) return Response.json({}, { headers: { ETag: '"' + id(2) + '"' } })
      if (url.endsWith('/open')) {
        const request = JSON.parse(String(init.body))
        assert.equal(request.parent_id, id(2))
        return Response.json({ nav_id: id(3), url: origin + es9 + '?nav_id=' + id(3)
          + '&return_to=' + encodeURIComponent(request.return_to) })
      }
      throw new Error('Unexpected request ' + url)
    },
  })
  entry.leaveEntry()
  if (!cold) {
    auth.storeAuthTokens('access', 'refresh')
    auth.confirmNavigationOwner(1)
  }
}

for (const cold of [false, true]) {
  test((cold ? 'cold' : 'warm') + ' ES9 → HSP → SA → ES9 keeps the destination until landing', async () => {
    setup(cold)
    saveFrames([es, hsp])
    assert.equal(await entry.captureEntry(), true)
    assert.deepEqual(frames(), [es, hsp])
    assert.equal(entry.returnLink.value, practice + '&back_id=' + id(2))
    await entry.openResource(7, 8, { app: 'edusimu', animation_id: 9 }, 42)
    assert.ok(location.href.startsWith(origin + es9 + '?'))
    const outbound = frames()
    assert.deepEqual(outbound.map(f => f.path), [es9, practice, sa.path])
    // The peer's landing rule consumes the existing root and does not append SA.
    const index = outbound.findIndex(f => f.path === es9)
    assert.equal(index, 0)
    assert.deepEqual(outbound.slice(0, index), [])
  })
}

test('returning to the same conversation cuts the stack, including at the root', async () => {
  for (const prefix of [[], [es]]) {
    setup(true)
    saveFrames([...prefix, sa, hsp])
    assert.equal(await entry.captureEntry(), true)
    assert.deepEqual(frames(), prefix)
    assert.equal(entry.returnLink.value, prefix.length ? es9 + '?back_id=' + es.nav_id : '')
  }
})

test('own frame is replaced, missing inbound is restored once, depth is limited to five', () => {
  setup(true)
  saveFrames([es, { ...sa, path: '/studyagent/student?conversation_id=7#msg-1' }, hsp])
  leaveChat(7, sa)
  assert.deepEqual(frames(), [es, sa])
  saveFrames([es])
  saveFrames(planChatLanding(7, hsp.nav_id, hsp.path).items)
  saveFrames(planChatLanding(7, hsp.nav_id, hsp.path).items)
  assert.deepEqual(frames().map(f => f.nav_id), [es.nav_id, hsp.nav_id])
  for (let n = 3; n < 10; n++) leaveChat(n, frame(n, 'studyagent', '/studyagent/student?c=' + n))
  assert.deepEqual(frames().map(f => f.nav_id), [5, 6, 7, 8, 9].map(id))
})

test('first login and same-owner renewal retain navigation, account changes and logout discard it', () => {
  setup(true)
  saveFrames([es, hsp])
  for (let n = 0; n < 2; n++) {
    auth.newGeneration()
    auth.confirmNavigationOwner(1)
    assert.deepEqual(frames(), [es, hsp])
  }
  auth.newGeneration()
  auth.confirmNavigationOwner(2)
  assert.deepEqual(frames(), [])
  saveFrames([es])
  auth.newGeneration('logout')
  assert.deepEqual(frames(), [])
})
