import type { Page, Route } from '@playwright/test';
import { BROWSER_TAB_ID as TAB_ID, BROWSER_TAB_TITLE as TAB_TITLE, BROWSER_TAB_URL as TAB_URL, expect, SESSION_A, test } from './fixture';
import { APPEARANCE_STORAGE_KEY, THEME_STORAGE_KEY } from '../../web/src/theme';

test.use({ serviceWorkers: 'block' });

const BROWSER_INPUT = 'browser automation';
const HISTORY_TITLE = 'Browser guide';
const HISTORY_URL = 'https://history.example/guide';
const BOOKMARK_TITLE = 'Browser tools';
const BOOKMARK_URL = 'https://bookmark.example/tools';

async function openBrowserSheet(page: Page) {
  await page.goto(`/c/${SESSION_A}`);
  const drawerButton = page.getByRole('button', { name: 'Open conversations' });
  if (await drawerButton.isVisible()) await drawerButton.click();
  await page.getByRole('complementary', { name: 'Conversations' }).getByRole('button', { name: /^(Browser|Tabs \d+)$/ }).click();
  const sheet = page.getByRole('dialog', { name: 'Browser' });
  await expect(sheet).toBeVisible();
  return sheet;
}

async function openActiveTab(page: Page) {
  const sheet = await openBrowserSheet(page);
  const tab = sheet.getByRole('button', { name: new RegExp(TAB_TITLE) });
  await expect(tab.locator('..').getByText('Active', { exact: true }).or(tab.locator('..').getByLabel('Active tab'))).toBeVisible();
  await tab.click();
  await expect(sheet.getByRole('button', { name: 'Edit website address' })).toHaveText(TAB_TITLE);
  return sheet;
}

test('active tab exposes its destination and sends exact browser control commands', async ({ page }) => {
  const controls: unknown[] = [];
  await page.route(new RegExp(`/api/native/browser/tabs/${TAB_ID}/control(?:\\?.*)?$`), async (route: Route) => {
    controls.push(route.request().postDataJSON());
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, url: TAB_URL, title: TAB_TITLE }),
    });
  });

  const sheet = await openActiveTab(page);
  const openExternal = sheet.getByRole('link', { name: 'Open in your browser' });
  await expect(openExternal).toHaveAttribute('href', TAB_URL);
  await expect(openExternal).toHaveAttribute('target', '_blank');
  await expect(openExternal).toHaveAttribute('rel', /noopener/);
  await expect(sheet.getByRole('textbox', { name: 'Instructions for this tab' })).toBeVisible();

  await sheet.getByRole('button', { name: 'Back', exact: true }).click();
  await sheet.getByRole('button', { name: 'Forward', exact: true }).click();
  await expect(sheet.getByRole('button', { name: 'Control', exact: true })).toHaveCount(0);
  await sheet.getByRole('button', { name: 'Reload' }).click();
  await sheet.getByRole('button', { name: 'Switch to Type in page' }).click();
  await expect(sheet.getByRole('textbox', { name: 'Instructions for this tab' })).toHaveCount(0);
  await sheet.getByRole('textbox', { name: 'Text to type in browser' }).fill(BROWSER_INPUT);
  await sheet.getByRole('button', { name: 'Type', exact: true }).click();
  await sheet.getByRole('button', { name: 'Press Enter' }).click();

  await expect.poll(() => controls).toEqual([
    { action: 'back' },
    { action: 'forward' },
    { action: 'reload' },
    { action: 'type', text: BROWSER_INPUT },
    { action: 'key', key: 'Enter' },
  ]);
});

