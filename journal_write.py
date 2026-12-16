#!/usr/bin/env python3
"""Evening check-in journal writer (deterministic, zero tokens).

Writes the user's check-in answers into the journal the Personal "Tonight" card reads
(compass.journal_file(), same path as config.COMPASS_JOURNAL_FILE) and proves the
card can read them back with the same parser (compass.parse_journal).

    python -I journal_write.py date
    python -I journal_write.py add [--date YYYY-MM-DD] --kv "Parents=long lunch" --kv "Phone=away at dinner"
    python -I journal_write.py show [--date YYYY-MM-DD]
    python -I journal_write.py remove --date YYYY-MM-DD [--key Phone]

Without --date the check-in date is the user's local date (a known trip's time zone during
that trip, the plan's home time zone otherwise; before 04:00 counts as the day before).
The child and partner keys are labelled with their names from the private profile.
Output is one JSON object. Exit 0 on success, 1 on a bad request or a write that
the card could not read back, 2 on usage errors.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script dir from sys.path

import compass  # noqa: E402
import user_profile  # noqa: E402

DEFAULT_HEADER = (
    f"# {compass.PLAN.get('journalTitle') or 'Compass | Journal'}\n\n"
    f"Private daily entries for {user_profile.user_name('you')}. Keep one entry per reported day, grouped by the Monday "
    "of its week. Use the local date. Leave unreported days blank.\n"
)
# Allowed keys, in the order a day block lists them, with the canonical parser key.
KEYS: dict[str, str] = {
    "Parents": "parents",
    user_profile.text("family", "child", default="Child"): "child",
    user_profile.text("family", "partner", default="Partner"): "partner",
    "Phone": "phoneAway",
    "Pulled away": "pulledAway",
    "Can wait": "canWait",
    "German": "german",
    "Gym": "gym",
    "Projects": "projects",
    "After agent": "afterAgent",
    "Free 20": "free20",
}
_LABEL_BY_NORM = {label.lower(): label for label in KEYS}
MAX_VALUE_CHARS = 160
_WEEK_RE = re.compile(r"^\s*#{1,6}\s*week of\s+(\d{4})-(\d{2})-(\d{2})\b", re.IGNORECASE)
_TOP_SECTION_RE = re.compile(r"^#{1,2}\s")


class JournalError(Exception):
    pass


# ---------------------------------------------------------------------------
# Input checks
# ---------------------------------------------------------------------------
def _label(raw: str) -> str:
    norm = re.sub(r"\s+", " ", raw.replace("_", " ").strip()).lower()
    label = _LABEL_BY_NORM.get(norm)
    if not label:
        raise JournalError(f"unknown key {raw.strip()!r}; allowed: {', '.join(KEYS)}")
    return label


def _clean_value(raw: str) -> str:
    # One line; the parser splits fields on ";", " | " and " · ", so those become commas.
    value = re.sub(r"\s+", " ", raw).strip()
    value = re.sub(r"\s*(?:;|\s\|\s|\s·\s)\s*", ", ", value).strip(" ,")
    if not value:
        raise JournalError("empty value")
    if len(value) > MAX_VALUE_CHARS:
        raise JournalError(f"value longer than {MAX_VALUE_CHARS} characters")
    return value


def parse_pairs(pairs: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in pairs:
        if "=" not in pair:
            raise JournalError(f"expected Key=value, got {pair!r}")
        key, value = pair.split("=", 1)
        out[_label(key)] = _clean_value(value)  # a later value for the same key wins
    if not out:
        raise JournalError("nothing to add; pass at least one --kv Key=value")
    return out


def _iso(raw: str) -> dt.date:
    try:
        return dt.date.fromisoformat(raw)
    except ValueError as exc:
        raise JournalError(f"bad date {raw!r}, expected YYYY-MM-DD") from exc


# ---------------------------------------------------------------------------
# Structure: week headings and day blocks, found with the card's own parser
# ---------------------------------------------------------------------------
def _scan(lines: list[str], default_year: int) -> tuple[list[tuple[int, dt.date]], list[tuple[int, int, dt.date]]]:
    """Return week headings [(index, monday)] and day blocks [(start, end, date)] (end exclusive)."""
    weeks: list[tuple[int, dt.date]] = []
    starts: list[tuple[int, dt.date]] = []
    year = default_year
    for i, line in enumerate(lines):
        week = _WEEK_RE.match(line)
        if week:
            monday = dt.date(int(week.group(1)), int(week.group(2)), int(week.group(3)))
            weeks.append((i, monday))
            year = monday.year
            continue
        heading = compass._day_heading(line, year)  # noqa: SLF001 - same rule the card uses
        if heading:
            starts.append((i, heading[0]))
    blocks: list[tuple[int, int, dt.date]] = []
    for start, day in starts:
        end = start + 1
        while end < len(lines):
            line = lines[end]
            if line.lstrip().startswith("#") or compass._day_heading(line, year):  # noqa: SLF001
                break
            end += 1
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1
        blocks.append((start, end, day))
    return weeks, blocks


def _day_heading_text(day: dt.date) -> str:
    return f"### {day.isoformat()} ({day.strftime('%a')})"


def _field_line(label: str, value: str) -> str:
    return f"- {label}: {value}"


def _strip_keys(line: str, keys: set[str]) -> str | None:
    """Drop fields for `keys` from a field line. None: the line held only those fields."""
    prefix_match = re.match(r"^(\s*(?:[-*+]\s+)?)", line)
    prefix = prefix_match.group(1) if prefix_match else ""
    chunks = compass._FIELD_SPLIT_RE.split(line.strip())  # noqa: SLF001
    kept, dropped = [], False
    for chunk in chunks:
        m = compass._FIELD_RE.match(chunk)  # noqa: SLF001
        if m and compass._canonical_key(m.group(1)) in keys:  # noqa: SLF001
            dropped = True
            continue
        kept.append(chunk)
    if not dropped:
        return line
    if not [c for c in kept if c.strip()]:
        return None
    first = re.sub(r"^\s*[-*+]\s+", "", kept[0])
    return prefix + "; ".join([first, *kept[1:]])


def _merge_block(block: list[str], fields: dict[str, str], day: dt.date) -> list[str]:
    """Replace the given keys in a day block and add them at its end; other lines stay as written."""
    keys = {KEYS[label] for label in fields}
    heading, body = block[0], list(block[1:])
    parsed = compass._day_heading(heading, day.year)  # noqa: SLF001
    rest = parsed[1] if parsed else ""
    if rest and _strip_keys(rest, keys) != rest:
        # Inline fields on the heading ("- 2027-12-09: Leo: yes"): move them under a plain heading.
        heading = _day_heading_text(day)
        body.insert(0, f"- {rest}")
    out = [line for line in (_strip_keys(x, keys) for x in body) if line is not None]
    while out and not out[-1].strip():
        out.pop()
    out.extend(_field_line(label, value) for label, value in fields.items())
    return [heading, *out]


def _insert(lines: list[str], index: int, block: list[str]) -> list[str]:
    before = lines[:index]
    after = lines[index:]
    while before and not before[-1].strip():
        before.pop()
    while after and not after[0].strip():
        after.pop(0)
    if not block:
        return before + ([""] if before and after else []) + after
    middle = ([""] if before else []) + block + ([""] if after else [])
    return before + middle + after


def apply_add(text: str | None, day: dt.date, fields: dict[str, str]) -> str:
    text = text if text and text.strip() else DEFAULT_HEADER
    lines = text.splitlines()
    weeks, blocks = _scan(lines, day.year)
    ordered = {label: fields[label] for label in KEYS if label in fields}
    mine = [b for b in blocks if b[2] == day]
    if mine:
        start, end, _ = mine[0]
        block = lines[start:end]
        # A second block for the same day (hand edits) folds into the first: one block per day.
        for extra_start, extra_end, _ in mine[1:]:
            block.extend(ln for ln in lines[extra_start + 1:extra_end] if ln.strip())
        for extra_start, extra_end, _ in reversed(mine[1:]):
            del lines[extra_start:extra_end]
            lines = _insert(lines, extra_start, [])
        lines[start:end] = _merge_block(block, ordered, day)
        return "\n".join(lines).rstrip("\n") + "\n"

    block = [_day_heading_text(day), *(_field_line(k, v) for k, v in ordered.items())]
    monday = day - dt.timedelta(days=day.weekday())
    week = next((i for i, m in weeks if m == monday), None)
    if week is None:
        later = next((i for i, m in weeks if m > monday), None)
        index = later if later is not None else len(lines)
        lines = _insert(lines, index, [f"## Week of {monday.isoformat()}"])
        return apply_add("\n".join(lines) + "\n", day, fields)
    section_end = next(
        (i for i in range(week + 1, len(lines)) if _TOP_SECTION_RE.match(lines[i]) or _WEEK_RE.match(lines[i])),
        len(lines),
    )
    later_day = next((s for s, _, d in blocks if week < s < section_end and d > day), None)
    index = later_day if later_day is not None else section_end
    return "\n".join(_insert(lines, index, block)).rstrip("\n") + "\n"


def apply_remove(text: str | None, day: dt.date, label: str | None = None) -> tuple[str, bool]:
    if not text:
        return text or "", False
    lines = text.splitlines()
    _, blocks = _scan(lines, day.year)
    mine = [b for b in blocks if b[2] == day]
    if not mine:
        return text, False
    if label:
        key = KEYS[label]
        start, end, _ = mine[0]
        body = [ln for ln in (_strip_keys(x, {key}) for x in lines[start + 1:end]) if ln is not None]
        if body == lines[start + 1:end]:
            return text, False
        lines[start:end] = [lines[start], *body]
        return "\n".join(lines).rstrip("\n") + "\n", True
    for start, end, _ in reversed(mine):
        del lines[start:end]
        lines = _insert(lines, start, [])
    return "\n".join(lines).rstrip("\n") + "\n", True


def day_block(text: str | None, day: dt.date) -> str:
    if not text:
        return ""
    lines = text.splitlines()
    _, blocks = _scan(lines, day.year)
    return "\n\n".join("\n".join(lines[s:e]) for s, e, d in blocks if d == day)


def parsed_day(text: str | None, day: dt.date) -> dict[str, Any] | None:
    return compass.parse_journal(text, default_year=day.year).get(day)


def verify(text: str, day: dt.date, fields: dict[str, str]) -> dict[str, Any]:
    """The card must read back every written key; otherwise the write is refused."""
    parsed = parsed_day(text, day)
    if parsed is None:
        raise JournalError(f"the card would not find a {day.isoformat()} entry")
    missing = [label for label in fields if KEYS[label] not in parsed]
    if missing:
        raise JournalError(
            f"the card could not read {', '.join(missing)}; "
            "After agent needs 'started ...' or 'waited', and '?' or 'unknown' count as not reported"
        )
    return parsed


# ---------------------------------------------------------------------------
# File I/O: lock, dated backup, atomic 0600 write
# ---------------------------------------------------------------------------
@contextlib.contextmanager
def _locked(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.parent / f".{path.name}.lock"
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _backup(path: Path, today: dt.date) -> Path | None:
    """Keep the journal as it was before the first write of the day."""
    if not path.exists():
        return None
    folder = path.parent / ".backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    target = folder / f"{path.stem}-{today.isoformat()}{path.suffix}"
    if target.exists():
        return target
    data = path.read_bytes()
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    return target


def _write_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    os.chmod(path, 0o600)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def _now(args: argparse.Namespace) -> dt.datetime:
    if getattr(args, "now", None):
        value = dt.datetime.fromisoformat(args.now)
        return value if value.tzinfo else value.replace(tzinfo=compass.ZoneInfo(compass.PLAN["homeTz"]))
    return dt.datetime.now(dt.timezone.utc)


def _day(args: argparse.Namespace) -> dt.date:
    return _iso(args.date) if args.date else compass.local_day(_now(args))


def cmd_date(args: argparse.Namespace) -> dict[str, Any]:
    now = _now(args)
    return {"ok": True, "date": compass.local_day(now).isoformat(), "zone": str(compass.local_zone(now))}


def cmd_add(args: argparse.Namespace, path: Path) -> dict[str, Any]:
    fields = parse_pairs(args.kv)
    day = _day(args)
    with _locked(path):
        before = _read(path)
        after = apply_add(before, day, fields)
        verify(after, day, fields)  # refuse before touching the file
        backup = _backup(path, compass.local_day(_now(args)))
        _write_atomic(path, after)
        written = _read(path) or ""
        parsed = verify(written, day, fields)
    return {"ok": True, "date": day.isoformat(), "written": fields, "parsed": parsed,
            "entry": day_block(written, day), "backup": str(backup) if backup else None}


def cmd_show(args: argparse.Namespace, path: Path) -> dict[str, Any]:
    day = _day(args)
    text = _read(path)
    return {"ok": True, "date": day.isoformat(), "entry": day_block(text, day), "parsed": parsed_day(text, day)}


def cmd_remove(args: argparse.Namespace, path: Path) -> dict[str, Any]:
    day = _iso(args.date)
    label = _label(args.key) if args.key else None
    with _locked(path):
        before = _read(path)
        after, changed = apply_remove(before, day, label)
        backup = None
        if changed:
            backup = _backup(path, compass.local_day(_now(args)))
            _write_atomic(path, after)
        text = _read(path)
    still = parsed_day(text, day)
    if changed and not label and still is not None:
        raise JournalError(f"{day.isoformat()} is still in the journal after remove")
    return {"ok": True, "date": day.isoformat(), "removed": changed, "key": label, "parsed": still,
            "backup": str(backup) if backup else None}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evening check-in journal writer")
    parser.add_argument("--journal", help="journal path (tests only)")
    parser.add_argument("--now", help=argparse.SUPPRESS)  # tests only: ISO datetime for the date rule
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("date", help="print today's check-in date and time zone")
    add = sub.add_parser("add", help="merge Key=value fields into a day")
    add.add_argument("--date")
    add.add_argument("--kv", action="append", default=[], metavar="KEY=VALUE")
    show = sub.add_parser("show", help="print a day's entry")
    show.add_argument("--date")
    remove = sub.add_parser("remove", help="remove a day (or one key with --key)")
    remove.add_argument("--date", required=True)
    remove.add_argument("--key")
    args = parser.parse_args(argv)
    path = Path(args.journal).expanduser() if args.journal else compass.journal_file()
    try:
        if args.command == "date":
            result = cmd_date(args)
        elif args.command == "add":
            result = cmd_add(args, path)
        elif args.command == "show":
            result = cmd_show(args, path)
        else:
            result = cmd_remove(args, path)
    except JournalError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
