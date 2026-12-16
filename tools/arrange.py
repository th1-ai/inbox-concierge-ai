"""tools/arrange.py - Inbox Concierge AI's pipeline: one email in, drafts out.

Shared by tools/run.py (the real loop), tools/demo.py and the tests, so every path
exercises the same code. Deterministic rules live in tools/arrange_engine.py; the
model does three jobs only (core.llm.complete): `gate`, `extract` and `reply`.

Stages are cached on the email item (`_gate`, `_extract`, `_reply_<stage>`), so a
retry after an `interactive` pause resumes at the stage that is still missing. The
request number, the request row and the draft items are written only AFTER the last
model call has answered.

This file: context, inbound email shape, storage helpers, the new-request flow.
The reply flow is in tools/arrange_replies.py; send / review hooks in tools/lifecycle.py.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.adapters import get_pms  # noqa: E402
from core.config import ConfigError, Settings, repo_root  # noqa: E402
from core.i18n import detect_language  # noqa: E402
from core.llm import LLMSchemaError, complete  # noqa: E402
from core.log import get_logger  # noqa: E402
from core.store import Item, Store, sql_name, utcnow  # noqa: E402
from core.templates import build_prompt  # noqa: E402

from tools import arrange_engine as eng  # noqa: E402
from tools import handoff as hand  # noqa: E402

log = get_logger("arrange", quiet=True)   # decisions go to data/logs; tools print the summary

CODE = "concierge"
SLUG = hand.SLUG
MY_INTENTS = {"pre_arrival_request", "transfer", "table_booking", "special_occasion",
              "provider_reply", "thread_reply"}
REPLY_INTENTS = {"provider_reply", "thread_reply"}
OPEN_STATES = ("new", "awaiting_guest", "awaiting_provider", "confirmed")

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
  id TEXT PRIMARY KEY,
  item_id TEXT NOT NULL UNIQUE,
  reservation_id TEXT, guest_email TEXT, guest_name TEXT, category TEXT, details TEXT,
  party INTEGER, child_seats INTEGER DEFAULT 0, when_text TEXT, date TEXT, time TEXT, flight TEXT,
  provider_key TEXT, tried_keys TEXT DEFAULT '[]', estimate REAL, currency TEXT,
  guest_ok INTEGER DEFAULT 0, status TEXT NOT NULL, mailbox TEXT, language TEXT,
  created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS request_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id TEXT NOT NULL, item_id TEXT, role TEXT, direction TEXT, kind TEXT,
  message_id TEXT, at TEXT
);
CREATE INDEX IF NOT EXISTS idx_request_messages_req ON request_messages(request_id);
CREATE INDEX IF NOT EXISTS idx_request_messages_mid ON request_messages(message_id);
"""


# --------------------------------------------------------------------------
# context
# --------------------------------------------------------------------------
@dataclass
class Ctx:
    """Everything one pass needs. Build it with make_ctx()."""

    settings: Settings
    store: Store
    pms: Any
    providers: list[eng.Provider]
    sample_providers: bool
    now: datetime
    llm_provider: str | None = None
    mailbox_default: str = ""

    @property
    def cfg(self) -> dict:
        block = self.settings.agent_get("concierge", {}) or {}
        return block if isinstance(block, dict) else {}

    def num(self, key: str, default: float) -> float:
        try:
            return float(self.cfg.get(key, default))
        except (TypeError, ValueError):
            return default

    @property
    def currency(self) -> str:
        return self.settings.hotel.currency

    @property
    def now_utc_iso(self) -> str:
        return self.now.astimezone(timezone.utc).isoformat(timespec="seconds")

    @property
    def dry(self) -> bool:
        return bool(self.settings.dry_run)

    def provider_by_key(self, key: str) -> eng.Provider | None:
        return next((p for p in self.providers if p.key == key), None)

    def provider_by_email(self, address: str) -> eng.Provider | None:
        return next((p for p in self.providers if p.email == (address or "").lower()), None)


def hotel_now(settings: Settings, override: datetime | None = None) -> datetime:
    """The current time in the hotel's zone.

    `concierge.demo_now` pins it while the PMS is still the `mock` adapter (make demo,
    the tests, a first `make run` on sample data), so the sample bookings never age out.
    """
    from zoneinfo import ZoneInfo
    try:
        zone = ZoneInfo(settings.hotel.timezone)
    except Exception:  # noqa: BLE001 - unknown zone name: fall back to UTC
        zone = timezone.utc
    if override is not None:
        return override if override.tzinfo else override.replace(tzinfo=zone)
    pinned = (settings.agent_get("concierge", {}) or {}).get("demo_now")
    if (settings.demo or settings.systems.pms.adapter == "mock") and pinned:
        return datetime.fromisoformat(str(pinned)).replace(tzinfo=zone)
    return datetime.now(zone)


