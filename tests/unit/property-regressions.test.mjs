import { TEST_WEB_PROFILE } from './profile-fixture.mjs';
import assert from 'node:assert/strict'
import { registerHooks } from 'node:module'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import vm from 'node:vm'
import { JSDOM } from 'jsdom'
import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { VirtuosoMockContext } from 'react-virtuoso'
import { build } from 'vite'
import react from '@vitejs/plugin-react'
import stylex from '@stylexjs/unplugin'
import { bools, dicts, floats, forall, ints, lists, one_of, PropertyFailure, sampled_from, session_ids, text, urls } from '../property/pbt.mjs'
import { dismissBootScreen } from '../../web/src/boot.ts'
import { browserScrollDelta, escapeTabField, getBrowserKey, getBrowserStreamUrl, getWebsiteUrl, isTabResponse, parseBrowserLibrary } from '../../web/src/browser.ts'
import { formatCitations } from '../../web/src/citations.ts'
import { describeDraft, parseDraft } from '../../web/src/drafts.ts'
import { formatRequestError } from '../../web/src/errors.ts'
import { isIos, loadHaptics } from '../../web/src/haptics.ts'
import { liveAndReady, parseHomeSnapshot, promptTitle } from '../../web/src/homeState.ts'
import { committedQuietFeed, extractFileDiff, formatToolTarget, parseLiveTools, parseReasoningHeadline, shortDiffDir, splitReasoningSections, splitTail } from '../../web/src/quietChat.ts'
import { parseChatMessage, parseMessagesResponse, parseModelConfig, parseSessionsResponse, parseUploadAttachment, parseUsage } from '../../web/src/responses.ts'
import { sessionFileUrl } from '../../web/src/sessionFileUrl.ts'
import { skillReference, slashQueryAt } from '../../web/src/slashCommands.ts'
import { isSocketSilent } from '../../web/src/socketWatchdog.ts'
import { swipeVisibility } from '../../web/src/swipeState.ts'
import { applyTheme, loadAppearance, THEME_PRESETS } from '../../web/src/theme.ts'
import { useAutoRefresh } from '../../web/src/useAutoRefresh.ts'
import { dailyBudget, elapsedPercent, paceLabel } from '../../web/src/usageMetrics.ts'
import { visualDocument, visualTheme } from '../../web/src/visual.ts'

const resolutionHook = registerHooks({
  resolve(specifier, context, next) {
    if (context.parentURL?.includes('/web/src/') && /^\.\.?\//.test(specifier) && !/\.[cm]?[jt]sx?$/.test(specifier)) {
      return next(specifier + '.ts', context)
    }
    return next(specifier, context)
  },
})
const { readComposerDraft, saveComposerDraft } = await import('../../web/src/composerDraft.ts')
const { usePushNotifications } = await import('../../web/src/notifications.ts')
resolutionHook.deregister()

const viteEntry = fileURLToPath(new URL('../property/virtual-entry.mjs', import.meta.url))
let componentBundle
const components = () => componentBundle ??= buildComponents()

async function buildComponents() {
  const exports = {
    'PopoverMenu.tsx': 'PopoverMenu',
    'chat.ts': 'useChat',
    'ModelPicker.tsx': 'useModelSelection',
    'ContextPicker.tsx': 'ContextPicker',
    'Artifacts.tsx': 'Artifacts',
    'BrowserPanel.tsx': 'BrowserPanel',
    'Sidebar.tsx': 'Sidebar',
    'QueuedMessages.tsx': 'QueuedBubble',
    'Messages.tsx': 'Messages',
    'Home.tsx': 'V5Home',
    'profile.ts': 'setClientProfile',
  }
  const entrySource = Object.entries(exports).map(([file, names]) => {
    const path = fileURLToPath(new URL('../../web/src/' + file, import.meta.url))
    return 'export { ' + names + ' } from ' + JSON.stringify(path)
  }).join('\n')
  const [bundle] = await build({
    configFile: false,
    root: fileURLToPath(new URL('../../web/', import.meta.url)),
    logLevel: 'silent',
    plugins: [stylex.vite({ useCSSLayers: true }), react(), {
      name: 'relay-property-components',
      resolveId: id => id === viteEntry ? '\0' + viteEntry : undefined,
      load: id => id === '\0' + viteEntry ? entrySource : undefined,
    }],
    build: {
      write: false,
      minify: false,
      lib: { entry: viteEntry, formats: ['es'], fileName: 'relay-property-components' },
      rolldownOptions: { external: id => !id.startsWith('.') && !id.startsWith('/') && !id.startsWith('\0') },
    },
  })
  const { code } = bundle.output.find(asset => asset.type === 'chunk' && asset.isEntry)
  const moduleUrl = 'data:text/javascript;base64,' + Buffer.from(code + '\n//# sourceURL=relay-property-components.mjs').toString('base64')
  const hook = registerHooks({
    resolve(specifier, context, next) {
      return next(specifier, context.parentURL === moduleUrl ? { ...context, parentURL: import.meta.url } : context)
    },
  })
  try {
    const bundled = await import(moduleUrl)
    // The bundle has its own profile store: give it the invented test profile too.
    bundled.setClientProfile(TEST_WEB_PROFILE, { persist: false })
    return bundled
  } finally {
    hook.deregister()
  }
}

const word = text(1, 16, 'abcXYZ019é漢')
const registrations = new Set()
let executed = 0

function property(name, generators, prop) {
  assert.ok(!registrations.has(name), name)
  registrations.add(name)
  test(name, async t => {
    const run = await prop(t)
    executed += await forall(name, generators, run)
  })
}

test.after(() => console.log(`PBT frontend: ${registrations.size} properties, ${executed} generated cases passed`))

test('seeded failure shrinks a large list to a single threshold value', async () => {
  const shrinkable = [lists(ints(0, 1000), 0, 24)]
  async function replay() {
    let first
    await assert.rejects(forall('seeded list shrink', shrinkable, values => {
      const fails = values.some(value => value >= 17)
      const initiallyEmpty = values.length === 0
      if (fails) first ??= [...values]
      values.length = 0
      assert.equal(initiallyEmpty, false, 'different assertion')
      assert.equal(fails, false, 'original assertion')
    }), error => {
      assert.ok(error instanceof PropertyFailure)
      assert.match(error.message, /PBT_SEED=.*minimal counterexample=/)
      assert.deepEqual(error.counterexample, [[17]])
      return true
    })
    return first
  }
  const previous = process.env.PBT_SEED
  process.env.PBT_SEED = 'shrink-proof'
  try {
    const first = await replay()
    assert.ok(first.length > 1 && Math.max(...first) > 100)
    assert.deepEqual(first, await replay())
  } finally {
    if (previous === undefined) delete process.env.PBT_SEED
    else process.env.PBT_SEED = previous
  }
})

property('citation nesting numbering and code immunity', [word, word, ints(3, 8), urls()], () => (a, b, partial, url) => {
  const safe = [
    { id: 'outside', url: 'https://outside.test/', title: 'Outer' },
    { id: 'inside', url: 'http://inside.test/', title: 'Inner' },
    { id: 'ignored', url: url.startsWith('http') ? 'file:///' + encodeURIComponent(url) : url, title: 'Ignored' },
  ]
  const enclosed = `<citation refs="outside">${a}<citation refs="inside,ignored,inside">${b}</citation></citation>`
  const inner = ' [1](<http://inside.test/> "Source: Inner")'
  const outer = ' [2](<https://outside.test/> "Source: Outer")'
  const literal = '\`' + enclosed + '\`\n\n\`\`\`xml\n' + enclosed + '\n\`\`\`\n\n'
  const repeated = `<citation refs="inside">${a}</citation>`
  const input = literal + 'Sources ' + enclosed + ' ' + repeated + ' ' + '<citation'.slice(0, partial)
  assert.equal(formatCitations({ text: input, sources: safe, isStreaming: true }), literal + `Sources ${a}${b}${inner}${outer} ${a}${inner} `)
})

property('draft envelopes preserve body thread and action semantics', [word, word, word, bools()], () => (channel, body, message, wrapped) => {
  const data = { channel, body, messages: [{ name: channel, message }, { name: 'empty' }] }
  assert.deepEqual(parseDraft(JSON.stringify([data])), undefined)
  const parsed = parseDraft(JSON.stringify(wrapped ? { type: 'slack-draft', data } : data))
  assert.deepEqual(parsed, data)
  const draft = describeDraft('slack-draft', parsed)
  assert.deepEqual(draft.fields, [['Where', 'Slack · #' + channel]])
  assert.deepEqual(draft.thread, [{ name: channel, message }])
  assert.equal(draft.body, body)
  assert.equal(draft.action, 'Send')
  assert.equal(describeDraft('linkedin-post', parsed).action, undefined)
})

property('browser destinations and stream URLs preserve scope', [urls(), word, session_ids(), ints(1, 10), bools()], () => (url, word, id, fps, all) => {
  let expected
  if (url.startsWith('http://example.test/') || url.startsWith('https://example.test/')) expected = new URL(url).href
  assert.equal(getWebsiteUrl(url), expected)
  const target = word + '/?& #'
  const stream = new URL(getBrowserStreamUrl({ targetId: target, sessionId: id, isShowingAll: all, fps }), 'https://relay.test')
  assert.equal(decodeURIComponent(stream.pathname.split('/')[5]), target)
  assert.deepEqual(Object.fromEntries(stream.searchParams), { fps: String(fps), session: id, ...(all ? { all: 'true' } : {}) })
})

property('browser metadata rejects malformed awake timestamps and history counts', [word, ints(0, 1000), sampled_from([null, true, false])], () => (title, offset, loaded) => {
  const url = 'https://example.test/' + encodeURIComponent(title)
  const row = { targetId: title, url, title, loaded, active: false, lastAccessed: offset }
  assert.equal(isTabResponse({ tabs: [row] }), true)
  for (const lastAccessed of [NaN, Infinity, String(offset)]) {
    assert.equal(isTabResponse({ tabs: [{ ...row, lastAccessed }] }), false)
  }
  for (const visitCount of [offset, -offset - 1, offset + 0.5, Number.MAX_SAFE_INTEGER + 2, NaN]) {
    const entries = parseBrowserLibrary({ items: [{ url, visitCount }, { url: 'file:///tmp/note' }] }, 'history')
    assert.deepEqual(entries, [{
      id: 'history:' + url, url, title: 'example.test', favicon: undefined,
      detail: visitCount === offset ? offset + ' visits' : undefined,
    }])
  }
})

property('browser controls clamp movement and escape prompt metadata', [floats(-8000, 8000), word, sampled_from(['Enter', 'ArrowUp', ' '])], () => (delta, label, key) => {
  const rounded = Math.round(delta)
  const actual = browserScrollDelta(delta)
  assert.equal(actual, rounded < -4000 ? -4000 : rounded > 4000 ? 4000 : rounded)
  assert.equal(getBrowserKey(key), key === ' ' ? 'Space' : key)
  assert.equal(getBrowserKey('Unknown-' + label), undefined)
  assert.equal(escapeTabField(label + '\r\n"[]"'), label + '\\n\\"\\[\\]\\"')
})

