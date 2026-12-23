import { test, expect, SESSION_A, SESSION_B } from './fixture';

test.use({ serviceWorkers: 'block' });

async function openConversations(page: import('@playwright/test').Page) {
  const drawerButton = page.getByRole('button', { name: 'Open conversations' });
  if (await drawerButton.isVisible()) await drawerButton.click();
  return page.getByRole('complementary', { name: 'Conversations' });
}

async function openOptions(sidebar: import('@playwright/test').Locator, title: string, exact = false) {
  const button = sidebar.getByRole('button', { name: `Options for ${title}`, exact });
  if (await sidebar.getByRole('navigation', { name: 'App' }).isVisible()) {
    await button.focus();
    await button.press('Enter');
  } else {
    await button.click();
  }
}

test.beforeEach(async ({ page }) => {
  await page.goto(`/c/${SESSION_A}`);
  await expect(page.getByRole('article', { name: 'Response' })).toBeVisible();
});

test('native-only conversation options load pin details from the real details contract', async ({ page, mockAside }) => {
  const title = 'Native-only conversation';
  const id = 'nativeonlysession01';
  mockAside.sessions.unshift({ ...mockAside.sessions[0], id, title, isPinned: true, pinned: true });
  await page.route('**/api/sessions?*', route => {
    const items = mockAside.sessions.filter(session => session.id !== id);
    return route.fulfill({ json: { items, total: items.length, matched: items.length } });
  });
  const sidebar = await openConversations(page);
  await sidebar.getByRole('button', { name: 'Show all', exact: true }).click();
  await openOptions(sidebar, title, true);
  await expect.poll(() => mockAside.calls.some(call => call.path === `/api/sessions/${id}/details`)).toBe(true);
  await expect(page.getByRole('menuitem', { name: 'Unpin conversation', exact: true })).toBeVisible();
});

test('show all sends server-side status and search filters', async ({ page, mockAside }) => {
  const sidebar = await openConversations(page);
  await sidebar.getByRole('button', { name: 'Show all' }).click();
  await sidebar.getByRole('combobox', { name: 'Filter by status' }).selectOption('suspended');
  await expect(sidebar.getByText('Bravo conversation')).toBeVisible();
  await expect(sidebar.getByText('Alpha conversation')).toHaveCount(0);

  await sidebar.getByRole('textbox', { name: 'Search conversations' }).fill('bravo');
  await expect.poll(() => mockAside.calls.some(call => call.path.includes('/api/native/sessions?') && call.path.includes('status=suspended') && call.path.includes('q=bravo'))).toBe(true);
});

test('session menu performs optimistic pin, rename, unread, and archive actions', async ({ page, mockAside }) => {
  const sidebar = await openConversations(page);
  const releasePin = mockAside.holdNextRequest('PATCH', `/api/sessions/${SESSION_B}`);
  await openOptions(sidebar, 'Bravo conversation');
  let menu = page.getByRole('menu', { name: 'Conversation options' });
  await menu.getByRole('menuitem', { name: 'Pin conversation' }).click();
  try {
    await openOptions(sidebar, 'Bravo conversation');
    await expect(page.getByRole('menuitem', { name: 'Unpin conversation' })).toBeVisible();
  } finally { releasePin(); }
  await expect.poll(() => mockAside.calls.some(call => call.method === 'PATCH' && call.path === `/api/sessions/${SESSION_B}` && Reflect.get(call.body as object, 'isPinned') === true)).toBe(true);
  await menu.getByRole('menuitem', { name: 'Unpin conversation' }).press('Tab');
  await expect(menu).toBeHidden();

  await openOptions(sidebar, 'Bravo conversation');
  menu = page.getByRole('menu', { name: 'Conversation options' });
  await menu.getByRole('menuitem', { name: 'Rename' }).click();
  const rename = page.getByRole('dialog', { name: 'Rename conversation' });
  await rename.getByRole('textbox', { name: 'Conversation name' }).fill('Renamed conversation');
  await rename.getByRole('button', { name: 'Save' }).click();
  await expect(sidebar.getByText('Renamed conversation')).toBeVisible();

  const releaseRead = mockAside.holdNextRequest('POST', `/api/native/sessions/${SESSION_B}/read`);
  await openOptions(sidebar, 'Renamed conversation');
  menu = page.getByRole('menu', { name: 'Conversation options' });
  await menu.getByRole('menuitem', { name: 'Mark as read' }).click();
  try {
    await openOptions(sidebar, 'Renamed conversation');
    await expect(page.getByRole('menuitem', { name: 'Mark as unread' })).toBeVisible();
  } finally { releaseRead(); }
  await expect.poll(() => mockAside.calls.some(call => call.path === `/api/native/sessions/${SESSION_B}/read`)).toBe(true);
  await menu.getByRole('menuitem', { name: 'Mark as unread' }).press('Tab');
  await expect(menu).toBeHidden();

  const releaseArchive = mockAside.holdNextRequest('POST', `/api/native/sessions/${SESSION_B}/archive`);
  await openOptions(sidebar, 'Renamed conversation');
  menu = page.getByRole('menu', { name: 'Conversation options' });
  await menu.getByRole('menuitem', { name: 'Archive' }).click();
  try { await expect(sidebar.getByText('Renamed conversation')).toHaveCount(0); }
  finally { releaseArchive(); }
  await expect.poll(() => mockAside.calls.some(call => call.path === `/api/native/sessions/${SESSION_B}/archive`)).toBe(true);
});

