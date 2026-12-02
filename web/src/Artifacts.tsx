import { isRecord } from './responses';
import { formatBytes } from './format';
import type { UseChat } from './types';
import { useEffect, useRef, useState } from 'react';
import * as stylex from '@stylexjs/stylex';
import { Copy, Download, File, FileCode2, FileImage, FileText, Pencil, Trash2, X } from 'lucide-react';
import { AnimatePresence } from 'motion/react';
import { Button } from './Button';
import { Dialog, DialogActions, DialogDescription } from './Dialog';
import { Sheet, ICON_STROKE, IconButton } from './ui';
import { tokens } from './tokens.stylex';

const ARTIFACT_KINDS = ['image', 'pdf', 'html', 'text', 'csv', 'binary'] as const;
type Artifact = { name: string; path: string; absolutePath: string; bytes: number; mtime: number; kind: typeof ARTIFACT_KINDS[number] };

export function Artifacts({ sessionId, request, notify, onClose, onZoom }: {
  sessionId: string;
  request: UseChat['request'];
  notify: (text: string, kind?: 'error' | 'success') => void;
  onClose: () => void;
  onZoom?: (src: string) => void;
}) {
  const [items, setItems] = useState<Artifact[]>([]);
  const [selected, setSelected] = useState<Artifact>();
  const [textPreview, setTextPreview] = useState<string>();
  const [previewError, setPreviewError] = useState('');
  const [previewRevision, setPreviewRevision] = useState(0);
  const [isLoading, setLoading] = useState(true);
  const [isRenaming, setRenaming] = useState(false);
  const [isDeleting, setDeleting] = useState(false);
  const [isSaving, setSaving] = useState(false);
  const renameInput = useRef<HTMLInputElement>(null);

  async function load(signal?: AbortSignal) {
    setLoading(true);
    try {
      const response = await request(`/api/native/files/sessions/${encodeURIComponent(sessionId)}/artifacts`, { signal });
      const next = parseArtifacts(await response.json());
      if (signal?.aborted) return;
      setItems(next);
      setSelected(current => next.find(item => item.path === current?.path) ?? next[0]);
    } catch (error) {
      if (!signal?.aborted) notify(error instanceof Error && error.message || 'Could not load files.', 'error');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }

  useEffect(() => { const controller = new AbortController(); void load(controller.signal); return () => controller.abort(); }, [sessionId]);
  useEffect(() => {
    if (!selected || !['text', 'csv'].includes(selected.kind)) { setTextPreview(undefined); setPreviewError(''); return; }
    const controller = new AbortController();
    const params = new URLSearchParams({ path: selected.path });
    setTextPreview(undefined);
    setPreviewError('');
    request(`/api/native/files/sessions/${encodeURIComponent(sessionId)}/artifact-preview?${params}`, { signal: controller.signal }).then(async response => {
      const payload: unknown = await response.json();
      if (!isRecord(payload) || typeof payload.content !== 'string') throw new Error('Invalid file preview.');
      if (controller.signal.aborted) return;
      setTextPreview(payload.content);
    }).catch(error => {
      if (!controller.signal.aborted) {
        const message = error instanceof Error ? error.message : 'Could not preview this file.';
        setPreviewError(message); notify(message, 'error');
      }
    });
    return () => controller.abort();
  }, [previewRevision, request, selected, sessionId]);

  const selectedUrl = selected && `/api/native/files/sessions/${encodeURIComponent(sessionId)}/artifacts/${selected.path.split('/').map(encodeURIComponent).join('/')}`;

  async function rename(name: string) {
    if (!selected || !name.trim()) return;
    setSaving(true);
    try {
      await request(selectedUrl!, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: name.trim() }) });
      setRenaming(false); await load(); notify('File renamed.', 'success');
    } catch (error) { notify(error instanceof Error ? error.message : 'Could not rename this file.', 'error'); }
    finally { setSaving(false); }
  }

  async function remove() {
    if (!selected) return;
    setSaving(true);
    try {
      await request(selectedUrl!, { method: 'DELETE' });
      setDeleting(false); setSelected(undefined); await load(); notify('File deleted.', 'success');
    } catch (error) { notify(error instanceof Error ? error.message : 'Could not delete this file.', 'error'); }
    finally { setSaving(false); }
  }

  return <Sheet title="Files" onClose={onClose} isWide fillBody>
    <div {...stylex.props(styles.header)}>
      <div><h2 {...stylex.props(styles.title)}>Files</h2><p {...stylex.props(styles.subtitle)}>{items.length} {items.length === 1 ? 'file' : 'files'} from this conversation</p></div>
      <IconButton label="Close files" onClick={onClose}><X size={20} /></IconButton>
    </div>
    {isLoading && <p role="status" {...stylex.props(styles.empty)}>Loading…</p>}
    {!isLoading && items.length === 0 && <p {...stylex.props(styles.empty)}>No output files yet.</p>}
    {selected && <div {...stylex.props(styles.layout, items.length === 1 && styles.single)}>
      {items.length === 1 ? <div {...stylex.props(styles.fileCard)}><FileIdentity item={selected} /></div> :
        <div role="group" aria-label="Output files" {...stylex.props(styles.list)}>
          {items.map(item => <button type="button" key={item.path} aria-current={selected.path === item.path} {...stylex.props(styles.item, selected.path === item.path && styles.selectedItem)} onClick={() => setSelected(item)}><FileIdentity item={item} /></button>)}
        </div>}
      <div {...stylex.props(styles.preview)}>
        {selected.kind === 'image' && (onZoom ? <button type="button" aria-label={`Open ${selected.name}`} {...stylex.props(styles.mediaButton)} onClick={() => onZoom(selectedUrl!)}><img src={selectedUrl} alt={selected.name} {...stylex.props(styles.media)} /></button> : <img src={selectedUrl} alt={selected.name} {...stylex.props(styles.media)} />)}
        {selected.kind === 'pdf' && <iframe src={selectedUrl} title={selected.name} {...stylex.props(styles.frame)} />}
        {selected.kind === 'html' && <iframe src={selectedUrl} title={selected.name} sandbox="" {...stylex.props(styles.frame)} />}
        {selected.kind === 'text' && (previewError ? <PreviewError message={previewError} onRetry={() => setPreviewRevision(value => value + 1)} /> : <pre {...stylex.props(styles.code)}>{textPreview ?? 'Loading preview…'}</pre>)}
        {selected.kind === 'csv' && (previewError ? <PreviewError message={previewError} onRetry={() => setPreviewRevision(value => value + 1)} /> : <CsvPreview content={textPreview} />)}
        {selected.kind === 'binary' && <div {...stylex.props(styles.emptyPreview)}><File size={36} /><p {...stylex.props(styles.emptyText)}>This file cannot be previewed here.</p></div>}
      </div>
      <div data-file-actions="" {...stylex.props(styles.actions)}>
        <a href={`${selectedUrl}?download=true`} download={selected.name} {...stylex.props(styles.download)}><Download size={17} />Download</a>
        <Button size="compact" onClick={() => { void navigator.clipboard.writeText(selected.absolutePath).then(() => notify('File path copied.', 'success'), () => notify('Could not copy the file path.', 'error')); }}><Copy size={16} />Copy path</Button>
        <Button size="compact" onClick={() => setRenaming(true)}><Pencil size={16} />Rename</Button>
        <Button size="compact" onClick={() => setDeleting(true)}><Trash2 size={16} />Delete</Button>
      </div>
    </div>}
    <AnimatePresence>{isRenaming && selected && <Dialog title="Rename file" initialFocus={renameInput} onClose={() => setRenaming(false)}><form onSubmit={event => { event.preventDefault(); const data = new FormData(event.currentTarget); void rename(String(data.get('name') ?? '')); }}><label {...stylex.props(styles.label)}>File name<input ref={renameInput} name="name" defaultValue={selected.name} {...stylex.props(styles.input)} /></label><DialogActions><Button onClick={() => setRenaming(false)}>Cancel</Button><Button type="submit" variant="primary" disabled={isSaving}>Rename</Button></DialogActions></form></Dialog>}</AnimatePresence>
    <AnimatePresence>{isDeleting && selected && <Dialog title="Delete file?" onClose={() => setDeleting(false)}><DialogDescription>This permanently deletes {selected.name} from this conversation.</DialogDescription><DialogActions><Button onClick={() => setDeleting(false)}>Cancel</Button><Button variant="danger" disabled={isSaving} onClick={() => { void remove(); }}>Delete file</Button></DialogActions></Dialog>}</AnimatePresence>
  </Sheet>;
}

