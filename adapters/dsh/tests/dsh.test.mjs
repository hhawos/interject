/**
 * Node tests for the dsh adapter (node --test). All state lives in a fresh
 * temp dir per test; nothing touches the real ~/.dsh.
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import {
  buildSteerText,
  buildUserMessage,
  claimAndConsume,
  dataDir,
  deliverPending,
  INSTR_STEER,
  loadCursor,
  loadInbox,
  nowIso,
  pendingFor,
  saveCursor,
  withLock,
} from '../core.mjs'

function tmp() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'interject-dsh-'))
}

function writeInbox(dir, entries) {
  fs.writeFileSync(
    path.join(dir, 'inbox.jsonl'),
    entries.map(e => JSON.stringify(e)).join('\n') + '\n',
    'utf8',
  )
}

const BASE = 1798776000 // epoch seconds

function entry(i, over = {}) {
  return {
    id: `id${String(i).padStart(2, '0')}`,
    ts: BASE + i,
    text: `插话 ${i}`,
    source: 'cli',
    sid: '',
    ...over,
  }
}

// ---------------------------------------------------------------- data dir

test('dataDir: INTERJECT_DSH_HOME wins over INTERJECT_HOME, then ~/.dsh/interrupt', () => {
  assert.equal(
    dataDir({ INTERJECT_DSH_HOME: '/d', INTERJECT_HOME: '/g' }, '/home/u'),
    '/d',
  )
  assert.equal(dataDir({ INTERJECT_HOME: '/g' }, '/home/u'), '/g')
  assert.equal(dataDir({}, '/home/u'), path.join('/home/u', '.dsh', 'interrupt'))
  assert.equal(dataDir({ INTERJECT_DSH_HOME: '  ' }, '/home/u'), path.join('/home/u', '.dsh', 'interrupt'))
})

// ---------------------------------------------------------------- inbox

test('loadInbox: skips bad lines, dedupes ids, sorts by (ts, id)', () => {
  const dir = tmp()
  fs.writeFileSync(path.join(dir, 'inbox.jsonl'), [
    JSON.stringify(entry(2)),
    'not json',
    JSON.stringify(entry(0)),
    JSON.stringify(entry(1)),
    JSON.stringify({ id: 'id01', ts: BASE + 9, text: 'dup', source: 'x', sid: 'z' }), // dup id
    JSON.stringify({ ts: BASE + 9, text: 'no id' }), // missing id
    JSON.stringify({ id: 'empty', ts: BASE + 9, text: '  ' }), // blank text
  ].join('\n'), 'utf8')
  const inbox = loadInbox(dir)
  assert.deepEqual(inbox.map(m => m.id), ['id00', 'id01', 'id02'])
  assert.equal(inbox[1].text, '插话 1')
})

test('loadInbox: missing file -> empty', () => {
  assert.deepEqual(loadInbox(tmp()), [])
})

// ---------------------------------------------------------------- cursor

test('loadCursor: corrupt file falls back to default state', () => {
  const dir = tmp()
  fs.writeFileSync(path.join(dir, 'cursor.json'), '{oops', 'utf8')
  const st = loadCursor(dir)
  assert.deepEqual(st, { version: 1, voided: [], deleted: [], sessions: {} })
})

test('saveCursor round-trips through the shared cross-language format', () => {
  const dir = tmp()
  const st = loadCursor(dir)
  st.voided.push('v1')
  st.sessions['sess-A'] = { consumed: ['c1', 'c2'], updated: 123 }
  saveCursor(dir, st)
  const raw = JSON.parse(fs.readFileSync(path.join(dir, 'cursor.json'), 'utf8'))
  assert.deepEqual(raw, {
    version: 1,
    voided: ['v1'],
    deleted: [],
    sessions: { 'sess-A': { consumed: ['c1', 'c2'], updated: 123 } },
  })
})

// ---------------------------------------------------------------- pending

test('pendingFor: voided/deleted/consumed/other-session rules', () => {
  const inbox = [entry(0), entry(1), entry(2), entry(3), entry(4, { sid: 'B' })]
  const st = {
    version: 1,
    voided: ['id01'],
    deleted: ['id02'],
    sessions: { A: { consumed: ['id03'], updated: 1 } },
  }
  const pend = pendingFor(inbox, st, 'A')
  assert.deepEqual(pend.map(m => m.id), ['id00']) // id04 owned by B, id01/02/03 excluded
})

test('pendingFor: consumed row with empty sid still owned by consuming session', () => {
  const inbox = [entry(0)]
  const st = { version: 1, voided: [], deleted: [], sessions: { A: { consumed: ['id00'], updated: 5 } } }
  assert.deepEqual(pendingFor(inbox, st, 'B').map(m => m.id), [])
  assert.deepEqual(pendingFor(inbox, st, 'A').map(m => m.id), [])
})

// ---------------------------------------------------------------- claim + consume

test('claimAndConsume: claims unassigned rows, marks consumed, second pass empty', () => {
  const dir = tmp()
  writeInbox(dir, [entry(0), entry(1, { sid: 'A' })])
  const claimed = claimAndConsume(dir, 'A', ['id00', 'id01'])
  assert.deepEqual(claimed, ['id00'])
  const inbox = loadInbox(dir)
  assert.equal(inbox.find(m => m.id === 'id00').sid, 'A')
  assert.equal(inbox.find(m => m.id === 'id01').sid, 'A')
  const st = loadCursor(dir)
  assert.deepEqual(st.sessions.A.consumed, ['id00', 'id01'])
  // everything consumed by A now
  assert.deepEqual(pendingFor(loadInbox(dir), st, 'A'), [])
})

test('claimAndConsume: consumed ids stay invisible to other sessions', () => {
  const dir = tmp()
  writeInbox(dir, [entry(0)])
  claimAndConsume(dir, 'A', ['id00'])
  const st = loadCursor(dir)
  assert.deepEqual(pendingFor(loadInbox(dir), st, 'B').map(m => m.id), [])
})

test('claimAndConsume: does not steal rows already owned by another session', () => {
  const dir = tmp()
  writeInbox(dir, [entry(0, { sid: 'B' })])
  const claimed = claimAndConsume(dir, 'A', ['id00'])
  assert.deepEqual(claimed, [])
  assert.equal(loadInbox(dir)[0].sid, 'B')
  assert.equal(loadCursor(dir).sessions.A, undefined)
})

// ---------------------------------------------------------------- lock

test('withLock: mutual exclusion between sequential holders', () => {
  const dir = tmp()
  const order = []
  withLock(dir, () => { order.push('a') })
  withLock(dir, () => { order.push('b') })
  assert.deepEqual(order, ['a', 'b'])
  assert.ok(!fs.existsSync(path.join(dir, 'state.lock')))
})

// ---------------------------------------------------------------- steer text

test('buildSteerText: <user-interjection> tags + instruction, time ascending', () => {
  const text = buildSteerText([
    { id: 'a', ts: BASE, text: '别改测试文件', source: 'hotkey', sid: '' },
    { id: 'b', ts: BASE + 1, text: '改走方案A', source: 'cli', sid: '' },
  ])
  assert.ok(text.includes('<user-interjection ts="' + nowIso(BASE) + '" source="hotkey">'))
  assert.ok(text.includes('别改测试文件'))
  assert.ok(text.includes('改走方案A'))
  assert.ok(text.indexOf('别改测试文件') < text.indexOf('改走方案A'))
  assert.ok(text.endsWith(INSTR_STEER))
})

test('nowIso: local ISO with offset, seconds precision', () => {
  assert.match(nowIso(BASE), /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$/)
})

// ---------------------------------------------------------------- message

test('buildUserMessage fallback shape when dsh-llm is unavailable', () => {
  const msg = buildUserMessage('hello', null)
  assert.deepEqual(msg, {
    role: 'user',
    content: [{ type: 'text', text: 'hello' }],
    source: { kind: 'user' },
  })
  const viaFactory = buildUserMessage('hello', input => ({ made: true, ...input }))
  assert.equal(viaFactory.made, true)
})

// ---------------------------------------------------------------- delivery

function mockAgent(id, status, recorded = []) {
  return {
    id,
    status,
    steer(message) { recorded.push({ id, message }) },
  }
}

test('deliverPending: steers pending entries into the running agent, consumes them', async () => {
  const dir = tmp()
  writeInbox(dir, [entry(0), entry(1)])
  const recorded = []
  const agents = [mockAgent('sess-1', 'running', recorded), mockAgent('sess-2', 'idle', recorded)]
  const out = await deliverPending(dir, agents, { now: BASE + 10 })
  assert.equal(recorded.length, 1)
  assert.equal(recorded[0].id, 'sess-1')
  assert.equal(recorded[0].message.role, 'user')
  assert.ok(recorded[0].message.content[0].text.includes('插话 0'))
  assert.deepEqual(out, [{ sid: 'sess-1', ids: ['id00', 'id01'], text: out[0].text }])
  // cursor moved, inbox rows claimed
  const st = loadCursor(dir)
  assert.deepEqual(st.sessions['sess-1'].consumed, ['id00', 'id01'])
  assert.deepEqual(loadInbox(dir).map(m => m.sid), ['sess-1', 'sess-1'])
  // events.log audit
  const events = fs.readFileSync(path.join(dir, 'events.log'), 'utf8').trim().split('\n').map(JSON.parse)
  assert.equal(events[0].event, 'steer.sent')
  assert.equal(events[0].sid, 'sess-1')
})

test('deliverPending: second pass is a no-op (cursor prevents re-steer)', async () => {
  const dir = tmp()
  writeInbox(dir, [entry(0)])
  const recorded = []
  const agent = mockAgent('sess-1', 'running', recorded)
  await deliverPending(dir, [agent], {})
  await deliverPending(dir, [agent], {})
  assert.equal(recorded.length, 1)
})

test('deliverPending: never steers an idle agent (steer would start a turn)', async () => {
  const dir = tmp()
  writeInbox(dir, [entry(0)])
  const recorded = []
  const out = await deliverPending(dir, [mockAgent('sess-1', 'idle', recorded)], {})
  assert.equal(recorded.length, 0)
  assert.deepEqual(out, [])
  // entry stays pending for when the agent runs again
  assert.deepEqual(pendingFor(loadInbox(dir), loadCursor(dir), 'sess-1').map(m => m.id), ['id00'])
})

test('deliverPending: steer() throwing records steer.error and keeps cursor consumed', async () => {
  const dir = tmp()
  writeInbox(dir, [entry(0)])
  const agent = {
    id: 'sess-1',
    status: 'running',
    steer() { throw new Error('driver gone') },
  }
  const out = await deliverPending(dir, [agent], {})
  assert.deepEqual(out, [])
  const events = fs.readFileSync(path.join(dir, 'events.log'), 'utf8').trim().split('\n').map(JSON.parse)
  assert.equal(events[0].event, 'steer.error')
  // consume-then-deliver: the id is consumed, never re-delivered
  assert.deepEqual(pendingFor(loadInbox(dir), loadCursor(dir), 'sess-1'), [])
})

test('deliverPending: agent without id falls back to per-process sid', async () => {
  const dir = tmp()
  writeInbox(dir, [entry(0)])
  const recorded = []
  await deliverPending(dir, [{ status: 'running', steer: m => recorded.push(m) }], {})
  assert.equal(recorded.length, 1)
  const st = loadCursor(dir)
  assert.ok(st.sessions[`dsh-proc-${process.pid}`], 'fallback session key exists')
})
