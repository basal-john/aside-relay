import type { AvailableModel, FavoriteModel } from './types';

export const MODEL_STORAGE_KEY = 'asideModel';
export const THINKING_STORAGE_KEY = 'asideThinkingLevel';
export const FAST_MODE_STORAGE_KEY = 'asideFastMode';
export const FAVORITE_MODELS_STORAGE_KEY = 'asideFavoriteModels';

export const THINKING_LABELS: Record<string, string> = {
  off: 'Off',
  minimal: 'Minimal',
  low: 'Low',
  medium: 'Medium',
  high: 'High',
  xhigh: 'Extra high',
  max: 'Max',
  ultra: 'Ultra',
};

export const THINKING_SHORT_LABELS: Record<string, string> = {
  off: 'Off',
  minimal: 'Min',
  low: 'Low',
  medium: 'Med',
  high: 'High',
  xhigh: 'X-High',
  max: 'Max',
  ultra: 'Ultra',
};

const PROVIDER_DISPLAY_NAMES: Record<string, string> = {
  'claude-code': 'Claude Code',
  'openai-codex': 'OpenAI Codex',
  'vertex-ai': 'Vertex AI',
  google: 'Google AI',
  'github-copilot': 'GitHub Copilot',
  nvidia: 'NVIDIA',
  aside: 'Aside',
  cursor: 'Cursor',
  freefall: 'Freefall',
  anthropic: 'Anthropic',
  openai: 'OpenAI',
  openrouter: 'OpenRouter',
};

const PROVIDER_ORDER = [
  'claude-code',
  'openai-codex',
  'vertex-ai',
  'google',
  'github-copilot',
  'nvidia',
  'aside',
  'cursor',
  'freefall',
];

const UPPERCASE_WORDS = new Set(['ai', 'api', 'llm', 'oss', 'vl', 'it']);

const SEED_FAVORITE_SLOTS: Array<Array<{ provider: string; modelId: string }>> = [
  [{ provider: 'claude-code', modelId: 'claude-opus-5-6' }],
  [{ provider: 'vertex-AI', modelId: 'gemini-4-neon' }, { provider: 'google', modelId: 'gemini-4-neon' }],
  [{ provider: 'openai-codex', modelId: 'gpt-6.3-astra' }],
  [{ provider: 'openai-codex', modelId: 'gpt-6.2-sol' }],
];

const LEGACY_OR_PREVIEW_ID_PATTERNS = [
  /(?:^|[-_/])preview(?:$|[-_/])/i,
  /deep-research/i,
  /robotics/i,
  /(?:^|\/)gemma-/i,
  /fable/i,
  /^gemini-2\./i,
  /^gemini-3(?:\.|-)/i,
  /^gpt-5\./i,
  /^gpt-6-/i,
  /^gpt-6\.1(?:$|-)/i,
  /^claude-haiku-4(?:\.|-)/i,
  /^claude-sonnet-5[-.]5$/i,
  /^claude-(?:opus|sonnet)-5$/i,
  /(?:flash|flash-lite|pro)-latest$/i,
  /-\d{4}-maas$/i,
];

const LEGACY_OR_PREVIEW_NAME_PATTERNS = [
  /\bpreview\b/i,
  /\bdeep research\b/i,
  /\brobotics\b/i,
  /^gemma\b/i,
  /\bfable\b/i,
];

export type StorageLike = Pick<Storage, 'getItem' | 'setItem'>;

export function modelKey(provider: string, modelId: string) {
  return `${provider}/${modelId}`;
}

export function thinkingLabel(level: string) {
  return THINKING_LABELS[level] ?? level;
}

export function thinkingShortLabel(level: string) {
  return THINKING_SHORT_LABELS[level] ?? THINKING_LABELS[level] ?? level;
}

export function defaultThinkingLevel(model: AvailableModel) {
  return model.thinkingLevels.includes('high') ? 'high' : model.thinkingLevels[0];
}

export function providerDisplayName(provider: string) {
  const known = PROVIDER_DISPLAY_NAMES[provider.toLowerCase()];
  if (known) return known;
  return provider
    .split(/[-_]+/)
    .filter(Boolean)
    .map(part => {
      const lower = part.toLowerCase();
      if (UPPERCASE_WORDS.has(lower)) return lower.toUpperCase();
      return part.charAt(0).toUpperCase() + part.slice(1);
    })
    .join(' ') || provider;
}

export function sortProviders(providers: string[]) {
  return [...new Set(providers)].sort((a, b) => {
    const ai = PROVIDER_ORDER.indexOf(a.toLowerCase());
    const bi = PROVIDER_ORDER.indexOf(b.toLowerCase());
    if (ai !== -1 || bi !== -1) {
      if (ai === -1) return 1;
      if (bi === -1) return -1;
      return ai - bi;
    }
    return providerDisplayName(a).localeCompare(providerDisplayName(b), 'en');
  });
}

