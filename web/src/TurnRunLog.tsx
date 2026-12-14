import { useId, useState } from 'react';
import type { KeyboardEvent, ReactNode } from 'react';
import { Copy, GitBranch } from 'lucide-react';
import { DiffCard, QuietFeed } from './QuietFeed';
import { classifyTool, formatToolTarget } from './quietChat';
import type { committedQuietFeed } from './quietChat';
import { ICON_STROKE } from './ui';

const views = ['answer', 'run-log'] as const;
type View = (typeof views)[number];
type Filter = 'All' | 'Retried' | 'Python';

/** Keeps the complete answer and the settled activity in separate views of the same turn. */
export function TurnRunLog({ children, feed, rawActivity, onViewChange }: {
  children: ReactNode;
  feed: ReturnType<typeof committedQuietFeed>;
  rawActivity: ReactNode;
  onViewChange: () => void;
}) {
  const id = useId();
  const [view, setView] = useState<View>('answer');
  const [filter, setFilter] = useState<Filter>('All');
  const { tools, thinkingPhases } = feed;
  const steps = tools.map(step => ({
    step,
    isRetried: step.status === 'error',
    isPythonOrShell: step.category === 'shell' || step.name === 'repl' || /python|\.py\b/i.test(step.target ?? ''),
  }));
  const retried = steps.filter(entry => entry.isRetried);
  const python = steps.filter(entry => entry.isPythonOrShell);
  const filtered = { All: steps, Retried: retried, Python: python };
  const activeFilter = filtered[filter].length ? filter : 'All';
  const runLabel = steps.length ? `Run log (${steps.length})` : 'Run log';

  function selectView(next: View) {
    onViewChange();
    setView(next);
  }

  function navigateTabs(event: KeyboardEvent<HTMLDivElement>) {
    const tabs = event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]');
    const current = Array.from(tabs).indexOf(event.target as HTMLButtonElement);
    if (current < 0) return;
    const last = views.length - 1;
    const next = event.key === 'Home' ? 0
      : event.key === 'End' ? last
      : event.key === 'ArrowLeft' ? (current + last) % views.length
      : event.key === 'ArrowRight' ? (current + 1) % views.length
      : undefined;
    if (next === undefined) return;
    event.preventDefault();
    selectView(views[next]);
    tabs[next].focus();
  }

  return <div className="turn-log">
    <div className="turn-log-tabs" role="tablist" aria-label="Turn view" onKeyDown={navigateTabs}>
      {views.map(name => <button key={name} type="button" className="turn-log-tab" role="tab"
        id={`${id}-${name}-tab`} aria-selected={view === name} aria-controls={`${id}-${name}-panel`}
        tabIndex={view === name ? 0 : -1} onClick={() => selectView(name)}>
        {name === 'answer' ? 'Answer' : runLabel}
      </button>)}
    </div>
    <div id={`${id}-answer-panel`} role="tabpanel" aria-labelledby={`${id}-answer-tab`} hidden={view !== 'answer'}>
      {children}
    </div>
    <div id={`${id}-run-log-panel`} className="turn-log-panel" role="tabpanel" aria-labelledby={`${id}-run-log-tab`}
      tabIndex={0} hidden={view !== 'run-log'}>
      {steps.length > 0 && <div className="turn-log-filters" role="group" aria-label="Run log filters">
        {(Object.keys(filtered) as Filter[]).filter(name => filtered[name].length).map(name =>
          <button key={name} className="turn-log-filter" type="button" aria-pressed={activeFilter === name}
            title={name === 'Python' ? 'Includes shell commands and REPL steps' : undefined}
            onClick={() => { onViewChange(); setFilter(name); }}>
            <span>{name} ({filtered[name].length})</span>
          </button>)}
      </div>}
      <QuietFeed thinkingPhases={thinkingPhases} live={false} />
      {steps.length > 0 && <ol className="turn-log-steps" role="list" aria-label="Run steps">
        {filtered[activeFilter].map(({ step, isRetried }) => {
          const status = isRetried ? 'Recovered' : step.diff ? 'Edited' : 'Done';
          const verb = step.title ?? classifyTool(step.name, undefined, step.status).verb;
          return <li key={step.id} className="turn-log-step">
            <div className="turn-log-step-label">
              <span className="turn-log-status" data-status={status}>{status}</span>
              <strong>{verb}</strong>
              {step.target && <span className="turn-log-target" data-mono={!!step.mono} title={step.target}>
                {formatToolTarget(step.category, step.target)}
              </span>}
            </div>
            {isRetried && step.errorText && <p className="turn-log-error">{step.errorText}</p>}
            {step.diff && <DiffCard diff={step.diff} />}
          </li>;
        })}
      </ol>}
      <div className="turn-log-raw" role="group" aria-label="Tool activity">{rawActivity}</div>
    </div>
  </div>;
}

/** Keeps completion actions outside the selectable response article. */
export function TurnActions({ onSideChat, onCopy }: { onSideChat: () => void; onCopy: () => void }) {
  return <div className="turn-log-actions" role="group" aria-label="Response actions">
    <button className="turn-log-action" type="button" onClick={onSideChat}>
      <GitBranch size={16} strokeWidth={ICON_STROKE} aria-hidden="true" />Side chat
    </button>
    <button className="turn-log-action" type="button" onClick={onCopy}>
      <Copy size={16} strokeWidth={ICON_STROKE} aria-hidden="true" />Copy
    </button>
  </div>;
}
