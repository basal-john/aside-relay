import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  CalendarCheck,
  Check,
  ChevronDown,
  Clock,
  Flag,
  Inbox,
  ListChecks,
  MessageCircle,
  NotebookText,
  RefreshCw,
  Users,
  X,
} from 'lucide-react';
import {
  buildPersonalToday,
  buildWorkNeedsYou,
  cleanDisplayText,
  fallbackBriefingLine,
  formatIsoDate,
  formatSweepAge,
  formatTodayLabel,
  childWeekDefaultDetail,
  nextChildDetail,
  parseHomeSnapshot,
  playbookSetToScope,
  v5Workflows,
  type HomeLaterItem,
  type HomeScope,
  type HomeScopeData,
  type HomeSnapshot,
  type HomeTodoItem,
  type PlaybookSet,
  type V5WorkflowIcon,
  type WorkNeedsYouItem,
} from './homeState';
import type { ChatSession } from './types';
import { clientProfile } from './profile';
import { CompassCard } from './CompassCard';
import { dismissWelcomeBack, isWelcomeBackDismissed, rememberWorkAwayWindow, type WorkAway } from './workAway';

export type StarterCard = { title: string; detail: string; text: string; skill?: string };
/** Desktop starter cards. Prompts that name accounts, channels or people come from the profile. */
export function workStarters(): StarterCard[] {
  const prompts = clientProfile().prompts;
  return [
    { title: 'Check Slack', detail: 'Handle thread or DM', text: '/slack-sweep' },
    { title: 'Team follow-ups', detail: 'Unanswered asks', text: prompts?.teamFollowups || 'Check direct report follow-ups and unanswered asks in the team channel' },
    { title: '1:1 prep', detail: 'Open topics & notes', text: '/one-on-one-prep', skill: 'one-on-one-prep' },
    { title: 'Daily brief', detail: 'Leadership & team status', text: 'brief me', skill: 'basal-brief' },
  ];
}

export function personalStarters(): StarterCard[] {
  const profile = clientProfile();
  const child = profile.prompts?.childWeek;
  const cards: StarterCard[] = [
    { title: 'Run due items', detail: 'Today & overdue items', text: 'Run due-handoff' },
    { title: 'Check mail', detail: 'Deliveries & admin', text: profile.prompts?.checkMail || 'Check my personal email for deliveries, returns, refunds, and urgent personal admin' },
    { title: 'Discord news', detail: 'Catch up on servers', text: 'Discord sweep', skill: 'discord-sweep' },
  ];
  if (profile.childName || child?.text) {
    cards.splice(2, 0, {
      title: child?.title || (profile.childName ? `${profile.childName}'s week` : 'School week'),
      detail: childWeekDefaultDetail(),
      text: child?.text || `Check ${profile.childName}'s school updates and upcoming tests`,
    });
  }
  return cards;
}

export function recentTicket(sessions: ChatSession[]) {
  const recent = sessions.filter(session => !session.archived).sort((a, b) => b.mtime - a.mtime);
  const candidates = [...recent.filter(session => session.status === 'running'), ...recent.slice(0, 5)];
  for (const session of candidates) {
    const key = session.title.match(/\b[A-Z][A-Z0-9]+-\d+\b/)?.[0];
    if (key) return key;
  }
}

function WorkflowGlyph({ kind }: { kind: V5WorkflowIcon }) {
  const props = { size: 17, strokeWidth: 1.7, 'aria-hidden': true as const };
  switch (kind) {
    case 'inbox': return <Inbox {...props} />;
    case 'clock': return <Clock {...props} />;
    case 'flag': return <Flag {...props} />;
    case 'users': return <Users {...props} />;
    case 'notebook': return <NotebookText {...props} />;
    case 'calendar': return <CalendarCheck {...props} />;
    case 'list': return <ListChecks {...props} />;
    case 'message': return <MessageCircle {...props} />;
  }
}

export type V5HomeProps = {
  set: PlaybookSet;
  sessions: ChatSession[];
  canFetch: boolean;
  request: (path: string, init?: RequestInit) => Promise<Response>;
  openSession: (id: string) => void;
  onChoose: (card: StarterCard) => void;
  initialSnapshot?: HomeSnapshot;
  /** Called with each snapshot's Work away state (App opens Home on Personal while away). */
  onWorkAway?: (away: WorkAway | null) => void;
};

