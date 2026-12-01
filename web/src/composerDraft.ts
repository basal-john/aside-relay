import { isRecord } from './responses';

const draftKey = 'asideRelayComposerDraft';

/** Restores this tab's unsent text only in the conversation where it was written. */
export function readComposerDraft(sessionId: string | undefined): string {
  try {
    const saved: unknown = JSON.parse(sessionStorage.getItem(draftKey) ?? 'null');
    if (isRecord(saved) && saved.sessionId === (sessionId ?? null) && typeof saved.text === 'string') return saved.text;
  } catch {}
  return '';
}

/** Keeps the current composer across a document reload and releases cleared text. */
export function saveComposerDraft(sessionId: string | undefined, text: string): void {
  try {
    if (text) sessionStorage.setItem(draftKey, JSON.stringify({ sessionId: sessionId ?? null, text }));
    else sessionStorage.removeItem(draftKey);
  } catch {}
}
