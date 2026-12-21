import type { HomeDismissedSession, HomeScope, HomeScopeData, HomeSnapshot } from './homeState.ts';

export type PendingItemMutation = {
  id: string;
  scope: HomeScope;
  desired: boolean;
  seq: number;
};

export type PendingLegMutation = {
  id: string;
  desired: boolean;
  seq: number;
};

export type FetchToken = {
  scope: HomeScope;
  fetchSeq: number;
  mutationSeqAtStart: number;
  serverRevisionAtStart: number;
};

export type HomeSyncState = {
  serverRevision: number;
  serverDismissedIdsByScope: Record<HomeScope, Set<string>>;
  serverDismissedSessionsByScope: Record<HomeScope, HomeDismissedSession[]>;
  serverClearedLegIds: Set<string>;
  checkedByScope: Record<HomeScope, Set<string>>;
  /** Items whose dismissal succeeded during this client session, mapped to mutationSeq. */
  confirmedByScope: Record<HomeScope, Map<string, number>>;
  pendingItems: Map<string, PendingItemMutation>;
  pendingLegs: Map<string, PendingLegMutation>;
  mutationSeq: number;
  fetchSeq: number;
  lastCompletedFetchSeq: Record<HomeScope, number>;
  lastAppliedEpochByScope: Record<HomeScope, number>;
  lastDateByScope: Record<HomeScope, string>;
};

export function createHomeSyncState(initial?: {
  serverRevision?: number;
  dismissedIds?: readonly string[];
  dismissedSessions?: readonly HomeDismissedSession[];
  clearedLegIds?: readonly string[];
  scope?: HomeScope;
}): HomeSyncState {
  const initialIds = initial?.dismissedIds ?? [];
  const initialSessions = initial?.dismissedSessions ?? [];
  const targetScopes: HomeScope[] = initial?.scope ? [initial.scope] : ['work', 'personal'];
  const serverDismissedIdsByScope: Record<HomeScope, Set<string>> = {
    work: new Set(),
    personal: new Set(),
  };
  const serverDismissedSessionsByScope: Record<HomeScope, HomeDismissedSession[]> = {
    work: [],
    personal: [],
  };
  for (const sc of targetScopes) {
    serverDismissedIdsByScope[sc] = new Set(initialIds);
    serverDismissedSessionsByScope[sc] = initialSessions.filter(e => !e.scope || e.scope === sc);
  }
  return {
    serverRevision: Math.max(0, Math.floor(initial?.serverRevision ?? 0)),
    serverDismissedIdsByScope,
    serverDismissedSessionsByScope,
    serverClearedLegIds: new Set(initial?.clearedLegIds ?? []),
    checkedByScope: { work: new Set(), personal: new Set() },
    confirmedByScope: { work: new Map(), personal: new Map() },
    pendingItems: new Map(),
    pendingLegs: new Map(),
    mutationSeq: 0,
    fetchSeq: 0,
    lastCompletedFetchSeq: { work: 0, personal: 0 },
    lastAppliedEpochByScope: { work: 0, personal: 0 },
    lastDateByScope: { work: '', personal: '' },
  };
}

function cloneState(state: HomeSyncState): HomeSyncState {
  return {
    serverRevision: state.serverRevision,
    serverDismissedIdsByScope: {
      work: new Set(state.serverDismissedIdsByScope.work),
      personal: new Set(state.serverDismissedIdsByScope.personal),
    },
    serverDismissedSessionsByScope: {
      work: [...state.serverDismissedSessionsByScope.work],
      personal: [...state.serverDismissedSessionsByScope.personal],
    },
    serverClearedLegIds: new Set(state.serverClearedLegIds),
    checkedByScope: {
      work: new Set(state.checkedByScope.work),
      personal: new Set(state.checkedByScope.personal),
    },
    confirmedByScope: {
      work: new Map(state.confirmedByScope.work),
      personal: new Map(state.confirmedByScope.personal),
    },
    pendingItems: new Map(state.pendingItems),
    pendingLegs: new Map(state.pendingLegs),
    mutationSeq: state.mutationSeq,
    fetchSeq: state.fetchSeq,
    lastCompletedFetchSeq: { ...state.lastCompletedFetchSeq },
    lastAppliedEpochByScope: { ...state.lastAppliedEpochByScope },
    lastDateByScope: { ...state.lastDateByScope },
  };
}

