# Inbox Concierge AI - "The Arranger"

Handles the requests guests email before they arrive: airport transfers, restaurant tables, special occasions (flowers, a cake, a room set-up), and notes for the stay.

It reads the email, finds the booking, picks a provider from **your** approved list, and
drafts two emails: the request to the provider and the reply to the guest. When the provider
answers, it drafts the confirmation. A person on your team approves every email. This repo is
a template: clone it, open Claude Code in the folder, and your own Claude sets it up with you.

This agent is one of nine in the **Inbox Engine pack**. It works on its own, or fed by the
pack's router (see [About](#about)).

- Works in 5 minutes with no accounts: `make demo` runs the whole loop on invented sample data.
- Starts in `mode: shadow`: it drafts and queues, and never sends.
- Runs on your own Claude Code subscription or your own API key. Nothing here talks to anyone else's servers.

## What it does, what it will not do, why it matters

**What it does**

> Handles the requests guests email before they arrive: airport transfers, restaurant tables, special occasions (flowers, a cake, a room set-up), and notes for the stay. It links each request to the booking, picks a provider from your approved list, drafts the request to the provider and the reply to the guest, and when the provider answers, drafts the confirmation.

**What it will not do**

> Only uses providers on your approved list; anything else goes to your concierge. Never promises a price or a time a provider has not confirmed, and never sends without your team's OK. Requests over your spend limit get the guest's yes first.

**Why it matters**

> Pre-arrival requests are easy wins for the stay and easy to drop in a busy inbox. Each one needs two emails and a follow-up, which is where they slip.

**What to expect**

> Every pre-arrival request turned into a ready guest reply and a ready provider request, tracked until the provider confirms.

On the shipped sample data, `make demo` reads 12 emails, drafts the replies, follows one
request to its confirmation, and shows which requests need a person.

## Who it is for

- Hotels, resorts and apartment operators that get pre-arrival requests by email and
  answer them by hand: any size from a 20-room inn to a 300-room hotel.
- The job it assists: the concierge or front office person who today reads each email,
  looks up the booking, finds the provider's address, writes two emails and remembers to
  chase. It replaces the lookups and the typing, not the judgment.
- Not for you if guests only reach you by phone or chat. This agent reads email.
- Not for you if you want it to send on its own. In this version a person approves every email.

## How it works

```mermaid
flowchart TD
    A[New email: router handoff or your mailbox] --> B{Machine mail, our own mail, newsletter?}
    B -- yes --> Z[skipped, reason logged]
    B -- no --> C{Is it a concierge request?}
    C -- no --> Z
    C -- yes --> D{A reply in a request thread?}
    D -- yes --> R[Provider or guest reply path]
    D -- no --> E[Link the booking]
    E --> F[Read the facts: party, timing, flight, diet]
    F --> G{Safety words, no provider, no stay, too little notice?}
    G -- yes --> N[Needs a person, with a suggested reply]
    G -- no --> H[Estimate and spend check]
    H --> I[Two drafts: provider request and guest reply]
    I --> Q[Review queue]
    R --> S[Provider confirmed: acknowledgment first, then the guest]
    Q --> T[A person approves, edits or rejects]
```

**Rules decide, the model writes.** Party size, timing, the provider, the estimate, the
notice a provider needs and your spend limit are plain code (`tools/arrange_engine.py`), so
every decision can be explained in one line and tested. The model does three jobs only:
read an email (`gate`, `extract`) and write the drafts (`reply`).

**Two modes.**

| Mode | What happens |
|---|---|
| `shadow` (default) | Reads, decides, drafts, queues. Never sends and never writes to your PMS. Approving a draft records your decision only. |
| `live` | A draft a person approved can be sent with `python3 tools/review.py send`. Every email is still a draft until then. |

**The review loop.** Every guest email and provider email is a draft in the queue. A person
approves, edits or rejects it (`python3 tools/review.py`). Your edits are stored, so you can
see what the agent keeps getting wrong.

**What runs when.**

