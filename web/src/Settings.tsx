import { Avatar } from './Avatar';
import { resizeUserPhoto, saveUserPhoto } from './userPhoto';
import { USER_NAME } from './persona';
import { APP_NAME } from './brand';
import { useCallback, useEffect, useState } from 'react';
import * as stylex from '@stylexjs/stylex';
import { ChevronRight, Download, RotateCw, SlidersHorizontal } from 'lucide-react';
import type { UseChat } from './types';
import { ICON_STROKE, styles as ui } from './ui';
import { Button } from './Button';
import { tokens } from './tokens.stylex';
import { formatRequestError } from './errors';
import { loadHaptics, setHaptics, supportsHaptics } from './haptics';
import { TEXT_SIZES, THEME_PRESETS, UI_FONTS, CODE_FONTS, ACCENT_COLORS, DEFAULT_ACCENT, type Appearance, type ThemeMode } from './theme';
import { useAutoRefresh } from './useAutoRefresh';
import type { PushNotifications } from './notifications';
import { parseHealth } from './responses';
import { useInstallOption } from './install';

type Health = ReturnType<typeof parseHealth>;

export function Settings({ userPhoto, onUserPhotoChange, chat, notify, notifications, isDarkMode, textSize, onTextSizeChange, onWorkspace, themeMode, onThemeModeChange, appearance, onAppearanceChange }: { userPhoto?: string; onUserPhotoChange: (photo: string) => void; chat: UseChat; notify: (text: string, kind?: 'error' | 'success') => void; notifications: PushNotifications; isDarkMode: boolean; textSize: number; onTextSizeChange: (size: number) => void; onWorkspace?: () => void; themeMode: ThemeMode; onThemeModeChange: (mode: ThemeMode) => void; appearance: Appearance; onAppearanceChange: (value: Appearance) => void }) {
  const [isSavingPhoto, setSavingPhoto] = useState(false);
  const defaultAccent = DEFAULT_ACCENT[isDarkMode ? 'dark' : 'light'];
  const isNativeIos = Boolean(window.__ASIDE_NATIVE_IOS__);
  const nativeHandler = window.webkit?.messageHandlers?.asideNative;
  const [token, setToken] = useState(''); const [isSaving, setSaving] = useState(false); const [health, setHealth] = useState<Health>(); const [error, setError] = useState('');
  const [browserStatus, setBrowserStatus] = useState<'checking' | 'connected' | 'unavailable'>('checking');
  const refresh = useCallback(async (signal: AbortSignal) => {
    const [healthResult, browserResult] = await Promise.allSettled([
      chat.request('/api/health', { cache: 'no-store', signal }).then(response => response.json()).then(parseHealth),
      chat.request('/api/tabs?refresh=true', { cache: 'no-store', signal }),
    ]);
    if (signal.aborted) return;
    setError('');
    if (healthResult.status === 'fulfilled') setHealth(healthResult.value);
    else { setHealth(undefined); setError('Could not check the connection.'); }
    setBrowserStatus(browserResult.status === 'fulfilled' ? 'connected' : 'unavailable');
    if (browserResult.status === 'rejected') setError(formatRequestError({ message: browserResult.reason instanceof Error ? browserResult.reason.message : undefined }));
  }, [chat.request]);
  useAutoRefresh(refresh, 5_000);
  return <div {...stylex.props(styles.content)}>
    <section><h3 {...stylex.props(styles.heading)}>Connection</h3><div {...stylex.props(styles.group)}>
      <div aria-label="Connection path" {...stylex.props(styles.chain)}>
        <span {...stylex.props(styles.node, styles.nodeOn)}>iPhone</span>
        <span aria-hidden="true" {...stylex.props(styles.line)} />
        <span {...stylex.props(styles.node, chat.isConnected && styles.nodeOn)}>Relay</span>
        <span aria-hidden="true" {...stylex.props(styles.line)} />
        <span {...stylex.props(styles.node, health?.asideApp && styles.nodeOn)}>Mac · Aside</span>
      </div>
      <div {...stylex.props(styles.statusRow)}><span>Bridge</span><span {...stylex.props(ui.muted)}>{chat.isConnected ? 'Connected' : 'Reconnecting…'}</span></div>
      <div {...stylex.props(styles.statusRow)}><span>Aside browser</span><span {...stylex.props(ui.muted)}>{health ? health.asideApp ? 'Running' : 'Not running' : error ? 'Unavailable' : 'Checking…'}</span></div>
      <div {...stylex.props(styles.statusRow)}><span>Browser</span><span {...stylex.props(ui.muted)}>{browserStatus === 'connected' ? 'Connected' : browserStatus === 'unavailable' ? 'Unavailable' : 'Checking…'}</span></div>
      {error && <p role="alert" {...stylex.props(ui.muted)}>{error}</p>}
      {health && !health.asideApp && <div {...stylex.props(styles.actions)}><Button onClick={async () => { try { await chat.request('/api/aside/launch', { method: 'POST' }); notify('Aside opened.', 'success'); } catch { notify('Could not open Aside.', 'error'); } }}>Open Aside</Button></div>}
    </div></section>
    {onWorkspace ? <section><h3 {...stylex.props(styles.heading)}>{APP_NAME}</h3><div {...stylex.props(styles.group)}><button type="button" {...stylex.props(styles.workspace)} onClick={onWorkspace}><SlidersHorizontal size={20} strokeWidth={ICON_STROKE} aria-hidden="true" /><span {...stylex.props(styles.workspaceText)}><strong>Workspace & preferences</strong><span {...stylex.props(ui.muted)}>Projects, routines, memory, connections, providers and native preferences</span></span><ChevronRight size={18} strokeWidth={ICON_STROKE} aria-hidden="true" /></button></div></section> : undefined}
    {(isNativeIos || nativeHandler) && <section {...stylex.props(styles.group)}>
      <button type="button" aria-label="This iPhone" {...stylex.props(styles.workspace)} disabled={!nativeHandler} onClick={() => nativeHandler?.postMessage('openDeviceSettings')}>
        <span {...stylex.props(styles.workspaceText)}><strong>This iPhone</strong><span {...stylex.props(ui.muted)}>Keychain pairing, signing profile &amp; reload</span></span>
        <ChevronRight size={18} aria-hidden="true" />
      </button>
    </section>}
    {isNativeIos && !chat.authError ? <p {...stylex.props(ui.muted)}>Paired via iPhone Keychain</p> : <section><h3 {...stylex.props(styles.heading)}>Access token</h3><div {...stylex.props(styles.group)}><p id="access-token-help" {...stylex.props(ui.muted)}>Only needed when your connection does not sign you in automatically.</p>
      <form onSubmit={async event => { event.preventDefault(); setSaving(true); try { if (await chat.saveToken(token)) setToken(''); } finally { setSaving(false); } }}><input {...stylex.props(ui.field)} type="password" value={token} autoComplete="off" aria-label="Access token" aria-describedby="access-token-help" placeholder="Paste your access token" onChange={event => setToken(event.target.value)} /><Button type="submit" variant="primary" {...stylex.props(styles.save)} disabled={isSaving || !token.trim()}>{isSaving ? 'Connecting…' : 'Connect'}</Button></form>
    </div></section>}
    <section><h3 {...stylex.props(styles.heading)}>Notifications</h3><div {...stylex.props(styles.group)}>
      <div {...stylex.props(styles.statusRow)}><span>Response notifications</span><span {...stylex.props(ui.muted)}>{isNativeIos ? 'iPhone Settings' : notifications.status === 'enabled' ? 'Enabled' : notifications.status === 'checking' ? 'Checking…' : notifications.status === 'denied' ? 'Blocked' : notifications.status === 'unavailable' ? 'Unavailable' : 'Off'}</span></div>
      <p {...stylex.props(ui.muted)}>{notifications.unavailableReason || (notifications.status === 'denied' ? `Allow notifications for ${APP_NAME} in your device settings.` : 'Get notified when a response finishes while you are away from the app. Tap a notification to open its conversation.')}</p>
      {notifications.status !== 'unavailable' && notifications.status !== 'denied' && <Button disabled={notifications.isUpdating || notifications.status === 'checking' || !chat.isReady || !!chat.authError} onClick={() => { void (notifications.status === 'enabled' ? notifications.disable() : notifications.enable()); }}>{notifications.isUpdating ? 'Updating…' : notifications.status === 'enabled' ? 'Turn off notifications' : 'Enable notifications'}</Button>}
    </div></section>
    <section><h3 {...stylex.props(styles.heading)}>Chat profile</h3><div {...stylex.props(styles.group)}>
      <div {...stylex.props(styles.profile)}><Avatar name={USER_NAME} photo={userPhoto} /><strong>{USER_NAME}</strong></div>
      <label {...stylex.props(styles.photoPicker)}>Chat photo<input type="file" accept="image/*" disabled={isSavingPhoto} onChange={async event => {
        const file = event.currentTarget.files?.[0];
        event.currentTarget.value = '';
        if (!file) return;
        setSavingPhoto(true);
        try {
          const photo = await resizeUserPhoto(file);
          if (saveUserPhoto(photo)) onUserPhotoChange(photo);
          else notify('Could not save your photo on this device.', 'error');
        } catch { notify('Could not read this photo. Try another image.', 'error'); }
        finally { setSavingPhoto(false); }
      }} /></label>
    </div></section>
    <section><h3 {...stylex.props(styles.heading)}>Appearance</h3><div {...stylex.props(styles.group)}><div role="radiogroup" aria-label="Theme mode" {...stylex.props(styles.segmented)}>{(['light', 'dark', 'system'] as const).map(mode => <button key={mode} type="button" role="radio" aria-checked={themeMode === mode} {...stylex.props(styles.segment, themeMode === mode && styles.segmentOn)} onClick={() => onThemeModeChange(mode)}>{mode === 'light' ? 'Light' : mode === 'dark' ? 'Dark' : 'System'}</button>)}</div>
      <div {...stylex.props(styles.statusRow)}><label htmlFor="text-size">Text size</label><select id="text-size" value={textSize} onChange={event => onTextSizeChange(Number(event.target.value))} {...stylex.props(styles.textSize)}>{TEXT_SIZES.map(size => <option key={size} value={size}>{size}%</option>)}</select></div>
      {(['light', 'dark'] as const).map(scheme => { const selected = scheme === 'light' ? appearance.lightPreset : appearance.darkPreset; const choose = (id: string) => onAppearanceChange({ ...appearance, [scheme === 'light' ? 'lightPreset' : 'darkPreset']: id }); return <div key={scheme}>
        <div role="group" aria-label={scheme === 'light' ? 'Light theme previews' : 'Dark theme previews'} {...stylex.props(styles.themeCards)}>{[{ id: 'relay', name: scheme === 'dark' ? 'Nocturne' : 'Alabaster', background: scheme === 'light' ? '#f9f7f2' : '#141210', foreground: scheme === 'light' ? '#1b1916' : '#f0ebe1', accent: DEFAULT_ACCENT[scheme] }, ...THEME_PRESETS.filter(preset => preset.scheme === scheme)].slice(0, 12).map(preset => <button key={preset.id} type="button" aria-pressed={selected === preset.id} aria-label={`${preset.name} ${scheme} theme`} {...stylex.props(styles.themeCard)} onClick={() => choose(preset.id)}><span aria-hidden="true" {...stylex.props(styles.swatchCard, selected === preset.id && styles.swatchCardOn)} style={{ backgroundColor: preset.background }}><i {...stylex.props(styles.stripe)} style={{ backgroundColor: preset.accent, width: '60%' }} /><i {...stylex.props(styles.stripe)} style={{ backgroundColor: preset.foreground, opacity: .35 }} /><i {...stylex.props(styles.stripe)} style={{ backgroundColor: preset.foreground, opacity: .2, width: '70%' }} /></span><span {...stylex.props(styles.themeName)}>{preset.name}</span></button>)}</div>
        <div {...stylex.props(styles.statusRow)}><label htmlFor={scheme + '-theme'}>{scheme === 'light' ? 'Light theme' : 'Dark theme'}</label><select id={scheme + '-theme'} value={scheme === 'light' ? appearance.lightPreset : appearance.darkPreset} onChange={event => onAppearanceChange({ ...appearance, [scheme === 'light' ? 'lightPreset' : 'darkPreset']: event.target.value })} {...stylex.props(styles.textSize)}><option value="relay">{scheme === 'dark' ? 'Nocturne' : 'Alabaster'}</option>{scheme === 'dark' && <option value="relay-wallpaper">Relay wallpaper</option>}{THEME_PRESETS.filter(preset => preset.scheme === scheme).map(preset => <option key={preset.id} value={preset.id}>{preset.name}</option>)}</select></div></div>; })}
      <div {...stylex.props(styles.statusRow)}><label htmlFor="primary-color">Primary color</label><div {...stylex.props(styles.colors)}><button type="button" {...stylex.props(styles.resetColor)} disabled={!appearance.accent} onClick={() => onAppearanceChange({ ...appearance, accent: '' })}>Theme default</button><input id="primary-color" type="color" value={appearance.accent || THEME_PRESETS.find(preset => preset.id === (isDarkMode ? appearance.darkPreset : appearance.lightPreset))?.accent || defaultAccent} onChange={event => onAppearanceChange({ ...appearance, accent: event.target.value })} {...stylex.props(styles.colorPicker)} /></div></div>
      <div role="group" aria-label="Primary color presets" {...stylex.props(styles.swatches)}>{[defaultAccent, ...ACCENT_COLORS].map(color => <button key={color} type="button" aria-label={'Primary color ' + color} aria-pressed={appearance.accent === color} onClick={() => onAppearanceChange({ ...appearance, accent: color })} {...stylex.props(styles.swatch, appearance.accent === color && styles.selectedSwatch)} style={{ backgroundColor: color }} />)}</div>
      {([{ key: 'uiFont', label: 'UI font', fonts: UI_FONTS }, { key: 'contentFont', label: 'Content font', fonts: UI_FONTS }, { key: 'codeFont', label: 'Code font', fonts: CODE_FONTS }] as const).map(({ key, label, fonts }) => <div key={key} {...stylex.props(styles.statusRow)}><label htmlFor={key}>{label}</label><select id={key} value={appearance[key]} onChange={event => onAppearanceChange({ ...appearance, [key]: event.target.value })} {...stylex.props(styles.textSize)}>{fonts.map(font => <option key={font.id} value={font.id}>{font.name}</option>)}</select></div>)}
      <p {...stylex.props(ui.muted)}>The interface, messages and code can each use a different font.</p></div></section>
    <section><h3 {...stylex.props(styles.heading)}>App</h3><div {...stylex.props(styles.group)}><HapticsSetting /><p {...stylex.props(ui.muted)}>Reload to pick up an update or recover a stuck screen. Your conversations stay on the Mac.</p><div {...stylex.props(styles.actions)}><Button onClick={() => location.reload()}><RotateCw size={16} aria-hidden="true" />Reload app</Button></div><InstallApp /><ViewportReadout /></div></section>
  </div>;
}

