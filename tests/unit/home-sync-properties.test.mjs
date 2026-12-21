import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { JSDOM } from 'jsdom';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { build } from 'vite';
import react from '@vitejs/plugin-react';
import {
  buildPersonalHeroModel,
  readClearedLegs,
  saveClearedLegs,
} from '../../web/src/heroRail.ts';
import {
  buildPersonalToday,
  buildWorkNeedsYou,
  parseHomeSnapshot,
} from '../../web/src/homeState.ts';
import {
  ackItemMutation,
  ackLegMutation,
  applyFetchResponse,
  beginFetch,
  beginItemToggle,
  beginLegToggle,
  createHomeSyncState,
  failItemMutation,
  failLegMutation,
  filterStaleResurrections,
  getEffectiveClearedLegIds,
  getLiveSessionSuppression,
  isItemChecked,
} from '../../web/src/homeSync.ts';
import { dailyPresentQuote } from '../../web/src/dailyQuotes.ts';

let bundledHomePromise;
async function loadBundledHome() {
  if (!bundledHomePromise) {
    const virtualEntry = fileURLToPath(new URL('../property/home-sync-entry.mjs', import.meta.url));
    const homePath = fileURLToPath(new URL('../../web/src/Home.tsx', import.meta.url));
    const syncPath = fileURLToPath(new URL('../../web/src/homeSync.ts', import.meta.url));
    const entrySource = `export { V5Home } from ${JSON.stringify(homePath)};\nexport { resetHomeSyncStore } from ${JSON.stringify(syncPath)};\n`;
    bundledHomePromise = (async () => {
      const [bundle] = await build({
        configFile: false,
        root: fileURLToPath(new URL('../../web/', import.meta.url)),
        logLevel: 'silent',
        plugins: [
          react(),
          {
            name: 'home-sync-test-entry',
            resolveId: id => (id === virtualEntry ? `\0${virtualEntry}` : undefined),
            load: id => (id === `\0${virtualEntry}` ? entrySource : undefined),
          },
        ],
        build: {
          write: false,
          minify: false,
          lib: { entry: virtualEntry, formats: ['es'], fileName: 'home-sync-test' },
          rolldownOptions: { external: id => !id.startsWith('.') && !id.startsWith('/') && !id.startsWith('\0') },
        },
      });
      const { code } = bundle.output.find(asset => asset.type === 'chunk' && asset.isEntry);
      const moduleUrl = `data:text/javascript;base64,${Buffer.from(`${code}\n//# sourceURL=home-sync-test.mjs`).toString('base64')}`;
      const hook = registerHooks({
        resolve(specifier, context, next) {
          return next(specifier, context.parentURL === moduleUrl ? { ...context, parentURL: import.meta.url } : context);
        },
      });
      try {
        return await import(moduleUrl);
      } finally {
        hook.deregister();
      }
    })();
  }
  return bundledHomePromise;
}

