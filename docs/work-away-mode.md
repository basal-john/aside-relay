# Work away mode

While the user is on holiday, Work Home shows one calm screen instead of Work.

- **Window:** the trips in the profile's compass plan (`compass.PLAN["away"]`) with
  `workAway: true`; no plan, no away mode. Examples below use the fake test profile
  (a trip to Galle, 10 Dec to 3 Jan). Calendar days in the plan's `homeTz`: away from 00:00 on
  the first day through the last day; Work is back the day after.
- **Away screen** (Work scope only): "Work can wait until 4 Jan." and "The team has
  it. Enjoy Galle with Jordan, Leo and your parents." (names from `family`) One button, "What happened at
  work today?", prefills (never sends) a summary request. On the last two days a
  second button, "Catch me up before 4 Jan", prefills a catch-up since 10 Dec.
- **Nothing from Work is shown:** `home_snapshot.format_response` blanks the Work
  scope (no items, counts, brief, Slack metadata). The stored snapshot keeps
  refreshing in the background, so a summary or catch-up can still use it.
- **Personal first:** every response carries `workAwayWindow` (the current or next
  window as home dates, `from` inclusive, `until` exclusive). The app saves it, and
  before its first paint compares it with today's Berlin date (the web app's calendar), so the first open on
  10 Dec starts on Personal with no flash of Work. Work stays one tap away. A device
  that never loaded Home before the trip falls back to switching after the first
  snapshot.
- **Welcome back** (the day after the trip, Work scope): a dismissible "Welcome back."
  banner with "Catch me up" above the normal Work Home, for that day only.
- Logic: `work_away.py` (pure), payload `workAway` on every `/api/home-snapshot`
  response (`null` when Work is as usual). Web: `web/src/workAway.ts`, `Home.tsx`.
- Kill switch: `ASIDE_RELAY_WORK_AWAY=0` in the bridge environment turns it off. The
  backend tests default to off and turn it on where they test it.

## Test date override (local only)

To see another day on the live build, write a private file on the Mac:

```bash
printf '{"asOf": "2027-12-10T09:00:00+01:00"}' > ~/.local/state/aside-relay/home-as-of.json
chmod 600 ~/.local/state/aside-relay/home-as-of.json
# ... check, then:
rm ~/.local/state/aside-relay/home-as-of.json
```

It moves the date for the compass and Work away mode only, for every client, for at
most one hour after the file was written. It is ignored when it is not owned by this
user or is writable by others. No request parameter or header can set it
(`ASIDE_RELAY_HOME_AS_OF_FILE` changes the path for tests).
