import assert from 'node:assert/strict'
import test from 'node:test'

import {
  FAVORITE_MODELS_STORAGE_KEY,
  filterCatalogModels,
  groupModelsByProvider,
  isHiddenModel,
  loadFavorites,
  providerDisplayName,
  reorderFavorite,
  saveFavorites,
  seedFavorites,
  sortProviders,
  thinkingLabel,
  thinkingShortLabel,
  toggleFavorite,
  updateFavoritePreference,
} from '../../web/src/modelCatalog.ts'

function memoryStorage(initial = {}) {
  const store = new Map(Object.entries(initial))
  return {
    getItem(key) { return store.has(key) ? store.get(key) : null },
    setItem(key, value) { store.set(key, String(value)) },
  }
}

function model(provider, id, name, opts = {}) {
  return {
    provider,
    id,
    name,
    thinkingLevels: opts.thinkingLevels ?? ['low', 'medium', 'high'],
    supportsFastMode: opts.supportsFastMode ?? false,
  }
}

test('provider display names and ordering format known and unknown slugs cleanly', () => {
  assert.equal(providerDisplayName('claude-code'), 'Claude Code')
  assert.equal(providerDisplayName('openai-codex'), 'OpenAI Codex')
  assert.equal(providerDisplayName('vertex-AI'), 'Vertex AI')
  assert.equal(providerDisplayName('google'), 'Google AI')
  assert.equal(providerDisplayName('github-copilot'), 'GitHub Copilot')
  assert.equal(providerDisplayName('nvidia'), 'NVIDIA')
  assert.equal(providerDisplayName('custom-llm_api'), 'Custom LLM API')

  assert.deepEqual(
    sortProviders(['freefall', 'custom-provider', 'google', 'claude-code', 'vertex-AI', 'openai-codex']),
    ['claude-code', 'openai-codex', 'vertex-AI', 'google', 'freefall', 'custom-provider'],
  )
})

test('thinking labels map full and compact names accurately', () => {
  assert.equal(thinkingLabel('xhigh'), 'Extra high')
  assert.equal(thinkingShortLabel('xhigh'), 'X-High')
  assert.equal(thinkingShortLabel('minimal'), 'Min')
  assert.equal(thinkingShortLabel('medium'), 'Med')
  assert.equal(thinkingShortLabel('custom'), 'custom')
})

test('hidden model classifier keeps current flagships visible and collapses legacy, preview, and removed models', () => {
  const visible = [
    model('claude-code', 'claude-opus-5-6', 'Claude Opus 5.6'),
    model('claude-code', 'claude-sonnet-5-6', 'Claude Sonnet 5.6'),
    model('claude-code', 'claude-opus-5-5', 'Claude Opus 5.5', { supportsFastMode: true }),
    model('claude-code', 'claude-haiku-5-5', 'Claude Haiku 5.5'),
    model('openai-codex', 'gpt-6.3-astra', 'GPT-6.3 Astra', { supportsFastMode: true }),
    model('openai-codex', 'gpt-6.2-sol', 'GPT-6.2 Sol', { supportsFastMode: true }),
    model('openai-codex', 'gpt-6.2-astra', 'GPT-6.2 Astra', { supportsFastMode: true }),
    model('vertex-AI', 'gemini-4-neon', 'Gemini 4 Neon'),
    model('vertex-AI', 'gemini-4-hydrogen', 'Gemini 4 Hydrogen'),
    model('vertex-AI', 'gemini-4-carbon', 'Gemini 4 Carbon'),
    model('vertex-AI', 'gemini-helium', 'Gemini Helium'),
    model('vertex-AI', 'deepseek-v4.1-flash-maas', 'DeepSeek V4.1 Flash'),
    model('vertex-AI', 'glm-5.2-maas', 'GLM 5.2'),
    model('vertex-AI', 'gpt-oss-120b-maas', 'GPT-OSS 120B'),
    model('cursor', 'auto', 'Auto'),
    model('aside', 'normal', 'Normal', { thinkingLevels: ['off'] }),
    model('aside', 'instant', 'Instant', { thinkingLevels: ['off'] }),
    model('nvidia', 'nvidia/nemotron-3.5-super-vl-120b-a12b', 'Nemotron 3.5 Super VL 120B (Free)'),
    model('freefall', 'particle-1', 'Particle-1 · Agentastic (Free)'),
  ]
  for (const item of visible) {
    assert.equal(isHiddenModel(item, []), false, `${item.provider}/${item.id} should stay visible`)
  }

  const hidden = [
    model('claude-code', 'claude-fable-5-2', 'Claude Fable 5.2'),
    model('claude-code', 'claude-sonnet-5-5', 'Claude Sonnet 5.5'),
    model('github-copilot', 'claude-opus-5', 'Claude Opus 5'),
    model('github-copilot', 'claude-haiku-4.5', 'Claude Haiku 4.5'),
    model('openai-codex', 'gpt-5.6-sol', 'GPT-5.6 Sol'),
    model('openai-codex', 'gpt-6-astra', 'GPT-6 Astra'),
    model('openai-codex', 'gpt-6.1-sol', 'GPT-6.1 Sol'),
    model('google', 'gemini-2.5-pro', 'Gemini 2.5 Pro'),
    model('google', 'gemini-3.8-flash', 'Gemini 3.8 Flash'),
    model('google', 'gemini-3-flash-preview', 'Gemini 3 Flash Preview'),
    model('google', 'deep-research-preview-04-2026', 'Deep Research Preview'),
    model('google', 'gemini-robotics-er-2-preview', 'Gemini Robotics-ER 2 Preview'),
    model('google', 'gemma-4-31b-it', 'Gemma 4 31B IT'),
    model('google', 'gemini-flash-latest', 'Gemini Flash Latest'),
    model('google', 'gemini-flash-lite-latest', 'Gemini Flash-Lite Latest'),
    model('google', 'gemini-pro-latest', 'Gemini Pro Latest'),
    model('vertex-AI', 'deepseek-v4.1-flash-1017-maas', 'DeepSeek V4.1 Flash 1017'),
    model('nvidia', 'stepfun-ai/step-5-preview', 'Step 5 Preview'),
  ]
  for (const item of hidden) {
    assert.equal(isHiddenModel(item, []), true, `${item.provider}/${item.id} should be hidden`)
  }

  // Removed catalog entries hide even flagship models.
  assert.equal(isHiddenModel(visible[0], ['claude-opus-5-6']), true)
  assert.equal(isHiddenModel(visible[4], ['openai-codex/gpt-6.3-astra']), true)
})

