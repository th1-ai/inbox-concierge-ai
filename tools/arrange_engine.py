"""tools/arrange_engine.py - the concierge rules. Pure functions, no I/O, no model.

Everything that decides money, timing and who is asked lives here, so every
decision can be explained in one log line and tested without a model:

    parse_request()    party size (with the duration guard), child seats, timing,
                       dietary words, flight number
    match_provider()   whole-word keyword beats category; approved providers only
    estimate_for()     per_vehicle / per_person / per_cover / flat, child seats
    link_booking()     sender email or reservation reference -> an upcoming stay
    resolve_date()     weekday / "on arrival" -> a calendar date
    lead_time_ok()     enough notice for the provider
    budget_hold()      over the spend limit: the guest says yes first
    promise_check()    a guest draft must not promise what the provider has not confirmed

The model (tools/arrange.py) only reads free text and writes prose.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Iterable

# --------------------------------------------------------------------------
# money
# --------------------------------------------------------------------------
SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£"}


def money(amount: float, currency: str) -> str:
    """Format an amount in the hotel's currency: `$85`, `$85.50`, `NOK 85`."""
    code = (currency or "").upper()
    text = f"{amount:,.0f}" if float(amount).is_integer() else f"{amount:,.2f}"
    symbol = SYMBOLS.get(code)
    return f"{symbol}{text}" if symbol else f"{code} {text}".strip()


# --------------------------------------------------------------------------
# parsing a request (from concierge-ai parseRequest)
# --------------------------------------------------------------------------
NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
                "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_NUM = r"(\d+|" + "|".join(NUMBER_WORDS) + r")"

# Deliberately conservative: "for 30 minutes" is a duration, not 30 people.
PARTY_RE = re.compile(
    r"\b(?:for|party of|table of)\s+" + _NUM + r"\b"
    r"(?!\s*(?:minutes?|mins?|hours?|hrs?|days?|nights?|weeks?|years?|am\b|pm\b|:))",
    re.I)
CHILD_SEAT_RE = re.compile(r"\b" + _NUM + r"\s+child\s+seats?\b", re.I)
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
WEEKDAY_RE = re.compile(r"\b(" + "|".join(WEEKDAYS) + r")\b", re.I)
CLOCK_RE = re.compile(r"\b(?:([01]?\d|2[0-3])[:h]([0-5]\d)|(1[0-2]|0?[1-9])\s?(am|pm))\b", re.I)
PART_OF_DAY_RE = re.compile(r"\b(morning|afternoon|evening|sunset|midday|overnight)\b", re.I)
OCCASION_RE = re.compile(
    r"\b(anniversary dinner|birthday dinner|welcome dinner|farewell dinner|"
    r"wedding breakfast|rehearsal dinner)\b", re.I)
DIETARY_RE = re.compile(
    r"\b(pescatarian|vegetarian|vegan|gluten-free|dairy-free|nut allerg\w*|"
    r"shellfish allerg\w*)\b", re.I)
FLIGHT_RE = re.compile(r"\bflight\s+([A-Z]{1,3} ?\d{2,4})\b", re.I)
ARRIVAL_TIME_RE = re.compile(
    r"(?:land(?:s|ing)?|arriv(?:es|ing|al)?)\D{0,24}?(\d{1,2}[:h][0-5]\d)", re.I)
DURATION_RE = re.compile(r"\b(\d+)\s*(minutes|mins|hours|hrs)\b", re.I)
ON_ARRIVAL_RE = re.compile(r"\b(?:on|upon|at|when we|as we)\s+(?:our\s+)?arriv\w*", re.I)


def _to_int(token: str) -> int:
    token = token.lower()
    return NUMBER_WORDS[token] if token in NUMBER_WORDS else int(token)


@dataclass
class ParsedRequest:
    party: int = 0
    party_source: str = ""
    child_seats: int = 0
    timing_kind: str = ""      # weekday | clock | part_of_day | occasion | fallback
    timing: str = "the requested date"
    clock: str = ""            # HH:MM when a clock time was found
    dietary: list[str] = field(default_factory=list)
    flight: str = ""
    arrival_time: str = ""
    duration: str = ""
    on_arrival: bool = False


