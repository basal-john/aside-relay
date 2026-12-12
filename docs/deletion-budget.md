# Production deletion budget

Tier A removes **692 net production lines** from the 22,776-line base. The Tier B ledger identifies **4,837 existing lines** across the six proposed cuts. Even counting every one of those lines before any replacement code, the combined total is **5,529 lines**, **5,860 short** of deleting more than half.

Base commit `334c2d66a4fbf4f25aa8f8c3f1d3ef1fd9dd306c`. The production scope uses the requested count: `wc -l *.py web/src/*.ts web/src/*.tsx web/src/*.css web/sw.js`. It counts newlines, including blank lines and comments. Nested binary assets, their license text, tests, scripts, docs and generated bundles are outside the denominator. The base file counts come from the Git objects at the named commit.

## Tier A — deleted and compacted in this branch

| Production file | Before | After | Removed (diff) | Added (diff) | Net deleted |
| --- | ---: | ---: | ---: | ---: | ---: |
| `followups.py` | 724 | 705 | 52 | 33 | 19 |
| `home_brief.py` | 283 | 0 | 283 | 0 | 283 |
| `native_sessions.py` | 439 | 404 | 69 | 34 | 35 |
| `server.py` | 1,904 | 1,899 | 95 | 90 | 5 |
| `web/src/App.tsx` | 675 | 687 | 7 | 19 | -12 |
| `web/src/BrowserPanel.tsx` | 687 | 692 | 26 | 31 | -5 |
| `web/src/Workspace.tsx` | 1,653 | 1,634 | 82 | 63 | 19 |
| `web/src/chat.ts` | 1,836 | 1,788 | 105 | 57 | 48 |
| `web/src/theme-presets.ts` | 354 | 54 | 354 | 54 | 300 |
| **Total** | | | **1,073** | **381** | **692** |

The removed home briefing unit test accounts for 46 additional deleted test lines outside production. The obsolete home briefing route mock in `tests/e2e/composer-draft.spec.ts` and the unused `BRIEF_SEEN_FILE` and `BASAL_BRIEF_FILE` constants in `config.py` sit outside this branch's ownership.

## Tier B — optional cuts for a separate decision

Each line below refers to this branch after Tier A. Spans are inclusive and do not overlap. This ledger counts existing code selected for deletion or replacement. Caller migrations and replacement code require implementation before net savings can be measured. Each cut can ship separately, with the older paths kept available for rollback until its clients are verified. All six are projections and their listed tests still run on this branch.

| Cut | Existing lines |
| --- | ---: |
| PWA Web Push | 517 |
| Cloudflare Access bootstrap | 197 |
| Workspace editing | 2,172 |
| Remote Browser viewer | 1,558 |
| Theme presets and font proxy | 179 |
| Legacy JSONL transcripts | 214 |
| **Tier B total** | **4,837** |

Combined gross projection: `692 + 4,837 = 5,529` deleted lines (24.28% of the base), leaving at least `22,084 − 4,837 = 17,247` under this ledger. Exact half is 11,388 lines. Deleting more than half starts at 11,389. Reaching it requires at least 5,860 more deletions plus the cost of any replacement code. No measured path to that threshold is established for these six cuts.

### PWA Web Push (517 lines)

- `web_push.py` | 204
- `web/src/notifications.ts` | 195
- `web/sw.js:77–121` | 45
- `config.py:113–118` | 6
- `server.py:50, 138, 443–477, 1379–1382` | 41
- `web/src/App.tsx:10, 148, 389–406` | 20
- `web/src/Settings.tsx:16, 67–71` | 6

The branch defaults PWA Web Push off. Hosts that opted back in would lose browser response alerts and the service worker's notification-click navigation. Keep offline shell caching, native device pairing, native APNs delivery and native notification opening. Retire `test_web_push.py`, the five push/click cases in `service-worker.test.mjs`, and the two Web Push cases in `test_run_alerts.py`. Adapt any shared auth tests using a push route and the PWA notification cases in `auth-notifications-regression.spec.ts`.

### Cloudflare Access bootstrap (197 lines)

- `cfaccess.py` | 145
- `config.py:130–165` | 36
- `server.py:38, 592–606` | 16

The current Caddy design blocks the public bootstrap route. Other deployments using Cloudflare Access would lose automatic web sign-in and service-token bootstrap. Keep existing bearer/cookie authentication, pairing, token revocation and WebSocket auth. Retire the Access-success branches in `test_devices.py`, keep its invalid-cookie deletion and pairing assertions, and adapt the spoofed-bootstrap case in `test_api.py` to check the remaining credential path.