def load_providers(settings: Settings) -> tuple[list[eng.Provider], bool]:
    """The approved provider book. Returns (providers, is_sample).

    A real run needs the hotel's own `knowledge/providers.yaml`. The shipped
    example is used only while an adapter is still `mock` (sample data) or in demo.
    """
    cfg = settings.agent_get("concierge", {}) or {}
    rel = str(cfg.get("providers_file") or "knowledge/providers.yaml")
    path = repo_root() / rel
    if path.is_file():
        return eng.providers_from_dicts(eng.load_provider_rows(path)), False
    example = path.with_name(path.name.replace(".yaml", ".example.yaml"))
    mock = settings.systems.email.adapter == "mock" or settings.demo
    if example.is_file() and mock:
        return eng.providers_from_dicts(eng.load_provider_rows(example)), True
    raise ConfigError(f"{rel} not found. Copy {example.relative_to(repo_root())} to {rel} "
                      f"and list the providers you approve. The agent uses only those.")


def validate_agent_config(settings: Settings) -> None:
    """Refuse a setting the pack does not allow, with one readable line (section 12.9)."""
    autonomy = settings.agent_get("autonomy", {}) or {}
    for action in ("provider_request", "guest_reply", "stay_note"):
        value = str(autonomy.get(action, "draft")).lower()
        if value != "draft":
            raise ConfigError(
                f"autonomy.{action}: '{value}' is not allowed. In v1 every guest and provider "
                f"email stays a draft for your team (inbox-handoff/1, section 12.9). Set it to draft.")
    if settings.agent_get("concierge.trusted_only", True) is not True:
        raise ConfigError("concierge.trusted_only must stay true in v1: the agent only uses "
                          "providers on your approved list.")
    mode = str(settings.agent_get("intake.mode", "auto"))
    if mode not in ("auto", "handoff", "imap"):
        raise ConfigError(f"intake.mode must be auto, handoff or imap (got '{mode}').")
    for key in ("chase_after_hours", "max_follow_ups", "guest_confirm_above", "lookahead_days"):
        try:
            if float(settings.agent_get(f"concierge.{key}", 1)) < 0:
                raise ValueError
        except (TypeError, ValueError):
            raise ConfigError(f"concierge.{key} must be a number of 0 or more.") from None


def make_ctx(settings: Settings, store: Store, *, provider: str | None = None,
             now: datetime | None = None, pms: Any = None) -> Ctx:
    validate_agent_config(settings)
    store.migrate(SCHEMA)
    providers, sample = load_providers(settings)
    boxes = settings.agent_get("mailboxes", []) or []
    first = boxes[0].get("name", "") if boxes and isinstance(boxes[0], dict) else ""
    return Ctx(settings=settings, store=store, pms=pms or get_pms(settings), providers=providers,
               sample_providers=sample, now=hotel_now(settings, now), llm_provider=provider,
               mailbox_default=first)


# --------------------------------------------------------------------------
# the inbound email, the same shape from IMAP and from a handoff file
# --------------------------------------------------------------------------
@dataclass
class Inbound:
    dedup_key: str
    message_id: str = ""
    in_reply_to: str = ""
    references: str = ""
    thread_id: str = ""
    from_email: str = ""
    from_name: str = ""
    to: list[str] = field(default_factory=list)
    cc: list[str] = field(default_factory=list)
    subject: str = ""
    body: str = ""
    received_at: str = ""
    mailbox_name: str = ""
    mailbox_address: str = ""
    attachments: list[dict] = field(default_factory=list)
    headers: dict = field(default_factory=dict)
    handoff: Any = None            # tools.handoff.Handoff when fed by the router
    route: dict = field(default_factory=dict)

    @property
    def id(self) -> str:
        """A stable short id from the Message-ID: the same in both intake modes.

        Used for fixture answers (mock provider) and parked prompt names (interactive).
        """
        local = self.message_id.strip().strip("<>").split("@", 1)[0]
        clean = re.sub(r"[^A-Za-z0-9_-]+", "-", local).strip("-")[:48]
        return clean or self.dedup_key

    @property
    def text(self) -> str:
        return f"{self.subject}\n{self.body}".strip()

    def payload(self) -> dict:
        """What is stored on the email item. Identical for both intake modes."""
        return {"message_id_header": self.message_id, "in_reply_to": self.in_reply_to,
                "references": self.references, "thread_id": self.thread_id or self.message_id,
                "from_email": self.from_email, "from": self.from_email,
                "from_name": self.from_name, "to": self.to, "cc": self.cc,
                "subject": self.subject, "body": self.body, "received_at": self.received_at,
                "mailbox": {"name": self.mailbox_name, "address": self.mailbox_address},
                "attachments": self.attachments, "headers": self.headers}


