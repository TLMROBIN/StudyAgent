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
    if (cold) localStorage.setItem(auth.AUTH_BOUNDARY_KEY, '5')
    saveFrames([es, hsp])
    assert.equal(await entry.captureEntry(), true)
    assert.deepEqual(frames(), [es, hsp])
    assert.equal(sessionStorage.getItem('campus_learning_nav_boundary_seq'), cold ? '5' : '0')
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

test('a new ticket after a known boundary keeps only the newly verified hop', async () => {
  setup(false)
  saveFrames([es, hsp])
  localStorage.setItem(auth.AUTH_BOUNDARY_KEY, '1')
  assert.equal(await entry.captureEntry(), true)
  assert.deepEqual(frames().map(f => f.path), [practice])
  assert.equal(entry.returnLink.value, practice + '&back_id=' + hsp.nav_id)
  assert.equal(sessionStorage.getItem('campus_learning_nav_boundary_seq'), '1')
})

for (const reused of [true, false]) {
  test('a fresh ticket in an owned legacy tab drops pre-boundary frames on ' + (reused ? 'chat reuse' : 'a new chat'), async () => {
    setup(false)
    const oldPractice = frame(4, 'hsp', '/physics/app?practice=11')
    const oldChat = reused ? sa : frame(5, 'studyagent', '/studyagent/student?c=6')
    saveFrames([es, oldPractice, oldChat, frame(6, 'edusimu', '/edusimu/animations/12'), hsp])
    sessionStorage.removeItem('campus_learning_nav_boundary_seq')
    assert.equal(auth.navigationOwner(), '1')
    localStorage.setItem(auth.AUTH_BOUNDARY_KEY, '1')
    const request = globalThis.fetch
    const lookups: string[] = []
    globalThis.fetch = async (input, init) => {
      const url = String(input)
      if (url.includes('/navigation/')) lookups.push(url.split('/').pop()!)
      if (url.endsWith(oldPractice.nav_id)) return Response.json({ return_to: oldPractice.path })
      return request(input, init)
    }
    assert.equal(await entry.captureEntry(), true)
    assert.deepEqual(lookups, [hsp.nav_id])
    assert.deepEqual(frames().map(f => f.nav_id), [hsp.nav_id])
    assert.equal(entry.returnLink.value, practice + '&back_id=' + hsp.nav_id)
    assert.equal(sessionStorage.getItem('campus_learning_nav_boundary_seq'), '1')
    await entry.openResource(7, 8, { app: 'edusimu', animation_id: 9 }, 42)
    assert.deepEqual(frames().map(f => f.nav_id), [hsp.nav_id, sa.nav_id])
  })
}

test('a legacy stack without a tab sequence cannot restore a previous return source', async () => {
  setup(false)
  saveFrames([es, hsp])
  sessionStorage.removeItem('campus_learning_nav_boundary_seq')
  sessionStorage.setItem('campus_learning_nav_owner', '1')
  localStorage.setItem(auth.AUTH_BOUNDARY_KEY, '5')
  location.href = origin + chat + '&nav_id=' + hsp.nav_id
  assert.equal(await entry.captureEntry(), true)
  assert.deepEqual(frames(), [])
  assert.equal(entry.returnLink.value, '')
  assert.equal(sessionStorage.getItem('campus_learning_nav_owner'), null)
  assert.equal(sessionStorage.getItem('campus_learning_nav_boundary_seq'), '5')
})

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

