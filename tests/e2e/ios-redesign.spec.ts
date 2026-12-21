import type { Page } from '@playwright/test';
import { test, expect, isPhoneLayout, SESSION_A, SESSION_B } from './fixture';

declare const process: { env: Record<string, string | undefined> };

const isPhone = (name: string) => name === 'mobile-webkit';

async function rememberLastChat(page: Page) {
  await page.addInitScript(id => { localStorage.setItem('lastSession', id); localStorage.setItem('lastSessionMode', 'session'); }, SESSION_A);
}

async function setVisibility(page: Page, state: 'hidden' | 'visible') {
  await page.evaluate(value => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => value });
    document.dispatchEvent(new Event('visibilitychange'));
  }, state);
}

async function expectBlankChat(page: Page) {
  const heading = await isPhoneLayout(page) ? page.locator('.hr-home h1 time') : page.getByRole('heading', { name: 'What can I help with?' });
  await expect(heading).toBeVisible();
  await expect(page.getByRole('article', { name: 'Response' })).toHaveCount(0);
  await expect(page).toHaveURL(/\/$/);
}

async function openChats(page: Page) {
  await page.getByRole('button', { name: 'Open conversations' }).click();
  await expect(page.getByRole('heading', { name: 'Chats', level: 1 })).toBeVisible();
}

async function openWorkHome(page: Page) {
  await page.clock.setFixedTime('2026-11-23T12:00:00');
  await page.goto('/');
}

