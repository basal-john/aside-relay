import { Children, createContext, forwardRef, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { HTMLAttributes, ReactNode, RefObject } from 'react';
import { Virtuoso } from 'react-virtuoso';
import type { VirtuosoHandle } from 'react-virtuoso';
import * as stylex from '@stylexjs/stylex';
import ReactMarkdown from 'react-markdown';
import { fromMarkdown } from 'mdast-util-from-markdown';
import type { Nodes } from 'mdast';
import type { Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import rehypeHighlight from 'rehype-highlight';
import { Copy, Check, Code2, FileText, ChevronDown } from 'lucide-react';
import { motion, useReducedMotion } from 'motion/react';
import type { AvailableModel, ChatMessage, CitationSource, ModelConfig, UseChat } from './types';
import { tokens } from './tokens.stylex';
import { CITATION_TITLE_PREFIX, formatCitations } from './citations';
import { ICON_STROKE, IconButton, styles as ui } from './ui';
import { VISUAL_FRAME_URL, VISUAL_MESSAGE_PREFIX, visualDocument, visualFrameHeight, visualTheme } from './visual';
import { parseUrl } from './browser';
import { useIsPhone } from './TabBar';
import { Activity } from './Activity';
import { QuietFeed, QuietLiveFeed, StoppedTurn } from './QuietFeed';
import { committedQuietFeed, hasLiveActivity, isStoppedReason } from './quietChat';
import { TurnActions, TurnRunLog } from './TurnRunLog';
import { useMessageMenu } from './useMessageMenu';
import { QueuedBubble } from './QueuedMessages';
import { Button } from './Button';
import { Dialog, DialogDescription } from './Dialog';
import portraitUrl from './assets/saul-goodman-noir-ink.webp';
import { Avatar } from './Avatar';
import { ASSISTANT_NAME, USER_NAME, providerLabel } from './persona';
import { DraftCard } from './DraftCard';
import { DRAFT_LANGUAGES, parseDraft } from './drafts';

const markdownPlugins = [remarkGfm];
const highlightPlugins = [rehypeHighlight];
const attachmentPrompt = /^\[첨부 (?:이미지|파일)\]\n((?:- .*\n)+)위 (?:이미지|파일)[을를][^\n]*(?:\n\n?)?/;
const initialLocation = { index: 'LAST', align: 'end' } as const;
const PREVIEW_HEIGHT = 'clamp(240px, 62svh, 560px)';
const messageListComponents = { Footer: function ChatBottomSpace() { return <div aria-hidden="true" {...stylex.props(styles.bottomSpace)} />; }, Scroller: forwardRef<HTMLDivElement, HTMLAttributes<HTMLDivElement>>(function ChatScroller({ style, ...props }, ref) {
  return <div {...props} ref={ref} id="chatScroll" role="region" aria-label="Conversation" tabIndex={0} style={style} {...stylex.props(styles.scroller)} />;
}) };

export function messageText(message: ChatMessage) {
  return message.blocks.filter(block => block.type === 'text').map(block => block.text).join('\n');
}

function textContent(node: ReactNode): string {
  return Children.toArray(node).map(child => {
    if (typeof child === 'string' || typeof child === 'number') return String(child);
    if (typeof child === 'object' && 'props' in child) return textContent((child.props as { children?: ReactNode }).children);
    return '';
  }).join('');
}

function CopyButton({ text, notify }: { text: string; notify: (text: string, kind?: 'success' | 'error') => void }) {
  const [isCopied, setCopied] = useState(false);
  useEffect(() => { if (!isCopied) return; const timer = setTimeout(() => setCopied(false), 1800); return () => clearTimeout(timer); }, [isCopied]);
  return <IconButton label={isCopied ? 'Copied' : 'Copy'} onClick={async () => {
    if (await copyText(text, notify)) setCopied(true);
  }}>{isCopied ? <Check size={18} strokeWidth={ICON_STROKE} /> : <Copy size={18} strokeWidth={ICON_STROKE} />}</IconButton>;
}

/** Copies the same complete text and reports the result for each copy control. */
async function copyText(text: string, notify: (text: string, kind?: 'success' | 'error') => void) {
  try {
    await navigator.clipboard.writeText(text);
    notify('Copied to clipboard', 'success');
    return true;
  } catch {
    notify('Could not copy. Select the text to copy it.', 'error');
    return false;
  }
}

function CodeBlock({ children, notify, isIncomplete, onAction, onPrefill }: { children: ReactNode; notify: (text: string, kind?: 'success' | 'error') => void; isIncomplete: boolean; onAction?: (text: string) => void; onPrefill?: (text: string) => void }) {
  const code = textContent(children);
  const child = Children.toArray(children)[0];
  const language = typeof child === 'object' && 'props' in child ? (child.props as { className?: string }).className?.match(/language-(\S+)/)?.[1] : undefined;
  if (language === 'mermaid') return <Diagram source={code} notify={notify} />;
  if (language && DRAFT_LANGUAGES.has(language)) {
    if (isIncomplete) return <div {...stylex.props(styles.code)}><div {...stylex.props(styles.codeHeader)}><span>Writing draft…</span></div></div>;
    const data = parseDraft(code);
    if (data) return <DraftCard key={`${language}:${Boolean(onAction)}:${code}`} language={language} data={data} source={code} notify={notify} onAction={onAction} onPrefill={onPrefill} />;
  }
  if (language === 'visual' || language === 'html') return isIncomplete ? <div {...stylex.props(styles.code)}><div {...stylex.props(styles.codeHeader)}><span>Building visual…</span><CopyButton text={code} notify={notify} /></div><div role="status" {...stylex.props(styles.visual)} /></div> : <Visual source={code} notify={notify} />;
  return <div {...stylex.props(styles.code)}><div {...stylex.props(styles.codeHeader)}><span>{language || 'Text'}</span><CopyButton text={code} notify={notify} /></div><pre role="region" aria-label={(language || 'Text') + ' code'} tabIndex={0}>{children}</pre></div>;
}

function Visual({ source, notify }: { source: string; notify: (text: string, kind?: 'success' | 'error') => void }) {
  const id = useId();
  const frameRef = useRef<HTMLIFrameElement>(null);
  const [isSource, setSource] = useState(false);
  const [height, setHeight] = useState<number>();
  const html = useMemo(() => visualDocument(source, id), [source, id]);
  useEffect(() => {
    const sendTheme = () => frameRef.current?.contentWindow?.postMessage({ type: VISUAL_MESSAGE_PREFIX + 'theme', id, ...visualTheme() }, '*');
    const receive = (event: MessageEvent<unknown>) => {
      if (event.source !== frameRef.current?.contentWindow || typeof event.data !== 'object' || event.data === null) return;
      const data = event.data;
      const type = Reflect.get(data, 'type');
      // The host page asks for its document once it has loaded (and again if it reloads).
      if (type === VISUAL_MESSAGE_PREFIX + 'frame') { frameRef.current?.contentWindow?.postMessage({ type: VISUAL_MESSAGE_PREFIX + 'render', html }, '*'); return; }
      if (Reflect.get(data, 'id') !== id) return;
      if (type === VISUAL_MESSAGE_PREFIX + 'ready') sendTheme();
      if (type === VISUAL_MESSAGE_PREFIX + 'size') { const next = visualFrameHeight(Reflect.get(data, 'height')); if (next) setHeight(next); }
    };
    window.addEventListener('message', receive);
    const observer = new MutationObserver(sendTheme);
    observer.observe(window.document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'style'] });
    sendTheme();
    return () => { window.removeEventListener('message', receive); observer.disconnect(); };
  }, [id, html]);
  return <div {...stylex.props(styles.code)}><div {...stylex.props(styles.codeHeader)}><Button size="compact" aria-label={isSource ? 'Show visual preview' : 'Show visual source'} onClick={() => setSource(!isSource)}><Code2 size={16} aria-hidden="true" />{isSource ? 'Preview' : 'Source'}</Button><CopyButton text={source} notify={notify} /></div>
    <div hidden={isSource}><iframe key={html} ref={frameRef} title="HTML visual" sandbox="allow-scripts" referrerPolicy="no-referrer" src={VISUAL_FRAME_URL} {...stylex.props(styles.visual)} style={height ? { height } : undefined} /></div>
    {isSource && <pre role="region" aria-label="Visual source" tabIndex={0} {...stylex.props(styles.previewSource)}>{source}</pre>}
  </div>;
}

