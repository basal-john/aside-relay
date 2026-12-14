import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ArrowLeft, ArrowUp, X } from 'lucide-react';
import { fromMarkdown } from 'mdast-util-from-markdown';
import type { Nodes } from 'mdast';
import { DRAFT_LANGUAGES, describeDraft, parseDraft } from './drafts';
import { validSessionId } from './chat';
import { messageText, ResponseMarkdown } from './Messages';
import { isRecord, parseMessagesResponse } from './responses';
import type { ChatMessage, UseChat } from './types';
import { OPEN_DIALOG_SELECTOR, resolveDialogReturnFocus, trapDialogFocus } from './ui';

const POLL_DELAY = 1200;
const REQUEST_TIMEOUT = 30_000;
const MAX_POLL_ERRORS = 3;
const IDLE_POLL_LIMIT = 6;
const MAX_TRANSCRIPT_TAIL = 5000;

type SideChatProps = Pick<UseChat, 'request' | 'refreshSessions'> & {
  parentId: string;
  title: string;
  quote: string;
  returnFocus: HTMLElement | null;
  notify: (message: string, kind?: 'success' | 'error') => void;
  onZoom: (src: string) => void;
  onClose: () => void;
  onOpenFullThread: (id: string) => void;
  onInsertDraft: (text: string) => void;
};

type PendingTurn = { prompt: string; fromSeq: number; sessionId?: string };

/** Substitutes readable draft previews while preserving the original Markdown around each fence. */
function displayPassage(quote: string) {
  if (!quote.includes('```') && !quote.includes('~~~')) return quote;
  const parts: string[] = [];
  let cursor = 0;
  function visit(node: Nodes) {
    if ('children' in node) node.children.forEach(visit);
    if (node.type !== 'code' || !node.lang || !DRAFT_LANGUAGES.has(node.lang)) return;
    const start = node.position?.start.offset;
    const end = node.position?.end.offset;
    const data = parseDraft(node.value);
    if (!data || start === undefined || end === undefined) return;
    const draft = describeDraft(node.lang, data);
    const summary = draft.body || draft.fields.filter(([, value]) => value).map(([label, value]) => `${label}: ${value}`).join('\n') || draft.label;
    parts.push(quote.slice(cursor, start), summary);
    cursor = end;
  }
  visit(fromMarkdown(quote));
  return parts.join('') + quote.slice(cursor);
}

/** Associates a reply with its committed prompt, even when two turns use the same text. */
function readTurn(messages: ChatMessage[], turn: PendingTurn) {
  const index = messages.findIndex(message => message.seq >= turn.fromSeq && message.role === 'user');
  if (index < 0) return { confirmed: false, answered: false };
  const following = messages.slice(index + 1);
  const nextPrompt = following.findIndex(message => message.role === 'user');
  const replies = nextPrompt < 0 ? following : following.slice(0, nextPrompt);
  return { confirmed: true, answered: replies.some(message => message.role === 'assistant' && !!messageText(message).trim()) };
}