export function collectScopeItemIds(scopeData: HomeScopeData | undefined): Set<string> {
  const ids = new Set<string>();
  if (!scopeData) return ids;
  for (const list of [
    scopeData.followups,
    scopeData.commitments,
    scopeData.slackActions,
    scopeData.overdue,
    scopeData.needsMe,
    scopeData.comingUp ?? [],
    scopeData.routines ?? [],
    scopeData.mailWatch ?? [],
    scopeData.later ?? [],
    scopeData.todo,
  ]) {
    for (const item of list) {
      if (item && typeof item.id === 'string' && item.id) ids.add(item.id);
    }
  }
  return ids;
}

export function isValidSnapshotPayload(parsed: HomeSnapshot | undefined, scope: HomeScope): parsed is HomeSnapshot {
  if (!parsed) return false;
  if (parsed.scopes && parsed.scopes[scope]) return true;
  if (parsed.workAway !== null) return true;
  if (parsed.generatedAtEpoch > 0 && Object.keys(parsed.scopes ?? {}).length > 0) return true;
  return false;
}

export function isItemChecked(state: HomeSyncState, scope: HomeScope, id: string): boolean {
  const pending = state.pendingItems.get(id);
  if (pending && pending.scope === scope) return pending.desired;
  return state.checkedByScope[scope].has(id);
}

export function isLegCleared(state: HomeSyncState, id: string, localFallback?: ReadonlySet<string>): boolean {
  const pending = state.pendingLegs.get(id);
  if (pending) return pending.desired;
  if (state.serverClearedLegIds.has(id)) return true;
  return localFallback ? localFallback.has(id) : false;
}

export function getEffectiveClearedLegIds(
  state: HomeSyncState,
  localFallback?: ReadonlySet<string>,
): Set<string> {
  const out = new Set<string>(localFallback ?? []);
  for (const id of state.serverClearedLegIds) out.add(id);
  for (const [id, pending] of state.pendingLegs) {
    if (pending.desired) out.add(id);
    else out.delete(id);
  }
  return out;
}

/**
 * Dismissed IDs & session watermarks for suppressing client-synthesized live sessions
 * (scoped cleanly so Work responses never erase Personal suppression, and never hiding
 * rows the user JUST checked on the current screen so immediate Undo still works).
 */
export function getLiveSessionSuppression(
  state: HomeSyncState,
  scope: HomeScope,
): { dismissedIds: Set<string>; dismissedSessions: HomeDismissedSession[] } {
  const visibleChecked = state.checkedByScope[scope];
  const dismissedIds = new Set<string>();
  for (const id of state.serverDismissedIdsByScope[scope]) {
    const pending = state.pendingItems.get(id);
    if (pending && !pending.desired) continue;
    if (visibleChecked.has(id)) continue;
    dismissedIds.add(id);
  }
  const activeUndoSessions = new Set<string>();
  for (const id of visibleChecked) {
    if (id.startsWith('aside:') || id.startsWith('followup:')) {
      activeUndoSessions.add(id.slice(id.indexOf(':') + 1));
    }
  }
  for (const [id, pending] of state.pendingItems) {
    if (pending.scope === scope && !pending.desired && (id.startsWith('aside:') || id.startsWith('followup:'))) {
      activeUndoSessions.add(id.slice(id.indexOf(':') + 1));
    }
  }
  const dismissedSessions = state.serverDismissedSessionsByScope[scope].filter(entry => {
    if (entry.scope && entry.scope !== scope) return false;
    if (activeUndoSessions.has(entry.sessionId)) return false;
    return true;
  });
  return { dismissedIds, dismissedSessions };
}

export function beginFetch(state: HomeSyncState, scope: HomeScope): { nextState: HomeSyncState; token: FetchToken } {
  const next = cloneState(state);
  next.fetchSeq += 1;
  const token: FetchToken = {
    scope,
    fetchSeq: next.fetchSeq,
    mutationSeqAtStart: next.mutationSeq,
    serverRevisionAtStart: next.serverRevision,
  };
  return { nextState: next, token };
}

