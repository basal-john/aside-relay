/** The server sends a ping every 20 s, so 50 s of silence means at least two missed heartbeats. */
export const SOCKET_SILENCE_LIMIT_MS = 50_000

/** How often the watchdog looks at the socket while the page is visible. */
export const SOCKET_WATCHDOG_INTERVAL_MS = 10_000

/** How long a foreground probe ping waits for any message before the socket counts as dead. */
export const SOCKET_PROBE_TIMEOUT_MS = 15_000

/** Suppresses duplicate foreground probes right after a probe was just answered on the same socket. */
export const SOCKET_PROBE_COOLDOWN_MS = 2_000

/** Minimum age before an `online` event restarts an in-flight probe or connecting handshake. */
export const SOCKET_ONLINE_RETRY_MIN_AGE_MS = 1_000

/** Maximum time a WebSocket may remain in CONNECTING before being replaced. */
export const SOCKET_CONNECT_TIMEOUT_MS = 15_000

/** How long a socket must stay open before reconnect backoff resets to the fast first retry. */
export const SOCKET_STABLE_OPEN_MS = 5_000

/** Fast first retry after a previously open socket drops, before exponential backoff kicks in. */
export const SOCKET_FAST_RECONNECT_MS = 150

/**
 * Decides whether an open socket has gone silent and must be replaced.
 * A tick that comes much later than planned means the page was suspended, so buffered
 * messages may still be on their way and that tick never drops the socket.
 */
export const isSocketSilent = ({ lastMessageAt, lastTickAt, now, visible }: {
  lastMessageAt: number
  lastTickAt: number
  now: number
  visible: boolean
}) => {
  if (!visible) return false
  if (now - lastTickAt > SOCKET_WATCHDOG_INTERVAL_MS * 2) return false
  return now - lastMessageAt > SOCKET_SILENCE_LIMIT_MS
}

/** Computes reconnect delay: fast first retry after an open socket drops, then exponential backoff up to 20 s. */
export const getReconnectDelayMs = (attempt: number, didOpen: boolean) => {
  if (attempt <= 0 && didOpen) return SOCKET_FAST_RECONNECT_MS
  return Math.min(20_000, 1_000 * 2 ** Math.max(0, attempt - 1))
}

/** Coalesces rapid visibilitychange / pageshow / online resume events into a single foreground probe. */
export const shouldStartSocketProbe = ({
  hasPendingProbe,
  pendingProbeSentAt,
  lastProbeAnsweredAt,
  now,
  isOnlineEvent,
}: {
  hasPendingProbe: boolean
  pendingProbeSentAt: number | undefined
  lastProbeAnsweredAt: number | undefined
  now: number
  isOnlineEvent: boolean
}) => {
  if (hasPendingProbe) {
    return isOnlineEvent && pendingProbeSentAt !== undefined && now - pendingProbeSentAt >= SOCKET_ONLINE_RETRY_MIN_AGE_MS
  }
  if (lastProbeAnsweredAt !== undefined && now - lastProbeAnsweredAt < SOCKET_PROBE_COOLDOWN_MS) {
    return false
  }
  return true
}

/** Decides whether a CONNECTING handshake (or pre-open auth refresh) is stale across sleep or network switch. */
export const shouldResetConnectingSocket = ({
  createdAt,
  wasHidden,
  now,
  isOnlineEvent,
}: {
  createdAt: number
  wasHidden: boolean
  now: number
  isOnlineEvent: boolean
}) => {
  if (wasHidden) return true
  return isOnlineEvent && now - createdAt >= SOCKET_ONLINE_RETRY_MIN_AGE_MS
}
