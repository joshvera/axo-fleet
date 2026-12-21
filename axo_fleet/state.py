"""Keep the listener lock, inbox, and lane registry together, scoped to the launch directory."""
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
import time

from .inputs import lane, token


def default_state() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", ""))
        if not base.is_absolute():
            base = Path.home() / ".local" / "state"
    key = hashlib.sha256(os.fsencode(Path.cwd().resolve())).hexdigest()
    return base / "axo-fleet" / key


def inbox_path(explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit
    current = default_state()
    legacy = Path.cwd() / ".axo-fleet"
    if (legacy / "watch.db").exists():
        if (current / "watch.db").exists():
            raise ValueError("two inboxes found; choose one explicitly with --state")
        return legacy
    return current


class Registry:
    """Durable lane -> runtime session mapping stored alongside the watch inbox."""

    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(directory / "watch.db")
        try:
            with self.db:
                self.db.execute("""
                    CREATE TABLE IF NOT EXISTS lanes (
                        lane TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        backend TEXT NOT NULL,
                        agent TEXT NOT NULL,
                        updated REAL NOT NULL
                    )""")
        except BaseException:
            self.db.close()
            raise

    def close(self) -> None:
        self.db.close()

    def set(self, name: str, session_id: str, backend: str, agent: str,
            now: float | None = None) -> dict:
        key = lane(name)
        sid = token(session_id)
        back = token(backend)
        harness = token(agent)
        stamp = time.time() if now is None else now
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute(
                "INSERT INTO lanes (lane,session_id,backend,agent,updated) VALUES (?,?,?,?,?) "
                "ON CONFLICT(lane) DO UPDATE SET session_id=excluded.session_id, "
                "backend=excluded.backend, agent=excluded.agent, updated=excluded.updated",
                (key, sid, back, harness, stamp),
            )
        return {"lane": key, "session_id": sid, "backend": back, "agent": harness, "updated": stamp}

    def get(self, name: str) -> dict | None:
        key = lane(name)
        row = self.db.execute(
            "SELECT lane,session_id,backend,agent,updated FROM lanes WHERE lane=?", (key,)
        ).fetchone()
        if row is None:
            return None
        return dict(zip(("lane", "session_id", "backend", "agent", "updated"), row))

    def by_session(self, session_id: str) -> dict | None:
        sid = token(session_id)
        row = self.db.execute(
            "SELECT lane,session_id,backend,agent,updated FROM lanes WHERE session_id=?", (sid,)
        ).fetchone()
        if row is None:
            return None
        return dict(zip(("lane", "session_id", "backend", "agent", "updated"), row))

    def all(self) -> dict[str, dict]:
        rows = self.db.execute(
            "SELECT lane,session_id,backend,agent,updated FROM lanes ORDER BY lane"
        ).fetchall()
        return {
            row[0]: dict(zip(("lane", "session_id", "backend", "agent", "updated"), row))
            for row in rows
        }

    def delete(self, name: str) -> bool:
        key = lane(name)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return bool(self.db.execute("DELETE FROM lanes WHERE lane=?", (key,)).rowcount)