def parse_party(text: str, default: int = 2) -> tuple[int, str]:
    """Party size. A duration ("for 30 minutes") is never a party size."""
    match = PARTY_RE.search(text or "")
    if match:
        return _to_int(match.group(1)), "stated by the guest"
    return default, f"no party size stated, assuming {default}"


def _clock_value(match: re.Match[str]) -> str:
    if match.group(1) is not None:
        return f"{int(match.group(1)):02d}:{match.group(2)}"
    hour = int(match.group(3)) % 12 + (12 if match.group(4).lower() == "pm" else 0)
    return f"{hour:02d}:00"


def parse_timing(text: str) -> tuple[str, str, str]:
    """Timing in strict priority: weekday, clock time, part of day, named occasion."""
    text = text or ""
    clock = ""
    clock_match = CLOCK_RE.search(text)
    if clock_match:
        clock = _clock_value(clock_match)
    weekday = WEEKDAY_RE.search(text)
    if weekday:
        return "weekday", weekday.group(1).capitalize(), clock
    if clock_match:
        return "clock", clock, clock
    part = PART_OF_DAY_RE.search(text)
    if part:
        return "part_of_day", part.group(1).lower(), clock
    occasion = OCCASION_RE.search(text)
    if occasion:
        return "occasion", occasion.group(1).lower(), clock
    return "fallback", "the requested date", clock


def parse_request(text: str, default_party: int = 2) -> ParsedRequest:
    """Parse the guest's words. Same input, same output, no model."""
    party, source = parse_party(text, default_party)
    seats = CHILD_SEAT_RE.search(text or "")
    kind, timing, clock = parse_timing(text)
    flight = FLIGHT_RE.search(text or "")
    arrival = ARRIVAL_TIME_RE.search(text or "")
    duration = DURATION_RE.search(text or "")
    return ParsedRequest(
        party=party, party_source=source,
        child_seats=_to_int(seats.group(1)) if seats else 0,
        timing_kind=kind, timing=timing, clock=clock,
        dietary=sorted({m.group(1).lower() for m in DIETARY_RE.finditer(text or "")}),
        flight=re.sub(r"\s+", " ", flight.group(1).upper()) if flight else "",
        arrival_time=(arrival.group(1).replace("h", ":") if arrival else ""),
        duration=duration.group(0) if duration else "",
        on_arrival=bool(ON_ARRIVAL_RE.search(text or "")))


def find_escalate_words(text: str, words: Iterable[str]) -> list[str]:
    """Medical, mobility or safety words: a person reads these first."""
    found = []
    for word in words:
        if re.search(r"\b" + re.escape(str(word).lower()), (text or "").lower()):
            found.append(str(word))
    return found


# --------------------------------------------------------------------------
# the approved provider book
# --------------------------------------------------------------------------
UNITS = ("per_vehicle", "per_person", "per_cover", "flat")
CATEGORIES = ("transfer", "table", "occasion", "room_setup", "stay_note", "other")


@dataclass
class Provider:
    key: str
    name: str
    email: str
    categories: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    unit: str = "flat"
    price: float = 0.0
    lead_time_hours: float = 0.0
    language: str = "en"


def providers_from_dicts(rows: Iterable[dict]) -> list[Provider]:
    out = []
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        out.append(Provider(
            key=str(raw.get("key", "")).strip(), name=str(raw.get("name", "")).strip(),
            email=str(raw.get("email", "")).strip().lower(),
            categories=[str(c).lower() for c in raw.get("categories") or []],
            keywords=[str(k).lower() for k in raw.get("keywords") or []],
            unit=str(raw.get("unit", "flat")), price=float(raw.get("price") or 0),
            lead_time_hours=float(raw.get("lead_time_hours") or 0),
            language=str(raw.get("language") or "en").lower()))
    return out


