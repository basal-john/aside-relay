#!/usr/bin/env python3
"""Standalone zero-token collector for Aside Relay's homepage snapshot.

Reads local Slack sweep ledger, optional Slack sweep cache JSON, Hex meeting
action reports and recent transcripts, 1:1 automation state, Apple Reminders
(remindctl), the brief log, and paused follow-ups, then writes
~/.local/state/aside-relay/home-snapshot.json atomically.

Uses zero LLM tokens, excludes all PR review data, and never installs or
schedules any background job.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
import home_snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect zero-token Aside Relay home snapshot.")
    parser.add_argument(
        "--output",
        type=Path,
        default=config.HOME_SNAPSHOT_FILE,
        help="Destination JSON cache path (default: ~/.local/state/aside-relay/home-snapshot.json)",
    )
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="Print the collected snapshot JSON to stdout in addition to writing --output.",
    )
    args = parser.parse_args(argv)
    snapshot = asyncio.run(home_snapshot.collect_and_save(args.output))
    if args.stdout:
        print(json.dumps(snapshot, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
