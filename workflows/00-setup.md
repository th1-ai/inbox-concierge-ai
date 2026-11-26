# 00 - First-time setup

**Objective.** Take a fresh clone to a working agent in `mode: shadow`: configured, connected
to a mailbox and a booking export, and proven on the sample data. Nothing is sent at any
point in this workflow.

**You (Claude) do this with the hotel's concierge or front office lead.** Ask for the few
facts only they have. Do not guess an email address or a provider.

## Steps

1. **Install and prove it works with no credentials.**

   ```bash
   make setup
   make demo
   ```

   `make demo` must end with a line that starts `DEMO OK`. If it does not, stop and read
   `workflows/99-troubleshooting.md`.

2. **Describe the hotel.** Edit `config/hotel.yaml` (created by `make setup`): `hotel.name`,
   `hotel.timezone`, `hotel.currency`, `hotel.languages` (the first one is the default reply
   language), `hotel.email`, and `contacts.escalation_email`. Leave `mode: shadow`.

3. **Teach it the property.** Copy and fill in the knowledge files. Ask the concierge for each.

   ```bash
   cp knowledge/property.example.md knowledge/property.md
   cp knowledge/faq.example.md knowledge/faq.md
   cp knowledge/concierge.example.md knowledge/concierge.md
   cp knowledge/signature.example.md knowledge/signature.md
   ```

4. **Write the approved provider list.** This is the most important file.

   ```bash
   cp knowledge/providers.example.yaml knowledge/providers.yaml
   ```

   Replace the four sample providers with the hotel's own: the car service, partner
   restaurants, the florist, and the in-house restaurant team (an internal address).
   For each: `key`, `name`, `email`, `categories`, `keywords`, `unit`, `price`,
   `lead_time_hours`, `language`. Prices are in `hotel.currency`. Read the file back to the
   concierge and ask: "Is this everyone you would trust with a guest request?" The agent
   uses only these providers.

5. **Connect the mailboxes.** In `config/hotel.yaml` set `systems.email.adapter: imap`. In
   `config/agent.yaml` list each mailbox under `mailboxes:` (name, address, `env_prefix`).
   Put the credentials in `.env` (app passwords only, never the login password). See
   `docs/integrations.md`. Do not print or paste any password.

6. **Connect the bookings.** Set `systems.pms.adapter: csv`. Ask the front office for an export of
   upcoming reservations and save it as `data/imports/reservations.csv`
   (columns in `docs/integrations.md`). Refresh it before each working day.

7. **Choose how the agent thinks.** Keep `llm.provider: interactive` for the first runs: each
   decision is a prompt you answer, so the hotel sees the reasoning and pays nothing extra.
   See `workflows/10-arrange.md` for how to answer. Move to `claude-code` or `anthropic`
   later (`README.md`, section 9).

8. **Choose how work arrives.** Leave `intake.mode: auto`. The agent reads the router's
   handoff folder when the router is running and its own mailboxes otherwise.

9. **Check everything.**

   ```bash
   make doctor
   ```

   A `FAIL` line has a fix hint. `warn` for the signature or the sample provider list means
   steps 3 or 4 are not finished. Fix them before the first real run.

10. **First pass without writing anything.**

    ```bash
    make run ARGS="--dry-run"
    ```

    Then a real pass (still shadow, drafts only): `make run`. Continue with
    `workflows/10-arrange.md`.

## Edge cases

- `config error:` with a path and a line: a YAML indentation problem. Two spaces, no tabs.
  Compare with the `.example.yaml` next to it.
- `knowledge/providers.yaml not found` on a real run: step 4 was skipped.
- A mailbox login fails: it is almost always a normal password where an app password is needed.
- The hotel has one mailbox only: list one entry under `mailboxes:`.
