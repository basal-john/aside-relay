import { test, expect, BROWSER_TAB_TITLE, SESSION_A, SESSION_B } from './fixture';

for (const [width, height] of [[320, 844], [375, 667], [390, 844], [430, 932]]) {
  test(`mobile Home and drawer fit ${width}x${height}`, async ({ page, mockAside }, testInfo) => {
    test.skip(testInfo.project.name !== 'mobile-webkit', 'Mobile WebKit layout');
    await page.setViewportSize({ width, height });
    mockAside.sessions[1].lastPrompt = 'Prep 1:1 with Morgan';
    mockAside.sessions[0].status = 'running';
    Object.assign(mockAside.sessions[2], { status: 'errored', statusLabel: 'Task failed', unread: true });
    await page.route('**/api/usage?*', route => route.fulfill({ json: {
      providerId: 'openai-codex', state: 'ok', windows: [{ kind: 'five_hour', label: '5h', usedPercent: 42 }],
    } }));
    await page.addInitScript(() => {
      window.__ASIDE_NATIVE_IOS__ = true;
      localStorage.setItem('asideRelayPlaybookSet', 'Work');
    });
    await page.goto('/');
    const dock = page.getByRole('navigation', { name: 'App' });
    await expect(page.getByRole('region', { name: 'Live Mac tabs' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Attach ' + BROWSER_TAB_TITLE })).toHaveCount(0);
    await expect(dock).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Open conversations' })).toBeVisible();
    expect(mockAside.calls.filter(call => call.path.startsWith('/api/tabs')).map(call => call.path)).not.toContain('/api/tabs');
    for (const theme of ['dark', 'light']) {
      if (theme === 'light') {
        await page.evaluate(() => localStorage.setItem('asideTheme', 'light'));
        await page.reload();
      }
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
      await expect(page.locator('#composer').getByRole('button', { name: 'Usage, 42% 5h' })).toBeVisible();
      await expect(dock).toHaveCount(0);
      const greeting = page.getByRole('heading', { name: /Tuesday,? 15 December.*Make a plan/, level: 1 });
      await expect(greeting).toBeInViewport();
      expect(await greeting.evaluate(el => getComputedStyle(el).fontFamily)).toContain('-apple-system');
      expect(await page.locator('.hr-home').innerText()).not.toMatch(/PR queue|PR review|pr-review-sweep|core-lib#|REVIEW_REQUIRED|Done today|Today's log|Day progress|\bSweep\b|Gmail watch|Live skills/i);
      await expect(page.getByRole('region', { name: 'Work focus' }).getByRole('heading', { name: /1:1 prep/i })).toHaveCount(0);
      await expect(page.getByRole('button', { name: /^Needs you/ })).toBeVisible();
      const headerBox = (await page.locator('#header').boundingBox())!;
      expect(headerBox.height).toBeLessThanOrEqual(56);
      const draftFontSize = await page.locator('#draft').evaluate(el => parseFloat(getComputedStyle(el).fontSize));
      expect(draftFontSize).toBeGreaterThanOrEqual(16);
      const work = page.getByRole('button', { name: 'Work', exact: true });
      expect(await work.evaluate(button => {
        const box = button.getBoundingClientRect();
        return button.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
      })).toBe(true);
      const composer = (await page.locator('#composer form').boundingBox())!;
      expect(composer.y + composer.height).toBeLessThanOrEqual(height);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    }
    await page.getByRole('button', { name: 'Work', exact: true }).click();
    await page.reload();
    await expect(page.getByRole('button', { name: 'Work', exact: true })).toHaveAttribute('aria-pressed', 'true');
    await page.getByRole('button', { name: 'Open conversations' }).click();
    const drawer = page.getByRole('dialog', { name: 'Conversation menu' });
    await expect(drawer.getByRole('navigation', { name: 'App' })).toBeVisible();
    await expect(drawer.getByRole('img', { name: 'Task failed' }).locator('svg')).toBeVisible();
    const row = drawer.locator('[data-swipe-row]').first();
    await expect(row.locator(':scope > div').first()).toHaveCSS('visibility', 'hidden');
    await drawer.getByRole('button', { name: /^Tabs/ }).click();
    const browser = page.getByRole('dialog', { name: 'Browser', exact: true });
    await expect(browser.getByText('EXAMPLE.COM')).toBeVisible();
    await browser.getByRole('button', { name: 'Settings', exact: true }).click();
    const settings = page.getByRole('dialog', { name: 'Settings', exact: true });
    await settings.getByRole('button', { name: /^Chats/ }).click();
    await expect(page.getByRole('dialog', { name: 'Conversation menu' })).toBeVisible();
    await page.getByRole('dialog', { name: 'Conversation menu' }).getByRole('button', { name: 'Home', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Conversation menu' })).toHaveCount(0);
    await expect(dock).toHaveCount(0);
    await page.getByRole('button', { name: /^Action items/ }).click();
    await page.getByRole('button', { name: /Bravo conversation/ }).click();
    await expect(page).toHaveURL(new RegExp(SESSION_B + '$'));
    await expect(dock).toHaveCount(0);
    await expect(page.locator('#composer').getByRole('button', { name: /^Model,/ })).toBeVisible();
    await page.locator('#header').getByRole('button', { name: /Session options/ }).click();
    await page.getByRole('menuitem', { name: 'Change model' }).click();
    await expect(page.getByRole('heading', { name: 'Models' })).toBeVisible();
    expect(mockAside.socketMessages.filter(message => message.op === 'run')).toHaveLength(0);
  });
}

test('Home keeps /api/tabs idle until the drawer opens', async ({ page, mockAside }, testInfo) => {
  test.skip(testInfo.project.name !== 'mobile-webkit', 'Mobile Home polling');
  await page.clock.install();
  await page.goto('/');
  await expect(page.getByRole('button', { name: 'Open conversations' })).toBeVisible();
  const requests = () => mockAside.calls.filter(call => call.path.split('?')[0] === '/api/tabs').map(call => call.path);
  expect(requests()).toEqual([]);
  await page.clock.fastForward(10_000);
  expect(requests()).toEqual([]);
  await page.getByRole('button', { name: 'Open conversations' }).click();
  const drawer = page.getByRole('dialog', { name: 'Conversation menu' });
  await expect(drawer.getByRole('navigation', { name: 'App' })).toBeVisible();
  await expect.poll(() => requests().filter(path => path === '/api/tabs').length).toBeGreaterThan(0);
  const before = requests().filter(path => path === '/api/tabs').length;
  await drawer.getByRole('button', { name: 'Settings' }).click();
  const settings = page.getByRole('dialog', { name: 'Settings', exact: true });
  await expect(settings).toBeVisible();
  const healthRequestCount = () => mockAside.calls.filter(call => call.path === '/api/health').length;
  const checks = healthRequestCount();
  await page.clock.fastForward(10_000);
  await expect.poll(healthRequestCount).toBeGreaterThan(checks);
  expect(requests().filter(path => path === '/api/tabs').length).toBe(before);
  await settings.getByRole('button', { name: 'Home', exact: true }).click();
  await expect(settings).toHaveCount(0);
  await page.clock.fastForward(5_100);
  expect(requests().filter(path => path === '/api/tabs').length).toBe(before);
});

for (const [width, height] of [[393, 852], [440, 956]]) {
  test(`Home stays unclipped and Tabs and Settings fill ${width}x${height} after safe-area insets settle`, async ({ page, mockAside }, testInfo) => {
    test.skip(testInfo.project.name !== 'mobile-webkit', 'Mobile safe-area & drawer geometry');
    const safeTop = 59;
    mockAside.sessions[0].status = 'running';
    await page.setViewportSize({ width, height });
    await page.addInitScript(() => { window.__ASIDE_NATIVE_IOS__ = true; });
    await page.goto('/');
    const openChats = page.getByRole('button', { name: 'Open conversations' });
    await expect(openChats).toBeVisible();
    await page.evaluate(top => {
      document.documentElement.style.setProperty('--safe-top', `${top}px`);
      document.documentElement.style.setProperty('--safe-bottom', '34px');
    }, safeTop);
    await expect.poll(async () => page.evaluate(() => {
      const header = document.getElementById('header')!.getBoundingClientRect();
      const composer = document.getElementById('composer')!.getBoundingClientRect();
      const greeting = document.querySelector('.home-greeting')!.getBoundingClientRect();
      const home = document.querySelector('.command-home')!.getBoundingClientRect();
      return greeting.top >= header.bottom && home.bottom <= composer.top + 1;
    })).toBe(true);

    await openChats.click();
    const drawerSurface = page.getByRole('dialog', { name: 'Conversation menu' }).locator('[data-dialog-surface]');
    await expect(drawerSurface).toBeVisible();
    expect((await drawerSurface.boundingBox())!.width).toBeLessThanOrEqual(360);

    await drawerSurface.getByRole('button', { name: /^Tabs/ }).click();
    const tabsSurface = page.getByRole('dialog', { name: 'Browser', exact: true }).locator('[data-dialog-surface]');
    const settings = page.locator('[data-app-dialog][data-dialog-variant="page"]');
    for (const [surface, title, closeLabel] of [[tabsSurface, 'Tabs', 'Close browser'], [settings, 'Settings', 'Close']] as const) {
      const heading = surface.getByRole('heading', { name: title, exact: true });
      const close = surface.getByRole('button', { name: closeLabel, exact: true });
      await expect.poll(async () => {
        const box = await surface.boundingBox();
        return box && { x: box.x, y: box.y, width: Math.round(box.width), height: Math.round(box.height) };
      }, { message: `${title} fills the viewport` }).toEqual({ x: 0, y: 0, width, height });
      await expect(heading).toBeInViewport({ ratio: 1 });
      await expect(surface.getByRole('status').filter({ hasText: /^Mac$/ })).toBeVisible();
      await expect(close.locator('svg.lucide-x')).toBeVisible();
      await expect(close).toBeInViewport({ ratio: 1 });
      const titleBox = (await heading.boundingBox())!;
      const closeBox = (await close.boundingBox())!;
      expect(closeBox.width).toBeGreaterThanOrEqual(44);
      expect(closeBox.height).toBeGreaterThanOrEqual(44);
      expect(titleBox.y).toBeGreaterThanOrEqual(safeTop);
      expect(closeBox.y).toBeGreaterThanOrEqual(safeTop);
      expect(titleBox.x).toBeLessThan(closeBox.x);
      const titleCenterY = titleBox.y + titleBox.height / 2;
      expect(titleCenterY).toBeGreaterThanOrEqual(closeBox.y);
      expect(titleCenterY).toBeLessThanOrEqual(closeBox.y + closeBox.height);
      if (title === 'Tabs') await tabsSurface.getByRole('button', { name: 'Settings', exact: true }).click();
    }

    const bodyBox = (await settings.locator('[data-app-dialog-body]').boundingBox())!;
    const dockBox = (await settings.getByRole('navigation', { name: 'App' }).boundingBox())!;
    expect(bodyBox.y + bodyBox.height).toBeLessThanOrEqual(dockBox.y);

    await settings.evaluate((element, startX) => {
      const fire = (type: string, x: number) => {
        const event = new Event(type, { bubbles: true, cancelable: true });
        const touch = { identifier: 1, clientX: x, clientY: 260 };
        Object.defineProperty(event, 'touches', { value: type === 'touchend' ? [] : [touch] });
        Object.defineProperty(event, 'changedTouches', { value: [touch] });
        element.dispatchEvent(event);
      };
      fire('touchstart', startX);
      fire('touchmove', startX - 40);
      fire('touchmove', startX - 80);
      fire('touchend', startX - 80);
    }, width - 13);
    await expect(settings).toHaveCount(0);
    await expect(openChats).toBeVisible();
  });
}

test('a chat opened with tab context uses the first prompt text as its fallback title', async ({ page, mockAside }) => {
  mockAside.sessions[0].title = 'Conversation';
  mockAside.messages.get(SESSION_A)![0].blocks = [{ type: 'text', text: '[@tab "Notes"](https://example.test/notes)\n\nSummarize the meeting' }];
  await page.goto('/c/' + SESSION_A);
  await expect(page.locator('#header').getByRole('heading', { name: 'Summarize the meeting' })).toBeAttached();
});

for (const motion of ['no-preference', 'reduce'] as const) {
  test(`a partial swipe settles with the tray fully hidden under ${motion} motion`, async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== 'mobile-webkit', 'Touch drawer');
    await page.emulateMedia({ reducedMotion: motion });
    await page.goto('/');
    await page.getByRole('button', { name: 'Open conversations' }).click();
    const row = page.locator('[data-swipe-row]').filter({ hasText: 'Charlie conversation' });
    const tray = row.locator(':scope > div').first();
    await expect(tray).toHaveCSS('visibility', 'hidden');
    const closingVisibility = await row.evaluate(async element => {
      const fire = (type: string, x: number) => {
        const event = new Event(type, { bubbles: true });
        Object.defineProperty(event, 'touches', { value: type === 'touchend' ? [] : [{ clientX: x, clientY: 100 }] });
        element.dispatchEvent(event);
      };
      const nextFrame = () => new Promise(resolve => requestAnimationFrame(resolve));
      fire('touchstart', 180);
      fire('touchmove', 136);
      await nextFrame();
      await nextFrame();
      fire('touchend', 136);
      await Promise.resolve();
      return getComputedStyle(element.firstElementChild!).visibility;
    });
    if (motion === 'no-preference') expect(closingVisibility).toBe('visible');
    await expect(tray).toHaveCSS('visibility', 'hidden');
    await expect(tray).toHaveCSS('opacity', '0');
    await expect(tray).toHaveCSS('pointer-events', 'none');
  });
}

test('the phone drawer lists projects, shows status only when it means something, and dims the chat behind it', async ({ page, mockAside }, testInfo) => {
  test.skip(testInfo.project.name !== 'mobile-webkit', 'Phone drawer layout');
  await page.setViewportSize({ width: 390, height: 844 });
  mockAside.sessions[0].status = 'running';
  Object.assign(mockAside.sessions[1], { unread: true, status: 'idle', statusLabel: 'Completed', suspensionKind: undefined });
  await page.addInitScript(() => localStorage.setItem('asideTheme', 'dark'));
  await page.goto('/');
  await page.getByRole('button', { name: 'Open conversations' }).click();
  const drawer = page.getByRole('dialog', { name: 'Conversation menu' });
  const surface = drawer.locator('[data-dialog-surface]');
  expect(Math.round((await surface.boundingBox())!.width)).toBeLessThanOrEqual(Math.round(390 * .84));
  const scrim = await drawer.locator('[data-overlay-backdrop]').evaluate(element => getComputedStyle(element).backgroundColor);
  expect(Number(scrim.match(/[\d.]+(?=\)$)/)?.[0])).toBeGreaterThanOrEqual(.7);

  const projects = drawer.getByRole('navigation', { name: 'Projects' });
  const toggle = projects.getByRole('button', { name: /^Projects/ });
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  const project = projects.getByRole('button', { name: 'Project One' });
  const projectBox = (await project.boundingBox())!;
  expect(projectBox.height).toBeGreaterThanOrEqual(44);
  expect(projectBox.x + projectBox.width).toBeLessThanOrEqual((await surface.boundingBox())!.width);
  await toggle.click();
  await expect(project).toBeHidden();
  await page.reload();
  await page.getByRole('button', { name: 'Open conversations' }).click();
  await expect(drawer.getByRole('navigation', { name: 'Projects' }).getByRole('button', { name: /^Projects/ })).toHaveAttribute('aria-expanded', 'false');
  await drawer.getByRole('navigation', { name: 'Projects' }).getByRole('button', { name: /^Projects/ }).click();
  await drawer.getByRole('navigation', { name: 'Projects' }).getByRole('button', { name: 'Project One' }).click();
  await expect(drawer.getByRole('button', { name: 'All chats' })).toBeVisible();

  await drawer.getByRole('button', { name: 'All chats' }).click();
  await expect(drawer.getByRole('img', { name: 'Running' })).toHaveCount(1);
  await expect(drawer.getByRole('img', { name: 'Unread' })).toHaveCount(1);
  await expect(drawer.getByRole('img', { name: 'Idle' })).toHaveCount(0);
  await expect(drawer.locator('.status-ring')).toHaveCount(0);
  await expect(drawer.getByRole('button', { name: 'New incognito chat' })).toHaveCount(1);
  expect(await surface.evaluate(element => element.scrollWidth - element.clientWidth)).toBe(0);

  await drawer.getByRole('navigation', { name: 'App' }).getByRole('button', { name: 'Settings' }).click();
  const dock = page.getByRole('dialog', { name: 'Settings', exact: true }).getByRole('navigation', { name: 'App' });
  await expect(dock).not.toContainText(/\b0\b/);
});
