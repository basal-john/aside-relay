import { test, expect, SESSION_A } from './fixture';

test.beforeEach(async ({ page }) => {
  await page.clock.install();
  await page.goto(`/c/${SESSION_A}`);
  await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
});

const returnToForeground = (page: import('@playwright/test').Page) =>
  page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));

const setVisibility = (page: import('@playwright/test').Page, state: 'hidden' | 'visible') =>
  page.evaluate(value => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => value });
    document.dispatchEvent(new Event('visibilitychange'));
  }, state);

test('a socket that stops sending heartbeats is replaced', async ({ page, mockAside }) => {
  await expect.poll(() => mockAside.socketConnections).toBe(1);

  await page.clock.runFor(45_000);
  expect(mockAside.socketConnections).toBe(1);

  await page.clock.runFor(20_000);
  await expect.poll(() => mockAside.socketConnections).toBe(2);
});

test('returning to the foreground replaces a socket that does not answer a ping', async ({ page, mockAside }) => {
  await expect.poll(() => mockAside.socketConnections).toBe(1);
  mockAside.answerPings = false;

  await returnToForeground(page);
  await expect.poll(() => mockAside.socketMessages.filter(message => message.op === 'ping').length).toBe(1);
  // Still patient across high-latency/lossy RTT spikes before the 15s probe deadline.
  await page.clock.runFor(8_000);
  expect(mockAside.socketConnections).toBe(1);

  await page.clock.runFor(8_000);
  await expect.poll(() => mockAside.socketConnections).toBe(2);
});

test('returning to the foreground keeps a socket that answers a slow pong', async ({ page, mockAside }) => {
  await expect.poll(() => mockAside.socketConnections).toBe(1);
  mockAside.answerPings = false;

  await returnToForeground(page);
  await expect.poll(() => mockAside.socketMessages.filter(message => message.op === 'ping').length).toBe(1);

  await page.clock.runFor(8_000);
  expect(mockAside.socketConnections).toBe(1);
  mockAside.emit({ op: 'pong' });

  await page.clock.runFor(12_000);
  expect(mockAside.socketConnections).toBe(1);
});

test('coalesces back-to-back resume events into a single foreground probe', async ({ page, mockAside }) => {
  await expect.poll(() => mockAside.socketConnections).toBe(1);
  mockAside.answerPings = false;

  await page.evaluate(() => {
    document.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new Event('pageshow'));
    window.dispatchEvent(new Event('online'));
  });
  await expect.poll(() => mockAside.socketMessages.filter(message => message.op === 'ping').length).toBe(1);
  await page.clock.runFor(500);
  expect(mockAside.socketMessages.filter(message => message.op === 'ping')).toHaveLength(1);
  mockAside.emit({ op: 'pong' });

  await page.clock.runFor(16_000);
  expect(mockAside.socketConnections).toBe(1);
});

test('returning to the foreground keeps a socket that answers a ping', async ({ page, mockAside }) => {
  await expect.poll(() => mockAside.socketConnections).toBe(1);

  await returnToForeground(page);
  await expect.poll(() => mockAside.socketMessages.filter(message => message.op === 'ping').length).toBe(1);
  await page.clock.runFor(16_000);

  expect(mockAside.socketConnections).toBe(1);
});

test('watchdog defers to an active foreground probe after returning from background', async ({ page, mockAside }) => {
  await expect.poll(() => mockAside.socketConnections).toBe(1);
  mockAside.answerPings = false;

  await setVisibility(page, 'hidden');
  await page.clock.runFor(65_000);
  expect(mockAside.socketConnections).toBe(1);

  await setVisibility(page, 'visible');
  await expect.poll(() => mockAside.socketMessages.filter(message => message.op === 'ping').length).toBe(1);

  // Even after a 10s watchdog tick, the active 15s probe is not preempted by the silence watchdog.
  await page.clock.runFor(11_000);
  expect(mockAside.socketConnections).toBe(1);
  mockAside.emit({ op: 'pong' });

  await page.clock.runFor(10_000);
  expect(mockAside.socketConnections).toBe(1);
});

test('a socket drop while hidden does not flash the offline banner immediately on resume', async ({ page }) => {
  let socket: import('@playwright/test').WebSocketRoute | undefined;
  let blockReconnects = false;
  await page.routeWebSocket('**/ws', ws => {
    if (blockReconnects) {
      ws.close({ code: 1006, reason: 'offline' });
      return;
    }
    socket = ws;
    ws.send(JSON.stringify({ op: 'hello', running: [] }));
  });
  await page.goto(`/c/${SESSION_A}`);
  await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
  await expect.poll(() => socket).toBeDefined();

  const banner = page.getByRole('status').filter({ hasText: 'Mac disconnected. Reconnecting' });
  await setVisibility(page, 'hidden');
  blockReconnects = true;
  socket?.close({ code: 1006, reason: 'background drop' });

  // Stays hidden longer than the banner grace period without showing the banner.
  await page.clock.runFor(12_000);
  await expect(banner).toHaveCount(0);

  // Returning to foreground starts a fresh 6s visible grace window instead of flashing immediately.
  await setVisibility(page, 'visible');
  await page.clock.runFor(3_000);
  await expect(banner).toHaveCount(0);

  await page.clock.runFor(4_000);
  await expect(banner).toBeVisible();
});
