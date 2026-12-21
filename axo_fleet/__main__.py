import argparse
from contextlib import closing
from dataclasses import asdict
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time
from typing import NoReturn

from . import axo as axo_runtime, btw, guard
from .delivery import decide
from .evidence import verify, verify_handoff
from .fleet import Lane, Rex
from .inputs import fields, parse
from .state import Registry, inbox_path
from .watch import SIDE_CHAT, Event, Inbox, classify_turn


def launch_error(message: str) -> NoReturn:
    raise ValueError(message)


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="axo-fleet", allow_abbrev=False)
    cli.add_argument("--state", type=Path, help="local inbox directory")
    groups = cli.add_subparsers(dest="group", required=True)
    fleet = groups.add_parser("fleet", help="Git worktrees and explicit Axo/Rex operations")
    fleet.add_argument("--backend", choices=("axo", "rex"), default="axo",
                       help="lane runtime backend (default: axo)")
    fleet.add_argument("--axo", default="axo", help="trusted axo executable name or path")
    fleet.add_argument("--socket", help="explicit Axo daemon socket path")
    fleet.add_argument("--rex", default="rex", help="trusted rex executable name or path")
    commands = fleet.add_subparsers(dest="action", required=True)
    create = commands.add_parser("create", help="branch from local HEAD into a sibling worktree")
    create.add_argument("name")
    create.add_argument("--preview", action="store_true")
    create.add_argument("--agent", choices=axo_runtime.AGENTS,
                        help="target harness; skips Codex profile for non-codex agents")
    access = create.add_mutually_exclusive_group()
    access.add_argument("--network", action="store_true")
    access.add_argument(
        "--full-access", action="store_true",
        help="run this lane's Codex without a sandbox (for example, to start a browser)",
    )
    commands.add_parser("doctor", help="check Axo daemon/agents or probe Rex capabilities")
    profile = commands.add_parser("profile", help="print lane TOML or replace it with --write")
    profile.add_argument("name")
    profile.add_argument("--network", action="store_true")
    profile.add_argument("--write", action="store_true")
    attach = commands.add_parser("attach", help="mirror an Axo lane in Rex via axo attach",
                                 allow_abbrev=False)
    attach.add_argument("name")
    attach.add_argument("--sid", help="explicit Axo session UUID")
    attach.add_argument("--session", default="Axo", help="target Rex session label or ID (default: Axo)")
    attach.add_argument("--preview", action="store_true")
    status = commands.add_parser("status", help="check an Axo lane's status and idle state",
                                 allow_abbrev=False)
    status.add_argument("name", nargs="?")
    status.add_argument("--sid", help="explicit Axo session UUID")
    status.add_argument("--preview", action="store_true")
    side = commands.add_parser("btw", help="ask a named lane in a side chat", allow_abbrev=False)
    side.add_argument("name")
    side.add_argument("text")
    side.add_argument("--sid", help="explicit Axo session UUID")
    side.add_argument("--session", help="Rex session (defaults to the current session)")
    side.add_argument("--timeout", type=int, default=60, help="total seconds, including close")
    side.add_argument("--preview", action="store_true")
    for action in (*Rex.REQUIRED, "restart"):
        sub = commands.add_parser(action, allow_abbrev=False)
        sub.add_argument("--session", help="Rex session (required for --backend rex)")
        sub.add_argument("--preview", action="store_true", help="print argv without invoking runtime")
        if action in ("launch", "restart"):
            # Option-like values can trigger a parse error before input validation.
            sub.error = launch_error
            sub.add_argument("name")
            sub.add_argument("--agent", choices=axo_runtime.AGENTS, default="pi",
                             help="Axo harness (default: pi)")
            sub.add_argument("--model", help="Codex model for this launch (Rex backend)")
            sub.add_argument(
                "--effort", help="Reasoning effort (low, medium, high). Fleet excludes "
                "xhigh, max, ultra and persistent to limit costs across lanes.",
            )
        if action == "launch":
            sub.add_argument("--read-only", action="store_true")
        if action == "restart":
            sub.add_argument("--sid", help="explicit Axo session UUID")
            sub.add_argument("--fresh", action="store_true",
                             help="start a fresh Axo session instead of recovering the prior one")
            sub.add_argument("--rollout", type=Path, help="specific lane session JSONL (Rex backend)")
            sub.add_argument("--write", action="store_true", help="upgrade a read-only lane (Rex backend)")
        if action in ("send", "capture"):
            sub.add_argument("name", nargs="?", help="lane name (Axo backend)")
            sub.add_argument("--sid", help="explicit Axo session UUID")
            sub.add_argument("--block", help="Rex block ID (required for --backend rex)")
        if action == "capture":
            sub.add_argument("--limit", type=int, default=20,
                             help="maximum history entries to fetch on Axo (default: 20)")
        if action == "send":
            sub.add_argument("--message", required=True, help="submit one trusted operator message")
            sub.add_argument("--delivery", choices=axo_runtime.DELIVERIES, default="followUp",
                             help="Axo delivery mode (default: followUp)")

    rules = groups.add_parser("guard-rules", help="print a pinned Codex rule for the macOS guard")
    guard.options(rules)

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
    run.add_argument("--notify-axo", help="deliver wakes to this Axo coordinator session ID")
    run.add_argument("--axo", default="axo", help="trusted axo executable name or path")
    run.add_argument("--socket", help="explicit Axo daemon socket path")
    bridge = commands.add_parser("bridge", help="stream axo session watch events into the local inbox")
    bridge.add_argument("--axo", default="axo", help="trusted axo executable name or path")
    bridge.add_argument("--socket", help="explicit Axo daemon socket path")
    bridge.add_argument("--once", action="store_true", help="exit after ingesting one lane transition")

    groups.add_parser("check-bundle", help="verify a local bundle handoff from stdin")
    handoff = groups.add_parser("check-handoff", help="verify pushed branch or bundle from stdin")
    delivery = groups.add_parser("delivery", help="recommend a next step for a clean local lane")
    for sub in (handoff, delivery):
        sub.add_argument("--branch-prefix", help="require this literal prefix on pushed handoffs")
    delivery.add_argument("name")
    delivery.add_argument("policy", type=Path)
    delivery.add_argument("status", type=Path)
    delivery.add_argument("--handoff", type=Path, help="verify branch or bundle evidence before routing")
    delivery.add_argument("--event", help="also require this pending ID on the lane head")
    return cli