/** Offers the Install app button where the browser supports it, and the Share sheet steps on iPhone. */
function InstallApp() {
  const option = useInstallOption();
  if (!option) return null;
  if (option.kind === 'ios') return <p {...stylex.props(ui.muted)} data-install-hint="">To install {APP_NAME}, tap Share in Safari, then Add to Home Screen.</p>;
  return <div {...stylex.props(styles.actions)}><Button onClick={() => { option.install().catch(() => { }); }}><Download size={16} aria-hidden="true" />Install app</Button></div>;
}

/** Live screen measurements, so a gap at the bottom of the phone screen can be diagnosed from a screenshot. */
function ViewportReadout() {
  const [text, setText] = useState('');
  useEffect(() => {
    const probe = document.createElement('div');
    probe.style.cssText = 'position:fixed;left:0;bottom:0;width:0;height:0;padding-bottom:env(safe-area-inset-bottom);visibility:hidden;pointer-events:none';
    document.body.append(probe);
    const update = () => {
      const standalone = Boolean(Reflect.get(navigator, 'standalone')) || !!window.matchMedia?.('(display-mode: standalone)').matches;
      const safe = Math.round(parseFloat(getComputedStyle(probe).paddingBottom) || 0);
      const display = Reflect.get(window, 'screen') as Screen | undefined;
      setText(`Screen ${display?.width ?? '?'}×${display?.height ?? '?'} · window ${window.innerWidth}×${window.innerHeight} · visible ${Math.round(window.visualViewport?.height ?? window.innerHeight)} · bottom inset ${safe} · ${standalone ? 'Home Screen app' : 'browser tab'}`);
    };
    update();
    window.visualViewport?.addEventListener('resize', update);
    window.addEventListener('resize', update);
    return () => { probe.remove(); window.visualViewport?.removeEventListener('resize', update); window.removeEventListener('resize', update); };
  }, []);
  return <p {...stylex.props(ui.muted)} data-viewport-readout="">{text}</p>;
}

