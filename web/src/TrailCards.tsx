import { useId, useState, type ReactNode } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import type { PresentQuote } from './dailyQuotes';
import type { HomeInspiration, HomeInspirationModality } from './homeState';
import { PassArt } from './TrailArt';
import { splitTitle } from './trailPlan';

const MODALITY_LABELS: Record<HomeInspirationModality, string> = { read: 'Read', watch: 'Watch', do: 'Do' };

/** Keeps the content mounted so opening and closing can reverse midway. */
function Details({ id, open, children }: { id: string; open: boolean; children: ReactNode }) {
  return <div className="trail-details" id={id} data-open={open || undefined} inert={!open}><div>{children}</div></div>;
}

/** Inspiration ticket: the left side only discloses details, the stub starts the chat. */
export function InspirationTicket({ title, detail, inspiration, pending, onStart }: {
  title: string; detail: string; inspiration: HomeInspiration | null; onStart: () => void;
  /** Keep the space but show nothing until the used cards are known. */
  pending: boolean;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const [shortTitle, credit] = splitTitle(title);
  const meta = [inspiration && MODALITY_LABELS[inspiration.modality], inspiration?.duration].filter(Boolean).join(' · ');
  const facts = [credit, inspiration?.domain].filter(Boolean).join(' · ');
  return (
    <section className="trail-pass" aria-label="A little inspiration" style={pending ? { visibility: 'hidden' } : undefined}>
      <div className="trail-pass-main">
        <button type="button" className="trail-pass-toggle" aria-expanded={open} aria-controls={id} onClick={() => setOpen(value => !value)}>
          <small>{meta || 'A little inspiration'}<ChevronDown size={14} strokeWidth={1.8} aria-hidden="true" /></small>
          <strong>{shortTitle}</strong>
        </button>
        <Details id={id} open={open}>
          <p>{detail}</p>
          {inspiration?.reason && <p>{inspiration.reason}</p>}
          {facts && <p className="trail-pass-facts">{facts}</p>}
        </Details>
      </div>
      <button type="button" className="trail-pass-start" aria-label={'Start: ' + shortTitle} onClick={onStart}>
        <PassArt /><span>Start</span>
      </button>
    </section>
  );
}

/** Daily quote. The text discloses its source and relevance when either is known. */
export function TodayLine({ quote, bridge, onReflect }: { quote: PresentQuote; bridge?: string; onReflect: () => void }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const text = `“${quote.text}”`;
  const hasDetails = Boolean(quote.source || bridge);
  return (
    <aside className="trail-quote" aria-label="Today's line">
      <blockquote>
        {hasDetails
          ? <button type="button" aria-expanded={open} aria-controls={id} onClick={() => setOpen(value => !value)}>{text}</button>
          : <p>{text}</p>}
      </blockquote>
      <div className="trail-quote-row">
        <span>{quote.author}</span>
        <button type="button" className="trail-reflect" onClick={onReflect}>Reflect<ChevronRight size={16} strokeWidth={1.8} aria-hidden="true" /></button>
      </div>
      {hasDetails && (
        <Details id={id} open={open}>
          {quote.source && <p><cite>{quote.source}</cite></p>}
          {bridge && <p><strong>Why today:</strong> {bridge}</p>}
        </Details>
      )}
    </aside>
  );
}