test('a delayed old page cannot append after the status filter changes', async ({ page, mockAside }) => {
  for (let index = 0; index < 55; index += 1) mockAside.sessions.push({ ...mockAside.sessions[2], id: `history${String(index).padStart(8, '0')}`, title: `History ${index}`, isPinned: false, pinned: false, mtime: Date.now() / 1000 - 300 - index });
  await page.reload();
  const release = mockAside.holdNextNativePage(50);
  const sidebar = await openConversations(page);
  await sidebar.getByRole('button', { name: 'Show all' }).click();
  await expect(sidebar.getByText('History 0')).toBeVisible();
  const scroller = sidebar.locator('[data-virtuoso-scroller="true"]');
  const showMore = sidebar.getByRole('button', { name: 'Show more' });
  await expect.poll(async () => {
    await scroller.evaluate(element => { element.scrollTop = element.scrollHeight; });
    return showMore.count();
  }).toBe(1);
  await sidebar.getByRole('button', { name: 'Show more' }).click();
  await sidebar.getByRole('combobox', { name: 'Filter by status' }).selectOption('suspended');
  release();

  await expect(sidebar.getByText('Bravo conversation')).toBeVisible();
  await expect(sidebar.getByText('History 50')).toHaveCount(0);
});

test('failed read and archive mutations roll optimistic state back', async ({ page, mockAside }) => {
  mockAside.sessions.find(session => session.id === SESSION_B)!.unread = false;
  mockAside.nativeUnreadOverrides.set(SESSION_B, true);
  await page.reload();
  const sidebar = await openConversations(page);
  await sidebar.getByRole('button', { name: 'Show all' }).click();
  await expect(sidebar.getByText('Bravo conversation')).toBeVisible();
  const releaseRead = mockAside.holdNextRequest('POST', `/api/native/sessions/${SESSION_B}/read`, 503);
  await openOptions(sidebar, 'Bravo conversation');
  await page.getByRole('menuitem', { name: 'Mark as read' }).click();
  await openOptions(sidebar, 'Bravo conversation');
  await expect(page.getByRole('menuitem', { name: 'Mark as unread' })).toBeVisible();
  await page.keyboard.press('Escape');
  const releaseReadRefresh = mockAside.holdNativeRefreshes();
  releaseRead();
  try {
    await expect(page.getByRole('alert')).toContainText("Couldn't update the conversation");
    await openOptions(sidebar, 'Bravo conversation');
    await expect(page.getByRole('menuitem', { name: 'Mark as read' })).toBeVisible();
    await page.keyboard.press('Escape');
  } finally { releaseReadRefresh(); }
  await page.getByRole('button', { name: 'Dismiss notification' }).click();
  await expect(page.getByRole('alert')).toHaveCount(0);

  const releaseArchive = mockAside.holdNextRequest('POST', `/api/native/sessions/${SESSION_B}/archive`, 503);
  await openOptions(sidebar, 'Bravo conversation');
  await page.getByRole('menuitem', { name: 'Archive' }).click();
  await expect(sidebar.getByText('Bravo conversation')).toHaveCount(0);
  const releaseArchiveRefresh = mockAside.holdNativeRefreshes();
  releaseArchive();
  try {
    await expect(page.getByRole('alert')).toContainText("Couldn't update the conversation");
    await expect(sidebar.getByText('Bravo conversation')).toBeVisible();
  } finally { releaseArchiveRefresh(); }
});

