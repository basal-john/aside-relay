import { escapeTabField, parseUrl } from './browser';
import { isRecord } from './responses';
import { formatBytes } from './format';
import type { UseChat } from './types';
import { useEffect, useState } from 'react';
import * as stylex from '@stylexjs/stylex';
import { ArrowLeft, AtSign, Camera, ChevronRight, File, Folder, FolderOpen, Globe2, Image as ImageIcon, Search, Sparkles, X } from 'lucide-react';
import { Button } from './Button';
import { Sheet, ICON_STROKE, IconButton } from './ui';
import { tokens } from './tokens.stylex';

export type ContextReference = { kind: 'tab' | 'file' | 'folder' | 'skill'; label: string; value: string };
export type ContextSkill = { name: string; path: string; description?: string };

type NativeRoot = { id: string; name: string; path: string };
type NativeEntry = { name: string; path: string; absolutePath: string; kind: 'file' | 'folder'; bytes?: number; mime?: string };
type Tab = { targetId: string; title: string; url: string };
type PickerLocation = { root: NativeRoot; path: string; sessionId?: string };

export function tabReference(tab: Tab): ContextReference {
  return { kind: 'tab', label: tab.title || tab.url, value: `[@tab "${escapeTabField(tab.title || 'Untitled tab')}"](${escapeTabField(tab.url)})` };
}

function requestTabs(request: UseChat['request'], sessionId: string | undefined, signal: AbortSignal) {
  const query = sessionId ? `?session=${encodeURIComponent(sessionId)}` : '';
  return request('/api/tabs' + query, { signal }).then(response => response.json()).then(parseTabs);
}

/** Offers device uploads and one-tap attachment of a live Mac tab. */
export function AttachSheet({ hasCamera, request, sessionId, onSelectContext, onPhotos, onCamera, onFiles, onFolder, onContext, onClose }: {
  hasCamera: boolean;
  request?: UseChat['request'];
  sessionId?: string;
  onSelectContext?: (reference: ContextReference) => void;
  onPhotos: () => void;
  onCamera: () => void;
  onFiles: () => void;
  onFolder: () => void;
  onContext: () => void;
  onClose: () => void;
}) {
  const [tabs, setTabs] = useState<Tab[]>([]);
  useEffect(() => {
    setTabs([]);
    if (!request) return;
    const controller = new AbortController();
    requestTabs(request, sessionId, controller.signal).then(items => {
      if (!controller.signal.aborted) setTabs(items.slice(0, 3));
    }).catch(() => undefined);
    return () => controller.abort();
  }, [request, sessionId]);

  const tiles = [
    { label: 'Photos', Icon: ImageIcon, open: onPhotos },
    ...(hasCamera ? [{ label: 'Camera', Icon: Camera, open: onCamera }] : []),
    { label: 'Files', Icon: File, open: onFiles },
    { label: 'Folder', Icon: FolderOpen, open: onFolder },
  ];
  return <Sheet title="Add to message" onClose={onClose}>
    <div {...stylex.props(styles.header)}>
      <h2 {...stylex.props(styles.title)}>Add to message</h2>
      <IconButton label="Close add sheet" onClick={onClose}><X size={18} /></IconButton>
    </div>
    <div {...stylex.props(styles.tiles)}>
      {tiles.map(({ label, Icon, open }) => <button key={label} type="button" {...stylex.props(styles.tile)} onClick={() => { open(); onClose(); }}>
        <Icon size={22} strokeWidth={ICON_STROKE} aria-hidden="true" />{label}
      </button>)}
    </div>
    {tabs.length > 0 && onSelectContext && <section aria-label="Live from your Mac">
      <h3 {...stylex.props(styles.sectionTitle)}>Live from your Mac</h3>
      <div {...stylex.props(styles.liveTabs)}>{tabs.map(tab => <div key={tab.targetId} {...stylex.props(styles.tabRow)}>
        <Globe2 size={18} strokeWidth={ICON_STROKE} aria-hidden="true" />
        <span {...stylex.props(styles.rowText)}><strong {...stylex.props(styles.rowTitle)}>{tab.title || 'Untitled tab'}</strong>
          <small {...stylex.props(styles.rowMeta)}>{parseUrl(tab.url)?.hostname}</small>
        </span>
        <Button size="compact" variant="primary" aria-label={'Add ' + (tab.title || tab.url)} onClick={() => { onSelectContext(tabReference(tab)); onClose(); }}>+ Add</Button>
      </div>)}</div>
    </section>}
    <button type="button" {...stylex.props(styles.browse)} onClick={onContext}>
      <AtSign size={20} strokeWidth={ICON_STROKE} aria-hidden="true" />All tabs, Mac files &amp; skills<ChevronRight size={16} aria-hidden="true" {...stylex.props(styles.attachChevron)} />
    </button>
  </Sheet>;
}

