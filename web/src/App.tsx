import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { createPortal } from 'react-dom';
import type { VirtuosoHandle } from 'react-virtuoso';
import * as stylex from '@stylexjs/stylex';
import { ArrowDown, Check, ChevronDown, CircleAlert, EyeOff, PanelLeft, Plus, SquarePen, WifiOff, X } from 'lucide-react';
import { AnimatePresence, MotionConfig, motion, usePresence, useReducedMotion } from 'motion/react';
import { getRouteSessionId, panelsByPath, useChat, validSessionId, type Panel } from './chat';
import { readComposerDraft, saveComposerDraft } from './composerDraft';
import { usePushNotifications } from './notifications';
import type { BrowserTab, ChatSession, Toast, RunOptions } from './types';
import { V5Home, recentTicket, workStarters, personalStarters, type StarterCard } from './Home';
import { playbookSetToScope, promptTitle, readPlaybookSet, savePlaybookSet, scheduledSet, type PlaybookSet } from './homeState';
import { drawerUnreadCount } from './sessionScope';
import { profileVersion, setClientProfile, subscribeProfile } from './profile';
import { isWorkAwayToday } from './workAway';
import { isTabResponse } from './browser';
import { useAutoRefresh } from './useAutoRefresh';
import { readUserPhoto } from './userPhoto';
import portraitUrl from './assets/saul-goodman-noir-ink.webp';
import { tokens } from './tokens.stylex';
import { Sidebar } from './Sidebar';
import { Composer, type ComposerHandle, type Starter } from './Composer';
import { Button } from './Button';
import { Dialog, DialogActions, DialogDescription } from './Dialog';
import { BrowserLive } from './BrowserLive';
import { BrowserPanel } from './BrowserPanel';
import { ImagePreview } from './ImagePreview';
import { FileViewer, describeError } from './FileViewer';
import { fileFromLink, isImageFile, replacesChatWithLinks, shareFile, type RelayFile } from './fileLinks';
import { useOverlayHistory } from './useOverlayHistory';
import { Settings } from './Settings';
import { ModelSheet, modelLabel, modelName, useModelSelection } from './ModelPicker';
import { TabContext, type Tab, useIsPhone } from './TabBar';
import { SessionWorkspace, type SessionWorkspaceState } from './SessionWorkspace';
import { RenameConversation, SessionMenu, type SessionMenuTarget } from './SessionMenu';
import { applyTheme, loadThemeMode, resolveTheme, loadAppearance, APPEARANCE_STORAGE_KEY, type Appearance, type ThemeMode, THEME_STORAGE_KEY, applyTextSize, loadTextSize, TEXT_SIZE_STORAGE_KEY, type Theme } from './theme';
import { ICON_STROKE, SESSION_MENU_LABEL, DELETE_CONVERSATION_TITLE, OPEN_DIALOG_SELECTOR, Sheet, DialogBackdropReset, IconButton, BrowserIcon, focusDialogSurface, resolveDialogReturnFocus, trapDialogFocus, observeLayout, styles as ui } from './ui';

const Messages = lazy(() => import('./Messages').then(module => ({ default: module.Messages })));
const SideChatSplit = lazy(() => import('./SideChatSplit').then(module => ({ default: module.SideChatSplit })));
const Workspace = lazy(() => import('./Workspace').then(module => ({ default: module.Workspace })));
const Artifacts = lazy(() => import('./Artifacts').then(module => ({ default: module.Artifacts })));
const ZOOM_GESTURE_EVENTS = ['gesturestart', 'gesturechange'];
const TOAST_STACK_LIMIT = 3;
const TOAST_DURATION = 3_000;
const TOAST_ERROR_DURATION = 6_000;
const TOAST_HIDDEN = { opacity: 0, y: -16, scale: .96 };
const latestMessage = { index: 'LAST', align: 'end' } as const;
const SWIPE_AXIS_THRESHOLD = 10;
const DRAWER_SWIPE_DISTANCE = 48;
const HORIZONTAL_GESTURE_RATIO = 1.25;
const OFFLINE_BANNER_DELAY_MS = 6_000;
function DesktopStarterCards({ sessions, onChoose }: { sessions: ChatSession[]; onChoose: (card: StarterCard) => void }) {
  const [scheduled, setScheduled] = useState(scheduledSet);
  useEffect(() => {
    let timer: number;
    function update() {
      window.clearTimeout(timer);
      setScheduled(scheduledSet());
      const nextHour = new Date();
      nextHour.setHours(nextHour.getHours() + 1, 0, 0, 0);
      timer = window.setTimeout(update, nextHour.getTime() - Date.now());
    }
    update();
    document.addEventListener('visibilitychange', update);
    return () => { window.clearTimeout(timer); document.removeEventListener('visibilitychange', update); };
  }, []);
  const ticket = recentTicket(sessions);
  useSyncExternalStore(subscribeProfile, profileVersion);
  const scheduledCards = scheduled === 'Work' ? workStarters() : personalStarters();
  const cards = ticket ? [{ title: ticket, detail: 'Continue on ticket', text: `Continue on ${ticket}: ` }, ...scheduledCards] : scheduledCards;
  return <div role="group" aria-label="Starter prompts" {...stylex.props(styles.starters)}>
    {cards.slice(0, 4).map(card => <button key={card.title} type="button" {...stylex.props(styles.starter)} onClick={() => onChoose(card)}>
      <span {...stylex.props(styles.pill)}>{card.title}</span>
    </button>)}
  </div>;
}

