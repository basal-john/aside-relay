import { ArrowUpRight } from 'lucide-react';
import { tabDomain } from './browser';
import { liveAndReady, type PlaybookSet } from './homeState';
import type { ChatSession, BrowserTab } from './types';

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

export function Playbooks({ set, sessions, onChoose }: {
  set: PlaybookSet; sessions: ChatSession[]; onChoose: (card: StarterCard) => void;
}) {
  const ticket = set === 'Work' && recentTicket(sessions);
  const preset = set === 'Work' ? WORK_STARTERS : PERSONAL_STARTERS;
  const cards = ticket ? [{ title: ticket, detail: 'Continue on ticket', text: `Continue on ${ticket}: ` }, ...preset.slice(0, 3)] : preset;
  return <section className="playbooks">
    <h2 className="home-caption">Playbooks · {set}</h2>
    <div className="home-grid" role="group" aria-label="Starter prompts">
      {cards.map((card, index) => <button key={card.title} className="playbook-tile" type="button" aria-label={card.title} onClick={() => onChoose(card)}>
        <small>0{index + 1}</small><strong>{card.title === '1:1' ? '1:1 prep' : card.title}</strong><span>{card.detail}</span>
      </button>)}
    </div>
  </section>;
}

export function HomeOverview({ sessions, tabs, openSession, attachTab, openBrowser }: {
  sessions: ChatSession[]; tabs: BrowserTab[]; openSession: (id: string) => void;
  attachTab: (tab: BrowserTab) => void; openBrowser: () => void;
}) {
  const attention = liveAndReady(sessions);
  return <div className="home-overview">
    <h1 className={attention.length || tabs.length ? 'sr-only' : 'home-greeting'}>What can I help with?</h1>
    {attention.length > 0 && <section aria-label="Live & Ready">
      <h2 className="home-caption">Live &amp; Ready <span>{attention.length} active</span></h2>
      <div className="home-grid live-grid">{attention.slice(0, 2).map(({ session, badge }) =>
        <button key={session.id} type="button" className="live-card" onClick={() => openSession(session.id)}>
          <i className={badge === 'LIVE' ? 'status-ring running' : 'status-ring unread'} aria-hidden="true" />
          <span className="live-copy"><strong>{session.title || session.lastPrompt || 'Untitled chat'}</strong>
            <small>{badge === 'ACT' ? 'Waiting for you' : badge === 'READY' ? 'Unread reply' : 'Running'}</small></span>
          <b className="run-badge" data-status={badge}>{badge}</b>
        </button>)}</div>
    </section>}
    {tabs.length > 0 && <section aria-label="Live Mac tabs">
      <div className="home-caption"><h2>Live Mac tabs · Tap to attach</h2><button type="button" aria-label="Open browser" onClick={openBrowser}>Browser <ArrowUpRight size={13} /></button></div>
      <div className="mac-tabs">{tabs.map(tab => <button key={tab.targetId} type="button" className="mac-tab" data-active={tab.active} aria-label={'Attach ' + (tab.title || tab.url)} onClick={() => attachTab(tab)}>
        <small>{tabDomain(tab.url)}</small><strong>{tab.title || tab.url}</strong>
      </button>)}</div>
    </section>}
  </div>;
}
