import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const testDir = dirname(fileURLToPath(import.meta.url))

// 1. API contract tests for admin pilot status & config endpoints
const apiBuildDir = await mkdtemp(join(tmpdir(), 'studyagent-admin-qp-api-test-'))
try {
  await build({
    entryPoints: [resolve(testDir, '../src/utils/api.ts')],
    outfile: join(apiBuildDir, 'api.mjs'),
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

  const apiModule = await import(pathToFileURL(join(apiBuildDir, 'api.mjs')).href)

  const recorded: Array<{
    method: string
    url: string
    headers: Record<string, string>
    data?: unknown
    signal?: AbortSignal
  }> = []
  let getCallCount = 0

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
      data: typeof config.data === 'string' ? JSON.parse(config.data) : config.data,
      signal: config.signal,
    })

    if (config.url === '/question-profile/admin/status' && config.method === 'get') {
      getCallCount += 1
      if (getCallCount === 1) {
        // Header ETag must take precedence over body revision
        return {
          status: 200,
          statusText: 'OK',
          headers: { ETag: '"7"' },
          config,
          data: {
            enabled: true,
            all_students: false,
            subjects: ['物理', '语文'],
            classroom_ids: [101, 102],
            student_ids: [2001],
            revision: 5,
            updated_at: '2026-12-27T10:00:00+00:00',
            worker: {
              queue_depth: 2,
              queue_capacity: 128,
              counters: { ready: 14 },
              completion_to_record_p95_seconds: 1.25,
            },
          },
        }
      }
      // Missing ETag header must fall back safely to data.revision
      return {
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
        data: {
          enabled: false,
          all_students: false,
          subjects: ['物理'],
          classroom_ids: [],
          student_ids: [],
          revision: 0,
          updated_at: null,
          worker: null,
        },
      }
    }

    if (config.url === '/question-profile/admin/config' && config.method === 'put') {
      const payload = typeof config.data === 'string' ? JSON.parse(config.data) : config.data
      return {
        status: 200,
        statusText: 'OK',
        headers: { etag: '"8"' },
        config,
        data: {
          enabled: payload.enabled,
          all_students: payload.all_students,
          subjects: payload.subjects,
          classroom_ids: payload.classroom_ids,
          student_ids: payload.student_ids,
          revision: 8,
          updated_at: '2026-12-27T10:05:00+00:00',
          worker: null,
        },
      }
    }

    throw new Error(`Unexpected request: ${config.method} ${config.url}`)
  }

  const controller = new AbortController()
  const statusWithHeader = await apiModule.fetchQuestionProfileAdminStatus(controller.signal)
  assert.equal(statusWithHeader.etag, '"7"', 'ETag response header must take precedence over body revision')
  assert.equal(statusWithHeader.revision, 5)
  assert.equal(statusWithHeader.enabled, true)
  assert.deepEqual(statusWithHeader.classroom_ids, [101, 102])
  assert.deepEqual(statusWithHeader.student_ids, [2001])
  assert.deepEqual(statusWithHeader.worker, {
    queue_depth: 2,
    queue_capacity: 128,
    counters: { ready: 14 },
    completion_to_record_p95_seconds: 1.25,
  })
  assert.equal(recorded[0].method, 'GET')
  assert.equal(recorded[0].url, '/question-profile/admin/status')
  assert.equal(recorded[0].headers['cache-control'], 'no-store')
  assert.equal(recorded[0].signal, controller.signal)

  const statusFallback = await apiModule.fetchQuestionProfileAdminStatus()
  assert.equal(statusFallback.etag, '"0"', 'missing ETag header must fall back to quoted data.revision')
  assert.equal(statusFallback.worker, null)

  // Missing or invalid If-Match must be rejected on frontend before any HTTP call
  const countBeforeReject = recorded.length
  await assert.rejects(
    apiModule.updateQuestionProfileAdminConfig(
      {
        enabled: true,
        all_students: true,
        subjects: ['物理'],
        classroom_ids: [],
        student_ids: [],
        reason_code: 'start_pilot',
      },
      '',
    ),
    /缺少有效的配置修订版本/,
  )
  await assert.rejects(
    apiModule.updateQuestionProfileAdminConfig(
      {
        enabled: true,
        all_students: true,
        subjects: ['物理'],
        classroom_ids: [],
        student_ids: [],
        reason_code: 'start_pilot',
      },
      '   ',
    ),
    /缺少有效的配置修订版本/,
  )
  await assert.rejects(
    apiModule.updateQuestionProfileAdminConfig(
      {
        enabled: true,
        all_students: true,
        subjects: ['物理'],
        classroom_ids: [],
        student_ids: [],
        reason_code: 'start_pilot',
      },
      '"not-a-number"',
    ),
    /缺少有效的配置修订版本/,
  )
  assert.equal(recorded.length, countBeforeReject, 'invalid If-Match must not fire any network request')

  const updated = await apiModule.updateQuestionProfileAdminConfig(
    {
      enabled: true,
      all_students: true,
      subjects: ['物理', '语文'],
      classroom_ids: [101],
      student_ids: [2001],
      reason_code: 'adjust_scope',
    },
    '"7"',
  )
  assert.equal(updated.etag, '"8"')
  assert.equal(updated.revision, 8)
  const putCall = recorded.at(-1)!
  assert.equal(putCall.method, 'PUT')
  assert.equal(putCall.url, '/question-profile/admin/config')
  assert.equal(putCall.headers['if-match'], '"7"')
  assert.equal(putCall.headers['cache-control'], 'no-store')
  assert.match(putCall.headers['content-type'], /application\/json/)
  assert.deepEqual(putCall.data, {
    enabled: true,
    all_students: true,
    subjects: ['物理', '语文'],
    classroom_ids: [101],
    student_ids: [2001],
    reason_code: 'adjust_scope',
  })
} finally {
  await rm(apiBuildDir, { recursive: true, force: true })
}

