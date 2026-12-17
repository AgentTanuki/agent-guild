"""Run offline with python -B -m unittest discover -s verifiers/swarm-recovery."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from random import Random
import subprocess
import sys
import unittest

import review

HERE = Path(__file__).resolve().parent
WIRE = (HERE / "two-workers.json").read_bytes()
PIN = "aaab441e7b6f04e9bea5ea876bd7720dc5f15f80406fccb197042257505183f2"


def sample():
    return json.loads(WIRE)


def encode(d):
    return json.dumps(d, separators=(",", ":")).encode()


def run(d):
    raw = d if isinstance(d, bytes) else encode(d)
    return review.review(raw, sha256(raw).hexdigest())


def many(n, m=1):
    groups = []
    for j in range(n):
        links = {field: {str(i + 1): j*m+i+1 for i in range(m)} for field in review.COLUMNS}
        rows = [dict(purchase=i, terms=i, authorization=i, settlement="confirmed",
                     transfer=i, delivered=True) for i in range(1, m+1)]
        groups.append(dict(slot=j+1, links=links, attempts=rows))
    return dict(schema=review.INPUT, expected_batches=n, batches=groups)


class Coordination(unittest.TestCase):
    def test_four_observations(self):
        d = review.review(WIRE, PIN)
        self.assertEqual((d["batches"], d["attempts"], d["purchases"], d["purchases_with_alerts"]),
                         (2, 4, 3, 2))
        a, b, c = d["decisions"]
        for r in a, c:
            self.assertEqual(r["action"], "hold_and_compare_receipts")
            self.assertEqual(r["reused_columns"], ["transfer"])
            self.assertEqual(r["alerts"], ["reference_reused_across_purchases"])
        self.assertEqual(b["status_read"], "hold_may_charge")
        self.assertEqual(b["action"], "hold_for_late_result")
        self.assertFalse(b["status_handoff"]["authorizes_status_read"])
        self.assertEqual(d["authorized_actions"], [])
        self.assertTrue(d["payment_hold"])
        self.assertFalse(any(d[k] for k in d if k.startswith("authorizes_")))

    def test_single_batch_misses_reuse(self):
        for b in sample()["batches"]:
            b["slot"] = 1
            d = run(dict(schema=review.INPUT, expected_batches=1, batches=[b]))
            self.assertEqual(d["purchases_with_alerts"], 0)
            self.assertIn("retain_result", [x["action"] for x in d["decisions"]])

    def test_namespace_is_per_field(self):
        d = many(2)
        d["batches"][1]["links"]["terms"]["1"] = 1
        a, b = run(d)["decisions"]
        self.assertEqual(a["action"], b["action"])
        self.assertEqual(a["alerts"] + b["alerts"], [])
        self.assertNotEqual(a["purchase"], b["purchase"])

    def test_skip_wrong_merge_when_local_numbers_identical(self):
        d = many(2)
        self.assertEqual(d["batches"][0]["attempts"], d["batches"][1]["attempts"])
        result = run(d)
        self.assertEqual([x["purchase"] for x in result["decisions"]], [1, 2])
        self.assertEqual(result["purchases_with_alerts"], 0)

    def test_duplicate_reply_no_new_charge(self):
        d = many(6)
        for b in d["batches"][1:]:
            b["links"] = deepcopy(d["batches"][0]["links"])
        x, = run(d)["decisions"]
        self.assertEqual(x["distinct_reported_transfers"], 1)
        self.assertEqual(x["action"], "retain_result")

    def test_same_purchase_different_terms_auth_and_transfer(self):
        d = many(2)
        d["batches"][1]["links"]["purchase"]["1"] = 1
        x, = run(d)["decisions"]
        self.assertEqual(set(x["alerts"]), {"multiple_transfers", "multiple_authorizations", "terms_changed"})
        self.assertEqual(x["distinct_reported_transfers"], 2)

    def test_two_reuse_routes(self):
        for columns in (["transfer"], ["authorization"], ["authorization", "transfer"]):
            d = many(3)
            for f in columns:
                d["batches"][2]["links"][f]["1"] = 1
            a, b, c = run(d)["decisions"]
            self.assertEqual(a["reused_columns"], columns)
            self.assertEqual(c["reused_columns"], columns)
            self.assertNotIn("reused_columns", b)

    def test_both_reuse_and_refund_remain_held(self):
        d = many(2)
        d["batches"][0]["links"]["transfer"]["1"] = 2
        d["batches"][1]["attempts"][0]["refund_state"] = "account_credit"
        a, b = run(d)["decisions"]
        self.assertEqual(a["action"], "hold_and_compare_receipts")
        self.assertEqual(a["action"], b["action"])
        self.assertEqual(b["refund_check"], "separate_account_credit")
        self.assertFalse(b["restores_budget"])
        self.assertFalse(b["wallet_return_verified"])

    def test_no_transfer_with_consumed_nonce(self):
        d = many(1)
        b = d["batches"][0]
        b["attempts"][0].update(transfer=None, delivered=False, settlement="consumed")
        b["links"]["transfer"] = {}
        x, = run(d)["decisions"]
        self.assertEqual(x["action"], "distinguish_transfer_from_cancellation")

    def test_contradictory_evidence(self):
        for scenario in ("unknown", "pending", "unused_after_expiry", "consumed"):
            d = many(1)
            d["batches"][0]["attempts"][0]["settlement"] = scenario
            x, = run(d)["decisions"]
            self.assertIn("inconsistent_evidence", x["alerts"])
            self.assertEqual(x["action"], "hold_and_compare_receipts")

    def test_worker_and_row_order(self):
        d = sample()
        expected = run(d)
        for b in d["batches"]:
            b["attempts"].reverse()
        d["batches"].reverse()
        self.assertEqual(expected, run(d))

    def test_relabel_every_temporary_alias(self):
        expected = run(sample())
        rand = Random(789)
        for _ in range(100):
            d = sample()
            for b in d["batches"]:
                for col, table in b["links"].items():
                    m = dict(zip((1, 2), rand.sample(range(1, 33), 2)))
                    b["links"][col] = {str(m[int(k)]): v for k, v in table.items()}
                    for row in b["attempts"]:
                        row[col] = m[row[col]]
            self.assertEqual(run(d), expected)

    def test_one_order_across_128_windows(self):
        d = many(128)
        for b in d["batches"][1:]:
            b["links"] = deepcopy(d["batches"][0]["links"])
        d["batches"][-1]["links"]["transfer"]["1"] = 2
        item, = run(d)["decisions"]
        self.assertEqual(item["alerts"], ["multiple_transfers"])

    def test_largest_batch_set(self):
        d = many(128, 32)
        d["batches"][-1]["links"]["transfer"]["32"] = 1
        out = run(d)
        self.assertEqual(out["attempts"], 4096)
        self.assertEqual([r["purchase"] for r in out["decisions"] if r["alerts"]], [1, 4096])

    def test_journal_must_be_trusted(self):
        d = sample()
        d["batches"][1]["links"]["transfer"]["2"] = 404
        self.assertEqual(review.review(encode(d), PIN)["status"], "hold")
        # Limitation. A false mapping and a new matching digest can hide reuse.
        self.assertEqual(run(d)["purchases_with_alerts"], 0)


class Limits(unittest.TestCase):
    def rejected(self, d):
        out = run(d)
        self.assertEqual(out["status"], "hold")
        self.assertEqual(out["decisions"], [])
        self.assertEqual(out["authorized_actions"], [])
        self.assertTrue(out["payment_hold"])
        self.assertNotIn("PRIVATE", str(out))

    def test_unmapped_and_unused(self):
        for col in review.COLUMNS:
            d = sample()
            del d["batches"][1]["links"][col]["1"]
            self.rejected(d)
            d = sample()
            d["batches"][1]["links"][col]["3"] = 9
            self.rejected(d)
            d = sample()
            del d["batches"][0]["links"][col]
            self.rejected(d)

    def test_ambiguous_alias_table(self):
        d = sample()
        t = d["batches"][0]["links"]["purchase"]
        t["2"] = t["1"]
        self.rejected(d)

    def test_missing_or_repeated_worker(self):
        d = sample()
        d["batches"].pop()
        self.rejected(d)
        for val in (0, 1, True, 3, "2", None, 2.0):
            d = sample()
            d["batches"][-1]["slot"] = val
            self.rejected(d)

    def test_input_boundaries(self):
        for d in many(0), many(129), many(1, 0), many(1, 33), [], {}, [sample()]:
            self.rejected(d)
        self.rejected(b"x" * (review.MAX_BYTES + 1))
        self.rejected(b"[" * 10000 + b"]" * 10000)
        self.rejected(b"\xff")
        self.rejected(b"")
        self.rejected(b"9"*5000)

    def test_strict_json(self):
        for raw in (b'{"schema":null,"schema":true}', b'NaN', b'Infinity', WIRE + b"{}",
                    WIRE.replace(b'"slot": 1', b'"slot": 1, "slot": 1'),
                    WIRE.replace(b'"1": 101', b'"1": 101, "1": 102')):
            self.rejected(raw)

    def test_extra_or_missing_fields(self):
        for name in review.REQUIRED:
            d = sample()
            del d["batches"][1]["attempts"][1][name]
            self.rejected(d)
        for field in ("payer", "url", "order_id", "signature", "source", "transaction_hash", "__dict__"):
            d = sample()
            d["batches"][1]["attempts"][1][field] = "PRIVATE"
            self.rejected(d)
        for position in ("wrapper", "slot", "links"):
            d = sample()
            b = d["batches"][1]
            target = {"wrapper": d, "slot": b, "links": b["links"]}[position]
            target["url"] = "PRIVATE"
            self.rejected(d)

    def test_bad_aliases(self):
        for field in review.COLUMNS:
            for val in (-1, 0, False, True, 1.0, 33, "1", "PRIVATE", [], {}):
                d = sample()
                d["batches"][1]["attempts"][1][field] = val
                self.rejected(d)
            for val in (-1, 0, False, 1.5, 2**31, "1", None, [], {}):
                d = sample()
                d["batches"][1]["links"][field]["1"] = val
                self.rejected(d)
            for name in ("01", "1 ", "-2", "33", "1e0", "１", "+1", "1.0"):
                d = sample()
                t = d["batches"][1]["links"][field]
                t[name] = t.pop("1")
                self.rejected(d)

    def test_bad_enums_and_flags(self):
        for field in review.CHOICES:
            for val in (None, {}, 0, [], True, "PRIVATE"):
                d = sample()
                d["batches"][0]["attempts"][0][field] = val
                self.rejected(d)
        for field in review.FLAGS:
            for val in (None, {}, "true", 1, 0):
                d = sample()
                d["batches"][0]["attempts"][0][field] = val
                self.rejected(d)

    def test_digest(self):
        for pin in ("", None, "a"*64, PIN.upper(), PIN[:-1], [], 1):
            self.assertEqual(review.review(WIRE, pin)["status"], "hold")
        self.assertEqual(review.review(WIRE+b" ", PIN)["status"], "hold")

    def test_cli(self):
        for args, raw, code in [(["--sha256", PIN], WIRE, 0),
                                (["--sha256", PIN], b'PRIVATE', 2), ([], b"PRIVATE", 2)]:
            task = subprocess.run([sys.executable, "-I", "-B", str(HERE / "review.py"), *args],
                                  input=raw, capture_output=True, timeout=10)
            self.assertEqual(task.returncode, code)
            self.assertEqual(task.stderr, b"")
            self.assertNotIn(b"PRIVATE", task.stdout)
            self.assertEqual(json.loads(task.stdout)["payment_hold"], True)


if __name__ == "__main__":
    unittest.main()
