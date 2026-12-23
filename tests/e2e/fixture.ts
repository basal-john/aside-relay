import { test as base, expect, type Page, type Route, type WebSocketRoute } from '@playwright/test';
import type { WorkAway, WorkAwayWindow } from '../../web/src/workAway';

export const SESSION_A = 'sessionalpha01';
export const SESSION_B = 'session_bravo-0000002';
export const SIDECHAT = 'sessionside03';
export const NEW_SESSION = 'sessionnewchat06';

type ApiCall = { method: string; path: string; body?: unknown };
type Session = { id: string; title: string; status: string; unread: boolean; isPinned: boolean; pinned?: boolean; archived?: boolean; updatedAt: string; mtime: number; preview: string; lastPrompt: string; bytes: number; hasLog: boolean; projectId?: string | null; statusLabel?: string; suspensionKind?: string };
type Message = { seq: number; role: 'user' | 'assistant' | 'toolResult'; blocks: unknown[]; ts: number; responseId?: string; model?: string; provider?: string };
type Followup = { id: string; prompt: string; attachments: unknown[]; status: 'queued' | 'sending' | 'error'; isEditing?: boolean; error?: string };
type Gate = { promise: Promise<void>; release: () => void };
type HeldRequest = { method: string; path: string | RegExp; gate: Gate; failureStatus?: number };

export const BROWSER_TAB_ID = 'tab-docs-001';
export const BROWSER_TAB_TITLE = 'Streaming documentation';
export const BROWSER_TAB_URL = 'https://example.com/docs/streaming';

const PREVIEW_IMAGE = `<svg xmlns="http://www.w3.org/2000/svg" width="320" height="240"><rect width="100%" height="100%" fill="#111"/><text x="24" y="48" fill="white">${BROWSER_TAB_TITLE}</text></svg>`;

function gate(): Gate {
  let release: () => void = () => {};
  const promise = new Promise<void>(resolve => { release = resolve; });
  return { promise, release };
}

function json(route: Route, value: unknown, status = 200) {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(value) });
}

function session(id: string, title: string, overrides: Partial<Session> = {}): Session {
  const seconds = Date.now() / 1000;
  return { id, title, status: 'idle', unread: false, isPinned: false, pinned: false, updatedAt: new Date(seconds * 1000).toISOString(), mtime: seconds, preview: title, lastPrompt: title, bytes: 128, hasLog: true, statusLabel: 'Completed', ...overrides };
}

function textMessage(seq: number, role: Message['role'], text: string): Message {
  return { seq, role, blocks: [{ type: 'text', text }], ts: Date.now() + seq, ...(role === 'assistant' ? { responseId: `response-${seq}`, model: 'gpt-6.1-sol', provider: 'openai-codex' } : {}) };
}

