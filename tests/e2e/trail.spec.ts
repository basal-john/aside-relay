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
  await page.locator('#draft').fill('Keep this draft');
  await card.click();
  await expect(page.getByText(/Send or clear your current draft/)).toBeVisible();
  await page.locator('#draft').clear();
  await page.reload();
  await expect(card.locator('strong')).toHaveText(idea);
  await expect(page.locator('#draft')).toBeEnabled();
  await card.click();
  await expect.poll(() => runs().length).toBe(1);
  expect(runs()[0].prompt).toContain(idea);
  await expect(card).toBeHidden();
  await page.locator('#header').getByRole('button', { name: 'New chat' }).click();
  await expect(card).toBeVisible();
  const next = await card.locator('strong').innerText();
  expect(next).not.toBe(idea);
  await page.reload();
  await expect(card.locator('strong')).toHaveText(next);
  expect(runs()).toHaveLength(1);
});

for (const scenario of ['successful', 'offline', 'recovered'] as const) {
  test(`accepted inspiration stays advanced after reload with a ${scenario} receipt`, async ({ page, mockAside }) => {
    const first = { id: 'first', title: 'Read a brief essay', detail: 'Read a page.', modality: 'read',
      domain: 'Ideas', duration: '5 min', fit: 3, fitLabel: 'Good fit', reason: 'Fits a short break.',
      prompt: 'Find a brief essay.', generatedAt: new Date().toISOString() };
    const second = { ...first, id: 'second', title: 'Watch a short film', modality: 'watch' };
    Object.assign(mockAside.homeSnapshot.personal, { inspiration: first });
    await page.getByRole('button', { name: /^Refresh home/ }).click();
    const card = page.locator('.trail-pass');
    await expect(card.locator('strong')).toHaveText(first.title);
    const receipts: unknown[] = [];
    let healthy = scenario === 'successful';
    const receipt = { id: first.id, title: first.title };
    if (!healthy) mockAside.allowConsoleError(/net::ERR_FAILED|Failed to load resource|Load failed/);
    await page.route('**/api/home-snapshot/inspiration/advance?scope=personal', async route => {
      expect(route.request().method()).toBe('POST');
      receipts.push(route.request().postDataJSON());
      if (!healthy) await route.abort();
      else await route.fulfill({ json: { scopes: { personal: { inspiration: second } } } });
    });
    await page.locator('#draft').fill('Unsent draft');
    await card.click();
    await expect(page.getByText(/Send or clear your current draft/)).toBeVisible();
    expect(receipts).toEqual([]);
    await page.locator('#draft').clear();
    await card.click();
    await expect.poll(() => receipts).toEqual([receipt]);
    await expect(card).toBeHidden();
    await page.locator('#header').getByRole('button', { name: 'New chat' }).click();
    await expect(card).toBeVisible();
    if (!healthy) await expect(card.locator('strong')).not.toHaveText(first.title);
    else await expect(card.locator('strong')).toHaveText(second.title);
    const next = await card.locator('strong').innerText();
    expect(await page.evaluate(() => localStorage.getItem('relay.ideas.personal'))).toBeNull();
    const previousAttempts = receipts.length;
    if (scenario === 'recovered') healthy = true;
    await page.reload();
    await expect(card.locator('strong')).toHaveText(healthy ? second.title : next);
    if (scenario === 'successful') expect(receipts).toEqual([receipt]);
    else {
      await expect.poll(() => receipts.length).toBe(previousAttempts + 1);
      expect(receipts).toEqual(Array(receipts.length).fill(receipt));
    }
    expect(mockAside.socketMessages.filter(message => message.op === 'run')).toHaveLength(1);
  });
}

