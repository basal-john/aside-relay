import { BROWSER_TAB_TITLE, test, expect, SESSION_A, minimizeBrowserPreview } from './fixture';

test.use({ serviceWorkers: 'block' });

test('subagent approval omits always-allow and resolves optimistically', async ({ page, mockAside }) => {
  mockAside.workspace = {
    status: 'suspended', summary: 'Waiting for permission.', agents: [], todos: [], outputs: [],
    suspension: { kind: 'permission-approval', toolCallId: 'tool-approval-1', title: 'Approval needed', request: { message: 'Allow browser access?', source: { taskId: 'subagent-task-1' } } },
  };
  await page.goto(`/c/${SESSION_A}`);
  await page.getByRole('button', { name: /^Approval needed\b/ }).click();
  const dialog = page.getByRole('dialog', { name: 'Approval needed' });
  await expect(dialog.getByText('Do not ask again')).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Allow' }).click();
  await expect(dialog).toBeHidden();
  expect(mockAside.calls.some(call => call.path.endsWith('/command') && Reflect.get(call.body as object, 'command') === 'resolve-suspension' && Reflect.get(Reflect.get(call.body as object, 'response') as object, 'always') === false)).toBe(true);
});

test('browser preview supports keyboard movement, minimize, restore, expand, and close', async ({ page }) => {
  test.skip(test.info().project.name === 'mobile-webkit', 'Phones have no floating browser preview in the chat.');
  await page.goto(`/c/${SESSION_A}`);
  const preview = page.getByRole('region', { name: 'Browser preview' });
  await expect(preview).toBeVisible();
  async function stablePreviewBox() {
    let previous: Awaited<ReturnType<typeof preview.boundingBox>>;
    let current: Awaited<ReturnType<typeof preview.boundingBox>>;
    await expect.poll(async () => {
      current = await preview.boundingBox();
      const isStable = !!current && !!previous && Math.abs(current.x - previous.x) < .5 && Math.abs(current.y - previous.y) < .5 && Math.abs(current.width - previous.width) < .5;
      previous = current;
      return isStable;
    }).toBe(true);
    return current!;
  }
  const initial = await stablePreviewBox();
  const handle = page.getByRole('button', { name: `Open browser preview: ${BROWSER_TAB_TITLE}` });
  await handle.focus();
  await handle.press('ArrowLeft');
  await expect.poll(() => page.evaluate(() => localStorage.getItem('asideBrowserPreviewPosition'))).not.toBeNull();
  const moved = await stablePreviewBox();
  expect(Math.round(moved.x - initial.x)).toBe(-20);
  await page.reload();
  await expect(preview).toBeVisible();
  const restored = await stablePreviewBox();
  expect({ x: Math.round(restored.x - moved.x), y: Math.round(restored.y - moved.y) }).toEqual({ x: 0, y: 0 });
  await minimizeBrowserPreview(page);
  await expect(page.getByRole('button', { name: 'Expand browser preview' })).toHaveCount(0);
  await page.getByRole('button', { name: 'Restore browser preview' }).click();
  await page.getByRole('button', { name: 'Expand browser preview' }).click();
  const browser = page.getByRole('dialog', { name: 'Browser' });
  await expect(browser).toBeVisible();
  await browser.getByRole('button', { name: 'Close browser', exact: true }).click();
  await page.getByRole('button', { name: 'Close browser preview', exact: true }).click();
  await expect(preview).toHaveCount(0);
});

test('files menu opens a real artifact preview and settings theme persists', async ({ page }) => {
  await page.goto(`/c/${SESSION_A}`);
  await minimizeBrowserPreview(page);
  const drawerButton = page.getByRole('button', { name: 'Open conversations' });
  if (await drawerButton.isVisible()) await drawerButton.click();
  const sidebar = page.getByRole('complementary', { name: 'Conversations' });
  const optionsButton = sidebar.getByRole('button', { name: 'Options for Alpha conversation' });
  if (await optionsButton.evaluate(element => getComputedStyle(element).pointerEvents === 'none')) {
    await optionsButton.focus();
    await optionsButton.press('Enter');
  } else {
    await optionsButton.click();
  }
  await page.getByRole('menuitem', { name: 'Files & outputs' }).click();
  const files = page.getByRole('dialog', { name: 'Files' });
  await expect(files.getByText('result.txt', { exact: true })).toBeVisible();
  await expect(files.getByRole('group', { name: 'Output files' })).toHaveCount(0);
  await expect(files).toContainText('E2E file content');
  await expect(files.getByRole('link', { name: 'Download' })).toHaveAttribute('download', 'result.txt');
  await files.getByRole('button', { name: 'Close files', exact: true }).click();
  await expect(files).toBeHidden();

  if (await drawerButton.isVisible()) await drawerButton.click();
  await page.getByRole('button', { name: /Settings/ }).click();
  const settings = page.getByRole('dialog', { name: 'Settings' });
  const darkMode = settings.getByRole('radiogroup', { name: 'Theme mode' }).getByRole('radio', { name: 'Dark' });
  await darkMode.click();
  await expect(darkMode).toHaveAttribute('aria-checked', 'true');
  await expect.poll(() => page.evaluate(() => localStorage.getItem('asideTheme'))).toBe('dark');
});

