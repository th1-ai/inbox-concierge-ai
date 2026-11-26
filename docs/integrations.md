# Connecting your systems

Every connector in this repo is one of three things, and the table says which.
We will not tell you an integration exists when it does not.

| Badge | Means |
|---|---|
| **built** | Written against the real API and tested against it. |
| **universal** | Works with any system through a common protocol: IMAP/SMTP, CSV, a shared folder. |
| **stub** | Interface only. Calling it raises a clear error with a recipe for adding it. |

Check what is actually working on your machine at any time:

```bash
make doctor
```

## What Inbox Concierge AI uses

| System | Adapter | Status | What the agent does with it |
|---|---|---|---|
| Email | `mock` | universal | Reads `fixtures/inbound/*.json` (sample emails). |
| Email | `imap` | universal | Reads your mailboxes read-only (IMAP) and drafts replies sent over SMTP. Works with any mail provider. |
| Email | `gmail` | built | Optional. One Google mailbox through the Gmail API instead of IMAP. Not used for several mailboxes. |
| PMS | `mock` | universal | Reads `fixtures/hotel/reservations.json`. |
| PMS | `csv` | universal | Reads `data/imports/reservations.csv`. A PMS note is written to `data/exports/pms_writes.csv` for a person to apply. |
| Handoff folder | filesystem | universal | `tools/handoff.py` reads and writes the shared `inbox-handoff/1` folder. |
| Restaurant or table system | `pos` | **stub** | Not used in v1. Table requests go to the restaurant team by email. |
| Transfer or florist systems | none | none | Providers are reached by email. |

Messaging (WhatsApp, chat) is not used. Every other adapter in `core/` is untested for
this agent and is not described here.

## Email: IMAP and SMTP (universal)

Set `systems.email.adapter: imap` in `config/hotel.yaml`, list your mailboxes in
`config/agent.yaml`, and put the credentials for each in `.env`:

```yaml
mailboxes:
  - { name: reservations, address: "reservations@example.com", env_prefix: "" }
  - { name: concierge,    address: "concierge@example.com",    env_prefix: "CONCIERGE_" }
```

```
# env_prefix "" (the plain variables)
EMAIL_ADDRESS=reservations@example.com
EMAIL_PASSWORD=            # an APP password, never your login password
IMAP_HOST=imap.example.com
SMTP_HOST=smtp.example.com
SMTP_PORT=587              # 587 STARTTLS, 465 implicit TLS

# env_prefix "CONCIERGE_": a second mailbox, no fallback to the plain variables
CONCIERGE_EMAIL_ADDRESS=concierge@example.com
CONCIERGE_EMAIL_PASSWORD=
CONCIERGE_IMAP_HOST=imap.example.com
CONCIERGE_SMTP_HOST=smtp.example.com
```

Google, Microsoft and Fastmail all issue app-specific passwords. Two-factor stays on
and you can revoke the password without touching the account.

How the agent reads: the mailbox is opened read-only. It never marks mail as read,
never moves it and never deletes it. Attachments are saved to `data/attachments/` (or
to the shared folder in handoff mode), never opened or run, up to 15 MB each.

How it replies: a reply goes out from the mailbox the email arrived on, carries
`In-Reply-To` and `References` of the guest's message, and ends with
`knowledge/signature.md`. Every reply is a draft until a person approves it.

Test it: `make doctor` pings each mailbox with its own credentials (`mailbox reservations`,
`mailbox concierge`).

## PMS: CSV export (universal)

Set `systems.pms.adapter: csv` and drop an export of upcoming reservations in
`data/imports/reservations.csv`:

`id, external_ref, status, check_in, check_out, room_type_id, adults, children, guest_email,
guest_first_name, guest_last_name`

Headers are matched loosely (`checkIn`, `check_in` and `Check In` all work) and dates
must be `YYYY-MM-DD`. The agent reads it to link an email to an upcoming stay by the
sender's address or by a booking reference in the text. In CSV mode it cannot write back
to your PMS: a proposed stay note is appended to `data/exports/pms_writes.csv` with
everything a person needs to apply it by hand, and only after approval and `mode: live`.

