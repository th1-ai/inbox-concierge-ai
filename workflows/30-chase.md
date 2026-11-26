# 30 - Chase providers that have not answered

**Objective.** A provider request that gets no answer must not be forgotten.

**Cadence.** Hourly (`python3 tools/chase.py`).

## Rules

- A chase task opens when a provider request is sent. In `mode: shadow` nothing is sent, so
  it opens when a person approves the provider request (the task is flagged `shadow`), which
  lets you rehearse the whole loop.
- After `concierge.chase_after_hours` (24) without an answer, the job drafts a short
  reminder for a person to approve. It never sends one.
- At most `concierge.max_follow_ups` (2) reminders. The next time it is due, the job opens
  an `escalation` item (`needs_human`) and stops: call the provider or pick another one.
- A reminder still waiting in the queue blocks the next one.
- A provider answer, or a guest "no", closes the task.

## Steps

1. `python3 tools/chase.py` (or let the schedule run it). The summary line shows what it drafted.
2. `python3 tools/review.py list --kind provider_request` and look for stages `chase1`, `chase2`.
3. Approve, edit or reject like any draft (`workflows/80-review.md`).
4. An `escalation` item names the request: `python3 tools/review.py requests`.

## Edge cases

- The chase asks the same provider. If the provider has gone quiet, reject the reminder and
  ask the concierge to move the request by hand; add the provider's problem to the notes.
- `--dry-run` shows what would be drafted and keeps nothing.
