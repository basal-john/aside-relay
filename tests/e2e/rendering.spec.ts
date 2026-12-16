import { test, expect, SESSION_A } from './fixture';
import { VISUAL_NEEDS_YOU, VISUAL_SVG_SCRIPT } from '../fixtures/visuals';

test('HTML visual renders in a sandbox and can switch to compact source', async ({ page, mockAside }) => {
  const visualTitle = 'Interactive workflow';
  mockAside.messages.get(SESSION_A)!.push({ seq: 2, role: 'assistant', ts: Date.now(), responseId: 'visual-response', model: 'gpt-6.1-sol', provider: 'openai-codex', blocks: [{ type: 'text', text: '```visual\n<!doctype html><html><body><h1>' + visualTitle + '</h1></body></html>\n```' }] });
  await page.goto(`/c/${SESSION_A}`);
  const frame = page.getByTitle('HTML visual');
  await expect(frame).toBeVisible();
  await expect(frame).toHaveAttribute('sandbox', 'allow-scripts');
  await expect(frame).toHaveAttribute('referrerpolicy', 'no-referrer');
  await expect(frame).toHaveAttribute('src', '/visual-frame.html');
  await expect(frame.contentFrame().getByRole('heading', { name: visualTitle })).toBeVisible();
  await page.getByRole('button', { name: 'Show visual source' }).click();
  const source = page.getByRole('region', { name: 'Visual source' });
  await expect(source).toContainText(`<h1>${visualTitle}</h1>`);
  const typography = await source.evaluate(element => {
    const style = getComputedStyle(element);
    return { fontFamily: style.fontFamily, lineHeight: Number.parseFloat(style.lineHeight) / Number.parseFloat(style.fontSize) };
  });
  expect(typography.fontFamily).toContain('D2Coding');
  expect(typography.lineHeight).toBeLessThanOrEqual(1.45);
});

test('long unbroken content stays within the viewport and long history is virtualized', async ({ page, mockAside }) => {
  const messages = mockAside.messages.get(SESSION_A)!;
  for (let index = 2; index < 402; index += 1) messages.push({ seq: index, role: index % 2 ? 'assistant' : 'user', ts: Date.now() + index, responseId: index % 2 ? `response-${index}` : undefined, blocks: [{ type: 'text', text: index === 401 ? 'x'.repeat(3_000) : `Message ${index}` }] });
  await page.goto(`/c/${SESSION_A}`);
  await expect(page.getByRole('article', { name: 'Response' }).last()).toContainText('x'.repeat(80));
  const layout = await page.evaluate(() => ({ viewport: document.documentElement.clientWidth, scrollWidth: document.documentElement.scrollWidth, rendered: document.querySelectorAll('#messages article').length }));
  expect(layout.scrollWidth).toBeLessThanOrEqual(layout.viewport);
  expect(layout.rendered).toBeLessThan(80);
  const header = await page.locator('header').boundingBox();
  const composer = await page.locator('#composer').boundingBox();
  expect(header?.y).toBe(0);
  expect(composer && composer.y + composer.height).toBeLessThanOrEqual(await page.evaluate(() => innerHeight + 1));
});

// Regression: the native iPhone app (WKWebView) cancels every subframe navigation that is not a
// relay URL or about:blank, so srcdoc visuals (about:srcdoc) rendered as an empty card. Visuals
// must load from the relay's own sandboxed host page and render SVG, styles and scripts there.
for (const [name, html, expected] of [['svg-script', VISUAL_SVG_SCRIPT, 'Script ran: 4 feeders'], ['needs-you', VISUAL_NEEDS_YOU, 'Freshness check (new)']] as const) {
  test(`dark-theme ${name} visual renders non-empty from a same-origin frame, sized to its content`, async ({ page, mockAside }) => {
    await page.addInitScript(() => { if (window === window.top) localStorage.setItem('asideTheme', 'dark'); });
    mockAside.messages.get(SESSION_A)!.push({ seq: 2, role: 'assistant', ts: Date.now(), responseId: 'visual-fixture', blocks: [{ type: 'text', text: 'rules on live data.\n\n```visual\n' + html + '```\n\nSECTION 02' }] });
    await page.goto(`/c/${SESSION_A}`);
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
    const frame = page.getByTitle('HTML visual');
    await expect(frame).toBeVisible();
    expect(await frame.evaluate(element => ({ srcdoc: element.hasAttribute('srcdoc'), src: new URL((element as HTMLIFrameElement).src).origin === location.origin }))).toEqual({ srcdoc: false, src: true });
    const content = frame.contentFrame();
    await expect(content.getByText(expected)).toBeVisible();
    await expect.poll(() => content.locator('html').evaluate(element => getComputedStyle(element).getPropertyValue('--background').trim())).not.toBe('');
    const paint = await content.locator('body').evaluate((body: HTMLElement) => {
      const svg = document.querySelector('svg');
      const box = svg?.getBoundingClientRect();
      return { text: body.innerText.trim().length, color: getComputedStyle(body).color, background: getComputedStyle(document.documentElement).backgroundColor, svg: box ? box.width * box.height : -1, rects: document.querySelectorAll('svg rect').length };
    });
    expect(paint.text).toBeGreaterThan(20);
    expect(paint.color).not.toBe(paint.background);
    expect(paint.background).not.toBe('rgba(0, 0, 0, 0)');
    if (name === 'svg-script') { expect(paint.svg).toBeGreaterThan(0); expect(paint.rects).toBe(4); }
    // The card grows or shrinks to the visual instead of leaving a fixed blank area or clipping it.
    await expect.poll(async () => {
      const outer = await frame.evaluate(element => element.getBoundingClientRect().height);
      const inner = await content.locator('html').evaluate(element => Math.max(element.getBoundingClientRect().height, document.body.scrollHeight));
      return Math.abs(outer - inner) <= 2;
    }).toBe(true);
    await page.getByRole('button', { name: 'Show visual source' }).click();
    await expect(page.getByRole('region', { name: 'Visual source' })).toContainText('<style>');
    await page.getByRole('button', { name: 'Show visual preview' }).click();
    await expect(frame.contentFrame().getByText(expected)).toBeVisible();
  });
}