export class MockAside {
  readonly calls: ApiCall[] = [];
  readonly socketMessages: Record<string, unknown>[] = [];
  readonly sessions: Session[] = [
    session(SESSION_A, 'Alpha conversation', { isPinned: true, pinned: true }),
    session(SESSION_B, 'Bravo conversation', { unread: true, status: 'suspended', statusLabel: 'Awaiting approval', suspensionKind: 'approval', mtime: Date.now() / 1000 - 60 }),
    session('sessioncharlie03', 'Charlie conversation', { mtime: Date.now() / 1000 - 120 }),
    session('sessiondelta004', 'Delta conversation', { mtime: Date.now() / 1000 - 180 }),
    session('sessionecho0005', 'Echo conversation', { mtime: Date.now() / 1000 - 240 }),
  ];
  readonly messages = new Map<string, Message[]>([
    [SESSION_A, [textMessage(0, 'user', 'Hello Aside'), textMessage(1, 'assistant', 'Hello from the assistant.')]],
    [SESSION_B, [textMessage(0, 'user', 'Review this change'), textMessage(1, 'assistant', 'I am waiting for approval.')]],
    [SIDECHAT, [textMessage(0, 'user', 'Side question'), textMessage(1, 'assistant', 'Side answer.')]],
  ]);
  readonly followups = new Map<string, Followup[]>([[SESSION_A, []], [SESSION_B, []]]);
  readonly running = new Set<string>();
  readonly unexpected: string[] = [];
  readonly nativeUnreadOverrides = new Map<string, boolean>();
  readonly nativeArchivedOverrides = new Map<string, boolean>();
  readonly allowedConsoleErrors: RegExp[] = [];
  pauseRuns = false;
  queuePaused = false;
  failNextSend = false;
  /** Drop runs on the way to the server, as a dying connection does. */
  loseRuns = false;
  /** Cards the server recorded as used. It claims a card when a run arrives and frees it if the start fails. */
  usedInspirations: Record<'work' | 'personal', string[]> = { work: [], personal: [] };
  /** The ready pool. Each new open gets the next unshown card. */
  inspirationDeck: Record<string, unknown>[] = ['read', 'watch', 'listen', 'understand'].map((modality, index) => ({
    id: 'card-' + modality, title: `A synthetic idea to ${modality}`, detail: 'One surprising thing.', modality, domain: 'History',
    reason: 'It fits a quiet evening.', prompt: `Ask me what I would guess about idea ${index + 1}.`, generatedAt: '2026-12-21T09:00:00Z',
    ...(modality === 'understand' ? {} : { creator: 'Test Author', link: 'https://example.com/' + modality, source: 'example.com', duration: '20 min' }),
  }));
  inspirationPreparing = false;
  private inspirationOpens = new Map<string, string>();
  private inspirationShown = new Set<string>();
  workspace: Record<string, unknown> = { status: 'idle', summary: 'Two files changed.', agents: [], todos: [], outputs: [] };
  preferences: Record<string, unknown> = { followUpBehavior: 'queue', sidebarRecentChatLimit: 3, defaultProjectId: null };
  tabs = [{ targetId: BROWSER_TAB_ID, title: BROWSER_TAB_TITLE, url: BROWSER_TAB_URL, active: true, loaded: true, lastAccessed: Date.now() }];
  skills: Array<{ name: string; path: string; description?: string; enabled?: boolean }> = [];
  homeSnapshot: {
    generatedAtEpoch: number;
    date: string;
    dateLabel: string;
    workAwayWindow?: WorkAwayWindow;
    workAway?: WorkAway;
    work: {
      followups: Record<string, unknown>[];
      commitments: Record<string, unknown>[];
      slackActions: Record<string, unknown>[];
      later: Record<string, unknown>[];
      briefingLine: string;
      slackMeta: { lastSweep: string; openTodos: number; cached: boolean };
      oneOnOnes: Record<string, unknown>[];
      oneOnOneLastRun: string | null;
      todo: Record<string, unknown>[];
      oneOnOne?: string;
    };
    personal: {
      overdue: Record<string, unknown>[];
      needsMe: Record<string, unknown>[];
      comingUp: Record<string, unknown>[];
      routines: Record<string, unknown>[];
      mailWatch: Record<string, unknown>[];
      later: Record<string, unknown>[];
      briefingLine: string;
      activeProject: Record<string, unknown> | null;
      todo: Record<string, unknown>[];
    };
  } = {
    generatedAtEpoch: Date.now() / 1000 - 240,
    date: '2026-12-15',
    dateLabel: 'Tuesday, Dec 15',
    work: {
      briefingLine: 'Reply to Morgan on staging DB, then follow up with Arlo and send Felix the handover before Friday.',
      followups: [
        {
          id: 'fu1',
          person: 'Arlo',
          summary: 'Year-end review checkmark & 1:1 follow-up details',
          displayTitle: 'Check Arlo on year-end review',
          displayMeta: 'Arlo · Since 10 Dec',
          source: 'Slack',
          timing: 'Promised 10 Dec',
          nudged: true,
          nudgedLabel: 'Nudged W50',
          away: null,
          urgency: 'high',
          prefill: 'Check live Slack status for Arlo (year-end review checkmark) and draft a follow-up if still open.',
          ts: Date.now() / 1000 - 840,
        },
        {
          id: 'fu2',
          person: 'Selma',
          summary: 'ABC-4567 update promised for Monday',
          displayTitle: 'Follow up with Selma on ABC-4567',
          displayMeta: 'Selma · Mon',
          source: 'Slack',
          timing: 'Re-check Mon',
          nudged: true,
          nudgedLabel: 'Nudged W50',
          away: null,
          urgency: 'high',
          prefill: 'Check live status for Selma on ABC-4567.',
          ts: Date.now() / 1000 - 1680,
        },
        {
          id: 'fu3',
          person: 'Nolan',
          summary: 'XYZ-11761 a11y follow-up from 3 amigos',
          displayTitle: 'Nolan accessibility update on XYZ-11761',
          displayMeta: 'Overdue · 12 Dec',
          source: '1:1',
          timing: 'Overdue · 12 Dec',
          nudged: false,
          nudgedLabel: null,
          away: null,
          urgency: 'normal',
          prefill: 'Check live status for Nolan on XYZ-11761.',
          ts: Date.now() / 1000 - 2700,
        },
      ],
      commitments: [
        {
          id: 'c1',
          title: 'Set work out-of-office & finish QE team handover',
          displayTitle: 'Set OOO and finish QE handover',
          displayMeta: 'Tomorrow',
          source: 'Reminder',
          timeline: 'Due 16 Dec',
          timelineKind: 'soon',
          quote: null,
          prefill: 'Review work reminder: Set work out-of-office & finish QE team handover',
          sessionId: null,
          ts: Date.now() / 1000 + 3600,
        },
        {
          id: 'c2',
          title: 'DM Felix the handover before leaving Friday',
          displayTitle: 'Send Felix the handover',
          displayMeta: 'Due Fri',
          source: 'Huddle',
          timeline: 'Due Fri',
          timelineKind: 'soon',
          quote: null,
          prefill: 'Draft handover DM to Felix before Friday',
          sessionId: null,
          ts: Date.now() / 1000 + 7200,
        },
        {
          id: 'c3',
          title: 'Daily transcript · 14 Dec · not extracted yet',
          displayTitle: 'Review Monday daily transcript',
          displayMeta: '14 Dec',
          source: 'Daily transcript',
          timeline: 'Transcript',
          timelineKind: 'transcript',
          quote: null,
          prefill: 'Extract commitments from Daily transcript (14 Dec)',
          sessionId: null,
          ts: Date.now() / 1000 - 3600,
        },
      ],
      slackActions: [
        {
          id: 'sl1',
          source: 'Slack',
          title: 'Reply to Morgan on INC-100 staging DB',
          displayTitle: 'Reply to Morgan on staging DB',
          displayMeta: '14m',
          age: '14m',
          kind: 'reply',
          prefill: 'Draft reply to Morgan on INC-100 staging DB',
          url: null,
          ts: Date.now() / 1000 - 840,
        },
      ],
      later: [
        {
          id: 'wl1',
          kind: 'commitment',
          title: 'Mira probation check-in',
          displayTitle: 'Mira probation check-in',
          displayMeta: 'Due 24 Mar',
          source: 'Reminder',
          prefill: 'Review Mira probation check-in',
          ts: Date.now() / 1000 + 86400 * 90,
        },
        {
          id: 'wl2',
          kind: 'followup',
          person: 'Mira',
          title: 'Q1 automation goals by end of February',
          displayTitle: 'Mira Q1 automation goals',
          displayMeta: 'End of Feb',
          source: '1:1',
          prefill: 'Check Mira Q1 goals',
          ts: Date.now() / 1000 + 86400 * 60,
        },
      ],
      slackMeta: { lastSweep: '15 Dec 08:30', openTodos: 1, cached: true },
      oneOnOnes: [
        { id: '1on1:nolan', person: 'Nolan', role: 'Direct', openItems: 3, lastDate: '10 Dec', nextTopic: 'ABC-4636 in Harness Next', away: null, prefill: '/one-on-one-prep Nolan' },
        { id: '1on1:selma', person: 'Selma', role: 'Direct', openItems: 2, lastDate: '7 Dec', nextTopic: 'Q1 QE direction brainstorm', away: null, prefill: '/one-on-one-prep Selma' },
        { id: '1on1:mira', person: 'Mira', role: 'Direct', openItems: 2, lastDate: '4 Dec', nextTopic: 'ABC-4873 KT with Felix', away: null, prefill: '/one-on-one-prep Mira' },
        { id: '1on1:morgan', person: 'Morgan', role: 'Manager', openItems: 1, lastDate: '10 Dec', nextTopic: 'Jan 1:1 schedule & Mira probation', away: null, prefill: '/one-on-one-prep Morgan' },
        { id: '1on1:arlo', person: 'Arlo', role: 'Direct', openItems: 1, lastDate: '', nextTopic: 'Year-end review follow-up', away: null, prefill: '/one-on-one-prep Arlo' },
        { id: '1on1:emil', person: 'Emil', role: 'Direct', openItems: 0, lastDate: '1 Dec', nextTopic: null, away: 'Away until 15 Jan', prefill: '/one-on-one-prep Emil' },
      ],
      oneOnOneLastRun: '2026-12-01T14:24:56+00:00',
      todo: [],
      oneOnOne: 'Nolan',
    },
    personal: {
      briefingLine: 'Three days to Lanka. Confirm the station taxi, send the parcel return label, and schedule January bills.',
      overdue: [
        { id: 'po1', source: 'Due', title: 'Parcel return label', displayTitle: 'Send parcel return label', displayMeta: 'Overdue · 10:00', age: 'Overdue · 10:00', kind: 'due', overdue: true, allDay: false, agentReady: true, prefill: 'Check alex@example.com and alex.family@example.com regarding: Parcel return label', ts: Date.now() / 1000 - 3600 },
        { id: 'po2', source: 'Due', title: 'Pay internet bill', displayTitle: 'Pay internet bill', displayMeta: 'Overdue · 14 Dec', age: 'Overdue · 14 Dec', kind: 'due', overdue: true, allDay: false, agentReady: false, prefill: 'Review reminder: Pay internet bill', ts: Date.now() / 1000 - 86400 },
      ],
      needsMe: [
        { id: 'pdec1', source: 'Decision', title: 'Taxi booking for Springfield Bahnhof — Tell me if you want me to book the van', displayTitle: 'Confirm Springfield station taxi van', displayMeta: 'Open chat', age: '12m', kind: 'decision', overdue: false, allDay: false, sessionId: SESSION_B, prefill: '', ts: Date.now() / 1000 - 720 },
        { id: 'p1', source: 'Due', title: 'Lanka trip: Pre-schedule Jan bills & TAN/2FA', displayTitle: 'Schedule January bills and check TAN', displayMeta: '18:00', age: '18:00', kind: 'due', overdue: false, allDay: false, agentReady: false, prefill: 'Review reminder: Lanka trip Jan bills', ts: Date.now() / 1000 + 3600 },
      ],
      comingUp: [
        { id: 'pc1', source: 'Calendar', title: '[Leo] Medienprävention (6. Klasse), 08:45', displayTitle: 'Leo Medienprävention', displayMeta: 'Tomorrow 08:45', age: 'Tomorrow · 08:45', kind: 'event', overdue: false, allDay: false, agentReady: false, prefill: 'Check [Leo] School digest', ts: Date.now() / 1000 + 86400 },
        { id: 'pc2', source: 'Due', title: 'Airline check-in opens (ABCXYZ)', displayTitle: 'Airline online check-in', displayMeta: 'Thu 10:25', age: 'Thu 17 Dec · 10:25', kind: 'due', overdue: false, allDay: false, agentReady: true, prefill: 'Prepare check-in for the flight', ts: Date.now() / 1000 + 172800 },
        { id: 'pc3', source: 'Calendar', title: 'Flight to Lisbon (XY 123)', displayTitle: 'Flight to Lisbon (XY 123)', displayMeta: 'Fri 10:25', age: 'Fri 18 Dec · 10:25', kind: 'event', overdue: false, allDay: false, agentReady: true, prefill: 'Prepare flight checklist', ts: Date.now() / 1000 + 259200 },
        { id: 'pc4', source: 'Project', title: 'Pack & weigh cabin bags (6 kg max)', displayTitle: 'Pack and weigh cabin bags', displayMeta: 'Tomorrow 18:00', age: 'Tomorrow · 18:00', kind: 'project', overdue: false, allDay: false, agentReady: false, prefill: 'Review Lanka trip packing', ts: Date.now() / 1000 + 100000 },
        { id: 'pc5', source: 'Project', title: 'Home shutdown before train', displayTitle: 'Home shutdown before the early train', displayMeta: 'Thu evening', age: 'Thu evening', kind: 'project', overdue: false, allDay: false, agentReady: false, prefill: 'Review home shutdown checklist', ts: Date.now() / 1000 + 180000 },
      ],
      routines: [
        { id: 'pr1', source: 'Routine', title: 'Water plants', displayTitle: 'Water plants', displayMeta: '22:00', age: '22:00', kind: 'routine', overdue: false, allDay: false, agentReady: false, prefill: 'Mark Water plants done', ts: Date.now() / 1000 + 7200 },
        { id: 'pr2', source: 'Routine', title: 'Stretch break', displayTitle: 'Stretch break', displayMeta: '21:00', age: '21:00', kind: 'routine', overdue: false, allDay: false, agentReady: false, prefill: 'Mark Stretch break done', ts: Date.now() / 1000 + 3600 },
      ],
      mailWatch: [
        { id: 'pm1', source: 'Claim', title: 'Reklamation: Store jacket', displayTitle: 'Torn jacket claim', displayMeta: '14 Dec', age: '14 Dec', kind: 'mail', overdue: false, allDay: false, agentReady: true, account: 'alex@example.com', prefill: 'Check Gmail for the jacket claim', ts: Date.now() / 1000 - 86400 },
        { id: 'pm2', source: 'Admin', title: 'Library card renewal reminder', displayTitle: 'Renew library card', displayMeta: '13 Dec', age: '13 Dec', kind: 'mail', overdue: false, allDay: false, agentReady: true, account: 'alex.family@example.com', prefill: 'Check library email', ts: Date.now() / 1000 - 172800 },
      ],
      later: [
        { id: 'pm1', source: 'Claim', title: 'Reklamation: Store jacket', displayTitle: 'Torn jacket claim', displayMeta: '14 Dec', age: '14 Dec', kind: 'mail', overdue: false, allDay: false, agentReady: true, account: 'alex@example.com', prefill: 'Check Gmail for the jacket claim', ts: Date.now() / 1000 - 86400 },
        { id: 'pm2', source: 'Admin', title: 'Library card renewal reminder', displayTitle: 'Renew library card', displayMeta: '13 Dec', age: '13 Dec', kind: 'mail', overdue: false, allDay: false, agentReady: true, account: 'alex.family@example.com', prefill: 'Check library email', ts: Date.now() / 1000 - 172800 },
      ],
      activeProject: {
        title: 'Lanka trip',
        badge: 'Lanka trip · 3d',
        openCount: 9,
        path: '/Users/alex/Library/Mobile Documents/com~apple~CloudDocs/Projects/Lanka Trip Dec 2026.md',
      },
      todo: [],
    },
  };
  /** Invented profile (GET /api/profile): the names and prompts the web app gets from ~/.aside-relay/profile.json. */
  profile = {
    scopeTerms: {
      personalPeople: ['jordan', 'leo', 'robin', 'remy'],
      workPeople: ['arlo', 'emil', 'nolan', 'selma', 'sel', 'felix', 'mira', 'morgan', 'toni', 'tony', 'silas', 'seth', 'dario', 'milo', 'dax', 'cole'],
      workTerms: ['acme', 'acme-app', 'team-alpha', 'hrtool', 'abc', 'core-lib'],
      workTicketPrefixes: ['abc', 'xyz'],
      personalTerms: ['lanka trip', 'pebble', 'lanka', 'galle', 'kandy', 'springfield'],
    },
    prNoiseRepos: ['core-lib', 'acme-app'],
    prReviewChannels: ['test-team-pr-reviews'],
    prompts: {
      teamFollowups: 'Check direct report follow-ups and unanswered asks in #team-alpha',
      checkMail: 'Check alex@example.com and alex.family@example.com for deliveries, returns, refunds, and urgent personal admin',
      childWeek: { title: "Leo's week", detail: 'School & Homework', text: 'Check [Leo] school digest, upcoming tests, and the learn.example.com study plan' },
    },
    childName: 'Leo',
  };
  dismissedHomeIds = new Set<string>();
  socketConnections = 0;
  answerPings = true;
  private socket?: WebSocketRoute;
  private pendingRun?: { payload: Record<string, unknown>; gate: Gate };
  private delayedNativePage?: { cursor: string; gate: Gate };
  private nativeRefreshGate?: Gate;
  private heldRequests: HeldRequest[] = [];