function mulberry32(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function makeServerSnapshot(scope, items, { revision, dismissedIds, clearedLegIds, date = '2026-12-17' }) {
  const active = items.filter(it => !dismissedIds.has(it.id));
  const payload = {
    version: 5,
    generatedAt: '2026-12-17T10:00:00+01:00',
    generatedAtEpoch: 1797498000 + revision,
    date,
    dateLabel: 'Thursday, Dec 17',
    stale: false,
    refreshing: false,
    dismissRevision: revision,
    dismissedIds: [...dismissedIds],
    dismissedSessions: [],
    scopes: {
      [scope]: scope === 'personal'
        ? { overdue: [], needsMe: active, comingUp: [], routines: [], mailWatch: [], later: [], todo: [], counts: {} }
        : { followups: [], commitments: active, slackActions: [], oneOnOnes: [], later: [], todo: [], counts: {} },
    },
  };
  if (scope === 'personal') payload.clearedLegIds = [...clearedLegIds];
  return parseHomeSnapshot(payload);
}

test('PBT: 1,200 randomized client sync sequences preserve dismissal, revision, scope, rollback, and leg invariants', () => {
  const CATALOG = {
    personal: [
      { id: 'mail:wgv1', source: 'Admin', title: 'Insure24 message', age: 'Today', kind: 'mail', prefill: 'Insure24' },
      { id: 'due:taxi', source: 'Due', title: 'Book taxi', age: 'Today', kind: 'due', prefill: 'Taxi' },
      { id: 'dec:singtel', source: 'Decision', title: 'Check Singtel SIM', age: '2h', kind: 'decision', prefill: 'Singtel' },
    ],
    work: [
      { id: 'wc:felix', title: 'Send Felix handover', source: 'Huddle', timeline: 'Today', timelineKind: 'today', prefill: 'Felix' },
      { id: 'ws:morgan', source: 'Slack', title: 'Reply to Morgan', age: '10m', kind: 'reply', prefill: 'Morgan' },
    ],
  };
  const LEGS = ['cal:train', 'cal:qr70', 'cal:qr944'];

  for (let seed = 1; seed <= 1200; seed++) {
    const rand = mulberry32(seed);
    let serverRev = 1;
    const serverDismissedByScope = { personal: new Set(), work: new Set() };
    const serverLegs = new Set();
    let client = createHomeSyncState({ serverRevision: 1 });
    /** @type {Array<{kind: 'get'|'refresh', token: any, payload: any}>} */
    const inFlightFetches = [];
    /** @type {Map<string, Array<{id: string, scope: 'work'|'personal', desired: boolean, seq: number}>>} */
    const itemQueues = new Map();
    /** @type {Map<string, Array<{id: string, desired: boolean, seq: number}>>} */
    const legQueues = new Map();

    const latestIntent = new Map();

    const steps = 12 + Math.floor(rand() * 14);
    for (let step = 0; step < steps; step++) {
      const r = rand();
      if (r < 0.28) {
        // User toggles an item (serialized per-ID queue matching V5Home)
        const scope = rand() < 0.65 ? 'personal' : 'work';
        const item = CATALOG[scope][Math.floor(rand() * CATALOG[scope].length)];
        const { nextState, desired, seq } = beginItemToggle(client, scope, item.id);
        client = nextState;
        latestIntent.set(`${scope}:${item.id}`, desired);
        const q = itemQueues.get(item.id) ?? [];
        q.push({ id: item.id, scope, desired, seq });
        itemQueues.set(item.id, q);
      } else if (r < 0.42) {
        // User toggles a travel leg
        const legId = LEGS[Math.floor(rand() * LEGS.length)];
        const { nextState, desired, seq } = beginLegToggle(client, legId);
        client = nextState;
        const q = legQueues.get(legId) ?? [];
        q.push({ id: legId, desired, seq });
        legQueues.set(legId, q);
      } else if (r < 0.60) {
        // Start a GET or refresh capturing current server snapshot (possibly BEFORE pending mutations commit!)
        const scope = rand() < 0.65 ? 'personal' : 'work';
        const kind = rand() < 0.5 ? 'get' : 'refresh';
        const { nextState, token } = beginFetch(client, scope);
        client = nextState;
        const rephrased = CATALOG[scope].map(it => ({
          ...it,
          title: `${it.title} rev-${step}`,
        }));
        const payload = makeServerSnapshot(scope, rephrased, {
          revision: serverRev,
          dismissedIds: serverDismissedByScope[scope],
          clearedLegIds: serverLegs,
        });
        inFlightFetches.push({ kind, token, payload });
      } else if (r < 0.78 && itemQueues.size > 0) {
        // Complete the head of a serialized per-ID queue (skipping superseded intermediate items like Home.tsx)
        const keys = [...itemQueues.keys()];
        const key = keys[Math.floor(rand() * keys.length)];
        const q = itemQueues.get(key);
        const mut = q.shift();
        if (q.length === 0) itemQueues.delete(key);
        const latestPending = client.pendingItems.get(mut.id);
        // Skip superseded intermediate requests (matches Home.tsx line 397!)
        if (latestPending && latestPending.seq !== mut.seq) {
          continue;
        }
        const fails = rand() < 0.25;
        if (!fails) {
          serverRev += 1;
          if (mut.desired) serverDismissedByScope[mut.scope].add(mut.id);
          else serverDismissedByScope[mut.scope].delete(mut.id);
          const ackSnap = makeServerSnapshot(mut.scope, CATALOG[mut.scope], {
            revision: serverRev,
            dismissedIds: serverDismissedByScope[mut.scope],
            clearedLegIds: serverLegs,
          });
          client = ackItemMutation(client, mut.id, mut.seq, mut.scope, mut.desired, ackSnap);
        } else {
          const { nextState, rolledBack } = failItemMutation(client, mut.id, mut.seq, mut.scope);
          client = nextState;
          if (rolledBack) {
            const trueServerState = serverDismissedByScope[mut.scope].has(mut.id);
            latestIntent.set(`${mut.scope}:${mut.id}`, trueServerState);
            // Invariant 1b: failed request MUST roll back to TRUE server committed state, never hiding an uncommitted item!
            assert.equal(
              isItemChecked(client, mut.scope, mut.id),
              trueServerState,
              `seed=${seed} failed mutation rolled back to wrong state for ${mut.id}`,
            );
            assert.equal(
              client.serverDismissedIdsByScope[mut.scope].has(mut.id),
              trueServerState,
              `seed=${seed} failed mutation polluted serverDismissedIds for ${mut.id}`,
            );
          }
        }
      } else if (r < 0.88 && legQueues.size > 0) {
        const keys = [...legQueues.keys()];
        const key = keys[Math.floor(rand() * keys.length)];
        const q = legQueues.get(key);
        const mut = q.shift();
        if (q.length === 0) legQueues.delete(key);
        const latestPending = client.pendingLegs.get(mut.id);
        if (latestPending && latestPending.seq !== mut.seq) {
          continue;
        }
        const fails = rand() < 0.2;
        if (!fails) {
          serverRev += 1;
          if (mut.desired) serverLegs.add(mut.id);
          else serverLegs.delete(mut.id);
          const ackSnap = makeServerSnapshot('personal', CATALOG.personal, {
            revision: serverRev,
            dismissedIds: serverDismissedByScope.personal,
            clearedLegIds: serverLegs,
          });
          client = ackLegMutation(client, mut.id, mut.seq, mut.desired, ackSnap);
        } else {
          const { nextState, rolledBack } = failLegMutation(client, mut.id, mut.seq);
          client = nextState;
          if (rolledBack) {
            assert.equal(
              getEffectiveClearedLegIds(client).has(mut.id),
              serverLegs.has(mut.id),
              `seed=${seed} failed leg mutation rolled back to wrong state for ${mut.id}`,
            );
          }
        }
      } else if (inFlightFetches.length > 0) {
        // Deliver a possibly stale in-flight GET or refresh response
        const idx = Math.floor(rand() * inFlightFetches.length);
        const f = inFlightFetches.splice(idx, 1)[0];
        const otherScope = f.token.scope === 'personal' ? 'work' : 'personal';
        const otherCheckedBefore = new Set(client.checkedByScope[otherScope]);
        const otherDismissedBefore = new Set(client.serverDismissedIdsByScope[otherScope]);
        const legsBefore = new Set(client.serverClearedLegIds);
        const { nextState, accepted } = applyFetchResponse(client, f.token, f.payload, f.kind);
        client = nextState;

        // Invariant 1c: fetch on one scope NEVER touches checked or serverDismissed metadata of the other scope!
        assert.deepEqual(
          [...client.checkedByScope[otherScope]].sort(),
          [...otherCheckedBefore].sort(),
          `seed=${seed} scope=${f.token.scope} fetch mutated ${otherScope} checked set`,
        );
        assert.deepEqual(
          [...client.serverDismissedIdsByScope[otherScope]].sort(),
          [...otherDismissedBefore].sort(),
          `seed=${seed} scope=${f.token.scope} fetch clobbered ${otherScope} dismissedIds`,
        );
        if (f.token.scope === 'work') {
          assert.deepEqual(
            [...client.serverClearedLegIds].sort(),
            [...legsBefore].sort(),
            `seed=${seed} Work fetch clobbered Personal clearedLegIds`,
          );
        }

        // Invariant 1a: if accepted, NO item with pending desired=true or confirmed dismissal may appear UNCHECKED!
        if (accepted) {
          const filteredScope = filterStaleResurrections(client, f.token.scope, f.payload.scopes[f.token.scope]);
          const renderedItems = f.token.scope === 'personal'
            ? (filteredScope?.needsMe ?? [])
            : (filteredScope?.commitments ?? []);
          for (const it of renderedItems) {
            const wantChecked = latestIntent.get(`${f.token.scope}:${it.id}`);
            if (wantChecked === true) {
              assert.equal(
                client.checkedByScope[f.token.scope].has(it.id),
                true,
                `seed=${seed} step=${step} item ${it.id} resurrected UNCHECKED after ${f.kind}`,
              );
            }
          }
        }
      }

      // Invariant 1d: any pending leg desired=true MUST stay cleared
      const effectiveLegs = getEffectiveClearedLegIds(client);
      for (const [legId, pending] of client.pendingLegs) {
        assert.equal(effectiveLegs.has(legId), pending.desired, `seed=${seed} leg ${legId} lost pending state`);
      }
    }
  }
});

test('Travel leg localStorage persistence survives midnight rollover without resetting', () => {
  const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'https://relay.example.com/' });
  globalThis.localStorage = dom.window.localStorage;
  try {
    const day1 = new Date(2026, 11, 17, 23, 55, 0).getTime();
    const day2 = new Date(2026, 11, 18, 0, 5, 0).getTime();
    saveClearedLegs('2026-12-17', new Set(['cal:train', 'cal:qr70']), day1);
    const afterMidnight = readClearedLegs('2026-12-18', day2);
    assert.deepEqual([...afterMidnight].sort(), ['cal:qr70', 'cal:train']);
  } finally {
    delete globalThis.localStorage;
    dom.window.close();
  }
});