function FileIdentity({ item }: { item: Artifact }) {
  const Icon = item.kind === 'image' ? FileImage : item.kind === 'text' || item.kind === 'html' ? FileCode2 : FileText;
  return <><Icon size={20} strokeWidth={ICON_STROKE} aria-hidden="true" /><span {...stylex.props(styles.itemText)}>
    <strong title={item.path} {...stylex.props(styles.itemName)}>{item.name}</strong>
    <small {...stylex.props(styles.itemMeta)}>{formatBytes(item.bytes)} · {new Date(item.mtime).toLocaleString()}</small>
  </span></>;
}

function parseArtifacts(value: unknown) {
  if (!isRecord(value) || !Array.isArray(value.items)) return [];
  return value.items.flatMap((item): Artifact[] => {
    if (!isRecord(item) || typeof item.name !== 'string' || typeof item.path !== 'string' || typeof item.absolutePath !== 'string' || typeof item.bytes !== 'number' || typeof item.mtime !== 'number' || !isArtifactKind(item.kind)) return [];
    return [{ name: item.name, path: item.path, absolutePath: item.absolutePath, bytes: item.bytes, mtime: item.mtime, kind: item.kind }];
  });
}

function isArtifactKind(value: unknown): value is Artifact['kind'] {
  return ARTIFACT_KINDS.some(kind => kind === value);
}