def validate_providers(providers: list[Provider]) -> list[str]:
    """Problems with the provider book, one readable line each."""
    problems, seen = [], set()
    if not providers:
        problems.append("the provider list is empty")
    for p in providers:
        label = p.key or p.name or "(no key)"
        if not p.key:
            problems.append(f"{label}: missing key")
        if p.key in seen:
            problems.append(f"{label}: duplicate key")
        seen.add(p.key)
        if not p.name or "@" not in p.email:
            problems.append(f"{label}: needs a name and an email address")
        if p.unit not in UNITS:
            problems.append(f"{label}: unit must be one of {', '.join(UNITS)} (got '{p.unit}')")
        if not p.categories and not p.keywords:
            problems.append(f"{label}: needs at least one category or keyword")
    return problems


def keyword_regex(keyword: str) -> re.Pattern[str]:
    """Whole-word match, tolerant of hyphen vs space, so `charter` never hits `car`."""
    tokens = [t for t in re.split(r"[-\s]+", keyword.strip()) if t]
    return re.compile(r"\b" + r"[-\s]+".join(re.escape(t) for t in tokens) + r"\b", re.I)


def match_provider(providers: list[Provider], category: str, details: str,
                   exclude: Iterable[str] = ()) -> tuple[Provider | None, str]:
    """Pick an approved provider. Returns (provider or None, why in one line).

    A whole-word keyword hit beats a category match ("category 'occasion' is
    vague, the word 'flowers' is not"). The longest keyword wins a tie between
    providers; file order breaks the rest. `exclude` holds providers that
    already declined.
    """
    skip = set(exclude)
    pool = [p for p in providers if p.key not in skip]
    haystack = f"{category} {details}".lower()
    best: tuple[int, Provider, str] | None = None
    for provider in pool:
        for keyword in provider.keywords:
            if keyword and keyword_regex(keyword).search(haystack):
                if best is None or len(keyword) > best[0]:
                    best = (len(keyword), provider, keyword)
    if best is not None:
        return best[1], f'by keyword "{best[2]}"'
    for provider in pool:
        if category and category in provider.categories:
            return provider, f"by category {category}"
    return None, f"no approved provider for: {category or 'this request'}"


# --------------------------------------------------------------------------
# estimate, lead time, budget
# --------------------------------------------------------------------------
@dataclass
class Estimate:
    total: float
    line: str


def estimate_for(provider: Provider, party: int, child_seats: int, child_seat_fee: float,
                 currency: str) -> Estimate:
    """What the provider is likely to charge. Always shown to the guest as "about"."""
    price = provider.price
    if provider.unit == "per_vehicle":
        total = price + child_seats * child_seat_fee
        if child_seats:
            line = (f"{money(price, currency)} per vehicle + {child_seats} x "
                    f"{money(child_seat_fee, currency)} child seat = {money(total, currency)}")
        else:
            line = f"{money(price, currency)} per vehicle"
    elif provider.unit == "flat":
        total, line = price, f"{money(price, currency)} flat"
    else:
        label = "cover" if provider.unit == "per_cover" else "person"
        total = price * party
        line = f"{party} x {money(price, currency)} per {label} = {money(total, currency)}"
    if total == 0:
        line = "no charge to book"
    return Estimate(total=round(total, 2), line=line)


def budget_hold(total: float, threshold: float) -> bool:
    """True when the estimate is over the spend limit: the guest says yes first."""
    return total > float(threshold)


def lead_time_ok(provider: Provider, when: date | None, clock: str, now: datetime) -> tuple[bool, float | None]:
    """Is there enough notice? Unknown date means "cannot tell": allowed, flagged by the caller."""
    if when is None:
        return True, None
    hh, mm = (clock.split(":") + ["0"])[:2] if clock else ("12", "0")
    wanted = datetime.combine(when, time(int(hh), int(mm)))
    hours = (wanted - now.replace(tzinfo=None)).total_seconds() / 3600
    return hours >= provider.lead_time_hours, round(hours, 1)


