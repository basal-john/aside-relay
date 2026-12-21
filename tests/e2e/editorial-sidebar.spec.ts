import { test, expect, SESSION_A, SESSION_B } from './fixture';

test.describe('Editorial phone drawer', () => {
  test.beforeEach(async ({ isMobile }) => {
    test.skip(!isMobile, 'Editorial folio and quick scopes belong to the phone drawer.');
  });

  for (const [width, height] of [[390, 844], [430, 932]]) {
    test(`offline header clears the Home button at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.routeWebSocket('**/ws', ws => ws.close());
      await page.goto('/');
      await page.getByRole('button', { name: 'Open conversations' }).click();
      const sidebar = page.getByRole('complementary', { name: 'Conversations' });
      const status = sidebar.getByRole('status').filter({ hasText: 'Mac offline' });
      await expect(status).toBeVisible();
      const home = sidebar.getByRole('navigation', { name: 'App' }).getByRole('button', { name: 'Home' });
      const statusBox = (await status.boundingBox())!;
      expect(statusBox.x + statusBox.width).toBeLessThanOrEqual((await home.boundingBox())!.x);
      expect(statusBox.y).toBeGreaterThanOrEqual(await sidebar.getByRole('heading', { name: 'Chats' }).evaluate(el => el.getBoundingClientRect().bottom));
    });
  }

  test('shows one-line previews and two pinned columns, with pinned chats searchable and in Show all', async ({ page, mockAside }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    await page.addInitScript(() => localStorage.setItem('asideTheme', 'dark'));
    const [alpha, bravo, charlie, delta] = mockAside.sessions;
    alpha.preview = 'A pinned conversation preview.';
    bravo.preview = 'A longer message preview that should fit on a single line by truncating the text.';
    charlie.preview = '';
    charlie.lastPrompt = 'Inspect the last prompt when the preview is empty.';
    Object.assign(delta, { isPinned: true, pinned: true });
    mockAside.preferences.sidebarRecentChatLimit = 2;

    await page.goto('/');
    await page.getByRole('button', { name: 'Open conversations' }).click();
    const sidebar = page.getByRole('complementary', { name: 'Conversations' });
    const heading = sidebar.getByRole('heading', { name: 'Chats', level: 1 });
    await expect(heading).toHaveCSS('font-family', /Instrument Serif/);
    await expect(heading).toHaveCSS('font-size', '28px');
    await expect(heading).toHaveCSS('font-weight', '400');

    const folio = sidebar.getByRole('region', { name: 'Pinned conversations' });
    const first = folio.getByRole('button', { name: alpha.title, exact: true });
    const second = folio.getByRole('button', { name: delta.title, exact: true });
    await expect(first.getByText(alpha.preview)).toBeVisible();
    await expect(second).toBeVisible();
    const firstBox = (await first.boundingBox())!;
    const secondBox = (await second.boundingBox())!;
    expect(secondBox.y).toBeCloseTo(firstBox.y, 0);
    expect(secondBox.x).toBeGreaterThan(firstBox.x + firstBox.width);
    await expect(sidebar.getByRole('button', { name: alpha.title, exact: true })).toHaveCount(1);
    await expect(sidebar.getByRole('button', { name: delta.title, exact: true })).toHaveCount(1);
    const preview = sidebar.getByRole('button', { name: bravo.title, exact: true }).getByText(bravo.preview);
    await expect(preview).toBeVisible();
    await expect(preview).toHaveCSS('white-space', 'nowrap');
    await expect(preview).toHaveCSS('text-overflow', 'ellipsis');
    await expect(sidebar.getByRole('button', { name: charlie.title, exact: true }).getByText(charlie.lastPrompt)).toBeVisible();
    expect(await sidebar.evaluate(element => element.scrollWidth - element.clientWidth)).toBe(0);

    await sidebar.getByRole('textbox', { name: 'Search conversations' }).fill('alpha');
    await expect(folio).toHaveCount(0);
    await expect(sidebar.getByRole('button', { name: alpha.title, exact: true })).toHaveCount(1);
    await expect(sidebar.getByRole('button', { name: delta.title, exact: true })).toHaveCount(0);
    await sidebar.getByRole('button', { name: 'Clear search' }).click();
    await expect(folio).toBeVisible();
    await sidebar.getByRole('button', { name: 'Show all', exact: true }).click();
    await expect(folio).toHaveCount(0);
    await expect(sidebar.getByRole('group', { name: 'Conversation scope' })).toHaveCount(0);
    await expect(sidebar.getByRole('button', { name: alpha.title, exact: true })).toHaveCount(1);
    await expect(sidebar.getByRole('button', { name: delta.title, exact: true })).toHaveCount(1);
  });

  test('quick scopes filter live statuses and keep their full touch targets', async ({ page, mockAside }) => {
    const [alpha, bravo, charlie, delta, echo] = mockAside.sessions;
    Object.assign(alpha, { status: 'running', statusLabel: 'Running' });
    Object.assign(charlie, { status: 'waiting', statusLabel: 'Awaiting answer' });
    delta.unread = true;
    Object.assign(echo, { status: 'running', statusLabel: 'Running' });
    mockAside.preferences.sidebarRecentChatLimit = 3;

    await page.goto('/');
    await page.getByRole('button', { name: 'Open conversations' }).click();
    const sidebar = page.getByRole('complementary', { name: 'Conversations' });
    const scope = sidebar.getByRole('group', { name: 'Conversation scope' });
    const all = scope.getByRole('button', { name: 'All', exact: true });
    const needsYou = scope.getByRole('button', { name: 'Needs you' });
    const running = scope.getByRole('button', { name: 'Running' });
    await expect(all).toHaveAttribute('aria-pressed', 'true');
    for (const name of ['All', 'Needs you', 'Running']) {
      const button = scope.getByRole('button', { name, exact: true });
      const box = (await button.boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(44);
      expect(box.width).toBeGreaterThanOrEqual(44);
      await expect(button.getByText(name)).toHaveCSS('height', '30px');
    }

    const session = (title: string) => sidebar.getByRole('button', { name: title, exact: true });
    await expect(session(delta.title)).toBeVisible();
    await expect(session(echo.title)).toHaveCount(0);
    await needsYou.click();
    await expect(needsYou).toHaveAttribute('aria-pressed', 'true');
    await expect(session(bravo.title)).toBeVisible();
    await expect(session(charlie.title)).toBeVisible();
    await expect(session(alpha.title)).toHaveCount(0);
    await expect(session(delta.title)).toHaveCount(0);
    await expect(session(echo.title)).toHaveCount(0);

    await running.click();
    await expect(running).toHaveAttribute('aria-pressed', 'true');
    await expect(sidebar.getByRole('region', { name: 'Pinned conversations' }).getByRole('button', { name: alpha.title, exact: true })).toBeVisible();
    await expect(session(echo.title)).toBeVisible();
    await expect(session(bravo.title)).toHaveCount(0);
    await expect.poll(() => mockAside.socketConnections).toBeGreaterThan(0);
    Object.assign(bravo, { status: 'running', statusLabel: 'Running', suspensionKind: undefined });
    mockAside.emit({ op: 'run.done', sessionId: SESSION_B, runId: 'run-previous' });
    await expect(session(bravo.title)).toBeVisible();

    await all.click();
    await expect(all).toHaveAttribute('aria-pressed', 'true');
    await expect(running).toHaveAttribute('aria-pressed', 'false');
    await expect(session(delta.title)).toBeVisible();
  });

  test('an empty scope still lets you scroll to and open any project', async ({ page, mockAside }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    const items = Array.from({ length: 14 }, (_, index) => ({ id: `project-${index + 1}`, name: `Project ${index + 1}`, archivedAt: null }));
    const lastProject = items.at(-1)!;
    const [alpha] = mockAside.sessions;
    alpha.projectId = lastProject.id;
    await page.route('**/api/native/projects', route => route.fulfill({ json: { items } }));

    await page.goto('/');
    await page.getByRole('button', { name: 'Open conversations' }).click();
    const sidebar = page.getByRole('complementary', { name: 'Conversations' });
    const scope = sidebar.getByRole('group', { name: 'Conversation scope' });
    await scope.getByRole('button', { name: 'Running', exact: true }).click();
    const projects = sidebar.getByRole('navigation', { name: 'Projects' });
    const first = projects.getByRole('button', { name: items[0].name, exact: true });
    const last = projects.getByRole('button', { name: lastProject.name, exact: true });
    await expect(first).toBeInViewport();
    await expect(last).not.toBeInViewport();
    const scrollRegion = projects.locator('..');
    await expect(scrollRegion).toHaveCSS('overflow-y', /auto|scroll/);
    await scrollRegion.evaluate(element => element.scrollTo(0, element.scrollHeight));
    await expect(last).toBeInViewport();
    await expect(sidebar.getByText('No running conversations.', { exact: true })).toBeInViewport();
    await last.click();
    await expect(sidebar.getByRole('button', { name: 'All chats', exact: true })).toBeVisible();
    await expect(sidebar.getByRole('button', { name: alpha.title, exact: true })).toBeVisible();
  });

  test('pinned cards keep keyboard menus and expose reachable swipe actions', async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    await page.goto('/');
    await page.getByRole('button', { name: 'Open conversations' }).click();
    const folio = page.getByRole('region', { name: 'Pinned conversations' });
    const pinnedChat = { name: 'Alpha conversation', exact: true };
    const row = folio.locator('[data-swipe-row]').filter({ has: page.getByRole('button', pinnedChat) });
    const pinned = row.getByRole('button', pinnedChat);
    await pinned.press('Shift+F10');
    const options = page.getByRole('menu', { name: 'Conversation options' });
    await expect(options.getByRole('menuitem', { name: 'Unpin conversation' })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(options).toBeHidden();

    await row.evaluate(element => {
      const box = element.getBoundingClientRect();
      const fire = (type: string, offset: number) => {
        const event = new Event(type, { bubbles: true });
        Object.defineProperty(event, 'touches', { value: type === 'touchend' ? [] : [{ clientX: box.left + offset, clientY: box.top + box.height / 2 }] });
        element.dispatchEvent(event);
      };
      fire('touchstart', box.width - 6);
      fire('touchmove', 6);
      fire('touchend', 6);
    });
    const actions = row.getByRole('button', { name: /^(Unpin|Archive|Delete)$/ });
    await expect(actions).toHaveCount(3);
    for (const action of await actions.all()) {
      const box = (await action.boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(44);
      expect(box.width).toBeGreaterThanOrEqual(44);
    }
    await row.getByRole('button', { name: 'Unpin', exact: true }).click();
    await expect(folio).toHaveCount(0);
    const sidebar = page.getByRole('complementary', { name: 'Conversations' });
    await expect(sidebar.getByRole('button', { name: 'Alpha conversation', exact: true })).toBeVisible();
    await expect(sidebar.locator(`[data-session-id="${SESSION_A}"]`).getByRole('img', { name: 'Pinned' })).toHaveCount(0);
  });
});

for (const [schedule, date, visibleScope] of [
  ['weekday', '2026-11-23T12:00:00', 'work'],
  ['evening', '2026-11-23T20:00:00', 'personal'],
  ['weekend', '2026-11-22T12:00:00', 'personal'],
  ['work-away weekday', '2026-12-21T12:00:00', 'personal'],
] as const) {
  test(`the phone drawer shows ${visibleScope} chats (${schedule})`, async ({ page, mockAside }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.clock.setFixedTime(date);
    const [neutral, work, personal] = mockAside.sessions;
    work.lastPrompt = 'Prep 1:1 with Morgan';
    personal.lastPrompt = 'Check Leo school schedule';
    if (schedule === 'work-away weekday') {
      const awayWindow = { from: '2026-12-18', until: '2027-01-12' };
      mockAside.homeSnapshot.workAwayWindow = awayWindow;
      mockAside.homeSnapshot.workAway = { state: 'away', date: date.slice(0, 10), until: awayWindow.until, headline: 'Away from work', line: '', actions: [] };
      Object.assign(work, { isPinned: true, pinned: true });
      await page.addInitScript(awayWindow => {
        localStorage.setItem('asideRelayPlaybookSet', 'Work');
        localStorage.setItem('asideRelayWorkAwayWindow', JSON.stringify(awayWindow));
      }, awayWindow);
    }
    await page.goto('/');
    await expect(page.getByRole('region', { name: visibleScope === 'work' ? 'Work focus' : 'Personal focus' })).toBeVisible();
    if (schedule === 'work-away weekday') {
      await page.getByRole('button', { name: 'Work', exact: true }).click();
      await expect(page.getByRole('heading', { name: 'Away from work', level: 1 })).toBeVisible();
      await page.getByRole('button', { name: 'Personal', exact: true }).click();
    }
    await page.getByRole('button', { name: 'Open conversations' }).click();
    const drawer = page.getByRole('complementary', { name: 'Conversations' });
    const row = (title: string) => drawer.getByRole('button', { name: title, exact: true });
    const [visible, hidden] = visibleScope === 'work' ? [work, personal] : [personal, work];
    await expect(row(neutral.title)).toBeVisible();
    await expect(row(visible.title)).toBeVisible();
    await expect(row(hidden.title)).toHaveCount(0);
    await expect(drawer.getByText(visibleScope === 'work' ? '1 personal chat hidden' : '1 work chat hidden', { exact: true })).toBeVisible();
    await drawer.getByRole('textbox', { name: 'Search conversations' }).fill(hidden.title);
    await expect(row(hidden.title)).toBeVisible();
  });
}
