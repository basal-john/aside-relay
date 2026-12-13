/**
 * Runs an async task one call at a time. Calls that arrive while it runs share a single
 * trailing run with the latest arguments, so a burst of N calls costs at most two runs.
 */
export function coalesce<A extends unknown[]>(task: (...args: A) => Promise<void>): (...args: A) => Promise<void> {
  let running: Promise<void> | undefined
  let queued: { args: A; done: Promise<void> } | undefined

  const start = (args: A): Promise<void> => {
    const current: Promise<void> = task(...args).finally(() => {
      if (running === current) running = undefined
    })
    running = current
    return current
  }

  return (...args: A) => {
    if (queued) {
      queued.args = args
      return queued.done
    }
    if (!running) return start(args)
    const entry = { args } as { args: A; done: Promise<void> }
    entry.done = running.catch(() => undefined).then(() => {
      queued = undefined
      return start(entry.args)
    })
    queued = entry
    return entry.done
  }
}
