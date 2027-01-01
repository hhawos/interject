/**
 * interject-dsh shared logic: data dir, inbox/cursor IO, pending computation,
 * claim+consume, steer-text assembly and delivery. Node builtin modules only.
 *
 * Data dir resolution (documented in README.md):
 *   INTERJECT_DSH_HOME > INTERJECT_HOME > ~/.dsh/interrupt
 *
 * cursor.json is the same cross-language format the Python core writes
 * (interject_core/core.py): {"version":1,"voided":[],"deleted":[],
 * "sessions":{"<sid>":{"consumed":[...],"updated":<epoch>}}}.
 */
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

export const INBOX = 'inbox.jsonl'
export const STATE = 'cursor.json'
export const EVENTS = 'events.log'
export const MAX_INBOX = 1000
export const MAX_KEEP_IDS = 800
export const MAX_SESSIONS = 60
export const DEFAULT_POLL_MS = 500

export const INSTR_STEER = (
  '立刻停下当前这一步之后的动作：不要继续原计划。' +
  '把上面的插话当作用户的最新指示，基于它重新规划后再继续，' +
  '并先用一句话向用户确认你理解到的调整。'
)

const WHERE_STEER = '用户在你的两个步骤之间插话（最高优先级，立即照做）'

// ------------------------------------------------------------------ data dir

export function dataDir(env = process.env, home = os.homedir()) {
  const dsh = String(env.INTERJECT_DSH_HOME || '').trim()
  if (dsh) return dsh
  const global = String(env.INTERJECT_HOME || '').trim()
  if (global) return global
  return path.join(home, '.dsh', 'interrupt')
}

// ------------------------------------------------------------------ atomic IO

export function atomicWrite(dir, name, text) {
  fs.mkdirSync(dir, { recursive: true })
  const target = path.join(dir, name)
  const tmp = path.join(dir, `${name}.${process.pid}.${Date.now()}.tmp`)
  const fd = fs.openSync(tmp, 'w')
  try {
    fs.writeSync(fd, text)
    fs.fsyncSync(fd)
  } finally {
    fs.closeSync(fd)
  }
  fs.renameSync(tmp, target)
}

export function appendLine(dir, name, line) {
  fs.mkdirSync(dir, { recursive: true })
  fs.appendFileSync(path.join(dir, name), line + '\n', 'utf8')
}

export function appendEvent(dir, obj) {
  try {
    appendLine(dir, EVENTS, JSON.stringify(obj))
  } catch {
    /* audit log is best-effort, like the Python core */
  }
}

// ------------------------------------------------------------------ inbox

/** Parse inbox.jsonl with the same tolerance as interject_core.core.load_inbox. */
export function loadInbox(dir, inboxPath = path.join(dir, INBOX)) {
  let raw = ''
  try {
    raw = fs.readFileSync(inboxPath, 'utf8')
  } catch {
    return []
  }
  const out = []
  const seen = new Set()
  for (const line of raw.split(/\r?\n/)) {
    const s = line.trim()
    if (!s) continue
    let obj
    try {
      obj = JSON.parse(s)
    } catch {
      continue
    }
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) continue
    const id = obj.id
    const text = obj.text
    if (typeof id !== 'string' || typeof text !== 'string' || !text.trim()) continue
    if (seen.has(id)) continue
    seen.add(id)
    const sidRaw = obj.sid
    const sid = typeof sidRaw === 'string' && sidRaw.trim() ? sidRaw.trim() : ''
    const sourceRaw = obj.source
    out.push({
      id,
      ts: typeof obj.ts === 'number' ? obj.ts : Number(obj.ts) || 0,
      text,
      source: typeof sourceRaw === 'string' ? sourceRaw : 'unknown',
      sid,
    })
  }
  out.sort((a, b) => a.ts - b.ts || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))
  return out
}

// ------------------------------------------------------------------ cursor

export function defaultState() {
  return { version: 1, voided: [], deleted: [], sessions: {} }
}