property('request errors hide internal diagnostics and preserve actionable status', [text(), word, ints(0, 9999)], () => (prefix, token, n) => {
  const message = prefix + '\nCLI update failed: /tmp/local-' + n + '/settings for a@example.test token=' + token
  assert.equal(formatRequestError({ message }), 'Something went wrong. Please try again.')
  assert.equal(formatRequestError({ message, status: 413 }), 'The image is too large. Choose a smaller image.')
})

property('Quiet Chat selects a reasoning headline and keeps running tail steps', [word, word, lists(bools(), 4, 12)], () => (first, last, running) => {
  const raw = `**First ${first}**\nOne sentence.\n\n**Last ${last}**\nAnother sentence.`
  assert.equal(parseReasoningHeadline(raw, true).title, 'Last ' + last)
  assert.equal(parseReasoningHeadline(raw, false).title, 'First ' + first)
  assert.deepEqual(splitReasoningSections(raw), [
    { heading: 'First ' + first, body: 'One sentence.' }, { heading: 'Last ' + last, body: 'Another sentence.' },
  ])
  const steps = running.map((flag, id) => ({ id, status: flag ? 'running' : 'done' }))
  const kept = steps.filter(x => x.status === 'running').slice(-3)
  const capacity = 3 - kept.length
  if (capacity) kept.push(...steps.filter(x => x.status === 'done').slice(-capacity))
  kept.sort((a, b) => a.id - b.id)
  assert.deepEqual(splitTail(steps), { tail: kept, earlier: steps.filter(step => !kept.includes(step)) })
})

property('Quiet Chat counts diff lines and shortens activity paths', [session_ids(), word, ints(1, 70), ints(1, 70)], () => (sid, leaf, oldLines, newLines) => {
  const path = `/Users/test/.aside/u/3/sessions/2026-03-04_${sid}/one/two/three/${leaf}.txt`
  const diff = extractFileDiff({ path, old_string: 'old\r\n'.repeat(oldLines), new_string: 'new\n'.repeat(newLines) })
  assert.equal(diff.path, path)
  assert.equal(diff.added, newLines)
  assert.equal(diff.removed, oldLines)
  assert.equal(shortDiffDir(path), 'two/three')
})

property('Quiet Chat preserves literal filename substitutions and bounds streamed tool labels', [
  word, sampled_from(['$&', '$1', '$$', '$`', "$'"]), ints(480, 560), ints(150, 180), bools(),
], () => (leaf, metacharacter, length, errorLength, explicit) => {
  const file = leaf + metacharacter + '.sh'
  assert.equal(formatToolTarget('shell', '/usr/bin/python3 "/private/work/' + file + '" --inspect'), '"' + file + '" --inspect')
  const target = leaf.padEnd(length, 'x')
  const error = 'e'.repeat(errorLength)
  const [tool] = parseLiveTools([{ id: leaf, name: 'read_file', status: 'error', target: explicit ? target : undefined,
    args: { path: target }, errorText: '\t' + error + '\n' }])
  assert.equal(tool.target, length <= 500 ? target : target.slice(0, 499) + '…')
  assert.equal(tool.errorText, errorLength <= 160 ? error : error.slice(0, 159) + '…')
})

property('canonical activity reconciles tool results without hiding unrelated running work', [word, ints(1, 1000), bools()], () => (detail, seq, failed) => {
  const call = { seq, role: 'assistant', blocks: [
    { type: 'thinking', text: detail },
    { type: 'toolCall', id: 'first', name: 'read_file', args: { path: detail } },
    { type: 'toolCall', id: 'second', name: 'bash', args: { command: detail } },
  ] }
  const result = { role: 'toolResult', isError: failed, blocks: [{ type: 'text', text: detail }] }
  const feed = committedQuietFeed([call], new Map([['first', result]]), true)
  assert.deepEqual(feed.thinkingPhases, [detail])
  assert.deepEqual(feed.tools.map(item => [item.id, item.status, item.errorText]), [
    ['first', failed ? 'error' : 'done', failed ? detail : undefined],
    ['second', 'running', undefined],
  ])
})

property('activity file links preserve URL-safe session IDs and literal file names', [session_ids(), word, text(1, 16, 'abc0é漢 #?%+-')], () => (id, folder, leaf) => {
  const file = 'f' + leaf.replaceAll('/', '_')
  const url = new URL(sessionFileUrl(`/Users/test/.aside/u/1/sessions/2026-03-04_${id}/${folder}/${file}`), 'https://relay.test')
  assert.deepEqual(url.pathname.split('/').slice(1).map(decodeURIComponent), ['api', 'sessions', id, 'file', folder, file])
  assert.equal(url.search, '')
  assert.equal(url.hash, '')
})

property('response decoders reject corrupt counters roles blocks and usage', [ints(0, 100), word, bools()], () => (count, value, flag) => {
  const item = { id: value, title: 'Title', status: 'idle', unread: flag, isPinned: false, updatedAt: '',
    mtime: count, preview: 'Answer ' + value, lastPrompt: 'Prompt ' + value, bytes: count, hasLog: true }
  const page = { items: [item], total: count + 1, matched: count + 1 }
  const upload = { id: value, name: value, mime: 'text/plain', bytes: count, url: '/file' }
  const message = { seq: count, role: 'assistant', blocks: [{ type: 'text', text: value }] }
  const usage = { providerId: value, windows: [{ label: 'Weekly', kind: 'weekly', usedPercent: count }] }
  const response = { sessionId: value, messages: [message], offset: count, nextSeq: count + 1, running: flag }
  const model = { provider: value, modelId: 'example', thinkingLevel: 'high', fastMode: flag }
  const decodedPage = parseSessionsResponse(page)
  assert.equal(decodedPage.total, count + 1)
  assert.equal(decodedPage.items[0].preview, item.preview)
  assert.equal(decodedPage.items[0].lastPrompt, item.lastPrompt)
  assert.equal(parseMessagesResponse(response).nextSeq, count + 1)
  assert.deepEqual(parseUploadAttachment(upload), upload)
  assert.deepEqual(parseChatMessage(message).blocks, message.blocks)
  assert.equal(parseUsage(usage).windows[0].usedPercent, count)
  assert.deepEqual(parseModelConfig(model), model)
  const invalid = { message: 'Invalid server response.' }
  assert.throws(() => parseSessionsResponse({ ...page, items: [{ ...item, preview: count }] }), invalid)
  for (const number of [-count - 1, count + .5, NaN, Infinity, Number.MAX_SAFE_INTEGER + count + 1]) {
    assert.throws(() => parseSessionsResponse({ ...page, total: number }), invalid)
    assert.throws(() => parseMessagesResponse({ ...response, offset: number }), invalid)
    assert.throws(() => parseUploadAttachment({ ...upload, bytes: number }), invalid)
  }
  assert.throws(() => parseChatMessage({ ...message, role: 'developer-' + value }), invalid)
  assert.throws(() => parseChatMessage({ ...message, blocks: [{ type: 'missing-' + value }] }), invalid)
  assert.throws(() => parseUsage({ ...usage, windows: [{ ...usage.windows[0], usedPercent: 101 + count }] }), invalid)
  assert.throws(() => parseModelConfig({ ...model, fastMode: String(flag) }), invalid)
})

property('socket watchdog respects visible heartbeat and suspension boundaries', [ints(100_000, 900_000), ints(-9999, 9999)], () => (now, offset) => {
  const lastTickAt = now - 10_000
  const lastMessageAt = now - 50_000 + offset
  assert.equal(isSocketSilent({ lastMessageAt, lastTickAt, now, visible: true }), offset < 0)
  assert.equal(isSocketSilent({ lastMessageAt: 0, lastTickAt, now, visible: false }), false)
  assert.equal(isSocketSilent({ lastMessageAt: 0, lastTickAt: now - 20_001, now, visible: true }), false)
  assert.equal(isSocketSilent({ lastMessageAt: 0, lastTickAt, now, visible: true }), true)
})

property('Home prioritizes action running and unread while closed trays stay hidden', [
  lists(dicts({ status: sampled_from(['waiting', 'suspended', 'running', 'idle']), unread: bools(), archived: bools() }), 4, 14),
  ints(1, 100_000), bools(), bools(), bools(),
], () => (rows, time, open, dragging, closing) => {
  const sessions = rows.map((row, id) => ({ ...row, id, mtime: time + id }))
  const chronological = sessions.slice().reverse().filter(row => !row.archived)
  const expected = [
    ...chronological.filter(row => row.status === 'waiting' || row.status === 'suspended').map(row => [row.id, 'ACT']),
    ...chronological.filter(row => row.status === 'running').map(row => [row.id, 'LIVE']),
    ...chronological.filter(row => row.status === 'idle' && row.unread).map(row => [row.id, 'READY']),
  ]
  assert.deepEqual(liveAndReady(sessions).map(({ session, badge }) => [session.id, badge]), expected)
  assert.equal(swipeVisibility(open, dragging, closing), open || dragging || closing ? 'visible' : 'hidden')
})

const globalRestorers = new WeakMap()

function putGlobals(t, values) {
  if (!globalRestorers.has(t)) {
    const restorers = []
    globalRestorers.set(t, restorers)
    t.after(() => {
      for (const restore of restorers.reverse()) restore()
    })
  }
  const restorers = globalRestorers.get(t)
  for (const [name, value] of Object.entries(values)) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, name)
    Object.defineProperty(globalThis, name, { configurable: true, value })
    restorers.push(() => {
      if (previous) Object.defineProperty(globalThis, name, previous)
      else delete globalThis[name]
    })
  }
}

function withDom(t, cleanups = []) {
  const { window } = new JSDOM('<meta name="color-scheme"><meta name="theme-color"><main></main>', { url: 'https://relay.test/' })
  t.after(async () => {
    try {
      for (const cleanup of cleanups) await cleanup()
    } finally { window.close() }
  })
  putGlobals(t, {
    window, document: window.document, sessionStorage: window.sessionStorage, localStorage: window.localStorage,
    DOMParser: window.DOMParser, getComputedStyle: window.getComputedStyle.bind(window), location: window.location,
    history: window.history, navigator: window.navigator, MutationObserver: window.MutationObserver,
    innerHeight: window.innerHeight, Node: window.Node, PointerEvent: window.PointerEvent,
    requestAnimationFrame: callback => window.setTimeout(callback), IS_REACT_ACT_ENVIRONMENT: true,
  })
  return window
}

function withDialogDom(t) {
  const window = withDom(t)
  window.matchMedia = query => ({
    matches: query === '(prefers-reduced-motion: reduce)', addEventListener() {}, removeEventListener() {},
    addListener() {}, removeListener() {},
  })
  const { prototype } = window.HTMLDialogElement
  prototype.showModal ??= function () { this.setAttribute('open', '') }
  prototype.close ??= function () { this.removeAttribute('open') }
  window.HTMLElement.prototype.attachEvent ??= () => {}
  window.HTMLElement.prototype.detachEvent ??= () => {}
  putGlobals(t, {
    matchMedia: window.matchMedia, Element: window.Element, HTMLElement: window.HTMLElement,
    HTMLDialogElement: window.HTMLDialogElement, SVGElement: window.SVGElement,
  })
  return window
}