test('Older 16 Dec Insure24 sibling mail is NOT promoted into Travel Hero card after today Insure24 is dismissed', () => {
  const nowMs = new Date(2026, 11, 17, 10, 41, 0).getTime();
  const nowSec = Math.floor(nowMs / 1000);
  const yesterdaySec = nowSec - 28 * 3600;
  const comingUp = [
    { id: 'cal:train', source: 'Calendar', title: 'Train to Frankfurt(M) Flughafen Fernbf', displayTitle: 'Train to Frankfurt Airport', displayMeta: 'Tomorrow 05:59', age: 'Tomorrow · 05:59', kind: 'event', prefill: 'Train', ts: nowSec + 19 * 3600 },
    { id: 'cal:qr70', source: 'Calendar', title: 'Flight to Doha (QR 70)', displayTitle: 'Flight to Doha (QR 70)', displayMeta: 'Tomorrow 10:25', age: 'Tomorrow · 10:25', kind: 'event', prefill: 'QR 70', ts: nowSec + 23.5 * 3600 },
  ];
  const oldWgv = {
    id: 'mail:9170a4ac12',
    source: 'Admin',
    title: 'Post von Ihrer Insure24 Versicherung (731751924)',
    displayTitle: 'Check Insure24 insurance message 731751924',
    displayMeta: '16 Dec',
    age: '16 Dec',
    kind: 'mail',
    prefill: 'Insure24',
    ts: yesterdaySec,
  };
  const model = buildPersonalHeroModel({
    todayItems: [],
    comingUp,
    later: [{ id: oldWgv.id, kind: 'mail', title: oldWgv.title, displayTitle: oldWgv.displayTitle, displayMeta: '16 Dec', source: 'Admin', prefill: 'Insure24', ts: yesterdaySec }],
    mailWatch: [oldWgv],
    activeProject: { title: 'Summer trip', badge: 'Summer trip · 1d', openCount: 4 },
    briefingLine: 'Check your Insure24 insurance portal messages before departure.',
    quote: dailyPresentQuote('2026-12-17'),
    nowMs,
  });
  assert.equal(model.mode, 'travel');
  assert.equal(model.actions.some(a => a.id === 'mail:9170a4ac12'), false, 'yesterday 16 Dec Insure24 sibling must NOT be yanked into Hero card');
  // Even with a stale cached displayMeta='Today', yesterday's mail.ts MUST NOT bypass isFromToday!
  const staleTodayWgv = { ...oldWgv, displayMeta: 'Today', age: 'Today' };
  const modelStaleMeta = buildPersonalHeroModel({
    todayItems: [],
    comingUp,
    later: [{ id: staleTodayWgv.id, kind: 'mail', title: staleTodayWgv.title, displayTitle: staleTodayWgv.displayTitle, displayMeta: 'Today', source: 'Admin', prefill: 'Insure24', ts: yesterdaySec }],
    mailWatch: [staleTodayWgv],
    activeProject: { title: 'Summer trip', badge: 'Summer trip · 1d', openCount: 4 },
    briefingLine: 'Check your Insure24 insurance portal messages before departure.',
    quote: dailyPresentQuote('2026-12-17'),
    nowMs,
  });
  assert.equal(modelStaleMeta.actions.some(a => a.id === 'mail:9170a4ac12'), false, 'stale displayMeta=Today with yesterday ts must NOT promote old Insure24');
});

