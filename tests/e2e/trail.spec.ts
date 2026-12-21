import { test, expect, SESSION_B } from './fixture';

test.beforeEach(async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.addInitScript(() => {
    window.__ASIDE_NATIVE_IOS__ = true;
    localStorage.setItem('asideTheme', 'dark');
    localStorage.setItem('asideRelayPlaybookSet', 'Personal');
  });
  await page.goto('/');
  await expect(page.locator('#draft')).toBeEnabled();
  await expect(page.getByText('Send parcel return label')).toBeVisible();
});

test('preserves drafts, blocks offline launches, and submits one contextual task on rapid taps', async ({ page, mockAside }, info) => {
  const runs = () => mockAside.socketMessages.filter(message => message.op === 'run');
  const task = page.getByRole('button', { name: /^Send parcel return label/ });
  const draft = page.locator('#draft');
  await expect(page.locator('#boot')).toBeHidden();
  await page.screenshot({ path: info.outputPath('compact.png') });
  await draft.fill('Keep this draft');
  await task.click();
  await expect(page.getByText(/Send or clear your current draft/)).toBeVisible();
  await expect(draft).toHaveValue('Keep this draft');
  await draft.fill('');
  await page.evaluate(() => Object.defineProperty(navigator, 'onLine', { configurable: true, value: false }));
  await task.click();
  await expect(page.getByText(/Reconnect to Aside/)).toBeVisible();
  expect(runs()).toHaveLength(0);
  await page.evaluate(() => Object.defineProperty(navigator, 'onLine', { value: true }));
  await task.evaluate((button: HTMLButtonElement) => { button.click(); button.click(); });
  await expect.poll(() => runs().length).toBe(1);
  expect(runs()[0].prompt).toContain('Parcel return label');
  expect(runs()[0].prompt).not.toContain('Keep this draft');
  expect(mockAside.dismissedHomeIds.size).toBe(0);
  await expect(page.locator('.trail-plan')).toBeHidden();
});

test('adds two identically named tasks, checks only one and restores the right scope', async ({ page, mockAside }) => {
  await page.setViewportSize({ width: 320, height: 568 });
  const add = page.getByRole('button', { name: 'Add to today' });
  const input = page.getByRole('textbox', { name: 'New task' });
  const title = 'Q'.repeat(120);
  for (let i = 0; i < 2; i++) {
    await add.click();
    await input.fill('  ');
    await input.press('Enter');
    await expect(input).toBeVisible();
    await input.fill(title);
    await input.press('Enter');
    await expect(input).toBeHidden();
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
  const check = page.getByRole('checkbox', { name: 'Check off: ' + title });
  await expect(check).toHaveCount(2);
  await check.first().click();
  await expect(check).toHaveCount(1);
  await page.getByRole('button', { name: 'Work', exact: true }).click();
  await expect(page.getByText(title)).toHaveCount(0);
  await page.reload();
  await page.locator('.trail-toggle').last().click();
  await expect(check).toHaveCount(1);
  await expect(page.getByRole('checkbox', { name: 'Uncheck: ' + title })).toBeChecked();
  expect(mockAside.socketMessages.filter(message => message.op === 'run')).toHaveLength(0);
});

test('inspiration launches the displayed idea only on demand', async ({ page, mockAside }) => {
  const card = page.locator('.trail-pass');
  const idea = await card.locator('strong').innerText();
  const runs = () => mockAside.socketMessages.filter(message => message.op === 'run');
  expect(runs()).toHaveLength(0);
  await card.click();
  await expect.poll(() => runs().length).toBe(1);
  expect(runs()[0].prompt).toContain(idea);
});

test('opens a waiting item with the exact follow-up context', async ({ page, mockAside }) => {
  await page.getByRole('button', { name: 'Work', exact: true }).click();
  await page.locator('.trail-toggle').last().click();
  await page.getByRole('button', { name: /Waiting on team/ }).click();
  await page.getByRole('button', { name: /^Check Arlo on year-end review/ }).click();
  await expect.poll(() => mockAside.socketMessages.find(message => message.op === 'run')?.prompt).toContain('Check live Slack status for Arlo');
});

test('keeps unsaved text on storage failure and clears it on cancel', async ({ page, mockAside }) => {
  await page.evaluate(() => {
    const save = Storage.prototype.setItem;
    Storage.prototype.setItem = function(key, value) {
      if (key.startsWith('relay.plan.')) throw new DOMException('Full', 'QuotaExceededError');
      save.call(this, key, value);
    };
  });
  const add = page.getByRole('button', { name: 'Add to today' });
  await add.click();
  const dialog = page.getByRole('dialog', { name: 'Add to today' });
  const input = dialog.getByRole('textbox');
  await input.fill('Keep this task');
  await input.press('Enter');
  await expect(dialog.getByRole('alert')).toHaveText('Could not save on this device.');
  await expect(input).toHaveValue('Keep this task');
  await dialog.getByRole('button', { name: 'Cancel' }).click();
  await add.click();
  await expect(input).toHaveValue('');
  await expect(dialog.getByRole('alert')).toHaveCount(0);
  await input.press('Escape');
  await expect(dialog).toBeHidden();
  expect(mockAside.socketMessages.filter(message => message.op === 'run')).toHaveLength(0);
});

test('protects a draft before navigating to an existing task session', async ({ page, mockAside }) => {
  await page.locator('#plan-0 .hr-more').click();
  const task = page.getByRole('button', { name: /^Confirm Springfield station taxi van/ });
  const draft = page.locator('#draft');
  await draft.fill('Unsent');
  await task.click();
  await expect(page.getByText(/Send or clear your current draft/)).toBeVisible();
  await expect(draft).toHaveValue('Unsent');
  await draft.clear();
  await task.click();
  await expect(page).toHaveURL(new RegExp(SESSION_B + '$'));
  expect(mockAside.socketMessages.filter(message => message.op === 'run')).toHaveLength(0);
});
