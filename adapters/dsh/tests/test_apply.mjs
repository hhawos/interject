/**
 * apply() wiring test with a mock cordis context: plugin registers the poller
 * effect, ticks deliver pending interjections to running agents, and the
 * disposer stops the timer. Runs without the dsh framework (index.js only
 * touches ctx.agents / ctx.effect / ctx.logger).
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { loadCursor, loadInbox } from '../core.mjs'
import { apply } from '../index.js'

function tmp() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'interject-dsh-apply-'))
}

function mockCtx(agents) {
  const effects = []
  const logs = []
  return {
    effects,
    logs,
    agents: { list: () => agents },
    logger: { info: (...a) => logs.push(a.join(' ')) },
    effect(fn, name) { effects.push({ fn, name }) },
  }
}

test('apply: registers poller, delivers on tick, logs startup, disposer stops polling', async () => {
  const dir = tmp()
  fs.writeFileSync(path.join(dir, 'inbox.jsonl'),
    JSON.stringify({ id: 'ab12cd34ef56', ts: 1798776000, text: '别改方案B', source: 'cli', sid: '' }) + '\n', 'utf8')
  const steered = []
  const agent = {
    id: 'sess-live',
    status: 'running',
    steer(m) { steered.push(m) },
  }
  const ctx = mockCtx([agent])

  apply(ctx, { dataDir: dir, pollMs: 50 })
  assert.equal(ctx.effects.length, 1)
  assert.equal(ctx.effects[0].name, 'interject-dsh.poller')
  assert.ok(ctx.logs.some(l => l.includes('watching')))

  const disposer = ctx.effects[0].fn()
  assert.equal(typeof disposer, 'function')
  try {
    await new Promise(r => setTimeout(r, 200)) // a few poll ticks
    assert.equal(steered.length, 1, 'steered exactly once')
    assert.ok(steered[0].content[0].text.includes('别改方案B'))
    assert.deepEqual(loadCursor(dir).sessions['sess-live'].consumed, ['ab12cd34ef56'])
    assert.equal(loadInbox(dir)[0].sid, 'sess-live')
    // second interjection while running gets delivered too
    fs.appendFileSync(path.join(dir, 'inbox.jsonl'),
      JSON.stringify({ id: 'ff00ff00ff00', ts: 1798776001, text: '改走方案A', source: 'cli', sid: '' }) + '\n', 'utf8')
    await new Promise(r => setTimeout(r, 200))
    assert.equal(steered.length, 2)
    assert.ok(steered[1].content[0].text.includes('改走方案A'))
  } finally {
    disposer() // stop the poller
  }
  const before = steered.length
  await new Promise(r => setTimeout(r, 120))
  assert.equal(steered.length, before, 'no delivery after dispose')
})
