"""At-least-once notifications. Only an explicit acknowledgement handles work."""
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import fcntl
from pathlib import Path
import sqlite3
import time

from .inputs import fields, lane, parse, sha, token

BATCH = 15
INTERVAL = 1800


@dataclass(frozen=True)
class Event:
    id: str
    kind: str
    lane: str
    actor: str
    head: str

    @classmethod
    def read(cls, value: object) -> "Event":
        data = fields(value, "id kind lane actor head")
        if data["kind"] not in ("agent", "ci", "blocker"):
            raise ValueError("expected agent, ci or blocker")
        return cls(token(data["id"]), data["kind"], lane(data["lane"]),
                   token(data["actor"]), sha(data["head"]))


class Inbox:
    def __init__(self, directory: Path, identity: str | None = None):
        self.directory = directory
        path = directory / "watch.db"
        if identity is not None:
            token(identity)
            directory.mkdir(exist_ok=True)
        elif not path.is_file():
            raise ValueError("run watch init first")
        self.db = sqlite3.connect(path)
        try:
            with self.db:
                if identity is not None:
                    self.db.execute("CREATE TABLE IF NOT EXISTS owner (singleton INTEGER PRIMARY KEY, actor TEXT)")
                    self.db.execute("INSERT OR IGNORE INTO owner VALUES (1, ?)", (identity,))
                    self.db.execute("""
                        CREATE TABLE IF NOT EXISTS events (
                            id TEXT PRIMARY KEY, kind TEXT, lane TEXT, actor TEXT,
                            head TEXT, received REAL, handled INTEGER DEFAULT 0
                        )""")
                self.identity = self.db.execute("SELECT actor FROM owner WHERE singleton=1").fetchone()[0]
                if identity is not None and identity != self.identity:
                    raise ValueError("inbox belongs to another listener")
        except BaseException:
            self.db.close()
            raise

    def close(self) -> None:
        self.db.close()

    def ingest(self, events: list[Event], now: float) -> int:
        inserted = 0
        with self.db:
            # Serialize the ID lookup and insert across concurrent producers.
            self.db.execute("BEGIN IMMEDIATE")
            for event in events:
                stored = self.db.execute(
                    "SELECT id,kind,lane,actor,head FROM events WHERE id=?", (event.id,)
                ).fetchone()
                if stored is not None:
                    if Event(*stored) != event:
                        raise ValueError("event ID reused for different content")
                    continue
                if event.actor == self.identity:
                    continue
                self.db.execute(
                    "INSERT INTO events (id,kind,lane,actor,head,received) VALUES (?,?,?,?,?,?)",
                    (event.id, event.kind, event.lane, event.actor, event.head, now),
                )
                inserted += 1
        return inserted

    def pending(self) -> list[Event]:
        return [Event(*row) for row in self.db.execute(
            "SELECT id,kind,lane,actor,head FROM events WHERE handled=0 ORDER BY received,rowid"
        )]

    def ack(self, ids: list[str]) -> None:
        with self.db:
            for key in ids:
                if not self.db.execute("UPDATE events SET handled=1 WHERE id=?", (token(key),)).rowcount:
                    raise ValueError("unknown event ID")

    @contextmanager
    def listener(self) -> Iterator[None]:
        with (self.directory / "listener.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("listener already running") from None
            yield

    def run(self, emit: Callable[[dict], None], cancelled: Callable[[], bool], *,
            snapshot: Path | None = None, until: int | None = None, once: bool = False,
            wall: Callable[[], float] = time.time, clock: Callable[[], float] = time.monotonic,
            wait: Callable[[float], object] = time.sleep) -> None:
        def stopped() -> bool:
            return cancelled() or (until is not None and wall() >= until)

        with self.listener():
            # A new listener replays everything still pending, with its original arrival time.
            announced: set[str] = set()
            reconcile_at = clock()
            while not stopped():
                if clock() >= reconcile_at:
                    added = 0
                    if snapshot is not None:
                        data = parse(snapshot.read_text(encoding="utf-8"))
                        if not isinstance(data, list):
                            raise ValueError("snapshot must be an array")
                        added = self.ingest([Event.read(item) for item in data], wall())
                    pending = self.pending()
                    if stopped():
                        return
                    emit({"type": "reconcile", "added": added, "pending": [e.id for e in pending]})
                    reconcile_at += INTERVAL

                rows = self.db.execute(
                    "SELECT id,kind,lane,actor,head,received FROM events "
                    "WHERE handled=0 ORDER BY received,rowid"
                ).fetchall()
                announced.intersection_update(row[0] for row in rows)
                fresh = [row for row in rows if row[0] not in announced]
                delay = 0.25
                if fresh:
                    remaining = fresh[0][-1] + BATCH - wall()
                    if remaining <= 0 or any(row[1] == "blocker" for row in fresh):
                        events = [Event(*row[:-1]) for row in fresh]
                        if stopped():
                            return
                        emit({"type": "wake", "events": [asdict(e) for e in events]})
                        announced.update(e.id for e in events)
                        if once:
                            return
                        continue
                    delay = min(delay, remaining)
                if until is not None:
                    delay = min(delay, until - wall())
                if not stopped():
                    wait(max(0, min(delay, reconcile_at - clock())))
