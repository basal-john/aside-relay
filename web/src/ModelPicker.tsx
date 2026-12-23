import { useEffect, useMemo, useRef, useState } from 'react';
import * as stylex from '@stylexjs/stylex';
import { Check, ChevronDown, ChevronRight, ChevronUp, Search, Star, X } from 'lucide-react';
import { parseModelConfig, parseModels } from './responses';
import { tokens } from './tokens.stylex';
import { ICON_STROKE } from './ui';
import { Dialog } from './Dialog';
import { Button } from './Button';
import {
  FAST_MODE_STORAGE_KEY,
  MODEL_STORAGE_KEY,
  THINKING_STORAGE_KEY,
  defaultThinkingLevel,
  filterCatalogModels,
  groupModelsByProvider,
  isFavorite,
  loadFavorites,
  modelKey,
  providerDisplayName,
  reorderFavorite,
  saveFavorites,
  seedFavorites,
  sortProviders,
  thinkingLabel,
  thinkingShortLabel,
  toggleFavorite,
  updateFavoritePreference,
} from './modelCatalog';
import type { Starter } from './Composer';
import type { AvailableModel, FavoriteModel, ModelConfig, UseChat } from './types';

export function useModelSelection(chat: UseChat, notify: (text: string, kind?: 'error' | 'success') => void, starter?: Starter) {
  const [catalog, setCatalog] = useState<{ sessionId?: string; items: AvailableModel[]; current: ModelConfig; removed: string[] }>();
  const [error, setError] = useState<string>();
  const [isUpdating, setUpdating] = useState(false);
  const generation = useRef(0);
  const mutation = useRef<{ controller: AbortController; version: number } | undefined>(undefined);
  const { sessionId, isReady, authError, request } = chat;
  const [revision, setRevision] = useState(0);
  const loaded = catalog?.sessionId === sessionId ? catalog : undefined;

  const [manuallyChanged, setManuallyChanged] = useState<Starter>();
  const preset = !sessionId && starter && starter !== manuallyChanged
    ? loaded?.items.find(model => model.provider === 'claude-code' && model.id === 'claude-opus-5-6') : undefined;
  const current = preset && loaded ? configureModel(preset, { ...loaded.current, thinkingLevel: 'high' }) : loaded?.current;

  useEffect(() => {
    const version = ++generation.current;
    const controller = new AbortController();
    setError(undefined);
    if (isReady && !authError) void load();
    return () => {
      generation.current += 1;
      controller.abort();
      const pending = mutation.current;
      if (pending) {
        pending.controller.abort();
        mutation.current = undefined;
        setUpdating(false);
      }
    };

    async function load() {
      try {
        const response = await request('/api/models' + (sessionId ? '?session_id=' + encodeURIComponent(sessionId) : ''), { signal: controller.signal });
        const result = parseModels(await response.json());
        if (controller.signal.aborted || version !== generation.current) return;
        const savedModel = !sessionId && readPreference(MODEL_STORAGE_KEY);
        const saved = !sessionId && result.items.find(model => savedModel ? `${model.provider}/${model.id}` === savedModel : model.id === result.current.modelId && model.provider === result.current.provider);
        const savedFastRaw = !sessionId ? readPreference(FAST_MODE_STORAGE_KEY) : null;
        const savedFastMode = savedFastRaw === 'true' ? true : savedFastRaw === 'false' ? false : result.current.fastMode;
        setCatalog({
          sessionId,
          ...result,
          current: saved
            ? configureModel(saved, {
              ...result.current,
              thinkingLevel: readPreference(THINKING_STORAGE_KEY) ?? result.current.thinkingLevel,
              fastMode: savedFastMode,
            })
            : result.current,
        });
      } catch {
        if (!controller.signal.aborted && version === generation.current) setError('Could not load models.');
      }
    }
  }, [sessionId, isReady, authError, request, revision]);

  async function select(model: AvailableModel, thinkingLevel?: string, fastMode?: boolean) {
    if (!loaded || mutation.current) return false;
    const owner = { controller: new AbortController(), version: ++generation.current };
    mutation.current = owner;
    setUpdating(true);
    const config = configureModel(model, {
      ...loaded.current,
      ...(thinkingLevel !== undefined ? { thinkingLevel } : {}),
      ...(fastMode !== undefined ? { fastMode } : {}),
    });
    setCatalog({ ...loaded, current: config });
    try {
      const nextCurrent = sessionId
        ? parseModelConfig(await (await request('/api/sessions/' + encodeURIComponent(sessionId) + '/model', {
          method: 'PUT', body: JSON.stringify(config),
          signal: AbortSignal.any([owner.controller.signal, AbortSignal.timeout(60_000)]),
        })).json())
        : config;
      if (owner.version !== generation.current || mutation.current !== owner) return false;
      setCatalog({ ...loaded, current: nextCurrent });
      setManuallyChanged(starter);
      if (!savePreference(nextCurrent)) notify('Model selected, but this choice could not be saved.', 'error');
      return true;
    } catch {
      if (owner.version === generation.current && mutation.current === owner) {
        setCatalog(loaded);
        notify('Could not update model settings. Try again.', 'error');
      }
      return false;
    } finally {
      if (mutation.current === owner) { mutation.current = undefined; setUpdating(false); }
    }
  }

  return {
    items: loaded?.items ?? [],
    removed: loaded?.removed ?? [],
    current,
    error,
    isUpdating,
    select,
    reload: () => setRevision(value => value + 1),
  };
}