type Mermaid = { initialize: (options: Record<string, unknown>) => void; render: (id: string, source: string) => Promise<{ svg: string }> };
let mermaidPromise: Promise<Mermaid> | undefined;
function loadMermaid() {
  if (!mermaidPromise) mermaidPromise = new Promise<Mermaid>((resolve, reject) => {
    const script = document.createElement('script'); script.src = '/vendor/mermaid.min.js';
    script.onload = () => { const mermaid = (window as Window & { mermaid?: Mermaid }).mermaid; if (mermaid) { mermaid.initialize({ startOnLoad: false, securityLevel: 'strict', theme: 'neutral', fontFamily: getComputedStyle(document.documentElement).getPropertyValue('--font-content').trim() }); resolve(mermaid); } else reject(new Error('Diagram unavailable')); };
    script.onerror = () => { script.remove(); mermaidPromise = undefined; reject(new Error('Diagram unavailable')); }; document.head.appendChild(script);
  });
  return mermaidPromise;
}
function Diagram({ source, notify }: { source: string; notify: (text: string, kind?: 'success' | 'error') => void }) {
  const id = useId().replace(/[^a-zA-Z0-9]/g, '');
  const [svg, setSvg] = useState(''); const [hasError, setError] = useState(false); const [isSource, setSource] = useState(false);
  useEffect(() => { let isActive = true; setError(false); setSvg('');
    void loadMermaid().then(async mermaid => { await document.fonts.ready; const result = await mermaid.render('diagram' + id, source); if (isActive) setSvg(result.svg); }).catch(() => { if (isActive) setError(true); });
    return () => { isActive = false; };
  }, [source, id]);
  return <div {...stylex.props(styles.code)}><div {...stylex.props(styles.codeHeader)}><Button size="compact" onClick={() => setSource(!isSource)}><Code2 size={16} />{isSource ? 'Diagram' : 'Source'}</Button><CopyButton text={source} notify={notify} /></div>
    {isSource || hasError ? <pre role="region" aria-label="Diagram source" tabIndex={0} {...stylex.props(styles.previewSource)}>{source}</pre> : svg ? <div role="region" aria-label="Diagram" tabIndex={0} {...stylex.props(styles.diagram)} dangerouslySetInnerHTML={{ __html: svg }} /> : <p role="status" {...stylex.props(ui.muted, styles.diagram)}>Loading diagram…</p>}
  </div>;
}