def emit(value: dict) -> None:
    print(json.dumps(value, sort_keys=True), flush=True)


def dispatch(args: argparse.Namespace) -> None:
    if args.group == "guard-rules":
        roots, limits = guard.settings(args)
        print(guard.prefix_rule(Path(sys.executable).resolve(), Path(guard.__file__).resolve(),
                                roots, limits))
        return

    if args.group == "fleet":
        if args.action == "create":
            write_profile = (
                args.agent in (None, "codex") or args.network or args.full_access
                or args.backend == "rex"
            )
            emit(Lane(Path.cwd(), args.name).create(
                args.preview, args.full_access, args.network, write_profile=write_profile,
            ))
            return
        if args.action == "profile":
            tree = Lane(Path.cwd(), args.name)
            content = tree.profile_content(network=args.network)
            if args.write:
                tree.write_text(content)
                emit({"profile": tree.profile, "path": str(tree.profile_path)})
            else:
                print(content, end="")
            return
        if args.action == "attach":
            axo = axo_runtime.Axo(args.axo, args.socket)
            with closing(Registry(inbox_path(args.state))) as registry:
                emit(axo.attach(args.name, sid=args.sid, rex_executable=args.rex,
                                rex_session=args.session, preview=args.preview, registry=registry))
            return
        if args.action == "status":
            axo = axo_runtime.Axo(args.axo, args.socket)
            with closing(Registry(inbox_path(args.state))) as registry:
                emit(axo.status(args.name, sid=args.sid, preview=args.preview, registry=registry))
            return
        if args.action == "btw":
            if args.backend == "axo":
                axo = axo_runtime.Axo(args.axo, args.socket)
                with closing(Registry(inbox_path(args.state))) as registry:
                    emit(axo.btw(args.name, args.text, sid=args.sid, timeout=args.timeout,
                                 preview=args.preview, registry=registry))
                return
            emit(btw.ask(args.rex, args.name, args.text, args.session, args.timeout,
                         inbox_path(args.state)))
            return
        if args.backend == "axo":
            axo = axo_runtime.Axo(args.axo, args.socket)
            if args.action == "doctor":
                emit(axo.doctor())
                return
            with closing(Registry(inbox_path(args.state))) as registry:
                if args.action == "launch":
                    emit(axo.launch(Lane(Path.cwd(), args.name), agent=args.agent,
                                    preview=args.preview, registry=registry))
                elif args.action == "list":
                    emit(axo.list(preview=args.preview, registry=registry))
                elif args.action == "send":
                    emit(axo.send(args.name, args.message, sid=args.sid, delivery=args.delivery,
                                  preview=args.preview, registry=registry))
                elif args.action == "capture":
                    emit(axo.capture(args.name, sid=args.sid, limit=args.limit,
                                     preview=args.preview, registry=registry))
                elif args.action == "restart":
                    emit(axo.restart(Lane(Path.cwd(), args.name), sid=args.sid, agent=args.agent,
                                     fresh=args.fresh, preview=args.preview, registry=registry))
            return
        rex = Rex(args.rex)
        if args.action == "doctor":
            for action in Rex.REQUIRED:
                rex.check(action)
            emit({"supported": list(Rex.REQUIRED)})
            return
        if not args.session:
            raise ValueError("--session is required for --backend rex")
        if args.action in ("send", "capture") and not args.block:
            raise ValueError("--block is required for --backend rex")
        tree = Lane(Path.cwd(), args.name) if args.action in ("launch", "restart") else None
        emit(rex.invoke(args.action, args.session, worktree=tree, preview=args.preview,
                        read_only=getattr(args, "read_only", False), write=getattr(args, "write", False),
                        rollout=getattr(args, "rollout", None),
                        model=getattr(args, "model", None), effort=getattr(args, "effort", None),
                        block=getattr(args, "block", "") or "", message=getattr(args, "message", "")))
        return

    if args.group == "check-bundle":
        emit(verify(parse(sys.stdin.read())))
        return

    if args.group == "check-handoff":
        raw = sys.stdin.read().strip().removeprefix("HANDOFF ")
        emit(verify_handoff(parse(raw), branch_prefix=args.branch_prefix))
        return

    if args.group == "delivery":
        tree = Lane(Path.cwd(), args.name)
        if args.branch_prefix is not None and not args.handoff:
            raise ValueError("--branch-prefix requires --handoff")
        if args.handoff:
            raw = args.handoff.read_text(encoding="utf-8").strip().removeprefix("HANDOFF ")
            handoff = verify_handoff(parse(raw), branch_prefix=args.branch_prefix)
            head = handoff["head"]
            if (tree.path.exists() or tree.path.is_symlink()) and tree.head(clean=True) != head:
                raise ValueError("handoff differs from local lane head")
        else:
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
                data = envelope["event"]
                if classify_turn(envelope["thread"], args.expect_thread) == SIDE_CHAT:
                    agent = isinstance(data, dict) and data.get("kind") == "agent"
                    emit({"added": 0, "ignored": SIDE_CHAT if agent else "foreign-thread"})
                    return
            emit({"added": inbox.ingest([Event.read(data)], time.time())})
        elif args.action == "brief":
            queue = parse(args.queue.read_text(encoding="utf-8")) if args.queue else []
            emit(inbox.brief(time.time(), queue))
        elif args.action == "pending":
            emit({"pending": [asdict(e) for e in inbox.pending()]})
        elif args.action == "ack":
            inbox.ack(args.ids)
            emit({"handled": args.ids})
        elif args.action == "bridge":
            axo = axo_runtime.Axo(args.axo, args.socket)
            argv = axo._base("session", "watch", "--json")
            env = {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C"}
            if home := os.environ.get("HOME"):
                env["HOME"] = home
            if args.socket:
                env["AXO_SOCKET"] = args.socket
            elif inherited := os.environ.get("AXO_SOCKET"):
                env["AXO_SOCKET"] = inherited
            with closing(Registry(inbox_path(args.state))) as registry:
                with subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, text=True) as proc:
                    try:
                        assert proc.stdout is not None
                        axo_runtime.bridge_stream(proc.stdout, inbox, registry, Path.cwd(),
                                                  emit, once=args.once)
                    finally:
                        proc.terminate()
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
        else:
            cancelled = False

            def cancel(*_):
                nonlocal cancelled
                cancelled = True

            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, cancel)

            notifier = axo_runtime.Axo(args.axo, args.socket) if args.notify_axo else None

            def report_wake(report: dict) -> None:
                emit(report)
                if notifier is None:
                    return
                kind = report.get("type")
                should_notify = (
                    kind == "wake"
                    or (kind == "reconcile" and bool(report.get("pending")))
                )
                if not should_notify:
                    return
                try:
                    notifier.send(
                        None,
                        axo_runtime.format_wake_prompt(report),
                        sid=args.notify_axo,
                        delivery="followUp",
                    )
                except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                    print(json.dumps({"warning": f"notify-axo failed: {exc}"}),
                          file=sys.stderr, flush=True)

            inbox.run(report_wake, lambda: cancelled, snapshot=args.snapshot, until=args.until,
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
