import assert from 'node:assert/strict'
import test from 'node:test'

import {
  SOCKET_CONNECT_TIMEOUT_MS,
  SOCKET_FAST_RECONNECT_MS,
  SOCKET_ONLINE_RETRY_MIN_AGE_MS,
  SOCKET_PROBE_COOLDOWN_MS,
  SOCKET_PROBE_TIMEOUT_MS,
  SOCKET_SILENCE_LIMIT_MS,
  SOCKET_STABLE_OPEN_MS,
  SOCKET_WATCHDOG_INTERVAL_MS,
  getReconnectDelayMs,
  isSocketSilent,
  shouldResetConnectingSocket,
  shouldStartSocketProbe,
} from '../../web/src/socketWatchdog.ts'

const now = 1_000_000
const onTime = now - SOCKET_WATCHDOG_INTERVAL_MS

test('a socket that missed two heartbeats is silent', () => {
  assert.equal(isSocketSilent({ lastMessageAt: now - SOCKET_SILENCE_LIMIT_MS - 1, lastTickAt: onTime, now, visible: true }), true)
})

test('a socket with a recent message is not silent', () => {
  assert.equal(isSocketSilent({ lastMessageAt: now - SOCKET_SILENCE_LIMIT_MS, lastTickAt: onTime, now, visible: true }), false)
  assert.equal(isSocketSilent({ lastMessageAt: now - 20_000, lastTickAt: onTime, now, visible: true }), false)
})

test('a hidden page never drops the socket', () => {
  assert.equal(isSocketSilent({ lastMessageAt: 0, lastTickAt: onTime, now, visible: false }), false)
})

test('the first tick after a suspension waits for buffered messages', () => {
  const afterSuspension = now - SOCKET_WATCHDOG_INTERVAL_MS * 2 - 1
  assert.equal(isSocketSilent({ lastMessageAt: 0, lastTickAt: afterSuspension, now, visible: true }), false)
})

test('high-latency probe and connect timeouts allow multi-RTO recovery', () => {
  assert.ok(SOCKET_PROBE_TIMEOUT_MS >= 15_000)
  assert.ok(SOCKET_CONNECT_TIMEOUT_MS >= 15_000)
  assert.ok(SOCKET_STABLE_OPEN_MS >= 5_000)
})

test('getReconnectDelayMs retries quickly once after an open socket drops, then backs off', () => {
  assert.equal(getReconnectDelayMs(0, true), SOCKET_FAST_RECONNECT_MS)
  assert.equal(getReconnectDelayMs(1, true), 1_000)
  assert.equal(getReconnectDelayMs(2, true), 2_000)
  assert.equal(getReconnectDelayMs(3, true), 4_000)
  assert.equal(getReconnectDelayMs(10, true), 20_000)
  assert.equal(getReconnectDelayMs(0, false), 1_000)
  assert.equal(getReconnectDelayMs(1, false), 1_000)
  assert.equal(getReconnectDelayMs(2, false), 2_000)
})

test('shouldStartSocketProbe coalesces resume bursts and respects cooldown', () => {
  assert.equal(shouldStartSocketProbe({
    hasPendingProbe: false,
    pendingProbeSentAt: undefined,
    lastProbeAnsweredAt: undefined,
    now,
    isOnlineEvent: false,
  }), true)

  // Duplicate visibilitychange / pageshow while a probe is already in flight
  assert.equal(shouldStartSocketProbe({
    hasPendingProbe: true,
    pendingProbeSentAt: now - 500,
    lastProbeAnsweredAt: undefined,
    now,
    isOnlineEvent: false,
  }), false)

  // Immediate online event right after visibilitychange does not double-probe
  assert.equal(shouldStartSocketProbe({
    hasPendingProbe: true,
    pendingProbeSentAt: now - (SOCKET_ONLINE_RETRY_MIN_AGE_MS - 1),
    lastProbeAnsweredAt: undefined,
    now,
    isOnlineEvent: true,
  }), false)

  // Later online event (network switch) may re-probe an older pending probe
  assert.equal(shouldStartSocketProbe({
    hasPendingProbe: true,
    pendingProbeSentAt: now - SOCKET_ONLINE_RETRY_MIN_AGE_MS,
    lastProbeAnsweredAt: undefined,
    now,
    isOnlineEvent: true,
  }), true)

  // Right after a probe was answered, sibling resume events skip redundant pings
  assert.equal(shouldStartSocketProbe({
    hasPendingProbe: false,
    pendingProbeSentAt: undefined,
    lastProbeAnsweredAt: now - (SOCKET_PROBE_COOLDOWN_MS - 1),
    now,
    isOnlineEvent: false,
  }), false)
  assert.equal(shouldStartSocketProbe({
    hasPendingProbe: false,
    pendingProbeSentAt: undefined,
    lastProbeAnsweredAt: now - SOCKET_PROBE_COOLDOWN_MS,
    now,
    isOnlineEvent: false,
  }), true)
})

test('shouldResetConnectingSocket resets background-stalled or old online handshakes only', () => {
  assert.equal(shouldResetConnectingSocket({ createdAt: now - 50, wasHidden: true, now, isOnlineEvent: false }), true)
  assert.equal(shouldResetConnectingSocket({ createdAt: now - 50, wasHidden: false, now, isOnlineEvent: false }), false)
  assert.equal(shouldResetConnectingSocket({
    createdAt: now - (SOCKET_ONLINE_RETRY_MIN_AGE_MS - 1),
    wasHidden: false,
    now,
    isOnlineEvent: true,
  }), false)
  assert.equal(shouldResetConnectingSocket({
    createdAt: now - SOCKET_ONLINE_RETRY_MIN_AGE_MS,
    wasHidden: false,
    now,
    isOnlineEvent: true,
  }), true)
})