def from_handoff(h: hand.Handoff) -> Inbound:
    em, box = h.email, (h.data.get("mailbox") or {})
    return Inbound(
        dedup_key=h.dedup_key, message_id=em.get("message_id_header", ""),
        in_reply_to=em.get("in_reply_to", ""), references=em.get("references", ""),
        thread_id=em.get("thread_id", ""), from_email=em.get("from_email", ""),
        from_name=em.get("from_name", ""), to=list(em.get("to") or []),
        cc=list(em.get("cc") or []), subject=em.get("subject", ""),
        body=em.get("body_text", ""), received_at=em.get("received_at", ""),
        mailbox_name=box.get("name", ""), mailbox_address=box.get("address", ""),
        attachments=list(em.get("attachments") or []),
        headers={}, handoff=h, route=dict(h.route))


# --------------------------------------------------------------------------
# storage helpers
# --------------------------------------------------------------------------
def ref_number(req_id: str) -> int:
    return int(req_id.split("-")[-1])


def get_request(store: Store, req_id: str) -> dict | None:
    row = store.db.execute("SELECT * FROM requests WHERE id=?", (req_id,)).fetchone()
    return dict(row) if row else None


def request_for_item(store: Store, item_id: str) -> dict | None:
    row = store.db.execute("SELECT * FROM requests WHERE item_id=?", (item_id,)).fetchone()
    return dict(row) if row else None


def set_request(ctx: Ctx, req_id: str, **fields: Any) -> None:
    if not fields:
        return
    cols = ", ".join(f"{sql_name(k)}=?" for k in fields)
    ctx.store.db.execute(f"UPDATE requests SET {cols}, updated_at=? WHERE id=?",
                         [*fields.values(), utcnow(), req_id])


def add_message(ctx: Ctx, req_id: str, item_id: str, role: str, direction: str, kind: str,
                message_id: str = "") -> None:
    ctx.store.db.execute(
        "INSERT INTO request_messages (request_id, item_id, role, direction, kind, "
        "message_id, at) VALUES (?,?,?,?,?,?,?)",
        (req_id, item_id, role, direction, kind, message_id, utcnow()))


def tried_keys(req: dict) -> list[str]:
    try:
        return list(json.loads(req.get("tried_keys") or "[]"))
    except ValueError:
        return []


def cache_get(item: Item, key: str) -> Any:
    return (item.payload or {}).get(key)


def cache_put(ctx: Ctx, item: Item, key: str, value: Any) -> Item:
    fresh = ctx.store.get_item(item.id) or item
    return ctx.store.set_fields(item.id, payload={**(fresh.payload or {}), key: value}) or fresh


def llm_stage(ctx: Ctx, item: Item, cache_key: str, task: str, fixture_id: str,
              data: dict, **vars: Any) -> tuple[Item, dict]:
    """Run one model task once per item and cache the answer on the item."""
    cached = cache_get(item, cache_key)
    if cached:
        return item, cached
    prompt = build_prompt(task, settings=ctx.settings, item=data, fixture_id=fixture_id,
                          today=ctx.now.date().isoformat(), **vars)
    schema = json.loads((REPO_ROOT / "prompts" / "schemas" / f"{task}.json").read_text("utf-8"))
    result = complete(task, prompt, schema, settings=ctx.settings, provider=ctx.llm_provider,
                      store=ctx.store, item_id=item.id, fixture_id=fixture_id)
    answer = result.data or {}
    return cache_put(ctx, item, cache_key, answer), answer