export function ContextPicker({ request, sessionId, skills = [], onSelect, onClose }: {
  request: UseChat['request'];
  sessionId?: string;
  skills?: ContextSkill[];
  onSelect: (reference: ContextReference) => void;
  onClose: () => void;
}) {
  const [query, setQuery] = useState('');
  const [roots, setRoots] = useState<NativeRoot[]>([]);
  const [tabs, setTabs] = useState<Tab[]>([]);
  const [nativeSkills, setNativeSkills] = useState<ContextSkill[]>([]);
  const [location, setLocation] = useState<PickerLocation>();
  const [entries, setEntries] = useState<NativeEntry[]>([]);
  const [error, setError] = useState('');
  const [contextSessionId, setContextSessionId] = useState(sessionId);
  const [isLoadingContext, setLoadingContext] = useState(true);
  const [isLoadingEntries, setLoadingEntries] = useState(false);
  const activeLocation = location?.sessionId === sessionId ? location : undefined;

  useEffect(() => {
    const controller = new AbortController();
    const session = sessionId ? `?session=${encodeURIComponent(sessionId)}` : '';
    setLoadingContext(true);
    setError('');
    setRoots([]);
    setTabs([]);
    setLocation(current => current?.sessionId === sessionId ? current : undefined);
    setEntries([]);
    Promise.all([
      request(`/api/native/files/roots${session}`, { signal: controller.signal }).then(response => response.json()),
      requestTabs(request, sessionId, controller.signal),
      request('/api/native/workspace/skills', { signal: controller.signal }).then(response => response.json()).catch(() => []),
    ]).then(([rootPayload, tabPayload, skillPayload]) => {
      if (controller.signal.aborted) return;
      setRoots(parseRoots(rootPayload));
      setTabs(tabPayload);
      setNativeSkills(parseSkills(skillPayload));
      setContextSessionId(sessionId);
      setError('');
    }).catch(reason => {
      if (!controller.signal.aborted) { setContextSessionId(sessionId); setError(reason instanceof Error ? reason.message : 'Could not load context.'); }
    }).finally(() => { if (!controller.signal.aborted) setLoadingContext(false); });
    return () => controller.abort();
  }, [request, sessionId]);

  useEffect(() => {
    if (!activeLocation) { setEntries([]); setLoadingEntries(false); return; }
    const controller = new AbortController();
    const params = new URLSearchParams({ root: activeLocation.root.id, path: activeLocation.path });
    if (sessionId) params.set('session', sessionId);
    setEntries([]);
    setError('');
    setLoadingEntries(true);
    request(`/api/native/files/browse?${params}`, { signal: controller.signal }).then(response => response.json()).then(payload => {
      if (controller.signal.aborted) return;
      setEntries(parseEntries(payload)); setError('');
    }).catch(reason => {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : 'Could not open this folder.');
    }).finally(() => { if (!controller.signal.aborted) setLoadingEntries(false); });
    return () => controller.abort();
  }, [activeLocation, request, sessionId]);

  const normalizedQuery = query.trim().toLocaleLowerCase();
  const isCurrentContext = contextSessionId === sessionId;
  const visibleRoots = (isCurrentContext ? roots : []).filter(root => root.name.toLocaleLowerCase().includes(normalizedQuery));
  const visibleTabs = (isCurrentContext ? tabs : []).filter(tab => `${tab.title} ${tab.url}`.toLocaleLowerCase().includes(normalizedQuery));
  const selectableSkills = [...nativeSkills, ...skills].filter((skill, index, items) => items.findIndex(item => item.path === skill.path) === index);
  const visibleSkills = selectableSkills.filter(skill => `${skill.name} ${skill.description ?? ''}`.toLocaleLowerCase().includes(normalizedQuery));
  const visibleEntries = entries.filter(entry => entry.name.toLocaleLowerCase().includes(normalizedQuery));
  const isLoading = activeLocation ? isLoadingEntries : isLoadingContext || !isCurrentContext;

  function choose(reference: ContextReference) { onSelect(reference); onClose(); }
  function openLocation(next?: PickerLocation) {
    setQuery(''); setEntries([]); setError(''); setLoadingEntries(!!next); setLocation(next);
  }

  return <Sheet title="Tabs, Mac files and skills" onClose={onClose} isWide>
    <div {...stylex.props(styles.header)}>
      <div {...stylex.props(styles.titleRow)}>{activeLocation && <button type="button" aria-label="Back" {...stylex.props(styles.iconButton)} onClick={() => {
        if (!activeLocation.path) { openLocation(); return; }
        openLocation({ ...activeLocation, path: activeLocation.path.split('/').slice(0, -1).join('/') });
      }}><ArrowLeft size={20} strokeWidth={ICON_STROKE} /></button>}<div><h2 {...stylex.props(styles.title)}>{activeLocation ? activeLocation.root.name : 'Tabs, Mac files and skills'}</h2>{activeLocation?.path && <p {...stylex.props(styles.path)}>{activeLocation.path}</p>}</div></div>
    </div>
    <label {...stylex.props(styles.search)}><Search size={18} strokeWidth={ICON_STROKE} aria-hidden="true" /><span {...stylex.props(styles.srOnly)}>Search context</span><input autoFocus value={query} placeholder="Search tabs, files, and skills" {...stylex.props(styles.searchInput)} onChange={event => setQuery(event.target.value)} /></label>
    {error && <p role="status" {...stylex.props(styles.error)}>{error}</p>}
    <div {...stylex.props(styles.list)}>
      {activeLocation ? visibleEntries.map(entry => <div key={entry.path} {...stylex.props(styles.entry)}><button type="button" {...stylex.props(styles.entryMain)} onClick={() => {
        if (entry.kind === 'folder') { openLocation({ ...activeLocation, path: entry.path }); return; }
        choose({ kind: 'file', label: entry.name, value: `[@file](${entry.absolutePath})` });
      }}>{entry.kind === 'folder' ? <Folder size={19} /> : <File size={19} />}<span {...stylex.props(styles.rowText)}><strong {...stylex.props(styles.rowTitle)}>{entry.name}</strong><small {...stylex.props(styles.rowMeta)}>{entry.kind === 'folder' ? 'Folder' : entry.bytes == null ? 'File' : formatBytes(entry.bytes)}</small></span></button>{entry.kind === 'folder' && <Button size="compact" onClick={() => choose({ kind: 'folder', label: entry.name, value: `[@folder](${entry.absolutePath})` })}>Add</Button>}</div>) : <>
        {visibleRoots.map(root => <button type="button" key={root.id} {...stylex.props(styles.row)} onClick={() => openLocation({ root, path: '', sessionId })}><Folder size={19} /><span {...stylex.props(styles.rowText)}><strong {...stylex.props(styles.rowTitle)}>{root.name}</strong><small {...stylex.props(styles.rowMeta)}>{root.path}</small></span></button>)}
        {visibleTabs.map(tab => <button type="button" key={tab.targetId} {...stylex.props(styles.row)} onClick={() => choose(tabReference(tab))}><Globe2 size={19} /><span {...stylex.props(styles.rowText)}><strong {...stylex.props(styles.rowTitle)}>{tab.title || 'Untitled tab'}</strong><small {...stylex.props(styles.rowMeta)}>{tab.url}</small></span></button>)}
        {visibleSkills.map(skill => <button type="button" key={skill.path} {...stylex.props(styles.row)} onClick={() => choose({ kind: 'skill', label: skill.name, value: `[@skill "${skill.name}"](${skill.path})` })}><Sparkles size={19} /><span {...stylex.props(styles.rowText)}><strong {...stylex.props(styles.rowTitle)}>{skill.name}</strong><small {...stylex.props(styles.rowMeta)}>{skill.description || skill.path}</small></span></button>)}
      </>}
      {!isLoading && !error && (activeLocation ? visibleEntries.length === 0 : visibleRoots.length + visibleTabs.length + visibleSkills.length === 0) && <p {...stylex.props(styles.empty)}>No matching context.</p>}
      {isLoading && <p role="status" {...stylex.props(styles.empty)}>Loading…</p>}
    </div>
  </Sheet>;
}

