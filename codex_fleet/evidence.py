"""Verify portable bundle or pushed branch evidence."""

from __future__ import annotations

import hashlib
import hmac
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import uuid

from .fleet import git
from .inputs import fields


_DIGEST = re.compile(r"[0-9a-f]{64}")


def _bundle_path(value: object) -> Path:
    if not isinstance(value, str):
        raise ValueError("bundle must be an absolute file path")
    candidate = Path(value)
    if not candidate.is_absolute():
        raise ValueError("bundle must be an absolute file path")
    path = candidate.resolve(strict=True)
    if not path.is_file():
        raise ValueError("bundle must be a file")
    return path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as bundle:
        for chunk in iter(lambda: bundle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _object_id(value: object, object_format: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Git object ID must be a string")
    lengths = {"sha1": 40, "sha256": 64}
    length = lengths.get(object_format)
    if length is None or re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is None:
        raise ValueError("invalid Git object ID")
    return value


def _declares_only(bundle: Path, head: str, directory: Path) -> None:
    declared = git(directory, "bundle", "list-heads", str(bundle)).splitlines()
    fields = declared[0].split(maxsplit=1) if len(declared) == 1 else []
    if len(fields) != 2 or fields[0] != head:
        raise ValueError("bundle must declare exactly the requested head")


def verify(record: object) -> dict:
    """Verify one exact-parent bundle and return its checked handoff identity.

    The record has exactly ``bundle``, ``sha256``, ``parent``, and ``head``.
    Verification imports only into a temporary bare repository. Its alternates
    point at the current repository solely so Git can satisfy the declared
    parent prerequisite without writing to the current repository.
    """
    value = fields(record, "bundle sha256 parent head")
    try:
        bundle = _bundle_path(value["bundle"])
        digest = value["sha256"]
        if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
            raise ValueError("sha256 must be a lowercase SHA-256 digest")
        if not hmac.compare_digest(_sha256(bundle), digest):
            raise ValueError("bundle SHA-256 does not match")

        repository = Path(git(Path.cwd(), "rev-parse", "--show-toplevel")).resolve()
        object_format = git(repository, "rev-parse", "--show-object-format")
        parent = _object_id(value["parent"], object_format)
        head = _object_id(value["head"], object_format)
        git(repository, "cat-file", "-e", f"{parent}^{{commit}}")

        with tempfile.TemporaryDirectory(prefix="codex-fleet-bundle-") as temporary:
            scratch = Path(temporary)
            copied_bundle = scratch / "bundle"
            shutil.copyfile(bundle, copied_bundle)
            if not hmac.compare_digest(_sha256(copied_bundle), digest):
                raise ValueError("bundle changed while being verified")
            _declares_only(copied_bundle, head, repository)

            isolated = scratch / "objects.git"
            git(scratch, "init", "--bare", "--quiet", f"--object-format={object_format}",
                str(isolated))
            objects = Path(git(
                repository, "rev-parse", "--path-format=absolute", "--git-path", "objects"
            )).resolve()
            (isolated / "objects" / "info" / "alternates").write_text(
                f"{objects}\n", encoding="utf-8"
            )
            git(isolated, "bundle", "verify", str(copied_bundle))
            git(isolated, "bundle", "unbundle", str(copied_bundle))
            parents = git(isolated, "rev-list", "--parents", "-n", "1", head).split()
            if parents != [head, parent]:
                raise ValueError("bundle head must have the declared sole parent")
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        raise ValueError("Git bundle verification failed") from exc

    return {"action": "bundle-verified", "parent": parent, "head": head}


def verify_handoff(record: object, *, branch_prefix: str | None = None) -> dict:
    """Check operator-selected origin, or fall back to isolated bundle verification."""
    if not isinstance(record, dict):
        raise ValueError("expected a handoff object")
    value = record.copy()
    if value.pop("status", "review") != "review":
        raise ValueError("expected a review handoff")
    if "repo" in value:
        # Informational only. A handoff must never select a remote URL.
        if not isinstance(value.pop("repo"), str):
            raise ValueError("invalid repository label")
    if "branch" not in value:
        return verify(value)
    fields(value, "branch head")
    branch = value["branch"]
    if not isinstance(branch, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._/-]*", branch):
        raise ValueError("invalid branch")
    if branch == "main":
        raise ValueError("main is not a lane branch")
    if branch_prefix is not None and (not branch_prefix or not branch.startswith(branch_prefix)):
        raise ValueError("branch does not match the required prefix")
    root = Path.cwd()
    ref = f"refs/heads/{branch}"
    git(root, "check-ref-format", ref)
    head = _object_id(value["head"], git(root, "rev-parse", "--show-object-format"))
    if git(root, "ls-remote", "origin", ref) != f"{head}\t{ref}":
        raise ValueError("advertised head is not the origin branch tip")

    # Neither FETCH_HEAD nor a tracking ref is private to this verification.
    temporary = f"refs/codex-fleet/{uuid.uuid4().hex}"
    try:
        git(root, "fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
            "--refmap=", "origin", f"{ref}:{temporary}")
        if git(root, "rev-parse", "--verify", f"{temporary}^{{commit}}") != head:
            raise ValueError("branch moved during fetch")
    finally:
        git(root, "update-ref", "-d", temporary)
    return {"action": "branch-verified", "branch": branch, "head": head}