def reply_language(ctx: Ctx, text: str) -> tuple[str, str]:
    """(language to write in, reason or ""). Staff must be able to read what they approve."""
    langs = ctx.settings.hotel.languages
    guess = detect_language(text, settings=ctx.settings).lang
    if guess in langs:
        return guess, ""
    return ctx.settings.hotel.default_language, f"guest wrote in {guess}, not in hotel.languages"


def with_ref(subject: str, ref: str) -> str:
    """Every subject ends with [R-0007] so a reply can be matched even without headers."""
    return subject if f"[{ref}]" in subject else f"{subject.strip()} [{ref}]"


def make_draft(role: str, stage: str, to: str, subject: str, body: str, language: str,
               ref: str, mailbox: str, in_reply_to: str = "", cc: list[str] | None = None) -> dict:
    return {"role": role, "stage": stage, "to": to, "cc": list(cc or []),
            "subject": with_ref(subject, ref), "body": body.strip(), "language": language,
            "mailbox": mailbox, "in_reply_to": in_reply_to, "request_ref": ref}


def draft_item(ctx: Ctx, req_id: str, email_item: Item, kind: str, stage: str, draft: dict,
               *, status: str = "pending_review", held: str = "", after: str = "",
               error: str = "") -> Item:
    """Create (once) one reviewable draft item and move it out of `new`.

    `held` keeps it in `new`, which the review queue does not list, until a guest
    yes releases it. `after` names the item that must be SENT first.
    """
    unique = f"{req_id}:{kind}:{stage}"
    payload = {"request_id": req_id, "role": draft.get("role", ""), "stage": stage,
               "subject": draft.get("subject", ""), "to": draft.get("to", ""),
               "from_email": draft.get("to", ""), "_email_item": email_item.id}
    if held:
        payload["_held"] = held
    if after:
        payload["_after"] = after
    item, created = ctx.store.upsert_unique(kind, unique, payload, source="concierge")
    if created or item.draft is None:
        ctx.store.set_fields(item.id, draft=draft, intent=stage, error=error or None)
    item = ctx.store.get_item(item.id) or item
    if not held and item.review_status == "new":
        item = ctx.store.transition(item.id, status, actor="agent", detail={"stage": stage})
    return item


# --------------------------------------------------------------------------
# finding the request a reply belongs to
# --------------------------------------------------------------------------
TAG_RE = re.compile(r"\[(R-\d{4,})\]")


def find_request(ctx: Ctx, inb: Inbound, *, allow_sender: bool) -> tuple[dict | None, str]:
    """The request an email belongs to. Strongest signal first.

    1. a `[R-0007]` tag in the subject or body; 2. an In-Reply-To / References id we
    recorded; 3. a provider address with exactly one open request; 4. (only when the
    caller already knows it is a reply) the guest address with exactly one open request.
    Two candidates and no tag: no match, a person decides.
    """
    store = ctx.store
    tag = TAG_RE.search(inb.text)
    if tag and (req := get_request(store, tag.group(1))):
        return req, f"tag [{req['id']}]"
    for ref in re.split(r"\s+", f"{inb.in_reply_to} {inb.references}".strip()):
        if ref:
            row = store.db.execute("SELECT request_id FROM request_messages WHERE message_id=?",
                                   (ref,)).fetchone()
            if row and (req := get_request(store, row["request_id"])):
                return req, "In-Reply-To"
    sender = inb.from_email.lower()
    provider = ctx.provider_by_email(sender)
    if provider is not None:
        rows = store.db.execute(
            "SELECT id FROM requests WHERE provider_key=? AND status='awaiting_provider'",
            (provider.key,)).fetchall()
        if len(rows) == 1:
            return get_request(store, rows[0]["id"]), f"open request at {provider.name}"
        return None, "ambiguous" if rows else ""
    if allow_sender:
        marks = ",".join("?" * len(OPEN_STATES))
        rows = store.db.execute(
            f"SELECT id FROM requests WHERE lower(guest_email)=? AND status IN ({marks})",
            (sender, *OPEN_STATES)).fetchall()
        if len(rows) == 1:
            return get_request(store, rows[0]["id"]), "the guest's one open request"
        return None, "ambiguous" if rows else ""
    return None, ""


# --------------------------------------------------------------------------
# finishing: handoff result and the item states
# --------------------------------------------------------------------------
def finish_handoff(ctx: Ctx, inb: Inbound, outcome: str, summary: str,
                   primary: Item | None = None) -> None:
    if inb.handoff is None or ctx.dry:
        return
    hand.finish(inb.handoff, {"outcome": outcome, "by": SLUG,
                              "item_id": primary.id if primary else "",
                              "review_status": primary.review_status if primary else "",
                              "summary": summary}, ctx.settings)