for (const retained of [true, false]) {
  test('reused chat → ES9 → back recovers ' + (retained ? 'w1' : 'no parent') + ' without history.state', async () => {
    setup(false)
    const w1 = frame(1, 'hsp', '/physics/app?practice=w1')
    const t2 = frame(3, 'hsp', '/physics/app?trial=t2')
    const prefix = retained ? [w1] : []
    const expected = retained ? w1.nav_id : null
    const button = retained ? w1.path + '&back_id=' + w1.nav_id : ''
    const dest = chat + '#msg-8'
    saveFrames([...prefix, frame(2, 'studyagent', dest), t2])
    location.href = origin + '/studyagent/student?handoff_id=' + 'A'.repeat(43) + '&nav_id=' + t2.nav_id
      + '&return_to=' + encodeURIComponent(t2.path)
    let opened: any
    const request = globalThis.fetch
    Object.assign(globalThis, {
      history: { state: null, replaceState(_state: unknown, _title: string, url: string) { location.href = origin + url } },
      fetch: async (url: string, init: RequestInit) => {
        if (url.endsWith('/consume')) return Response.json({ nav_id: t2.nav_id, path: chat, return_to: t2.path })
        if (url.endsWith('/navigation/' + t2.nav_id)) return Response.json({ return_to: t2.path })
        if (url.endsWith('/navigation/' + w1.nav_id)) return Response.json({ return_to: w1.path })
        if (url.endsWith('/context')) {
          const tag = new Headers(init.headers).get('If-Match')
          assert.ok(!tag || tag === '"' + t2.nav_id + '"')
          return Response.json({}, { headers: { ETag: '"' + t2.nav_id + '"' } })
        }
        if (url.endsWith('/open')) {
          opened = JSON.parse(String(init.body))
          return Response.json({ nav_id: id(4), url: origin + es9 + '?nav_id=' + id(4)
            + '&return_to=' + encodeURIComponent(opened.return_to) })
        }
        if (url.endsWith('/navigation/' + id(4))) {
          const headers = new Headers()
          if (opened.parent_id) headers.set('Link', '</api/integration/v1/navigation/' + opened.parent_id + '>; rel="up"')
          return Response.json({ return_to: opened.return_to }, { headers })
        }
        return request(url, init)
      },
    })
    assert.equal(await entry.captureEntry(), true)
    assert.deepEqual(frames(), prefix)
    assert.equal(entry.returnLink.value, button)
    const reloaded = await server.ssrLoadModule('/src/utils/integration.ts?landed=' + retained)
    assert.equal(await reloaded.captureEntry(), true)
    assert.equal(reloaded.returnLink.value, button)
    await reloaded.openResource(7, 8, { app: 'edusimu', animation_id: 9 }, 42)
    assert.equal(opened.parent_id, expected)
    assert.equal(opened.return_to, dest)
    assert.equal(frames().at(-1).nav_id, id(4))
    location.href = origin + chat + '&back_id=' + id(4) + '#msg-8'
    for (let reload = 0; reload < 2; reload++) {
      const fresh = await server.ssrLoadModule('/src/utils/integration.ts?fresh=' + retained + '-' + reload)
      assert.equal(history.state, null)
      assert.equal(await fresh.captureEntry(), true)
      assert.equal(fresh.returnLink.value, button)
      assert.deepEqual(frames(), prefix)
      assert.equal(location.href, origin + chat + '&back_id=' + id(4) + '#msg-8')
    }
  })
}

for (const who of ['same', 'other', 'logout', 'unavailable', 'unknown', 'nonstudent', 'cleared']) {
  test('cross-tab generation freezes before verifying ' + who, async () => {
    setup(false)
    saveFrames([es])
    const events = new EventTarget()
    const doc = new EventTarget()
    const activity: string[] = []
    for (const name of ['freeze', 'visible']) {
      events.addEventListener('studyagent:' + name, () => activity.push(name))
    }
    let resolve!: (value: Response) => void
    const response = new Promise<Response>(done => { resolve = done })
    Object.assign(globalThis, {
      window: Object.assign(events, { localStorage, sessionStorage }),
      document: Object.assign(doc, { ...document, visibilityState: 'visible' }),
      fetch: (url: string, init: RequestInit) => {
        assert.ok(url.endsWith('/auth/me'))
        assert.equal(new Headers(init.headers).get('Authorization'), 'Bearer new')
        return response.then(value => value.clone())
      },
    })
    if (who === 'unknown') sessionStorage.removeItem('studyagent-nav-owner')
    entry.installIsolation()
    auth.storeAuthTokens('new', 'next')
    localStorage.setItem(auth.GENERATION_KEY, who === 'logout' ? 'logout:next' : 'next')
    if (who === 'cleared') auth.clearStoredAuthTokens()
    events.dispatchEvent(Object.assign(new Event('storage'), { key: auth.GENERATION_KEY, newValue: auth.generation() }))
    assert.equal(entry.isMasked(), true)
    assert.deepEqual(activity, ['freeze'])
    if (who === 'same') assert.deepEqual(frames(), [es])
    resolve(Response.json({ role: who === 'nonstudent' ? 'teacher' : 'student', id: who === 'other' ? 2 : 1 },
      { status: who === 'unavailable' ? 503 : 200 }))
    await new Promise(done => setImmediate(done))
    if (who === 'same') {
      assert.equal(entry.isMasked(), false)
      assert.deepEqual(activity, ['freeze', 'visible'])
      doc.dispatchEvent(new Event('visibilitychange'))
      await new Promise(done => setImmediate(done))
      assert.deepEqual(frames(), [es])
      assert.equal(entry.isMasked(), false)
    } else {
      assert.equal(entry.isMasked(), true)
      assert.deepEqual(frames(), [])
      assert.equal(location.href, '/studyagent/login')
    }
  })
}