test.describe('smoke', () => {
  test('launch restores the previous chat when remembered', async ({ page }) => {
    await rememberLastChat(page);
    await page.goto(`/c/${SESSION_A}`);
    const composer = page.getByRole('textbox', { name: 'Message' });
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
    await composer.fill('Finish this thought');
    const beforeLaunch = await page.evaluate(() => history.length);
    await page.goto('/');
    await expect(page).toHaveURL(new RegExp(`/c/${SESSION_A}$`));
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
    await expect(composer).toHaveValue('Finish this thought');
    expect(await page.evaluate(() => history.length)).toBe(beforeLaunch + 1);
  });

  test('launch stays on a blank chat after explicitly starting a new chat', async ({ page }) => {
    await page.addInitScript(id => {
      localStorage.setItem('lastSession', id);
      localStorage.setItem('lastSessionMode', 'new');
    }, SESSION_A);
    await openWorkHome(page);
    await expectBlankChat(page);
    if (await isPhoneLayout(page)) {
      await page.getByRole('button', { name: /^Action items/ }).click();
      await expect(page.getByRole('button', { name: /^Slack to-dos/ })).toBeVisible();
      await expect(page.getByRole('button', { name: /^Check work mail/ })).toBeVisible();
    } else {
      await expect(page.getByRole('group', { name: 'Starter prompts' }).getByRole('button')).toHaveText(['Check Slack', 'Team follow-ups', '1:1 prep', 'Daily brief']);
    }
  });

  test('launch falls back cleanly to a blank chat if the remembered chat was removed', async ({ page, mockAside }) => {
    await rememberLastChat(page);
    mockAside.messages.delete(SESSION_A);
    await page.goto('/');
    await expectBlankChat(page);
    expect(await page.evaluate(() => localStorage.getItem('lastSession'))).toBeNull();
    await expect(page.getByRole('alert')).toHaveCount(0);
  });

  test('personal and work cards select Opus 5.5 High over a saved Low preference', async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.addInitScript(() => localStorage.setItem('asideThinkingLevel', 'low'));
    await page.clock.setFixedTime('2026-11-22T12:00:00');
    await page.goto('/');
    const cards = page.getByRole('group', { name: 'Starter prompts' });
    await expect(cards.getByRole('button')).toHaveCount(4);
    await cards.getByRole('button', { name: 'Run due items', exact: true }).click();
    await expect(page.getByRole('button', { name: 'Model, Claude Opus 5.5 · High', exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: /^(Work|Personal)$/ })).toHaveCount(0);
    await openWorkHome(page);
    await cards.getByRole('button', { name: 'Check Slack', exact: true }).click();
    await expect(page.getByRole('button', { name: 'Model, Claude Opus 5.5 · High', exact: true })).toBeVisible();
  });

  test('a shared URL opens an editable unsent draft in a new chat', async ({ page, mockAside }) => {
    await rememberLastChat(page);
    const link = 'https://example.com/watch?v=abc&time=10#clip';
    await page.goto('/#prompt=' + encodeURIComponent(link));
    await expectBlankChat(page);
    await expect(page.getByRole('textbox', { name: 'Message' })).toHaveValue(link);
    expect(mockAside.socketMessages.filter(message => message.op === 'run')).toHaveLength(0);
  });

  test('a chat link still opens that chat', async ({ page }) => {
    await page.goto(`/c/${SESSION_A}`);
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
    await expect(page.locator('[data-chat-view="start"]')).toHaveCount(0);
  });

  test('a starter fills the composer, keeps the cursor at the end and sends nothing', async ({ page, mockAside }) => {
    await openWorkHome(page);
    if (await isPhoneLayout(page)) await page.getByRole('button', { name: /^Action items/ }).click();
    await page.getByRole('button', { name: await isPhoneLayout(page) ? /^Slack to-dos/ : 'Check Slack' }).click();
    const composer = page.getByRole('textbox', { name: 'Message' });
    await expect(composer).toHaveValue('/slack-sweep');
    await expect(composer).toBeFocused();
    await page.keyboard.type(' Emil');
    await expect(composer).toHaveValue('/slack-sweep Emil');
    expect(mockAside.socketMessages.filter(message => message.op === 'run')).toHaveLength(0);
  });

  test('the 1:1 starter attaches the one-on-one-prep skill as a chip', async ({ page, mockAside }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    mockAside.skills = [{ name: 'one-on-one-prep', path: 'user/one-on-one-prep', description: '1:1 prep' }];
    await openWorkHome(page);
    await page.getByRole('button', { name: '1:1 prep', exact: true }).click();
    await expect(page.getByRole('button', { name: 'Remove one-on-one-prep', exact: true })).toBeVisible();
    await expect(page.getByRole('textbox', { name: 'Message' })).toHaveValue('/one-on-one-prep');
  });

  test('the + sheet shows device uploads and Mac context, and the model button and chat menu open the model picker', async ({ page }, testInfo) => {
    await page.goto(`/c/${SESSION_A}`);
    await expect(page.locator('#composer').getByRole('button', { name: 'Add to message' })).toBeVisible();
    await expect(page.locator('#composer').getByRole('button', { name: /^Model,/ })).toHaveCount(isPhone(testInfo.project.name) ? 1 : 0);
    await page.locator('#composer').getByRole('button', { name: 'Add to message' }).click();
    const attach = page.getByRole('dialog', { name: 'Add to message' });
    for (const name of ['Photos', 'Files', 'Folder', 'All tabs, Mac files & skills']) await expect(attach.getByRole('button', { name, exact: true })).toBeVisible();
    await expect(attach.getByRole('button', { name: 'Camera', exact: true })).toHaveCount(isPhone(testInfo.project.name) ? 1 : 0);
    await expect(attach.getByRole('button', { name: /^Model/ })).toHaveCount(0);
    await expect(attach.getByPlaceholder('Search tabs, files, and skills')).toHaveCount(0);
    await attach.getByRole('button', { name: 'All tabs, Mac files & skills' }).click();
    const picker = page.getByRole('dialog', { name: 'Tabs, Mac files and skills' });
    await expect(picker.getByPlaceholder('Search tabs, files, and skills')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(picker).toHaveCount(0);
    await page.getByRole('button', { name: 'Model, GPT-6.1 Sol · High', exact: true }).click();
    const dialog = page.locator('[data-app-dialog]');
    await expect(dialog.getByRole('heading', { name: 'Models' })).toBeVisible();
    await expect(dialog).toHaveAttribute('data-dialog-variant', isPhone(testInfo.project.name) ? 'sheet' : 'card');
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await page.locator('#header').getByRole('button', { name: 'Session options' }).click();
    await page.getByRole('menuitem', { name: 'Model' }).click();
    await expect(page.locator('[data-app-dialog]').getByRole('heading', { name: 'Models' })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.locator('[data-app-dialog]')).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Model, GPT-6.1 Sol · High', exact: true })).toContainText('GPT-6.1 Sol');
  });

  test('a menu item still works after the phantom pointerdown iOS fires before a tap', async ({ page }) => {
    await page.goto(`/c/${SESSION_A}`);
    await page.locator('#header').getByRole('button', { name: 'Session options' }).click();
    await page.evaluate(() => document.documentElement.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, clientX: -1, clientY: -1 })));
    await page.getByRole('menuitem', { name: 'Model' }).click();
    await expect(page.locator('[data-app-dialog]').getByRole('heading', { name: 'Models' })).toBeVisible();
  });

  test('a new chat uses the model chosen last time', async ({ page }) => {
    await page.addInitScript(() => { localStorage.setItem('asideModel', 'openai-codex/gpt-6-luna'); localStorage.setItem('asideThinkingLevel', 'low'); });
    await page.goto('/');
    await expect(page.getByRole('button', { name: 'Model, GPT-6 Luna · Low', exact: true })).toContainText('GPT-6 Luna');
  });

  test('the drawer header navigates to Home, Settings and Tabs', async ({ page }, testInfo) => {
    test.skip(!isPhone(testInfo.project.name), 'The drawer header nav only exists on phones.');
    await page.goto('/');
    await expect(page.getByRole('navigation', { name: 'App' })).toHaveCount(0);
    await openChats(page);
    const footer = page.getByRole('navigation', { name: 'App' });
    await expect(footer.getByRole('button', { name: /^Chats/ })).toHaveCount(0);
    await expect(footer.getByRole('button', { name: 'Home' })).toBeVisible();
    await footer.getByRole('button', { name: 'Settings' }).click();
    const settings = page.locator('[data-app-dialog][data-dialog-variant="page"]');
    await expect(settings.getByRole('heading', { name: 'Settings' })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(settings).toHaveCount(0);
    await openChats(page);
    await page.getByRole('navigation', { name: 'App' }).getByRole('button', { name: /^Tabs/ }).click();
    await expect(page.getByRole('dialog', { name: 'Browser' })).toBeVisible();
    await page.keyboard.press('Escape');
    await openChats(page);
    await page.getByRole('complementary', { name: 'Conversations' }).getByRole('button', { name: /^Alpha conversation/ }).first().click();
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
  });
});