export function loadCursor(dir, statePath = path.join(dir, STATE)) {
  let obj
  try {
    obj = JSON.parse(fs.readFileSync(statePath, 'utf8'))
  } catch {
    return defaultState()
  }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return defaultState()
  const st = defaultState()
  for (const key of ['voided', 'deleted']) {
    if (Array.isArray(obj[key])) st[key] = obj[key].filter(x => typeof x === 'string')
  }
  if (obj.sessions && typeof obj.sessions === 'object' && !Array.isArray(obj.sessions)) {
    for (const [sid, rec] of Object.entries(obj.sessions)) {
      if (typeof sid !== 'string' || !rec || typeof rec !== 'object' || Array.isArray(rec)) continue
      st.sessions[sid] = {
        consumed: Array.isArray(rec.consumed) ? rec.consumed.filter(x => typeof x === 'string') : [],
        updated: typeof rec.updated === 'number' ? rec.updated : Number(rec.updated) || 0,
      }
    }
  }
  return st
}

export function saveCursor(dir, st, statePath = path.join(dir, STATE)) {
  st.voided = st.voided.slice(-MAX_KEEP_IDS)
  st.deleted = st.deleted.slice(-MAX_KEEP_IDS)
  for (const rec of Object.values(st.sessions)) {
    rec.consumed = rec.consumed.slice(-MAX_KEEP_IDS)
  }
  const entries = Object.entries(st.sessions)
  if (entries.length > MAX_SESSIONS) {
    entries.sort((a, b) => (a[1].updated || 0) - (b[1].updated || 0))
    st.sessions = Object.fromEntries(entries.slice(-MAX_SESSIONS))
  }
  atomicWrite(dir, path.basename(statePath), JSON.stringify(st))
}

export function consumedSet(st, sid) {
  const rec = st.sessions[sid]
  return new Set(rec && Array.isArray(rec.consumed) ? rec.consumed : [])
}

export function voidedSet(st) {
  return new Set([...st.voided, ...st.deleted])
}

/** Same ownership rule as interject_core.core.owner_session. */
export function ownerSession(entry, st) {
  if (typeof entry.sid === 'string' && entry.sid.trim()) return entry.sid.trim()
  const entries = Object.entries(st.sessions)
    .sort((a, b) => (b[1].updated || 0) - (a[1].updated || 0))
  for (const [sid, rec] of entries) {
    if (rec.consumed.includes(entry.id)) return sid
  }
  return null
}

/** Entries pending for `sid`: unassigned-or-owned, not voided/deleted, not consumed by sid. */
export function pendingFor(inbox, st, sid) {
  const voided = voidedSet(st)
  const consumed = consumedSet(st, sid)
  return inbox.filter(m => {
    if (voided.has(m.id) || consumed.has(m.id)) return false
    const owner = ownerSession(m, st)
    return owner === null || owner === sid
  })
}

// ------------------------------------------------------------------ lock

/**
 * Tiny cross-process lock mirroring interject_core.core.FileLock: exclusive
 * create, stale after `staleMs`, proceed lock-less after `timeoutMs` rather
 * than block delivery.
 */
export function withLock(dir, fn, { timeoutMs = 500, staleMs = 5000 } = {}) {
  const lockPath = path.join(dir, 'state.lock')
  fs.mkdirSync(dir, { recursive: true })
  const deadline = Date.now() + timeoutMs
  let held = false
  for (;;) {
    try {
      const fd = fs.openSync(lockPath, 'wx')
      fs.writeSync(fd, String(process.pid))
      fs.closeSync(fd)
      held = true
      break
    } catch (e) {
      if (e.code !== 'EEXIST') break // unexpected fs error: proceed lock-less
      try {
        if (Date.now() - fs.statSync(lockPath).mtimeMs > staleMs) {
          fs.unlinkSync(lockPath)
          continue
        }
      } catch { /* re-checked below */ }
      if (Date.now() >= deadline) break
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 10) // ~time.sleep(0.01)
    }
  }
  try {
    return fn()
  } finally {
    if (held) {
      try { fs.unlinkSync(lockPath) } catch { /* stale lock cleaned up later */ }
    }
  }
}

// ------------------------------------------------------------------ claim + consume

/**
 * Bind unassigned inbox rows to `sid` and record them as consumed by `sid`.
 * Returns the ids actually claimed. Crash between consume and steer loses one
 * interjection by design (consume-then-deliver, never duplicate).
 */
