"""Read Codex session metadata and point at reports without copying their text."""
from dataclasses import dataclass
import json
from pathlib import Path

from .inputs import token


@dataclass(frozen=True)
class Session:
    id: str
    path: Path
    read_only: bool
    report_line: int | None

    def continuation(self) -> str:
        report = (f"the last lane report at line {self.report_line}" if self.report_line
                  else "the last assistant report, if present")
        return (f"Continue the previous lane in this unchanged worktree. Read the prior "
                f"rollout {json.dumps(str(self.path))}, including {report}. "
                "Check git status and preserve existing work before continuing.")


def previous(home: Path, worktree: Path, rollout: Path | None) -> Session:
    paths = ([rollout.resolve(strict=True)] if rollout else
             sorted((home / "sessions").rglob("rollout-*.jsonl"),
                    key=lambda p: (p.stat().st_mtime_ns, p), reverse=True))
    for path in paths:
        with path.open("rb") as log:
            try:
                first = json.loads(log.readline())
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            meta = first.get("payload", {})
            if first.get("type") != "session_meta" or meta.get("cwd") != str(worktree):
                continue
            if meta.get("thread_source") == "tui_side_chat":
                continue
            mode = report = None
            for number, line in enumerate(log, 2):
                try:
                    record = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    # A writer may still be appending the last record, even mid-codepoint.
                    if line.endswith(b"\n"):
                        raise
                    break
                kind, data = record.get("type"), record.get("payload", {})
                if kind == "turn_context":
                    policy = data.get("sandbox_policy")
                    mode = policy.get("type") if isinstance(policy, dict) else policy
                elif kind == "event_msg" and (data.get("last_agent_message") or
                                               data.get("type") == "agent_message"):
                    report = number
                elif (kind == "response_item" and data.get("type") == "message"
                      and data.get("role") == "assistant"):
                    report = number
            if mode not in ("read-only", "workspace-write"):
                raise ValueError("unknown or unrestricted session permissions; launch explicitly")
            return Session(token(meta.get("id")), path, mode == "read-only", report)
    raise ValueError("no matching Codex rollout for this worktree")


def turn_owner(home: Path, thread: str) -> str | None:
    """Return the confirmed main thread, or None for unresolved metadata."""
    pattern = f"rollout-*-{token(thread)}.jsonl"
    for root, glob in (("sessions", "*/*/*/" + pattern), ("archived_sessions", pattern)):
        for path in (home / root).glob(glob):
            try:
                with path.open("rb") as log:
                    record = json.loads(log.readline())
            except (FileNotFoundError, ValueError):  # moved or still being written
                continue
            if not isinstance(record, dict) or record.get("type") != "session_meta":
                continue
            meta = record.get("payload")
            if not isinstance(meta, dict) or meta.get("id") != thread:
                continue
            if meta.get("thread_source") == "tui_side_chat":
                parent = meta.get("forked_from_id")
                return token(parent) if parent and parent != thread else None
            if (meta.get("source") == "cli" and meta.get("thread_source") == "user"
                    and not meta.get("forked_from_id")):
                return thread
    return None


def side_parent(home: Path, thread: str) -> str | None:
    owner = turn_owner(home, thread)
    return owner if owner != thread else None