test.describe('edge cases', () => {
  test('the 1:1 starter falls back to text when the skill is missing', async ({ page, mockAside }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    mockAside.skills = [];
    await openWorkHome(page);
    await page.getByRole('button', { name: '1:1 prep', exact: true }).click();
    await expect(page.getByRole('textbox', { name: 'Message' })).toHaveValue('Use my one-on-one-prep skill. /one-on-one-prep');
  });

  test('tapping the same starter twice does not stack text', async ({ page }) => {
    await openWorkHome(page);
    if (await isPhoneLayout(page)) await page.getByRole('button', { name: /^Action items/ }).click();
    await page.getByRole('button', { name: await isPhoneLayout(page) ? /^Slack to-dos/ : 'Check Slack' }).click();
    await page.getByRole('button', { name: await isPhoneLayout(page) ? /^Slack to-dos/ : 'Check Slack' }).click();
    await expect(page.getByRole('textbox', { name: 'Message' })).toHaveValue('/slack-sweep');
  });

  test('the Daily brief starter falls back to text when the skill is missing', async ({ page, mockAside }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    mockAside.skills = [];
    await openWorkHome(page);
    await page.getByRole('button', { name: 'Daily brief', exact: true }).click();
    await expect(page.getByRole('textbox', { name: 'Message' })).toHaveValue('Use my basal-brief skill. brief me');
  });

  test('a brief socket drop shows no banner, a lasting one does', async ({ page, mockAside }) => {
    await page.goto(`/c/${SESSION_A}`);
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
    const socket = Reflect.get(mockAside, 'socket') as { close: (options?: { code?: number }) => Promise<void> };
    await socket.close({ code: 1006 });
    await expect(page.getByText('Mac disconnected. Reconnecting…')).toHaveCount(0);
    await page.waitForTimeout(2_600);
    await expect(page.getByText('Mac disconnected. Reconnecting…')).toHaveCount(0);
    await page.routeWebSocket('**/ws', ws => { void ws.close({ code: 1006 }); });
    const next = Reflect.get(mockAside, 'socket') as { close: (options?: { code?: number }) => Promise<void> };
    await next.close({ code: 1006 });
    await expect(page.getByText('Mac disconnected. Reconnecting…')).toBeVisible({ timeout: 10_000 });
  });

  test('swiping a chat left reveals Pin, Archive and Delete, and Archive archives it', async ({ page, mockAside }, testInfo) => {
    test.skip(!isPhone(testInfo.project.name), 'Swipe actions are phone-only.');
    await page.goto('/');
    await openChats(page);
    const row = page.locator('[data-swipe-row]').filter({ hasText: 'Charlie conversation' });
    await expect(row).toBeVisible();
    await expect(row.locator('[aria-hidden="true"]').first()).toBeAttached();
    await expect(row.locator('div[aria-hidden="false"]')).toHaveCount(0);
    await row.evaluate(element => {
      const box = element.getBoundingClientRect();
      const point = (x: number) => ({ identifier: 1, target: element, clientX: x, clientY: box.top + box.height / 2 });
      const fire = (type: string, x: number) => {
        const event = new Event(type, { bubbles: true, cancelable: true });
        Object.defineProperty(event, 'touches', { value: type === 'touchend' ? [] : [point(x)] });
        Object.defineProperty(event, 'changedTouches', { value: [point(x)] });
        element.dispatchEvent(event);
      };
      fire('touchstart', box.right - 20);
      for (let step = 1; step <= 10; step += 1) fire('touchmove', box.right - 20 - step * 25);
      fire('touchend', box.right - 270);
    });
    await expect(row.locator('div[aria-hidden="false"]')).toHaveCount(1);
    await expect(row.getByRole('button', { name: 'Pin' })).toBeVisible();
    await expect(row.getByRole('button', { name: 'Delete' })).toBeVisible();
    await row.getByRole('button', { name: 'Archive' }).click();
    await expect.poll(() => mockAside.calls.some(call => call.method === 'POST' && /sessioncharlie03\/archive$/.test(call.path))).toBe(true);
    await expect(page.getByRole('heading', { name: 'Chats', level: 1 })).toBeVisible();
  });

  test('the phone chat opens the browser from the header, with no composer shortcut or floating preview', async ({ page }, testInfo) => {
    test.skip(!isPhone(testInfo.project.name), 'Phone-only.');
    await page.goto(`/c/${SESSION_A}`);
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
    await expect(page.locator('#header').getByRole('button', { name: 'Open browser' })).toBeVisible();
    await page.getByRole('textbox', { name: 'Message' }).focus();
    await expect(page.locator('#composer button[aria-label="Open browser"]')).toHaveCount(0);
    await expect(page.getByRole('button', { name: /Open browser preview/ })).toHaveCount(0);
    await expect(page.getByLabel('Live browser preview')).toHaveCount(0);
  });

  test('a browser tab card closes its tab after confirmation', async ({ page, mockAside }, testInfo) => {
    test.skip(!isPhone(testInfo.project.name), 'Tested on the phone layout.');
    await page.goto('/');
    await openChats(page);
    await page.getByRole('navigation', { name: 'App' }).getByRole('button', { name: /^Tabs/ }).click();
    const browser = page.getByRole('dialog', { name: 'Browser' });
    await browser.locator('[data-browser-tab="tab-docs-001"]').locator('..').getByRole('button', { name: 'Close tab' }).click();
    const confirm = page.locator('[data-app-dialog]').filter({ hasText: 'Close this tab?' });
    await expect(confirm).toBeVisible();
    await confirm.getByRole('button', { name: 'Close tab' }).click();
    await expect.poll(() => mockAside.calls.some(call => call.method === 'DELETE' && call.path.startsWith('/api/tabs/tab-docs-001'))).toBe(true);
    await expect(browser.locator('[data-browser-tab="tab-docs-001"]')).toHaveCount(0);
  });

  test('a tab Aside cannot close stays in the grid with a clear message', async ({ page, mockAside }, testInfo) => {
    test.skip(!isPhone(testInfo.project.name), 'Tested on the phone layout.');
    mockAside.allowConsoleError(/status of 422/);
    await page.route('**/api/tabs/tab-docs-001?*', route => route.request().method() === 'DELETE'
      ? route.fulfill({ status: 422, contentType: 'application/json', body: JSON.stringify({ error: 'tab_not_closable', targetId: 'tab-docs-001' }) })
      : route.fallback());
    await page.goto('/');
    await openChats(page);
    await page.getByRole('navigation', { name: 'App' }).getByRole('button', { name: /^Tabs/ }).click();
    const browser = page.getByRole('dialog', { name: 'Browser' });
    const card = browser.locator('[data-browser-tab="tab-docs-001"]');
    await card.locator('..').getByRole('button', { name: 'Close tab' }).click();
    await page.locator('[data-app-dialog]').filter({ hasText: 'Close this tab?' }).getByRole('button', { name: 'Close tab' }).click();
    await expect(page.getByText('Aside can only close tabs it opened. Close this one on your Mac.')).toBeVisible();
    await expect(card).toBeVisible();
    await expect(browser.getByRole('heading', { name: 'Streaming documentation' })).toHaveCount(0);
  });

  test('pinned chats show as rows with a pin on the phone Chats page', async ({ page }, testInfo) => {
    test.skip(!isPhone(testInfo.project.name), 'The Chats page is phone-only.');
    await page.goto('/');
    await openChats(page);
    const card = page.getByRole('dialog', { name: 'Conversation menu' }).locator('button[data-session-id="sessionalpha01"]');
    await expect(card).toHaveAccessibleName(/Alpha conversation/);
    await expect(card.getByRole('img', { name: 'Pinned' })).toBeVisible();
    await expect(card).not.toContainText('Pinned', { useInnerText: true });
    await card.click();
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
  });

  test('theme mode is one Light, Dark, System control and preview cards pick a theme', async ({ page }) => {
    await page.goto('/settings');
    const settings = page.getByRole('dialog', { name: 'Settings' });
    await settings.getByRole('radiogroup', { name: 'Theme mode' }).getByRole('radio', { name: 'Dark' }).click();
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
    await settings.getByRole('group', { name: 'Dark theme previews' }).getByRole('button', { name: /^Dracula dark theme$/ }).click();
    await expect(settings.getByLabel('Dark theme', { exact: true })).toHaveValue('dracula-dark');
  });

  test('returning after a long time away keeps the open chat', async ({ page }) => {
    await page.clock.install();
    await page.goto(`/c/${SESSION_A}`);
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
    await setVisibility(page, 'hidden');
    await page.clock.fastForward('45:00');
    await setVisibility(page, 'visible');
    await expect(page).toHaveURL(new RegExp(`/c/${SESSION_A}$`));
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
  });

  test('a short trip away keeps the open chat', async ({ page }) => {
    await page.clock.install();
    await page.goto(`/c/${SESSION_A}`);
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
    await setVisibility(page, 'hidden');
    await page.clock.fastForward('01:59');
    await setVisibility(page, 'visible');
    await expect(page).toHaveURL(new RegExp(`/c/${SESSION_A}$`));
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
  });

  test('an unsent draft keeps the chat open after a long time away', async ({ page }) => {
    await page.clock.install();
    await page.goto(`/c/${SESSION_A}`);
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
    await page.getByRole('textbox', { name: 'Message' }).fill('Half-written thought');
    await setVisibility(page, 'hidden');
    await page.clock.fastForward('45:00');
    await setVisibility(page, 'visible');
    await expect(page).toHaveURL(new RegExp(`/c/${SESSION_A}$`));
    await expect(page.getByRole('textbox', { name: 'Message' })).toHaveValue('Half-written thought');
  });

  test('a notification tap after a long time away opens its chat, not a blank one', async ({ page }) => {
    await page.clock.install();
    await page.goto(`/c/${SESSION_A}`);
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
    await setVisibility(page, 'hidden');
    await page.clock.fastForward('40:00');
    await page.evaluate(id => navigator.serviceWorker.dispatchEvent(new MessageEvent('message', { data: { type: 'open-conversation', url: `/c/${id}` } })), SESSION_B);
    await setVisibility(page, 'visible');
    await expect(page).toHaveURL(new RegExp(`/c/${SESSION_B}$`));
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('I am waiting for approval.');
  });

  test('a blank chat reached by the back button stays blank', async ({ page }) => {
    await page.goto(`/c/${SESSION_A}`);
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
    await page.locator('#header').getByRole('button', { name: 'New chat' }).click();
    await expectBlankChat(page);
    await page.goBack();
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
    await page.goForward();
    await expectBlankChat(page);
    expect(await page.evaluate(() => [localStorage.getItem('lastSession'), localStorage.getItem('lastSessionMode')])).toEqual([null, 'new']);
    await page.reload();
    await expectBlankChat(page);
  });

  test('phone controls are at least 44 points and nothing scrolls sideways at 320 px', async ({ page }, testInfo) => {
    test.skip(!isPhone(testInfo.project.name), 'Touch sizing applies to phones.');
    await page.setViewportSize({ width: 320, height: 568 });
    await page.goto(`/c/${SESSION_A}`);
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
    const tooSmall = async () => page.evaluate(() => [...document.querySelectorAll<HTMLElement>('#header button, #composer button, nav[aria-label="App"] button')]
      .filter(element => element.getClientRects().length && getComputedStyle(element).visibility !== 'hidden')
      .map(element => ({ label: element.getAttribute('aria-label') ?? element.textContent?.trim() ?? '', box: element.getBoundingClientRect() }))
      .filter(({ box }) => box.width < 44 || box.height < 44)
      .map(({ label, box }) => `${label} ${Math.round(box.width)}x${Math.round(box.height)}`));
    const overflow = async () => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(await tooSmall()).toEqual([]);
    expect(await overflow()).toBeLessThanOrEqual(0);
    await openChats(page);
    expect(await tooSmall()).toEqual([]);
    expect(await overflow()).toBeLessThanOrEqual(0);
  });
});