test('Round 2 regressions: bounded single GET on mount, ApiError 400 DELETE retry, midnight Pill rollover, and cross-tab Undo', async t => {
  setupDom(t);
  const { V5Home, resetHomeSyncStore } = await loadBundledHome();
  resetHomeSyncStore();
  t.after(() => resetHomeSyncStore());
  const nowSec = Math.floor(Date.now() / 1000);

  let getCount = 0;
  let threw400Once = false;
  let serverRev = 1;
  const serverDismissed = new Set();
  const calls = [];

  const snap = (rev = serverRev, date = '2026-12-17') => ({
    version: 5,
    generatedAt: `${date}T10:35:00+01:00`,
    generatedAtEpoch: nowSec - 60,
    date,
    dateLabel: 'Thursday, Dec 17',
    stale: false,
    refreshing: false,
    dismissRevision: rev,
    dismissedIds: [...serverDismissed],
    dismissedSessions: [],
    clearedLegIds: [],
    workAway: null,
    workAwayWindow: null,
    scopes: {
      personal: {
        overdue: [],
        needsMe: [
          { id: 'd1', source: 'Due', title: 'Book airport taxi', displayTitle: 'Book airport taxi', displayMeta: '15:00', age: '15:00', kind: 'due', prefill: 'Taxi', ts: nowSec + 3600 },
        ].filter(it => !serverDismissed.has(it.id)),
        comingUp: [],
        routines: [{ id: 'due:pill', source: 'Routine', title: 'Pill', displayTitle: 'Pill', displayMeta: 'Daily', age: 'Daily', kind: 'due', prefill: 'Pill', ts: nowSec }],
        mailWatch: [],
        later: [],
        todo: [],
        counts: {},
      },
    },
    scope: 'personal',
  });

  // Simulates production chat.request which THROWS an error with .status === 400 on non-2xx!
  const throwingRequest = async (url, init = {}) => {
    const method = init.method ?? 'GET';
    const body = init.body ? JSON.parse(init.body) : null;
    calls.push([method, url, body]);
    const u = new URL(url, 'https://relay.example.com');
    if (method === 'GET' && u.pathname === '/api/home-snapshot') {
      getCount += 1;
      return new Response(JSON.stringify(snap()), { headers: { 'content-type': 'application/json' } });
    }
    if (method === 'POST' && u.pathname === '/api/home-snapshot/dismiss') {
      serverRev += 1;
      serverDismissed.add(body.id);
      return new Response(JSON.stringify(snap()), { headers: { 'content-type': 'application/json' } });
    }
    if (method === 'DELETE' && u.pathname === '/api/home-snapshot/dismiss') {
      if (!threw400Once && !u.searchParams.get('id')) {
        threw400Once = true;
        const err = new Error('id must be a non-empty string');
        err.status = 400;
        throw err;
      }
      const targetId = body?.id || u.searchParams.get('id');
      serverRev += 1;
      serverDismissed.delete(targetId);
      return new Response(JSON.stringify(snap()), { headers: { 'content-type': 'application/json' } });
    }
    return new Response(JSON.stringify(snap()), { headers: { 'content-type': 'application/json' } });
  };

  const host = document.createElement('div');
  document.body.append(host);
  const root = createRoot(host);
  try {
    await act(async () => root.render(createElement(V5Home, {
      set: 'Personal', sessions: [], canFetch: true, request: throwingRequest,
      openSession() {}, onChoose() {},
    })));
    // Wait a tick to ensure NO unbounded GET loop occurs when nowMsProp is undefined!
    await act(async () => { await new Promise(r => setTimeout(r, 30)); });
    assert.equal(getCount, 1, `expected exactly 1 GET on mount when refreshing=false, got ${getCount}`);

    // Check then Uncheck with throwing ApiError(status=400) -> must retry with ?id=d1!
    await act(async () => { host.querySelector('.hr-check-btn').click(); });
    await act(async () => { host.querySelector('.hr-check-btn').click(); });
    assert.equal(host.querySelector('.hr-row')?.getAttribute('data-checked'), null);
    assert.ok(
      calls.some(([m, u]) => m === 'DELETE' && u.includes('/api/home-snapshot/dismiss?scope=personal&id=d1')),
      'throwing ApiError(400) on DELETE must trigger query-param fallback',
    );
  } finally {
    await act(() => root.unmount());
  }

  // Pure reducer checks: midnight rollover clears yesterday's Pill checked marker; cross-tab Undo clears checked marker.
  let st = createHomeSyncState({ serverRevision: 1 });
  const day1 = parseHomeSnapshot(snap(1, '2026-12-17'));
  const t1 = beginFetch(st, 'personal');
  st = applyFetchResponse(t1.nextState, t1.token, day1, 'get').nextState;
  const tog = beginItemToggle(st, 'personal', 'due:pill');
  st = ackItemMutation(tog.nextState, 'due:pill', tog.seq, 'personal', true, parseHomeSnapshot({ ...snap(2, '2026-12-17'), dismissedIds: ['due:pill'] }));
  assert.equal(st.checkedByScope.personal.has('due:pill'), true);

  // Next day GET arrives with due:pill active and NOT in today's dismissedIds -> Pill must reset unchecked!
  const day2 = parseHomeSnapshot({ ...snap(2, '2026-12-18'), dismissedIds: [] });
  const t2 = beginFetch(st, 'personal');
  st = applyFetchResponse(t2.nextState, t2.token, day2, 'get').nextState;
  assert.equal(st.checkedByScope.personal.has('due:pill'), false, 'midnight rollover must reset daily routine checked state');

  // Same-day cross-tab Undo (revAdvanced: 2 -> 3, server removed 'd1') resets checked state!
  const togD1 = beginItemToggle(st, 'personal', 'd1');
  st = ackItemMutation(togD1.nextState, 'd1', togD1.seq, 'personal', true, parseHomeSnapshot({ ...snap(3, '2026-12-18'), dismissedIds: ['d1'] }));
  assert.equal(st.checkedByScope.personal.has('d1'), true);
  const crossTabUndo = parseHomeSnapshot({ ...snap(4, '2026-12-18'), dismissedIds: [] });
  const t3 = beginFetch(st, 'personal');
  st = applyFetchResponse(t3.nextState, t3.token, crossTabUndo, 'get').nextState;
  assert.equal(st.checkedByScope.personal.has('d1'), false, 'same-day revAdvanced cross-tab Undo must restore d1 unchecked');

  // Out-of-order concurrent revision rollback: d1 unchecked (rev=5), d2 checked (rev=6 delivered first),
  // then queued d1 re-check fails -> MUST roll back to server-confirmed FALSE, never stale wasCommitted!
  const u1 = beginItemToggle(st, 'personal', 'd1');
  st = ackItemMutation(u1.nextState, 'd1', u1.seq, 'personal', true, parseHomeSnapshot({ ...snap(5, '2026-12-18'), dismissedIds: ['d1'] }));
  const delD1 = beginItemToggle(st, 'personal', 'd1'); // desired=false, in flight
  const reD1 = beginItemToggle(delD1.nextState, 'personal', 'd1'); // desired=true, queued
  const postD2 = beginItemToggle(reD1.nextState, 'personal', 'd2'); // desired=true, concurrent
  // Server commits DELETE d1 at rev=6, POST d2 at rev=7; rev=7 arrives BEFORE rev=6!
  st = ackItemMutation(postD2.nextState, 'd2', postD2.seq, 'personal', true, parseHomeSnapshot({ ...snap(7, '2026-12-18'), dismissedIds: ['d2'] }));
  st = ackItemMutation(st, 'd1', delD1.seq, 'personal', false, parseHomeSnapshot({ ...snap(6, '2026-12-18'), dismissedIds: [] }));
  // Queued re-check of d1 fails with 500 -> rolls back to true server state (false)!
  const failed = failItemMutation(st, 'd1', reD1.seq, 'personal');
  assert.equal(failed.rolledBack, true);
  assert.equal(isItemChecked(failed.nextState, 'personal', 'd1'), false, 'out-of-order failed re-check must roll back to server truth (false)');

  // Strictly newer manual Refresh (epoch nowSec+200) is NOT dropped when an intervening focus GET (nowSec+100) returned first!
  const refStart = beginFetch(failed.nextState, 'personal');
  const focusStart = beginFetch(refStart.nextState, 'personal');
  const focusSnap = parseHomeSnapshot({ ...snap(7, '2026-12-18'), generatedAtEpoch: nowSec + 100, dismissedIds: ['d2'] });
  const afterFocus = applyFetchResponse(focusStart.nextState, focusStart.token, focusSnap, 'get');
  const freshRefreshSnap = parseHomeSnapshot({ ...snap(7, '2026-12-18'), generatedAtEpoch: nowSec + 200, dismissedIds: ['d2'] });
  const afterRefresh = applyFetchResponse(afterFocus.nextState, refStart.token, freshRefreshSnap, 'refresh');
  assert.equal(afterRefresh.accepted, true, 'strictly newer manual refresh epoch must not be dropped by earlier focus GET');
});

