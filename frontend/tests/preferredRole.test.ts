import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'

import {
  clearPreferredRoleMemory,
  clearPreferredRoleSubject,
  getPreferredRole,
  preferredRoleStorageKey,
  resolveRoleForExistingConversation,
  resolveRoleForNewSession,
  setPreferredRole,
} from '../src/utils/preferredRole.ts'

function createMemoryStorage() {
  const map = new Map<string, string>()
  return {
    map,
    getItem(key: string) {
      return map.get(key) ?? null
    },
    setItem(key: string, value: string) {
      map.set(key, value)
    },
  }
}

const sampleRoles = [
  { id: 4, name: 'warm_partner_v2', display_name: '暖心鼓励搭档', emoji: '🌞', description: '暖心' },
  { id: 5, name: 'stoic_sharp_v2', display_name: '冷面点睛高手', emoji: '🧊', description: '冷静' },
]

// 1. Account & subject isolation
const storage = createMemoryStorage()
clearPreferredRoleMemory()
assert.equal(preferredRoleStorageKey(101), 'studyagent:preferred-role:v1:101')
assert.equal(getPreferredRole(storage, 101, '物理'), null, 'defaults to standard tutor')

setPreferredRole(storage, 101, '物理', 4)
assert.equal(getPreferredRole(storage, 101, '物理'), 4)
assert.equal(getPreferredRole(storage, 101, '数学'), null, 'subject scoped')
assert.equal(getPreferredRole(storage, 102, '物理'), null, 'account scoped')

// 2. Refresh / new session resolution
assert.deepEqual(
  resolveRoleForNewSession(storage, 101, '物理', sampleRoles, true),
  { roleId: 4, fallbackReason: null },
)

// Transient network failure keeps stored preference intact
assert.deepEqual(
  resolveRoleForNewSession(storage, 101, '物理', [], false),
  { roleId: null, fallbackReason: 'network' },
)
assert.equal(getPreferredRole(storage, 101, '物理'), 4, 'network failure must not wipe stored preference')

// Disabled/unauthorized role clears stored preference
assert.deepEqual(
  resolveRoleForNewSession(storage, 101, '物理', [sampleRoles[1]], true),
  { roleId: null, fallbackReason: 'unavailable' },
)
assert.equal(getPreferredRole(storage, 101, '物理'), null, 'unavailable role clears invalid stored preference')

// 3. Logout clears in-memory fallback when localStorage is blocked
const blockedStorage = {
  getItem() { throw new Error('blocked') },
  setItem() { throw new Error('blocked') },
}
setPreferredRole(blockedStorage, 101, '物理', 5)
assert.equal(getPreferredRole(blockedStorage, 101, '物理'), 5)
clearPreferredRoleMemory()
assert.equal(getPreferredRole(blockedStorage, 101, '物理'), null, 'logout clears in-memory fallback')

// 4. Existing conversation resolution based on last completed assistant snapshot
assert.equal(
  resolveRoleForExistingConversation(
    [
      { role: 'user', content: '受力分析怎么画？' },
      {
        role: 'assistant',
        content: '先圈出研究对象。',
        delivery_status: 'completed',
        agent_role_snapshot: {
          role_id: 4,
          name: 'warm_partner_v2',
          display_name: '暖心鼓励搭档',
          emoji: '🌞',
          kind: 'general',
          disclosure: 'AI 答疑搭档 · 试行版',
          revision_id: 12,
          revision: 1,
          content_hash: 'abc',
          applied: true,
          rewritten: false,
        },
      },
    ],
    sampleRoles,
  ),
  4,
  'restores applied partner from last completed assistant reply',
)

assert.equal(
  resolveRoleForExistingConversation(
    [
      { role: 'user', content: '受力分析怎么画？' },
      {
        role: 'assistant',
        content: '先看受力对象。',
        delivery_status: 'completed',
        agent_role_snapshot: null,
      },
    ],
    sampleRoles,
  ),
  null,
  'keeps standard tutor on an existing standard conversation',
)

assert.equal(
  resolveRoleForExistingConversation(
    [
      { role: 'user', content: '受力分析怎么画？' },
      {
        role: 'assistant',
        content: '请先说你的判断依据。',
        delivery_status: 'completed',
        agent_role_snapshot: {
          role_id: null,
          name: null,
          display_name: '导师',
          revision_id: null,
          revision: null,
          content_hash: null,
          applied: false,
          rewritten: true,
        },
      },
    ],
    sampleRoles,
  ),
  null,
  'rewritten snapshot falls back to standard tutor',
)

