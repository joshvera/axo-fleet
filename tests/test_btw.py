"""Scripted Rex screens and actual command arguments. No running lane required."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from codex_fleet import btw
from codex_fleet.rollout import previous, side_parent
from codex_fleet.watch import classify_turn

MAIN = "• Working (12s • esc to interrupt)\n\n› Ask Codex to do anything\n  ? for shortcuts"
FOOT = "› Ask Codex to do anything\n  Side from main thread · ctrl+/ to switch · ctrl+c to archive"
SIDE = "› Progress?\n\n• Testing\n  two cases.\n\n" + FOOT
DIALOG = "Archive Progress?\n  › Cancel   Archive"


class SideChatTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.commands = []
        self.screens = []
        self.clock = 0.0
        self.windows = [dict(label="engine", focused_block_id="block:abc")]
        self.enterContext(patch.object(btw, "execute", self.rex))
        self.enterContext(patch.object(btw.time, "monotonic", lambda: self.clock))
        self.enterContext(patch.object(btw.time, "sleep", self.advance))

    def advance(self, seconds):
        self.clock += seconds

    def rex(self, argv, *, rex, timeout):
        self.assertTrue(rex)
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, 3 - self.clock)
        if argv[1] == "session":
            self.assertEqual(argv, ["rex", "session", "inspect", "demo", "--json"])
            return json.dumps(dict(session_id="session:xyz", windows=self.windows))
        self.assertEqual(argv[2:6], ["--session", "session:xyz", "--block", "block:abc"])
        if argv[1] == "capture":
            return self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]
        self.commands.append([argv[1], *argv[6:]])
        return ""

    def ask(self, *screens):
        self.screens = list(screens)
        return btw.ask("rex", "engine", "Progress?", "demo", 3, self.directory)

    def test_reply_and_confirmed_close_on_busy_main(self):
        partial = SIDE.replace("two cases.", "Working (1s • esc to interrupt)")
        result = self.ask(MAIN, MAIN, partial, partial, SIDE, SIDE, SIDE, DIALOG, DIALOG, SIDE + "\n" + MAIN)
        self.assertEqual(result["reply"], "Testing\n  two cases.")
        self.assertEqual(self.commands, [["send", "--", "/btw Progress?"], ["send-key", "enter"],
                                         ["send-key", "ctrl+c"], ["send-key", "right", "enter"]])

    def test_refuses_existing_side_chat_or_unknown_terminal_without_typing(self):
        for screen in (SIDE, MAIN + "\n ctrl+/ to switch", "$ ", "› unfinished input"):
            with self.subTest(screen=screen), self.assertRaises(ValueError):
                self.ask(screen)
        self.assertEqual(self.commands, [])

    def test_main_can_finish_during_question(self):
        screen = MAIN.replace(")\n", ")\n  └ Tip: shortcuts\n")
        idle = MAIN.split("\n", 1)[1]
        self.assertEqual(self.ask(screen, SIDE, SIDE, DIALOG, idle)["lane"], "engine")

    def test_idle_main_cannot_start_a_side_chat(self):
        idle = "• Finished.\n\n› Ask Codex to do anything\n  ? for shortcuts"
        for screen in (idle, MAIN + "\n" + idle):
            self.clock = 0
            with self.subTest(screen=screen), self.assertRaisesRegex(ValueError, "busy"):
                self.ask(screen)
        self.assertEqual(self.commands, [])

    def test_reply_quoting_confirmation_never_authorizes_keys(self):
        quoted = SIDE.replace("Testing", "Archive Progress? Cancel Archive")
        with self.assertRaises(ValueError):
            self.ask(MAIN, quoted, quoted, quoted)
        self.assertEqual(self.commands[-1], ["send-key", "ctrl+c"])

    def test_ambiguous_or_wrong_archive_choices_never_authorize_keys(self):
        for choices in ("› Cancel Delete Archive", "Cancel Archive", "Cancel › Archive",
                        "› Cancel Archive\nDelete", "› Cancel Archive\n" + DIALOG):
            self.clock = 0
            self.commands.clear()
            with self.subTest(choices=choices):
                with self.assertRaises(ValueError):
                    self.ask(MAIN, SIDE, SIDE, "Archive Progress?\n" + choices)
                self.assertEqual(self.commands[-1], ["send-key", "ctrl+c"])

    def test_duplicate_window_refuses_without_input(self):
        self.windows *= 2
        with self.assertRaisesRegex(ValueError, "exactly one"):
            self.ask(MAIN)
        self.assertEqual(self.commands, [])

    def test_stale_footer_and_changed_focus_never_interrupt_main(self):
        with self.assertRaisesRegex(ValueError, "disappeared"):
            self.ask(MAIN, SIDE, SIDE + "\n" + MAIN)
        self.assertEqual(self.commands[-1], ["send-key", "enter"])

    def test_wrong_reply_times_out_without_ctrl_c(self):
        with self.assertRaisesRegex(ValueError, "timed out"):
            self.ask(MAIN, SIDE.replace("Progress?", "Previous question"))
        self.assertEqual(self.commands, [["send", "--", "/btw Progress?"], ["send-key", "enter"]])

    def test_no_navigation_without_archive_confirmation(self):
        with self.assertRaisesRegex(ValueError, "without an archive confirmation"):
            self.ask(MAIN, SIDE, SIDE, MAIN)
        self.assertEqual(self.commands[-1], ["send-key", "ctrl+c"])

    def test_close_requires_return_to_main(self):
        with self.assertRaisesRegex(ValueError, "timed out"):
            self.ask(MAIN, SIDE, SIDE, DIALOG, SIDE)
        self.assertEqual(self.commands[-1], ["send-key", "right", "enter"])

    def test_unknown_rollout_is_distinct_from_confirmed_main(self):
        from codex_fleet.rollout import turn_owner
        root = self.directory / "sessions/2026/12/18"
        root.mkdir(parents=True)
        path = root / "rollout-date-main.jsonl"
        self.assertIsNone(turn_owner(self.directory, "main"))
        path.write_text("{")
        self.assertIsNone(turn_owner(self.directory, "main"))
        for extra, expected in [({}, None), (dict(thread_source="user"), "main"),
                                (dict(thread_source="tui_side_chat", forked_from_id="parent"), "parent")]:
            meta = dict(id="main", source="cli", **extra)
            path.write_text(json.dumps(dict(type="session_meta", payload=meta)))
            self.assertEqual(turn_owner(self.directory, "main"), expected)

    def test_side_rollout_cannot_become_restart_target(self):
        home = self.directory
        root = home / "sessions/2026/12/18"
        root.mkdir(parents=True)
        for ident, extra in [("main", {}), ("side", dict(thread_source="tui_side_chat", forked_from_id="main"))]:
            meta = dict(id=ident, cwd=str(home), **extra)
            path = root / f"rollout-1-{ident}.jsonl"
            path.write_text(json.dumps(dict(type="session_meta", payload=meta)) + "\n" +
                            json.dumps(dict(type="turn_context", payload=dict(sandbox_policy="read-only"))))
        self.assertEqual(previous(home, home, None).id, "main")
        with self.assertRaises(ValueError):
            previous(home, home, path)
        self.assertIsNone(side_parent(home, "main"))
        self.assertEqual(side_parent(home, "side"), "main")
        archive = home / "archived_sessions"
        archive.mkdir()
        path.rename(archive / path.name)
        self.assertEqual(classify_turn("side", side_parent(home, "side")), "side-chat")
        self.assertEqual(classify_turn("main", "main"), "agent-turn-complete")