export function App() {
  const chat = useChat();
  const shouldReduceMotion = useReducedMotion();
  const [theme, setTheme] = useState<Theme>(() => document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light');
  const [themeMode, setThemeMode] = useState(loadThemeMode);
  const [appearance, setAppearance] = useState(loadAppearance);
  const [textSize, setTextSize] = useState(loadTextSize);
  const [announcement, setAnnouncement] = useState('');
  const announcedRunRef = useRef({ sessionId: chat.sessionId, isRunning: false });
  const [isDrawer, setDrawer] = useState(false);
  const drawerInstantRef = useRef(false);
  const [menuSession, setMenuSession] = useState<SessionMenuTarget>();
  const [renameTarget, setRenameTarget] = useState<Pick<ChatSession, 'id' | 'title'>>();
  const [panel, setPanel] = useState<Panel | undefined>(() => panelsByPath[location.pathname]);
  const [filesSessionId, setFilesSessionId] = useState<string | undefined>(() => new URLSearchParams(location.search).get('session') ?? undefined);
  const [runOptions, setRunOptions] = useState<RunOptions>();
  const [projectName, setProjectName] = useState<string>();
  useEffect(() => {
    if (!chat.sessionId) return;
    setRunOptions(current => { if (!current?.projectId) return current; const { projectId: _projectId, ...rest } = current; return Object.keys(rest).length ? rest : undefined; });
    setProjectName(undefined);
  }, [chat.sessionId]);
  const [workspaceState, setWorkspaceState] = useState<SessionWorkspaceState>();
  const [sidechat, setSidechat] = useState<{ parentId: string; title: string; quote: string; returnFocus: HTMLElement | null }>();
  useEffect(() => { setSidechat(current => current?.parentId === chat.sessionId ? current : undefined); }, [chat.sessionId]);
  const [browserTarget, setBrowserTarget] = useState<string>();
  const [deleteTarget, setDeleteTarget] = useState<Pick<ChatSession, 'id' | 'title'>>();
  const [clearConfirm, setClearConfirm] = useState(false);
  const [isClearing, setClearing] = useState(false);
  const [zoom, setZoom] = useState<string>();
  const [openFile, setOpenFile] = useState<RelayFile>();
  const closeViewer = useOverlayHistory(!!zoom || !!openFile, () => { setZoom(undefined); setOpenFile(undefined); });
  const [draft, setDraft] = useState(() => readComposerDraft(chat.sessionId));
  const draftBootRef = useRef({ sessionId: chat.sessionId, ready: false });
  useLayoutEffect(() => {
    if (!chat.isReady) return;
    if (!draftBootRef.current.ready) {
      draftBootRef.current.ready = true;
      if (draftBootRef.current.sessionId !== chat.sessionId) {
        setDraft(chat.sessionId ? readComposerDraft(chat.sessionId) : '');
        if (!chat.sessionId) saveComposerDraft(undefined, '');
        return;
      }
    }
    saveComposerDraft(chat.sessionId, runOptions?.mode === 'incognito' ? '' : draft);
  }, [chat.isReady, chat.sessionId, draft, runOptions?.mode]);
  const [starter, setStarter] = useState<Starter>();
  const [isOffline, setOffline] = useState(false);
  const isDisconnected = chat.isReady && !chat.isConnected && !chat.authError;
  useEffect(() => {
    if (!isDisconnected) { setOffline(false); return; }
    let timer: number | undefined;
    const startTimer = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => { timer = undefined; setOffline(true); }, OFFLINE_BANNER_DELAY_MS);
    };
    const syncVisibility = () => {
      if (document.visibilityState === 'hidden') {
        window.clearTimeout(timer);
        timer = undefined;
        setOffline(false);
        return;
      }
      if (timer === undefined) startTimer();
    };
    if (document.visibilityState !== 'hidden') startTimer();
    else setOffline(false);
    document.addEventListener('visibilitychange', syncVisibility);
    window.addEventListener('pageshow', syncVisibility);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', syncVisibility);
      window.removeEventListener('pageshow', syncVisibility);
    };
  }, [isDisconnected]); const [revision, setRevision] = useState(0);
  const [isKeyboardOpen, setKeyboardOpen] = useState(false);
  const [localToasts, setLocalToasts] = useState<Toast[]>([]);
  const localToastIdRef = useRef(0);
  const listRef = useRef<VirtuosoHandle>(null);
  const [canJump, setCanJump] = useState(false);
  const viewportRef = useRef<HTMLDivElement>(null);
  const headerRef = useRef<HTMLElement>(null);
  const effectiveFilesSessionId = filesSessionId ?? chat.sessionId;
  const currentSession = chat.sessions.find(session => session.id === chat.sessionId);
  const firstPrompt = chat.messages.find(message => message.role === 'user')?.blocks.find(block => block.type === 'text')?.text;
  const sessionTitle = currentSession?.title && !/^(?:conversation|untitled conversation|new chat)$/i.test(currentSession.title)
    ? currentSession.title : promptTitle(firstPrompt) || promptTitle(currentSession?.lastPrompt) || (chat.sessionId ? 'Conversation' : 'New chat');
  const hasSessionMenu = !!chat.sessionId && !chat.authError;
  const hasConversation = !!(chat.sessionId || chat.messages.length || chat.pendingPrompt !== undefined || chat.isRunning || chat.liveAssistant?.text);
  const headerStatus = runOptions?.mode === 'incognito' && !chat.sessionId ? 'Incognito' : runOptions?.projectId && !chat.sessionId && projectName ? projectName : workspaceState && workspaceState.sessionId === chat.sessionId && workspaceState.suspension ? workspaceState.suspension.title : !chat.isRunning && workspaceState?.sessionId === chat.sessionId && workspaceState?.status === 'errored' ? 'Task failed' : '';
  const toasts = [...chat.toasts, ...localToasts].sort((first, second) => first.createdAt - second.createdAt);

  function changeAtBottom(isAtBottom: boolean) { setCanJump(!isAtBottom); }

  const notify = useCallback((message: string, kind: 'success' | 'error' = 'success') => {
    const id = `local:${++localToastIdRef.current}`; setLocalToasts(current => [...current, { id, createdAt: Date.now(), message, tone: kind }]);
  }, []);
  const [userPhoto, setUserPhoto] = useState(readUserPhoto);
  const notifications = usePushNotifications(chat, notify);
  const modelSelection = useModelSelection(chat, notify, starter);
  const [isChoosingModel, setChoosingModel] = useState(false);
  const chooseModel = () => { modelSelection.reload(); setChoosingModel(true); };
  const isPhone = useIsPhone();
  const mobileHome = isPhone && !hasConversation;
  const [playbookSet, setPlaybookSet] = useState(() => readPlaybookSet());
  const [isWorkAway, setWorkAway] = useState(() => isWorkAwayToday());
  const trailHome = mobileHome && !(playbookSet === 'Work' && isWorkAway);
  const choseSetRef = useRef(false);
  function chooseSet(next: PlaybookSet) { choseSetRef.current = true; setPlaybookSet(next); savePlaybookSet(next); }
  // Work away: open on Personal unless the user tapped Work in this visit.
  const onWorkAway = useCallback((away: { state: string } | null) => {
    setWorkAway(away?.state === 'away');
    if (away?.state === 'away' && !choseSetRef.current) setPlaybookSet('Personal');
  }, []);
  const composerRef = useRef<ComposerHandle>(null);
  const [macTabs, setMacTabs] = useState<BrowserTab[]>([]);
  const [browserCount, setBrowserCount] = useState(0);
  const connected = chat.isReady && chat.isConnected && !chat.authError;
  // Personal vocabulary and prompts (names, accounts) live in the private profile, never in the bundle.
  useSyncExternalStore(subscribeProfile, profileVersion);
  useEffect(() => {
    if (!connected) return;
    const controller = new AbortController();
    chat.request('/api/profile', { cache: 'no-store', signal: controller.signal })
      .then(response => response.ok ? response.json() : undefined)
      .then(profile => { if (profile) setClientProfile(profile); })
      .catch(() => {});
    return () => controller.abort();
  }, [connected, chat.request]);
  const loadMacTabs = useCallback(async (signal: AbortSignal) => {
    if (!panel && !isDrawer && document.querySelector(OPEN_DIALOG_SELECTOR)) return;
    try {
      const response = await chat.request('/api/tabs', { cache: 'no-store', signal });
      const value: unknown = await response.json();
      if (!signal.aborted) setMacTabs(isTabResponse(value) ? value.tabs : []);
    } catch { if (!signal.aborted) setMacTabs([]); }
  }, [chat.request, panel, isDrawer]);
  useAutoRefresh(loadMacTabs, 5000, isPhone && connected && !isChoosingModel && (isDrawer || panel === 'browser'));
  useEffect(() => { if (!connected) setMacTabs([]); }, [connected]);
  const showDrawer = useCallback(() => {
    drawerInstantRef.current = false;
    setDrawer(true);
  }, []);
  const hideDrawer = useCallback(() => {
    drawerInstantRef.current = false;
    setMenuSession(undefined);
    setDrawer(false);
  }, []);

  function selectTab(tab: Tab) {
    const isSideOpen = isDrawer || panel === 'settings' || panel === 'browser';
    if (tab === 'settings' || tab === 'browser') {
      drawerInstantRef.current = isSideOpen;
      openPanel(tab);
      return;
    }
    if (tab === 'chats') {
      drawerInstantRef.current = isSideOpen;
      if (panel) closePanel();
      setDrawer(true);
      return;
    }
    drawerInstantRef.current = false;
    if (panel) closePanel();
    setMenuSession(undefined);
    setDrawer(false);
    if (hasConversation) newChat();
  }
  const dock = {
    current: (panel === 'settings' || panel === 'browser' ? panel : isDrawer ? 'chats' : 'home') as Tab,
    // The badge counts only chats the drawer shows for the current Home scope (and none from Work while away).
    chatCount: drawerUnreadCount(chat.sessions, { scope: playbookSetToScope(playbookSet), workAway: isWorkAwayToday() }),
    tabCount: connected ? (panel === 'browser' ? browserCount : macTabs.length) : 0, select: selectTab, keyboardOpen: isKeyboardOpen,
  };
  const dismissToast = useCallback((id: string) => { chat.dismissToast(id); setLocalToasts(current => current.filter(toast => toast.id !== id)); }, [chat.dismissToast]);
  function changeTextSize(size: number) {
    applyTextSize(size); setTextSize(size);
    try { localStorage.setItem(TEXT_SIZE_STORAGE_KEY, String(size)); }
    catch { notify('Text size changed, but your browser could not save the preference.', 'error'); }
  }
  function changeThemeMode(mode: ThemeMode) {
    const next = resolveTheme(mode);
    applyTheme(next, appearance); setTheme(next); setThemeMode(mode);
    try { localStorage.setItem(THEME_STORAGE_KEY, mode); }
    catch { notify('Theme changed, but your browser could not save the preference.', 'error'); }
  }
  function changeAppearance(next: Appearance) {
    applyTheme(theme, next); setAppearance(next);
    try { localStorage.setItem(APPEARANCE_STORAGE_KEY, JSON.stringify(next)); }
    catch { notify('Appearance changed, but your browser could not save the preference.', 'error'); }
  }
  useEffect(() => {
    if (themeMode !== 'system') return;
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    const update = () => { const next = resolveTheme('system'); applyTheme(next, appearance); setTheme(next); };
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  }, [themeMode, appearance]);
  const [homeOpens, setHomeOpens] = useState(0);
  const newChatRef = useRef<() => void>(() => undefined);
  useEffect(() => { newChatRef.current = newChat; });
  useEffect(() => {
    function openSharedPrompt() {
      if (location.pathname !== '/' || !location.hash.startsWith('#prompt=')) return;
      const prompt = new URLSearchParams(location.hash.slice(1)).get('prompt');
      history.replaceState(history.state, '', location.pathname + location.search);
      if (!prompt?.trim()) return;
      newChatRef.current();
      setDraft(prompt);
    }
    openSharedPrompt();
    window.addEventListener('hashchange', openSharedPrompt);
    return () => window.removeEventListener('hashchange', openSharedPrompt);
  }, []);
  function newChat() { chat.newChat(); setHomeOpens(count => count + 1); setRunOptions(undefined); setProjectName(undefined); setStarter(undefined); setDraft(''); setRevision(value => value + 1); setDrawer(false); setMenuSession(undefined); changeAtBottom(true); }
  async function clearChatMessages() {
    if (!chat.sessionId || isClearing) return;
    setClearing(true);
    try {
      await chat.request(`/api/native/sessions/${encodeURIComponent(chat.sessionId)}/command`, {
        method: 'POST', body: JSON.stringify({ command: 'clear-messages' }),
      });
      setClearConfirm(false);
      await chat.refreshMessages();
      notify('Chat cleared.', 'success');
    } catch { notify('Could not clear this chat.', 'error'); }
    finally { setClearing(false); }
  }
  function newIncognitoChat() { newChat(); setRunOptions({ mode: 'incognito' }); }
  function newProjectChat(project: { id: string; name: string }) { newChat(); setRunOptions({ projectId: project.id }); setProjectName(project.name || undefined); }
  function openSession(id: string) { void chat.openSession(id); setRunOptions(undefined); setProjectName(undefined); setStarter(undefined); setDraft(''); setRevision(value => value + 1); setDrawer(false); setMenuSession(undefined); changeAtBottom(true); }
  function openPanel(next: Panel, targetId?: string) {
    const sessionId = targetId ?? chat.sessionId;
    const path = next === 'browser' ? '/tabs' : next === 'files' && sessionId ? '/files?session=' + encodeURIComponent(sessionId) : '/' + next;
    const state = { panel: next, sessionId: chat.sessionId };
    setBrowserTarget(next === 'browser' ? targetId : undefined);
    if (next === 'files') setFilesSessionId(sessionId);
    if (isPhone && isDrawer && (next === 'settings' || next === 'browser')) drawerInstantRef.current = true;
    setPanel(next);
    setDrawer(false);
    if (panel) history.replaceState(state, '', path);
    else history.pushState(state, '', path);
  }
  function closePanel() { setPanel(undefined); setBrowserTarget(undefined); history.replaceState({}, '', chat.sessionId ? '/c/' + encodeURIComponent(chat.sessionId) : '/'); }
  function prefill(text: string) { setDraft(text); requestAnimationFrame(() => { const area = document.querySelector<HTMLTextAreaElement>('#draft'); area?.focus({ preventScroll: true }); area?.setSelectionRange(text.length, text.length); }); }
  function composeContext({ text }: { messageId: string; text: string }) { setDraft(current => `${text.split('\n').map(line => '> ' + line).join('\n')}\n\n${current}`); requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>('#draft')?.focus({ preventScroll: true })); }
  function askSidechat({ messageId, text }: { messageId: string; text: string }) {
    if (!chat.sessionId) return;
    const active = document.activeElement;
    const source = document.querySelector<HTMLElement>(`article[data-message-id="${CSS.escape(messageId)}"], article[data-native-message-id="${CSS.escape(messageId)}"]`);
    const activeInTurn = source?.contains(active) || source?.nextElementSibling?.contains(active);
    const returnFocus = active instanceof HTMLElement && activeInTurn ? active : source;
    setSidechat({ parentId: chat.sessionId, title: sessionTitle, quote: text, returnFocus });
  }
  function insertSidechatDraft(text: string) {
    setDraft(current => current ? `${current}\n\n${text}` : text);
    setSidechat(undefined);
    requestAnimationFrame(() => {
      const area = document.querySelector<HTMLTextAreaElement>('#draft');
      area?.focus({ preventScroll: true });
      area?.setSelectionRange(area.value.length, area.value.length);
    });
  }

  useEffect(() => { if (chat.recoveredDraft !== undefined) { setDraft(current => current ? current + '\n\n' + chat.recoveredDraft : chat.recoveredDraft || ''); chat.clearRecoveredDraft(); } }, [chat.recoveredDraft, chat.clearRecoveredDraft]);
  useEffect(() => {
    const previous = announcedRunRef.current;
    setAnnouncement(chat.isRunning ? 'Response in progress.' : previous.isRunning && previous.sessionId === chat.sessionId ? 'Response ended.' : '');
    announcedRunRef.current = { sessionId: chat.sessionId, isRunning: chat.isRunning };
  }, [chat.isRunning, chat.sessionId]);
  useEffect(() => {
    if (!replacesChatWithLinks()) return;
    const openLinkedFile = (event: MouseEvent) => {
      if (event.defaultPrevented || event.button !== 0 || !(event.target instanceof Element)) return;
      const link = event.target.closest<HTMLAnchorElement>('a[href]');
      const file = link && fileFromLink(link);
      if (!file) return;
      event.preventDefault();
      if (link.hasAttribute('download')) {
        void shareFile(file, chat.request).then(result => { if (result === 'tap-again') notify('The file is ready. Tap Download again.'); }, error => notify(describeError(error), 'error'));
      } else if (isImageFile(file.name)) setZoom(file.url);
      else setOpenFile(file);
    };
    window.addEventListener('click', openLinkedFile);
    return () => window.removeEventListener('click', openLinkedFile);
  }, [chat.request, notify]);
  useEffect(() => {
    const preventZoom = (event: Event) => event.preventDefault();
    ZOOM_GESTURE_EVENTS.forEach(event => document.addEventListener(event, preventZoom, { passive: false }));
    return () => ZOOM_GESTURE_EVENTS.forEach(event => document.removeEventListener(event, preventZoom));
  }, []);
  useEffect(() => {
    let swipe: { id: number; x: number; y: number; horizontal: boolean } | undefined;
    function isSideLayerSurface(target: Element) {
      if (target.closest('[data-app-dialog-backdrop], [data-overlay-backdrop]')) return true;
      const dialog = target.closest('dialog, [data-app-dialog]');
      if (!dialog) return !!target.closest('main[aria-label="Chat"]');
      const label = dialog.getAttribute('aria-label');
      return label === 'Conversation menu' || label === 'Browser' || label === 'Settings' || dialog.getAttribute('data-dialog-variant') === 'page';
    }
    function startSwipe(event: TouchEvent) {
      swipe = undefined;
      const target = event.target;
      if (event.touches.length !== 1 || !(target instanceof Element) || !matchMedia('(max-width: 820px)').matches) return;
      if (target.closest('input, textarea, select, [contenteditable="true"], [data-selectable="true"], [aria-label="Live browser preview"], [popover], [data-swipe-row]') || horizontalScroller(target)) return;
      if (!isSideLayerSurface(target)) return;
      const touch = event.touches[0];
      swipe = { id: touch.identifier, x: touch.clientX, y: touch.clientY, horizontal: false };
    }
    function moveSwipe(event: TouchEvent) {
      if (!swipe) return;
      if (event.touches.length !== 1) { swipe = undefined; return; }
      const touch = [...event.touches].find(touch => touch.identifier === swipe?.id);
      if (!touch) return;
      const dx = Math.abs(touch.clientX - swipe.x);
      const dy = Math.abs(touch.clientY - swipe.y);
      if (!swipe.horizontal) {
        if (Math.max(dx, dy) < SWIPE_AXIS_THRESHOLD) return;
        if (dx <= dy * HORIZONTAL_GESTURE_RATIO) { swipe = undefined; return; }
        swipe.horizontal = true;
      }
      if (event.cancelable) event.preventDefault();
    }
    function finishSwipe(event: TouchEvent) {
      const current = swipe; swipe = undefined;
      if (!current?.horizontal || event.type === 'touchcancel') return;
      const touch = [...event.changedTouches].find(touch => touch.identifier === current.id);
      if (!touch) return;
      const dx = touch.clientX - current.x;
      if (Math.abs(dx) < DRAWER_SWIPE_DISTANCE || document.querySelector('[popover]:popover-open')) return;
      if (dx > 0 && !isDrawer && !panel && !document.querySelector(OPEN_DIALOG_SELECTOR)) showDrawer();
      else if (dx < 0) {
        if (isDrawer) hideDrawer();
        else if (panel === 'settings' || panel === 'browser') closePanel();
      }
    }
    function preventHorizontalNavigation(event: WheelEvent) {
      if (event.ctrlKey || Math.abs(event.deltaX) <= Math.abs(event.deltaY) * HORIZONTAL_GESTURE_RATIO) return;
      const scroller = event.target instanceof Element ? horizontalScroller(event.target) : undefined;
      if (scroller && (event.deltaX < 0 ? scroller.scrollLeft > 0 : scroller.scrollLeft + scroller.clientWidth < scroller.scrollWidth - 1)) return;
      if (event.cancelable) event.preventDefault();
    }
    function horizontalScroller(target: Element) {
      for (let element: Element | null = target; element; element = element.parentElement) {
        if (element.scrollWidth > element.clientWidth + 1 && /^(auto|scroll)$/.test(getComputedStyle(element).overflowX)) return element;
      }
    }
    document.addEventListener('touchstart', startSwipe, { passive: true, capture: true });
    document.addEventListener('touchmove', moveSwipe, { passive: false, capture: true });
    document.addEventListener('touchend', finishSwipe, true);
    document.addEventListener('touchcancel', finishSwipe, true);
    document.addEventListener('wheel', preventHorizontalNavigation, { passive: false, capture: true });
    return () => {
      document.removeEventListener('touchstart', startSwipe, true);
      document.removeEventListener('touchmove', moveSwipe, true);
      document.removeEventListener('touchend', finishSwipe, true);
      document.removeEventListener('touchcancel', finishSwipe, true);
      document.removeEventListener('wheel', preventHorizontalNavigation, true);
    };
  }, [hideDrawer, isDrawer, panel, showDrawer]);
  useEffect(() => {
    const onPop = () => {
      setPanel(panelsByPath[location.pathname]);
      setFilesSessionId(new URLSearchParams(location.search).get('session') ?? undefined);
      setDrawer(false);
      setMenuSession(undefined);
      if (getRouteSessionId() !== chat.sessionId) {
        setStarter(undefined);
        setDraft('');
        setRevision(value => value + 1);
      }
      changeAtBottom(true);
    };
    window.addEventListener('popstate', onPop); return () => window.removeEventListener('popstate', onPop);
  }, [chat.sessionId]);
  useEffect(() => {
    if (!chat.isReady || !('serviceWorker' in navigator)) return;
    function openNotification(event: MessageEvent<unknown>) {
      if (typeof event.data !== 'object' || event.data === null || Reflect.get(event.data, 'type') !== 'open-conversation') return;
      const url = Reflect.get(event.data, 'url');
      if (typeof url !== 'string') return;
      let target: URL;
      try { target = new URL(url, location.origin); } catch { return; }
      const sessionId = target.pathname.slice(3);
      if (target.origin !== location.origin || !target.pathname.startsWith('/c/') || !validSessionId(sessionId)) return;
      if (location.pathname !== target.pathname) history.pushState({}, '', target.pathname);
      setPanel(undefined); setBrowserTarget(undefined); setDrawer(false); setMenuSession(undefined); setRenameTarget(undefined); setDeleteTarget(undefined); setZoom(undefined); setOpenFile(undefined);
      openSession(sessionId);
      event.ports[0]?.postMessage(target.pathname);
    }
    navigator.serviceWorker.addEventListener('message', openNotification);
    return () => navigator.serviceWorker.removeEventListener('message', openNotification);
  }, [chat.isReady, chat.openSession]);
  useLayoutEffect(() => {
    const header = headerRef.current;
    if (!header) return;
    const updateHeight = () => {
      const parent = header.parentElement;
      if (!parent) return;
      const paddingTop = parseFloat(getComputedStyle(header).paddingTop) || 0;
      const inner = Math.max(0, Math.ceil(header.getBoundingClientRect().height - paddingTop));
      parent.style.setProperty('--header-height', `calc(${inner}px + 4px + var(--safe-top))`);
    };
    updateHeight();
    const stopObserving = observeLayout(header, updateHeight);
    window.addEventListener('resize', updateHeight);
    window.addEventListener('orientationchange', updateHeight);
    window.addEventListener('pageshow', updateHeight);
    window.visualViewport?.addEventListener('resize', updateHeight);
    document.fonts?.addEventListener('loadingdone', updateHeight);
    return () => {
      stopObserving();
      window.removeEventListener('resize', updateHeight);
      window.removeEventListener('orientationchange', updateHeight);
      window.removeEventListener('pageshow', updateHeight);
      window.visualViewport?.removeEventListener('resize', updateHeight);
      document.fonts?.removeEventListener('loadingdone', updateHeight);
    };
  }, []);
  useLayoutEffect(() => {
    const hasWorkspace = workspaceState?.sessionId === chat.sessionId && !!workspaceState && (workspaceState.agents.length > 0 || workspaceState.todos.length > 0 || workspaceState.outputs.length > 0 || !!workspaceState.summary);
    const hasSuspension = workspaceState?.sessionId === chat.sessionId && !!workspaceState?.suspension;
    viewportRef.current?.style.setProperty('--workspace-height', `${(hasWorkspace ? 44 : 0) + (hasSuspension ? 44 : 0)}px`);
  }, [workspaceState, chat.sessionId]);
  useEffect(() => {
    const viewport = window.visualViewport;
    if (!viewport) return;
    let expandedHeight = window.innerHeight;
    let viewportWidth = window.innerWidth;
    let frame = 0;
    let settleTimers: number[] = [];
    const resize = () => {
      const root = viewportRef.current;
      if (!root) return;
      const hasDraftFocus = document.activeElement?.matches('textarea, input:not([type="checkbox"]):not([type="button"]), [contenteditable="true"]');
      const layoutHeight = Math.max(window.innerHeight, document.documentElement.clientHeight);
      if (window.innerWidth !== viewportWidth) { expandedHeight = layoutHeight; viewportWidth = window.innerWidth; }
      else expandedHeight = Math.max(expandedHeight, layoutHeight);
      const isKeyboardVisible = !!hasDraftFocus && matchMedia('(pointer: coarse)').matches && expandedHeight - viewport.height > 150;
      setKeyboardOpen(isKeyboardVisible);
      if (isKeyboardVisible) {
        // interactive-widget=resizes-content already shrinks the layout. Using only
        // visualViewport.height then leaves a dead band above the keyboard. When the
        // layout has not been panned (offsetTop ~ 0) and still ends below the visual
        // viewport, fill to the layout bottom. Otherwise pin to the visual viewport.
        const top = viewport.offsetTop;
        const layoutBottom = window.innerHeight;
        const vvBottom = top + viewport.height;
        const fillLayout = top <= 0 && layoutBottom > vvBottom + 1;
        root.style.top = `${top}px`;
        root.style.height = `${fillLayout ? layoutBottom - top : viewport.height}px`;
      } else {
        root.style.removeProperty('height');
        root.style.removeProperty('top');
      }
      root.style.setProperty('--keyboard-tools-display', isKeyboardVisible ? 'flex' : 'none');
      if (isKeyboardVisible) root.style.setProperty('--composer-bottom-padding', '6px');
      else root.style.removeProperty('--composer-bottom-padding');
    };
    const scheduleResize = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(resize);
      settleTimers.forEach(window.clearTimeout);
      settleTimers = [100, 350].map(delay => window.setTimeout(resize, delay));
    };
    const onVisibilityChange = () => { if (document.visibilityState === 'visible') scheduleResize(); };
    resize(); viewport.addEventListener('resize', scheduleResize); viewport.addEventListener('scroll', scheduleResize);
    window.addEventListener('resize', scheduleResize); window.addEventListener('orientationchange', scheduleResize);
    window.addEventListener('focus', scheduleResize); window.addEventListener('pageshow', scheduleResize);
    document.addEventListener('focusin', scheduleResize); document.addEventListener('focusout', scheduleResize); document.addEventListener('input', scheduleResize);
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      cancelAnimationFrame(frame); settleTimers.forEach(window.clearTimeout);
      viewport.removeEventListener('resize', scheduleResize); viewport.removeEventListener('scroll', scheduleResize);
      window.removeEventListener('resize', scheduleResize); window.removeEventListener('orientationchange', scheduleResize);
      window.removeEventListener('focus', scheduleResize); window.removeEventListener('pageshow', scheduleResize);
      document.removeEventListener('focusin', scheduleResize); document.removeEventListener('focusout', scheduleResize); document.removeEventListener('input', scheduleResize);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, []);
  useEffect(() => {
    let frame = 0;
    const returnToLatest = () => {
      if (document.visibilityState === 'hidden') return;
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => listRef.current?.scrollToIndex(latestMessage));
    };
    const onWindowFocus = () => { if (matchMedia('(pointer: fine)').matches) returnToLatest(); };
    document.addEventListener('visibilitychange', returnToLatest);
    window.addEventListener('focus', onWindowFocus);
    window.addEventListener('pageshow', returnToLatest);
    return () => { cancelAnimationFrame(frame); document.removeEventListener('visibilitychange', returnToLatest); window.removeEventListener('focus', onWindowFocus); window.removeEventListener('pageshow', returnToLatest); };
  }, []);

  const macStatus = <span role="status" {...stylex.props(styles.drawerMacStatus)}><span aria-hidden="true" {...stylex.props(styles.drawerMacDot, chat.isConnected && styles.drawerMacDotOn)} />{chat.isConnected ? 'Mac' : 'Mac offline'}</span>;

  return <MotionConfig reducedMotion="user"><div ref={viewportRef} {...stylex.props(styles.app)}><DialogBackdropReset />
    <div {...stylex.props(styles.desktopSidebar)}><Sidebar chat={chat} onNew={newChat} onNewIncognito={newIncognitoChat} onNewProjectChat={newProjectChat} onOpen={openSession} onSettings={() => openPanel('settings')} onBrowser={() => openPanel('browser')} onMenu={setMenuSession} /></div>
    <main aria-label="Chat" data-chat-main="" data-trail-home={trailHome ? true : undefined} data-chat-view={hasConversation ? 'conversation' : 'start'} {...stylex.props(styles.main)}>
      <div className="sr-only" role="status" aria-atomic="true">{announcement}</div>
      <header ref={headerRef} id="header" {...stylex.props(styles.header, hasSessionMenu && styles.conversationHeader)}>
        {mobileHome ? <>
          <button type="button" className="mac-pill" aria-label="Open conversations" title={connected ? 'Mac connected' : 'Mac offline'} aria-haspopup="dialog" aria-expanded={isDrawer} onClick={showDrawer}>{trailHome ? <PanelLeft size={18} strokeWidth={ICON_STROKE} aria-hidden="true" /> : <><svg width={15} height={15} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" aria-hidden="true"><line x1="4" y1="8" x2="20" y2="8" /><line x1="4" y1="16" x2="16" y2="16" /></svg><span>Chats</span></>}<i data-connected={!!connected} title={connected ? 'Mac connected' : 'Mac offline'} /><span className="sr-only">{connected ? ' · Connected' : ' · Offline'}</span></button>
          <div className="home-segment" role="group" aria-label="Scope">
            {(['Work', 'Personal'] as const).map(set => <button key={set} type="button" aria-pressed={set === playbookSet} onClick={() => chooseSet(set)}>{set}</button>)}
          </div>
          {trailHome && runOptions?.mode !== 'incognito' ? (
            <button type="button" className="trail-add" aria-label="Add to today" disabled={!chat.isReady || chat.isOpening} onClick={() => window.dispatchEvent(new Event('trail-add'))}><Plus size={19} strokeWidth={ICON_STROKE} aria-hidden="true" /></button>
          ) : <button type="button" className="incognito-toggle" aria-label="Incognito" aria-pressed={runOptions?.mode === 'incognito'} onClick={() => setRunOptions(current => ({ ...current, mode: current?.mode === 'incognito' ? 'default' : 'incognito' }))}><EyeOff size={15} strokeWidth={1.7} aria-hidden="true" /><span>Incognito</span></button>}
        </> : <>
        <div {...stylex.props(styles.headerSide)}><span {...stylex.props(styles.mobileMenu)}><IconButton label="Open conversations" aria-haspopup="dialog" aria-expanded={isDrawer} onClick={showDrawer}><PanelLeft size={20} strokeWidth={ICON_STROKE} aria-hidden="true" /></IconButton></span></div>
        <div {...stylex.props(styles.heading)}>
          {hasSessionMenu && <>
            <h1 className="sr-only">{sessionTitle}</h1>
            <button type="button" title={SESSION_MENU_LABEL} aria-label={isPhone ? `${sessionTitle}, ${headerStatus || modelLabel(modelSelection)}, ${SESSION_MENU_LABEL}` : SESSION_MENU_LABEL} aria-haspopup="menu" aria-expanded={menuSession?.id === chat.sessionId} disabled={!chat.isReady || chat.isOpening} {...stylex.props(styles.titleButton, isPhone ? styles.phoneTitleButton : styles.sessionButton)} onClick={event => {
              if (menuSession) setMenuSession(undefined);
              else if (chat.sessionId) setMenuSession({ id: chat.sessionId, title: sessionTitle, anchor: event.currentTarget });
            }}>{isPhone ? <>
              <span {...stylex.props(styles.title, styles.displayTitle)}>{sessionTitle}</span>
              <span {...stylex.props(styles.titleMeta)}><span {...stylex.props(styles.metaText)}>{headerStatus || modelLabel(modelSelection)}</span><ChevronDown size={12} strokeWidth={ICON_STROKE} aria-hidden="true" {...stylex.props(styles.titleChevron)} /></span>
            </> : <span {...stylex.props(styles.title)}>{headerStatus || sessionTitle}</span>}</button>
          </>}
          {!(hasSessionMenu && isPhone) && <button type="button" aria-label={'Model, ' + modelLabel(modelSelection)} aria-haspopup="dialog" aria-expanded={isChoosingModel} disabled={!!chat.authError} {...stylex.props(styles.titleButton, hasSessionMenu ? styles.modelSubtitle : styles.homeModel)} onClick={chooseModel}>
            <span {...stylex.props(hasSessionMenu ? styles.subtitle : styles.title)}>{hasSessionMenu ? modelLabel(modelSelection) : modelName(modelSelection) ?? 'Aside'}</span>
            <ChevronDown size={12} strokeWidth={ICON_STROKE} aria-hidden="true" {...stylex.props(styles.titleChevron)} />
          </button>}
          {!hasSessionMenu && headerStatus && <span {...stylex.props(styles.subtitle)}>{headerStatus}</span>}
        </div>
        <div {...stylex.props(styles.headerSide, styles.headerActions)}>{isPhone && <IconButton label="Open browser" aria-haspopup="dialog" onClick={() => openPanel('browser')}><BrowserIcon size={20} /></IconButton>}<IconButton label="New chat" isGlass={!isPhone} onClick={newChat}><SquarePen size={19} strokeWidth={ICON_STROKE} aria-hidden="true" /></IconButton></div>
        </>}
      </header>
      {chat.authError && <div role="alert" {...stylex.props(styles.notice)}><span>Connect to load your conversations.</span><button {...stylex.props(styles.noticeAction)} onClick={() => openPanel('settings')}>Settings</button></div>}
      {isOffline && <div role="status" {...stylex.props(styles.offline)}><WifiOff size={16} strokeWidth={ICON_STROKE} aria-hidden="true" {...stylex.props(styles.offlineIcon)} /><span>Mac disconnected. Reconnecting…</span><motion.span aria-hidden="true" {...stylex.props(styles.connectionSpinner)} animate={shouldReduceMotion ? undefined : { rotate: 360 }} transition={{ duration: .8, repeat: Infinity, ease: 'linear' }} /></div>}
      <div {...stylex.props(styles.scrollRegion)}>
        {chat.isOpening || !chat.isReady ? <ConversationLoading /> : hasConversation ? <Suspense fallback={<ConversationLoading />}><Messages modelCatalog={modelSelection.items} userPhoto={userPhoto} selectedModel={modelSelection.current} key={chat.sessionId} chat={chat} listRef={listRef} onAtBottomChange={changeAtBottom} notify={notify} onZoom={setZoom} onOpenSession={openSession} onComposeContext={composeContext} onPrefill={prefill} onAskSidechat={askSidechat} agentIds={workspaceState?.sessionId === chat.sessionId ? workspaceState?.agents.map(agent => agent.id) : undefined} /></Suspense> : mobileHome ? <div className="command-home" data-notice={!!chat.authError || isOffline}>
          <V5Home
            set={playbookSet}
            sessions={chat.authError ? [] : chat.sessions}
            canFetch={chat.isReady && !chat.authError}
            request={chat.request}
            openSession={id => {
              if (composerRef.current?.canLeaveDraft()) openSession(id);
            }}
            onStart={(prompt, onStarted, inspiration) => { void composerRef.current?.startTask(prompt, onStarted, inspiration); }}
            onWorkAway={onWorkAway}
            openKey={homeOpens}
            onChoose={card => setStarter({ ...card, id: Date.now() })}
          />
        </div> : <div {...stylex.props(styles.empty)}><div {...stylex.props(styles.emptyCopy)}><img className="saul-portrait" src={portraitUrl} alt="" width={448} height={448} /><h1 {...stylex.props(styles.emptyTitle)}>What can I help with?</h1><p {...stylex.props(styles.emptySubtitle)}>Tell me what you want me to get done.</p></div>{!chat.authError && <DesktopStarterCards sessions={chat.sessions} onChoose={card => setStarter({ ...card, id: Date.now() })} />}</div>}
        <AnimatePresence>{canJump && !chat.isOpening && <motion.button key="jump" aria-label="Scroll to latest message" {...stylex.props(styles.jump, ui.glass)} initial={{ opacity: 0, scale: .86, y: 8 }} animate={{ opacity: 1, scale: 1, y: 0 }} exit={{ opacity: 0, scale: .9, y: 6 }} transition={{ duration: .16 }} whileTap={{ scale: .9 }} onClick={() => listRef.current?.scrollToIndex(latestMessage)}><ArrowDown size={19} strokeWidth={ICON_STROKE} /></motion.button>}</AnimatePresence>
        {!isPhone && chat.sessionId && chat.isReady && !chat.isOpening && !chat.authError && <BrowserLive key={chat.sessionId} sessionId={chat.sessionId} request={chat.request} isBrowserOpen={panel === 'browser'} isVisible={!panel && !isDrawer && !menuSession && !deleteTarget && !zoom} onOpen={targetId => openPanel('browser', targetId)} />}
      </div>
      {chat.isReady && !chat.isOpening && !chat.authError && <SessionWorkspace chat={chat} notify={notify} onOpenSession={openSession} onOutputs={() => openPanel('files')} onStateChange={setWorkspaceState} />}
      <Composer ref={composerRef} trailHome={trailHome} onChooseModel={chooseModel} runOptions={runOptions} projectName={projectName} chat={chat} modelSelection={modelSelection} starter={starter} onBrowser={() => openPanel('browser')} draft={draft} setDraft={setDraft} revision={revision} notify={notify} textSize={textSize} uiFont={appearance.uiFont} isKeyboardOpen={isKeyboardOpen} onNewChat={newChat} onConfirmClear={() => setClearConfirm(true)} />
    </main>
    <TabContext.Provider value={isPhone && (isDrawer || panel === 'browser' || panel === 'settings') ? dock : undefined}><AnimatePresence>{isDrawer && <Drawer key="drawer" instantRef={drawerInstantRef} onClose={hideDrawer}><Sidebar chat={chat} isDrawer homeScope={playbookSetToScope(playbookSet)} onClose={hideDrawer} onNew={newChat} onNewIncognito={newIncognitoChat} onNewProjectChat={newProjectChat} onOpen={openSession} onSettings={() => openPanel('settings')} onBrowser={() => openPanel('browser')} onMenu={setMenuSession} onDelete={setDeleteTarget} /></Drawer>}</AnimatePresence>
    <AnimatePresence>{panel === 'settings' ? <Dialog key="settings" title="Settings" headerMeta={macStatus} onClose={closePanel}><Settings userPhoto={userPhoto} onUserPhotoChange={setUserPhoto} chat={chat} notifications={notifications} notify={notify} isDarkMode={theme === 'dark'} themeMode={themeMode} onThemeModeChange={changeThemeMode} appearance={appearance} onAppearanceChange={changeAppearance} textSize={textSize} onTextSizeChange={changeTextSize} onWorkspace={() => openPanel('workspace')} /></Dialog> : panel === 'browser' ? <Sheet key={`browser:${chat.sessionId ?? "new"}:${browserTarget ?? "all"}`} title="Browser" isWide onClose={closePanel}><BrowserPanel onCountChange={setBrowserCount} headerMeta={macStatus} initialTargetId={browserTarget} sessionId={chat.sessionId} request={chat.request} notify={notify} onClose={closePanel} onStart={prompt => { closePanel();  if (!chat.sessionId) newChat(); setDraft(prompt); }} /></Sheet> : panel === 'workspace' ? <Suspense key="workspace" fallback={<Dialog title="Workspace & preferences" onClose={closePanel}><DialogDescription>Loading workspace…</DialogDescription></Dialog>}><Workspace chat={chat} notify={notify} onClose={closePanel} onOpenSession={id => { closePanel(); openSession(id); }} onNewProjectChat={projectId => { closePanel(); newChat(); setRunOptions({ projectId }); }} /></Suspense> : panel === 'files' && effectiveFilesSessionId ? <Suspense key={effectiveFilesSessionId} fallback={<Dialog title="Files & outputs" onClose={closePanel}><DialogDescription>Loading files…</DialogDescription></Dialog>}><Artifacts sessionId={effectiveFilesSessionId} request={chat.request} notify={notify} onZoom={setZoom} onClose={closePanel} /></Suspense> : undefined}</AnimatePresence>
    </TabContext.Provider>
    {menuSession && !chat.authError && <SessionMenu key={menuSession.id} target={menuSession} chat={chat} onClose={() => setMenuSession(undefined)} notify={notify} onRename={setRenameTarget} onDelete={setDeleteTarget} onFiles={id => openPanel('files', id)} onModel={menuSession.id === chat.sessionId ? chooseModel : undefined} />}
    <AnimatePresence>{isChoosingModel && <ModelSheet selection={modelSelection} disabled={!chat.isReady || chat.isOpening || chat.isSending || !!chat.authError} isRunning={chat.isRunning} onClose={() => setChoosingModel(false)} />}</AnimatePresence>
    {sidechat && sidechat.parentId === chat.sessionId && <Suspense fallback={null}><SideChatSplit key={sidechat.parentId} parentId={sidechat.parentId} title={sidechat.title} quote={sidechat.quote} returnFocus={sidechat.returnFocus} request={chat.request} refreshSessions={chat.refreshSessions} notify={notify} onZoom={setZoom} onClose={() => setSidechat(undefined)} onOpenFullThread={id => { setSidechat(undefined); openSession(id); }} onInsertDraft={insertSidechatDraft} /></Suspense>}
    <AnimatePresence>{renameTarget && <RenameConversation key={renameTarget.id} session={renameTarget} chat={chat} onClose={() => setRenameTarget(undefined)} />}</AnimatePresence>
    <AnimatePresence>{clearConfirm && <Dialog key="clear-chat" title="Clear chat?" initialFocus={() => document.querySelector<HTMLElement>('[data-app-dialog] button[data-cancel]')} onClose={() => { if (!isClearing) setClearConfirm(false); }}><DialogDescription>This will permanently delete all messages in this chat.</DialogDescription><DialogActions><Button data-cancel="" disabled={isClearing} onClick={() => setClearConfirm(false)}>Cancel</Button><Button variant="danger" disabled={isClearing} onClick={() => { void clearChatMessages(); }}>{isClearing ? 'Clearing…' : 'Clear'}</Button></DialogActions></Dialog>}</AnimatePresence>
    <AnimatePresence>{deleteTarget && <Dialog key={deleteTarget.id} title={DELETE_CONVERSATION_TITLE} initialFocus={() => document.querySelector<HTMLElement>('[data-app-dialog] button[data-cancel]')} onClose={() => setDeleteTarget(undefined)}><p {...stylex.props(styles.deleteTitle)}>{deleteTarget.title}</p><DialogDescription>This also deletes the original conversation and its files in Aside. This cannot be undone.</DialogDescription><DialogActions><Button data-cancel="" onClick={() => setDeleteTarget(undefined)}>Cancel</Button><Button variant="danger" onClick={() => { setDeleteTarget(undefined); setDrawer(false); void chat.deleteSession(deleteTarget.id); }}>Delete</Button></DialogActions></Dialog>}</AnimatePresence>
    <AnimatePresence>{zoom && <ImagePreview key={zoom} src={zoom} onClose={closeViewer} />}</AnimatePresence>
    <AnimatePresence>{openFile && <FileViewer key={openFile.url} file={openFile} request={chat.request} notify={notify} onClose={closeViewer} />}</AnimatePresence>
    <ToastStack toasts={toasts} onDismiss={dismissToast} />
  </div></MotionConfig>;
}

