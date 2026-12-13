import assert from 'node:assert/strict'
import test from 'node:test'

import { coalesce, throttle } from '../../web/src/coalesce.ts'

function gate() {
  let open
  const opened = new Promise(resolve => { open = resolve })
  return { opened, open }
}

test('a burst of calls during a run costs one trailing run with the latest arguments', async () => {
  const runs = []
  const first = gate()
  const refresh = coalesce(async (label) => {
    runs.push(label)
    if (runs.length === 1) await first.opened
  })
  const calls = [refresh('first')]
  for (let index = 0; index < 20; index++) calls.push(refresh(`burst-${index}`))
  first.open()
  await Promise.all(calls)
  assert.deepEqual(runs, ['first', 'burst-19'])
})

test('calls made after a run finishes each run again', async () => {
  let runs = 0
  const refresh = coalesce(async () => { runs++ })
  await refresh()
  await refresh()
  assert.equal(runs, 2)
})

test('a failed run does not block the trailing run', async () => {
  const runs = []
  const refresh = coalesce(async (label) => {
    runs.push(label)
    if (label === 'fails') throw new Error('network')
  })
  const failing = refresh('fails')
  const trailing = refresh('after')
  await assert.rejects(failing, /network/)
  await trailing
  assert.deepEqual(runs, ['fails', 'after'])
})

test('spaced message refreshes with fast responses run at most once per window plus one trailing run', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] })
  let requests = 0
  const refresh = coalesce(async () => { requests++ })
  const refreshSoon = throttle(() => { void refresh() }, 1_000)
  for (let index = 0; index < 60; index++) {
    refreshSoon()
    await Promise.resolve()
    t.mock.timers.tick(100)
  }
  assert.ok(requests <= 7, `expected at most 7 list requests for a 6 s burst, got ${requests}`)
  t.mock.timers.tick(1_000)
  await Promise.resolve()
  const settled = requests
  t.mock.timers.tick(5_000)
  assert.equal(requests, settled)
  assert.ok(settled >= 6, `the burst must still refresh about once a second and once after it ends, got ${settled}`)
})

test('the first message refresh runs right away and cancel drops a pending trailing run', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] })
  let runs = 0
  const refreshSoon = throttle(() => { runs++ }, 1_000)
  refreshSoon()
  assert.equal(runs, 1)
  refreshSoon()
  refreshSoon()
  assert.equal(runs, 1)
  refreshSoon.cancel()
  t.mock.timers.tick(2_000)
  assert.equal(runs, 1)
  refreshSoon()
  assert.equal(runs, 2)
})