function parseRoots(value: unknown) {
  if (!isRecord(value) || !Array.isArray(value.items)) return [];
  return value.items.flatMap((item): NativeRoot[] => isRecord(item) && typeof item.id === 'string' && typeof item.name === 'string' && typeof item.path === 'string' ? [{ id: item.id, name: item.name, path: item.path }] : []);
}

function parseTabs(value: unknown) {
  if (!isRecord(value) || !Array.isArray(value.tabs)) return [];
  return value.tabs.flatMap((item): Tab[] => isRecord(item) && typeof item.targetId === 'string' && typeof item.url === 'string' ? [{ targetId: item.targetId, title: typeof item.title === 'string' ? item.title : '', url: item.url }] : []);
}

function parseEntries(value: unknown) {
  if (!isRecord(value) || !Array.isArray(value.items)) return [];
  return value.items.flatMap((item): NativeEntry[] => isRecord(item) && typeof item.name === 'string' && typeof item.path === 'string' && typeof item.absolutePath === 'string' && (item.kind === 'file' || item.kind === 'folder') ? [{ name: item.name, path: item.path, absolutePath: item.absolutePath, kind: item.kind, bytes: typeof item.bytes === 'number' ? item.bytes : undefined, mime: typeof item.mime === 'string' ? item.mime : undefined }] : []);
}

