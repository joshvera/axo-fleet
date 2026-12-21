"""Explicit, argv-only Axo runtime boundary for fleet lanes."""
from __future__ import annotations

from collections.abc import Callable, Iterable
import json
import os
from pathlib import Path
import subprocess
import time

from .fleet import Lane, execute
from .inputs import lane, parse, token
from .state import Registry
from .watch import Event, Inbox


AGENTS = ("pi", "codex", "claude-code", "opencode")
DELIVERIES = ("followUp", "steer", "turn", "interrupt")


def execute_axo(argv: list[str], *, stdin_text: str | None = None,
                socket: str | None = None, timeout: float = 30) -> str:
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "LC_ALL": "C",
    }
    if home := os.environ.get("HOME"):
        env["HOME"] = home
    if socket:
        env["AXO_SOCKET"] = socket
    elif inherited := os.environ.get("AXO_SOCKET"):
        env["AXO_SOCKET"] = inherited
    result = subprocess.run(
        argv,
        env=env,
        input=stdin_text,
        stdin=subprocess.DEVNULL if stdin_text is None else None,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip().splitlines()
        suffix = f": {detail[-1]}" if detail else ""
        raise ValueError(f"axo command failed (exit {result.returncode}){suffix}")
    return result.stdout


class Axo:
    def __init__(self, executable: str = "axo", socket: str | None = None):
        self.executable = executable
        self.socket = socket

    def _base(self, *args: str) -> list[str]:
        argv = [self.executable]
        if self.socket:
            argv += ["--socket", self.socket]
        argv += [*args]
        return argv

    def _run_json(self, argv: list[str], *, stdin_text: str | None = None,
                  timeout: float = 30) -> object:
        output = execute_axo(argv, stdin_text=stdin_text, socket=self.socket, timeout=timeout)
        return parse(output)

    def resolve_sid(self, name: str | None, sid: str | None, registry: Registry | None) -> str:
        if sid:
            return token(sid)
        if name and registry is not None:
            record = registry.get(name)
            if record is not None:
                return record["session_id"]
        raise ValueError("unknown lane session; launch it first or pass --sid")

    def doctor(self) -> dict:
        data = self._run_json(self._base("agents", "--json"))
        if not isinstance(data, dict) or not isinstance(data.get("agents"), list):
            raise ValueError("unexpected axo agents output")
        installed = [a["agent"] for a in data["agents"]
                     if isinstance(a, dict) and a.get("installed") and isinstance(a.get("agent"), str)]
        return {"backend": "axo", "installed_agents": installed, "agents": data["agents"]}

    def launch(self, worktree: Lane, *, agent: str = "pi", preview: bool = False,
               registry: Registry | None = None) -> dict:
        if agent not in AGENTS:
            raise ValueError(f"unsupported agent; expected one of {', '.join(AGENTS)}")
        worktree.head()
        argv = self._base(
            "session", "create",
            "--folder", str(worktree.path),
            "--name", worktree.name,
            "--agent", agent,
            "--json",
        )
        if preview:
            return {"preview": argv}
        session = self._run_json(argv)
        if not isinstance(session, dict) or not isinstance(session.get("id"), str):
            raise ValueError("axo session create returned no session id")
        sid = token(session["id"])
        if registry is not None:
            registry.set(worktree.name, sid, "axo", agent)
        return {
            "backend": "axo",
            "lane": worktree.name,
            "session_id": sid,
            "agent": agent,
            "folder": str(worktree.path),
            "session": session,
        }

    def list(self, *, preview: bool = False, registry: Registry | None = None) -> dict:
        argv = self._base("session", "list", "--json")
        if preview:
            return {"preview": argv}
        sessions = self._run_json(argv)
        if not isinstance(sessions, list):
            raise ValueError("unexpected axo session list output")
        tracked = registry.all() if registry is not None else {}
        by_sid = {rec["session_id"]: name for name, rec in tracked.items()}
        enriched = []
        for item in sessions:
            if not isinstance(item, dict):
                continue
            sid = item.get("id")
            entry = {
                "session_id": sid,
                "lane": by_sid.get(sid),
                "name": item.get("manualName") or item.get("name"),
                "status": item.get("status"),
                "folder": item.get("folder"),
            }
            enriched.append(entry)
        return {"backend": "axo", "sessions": enriched, "lanes": tracked}

    def status(self, name: str | None, *, sid: str | None = None, preview: bool = False,
               registry: Registry | None = None) -> dict:
        resolved = self.resolve_sid(name, sid, registry)
        argv = self._base("session", "show", "--sid", resolved, "--json")
        if preview:
            return {"preview": argv}
        session = self._run_json(argv)
        if not isinstance(session, dict):
            raise ValueError("unexpected axo session show output")
        state = session.get("status")
        return {
            "backend": "axo",
            "lane": lane(name) if name else None,
            "session_id": resolved,
            "status": state,
            "idle": state != "working",
            "folder": session.get("folder"),
            "session": session,
        }

    def send(self, name: str | None, message: str, *, sid: str | None = None,
             delivery: str = "followUp", preview: bool = False,
             registry: Registry | None = None) -> dict:
        if delivery not in DELIVERIES:
            raise ValueError(f"unsupported delivery; expected one of {', '.join(DELIVERIES)}")
        if not message.strip():
            raise ValueError("send requires a non-empty message")
        resolved = self.resolve_sid(name, sid, registry)
        argv = self._base(
            "session", "prompt",
            "--sid", resolved,
            "--delivery", delivery,
            "--message-file", "-",
            "--json",
        )
        if preview:
            return {"preview": argv, "delivery": delivery}
        response = self._run_json(argv, stdin_text=message)
        return {
            "backend": "axo",
            "lane": lane(name) if name else None,
            "session_id": resolved,
            "delivery": delivery,
            "response": response,
        }

    def capture(self, name: str | None, *, sid: str | None = None, limit: int = 20,
                preview: bool = False, registry: Registry | None = None) -> dict:
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        resolved = self.resolve_sid(name, sid, registry)
        params = json.dumps({"agentId": resolved, "limit": limit})
        argv = self._base("rpc", "call", "axo.managed.history", "--params", params, "--json")
        if preview:
            return {"preview": argv}
        try:
            history = self._run_json(argv)
            return {
                "backend": "axo",
                "lane": lane(name) if name else None,
                "session_id": resolved,
                "history": history,
            }
        except ValueError:
            # Fall back to session metadata when the session is not in the managed-agents table.
            session = self._run_json(self._base("session", "show", "--sid", resolved, "--json"))
            return {
                "backend": "axo",
                "lane": lane(name) if name else None,
                "session_id": resolved,
                "session": session,
            }

    def restart(self, worktree: Lane, *, sid: str | None = None, agent: str = "pi",
                fresh: bool = False, preview: bool = False,
                registry: Registry | None = None) -> dict:
        worktree.head()
        existing = sid
        if not existing and not fresh and registry is not None:
            record = registry.get(worktree.name)
            if record is not None:
                existing = record["session_id"]
        if existing and not fresh:
            resolved = token(existing)
            argv = self._base("session", "recover", "--sid", resolved, "--json")
            if preview:
                return {"preview": argv}
            recovered = self._run_json(argv)
            return {
                "backend": "axo",
                "lane": worktree.name,
                "session_id": resolved,
                "recovered": recovered,
            }
        return self.launch(worktree, agent=agent, preview=preview, registry=registry)

    def attach(self, name: str, *, sid: str | None = None, rex_executable: str = "rex",
               rex_session: str = "Axo", preview: bool = False,
               registry: Registry | None = None) -> dict:
        lane(name)
        resolved = self.resolve_sid(name, sid, registry)
        attach_cmd = self._base("attach", resolved)
        if preview:
            return {
                "preview": [
                    rex_executable, "window", "new", name,
                    "--session", token(rex_session), "--focus=false", "--json",
                    "--", *attach_cmd,
                ],
                "session_id": resolved,
            }
        sessions = parse(execute([rex_executable, "ls", "--json"], rex=True))
        target_sid = None
        if isinstance(sessions, dict) and isinstance(sessions.get("sessions"), list):
            for item in sessions["sessions"]:
                if isinstance(item, dict) and (
                    item.get("label") == rex_session or item.get("session_id") == rex_session
                ):
                    target_sid = item.get("session_id")
                    break
        if target_sid is None:
            created = parse(execute(
                [rex_executable, "new", token(rex_session), "--window", name, "--json", "--", *attach_cmd],
                rex=True,
            ))
            return {
                "backend": "axo",
                "lane": name,
                "session_id": resolved,
                "rex_session": created.get("session_id") if isinstance(created, dict) else rex_session,
                "rex": created,
            }
        opened = parse(execute(
            [
                rex_executable, "window", "new", name,
                "--session", token(target_sid), "--focus=false", "--json",
                "--", *attach_cmd,
            ],
            rex=True,
        ))
        return {
            "backend": "axo",
            "lane": name,
            "session_id": resolved,
            "rex_session": target_sid,
            "rex": opened,
        }

    def btw(self, name: str, question: str, *, sid: str | None = None, timeout: int = 60,
            preview: bool = False, registry: Registry | None = None) -> dict:
        """Ask a quick question on a forked Axo session without disturbing the main turn."""
        lane(name)
        if not question.strip():
            raise ValueError("btw requires a non-empty question")
        if not 1 <= timeout <= 300:
            raise ValueError("timeout must be 1 to 300 seconds")
        resolved = self.resolve_sid(name, sid, registry)
        fork_argv = self._base("session", "fork", "--sid", resolved, "--json")
        if preview:
            return {"preview": fork_argv, "session_id": resolved}

        deadline = time.monotonic() + timeout
        forked = self._run_json(fork_argv, timeout=min(timeout, 30))
        if not isinstance(forked, dict) or not isinstance(forked.get("id"), str):
            raise ValueError("axo session fork returned no session id")
        fork_id = token(forked["id"])
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("btw timed out before sending question")
            prompt_argv = self._base(
                "session", "prompt",
                "--sid", fork_id,
                "--delivery", "turn",
                "--message-file", "-",
                "--json",
            )
            self._run_json(prompt_argv, stdin_text=question, timeout=min(remaining, 30))
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError("btw timed out waiting for reply")
                show = self._run_json(
                    self._base("session", "show", "--sid", fork_id, "--json"),
                    timeout=min(remaining, 15),
                )
                if isinstance(show, dict) and show.get("status") != "working":
                    break
                time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
            params = json.dumps({"agentId": fork_id, "limit": 10})
            history = self._run_json(
                self._base("rpc", "call", "axo.managed.history", "--params", params, "--json"),
                timeout=min(max(1.0, deadline - time.monotonic()), 15),
            )
            reply = _last_assistant_text(history)
            if not reply:
                raise ValueError("forked session finished without an assistant reply")
            return {
                "backend": "axo",
                "lane": name,
                "session_id": resolved,
                "fork_id": fork_id,
                "reply": reply,
            }
        finally:
            try:
                execute_axo(
                    self._base("session", "close", "--sid", fork_id, "--yes", "--json"),
                    socket=self.socket,
                    timeout=10,
                )
            except (ValueError, OSError, subprocess.TimeoutExpired):
                pass


def _last_assistant_text(history: object) -> str | None:
    if not isinstance(history, dict):
        return None
    messages = history.get("messages")
    if not isinstance(messages, list):
        return None
    for message in reversed(messages):
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        if isinstance(message.get("text"), str) and message["text"].strip():
            return message["text"].strip()
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()
        if isinstance(content, list):
            parts = [
                block.get("text", "")
                for block in content
                if isinstance(block, dict) and isinstance(block.get("text"), str)
            ]
            joined = "\n".join(part for part in parts if part).strip()
            if joined:
                return joined
    return None


def _extract_session_events(line: str) -> list[dict]:
    text = line.strip()
    if not text:
        return []
    try:
        payload = parse(text)
    except ValueError:
        return []
    if not isinstance(payload, dict):
        return []
    params = payload.get("params")
    if isinstance(params, dict) and isinstance(params.get("events"), list):
        return [item for item in params["events"] if isinstance(item, dict)]
    if isinstance(payload.get("session"), dict) or "status" in payload:
        return [payload]
    return []


def bridge_stream(
    lines: Iterable[str],
    inbox: Inbox,
    registry: Registry,
    root: Path,
    emit: Callable[[dict], None],
    *,
    once: bool = False,
    wall: Callable[[], float] = time.time,
) -> int:
    """Ingest Axo session watch NDJSON transitions for registered lanes into Inbox."""
    last_status: dict[str, str] = {}
    seq = 0
    ingested = 0
    for line in lines:
        for item in _extract_session_events(line):
            kind_name = item.get("type", "")
            session = item.get("session") if isinstance(item.get("session"), dict) else item
            sid = session.get("id")
            status = session.get("status")
            if not isinstance(sid, str) or not isinstance(status, str):
                continue
            record = registry.by_session(sid)
            if record is None:
                continue
            prev = last_status.get(sid)
            last_status[sid] = status
            if kind_name == "session.snapshot" or prev is None:
                continue
            if prev == status:
                continue

            lane_name = record["lane"]
            if prev == "working" and status in ("ready", "idle"):
                event_kind = "agent"
            elif status in ("needsAttention", "unavailable"):
                event_kind = "blocker"
            else:
                continue

            seq += 1
            stamp = session.get("lastMessageAt")
            suffix = str(stamp) if isinstance(stamp, int) else str(seq)
            event_id = f"axo:{lane_name}:{event_kind}:{suffix}"
            head: str | None
            try:
                head = Lane(root, lane_name).head()
            except ValueError:
                event_kind = "signal"
                head = None
            event = Event(event_id, event_kind, lane_name, f"axo:{record['agent']}", head)
            added = inbox.ingest([event], wall())
            ingested += added
            emit({"bridged": event_id, "lane": lane_name, "kind": event_kind,
                  "head": head, "status": status, "added": added})
            if once and added:
                return ingested
    return ingested


def format_wake_prompt(report: dict) -> str:
    header = report.get("prompt")
    body = json.dumps(report, sort_keys=True)
    return f"{header}\n{body}" if isinstance(header, str) and header else body