function readPreference(key: string) {
  try { return localStorage.getItem(key); }
  catch { return null; }
}

function savePreference(current: ModelConfig) {
  try {
    localStorage.setItem(MODEL_STORAGE_KEY, `${current.provider}/${current.modelId}`);
    localStorage.setItem(THINKING_STORAGE_KEY, current.thinkingLevel);
    localStorage.setItem(FAST_MODE_STORAGE_KEY, String(current.fastMode));
    return true;
  } catch { return false; }
}

function configureModel(model: AvailableModel, current: ModelConfig): ModelConfig {
  return {
    provider: model.provider,
    modelId: model.id,
    thinkingLevel: model.thinkingLevels.includes(current.thinkingLevel) ? current.thinkingLevel : defaultThinkingLevel(model),
    fastMode: Boolean(model.supportsFastMode && current.fastMode),
  };
}

/** The display name of the selected model, or undefined while the catalog loads. */
export function modelName(selection: ReturnType<typeof useModelSelection>) {
  const current = selection.items.find(model => model.id === selection.current?.modelId && model.provider === selection.current.provider);
  return current?.name ?? selection.current?.modelId;
}

/** Short label for the selected model and reasoning effort. */
export function modelLabel(selection: ReturnType<typeof useModelSelection>) {
  const name = modelName(selection);
  const thinking = selection.current && thinkingLabel(selection.current.thinkingLevel);
  return name ? (thinking ? `${name} · ${thinking}` : name) : 'Loading…';
}

