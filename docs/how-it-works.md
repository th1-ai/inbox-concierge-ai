# How Inbox Concierge AI works

Inbox Concierge AI ("The Arranger") reads the emails guests send before they arrive and
turns each request into two ready drafts: one to the provider, one to the guest. A person
approves every email. The agent tracks each request until the provider confirms.

It is one of 8 agents in the Inbox Engine pack. It works alone (it reads the mailbox
itself) or fed by `inbox-router-ai` through the shared `inbox-handoff/1` folder.

## Principles

- **Rules decide, the model writes.** Party size, timing, provider choice, price, lead
  time and the budget check are plain code in `tools/arrange_engine.py`. The model does
  three jobs only: `gate` (is this email ours?), `extract` (read the facts) and `reply`
  (write the drafts).
- **Every decision has a log line.** Example: `provider: car_service by keyword
  "airport transfer"; estimate 85.00 + 1 x 15.00 child seat = 100.00 USD (per_vehicle)`.
- **Nothing leaves without a person.** Every guest and provider email is a draft. The
  config refuses `send` for these actions (handoff contract section 12.9). `mode: shadow`
  blocks every write, approved or not.
- **Only approved providers.** `knowledge/providers.yaml` is the whole book. No provider
  match means `needs_human`. This rule cannot be switched off in v1.

## The loop

```mermaid
flowchart TD
    A[Intake: handoff queue or IMAP] --> B{Auto, own or newsletter mail?}
    B -- yes --> Z[skipped, reason logged]
    B -- no --> C{Gate: is it ours? imap mode only}
    C -- no --> Z
    C -- yes --> D{Reply in a request thread?}
    D -- yes --> R[Provider or guest reply path]
    D -- no --> E[Link booking]
    E --> F[Parse: party, timing, flight, diet]
    F --> G[Extract: category, date, time]
    G --> H{Safety words?}
    H -- yes --> N[needs_human + suggested reply]
    H -- no --> I[Match approved provider]
    I -- none --> N
    I -- found --> J[Lead time ok?]
    J -- no --> N
    J -- yes --> K[Estimate and budget check]
    K --> L[Two drafts: provider request + guest reply]
    L --> M[Review queue]
    R --> S[Confirmed: provider ack first, then guest confirmation]
```

## Items

| `kind` | What it is | Starts as |
|---|---|---|
| `email` | The inbound email (`source = "email"`, `external_id = dedup_key`) | `new`, then `dispatched`, `needs_human` or `skipped` |
| `provider_request` | Draft to a provider: request, acknowledgment or chase | `pending_review` (or `new` while held) |
| `guest_reply` | Draft to the guest: acknowledgment, confirmation or yes-first ask | `pending_review` |
| `stay_note` | A proposed PMS note `[Pre-arrival] ...` | `pending_review` |
| `escalation` | A request nobody answered after the chases | `needs_human` |

`dispatched` means "the work moved into the draft items". A held provider draft (guest
yes needed first) stays in `new`, which the review queue does not list, until the guest
says yes.

When a request needs a person, the email item itself is `needs_human` and carries a
suggested guest reply, so the team has a starting point.

## What runs when

| Workflow | Command | Cadence | Provider |
|---|---|---|---|
| Arrange (main) | `python3 tools/run.py --once` | every 5 minutes | `llm.provider` |
| Chase | `python3 tools/chase.py` | hourly | `llm.provider` (only for chase drafts) |
| Review | `python3 tools/review.py list` | by a person | none |

## Idempotency

- `(source, external_id)` is unique in `core.store`; the same email by IMAP or by handoff
  is one item (same `dedup_key`).
- `requests.item_id` is unique, so a crash between steps resumes the same `R-0007`.
- Draft items use `upsert_unique` with keys like `R-0007:guest_reply:request`.
- `store.next_sequence("request")` runs only after the last model call has answered, so a
  parked `interactive` prompt never burns a number. It is never incremented on `--dry-run`.
- Stage results are cached on the item (`_gate`, `_extract`, `_reply_request`): a retry
  after an `interactive` pause resumes at the missing stage.
- `--dry-run` works on a throwaway copy of the database and writes nothing to the handoff
  folder, the PMS or the mailbox.

## Handoff

`tools/handoff.py` implements `inbox-handoff/1`. In `intake.mode: auto` the agent reads
`queue/concierge/` when the router heartbeat is fresh and falls back to IMAP otherwise.
It writes `agents/concierge.heartbeat.json` on every pass. Claims use `O_EXCL`; every write
goes through `tmp/` and `os.replace`. After a real send it registers the sent Message-ID in
`threads/` so the router sends the provider's answer back here.

## Design decisions (where the spec was silent)

1. **Emails live in `fixtures/inbound/`.** The core mock mailbox reads that folder and the
   validator counts it. `fixtures/handoff/` holds the same emails as handoff files.
2. **Fixed clock in the demo.** `concierge.demo_now` pins "today" for `make demo` and the
   tests, so sample bookings never age out. A real run uses the hotel's time zone.
3. **Reply matching.** A reply matches a request by a `[R-0007]` tag in the subject or body,
   then by `In-Reply-To` against recorded Message-IDs, then by sender (provider address or
   guest address) when exactly one request is open for that sender. Two open requests and
   no tag means `needs_human`.
4. **Chase tickler in shadow.** In shadow nothing is sent, so no Message-ID exists. The
   chase task is created when a person approves the provider request (flagged `shadow`),
   so the chase can be rehearsed. In live mode it is created after the real send.
5. **Chase counting.** The core task is created with `max_follow_ups = max_follow_ups + 1`
   so it does not flip to `escalated` before the second chase has had its 24 hours. The
   third time it is due, the agent opens an `escalation` item instead.
6. **Declined provider.** The agent tries the next approved provider in the same category
   that was not tried yet, and drafts a new request. None left means `needs_human`.
7. **Draft promises.** A guest draft that says "confirmed", "booked" or "guaranteed" before
   the provider confirmed is held as `needs_human` (`promise_check`).
8. **Safety words** (wheelchair, medical, emergency and so on) send the email to a person
   with a suggested reply and no provider draft. The list is in `config/agent.yaml`.
9. **Date resolution.** A date the model extracts wins; else a weekday resolves to the
   matching date inside the stay (or the next one); else "on arrival" means check-in.
10. **Money.** Every amount uses `hotel.currency` (`$85.00`, `GBP 85.00`).
11. **Mailbox window.** Mail is never marked read, so the same messages come back. The agent
    asks the mailbox only for mail since the last pass that finished (the first pass looks back
    `intake.first_run_days`, 7). A pass that stops on an `interactive` prompt does not move the
    window, so waiting mail is never lost.
12. **Files the agent removes.** Only its own: its claims and its done files older than
    `handoff.retention_days`. It never deletes the router's files or a mailbox message.
13. **Items with no draft** (a provider question, a reply that matches no request, an
    escalation after the chases) cannot be approved: `review.py approve` says so and points to
    `reject --reason "handled by hand"`.
14. **Go-live clears the queue.** `review.py stale` marks every un-sent draft stale; `review.py
    revive <id>` brings one back.
