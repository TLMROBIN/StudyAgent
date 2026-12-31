import type { AgentRolePublic, AgentRoleSnapshot, ChatMessageRead } from './api.ts'

export interface RolePreferenceStorage {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
}

const memoryPreferredRoles = new Map<string, Record<string, number | null>>()

export function preferredRoleStorageKey(userId: string | number): string {
  return `studyagent:preferred-role:v1:${userId}`
}

function validRoleId(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 ? value : null
}

function isSnapshotApplied(snapshot: AgentRoleSnapshot | null | undefined): boolean {
  if (!snapshot || snapshot.rewritten === true) return false
  if (typeof snapshot.applied === 'boolean') return snapshot.applied
  return validRoleId(snapshot.role_id) !== null && Boolean(snapshot.display_name)
}

function parseRoleMap(raw: string | null): Record<string, number | null> {
  if (!raw) return {}
  try {
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    const cleaned: Record<string, number | null> = {}
    for (const [subject, value] of Object.entries(parsed as Record<string, unknown>)) {
      const normalizedSubject = subject.trim()
      if (!normalizedSubject) continue
      if (value === null) {
        cleaned[normalizedSubject] = null
      } else {
        const id = validRoleId(value)
        if (id !== null) cleaned[normalizedSubject] = id
      }
    }
    return cleaned
  } catch {
    return {}
  }
}

function readUserRoleMap(storage: RolePreferenceStorage | null, userId: string | number): Record<string, number | null> {
  const storageKey = preferredRoleStorageKey(userId)
  if (storage) {
    try {
      const map = parseRoleMap(storage.getItem(storageKey))
      memoryPreferredRoles.set(storageKey, map)
      return { ...map }
    } catch {
      // Fall back to in-memory copy when WebView restricts localStorage.
    }
  }
  return { ...(memoryPreferredRoles.get(storageKey) || {}) }
}

function writeUserRoleMap(
  storage: RolePreferenceStorage | null,
  userId: string | number,
  map: Record<string, number | null>,
): void {
  const storageKey = preferredRoleStorageKey(userId)
  memoryPreferredRoles.set(storageKey, { ...map })
  if (!storage) return
  try {
    storage.setItem(storageKey, JSON.stringify(map))
  } catch {
    // Restricted WebView keeps the preference in memory for this session.
  }
}

export function clearPreferredRoleMemory(): void {
  memoryPreferredRoles.clear()
}

export function getPreferredRole(
  storage: RolePreferenceStorage | null,
  userId: string | number | null | undefined,
  subject: string,
): number | null {
  if (userId === null || userId === undefined || userId === '') return null
  const normalizedSubject = subject.trim()
  if (!normalizedSubject) return null
  const map = readUserRoleMap(storage, userId)
  return validRoleId(map[normalizedSubject])
}

export function setPreferredRole(
  storage: RolePreferenceStorage | null,
  userId: string | number | null | undefined,
  subject: string,
  roleId: number | null,
): void {
  if (userId === null || userId === undefined || userId === '') return
  const normalizedSubject = subject.trim()
  if (!normalizedSubject) return
  const map = readUserRoleMap(storage, userId)
  map[normalizedSubject] = roleId === null ? null : validRoleId(roleId)
  writeUserRoleMap(storage, userId, map)
}

export function clearPreferredRoleSubject(
  storage: RolePreferenceStorage | null,
  userId: string | number | null | undefined,
  subject: string,
): void {
  if (userId === null || userId === undefined || userId === '') return
  const normalizedSubject = subject.trim()
  if (!normalizedSubject) return
  const map = readUserRoleMap(storage, userId)
  if (!(normalizedSubject in map)) return
  delete map[normalizedSubject]
  writeUserRoleMap(storage, userId, map)
}

export function resolveRoleForNewSession(
  storage: RolePreferenceStorage | null,
  userId: string | number | null | undefined,
  subject: string,
  enabledRoles: AgentRolePublic[],
  fetchSucceeded: boolean,
): { roleId: number | null; fallbackReason: 'network' | 'unavailable' | null } {
  const saved = getPreferredRole(storage, userId, subject)
  if (saved === null) {
    return { roleId: null, fallbackReason: null }
  }
  if (!fetchSucceeded) {
    // Keep stored preference intact during transient network failures.
    return { roleId: null, fallbackReason: 'network' }
  }
  if (enabledRoles.some((role) => role.id === saved)) {
    return { roleId: saved, fallbackReason: null }
  }
  clearPreferredRoleSubject(storage, userId, subject)
  return { roleId: null, fallbackReason: 'unavailable' }
}

export function resolveRoleForExistingConversation(
  messages: ChatMessageRead[],
  enabledRoles: AgentRolePublic[],
): number | null {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const item = messages[i]
    if (item.role !== 'assistant') continue
    if (item.delivery_status === 'failed' || item.delivery_status === 'cancelled' || item.error) continue
    const snapshot = item.agent_role_snapshot
    if (!isSnapshotApplied(snapshot)) {
      return null
    }
    const roleId = validRoleId(snapshot?.role_id)
    if (roleId !== null && enabledRoles.some((role) => role.id === roleId)) {
      return roleId
    }
    return null
  }
  return null
}