test('a single output chip opens its preview directly on a narrow phone', async ({ page, mockAside }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  mockAside.workspace = {
    status: 'idle', summary: '', outputs: ['result.txt'],
    todos: [{ id: 'todo1', content: 'Review', status: 'completed' }],
    children: [{ id: 'agentreview01', title: 'Review', status: 'completed' }],
  };
  await page.goto(`/c/${SESSION_A}`);
  const workspace = page.getByRole('complementary', { name: 'Session workspace' });
  await expect(workspace.getByText('1 agent', { exact: true })).toBeVisible();
  await expect(workspace.getByText('1/1 task', { exact: true })).toBeVisible();
  await workspace.getByRole('button', { name: '1 output' }).click();
  const files = page.getByRole('dialog', { name: 'Files' });
  await expect(files).toContainText('E2E file content');
  await expect(files.getByText('Select a file to preview it.')).toHaveCount(0);
  expect(await files.evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0);
  await files.getByRole('button', { name: 'Close files', exact: true }).click();
  await expect(files).toBeHidden();
});

test('multiple outputs auto-preview the first and allow switching files', async ({ page }) => {
  const names = ['notes.txt', 'report.csv'];
  await page.route('**/artifacts', route => route.fulfill({ json: { items: names.map((name, i) => ({
    name, path: name, absolutePath: '/tmp/' + name, bytes: 42, mtime: Date.now(), kind: i ? 'csv' : 'text',
  })) } }));
  await page.route('**/artifact-preview?*', route => route.fulfill({ json: {
    content: route.request().url().endsWith('report.csv') ? 'name,count\noutputs,2' : 'First output preview',
  } }));
  await page.goto(`/files?session=${SESSION_A}`);
  const files = page.getByRole('dialog', { name: 'Files' });
  const list = files.getByRole('group', { name: 'Output files' });
  await expect(list.getByRole('button', { name: /notes.txt/ })).toHaveAttribute('aria-current', 'true');
  await expect(files.getByText('First output preview')).toBeVisible();
  await list.getByRole('button', { name: /report.csv/ }).click();
  await expect(files.getByRole('cell', { name: 'outputs' })).toBeVisible();
  await expect(files.getByRole('link', { name: 'Download' })).toHaveAttribute('download', 'report.csv');
});

test('Add sheet attaches a live Mac tab with one tap and keeps the full picker available', async ({ page, mockAside }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  mockAside.tabs.push(...[2, 3, 4].map(n => ({ ...mockAside.tabs[0], targetId: 'tab-' + n, title: 'Tab ' + n })));
  await page.goto(`/c/${SESSION_A}`);
  const add = page.getByRole('button', { name: 'Add to message' });
  const sheet = page.getByRole('dialog', { name: 'Add to message' });
  await add.click();
  const live = sheet.getByRole('region', { name: 'Live from your Mac' });
  await expect(live.getByRole('button')).toHaveCount(3);
  await expect(live.getByText('example.com', { exact: true }).first()).toBeVisible();
  const camera = await page.evaluate(() => matchMedia('(pointer: coarse)').matches);
  for (const label of ['Photos', ...(camera ? ['Camera'] : []), 'Files', 'Folder']) {
    const box = await sheet.getByRole('button', { name: label, exact: true }).boundingBox();
    expect(box!.width).toBeGreaterThanOrEqual(64);
    expect(box!.height).toBeGreaterThanOrEqual(64);
  }
  await live.getByRole('button', { name: 'Add ' + BROWSER_TAB_TITLE }).click();
  await expect(sheet).toBeHidden();
  await expect(page.getByRole('button', { name: 'Remove ' + BROWSER_TAB_TITLE })).toBeVisible();
  expect(mockAside.calls.some(call => call.path === '/api/tabs?session=' + SESSION_A)).toBe(true);
  expect(mockAside.socketMessages.filter(message => message.op === 'run')).toHaveLength(0);
  mockAside.tabs = [];
  await add.click();
  await expect(sheet.getByRole('region', { name: 'Live from your Mac' })).toHaveCount(0);
  await sheet.getByRole('button', { name: 'All tabs, Mac files & skills' }).click();
  await expect(page.getByRole('dialog', { name: 'Tabs, Mac files and skills' })).toBeVisible();
});

test('Add sheet quietly retains upload actions when the Mac tab request fails', async ({ page }) => {
  await page.route('**/api/tabs*', route => route.fulfill({ status: 503, json: { error: 'Unavailable' } }));
  await page.goto('/');
  const failed = page.waitForResponse(response => response.url().includes('/api/tabs') && response.status() === 503);
  await page.getByRole('button', { name: 'Add to message' }).click();
  await failed;
  const sheet = page.getByRole('dialog', { name: 'Add to message' });
  await expect(sheet.getByRole('button', { name: 'Photos' })).toBeVisible();
  await expect(sheet.getByRole('region', { name: 'Live from your Mac' })).toHaveCount(0);
  await expect(sheet.getByRole('alert')).toHaveCount(0);
});