property('launch screen holds for its first ripple after the app paints', [ints(0, 2000), bools(), bools(), bools()], t => {
  const window = withDom(t)
  let now, frames, scheduled, reduce
  window.matchMedia = () => ({ matches: reduce })
  putGlobals(t, {
    performance: { now: () => now },
    requestAnimationFrame: callback => frames.push(callback),
    setTimeout: (callback, delay) => scheduled.push({ callback, delay }),
  })
  return async (elapsed, reduced, appAlreadyPresent, transitionEnds) => {
    now = elapsed
    frames = []
    scheduled = []
    reduce = reduced
    document.querySelector('main').innerHTML = '<div id="boot"></div><div id="root"></div>'
    const app = document.getElementById('root')
    const boot = document.getElementById('boot')
    const renderApp = () => app.append(document.createElement('article'))
    if (appAlreadyPresent) renderApp()
    dismissBootScreen()
    if (!appAlreadyPresent) {
      assert.equal(frames.length + scheduled.length, 0)
      renderApp()
      await Promise.resolve()
    }
    if (!reduced && elapsed < 1400) {
      assert.equal(frames.length, 0)
      const { delay, callback } = scheduled.shift()
      assert.equal(delay, 1400 - elapsed)
      callback()
    }
    assert.ok(boot.isConnected)
    frames.shift()()
    assert.ok(boot.isConnected)
    frames.shift()()
    if (!reduced) {
      assert.ok(boot.classList.contains('boot-out'))
      assert.equal(scheduled.length, 1)
      if (transitionEnds) boot.dispatchEvent(new window.Event('transitionend'))
      else scheduled.shift().callback()
    }
    assert.equal(boot.isConnected, false)
  }
})

property('disabling notifications waits for an in-flight restore before removing the subscription', [word, ints(0, 6), bools()], t => {
  const window = withDom(t)
  function Harness({ chat, notify, capture }) {
    capture(usePushNotifications(chat, notify))
    return null
  }
  const notification = { permission: 'granted' }
  putGlobals(t, { Notification: notification, matchMedia: () => ({ matches: true }) })
  Object.defineProperties(window, { Notification: { value: notification }, PushManager: { value: {} },
    isSecureContext: { value: true } })
  Object.defineProperty(document, 'visibilityState', { value: 'visible' })
  let registration
  Object.defineProperty(navigator, 'serviceWorker', { value: { register: async () => registration } })
  return async (label, focuses, failRestore) => {
    const key = Buffer.alloc(65, 7)
    const id = 'a'.repeat(64)
    const records = []
    const notices = []
    const blocked = Promise.withResolvers()
    let restored = false
    let notificationState
    let subscription = {
      options: { applicationServerKey: Uint8Array.from(key).buffer },
      toJSON: () => ({ endpoint: 'https://push.example.test/' + label }),
      async unsubscribe() { records.push('unsubscribe'); subscription = null; return true },
    }
    registration = { active: true, pushManager: { getSubscription: async () => subscription } }
    const chat = {
      isReady: true, authError: false, isConnected: true,
      async request(path, options) {
        if (path === '/api/push/config') return Response.json({ publicKey: key.toString('base64url') })
        if (path === '/api/push/presence') return Response.json({})
        if (options.method === 'DELETE') {
          records.push(path)
          return Response.json({})
        }
        assert.equal(path, '/api/push/subscriptions')
        assert.equal(JSON.parse(options.body).subscription.endpoint, 'https://push.example.test/' + label)
        if (restored) {
          records.push('restore started')
          await blocked.promise
          records.push('restore finished')
          if (failRestore) throw new Error('test network error')
        }
        restored = true
        return Response.json({ id })
      },
    }
    const root = createRoot(document.querySelector('main'))
    try {
      await act(() => root.render(createElement(Harness, {
        chat, notify: message => notices.push(message), capture: value => { notificationState = value },
      })))
      assert.equal(notificationState.status, 'enabled')
      await act(() => {
        for (let index = 0; index <= focuses; index++) window.dispatchEvent(new window.Event('focus'))
      })
      await act(async () => {
        const disabling = notificationState.disable()
        try { assert.deepEqual(records, ['restore started']) }
        finally { blocked.resolve(); await disabling }
      })
      assert.equal(notificationState.status, 'disabled')
      assert.deepEqual(records, ['restore started', 'restore finished', 'unsubscribe', '/api/push/subscriptions/' + id])
      assert.deepEqual(notices, ['Notifications turned off.'])
    } finally {
      blocked.resolve()
      await act(() => root.unmount())
    }
  }
})

property('composer draft scope and context references survive navigation', [session_ids(), word, ints(1, 110), bools()], t => {
  withDom(t)
  return (id, name, size, isNew) => {
    sessionStorage.clear()
    const message = (name + ' ').repeat(size)
    const skill = '[@skill "' + name + '"](/skills/' + name + '(v2))'
    const scope = isNew ? undefined : id
    saveComposerDraft(scope, skill + '\n' + message)
    assert.equal(readComposerDraft(scope), skill + '\n' + message)
    assert.equal(readComposerDraft(id + '-other'), '')
    assert.equal(promptTitle(readComposerDraft(scope)), message.trim().slice(0, 72))
    saveComposerDraft(scope, '')
    assert.equal(readComposerDraft(scope), '')
  }
})