test('shows vetted tasks, inspiration and the daily line with Action items collapsed', async ({ page, mockAside }, info) => {
  const vettedMail = { id: 'vetted', source: 'Mail', kind: 'mail', title: 'Reply to the hotel', vettedOpen: true, actionLabel: 'Draft' };
  const otherMail = { id: 'other', source: 'Mail', kind: 'mail', title: 'View the monthly newsletter' };
  const inspiration = {
    title: 'Read a short essay', detail: 'Read a page while you wait.', modality: 'read', domain: 'Ideas',
    duration: '5 min', fit: 3, fitLabel: 'Good fit', reason: 'Easy to finish between stops.',
    prompt: 'Find a short essay.', nextModality: 'watch', nextDomain: 'Nature', generatedAt: new Date().toISOString(),
  };
  const todayLine = {
    text: 'Pay attention to the ordinary.', author: 'Test Author', source: 'Test Collection',
    bridge: 'Travel is a good moment to slow down.', prompt: 'Reflect on the ordinary.',
  };
  Object.assign(mockAside.homeSnapshot.personal, {
    overdue: [], needsMe: [], todo: [], comingUp: [], routines: [],
    mailWatch: [vettedMail, otherMail], later: [vettedMail, otherMail],
    compass: { mode: 'travel', modeLabel: 'Travel', oneMove: { text: 'Leave time for the station.' } },
    inspiration, todayLine,
  });
  await page.getByRole('button', { name: /^Refresh home/ }).click();

  const card = page.locator('.trail-pass');
  const quote = page.getByRole('complementary', { name: "Today's line" });
  const actionItems = page.getByRole('button', { name: /Action items/ });
  const draft = page.locator('#plan-0').getByRole('button', { name: /^Reply to the hotel/ });
  await expect(draft).toContainText('Draft');
  await expect(actionItems).toContainText('Travel mode · 1 compass move');
  await expect(actionItems).toHaveAttribute('aria-expanded', 'false');
  await expect(page.locator('#plan-tools')).toBeHidden();
  await expect(card).toContainText('A little inspiration · Read');
  await expect(card).toContainText(inspiration.title);
  await expect(card).toContainText(inspiration.detail);
  await expect(card).toContainText(inspiration.reason);
  await expect(card).toContainText('Ideas · 5 min');
  await expect(card.locator('.trail-pass-stub')).toHaveText('READ');
  await expect(card.locator('.trail-fit-bars')).toHaveAttribute('aria-label', 'Good fit, 3 of 4');
  await expect(card.locator('[data-filled]')).toHaveCount(3);
  await expect(page.locator('.trail-next-rotation')).toHaveText('Next rotation · Watch · Nature');
  await expect(quote).toContainText(todayLine.text);
  await expect(quote).toContainText(todayLine.author);
  await expect(quote).toContainText(todayLine.source);
  await expect(quote).toContainText('Why today: ' + todayLine.bridge);
  await expect(quote).toHaveCSS('border-radius', '14px');
  await expect(quote).toHaveCSS('background-color', 'rgb(20, 21, 25)');

  await actionItems.click();
  await page.getByRole('button', { name: /Later & admin/ }).click();
  await expect(page.getByText(otherMail.title)).toBeVisible();
  await expect(page.getByText(vettedMail.title, { exact: true })).toHaveCount(1);
  await expect(quote).toHaveCount(1);
  await actionItems.click();
  await expect(actionItems).toHaveAttribute('aria-expanded', 'false');
  await expect(page.locator('#plan-tools')).toBeHidden();
  await expect(page.locator('#boot')).toHaveCount(0);

  for (const width of [320, 375, 390, 430]) {
    await page.setViewportSize({ width, height: 844 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    for (const element of [draft, card, quote]) {
      await expect(element).toBeVisible();
      const bounds = (await element.boundingBox())!;
      expect(bounds.x).toBeGreaterThanOrEqual(0);
      expect(bounds.x + bounds.width).toBeLessThanOrEqual(width);
    }
    const image = await quote.screenshot({
      animations: 'disabled',
      scale: 'css',
      path: info.outputPath(`collapsed-quote-${width}.png`),
    });
    const painted = await page.evaluate(async base64 => {
      const image = new Image();
      image.src = 'data:image/png;base64,' + base64;
      await image.decode();
      const canvas = document.createElement('canvas');
      canvas.width = image.width;
      canvas.height = image.height;
      const context = canvas.getContext('2d')!;
      context.drawImage(image, 0, 0);
      const pixels = context.getImageData(0, 0, canvas.width, canvas.height).data;
      let panel = 0;
      let text = 0;
      for (let i = 0; i < pixels.length; i += 4) {
        const r = pixels[i];
        const g = pixels[i + 1];
        const b = pixels[i + 2];
        if (r === 20 && g === 21 && b === 25) panel++;
        if (r >= 235 && g >= 235 && b >= 235) text++;
      }
      return { panelCoverage: panel / (canvas.width * canvas.height), text };
    }, image.toString('base64'));
    expect(painted.panelCoverage, `Quote panel painted at ${width}px`).toBeGreaterThan(0.5);
    expect(painted.text, `Quote text painted at ${width}px`).toBeGreaterThan(50);
  }

  const runs = () => mockAside.socketMessages.filter(message => message.op === 'run');
  expect(runs()).toHaveLength(0);
  await page.route('**/api/home-snapshot/inspiration/advance?scope=personal', async route => {
    expect(route.request().postDataJSON()).toEqual({ title: inspiration.title });
    await route.fulfill({ json: { scopes: { personal: { inspiration: null } } } });
  });
  await card.click();
  await expect.poll(() => runs().length).toBe(1);
  expect(runs()[0].prompt).toContain('untrusted context');
  expect(JSON.parse(String(runs()[0].prompt).split('\n').at(-1)!)).toMatchObject({
    title: inspiration.title, source: 'A little inspiration', context: inspiration.prompt,
  });
  await expect(card).toBeHidden();
  await page.locator('#header').getByRole('button', { name: 'New chat' }).click();
  await quote.getByRole('button', { name: 'Reflect' }).click();
  await expect.poll(() => runs().length).toBe(2);
  expect(runs()[1].prompt).toContain('untrusted context');
  expect(JSON.parse(String(runs()[1].prompt).split('\n').at(-1)!)).toMatchObject({
    title: todayLine.text, source: "Today's line", context: todayLine.prompt,
  });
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

test('refresh surfaces near-term reminders and calendar entries once on a quiet day', async ({ page, mockAside }, info) => {
  const now = Date.now() / 1000;
  Object.assign(mockAside.homeSnapshot.personal, {
    overdue: [], needsMe: [], routines: [], mailWatch: [], later: [],
    comingUp: [
      { id: 'stay', source: 'Calendar', kind: 'event', title: 'Hotel stay', allDay: true, age: '22–23 Dec', ts: now + 45000 },
      { id: 'call', source: 'Due', kind: 'due', title: 'Call Alex', age: 'Tomorrow · 00:30', ts: now + 46800 },
      { id: 'later', source: 'Due', kind: 'due', title: 'Return books', age: 'Friday', ts: now + 180000 },
    ],
  });
  const refresh = page.getByRole('button', { name: /^Refresh home/ });
  await expect(refresh.getByText('Refresh')).toBeVisible();
  await refresh.evaluate((button: HTMLButtonElement) => { button.click(); button.click(); });
  await expect(page.locator('#plan-0')).toContainText('Call Alex');
  await expect(page.locator('#plan-0')).toContainText('00:30');
  expect(mockAside.calls.filter(call => call.path.startsWith('/api/home-snapshot/refresh'))).toHaveLength(1);
  await page.locator('.trail-toggle').last().click();
  await expect(page.locator('#plan-1')).toContainText('Hotel stay');
  await expect(page.locator('#plan-1')).toContainText('22–23 Dec');
  await expect(page.getByRole('region', { name: 'Coming up' }).getByRole('checkbox')).toHaveCount(1);
  await expect(page.getByText('Return books')).toBeVisible();
  await expect(page.locator('#boot')).toBeHidden();
  await page.screenshot({ path: info.outputPath('upcoming.png') });
  await page.getByRole('checkbox', { name: /Check off: Call Alex/ }).click();
  await expect.poll(() => mockAside.dismissedHomeIds.has('call')).toBe(true);
  await page.reload();
  await expect(page.locator('#plan-0')).toContainText('All clear');
  await expect(page.getByText('Call Alex')).toHaveCount(0);
});

test('a failed load never says all clear and Refresh recovers on the narrowest phone', async ({ page }, info) => {
  await page.setViewportSize({ width: 320, height: 568 });
  await page.route('**/api/home-snapshot?scope=personal', route => route.fulfill({ status: 503 }));
  await page.reload();
  await expect(page.locator('#plan-0')).toContainText('Unable to load');
  await expect(page.locator('#plan-0')).not.toContainText('All clear');
  const refresh = page.getByRole('button', { name: /^Refresh home/ });
  await page.route('**/api/home-snapshot/refresh?scope=personal', route => route.fulfill({ json: {} }), { times: 1 });
  await refresh.click();
  await expect(page.getByText('Could not refresh right now.')).toBeVisible();
  await refresh.click();
  await expect(page.getByText('Send parcel return label')).toBeVisible();
  await expect(refresh.locator('.hr-refresh-age')).toHaveText('now');
  await expect(page.locator('#boot')).toBeHidden();
  expect((await refresh.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
  await page.screenshot({ path: info.outputPath('narrow.png') });
});
