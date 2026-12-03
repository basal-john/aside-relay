import { createContext, useContext, useEffect, useState } from 'react';
import * as stylex from '@stylexjs/stylex';
import { tokens } from './tokens.stylex';
import { isHapticTrigger } from './haptics';

export type Tab = 'home' | 'chats' | 'browser' | 'settings';

/** Present while a top-level phone page (Home, Chats, Tabs, Settings) is rendering, so its container draws the tab bar. */
export const TabContext = createContext<{ current: Tab; chatCount: number; tabCount: number; keyboardOpen: boolean; select: (tab: Tab) => void } | undefined>(undefined);

export const PHONE_QUERY = '(max-width: 820px)';

/** Tracks whether the viewport is phone-sized, matching the drawer breakpoint in App. */
export function useIsPhone() {
  const [matches, setMatches] = useState(() => matchMedia(PHONE_QUERY).matches);
  useEffect(() => {
    const media = matchMedia(PHONE_QUERY);
    const update = () => setMatches(media.matches);
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  }, []);
  return matches;
}

const TABS: { id: Tab; label: string }[] = [
  { id: 'home', label: 'Home' },
  { id: 'chats', label: 'Chats' },
  { id: 'browser', label: 'Tabs' },
  { id: 'settings', label: 'Settings' },
];

/** Floating bottom navigation for the phone layout. Renders nothing outside a TabContext or on wide screens. */
export function TabBar() {
  const tabs = useContext(TabContext);
  const isPhone = useIsPhone();
  if (!tabs || !isPhone || tabs.keyboardOpen) return undefined;
  return <nav data-mobile-dock="" aria-label="App" {...stylex.props(styles.bar)}>
    {TABS.map(tab => {
      const isCurrent = tab.id === tabs.current;
      return <button key={tab.id} type="button" aria-current={isCurrent ? 'page' : undefined} {...stylex.props(styles.tab, isCurrent && styles.current)} onClick={event => {
        if (isCurrent) return;
        if (isHapticTrigger(event.target)) window.setTimeout(() => tabs.select(tab.id), 0);
        else tabs.select(tab.id);
      }}>
        <span>{tab.label}{tab.id === 'chats' ? ' ' + tabs.chatCount : tab.id === 'browser' ? ' ' + tabs.tabCount : ''}</span>
      </button>;
    })}
  </nav>;
}

const styles = stylex.create({
  bar: { position: 'absolute', left: 'max(12px, env(safe-area-inset-left))', right: 'max(12px, env(safe-area-inset-right))', bottom: 'max(6px, env(safe-area-inset-bottom))', zIndex: 4, display: 'flex', alignItems: 'center', height: 52, padding: 3, borderRadius: 999, backgroundColor: tokens.surfaceElevated, borderWidth: 1, borderStyle: 'solid', borderColor: tokens.controlBorder },
  tab: { flex: 1, height: '100%', minWidth: 0, borderWidth: 0, borderRadius: 999, padding: '0 4px', backgroundColor: 'transparent', color: tokens.muted, fontSize: '.75rem', fontWeight: 600 },
  current: { color: tokens.canvas, backgroundColor: tokens.text },
});
