"""Local Git operations and an explicit, argv-only Rex boundary."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib

from .inputs import lane, model_name, sha, token


FULL_ACCESS = ":danger-full-access"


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


def codex_home() -> Path:
    configured = os.environ.get("CODEX_HOME", "")
    if configured and Path(configured).is_absolute():
        return Path(configured)
    return Path.home() / ".codex"


class Lane:
    def __init__(self, root: Path, name: str):
        self.name = lane(name)
        self.root = root.resolve()
        if git(self.root, "rev-parse", "--show-toplevel") != str(self.root):
            raise ValueError("run from the repository root")
        self.path = self.root.with_name(f"{self.root.name}.fleet-{name}")
        self.branch = f"fleet/{name}"
        digest = hashlib.sha256(str(self.path).encode()).hexdigest()[:8]
        self.profile = f"fleet-{self.name}-{digest}"

    @property
    def profile_path(self) -> Path:
        return codex_home() / f"{self.profile}.config.toml"

    @property
    def full_access(self) -> bool:
        """Whether this lane's profile turns the Codex sandbox off."""
        try:
            config = tomllib.loads(self.profile_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return False
        return config.get("default_permissions") == FULL_ACCESS

    def create(self, preview: bool, full_access: bool = False) -> dict:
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
            self.write_profile(full_access)
        return {"branch": self.branch, "path": str(self.path), "head": head, "preview": preview,
                "codex_profile": self.profile, "full_access": full_access}

    def write_profile(self, full_access: bool = False) -> None:
        """Let only this lane's Codex write its own Git metadata.

        A Twig worktree keeps its Git directory under the main checkout, outside the
        lane. Codex keeps that directory read-only unless a permission profile names
        its exact path, so `git add` and `projections compare` fail inside the sandbox.
        Launch selects this file with `codex -p`; other Codex sessions never load it.

        A full-access lane gets no sandbox at all instead, for work Seatbelt cannot
        host, such as starting Chrome to render.
        """
        header = (f"# Written by codex-fleet for {json.dumps(str(self.path))}.\n"
                  "# Delete it once the lane is gone.\n")
        if full_access:
            self.write_text(header + f"default_permissions = {json.dumps(FULL_ACCESS)}\n")
            return
        common = git(self.path, "rev-parse", "--path-format=absolute", "--git-common-dir")
        gitdir = git(self.path, "rev-parse", "--absolute-git-dir")
        name = json.dumps(self.profile)
        text = (
            header +
            f"default_permissions = {name}\n\n"
            f"[permissions.{name}]\n"
            'extends = ":workspace"\n\n'
            f"[permissions.{name}.filesystem]\n"
            f"{json.dumps(common)} = \"write\"\n"
            f"{json.dumps(gitdir)} = \"write\"\n"
        )
        self.write_text(text)

    def write_text(self, text: str) -> None:
        target = self.profile_path
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=".codex-fleet-")
        try:
            with os.fdopen(fd, "w") as handle:
                handle.write(text)
            os.replace(temporary, target)
        except BaseException:
            os.unlink(temporary)
            raise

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
            if worktree.profile_path.is_file():
                argv += ["-p", worktree.profile]
                if worktree.full_access:
                    # Codex 0.177 ignored a profile's default_permissions when resuming
                    # a lane, so name the mode on the command line as well.
                    argv += ["-s", "danger-full-access"]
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