export function Messages({ chat, userPhoto, selectedModel, modelCatalog, listRef, onAtBottomChange, notify, onZoom, onOpenSession, onComposeContext, onPrefill, onAskSidechat, agentIds }: {
  userPhoto?: string; selectedModel?: ModelConfig; modelCatalog: AvailableModel[];
  chat: UseChat; listRef: RefObject<VirtuosoHandle | null>; onAtBottomChange: (isAtBottom: boolean) => void; notify: (text: string, kind?: 'success' | 'error') => void; onZoom: (src: string) => void;
  onOpenSession: (sessionId: string) => void;
  onComposeContext: (context: { messageId: string; text: string }) => void;
  onPrefill?: (text: string) => void;
  onAskSidechat: (context: { messageId: string; text: string }) => void;
  agentIds?: string[];
}) {
  const { messages, pendingPrompt, liveAssistant, isRunning } = chat;
  const [isNavigatingTurns, setNavigatingTurns] = useState(false);
  const isPhone = useIsPhone();
  const shouldReduceMotion = useReducedMotion();
  const lastConversationMessage = [...messages].reverse().find(message => message.role === 'assistant' || message.role === 'user');
  const onDraftAction = !isRunning && pendingPrompt === undefined && !chat.queuedMessages.length ? (prompt: string) => { void chat.send(prompt); } : undefined;
  const sources = [...new Map(messages.flatMap(message => message.sources ?? []).map(source => [source.id, source])).values()];
  const messageById = new Map(messages.map(message => [String(message.seq), message]));
  const { handlers, menu, selectableId } = useMessageMenu({ textForMessage: id => {
    if (liveAssistant?.streamId === id) return fullResponseText(liveAssistant.text, sources, !liveAssistant.done);
    const message = messageById.get(id);
    if (!message) return '';
    return message.role === 'user' ? messageText(message).replace(attachmentPrompt, '') : fullResponseText(messageText(message), sources);
  }, notify, sessionId: chat.sessionId, request: chat.request, onOpenSession,
    onRefreshMessages: async () => { await chat.refreshMessages(); }, onComposeContext, onAskSidechat,
    onNavigateTurns: () => setNavigatingTurns(true) });
  const [editingId, setEditingId] = useState<string>();
  const [editText, setEditText] = useState('');
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  function changeExpanded(id: string, isOpen: boolean) { setExpanded(current => current[id] === isOpen ? current : { ...current, [id]: isOpen }); }
  const hasEditor = chat.queuedMessages.some(message => message.id === editingId);
  const queueCountRef = useRef(chat.queuedMessages.length);
  const isFollowingRef = useRef(true);
  const scrollFrameRef = useRef(0);
  const containerRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const observer = new ResizeObserver(followLatest);
    observer.observe(container);
    return () => { observer.disconnect(); cancelAnimationFrame(scrollFrameRef.current); };
  }, [listRef]);
  const [isFontReady, setFontReady] = useState(false);
  useEffect(() => {
    let isActive = true;
    const fontStyle = getComputedStyle(document.documentElement);
    void Promise.all(['--font-content', '--font-code'].map(name => document.fonts.load('16px ' + fontStyle.getPropertyValue(name).trim()))).then(() => document.fonts.ready, () => undefined).then(() => { if (isActive) setFontReady(true); });
    return () => { isActive = false; };
  }, []);
  useLayoutEffect(() => {
    if (pendingPrompt !== undefined || chat.queuedMessages.length > queueCountRef.current) { isFollowingRef.current = true; listRef.current?.scrollToIndex(initialLocation); }
    queueCountRef.current = chat.queuedMessages.length;
  }, [pendingPrompt, chat.queuedMessages.length, listRef]);
  const results = new Map(messages.flatMap(message => message.role === 'toolResult' && message.toolCallId ? [[message.toolCallId, message] as const] : []));
  const callIds = new Set(messages.flatMap(message => message.blocks.flatMap(block => block.type === 'toolCall' && block.id ? [block.id] : [])));
  const transcript: ({ kind: 'message'; message: ChatMessage; activityMessages?: ChatMessage[] } | { kind: 'activity'; messages: ChatMessage[] } | { kind: 'pending' | 'live' | 'working' | 'paused' | 'stopped' } | { kind: 'committed-stop'; seq: number } | { kind: 'queue'; index: number })[] = [];
  const showLive = !!liveAssistant?.text || hasLiveActivity(liveAssistant);
  let lastUser: ChatMessage | undefined;
  messages.forEach(message => {
    if (message.role === 'user') {
      lastUser = message;
      transcript.push({ kind: 'message', message });
      return;
    }
    if (message.role === 'toolResult' && message.toolCallId && callIds.has(message.toolCallId)) return;
    const textBlocks = message.blocks.filter(block => block.type === 'text' || block.type === 'image');
    const activities = message.role === 'toolResult' || message.role === 'system' ? message.blocks : message.blocks.filter(block => block.type !== 'text' && block.type !== 'image');
    if (activities.length) {
      const previous = transcript.at(-1); const activity = { ...message, blocks: activities };
      if (previous?.kind === 'activity') previous.messages.push(activity); else transcript.push({ kind: 'activity', messages: [activity] });
    }
    if (textBlocks.length && message.role !== 'toolResult' && message.role !== 'system') {
      transcript.push({ kind: 'message', message: { ...message, blocks: textBlocks } });
    }
    if (message.role === 'assistant' && isStoppedReason(message.stopReason)) transcript.push({ kind: 'committed-stop', seq: message.seq });
  });
  const userIndex = transcript.findIndex(group => group.kind === 'message' && group.message === lastUser);
  const currentTurn = transcript.slice(userIndex + 1);
  const canonicalStopped = currentTurn.some(group => group.kind === 'committed-stop');
  const desktopActivity = isRunning && !showLive && pendingPrompt === undefined
    ? currentTurn.reverse().find(group => group.kind === 'activity')
    : undefined;
  const groups: typeof transcript = [];
  let liveBeforeReply = false;
  for (const [index, group] of transcript.entries()) {
    if (group.kind === 'message' && group.message.role === 'assistant') {
      const previous = groups.at(-1);
      const activeTurn = isRunning && pendingPrompt === undefined && index > userIndex;
      const completed = !activeTurn && !group.message.isError && !isStoppedReason(group.message.stopReason);
      if (showLive && liveAssistant?.committedSeq === group.message.seq) {
        if (liveAssistant.done) {
          groups.push({ kind: 'live' });
          liveBeforeReply = true;
        }
      } else if (completed && previous?.kind === 'activity' && messageText(group.message).trim()) {
        groups.pop();
        groups.push({ ...group, activityMessages: previous.messages });
        continue;
      }
    }
    groups.push(group);
  }
  const lastUserIndex = groups.findIndex(group => group.kind === 'message' && group.message === lastUser);
  if (pendingPrompt !== undefined) groups.push({ kind: 'pending' });
  if (showLive && !liveBeforeReply) groups.push({ kind: 'live' });
  else if (!showLive && isRunning) groups.push({ kind: 'working' });
  if (chat.turnStopped && !isRunning && !canonicalStopped && !isStoppedReason(liveAssistant?.stopReason)) groups.push({ kind: 'stopped' });
  chat.queuedMessages.forEach((_, index) => groups.push({ kind: 'queue', index }));
  if (chat.isQueuePaused) groups.push({ kind: 'paused' });
  return <div ref={containerRef} id="messages" {...stylex.props(styles.messages)} {...handlers} onClickCapture={event => { if (event.target instanceof Element && event.target.closest('summary')) isFollowingRef.current = false; }} onPointerDownCapture={event => { if (event.target instanceof Element && event.target.id === 'chatScroll') isFollowingRef.current = false; }} onWheelCapture={() => { isFollowingRef.current = false; }} onTouchMoveCapture={() => { isFollowingRef.current = false; }} onKeyDownCapture={event => { if (['ArrowUp', 'PageUp', 'Home'].includes(event.key)) isFollowingRef.current = false; }}><Virtuoso ref={listRef} data={groups} components={messageListComponents} initialTopMostItemIndex={initialLocation} initialItemCount={8} defaultItemHeight={96} increaseViewportBy={240} atBottomThreshold={2} atBottomStateChange={isAtBottom => { if (isAtBottom) isFollowingRef.current = true; onAtBottomChange(isAtBottom); }} followOutput={false} totalListHeightChanged={followLatest} style={{ height: '100%', visibility: isFontReady ? 'visible' : 'hidden' }} computeItemKey={(_, group) => group.kind === 'message' ? group.message.responseId ?? 'message-' + group.message.seq : group.kind === 'activity' ? 'activity-' + group.messages[0].seq : group.kind === 'queue' ? chat.queuedMessages[group.index].id : group.kind === 'live' ? liveAssistant?.runId ?? 'live' : group.kind === 'committed-stop' ? 'stopped-' + group.seq : group.kind} itemContent={(index, group) => <div {...stylex.props(styles.row, group.kind === 'activity' && styles.activityRow, index === 0 && styles.firstRow)}>{renderRow(group, index)}</div>} />{menu}{isNavigatingTurns && <Dialog title="Jump to turn" onClose={() => setNavigatingTurns(false)}><div {...stylex.props(styles.turnList)}>{groups.flatMap((group, index) => group.kind === 'message' && group.message.role === 'user' ? [<button key={group.message.seq} type="button" {...stylex.props(styles.turnButton)} onClick={() => { isFollowingRef.current = false; setNavigatingTurns(false); requestAnimationFrame(() => listRef.current?.scrollToIndex({ index, align: 'start' })); }}>{messageText(group.message).replace(attachmentPrompt, '') || 'Attachment'}</button>] : [])}</div>{!messages.some(message => message.role === 'user') && <DialogDescription>No turns in this conversation.</DialogDescription>}</Dialog>}</div>;

  function followLatest() {
    cancelAnimationFrame(scrollFrameRef.current);
    scrollFrameRef.current = requestAnimationFrame(() => {
      const scroller = containerRef.current?.querySelector<HTMLElement>('#chatScroll');
      if (isFollowingRef.current && scroller) listRef.current?.scrollTo({ top: scroller.scrollHeight - scroller.clientHeight, behavior: 'instant' });
    });
  }

  /** Tool activity belongs to the assistant's run even before the first reply arrives. */
  function runSender(group?: typeof groups[number]) {
    if (group?.kind === 'message') return group.message.role;
    if (group?.kind === 'pending') return 'user';
    if (group?.kind === 'live' || group?.kind === 'activity') return 'assistant';
  }

  /** Adjacent tool calls share a group. It keeps the preceding reply's label or borrows the opening reply's. */
  function assistantProvider(index: number) {
    let group = groups[index];
    if (group?.kind === 'activity') {
      group = runSender(groups[index - 1]) === 'assistant' ? groups[index - 1] : groups[index + 1];
    }
    const message = group?.kind === 'message' && group.message.role === 'assistant' ? group.message : undefined;
    const provider = message ? message.provider : selectedModel?.provider;
    const model = message ? message.model : selectedModel?.modelId;
    if (isPhone && model) {
      const match = modelCatalog.find(item => (!provider || provider === item.provider) && (model === item.id || model === item.provider + '/' + item.id));
      return match?.name || model;
    }
    return providerLabel(provider, model);
  }

  function renderRow(group: typeof groups[number], index: number) {
    const role = runSender(group);
    const content = renderGroup(group, index);
    if (!role) return content;
    const first = role !== runSender(groups[index - 1]);
    if (role === 'user') return <>
      {first && <div {...stylex.props(styles.assistantHeader, styles.userHeader)}>
        <strong>{USER_NAME}</strong>
        {userPhoto ? <Avatar name={USER_NAME} photo={userPhoto} /> : <i className="user-dot" aria-hidden="true" />}
      </div>}
      {content}
    </>;
    const provider = assistantProvider(index);
    const label = provider && provider !== ASSISTANT_NAME && <small data-model-badge="" {...stylex.props(styles.provider)}>{provider}</small>;
    return <>
      {first ? <div {...stylex.props(styles.assistantHeader)}>
        {isPhone ? <i className="assistant-dot" aria-hidden="true" /> : <Avatar name={ASSISTANT_NAME} photo={portraitUrl} />}
        <strong>{ASSISTANT_NAME}</strong>
        {label}
      </div> : provider !== assistantProvider(index - 1) && label}
      {content}
    </>;
  }

  function renderGroup(group: typeof groups[number], index: number) {
    if (group.kind === 'activity') {
      const live = group === desktopActivity;
      const representedByStream = pendingPrompt === undefined && index > lastUserIndex && hasLiveActivity(liveAssistant);
      const feed = representedByStream ? undefined : committedQuietFeed(group.messages, results, live);
      return <QuietFeed thinkingPhases={feed?.thinkingPhases} tools={feed?.tools} progress={live ? feed?.progress : undefined} live={live} afterReasoning={renderActivity(group.messages)} />;
    }
    if (group.kind === 'committed-stop') return index <= lastUserIndex || !isStoppedReason(liveAssistant?.stopReason) ? <StoppedTurn /> : null;
    if (group.kind === 'stopped') return <StoppedTurn />;
    if (group.kind === 'pending') return <article aria-label="Sending message" {...stylex.props(styles.message, styles.user)}>{chat.pendingAttachments.map(attachment => attachment.mime.startsWith('image/') ? <img key={attachment.id} src={attachment.url} alt={attachment.name} {...stylex.props(styles.image)} /> : <a key={attachment.id} href={attachment.url} target="_blank" rel="noopener noreferrer" {...stylex.props(styles.fileAttachment)}><FileText size={20} strokeWidth={ICON_STROKE} aria-hidden="true" /><span>{attachment.name}</span></a>)}<div {...stylex.props(styles.userText)}>{pendingPrompt}</div></article>;
    if (group.kind === 'live' && liveAssistant) return <>
      <QuietLiveFeed assistant={liveAssistant} isRunning={isRunning} />
      {liveAssistant.text && <article data-message-id={liveAssistant.streamId} data-message-role="assistant" data-selectable={selectableId === liveAssistant.streamId} tabIndex={0} aria-haspopup="menu" aria-keyshortcuts="Shift+F10" aria-label="Response" aria-busy={!liveAssistant.done} data-streaming={!liveAssistant.done} {...stylex.props(styles.message)}><ResponseMarkdown text={liveAssistant.text} sources={sources} sessionId={chat.sessionId} isStreaming={!liveAssistant.done} notify={notify} onZoom={onZoom} onAction={liveAssistant.done ? onDraftAction : undefined} /></article>}
      {liveAssistant.done && liveAssistant.text.trim() && renderTurnActions(liveAssistant.streamId, liveAssistant.text)}
    </>;
    if (group.kind === 'working') return <div role="status" aria-label={ASSISTANT_NAME + ' is typing…'} {...stylex.props(styles.assistantHeader, styles.typing)}>
      {runSender(groups[index - 1]) !== 'assistant' && (isPhone ? <i className="assistant-dot" aria-hidden="true" /> : <Avatar name={ASSISTANT_NAME} photo={portraitUrl} />)}
      <span>{ASSISTANT_NAME} is typing</span>
      <span aria-hidden="true" {...stylex.props(styles.dots)}>{[0, 1, 2].map(dot =>
        <motion.span key={dot} {...stylex.props(styles.pulse)} animate={{ opacity: shouldReduceMotion ? 1 : [.35, 1, .35] }} transition={{ duration: 1.2, delay: dot * .15, repeat: shouldReduceMotion ? 0 : Infinity }} />
      )}</span>
    </div>;
    if (group.kind === 'queue') {
      const message = chat.queuedMessages[group.index];
      return <QueuedBubble message={message} index={group.index} chat={chat} isEditing={editingId === message.id} isAnotherEditing={hasEditor && editingId !== message.id} editText={editText} onEditTextChange={setEditText} onEditingChange={(isEditing, text) => { if (isEditing) setEditText(text ?? message.prompt); setEditingId(isEditing ? message.id : undefined); }} />;
    }
    if (group.kind === 'paused') return <div role="status" {...stylex.props(styles.working)}>Queue paused<Button disabled={chat.isUpdatingQueue} onClick={() => { void chat.resumeQueue(); }}>Resume</Button></div>;
    if (group.kind !== 'message') return;
    const message = group.message;
    const raw = messageText(message);
    const attachmentMatch = raw.match(attachmentPrompt);
    const text = message.role === 'user' && attachmentMatch ? raw.slice(attachmentMatch[0].length) : raw;
    const attachments = attachmentMatch ? attachmentMatch[1].trim().split('\n').flatMap(line => { const match = line.match(/^- (.*) → (.+\/([^/]+))$/); return match ? [{ name: match[1], src: '/api/upload/' + encodeURIComponent(match[3]) }] : []; }) : [];
    const article = <article key={message.seq} data-message-id={message.seq} data-message-role={message.role} data-turn-index={index} data-selectable={selectableId === String(message.seq)} tabIndex={text ? 0 : undefined} aria-haspopup={text ? 'menu' : undefined} aria-keyshortcuts={text ? 'Shift+F10' : undefined} aria-label={message.role === 'user' ? 'Your message' : 'Response'} {...stylex.props(styles.message, message.role === 'user' && styles.user)}>
      {attachments.map(attachment => /\.(?:png|jpe?g|gif|webp|avif)$/i.test(attachment.src) ? <button key={attachment.src} {...stylex.props(styles.imageButton)} onClick={() => onZoom(attachment.src)}><img src={attachment.src} alt={attachment.name} {...stylex.props(styles.image)} /></button> : <a key={attachment.src} href={attachment.src} target="_blank" rel="noopener noreferrer" {...stylex.props(styles.fileAttachment, message.role === 'assistant' && styles.fullWidthAttachment)}><FileText size={20} strokeWidth={ICON_STROKE} aria-hidden="true" /><span>{attachment.name}</span></a>)}
      {message.role === 'user' ? <div {...stylex.props(styles.userText)}>{text}</div> : <ResponseMarkdown text={text} sources={sources} sessionId={chat.sessionId} notify={notify} onZoom={onZoom} onAction={!liveAssistant?.text && message.seq === lastConversationMessage?.seq ? onDraftAction : undefined} onPrefill={!liveAssistant?.text && message.seq === lastConversationMessage?.seq ? onPrefill : undefined} />}
      {message.blocks.filter(block => block.type === 'image').map((block, index) => block.type === 'image' ? <button key={index} {...stylex.props(styles.imageButton)} onClick={() => onZoom('/api/media/' + block.mediaId)}><img src={'/api/media/' + block.mediaId} alt="Attachment" loading="lazy" {...stylex.props(styles.image)} /></button> : undefined)}
    </article>;
    if (message.role !== 'assistant' || !text.trim()) return article;
    const actions = (isRunning && pendingPrompt === undefined && index > lastUserIndex) || (liveAssistant?.committedSeq === message.seq && !liveAssistant.done)
      ? undefined
      : renderTurnActions(String(message.seq), text);
    const answer = <>{article}{actions}</>;
    if (!group.activityMessages?.length) return answer;
    return <TurnRunLog feed={committedQuietFeed(group.activityMessages, results, false)} rawActivity={renderActivity(group.activityMessages)}
      onViewChange={() => { isFollowingRef.current = false; }}>{answer}</TurnRunLog>;
  }

  function renderActivity(activityMessages: ChatMessage[]) {
    return <Activity messages={activityMessages} results={results} onZoom={onZoom} expanded={expanded} onExpandedChange={changeExpanded} onOpenSession={onOpenSession} agentIds={agentIds} />;
  }

  function renderTurnActions(messageId: string, text: string) {
    const fullText = () => fullResponseText(text, sources);
    return <TurnActions onSideChat={() => onAskSidechat({ messageId, text: fullText() })} onCopy={() => { void copyText(fullText(), notify); }} />;
  }
}

