#!/usr/bin/env python3
"""tools/chase.py - the hourly job: nudge providers that have not answered.

    python3 tools/chase.py
    python3 tools/chase.py --dry-run

For each open request whose provider has been silent for `concierge.chase_after_hours`
(24 by default) it drafts a short reminder for your team to approve. After
`concierge.max_follow_ups` (2) reminders it stops and opens an `escalation` item for a
person. A chase is a draft like any other email: nothing is sent without approval.
"""

from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.adapters.base import AdapterError  # noqa: E402
from core.config import ConfigError, load_settings  # noqa: E402
from core.llm import LLMError, LLMPendingInteractive, LLMSchemaError  # noqa: E402
from core.log import Run, get_logger, summary_line  # noqa: E402
from core.store import Store  # noqa: E402

from tools import arrange as A  # noqa: E402
from tools import arrange_replies as R  # noqa: E402
from tools import dryrun  # noqa: E402
from tools import lifecycle as L  # noqa: E402

log = get_logger("chase", quiet=True)
WAITING = ("pending_review", "needs_human", "approved", "edited", "sending")


def chase_pass(ctx: A.Ctx) -> dict:
    """One chase pass. Returns counters: processed (tasks seen), drafted, escalated."""
    stats = {"processed": 0, "drafted": 0, "sent": 0, "escalated": 0, "skipped": 0}
    store = ctx.store
    maxf = int(ctx.num("max_follow_ups", 2))
    gap_days = ctx.num("chase_after_hours", 24) / 24
    for task in store.due_tasks(L.CHASE_KIND, now=ctx.now_utc_iso):
        stats["processed"] += 1
        req = A.get_request(store, task.ref_id)
        if req is None or req["status"] != "awaiting_provider":
            store.close_task(task.id, "done")
            stats["skipped"] += 1
            continue
        if task.follow_up_count >= maxf:
            store.close_task(task.id, "escalated")
            A.set_request(ctx, req["id"], status="escalated")
            item, created = store.upsert_unique(
                "escalation", f"{req['id']}:escalation:chase",
                {"request_id": req["id"], "subject": f"{req['id']}: no answer after {maxf} chases",
                 "from_email": req["guest_email"]}, source="concierge")
            if created:
                store.set_fields(item.id, error=f"{req['id']}: the provider did not answer after "
                                 f"{maxf} chases. Call them or pick another provider.")
                store.transition(item.id, "needs_human", actor="agent",
                                 detail={"request": req["id"]})
            stats["escalated"] += 1
            log.info("escalated", request=req["id"], chases=task.follow_up_count)
            continue
        n = task.follow_up_count + 1
        stage = f"chase{n}"
        waiting = [i for i in store.list_items(kind="provider_request", limit=500)
                   if (i.payload or {}).get("request_id") == req["id"]
                   and str((i.payload or {}).get("stage", "")).startswith("chase")
                   and i.review_status in WAITING]
        if waiting:
            stats["skipped"] += 1
            continue
        provider = ctx.provider_by_key(req["provider_key"])
        if provider is None:
            store.close_task(task.id, "done")
            stats["skipped"] += 1
            continue
        email_item = store.get_item(req["item_id"])
        facts = R.facts_from_request(ctx, req, provider)
        facts["chase_number"] = n
        email_item, reply = A.llm_stage(ctx, email_item, f"_reply_{stage}", "reply",
                                        f"{req['id']}-{stage}", {"stage": "chase", **facts},
                                        stage="chase")
        prov = reply.get("provider") or {}
        draft = A.make_draft("provider", stage, provider.email, prov.get("subject") or "Reminder",
                             prov.get("body_md", ""), provider.language, req["id"],
                             req.get("mailbox", ""))
        A.draft_item(ctx, req["id"], email_item, "provider_request", stage, draft)
        store.advance_task(task.id, gap_days=gap_days, note=f"chase {n} drafted")
        due = (ctx.now + timedelta(days=gap_days)).astimezone(A.timezone.utc)
        store.db.execute("UPDATE tasks SET next_action_due=? WHERE id=?",
                         (due.isoformat(timespec="seconds"), task.id))
        stats["drafted"] += 1
        log.info("chase drafted", request=req["id"], n=n, provider=provider.key)
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="compute, keep nothing")
    parser.add_argument("--provider", default=None, help="override llm.provider for this run")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(provider=args.provider, dry_run=args.dry_run)
        with dryrun.store_for(settings) as store:
            ctx = A.make_ctx(settings, store, provider=args.provider)
            with Run("chase", settings, store) as run:
                stats = chase_pass(ctx)
                run.stats = dict(stats)
            print(summary_line(stats, settings.mode))
            if stats["escalated"]:
                print(f"{stats['escalated']} request(s) got no answer after the chases: "
                      "see `python3 tools/review.py list`.")
            return 0
    except LLMPendingInteractive as exc:
        print(str(exc))
        return 3
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    except AdapterError as exc:
        print(f"integration error: {exc}", file=sys.stderr)
        print("Run `make doctor` to see what is missing and how to fix it.", file=sys.stderr)
        return 1
    except (LLMError, LLMSchemaError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
