import { test, expect } from '@playwright/test';
import { test as relayTest, isPhoneLayout } from './fixture';

relayTest.use({ serviceWorkers: 'block' });

const MAX_DIFFERENT_SHARE = 0.001;
const CHANNEL_TOLERANCE = 8;

for (const scheme of ['light', 'dark'] as const) {
  test(`the first painted frame matches the ${scheme} iOS launch image`, async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== 'mobile-webkit', 'Launch images exist only for iPhone screen sizes.');
    await page.setViewportSize({ width: 390, height: 844 });
    await page.emulateMedia({ colorScheme: scheme });
    await page.route('**/assets/*.js', route => route.abort());
    await page.goto('/');
    const { width, height } = page.viewportSize()!;
    const dpr = await page.evaluate(() => window.devicePixelRatio);
    const media = `(prefers-color-scheme: ${scheme}) and (device-width: ${width}px) and (device-height: ${height}px) and (-webkit-device-pixel-ratio: ${dpr}) and (orientation: portrait)`;
    const link = page.locator(`link[rel="apple-touch-startup-image"][media="${media}"]`);
    await expect(link).toHaveCount(1);
    const name = (await link.getAttribute('href'))!;
    const shot = (await page.screenshot({ animations: 'disabled' })).toString('base64');
    const share = await page.evaluate(async ({ shot, name, tolerance }) => {
      const pixels = async (src: string) => {
        const image = new Image();
        image.src = src;
        await image.decode();
        const canvas = document.createElement('canvas');
        canvas.width = image.naturalWidth;
        canvas.height = image.naturalHeight;
        const context = canvas.getContext('2d')!;
        context.drawImage(image, 0, 0);
        return context.getImageData(0, 0, canvas.width, canvas.height);
      };
      const [painted, launch] = await Promise.all([pixels(`data:image/png;base64,${shot}`), pixels(name)]);
      if (painted.width !== launch.width || painted.height !== launch.height) return 1;
      let different = 0;
      for (let i = 0; i < painted.data.length; i += 4) {
        if (Math.max(Math.abs(painted.data[i] - launch.data[i]), Math.abs(painted.data[i + 1] - launch.data[i + 1]), Math.abs(painted.data[i + 2] - launch.data[i + 2])) > tolerance) different++;
      }
      return different / (painted.width * painted.height);
    }, { shot, name, tolerance: CHANNEL_TOLERANCE });
    testInfo.annotations.push({ type: 'different pixel share', description: share.toFixed(5) });
    expect(share).toBeLessThan(MAX_DIFFERENT_SHARE);
  });
}

test('fresh native iOS paints a dark splash even when the device uses light mode', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'mobile-webkit', 'The native shell uses WebKit.');
  await page.emulateMedia({ colorScheme: 'light' });
  await page.addInitScript(() => { window.__ASIDE_NATIVE_IOS__ = true; });
  await page.route('**/assets/*.js', route => route.abort());
  await page.goto('/');
  await expect(page.locator('#boot')).toHaveCSS('background-color', 'rgb(0, 0, 0)');
  await expect(page.locator('#boot .boot-dark')).toBeVisible();
  await expect(page.locator('#boot .boot-light')).toBeHidden();
});

test('the dot ripple plays while the app scripts are still loading', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'mobile-webkit', 'WebKit holds the first paint of a page without text.');
  await page.route('**/assets/*.js', async route => {
    await new Promise(resolve => setTimeout(resolve, 2000));
    await route.continue();
  });
  await page.goto('/', { waitUntil: 'commit' });
  await page.waitForTimeout(1200);
  const state = await page.evaluate(() => ({
    rendered: (document.getElementById('root')?.childElementCount ?? 0) > 0,
    lit: [...document.querySelectorAll('#boot .boot-light .boot-dot')].filter(dot => parseFloat(getComputedStyle(dot).opacity) > 0.2).length,
  }));
  expect(state.rendered).toBe(false);
  expect(state.lit).toBeGreaterThan(0);
});

relayTest('Home ranks local starters, focuses a fresh draft and fits a 320px phone', async ({ page, mockAside }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.clock.setFixedTime('2026-11-23T08:00:00');
  mockAside.sessions[0].title = 'ABC-4978 release notes';
  mockAside.skills = [{ name: 'one-on-one-prep', path: 'user/one-on-one-prep' }];
  await page.goto('/');
  const group = page.getByRole('group', { name: 'Starter prompts' });
  const pills = group.getByRole('button');
  await expect(pills).toHaveCount(4);
  for (const [index, title] of ['ABC-4978', 'Check Slack', 'Team follow-ups', '1:1 prep'].entries()) await expect(pills.nth(index)).toHaveAccessibleName(title);
  const draft = page.getByRole('textbox', { name: 'Message' });
  await pills.first().click();
  await pills.first().click();
  await expect(draft).toHaveValue('Continue on ABC-4978: ');
  await expect(draft).toBeFocused();
  expect(await draft.evaluate(node => (node as HTMLTextAreaElement).selectionStart)).toBe('Continue on ABC-4978: '.length);
  await group.getByRole('button', { name: '1:1 prep' }).click();
  await expect(page.getByRole('button', { name: 'Remove one-on-one-prep' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Model, Claude Opus 5.5 · High', exact: true })).toBeVisible();
  await page.setViewportSize({ width: 320, height: 640 });
  await expect(page.getByRole('region', { name: 'Work focus' })).toBeVisible();
  await page.getByRole('button', { name: /^Action items/ }).click();
  await expect(page.getByRole('button', { name: /^Slack to-dos/ })).toBeVisible();
  await expect(page.locator('.saul-portrait')).toHaveCount(0);
  for (const control of await page.locator('main :is(button, textarea):visible').all()) {
    const box = await control.boundingBox();
    expect(box!.x).toBeGreaterThanOrEqual(0);
    expect(box!.x + box!.width).toBeLessThanOrEqual(320);
    expect(box!.width).toBeGreaterThanOrEqual(44);
    expect(box!.height).toBeGreaterThanOrEqual(44);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBe(0);
  expect(mockAside.socketMessages.filter(message => message.op === 'run')).toHaveLength(0);
});

relayTest('evenings and weekends surface personal starters without session context', async ({ page }) => {
  for (const time of ['2026-11-23T17:00:00', '2026-11-22T12:00:00']) {
    await page.clock.setFixedTime(time);
    await page.goto('/');
    if (await isPhoneLayout(page)) {
      await expect(page.getByRole('button', { name: 'Personal', exact: true })).toHaveAttribute('aria-pressed', 'true');
      await page.getByRole('button', { name: /^Action items/ }).click();
      await expect(page.getByRole('group', { name: 'Quick actions' }).getByRole('button')).toHaveText([/^Run due items/, /^Check mail/]);
    } else {
      const tiles = page.getByRole('group', { name: 'Starter prompts' }).getByRole('button');
      await expect(tiles).toHaveText(['Run due items', 'Check mail', "Leo's week", 'Discord news']);
    }
  }
});
