"""Run directly with Python 3.10+. The examples and clock are fictional."""
import itertools
import json
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "sdk"))
from agentguild_job_route import parse, screen

EXAMPLE = (HERE / "example.json").read_bytes()


class JobRoute(unittest.TestCase):
    def setUp(self):
        self.job = parse(EXAMPLE)
        self.first, self.second = self.job["workers"]
        self.portal, = self.job["routes"]

    def rows(self, now=2000000001, max_age=60):
        out = screen(self.job, now=now, max_age=max_age)
        self.assertEqual((out["decision"], out["authorized_actions"], out["reserved_entries"]),
                         ("hold", [], 0))
        return out["comparisons"]

    def test_split_identity(self):
        one, two = self.rows()
        self.assertEqual(one["missing"], {"delivery": ["signed_write"]})
        self.assertEqual(two["missing"], {"listing": ["prior_entry"]})
        self.assertFalse(any(row["recheck_candidate"] for row in (one, two)))

    def test_alternatives(self):
        self.job["routes"].append(dict(self.portal, id="paper", delivery=["other"],
                                       listing=[]))
        self.assertFalse(any(r["recheck_candidate"] for r in self.rows()))
        self.second["capabilities"].append("other")
        self.assertEqual([(r["worker"], r["route"]) for r in self.rows()
                          if r["recheck_candidate"]], [("b", "paper")])

    def test_unknown_steps(self):
        self.portal["delivery"] = None
        self.assertEqual(self.rows()[0]["unknown"], ["delivery"])
        self.assertFalse(self.rows()[0]["recheck_candidate"])
        self.portal["delivery"] = []
        self.assertTrue(self.rows()[0]["recheck_candidate"])
        del self.portal["award"]
        self.assertRaises(ValueError, self.rows)

    def test_fee_edges(self):
        self.first["capabilities"].append("signed_write")
        for own, total in itertools.product([0, 4, 5, 99, 100], [0, 4, 5, 49, 50, 100]):
            if own > total:
                continue
            self.first["entries"], self.job["total"] = own, total
            row = self.rows()[0]
            self.assertEqual(row["free_upper_bound"], max(0, min(5-own, 50-total)))
            self.assertEqual(row["recheck_candidate"], own < 5 and total < 50)
            self.assertEqual("worker_limit" in row["reasons"], own >= 100)

    def test_last_place_is_shared(self):
        self.portal.update(listing=[], delivery=[])
        self.assertEqual([r["free_upper_bound"] for r in self.rows()], [1, 1])
        self.job["total"] += 1
        self.assertFalse(any(r["recheck_candidate"] for r in self.rows()))

    def test_unknown_counts(self):
        self.first["entries"] = None
        self.assertEqual(self.rows()[0]["reasons"], ["counts_unknown"])
        self.job["total"] = 50
        self.assertEqual(self.rows()[0]["reasons"], ["outside_free_allowance"])
        self.job["total"] = None
        self.first["entries"] = 5
        self.assertEqual(self.rows()[0]["free_upper_bound"], 0)
        self.assertEqual(self.rows()[1]["reasons"], ["counts_unknown"])
        self.job["fee_rule"] = "unknown"
        self.assertEqual(self.rows()[0]["reasons"], ["fee_unknown"])

    def test_no_fee_still_checks_capabilities(self):
        self.job.update(fee_rule="no_fee", total=None)
        first, _ = self.rows()
        self.assertFalse(first["recheck_candidate"])
        self.assertIsNone(first["free_upper_bound"])
        self.portal["delivery"] = []
        self.assertTrue(self.rows()[0]["recheck_candidate"])

    def test_terms(self):
        self.portal["delivery"] = []
        for terms in ("other_asset", "unpaid", "unknown", "conflict"):
            self.job["terms"] = terms
            one = self.rows()[0]
            self.assertEqual(one["reasons"], ["terms_" + terms])
            self.assertFalse(one["recheck_candidate"])

    def test_clock(self):
        self.assertEqual(self.rows(max_age=1)[0]["reasons"], ["stale"])
        self.assertRaises(ValueError, self.rows, 1999999999)
        self.assertRaises(ValueError, self.rows, max_age=0)
        self.assertEqual(self.rows(now=self.job["deadline"], max_age=900)[0]["reasons"], ["expired"])
        self.job.update(deadline=None, window="closed")
        self.assertEqual(self.rows()[0]["reasons"], ["deadline_unknown", "window_closed"])
        self.job["window"] = "unknown"
        self.assertIn("window_unknown", self.rows()[0]["reasons"])

    def test_order(self):
        before = self.rows()
        self.job["workers"].reverse()
        self.first["capabilities"].reverse()
        self.assertEqual(self.rows(), before)

    def test_inconsistent_counts(self):
        for bad in (-1, 2**53, 1.0, False, "0", 0):
            self.job["total"] = bad
            self.assertRaises(ValueError, self.rows)
        self.job["total"] = 1
        self.second["entries"] = 1
        self.assertRaises(ValueError, self.rows)

    def test_no_duplicates(self):
        for seq in (self.job["routes"], self.job["workers"], self.first["capabilities"],
                    self.portal["delivery"]):
            seq.append(seq[0])
            self.assertRaises(ValueError, self.rows)
            seq.pop()

    def test_invalid_fields(self):
        for k, bad in [("fee_rule", "zero"), ("window", True), ("terms", "paid"),
                       ("schema", None), ("workers", []), ("routes", None),
                       ("deadline", -1), ("observed", 2**53)]:
            before = self.job[k]
            self.job[k] = bad
            self.assertRaises(ValueError, self.rows)
            self.job[k] = before
        self.portal["redirect"] = "unknown"
        self.assertRaises(ValueError, self.rows)
        del self.portal["redirect"]
        for bad in ("", "a/b", "A", "a"*32, 0, False, "a\n"):
            self.first["id"] = bad
            self.assertRaises(ValueError, self.rows)

    def test_invalid_json(self):
        self.assertEqual(parse(json.dumps(self.job).encode()), self.job)
        for bad in (b'{"a":{"b":1,"b":1}}', b'\xff', b'{', b'['*2000+b']'*2000,
                    b'{}'*64000, b'', "{}", b'{"a":NaN}', b'{"a":1.0}', b'{"a":Infinity}'):
            self.assertRaises(ValueError, parse, bad)


if __name__ == "__main__":
    unittest.main()
