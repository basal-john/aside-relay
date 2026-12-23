import { test, expect, SESSION_A } from './fixture';

test('a regular browser tab keeps opening files in a new tab', async ({ page, mockAside }) => {
  mockAside.messages.set(SESSION_A, [{ seq: 0, role: 'assistant', ts: Date.now(), blocks: [{ type: 'text', text: '[notes.md](notes.md)' }] }]);
  await page.context().route('**/file/notes.md', route => route.fulfill({ status: 200, contentType: 'text/plain', body: 'Notes' }));
  await page.goto(`/c/${SESSION_A}`);
  const popup = page.waitForEvent('popup');
  await page.getByRole('link', { name: 'notes.md' }).click();
  await expect(await popup).toHaveURL(`/api/sessions/${SESSION_A}/file/notes.md`);
  await expect(page.getByRole('button', { name: 'Close file' })).toHaveCount(0);
});
