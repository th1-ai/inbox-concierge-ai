"""The concierge rules (tools/arrange_engine.py): pure functions, no model, no I/O."""

from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.adapters.base import Guest, Reservation  # noqa: E402
from core.config import ConfigError, load_settings  # noqa: E402

from tools import arrange as A  # noqa: E402
from tools import arrange_engine as eng  # noqa: E402

BOOK = eng.providers_from_dicts([
    {"key": "restaurant", "name": "In-house restaurant", "email": "restaurant@example.com",
     "categories": ["table"], "keywords": ["our restaurant"], "unit": "per_cover", "price": 0,
     "lead_time_hours": 4},
    {"key": "cars", "name": "City Car Service", "email": "dispatch@example.com",
     "categories": ["transfer"], "keywords": ["car", "airport transfer"], "unit": "per_vehicle",
     "price": 85, "lead_time_hours": 12},
    {"key": "boats", "name": "Harbor Boats", "email": "boats@example.com",
     "categories": ["excursion"], "keywords": ["charter"], "unit": "per_person", "price": 120,
     "lead_time_hours": 48},
    {"key": "florist", "name": "Florist", "email": "flowers@example.com",
     "categories": ["occasion"], "keywords": ["flowers"], "unit": "flat", "price": 540,
     "lead_time_hours": 24},
])
BY = {p.key: p for p in BOOK}


def test_party_size_ignores_durations():
    assert eng.parse_party("a massage for 30 minutes")[0] == 2          # default, not 30
    assert eng.parse_party("a table for 6 at 8pm")[0] == 6
    assert eng.parse_party("table for six")[0] == 6
    assert eng.parse_party("we need it for 5pm")[0] == 2                # a time, not 5 people
    assert eng.parse_party("party of 4 for 2 nights")[0] == 4
    assert eng.parse_party("nothing stated", default=3) == (3, "no party size stated, assuming 3")


def test_timing_priority_weekday_then_clock_then_part_of_day_then_occasion():
    kind, value, clock = eng.parse_timing("dinner on Friday evening at 19:30, an anniversary dinner")
    assert (kind, value, clock) == ("weekday", "Friday", "19:30")
    assert eng.parse_timing("at 7:30 pm tonight")[0] == "clock"
    assert eng.parse_timing("sometime in the evening")[:2] == ("part_of_day", "evening")
    assert eng.parse_timing("a welcome dinner for us")[:2] == ("occasion", "welcome dinner")
    assert eng.parse_timing("whenever")[:2] == ("fallback", "the requested date")


def test_flight_number_child_seats_and_dietary_words():
    parsed = eng.parse_request("Flight BA 287 lands at 14:30. We need two child seats. Vegan, nut allergy.")
    assert parsed.flight == "BA 287"
    assert parsed.arrival_time == "14:30"
    assert parsed.child_seats == 2
    assert parsed.dietary == ["nut allergy", "vegan"]


def test_keyword_beats_category_and_matches_whole_words_only():
    # "flowers" is a keyword of the florist even though the model said category "other"
    prov, why = eng.match_provider(BOOK, "other", "could you arrange flowers")
    assert prov.key == "florist" and "flowers" in why
    # "charter" must never count as "car"
    prov, _ = eng.match_provider(BOOK, "excursion", "a yacht charter")
    assert prov.key == "boats"
    # category match when no keyword hits
    prov, why = eng.match_provider(BOOK, "table", "dinner for four")
    assert prov.key == "restaurant" and "category" in why
    # a declined provider is skipped
    prov, _ = eng.match_provider(BOOK, "table", "dinner for four", exclude=["restaurant"])
    assert prov is None


def test_no_provider_is_none_never_an_invented_one():
    prov, why = eng.match_provider(BOOK, "other", "a helicopter ride over the city")
    assert prov is None and "no approved provider" in why


def test_estimate_formulas_including_child_seats():
    car = eng.estimate_for(BY["cars"], party=3, child_seats=1, child_seat_fee=15, currency="USD")
    assert car.total == 100 and car.line == "$85 per vehicle + 1 x $15 child seat = $100"
    assert eng.estimate_for(BY["cars"], 3, 0, 15, "USD").total == 85
    assert eng.estimate_for(BY["florist"], 2, 0, 15, "USD").total == 540
    assert eng.estimate_for(BY["boats"], 4, 0, 15, "USD").total == 480
    assert eng.estimate_for(BY["restaurant"], 6, 0, 15, "USD").line == "no charge to book"


