"""The whole loop on the bundled fixtures with provider=mock. No network, no credentials."""

from __future__ import annotations

import json
import shutil
import sys
from datetime import timedelta
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import load_settings, repo_root  # noqa: E402
from core.llm import LLMPendingInteractive  # noqa: E402
from core.review import WriteBlocked, approve, reject  # noqa: E402
from core.store import Store  # noqa: E402

from tools import arrange as A  # noqa: E402
from tools import chase, intake, lifecycle  # noqa: E402
from tools import handoff as hand  # noqa: E402
from tools import run as run_tool  # noqa: E402


@pytest.fixture()
def env(tmp_path):
    settings = load_settings(provider="mock", mode="shadow")
    store = Store(settings, path=tmp_path / "t.db")
    ctx = A.make_ctx(settings, store, provider="mock")
    yield ctx
    store.close()


def run_all(ctx, mode="imap"):
    """Process every sample email in order. Returns {message id: email item}."""
    work, ignored = intake.fetch_imap(ctx, limit=50)
    out = {inb.id: intake.record_ignored(ctx, inb, why) for inb, why in ignored}
    for inb in work:
        out[inb.id] = A.process_inbound(ctx, inb, intake=mode)[0]
    return out


def items_of(ctx, kind, ref=None):
    rows = ctx.store.list_items(kind=kind, limit=500)
    return [i for i in rows if ref is None or (i.payload or {}).get("request_id") == ref]


def test_the_demo_emails_end_in_the_right_places(env):
    items = run_all(env)
    status = {k: v.review_status for k, v in items.items()}
    assert status["c07-auto-reply"] == "skipped"              # prefilter, no model call
    assert status["c12-rate-question"] == "skipped"           # gate said not ours
    for ok in ("c01-transfer", "c02-table", "c05-anniversary", "c09-late-arrival"):
        assert status[ok] == "dispatched", ok
    for human in ("c03-yacht", "c08-wheelchair", "c10-too-close"):
        assert status[human] == "needs_human", human
    assert items["c01-transfer"].payload["_request"] == "R-0001"


def test_trusted_only_no_provider_is_needs_human_with_no_provider_draft(env):
    item = run_all(env)["c03-yacht"]
    assert item.review_status == "needs_human"
    assert "no approved provider for: yacht charter" in item.payload["_reasons"]
    assert items_of(env, "provider_request", "R-0003") == []
    assert item.draft and item.draft["role"] == "guest"       # a suggested holding reply only
    assert A.get_request(env.store, "R-0003")["status"] == "escalated"


def test_transfer_estimate_includes_the_child_seat_and_the_flight_rule_wins(env):
    item = run_all(env)["c01-transfer"]
    assert "$85 per vehicle + 1 x $15 child seat = $100" in item.payload["_decision_log"]
    assert "flight BA 287 found by rule" in item.payload["_decision_log"]
    req = A.get_request(env.store, "R-0001")
    assert (req["category"], req["provider_key"], req["estimate"], req["flight"]) == \
        ("transfer", "city_car", 100.0, "BA 287")
    provider_draft = next(i for i in items_of(env, "provider_request", "R-0001")
                          if i.payload["stage"] == "request").draft
    assert provider_draft["to"] == "dispatch@citycar.example.com"
    assert "BA 287" in provider_draft["body"] and provider_draft["subject"].endswith("[R-0001]")


def test_over_the_limit_the_provider_draft_is_held_until_the_guest_says_yes(env):
    items = run_all(env)
    # run_all already processed c06 (the guest's yes), so replay on a fresh store to look at the hold
    ctx2 = A.make_ctx(env.settings, Store(env.settings, path=env.store.path.with_name("hold.db")), provider="mock")
    work, _ = intake.fetch_imap(ctx2, limit=50)
    for inb in work:
        if inb.id in ("c01-transfer", "c02-table", "c03-yacht", "c05-anniversary"):
            A.process_inbound(ctx2, inb)
    held = [i for i in ctx2.store.list_items(status="new", kind="provider_request") if (i.payload or {}).get("_held")]
    assert [(i.payload["request_id"]) for i in held] == ["R-0004"]
    assert A.get_request(ctx2.store, "R-0004")["status"] == "awaiting_guest"
    guest = [i for i in items_of(ctx2, "guest_reply", "R-0004")][0]
    assert guest.review_status == "pending_review" and "reply yes" in guest.draft["body"]
    # the guest's yes (c06) releases it
    yes = next(i for i in work if i.id == "c06-guest-yes")
    A.process_inbound(ctx2, yes)
    released = ctx2.store.get_item(held[0].id)
    assert released.review_status == "pending_review" and "_held" not in released.payload
    assert A.get_request(ctx2.store, "R-0004")["status"] == "awaiting_provider"
    ctx2.store.close()
    assert items["c06-guest-yes"].review_status == "dispatched"


