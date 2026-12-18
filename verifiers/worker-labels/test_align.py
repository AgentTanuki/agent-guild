"""Exercise the coordinator-only receipt adapter, with no external services or packages."""
from copy import deepcopy
from itertools import permutations
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import align  # noqa: E402


def example():
    return json.loads((ROOT / "example.json").read_bytes())


def encode(d):
    return json.dumps(d, separators=(",", ":")).encode()


def run(d):
    return align.review(encode(d))


def event(d):
    return d["trusted"][0]["transfer"]["1"]


def first(d):
    return d["batches"][0]["attempts"][0]


def change(d, old, new):
    """Replace transfer labels consistently within one source."""
    i, labels = old
    b = d["batches"][i]
    p = d["trusted"][i]["transfer"]
    lookup = dict(zip(labels, new))
    for item in b["attempts"]:
        item["transfer"] = lookup[item["transfer"]]
    d["trusted"][i]["transfer"] = {str(lookup[int(k)]): v for k, v in p.items()}


class TestLabels(unittest.TestCase):
    def deny(self, r):
        self.assertTrue(all(r[k] is False for k in align.denied()))

    def held(self, d):
        r = run(d) if isinstance(d, dict) else align.review(d)
        self.deny(r)
        self.assertEqual(r["status"], "hold")
        self.assertNotIn("payload", r)
        self.assertNotIn("conflicts", r)
        self.assertEqual(set(r), {"reason", "status"} | set(align.denied()))

    def test_positive_and_negative_controls(self):
        r = run(example())
        self.assertEqual(r["status"], "review")
        self.deny(r)
        rows = r["payload"]["attempts"]
        self.assertEqual([x["transfer"] for x in rows], [1, 2, 3, 4, 5, 2, 3, 6])
        self.assertEqual([x["purchase"] for x in rows], list(range(1, 9)))
        self.assertEqual(r["conflicts"], [{"reason": "shared_transfer", "rows": [2, 6]},
                                         {"reason": "shared_transfer", "rows": [3, 7]}])

    def test_all_576_dense_local_numberings(self):
        original = example()
        expected = run(original)
        for a in permutations(range(1, 5)):
            for b in permutations(range(1, 5)):
                d = deepcopy(original)
                change(d, (0, [1, 2, 4, 5]), a)
                change(d, (1, [1, 3, 4, 6]), b)
                self.assertEqual(run(d), expected)

    def test_unchanged_inputs(self):
        d = example()
        align.align(d["batches"], d["trusted"])
        self.assertEqual(d, example())

    def test_permuted_books(self):
        d = example()
        d["trusted"].reverse()
        self.assertEqual(run(d), run(example()))

    def test_redaction(self):
        d = example()
        r = encode(run(d))
        for p in d["trusted"]:
            self.assertNotIn(p["source"].encode(), r)
            for f in align.REFS[:3]:
                for h in p[f].values():
                    self.assertNotIn(h.encode(), r)
        for s in (b"0x", b"8453", b"transaction", b"block_hash", b"trusted", b"finalized"):
            self.assertNotIn(s, r)

    def test_same_order_retry(self):
        d = example()
        a, b = d["trusted"]
        for f in align.REFS:
            b[f]["1"] = a[f]["1"]
        r = run(d)
        self.assertEqual(r["status"], "review")
        rows = r["payload"]["attempts"]
        self.assertEqual(rows[0], rows[4])
        self.assertFalse(any(1 in x["rows"] or 5 in x["rows"] for x in r["conflicts"]))

    def test_changed_terms_and_charges(self):
        d = example()
        a, b = d["trusted"]
        b["purchase"]["1"] = a["purchase"]["1"]
        r = run(d)
        self.assertEqual({x["reason"] for x in r["conflicts"] if x["rows"] == [1, 5]},
                         {"different_terms", "different_authorization", "different_transfer"})

    def test_shared_authorization(self):
        d = example()
        a, b = d["trusted"]
        b["authorization"]["1"] = a["authorization"]["1"]
        self.assertIn({"reason": "shared_authorization", "rows": [1, 5]}, run(d)["conflicts"])

    def test_labels_in_different_columns(self):
        d = example()
        a, b = d["trusted"]
        b["terms"]["1"] = a["authorization"]["1"]
        self.assertEqual(run(d), run(example()))

    def test_horizon_changes(self):
        d = example()
        a, b = d["trusted"]
        b["transfer"]["3"]["finalized_through"] += 100
        self.assertEqual(run(d), run(example()))

    def test_supported_optional_states(self):
        for k in ("response_state", "job_lookup", "status_fee", "refund_state"):
            for value in align.FLAGS[k]:
                d = example()
                first(d)[k] = value
                self.assertEqual(run(d)["payload"]["attempts"][0][k], value)

    def test_unconfirmed(self):
        for s in ("unknown", "consumed", "pending", "unused_after_expiry"):
            d = example()
            first(d).update(settlement=s, delivered=False, job_lookup="client_key")
            del first(d)["transfer"]
            del d["trusted"][0]["transfer"]["1"]
            r = run(d)
            self.deny(r)
            row = r["payload"]["attempts"][0]
            self.assertNotIn("transfer", row)
            self.assertEqual(row["status_fee"], "unknown")

    def test_too_many_rows(self):
        d = example()
        d["batches"][0]["attempts"].extend([first(d)] * 24)
        self.assertEqual(len(run(d)["payload"]["attempts"]), 32)
        d["batches"][1]["attempts"].append(d["batches"][1]["attempts"][0])
        self.held(d)

    def test_invalid_counts(self):
        for v in ([], None, {}, "text", [None] * 33):
            d = example()
            d["batches"][0]["attempts"] = v
            self.held(d)
            for k in ("trusted", "batches"):
                self.held(dict(example(), **{k: v}))

    def test_source_mismatch_or_alias(self):
        for col in ("trusted", "batches"):
            for sc in (None, "0"*32, "A"*32, "1"*31, "9"*32, example()[col][0]["source"]):
                d = example()
                d[col][1]["source"] = sc
                self.held(d)

    def test_incomplete_or_unused_bindings(self):
        for k in align.REFS:
            d = example()
            del d["trusted"][0][k]["1"]
            self.held(d)
            d = example()
            d["trusted"][0][k]["32"] = d["trusted"][0][k]["1"]
            self.held(d)
            d = example()
            del d["trusted"][0][k]
            self.held(d)

    def test_same_object_given_two_labels_in_one_scope(self):
        for k in align.REFS:
            d = example()
            d["trusted"][0][k]["2"] = d["trusted"][0][k]["1"]
            self.held(d)

    def test_missing_identity(self):
        for k in align.REFS[:3]:
            for bad in ("", "1", 1, None, [], "a"*33, "token=private", "0"*32):
                d = example()
                d["trusted"][1][k]["1"] = bad
                self.held(d)

    def test_invalid_labels_and_enum(self):
        for field in align.REFS:
            for v in (True, False, None, 0, -1, 33, [], "7", 0.5):
                d = example()
                first(d)[field] = v
                self.held(d)
        for field in align.FLAGS:
            d = example()
            first(d)[field] = "invalid"
            self.held(d)
        for v in (0, 1, None, "false"):
            d = example()
            first(d)["delivered"] = v
            self.held(d)

    def test_missing_observations(self):
        for k in align.NEEDED | {"transfer"}:
            d = example()
            del first(d)[k]
            self.held(d)
        d = example()
        first(d)["settlement"] = "unknown"
        self.held(d)

    def test_no_caller_fields(self):
        for i in range(6):
            d = example()
            target = [d, first(d), d["batches"][0], d["trusted"][0],
                      d["trusted"][0]["terms"], event(d)][i]
            target["wallet"] = "private"
            self.held(d)
            self.assertNotIn("private", str(run(d)))

    def test_locator_denials(self):
        for field in align.DENIALS:
            for value in (True, 0, None):
                d = example()
                event(d)[field] = value
                self.held(d)

    def test_no_missing_locator_fields(self):
        for field in align.EVENT_KEYS:
            d = example()
            del event(d)[field]
            self.held(d)

    def test_bad_locator(self):
        cases = {"network": "eip155:1", "asset": "0x"+"a"*40, "block_number": False,
                 "status": "cancellation_observed", "transaction": "0x"+"0"*64,
                 "block_hash": "0xff", "authorization_log_index": -1, "transfer_log_index": True,
                 "finalized_through": 50}
        for field, value in cases.items():
            d = example()
            event(d)[field] = value
            self.held(d)

    def test_distinct_events_in_same_block(self):
        d = example()
        a, b = d["trusted"]
        v = a["transfer"]["1"]
        w = b["transfer"]["1"]
        w.update(block_hash=v["block_hash"], block_number=v["block_number"],
                 authorization_log_index=2, transfer_log_index=3)
        self.assertEqual(run(d), run(example()))
        w.update(authorization_log_index=1, transfer_log_index=2)
        self.held(d)

    def test_conflicting_blocks(self):
        for field in ("block_number", "block_hash", "transaction"):
            d = example()
            event(d)[field] = d["trusted"][1]["transfer"]["1"][field]
            self.held(d)

    def test_complex_transaction(self):
        d = example()
        d["trusted"][1]["transfer"]["3"].update(authorization_log_index=6, transfer_log_index=7)
        self.held(d)

    def test_parser(self):
        for raw in (b"", None, b"{}", b"[]", b"\xff", b"["*5000, b"a"*(align.MAX_BYTES + 1),
                    b'{"x":1e309}', b'{"x":Infinity}', b'{"x":NaN}', b'{"x":1, "x":1}'):
            self.held(raw)
        a = encode(example())
        self.held(a.replace(b'"delivered":true', b'"delivered":false,"delivered":true'))

    def test_cli(self):
        for raw, code in ((encode(example()), 0), (b"malformed", 2)):
            result = subprocess.run([sys.executable, "-IB", str(ROOT/"align.py")], input=raw,
                                    capture_output=True, timeout=8)
            self.assertEqual(result.returncode, code)
            self.assertFalse(result.stderr)
            self.assertEqual(json.loads(result.stdout), align.review(raw))


if __name__ == "__main__":
    unittest.main()
