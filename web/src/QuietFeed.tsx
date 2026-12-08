import * as stylex from '@stylexjs/stylex';
import { ChevronRight, CodeXml, File, FilePenLine, Globe, ListTodo, Search, Terminal, Workflow } from 'lucide-react';
import type { LiveAssistant, LiveToolStep } from './types';
import { classifyTool, extractTodos, isStoppedReason, parseReasoningHeadline, splitTail, summarizeEarlierSteps } from './quietChat';
import { tokens } from './tokens.stylex';

type FeedProps = {
  thinkingPhases?: string[];
  tools?: LiveToolStep[];
  progress?: ReturnType<typeof extractTodos>;
  live: boolean;
  showHeadline?: boolean;
  stopReason?: string;
};

const icons = { read: File, search: Search, shell: Terminal, fetch: Globe, edit: FilePenLine, agent: Workflow, tool: CodeXml };
const blue = 'var(--quiet-blue)';
const amber = 'var(--quiet-amber)';
const red = 'var(--quiet-red)';
const green = 'var(--quiet-green)';
const pulse = stylex.keyframes({ '0%, 100%': { opacity: 0.6 }, '50%': { opacity: 1 } });

/** Renders live activity and the compact additions to a committed Activity group. */
export function QuietFeed({ thinkingPhases = [], tools = [], progress, live, showHeadline = live, stopReason }: FeedProps) {
  const phases = thinkingPhases.filter(phase => phase.trim());
  const headline = parseReasoningHeadline((showHeadline ? phases.at(-1) : phases[0]) ?? '', showHeadline);
  const thoughtLabel = phases.length > 1 ? `${phases.length} thoughts` : 'thought';
  const visibleTools = live ? tools : tools.filter(tool => tool.status === 'error' || tool.diff);
  const { earlier, tail } = splitTail(visibleTools);
  const stopped = isStoppedReason(stopReason);
  if (!headline && !(showHeadline && thinkingPhases.length) && !progress && !visibleTools.length && !stopped) return null;
  return <div {...stylex.props(styles.feed)}>
    {headline ? <details>
      <summary {...stylex.props(styles.disclosure, showHeadline ? styles.reasoning : styles.pill)}>
        {showHeadline && <span {...stylex.props(styles.reasoningText)}>
          <span {...stylex.props(styles.thinking)}>Thinking: </span><strong>{headline.title}</strong>
          {headline.excerpt && <span {...stylex.props(styles.muted)}> · {headline.excerpt}</span>}
        </span>}
        <span {...stylex.props(styles.mono, styles.thoughtLabel)}>{thoughtLabel} <span aria-hidden="true">▾</span></span>
      </summary>
      <div {...stylex.props(styles.drawer)}>{phases.map((phase, index) => <p key={index} {...stylex.props(styles.thought)}>{phase}</p>)}</div>
    </details> : showHeadline && !!thinkingPhases.length && <span role="status" {...stylex.props(styles.thinking)}>Thinking…</span>}
    {progress && <div {...stylex.props(styles.progress)}>
      <ListTodo size={14} aria-hidden="true" />
      {progress.current && <span {...stylex.props(styles.target)}>{progress.current}</span>}
      <progress {...stylex.props(styles.bar)} aria-label="Completed steps" value={progress.done} max={progress.total} />
      <span {...stylex.props(styles.mono)}>{progress.done}/{progress.total}</span>
    </div>}
    {earlier.length > 0 && <details>
      <summary {...stylex.props(styles.disclosure, styles.pill)}><ChevronRight size={13} aria-hidden="true" />{summarizeEarlierSteps(earlier)}</summary>
      <div {...stylex.props(styles.steps)} role="group" aria-label="Earlier steps">{earlier.map(step => <ToolStep key={step.id} step={step} />)}</div>
    </details>}
    {tail.length > 0 && <div {...stylex.props(styles.steps)} role="group" aria-label="Recent steps">{tail.map(step => <ToolStep key={step.id} step={step} />)}</div>}
    {stopped && <StoppedTurn />}
  </div>;
}

/** Shows streamed activity next to the reply article. */
export function QuietLiveFeed({ assistant, isRunning }: { assistant: LiveAssistant; isRunning: boolean }) {
  const thinkingPhases = assistant.thinkingPhases?.length ? assistant.thinkingPhases : assistant.thinking ? [assistant.thinking] : undefined;
  return <QuietFeed
    thinkingPhases={thinkingPhases}
    tools={assistant.tools}
    progress={extractTodos(assistant)}
    live={isRunning || !assistant.done}
    showHeadline={!assistant.done && !assistant.text}
    stopReason={assistant.stopReason}
  />;
}

/** Marks an interrupted response even when it has no reply text. */
export function StoppedTurn() {
  return <div role="status" {...stylex.props(styles.stopped)}><span aria-hidden="true">!</span> Turn stopped</div>;
}