def skip_item(ctx: Ctx, item: Item, inb: Inbound, reason: str, *, hand_outcome: str = "skipped") -> Item:
    ctx.store.set_fields(item.id, error=None, payload={**(item.payload or {}), "_skip_reason": reason})
    out = ctx.store.transition(item.id, "skipped", actor="agent", detail={"reason": reason})
    log.info("skipped", item_id=item.id, reason=reason)
    finish_handoff(ctx, inb, hand_outcome, reason, out)
    return out


def to_human(ctx: Ctx, item: Item, inb: Inbound, reasons: list[str], *, req_id: str = "",
             draft: dict | None = None) -> Item:
    """Park the email item as needs_human with the reasons written down."""
    fields: dict[str, Any] = {"error": "; ".join(reasons)[:500]}
    fresh = ctx.store.get_item(item.id) or item
    fields["payload"] = {**(fresh.payload or {}), "_reasons": reasons, "_primary": item.id,
                         **({"_request": req_id} if req_id else {})}
    if draft:
        fields["draft"] = draft
    ctx.store.set_fields(item.id, **fields)
    out = ctx.store.transition(item.id, "needs_human", actor="agent", detail={"reasons": reasons})
    log.info("needs_human", item_id=item.id, reasons=reasons)
    finish_handoff(ctx, inb, "needs_human", "; ".join(reasons), out)
    return out


# --------------------------------------------------------------------------
# the entry point
# --------------------------------------------------------------------------
def process_inbound(ctx: Ctx, inb: Inbound, *, intake: str = "imap") -> tuple[Item, bool]:
    """One email in, drafts out. Returns (email item, did_work).

    Idempotent: an email item already past `new` is left alone. A handoff file for
    an email we already hold is closed as skipped (the same `dedup_key`).
    """
    store = ctx.store
    meta = {"_intake": intake}
    if inb.handoff is not None:
        meta["_handoff"] = {"id": inb.handoff.handoff_id, "code": CODE}
    item = store.upsert_item("email", inb.dedup_key, kind="email", payload={**inb.payload(), **meta})
    if item.review_status != "new":
        if inb.handoff is not None and not ctx.dry:
            finish_handoff(ctx, inb, "skipped", f"already handled as item {item.id}", item)
        return item, False
    try:
        return _process(ctx, item, inb), True
    except LLMSchemaError as exc:
        store.set_fields(item.id, error=str(exc)[:500])
        return to_human(ctx, item, inb, [f"the model answer did not fit the schema: "
                                         f"{str(exc).splitlines()[0][:120]}"]), True


def _gate(ctx: Ctx, item: Item, inb: Inbound) -> tuple[Item, dict]:
    data = {"mailbox": inb.mailbox_name, "from": inb.from_email, "subject": inb.subject,
            "body": inb.body[:3000]}
    return llm_stage(ctx, item, "_gate", "gate", inb.id, data)


def _process(ctx: Ctx, item: Item, inb: Inbound) -> Item:
    from tools import arrange_replies  # local: the two flows share this module

    reasons: list[str] = []
    intent = ""
    request, how = find_request(ctx, inb, allow_sender=False)
    if inb.handoff is not None:
        intent = str(inb.route.get("intent", ""))
        if intent and intent not in MY_INTENTS:
            if not ctx.dry:
                hand.return_to_router(inb.handoff, f"not a concierge intent: {intent}", ctx.settings)
            ctx.store.set_fields(item.id, payload={**(item.payload or {}), "_skip_reason": "returned"})
            return ctx.store.transition(item.id, "skipped", actor="agent",
                                        detail={"reason": f"returned to router: {intent}"})
        if inb.route.get("needs_person"):
            reasons += [str(r) for r in inb.route.get("reasons") or []] or ["the router asked for a person"]
    else:
        if request is None:
            item, gate = _gate(ctx, item, inb)
            need = float(ctx.settings.agent_get("intake.gate_confidence", 0.80))
            if not gate.get("is_mine") or float(gate.get("confidence", 0)) < need:
                return skip_item(ctx, item, inb, "gate: not a concierge request "
                                 f"({'; '.join(gate.get('reasons') or []) or gate.get('intent')})")
            intent = str(gate.get("intent", ""))
            if gate.get("needs_person"):
                reasons += [str(r) for r in gate.get("reasons") or []] or ["the gate asked for a person"]
        if not hand.claim_email(inb.dedup_key, SLUG, hand.handoff_id_for(inb.dedup_key), ctx.settings):
            owner = hand.claim_owner(inb.dedup_key, ctx.settings)
            return skip_item(ctx, item, inb, f"claimed by {owner}")
    if request is None and intent in REPLY_INTENTS:
        request, how = find_request(ctx, inb, allow_sender=True)
    if request is not None:
        return arrange_replies.process_reply(ctx, item, inb, request, how, reasons)
    if intent in REPLY_INTENTS or ctx.provider_by_email(inb.from_email):
        return to_human(ctx, item, inb, reasons + ["a reply that matches no open request "
                        f"({how or 'no tag, thread or sender match'})"])
    return process_new(ctx, item, inb, reasons)