  constructor(private readonly page: Page) {}

  async install() {
    await this.page.routeWebSocket('**/ws', ws => {
      this.socket = ws;
      this.socketConnections += 1;
      ws.send(JSON.stringify({ op: 'hello', running: [...this.running] }));
      ws.onMessage(message => this.onSocketMessage(String(message)));
    });
    await this.page.route('**/api/**', route => this.route(route));
  }

  holdNextNativePage(cursor: number) {
    const pending = { cursor: String(cursor), gate: gate() };
    this.delayedNativePage = pending;
    return pending.gate.release;
  }

  holdNativeRefreshes() {
    const pending = gate();
    this.nativeRefreshGate = pending;
    return () => {
      if (this.nativeRefreshGate === pending) this.nativeRefreshGate = undefined;
      pending.release();
    };
  }

  holdNextRequest(method: string, path: string | RegExp, failureStatus?: number) {
    const pending = { method, path, gate: gate(), failureStatus };
    this.heldRequests.push(pending);
    return pending.gate.release;
  }

  /** Pushes one relay event to the page over the mocked socket. */
  emit(payload: Record<string, unknown>) {
    if (!this.socket) throw new Error('No socket is connected.');
    this.socket.send(JSON.stringify(payload));
  }

  /** The number of chat list page requests the page has made so far. */
  sessionListRequests() {
    return this.calls.filter(call => call.method === 'GET' && call.path.split('?')[0] === '/api/sessions').length;
  }

