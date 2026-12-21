import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Check, ChevronDown, ChevronRight, RefreshCw, X } from 'lucide-react';
import {
  buildPersonalToday,
  buildWorkNeedsYou,
  childWeekDefaultDetail,
  cleanDisplayText,
  formatCompactSweepAge,
  formatIsoDate,
  formatSweepAge,
  parseHomeSnapshot,
  personalTiming,
  playbookSetToScope,
  type HomeLaterItem,
  type HomeScope,
  type HomeScopeData,
  type HomeSnapshot,
  type HomeTodoItem,
  type PlaybookSet,
  type WorkNeedsYouItem,
} from './homeState';
import {
  ackItemMutation,
  ackLegMutation,
  applyFetchResponse,
  beginFetch,
  beginItemToggle,
  beginLegToggle,
  failItemMutation,
  failLegMutation,
  filterStaleResurrections,
  getEffectiveClearedLegIds,
  getLiveSessionSuppression,
  homeSyncCoordinator,
  isValidSnapshotPayload,
  type HomeSyncState,
} from './homeSync';
import { dailyPresentQuote, formatQuoteAttribution } from './dailyQuotes';
import {
  buildPersonalFlatActions,
  buildPersonalHeroModel,
  buildWorkFlatActions,
  buildWorkHeroModel,
  formatCompactDateLabel,
  readClearedLegs,
  saveClearedLegs,
  type HeroActionRow,
  type TravelLeg,
} from './heroRail';
import type { ChatSession } from './types';
import { clientProfile } from './profile';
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

type DismissMetadata = {
  title?: string;
  sessionId?: string | null;
  sourceKey?: string;
  bucket?: string;
  ts?: number;
};

type HeroCheckRowProps = {
  id: string;
  title: string;
  meta?: string;
  overdue?: boolean;
  checked: boolean;
  onToggleCheck: (id: string, title: string, dismissMeta?: DismissMetadata) => void;
  dismissMeta?: DismissMetadata;
  onTap: () => void;
};

function HeroCheckRow({
  id,
  title,
  meta,
  overdue,
  checked,
  onToggleCheck,
  dismissMeta,
  onTap,
}: HeroCheckRowProps) {
  return (
    <li className="hr-row" data-checked={checked || undefined}>
      <button
        type="button"
        role="checkbox"
        aria-checked={checked}
        className="hr-check-btn"
        aria-label={`${checked ? 'Uncheck' : 'Check off'}: ${title}`}
        onClick={() => onToggleCheck(id, title, dismissMeta)}
      >
        <span className="hr-check-circle" aria-hidden="true">
          {checked && <Check size={10} strokeWidth={2.8} />}
        </span>
      </button>
      <button type="button" className="hr-row-main" onClick={onTap}>
        <span className="hr-row-title">{title}</span>
        {meta && (
          <span className="hr-row-meta" data-overdue={(!checked && overdue) || undefined}>
            {meta}
          </span>
        )}
      </button>
    </li>
  );
}

type FlatActionListProps = {
  actions: HeroActionRow[];
  onChoose: (card: StarterCard) => void;
};

function FlatActionList({ actions, onChoose }: FlatActionListProps) {
  if (actions.length === 0) return null;
  return (
    <div className="hr-actions" role="group" aria-label="Quick actions">
      {actions.map(action => (
        <button
          key={action.id}
          type="button"
          className="hr-action-row"
          aria-label={action.meta ? `${action.title} ${action.meta}` : action.title}
          onClick={() => onChoose({ title: action.title, detail: action.meta, text: action.text, skill: action.skill })}
        >
          <span className="hr-action-title">{action.title}</span>
          <span className="hr-action-right">
            {action.meta && <span className="hr-action-meta">{action.meta}</span>}
            <ChevronRight size={14} strokeWidth={1.8} className="hr-chevron" aria-hidden="true" />
          </span>
        </button>
      ))}
    </div>
  );
}

export type V5HomeProps = {
  set: PlaybookSet;
  sessions: ChatSession[];
  canFetch: boolean;
  request: (path: string, init?: RequestInit) => Promise<Response>;
  openSession: (id: string) => void;
  onChoose: (card: StarterCard) => void;
  initialSnapshot?: HomeSnapshot;
  /** Optional clock override for deterministic tests. */
  nowMs?: number;
  /** Called with each snapshot's Work away state (App opens Home on Personal while away). */
  onWorkAway?: (away: WorkAway | null) => void;
};

