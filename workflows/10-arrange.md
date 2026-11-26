# 10 - Arrange: from a guest email to two drafts

**Objective.** Turn each pre-arrival request (transfer, table, flowers or a cake, a note for
the stay) into a ready reply for the guest and a ready request for the provider, in the
review queue. Nothing is sent.

**Inputs.** New email in the mailboxes (or router files in `queue/concierge/`),
`data/imports/reservations.csv`, `knowledge/providers.yaml`.

**Cadence.** Every 5 minutes by schedule (`make schedule ARGS="--all"`), or by hand.

## Steps

1. **Run one pass.**

   ```bash
   make run
   ```

   The first lines say how work arrives, for example `intake: imap (no handoff folder)` or
   `intake: handoff (router seen 3 min ago)`. Then one line per email: the email id, its
   status, the request number (`R-0007`) and what the rules decided. The last line is the
   summary: `N items processed, N drafted, 0 sent (shadow)`.

2. **If the run stops with exit code 3,** the provider is `interactive` and a prompt is
   waiting. This is not an error.

   1. Read the prompt file named in the message (`data/pending/<id>.prompt.md`).
   2. Answer it as JSON matching the schema file next to it.
   3. Write the answer to `data/pending/<id>.answer.json`: only the JSON, no prose.
   4. Run `make run` again. Repeat until the run finishes.

   There are three kinds of prompt. `gate-*`: is this email for the concierge desk? `extract-*`:
   read the facts (category, date, time). `reply-*`: write the drafts. Use only what the
   email and the prompt say. Never invent a price, a time or a provider.

3. **Read the result.**

   ```bash
   python3 tools/review.py list
   python3 tools/review.py requests
   ```

   `requests` shows every request and where it stands (`awaiting_guest`, `awaiting_provider`,
   `confirmed`, `escalated`).

4. **Explain every `needs_human` to the concierge.** The reason is on the item
   (`python3 tools/review.py show <id>`):

   | Reason | What it means | What a person does |
   |---|---|---|
   | `no approved provider for: ...` | Nobody on the list does this | Handle it, or add a provider to `knowledge/providers.yaml` |
   | `no upcoming stay found for this sender` | No booking matched the sender or a reference | Check the sender, refresh the CSV |
   | `too close to arrange by email` | Less notice than the provider needs | Phone the provider |
   | `medical, mobility or safety words: ...` | A personal reply is needed | Reply personally |
   | `guest wrote in <lang>, not in hotel.languages` | Staff cannot read the draft | Translate or reply by hand |
   | `draft promises before the provider confirmed` | The model wrote "confirmed" too early | Edit the draft |

5. **Work the queue** with `workflows/80-review.md`.

## What the rules decide (no model)

Party size (a duration such as "for 30 minutes" is never a party size; default 2, said in
the draft), child seats, timing in this order (weekday, clock time, part of day, named
occasion), dietary words, flight number, the provider (a whole-word keyword beats a
category), the estimate, the lead time and the spend limit. Every decision is one line in
`data/logs/*.jsonl` and in the item (`_decision_log`).

## Edge cases

- The same email arrives twice (router and mailbox): one item. Both use the same `dedup_key`.
- A request that includes a table and flowers: the agent drafts the main one. A person adds
  the second, or the guest sends it as a second email.
- `--dry-run` runs everything on a throwaway copy of the database and keeps nothing.
