import { test, expect, SESSION_B } from './fixture';

const VIEWPORTS = [
  { width: 320, height: 844 },
  { width: 375, height: 844 },
  { width: 390, height: 844 },
  { width: 430, height: 932 },
] as const;

const FORBIDDEN_JARGON_RE = /\bSweep\b|Gmail watch|Live skills|Done today|Today's log|Day progress|Good (morning|afternoon|evening)|PR queue|PR review|pr-review-sweep|core-lib#|acme-app#|TRA#|REVIEW_REQUIRED/i;

for (const { width, height } of VIEWPORTS) {
  for (const theme of ['dark', 'light'] as const) {
    test(`Trail Pass fits ${width}x${height} in ${theme} mode and both scopes`, async ({ page, mockAside }) => {
      await page.setViewportSize({ width, height });
      await page.addInitScript(theme => {
        window.__ASIDE_NATIVE_IOS__ = true;
        localStorage.setItem('asideTheme', theme);
        localStorage.setItem('asideRelayPlaybookSet', 'Work');
      }, theme);
      await page.goto('/');
      const home = page.locator('.hr-home');
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
      await expect(home.getByRole('heading', { name: /Tuesday,? 15 December.*Make a plan/, level: 1 })).toBeVisible();
      await expect(home.getByRole('button', { name: /^Refresh home,/ })).toBeVisible();
      expect((await page.locator('#header').boundingBox())!.height).toBeLessThanOrEqual(56);
      expect(await page.locator('#draft').evaluate(el => parseFloat(getComputedStyle(el).fontSize))).toBeGreaterThanOrEqual(16);

      for (const scope of ['Work', 'Personal']) {
        const tab = page.getByRole('button', { name: scope, exact: true });
        await tab.click();
        await expect(tab).toHaveAttribute('aria-pressed', 'true');
        const hero = home.getByRole('region', { name: scope + ' focus' });
        const needs = hero.getByRole('button', { name: /^Needs you/ });
        const today = hero.getByRole('button', { name: /^Action items/ });
        await expect(needs).toHaveAttribute('aria-expanded', 'true');
        await expect(today).toHaveAttribute('aria-expanded', 'false');
        await expect(home.locator('.trail-pass')).toBeInViewport();
        await expect(hero.locator('.trail-panel').first()).toHaveCSS('background-color', theme === 'dark' ? 'rgb(20, 21, 25)' : 'rgb(242, 244, 247)');
        await needs.click();
        await expect(home.locator('#plan-0')).toBeHidden();
        await needs.click();
        await today.click();
        const rail = home.locator('.hr-rail');
        await expect(rail).toBeVisible();
        expect((await rail.boundingBox())!.y).toBeGreaterThanOrEqual(await today.evaluate(el => el.getBoundingClientRect().bottom - 1));
        const actions = rail.getByRole('group', { name: 'Quick actions' }).getByRole('button');
        await expect(actions).toHaveText(scope === 'Work' ? [/Slack to-dos.*1 open/, /Check work mail/] : [/Run due items.*2 overdue/, /Check mail.*2 active/]);
        if (scope === 'Work') {
          await expect(hero.getByRole('button', { name: /^Reply to Morgan on staging DB/ })).toBeVisible();
        } else {
          await expect(hero.getByRole('progressbar', { name: "Today's progress" })).toHaveAttribute('aria-valuenow', '0');
          await expect(rail.getByRole('heading', { name: 'Coming up' })).toBeVisible();
        }
        const copy = await home.innerText();
        expect(copy).not.toMatch(FORBIDDEN_JARGON_RE);
        expect(copy).not.toMatch(/—|\bDecision\b|\bAgent\b|Calendar · Today/);
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
        const targets = await page.locator('button:visible').evaluateAll(buttons => buttons.map(button => {
          const { width, height } = button.getBoundingClientRect();
          return { label: button.getAttribute('aria-label') || button.textContent, width, height };
        }));
        expect(targets.length).toBeGreaterThan(8);
        expect(targets.filter(target => target.width < 44 || target.height < 44)).toEqual([]);
      }
      expect(mockAside.calls.some(call => call.path.startsWith('/api/home-snapshot'))).toBe(true);
    });
  }
}