### Workspace editing (2,172 lines)

- `web/src/Workspace.tsx` | 1,634
- `native_workspace.py:318–327, 333–363, 372–567, 631–899, 906–937` | 538

Replace the current Workspace view with a read-only view for skills, projects and preferences. Keep skills disk fallback, project instructions reads and the preferences used by chat. The retained `workspace()` summary calls `_connection_list()` at `native_workspace.py:300`. Remove that connection field during the caller migration. The current editor is available on desktop and phone. This cut removes project and skill writes, routine controls, memory and context tools, connection and provider tools, account management in Workspace, and preferences editing there. Preserve separate Relay device pairing and APNs settings. Retire the Workspace mutation scenarios in `test_native_workspace.py` (project, routine, memory/context/tool permissions, skill, connection/provider/account, and preference rollback). Adapt its summary/read/input cases to the surviving contract. Adapt `workspace-navigation.spec.ts`, `workspace-contract-regression.spec.ts`, and the Workspace cases in `workspace-browser-files.spec.ts` and retain the read/navigation checks. The entire current view is counted as a gross replacement, before adding the smaller view.

### Remote Browser viewer (1,558 lines)

- `web/src/BrowserPanel.tsx` | 692
- `web/src/BrowserLive.tsx` | 181
- `web/src/useBrowserInput.ts` | 103
- `browser.py` | 423
- `native_browser.py` | 99
- `server.py:37, 53, 205, 1080–1126, 1867–1876` | 60

Removes the relay's live browser panel, previews, library, tab actions, and remote control in web and native clients. Coordinate a native client update and remove shared UI entry points. Remove browser controls from `ImagePreview.tsx` so the dedicated input hook can go, while keeping the standard image preview. Keep agent-side browser tools and chat attachments. Retire `test_native_browser.py`, `test_browser_control_contracts.py`, `test_browser_preview_regressions.py`, and the browser-only cases in `browser-controls.spec.ts`, `browser-control-regression.spec.ts`, `browser-preview-regression.spec.ts`, and `workspace-browser-files.spec.ts`. Preserve file/media and chat assertions from shared suites.

### Theme presets and font proxy (179 lines)

- `web/src/theme-presets.ts:6–10, 13–45, 48–49` | 40
- `fonts.py` | 115
- `server.py:42, 648–670` | 24

Keep Relay's default palette and use Codex and Vercel as the two neutral-background families (both keep their existing blue accents). Remove the other 27 families and migrate saved selections to Relay. Replace proxied fonts with built-in choices while retaining text sizing, dark/light preference and native scheme synchronization. Retire `test_fonts.py`; replace the 29-family and proxied-font assertions in `theme-visual.test.mjs` and `appearance.spec.ts` with coverage of the remaining choices and saved settings migration.

### Legacy JSONL transcripts (214 lines)

- `sessions.py:269–314, 337–339, 362–368, 371–403, 620–621, 626–646, 649–685, 711–752, 756–760, 765–771` | 203
- `runner.py:525–535` | 11

Cut the older disk transcript read, tail, index and preview paths only after confirming old conversations are readable through Aside 2.0. Preserve message normalization, daemon paging and streaming, attachment paths and the separate run-event spool. Retire `test_jsonl_transcript_still_wins_when_present` in `test_daemon_transcripts.py` and move JSONL transcript fixtures in `test_completion_regressions.py`, `test_realtime.py`, and `test_session_list.py` to daemon fixtures. Retain the file-security tests and verify migrated history, previews and ordering before rollout.

## Production inventory