function ConversationLoading() {
  const shouldReduceMotion = useReducedMotion();
  return <div role="region" aria-label="Conversation" aria-busy="true" {...stylex.props(styles.conversationLoading)}>
    <span className="sr-only" role="status">Loading messages…</span>
    <motion.div aria-hidden="true" {...stylex.props(styles.messageSkeleton)} animate={shouldReduceMotion ? undefined : { opacity: [.45, .8, .45] }} transition={{ duration: 1.5, repeat: Infinity, ease: 'easeInOut' }}>
      {[88, 72, 48].map(width => <div key={width} style={{ width: `${width}%` }} {...stylex.props(styles.skeletonLine)} />)}
    </motion.div>
  </div>;
}

function ToastStack({ toasts, onDismiss }: { toasts: Toast[]; onDismiss: (id: string) => void }) {
  const returnFocusRef = useRef<HTMLElement | null>(null);
  const shouldReduceMotion = useReducedMotion();
  const visibleToasts = toasts.slice(-TOAST_STACK_LIMIT);
  const [portalTarget, setPortalTarget] = useState<HTMLElement>(() => document.body);
  useLayoutEffect(() => {
    const updateTarget = () => setPortalTarget([...document.querySelectorAll<HTMLElement>(OPEN_DIALOG_SELECTOR)].at(-1) ?? document.body);
    updateTarget();
    const observer = new MutationObserver(updateTarget);
    observer.observe(document.body, { attributes: true, attributeFilter: ['open', 'data-open'], childList: true, subtree: true });
    return () => observer.disconnect();
  }, []);
  const dismissNotification = useCallback((id: string) => {
    const activeElement = document.activeElement;
    if (activeElement instanceof HTMLElement && activeElement.closest('[data-toast-id]')?.getAttribute('data-toast-id') === id) {
      const previous = returnFocusRef.current;
      if (previous?.isConnected && !previous.matches(':disabled') && previous.getClientRects().length) previous.focus({ preventScroll: true });
      else { const dialog = activeElement.closest<HTMLElement>('dialog, [data-app-dialog]'); if (dialog instanceof HTMLDialogElement) focusDialogSurface(dialog); else if (dialog) dialog.focus({ preventScroll: true }); else document.querySelector<HTMLButtonElement>('button[aria-label="New chat"]')?.focus({ preventScroll: true }); }
    }
    onDismiss(id);
  }, [onDismiss]);
  useEffect(() => {
    const overflowCount = Math.max(0, toasts.length - TOAST_STACK_LIMIT);
    toasts.slice(0, overflowCount).forEach(toast => dismissNotification(toast.id));
    const timers = toasts.slice(overflowCount).map(toast => {
      const duration = toast.tone === 'error' ? TOAST_ERROR_DURATION : TOAST_DURATION;
      return window.setTimeout(() => dismissNotification(toast.id), Math.max(0, toast.createdAt + duration - Date.now()));
    });
    return () => timers.forEach(window.clearTimeout);
  }, [toasts, dismissNotification]);
  return createPortal(<div data-toast-stack="" onFocusCapture={event => { if (!event.currentTarget.contains(event.relatedTarget) && event.relatedTarget instanceof HTMLElement) returnFocusRef.current = event.relatedTarget; }} {...stylex.props(styles.toasts)}><AnimatePresence initial={false}>{visibleToasts.map((toast, index) => {
    const depth = visibleToasts.length - index - 1;
    return <motion.div key={toast.id} data-toast-id={toast.id} {...stylex.props(styles.toast)} style={{ zIndex: index + 1 }} initial={shouldReduceMotion ? { opacity: 0 } : TOAST_HIDDEN} animate={{ opacity: 1, y: depth * 8, scale: 1 - depth * .04 }} exit={shouldReduceMotion ? { opacity: 0 } : TOAST_HIDDEN} transition={{ type: 'tween', duration: shouldReduceMotion ? .12 : .28, ease: [0.22, 1, 0.36, 1] }}><span aria-hidden="true" {...stylex.props(styles.toastIcon)}>{toast.tone === 'error' ? <CircleAlert size={18} strokeWidth={ICON_STROKE} /> : <Check size={18} strokeWidth={ICON_STROKE} />}</span><span role={toast.tone === 'error' ? 'alert' : 'status'} {...stylex.props(styles.toastMessage)}>{toast.message}</span><motion.button type="button" {...stylex.props(styles.toastClose)} style={{ pointerEvents: depth ? 'none' : 'auto' }} tabIndex={depth ? -1 : 0} whileTap={{ scale: .86 }} aria-label="Dismiss notification" onClick={() => dismissNotification(toast.id)}><X size={16} /></motion.button></motion.div>;
  })}</AnimatePresence></div>, portalTarget);
}