  allowConsoleError(pattern: RegExp) {
    this.allowedConsoleErrors.push(pattern);
  }

  releaseRun() {
    const pending = this.pendingRun;
    if (!pending) throw new Error('No run is waiting.');
    this.pendingRun = undefined;
    pending.gate.release();
  }

  private onSocketMessage(raw: string) {
    const payload = JSON.parse(raw) as Record<string, unknown>;
    this.socketMessages.push(payload);
    if (payload.op === 'ping' && this.answerPings) this.socket?.send(JSON.stringify({ op: 'pong' }));
    if (payload.op !== 'run' && payload.op !== 'continue') return;
    if (this.loseRuns) return;
    this.claimInspiration(payload);
    const pending = { payload, gate: gate() };
    if (this.pauseRuns) {
      this.pendingRun = pending;
      void pending.gate.promise.then(() => this.finishRun(payload));
    } else {
      void this.finishRun(payload);
    }
  }

  private openInspiration(open: string) {
    const ready = this.inspirationDeck.filter(card => !this.usedInspirations.personal.includes(String(card.title)));
    const known = ready.find(card => card.title === this.inspirationOpens.get(open));
    const card = known ?? ready.find(row => !this.inspirationShown.has(String(row.title))) ?? ready.at(-1);
    if (!card) return null;
    this.inspirationOpens.set(open, String(card.title));
    this.inspirationShown.add(String(card.title));
    return card;
  }

