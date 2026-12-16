# Tonight card (Ordinary Tuesday compass)

A small card on the **Personal** Home only (never Work), directly under the Today
rail and above the quick-action tiles. It talks like a friend, in second person,
and says each thing once. To-dos stay in Reminders and the Today rail.

Every name, date, place and project below comes from the private profile
(`~/.aside-relay/profile.json`, sections `compass` and `family`; see
`profile.example.json`). The examples use the fake test profile: partner Jordan,
child Leo, home Springfield, a "Lanka trip" (mode `lanka`) to Galle from 10 Dec to
3 Jan, side projects "Pebble, pb and relay". Without a `compass` section the card
is hidden and work-away mode is off.

- **Collapsed:** a title ("Tonight", or "Today in <place>" during a trip), one
  sentence (the move), a "How was today?" pill with a mic, and a chevron.
- **Open:** at most three short lines, then one or two sentences about the week
  that name only what is off and fold everything on track into one clause, then
  "Hide". Unknown signals are never listed.
- Backend: `compass.py` (`build_compass`, pure and deterministic), served as
  `personal.compass` by `GET /api/home-snapshot` (and `?scope=personal`), rebuilt
  per request from the cached snapshot plus the journal. Zero tokens. `?scope=work`
  never carries it. If the builder fails, `compass` is `null` and the card hides.
  The payload also keeps the data behind the copy (`mode`, `balance`, `counts`,
  `reportedDays`, `trip`, `trialDay`, `reviewOn`).
- Goals, the German start date, trial dates and known trips live only in the
  profile (`compass` section), loaded into `compass.PLAN`. Goal keys are generic
  (`child`, `partner`); their labels and the copy use the names from `family`.
- Frontend: `web/src/compass.ts` (parse, per-day open state) and
  `web/src/CompassCard.tsx`. Open/closed is kept in `localStorage`
  (`aside-relay.compass.open`, `{day, open}`) for the local calendar day; each new
  day starts collapsed. The chevron's accessible name is "Tonight, show more" /
  "Tonight, show less" (the title changes with it).
- "How was today?" opens a new Personal chat with the `evening-checkin` skill
  attached as a chip (`[@skill "evening-checkin"](user/evening-checkin)`, the same
  path as the Home starter tiles) and the questions prefilled. Nothing is sent
  until the user adds an answer and taps send. The questions:
  at home "Who got my attention today? What pulled me away? What can I leave
  unfinished tomorrow?"; during the trip "Who did I spend time with today? What
  pulled me away? What can wait until I'm back?"

## Modes and copy

| Mode | When | Title | Move |
| --- | --- | --- | --- |
| trip mode, pre-trip | 8 Dec (`prepFrom`) | Tonight | "Two evenings left in Springfield. Close the laptop when work ends and spend it with Jordan and Leo." |
| trip mode, eve | 9 Dec | Tonight | "After the 19:00 shutdown the laptop goes in the bag. The evening is for Jordan and Leo." (time from the shutdown item on the rail) |
| trip mode, travel day | 10 Dec | Today in Galle | "A travel day. Getting there together is the whole plan." |
| trip mode, away | 11 Dec to 3 Jan | Today in Galle | Rotates by date: parents' story, Leo picks, Jordan just for fun, phone in the room for one meal. A wedding, Christmas, church, visit or similar (plus the profile's `familyEventTerms`) on today's rail gives "A day of visits. Being there is enough." |
| ordinary | from 4 Jan | Tonight | "Close the laptop when work ends. The first 20 minutes are for Jordan and Leo.", or the move for the biggest reported gap (presence first: child, new task after an agent, German, partner, projects, gym, free 20) |
| busy | 3 or more timed items on today's rail | Tonight | "A full day. Being there is enough tonight." |

Open lines: during the trip "If something at home breaks, fix it. Everything else
waits until 4 Jan.", "Pebble, pb and relay wait until you're back. Nothing is
broken." (`sideProjects`), "An empty hour is fine. Let it stay empty." At home "If Leo comes
looking for you, turn around." and, from the German start date, "A quiet 45 minutes? One timed B1
task before any coding." (dropped when the move already says it).

The week sentence during the trip uses only people signals: parents, child, partner
and phone or laptop away. Nothing reported: "You haven't told me about this week yet."

A feed trip that is not in `PLAN["away"]` uses mode `travel` with the same rules and
the title "Today".

## Journal format

File: `config.COMPASS_JOURNAL_FILE` (env `ASIDE_RELAY_COMPASS_JOURNAL_FILE`),
then the profile's `compass.journalFile`, default `~/.aside-relay/compass-journal.md`.
The relay only reads it.