/** Keeps a tool error visible and exposes the bounded file preview on demand. */
function ToolStep({ step }: { step: LiveToolStep }) {
  const running = step.status === 'running';
  const failed = step.status === 'error';
  const Icon = icons[step.category ?? 'tool'];
  const verb = step.title ?? classifyTool(step.name, undefined, step.status).verb;
  const diff = step.diff;
  const path = diff?.path.split('/').filter(Boolean) ?? [];
  const file = path.at(-1) ?? diff?.path;
  const directory = path.slice(0, -1).join('/');
  const chip = diff && <><FilePenLine size={13} aria-hidden="true" /><strong>{file}</strong>
    {directory && <span {...stylex.props(styles.target, styles.muted)}>{directory}</span>}
    <span {...stylex.props(styles.added)}>+{diff.added}</span><span {...stylex.props(styles.removed)}>−{diff.removed}</span></>;
  return <div {...stylex.props(styles.step, failed && styles.failed)}>
    <div {...stylex.props(styles.stepHeader)}>
      {running ? <span {...stylex.props(styles.dot)} aria-hidden="true" /> : <Icon size={14} aria-hidden="true" />}
      <span {...stylex.props(styles.verb, running && styles.thinking)}>{verb}</span>
      {step.target && <span {...stylex.props(styles.target, step.mono && styles.mono)} title={step.target}>{step.target}</span>}
      {failed && <span {...stylex.props(styles.badge)}><span aria-hidden="true">!</span> Failed</span>}
    </div>
    {failed && step.errorText && <p {...stylex.props(styles.errorText)}>{step.errorText}</p>}
    {diff && (diff.preview ? <details {...stylex.props(styles.diff)}>
      <summary {...stylex.props(styles.disclosure, styles.pill, styles.mono)} aria-label={`Diff for ${file}, ${diff.added} added, ${diff.removed} removed`}>{chip}<ChevronRight size={12} aria-hidden="true" /></summary>
      <pre {...stylex.props(styles.preview)}>{diff.preview}</pre>
    </details> : <div {...stylex.props(styles.diff, styles.disclosure, styles.pill, styles.mono)}>{chip}</div>)}
  </div>;
}

const styles = stylex.create({
  feed: { display: 'grid', gap: 5, minWidth: 0, marginBlock: 4, color: tokens.text, fontSize: '0.8125rem' },
  disclosure: { display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer', listStyle: 'none', minHeight: 28, maxWidth: '100%', overflowWrap: 'anywhere', '::-webkit-details-marker': { display: 'none' } },
  pill: { width: 'fit-content', boxSizing: 'border-box', padding: '3px 8px', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.controlBorder, borderRadius: 8, color: tokens.muted, backgroundColor: tokens.surfaceElevated },
  reasoning: { justifyContent: 'space-between', gap: 8, color: tokens.text },
  reasoningText: { flex: 1, minWidth: 0, overflowWrap: 'anywhere' },
  thinking: { color: blue, fontWeight: 600 },
  thoughtLabel: { flexShrink: 0, color: tokens.muted, fontSize: '0.6875rem' },
  drawer: { borderLeftWidth: 2, borderLeftStyle: 'solid', borderLeftColor: tokens.border, paddingLeft: 10, marginBlock: 4, color: tokens.muted, maxHeight: 240, overflowY: 'auto' },
  thought: { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', marginBlock: '4px 8px' },
  progress: { display: 'flex', alignItems: 'center', gap: 8, minHeight: 27, color: tokens.muted },
  bar: { height: 5, minWidth: 32, maxWidth: 92, flex: 1, accentColor: blue },
  steps: { display: 'grid', gap: 3, minWidth: 0 },
  step: { minWidth: 0, padding: '3px 6px', borderRadius: 6 },
  stepHeader: { display: 'flex', alignItems: 'center', gap: 7, minHeight: 22, minWidth: 0, color: tokens.muted },
  verb: { flexShrink: 0, maxWidth: '45%', overflowWrap: 'anywhere' },
  target: { minWidth: 0, overflow: 'hidden', whiteSpace: 'nowrap', textOverflow: 'ellipsis', color: tokens.text },
  dot: { width: 7, height: 7, flexShrink: 0, borderRadius: '50%', marginInline: '3px 4px', backgroundColor: blue, boxShadow: '0 0 0 3px #5e9cff33', animationName: { default: pulse, '@media (prefers-reduced-motion: reduce)': 'none' }, animationDuration: '1.2s', animationIterationCount: 'infinite' },
  failed: { backgroundColor: '#f1c17c12' },
  badge: { color: amber, backgroundColor: '#f1c17c19', fontWeight: 600, fontSize: '0.6875rem', borderRadius: 5, padding: '2px 5px', marginLeft: 'auto', flexShrink: 0 },
  errorText: { margin: '2px 0 1px 21px', color: amber, overflowWrap: 'anywhere' },
  mono: { fontFamily: 'var(--font-code)', fontVariantNumeric: 'tabular-nums' },
  muted: { color: tokens.muted },
  diff: { marginLeft: 21, minWidth: 0 },
  added: { color: green },
  removed: { color: red },
  preview: { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontFamily: 'var(--font-code)', color: tokens.text, marginBlock: '4px 0', padding: 8, borderRadius: 8, backgroundColor: tokens.surface, maxHeight: 200, overflowY: 'auto' },
  stopped: { backgroundColor: '#ff969614', color: red, borderRadius: 7, padding: '6px 9px', marginBlock: 4, fontWeight: 600 },
});