  private claimInspiration(payload: Record<string, unknown>) {
    const card = payload.inspiration as { scope: 'work' | 'personal'; title: string } | undefined;
    if (card && !this.usedInspirations[card.scope].includes(card.title)) this.usedInspirations[card.scope].push(card.title);
  }

  private finishRun(payload: Record<string, unknown>) {
    const requestId = String(payload.requestId);
    if (this.failNextSend) {
      this.failNextSend = false;
      const card = payload.inspiration as { scope: 'work' | 'personal'; title: string } | undefined;
      if (card) {
        this.usedInspirations[card.scope] = this.usedInspirations[card.scope].filter(title => title !== card.title);
        this.inspirationShown.delete(card.title);
      }
      this.socket?.send(JSON.stringify({ op: 'error', requestId, message: 'Synthetic delivery failure.' }));
      return;
    }
    const id = typeof payload.sessionId === 'string' ? payload.sessionId : NEW_SESSION;
    const runId = `run-${requestId.slice(0, 12)}`;
    const list = this.messages.get(id) ?? [];
    const user = textMessage(list.length, 'user', String(payload.prompt));
    const assistant = textMessage(list.length + 1, 'assistant', 'Streamed assistant reply.');
    if (!this.sessions.some(item => item.id === id)) this.sessions.unshift(session(id, String(payload.prompt)));
    this.messages.set(id, [...list, user, assistant]);
    this.socket?.send(JSON.stringify({ op: 'run.started', requestId, sessionId: id, runId }));
    this.socket?.send(JSON.stringify({ op: 'msg', sessionId: id, message: user }));
    this.socket?.send(JSON.stringify({ op: 'msg.delta', sessionId: id, runId, streamId: `stream-${runId}`, revision: 1, text: 'Streamed ', done: false, responseId: assistant.responseId }));
    this.socket?.send(JSON.stringify({ op: 'msg.delta', sessionId: id, runId, streamId: `stream-${runId}`, revision: 2, text: 'Streamed assistant reply.', done: true, responseId: assistant.responseId }));
    this.socket?.send(JSON.stringify({ op: 'msg', sessionId: id, message: assistant }));
    this.socket?.send(JSON.stringify({ op: 'run.done', sessionId: id, runId }));
    this.running.delete(id);
  }