property('slash skills parse complete tokens and preserve ordinary text', [word, ints(0, 10)], () => (name, count) => {
  const query = '/' + name
  assert.equal(slashQueryAt(query, query.length)?.query, name)
  const sentence = 'ordinary '.repeat(count + 1) + 'prefix' + query
  assert.equal(slashQueryAt(sentence, sentence.length), undefined)
  assert.match(skillReference({ name, path: '/skills/' + name }), /^\[@skill "/)
})

property('theme validation rejects CSS values and only shares safe local font metadata', [text(), word, bools(), ints(0, 100), bools()], t => {
  const window = withDom(t)
  const style = document.createElement('style')
  style.textContent = 'html[data-theme="light"] { --canvas: #f9f7f2 } html[data-theme="dark"] { --canvas: #141210 }'
  document.head.append(style)
  return (noise, label, dark, index, wallpaper) => {
    const theme = dark ? 'dark' : 'light'
    const root = document.documentElement
    const meta = document.querySelector('meta[name="theme-color"]')
    root.removeAttribute('style')
    document.body.removeAttribute('style')
    for (const link of document.querySelectorAll('link[data-appearance-font]')) link.remove()
    meta.setAttribute('media', '(prefers-color-scheme: dark)')
    localStorage.clear()
    const presets = THEME_PRESETS.filter(item => item.scheme === theme)
    const chosen = presets[index % presets.length]
    const preset = wallpaper ? undefined : chosen
    const canvas = preset?.background ?? (dark ? '#141210' : '#f9f7f2')
    const nativeMessages = []
    window.webkit = { messageHandlers: { asideNative: { postMessage: message => nativeMessages.push(message) } } }
    localStorage.setItem('asideRelayAppearance', JSON.stringify({
      lightPreset: wallpaper ? 'relay-wallpaper' : dark ? 'relay' : chosen.id,
      darkPreset: wallpaper ? 'relay-wallpaper' : dark ? chosen.id : 'relay',
      accent: 'url(' + noise + ')', uiFont: 'unknown-' + label,
    }))
    const appearance = loadAppearance()
    assert.equal(appearance.accent, '')
    assert.equal(appearance.uiFont, 'system')
    assert.equal(appearance.lightPreset, !dark && !wallpaper ? chosen.id : 'relay')
    assert.equal(appearance.darkPreset, wallpaper ? 'relay-wallpaper' : dark ? chosen.id : 'relay')
    applyTheme(theme, appearance)
    const expectedColor = document.createElement('span').style
    expectedColor.backgroundColor = canvas
    assert.equal(document.querySelector('meta[name="color-scheme"]').content, theme)
    assert.equal(root.style.getPropertyValue('--primary'), preset?.accent ?? (dark ? '#d9a052' : '#1f5c43'))
    assert.equal(meta.content, canvas)
    assert.equal(meta.hasAttribute('media'), false)
    assert.equal(root.style.backgroundColor, expectedColor.backgroundColor)
    assert.equal(document.body.style.backgroundColor, expectedColor.backgroundColor)
    assert.equal(root.style.colorScheme, theme)
    assert.equal(root.dataset.wallpaper, dark && wallpaper ? 'on' : 'off')
    assert.deepEqual(nativeMessages, ['theme:' + theme])
    document.documentElement.dataset.fontStylesheets = JSON.stringify(['/api/font/css/inter', 'https://other.test/' + label, noise, 22])
    assert.deepEqual(visualTheme().fontStylesheets, ['/api/font/css/inter'])
  }
})

property('visual frame strips inherited policies and accepts theme messages only from its parent', [word, ints(1, 100)], t => {
  const window = withDom(t)
  return (label, delay) => {
    const id = 'visual-' + delay
    const output = visualDocument(`<html><head><base href="https://other.test/"><meta http-equiv="refresh" content="${delay}"><meta http-equiv="Content-Security-Policy" content="default-src *"></head><body><main>${label}</main></body></html>`, id)
    const page = new window.DOMParser().parseFromString(output, 'text/html')
    assert.equal(page.querySelector('base'), null)
    assert.equal(page.querySelector('meta[http-equiv="refresh"]'), null)
    const policies = page.querySelectorAll('meta[http-equiv="Content-Security-Policy"]')
    assert.equal(policies.length, 1)
    assert.match(policies[0].content, /connect-src 'none'/)
    assert.equal(page.querySelector('main').textContent, label)
    const listeners = new Map()
    const ready = []
    const parent = { postMessage: message => ready.push(message) }
    vm.runInNewContext(page.querySelector('script').textContent, {
      document: page, parent, addEventListener: (type, listener) => listeners.set(type, listener),
    })
    listeners.get('DOMContentLoaded')()
    assert.equal(ready[0].id, id)
    assert.equal(ready[0].type, 'aside.visual.ready')
    const data = { type: 'aside.visual.theme', id, variables: { '--background': label }, scheme: 'dark',
      fontStylesheets: ['/api/font/css/inter', '/api/font/css/inter', 'https://other.test/' + label, null] }
    const receive = listeners.get('message')
    receive({ source: {}, data })
    receive({ source: parent, data: { ...data, id: id + '-other' } })
    assert.equal(page.documentElement.style.getPropertyValue('--background'), '')
    receive({ source: parent, data })
    assert.equal(page.documentElement.style.getPropertyValue('--background'), label)
    assert.equal(page.documentElement.style.colorScheme, 'dark')
    assert.equal(page.querySelectorAll('link[href$="/api/font/css/inter"]').length, 1)
    assert.equal(page.querySelector('link[href^="https://other.test/"]'), null)
  }
})

property('haptics honor user preference and touch iPad classification', [word, ints(1, 15), bools()], () => (version, touches, enabled) => {
  assert.equal(loadHaptics({ getItem: () => enabled ? 'on' : 'off' }), enabled)
  const mac = { userAgent: 'Macintosh ' + version, platform: 'MacIntel' }
  assert.equal(isIos({ ...mac, maxTouchPoints: touches + 1 }), true)
  assert.equal(isIos({ ...mac, maxTouchPoints: 0 }), false)
  assert.equal(isIos({ userAgent: 'iPhone ' + version, platform: '', maxTouchPoints: 0 }), true)
})

property('phone popover ignores phantom pointerdowns and closes on real outside taps', [
  ints(-1000, -1), ints(-1000, -1), ints(0, 1000), ints(0, 1000),
], async t => {
  const cleanups = []
  const window = withDom(t, cleanups)
  window.HTMLElement.prototype.showPopover = () => {}
  const { PopoverMenu } = await components()
  const anchor = document.createElement('button')
  document.body.append(anchor)
  const root = createRoot(document.querySelector('main'))
  cleanups.push(() => act(() => root.unmount()))
  let closed = 0
  await act(() => root.render(createElement(PopoverMenu, {
    anchor, label: 'Options', onClose: () => { closed += 1 },
  }, createElement('button', null, 'Rename'))))
  const item = document.querySelector('[role="menu"] button')
  assert.ok(item)
  const tap = (target, clientX, clientY) => target.dispatchEvent(
    new window.PointerEvent('pointerdown', { bubbles: true, clientX, clientY }),
  )
  return (negativeX, negativeY, x, y) => {
    closed = 0
    tap(document.body, negativeX, y)
    tap(document.body, x, negativeY)
    tap(document.documentElement, -1, -1)
    tap(document.documentElement, x, y)
    tap(anchor, x, y)
    tap(item, x, y)
    assert.equal(closed, 0)
    tap(document.body, x, y)
    assert.equal(closed, 1)
  }
})

property('chat bootstrap uses saved credentials across transient failures and restores only eligible conversations', [
  session_ids(), sampled_from(['web', 'saved', 'network', 'unavailable', 'denied']),
  sampled_from(['saved', 'missing', 'invalid', 'new', 'prompt', 'route']), ints(0, 20), bools(),
], async t => {
  const { useChat } = await components()
  const window = withDom(t)
  let observed, sockets, requests, fetchFixture
  class Socket {
    static CONNECTING = 0
    static OPEN = 1
    readyState = Socket.CONNECTING
    constructor(url) { this.url = url; sockets.push(this) }
    close() { this.readyState = 3 }
  }
  putGlobals(t, { WebSocket: Socket, fetch: (...args) => fetchFixture(...args) })
  function Probe() { observed = useChat(); return null }
  return async (id, auth, mode, seq, closeBeforeOpen) => {
    const unexpected = []
    requests = []
    sockets = []
    window.localStorage.clear()
    window.localStorage.setItem('token', 'saved-' + id)
    window.localStorage.setItem('lastSession', mode === 'invalid' ? '../' + id : id)
    if (mode === 'new') window.localStorage.setItem('lastSessionMode', 'new')
    const target = mode === 'route' ? 'route-' + id.slice(6) : id
    window.history.replaceState({}, '', mode === 'route' ? '/c/' + target : mode === 'prompt' ? '/#prompt=hello' : '/')
    const token = (auth === 'web' ? 'web-' : 'saved-') + id
    fetchFixture = async (path, init) => {
      requests.push([path, new Headers(init?.headers).get('authorization')])
      if (path === '/api/web-token') return auth === 'web' ? Response.json({ token }) : new Response('', { status: 403 })
      if (path === '/api/auth') {
        if (!sockets.length && auth === 'network') throw new TypeError('network unavailable')
        if (!sockets.length && auth === 'unavailable') return new Response('', { status: 503 })
        if (auth === 'denied') return new Response('', { status: 401 })
        return Response.json({})
      }
      if (path.startsWith('/api/sessions?')) return auth === 'denied' ? new Response('', { status: 401 }) : Response.json({ items: [], total: 0, matched: 0 })
      if (path.endsWith('/read')) return Response.json({})
      if (path.endsWith('/followups')) return Response.json({ items: [], isPaused: false })
      if (path.startsWith(`/api/sessions/${target}/messages?`)) return Response.json({
        sessionId: target, messages: mode === 'missing' ? [] : [{ role: 'user', seq, blocks: [{ type: 'text', text: 'hello' }] }],
        offset: 0, nextSeq: seq + 1, running: false,
      })
      unexpected.push(path)
      return new Response('', { status: 404 })
    }
    const root = createRoot(document.querySelector('main'))
    try {
      await act(() => root.render(createElement(Probe)))
      assert.equal(observed.isReady, true)
      assert.deepEqual(unexpected, [])
      assert.deepEqual(requests[0], ['/api/web-token', null])
      if (auth !== 'web') assert.deepEqual(requests[1], ['/api/auth', 'Bearer saved-' + id])
      if (auth === 'denied') {
        assert.match(observed.authError, /^Authentication failed/)
        assert.equal(sockets.length, 0)
        assert.ok(requests.slice(2).every(([path, authorization]) => path.startsWith('/api/sessions?') && authorization === null))
        return
      }
      assert.equal(observed.authError, undefined)
      assert.equal(window.localStorage.getItem('token'), token)
      assert.deepEqual(sockets.map(socket => socket.url), ['wss://relay.test/ws'])
      assert.ok(requests.some(([path, authorization]) => path.startsWith('/api/sessions?') && authorization === 'Bearer ' + token))
      const restored = mode === 'saved' || mode === 'route'
      assert.equal(observed.sessionId, restored ? target : undefined)
      assert.equal(window.location.pathname, restored ? '/c/' + target : '/')
      assert.equal(requests.some(([path]) => path.includes('/messages?')), restored || mode === 'missing')
      const priorAuthRequests = requests.filter(([path]) => path === '/api/auth').length
      await act(() => {
        const first = sockets[0]
        if (!closeBeforeOpen) first.onopen()
        first.onclose({ code: closeBeforeOpen ? 1006 : 4401 })
      })
      assert.deepEqual(sockets.map(socket => socket.url), ['wss://relay.test/ws', 'wss://relay.test/ws'])
      assert.deepEqual(requests.filter(([path]) => path === '/api/auth').slice(priorAuthRequests),
        [['/api/auth', 'Bearer ' + token]])
      assert.equal(observed.authError, undefined)
    } finally {
      await act(() => root.unmount())
    }
  }
})

property('view refresh coalesces foreground events and aborts work when hidden', [
  ints(50, 900), lists(sampled_from(['focus', 'online', 'pageshow']), 1, 8), bools(),
], t => {
  const window = withDom(t)
  let visible, nextTimer, pending, sequence
  const timers = new Map()
  Object.defineProperty(document, 'visibilityState', { get: () => visible ? 'visible' : 'hidden' })
  window.setTimeout = (work, delay) => {
    timers.set(++nextTimer, { work, delay })
    return nextTimer
  }
  window.clearTimeout = id => timers.delete(id)
  const refresh = signal => {
    const response = Promise.withResolvers()
    pending.push({ signal, ...response })
    return response.promise
  }
  function Probe({ interval }) { useAutoRefresh(refresh, interval); return null }
  return async (interval, events, hidesEarly) => {
    visible = true
    nextTimer = 0
    pending = []
    sequence = 0
    timers.clear()
    const root = createRoot(document.querySelector('main'))
    const tick = expected => {
      assert.deepEqual([...timers.values()].map(({ delay }) => delay), [expected])
      const [id, timer] = timers.entries().next().value
      timers.delete(id)
      timer.work()
    }
    try {
      await act(() => root.render(createElement(Probe, { interval })))
      for (const event of events) window.dispatchEvent(new window.Event(event))
      assert.equal(pending.length, 1)
      if (hidesEarly) {
        visible = false
        document.dispatchEvent(new window.Event('visibilitychange'))
        assert.equal(pending[0].signal.aborted, true)
      }
      pending[sequence++].resolve()
      await Promise.resolve()
      tick(0)
      assert.equal(pending.length, hidesEarly ? 1 : 2)
      if (hidesEarly) {
        visible = true
        document.dispatchEvent(new window.Event('visibilitychange'))
      }
      assert.equal(pending.length, 2)
      pending[sequence++].resolve()
      await Promise.resolve()
      tick(interval)
      assert.equal(pending.length, 3)
      assert.equal(pending[2].signal.aborted, false)
    } finally {
      await act(() => root.unmount())
      for (const request of pending) request.resolve()
      assert.ok(pending.every(request => request.signal.aborted || request !== pending.at(-1)))
      assert.equal(timers.size, 0)
    }
  }
})

const modelCases = [word, session_ids(), sampled_from(['low', 'high']), bools()]

property('superseded model mutations cannot overwrite a new conversation', modelCases, async t => {
  const { useModelSelection } = await components()
  const window = withDom(t)
  let selection
  function Probe({ chat, notify }) { selection = useModelSelection(chat, notify); return null }
  return async (name, id, effort, staleSucceeds) => {
    window.localStorage.clear()
    const previous = 'a-' + id, next = 'b-' + id
    const model = { id: 'm-' + name, name, provider: 'test', thinkingLevels: ['low', 'high'], supportsFastMode: true }
    const config = { modelId: model.id, provider: model.provider, thinkingLevel: effort, fastMode: false }
    const nextConfig = { ...config, thinkingLevel: effort === 'low' ? 'high' : 'low', fastMode: true }
    const response = Promise.withResolvers()
    const notices = [], mutations = []
    const request = async (path, init) => {
      if (init?.method === 'PUT') {
        mutations.push({ path, ...init })
        return response.promise
      }
      return Response.json({ items: [model], current: path.endsWith(next) ? nextConfig : config })
    }
    const notify = (...args) => notices.push(args)
    const root = createRoot(document.querySelector('main'))
    const select = sessionId => act(() => root.render(createElement(Probe, { chat: { sessionId, request, isReady: true }, notify })))
    try {
      await select(previous)
      assert.deepEqual(selection.current, config)
      let update
      await act(() => { update = selection.select(model, nextConfig.thinkingLevel) })
      assert.deepEqual(mutations.map(mutation => mutation.path), ['/api/sessions/' + previous + '/model'])
      assert.equal(JSON.parse(mutations[0].body).thinkingLevel, nextConfig.thinkingLevel)
      assert.equal(selection.isUpdating, true)
      await select(next)
      assert.equal(mutations[0].signal.aborted, true)
      assert.deepEqual(selection.current, nextConfig)
      await act(async () => {
        if (staleSucceeds) response.resolve(Response.json(config))
        else response.reject(new Error('stale failure'))
        assert.equal(await update, false)
      })
      assert.deepEqual(selection.current, nextConfig)
      assert.equal(selection.isUpdating, false)
      assert.deepEqual(notices, [])
      assert.equal(window.localStorage.getItem('asideModel'), null)
    } finally {
      await act(() => root.unmount())
    }
  }
})

property('context picker ignores stale roots, tabs and folder responses after a conversation switch', [
  session_ids(), word, bools(), bools(),
], async t => {
  const { ContextPicker } = await components()
  const window = withDialogDom(t)

  return async (id, name, staleFolder, rejectStale) => {
    const previous = 'a-' + id, next = 'b-' + id
    const stale = Promise.withResolvers()
    const seen = []
    const request = async (path, { signal }) => {
      const { pathname, searchParams } = new URL(path, window.location.href)
      const session = searchParams.get('session')
      const old = session === previous
      const label = (old ? 'Previous ' : 'Current ') + name
      seen.push({ pathname, session, signal })
      switch (pathname) {
        case '/api/native/files/roots':
          if (old && !staleFolder) return stale.promise
          return Response.json({ items: [{ id: session, name: label, path: '/' + session }] })
        case '/api/tabs':
          return Response.json({ tabs: [{ targetId: session, title: label + ' tab', url: 'https://example.test/' + session }] })
        case '/api/native/files/browse':
          return stale.promise
        case '/api/native/workspace/skills':
          return Response.json([])
        default:
          assert.fail(path)
      }
    }
    const root = createRoot(document.querySelector('main'))
    const close = () => {}
    const open = sessionId => act(() => root.render(createElement(ContextPicker, { request, sessionId, onClose: close })))
    const labels = () => [...document.querySelectorAll('dialog strong')].map(element => element.textContent)
    try {
      await open(previous)
      if (staleFolder) {
        const folder = [...document.querySelectorAll('dialog button')].find(button => button.querySelector('strong')?.textContent === 'Previous ' + name)
        assert.ok(folder)
        await act(() => folder.click())
      }
      const stalePath = staleFolder ? '/api/native/files/browse' : '/api/native/files/roots'
      const oldRequest = seen.find(call => call.pathname === stalePath && call.session === previous)
      assert.equal(oldRequest?.signal.aborted, false)
      await open(next)
      assert.equal(oldRequest.signal.aborted, true)
      const expected = ['Current ' + name, 'Current ' + name + ' tab']
      assert.deepEqual(labels(), expected)
      await act(() => {
        if (rejectStale) stale.reject(new Error('stale failure'))
        else stale.resolve(Response.json({ items: [{
          id: 'stale', name: 'Previous ' + name, kind: 'file', path: '/old', absolutePath: '/old',
        }] }))
      })
      assert.deepEqual(labels(), expected)
      assert.equal(document.querySelector('dialog [role="status"]'), null)
    } finally {
      await act(() => root.unmount())
    }
  }
})

property('phone starters select high Opus until the current starter is manually overridden', [word, sampled_from(['low', 'high']), bools()], async t => {
  const { useModelSelection } = await components()
  const window = withDom(t)
  let selection
  function Probe({ chat, starter, notify }) { selection = useModelSelection(chat, notify, starter); return null }
  return async (name, effort, catalogHasOpus) => {
    window.localStorage.clear()
    const opus = { id: 'claude-opus-5-5', name: 'Opus', provider: 'claude-code', thinkingLevels: ['low', 'high'], supportsFastMode: false }
    const saved = { id: 'm-' + name, name, provider: 'test', thinkingLevels: ['low', 'high'], supportsFastMode: true }
    const defaultConfig = { modelId: saved.id, provider: saved.provider, thinkingLevel: effort, fastMode: true }
    const opusConfig = { modelId: opus.id, provider: opus.provider, thinkingLevel: 'high', fastMode: false }
    window.localStorage.setItem('asideModel', saved.provider + '/' + saved.id)
    window.localStorage.setItem('asideThinkingLevel', effort)
    const items = catalogHasOpus ? [saved, opus] : [saved]
    const chat = { isReady: true, request: async () => Response.json({ items, current: defaultConfig }) }
    const notify = () => assert.fail('an in-memory preference must save')
    const root = createRoot(document.querySelector('main'))
    const starter = { title: name }
    try {
      await act(() => root.render(createElement(Probe, { chat, starter, notify })))
      assert.deepEqual(selection.current, catalogHasOpus ? opusConfig : defaultConfig)
      await act(async () => assert.equal(await selection.select(saved, effort), true))
      assert.deepEqual(selection.current, defaultConfig)
      await act(() => root.render(createElement(Probe, { chat, starter: { title: name + ' next' }, notify })))
      assert.deepEqual(selection.current, catalogHasOpus ? opusConfig : defaultConfig)
    } finally {
      await act(() => root.unmount())
    }
  }
})

property('queued document attachments keep their names and open as isolated file links', [
  session_ids(), lists(word, 2, 5), ints(0, 20),
], async t => {
  const { QueuedBubble } = await components()
  const cleanups = []
  const window = withDom(t, cleanups)
  const root = createRoot(document.querySelector('main'))
  cleanups.push(() => act(() => root.unmount()))
  const ignore = () => {}
  return async (id, names, index) => {
    const attachments = names.map((value, i) => {
      const name = i === 0 ? value + '.png' : value + ' #' + i + '.pdf'
      return { id: id + '-' + i, name, mime: i === 0 ? 'image/png' : 'application/pdf', url: '/api/uploads/' + id + '/' + encodeURIComponent(name) }
    })
    await act(() => root.render(createElement(QueuedBubble, {
      message: { id, status: 'queued', prompt: 'Files', attachments }, index, chat: { isRunning: false },
      isEditing: false, isAnotherEditing: false, editText: '', onEditTextChange: ignore, onEditingChange: ignore,
    })))
    const queue = window.document.querySelector('article')
    assert.equal(queue.getAttribute('aria-label'), 'Queued message ' + (index + 1))
    assert.deepEqual([...queue.querySelectorAll('img')].map(img => [img.getAttribute('src'), img.alt]), [[attachments[0].url, attachments[0].name]])
    assert.deepEqual([...queue.querySelectorAll('a')].map(link => [link.getAttribute('href'), link.textContent, link.target, link.rel]),
      attachments.slice(1).map(attachment => [attachment.url, attachment.name, '_blank', 'noopener noreferrer']))
  }
})

property('ordered Markdown lists preserve nested bullets and route relative images through the conversation', [
  session_ids(), ints(1, 200), lists(word, 2, 4), word, bools(),
], async t => {
  const { Messages } = await components()
  const window = withDom(t)
  putGlobals(t, { matchMedia: () => ({ matches: false }) })
  const container = window.document.querySelector('main')
  const ignore = () => {}
  return (id, start, items, name, live) => {
    const relative = 'assets/' + encodeURIComponent(name + ' #1.png')
    const remote = 'https://example.test/' + encodeURIComponent(name)
    const body = items.flatMap((item, index) => [
      (start + index) + '. Item ' + item,
      ' '.repeat(String(start + index).length + 2) + '- Nested ' + item,
    ]).join('\n') + '\n\n![Relative](' + relative + ')\n\n![Remote](' + remote + ')'
    const chat = {
      sessionId: id, isRunning: live, queuedMessages: [],
      messages: live ? [] : [{ role: 'assistant', seq: 1, blocks: [{ type: 'text', text: body }] }],
      liveAssistant: live ? { streamId: 'live', done: false, text: body } : undefined,
    }
    container.innerHTML = renderToStaticMarkup(createElement(Messages, {
      chat, modelCatalog: [], listRef: { current: null }, notify: ignore, onZoom: ignore,
    }))
    const [ordered, ...others] = container.querySelectorAll('.markdown ol')
    assert.ok(ordered)
    assert.deepEqual(others, [])
    assert.equal(ordered.start, start)
    assert.deepEqual([...ordered.children].map(item => [item.firstChild.textContent.trim(), item.querySelector('ul > li')?.textContent]),
      items.map(item => ['Item ' + item, 'Nested ' + item]))
    assert.deepEqual([...container.querySelectorAll('.markdown img')].map(img => [img.alt, img.getAttribute('src')]), [
      ['Relative', '/api/sessions/' + encodeURIComponent(id) + '/file/' + relative], ['Remote', remote],
    ])
  }
})

function withMessageDom(t) {
  const window = withDialogDom(t)
  Object.defineProperty(window.document, 'fonts', { value: { load: async () => [], ready: Promise.resolve() } })
  Object.defineProperties(window.HTMLElement.prototype, {
    offsetHeight: { get: () => 640 }, scrollHeight: { get: () => 640 },
  })
  let nextFrame = 0
  const frames = new Map()
  putGlobals(t, {
    ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
    requestAnimationFrame: callback => { frames.set(++nextFrame, callback); return nextFrame },
    cancelAnimationFrame: id => frames.delete(id),
  })
  const flushFrames = async () => {
    for (let tick = 0; frames.size && tick < 10; tick++) await act(() => {
      const callbacks = [...frames.values()]
      frames.clear()
      for (const callback of callbacks) callback(tick * 16)
    })
  }
  return { window, container: window.document.querySelector('main'), flushFrames }
}

property('opening tool and thinking details survives streamed message updates', [word, word, ints(1, 200), bools()], async t => {
  const { Messages } = await components()
  const { window, container, flushFrames } = withMessageDom(t)
  const ignore = () => {}
  return async (thinking, response, seq, closeNotes) => {
    const root = createRoot(container)
    const listRef = { current: null }
    const messages = [{ role: 'assistant', seq, blocks: [{ type: 'thinking', text: thinking }, {
      type: 'toolCall', id: 'tool-' + seq, name: 'read', args: { path: 'report.txt', title: 'Read the report' },
    }] }]
    const render = value => root.render(createElement(VirtuosoMockContext.Provider, { value: { viewportHeight: 640, itemHeight: 96 } }, createElement(Messages, {
      chat: {
        sessionId: 'session-' + seq, isRunning: true, queuedMessages: [], messages,
        liveAssistant: { streamId: 'live', done: false, text: value },
      },
      modelCatalog: [], listRef, notify: ignore, onZoom: ignore, onAtBottomChange: ignore,
    })))
    const setOpen = async (details, open) => {
      assert.ok(details)
      await act(() => {
        details.open = open
        details.dispatchEvent(new window.Event('toggle', { bubbles: true }))
      })
    }
    try {
      await act(() => render(response))
      await flushFrames()
      const readActivity = () => [...container.querySelectorAll('details')]
        .find(details => details.querySelector(':scope > summary')?.textContent === 'Read the report')
      const activity = readActivity()
      assert.ok(activity, container.textContent || container.innerHTML.slice(0, 1000))
      await setOpen(activity, true)
      const notes = activity.querySelector('details')
      await setOpen(notes, true)
      assert.ok(notes.querySelector('p')?.textContent.includes(thinking))
      if (closeNotes) await setOpen(notes, false)
      await act(() => render(response + ' continued'))
      await flushFrames()
      const updated = readActivity()
      assert.equal(updated?.open, true)
      assert.equal(updated.querySelector('details')?.open, !closeNotes)
      assert.match(container.textContent, /continued/)
    } finally { await act(() => root.unmount()) }
  }
})

property('Mermaid source remains selected while more of the response streams', [word, word, bools()], async t => {
  const { Messages } = await components()
  const { window, container, flushFrames } = withMessageDom(t)
  const ignore = () => {}
  window.document.documentElement.style.setProperty('--font-content', 'system-ui, sans-serif')
  let fontFamily
  let rendered
  window.mermaid = {
    initialize: options => { fontFamily = options.fontFamily },
    render: async (_id, source) => { rendered = source; return { svg: '<svg></svg>' } },
  }
  const clip = []
  Object.defineProperty(window.navigator, 'clipboard', { value: { writeText: async value => clip.push(value) } })
  return async (label, suffix, copy) => {
    const root = createRoot(container)
    const listRef = { current: null }
    const source = 'graph TD; A[한글 ' + label + '] --> B'
    const render = trailing => root.render(createElement(VirtuosoMockContext.Provider, { value: { viewportHeight: 640, itemHeight: 96 } }, createElement(Messages, {
      chat: {
        sessionId: 'diagram-room', isRunning: true, queuedMessages: [], messages: [],
        liveAssistant: { streamId: 'diagram', done: false, text: '```mermaid\n' + source + '\n```\n\n' + trailing },
      },
      modelCatalog: [], listRef, notify: ignore, onZoom: ignore, onAtBottomChange: ignore,
    })))
    const button = name => [...container.querySelectorAll('button')].find(item => item.textContent === name)
    const sourceRegion = () => container.querySelector('[aria-label="Diagram source"]')
    try {
      await act(() => render(''))
      await flushFrames()
      const vendor = window.document.querySelector('script[src="/vendor/mermaid.min.js"]')
      await act(() => vendor.dispatchEvent(new window.Event('load')))
      assert.equal(fontFamily, 'system-ui, sans-serif')
      assert.equal(rendered.trimEnd(), source)
      assert.ok(container.querySelector('[aria-label="Diagram"] svg'))
      await act(() => button('Source').click())
      assert.equal(sourceRegion()?.textContent.trimEnd(), source)
      await act(() => render(suffix))
      await flushFrames()
      assert.equal(sourceRegion()?.textContent.trimEnd(), source)
      assert.match(container.textContent, new RegExp(suffix))
      if (copy) {
        clip.length = 0
        await act(async () => container.querySelector('[aria-label="Copy"]').click())
        assert.deepEqual(clip.map(value => value.trimEnd()), [source])
        assert.ok(container.querySelector('[aria-label="Copied"]'))
      }
      await act(() => button('Diagram').click())
      assert.ok(container.querySelector('[aria-label="Diagram"] svg'))
    } finally { await act(() => root.unmount()) }
  }
})

property('browser keeps one card per target and ignores a previous conversation response', [
  session_ids(), lists(word, 2, 4), bools(),
], async t => {
  const { BrowserPanel } = await components()
  const window = withDialogDom(t)
  putGlobals(t, { IntersectionObserver: class { observe() {} disconnect() {} } })
  Object.defineProperty(window.document, 'visibilityState', { value: 'visible' })
  const container = window.document.querySelector('main')
  return async (sessionId, labels, rejectStale) => {
    const previous = 'prev-' + sessionId
    const tabs = labels.map((title, i) => ({
      targetId: 'target-' + i, title, url: 'https://example.test/' + i, loaded: false, active: i === 0, lastAccessed: i,
    }))
    const stale = Promise.withResolvers()
    const seen = []
    const request = async (resource, { signal }) => {
      const { pathname, searchParams } = new URL(resource, window.location.href)
      assert.equal(pathname, '/api/tabs')
      const scope = searchParams.get('session')
      seen.push([scope, signal])
      if (scope === previous) return stale.promise
      return Response.json({ tabs: tabs.flatMap(tab => [tab, { ...tab, title: 'Duplicate ' + tab.title }]) })
    }
    const root = createRoot(container)
    const ignore = () => {}
    const render = scope => root.render(createElement(BrowserPanel, { request, sessionId: scope, notify: ignore, onStart: ignore, onClose: ignore }))
    const cards = () => [...container.querySelectorAll('[data-browser-tab]')].map(button => [button.dataset.browserTab, button.getAttribute('aria-label')])
    const expected = tabs.map(tab => [tab.targetId, tab.title])
    try {
      await act(() => render(previous))
      await act(() => render(sessionId))
      assert.deepEqual(seen.map(([scope]) => scope), [previous, sessionId])
      assert.equal(seen[0][1].aborted, true)
      assert.deepEqual(cards(), expected)
      assert.equal(container.querySelectorAll('[data-tab-close]').length, tabs.length)
      await act(() => {
        if (rejectStale) stale.reject(new Error('Previous tab list failed'))
        else stale.resolve(Response.json({ tabs: [{ ...tabs[0], targetId: 'previous-target' }] }))
      })
      assert.deepEqual(cards(), expected)
      assert.doesNotMatch(container.textContent, /Could not load tabs/)
    } finally { await act(() => root.unmount()) }
  }
})

property('artifact preview retries the same file and renders empty text', [
  session_ids(), word, text(0, 24), bools(), bools(),
], async t => {
  const { Artifacts } = await components()
  const window = withDialogDom(t)
  const container = window.document.querySelector('main')
  return async (id, name, value, empty, malformed) => {
    const path = 'docs/' + name + ' #1.txt'
    const content = empty ? '' : value
    const prefix = '/api/native/files/sessions/' + encodeURIComponent(id)
    const previews = []
    const request = async resource => {
      const { pathname, searchParams } = new URL(resource, window.location.href)
      if (pathname === prefix + '/artifacts') return Response.json({ items: [{
        name, path, absolutePath: '/project/' + path, bytes: Buffer.byteLength(content), mtime: 1, kind: 'text',
      }] })
      assert.equal(pathname, prefix + '/artifact-preview')
      previews.push(searchParams.get('path'))
      if (previews.length > 1) return Response.json({ content })
      if (malformed) return Response.json({ content: 0 })
      throw new Error('Preview unavailable')
    }
    const root = createRoot(container)
    try {
      await act(() => root.render(createElement(Artifacts, { sessionId: id, request, onClose() {}, notify() {} })))
      const alert = window.document.querySelector('[role="alert"]')
      assert.match(alert?.textContent ?? '', malformed ? /Invalid file preview/ : /Preview unavailable/)
      await act(() => alert.querySelector('button').click())
      assert.equal(window.document.querySelector('[role="alert"]'), null)
      assert.equal(window.document.querySelector('pre')?.textContent, content)
      assert.deepEqual(previews, [path, path])
    } finally { await act(() => root.unmount()) }
  }
})

property('sidebar shows running and unread state without flagging the open chat', [session_ids(), word, bools(), bools()], async t => {
  const { Sidebar } = await components()
  const window = withDialogDom(t)
  return (id, title, activeRunning, otherRunning) => {
    const sessions = [
      { id, title, status: 'idle', unread: true, mtime: 1 },
      { id: id + '-other', title: title + ' other', status: otherRunning ? 'running' : 'idle', unread: true, mtime: 2 },
    ]
    const html = renderToStaticMarkup(createElement(Sidebar, {
      chat: { sessions, sessionId: id, searchQuery: '', isRunning: activeRunning },
    }))
    const page = new window.DOMParser().parseFromString(html, 'text/html')
    const active = page.querySelector('button[aria-current="page"]')
    const other = page.querySelector('button[data-session-id="' + id + '-other"]')
    assert.equal(active.dataset.sessionId, id)
    assert.equal(active.querySelector('[aria-label="Unread"]'), null)
    assert.equal(active.dataset.unread, undefined)
    assert.equal(!!active.querySelector('[aria-label="Running"]'), activeRunning)
    assert.equal(other.querySelector('[role="img"]').getAttribute('aria-label'), otherRunning ? 'Running' : 'Unread')
    assert.equal(other.dataset.unread, otherRunning ? undefined : 'true')
  }
})

test('drawer follows the Home scope, hides work while away, and search still finds every chat', async t => {
  const { Sidebar } = await components()
  const window = withDialogDom(t)
  const storage = new Map()
  putGlobals(t, { localStorage: { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, String(value)), removeItem: key => storage.delete(key) } })
  const sessions = [
    { id: 'arlo-review', title: 'Arlo year-end review status check', status: 'idle', unread: true, mtime: 4 },
    { id: 'arlo-1on1', title: 'Arlo one-on-one action items', status: 'waiting', unread: false, mtime: 3 },
    { id: 'calendar', title: 'Voice: Open my calendar', status: 'idle', unread: false, mtime: 2 },
    { id: 'leo', title: "Message Leo's teacher about approved leave", status: 'idle', unread: true, mtime: 1 },
  ]
  const shown = props => {
    const html = renderToStaticMarkup(createElement(Sidebar, { chat: { sessions, sessionId: '', searchQuery: '', isRunning: false }, isDrawer: true, ...props }))
    const page = new window.DOMParser().parseFromString(html, 'text/html')
    return [...page.querySelectorAll('button[data-session-id]')].map(button => button.dataset.sessionId)
  }
  assert.deepEqual(shown({ homeScope: 'personal' }), ['calendar', 'leo'])
  assert.deepEqual(shown({ homeScope: 'work' }), ['arlo-review', 'arlo-1on1', 'calendar'])
  assert.deepEqual(shown({}), ['arlo-review', 'arlo-1on1', 'calendar', 'leo'])

  const day = new Date().toISOString().slice(0, 10)
  const later = new Date(Date.now() + 3 * 86_400_000).toISOString().slice(0, 10)
  const earlier = new Date(Date.now() - 3 * 86_400_000).toISOString().slice(0, 10)
  storage.set('asideRelayWorkAwayWindow', JSON.stringify({ from: earlier, until: later, returnDate: later }))
  assert.ok(day >= earlier)
  assert.deepEqual(shown({ homeScope: 'work' }), ['calendar'])
  assert.deepEqual(shown({ homeScope: 'personal' }), ['calendar', 'leo'])

  // Search bypasses the scope and the away filter.
  const container = window.document.createElement('div')
  window.document.body.append(container)
  const root = createRoot(container)
  const request = async () => new Response(JSON.stringify({ items: sessions.slice(0, 2).map(({ id, title, status }) => ({ id, title, status, updatedAt: new Date().toISOString() })), nextCursor: null }))
  try {
    await act(async () => root.render(createElement(Sidebar, { chat: { sessions, sessionId: '', searchQuery: 'arlo', setSearchQuery() {}, isRunning: false, isReady: false, request }, isDrawer: true, homeScope: 'personal' })))
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })
    const found = [...container.querySelectorAll('button[data-session-id]')].map(button => button.dataset.sessionId)
    assert.deepEqual(found.sort(), ['arlo-1on1', 'arlo-review'])
  } finally { await act(() => root.unmount()) }
})