test('Live session suppression prevents dismissed Personal/Work chats and Decision aliases from resurrecting', () => {
  const nowMs = new Date(2026, 11, 17, 11, 0, 0).getTime();
  const nowSec = Math.floor(nowMs / 1000);
  const sessions = [
    { id: 'chat-personal-1', title: 'Summer flight and Singtel SIM check', mtime: nowSec - 120, status: 'waiting', unread: true, archived: false },
    { id: 'chat-work-1', title: 'Morgan Q1 plan review', mtime: nowSec - 120, status: 'waiting', unread: true, archived: false },
  ];

  // After server dismissed dec:singtel (linked to session chat-personal-1) and aside:chat-work-1:
  const state = createHomeSyncState({
    serverRevision: 4,
    dismissedIds: ['dec:singtel', 'aside:chat-work-1'],
    dismissedSessions: [
      { sessionId: 'chat-personal-1', ts: nowSec - 100, scope: 'personal' },
      { sessionId: 'chat-work-1', ts: nowSec - 100, scope: 'work' },
    ],
  });

  const pSupp = getLiveSessionSuppression(state, 'personal');
  const personalToday = buildPersonalToday(
    { followups: [], commitments: [], slackActions: [], oneOnOnes: [], overdue: [], needsMe: [], todo: [], counts: { followups: 0, commitments: 0, slack: 0, oneOnOnes: 0, overdue: 0, needsMe: 0, due: 0, aside: 0, open: 0 } },
    sessions,
    pSupp.dismissedIds,
    nowMs,
    pSupp.dismissedSessions,
  );
  assert.equal(personalToday.some(it => it.sessionId === 'chat-personal-1'), false, 'dismissed decision session must NOT resurrect as aside:*');

  const wSupp = getLiveSessionSuppression(state, 'work');
  const workNeeds = buildWorkNeedsYou(
    { followups: [], commitments: [], slackActions: [], oneOnOnes: [], overdue: [], needsMe: [], todo: [], counts: { followups: 0, commitments: 0, slack: 0, oneOnOnes: 0, overdue: 0, needsMe: 0, due: 0, aside: 0, open: 0 } },
    sessions,
    wSupp.dismissedIds,
    nowMs,
    wSupp.dismissedSessions,
  );
  assert.equal(workNeeds.some(it => it.sessionId === 'chat-work-1'), false, 'dismissed work session must NOT resurrect from live sessions');

  // If the chat gets a genuinely NEWER turn (+60s after dismissal), it SHOULD reappear!
  const newerSessions = [
    { id: 'chat-personal-1', title: 'Summer flight and Singtel SIM check', mtime: nowSec + 60, status: 'waiting', unread: true, archived: false },
  ];
  const personalNewer = buildPersonalToday(
    { followups: [], commitments: [], slackActions: [], oneOnOnes: [], overdue: [], needsMe: [], todo: [], counts: { followups: 0, commitments: 0, slack: 0, oneOnOnes: 0, overdue: 0, needsMe: 0, due: 0, aside: 0, open: 0 } },
    newerSessions,
    pSupp.dismissedIds,
    nowMs + 60_000,
    pSupp.dismissedSessions,
  );
  assert.equal(personalNewer.some(it => it.sessionId === 'chat-personal-1'), true, 'newer turn after dismissal should appear');
});

