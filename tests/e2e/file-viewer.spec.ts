import type { Page } from '@playwright/test';
import { test, expect, SESSION_A } from './fixture';

const FILES = `/api/sessions/${SESSION_A}/file/`;
const SCREENSHOTS = 'output/playwright/file-viewer';

/** A small PDF with one line of text per page. */
function pdf(pages: number) {
  const objects = ['', '<</Type/Catalog/Pages 2 0 R>>', '', '<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>'];
  const kids: string[] = [];
  for (let page = 1; page <= pages; page += 1) {
    const content = `BT /F1 60 Tf 80 600 Td (Page ${page}) Tj ET`;
    kids.push(`${objects.length} 0 R`);
    objects.push(`<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Resources<</Font<</F1 3 0 R>>>>/Contents ${objects.length + 1} 0 R>>`, `<</Length ${content.length}>>stream\n${content}\nendstream`);
  }
  objects[2] = `<</Type/Pages/Kids[${kids.join(' ')}]/Count ${pages}>>`;
  let body = '%PDF-1.4\n';
  const offsets = objects.slice(1).map((object, index) => { const offset = body.length; body += `${index + 1} 0 obj\n${object}\nendobj\n`; return offset; });
  const xref = body.length;
  body += `xref\n0 ${objects.length}\n0000000000 65535 f \n${offsets.map(offset => `${String(offset).padStart(10, '0')} 00000 n \n`).join('')}trailer<</Size ${objects.length}/Root 1 0 R>>\nstartxref\n${xref}\n%%EOF`;
  return body;
}

const LINKS = ['report.pdf', 'page.html', 'notes.md', 'chart.svg', 'bundle.zip', 'missing.pdf', 'broken.pdf', 'broken.png', 'slow.txt'];

test.beforeEach(async ({ page, mockAside }) => {
  // Expected here: missing files, and test scripts that the sandboxed HTML frame rightly blocks.
  mockAside.allowedConsoleErrors.push(/status of 404/, /Blocked script execution in .*sandboxed/);
  await page.addInitScript(() => {
    if (window !== window.top) return;
    window.__ASIDE_NATIVE_IOS__ = true;
    // Any full page load after the first one means a file replaced the chat.
    sessionStorage.loads = String(Number(sessionStorage.loads ?? 0) + 1);
    Object.defineProperty(navigator, 'canShare', { configurable: true, value: () => true });
    Object.defineProperty(navigator, 'share', { configurable: true, value: async ({ files }: { files: File[] }) => {
      Reflect.set(window, '__shared', [...(Reflect.get(window, '__shared') ?? []), files[0].name]);
      if (Reflect.get(window, '__rejectShare')) { Reflect.set(window, '__rejectShare', false); throw new DOMException('expired', 'NotAllowedError'); }
    } });
  });
  const filler = Array.from({ length: 40 }, (_, index) => `Paragraph ${index + 1} of a long answer.`);
  const links = LINKS.map(name => `[${name}](${name})`);
  mockAside.messages.set(SESSION_A, [
    { seq: 0, role: 'user', ts: Date.now(), blocks: [{ type: 'text', text: 'Make the files' }] },
    { seq: 1, role: 'assistant', ts: Date.now(), blocks: [{ type: 'text', text: [...filler, ...links, '[local](/Users/me/project/readme.md)', ...filler].join('\n\n') }] },
  ]);
  await page.route(`**${FILES}*`, route => {
    const name = new URL(route.request().url()).pathname.split('/').at(-1);
    const reply = (contentType: string, body: string) => route.fulfill({ status: 200, contentType, body });
    if (name === 'report.pdf') return reply('application/pdf', pdf(3));
    if (name === 'page.html') return reply('text/html', '<h1>HTML output</h1>');
    if (name === 'notes.md') return reply('text/markdown', '# Notes\n\nMarkdown output');
    if (name === 'chart.svg') return reply('image/svg+xml', '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="200"><rect width="300" height="200" fill="teal"/></svg>');
    if (name === 'bundle.zip') return reply('application/zip', 'PK');
    if (name === 'broken.pdf') return reply('application/pdf', 'not a pdf');
    if (name === 'broken.png') return reply('image/png', 'not an image');
    if (name === 'slow.txt') return; // Never answers, so the viewer stays in its loading state.
    return route.fulfill({ status: 404, json: { detail: 'not found' } });
  });
  await page.route('**/Users/**', route => route.fulfill({ status: 404, json: { detail: 'not found' } }));
});

async function openChat(page: Page) {
  await page.goto(`/c/${SESSION_A}`);
  const first = page.getByRole('link', { name: LINKS[0], exact: true });
  await expect(first).toBeAttached();
  await first.evaluate(element => element.scrollIntoView({ block: 'center' }));
  await expect(first).toBeInViewport();
}

const scrollTop = (page: Page) => page.locator('#messages [data-virtuoso-scroller]').evaluate(element => element.scrollTop);

async function openLink(page: Page, name: string) {
  const link = page.getByRole('link', { name, exact: true });
  await link.evaluate(element => element.scrollIntoView({ block: 'center' }));
  await page.waitForTimeout(150);
  const top = await scrollTop(page);
  await link.click();
  return top;
}

