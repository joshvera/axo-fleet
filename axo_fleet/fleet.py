"""Local Git operations and an explicit, argv-only Rex boundary."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib

from .rollout import previous
from .inputs import lane, model_name, sha, token


FULL_ACCESS = ":danger-full-access"


def execute(argv: list[str], cwd: Path | None = None, *, rex: bool = False,
            timeout: float = 30) -> str:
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
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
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


def profile_text(name: str, roots: list[Path], network: bool = False) -> str:
    """Generate one layered Codex profile from canonical write roots."""
    key = json.dumps(name)
    lines = [f"default_permissions = {key}", "", f"[permissions.{key}]",
             'extends = ":read-only"', "", f"[permissions.{key}.filesystem]"]
    for root in dict.fromkeys(roots):
        if not root.is_absolute() or root == root.parent:
            raise ValueError("expected an absolute write directory below root")
        lines.append(f'{json.dumps(str(root), ensure_ascii=False)} = "write"')
    lines += ["", f"[permissions.{key}.network]", f"enabled = {str(network).lower()}"]
    if network:
        lines.append('mode = "full"')
    return "\n".join(lines) + "\n"


class Lane:
    def __init__(self, root: Path, name: str):
        self.name = lane(name)
        self.root = root.resolve()
        if git(self.root, "rev-parse", "--show-toplevel") != str(self.root):
            raise ValueError("run from the repository root")
        legacy = self.root.with_name(f"{self.root.name}.fleet-{name}")
        sibling = self.root.with_name(f"fleet-{name}")
        if legacy.exists() or legacy.is_symlink():
            self.path = legacy
        elif self.root.name == "main":
            # <repo>/main + sibling <repo>/fleet-<name> keeps every lane inside <repo>/
            # so an Axo coordinator rooted at <repo>/ satisfies workspace containment.
            self.path = sibling
        else:
            self.path = legacy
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

    def create(self, preview: bool, full_access: bool = False, network: bool = False,
               *, write_profile: bool = True) -> dict:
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
            if write_profile:
                self.write_text(self.profile_content(full_access, network))
        result = {"branch": self.branch, "path": str(self.path), "head": head, "preview": preview,
                  "full_access": full_access}
        if write_profile:
            result["codex_profile"] = self.profile
        return result

    def profile_content(self, full_access: bool = False, network: bool = False) -> str:
        header = (f"# Written by axo-fleet for {json.dumps(str(self.path))}.\n"
                  "# Delete it once the lane is gone.\n")
        if full_access:
            return header + f"default_permissions = {json.dumps(FULL_ACCESS)}\n"
        self.head()
        common = git(self.path, "rev-parse", "--path-format=absolute", "--git-common-dir")
        gitdir = git(self.path, "rev-parse", "--absolute-git-dir")
        # Fleet uses sibling worktrees. Their parent can contain unrelated repositories.
        roots = [self.path, Path(common), Path(gitdir), Path("/tmp").resolve(),
                 Path(tempfile.gettempdir()).resolve()]
        return header + profile_text(self.profile, roots, network)

    def write_text(self, text: str) -> None:
        target = self.profile_path
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=".axo-fleet-")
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

    def _options(self, command: list[str]) -> set[str]:
        help_text = execute([self.executable, *command, "--help"], rex=True)
        return set(re.findall(r"^[ \t]*(?:-\w,\s+)?(--[\w-]+)(?=\s|$)", help_text, re.M))

    def _send_uses_submit(self) -> bool:
        options = self._options(["send"])
        for flag in ("--session", "--block"):
            if flag not in options:
                raise ValueError(f"Rex send lacks {flag}")
        if "--submit" in options:
            return True
        try:
            key_options = self._options(["send-key"])
        except ValueError:
            raise ValueError("Rex send lacks --submit") from None
        if "--session" in key_options and "--block" in key_options:
            return False
        raise ValueError("Rex send lacks --submit")

    def check(self, action: str) -> None:
        if action == "send":
            self._send_uses_submit()
            return
        command, flags = self.REQUIRED[action]
        options = self._options(command)
        for flag in flags:
            if flag not in options:
                raise ValueError(f"Rex {action} lacks {flag}")

    def invoke(self, action: str, session: str, *, worktree: Lane | None = None,
               block: str = "", message: str = "", preview: bool = False,
               model: str | None = None, effort: str | None = None,
               read_only: bool = False, write: bool = False, rollout: Path | None = None) -> dict:
        restart = action == "restart"
        if restart:
            action = "launch"
        command, _ = self.REQUIRED[action]
        argv = [self.executable, *command, "--session", token(session)]
        if action == "launch":
            if worktree is None:
                raise ValueError("launch requires a lane")
            worktree.head()
            argv += ["--cwd", str(worktree.path), "--shell", "none", "--json",
                     worktree.name, "--"]
            if os.environ.get("CODEX_HOME"):
                argv += ["/usr/bin/env", f"CODEX_HOME={codex_home()}"]
            argv.append("codex")
            prompt = None
            if restart:
                prior = previous(codex_home(), worktree.path, rollout)
                if prior.read_only and write:
                    prompt = prior.continuation()
                else:
                    read_only = prior.read_only
                    argv += ["resume", prior.id]
            if read_only:
                argv += ["-s", "read-only"]
            else:
                if not worktree.profile_path.is_file():
                    raise ValueError("missing profile; run fleet profile NAME --write")
                if restart and worktree.full_access:
                    raise ValueError("restart requires a sandboxed lane profile")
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
            if prompt:
                argv.append(prompt)
        elif action == "list":
            argv += ["--json"]
        elif action == "capture":
            argv += ["--block", token(block), "--trim"]
        else:
            if not message.strip() or not message.isprintable():
                raise ValueError("send requires one printable operator message")
            if preview:
                return {"preview": [*argv, "--block", token(block), "--submit", "--", message]}
            if self._send_uses_submit():
                return {"output": execute([*argv, "--block", token(block), "--submit", "--", message], rex=True)}
            out = execute([*argv, "--block", token(block), "--", message], rex=True)
            execute([self.executable, "send-key", "--session", token(session),
                     "--block", token(block), "enter"], rex=True)
            return {"output": out}
        if preview:
            return {"preview": argv}
        self.check(action)
        return {"output": execute(argv, rex=True)}
