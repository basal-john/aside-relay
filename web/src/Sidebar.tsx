import { parseProjects } from './responses';
import { hiddenChatsLabel, isVisibleInDrawer, type DrawerFilter, type ScopeName } from './sessionScope';
import { isWorkAwayToday } from './workAway';
import { APP_NAME } from './brand';
import { useCallback, useContext, useEffect, useLayoutEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import * as stylex from '@stylexjs/stylex';
import { motion, useReducedMotion } from 'motion/react';
import { Virtuoso } from 'react-virtuoso';
import { Archive, ArrowDownUp, Ban, ChevronDown, ChevronLeft, ChevronRight, Ellipsis, Eye, EyeOff, Folder, Grid2X2, House, List, Pin, PinOff, Plus, Search, Settings2, SquarePen, Trash2, X } from 'lucide-react';
import type { ChatSession, SessionSettings, UseChat } from './types';
import type { SessionMenuTarget } from './SessionMenu';
import { tokens } from './tokens.stylex';
import { DEFAULT_RECENT_CHAT_LIMIT, ICON_STROKE, SESSION_CHANGE_EVENT, BrowserIcon, IconButton, styles as ui } from './ui';
import { Button } from './Button';
import { useAutoRefresh } from './useAutoRefresh';
import { swipeVisibility } from './swipeState';
import { TabContext, type Tab, useIsPhone } from './TabBar';
import { isHapticTrigger } from './haptics';
import { dateGroup, formatSessionTime, resolveNativeSessionActivity } from './sessionDates';

const NATIVE_PAGE_SIZE = 50;
const NATIVE_REFRESH_INTERVAL_MS = 5_000;
type Project = { id: string; name: string };
type StatusFilter = '' | 'running' | 'suspended' | 'idle' | 'interrupted' | 'errored';
type SidebarSession = ChatSession & { archived?: boolean; projectId?: string; statusLabel?: string; suspensionKind?: string };
type SidebarRow = { kind: 'heading'; group: string; key: string } | { kind: 'session'; session: SidebarSession } | { kind: 'folio' } | { kind: 'projects' } | { kind: 'hidden' } | { kind: 'more' };
const SCOPES = ['All', 'Needs you', 'Running'] as const;
type Scope = typeof SCOPES[number];
const SWIPE_ACTION_WIDTH = 74;
const PROJECTS_OPEN_KEY = 'asideDrawerProjectsOpen';
const NARROW_DRAWER = '@media (max-width: 389px)';
const drawerButtonSize = { width: 45, height: 45 };

function readProjectsOpen() {
  try { return localStorage.getItem(PROJECTS_OPEN_KEY) !== 'closed'; }
  catch { return true; }
}

/** Home, Tabs and Settings as compact icons in the phone drawer header, so the drawer needs no bottom dock. */
function DrawerNav() {
  const tabs = useContext(TabContext);
  if (!tabs) return null;
  const go = (tab: Tab) => (event: MouseEvent) => {
    if (isHapticTrigger(event.target)) window.setTimeout(() => tabs.select(tab), 0);
    else tabs.select(tab);
  };
  return <nav aria-label="App" {...stylex.props(styles.drawerNav)}>
    <IconButton label="Home" style={drawerButtonSize} onClick={go('home')}><House size={20} strokeWidth={ICON_STROKE} /></IconButton>
    <span {...stylex.props(styles.badgeWrap)}><IconButton label={'Tabs ' + tabs.tabCount} style={drawerButtonSize} onClick={go('browser')}><BrowserIcon size={21} /></IconButton>{tabs.tabCount > 0 && <span aria-hidden="true" {...stylex.props(styles.badge)}>{tabs.tabCount}</span>}</span>
    <IconButton label="Settings" style={drawerButtonSize} onClick={go('settings')}><Settings2 size={20} strokeWidth={ICON_STROKE} /></IconButton>
  </nav>;
}

export function Sidebar({ chat, isDrawer, homeScope, onClose, onNew, onNewIncognito, onNewProjectChat, onOpen, onSettings, onBrowser, onMenu, onDelete }: {
  chat: UseChat; isDrawer?: boolean; /** The Home Work/Personal switch; the drawer shows that scope's chats. */ homeScope?: ScopeName; onClose?: () => void; onNew: () => void; onNewIncognito?: () => void; onNewProjectChat?: (project: { id: string; name: string }) => void; onOpen: (id: string) => void; onSettings: () => void; onBrowser: () => void; onMenu: (target: SessionMenuTarget) => void; onDelete?: (session: { id: string; title: string }) => void;
}) {
  const shouldReduceMotion = useReducedMotion();
  const isPhone = useIsPhone();
  const isPage = !!isDrawer && isPhone;
  const [swipedId, setSwipedId] = useState<string>();
  const [isShowingAll, setShowingAll] = useState(false);
  const [recentLimit, setRecentLimit] = useState(DEFAULT_RECENT_CHAT_LIMIT);
  useEffect(() => {
    if (!chat.isReady || chat.authError) return;
    const controller = new AbortController();
    let generation = 0;
    async function refreshPreference() {
      const currentGeneration = ++generation;
      try {
        const response = await chat.request('/api/native/workspace/preferences', { signal: controller.signal });
        const value: unknown = await response.json();
        const preference = typeof value === 'object' && value !== null ? Reflect.get(value, 'sidebarRecentChatLimit') : undefined;
        const limit = typeof preference === 'string' ? Number(preference) : preference;
        if (currentGeneration === generation && typeof limit === 'number' && Number.isSafeInteger(limit) && limit >= 1 && limit <= 50) setRecentLimit(limit);
      } catch { /* Preserve the last known preference while disconnected. */ }
    }
    void refreshPreference();
    window.addEventListener('aside:preferences-changed', refreshPreference);
    return () => { controller.abort(); window.removeEventListener('aside:preferences-changed', refreshPreference); };
  }, [chat.request, chat.isReady, chat.authError]);
  const [view, setView] = useState<'active' | 'archived'>('active');
  const [layout, setLayout] = useState<'list' | 'card'>('list');
  const [sort, setSort] = useState<'newest' | 'oldest'>('newest');
  const [projectId, setProjectId] = useState('');
  const [isProjectsOpen, setProjectsOpen] = useState(readProjectsOpen);
  const [scope, setScope] = useState<Scope>('All');
  /** The Home-scope filter the user chose to see past, so switching scope hides those chats again. */
  const [revealedFilter, setRevealedFilter] = useState<string>();
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('');
  const [nativeSessions, setNativeSessions] = useState<SidebarSession[]>([]);
  const [nextCursor, setNextCursor] = useState<number | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [isLoadingNative, setLoadingNative] = useState(false);
  const [isLoadingMoreNative, setLoadingMoreNative] = useState(false);
  const [nativeError, setNativeError] = useState(false);
  const [refreshRevision, setRefreshRevision] = useState(0);
  const chatSessionsRef = useRef(chat.sessions);
  const nativeSessionsRef = useRef(nativeSessions);
  const pendingSettingsRef = useRef(new Map<string, SessionSettings>());
  const nativeQueryRef = useRef('');
  const activeQueryRef = useRef('');
  const loadMoreControllerRef = useRef<AbortController | undefined>(undefined);
  chatSessionsRef.current = chat.sessions;
  nativeSessionsRef.current = nativeSessions;
  const activeQuery = nativeQueryKey({ view, sort, projectId, status: statusFilter, query: chat.searchQuery });
  activeQueryRef.current = activeQuery;
  const isExpanded = isShowingAll || !!projectId || !!chat.searchQuery.trim();
  const selectedProject = projects.find(project => project.id === projectId);
  const isProjectView = !!projectId && !isShowingAll && !chat.searchQuery.trim();
  const showsScopes = isPage && !isShowingAll && !isProjectView;
  const pinnedSessions = chat.sessions.filter(session => !session.archived && session.isPinned);
  const recentSessions = chat.sessions.filter(session => !session.archived && !session.isPinned);
  const chatSessionsRevision = chat.sessions.map(session => `${session.id}:${session.status}:${Number(session.unread)}:${session.mtime}`).join('|');
  const loadNative = useCallback(async (signal: AbortSignal) => {
    if (!isExpanded) return;
    setLoadingNative(true); setNativeError(false);
    try {
      const queryKey = activeQuery;
      const targetCount = nativeQueryRef.current === queryKey ? Math.max(NATIVE_PAGE_SIZE, nativeSessionsRef.current.length) : NATIVE_PAGE_SIZE;
      nativeQueryRef.current = queryKey;
      let cursor = 0; let next: number | null = 0; const items: SidebarSession[] = [];
      while (next != null && items.length < targetCount) {
        const limit = Math.min(200, targetCount - items.length);
        const response = await chat.request(nativeSessionsUrl({ view, sort, projectId, status: statusFilter, query: chat.searchQuery, cursor, limit }), { cache: 'no-store', signal });
        const result = readNativePage(await response.json(), view === 'archived');
        items.push(...result.items); next = result.nextCursor; cursor = result.nextCursor ?? cursor;
      }
      if (!signal.aborted) { setNativeSessions(items.map(item => ({ ...item, ...pendingSettingsRef.current.get(item.id) }))); setNextCursor(next); }
    } catch {
      if (signal.aborted) return;
      const canUseFallback = view === 'active' && !projectId && !statusFilter && !chat.searchQuery.trim();
      setNativeError(!canUseFallback);
      setNativeSessions(canUseFallback ? chatSessionsRef.current : []);
      setNextCursor(null);
    } finally { if (!signal.aborted) setLoadingNative(false); }
  }, [activeQuery, chat.request, chat.searchQuery, chatSessionsRevision, isExpanded, projectId, refreshRevision, sort, statusFilter, view]);
  useAutoRefresh(loadNative, NATIVE_REFRESH_INTERVAL_MS, isExpanded);
  useEffect(() => {
    loadMoreControllerRef.current?.abort();
    loadMoreControllerRef.current = undefined;
    setLoadingMoreNative(false);
  }, [activeQuery]);
  useEffect(() => () => loadMoreControllerRef.current?.abort(), []);
  useEffect(() => {
    const refresh = (event: Event) => {
      if (event instanceof CustomEvent) {
        const detail: unknown = event.detail;
        if (typeof detail === 'object' && detail !== null && 'id' in detail && typeof detail.id === 'string' && 'settings' in detail && typeof detail.settings === 'object' && detail.settings !== null) {
          const value = detail.settings;
          const settings: SessionSettings = {
            ...('title' in value && typeof value.title === 'string' ? { title: value.title } : {}),
            ...('isPinned' in value && typeof value.isPinned === 'boolean' ? { isPinned: value.isPinned } : {}),
            ...('unread' in value && typeof value.unread === 'boolean' ? { unread: value.unread } : {}),
            ...('archived' in value && typeof value.archived === 'boolean' ? { archived: value.archived } : {}),
          };
          if ('isPending' in detail && detail.isPending === true) pendingSettingsRef.current.set(detail.id, { ...pendingSettingsRef.current.get(detail.id), ...settings });
          else pendingSettingsRef.current.delete(detail.id);
          setNativeSessions(current => current.map(session => session.id === detail.id ? { ...session, ...settings } : session));
        }
      }
      setRefreshRevision(current => current + 1);
    };
    window.addEventListener(SESSION_CHANGE_EVENT, refresh);
    return () => window.removeEventListener(SESSION_CHANGE_EVENT, refresh);
  }, []);
  useEffect(() => {
    if (!chat.isReady || chat.authError) return;
    const controller = new AbortController();
    void chat.request('/api/native/projects', { cache: 'no-store', signal: controller.signal }).then(response => response.json()).then(value => { if (!controller.signal.aborted) setProjects(parseProjects(value).filter(project => !project.archivedAt)); }).catch(() => undefined);
    return () => controller.abort();
  }, [chat.request, chat.isReady, chat.authError, isShowingAll, refreshRevision]);
  /** Keeps the scope controls and the row indicators in sync with live runs. */
  function sessionActivity(session: SidebarSession) {
    if (session.status === 'running' || session.id === chat.sessionId && chat.isRunning) return 'Running';
    if (session.suspensionKind || session.status === 'suspended' || session.status === 'waiting') return 'Needs you';
  }
  const isSearching = !!chat.searchQuery.trim();
  const drawerFilter: DrawerFilter = { scope: isDrawer ? homeScope : undefined, workAway: isWorkAwayToday() };
  const filterKey = `${drawerFilter.scope ?? ''}:${drawerFilter.workAway ? 'away' : ''}`;
  const isRevealingHidden = revealedFilter === filterKey;
  // Work/Personal follows Home; search, an opened project and the hidden-chats row show everything.
  const bypassesHomeScope = isSearching || isProjectView;
  const inHomeScope = (session: SidebarSession) => bypassesHomeScope || isRevealingHidden || isVisibleInDrawer(session, drawerFilter);
  const matchesActivity = (session: SidebarSession) => !showsScopes || scope === 'All' || sessionActivity(session) === scope;
  const matchesScope = (session: SidebarSession) => inHomeScope(session) && matchesActivity(session);
  const scopedPins = pinnedSessions.filter(matchesScope);
  const folioSessions = isPage && !isExpanded ? scopedPins : [];
  const listedSessions = (matches: (session: SidebarSession) => boolean) => isExpanded
    ? nativeSessions.filter(session => !!session.archived === (view === 'archived') && matches(session))
    : [...pinnedSessions.filter(matches), ...recentSessions.filter(matches).slice(0, recentLimit)];
  const visibleSessions = isExpanded ? listedSessions(matchesScope) : [...(isPage ? [] : scopedPins), ...recentSessions.filter(matchesScope).slice(0, recentLimit)];
  // Never hide silently: the chats the scope filter keeps out of this list get a row that reveals them.
  const hiddenLabel = bypassesHomeScope ? undefined : hiddenChatsLabel(listedSessions(matchesActivity), drawerFilter);
  const press = useRef<{ x: number; y: number; timer: ReturnType<typeof setTimeout> } | undefined>(undefined);
  const hasLongPressed = useRef(false);
  useEffect(() => cancelPress, []);
  function cancelPress() { if (press.current) clearTimeout(press.current.timer); press.current = undefined; }
  async function loadMoreNative() {
    if (nextCursor == null || isLoadingMoreNative) return;
    const queryKey = activeQuery;
    const controller = new AbortController();
    loadMoreControllerRef.current?.abort();
    loadMoreControllerRef.current = controller;
    setLoadingMoreNative(true);
    try {
      const response = await chat.request(nativeSessionsUrl({ view, sort, projectId, status: statusFilter, query: chat.searchQuery, cursor: nextCursor, limit: NATIVE_PAGE_SIZE }), { cache: 'no-store', signal: controller.signal });
      const result = readNativePage(await response.json(), view === 'archived');
      if (controller.signal.aborted || activeQueryRef.current !== queryKey) return;
      setNativeSessions(current => [...current, ...result.items.filter(item => !current.some(existing => existing.id === item.id)).map(item => ({ ...item, ...pendingSettingsRef.current.get(item.id) }))]);
      setNextCursor(result.nextCursor);
    } catch { if (!controller.signal.aborted && activeQueryRef.current === queryKey) setNativeError(true); }
    finally {
      if (loadMoreControllerRef.current === controller) {
        loadMoreControllerRef.current = undefined;
        setLoadingMoreNative(false);
      }
    }
  }
  function targetFor(element: EventTarget) {
    if (!(element instanceof Element)) return;
    const anchor = element.closest<HTMLElement>('button[data-session-id]');
    const session = visibleSessions.find(session => session.id === anchor?.dataset.sessionId)
      ?? folioSessions.find(session => session.id === anchor?.dataset.sessionId);
    return anchor && session ? { id: session.id, title: session.title, anchor, archived: session.archived, projectId: session.projectId, unread: session.unread, status: session.status } : undefined;
  }
  let lastGroup = '';
  const groupCounts = new Map<string, number>();
  const sessionRows: SidebarRow[] = visibleSessions.flatMap(session => {
    const group = view === 'active' && session.isPinned ? 'Pinned' : dateGroup(session.mtime);
    const hasHeading = group !== lastGroup;
    lastGroup = group;
    if (!hasHeading) return [{ kind: 'session' as const, session }];
    const occurrence = groupCounts.get(group) ?? 0;
    groupCounts.set(group, occurrence + 1);
    return [{ kind: 'heading' as const, group, key: occurrence ? `${group}:${occurrence}` : group }, { kind: 'session' as const, session }];
  });
  const showsProjectList = isPage && !isShowingAll && !isProjectView && !chat.searchQuery.trim() && projects.length > 0;
  const rows: SidebarRow[] = [];
  if (folioSessions.length) rows.push({ kind: 'folio' });
  if (showsProjectList && (rows.length || sessionRows.length)) rows.push({ kind: 'projects' });
  if (hiddenLabel) rows.push({ kind: 'hidden' });
  rows.push(...sessionRows);
  function openProject(id: string) { setView('active'); setStatusFilter(''); setProjectId(id); }
  function toggleProjects() {
    const next = !isProjectsOpen;
    setProjectsOpen(next);
    try { localStorage.setItem(PROJECTS_OPEN_KEY, next ? 'open' : 'closed'); } catch { /* The section still toggles for this visit. */ }
  }
  const projectList = <nav aria-label="Projects" {...stylex.props(styles.projectSection)}>
    <button type="button" aria-expanded={isProjectsOpen} aria-controls="drawer-project-list" {...stylex.props(styles.projectToggle)} onClick={toggleProjects}>
      <span>Projects</span><span {...stylex.props(styles.projectCount)}>{projects.length}</span>
      <ChevronDown size={16} strokeWidth={ICON_STROKE} aria-hidden="true" {...stylex.props(styles.projectChevron, !isProjectsOpen && styles.projectChevronClosed)} />
    </button>
    <div id="drawer-project-list" hidden={!isProjectsOpen}>{projects.map(project => <button key={project.id} type="button" {...stylex.props(styles.projectRow)} onClick={() => openProject(project.id)}><Folder size={17} strokeWidth={ICON_STROKE} aria-hidden="true" /><span {...stylex.props(styles.projectName)}>{project.name}</span></button>)}</div>
  </nav>;
  const hiddenChatsRow = hiddenLabel && <button type="button" aria-pressed={isRevealingHidden} {...stylex.props(styles.hiddenRow, isPage && styles.pageHiddenRow)} onClick={() => { setSwipedId(undefined); setRevealedFilter(isRevealingHidden ? undefined : filterKey); }}>
    {isRevealingHidden ? <EyeOff size={16} strokeWidth={ICON_STROKE} aria-hidden="true" /> : <Eye size={16} strokeWidth={ICON_STROKE} aria-hidden="true" />}
    <span {...stylex.props(styles.hiddenText)}>{isRevealingHidden ? hiddenLabel.replace(/ hidden$/, ' shown') : hiddenLabel}</span>
    <span {...stylex.props(styles.hiddenAction)}>{isRevealingHidden ? 'Hide' : 'Show'}</span>
  </button>;
  const searchField = <div {...stylex.props(styles.search, isPage && styles.pageSearch)}><Search size={17} strokeWidth={ICON_STROKE} /><input aria-label="Search conversations" placeholder="Search" value={chat.searchQuery} onChange={event => chat.setSearchQuery(event.target.value)} {...stylex.props(styles.searchInput)} />{chat.searchQuery && <button {...stylex.props(styles.clear)} aria-label="Clear search" onClick={() => chat.setSearchQuery('')}><X size={16} /></button>}</div>;
  async function setPinned(session: SidebarSession) {
    setSwipedId(undefined);
    if (await chat.updateSession(session.id, { isPinned: !session.isPinned }, { isPinned: !!session.isPinned })) window.dispatchEvent(new Event(SESSION_CHANGE_EVENT));
  }
  async function archive(session: SidebarSession) {
    setSwipedId(undefined);
    if (await chat.updateSession(session.id, { archived: true }, { archived: false, unread: !!session.unread })) window.dispatchEvent(new Event(SESSION_CHANGE_EVENT));
  }
  function renderSession(session: SidebarSession, isFolio = false) {
    const title = session.title || 'Untitled conversation';
    const preview = session.preview || session.lastPrompt;
    const activity = sessionActivity(session);
    const isRunning = activity === 'Running';
    const isNeedsYou = activity === 'Needs you';
    const isErrored = session.status === 'errored';
    const isActive = session.id === chat.sessionId;
    const isUnread = !isRunning && !isNeedsYou && !isErrored && !!session.unread && !isActive;
    const isEmphasized = isUnread || isRunning || isNeedsYou || isActive;
    const glyph = isRunning ? <span {...stylex.props(styles.status)} role="img" aria-label="Running"><motion.span {...stylex.props(styles.spinner)} aria-hidden="true" animate={shouldReduceMotion ? undefined : { rotate: 360 }} transition={{ duration: .8, repeat: Infinity, ease: 'linear' }} /></span> : isNeedsYou ? <span {...stylex.props(styles.status)} role="img" aria-label={session.statusLabel || 'Needs attention'}><span {...stylex.props(styles.attention)} /></span> : isErrored ? <span {...stylex.props(styles.status, isPage && styles.failedIcon)} role="img" aria-label={session.statusLabel || 'Task failed'}>{isPage ? <Ban size={13} strokeWidth={2} aria-hidden="true" /> : <span {...stylex.props(styles.failed)} />}</span> : isUnread ? <span {...stylex.props(styles.status)} role="img" aria-label="Unread"><span {...stylex.props(styles.indicator)} /></span> : isPage && !isFolio ? <span {...stylex.props(styles.status)} aria-hidden="true" /> : null;
    const time = <SessionTime seconds={session.mtime} isUnread={isUnread} />;
    const pin = session.isPinned && <Pin {...stylex.props(styles.pin, isPage && styles.pagePin, isFolio && styles.folioPin)} size={13} strokeWidth={ICON_STROKE} role="img" aria-label="Pinned"><title>Pinned</title></Pin>;
    const rowContent = <div data-drawer-active={isPage && !isFolio && isActive || undefined} {...stylex.props(styles.session, isPage && styles.pageSession, layout === 'card' && styles.card, isActive && styles.selected, isFolio && styles.folioCard, isFolio && isActive && styles.activeFolio)}>
      <button
        data-session-id={session.id}
        data-unread={isUnread || undefined}
        aria-label={title}
        aria-description={[preview !== session.title && preview, session.statusLabel, session.unread && 'Unread'].filter(Boolean).join(' · ') || undefined}
        {...stylex.props(styles.sessionButton, isPage && styles.pageSessionButton, layout === 'card' && styles.cardButton, isFolio && styles.folioButton)}
        title={session.statusLabel ? `${title} · ${session.statusLabel}` : title}
        aria-current={isActive ? 'page' : undefined}
        onClick={() => onOpen(session.id)}
      >
        {isFolio ? <span {...stylex.props(styles.folioMeta)}>{pin}{time}{glyph}</span> : isPage && glyph}
        <span {...stylex.props(styles.sessionCopy, isFolio && styles.folioCopy)}>
          <span {...stylex.props(styles.sessionTitle, isUnread && styles.unreadTitle, !isUnread && isEmphasized && styles.activeTitle, !isEmphasized && styles.readTitle)}>{title}</span>
          {preview && preview !== session.title && <span {...stylex.props(styles.statusLabel, isPage && styles.pagePreview)}>{preview}</span>}
          {layout === 'card' && !isFolio && session.statusLabel && <span {...stylex.props(styles.statusLabel)}>{session.statusLabel}</span>}
        </span>
        {!isFolio && <>{time}{pin}{!isPage && glyph}</>}
      </button>
      <button type="button" {...stylex.props(styles.options, isPage && styles.pageOptions)} aria-label={'Options for ' + (session.title || 'conversation')} aria-haspopup="menu" onClick={event => onMenu({ id: session.id, title: session.title, anchor: event.currentTarget, archived: session.archived, projectId: session.projectId, unread: session.unread, status: session.status })}><Ellipsis size={17} strokeWidth={ICON_STROKE} aria-hidden="true" /></button>
    </div>;
    if (!isPage) return rowContent;
    return <SwipeRow isCompact={isFolio} isOpen={swipedId === session.id} onOpenChange={isOpen => setSwipedId(isOpen ? session.id : undefined)} actions={[
      { label: session.isPinned ? 'Unpin' : 'Pin', color: tokens.swipeActionBg, icon: session.isPinned ? <PinOff size={18} strokeWidth={ICON_STROKE} /> : <Pin size={18} strokeWidth={ICON_STROKE} />, onSelect: () => { void setPinned(session); } },
      { label: 'Archive', color: tokens.swipeActionMid, icon: <Archive size={18} strokeWidth={ICON_STROKE} />, onSelect: () => { void archive(session); } },
      ...(onDelete && !isRunning ? [{ label: 'Delete', color: tokens.swipeActionStrong, icon: <Trash2 size={18} strokeWidth={ICON_STROKE} />, onSelect: () => { setSwipedId(undefined); onDelete({ id: session.id, title }); } }] : []),
    ]}>{rowContent}</SwipeRow>;
  }
  if (isExpanded && (nextCursor != null || isLoadingMoreNative)) rows.push({ kind: 'more' });
  return <aside {...stylex.props(styles.sidebar, isPage && styles.page)} aria-label="Conversations" onPointerDown={event => {
    cancelPress(); hasLongPressed.current = false;
    if (event.button !== 0 || !event.isPrimary) return;
    const target = targetFor(event.target); if (!target) return;
    const { clientX: x, clientY: y } = event;
    press.current = { x, y, timer: setTimeout(() => { hasLongPressed.current = true; window.getSelection()?.removeAllRanges(); onMenu({ ...target, point: { x, y } }); cancelPress(); }, 500) };
  }} onPointerMove={event => { if (press.current && Math.hypot(event.clientX - press.current.x, event.clientY - press.current.y) > 8) cancelPress(); }} onPointerUp={cancelPress} onPointerCancel={cancelPress} onPointerLeave={cancelPress} onClickCapture={event => { if (hasLongPressed.current) { event.preventDefault(); event.stopPropagation(); hasLongPressed.current = false; } }} onContextMenu={event => {
    const target = targetFor(event.target); if (!target) return;
    event.preventDefault(); cancelPress(); hasLongPressed.current = true; onMenu({ ...target, point: { x: event.clientX, y: event.clientY } });
  }} onKeyDown={event => {
    if (event.key !== 'ContextMenu' && !(event.shiftKey && event.key === 'F10')) return;
    const target = targetFor(event.target); if (!target) return;
    event.preventDefault(); onMenu(target);
  }}>
    {isPage ? <>
      <div {...stylex.props(styles.pageHeader)}>
        <div {...stylex.props(styles.titleBlock)}>
          <h1 {...stylex.props(styles.largeTitle)}>Chats</h1>
          <span role="status" {...stylex.props(styles.macStatus)}>
            <span aria-hidden="true" {...stylex.props(styles.macDot, chat.isConnected && styles.macDotOn)} />
            <span {...stylex.props(styles.statusText)}>{chat.isConnected ? 'Mac' : 'Mac offline'}</span>
          </span>
        </div>
        <div {...stylex.props(styles.pageActions)}><DrawerNav /><IconButton label="New chat" isSurface style={drawerButtonSize} onClick={onNew}><SquarePen size={18} strokeWidth={ICON_STROKE} /></IconButton></div>
      </div>
      <div {...stylex.props(styles.searchRow)}>{searchField}{onNewIncognito && <IconButton label="New incognito chat" isSurface onClick={onNewIncognito}><EyeOff size={18} strokeWidth={ICON_STROKE} /></IconButton>}</div>
      {showsScopes && <div role="group" aria-label="Conversation scope" {...stylex.props(styles.scopeBar)}>
        {SCOPES.map(label => <button key={label} type="button" aria-pressed={scope === label} {...stylex.props(styles.scopeButton)} onClick={() => { setSwipedId(undefined); setScope(label); }}>
          <span {...stylex.props(styles.scopePill, scope === label && styles.activeScopePill)}>{label}</span>
        </button>)}
      </div>}
    </> : <>
      <div {...stylex.props(styles.top)}><span {...stylex.props(styles.brand)}><img src="/icons/mark.svg" width={24} height={24} alt="" aria-hidden="true" />{APP_NAME}</span>{isDrawer && <IconButton label="Close conversations" onClick={onClose}><X size={22} strokeWidth={ICON_STROKE} /></IconButton>}</div>
      <div {...stylex.props(styles.newChatRow)}><button {...stylex.props(styles.newChat)} onClick={onNew}><Plus size={20} strokeWidth={ICON_STROKE} />New chat</button>{onNewIncognito && <IconButton label="New incognito chat" onClick={onNewIncognito}><EyeOff size={19} strokeWidth={ICON_STROKE} /></IconButton>}</div>
    </>}
    {!isPage && searchField}
    {!isShowingAll && !chat.searchQuery.trim() && (isProjectView ? <div {...stylex.props(styles.projectBar)}>
      <button type="button" {...stylex.props(styles.projectBack)} aria-label="All chats" onClick={() => setProjectId('')}><ChevronLeft size={18} strokeWidth={ICON_STROKE} aria-hidden="true" /></button>
      <span {...stylex.props(styles.projectTitle)}><Folder size={16} strokeWidth={ICON_STROKE} aria-hidden="true" /><span {...stylex.props(styles.projectName)}>{selectedProject?.name ?? 'Project'}</span></span>
      {onNewProjectChat && <IconButton label={'New chat in ' + (selectedProject?.name ?? 'project')} onClick={() => onNewProjectChat({ id: projectId, name: selectedProject?.name ?? '' })}><SquarePen size={18} strokeWidth={ICON_STROKE} /></IconButton>}
    </div> : !isPage && projects.length > 0 && <nav aria-label="Projects" {...stylex.props(styles.projectStrip)}>
      <h2 {...stylex.props(styles.projectHeading)}>Projects</h2>
      <div {...stylex.props(styles.projectChips)}>{projects.map(project => <button key={project.id} type="button" {...stylex.props(styles.projectChip)} onClick={() => openProject(project.id)}><Folder size={15} strokeWidth={ICON_STROKE} aria-hidden="true" /><span {...stylex.props(styles.projectName)}>{project.name}</span></button>)}</div>
    </nav>)}
    {isShowingAll && <div {...stylex.props(styles.controls)}>
      <div {...stylex.props(styles.segment)}><button type="button" aria-pressed={view === 'active'} {...stylex.props(styles.control, view === 'active' && styles.activeControl)} onClick={() => setView('active')}>Chats</button><button type="button" aria-pressed={view === 'archived'} {...stylex.props(styles.control, view === 'archived' && styles.activeControl)} onClick={() => setView('archived')}><span>Archive</span></button></div>
      <select aria-label="Filter by project" value={projectId} {...stylex.props(styles.projectFilter)} onChange={event => setProjectId(event.target.value)}><option value="">All projects</option>{projects.map(project => <option key={project.id} value={project.id}>{project.name}</option>)}</select>
      <select aria-label="Filter by status" value={statusFilter} {...stylex.props(styles.projectFilter)} onChange={event => setStatusFilter(event.target.value as StatusFilter)}><option value="">All statuses</option><option value="running">Running</option><option value="suspended">Needs attention</option><option value="idle">Completed</option><option value="interrupted">Interrupted</option><option value="errored">Failed</option></select>
      <IconButton label={sort === 'newest' ? 'Newest first' : 'Oldest first'} onClick={() => setSort(current => current === 'newest' ? 'oldest' : 'newest')}><ArrowDownUp size={17} strokeWidth={ICON_STROKE} /></IconButton>
      <IconButton label={layout === 'list' ? 'Card view' : 'List view'} onClick={() => setLayout(current => current === 'list' ? 'card' : 'list')}>{layout === 'list' ? <Grid2X2 size={17} strokeWidth={ICON_STROKE} /> : <List size={17} strokeWidth={ICON_STROKE} />}</IconButton>
    </div>}
    <div {...stylex.props(styles.list, isPage && styles.pageList, !rows.length && showsProjectList && styles.scrollableProjects)}>
      {rows.length > 0 && <Virtuoso data={rows} initialItemCount={12} defaultItemHeight={layout === 'card' ? 76 : 50} increaseViewportBy={150} style={{ height: '100%' }} computeItemKey={(_, row) => row.kind === 'heading' ? row.key : row.kind === 'session' ? row.session.id : row.kind} components={recentSessionListComponents} itemContent={(_, row) => {
        if (row.kind === 'heading') return <h2 {...stylex.props(styles.group, isPage && styles.pageGroup)}>{row.group}</h2>;
        if (row.kind === 'folio') return <section aria-label="Pinned conversations" {...stylex.props(styles.folio)}>
          <h2 {...stylex.props(styles.group, styles.pageGroup)}>Pinned</h2>
          <div {...stylex.props(styles.folioGrid)}>{folioSessions.map(session => <div key={session.id} {...stylex.props(styles.folioCell)}>{renderSession(session, true)}</div>)}</div>
        </section>;
        if (row.kind === 'projects') return projectList;
        if (row.kind === 'hidden') return hiddenChatsRow;
        if (row.kind === 'more') return <Button {...stylex.props(styles.more)} disabled={isLoadingMoreNative} onClick={() => { void loadMoreNative(); }}>{isLoadingMoreNative ? 'Loading…' : 'Show more'}<ChevronRight size={16} /></Button>;
        return renderSession(row.session);
      }} />}
      {!rows.length && showsProjectList && projectList}
      {!rows.length && <p role="status" {...stylex.props(styles.empty)}>{isLoadingNative ? 'Loading conversations…' : nativeError ? 'Could not load conversations.' : chat.isLoadingSessions ? 'Loading conversations…' : chat.authError ? 'Connect in Settings to see your conversations.' : chat.searchQuery ? 'No matching conversations' : isProjectView ? 'No chats in this project yet.' : view === 'archived' ? 'No archived conversations.' : showsScopes && scope === 'Needs you' ? 'No conversations need your attention.' : showsScopes && scope === 'Running' ? 'No running conversations.' : 'Your conversations will appear here.'}</p>}
    </div>
    {(!chat.searchQuery.trim() && !isProjectView && (isShowingAll || recentSessions.length > recentLimit || chat.hasMore) ) && (isPage ? <button type="button" {...stylex.props(styles.pageShowAll)} aria-expanded={isShowingAll} onClick={() => { setShowingAll(current => !current); setView('active'); setProjectId(''); setStatusFilter(''); }}>{isShowingAll ? 'Show recent' : 'Show all'}<ChevronRight size={16} aria-hidden="true" /></button> : <Button {...stylex.props(styles.showAll)} aria-expanded={isShowingAll} onClick={() => { setShowingAll(current => !current); setView('active'); setProjectId(''); setStatusFilter(''); }}>{isShowingAll ? 'Show recent' : 'Show all'}<ChevronRight size={16} aria-hidden="true" /></Button>)}
    {!isPage && <div {...stylex.props(styles.bottom)}><button {...stylex.props(styles.nav)} onClick={onBrowser}><BrowserIcon size={19} />Browser</button><button {...stylex.props(styles.nav)} onClick={onSettings}><Settings2 size={19} strokeWidth={ICON_STROKE} />Settings<span {...stylex.props(styles.connection, chat.isConnected && styles.connected)} role="img" aria-label={chat.isConnected ? 'Connected' : 'Disconnected'} /></button></div>}
  </aside>;
}

const recentSessionListComponents = { Footer: () => <div aria-hidden="true" style={{ height: 20 }} /> };

function SessionTime({ seconds, isUnread }: { seconds: number; isUnread?: boolean }) {
  const label = formatSessionTime(seconds);
  if (!label) return null;
  const date = new Date(seconds * 1000);
  return <time aria-hidden="true" {...stylex.props(styles.time, isUnread && styles.unreadTime)} dateTime={date.toISOString()}>{label}</time>;
}

/** A list row that slides left under a finger to reveal its actions, like iOS Mail. Only one row stays open at a time. */
function SwipeRow({ children, actions, isCompact, isOpen, onOpenChange }: { children: ReactNode; actions: { label: string; color: string; icon: ReactNode; onSelect: () => void }[]; isCompact: boolean; isOpen: boolean; onOpenChange: (isOpen: boolean) => void }) {
  const [isDragging, setDragging] = useState(false);
  const [trayExposed, setTrayExposed] = useState(isOpen);
  const isClosing = trayExposed && !isOpen && !isDragging;
  const visibility = swipeVisibility(isOpen, isDragging, isClosing);
  useLayoutEffect(() => {
    if (isOpen || isDragging) setTrayExposed(true);
  }, [isOpen, isDragging]);
  useEffect(() => {
    if (!isClosing) return;
    const fallback = window.setTimeout(() => setTrayExposed(false), matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 280);
    return () => window.clearTimeout(fallback);
  }, [isClosing]);
  const contentRef = useRef<HTMLDivElement>(null);
  const gesture = useRef<{ x: number; y: number; width: number; base: number; offset: number; isDragging: boolean } | undefined>(undefined);
  const lastDragEndRef = useRef(0);
  const width = actions.length * SWIPE_ACTION_WIDTH;
  const openOffset = isCompact ? '-100%' : `-${width}px`;
  function move(x: number, y: number) {
    const current = gesture.current; const content = contentRef.current;
    if (!current || !content) return;
    const dx = x - current.x; const dy = y - current.y;
    if (!current.isDragging) {
      if (Math.abs(dy) > 10 && Math.abs(dy) >= Math.abs(dx)) { gesture.current = undefined; return; }
      if (Math.abs(dx) < 16 || Math.abs(dx) <= Math.abs(dy) * 1.25) return;
      current.isDragging = true;
      setDragging(true);
    }
    current.offset = Math.min(0, Math.max(-current.width, current.base + dx));
    content.style.transition = 'none';
    content.style.transform = `translateX(${current.offset}px)`;
  }
  function finish(cancelled: boolean) {
    const current = gesture.current; const content = contentRef.current;
    gesture.current = undefined;
    if (!current?.isDragging || !content) return;
    setDragging(false);
    lastDragEndRef.current = Date.now();
    content.style.removeProperty('transition');
    const open = cancelled ? isOpen : current.offset < -current.width / 2;
    content.style.transform = `translateX(${open ? openOffset : '0px'})`;
    onOpenChange(open);
  }
  return <div data-swipe-row="" {...stylex.props(styles.swipeRow, isCompact && styles.folioSwipe)}
    onTouchStart={event => {
      lastDragEndRef.current = 0;
      const touch = event.touches[0];
      if (event.touches.length !== 1 || !touch) return;
      const trayWidth = isCompact ? event.currentTarget.clientWidth : width;
      const offset = isOpen ? -trayWidth : 0;
      gesture.current = { x: touch.clientX, y: touch.clientY, width: trayWidth, base: offset, offset, isDragging: false };
    }}
    onTouchMove={event => { const touch = event.touches[0]; if (touch) move(touch.clientX, touch.clientY); }}
    onTouchEnd={() => finish(false)} onTouchCancel={() => finish(true)}>
    <div {...stylex.props(styles.swipeActions, isCompact && styles.folioSwipeActions)} style={{ width: isCompact ? '100%' : width, visibility, opacity: visibility === 'visible' ? 1 : 0, pointerEvents: isOpen ? 'auto' : 'none' }} aria-hidden={!isOpen} inert={!isOpen}>{actions.map(action => <button key={action.label} type="button" tabIndex={isOpen ? 0 : -1} {...stylex.props(styles.swipeAction, isCompact && styles.folioSwipeAction)} style={{ backgroundColor: action.color }} onClick={action.onSelect}>{action.icon}<span>{action.label}</span></button>)}</div>
    <div ref={contentRef} {...stylex.props(styles.swipeContent)} style={{ transform: `translateX(${isOpen ? openOffset : '0px'})` }} onTransitionEnd={event => {
      if (isClosing && event.target === event.currentTarget && event.propertyName === 'transform') setTrayExposed(false);
    }} onClickCapture={event => { if (Date.now() - lastDragEndRef.current < 350) { lastDragEndRef.current = 0; event.preventDefault(); event.stopPropagation(); return; } if (isOpen) { event.preventDefault(); event.stopPropagation(); onOpenChange(false); } }}>{children}</div>
  </div>;
}

function nativeQueryKey({ view, sort, projectId, status, query }: { view: 'active' | 'archived'; sort: 'newest' | 'oldest'; projectId: string; status: StatusFilter; query: string }) {
  return [view, sort, projectId, status, query.trim()].join('\n');
}

function nativeSessionsUrl({ view, sort, projectId, status, query, cursor, limit }: { view: 'active' | 'archived'; sort: 'newest' | 'oldest'; projectId: string; status: StatusFilter; query: string; cursor: number; limit: number }) {
  const params = new URLSearchParams({ limit: String(limit), cursor: String(cursor), archived: view === 'archived' ? 'only' : 'exclude', parent: 'root', sort });
  if (query.trim()) params.set('q', query.trim());
  if (projectId) params.append('projectId', projectId);
  if (status) params.append('status', status);
  return '/api/native/sessions?' + params;
}

function readNativePage(value: unknown, isArchived: boolean) {
  if (typeof value !== 'object' || value === null) return { items: [], nextCursor: null };
  const list = Reflect.get(value, 'items') ?? Reflect.get(value, 'sessions');
  if (!Array.isArray(list)) return { items: [], nextCursor: null };
  const items = list.flatMap((item): SidebarSession[] => {
    if (typeof item !== 'object' || item === null) return [];
    const id = Reflect.get(item, 'id');
    if (typeof id !== 'string') return [];
    const { mtime: seconds, updatedAt } = resolveNativeSessionActivity(item);
    const status = stringValue(Reflect.get(item, 'status')) || 'idle';
    return [{ id, title: stringValue(Reflect.get(item, 'title')) || 'Untitled conversation', status, unread: Boolean(Reflect.get(item, 'unread')), isPinned: Boolean(Reflect.get(item, 'pinned') ?? Reflect.get(item, 'isPinned')), updatedAt, mtime: seconds, preview: stringValue(Reflect.get(item, 'preview')), lastPrompt: stringValue(Reflect.get(item, 'lastPrompt')), bytes: 0, hasLog: true, archived: isArchived, projectId: stringValue(Reflect.get(item, 'projectId')) || undefined, statusLabel: stringValue(Reflect.get(item, 'statusLabel')) || statusLabel(status), suspensionKind: stringValue(Reflect.get(item, 'suspensionKind')) || undefined }];
  });
  const cursor = Reflect.get(value, 'nextCursor');
  return { items, nextCursor: typeof cursor === 'number' && Number.isSafeInteger(cursor) && cursor >= 0 ? cursor : null };
}

function stringValue(value: unknown) { return typeof value === 'string' ? value : ''; }
function statusLabel(status: string) {
  return ({ running: 'Running', suspended: 'Waiting for you', waiting: 'Waiting for you', interrupted: 'Interrupted', errored: 'Task failed', idle: 'Idle' } as Record<string, string>)[status] ?? status;
}

const styles = stylex.create({
  sidebar: { display: 'flex', flexDirection: 'column', height: '100%', minHeight: 0, width: '100%', backgroundColor: tokens.surface, paddingTop: 'var(--safe-top)', paddingBottom: 'var(--safe-bottom)', minWidth: 0 },
  pageOptions: { position: 'absolute', top: 0, right: 0, bottom: 0, width: 44, height: 'auto', color: tokens.muted, opacity: { default: 0, ':focus-visible': 1 }, pointerEvents: { default: 'none', ':focus-visible': 'auto' } },
  pageGroup: { minHeight: 0, padding: '14px 12px 4px', fontSize: '.8125rem', fontWeight: 600 },
  pageShowAll: { display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 4, alignSelf: 'center', margin: '0 auto 4px', borderWidth: 0, backgroundColor: 'transparent', color: tokens.text, fontFamily: tokens.font, fontSize: '.9375rem', fontWeight: 600, minHeight: 44, padding: '0 16px' },
  time: { fontSize: '.6875rem', fontVariantNumeric: 'tabular-nums', color: tokens.muted, whiteSpace: 'nowrap' },
  unreadTime: { color: tokens.text, fontWeight: 600 },
  swipeRow: { position: 'relative', isolation: 'isolate', overflow: 'hidden', borderRadius: 14, marginBottom: 2 },
  swipeActions: { position: 'absolute', zIndex: 0, top: 0, right: 0, bottom: 0, display: 'flex', borderRadius: 'inherit', overflow: 'hidden' },
  swipeAction: { flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 3, borderWidth: 0, color: tokens.text, fontFamily: tokens.font, fontSize: '.75rem', fontWeight: 600 },
  swipeContent: { position: 'relative', zIndex: 1, backgroundColor: tokens.canvas, transitionProperty: 'transform', transitionDuration: '.22s', transitionTimingFunction: 'cubic-bezier(.22,1,.36,1)' },
  page: { backgroundColor: tokens.sidebar, paddingBottom: 'var(--safe-bottom)' },
  statusText: { overflow: 'hidden', textOverflow: 'ellipsis' },
  macStatus: { maxWidth: '100%', display: 'flex', alignItems: 'center', gap: 5, color: tokens.muted, fontSize: '.75rem', fontWeight: 500, whiteSpace: 'nowrap' },
  macDot: { width: 6, height: 6, borderRadius: '50%', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.muted },
  macDotOn: { backgroundColor: '#22c55e', borderColor: 'transparent' },
  pageActions: { display: 'flex', alignItems: 'center', gap: 2, flexShrink: 0 },
  largeTitle: { margin: 0, fontFamily: tokens.fontDisplay, fontSize: '1.75rem', fontWeight: 400, letterSpacing: '-.025em', lineHeight: 1, flexShrink: 0 },
  pageSearch: { flex: 1, minWidth: 0, margin: 0, padding: '0 12px', borderRadius: 12, backgroundColor: tokens.bubble },
  pageList: { padding: '0 8px 0', maskImage: 'linear-gradient(to bottom, #000 calc(100% - 28px), transparent)', WebkitMaskImage: 'linear-gradient(to bottom, #000 calc(100% - 28px), transparent)' },
  scrollableProjects: { overflow: 'hidden auto', paddingBottom: 28 },
  pageHeader: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: { default: 8, [NARROW_DRAWER]: 4 }, minHeight: 56, padding: { default: '6px 10px 6px max(16px, var(--safe-left))', [NARROW_DRAWER]: '6px max(4px, var(--safe-right)) 6px max(10px, var(--safe-left))' }, flexShrink: 0 },
  titleBlock: { display: 'flex', alignItems: 'flex-start', flexDirection: 'column', gap: 2, minWidth: 0, overflow: 'hidden' },
  drawerNav: { display: 'flex', alignItems: 'center', color: tokens.muted },
  badgeWrap: { position: 'relative', display: 'inline-flex' },
  badge: { position: 'absolute', top: 6, right: 4, minWidth: 16, height: 16, padding: '0 4px', borderRadius: 999, backgroundColor: tokens.text, color: tokens.canvas, fontSize: '.625rem', fontWeight: 700, lineHeight: '16px', textAlign: 'center', pointerEvents: 'none', fontVariantNumeric: 'tabular-nums' },
  searchRow: { display: 'flex', alignItems: 'center', gap: 8, padding: '0 12px 4px 16px', flexShrink: 0 },
  scopeBar: { display: 'flex', alignItems: 'center', gap: 6, padding: '0 16px', flexShrink: 0 },
  scopeButton: { display: 'inline-flex', alignItems: 'center', justifyContent: 'center', minWidth: 45, minHeight: 45, padding: 0, borderWidth: 0, borderRadius: 999, outline: 'none', backgroundColor: 'transparent', fontFamily: tokens.font, boxShadow: { default: 'none', ':focus-visible': `0 0 0 2px ${tokens.indicator}` } },
  scopePill: { display: 'inline-flex', alignItems: 'center', justifyContent: 'center', minWidth: 44, height: 30, padding: '0 10px', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.controlBorder, borderRadius: 999, color: tokens.muted, fontSize: '.8125rem', fontWeight: 600, whiteSpace: 'nowrap' },
  activeScopePill: { color: tokens.accentText, borderColor: 'transparent', backgroundColor: tokens.accentSoft },
  folio: { padding: '0 0 6px' },
  folioGrid: { display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 8, padding: '2px 8px 6px' },
  folioCell: { minWidth: 0 },
  folioSwipe: { marginBottom: 0, boxShadow: tokens.paperShadow },
  folioSwipeActions: { display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))' },
  folioSwipeAction: { padding: 0, minHeight: 44, gridColumn: { default: 'auto', ':nth-child(3)': '1 / -1' } },
  folioCard: { borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, backgroundColor: { default: tokens.surfaceElevated, ':hover': tokens.hover } },
  activeFolio: { borderColor: tokens.indicator, backgroundColor: tokens.accentSoft },
  folioButton: { minHeight: 88, flexDirection: 'column', alignItems: 'stretch', justifyContent: 'center', padding: '9px', gap: 6, fontSize: '.875rem', fontWeight: 400 },
  folioMeta: { display: 'flex', alignItems: 'center', gap: 5, minHeight: 14, fontWeight: 400 },
  folioPin: { color: tokens.accentText, marginRight: 'auto' },
  folioCopy: { flex: 'none' },
  projectSection: { display: 'flex', flexDirection: 'column', paddingBottom: 6, marginBottom: 4, borderBottomWidth: 1, borderBottomStyle: 'solid', borderBottomColor: tokens.hairline },
  projectToggle: { display: 'flex', alignItems: 'center', gap: 6, minHeight: 44, width: '100%', padding: '0 12px', borderWidth: 0, backgroundColor: 'transparent', color: tokens.muted, fontFamily: tokens.font, fontSize: '.8125rem', fontWeight: 600, textAlign: 'left' },
  projectCount: { fontVariantNumeric: 'tabular-nums', fontWeight: 500 },
  hiddenRow: { display: 'flex', alignItems: 'center', gap: 8, minHeight: 44, width: '100%', padding: '0 12px', borderWidth: 0, borderRadius: 10, outline: 'none', backgroundColor: 'transparent', color: tokens.muted, fontFamily: tokens.font, fontSize: '.8125rem', fontWeight: 500, textAlign: 'left', boxShadow: { default: 'none', ':focus-visible': `0 0 0 2px ${tokens.indicator}` } },
  pageHiddenRow: { fontSize: '.875rem' },
  hiddenText: { flex: 1, minWidth: 0, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' },
  hiddenAction: { color: tokens.text, fontWeight: 600 },
  projectChevron: { marginLeft: 'auto', transitionProperty: 'transform', transitionDuration: '.18s' },
  projectChevronClosed: { transform: 'rotate(-90deg)' },
  projectRow: { display: 'flex', alignItems: 'center', gap: 12, minHeight: 44, width: '100%', padding: '0 12px', borderWidth: 0, borderRadius: 12, backgroundColor: { default: 'transparent', ':hover': tokens.hover }, color: tokens.text, fontFamily: tokens.font, fontSize: '1rem', textAlign: 'left' },
  pagePin: { color: tokens.muted },
  pageSession: { position: 'relative', borderRadius: 14, marginBottom: 0 },
  pageSessionButton: { position: 'relative', minHeight: 44, fontSize: '1rem', padding: '8px 12px', gap: 8 },
  top: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', height: 68, padding: '8px 16px 8px 24px', flexShrink: 0 },
  brand: { display: 'flex', alignItems: 'center', gap: 8, fontSize: '1.3125rem', fontWeight: 650, letterSpacing: '-.5px' },
  newChatRow: { display: 'flex', alignItems: 'center', gap: 4, flexShrink: 0, margin: '0 14px 12px' },
  newChat: { display: 'flex', alignItems: 'center', gap: 12, minHeight: 48, flex: 1, padding: '0 14px', borderWidth: 0, borderRadius: 14, backgroundColor: { default: tokens.canvas, ':hover': tokens.hover }, color: tokens.text, fontSize: '0.875rem', fontWeight: 550 },
  search: { display: 'flex', alignItems: 'center', gap: 9, margin: '0 22px 10px', padding: '0 2px', color: tokens.muted, minHeight: 44, flexShrink: 0 },
  searchInput: { minHeight: 44, borderWidth: 0, backgroundColor: 'transparent', color: tokens.text, width: '100%', minWidth: 0, fontSize: '1rem', padding: '10px 0' },
  clear: { display: 'flex', alignItems: 'center', justifyContent: 'center', borderWidth: 0, color: tokens.muted, backgroundColor: 'transparent', minWidth: 44, minHeight: 44 },
  list: { flex: 1, overflow: 'hidden', minHeight: 0, padding: '0 14px 16px', overscrollBehavior: 'contain' },
  controls: { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 4, padding: '0 14px 10px', flexShrink: 0 },
  segment: { display: 'flex', minWidth: 0, flexBasis: '100%', padding: 2, borderRadius: 12, backgroundColor: tokens.canvas },
  control: { minHeight: 44, flex: 1, minWidth: 0, padding: '0 8px', borderWidth: 0, borderRadius: 10, color: tokens.muted, backgroundColor: 'transparent', fontSize: '0.75rem' },
  activeControl: { color: tokens.text, backgroundColor: tokens.hover },
  projectStrip: { flexShrink: 0, padding: '0 0 8px' },
  projectHeading: { margin: 0, padding: '2px 22px 6px', fontSize: '.75rem', fontWeight: 600, color: tokens.muted },
  projectChips: { display: 'flex', gap: 8, overflowX: 'auto', padding: '0 16px 2px', scrollbarWidth: 'none' },
  projectChip: { display: 'flex', alignItems: 'center', gap: 6, flexShrink: 0, maxWidth: 220, minHeight: 40, padding: '0 14px', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, borderRadius: 999, backgroundColor: { default: tokens.canvas, ':hover': tokens.hover }, color: tokens.text, fontFamily: tokens.font, fontSize: '.875rem', fontWeight: 550 },
  projectBar: { display: 'flex', alignItems: 'center', gap: 4, flexShrink: 0, padding: '0 10px 8px' },
  projectBack: { display: 'grid', placeItems: 'center', width: 44, height: 44, flexShrink: 0, borderWidth: 0, borderRadius: 12, backgroundColor: { default: 'transparent', ':hover': tokens.hover }, color: tokens.text },
  projectTitle: { display: 'flex', alignItems: 'center', gap: 8, flex: 1, minWidth: 0, fontSize: '1rem', fontWeight: 650 },
  projectName: { minWidth: 0, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' },
  projectFilter: { flex: 1, minWidth: 0, height: 44, padding: '0 8px', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, borderRadius: 10, backgroundColor: tokens.canvas, color: tokens.text, fontFamily: tokens.font, fontSize: '0.75rem' },
  group: { minHeight: 50, margin: 0, padding: '20px 12px 7px', fontSize: '0.75rem', color: tokens.muted, fontWeight: 500 },
  session: { display: 'flex', alignItems: 'center', minWidth: 0, borderRadius: 12, marginBottom: 2, backgroundColor: { default: 'transparent', ':hover': tokens.hover } },
  card: { minHeight: 68, marginBottom: 8, borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, backgroundColor: tokens.canvas },
  selected: { backgroundColor: tokens.hover },
  sessionButton: { display: 'flex', alignItems: 'center', gap: 6, textAlign: 'left', flex: 1, minWidth: 0, minHeight: 48, padding: '10px 4px 10px 12px', borderWidth: 0, backgroundColor: 'transparent', color: tokens.text, fontSize: '0.875rem' },
  cardButton: { minHeight: 68 },
  sessionCopy: { display: 'flex', flexDirection: 'column', gap: 3, minWidth: 0, flex: 1 },
  sessionTitle: { whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' },
  unreadTitle: { fontWeight: 650, color: tokens.text },
  activeTitle: { fontWeight: 600, color: tokens.text },
  readTitle: { fontWeight: 400, color: tokens.textRead },
  statusLabel: { fontSize: '0.6875rem', color: tokens.muted, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' },
  pagePreview: { fontSize: '.75rem', fontWeight: 400 },
  options: { display: 'flex', alignItems: 'center', justifyContent: 'center', width: 44, height: 44, flexShrink: 0, borderWidth: 0, backgroundColor: 'transparent', color: tokens.muted },
  pin: { color: tokens.text, flexShrink: 0 },
  status: { display: 'flex', alignItems: 'center', justifyContent: 'center', width: 14, height: 14, flexShrink: 0 },
  spinner: { width: '100%', height: '100%', borderRadius: '50%', borderWidth: 2, borderStyle: 'solid', borderColor: tokens.text, borderTopColor: 'transparent' },
  indicator: { width: 8, height: 8, borderRadius: '50%', backgroundColor: tokens.indicator, flexShrink: 0 },
  attention: { width: 9, height: 9, borderRadius: '50%', borderWidth: 2, borderStyle: 'solid', borderColor: 'var(--quiet-amber)', flexShrink: 0 },
  failed: { width: 8, height: 8, borderRadius: '50%', backgroundColor: tokens.danger, flexShrink: 0 },
  failedIcon: { color: tokens.danger },
  bottom: { borderTopWidth: 1, borderTopStyle: 'solid', borderTopColor: tokens.border, padding: '10px 14px', flexShrink: 0 },
  nav: { display: 'flex', alignItems: 'center', gap: 12, minHeight: 48, width: '100%', borderWidth: 0, backgroundColor: { default: 'transparent', ':hover': tokens.hover }, color: tokens.text, padding: '0 12px', borderRadius: 12, fontSize: '0.875rem', textAlign: 'left' },
  connection: { width: 6, height: 6, borderRadius: '50%', backgroundColor: tokens.muted, marginLeft: 'auto' },
  connected: { backgroundColor: tokens.indicator },
  empty: { fontSize: '0.875rem', lineHeight: 1.6, color: tokens.muted, padding: 12 },
  more: { marginTop: 12, width: '100%', backgroundColor: 'transparent' },
  showAll: { margin: '0 14px 12px', flexShrink: 0 },
});