| File | Base | Branch |
| --- | ---: | ---: |
| `apns.py` | 423 | 423 |
| `browser.py` | 423 | 423 |
| `cfaccess.py` | 145 | 145 |
| `config.py` | 165 | 165 |
| `daemon.py` | 166 | 166 |
| `daemondb.py` | 135 | 135 |
| `devices.py` | 185 | 185 |
| `followups.py` | 724 | 705 |
| `fonts.py` | 115 | 115 |
| `home_brief.py` | 283 | 0 |
| `mcp_client.py` | 250 | 250 |
| `native_browser.py` | 99 | 99 |
| `native_files.py` | 312 | 312 |
| `native_queue.py` | 219 | 219 |
| `native_sessions.py` | 439 | 404 |
| `native_workspace.py` | 937 | 937 |
| `ota.py` | 182 | 182 |
| `run_alerts.py` | 173 | 173 |
| `runner.py` | 982 | 982 |
| `server.py` | 1,904 | 1,899 |
| `sessions.py` | 891 | 891 |
| `turn_alerts.py` | 183 | 183 |
| `uploads.py` | 243 | 243 |
| `usage.py` | 150 | 150 |
| `usage_routes.py` | 103 | 103 |
| `web/src/Activity.tsx` | 156 | 156 |
| `web/src/App.tsx` | 675 | 687 |
| `web/src/Artifacts.tsx` | 197 | 197 |
| `web/src/Avatar.tsx` | 18 | 18 |
| `web/src/BrowserLive.tsx` | 181 | 181 |
| `web/src/BrowserPanel.tsx` | 687 | 692 |
| `web/src/Button.tsx` | 16 | 16 |
| `web/src/Composer.tsx` | 466 | 466 |
| `web/src/ContextPicker.tsx` | 231 | 231 |
| `web/src/Dialog.tsx` | 128 | 128 |
| `web/src/DraftCard.tsx` | 62 | 62 |
| `web/src/Home.tsx` | 60 | 60 |
| `web/src/ImagePreview.tsx` | 174 | 174 |
| `web/src/Messages.tsx` | 446 | 446 |
| `web/src/ModelPicker.tsx` | 218 | 218 |
| `web/src/PopoverMenu.tsx` | 74 | 74 |
| `web/src/QueuedMessages.tsx` | 122 | 122 |
| `web/src/QuietFeed.tsx` | 164 | 164 |
| `web/src/SessionMenu.tsx` | 151 | 151 |
| `web/src/SessionWorkspace.tsx` | 425 | 425 |
| `web/src/Settings.tsx` | 168 | 168 |
| `web/src/Sidebar.tsx` | 491 | 491 |
| `web/src/SlashMenu.tsx` | 99 | 99 |
| `web/src/SubagentIcon.tsx` | 46 | 46 |
| `web/src/TabBar.tsx` | 57 | 57 |
| `web/src/UsageBadge.tsx` | 234 | 234 |
| `web/src/Workspace.tsx` | 1,653 | 1,634 |
| `web/src/boot.ts` | 34 | 34 |
| `web/src/brand.ts` | 1 | 1 |
| `web/src/browser.ts` | 107 | 107 |
| `web/src/chat.ts` | 1,836 | 1,788 |
| `web/src/citations.ts` | 46 | 46 |
| `web/src/composerDraft.ts` | 20 | 20 |
| `web/src/drafts.ts` | 50 | 50 |
| `web/src/env.d.ts` | 10 | 10 |
| `web/src/errors.ts` | 39 | 39 |
| `web/src/format.ts` | 5 | 5 |
| `web/src/global.css` | 273 | 273 |
| `web/src/haptics.ts` | 254 | 254 |
| `web/src/homeState.ts` | 57 | 57 |
| `web/src/install.ts` | 44 | 44 |
| `web/src/main.tsx` | 14 | 14 |
| `web/src/notifications.ts` | 195 | 195 |
| `web/src/persona.ts` | 17 | 17 |
| `web/src/quietChat.ts` | 265 | 265 |
| `web/src/responses.ts` | 256 | 256 |
| `web/src/sessionFileUrl.ts` | 5 | 5 |
| `web/src/slashCommands.ts` | 102 | 102 |
| `web/src/socketWatchdog.ts` | 24 | 24 |
| `web/src/swipeState.ts` | 4 | 4 |
| `web/src/theme-presets.ts` | 354 | 54 |
| `web/src/theme.ts` | 126 | 126 |
| `web/src/tokens.stylex.ts` | 31 | 31 |
| `web/src/types.ts` | 191 | 191 |
| `web/src/ui.tsx` | 235 | 235 |
| `web/src/usageMetrics.ts` | 109 | 109 |
| `web/src/useAutoRefresh.ts` | 56 | 56 |
| `web/src/useBrowserInput.ts` | 103 | 103 |
| `web/src/useMessageMenu.tsx` | 243 | 243 |
| `web/src/userPhoto.ts` | 34 | 34 |
| `web/src/visual.ts` | 81 | 81 |
| `web/sw.js` | 121 | 121 |
| `web_push.py` | 204 | 204 |
| **Python subtotal** | **10,035** | **9,693** |
| **Web subtotal** | **12,741** | **12,391** |
| **Production total** | **22,776** | **22,084** |