/** Hero Rail System mobile homepage for Personal and Work views. */
export function V5Home({
  set,
  sessions,
  canFetch,
  request,
  openSession,
  onChoose,
  initialSnapshot,
  nowMs: nowMsProp,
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

  // Per-scope UI disclosure state
  const [showAllHero, setShowAllHero] = useState(false);
  const [showAllComingUp, setShowAllComingUp] = useState(false);
  const [showPersonalRoutines, setShowPersonalRoutines] = useState(false);
  const [showPersonalLater, setShowPersonalLater] = useState(false);
  const [showWorkWaiting, setShowWorkWaiting] = useState(false);
  const [showWorkLater, setShowWorkLater] = useState(false);

  // Revision-guarded sync state (survives V5Home unmount/remount across chat navigation)
  const [syncState, setSyncState] = useState<HomeSyncState>(() => homeSyncCoordinator.readInitial(initialSnapshot));
  const [nowMs, setNowMs] = useState(() => nowMsProp ?? Date.now());
  const [announcement, setAnnouncement] = useState('');
  const [errorNotice, setErrorNotice] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const refreshInFlightRef = useRef(false);
  const lastFocusSyncRef = useRef(0);
  const snapshotsRef = useRef(snapshots);
  snapshotsRef.current = snapshots;

  const effectiveNowMs = nowMsProp ?? nowMs;
  const isoDate = formatIsoDate(meta.date, new Date(effectiveNowMs));
  const effectiveNowMsRef = useRef(effectiveNowMs);
  effectiveNowMsRef.current = effectiveNowMs;
  const isoDateRef = useRef(isoDate);
  isoDateRef.current = isoDate;
  const [localClearedLegs, setLocalClearedLegs] = useState<Set<string>>(() => readClearedLegs(isoDate, effectiveNowMs));

  const commitSync = useCallback((next: HomeSyncState) => {
    homeSyncCoordinator.commit(next);
  }, []);

  const checkedIds = syncState.checkedByScope[scope];
  const clearedLegIds = useMemo(
    () => getEffectiveClearedLegIds(syncState, localClearedLegs),
    [localClearedLegs, syncState],
  );

  useEffect(() => {
    mountedRef.current = true;
    const unsubscribe = homeSyncCoordinator.subscribe(next => {
      if (mountedRef.current) setSyncState(next);
    });
    homeSyncCoordinator.reconcileOnMount(initialSnapshot);
    return () => {
      mountedRef.current = false;
      unsubscribe();
    };
  // Only reconcile on mount/unmount (initialSnapshot is used for cold mount seeding)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Reset disclosure toggles when switching Work | Personal.
  useEffect(() => {
    setShowAllHero(false);
    setShowAllComingUp(false);
    setShowPersonalRoutines(false);
    setShowPersonalLater(false);
    setShowWorkWaiting(false);
    setShowWorkLater(false);
    setErrorNotice(null);
  }, [scope]);

  // Keep relative clock and midnight quote rollover fresh once a minute.
  useEffect(() => {
    if (nowMsProp !== undefined) return;
    const timer = window.setInterval(() => setNowMs(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, [nowMsProp]);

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
    // Only update cleared travel legs from Personal (or full unscoped) responses — never let
    // a Work or Work Away response wipe Personal itinerary clearances!
    if (Array.isArray(parsed.clearedLegIds) && parsed.scopes?.personal) {
      const serverSet = new Set(parsed.clearedLegIds);
      setLocalClearedLegs(serverSet);
      saveClearedLegs(isoDateRef.current, serverSet, effectiveNowMsRef.current);
    }
    if (nowMsProp === undefined) setNowMs(Date.now());
  }, [nowMsProp]);

  const fetchLatestSnapshot = useCallback(async (
    targetScope: HomeScope,
    signal?: AbortSignal,
  ): Promise<{ parsed?: HomeSnapshot; rejectedByRevision?: boolean }> => {
    const { nextState: started, token } = beginFetch(homeSyncCoordinator.state, targetScope);
    commitSync(started);
    const response = await request(`/api/home-snapshot?scope=${targetScope}`, {
      cache: 'no-store',
      ...(signal ? { signal } : {}),
    });
    if (!response.ok || signal?.aborted) return {};
    const parsed = parseHomeSnapshot(await response.json());
    if (!parsed || signal?.aborted) return {};
    const { nextState, accepted } = applyFetchResponse(homeSyncCoordinator.state, token, parsed, 'get');
    if (!accepted) {
      const revRejected = typeof parsed.dismissRevision === 'number'
        && parsed.dismissRevision < homeSyncCoordinator.state.serverRevision;
      return { rejectedByRevision: revRejected };
    }
    commitSync(nextState);
    applyParsedSnapshot(parsed);
    return { parsed };
  }, [applyParsedSnapshot, commitSync, request]);

  // Load cached snapshot immediately on mount / scope change; poll briefly if backend triggered a background refresh.
  useEffect(() => {
    if (!canFetch) return;
    const controller = new AbortController();
    let pollTimer: number | undefined;
    let pollAttempts = 0;
    let revRetryCount = 0;

    async function load() {
      try {
        const result = await fetchLatestSnapshot(scope, controller.signal);
        if (controller.signal.aborted) return;
        // If our initial mount GET lost a race against an in-flight POST that bumped serverRevision
        // and we still have no snapshot for this scope, do ONE bounded immediate re-fetch.
        if (result.rejectedByRevision && !snapshotsRef.current[scope] && revRetryCount < 1) {
          revRetryCount += 1;
          void load();
          return;
        }
        if (result.parsed?.refreshing && pollAttempts < 4) {
          pollAttempts += 1;
          pollTimer = window.setTimeout(() => { void load(); }, 1800);
        }
      } catch {
        // Degrade gracefully without interrupting the home screen.
      }
    }

    void load();
    return () => {
      controller.abort();
      if (pollTimer !== undefined) window.clearTimeout(pollTimer);
    };
  }, [canFetch, fetchLatestSnapshot, scope]);

  // Re-sync when returning to the app/tab so dismissals from another device stay consistent.
  useEffect(() => {
    if (!canFetch) return;
    let focusController: AbortController | null = null;
    const syncOnReturn = () => {
      if (document.visibilityState === 'hidden') return;
      const now = Date.now();
      if (now - lastFocusSyncRef.current < 15_000) return;
      lastFocusSyncRef.current = now;
      focusController?.abort();
      focusController = new AbortController();
      void fetchLatestSnapshot(scope, focusController.signal).catch(() => {});
    };
    document.addEventListener('visibilitychange', syncOnReturn);
    window.addEventListener('focus', syncOnReturn);
    return () => {
      focusController?.abort();
      document.removeEventListener('visibilitychange', syncOnReturn);
      window.removeEventListener('focus', syncOnReturn);
    };
  }, [canFetch, fetchLatestSnapshot, scope]);

  const handleRefresh = useCallback(async () => {
    if (refreshInFlightRef.current || !canFetch) return;
    refreshInFlightRef.current = true;
    const targetScope = scope;
    setRefreshing(true);
    setErrorNotice(null);
    const { nextState: started, token } = beginFetch(homeSyncCoordinator.state, targetScope);
    commitSync(started);
    try {
      const response = await request(`/api/home-snapshot/refresh?scope=${targetScope}`, {
        method: 'POST',
        cache: 'no-store',
      });
      if (!response.ok) {
        if (mountedRef.current) {
          setErrorNotice('Could not refresh right now.');
          setAnnouncement('Could not update right now.');
        }
        return;
      }
      const parsed = parseHomeSnapshot(await response.json());
      const { nextState, accepted } = applyFetchResponse(homeSyncCoordinator.state, token, parsed, 'refresh');
      if (accepted && parsed) {
        commitSync(nextState);
        applyParsedSnapshot(parsed);
        if (mountedRef.current) setAnnouncement('Home updated just now.');
      } else if (mountedRef.current) {
        setAnnouncement('Home is already up to date.');
      }
    } catch {
      if (mountedRef.current) {
        setErrorNotice('Could not refresh right now.');
        setAnnouncement('Could not update right now.');
      }
    } finally {
      refreshInFlightRef.current = false;
      if (mountedRef.current) setRefreshing(false);
    }
  }, [applyParsedSnapshot, canFetch, commitSync, request, scope]);

  const handleToggleCheck = useCallback(async (id: string, label: string, dismissMeta?: DismissMetadata) => {
    if (!id) return;
    if (!canFetch) {
      setErrorNotice('Reconnect to save changes.');
      setAnnouncement('Offline. Reconnect to save changes.');
      return;
    }
    const targetScope = scope;
    const { nextState: optimistic, desired, seq } = beginItemToggle(homeSyncCoordinator.state, targetScope, id);
    commitSync(optimistic);
    setErrorNotice(null);

    const compactLabel = label.length > 42 ? `${label.slice(0, 41).trimEnd()}…` : label;
    setAnnouncement(desired ? `Checked off ${compactLabel}.` : `Restored ${compactLabel}.`);

    await homeSyncCoordinator.enqueueItem(id, async () => {
      // Skip superseded intermediate requests when rapid clicks already queued a newer intent.
      const latestPending = homeSyncCoordinator.state.pendingItems.get(id);
      if (latestPending && latestPending.seq !== seq) return;

      const payload: Record<string, unknown> = { id };
      if (desired) {
        const rawTitle = (dismissMeta?.title || label || '').trim();
        if (rawTitle) payload.title = rawTitle;
        if (dismissMeta?.sessionId) payload.sessionId = dismissMeta.sessionId;
        if (dismissMeta?.sourceKey) payload.sourceKey = dismissMeta.sourceKey;
        if (dismissMeta?.bucket) payload.bucket = dismissMeta.bucket;
        if (typeof dismissMeta?.ts === 'number' && Number.isFinite(dismissMeta.ts) && dismissMeta.ts > 0) {
          payload.ts = dismissMeta.ts;
        }
      }

      try {
        let response: Response;
        try {
          response = await request(`/api/home-snapshot/dismiss?scope=${targetScope}`, {
            method: desired ? 'POST' : 'DELETE',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
            cache: 'no-store',
          });
          // Fallback for strict intermediaries that strip DELETE JSON bodies (non-throwing fetch).
          if (!desired && response.status === 400) {
            response = await request(
              `/api/home-snapshot/dismiss?scope=${targetScope}&id=${encodeURIComponent(id)}`,
              { method: 'DELETE', cache: 'no-store' },
            );
          }
        } catch (firstErr) {
          // Fallback when chat.request throws ApiError(status: 400) on stripped DELETE body.
          const is400 = Boolean(
            !desired && firstErr && typeof firstErr === 'object' && 'status' in firstErr
            && (firstErr as { status?: unknown }).status === 400,
          );
          if (!is400) throw firstErr;
          response = await request(
            `/api/home-snapshot/dismiss?scope=${targetScope}&id=${encodeURIComponent(id)}`,
            { method: 'DELETE', cache: 'no-store' },
          );
        }
        if (response.ok) {
          let parsedAck: HomeSnapshot | undefined;
          try {
            parsedAck = parseHomeSnapshot(await response.json());
          } catch {}
          const prevServerRev = homeSyncCoordinator.state.serverRevision;
          commitSync(ackItemMutation(homeSyncCoordinator.state, id, seq, targetScope, desired, parsedAck));
          // On Undo (DELETE), apply the restored snapshot immediately ONLY if revision did not regress.
          const ackRev = typeof parsedAck?.dismissRevision === 'number' ? parsedAck.dismissRevision : undefined;
          const ackIsFresh = ackRev === undefined || ackRev >= prevServerRev;
          if (!desired && ackIsFresh && isValidSnapshotPayload(parsedAck, targetScope)) {
            applyParsedSnapshot(parsedAck);
          }
        } else {
          const { nextState, rolledBack } = failItemMutation(homeSyncCoordinator.state, id, seq, targetScope);
          commitSync(nextState);
          if (rolledBack && mountedRef.current) {
            setErrorNotice('Could not save item change.');
            setAnnouncement('Could not update item right now.');
          }
        }
      } catch {
        const { nextState, rolledBack } = failItemMutation(homeSyncCoordinator.state, id, seq, targetScope);
        commitSync(nextState);
        if (rolledBack && mountedRef.current) {
          setErrorNotice('Could not save item change.');
          setAnnouncement('Could not update item right now.');
        }
      }
    });
  }, [applyParsedSnapshot, canFetch, commitSync, request, scope]);

  const handleToggleLeg = useCallback((leg: TravelLeg) => {
    if (!canFetch) {
      setErrorNotice('Reconnect to save changes.');
      setAnnouncement('Offline. Reconnect to save changes.');
      return;
    }
    const { nextState: optimistic, desired, seq } = beginLegToggle(homeSyncCoordinator.state, leg.id, localClearedLegs);
    commitSync(optimistic);
    const nextLocal = getEffectiveClearedLegIds(optimistic, localClearedLegs);
    setLocalClearedLegs(nextLocal);
    saveClearedLegs(isoDateRef.current, nextLocal, effectiveNowMsRef.current);

    const eventDate = typeof leg.ts === 'number' && Number.isFinite(leg.ts) && leg.ts > 0
      ? formatIsoDate(undefined, new Date(leg.ts * 1000))
      : isoDateRef.current;

    void homeSyncCoordinator.enqueueLeg(leg.id, async () => {
      const latestPending = homeSyncCoordinator.state.pendingLegs.get(leg.id);
      if (latestPending && latestPending.seq !== seq) return;
      try {
        const body: Record<string, unknown> = { id: leg.id };
        if (desired && eventDate) body.eventDate = eventDate;
        if (leg.sourceKey) body.sourceKey = leg.sourceKey;
        let response: Response;
        try {
          response = await request(`/api/home-snapshot/travel-leg?scope=personal`, {
            method: desired ? 'POST' : 'DELETE',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
            cache: 'no-store',
          });
          if (!desired && response.status === 400) {
            response = await request(
              `/api/home-snapshot/travel-leg?scope=personal&id=${encodeURIComponent(leg.id)}`,
              { method: 'DELETE', cache: 'no-store' },
            );
          }
        } catch (firstErr) {
          const is400 = Boolean(
            !desired && firstErr && typeof firstErr === 'object' && 'status' in firstErr
            && (firstErr as { status?: unknown }).status === 400,
          );
          if (!is400) throw firstErr;
          response = await request(
            `/api/home-snapshot/travel-leg?scope=personal&id=${encodeURIComponent(leg.id)}`,
            { method: 'DELETE', cache: 'no-store' },
          );
        }
        if (response.ok) {
          let parsedAck: HomeSnapshot | undefined;
          try {
            parsedAck = parseHomeSnapshot(await response.json());
          } catch {}
          const acked = ackLegMutation(homeSyncCoordinator.state, leg.id, seq, desired, parsedAck);
          commitSync(acked);
          const mergedLegs = getEffectiveClearedLegIds(acked);
          if (mountedRef.current) setLocalClearedLegs(mergedLegs);
          saveClearedLegs(isoDateRef.current, mergedLegs, effectiveNowMsRef.current);
        } else {
          const { nextState, rolledBack } = failLegMutation(homeSyncCoordinator.state, leg.id, seq);
          commitSync(nextState);
          if (rolledBack) {
            const reverted = getEffectiveClearedLegIds(nextState);
            if (mountedRef.current) {
              setLocalClearedLegs(reverted);
              setErrorNotice('Could not save itinerary step.');
            }
            saveClearedLegs(isoDateRef.current, reverted, effectiveNowMsRef.current);
          }
        }
      } catch {
        const { nextState, rolledBack } = failLegMutation(homeSyncCoordinator.state, leg.id, seq);
        commitSync(nextState);
        if (rolledBack) {
          const reverted = getEffectiveClearedLegIds(nextState);
          if (mountedRef.current) {
            setLocalClearedLegs(reverted);
            setErrorNotice('Could not save itinerary step.');
          }
          saveClearedLegs(isoDateRef.current, reverted, effectiveNowMsRef.current);
        }
      }
    });
  }, [canFetch, commitSync, localClearedLegs, request]);

  const rawScopeData = snapshots[scope];
  const scopeData = useMemo(
    () => filterStaleResurrections(syncState, scope, rawScopeData),
    [rawScopeData, scope, syncState],
  );
  const updatedAge = formatSweepAge(meta.generatedAtEpoch, effectiveNowMs);
  const compactAge = formatCompactSweepAge(meta.generatedAtEpoch, effectiveNowMs);
  const compactDate = formatCompactDateLabel(meta.dateLabel, meta.date, new Date(effectiveNowMs));

  const quoteSourceDate = nowMsProp !== undefined
    ? nowMsProp
    : !canFetch && meta.date
      ? meta.date
      : effectiveNowMs;
  const todayQuote = useMemo(() => dailyPresentQuote(quoteSourceDate), [quoteSourceDate]);
  const quoteAttribution = useMemo(() => formatQuoteAttribution(todayQuote), [todayQuote]);

  // Suppress server-dismissed live sessions while keeping just-checked items visible for immediate Undo.
  const { dismissedIds: liveDismissedIds, dismissedSessions: liveDismissedSessions } = useMemo(
    () => getLiveSessionSuppression(syncState, scope),
    [scope, syncState],
  );

  // On cold reload while the initial snapshot GET is still in flight, hold live-session synthesis
  // so previously dismissed chats never flash unchecked before server tombstones arrive.
  const effectiveSessions = (canFetch && !rawScopeData) ? [] : sessions;

  // --- Work scope ---
  const workNeedsYou = useMemo(
    () => (scope === 'work'
      ? buildWorkNeedsYou(scopeData, effectiveSessions, liveDismissedIds, effectiveNowMs, liveDismissedSessions)
      : []),
    [effectiveNowMs, effectiveSessions, liveDismissedIds, liveDismissedSessions, scope, scopeData],
  );
  const workLater = useMemo(
    () => (scope === 'work' ? (scopeData?.later ?? []) : []),
    [scope, scopeData?.later],
  );
  const workHero = useMemo(
    () => (scope === 'work'
      ? buildWorkHeroModel({
          scopeData,
          workNeedsYou,
          workLater,
          checkedIds,
          nowMs: effectiveNowMs,
        })
      : null),
    [checkedIds, effectiveNowMs, scope, scopeData, workLater, workNeedsYou],
  );
  const workFlatActions = useMemo(
    () => (scope === 'work' && workHero ? buildWorkFlatActions({ slackCount: workHero.slackTodoCount }) : []),
    [scope, workHero],
  );

  // --- Personal scope ---
  const personalActiveProject = scope === 'personal' ? (scopeData?.activeProject ?? null) : null;
  const personalToday = useMemo(
    () => (scope === 'personal'
      ? buildPersonalToday(scopeData, effectiveSessions, liveDismissedIds, effectiveNowMs, liveDismissedSessions)
      : []),
    [effectiveNowMs, effectiveSessions, liveDismissedIds, liveDismissedSessions, scope, scopeData],
  );
  const personalComingUp = useMemo(() => {
    if (scope !== 'personal') return [];
    const projectTitle = personalActiveProject?.title ?? null;
    return (scopeData?.comingUp ?? []).map(item => ({
      ...item,
      displayTitle: cleanDisplayText(item.displayTitle || item.title, projectTitle),
      displayMeta: personalTiming(item.displayMeta || item.age || ''),
    }));
  }, [personalActiveProject?.title, scope, scopeData?.comingUp]);
  const personalRoutines = useMemo(() => {
    if (scope !== 'personal') return [];
    return (scopeData?.routines ?? []).map(item => ({
      ...item,
      displayTitle: cleanDisplayText(item.displayTitle || item.title),
      displayMeta: (item.displayMeta || item.age || '').replace(/\s*[—–]\s*/g, ', '),
    }));
  }, [scope, scopeData?.routines]);
  const personalLater = useMemo(
    () => (scope === 'personal' ? (scopeData?.later ?? []) : ([] as HomeLaterItem[])),
    [scope, scopeData?.later],
  );

  const personalHero = useMemo(
    () => (scope === 'personal'
      ? buildPersonalHeroModel({
          todayItems: personalToday,
          comingUp: personalComingUp,
          later: personalLater,
          mailWatch: scopeData?.mailWatch,
          activeProject: personalActiveProject,
          briefingLine: scopeData?.briefingLine,
          quote: todayQuote,
          nowMs: effectiveNowMs,
        })
      : null),
    [
      effectiveNowMs,
      personalActiveProject,
      personalComingUp,
      personalLater,
      personalToday,
      scope,
      scopeData?.briefingLine,
      scopeData?.mailWatch,
      todayQuote,
    ],
  );

  // Non-zero flat action counts for Personal
  const personalUncheckedDueCount = useMemo(
    () => personalToday.filter(item => !checkedIds.has(item.id) && (item.kind === 'due' || Boolean(item.overdue))).length,
    [checkedIds, personalToday],
  );
  const personalUncheckedOverdueCount = useMemo(
    () => personalToday.filter(item => !checkedIds.has(item.id) && Boolean(item.overdue)).length,
    [checkedIds, personalToday],
  );
  const personalDeliveryCount = useMemo(
    () => personalToday.filter(item => !checkedIds.has(item.id) && (item.kind === 'delivery' || item.source === 'Delivery')).length,
    [checkedIds, personalToday],
  );
  const personalUncheckedLaterCount = useMemo(() => {
    const laterList = personalHero?.later ?? personalLater;
    return laterList.filter(item => !checkedIds.has(item.id)).length;
  }, [checkedIds, personalHero?.later, personalLater]);

  const personalFlatActions = useMemo(
    () => (scope === 'personal'
      ? buildPersonalFlatActions({
          dueCount: personalUncheckedDueCount,
          overdueCount: personalUncheckedOverdueCount,
          mailActiveCount: personalUncheckedLaterCount + personalDeliveryCount,
        })
      : []),
    [
      personalDeliveryCount,
      personalUncheckedDueCount,
      personalUncheckedLaterCount,
      personalUncheckedOverdueCount,
      scope,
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

  if (scope === 'work' && workAway?.state === 'away') {
    // Away: only the away screen. No Work items, counts, brief, pills or tiles.
    return (
      <div className="v5-home v6-home v6-away-home hr-home" data-scope="work" data-away="">
        <p className="sr-only" role="status" aria-live="polite" aria-atomic="true">{announcement}</p>
        {canFetch && (
          <div className="hr-away-bar">
            <button
              type="button"
              className="hr-refresh-btn hr-away-refresh-btn"
              data-refreshing={isRefreshing || undefined}
              aria-busy={isRefreshing}
              aria-label={isRefreshing ? 'Updating home' : 'Refresh home'}
              title="Refresh"
              disabled={isRefreshing}
              onClick={() => { void handleRefresh(); }}
            >
              <RefreshCw
                size={15}
                strokeWidth={2}
                className={isRefreshing ? 'hr-refresh-icon is-spinning' : 'hr-refresh-icon'}
                aria-hidden="true"
              />
            </button>
          </div>
        )}
        {canFetch && errorNotice && (
          <div className="hr-error" role="alert">
            <span className="hr-error-text">{errorNotice}</span>
            <button
              type="button"
              className="hr-error-dismiss"
              aria-label="Dismiss error"
              onClick={() => setErrorNotice(null)}
            >
              ×
            </button>
          </div>
        )}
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
      </div>
    );
  }

  const welcomeBack = scope === 'work' && workAway?.state === 'welcomeBack' && !welcomeDismissed
    && !isWelcomeBackDismissed(workAway) ? workAway : null;

  // Compute header right-hand status + accent
  let headerStatus = 'All clear';
  let statusAccent: 'green' | 'muted' = 'green';

  if (scope === 'personal' && personalHero) {
    if (personalHero.mode === 'quiet') {
      headerStatus = 'Open day';
      statusAccent = 'green';
    } else if (personalHero.mode === 'ordinary') {
      const total = personalHero.todayItems.length;
      const done = personalHero.todayItems.filter(item => checkedIds.has(item.id) || clearedLegIds.has(item.id)).length;
      headerStatus = `${done} of ${total} done`;
      statusAccent = done > 0 ? 'green' : 'muted';
    } else {
      const total = personalHero.actions.length;
      const done = personalHero.actions.filter(item => checkedIds.has(item.id) || clearedLegIds.has(item.id)).length;
      if (total === 0 || personalToday.length === 0) {
        headerStatus = 'Today clear';
        statusAccent = 'green';
      } else if (done === total) {
        headerStatus = 'All clear';
        statusAccent = 'green';
      } else {
        headerStatus = `${done} of ${total} done`;
        statusAccent = done > 0 ? 'green' : 'muted';
      }
    }
  } else if (scope === 'work' && workHero) {
    if (workHero.meetingCount > 0) {
      headerStatus = `${workHero.meetingCount} ${workHero.meetingCount === 1 ? 'meeting' : 'meetings'}`;
      statusAccent = 'muted';
    } else if (workHero.heroActions.length > 0) {
      const total = workHero.heroActions.length;
      const done = workHero.heroActions.filter(item => checkedIds.has(item.id)).length;
      headerStatus = `${done} of ${total} done`;
      statusAccent = done > 0 ? 'green' : 'muted';
    } else {
      headerStatus = 'All clear';
      statusAccent = 'green';
    }
  }

  const refreshAriaLabel = isRefreshing
    ? 'Updating home'
    : meta.generatedAtEpoch > 0
      ? `Refresh home, ${headerStatus}, updated ${updatedAge}`
      : `Refresh home, ${headerStatus}`;

  const personalHeroMode = personalHero?.mode ?? 'quiet';
  const heroModeAttr = scope === 'work' ? 'work' : personalHeroMode;

  // Derived visible slices for Personal
  const personalTravelVisibleActions = personalHero?.mode === 'travel'
    ? (showAllHero ? personalHero.actions : personalHero.actions.slice(0, 4))
    : [];
  const personalOrdinaryVisibleToday = personalHero?.mode === 'ordinary'
    ? (showAllHero ? personalHero.todayItems : personalHero.todayItems.slice(0, 5))
    : [];
  const personalOrdinaryDone = personalHero?.mode === 'ordinary'
    ? personalHero.todayItems.filter(item => checkedIds.has(item.id) || clearedLegIds.has(item.id)).length
    : 0;
  const personalOrdinaryPct = personalHero?.mode === 'ordinary' && personalHero.todayItems.length > 0
    ? Math.round((personalOrdinaryDone / personalHero.todayItems.length) * 100)
    : 0;

  const personalRailComingUp = personalHero
    ? (personalHero.mode === 'travel' ? personalHero.nonTripComingUp : personalHero.comingUp)
    : [];
  const visiblePersonalComingUp = showAllComingUp ? personalRailComingUp : personalRailComingUp.slice(0, 4);
  const personalRailLater = personalHero?.later ?? personalLater;

  // Derived visible slices for Work
  const workHeroActions = workHero?.heroActions ?? [];
  const visibleWorkHeroActions = showAllHero ? workHeroActions : workHeroActions.slice(0, 5);
  const workHeroDone = workHeroActions.filter(item => checkedIds.has(item.id)).length;
  const workHeroPct = workHeroActions.length > 0 ? Math.round((workHeroDone / workHeroActions.length) * 100) : 0;

  return (
    <div className="v5-home hr-home" data-scope={scope} data-hero-mode={heroModeAttr}>
      <p className="sr-only" role="status" aria-live="polite" aria-atomic="true">{announcement}</p>

      <header className="hr-header">
        <h1 className="home-greeting hr-date">
          <time dateTime={isoDate}>{compactDate}</time>
        </h1>
        <div className="hr-header-right">
          <button
            type="button"
            className="hr-status-btn"
            data-accent={statusAccent}
            aria-busy={isRefreshing}
            aria-label={isRefreshing ? 'Updating home' : `${headerStatus}. Tap to refresh.`}
            disabled={!canFetch || isRefreshing}
            onClick={() => { void handleRefresh(); }}
          >
            {isRefreshing ? 'Updating…' : headerStatus}
          </button>
          <button
            type="button"
            className="hr-refresh-btn"
            data-refreshing={isRefreshing || undefined}
            aria-busy={isRefreshing}
            aria-label={refreshAriaLabel}
            title={meta.generatedAtEpoch > 0 ? `Refresh (updated ${updatedAge})` : 'Refresh'}
            disabled={!canFetch || isRefreshing}
            onClick={() => { void handleRefresh(); }}
          >
            {compactAge && !isRefreshing && (
              <span className="hr-refresh-age" aria-hidden="true">{compactAge}</span>
            )}
            <RefreshCw
              size={14}
              strokeWidth={2}
              className={isRefreshing ? 'hr-refresh-icon is-spinning' : 'hr-refresh-icon'}
              aria-hidden="true"
            />
          </button>
        </div>
      </header>

      {errorNotice && (
        <div className="hr-error" role="alert">
          <span className="hr-error-text">{errorNotice}</span>
          <button
            type="button"
            className="hr-error-dismiss"
            aria-label="Dismiss error"
            onClick={() => setErrorNotice(null)}
          >
            <X size={13} strokeWidth={2} aria-hidden="true" />
          </button>
        </div>
      )}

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

      {/* THE SINGLE HERO CARD */}
      {scope === 'personal' && personalHero ? (
        <section className="hr-hero" data-hero-mode={personalHero.mode} aria-label="Personal focus">
          {personalHero.mode === 'travel' && (
            <>
              <div className="hr-hero-head">
                <h2 className="hr-hero-label">
                  {personalHero.dayPrefix} · {personalHero.tripTitle}
                </h2>
                <span className="hr-hero-sky">{personalHero.countdown}</span>
              </div>

              <div className="hr-legs" role="group" aria-label="Travel itinerary">
                {personalHero.legs.map((leg, index) => {
                  const cleared = clearedLegIds.has(leg.id);
                  return (
                    <Fragment key={leg.id}>
                      {index > 0 && <span className="hr-leg-arrow" aria-hidden="true">→</span>}
                      <button
                        type="button"
                        className="hr-leg"
                        aria-pressed={cleared}
                        data-cleared={cleared || undefined}
                        aria-label={`${leg.time} ${leg.label}${cleared ? ', cleared' : ''}`}
                        onClick={() => handleToggleLeg(leg)}
                      >
                        <span className="hr-leg-time">
                          {cleared && <Check size={10} strokeWidth={2.6} className="hr-leg-check" aria-hidden="true" />}
                          <span>{leg.time}</span>
                        </span>
                        <span className="hr-leg-label">{leg.label}</span>
                      </button>
                    </Fragment>
                  );
                })}
              </div>

              {personalHero.actions.length > 0 && (
                <>
                  <div className="hr-hero-divider" aria-hidden="true" />
                  <ul className="hr-list">
                    {personalTravelVisibleActions.map(item => {
                      const isClearedLeg = clearedLegIds.has(item.id);
                      return (
                        <HeroCheckRow
                          key={item.id}
                          id={item.id}
                          title={item.displayTitle}
                          meta={item.displayMeta}
                          overdue={item.overdue}
                          checked={checkedIds.has(item.id) || isClearedLeg}
                          dismissMeta={{
                            title: item.title,
                            sessionId: item.sessionId,
                            sourceKey: item.sourceKey,
                            bucket: item.kind === 'mail' ? 'mailWatch' : (item.overdue ? 'overdue' : 'todo'),
                            ts: item.ts,
                          }}
                          onToggleCheck={(id, title, dm) => {
                            if (isClearedLeg) {
                              handleToggleLeg({
                                id: item.id,
                                time: item.displayMeta,
                                label: item.displayTitle,
                                title: item.title,
                                ts: item.ts,
                                sourceKey: item.sourceKey,
                                item,
                              });
                              return;
                            }
                            void handleToggleCheck(id, title, dm);
                          }}
                          onTap={() => handlePersonalTodoTap(item)}
                        />
                      );
                    })}
                  </ul>
                  {personalHero.actions.length > 4 && (
                    <button
                      type="button"
                      className="hr-more"
                      aria-expanded={showAllHero}
                      onClick={() => setShowAllHero(open => !open)}
                    >
                      <span>{showAllHero ? 'Show less' : `+${personalHero.actions.length - 4} more`}</span>
                      <ChevronDown size={13} strokeWidth={1.8} aria-hidden="true" />
                    </button>
                  )}
                </>
              )}
            </>
          )}

          {personalHero.mode === 'ordinary' && (
            <>
              <div className="hr-hero-head">
                <h2 className="hr-hero-label">Today</h2>
                <span className="hr-hero-green">{personalOrdinaryPct}%</span>
              </div>
              <div
                className="hr-progress-track"
                role="progressbar"
                aria-label="Today's progress"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={personalOrdinaryPct}
              >
                <div className="hr-progress-fill" style={{ width: `${personalOrdinaryPct}%` }} />
              </div>
              <ul className="hr-list">
                {personalOrdinaryVisibleToday.map(item => {
                  const isClearedLeg = clearedLegIds.has(item.id);
                  return (
                    <HeroCheckRow
                      key={item.id}
                      id={item.id}
                      title={item.displayTitle}
                      meta={item.displayMeta}
                      overdue={item.overdue}
                      checked={checkedIds.has(item.id) || isClearedLeg}
                      dismissMeta={{
                        title: item.title,
                        sessionId: item.sessionId,
                        sourceKey: item.sourceKey,
                        bucket: item.overdue ? 'overdue' : 'todo',
                        ts: item.ts,
                      }}
                      onToggleCheck={(id, title, dm) => {
                        if (isClearedLeg) {
                          handleToggleLeg({
                            id: item.id,
                            time: item.displayMeta,
                            label: item.displayTitle,
                            title: item.title,
                            ts: item.ts,
                            sourceKey: item.sourceKey,
                            item,
                          });
                          return;
                        }
                        void handleToggleCheck(id, title, dm);
                      }}
                      onTap={() => handlePersonalTodoTap(item)}
                    />
                  );
                })}
              </ul>
              {personalHero.todayItems.length > 5 && (
                <button
                  type="button"
                  className="hr-more"
                  aria-expanded={showAllHero}
                  onClick={() => setShowAllHero(open => !open)}
                >
                  <span>{showAllHero ? 'Show less' : `+${personalHero.todayItems.length - 5} more`}</span>
                  <ChevronDown size={13} strokeWidth={1.8} aria-hidden="true" />
                </button>
              )}
            </>
          )}

          {personalHero.mode === 'quiet' && (
            <>
              <div className="hr-hero-head">
                <h2 className="hr-hero-label">Today's line</h2>
                <span className="hr-hero-green">All clear</span>
              </div>
              <blockquote className="hr-hero-quote">
                <p className="hr-quote-text hr-quote-hero-text">“{personalHero.quote.text}”</p>
                <footer className="hr-quote-attr">{quoteAttribution}</footer>
              </blockquote>
            </>
          )}
        </section>
      ) : scope === 'work' && workHero ? (
        <section className="hr-hero" data-hero-mode="work" aria-label="Work focus">
          {workHero.nextMeeting ? (
            <>
              <div className="hr-hero-head">
                <h2 className="hr-hero-label">Next up</h2>
                {workHero.nextMeeting.countdown && (
                  <span className="hr-hero-sky">{workHero.nextMeeting.countdown}</span>
                )}
              </div>
              <button
                type="button"
                className="hr-meeting-row"
                onClick={() => {
                  const meeting = workHero.nextMeeting!;
                  if (meeting.sessionId) openSession(meeting.sessionId);
                  else onChoose({ title: meeting.title, detail: meeting.source, text: meeting.prefill });
                }}
              >
                <span className="hr-meeting-title">{workHero.nextMeeting.title}</span>
                <span className="hr-meeting-time">{workHero.nextMeeting.timeLabel}</span>
              </button>
              {workHeroActions.length > 0 && (
                <>
                  <div className="hr-hero-divider" aria-hidden="true" />
                  <ul className="hr-list">
                    {visibleWorkHeroActions.map(item => (
                      <HeroCheckRow
                        key={item.id}
                        id={item.id}
                        title={item.displayTitle}
                        meta={item.displayMeta}
                        overdue={item.overdue}
                        checked={checkedIds.has(item.id)}
                        dismissMeta={{
                          title: item.title,
                          sessionId: item.sessionId,
                          sourceKey: item.sourceKey,
                          bucket: item.kind === 'slack' ? 'slackActions' : item.kind === 'followup' ? 'followups' : 'commitments',
                          ts: item.ts,
                        }}
                        onToggleCheck={(id, title, dm) => { void handleToggleCheck(id, title, dm); }}
                        onTap={() => handleWorkItemTap(item)}
                      />
                    ))}
                  </ul>
                  {workHeroActions.length > 5 && (
                    <button
                      type="button"
                      className="hr-more"
                      aria-expanded={showAllHero}
                      onClick={() => setShowAllHero(open => !open)}
                    >
                      <span>{showAllHero ? 'Show less' : `+${workHeroActions.length - 5} more`}</span>
                      <ChevronDown size={13} strokeWidth={1.8} aria-hidden="true" />
                    </button>
                  )}
                </>
              )}
            </>
          ) : workHeroActions.length > 0 ? (
            <>
              <div className="hr-hero-head">
                <h2 className="hr-hero-label">Next up</h2>
                <span className={workHeroDone > 0 ? 'hr-hero-green' : 'hr-hero-muted'}>
                  {workHeroPct}%
                </span>
              </div>
              <div
                className="hr-progress-track"
                role="progressbar"
                aria-label="Work actions progress"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={workHeroPct}
              >
                <div className="hr-progress-fill" style={{ width: `${workHeroPct}%` }} />
              </div>
              <ul className="hr-list">
                {visibleWorkHeroActions.map(item => (
                  <HeroCheckRow
                    key={item.id}
                    id={item.id}
                    title={item.displayTitle}
                    meta={item.displayMeta}
                    overdue={item.overdue}
                    checked={checkedIds.has(item.id)}
                    dismissMeta={{
                      title: item.title,
                      sessionId: item.sessionId,
                      sourceKey: item.sourceKey,
                      bucket: item.kind === 'slack' ? 'slackActions' : item.kind === 'followup' ? 'followups' : 'commitments',
                      ts: item.ts,
                    }}
                    onToggleCheck={(id, title, dm) => { void handleToggleCheck(id, title, dm); }}
                    onTap={() => handleWorkItemTap(item)}
                  />
                ))}
              </ul>
              {workHeroActions.length > 5 && (
                <button
                  type="button"
                  className="hr-more"
                  aria-expanded={showAllHero}
                  onClick={() => setShowAllHero(open => !open)}
                >
                  <span>{showAllHero ? 'Show less' : `+${workHeroActions.length - 5} more`}</span>
                  <ChevronDown size={13} strokeWidth={1.8} aria-hidden="true" />
                </button>
              )}
            </>
          ) : (
            <>
              <div className="hr-hero-head">
                <h2 className="hr-hero-label">Work</h2>
                <span className="hr-hero-green">All clear</span>
              </div>
              <p className="hr-hero-empty">Nothing waiting on you right now.</p>
            </>
          )}
        </section>
      ) : null}

      {/* FLAT LIST RAIL BELOW HERO CARD (PURE #050507, HAIRLINE DIVIDERS ONLY) */}
      <div className="hr-rail">
        {scope === 'personal' ? (
          <>
            {personalRailComingUp.length > 0 && (
              <section className="hr-rail-group" aria-label="Coming up">
                <h2 className="hr-hero-label">Coming up</h2>
                <ul className="hr-list hr-rail-list">
                  {visiblePersonalComingUp.map(item => {
                    const isClearedTravelLeg = clearedLegIds.has(item.id);
                    return (
                      <HeroCheckRow
                        key={item.id}
                        id={item.id}
                        title={item.displayTitle}
                        meta={item.displayMeta}
                        checked={checkedIds.has(item.id) || isClearedTravelLeg}
                        dismissMeta={{
                          title: item.title,
                          sessionId: item.sessionId,
                          sourceKey: item.sourceKey,
                          bucket: 'comingUp',
                          ts: item.ts,
                        }}
                        onToggleCheck={(id, title, dm) => {
                          if (isClearedTravelLeg) {
                            handleToggleLeg({
                              id: item.id,
                              time: item.displayMeta,
                              label: item.displayTitle,
                              title: item.title,
                              ts: item.ts,
                              sourceKey: item.sourceKey,
                              item,
                            });
                            return;
                          }
                          void handleToggleCheck(id, title, dm);
                        }}
                        onTap={() => handlePersonalTodoTap(item)}
                      />
                    );
                  })}
                </ul>
                {personalRailComingUp.length > 4 && (
                  <button
                    type="button"
                    className="hr-more hr-rail-more"
                    aria-expanded={showAllComingUp}
                    onClick={() => setShowAllComingUp(open => !open)}
                  >
                    <span>{showAllComingUp ? 'Show less' : `+${personalRailComingUp.length - 4} more`}</span>
                    <ChevronDown size={13} strokeWidth={1.8} aria-hidden="true" />
                  </button>
                )}
              </section>
            )}

            {personalRoutines.length > 0 && (
              <section className="hr-disclosure" aria-label="Routines">
                <button
                  type="button"
                  className="hr-disclosure-btn"
                  aria-expanded={showPersonalRoutines}
                  onClick={() => setShowPersonalRoutines(open => !open)}
                >
                  <span>
                    Routines <span className="hr-count">· {personalRoutines.length}</span>
                  </span>
                  <ChevronDown size={14} strokeWidth={1.8} className="hr-chevron" aria-hidden="true" />
                </button>
                {showPersonalRoutines && (
                  <ul className="hr-list hr-disclosure-list">
                    {personalRoutines.map(item => (
                      <HeroCheckRow
                        key={item.id}
                        id={item.id}
                        title={item.displayTitle}
                        meta={item.displayMeta}
                        checked={checkedIds.has(item.id)}
                        dismissMeta={{
                          title: item.title,
                          sourceKey: item.sourceKey,
                          bucket: 'routines',
                          ts: item.ts,
                        }}
                        onToggleCheck={(id, title, dm) => { void handleToggleCheck(id, title, dm); }}
                        onTap={() => handlePersonalTodoTap(item)}
                      />
                    ))}
                  </ul>
                )}
              </section>
            )}

            {personalRailLater.length > 0 && (
              <section className="hr-disclosure" aria-label="Later and admin">
                <button
                  type="button"
                  className="hr-disclosure-btn"
                  aria-expanded={showPersonalLater}
                  onClick={() => setShowPersonalLater(open => !open)}
                >
                  <span>
                    Later &amp; admin <span className="hr-count">· {personalRailLater.length}</span>
                  </span>
                  <ChevronDown size={14} strokeWidth={1.8} className="hr-chevron" aria-hidden="true" />
                </button>
                {showPersonalLater && (
                  <ul className="hr-list hr-disclosure-list">
                    {personalRailLater.map(item => (
                      <HeroCheckRow
                        key={item.id}
                        id={item.id}
                        title={item.displayTitle}
                        meta={item.displayMeta}
                        checked={checkedIds.has(item.id)}
                        dismissMeta={{
                          title: item.title,
                          sessionId: item.sessionId,
                          sourceKey: item.sourceKey,
                          bucket: 'mailWatch',
                          ts: item.ts,
                        }}
                        onToggleCheck={(id, title, dm) => { void handleToggleCheck(id, title, dm); }}
                        onTap={() => handleLaterItemTap(item)}
                      />
                    ))}
                  </ul>
                )}
              </section>
            )}

            <FlatActionList actions={personalFlatActions} onChoose={onChoose} />
          </>
        ) : workHero ? (
          <>
            {workFlatActions.filter(a => a.id === 'slack-sweep').length > 0 && (
              <FlatActionList
                actions={workFlatActions.filter(a => a.id === 'slack-sweep')}
                onChoose={onChoose}
              />
            )}

            {workHero.waitingOnTeam.length > 0 && (
              <section className="hr-disclosure" aria-label="Waiting on team">
                <button
                  type="button"
                  className="hr-disclosure-btn"
                  aria-expanded={showWorkWaiting}
                  onClick={() => setShowWorkWaiting(open => !open)}
                >
                  <span>
                    Waiting on team <span className="hr-count">· {workHero.waitingOnTeam.length}</span>
                  </span>
                  <ChevronDown size={14} strokeWidth={1.8} className="hr-chevron" aria-hidden="true" />
                </button>
                {showWorkWaiting && (
                  <ul className="hr-list hr-disclosure-list">
                    {workHero.waitingOnTeam.map(item => (
                      <HeroCheckRow
                        key={item.id}
                        id={item.id}
                        title={item.displayTitle}
                        meta={item.displayMeta}
                        overdue={item.overdue}
                        checked={checkedIds.has(item.id)}
                        dismissMeta={{
                          title: item.title,
                          sessionId: item.sessionId,
                          sourceKey: item.sourceKey,
                          bucket: 'followups',
                          ts: item.ts,
                        }}
                        onToggleCheck={(id, title, dm) => { void handleToggleCheck(id, title, dm); }}
                        onTap={() => handleWorkItemTap(item)}
                      />
                    ))}
                  </ul>
                )}
              </section>
            )}

            {workHero.later.length > 0 && (
              <section className="hr-disclosure" aria-label="Later work items">
                <button
                  type="button"
                  className="hr-disclosure-btn"
                  aria-expanded={showWorkLater}
                  onClick={() => setShowWorkLater(open => !open)}
                >
                  <span>
                    Later <span className="hr-count">· {workHero.later.length}</span>
                  </span>
                  <ChevronDown size={14} strokeWidth={1.8} className="hr-chevron" aria-hidden="true" />
                </button>
                {showWorkLater && (
                  <ul className="hr-list hr-disclosure-list">
                    {workHero.later.map(item => (
                      <HeroCheckRow
                        key={item.id}
                        id={item.id}
                        title={item.displayTitle}
                        meta={item.displayMeta}
                        checked={checkedIds.has(item.id)}
                        dismissMeta={{
                          title: item.title,
                          sessionId: item.sessionId,
                          sourceKey: item.sourceKey,
                          bucket: 'later',
                          ts: item.ts,
                        }}
                        onToggleCheck={(id, title, dm) => { void handleToggleCheck(id, title, dm); }}
                        onTap={() => handleLaterItemTap(item)}
                      />
                    ))}
                  </ul>
                )}
              </section>
            )}

            <FlatActionList
              actions={workFlatActions.filter(a => a.id !== 'slack-sweep')}
              onChoose={onChoose}
            />
          </>
        ) : null}
      </div>

      {/* BOTTOM DAILY PRESENT-MOMENT QUOTE (Personal Travel & Ordinary only — never duplicated on Quiet, never on Work) */}
      {scope === 'personal' && personalHero && personalHero.mode !== 'quiet' && (
        <aside className="hr-quote-footer" aria-label="Daily quote">
          <blockquote className="hr-quote-block">
            <p className="hr-quote-text hr-quote-footer-text">“{todayQuote.text}”</p>
            <footer className="hr-quote-attr">{quoteAttribution}</footer>
          </blockquote>
        </aside>
      )}
    </div>
  );
}
