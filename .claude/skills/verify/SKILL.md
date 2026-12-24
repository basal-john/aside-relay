---
name: verify
description: Prove a change to aside-relay works before calling it done. Use after any edit to the Python bridge, the web app, tests or scripts in this repo, and before saying "done", "fixed" or "ready to install".
---

# Verify aside-relay

Work in a separate clone or worktree. A checkout that a login service runs from is live: `npm run build` there replaces the web app that phones are using.

## 1. Set up

```sh
npm ci
python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
PLAYWRIGHT_SKIP_BROWSER_GC=1 npx playwright install chromium webkit   # Linux: add --with-deps
```

The variable stops Playwright deleting browser builds that other projects on the machine use.

## 2. Run the checks

```sh
npm test > /tmp/relay-test.log 2>&1; echo "exit $?"
grep -E '^(ℹ (pass|fail)|Ran |OK$|FAILED)|all passed|✘|^ +[0-9]+ (passed|failed|skipped)' /tmp/relay-test.log
```

This runs unit, backend, mutation, build, smoke and browser tests in that order and stops at the first layer that fails. It can take 15 minutes, so run it in the background. The browser tests need port 4175 free.

**Pass:** `exit 0`, `fail 0`, `OK`, `all passed` and `N passed` with no `failed` line. About 50 skipped browser tests is normal: some run on one of the two browsers only.

While you work, run one layer: `npm run test:unit`, `npm run test:backend`, or `npm run build && npx playwright test <file>`. `npm test` in full is still the final check.

## 3. Start the real bridge, isolated

The browser tests use a fake backend, so also start the real server. `env -i` with a temporary `HOME` is essential: without it the server loads the owner's settings and token, and can send alerts and run queued messages.

```sh
S=$(mktemp -d /tmp/relay-verify.XXXX)
env -i PATH="$PATH" HOME="$S" ASIDE_RELAY_PORT=8798 ASIDE_RELAY_TOKEN=verify-only \
  ASIDE_BIN="$S/none" ASIDE_DAEMON_URL=http://127.0.0.1:1 ASIDE_RELAY_TURN_ALERTS=0 \
  ASIDE_RELAY_VET_ENABLED=0 ASIDE_RELAY_INSPIRATION_DAILY_CALLS=0 \
  .venv/bin/python server.py > "$S/server.log" 2>&1 &
sleep 4
B=http://127.0.0.1:8798; code() { curl -s -o /dev/null -w "%{http_code}  $*\n" "$@"; }
code $B/                                                            # 200
code $B/api/sessions                                                # 401
code -X POST -H 'Authorization: Bearer wrong' $B/api/auth           # 401
code -X POST -H 'Authorization: Bearer verify-only' $B/api/auth     # 200
curl -s $B/api/health                                               # "ok":true, daemon error expected
kill "$(lsof -ti tcp:8798 -sTCP:LISTEN)"; rm -rf "$S"
```

**Pass:** the five results match the comments. Routes that read chats return 500 here because there is no Aside database. That is expected and proves nothing about them.

## 4. Report

Give each command with its real result line. For a new or changed test, also show it failing without the change. For a visual change, open a screenshot of the changed screen.

A test that fails for you may already fail on `main`. Claim that only after running the same test on a clean `main` and showing the output. Then report the suite as "red, with a known failure", never as green.

## Not verified here

Write "not verified: <check>" for each of these that your change touches:

- **Anything that talks to Aside**: real chats, streaming, browser control and preview. It needs a Mac with Aside signed in. Tests only check the calls against stubs.
- **A real iPhone**: keyboard, Home Screen app, notifications. `tests/README.md` lists the manual checks.
- **The running service, its tunnel and public address.**

## Never run while verifying

- `python server.py` without the isolation above
- `scripts/setup.py`, `launchctl` on any `com.aside-relay*` service, or `scripts/pair.py`: these change the live install
- `python apns.py`: sends a real notification
- a run, message or delete against a live bridge