// 2. Component script behavior tests (start_pilot, adjust_scope, pause_pilot, 409, validation, preserved scope)
const componentSource = await readFile(resolve(testDir, '../src/components/AdminQuestionProfilePilotCard.vue'), 'utf8')
const dashboardSource = await readFile(resolve(testDir, '../src/views/AdminDashboard.vue'), 'utf8')
const scriptMatch = componentSource.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)
assert.ok(scriptMatch, 'AdminQuestionProfilePilotCard.vue must contain <script setup lang="ts">')

const compBuildDir = await mkdtemp(join(tmpdir(), 'studyagent-admin-qp-comp-test-'))
const listeners = new Map<string, Set<(...args: any[]) => void>>()
const apiCalls: Array<{ kind: 'get' | 'put'; payload?: any; ifMatch?: string }> = []
const messages: Array<{ kind: string; text: string }> = []
let confirmBehavior: 'resolve' | 'reject' = 'resolve'
let nextGetHandler: () => Promise<any>
let nextPutHandler: (payload: any, ifMatch: string) => Promise<any>

;(globalThis as any).window = {
  addEventListener: (event: string, fn: (...args: any[]) => void) => {
    if (!listeners.has(event)) listeners.set(event, new Set())
    listeners.get(event)!.add(fn)
  },
  removeEventListener: (event: string, fn: (...args: any[]) => void) => {
    listeners.get(event)?.delete(fn)
  },
}
;(globalThis as any).__qpPilotTest = {
  auth: { user: { id: 1, role: 'admin' }, accessToken: 'admin-token' },
  generation: 'gen-1',
  fetchQuestionProfileAdminStatus: async () => {
    apiCalls.push({ kind: 'get' })
    return nextGetHandler()
  },
  updateQuestionProfileAdminConfig: async (payload: any, ifMatch: string) => {
    apiCalls.push({ kind: 'put', payload, ifMatch })
    return nextPutHandler(payload, ifMatch)
  },
  confirm: async () => {
    if (confirmBehavior === 'reject') throw 'cancel'
  },
  messageSuccess: (text: string) => messages.push({ kind: 'success', text }),
}