async function isolatedChat() {
  setup(false)
  saveFrames([es, hsp])
  assert.equal(await entry.captureEntry(), true)
  assert.equal(entry.returnLink.value, practice + '&back_id=' + hsp.nav_id)
  assert.deepEqual(frames(), [es, hsp])
  const activity: string[] = []
  const events = new EventTarget()
  for (const name of ['freeze', 'visible']) {
    events.addEventListener('studyagent:' + name, () => activity.push(name))
  }
  Object.assign(globalThis, {
    window: Object.assign(events, { localStorage, sessionStorage }),
    document: Object.assign(new EventTarget(), { ...document, visibilityState: 'visible' }),
    fetch: async () => Response.json({ role: 'student', id: 1 }),
  })
  entry.installIsolation()
  return () => {
    assert.equal(entry.isMasked(), true)
    assert.deepEqual(frames(), [])
    assert.equal(entry.returnLink.value, '')
    assert.equal(location.href, '/studyagent/login')
    assert.ok(activity.includes('freeze') && !activity.includes('visible'))
    assert.equal(auth.getStoredAccessToken(), 'new')
    assert.equal(auth.getStoredRefreshToken(), 'next')
  }
}

const tick = () => new Promise(done => setImmediate(done))

for (const reason of ['logout', 'switch', 'renew'] as const) {
  for (const key of ['', 'nav_id', 'back_id']) {
    test(`new document after ${reason} reopens ${key || 'direct chat'} with tab storage intact`, async () => {
      await isolatedChat()
      window.dispatchEvent(Object.assign(new Event('pagehide'), { persisted: false }))
      const tab = sessionStorage
      const peer = storage()
      Object.assign(globalThis, { sessionStorage: peer, window: { localStorage, sessionStorage: peer } })
      if (reason !== 'renew') {
        auth.newGeneration(reason)
        auth.clearStoredAuthTokens()
      }
      auth.storeAuthTokens('new', 'next')
      auth.newGeneration()
      auth.confirmNavigationOwner(1)

      const crossed = reason !== 'renew'
      const address = chat + (key ? '&' + key + '=' + (key === 'back_id' ? sa : hsp).nav_id : '')
      location.href = origin + address
      let lookups = 0
      let parent: unknown
      Object.assign(globalThis, {
        sessionStorage: tab, window: Object.assign(new EventTarget(), { localStorage, sessionStorage: tab }),
        document: Object.assign(new EventTarget(), { documentElement: { classList: { toggle() {} } }, visibilityState: 'visible' }),
        history: {
          state: { campusNav: hsp.nav_id, campusReturn: hsp.nav_id } as unknown,
          replaceState(state: unknown, _title: string, url?: string) {
            this.state = state
            if (url) location.href = origin + url
          },
        },
        fetch: async (url: string, init: RequestInit) => {
          assert.equal(new Headers(init.headers).get('Authorization'), 'Bearer new')
          if (url.endsWith('/auth/me')) return Response.json({ role: 'student', id: 1 })
          if (url.endsWith('/history/7')) return Response.json({ id: 7, subject: '物理', has_integration_context: true })
          if (url.endsWith('/context')) return Response.json({}, { headers: { ETag: '"' + hsp.nav_id + '"' } })
          if (url.includes('/navigation/')) {
            lookups++
            if (url.endsWith(sa.nav_id)) return Response.json({ return_to: chat },
              { headers: { Link: '</api/integration/v1/navigation/' + hsp.nav_id + '>; rel="up"' } })
            return Response.json({ return_to: practice })
          }
          if (url.endsWith('/open')) {
            const body = JSON.parse(String(init.body))
            parent = body.parent_id
            return Response.json({ nav_id: id(4), url: origin + '/edusimu/animations/12?nav_id=' + id(4)
              + '&return_to=' + encodeURIComponent(body.return_to) })
          }
          throw new Error('Unexpected request ' + url)
        },
      })
      assert.deepEqual(frames(), [es, hsp])
      const fresh = await server.ssrLoadModule('/src/utils/integration.ts?reopen=' + reason + key)
      assert.equal(await fresh.captureEntry(), true)
      fresh.installIsolation()
      window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: false }))
      await tick()
      assert.equal(fresh.isMasked(), false)
      const retained = crossed ? [] : [es, hsp]
      assert.deepEqual(frames(), retained)
      assert.equal(fresh.returnLink.value, !crossed && key ? practice + '&back_id=' + hsp.nav_id : '')
      if (crossed) {
        assert.equal(lookups, 0)
        assert.equal(history.state, null)
        assert.equal(location.href, origin + chat)
      }
      assert.equal(tab.getItem('campus_learning_nav_boundary_seq'), crossed ? '1' : '0')
      await fresh.openResource(7, 8, { app: 'edusimu', animation_id: 12 }, 42)
      assert.equal(parent, !crossed && key ? hsp.nav_id : null)
      assert.deepEqual(frames().map(f => f.path), [...retained.map(f => f.path), sa.path])
      assert.equal(auth.getStoredAccessToken(), 'new')
      assert.equal(auth.getStoredRefreshToken(), 'next')
    })
  }
}

