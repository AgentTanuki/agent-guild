"""Local stdlib tests, including cases with no status price in the original."""
from itertools import product
import json
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from example import BASE, CLOCK, CONTEXT, UNTIL, Hold, demo, encode, prepare, resume


def checkpoint(*rows, **kw):
    return prepare(encode(dict(attempts=list(rows), **kw)), context=CONTEXT, valid_until=UNTIL)


def receive(packet, expected, fees=None, **override):
    opts = dict(expected=expected, context=CONTEXT, valid_until=UNTIL, local_fees=fees, **CLOCK)
    opts.update(override)
    return json.loads(resume(packet, **opts))


class TestWorkerPrice(unittest.TestCase):
    def test_example(self):
        doc = demo()
        self.assertEqual(json.loads((HERE / "example.json").read_bytes()), doc)
        for name, case in doc["cases"].items():
            result = case["to_reconcile"]
            if name in ("dropped_field", "clock_margin"):
                self.assertIsNone(result)
            else:
                fee = result["attempts"][0]["status_fee"]
                self.assertEqual(fee, {
                    "both_checked": "verified_free", "refund_pending": "verified_free",
                    "parent_metered": "may_charge", "worker_metered": "may_charge",
                    "older_parent": "unknown", "different_access": "unknown",
                }[name])

    def test_prices(self):
        fees = (None, "unspecified", "may_charge", "unknown", "verified_free")
        for first, second, worker in product(fees, fees, (None, "unknown", "may_charge", "verified_free")):
            rows = [dict(BASE, status_fee=x) if x else BASE for x in (first, second)]
            p, digest = checkpoint(*rows)
            local = {1: worker} if worker else None
            output = receive(p, digest, local)
            values = {first, second, worker}
            fee = "may_charge" if "may_charge" in values else (
                "verified_free" if values == {"verified_free"} else "unknown")
            self.assertEqual(output, {"attempts": [dict(BASE, status_fee=fee)] * 2})

    def test_independent_purchases(self):
        full = [dict(BASE, purchase=i, authorization=i, transfer=i, status_fee="verified_free")
                for i in range(1, 33)]
        packet, anchor = checkpoint(*full)
        local = {1: "may_charge", 29: "verified_free"}
        result = receive(packet, anchor, local)
        self.assertEqual([r["status_fee"] for r in result["attempts"]],
                         [local.get(i, "unknown") for i in range(1, 33)])
        self.assertRaises(Hold, checkpoint, *full, BASE)

    def test_strip_any_key(self):
        original = dict(BASE, status_fee="may_charge", refund_state="reported",
                        original_retained=True, seller_replay_verified=False)
        p, h = checkpoint(original, recipient_requires_provenance=True)
        for k in original:
            data = json.loads(p)
            del data["attempts"][0][k]
            self.assertRaises(Hold, receive, encode(data), h)
        self.assertRaises(Hold, receive, encode(dict(attempts=[original])), h)
        self.assertEqual(receive(p, h, {1: "verified_free"}), json.loads(p))

    def test_multiple_rows(self):
        a = dict(BASE, status_fee="unknown")
        b = dict(BASE, status_fee="may_charge")
        p, h = checkpoint(a, b)
        for rows in ([a], [b], [b, a], [a, b, b], [b, b], [a, a]):
            self.assertRaises(Hold, receive, encode(dict(attempts=rows)), h)
        self.assertEqual(receive(p, h, {1: "verified_free"})["attempts"], [b, b])

    def test_semantic_stability(self):
        p, h = checkpoint(BASE)
        d = json.loads(p)
        d["attempts"][0] = dict(reversed(list(d["attempts"][0].items())))
        q = json.dumps(d, indent=4).encode("ascii")
        self.assertNotEqual(p, q)
        self.assertEqual(receive(q, h), d)
        # Omitting an older field is handled only when first preparing it.
        self.assertRaises(Hold, receive, encode({"attempts": [BASE]}), h)
        d["attempts"][0]["status_fee"] = "unspecified"
        self.assertRaises(Hold, receive, encode(d), h)

    def test_restrict_local_inputs(self):
        p, h = checkpoint(BASE)
        for bad in ([1], {True: "verified_free"}, {0: "unknown"}, {"1": "verified_free"},
                    {2: "may_charge"}, {1: ""}, {1: True}, {1: "unspecified"}, {1: ["verified_free"]}):
            self.assertRaises(Hold, receive, p, h, bad)

    def test_context_and_time(self):
        p, h = checkpoint(BASE)
        for key, values in [("now", [True, -1, 0, UNTIL - 1, UNTIL, 2**53, float("nan")]),
                            ("valid_until", [UNTIL + 1, -1, 2**53, False]),
                            ("clock_error", [-1, True, 5, 2**53]),
                            ("context", [b"", "synthetic", CONTEXT + b"-changed", b"x" * 4097])]:
            for x in values:
                self.assertRaises(Hold, receive, p, h, **{key: x})
        self.assertEqual(receive(p, h, now=UNTIL - 1, clock_error=0), json.loads(p))
        for incorrect in (h.hex(), h[:-1], b"\0" * 32, b"", None, memoryview(h)):
            self.assertRaises(Hold, receive, p, incorrect)

    def test_encoded_types(self):
        for field, bad in {
                "terms": (False, None, [1], 0, 33, 1.0),
                "transfer": (-1, False, 1.0, [1], "2"),
                "delivered": ("false", 0, 1, {}), "original_retained": (0, "true"),
                "status_fee": ("free", [], {}, 0, None),
                "refund_state": ("completed", True, []), "url": ("seller",),
                "client_key": ("example",), "job_lookup": ("live",), "extra": (True,),
                "settlement": ("failed", None), "response_state": ("200", True)}.items():
            for v in bad:
                self.assertRaises(Hold, checkpoint, dict(BASE, **{field: v}))
        self.assertRaises(Hold, checkpoint, BASE, recipient_requires_provenance=1)
        self.assertRaises(Hold, checkpoint, BASE, local_fees={})
        self.assertRaises(Hold, checkpoint)

    def test_malformed_json(self):
        p, h = checkpoint(BASE)
        for bad in (p + b"{}", b"\xff", "{}", bytearray(p), b"null", b"[]", b" " * 32769,
                    b"[" * 2000 + b"]" * 2000, b'{"attempts":[],' + p[1:],
                    p.replace(b'"terms":1', b'"terms":1,"terms":1'),
                    p.replace(b'"terms":1', b'"terms":NaN'),
                    p.replace(b'"terms":1', b'"terms":1.0')):
            self.assertRaises(Hold, prepare, bad, context=CONTEXT, valid_until=UNTIL)
            self.assertRaises(Hold, receive, bad, h)


if __name__ == "__main__":
    unittest.main()
