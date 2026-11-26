"""tools/dryrun.py - open the store; on --dry-run, open a throwaway copy of it.

`--dry-run` must write nothing. The store is SQLite, so a dry run works on a copy of
`data/agent.db` in a temp folder that is deleted afterwards: every rule and every
model call runs for real, and nothing it does is kept. (Logs in data/logs and a
parked `interactive` prompt in data/pending can still be written.)
"""

from __future__ import annotations

import shutil
import sqlite3
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.store import Store  # noqa: E402


@contextmanager
def store_for(settings, path: Path | None = None) -> Iterator[Store]:
    """A real store, or (when settings.dry_run) a disposable copy of it."""
    real = Path(path) if path else settings.db_path()
    if not settings.dry_run:
        store = Store(settings, path=real)
        try:
            yield store
        finally:
            store.close()
        return
    tmp = Path(tempfile.mkdtemp(prefix="concierge-dry-"))
    copy = tmp / "agent.db"
    if real.exists():
        src = sqlite3.connect(str(real))
        dst = sqlite3.connect(str(copy))
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
    store = Store(settings, path=copy)
    try:
        yield store
    finally:
        store.close()
        shutil.rmtree(tmp, ignore_errors=True)
