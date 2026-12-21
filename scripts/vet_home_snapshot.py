#!/usr/bin/env python3
"""Standalone CLI to run grounded Vertex AI vetting for Aside Relay's home snapshot.

Collects an unvetted home snapshot across both Work and Personal scopes, gathers
bounded local evidence, invokes Vertex AI (only when candidates/evidence changed
or --force is passed), writes ~/.local/state/aside-relay/home-vetting.json
atomically (0o600), refreshes the home snapshot, and generates daily home cards
in a separate batch gated by the local date and input fingerprints.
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
import home_proactive
import home_snapshot
import home_vetting


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run hash-gated Vertex AI vetting on Aside Relay home snapshot (Work + Personal).",
    )
    parser.add_argument(
        "--output",
        type=lambda value: Path(value).expanduser(),
        default=config.HOME_VETTING_FILE,
        help="Destination home-vetting.json path.",
    )
    parser.add_argument(
        "--snapshot-output",
        type=lambda value: Path(value).expanduser(),
        default=config.HOME_SNAPSHOT_FILE,
        help="Destination home-snapshot.json path to refresh immediately.",
    )
    parser.add_argument(
        "--proactive-output",
        type=lambda value: Path(value).expanduser(),
        default=config.HOME_PROACTIVE_FILE,
        help="Destination home-proactive.json path.",
    )
    parser.add_argument(
        "--no-snapshot",
        action="store_true",
        help="Skip refreshing home-snapshot.json after vetting.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force fresh Vertex AI vetting and proactive generation.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run the Vertex AI passes without writing or refreshing caches.",
    )
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="Print the vetting JSON result to stdout.",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Override primary Vertex AI model ID.",
    )
    args = parser.parse_args(argv)

    result = asyncio.run(
        home_vetting.vet_home_snapshot(
            vetting_path=args.output,
            force=args.force,
            dry_run=args.dry_run,
            model=args.model,
        )
    )

    if args.stdout:
        print(json.dumps(result, ensure_ascii=False, indent=2))

    if not result.get("ok"):
        print(f"ERROR: {result.get('error') or 'vetting failed'}", file=sys.stderr)
        return 1

    if not args.dry_run and not args.no_snapshot:
        prev_vetting = config.HOME_VETTING_FILE
        try:
            if args.output != prev_vetting:
                config.HOME_VETTING_FILE = args.output
            asyncio.run(home_snapshot.collect_and_save(args.snapshot_output))
        except Exception as exc:
            print(f"ERROR: home snapshot refresh failed: {type(exc).__name__}", file=sys.stderr)
            return 1
        finally:
            config.HOME_VETTING_FILE = prev_vetting

    if not args.stdout:
        if result.get("skipped"):
            print(f"SKIP: home vetting {result.get('reason') or 'skipped'}")
        else:
            items = result.get("items") or {}
            suppressed = sum(
                1 for v in items.values()
                if isinstance(v, dict) and v.get("decision") in ("handled", "stale")
            )
            prefix = "DRY-RUN" if args.dry_run else "OK"
            print(
                f"{prefix}: vetted {len(items)} items via {result.get('model')} "
                f"(flagged={suppressed})"
            )
    return 0 if home_proactive.run_offline_pass(
        output=args.proactive_output, snapshot_path=args.snapshot_output,
        force=args.force, dry_run=args.dry_run, model=args.model,
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