const styles = stylex.create({
  profile: { display: 'flex', alignItems: 'center', gap: 10, padding: '10px 0' },
  photoPicker: { display: 'grid', gap: 6, paddingBottom: 10, color: tokens.muted, fontSize: '.875rem' },
  chain: { display: 'flex', alignItems: 'center', padding: '16px 0', gap: 4 },
  line: { flex: 1, height: 1, backgroundColor: tokens.muted },
  node: { padding: '5px 8px', borderRadius: 16, borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, color: tokens.muted, fontSize: '.75rem', fontWeight: 600 },
  nodeOn: { backgroundColor: tokens.primary, color: tokens.primaryForeground },
  content: { display: 'flex', flexDirection: 'column', gap: 26 },
  group: { display: 'flex', flexDirection: 'column', padding: '4px 16px', borderRadius: 18, backgroundColor: tokens.surface },
  heading: { fontSize: '0.75rem', fontWeight: 600, letterSpacing: '.04em', textTransform: 'uppercase', color: tokens.muted, margin: '0 4px 8px' },
  statusRow: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 12, minHeight: 44, paddingTop: 6, paddingBottom: 6, borderBottomWidth: { default: 1, ':last-child': 0 }, borderBottomStyle: 'solid', borderBottomColor: tokens.border, fontSize: '0.9375rem', overflowWrap: 'anywhere' },
  colors: { display: 'flex', alignItems: 'center', gap: 10 },
  resetColor: { borderWidth: 0, backgroundColor: 'transparent', color: tokens.muted, fontSize: '.75rem', minHeight: 44, padding: '0 8px' },
  colorPicker: { width: 44, height: 44, padding: 4, borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, borderRadius: 12, backgroundColor: tokens.surface },
  swatches: { display: 'flex', flexWrap: 'wrap', gap: 10, paddingTop: 12, paddingBottom: 12 },
  swatch: { width: 44, height: 44, borderRadius: '50%', borderWidth: 3, borderStyle: 'solid', borderColor: 'transparent', boxShadow: '0 0 0 1px var(--border)' },
  selectedSwatch: { borderColor: tokens.text },
  textSize: { appearance: 'none', height: 44, minWidth: 44, maxWidth: '100%', borderWidth: 0, padding: '0 24px 0 8px',
    backgroundImage: `url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='8' viewBox='0 0 12 8'%3E%3Cpath d='m1 1 5 5 5-5' fill='none' stroke='%23888' stroke-width='1.5'/%3E%3C/svg%3E")`,
    backgroundPosition: 'right 6px center', backgroundRepeat: 'no-repeat', borderRadius: 12, backgroundColor: tokens.surface, color: tokens.text },
  actions: { display: 'flex', gap: 8, marginTop: 8, marginBottom: 12 },
  save: { width: '100%', marginTop: 12 },
  segmented: { display: 'flex', margin: '10px 0', padding: 3, borderRadius: 12, backgroundColor: tokens.hover },
  segment: { flex: 1, minHeight: 44, borderWidth: 0, borderRadius: 10, backgroundColor: 'transparent', color: tokens.muted, fontFamily: tokens.font, fontSize: '.875rem', fontWeight: 600 },
  segmentOn: { backgroundColor: tokens.primary, color: tokens.primaryForeground, boxShadow: '0 1px 4px rgb(0 0 0 / .14)' },
  themeCards: { display: 'flex', gap: 10, overflowX: 'auto', padding: '12px 2px 6px', scrollSnapType: 'x mandatory', touchAction: 'pan-x pan-y' },
  themeCard: { flexShrink: 0, width: 76, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 6, borderWidth: 0, padding: 0, backgroundColor: 'transparent', color: tokens.muted, fontFamily: tokens.font, fontSize: '.75rem', scrollSnapAlign: 'start' },
  swatchCard: { display: 'flex', flexDirection: 'column', gap: 5, width: 76, height: 92, padding: '10px 8px', borderRadius: 16, borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border },
  swatchCardOn: { outlineWidth: 2.5, outlineStyle: 'solid', outlineColor: tokens.text, outlineOffset: 2 },
  stripe: { display: 'block', height: 7, borderRadius: 4 },
  themeName: { maxWidth: '100%', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
  workspace: { display: 'flex', alignItems: 'center', gap: 12, width: '100%', minHeight: 64, padding: '10px 0', borderWidth: 0, borderRadius: 0, backgroundColor: 'transparent', color: tokens.text, textAlign: 'left' },
  workspaceText: { display: 'flex', flex: 1, minWidth: 0, flexDirection: 'column', gap: 2, overflowWrap: 'anywhere' },
});

function HapticsSetting() {
  const [isEnabled, setEnabled] = useState(loadHaptics);
  if (!supportsHaptics()) return null;
  return <label {...stylex.props(styles.statusRow)}><span>Haptic feedback</span><input type="checkbox" {...{ switch: '' }} checked={isEnabled} onChange={event => { const value = event.currentTarget.checked; setEnabled(value); setHaptics(value); }} /></label>;
}