export function beginItemToggle(
  state: HomeSyncState,
  scope: HomeScope,
  id: string,
): { nextState: HomeSyncState; desired: boolean; seq: number } {
  const next = cloneState(state);
  const current = isItemChecked(next, scope, id);
  const desired = !current;
  next.mutationSeq += 1;
  const seq = next.mutationSeq;
  next.pendingItems.set(id, { id, scope, desired, seq });
  if (desired) {
    next.checkedByScope[scope].add(id);
  } else {
    next.checkedByScope[scope].delete(id);
  }
  return { nextState: next, desired, seq };
}

export function ackItemMutation(
  state: HomeSyncState,
  id: string,
  seq: number,
  scope: HomeScope,
  desired: boolean,
  parsedResponse?: HomeSnapshot,
): HomeSyncState {
  const next = cloneState(state);
  const incomingRev = typeof parsedResponse?.dismissRevision === 'number'
    ? parsedResponse.dismissRevision
    : undefined;
  const responseIsFresh = incomingRev === undefined || incomingRev >= next.serverRevision;
  const hasAuthoritativeIds = Boolean(parsedResponse && Array.isArray(parsedResponse.dismissedIds));
  if (parsedResponse) {
    applyServerMetadata(next, parsedResponse, scope);
  }
  if (responseIsFresh) {
    if (hasAuthoritativeIds) {
      // Trust server's authoritative dismissedIds (e.g. if an inter-tab Undo won the race)
      if (next.serverDismissedIdsByScope[scope].has(id)) {
        next.confirmedByScope[scope].set(id, seq);
      } else {
        next.confirmedByScope[scope].delete(id);
      }
    } else if (desired) {
      next.serverDismissedIdsByScope[scope].add(id);
      next.confirmedByScope[scope].set(id, seq);
    } else {
      next.serverDismissedIdsByScope[scope].delete(id);
      next.confirmedByScope[scope].delete(id);
    }
  }
  const currentPending = next.pendingItems.get(id);
  if (currentPending && currentPending.seq === seq) {
    next.pendingItems.delete(id);
    // Reconcile visible checked state against server-confirmed truth (never re-checking an item
    // that a newer revision or inter-tab Undo already confirmed undismissed).
    const effectiveChecked = (hasAuthoritativeIds || !responseIsFresh)
      ? next.serverDismissedIdsByScope[scope].has(id)
      : desired;
    if (effectiveChecked) {
      next.checkedByScope[scope].add(id);
    } else {
      next.checkedByScope[scope].delete(id);
    }
  }
  return next;
}

export function failItemMutation(
  state: HomeSyncState,
  id: string,
  seq: number,
  scope: HomeScope,
): { nextState: HomeSyncState; rolledBack: boolean } {
  const currentPending = state.pendingItems.get(id);
  if (!currentPending || currentPending.seq !== seq) {
    return { nextState: state, rolledBack: false };
  }
  const next = cloneState(state);
  next.pendingItems.delete(id);
  // Server-confirmed state is never mutated by beginItemToggle, so serverDismissedIdsByScope
  // is always the exact latest committed truth (including any concurrent higher-rev updates).
  const committed = next.serverDismissedIdsByScope[scope].has(id);
  if (committed) {
    next.checkedByScope[scope].add(id);
  } else {
    next.checkedByScope[scope].delete(id);
  }
  return { nextState: next, rolledBack: true };
}

export function beginLegToggle(
  state: HomeSyncState,
  id: string,
  localFallback?: ReadonlySet<string>,
): { nextState: HomeSyncState; desired: boolean; seq: number } {
  const next = cloneState(state);
  const current = isLegCleared(next, id, localFallback);
  const desired = !current;
  next.mutationSeq += 1;
  const seq = next.mutationSeq;
  next.pendingLegs.set(id, { id, desired, seq });
  return { nextState: next, desired, seq };
}