test('show-all changes tab scope and confirmed close removes the tab', async ({ page, mockAside }) => {
  const sheet = await openBrowserSheet(page);
  await sheet.getByRole('button', { name: 'Show all' }).click();
  await expect(sheet.getByRole('button', { name: 'Chat tabs' })).toBeVisible();
  await expect.poll(() => mockAside.calls.some(call =>
    call.method === 'GET'
      && call.path === `/api/tabs?refresh=true&session=${SESSION_A}&all=true`,
  )).toBe(true);

  await sheet.getByRole('button', { name: new RegExp(TAB_TITLE) }).click();
  const actions = sheet.getByRole('button', { name: 'Tab actions' });
  await actions.click();
  await sheet.getByRole('button', { name: 'Focus', exact: true }).press('Escape');
  await expect(actions).toBeFocused();
  await expect(actions).toHaveAttribute('aria-expanded', 'false');
  await actions.click();
  await sheet.getByRole('button', { name: 'Close tab' }).click();
  const confirmation = page.getByRole('dialog', { name: 'Close this tab?' });
  await expect(confirmation).toContainText(TAB_TITLE);
  await confirmation.getByRole('button', { name: 'Cancel' }).click();
  await expect(actions).toHaveAttribute('aria-expanded', 'false');
  await actions.click();
  await sheet.getByRole('button', { name: 'Close tab' }).click();
  await confirmation.getByRole('button', { name: 'Close tab' }).click();

  await expect(confirmation).toBeHidden();
  await expect(sheet.getByText('No browser tabs')).toBeVisible();
  expect(mockAside.calls.some(call =>
    call.method === 'DELETE'
      && call.path === `/api/tabs/${TAB_ID}?all=true&session=${SESSION_A}`,
  )).toBe(true);
});

test('history and bookmarks open the chosen destination', async ({ page, mockAside }) => {
  const libraryRequests: string[] = [];
  await page.route('**/api/native/browser/library?*', async route => {
    const url = new URL(route.request().url());
    libraryRequests.push(`${url.pathname}${url.search}`);
    const kind = url.searchParams.get('kind');
    const items = kind === 'history'
      ? [{ id: 'history-guide', title: HISTORY_TITLE, url: HISTORY_URL, visitCount: 5 }]
      : kind === 'bookmarks'
        ? [{ id: 'bookmark-tools', title: BOOKMARK_TITLE, url: BOOKMARK_URL }]
        : [];
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) });
  });

  const sheet = await openBrowserSheet(page);
  await sheet.getByRole('button', { name: 'History', exact: true }).click();
  await expect(sheet.getByRole('button', { name: new RegExp(HISTORY_TITLE) })).toContainText('5 visits');
  await sheet.getByRole('button', { name: new RegExp(HISTORY_TITLE) }).click();
  await expect(sheet.getByPlaceholder('Search tabs')).toBeVisible();

  await sheet.getByRole('button', { name: 'Bookmarks', exact: true }).click();
  await sheet.getByRole('button', { name: new RegExp(BOOKMARK_TITLE) }).click();
  await expect(sheet.getByPlaceholder('Search tabs')).toBeVisible();

  expect(libraryRequests).toEqual([
    `/api/native/browser/library?kind=history&query=&session=${SESSION_A}`,
    `/api/native/browser/library?kind=bookmarks&query=&session=${SESSION_A}`,
  ]);
  expect(mockAside.calls.filter(call => call.method === 'POST' && call.path === `/api/tabs?session=${SESSION_A}`).map(call => call.body)).toEqual([
    { url: HISTORY_URL },
    { url: BOOKMARK_URL },
  ]);
});

