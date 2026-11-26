"""inbox-handoff/1: keys, claims, queue moves, atomic writes, intake choice, quotes, prefilter."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.adapters.base import EmailMessage  # noqa: E402
from core.config import load_settings  # noqa: E402

from tools import handoff as hand  # noqa: E402


@pytest.fixture()
def folder(tmp_path):
    """A shared folder with the router's CONTRACT file, plus settings that point at it."""
    root = tmp_path / "inbox-handoff"
    shutil.copytree(REPO_ROOT / "fixtures" / "handoff", root)
    settings = load_settings(provider="mock", mode="shadow")
    settings.agent["handoff"] = {**(settings.agent.get("handoff") or {}), "dir": str(root)}
    return root, settings


def _beat(root, minutes_ago=1):
    at = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (root / "router.heartbeat.json").write_text(json.dumps({"at": at, "pass_id": "t", "mailboxes": []}))


def test_dedup_key_matches_the_contract_formula():
    msg = EmailMessage(message_id_header="<A1b2@Mail.example.com>")
    expected = hashlib.sha256(b"reservations@example.com\na1b2@mail.example.com").hexdigest()[:16]
    assert hand.dedup_key(msg, "Reservations@Example.com") == expected
    assert len(expected) == 16


def test_dedup_key_without_a_message_id_uses_sender_subject_time_and_body():
    msg = EmailMessage(from_email="Dana@Example.com", subject="Hi", received_at="2026-06-02T08:00:00Z",
                       body_text="x" * 600)
    raw = "dana@example.com\nHi\n2026-06-02T08:00:00Z\n" + "x" * 500
    assert hand.dedup_key(msg, "any@example.com") == hashlib.sha256(raw.encode()).hexdigest()[:16]


def test_claims_are_exclusive(folder):
    _, settings = folder
    assert hand.claim_email("abc123", "inbox-router-ai", "ho_abc123_1", settings) is True
    assert hand.claim_email("abc123", "inbox-concierge-ai", "ho_abc123_1", settings) is False
    assert hand.claim_owner("abc123", settings) == "inbox-router-ai"
    assert hand.claim_email("abc123", "inbox-router-ai", "ho_abc123_1", settings) is True   # same owner


def test_claim_next_renames_into_claimed_and_a_lost_race_is_silent(folder):
    root, settings = folder
    got = hand.claim_next("concierge", settings)
    assert len(got) == 3
    assert not list((root / "queue" / "concierge").glob("*.json"))
    assert len(list((root / "claimed" / "concierge").glob("*.json"))) == 3
    assert all(h.data["status"] == "claimed" for h in got)
    assert hand.claim_next("concierge", settings) == []      # nothing left, no error


def test_finish_writes_the_done_file_and_rewrites_it_on_a_later_decision(folder):
    root, settings = folder
    first = hand.claim_next("concierge", settings)[0]
    path = hand.finish(first, {"outcome": "drafted", "item_id": "42", "review_status": "pending_review",
                               "summary": "drafted"}, settings)
    assert path.parent.parent.name == "concierge" and path.name == f"{first.handoff_id}.json"
    assert not (root / "claimed" / "concierge" / path.name).exists()
    assert json.loads(path.read_text())["result"]["outcome"] == "drafted"
    assert hand.refresh_result(first.handoff_id, "concierge", settings, outcome="sent",
                               review_status="sent") is True
    data = json.loads(path.read_text())
    assert data["result"]["outcome"] == "sent" and len(data["history"]) >= 3


def test_return_to_router_writes_a_skipped_result_with_the_reason(folder):
    root, settings = folder
    item = hand.claim_next("concierge", settings)[0]
    path = hand.return_to_router(item, "not a concierge intent: rate_availability", settings)
    data = json.loads(path.read_text())
    assert path.parent == root / "returned"
    assert data["status"] == "returned" and data["result"]["outcome"] == "skipped"
    assert "not a concierge intent" in data["result"]["summary"]


def test_a_file_with_another_contract_is_left_untouched(folder, capsys):
    root, settings = folder
    odd = root / "queue" / "concierge" / "ho_zzzz_1.json"
    odd.write_text(json.dumps({"contract": "inbox-handoff/2", "handoff_id": "ho_zzzz_1"}))
    got = hand.claim_next("concierge", settings)
    assert len(got) == 3 and odd.exists()
    assert "inbox-handoff/2" in capsys.readouterr().err


def test_dry_run_writes_nothing_to_the_folder(folder):
    root, settings = folder
    settings.dry_run = True
    before = sorted(str(p.relative_to(root)) for p in root.rglob("*"))
    got = hand.claim_next("concierge", settings)
    assert len(got) == 3                                     # read, not moved
    hand.write_heartbeat("concierge", settings)
    assert hand.claim_email("k1", "inbox-concierge-ai", "ho_k1_1", settings) is True
    hand.finish(got[0], {"outcome": "drafted"}, settings)
    hand.register_thread("<m@example.com>", "concierge", "1", "", settings)
    assert sorted(str(p.relative_to(root)) for p in root.rglob("*")) == before