export function ackLegMutation(
  state: HomeSyncState,
  id: string,
  seq: number,
  desired: boolean,
  parsedResponse?: HomeSnapshot,
): HomeSyncState {
  const next = cloneState(state);
  const incomingRev = typeof parsedResponse?.dismissRevision === 'number'
    ? parsedResponse.dismissRevision
    : undefined;
  const responseIsFresh = incomingRev === undefined || incomingRev >= next.serverRevision;
  const hasAuthoritativeLegs = Boolean(parsedResponse && Array.isArray(parsedResponse.clearedLegIds));
  if (parsedResponse) {
    applyServerMetadata(next, parsedResponse, 'personal');
  }
  if (responseIsFresh && !hasAuthoritativeLegs) {
    if (desired) next.serverClearedLegIds.add(id);
    else next.serverClearedLegIds.delete(id);
  }
  const currentPending = next.pendingLegs.get(id);
  if (currentPending && currentPending.seq === seq) {
    next.pendingLegs.delete(id);
  }
  return next;
}

export function failLegMutation(
  state: HomeSyncState,
  id: string,
  seq: number,
): { nextState: HomeSyncState; rolledBack: boolean } {
  const currentPending = state.pendingLegs.get(id);
  if (!currentPending || currentPending.seq !== seq) {
    return { nextState: state, rolledBack: false };
  }
  const next = cloneState(state);
  // Deleting the pending entry immediately reverts getEffectiveClearedLegIds to the latest
  // server-confirmed serverClearedLegIds without clobbering concurrent higher-revision updates!
  next.pendingLegs.delete(id);
  return { nextState: next, rolledBack: true };
}

function resolveTargetScopes(parsed: HomeSnapshot, hintScope?: HomeScope): HomeScope[] {
  const hasWork = Boolean(parsed.scopes?.work);
  const hasPersonal = Boolean(parsed.scopes?.personal);
  if (hasWork && hasPersonal) return ['work', 'personal'];
  if (hasWork) return ['work'];
  if (hasPersonal) return ['personal'];
  return hintScope ? [hintScope] : ['work', 'personal'];
}

function applyServerMetadata(state: HomeSyncState, parsed: HomeSnapshot, hintScope?: HomeScope): void {
  const incomingRev = typeof parsed.dismissRevision === 'number' ? parsed.dismissRevision : undefined;
  if (incomingRev !== undefined && incomingRev < state.serverRevision) {
    return;
  }
  if (incomingRev !== undefined) {
    state.serverRevision = Math.max(state.serverRevision, incomingRev);
  }
  const targetScopes = resolveTargetScopes(parsed, hintScope);
  if (Array.isArray(parsed.dismissedIds)) {
    for (const sc of targetScopes) {
      state.serverDismissedIdsByScope[sc] = new Set(parsed.dismissedIds);
    }
  }
  if (Array.isArray(parsed.dismissedSessions)) {
    for (const sc of targetScopes) {
      state.serverDismissedSessionsByScope[sc] = parsed.dismissedSessions.filter(
        entry => !entry.scope || entry.scope === sc,
      );
    }
  }
  // Only update clearedLegIds from Personal (or full unscoped) responses — never let a
  // Work or Work-Away response overwrite Personal travel leg clearances!
  if (Array.isArray(parsed.clearedLegIds) && targetScopes.includes('personal')) {
    state.serverClearedLegIds = new Set(parsed.clearedLegIds);
  }
}