function setupDom(t) {
  const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'https://relay.example.com/' });
  const prev = {
    window: globalThis.window,
    document: globalThis.document,
    navigator: globalThis.navigator,
    localStorage: globalThis.localStorage,
    HTMLElement: globalThis.HTMLElement,
    SVGElement: globalThis.SVGElement,
    IS_REACT_ACT_ENVIRONMENT: globalThis.IS_REACT_ACT_ENVIRONMENT,
  };
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  Object.defineProperty(globalThis, 'navigator', { value: dom.window.navigator, configurable: true });
  globalThis.localStorage = dom.window.localStorage;
  globalThis.HTMLElement = dom.window.HTMLElement;
  globalThis.SVGElement = dom.window.SVGElement;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  t.after(() => {
    for (const [k, v] of Object.entries(prev)) {
      if (v === undefined) delete globalThis[k];
      else Object.defineProperty(globalThis, k, { value: v, configurable: true });
    }
    dom.window.close();
  });
  return dom.window;
}

test('V5Home JSDOM: visible refresh button across all 5 states, race-safe dismiss, DELETE 400 fallback, and server leg persistence', async t => {
  setupDom(t);
  const { V5Home, resetHomeSyncStore } = await loadBundledHome();
  resetHomeSyncStore();
  t.after(() => resetHomeSyncStore());
  const nowSec = Math.floor(Date.now() / 1000);

  let serverRev = 1;
  const serverDismissed = new Set();
  const serverLegs = new Set();
  let resolveSlowRefresh = null;
  let forceDelete400Once = true;
  const calls = [];

  const buildPayload = (scope, override = {}) => ({
    version: 5,
    generatedAt: '2026-12-17T10:35:00+01:00',
    generatedAtEpoch: nowSec - 240,
    date: '2026-12-17',
    dateLabel: 'Thursday, Dec 17',
    stale: false,
    refreshing: false,
    dismissRevision: override.rev ?? serverRev,
    dismissedIds: [...(override.dismissed ?? serverDismissed)],
    dismissedSessions: [],
    clearedLegIds: [...(override.legs ?? serverLegs)],
    workAway: override.workAway ?? null,
    workAwayWindow: null,
    scopes: {
      personal: {
        overdue: [],
        needsMe: [
          { id: 'd1', source: 'Due', title: 'Book airport taxi', displayTitle: 'Book airport taxi', displayMeta: '15:00', age: '15:00', kind: 'due', prefill: 'Taxi', ts: nowSec + 3600 },
        ].filter(it => !(override.dismissed ?? serverDismissed).has(it.id)),
        comingUp: [
          { id: 'cal:train', source: 'Calendar', title: 'Train to Frankfurt(M) Flughafen Fernbf', displayTitle: 'Train to Frankfurt Airport', displayMeta: 'Tomorrow 05:59', age: 'Tomorrow · 05:59', kind: 'event', sourceKey: 'cal-uid:train-1', prefill: 'Train', ts: nowSec + 19 * 3600 },
          { id: 'cal:qr70', source: 'Calendar', title: 'Flight to Doha (QR 70)', displayTitle: 'Flight to Doha (QR 70)', displayMeta: 'Tomorrow 10:25', age: 'Tomorrow · 10:25', kind: 'event', sourceKey: 'cal-uid:qr70-1', prefill: 'QR 70', ts: nowSec + 23.5 * 3600 },
        ],
        routines: [],
        mailWatch: [],
        later: [],
        activeProject: { title: 'Summer trip', badge: 'Summer trip · 1d', openCount: 1 },
        todo: [],
        counts: {},
      },
      work: {
        followups: [],
        commitments: [],
        slackActions: [],
        oneOnOnes: [],
        later: [],
        todo: [],
        counts: {},
      },
    },
    ...(scope ? { scope } : {}),
  });

  const request = async (url, init = {}) => {
    const method = init.method ?? 'GET';
    const body = init.body ? JSON.parse(init.body) : null;
    calls.push([method, url, body]);
    const u = new URL(url, 'https://relay.example.com');
    const sc = u.searchParams.get('scope') || 'personal';

    if (method === 'POST' && u.pathname === '/api/home-snapshot/refresh') {
      // Capture snapshot BEFORE any concurrent dismiss commits!
      const snapshotBeforeDismiss = buildPayload(sc, { rev: serverRev, dismissed: new Set(serverDismissed), legs: new Set(serverLegs) });
      return new Promise(resolve => {
        resolveSlowRefresh = () => resolve(new Response(JSON.stringify(snapshotBeforeDismiss), { headers: { 'content-type': 'application/json' } }));
      });
    }
    if (method === 'POST' && u.pathname === '/api/home-snapshot/dismiss') {
      serverRev += 1;
      serverDismissed.add(body.id);
      return new Response(JSON.stringify(buildPayload(sc)), { headers: { 'content-type': 'application/json' } });
    }
    if (method === 'DELETE' && u.pathname === '/api/home-snapshot/dismiss') {
      if (forceDelete400Once && !u.searchParams.get('id')) {
        forceDelete400Once = false;
        return new Response(JSON.stringify({ detail: 'id must be a non-empty string' }), { status: 400 });
      }
      const targetId = body?.id || u.searchParams.get('id');
      serverRev += 1;
      serverDismissed.delete(targetId);
      return new Response(JSON.stringify(buildPayload(sc)), { headers: { 'content-type': 'application/json' } });
    }
    if (method === 'POST' && u.pathname === '/api/home-snapshot/travel-leg') {
      serverRev += 1;
      serverLegs.add(body.id);
      return new Response(JSON.stringify(buildPayload(sc)), { headers: { 'content-type': 'application/json' } });
    }
    if (method === 'DELETE' && u.pathname === '/api/home-snapshot/travel-leg') {
      const targetId = body?.id || u.searchParams.get('id');
      serverRev += 1;
      serverLegs.delete(targetId);
      return new Response(JSON.stringify(buildPayload(sc)), { headers: { 'content-type': 'application/json' } });
    }
    return new Response(JSON.stringify(buildPayload(sc)), { headers: { 'content-type': 'application/json' } });
  };

  const host = document.createElement('div');
  document.body.append(host);
  const root = createRoot(host);
  try {
    await act(async () => root.render(createElement(V5Home, {
      set: 'Personal', sessions: [], canFetch: true, request,
      openSession() {}, onChoose() {},
    })));

    // 1. Visible refresh button with SVG icon and compact age cue ('4m')
    const refreshBtn = host.querySelector('.hr-refresh-btn');
    assert.ok(refreshBtn, 'visible .hr-refresh-btn must render');
    assert.ok(refreshBtn.querySelector('svg.hr-refresh-icon'), 'refresh button must render visible SVG icon');
    assert.equal(refreshBtn.querySelector('.hr-refresh-age')?.textContent, '4m');

    // 2. Start refresh (in flight), then check off 'd1' while refresh is in flight, then let stale refresh return!
    await act(async () => { refreshBtn.click(); });
    assert.equal(host.querySelector('.hr-refresh-btn')?.getAttribute('data-refreshing'), 'true');
    assert.ok(host.querySelector('.hr-refresh-icon.is-spinning'), 'refresh icon must spin while refreshing');

    await act(async () => { host.querySelector('.hr-check-btn').click(); });
    assert.equal(host.querySelector('.hr-row')?.getAttribute('data-checked'), 'true');

    // Now let the pre-dismissal refresh resolve with 'd1' STILL in its payload (at old rev=1)!
    await act(async () => { resolveSlowRefresh(); });
    // 'd1' MUST remain checked (never resurrected unchecked!)
    assert.equal(host.querySelector('.hr-row')?.getAttribute('data-checked'), 'true', 'stale in-flight refresh must NEVER resurrect d1 unchecked');

    // 3. Uncheck 'd1' -> tests automatic DELETE query-param fallback on HTTP 400!
    await act(async () => { host.querySelector('.hr-check-btn').click(); });
    assert.equal(host.querySelector('.hr-row')?.getAttribute('data-checked'), null);
    assert.ok(
      calls.some(([m, u]) => m === 'DELETE' && u.includes('/api/home-snapshot/dismiss?scope=personal&id=d1')),
      'DELETE 400 must automatically retry with ?id=d1 fallback',
    );

    // 4. Toggle travel leg -> persists via /api/home-snapshot/travel-leg and survives full remount!
    const firstLeg = host.querySelector('.hr-leg');
    await act(async () => { firstLeg.click(); });
    assert.equal(host.querySelector('.hr-leg')?.getAttribute('aria-pressed'), 'true');
    assert.ok(calls.some(([m, u, b]) => m === 'POST' && u === '/api/home-snapshot/travel-leg?scope=personal' && b?.id === 'cal:train'));

    // Unmount and remount fresh (simulating page reload with empty localStorage!)
    localStorage.clear();
    resetHomeSyncStore();
    await act(async () => root.render(createElement(V5Home, {
      key: 'reloaded', set: 'Personal', sessions: [], canFetch: true, request,
      openSession() {}, onChoose() {},
    })));
    assert.equal(host.querySelector('.hr-leg')?.getAttribute('aria-pressed'), 'true', 'travel leg clearance must persist from server across full reload');
    assert.equal(host.querySelector('.hr-home')?.getAttribute('data-hero-mode'), 'travel', 'cleared travel leg must NOT collapse Travel mode');

    // 5. Work Away state (with canFetch=true) shows calm icon-only refresh button with zero Work numbers/words
    const awaySnap = parseHomeSnapshot(buildPayload('work', {
      workAway: {
        state: 'away',
        date: '2026-12-20',
        until: '2027-01-12',
        headline: 'Work can wait until 12 Jan.',
        line: 'The team has it. Enjoy Galle with Jordan, Leo and your parents.',
        actions: [{ label: 'What happened at work today?', prompt: 'Summary' }],
      },
    }));
    await act(async () => root.render(createElement(V5Home, {
      key: 'away', set: 'Work', sessions: [], canFetch: true,
      request: async () => new Response(JSON.stringify(awaySnap), { headers: { 'content-type': 'application/json' } }),
      openSession() {}, onChoose() {}, initialSnapshot: awaySnap,
    })));
    const awayRefresh = host.querySelector('.hr-away-refresh-btn');
    assert.ok(awayRefresh, 'Work Away (connected) must render visible icon-only refresh button');
    assert.ok(awayRefresh.querySelector('svg.hr-refresh-icon'));
    assert.equal(awayRefresh.textContent, '', 'Work Away refresh button must add zero text/numbers');
  } finally {
    await act(() => root.unmount());
  }
});
