#!/usr/bin/env python3
"""tools/doctor.py - is Inbox Concierge AI configured and reachable right now?

    make doctor
    python3 tools/doctor.py

Runs the generic core.doctor checks (python, deps, config, .env, hotel identity, mode,
llm provider, every adapter, the store, knowledge) plus the concierge ones: the approved
provider list, the autonomy lock, the intake mode and handoff folder, every mailbox's
own credentials, the prompts, and the signature file. Exits 0 when everything passed,
1 when a FAIL line needs fixing. Never a traceback.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, Settings, load_settings, repo_root  # noqa: E402
from core.doctor import FAIL, PASS, WARN, Check, print_table, run_checks  # noqa: E402

from tools import arrange as A  # noqa: E402
from tools import arrange_engine as eng  # noqa: E402
from tools import handoff as hand  # noqa: E402
from tools import intake  # noqa: E402

PROMPTS = ("gate", "extract", "reply")


def check_config_rules(settings: Settings) -> Check:
    try:
        A.validate_agent_config(settings)
    except ConfigError as exc:
        return Check("autonomy lock", FAIL, str(exc), "Fix config/agent.yaml.")
    return Check("autonomy lock", PASS, "every guest and provider email stays a draft")


def check_providers(settings: Settings) -> Check:
    try:
        providers, sample = A.load_providers(settings)
    except ConfigError as exc:
        return Check("approved providers", FAIL, str(exc).splitlines()[0],
                     "cp knowledge/providers.example.yaml knowledge/providers.yaml, then edit it.")
    problems = eng.validate_providers(providers)
    if problems:
        return Check("approved providers", FAIL, problems[0] + (f" (+{len(problems) - 1} more)"
                     if len(problems) > 1 else ""), "Fix knowledge/providers.yaml.")
    if sample:
        return Check("approved providers", WARN, f"{len(providers)} SAMPLE providers (the shipped example)",
                     "Copy knowledge/providers.example.yaml to knowledge/providers.yaml and "
                     "list the providers you approve.")
    return Check("approved providers", PASS, f"{len(providers)}: " + ", ".join(p.key for p in providers))


def check_intake(settings: Settings) -> Check:
    try:
        mode, reason = hand.describe_intake(settings)
    except hand.HandoffError as exc:
        return Check("intake", FAIL, str(exc), "Create the folder with inbox-router-ai, "
                     "or set intake.mode: auto or imap in config/agent.yaml.")
    return Check("intake", PASS, f"{mode} ({reason})")


def check_handoff_folder(settings: Settings) -> Check:
    root = hand.handoff_dir(settings)
    configured = hand.config(settings)["dir"]
    if not root.is_dir():
        return Check("handoff folder", PASS if settings.agent_get("intake.mode") == "imap" else WARN,
                     f"{configured} not found (fine when this agent runs alone)",
                     "Run inbox-router-ai setup to create it, or leave intake.mode: auto.")
    contract = root / "CONTRACT"
    if not contract.is_file() or contract.read_text(encoding="utf-8").strip() != hand.CONTRACT:
        return Check("handoff folder", FAIL, f"{configured}/CONTRACT is not {hand.CONTRACT}",
                     "The folder belongs to another contract version. Do not write to it.")
    return Check("handoff folder", PASS, f"{configured} ({hand.CONTRACT})")


def check_mailboxes(settings: Settings) -> list[Check]:
    if settings.systems.email.adapter != "imap":
        return [Check("mailboxes", PASS if settings.systems.email.adapter == "mock" else WARN,
                      f"adapter {settings.systems.email.adapter}: the mailboxes: list is used by imap only")]
    out = []
    for box, adapter in intake._adapters(settings):
        result = adapter.ping()
        label = f"mailbox {box.get('name', '?')}"
        out.append(Check(label, PASS if result.ok else FAIL, result.detail, result.fix_hint))
    return out


def check_prompts(settings: Settings) -> Check:
    missing = [f"prompts/{n}.md" for n in PROMPTS if not (repo_root() / "prompts" / f"{n}.md").is_file()]
    missing += [f"prompts/schemas/{n}.json" for n in PROMPTS
                if not (repo_root() / "prompts" / "schemas" / f"{n}.json").is_file()]
    if missing:
        return Check("prompts", FAIL, f"missing {', '.join(missing)}", "Restore them from git.")
    return Check("prompts", PASS, "gate, extract and reply (+ schemas) present")


def check_signature(settings: Settings) -> Check:
    if (repo_root() / "knowledge" / "signature.md").is_file():
        return Check("signature", PASS, "knowledge/signature.md present")
    return Check("signature", WARN, "knowledge/signature.md not found (only the example)",
                 "cp knowledge/signature.example.md knowledge/signature.md and edit it before go-live. "
                 "It carries the AI-assistance line for guests.")


def main() -> int:
    try:
        settings = load_settings()
    except ConfigError as exc:
        checks = run_checks(None) + [Check("config", FAIL, str(exc),
                                           "Fix config/hotel.yaml or config/agent.yaml.")]
        return print_table(checks, title="Inbox Concierge AI - doctor")
    checks = run_checks(settings, extra=[check_config_rules, check_providers, check_intake,
                                         check_handoff_folder, check_mailboxes, check_prompts,
                                         check_signature])
    return print_table(checks, title="Inbox Concierge AI - doctor")


if __name__ == "__main__":
    raise SystemExit(main())
