import * as stylex from '@stylexjs/stylex';
import { ChevronRight, CodeXml, File, FilePenLine, Globe, Search, Terminal, Workflow } from 'lucide-react';
import type { ReactNode } from 'react';
import type { LiveAssistant, LiveToolStep } from './types';
import { classifyTool, extractTodos, formatToolTarget, isStoppedReason, parseReasoningHeadline, shortDiffDir, splitReasoningSections, splitTail, summarizeEarlierSteps } from './quietChat';
import { tokens } from './tokens.stylex';

type FeedProps = {
  thinkingPhases?: string[];
  tools?: LiveToolStep[];
  progress?: ReturnType<typeof extractTodos>;
  live: boolean;
  showHeadline?: boolean;
  stopReason?: string;
  afterReasoning?: ReactNode;
};

const icons = { read: File, search: Search, shell: Terminal, fetch: Globe, edit: FilePenLine, agent: Workflow, tool: CodeXml };
const blue = 'var(--quiet-blue)';
const amber = 'var(--quiet-amber)';
const red = 'var(--quiet-red)';
const green = 'var(--quiet-green)';
const pulse = stylex.keyframes({ '0%, 100%': { opacity: 0.6 }, '50%': { opacity: 1 } });

/** Renders live activity and the compact additions to a committed Activity group. */
export function QuietFeed({ thinkingPhases = [], tools = [], progress, live, showHeadline = live, stopReason, afterReasoning }: FeedProps) {
  const phases = thinkingPhases.filter(phase => phase.trim());
  const headline = parseReasoningHeadline((showHeadline ? phases.at(-1) : phases[0]) ?? '', showHeadline);
  const thoughtLabel = phases.length > 1 ? `${phases.length} thoughts` : 'thought';
  const visibleTools = live ? tools : tools.filter(tool => tool.status === 'error' || tool.diff);
  const { earlier, tail } = splitTail(visibleTools);
  const stopped = isStoppedReason(stopReason);
  if (!headline && !(showHeadline && thinkingPhases.length) && !progress && !visibleTools.length && !stopped && !afterReasoning) return null;
  return <div {...stylex.props(styles.feed)}>
    {headline ? <details>
      <summary data-thought-disclosure="" {...stylex.props(styles.disclosure, showHeadline ? styles.reasoning : styles.pill)}>
        {showHeadline && <span {...stylex.props(styles.reasoningText)}>
          <span {...stylex.props(styles.thinking)}>Thinking: </span><strong>{headline.title}</strong>
          {headline.excerpt && <span {...stylex.props(styles.muted)}> · {headline.excerpt}</span>}
        </span>}
        <span {...stylex.props(styles.mono, styles.thoughtLabel)}>{thoughtLabel} <span aria-hidden="true">▾</span></span>
      </summary>
      <div {...stylex.props(styles.drawer)}>{phases.flatMap(splitReasoningSections).map(({ heading, body }, index) =>
        <p key={index} {...stylex.props(styles.thought)}>{heading && <strong {...stylex.props(styles.thoughtHeading)}>{heading}</strong>}{body}</p>)}</div>
    </details> : showHeadline && !!thinkingPhases.length && <span role="status" {...stylex.props(styles.thinking)}>Thinking…</span>}
    {afterReasoning}
    {progress && <div {...stylex.props(styles.progress)}>
      <strong {...stylex.props(styles.target, styles.progressLabel)} title={progress.current}>{progress.current ?? 'Tasks'}</strong>
      <div {...stylex.props(styles.bar)} role="progressbar" aria-label="Completed steps" aria-valuenow={progress.done} aria-valuemin={0} aria-valuemax={progress.total}>
        <div {...stylex.props(styles.barFill)} style={{ width: progress.done / progress.total * 100 + '%' }} />
      </div>
      <span {...stylex.props(styles.mono)}>{progress.done}/{progress.total}</span>
    </div>}
    {earlier.length > 0 && <details>
      <summary {...stylex.props(styles.disclosure, styles.pill)}><ChevronRight size={13} aria-hidden="true" />{summarizeEarlierSteps(earlier)}</summary>
      <div {...stylex.props(styles.steps, styles.foldedSteps)} role="group" aria-label="Earlier steps">{earlier.map(step => <ToolStep key={step.id} step={step} />)}</div>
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
  return <div role="status" {...stylex.props(styles.stopped)}><span {...stylex.props(styles.alertGlyph)} aria-hidden="true">!</span>Turn stopped</div>;
}

/** Keeps a tool error visible and exposes the bounded file preview on demand. */
function ToolStep({ step }: { step: LiveToolStep }) {
  const running = step.status === 'running';
  const failed = step.status === 'error';
  if (step.diff && !running && !failed) return <DiffCard diff={step.diff} />;
  const Icon = icons[step.category ?? 'tool'];
  const verb = step.title ?? classifyTool(step.name, undefined, step.status).verb;
  return <div {...stylex.props(styles.step, failed && styles.failed)}>
    <div {...stylex.props(styles.stepHeader)}>
      {running ? <span {...stylex.props(styles.dot)} aria-hidden="true" /> : <Icon size={14} {...stylex.props(styles.fixed)} aria-hidden="true" />}
      <span {...stylex.props(styles.verb, running && styles.thinking)}>{verb}</span>
      {step.target && <span {...stylex.props(styles.target, step.mono && styles.mono)} title={step.target}>{formatToolTarget(step.category, step.target)}</span>}
      {failed && <span {...stylex.props(styles.badge)}><span {...stylex.props(styles.alertGlyph)} aria-hidden="true">!</span>Failed</span>}
    </div>
    {failed && step.errorText && <p {...stylex.props(styles.errorText)}>{step.errorText}</p>}
    {step.diff && <DiffCard diff={step.diff} />}
  </div>;
}

/** Displays one compact file card with a unified preview when supplied. */
export function DiffCard({ diff }: { diff: NonNullable<LiveToolStep['diff']> }) {
  const file = diff.path.split('/').filter(Boolean).at(-1) ?? diff.path;
  const directory = shortDiffDir(diff.path);
  const chip = <>
    <FilePenLine size={13} {...stylex.props(styles.fixed)} aria-hidden="true" />
    <strong {...stylex.props(styles.diffFile)} title={diff.path}>{file}</strong>
    {directory && <span {...stylex.props(styles.target, styles.diffDir)} title={diff.path}>{directory}</span>}
    <span {...stylex.props(styles.diffCounts, styles.mono)}>
      <span {...stylex.props(styles.added)}>+{diff.added}</span><span {...stylex.props(styles.removed)}>−{diff.removed}</span>
    </span>
  </>;
  return diff.preview ? <details {...stylex.props(styles.diff)}>
    <summary {...stylex.props(styles.disclosure, styles.diffHeader)} aria-label={`Diff for ${file}, ${diff.added} added, ${diff.removed} removed`}>
      {chip}<ChevronRight size={12} {...stylex.props(styles.fixed)} aria-hidden="true" />
    </summary>
    <pre {...stylex.props(styles.preview)}>{diff.preview.split(/\r?\n/).map((line, index) => {
      const muted = line.startsWith('@@') || (index < 2 && /^(?:---|\+\+\+)(?: |$)/.test(line)) || line === '…';
      return <span key={index} {...stylex.props(styles.diffLine, muted ? styles.muted : line.startsWith('+') ? styles.previewAdded : line.startsWith('-') && styles.previewRemoved)}>{line}{'\n'}</span>;
    })}</pre>
  </details> : <div {...stylex.props(styles.diff, styles.diffHeader)}>{chip}</div>;
}

const styles = stylex.create({
  feed: { display: 'grid', gap: 5, minWidth: 0, marginBlock: 4, color: tokens.text, fontSize: '0.8125rem' },
  disclosure: { display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer', listStyle: 'none', minHeight: 28, maxWidth: '100%', overflowWrap: 'anywhere', '::-webkit-details-marker': { display: 'none' } },
  pill: { width: 'fit-content', boxSizing: 'border-box', padding: '3px 8px', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.controlBorder, borderRadius: 8, color: tokens.muted, backgroundColor: tokens.surfaceElevated },
  reasoning: { alignItems: 'baseline', justifyContent: 'space-between', gap: 8, color: tokens.text },
  reasoningText: { flex: 1, minWidth: 0, overflowWrap: 'anywhere' },
  thinking: { color: blue, fontWeight: 600 },
  thoughtLabel: { flexShrink: 0, color: tokens.muted, fontSize: '0.6875rem', whiteSpace: 'nowrap' },
  drawer: { borderLeftWidth: 2, borderLeftStyle: 'solid', borderLeftColor: tokens.border, borderRadius: '0 8px 8px 0', backgroundColor: tokens.surfaceElevated, padding: '8px 11px', margin: '4px 0 6px 8px', color: tokens.muted, maxHeight: 240, overflowY: 'auto' },
  thought: { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', margin: '0 0 8px', ':last-child': { marginBottom: 0 } },
  thoughtHeading: { display: 'block', color: tokens.text, fontWeight: 600, marginBottom: 2 },
  progress: { display: 'flex', alignItems: 'center', gap: 9, minHeight: 32, minWidth: 0, padding: '7px 10px', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.controlBorder, borderRadius: 9, backgroundColor: tokens.surfaceElevated, color: tokens.muted },
  progressLabel: { flex: 1, fontWeight: 600 },
  bar: { width: 44, height: 4, flexShrink: 0, borderRadius: 4, backgroundColor: tokens.border, overflow: 'hidden' },
  barFill: { height: '100%', backgroundColor: blue, borderRadius: 4 },
  steps: { display: 'grid', gap: 3, minWidth: 0 },
  foldedSteps: { borderLeftWidth: 1, borderLeftStyle: 'solid', borderLeftColor: tokens.border, marginLeft: 6, paddingLeft: 10, marginTop: 4 },
  step: { minWidth: 0, padding: '3px 6px', borderRadius: 6 },
  stepHeader: { display: 'flex', alignItems: 'center', gap: 7, minHeight: 22, minWidth: 0, color: tokens.muted },
  verb: { flexShrink: 0, maxWidth: '45%', overflowWrap: 'anywhere' },
  target: { minWidth: 0, overflow: 'hidden', whiteSpace: 'nowrap', textOverflow: 'ellipsis', color: tokens.text },
  dot: { width: 7, height: 7, flexShrink: 0, borderRadius: '50%', marginInline: '3px 4px', backgroundColor: blue, boxShadow: '0 0 0 3px #5e9cff33', animationName: { default: pulse, '@media (prefers-reduced-motion: reduce)': 'none' }, animationDuration: '1.2s', animationIterationCount: 'infinite' },
  fixed: { flexShrink: 0 },
  failed: { borderWidth: 1, borderStyle: 'solid', borderColor: 'color-mix(in srgb, var(--quiet-amber) 28%, transparent)', backgroundColor: 'color-mix(in srgb, var(--quiet-amber) 7%, transparent)', borderRadius: 8, padding: '6px 9px' },
  badge: { display: 'inline-flex', alignItems: 'center', gap: 4, color: amber, fontWeight: 600, fontSize: '0.6875rem', marginLeft: 'auto', flexShrink: 0 },
  alertGlyph: { display: 'inline-grid', placeItems: 'center', width: 13, height: 13, flexShrink: 0, borderWidth: 1, borderStyle: 'solid', borderColor: 'currentColor', borderRadius: '50%', fontFamily: 'var(--font-code)', fontSize: '0.625rem', lineHeight: 1 },
  errorText: { margin: '4px 0 0 21px', fontSize: '0.75rem', lineHeight: 1.45, color: 'color-mix(in srgb, var(--quiet-amber) 76%, var(--text))', overflowWrap: 'anywhere' },
  mono: { fontFamily: 'var(--font-code)', fontVariantNumeric: 'tabular-nums' },
  muted: { color: tokens.muted },
  diff: { width: '100%', minWidth: 0, borderWidth: 1, borderStyle: 'solid', borderColor: tokens.controlBorder, borderRadius: 8, backgroundColor: tokens.surfaceElevated, overflow: 'hidden' },
  diffHeader: { width: '100%', display: 'flex', alignItems: 'center', gap: 7, padding: '6px 10px', minHeight: 30, minWidth: 0, color: tokens.muted },
  diffFile: { whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', flexShrink: 1, minWidth: 0, maxWidth: '68%', color: tokens.text, fontWeight: 600 },
  diffDir: { flex: 1, color: tokens.muted, fontSize: '0.72rem' },
  diffCounts: { display: 'inline-flex', gap: 6, marginLeft: 'auto', flexShrink: 0, whiteSpace: 'nowrap' },
  added: { color: green },
  removed: { color: red },
  preview: { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontFamily: 'var(--font-code)', color: tokens.text, margin: 0, paddingBlock: 5, borderTopWidth: 1, borderTopStyle: 'solid', borderTopColor: tokens.border, backgroundColor: tokens.surface, maxHeight: 200, overflowY: 'auto' },
  diffLine: { display: 'block', paddingInline: 10 },
  previewAdded: { backgroundColor: 'color-mix(in srgb, var(--quiet-green) 12%, transparent)' },
  previewRemoved: { backgroundColor: 'color-mix(in srgb, var(--quiet-red) 12%, transparent)' },
  stopped: { display: 'flex', alignItems: 'center', gap: 7, borderWidth: 1, borderStyle: 'solid', borderColor: 'color-mix(in srgb, var(--quiet-red) 30%, transparent)', backgroundColor: 'color-mix(in srgb, var(--quiet-red) 8%, transparent)', color: red, borderRadius: 8, padding: '6px 9px', marginBlock: 4, fontWeight: 600 },
});
