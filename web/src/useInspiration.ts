import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import type { HomeInspiration } from './homeState.ts';
import { parseInspiration, parseStringList } from './homeState.ts';
import { applyUsed, isUsed, startedAnywhere, subscribeInspiration } from './trailPlan.ts';

/** Coming back after this long counts as opening the app again. */
const AWAY_MS = 15 * 60_000;
const RETRY_MS = 20_000;
const LAST_CARD = 'relay.inspiration.card';

type Shown = { openId: string; card: HomeInspiration | null; preparing: boolean };

function lastCard() {
  try {
    const card = parseInspiration(JSON.parse(localStorage.getItem(LAST_CARD) ?? 'null'));
    return card && !isUsed('personal', card.title) ? card : null;
  } catch { return null; }
}

/** One card per Home open. The bridge picks it, and it stays put until it is started. */
export function useInspiration({ enabled, canFetch, request, openKey }: {
  enabled: boolean;
  canFetch: boolean;
  request: (path: string, init?: RequestInit) => Promise<Response>;
  /** Changes with each new chat, because Home can stay mounted. */
  openKey: number;
}) {
  const [openId, setOpenId] = useState(() => crypto.randomUUID());
  const [shown, setShown] = useState<Shown>();
  const [attempt, setAttempt] = useState(0);
  const lastKey = useRef(openKey);
  useEffect(() => {
    if (lastKey.current === openKey) return;
    lastKey.current = openKey;
    setOpenId(crypto.randomUUID());
  }, [openKey]);

  useEffect(() => {
    let hiddenAt = 0;
    const onChange = () => {
      if (document.visibilityState === 'hidden') hiddenAt = Date.now();
      else if (hiddenAt && Date.now() - hiddenAt >= AWAY_MS) setOpenId(crypto.randomUUID());
    };
    document.addEventListener('visibilitychange', onChange);
    return () => document.removeEventListener('visibilitychange', onChange);
  }, []);

  const current = shown?.openId === openId ? shown : undefined;
  const card = current?.card ?? null;
  const hidden = useSyncExternalStore(subscribeInspiration, () => !!card && isUsed('personal', card.title), () => false);
  const started = useSyncExternalStore(subscribeInspiration, () => !!card && startedAnywhere('personal', card.title), () => false);
  const needsCard = enabled && (!card || started);

  useEffect(() => {
    if (!needsCard) return;
    if (!canFetch) {
      setShown({ openId, card: lastCard(), preparing: false });
      return;
    }
    const controller = new AbortController();
    void (async () => {
      try {
        const response = await request('/api/home-snapshot/inspiration/open', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ open: openId }),
          signal: controller.signal,
        });
        if (!response.ok) throw new Error('Inspiration unavailable');
        const data = await response.json();
        if (controller.signal.aborted) return;
        const used = parseStringList(data.usedInspirations);
        if (used) applyUsed('personal', used);
        const next = parseInspiration(data.inspiration);
        if (next) {
          try { localStorage.setItem(LAST_CARD, JSON.stringify(next)); }
          catch { /* The card still shows for this open. */ }
        }
        setShown({ openId, card: next, preparing: data.preparing === true });
      } catch {
        if (!controller.signal.aborted) setShown({ openId, card: lastCard(), preparing: false });
      }
    })();
    return () => controller.abort();
  }, [attempt, canFetch, needsCard, openId, request]);

  const isEmpty = enabled && canFetch && !!current && !card;
  useEffect(() => {
    if (!isEmpty) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') setAttempt(value => value + 1);
    }, RETRY_MS);
    return () => window.clearInterval(timer);
  }, [isEmpty]);

  return { card, pending: !current || hidden, preparing: current?.preparing ?? false };
}