/** Keeps the anchored passage visible while a separate conversation runs beside it. */
export function SideChatSplit({ parentId, title, quote, returnFocus, request, refreshSessions, notify, onZoom, onClose, onOpenFullThread, onInsertDraft }: SideChatProps) {
  const passage = useMemo(() => displayPassage(quote), [quote]);
  const [sessionId, setSessionId] = useState<string>();
  const [draft, setDraft] = useState('');
  const [turn, setTurn] = useState<PendingTurn>();
  const [pollPaused, setPollPaused] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const history = useRef({ nextSeq: 0, messages: [] as ChatMessage[] });
  const post = useRef<AbortController | null>(null);
  const surface = useRef<HTMLDialogElement>(null);
  const composer = useRef<HTMLTextAreaElement>(null);
  const transcript = useRef<HTMLDivElement>(null);
  const restoreFocus = useRef(true);
  const followLatest = useRef(true);
  const isStarting = !!turn && !sessionId;
  const showOptimistic = turn && !readTurn(messages, turn).confirmed;

  useLayoutEffect(() => {
    const dialog = surface.current;
    if (!dialog) return;
    const viewport = window.visualViewport;
    const resize = () => {
      if (!viewport) return;
      dialog.style.setProperty('--sidechat-height', `${viewport.height}px`);
      dialog.style.setProperty('--sidechat-top', `${viewport.offsetTop}px`);
    };
    resize();
    viewport?.addEventListener('resize', resize);
    viewport?.addEventListener('scroll', resize);
    dialog.showModal();
    composer.current?.focus({ preventScroll: true });
    return () => {
      post.current?.abort();
      viewport?.removeEventListener('resize', resize);
      viewport?.removeEventListener('scroll', resize);
      dialog.close();
      requestAnimationFrame(() => {
        if (restoreFocus.current && !document.querySelector(OPEN_DIALOG_SELECTOR)) resolveDialogReturnFocus(returnFocus, 'Ask in side chat')?.focus({ preventScroll: true });
      });
    };
  }, [returnFocus]);

  useLayoutEffect(() => {
    const region = transcript.current;
    if (region && followLatest.current) region.scrollTop = region.scrollHeight;
  }, [messages, turn]);

  useEffect(() => {
    if (!turn?.sessionId || pollPaused) return;
    const currentTurn = turn;
    const id = turn.sessionId;
    const messagesPath = `/api/sessions/${encodeURIComponent(id)}/messages`;
    const controller = new AbortController();
    let timer: number;
    let idlePolls = 0;
    let errors = 0;

    function pause() {
      setPollPaused(true);
      notify('Could not update the side chat. Retry to check for your reply.', 'error');
    }

    async function readSnapshot(signal: AbortSignal, tail?: number) {
      const response = await request(tail ? `${messagesPath}?tail=${tail}` : messagesPath, { cache: 'no-store', signal });
      const snapshot = parseMessagesResponse(await response.json());
      if (snapshot.sessionId !== id) throw new Error('Aside returned another conversation.');
      return snapshot;
    }

    async function poll() {
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(REQUEST_TIMEOUT)]);
        let snapshot = await readSnapshot(signal);
        const previous = history.current;
        if ((snapshot.messages[0]?.seq ?? 0) > previous.nextSeq) {
          snapshot = await readSnapshot(signal, Math.min(MAX_TRANSCRIPT_TAIL, snapshot.nextSeq - previous.nextSeq));
        }
        if (controller.signal.aborted) return;
        if (snapshot.nextSeq < previous.nextSeq) throw new Error('Aside returned older messages.');
        errors = 0;
        const firstSeq = snapshot.messages[0]?.seq;
        if (firstSeq !== undefined) {
          const prefix = previous.messages.filter(message => message.seq < firstSeq);
          if (firstSeq > currentTurn.fromSeq && snapshot.messages[0].role !== 'user' && !readTurn(prefix, currentTurn).confirmed) {
            prefix.push({ seq: currentTurn.fromSeq, role: 'user', blocks: [{ type: 'text', text: currentTurn.prompt }] });
          }
          const merged = [...prefix, ...snapshot.messages];
          history.current = { nextSeq: snapshot.nextSeq, messages: merged };
          setMessages(merged);
        }
        const { answered } = readTurn(history.current.messages, currentTurn);
        idlePolls = snapshot.running ? 0 : idlePolls + 1;
        if (!snapshot.running && answered) { setTurn(undefined); return; }
        if (idlePolls >= IDLE_POLL_LIMIT) {
          pause();
          return;
        }
      } catch {
        if (controller.signal.aborted) return;
        if (++errors >= MAX_POLL_ERRORS) { pause(); return; }
      }
      timer = window.setTimeout(poll, POLL_DELAY);
    }

    timer = window.setTimeout(poll, POLL_DELAY);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [turn, pollPaused, request, notify]);

  async function send() {
    const unsent = draft;
    const prompt = unsent.trim();
    if (!prompt || turn || post.current) return;
    const controller = new AbortController();
    post.current = controller;
    const pending = { prompt, fromSeq: history.current.nextSeq };
    followLatest.current = true;
    setDraft('');
    setTurn(pending);
    composer.current?.focus({ preventScroll: true });
    try {
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(REQUEST_TIMEOUT)]);
      const path = sessionId ? `/api/sessions/${encodeURIComponent(sessionId)}/messages` : `/api/native/sessions/${encodeURIComponent(parentId)}/command`;
      const response = await request(path, { method: 'POST', signal, body: JSON.stringify(sessionId ? { prompt } : { command: 'sidechat', prompt, quote }) });
      let id = sessionId;
      if (!id) {
        const value: unknown = await response.json();
        const result = isRecord(value) && isRecord(value.result) ? value.result : undefined;
        if (!validSessionId(result?.id)) throw new Error('Aside did not return a side chat.');
        id = result.id;
      }
      if (controller.signal.aborted) return;
      setSessionId(id);
      setTurn({ ...pending, sessionId: id });
      if (!sessionId) void refreshSessions();
    } catch {
      if (controller.signal.aborted) return;
      setTurn(undefined);
      setDraft(unsent);
      notify(sessionId ? 'Could not send your follow-up. Your message is still here.' : 'Could not start the side chat. Your message is still here.', 'error');
    } finally { post.current = null; }
  }

  function openFullThread() {
    if (!sessionId) return;
    restoreFocus.current = false;
    onOpenFullThread(sessionId);
  }

  function insert(text: string) {
    restoreFocus.current = false;
    onInsertDraft(text);
  }

  return <dialog ref={surface} className="sidechat-split" role="dialog" aria-modal="true" aria-label="Ask in side chat" onKeyDown={trapDialogFocus} onCancel={event => { event.preventDefault(); if (!isStarting) onClose(); }}>
    <section className="sidechat-context" aria-label="Anchored passage">
      <header className="sidechat-context-bar">
        <button type="button" className="sidechat-main" disabled={isStarting} onClick={onClose}><ArrowLeft size={16} aria-hidden="true" />Main</button>
        <span className="sidechat-parent-title" title={title}>{title}</span>
        {sessionId && <button type="button" onClick={openFullThread}>Open full thread</button>}
      </header>
      <div className="sidechat-passage">
        <div id="sidechat-passage-label">Anchored passage</div>
        <blockquote tabIndex={0} aria-labelledby="sidechat-passage-label">{passage}</blockquote>
      </div>
    </section>
    <section className="sidechat-thread" aria-labelledby="sidechat-title">
      <header className="sidechat-divider">
        <span aria-hidden="true" />
        <h2 id="sidechat-title">Side chat</h2>
        <button type="button" aria-label="Close side chat" disabled={isStarting} onClick={onClose}><X size={20} aria-hidden="true" /></button>
      </header>
      <div ref={transcript} className="sidechat-transcript" role="log" aria-label="Side chat messages" onScroll={event => {
        const region = event.currentTarget;
        followLatest.current = region.scrollHeight - region.scrollTop - region.clientHeight < 16;
      }}>
        {messages.map(message => {
          if (message.role !== 'assistant' && message.role !== 'user') return null;
          const text = messageText(message);
          if (!text.trim()) return null;
          if (message.role === 'user') return <article key={message.seq} className="sidechat-user" aria-label="Side chat question">{text}</article>;
          return <article key={message.seq} className="sidechat-answer" aria-label="Side chat reply">
            <ResponseMarkdown text={text} sources={[]} sessionId={sessionId} notify={notify} onZoom={onZoom} />
            <div className="sidechat-actions">
              {!message.isError && <button type="button" className="sidechat-insert" onClick={() => insert(text)}>Insert into main draft</button>}
              <button type="button" onClick={openFullThread}>Open full thread</button>
            </div>
          </article>;
        })}
        {showOptimistic && <article className="sidechat-user" aria-label="Side chat question">{turn.prompt}</article>}
        {turn && !pollPaused && <p className="sidechat-status" role="status">Waiting for a reply…</p>}
        {pollPaused && <button type="button" className="sidechat-retry" onClick={() => setPollPaused(false)}>Retry updates</button>}
      </div>
      <form className="sidechat-composer" onSubmit={event => { event.preventDefault(); void send(); }}>
        <textarea ref={composer} rows={1} aria-label="Side chat message" placeholder="Ask about this highlighted passage…" value={draft} readOnly={!!turn && !turn.sessionId} onChange={event => setDraft(event.currentTarget.value)} onKeyDown={event => {
          if (event.key !== 'Enter' || event.nativeEvent.isComposing || event.shiftKey) return;
          if (!(event.metaKey || event.ctrlKey || window.matchMedia('(pointer: fine)').matches)) return;
          event.preventDefault();
          void send();
        }} />
        <button type="submit" aria-label="Send" disabled={!!turn || !draft.trim()}><ArrowUp size={19} aria-hidden="true" /></button>
      </form>
    </section>
  </dialog>;
}
