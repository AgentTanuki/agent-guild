"""Invented records only. Run directly under Python 3.10+."""
from itertools import permutations
import json
from pathlib import Path
import subprocess
import sys
import unittest

import retry_warning as rw

ROOT = Path(__file__).resolve().parent


def example():
    ctx = dict(job=7, worker=2, terms=1, policy=3, next_round=9, previous_worker_round=6, prior_count=2)
    a = dict(job=7, worker=2, terms=1, policy=3, round=4, submission=8,
             outcome="submission_expired", bond="50000", returned="50000",
             forfeited="0", earned="0")
    b = dict(a, round=6)
    return dict(context=ctx, history=[a, b], schema=rw.SCHEMA)


class Worker(unittest.TestCase):
    def setUp(self):
        sample = example()
        self.ctx, self.rows = sample["context"], sample["history"]

    def run_check(self, rows=None, **overrides):
        return rw.check({**self.ctx, **overrides}, self.rows if rows is None else rows)

    def test_vector(self):
        payload = (ROOT / "example.json").read_bytes()
        self.assertEqual(json.loads(payload), example())
        actual = rw.parse(payload)
        self.assertEqual(actual, json.loads((ROOT / "expected.json").read_bytes()))
        self.assertEqual(actual["reason"], "recheck_verifier")
        self.assertEqual(actual["warning_key"]["second_round"], 6)
        self.assertEqual(actual["usdc_millionths"],
                         dict(posted="100000", returned="100000", forfeited="0", earned="0"))

    def test_warning_stays_stable(self):
        key = self.run_check()["warning_key"]
        for n in range(7, 17):
            self.rows.append(dict(self.rows[0], round=n))
            r = self.run_check(previous_worker_round=n, prior_count=len(self.rows), next_round=n+1)
            self.assertEqual(r["warning_key"], key)
            self.assertEqual(r["repeated_expiries"], len(self.rows))
            self.assertFalse(any(r[k] for k in ("restores_budget", "authorizes_retry", "authorizes_payment")))

    def test_duplicate_copies_and_order(self):
        for duplicates in (1, 2, 8, 128, 256):
            for rows in permutations(self.rows):
                r = self.run_check(list(rows) * duplicates)
                self.assertEqual(r["duplicates"], 2*(duplicates-1))
                self.assertEqual(r["usdc_millionths"]["returned"], "100000")
                self.assertEqual(r["usdc_millionths"]["earned"], "0")

    def test_different_context(self):
        self.assertEqual(self.run_check([], prior_count=0, previous_worker_round=0)["reason"],
                         "no_recorded_round")
        self.assertIsNone(self.run_check(terms=2)["warning_key"])
        self.assertIsNone(self.run_check(policy=4)["warning_key"])
        self.rows[0]["submission"] = 3
        self.assertEqual(self.run_check()["repeated_expiries"], 1)

    def test_paid_after_expiry(self):
        self.rows.append(dict(self.rows[0], round=7, outcome="settled", earned="100001"))
        r = self.run_check(prior_count=3, previous_worker_round=7)
        self.assertEqual(r["reason"], "check_prior_completion")
        self.assertIsNone(r["warning_key"])
        self.assertEqual(r["usdc_millionths"]["returned"], "150000")
        self.assertEqual(r["usdc_millionths"]["earned"], "100001")

    def test_forfeit_on_new_round(self):
        for state in ("claim_expired", "submission_rejected"):
            r = self.run_check([self.rows[0], dict(self.rows[1], outcome=state,
                returned="0", forfeited="50000", submission=None if state=="claim_expired" else 8)])
            self.assertEqual(r["reason"], "check_forfeiture")
            self.assertEqual(r["usdc_millionths"],
                             dict(posted="100000", returned="50000", forfeited="50000", earned="0"))

    def test_large_integer_precision(self):
        large = str(rw.MAX_VALUE)
        rows = [dict(row, bond=large, returned=large) for row in self.rows]
        self.assertEqual(self.run_check(rows)["usdc_millionths"]["returned"],str(2*rw.MAX_VALUE))

    def test_conflicts_and_gaps(self):
        for bad in (dict(previous_worker_round=5), dict(prior_count=1), dict(next_round=6),
                    dict(job=0), dict(worker=9), dict(terms=True), dict(policy=rw.UINT+1),
                    dict(next_round=7.0), dict(extra=0)):
            with self.assertRaises(ValueError):
                self.run_check(**bad)
        for alt in ([self.rows[1]], self.rows * 257, self.rows + [dict(self.rows[1], submission=9)]):
            with self.assertRaises(ValueError):
                self.run_check(alt)

    def test_unknown_or_partial_outcome(self):
        for changes in (dict(worker=3), dict(job=8), dict(round=True),
                        dict(submission=None), dict(submission=0), dict(evidence="abc"),
                        dict(outcome="unknown"), dict(outcome="pending"), dict(outcome="claim_expired"),
                        dict(outcome="submission_rejected"), dict(outcome="settled"),
                        dict(earned="10"), dict(returned="50001"),
                        dict(forfeited="10000", returned="40000"),
                        dict(bond="0", returned="0")):
            with self.assertRaises(ValueError):
                self.run_check([dict(self.rows[0], **changes), self.rows[1]])

    def test_amounts(self):
        for raw in (True, -1, 1, None, "", "2.0", "01", "-1", "+1", "0x5", "１",
                    "1 ", " 1", "1\n", "1e2", str(2**256), "1"*10000):
            with self.assertRaises(ValueError):
                self.run_check([dict(self.rows[0], bond=raw, returned=raw), self.rows[1]])

    def test_strict_parse(self):
        data = json.dumps(example()).encode()
        for bad in [data.replace(b'"round": 4', b'"round": 4, "round": 4'),
                    data.replace(b'/v1', b'/v2'),
                    data.replace(b'"terms": 1', b'"terms": NaN'),
                    data.replace(b'"job": 7', b'"job": 7.0'),
                    b'{"context":{}, "history":[]}', data + b"{}",
                    data + b" " * rw.MAX_INPUT, b"\xff", b"", b"null"]:
            with self.assertRaises(ValueError):
                rw.parse(bad)

    def test_cli(self):
        for data, rc in [(json.dumps(example()).encode(), 0), (b'{"secret":"not-echoed"}', 2),
                         (b'['*2000+b']'*2000, 2)]:
            p = subprocess.run([sys.executable, "-I", str(ROOT/"retry_warning.py")],
                               input=data, capture_output=True, timeout=5)
            self.assertEqual((p.returncode,p.stderr),(rc,b""))
            self.assertNotIn(b"not-echoed", p.stdout)
            self.assertFalse(json.loads(p.stdout)["authorizes_retry"])


if __name__ == "__main__":
    unittest.main()