test('Trail Pass expands lists, prefills drafts, checks and restores items, refreshes and opens a chat', async ({ page, mockAside }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.addInitScript(() => {
    window.__ASIDE_NATIVE_IOS__ = true;
    localStorage.setItem('asideRelayPlaybookSet', 'Work');
  });
  mockAside.sessions[1].lastPrompt = 'Prep 1:1 with Morgan';
  const commitments = mockAside.homeSnapshot.work.commitments;
  commitments.push({ ...commitments[1], id: 'handover-2', title: 'Confirm handover', displayTitle: 'Confirm handover' });
  await page.goto('/');
  const work = page.getByRole('region', { name: 'Work focus' });
  await work.locator('.trail-toggle').last().click();
  const planRows = work.locator('.trail-panel > div > .hr-list > li');
  await expect(planRows).toHaveCount(3);
  await work.getByRole('button', { name: '+3 more', exact: true }).click();
  await expect(planRows).toHaveCount(6);
  const waiting = page.getByRole('button', { name: 'Waiting on team · 3' });
  await expect(waiting).toHaveAttribute('aria-expanded', 'false');
  await waiting.click();
  const draft = page.locator('#draft');

  const followup = page.getByRole('checkbox', { name: 'Check off: Check Arlo on year-end review', exact: true });
  await followup.click();
  const undo = page.getByRole('checkbox', { name: 'Uncheck: Check Arlo on year-end review', exact: true });
  await expect(undo).toBeChecked();
  await expect.poll(() => mockAside.dismissedHomeIds.has('fu1')).toBe(true);
  await undo.click();
  await expect(followup).not.toBeChecked();
  await expect.poll(() => mockAside.dismissedHomeIds.has('fu1')).toBe(false);
  const later = page.getByRole('button', { name: 'Later · 2' });
  await expect(later).toHaveAttribute('aria-expanded', 'false');
  await later.click();
  await expect(page.getByRole('button', { name: /^Mira probation check-in/ })).toBeVisible();
  const actions = page.getByRole('group', { name: 'Quick actions' });
  await actions.getByRole('button', { name: 'Check work mail' }).click();
  await expect(draft).toHaveValue('Check work mail for urgent messages and follow-ups');
  await actions.getByRole('button', { name: /^Slack to-dos/ }).click();
  await expect(draft).toHaveValue('/slack-sweep');
  await expect(draft).toBeFocused();
  await draft.clear();
  await expect(draft).toBeEmpty();

  await page.getByRole('button', { name: 'Personal', exact: true }).click();
  const personal = page.getByRole('region', { name: 'Personal focus' });
  await personal.locator('.trail-toggle').last().click();
  await personal.locator('#plan-0 .hr-more').click();
  await expect(personal.locator('.trail-panel > div > .hr-list > li')).toHaveCount(4);
  await expect(personal.getByText('Confirm Springfield station taxi van')).toBeVisible();
  await expect(personal.getByText('Schedule January bills and check TAN')).toBeVisible();
  const progress = personal.getByRole('progressbar', { name: "Today's progress" });
  await personal.getByRole('checkbox', { name: 'Check off: Send parcel return label', exact: true }).click();
  await expect(progress).toHaveAttribute('aria-valuenow', '25');
  await expect.poll(() => mockAside.dismissedHomeIds.has('po1')).toBe(true);
  await personal.getByRole('checkbox', { name: 'Uncheck: Send parcel return label', exact: true }).click();
  await expect(progress).toHaveAttribute('aria-valuenow', '0');
  await expect.poll(() => mockAside.dismissedHomeIds.has('po1')).toBe(false);
  const coming = page.getByRole('region', { name: 'Coming up' });
  await expect(coming.getByRole('listitem')).toHaveCount(4);
  await coming.getByRole('button', { name: '+1 more' }).click();
  await expect(coming.getByRole('listitem')).toHaveCount(5);
  const routines = page.getByRole('button', { name: 'Routines · 2' });
  const admin = page.getByRole('button', { name: 'Later & admin · 2' });
  await expect(routines).toHaveAttribute('aria-expanded', 'false');
  await expect(admin).toHaveAttribute('aria-expanded', 'false');
  await routines.click();
  await expect(page.getByText('Stretch break')).toBeVisible();
  await admin.click();
  await expect(admin).toHaveAttribute('aria-expanded', 'true');
  await expect(page.getByText('Torn jacket claim')).toBeVisible();
  await expect(page.getByText('Renew library card')).toBeVisible();
  await actions.getByRole('button', { name: /^Run due items/ }).click();
  await expect(draft).toHaveValue('Run due-handoff');
  await draft.fill('');
  await actions.getByRole('button', { name: /^Check mail/ }).click();
  await expect(draft).toHaveValue(/for deliveries, returns, refunds, and urgent personal admin$/);
  await draft.fill('');

  const booking = { id: 'cal:booking', source: 'Calendar', kind: 'event', title: 'Hotel stay', allDay: true, age: '22–23 Dec' };
  Object.assign(mockAside.homeSnapshot.personal, { overdue: [], needsMe: [], comingUp: [booking], routines: [], mailWatch: [], later: [] });
  await page.getByRole('button', { name: /^Refresh home/ }).click();
  await expect(personal.getByRole('complementary', { name: "Today's line" })).toBeVisible();
  await expect(personal.locator('#plan-0').getByText('All clear')).toBeVisible();
  await expect(coming.getByRole('heading', { name: 'Coming up' })).toBeVisible();
  await expect(coming.getByRole('checkbox')).toHaveCount(1);
  await expect(coming.getByText('22–23 Dec')).toBeVisible();
  await page.reload();
  // The init script deliberately opens Work on every new document.
  await page.getByRole('button', { name: 'Personal', exact: true }).click();
  await personal.locator('.trail-toggle').last().click();
  await expect(coming.getByRole('checkbox')).toHaveCount(1);
  await expect(coming.getByText('22–23 Dec')).toBeVisible();
  expect(mockAside.calls.some(call => call.method === 'POST' && call.path.startsWith('/api/home-snapshot/refresh'))).toBe(true);
  await page.getByRole('button', { name: 'Work', exact: true }).click();
  await work.locator('.trail-toggle').last().click();
  await work.getByRole('button', { name: /Bravo conversation/ }).click();
  await expect(page).toHaveURL(new RegExp(SESSION_B + '$'));
});