/** The Models sheet with an active model card, editable favorites, and a dedicated All models view. */
export function ModelSheet({ selection, disabled, isRunning, onClose }: {
  selection: ReturnType<typeof useModelSelection>; disabled: boolean; isRunning: boolean; onClose: () => void;
}) {
  const [view, setView] = useState<'main' | 'all'>('main');
  const [isEditingFavorites, setEditingFavorites] = useState(false);
  const [query, setQuery] = useState('');
  const [providerFilter, setProviderFilter] = useState('all');
  const [showHidden, setShowHidden] = useState(false);
  const [storedFavorites, setStoredFavorites] = useState<FavoriteModel[] | null>(() => loadFavorites());

  useEffect(() => {
    if (storedFavorites !== null || selection.items.length === 0) return;
    const seeded = seedFavorites(selection.items, selection.removed);
    setStoredFavorites(seeded);
    saveFavorites(seeded);
  }, [storedFavorites, selection.items, selection.removed]);

  const favorites = storedFavorites ?? [];
  const itemLookup = useMemo(() => {
    const map = new Map<string, AvailableModel>();
    for (const model of selection.items) map.set(modelKey(model.provider, model.id), model);
    return map;
  }, [selection.items]);

  const favoriteLookup = useMemo(() => {
    const map = new Map<string, FavoriteModel>();
    for (const entry of favorites) map.set(modelKey(entry.provider, entry.modelId), entry);
    return map;
  }, [favorites]);

  const resolvedFavorites = useMemo(() => {
    const list: Array<{ favorite: FavoriteModel; model: AvailableModel; index: number }> = [];
    favorites.forEach((favorite, index) => {
      const model = itemLookup.get(modelKey(favorite.provider, favorite.modelId));
      if (model) list.push({ favorite, model, index });
    });
    return list;
  }, [favorites, itemLookup]);

  const providers = useMemo(() => sortProviders(selection.items.map(model => model.provider)), [selection.items]);

  useEffect(() => {
    if (providerFilter !== 'all' && !providers.includes(providerFilter)) setProviderFilter('all');
  }, [providerFilter, providers]);

  const current = selection.current ? itemLookup.get(modelKey(selection.current.provider, selection.current.modelId)) : undefined;
  const activeKey = selection.current ? modelKey(selection.current.provider, selection.current.modelId) : undefined;
  const currentIsFavorite = current ? isFavorite(favorites, current.provider, current.id) : false;
  const effortTabIndex = Math.max(0, current?.thinkingLevels.indexOf(selection.current?.thinkingLevel ?? '') ?? 0);
  const locked = disabled || selection.isUpdating;

  function commitFavorites(next: FavoriteModel[]) {
    setStoredFavorites(next);
    saveFavorites(next);
  }

  function handleSelectModel(model: AvailableModel, returnToMain = false) {
    if (locked) return;
    const saved = favoriteLookup.get(modelKey(model.provider, model.id));
    const rememberedEffort = saved?.thinkingLevel && model.thinkingLevels.includes(saved.thinkingLevel)
      ? saved.thinkingLevel
      : undefined;
    const rememberedFast = saved?.fastMode !== undefined ? Boolean(model.supportsFastMode && saved.fastMode) : undefined;
    void selection.select(model, rememberedEffort, rememberedFast);
    if (returnToMain) setView('main');
  }

  function handleEffortChange(level: string) {
    if (!current || locked) return;
    void selection.select(current, level);
    if (currentIsFavorite) {
      commitFavorites(updateFavoritePreference(favorites, current.provider, current.id, { thinkingLevel: level }));
    }
  }

  function handleFastModeToggle() {
    if (!current || !selection.current || !current.supportsFastMode || locked) return;
    const nextFast = !selection.current.fastMode;
    void selection.select(current, selection.current.thinkingLevel, nextFast);
    if (currentIsFavorite) {
      commitFavorites(updateFavoritePreference(favorites, current.provider, current.id, { fastMode: nextFast }));
    }
  }

  function handleToggleStar(model: AvailableModel) {
    commitFavorites(toggleFavorite(favorites, model, selection.current));
  }

  function handleMoveFavorite(index: number, delta: -1 | 1) {
    commitFavorites(reorderFavorite(favorites, index, delta));
  }

  function handleRemoveFavorite(index: number) {
    const next = [...favorites.slice(0, index), ...favorites.slice(index + 1)];
    commitFavorites(next);
    if (next.length === 0) setEditingFavorites(false);
  }

  const catalogView = useMemo(
    () => filterCatalogModels(selection.items, { query, provider: providerFilter, removed: selection.removed }),
    [selection.items, query, providerFilter, selection.removed],
  );

  const groupedCurrent = useMemo(
    () => providerFilter === 'all' ? groupModelsByProvider(catalogView.currentModels) : [],
    [providerFilter, catalogView.currentModels],
  );
  const groupedHidden = useMemo(
    () => providerFilter === 'all' ? groupModelsByProvider(catalogView.hiddenModels) : [],
    [providerFilter, catalogView.hiddenModels],
  );

  function renderCatalogRow(model: AvailableModel, index: number) {
    const key = modelKey(model.provider, model.id);
    const selected = key === activeKey;
    const starred = favoriteLookup.has(key);
    return <div key={key} {...stylex.props(styles.catalogRow, index > 0 && styles.rowDivider, selected && styles.rowSelected)}>
      <button
        type="button"
        aria-pressed={selected}
        disabled={locked}
        {...stylex.props(styles.catalogRowSelect)}
        onClick={() => handleSelectModel(model, true)}
      >
        <span {...stylex.props(styles.rowName)}>{model.name}</span>
        <span {...stylex.props(styles.rowRightMeta)}>
          {model.supportsFastMode && <span {...stylex.props(styles.fastTag)}>Fast</span>}
          {selected && <Check size={17} strokeWidth={2.2} aria-hidden="true" {...stylex.props(styles.accentIcon)} />}
        </span>
      </button>
      <button
        type="button"
        aria-pressed={starred}
        aria-label={starred ? `Remove ${model.name} from favorites` : `Add ${model.name} to favorites`}
        {...stylex.props(styles.starButton, starred && styles.starButtonActive)}
        onClick={event => { event.stopPropagation(); handleToggleStar(model); }}
      >
        <Star size={17} strokeWidth={ICON_STROKE} fill={starred ? 'currentColor' : 'none'} aria-hidden="true" />
      </button>
    </div>;
  }

  function renderCatalogCollection(models: readonly AvailableModel[], grouped: ReturnType<typeof groupModelsByProvider>) {
    if (providerFilter === 'all') {
      return grouped.map(group => <section key={group.provider} aria-label={group.label} {...stylex.props(styles.providerSection)}>
        <div {...stylex.props(styles.providerHeader)}>
          <h3 {...stylex.props(styles.sectionTitle)}>{group.label}</h3>
          <span {...stylex.props(styles.providerCount)}>{group.models.length}</span>
        </div>
        <div {...stylex.props(styles.card)}>
          {group.models.map((model, index) => renderCatalogRow(model, index))}
        </div>
      </section>);
    }
    return <div {...stylex.props(styles.card)}>
      {models.map((model, index) => renderCatalogRow(model, index))}
    </div>;
  }

  const effortColumnCount = current ? (current.thinkingLevels.length > 6 ? 4 : current.thinkingLevels.length) : 1;

  return <Dialog
    key="models"
    title={view === 'all' ? 'All models' : 'Models'}
    closeLabel={view === 'main' ? 'Done' : undefined}
    back={view === 'all' ? { label: 'Models', onClick: () => setView('main') } : undefined}
    onClose={onClose}
  >
    {view === 'main' ? <>
      {isRunning && <p {...stylex.props(styles.note)}>Applies to your next response.</p>}
      {selection.error
        ? <p role="alert" {...stylex.props(styles.note)}>{selection.error} <Button onClick={selection.reload}>Try again</Button></p>
        : !selection.current && <p role="status" {...stylex.props(styles.note)}>Loading models…</p>}

      {current && selection.current && <section aria-label="Active model" {...stylex.props(styles.activeCard)}>
        <div {...stylex.props(styles.activeHeader)}>
          <div {...stylex.props(styles.activeTitleWrap)}>
            <span aria-hidden="true" {...stylex.props(styles.activeDot)} />
            <strong {...stylex.props(styles.activeName)}>{current.name}</strong>
          </div>
          <div {...stylex.props(styles.activeMeta)}>
            <span {...stylex.props(styles.activeProvider)}>{providerDisplayName(current.provider)}</span>
            {!currentIsFavorite && <button
              type="button"
              aria-label={`Add ${current.name} to favorites`}
              aria-pressed={false}
              {...stylex.props(styles.activeStarButton)}
              onClick={() => handleToggleStar(current)}
            >
              <Star size={16} strokeWidth={ICON_STROKE} aria-hidden="true" />
            </button>}
          </div>
        </div>

        <div {...stylex.props(styles.effortSection)}>
          <div {...stylex.props(styles.effortHeader)}>
            <span {...stylex.props(styles.effortLabel)}>Reasoning effort</span>
            <span {...stylex.props(styles.effortValue)}>{thinkingLabel(selection.current.thinkingLevel)}</span>
          </div>
          <div
            role="radiogroup"
            aria-label="Reasoning effort"
            style={{ gridTemplateColumns: `repeat(${effortColumnCount}, minmax(0, 1fr))` }}
            {...stylex.props(styles.effortTrack)}
          >
            {current.thinkingLevels.map((level, index, levels) => {
              const selected = selection.current?.thinkingLevel === level;
              return <button
                key={level}
                type="button"
                role="radio"
                aria-checked={selected}
                title={thinkingLabel(level)}
                tabIndex={index === effortTabIndex ? 0 : -1}
                disabled={disabled}
                aria-disabled={locked}
                {...stylex.props(styles.effortButton, levels.length >= 6 && styles.effortButtonCompact, selected && styles.effortButtonActive)}
                onClick={() => handleEffortChange(level)}
                onKeyDown={event => {
                  const offset = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
                  if (!offset) return;
                  event.preventDefault();
                  if (locked) return;
                  const next = (index + offset + levels.length) % levels.length;
                  event.currentTarget.parentElement?.querySelectorAll('button')[next]?.focus();
                  handleEffortChange(levels[next]);
                }}
              >
                {thinkingShortLabel(level)}
              </button>;
            })}
          </div>
        </div>

        {current.supportsFastMode && <div {...stylex.props(styles.fastRow)}>
          <div {...stylex.props(styles.fastCopy)}>
            <span {...stylex.props(styles.fastTitle)}>Fast mode</span>
            <span {...stylex.props(styles.fastSubtitle)}>Lower latency when supported</span>
          </div>
          <button
            type="button"
            role="switch"
            aria-label="Fast mode"
            aria-checked={selection.current.fastMode}
            disabled={disabled}
            aria-disabled={locked}
            {...stylex.props(styles.switchTrack, selection.current.fastMode && styles.switchTrackOn)}
            onClick={handleFastModeToggle}
          >
            <span aria-hidden="true" {...stylex.props(styles.switchThumb, selection.current.fastMode && styles.switchThumbOn)} />
          </button>
        </div>}
      </section>}

      {selection.items.length > 0 && <section aria-label="Favorites" {...stylex.props(styles.favoritesSection)}>
        <div {...stylex.props(styles.favoritesHeader)}>
          <h3 {...stylex.props(styles.sectionTitle)}>Favorites</h3>
          {(resolvedFavorites.length > 0 || isEditingFavorites) && <button
            type="button"
            {...stylex.props(styles.editButton)}
            onClick={() => setEditingFavorites(value => !value)}
          >
            {isEditingFavorites ? 'Done' : 'Edit'}
          </button>}
        </div>

        <div {...stylex.props(styles.card)}>
          {resolvedFavorites.length === 0 ? (
            <p {...stylex.props(styles.emptyFavorites)}>No favorite models yet. Star models in All models to pin them here.</p>
          ) : resolvedFavorites.map(({ favorite, model, index }, listIndex) => {
            const key = modelKey(model.provider, model.id);
            const selected = key === activeKey;
            const effectiveEffort = selected && selection.current
              ? selection.current.thinkingLevel
              : (favorite.thinkingLevel && model.thinkingLevels.includes(favorite.thinkingLevel)
                ? favorite.thinkingLevel
                : defaultThinkingLevel(model));
            const effectiveFast = model.supportsFastMode && (selected && selection.current ? selection.current.fastMode : Boolean(favorite.fastMode));
            const subtitle = `${providerDisplayName(model.provider)}${effectiveFast ? ' · Fast' : ''}`;

            if (isEditingFavorites) {
              return <div key={key} {...stylex.props(styles.favoriteEditRow, listIndex > 0 && styles.rowDivider)}>
                <div {...stylex.props(styles.favoriteCopy)}>
                  <strong {...stylex.props(styles.rowName)}>{model.name}</strong>
                  <span {...stylex.props(styles.favoriteSubtitle)}>{subtitle}</span>
                </div>
                <div {...stylex.props(styles.editActions)}>
                  <button
                    type="button"
                    aria-label={`Move ${model.name} up`}
                    disabled={index === 0}
                    {...stylex.props(styles.editIconButton)}
                    onClick={() => handleMoveFavorite(index, -1)}
                  >
                    <ChevronUp size={17} strokeWidth={ICON_STROKE} aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    aria-label={`Move ${model.name} down`}
                    disabled={index === favorites.length - 1}
                    {...stylex.props(styles.editIconButton)}
                    onClick={() => handleMoveFavorite(index, 1)}
                  >
                    <ChevronDown size={17} strokeWidth={ICON_STROKE} aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    aria-label={`Remove ${model.name} from favorites`}
                    {...stylex.props(styles.editIconButton, styles.removeButton)}
                    onClick={() => handleRemoveFavorite(index)}
                  >
                    <X size={16} strokeWidth={ICON_STROKE} aria-hidden="true" />
                  </button>
                </div>
              </div>;
            }

            return <button
              key={key}
              type="button"
              aria-pressed={selected}
              disabled={locked}
              {...stylex.props(styles.favoriteRow, listIndex > 0 && styles.rowDivider, selected && styles.rowSelected)}
              onClick={() => handleSelectModel(model)}
            >
              <span {...stylex.props(styles.favoriteCopy)}>
                <strong {...stylex.props(styles.rowName)}>{model.name}</strong>
                <span {...stylex.props(styles.favoriteSubtitle)}>{subtitle}</span>
              </span>
              <span {...stylex.props(styles.rowRightMeta)}>
                <span {...stylex.props(styles.favoriteEffort, selected && styles.favoriteEffortActive)}>{thinkingShortLabel(effectiveEffort)}</span>
                {selected && <Check size={17} strokeWidth={2.2} aria-hidden="true" {...stylex.props(styles.accentIcon)} />}
              </span>
            </button>;
          })}
        </div>
      </section>}

      {selection.items.length > 0 && <button
        type="button"
        {...stylex.props(styles.allModelsButton)}
        onClick={() => { setEditingFavorites(false); setView('all'); }}
      >
        <span {...stylex.props(styles.allModelsLeft)}>
          <Search size={17} strokeWidth={ICON_STROKE} aria-hidden="true" {...stylex.props(styles.mutedIcon)} />
          <span {...stylex.props(styles.allModelsLabel)}>All models</span>
        </span>
        <span {...stylex.props(styles.allModelsRight)}>
          <span {...stylex.props(styles.allModelsCount)}>{selection.items.length} total</span>
          <ChevronRight size={17} strokeWidth={ICON_STROKE} aria-hidden="true" {...stylex.props(styles.mutedIcon)} />
        </span>
      </button>}

      {selection.isUpdating && <p role="status" {...stylex.props(styles.updatingNote)}>Updating model settings…</p>}
    </> : <>
      <div {...stylex.props(styles.searchBar)}>
        <Search size={16} strokeWidth={ICON_STROKE} aria-hidden="true" {...stylex.props(styles.mutedIcon)} />
        <input
          type="search"
          value={query}
          onChange={event => setQuery(event.target.value)}
          placeholder="Search models or providers…"
          aria-label="Search models or providers"
          autoComplete="off"
          spellCheck={false}
          {...stylex.props(styles.searchInput)}
        />
        {query.length > 0 && <button
          type="button"
          aria-label="Clear search"
          {...stylex.props(styles.clearSearchButton)}
          onClick={() => setQuery('')}
        >
          <X size={15} strokeWidth={ICON_STROKE} aria-hidden="true" />
        </button>}
      </div>

      {providers.length > 1 && <div role="group" aria-label="Filter by provider" data-model-chips="" {...stylex.props(styles.chips)}>
        <button
          type="button"
          aria-pressed={providerFilter === 'all'}
          {...stylex.props(styles.chip, providerFilter === 'all' && styles.chipActive)}
          onClick={() => setProviderFilter('all')}
        >
          All
        </button>
        {providers.map(provider => <button
          key={provider}
          type="button"
          aria-pressed={providerFilter === provider}
          {...stylex.props(styles.chip, providerFilter === provider && styles.chipActive)}
          onClick={() => setProviderFilter(provider)}
        >
          {providerDisplayName(provider)}
        </button>)}
      </div>}

      {catalogView.currentModels.length > 0
        ? renderCatalogCollection(catalogView.currentModels, groupedCurrent)
        : catalogView.isSearching
          ? <p {...stylex.props(styles.emptySearch)}>No models match “{query.trim()}”.</p>
          : catalogView.hiddenModels.length === 0 && <p {...stylex.props(styles.emptySearch)}>No models available.</p>}

      {!catalogView.isSearching && catalogView.hiddenModels.length > 0 && <div {...stylex.props(styles.hiddenBlock)}>
        <button
          type="button"
          aria-expanded={showHidden}
          {...stylex.props(styles.hiddenToggle)}
          onClick={() => setShowHidden(value => !value)}
        >
          <span>{showHidden ? 'Hide' : 'Show'} older, preview &amp; hidden models ({catalogView.hiddenModels.length})</span>
          <ChevronDown size={16} strokeWidth={ICON_STROKE} aria-hidden="true" {...stylex.props(styles.chevron, showHidden && styles.chevronOpen)} />
        </button>
        {showHidden && <div {...stylex.props(styles.hiddenList)}>
          {renderCatalogCollection(catalogView.hiddenModels, groupedHidden)}
        </div>}
      </div>}
    </>}
  </Dialog>;
}