clearPreferredRoleSubject(storage, 101, '物理')

// 5. API helpers: retry_without_role serialization + 409 role conflict + snapshot normalization
const dir = await mkdtemp(join(tmpdir(), 'studyagent-role-api-test-'))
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
  const {
    StreamResponseError,
    buildStreamChatFormData,
    buildStreamChatJsonPayload,
    isRoleSnapshotApplied,
    normalizeAgentRoleSnapshot,
    streamChat,
  } = await import(pathToFileURL(join(dir, 'api.mjs')).href)

  // retry_without_role omitted when false/undefined, present only when strictly true
  const fdFalse = buildStreamChatFormData({
    subject: '物理',
    message: '斜面受力',
    retry_of: 'req-1',
    role_id: 4,
    retry_without_role: false,
  })
  assert.equal(fdFalse.get('retry_without_role'), null, 'false must not serialize retry_without_role in FormData')
  assert.equal(fdFalse.get('role_id'), '4')

  const fdTrue = buildStreamChatFormData({
    subject: '物理',
    message: '斜面受力',
    retry_of: 'req-1',
    role_id: null,
    retry_without_role: true,
  })
  assert.equal(fdTrue.get('retry_without_role'), 'true')
  assert.equal(fdTrue.get('role_id'), null)

  const jsonFalse = buildStreamChatJsonPayload({
    subject: '物理',
    message: '斜面受力',
    retry_of: 'req-1',
    role_id: 4,
    retry_without_role: false,
  })
  assert.equal('retry_without_role' in jsonFalse, false, 'false must not serialize retry_without_role in JSON')
  assert.equal(jsonFalse.role_id, 4)

  const jsonTrue = buildStreamChatJsonPayload({
    subject: '物理',
    message: '斜面受力',
    retry_of: 'req-1',
    role_id: null,
    retry_without_role: true,
  })
  assert.equal(jsonTrue.retry_without_role, true)
  assert.equal(jsonTrue.role_id, null)

  // HTTP 409 role conflict parsing
  globalThis.fetch = async () => Response.json(
    {
      detail: {
        code: 'chat_retry_role_unavailable',
        message: '原答疑搭档已停用。',
        original_role_id: 4,
        original_role_display_name: '暖心鼓励搭档',
        role_retry_status: 'unavailable',
      },
    },
    { status: 409 },
  )
  await assert.rejects(
    streamChat({ subject: '物理', message: '斜面受力', retry_of: 'req-1', role_id: 4 }, () => {}),
    (error: unknown) =>
      error instanceof StreamResponseError
      && error.status === 409
      && error.code === 'chat_retry_role_unavailable'
      && error.originalRoleId === 4
      && error.originalRoleDisplayName === '暖心鼓励搭档'
      && error.roleRetryStatus === 'unavailable',
  )

  // Snapshot normalization: applied, rewritten, legacy, null
  const applied = normalizeAgentRoleSnapshot({
    role_id: 4,
    name: 'warm_partner_v2',
    display_name: '暖心鼓励搭档',
    emoji: '🌞',
    disclosure: 'AI 答疑搭档 · 试行版',
    revision_id: 12,
    revision: 1,
    content_hash: 'h1',
    applied: true,
    rewritten: false,
  })
  assert.equal(isRoleSnapshotApplied(applied), true)

  const rewritten = normalizeAgentRoleSnapshot({
    role_id: null,
    name: null,
    display_name: '导师',
    revision_id: null,
    revision: null,
    content_hash: null,
    applied: false,
    rewritten: true,
  })
  assert.equal(isRoleSnapshotApplied(rewritten), false)
  assert.equal(rewritten?.rewritten, true)

  const legacy = normalizeAgentRoleSnapshot({
    role_id: 2,
    name: 'feynman',
    display_name: '费曼老师',
    revision_id: 3,
    revision: 1,
    content_hash: 'legacy',
  })
  assert.equal(isRoleSnapshotApplied(legacy), true)
  assert.equal(normalizeAgentRoleSnapshot(null), null)
  console.log('preferredRole + role retry/snapshot API contract: passed')
} finally {
  await rm(dir, { recursive: true, force: true })
}
