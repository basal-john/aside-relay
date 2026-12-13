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

/** A throttled callback: call it as often as you like, cancel it to drop a pending trailing run. */
export type Throttled = (() => void) & { cancel: () => void }

/**
 * Runs `task` at most once per `intervalMs`, however fast the calls arrive or the task finishes.
 * The first call runs right away. Calls inside the window share one trailing run at its end,
 * so the last call of a burst is never lost.
 */
export function throttle(task: () => void, intervalMs: number): Throttled {
  let lastRun = Number.NEGATIVE_INFINITY
  let timer: ReturnType<typeof setTimeout> | undefined

  const fire = () => {
    timer = undefined
    lastRun = Date.now()
    task()
  }

  const call = () => {
    if (timer !== undefined) return
    const wait = lastRun + intervalMs - Date.now()
    if (wait <= 0) fire()
    else timer = setTimeout(fire, wait)
  }

  return Object.assign(call, {
    cancel: () => {
      if (timer !== undefined) clearTimeout(timer)
      timer = undefined
    },
  })
}
