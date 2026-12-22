import type { Page } from '@playwright/test';
import { test, expect, type MockAside } from './fixture';

const DAY = '2026-12-23';
const FALLBACK = 'Revisit a favourite';
const generated = {
  id: 'first', title: 'Read a brief essay', detail: 'Read a page.', modality: 'read', domain: 'Ideas', duration: '5 min',
  fit: 3, fitLabel: 'Good fit', reason: 'Fits a short break.', prompt: 'Find a brief essay.', generatedAt: DAY + 'T00:01:00+05:30',
};
const deck = [generated, { ...generated, id: 'second', title: 'Watch a short film', modality: 'watch' }];

// The moment the card came back on the phone: just after midnight in India.
test.use({ timezoneId: 'Asia/Kolkata' });
test.beforeEach(async ({ page, mockAside }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.clock.setFixedTime(DAY + 'T00:02:48+05:30');
  mockAside.homeSnapshot.date = DAY;
  await page.addInitScript(() => {
    window.__ASIDE_NATIVE_IOS__ = true;
    localStorage.setItem('asideRelayPlaybookSet', 'Personal');
  });
});

const card = (page: Page) => page.locator('.trail-pass');
const title = (page: Page) => card(page).locator('strong');
const runs = (mock: MockAside) => mock.socketMessages.filter(message => message.op === 'run');
const newChat = (page: Page) => page.locator('#header').getByRole('button', { name: 'New chat' }).click();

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

for (const kind of ['fallback', 'generated'] as const) {
  test.describe(`${kind} card`, () => {
    const used = kind === 'fallback' ? FALLBACK : generated.title;
    test.beforeEach(async ({ page, mockAside }) => {
      if (kind === 'generated') {
        mockAside.inspirationDeck = deck;
        await page.route('**/api/home-snapshot/inspiration/advance?scope=personal', route => route.fulfill({
          json: { scopes: { personal: { inspiration: deck.find(row => !mockAside.usedInspirations.personal.includes(row.title)) ?? null } } },
        }));
      }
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
      const next = await title(page).innerText();
      await page.reload();
      await expect(card(page)).toBeVisible();
      await expect(title(page)).toHaveText(next);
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
      await page.reload();
      await expect(title(page)).toHaveText(used);
    });

    test('is offered again when the start never reached the server', async ({ page, mockAside }) => {
      mockAside.loseRuns = true;
      await start(page, mockAside, used);
      await page.reload();
      await expect(card(page)).toBeVisible();
      await expect(title(page)).toHaveText(used);
    });
  });
}

test('cards marked only on this device stay used and reach the server once', async ({ page, mockAside }) => {
  await page.addInitScript(name => localStorage.setItem('relay.ideas.personal', JSON.stringify([name])), FALLBACK);
  await openHome(page);
  await expect(title(page)).not.toHaveText(FALLBACK);
  await expect.poll(() => mockAside.usedInspirations.personal).toEqual([FALLBACK]);
  await page.reload();
  await expect(card(page)).toBeVisible();
  await expect(title(page)).not.toHaveText(FALLBACK);
  expect(mockAside.calls.filter(call => call.path.includes('/inspiration/used'))).toHaveLength(1);
});

test('the card still shows when Home cannot load', async ({ page, mockAside }) => {
  mockAside.allowConsoleError(/Failed to load resource/);
  await page.route('**/api/home-snapshot?scope=personal', route => route.fulfill({ status: 503, json: { detail: 'down' } }));
  await openHome(page);
  await expect(title(page)).toHaveText(FALLBACK);
});