# --------------------------------------------------------------------------
# a new request
# --------------------------------------------------------------------------
@dataclass
class Plan:
    """What the rules decided, in one place, with the reasons."""

    category: str = "other"
    parsed: eng.ParsedRequest = field(default_factory=eng.ParsedRequest)
    reservation: Any = None
    provider: eng.Provider | None = None
    estimate: eng.Estimate | None = None
    when: Any = None
    clock: str = ""
    hold: bool = False
    language: str = "en"
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)   # one log line per decision

    def log_lines(self) -> str:
        return " | ".join(self.notes)


def request_facts(ctx: Ctx, inb: Inbound, plan: Plan, ex: dict) -> dict:
    """The facts every reply prompt gets. The model reads them; it decides nothing."""
    p = plan.parsed
    return {
        "guest": {"name": inb.from_name, "email": inb.from_email, "language": plan.language},
        "request": {"category": plan.category, "summary": ex.get("summary", ""),
                    "items": ex.get("items") or [], "guest_own_words": inb.body[:600],
                    "date": plan.when.isoformat() if plan.when else "",
                    "time": plan.clock, "pickup": ex.get("pickup", ""),
                    "dropoff": ex.get("dropoff", ""), "party": p.party,
                    "party_note": p.party_source, "child_seats": p.child_seats,
                    "flight": p.flight, "arrival_time": p.arrival_time, "dietary": p.dietary,
                    "timing": p.timing},
        "provider": ({"name": plan.provider.name, "email": plan.provider.email,
                      "language": plan.provider.language} if plan.provider else None),
        "estimate_text": plan.estimate.line if plan.estimate else "",
        "estimate_total": plan.estimate.total if plan.estimate else None,
        "currency": ctx.currency,
        "hold_for_guest": plan.hold,
        "reservation": ({"id": plan.reservation.id, "check_in": plan.reservation.check_in,
                         "check_out": plan.reservation.check_out}
                        if plan.reservation else None),
    }


def process_new(ctx: Ctx, item: Item, inb: Inbound, reasons: list[str]) -> Item:
    cfg, store = ctx.cfg, ctx.store
    plan = Plan(reasons=list(reasons))
    today = ctx.now.date()
    text = inb.text

    plan.parsed = eng.parse_request(text, int(ctx.num("default_party", 2)))
    lookahead = int(ctx.num("lookahead_days", 60))
    reservations = ctx.pms.list_reservations(today.isoformat(),
                                             (today + timedelta(days=lookahead)).isoformat())
    plan.reservation, how = eng.link_booking(reservations, inb.from_email, text, today, lookahead)
    plan.notes.append(f"booking: {how}")

    item, ex = llm_stage(ctx, item, "_extract", "extract", inb.id,
                         {"from": inb.from_email, "subject": inb.subject, "body": inb.body[:3000],
                          "parsed_by_rules": {"party": plan.parsed.party,
                                              "flight": plan.parsed.flight}},
                         mode="request")
    plan.category = "transfer" if plan.parsed.flight else (ex.get("category") or "other")
    if plan.parsed.flight:
        plan.notes.append(f"category: transfer (flight {plan.parsed.flight} found by rule)")
    else:
        plan.notes.append(f"category: {plan.category} (model)")
    if float(ex.get("confidence", 0)) < float(ctx.settings.agent_get("confidence_threshold", 0.6)):
        plan.reasons.append(f"low confidence ({ex.get('confidence')}) reading the request")
    words = eng.find_escalate_words(text, cfg.get("escalate_words") or [])
    if words:
        plan.reasons.append(f"medical, mobility or safety words: {', '.join(words)}")
    plan.language, why = reply_language(ctx, text)
    if why:
        plan.reasons.append(why)

    tables_ok = bool(cfg.get("tables_without_stay", True)) and plan.category == "table"
    if plan.reservation is None and not tables_ok:
        plan.reasons.append("no upcoming stay found for this sender")
    stay = ((plan.reservation.check_in, plan.reservation.check_out) if plan.reservation else None)
    plan.when, when_how = eng.resolve_date(ex.get("date", ""), plan.parsed, stay, today)
    plan.clock = ex.get("time") or plan.parsed.clock
    plan.notes.append(f"date: {plan.when or 'unknown'} ({when_how}), time {plan.clock or 'unknown'}")

    if plan.category == "stay_note":
        plan.notes.append("provider: none needed for a stay note")
    else:
        plan.provider, why = eng.match_provider(ctx.providers, plan.category, text)
        if plan.provider is None:
            what = ", ".join(ex.get("items") or []) or plan.category
            plan.reasons.append(f"no approved provider for: {what}")
        else:
            plan.notes.append(f"provider: {plan.provider.key} {why}")
    return _decide_and_persist(ctx, item, inb, plan, ex)


