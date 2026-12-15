"""Run the real CLI in a disposable repository with synthetic local evidence."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def demo(repo: Path) -> None:
    env = {"CODEX_HOME": str(repo.parent / "codex"), "PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT),
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def cli(*args: str, data: dict | None = None) -> dict:
        print(">", "codex-fleet", "--state", ".codex-fleet", *args, flush=True)
        output = subprocess.check_output(
            [sys.executable, "-B", "-P", "-m", "codex_fleet", "--state", ".codex-fleet", *args], input=json.dumps(data),
            cwd=repo, env=env, timeout=25, text=True,
        )
        print(output, end="")
        return json.loads(output.splitlines()[-1])

    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "base"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "-c", "user.name=Demo", "-c", "user.email=demo@example.invalid",
                    "commit", "-q", "--allow-empty", "-m", "start"], cwd=repo, env=env, check=True)
    head = cli("fleet", "create", "engine")["head"]
    cli("fleet", "launch", "engine", "--session", "demo", "--preview")
    cli("watch", "init", "--self", "operator")
    for key, kind, actor in [("turn:1", "agent", "dev"), ("run:1", "ci", "runner")]:
        cli("watch", "ingest", data=dict(id=key, kind=kind, actor=actor, lane="engine", head=head))
    wake = cli("watch", "run", "--once")
    policy = dict(routes={"engine": ["peer"]}, slots=1, budget=10, reserve=2, required=["test"])
    status = dict(head=head, author="dev", active=[], spent=3, cost=5, review=None,
                  checks={"test": dict(head=head, result="success")})
    local = repo / ".codex-fleet"
    (local / "policy.json").write_text(json.dumps(policy))
    evidence = local / "status.json"
    evidence.write_text(json.dumps(status))
    advice = ("delivery", "engine", ".codex-fleet/policy.json", ".codex-fleet/status.json",
              "--event", "run:1")
    cli(*advice)
    status["review"] = dict(reviewer="peer", head=head, verdict="READY")
    evidence.write_text(json.dumps(status))
    cli(*advice)
    # This synthetic operator has finished both items.
    cli("watch", "ack", *(e["id"] for e in wake["events"]))
    cli("watch", "pending")


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        demo(Path(directory) / "project")
