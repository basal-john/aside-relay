import { test, expect, SESSION_B } from './fixture';

const VIEWPORTS = [
  { width: 320, height: 844 },
  { width: 375, height: 844 },
  { width: 390, height: 844 },
  { width: 430, height: 932 },
] as const;

const FORBIDDEN_JARGON_RE = /\bSweep\b|Gmail watch|Live skills|Done today|Today's log|Day progress|Good (morning|afternoon|evening)|PR queue|PR review|pr-review-sweep|core-lib#|acme-app#|TRA#|REVIEW_REQUIRED/i;

for (const { width, height } of VIEWPORTS) {
  test(`V6.1 editorial home geometry, tap targets, zero jargon/em-dashes/overflow at ${width}x${height} (dark & light)`, async ({ page, mockAside }, testInfo) => {
    test.skip(testInfo.project.name !== 'mobile-webkit', 'Mobile WebKit layout');
    await page.setViewportSize({ width, height });
    await page.route('**/api/usage?*', route => route.fulfill({ json: {
      providerId: 'openai-codex', state: 'ok', windows: [{ kind: 'five_hour', label: '5h', usedPercent: 8 }],
    } }));
    await page.addInitScript(() => {
      window.__ASIDE_NATIVE_IOS__ = true;
      localStorage.setItem('asideRelayPlaybookSet', 'Work');
    });
    await page.goto('/');

    for (const theme of ['dark', 'light'] as const) {
      if (theme === 'light') {
        await page.evaluate(() => localStorage.setItem('asideTheme', 'light'));
        await page.reload();
      }
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);

      // ONE serene editorial header: serif date + quiet Updated button + 1-sentence daily lead
      const dateHeading = page.getByRole('heading', { name: 'Tuesday, Dec 15', level: 1 });
      await expect(dateHeading).toBeVisible();
      expect(await dateHeading.evaluate(el => getComputedStyle(el).fontFamily)).toContain(theme === 'light' ? 'Newsreader' : 'Instrument Serif');
      await expect(page.getByRole('button', { name: /^Refresh home, updated / })).toBeVisible();
      await expect(page.locator('.v6-lead')).toContainText('Reply to Morgan on staging DB');

      // Work tab: single main section (Needs you) + quiet Later fold (no Today's log)
      const overview = page.locator('.v5-today');
      await expect(overview.getByRole('heading', { level: 2 })).toHaveCount(1);
      await expect(overview.getByRole('heading', { name: /^Needs you/ })).toBeVisible();
      await expect(overview.getByRole('heading', { name: /^Today's log/ })).toHaveCount(0);
      await expect(overview.getByRole('button', { name: /^Later · 2$/ })).toHaveAttribute('aria-expanded', 'false');

      // Plain-English 4 quick actions (no "Live skills" banner)
      const skillsGroup = page.getByRole('group', { name: 'Starter prompts' });
      await expect(skillsGroup.getByRole('button')).toHaveCount(4);
      await expect(skillsGroup.getByRole('button', { name: /^Check Slack / })).toBeVisible();
      await expect(skillsGroup.getByRole('button', { name: /^Team follow-ups / })).toBeVisible();
      await expect(skillsGroup.getByRole('button', { name: /^1:1 prep / })).toBeVisible();
      await expect(skillsGroup.getByRole('button', { name: /^Daily brief / })).toBeVisible();

      // Zero jargon, zero progressbar, zero em dashes anywhere in Home
      await expect(page.getByRole('progressbar')).toHaveCount(0);
      const workText = await page.locator('.v5-home').innerText();
      expect(workText, `${theme} work jargon check`).not.toMatch(FORBIDDEN_JARGON_RE);
      expect(workText, `${theme} work em-dash check`).not.toContain('—');

      // Top header <= 56px
      const headerBox = (await page.locator('#header').boundingBox())!;
      expect(headerBox.height, `${theme} header height`).toBeLessThanOrEqual(56);

      // Zero horizontal overflow
      const scrollWidth = await page.evaluate(() => document.documentElement.scrollWidth);
      expect(scrollWidth, `${theme} horizontal overflow`).toBeLessThanOrEqual(width);

      // Composer textarea font-size >= 16px (prevents iOS focus zoom)
      const draftFontSize = await page.locator('#draft').evaluate(el => parseFloat(getComputedStyle(el).fontSize));
      expect(draftFontSize, `${theme} composer font-size`).toBeGreaterThanOrEqual(16);

      // All visible interactive buttons >= 44x44px
      const buttons = page.locator('button:visible');
      const count = await buttons.count();
      expect(count).toBeGreaterThan(8);
      for (let i = 0; i < count; i++) {
        const btn = buttons.nth(i);
        const box = await btn.boundingBox();
        if (!box) continue;
        const label = (await btn.getAttribute('aria-label')) || (await btn.textContent()) || `button[${i}]`;
        expect(box.width, `${theme} tap width: ${label}`).toBeGreaterThanOrEqual(44);
        expect(box.height, `${theme} tap height: ${label}`).toBeGreaterThanOrEqual(44);
      }

      // Switch to Personal tab at same viewport/theme: Today + Next 48 hours + collapsed Routines & Later bar
      await page.getByRole('button', { name: 'Personal', exact: true }).click();
      await expect(overview.getByRole('heading', { level: 2 })).toHaveCount(2);
      await expect(overview.getByRole('heading', { name: /^Today/ })).toBeVisible();
      await expect(overview.getByRole('heading', { name: /^Next 48 hours/ })).toBeVisible();
      await expect(overview.getByRole('button', { name: /^Routines · 2$/ })).toHaveAttribute('aria-expanded', 'false');
      await expect(overview.getByRole('button', { name: /^Later & admin · 2$/ })).toHaveAttribute('aria-expanded', 'false');
      await expect(page.locator('.v6-lead')).toContainText('Three days to Lanka.');
      await expect(page.getByRole('progressbar')).toHaveCount(0);

      // Zero jargon, zero noisy micro-badges, zero em dashes on Personal
      const personalText = await page.locator('.v5-home').innerText();
      expect(personalText, `${theme} personal jargon check`).not.toMatch(FORBIDDEN_JARGON_RE);
      expect(personalText, `${theme} personal noisy badges`).not.toMatch(/\bDecision\b|\bAgent\b|Calendar · Today/);
      expect(personalText, `${theme} personal em-dash check`).not.toContain('—');

      const personalScrollWidth = await page.evaluate(() => document.documentElement.scrollWidth);
      expect(personalScrollWidth, `${theme} personal horizontal overflow`).toBeLessThanOrEqual(width);

      const personalButtons = page.locator('button:visible');
      const pCount = await personalButtons.count();
      for (let i = 0; i < pCount; i++) {
        const btn = personalButtons.nth(i);
        const box = await btn.boundingBox();
        if (!box) continue;
        const label = (await btn.getAttribute('aria-label')) || (await btn.textContent()) || `personal-button[${i}]`;
        expect(box.width, `${theme} personal tap width: ${label}`).toBeGreaterThanOrEqual(44);
        expect(box.height, `${theme} personal tap height: ${label}`).toBeGreaterThanOrEqual(44);
      }

      await page.getByRole('button', { name: 'Work', exact: true }).click();
    }
    expect(mockAside.calls.some(call => call.path.startsWith('/api/home-snapshot'))).toBe(true);
  });
}

test('V6.1 editorial home interactions: unified Needs you, Later folds, Dismiss + Undo, no Today\'s log, plain-English actions, session open', async ({ page, mockAside }, testInfo) => {
  test.skip(testInfo.project.name !== 'mobile-webkit', 'Mobile WebKit interactions');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.addInitScript(() => {
    window.__ASIDE_NATIVE_IOS__ = true;
    localStorage.setItem('asideRelayPlaybookSet', 'Work');
  });
  await page.goto('/');

  // Section 1: Work Needs you (1 Slack + 1 live session + 3 followups + 3 commitments = 8 -> top 5 visible + "+3 more")
  await expect(page.getByRole('heading', { name: /^Needs you/ })).toContainText('8');
  await expect(page.locator('.v6-work-row')).toHaveCount(5);
  await page.getByRole('button', { name: '+3 more', exact: true }).click();
  await expect(page.locator('.v6-work-row')).toHaveCount(8);

  // Tap editorial row prefills composer; ✓ dismisses and shows Undo bar
  await page.getByRole('button', { name: /^Check Arlo on year-end review/ }).click();
  await expect(page.locator('#draft')).toHaveValue(/Check live Slack status for Arlo/);
  await page.getByRole('button', { name: 'Mark handled: Check Arlo on year-end review' }).click();
  await expect(page.getByRole('heading', { name: /^Needs you/ })).toContainText('7');
  await expect(page.locator('.v5-undo-bar')).toBeVisible();
  await expect(page.locator('.v5-undo-bar')).toContainText('Handled · Check Arlo on year-end review');
  expect(mockAside.calls.some(call => call.method === 'POST' && call.path.startsWith('/api/home-snapshot/dismiss'))).toBe(true);

  // Undo restores cleanly
  await page.getByRole('button', { name: 'Undo', exact: true }).click();
  await expect(page.locator('.v5-undo-bar')).toHaveCount(0);
  await expect(page.getByRole('heading', { name: /^Needs you/ })).toContainText('8');
  expect(mockAside.calls.some(call => call.method === 'DELETE' && call.path.startsWith('/api/home-snapshot/dismiss'))).toBe(true);

  // Quiet collapsed Later fold for >7-day Work items
  const workLaterToggle = page.getByRole('button', { name: /^Later · 2$/ });
  await expect(workLaterToggle).toHaveAttribute('aria-expanded', 'false');
  await expect(page.getByText('Mira probation check-in')).toHaveCount(0);
  await workLaterToggle.click();
  await expect(workLaterToggle).toHaveAttribute('aria-expanded', 'true');
  await expect(page.getByText('Mira probation check-in')).toBeVisible();
  await expect(page.getByText('Due 24 Mar')).toBeVisible();

  // Today's log is removed; manual refresh updates cleanly without rendering it
  await expect(page.getByRole('heading', { name: /^Today's log/ })).toHaveCount(0);
  await expect(page.locator('.v5-brief-list')).toHaveCount(0);
  await page.getByRole('button', { name: /^Refresh home/ }).click();
  await expect(page.getByRole('heading', { name: /^Today's log/ })).toHaveCount(0);
  expect(mockAside.calls.some(call => call.method === 'POST' && call.path.startsWith('/api/home-snapshot/refresh'))).toBe(true);

  // Plain-English Work Quick Actions (4 pills)
  const skillsGroup = page.getByRole('group', { name: 'Starter prompts' });
  await expect(skillsGroup.getByRole('button')).toHaveCount(4);
  await skillsGroup.getByRole('button', { name: /^Check Slack / }).click();
  await expect(page.locator('#draft')).toHaveValue('/slack-sweep');
  await page.locator('#draft').fill('');
  await skillsGroup.getByRole('button', { name: /^Team follow-ups / }).click();
  await expect(page.locator('#draft')).toHaveValue('Check direct report follow-ups and unanswered asks in #team-alpha');
  await skillsGroup.getByRole('button', { name: /^1:1 prep / }).click();
  await expect(page.locator('#draft')).toHaveValue('/one-on-one-prep');
  await page.locator('#draft').fill('');
  await skillsGroup.getByRole('button', { name: /^Daily brief / }).click();
  await expect(page.locator('#draft')).toHaveValue('brief me');
  await page.locator('#draft').fill('');

  // Switch to Personal tab: unified Today + Next 48 hours + side-by-side collapsed Routines / Later & admin bar
  await page.getByRole('button', { name: 'Personal', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Personal', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('heading', { name: /^Today/ })).toContainText('4');
  await expect(page.getByText('Send parcel return label')).toBeVisible();
  await expect(page.getByText('Confirm Springfield station taxi van')).toBeVisible();
  await expect(page.getByText('Open chat')).toBeVisible();
  await expect(page.getByText('Schedule January bills and check TAN')).toBeVisible();

  // Next 48 hours: top 4 visible + "+1 more" expand + Lanka trip · 3d hint
  await expect(page.getByRole('heading', { name: /^Next 48 hours/ })).toContainText('5');
  await expect(page.getByText('Lanka trip · 3d')).toBeVisible();
  await expect(page.locator('.v5-coming-up-row')).toHaveCount(4);
  await page.getByRole('button', { name: '+1 more', exact: true }).click();
  await expect(page.locator('.v5-coming-up-row')).toHaveCount(5);

  // Collapsed footer bar: Routines · 2 and Later & admin · 2 expand inline cleanly
  const routinesToggle = page.getByRole('button', { name: /^Routines · 2$/ });
  const laterToggle = page.getByRole('button', { name: /^Later & admin · 2$/ });
  await expect(routinesToggle).toHaveAttribute('aria-expanded', 'false');
  await expect(laterToggle).toHaveAttribute('aria-expanded', 'false');
  await expect(page.getByText('Stretch break')).toHaveCount(0);
  await expect(page.getByText('Torn jacket claim')).toHaveCount(0);

  await routinesToggle.click();
  await expect(routinesToggle).toHaveAttribute('aria-expanded', 'true');
  await expect(page.getByText('Stretch break')).toBeVisible();

  await laterToggle.click();
  await expect(laterToggle).toHaveAttribute('aria-expanded', 'true');
  await expect(routinesToggle).toHaveAttribute('aria-expanded', 'false');
  await expect(page.getByText('Torn jacket claim')).toBeVisible();
  await expect(page.getByText('Renew library card')).toBeVisible();

  // Plain-English Personal Quick Actions (4 pills)
  await expect(skillsGroup.getByRole('button', { name: /^Run due items / })).toContainText('2 overdue');
  await expect(skillsGroup.getByRole('button', { name: /^Check mail / })).toContainText('2 active');
  await expect(skillsGroup.getByRole('button', { name: /^Leo's week / })).toContainText('Medienprävention');
  await expect(skillsGroup.getByRole('button', { name: /^Discord news / })).toContainText('Catch up');

  // Dismiss a Personal Today item and Undo
  await page.getByRole('button', { name: 'Mark handled: Send parcel return label' }).click();
  await expect(page.getByRole('heading', { name: /^Today/ })).toContainText('3');
  await page.getByRole('button', { name: 'Undo', exact: true }).click();
  await expect(page.getByRole('heading', { name: /^Today/ })).toContainText('4');

  // Empty Personal state renders calm All clear for today
  mockAside.sessions.forEach(s => { s.unread = false; s.status = 'idle'; s.suspensionKind = undefined; });
  mockAside.homeSnapshot.personal.overdue = [];
  mockAside.homeSnapshot.personal.needsMe = [];
  mockAside.homeSnapshot.personal.comingUp = [];
  mockAside.homeSnapshot.personal.routines = [];
  mockAside.homeSnapshot.personal.mailWatch = [];
  mockAside.homeSnapshot.personal.later = [];
  await page.getByRole('button', { name: /^Refresh home/ }).click();
  await expect(page.getByText('All clear for today')).toBeVisible();

  // Switch back to Work and tap a live Aside chat inside Needs you to open the session
  mockAside.sessions.find(s => s.id === SESSION_B)!.status = 'suspended';
  mockAside.sessions.find(s => s.id === SESSION_B)!.suspensionKind = 'approval';
  await page.getByRole('button', { name: 'Work', exact: true }).click();
  await page.getByRole('button', { name: /Bravo conversation/ }).click();
  await expect(page).toHaveURL(new RegExp(SESSION_B + '$'));
});