Test it: `make doctor` runs the `pms adapter` check on the same file the loop reads.

## The handoff folder (universal)

`config/agent.yaml: handoff.dir` points at the shared folder the router writes to
(`../inbox-handoff` by default, relative to this repo's root). The folder is plain files
and needs no service. The agent reads `queue/concierge/`, writes `claimed/`, `done/` and
`returned/`, and keeps `agents/concierge.heartbeat.json` fresh. The full contract is in
`docs/how-it-works.md` and in `tools/handoff.py`.

## Restaurant, transfer and florist systems (stub)

`get_stub("pos")` exists for a future table system. Calling it raises
`AdapterNotImplemented` with the recipe below. Nothing in this repo pretends it works.

## Implement your own

<a id="implement-your-own"></a>

The interface is small on purpose, and your Claude Code session can do this with
you in an afternoon. Open `claude` in this folder and paste:

> Read `docs/integrations.md#implement-your-own` and `core/adapters/base.py`.
> I need a PMS adapter for **<your system>**. Its API docs are at **<url>** and
> I have credentials in `.env` as `<VAR names>`. Copy `core/adapters/pms_csv.py`
> as the shape, implement `ping`, `capabilities` and the read methods first,
> register it in `core/adapters/__init__.py`, and stop before the write methods
> so I can check the reads with `make doctor`.

### The five steps

**1. Copy the closest existing adapter.**
`core/adapters/pms_csv.py` for a PMS, `email_imap.py` for a mailbox,
`messaging_webhook.py` for a chat channel. They are short and heavily commented.

**2. Implement `ping()` and `capabilities()` first.**

```python
def ping(self) -> HealthCheck:
    """Never raises. Returns ok=False with a fix_hint a hotel can act on."""

def capabilities(self) -> set[str]:
    """The method names that actually do something on this adapter."""
```

`make doctor` reads both. Getting them right first means the rest of the work has
a feedback loop.

**3. Implement the reads.** Map the vendor's fields onto the dataclasses in
`core/adapters/base.py` (`Reservation`, `Guest`, `RoomType`, `RateRow`,
`EmailMessage`, `ChatMessage`). Put anything you do not map into `.extra` rather
than dropping it. Dates are ISO `YYYY-MM-DD`. Money is a float in the hotel's
currency.

**4. Implement the writes, each with the guard.**

```python
from core.adapters.base import guarded_write

@guarded_write("pms_write")
def add_note(self, reservation_id: str, text: str) -> dict:
    ...
```

The decorator is not optional. Without it your adapter can write while the agent
is in shadow mode, which defeats the entire safety model. The action name should
be one of the values in `review.require_approval_for`.

**5. Register it.** One line in `core/adapters/__init__.py`:

```python
REGISTRY["pms"]["yoursystem"] = "core.adapters.pms_yoursystem:YourSystemPMS"
```

Then set `systems.pms.adapter: yoursystem` in `config/hotel.yaml` and run
`make doctor`.

### Rules that matter

- **`ping()` never raises.** It returns `HealthCheck(ok=False, ...)` with a hint.
  A broken adapter must still produce a readable doctor table.
- **Every write is decorated.** No exceptions.
- **Rate limits belong in the adapter.** Use `core/adapters/_http.py:RateLimiter`.
  Retry 429 and 5xx with backoff; never retry a 4xx.
- **Never log a credential.** `core/log.py` masks anything whose key looks like a
  secret, but do not rely on it.
- **Redact on ingestion.** Any guest-written text goes through
  `core.redact.redact()` before it is stored or shown to a model.
- **Write a test.** Copy `tests/test_core_adapters_mock_csv.py`. It should run
  with no network: feed your parser a fixture, check the dataclass that comes out.

### `core/` is shared

`core/` is identical in all 28 agents in this family. If you change something in
`core/`, keep it generic - a hotel-specific tweak belongs in `tools/` or in your
own adapter file, not in the shared runtime.