def test_too_close_to_arrange_by_email_goes_to_a_person(env):
    item = run_all(env)["c10-too-close"]
    assert item.review_status == "needs_human"
    assert "too close to arrange by email" in item.error
    assert items_of(env, "provider_request", "R-0007") == []


def test_medical_and_mobility_words_go_to_a_person_without_a_provider_draft(env):
    item = run_all(env)["c08-wheelchair"]
    assert item.review_status == "needs_human"
    assert any("wheelchair" in r for r in item.payload["_reasons"])
    assert items_of(env, "provider_request", "R-0005") == []


def test_provider_ack_is_ordered_before_the_guest_confirmation(env):
    run_all(env)
    ack = [i for i in items_of(env, "provider_request", "R-0001") if i.payload["stage"] == "ack"][0]
    conf = [i for i in items_of(env, "guest_reply", "R-0001") if i.payload["stage"] == "confirmation"][0]
    assert ack.created_at <= conf.created_at
    assert conf.payload["_after"] == ack.id
    assert lifecycle.ready_to_send(env.store, conf)[0] is False
    env.store.transition(ack.id, "approved", "human")
    env.store.claim_for_send()
    env.store.mark_sent(ack.id, "<m1@example.com>")
    assert lifecycle.ready_to_send(env.store, conf)[0] is True
    assert A.get_request(env.store, "R-0001")["status"] == "confirmed"


def test_confirmation_uses_only_what_the_provider_stated(env):
    run_all(env)
    conf = [i for i in items_of(env, "guest_reply", "R-0001") if i.payload["stage"] == "confirmation"][0]
    assert "14:30" in conf.draft["body"] and "$100" in conf.draft["body"]
    assert conf.review_status == "pending_review"


def test_a_decline_goes_to_the_next_approved_provider_in_the_category(env):
    run_all(env)
    req = A.get_request(env.store, "R-0002")
    assert req["provider_key"] == "harbor_grill" and json.loads(req["tried_keys"]) == ["marlow_room"]
    redirect = [i for i in items_of(env, "provider_request", "R-0002") if i.payload["stage"] == "redirect1"][0]
    assert redirect.draft["to"] == "bookings@harborgrill.example.com"
    assert req["status"] == "awaiting_provider"


def test_stay_note_proposes_a_guarded_pms_note_linked_by_reference(env):
    run_all(env)
    note = items_of(env, "stay_note", "R-0006")[0]
    assert note.draft["reservation_id"] == "res_1005" and note.draft["body"].startswith("[Pre-arrival]")
    assert items_of(env, "provider_request", "R-0006") == []         # a note needs no provider
    with pytest.raises(WriteBlocked):                                 # shadow blocks the PMS write
        lifecycle.deliver(env.settings, env.store, env.store.get_item(note.id))
    env.settings.mode = "live"
    approve(env.store, note.id)
    claimed = env.store.claim_for_send()[0]
    lifecycle.deliver(env.settings, env.store, claimed)
    log = (repo_root() / "data" / "exports" / "pms_writes.csv").read_text()
    assert "[Pre-arrival]" in log and "res_1005" in log


def test_shadow_nothing_is_sent_even_when_approved(env):
    run_all(env)
    guest = items_of(env, "guest_reply", "R-0001")[0]
    approve(env.store, guest.id)
    claimed = env.store.claim_for_send()[0]
    with pytest.raises(WriteBlocked):
        lifecycle.deliver(env.settings, env.store, claimed)
    assert not (repo_root() / "data" / "exports" / "sent_email.jsonl").exists()


