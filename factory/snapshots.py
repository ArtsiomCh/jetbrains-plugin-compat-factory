"""One replaceable boundary per local run. Retro also reads this database on CI."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .repo_ops import SetupError

VERSION = 1


@contextmanager
def checkout_lock(repo):
    """The lock must outlive worktree removal and be shared across --db paths."""
    repo = Path(repo).resolve()
    path = repo.parent / ".compat-worktrees" / f"{repo.name}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    # Closing the descriptor releases the OS lock even after a crash. Never unlink
    # the file: a second process could then lock a different inode at the same path.
    with path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            raise SetupError(f"Cannot lock {repo.name}. Wait for any other factory run to finish: {e}") from e
        yield


@contextmanager
def database(path: str):
    with closing(sqlite3.connect(path)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='checkpoints'").fetchone():
            raise SetupError("Finish existing runs with the old version. Use --db with a fresh database.")
        db.execute("CREATE TABLE IF NOT EXISTS runs (thread TEXT PRIMARY KEY, version INTEGER, "
                   "revision INTEGER, snapshot TEXT)")
        yield db


def read(db, thread, *, bounded=False):
    row = db.execute("SELECT version, revision, CASE WHEN ? OR length(CAST(snapshot AS BLOB)) <= 8388608 "
                     "THEN snapshot END FROM runs WHERE thread=?", (not bounded, thread)).fetchone()
    if row is None:
        return None
    version, revision, snapshot = row
    if version != VERSION or snapshot is None:
        raise ValueError("unsupported or oversized run snapshot")
    return dict(json.loads(snapshot), revision=revision)


def save(db, thread, revision, **snapshot):
    payload = json.dumps(snapshot)
    with db:
        if not revision:
            result = db.execute("INSERT OR IGNORE INTO runs VALUES (?, ?, 1, ?)", (thread, VERSION, payload))
        else:
            result = db.execute("UPDATE runs SET snapshot=?, revision=revision+1 "
                                "WHERE thread=? AND revision=? AND version=?", (payload, thread, revision, VERSION))
        if result.rowcount != 1:
            raise SetupError("This thread has changed. Reload it before continuing.")
    return revision + 1