  private async route(route: Route) {
    const request = route.request();
    const url = new URL(request.url());
    const method = request.method();
    const body = request.postDataJSON?.() as unknown;
    this.calls.push({ method, path: url.pathname + url.search, body });
    const heldIndex = this.heldRequests.findIndex(item => item.method === method && (typeof item.path === 'string' ? item.path === url.pathname : item.path.test(url.pathname)));
    if (heldIndex >= 0) {
      const [held] = this.heldRequests.splice(heldIndex, 1);
      await held.gate.promise;
      if (held.failureStatus) return json(route, { error: 'Synthetic delayed mutation failure.' }, held.failureStatus);
    }

    if (url.pathname.startsWith('/api/font/css/')) return route.fulfill({ status: 200, contentType: 'text/css', body: '' });
    if (url.pathname.startsWith('/api/font/file/')) return route.fulfill({ status: 200, contentType: 'font/woff2', body: '' });
    if (method === 'GET' && url.pathname === '/api/web-token') return json(route, { token: 'e2e-token' });
    if (method === 'POST' && url.pathname === '/api/auth') return json(route, { ok: true });
    if (method === 'GET' && url.pathname === '/api/health') return json(route, { asideApp: true });
    if (method === 'GET' && url.pathname === '/api/profile') return json(route, this.profile);
    if (method === 'GET' && url.pathname === '/api/push/config') return json(route, { publicKey: 'A'.repeat(87) });
    if (url.pathname === '/api/push/presence') return json(route, { ok: true });
    if (method === 'GET' && url.pathname === '/api/sessions') {
      const query = (url.searchParams.get('q') ?? '').toLowerCase();
      const items = this.sessions.filter(item => !query || item.title.toLowerCase().includes(query));
      return json(route, { items, nextCursor: undefined, total: items.length, matched: items.length });
    }
    const sessionMessages = url.pathname.match(/^\/api\/sessions\/([^/]+)\/messages$/);
    if (sessionMessages && method === 'GET') {
      const id = decodeURIComponent(sessionMessages[1]);
      const messages = this.messages.get(id) ?? [];
      return json(route, { sessionId: id, messages, offset: 0, nextSeq: messages.length, running: this.running.has(id) });
    }
    if (sessionMessages && method === 'POST') return this.restSend(route, decodeURIComponent(sessionMessages[1]), body);
    const sessionDetails = url.pathname.match(/^\/api\/sessions\/([^/]+)\/details$/);
    if (sessionDetails && method === 'GET') {
      const item = this.sessions.find(entry => entry.id === decodeURIComponent(sessionDetails[1]));
      return json(route, item ? { id: item.id, title: item.title, status: item.status, isPinned: item.isPinned } : {}, item ? 200 : 404);
    }
    const legacySession = url.pathname.match(/^\/api\/sessions\/([^/]+)$/);
    if (legacySession && method === 'PATCH') {
      const item = this.sessions.find(entry => entry.id === decodeURIComponent(legacySession[1]));
      if (!item) return json(route, { error: 'Missing session.' }, 404);
      Object.assign(item, body);
      return json(route, { id: item.id, title: item.title, status: item.status, isPinned: item.isPinned });
    }
    if (legacySession && method === 'DELETE') {
      const index = this.sessions.findIndex(entry => entry.id === decodeURIComponent(legacySession[1]));
      if (index >= 0) this.sessions.splice(index, 1);
      return json(route, { deleted: true });
    }
    const followups = url.pathname.match(/^\/api\/sessions\/([^/]+)\/followups(?:\/([^/]+))?(?:\/(steer))?$/);
    if (followups) return this.handleFollowups(route, method, decodeURIComponent(followups[1]), followups[2] && decodeURIComponent(followups[2]), followups[3], body);
    if (method === 'POST' && /^\/api\/sessions\/[^/]+\/abort$/.test(url.pathname)) return json(route, { aborted: true });
    if (method === 'GET' && /^\/api\/sessions\/[^/]+\/status$/.test(url.pathname)) return json(route, { running: this.running.has(decodeURIComponent(url.pathname.split('/')[3])) });
    if (method === 'GET' && url.pathname === '/api/models') return json(route, { items: [{ id: 'claude-opus-5-6', name: 'Claude Opus 5.6', provider: 'claude-code', thinkingLevels: ['low', 'high'], supportsFastMode: false }, { id: 'gpt-6.1-sol', name: 'GPT-6.1 Sol', provider: 'openai-codex', thinkingLevels: ['low', 'high'], supportsFastMode: true }, { id: 'gpt-6-luna', name: 'GPT-6 Luna', provider: 'openai-codex', thinkingLevels: ['low'], supportsFastMode: true }], current: { provider: 'openai-codex', modelId: 'gpt-6.1-sol', thinkingLevel: 'high', fastMode: false } });
    if (method === 'PUT' && /^\/api\/sessions\/[^/]+\/model$/.test(url.pathname)) return json(route, body);
    if (method === 'GET' && url.pathname === '/api/usage') return json(route, { providerId: url.searchParams.get('provider'), state: 'ok', windows: [] });
    if (method === 'POST' && url.pathname === '/api/home-snapshot/inspiration/open') {
      return json(route, { inspiration: this.openInspiration((body as { open: string }).open),
        usedInspirations: this.usedInspirations.personal, preparing: this.inspirationPreparing });
    }
    if (method === 'POST' && url.pathname === '/api/home-snapshot/inspiration/used') {
      const scope = url.searchParams.get('scope') === 'personal' ? 'personal' : 'work';
      const titles = (body as { titles: string[] }).titles;
      this.usedInspirations[scope] = [...new Set([...titles, ...this.usedInspirations[scope]])];
      return json(route, { usedInspirations: this.usedInspirations[scope] });
    }
    if (
      (method === 'GET' && url.pathname === '/api/home-snapshot')
      || (method === 'POST' && url.pathname === '/api/home-snapshot/refresh')
      || ((method === 'POST' || method === 'DELETE') && url.pathname === '/api/home-snapshot/dismiss')
    ) {
      if (method === 'POST' && url.pathname === '/api/home-snapshot/refresh') {
        this.homeSnapshot.generatedAtEpoch = Date.now() / 1000;
      }
      if (url.pathname === '/api/home-snapshot/dismiss') {
        const payload = (body && typeof body === 'object' ? body : {}) as Record<string, unknown>;
        const id = typeof payload.id === 'string' ? payload.id.trim() : '';
        if (method === 'POST' && id) this.dismissedHomeIds.add(id);
        if (method === 'DELETE') {
          if (payload.all) this.dismissedHomeIds.clear();
          else if (id) this.dismissedHomeIds.delete(id);
        }
      }
      const scope = url.searchParams.get('scope') === 'personal' ? 'personal' : 'work';
      const keep = (items: Record<string, unknown>[]) => items.filter(item => !this.dismissedHomeIds.has(String(item.id || '')));
      const data = scope === 'work'
        ? {
          ...this.homeSnapshot.work,
          followups: keep(this.homeSnapshot.work.followups),
          commitments: keep(this.homeSnapshot.work.commitments),
          slackActions: keep(this.homeSnapshot.work.slackActions),
          later: keep(this.homeSnapshot.work.later),
        }
        : {
          ...this.homeSnapshot.personal,
          overdue: keep(this.homeSnapshot.personal.overdue),
          needsMe: keep(this.homeSnapshot.personal.needsMe),
          comingUp: keep(this.homeSnapshot.personal.comingUp),
          routines: keep(this.homeSnapshot.personal.routines),
          mailWatch: keep(this.homeSnapshot.personal.mailWatch),
          later: keep(this.homeSnapshot.personal.later),
          todo: keep([...this.homeSnapshot.personal.overdue, ...this.homeSnapshot.personal.needsMe]),
        };
      Object.assign(data, { usedInspirations: this.usedInspirations[scope] });
      const counts = scope === 'work'
        ? {
          followups: (data as typeof this.homeSnapshot.work).followups.filter(f => !f.away).length,
          commitments: (data as typeof this.homeSnapshot.work).commitments.length,
          slack: (data as typeof this.homeSnapshot.work).slackActions.length,
          oneOnOnes: this.homeSnapshot.work.oneOnOnes.filter(o => !o.away).length,
          later: (data as typeof this.homeSnapshot.work).later.length,
          due: (data as typeof this.homeSnapshot.work).commitments.filter(c => c.source === 'Reminder').length,
          aside: 0,
          open: (data as typeof this.homeSnapshot.work).followups.filter(f => !f.away).length
            + (data as typeof this.homeSnapshot.work).commitments.length
            + (data as typeof this.homeSnapshot.work).slackActions.length,
        }
        : {
          followups: 0,
          commitments: 0,
          slack: 0,
          oneOnOnes: 0,
          overdue: (data as typeof this.homeSnapshot.personal).overdue.length,
          needsMe: (data as typeof this.homeSnapshot.personal).needsMe.length,
          comingUp: (data as typeof this.homeSnapshot.personal).comingUp.length,
          routines: (data as typeof this.homeSnapshot.personal).routines.length,
          mailWatch: (data as typeof this.homeSnapshot.personal).mailWatch.length,
          later: (data as typeof this.homeSnapshot.personal).later.length,
          due: (data as typeof this.homeSnapshot.personal).todo.filter(i => i.source === 'Due').length,
          aside: (data as typeof this.homeSnapshot.personal).todo.filter(i => i.source === 'Aside').length,
          open: (data as typeof this.homeSnapshot.personal).todo.length,
        };
      return json(route, {
        version: 3,
        generatedAt: new Date(this.homeSnapshot.generatedAtEpoch * 1000).toISOString(),
        generatedAtEpoch: this.homeSnapshot.generatedAtEpoch,
        date: this.homeSnapshot.date,
        dateLabel: this.homeSnapshot.dateLabel,
        workAwayWindow: this.homeSnapshot.workAwayWindow,
        workAway: this.homeSnapshot.workAway,
        stale: false,
        refreshing: false,
        scope,
        ...data,
        counts,
        scopes: { [scope]: { ...data, counts } },
      });
    }
    if (method === 'GET' && url.pathname === '/api/native/workspace/preferences') return json(route, this.preferences);
    if (method === 'PATCH' && url.pathname === '/api/native/workspace/preferences') { Object.assign(this.preferences, body); return json(route, this.preferences); }
    if (method === 'GET' && url.pathname === '/api/native/projects') return json(route, { items: [{ id: 'project-one-01', name: 'Project One', archivedAt: null }] });
    if (method === 'GET' && url.pathname === '/api/native/sessions') return this.nativeSessions(route, url);
    const nativeSession = url.pathname.match(/^\/api\/native\/sessions\/([^/]+)(?:\/(read|unread|archive|unarchive|share|command))?$/);
    if (nativeSession) return this.nativeSession(route, method, decodeURIComponent(nativeSession[1]), nativeSession[2], body, url);
    if (method === 'GET' && url.pathname === '/api/tabs') return json(route, { tabs: this.tabs, currentAccount: { id: 'account-001', email: 'user@example.com' } });
    if (method === 'POST' && url.pathname === '/api/tabs') return json(route, { tab: this.tabs[0] });
    if (/^\/api\/tabs\/[^/]+\/shot$/.test(url.pathname)) return route.fulfill({ status: 200, contentType: 'image/svg+xml', body: PREVIEW_IMAGE });
    if (/^\/api\/native\/browser\/tabs\/[^/]+\/stream\.mjpeg$/.test(url.pathname)) return route.fulfill({ status: 200, contentType: 'image/svg+xml', body: PREVIEW_IMAGE });
    if (/^\/api\/tabs\/[^/]+\/focus$/.test(url.pathname)) return json(route, { ok: true });
    if (method === 'DELETE' && /^\/api\/tabs\/[^/]+$/.test(url.pathname)) { this.tabs = []; return json(route, { closed: true }); }
    const artifacts = url.pathname.match(/^\/api\/native\/files\/sessions\/([^/]+)\/artifacts$/);
    if (artifacts && method === 'GET') return json(route, { items: [{ name: 'result.txt', path: 'result.txt', absolutePath: '/tmp/result.txt', bytes: 12, mtime: Date.now(), mime: 'text/plain', kind: 'text' }] });
    if (/\/artifact-preview$/.test(url.pathname)) return json(route, { content: 'E2E file content' });
    if (/\/artifacts\/result.txt$/.test(url.pathname)) return route.fulfill({ status: 200, contentType: 'text/plain', body: 'E2E file content' });
    if (method === 'GET' && url.pathname === '/api/native/files/roots') return json(route, { items: [] });
    if (method === 'GET' && url.pathname === '/api/native/workspace/skills') return json(route, { items: this.skills });

    const signature = `${method} ${url.pathname}${url.search}`;
    this.unexpected.push(signature);
    return json(route, { error: `Unexpected E2E API request: ${signature}` }, 501);
  }