test('drawer never hides chats silently: a row names them and reveals them on tap', async t => {
  const { Sidebar } = await components()
  const window = withDialogDom(t)
  const storage = new Map()
  putGlobals(t, { localStorage: { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, String(value)), removeItem: key => storage.delete(key) } })
  const fixture = JSON.parse(await readFile(new URL('../fixtures/injected-prompts.json', import.meta.url), 'utf8'))
  const old = title => fixture.chats.find(chat => chat.title === title).oldLastPrompt
  const sessions = [
    { id: 'camera', title: '4K video conferencing camera from Lanka', lastPrompt: old('4K video conferencing camera from Lanka'), status: 'idle', unread: false, mtime: 5 },
    { id: 'books', title: 'Books like the booknoteapp X post', lastPrompt: old('Books like the booknoteapp X post'), status: 'idle', unread: false, mtime: 4 },
    { id: 'attached', title: '첨부 이미지 확인 요청', lastPrompt: old('첨부 이미지 확인 요청'), status: 'idle', unread: false, mtime: 3 },
    { id: 'arlo-review', title: 'Arlo year-end review status check', status: 'idle', unread: false, mtime: 2 },
  ]
  const container = window.document.createElement('div')
  window.document.body.append(container)
  const root = createRoot(container)
  const ids = () => [...container.querySelectorAll('button[data-session-id]')].map(button => button.dataset.sessionId)
  const hiddenRow = () => [...container.querySelectorAll('button[aria-pressed]')].find(button => /chats? (hidden|shown)/.test(button.textContent))
  const render = homeScope => act(async () => root.render(createElement(Sidebar, { chat: { sessions, sessionId: '', searchQuery: '', setSearchQuery() {}, isRunning: false, isReady: false }, isDrawer: true, homeScope })))
  try {
    await render('work')
    assert.deepEqual(ids(), ['books', 'attached', 'arlo-review'])
    assert.equal(hiddenRow().textContent, '1 personal chat hiddenShow')
    await act(async () => hiddenRow().click())
    assert.deepEqual(ids(), ['camera', 'books', 'attached', 'arlo-review'])
    assert.equal(hiddenRow().textContent, '1 personal chat shownHide')
    assert.equal(hiddenRow().getAttribute('aria-pressed'), 'true')
    // Switching the Home scope hides the other scope's chats again.
    await render('personal')
    assert.deepEqual(ids(), ['camera', 'books', 'attached'])
    assert.equal(hiddenRow().textContent, '1 work chat hiddenShow')
    await act(async () => hiddenRow().click())
    await act(async () => hiddenRow().click())
    assert.deepEqual(ids(), ['camera', 'books', 'attached'])
    // Nothing hidden: no row.
    await render(undefined)
    assert.equal(hiddenRow(), undefined)
  } finally { await act(() => root.unmount()) }
})

