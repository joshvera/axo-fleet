import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]


class AxoBackendTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "demo" / "main"
        self.root.mkdir(parents=True)
        self.env = {
            "HOME": str(self.base / "home"),
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(ROOT),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "EXAMPLE_AMBIENT": "must-not-leak",
        }
        self.git("init", "-b", "main")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "commit", "--allow-empty", "-m", "init")
        self.head = self.git("rev-parse", "HEAD")

        # Install a fake `axo` executable that echoes argv, stdin, and env visibility.
        self.fake_axo = self.base / "fake-axo"
        self.fake_axo.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "args = sys.argv[1:]\n"
            "if args and args[0] == '--socket':\n"
            "    sock = args[1]\n"
            "    args = args[2:]\n"
            "else:\n"
            "    sock = os.getenv('AXO_SOCKET')\n"
            "if args[:1] == ['agents']:\n"
            "    print(json.dumps({'agents': [\n"
            "        {'agent': 'pi', 'installed': True},\n"
            "        {'agent': 'codex', 'installed': True},\n"
            "        {'agent': 'claude-code', 'installed': True},\n"
            "    ]}))\n"
            "elif args[:2] == ['session', 'create']:\n"
            "    print(json.dumps({'id': 'sid-123', 'status': 'idle', 'folder': args[args.index('--folder')+1]}))\n"
            "elif args[:2] == ['session', 'list']:\n"
            "    print(json.dumps([{'id': 'sid-123', 'name': 'engine', 'status': 'idle', 'folder': '/tmp/x'}]))\n"
            "elif args[:2] == ['session', 'show']:\n"
            "    print(json.dumps({'id': 'sid-123', 'status': 'working', 'folder': '/tmp/x'}))\n"
            "elif args[:2] == ['session', 'prompt']:\n"
            "    body = sys.stdin.read()\n"
            "    print(json.dumps({'accepted': True, 'body': body, 'argv': args,\n"
            "                      'ambient': os.getenv('EXAMPLE_AMBIENT'), 'socket': sock}))\n"
            "elif args[:2] == ['session', 'recover']:\n"
            "    print(json.dumps({'id': 'sid-123', 'recovered': True}))\n"
            "elif args[:3] == ['rpc', 'call', 'axo.managed.history']:\n"
            "    print(json.dumps({'messages': [{'role': 'assistant', 'text': 'done'}]}))\n"
            "else:\n"
            "    sys.stderr.write('unknown command: ' + ' '.join(args) + '\\n')\n"
            "    sys.exit(1)\n",
            encoding="utf-8",
        )
        self.fake_axo.chmod(self.fake_axo.stat().st_mode | stat.S_IXUSR)

    def git(self, *argv):
        return subprocess.check_output(
            ["git", *argv], cwd=self.root, env=self.env, text=True, stderr=subprocess.PIPE
        ).strip()

    def cli(self, *argv, code=0):
        p = subprocess.run(
            [sys.executable, "-B", "-P", "-m", "axo_fleet", *argv],
            cwd=self.root, env=self.env, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return json.loads(p.stdout)

    def test_main_container_layout_creates_sibling_fleet_worktree_without_codex_profile_for_pi(self):
        created = self.cli("fleet", "create", "parser", "--agent", "pi")
        expected = self.base / "demo" / "fleet-parser"
        self.assertEqual(Path(created["path"]), expected)
        self.assertTrue(expected.is_dir())
        self.assertNotIn("codex_profile", created)
        self.assertFalse((Path(self.env["HOME"]) / ".codex").exists())

    def test_axo_lifecycle_launch_list_status_send_capture_restart_and_attach(self):
        self.cli("fleet", "create", "engine", "--agent", "pi")
        axo = ("fleet", "--axo", str(self.fake_axo), "--socket", "/tmp/axo.sock")

        doc = self.cli(*axo, "doctor")
        self.assertEqual(doc["backend"], "axo")
        self.assertIn("pi", doc["installed_agents"])

        prev = self.cli(*axo, "launch", "engine", "--agent", "pi", "--preview")
        self.assertEqual(prev["preview"][0], str(self.fake_axo))
        self.assertIn("--agent", prev["preview"])

        launched = self.cli(*axo, "launch", "engine", "--agent", "pi")
        self.assertEqual(launched["session_id"], "sid-123")

        listed = self.cli(*axo, "list")
        self.assertEqual(listed["sessions"][0]["lane"], "engine")

        st = self.cli(*axo, "status", "engine")
        self.assertEqual(st["status"], "working")
        self.assertFalse(st["idle"])

        sent = self.cli(*axo, "send", "engine", "--delivery", "steer", "--message", "line1\nline2")
        self.assertEqual(sent["response"]["body"], "line1\nline2")
        self.assertIsNone(sent["response"]["ambient"])
        self.assertEqual(sent["response"]["socket"], "/tmp/axo.sock")
        self.assertIn("--message-file", sent["response"]["argv"])

        cap = self.cli(*axo, "capture", "engine", "--limit", "5")
        self.assertEqual(cap["history"]["messages"][0]["text"], "done")

        rec = self.cli(*axo, "restart", "engine")
        self.assertTrue(rec["recovered"]["recovered"])

        att = self.cli(*axo, "attach", "engine", "--preview")
        self.assertEqual(att["session_id"], "sid-123")
        self.assertEqual(att["preview"][-5:],
                         [str(self.fake_axo), "--socket", "/tmp/axo.sock", "attach", "sid-123"])


if __name__ == "__main__":
    unittest.main()
