import { expect, SESSION_A, SESSION_B, test } from './fixture';

test('a stream of relayed messages reloads the chat list about once a second, not once per message', async ({ page, mockAside }) => {
  await page.goto(`/c/${SESSION_A}`);
  await expect.poll(() => mockAside.sessionListRequests()).toBeGreaterThan(0);
  await page.waitForTimeout(1_200);
  const before = mockAside.sessionListRequests();

  const messages = 30;
  let beforeLast = before;
  for (let seq = 0; seq < messages; seq++) {
    beforeLast = mockAside.sessionListRequests();
    mockAside.emit({ op: 'msg', sessionId: SESSION_B, message: { seq: 10 + seq, role: 'user', blocks: [{ type: 'text', text: `Replayed ${seq}` }], ts: Date.now() } });
    await page.waitForTimeout(100);
  }
  const duringBurst = beforeLast - before;
  await expect.poll(() => mockAside.sessionListRequests(), { timeout: 2_500, message: 'the list reloads once more after the last message' }).toBeGreaterThan(beforeLast);
  const total = mockAside.sessionListRequests() - before;
  test.info().annotations.push({ type: 'list-requests', description: String(total) });

  expect(duringBurst, `list requests during a ${messages}-message burst`).toBeGreaterThanOrEqual(2);
  expect(total, `list requests for ${messages} messages over about 3 s`).toBeLessThanOrEqual(8);
});