const footerMarker = /^\*\*(100?x:|Sources:|Skills:|Checked:|For Basal)\*\*[ \t]*(.*)$/;

function countEntries(content: string) {
  if (!content.trim() || /^none\b/i.test(content.trim())) return 0;
  let count = 0;
  for (const node of fromMarkdown(content).children) {
    if (node.type === 'list') count += node.children.length;
    if (node.type === 'paragraph') {
      const entries = node.children.map(child => child.type === 'text' ? child.value : ' entry ').join('');
      count += entries.split(/\s*(?:→|,|;|·|\n)\s*/).filter(entry => entry.trim()).length;
    }
  }
  return count;
}

function trailingProvenance(text: string) {
  if (!/^\*\*(?:100?x|Sources|Skills):\*\*/m.test(text)) return;
  const lines = text.trimEnd().split(/\r?\n/);
  const markerLines = new Map<number, number>();
  function visit(node: Nodes) {
    if (node.type === 'strong' && node.position?.start.column === 1 && node.position.start.offset !== undefined) markerLines.set(node.position.start.line - 1, node.position.start.offset);
    else if ('children' in node) node.children.forEach(visit);
  }
  visit(fromMarkdown(text));
  const sections = new Map<string, string>();
  let start = lines.length;
  for (let i = lines.length - 1; i >= 0; i--) {
    const line = lines[i];
    const marker = markerLines.has(i) && line.match(footerMarker);
    if (marker) {
      const section = marker[1].replace(/:$/, '');
      if (sections.has(section)) break;
      sections.set(section, [marker[2], ...lines.slice(i + 1, start)].join('\n'));
      start = i;
    } else if (line.trim() && !/^(?:(?:Done|Know|Remember): |[-*+] |\d+[.)] |[ \t])/.test(line)) break;
  }
  const leverage = sections.has('100x') ? '100x' : sections.has('10x') ? '10x' : undefined;
  if (!leverage && !sections.has('Skills') && !sections.has('Sources')) return;
  const labels: string[] = [];
  for (const [section, noun] of [['Sources', 'source'], ['Skills', 'skill']]) {
    const entries = sections.get(section);
    if (entries !== undefined) {
      const count = countEntries(entries);
      labels.push(`${count} ${noun}${count === 1 ? '' : 's'}`);
    }
  }
  if (leverage) labels.push(leverage);
  const offset = markerLines.get(start)!;
  return { body: text.slice(0, offset).trimEnd(), footer: text.slice(offset), label: labels.join(' · ') };
}