test('first-run favorite seeding respects priority slots, Google fallback, removed list, and generic fallback', () => {
  const fullCatalog = [
    model('google', 'gemini-4-neon', 'Gemini 4 Neon'),
    model('vertex-AI', 'gemini-4-neon', 'Gemini 4 Neon'),
    model('openai-codex', 'gpt-6.2-sol', 'GPT-6.2 Sol'),
    model('openai-codex', 'gpt-6.3-astra', 'GPT-6.3 Astra'),
    model('claude-code', 'claude-opus-5-6', 'Claude Opus 5.6'),
  ]
  assert.deepEqual(seedFavorites(fullCatalog, []), [
    { provider: 'claude-code', modelId: 'claude-opus-5-6' },
    { provider: 'vertex-AI', modelId: 'gemini-4-neon' },
    { provider: 'openai-codex', modelId: 'gpt-6.3-astra' },
    { provider: 'openai-codex', modelId: 'gpt-6.2-sol' },
  ])

  // Without vertex-AI, falls back to google/gemini-4-neon and skips removed models.
  const withoutVertex = fullCatalog.filter(item => item.provider !== 'vertex-AI')
  assert.deepEqual(seedFavorites(withoutVertex, ['gpt-6.2-sol']), [
    { provider: 'claude-code', modelId: 'claude-opus-5-6' },
    { provider: 'google', modelId: 'gemini-4-neon' },
    { provider: 'openai-codex', modelId: 'gpt-6.3-astra' },
  ])

  // When no preferred models exist (e.g. test fixtures), seed first 3 non-removed models.
  const generic = [
    model('test', 'm1', 'Model One'),
    model('test', 'm2', 'Model Two'),
    model('test', 'm3', 'Model Three'),
    model('test', 'm4', 'Model Four'),
  ]
  assert.deepEqual(seedFavorites(generic, ['m2']), [
    { provider: 'test', modelId: 'm1' },
    { provider: 'test', modelId: 'm3' },
    { provider: 'test', modelId: 'm4' },
  ])
})

test('favorites storage loads, validates, deduplicates, and preserves explicit empty lists', () => {
  const emptyStore = memoryStorage()
  assert.equal(loadFavorites(emptyStore), null)

  saveFavorites([], emptyStore)
  assert.deepEqual(loadFavorites(emptyStore), [])

  const dirtyStore = memoryStorage({
    [FAVORITE_MODELS_STORAGE_KEY]: JSON.stringify([
      { provider: 'claude-code', modelId: 'claude-opus-5-6', thinkingLevel: 'high' },
      { provider: 'claude-code', modelId: 'claude-opus-5-6', thinkingLevel: 'low' },
      { provider: '', modelId: 'broken' },
      null,
      { provider: 'openai-codex', modelId: 'gpt-6.3-astra', thinkingLevel: 'xhigh', fastMode: true },
    ]),
  })
  assert.deepEqual(loadFavorites(dirtyStore), [
    { provider: 'claude-code', modelId: 'claude-opus-5-6', thinkingLevel: 'high' },
    { provider: 'openai-codex', modelId: 'gpt-6.3-astra', thinkingLevel: 'xhigh', fastMode: true },
  ])

  const brokenStore = memoryStorage({ [FAVORITE_MODELS_STORAGE_KEY]: '{not-json' })
  assert.equal(loadFavorites(brokenStore), null)
})