property('usage time clamps and weekly budgets stay within remaining allowance', [ints(0, 100), ints(-20, 200)], () => (usedPercent, hours) => {
  const now = new Date(2026, 9, 7, 12)
  const resetsAt = new Date(+now + hours * 3_600_000).toISOString()
  const metric = { kind: 'weekly', resetsAt, usedPercent }
  const elapsed = elapsedPercent(metric, now)
  assert.ok(elapsed >= 0 && elapsed <= 100)
  assert.equal(elapsedPercent({ ...metric, kind: 'five_hour' }, now), hours <= 0 ? 100 : hours >= 5 ? 0 : (1 - hours / 5) * 100)
  const budget = dailyBudget(metric, now)
  assert.ok(budget.keepUnder >= usedPercent && budget.keepUnder <= 100)
  assert.equal(budget.until, hours <= 12 ? 'reset' : 'midnight')
  assert.equal(paceLabel(usedPercent, usedPercent), 'on pace')
})

const workerSource = await readFile(new URL('../../web/sw.js', import.meta.url), 'utf8')

function serviceWorker() {
  const origin = 'https://relay.test'
  const handlers = new Map()
  const navigations = []
  const notifications = []
  let status = 200
  const self = {
    location: { origin },
    addEventListener: (type, handler) => handlers.set(type, handler),
    caches: { match: async () => new Response('offline shell') },
    clients: { matchAll: async () => [], openWindow: async url => navigations.push(url) },
    registration: { showNotification: async (title, options) => notifications.push({ title, options }) },
  }
  vm.runInNewContext(workerSource, { self, URL, setTimeout, clearTimeout, fetch: async () => new Response('network', { status }) })
  async function event(type, fields) {
    let response
    const capture = promise => { response = promise }
    handlers.get(type)({ ...fields, respondWith: capture, waitUntil: capture })
    return response
  }
  return { origin, event, navigations, notifications, setStatus: value => { status = value } }
}