def _apply_provider_rules(ctx: Ctx, plan: Plan) -> None:
    """Estimate, lead time and the spend limit for the chosen provider."""
    prov = plan.provider
    plan.estimate = eng.estimate_for(prov, plan.parsed.party, plan.parsed.child_seats,
                                     ctx.num("child_seat_fee", 15), ctx.currency)
    plan.notes.append(f"estimate: {plan.estimate.line} ({prov.unit})")
    ok, hours = eng.lead_time_ok(prov, plan.when, plan.clock, ctx.now)
    if not ok:
        plan.reasons.append(f"too close to arrange by email: {prov.name} needs "
                            f"{prov.lead_time_hours:g} h, the request is in {hours:g} h")
    limit = ctx.num("guest_confirm_above", 500)
    plan.hold = eng.budget_hold(plan.estimate.total, limit)
    if plan.hold:
        plan.notes.append(f"budget: {eng.money(plan.estimate.total, ctx.currency)} is over "
                          f"{eng.money(limit, ctx.currency)}, the guest says yes first")


def _decide_and_persist(ctx: Ctx, item: Item, inb: Inbound, plan: Plan, ex: dict) -> Item:
    if plan.provider is not None:
        _apply_provider_rules(ctx, plan)
    log.info("decision", item_id=item.id, summary=plan.log_lines(), reasons=plan.reasons)
    if plan.reasons:
        stage = "escalation"
    elif plan.category == "stay_note":
        stage = "stay_note"
    else:
        stage = "request"
    item, reply = llm_stage(ctx, item, f"_reply_{stage}", "reply", f"{inb.id}-{stage}",
                            {"stage": stage, **request_facts(ctx, inb, plan, ex)}, stage=stage)
    ref, req = reserve_request(ctx, item, inb, plan, ex)
    add_message(ctx, ref, item.id, "guest", "in", "request", inb.message_id)
    box = inb.mailbox_name or ctx.mailbox_default
    guest_to = inb.from_email

    if plan.reasons:
        draft = make_draft("guest", "escalation", guest_to, (reply.get("guest") or {}).get("subject")
                           or f"Re: {inb.subject}", (reply.get("guest") or {}).get("body_md", ""),
                           plan.language, ref, box, inb.message_id)
        set_request(ctx, ref, status="escalated")
        return to_human(ctx, item, inb, plan.reasons, req_id=ref, draft=draft)

    guest = reply.get("guest") or {}
    guest_draft = make_draft("guest", stage, guest_to, guest.get("subject") or f"Re: {inb.subject}",
                             guest.get("body_md", ""), plan.language, ref, box, inb.message_id)
    flagged = eng.promise_check(guest_draft["body"])
    g_status, g_error = ("needs_human", "draft promises before the provider confirmed: "
                         + "; ".join(flagged)) if flagged else ("pending_review", "")
    g_item = draft_item(ctx, req_id=ref, email_item=item, kind="guest_reply", stage=stage,
                        draft=guest_draft, status=g_status, error=g_error)
    children = [g_item]
    if plan.provider is not None:
        prov = reply.get("provider") or {}
        p_draft = make_draft("provider", stage, plan.provider.email,
                             prov.get("subject") or f"Request for {inb.from_name or inb.from_email}",
                             prov.get("body_md", ""), plan.provider.language, ref, box)
        children.append(draft_item(
            ctx, req_id=ref, email_item=item, kind="provider_request", stage="request",
            draft=p_draft, held="awaiting the guest's yes" if plan.hold else ""))
    if plan.category in ("stay_note", "room_setup") and plan.reservation is not None:
        note = "[Pre-arrival] " + (ex.get("summary") or inb.subject)[:300]
        n_draft = {"role": "hotel", "stage": "note", "action": "add_note", "to": "", "mailbox": "",
                   "reservation_id": plan.reservation.id, "subject": f"PMS note for {plan.reservation.id}",
                   "body": note, "language": "en", "request_ref": ref}
        children.append(draft_item(ctx, req_id=ref, email_item=item, kind="stay_note",
                                   stage="note", draft=n_draft))
    status = ("awaiting_guest" if plan.hold else "new" if plan.provider is None else "awaiting_provider")
    set_request(ctx, ref, status=status, tried_keys=json.dumps([plan.provider.key] if plan.provider else []))
    fresh = ctx.store.get_item(item.id) or item
    ctx.store.set_fields(item.id, payload={**(fresh.payload or {}), "_request": ref,
                                           "_primary": g_item.id, "_children": [c.id for c in children],
                                           "_decision": short_decision(ctx, plan),
                                           "_decision_log": plan.log_lines()})
    out = ctx.store.transition(item.id, "dispatched", actor="agent",
                               detail={"request": ref, "children": [c.id for c in children]})
    summary = (f"{ref} {plan.category}: "
               + (f"request to {plan.provider.name} ({about(plan.estimate)}) and guest reply drafted"
                  if plan.provider else "guest reply and PMS note drafted"))
    finish_handoff(ctx, inb, "drafted", summary, ctx.store.get_item(g_item.id))
    log.info("drafted", item_id=item.id, request=ref, children=[c.id for c in children])
    return out