export function claimAndConsume(dir, sid, ids, now = Date.now() / 1000) {
  if (!sid || !ids.length) return []
  return withLock(dir, () => {
    const inbox = loadInbox(dir)
    const byId = new Map(inbox.map(m => [m.id, m]))
    // Only rows that are actually deliverable to `sid` (unassigned or owned by
    // sid); rows owned by another session are never consumed here.
    const claimable = ids.filter(id => {
      const m = byId.get(id)
      return m !== undefined && (!m.sid || m.sid === sid)
    })
    if (!claimable.length) return []
    const want = new Set(claimable)
    const claimed = []
    const lines = []
    for (const m of inbox) {
      if (want.has(m.id) && !m.sid) claimed.push(m.id)
      lines.push(JSON.stringify({
        id: m.id,
        ts: m.ts,
        text: m.text,
        source: m.source,
        sid: want.has(m.id) && !m.sid ? sid : m.sid,
      }))
    }
    if (claimed.length) atomicWrite(dir, INBOX, lines.join('\n') + '\n')

    const st = loadCursor(dir)
    const rec = st.sessions[sid] || (st.sessions[sid] = { consumed: [], updated: 0 })
    const have = new Set(rec.consumed)
    for (const id of claimable) {
      if (!have.has(id)) {
        rec.consumed.push(id)
        have.add(id)
      }
    }
    rec.updated = now
    saveCursor(dir, st)
    return claimed
  })
}

// ------------------------------------------------------------------ steer text

/** Local-time ISO like python's datetime.isoformat(timespec="seconds"). */
export function nowIso(tsSeconds) {
  const d = tsSeconds === undefined ? new Date() : new Date(tsSeconds * 1000)
  const p = n => String(n).padStart(2, '0')
  const off = -d.getTimezoneOffset()
  const sign = off >= 0 ? '+' : '-'
  const abs = Math.abs(off)
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}` +
    `T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}` +
    `${sign}${p(Math.floor(abs / 60))}:${p(abs % 60)}`
}

export function buildSteerText(entries, tsFn = nowIso) {
  const body = entries.map(e =>
    `<user-interjection ts="${tsFn(e.ts)}" source="${e.source}">${WHERE_STEER}：${e.text}</user-interjection>`
  ).join('\n')
  return body + '\n' + INSTR_STEER
}

// ------------------------------------------------------------------ message factory

/**
 * Build the UserMessage handed to agent.steer(). Prefers the framework's
 * createUserMessage (adds a durable id); falls back to a structurally equal
 * plain object when @deepseek-ai/dsh-llm is not resolvable (documented in
 * README: fallback shape needs real-host verification).
 */
export async function loadMessageFactory() {
  try {
    const mod = await import('@deepseek-ai/dsh-llm')
    if (mod && typeof mod.createUserMessage === 'function') return mod.createUserMessage
  } catch { /* not resolvable outside the dsh framework closure */ }
  return null
}

export function buildUserMessage(text, factory) {
  if (factory) return factory({ content: [{ type: 'text', text }], source: { kind: 'user' } })
  return { role: 'user', content: [{ type: 'text', text }], source: { kind: 'user' } }
}

// ------------------------------------------------------------------ delivery

function agentIdOf(agent, pid = process.pid) {
  if (agent && typeof agent.id === 'string' && agent.id.trim()) return agent.id.trim()
  if (agent && agent.session && typeof agent.session.id === 'string' && agent.session.id.trim()) {
    return agent.session.id.trim()
  }
  return `dsh-proc-${pid}` // documented limitation: per-process fallback sid
}

/**
 * One poll pass: for every running agent, claim+consume its pending
 * interjections and steer them in. Idle agents are never steered (steering an
 * idle dsh agent would *start* a turn). Returns delivery records for tests.
 */
export async function deliverPending(dir, agents, {
  messageFactory = null,
  now = Date.now() / 1000,
  log = () => {},
} = {}) {
  const delivered = []
  for (const agent of agents || []) {
    if (!agent || agent.status !== 'running') continue
    const sid = agentIdOf(agent)
    const inbox = loadInbox(dir)
    const st = loadCursor(dir)
    const pend = pendingFor(inbox, st, sid)
    if (!pend.length) continue
    const ids = pend.map(m => m.id)
    claimAndConsume(dir, sid, ids, now)
    const text = buildSteerText(pend)
    const message = buildUserMessage(text, messageFactory)
    try {
      agent.steer(message)
      log('interject-dsh: steered', ids.length, 'interjection(s) into', sid)
      appendEvent(dir, { event: 'steer.sent', sid, count: ids.length, ids })
      delivered.push({ sid, ids, text })
    } catch (e) {
      appendEvent(dir, { event: 'steer.error', sid, ids, error: String(e).slice(0, 300) })
    }
  }
  return delivered
}
