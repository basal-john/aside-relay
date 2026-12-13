import assert from 'node:assert/strict'
import test from 'node:test'

import { coalesce } from '../../web/src/coalesce.ts'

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