test('favorites toggle, reorder, and preference memory work cleanly', () => {
  const opus = model('claude-code', 'claude-opus-5-6', 'Claude Opus 5.6', { thinkingLevels: ['low', 'high'] })
  const astra = model('openai-codex', 'gpt-6.3-astra', 'GPT-6.3 Astra', { thinkingLevels: ['low', 'high', 'xhigh'], supportsFastMode: true })

  let list = toggleFavorite([], opus, { provider: 'claude-code', modelId: 'claude-opus-5-6', thinkingLevel: 'high', fastMode: false })
  assert.deepEqual(list, [{ provider: 'claude-code', modelId: 'claude-opus-5-6', thinkingLevel: 'high' }])

  list = toggleFavorite(list, astra, { provider: 'openai-codex', modelId: 'gpt-6.3-astra', thinkingLevel: 'xhigh', fastMode: true })
  assert.deepEqual(list, [
    { provider: 'claude-code', modelId: 'claude-opus-5-6', thinkingLevel: 'high' },
    { provider: 'openai-codex', modelId: 'gpt-6.3-astra', thinkingLevel: 'xhigh', fastMode: true },
  ])

  list = reorderFavorite(list, 1, -1)
  assert.equal(list[0].modelId, 'gpt-6.3-astra')
  assert.equal(list[1].modelId, 'claude-opus-5-6')

  // Boundary moves are no-ops.
  assert.deepEqual(reorderFavorite(list, 0, -1), list)
  assert.deepEqual(reorderFavorite(list, 1, 1), list)

  list = updateFavoritePreference(list, 'openai-codex', 'gpt-6.3-astra', { thinkingLevel: 'low', fastMode: false })
  assert.deepEqual(list[0], { provider: 'openai-codex', modelId: 'gpt-6.3-astra', thinkingLevel: 'low', fastMode: false })

  // Removing an existing favorite leaves the rest intact.
  list = toggleFavorite(list, astra)
  assert.deepEqual(list, [{ provider: 'claude-code', modelId: 'claude-opus-5-6', thinkingLevel: 'high' }])
})

test('catalog filtering hides legacy/removed when browsing, but searches everything when querying', () => {
  const items = [
    model('claude-code', 'claude-opus-5-6', 'Claude Opus 5.6'),
    model('claude-code', 'claude-fable-5-2', 'Claude Fable 5.2'),
    model('openai-codex', 'gpt-6.3-astra', 'GPT-6.3 Astra', { supportsFastMode: true }),
    model('openai-codex', 'gpt-6.1-sol', 'GPT-6.1 Sol', { supportsFastMode: true }),
    model('google', 'gemini-3-flash-preview', 'Gemini 3 Flash Preview'),
  ]

  const browse = filterCatalogModels(items, { query: '', provider: 'all', removed: ['gpt-6.1-sol'] })
  assert.equal(browse.isSearching, false)
  assert.deepEqual(browse.currentModels.map(item => item.id).sort(), ['claude-opus-5-6', 'gpt-6.3-astra'])
  assert.deepEqual(browse.hiddenModels.map(item => item.id).sort(), ['claude-fable-5-2', 'gemini-3-flash-preview', 'gpt-6.1-sol'])

  const grouped = groupModelsByProvider(browse.currentModels)
  assert.deepEqual(grouped.map(group => [group.label, group.models.length]), [
    ['Claude Code', 1],
    ['OpenAI Codex', 1],
  ])

  // Search reaches hidden & removed models and supports multi-token provider + capability queries.
  const searchRemoved = filterCatalogModels(items, { query: 'codex 6.1 fast', provider: 'all', removed: ['gpt-6.1-sol'] })
  assert.equal(searchRemoved.isSearching, true)
  assert.deepEqual(searchRemoved.currentModels.map(item => item.id), ['gpt-6.1-sol'])
  assert.deepEqual(searchRemoved.hiddenModels, [])

  // Provider chip restricts both browse and search.
  const claudeOnly = filterCatalogModels(items, { query: '', provider: 'claude-code', removed: [] })
  assert.deepEqual(claudeOnly.currentModels.map(item => item.id), ['claude-opus-5-6'])
  assert.deepEqual(claudeOnly.hiddenModels.map(item => item.id), ['claude-fable-5-2'])
})
