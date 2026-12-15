"""Run with python3 -m unittest discover -s verifiers/recovery-coverage."""
from copy import deepcopy
from itertools import permutations
import unittest

from example import assess, cases, fixture, roster


class CoverageTest(unittest.TestCase):
    def report(self, d, state=None, complete=None):
        before = deepcopy(d)
        v = assess(d)
        self.assertEqual(d, before)
        for name in ("authorizes_payment", "authorizes_replay", "authorizes_status_read",
                     "proves_delivery", "authorizes_signature"):
            self.assertIs(v[name], False)
        if state:
            self.assertEqual(v["state"], state)
        if complete is not None:
            self.assertEqual(v["complete_workers"], complete)
        if v["state"] == "hold":
            self.assertNotIn("complete_workers", v)
            self.assertNotIn("survives_one_worker_loss", v)
        else:
            self.assertIs(v["survives_one_worker_loss"], len(v["complete_workers"]) >= 2)
        return v

    def test_missing_result_authority(self):
        d = fixture()
        r = self.report(d, "split_access", [])
        self.assertEqual(r["status_workers"], [1])
        self.assertEqual(r["result_workers"], [2])

    def test_full_matrix_sample(self):
        states = ["split_access", "multiple_workers", "single_worker", "incomplete"]
        ok = [[], [1, 2], [1], []]
        for d, expected, ids in zip(cases().values(), states, ok):
            self.report(d, expected, ids)

    def test_pre_bound_client_key(self):
        d = dict(roster([3, 2]), locator="client_key")
        self.report(d, "single_worker", [1])

    def test_missing_pointer(self):
        for kind in ("missing", "resubmit"):
            d = dict(roster([3, 3]), locator=kind)
            r = self.report(d, "incomplete", [])
            self.assertEqual(r["status_workers"], [])

    def test_pointer_without_access(self):
        d = dict(roster([0, 0]), locator="pointer_only")
        self.report(d, "incomplete", [])

    def test_payment_capability_cannot_replace_message(self):
        d = roster([3])
        d["workers"][0]["result"]["method"] = "payment_only"
        r = self.report(d, "incomplete", [])
        self.assertEqual(r["status_workers"], [1])
        self.assertEqual(r["details"][0]["result"], "method_mismatch")

    def test_no_payment_based_fallback(self):
        for method in ("unknown", "payment_only", "resubmit"):
            d = roster([3])
            d["result"]["method"] = method
            d["workers"][0]["result"]["method"] = method
            r = self.report(d, "incomplete", [])
            self.assertEqual(r["details"][0]["result"], "no_read_method")

    def test_identical_proof_type_distinct_scope(self):
        d = roster([3])
        d["result"]["method"] = d["status"]["method"]
        d["workers"][0]["result"] = deepcopy(d["workers"][0]["status"])
        r = self.report(d, "incomplete", [])
        self.assertEqual(r["details"][0]["result"], "wrong_binding")

    def test_wrong_principal_job_or_worker(self):
        for key in ("worker", "scope", "principal"):
            for leg in ("status", "result"):
                d = roster([3, 3])
                d["workers"][0][leg][key] += 1
                self.report(d, "single_worker", [2])

    def test_offline_worker(self):
        d = roster([3, 3, 1])
        d["workers"][1]["available"] = False
        self.report(d, "single_worker", [1])

    def test_unverified_proof(self):
        for stage in ("status", "result"):
            d = roster([3, 1])
            d["workers"][0][stage]["verified"] = False
            self.report(d, complete=[])

    def test_public_read_needs_local_checks(self):
        d = roster([3])
        d["status"]["method"] = "public_read"
        d["workers"][0]["status"]["method"] = "public_read"
        self.report(d, "single_worker", [1])
        d["workers"][0]["status"] = None
        self.report(d, "incomplete", [])

    def test_metered_and_unknown(self):
        for leg in ("status", "result"):
            for fee in ("metered", "unknown"):
                d = roster([3, 3])
                d[leg]["fee"] = fee
                r = self.report(d, "incomplete", [])
                self.assertEqual(r["details"][1][leg], "fee_" + fee)

    def test_untrusted_route_and_write(self):
        for leg in ("status", "result"):
            for field in ("bound", "read_only"):
                d = roster([3, 3])
                d[leg][field] = False
                r = self.report(d, "incomplete", [])
                self.assertEqual(r["details"][0][leg], "unverified_route")

    def test_terminal_and_conflict(self):
        for status in ("unavailable", "conflict", "delivered"):
            self.report(dict(roster([3, 3]), outcome=status), "stop_" + status, [])

    def test_deadlines_and_opening(self):
        for leg in ("status", "result"):
            for parent, field in [("route", "opens"), ("grant", "valid_from"),
                                  ("route", "closes"), ("grant", "expires")]:
                for t in range(96, 126):
                    d = roster([3])
                    part = d[leg] if parent == "route" else d["workers"][0][leg]
                    part[field] = t
                    works = t <= 98 if field in ("opens", "valid_from") else t > 122
                    self.report(d, complete=[1] if works else [])

    def test_sort(self):
        d = roster([2, 1, 3, 0, 3])
        base = self.report(d, "multiple_workers", [3, 5])
        for order in permutations(d["workers"]):
            self.assertEqual(assess(dict(d, workers=list(order))), base)

    def test_limit(self):
        self.report(roster([3] * 32), "multiple_workers", list(range(1, 33)))
        self.report(roster([3] * 33), "hold")
        self.report(roster([]), "hold")

    def test_duplicate(self):
        d = roster([3, 3])
        d["workers"][1] = deepcopy(d["workers"][0])
        self.report(d, "hold")

    def test_bad_inputs(self):
        for bad in [True, {}, None, (1,), 0, "text", dict(fixture(), extra="extra")]:
            self.report(bad, "hold")
        for key, bad in [("scope", True), ("principal", 0), ("now", 0), ("budget", 0),
                         ("uncertainty", -1), ("now", 2**53 - 3), ("outcome", "complete"),
                         ("status", "yes"), ("workers", None), ("locator", "external")]:
            self.report(dict(fixture(), **{key: bad}), "hold")

    def test_bad_grants(self):
        for key, bad in [("worker", False), ("verified", 1), ("scope", 1.0), ("principal", None),
                         ("method", "pay"), ("stage", []), ("valid_from", -1), ("expires", 2**53)]:
            d = roster([3])
            d["workers"][0]["result"][key] = bad
            self.report(d, "hold")

    def test_masked_malformed(self):
        d = dict(roster([3, 3]), outcome="delivered")
        d["workers"][0]["status"]["secret"] = "never accept"
        self.report(d, "hold")


if __name__ == "__main__":
    unittest.main()
