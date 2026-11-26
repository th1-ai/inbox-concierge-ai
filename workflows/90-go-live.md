# 90 - Shadow to live

**Objective.** Let approved drafts really leave. Every guest and provider email stays a
draft that a person approves; going live only means `review.py send` is no longer blocked.

## Checklist (all must be true)

- [ ] At least 20 requests reviewed in shadow (`python3 tools/report.py`).
- [ ] Edit rate below 20 % over the last 20 decisions (the report shows "edited before sending").
- [ ] `make doctor` shows no `FAIL`, and the mailbox and PMS checks pass.
- [ ] `knowledge/providers.yaml` is the hotel's own list (no `SAMPLE providers` warning).
- [ ] `knowledge/signature.md` exists and is edited, with the AI-assistance line for guests.
- [ ] `contacts.escalation_email` is set in `config/hotel.yaml`.
- [ ] The concierge has seen at least one `needs_human` of each kind and knows what to do.
- [ ] The concierge knows the kill switch (below).

## Steps

1. **Clear the shadow-era queue** so nothing old is sent by surprise:

   ```bash
   python3 tools/review.py stale
   ```

2. Set `mode: live` in `config/hotel.yaml`. Keep `autonomy` at `draft` (the config refuses `send`).
3. `make run`, review, approve one real request, then `python3 tools/review.py send`.
4. Watch the first day. `python3 tools/report.py` shows what was sent and edited.

## What changes in live

Approved emails are sent through `review.py send` (a person still approves each one). The
chase task opens when a provider request is really sent. The sent Message-ID is written to
`threads/` in the shared folder, so the router returns the provider's answer to this agent.
Nothing else changes: the rules, the approved list and the review step are the same.

## Kill switch

Set `mode: shadow` in `config/hotel.yaml` (or `AGENT_MODE=shadow` in `.env`). Every send stops
on the next pass. Remove the schedule if you want the agent to stop reading as well.
