# 99 - Troubleshooting

Read the whole message first: the tools say what to fix. Fix the cause, re-run, then add what
you learned to this file.

| Symptom | Likely cause | Fix |
|---|---|---|
| `make demo` does not print `DEMO OK` | `make setup` was not run, or Python is older than 3.11 | `make setup`, then `python3 -V` |
| Exit code 3 from `make run` | An `interactive` prompt is waiting. Not an error | Answer it (`workflows/10-arrange.md`) and run again |
| `config error: ... line N` | YAML indentation (two spaces, no tabs) | Compare with the `.example.yaml` |
| `config error: autonomy.guest_reply: 'send' is not allowed` | `send` was set for a guest or provider email | Set it to `draft`. This is a v1 rule |
| `knowledge/providers.yaml not found` | Real run without your provider list | `cp knowledge/providers.example.yaml knowledge/providers.yaml` and edit |
| `handoff folder ../inbox-handoff not found: run inbox-router-ai setup or set intake.mode: imap` | `intake.mode: handoff` and no folder | Create it with the router, or set `intake.mode: auto` |
| Every request says `no upcoming stay found` | CSV stale or wrong columns | Refresh `data/imports/reservations.csv`; `make doctor` |
| Everything is `needs_human` and dates look odd | Sample clock: `concierge.demo_now` applies while the PMS is `mock` | Connect the PMS (`csv`) |
| A reply stays `needs_human` ("matches no open request") | No tag, no thread, or two open requests | Reply by hand; ask providers to keep the subject |
| `mailbox concierge` FAIL in `make doctor` | Missing `CONCIERGE_*` variables | Fill `.env` (`docs/integrations.md`) |
| `blocked: send_email - mode is shadow` | Working as designed | `workflows/90-go-live.md` |
| Same email twice | It is one item. The router and the mailbox share one `dedup_key` | Nothing to fix |
| A held provider draft is missing from `make review` | It waits for the guest's yes | `python3 tools/review.py held` |
| Tests fail after editing `config/agent.yaml` | They should not: tests use the `.example` files | Run `make test` from the repo root |

Logs: `data/logs/*.jsonl`, one line per decision with the run id.
Reset everything local (not your config): `make clean`.