export function applyFetchResponse(
  state: HomeSyncState,
  token: FetchToken,
  parsed: HomeSnapshot | undefined,
  kind: 'get' | 'refresh',
): { nextState: HomeSyncState; accepted: boolean } {
  const scope = token.scope;
  if (!isValidSnapshotPayload(parsed, scope)) {
    return { nextState: state, accepted: false };
  }
  const prevServerRevision = state.serverRevision;
  const incomingRev = typeof parsed.dismissRevision === 'number' ? parsed.dismissRevision : undefined;
  if (incomingRev !== undefined && incomingRev < prevServerRevision) {
    return { nextState: state, accepted: false };
  }
  const incomingEpoch = typeof parsed.generatedAtEpoch === 'number' ? parsed.generatedAtEpoch : 0;
  const prevEpoch = state.lastAppliedEpochByScope[scope] ?? 0;
  const revAdvanced = incomingRev !== undefined && incomingRev > prevServerRevision;
  const epochAdvanced = incomingEpoch > prevEpoch && prevEpoch > 0;

  if (token.fetchSeq < state.lastCompletedFetchSeq[scope] && !revAdvanced && !epochAdvanced) {
    return { nextState: state, accepted: false };
  }
  if (!revAdvanced && incomingEpoch > 0 && prevEpoch > 0 && incomingEpoch < prevEpoch) {
    return { nextState: state, accepted: false };
  }

  const next = cloneState(state);
  const prevDate = next.lastDateByScope[scope];
  const dateChanged = Boolean(prevDate && parsed.date && parsed.date !== prevDate);
  next.lastCompletedFetchSeq[scope] = Math.max(next.lastCompletedFetchSeq[scope], token.fetchSeq);
  if (incomingEpoch > 0) {
    next.lastAppliedEpochByScope[scope] = Math.max(prevEpoch, incomingEpoch);
  }
  if (parsed.date) {
    next.lastDateByScope[scope] = parsed.date;
  }
  applyServerMetadata(next, parsed, scope);

  const presentIds = collectScopeItemIds(parsed.scopes[scope]);
  const prevChecked = next.checkedByScope[scope];
  const nextChecked = new Set<string>();
  const serverIdsForScope = next.serverDismissedIdsByScope[scope];
  const hasAuthoritativeIds = Array.isArray(parsed.dismissedIds);

  for (const id of prevChecked) {
    const pending = next.pendingItems.get(id);
    if (pending && pending.scope === scope) {
      if (pending.desired) nextChecked.add(id);
      continue;
    }
    if (!presentIds.has(id)) {
      // Server omitted the dismissed item — clean up transient checked state.
      next.confirmedByScope[scope].delete(id);
      continue;
    }
    // Midnight rollover (e.g. recurring daily Pill): start fresh unless still dismissed today.
    if (dateChanged && hasAuthoritativeIds && !serverIdsForScope.has(id)) {
      next.confirmedByScope[scope].delete(id);
      continue;
    }
    // Cross-tab undo: another device advanced serverRevision and removed this dismissal.
    if (revAdvanced && hasAuthoritativeIds && !serverIdsForScope.has(id)) {
      next.confirmedByScope[scope].delete(id);
      continue;
    }
    const confirmedSeq = next.confirmedByScope[scope].get(id);
    if (kind === 'get') {
      nextChecked.add(id);
    } else if (confirmedSeq !== undefined && confirmedSeq > token.mutationSeqAtStart) {
      nextChecked.add(id);
    } else if (serverIdsForScope.has(id)) {
      nextChecked.add(id);
    }
  }

  // Ensure any pending desired=true item for this scope stays checked
  for (const [id, pending] of next.pendingItems) {
    if (pending.scope === scope && pending.desired) {
      nextChecked.add(id);
    }
  }

  // Protect items confirmed dismissed AFTER this fetch started (even after unmount/remount)
  for (const [id, seq] of next.confirmedByScope[scope]) {
    if (seq > token.mutationSeqAtStart && presentIds.has(id)) {
      nextChecked.add(id);
    }
  }

  next.checkedByScope[scope] = nextChecked;
  return { nextState: next, accepted: true };
}

/**
 * Filter a raw scope snapshot against server-confirmed dismissals that aren't currently
 * displayed in the transient checked-for-Undo set, so stale responses never resurrect
 * dismissed items unchecked.
 */
export function filterStaleResurrections(
  state: HomeSyncState,
  scope: HomeScope,
  scopeData: HomeScopeData | undefined,
): HomeScopeData | undefined {
  if (!scopeData) return scopeData;
  const suppressed = new Set<string>();
  for (const id of state.serverDismissedIdsByScope[scope]) {
    const pending = state.pendingItems.get(id);
    if (pending && !pending.desired) continue;
    if (state.checkedByScope[scope].has(id)) continue;
    suppressed.add(id);
  }
  if (suppressed.size === 0) return scopeData;
  const keep = <T extends { id: string }>(arr: T[] | undefined): T[] =>
    (arr ?? []).filter(item => !suppressed.has(item.id));
  return {
    ...scopeData,
    followups: keep(scopeData.followups),
    commitments: keep(scopeData.commitments),
    slackActions: keep(scopeData.slackActions),
    overdue: keep(scopeData.overdue),
    needsMe: keep(scopeData.needsMe),
    comingUp: keep(scopeData.comingUp),
    routines: keep(scopeData.routines),
    mailWatch: keep(scopeData.mailWatch),
    later: keep(scopeData.later),
    todo: keep(scopeData.todo),
  };
}

