"""Interactive pauses on every model call, language rule, stale and revive, handoff release."""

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

from core.config import load_settings  # noqa: E402
from core.llm import LLMPendingInteractive  # noqa: E402
from core.review import approve, stale_backlog  # noqa: E402
from core.store import Store  # noqa: E402

from tools import arrange as A  # noqa: E402
from tools import chase, intake, lifecycle  # noqa: E402
from tools import handoff as hand  # noqa: E402


def answer_from_fixture(exc: LLMPendingInteractive) -> None:
    task, _, rest = exc.pending_id.partition("-")
    exc.answer_path.write_text((REPO_ROOT / "fixtures" / "expected" / task / f"{rest}.json").read_text())


def drive(step, limit=8):
    """Call `step()` until it stops pausing, answering each prompt from the fixtures."""
    pauses = []
    for _ in range(limit):
        try:
            return step(), pauses
        except LLMPendingInteractive as exc:
            pauses.append(exc.pending_id)
            answer_from_fixture(exc)
    raise AssertionError(f"still pausing: {pauses}")


@pytest.fixture()
def built(tmp_path):
    """Requests built with the mock provider, ready to be driven through `interactive`."""
    settings = load_settings(provider="mock", mode="shadow")
    store = Store(settings, path=tmp_path / "r.db")
    ctx = A.make_ctx(settings, store, provider="mock")
    work, _ = intake.fetch_imap(ctx, limit=50)
    by_id = {i.id: i for i in work}
    for name in ("c01-transfer", "c02-table"):
        A.process_inbound(ctx, by_id[name])
    ctx.llm_provider = "interactive"
    yield ctx, by_id
    store.close()


def test_a_provider_reply_pauses_at_extract_then_reply_and_resumes_once(built):
    ctx, by_id = built
    (item, did), pauses = drive(lambda: A.process_inbound(ctx, by_id["c04-car-confirms"]))
    assert pauses == ["extract-c04-car-confirms", "reply-c04-car-confirms-confirmation"]
    assert item.review_status == "dispatched" and did
    kinds = sorted((i.kind, i.payload["stage"]) for i in ctx.store.list_items(limit=500)
                   if (i.payload or {}).get("request_id") == "R-0001" and i.payload.get("stage") in ("ack", "confirmation"))
    assert kinds == [("guest_reply", "confirmation"), ("provider_request", "ack")]


def test_a_chase_pauses_at_reply_and_resumes(built):
    ctx, _ = built
    first = next(i for i in ctx.store.list_items(kind="provider_request", limit=50)
                 if i.payload["request_id"] == "R-0002")
    approve(ctx.store, first.id)
    lifecycle.on_decision(ctx.settings, ctx.store, first.id, "approved")
    later = A.Ctx(**{**ctx.__dict__, "now": ctx.now + timedelta(hours=25)})
    result, pauses = drive(lambda: chase.chase_pass(later))
    assert pauses == ["reply-R-0002-chase1"] and result["drafted"] == 1


def test_a_guest_language_outside_hotel_languages_is_flagged_and_drafted_in_the_default(built):
    ctx, _ = built
    lang, why = A.reply_language(ctx, "Guten Tag, wir moechten ein Auto vom Flughafen und einen Tisch fuer vier.")
    assert lang == "en" and why == "guest wrote in de, not in hotel.languages"
    assert A.reply_language(ctx, "Hola, queremos un coche desde el aeropuerto para el viernes.")[0] == "es"
    assert A.reply_language(ctx, "Hello, we would like a car from the airport.") == ("en", "")


def test_stale_clears_the_shadow_queue_and_revive_brings_one_back(built):
    ctx, _ = built
    waiting = [i.id for i in ctx.store.list_items(status="pending_review", limit=50)]
    assert waiting
    moved = stale_backlog(ctx.store)
    assert set(waiting) <= set(moved)
    assert ctx.store.get_item(waiting[0]).review_status == "stale"
    revived = ctx.store.transition(waiting[0], "pending_review", "human")
    assert revived.review_status == "pending_review"


def test_the_mailbox_window_only_moves_after_a_pass_finishes(built):
    ctx, _ = built
    assert ctx.store.get_cursor("email:since") is None
    work, _ignored = intake.fetch_imap(ctx, limit=50)           # fetching alone must not move it
    assert ctx.store.get_cursor("email:since") is None
    intake.advance_cursor(ctx)
    assert ctx.store.get_cursor("email:since") == "2026-06-01"   # the demo clock, minus one day


def test_a_claimed_handoff_goes_back_to_the_queue_when_a_pass_cannot_finish(tmp_path):
    root = tmp_path / "inbox-handoff"
    shutil.copytree(REPO_ROOT / "fixtures" / "handoff", root)
    settings = load_settings(provider="mock", mode="shadow")
    settings.agent["handoff"] = {"dir": str(root)}
    got = hand.claim_next("concierge", settings)
    assert len(got) == 3 and not list((root / "queue" / "concierge").glob("*.json"))
    assert all(hand.release(h, settings) for h in got)
    back = sorted((root / "queue" / "concierge").glob("*.json"))
    assert len(back) == 3 and not list((root / "claimed" / "concierge").glob("*.json"))
    data = json.loads(back[0].read_text())
    assert data["status"] == "queued" and data["history"][-1]["status"] == "queued"