test('ordinary same-owner re-login keeps the verified stack and return link', async () => {
  await isolatedChat()
  auth.storeAuthTokens('new', 'next')
  const newValue = auth.newGeneration()
  window.dispatchEvent(Object.assign(new Event('storage'), { key: auth.GENERATION_KEY, newValue }))
  assert.equal(entry.isMasked(), true)
  await tick()
  assert.equal(entry.isMasked(), false)
  assert.deepEqual(frames(), [es, hsp])
  assert.equal(entry.returnLink.value, practice + '&back_id=' + hsp.nav_id)
})

test('a late navigation response cannot restore the link after logout', async () => {
  const assertIsolated = await isolatedChat()
  let finish!: (value: Response) => void
  const pending = new Promise<Response>(resolve => { finish = resolve })
  globalThis.fetch = async url => {
    if (String(url).endsWith('/history/7')) return pending
    return Response.json({ return_to: practice })
  }
  document.dispatchEvent(new Event('visibilitychange'))
  await tick()
  auth.storeAuthTokens('new', 'next')
  window.dispatchEvent(Object.assign(new Event('storage'), { key: auth.GENERATION_KEY, newValue: 'logout:g' }))
  assertIsolated()
  finish(Response.json({ id: 7, subject: '物理' }))
  await tick()
  assertIsolated()
})

for (const reason of ['logout', 'switch']) {
  for (const interleaved of [false, true]) {
    test(`delayed ${reason} survives same-owner re-login (${interleaved ? 'interleaved' : 'burst'})`, async () => {
      const assertIsolated = await isolatedChat()
      // Simulate a peer with only the generation protocol. Queue its complete
      // storage events until the ordinary login has overwritten the marker.
      const queue: Event[] = []
      function write(key: string, newValue: string | null) {
        const oldValue = localStorage.getItem(key)
        if (newValue === null) localStorage.removeItem(key)
        else localStorage.setItem(key, newValue)
        queue.push(Object.assign(new Event('storage'), { key, oldValue, newValue, storageArea: localStorage }))
      }
      write(auth.GENERATION_KEY, reason + ':g')
      write(auth.ACCESS_TOKEN_STORAGE_KEY, null)
      write(auth.REFRESH_TOKEN_STORAGE_KEY, null)
      write(auth.ACCESS_TOKEN_STORAGE_KEY, 'new')
      write(auth.REFRESH_TOKEN_STORAGE_KEY, 'next')
      write(auth.GENERATION_KEY, 'next')
      for (const event of queue) {
        window.dispatchEvent(event)
        assertIsolated()
        if (interleaved) await tick()
      }
      document.dispatchEvent(new Event('visibilitychange'))
      await tick()
      assertIsolated()
    })
  }
}

for (const trigger of ['resume', 'sequence', 'clear', 'removed', 'empty']) {
  test('old page stays isolated during pending profile check on ' + trigger, async () => {
    const assertIsolated = await isolatedChat()
    let done!: (value: Response) => void
    const pending = new Promise<Response>(resolve => { done = resolve })
    auth.storeAuthTokens('new', 'next')
    localStorage.setItem(auth.GENERATION_KEY, 'next')
    globalThis.fetch = () => pending
    window.dispatchEvent(Object.assign(new Event('storage'), { key: auth.GENERATION_KEY, newValue: 'next' }))
    assert.deepEqual(frames(), [es, hsp])
    if (trigger === 'resume') {
      localStorage.setItem('studyagent-auth-boundary-seq', '1')
      document.dispatchEvent(new Event('visibilitychange'))
    } else {
      const key = trigger === 'clear' ? null : trigger === 'sequence' ? 'studyagent-auth-boundary-seq' : auth.GENERATION_KEY
      const newValue = trigger === 'sequence' ? '1' : trigger === 'empty' ? '' : null
      window.dispatchEvent(Object.assign(new Event('storage'), { key, oldValue: null, newValue }))
    }
    assertIsolated()
    done(Response.json({ role: 'student', id: 1 }))
    await tick()
    assertIsolated()
  })
}

test('only explicit boundaries and session clearing advance the persistent sequence', () => {
  setup(false)
  const seq = () => Number(localStorage.getItem('studyagent-auth-boundary-seq'))
  auth.storeAuthTokens('new', 'next')
  auth.newGeneration()
  assert.equal(seq(), 0)
  auth.newGeneration('logout')
  assert.equal(seq(), 1)
  auth.clearStoredAuthTokens()
  assert.equal(seq(), 1)
  auth.storeAuthTokens('new', 'next')
  auth.newGeneration()
  assert.equal(seq(), 1)
  auth.newGeneration('switch')
  assert.equal(seq(), 2)
  auth.newGeneration()
  auth.clearStoredAuthTokens()
  assert.equal(seq(), 3)
})
