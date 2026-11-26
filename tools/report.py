#!/usr/bin/env python3
"""tools/report.py - what Inbox Concierge AI did, and what it cost.

    python3 tools/report.py [--since 2026-06-01] [--json]

Numbers come from data/agent.db only. Nothing is estimated or compared with a
benchmark. "Edited" counts drafts your team changed before sending; it is the
number to watch before go-live (workflows/90-go-live.md).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, load_settings  # noqa: E402
from core.store import Store  # noqa: E402

from tools import arrange as A  # noqa: E402


def _q(store: Store, sql: str, *params) -> list:
    return store.db.execute(sql, params).fetchall()


def _hours(a: str, b: str) -> float | None:
    try:
        return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 3600
    except (TypeError, ValueError):
        return None


def build(store: Store, since: str) -> dict:
    store.migrate(A.SCHEMA)
    since = since or "0000"
    emails = {r["review_status"]: r["n"] for r in _q(
        store, "SELECT review_status, COUNT(*) n FROM items WHERE kind='email' AND created_at>=? "
        "GROUP BY review_status", since)}
    requests = {r["status"]: r["n"] for r in _q(
        store, "SELECT status, COUNT(*) n FROM requests WHERE created_at>=? GROUP BY status", since)}
    by_cat = {r["category"] or "-": r["n"] for r in _q(
        store, "SELECT category, COUNT(*) n FROM requests WHERE created_at>=? GROUP BY category", since)}
    drafts = {r["kind"]: r["n"] for r in _q(
        store, "SELECT kind, COUNT(*) n FROM items WHERE kind IN ('guest_reply','provider_request',"
        "'stay_note') AND created_at>=? GROUP BY kind", since)}
    decided = {r["review_status"]: r["n"] for r in _q(
        store, "SELECT review_status, COUNT(*) n FROM items WHERE kind IN ('guest_reply',"
        "'provider_request','stay_note') AND review_status IN ('approved','edited','sent','rejected') "
        "AND created_at>=? GROUP BY review_status", since)}
    edits = _q(store, "SELECT COUNT(*) n FROM learnings WHERE ts>=? AND after != ''", since)[0]["n"]
    approvals = sum(decided.get(k, 0) for k in ("approved", "edited", "sent"))
    waits = []
    for r in _q(store, "SELECT created_at, sent_at FROM items WHERE kind='guest_reply' AND "
                       "sent_at IS NOT NULL AND created_at>=?", since):
        h = _hours(r["created_at"], r["sent_at"])
        if h is not None:
            waits.append(h)
    reasons: dict[str, int] = {}
    for r in _q(store, "SELECT error FROM items WHERE kind='email' AND review_status='needs_human' "
                       "AND created_at>=?", since):
        for reason in str(r["error"] or "").split("; "):
            key = reason.split(":")[0][:60]
            if key:
                reasons[key] = reasons.get(key, 0) + 1
    return {"emails_by_status": emails, "requests_by_status": requests, "requests_by_category": by_cat,
            "drafts_by_kind": drafts, "decisions": decided, "edited_by_team": edits,
            "approved_or_sent": approvals,
            "edit_rate": round(edits / approvals, 2) if approvals else None,
            "hours_from_draft_to_send_avg": round(sum(waits) / len(waits), 1) if waits else None,
            "top_needs_human_reasons": dict(sorted(reasons.items(), key=lambda kv: -kv[1])[:5]),
            "llm": store.usage_totals(since if since != "0000" else None)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--since", default="", help="only count items created on or after this date")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    store = Store(settings)
    try:
        data = build(store, args.since)
    finally:
        store.close()
    from core.adapters import sample_data_warning
    data["sample_data"] = sample_data_warning(settings) is not None
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    print("Inbox Concierge AI - report" + (f" since {args.since}" if args.since else ""))
    if data["sample_data"]:
        print("  (computed from the shipped sample fixtures, not your property: a mock adapter is on)")
    print(f"  emails read           {sum(data['emails_by_status'].values())}  {data['emails_by_status']}")
    print(f"  requests              {sum(data['requests_by_status'].values())}  {data['requests_by_status']}")
    print(f"  by category           {data['requests_by_category']}")
    print(f"  drafts made           {sum(data['drafts_by_kind'].values())}  {data['drafts_by_kind']}")
    print(f"  your team's decisions {data['decisions']}")
    rate = data["edit_rate"]
    print(f"  edited before sending {data['edited_by_team']}"
          + (f" of {data['approved_or_sent']} approved ({rate:.0%})" if rate is not None else ""))
    wait = data["hours_from_draft_to_send_avg"]
    print("  draft to send         " + (f"{wait} h on average" if wait is not None else "nothing sent yet"))
    print(f"  most common reasons a person was needed: {data['top_needs_human_reasons'] or 'none'}")
    usage = data["llm"]
    print(f"  model calls           {usage['calls']} ({usage['input_tokens']} in / "
          f"{usage['output_tokens']} out tokens; cost shown only for the anthropic provider: "
          f"${usage['cost_usd']:.2f})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
