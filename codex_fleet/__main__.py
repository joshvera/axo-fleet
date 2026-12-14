import argparse
from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time
from typing import NoReturn

from .delivery import decide
from .fleet import Lane, Rex
from .inputs import fields, parse, token
from .state import inbox_path
from .watch import Event, Inbox


def launch_error(message: str) -> NoReturn:
    raise ValueError(message)


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="codex-fleet", allow_abbrev=False)
    cli.add_argument("--state", type=Path, help="local inbox directory")
    groups = cli.add_subparsers(dest="group", required=True)
    fleet = groups.add_parser("fleet", help="Git worktrees and explicit Rex operations")
    fleet.add_argument("--rex", default="rex", help="trusted executable name or path")
    commands = fleet.add_subparsers(dest="action", required=True)
    create = commands.add_parser("create", help="branch from local HEAD into a sibling worktree")
    create.add_argument("name")
    create.add_argument("--preview", action="store_true")
    create.add_argument(
        "--full-access", action="store_true",
        help="run this lane's Codex without a sandbox (for example, to start a browser)",
    )
    commands.add_parser("doctor", help="probe Rex help; send needs --submit (Rex 1.0.2-preview.2+)")
    for action in Rex.REQUIRED:
        sub = commands.add_parser(action, allow_abbrev=False)
        sub.add_argument("--session", required=True)
        sub.add_argument("--preview", action="store_true", help="print argv without calling Rex")
        if action == "launch":
            # Option-like values can trigger a parse error before input validation.
            sub.error = launch_error
            sub.add_argument("name")
            sub.add_argument("--model", help="Codex model for this launch")
            sub.add_argument(
                "--effort", help="Reasoning effort (low, medium, high). Fleet excludes "
                "xhigh, max, ultra and persistent to limit costs across lanes.",
            )
        if action in ("send", "capture"):
            sub.add_argument("--block", required=True)
        if action == "send":
            sub.add_argument("--message", required=True, help="submit one trusted operator message")

    watch = groups.add_parser("watch", help="local durable events")
    commands = watch.add_subparsers(dest="action", required=True)
    commands.add_parser("init").add_argument("--self", dest="identity", required=True)
    ingest = commands.add_parser("ingest", help="read one event from stdin")
    ingest.add_argument("--expect-thread", help="read a thread/event envelope and ignore other threads")
    commands.add_parser("path", help="show the resolved inbox directory")
    commands.add_parser("pending")
    brief = commands.add_parser("brief", help="group pending events by lane and commit")
    brief.add_argument("--queue", type=Path, help="local list of possible next tasks")
    commands.add_parser("ack", help="mark exact IDs handled").add_argument("ids", nargs="+")
    run = commands.add_parser("run", help="stream JSON notifications until interrupted")
    run.add_argument("--compact", action="store_true", help="short prompts and immediate agent wakes")
    run.add_argument("--snapshot", type=Path, help="local authoritative event array")
    run.add_argument("--once", action="store_true", help="exit after one wake")
    run.add_argument("--until", type=int, help="stop at this Unix timestamp (seconds)")

    groups.add_parser("check-bundle", help="verify a local bundle handoff from stdin")
    delivery = groups.add_parser("delivery", help="recommend a next step for a clean local lane")
    delivery.add_argument("name")
    delivery.add_argument("policy", type=Path)
    delivery.add_argument("status", type=Path)
    delivery.add_argument("--event", help="also require this pending ID on the lane head")
    return cli


def emit(value: dict) -> None:
    print(json.dumps(value, sort_keys=True), flush=True)


def dispatch(args: argparse.Namespace) -> None:
    if args.group == "fleet":
        if args.action == "create":
            emit(Lane(Path.cwd(), args.name).create(args.preview, args.full_access))
            return
        rex = Rex(args.rex)
        if args.action == "doctor":
            for action in Rex.REQUIRED:
                rex.check(action)
            emit({"supported": list(Rex.REQUIRED)})
            return
        tree = Lane(Path.cwd(), args.name) if args.action == "launch" else None
        emit(rex.invoke(args.action, args.session, worktree=tree, preview=args.preview,
                        model=getattr(args, "model", None), effort=getattr(args, "effort", None),
                        block=getattr(args, "block", ""), message=getattr(args, "message", "")))
        return

    if args.group == "check-bundle":
        from .evidence import verify
        emit(verify(parse(sys.stdin.read())))
        return

    if args.group == "delivery":
        tree = Lane(Path.cwd(), args.name)
        head = tree.head(clean=True)
        if args.event is not None:
            with closing(Inbox(inbox_path(args.state))) as inbox:
                if not any(e.id == args.event and e.lane == args.name and e.head == head
                           for e in inbox.pending()):
                    raise ValueError("event not pending for this lane and head")
        result = decide(args.name, head, parse(args.policy.read_text(encoding="utf-8")),
                        parse(args.status.read_text(encoding="utf-8")))
        emit(result)
        return

    if args.action == "path":
        emit({"state": str(inbox_path(args.state).resolve())})
        return

    with closing(Inbox(inbox_path(args.state), getattr(args, "identity", None))) as inbox:
        if args.action == "init":
            emit({"self": inbox.identity})
        elif args.action == "ingest":
            data = parse(sys.stdin.read())
            if args.expect_thread is not None:
                envelope = fields(data, "thread event")
                if token(envelope["thread"]) != token(args.expect_thread):
                    emit({"added": 0, "ignored": "foreign-thread"})
                    return
                data = envelope["event"]
            emit({"added": inbox.ingest([Event.read(data)], time.time())})
        elif args.action == "brief":
            queue = parse(args.queue.read_text(encoding="utf-8")) if args.queue else []
            emit(inbox.brief(time.time(), queue))
        elif args.action == "pending":
            emit({"pending": [asdict(e) for e in inbox.pending()]})
        elif args.action == "ack":
            inbox.ack(args.ids)
            emit({"handled": args.ids})
        else:
            cancelled = False

            def cancel(*_):
                nonlocal cancelled
                cancelled = True

            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, cancel)
            inbox.run(emit, lambda: cancelled, snapshot=args.snapshot, until=args.until,
                      once=args.once, compact=args.compact)


def main() -> int:
    try:
        dispatch(parser().parse_args())
    except (ValueError, OSError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        emit({"error": str(exc), "action": "hold"})
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
