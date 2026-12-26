import { exchange, isMasked } from './integration'
import { newId } from './navigation'
import { generation, requireGeneration } from './authSession'

type Sample = { id: string; rtt: number; mono: number; wall: number }
type Evidence = { hint: string; body: Record<string, number | string | null> }

function openQueue(uid: number) {
  return new Promise<IDBDatabase>((resolve, reject) => {
    const open = indexedDB.open('studyagent-hints-v1-' + uid, 1)
    open.onupgradeneeded = () => open.result.createObjectStore('events', { keyPath: 'body.event_id' })
    open.onerror = () => reject(open.error)
    open.onsuccess = () => resolve(open.result)
  })
}

async function transaction(uid: number, action: (store: IDBObjectStore) => IDBRequest) {
  const db = await openQueue(uid)
  try {
    return await new Promise<any>((resolve, reject) => {
      const tx = db.transaction('events', 'readwrite')
      const request = action(tx.objectStore('events'))
      tx.oncomplete = () => resolve(request.result)
      tx.onabort = () => reject(tx.error)
    })
  } finally {
    db.close()
  }
}

export function observeHints(uid: number, area: HTMLElement) {
  const gen = generation()
  let sample: Sample | null = null
  let active = true
  let flushing = false
  let serial = 0
  let seen = new Set<string>()
  const pending = new Set<HTMLElement>()
  const visible = () =>
    active && !isMasked() && document.visibilityState === 'visible' && generation() === gen
  async function flush() {
    if (!active || flushing || !navigator.onLine || generation() !== gen) return
    flushing = true
    try {
      const rows: Evidence[] = await transaction(uid, (store) => store.getAll())
      for (const row of rows) {
        requireGeneration(gen)
        const { data } = await exchange('/chat/hints/' + row.hint + '/shown', row.body)
        if (data.event_id === row.body.event_id && data.revision > 0) {
          await transaction(uid, (store) => store.delete(data.event_id))
        }
      }
    } catch {
      /* Retry the same immutable evidence on reconnect. */
    } finally {
      flushing = false
    }
  }
  async function sync() {
    if (!visible()) return
    const seq = ++serial
    const start = performance.now()
    try {
      const { data } = await exchange('/chat/hints/clock')
      const end = performance.now()
      if (visible() && seq === serial)
        sample = { id: data.sample_id, rtt: Math.ceil(end - start), mono: end, wall: Date.now() }
    } catch {
      if (seq === serial) sample = null
    }
    void flush()
  }
  function inspect(el: HTMLElement) {
    requestAnimationFrame(async () => {
      const hint = el.dataset.hintId
      if (!visible() || !hint || !area.contains(el) || seen.has(hint) || !el.textContent?.trim()) return
      const box = el.getBoundingClientRect()
      const port = area.getBoundingClientRect()
      if (
        box.width <= 0 ||
        box.height <= 0 ||
        box.top + Math.min(box.height, 24) <= Math.max(port.top, 0) ||
        box.top >= Math.min(port.bottom, innerHeight) ||
        box.left >= innerWidth ||
        box.right <= 0
      )
        return
      const point = document.elementFromPoint(
        Math.max(0, box.left + box.width / 2),
        Math.max(port.top, box.top, 0) + 1,
      )
      if (!point || !el.contains(point)) return
      const wall = Date.now()
      const body = {
        event_id: newId(),
        sample_id: sample?.id || null,
        rtt_ms: sample?.rtt || 0,
        elapsed_ms: sample ? Math.round(performance.now() - sample.mono) : 0,
        wall_delta_ms: sample ? wall - sample.wall : 0,
        displayed_wall_ms: wall,
      }
      seen.add(hint)
      try {
        await transaction(uid, (store) => store.put({ hint, body }))
        void flush()
      } catch {
        seen.delete(hint)
      }
    })
  }
  const observer = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        const el = entry.target as HTMLElement
        if (entry.isIntersecting) {
          pending.add(el)
          inspect(el)
        } else pending.delete(el)
      }
    },
    { root: area },
  )
  const scan = () => {
    for (const el of pending)
      if (!el.isConnected) {
        observer.unobserve(el)
        pending.delete(el)
      }
    area.querySelectorAll<HTMLElement>('[data-hint-id]').forEach((el) => observer.observe(el))
  }
  const recheck = () => pending.forEach(inspect)
  const mutations = new MutationObserver(scan)
  mutations.observe(area, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ['data-hint-id'],
  })
  const hidden = () => {
    if (document.visibilityState !== 'visible') {
      sample = null
      serial++
      seen = new Set()
    }
  }
  const resumed = () => {
    void sync().then(recheck)
  }
  window.addEventListener('studyagent:visible', resumed)
  window.addEventListener('online', resumed)
  document.addEventListener('visibilitychange', hidden)
  area.addEventListener('scroll', recheck, { passive: true })
  const clockTimer = setInterval(sync, 300000)
  const retryTimer = setInterval(flush, 15000)
  scan()
  void sync().then(recheck)
  return () => {
    active = false
    observer.disconnect()
    mutations.disconnect()
    clearInterval(clockTimer)
    clearInterval(retryTimer)
    window.removeEventListener('online', resumed)
    window.removeEventListener('studyagent:visible', resumed)
    document.removeEventListener('visibilitychange', hidden)
    area.removeEventListener('scroll', recheck)
  }
}