function Drawer({ children, onClose, instantRef }: { children: React.ReactNode; onClose: () => void; instantRef: { current: boolean } }) {
  const [isInstantOpen] = useState(() => instantRef.current);
  const ref = useRef<HTMLDialogElement>(null);
  const returnFocusRef = useRef<HTMLElement | null>(null); const closeRequestedRef = useRef(false); const shouldReduceMotion = useReducedMotion(); const [isPresent, safeToRemove] = usePresence();
  useEffect(() => { if (isPresent || !safeToRemove) return; const timer = window.setTimeout(safeToRemove, instantRef.current ? 0 : shouldReduceMotion ? 120 : 240); return () => window.clearTimeout(timer); }, [isPresent, safeToRemove, shouldReduceMotion, instantRef]);
  const isInstant = isPresent ? isInstantOpen : instantRef.current;
  useLayoutEffect(() => {
    const dialog = ref.current; returnFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    return () => { if (dialog?.open) dialog.close(); requestAnimationFrame(() => { if (!document.querySelector(OPEN_DIALOG_SELECTOR)) resolveDialogReturnFocus(returnFocusRef.current, 'Conversation menu')?.focus({ preventScroll: true }); }); };
  }, []);
  useLayoutEffect(() => {
    const dialog = ref.current;
    if (!isPresent) { dialog?.close(); return; }
    closeRequestedRef.current = false;
    if (dialog && !dialog.open) { dialog.showModal(); focusDialogSurface(dialog); }
  }, [isPresent]);
  function requestClose() { if (!isPresent || closeRequestedRef.current) return; closeRequestedRef.current = true; onClose(); }
  return <motion.dialog ref={ref} tabIndex={-1} data-motion-overlay="" style={{ pointerEvents: isPresent ? 'auto' : 'none' }} aria-label="Conversation menu" {...stylex.props(styles.drawer)} onKeyDown={trapDialogFocus} onCancel={event => { event.preventDefault(); requestClose(); }}>
    <motion.button type="button" tabIndex={-1} data-overlay-backdrop="" aria-label="Close conversation menu" {...stylex.props(styles.drawerBackdrop)} initial={{ opacity: 0 }} animate={{ opacity: isPresent ? 1 : 0 }} transition={{ duration: shouldReduceMotion ? .1 : .2 }} onClick={requestClose} />
    <motion.div data-dialog-surface="" {...stylex.props(styles.drawerContent)} initial={isInstantOpen ? false : shouldReduceMotion ? { opacity: 0 } : { x: '-100%' }} animate={isPresent ? shouldReduceMotion ? { opacity: 1 } : { x: 0 } : isInstant ? { opacity: 1 } : shouldReduceMotion ? { opacity: 0 } : { x: '-100%' }} transition={isInstant ? { duration: 0 } : shouldReduceMotion ? { duration: .12 } : { duration: .22, ease: [0.22, 1, 0.36, 1] }}>{children}</motion.div>
  </motion.dialog>;
}