property('service worker routes navigation fallback and bypasses unrelated fetches', [session_ids(), ints(500, 599), ints(400, 499)], () => async (id, unavailable, missing) => {
  const worker = serviceWorker()
  const fetch = (path, mode) => worker.event('fetch', { request: { url: new URL(path, worker.origin).href, mode, method: 'GET' } })
  for (const path of ['/api/' + id, '/ws?' + id, 'https://other.test/assets/' + id]) {
    assert.equal(await fetch(path, 'cors'), undefined)
  }
  worker.setStatus(unavailable)
  assert.equal(await (await fetch('/c/' + id, 'navigate')).text(), 'offline shell')
  worker.setStatus(missing)
  assert.equal((await fetch('/c/' + id, 'navigate')).status, missing)
})

property('service worker does not replace API or WS navigation failures with HTML', [session_ids()], () => async id => {
  const worker = serviceWorker()
  worker.setStatus(502)
  for (const path of ['/api', '/api/' + id, '/ws?' + id, '/ws/' + id]) {
    const request = { url: worker.origin + path, mode: 'navigate', method: 'GET' }
    const intercepted = await worker.event('fetch', { request })
    assert.equal(intercepted && `${intercepted.status} ${await intercepted.text()}`, undefined)
  }
  for (const path of ['/apiary/' + id, '/wspace/' + id]) {
    const request = { url: worker.origin + path, mode: 'navigate', method: 'GET' }
    assert.equal(await (await worker.event('fetch', { request })).text(), 'offline shell')
  }
})

property('service worker safely routes malformed and valid notifications', [session_ids(), urls(), bools(), bools()], () => async (id, url, malformedJson, unsafeUrl) => {
  const worker = serviceWorker()
  const navigate = unsafeUrl ? url + '/c/' + id : '/c/' + id
  await worker.event('push', { data: { json() {
    if (malformedJson) throw new SyntaxError('invalid push data')
    return { notification: { title: id, navigate } }
  } } })
  const routed = unsafeUrl ? worker.origin + '/' : worker.origin + '/c/' + id
  assert.equal(worker.notifications[0].options.data.url, malformedJson ? worker.origin + '/' : routed)
  await worker.event('notificationclick', { notification: { data: { url: navigate }, close() {} } })
  assert.deepEqual(worker.navigations, [routed])
})

const WORK_AWAY_SNAPSHOT = state => ({
  version: 5, date: '2026-12-18', dateLabel: 'Friday, Dec 18', generatedAtEpoch: 1797580800,
  scopes: {
    work: {
      followups: [{ id: 'f1', title: 'Reply to Morgan about the QE roadmap', displayTitle: 'Reply to Morgan about the QE roadmap', who: 'Morgan' }],
      commitments: [{ id: 'c1', title: 'Review NC-1234 test plan', displayTitle: 'Review NC-1234 test plan', timelineKind: 'today' }],
      slackActions: [{ id: 's1', title: 'Answer Dax', displayTitle: 'Answer Dax' }],
      later: [{ id: 'l1', title: 'Quarterly OKR draft', displayTitle: 'Quarterly OKR draft' }],
      oneOnOnes: [], todo: [], briefingLine: 'Three follow-ups and a 1:1 with Nolan today.',
      counts: { followups: 1, commitments: 1, slack: 1, later: 1 }, slackMeta: { lastSweep: '', openTodos: 4, cached: true },
    },
    personal: { overdue: [], needsMe: [], todo: [], counts: {} },
  },
  workAway: state,
})
const AWAY_STATE = {
  state: 'away', date: '2026-12-18', until: '2027-01-09', headline: 'Work can wait until 9 Jan.',
  line: 'The team has it. Enjoy Galle with Jordan, Leo and your parents.',
  actions: [{ label: 'What happened at work today?', prompt: 'Give me a short summary of what happened at work today.' }],
}

function renderHome(V5Home, snapshot, set = 'Work', extra = {}) {
  return renderToStaticMarkup(createElement(V5Home, {
    set, sessions: [], canFetch: false, request: async () => { throw new Error('no fetch in render tests') },
    openSession() {}, onChoose() {}, initialSnapshot: parseHomeSnapshot(snapshot), ...extra,
  }))
}

test('Work away renders only the away screen: no Work items, counts, brief or tiles', async t => {
  const { V5Home } = await components()
  const window = withDialogDom(t)
  const html = renderHome(V5Home, WORK_AWAY_SNAPSHOT(AWAY_STATE))
  const page = new window.DOMParser().parseFromString(html, 'text/html')
  const text = page.body.textContent
  assert.equal(page.querySelector('h1').textContent, 'Work can wait until 9 Jan.')
  assert.match(text, /The team has it\. Enjoy Galle with Jordan, Leo and your parents\./)
  assert.deepEqual([...page.querySelectorAll('button')].map(b => b.textContent), ['What happened at work today?'])
  for (const word of ['Morgan', 'NC-1234', 'Dax', 'OKR', 'Nolan', 'Needs you', 'Later', 'Check Slack', 'Daily brief', 'Updated']) {
    assert.ok(!text.includes(word), word)
  }
  assert.equal(/\d/.test(text.replace('9 Jan', '')), false, 'no numbers or counts on the away screen')
  assert.equal(page.querySelector('.v5-count, .v6-dot, .v6-fold-pill, .v5-workflow'), null)

  const lastDays = renderHome(V5Home, WORK_AWAY_SNAPSHOT({ ...AWAY_STATE, date: '2027-01-07', actions: [...AWAY_STATE.actions, { label: 'Catch me up before 9 Jan', prompt: 'Catch me up on work since 18 Dec.' }] }))
  const buttons = [...new window.DOMParser().parseFromString(lastDays, 'text/html').querySelectorAll('button')].map(b => b.textContent)
  assert.deepEqual(buttons, ['What happened at work today?', 'Catch me up before 9 Jan'])

  const personal = renderHome(V5Home, WORK_AWAY_SNAPSHOT(AWAY_STATE), 'Personal')
  assert.ok(!personal.includes('Work can wait'))
})

test('Work away buttons prefill a new chat and never send', async t => {
  const { V5Home } = await components()
  withDialogDom(t)
  const chosen = []
  const requests = []
  const host = document.createElement('div')
  document.body.append(host)
  const root = createRoot(host)
  await act(async () => root.render(createElement(V5Home, {
    set: 'Work', sessions: [], canFetch: false, request: async path => { requests.push(path); return new Response('{}') },
    openSession() {}, onChoose: card => chosen.push(card), initialSnapshot: parseHomeSnapshot(WORK_AWAY_SNAPSHOT(AWAY_STATE)),
  })))
  try {
    await act(async () => host.querySelector('.v6-away-action').click())
    assert.deepEqual(chosen, [{ title: 'What happened at work today?', detail: 'Work', text: 'Give me a short summary of what happened at work today.' }])
    assert.equal(chosen[0].skill, undefined)
    assert.deepEqual(requests, [])
  } finally { await act(() => root.unmount()) }
})

test('Welcome back banner shows on Work with the items, and dismisses for the day', async t => {
  const { V5Home } = await components()
  withDialogDom(t)
  localStorage.clear()
  const back = { state: 'welcomeBack', date: '2027-01-09', until: '2027-01-09', headline: 'Welcome back.', line: '',
    actions: [{ label: 'Catch me up', prompt: 'Catch me up on work since 18 Dec.' }] }
  const host = document.createElement('div')
  document.body.append(host)
  const root = createRoot(host)
  await act(async () => root.render(createElement(V5Home, {
    set: 'Work', sessions: [], canFetch: false, request: async () => new Response('{}'),
    openSession() {}, onChoose() {}, initialSnapshot: parseHomeSnapshot({ ...WORK_AWAY_SNAPSHOT(back), date: '2027-01-09' }),
  })))
  try {
    assert.equal(host.querySelector('.v6-welcome-copy').textContent, 'Welcome back.')
    assert.equal(host.querySelector('.v6-welcome-action').textContent, 'Catch me up')
    assert.ok(host.textContent.includes('Review NC-1234 test plan'))
    await act(async () => host.querySelector('[aria-label="Dismiss welcome back"]').click())
    assert.equal(host.querySelector('.v6-welcome'), null)
    assert.equal(localStorage.getItem('asideRelayWelcomeBackDismissed'), '2027-01-09')
  } finally { await act(() => root.unmount()) }
})

