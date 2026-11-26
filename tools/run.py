#!/usr/bin/env python3
"""tools/run.py - Inbox Concierge AI's main loop: intake -> decide -> draft -> queue.

    python3 tools/run.py --once
    python3 tools/run.py --watch
    python3 tools/run.py --once --dry-run
    python3 tools/run.py --once --limit 5
    python3 tools/run.py --once --provider mock

One pass: take new pre-arrival emails (from the router's handoff folder when the router
is running, else from your mailboxes), link each to a booking, pick an approved provider,
and queue two drafts per request for your team. This tool never sends: approving and
sending are in tools/review.py, and `mode: shadow` blocks every send anyway.

Exit codes: 0 ok, 3 waiting on an `interactive` answer (see the message), 1 a real error.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.adapters.base import AdapterError  # noqa: E402
from core.config import ConfigError, load_settings  # noqa: E402
from core.llm import LLMError, LLMPendingInteractive  # noqa: E402
from core.log import Run, get_logger, summary_line  # noqa: E402
from core.review import WriteBlocked  # noqa: E402
from core.store import Store, StoreError  # noqa: E402

from tools import arrange as A  # noqa: E402
from tools import dryrun, intake  # noqa: E402
from tools import handoff as hand  # noqa: E402

log = get_logger("run", quiet=True)


def count_drafts(store: Store, item) -> int:
    payload = item.payload or {}
    if payload.get("_children"):
        return len(payload["_children"])
    return 1 if item.draft else 0


def tally(stats: dict, store: Store, item) -> None:
    """Count one handled email: skipped ones are not "processed", drafts are counted per item."""
    if item.review_status == "skipped":
        stats["skipped"] += 1
        return
    stats["processed"] += 1
    stats["drafted"] += count_drafts(store, item)
    if item.review_status == "needs_human":
        stats["needs_human"] += 1


def one_pass(settings, store: Store, *, limit: int, provider: str | None) -> tuple[int, dict]:
    stats = {"processed": 0, "drafted": 0, "needs_human": 0, "sent": 0, "skipped": 0}
    ctx = A.make_ctx(settings, store, provider=provider)
    mode = hand.resolve_intake(settings)
    hand.write_heartbeat(A.CODE, settings)
    hand.prune(settings)
    with Run("arrange", settings, store) as run:
        if ctx.sample_providers and not settings.demo:
            print("warning: SAMPLE DATA: knowledge/providers.yaml is missing, so the example "
                  "providers are used. Copy knowledge/providers.example.yaml and edit it.",
                  file=sys.stderr)
        if mode == "handoff":
            work, ignored = intake.fetch_handoff(ctx, limit), []
        else:
            work, ignored = intake.fetch_imap(ctx, limit)
        for inb, reason in ignored:
            intake.record_ignored(ctx, inb, reason)
            stats["skipped"] += 1
            print(f"  {inb.id[:26]:<26} skipped     {reason}")
        for position, inb in enumerate(work):
            try:
                item, did_work = A.process_inbound(ctx, inb, intake=mode)
            except (LLMPendingInteractive, AdapterError, LLMError, StoreError, WriteBlocked):
                for leftover in work[position:]:      # put unfinished handoff files back
                    if leftover.handoff is not None:
                        hand.release(leftover.handoff, settings)
                run.stats = dict(stats)
                raise
            if not did_work:
                stats["skipped"] += 1
                continue
            tally(stats, store, item)
            print(A.describe_row(inb, item))
        if mode == "imap":
            intake.advance_cursor(ctx)
        reaped = store.reap_stuck_sending()
        if reaped:
            log.warn("reaped stuck sends", count=len(reaped))
        run.stats = dict(stats)
    return 0, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="run a single pass (default)")
    group.add_argument("--watch", action="store_true", help="keep running on the configured interval")
    parser.add_argument("--dry-run", action="store_true",
                        help="compute everything, keep nothing (works on a throwaway database copy)")
    parser.add_argument("--limit", type=int, default=50, help="max emails per pass")
    parser.add_argument("--provider", default=None, help="override llm.provider for this run")
    parser.add_argument("--poll-seconds", type=int, default=None,
                        help="override the --watch interval (default 300)")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(provider=args.provider, dry_run=args.dry_run)
        A.validate_agent_config(settings)
        with dryrun.store_for(settings) as store:
            if args.watch:
                poll = args.poll_seconds or int(settings.agent_get("poll_seconds", 300))
                while True:
                    code, stats = one_pass(settings, store, limit=args.limit, provider=args.provider)
                    print(summary_line(stats, settings.mode))
                    time.sleep(poll)
            code, stats = one_pass(settings, store, limit=args.limit, provider=args.provider)
            print(summary_line(stats, settings.mode))
            if stats["needs_human"]:
                print(f"{stats['needs_human']} need a person first: python3 tools/review.py list")
            return code
    except LLMPendingInteractive as exc:
        print(str(exc))
        return 3
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    except hand.HandoffError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except AdapterError as exc:
        print(f"integration error: {exc}", file=sys.stderr)
        print("Run `make doctor` to see what is missing and how to fix it.", file=sys.stderr)
        return 1
    except (LLMError, StoreError, WriteBlocked) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
