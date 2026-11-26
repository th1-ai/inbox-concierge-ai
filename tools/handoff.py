"""tools/handoff.py - the inbox-handoff/1 folder contract (same module in all 9 repos).

Every agent in the Inbox Engine pack works alone (it reads its own mail) or fed by
the router (it reads files the router wrote). This module is the only code that
touches the shared folder. Public functions, the same in every repo:

    dedup_key(msg, mailbox_address)         16 hex chars, identical in all repos
    resolve_intake(settings)                "handoff" | "imap"
    write_heartbeat(code)                   agents/<code>.heartbeat.json
    claim_email(dedup_key, owner, handoff_id) -> bool      exclusive claims/<key>.json
    claim_next(code) -> list[Handoff]       rename queue/<code>/ -> claimed/<code>/
    finish(handoff, result)                 done/<code>/<date>/<id>.json
    return_to_router(handoff, reason)       returned/<id>.json
    register_thread(message_id, agent, item_id, quote_id)  threads/<thread_key>.json
    write_quote(quote) / read_quotes(status) / update_quote(quote_id, **fields)

Rules kept here: every write is atomic (tmp/ then os.replace), claims use O_EXCL,
a file with another `contract` value is left alone, and `--dry-run` writes nothing.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

CONTRACT = "inbox-handoff/1"
SLUG = "inbox-concierge-ai"
VERSION = "0.1.0"

DEFAULTS = {"dir": "../inbox-handoff", "router_stale_minutes": 15, "agent_stale_minutes": 60,
            "claim_timeout_minutes": 30, "ttl_hours": 4, "max_hops": 2, "retention_days": 30}


class HandoffError(RuntimeError):
    """A readable, one-line problem with the shared folder."""


# --------------------------------------------------------------------------
# the `result` object (spec 12.5). This block is byte-identical in all 9 repos.
# --------------------------------------------------------------------------
RESULT_KEYS = ("outcome", "by", "item_id", "review_status", "summary", "quote_id", "at")
OUTCOMES = ("drafted", "sent", "needs_human", "skipped", "failed")


def normalize_result(result: dict | None, by: str, at: str) -> dict:
    """Every key of spec 12.5 present; `item_id` is the core.store id as a string ("" = none).

    Unknown extra keys are kept. `at` is the time of this result.
    """
    out = {"outcome": "drafted", "by": by, "item_id": "", "review_status": "",
           "summary": "", "quote_id": "", **dict(result or {})}
    out["by"] = str(out.get("by") or by)
    out["item_id"] = "" if out.get("item_id") is None else str(out["item_id"])
    out["review_status"] = str(out.get("review_status") or "")
    out["summary"] = str(out.get("summary") or "")
    out["quote_id"] = str(out.get("quote_id") or "")
    out["at"] = at
    return out


def returned_result(reason: str, by: str, at: str) -> dict:
    """The `result` of a returned file: outcome `skipped`, the reason in `summary`."""
    return normalize_result({"outcome": "skipped", "review_status": "skipped",
                             "summary": reason[:300]}, by, at)


def forced_dir(settings: Any) -> str:
    """`INBOX_HANDOFF_DIR` from the environment wins over `handoff.dir`; ignored in `make demo`."""
    if getattr(settings, "demo", False):
        return ""
    return os.environ.get("INBOX_HANDOFF_DIR", "").strip()


@dataclass
class Handoff:
    """One handoff file plus where it lives. `data` keeps unknown keys on rewrite."""

    data: dict
    path: Path | None = None
    code: str = ""

    @property
    def handoff_id(self) -> str:
        return str(self.data.get("handoff_id", ""))

    @property
    def dedup_key(self) -> str:
        return str(self.data.get("dedup_key", ""))

    @property
    def email(self) -> dict:
        return self.data.get("email") or {}

    @property
    def route(self) -> dict:
        return self.data.get("route") or {}


# --------------------------------------------------------------------------
# settings, paths, time
# --------------------------------------------------------------------------
def _settings(settings: Any = None) -> Any:
    if settings is not None:
        return settings
    from core.config import load_settings
    return load_settings()


def config(settings: Any = None) -> dict:
    """The `handoff:` block of config/agent.yaml over the contract defaults."""
    block = _settings(settings).agent_get("handoff", {}) or {}
    return {**DEFAULTS, **(block if isinstance(block, dict) else {})}


def handoff_dir(settings: Any = None) -> Path:
    """The shared folder. A relative `handoff.dir` starts at the repo root."""
    from core.config import repo_root
    path = Path(forced_dir(_settings(settings)) or str(config(settings)["dir"])).expanduser()
    return path.resolve() if path.is_absolute() else (repo_root() / path).resolve()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: datetime | None = None) -> str:
    return (moment or _now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_stamp(value: str) -> datetime | None:
    try:
        return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _local_date(settings: Any) -> str:
    try:
        from zoneinfo import ZoneInfo
        return _now().astimezone(ZoneInfo(settings.hotel.timezone)).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001 - an odd zone name must not stop a done file
        return _now().strftime("%Y-%m-%d")


def _warn(message: str) -> None:
    print(f"handoff: {message}", file=sys.stderr)


# --------------------------------------------------------------------------
# keys (identical in all 9 repos)
# --------------------------------------------------------------------------
def _get(msg: Any, *names: str) -> str:
    for name in names:
        value = msg.get(name) if isinstance(msg, dict) else getattr(msg, name, None)
        if value:
            return str(value)
    return ""


def _bare_id(message_id: str) -> str:
    return (message_id or "").strip().strip("<>").strip().lower()


def dedup_key(msg: Any, mailbox_address: str) -> str:
    """First 16 hex chars of sha256(mailbox + newline + Message-ID without < >).

    With no Message-ID header: sha256(from + subject + received_at + body[:500]).
    """
    message_id = _bare_id(_get(msg, "message_id_header", "message_id"))
    if message_id:
        raw = f"{(mailbox_address or '').lower()}\n{message_id}"
    else:
        raw = "\n".join([_get(msg, "from_email").lower(), _get(msg, "subject"),
                         _get(msg, "received_at"), _get(msg, "body_text", "body")[:500]])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def thread_key(message_id: str) -> str:
    return hashlib.sha256(_bare_id(message_id).encode("utf-8")).hexdigest()[:16]


def handoff_id_for(key: str, hop: int = 1) -> str:
    return f"ho_{key}_{hop}"


# --------------------------------------------------------------------------
# atomic file helpers
# --------------------------------------------------------------------------
def _write_json(root: Path, target: Path, obj: dict, settings: Any) -> bool:
    """tmp/ + fsync + os.replace. Returns False (and writes nothing) on --dry-run."""
    if getattr(settings, "dry_run", False):
        return False
    tmp_dir = root / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"{target.name}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, target)
    return True


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _contract_ok(data: dict, path: Path) -> bool:
    if data.get("contract") != CONTRACT:
        _warn(f"{path.name} has contract {data.get('contract')!r}, not {CONTRACT}; left untouched")
        return False
    return True


# --------------------------------------------------------------------------
# intake mode
# --------------------------------------------------------------------------
def describe_intake(settings: Any = None) -> tuple[str, str]:
    """(mode, reason). `handoff` mode with no folder raises HandoffError."""
    settings = _settings(settings)
    mode = str(settings.agent_get("intake.mode", "auto") or "auto")
    configured = str(config(settings)["dir"])
    root = handoff_dir(settings)
    if mode == "imap":
        return "imap", "intake.mode is imap"
    contract = root / "CONTRACT"
    folder_ok = contract.is_file() and contract.read_text(encoding="utf-8").strip() == CONTRACT
    if mode == "handoff":
        if not root.is_dir():
            raise HandoffError(f"handoff folder {configured} not found: run inbox-router-ai "
                               f"setup or set intake.mode: imap")
        return "handoff", "intake.mode is handoff"
    if not folder_ok:
        return "imap", "no handoff folder"
    beat = _read_json(root / "router.heartbeat.json") or {}
    seen = _parse_stamp(beat.get("at", ""))
    if seen is None:
        return "imap", "router heartbeat missing"
    minutes = (_now() - seen).total_seconds() / 60
    if minutes > float(config(settings)["router_stale_minutes"]):
        return "imap", f"router last seen {int(minutes)} min ago"
    return "handoff", f"router seen {int(minutes)} min ago"


def resolve_intake(settings: Any = None) -> str:
    """`handoff` or `imap`. The choice and its reason are printed on every pass."""
    mode, reason = describe_intake(settings)
    print(f"intake: {mode} ({reason})")
    return mode


# --------------------------------------------------------------------------
# heartbeat, claims
# --------------------------------------------------------------------------
def write_heartbeat(code: str, settings: Any = None) -> bool:
    """Rewrite agents/<code>.heartbeat.json. Skipped when the folder does not exist yet."""
    settings = _settings(settings)
    root = handoff_dir(settings)
    if not root.is_dir():
        return False
    return _write_json(root, root / "agents" / f"{code}.heartbeat.json",
                       {"at": _stamp(), "slug": SLUG, "version": VERSION,
                        "mode": settings.mode}, settings)


def claim_owner(key: str, settings: Any = None) -> str:
    claim = _read_json(handoff_dir(_settings(settings)) / "claims" / f"{key}.json")
    return str((claim or {}).get("owner", ""))


def claim_email(key: str, owner: str, handoff_id: str = "", settings: Any = None) -> bool:
    """Create claims/<key>.json exclusively. False when another owner holds it.

    No shared folder means nothing to conflict with: True. On --dry-run nothing
    is written, but an existing claim by someone else still answers False.
    """
    settings = _settings(settings)
    root = handoff_dir(settings)
    if not root.is_dir():
        return True
    target = root / "claims" / f"{key}.json"
    existing = _read_json(target)
    if existing is not None:
        return str(existing.get("owner", "")) == owner
    if getattr(settings, "dry_run", False):
        return True
    target.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"dedup_key": key, "owner": owner, "handoff_id": handoff_id,
                       "at": _stamp()}, ensure_ascii=False, indent=2)
    try:
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return str((_read_json(target) or {}).get("owner", "")) == owner
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(body)
        fh.flush()
        os.fsync(fh.fileno())
    return True


# --------------------------------------------------------------------------
# the queue
# --------------------------------------------------------------------------
def _history(data: dict, status: str, note: str) -> None:
    data.setdefault("history", []).append(
        {"at": _stamp(), "by": SLUG, "status": status, "note": note})


def claim_next(code: str, settings: Any = None, limit: int = 50) -> list[Handoff]:
    """Claim queued files for `code` by renaming them into claimed/<code>/.

    A rename that raises FileNotFoundError means another process took the file:
    skipped silently. On --dry-run the files are read but not moved.
    """
    settings = _settings(settings)
    root = handoff_dir(settings)
    queue = root / "queue" / code
    if not queue.is_dir():
        return []
    out: list[Handoff] = []
    for path in sorted(p for p in queue.iterdir() if p.suffix == ".json" and p.is_file()):
        if len(out) >= limit:
            break
        data = _read_json(path)
        if data is None or not _contract_ok(data, path):
            continue
        if getattr(settings, "dry_run", False):
            out.append(Handoff(data, path, code))
            continue
        target = root / "claimed" / code / path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.rename(path, target)
        except FileNotFoundError:
            continue
        data["status"], data["updated_at"] = "claimed", _stamp()
        data["attempts"] = int(data.get("attempts", 0))
        _history(data, "claimed", f"claimed by {SLUG}")
        _write_json(root, target, data, settings)
        out.append(Handoff(data, target, code))
    return out


def release(handoff: Handoff, settings: Any = None) -> bool:
    """Put a claimed file back in queue/<code>/ (we could not finish it this pass)."""
    settings = _settings(settings)
    if getattr(settings, "dry_run", False) or handoff.path is None or not handoff.path.exists():
        return False
    root = handoff_dir(settings)
    target = root / "queue" / handoff.code / handoff.path.name
    if handoff.path == target:
        return False
    data = _read_json(handoff.path) or handoff.data
    data["status"], data["updated_at"] = "queued", _stamp()
    _history(data, "queued", "released: this pass did not finish")
    _write_json(root, target, data, settings)
    try:
        handoff.path.unlink()
    except FileNotFoundError:
        pass
    handoff.data, handoff.path = data, target
    return True


def _done_path(root: Path, code: str, handoff_id: str) -> Path | None:
    for path in (root / "done" / code).glob(f"*/{handoff_id}.json"):
        return path
    return None


def finish(handoff: Handoff, result: dict, settings: Any = None) -> Path | None:
    """Write done/<code>/<date>/<id>.json and drop the claimed file.

    Called again on a later review decision, it rewrites the same done file, so
    the file is always the latest truth (`updated_at` moves, `history` grows).
    """
    settings = _settings(settings)
    root = handoff_dir(settings)
    existing = _done_path(root, handoff.code, handoff.handoff_id)
    target = existing or (root / "done" / handoff.code / _local_date(settings)
                          / f"{handoff.handoff_id}.json")
    data = handoff.data
    data["status"], data["updated_at"] = "done", _stamp()
    data["result"] = normalize_result(result, SLUG, _stamp())
    _history(data, "done", str(result.get("summary", "")))
    if not _write_json(root, target, data, settings):
        return None
    if handoff.path is not None and handoff.path != target and handoff.path.exists():
        handoff.path.unlink()
    handoff.path = target
    return target


def return_to_router(handoff: Handoff, reason: str, settings: Any = None) -> Path | None:
    """Not mine or cannot do: returned/<id>.json with outcome skipped and the reason."""
    settings = _settings(settings)
    root = handoff_dir(settings)
    target = root / "returned" / f"{handoff.handoff_id}.json"
    data = handoff.data
    data["status"], data["updated_at"] = "returned", _stamp()
    data["result"] = returned_result(reason, SLUG, _stamp())
    _history(data, "returned", reason)
    if not _write_json(root, target, data, settings):
        return None
    if handoff.path is not None and handoff.path.exists() and handoff.path != target:
        handoff.path.unlink()
    handoff.path = target
    return target


def refresh_result(handoff_id: str, code: str, settings: Any = None, **fields: Any) -> bool:
    """Update `result` on an existing done file after a review decision."""
    settings = _settings(settings)
    root = handoff_dir(settings)
    path = _done_path(root, code, handoff_id)
    data = _read_json(path) if path else None
    if path is None or data is None:
        return False
    data["result"] = {**(data.get("result") or {}), **fields, "at": _stamp()}
    data["updated_at"] = _stamp()
    _history(data, "done", f"review: {fields.get('review_status', '')}".strip())
    return _write_json(root, path, data, settings)


def prune(settings: Any = None) -> int:
    """Remove this agent's own old files: its claims and its done files older than
    `handoff.retention_days`. Never touches anyone else's files. Returns how many."""
    settings = _settings(settings)
    root = handoff_dir(settings)
    if getattr(settings, "dry_run", False) or not root.is_dir():
        return 0
    cutoff = _now() - timedelta(days=float(config(settings)["retention_days"]))
    removed = 0
    for path in (root / "claims").glob("*.json") if (root / "claims").is_dir() else []:
        data = _read_json(path) or {}
        at = _parse_stamp(data.get("at", ""))
        if data.get("owner") == SLUG and at and at < cutoff:
            path.unlink(missing_ok=True)
            removed += 1
    done = root / "done" / "concierge"
    for day in sorted(done.iterdir()) if done.is_dir() else []:
        try:
            when = datetime.strptime(day.name, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if when < cutoff:
            for path in day.glob("*.json"):
                path.unlink(missing_ok=True)
                removed += 1
            try:
                day.rmdir()
            except OSError:
                pass
    return removed


# --------------------------------------------------------------------------
# threads and quotes
# --------------------------------------------------------------------------
def register_thread(message_id: str, agent: str, item_id: Any, quote_id: str = "",
                    settings: Any = None) -> Path | None:
    """Record a Message-ID we really sent, so the router sends replies back here."""
    settings = _settings(settings)
    root = handoff_dir(settings)
    if not root.is_dir() or not _bare_id(message_id):
        return None
    target = root / "threads" / f"{thread_key(message_id)}.json"
    body = {"message_id": message_id, "agent": agent, "item_id": str(item_id),
            "quote_id": quote_id, "at": _stamp()}
    return target if _write_json(root, target, body, settings) else None


def write_quote(quote: dict, settings: Any = None) -> Path | None:
    settings = _settings(settings)
    root = handoff_dir(settings)
    body = {"contract": CONTRACT, **quote, "updated_at": _stamp()}
    target = root / "quotes" / f"{body['quote_id']}.json"
    return target if _write_json(root, target, body, settings) else None


def read_quotes(status: str | None = "open", settings: Any = None) -> list[dict]:
    root = handoff_dir(_settings(settings)) / "quotes"
    out = []
    for path in sorted(root.glob("*.json")) if root.is_dir() else []:
        data = _read_json(path)
        if data and _contract_ok(data, path) and (status is None or data.get("status") == status):
            out.append(data)
    return out


def update_quote(quote_id: str, settings: Any = None, **fields: Any) -> dict | None:
    settings = _settings(settings)
    root = handoff_dir(settings)
    path = root / "quotes" / f"{quote_id}.json"
    data = _read_json(path)
    if data is None or not _contract_ok(data, path):
        return None
    data.update(fields)
    data["updated_at"] = _stamp()
    _write_json(root, path, data, settings)
    return data


# --------------------------------------------------------------------------
# the mail rules every repo shares (section 12.8)
# --------------------------------------------------------------------------
AUTO_SUBJECT = re.compile(
    r"^\s*(auto(matic)?[- ]?reply|out of office|undeliverable|delivery status notification|"
    r"mail delivery failed)", re.I)


def prefilter(msg: Any, own_addresses: set[str], ota_domains: list[str],
              thread_match: bool = False) -> str:
    """Why this email is machine or own mail, or "" when a person wrote it.

    In order: auto mail, our own mail, newsletters. A sender in `ota_domains` is
    never ignored as auto mail (OTA notices are machine mail on purpose).
    """
    extra = (msg.get("extra") if isinstance(msg, dict) else getattr(msg, "extra", None)) or {}
    headers = {str(k).lower(): str(v or "") for k, v in (extra.get("headers") or {}).items()}
    sender = _get(msg, "from_email").lower()
    domain = sender.rsplit("@", 1)[-1]
    is_ota = any(domain == d or domain.endswith("." + d) for d in ota_domains)
    auto = headers.get("auto-submitted", "").strip().lower()
    if not is_ota:
        if auto and auto != "no":
            return f"auto mail (Auto-Submitted: {auto})"
        if headers.get("x-autoreply") or headers.get("x-autorespond"):
            return "auto mail (X-Autoreply)"
        if headers.get("precedence", "").strip().lower() in ("bulk", "junk", "list"):
            return f"auto mail (Precedence: {headers['precedence'].strip().lower()})"
        if AUTO_SUBJECT.search(_get(msg, "subject")):
            return "auto mail (subject)"
    if sender and sender in {a.lower() for a in own_addresses}:
        return "our own mail"
    if headers.get("list-unsubscribe") and not thread_match:
        return "newsletter (List-Unsubscribe)"
    return ""