One block per reported day. A day starts at a heading (or bullet/bold line) that
begins with a date. Any of these work:

```markdown
## Week of 2027-12-06

### 2027-12-07 (Tue)
- German: 45 min, Hören Teil 3, stuck on question 4
- Parents: video call, the story about the farm
- Leo: watched his Roblox build
- Jordan: no
- Gym: push
- Projects: Pebble, pb
- After agent: started a pb change
- Free 20: yes
Free text is fine and is ignored.

### Wed 8 Dec
German: no; Gym: 5 km run; After agent: waited

- 2027-12-09: Leo: yes; Free 20: no
```

Only `key: value` lines count (several per line with `;` or ` · `).

| Key (aliases) | Value | Counts as |
| --- | --- | --- |
| `German` (`Deutsch`, `B1`) | `45 min`, `1 h`, `45`, `yes`, `no` | one session; minutes when given (shown from the German start date) |
| `Parents` (`Mum and dad`, plus the profile's `parentAliases`) | anything, or `no` | unhurried time with your parents |
| child's name (e.g. `Leo`) | anything, or `no` | time the child chose that day |
| partner's name (e.g. `Jordan`) | anything, or `no` | one just-for-fun plan |
| `Gym` (`Run`, `Running`, `Workout`, `Training`) | anything, or `no` | one training day |
| `Projects` (`Project`, `Coding`) | names split by `,` `and` `+` `/` | distinct active projects this week |
| `After agent` (`New task`, `Agent finished`) | `started ...` / `waited`, `left it`, `no` | a new task right after an agent finished |
| `Free 20` (`First 20`) | `yes` / `no` | first 20 minutes free after the laptop closed |
| `Phone` (`Phone away`, `Laptop away`, `Screens`) | `away`, `yes` / `no` | phone and laptop stayed away |

`no`, `none`, `0`, `skipped`, `missed` mean "reported, did not happen". `?` or
`unknown` means not reported.

## Rules

- Week = Monday to today. Entries from other weeks or future dates are ignored.
- A signal is judged only on the days it was reported. With no reports it is
  **Unknown** (value `null`), never zero. No streaks, no catch-up debt.
- German: doing less when sessions are more than half a session behind
  5 sessions x (reported days / 7). Gym: same pace against 4 days; over above 5.
  Parents, child and partner: Done at 1; doing less after 3 reported evenings without it.
  Projects: over above 1. After agent: over when it happened on more than half of
  the reported evenings. Free 20 and Phone: doing less when kept on under half.
- Calendar blocks (for example German placeholders) never count. Nothing infers
  hours, sleep or how anyone feels.

## Writing the journal

`journal_write.py` is the only writer. The Aside skill
`~/.aside/u/0/skills/user/evening-checkin/SKILL.md` maps the user's answer to keys and
calls it once:

```bash
~/projects/aside-relay/.venv/bin/python -I ~/projects/aside-relay/journal_write.py add --kv "Leo=watched his Roblox build" --kv "Phone=away at dinner"
~/projects/aside-relay/.venv/bin/python -I ~/projects/aside-relay/journal_write.py show [--date YYYY-MM-DD]
~/projects/aside-relay/.venv/bin/python -I ~/projects/aside-relay/journal_write.py remove --date YYYY-MM-DD [--key Phone]
~/projects/aside-relay/.venv/bin/python -I ~/projects/aside-relay/journal_write.py date
```

- Keys: Parents, <child>, <partner>, Phone, Pulled away, Can wait, German, Gym, Projects,
  After agent, Free 20. Anything else is rejected. `Pulled away` and `Can wait` are
  kept as text and never counted.
- Date: without `--date`, the user's local day: the trip's `tz` while the home date
  (`homeTz`) is inside a `PLAN["away"]` trip with a `tz`, `homeTz` otherwise; before 04:00
  counts as the day before. The card uses the same rule (`compass.local_day`), so a
  22:30 or 01:30 check-in in the trip time zone lands on the day the card shows.
- One block per day (`### YYYY-MM-DD (Ddd)`), merged in place; a later value for a
  key replaces the earlier one. A missing `## Week of <Monday>` heading is created
  in order. The file header is never touched.
- Safety: an exclusive lock, a copy under `.backups/Journal-<date>.md` before the
  first write of each day, an atomic replace, mode 0600. Before and after writing,
  the text is parsed with `compass.parse_journal`; if the card could not read a
  written key, nothing is written and the exit code is 1.
- `--journal <path>` is for tests only. Output is one JSON object.
