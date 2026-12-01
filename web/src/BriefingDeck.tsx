import { useCallback, useEffect, useState } from 'react';
import * as stylex from '@stylexjs/stylex';
import { AnimatePresence, motion, useReducedMotion } from 'motion/react';
import { ChevronRight, X } from 'lucide-react';
import { tokens } from './tokens.stylex';
import { Button } from './Button';
import { Sheet } from './ui';
import { ICON_STROKE } from './ui';

export type BriefItem = {
  id: string;
  kind: 'needs_you' | 'worth_knowing' | 'moved_today' | string;
  kindLabel: string;
  title: string;
  detail: string;
  primaryLabel: string;
  action: 'open_session' | 'prefill' | string;
  prefill?: string;
  sessionId?: string | null;
  link?: string | null;
  source?: string;
  people?: string[];
  ts?: string;
};

type BriefPayload = {
  day: string;
  focus: BriefItem | null;
  items: BriefItem[];
  counts: { needsYou: number; worthKnowing: number; movedToday: number; total: number };
  generatedAt?: string;
};

type RequestFn = (path: string, init?: RequestInit) => Promise<Response>;

export function BriefingDeck({
  request,
  onPrefill,
  onOpenSession,
}: {
  request: RequestFn;
  onPrefill: (text: string) => void;
  onOpenSession: (sessionId: string) => void;
}) {
  const shouldReduceMotion = useReducedMotion();
  const [brief, setBrief] = useState<BriefPayload>();
  const [isLoading, setLoading] = useState(true);
  const [isLedgerOpen, setLedgerOpen] = useState(false);
  const [isDismissing, setDismissing] = useState(false);

  const load = useCallback(async () => {
    try {
      const response = await request('/api/home/brief', { cache: 'no-store' });
      if (!response.ok) throw new Error('brief unavailable');
      const payload = await response.json() as BriefPayload;
      setBrief(payload);
    } catch {
      setBrief(undefined);
    } finally {
      setLoading(false);
    }
  }, [request]);

  useEffect(() => { void load(); }, [load]);

  async function dismiss(ids: string[]) {
    if (!ids.length || isDismissing) return;
    setDismissing(true);
    try {
      const response = await request('/api/home/brief/dismiss', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ids }),
      });
      if (!response.ok) throw new Error('dismiss failed');
      setBrief(await response.json() as BriefPayload);
    } catch {
      await load();
    } finally {
      setDismissing(false);
    }
  }

  function runPrimary(item: BriefItem) {
    if (item.action === 'open_session' && item.sessionId) {
      onOpenSession(item.sessionId);
      return;
    }
    if (item.prefill) onPrefill(item.prefill);
  }

  if (isLoading) {
    return <div aria-busy="true" {...stylex.props(styles.wrap)}>
      <span className="sr-only" role="status">Loading today's brief…</span>
      <div aria-hidden="true" {...stylex.props(styles.skeleton)} />
    </div>;
  }

  if (!brief || brief.counts.total === 0) return null;

  const focus = brief.focus;
  const ledgerLabel = [
    brief.counts.needsYou ? `${brief.counts.needsYou} waiting` : '',
    brief.counts.worthKnowing ? `${brief.counts.worthKnowing} to know` : '',
    brief.counts.movedToday ? `${brief.counts.movedToday} moved` : '',
  ].filter(Boolean).join(' · ') || `${brief.counts.total} today`;

  return <>
    <div {...stylex.props(styles.wrap)}>
      <AnimatePresence mode="wait" initial={false}>
        {focus && <motion.article
          key={focus.id}
          {...stylex.props(styles.card)}
          initial={shouldReduceMotion ? { opacity: 0 } : { opacity: 0, y: 8 }}
          animate={{ opacity: 1, y: 0 }}
          exit={shouldReduceMotion ? { opacity: 0 } : { opacity: 0, y: -6 }}
          transition={{ duration: shouldReduceMotion ? .12 : .2 }}
        >
          <div {...stylex.props(styles.cardTop)}>
            <span {...stylex.props(styles.kind, focus.kind === 'needs_you' && styles.kindNeeds, focus.kind === 'worth_knowing' && styles.kindKnow, focus.kind === 'moved_today' && styles.kindMoved)}>{focus.kindLabel}</span>
            {focus.source && <span {...stylex.props(styles.source)}>{focus.source}</span>}
          </div>
          <h2 {...stylex.props(styles.title)}>{focus.title}</h2>
          {focus.detail && <p {...stylex.props(styles.detail)}>{focus.detail}</p>}
          <div {...stylex.props(styles.actions)}>
            <Button variant="primary" disabled={isDismissing} onClick={() => runPrimary(focus)}>{focus.primaryLabel}</Button>
            <Button disabled={isDismissing} onClick={() => { void dismiss([focus.id]); }}>Mark seen</Button>
          </div>
        </motion.article>}
      </AnimatePresence>
      <button type="button" {...stylex.props(styles.ledgerBar)} onClick={() => setLedgerOpen(true)}>
        <span>Today's ledger</span>
        <span {...stylex.props(styles.ledgerMeta)}>{ledgerLabel}<ChevronRight size={16} strokeWidth={ICON_STROKE} aria-hidden="true" /></span>
      </button>
    </div>
    <AnimatePresence>{isLedgerOpen && <Sheet key="ledger" title="Today's ledger" onClose={() => setLedgerOpen(false)}>
      <div {...stylex.props(styles.ledgerList)}>
        {brief.items.map(item => <button key={item.id} type="button" {...stylex.props(styles.ledgerRow)} onClick={() => {
          runPrimary(item);
          setLedgerOpen(false);
        }}>
          <span {...stylex.props(styles.kind, item.kind === 'needs_you' && styles.kindNeeds, item.kind === 'worth_knowing' && styles.kindKnow, item.kind === 'moved_today' && styles.kindMoved)}>{item.kindLabel}</span>
          <span {...stylex.props(styles.ledgerTitle)}>{item.title}</span>
          <span {...stylex.props(styles.ledgerDetail)}>{item.detail}</span>
        </button>)}
      </div>
      <div {...stylex.props(styles.ledgerFooter)}>
        <Button disabled={isDismissing || !brief.items.length} onClick={() => {
          void dismiss(brief.items.map(item => item.id)).then(() => setLedgerOpen(false));
        }}>Mark all seen</Button>
        <Button onClick={() => setLedgerOpen(false)}><X size={16} strokeWidth={ICON_STROKE} aria-hidden="true" /> Close</Button>
      </div>
    </Sheet>}</AnimatePresence>
  </>;
}