test('a stored gray accent distinguishes selection and preserves browser action colors', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'mobile-webkit', 'The phone dock is part of this regression');
  await page.addInitScript(({ appearanceKey, themeKey }) => {
    localStorage.setItem(appearanceKey, JSON.stringify({ accent: '#888888' }));
    localStorage.setItem(themeKey, 'dark');
  }, { appearanceKey: APPEARANCE_STORAGE_KEY, themeKey: THEME_STORAGE_KEY });
  await page.route('**/api/native/browser/library?*', route => route.fulfill({ json: { items: [] } }));
  const sheet = await openBrowserSheet(page);
  const colors = await sheet.evaluate(element => {
    const swatch = element.appendChild(document.createElement('span'));
    swatch.style.backgroundColor = 'var(--accent-soft)';
    swatch.style.color = 'var(--accent-text)';
    const { backgroundColor: selectionFill, color: selectionText } = getComputedStyle(swatch);
    swatch.style.color = 'var(--primary-foreground)';
    const primaryText = getComputedStyle(swatch).color;
    swatch.remove();
    return { selectionFill, selectionText, primaryText };
  });

  const dock = sheet.getByRole('navigation', { name: 'App' });
  const dockTabs = dock.getByRole('button', { name: /^Tabs/ });
  await expect(dockTabs).toHaveAttribute('aria-current', 'page');
  const library = sheet.getByRole('group', { name: 'Browser library' });
  const history = library.getByRole('button', { name: 'History', exact: true });
  const tabs = library.getByRole('button', { name: 'Tabs', exact: true });
  await history.click();
  await expect(history).toHaveAttribute('aria-pressed', 'true');
  for (const [selected, unselected] of [[history, tabs], [dockTabs, dock.getByRole('button', { name: 'Settings', exact: true })]]) {
    await expect(selected).toHaveCSS('background-color', colors.selectionFill);
    await expect(selected).toHaveCSS('color', colors.selectionText);
    await expect(selected).toHaveCSS('box-shadow', /\binset\b/);
    await expect(unselected).not.toHaveCSS('background-color', colors.selectionFill);
    await expect(unselected).toHaveCSS('box-shadow', 'none');
  }

  await tabs.click();
  await sheet.getByRole('button', { name: new RegExp(TAB_TITLE) }).click();
  await sheet.getByRole('textbox', { name: 'Instructions for this tab' }).fill('Summarize this page.');
  const start = sheet.getByRole('button', { name: 'Start in chat' });
  await expect(start).toBeEnabled();
  await expect(start).toHaveCSS('background-color', 'rgb(136, 136, 136)');
  await expect(start).toHaveCSS('color', colors.primaryText);
  await sheet.getByRole('button', { name: 'Switch to Type in page' }).click();
  await sheet.getByRole('textbox', { name: 'Text to type in browser' }).fill(BROWSER_INPUT);
  const type = sheet.getByRole('button', { name: 'Type', exact: true });
  await expect(type).toBeEnabled();
  await expect(type).toHaveCSS('background-color', 'rgb(136, 136, 136)');
  await expect(type).toHaveCSS('color', colors.primaryText);
});

test('four loaded targets each render one card with a fresh thumbnail', async ({ page, mockAside }) => {
  const targets = Array.from({ length: 4 }, (_, index) => ({
    ...mockAside.tabs[0], targetId: 'target-' + index, title: 'Fixture page ' + index, active: index === 0,
  }));
  mockAside.tabs = targets;
  const streams: string[] = [];
  page.on('request', request => {
    if (request.url().includes('stream.mjpeg')) streams.push(request.url());
  });
  const sheet = await openBrowserSheet(page);
  await expect(sheet.locator('[data-browser-tab]')).toHaveCount(targets.length);
  const counts = await Promise.all(targets.map(async tab => ({
    targetId: tab.targetId, cards: await sheet.getByRole('button', { name: new RegExp(tab.title) }).count(),
  })));
  expect(counts).toEqual(targets.map(tab => ({ targetId: tab.targetId, cards: 1 })));
  for (const tab of targets) {
    const card = sheet.locator(`[data-browser-tab="${tab.targetId}"]`);
    await card.scrollIntoViewIfNeeded();
    await expect(card.locator('img')).toHaveAttribute('src', /^blob:/);
    const preview = await card.boundingBox();
    const close = await card.locator('..').getByRole('button', { name: 'Close tab' }).boundingBox();
    expect(close!.y).toBeGreaterThanOrEqual(preview!.y + preview!.height - 1);
    expect(close!.height).toBeGreaterThanOrEqual(44);
    expect(mockAside.calls.some(call => call.path.startsWith(`/api/tabs/${tab.targetId}/shot?fresh=true`))).toBe(true);
  }
  expect(streams).toEqual([]);
});

test('narrow live view leaves room for the page and passes the selected tab into chat', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  const sheet = await openActiveTab(page);
  const surface = sheet.getByRole('button', { name: 'Control browser page' });
  await expect(surface).toBeVisible();
  const bounds = await surface.boundingBox();
  expect(bounds!.height).toBeGreaterThanOrEqual(640 * .5);
  expect(await sheet.evaluate(element => element.scrollWidth - element.clientWidth)).toBe(0);
  await sheet.getByRole('textbox', { name: 'Instructions for this tab' }).fill('Summarize this page.');
  await sheet.getByRole('button', { name: 'Start in chat' }).click();
  await expect(page.getByRole('textbox', { name: 'Message' })).toHaveValue(
    `Use browser tab targetId=${TAB_ID} (${TAB_TITLE}, ${TAB_URL}) and follow these instructions:\n\nSummarize this page.`,
  );
});
