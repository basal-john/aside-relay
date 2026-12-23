import type { Page } from '@playwright/test';
import { test, expect, newChat, type MockAside } from './fixture';

const DAY = '2026-12-23';
const first = {
  id: 'first', title: 'Read a brief essay', detail: 'Read a page.', modality: 'read', domain: 'Ideas', duration: '5 min',
  reason: 'Fits a short break.', prompt: 'Find a brief essay.', generatedAt: DAY + 'T00:01:00+05:30',
  creator: 'Test Author', link: 'https://example.com/essay', source: 'example.com',
};
const second = { ...first, id: 'second', title: 'Watch a short film', modality: 'watch' };
const third = { ...first, id: 'third', title: 'Hear a strange story', modality: 'listen' };
const used = first.title;

// The moment the card came back on the phone: just after midnight in India.
test.use({ timezoneId: 'Asia/Kolkata' });
test.beforeEach(async ({ page, mockAside }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.clock.setFixedTime(DAY + 'T00:02:48+05:30');
  mockAside.homeSnapshot.date = DAY;
  mockAside.inspirationDeck = [first, second, third];
  await page.addInitScript(() => {
    window.__ASIDE_NATIVE_IOS__ = true;
    localStorage.setItem('asideRelayPlaybookSet', 'Personal');
  });
});

const card = (page: Page) => page.locator('.trail-pass');
const title = (page: Page) => card(page).locator('strong');
const runs = (mock: MockAside) => mock.socketMessages.filter(message => message.op === 'run');
async function openHome(page: Page) {
  await page.goto('/');
  await expect(page.locator('#draft')).toBeEnabled();
  await expect(card(page)).toBeVisible();
}

async function start(page: Page, mock: MockAside, name: string) {
  await expect(title(page)).toHaveText(name);
  await card(page).getByRole('button', { name: 'Start: ' + name }).click();
  await expect.poll(() => runs(mock).length).toBe(1);
  await expect(card(page)).toBeHidden();
}

/** Records every title the card paints, so a used card cannot flash past the final assertion. */
async function recordTitles(page: Page) {
  await page.addInitScript(() => {
    const seen: string[] = [];
    Object.assign(window, { seenCards: seen });
    const look = () => {
      const strong = document.querySelector<HTMLElement>('.trail-pass strong');
      if (strong && getComputedStyle(strong).visibility === 'visible' && !seen.includes(strong.innerText)) seen.push(strong.innerText);
      requestAnimationFrame(look);
    };
    look();
  });
  return () => page.evaluate(() => (window as unknown as { seenCards: string[] }).seenCards);
}

test.describe('a started card', () => {
  test.beforeEach(async ({ page, mockAside }) => {
    await openHome(page);
    mockAside.pauseRuns = true;
  });

  test('stays used after a reload before the start is acknowledged', async ({ page, mockAside }) => {
    await start(page, mockAside, used);
    const seen = await recordTitles(page);
    await page.reload();
    await expect(card(page)).toBeVisible();
    await expect(title(page)).not.toHaveText(used);
    expect(await seen()).toEqual([await title(page).innerText()]);
  });

  test('stays used after New chat before the start is acknowledged', async ({ page, mockAside }) => {
    await start(page, mockAside, used);
    await newChat(page);
    await expect(card(page)).toBeVisible();
    await expect(title(page)).not.toHaveText(used);
    await page.reload();
    await expect(card(page)).toBeVisible();
    await expect(title(page)).not.toHaveText(used);
  });

  test('stays used on another device', async ({ page, mockAside }) => {
    await start(page, mockAside, used);
    mockAside.releaseRun();
    await expect(page.getByText('Streamed assistant reply.')).toBeVisible();
    await page.evaluate(() => { localStorage.clear(); sessionStorage.clear(); });
    const seen = await recordTitles(page);
    await page.goto('/');
    await expect(card(page)).toBeVisible();
    await expect(title(page)).not.toHaveText(used);
    expect(await seen()).toEqual([await title(page).innerText()]);
  });

  test('is offered again after the start fails', async ({ page, mockAside }) => {
    mockAside.failNextSend = true;
    await start(page, mockAside, used);
    mockAside.releaseRun();
    await expect(card(page)).toBeVisible();
    await expect(title(page)).toHaveText(used);
  });
});

test('cards marked only on this device reach the server once', async ({ page, mockAside }) => {
  await page.addInitScript(() => localStorage.setItem('relay.ideas.personal', JSON.stringify(['An old idea'])));
  await openHome(page);
  await expect.poll(() => mockAside.usedInspirations.personal).toEqual(['An old idea']);
  await page.reload();
  await expect(card(page)).toBeVisible();
  expect(mockAside.calls.filter(call => call.path.includes('/inspiration/used'))).toHaveLength(1);
});

test('every fresh open and new chat shows another card, and nothing else changes it', async ({ page, mockAside }) => {
  await openHome(page);
  await expect(title(page)).toHaveText(first.title);
  await page.getByRole('button', { name: /^Refresh home/ }).click();
  await expect(page.getByText('Home updated just now.')).toBeAttached();
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await page.getByRole('button', { name: 'Work', exact: true }).click();
  await expect(title(page)).not.toHaveText(first.title);
  await page.getByRole('button', { name: 'Personal', exact: true }).click();
  await expect(title(page)).toHaveText(first.title);
  await newChat(page);
  await expect(title(page)).toHaveText(second.title);
  await page.reload();
  await expect(title(page)).toHaveText(third.title);
  expect(runs(mockAside)).toHaveLength(0);
});

test('coming back changes the card only after a long time away', async ({ page }) => {
  await openHome(page);
  const away = async (minutes: number) => page.evaluate(ms => {
    const now = Date.now();
    const set = (state: string) => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: state });
      document.dispatchEvent(new Event('visibilitychange'));
    };
    set('hidden');
    Date.now = () => now + ms;
    set('visible');
  }, minutes * 60_000);
  await away(5);
  await expect(title(page)).toHaveText(first.title);
  await away(20);
  await expect(title(page)).toHaveText(second.title);
});

test('a card started on another device gives way to the next one', async ({ page, mockAside }) => {
  await openHome(page);
  await expect(title(page)).toHaveText(first.title);
  mockAside.usedInspirations.personal.push(first.title);
  await page.getByRole('button', { name: /^Refresh home/ }).click();
  await expect(title(page)).toHaveText(second.title);
});

test('an empty pool says so honestly and fills in by itself', async ({ page, mockAside }) => {
  await page.clock.install({ time: new Date(DAY + 'T00:02:48+05:30') });
  mockAside.inspirationDeck = [];
  mockAside.inspirationPreparing = true;
  await openHome(page);
  await expect(title(page)).toHaveText('Looking for something good');
  await expect(card(page).getByRole('button', { name: /^Start/ })).toHaveCount(0);
  mockAside.inspirationDeck = [first];
  await page.clock.runFor(21_000);
  await expect(title(page)).toHaveText(first.title);
});

test('the last unstarted card still shows when the bridge cannot pick one', async ({ page, mockAside }) => {
  await openHome(page);
  await expect(title(page)).toHaveText(first.title);
  mockAside.allowConsoleError(/Failed to load resource/);
  await page.route('**/api/home-snapshot/inspiration/open', route => route.fulfill({ status: 503, json: { detail: 'down' } }));
  await page.reload();
  await expect(title(page)).toHaveText(first.title);
});