test('failed unarchive restores an archived-only row', async ({ page, mockAside }) => {
  mockAside.sessions.find(session => session.id === SESSION_B)!.archived = false;
  mockAside.nativeArchivedOverrides.set(SESSION_B, true);
  await page.reload();
  const sidebar = await openConversations(page);
  await sidebar.getByRole('button', { name: 'Show all' }).click();
  await sidebar.getByRole('button', { name: 'Archive', exact: true }).click();
  await expect(sidebar.getByText('Bravo conversation')).toBeVisible();

  const release = mockAside.holdNextRequest('POST', `/api/native/sessions/${SESSION_B}/unarchive`, 503);
  await openOptions(sidebar, 'Bravo conversation');
  await page.getByRole('menuitem', { name: 'Unarchive' }).click();
  await expect(sidebar.getByText('Bravo conversation')).toHaveCount(0);
  const releaseRefresh = mockAside.holdNativeRefreshes();
  release();
  try {
    await expect(page.getByRole('alert')).toContainText("Couldn't update the conversation");
    await expect(sidebar.getByText('Bravo conversation')).toBeVisible();
  } finally { releaseRefresh(); }
});

test('success toast preserves the dark theme and layout, then dismisses itself', async ({ page }) => {
  await page.evaluate(() => localStorage.setItem('asideTheme', 'dark'));
  await page.reload();
  const sidebar = await openConversations(page);
  const header = page.locator('main[aria-label="Chat"] header').first();
  const before = await header.boundingBox();
  expect(before).not.toBeNull();

  await openOptions(sidebar, 'Bravo conversation');
  await page.getByRole('menuitem', { name: 'Mark as read' }).click();
  const toast = page.getByRole('status').filter({ hasText: 'Marked as read.' });
  await expect(toast).toBeVisible();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  const themeColors = page.locator('meta[name="theme-color"]');
  const readColors = () => themeColors.evaluateAll(elements => [...new Set(elements.map(element => element.getAttribute('content')))]);
  const canvas = await page.locator('html').evaluate(element => getComputedStyle(element).getPropertyValue('--canvas').trim());
  expect(await readColors()).toEqual([canvas]);
  const during = await header.boundingBox();
  expect(during).toEqual(before);
  await expect(toast).toHaveCount(0, { timeout: 4_500 });
  expect(await readColors()).toEqual([canvas]);
  expect(await header.boundingBox()).toEqual(before);
});

test('phone Chats keeps Mac status and Home, Tabs and Settings in the header', async ({ page, isMobile }) => {
  test.skip(!isMobile, 'The header nav belongs to the phone layout.');
  await page.setViewportSize({ width: 320, height: 640 });
  const sidebar = await openConversations(page);
  await expect.poll(async () => Math.round((await page.locator('[data-dialog-surface]').boundingBox())?.x ?? -1)).toBe(0);
  const nav = sidebar.getByRole('navigation', { name: 'App' });
  const names = await nav.getByRole('button').evaluateAll(buttons => buttons.map(button => button.getAttribute('aria-label')));
  expect(names).toEqual(['Home', expect.stringMatching(/^Tabs \d+$/), 'Settings']);
  for (const box of await nav.getByRole('button').evaluateAll(buttons => buttons.map(button => button.getBoundingClientRect().toJSON()))) {
    expect(box.width).toBeGreaterThanOrEqual(44);
    expect(box.height).toBeGreaterThanOrEqual(44);
  }
  const header = (await sidebar.getByRole('heading', { name: 'Chats', level: 1 }).boundingBox())!;
  const newChat = (await sidebar.getByRole('button', { name: 'New chat', exact: true }).boundingBox())!;
  expect(newChat.x + newChat.width).toBeLessThanOrEqual(320);
  expect(header.x).toBeGreaterThanOrEqual(0);
  expect(header.x + header.width).toBeLessThanOrEqual((await nav.boundingBox())!.x);
  await expect(sidebar.getByRole('status').filter({ hasText: /^Mac$/ })).toBeVisible();
  const pin = sidebar.getByRole('region', { name: 'Pinned conversations' }).getByRole('button', { name: 'Alpha conversation', exact: true });
  await expect(pin.getByRole('img', { name: 'Pinned' })).toBeVisible();
  await expect(pin).not.toContainText('Pinned', { useInnerText: true });
  await expect(pin.locator('time')).toBeVisible();
  expect(await sidebar.evaluate(element => element.scrollWidth - element.clientWidth)).toBe(0);
});

