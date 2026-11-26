"""tools/lifecycle.py - what follows a human decision, and how a draft leaves the building.

    deliver()      send one approved draft (guarded: shadow blocks it) or add a PMS note
    on_decision()  after approve / edit / reject / sent: chase task, request status,
                   the handoff done file (so it always shows the latest truth)
    ready_to_send()  a guest confirmation waits until the provider acknowledgment is sent
"""

from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.adapters import get_email  # noqa: E402
from core.config import Settings  # noqa: E402
from core.store import Item, Store  # noqa: E402

from tools import arrange as A  # noqa: E402
from tools import handoff as hand  # noqa: E402

CHASE_KIND = "provider_chase"
SENT_STATES = ("sent", "auto_sent")
OUTBOUND_STAGES = ("request", "redirect", "chase")


def adapter_for(settings: Settings, mailbox: str = ""):
    """The mailbox adapter a draft goes out from (the mailbox the email came in on)."""
    boxes = settings.agent_get("mailboxes", []) or []
    if settings.systems.email.adapter == "imap":
        from core.adapters.email_imap import ImapEmail
        chosen = next((b for b in boxes if isinstance(b, dict) and b.get("name") == mailbox),
                      boxes[0] if boxes else {})
        return ImapEmail.for_mailbox(settings, env_prefix=str(chosen.get("env_prefix", "")),
                                     name=str(chosen.get("name", "")),
                                     address=str(chosen.get("address", "")))
    return get_email(settings)


def ready_to_send(store: Store, item: Item) -> tuple[bool, str]:
    """A guest confirmation is held back until the provider acknowledgment was sent."""
    after = (item.payload or {}).get("_after")
    if not after:
        return True, ""
    prior = store.get_item(after)
    if prior is not None and prior.review_status in SENT_STATES:
        return True, ""
    return False, f"waits for the provider acknowledgment (item {after}) to be sent first"


def deliver(settings: Settings, store: Store, item: Item) -> dict:
    """Send one draft. Raises core.review.WriteBlocked in shadow mode and on --dry-run."""
    draft = item.draft or {}
    if item.kind == "stay_note":
        from core.adapters import get_pms
        result = get_pms(settings).add_note(draft.get("reservation_id", ""),
                                            draft.get("body", ""), item=item)
        return {"message_id": "", **(result if isinstance(result, dict) else {})}
    payload = item.payload or {}
    to = draft.get("to") or payload.get("from_email") or payload.get("from")
    adapter = adapter_for(settings, draft.get("mailbox", ""))
    return adapter.send(to, draft.get("subject", ""), draft.get("body", ""),
                        reply_to_message_id=draft.get("in_reply_to") or None,
                        cc=draft.get("cc") or None, item=item)


# --------------------------------------------------------------------------
# chase tasks
# --------------------------------------------------------------------------
def open_chase_task(ctx: A.Ctx, req_id: str, *, shadow: bool, item_id: str = "") -> None:
    """One tickler per request: chase after `chase_after_hours`, at most `max_follow_ups` times."""
    hours = ctx.num("chase_after_hours", 24)
    due = (ctx.now + timedelta(hours=hours)).astimezone(A.timezone.utc).isoformat(timespec="seconds")
    maxf = int(ctx.num("max_follow_ups", 2)) + 1   # +1: see docs/how-it-works.md, decision 5
    payload = {"shadow": shadow, "item_id": item_id}
    task = ctx.store.upsert_task(CHASE_KIND, req_id, next_action_due=due, max_follow_ups=maxf,
                                 payload=payload)
    if task.status != "open":      # a redirect to a new provider starts a fresh chase
        ctx.store.db.execute(
            "UPDATE tasks SET status='open', follow_up_count=0, next_action_due=?, "
            "max_follow_ups=?, updated_at=? WHERE id=?",
            (due, maxf, A.utcnow(), task.id))


def _email_item(store: Store, item: Item) -> Item | None:
    if item.kind == "email":
        return item
    eid = (item.payload or {}).get("_email_item")
    return store.get_item(eid) if eid else None


def refresh_handoff(ctx: A.Ctx, item: Item) -> None:
    """Rewrite the done file with the review status of the email's main draft."""
    email = _email_item(ctx.store, item)
    meta = ((email.payload or {}).get("_handoff") if email else None) or {}
    if not meta.get("id") or ctx.dry:
        return
    primary = ctx.store.get_item((email.payload or {}).get("_primary") or email.id) or email
    status = primary.review_status
    outcome = ("sent" if status in SENT_STATES else "skipped" if status == "rejected"
               else "needs_human" if status == "needs_human" else "drafted")
    hand.refresh_result(meta["id"], meta.get("code", A.CODE), ctx.settings, outcome=outcome,
                        item_id=primary.id, review_status=status)


def on_decision(settings: Settings, store: Store, item_id: str, decision: str,
                message_id: str = "") -> None:
    """Call after tools/review.py approve | edit | reject, and after a real send."""
    item = store.get_item(item_id)
    if item is None:
        return
    ctx = A.make_ctx(settings, store)
    payload = item.payload or {}
    req_id = payload.get("request_id") or payload.get("_request") or ""
    stage = str(payload.get("stage", ""))
    approved = decision in ("approved", "edited")
    if req_id and item.kind == "provider_request" and stage.startswith(OUTBOUND_STAGES):
        req = A.get_request(store, req_id)
        if req and req["status"] == "awaiting_provider":
            if approved and settings.mode == "shadow":
                open_chase_task(ctx, req_id, shadow=True, item_id=item.id)
            elif decision == "sent":
                open_chase_task(ctx, req_id, shadow=False, item_id=item.id)
    if decision == "sent" and req_id and item.kind in ("provider_request", "guest_reply"):
        role = "provider" if item.kind == "provider_request" else "guest"
        A.add_message(ctx, req_id, item.id, role, "out", stage or item.kind, message_id)
        if message_id and settings.systems.email.adapter != "mock":
            hand.register_thread(message_id, A.CODE, item.id, "", settings)
    if req_id and item.kind == "stay_note" and (approved or decision == "sent"):
        A.set_request(ctx, req_id, status="done")
    refresh_handoff(ctx, item)
