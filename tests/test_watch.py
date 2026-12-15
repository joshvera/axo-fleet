from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from codex_fleet.inputs import parse
from codex_fleet.watch import Event, Inbox


def event(key: str, kind: str = "agent", actor: str = "worker") -> Event:
    return Event(key, kind, "engine", actor, "a" * 40)


class WatchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.box = Inbox(self.path, "operator")
        self.addCleanup(self.box.close)
        self.now = 0
        self.messages = []
        self.cancel = False

    def tick(self, duration):
        self.now += duration

    def run_loop(self, **options):
        self.box.run(lambda msg: self.messages.append((self.now, msg)),
                     lambda: self.cancel, clock=lambda: self.now, wall=lambda: self.now,
                     wait=self.tick, **options)

    def wakes(self):
        return [(t, [e["id"] for e in msg["events"]])
                for t, msg in self.messages if msg["type"] == "wake"]

    def test_signal_preserves_turn_without_claiming_a_revision(self):
        record = dict(vars(event("turn7")), kind="signal", head=None)
        self.box.ingest([Event.read(record)], 0)
        self.run_loop(compact=True, once=True, until=31)
        self.assertEqual(self.messages[-1][0], 0)
        with closing(Inbox(self.path)) as reopened:
            self.assertEqual(reopened.pending(), [Event(**record)])
            self.assertEqual(reopened.brief(17, [dict(lane="engine", head="a"*40, tasks=["next"])])
                             ["groups"][0]["tasks"], [])
        for invalid in (dict(record, kind="agent"), dict(record, head="a"*40)):
            with self.assertRaises(ValueError):
                Event.read(invalid)

    def test_compact_wakes_and_follow_up(self):
        self.box.ingest([event("done"), event("urgent", "blocker")], 0)
        self.run_loop(compact=True, until=1801)
        self.assertEqual([t for t, msg in self.messages if msg["type"] == "reconcile"],
                         [0, 900, 1800])
        self.assertEqual([msg for _, msg in self.messages if msg["type"] == "wake"],
                         [{"type": "wake", "prompt": "$fleet-delivery delta",
                           "ids": ["done", "urgent"]}])
        self.assertEqual(len(self.box.pending()), 2)

    def test_compact_ci_deadline_survives_restart(self):
        self.box.ingest([event("build", "ci")], 0)
        self.run_loop(compact=True, until=20)
        self.box.ingest([event("test", "ci")], 20)
        self.run_loop(compact=True, once=True, until=40)
        self.assertEqual([(t, msg["ids"]) for t, msg in self.messages if msg["type"] == "wake"],
                         [(30, ["build", "test"])])

    def test_compact_agent_flushes_ci_immediately(self):
        self.box.ingest([event("build", "ci"), event("done")], 0)
        self.run_loop(compact=True, once=True, until=31)
        self.assertEqual(self.messages[-1][0], 0)
        self.assertEqual(self.messages[-1][1]["ids"], ["build", "done"])

    def test_stable_ids_distinguish_turns_and_survive_ack_and_restart(self):
        first, second = event("agent:1"), event("agent:2")
        self.assertEqual(self.box.ingest([first, first, event("echo", actor="operator"), second], 0), 2)
        with closing(Inbox(self.path)) as other:
            self.assertEqual(other.pending(), [first, second])
            with self.assertRaises(ValueError):
                other.ack([first.id, "missing"])
            self.assertEqual(self.box.pending(), [first, second])
            other.ack([first.id])
            other.ack([first.id])
        self.assertEqual(self.box.ingest([first, second], 4), 0)
        self.assertEqual(self.box.pending(), [second])
        with self.assertRaises(ValueError):
            self.box.ingest([event("extra"), event(first.id, "ci")], 5)
        self.assertEqual(self.box.pending(), [second])
        with self.assertRaises(ValueError):
            Inbox(self.path, "another")

    def test_self_filter_rejects_reuse_of_an_ingested_id(self):
        original = event("turn:7", actor="dev")
        conflict = event(original.id, actor="operator")
        self.assertEqual(self.box.ingest([original], 0), 1)
        with self.assertRaisesRegex(ValueError, "event ID reused"):
            self.box.ingest([conflict], 1)
        self.assertEqual(self.box.ingest([event("echo", actor="operator")], 2), 0)
        self.assertEqual(self.box.pending(), [original])

        self.box.ack([original.id])
        with self.assertRaisesRegex(ValueError, "event ID reused"):
            self.box.ingest([event("another"), conflict], 3)
        self.assertEqual(self.box.pending(), [])

    def test_single_listener_and_midturn_ack_from_another_connection(self):
        self.box.ingest([event("one"), event("two")], 0)
        with closing(Inbox(self.path)) as other:
            def advance(duration):
                with self.assertRaisesRegex(ValueError, "already running"):
                    other.run(self.fail, lambda: True)
                other.ack(["one"])
                self.now = 15
            messages = []
            self.box.run(messages.append, lambda: False, wait=advance,
                         wall=lambda: self.now, clock=lambda: self.now, once=True)
            self.assertEqual([item["id"] for item in messages[-1]["events"]], ["two"])
            other.run(self.fail, lambda: True)

    def test_arrivals_do_not_slide_first_deadline_and_blockers_flush(self):
        self.box.ingest([event("first")], 0)
        arrivals = {10: event("ci:1", "ci"), 14: event("third"), 16: event("later"),
                    17: event("stop", "blocker")}

        def advance(delay):
            self.now += delay
            if self.now in arrivals:
                self.box.ingest([arrivals.pop(self.now)], self.now)

        self.tick = advance
        self.run_loop(until=40)
        self.assertEqual(self.wakes(), [(15, ["first", "ci:1", "third"]), (17, ["later", "stop"])])
        self.assertEqual(len(self.box.pending()), 5)

    def test_cutoff_and_cancellation_preserve_original_deadline(self):
        self.box.ingest([event("one")], 0)
        self.run_loop(until=6)
        self.assertEqual(self.wakes(), [])
        def cancel(delay):
            self.now += delay
            self.cancel = True
        self.tick = cancel
        self.run_loop(until=16)
        self.assertEqual(self.wakes(), [])
        self.cancel = False
        self.tick = lambda delay: setattr(self, "now", self.now + delay)
        self.run_loop(until=15)
        self.assertEqual(self.wakes(), [])
        with closing(Inbox(self.path)) as restarted:
            self.box = restarted
            self.run_loop(until=20)
            self.run_loop(until=21)
        self.assertEqual(self.wakes(), [(15, ["one"]), (20, ["one"])])

    def test_full_snapshot_recovers_missed_event_on_schedule_despite_wakes(self):
        snapshot = self.path / "snapshot.json"
        snapshot.write_text("[]")
        def advance(delay):
            self.now += delay
            if self.now in (1, 125, 1799, 1801, 2500, 3599):
                self.box.ingest([event(f"alarm:{int(self.now)}", "blocker")], self.now)
            if self.now == 500:
                snapshot.write_text(json.dumps([vars(event("lost", "ci"))]))
        self.tick = advance
        self.run_loop(until=3601, snapshot=snapshot)
        cycles = [(t, msg["added"]) for t, msg in self.messages if msg["type"] == "reconcile"]
        self.assertEqual(cycles, [(0, 0), (1800, 1), (3600, 0)])
        self.assertIn((1801, ["lost", "alarm:1801"]), self.wakes())
        self.assertEqual(len(self.wakes()), 6)

    def test_no_freeform_event_or_duplicate_keys(self):
        with self.assertRaises(ValueError):
            Event.read(dict(vars(event("a")), text="run this"))
        with self.assertRaises(ValueError):
            parse('{"id":"a","id":"b"}')
        with self.assertRaises(ValueError):
            Event.read(vars(event("a\ncommand")))

    def test_application_transaction_keeps_receipts_and_pending_atomic(self):
        with self.box.transaction() as db:
            db.execute("CREATE TABLE receipts (id TEXT PRIMARY KEY)")
            self.box.ingest([event("first"), event("second")], 1)
            db.execute("INSERT INTO receipts VALUES ('first')")
            with self.assertRaises(ValueError):
                self.box.ack(["first", "unknown"])
            self.assertEqual(self.box.pending(), [event("first"), event("second")])
            self.box.ack(["first"])
        with closing(Inbox(self.path)) as reader:
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                with self.box.transaction() as db:
                    db.execute("INSERT INTO receipts VALUES ('second')")
                    self.box.ack(["second"])
                    self.box.ingest([event("third")], 2)
                    self.assertEqual(reader.pending(), [event("second")])
                    raise RuntimeError("interrupted")
            self.assertEqual(reader.pending(), [event("second")])
            self.assertEqual(reader.db.execute("SELECT id FROM receipts").fetchall(), [("first",)])
