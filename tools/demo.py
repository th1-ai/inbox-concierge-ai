#!/usr/bin/env python3
"""tools/demo.py - the whole loop on the bundled fixtures, zero credentials.

    make demo
    python3 tools/demo.py

Forces `llm.provider=mock`, `mode=shadow` and `mock` adapters whatever config/hotel.yaml
says, and pins "today" to `concierge.demo_now`, so this always works on a fresh clone with
a blank .env. It uses its own database (data/demo/demo.db) and its own handoff folder
(data/demo/handoff), so it never touches data/agent.db or a real shared folder.

Part 1 reads the 12 sample emails as a standalone agent. Part 2 approves one provider
request (a decision only: shadow blocks every send) and runs the chase 25 hours later.
Part 3 feeds three emails through a handoff folder the way the router would.

Prints one line every check reads for the pass/fail signal:

    DEMO OK - 18 items processed, 22 drafted, 0 sent (shadow)
"""

from __future__ import annotations

import json
import shutil
import sys
from datetime import timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, load_settings, repo_root, sub_data_dir  # noqa: E402
from core.log import summary_line  # noqa: E402
from core.review import approve  # noqa: E402
from core.store import Store  # noqa: E402

from tools import arrange as A  # noqa: E402
from tools import chase, intake, lifecycle  # noqa: E402
from tools import handoff as hand  # noqa: E402
from tools.run import tally  # noqa: E402


def main() -> int:
    try:
        settings = load_settings(demo=True)
        A.validate_agent_config(settings)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1

    demo_dir = sub_data_dir("demo")
    demo_db = demo_dir / "demo.db"
    for stale in (demo_db, demo_dir / "handoff.db"):
        stale.unlink(missing_ok=True)
    shutil.rmtree(demo_dir / "handoff", ignore_errors=True)
    store = Store(settings, path=demo_db)
    ctx = A.make_ctx(settings, store, provider="mock")
    stats = {"processed": 0, "drafted": 0, "needs_human": 0, "sent": 0, "skipped": 0}

    work, ignored = intake.fetch_imap(ctx, limit=50)
    if not work and not ignored:
        print("no fixtures found in fixtures/inbound/ - nothing to demo", file=sys.stderr)
        return 1
    print(f"Inbox Concierge AI demo - {len(work) + len(ignored)} sample email(s), "
          f"today is {ctx.now:%A %-d %B %Y} (fixed clock)\n")
    print("Part 1: standalone intake (reads the mailbox, decides, drafts)\n")
    print(f"  {'email':<26} {'status':<11} {'request':<7} decision")
    for inb, reason in ignored:
        intake.record_ignored(ctx, inb, reason)
        stats["skipped"] += 1
        print(f"  {inb.id:<26} skipped     {reason}")
    for inb in work:
        item, did = A.process_inbound(ctx, inb, intake="imap")
        if not did:
            continue
        tally(stats, store, item)
        print(A.describe_row(inb, item))

    print("\nPart 2: tracking a request until the provider answers")
    redirected = [i for i in store.list_items(kind="provider_request", limit=100)
                  if (i.payload or {}).get("request_id") == "R-0002"
                  and str((i.payload or {}).get("stage", "")).startswith("redirect")]
    if redirected:
        item = redirected[0]
        approve(store, item.id, note="demo approval")
        lifecycle.on_decision(settings, store, item.id, "approved")
        print("  A person approves the request to the next restaurant. "
              "Shadow mode records the decision; nothing is sent.")
        later = A.Ctx(**{**ctx.__dict__, "now": ctx.now + timedelta(hours=25)})
        result = chase.chase_pass(later)
        print(f"  25 hours later with no answer, the chase job drafts {result['drafted']} reminder "
              f"(max {int(ctx.num('max_follow_ups', 2))} per request, then a person takes over).")
        stats["drafted"] += result["drafted"]

    print("\nPart 3: fed by the router through the handoff folder")
    demo_handoff = demo_dir / "handoff"
    shutil.copytree(repo_root() / "fixtures" / "handoff", demo_handoff)
    settings.agent["handoff"] = {**(settings.agent.get("handoff") or {}), "dir": str(demo_handoff)}
    (demo_handoff / "router.heartbeat.json").write_text(
        json.dumps({"at": hand._stamp(), "pass_id": "demo", "mailboxes": ["concierge"]}))
    mode = hand.resolve_intake(settings)
    store2 = Store(settings, path=demo_dir / "handoff.db")
    ctx2 = A.make_ctx(settings, store2, provider="mock")
    hand.write_heartbeat(A.CODE, settings)
    for inb in intake.fetch_handoff(ctx2, limit=10):
        item, did = A.process_inbound(ctx2, inb, intake=mode)
        tally(stats, store2, item)
        print(A.describe_row(inb, item))
    done = sorted((demo_handoff / "done" / A.CODE).glob("*/*.json"))
    print(f"  {len(done)} done file(s) written under data/demo/handoff/done/{A.CODE}/ "
          "and a heartbeat for the router.")
    store2.close()

    print(f"\n{stats['needs_human']} need a person to look first (medical or mobility words, "
          "no approved provider, too little notice).")
    print("Nothing was sent: mode is shadow, and the demo never calls send().")
    print("Next: `make review` to see the drafts, or read workflows/10-arrange.md.\n")
    print(f"DEMO OK — {summary_line(stats, settings.mode)}")
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
