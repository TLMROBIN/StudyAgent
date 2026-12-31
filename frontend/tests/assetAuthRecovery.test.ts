import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'

function storage() {
  const entries = new Map<string, string>()
  return {
    get length() { return entries.size },
    getItem: (key: string) => entries.get(key) ?? null,
    setItem: (key: string, value: string) => entries.set(key, value),
    removeItem: (key: string) => entries.delete(key),
    key: (index: number) => [...entries.keys()][index] ?? null,
  }
}

const dir = await mkdtemp(join(tmpdir(), 'studyagent-asset-auth-test-'))
try {
  await build({
    stdin: {
      contents: "export { default as axios, AxiosError } from 'axios'; export { api } from './src/utils/api'; export * from './src/utils/authSession'",
      resolveDir: new URL('../', import.meta.url).pathname,
    },
    outfile: join(dir, 'api.mjs'),
    bundle: true,
    format: 'esm',
    platform: 'browser',
    define: { 'import.meta.env': JSON.stringify({ BASE_URL: '/studyagent/', VITE_API_BASE_URL: '' }) },
  })

  const localStorage = storage()
  const sessionStorage = storage()
  const window = Object.assign(new EventTarget(), {
    localStorage,
    sessionStorage,
    location: new URL('http://test.local/studyagent/student'),
  })
  Object.assign(globalThis, { window, localStorage, sessionStorage, history: { state: null } })
  const {
    api, axios, AxiosError, storeAuthTokens, CAMPUS_SSO_SESSION_STORAGE_KEY, SESSION_EXPIRED_EVENT, CAMPUS_REOPEN,
    needsCampusReopen, confirmNavigationOwner,
  } = await import(pathToFileURL(join(dir, 'api.mjs')).href)
  const expired: string[] = []
  window.addEventListener(SESSION_EXPIRED_EVENT, event => {
    expired.push((event as CustomEvent<{ message: string }>).detail.message)
  })

  const invalidated = { detail: { error: 'campus_session_invalidated' } }
  const asBlob = (data: unknown) => new Blob([JSON.stringify(data)], { type: 'application/json' })
  let resourceError = asBlob({ detail: 'Unauthorized' })
  let refreshData: Record<string, unknown> = { detail: 'Refresh token expired' }
  let refreshSucceeds = false
  let refreshes = 0

  const adapter = async (config: import('axios').InternalAxiosRequestConfig) => {
    const refreshRequest = config.url?.endsWith('/auth/refresh')
    if (refreshRequest) refreshes++
    if (refreshRequest && refreshSucceeds) {
      return { data: { access_token: 'fresh', refresh_token: 'next-refresh' }, status: 200, statusText: 'OK', headers: {}, config }
    }
    if (config.headers.Authorization === 'Bearer fresh') {
      return { data: new Blob(['image']), status: 200, statusText: 'OK', headers: {}, config }
    }
    throw new AxiosError('Unauthorized', 'ERR_BAD_REQUEST', config, undefined, {
      data: refreshRequest ? refreshData : resourceError, status: 401, statusText: 'Unauthorized', headers: {}, config,
    })
  }
  api.defaults.adapter = adapter
  axios.defaults.adapter = adapter

  const attachment = () => api.get('/chat/attachments/42', { skipAuthRedirect: true, responseType: 'blob' })
  const signIn = () => {
    storeAuthTokens('initial', 'refresh')
    localStorage.setItem(CAMPUS_SSO_SESSION_STORAGE_KEY, '1')
  }

  signIn()
  await assert.rejects(attachment())
  assert.equal(refreshes, 1)
  assert.deepEqual(expired, [], 'an attachment refresh failure must stay local')
  assert.equal(localStorage.getItem('studyagent-access-token'), 'initial')

  refreshSucceeds = true
  assert.equal(await (await attachment()).data.text(), 'image')
  assert.equal(localStorage.getItem('studyagent-access-token'), 'fresh')
  refreshSucceeds = false

  signIn()
  resourceError = asBlob(invalidated)
  const before = refreshes
  await assert.rejects(attachment())
  assert.equal(refreshes, before, 'a blob with explicit campus invalidation must not be refreshed')
  assert.deepEqual(expired, [CAMPUS_REOPEN])
  assert.equal(localStorage.getItem('studyagent-access-token'), null)

  signIn()
  resourceError = asBlob({ detail: 'Unauthorized' })
  refreshData = invalidated
  await assert.rejects(attachment())
  assert.deepEqual(expired, [CAMPUS_REOPEN, CAMPUS_REOPEN], 'refresh can confirm actual campus invalidation')

  signIn()
  refreshData = { detail: 'Refresh token expired' }
  await assert.rejects(api.get('/auth/me'))
  assert.deepEqual(expired, [CAMPUS_REOPEN, CAMPUS_REOPEN, CAMPUS_REOPEN], 'normal API requests still trigger sign-in recovery')
  assert.equal(needsCampusReopen(), true)
  assert.equal(needsCampusReopen(), true, 'reloading the login page must preserve campus recovery mode')
  confirmNavigationOwner(42)
  assert.equal(needsCampusReopen(), false, 'successful authentication ends campus recovery mode')
} finally {
  await rm(dir, { recursive: true, force: true })
}