function modelTierRank(model: AvailableModel): number {
  const lower = model.id.toLowerCase();
  if (lower.includes('claude-opus-5-6') || lower.includes('claude-opus-5.6')) return 10;
  if (lower.includes('claude-sonnet-5-6') || lower.includes('claude-sonnet-5.6')) return 20;
  if (lower.includes('claude-opus-5-5') || lower.includes('claude-opus-5.5')) return 30;
  if (lower.includes('claude-haiku-5-5') || lower.includes('claude-haiku-5.5')) return 40;
  if (lower.includes('claude-sonnet-5-5') || lower.includes('claude-sonnet-5.5')) return 50;
  if (lower === 'gemini-4-neon') return 10;
  if (lower === 'gemini-4-hydrogen') return 20;
  if (lower === 'gemini-4-carbon') return 30;
  if (lower === 'gemini-helium') return 40;
  if (lower === 'gpt-6.3-astra') return 10;
  if (lower === 'gpt-6.2-sol') return 20;
  if (lower === 'gpt-6.2-astra') return 30;
  if (lower === 'auto') return 5;
  if (lower === 'normal') return 10;
  if (lower === 'instant') return 20;
  return 100;
}

export function sortModels(models: AvailableModel[]) {
  return [...models].sort((first, second) => {
    const rankDiff = modelTierRank(first) - modelTierRank(second);
    if (rankDiff !== 0) return rankDiff;
    const firstVersion = first.name.match(/\d+(?:\.\d+)*/)?.[0] ?? '';
    const secondVersion = second.name.match(/\d+(?:\.\d+)*/)?.[0] ?? '';
    if (firstVersion !== secondVersion) {
      const versionDiff = secondVersion.localeCompare(firstVersion, 'en', { numeric: true });
      if (versionDiff !== 0) return versionDiff;
    }
    return first.name.localeCompare(second.name, 'en', { numeric: true });
  });
}

export function isHiddenModel(model: AvailableModel, removed: ReadonlySet<string> | readonly string[]) {
  const removedSet = removed instanceof Set ? removed : new Set(removed);
  if (removedSet.has(model.id) || removedSet.has(modelKey(model.provider, model.id))) return true;
  if (LEGACY_OR_PREVIEW_ID_PATTERNS.some(pattern => pattern.test(model.id))) return true;
  if (LEGACY_OR_PREVIEW_NAME_PATTERNS.some(pattern => pattern.test(model.name))) return true;
  return false;
}

export function seedFavorites(items: readonly AvailableModel[], removed: readonly string[] = []): FavoriteModel[] {
  const removedSet = new Set(removed);
  const eligible = items.filter(model => !removedSet.has(model.id) && !removedSet.has(modelKey(model.provider, model.id)));
  const seeded: FavoriteModel[] = [];
  const seen = new Set<string>();

  for (const candidates of SEED_FAVORITE_SLOTS) {
    for (const candidate of candidates) {
      const match = eligible.find(model => model.provider.toLowerCase() === candidate.provider.toLowerCase() && model.id === candidate.modelId);
      if (match) {
        const key = modelKey(match.provider, match.id);
        if (!seen.has(key)) {
          seen.add(key);
          seeded.push({ provider: match.provider, modelId: match.id });
        }
        break;
      }
    }
  }

  if (seeded.length > 0) return seeded.slice(0, 4);

  const fallbackPool = eligible.length > 0 ? eligible : items;
  return fallbackPool.slice(0, 3).map(model => ({ provider: model.provider, modelId: model.id }));
}

export function loadFavorites(storage: StorageLike | undefined = defaultStorage()): FavoriteModel[] | null {
  if (!storage) return null;
  let raw: string | null;
  try {
    raw = storage.getItem(FAVORITE_MODELS_STORAGE_KEY);
  } catch {
    return null;
  }
  if (raw === null) return null;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return null;
    const seen = new Set<string>();
    const result: FavoriteModel[] = [];
    for (const entry of parsed) {
      if (typeof entry !== 'object' || entry === null || Array.isArray(entry)) continue;
      const record = entry as Record<string, unknown>;
      if (typeof record.provider !== 'string' || !record.provider || typeof record.modelId !== 'string' || !record.modelId) continue;
      const key = modelKey(record.provider, record.modelId);
      if (seen.has(key)) continue;
      seen.add(key);
      const item: FavoriteModel = { provider: record.provider, modelId: record.modelId };
      if (typeof record.thinkingLevel === 'string' && record.thinkingLevel) item.thinkingLevel = record.thinkingLevel;
      if (typeof record.fastMode === 'boolean') item.fastMode = record.fastMode;
      result.push(item);
    }
    return result;
  } catch {
    return null;
  }
}