const styles = stylex.create({
  wrap: { display: 'flex', flexDirection: 'column', gap: 10, width: '100%', maxWidth: 768, margin: '0 auto', textAlign: 'left' },
  skeleton: { height: 148, borderRadius: 20, backgroundColor: tokens.bubble, opacity: .7 },
  card: { display: 'flex', flexDirection: 'column', gap: 10, padding: '14px 16px', borderWidth: 1, borderStyle: 'solid', borderColor: 'var(--starter-border, var(--border))', borderRadius: 20, backgroundColor: 'var(--starter-bg, color-mix(in srgb, var(--surface) 82%, transparent))', backdropFilter: 'blur(18px) saturate(1.2)', WebkitBackdropFilter: 'blur(18px) saturate(1.2)' },
  cardTop: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
  kind: { display: 'inline-flex', alignItems: 'center', minHeight: 24, padding: '0 10px', borderRadius: 999, fontSize: '.75rem', fontWeight: 650, backgroundColor: tokens.surface, color: tokens.text },
  kindNeeds: { backgroundColor: 'color-mix(in srgb, #c27c0e 18%, var(--surface))', color: '#a86400' },
  kindKnow: { backgroundColor: 'color-mix(in srgb, #3b6fd8 16%, var(--surface))', color: '#2f5bb8' },
  kindMoved: { backgroundColor: 'color-mix(in srgb, #1a663d 16%, var(--surface))', color: '#1a663d' },
  source: { color: tokens.muted, fontSize: '.75rem' },
  title: { margin: 0, fontSize: '1.125rem', lineHeight: 1.35, letterSpacing: '-.2px', fontWeight: 700, color: tokens.text },
  detail: { margin: 0, color: tokens.muted, fontSize: '.875rem', lineHeight: 1.45 },
  actions: { display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 4 },
  ledgerBar: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, minHeight: 44, padding: '0 14px', borderWidth: 1, borderStyle: 'solid', borderColor: 'var(--starter-border, var(--border))', borderRadius: 16, backgroundColor: 'var(--starter-bg, transparent)', backdropFilter: 'blur(18px) saturate(1.2)', WebkitBackdropFilter: 'blur(18px) saturate(1.2)', color: tokens.text, fontFamily: tokens.font, fontSize: '.875rem', fontWeight: 600 },
  ledgerMeta: { display: 'inline-flex', alignItems: 'center', gap: 4, color: tokens.muted, fontWeight: 500 },
  ledgerList: { display: 'flex', flexDirection: 'column', gap: 8, padding: '4px 0 12px' },
  ledgerRow: { display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 6, width: '100%', padding: '12px 14px', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, borderRadius: 16, backgroundColor: { default: 'transparent', ':hover': tokens.hover }, color: tokens.text, fontFamily: tokens.font, textAlign: 'left' },
  ledgerTitle: { fontSize: '.9375rem', fontWeight: 650, lineHeight: 1.35 },
  ledgerDetail: { color: tokens.muted, fontSize: '.8125rem', lineHeight: 1.4 },
  ledgerFooter: { display: 'flex', gap: 8, justifyContent: 'flex-end', paddingTop: 8 },
});
