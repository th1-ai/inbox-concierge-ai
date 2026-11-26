"""tools/intake.py - where emails come from: the router's handoff folder, or the mailbox.

    fetch_handoff()   claim files from queue/concierge/ (router-fed)
    fetch_imap()      read the configured mailboxes (standalone), apply the shared
                      prefilter (section 12.8), save attachments
    record_ignored()  keep an item for every ignored email so it is never read twice

Both return the same `Inbound` shape, so everything after this point is identical.
Mail is read-only: the agent never marks it read, moves it or deletes it.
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
from core.adapters.base import save_attachments  # noqa: E402
from core.config import repo_root  # noqa: E402
from core.store import Item  # noqa: E402

from tools import arrange as A  # noqa: E402
from tools import handoff as hand  # noqa: E402


def mailboxes(settings) -> list[dict]:
    boxes = [b for b in (settings.agent_get("mailboxes", []) or []) if isinstance(b, dict)]
    return boxes or [{"name": "default", "address": settings.hotel.email, "env_prefix": ""}]


def own_addresses(settings) -> set[str]:
    """Addresses of the hotel's own mailboxes: mail from them is never a guest request."""
    out = {str(b.get("address", "")).lower() for b in mailboxes(settings) if b.get("address")}
    if settings.hotel.email:
        out.add(settings.hotel.email.lower())
    return out


def _adapters(settings) -> list[tuple[dict, Any]]:
    """(mailbox config, adapter). `imap` reads each mailbox on its own credentials."""
    boxes = mailboxes(settings)
    if settings.systems.email.adapter == "imap":
        from core.adapters.email_imap import ImapEmail
        return [(b, ImapEmail.for_mailbox(settings, env_prefix=str(b.get("env_prefix", "")),
                                          name=str(b.get("name", "")),
                                          address=str(b.get("address", "")))) for b in boxes]
    return [(boxes[0], get_email(settings))]


def _box_for(msg: Any, boxes: list[dict], default: dict) -> dict:
    wanted = {a.lower() for a in (msg.to or []) + (msg.cc or [])}
    for box in boxes:
        if str(box.get("address", "")).lower() in wanted:
            return box
    return default


def inbound_from_message(settings, msg: Any, box: dict) -> A.Inbound:
    headers = dict((msg.extra or {}).get("headers") or {})
    in_reply_to = msg.in_reply_to or headers.get("In-Reply-To") or str((msg.extra or {}).get("in_reply_to") or "")
    references = msg.references or headers.get("References", "")
    address = str(box.get("address", ""))
    atts = []
    if msg.attachments and not settings.dry_run:
        key = hand.dedup_key(msg, address)
        save_attachments(msg.attachments, repo_root() / "data" / "attachments" / key,
                         relative_to=repo_root())
    for att in msg.attachments or []:
        atts.append(att.to_dict())
    return A.Inbound(
        dedup_key=hand.dedup_key(msg, address), message_id=msg.message_id_header,
        in_reply_to=in_reply_to, references=references, thread_id=msg.thread_id or "",
        from_email=msg.from_email, from_name=msg.from_name, to=list(msg.to), cc=list(msg.cc),
        subject=msg.subject, body=msg.body_text, received_at=msg.received_at,
        mailbox_name=str(box.get("name", "")), mailbox_address=address, attachments=atts,
        headers=headers)


def fetch_imap(ctx: A.Ctx, limit: int = 20) -> tuple[list[A.Inbound], list[tuple[A.Inbound, str]]]:
    """(emails to process, emails the prefilter ignored with the reason)."""
    settings = ctx.settings
    boxes = mailboxes(settings)
    ota = list(settings.agent_get("ota.sender_domains", []) or [])
    own = own_addresses(settings)
    work: list[A.Inbound] = []
    ignored: list[tuple[A.Inbound, str]] = []
    seen: set[str] = set()
    since = ctx.store.get_cursor("email:since") or (
        ctx.now.date() - timedelta(days=int(settings.agent_get("intake.first_run_days", 7)))).isoformat()
    for box, adapter in _adapters(settings):
        for msg in adapter.fetch_unread(since=since, limit=limit):
            use = _box_for(msg, boxes, box) if len(boxes) > 1 and adapter.name == "email_mock" else box
            key = hand.dedup_key(msg, str(use.get("address", "")))
            if key in seen or ctx.store.already_processed("email", [key]):
                continue
            seen.add(key)
            probe = A.Inbound(dedup_key=key, message_id=msg.message_id_header,
                              in_reply_to=msg.in_reply_to, references=msg.references,
                              subject=msg.subject, body=msg.body_text, from_email=msg.from_email)
            thread = A.find_request(ctx, probe, allow_sender=False)[0] is not None
            reason = hand.prefilter(
                {"from_email": msg.from_email, "subject": msg.subject,
                 "extra": {"headers": (msg.extra or {}).get("headers") or {}}},
                own, ota, thread_match=thread)
            inb = inbound_from_message(settings, msg, use) if not reason else A.Inbound(
                dedup_key=key, message_id=msg.message_id_header, from_email=msg.from_email,
                from_name=msg.from_name, subject=msg.subject, body=msg.body_text,
                received_at=msg.received_at, mailbox_name=str(use.get("name", "")),
                mailbox_address=str(use.get("address", "")))
            (ignored.append((inb, reason)) if reason else work.append(inb))
    return work, ignored


def advance_cursor(ctx: A.Ctx) -> None:
    """Move the mailbox window forward. Called only after a pass that finished, so mail that
    waited on an `interactive` answer is fetched again next time, however long it waits."""
    ctx.store.set_cursor("email:since", (ctx.now.date() - timedelta(days=1)).isoformat())


def fetch_handoff(ctx: A.Ctx, limit: int = 20) -> list[A.Inbound]:
    return [A.from_handoff(h) for h in hand.claim_next(A.CODE, ctx.settings, limit=limit)]


def record_ignored(ctx: A.Ctx, inb: A.Inbound, reason: str) -> Item:
    """Machine mail, our own mail or a newsletter: an item in `skipped`, reason logged."""
    item = ctx.store.upsert_item("email", inb.dedup_key, kind="email",
                                 payload={**inb.payload(), "_intake": "imap", "_skip_reason": reason})
    if item.review_status == "new":
        item = ctx.store.transition(item.id, "skipped", actor="agent", detail={"prefilter": reason})
    return item
