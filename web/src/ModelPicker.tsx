import { useEffect, useRef, useState } from 'react';
import * as stylex from '@stylexjs/stylex';
import { Check } from 'lucide-react';
import { parseModelConfig, parseModels } from './responses';
import { tokens } from './tokens.stylex';
import { ICON_STROKE } from './ui';
import { Dialog } from './Dialog';
import { Button } from './Button';
import type { Starter } from './Composer';
import type { AvailableModel, ModelConfig, UseChat } from './types';

const MODEL_STORAGE_KEY = 'asideModel';
const THINKING_STORAGE_KEY = 'asideThinkingLevel';
const THINKING_LABELS: Record<string, string> = { off: 'Off', minimal: 'Minimal', low: 'Low', medium: 'Medium', high: 'High', xhigh: 'Extra high', max: 'Max', ultra: 'Ultra' };

export function useModelSelection(chat: UseChat, notify: (text: string, kind?: 'error' | 'success') => void, starter?: Starter) {
  const [catalog, setCatalog] = useState<{ sessionId?: string; items: AvailableModel[]; current: ModelConfig }>();
  const [error, setError] = useState<string>();
  const [isUpdating, setUpdating] = useState(false);
  const generation = useRef(0);
  const mutation = useRef<{ controller: AbortController; version: number } | undefined>(undefined);
  const { sessionId, isReady, authError, request } = chat;
  const [revision, setRevision] = useState(0);
  const loaded = catalog?.sessionId === sessionId ? catalog : undefined;

  const [manuallyChanged, setManuallyChanged] = useState<Starter>();
  const preset = !sessionId && starter && starter !== manuallyChanged
    ? loaded?.items.find(model => model.provider === 'claude-code' && model.id === 'claude-opus-5-5') : undefined;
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
        setCatalog({ sessionId, ...result, current: saved ? configureModel(saved, { ...result.current, thinkingLevel: readPreference(THINKING_STORAGE_KEY) ?? result.current.thinkingLevel }) : result.current });
      } catch {
        if (!controller.signal.aborted && version === generation.current) setError('Could not load models.');
      }
    }
  }, [sessionId, isReady, authError, request, revision]);

  async function select(model: AvailableModel, thinkingLevel?: string) {
    if (!loaded || mutation.current) return false;
    const owner = { controller: new AbortController(), version: ++generation.current };
    mutation.current = owner;
    setUpdating(true);
    const config = configureModel(model, thinkingLevel ? { ...loaded.current, thinkingLevel } : loaded.current);
    setCatalog({ ...loaded, current: config });
    try {
      const current = sessionId
        ? parseModelConfig(await (await request('/api/sessions/' + encodeURIComponent(sessionId) + '/model', {
          method: 'PUT', body: JSON.stringify(config),
          signal: AbortSignal.any([owner.controller.signal, AbortSignal.timeout(60_000)]),
        })).json())
        : config;
      if (owner.version !== generation.current || mutation.current !== owner) return false;
      setCatalog({ ...loaded, current });
      setManuallyChanged(starter);
      if (!savePreference(current)) notify('Model selected, but this choice could not be saved.', 'error');
      return true;
    } catch {
      if (owner.version === generation.current && mutation.current === owner) { setCatalog(loaded); notify('Could not update model settings. Try again.', 'error'); }
      return false;
    } finally {
      if (mutation.current === owner) { mutation.current = undefined; setUpdating(false); }
    }
  }

  return { items: loaded?.items ?? [], current, error, isUpdating, select, reload: () => setRevision(value => value + 1) };
}

function readPreference(key: string) {
  try { return localStorage.getItem(key); }
  catch { return null; }
}

function savePreference(current: ModelConfig) {
  try {
    localStorage.setItem(MODEL_STORAGE_KEY, `${current.provider}/${current.modelId}`);
    localStorage.setItem(THINKING_STORAGE_KEY, current.thinkingLevel);
    return true;
  } catch { return false; }
}

