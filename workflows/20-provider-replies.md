# 20 - Provider and guest replies

**Objective.** When a provider (or the guest) answers an earlier email, move the request
forward and draft the next email. Provider hears first.

**How a reply is matched to its request.** In this order: the `[R-0007]` tag that every
subject carries, then `In-Reply-To` against Message-IDs we sent, then a provider address
with exactly one open request, then (for guests) the guest address with exactly one open
request. Two candidates and no tag: the item is `needs_human` ("matches no open request").

## What happens, by answer

| Who | Answer | The agent drafts | Request becomes |
|---|---|---|---|
| Provider | `confirmed` | 1. acknowledgment to the provider, 2. confirmation to the guest (held until 1 is sent) | `confirmed` |
| Provider | `declined` | a request to the next approved provider in the same category not yet tried, plus a short note to the guest | `awaiting_provider` (or `awaiting_guest` over the spend limit) |
| Provider | `declined`, nobody left | a holding reply for the guest, item `needs_human` | `escalated` |
| Provider | `question` or unclear | nothing: a person answers | unchanged |
| Guest | `yes` on a held request | nothing new: the held provider draft joins the queue | `awaiting_provider` |
| Guest | `no` | nothing: the held draft is dropped | `declined` |
| Guest | thanks | nothing | unchanged |
| Guest | adds details or asks | nothing: a person reads it | unchanged |

The confirmation to the guest uses only the time and the price the provider wrote. If the
provider gave no price, the draft does not name one.

## Steps

1. `make run` (replies arrive like any other email).
2. `python3 tools/review.py list`: acknowledgment first, confirmation second.
3. Approve the acknowledgment, then the confirmation. After go-live, `review.py send`
   sends the acknowledgment first, and keeps the confirmation waiting until it has gone.
4. `python3 tools/review.py requests` shows the request as `confirmed`.

## Edge cases

- The provider confirms a different time or price than the guest was told: the confirmation
  states the provider's time and price. Read it before approving.
- A provider writes from an address that is not in `knowledge/providers.yaml`: the reply is
  `needs_human` ("the sender is neither the guest nor an approved provider").
- A held draft never shows in `make review`. Use `python3 tools/review.py held` to list it.