function CsvPreview({ content }: { content?: string }) {
  if (content === undefined) return <p role="status" {...stylex.props(styles.empty)}>Loading preview…</p>;
  const rows = parseCsv(content).slice(0, 200);
  return <div {...stylex.props(styles.tableWrap)}><table {...stylex.props(styles.table)}><tbody>{rows.map((row, rowIndex) => <tr key={rowIndex}>{row.slice(0, 50).map((cell, cellIndex) => rowIndex === 0 ? <th key={cellIndex} {...stylex.props(styles.cell, styles.headingCell)}>{cell}</th> : <td key={cellIndex} {...stylex.props(styles.cell)}>{cell}</td>)}</tr>)}</tbody></table></div>;
}

function PreviewError({ message, onRetry }: { message: string; onRetry: () => void }) {
  return <div role="alert" {...stylex.props(styles.emptyPreview)}><FileText size={36} /><p {...stylex.props(styles.emptyText)}>{message}</p><Button size="compact" onClick={onRetry}>Try again</Button></div>;
}

function parseCsv(content: string) {
  const rows: string[][] = []; let row: string[] = []; let cell = ''; let quoted = false;
  for (let index = 0; index < content.length; index += 1) {
    const character = content[index];
    if (character === '"') { if (quoted && content[index + 1] === '"') { cell += '"'; index += 1; } else quoted = !quoted; }
    else if (character === ',' && !quoted) { row.push(cell); cell = ''; }
    else if ((character === '\n' || character === '\r') && !quoted) { if (character === '\r' && content[index + 1] === '\n') index += 1; row.push(cell); rows.push(row); row = []; cell = ''; if (rows.length === 200) break; }
    else cell += character;
  }
  if (cell || row.length) { row.push(cell); rows.push(row); }
  return rows;
}


