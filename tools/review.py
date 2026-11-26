#!/usr/bin/env python3
"""tools/review.py - work the review queue: list / show / approve / edit / reject / send.

    python3 tools/review.py list [--status needs_human] [--kind guest_reply]
    python3 tools/review.py show <id>
    python3 tools/review.py approve <id> [--note "..."]
    python3 tools/review.py edit <id> --body-file draft.txt [--subject "..."] [--note "..."]
    python3 tools/review.py reject <id> --reason "wrong provider"
    python3 tools/review.py held                 # provider drafts waiting for a guest's yes
    python3 tools/review.py requests             # every request and where it stands
    python3 tools/review.py retry <id>           # re-queue a failed send
    python3 tools/review.py revive <id>          # bring a stale draft back
    python3 tools/review.py send                 # send everything approved/edited
    python3 tools/review.py stale                # go-live step: clear the shadow-era queue

Only this tool writes `approved` / `edited` / `rejected` (core/review.py). `send` goes
through the write guard: in `mode: shadow` it blocks every send, approved or not, and the
approval stays on record. A guest confirmation waits until the provider acknowledgment
has been sent.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, load_settings  # noqa: E402
from core.review import (WriteBlocked, approve, edit, list_queue, reject, retry,  # noqa: E402
                         show, stale_backlog)
from core.store import Store, StoreError  # noqa: E402

from tools import arrange as A  # noqa: E402
from tools import lifecycle  # noqa: E402


def _line(item) -> str:
    payload = item.payload or {}
    ref = payload.get("request_id") or payload.get("_request") or "-"
    subject = re.sub(r"\s*\[R-\d+\]$", "", (item.draft or {}).get("subject") or payload.get("subject", ""))
    sample = " [SAMPLE]" if item.is_sample else ""
    return (f"  {item.id[:8]}  {item.review_status:<14} {item.kind:<17} {str(item.intent or '-'):<13} "
            f"{ref:<7} {subject[:46]}{sample}")


def cmd_list(store, args) -> int:
    items = list_queue(store, status=args.status, kind=args.kind, limit=args.limit)
    if not items:
        print("Nothing is waiting for you.")
        return 0
    print(f"{len(items)} item(s) waiting:\n")
    print(f"  {'id':<8}  {'status':<14} {'kind':<17} {'stage':<13} {'request':<7} subject")
    for item in items:
        print(_line(item))
    print("\nRun `python3 tools/review.py show <id>` for the full draft. A guest or provider "
          "email is only a draft until you approve it and `mode: live` is on.")
    return 0


def _resolve(store, short: str) -> str:
    """Accept the 8-character id shown by `list`."""
    if store.get_item(short) is not None:
        return short
    rows = store.db.execute("SELECT id FROM items WHERE id LIKE ?", (short + "%",)).fetchall()
    if len(rows) == 1:
        return rows[0]["id"]
    raise StoreError(f"no single item starts with '{short}'" if rows else f"no item {short}")


def cmd_show(store, args) -> int:
    item_id = _resolve(store, args.id)
    detail = show(store, item_id)
    draft = detail["item"].get("draft") or {}
    if draft.get("body"):
        print(f"To:      {draft.get('to', '')}\nSubject: {draft.get('subject', '')}\n"
              f"Mailbox: {draft.get('mailbox', '')}\n\n{draft['body']}\n\n{'-' * 60}")
    print(json.dumps(detail, indent=2, ensure_ascii=False, default=str))
    return 0


def _after(settings, store, item_id: str, decision: str) -> None:
    lifecycle.on_decision(settings, store, item_id, decision)


def cmd_approve(settings, store, args) -> int:
    item_id = _resolve(store, args.id)
    held = ((store.get_item(item_id).payload or {}).get("_held"))
    if held:
        print(f"item {args.id} is held: {held}. It joins the queue when the guest says yes.",
              file=sys.stderr)
        return 1
    if not (store.get_item(item_id).draft or {}).get("body") and \
            not (store.get_item(item_id).draft or {}).get("action"):
        print(f"item {args.id} has no draft to send: it is a note for a person. Handle it in the "
              f"mailbox, then close it with: python3 tools/review.py reject {args.id} "
              f"--reason \"handled by hand\"", file=sys.stderr)
        return 1
    item = approve(store, item_id, note=args.note or "")
    _after(settings, store, item.id, "approved")
    print(f"approved {item.id[:8]} - now in the send queue"
          + (" (shadow mode: recorded, nothing will leave)" if settings.mode == "shadow" else ""))
    return 0


def cmd_edit(settings, store, args) -> int:
    item_id = _resolve(store, args.id)
    item = store.get_item(item_id)
    new_draft = dict(item.draft or {})
    new_draft["body"] = Path(args.body_file).read_text(encoding="utf-8")
    if args.subject:
        new_draft["subject"] = A.with_ref(args.subject, new_draft.get("request_ref", "")) \
            if new_draft.get("request_ref") else args.subject
    edit(store, item_id, new_draft, note=args.note or "")
    _after(settings, store, item_id, "edited")
    print(f"edited {item.id[:8]} - now in the send queue")
    return 0


def cmd_reject(settings, store, args) -> int:
    item_id = _resolve(store, args.id)
    item = reject(store, item_id, reason=args.reason or "")
    _after(settings, store, item.id, "rejected")
    print(f"rejected {item.id[:8]}")
    return 0


def cmd_retry(store, args) -> int:
    item = retry(store, _resolve(store, args.id))
    print(f"queued {item.id[:8]} for another send attempt")
    return 0


def cmd_revive(settings, store, args) -> int:
    item_id = _resolve(store, args.id)
    item = store.transition(item_id, "pending_review", "human", {"revived": True})
    print(f"revived {item.id[:8]} - back in the queue")
    return 0


def cmd_held(store, args) -> int:
    held = [i for i in store.list_items(status="new", kind="provider_request", limit=200)
            if (i.payload or {}).get("_held")]
    if not held:
        print("No provider draft is waiting for a guest's yes.")
        return 0
    for item in held:
        print(f"  {item.id[:8]}  {(item.payload or {}).get('request_id', '-'):<7} "
              f"{(item.draft or {}).get('subject', '')[:50]}  ({(item.payload or {})['_held']})")
    return 0


def cmd_requests(store, args) -> int:
    store.migrate(A.SCHEMA)
    rows = store.db.execute("SELECT * FROM requests ORDER BY id").fetchall()
    if not rows:
        print("No requests yet. Run `make run` or `make demo`.")
        return 0
    print(f"  {'request':<8} {'status':<18} {'category':<10} {'provider':<14} {'estimate':>9}  guest")
    for r in rows:
        print(f"  {r['id']:<8} {r['status']:<18} {r['category'] or '-':<10} "
              f"{r['provider_key'] or '-':<14} {r['estimate'] or 0:>9.2f}  {r['guest_email']}")
    return 0


def cmd_send(settings, store, args) -> int:
    claimed = store.claim_for_send(limit=args.limit)
    if not claimed:
        print("Nothing approved or edited is waiting to send.")
        return 0
    # acknowledgments first: a guest confirmation waits for them (provider hears first)
    claimed.sort(key=lambda i: bool((i.payload or {}).get("_after")))
    sent = failed = 0
    for item in claimed:
        ready, why = lifecycle.ready_to_send(store, item)
        if not ready:
            store.transition(item.id, "approved", "agent", {"waiting": why})
            print(f"waiting {item.id[:8]} (approval kept): {why}")
            failed += 1
            continue
        try:
            result = lifecycle.deliver(settings, store, item)
        except WriteBlocked as exc:
            store.transition(item.id, "approved", "agent", {"blocked": str(exc)[:200]})
            print(f"blocked {item.id[:8]} (approval kept): {exc}")
            failed += 1
            continue
        except Exception as exc:  # noqa: BLE001 - record and move on, never crash the batch
            store.mark_send_failed(item.id, str(exc))
            print(f"failed {item.id[:8]}: {exc}")
            failed += 1
            continue
        message_id = result.get("message_id") or ""
        store.mark_sent(item.id, message_id)
        lifecycle.on_decision(settings, store, item.id, "sent", message_id)
        print(f"sent {item.id[:8]}")
        sent += 1
    print(f"\n{sent} sent, {failed} not sent.")
    return 0 if failed == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("list", help="what is waiting for a human")
    p.add_argument("--status", default=None)
    p.add_argument("--kind", default=None)
    p.add_argument("--limit", type=int, default=50)
    sub.add_parser("show", help="full detail for one item").add_argument("id")
    p = sub.add_parser("approve", help="approve the draft unchanged")
    p.add_argument("id")
    p.add_argument("--note", default="")
    p = sub.add_parser("edit", help="rewrite the draft, then queue it")
    p.add_argument("id")
    p.add_argument("--body-file", required=True)
    p.add_argument("--subject", default=None)
    p.add_argument("--note", default="")
    p = sub.add_parser("reject", help="discard the draft")
    p.add_argument("id")
    p.add_argument("--reason", "--note", dest="reason", default="")
    sub.add_parser("retry", help="re-queue a failed send").add_argument("id")
    sub.add_parser("revive", help="bring a stale draft back into the queue").add_argument("id")
    sub.add_parser("held", help="provider drafts waiting for a guest's yes")
    sub.add_parser("requests", help="every request and where it stands")
    sub.add_parser("send", help="send everything approved or edited").add_argument(
        "--limit", type=int, default=20)
    sub.add_parser("stale", help="go-live step: mark everything still un-sent as stale")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
        A.validate_agent_config(settings)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    store = Store(settings)
    try:
        store.migrate(A.SCHEMA)
        table = {"list": lambda: cmd_list(store, args), "show": lambda: cmd_show(store, args),
                 "approve": lambda: cmd_approve(settings, store, args),
                 "edit": lambda: cmd_edit(settings, store, args),
                 "reject": lambda: cmd_reject(settings, store, args),
                 "retry": lambda: cmd_retry(store, args), "revive": lambda: cmd_revive(settings, store, args),
                 "held": lambda: cmd_held(store, args),
                 "requests": lambda: cmd_requests(store, args),
                 "send": lambda: cmd_send(settings, store, args)}
        if args.command == "stale":
            moved = stale_backlog(store)
            print(f"marked {len(moved)} item(s) stale. Nothing from before go-live will be sent.")
            return 0
        return table[args.command]()
    except (StoreError, KeyError, FileNotFoundError) as exc:
        print(f"cannot do that: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