function configureModel(model: AvailableModel, current: ModelConfig): ModelConfig {
  return { provider: model.provider, modelId: model.id,
    thinkingLevel: model.thinkingLevels.includes(current.thinkingLevel) ? current.thinkingLevel : model.thinkingLevels.includes('high') ? 'high' : model.thinkingLevels[0],
    fastMode: model.supportsFastMode && current.fastMode };
}

/** The display name of the selected model, or undefined while the catalog loads. */
export function modelName(selection: ReturnType<typeof useModelSelection>) {
  const current = selection.items.find(model => model.id === selection.current?.modelId && model.provider === selection.current.provider);
  return current?.name ?? selection.current?.modelId;
}

/** Short label for the selected model and reasoning effort. */
export function modelLabel(selection: ReturnType<typeof useModelSelection>) {
  const name = modelName(selection);
  const thinking = selection.current && (THINKING_LABELS[selection.current.thinkingLevel] ?? selection.current.thinkingLevel);
  return name ? (thinking ? `${name} · ${thinking}` : name) : 'Loading…';
}

/** The Models sheet. The choice is saved on the device and used for every new chat until it is changed here. */
export function ModelSheet({ selection, disabled, isRunning, onClose }: {
  selection: ReturnType<typeof useModelSelection>; disabled: boolean; isRunning: boolean; onClose: () => void;
}) {
  const current = selection.items.find(model => model.id === selection.current?.modelId && model.provider === selection.current.provider);
  const priorities = [
    { id: 'gemini-4-neon', name: 'Gemini 4 Neon', role: 'Daily default' },
    { id: 'claude-opus-5-5', name: 'Claude Opus 5.5', role: 'Deep reasoning & judgment' },
    { id: 'gemini-3.8-flash', name: 'Gemini 3.8 Flash', role: 'Fast lightweight tasks' },
    { id: 'auto', name: 'Auto', provider: 'cursor', role: 'Cursor Auto' },
  ];
  const sorted = sortModels(selection.items);
  const everyday = new Map<AvailableModel, string>();
  for (const { id, name, role, provider } of priorities) {
    const matchProvider = (model: AvailableModel) => !provider || model.provider === provider;
    const model = sorted.find(model => matchProvider(model) && model.id === id)
      ?? sorted.find(model => matchProvider(model) && model.name.toLowerCase() === name.toLowerCase());
    if (model) everyday.set(model, role);
  }
  if (!everyday.size) sorted.slice(0, 3).forEach(model => everyday.set(model, model.provider));
  if (current && !everyday.has(current)) everyday.set(current, 'Current selection');
  const remaining = sorted.filter(model => !everyday.has(model));
  const providers = [...new Set(remaining.map(model => model.provider))];
  const effortTabIndex = Math.max(0, current?.thinkingLevels.indexOf(selection.current?.thinkingLevel ?? '') ?? 0);
  const locked = disabled || selection.isUpdating;

  function option(model: AvailableModel, role?: string) {
    const selected = model === current;
    return <button key={model.provider + '/' + model.id} type="button" aria-label={model.name + ', ' + model.provider} aria-pressed={selected} disabled={locked}
      {...stylex.props(styles.option, selected && styles.selected)} onClick={() => { onClose(); void selection.select(model); }}>
      <span {...stylex.props(styles.copy)}><strong {...stylex.props(styles.name)}>{model.name}</strong>{role && <small {...stylex.props(styles.role)}>{role}</small>}</span>
      {selected && <Check size={19} aria-hidden="true" strokeWidth={ICON_STROKE} />}
    </button>;
  }

  return <Dialog key="models" title="Models" onClose={onClose}>
    {isRunning && <p {...stylex.props(styles.note)}>Applies to your next response.</p>}
    {selection.error ? <p role="alert" {...stylex.props(styles.note)}>{selection.error} <Button onClick={selection.reload}>Try again</Button></p> : !selection.current && <p role="status" {...stylex.props(styles.note)}>Loading models…</p>}
    {current && selection.current && <div {...stylex.props(styles.reasoning)}>
      <span>Reasoning effort</span>
      <div role="radiogroup" aria-label="Reasoning effort" {...stylex.props(styles.efforts)}>
        {current.thinkingLevels.map((level, index, levels) => {
          const selected = selection.current?.thinkingLevel === level;
          return <button key={level} type="button" role="radio" aria-checked={selected} tabIndex={index === effortTabIndex ? 0 : -1} disabled={disabled} aria-disabled={locked}
            {...stylex.props(styles.effort, selected && styles.effortOn)}
            onClick={() => { if (!locked) void selection.select(current, level); }}
            onKeyDown={event => {
              const offset = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
              if (!offset) return;
              event.preventDefault();
              if (locked) return;
              const next = (index + offset + levels.length) % levels.length;
              event.currentTarget.parentElement?.querySelectorAll('button')[next]?.focus();
              void selection.select(current, levels[next]);
            }}>{THINKING_LABELS[level] ?? level}</button>;
        })}
      </div>
    </div>}
    {everyday.size > 0 && <section aria-label="Pinned / Everyday" {...stylex.props(styles.group)}>
      <h3 {...stylex.props(styles.provider)}>Pinned / Everyday</h3>
      <div {...stylex.props(styles.card)}>{[...everyday].map(([model, role]) => option(model, role))}</div>
    </section>}
    {remaining.length > 0 && <details open={selection.items.length <= 4} {...stylex.props(styles.card)}>
      <summary {...stylex.props(styles.summary)}>All models &amp; previews</summary>
      {providers.map(provider => <section key={provider} aria-label={provider} {...stylex.props(styles.group)}>
        <h3 {...stylex.props(styles.provider)}>{provider === 'openai-codex' ? 'OpenAI Codex' : provider === 'aside' ? 'Aside' : provider}</h3>
        {remaining.filter(model => model.provider === provider).map(model => option(model))}
      </section>)}
    </details>}
    {selection.isUpdating && <p role="status" {...stylex.props(styles.note)}>Updating model settings…</p>}
  </Dialog>;
}