# --------------------------------------------------------------------------
# dates and bookings
# --------------------------------------------------------------------------
def _iso(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def resolve_date(extracted: str, parsed: ParsedRequest, stay: tuple[str, str] | None,
                 today: date) -> tuple[date | None, str]:
    """A calendar date for the request, or None. Returns (date, how).

    1. a date the model read from the email; 2. a weekday, inside the stay when
    there is one, else the next one; 3. "on arrival" means check-in.
    """
    direct = _iso(extracted)
    if direct:
        return direct, "date in the email"
    if parsed.timing_kind == "weekday":
        target = WEEKDAYS.index(parsed.timing.lower())
        start, end = (_iso(stay[0]), _iso(stay[1])) if stay else (None, None)
        if start and end:
            day = start
            while day <= end:
                if day.weekday() == target:
                    return day, f"{parsed.timing} inside the stay"
                day += timedelta(days=1)
        ahead = (target - today.weekday()) % 7
        return today + timedelta(days=ahead), f"next {parsed.timing}"
    if parsed.on_arrival and stay and _iso(stay[0]):
        return _iso(stay[0]), "on arrival = check-in"
    return None, "no date found"


def link_booking(reservations: list[Any], from_email: str, text: str, today: date,
                 lookahead_days: int) -> tuple[Any | None, str]:
    """The upcoming stay this request belongs to, or None.

    First choice: the sender is the booking's guest and check-in is between today
    and today + lookahead. Second: a reservation id or reference in the text.
    """
    last = today + timedelta(days=int(lookahead_days))
    live = [r for r in reservations if str(getattr(r, "status", "")).lower()
            not in ("cancelled", "canceled", "no_show")]
    for res in sorted(live, key=lambda r: str(r.check_in)):
        check_in = _iso(res.check_in)
        mail = str(getattr(getattr(res, "guest", None), "email", "") or "").lower()
        if mail and mail == (from_email or "").lower() and check_in and today <= check_in <= last:
            return res, "sender email matches an upcoming stay"
    for res in live:
        for ref in (getattr(res, "id", ""), getattr(res, "external_ref", "")):
            if ref and re.search(r"(?<![A-Za-z0-9])" + re.escape(str(ref)) + r"(?![A-Za-z0-9])",
                                 text or "", re.I):
                return res, f"reservation reference {ref} in the email"
    return None, "no upcoming stay found for this sender"


# --------------------------------------------------------------------------
# guardrail: no promises before the provider confirms
# --------------------------------------------------------------------------
_PROMISE_RES = [
    re.compile(r"\b(?:is|are|has been|have been|been|now)\s+(?:now\s+)?"
               r"(confirmed|booked|arranged|guaranteed|reserved)\b", re.I),
    re.compile(r"\bwe(?:'ve| have)\s+(booked|confirmed|arranged|reserved)\b", re.I),
    re.compile(r"\bguarantee[sd]?\b", re.I),
]
_SOFTENERS = re.compile(r"\b(not|nothing|no|until|once|when|before|if|unless|yet|awaiting|"
                        r"isn't|aren't|hasn't|haven't)\b", re.I)


def promise_check(text: str) -> list[str]:
    """Phrases that promise something the provider has not confirmed yet.

    A hedge just before or after ("not yet confirmed", "once it is confirmed",
    "nothing is arranged yet") is allowed. Used on every guest draft except the confirmation.
    """
    hits = []
    for pattern in _PROMISE_RES:
        for match in pattern.finditer(text or ""):
            before = (text or "")[max(0, match.start() - 30):match.end() + 8]
            if not _SOFTENERS.search(before):
                hits.append(match.group(0).strip())
    return hits


# --------------------------------------------------------------------------
# small helpers shared by the pipeline
# --------------------------------------------------------------------------
def load_provider_rows(path: Path) -> list[dict]:
    """Read the `providers:` list from a YAML file."""
    import yaml
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    rows = data.get("providers") if isinstance(data, dict) else data
    return [r for r in (rows or []) if isinstance(r, dict)]