test('V5Home renders all 4 Hero Rail states, toggles checkmarks with live progress, and hides zero-count actions', async t => {
  const { V5Home } = await components()
  withDialogDom(t)
  localStorage.clear()
  const nowSec = Math.floor(Date.now() / 1000)
  const calls = []
  const request = async (url, init) => {
    calls.push([init?.method ?? 'GET', url, init?.body ? JSON.parse(init.body) : null])
    return new Response(JSON.stringify({ ok: true }), { headers: { 'content-type': 'application/json' } })
  }

  // 1. Personal · Travel Day
  const travelSnap = parseHomeSnapshot({
    version: 5,
    date: '2026-12-17',
    dateLabel: 'Thursday, Dec 17',
    scopes: {
      personal: {
        overdue: [],
        needsMe: [
          { id: 'dec:singtel', source: 'Decision', title: 'Singtel SIM validity', displayTitle: 'Check Singtel SIM validity', displayMeta: 'Singtel Thanks', age: '4h', kind: 'decision', prefill: 'Singtel', ts: nowSec - 3600 },
        ],
        comingUp: [
          { id: 'cal:train', source: 'Calendar', title: 'Train to Frankfurt(M) Flughafen Fernbf', displayTitle: 'Train to Frankfurt Airport', displayMeta: 'Tomorrow 05:59', age: 'Tomorrow · 05:59', kind: 'event', prefill: 'Train', ts: nowSec + 19 * 3600 },
          { id: 'cal:qr70', source: 'Calendar', title: 'Flight to Doha (QR 70)', displayTitle: 'Flight to Doha (QR 70)', displayMeta: 'Tomorrow 10:25', age: 'Tomorrow · 10:25', kind: 'event', prefill: 'QR 70', ts: nowSec + 23 * 3600 },
          { id: 'cal:qr944', source: 'Calendar', title: 'Flight to Singapore (QR 944)', displayTitle: 'Flight to Singapore (QR 944)', displayMeta: 'Tomorrow 19:05', age: 'Tomorrow · 19:05', kind: 'event', prefill: 'QR 944', ts: nowSec + 32 * 3600 },
          { id: 'cal:hof', source: 'Calendar', title: '[Leo] Hofdienst', displayTitle: 'Leo Hofdienst · class 6a', displayMeta: 'Sun 20 Dec', age: 'Sun 20 Dec', kind: 'event', allDay: true, prefill: 'Hofdienst', ts: nowSec + 72 * 3600 },
        ],
        mailWatch: [
          { id: 'mail:insure24', source: 'Admin', title: 'Insure24 Versicherung portal', displayTitle: 'Read Insure24 portal message', displayMeta: 'Today', age: 'Today', kind: 'mail', prefill: 'Insure24', ts: nowSec - 1800 },
        ],
        later: [{ id: 'mail:hm', source: 'Claim', title: 'H&M claim', displayTitle: 'H&M claim', displayMeta: '14 Dec', kind: 'mail', prefill: 'H&M' }],
        activeProject: { title: 'Summer trip', badge: 'Summer trip · 1d', openCount: 4 },
        briefingLine: 'Check Singtel SIM validity and Insure24 portal before departure.',
        compass: { label: 'Tonight', title: 'Evening for Jordan and Leo', body: 'Should not render.' },
        todo: [],
        counts: { overdue: 0, dueToday: 0, mailActive: 3 },
      },
    },
  })

  const host = document.createElement('div')
  document.body.append(host)
  const root = createRoot(host)
  try {
    await act(async () => root.render(createElement(V5Home, {
      key: 'travel', set: 'Personal', sessions: [], canFetch: true, request,
      openSession() {}, onChoose() {}, initialSnapshot: travelSnap,
    })))
    assert.equal(host.querySelector('.hr-home')?.getAttribute('data-hero-mode'), 'travel')
    assert.equal(host.querySelector('.hr-date time')?.textContent, 'Thursday 17 December')
    assert.equal(host.querySelectorAll('.hr-leg').length, 3)
    assert.ok(host.textContent.includes('FRA Train'))
    assert.ok(host.textContent.includes('DOH · QR 70'))
    assert.ok(host.textContent.includes('SIN · QR 944'))
    assert.ok(host.textContent.includes('Leo Hofdienst · class 6a'))
    assert.ok(host.textContent.includes('Check mail'))
    assert.equal(host.textContent.includes('Run due items'), false, 'zero-count Run due items should be hidden')
    assert.equal(host.textContent.includes('Evening for Jordan and Leo'), false, 'old Tonight compass card should be removed')
    assert.ok(host.querySelector('.trail-quote-panel blockquote p')?.textContent, 'daily present-moment quote should show')

    // 2. Personal · Ordinary Day — check off + uncheck updates progress bar & persists via API
    const ordSnap = parseHomeSnapshot({
      version: 5,
      date: '2026-12-15',
      dateLabel: 'Tuesday, Dec 15',
      scopes: {
        personal: {
          overdue: [{ id: 'd1', source: 'Due', title: 'Send rug return', displayTitle: 'Send rug return', displayMeta: '10:00', age: '10:00', kind: 'due', prefill: 'Rug', ts: nowSec - 600 }],
          needsMe: [{ id: 'd2', source: 'Due', title: 'Book taxi van', displayTitle: 'Book taxi van', displayMeta: '15:00', age: '15:00', kind: 'due', prefill: 'Taxi', ts: nowSec + 3600 }],
          comingUp: [],
          later: [],
          todo: [],
          counts: { overdue: 1, dueToday: 2, mailActive: 0 },
        },
      },
    })
    await act(async () => root.render(createElement(V5Home, {
      key: 'ordinary', set: 'Personal', sessions: [], canFetch: true, request,
      openSession() {}, onChoose() {}, initialSnapshot: ordSnap,
    })))
    assert.equal(host.querySelector('.hr-home')?.getAttribute('data-hero-mode'), 'ordinary')
    assert.ok(host.querySelector('.hr-refresh-btn')?.getAttribute('aria-label').includes('0 of 2 done'))
    assert.equal(host.querySelector('.hr-hero-green')?.textContent, '0%')
    assert.equal(host.textContent.includes('Check mail'), false, 'zero-count Check mail should be hidden')
    assert.ok(host.textContent.includes('Run due items'))

    await act(async () => host.querySelector('.hr-check-btn').click())
    assert.ok(host.querySelector('.hr-refresh-btn')?.getAttribute('aria-label').includes('1 of 2 done'))
    assert.equal(host.querySelector('.hr-hero-green')?.textContent, '50%')
    assert.equal(host.querySelector('.hr-progress-fill')?.style.width, '50%')
    assert.equal(host.querySelector('.hr-row')?.getAttribute('data-checked'), 'true')
    assert.ok(calls.some(([m, u, b]) => m === 'POST' && u === '/api/home-snapshot/dismiss?scope=personal' && b?.id === 'd1'))

    await act(async () => host.querySelector('.hr-check-btn').click())
    assert.ok(host.querySelector('.hr-refresh-btn')?.getAttribute('aria-label').includes('0 of 2 done'))
    assert.equal(host.querySelector('.hr-progress-fill')?.style.width, '0%')
    assert.ok(calls.some(([m, u, b]) => m === 'DELETE' && u === '/api/home-snapshot/dismiss?scope=personal' && b?.id === 'd1'))

    // 3. Personal · Quiet Day — one quote outside Action items
    const quietSnap = parseHomeSnapshot({
      version: 5,
      date: '2026-12-19',
      dateLabel: 'Saturday, Dec 19',
      scopes: {
        personal: {
          overdue: [],
          needsMe: [],
          comingUp: [{ id: 'c1', source: 'Calendar', title: 'Family lunch', displayTitle: 'Family lunch', displayMeta: 'Sun 12:30', age: 'Sun 12:30', kind: 'event', prefill: 'Lunch', ts: nowSec + 86400 }],
          later: [],
          todo: [],
          counts: { overdue: 0, dueToday: 0, mailActive: 1 },
        },
      },
    })
    await act(async () => root.render(createElement(V5Home, {
      key: 'quiet', set: 'Personal', sessions: [], canFetch: true, request,
      openSession() {}, onChoose() {}, initialSnapshot: quietSnap,
    })))
    assert.equal(host.querySelector('.hr-home')?.getAttribute('data-hero-mode'), 'quiet')
    assert.ok(host.querySelector('.hr-refresh-btn')?.getAttribute('aria-label').includes('Open day'))
    assert.equal(host.querySelectorAll('.trail-quote-panel').length, 1, 'quiet day should show one quote')
    assert.equal(host.querySelector('#plan-tools .trail-quote-panel'), null, 'quote should stay outside Action items')

    // 4. Work · Normal Day — Next up meeting + actions + Slack + Waiting on team, no personal quote
    const workSnap = parseHomeSnapshot({
      version: 5,
      date: '2026-12-17',
      dateLabel: 'Thursday, Dec 17',
      scopes: {
        work: {
          followups: [{ id: 'fu1', person: 'Arlo', summary: 'Review', displayTitle: 'Follow up with Arlo', displayMeta: 'Waiting', source: 'Slack', timing: 'Waiting', urgency: 'high', prefill: 'Arlo' }],
          commitments: [{ id: 'wc1', title: 'Send Felix handover', displayTitle: 'Send Felix handover', displayMeta: '16:00', source: 'Huddle', timeline: 'Today', timelineKind: 'today', prefill: 'Felix', ts: nowSec + 7200 }],
          comingUp: [{ id: 'wm1', source: 'Calendar', title: '1:1 with Morgan', displayTitle: '1:1 with Morgan', displayMeta: '11:00', age: '11:00', kind: 'event', prefill: '/one-on-one-prep Morgan', ts: nowSec + 40 * 60 }],
          slackActions: [{ id: 'ws1', source: 'Slack', title: 'Reply to Morgan', displayTitle: 'Reply to Morgan', displayMeta: '14m', age: '14m', kind: 'reply', prefill: 'Reply' }],
          later: [{ id: 'wl1', kind: 'commitment', title: 'Q1 planning', displayTitle: 'Q1 planning', displayMeta: 'Jan 2027', source: '1:1', prefill: 'Q1' }],
          oneOnOnes: [],
          todo: [],
          counts: {},
        },
      },
    })
    await act(async () => root.render(createElement(V5Home, {
      key: 'work', set: 'Work', sessions: [], canFetch: true, request,
      openSession() {}, onChoose() {}, initialSnapshot: workSnap,
    })))
    assert.equal(host.querySelector('.hr-home')?.getAttribute('data-hero-mode'), 'work')
    assert.ok(host.querySelector('.hr-refresh-btn')?.getAttribute('aria-label').includes('1 meeting'))
    assert.ok(host.textContent.includes('1:1 with Morgan'))
    assert.ok(host.textContent.includes('Slack to-dos'))
    assert.ok(host.textContent.includes('Waiting on team'))
    assert.ok(host.textContent.includes('Check work mail'))
    assert.equal(host.querySelector('.trail-quote-panel'), null, 'Work home must not show personal quote')
  } finally {
    await act(() => root.unmount())
  }
})