  private restSend(route: Route, id: string, body: unknown) {
    const prompt = typeof body === 'object' && body ? String(Reflect.get(body, 'prompt') ?? '') : '';
    if (this.failNextSend) { this.failNextSend = false; return json(route, { error: 'Synthetic delivery failure.' }, 503); }
    const list = this.messages.get(id) ?? [];
    this.messages.set(id, [...list, textMessage(list.length, 'user', prompt)]);
    return json(route, { sessionId: id, runId: 'run-rest-001', running: true });
  }

  private handleFollowups(route: Route, method: string, id: string, itemId: string | undefined, action: string | undefined, body: unknown) {
    const items = this.followups.get(id) ?? [];
    if (method === 'GET' && !itemId) return json(route, { items, isPaused: this.queuePaused });
    if (method === 'POST' && !itemId) { const item = { id: String(Reflect.get(body as object, 'id')), prompt: String(Reflect.get(body as object, 'prompt')), attachments: [], status: 'queued' as const }; items.push(item); this.followups.set(id, items); return json(route, { items, isPaused: this.queuePaused }); }
    if (method === 'POST' && itemId === 'resume') { this.queuePaused = false; return json(route, { items, isPaused: false }); }
    const index = items.findIndex(item => item.id === itemId);
    if (method === 'PATCH' && index >= 0) { Object.assign(items[index], body); return json(route, { items, isPaused: false }); }
    if (method === 'DELETE' && index >= 0) { items.splice(index, 1); return json(route, { items, isPaused: false }); }
    if (method === 'POST' && action === 'steer' && index >= 0) { items.splice(index, 1); return json(route, { items, isPaused: false }); }
    return json(route, { error: 'Missing follow-up.' }, 404);
  }

