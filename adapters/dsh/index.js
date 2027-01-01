/**
 * interject-dsh — DeepSeek Harness (dsh) Cordis plugin adapter for interject.
 *
 * Polls ~/.dsh/interrupt/inbox.jsonl for pending user interjections and
 * delivers them, while the agent is running, via `agent.steer()` — dsh's
 * native next-step steering. Delivery lands at the agent's next step
 * boundary (dsh drains the steering inbox between steps), so interjections
 * reach the model between steps without waiting for a tool-boundary deny.
 *
 * Idle agents are intentionally never steered: `agent.steer()` on an idle
 * driver *starts* a turn (verified against dsh-agent 0.3.0-rc.2 source),
 * which would make the model begin work with no user request. Entries for
 * idle agents stay pending until the user gives that agent something to do.
 */
import {
  DEFAULT_POLL_MS,
  dataDir,
  deliverPending,
  loadMessageFactory,
} from './core.mjs'

export const name = 'interject-dsh'
export const inject = ['agents']

export function apply(ctx, config = {}) {
  const pollMs = Number(config.pollMs) > 0 ? Number(config.pollMs) : DEFAULT_POLL_MS
  const dir = typeof config.dataDir === 'string' && config.dataDir.trim()
    ? config.dataDir.trim()
    : dataDir()
  const log = (...args) => {
    try {
      if (ctx.logger && typeof ctx.logger.info === 'function') ctx.logger.info(...args)
    } catch { /* logging is best-effort */ }
  }

  let factoryPromise = null
  log(`interject-dsh: watching ${dir} (poll ${pollMs}ms; steering running agents via agent.steer())`)

  async function tick() {
    let agents
    try {
      agents = ctx.agents.list()
    } catch (e) {
      log('interject-dsh: agents service unavailable:', String(e).slice(0, 200))
      return
    }
    if (!factoryPromise) factoryPromise = loadMessageFactory()
    const messageFactory = await factoryPromise.catch(() => null)
    await deliverPending(dir, agents, {
      messageFactory,
      log,
    }).catch(e => log('interject-dsh: delivery failed:', String(e).slice(0, 200)))
  }

  ctx.effect(() => {
    const timer = setInterval(() => { tick() }, pollMs)
    return () => clearInterval(timer)
  }, 'interject-dsh.poller')
}
