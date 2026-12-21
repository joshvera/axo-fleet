import json
import os
from pathlib import Path
import select
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from axo_fleet.fleet import git

ROOT = Path(__file__).resolve().parents[1]


class CliTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "test repo"
        self.root.mkdir()
        self.env = {"HOME": str(self.root.parent / "home"), "PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT),
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                    "EXAMPLE_AMBIENT": "must not pass"}
        self.git("init", "-b", "base")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "commit", "--allow-empty", "-m", "fixture")
        self.head = self.git("rev-parse", "HEAD")
        self.lane = self.root.with_name("test repo.fleet-engine")

    def git(self, *argv):
        return subprocess.check_output(["git", *argv], cwd=self.root, env=self.env, text=True,
                                       stderr=subprocess.PIPE).strip()

    def cli(self, *argv, data=None, code=0, empty=False):
        p = subprocess.run([sys.executable, "-B", "-P", "-m", "axo_fleet", *argv],
                           cwd=self.root, env=self.env, input=json.dumps(data),
                           text=True, capture_output=True, timeout=10)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        if empty:
            self.assertEqual(p.stdout, "")
            return
        return json.loads(p.stdout)

    def test_inbox_paths_and_legacy_recovery(self):
        current = Path(self.cli("watch", "path")["state"])
        self.assertTrue(current.is_relative_to(self.env["HOME"]))
        self.cli("watch", "init", "--self", "owner")
        self.assertEqual(current.stat().st_mode & 0o077, 0)
        legacy = self.root / ".axo-fleet"
        self.cli("--state", str(legacy), "watch", "init", "--self", "old")
        self.assertIn("two inboxes", self.cli("watch", "pending", code=2)["error"])
        self.env["HOME"] = str(self.root.parent / "alternate")
        self.assertEqual(self.cli("watch", "path")["state"], str(legacy))
        self.assertEqual(self.cli("watch", "pending")["pending"], [])

    def test_platform_state_paths(self):
        from axo_fleet.state import default_state
        with patch.dict(os.environ, HOME="/home/example", XDG_STATE_HOME="/custom"):
            with patch.object(sys, "platform", "linux"):
                self.assertEqual(default_state().parent, Path("/custom/axo-fleet"))
                os.environ["XDG_STATE_HOME"] = "relative"
                self.assertEqual(default_state().parent, Path("/home/example/.local/state/axo-fleet"))
            with patch.object(sys, "platform", "darwin"):
                self.assertEqual(default_state().parent,
                                 Path("/home/example/Library/Application Support/axo-fleet"))

    def test_brief_keeps_heads_separate_and_does_not_ack(self):
        self.cli("watch", "init", "--self", "operator")
        queue = self.root / "queue.json"
        queue.write_text(json.dumps([{"lane":"engine", "head":self.head, "tasks":["lint","review"]}]))
        for key, head in [("first",self.head), ("second",self.head), ("third","a"*40)]:
            self.cli("watch", "ingest", data=dict(id=key, head=head, lane="engine",
                                                  kind="agent", actor="dev"))
        brief = self.cli("watch", "brief", "--queue", str(queue))
        self.assertEqual(brief["pending"], 3)
        self.assertEqual(brief["groups"][0]["events"], {"agent":["first","second"]})
        self.assertEqual(brief["groups"][0]["tasks"], ["lint","review"])
        self.assertEqual(brief["groups"][1]["tasks"], [])
        self.assertGreaterEqual(brief["oldest_seconds"], 0)
        queue.write_text('[{"lane":"engine","head":"bad","tasks":[]}]')
        self.cli("watch", "brief", "--queue", str(queue), code=2)
        self.assertEqual(len(self.cli("watch", "pending")["pending"]), 3)

    def test_shared_hook_filters_before_id_lookup_and_keeps_pending(self):
        self.cli("watch", "init", "--self", "operator")
        event = dict(id="turn:1", actor="worker", lane="engine", kind="agent", head=self.head)
        guard = ("watch", "ingest", "--expect-thread", "owner")
        foreign = dict(thread="other", event=event)
        self.assertEqual(self.cli(*guard, data=foreign), {"added": 0, "ignored": "side-chat"})
        self.assertEqual(self.cli("watch", "pending")["pending"], [])
        self.assertEqual(self.cli(*guard, data=dict(thread="owner", event=event)), {"added": 1})
        conflict = dict(thread="other", event=dict(event, kind="blocker"))
        self.assertEqual(self.cli(*guard, data=conflict), {"added": 0, "ignored": "foreign-thread"})
        self.cli(*guard, data=dict(event=event), code=2)
        self.cli(*guard, data=dict(thread=None, event=event), code=2)
        self.cli(*guard, data=dict(thread="owner", event={}), code=2)
        self.assertEqual(self.cli("watch", "pending")["pending"], [event])
        self.cli("watch", "ack", event["id"])
        self.assertEqual(self.cli(*guard, data=dict(thread="owner", event=event)), {"added": 0})

    def test_twig_failure_never_retries_with_a_second_checkout(self):
        binary = self.root.parent / "git-twig"
        binary.write_text("#!/bin/sh\nexit 1\n")
        binary.chmod(0o755)
        self.env["PATH"] = str(binary.parent) + os.pathsep + self.env["PATH"]
        self.assertTrue(self.cli("fleet", "create", "engine", "--preview")["preview"])
        result = self.cli("fleet", "create", "engine", code=2)
        self.assertIn("git twig new", result["error"])
        self.assertFalse(self.lane.exists())
        self.assertEqual(self.git("branch", "--list", "fleet/engine"), "")

    def test_preview_and_real_lane_are_isolated_and_never_replace_files(self):
        self.assertTrue(self.cli("fleet", "create", "engine", "--preview")["preview"])
        self.assertFalse(self.lane.exists())
        self.cli("fleet", "create", "../escape", code=2)
        self.lane.mkdir()
        existing = self.lane / "important"
        existing.write_text("keep")
        self.cli("fleet", "create", "engine", code=2)
        self.assertEqual(existing.read_text(), "keep")
        self.lane.rename(self.root.parent / "other")
        self.cli("fleet", "create", "engine")
        self.assertEqual(self.git("-C", str(self.lane), "branch", "--show-current"), "fleet/engine")
        self.assertEqual(self.git("branch", "--show-current"), "base")
        self.cli("fleet", "create", "engine", code=2)
        (self.lane / "change").write_text("new")
        self.assertFalse((self.root / "change").exists())
        self.assertIn("uncommitted", self.cli("delivery", "engine", "p", "s", code=2)["error"])
        self.git("-C", str(self.lane), "switch", "-q", "-c", "wrong")
        self.cli("fleet", "launch", "engine", "--session", "test", "--preview", code=2)

    def test_rex_list_uses_only_home_for_user_socket_discovery(self):
        home = self.root.parent / "fixture home"
        marker = home / "Library" / "Application Support" / "fake-rex"
        marker.parent.mkdir(parents=True)
        marker.touch()
        self.env.update(HOME=str(home), REX_SESSION="other", REX_BLOCK="other",
                        REX_SERVER="other", SSH_AUTH_SOCK="other", API_KEY="other")
        # A help probe can work even when the actual command cannot find its socket.
        (self.root / "block").write_text("""
import json, os, sys
from pathlib import Path

for key in ("REX_SESSION", "REX_BLOCK", "REX_SERVER", "SSH_AUTH_SOCK", "API_KEY", "EXAMPLE_AMBIENT"):
    if key in os.environ:
        sys.exit(5)
home = os.getenv("HOME")
if sys.argv[1:] == ["ls", "--help"]:
    print("  --session\\n  --json")
    if home:
        Path("probe-had-home").touch()
elif sys.argv[1:] == ["ls", "--session", "s", "--json"]:
    if not home or not (Path(home) / "Library" / "Application Support" / "fake-rex").is_file():
        sys.exit(4)
    print(json.dumps([{"id": "block:example"}]))
else:
    sys.exit(6)
""")
        result = self.cli("fleet", "--backend", "rex", "--rex", sys.executable, "list", "--session", "s")
        self.assertEqual(json.loads(result["output"]), [{"id": "block:example"}])
        self.assertTrue((self.root / "probe-had-home").exists())

    def test_git_environment_stays_restricted(self):
        self.env.update(HOME=str(self.root), REX_SERVER="other", API_KEY="other")
        with patch("os.environ", self.env), patch("subprocess.run", wraps=subprocess.run) as run:
            self.assertEqual(git(self.root, "rev-parse", "HEAD"), self.head)
        child = run.call_args.kwargs["env"]
        self.assertTrue({"HOME", "REX_SERVER", "API_KEY", "EXAMPLE_AMBIENT"}.isdisjoint(child))
        self.assertEqual(child["GIT_CONFIG_GLOBAL"], os.devnull)
        self.assertEqual(child["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(child["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(child["GIT_NO_LAZY_FETCH"], "1")

    def test_create_writes_a_scoped_lane_profile(self):
        import tomllib
        preview = self.cli("fleet", "create", "engine", "--preview")
        codex = Path(self.env["HOME"]) / ".codex"
        self.assertFalse(codex.exists())
        created = self.cli("fleet", "create", "engine")
        self.assertEqual(created["codex_profile"], preview["codex_profile"])
        name = created["codex_profile"]
        config = tomllib.loads((codex / f"{name}.config.toml").read_text())
        common = self.git("rev-parse", "--path-format=absolute", "--git-common-dir")
        gitdir = self.git("-C", str(self.lane), "rev-parse", "--absolute-git-dir")
        self.assertNotEqual(common, gitdir)
        self.assertEqual(config["default_permissions"], name)
        profile = config["permissions"][name]
        self.assertEqual(profile["extends"], ":read-only")
        self.assertFalse(profile["network"]["enabled"])
        roots = profile["filesystem"]
        for root in (common, gitdir, str(self.lane)):
            self.assertEqual(roots[root], "write")
        self.assertNotIn(str(self.root), roots)
        self.assertNotIn(str(self.root.parent), roots)
        self.assertEqual(list(codex.iterdir()), [codex / f"{name}.config.toml"])

    def test_full_access_lane_turns_the_sandbox_off_for_that_lane_only(self):
        import tomllib
        codex = Path(self.env["HOME"]) / ".codex"
        created = self.cli("fleet", "create", "renderer", "--full-access")
        self.assertTrue(created["full_access"])
        name = created["codex_profile"]
        config = tomllib.loads((codex / f"{name}.config.toml").read_text())
        self.assertEqual(config, {"default_permissions": ":danger-full-access"})
        preview = self.cli("fleet", "--backend", "rex", "--rex", "rex", "launch", "renderer", "--session", "s",
                           "--preview")
        self.assertEqual(preview["preview"][-6:],
                         ["--", "codex", "-p", name, "-s", "danger-full-access"])

        self.assertFalse(self.cli("fleet", "create", "engine")["full_access"])
        preview = self.cli("fleet", "--backend", "rex", "--rex", "rex", "launch", "engine", "--session", "s",
                           "--preview")
        self.assertNotIn("-s", preview["preview"])

    def test_codex_home_overrides_where_the_profile_goes(self):
        codex = self.root.parent / "codex home"
        self.env["CODEX_HOME"] = str(codex)
        name = self.cli("fleet", "create", "engine")["codex_profile"]
        self.assertTrue((codex / f"{name}.config.toml").is_file())
        self.assertFalse((Path(self.env["HOME"]) / ".codex").exists())

    def test_launch_requires_profile_unless_read_only(self):
        self.cli("fleet", "create", "engine")
        for config in (Path(self.env["HOME"]) / ".codex").iterdir():
            config.unlink()
        cmd = ("fleet", "--backend", "rex", "launch", "engine", "--session", "s", "--preview")
        self.assertIn("profile", self.cli(*cmd, code=2)["error"])
        self.assertEqual(self.cli(*cmd, "--read-only")["preview"][-3:], ["codex", "-s", "read-only"])

    def test_profile_preview_and_explicit_network(self):
        import tomllib
        name = self.cli("fleet", "create", "engine")["codex_profile"]
        target = Path(self.env["HOME"]) / ".codex" / f"{name}.config.toml"
        before = target.read_text()
        cmd = ("fleet", "profile", "engine", "--network")
        text = subprocess.check_output([sys.executable, "-P", "-m", "axo_fleet", *cmd],
                                       cwd=self.root, env=self.env, text=True)
        self.assertEqual(target.read_text(), before)
        self.assertEqual(tomllib.loads(text)["permissions"][name]["network"],
                         {"enabled": True, "mode": "full"})
        self.cli(*cmd, "--write")
        self.assertEqual(target.read_text(), text)

    def test_restart_uses_latest_lane_context_and_never_resumes_read_only_for_write(self):
        profile = self.cli("fleet", "create", "engine")["codex_profile"]
        sessions = Path(self.env["HOME"]) / ".codex/sessions/day"
        sessions.mkdir(parents=True)
        log = sessions / "rollout-1.jsonl"
        meta = dict(type="session_meta", payload=dict(cwd=str(self.lane), id="old-id"))
        writable = dict(type="turn_context", payload=dict(sandbox_policy=dict(type="workspace-write")))
        readonly = dict(type="turn_context", payload=dict(sandbox_policy=dict(type="read-only")))
        report = dict(type="event_msg", payload=dict(type="task_complete", last_agent_message="secret-report"))
        log.write_text("".join(json.dumps(r)+"\n" for r in [meta, writable, readonly, report]))
        other = sessions / "rollout-2.jsonl"
        other.write_text(json.dumps(dict(type="session_meta", payload=dict(cwd=str(self.root), id="other"))))
        cmd = ("fleet", "--backend", "rex", "restart", "engine", "--session", "s", "--preview")
        self.assertEqual(self.cli(*cmd)["preview"][-4:], ["resume", "old-id", "-s", "read-only"])
        argv = self.cli(*cmd, "--write")["preview"]
        self.assertEqual(argv[argv.index("--cwd")+1], str(self.lane))
        self.assertEqual(argv[-4:-1], ["codex", "-p", profile])
        self.assertNotIn("resume", argv)
        self.assertIn(str(log), argv[-1])
        self.assertIn("line 4", argv[-1])
        self.assertNotIn("secret-report", argv[-1])
        with log.open("a") as stream:
            stream.write(json.dumps(writable))
        self.assertEqual(self.cli(*cmd, "--write")["preview"][-4:], ["resume", "old-id", "-p", profile])
        self.cli(*cmd, "--rollout", str(other), code=2)

    def test_restart_ignores_only_a_partial_last_rollout_record(self):
        self.cli("fleet", "create", "engine")
        log = self.root / "rollout.jsonl"
        meta = dict(type="session_meta", payload=dict(cwd=str(self.lane), id="session"))
        context = dict(type="turn_context", payload=dict(sandbox_policy=dict(type="read-only")))
        complete = (json.dumps(meta) + "\n" + json.dumps(context) + "\n").encode()
        cmd = ("fleet", "--backend", "rex", "restart", "engine", "--session", "s", "--rollout", str(log), "--preview")
        for tail in [b'{"type":', b'{"message":"\xf0\x9f']:
            log.write_bytes(complete + tail)
            self.assertEqual(self.cli(*cmd)["preview"][-4:], ["resume", "session", "-s", "read-only"])
            self.assertNotIn("resume", self.cli(*cmd, "--write")["preview"])
        log.write_bytes(complete + b'{"type":\n')
        self.assertEqual(self.cli(*cmd, code=2)["action"], "hold")

    def test_launch_rejects_invalid_overrides_before_rex(self):
        self.cli("fleet", "create", "engine")
        (self.root / "window").write_text("open('rex-called', 'w').close()")
        for option in ("--model=Bad", "--model=a:b", "--model=a b", "--model=",
                       "--model=-flag", "--effort=xhigh", "--effort="):
            with self.subTest(option=option):
                result = self.cli("fleet", "--backend", "rex", "--rex", sys.executable, "launch", "engine",
                                  "--session", "s", option, code=2)
                self.assertIn("error", result)
                self.assertFalse((self.root / "rex-called").exists())
        result = self.cli("fleet", "--backend", "rex", "--rex", sys.executable, "launch", "engine",
                          "--session", "s", "--model", "-flag", code=2)
        self.assertIn("error", result)
        self.assertFalse((self.root / "rex-called").exists())

    def test_fake_rex_argv_environment_and_missing_capability(self):
        profile = self.cli("fleet", "create", "engine")["codex_profile"]
        preview = self.cli("fleet", "--backend", "rex", "--rex", "missing-executable", "launch", "engine",
                           "--session", "example", "--preview")
        self.assertEqual(preview["preview"][-4:], ["--", "codex", "-p", profile])
        # Use Python as the executable and these temporary scripts as its subcommands.
        fake = '''
import json, os, sys
if "--help" in sys.argv:
    for option in ("session", "block", "trim", "cwd", "shell", "json", "submit"):
        print("  --" + option)
else:
    print(json.dumps([sys.argv, os.getenv("EXAMPLE_AMBIENT")]))
'''
        for command in ("window", "block", "capture", "send"):
            (self.root / command).write_text(fake)
        rex = ("fleet", "--backend", "rex", "--rex", sys.executable)
        self.cli(*rex, "doctor")
        launch = ["window", "new", "--session", "s", "--cwd", str(self.lane),
                  "--shell", "none", "--json", "engine", "--", "codex", "-p", profile]
        for options, extra in [
            ([], []),
            (["--model", "custom_1"], ["-m", "custom_1"]),
            (["--effort", "low"], ["-c", "model_reasoning_effort=low"]),
            (["--model", "gpt-6.3-astra", "--effort", "high"],
             ["-m", "gpt-6.3-astra", "-c", "model_reasoning_effort=high"]),
        ]:
            with self.subTest(options=options):
                args = (*rex, "launch", "engine", "--session", "s", *options)
                self.assertEqual(self.cli(*args, "--preview")["preview"],
                                 [sys.executable, *launch, *extra])
                self.assertEqual(json.loads(self.cli(*args)["output"]), [launch + extra, None])
        for action, options, expected in [
            ("list", [], ["block", "ls", "--session", "s", "--json"]),
            ("capture", ["--block", "b"], ["capture", "--session", "s", "--block", "b", "--trim"]),
        ]:
            out = self.cli(*rex, action, "--session", "s", *options)
            self.assertEqual(json.loads(out["output"]), [expected, None])
        send = (*rex, "send", "--session", "s", "--block", "b")
        message = "--flag $(echo example) ' ;"
        out = self.cli(*send, "--message=" + message)
        self.assertEqual(json.loads(out["output"]),
                         [["send", "--session", "s", "--block", "b", "--submit", "--", message], None])
        self.cli(*send, "--message", "unsafe\ninput", code=2)
        (self.root / "send").write_text(fake.replace('"submit"', '"submit-later"'))
        self.assertIn("--submit", self.cli(*send, "--message", "test", code=2)["error"])
        self.cli(*rex, "doctor", code=2)

    def test_live_local_listener_terminates_without_handling_work(self):
        self.cli("watch", "init", "--self", "operator")
        event = dict(id="alert", kind="blocker", lane="engine", actor="worker", head=self.head)
        self.cli("watch", "ingest", data=event)
        with subprocess.Popen([sys.executable, "-B", "-P", "-m", "axo_fleet", "watch", "run"],
                              cwd=self.root, env=self.env, stdout=subprocess.PIPE) as listener:
            try:
                self.assertTrue(select.select([listener.stdout], [], [], 5)[0])
                self.assertEqual(json.loads(listener.stdout.readline())["type"], "reconcile")
                self.cli("watch", "run", "--until", "0", code=2)
                listener.terminate()
                self.assertEqual(listener.wait(timeout=5), 0)
            finally:
                if listener.poll() is None:
                    listener.terminate()
        self.assertEqual(self.cli("watch", "pending")["pending"], [event])
        self.cli("watch", "run", "--until", "0", code=0, empty=True)

    def test_delivery_rejects_changed_submodule_even_when_ignored(self):
        self.cli("fleet", "create", "engine")
        lane = ("-C", str(self.lane))
        dependency = ("-C", str(self.lane / "dep"))
        commit = ("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                  "commit", "--allow-empty", "-m")
        self.git(*lane, "init", "-b", "base", "dep")
        self.git(*dependency, *commit, "pinned")
        self.git(*lane, "submodule", "add", "./dep", "dep")
        self.git(*lane, *commit, "pin dependency")
        self.git(*lane, "config", "submodule.dep.ignore", "all")
        head = self.git(*lane, "rev-parse", "HEAD")
        policy = dict(routes={"engine": ["peer"]}, slots=1, budget=8, reserve=2, required=["test"])
        status = dict(head=head, author="dev", spent=2, cost=4, active=[],
                      review=dict(reviewer="peer", verdict="READY", head=head),
                      checks={"test": dict(result="success", head=head)})
        (self.root / "policy").write_text(json.dumps(policy))
        (self.root / "status").write_text(json.dumps(status))
        delivery = ("delivery", "engine", "policy", "status")
        self.assertEqual(self.cli(*delivery)["action"], "operator-decision")

        self.git(*dependency, *commit, "advance dependency")
        self.assertNotEqual(self.git(*dependency, "rev-parse", "HEAD"),
                            self.git(*lane, "rev-parse", "HEAD:dep"))
        self.assertEqual(self.git(*lane, "status", "--porcelain"), "")
        result = self.cli(*delivery, code=2)
        self.assertEqual(result["action"], "hold")
        self.assertIn("uncommitted", result["error"])

    def test_pending_event_to_advice_requires_current_lane_head(self):
        self.cli("fleet", "create", "engine")
        self.cli("watch", "init", "--self", "operator")
        event = dict(id="ci:1", kind="ci", lane="engine", actor="runner", head=self.head)
        self.assertEqual(self.cli("watch", "ingest", data=event), {"added": 1})
        policy = dict(routes={"engine": ["peer"]}, slots=1, budget=8, reserve=2, required=["test"])
        status = dict(head=self.head, author="dev", spent=2, cost=4, active=[], review=None,
                      checks={"test": dict(result="success", head=self.head)})
        (self.root / "policy").write_text(json.dumps(policy))
        (self.root / "status").write_text(json.dumps(status))
        delivery = ("delivery", "engine", "policy", "status", "--event", "ci:1")
        self.cli("watch", "ingest", data=dict(event, id="signal:1", kind="signal", head=None))
        self.cli(*delivery[:-1], "signal:1", code=2)
        self.cli("watch", "ack", "signal:1")
        self.assertEqual(self.cli(*delivery)["action"], "request-review")
        status["review"] = dict(reviewer="peer", verdict="READY", head=self.head)
        (self.root / "status").write_text(json.dumps(status))
        self.assertEqual(self.cli(*delivery)["action"], "operator-decision")
        self.assertEqual(self.cli("watch", "pending")["pending"], [event])
        self.git("-C", str(self.lane), "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "commit", "--allow-empty", "-m", "moved")
        self.cli(*delivery, code=2)
        self.assertEqual(self.cli(*delivery[:-2])["action"], "hold")
        self.cli("watch", "ack", "ci:1")
        self.assertEqual(self.cli("watch", "pending")["pending"], [])

    def test_delivery_routes_a_verified_push_and_holds_stale_ready(self):
        remote = self.root.parent / "remote.git"
        self.git("init", "--bare", str(remote))
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "origin", "HEAD:refs/heads/fleet/engine")
        policy = dict(routes={"engine": ["peer"]}, slots=1, budget=8, reserve=2, required=["test"])
        status = dict(head=self.head, author="dev", spent=2, cost=4, active=[], review=None,
                      checks={"test": dict(result="success", head=self.head)})
        record = dict(status="review", branch="fleet/engine", head=self.head, repo="org/repo")
        (self.root / "policy").write_text(json.dumps(policy))
        (self.root / "handoff").write_text("HANDOFF " + json.dumps(record))
        cmd = ("delivery", "engine", "policy", "status", "--handoff", "handoff")
        self.assertIn("prefix", self.cli(*cmd, "--branch-prefix", "team/", code=2)["error"])
        cmd += ("--branch-prefix", "fleet/")
        for review, action in [(None, "request-review"),
                               (dict(reviewer="peer", verdict="READY", head="0"*40), "hold"),
                               (dict(reviewer="peer", verdict="READY", head=self.head), "operator-decision")]:
            status["review"] = review
            (self.root / "status").write_text(json.dumps(status))
            self.assertEqual(self.cli(*cmd)["action"], action)
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "commit", "--allow-empty", "-m", "advance")
        self.git("push", "origin", "HEAD:refs/heads/fleet/engine")
        self.assertIn("tip", self.cli(*cmd, code=2)["error"])

    def test_handoff_rejects_main_and_checks_optional_prefix(self):
        remote = self.root.parent / "origin.git"
        self.git("clone", "--bare", str(self.root), str(remote))
        self.git("-C", str(remote), "update-ref", "refs/heads/main", self.head)
        self.git("-C", str(remote), "update-ref", "refs/heads/topic/work", self.head)
        self.git("remote", "add", "origin", str(remote))
        result = self.cli("check-handoff", data=dict(branch="main", head=self.head), code=2)
        self.assertIn("main", result["error"])
        topic = dict(branch="topic/work", head=self.head)
        self.assertIn("prefix", self.cli("check-handoff", "--branch-prefix", "team/",
                                         data=topic, code=2)["error"])
        self.assertEqual(self.cli("check-handoff", "--branch-prefix", "topic/",
                                  data=topic)["action"], "branch-verified")
