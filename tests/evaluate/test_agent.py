import unittest
from modules.c.agent import assess, ROLES


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(run_status="completed", oracle_reliable=True, execution_succeeded=True,
                        candidate_count=1, detected=True, wrong_observations=1)
        self.result = dict(versions={r: dict(status="return", class_loading_verified=True, value=v)
                                     for r, v in zip(ROLES, (4, -1, 4))},
                           oracle=dict(status="evaluated", reference=dict(trusted=True),
                                       classification="patch_regression"),
                           evidence=dict(arguments=["example"]))

    def test_finding(self):
        status, hits = assess(self.row, [self.result])
        self.assertEqual(status, "detected")
        self.assertEqual(hits[0]["values"]["patch"], -1)

    def test_untrusted(self):
        self.result["oracle"]["reference"]["trusted"] = False
        self.assertEqual(assess(self.row, [self.result]), ("unknown", []))

    def test_unverified_class(self):
        self.result["versions"]["patch"]["class_loading_verified"] = False
        self.assertEqual(assess(self.row, [self.result]), ("unknown", []))

    def test_inconsistent(self):
        self.row["detected"] = False
        self.assertEqual(assess(self.row, [self.result]), ("inconsistent", []))

    def test_timeout(self):
        self.row["run_status"] = "timeout"
        self.assertEqual(assess(self.row, []), ("timeout", []))