def test_heartbeat_is_written_atomically_with_the_contract_fields(folder):
    root, settings = folder
    assert hand.write_heartbeat("concierge", settings) is True
    beat = json.loads((root / "agents" / "concierge.heartbeat.json").read_text())
    assert set(beat) == {"at", "slug", "version", "mode"} and beat["mode"] == "shadow"
    assert beat["slug"] == "inbox-concierge-ai"
    assert not list((root / "tmp").glob("*.tmp"))            # nothing left in staging


def test_resolve_intake_auto_prefers_a_fresh_router_and_falls_back_to_imap(folder):
    root, settings = folder
    assert hand.describe_intake(settings)[0] == "imap"       # no heartbeat yet
    _beat(root, 3)
    mode, reason = hand.describe_intake(settings)
    assert mode == "handoff" and "router seen 3 min ago" in reason
    _beat(root, 40)
    assert hand.describe_intake(settings)[0] == "imap"       # stale
    (root / "CONTRACT").write_text("inbox-handoff/9\n")
    _beat(root, 1)
    assert hand.describe_intake(settings)[0] == "imap"       # wrong contract version


def test_handoff_mode_without_the_folder_is_one_readable_line(tmp_path):
    settings = load_settings(provider="mock", mode="shadow")
    settings.agent["handoff"] = {"dir": "../inbox-handoff"}
    settings.agent["intake"] = {"mode": "handoff"}
    settings.agent["handoff"]["dir"] = str(tmp_path / "missing")
    with pytest.raises(hand.HandoffError) as exc:
        hand.resolve_intake(settings)
    assert "not found: run inbox-router-ai setup or set intake.mode: imap" in str(exc.value)
    assert "\n" not in str(exc.value)


def test_register_thread_and_quotes_roundtrip(folder):
    root, settings = folder
    path = hand.register_thread("<sent-1@mail.example.com>", "concierge", 7, "", settings)
    assert path.name == f"{hand.thread_key('<sent-1@mail.example.com>')}.json"
    assert json.loads(path.read_text())["agent"] == "concierge"
    hand.write_quote({"quote_id": "Q-ENQ-20260602-0007", "agent": "enquiry", "status": "open"}, settings)
    assert [q["quote_id"] for q in hand.read_quotes("open", settings)] == ["Q-ENQ-20260602-0007"]
    updated = hand.update_quote("Q-ENQ-20260602-0007", settings, status="replied")
    assert updated["status"] == "replied" and hand.read_quotes("open", settings) == []


def test_prefilter_auto_own_and_newsletter_mail_but_not_ota():
    own = {"concierge@example.com"}
    ota = ["booking.com"]
    auto = {"from_email": "x@example.com", "subject": "Hi", "extra": {"headers": {"Auto-Submitted": "auto-replied"}}}
    assert "auto mail" in hand.prefilter(auto, own, ota)
    assert "auto mail" in hand.prefilter({"from_email": "x@example.com", "subject": "Out of office: back Monday"}, own, ota)
    assert hand.prefilter({"from_email": "concierge@example.com", "subject": "Fwd: hello"}, own, ota) == "our own mail"
    news = {"from_email": "x@example.com", "subject": "Deals", "extra": {"headers": {"List-Unsubscribe": "<u>"}}}
    assert "newsletter" in hand.prefilter(news, own, ota)
    assert hand.prefilter(news, own, ota, thread_match=True) == ""
    ota_mail = {"from_email": "noreply@booking.com", "subject": "Auto reply", "extra": {"headers": {"Auto-Submitted": "auto-generated"}}}
    assert hand.prefilter(ota_mail, own, ota) == ""


def test_writes_go_through_tmp_then_replace(folder, monkeypatch):
    root, settings = folder
    seen = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (seen.append((str(a), str(b))), real(a, b))[1])
    hand.write_heartbeat("concierge", settings)
    assert seen and "/tmp/" in seen[0][0] and seen[0][0].endswith(".tmp")


def test_prune_removes_only_our_own_old_files(folder):
    root, settings = folder
    old = (datetime.now(timezone.utc) - timedelta(days=45)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (root / "claims").mkdir(exist_ok=True)
    (root / "claims" / "mine.json").write_text(json.dumps({"owner": "inbox-concierge-ai", "at": old}))
    (root / "claims" / "router.json").write_text(json.dumps({"owner": "inbox-router-ai", "at": old}))
    old_day = root / "done" / "concierge" / (datetime.now(timezone.utc) - timedelta(days=45)).strftime("%Y-%m-%d")
    old_day.mkdir(parents=True)
    (old_day / "ho_x_1.json").write_text("{}")
    assert hand.prune(settings) == 2
    assert (root / "claims" / "router.json").exists() and not (root / "claims" / "mine.json").exists()
    assert not old_day.exists()