export function parseSkills(value: unknown) {
  const items = Array.isArray(value) ? value : isRecord(value) && Array.isArray(value.items) ? value.items : [];
  return items.flatMap((item): ContextSkill[] => isRecord(item) && item.enabled !== false && typeof item.name === 'string' && typeof item.path === 'string' ? [{ name: item.name, path: item.path, description: typeof item.description === 'string' ? item.description : undefined }] : []);
}


const styles = stylex.create({
  header: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, marginBottom: 14 },
  titleRow: { display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 },
  title: { margin: 0, fontSize: '1.125rem', lineHeight: 1.3, color: tokens.text },
  path: { margin: '2px 0 0', maxWidth: 320, color: tokens.muted, fontSize: '.75rem', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
  iconButton: { display: 'grid', placeItems: 'center', width: 44, height: 44, flexShrink: 0, borderWidth: 0, borderRadius: '50%', color: tokens.text, backgroundColor: 'transparent' },
  search: { display: 'flex', alignItems: 'center', gap: 8, minHeight: 44, padding: '0 12px', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, borderRadius: 14, backgroundColor: tokens.surface, color: tokens.muted },
  searchInput: { width: '100%', minWidth: 0, borderWidth: 0, padding: 0, backgroundColor: 'transparent', color: tokens.text, fontSize: '.9375rem' },
  list: { display: 'flex', flexDirection: 'column', minHeight: 180, maxHeight: 'min(60dvh, 560px)', marginTop: 12, overflowY: 'auto', overscrollBehavior: 'contain' },
  row: { display: 'flex', alignItems: 'center', width: '100%', minHeight: 56, gap: 12, padding: '8px 10px', borderWidth: 0, borderBottomWidth: 1, borderStyle: 'solid', borderColor: tokens.border, backgroundColor: 'transparent', color: tokens.muted, textAlign: 'left' },
  entry: { display: 'flex', alignItems: 'center', width: '100%', minHeight: 56, gap: 6, paddingRight: 8, borderBottomWidth: 1, borderBottomStyle: 'solid', borderBottomColor: tokens.border },
  entryMain: { display: 'flex', flex: 1, alignItems: 'center', minWidth: 0, minHeight: 55, gap: 12, padding: '8px 10px', borderWidth: 0, backgroundColor: 'transparent', color: tokens.muted, textAlign: 'left' },
  rowText: { display: 'flex', flex: 1, minWidth: 0, flexDirection: 'column', gap: 2, color: tokens.text, overflow: 'hidden' },
  rowTitle: { fontSize: '.875rem', fontWeight: 550, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
  rowMeta: { fontSize: '.75rem', color: tokens.muted, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
  empty: { margin: '24px 0', color: tokens.muted, fontSize: '.875rem', textAlign: 'center' },
  error: { margin: '10px 0 0', color: tokens.danger, fontSize: '.8125rem' },
  tiles: { display: 'grid', gridAutoFlow: 'column', gridAutoColumns: 'minmax(64px, 1fr)', gap: 6 },
  tile: { display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 7, aspectRatio: '1', minHeight: 64, padding: 2, borderWidth: 0, borderRadius: 16, backgroundColor: { default: tokens.tile, ':hover': tokens.hover }, color: tokens.text, fontSize: '.8125rem' },
  sectionTitle: { margin: '18px 2px 6px', fontSize: '.8125rem', fontWeight: 550, color: tokens.muted },
  liveTabs: { overflow: 'hidden', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, borderRadius: 16, backgroundColor: tokens.surface },
  tabRow: { display: 'flex', alignItems: 'center', gap: 10, padding: '7px 10px', color: tokens.muted, ':not(:last-child)': { borderBottomWidth: 1, borderBottomStyle: 'solid', borderBottomColor: tokens.border } },
  browse: { display: 'flex', alignItems: 'center', gap: 10, width: '100%', minHeight: 52, marginTop: 10, padding: '8px 12px', borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, borderRadius: 16, backgroundColor: { default: tokens.surface, ':hover': tokens.hover }, color: tokens.text, textAlign: 'left', fontSize: '.875rem' },
  attachChevron: { marginLeft: 'auto', color: tokens.muted },
  srOnly: { position: 'absolute', width: 1, height: 1, padding: 0, margin: -1, overflow: 'hidden', clip: 'rect(0, 0, 0, 0)', whiteSpace: 'nowrap', borderWidth: 0 },
});
