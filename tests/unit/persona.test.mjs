import assert from 'node:assert/strict';
import test from 'node:test';
import { ASSISTANT_NAME, providerLabel } from '../../web/src/persona.ts';
import { readUserPhoto, saveUserPhoto } from '../../web/src/userPhoto.ts';

test('the assistant has one display name', () => {
  assert.equal(ASSISTANT_NAME, 'Aside');
});

test('replies keep their actual provider and OpenRouter model', () => {
  for (const [provider, model, expected] of [
    ['claude-code', 'opus', 'Claude'], ['google', 'flash', 'Gemini'], ['vertex-AI', 'pro', 'Gemini'],
    ['openai-codex', 'gpt', 'ChatGPT'], ['aside', undefined, 'Aside'],
    ['openrouter', 'vendor/model', 'vendor/model'], ['Custom', 'model', 'Custom'],
    [undefined, 'google/flash', 'Gemini'], [undefined, undefined, undefined],
  ]) assert.equal(providerLabel(provider, model), expected);
});

test('avatar storage tolerates blocked storage and ignores remote URLs', t => {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  t.after(() => {
    if (descriptor) Object.defineProperty(globalThis, 'localStorage', descriptor);
    else delete globalThis.localStorage;
  });
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, get() { throw new Error('Blocked'); } });
  assert.equal(readUserPhoto(), undefined);
  assert.equal(saveUserPhoto('data:image/png;base64,AA=='), false);
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem: () => 'https://example.invalid/photo' } });
  assert.equal(readUserPhoto(), undefined);
});
