import { test, expect, SESSION_A, SESSION_B } from './fixture';

const draft = 'Aside resume check\nWith a second line';

test.use({ serviceWorkers: 'block' });

test.beforeEach(async ({ page, mockAside }) => {
  mockAside.tabs = [];
  await page.route('**/api/home/brief', route => route.fulfill({ json: { counts: { total: 0 } } }));
});

test('a new chat draft survives a background round trip and Browser reload', async ({ page, mockAside }, testInfo) => {
  test.skip(testInfo.project.name !== 'mobile-webkit', 'The iPhone places Browser in the chat header.');
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.clock.install();
  await page.goto('/');
  const composer = page.getByRole('textbox', { name: 'Message' });
  await composer.fill(draft);
  await composer.blur();
  await page.getByRole('button', { name: 'Open conversations' }).click();
  await page.getByRole('navigation', { name: 'App' }).getByRole('button', { name: 'Tabs 0' }).click();
  const browser = page.getByRole('dialog', { name: 'Browser', exact: true });
  await expect(browser).toBeVisible();
  await expect(page).toHaveURL(/\/tabs$/);
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await page.clock.fastForward(62_000);
  await page.reload();
  await browser.getByRole('button', { name: 'Close browser', exact: true }).click();
  await expect(composer).toHaveValue(draft);
  expect(mockAside.socketMessages.filter(message => message.op === 'run')).toHaveLength(0);
});

test('Browser history keeps an unsent draft in the same conversation', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'mobile-webkit', 'The iPhone places Browser in the chat header.');
  await page.goto(`/c/${SESSION_A}`);
  const composer = page.getByRole('textbox', { name: 'Message' });
  await composer.fill(draft);
  await page.getByRole('button', { name: 'Open browser', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Browser', exact: true })).toBeVisible();
  await page.goBack();
  await expect(composer).toHaveValue(draft);
  await page.goForward();
  await page.reload();
  await page.getByRole('dialog', { name: 'Browser', exact: true }).getByRole('button', { name: 'Close browser', exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`/c/${SESSION_A}$`));
  await expect(composer).toHaveValue(draft);
});

test('another conversation does not restore the previous conversation draft', async ({ page }) => {
  await page.goto(`/c/${SESSION_A}`);
  const composer = page.getByRole('textbox', { name: 'Message' });
  await composer.fill(draft);
  await page.goto(`/c/${SESSION_B}`);
  await expect(composer).toHaveValue('');
});


test('a removed conversation does not restore its draft into new chat', async ({ page, mockAside }) => {
  await page.goto(`/c/${SESSION_A}`);
  const composer = page.getByRole('textbox', { name: 'Message' });
  await composer.fill(draft);
  mockAside.messages.delete(SESSION_A);
  await page.reload();
  await expect(page).toHaveURL(/\/$/);
  await expect(composer).toHaveValue('');
});

test('an accepted message does not return as a draft on reload', async ({ page }) => {
  await page.goto(`/c/${SESSION_A}`);
  const composer = page.getByRole('textbox', { name: 'Message' });
  await composer.fill(draft);
  await page.getByRole('button', { name: 'Send message', exact: true }).click();
  await expect(page.getByRole('article', { name: 'Response' }).last()).toContainText('Streamed assistant reply.');
  await page.reload();
  await expect(composer).toHaveValue('');
});