def about(estimate: eng.Estimate) -> str:
    """"about $100", or "no charge to book" when there is nothing to estimate."""
    return estimate.line if estimate.total == 0 else f"about {estimate.line}"


def short_decision(ctx: Ctx, plan: Plan) -> str:
    if plan.provider is None:
        return f"{plan.category}: guest reply and PMS note drafted"
    held = ", held for the guest's yes" if plan.hold else ""
    return f"{plan.category} -> {plan.provider.name}, {about(plan.estimate)}{held}"


def reserve_request(ctx: Ctx, item: Item, inb: Inbound, plan: Plan, ex: dict) -> tuple[str, dict]:
    """The request row for this email item. Resumes after a crash: same row, same number.

    The sequence number is taken only here, AFTER the last model call has answered.
    """
    existing = request_for_item(ctx.store, item.id)
    if existing:
        return existing["id"], existing
    seq = ctx.store.next_sequence("request")
    ref = f"R-{seq:04d}"
    res = plan.reservation
    now = utcnow()
    ctx.store.db.execute(
        "INSERT INTO requests (id, item_id, reservation_id, guest_email, guest_name, category, "
        "details, party, child_seats, when_text, date, time, flight, provider_key, estimate, "
        "currency, status, mailbox, language, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ref, item.id, res.id if res else "", inb.from_email.lower(), inb.from_name,
         plan.category, (ex.get("summary") or inb.body[:300]), plan.parsed.party,
         plan.parsed.child_seats, plan.parsed.timing,
         plan.when.isoformat() if plan.when else "", plan.clock, plan.parsed.flight,
         plan.provider.key if plan.provider else "", plan.estimate.total if plan.estimate else 0.0,
         ctx.currency, "new", inb.mailbox_name or ctx.mailbox_default, plan.language, now, now))
    return ref, request_for_item(ctx.store, item.id) or {}


def describe_row(inb: Inbound, item: Item) -> str:
    """One readable line per email for `make run` and `make demo`."""
    payload = item.payload or {}
    ref = payload.get("_request", "") or "-"
    text = (payload.get("_decision") or "; ".join(payload.get("_reasons") or [])
            or payload.get("_skip_reason") or "")
    return f"  {inb.id[:26]:<26} {item.review_status:<11} {ref:<7} {text[:100]}"