| Workflow | Command | Cadence | Reasoning |
|---|---|---|---|
| Arrange (the main loop) | `python3 tools/run.py --once` | every 5 minutes | the model for `gate`, `extract`, `reply` |
| Chase | `python3 tools/chase.py` | hourly | the model only to write a reminder |
| Review | `python3 tools/review.py list` | whenever your team looks | none |

These cadences come from `config/agent.yaml` (`schedule:`); `make schedule ARGS="--all"`
prints the matching cron lines (see [Run it](#run-it)).

**With or without the router.** The pack has a router that reads every mailbox and hands each
email to the right agent through a shared folder (inbox-handoff/1). With `intake.mode: auto`
(the default) this agent reads the router's folder when the router is running, and reads your
mailboxes itself when it is not. Either way the same email becomes the same item.

**Sub-agents.** None. See [Sub-agents in this repo](#sub-agents-in-this-repo).

## What you need

| You need | For | Time |
|---|---|---|
| Python 3.11 or newer | everything | already there on most machines |
| A Claude Code subscription, or an Anthropic API key | the reasoning (`gate`, `extract`, `reply`) | 5 minutes |
| A mailbox that speaks IMAP and SMTP, and an app password | reading requests and (later) sending | 10 minutes |
| An export of upcoming reservations (CSV) from your PMS | linking an email to a stay | 10 minutes |
| Your list of approved providers: car service, restaurants, florist | the `knowledge/providers.yaml` file | 20 minutes with your concierge |
| About 3 hours of your team's time over a week | reviewing the first drafts in shadow | spread out |

You need none of this for `make demo`.

## Quick start (5 minutes, no credentials)

```bash
git clone <your copy of this repo> inbox-concierge-ai
cd inbox-concierge-ai
make setup
make demo
```

`make setup` creates a virtual environment, installs one small dependency set and copies the
example config. `make demo` runs the whole loop on invented data (The Marlow House, a
120-room hotel in New York, USD) with the `mock` model and the `mock` mailbox. It needs no
account and sends nothing. The clock is fixed to Tuesday 2 June 2026 so the sample bookings
never go out of date. You should see this:

```text
Inbox Concierge AI demo - 12 sample email(s), today is Tuesday 2 June 2026 (fixed clock)

Part 1: standalone intake (reads the mailbox, decides, drafts)

  email                      status      request decision
  c07-auto-reply             skipped     auto mail (Auto-Submitted: auto-replied)
  c01-transfer               dispatched  R-0001  transfer -> City Car Service, about $85 per vehicle + 1 x $15 child seat = $100
  c02-table                  dispatched  R-0002  table -> The Marlow Room (our restaurant), no charge to book
  c03-yacht                  needs_human R-0003  no approved provider for: yacht charter
  c04-car-confirms           dispatched  R-0001  City Car Service confirmed: acknowledgment first, then the guest confirmation
  c05-anniversary            dispatched  R-0004  occasion -> Petal & Co Florist, about $540 flat, held for the guest's yes
  c06-guest-yes              dispatched  R-0004  guest said yes: provider request released to review
  c08-wheelchair             needs_human R-0005  guest mentions a wheelchair; medical, mobility or safety words: wheelchair
  c09-late-arrival           dispatched  R-0006  stay_note: guest reply and PMS note drafted
  c10-too-close              needs_human R-0007  too close to arrange by email: City Car Service needs 12 h, the request is in 2.5 h
  c11-restaurant-declines    dispatched  R-0002  The Marlow Room (our restaurant) declined: request to Harbor Grill drafted
  c12-rate-question          skipped     -       gate: not a concierge request (asks for a room rate: not a concierge request)

Part 2: tracking a request until the provider answers
  A person approves the request to the next restaurant. Shadow mode records the decision; nothing is sent.
  25 hours later with no answer, the chase job drafts 1 reminder (max 2 per request, then a person takes over).

Part 3: fed by the router through the handoff folder
intake: handoff (router seen 0 min ago)
  c02-table                  dispatched  R-0001  table -> The Marlow Room (our restaurant), no charge to book
  c08-wheelchair             needs_human R-0002  guest mentions a wheelchair; medical, mobility or safety words: wheelchair
  c01-transfer               dispatched  R-0003  transfer -> City Car Service, about $85 per vehicle + 1 x $15 child seat = $100
  3 done file(s) written under data/demo/handoff/done/concierge/ and a heartbeat for the router.

4 need a person to look first (medical or mobility words, no approved provider, too little notice).
Nothing was sent: mode is shadow, and the demo never calls send().
Next: `make review` to see the drafts, or read workflows/10-arrange.md.

DEMO OK — 13 items processed, 21 drafted, 0 sent (shadow)
```

How to read it:

- **Part 1** reads 12 sample emails as a standalone agent. `c07` is an out-of-office reply and
  `c12` is a room-rate question: both are skipped, with the reason. `c01` is a car from the
  airport with a flight number and one child seat: the estimate is $85 plus $15 for the seat.
  `c03` asks for a yacht, which is not on the approved list, so a person decides.
  `c05` is flowers at $540, over the $500 limit, so the florist draft is held until the guest
  (`c06`) says yes. `c04` is the car service confirming `R-0001`: two drafts, the
  acknowledgment to the provider first and the confirmation to the guest second.
  `c11` is the restaurant declining `R-0002`: the next approved restaurant is asked.
- **Part 2** approves one provider request (a recorded decision; shadow never sends), moves the
  clock 25 hours on and runs the chase job, which drafts a reminder.
- **Part 3** feeds three emails through a handoff folder the way the router does. It writes the
  files the router reads back.

Then look at the drafts:

```bash
make run ARGS="--provider mock"      # the same sample emails into your own database
make review                          # what is waiting for a person
python3 tools/review.py requests     # every request and where it stands
python3 tools/review.py show <id>    # one draft in full: To, Subject, body
```

`make run` on a fresh clone says `SAMPLE DATA` and tags every item `[SAMPLE]`: it is reading
the shipped fixtures, not your hotel. `make clean` removes that practice data.

## Set up with Claude Code

Open `claude` in this folder. Your Claude reads `CLAUDE.md` and the workflow files and does
the work with you. Paste one prompt per phase, in this order.

**Phase 1: install and see it work.** Workflow: `workflows/00-setup.md`, steps 1 to 2.

```text
Read README.md, CLAUDE.md and workflows/00-setup.md. Run make setup and make demo, and tell me
in plain words what the demo showed. Do not change any file yet.
```

**Phase 2: describe the hotel and teach it the property.** Workflow: `workflows/00-setup.md`, steps 2 to 4.

```text
Follow workflows/00-setup.md steps 2 to 4. Ask me for the hotel name, time zone, currency and
languages, then help me fill knowledge/property.md, knowledge/faq.md, knowledge/concierge.md and
knowledge/signature.md. Then ask me for every provider I trust (car service, restaurants,
florist, the restaurant team) and write knowledge/providers.yaml. Read the list back to me
before you save it. Leave mode: shadow.
```

**Phase 3: connect the mailbox and the bookings.** Workflow: `workflows/00-setup.md`, steps 5 to 6, and `docs/integrations.md`.

```text
Follow workflows/00-setup.md steps 5 and 6. I will give you the mailbox addresses; tell me
where to put each app password in .env and never print it. Then help me export upcoming
reservations to data/imports/reservations.csv. Run make doctor and explain every line.
```

**Phase 4: first real run, answering as the model.** Workflow: `workflows/10-arrange.md`.

```text
Follow workflows/10-arrange.md with llm.provider set to interactive. Run make run. Each time
it stops for a prompt, read it, answer with only the JSON the schema asks for, and run it
again. When it finishes, show me python3 tools/review.py requests and explain every item
that needs a person.
```

**Phase 5: work the queue.** Workflow: `workflows/80-review.md`, plus `workflows/20-provider-replies.md` and `workflows/30-chase.md`.

```text
Follow workflows/80-review.md. Show me each draft in plain words: who it goes to, what it
asks, the price as "about", and anything that looks wrong. I will say approve, edit or
reject. Remind me that nothing is sent in shadow mode.
```

**Phase 6: schedule it, then decide on go live.** Workflows: `workflows/90-go-live.md`.

```text
Run make schedule ARGS="--all" and help me install the two jobs. Then read
workflows/90-go-live.md and tell me honestly which checklist items are done.
```

If Claude is unsure at any point, it is told to stop and ask you.

## Connect your systems

Each connector is one of three things. We do not say an integration exists when it does not.

| System | Adapter | Status | Env vars | Test it |
|---|---|---|---|---|
| Email | `imap` (IMAP read, SMTP send) | **universal**: works with any mail provider | `EMAIL_ADDRESS`, `EMAIL_PASSWORD`, `IMAP_HOST`, `SMTP_HOST`, `SMTP_PORT`, and the same with a `CONCIERGE_` style prefix per extra mailbox | `make doctor` (one line per mailbox) |
| Email | `gmail` | built, optional (one Google mailbox, not several) | `GOOGLE_CREDENTIALS_FILE`, `GOOGLE_TOKEN_FILE` | `make doctor` |
| Email | `mock` | universal (sample emails) | none | `make demo` |
| PMS | `csv` (a reservations export) | **universal**: works with any PMS | none | `make doctor` |
| PMS | `mock` | universal (sample bookings) | none | `make demo` |
| Shared handoff folder | filesystem | universal | none | `make doctor` (`handoff folder`) |
| Restaurant or table system | `pos` | **stub** (not used in v1; table requests go to the restaurant team by email) | none | n/a |
| Transfer, florist | none | providers are reached by email | none | n/a |

Everything else in `core/adapters/` is not used by this agent and is not tested for it.

### Email (IMAP and SMTP)

1. In `config/hotel.yaml` set `systems.email.adapter: imap`.
2. In `config/agent.yaml` list each mailbox the agent should read:

   ```yaml
   mailboxes:
     - { name: reservations, address: "reservations@example.com", env_prefix: "" }
     - { name: concierge,    address: "concierge@example.com",    env_prefix: "CONCIERGE_" }
   ```

3. Put each mailbox's credentials in `.env`. An empty `env_prefix` uses `EMAIL_ADDRESS` and
   friends; a prefix such as `CONCIERGE_` reads `CONCIERGE_EMAIL_ADDRESS`,
   `CONCIERGE_EMAIL_PASSWORD`, `CONCIERGE_IMAP_HOST` and so on, and never falls back to the
   plain ones.
4. Use an **app password** from your mail provider (Google, Microsoft and Fastmail all offer
   them), never the login password. Two-factor stays on.
5. Run `make doctor`. A bad login says so, with the fix.

How the agent treats the mailbox: it opens it **read-only**. It never marks mail as read,
never moves it and never deletes it. The mailbox stays your team's. Attachments are saved to
`data/attachments` (never opened or run) up to 15 MB each. A reply goes out from the mailbox
the email arrived on, threaded under the guest's message, and carries `knowledge/signature.md`.

### Bookings (PMS CSV)

Export upcoming reservations from your PMS and save the file as `data/imports/reservations.csv`
with at least `id, status, check_in, check_out, guest_email` (the full list is in
`docs/integrations.md`). The agent links an email to a stay by the sender's address (a stay
that starts within `concierge.lookahead_days`, 60 by default) or by a booking reference in the
text. Refresh the file before each working day. In CSV mode the agent never writes to your
PMS: a proposed stay note goes to `data/exports/pms_writes.csv` for a person to apply, and
only after approval and `mode: live`.

### The shared handoff folder

`config/agent.yaml` has `handoff.dir` (default: a folder next to this repo, named
`inbox-handoff`). The router creates it. You do nothing here unless you run the router.
`make doctor` shows whether the folder exists and whether the router is alive.

### Everything else

Anything not in the table is not built. If you need a table system or a provider API, ask
your Claude: "Read docs/integrations.md and implement the pos adapter for our system."

## Run it

```bash
make run                              # one pass: read new requests, draft, queue
make run ARGS="--limit 5"             # just the first 5 emails
make run ARGS="--dry-run"             # compute everything, keep nothing
make watch                            # keep running every 5 minutes until you stop it
python3 tools/chase.py                # draft reminders for providers that have gone quiet
make review                           # what waits for a person
python3 tools/review.py requests      # every request and its status
python3 tools/review.py held          # provider drafts waiting for a guest's yes
make report                           # what the agent did
```

**Dry run.** `--dry-run` runs every rule and every model call on a throwaway copy of the
database, so nothing it does is kept. It writes nothing to the handoff folder, the PMS or
your mailbox. It can still add lines to `data/logs` and park a prompt in `data/pending` when
the provider is `interactive`.

**The review queue.** Work it with `workflows/80-review.md`:

```bash
python3 tools/review.py list
python3 tools/review.py show <id>
python3 tools/review.py approve <id>
python3 tools/review.py edit <id> --body-file better.txt
python3 tools/review.py reject <id> --reason "wrong provider"
python3 tools/review.py send        # live mode only: sends approved drafts
```

In shadow mode `send` is blocked for every item, approved or not, and your approval stays on
record. In live mode, a guest confirmation waits until the provider acknowledgment has
been sent.

**Schedule it.** The jobs and their cadence live in `config/agent.yaml` under `schedule:`.
`make schedule ARGS="--all"` prints one ready-to-paste snippet per job. On a Mac or Linux box
with cron it prints:

```text
# job: main  cadence: */5 * * * *  (from config/agent.yaml schedule.main)
# inbox-concierge-ai-main: tools/run.py --once (*/5 * * * *)
# Install with:  crontab -e     Check with:  crontab -l
# cron runs with a bare environment, so the paths below are absolute.
*/5 * * * * cd /path/to/inbox-concierge-ai && /path/to/inbox-concierge-ai/.venv/bin/python tools/run.py --once >> /path/to/inbox-concierge-ai/data/logs/cron.log 2>&1

# job: chase  cadence: 0 * * * *  (from config/agent.yaml schedule.chase)
# inbox-concierge-ai-chase: tools/chase.py (0 * * * *)
# Install with:  crontab -e     Check with:  crontab -l
# cron runs with a bare environment, so the paths below are absolute.
0 * * * * cd /path/to/inbox-concierge-ai && /path/to/inbox-concierge-ai/.venv/bin/python tools/chase.py >> /path/to/inbox-concierge-ai/data/logs/cron.log 2>&1

```

Use `--target launchd` for a Mac that sleeps and `--target systemd` for a Linux server
(`make schedule ARGS="--all --target systemd"`). Examples are in the `scheduler` folder.

**Which model reads and writes.** Set `llm.provider` in `config/hotel.yaml`:

| Provider | What it is | Cost |
|---|---|---|
| `interactive` | Your open Claude Code session answers each prompt. You see the reasoning. Best for the first days. | Your subscription |
| `claude-code` | The `claude` command on your own login, run by the schedule. | Your subscription |
| `anthropic` | The Anthropic API with your own key. | Per token, on your account |
| `mock` | Canned answers for the demo and the tests. | None |

An honest note on the subscription: a personal Pro or Max subscription is meant for
interactive use, and Anthropic's usage policy and rate limits apply to automated use of it.
A few scheduled runs a day is a normal way to work. Pointing a busy inbox at it around the
clock is not. For production volume, use the `anthropic` provider with your own API key.
`docs/safety.md` has the longer version.

## Go live

Going live means one thing: a draft a person approved can really leave through
`python3 tools/review.py send`. Every email is still a draft until a person approves it, and
the config refuses `autonomy: send` for guest and provider email in this version.

The checklist (all of it, `workflows/90-go-live.md` has the steps):

- At least 20 requests reviewed in shadow, and your team edited fewer than 1 draft in 5.
- `make doctor` shows no `FAIL`: mailboxes, PMS and provider list all pass.
- `knowledge/providers.yaml` is your own list (no `SAMPLE providers` warning).
- `knowledge/signature.md` is edited and carries the AI-assistance line.
- `contacts.escalation_email` is set.
- Run `python3 tools/review.py stale` once, to clear the shadow-era queue so nothing old is sent.
- Then set `mode: live` in `config/hotel.yaml`.

What changes: `send` works for approved items; the chase job opens its reminders when a
provider request is really sent; the sent message id is shared with the router so the
provider's answer finds its way back here. What does not change: the rules, the approved
list, the review step.

**Kill switch.** Set `mode: shadow` (or `AGENT_MODE=shadow` in `.env`). Every send stops on the
next pass.

## Guardrails and safety

The full text is in `docs/safety.md`. In short:

**It never**

- sends anything in `mode: shadow`, approved or not;
- sends an email a person has not approved, in any mode (the config refuses `send`);
- uses a provider that is not on your approved list (`knowledge/providers.yaml`);
- states a price or a time a provider has not confirmed (drafts say "about", and a draft that
  says "confirmed" too early is held for a person);
- engages a provider before the guest says yes, when the estimate is over your limit
  (`concierge.guest_confirm_above`, 500 in your currency by default);
- tells the guest before the provider: the acknowledgment to the provider goes first;
- handles medical, mobility or safety needs on its own (a list of words in
  `concierge.escalate_words` sends the email to a person);
- arranges something at less notice than the provider needs;
- replies in a language your team cannot read (it drafts in your default language and flags it);
- touches the mailbox: no mark as read, no move, no delete.

**It escalates to a person when**

| Reason shown | Example |
|---|---|
| `no approved provider for: ...` | a yacht day |
| `no upcoming stay found for this sender` | the sender's address matches no booking |
| `too close to arrange by email` | a car needed in 2 hours |
| `medical, mobility or safety words: ...` | a wheelchair-accessible car |
| a provider asks a question, or a reply matches no open request | any |
| no answer after two chases | the provider went quiet |

**Data.** Everything is stored in `data/` inside this folder (a SQLite database, logs, attachments).
There is no cloud service behind this repo and no telemetry. With the `anthropic` or
`claude-code` provider, the email text and your property facts go to Anthropic to be read or
written. With `mock` or `interactive`, nothing leaves your machine except through your own
Claude session. Card numbers and IBANs are masked on the way in (`core/redact.py`), and cannot
be switched off. The shared handoff folder holds redacted guest emails: give it the access
rules of your mailbox.

**Telling guests they are talking to AI (EU AI Act, Article 50).** Keep this line at the end of
`knowledge/signature.md`; it is added to every email the agent drafts:

> This email was prepared with AI assistance and checked by our team.

## Sub-agents in this repo

None. Inbox Concierge AI has no folded sub-agents and no coach layer. Its sister agents are
separate repos that share the handoff folder: see [About](#about).

## Customizing

| You want to change | Edit |
|---|---|
| Which providers it may use, their prices and notice | `knowledge/providers.yaml` |
| How it speaks, what it arranges, what it refuses | `knowledge/concierge.md` |
| Facts about your property | `knowledge/property.md`, `knowledge/faq.md` |
| The sign-off and AI line | `knowledge/signature.md` |
| How it reads and writes | `prompts/gate.md`, `prompts/extract.md`, `prompts/reply.md` (plain text) |
| The spend limit, chase timing, words that need a person | `config/agent.yaml` (`concierge:` block) |
| Which mailboxes it reads | `config/agent.yaml` (`mailboxes:`) |
| A new language | add it to `hotel.languages` in `config/hotel.yaml`; the first one is the default |
| How often it runs | `config/agent.yaml` (`schedule:`), then `make schedule ARGS="--all"` |

Rules you cannot change in this version: `autonomy` stays `draft`, `concierge.trusted_only`
stays `true`, card masking stays on.

Adding a category (for example spa treatments): add the word to the `category` list in
`prompts/schemas/extract.json`, give a provider that category in `knowledge/providers.yaml`,
and ask your Claude to add a test beside the others in `tests`.

## Troubleshooting and FAQ

`workflows/99-troubleshooting.md` has the full table. The common ones:

**`make demo` does not end with `DEMO OK`.** Run `make setup` first, and check `python3 -V`
shows 3.11 or newer.

**`make run` stops and prints a prompt path (exit code 3).** The provider is `interactive`.
This is not an error: your Claude answers the prompt in `data/pending` and you run it again.

**Everything says `no upcoming stay found`.** The booking export is old or its columns do not
match: refresh `data/imports/reservations.csv` and run `make doctor`.

**`config error: autonomy.guest_reply: 'send' is not allowed`.** That is on purpose. Set it back to `draft`.

**`blocked: send_email - mode is shadow`.** Working as designed. See [Go live](#go-live).

**A provider reply stays with a person.** The agent matches a reply by the `[R-0007]` tag in
the subject, the thread, or the provider's address. If a provider rewrites the subject and
has two open requests, it cannot tell which. Reply by hand.

**Why is the provider draft not in `make review`?** It is held for the guest's yes:
`python3 tools/review.py held`.

**Can it use a provider the guest names?** No. A guest's wish is not an approval. Add the
provider to your list first, or handle it by hand.

**Does it use the router?** Only if the router is running. `make doctor` says which intake it chose.

**Where is everything it decided?** `data/logs/*.jsonl` (one line per decision) and
`python3 tools/review.py show <id>`.

## Measuring the benefit

Two weeks before you start, time ten pre-arrival requests by hand: minutes from the email
arriving to both emails sent. That is your baseline. Then watch:

| Measure | Where |
|---|---|
| Requests handled, by category and status | `make report` |
| Share that needed a person, and the top reasons | `make report` |
| Drafts your team edited before sending | `make report` (the number to watch before go live) |
| Hours from draft to send | `make report`, once live |
| Requests that went quiet | `python3 tools/review.py requests` (status `escalated`) |
| Minutes per request, after | your own stopwatch on ten requests |

`make report` shows what the agent did. It does not know how long the work took before, so
the comparison is yours to make. More in `docs/benefits.md`.

## About

Built by [TH1](https://th1.ai). License: MIT (see `LICENSE`). Want it run for you? Visit
[th1.ai](https://th1.ai).

### Other agents in the pack

This repo is part of the Inbox Engine pack: 1 router and 8 agents that share one handoff folder
(contract inbox-handoff/1, implemented in `tools/handoff.py`). Each repo also works on its own.

| Repo | Job |
|---|---|
| [inbox-router-ai](https://github.com/th1-ai/inbox-router-ai) | reads every mailbox and hands each email to the right agent |
| [inbox-enquiry-ai](https://github.com/th1-ai/inbox-enquiry-ai) | answers rate and availability emails with a priced quote draft |
| [inbox-groups-ai](https://github.com/th1-ai/inbox-groups-ai) | turns group and corporate requests into priced group quotes |
| [inbox-events-ai](https://github.com/th1-ai/inbox-events-ai) | drafts wedding and meeting proposals |
| [inbox-changes-ai](https://github.com/th1-ai/inbox-changes-ai) | date changes, cancellations and small booking edits, policy checked first |
| [inbox-ota-ai](https://github.com/th1-ai/inbox-ota-ai) | matches Booking.com and Expedia notification emails to the PMS |
| [inbox-follow-up-ai](https://github.com/th1-ai/inbox-follow-up-ai) | follows up quotes nobody answered, on day 2 and day 5 |
| [inbox-invoices-ai](https://github.com/th1-ai/inbox-invoices-ai) | routes supplier bills to accounts |

**How they connect.** Clone the repos side by side in one parent folder, so that
inbox-router-ai, inbox-enquiry-ai and the others sit next to each other. They all default to the
same shared folder, inbox-handoff next to them (`handoff.dir` in `config/agent.yaml`), which the
router creates with its own handoff-init step. The router writes work there and each agent takes its
own share. When the router is not running, an agent falls back to its own intake (`intake.mode: auto`).

**Changelog.** 0.1.0: first release of the template.