def test_rerun_does_not_duplicate_anything(env):
    run_all(env)
    before = (len(env.store.list_items(limit=500)), env.store.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0])
    work, ignored = intake.fetch_imap(env, limit=50)
    assert work == [] and ignored == []
    assert (len(env.store.list_items(limit=500)), env.store.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0]) == before


def test_chase_after_24_hours_at_most_two_then_a_person(env):
    run_all(env)
    first = [i for i in items_of(env, "provider_request", "R-0002") if i.payload["stage"] == "redirect1"][0]
    approve(env.store, first.id)
    lifecycle.on_decision(env.settings, env.store, first.id, "approved")      # shadow: task opens at approval
    assert chase.chase_pass(env)["drafted"] == 0                              # not due yet
    day = lambda h: A.Ctx(**{**env.__dict__, "now": env.now + timedelta(hours=h)})
    assert chase.chase_pass(day(25))["drafted"] == 1
    c1 = [i for i in items_of(env, "provider_request", "R-0002") if i.payload["stage"] == "chase1"][0]
    assert chase.chase_pass(day(26))["drafted"] == 0                          # nothing due a day later... 
    assert chase.chase_pass(day(52))["drafted"] == 0                          # ...and chase1 still waits for a person
    reject(env.store, c1.id, "send it later")
    assert chase.chase_pass(day(52))["drafted"] == 1
    c2 = [i for i in items_of(env, "provider_request", "R-0002") if i.payload["stage"] == "chase2"][0]
    reject(env.store, c2.id, "no")
    result = chase.chase_pass(day(80))
    assert result["drafted"] == 0 and result["escalated"] == 1
    escalation = items_of(env, "escalation")[0]
    assert escalation.review_status == "needs_human" and "did not answer after 2 chases" in escalation.error
    assert A.get_request(env.store, "R-0002")["status"] == "escalated"


def test_a_provider_answer_closes_the_chase(env):
    run_all(env)
    ack_req = [i for i in items_of(env, "provider_request", "R-0001") if i.payload["stage"] == "request"][0]
    approve(env.store, ack_req.id)
    lifecycle.on_decision(env.settings, env.store, ack_req.id, "approved")
    # c04 already confirmed R-0001 in run_all, which closed any task; nothing is left to chase
    later = A.Ctx(**{**env.__dict__, "now": env.now + timedelta(hours=30)})
    assert chase.chase_pass(later)["drafted"] == 0


def test_money_follows_the_hotel_currency(tmp_path):
    settings = load_settings(provider="mock", mode="shadow")
    settings.hotel.currency = "GBP"
    store = Store(settings, path=tmp_path / "gbp.db")
    ctx = A.make_ctx(settings, store, provider="mock")
    run_all(ctx)
    logs = [i.payload["_decision_log"] for i in store.list_items(kind="email", limit=50)
            if (i.payload or {}).get("_request") == "R-0001" and "_decision_log" in i.payload]
    assert "\u00a385 per vehicle + 1 x \u00a315 child seat = \u00a3100" in logs[0]
    store.close()


def test_every_pause_resumes_at_the_missing_stage_and_burns_no_number(tmp_path):
    settings = load_settings(provider="interactive", mode="shadow")
    store = Store(settings, path=tmp_path / "i.db")
    ctx = A.make_ctx(settings, store, provider="interactive")
    work, _ = intake.fetch_imap(ctx, limit=50)
    inb = next(i for i in work if i.id == "c01-transfer")
    pauses = []
    for _ in range(6):
        try:
            item, _ = A.process_inbound(ctx, inb)
            break
        except LLMPendingInteractive as exc:
            pauses.append(exc.pending_id)
            task, _, rest = exc.pending_id.partition("-")
            expected = (REPO_ROOT / "fixtures" / "expected" / task / f"{rest}.json").read_text()
            exc.answer_path.write_text(expected)
            if len(pauses) == 3:                                   # parked at `reply`: nothing reserved yet
                assert store.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
                assert store.db.execute("SELECT value FROM sequences WHERE name='request'").fetchone() is None
                cached = store.get_by_external("email", inb.dedup_key).payload
                assert "_gate" in cached and "_extract" in cached
    assert pauses == ["gate-c01-transfer", "extract-c01-transfer", "reply-c01-transfer-request"][:len(pauses)]
    assert item.review_status == "dispatched" and item.payload["_request"] == "R-0001"
    assert len(items_of(ctx, "guest_reply")) == 1
    store.close()