const styles = stylex.create({
  header: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, marginBottom: 14 },
  title: { margin: 0, fontSize: '1.125rem', color: tokens.text },
  subtitle: { margin: '3px 0 0', fontSize: '.75rem', color: tokens.muted },
  actions: { gridColumn: '1 / -1', display: 'flex', flexWrap: 'wrap', gap: 6, '@media (max-width: 620px)': { display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0, 1fr))' } },
  layout: { flex: 1, display: 'grid', gridTemplateRows: 'minmax(120px, 1fr) auto', gridTemplateColumns: 'minmax(150px, .7fr) minmax(0, 1.4fr)', gap: 10, '@media (max-width: 620px)': { gridTemplateColumns: 'minmax(0, 1fr)', gridTemplateRows: 'auto minmax(120px, 1fr) auto' } },
  single: { gridTemplateColumns: 'minmax(0, 1fr)', gridTemplateRows: 'auto minmax(120px, 1fr) auto' },
  list: { alignSelf: 'start', overflowY: 'auto', maxHeight: 'min(28dvh, 280px)', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, borderRadius: 16 },
  fileCard: { display: 'flex', alignItems: 'center', gap: 12, padding: '12px 14px', color: tokens.text, backgroundColor: tokens.surface, borderRadius: 16, borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border },
  item: { display: 'flex', alignItems: 'center', width: '100%', minHeight: 58, gap: 10, padding: '8px 10px', borderWidth: 0, borderBottomWidth: 1, borderStyle: 'solid', borderColor: tokens.border, backgroundColor: 'transparent', color: tokens.muted, textAlign: 'left' },
  selectedItem: { backgroundColor: tokens.hover, color: tokens.primary },
  itemText: { display: 'flex', flex: 1, minWidth: 0, flexDirection: 'column', gap: 2 },
  itemName: { color: tokens.text, fontSize: '.8125rem', fontWeight: 550, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
  itemMeta: { color: tokens.muted, fontSize: '.6875rem', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
  preview: { display: 'flex', minWidth: 0, minHeight: 0, flexDirection: 'column', overflow: 'hidden', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, borderRadius: 16, backgroundColor: tokens.surface },
  download: { gridColumn: '1 / -1', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', minHeight: 44, padding: '8px 16px', gap: 6, borderRadius: 999, backgroundColor: tokens.primary, color: tokens.primaryForeground, fontSize: '.875rem', fontWeight: 600, textDecoration: 'none' },
  media: { width: '100%', height: '100%', minHeight: 0, objectFit: 'contain' },
  mediaButton: { display: 'block', flex: 1, minHeight: 0, width: '100%', padding: 0, overflow: 'hidden', borderWidth: 0, backgroundColor: 'transparent' },
  frame: { width: '100%', flex: 1, minHeight: 0, borderWidth: 0, backgroundColor: tokens.surface },
  code: { flex: 1, minHeight: 0, margin: 0, padding: 14, overflow: 'auto', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontFamily: 'var(--font-code)', fontSize: '.75rem', lineHeight: 1.45, color: tokens.text },
  tableWrap: { flex: 1, minHeight: 0, overflow: 'auto' },
  table: { borderCollapse: 'collapse', minWidth: '100%', color: tokens.text, fontFamily: 'var(--font-code)', fontSize: '.75rem' },
  cell: { maxWidth: 280, padding: '6px 8px', overflow: 'hidden', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, textAlign: 'left', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
  headingCell: { position: 'sticky', top: 0, backgroundColor: tokens.canvas, fontWeight: 650 },
  empty: { margin: 20, color: tokens.muted, fontSize: '.8125rem', textAlign: 'center' },
  emptyPreview: { display: 'grid', flex: 1, minHeight: 220, placeItems: 'center', alignContent: 'center', gap: 8, color: tokens.muted, textAlign: 'center' },
  emptyText: { margin: 0 },
  label: { display: 'flex', flexDirection: 'column', gap: 8, color: tokens.muted, fontSize: '.8125rem' },
  input: { width: '100%', minHeight: 44, padding: '10px 12px', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, borderRadius: 12, backgroundColor: tokens.canvas, color: tokens.text, fontSize: '1rem' },
});
