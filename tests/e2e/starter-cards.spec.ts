import type { Page } from '@playwright/test';
import { test, expect, SESSION_A, type MockAside } from './fixture';

const CARD_MODEL = /^Model, Claude Opus \d\.\d · High$/;
const SAVED_MODEL = 'Model, GPT-6.1 Sol · High';
const PRESS = { delay: 80 };

const model = (page: Page) => page.getByRole('button', { name: /^Model,/ });
const draft = (page: Page) => page.getByRole('textbox', { name: 'Message' });
const newChat = (page: Page) => page.locator('#header').getByRole('button', { name: 'New chat' }).click();
/** The phone home has no New chat button in its header, so repeat it from the chats drawer. */
async function newChatFromDrawer(page: Page) {
  await page.getByRole('button', { name: 'Open conversations' }).click();
  await page.getByRole('dialog', { name: 'Conversation menu' }).getByRole('button', { name: 'New chat', exact: true }).click();
  await expect(page.getByRole('dialog', { name: 'Conversation menu' })).toHaveCount(0);
}
const runs = (mock: MockAside) => mock.socketMessages.filter(message => message.op === 'run');

async function pickModel(page: Page, name: RegExp) {
  await model(page).click();
  const sheet = page.getByRole('dialog', { name: 'Models' });
  await sheet.getByRole('button', { name }).first().click();
  await page.keyboard.press('Escape');
  await expect(sheet).toBeHidden();
}

test.beforeEach(async ({ page }) => {
  await page.clock.setFixedTime('2026-11-23T12:00:00');
});

test.describe('wide layout', () => {
  test.beforeEach(async ({ page }) => { await page.setViewportSize({ width: 1280, height: 900 }); });
  const cards = (page: Page) => page.getByRole('group', { name: 'Starter prompts' }).getByRole('button');

  test('the first tap after every New chat applies the card and its model', async ({ page, mockAside }) => {
    await page.goto(`/c/${SESSION_A}`);
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
    // Index 0 starts inside a chat. The rest repeat New chat from the blank page.
    for (let index = 0; index < 4; index++) {
      await newChat(page);
      await draft(page).focus();
      await expect(model(page)).toHaveAccessibleName(SAVED_MODEL);
      await cards(page).nth(index).click(PRESS);
      await expect(draft(page)).not.toHaveValue('');
      await expect(model(page)).toHaveAccessibleName(CARD_MODEL);
    }
    await page.getByRole('button', { name: 'Send message' }).click();
    await expect.poll(() => runs(mockAside).length).toBe(1);
    expect(runs(mockAside)[0]).toMatchObject({ model: expect.stringMatching(/^claude-code\/claude-opus-/), effort: 'high' });
  });

  test('a manual choice after a card stays until the next card tap', async ({ page }) => {
    await page.goto('/');
    await newChat(page);
    await cards(page).first().click(PRESS);
    await expect(model(page)).toHaveAccessibleName(CARD_MODEL);
    await pickModel(page, /GPT-6\.1 Sol/);
    await expect(model(page)).toHaveAccessibleName(SAVED_MODEL);
    await draft(page).fill('Edited by hand');
    await expect(model(page)).toHaveAccessibleName(SAVED_MODEL);
    await cards(page).nth(1).click(PRESS);
    await expect(model(page)).toHaveAccessibleName(CARD_MODEL);
    await newChat(page);
    await expect(model(page)).toHaveAccessibleName(SAVED_MODEL);
  });
});

test.describe('phone layout', () => {
  test.beforeEach(async ({ page }) => { await page.setViewportSize({ width: 390, height: 844 }); });

  test('the first card tap after New chat sends with the card model', async ({ page, mockAside }) => {
    await page.goto(`/c/${SESSION_A}`);
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
    await newChat(page);
    for (const [name, text] of [[/^Slack to-dos/, '/slack-sweep'], [/^Check work mail/, 'Check work mail for urgent messages and follow-ups']] as const) {
      await newChatFromDrawer(page);
      const actions = page.getByRole('button', { name: /^Action items/ });
      if (await actions.getAttribute('aria-expanded') !== 'true') await actions.click();
      await expect(model(page)).toHaveAccessibleName(SAVED_MODEL);
      await page.getByRole('button', { name }).click(PRESS);
      await expect(draft(page)).toHaveValue(text);
      await expect(model(page)).toHaveAccessibleName(CARD_MODEL);
    }
    await page.getByRole('button', { name: 'Send message' }).click();
    await expect.poll(() => runs(mockAside).length).toBe(1);
    expect(runs(mockAside)[0]).toMatchObject({ model: expect.stringMatching(/^claude-code\/claude-opus-/), effort: 'high' });
  });

  test('Start on the inspiration ticket sends with the model the picker shows', async ({ page, mockAside }) => {
    await page.goto('/');
    await newChatFromDrawer(page);
    await pickModel(page, /Claude Opus/);
    await expect(model(page)).toHaveAccessibleName(CARD_MODEL);
    await page.getByRole('button', { name: /^Start: / }).click(PRESS);
    await expect.poll(() => runs(mockAside).length).toBe(1);
    expect(runs(mockAside)[0]).toMatchObject({ model: expect.stringMatching(/^claude-code\/claude-opus-/), effort: 'high' });
  });
});