def test_dry_run_keeps_nothing_and_can_run_twice(monkeypatch):
    for _ in range(2):
        assert run_tool.main(["--once", "--dry-run", "--provider", "mock"]) == 0
    db = repo_root() / "data" / "agent.db"
    assert not db.exists() or Store(load_settings(), path=db).counts() == {}


def test_handoff_and_imap_produce_the_same_item_for_the_same_email(tmp_path):
    root = tmp_path / "inbox-handoff"
    shutil.copytree(REPO_ROOT / "fixtures" / "handoff", root)
    results = {}
    for mode in ("imap", "handoff"):
        settings = load_settings(provider="mock", mode="shadow")
        settings.agent["handoff"] = {**(settings.agent.get("handoff") or {}), "dir": str(root)}
        store = Store(settings, path=tmp_path / f"{mode}.db")
        ctx = A.make_ctx(settings, store, provider="mock")
        if mode == "imap":
            work, _ = intake.fetch_imap(ctx, limit=50)
            inb = next(i for i in work if i.id == "c01-transfer")
        else:
            work = intake.fetch_handoff(ctx, limit=10)
            inb = next(i for i in work if i.id == "c01-transfer")
        item, _ = A.process_inbound(ctx, inb, intake=mode)
        guest = [i for i in items_of(ctx, "guest_reply")][0]
        provider = [i for i in items_of(ctx, "provider_request")][0]
        results[mode] = {
            "external_id": item.external_id, "source": item.source, "status": item.review_status,
            "payload": {k: v for k, v in item.payload.items() if not k.startswith("_")},
            "guest": guest.draft, "provider": provider.draft,
            "request": {k: v for k, v in A.get_request(store, "R-0001").items() if k not in ("created_at", "updated_at", "item_id")}}
        store.close()
    assert results["imap"] == results["handoff"]
    done = list((root / "done" / "concierge").glob("*/*.json"))
    assert len(done) == 1 and json.loads(done[0].read_text())["result"]["outcome"] == "drafted"


def test_handoff_done_file_follows_the_review_decision(tmp_path):
    root = tmp_path / "inbox-handoff"
    shutil.copytree(REPO_ROOT / "fixtures" / "handoff", root)
    settings = load_settings(provider="mock", mode="shadow")
    settings.agent["handoff"] = {**(settings.agent.get("handoff") or {}), "dir": str(root)}
    store = Store(settings, path=tmp_path / "h.db")
    ctx = A.make_ctx(settings, store, provider="mock")
    for inb in intake.fetch_handoff(ctx, limit=10):
        A.process_inbound(ctx, inb, intake="handoff")
    needs = [i for i in store.list_items(kind="email", limit=10) if i.review_status == "needs_human"]
    assert len(needs) == 1                                      # the wheelchair email, flagged by the router
    reject(store, needs[0].id, "I will call them")
    lifecycle.on_decision(settings, store, needs[0].id, "rejected")
    data = json.loads(hand._done_path(root, "concierge", needs[0].payload["_handoff"]["id"]).read_text())
    assert data["result"]["outcome"] == "skipped" and data["result"]["review_status"] == "rejected"
    store.close()


def test_a_claim_held_by_another_owner_stops_the_standalone_agent(env):
    root = repo_root() / "data" / "claims-test"
    env.settings.agent["handoff"] = {"dir": str(root)}
    (root / "claims").mkdir(parents=True)
    (root / "CONTRACT").write_text("inbox-handoff/1\n")
    work, _ = intake.fetch_imap(env, limit=50)
    inb = next(i for i in work if i.id == "c01-transfer")
    hand.claim_email(inb.dedup_key, "inbox-router-ai", "ho_x_1", env.settings)
    item, _ = A.process_inbound(env, inb)
    assert item.review_status == "skipped" and "claimed by inbox-router-ai" in item.payload["_skip_reason"]