const styles = stylex.create({
  note: { color: tokens.muted, fontSize: '0.8125rem', lineHeight: 1.5, margin: '0 0 14px' },
  updatingNote: { color: tokens.muted, fontSize: '0.8125rem', lineHeight: 1.5, margin: '12px 2px 0' },
  activeCard: {
    backgroundColor: tokens.surface,
    borderWidth: 1,
    borderStyle: 'solid',
    borderColor: tokens.border,
    borderRadius: 18,
    padding: 14,
    marginBottom: 18,
  },
  activeHeader: {
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 10,
    marginBottom: 12,
  },
  activeTitleWrap: {
    display: 'flex',
    alignItems: 'center',
    gap: 8,
    minWidth: 0,
    flex: 1,
  },
  activeDot: {
    width: 7,
    height: 7,
    borderRadius: '50%',
    backgroundColor: tokens.indicator,
    flexShrink: 0,
  },
  activeName: {
    fontSize: '1.03125rem',
    fontWeight: 620,
    lineHeight: 1.3,
    color: tokens.text,
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    whiteSpace: 'nowrap',
    minWidth: 0,
  },
  activeMeta: {
    display: 'flex',
    alignItems: 'center',
    gap: 6,
    flexShrink: 0,
  },
  activeProvider: {
    fontSize: '0.8125rem',
    color: tokens.muted,
    whiteSpace: 'nowrap',
  },
  activeStarButton: {
    display: 'inline-flex',
    alignItems: 'center',
    justifyContent: 'center',
    width: 32,
    height: 32,
    borderRadius: 999,
    borderWidth: 0,
    padding: 0,
    backgroundColor: { default: 'transparent', ':hover': tokens.hover },
    color: tokens.muted,
  },
  effortSection: {
    display: 'grid',
    gap: 8,
  },
  effortHeader: {
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
  },
  effortLabel: {
    fontSize: '0.8125rem',
    color: tokens.muted,
  },
  effortValue: {
    fontSize: '0.8125rem',
    color: tokens.muted,
    fontWeight: 500,
    whiteSpace: 'nowrap',
  },
  effortTrack: {
    display: 'grid',
    gap: 2,
    padding: 3,
    borderRadius: 12,
    backgroundColor: tokens.canvas,
    borderWidth: 1,
    borderStyle: 'solid',
    borderColor: tokens.hairline,
  },
  effortButton: {
    minWidth: 0,
    minHeight: 38,
    padding: '0 4px',
    borderWidth: 0,
    borderRadius: 9,
    backgroundColor: { default: 'transparent', ':hover': tokens.hover },
    color: { default: tokens.muted, ':hover': tokens.text },
    fontSize: '0.8125rem',
    fontWeight: 500,
    whiteSpace: 'nowrap',
    overflow: 'hidden',
    textOverflow: 'ellipsis',
  },
  effortButtonCompact: {
    fontSize: '0.75rem',
    padding: '0 2px',
  },
  effortButtonActive: {
    backgroundColor: { default: tokens.text, ':hover': tokens.text },
    color: { default: tokens.canvas, ':hover': tokens.canvas },
    fontWeight: 600,
  },
  fastRow: {
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 12,
    marginTop: 12,
    paddingTop: 12,
    borderTopWidth: 1,
    borderTopStyle: 'solid',
    borderTopColor: tokens.hairline,
  },
  fastCopy: {
    display: 'grid',
    gap: 2,
    minWidth: 0,
  },
  fastTitle: {
    fontSize: '0.9375rem',
    fontWeight: 560,
    color: tokens.text,
  },
  fastSubtitle: {
    fontSize: '0.75rem',
    color: tokens.muted,
  },
  switchTrack: {
    position: 'relative',
    flexShrink: 0,
    width: 46,
    height: 28,
    padding: 3,
    borderWidth: 0,
    borderRadius: 999,
    backgroundColor: tokens.controlBorder,
    display: 'inline-flex',
    alignItems: 'center',
    transition: 'background-color 150ms ease',
  },
  switchTrackOn: {
    backgroundColor: tokens.indicator,
  },
  switchThumb: {
    width: 22,
    height: 22,
    borderRadius: '50%',
    backgroundColor: tokens.mediaWhite,
    boxShadow: '0 1px 3px rgb(0 0 0 / .24)',
    transform: 'translateX(0)',
    transition: 'transform 150ms ease',
  },
  switchThumbOn: {
    transform: 'translateX(18px)',
  },
  favoritesSection: {
    marginBottom: 14,
  },
  favoritesHeader: {
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
    padding: '0 4px',
    marginBottom: 8,
  },
  sectionTitle: {
    margin: 0,
    fontSize: '0.8125rem',
    fontWeight: 550,
    color: tokens.muted,
  },
  editButton: {
    minHeight: 32,
    padding: '4px 6px',
    borderWidth: 0,
    borderRadius: 8,
    backgroundColor: { default: 'transparent', ':hover': tokens.accentSoft },
    color: tokens.indicator,
    fontSize: '0.8125rem',
    fontWeight: 600,
  },
  card: {
    backgroundColor: tokens.surface,
    borderWidth: 1,
    borderStyle: 'solid',
    borderColor: tokens.border,
    borderRadius: 18,
    overflow: 'hidden',
  },
  rowDivider: {
    borderTopWidth: 1,
    borderTopStyle: 'solid',
    borderTopColor: tokens.hairline,
  },
  rowSelected: {
    backgroundColor: tokens.accentSoft,
  },
  favoriteRow: {
    width: '100%',
    minHeight: 58,
    padding: '11px 14px',
    borderWidth: 0,
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 12,
    backgroundColor: { default: 'transparent', ':hover': tokens.hover },
    color: tokens.text,
    textAlign: 'left',
  },
  favoriteEditRow: {
    minHeight: 58,
    padding: '8px 10px 8px 14px',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 10,
  },
  favoriteCopy: {
    display: 'grid',
    gap: 2,
    minWidth: 0,
    flex: 1,
  },
  rowName: {
    fontSize: '0.9375rem',
    fontWeight: 580,
    lineHeight: 1.3,
    color: tokens.text,
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    whiteSpace: 'nowrap',
    minWidth: 0,
  },
  favoriteSubtitle: {
    fontSize: '0.75rem',
    lineHeight: 1.3,
    color: tokens.muted,
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    whiteSpace: 'nowrap',
  },
  rowRightMeta: {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 8,
    flexShrink: 0,
  },
  favoriteEffort: {
    fontSize: '0.8125rem',
    fontWeight: 500,
    color: tokens.muted,
    whiteSpace: 'nowrap',
  },
  favoriteEffortActive: {
    color: tokens.indicator,
    fontWeight: 600,
  },
  accentIcon: {
    color: tokens.indicator,
    flexShrink: 0,
  },
  mutedIcon: {
    color: tokens.muted,
    flexShrink: 0,
  },
  editActions: {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 2,
    flexShrink: 0,
  },
  editIconButton: {
    display: 'inline-flex',
    alignItems: 'center',
    justifyContent: 'center',
    width: 36,
    height: 36,
    borderWidth: 0,
    borderRadius: 10,
    padding: 0,
    backgroundColor: { default: 'transparent', ':hover': tokens.hover },
    color: tokens.muted,
  },
  removeButton: {
    color: { default: tokens.muted, ':hover': tokens.danger },
  },
  emptyFavorites: {
    margin: 0,
    padding: '16px 14px',
    fontSize: '0.8125rem',
    lineHeight: 1.5,
    color: tokens.muted,
  },
  allModelsButton: {
    width: '100%',
    minHeight: 52,
    padding: '12px 14px',
    borderWidth: 1,
    borderStyle: 'solid',
    borderColor: tokens.border,
    borderRadius: 16,
    backgroundColor: { default: tokens.surface, ':hover': tokens.hover },
    color: tokens.text,
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 12,
  },
  allModelsLeft: {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 10,
    minWidth: 0,
  },
  allModelsLabel: {
    fontSize: '0.9375rem',
    fontWeight: 580,
    color: tokens.text,
  },
  allModelsRight: {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 6,
    flexShrink: 0,
  },
  allModelsCount: {
    fontSize: '0.8125rem',
    color: tokens.muted,
    fontVariantNumeric: 'tabular-nums',
  },
  searchBar: {
    display: 'flex',
    alignItems: 'center',
    gap: 8,
    minHeight: 44,
    padding: '0 12px',
    marginBottom: 12,
    borderWidth: 1,
    borderStyle: 'solid',
    borderColor: tokens.border,
    borderRadius: 14,
    backgroundColor: tokens.surface,
  },
  searchInput: {
    flex: 1,
    minWidth: 0,
    height: 42,
    borderWidth: 0,
    padding: 0,
    backgroundColor: 'transparent',
    color: tokens.text,
    fontSize: '1rem',
    outline: 'none',
  },
  clearSearchButton: {
    display: 'inline-flex',
    alignItems: 'center',
    justifyContent: 'center',
    width: 28,
    height: 28,
    borderWidth: 0,
    borderRadius: 999,
    padding: 0,
    backgroundColor: { default: tokens.hover, ':hover': tokens.controlBorder },
    color: tokens.muted,
    flexShrink: 0,
  },
  chips: {
    display: 'flex',
    alignItems: 'center',
    gap: 8,
    overflowX: 'auto',
    overscrollBehaviorX: 'contain',
    padding: '0 24px 2px 0',
    marginBottom: 14,
    touchAction: 'pan-x pan-y',
  },
  chip: {
    flexShrink: 0,
    minHeight: 34,
    padding: '0 14px',
    borderWidth: 1,
    borderStyle: 'solid',
    borderColor: tokens.border,
    borderRadius: 999,
    backgroundColor: { default: tokens.surface, ':hover': tokens.hover },
    color: { default: tokens.muted, ':hover': tokens.text },
    fontSize: '0.8125rem',
    fontWeight: 500,
    whiteSpace: 'nowrap',
  },
  chipActive: {
    backgroundColor: { default: tokens.text, ':hover': tokens.text },
    color: { default: tokens.canvas, ':hover': tokens.canvas },
    borderColor: tokens.text,
    fontWeight: 600,
  },
  providerSection: {
    marginBottom: 16,
  },
  providerHeader: {
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
    padding: '0 4px',
    marginBottom: 6,
  },
  providerCount: {
    fontSize: '0.75rem',
    color: tokens.muted,
    fontVariantNumeric: 'tabular-nums',
  },
  catalogRow: {
    display: 'flex',
    alignItems: 'center',
    minHeight: 48,
    backgroundColor: 'transparent',
  },
  catalogRowSelect: {
    flex: 1,
    minWidth: 0,
    minHeight: 48,
    padding: '10px 6px 10px 14px',
    borderWidth: 0,
    backgroundColor: { default: 'transparent', ':hover': tokens.hover },
    color: tokens.text,
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 10,
    textAlign: 'left',
  },
  fastTag: {
    fontSize: '0.75rem',
    fontWeight: 500,
    color: tokens.muted,
    whiteSpace: 'nowrap',
  },
  starButton: {
    flexShrink: 0,
    width: 44,
    height: 48,
    padding: 0,
    borderWidth: 0,
    display: 'inline-flex',
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: { default: 'transparent', ':hover': tokens.hover },
    color: tokens.muted,
  },
  starButtonActive: {
    color: tokens.indicator,
  },
  hiddenBlock: {
    marginTop: 8,
  },
  hiddenToggle: {
    width: '100%',
    minHeight: 44,
    padding: '10px 12px',
    borderWidth: 1,
    borderStyle: 'solid',
    borderColor: tokens.border,
    borderRadius: 14,
    backgroundColor: { default: 'transparent', ':hover': tokens.hover },
    color: tokens.muted,
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 10,
    fontSize: '0.8125rem',
    fontWeight: 550,
    textAlign: 'left',
  },
  chevron: {
    flexShrink: 0,
    transition: 'transform 150ms ease',
  },
  chevronOpen: {
    transform: 'rotate(180deg)',
  },
  hiddenList: {
    marginTop: 12,
  },
  emptySearch: {
    margin: '18px 4px',
    fontSize: '0.875rem',
    color: tokens.muted,
    textAlign: 'center',
  },
});