def test_money_uses_the_hotel_currency():
    assert eng.money(85, "USD") == "$85"
    assert eng.money(85.5, "GBP") == "£85.50"
    assert eng.money(85, "NOK") == "NOK 85"


def test_budget_threshold_is_strictly_over():
    assert eng.budget_hold(540, 500) is True
    assert eng.budget_hold(500, 500) is False
    assert eng.budget_hold(100, 500) is False


def test_lead_time_gate():
    now = datetime(2026, 6, 2, 9, 0)
    ok, hours = eng.lead_time_ok(BY["cars"], date(2026, 6, 2), "11:30", now)
    assert ok is False and hours == 2.5
    ok, _ = eng.lead_time_ok(BY["cars"], date(2026, 6, 5), "14:30", now)
    assert ok is True
    assert eng.lead_time_ok(BY["cars"], None, "", now) == (True, None)   # unknown date: flagged elsewhere


def test_resolve_date_weekday_inside_the_stay_and_on_arrival():
    today = date(2026, 6, 2)
    parsed = eng.parse_request("a car on Friday")
    day, how = eng.resolve_date("", parsed, ("2026-06-05", "2026-06-08"), today)
    assert day == date(2026, 6, 5) and "inside the stay" in how
    day, _ = eng.resolve_date("", eng.parse_request("a car on Friday"), None, today)
    assert day == date(2026, 6, 5)                                      # next Friday
    day, how = eng.resolve_date("", eng.parse_request("a table on arrival"), ("2026-06-08", "2026-06-11"), today)
    assert day == date(2026, 6, 8) and "check-in" in how
    assert eng.resolve_date("2026-07-01", parsed, None, today)[0] == date(2026, 7, 1)


def _res(rid, email, check_in, ref=""):
    return Reservation(id=rid, external_ref=ref, check_in=check_in, check_out="2026-12-31",
                       guest=Guest(email=email))


def test_link_booking_by_email_inside_the_window_or_by_reference():
    today = date(2026, 6, 2)
    stays = [_res("r1", "a@example.com", "2026-06-05"), _res("r2", "b@example.com", "2026-09-30", "CONF-9")]
    res, _ = eng.link_booking(stays, "A@example.com", "hello", today, 60)
    assert res.id == "r1"
    res, why = eng.link_booking(stays, "other@example.com", "about booking CONF-9 please", today, 60)
    assert res.id == "r2" and "CONF-9" in why
    assert eng.link_booking(stays, "b@example.com", "no ref", today, 60)[0] is None   # 120 days away


def test_promise_check_flags_unconfirmed_promises_only():
    assert eng.promise_check("Your car is confirmed for 15:00.")
    assert eng.promise_check("We have booked the table.")
    assert not eng.promise_check("We will write again once the car service has confirmed.")
    assert not eng.promise_check("Nothing is arranged yet.")


def test_escalate_words_cover_medical_and_mobility():
    words = ["wheelchair", "medical", "emergency"]
    assert eng.find_escalate_words("my mother uses a wheelchair", words) == ["wheelchair"]
    assert eng.find_escalate_words("a table for two", words) == []


def test_config_refuses_send_and_untrusted_providers_with_one_readable_line():
    settings = load_settings(provider="mock", mode="shadow")
    settings.agent["autonomy"]["guest_reply"] = "send"
    with pytest.raises(ConfigError, match=r"autonomy\.guest_reply: 'send' is not allowed"):
        A.validate_agent_config(settings)
    settings.agent["autonomy"]["guest_reply"] = "draft"
    settings.agent["concierge"]["trusted_only"] = False
    with pytest.raises(ConfigError, match="trusted_only must stay true"):
        A.validate_agent_config(settings)


def test_provider_book_validation_names_the_problem():
    bad = eng.providers_from_dicts([{"key": "x", "name": "X", "email": "nope", "unit": "weekly"}])
    problems = eng.validate_providers(bad)
    assert any("unit must be one of" in p for p in problems)
    assert any("needs a name and an email" in p for p in problems)