type SyncListener = (next: HomeSyncState) => void;

/**
 * Module-level coordinator that survives V5Home unmount/remount (e.g. tapping into a chat
 * right after checking an item and returning before the POST completes).
 */
class HomeSyncCoordinator {
  state: HomeSyncState = createHomeSyncState();
  private itemChains = new Map<string, Promise<void>>();
  private legChains = new Map<string, Promise<void>>();
  private listeners = new Set<SyncListener>();

  subscribe(listener: SyncListener): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  commit(next: HomeSyncState): void {
    this.state = next;
    for (const listener of this.listeners) {
      listener(next);
    }
  }

  reset(initial?: Parameters<typeof createHomeSyncState>[0]): void {
    this.state = createHomeSyncState(initial);
    this.itemChains.clear();
    this.legChains.clear();
    for (const listener of this.listeners) {
      listener(this.state);
    }
  }

  enqueueItem(id: string, task: () => Promise<void>): Promise<void> {
    const prev = this.itemChains.get(id) ?? Promise.resolve();
    const next = prev.catch(() => {}).then(task);
    this.itemChains.set(id, next);
    void next.finally(() => {
      if (this.itemChains.get(id) === next) this.itemChains.delete(id);
    });
    return next;
  }

  enqueueLeg(id: string, task: () => Promise<void>): Promise<void> {
    const prev = this.legChains.get(id) ?? Promise.resolve();
    const next = prev.catch(() => {}).then(task);
    this.legChains.set(id, next);
    void next.finally(() => {
      if (this.legChains.get(id) === next) this.legChains.delete(id);
    });
    return next;
  }

  /**
   * Pure read of initial state for `useState(() => ...)` (Strict Mode safe — no side effects).
   */
  readInitial(initialSnapshot?: HomeSnapshot | null): HomeSyncState {
    if (initialSnapshot && this.state.pendingItems.size === 0 && this.state.pendingLegs.size === 0) {
      return createHomeSyncState({
        serverRevision: initialSnapshot.dismissRevision ?? 0,
        dismissedIds: initialSnapshot.dismissedIds ?? [],
        dismissedSessions: initialSnapshot.dismissedSessions ?? [],
        clearedLegIds: initialSnapshot.clearedLegIds ?? [],
      });
    }
    return this.state;
  }

  /**
   * Reconcile coordinator state inside `useEffect` on mount: keep in-flight pending mutations
   * & server revision while clearing non-pending checked markers from a previous mount.
   */
  reconcileOnMount(initialSnapshot?: HomeSnapshot | null): HomeSyncState {
    if (initialSnapshot && this.state.pendingItems.size === 0 && this.state.pendingLegs.size === 0) {
      const fresh = createHomeSyncState({
        serverRevision: initialSnapshot.dismissRevision ?? 0,
        dismissedIds: initialSnapshot.dismissedIds ?? [],
        dismissedSessions: initialSnapshot.dismissedSessions ?? [],
        clearedLegIds: initialSnapshot.clearedLegIds ?? [],
      });
      this.commit(fresh);
      return fresh;
    }
    const next = cloneState(this.state);
    for (const sc of ['work', 'personal'] as const) {
      const kept = new Set<string>();
      for (const [id, pending] of next.pendingItems) {
        if (pending.scope === sc && pending.desired) kept.add(id);
      }
      next.checkedByScope[sc] = kept;
    }
    if (initialSnapshot) {
      applyServerMetadata(next, initialSnapshot);
    }
    this.commit(next);
    return next;
  }
}

export const homeSyncCoordinator = new HomeSyncCoordinator();

export function resetHomeSyncStore(): void {
  homeSyncCoordinator.reset();
}
