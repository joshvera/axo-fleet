import hashlib
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from codex_fleet.evidence import verify


def git(directory: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=directory, check=True, text=True, capture_output=True
    ).stdout.strip()


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.target = self.root / "target"
        self.source = self.root / "source"
        git(self.root, "init", "--quiet", str(self.target))
        self.commit(self.target, "parent", "parent\n")
        self.parent = git(self.target, "rev-parse", "HEAD")
        git(self.root, "clone", "--quiet", str(self.target), str(self.source))
        self.commit(self.source, "proof", "head\n")
        self.head = git(self.source, "rev-parse", "HEAD")
        self.bundle = self.root / "head.bundle"
        git(self.source, "bundle", "create", str(self.bundle), "HEAD", f"^{self.parent}")
        self.previous_directory = Path.cwd()
        os.chdir(self.target)
        self.addCleanup(os.chdir, self.previous_directory)

    def commit(self, repository: Path, name: str, content: str) -> None:
        (repository / name).write_text(content, encoding="utf-8")
        git(repository, "add", name)
        git(repository, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
            "commit", "--quiet", "-m", name)

    def record(self, **changes: object) -> dict[str, object]:
        record: dict[str, object] = {
            "bundle": str(self.bundle),
            "sha256": hashlib.sha256(self.bundle.read_bytes()).hexdigest(),
            "parent": self.parent,
            "head": self.head,
        }
        record.update(changes)
        return record

    def test_verifies_real_bundle_without_writing_the_current_repository(self):
        before_head = git(self.target, "rev-parse", "HEAD")
        before_status = git(self.target, "status", "--porcelain")

        result = verify(self.record())

        self.assertEqual(result, {"action": "bundle-verified", "parent": self.parent,
                                  "head": self.head})
        self.assertEqual(git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(git(self.target, "status", "--porcelain"), before_status)
        self.assertNotEqual(subprocess.run(
            ["git", "cat-file", "-e", f"{self.head}^{{commit}}"], cwd=self.target,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ).returncode, 0)

    def test_rejects_wrong_evidence_and_non_direct_parent(self):
        git(self.target, "branch", "alternate")
        self.commit(self.target, "other", "other\n")
        wrong_parent = git(self.target, "rev-parse", "HEAD")
        git(self.target, "reset", "--quiet", "--hard", self.parent)

        for changes in (
            {"sha256": "0" * 64},
            {"head": "0" * len(self.head)},
            {"parent": wrong_parent},
            {"bundle": "relative.bundle"},
            {"bundle": str(self.root / "missing.bundle")},
            {"extra": "not allowed"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    verify(self.record(**changes))

    def test_rejects_bundle_with_more_than_one_declared_head(self):
        second = self.source / "second"
        second.write_text("second\n", encoding="utf-8")
        git(self.source, "add", "second")
        git(self.source, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
            "commit", "--quiet", "-m", "second")
        multi = self.root / "multi.bundle"
        git(self.source, "branch", "previous", self.head)
        git(self.source, "bundle", "create", str(multi), "HEAD", "previous", f"^{self.parent}")
        self.assertEqual(len(git(self.source, "bundle", "list-heads", str(multi)).splitlines()), 2)

        with self.assertRaises(ValueError):
            verify(self.record(bundle=str(multi), sha256=hashlib.sha256(multi.read_bytes()).hexdigest()))

    def test_verifies_sha256_repository_when_git_supports_it(self):
        target = self.root / "sha256-target"
        initialized = subprocess.run(
            ["git", "init", "--object-format=sha256", "--quiet", str(target)], cwd=self.root,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if initialized.returncode:
            self.skipTest("Git lacks SHA-256 repository support")
        source = self.root / "sha256-source"
        self.commit(target, "parent", "parent\n")
        parent = git(target, "rev-parse", "HEAD")
        git(self.root, "clone", "--quiet", str(target), str(source))
        self.commit(source, "proof", "head\n")
        head = git(source, "rev-parse", "HEAD")
        bundle = self.root / "sha256.bundle"
        git(source, "bundle", "create", str(bundle), "HEAD", f"^{parent}")
        original = Path.cwd()
        try:
            os.chdir(target)
            self.assertEqual(verify({
                "bundle": str(bundle),
                "sha256": hashlib.sha256(bundle.read_bytes()).hexdigest(),
                "parent": parent,
                "head": head,
            }), {"action": "bundle-verified", "parent": parent, "head": head})
        finally:
            os.chdir(original)

    def test_handoff_fetches_only_the_advertised_commit_or_checks_a_bundle(self):
        from codex_fleet.evidence import verify_handoff
        self.assertEqual(verify_handoff(self.record()), verify(self.record()))
        remote = self.root / "bare"
        git(self.root, "init", "--bare", str(remote))
        git(self.target, "remote", "add", "origin", str(remote))
        git(self.source, "push", str(remote), "HEAD:refs/heads/topic/change")
        record = dict(branch="topic/change", head=self.head)
        for bad in [dict(record, branch="missing"), dict(record, branch="topic/*"),
                    dict(record, branch="topic/change:refs/heads/base"),
                    dict(record, head=self.parent), dict(record, status="blocked"),
                    dict(record, **self.record())]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                verify_handoff(bad)
        self.assertEqual(verify_handoff(record), dict(action="branch-verified", **record))
        self.assertEqual(git(self.target, "cat-file", "-t", self.head), "commit")
        self.assertEqual(git(self.target, "rev-parse", "HEAD"), self.parent)
        self.assertEqual(git(self.target, "for-each-ref", "refs/codex-fleet/"), "")

    def test_ref_moving_between_advertisement_and_fetch_is_rejected(self):
        from codex_fleet.evidence import verify_handoff
        from unittest.mock import patch
        from codex_fleet.fleet import git as real_git
        remote = self.root / "origin"
        git(self.root, "init", "--bare", str(remote))
        git(self.target, "remote", "add", "origin", str(remote))
        git(self.source, "push", str(remote), "HEAD:refs/heads/topic")

        def moving_origin(directory, *args):
            result = real_git(directory, *args)
            if args[0] == "ls-remote":
                self.commit(self.source, "new", "next")
                git(self.source, "push", str(remote), "HEAD:refs/heads/topic")
            return result

        with patch("codex_fleet.evidence.git", moving_origin), self.assertRaisesRegex(ValueError, "moved"):
            verify_handoff(dict(branch="topic", head=self.head))
        self.assertEqual(git(self.target, "for-each-ref", "refs/codex-fleet/"), "")