export function saveFavorites(favorites: readonly FavoriteModel[], storage: StorageLike | undefined = defaultStorage()): boolean {
  if (!storage) return false;
  try {
    storage.setItem(FAVORITE_MODELS_STORAGE_KEY, JSON.stringify(favorites));
    return true;
  } catch {
    return false;
  }
}

export function isFavorite(favorites: readonly FavoriteModel[], provider: string, modelId: string) {
  return favorites.some(item => item.provider === provider && item.modelId === modelId);
}

export function toggleFavorite(
  favorites: readonly FavoriteModel[],
  model: AvailableModel,
  current?: { provider: string; modelId: string; thinkingLevel: string; fastMode: boolean },
): FavoriteModel[] {
  const index = favorites.findIndex(item => item.provider === model.provider && item.modelId === model.id);
  if (index >= 0) {
    return [...favorites.slice(0, index), ...favorites.slice(index + 1)];
  }
  const entry: FavoriteModel = { provider: model.provider, modelId: model.id };
  if (current && current.provider === model.provider && current.modelId === model.id) {
    if (model.thinkingLevels.includes(current.thinkingLevel)) entry.thinkingLevel = current.thinkingLevel;
    if (model.supportsFastMode) entry.fastMode = current.fastMode;
  }
  return [...favorites, entry];
}

export function reorderFavorite(favorites: readonly FavoriteModel[], index: number, delta: -1 | 1): FavoriteModel[] {
  const target = index + delta;
  if (index < 0 || index >= favorites.length || target < 0 || target >= favorites.length) return [...favorites];
  const next = [...favorites];
  const [moved] = next.splice(index, 1);
  next.splice(target, 0, moved);
  return next;
}

export function updateFavoritePreference(
  favorites: readonly FavoriteModel[],
  provider: string,
  modelId: string,
  update: { thinkingLevel?: string; fastMode?: boolean },
): FavoriteModel[] {
  let changed = false;
  const next = favorites.map(entry => {
    if (entry.provider !== provider || entry.modelId !== modelId) return entry;
    const nextThinking = update.thinkingLevel ?? entry.thinkingLevel;
    const nextFast = update.fastMode ?? entry.fastMode;
    if (nextThinking === entry.thinkingLevel && nextFast === entry.fastMode) return entry;
    changed = true;
    return {
      ...entry,
      ...(nextThinking !== undefined ? { thinkingLevel: nextThinking } : {}),
      ...(nextFast !== undefined ? { fastMode: nextFast } : {}),
    };
  });
  return changed ? next : [...favorites];
}

export function matchesModelQuery(model: AvailableModel, rawQuery: string) {
  const tokens = rawQuery.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (tokens.length === 0) return true;
  const haystack = [
    model.name,
    model.id,
    model.provider,
    providerDisplayName(model.provider),
    model.supportsFastMode ? 'fast' : '',
  ].join(' ').toLowerCase();
  return tokens.every(token => haystack.includes(token));
}

export function filterCatalogModels(
  items: readonly AvailableModel[],
  options: { query: string; provider: string; removed: readonly string[] },
) {
  const { query, provider, removed } = options;
  const trimmed = query.trim();
  const providerFiltered = provider === 'all'
    ? items
    : items.filter(model => model.provider === provider);

  if (trimmed.length > 0) {
    const matched = sortModels(providerFiltered.filter(model => matchesModelQuery(model, trimmed)));
    return { currentModels: matched, hiddenModels: [] as AvailableModel[], isSearching: true };
  }

  const removedSet = new Set(removed);
  const currentModels: AvailableModel[] = [];
  const hiddenModels: AvailableModel[] = [];
  for (const model of providerFiltered) {
    if (isHiddenModel(model, removedSet)) hiddenModels.push(model);
    else currentModels.push(model);
  }
  return {
    currentModels: sortModels(currentModels),
    hiddenModels: sortModels(hiddenModels),
    isSearching: false,
  };
}

export function groupModelsByProvider(models: readonly AvailableModel[]) {
  const buckets = new Map<string, AvailableModel[]>();
  for (const model of models) {
    const list = buckets.get(model.provider);
    if (list) list.push(model);
    else buckets.set(model.provider, [model]);
  }
  return sortProviders([...buckets.keys()]).map(provider => ({
    provider,
    label: providerDisplayName(provider),
    models: sortModels(buckets.get(provider) ?? []),
  }));
}

function defaultStorage(): StorageLike | undefined {
  try {
    return typeof localStorage === 'undefined' ? undefined : localStorage;
  } catch {
    return undefined;
  }
}