const styles = stylex.create({
  app: { display: 'flex', width: '100%', height: '100dvh', overflow: 'hidden', position: 'fixed', top: 0, left: 0, color: tokens.text, backgroundColor: tokens.canvas },
  desktopSidebar: { width: 288, flexShrink: 0, height: '100%', borderRightWidth: 1, borderRightStyle: 'solid', borderRightColor: tokens.border, '@media (max-width: 820px)': { display: 'none' } },
  main: { display: 'flex', flexDirection: 'column', position: 'relative', height: '100%', minHeight: 0, minWidth: 0, flex: 1 },
  header: { position: 'absolute', top: 0, left: 0, width: '100%', display: 'grid', gridTemplateColumns: 'minmax(96px, 1fr) minmax(0, auto) minmax(96px, 1fr)', alignItems: 'center', gap: 4, minHeight: 'calc(52px + var(--safe-top))', padding: 'calc(4px + var(--safe-top)) max(10px, var(--safe-right)) 4px max(10px, var(--safe-left))', backgroundColor: 'var(--header-bg, var(--canvas))', backdropFilter: 'var(--header-blur, blur(14px))', WebkitBackdropFilter: 'var(--header-blur, blur(14px))', borderBottomWidth: 1, borderBottomStyle: 'solid', borderBottomColor: 'var(--header-border, var(--border))', zIndex: 3 },
  conversationHeader: { '@media (max-width: 420px)': { gridTemplateColumns: '44px minmax(0, 1fr) auto' } },
  headerSide: { display: 'flex', alignItems: 'center', minWidth: 0 },
  heading: { display: 'flex', flexDirection: 'column', alignItems: 'center', minWidth: 0 },
  headerActions: { justifyContent: 'flex-end', gap: 4 },
  titleButton: { display: 'flex', alignItems: 'center', gap: 4, maxWidth: '100%', minWidth: 0, minHeight: 44, padding: '0 8px', borderWidth: 0, borderRadius: 12, backgroundColor: { default: 'transparent', ':hover': tokens.hover }, color: tokens.text, fontFamily: tokens.font },
  titleChevron: { color: tokens.muted, flexShrink: 0 },
  homeModel: { borderRadius: 999 },
  sessionButton: { alignItems: 'flex-end', paddingBottom: 2 },
  modelSubtitle: { alignItems: 'flex-start', paddingTop: 2 },
  phoneTitleButton: { flexDirection: 'column', justifyContent: 'center', gap: 0 },
  displayTitle: { fontFamily: tokens.fontDisplay, fontSize: '1.45rem', fontWeight: 400, letterSpacing: '-.025em', lineHeight: 1.1 },
  titleMeta: { display: 'flex', alignItems: 'center', gap: 4, maxWidth: '100%', minWidth: 0 },
  metaText: { color: tokens.muted, fontSize: '.75rem', lineHeight: 1.2, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', minWidth: 0 },
  title: { margin: 0, maxWidth: '100%', fontSize: '1.0625rem', fontWeight: 650, letterSpacing: '-.2px', lineHeight: 1.3, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' },
  mobileMenu: { display: 'none', '@media (max-width: 820px)': { display: 'inline-flex' } },
  subtitle: { color: tokens.muted, fontSize: '.75rem', lineHeight: 1.2, marginTop: 1, paddingBottom: 2, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', maxWidth: '100%' },
  scrollRegion: { position: 'relative', flex: 1, minHeight: 0, minWidth: 0 },
  empty: { display: 'flex', flexDirection: 'column', height: '100%', flex: 1, alignItems: 'stretch', overflowY: 'auto', gap: 6, padding: 'var(--header-height) max(12px, env(safe-area-inset-right)) calc(var(--composer-height) + 2px) max(12px, env(safe-area-inset-left))', textAlign: 'center' },
  emptyCopy: { flex: '1 0 auto', display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 8, padding: '12px 0' },
  emptyTitle: { margin: 0, fontSize: 'clamp(1.25rem, 5vw, 1.625rem)', fontWeight: 650, lineHeight: 1.15, letterSpacing: '-.035em' },
  emptySubtitle: { margin: 0, maxWidth: '26ch', color: tokens.muted, fontSize: '1rem', lineHeight: 1.4 },
  starters: { display: 'flex', flexWrap: 'nowrap', justifyContent: 'center', columnGap: 5, maxWidth: 768, width: '100%', margin: '0 auto' },
  starter: { display: 'grid', alignItems: 'center', minWidth: 44, minHeight: 44, maxWidth: '100%', padding: 0, borderWidth: 0, backgroundColor: 'transparent', color: tokens.muted, fontSize: '.8125rem' },
  pill: { display: 'block', overflow: 'hidden', textOverflow: 'ellipsis', padding: '5px 10px', borderRadius: 999, borderWidth: 1, borderStyle: 'solid', borderColor: 'var(--starter-border, var(--control-border))', backgroundColor: { default: 'var(--starter-bg, transparent)', ':hover': tokens.hover }, whiteSpace: 'nowrap' },
  conversationLoading: { display: 'flex', height: '100%', alignItems: 'flex-end', padding: '20px max(20px, env(safe-area-inset-right)) calc(var(--composer-height) + 28px) max(20px, env(safe-area-inset-left))', minWidth: 0 },
  messageSkeleton: { display: 'flex', flexDirection: 'column', gap: 12, width: '100%', maxWidth: 736, margin: '0 auto' },
  skeletonLine: { height: 12, borderRadius: 6, backgroundColor: tokens.bubble },
  jump: { position: 'absolute', right: 'max(16px, env(safe-area-inset-right))', bottom: 'calc(var(--composer-height) + var(--workspace-height, 0px) + 12px)', width: 44, height: 44, zIndex: 2, borderRadius: '50%', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, backgroundColor: tokens.canvas, color: tokens.text, display: 'flex', alignItems: 'center', justifyContent: 'center', boxShadow: '0 2px 6px rgb(0 0 0 / .06)' },
  notice: { display: 'flex', position: 'absolute', top: 'var(--header-height)', right: 16, left: 16, zIndex: 3, alignItems: 'center', justifyContent: 'space-between', gap: 10, margin: 0, padding: '10px 14px', borderRadius: 14, backgroundColor: tokens.surface, fontSize: '0.8125rem', lineHeight: 1.5, flexShrink: 0 },
  noticeAction: { backgroundColor: 'transparent', color: tokens.text, borderWidth: 0, minHeight: 32, fontSize: '0.8125rem', textDecoration: 'underline' },
  offline: { display: 'flex', position: 'absolute', top: 'var(--header-height)', left: 0, right: 0, zIndex: 3, alignItems: 'center', gap: 8, minHeight: 44, padding: '0 max(16px, env(safe-area-inset-right)) 0 max(16px, env(safe-area-inset-left))', backgroundColor: tokens.surface, color: tokens.text, borderBottomWidth: 1, borderBottomStyle: 'solid', borderBottomColor: tokens.border, fontSize: '.875rem' },
  offlineIcon: { flexShrink: 0 },
  connectionSpinner: { display: 'block', marginLeft: 'auto', width: 14, height: 14, flexShrink: 0, borderRadius: '50%', borderWidth: 2, borderStyle: 'solid', borderColor: tokens.muted, borderTopColor: 'transparent' },
  drawer: { display: 'block', position: 'fixed', inset: 0, padding: 0, margin: 0, borderWidth: 0, backgroundColor: 'transparent', width: '100%', height: '100dvh', maxWidth: '100%', maxHeight: '100%', overflow: 'hidden' },
  drawerBackdrop: { position: 'absolute', inset: 0, width: '100%', height: '100%', padding: 0, borderWidth: 0, backgroundColor: 'var(--drawer-scrim)' },
  drawerContent: { position: 'relative', zIndex: 1, width: 'min(84vw, 340px)', height: '100%', borderRightWidth: 1, borderRightStyle: 'solid', borderRightColor: tokens.controlBorder, backgroundColor: tokens.sidebar, boxShadow: '12px 0 40px rgb(0 0 0 / .45)' },
  drawerMacStatus: { display: 'flex', alignItems: 'center', gap: 6, padding: '5px 10px', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.controlBorder, borderRadius: 999, color: tokens.muted, fontSize: '.75rem', flexShrink: 0 },
  drawerMacDot: { width: 7, height: 7, borderRadius: '50%', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.muted },
  drawerMacDotOn: { backgroundColor: 'var(--quiet-green)', borderColor: 'transparent' },
  deleteTitle: { fontSize: '1rem', fontWeight: 550, lineHeight: 1.5, overflowWrap: 'anywhere' },
  toasts: { position: 'fixed', top: 'calc(env(safe-area-inset-top) + 72px)', right: 16, left: 16, bottom: 'auto', margin: 0, width: 'auto', height: 'auto', borderWidth: 0, padding: 0, overflow: 'visible', backgroundColor: 'transparent', display: 'grid', justifyItems: 'center', zIndex: 10, pointerEvents: 'none' },
  toast: { gridArea: '1 / 1', transformOrigin: 'top center', display: 'flex', alignItems: 'center', gap: 10, padding: '10px 12px 10px 16px', minHeight: 48, width: '100%', maxWidth: 440, boxSizing: 'border-box', backgroundColor: tokens.text, color: tokens.canvas, borderRadius: 18, boxShadow: '0 4px 20px rgb(0 0 0 / .14)', pointerEvents: 'none' },
  toastMessage: { flex: 1, fontSize: '0.8125rem', lineHeight: 1.45, overflowWrap: 'anywhere', minWidth: 0, display: '-webkit-box', WebkitBoxOrient: 'vertical', WebkitLineClamp: 3, overflow: 'hidden' },
  toastIcon: { display: 'flex', flexShrink: 0 },
  toastClose: { backgroundColor: 'transparent', color: 'inherit', borderWidth: 0, display: 'flex', alignItems: 'center', justifyContent: 'center', width: 44, height: 44, flexShrink: 0, pointerEvents: 'auto' },
});
