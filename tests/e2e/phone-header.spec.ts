import type { Page } from '@playwright/test';
import { test, expect, SESSION_A } from './fixture';

const SIZES = [{ width: 390, height: 844, safeTop: 47 }, { width: 440, height: 956, safeTop: 62 }] as const;

/** Resolves a CSS length expression to pixels inside the chat column. */
async function cssPixels(page: Page, value: string) {
  return page.evaluate(expression => {
    const probe = document.createElement('div');
    probe.style.cssText = `position:absolute;visibility:hidden;height:${expression}`;
    document.querySelector('[data-chat-main]')!.append(probe);
    const height = probe.getBoundingClientRect().height;
    probe.remove();
    return height;
  }, value);
}

for (const size of SIZES) {
  test(`phone chat header is one 44pt row at ${size.width}x${size.height}`, async ({ page }) => {
    await page.setViewportSize({ width: size.width, height: size.height });
    await page.goto(`/c/${SESSION_A}`);
    await page.evaluate(safeTop => document.documentElement.style.setProperty('--safe-top', `${safeTop}px`), size.safeTop);
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
    const header = page.locator('#header');
    const title = header.getByRole('button', { name: /Session options/ });
    await expect(title).toContainText('Alpha conversation');

    const safeTop = await cssPixels(page, 'var(--safe-top)');
    expect(safeTop).toBe(size.safeTop);
    const headerBox = (await header.boundingBox())!;
    expect(headerBox.height).toBeLessThanOrEqual(safeTop + 56);
    await expect(title).toContainText(/·/);
    await expect(header.getByRole('button', { name: /^(Change model|Model),/ })).toHaveCount(0);
    expect(await header.evaluate(element => getComputedStyle(element).borderBottomWidth)).toBe('1px');
    await expect.poll(async () => Math.abs(await cssPixels(page, 'var(--header-height)') - headerBox.height)).toBeLessThanOrEqual(1);

    const targets = header.getByRole('button');
    const boxes: { label: string; width: number; height: number; y: number }[] = [];
    for (const target of await targets.all()) {
      if (!await target.isVisible()) continue;
      const box = (await target.boundingBox())!;
      boxes.push({ label: (await target.getAttribute('aria-label')) ?? '', width: box.width, height: box.height, y: box.y });
    }
    expect(boxes.map(box => box.label)).toEqual(expect.arrayContaining(['Open conversations', 'Open browser', 'New chat']));
    for (const box of boxes) {
      expect(box.width, box.label).toBeGreaterThanOrEqual(44);
      expect(box.height, box.label).toBeGreaterThanOrEqual(44);
      expect(box.y + box.height, box.label).toBeLessThanOrEqual(headerBox.y + headerBox.height);
    }
    for (const label of ['Open conversations', 'Open browser', 'New chat']) {
      const box = boxes.find(item => item.label === label)!;
      expect([box.width, box.height], label).toEqual([44, 44]);
    }

    await title.click();
    await page.getByRole('menu', { name: 'Conversation options' }).getByRole('menuitem', { name: 'Change model' }).click();
    await expect(page.locator('[data-app-dialog]').getByRole('heading', { name: 'Models' })).toBeVisible();
  });
}
