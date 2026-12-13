import unittest

from codex_fleet.delivery import decide

HEAD = "a" * 40
OLD = "b" * 40


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.policy = dict(routes={"engine": ["writer", "peer", "other"]},
                           slots=2, budget=10, reserve=3, required=["test", "lint"])
        self.status = dict(head=HEAD, author="writer", active=["peer"], spent=5, cost=2,
                           checks={name: dict(head=HEAD, result="success") for name in ("test", "lint")},
                           review=None)
        self.ready = dict(reviewer="other", head=HEAD, verdict="READY")

    def decide(self, **changes):
        return decide("engine", HEAD, self.policy, dict(self.status, **changes))

    def test_ordered_independent_routing_and_admission_boundaries(self):
        self.assertEqual(self.decide(), dict(lane="engine", head=HEAD, action="request-review",
                                             reviewer="other"))
        self.assertEqual(self.decide(active=[])["reviewer"], "peer")
        for changes in (dict(cost=3), dict(active=["peer", "busy"]), dict(head=OLD)):
            self.assertEqual(self.decide(**changes)["action"], "hold")
        self.policy["routes"] = {"engine": ["WRITER", "peer"]}
        self.assertEqual(self.decide()["action"], "hold")
        self.policy["routes"] = {}
        self.assertEqual(self.decide(review=self.ready)["action"], "hold")

    def test_exact_review_and_every_required_check_gate_operator_decision(self):
        self.status["review"] = self.ready
        self.assertEqual(self.decide()["action"], "operator-decision")
        for patch in (dict(head=OLD), dict(reviewer="writer"), dict(reviewer="stranger"),
                      dict(verdict="ready"), dict(verdict="BLOCKED")):
            with self.subTest(patch=patch):
                self.assertEqual(self.decide(review=dict(self.ready, **patch))["action"], "hold")
        checks = self.status["checks"]
        for updates in (dict(head=OLD), dict(result="skipped"), dict(result="pending"),
                        dict(result="failure")):
            wrong = dict(checks, lint=dict(checks["lint"], **updates))
            self.assertEqual(self.decide(checks=wrong)["action"], "hold")
        self.assertEqual(self.decide(checks={"test": checks["test"]})["action"], "hold")
        self.policy["required"] = []
        self.assertEqual(self.decide()["action"], "hold")

    def test_malformed_or_missing_evidence_never_admitted(self):
        for changes in (dict(spent=-1), dict(active="peer"), dict(cost=True),
                        dict(head=HEAD[:7]), dict(review={}), dict(checks=[])):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.decide(**changes)