function sortModels(models: AvailableModel[]) {
  const family = (model: AvailableModel) => model.name.match(/^[a-z]+/i)?.[0] ?? model.name;
  const families = [...new Set(models.map(family))];
  return [...models].sort((first, second) => families.indexOf(family(first)) - families.indexOf(family(second))
    || (second.name.match(/\d+(?:\.\d+)*/)?.[0] ?? '').localeCompare(first.name.match(/\d+(?:\.\d+)*/)?.[0] ?? '', 'en', { numeric: true }));
}

const styles = stylex.create({
  name: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', minWidth: 0 },
  note: { color: tokens.muted, fontSize: '0.8125rem', lineHeight: 1.5, margin: '0 0 14px' },
  group: { marginBottom: 16 },
  reasoning: { display: 'grid', gap: 8, marginBottom: 20, color: tokens.muted, fontSize: '.8125rem' },
  efforts: { display: 'flex', flexWrap: 'wrap', padding: 3, borderRadius: 20, backgroundColor: tokens.surface },
  effort: { minWidth: 44, flex: '1 0 auto', minHeight: 44, borderWidth: 0, borderRadius: 24, padding: '0 8px', backgroundColor: 'transparent', color: tokens.text, fontSize: '.8125rem' },
  effortOn: { backgroundColor: 'light-dark(#171717, #ffffff)', color: 'light-dark(#ffffff, #000000)' },
  copy: { minWidth: 0, display: 'grid', gap: 2 },
  role: { color: tokens.muted, fontSize: '.75rem' },
  card: { borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, backgroundColor: tokens.surface, borderRadius: 16, overflow: 'hidden' },
  summary: { minHeight: 44, padding: '12px', cursor: 'pointer', fontWeight: 600 },
  provider: { color: tokens.muted, fontSize: '0.75rem', fontWeight: 500, margin: '0 12px 6px' },
  option: { width: '100%', display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, minHeight: 44, padding: '10px 12px', borderWidth: 0, borderRadius: 12, backgroundColor: { default: 'transparent', ':hover': tokens.hover }, color: tokens.text, textAlign: 'left', fontSize: '0.9375rem' },
  selected: { backgroundColor: tokens.surface },
});