test.describe('visual capture', () => {
  test.skip(!process.env.REDESIGN_SHOTS, 'Set REDESIGN_SHOTS=<folder> to save review screenshots.');
  for (const theme of ['light', 'dark'] as const) {
    test(`phone screens in ${theme} mode`, async ({ page, mockAside }, testInfo) => {
      test.skip(!isPhone(testInfo.project.name), 'Captured on the phone project only.');
      const folder = process.env.REDESIGN_SHOTS ?? '';
      const shot = async (name: string) => {
        await expect(page.locator('#boot')).toHaveCount(0);
        await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
        await page.screenshot({ path: `${folder}/${theme}-${name}.png` });
      };
      await page.addInitScript(value => localStorage.setItem('asideTheme', value), theme);
      mockAside.workspace = { status: 'running', summary: 'Checking the release.', agents: [{ id: 'sessionagent001', title: 'Check accessibility', status: 'running' }, { id: 'sessionagent002', title: 'Read the release notes', status: 'completed' }], todos: [{ id: 't1', content: 'Review mobile layout', status: 'completed' }, { id: 't2', content: 'Check browser controls', status: 'in_progress' }], outputs: [] };
      await page.goto('/');
      await expectBlankChat(page);
      await shot('01-start');
      await page.goto(`/c/${SESSION_A}`);
      await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
      await shot('02-chat');
      await page.getByRole('button', { name: /^Model, / }).click();
      await expect(page.locator('[data-app-dialog]').getByRole('heading', { name: 'Models' })).toBeVisible();
      await page.waitForTimeout(400);
      await shot('03-model-sheet');
      await page.keyboard.press('Escape');
      await openChats(page);
      await page.waitForTimeout(400);
      await shot('04-chats');
      await page.getByRole('navigation', { name: 'App' }).getByRole('button', { name: 'Settings' }).click();
      await expect(page.locator('[data-app-dialog]').getByRole('heading', { name: 'Settings' })).toBeVisible();
      await page.waitForTimeout(400);
      await shot('05-settings');
      await page.locator('[data-app-dialog]').getByRole('heading', { name: 'Appearance' }).scrollIntoViewIfNeeded();
      await page.waitForTimeout(300);
      await shot('06-appearance');
      await page.keyboard.press('Escape');
      await page.getByRole('button', { name: 'Open browser', exact: true }).click();
      await expect(page.getByRole('dialog', { name: 'Browser' })).toBeVisible();
      await page.waitForTimeout(600);
      await shot('07-browser');
      await page.keyboard.press('Escape');
      await openChats(page);
      await page.getByRole('complementary', { name: 'Conversations' }).getByRole('button', { name: /^Bravo conversation/ }).first().click();
      await expect(page.getByRole('article', { name: 'Response' })).toContainText('I am waiting for approval.');
      await page.waitForTimeout(400);
      await shot('08-run-status');
      await page.getByRole('textbox', { name: 'Message' }).fill('/');
      await page.waitForTimeout(300);
      await shot('09-slash');
    });
  }
});