test('model picker unifies active controls, editable favorites, All models search/filter, and arrow-key effort', async ({ page, mockAside }) => {
  const items = [
    { id: 'claude-opus-5-6', provider: 'claude-code', name: 'Claude Opus 5.6', thinkingLevels: ['low', 'medium', 'high', 'xhigh', 'max'], supportsFastMode: false },
    { id: 'claude-sonnet-5-6', provider: 'claude-code', name: 'Claude Sonnet 5.6', thinkingLevels: ['low', 'high'], supportsFastMode: false },
    { id: 'claude-fable-5-2', provider: 'claude-code', name: 'Claude Fable 5.2', thinkingLevels: ['low', 'high'], supportsFastMode: true },
    { id: 'gemini-4-neon', provider: 'vertex-AI', name: 'Gemini 4 Neon', thinkingLevels: ['low', 'medium', 'high', 'xhigh'], supportsFastMode: false },
    { id: 'gpt-6.3-astra', provider: 'openai-codex', name: 'GPT-6.3 Astra', thinkingLevels: ['minimal', 'low', 'medium', 'high', 'xhigh', 'max'], supportsFastMode: true },
    { id: 'gpt-6.2-sol', provider: 'openai-codex', name: 'GPT-6.2 Sol', thinkingLevels: ['low', 'medium', 'high'], supportsFastMode: true },
    { id: 'gpt-6.1-sol', provider: 'openai-codex', name: 'GPT-6.1 Sol', thinkingLevels: ['low', 'high'], supportsFastMode: true },
    { id: 'gemini-3-flash-preview', provider: 'google', name: 'Gemini 3 Flash Preview', thinkingLevels: ['low', 'high'], supportsFastMode: false },
  ];
  await page.route('**/api/models?session_id=' + SESSION_A, route => route.fulfill({ json: {
    items,
    removed: ['gpt-6.1-sol'],
    current: { provider: 'claude-code', modelId: 'claude-opus-5-6', thinkingLevel: 'low', fastMode: false },
  } }));
  await page.setViewportSize({ width: 320, height: 640 });
  await page.reload();
  await page.getByRole('button', { name: /Model, Claude Opus 5\.6/ }).click();
  const models = page.getByRole('dialog', { name: 'Models' });

  // Active model card shows active model, clean provider label, effort radiogroup, and hides Fast mode when unsupported.
  const activeCard = models.getByRole('region', { name: 'Active model' });
  await expect(activeCard).toContainText('Claude Opus 5.6');
  await expect(activeCard).toContainText('Claude Code');
  await expect(activeCard.getByRole('switch', { name: 'Fast mode' })).toHaveCount(0);

  // Favorites seeded in priority order with clean provider subtitles.
  const favorites = models.getByRole('region', { name: 'Favorites' });
  await expect(favorites.getByRole('button', { name: /Claude Opus 5\.6/ })).toHaveAttribute('aria-pressed', 'true');
  await expect(favorites.getByRole('button', { name: /Gemini 4 Neon/ })).toContainText('Vertex AI');
  await expect(favorites.getByRole('button', { name: /GPT-6\.3 Astra/ })).toContainText('OpenAI Codex');
  await expect(favorites.getByRole('button', { name: /GPT-6\.2 Sol/ })).toContainText('OpenAI Codex');

  // Arrow-key navigation on Reasoning effort respects in-flight lock and keeps focus.
  const effort = models.getByRole('radiogroup', { name: 'Reasoning effort' });
  const low = effort.getByRole('radio', { name: 'Low' });
  const med = effort.getByRole('radio', { name: 'Med' });
  await expect(low).toHaveAttribute('tabindex', '0');
  const release = mockAside.holdNextRequest('PUT', `/api/sessions/${SESSION_A}/model`);
  try {
    await low.press('ArrowRight');
    await expect(med).toHaveAttribute('aria-disabled', 'true');
    await expect(med).toBeFocused();
  } finally { release(); }
  await expect(med).toBeEnabled();
  await expect(med).toBeChecked();
  await med.press('ArrowLeft');
  await expect(low).toBeChecked();

  // Tapping a fast-capable favorite stays open, shows Fast mode switch, and remembers effort + Fast mode.
  await favorites.getByRole('button', { name: /GPT-6\.3 Astra/ }).click();
  await expect(models).toBeVisible();
  await expect(activeCard).toContainText('GPT-6.3 Astra');
  const fastSwitch = activeCard.getByRole('switch', { name: 'Fast mode' });
  await expect(fastSwitch).toBeVisible();
  await expect(fastSwitch).toHaveAttribute('aria-checked', 'false');
  await fastSwitch.click();
  await expect(fastSwitch).toHaveAttribute('aria-checked', 'true');
  await effort.getByRole('radio', { name: 'X-High' }).click();
  await expect(activeCard).toContainText('Extra high');
  await expect(favorites.getByRole('button', { name: /GPT-6\.3 Astra/ })).toContainText('OpenAI Codex · Fast');
  await expect(favorites.getByRole('button', { name: /GPT-6\.3 Astra/ })).toContainText('X-High');

  // Switching away and back restores GPT-6.3 Astra's remembered X-High + Fast mode.
  await favorites.getByRole('button', { name: /Claude Opus 5\.6/ }).click();
  await expect(activeCard.getByRole('switch', { name: 'Fast mode' })).toHaveCount(0);
  await favorites.getByRole('button', { name: /GPT-6\.3 Astra/ }).click();
  await expect(activeCard.getByRole('switch', { name: 'Fast mode' })).toHaveAttribute('aria-checked', 'true');
  await expect(effort.getByRole('radio', { name: 'X-High' })).toBeChecked();

  // Edit mode reorders and removes favorites cleanly.
  await favorites.getByRole('button', { name: 'Edit', exact: true }).click();
  await favorites.getByRole('button', { name: 'Move Gemini 4 Neon up' }).click();
  await favorites.getByRole('button', { name: 'Remove GPT-6.2 Sol from favorites' }).click();
  await favorites.getByRole('button', { name: 'Done', exact: true }).click();
  await expect(favorites.getByRole('button', { name: /GPT-6\.2 Sol/ })).toHaveCount(0);

  // Zero horizontal overflow on main sheet at 320px.
  expect(await models.evaluate(element => element.scrollWidth - element.clientWidth)).toBe(0);

  // Dedicated All models sub-view: provider chips, collapsed legacy/removed, 1-tap star, and search.
  await models.getByRole('button', { name: /All models/ }).click();
  const allView = page.getByRole('dialog', { name: 'All models' });
  await expect(allView).toBeVisible();
  await expect(allView.getByRole('button', { name: 'Claude Fable 5.2' })).toHaveCount(0);
  await expect(allView.getByRole('button', { name: /Show older, preview & hidden models \(3\)/ })).toBeVisible();

  // Starring Claude Sonnet 5.6 adds it to Favorites without changing the active model.
  await allView.getByRole('button', { name: 'Add Claude Sonnet 5.6 to favorites' }).click();
  await expect(allView.getByRole('button', { name: 'Remove Claude Sonnet 5.6 from favorites' })).toHaveAttribute('aria-pressed', 'true');

  // Filtering by provider chip shows only that provider.
  await allView.getByRole('group', { name: 'Filter by provider' }).getByRole('button', { name: 'Claude Code' }).click();
  await expect(allView.getByRole('button', { name: /^Claude Sonnet 5\.6/ })).toBeVisible();
  await expect(allView.getByRole('button', { name: /^Gemini 4 Neon/ })).toHaveCount(0);
  await allView.getByRole('group', { name: 'Filter by provider' }).getByRole('button', { name: 'All' }).click();

  // Searching reaches removed/preview models directly.
  const search = allView.getByRole('searchbox', { name: 'Search models or providers' });
  await search.fill('preview');
  await expect(allView.getByRole('button', { name: /^Gemini 3 Flash Preview/ })).toBeVisible();
  await allView.getByRole('button', { name: 'Clear search' }).click();

  // Expanding older/preview/removed reveals hidden models.
  await allView.getByRole('button', { name: /Show older, preview & hidden models \(3\)/ }).click();
  await expect(allView.getByRole('button', { name: /^GPT-6\.1 Sol/ })).toBeVisible();

  expect(await allView.evaluate(element => element.scrollWidth - element.clientWidth)).toBe(0);

  // Navigating back shows starred Claude Sonnet 5.6 in Favorites and GPT-6.3 Astra still active.
  await allView.getByRole('button', { name: 'Models', exact: true }).click();
  await expect(models.getByRole('region', { name: 'Active model' })).toContainText('GPT-6.3 Astra');
  await expect(models.getByRole('region', { name: 'Favorites' }).getByRole('button', { name: /Claude Sonnet 5\.6/ })).toBeVisible();
  await models.getByRole('button', { name: 'Done', exact: true }).click();
  await expect(models).toHaveCount(0);
});
