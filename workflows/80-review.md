# 80 - Working the review queue

**Objective.** A person looks at every draft and decides. Nothing reaches a guest or a
provider without that decision.

**Shadow means nothing leaves.** In `mode: shadow` approve, edit and reject record the
decision only. `python3 tools/review.py send` is blocked for every item, approved or not,
and the approval stays on record. Even in `mode: live`, an email goes out only after a
person approves it and `send` runs.

## Steps

1. **List what waits.**

   ```bash
   python3 tools/review.py list
   ```

   Items marked `[SAMPLE]` come from the shipped sample data. `needs_human` first: they
   carry the reasons (`workflows/10-arrange.md`). `python3 tools/review.py requests` shows the
   same work per request. `python3 tools/review.py held` lists provider drafts that wait for
   a guest's yes (they are not in `list` on purpose).

2. **Read one.** `python3 tools/review.py show <id>` prints To, Subject, Mailbox and the body,
   then the full record and its audit trail. Use the 8-character id from `list`.

3. **Decide.**

   ```bash
   python3 tools/review.py approve <id>                       # as written
   python3 tools/review.py edit <id> --body-file better.txt   # your own wording
   python3 tools/review.py reject <id> --reason "wrong provider"
   ```

   Check, in this order: the right provider, the date and time, the party size, the price
   shown as "about", no promise before the provider confirmed, the language.

4. **Teach the agent.** Each edit stores a before and after. If the same fix comes back
   twice, change the source: `knowledge/concierge.md`, `knowledge/providers.yaml` or the
   wording in `prompts/reply.md`.

5. **Send (live mode only).**

   ```bash
   python3 tools/review.py send
   ```

   It sends approved and edited drafts through the mailbox they came in on. A guest
   confirmation waits until the provider acknowledgment has gone. A PMS note is applied
   (CSV: written to `data/exports/pms_writes.csv` for a person).

## Edge cases

- `cannot do that: ...` on an illegal move (for example reject after edit): the item is
  already queued for sending. Use `retry` only for a failed send.
- A draft marked `stale` (cleared at go-live) can be brought back with
  `python3 tools/review.py revive <id>`.
- A failed send shows `failed`: fix the cause (`make doctor`), then
  `python3 tools/review.py retry <id>`.
- The router's done file for the email always shows the latest decision.