function fullResponseText(text: string, sources: CitationSource[], isStreaming = false) {
  return !isStreaming && trailingProvenance(text) ? text : formatCitations({ text, sources, isStreaming });
}

/** Renders a session reply with its citations, files and folded provenance. */
export function ResponseMarkdown({ text, sources, sessionId, notify, onZoom, onAction, onPrefill, isStreaming = false }: { text: string; sources: CitationSource[]; sessionId?: string; notify: (text: string, kind?: 'success' | 'error') => void; onZoom: (src: string) => void; onAction?: (text: string) => void; onPrefill?: (text: string) => void; isStreaming?: boolean }) {
  const provenance = useMemo(() => isStreaming ? undefined : trailingProvenance(text), [isStreaming, text]);
  const body = formatCitations({ text: provenance?.body ?? text, sources, isStreaming });
  return <MarkdownContext value={{ text: body, sessionId, notify, onZoom, onAction, onPrefill, isStreaming }}>
    <div className="markdown" data-has-provenance={provenance ? '' : undefined}>
      <ReactMarkdown remarkPlugins={markdownPlugins} rehypePlugins={highlightPlugins} components={markdownComponents}>{body}</ReactMarkdown>
      {provenance && <details {...stylex.props(styles.provenance)}>
        <summary {...stylex.props(styles.provenanceToggle)}>{provenance.label}<ChevronDown size={14} aria-hidden="true" /></summary>
        <div {...stylex.props(styles.footerText)}>{provenance.footer}</div>
      </details>}
    </div>
    {provenance && <div className="selectable-message-source">{text}</div>}
  </MarkdownContext>;
}

