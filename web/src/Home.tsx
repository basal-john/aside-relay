import { liveAndReady, type PlaybookSet } from './homeState';
import { USER_NAME } from './persona';
import type { ChatSession } from './types';

export type StarterCard = { title: string; detail: string; text: string; skill?: string };
export const WORK_STARTERS: StarterCard[] = [
  { title: 'Slack', detail: 'Handle thread or DM', text: 'Handle this Slack message or thread: ' },
  { title: 'Daily brief', detail: 'Agents & team status', text: 'Brief me for the Daily', skill: 'basal-brief' },
  { title: '1:1', detail: 'Open topics & notes', text: '', skill: 'one-on-one-prep' },
  { title: 'Meetings', detail: 'Actions & drafts', text: 'Action items and Slack drafts from my meeting with ', skill: 'meeting-actions' },
];
export const PERSONAL_STARTERS: StarterCard[] = [
  { title: 'Discord', detail: 'Catch up on servers', text: 'Discord sweep', skill: 'discord-sweep' },
  { title: 'Trakt', detail: 'Watchlist & tracking', text: '', skill: 'tweakstreams-jellyfin' },
  { title: 'Review link', detail: 'Read a shared URL', text: 'Review this link: ' },
  { title: 'Device code', detail: 'Approve a sign-in', text: 'Approve this device code: ' },
];

export function recentTicket(sessions: ChatSession[]) {
  const recent = sessions.filter(session => !session.archived).sort((a, b) => b.mtime - a.mtime);
  const candidates = [...recent.filter(session => session.status === 'running'), ...recent.slice(0, 5)];
  for (const session of candidates) {
    const key = session.title.match(/\b[A-Z][A-Z0-9]+-\d+\b/)?.[0];
    if (key) return key;
  }
}

/** Renders the four starter prompts for the selected playbook. */
export function Playbooks({ set, sessions, onChoose }: {
  set: PlaybookSet; sessions: ChatSession[]; onChoose: (card: StarterCard) => void;
}) {
  const ticket = set === 'Work' && recentTicket(sessions);
  const preset = set === 'Work' ? WORK_STARTERS : PERSONAL_STARTERS;
  const cards = ticket ? [{ title: ticket, detail: 'Continue on ticket', text: `Continue on ${ticket}: ` }, ...preset.slice(0, 3)] : preset;
  return <section className="playbooks">
    <h2 className="home-caption">Workflows · {set}</h2>
    <div className="home-grid" role="group" aria-label="Starter prompts">
      {cards.map(card => <button key={card.title} className="playbook-tile" type="button" aria-label={card.title} onClick={() => onChoose(card)}>
        <strong>{card.title === '1:1' ? '1:1 prep' : card.title}</strong><span>{card.detail}</span>
      </button>)}
    </div>
  </section>;
}

/** Summarizes the conversations that have updates or need attention. */
export function HomeOverview({ sessions, openSession }: {
  sessions: ChatSession[]; openSession: (id: string) => void;
}) {
  const attention = liveAndReady(sessions);
  const hour = new Date().getHours();
  const period = hour < 12 ? 'morning' : hour < 18 ? 'afternoon' : 'evening';
  const waiting = attention.filter(item => item.badge !== 'LIVE').length;
  return <div className="home-overview">
    <header><h1 className="home-greeting">Good {period}, {USER_NAME}.</h1><p className="home-subtitle">{waiting ? `${waiting} item${waiting === 1 ? '' : 's'} waiting on you.` : 'Ready on your Mac.'}</p></header>
    {attention.length > 0 && <section aria-label="Live & Ready">
      <h2 className="home-caption">Waiting on you</h2>
      <div className="home-grid live-grid">{attention.slice(0, 2).map(({ session, badge }) =>
        <button key={session.id} type="button" className="live-card" onClick={() => openSession(session.id)}>
          <i className={badge === 'LIVE' ? 'status-ring running' : 'status-ring unread'} aria-hidden="true" />
          <span className="live-copy"><strong>{session.title || session.lastPrompt || 'Untitled chat'}</strong>
            <small>{session.preview || session.lastPrompt || session.statusLabel}</small></span>
          <b className="run-badge" data-status={badge}>{badge === 'ACT' ? 'Review' : badge === 'LIVE' ? 'Running' : 'Unread'}</b>
        </button>)}</div>
    </section>}
  </div>;
}
