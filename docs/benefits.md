# The business case

## The problem

Pre-arrival requests are easy wins for the stay and easy to drop in a busy inbox. Each one
needs two emails and a follow-up, which is where they slip. A guest who asks for an airport
car in March and hears nothing until the day arrives has already formed an opinion of the stay.

## What changes

Every pre-arrival request is turned into a ready guest reply and a ready provider request,
tracked until the provider confirms. Your team keeps the judgment (is this provider right,
is this price fair, is this guest a VIP) and loses the typing, the lookups and the remembering.

| Today | With Inbox Concierge AI |
|---|---|
| Someone reads the email, finds the booking, finds the provider's address, writes two emails | The request, the booking, the provider and both drafts are ready; a person checks and approves |
| A provider that does not answer is noticed when the guest asks | A reminder is drafted after 24 hours, and a person is told after two |
| A confirmation reaches the guest before the provider knows | The provider is acknowledged first, then the guest is told |
| A large spend is agreed with the provider before the guest | Over your limit, the guest says yes first |

## What to measure

Measure before you start, for two weeks, with a simple tally by hand. Then compare with
`make report`.

| Measure | How | Where it shows |
|---|---|---|
| Staff time per pre-arrival request | Minutes per request, sampled by hand (stopwatch for 10 requests) | Not measured by the agent: you time it |
| Requests handled | Count of requests by category and status | `python3 tools/report.py` (requests) |
| Share needing a person from the start | `needs_human` over all requests, and the top reasons | `report.py` (reasons) |
| Edit rate | Drafts your team changed before sending | `report.py` (edited before sending) |
| Time from draft to send | Hours between the draft and the send | `report.py` (draft to send), once live |
| Requests that went quiet | `escalated` after the chases | `python3 tools/review.py requests` |

The agent reports what it did. It does not know how long the same work took before.

## Honest caveats

- **Savings come only after go-live.** In shadow nothing is sent, so the team still does the
  sending. The time saved is typing and lookups; the first weeks also add review time.
- **The estimate is a rule, not a quote.** Prices come from your provider list. A provider's
  real price can differ; the agent shows "about" until the provider confirms.
- **Quality follows your list.** A thin `knowledge/providers.yaml` means more
  `needs_human`. Add a provider whenever the same request keeps arriving with no match.
- **Some requests should stay human.** Medical, mobility and safety requests, and anything
  at short notice, are routed to a person on purpose.
- **The roster's ROI figure is illustrative.** This page does not repeat it. Use your own tally.