const MarkdownContext = createContext<{ text: string; sessionId?: string; isStreaming: boolean; notify: (text: string, kind?: 'success' | 'error') => void; onZoom: (src: string) => void; onAction?: (text: string) => void; onPrefill?: (text: string) => void }>({ text: '', isStreaming: false, notify: () => {}, onZoom: () => {} });
const markdownComponents: Components = {
  pre: function MarkdownCode({ children, node }) {
    const { text, notify, isStreaming, onAction, onPrefill } = useContext(MarkdownContext);
    return <CodeBlock notify={notify} onAction={onAction} onPrefill={onPrefill} isIncomplete={isStreaming && !/(?:^|\n)\s*(?:`{3,}|~{3,})\s*$/.test(text.slice(node?.position?.start.offset, node?.position?.end.offset))}>{children}</CodeBlock>;
  },
  table: ({ children }) => <div role="region" aria-label="Response table" tabIndex={0} {...stylex.props(styles.tableScroll)}><table>{children}</table></div>,
  img: function MarkdownImage({ src, alt }) {
    const { onZoom, sessionId } = useContext(MarkdownContext);
    const imageSrc = src && sessionId && !/^(?:[a-z][a-z\d+.-]*:|[/#?])/i.test(src) ? `/api/sessions/${encodeURIComponent(sessionId)}/file/${src}` : src;
    return <button {...stylex.props(styles.imageButton)} onClick={() => imageSrc && onZoom(imageSrc)}><img src={imageSrc} alt={alt || 'Attachment'} loading="lazy" {...stylex.props(styles.image)} /></button>;
  },
  a: function MarkdownLink({ href, children, title }) {
    const { sessionId } = useContext(MarkdownContext);
    const citation = title?.startsWith(CITATION_TITLE_PREFIX);
    const local = !citation && href && !/^[#?]/.test(href) ? parseUrl(href, location.href) : undefined;
    const file = local?.origin === location.origin && (/^\/api\/(?:upload\/|sessions\/[^/]+\/file\/|native\/files\/sessions\/[^/]+\/artifacts\/)/.test(local.pathname) || /\.(?:zip|pdf|docx?|xlsx?|pptx?|csv|txt|md)$/i.test(local.pathname));
    const url = file && href && sessionId && !/^(?:[a-z][a-z\d+.-]*:|[/#?])/i.test(href) ? `/api/sessions/${encodeURIComponent(sessionId)}/file/${href}` : href;
    return <a href={url} title={title} aria-label={citation ? title : undefined} {...stylex.props(citation && styles.citation, !!file && styles.fileAttachment, !!file && styles.fullWidthAttachment)} target="_blank" rel="noopener noreferrer">
      {file && <FileText size={20} strokeWidth={ICON_STROKE} aria-hidden="true" />}{children}
    </a>;
  },
};

const styles = stylex.create({
  turnList: { display: 'flex', flexDirection: 'column', maxHeight: '55svh', overflowY: 'auto', gap: 6 },
  turnButton: { textAlign: 'left', padding: '10px 12px', borderWidth: 0, borderRadius: 12, backgroundColor: tokens.surface, color: tokens.text, fontSize: '.875rem', lineHeight: 1.45, overflowWrap: 'anywhere', cursor: 'pointer' },
  messages: { height: '100%', width: '100%', minWidth: 0 },
  scroller: { overflowX: 'hidden', overflowAnchor: 'none', overscrollBehaviorY: 'contain', scrollbarWidth: 'thin' },
  row: { display: 'flex', flexDirection: 'column', width: '100%', minWidth: 0, maxWidth: 736, margin: '0 auto', padding: '0 max(20px, env(safe-area-inset-right)) 14px max(20px, env(safe-area-inset-left))', alignItems: 'stretch' },
  activityRow: { paddingBottom: 4 },
  firstRow: { paddingTop: 'calc(var(--header-height) + 12px)' },
  bottomSpace: { height: 'calc(var(--composer-height) + var(--workspace-height, 0px) + 16px)' },
  assistantHeader: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6, color: tokens.text, fontSize: '.8125rem' },
  userHeader: { alignSelf: 'flex-end' },
  provider: { fontSize: '.75rem', lineHeight: 1.35, color: tokens.muted, overflow: 'hidden', whiteSpace: 'nowrap', textOverflow: 'ellipsis' },
  message: { minWidth: 0, maxWidth: '100%', color: tokens.text },
  user: {
    display: 'flex', flexDirection: 'column', alignItems: 'flex-start', alignSelf: 'flex-end', maxWidth: '82%', textAlign: 'left',
    padding: 0, borderWidth: 0, borderRadius: 0, backgroundColor: 'transparent',
    color: tokens.text, fontSize: '1rem', fontWeight: 400, lineHeight: 1.6,
  },
  userText: { fontFamily: 'var(--font-content)', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' },
  citation: { display: 'inline-flex', alignItems: 'center', justifyContent: 'center', minWidth: 24, minHeight: 24, padding: '0 7px', margin: '0 2px', borderRadius: 12, backgroundColor: { default: tokens.surface, ':hover': tokens.hover }, color: tokens.muted, fontSize: '0.6875rem', fontWeight: 600, lineHeight: 1.3, textDecoration: 'none', verticalAlign: 'middle' },
  code: { minWidth: 0, maxWidth: '100%', borderRadius: 16, borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, overflow: 'hidden', marginTop: 16, marginBottom: 20, backgroundColor: tokens.surface },
  codeHeader: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '2px 6px 2px 16px', borderBottomWidth: 1, borderBottomStyle: 'solid', borderBottomColor: tokens.border, fontSize: '0.75rem', color: tokens.muted },
  visual: { display: 'block', width: '100%', height: PREVIEW_HEIGHT, maxWidth: '100%', minWidth: 0, borderWidth: 0, backgroundColor: tokens.canvas },
  previewSource: { height: PREVIEW_HEIGHT, overflow: 'auto' },
  tableScroll: { overflowX: 'auto', maxWidth: '100%', minWidth: 0, overscrollBehaviorX: 'contain', marginTop: 16, marginBottom: 20 },
  provenance: { marginTop: 12, color: tokens.muted, fontSize: '.8125rem' },
  provenanceToggle: { display: 'inline-flex', alignItems: 'center', gap: 8, minHeight: 44, padding: '0 14px', borderRadius: 999, borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, backgroundColor: tokens.surface, cursor: 'pointer' },
  footerText: { marginTop: 8, padding: 12, borderRadius: 14, backgroundColor: tokens.surface, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' },
  fileAttachment: { display: 'inline-flex', maxWidth: '100%', minHeight: 44, alignItems: 'center', gap: 10, margin: '4px 0', padding: '10px 14px', backgroundColor: tokens.surface, borderRadius: 14, borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, color: tokens.text, fontSize: '.875rem', overflowWrap: 'anywhere', textDecoration: 'none' },
  fullWidthAttachment: { width: '100%' },
  imageButton: { borderWidth: 0, padding: 0, backgroundColor: 'transparent', display: 'block', width: '100%', maxWidth: '100%', cursor: 'zoom-in' },
  image: { display: 'block', width: '100%', height: 'clamp(160px, 52vw, 320px)', objectFit: 'contain', borderRadius: 16, outlineWidth: 1, outlineStyle: 'solid', outlineColor: 'color-mix(in srgb, var(--text) 10%, transparent)', outlineOffset: -1 },
  diagram: { height: PREVIEW_HEIGHT, margin: 0, padding: 16, overflow: 'auto', maxWidth: '100%', backgroundColor: tokens.mediaWhite },
  working: { display: 'flex', alignItems: 'center', gap: 8, fontSize: '0.875rem', color: tokens.muted, paddingTop: 2 },
  typing: { color: tokens.muted, marginBottom: 0 },
  dots: { display: 'inline-flex', gap: 3 },
  pulse: { display: 'inline-block', width: 4, height: 4, backgroundColor: tokens.muted, borderRadius: '50%' },
});
