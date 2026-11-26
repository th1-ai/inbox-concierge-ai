"""tools/arrange_replies.py - what happens when a provider or a guest answers.

Provider confirmed  -> two drafts in order: acknowledgment to the provider FIRST,
                       then the confirmation to the guest (the provider hears it
                       landed before the guest is told).
Provider declined   -> the next approved provider in the same category that has not
                       been tried, else a person.
Provider question   -> a person.
Guest yes           -> the held provider draft is released to the review queue.
Guest no / thanks   -> the request is closed / nothing to do.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.store import Item  # noqa: E402

from tools import arrange as A  # noqa: E402
from tools import arrange_engine as eng  # noqa: E402


def guest_message_id(ctx: A.Ctx, ref: str) -> str:
    row = ctx.store.db.execute(
        "SELECT message_id FROM request_messages WHERE request_id=? AND role='guest' "
        "AND direction='in' AND message_id != '' ORDER BY id DESC LIMIT 1", (ref,)).fetchone()
    return row["message_id"] if row else ""


def close_chase(ctx: A.Ctx, ref: str, status: str = "done") -> None:
    row = ctx.store.db.execute("SELECT id FROM tasks WHERE kind='provider_chase' AND ref_id=?",
                               (ref,)).fetchone()
    if row:
        ctx.store.close_task(row["id"], status)


def facts_from_request(ctx: A.Ctx, req: dict, provider: eng.Provider | None) -> dict:
    """The same shape as arrange.request_facts, rebuilt from the stored request."""
    estimate = float(req.get("estimate") or 0)
    return {
        "guest": {"name": req.get("guest_name", ""), "email": req.get("guest_email", ""),
                  "language": req.get("language") or ctx.settings.hotel.default_language},
        "request": {"category": req.get("category", ""), "summary": req.get("details", ""),
                    "date": req.get("date", ""), "time": req.get("time", ""),
                    "party": req.get("party"), "child_seats": req.get("child_seats", 0),
                    "flight": req.get("flight", ""), "timing": req.get("when_text", "")},
        "provider": ({"name": provider.name, "email": provider.email,
                      "language": provider.language} if provider else None),
        "estimate_text": eng.money(estimate, ctx.currency) if estimate else "",
        "currency": ctx.currency, "request_ref": req["id"],
    }


def release_hold(ctx: A.Ctx, ref: str) -> list[Item]:
    """The guest said yes: move the held provider drafts of this request to review."""
    released = []
    for it in ctx.store.list_items(status="new", kind="provider_request", limit=200):
        payload = it.payload or {}
        if payload.get("request_id") == ref and payload.get("_held"):
            ctx.store.set_fields(it.id, payload={k: v for k, v in payload.items() if k != "_held"})
            released.append(ctx.store.transition(it.id, "pending_review", actor="agent",
                                                 detail={"released": "guest said yes"}))
    return released


def drop_holds(ctx: A.Ctx, ref: str) -> None:
    for it in ctx.store.list_items(status="new", kind="provider_request", limit=200):
        payload = it.payload or {}
        if payload.get("request_id") == ref and payload.get("_held"):
            ctx.store.transition(it.id, "skipped", actor="agent", detail={"reason": "guest said no"})


def escalate(ctx: A.Ctx, item: Item, inb: A.Inbound, req: dict, reasons: list[str],
             provider: eng.Provider | None = None) -> Item:
    """A holding reply for the guest on the email item, and a person decides."""
    item, reply = A.llm_stage(ctx, item, "_reply_escalation", "reply", f"{inb.id}-escalation",
                              {"stage": "escalation", **facts_from_request(ctx, req, provider)},
                              stage="escalation")
    guest = reply.get("guest") or {}
    draft = A.make_draft("guest", "escalation", req["guest_email"],
                         guest.get("subject") or "Your request", guest.get("body_md", ""),
                         req.get("language") or "en", req["id"], req.get("mailbox", ""),
                         guest_message_id(ctx, req["id"]))
    A.set_request(ctx, req["id"], status="escalated")
    close_chase(ctx, req["id"], "escalated")
    return A.to_human(ctx, item, inb, reasons, req_id=req["id"], draft=draft)


def process_reply(ctx: A.Ctx, item: Item, inb: A.Inbound, req: dict, how: str,
                  reasons: list[str]) -> Item:
    ref = req["id"]
    sender = inb.from_email.lower()
    provider = ctx.provider_by_email(sender)
    role = ("provider" if provider else "guest" if sender == (req.get("guest_email") or "").lower()
            else "")
    if not role:
        return A.to_human(ctx, item, inb, reasons + [f"{ref}: the sender is neither the guest "
                                                      "nor an approved provider"], req_id=ref)
    item, ex = A.llm_stage(
        ctx, item, "_extract", "extract", inb.id,
        {"request": {"ref": ref, "category": req.get("category"), "summary": req.get("details")},
         "from": inb.from_email, "subject": inb.subject, "body": inb.body[:3000]},
        mode="provider_reply" if role == "provider" else "guest_reply")
    A.add_message(ctx, ref, item.id, role, "in", "reply", inb.message_id)
    A.log.info("reply", item_id=item.id, request=ref, role=role, matched=how,
               answer=ex.get("answer"))
    if reasons:
        return A.to_human(ctx, item, inb, reasons + [f"{ref}: {ex.get('summary', '')}".strip()],
                          req_id=ref)
    if role == "provider":
        return _provider_answer(ctx, item, inb, req, provider, ex)
    return _guest_answer(ctx, item, inb, req, ex)


def _provider_answer(ctx: A.Ctx, item: Item, inb: A.Inbound, req: dict, provider: eng.Provider,
                     ex: dict) -> Item:
    ref, answer = req["id"], ex.get("answer", "")
    if provider.key != req.get("provider_key"):
        return A.to_human(ctx, item, inb, [f"{ref}: {provider.name} answered, but the request is "
                                           f"now with another provider"], req_id=ref)
    if answer == "confirmed":
        return _confirmed(ctx, item, inb, req, provider, ex)
    if answer == "declined":
        return _declined(ctx, item, inb, req, provider)
    if answer == "question":
        return A.to_human(ctx, item, inb, [f"{ref}: {provider.name} asked a question: "
                                           f"{ex.get('summary', '')}".strip()], req_id=ref)
    return A.to_human(ctx, item, inb, [f"{ref}: could not tell what {provider.name} answered"],
                      req_id=ref)


def _confirmed(ctx: A.Ctx, item: Item, inb: A.Inbound, req: dict, provider: eng.Provider,
               ex: dict) -> Item:
    ref = req["id"]
    facts = facts_from_request(ctx, req, provider)
    facts["confirmed_time"] = ex.get("confirmed_time", "")
    facts["confirmed_price"] = (eng.money(float(ex["confirmed_price"]), ctx.currency)
                                if ex.get("price_stated") else "")
    item, reply = A.llm_stage(ctx, item, "_reply_confirmation", "reply", f"{inb.id}-confirmation",
                              {"stage": "confirmation", **facts}, stage="confirmation")
    box = req.get("mailbox", "")
    prov, guest = reply.get("provider") or {}, reply.get("guest") or {}
    ack = A.make_draft("provider", "ack", provider.email, prov.get("subject") or "Thank you",
                       prov.get("body_md", ""), provider.language, ref, box, inb.message_id)
    ack_item = A.draft_item(ctx, ref, item, "provider_request", "ack", ack)
    g_draft = A.make_draft("guest", "confirmation", req["guest_email"],
                           guest.get("subject") or "Your request is confirmed",
                           guest.get("body_md", ""), req.get("language") or "en", ref, box,
                           guest_message_id(ctx, ref))
    g_item = A.draft_item(ctx, ref, item, "guest_reply", "confirmation", g_draft, after=ack_item.id)
    A.set_request(ctx, ref, status="confirmed")
    close_chase(ctx, ref, "done")
    fresh = ctx.store.get_item(item.id) or item
    ctx.store.set_fields(item.id, payload={**(fresh.payload or {}), "_request": ref,
                                           "_primary": g_item.id, "_children": [ack_item.id, g_item.id],
                                           "_decision": f"{provider.name} confirmed: acknowledgment first, then the guest confirmation"})
    out = ctx.store.transition(item.id, "dispatched", actor="agent",
                               detail={"request": ref, "confirmed": provider.key})
    A.finish_handoff(ctx, inb, "drafted", f"{ref}: {provider.name} confirmed; acknowledgment "
                     "first, then the guest confirmation, drafted", ctx.store.get_item(g_item.id))
    return out


def _declined(ctx: A.Ctx, item: Item, inb: A.Inbound, req: dict, provider: eng.Provider) -> Item:
    ref = req["id"]
    tried = A.tried_keys(req)
    if provider.key not in tried:
        tried.append(provider.key)
    nxt, _why = eng.match_provider(ctx.providers, req.get("category", ""), req.get("details", ""),
                                   exclude=tried)
    if nxt is None:
        return escalate(ctx, item, inb, req, [f"{ref}: {provider.name} declined and there is no "
                        f"other approved provider for {req.get('category')}"], provider)
    estimate = eng.estimate_for(nxt, int(req.get("party") or 2), int(req.get("child_seats") or 0),
                                ctx.num("child_seat_fee", 15), ctx.currency)
    when = eng._iso(req.get("date"))
    ok, hours = eng.lead_time_ok(nxt, when, req.get("time", ""), ctx.now)
    if not ok:
        return escalate(ctx, item, inb, req, [f"{ref}: {provider.name} declined and {nxt.name} "
                        f"needs {nxt.lead_time_hours:g} h, the request is in {hours:g} h"], provider)
    limit = ctx.num("guest_confirm_above", 500)
    hold = eng.budget_hold(estimate.total, limit) and (
        not req.get("guest_ok") or estimate.total > float(req.get("estimate") or 0))
    facts = facts_from_request(ctx, req, nxt)
    facts.update({"estimate_text": estimate.line, "hold_for_guest": hold,
                  "previous_provider": provider.name})
    n = len(tried)
    item, reply = A.llm_stage(ctx, item, "_reply_redirect", "reply", f"{inb.id}-redirect",
                              {"stage": "redirect", **facts}, stage="redirect")
    box = req.get("mailbox", "")
    prov, guest = reply.get("provider") or {}, reply.get("guest") or {}
    p_item = A.draft_item(
        ctx, ref, item, "provider_request", f"redirect{n}",
        A.make_draft("provider", f"redirect{n}", nxt.email, prov.get("subject") or "Request",
                     prov.get("body_md", ""), nxt.language, ref, box),
        held="awaiting the guest's yes" if hold else "")
    g_item = A.draft_item(
        ctx, ref, item, "guest_reply", f"redirect{n}",
        A.make_draft("guest", f"redirect{n}", req["guest_email"], guest.get("subject") or "Your request",
                     guest.get("body_md", ""), req.get("language") or "en", ref, box,
                     guest_message_id(ctx, ref)))
    A.set_request(ctx, ref, provider_key=nxt.key, tried_keys=json.dumps(tried),
                  estimate=estimate.total, status="awaiting_guest" if hold else "awaiting_provider")
    close_chase(ctx, ref, "done")
    fresh = ctx.store.get_item(item.id) or item
    ctx.store.set_fields(item.id, payload={**(fresh.payload or {}), "_request": ref,
                                           "_primary": g_item.id, "_children": [p_item.id, g_item.id],
                                           "_decision": f"{provider.name} declined: request to {nxt.name} drafted"
                                                        + (" (held for the guest's yes)" if hold else "")})
    out = ctx.store.transition(item.id, "dispatched", actor="agent",
                               detail={"request": ref, "declined": provider.key, "next": nxt.key})
    A.finish_handoff(ctx, inb, "drafted", f"{ref}: {provider.name} declined; request to {nxt.name} "
                     "drafted", ctx.store.get_item(g_item.id))
    return out


def _guest_answer(ctx: A.Ctx, item: Item, inb: A.Inbound, req: dict, ex: dict) -> Item:
    ref, answer = req["id"], ex.get("answer", "")
    if answer == "yes" and req["status"] == "awaiting_guest":
        released = release_hold(ctx, ref)
        A.set_request(ctx, ref, guest_ok=1, status="awaiting_provider")
        fresh = ctx.store.get_item(item.id) or item
        ctx.store.set_fields(item.id, payload={**(fresh.payload or {}), "_request": ref,
                                               "_primary": released[0].id if released else item.id,
                                               "_decision": "guest said yes: provider request released to review"})
        out = ctx.store.transition(item.id, "dispatched", actor="agent",
                                   detail={"request": ref, "released": [i.id for i in released]})
        A.finish_handoff(ctx, inb, "drafted", f"{ref}: guest said yes; the provider request is "
                         "now in the review queue", released[0] if released else out)
        return out
    if answer == "no":
        A.set_request(ctx, ref, status="declined")
        drop_holds(ctx, ref)
        close_chase(ctx, ref, "done")
        return A.skip_item(ctx, item, inb, f"{ref}: the guest said no, request closed")
    if answer == "ack":
        return A.skip_item(ctx, item, inb, f"{ref}: the guest said thanks, nothing to do")
    return A.to_human(ctx, item, inb, [f"{ref}: the guest wrote back ({answer or 'unclear'}): "
                                       f"{ex.get('summary', '')}".strip()], req_id=ref)