/** V6.1 Calm Editorial mobile homepage for Work and Personal views. */
export function V5Home({
  set,
  sessions,
  canFetch,
  request,
  openSession,
  onChoose,
  initialSnapshot,
  onWorkAway,
}: V5HomeProps) {
  const scope: HomeScope = playbookSetToScope(set);
  const [snapshots, setSnapshots] = useState<Partial<Record<HomeScope, HomeScopeData>>>(() => initialSnapshot?.scopes ?? {});
  const [meta, setMeta] = useState<{
    generatedAtEpoch: number;
    date: string;
    dateLabel: string;
  }>(() => ({
    generatedAtEpoch: initialSnapshot?.generatedAtEpoch ?? 0,
    date: initialSnapshot?.date ?? '',
    dateLabel: initialSnapshot?.dateLabel ?? '',
  }));
  const [workAway, setWorkAway] = useState<WorkAway | null>(() => initialSnapshot?.workAway ?? null);
  const [welcomeDismissed, setWelcomeDismissed] = useState(false);
  const onWorkAwayRef = useRef(onWorkAway);
  onWorkAwayRef.current = onWorkAway;
  const [isRefreshing, setRefreshing] = useState(false);
  const [showAllWork, setShowAllWork] = useState(false);
  const [showWorkLater, setShowWorkLater] = useState(false);
  const [showAllPersonalToday, setShowAllPersonalToday] = useState(false);
  const [showAllComingUp, setShowAllComingUp] = useState(false);
  const [activePersonalFold, setActivePersonalFold] = useState<'routines' | 'later' | null>(null);
  const [dismissedIds, setDismissedIds] = useState<Set<string>>(() => new Set());
  const [undoState, setUndoState] = useState<{ id: string; label: string } | null>(null);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [announcement, setAnnouncement] = useState('');
  const mountedRef = useRef(true);
  const refreshInFlightRef = useRef(false);
  const undoTimerRef = useRef<number | undefined>(undefined);

  const clearUndoTimer = useCallback(() => {
    if (undoTimerRef.current !== undefined) {
      window.clearTimeout(undoTimerRef.current);
      undoTimerRef.current = undefined;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearUndoTimer();
    };
  }, [clearUndoTimer]);

  // Reset per-scope disclosure/filter state when switching Work | Personal.
  useEffect(() => {
    setShowAllWork(false);
    setShowWorkLater(false);
    setShowAllPersonalToday(false);
    setShowAllComingUp(false);
    setActivePersonalFold(null);
    setUndoState(null);
    clearUndoTimer();
  }, [clearUndoTimer, scope]);

  // Keep relative update age and local time-of-day overdue rollover fresh once a minute.
  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, []);

  const applyParsedSnapshot = useCallback((parsed: HomeSnapshot) => {
    if (!mountedRef.current) return;
    setSnapshots(current => ({ ...current, ...parsed.scopes }));
    setWorkAway(parsed.workAway);
    rememberWorkAwayWindow(parsed.workAwayWindow);
    onWorkAwayRef.current?.(parsed.workAway);
    setMeta(current => ({
      generatedAtEpoch: parsed.generatedAtEpoch || current.generatedAtEpoch,
      date: parsed.date || current.date,
      dateLabel: parsed.dateLabel || current.dateLabel,
    }));
    setNowMs(Date.now());
  }, []);

  // Load cached snapshot immediately on mount / scope change; poll briefly if backend triggered a background refresh.
  useEffect(() => {
    if (!canFetch) return;
    const controller = new AbortController();
    let pollTimer: number | undefined;
    let pollAttempts = 0;

    async function load() {
      try {
        const response = await request(`/api/home-snapshot?scope=${scope}`, {
          cache: 'no-store',
          signal: controller.signal,
        });
        if (!response.ok || controller.signal.aborted) return;
        const parsed = parseHomeSnapshot(await response.json());
        if (!parsed || controller.signal.aborted) return;
        applyParsedSnapshot(parsed);
        if (parsed.refreshing && pollAttempts < 4 && !controller.signal.aborted) {
          pollAttempts += 1;
          pollTimer = window.setTimeout(() => { void load(); }, 1800);
        }
      } catch {
        // Degrade gracefully: keep existing/empty snapshot without interrupting the home screen.
      }
    }

    void load();
    return () => {
      controller.abort();
      if (pollTimer !== undefined) window.clearTimeout(pollTimer);
    };
  }, [applyParsedSnapshot, canFetch, request, scope]);

  const handleRefresh = useCallback(async () => {
    if (refreshInFlightRef.current || !canFetch) return;
    refreshInFlightRef.current = true;
    setRefreshing(true);
    try {
      const response = await request(`/api/home-snapshot/refresh?scope=${scope}`, {
        method: 'POST',
        cache: 'no-store',
      });
      if (response.ok) {
        const parsed = parseHomeSnapshot(await response.json());
        if (parsed) {
          applyParsedSnapshot(parsed);
          setAnnouncement('Home updated just now.');
        }
      }
    } catch {
      if (mountedRef.current) setAnnouncement('Could not update right now.');
    } finally {
      refreshInFlightRef.current = false;
      if (mountedRef.current) setRefreshing(false);
    }
  }, [applyParsedSnapshot, canFetch, request, scope]);

  const handleDismiss = useCallback(async (id: string, label: string) => {
    if (!id) return;
    setDismissedIds(prev => {
      const next = new Set(prev);
      next.add(id);
      return next;
    });
    const compactLabel = label.length > 42 ? `${label.slice(0, 41).trimEnd()}…` : label;
    setUndoState({ id, label: compactLabel });
    setAnnouncement(`Handled ${compactLabel}.`);
    clearUndoTimer();
    undoTimerRef.current = window.setTimeout(() => {
      if (mountedRef.current) setUndoState(null);
    }, 6000);

    if (!canFetch) return;
    try {
      const response = await request(`/api/home-snapshot/dismiss?scope=${scope}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id }),
        cache: 'no-store',
      });
      if (response.ok) {
        const parsed = parseHomeSnapshot(await response.json());
        if (parsed) applyParsedSnapshot(parsed);
      } else if (mountedRef.current) {
        setDismissedIds(prev => {
          const next = new Set(prev);
          next.delete(id);
          return next;
        });
        setUndoState(null);
        clearUndoTimer();
        setAnnouncement('Could not update item right now.');
      }
    } catch {
      if (mountedRef.current) {
        setDismissedIds(prev => {
          const next = new Set(prev);
          next.delete(id);
          return next;
        });
        setUndoState(null);
        clearUndoTimer();
        setAnnouncement('Could not update item right now.');
      }
    }
  }, [applyParsedSnapshot, canFetch, clearUndoTimer, request, scope]);

  const handleUndoDismiss = useCallback(async () => {
    if (!undoState) return;
    const { id, label } = undoState;
    clearUndoTimer();
    setUndoState(null);
    setDismissedIds(prev => {
      const next = new Set(prev);
      next.delete(id);
      return next;
    });
    setAnnouncement(`Restored ${label}.`);

    if (!canFetch) return;
    try {
      const response = await request(`/api/home-snapshot/dismiss?scope=${scope}`, {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id }),
        cache: 'no-store',
      });
      if (response.ok) {
        const parsed = parseHomeSnapshot(await response.json());
        if (parsed) applyParsedSnapshot(parsed);
      }
    } catch {
      // Optimistic restore already keeps the item visible if server is momentarily unreachable.
    }
  }, [applyParsedSnapshot, canFetch, clearUndoTimer, request, scope, undoState]);

  const scopeData = snapshots[scope];
  const updatedAge = formatSweepAge(meta.generatedAtEpoch, nowMs);
  const dateLabel = formatTodayLabel(meta.dateLabel);
  const isoDate = formatIsoDate(meta.date);

  // --- Work scope ---
  const workNeedsYou = useMemo(
    () => (scope === 'work' ? buildWorkNeedsYou(scopeData, sessions, dismissedIds, nowMs) : []),
    [dismissedIds, nowMs, scope, scopeData, sessions],
  );
  const visibleWorkNeeds = showAllWork ? workNeedsYou : workNeedsYou.slice(0, 5);

  const workLater = useMemo(
    () => (scope === 'work' ? (scopeData?.later ?? []).filter(item => !dismissedIds.has(item.id)) : []),
    [dismissedIds, scope, scopeData?.later],
  );

  const activeFollowupCount = useMemo(
    () => (scopeData?.followups ?? []).filter(item => !item.away && !dismissedIds.has(item.id)).length,
    [dismissedIds, scopeData?.followups],
  );
  const slackActionsCount = useMemo(
    () => (scopeData?.slackActions ?? []).filter(item => !dismissedIds.has(item.id)).length,
    [dismissedIds, scopeData?.slackActions],
  );
  const slackMeta = scopeData?.slackMeta;

  // --- Personal scope ---
  const personalActiveProject = scope === 'personal' ? (scopeData?.activeProject ?? null) : null;
  const personalToday = useMemo(
    () => (scope === 'personal' ? buildPersonalToday(scopeData, sessions, dismissedIds, nowMs) : []),
    [dismissedIds, nowMs, scope, scopeData, sessions],
  );
  const visiblePersonalToday = showAllPersonalToday ? personalToday : personalToday.slice(0, 5);

  const personalComingUp = useMemo(() => {
    if (scope !== 'personal') return [];
    const projectTitle = personalActiveProject?.title ?? null;
    return (scopeData?.comingUp ?? [])
      .filter(item => !dismissedIds.has(item.id))
      .map(item => ({
        ...item,
        displayTitle: cleanDisplayText(item.displayTitle || item.title, projectTitle),
        displayMeta: (item.displayMeta || item.age || '').replace(/\s*·\s*/g, ' ').replace(/\s*[—–]\s*/g, ', '),
      }));
  }, [dismissedIds, personalActiveProject?.title, scope, scopeData?.comingUp]);
  const visibleComingUp = showAllComingUp ? personalComingUp : personalComingUp.slice(0, 4);

  const personalRoutines = useMemo(() => {
    if (scope !== 'personal') return [];
    return (scopeData?.routines ?? [])
      .filter(item => !dismissedIds.has(item.id))
      .map(item => ({
        ...item,
        displayTitle: cleanDisplayText(item.displayTitle || item.title),
        displayMeta: (item.displayMeta || item.age || '').replace(/\s*[—–]\s*/g, ', '),
      }));
  }, [dismissedIds, scope, scopeData?.routines]);

  const personalLater = useMemo(() => {
    if (scope !== 'personal') return [] as HomeLaterItem[];
    return (scopeData?.later ?? []).filter(item => !dismissedIds.has(item.id));
  }, [dismissedIds, scope, scopeData?.later]);

  const personalOverdueCount = useMemo(
    () => personalToday.filter(item => item.overdue).length,
    [personalToday],
  );
  const personalDeliveryCount = useMemo(
    () => personalToday.filter(item => item.kind === 'delivery' || item.source === 'Delivery').length,
    [personalToday],
  );
  const personalMailActiveCount = personalLater.length + personalDeliveryCount;
  const personalChildDetail = useMemo(
    () => nextChildDetail([...personalToday, ...personalComingUp]),
    [personalComingUp, personalToday],
  );

  // Editorial 1-sentence daily lead
  const briefingLine = useMemo(() => {
    const serverLead = (scopeData?.briefingLine ?? '').trim();
    if (serverLead) return serverLead;
    return fallbackBriefingLine(scope, {
      openCount: scope === 'work' ? workNeedsYou.length : personalToday.length,
      comingUpCount: personalComingUp.length,
      activeProjectBadge: personalActiveProject?.badge ?? null,
    });
  }, [
    personalActiveProject?.badge,
    personalComingUp.length,
    personalToday.length,
    scope,
    scopeData?.briefingLine,
    workNeedsYou.length,
  ]);

  const workflows = useMemo(
    () => v5Workflows(scope, {
      followupsCount: activeFollowupCount,
      slackCount: slackActionsCount,
      slackCached: slackMeta?.cached,
      slackLastSweep: slackMeta?.lastSweep,
      overdueCount: personalOverdueCount,
      todayCount: personalToday.length,
      mailActiveCount: personalMailActiveCount,
      childDetail: personalChildDetail,
    }),
    [
      scope,
      activeFollowupCount,
      slackActionsCount,
      slackMeta?.cached,
      slackMeta?.lastSweep,
      personalOverdueCount,
      personalToday.length,
      personalMailActiveCount,
      personalChildDetail,
    ],
  );

  function handleWorkItemTap(item: WorkNeedsYouItem) {
    if (item.sessionId) {
      openSession(item.sessionId);
      return;
    }
    onChoose({ title: item.displayTitle, detail: item.source, text: item.prefill });
  }

  function handleLaterItemTap(item: HomeLaterItem) {
    if (item.sessionId) {
      openSession(item.sessionId);
      return;
    }
    onChoose({ title: item.displayTitle, detail: item.source, text: item.prefill });
  }

  function handlePersonalTodoTap(item: HomeTodoItem) {
    if (item.sessionId) {
      openSession(item.sessionId);
      return;
    }
    onChoose({ title: item.displayTitle || item.title, detail: item.source, text: item.prefill });
  }

  const refreshLabel = isRefreshing
    ? 'Updating…'
    : meta.generatedAtEpoch > 0
      ? `Updated ${updatedAge}`
      : 'Update';

  if (scope === 'work' && workAway?.state === 'away') {
    // Away: only the away screen. No Work items, counts, brief, pills or tiles.
    return <div className="v5-home v6-home v6-away-home" data-scope="work" data-away="">
      <section className="v6-away" aria-labelledby="work-away-title">
        <h1 className="v6-away-title" id="work-away-title">{workAway.headline}</h1>
        {workAway.line && <p className="v6-away-line">{workAway.line}</p>}
        <div className="v6-away-actions">
          {workAway.actions.map(action => (
            <button
              key={action.label}
              type="button"
              className="v6-away-action"
              onClick={() => onChoose({ title: action.label, detail: 'Work', text: action.prompt })}
            >
              {action.label}
            </button>
          ))}
        </div>
      </section>
    </div>;
  }

  const welcomeBack = scope === 'work' && workAway?.state === 'welcomeBack' && !welcomeDismissed
    && !isWelcomeBackDismissed(workAway) ? workAway : null;

  return <div className="v5-home v6-home" data-scope={scope}>
    <p className="sr-only" role="status" aria-live="polite" aria-atomic="true">{announcement}</p>

    <header className="v6-header">
      <div className="v6-header-row">
        <h1 className="home-greeting v6-date">
          <time dateTime={isoDate}>{dateLabel}</time>
        </h1>
        <button
          type="button"
          className="v6-refresh"
          aria-busy={isRefreshing}
          aria-label={isRefreshing ? 'Updating home' : meta.generatedAtEpoch > 0 ? `Refresh home, updated ${updatedAge}` : 'Refresh home'}
          disabled={!canFetch || isRefreshing}
          onClick={() => { void handleRefresh(); }}
        >
          <span>{refreshLabel}</span>
          <RefreshCw size={12} strokeWidth={1.8} aria-hidden="true" />
        </button>
      </div>
      {briefingLine && <p className="v6-lead">{briefingLine}</p>}
    </header>

    {welcomeBack && (
      <div className="v6-welcome" role="status">
        <span className="v6-welcome-copy">{welcomeBack.headline}</span>
        {welcomeBack.actions.map(action => (
          <button
            key={action.label}
            type="button"
            className="v6-welcome-action"
            onClick={() => onChoose({ title: action.label, detail: 'Work', text: action.prompt })}
          >
            {action.label}
          </button>
        ))}
        <button
          type="button"
          className="v6-welcome-dismiss"
          aria-label="Dismiss welcome back"
          onClick={() => { dismissWelcomeBack(welcomeBack); setWelcomeDismissed(true); }}
        >
          <X size={14} strokeWidth={1.8} aria-hidden="true" />
        </button>
      </div>
    )}

    {undoState && (
      <div className="v5-undo-bar v6-undo-bar" role="status">
        <span className="v5-undo-copy">Handled · {undoState.label}</span>
        <button
          type="button"
          className="v5-undo-btn"
          onClick={() => { void handleUndoDismiss(); }}
        >
          Undo
        </button>
      </div>
    )}

    <article className="v5-today v6-sections" aria-label={scope === 'work' ? 'Work overview' : 'Personal overview'}>
      {scope === 'work' ? <>
        {/* Section 1: Needs you */}
        <section className="v6-section" aria-labelledby="needs-you-heading">
          <div className="v6-section-head">
            <h2 className="v6-section-title" id="needs-you-heading">
              Needs you{workNeedsYou.length > 0 && <span className="v5-count"> · {workNeedsYou.length}</span>}
            </h2>
          </div>
          {workNeedsYou.length === 0 ? (
            <div className="v5-empty" role="status">
              <Check size={14} strokeWidth={2} aria-hidden="true" />
              <span>All clear for today</span>
            </div>
          ) : (
            <>
              <ul className="v6-list">
                {visibleWorkNeeds.map(item => (
                  <li key={item.id} className={item.canDismiss ? 'v5-row-item' : undefined}>
                    <button
                      type="button"
                      className="v6-row v6-work-row"
                      onClick={() => handleWorkItemTap(item)}
                    >
                      <span className="v6-row-title">
                        {item.dot && <span className="v6-dot" data-overdue={item.overdue || undefined} aria-hidden="true" />}
                        <span>{item.displayTitle}</span>
                      </span>
                      {item.displayMeta && (
                        <span className="v6-row-meta" data-overdue={item.overdue || undefined}>
                          {item.displayMeta}
                        </span>
                      )}
                    </button>
                    {item.canDismiss && (
                      <button
                        type="button"
                        className="v5-dismiss-btn"
                        aria-label={`Mark handled: ${item.displayTitle}`}
                        title="Mark handled"
                        onClick={event => {
                          event.stopPropagation();
                          void handleDismiss(item.id, item.displayTitle);
                        }}
                      >
                        <span className="v5-dismiss-ring" aria-hidden="true">
                          <Check size={13} strokeWidth={2} />
                        </span>
                      </button>
                    )}
                  </li>
                ))}
              </ul>
              {workNeedsYou.length > 5 && (
                <button
                  type="button"
                  className="v5-more"
                  aria-expanded={showAllWork}
                  onClick={() => setShowAllWork(open => !open)}
                >
                  <span>{showAllWork ? 'Show less' : `+${workNeedsYou.length - 5} more`}</span>
                  <ChevronDown size={13} strokeWidth={1.8} aria-hidden="true" />
                </button>
              )}
            </>
          )}
        </section>

        {/* Quiet collapsed fold for >7-day Work items */}
        {workLater.length > 0 && (
          <section className="v6-folds" aria-label="Later work items">
            <div className="v6-fold-bar">
              <button
                type="button"
                className="v6-fold-pill"
                aria-expanded={showWorkLater}
                onClick={() => setShowWorkLater(open => !open)}
              >
                <span>Later <span className="v5-count">· {workLater.length}</span></span>
                <ChevronDown size={13} strokeWidth={1.8} aria-hidden="true" />
              </button>
            </div>
            {showWorkLater && (
              <ul className="v6-list v6-fold-list">
                {workLater.map(item => (
                  <li key={item.id} className="v5-row-item">
                    <button
                      type="button"
                      className="v6-row v6-later-row"
                      onClick={() => handleLaterItemTap(item)}
                    >
                      <span className="v6-row-title"><span>{item.displayTitle}</span></span>
                      {item.displayMeta && <span className="v6-row-meta">{item.displayMeta}</span>}
                    </button>
                    <button
                      type="button"
                      className="v5-dismiss-btn"
                      aria-label={`Mark handled: ${item.displayTitle}`}
                      title="Mark handled"
                      onClick={event => {
                        event.stopPropagation();
                        void handleDismiss(item.id, item.displayTitle);
                      }}
                    >
                      <span className="v5-dismiss-ring" aria-hidden="true">
                        <Check size={13} strokeWidth={2} />
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        )}
      </> : <>
        {/* Personal Section 1: Today (unified Overdue + Needs me + deliveries + open decisions) */}
        <section className="v6-section" aria-labelledby="personal-today-heading">
          <div className="v6-section-head">
            <h2 className="v6-section-title" id="personal-today-heading">
              Today{personalToday.length > 0 && <span className="v5-count"> · {personalToday.length}</span>}
            </h2>
          </div>
          {personalToday.length === 0 ? (
            <div className="v5-empty" role="status">
              <Check size={14} strokeWidth={2} aria-hidden="true" />
              <span>All clear for today</span>
            </div>
          ) : (
            <>
              <ul className="v6-list">
                {visiblePersonalToday.map(item => {
                  const canDismiss = !item.sessionId || item.kind === 'decision';
                  const hasDot = Boolean(item.overdue) || item.kind === 'decision' || Boolean(item.sessionId);
                  return (
                    <li key={item.id} className={canDismiss ? 'v5-row-item' : undefined}>
                      <button
                        type="button"
                        className="v6-row v6-personal-row"
                        onClick={() => handlePersonalTodoTap(item)}
                      >
                        <span className="v6-row-title">
                          {hasDot && <span className="v6-dot" data-overdue={item.overdue || undefined} aria-hidden="true" />}
                          <span>{item.displayTitle}</span>
                        </span>
                        {item.displayMeta && (
                          <span className="v6-row-meta" data-overdue={item.overdue || undefined}>
                            {item.displayMeta}
                          </span>
                        )}
                      </button>
                      {canDismiss && (
                        <button
                          type="button"
                          className="v5-dismiss-btn"
                          aria-label={`Mark handled: ${item.displayTitle}`}
                          title="Mark handled"
                          onClick={event => {
                            event.stopPropagation();
                            void handleDismiss(item.id, item.displayTitle);
                          }}
                        >
                          <span className="v5-dismiss-ring" aria-hidden="true">
                            <Check size={13} strokeWidth={2} />
                          </span>
                        </button>
                      )}
                    </li>
                  );
                })}
              </ul>
              {personalToday.length > 5 && (
                <button
                  type="button"
                  className="v5-more"
                  aria-expanded={showAllPersonalToday}
                  onClick={() => setShowAllPersonalToday(open => !open)}
                >
                  <span>{showAllPersonalToday ? 'Show less' : `+${personalToday.length - 5} more`}</span>
                  <ChevronDown size={13} strokeWidth={1.8} aria-hidden="true" />
                </button>
              )}
            </>
          )}
        </section>

        {/* Personal Section 2: Next 48 hours (top 4 + "+N more") */}
        {personalComingUp.length > 0 && (
          <section className="v6-section v6-section-divided" aria-labelledby="coming-up-heading">
            <div className="v6-section-head">
              <h2 className="v6-section-title" id="coming-up-heading">
                Next 48 hours <span className="v5-count">· {personalComingUp.length}</span>
              </h2>
              {personalActiveProject?.badge && (
                <span className="v5-section-hint">{personalActiveProject.badge}</span>
              )}
            </div>
            <ul className="v6-list">
              {visibleComingUp.map(item => (
                <li key={item.id} className="v5-row-item">
                  <button
                    type="button"
                    className="v6-row v5-coming-up-row"
                    onClick={() => handlePersonalTodoTap(item)}
                  >
                    <span className="v6-row-title"><span>{item.displayTitle}</span></span>
                    {item.displayMeta && <span className="v6-row-meta">{item.displayMeta}</span>}
                  </button>
                  <button
                    type="button"
                    className="v5-dismiss-btn"
                    aria-label={`Mark handled: ${item.displayTitle}`}
                    title="Mark handled"
                    onClick={event => {
                      event.stopPropagation();
                      void handleDismiss(item.id, item.displayTitle);
                    }}
                  >
                    <span className="v5-dismiss-ring" aria-hidden="true">
                      <Check size={13} strokeWidth={2} />
                    </span>
                  </button>
                </li>
              ))}
            </ul>
            {personalComingUp.length > 4 && (
              <button
                type="button"
                className="v5-more"
                aria-expanded={showAllComingUp}
                onClick={() => setShowAllComingUp(open => !open)}
              >
                <span>{showAllComingUp ? 'Show less' : `+${personalComingUp.length - 4} more`}</span>
                <ChevronDown size={13} strokeWidth={1.8} aria-hidden="true" />
              </button>
            )}
          </section>
        )}

        {/* Quiet collapsed footer bar: Routines · N and Later & admin · N */}
        {(personalRoutines.length > 0 || personalLater.length > 0) && (
          <section className="v6-folds" aria-label="Routines and later items">
            <div className="v6-fold-bar">
              {personalRoutines.length > 0 && (
                <button
                  type="button"
                  className="v6-fold-pill"
                  aria-expanded={activePersonalFold === 'routines'}
                  onClick={() => setActivePersonalFold(cur => cur === 'routines' ? null : 'routines')}
                >
                  <span>Routines <span className="v5-count">· {personalRoutines.length}</span></span>
                  <ChevronDown size={13} strokeWidth={1.8} aria-hidden="true" />
                </button>
              )}
              {personalLater.length > 0 && (
                <button
                  type="button"
                  className="v6-fold-pill"
                  aria-expanded={activePersonalFold === 'later'}
                  onClick={() => setActivePersonalFold(cur => cur === 'later' ? null : 'later')}
                >
                  <span>Later &amp; admin <span className="v5-count">· {personalLater.length}</span></span>
                  <ChevronDown size={13} strokeWidth={1.8} aria-hidden="true" />
                </button>
              )}
            </div>
            {activePersonalFold === 'routines' && personalRoutines.length > 0 && (
              <ul className="v6-list v6-fold-list">
                {personalRoutines.map(item => (
                  <li key={item.id} className="v5-row-item">
                    <button
                      type="button"
                      className="v6-row v5-routine-row"
                      onClick={() => handlePersonalTodoTap(item)}
                    >
                      <span className="v6-row-title"><span>{item.displayTitle}</span></span>
                      {item.displayMeta && <span className="v6-row-meta">{item.displayMeta}</span>}
                    </button>
                    <button
                      type="button"
                      className="v5-dismiss-btn"
                      aria-label={`Mark handled: ${item.displayTitle}`}
                      title="Mark handled"
                      onClick={event => {
                        event.stopPropagation();
                        void handleDismiss(item.id, item.displayTitle);
                      }}
                    >
                      <span className="v5-dismiss-ring" aria-hidden="true">
                        <Check size={13} strokeWidth={2} />
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {activePersonalFold === 'later' && personalLater.length > 0 && (
              <ul className="v6-list v6-fold-list">
                {personalLater.map(item => (
                  <li key={item.id} className="v5-row-item">
                    <button
                      type="button"
                      className="v6-row v6-later-row"
                      onClick={() => handleLaterItemTap(item)}
                    >
                      <span className="v6-row-title"><span>{item.displayTitle}</span></span>
                      {item.displayMeta && <span className="v6-row-meta">{item.displayMeta}</span>}
                    </button>
                    <button
                      type="button"
                      className="v5-dismiss-btn"
                      aria-label={`Mark handled: ${item.displayTitle}`}
                      title="Mark handled"
                      onClick={event => {
                        event.stopPropagation();
                        void handleDismiss(item.id, item.displayTitle);
                      }}
                    >
                      <span className="v5-dismiss-ring" aria-hidden="true">
                        <Check size={13} strokeWidth={2} />
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        )}
      </>}
    </article>

    {scope === 'personal' && scopeData?.compass && (
      <CompassCard
        compass={scopeData.compass}
        onCheckIn={(prompt, skill) => onChoose({ title: 'How was today?', detail: 'Evening check-in', text: prompt, skill })}
      />
    )}

    <section className="v6-actions-section" aria-label="Quick actions">
      <div className="v5-workflow-list" role="group" aria-label="Starter prompts">
        {workflows.map(tile => (
          <button
            key={tile.id}
            type="button"
            className="v5-workflow playbook-tile"
            aria-label={`${tile.title} ${tile.detail}`}
            onClick={() => onChoose({ title: tile.title, detail: tile.detail, text: tile.text, skill: tile.skill })}
          >
            <WorkflowGlyph kind={tile.icon} />
            <span className="v5-workflow-copy">
              <strong>{tile.title}</strong>
              <small>{tile.detail}</small>
            </span>
          </button>
        ))}
      </div>
    </section>
  </div>;
}
