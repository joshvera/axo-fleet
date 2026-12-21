import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "examples" / "claude-stop-guard.sh"


class StopGuardTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.state = self.root / "state"
        self.env = {
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(ROOT),
            "FLEET_PYTHON": sys.executable,
            "FLEET_STATE": str(self.state),
            "FLEET_ORCHESTRATOR_SESSION": "orch-1",
            "FLEET_LISTENER_PATTERN": "python",
        }
        subprocess.run(
            [sys.executable, "-B", "-P", "-m", "axo_fleet", "--state", str(self.state),
             "watch", "init", "--self", "orchestrator"],
            cwd=self.root, env=self.env, check=True, capture_output=True, text=True,
        )

    def run_guard(self, session_id: str, extra_env: dict | None = None) -> str:
        env = dict(self.env, **(extra_env or {}))
        p = subprocess.run(
            ["/bin/sh", str(GUARD)],
            cwd=self.root, env=env,
            input=json.dumps({"session_id": session_id}),
            text=True, capture_output=True, check=True, timeout=10,
        )
        return p.stdout.strip()

    def test_ignores_other_sessions(self):
        self.assertEqual(self.run_guard("other-session"), "")

    def test_blocks_when_pending_events_exist(self):
        event = json.dumps({"id": "e1", "kind": "signal", "lane": "engine", "actor": "dev", "head": None})
        subprocess.run(
            [sys.executable, "-B", "-P", "-m", "axo_fleet", "--state", str(self.state),
             "watch", "ingest"],
            cwd=self.root, env=self.env, input=event, text=True, check=True, capture_output=True,
        )
        out = json.loads(self.run_guard("orch-1"))
        self.assertEqual(out["decision"], "block")
        self.assertIn("1 unhandled", out["reason"])

    def test_blocks_when_no_listener_running_and_passes_when_clear(self):
        out = json.loads(self.run_guard("orch-1", {"FLEET_LISTENER_PATTERN": "definitely-not-running-99999"}))
        self.assertEqual(out["decision"], "block")
        self.assertIn("No watch listener", out["reason"])
        self.assertEqual(self.run_guard("orch-1"), "")


if __name__ == "__main__":
    unittest.main()
