"""Local Git operations and an explicit, argv-only Rex boundary."""
import os
from pathlib import Path
import re
import subprocess

from .inputs import lane, model_name, sha, token


def execute(argv: list[str], cwd: Path | None = None, *, rex: bool = False) -> str:
    # Keep executable search, drop credentials and inherited target/repo selectors.
    env = {
        "PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1",
    }
    if rex and (home := os.environ.get("HOME")):
        env["HOME"] = home  # Rex locates the user's local socket under HOME.
    result = subprocess.run(
        argv, cwd=cwd, env=env,
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
    )
    if result.returncode:
        raise ValueError(f"command failed (exit {result.returncode})")
    return result.stdout


def git(directory: Path, *args: str) -> str:
    return execute(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                    *args], directory).rstrip("\n")


class Lane:
    def __init__(self, root: Path, name: str):
        self.name = lane(name)
        self.root = root.resolve()
        if git(self.root, "rev-parse", "--show-toplevel") != str(self.root):
            raise ValueError("run from the repository root")
        self.path = self.root.with_name(f"{self.root.name}.fleet-{name}")
        self.branch = f"fleet/{name}"

    def create(self, preview: bool) -> dict:
        head = sha(git(self.root, "rev-parse", "--verify", "HEAD"))
        if self.path.exists() or self.path.is_symlink():
            raise ValueError("worktree destination already exists")
        if not preview:
            try:
                git(self.root, "twig", "new", "-b", self.branch, str(self.path), head)
            except ValueError as exc:
                raise ValueError(
                    "git twig new failed. Check git twig --version and inspect "
                    "git worktree list before retrying."
                ) from exc
        return {"branch": self.branch, "path": str(self.path), "head": head, "preview": preview}

    def head(self, *, clean: bool = False) -> str:
        if self.path.is_symlink() or not self.path.is_dir():
            raise ValueError("missing or unsafe lane path")
        common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
        if (git(self.path, "rev-parse", "--show-toplevel") != str(self.path)
                or git(self.root, *common) != git(self.path, *common)
                or git(self.path, "symbolic-ref", "HEAD") != f"refs/heads/{self.branch}"):
            raise ValueError("wrong worktree or branch")
        if clean and git(self.path, "status", "--porcelain", "--untracked-files=normal",
                         "--ignore-submodules=none"):
            raise ValueError("lane has uncommitted changes")
        return sha(git(self.path, "rev-parse", "--verify", "HEAD"))


class Rex:
    REQUIRED = {
        "launch": (["window", "new"], ["--session", "--cwd", "--shell", "--json"]),
        "list": (["block", "ls"], ["--session", "--json"]),
        "capture": (["capture"], ["--session", "--block", "--trim"]),
        "send": (["send"], ["--session", "--block", "--submit"]),
    }

    def __init__(self, executable: str = "rex"):
        self.executable = executable

    def check(self, action: str) -> None:
        command, flags = self.REQUIRED[action]
        help_text = execute([self.executable, *command, "--help"], rex=True)
        options = set(re.findall(r"^[ \t]*(?:-\w,\s+)?(--[\w-]+)(?=\s|$)", help_text, re.M))
        for flag in flags:
            if flag not in options:
                raise ValueError(f"Rex {action} lacks {flag}")

    def invoke(self, action: str, session: str, *, worktree: Lane | None = None,
               block: str = "", message: str = "", preview: bool = False,
               model: str | None = None, effort: str | None = None) -> dict:
        command, _ = self.REQUIRED[action]
        argv = [self.executable, *command, "--session", token(session)]
        if action == "launch":
            if worktree is None:
                raise ValueError("launch requires a lane")
            worktree.head()
            argv += ["--cwd", str(worktree.path), "--shell", "none", "--json",
                     worktree.name, "--", "codex"]
            if model is not None:
                argv += ["-m", model_name(model)]
            if effort is not None:
                if effort not in ("low", "medium", "high"):
                    raise ValueError("expected low, medium or high reasoning effort")
                argv += ["-c", f"model_reasoning_effort={effort}"]
        elif action == "list":
            argv += ["--json"]
        elif action == "capture":
            argv += ["--block", token(block), "--trim"]
        else:
            if not message.strip() or not message.isprintable():
                raise ValueError("send requires one printable operator message")
            argv += ["--block", token(block), "--submit", "--", message]
        if preview:
            return {"preview": argv}
        self.check(action)
        return {"output": execute(argv, rex=True)}
