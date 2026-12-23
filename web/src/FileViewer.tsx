import { lazy, Suspense, useEffect, useState } from 'react';
import * as stylex from '@stylexjs/stylex';
import { FileText, Share, X } from 'lucide-react';
import type { UseChat } from './types';
import { Button } from './Button';
import { fileKind, shareFile, type FileKind, type RelayFile } from './fileLinks';
import { Sheet, ICON_STROKE, IconButton } from './ui';
import { tokens } from './tokens.stylex';

const PdfPages = lazy(() => import('./PdfPages').catch(() => ({ default: PdfUnavailable })));
const MAX_TEXT_LENGTH = 500_000;

type Preview = { kind: Exclude<FileKind, 'pdf' | 'text'> } | { kind: 'pdf'; blob: Blob } | { kind: 'text'; text: string };

/** Shows a file above the chat. The header with its close button never depends on the file loading. */
export function FileViewer({ file, request, notify, onClose }: {
  file: RelayFile;
  request: UseChat['request'];
  notify: (text: string, kind?: 'error' | 'success') => void;
  onClose: () => void;
}) {
  const { url, name } = file;
  const [preview, setPreview] = useState<Preview>();
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [isSharing, setSharing] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setPreview(undefined);
    setError('');
    void load().then(next => { if (!controller.signal.aborted) setPreview(next); }, reason => { if (!controller.signal.aborted) setError(describeError(reason)); });
    return () => controller.abort();

    async function load(): Promise<Preview> {
      const response = await request(url, { signal: controller.signal });
      const kind = fileKind(name, response);
      if (kind === 'pdf') return { kind, blob: await response.blob() };
      if (kind === 'text') return { kind, text: await response.text() };
      void response.body?.cancel().catch(() => { });
      return { kind };
    }
  }, [attempt, name, request, url]);

  async function share() {
    setSharing(true);
    try {
      if (await shareFile(file, request) === 'tap-again') notify('The file is ready. Tap Save or share again.');
    } catch (reason) { notify(describeError(reason), 'error'); }
    finally { setSharing(false); }
  }

  return <Sheet title={name} isFullScreen onClose={onClose}>
    <section {...stylex.props(styles.viewer)}>
      <header {...stylex.props(styles.header)}>
        <h2 {...stylex.props(styles.title)}>{name}</h2>
        {!error && <IconButton label="Save or share file" disabled={isSharing} onClick={() => { void share(); }}><Share size={20} strokeWidth={ICON_STROKE} aria-hidden="true" /></IconButton>}
        <IconButton label="Close file" isSurface onClick={onClose}><X size={22} strokeWidth={ICON_STROKE} aria-hidden="true" /></IconButton>
      </header>
      <div {...stylex.props(styles.body)}>
        {error ? <Notice isError text={error}><Button size="compact" onClick={() => setAttempt(value => value + 1)}>Try again</Button></Notice>
          : !preview ? <p role="status" {...stylex.props(styles.status)}>Loading…</p>
          : preview.kind === 'pdf' ? <Suspense fallback={<p role="status" {...stylex.props(styles.status)}>Loading…</p>}><PdfPages blob={preview.blob} /></Suspense>
          : preview.kind === 'text' ? <pre tabIndex={0} aria-label={name} {...stylex.props(styles.text)}>{preview.text.slice(0, MAX_TEXT_LENGTH)}{preview.text.length > MAX_TEXT_LENGTH && '\n\n… The rest is not shown. Save the file to read all of it.'}</pre>
          : preview.kind === 'html' ? <iframe src={url} title={name} sandbox="" {...stylex.props(styles.frame)} />
          : preview.kind === 'image' ? <img src={url} alt={name} onError={() => setError('This image could not be displayed.')} {...stylex.props(styles.media)} />
          : preview.kind === 'video' ? <video src={url} controls playsInline aria-label={name} onError={() => setError('This video could not be played.')} {...stylex.props(styles.media)} />
          : preview.kind === 'audio' ? <div {...stylex.props(styles.notice)}><audio src={url} controls aria-label={name} onError={() => setError('This recording could not be played.')} /></div>
          : <Notice text="This file cannot be previewed here. Save or share it to open it in another app." />}
      </div>
    </section>
  </Sheet>;
}

export function Notice({ text, isError = false, children }: { text: string; isError?: boolean; children?: React.ReactNode }) {
  return <div role={isError ? 'alert' : undefined} {...stylex.props(styles.notice)}><FileText size={36} strokeWidth={ICON_STROKE} aria-hidden="true" /><p {...stylex.props(styles.noticeText)}>{text}</p>{children}</div>;
}

function PdfUnavailable(_props: { blob: Blob }) {
  return <Notice isError text="The PDF reader could not load. Close this file and open it again, or save it to read it in another app." />;
}

export function describeError(reason: unknown) {
  if (reason instanceof TypeError) return 'Could not reach your Mac. Check the connection and try again.';
  if (reason instanceof Error && Reflect.get(reason, 'status') === 404) return 'This file is not available. It may have been moved or deleted, or it is outside this chat’s files.';
  return reason instanceof Error && reason.message || 'This file could not be opened.';
}

const styles = stylex.create({
  viewer: { display: 'flex', flexDirection: 'column', width: '100%', height: '100%', minHeight: 0, overflow: 'hidden', backgroundColor: tokens.canvas, color: tokens.text },
  header: { display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0, padding: 'calc(var(--safe-top) + 8px) max(12px, var(--safe-right)) 8px max(16px, var(--safe-left))', borderBottomWidth: 1, borderBottomStyle: 'solid', borderBottomColor: tokens.border },
  title: { flex: 1, minWidth: 0, margin: 0, fontSize: '0.9375rem', lineHeight: 1.4, fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
  body: { display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0, minWidth: 0 },
  status: { margin: 'auto', color: tokens.muted, fontSize: '0.875rem' },
  text: { flex: 1, minHeight: 0, margin: 0, padding: '14px max(16px, var(--safe-right)) calc(var(--safe-bottom) + 14px) max(16px, var(--safe-left))', overflow: 'auto', overscrollBehavior: 'contain', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontFamily: 'var(--font-code)', fontSize: '0.8125rem', lineHeight: 1.5, userSelect: 'text', WebkitUserSelect: 'text' },
  frame: { flex: 1, width: '100%', minHeight: 0, borderWidth: 0, backgroundColor: '#fff' },
  media: { flex: 1, width: '100%', minHeight: 0, objectFit: 'contain', paddingBottom: 'var(--safe-bottom)' },
  notice: { display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12, margin: 'auto', padding: 24, color: tokens.muted, textAlign: 'center' },
  noticeText: { margin: 0, maxWidth: 320, fontSize: '0.875rem', lineHeight: 1.5 },
});
