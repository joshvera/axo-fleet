"""Standalone macOS guard. Run by absolute path under isolated Python."""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import signal
import subprocess
import sys
import time
from typing import Iterator

MIB = 1024 * 1024


@dataclass(frozen=True)
class Limits:
    slots: int = 2
    seconds: int = 1200
    rss_mib: int = 8192
    swap_mib: int = 256
    disk_mib: int = 4096


def options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--write-root", type=Path, action="append", required=True)
    for key, default in vars(Limits()).items():
        parser.add_argument("--" + key.replace("_", "-"), type=int, default=default)


def settings(args: argparse.Namespace) -> tuple[list[Path], Limits]:
    roots = [p.resolve(strict=True) for p in args.write_root]
    limits = Limits(**{key: getattr(args, key) for key in vars(Limits())})
    if min(vars(limits).values()) <= 0:
        raise ValueError("guard limits must be positive")
    for root in roots:
        if not root.is_dir() or root == root.parent:
            raise ValueError("guard requires existing directories below root")
    return roots, limits


def prefix_rule(python: Path, runner: Path, roots: list[Path], limits: Limits) -> str:
    if sys.platform != "darwin":
        raise ValueError("guard rules require macOS Seatbelt")
    if not roots or not all(p.is_absolute() for p in (python, runner, *roots)):
        raise ValueError("use absolute paths for the interpreter, runner and roots")
    pattern = [str(python), "-I", "-S", "-B", str(runner)]
    for root in roots:
        if runner.is_relative_to(root) or python.is_relative_to(root):
            raise ValueError("install the guard and interpreter outside writable roots")
        pattern += ["--write-root", str(root)]
    for key, value in vars(limits).items():
        pattern += ["--" + key.replace("_", "-"), str(value)]
    # The separator is part of the rule. Additional arguments belong to the child.
    return f'prefix_rule(pattern={json.dumps(pattern + ["--"], ensure_ascii=False)}, decision="allow")'


def seatbelt(roots: list[Path], command: list[str]) -> list[str]:
    if not roots or not command or command[0].startswith("-"):
        raise ValueError("expected write roots and a command")
    args = ["/usr/bin/sandbox-exec"]
    grants = ['(literal "/dev/null")', '(regex #"^/dev/tty[^/]*$")']
    for index, path in enumerate(roots):
        args += ["-D", f"ROOT{index}={path}"]
        grants.append(f'(subpath (param "ROOT{index}"))')
    profile = ("(version 1)(deny default)(allow file-read* process-exec process-fork sysctl-read)"
               "(deny network*)(allow file-write* " + " ".join(grants) + ")")
    return [*args, "-p", profile, *command]


@contextmanager
def reserve(directory: Path, slots: int) -> Iterator[None]:
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    for index in range(slots):
        with (directory / f"slot-{index}").open("a+b") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            yield
            return
    raise ValueError("all guard slots occupied")


def tree_rss(rows: str, root: int) -> int:
    children: dict[int, list[int]] = {}
    rss = {}
    for row in rows.splitlines():
        pid, parent, kib = map(int, row.split())
        children.setdefault(parent, []).append(pid)
        rss[pid] = kib * 1024
    if root not in rss:
        raise ValueError("process missing from RSS sample")
    stack, seen = [root], set()
    while stack:
        pid = stack.pop()
        if pid not in seen:
            seen.add(pid)
            stack.extend(children.get(pid, []))
    return sum(rss[pid] for pid in seen)


def read(*args: str) -> str:
    return subprocess.check_output(args, text=True, timeout=5, env={"LC_ALL": "C"})


def resources(roots: list[Path], limits: Limits, baseline: float | None = None) -> float:
    if any(shutil.disk_usage(root).free < limits.disk_mib * MIB for root in roots):
        raise ValueError("disk floor")
    level, usage = read("/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level",
                        "vm.swapusage").splitlines()
    match = re.search(r"used\s*=\s*(\d+(?:\.\d+)?)M", usage)
    if not match or int(level) != 1:
        raise ValueError("memory pressure or missing swap sample")
    swap = float(match[1])
    if baseline is not None and swap - baseline >= limits.swap_mib:
        raise ValueError("swap growth limit")
    return swap


def run(roots: list[Path], limits: Limits, command: list[str]) -> int:
    if sys.platform != "darwin":
        raise ValueError("guard requires macOS Seatbelt; refusing unconfined execution")
    argv = seatbelt(roots, command)
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    with reserve(home / "Library/Caches/codex-fleet", limits.slots):
        baseline = resources(roots, limits)
        return supervise(argv, roots, limits, baseline)


def supervise(argv: list[str], roots: list[Path], limits: Limits, baseline: float) -> int:
    deadline = time.monotonic() + limits.seconds
    proc = subprocess.Popen(argv, start_new_session=True)
    try:
        while proc.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("wall-clock limit")
            try:
                return proc.wait(timeout=min(remaining, 0.5))
            except subprocess.TimeoutExpired:
                pass
            if time.monotonic() >= deadline:
                raise ValueError("wall-clock limit")
            rows = read("/bin/ps", "-axo", "pid=,ppid=,rss=")
            if proc.poll() is not None:
                break
            if tree_rss(rows, proc.pid) >= limits.rss_mib * MIB:
                raise ValueError("process-tree RSS limit")
            resources(roots, limits, baseline)
        return proc.returncode
    finally:
        # Reap on failed samples and cancellation, and stop leftover group members.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    options(parser)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()

    def stop(signum, frame):
        raise SystemExit(128 + signum)

    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, stop)
    try:
        roots, limits = settings(args)
        if args.write_root != roots or args.command[:1] != ["--"]:
            raise ValueError("use canonical write roots followed by -- COMMAND")
        return run(roots, limits, args.command[1:])
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"guard: {exc}", file=sys.stderr)
        return 125


if __name__ == "__main__":
    sys.exit(main())