try {
  await build({
    stdin: {
      contents:
        scriptMatch[1]
        + '\nexport { status, draftSubjects, draftAllStudents, loading, saving, loadError, actionError, conflictDetected, hasPreservedScope, hasScopeChanges, canStartPilot, canSaveRunningScope, validationHint, workerSummaryLabel, scopeSummaryLabel, loadStatus, submitConfig, clearState };',
      resolveDir: resolve(testDir, '../src/components'),
      loader: 'ts',
    },
    outfile: join(compBuildDir, 'pilotCard.mjs'),
    bundle: true,
    format: 'esm',
    platform: 'node',
    plugins: [
      {
        name: 'pilot-card-mocks',
        setup(builder) {
          builder.onResolve(
            { filter: /^(vue|element-plus|axios)$|\.\.\/(?:utils|stores)\// },
            (args) => ({ path: args.path, namespace: 'mock' }),
          )
          builder.onLoad({ filter: /.*/, namespace: 'mock' }, (args) => {
            if (args.path === 'vue') {
              return {
                contents: `export { ref, computed, watch } from ${JSON.stringify(
                  resolve(testDir, '../node_modules/vue/dist/vue.runtime.esm-bundler.js'),
                )}; export const onMounted = () => {}; export const onBeforeUnmount = () => {};`,
                resolveDir: resolve(testDir, '..'),
              }
            }
            if (args.path === 'axios') {
              return {
                contents: 'export default { isAxiosError: (err) => Boolean(err && err.isAxiosError) };',
              }
            }
            if (args.path === 'element-plus') {
              return {
                contents: `export const ElMessage = { success: (t) => globalThis.__qpPilotTest.messageSuccess(t) };
                  export const ElMessageBox = { confirm: (...args) => globalThis.__qpPilotTest.confirm(...args) };`,
              }
            }
            if (args.path.endsWith('/auth')) {
              return { contents: 'export const useAuthStore = () => globalThis.__qpPilotTest.auth;' }
            }
            if (args.path.endsWith('/authSession')) {
              return {
                contents: `export const AUTH_BOUNDARY_EVENT = 'sa:auth-boundary';
                  export const AUTH_BOUNDARY_KEY = 'sa:auth-boundary-key';
                  export const GENERATION_KEY = 'sa:gen-key';
                  export const SESSION_EXPIRED_EVENT = 'sa:session-expired';
                  export const generation = () => globalThis.__qpPilotTest.generation;`,
              }
            }
            if (args.path.endsWith('/api')) {
              return {
                contents: `export const { fetchQuestionProfileAdminStatus, updateQuestionProfileAdminConfig } = globalThis.__qpPilotTest;`,
              }
            }
            if (args.path.endsWith('/questionProfile')) {
              return {
                contents: `export const DEFAULT_PILOT_SUBJECTS = ['物理', '语文'];
                  export const QUESTION_PROFILE_TRIAL_DISCLAIMER = '试行版：新功能刚上线，可能还不稳定，判断也可能不准。';`,
              }
            }
            return { contents: 'export default {};' }
          })
        },
      },
    ],
  })

  const card = await import(pathToFileURL(join(compBuildDir, 'pilotCard.mjs')).href)

  // Case A: initial closed state with empty scope -> cannot start until all_students or preserved scope + >=1 subject
  nextGetHandler = async () => ({
    enabled: false,
    all_students: false,
    subjects: ['物理', '语文'],
    classroom_ids: [],
    student_ids: [],
    revision: 0,
    etag: '"0"',
    updated_at: null,
    worker: null,
  })
  await card.loadStatus()
  assert.equal(card.status.value.enabled, false)
  assert.equal(card.scopeSummaryLabel.value, '未配置')
  assert.equal(card.workerSummaryLabel.value, '未开启或已隐藏（试点人数少于 10 人时隐藏明细）')
  assert.equal(card.canStartPilot.value, false, 'must block start when all_students=false and no preserved scope')
  assert.match(card.validationHint.value, /全校学生/)

  card.draftAllStudents.value = true
  card.draftSubjects.value = []
  assert.equal(card.canStartPilot.value, false, 'must require at least one subject to start')
  assert.match(card.validationHint.value, /至少勾选一个学科/)

  card.draftSubjects.value = ['物理']
  assert.equal(card.canStartPilot.value, true)

  // Case B: existing classroom_ids / student_ids are preserved across start_pilot, adjust_scope, pause_pilot
  nextGetHandler = async () => ({
    enabled: false,
    all_students: false,
    subjects: ['物理'],
    classroom_ids: [11, 12],
    student_ids: [301],
    revision: 2,
    etag: '"2"',
    updated_at: '2026-12-27T08:00:00+00:00',
    worker: null,
  })
  await card.loadStatus()
  assert.equal(card.hasPreservedScope.value, true)
  assert.equal(card.scopeSummaryLabel.value, '按班级或指定学生')
  assert.equal(card.canStartPilot.value, true, 'preserved classroom/student scope allows starting without all_students')

  // Start pilot (confirm accepted) -> PUT start_pilot + immediate GET re-read
  let serverState = {
    enabled: true,
    all_students: false,
    subjects: ['物理'],
    classroom_ids: [11, 12],
    student_ids: [301],
    revision: 3,
    etag: '"3"',
    updated_at: '2026-12-27T08:10:00+00:00',
    worker: {
      queue_depth: 1,
      queue_capacity: 128,
      counters: { ready: 20 },
      completion_to_record_p95_seconds: 0.8,
    },
  }
  nextPutHandler = async () => ({ ...serverState, worker: null })
  nextGetHandler = async () => serverState
  const beforeStartCalls = apiCalls.length
  await card.submitConfig('start_pilot')
  assert.equal(apiCalls.length, beforeStartCalls + 2, 'submit must PUT then immediately re-read GET status')
  assert.equal(apiCalls[beforeStartCalls].kind, 'put')
  assert.equal(apiCalls[beforeStartCalls].ifMatch, '"2"')
  assert.deepEqual(apiCalls[beforeStartCalls].payload, {
    enabled: true,
    all_students: false,
    subjects: ['物理'],
    classroom_ids: [11, 12],
    student_ids: [301],
    reason_code: 'start_pilot',
  })
  assert.equal(apiCalls[beforeStartCalls + 1].kind, 'get')
  assert.equal(card.status.value.etag, '"3"')
  assert.match(card.workerSummaryLabel.value, /队列 1 \/ 128/)

  // Running state: adjust_scope disabled until changed
  assert.equal(card.hasScopeChanges.value, false)
  assert.equal(card.canSaveRunningScope.value, false)
  card.draftSubjects.value = ['物理', '语文']
  card.draftAllStudents.value = true
  assert.equal(card.hasScopeChanges.value, true)
  assert.equal(card.canSaveRunningScope.value, true)

  serverState = {
    ...serverState,
    all_students: true,
    subjects: ['物理', '语文'],
    revision: 4,
    etag: '"4"',
  }
  nextPutHandler = async () => ({ ...serverState, worker: null })
  nextGetHandler = async () => serverState
  const beforeAdjustCalls = apiCalls.length
  await card.submitConfig('adjust_scope')
  assert.equal(apiCalls[beforeAdjustCalls].ifMatch, '"3"')
  assert.deepEqual(apiCalls[beforeAdjustCalls].payload, {
    enabled: true,
    all_students: true,
    subjects: ['物理', '语文'],
    classroom_ids: [11, 12],
    student_ids: [301],
    reason_code: 'adjust_scope',
  })
  assert.equal(apiCalls[beforeAdjustCalls + 1].kind, 'get')
  assert.equal(card.status.value.etag, '"4"')

  // Pause pilot: enabled=false, all_students=false, preserves subjects & classroom_ids & student_ids, reason_code=pause_pilot
  serverState = {
    enabled: false,
    all_students: false,
    subjects: ['物理', '语文'],
    classroom_ids: [11, 12],
    student_ids: [301],
    revision: 5,
    etag: '"5"',
    updated_at: '2026-12-27T08:20:00+00:00',
    worker: null,
  }
  nextPutHandler = async () => serverState
  nextGetHandler = async () => serverState
  const beforePauseCalls = apiCalls.length
  await card.submitConfig('pause_pilot')
  assert.equal(apiCalls[beforePauseCalls].ifMatch, '"4"')
  assert.deepEqual(apiCalls[beforePauseCalls].payload, {
    enabled: false,
    all_students: false,
    subjects: ['物理', '语文'],
    classroom_ids: [11, 12],
    student_ids: [301],
    reason_code: 'pause_pilot',
  })
  assert.equal(apiCalls[beforePauseCalls + 1].kind, 'get')
  assert.equal(card.status.value.enabled, false)
  assert.equal(card.status.value.etag, '"5"')

  // Case C: 409 Conflict shows explicit message and NEVER silently retries
  card.draftAllStudents.value = true
  nextPutHandler = async () => {
    const err: any = new Error('Conflict')
    err.isAxiosError = true
    err.response = { status: 409, data: { detail: '记录已更新，请刷新后重试' } }
    throw err
  }
  const beforeConflictCalls = apiCalls.length
  await card.submitConfig('start_pilot')
  assert.equal(apiCalls.length, beforeConflictCalls + 1, '409 must not trigger silent retry')
  assert.equal(card.conflictDetected.value, true)
  assert.equal(card.actionError.value, '配置已被其他人更新，请刷新后确认最新状态再操作')

  // Case D: 403 / 503 on load clears stale config so expired data never masquerades as success
  nextGetHandler = async () => {
    const err: any = new Error('Forbidden')
    err.isAxiosError = true
    err.response = { status: 403, data: { detail: 'Forbidden' } }
    throw err
  }
  await card.loadStatus()
  assert.equal(card.status.value, null, 'failed load must clear stale config state')
  assert.match(card.loadError.value, /管理员权限/)

  nextGetHandler = async () => {
    const err: any = new Error('Unavailable')
    err.isAxiosError = true
    err.response = { status: 503, data: { detail: '提问画像暂不可用' } }
    throw err
  }
  await card.loadStatus()
  assert.equal(card.status.value, null)
  assert.match(card.loadError.value, /暂时不可用/)
} finally {
  await rm(compBuildDir, { recursive: true, force: true })
  delete (globalThis as any).__qpPilotTest
}

// 3. Static source guardrails (mounting, disclaimer, privacy, Chrome 80 safety)
assert.match(
  dashboardSource,
  /<AdminQuestionProfilePilotCard v-if="isAdmin" \/>/,
  'AdminDashboard must mount pilot switch card for admin role only',
)
assert.match(
  componentSource,
  /QUESTION_PROFILE_TRIAL_DISCLAIMER/,
  'pilot card must reference QUESTION_PROFILE_TRIAL_DISCLAIMER',
)
assert.match(componentSource, /试行版/, 'pilot card must clearly show trial badge')
assert.match(componentSource, /Asia\/Shanghai/, 'pilot card must format updated_at in Beijing time')
assert.match(
  componentSource,
  /保留已有指定范围（\{\{\s*preservedClassroomCount\s*\}\} 班 \/ \{\{\s*preservedStudentCount\s*\}\} 人）/,
  'pilot card must display preserved scope counts without exposing student details',
)
assert.doesNotMatch(
  componentSource,
  /localStorage\.setItem|sessionStorage\.setItem/,
  'pilot card must not persist admin config to web storage',
)
assert.doesNotMatch(
  componentSource,
  /\binset\s*:|\bdvh\b/,
  'pilot card CSS must avoid inset/dvh for Chrome 80 compatibility',
)

console.log('adminQuestionProfilePilot API + component logic + guardrails: passed')
