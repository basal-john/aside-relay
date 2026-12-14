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

/** Docked bottom navigation for the phone Settings and Tabs pages. Counts show only when above zero, so the dock never reads "Chats 0". Renders nothing outside a TabContext or on wide screens. */
export function TabBar() {
  const tabs = useContext(TabContext);
  const isPhone = useIsPhone();
  if (!tabs || !isPhone || tabs.keyboardOpen) return undefined;
  return <div {...stylex.props(styles.dock)}><nav data-mobile-dock="" aria-label="App" {...stylex.props(styles.bar)}>
    {TABS.map(tab => {
      const isCurrent = tab.id === tabs.current;
      const count = tab.id === 'chats' ? tabs.chatCount : tab.id === 'browser' ? tabs.tabCount : undefined;
      return <button key={tab.id} type="button" aria-label={count === undefined ? undefined : tab.label + ' ' + count} aria-current={isCurrent ? 'page' : undefined} {...stylex.props(styles.tab, isCurrent && tabSelection.active)} onClick={event => {
        if (isCurrent) return;
        if (isHapticTrigger(event.target)) window.setTimeout(() => tabs.select(tab.id), 0);
        else tabs.select(tab.id);
      }}>
        <span>{tab.label}{count ? ' ' + count : ''}</span>
      </button>;
    })}
  </nav></div>;
}

const styles = stylex.create({
  dock: { flexShrink: 0, zIndex: 4, backgroundColor: tokens.canvas, borderTopWidth: 1, borderTopStyle: 'solid', borderTopColor: tokens.hairline, padding: '8px max(12px, var(--safe-right)) max(10px, var(--safe-bottom)) max(12px, var(--safe-left))' },
  bar: { display: 'flex', alignItems: 'center', height: 54, padding: 3, borderRadius: 999, backgroundColor: tokens.surfaceElevated, borderWidth: 1, borderStyle: 'solid', borderColor: tokens.controlBorder, boxShadow: tokens.paperShadow },
  tab: { flex: 1, height: '100%', minWidth: 0, borderWidth: 0, borderRadius: 999, padding: '0 4px', backgroundColor: 'transparent', color: tokens.muted, fontSize: { default: '.75rem', '@media (max-width: 360px)': '.6875rem' }, fontWeight: 600, whiteSpace: 'nowrap' },
});

export const tabSelection = stylex.create({
  active: { color: tokens.accentText, backgroundColor: tokens.accentSoft, boxShadow: 'inset 0 0 0 1px color-mix(in srgb, currentColor 45%, transparent)' },
});