async function expectSameChat(page: Page, top: number) {
  await expect(page).toHaveURL(`/c/${SESSION_A}`);
  await page.waitForTimeout(200);
  expect(Math.abs(await scrollTop(page) - top)).toBeLessThanOrEqual(1);
  expect(await page.evaluate(() => sessionStorage.loads)).toBe('1');
}

const outputs: { name: string; close: string; check: (page: Page) => Promise<void> }[] = [
  { name: 'report.pdf', close: 'Close file', check: async page => {
    await expect(page.locator('[data-pdf-page]')).toHaveCount(3);
    await expect.poll(() => page.getByRole('img', { name: 'Page 1 of 3' }).evaluate(element => {
      const canvas = element as HTMLCanvasElement;
      if (!canvas.width) return false;
      const { data } = canvas.getContext('2d')!.getImageData(0, 0, canvas.width, canvas.height);
      return data.some((value, index) => index % 4 === 0 && value < 80 && data[index + 3] > 200);
    })).toBe(true);
    await page.getByRole('button', { name: 'Zoom in' }).click();
    await expect(page.getByRole('status', { name: 'Zoom 150%' })).toBeVisible();
  } },
  { name: 'page.html', close: 'Close file', check: page => expect(page.frameLocator('iframe[title="page.html"]').getByRole('heading', { name: 'HTML output' })).toBeVisible() },
  { name: 'notes.md', close: 'Close file', check: page => expect(page.getByText('Markdown output')).toBeVisible() },
  { name: 'chart.svg', close: 'Close image', check: page => expect.poll(() => page.getByRole('img', { name: 'Expanded attachment' }).evaluate(element => (element as HTMLImageElement).naturalWidth)).toBe(300) },
  { name: 'bundle.zip', close: 'Close file', check: page => expect(page.getByText('This file cannot be previewed here.')).toBeVisible() },
  { name: 'missing.pdf', close: 'Close file', check: page => expect(page.getByRole('alert')).toContainText('This file is not available') },
  { name: 'broken.pdf', close: 'Close file', check: page => expect(page.getByRole('alert')).toContainText('This PDF could not be displayed') },
  { name: 'broken.png', close: 'Close image', check: page => expect(page.getByRole('alert')).toContainText('This image could not be displayed') },
  { name: 'slow.txt', close: 'Close file', check: page => expect(page.getByRole('dialog').getByRole('status')).toHaveText('Loading…') },
  { name: 'local', close: 'Close file', check: page => expect(page.getByRole('alert')).toContainText('This file is not available') },
];

for (const { name, close, check } of outputs) {
  test(`${name} opens over the chat and closes back to the same place`, async ({ page }) => {
    await openChat(page);
    const top = await openLink(page, name);
    const button = page.getByRole('button', { name: close, exact: true });
    await expect(button).toBeVisible();
    await check(page);
    await expect(button).toBeInViewport({ ratio: 1 });
    const box = (await button.boundingBox())!;
    expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(44);
    await page.screenshot({ path: `${SCREENSHOTS}/${test.info().project.name}-${name}.png` });
    await button.click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expectSameChat(page, top);

    await openLink(page, name);
    await expect(button).toBeVisible();
    await page.evaluate(() => history.back());
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expectSameChat(page, top);
  });
}

test('the keyboard reaches the close button and Escape closes the file', async ({ page }) => {
  await openChat(page);
  const top = await openLink(page, 'notes.md');
  const button = page.getByRole('button', { name: 'Close file' });
  await expect(button).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await openLink(page, 'notes.md');
  await expect(button).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expectSameChat(page, top);
});

test('a notification route change closes the file and opens the other chat', async ({ page, mockAside }) => {
  const other = mockAside.sessions.find(session => session.id !== SESSION_A)!.id;
  await openChat(page);
  await openLink(page, 'notes.md');
  await expect(page.getByRole('button', { name: 'Close file' })).toBeVisible();
  // The iPhone app opens a tapped notification this way.
  await page.evaluate(path => { history.pushState({}, '', path); window.dispatchEvent(new PopStateEvent('popstate', { state: history.state })); }, `/c/${other}`);
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page).toHaveURL(`/c/${other}`);
  await expect(page.getByRole('link', { name: 'notes.md' })).toHaveCount(0);
});

test('saving shares the file and Download never leaves the Files screen', async ({ page }) => {
  await openChat(page);
  await openLink(page, 'report.pdf');
  await page.evaluate(() => Reflect.set(window, '__rejectShare', true));
  await page.getByRole('button', { name: 'Save or share file' }).click();
  await expect(page.getByText('The file is ready. Tap Save or share again.')).toBeVisible();
  await page.getByRole('button', { name: 'Save or share file' }).click();
  await expect.poll(() => page.evaluate(() => Reflect.get(window, '__shared'))).toEqual(['report.pdf', 'report.pdf']);

  await page.goto(`/files?session=${SESSION_A}`);
  await page.getByRole('link', { name: 'Download', exact: true }).click();
  await expect.poll(() => page.evaluate(() => Reflect.get(window, '__shared'))).toEqual(['result.txt']);
  await expect(page.getByRole('button', { name: 'Close files', exact: true })).toBeVisible();
  expect(await page.evaluate(() => sessionStorage.loads)).toBe('2');
});
