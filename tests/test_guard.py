import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib
import unittest
from unittest.mock import patch

from codex_fleet import guard
from codex_fleet.fleet import profile_text


class GuardTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def test_profile_quotes_and_deduplicates_paths(self):
        root = Path('/tmp/a "quoted" 🧪')
        text = profile_text("fleet-1", [root, root])
        self.assertEqual(tomllib.loads(text)["permissions"]["fleet-1"]["filesystem"],
                         {str(root): "write"})

    @patch.object(sys, "platform", "darwin")
    def test_rule_pins_interpreter_script_roots_limits_and_separator(self):
        root = self.root / 'quoted "path"'
        root.mkdir()
        python, script = Path(sys.executable).resolve(), Path(guard.__file__).resolve()
        limits = guard.Limits(slots=3)
        line = guard.prefix_rule(python, script, [root], limits)
        self.assertTrue(line.endswith(', decision="allow")'))
        argv = json.loads(line.split("pattern=")[1].split(", decision=")[0])
        self.assertEqual(argv[:5], [str(python), "-I", "-S", "-B", str(script)])
        parser = argparse.ArgumentParser()
        guard.options(parser)
        parser.add_argument("command", nargs=argparse.REMAINDER)
        args = parser.parse_args(argv[5:] + ["make", "--write-root", "/"])
        self.assertEqual(guard.settings(args), ([root], limits))
        self.assertEqual(args.command, ["--", "make", "--write-root", "/"])
        with self.assertRaises(ValueError):
            guard.prefix_rule(python, root / "runner", [root], limits)
        sandbox = guard.seatbelt([root], ["make", "test"])
        self.assertEqual(sandbox[:3], ["/usr/bin/sandbox-exec", "-D", f"ROOT0={root}"])
        self.assertIn("(deny network*)", sandbox[4])
        self.assertNotIn(str(root), sandbox[4])
        self.assertIn('(literal "/dev/null")', sandbox[4])
        self.assertIn('(regex #"^/dev/tty[^/]*$")', sandbox[4])
        with self.assertRaises(ValueError):
            guard.seatbelt([root], ["-p", "(allow default)"])

    def test_slots_release_even_on_failure(self):
        with guard.reserve(self.root, 2):
            with self.assertRaisesRegex(ValueError, "occupied"):
                with guard.reserve(self.root, 2), guard.reserve(self.root, 2):
                    self.fail("overcommitted")
            with guard.reserve(self.root, 2):
                pass

    def test_rss_counts_grandchildren_and_excludes_unrelated_tasks(self):
        self.assertEqual(guard.tree_rss("4 2 10\n3 1 90\n2 1 20\n5 4 4", 2), 34 * 1024)
        with self.assertRaises(ValueError):
            guard.tree_rss("", 1)

    def test_admission_and_swap_growth(self):
        limits = guard.Limits(disk_mib=1)
        with patch.object(guard, "read", return_value="1\nused = 300.50M\n"):
            self.assertEqual(guard.resources([self.root], limits), 300.5)
            with self.assertRaisesRegex(ValueError, "swap growth"):
                guard.resources([self.root], limits, 44.5)
        for output in ("2\nused = 0M", "1\nmissing"):
            with patch.object(guard, "read", return_value=output), self.assertRaises(ValueError):
                guard.resources([self.root], limits)
        with self.assertRaisesRegex(ValueError, "disk floor"):
            guard.resources([self.root], guard.Limits(disk_mib=2**50))

    def test_supervisor_reaps_on_timeout_and_returns_child_status(self):
        limits = guard.Limits(seconds=1)
        self.assertEqual(guard.supervise([sys.executable, "-c", "exit(7)"], [self.root], limits, 0), 7)
        pidfile = self.root / "pid"
        child = [sys.executable, "-c", "import os,sys,time; "
                 "open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(60)", str(pidfile)]
        with patch.object(guard, "read", side_effect=lambda *_: f"{pidfile.read_text()} 1 1"), \
                patch.object(guard, "resources", return_value=0), \
                self.assertRaisesRegex(ValueError, "wall-clock"):
            guard.supervise(child, [self.root], limits, 0)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pidfile.read_text()), 0)

    def test_non_macos_cannot_emit_an_allow_rule(self):
        with patch.object(sys, "platform", "linux"), self.assertRaisesRegex(ValueError, "macOS"):
            guard.prefix_rule(Path(sys.executable), Path(guard.__file__), [self.root], guard.Limits())

    def test_non_macos_refuses_before_execution(self):
        with patch.object(sys, "platform", "linux"), self.assertRaisesRegex(ValueError, "macOS"):
            guard.run([self.root], guard.Limits(), ["true"])

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_real_seatbelt_writes_and_wall_limit(self):
        probe = subprocess.run(guard.seatbelt([self.root], ["/usr/bin/true"]), capture_output=True)
        if b"sandbox_apply: Operation not permitted" in probe.stderr:
            self.skipTest("outer sandbox prevents nested Seatbelt")
        self.assertEqual(probe.returncode, 0, probe.stderr)
        allowed = self.root / "build"
        allowed.mkdir()
        command = ["/bin/sh", "-c", 'echo guarded >/dev/null && touch "$1/ok" && ! touch "$2/bad"', "sh",
                   str(allowed), str(self.root)]
        self.assertEqual(subprocess.call(guard.seatbelt([allowed], command)), 0)
        self.assertTrue((allowed / "ok").exists())
        self.assertFalse((self.root / "bad").exists())
        with self.assertRaisesRegex(ValueError, "wall-clock"):
            guard.run([allowed], guard.Limits(seconds=1, disk_mib=1), ["/bin/sleep", "60"])