  private async nativeSessions(route: Route, url: URL) {
    const refreshing = this.nativeRefreshGate;
    if (refreshing) await refreshing.promise;
    const cursor = url.searchParams.get('cursor') ?? '0';
    const delayed = this.delayedNativePage;
    if (delayed?.cursor === cursor) { this.delayedNativePage = undefined; await delayed.gate.promise; }
    const query = (url.searchParams.get('q') ?? '').toLowerCase();
    const projectId = url.searchParams.get('projectId');
    const statuses = url.searchParams.getAll('status');
    const archived = url.searchParams.get('archived');
    let items = this.sessions.filter(item => !query || item.title.toLowerCase().includes(query));
    if (projectId) items = items.filter(item => item.projectId === projectId);
    if (statuses.length) items = items.filter(item => statuses.includes(item.status));
    if (archived === 'only') items = items.filter(item => this.nativeArchivedOverrides.get(item.id) ?? item.archived);
    else if (archived === 'exclude') items = items.filter(item => !(this.nativeArchivedOverrides.get(item.id) ?? item.archived));
    const cursorNumber = Number(cursor);
    const limit = Number(url.searchParams.get('limit') ?? 50);
    const page = items.slice(cursorNumber, cursorNumber + limit);
    const nextCursor = cursorNumber + page.length < items.length ? cursorNumber + page.length : null;
    return json(route, { items: page.map(item => ({ ...item, unread: this.nativeUnreadOverrides.get(item.id) ?? item.unread, pinned: item.isPinned })), nextCursor });
  }

  private nativeSession(route: Route, method: string, id: string, action: string | undefined, body: unknown, url: URL) {
    const item = this.sessions.find(entry => entry.id === id);
    if (method === 'GET' && url.searchParams.get('brief') === 'true') return json(route, { ...this.workspace, sessionId: id });
    if (method === 'PATCH') { if (item) { Object.assign(item, body); if (typeof Reflect.get(body as object, 'pinned') === 'boolean') item.isPinned = Boolean(Reflect.get(body as object, 'pinned')); } return json(route, { result: item }); }
    if (method === 'POST' && action === 'read') { if (item) item.unread = false; return json(route, { result: { unread: false } }); }
    if (method === 'POST' && action === 'unread') { if (item) item.unread = true; return json(route, { result: { unread: true } }); }
    if (method === 'POST' && (action === 'archive' || action === 'unarchive')) { if (item) item.archived = action === 'archive'; return json(route, { result: { archived: action === 'archive' } }); }
    if (method === 'POST' && action === 'share') return json(route, { result: { url: 'https://share.example/snapshot-001' } });
    if (method === 'POST' && action === 'command') {
      const command = typeof body === 'object' && body ? Reflect.get(body, 'command') : undefined;
      if (command === 'sidechat') return json(route, { result: { id: SIDECHAT } });
      if (command === 'branch') return json(route, { result: { session: { id: SIDECHAT } } });
      if (command === 'edit-user-message') return json(route, { result: { ok: true } });
      if (command === 'resolve-suspension' || command === 'cancel-question') { this.workspace = { ...this.workspace, suspension: undefined, status: 'running' }; return json(route, { result: { ok: true } }); }
    }
    return json(route, { error: 'Unsupported native session operation.' }, 400);
  }
}

type Fixtures = { mockAside: MockAside };

export const test = base.extend<Fixtures>({
  mockAside: [async ({ page, browserName }, use) => {
    const mock = new MockAside(page);
    const runtimeErrors: string[] = [];
    page.on('pageerror', error => runtimeErrors.push(`pageerror: ${error.message}`));
    page.on('console', message => {
      if (message.type() !== 'error') return;
      const text = message.text();
      if (browserName === 'webkit' && text === 'Viewport argument key "interactive-widget" not recognized and ignored.') return;
      if (/Failed to load resource: the server responded with a status of 50[13]/.test(text)) return;
      if (mock.allowedConsoleErrors.some(pattern => pattern.test(text))) return;
      runtimeErrors.push(`console: ${text}`);
    });
    await mock.install();
    await use(mock);
    expect(mock.unexpected, `Unexpected API requests:\n${mock.unexpected.join('\n')}`).toEqual([]);
    expect(runtimeErrors, `Unhandled browser errors:\n${runtimeErrors.join('\n')}`).toEqual([]);
  }, { auto: true }],
});

/** Minimizes the floating browser preview where it exists. Phones have no floating preview in the chat. */
export async function minimizeBrowserPreview(page: Page) {
  if (await isPhoneLayout(page)) return;
  await page.getByRole('button', { name: 'Minimize browser preview' }).click();
}

/** True when the app renders its phone layout (tab bar pages, no floating browser preview). */
export function isPhoneLayout(page: Page) {
  return page.evaluate(() => matchMedia('(max-width: 820px)').matches);
}

export { expect };

/** Tap New chat: in the header of a conversation, or in the drawer on Home. */
export async function newChat(page: Page) {
  const home = page.locator('.command-home');
  const button = page.locator('#header').getByRole('button', { name: 'New chat' });
  await expect(home.or(button).first()).toBeVisible();
  if (await home.count()) {
    await page.getByRole('button', { name: 'Open conversations' }).click();
    const drawer = page.getByRole('dialog', { name: 'Conversation menu' });
    // A tap during the slide can press one button and release on another.
    await expect.poll(async () => (await drawer.locator('[data-dialog-surface]').boundingBox())?.x).toBe(0);
    await drawer.getByRole('button', { name: 'New chat', exact: true }).click();
    await expect(drawer).toHaveCount(0);
  } else await button.click();
}
